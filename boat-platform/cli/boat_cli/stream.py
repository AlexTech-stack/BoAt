# Copyright 2026 Alexander Günther
# SPDX-License-Identifier: Apache-2.0

"""Reading gateway streams that survive a gateway restart (#133)."""

from __future__ import annotations

import threading
import time
from typing import Callable, Iterable, Iterator, TypeVar

import grpc
import typer

from .output import print_error

T = TypeVar("T")

# Long enough to notice that the gateway was stopped by mistake and restart it.
DEFAULT_RECONNECT_TIMEOUT = 60.0

ReconnectTimeout = typer.Option(
    "--reconnect-timeout", min=0,
    help="Seconds to wait for the gateway to come back after the connection was lost "
         "(0 = exit at once).")

_LOST = (grpc.StatusCode.UNAVAILABLE, grpc.StatusCode.CANCELLED)
_RETRY_S = 0.5


class _Connection:
    """Knows whether the channel has ever been connected, and reports changes."""

    def __init__(self, channel: grpc.Channel | None) -> None:
        self._channel = channel
        self._lock = threading.Lock()
        self.established = False
        self.lost_at: float | None = None
        if channel is not None:
            channel.subscribe(self._on_state)

    def _on_state(self, state: grpc.ChannelConnectivity) -> None:
        if state is grpc.ChannelConnectivity.READY:
            self.set_connected()

    def set_connected(self) -> None:
        with self._lock:
            if self.lost_at is not None:
                print_error("Connected again.")
            self.established, self.lost_at = True, None

    def set_lost(self, timeout: float) -> float:
        """Returns the time since the connection was lost."""
        with self._lock:
            if self.lost_at is None:
                self.lost_at = time.monotonic()
                print_error(f"Connection to the gateway lost. Waiting up to {timeout:g} s for it...")
            return time.monotonic() - self.lost_at

    def close(self) -> None:
        if self._channel is not None:
            self._channel.unsubscribe(self._on_state)


def follow(
    ctx: typer.Context, open_stream: Callable[[], Iterable[T]], reconnect_timeout: float,
) -> Iterator[T]:
    """Yield a stream's items and open it again after a lost connection.

    Raises the gRPC error if the gateway was not reachable in the first place,
    does not come back within `reconnect_timeout` seconds, or refuses the call.
    """
    connection = _Connection(getattr(ctx.obj["client"], "channel", None))
    stream: Iterable[T] = ()
    try:
        while True:
            try:
                stream = open_stream()
                for item in stream:
                    connection.set_connected()
                    yield item
                return
            except grpc.RpcError as error:
                if error.code() not in _LOST or not connection.established or not reconnect_timeout:
                    raise
                if connection.set_lost(reconnect_timeout) >= reconnect_timeout:
                    raise
            time.sleep(_RETRY_S)
    finally:
        connection.close()
        if hasattr(stream, "cancel"):
            stream.cancel()
