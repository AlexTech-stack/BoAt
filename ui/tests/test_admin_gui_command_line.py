# Copyright 2026 Alexander Günther
# SPDX-License-Identifier: Apache-2.0

"""The Admin GUI's "equivalent command line" must work in a shell, and a line
that works in a shell must be accepted by "From command line" (#137)."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "admin_gui"))

from command_line import format_command_line, parse_command_line  # noqa: E402

INSTANCE = {
    "can_ifaces": ["vcan0", "vcan1"],
    "eth_ifaces": ["raw:veth0"],
    "grpc_port": 50060,
    "node_plugins": [
        {"path": "/opt/my plugins/can_tp.so",
         "config": {"iface": "vcan0", "name": "it's a test", "n": [1, 2]}},
        {"path": "/opt/probe.so", "config": {}},
    ],
    "tick_ms": 1,
    "tick_us": None,
    "gateway_bin": "/opt/my plugins/boat_gateway",
}


def test_format_and_parse_round_trip():
    assert parse_command_line(format_command_line(INSTANCE)) == INSTANCE


def test_shell_passes_the_plugin_config_on_unchanged():
    line = format_command_line({**INSTANCE, "gateway_bin": sys.executable})
    script = "import os; print(os.environ['BOAT_NODE_PLUGINS'])"
    out = subprocess.run(["sh", "-c", f'{line} -c "{script}"'],
                         capture_output=True, text=True, check=True).stdout
    config = json.dumps(INSTANCE["node_plugins"][0]["config"], separators=(",", ":"))
    assert out.strip() == f"/opt/my plugins/can_tp.so?{config},/opt/probe.so"


@pytest.mark.parametrize("plugins", [
    r"""'a.so?{"iface":"vcan0","x":1}'""",
    r"""a.so?{\"iface\":\"vcan0\",\"x\":1}""",
    r""" "a.so?{\"iface\": \"vcan0\", \"x\": 1}" """.strip(),
    r"""a.so?{"iface":"vcan0","x":1}""",    # shown by the GUI before v0.2.0
    r"""a.so?{"iface": "vcan0", "x": 1}""",
])
def test_quoted_and_unquoted_lines_are_accepted(plugins):
    parsed = parse_command_line(
        "BOAT_CAN_INTERFACES=vcan0 \\\n"
        f"  BOAT_NODE_PLUGINS={plugins} \\\n"
        "  ./boat_gateway\n")
    assert parsed["node_plugins"] == [{"path": "a.so", "config": {"iface": "vcan0", "x": 1}}]
    assert parsed["can_ifaces"] == ["vcan0"]
    assert parsed["gateway_bin"] == "./boat_gateway"


@pytest.mark.parametrize("line, message", [
    ("", "empty"),
    ("BOAT_CAN_INTERFACES=vcan0", "binary path"),
    ("BOAT_GRPC_PORT=abc ./boat_gateway", "BOAT_GRPC_PORT"),
    ("""BOAT_NODE_PLUGINS='a.so?{"iface":}' ./boat_gateway""", "a.so"),
])
def test_unusable_lines_are_rejected(line, message):
    with pytest.raises(ValueError, match=message):
        parse_command_line(line)


def test_unreadable_gateway_shows_the_reason():
    assert format_command_line({"config_error": "not readable"}) == "# not readable"
