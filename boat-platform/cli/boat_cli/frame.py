# Copyright 2026 Alexander Günther
# SPDX-License-Identifier: Apache-2.0

"""CLI: boat frame send / subscribe — unified FrameService."""

from __future__ import annotations

import ipaddress
import json
import sys
from datetime import datetime
from typing import Annotated

import grpc
import typer

from boat.v1 import frame_pb2

from boat.client import BoAtClient

from .output import print_error
from .stream import DEFAULT_RECONNECT_TIMEOUT, ReconnectTimeout, follow

frame_app = typer.Typer()

_BUS_TYPES = {
    "CAN": frame_pb2.Frame.CAN,
    "CANFD": frame_pb2.Frame.CANFD,
    "ETHERNET": frame_pb2.Frame.ETHERNET,
    "TCP": frame_pb2.Frame.TCP,
    "PDU": frame_pb2.Frame.PDU,
}
_CAN_FLAGS = ((0x10, "EXT"), (0x20, "RTR"), (0x04, "FD"), (0x01, "BRS"), (0x02, "ESI"), (0x08, "SELF"))
_ETH_FLAGS = ((0x01, "SELF"),)


def _parse_hex(hex_str: str) -> bytes:
    cleaned = hex_str.replace(":", "").replace(" ", "")
    return bytes.fromhex(cleaned)


def _parse_int(value: str) -> int:
    if value.startswith("0x") or value.startswith("0X"):
        return int(value, 16)
    return int(value)


def _pick_iface(client: BoAtClient, bus_type: str) -> str:
    """Return the first registered gateway interface when none is specified."""
    want = bus_type.upper()
    if want == "CANFD":
        want = "CAN"
    if want not in ("CAN", "ETHERNET"):
        return ""
    try:
        resp = client.frame.ListInterfaces(frame_pb2.ListInterfacesRequest(
            bus_types=[frame_pb2.Frame.BusType.Value(want)]))
    except grpc.RpcError:
        return ""
    return resp.interfaces[0].iface if resp.interfaces else ""


@frame_app.command("send")
def send_frame(
    ctx: typer.Context,
    bus_type: str = typer.Option(
        ..., "--bus-type", "-b",
        help="CAN, CANFD, ETHERNET, or PDU (TCP is not supported here -- "
             "it's connection-oriented; use the TCP plugin instead)"),
    iface: str = typer.Option("", "--iface", "-i", help="Interface name (auto-selected if omitted)"),
    can_id: str = typer.Option("0", "--can-id", help="CAN identifier (decimal or 0x hex)"),
    brs: bool = typer.Option(False, "--brs", help="CAN FD Bit Rate Switch, --bus-type CANFD only "
                              "-- only meaningful if the bus has a data-phase bit rate configured"),
    data: str = typer.Option(..., "--data", "-d", help="Payload hex, e.g. AABBCCDD"),
    ethertype: str = typer.Option("0", "--ethertype", help="Ethernet EtherType (decimal or 0x hex)"),
    dst_mac: str = typer.Option("", "--dst-mac", help="Destination MAC (xx:xx:xx:xx:xx:xx), --bus-type ETHERNET only"),
    src_mac: str = typer.Option("", "--src-mac", help="Source MAC, --bus-type ETHERNET only"),
    dst_ip: str = typer.Option("", "--dst-ip", help="Destination IP, --bus-type ETHERNET only"),
    src_ip: str = typer.Option("", "--src-ip", help="Currently unused: --bus-type TCP is the only consumer, "
                               "and TCP is rejected by this command (see --bus-type)"),
    dst_port: str = typer.Option("0", "--dst-port", help="Currently unused: --bus-type TCP is the only consumer, "
                                  "and TCP is rejected by this command (see --bus-type)"),
    src_port: str = typer.Option("0", "--src-port", help="Currently unused: --bus-type TCP is the only consumer, "
                                  "and TCP is rejected by this command (see --bus-type)"),
    pdu_id: str = typer.Option("0", "--pdu-id", help="PDU identifier (decimal or 0x hex), --bus-type PDU only"),
) -> None:
    """Send a unified Frame via FrameService."""
    client = ctx.obj["client"]

    try:
        payload = _parse_hex(data)
    except ValueError as e:
        print_error(f"Invalid hex payload: {e}")
        sys.exit(1)

    try:
        can_id_int = _parse_int(can_id)
        ethertype_int = _parse_int(ethertype)
        pdu_id_int = _parse_int(pdu_id)
    except ValueError as e:
        print_error(f"Invalid numeric value: {e}")
        sys.exit(1)

    bt = _BUS_TYPES.get(bus_type.upper())
    if bt is None:
        print_error(f"Unknown bus type: {bus_type}. "
                     f"Valid: {', '.join(_BUS_TYPES)}")
        sys.exit(1)
    if bt == frame_pb2.Frame.TCP:
        print_error(
            "boat frame send does not support TCP -- it's connection-oriented, "
            "not a fire-and-forget frame. Use the TCP plugin's own connection "
            "API instead (`boat-platform/src/plugins/tcp/`)."
        )
        sys.exit(1)

    if not iface:
        iface = _pick_iface(client, bus_type)

    frame = frame_pb2.Frame()
    frame.bus_type = bt
    frame.iface = iface
    frame.payload = payload

    if bt in (frame_pb2.Frame.CAN, frame_pb2.Frame.CANFD):
        frame.can.can_id = can_id_int
        frame.can.dlc = len(payload)
        is_fd = bt == frame_pb2.Frame.CANFD
        flags = 0x04 if is_fd else 0  # FDF flag for FD frames
        if is_fd and brs:
            flags |= 0x01  # Bit Rate Switch
        elif brs:
            print_error("--brs only applies to --bus-type CANFD; ignoring for CAN")
        frame.can.flags = flags
    elif bt == frame_pb2.Frame.ETHERNET:
        frame.eth.dst_mac = _parse_hex(dst_mac) if dst_mac else b"\x00" * 6
        frame.eth.src_mac = _parse_hex(src_mac) if src_mac else b"\x00" * 6
        frame.eth.ethertype = ethertype_int
        if dst_ip:
            parts = dst_ip.split(".")
            frame.eth.dst_ip = bytes(int(p) for p in parts) if len(parts) == 4 else b""
            frame.eth.ip_version = 4
    elif bt == frame_pb2.Frame.PDU:
        frame.pdu.pdu_id = pdu_id_int

    try:
        req = frame_pb2.SendFrameRequest(frame=frame)
        resp = client.frame.SendFrame(req)
        if resp.accepted:
            typer.echo(f"Frame sent: bus_type={bus_type} iface={iface or 'auto'}")
        else:
            print_error("Frame not accepted (unrecognized bus type or no handler)")
            sys.exit(1)
    except grpc.RpcError as e:
        print_error(f"RPC error [{e.code().name}]: {e.details()}")
        sys.exit(1)


def _flag_names(flags: int, names: tuple[tuple[int, str], ...]) -> list[str]:
    return [name for bit, name in names if flags & bit]


def _can_id(can: frame_pb2.CanMetadata) -> str:
    return f"0x{can.can_id:08X}" if can.flags & 0x10 else f"0x{can.can_id:03X}"


def _ip(address: bytes) -> str:
    return str(ipaddress.ip_address(address)) if len(address) in (4, 16) else ""


def _frame_dict(frame: frame_pb2.Frame) -> dict:
    """A frame as JSON-ready data: payload, MACs and IPs as readable text."""
    out = {
        "timestamp_ns": frame.timestamp_ns,
        "bus_type": frame_pb2.Frame.BusType.Name(frame.bus_type),
        "iface": frame.iface,
        "payload": frame.payload.hex().upper(),
    }
    if frame.HasField("can"):
        out |= {"can_id": _can_id(frame.can), "dlc": frame.can.dlc,
                "flags": _flag_names(frame.can.flags, _CAN_FLAGS)}
    elif frame.HasField("eth"):
        eth = frame.eth
        out |= {"src_mac": eth.src_mac.hex(":"), "dst_mac": eth.dst_mac.hex(":"),
                "ethertype": f"0x{eth.ethertype:04X}", "vlan_id": eth.vlan_id,
                "src_ip": _ip(eth.src_ip), "dst_ip": _ip(eth.dst_ip),
                "flags": _flag_names(eth.flags, _ETH_FLAGS)}
    elif frame.HasField("tcp"):
        out |= {"src_ip": _ip(frame.tcp.src_ip), "dst_ip": _ip(frame.tcp.dst_ip),
                "src_port": frame.tcp.src_port, "dst_port": frame.tcp.dst_port}
    elif frame.HasField("pdu"):
        out["pdu_id"] = f"0x{frame.pdu.pdu_id:03X}"
    return out


def _frame_line(frame: frame_pb2.Frame) -> str:
    """One line per frame: local time as hh:mm:ss:ms, bus, metadata, payload."""
    d = _frame_dict(frame)
    seconds, ns = divmod(frame.timestamp_ns, 1_000_000_000)
    clock = datetime.fromtimestamp(seconds).strftime("%H:%M:%S") + f":{ns // 1_000_000:03d}"
    if "can_id" in d:
        info = [d["can_id"], f"dlc={d['dlc']}"]
    elif "ethertype" in d:
        info = [f"{d['src_mac']} -> {d['dst_mac']}", f"type={d['ethertype']}"]
        if d["vlan_id"]:
            info.append(f"vlan={d['vlan_id']}")
        if d["src_ip"] or d["dst_ip"]:
            info.append(f"{d['src_ip'] or '-'} -> {d['dst_ip'] or '-'}")
    elif "src_port" in d:
        info = [f"{d['src_ip'] or '-'}:{d['src_port']} -> {d['dst_ip'] or '-'}:{d['dst_port']}"]
    else:
        info = [f"pdu_id={d['pdu_id']}"] if "pdu_id" in d else []
    if "can_id" not in d:
        info.append(f"[{len(frame.payload)}B]")
    if d.get("flags"):
        info.append("flags=" + ",".join(d["flags"]))
    return "  ".join([clock, f"{'[' + d['bus_type'] + ']':<10}", d["iface"] or "-", *info,
                      frame.payload.hex(" ").upper() or "(empty)"])


@frame_app.command("subscribe")
def subscribe_frames(
    ctx: typer.Context,
    bus_types: str = typer.Option(
        "", "--bus-types", help="Comma-separated: CAN,CANFD,ETHERNET,TCP,PDU (empty = all)"),
    iface: str = typer.Option("", "--iface", "-i", help="Interface filter"),
    reconnect_timeout: Annotated[float, ReconnectTimeout] = DEFAULT_RECONNECT_TIMEOUT,
) -> None:
    """Stream unified Frames from the gateway.

    Prints one line per frame with the local time as hh:mm:ss:ms. With the
    global --json option, each line is a JSON object.
    """
    client = ctx.obj["client"]
    json_mode = ctx.obj["json_mode"]

    req = frame_pb2.SubscribeFramesRequest(iface_filter=iface)
    for name in filter(None, (n.strip().upper() for n in bus_types.split(","))):
        if name not in _BUS_TYPES:
            print_error(f"Unknown bus type: {name}. Valid: {', '.join(_BUS_TYPES)}")
            sys.exit(2)
        req.bus_types.append(_BUS_TYPES[name])

    if not json_mode:
        typer.echo(f"Subscribing to frames (bus_types={bus_types or 'all'})...")

    try:
        for frame in follow(ctx, lambda: client.frame.SubscribeFrames(req), reconnect_timeout):
            typer.echo(json.dumps(_frame_dict(frame)) if json_mode else _frame_line(frame))
    except grpc.RpcError as e:
        print_error(f"RPC error [{e.code().name}]: {e.details()}")
        sys.exit(1)


@frame_app.command("list-ifaces")
def list_ifaces(ctx: typer.Context) -> None:
    """List all interfaces the gateway has access to (CAN + Ethernet)."""
    client = ctx.obj["client"]

    try:
        resp = client.frame.ListInterfaces(frame_pb2.ListInterfacesRequest())

        from .output import print_table

        # Ethernet entries carry only a name: the Ethernet registry holds no
        # driver/state/fd metadata, which bus_type is what distinguishes from
        # a CAN interface whose metadata happens to be unknown.
        rows = []
        for iface in resp.interfaces:
            is_can = iface.bus_type in (frame_pb2.Frame.CAN, frame_pb2.Frame.CANFD)
            rows.append((
                iface.iface,
                frame_pb2.Frame.BusType.Name(iface.bus_type),
                iface.driver,
                iface.state,
                ("yes" if iface.fd_support else "no") if is_can else "",
            ))

        print_table(
            ["iface", "type", "driver", "state", "fd"],
            rows,
            ctx.obj["json_mode"],
        )
    except grpc.RpcError as e:
        print_error(f"RPC error [{e.code().name}]: {e.details()}")
        sys.exit(1)
