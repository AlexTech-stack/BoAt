# Copyright 2026 Alexander Günther
# SPDX-License-Identifier: Apache-2.0

"""What the launcher agent reads from its host: running gateways, interface
types, test manifests and environments."""

import builtins
import importlib
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

_UI_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_UI_DIR))

import launcher  # noqa: E402
from control_panel import NodeInfo  # noqa: E402


@pytest.fixture
def agent(tmp_path, monkeypatch):
    import launcher_agent

    monkeypatch.setenv("BOAT_AGENT_STATE_FILE", str(tmp_path / "agent_state.json"))
    return importlib.reload(launcher_agent)


@pytest.fixture
def gateway(tmp_path):
    """A process that /proc reports as boat_gateway."""
    script = tmp_path / "boat_gateway"
    script.write_text(f"#!{shutil.which('sh')}\nread _\n")
    script.chmod(0o755)
    proc = subprocess.Popen([str(script)], stdin=subprocess.PIPE, cwd=tmp_path, env={
        "BOAT_CAN_INTERFACES": "vcan0,vcan1", "BOAT_GRPC_PORT": "50099",
        "BOAT_NODE_PLUGINS": './build/a.so?{"iface":"vcan0"},/opt/b.so,c.so'})
    assert Path(f"/proc/{proc.pid}/comm").read_text().strip() == "boat_gateway"
    yield proc
    proc.kill()
    proc.communicate()


def test_readable_gateway_is_listed_with_its_config(agent, gateway):
    row = agent._external_gateway_row(gateway.pid)
    assert row["grpc_port"] == 50099
    assert row["can_ifaces"] == ["vcan0", "vcan1"]
    assert row["config_error"] is None


def test_relative_plugin_paths_are_resolved_in_the_gateways_folder(agent, gateway, tmp_path):
    # The agent may start an adopted gateway again, from another folder.
    plugins = agent._external_gateway_row(gateway.pid)["node_plugins"]
    assert plugins == [
        {"path": str(tmp_path / "build/a.so"), "config": {"iface": "vcan0"}},
        {"path": "/opt/b.so", "config": {}},
        {"path": "c.so", "config": {}},  # dlopen() searches the library path
    ]


def test_unreadable_gateway_is_listed_but_not_adopted(agent, gateway, monkeypatch):
    real_open = builtins.open

    def deny_environ(file, *args, **kwargs):
        if str(file).endswith("/environ"):
            raise PermissionError(13, "Permission denied", str(file))
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", deny_environ)

    row = agent._external_gateway_row(gateway.pid)
    assert row["pid"] == gateway.pid
    assert row["grpc_port"] is None  # unknown, so not the default port either
    assert "cannot be read" in row["config_error"]

    with pytest.raises(HTTPException) as err:
        agent.api_adopt_instance(f"external:{gateway.pid}", agent.AdoptInstanceRequest())
    assert err.value.status_code == 409
    assert "cannot be read" in err.value.detail
    assert agent._registry.list() == []


@pytest.mark.parametrize("module_name", ["launcher", "launcher_agent"])
def test_interface_type_comes_from_the_kernel_not_the_name(agent, monkeypatch, module_name):
    links = [
        {"ifname": "vgui", "link_type": "ether", "linkinfo": {"info_kind": "veth"}},
        {"ifname": "myveth", "link_type": "ether", "linkinfo": {"info_kind": "bridge"}},
        {"ifname": "eth0", "link_type": "ether"},
        {"ifname": "vcan0", "link_type": "can", "linkinfo": {"info_kind": "vcan"}},
    ]
    module = {"launcher": launcher, "launcher_agent": agent}[module_name]
    monkeypatch.setattr(module.subprocess, "run", lambda *a, **k: SimpleNamespace(
        stdout=json.dumps(links), returncode=0))
    types = {i["name"]: i["type"] for i in module._list_interfaces()}
    assert types == {"vgui": "veth", "myveth": "ether", "eth0": "ether", "vcan0": "vcan"}


def test_manifest_environment_is_in_the_environment_list(agent):
    environments = {e["path"] for e in agent._discover_test_environments()}
    named = {m["environment_config"] for m in agent._discover_test_manifests()} - {""}
    assert named and named <= environments


def test_missing_manifest_environment_stays_as_written(agent, tmp_path):
    assert agent._manifest_environment(tmp_path / "m.json", "missing.json") == "missing.json"
    assert agent._manifest_environment(tmp_path / "m.json", "") == ""


def test_control_panel_logs_node_output_while_the_node_runs(tmp_path):
    script = tmp_path / "node.py"
    script.write_text("import time\nprint('hello from the node')\ntime.sleep(30)\n")
    node = NodeInfo(name="node", path=script, docstring="", interactive=False)

    def logged():
        return any("hello from the node" in e["text"] for e in node.get_log())

    node.start("localhost:1")
    try:
        deadline = time.monotonic() + 10
        while not logged() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert logged()
        assert node.running
    finally:
        node.process.kill()
        node.process.wait()
