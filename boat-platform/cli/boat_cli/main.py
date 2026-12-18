# Copyright 2026 Alexander Günther
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

import os

import click
import grpc
import typer
from typer.core import TyperGroup

from boat.client import BoAtClient, TlsConfigError

DEFAULT_HOST = os.environ.get("BOAT_HOST", "localhost:50051")

from .ai import ai_app
from .can_tp import can_tp_app
from .config import config_app
from .db import db_app
from .fault import fault_app
from .frame import frame_app
from .metrics import metrics_app
from .pdu import pdu_app
from .plugin import plugin_app
from .replay import replay_app
from .scenario import scenario_app
from .sim import sim_app
from .test import test_app
from .trace import trace_app
from .output import print_error


class _RpcErrorGroup(TyperGroup):
    """Last-resort handler for a gRPC failure no subcommand caught itself.

    Most commands format RPC errors as `RPC error [CODE]: details` and exit 1,
    but several (e.g. `replay start/seek/pause/resume/stop`) had no handler, so
    a NOT_FOUND from the gateway surfaced as a full Python traceback. Catching
    it here gives every command the same one-line error and exit code without
    each one having to remember a try/except."""

    def invoke(self, ctx: click.Context):
        try:
            return super().invoke(ctx)
        except grpc.RpcError as exc:
            code = exc.code() if callable(getattr(exc, "code", None)) else None
            details = exc.details() if callable(getattr(exc, "details", None)) else str(exc)
            name = code.name if code is not None else "UNKNOWN"
            print_error(f"RPC error [{name}]: {details}")
            raise typer.Exit(code=1)


app = typer.Typer(cls=_RpcErrorGroup)

app.add_typer(ai_app,       name="ai",    help="AI-powered assistants (scenario, bus-setup, cli, plugin).")
app.add_typer(sim_app,      name="sim")
app.add_typer(scenario_app, name="scenario")
app.add_typer(replay_app,   name="replay")
app.add_typer(plugin_app,   name="plugin")
app.add_typer(can_tp_app,   name="can-tp")
app.add_typer(frame_app,    name="frame", help="Unified frame send / subscribe via FrameService.")
app.add_typer(pdu_app,      name="pdu",  help="PDU routing and transmission.")
app.add_typer(db_app,       name="db",   help="PDU database inspection.")
app.add_typer(test_app,     name="test",  help="Run tests and inspect test configurations.")
app.add_typer(config_app,   name="config", help="Inspect the gateway's effective configuration.")
app.add_typer(fault_app,    name="fault",  help="Inject and inspect deterministic signal faults.")
app.add_typer(metrics_app,  name="metrics", help="Read or stream gateway metrics.")
app.add_typer(trace_app,    name="trace")


@app.callback()
def main(
    ctx: typer.Context,
    host: str = typer.Option(DEFAULT_HOST, "--host", help="host:port of the boat_gateway to connect to. Defaults to the BOAT_HOST env var, then localhost:50051."),
    json_mode: bool = typer.Option(False, "--json", help="Print command output as JSON instead of a formatted table."),
) -> None:
    try:
        client = BoAtClient(address=host)
    except TlsConfigError as exc:
        print_error(str(exc))
        raise typer.Exit(code=1)
    ctx.obj = {"host": host, "json_mode": json_mode, "client": client}
