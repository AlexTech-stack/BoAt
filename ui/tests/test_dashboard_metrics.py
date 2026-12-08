# Copyright 2026 Alexander Günther
# SPDX-License-Identifier: Apache-2.0

"""Metrics-panel state tests for `ui/dashboard.py`."""

import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(_ROOT / "ui"))
sys.path.insert(0, str(_ROOT / "boat-platform" / "sdk" / "python"))

from boat.v1 import bus_pb2, frame_pb2, metrics_pb2  # noqa: E402


def _dashboard():
    try:
        import dashboard
        return dashboard
    except Exception as exc:  # pragma: no cover - environment dependent
        pytest.skip(f"cannot import dashboard: {exc}")


def test_metrics_snapshot_keeps_only_latest_per_name():
    dashboard = _dashboard()
    state = dashboard.DashboardState()
    state.push_metric(metrics_pb2.MetricPoint(name="can.vcan0.rx_dropped", value=1, tick=10))
    state.push_metric(metrics_pb2.MetricPoint(name="event_bus.dropped", value=2, tick=11))
    state.push_metric(metrics_pb2.MetricPoint(name="can.vcan0.rx_dropped", value=3, tick=12))

    points = state.metrics_snapshot()
    assert [point["name"] for point in points] == [
        "can.vcan0.rx_dropped",
        "event_bus.dropped",
    ]
    assert points[0]["value"] == 3
    assert points[0]["tick"] == 12
    assert points[1]["value"] == 2


def test_api_metrics_returns_snapshot(monkeypatch):
    dashboard = _dashboard()
    state = dashboard.DashboardState()
    state.push_metric(metrics_pb2.MetricPoint(name="event_bus.dropped", value=7, tick=42))
    monkeypatch.setattr(dashboard, "dash", state)

    payload = dashboard.api_metrics()
    assert payload["total"] == 1
    assert payload["points"][0]["name"] == "event_bus.dropped"
    assert payload["points"][0]["value"] == 7


def test_metrics_of_an_old_gateway_disappear_after_a_reconnect():
    state = _dashboard().DashboardState()
    state.push_metric(metrics_pb2.MetricPoint(name="can.vcan0.rx_dropped", value=0))
    assert state.metrics_live
    state.metrics_live = False  # stream lost
    state.push_metric(metrics_pb2.MetricPoint(name="can.vcan1.rx_dropped", value=0))
    assert [point["name"] for point in state.metrics_snapshot()] == ["can.vcan1.rx_dropped"]


@pytest.mark.parametrize("name, value, text, bad", [
    ("can.vcan0.rx_dropped", 1, "1", True),
    ("can.vcan0.rx_dropped", 0, "0", False),
    ("can.can0.device_rx_errors", 2, "2", True),
    ("can.can0.error_frames", 2, "2", True),
    ("can.can0.bus_off_events", 1, "1", True),
    ("event_store.write_errors", 1, "1", True),
    ("grpc.frame_subscribe.dropped", 5, "5", True),
    ("pdu.256.deadline_timeouts", 1, "1", True),
    ("can.can0.tec", 8, "8", False),
    ("vehicle.speed", 12.5, "12.5", False),
    ("can.vcan0.bus_state", -1, "n/a", False),
    ("can.can0.bus_state", 0, "ERROR_ACTIVE", False),
    ("can.can0.bus_state", 2, "ERROR_PASSIVE", True),
    ("can.can0.bus_state", 3, "BUS_OFF", True),
])
def test_metric_view(name, value, text, bad):
    assert _dashboard()._metric_view(name, float(value)) == (text, bad)


# ── polling (#126) ────────────────────────────────────────────────────────────

def _push(state, kind, i):
    if kind == "log":
        state.log(f"entry {i}")
    elif kind == "bus":
        state.push_bus_signal(bus_pb2.BusSignal(name=f"s{i}", number_value=i))
    else:
        bus_type = frame_pb2.Frame.CAN if kind == "can" else frame_pb2.Frame.ETHERNET
        getattr(state, f"push_{kind}_frame")(frame_pb2.Frame(bus_type=bus_type, iface="x", payload=b"\x01"))


@pytest.mark.parametrize("kind, key", [
    ("can", "frames"), ("eth", "frames"), ("bus", "signals"), ("log", "entries")])
def test_every_item_reaches_the_page(kind, key, monkeypatch):
    """Polling after each item used to lose every second one."""
    dashboard = _dashboard()
    state = dashboard.DashboardState()
    monkeypatch.setattr(dashboard, "dash", state)
    poll = getattr(dashboard, f"api_{kind}")

    received, since = [], 0
    for i in range(10):
        _push(state, kind, i)
        answer = poll(since)
        received += answer[key]
        since = answer["total"]
    assert [item["seq"] for item in received] == list(range(1, 11))
    assert poll(since)[key] == []
    # The page stayed open while the dashboard was restarted.
    assert len(poll(since + 1000)[key]) == 10
