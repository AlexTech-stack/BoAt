# Copyright 2026 Alexander Günther
# SPDX-License-Identifier: Apache-2.0

"""PDU Editor: edits must not lose data, and validation must report everything."""

from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
from fastapi import HTTPException  # noqa: E402

_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT / "tools"))

import pdu_editor as editor  # noqa: E402

_EXAMPLE = _ROOT / "boat-platform" / "config" / "pdu_db_example.json"


@pytest.fixture
def config(tmp_path, monkeypatch):
    """A config folder with the example database, loaded in the editor."""
    (tmp_path / "db.json").write_text(_EXAMPLE.read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setattr(editor, "_CONFIG_DIR", tmp_path)
    monkeypatch.setattr(editor, "_current_db", {})
    monkeypatch.setattr(editor, "_current_path", None)
    editor.api_db_load("db.json")
    return tmp_path


def _message(db_id: int) -> dict:
    return editor.api_message_get(db_id)


def test_changing_one_field_changes_nothing_else(config):
    """#129: editing any field used to delete the signals, Comment and Node."""
    _message(15).update(Comment="keep me", Node="ECU1")
    expected = copy.deepcopy(editor.api_db_current())
    next(m for m in expected["messages"] if m["DbId"] == 15)["CycleTime"] = 50

    editor.api_message_update(15, {"CycleTime": 50})
    assert editor.api_db_save({"path": "db.json"})["status"] == "ok"
    assert json.loads((config / "db.json").read_text()) == expected


def test_signals_are_only_deleted_explicitly(config):
    editor.api_message_update(15, {"signals": _message(15)["signals"][:1]})
    assert _message(15)["signalcount"] == 1


def test_changing_a_signal_field_keeps_the_others(config):
    before = copy.deepcopy(_message(15)["signals"][0])
    editor.api_signal_update(15, before["id"], {"Unit": "1/min"})
    assert _message(15)["signals"][0] == {**before, "Unit": "1/min"}


def test_new_db_id_updates_references(config):
    db = editor.api_db_current()
    db["signal_routes"] = [{"SrcDbId": 15, "SrcSignalId": 1, "DstDbId": 20, "DstSignalId": 1}]
    _message(20).update(SourceDbId=15, TargetDbIds=[15, 31])

    assert editor.api_message_update(15, {"DbId": 99})["DbId"] == 99
    assert db["signal_routes"][0]["SrcDbId"] == 99
    assert _message(20)["SourceDbId"] == 99 and _message(20)["TargetDbIds"] == [99, 31]

    editor.api_message_update(31, {"DbId": 77})
    assert 77 in _message(30)["IpduMEntries"]
    editor.api_message_update(30, {"DbId": 78})
    assert _message(77)["ContainerDbId"] == 78


def test_duplicate_db_id_is_rejected(config):
    with pytest.raises(HTTPException) as raised:
        editor.api_message_update(15, {"DbId": 20, "CycleTime": 1})
    assert raised.value.status_code == 409
    assert _message(15)["CycleTime"] == 20


def test_bus_type_change_swaps_only_the_type_specific_fields(config):
    signals = copy.deepcopy(_message(15)["signals"])
    editor.api_message_update(15, {"BusType": "CANFD"})
    assert _message(15)["Identifier"] and _message(15)["signals"] == signals

    editor.api_message_update(15, {"BusType": "ETH_PDU"})
    message = _message(15)
    assert "Identifier" not in message and "BRS" not in message
    assert message["PduId"] == 0 and message["Length"] == 8 and message["signals"] == signals


def test_validation_reports_every_error(config):
    """TC_Tools_004: one error must not hide another one."""
    first, second = _message(15)["signals"]
    first["Length"], second["ByteOrder"] = 0, "x"
    errors = editor.api_db_validate()["errors"]
    assert any("Length" in e for e in errors) and any("ByteOrder" in e for e in errors)


def test_byte_order_saved_as_text_is_repaired(config):
    """#130: "0" was packed as Motorola."""
    data = json.loads((config / "db.json").read_text())
    data["messages"][0]["signals"][0]["ByteOrder"] = "0"
    (config / "db.json").write_text(json.dumps(data))
    result = editor.api_db_load("db.json")
    assert result["repaired"] == 1
    assert result["db"]["messages"][0]["signals"][0]["ByteOrder"] == 0
    assert editor.api_db_validate()["valid"]


def _layout(length: int, *signals: tuple) -> list[str]:
    return editor._layout_warnings({"messages": [{"MessageName": "M", "Length": length, "signals": [
        {"SignalName": name, "StartPos": start, "Length": bits, "ByteOrder": order, "MuxValue": mux}
        for name, start, bits, order, mux in signals
    ]}]})


def test_layout_warnings():
    assert _layout(4, ("A", 0, 16, 0, None), ("B", 23, 16, 1, None)) == []
    assert _layout(8, ("A", 0, 16, 0, None), ("B", 15, 8, 1, None)) == ["M: signals 'A' and 'B' overlap"]
    assert _layout(2, ("A", 7, 24, 1, None)) == ["M: signal 'A' does not fit into 2 bytes"]
    # Different mux groups may share bits, a static signal may not.
    assert _layout(8, ("A", 8, 8, 0, 0), ("B", 8, 8, 0, 1)) == []
    assert _layout(8, ("A", 8, 8, 0, None), ("B", 8, 8, 0, 1)) == ["M: signals 'A' and 'B' overlap"]
