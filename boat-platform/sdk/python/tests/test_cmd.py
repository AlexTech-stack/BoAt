# Copyright 2026 Alexander Günther
# SPDX-License-Identifier: Apache-2.0

"""Database lookup by name, and the ``python3 -m boat`` tools that use it (#119)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

import boat.client
from boat import cmd
from boat.cli import BoAtCli
from boat.pdu_db import MessageLookupError, PduDatabase
from boat.v1 import frame_pb2

_CONFIG = Path(__file__).resolve().parents[3] / "config"
_EXAMPLE = str(_CONFIG / "pdu_db_example.json")
_MULTI_BUS = str(_CONFIG / "pdu_db_test.json")


@pytest.fixture
def sent(monkeypatch):
    """Replace the gateway client; returns the list of everything sent."""
    messages: list = []

    def send(request):
        messages.append(request)
        return SimpleNamespace(accepted=True)

    monkeypatch.setattr(boat.client, "BoAtClient", lambda address: SimpleNamespace(
        frame=SimpleNamespace(SendFrame=send), pdu=SimpleNamespace(SendPdu=send), close=lambda: None))
    return messages


def test_find_returns_exactly_one_message():
    db = PduDatabase(_MULTI_BUS)
    assert db.find("VehicleSpeed", "Powertrain_CAN")["Bus"] == "Powertrain_CAN"
    with pytest.raises(MessageLookupError, match="Powertrain_CAN.*Select one by its bus"):
        db.find("VehicleSpeed")
    with pytest.raises(MessageLookupError, match="not defined on bus 'vcan0', only on: "):
        db.find("VehicleSpeed", "vcan0")
    with pytest.raises(MessageLookupError, match="'Nope' not found"):
        db.find("Nope")


def test_find_filters_by_bus_type():
    db = PduDatabase(_EXAMPLE)
    assert db.find("Motor_1", bus_types=("CAN", "CANFD"))["BusType"] == "CAN"
    with pytest.raises(MessageLookupError, match="has BusType CAN, expected ETH_PDU"):
        db.find("Motor_1", bus_types=("ETH_PDU",))


def test_can_send(sent, capsys):
    """TC_CAN_009."""
    args = ["--db", _EXAMPLE, "can", "send", "--msg", "Motor_1", "--bus", "vcan0", "--data", "AABBCCDD"]
    assert cmd.main(args) == 0, capsys.readouterr().out
    frame = sent[0].frame
    assert frame.iface == "vcan0"
    assert frame.bus_type == frame_pb2.Frame.CAN
    assert frame.payload == bytes.fromhex("AABBCCDD")
    assert frame.can.can_id == PduDatabase(_EXAMPLE).find("Motor_1")["Identifier"]


def test_pdu_and_eth_send(sent, capsys):
    for bus_type, args in (("ETH_PDU", ["pdu", "send"]), ("ETH", ["eth", "send", "--iface", "veth0"])):
        name = next(m["MessageName"] for m in PduDatabase(_EXAMPLE).messages() if m["BusType"] == bus_type)
        assert cmd.main(["--db", _EXAMPLE, *args, "--msg", name]) == 0, capsys.readouterr().out
    assert len(sent) == 2


def test_ambiguous_or_wrong_message_is_not_sent(sent, capsys):
    send = ["can", "send", "--bus", "vcan0", "--msg"]
    assert cmd.main(["--db", _MULTI_BUS, *send, "VehicleSpeed"]) == 1
    assert cmd.main(["--db", _EXAMPLE, *send, "Nope"]) == 1
    assert capsys.readouterr().out.count("Error: Message") == 2
    assert not sent

    assert cmd.main(["--db", _MULTI_BUS, *send, "VehicleSpeed", "--db-bus", "Powertrain_CAN"]) == 0
    assert sent[0].frame.iface == "vcan0"


def test_db_list_and_show(capsys):
    assert cmd.main(["--db", _MULTI_BUS, "db", "list"]) == 0
    assert len(capsys.readouterr().out.splitlines()) == 2 + len(PduDatabase(_MULTI_BUS).messages())
    assert cmd.main(["--db", _EXAMPLE, "db", "show", "--msg", "Motor_1"]) == 0
    assert "MotorSpeed" in capsys.readouterr().out


def test_repl_list_and_var(capsys):
    repl = BoAtCli.__new__(BoAtCli)
    repl._db, repl._vars = PduDatabase(_MULTI_BUS), {}
    repl._cmd_list()
    assert len(capsys.readouterr().out.splitlines()) == len(repl._db.messages())
    repl._cmd_var("a VehicleSpeed")
    assert "Error: Message 'VehicleSpeed' exists" in capsys.readouterr().out
    repl._cmd_var("a VehicleSpeed Powertrain_CAN")
    assert repl._vars["a"].bus == "Powertrain_CAN"
