# Copyright 2026 Alexander Günther
# SPDX-License-Identifier: Apache-2.0

"""Commander PDU tab: packing (#132), bus -> interface (#124), database folders (#125)."""

import json
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import grpc
import pytest

pytest.importorskip("fastapi")
from fastapi import HTTPException  # noqa: E402

_ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(_ROOT / "ui"), str(_ROOT / "boat-platform" / "sdk" / "python")]

import commander  # noqa: E402
from boat.v1 import frame_pb2  # noqa: E402

_FIXTURE = _ROOT / "test" / "fixtures" / "pdu_db" / "pdu_db_mixed_signals.json"
_MIXED = 100  # DbId of the fixture's only message


class _RpcError(grpc.RpcError):
    def code(self):
        return grpc.StatusCode.NOT_FOUND

    def details(self):
        return "CAN interface not found"


class _Gateway:
    """Stands in for BoAtClient; records the frames sent."""

    def __init__(self, can=("vcan0",), eth=()):
        self.can, self.eth, self.sent, self.error = can, eth, [], None
        self.frame = self

    def ListInterfaces(self, _request):
        return SimpleNamespace(interfaces=[
            frame_pb2.InterfaceInfo(iface=name, bus_type=bus_type)
            for names, bus_type in ((self.can, frame_pb2.Frame.CAN), (self.eth, frame_pb2.Frame.ETHERNET))
            for name in names
        ])

    def SendFrame(self, request):
        if self.error:
            raise self.error
        self.sent.append(request.frame)
        return SimpleNamespace(accepted=True)


@pytest.fixture
def gateway(tmp_path, monkeypatch):
    """The fixture database loaded in a Commander with clean state."""
    (tmp_path / "db.json").write_text(_FIXTURE.read_text(encoding="utf-8"), encoding="utf-8")
    fake = _Gateway()
    monkeypatch.setattr(commander, "_PDU_DIRS", [tmp_path])
    monkeypatch.setattr(commander, "_STATE_FILE", tmp_path / ".commander_state.json")
    monkeypatch.setattr(commander, "_client", lambda address: fake)
    for name in ("_SIGNAL_VALUES", "_PAYLOAD_OVERRIDES", "_IFACE_CACHE", "_CYCLIC_STOP", "_CYCLIC_STATS"):
        monkeypatch.setattr(commander, name, {})
    monkeypatch.setattr(commander, "_PDU_DB", None)
    monkeypatch.setattr(commander, "_PDU_FILENAME", None)
    commander.api_pdu_import("db.json")
    return fake


def _send(db_id=_MIXED):
    return commander.api_pdu_send(commander.PduSendReq(db_id=db_id))


def _set(signal_id, value):
    commander.api_pdu_set_signal_value(_MIXED, signal_id, commander.SignalValueReq(value=value))


# ── packing ───────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("start, length, raw, expected", [
    (7, 16, 0x1234, "12 34 00 00 00 00 00 00"),
    (23, 16, 0x1234, "00 00 12 34 00 00 00 00"),
    (3, 12, 0xABC, "0a bc 00 00 00 00 00 00"),
    (23, 8, 0xA5, "00 00 a5 00 00 00 00 00"),
])
def test_motorola_signal(start, length, raw, expected):
    signal = {"id": 1, "SignalName": "S", "StartPos": start, "Length": length, "ByteOrder": 1,
              "Factor": 1.0, "Offset": 0.0, "InitValue": raw}
    message = {"MessageName": "M", "Length": 8, "signals": [signal]}
    assert commander._build_frame_data(message).hex(" ") == expected


def test_fixture_message(gateway):
    """The values and bytes of TC_PDU_006 and TC_WebUIs_008."""
    for signal_id, value in ((1, 1000), (2, 20), (3, -100), (4, 1)):
        _set(signal_id, value)
    assert _send() == {"ok": True, "db_id": _MIXED, "iface": "vcan0"}
    assert gateway.sent[0].payload.hex(" ") == "d0 07 8c fc 18 01 ff 00"
    # The other mux page: PageOne (255) must not be sent.
    _set(4, 0)
    _send()
    assert gateway.sent[1].payload.hex(" ") == "d0 07 8c fc 18 00 00 00"


def test_value_that_does_not_fit_is_rejected(gateway):
    with pytest.raises(HTTPException) as raised:
        _set(1, 40000)
    assert raised.value.status_code == 400
    assert "use 0 to 32767.5 rpm" in raised.value.detail
    with pytest.raises(HTTPException):
        _set(3, 3276.8)
    _set(3, -3276.8)


def test_extended_id_uses_the_flag(gateway):
    """The gateway rejects IDs above 0x1FFFFFFF, so bit 31 cannot mark them."""
    commander._PDU_DB.by_id(_MIXED).update(Identifier=0x18DAF110, FrameType=1)
    assert _send()["ok"]
    assert gateway.sent[0].can.can_id == 0x18DAF110 and gateway.sent[0].can.flags == 0x10


# ── bus -> interface ──────────────────────────────────────────────────────────

def _iface():
    (bus,) = commander.api_pdu_buses()["buses"]
    return bus["iface"]


def test_interface_is_never_guessed(gateway):
    assert _iface() == "vcan0"  # the only one
    gateway.can = ("vcan0", "test_can")
    assert _iface() == "test_can"  # created by the Launcher for this bus
    gateway.can = ("can0", "can1")
    assert _iface() == ""
    result = _send()
    assert not result["ok"] and "No interface assigned to bus 'Test_CAN'" in result["error"]
    assert not gateway.sent


def test_assigned_interface_is_used_and_remembered(gateway):
    gateway.can = ("vcan0", "vcan1")
    commander.api_pdu_set_bus(commander.BusMapReq(bus="Test_CAN", iface="vcan1"))
    assert _send()["iface"] == gateway.sent[0].iface == "vcan1"
    assert json.loads(commander._STATE_FILE.read_text())["bus_map"] == {"Test_CAN": "vcan1"}
    # Not available: ask again instead of silently using another interface.
    gateway.can = ("vcan0",)
    assert _iface() == "" and not _send()["ok"]


def test_gateway_error_is_reported(gateway):
    gateway.error = _RpcError()
    assert _send()["error"] == "NOT_FOUND: CAN interface not found"


def test_cyclic_errors_are_reported(gateway):
    gateway.error = _RpcError()
    stop, stats = threading.Event(), {"count": 0, "errors": 0, "last_error": ""}
    thread = threading.Thread(target=commander._cyclic_sender, args=(
        "gw", commander._PDU_DB.by_id(_MIXED), 0.01, stop, stats))
    thread.start()
    stop.wait(0.2)
    stop.set()
    thread.join(timeout=2)
    assert not thread.is_alive()
    assert stats == {"count": 0, "errors": 1, "last_error": "NOT_FOUND: CAN interface not found"}


# ── databases ─────────────────────────────────────────────────────────────────

def test_second_folder(gateway, tmp_path, monkeypatch):
    other = tmp_path / "other"
    other.mkdir()
    (other / "more.json").write_text(_FIXTURE.read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setattr(commander, "_PDU_DIRS", [tmp_path, other])
    assert [(f["folder"], f["filename"]) for f in commander.api_pdu_list()["files"]] == [
        (0, "db.json"), (1, "more.json")]
    assert commander.api_pdu_import("more.json", 1)["ok"]
    assert commander.api_pdu_last_import() == {"filename": "more.json", "folder": 1}
    for folder, status in ((1, 403), (2, 404)):
        with pytest.raises(HTTPException) as raised:
            commander.api_pdu_import("../db.json", folder)
        assert raised.value.status_code == status


def test_values_do_not_leak_into_another_database(gateway, tmp_path):
    _set(1, 1000)
    commander.api_pdu_import("db.json")  # page reload
    assert commander._SIGNAL_VALUES
    (tmp_path / "db2.json").write_text(_FIXTURE.read_text(encoding="utf-8"), encoding="utf-8")
    commander.api_pdu_import("db2.json")
    assert not commander._SIGNAL_VALUES
