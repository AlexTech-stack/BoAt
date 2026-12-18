# Copyright 2026 Alexander Günther
# SPDX-License-Identifier: Apache-2.0

"""Debug inspector: RPCs must be visible without changing a filter (#127)."""

import json
import re
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

pytest.importorskip("fastapi")
_ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(_ROOT / "ui"), str(_ROOT / "boat-platform" / "sdk" / "python")]

import debug  # noqa: E402
from boat.v1 import debug_pb2  # noqa: E402


def test_every_call_is_shown_by_default():
    show = re.search(r"const show = \{(.*?)\};", debug._HTML).group(1)
    assert "CALL_END: true" in show


def test_health_check_does_not_create_events():
    """The gateway's interceptor skips DebugService only."""
    client = MagicMock()
    with patch.object(debug, "BoAtClient", return_value=client):
        assert debug.api_gw_health() == {"running": True}
    client.debug.GetEffectiveConfig.assert_called_once()
    client.frame.ListInterfaces.assert_not_called()


def test_events_after_clear_and_restart(monkeypatch):
    monkeypatch.setattr(debug, "_seq", 0)
    debug.api_clear()

    def events(after):
        return [e["seq"] for e in json.loads(debug.api_events(after).body)["events"]]

    for _ in range(3):
        debug._add(debug_pb2.RpcEvent(event_type="CALL_END", method="/boat.v1.FrameService/SendFrame"))
    assert events(1) == [2, 3]
    assert events(99) == [1, 2, 3]  # page from before a restart
    debug.api_clear()
    debug._add(debug_pb2.RpcEvent(event_type="CALL_END"))
    assert events(3) == [4]


def test_busy_stream_does_not_push_out_calls():
    debug.api_clear()
    debug._add(debug_pb2.RpcEvent(event_type="CALL_END", method="/boat.v1.FrameService/ListInterfaces"))
    for _ in range(debug._MAX + 10):
        debug._add(debug_pb2.RpcEvent(event_type="MSG_SEND"))
    events = json.loads(debug.api_events(0).body)["events"]
    assert events[0]["method"] == "FrameService/ListInterfaces"
    assert len(events) == debug._MAX + 1
