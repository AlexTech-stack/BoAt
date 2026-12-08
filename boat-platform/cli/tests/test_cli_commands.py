# Copyright 2026 Alexander Günther
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

import json
import re
import struct
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import can
import pytest
import grpc
from typer.testing import CliRunner

from boat.v1 import can_tp_pb2, fault_pb2, frame_pb2, metrics_pb2
from boat_cli import completions, stream
from boat_cli.main import app

runner = CliRunner()


def _fake_client() -> SimpleNamespace:
    simulation = SimpleNamespace(
        CreateSimulation=Mock(return_value=SimpleNamespace(simulation=SimpleNamespace(simulation_id="sim-1", state=1, tick=0))),
        StartSimulation=Mock(return_value=SimpleNamespace(simulation=SimpleNamespace(state=1))),
        PauseSimulation=Mock(return_value=SimpleNamespace(simulation=SimpleNamespace(state=2))),
        StepSimulation=Mock(return_value=SimpleNamespace(simulation=SimpleNamespace(tick=12, state=1))),
        StopSimulation=Mock(return_value=SimpleNamespace(simulation=SimpleNamespace(state=3))),
        GetSimulationState=Mock(return_value=SimpleNamespace(simulation=SimpleNamespace(state=1))),
        ListSimulations=Mock(return_value=SimpleNamespace(simulations=[SimpleNamespace(simulation_id="sim-1", state=1)])),
        WatchSimulation=Mock(return_value=[]),
    )
    scenario = SimpleNamespace(
        CreateScenario=Mock(return_value=SimpleNamespace(scenario=SimpleNamespace(scenario_id="scn-1", name="s", content="{}"))),
        GetScenario=Mock(return_value=SimpleNamespace(scenario=SimpleNamespace(scenario_id="scn-1", name="s", content="{}"))),
        ListScenarios=Mock(return_value=SimpleNamespace(scenarios=[SimpleNamespace(scenario_id="scn-1", name="s")])),
        DeleteScenario=Mock(return_value=SimpleNamespace(deleted=True)),
        ValidateScenario=Mock(return_value=SimpleNamespace(valid=True, issues=[])),
    )
    replay = SimpleNamespace(
        StartReplay=Mock(return_value=SimpleNamespace(accepted=True, replay_id="r1")),
        SeekReplay=Mock(return_value=SimpleNamespace(accepted=True)),
        StreamReplay=Mock(return_value=[]),
        PauseReplay=Mock(return_value=SimpleNamespace(accepted=True)),
        ResumeReplay=Mock(return_value=SimpleNamespace(accepted=True)),
        StopReplay=Mock(return_value=SimpleNamespace(accepted=True)),
        StartReplayFromEvents=Mock(return_value=SimpleNamespace(accepted=True, replay_id="r-evt")),
    )
    plugin = SimpleNamespace(
        RegisterPlugin=Mock(return_value=SimpleNamespace(plugin=SimpleNamespace(plugin_id="p1", name="plug", version="1.0", loaded=True, config_json=""))),
        ListPlugins=Mock(return_value=SimpleNamespace(plugins=[SimpleNamespace(plugin_id="p1", name="plug", loaded=True, config_json="")])),
        GetPluginInfo=Mock(return_value=SimpleNamespace(plugin=SimpleNamespace(plugin_id="p1", name="plug", version="1.0", loaded=True, config_json=""))),
        UnloadPlugin=Mock(return_value=SimpleNamespace(unloaded=True)),
    )
    node_plugin = SimpleNamespace(
        ListNodePlugins=Mock(return_value=SimpleNamespace(plugins=[
            SimpleNamespace(plugin_id="./can_tp.so?iface=vcan0", name="./can_tp.so?iface=vcan0",
                            loaded=True, config_json='{"iface":"vcan0"}'),
        ])),
        GetNodePluginInfo=Mock(return_value=SimpleNamespace(plugin=SimpleNamespace(
            plugin_id="./can_tp.so?iface=vcan0", name="./can_tp.so?iface=vcan0",
            version="unknown", loaded=True, config_json='{"iface":"vcan0"}'))),
        UnloadNodePlugin=Mock(return_value=SimpleNamespace(unloaded=True)),
    )
    can_tp_stream = Mock()
    can_tp_stream.__iter__ = Mock(return_value=iter([]))
    can_tp_stream.cancel = Mock()
    can_tp = SimpleNamespace(
        Configure=Mock(return_value=SimpleNamespace(ok=True, iface="vcan0")),
        Send=Mock(return_value=SimpleNamespace(result=can_tp_pb2.SEND_RESULT_SINGLE_FRAME)),
        RemoveSession=Mock(return_value=SimpleNamespace(ok=True)),
        Subscribe=Mock(return_value=can_tp_stream),
        SubscribeErrors=Mock(return_value=can_tp_stream),
        ListSessions=Mock(return_value=SimpleNamespace(sessions=[
            SimpleNamespace(iface="vcan0", nsdu_id=0x7E0, source_addr=0x7E0, target_addr=0x7E8,
                            block_size=0, st_min=0, can_dlc=8, extended_addressing=False,
                            n_bs_ms=1000, n_cr_ms=1000, brs=False, pad_byte=0xCC,
                            addressing_mode=can_tp_pb2.CANTP_ADDR_NORMAL, address_byte=0,
                            rx_state="IDLE", tx_state="IDLE"),
        ])),
    )
    fault = SimpleNamespace(
        InjectFault=Mock(return_value=fault_pb2.InjectFaultResponse(
            fault=fault_pb2.FaultEvent(
                fault_id="fault-1", simulation_id="sim-1", target="speed",
                type=fault_pb2.FAULT_TYPE_SIGNAL_STUCK, tick=10, end_tick=20,
                magnitude=42.5,
            ),
        )),
        ListFaults=Mock(return_value=fault_pb2.ListFaultsResponse(faults=[
            fault_pb2.FaultEvent(
                fault_id="fault-1", simulation_id="sim-1", target="speed",
                type=fault_pb2.FAULT_TYPE_SIGNAL_STUCK, tick=10, end_tick=20,
                magnitude=42.5,
            ),
        ])),
    )
    metrics = SimpleNamespace(
        GetMetrics=Mock(return_value=metrics_pb2.MetricsResponse(points=[
            metrics_pb2.MetricPoint(name="can.vcan0.rx_dropped", value=3.0, tick=12),
        ])),
        StreamMetrics=Mock(return_value=iter([
            metrics_pb2.MetricPoint(name="can.vcan0.rx_dropped", value=3.0, tick=12),
        ])),
    )
    # No `can`/`ethernet`: BoAtClient no longer exposes them, and a fake that
    # offers attributes the real client lacks lets a test pass against code
    # that would fail in production. Tests needing FrameService set .frame
    # themselves.
    return SimpleNamespace(
        simulation=simulation, scenario=scenario, replay=replay, plugin=plugin,
        node_plugin=node_plugin, can_tp=can_tp, fault=fault, metrics=metrics,
        close=lambda: None,
    )


def test_sim_commands_call_expected_methods() -> None:
    fake_client = _fake_client()
    with patch("boat_cli.main.BoAtClient", return_value=fake_client):
        assert runner.invoke(app, ["sim", "create", "--scenario", "s1"]).exit_code == 0
        assert runner.invoke(app, ["sim", "start", "sim-1"]).exit_code == 0
        assert runner.invoke(app, ["sim", "pause", "sim-1"]).exit_code == 0
        assert runner.invoke(app, ["sim", "step", "sim-1", "--ticks", "12"]).exit_code == 0
        assert runner.invoke(app, ["sim", "stop", "sim-1"]).exit_code == 0
        assert runner.invoke(app, ["sim", "state", "sim-1"]).exit_code == 0
        assert runner.invoke(app, ["sim", "list"]).exit_code == 0
        assert runner.invoke(app, ["sim", "watch", "sim-1"]).exit_code == 0

    assert fake_client.simulation.CreateSimulation.called
    assert fake_client.simulation.StartSimulation.called
    assert fake_client.simulation.PauseSimulation.called
    assert fake_client.simulation.StepSimulation.called
    assert fake_client.simulation.StopSimulation.called
    assert fake_client.simulation.GetSimulationState.called
    assert fake_client.simulation.ListSimulations.called
    assert fake_client.simulation.WatchSimulation.called


def test_scenario_commands_call_expected_methods(tmp_path) -> None:
    fake_client = _fake_client()
    scenario_file = tmp_path / "scenario.json"
    scenario_file.write_text("{}", encoding="utf-8")

    with patch("boat_cli.main.BoAtClient", return_value=fake_client):
        assert runner.invoke(app, ["scenario", "create", "--file", str(scenario_file)]).exit_code == 0
        assert runner.invoke(app, ["scenario", "get", "scn-1"]).exit_code == 0
        assert runner.invoke(app, ["scenario", "list"]).exit_code == 0
        assert runner.invoke(app, ["scenario", "delete", "scn-1"]).exit_code == 0
        assert runner.invoke(app, ["scenario", "validate", "--file", str(scenario_file)]).exit_code == 0

    assert fake_client.scenario.CreateScenario.called
    assert fake_client.scenario.GetScenario.called
    assert fake_client.scenario.ListScenarios.called
    assert fake_client.scenario.DeleteScenario.called
    assert fake_client.scenario.ValidateScenario.called


def test_replay_and_plugin_commands_call_expected_methods() -> None:
    fake_client = _fake_client()
    with patch("boat_cli.main.BoAtClient", return_value=fake_client):
        assert runner.invoke(app, ["replay", "start", "--trace", "trace-1"]).exit_code == 0
        assert runner.invoke(app, ["replay", "seek", "--tick", "10", "--replay-id", "r1"]).exit_code == 0
        assert runner.invoke(app, ["replay", "stream", "--trace", "trace-1"]).exit_code == 0
        assert runner.invoke(app, ["plugin", "register", "--path", "libdemo.so"]).exit_code == 0
        assert runner.invoke(app, ["plugin", "list"]).exit_code == 0
        assert runner.invoke(app, ["plugin", "info", "p1"]).exit_code == 0
        # No --scope -> defaults to "sim", unchanged from before node scope existed.
        assert runner.invoke(app, ["plugin", "unload", "p1"]).exit_code == 0

    assert fake_client.replay.StartReplay.called
    assert fake_client.replay.SeekReplay.called
    assert fake_client.replay.StreamReplay.called
    assert fake_client.plugin.RegisterPlugin.called
    assert fake_client.plugin.ListPlugins.called
    assert fake_client.plugin.GetPluginInfo.called
    assert fake_client.plugin.UnloadPlugin.called
    # `plugin list` merges both PluginManager scopes into one table.
    assert fake_client.node_plugin.ListNodePlugins.called


def test_plugin_node_scope_commands() -> None:
    fake_client = _fake_client()
    with patch("boat_cli.main.BoAtClient", return_value=fake_client):
        info_result = runner.invoke(app, [
            "plugin", "info", "./can_tp.so?iface=vcan0", "--scope", "node",
        ])
        assert info_result.exit_code == 0
        assert fake_client.node_plugin.GetNodePluginInfo.called

        # Node unload requires --yes -- refused without it, client-side,
        # before even attempting the RPC.
        refused = runner.invoke(app, [
            "plugin", "unload", "./can_tp.so?iface=vcan0", "--scope", "node",
        ])
        assert refused.exit_code != 0
        assert not fake_client.node_plugin.UnloadNodePlugin.called

        confirmed = runner.invoke(app, [
            "plugin", "unload", "./can_tp.so?iface=vcan0", "--scope", "node", "--yes",
        ])
        assert confirmed.exit_code == 0
        assert fake_client.node_plugin.UnloadNodePlugin.called
        unload_request = fake_client.node_plugin.UnloadNodePlugin.call_args[0][0]
        assert unload_request.confirm is True


def test_plugin_invalid_scope_rejected() -> None:
    fake_client = _fake_client()
    with patch("boat_cli.main.BoAtClient", return_value=fake_client):
        result = runner.invoke(app, ["plugin", "info", "p1", "--scope", "bogus"])

    assert result.exit_code != 0
    assert not fake_client.plugin.GetPluginInfo.called
    assert not fake_client.node_plugin.GetNodePluginInfo.called


def test_can_tp_commands_call_expected_methods() -> None:
    fake_client = _fake_client()
    with patch("boat_cli.main.BoAtClient", return_value=fake_client):
        assert runner.invoke(app, [
            "can-tp", "configure", "--nsdu-id", "0x7E0",
            "--source-addr", "0x7E0", "--target-addr", "0x7E8",
            "--bs", "0", "--stmin", "0",
        ]).exit_code == 0
        assert runner.invoke(app, [
            "can-tp", "send", "--nsdu-id", "0x7E0", "--data", "0123",
        ]).exit_code == 0

    # send must call Configure() exactly zero times -- this is the actual bug
    # fix: send used to silently re-Configure with default (0/0 -> nsdu_id)
    # addresses on every call, creating a second, wrong session.
    assert fake_client.can_tp.Configure.call_count == 1
    assert fake_client.can_tp.Send.called

    # The single-frame gate that used to reject small payloads must stay gone.
    send_request = fake_client.can_tp.Send.call_args[0][0]
    assert send_request.data == bytes.fromhex("0123")
    assert send_request.nsdu_id == 0x7E0


def test_can_tp_configure_requires_source_and_target_addr() -> None:
    # The single-ID auto-fallback (both addresses default to nsdu_id) is
    # gone -- both flags are now required CLI options.
    fake_client = _fake_client()
    with patch("boat_cli.main.BoAtClient", return_value=fake_client):
        result = runner.invoke(app, ["can-tp", "configure", "--nsdu-id", "0x7E0"])

    assert result.exit_code != 0
    assert not fake_client.can_tp.Configure.called


def test_can_tp_remove_command() -> None:
    fake_client = _fake_client()
    with patch("boat_cli.main.BoAtClient", return_value=fake_client):
        result = runner.invoke(app, ["can-tp", "remove", "--nsdu-id", "0x7E0"])

    assert result.exit_code == 0
    assert fake_client.can_tp.RemoveSession.called
    remove_request = fake_client.can_tp.RemoveSession.call_args[0][0]
    assert remove_request.nsdu_id == 0x7E0


def test_can_tp_subscribe_command() -> None:
    fake_client = _fake_client()
    with patch("boat_cli.main.BoAtClient", return_value=fake_client):
        result = runner.invoke(app, [
            "can-tp", "subscribe", "--nsdu-id", "0x7E0", "--nsdu-id", "0x100",
        ])

    assert result.exit_code == 0
    assert fake_client.can_tp.Subscribe.called
    sub_request = fake_client.can_tp.Subscribe.call_args[0][0]
    assert list(sub_request.nsdu_ids) == [0x7E0, 0x100]


def test_can_tp_subscribe_errors_command() -> None:
    fake_client = _fake_client()
    with patch("boat_cli.main.BoAtClient", return_value=fake_client):
        result = runner.invoke(app, [
            "can-tp", "subscribe-errors", "--nsdu-id", "0x7E0", "--nsdu-id", "0x100",
        ])

    assert result.exit_code == 0
    assert fake_client.can_tp.SubscribeErrors.called
    sub_request = fake_client.can_tp.SubscribeErrors.call_args[0][0]
    assert list(sub_request.nsdu_ids) == [0x7E0, 0x100]


def test_can_tp_list_sessions() -> None:
    fake_client = _fake_client()
    with patch("boat_cli.main.BoAtClient", return_value=fake_client):
        result = runner.invoke(app, ["can-tp", "list-sessions"])

    assert result.exit_code == 0
    assert fake_client.can_tp.ListSessions.called
    # Default call lists across every loaded instance -- no iface filter.
    assert fake_client.can_tp.ListSessions.call_args[0][0].iface == ""
    assert "0x7E0" in result.output
    assert "vcan0" in result.output

    fake_client2 = _fake_client()
    with patch("boat_cli.main.BoAtClient", return_value=fake_client2):
        result2 = runner.invoke(app, ["can-tp", "list-sessions", "--iface", "vcan1"])

    assert result2.exit_code == 0
    assert fake_client2.can_tp.ListSessions.call_args[0][0].iface == "vcan1"


def test_can_tp_iface_flag_is_threaded_into_requests() -> None:
    # --iface used to be a client-side post-hoc check; it must now be sent
    # on the wire so the gateway can select among multiple loaded instances.
    fake_client = _fake_client()
    with patch("boat_cli.main.BoAtClient", return_value=fake_client):
        assert runner.invoke(app, [
            "can-tp", "configure", "--nsdu-id", "0x7E0",
            "--source-addr", "0x7E0", "--target-addr", "0x7E8",
            "--iface", "vcan1",
        ]).exit_code == 0
        assert runner.invoke(app, [
            "can-tp", "send", "--nsdu-id", "0x7E0",
            "--data", "0123", "--iface", "vcan1",
        ]).exit_code == 0

    configure_request = fake_client.can_tp.Configure.call_args[0][0]
    assert configure_request.iface == "vcan1"
    send_request = fake_client.can_tp.Send.call_args[0][0]
    assert send_request.iface == "vcan1"


def test_can_tp_configure_reports_ambiguous_instance_error() -> None:
    fake_client = _fake_client()

    class _AmbiguousError(grpc.RpcError):
        def code(self):
            return grpc.StatusCode.FAILED_PRECONDITION

        def details(self):
            return "multiple CanTp instances loaded (vcan0, vcan1); specify --iface to disambiguate"

    fake_client.can_tp.Configure = Mock(side_effect=_AmbiguousError())

    with patch("boat_cli.main.BoAtClient", return_value=fake_client):
        result = runner.invoke(app, [
            "can-tp", "configure", "--nsdu-id", "0x7E0",
            "--source-addr", "0x7E0", "--target-addr", "0x7E8",
        ])

    assert result.exit_code != 0
    assert "specify --iface to disambiguate" in result.output


def test_can_tp_send_reports_rpc_error() -> None:
    fake_client = _fake_client()

    class _FakeRpcError(grpc.RpcError):
        def code(self):
            return grpc.StatusCode.FAILED_PRECONDITION

        def details(self):
            return "no N-SDU connection configured for nsdu_id=0x7e0; call Configure first"

    fake_client.can_tp.Send = Mock(side_effect=_FakeRpcError())

    with patch("boat_cli.main.BoAtClient", return_value=fake_client):
        result = runner.invoke(app, [
            "can-tp", "send", "--nsdu-id", "0x7E0", "--data", "0123",
        ])

    assert result.exit_code != 0
    assert "FAILED_PRECONDITION" in result.output


def test_new_replay_commands_call_expected_methods() -> None:
    fake_client = _fake_client()
    with patch("boat_cli.main.BoAtClient", return_value=fake_client):
        assert runner.invoke(app, ["replay", "pause", "--replay-id", "r1"]).exit_code == 0
        assert runner.invoke(app, ["replay", "resume", "--replay-id", "r1"]).exit_code == 0
        assert runner.invoke(app, ["replay", "stop", "--replay-id", "r1"]).exit_code == 0
        assert runner.invoke(app, [
            "replay", "from-events", "--sim-id", "sim-1",
            "--speed", "accelerated", "--multiplier", "2.0",
        ]).exit_code == 0
        assert runner.invoke(app, [
            "replay", "start", "--trace", "t1",
            "--speed", "step", "--multiplier", "3.0", "--sim-id", "s1",
        ]).exit_code == 0

    assert fake_client.replay.PauseReplay.called
    assert fake_client.replay.ResumeReplay.called
    assert fake_client.replay.StopReplay.called
    assert fake_client.replay.StartReplayFromEvents.called


def test_trace_replay_rejects_pcap(tmp_path) -> None:
    pcap_file = tmp_path / "capture.pcap"
    pcap_file.write_bytes(b"")

    result = runner.invoke(app, ["trace", "replay", str(pcap_file)])

    assert result.exit_code != 0
    assert "boat replay import" in result.output


def _declared_options(*command_path: str) -> set[str]:
    """Every option string a command actually declares.

    Asserted against instead of `--help` output on purpose. The rendered help is
    produced by Typer via Rich and its layout varies with the installed
    click/rich versions and the Python version -- this test used to read the
    rendered text and failed on CI's Python 3.11 with four flags absent from the
    panel and `file` showing another parameter's description, while passing
    locally on 3.14. The flag *set* is the contract; its rendering is not.
    """
    import typer.main

    cmd = typer.main.get_command(app)
    for name in command_path:
        cmd = cmd.commands[name]  # type: ignore[attr-defined]
    return {opt for param in cmd.params for opt in param.opts}


def test_trace_replay_has_no_server_side_or_ethernet_flags() -> None:
    declared = _declared_options("trace", "replay")

    for removed_flag in (
        "--server-side", "--ip-filter", "--ip-map", "--ethertype",
        "--protocol", "--src-ip-filter", "--dst-ip-filter", "--src-port",
        "--dst-port", "--replay-src-ip", "--replay-dst-ip",
        "--replay-src-mac", "--replay-dst-mac", "--mac-map",
    ):
        assert removed_flag not in declared, f"{removed_flag} should have been removed"
    for kept_flag in ("--buses", "--speed", "--loop", "--sim-id", "--verbose", "--channel", "--id"):
        assert kept_flag in declared, f"{kept_flag} should still be present"


def test_trace_replay_help_renders_without_error() -> None:
    """Separate, deliberately weak check on the rendered help.

    Kept so a help-rendering crash is still caught, but it asserts only that
    `--help` exits cleanly and names the command -- not which flags appear in
    which panel, which is what made the previous version environment-dependent.
    """
    result = runner.invoke(app, ["trace", "replay", "--help"])

    assert result.exit_code == 0
    assert "trace replay" in result.output


def test_replay_import_reports_correct_frame_count(tmp_path) -> None:
    asc_file = tmp_path / "sample.asc"
    with can.ASCWriter(str(asc_file)) as writer:
        writer.on_message_received(can.Message(arbitration_id=0x100, data=[1, 2, 3, 4], channel=1))
        writer.on_message_received(can.Message(arbitration_id=0x200, data=[5, 6, 7, 8], channel=1))
        writer.on_message_received(can.Message(arbitration_id=0x300, data=[9, 10], channel=1))

    fake_client = _fake_client()
    fake_client.replay = SimpleNamespace(
        **vars(fake_client.replay),
        ImportTraceDataStream=Mock(return_value=SimpleNamespace(accepted=True)),
    )

    with patch("boat_cli.main.BoAtClient", return_value=fake_client):
        result = runner.invoke(app, ["replay", "import", str(asc_file), "--trace-id", "t-count"])

    assert result.exit_code == 0
    assert fake_client.replay.ImportTraceDataStream.called
    chunks = list(fake_client.replay.ImportTraceDataStream.call_args[0][0])
    assert chunks[0].trace_id == "t-count"
    assert chunks[0].format == "ASC"
    uploaded = b"".join(chunk.data for chunk in chunks[1:])

    # Independently verify the actual record count by walking the same
    # length-prefixed stream the fix is supposed to parse correctly.
    expected_frames = 0
    off = 0
    while off + 4 <= len(uploaded):
        (record_len,) = struct.unpack_from("<I", uploaded, off)
        off += 4 + record_len
        expected_frames += 1
    assert expected_frames == 3

    assert "3" in result.output


def test_trace_replay_applies_id_filter_and_shows_it_in_banner(tmp_path) -> None:
    # `boat trace replay` does NOT go through the CLI's injected BoAtClient --
    # TraceReplayer opens its own gRPC stub via _get_stub(), so that (not
    # boat_cli.main.BoAtClient) is what must be mocked here.
    asc_file = tmp_path / "mixed.asc"
    with can.ASCWriter(str(asc_file)) as writer:
        writer.on_message_received(can.Message(arbitration_id=0x583, data=[1], channel=4))
        writer.on_message_received(can.Message(arbitration_id=0x100, data=[2], channel=4))
        writer.on_message_received(can.Message(arbitration_id=0x583, data=[3], channel=4))
        writer.on_message_received(can.Message(arbitration_id=0x200, data=[4], channel=4))

    fake_stub = Mock()
    fake_stub.SendFrame = Mock(return_value=SimpleNamespace(accepted=True))

    with patch("boat.trace_replay.TraceReplayer._get_stub", return_value=fake_stub):
        result = runner.invoke(app, [
            "trace", "replay", str(asc_file),
            "--channel", "4", "--id", "0x583", "--buses", "vcan0", "--speed", "0",
        ])

    assert result.exit_code == 0
    assert "0x583" in result.output  # banner echoes the applied id filter

    # Unified Frame: the CAN id is under .can, not on the frame itself.
    sent_ids = [call.args[0].frame.can.can_id for call in fake_stub.SendFrame.call_args_list]
    assert sent_ids == [0x583, 0x583]


def test_replay_stream_shows_progress_without_verbose() -> None:
    fake_client = _fake_client()
    fake_events = [SimpleNamespace(tick=1000 + i * 200, payload=b"x") for i in range(3)]
    fake_client.replay.StreamReplay = Mock(return_value=fake_events)

    with patch("boat_cli.main.BoAtClient", return_value=fake_client):
        result = runner.invoke(app, ["replay", "stream", "--trace", "t1"])

    assert result.exit_code == 0
    assert "Streaming..." in result.output
    assert "Done — 3 frame(s)." in result.output
    assert "payload=" not in result.output  # that detail is verbose-only


def test_replay_stream_verbose_shows_per_frame_detail() -> None:
    fake_client = _fake_client()
    fake_events = [SimpleNamespace(tick=1000, payload=b"\xde\xad\xbe\xef")]
    fake_client.replay.StreamReplay = Mock(return_value=fake_events)

    with patch("boat_cli.main.BoAtClient", return_value=fake_client):
        result = runner.invoke(app, ["replay", "stream", "--trace", "t1", "--verbose"])

    assert result.exit_code == 0
    assert "tick=1000" in result.output
    assert "payload=deadbeef" in result.output
    assert "Streaming..." not in result.output  # progress counter is non-verbose-only


def test_frame_send_brs_flag() -> None:
    fake_client = _fake_client()
    fake_client.frame = SimpleNamespace(SendFrame=Mock(return_value=SimpleNamespace(accepted=True)))
    fake_client.can = SimpleNamespace(ListBuses=Mock(return_value=SimpleNamespace(buses=[])))

    with patch("boat_cli.main.BoAtClient", return_value=fake_client):
        result = runner.invoke(app, [
            "frame", "send", "--bus-type", "canfd", "--iface", "can0",
            "--can-id", "0x123", "--data", "AABB", "--brs",
        ])

    assert result.exit_code == 0
    sent_frame = fake_client.frame.SendFrame.call_args[0][0].frame
    assert sent_frame.can.flags == 0x05  # FDF (0x04) | BRS (0x01)


def test_frame_send_brs_ignored_for_classic_can() -> None:
    fake_client = _fake_client()
    fake_client.frame = SimpleNamespace(SendFrame=Mock(return_value=SimpleNamespace(accepted=True)))
    fake_client.can = SimpleNamespace(ListBuses=Mock(return_value=SimpleNamespace(buses=[])))

    with patch("boat_cli.main.BoAtClient", return_value=fake_client):
        result = runner.invoke(app, [
            "frame", "send", "--bus-type", "can", "--iface", "can0",
            "--can-id", "0x123", "--data", "AABB", "--brs",
        ])

    assert result.exit_code == 0
    sent_frame = fake_client.frame.SendFrame.call_args[0][0].frame
    assert sent_frame.can.flags == 0  # --brs has no effect without CANFD
    assert "only applies to" in result.output


def test_frame_send_rejects_tcp_client_side() -> None:
    fake_client = _fake_client()
    fake_client.frame = SimpleNamespace(SendFrame=Mock())

    with patch("boat_cli.main.BoAtClient", return_value=fake_client):
        result = runner.invoke(app, ["frame", "send", "--bus-type", "tcp", "--data", "AA"])

    assert result.exit_code != 0
    assert "does not support TCP" in result.output
    # Rejected client-side -- never even attempts the RPC.
    assert not fake_client.frame.SendFrame.called





# ── trace score ────────────────────────────────────────────────────────────────


def _write_score_log(tmp_path, frames: int = 200):
    """A candump log with one ID: app ramp + counter nibble + SUM8 byte."""
    lines = []
    for i in range(frames):
        p = bytes([(i * 3) % 256, 3, 1, 4, 1, 5, i % 16])
        p += bytes([(-sum(p)) & 0xFF])
        lines.append(f"({1000 + i * 0.01:.6f}) vcan0 12A#{p.hex().upper()}")
    path = tmp_path / "score.log"
    path.write_text("\n".join(lines) + "\n")
    return path


def test_trace_score_triage_only(tmp_path) -> None:
    path = _write_score_log(tmp_path)
    result = runner.invoke(app, ["trace", "score", str(path), "--triage-only"])
    assert result.exit_code == 0
    assert "stage-1 gate: worth the RE pass" in result.output
    assert "0x12A" in result.output
    # stage 2 must not have run
    assert "grade" not in result.output


def test_trace_score_full_run_produces_grade_and_buckets(tmp_path) -> None:
    path = _write_score_log(tmp_path)
    result = runner.invoke(app, ["--json", "trace", "score", str(path)])
    assert result.exit_code == 0
    payload = json.loads(result.output.strip().splitlines()[-1])
    assert payload["stage"] == 2
    assert payload["components"]["grade"] is not None
    msg = payload["messages"][0]
    assert msg["can_id"] == "0x12A"
    buckets = msg["bucket_bits"]
    # the counter nibble is functionally proven -> seq; the payload is live
    assert buckets["seq"] >= 4
    assert sum(buckets.values()) == 64


def test_trace_score_idle_bus_skips_stage_2(tmp_path) -> None:
    lines = [f"({1000 + i * 0.01:.6f}) vcan0 12A#0000000000000000"
             for i in range(100)]
    path = tmp_path / "idle.log"
    path.write_text("\n".join(lines) + "\n")
    result = runner.invoke(app, ["--json", "trace", "score", str(path)])
    assert result.exit_code == 0
    payload = json.loads(result.output.strip().splitlines()[-1])
    assert payload["stage"] == 1
    assert payload["worth_re_pass"] is False


def test_trace_score_missing_file() -> None:
    result = runner.invoke(app, ["trace", "score", "/nonexistent/x.log"])
    assert result.exit_code == 1


def test_trace_score_mask_flag_is_recorded(tmp_path) -> None:
    """A clean audit under a mask is not independent evidence, so whether
    the mask ran has to travel with the numbers."""
    path = _write_score_log(tmp_path)
    on = json.loads(runner.invoke(
        app, ["--json", "trace", "score", str(path)]
    ).output.strip().splitlines()[-1])
    off = json.loads(runner.invoke(
        app, ["--json", "trace", "score", str(path), "--no-mask"]
    ).output.strip().splitlines()[-1])
    assert on["search_mask_applied"] is True
    assert off["search_mask_applied"] is False


# ── frame list-ifaces / iface auto-pick, via FrameService.ListInterfaces ─────

def _iface_entry(name: str, bus_type, driver: str = "", state: str = "",
                 fd: bool = False):
    from boat.v1 import frame_pb2
    return frame_pb2.InterfaceInfo(iface=name, bus_type=bus_type, driver=driver,
                                   state=state, fd_support=fd)


def test_frame_list_ifaces_uses_frame_service() -> None:
    from boat.v1 import frame_pb2

    fake_client = _fake_client()
    fake_client.frame = SimpleNamespace(ListInterfaces=Mock(
        return_value=SimpleNamespace(interfaces=[
            _iface_entry("vcan0", frame_pb2.Frame.CAN, "vcan", "up", True),
            _iface_entry("veth0", frame_pb2.Frame.ETHERNET),
        ])))

    with patch("boat_cli.main.BoAtClient", return_value=fake_client):
        result = runner.invoke(app, ["frame", "list-ifaces"])

    assert result.exit_code == 0
    assert "vcan0" in result.output and "veth0" in result.output
    assert "CAN" in result.output and "ETHERNET" in result.output


def test_frame_send_auto_picks_iface_by_bus_type() -> None:
    """Regression: the nested enum accessor is Frame.BusType.Value, not
    Frame.Value -- getting it wrong raised AttributeError at request-build
    time, which no mock-free test covered."""
    from boat.v1 import frame_pb2

    fake_client = _fake_client()
    fake_client.frame = SimpleNamespace(
        SendFrame=Mock(return_value=SimpleNamespace(accepted=True)),
        ListInterfaces=Mock(return_value=SimpleNamespace(
            interfaces=[_iface_entry("vcan0", frame_pb2.Frame.CAN)])),
    )

    with patch("boat_cli.main.BoAtClient", return_value=fake_client):
        result = runner.invoke(app, [
            "frame", "send", "--bus-type", "can", "--can-id", "0x123", "--data", "AABB",
        ])

    assert result.exit_code == 0, result.output
    assert fake_client.frame.SendFrame.call_args[0][0].frame.iface == "vcan0"
    req = fake_client.frame.ListInterfaces.call_args[0][0]
    assert list(req.bus_types) == [frame_pb2.Frame.CAN]


def test_frame_send_auto_pick_handles_no_interfaces() -> None:
    fake_client = _fake_client()
    fake_client.frame = SimpleNamespace(
        SendFrame=Mock(return_value=SimpleNamespace(accepted=True)),
        ListInterfaces=Mock(return_value=SimpleNamespace(interfaces=[])),
    )

    with patch("boat_cli.main.BoAtClient", return_value=fake_client):
        result = runner.invoke(app, [
            "frame", "send", "--bus-type", "can", "--can-id", "0x1", "--data", "AA",
        ])

    # Empty iface reaches the gateway, which is what rejects it -- the CLI must
    # not crash while building the request.
    assert fake_client.frame.SendFrame.call_args[0][0].frame.iface == ""


def test_fault_commands_call_expected_methods() -> None:
    fake_client = _fake_client()
    with patch("boat_cli.main.BoAtClient", return_value=fake_client):
        injected = runner.invoke(app, [
            "fault", "inject", "speed",
            "--type", "stuck",
            "--tick", "10",
            "--end-tick", "20",
            "--magnitude", "42.5",
            "--simulation-id", "sim-1",
        ])
        listed = runner.invoke(app, ["fault", "list", "--simulation-id", "sim-1"])

    assert injected.exit_code == 0, injected.output
    assert listed.exit_code == 0, listed.output
    request = fake_client.fault.InjectFault.call_args[0][0]
    assert request.target == "speed"
    assert request.type == fault_pb2.FAULT_TYPE_SIGNAL_STUCK
    assert request.tick == 10
    assert request.end_tick == 20
    assert request.magnitude == 42.5
    assert request.simulation_id == "sim-1"
    assert fake_client.fault.ListFaults.called


def test_fault_inject_rejects_unknown_type() -> None:
    fake_client = _fake_client()
    with patch("boat_cli.main.BoAtClient", return_value=fake_client):
        result = runner.invoke(app, [
            "fault", "inject", "speed", "--type", "not-a-fault", "--tick", "10",
        ])

    assert result.exit_code == 1
    assert "unknown fault type" in result.output
    assert not fake_client.fault.InjectFault.called


def test_metrics_commands_call_expected_methods() -> None:
    fake_client = _fake_client()
    with patch("boat_cli.main.BoAtClient", return_value=fake_client):
        snapshot = runner.invoke(app, ["metrics", "get"])
        streamed = runner.invoke(app, ["metrics", "watch"])

    assert snapshot.exit_code == 0, snapshot.output
    assert streamed.exit_code == 0, streamed.output
    assert fake_client.metrics.GetMetrics.called
    assert fake_client.metrics.StreamMetrics.called


# ── Rendered-help probe ────────────────────────────────────────────────────────
#
# Deliberately asserts on Typer's *rendered* --help, which the tests above
# avoid. It exists to answer one open question (N11 in
# backlog/release_readiness_audit.md): on CI's Python 3.11, `boat trace replay
# --help` came back with --buses/--speed/--loop/--sim-id absent from the panel
# and the `file` argument showing --sim-id's description, while the same Typer
# 0.27.2 / Click 8.5.0 / Rich 15.0.0 combination rendered every flag on 3.14.
#
# If help really drops flags on the floor interpreter declared by
# requires-python, every user installing there gets wrong --help, so this is
# worth a test that fails loudly rather than a note in a backlog file. The
# option-heaviest commands are probed, because a rendering fault that drops four
# consecutive rows is unlikely to be confined to one command.

_HELP_PROBE_COMMANDS = [
    ("pdu", "route"),
    ("can-tp", "configure"),
    ("replay", "import"),
    ("frame", "send"),
    ("fault", "inject"),
    ("metrics", "get"),
    ("trace", "replay"),
]


def _version_context() -> str:
    import sys
    import click
    import rich
    import typer

    return (
        f"python={sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro} "
        f"typer={typer.__version__} click={click.__version__} rich={rich.__version__}"
    )


@pytest.mark.parametrize("command_path", _HELP_PROBE_COMMANDS, ids=lambda p: " ".join(p))
def test_rendered_help_shows_every_declared_long_option(command_path) -> None:
    declared = {opt for opt in _declared_options(*command_path) if opt.startswith("--")}
    assert declared, f"no long options found for {command_path!r} -- probe is miswired"

    result = runner.invoke(app, [*command_path, "--help"])
    assert result.exit_code == 0, f"--help exited {result.exit_code} ({_version_context()})"

    # Strip ANSI and collapse whitespace: Rich wraps long flags across lines and
    # pads with escape codes, so a naive substring check reports false missing.
    plain = re.sub(r"\x1b\[[0-9;]*m", "", result.output)
    plain = re.sub(r"\s+", " ", plain)
    # Rich may break a flag at a hyphen when the panel is narrow.
    dehyphenated = plain.replace("- ", "-")

    missing = sorted(
        opt for opt in declared
        if opt not in plain and opt not in dehyphenated
    )
    assert not missing, (
        f"{' '.join(command_path)} --help omitted {missing} of {sorted(declared)} "
        f"[{_version_context()}]\n--- rendered ---\n{plain}"
    )


def test_uncaught_rpc_error_is_one_line_not_a_traceback() -> None:
    """`replay start/seek/pause/resume/stop` have no per-command handler; a
    NOT_FOUND from the gateway used to escape as a Python traceback. The
    top-level group now formats any uncaught RpcError and exits 1."""
    fake_client = _fake_client()

    class _NotFound(grpc.RpcError):
        def code(self):
            return grpc.StatusCode.NOT_FOUND

        def details(self):
            return "trace id not found"

    fake_client.replay.StartReplay = Mock(side_effect=_NotFound())
    fake_client.replay.SeekReplay = Mock(side_effect=_NotFound())

    with patch("boat_cli.main.BoAtClient", return_value=fake_client):
        start = runner.invoke(app, ["replay", "start", "--trace", "missing"])
        seek = runner.invoke(app, ["replay", "seek", "--tick", "1", "--replay-id", "r"])

    for result in (start, seek):
        assert result.exit_code == 1
        assert "RPC error [NOT_FOUND]: trace id not found" in result.output
        assert "Traceback" not in result.output
        assert not isinstance(result.exception, grpc.RpcError)


# ── PDU database commands (#119) ─────────────────────────────────────────────

_CONFIG = Path(__file__).resolve().parents[2] / "config"
_EXAMPLE_DB = str(_CONFIG / "pdu_db_example.json")
_MULTI_BUS_DB = str(_CONFIG / "pdu_db_test.json")


def test_db_list_shows_every_message() -> None:
    for path in (_EXAMPLE_DB, _MULTI_BUS_DB):
        result = runner.invoke(app, ["db", "list", "--db", path], terminal_width=200)
        assert result.exit_code == 0, result.output
        for message in json.loads(Path(path).read_text())["messages"]:
            assert re.search(rf"\b{message['DbId']}\b", result.output)


def test_db_show() -> None:
    result = runner.invoke(app, ["db", "show", "--db", _EXAMPLE_DB, "--msg", "Motor_1", "--pack"])
    assert result.exit_code == 0, result.output
    assert "Motor_CAN" in result.output and "Packed InitValues (8 bytes)" in result.output

    result = runner.invoke(app, ["db", "show", "--db", _EXAMPLE_DB, "--msg", "Nope"])
    assert result.exit_code == 1 and "'Nope' not found" in result.output


def test_db_show_asks_for_the_bus_of_an_ambiguous_name() -> None:
    args = ["db", "show", "--db", _MULTI_BUS_DB, "--msg", "VehicleSpeed"]
    result = runner.invoke(app, args)
    assert result.exit_code == 1 and "Powertrain_CAN" in result.output

    result = runner.invoke(app, [*args, "--db-bus", "Powertrain_CAN"])
    assert result.exit_code == 0, result.output


def test_message_name_completion_filters_by_bus_type() -> None:
    ctx = SimpleNamespace(params={"db": _EXAMPLE_DB})
    types = {m["MessageName"]: m["BusType"] for m in json.loads(Path(_EXAMPLE_DB).read_text())["messages"]}
    for complete, wanted in ((completions.complete_can_msg_name, {"CAN", "CANFD"}),
                             (completions.complete_eth_msg_name, {"ETH"}),
                             (completions.complete_pdu_msg_name, {"ETH_PDU"})):
        assert sorted(complete(ctx, "")) == sorted(n for n, t in types.items() if t in wanted)


# ── boat frame subscribe (#121) ──────────────────────────────────────────────

def _subscribe(stream, *args: str, json_mode: bool = False):
    """Run `boat frame subscribe` on a fake stream; returns (result, requests)."""
    requests: list = []

    def open_stream(request):
        requests.append(request)
        return stream() if callable(stream) else iter(stream)

    client = SimpleNamespace(frame=SimpleNamespace(SubscribeFrames=open_stream))
    with patch("boat_cli.main.BoAtClient", return_value=client):
        result = runner.invoke(app, [*(["--json"] if json_mode else []), "frame", "subscribe", *args])
    return result, requests


_TIME_NS = 1_700_000_000_512_000_000
_TIME = datetime.fromtimestamp(1_700_000_000).strftime("%H:%M:%S") + ":512"
_CAN_FRAME = frame_pb2.Frame(
    bus_type=frame_pb2.Frame.CAN, iface="vcan0", timestamp_ns=_TIME_NS, payload=b"\xde\xad\xbe\xef",
    can=frame_pb2.CanMetadata(can_id=0x456, dlc=4))
_FD_FRAME = frame_pb2.Frame(
    bus_type=frame_pb2.Frame.CANFD, iface="vcan0", timestamp_ns=_TIME_NS, payload=b"\x01",
    can=frame_pb2.CanMetadata(can_id=0x123, dlc=1, flags=0x10 | 0x08 | 0x04 | 0x01))
_ETH_FRAME = frame_pb2.Frame(
    bus_type=frame_pb2.Frame.ETHERNET, iface="veth0", timestamp_ns=_TIME_NS, payload=b"\xde\xad",
    eth=frame_pb2.EthMetadata(src_mac=bytes.fromhex("020000000001"), dst_mac=bytes.fromhex("020000000002"),
                              ethertype=0x88B5, dst_ip=bytes([10, 0, 0, 1])))


def test_frame_subscribe_prints_all_metadata() -> None:
    result, _ = _subscribe([_CAN_FRAME, _FD_FRAME, _ETH_FRAME])
    assert result.exit_code == 0, result.output
    assert result.output.splitlines()[1:] == [
        f"{_TIME}  [CAN]       vcan0  0x456  dlc=4  DE AD BE EF",
        f"{_TIME}  [CANFD]     vcan0  0x00000123  dlc=1  flags=EXT,FD,BRS,SELF  01",
        f"{_TIME}  [ETHERNET]  veth0  02:00:00:00:00:01 -> 02:00:00:00:00:02  type=0x88B5  "
        "- -> 10.0.0.1  [2B]  DE AD",
    ]


def test_frame_subscribe_json_has_one_object_per_line() -> None:
    result, _ = _subscribe([_CAN_FRAME, _ETH_FRAME], json_mode=True)
    can_frame, eth_frame = map(json.loads, result.output.splitlines())
    assert can_frame == {"timestamp_ns": _TIME_NS, "bus_type": "CAN", "iface": "vcan0",
                         "payload": "DEADBEEF", "can_id": "0x456", "dlc": 4, "flags": []}
    assert eth_frame["src_mac"] == "02:00:00:00:00:01" and eth_frame["dst_ip"] == "10.0.0.1"


def test_frame_subscribe_rejects_unknown_bus_type() -> None:
    """An unknown name used to be ignored, which subscribed to everything."""
    result, requests = _subscribe([], "--bus-types", "eth")
    assert result.exit_code == 2 and "Unknown bus type: ETH" in result.output
    assert not requests
    result, requests = _subscribe([], "--bus-types", "can, ethernet")
    assert list(requests[0].bus_types) == [frame_pb2.Frame.CAN, frame_pb2.Frame.ETHERNET]


# ── streams that survive a gateway restart (#133) ────────────────────────────

class _StreamError(grpc.RpcError):
    def __init__(self, code=grpc.StatusCode.UNAVAILABLE):
        self._code = code

    def code(self):
        return self._code

    def details(self):
        return "gone"


def _streams(*runs):
    """Each opened stream yields the items of the next run and raises its error."""
    remaining = iter(runs)

    def open_stream():
        for item in next(remaining):
            if isinstance(item, Exception):
                raise item
            yield item

    return open_stream


def test_stream_continues_after_a_gateway_restart(monkeypatch) -> None:
    monkeypatch.setattr(stream, "_RETRY_S", 0.001)
    for code in (grpc.StatusCode.UNAVAILABLE, grpc.StatusCode.CANCELLED):
        result, requests = _subscribe(_streams(
            [_CAN_FRAME, _StreamError(code)], [_StreamError()], [_StreamError()], [_CAN_FRAME]))
        assert result.exit_code == 0, result.output
        assert len(requests) == 4
        assert result.output.count("DE AD BE EF") == 2
        assert result.output.count("Waiting up to 60 s") == 1
        assert result.output.count("Connected again.") == 1


def test_stream_gives_up(monkeypatch) -> None:
    monkeypatch.setattr(stream, "_RETRY_S", 0.001)
    endless = (run for run in [[_CAN_FRAME, _StreamError()], *([[_StreamError()]] * 10_000)])
    result, requests = _subscribe(_streams(*endless), "--reconnect-timeout", "0.05")
    assert result.exit_code == 1 and "RPC error [UNAVAILABLE]: gone" in result.output
    assert len(requests) > 2


def test_stream_does_not_wait_if_there_never_was_a_gateway() -> None:
    """TC_CLI_004: a wrong address must fail at once."""
    result, requests = _subscribe(_streams([_StreamError()]))
    assert result.exit_code == 1 and len(requests) == 1
    assert "Waiting" not in result.output


def test_stream_without_reconnect_and_with_other_errors() -> None:
    result, requests = _subscribe(_streams([_CAN_FRAME, _StreamError()]), "--reconnect-timeout", "0")
    assert result.exit_code == 1 and len(requests) == 1
    result, requests = _subscribe(_streams([_CAN_FRAME, _StreamError(grpc.StatusCode.INVALID_ARGUMENT)]))
    assert result.exit_code == 1 and len(requests) == 1


# ── simulation states (#122) ─────────────────────────────────────────────────

def test_sim_state_is_a_name_in_text_and_a_number_in_json() -> None:
    with patch("boat_cli.main.BoAtClient", return_value=_fake_client()) as factory:
        factory.return_value.simulation.WatchSimulation = Mock(return_value=[
            SimpleNamespace(simulation=SimpleNamespace(simulation_id="sim-1", tick=tick, state=2))
            for tick in (10, 20)])
        result = runner.invoke(app, ["sim", "watch", "sim-1"])
        assert result.output.splitlines() == ["sim-1  tick 10  RUNNING", "sim-1  tick 20  RUNNING"]
        result = runner.invoke(app, ["--json", "sim", "watch", "sim-1"])
        assert json.loads(result.output.splitlines()[0]) == [{"simulation_id": "sim-1", "tick": 10, "state": 2}]
        assert "IDLE" in runner.invoke(app, ["sim", "list"]).output


@pytest.mark.parametrize("name, content", [
    ("damaged.pcapng", b"\x0a\x0d\x0d\x0a\x1c\x00\x00\x00"),
    ("empty.blf", b""),
    ("garbage.blf", bytes(range(200))),
    ("bad_id.asc", b"date Mon Jan 1 00:00:00 2024\nbase hex timestamps absolute\n"
                   b" 0.1 1 ZZZ Rx d 1 00\n"),
    ("binary.asc", b"\xff\xfe\x80\x81" * 20),
])
def test_replay_import_reports_a_damaged_trace_in_one_line(tmp_path, name, content) -> None:
    trace = tmp_path / name
    trace.write_bytes(content)

    with patch("boat_cli.main.BoAtClient", return_value=_fake_client()):
        result = runner.invoke(app, ["replay", "import", str(trace), "--trace-id", "t"])

    assert result.exit_code == 1
    # Anything else than SystemExit would reach the user as a traceback.
    assert isinstance(result.exception, SystemExit)
    assert result.output.strip()


def test_tls_configuration_error_is_reported_in_one_line(monkeypatch) -> None:
    monkeypatch.setenv("BOAT_TLS", "1")
    monkeypatch.setenv("BOAT_TLS_CLIENT_CERT", "client.pem")
    monkeypatch.delenv("BOAT_TLS_CLIENT_KEY", raising=False)

    result = runner.invoke(app, ["frame", "list-ifaces"])

    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert "BOAT_TLS_CLIENT_KEY" in result.output


def test_replay_from_events_says_that_it_is_not_implemented() -> None:
    with patch("boat_cli.main.BoAtClient", return_value=_fake_client()):
        result = runner.invoke(app, ["replay", "from-events", "--sim-id", "sim-1"])

    assert "not implemented in this version" in " ".join(result.output.split())
