# Copyright 2026 Alexander Günther
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

import sys

import grpc
import typer

from boat.v1 import common_pb2, simulation_pb2

from .output import print_error, print_table

sim_app = typer.Typer(help="Simulation lifecycle (create, start, pause, step, stop, reset, list, watch).")


def _state(ctx: typer.Context, simulation: simulation_pb2.Simulation) -> int | str:
    """The state's name; its number with --json, which scripts rely on."""
    number = int(simulation.state)
    if ctx.obj["json_mode"]:
        return number
    try:
        return common_pb2.SimulationState.Name(number).removeprefix("SIMULATION_STATE_")
    except ValueError:
        return number


def _rpc_error(ex: grpc.RpcError) -> None:
    print_error(f"RPC error [{ex.code().name}]: {ex.details()}")
    sys.exit(1)


@sim_app.command("create")
def create_simulation(
    ctx: typer.Context,
    scenario: str = typer.Option(..., "--scenario", help="Scenario ID to instantiate (see `boat scenario list`)."),
) -> None:
    """Create a new simulation instance from a scenario, in IDLE state."""
    try:
        response = ctx.obj["client"].simulation.CreateSimulation(
            simulation_pb2.CreateSimulationRequest(scenario_id=scenario)
        )
        sim = response.simulation
        print_table(["simulation_id"], [[sim.simulation_id]], ctx.obj["json_mode"])
    except grpc.RpcError as ex:
        _rpc_error(ex)


@sim_app.command("start")
def start_simulation(
    ctx: typer.Context,
    sim_id: str = typer.Argument(..., help="Simulation ID (see `boat sim list`)."),
) -> None:
    """Start a simulation. Also resumes from PAUSED or STOPPED (idempotent if already RUNNING)."""
    try:
        response = ctx.obj["client"].simulation.StartSimulation(
            simulation_pb2.StartSimulationRequest(simulation_id=sim_id)
        )
        print_table(["status"], [[_state(ctx, response.simulation)]], ctx.obj["json_mode"])
    except grpc.RpcError as ex:
        _rpc_error(ex)


@sim_app.command("pause")
def pause_simulation(
    ctx: typer.Context,
    sim_id: str = typer.Argument(..., help="Simulation ID (see `boat sim list`)."),
) -> None:
    """Pause a running simulation (required before `sim step`)."""
    try:
        response = ctx.obj["client"].simulation.PauseSimulation(
            simulation_pb2.PauseSimulationRequest(simulation_id=sim_id)
        )
        print_table(["status"], [[_state(ctx, response.simulation)]], ctx.obj["json_mode"])
    except grpc.RpcError as ex:
        _rpc_error(ex)


@sim_app.command("step")
def step_simulation(
    ctx: typer.Context,
    sim_id: str = typer.Argument(..., help="Simulation ID (see `boat sim list`)."),
    ticks: int = typer.Option(1, "--ticks", help="Number of ticks to advance."),
) -> None:
    """Advance a PAUSED simulation by a fixed number of ticks. Fails if not paused."""
    try:
        response = ctx.obj["client"].simulation.StepSimulation(
            simulation_pb2.StepSimulationRequest(simulation_id=sim_id, ticks=ticks)
        )
        print_table(["tick"], [[response.simulation.tick]], ctx.obj["json_mode"])
    except grpc.RpcError as ex:
        _rpc_error(ex)


@sim_app.command("stop")
def stop_simulation(
    ctx: typer.Context,
    sim_id: str = typer.Argument(..., help="Simulation ID (see `boat sim list`)."),
) -> None:
    """Stop a simulation: transitions to STOPPED and unloads its scenario plugins. Idempotent."""
    try:
        response = ctx.obj["client"].simulation.StopSimulation(
            simulation_pb2.StopSimulationRequest(simulation_id=sim_id)
        )
        print_table(["status"], [[_state(ctx, response.simulation)]], ctx.obj["json_mode"])
    except grpc.RpcError as ex:
        _rpc_error(ex)


@sim_app.command("state")
def state_simulation(
    ctx: typer.Context,
    sim_id: str = typer.Argument(..., help="Simulation ID (see `boat sim list`)."),
) -> None:
    """Get a simulation's current state (IDLE/RUNNING/PAUSED/STOPPED)."""
    try:
        response = ctx.obj["client"].simulation.GetSimulationState(
            simulation_pb2.GetSimulationStateRequest(simulation_id=sim_id)
        )
        print_table(["state"], [[_state(ctx, response.simulation)]], ctx.obj["json_mode"])
    except grpc.RpcError as ex:
        _rpc_error(ex)


@sim_app.command("reset")
def reset_simulation(
    ctx: typer.Context,
    sim_id: str = typer.Argument(..., help="Simulation ID (see `boat sim list`)."),
) -> None:
    """Stop the scheduler and transition a simulation back to IDLE."""
    try:
        response = ctx.obj["client"].simulation.ResetSimulation(
            simulation_pb2.ResetSimulationRequest(simulation_id=sim_id)
        )
        print_table(["status"], [[_state(ctx, response.simulation)]], ctx.obj["json_mode"])
    except grpc.RpcError as ex:
        _rpc_error(ex)


@sim_app.command("list")
def list_simulations(ctx: typer.Context) -> None:
    """List every simulation currently known to the gateway, with its state."""
    try:
        response = ctx.obj["client"].simulation.ListSimulations(simulation_pb2.ListSimulationsRequest())
        rows = [[sim.simulation_id, _state(ctx, sim)] for sim in response.simulations]
        print_table(["simulation_id", "state"], rows, ctx.obj["json_mode"])
    except grpc.RpcError as ex:
        _rpc_error(ex)


@sim_app.command("watch")
def watch_simulation(
    ctx: typer.Context,
    sim_id: str = typer.Argument(..., help="Simulation ID (see `boat sim list`)."),
) -> None:
    """Print a simulation's tick and state until interrupted (Ctrl-C).

    A state change is printed at once, the tick up to ten times per second.
    """
    try:
        stream = ctx.obj["client"].simulation.WatchSimulation(
            simulation_pb2.GetSimulationStateRequest(simulation_id=sim_id)
        )
        for item in stream:
            sim = item.simulation
            if ctx.obj["json_mode"]:
                print_table(["simulation_id", "tick", "state"],
                            [[sim.simulation_id, sim.tick, _state(ctx, sim)]], True)
                sys.stdout.flush()
            else:
                typer.echo(f"{sim.simulation_id}  tick {sim.tick}  {_state(ctx, sim)}")
    except grpc.RpcError as ex:
        _rpc_error(ex)
