# Copyright 2026 Alexander Günther
# SPDX-License-Identifier: Apache-2.0

"""The "equivalent command line" of a gateway instance: format and parse.

Kept free of Qt, so that the tests run without PySide6."""

from __future__ import annotations

import json
import shlex


def format_command_line(inst: dict) -> str:
    """The BOAT_* env vars + boat_gateway invocation that reproduces this
    instance from a shell -- lets a user copy what the admin GUI is doing
    into a script. Mirrors the env var names/format documented in
    boat-platform/README.md and AGENTS.md. Values are shell-quoted: without
    quotes the shell strips the ones inside a plugin's JSON config (#137)."""
    if inst.get("config_error"):
        return f"# {inst['config_error']}"
    parts = []
    if inst.get("can_ifaces"):
        parts.append("BOAT_CAN_INTERFACES=" + shlex.quote(",".join(inst["can_ifaces"])))
    if inst.get("eth_ifaces"):
        parts.append("BOAT_ETH_INTERFACES=" + shlex.quote(",".join(inst["eth_ifaces"])))
    parts.append(f"BOAT_GRPC_PORT={inst.get('grpc_port', 50051)}")
    node_plugins = inst.get("node_plugins") or []
    if node_plugins:
        plugin_parts = []
        for p in node_plugins:
            cfg = p.get("config") or {}
            entry = p.get("path", "")
            if cfg:
                entry += "?" + json.dumps(cfg, separators=(",", ":"))
            plugin_parts.append(entry)
        parts.append("BOAT_NODE_PLUGINS=" + shlex.quote(",".join(plugin_parts)))
    if inst.get("tick_ms"):
        parts.append(f"BOAT_NODE_TICK_MS={inst['tick_ms']}")
    if inst.get("tick_us"):
        parts.append(f"BOAT_NODE_TICK_US={inst['tick_us']}")
    parts.append(shlex.quote(inst.get("gateway_bin") or "./boat_gateway"))
    return " ".join(parts)


_KNOWN_ENV_VARS = {
    "BOAT_CAN_INTERFACES", "BOAT_ETH_INTERFACES", "BOAT_GRPC_PORT",
    "BOAT_NODE_PLUGINS", "BOAT_NODE_TICK_MS", "BOAT_NODE_TICK_US",
}


def _tokenize_command_line(text: str) -> list:
    """Split on whitespace, except inside {...}, and leave quotes alone. This
    is for a line without shell quoting, the form this app showed before
    v0.2.0: ...can_tp.so?{"iface": "vcan0"}"""
    tokens = []
    depth = 0
    current: list = []
    for ch in text:
        if ch == "{":
            depth += 1
            current.append(ch)
        elif ch == "}":
            depth = max(0, depth - 1)
            current.append(ch)
        elif ch.isspace() and depth == 0:
            if current:
                tokens.append("".join(current))
                current = []
        else:
            current.append(ch)
    if current:
        tokens.append("".join(current))
    return tokens


def _parse_plugins_value(value: str) -> list:
    """path?{json},path2?{json2},path3(no config) -- reverse of
    format_command_line()'s BOAT_NODE_PLUGINS construction. Splits on
    commas that are NOT inside a {...} span, since a plugin's own config
    can contain commas (multiple keys)."""
    parts = []
    depth = 0
    current: list = []
    for ch in value:
        if ch == "{":
            depth += 1
            current.append(ch)
        elif ch == "}":
            depth = max(0, depth - 1)
            current.append(ch)
        elif ch == "," and depth == 0:
            parts.append("".join(current))
            current = []
        else:
            current.append(ch)
    if current:
        parts.append("".join(current))

    plugins = []
    for part in parts:
        part = part.strip()
        if not part:
            continue
        if "?" in part:
            path, _, cfg_str = part.partition("?")
            try:
                cfg = json.loads(cfg_str)
            except json.JSONDecodeError as e:
                raise ValueError(f"invalid plugin config JSON for '{path}': {e}") from e
            plugins.append({"path": path, "config": cfg})
        else:
            plugins.append({"path": part, "config": {}})
    return plugins


def parse_command_line(text: str) -> dict:
    """Reverse of format_command_line() -- parse a pasted
    BOAT_CAN_INTERFACES=... BOAT_NODE_PLUGINS=... ./boat_gateway line back
    into New/Edit-Instance-dialog fields. Raises ValueError with a clear
    message on anything it can't make sense of.

    The line is read the way a shell reads it. If that fails, it is tried
    again without shell quoting (see _tokenize_command_line())."""
    text = text.replace("\\\n", " ").strip()
    if not text:
        raise ValueError("empty command line")
    try:
        return _parse_tokens(shlex.split(text))
    except ValueError as shell_error:
        try:
            return _parse_tokens(_tokenize_command_line(text))
        except ValueError:
            raise shell_error from None


def _parse_tokens(tokens: list) -> dict:
    result = {
        "can_ifaces": [], "eth_ifaces": [], "node_plugins": [],
        "grpc_port": None, "tick_ms": None, "tick_us": None, "gateway_bin": None,
    }
    for tok in tokens:
        key, sep, value = tok.partition("=")
        if sep and key in _KNOWN_ENV_VARS:
            if key == "BOAT_CAN_INTERFACES":
                result["can_ifaces"] = [s for s in value.split(",") if s]
            elif key == "BOAT_ETH_INTERFACES":
                result["eth_ifaces"] = [s for s in value.split(",") if s]
            elif key == "BOAT_GRPC_PORT":
                try:
                    result["grpc_port"] = int(value)
                except ValueError as e:
                    raise ValueError(f"BOAT_GRPC_PORT is not a valid integer: '{value}'") from e
            elif key == "BOAT_NODE_PLUGINS":
                result["node_plugins"] = _parse_plugins_value(value)
            elif key == "BOAT_NODE_TICK_MS":
                result["tick_ms"] = int(value) if value.isdigit() else None
            elif key == "BOAT_NODE_TICK_US":
                result["tick_us"] = int(value) if value.isdigit() else None
            continue
        if sep:
            # An unrecognized VAR=value token (some other env var prefix) --
            # skip it rather than mistaking it for the binary path.
            continue
        # First token with no '=' is the gateway binary; anything after is
        # ignored (trailing args aren't part of this format).
        result["gateway_bin"] = tok
        break

    if result["gateway_bin"] is None:
        raise ValueError("couldn't find the boat_gateway binary path "
                          "(expected as a token with no '=', e.g. at the end)")
    return result
