# Copyright 2026 Alexander Günther
# SPDX-License-Identifier: Apache-2.0

"""
BoAt Platform — Launcher Agent

Multi-instance gateway lifecycle API for one host. Runs once per machine that
hosts `boat_gateway` instances; a separate admin client (the planned PySide6
app, or curl/anything else) talks to one or more of these agents over the
network to start/stop/inspect gateways -- no SSH involved, the agent only
ever touches processes on its own host.

This is deliberately a *separate* service from `ui/launcher.py` (which stays
as-is: a single-instance browser tool with its own PID-file guard). The
agent's job is the multi-instance case: several BOAT_GRPC_PORT-distinct
gateways, each with its own CAN/Ethernet interfaces and BOAT_NODE_PLUGINS set,
tracked and controlled from one place.

Also manages **node** processes -- scripts under `boat-platform/nodes/`
(FrameNode-based senders/responders/simulated ECUs, see AGENTS.md) -- as a
separate registry (`/api/nodes`, `/api/node-scripts`) alongside the gateway
instance one, since a node has no port to allocate or ifaces/plugins of its
own; it just needs a target gateway (BOAT_HOST) and its own CLI args.

Also manages **test runs** -- `boat test run <manifest.json>` invocations
(the automated CI-style HIL suite runner, `boat_cli/test.py` +
`sdk/python/boat/test/`; not the manual `test/*.md` TestSuite, which is
hand-verified and never touched by this agent) -- as a third registry
(`/api/test-runs`, `/api/test-manifests`, `/api/test-environments`), same
subprocess-lifecycle shape as a node: `boat test run` already owns its own
gateway lifecycle (per whichever environment config it's pointed at) and
its own report generation, so this agent just runs the command and tails
its log, same as it does for a node. `GET /api/test-runs/{id}/report`
additionally reads back the per-test `report.json` files a finished run
wrote under its `report_dir` and returns their content directly -- so a
remote client can render pass/fail results without needing filesystem
access to *this* host (report_dir is a path on the agent's own
filesystem, same "not necessarily where the client runs" situation as
everything else in this file).

Also manages **network interfaces** on this host -- create/delete vcan and
veth pairs, bring any interface up/down, and configure a `type can` link's
bitrate (virtual or physical -- the exact `ip link set ... type can
bitrate ...` commands documented in `boat_cli/bus_setup_context.py`'s
"Physical CAN" section). Requires passwordless sudo for `ip`/`modprobe`,
same prerequisite `ui/launcher.py`'s own equivalent endpoints already
document -- either tool works against the same host, they shell out to
the same commands. Deliberately no delete for anything but vcan/veth: a
real network device isn't something this agent should be able to remove,
only reconfigure or toggle up/down.

Usage:
    python3 ui/launcher_agent.py
    # REST API on http://127.0.0.1:8090 by default; set BOAT_AGENT_BIND=0.0.0.0
    # to reach it from another host.

Environment:
    BOAT_AGENT_PORT       — HTTP port for this agent (default 8090)
    BOAT_AGENT_BIND       — address to bind (default 127.0.0.1, loopback only).
                            An empty or whitespace-only value also means the
                            loopback default. Reaching this API is equivalent
                            to running code on this host: it spawns gateway
                            binaries and node scripts from caller-supplied
                            paths. Listening on a routable interface is
                            therefore an explicit opt-in -- set
                            BOAT_AGENT_BIND=0.0.0.0 when admin_gui on another
                            machine has to reach this agent, and never on an
                            untrusted network.
    BOAT_AGENT_ALLOWED_HOSTS — comma-separated extra Host-header names accepted
                            by the request guard, for an agent reached by a DNS
                            name. IP literals, localhost and the host's own
                            names are always accepted. Mutating requests from a
                            browser Origin other than loopback/local are
                            rejected (CSRF/rebinding defence).
    BOAT_AGENT_BASE_PORT  — first gRPC port to try when auto-allocating
                            (default 50051, matches boat_gateway's own default)
    BOAT_GATEWAY_BIN      — path to boat_gateway binary (default build/debug)
    BOAT_CLI_BIN          — path to the `boat` console script, for test runs
                            (default: discovered via PATH, then ~/.local/bin/boat)
    BOAT_AGENT_STATE_FILE — JSON file for stopped instance/node definitions
                            (default ~/.boat/launcher_agent_state.json)

Requires passwordless sudo for `modprobe vcan` and `ip link add/del/set`
(interface management endpoints only -- everything else needs no
elevated privileges).

Stopped gateway and node definitions persist across restarts. A gateway
that is still running when the agent exits is deliberately not persisted:
it survives as a process and appears as external:<pid> on the next
discovery scan; POST /api/instances/external:<pid>/adopt takes ownership
without restarting it.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "boat-platform" / "sdk" / "python"))

import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel

# ── Configuration ────────────────────────────────────────────────────────────

_PROJECT_ROOT   = Path(__file__).resolve().parent.parent / "boat-platform"
_DEFAULT_GW_BIN = str(_PROJECT_ROOT / "build" / "debug" / "src" / "gateway" / "grpc_gateway" / "boat_gateway")
_GW_BIN_DEFAULT = os.environ.get("BOAT_GATEWAY_BIN", _DEFAULT_GW_BIN)


def _state_file_path() -> Path:
    """Where stopped instance/node definitions are persisted.

    Running definitions are deliberately not stored: their process is still
    discoverable as external:<pid> after a restart, so persisting them too
    would create a duplicate row. Adopt the running process, or stop it
    normally and the definition is saved.
    """
    raw = os.environ.get("BOAT_AGENT_STATE_FILE", "").strip()
    if raw:
        return Path(raw).expanduser()
    return Path.home() / ".boat" / "launcher_agent_state.json"


def _resolve_agent_bind(raw: Optional[str]) -> str:
    """Empty or whitespace-only means the loopback default, not all interfaces.

    `os.environ.get(..., "127.0.0.1")` returns "" when the variable is set but
    empty (systemd Environment= templates, .env files, CI matrices), and
    uvicorn treats host="" as every interface. That silently reaches the
    dangerous configuration without an opt-in.
    """
    value = (raw or "").strip()
    return value or "127.0.0.1"


def _is_loopback_bind(addr: str) -> bool:
    value = addr.strip()
    if value.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(value).is_loopback
    except ValueError:
        return False


_AGENT_PORT     = int(os.environ.get("BOAT_AGENT_PORT", "8090"))
_AGENT_BIND     = _resolve_agent_bind(os.environ.get("BOAT_AGENT_BIND"))
_BASE_PORT      = int(os.environ.get("BOAT_AGENT_BASE_PORT", "50051"))
_LOG_LINES      = 500
_NODES_DIR      = _PROJECT_ROOT / "nodes"
_TESTS_DIR      = _PROJECT_ROOT / "config" / "tests"
_REPORTS_DIR    = _PROJECT_ROOT / "reports" / "admin_gui"

_SIM_STATE_NAMES = {0: "UNSPECIFIED", 1: "IDLE", 2: "RUNNING", 3: "PAUSED", 4: "STOPPED", 5: "ERROR"}

# Host-header names accepted in addition to IP literals and localhost. Needed
# when the agent is reached by a DNS name; without it, a rebinding page could
# use its own domain as Host.
_LOCAL_HOSTNAMES = {socket.gethostname().lower(), socket.getfqdn().lower()}
_EXTRA_ALLOWED_HOSTS = {
    item.strip().lower()
    for item in os.environ.get("BOAT_AGENT_ALLOWED_HOSTS", "").split(",")
    if item.strip()
}


def _strip_port(host_header: str) -> str:
    host = host_header.strip()
    if host.startswith("["):  # [::1]:8090
        end = host.find("]")
        return host[1:end] if end != -1 else host[1:]
    if host.count(":") == 1:  # host:port
        return host.rsplit(":", 1)[0]
    return host


def _host_allowed(host_header: str) -> bool:
    host = _strip_port(host_header).lower()
    if not host:
        return False
    if host == "localhost" or host in _LOCAL_HOSTNAMES or host in _EXTRA_ALLOWED_HOSTS:
        return True
    try:
        ipaddress.ip_address(host)  # any IP literal, including a LAN address
        return True
    except ValueError:
        return False


def _origin_allowed(origin: Optional[str]) -> bool:
    """Native clients (admin_gui, curl) send no Origin; browser pages do.

    A browser page on another origin must not be able to drive the API, which
    is the CSRF half of the DNS-rebinding defence. The Host check handles the
    rebinding half.
    """
    if not origin:
        return True
    try:
        parsed = urlsplit(origin)
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    host = (parsed.hostname or "").lower()
    if host == "localhost" or host in _LOCAL_HOSTNAMES or host in _EXTRA_ALLOWED_HOSTS:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _pid_is_boat_gateway(pid: int) -> bool:
    """Best-effort check used by both discovery and adopted-instance lifecycle.

    Adopted rows have no ``Popen`` object, so their liveness has to come from
    /proc. Checking ``comm`` (not just ``kill(pid, 0)``) also avoids treating a
    recycled pid as the gateway this agent adopted.
    """
    try:
        return Path(f"/proc/{pid}/comm").read_text().strip() == "boat_gateway"
    except OSError:
        return False


def _external_pid(instance_id: str) -> int:
    """Resolve an `external:<pid>` id to a pid that is safe to signal.

    Discovery checks /proc/<pid>/comm; the stop path must too, otherwise
    `external:-1` signals every process the user owns and `external:0` hits the
    agent's own process group.
    """
    try:
        pid = int(instance_id.split(":", 1)[1])
    except (IndexError, ValueError):
        raise HTTPException(status_code=400, detail="malformed external instance id")
    if pid <= 0:
        raise HTTPException(status_code=400, detail="external pid must be a positive integer")
    try:
        comm = Path(f"/proc/{pid}/comm").read_text().strip()
    except OSError:
        raise HTTPException(status_code=404,
                            detail="process not found (it may have already exited)")
    if comm != "boat_gateway":
        raise HTTPException(status_code=409,
                            detail=f"pid {pid} is not a boat_gateway process")
    return pid


# ── Port allocation ──────────────────────────────────────────────────────────

def _port_is_free(port: int) -> bool:
    """Plain bind probe -- same technique boat_gateway's own RefuseIfPortInUse
    uses, so 'free according to this agent' matches 'free according to the
    gateway it's about to spawn'."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("0.0.0.0", port))
            return True
        except OSError:
            return False


def _allocate_port(preferred: Optional[int], reserved: set) -> int:
    if preferred is not None:
        if preferred in reserved:
            raise ValueError(f"port {preferred} is already assigned to another tracked instance")
        return preferred
    port = _BASE_PORT
    while port in reserved or not _port_is_free(port):
        port += 1
        if port > 65535:
            raise RuntimeError("no free gRPC port found")
    return port


# ── Gateway instance ─────────────────────────────────────────────────────────

@dataclass
class GatewayInstance:
    id: str
    name: str
    gateway_bin: str
    can_ifaces: List[str] = field(default_factory=list)
    eth_ifaces: List[str] = field(default_factory=list)
    node_plugins: List[dict] = field(default_factory=list)  # [{"path": ..., "config": {...}}]
    grpc_port: int = 50051
    tick_ms: Optional[int] = None
    tick_us: Optional[int] = None
    created_at: float = field(default_factory=time.time)
    started_at: Optional[float] = None
    exit_code: Optional[int] = None
    process: Optional[subprocess.Popen] = field(default=None, repr=False)
    # Set only for an instance adopted from external:<pid> discovery. There is
    # no Popen handle for that process; it is signalled/checked by pid.
    adopted_pid: Optional[int] = field(default=None, repr=False)
    _log: deque = field(default_factory=lambda: deque(maxlen=_LOG_LINES), repr=False)
    _lock: threading.RLock = field(default_factory=threading.RLock, repr=False)
    _log_thread: Optional[threading.Thread] = field(default=None, repr=False)

    def append_log(self, line: str) -> None:
        from datetime import datetime
        ts = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        with self._lock:
            self._log.append({"ts": ts, "text": line.rstrip()})

    def get_log(self) -> List[dict]:
        with self._lock:
            return list(self._log)

    @property
    def running(self) -> bool:
        if self.process is not None:
            return self.process.poll() is None
        if self.adopted_pid is not None:
            return _pid_is_boat_gateway(self.adopted_pid)
        return False

    @property
    def status(self) -> str:
        if self.process is not None:
            code = self.process.poll()
            if code is None:
                return "running"
            return "stopped" if code == 0 else f"exited:{code}"
        if self.adopted_pid is not None and _pid_is_boat_gateway(self.adopted_pid):
            return "running"
        return "stopped"

    def pid(self) -> Optional[int]:
        if self.process is not None and self.running:
            return self.process.pid
        if self.adopted_pid is not None and _pid_is_boat_gateway(self.adopted_pid):
            return self.adopted_pid
        return None

    def uptime(self) -> Optional[float]:
        if self.started_at is None or not self.running:
            return None
        return time.time() - self.started_at

    def build_env(self) -> dict:
        env = os.environ.copy()
        if self.can_ifaces:
            env["BOAT_CAN_INTERFACES"] = ",".join(self.can_ifaces)
        if self.eth_ifaces:
            env["BOAT_ETH_INTERFACES"] = ",".join(self.eth_ifaces)
        env["BOAT_GRPC_PORT"] = str(self.grpc_port)
        if self.node_plugins:
            parts = []
            for p in self.node_plugins:
                path = p["path"]
                cfg = p.get("config") or {}
                parts.append(f"{path}?{json.dumps(cfg)}" if cfg else path)
            env["BOAT_NODE_PLUGINS"] = ",".join(parts)
        if self.tick_ms:
            env["BOAT_NODE_TICK_MS"] = str(self.tick_ms)
        if self.tick_us:
            env["BOAT_NODE_TICK_US"] = str(self.tick_us)
        return env

    def start(self) -> None:
        with self._lock:
            if self.running:
                raise RuntimeError(f"instance '{self.id}' is already running (PID {self.pid()})")
            if not os.path.isfile(self.gateway_bin):
                raise FileNotFoundError(f"gateway binary not found: {self.gateway_bin}")
            # An adopted process that has already exited leaves only a stale
            # pid behind; starting now is a normal spawn from the recovered
            # definition, not another adoption.
            self.adopted_pid = None
            env = self.build_env()
            self.exit_code = None
            self.started_at = time.time()
            self.process = subprocess.Popen(
                [self.gateway_bin],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                env=env,
                text=True,
                bufsize=1,
            )
            self.append_log(f"[agent] started PID {self.process.pid} on port {self.grpc_port}")
            self._log_thread = threading.Thread(target=self._drain_output, daemon=True, name=f"gw-log-{self.id}")
            self._log_thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        with self._lock:
            if self.adopted_pid is not None:
                pid = self.adopted_pid
                if not _pid_is_boat_gateway(pid):
                    self.adopted_pid = None
                    return
                self.append_log(f"[agent] sending SIGTERM to adopted PID {pid}…")
                try:
                    os.kill(pid, signal.SIGTERM)
                except ProcessLookupError:
                    self.adopted_pid = None
                    return
                deadline = time.time() + timeout
                while time.time() < deadline and _pid_is_boat_gateway(pid):
                    time.sleep(0.05)
                if _pid_is_boat_gateway(pid):
                    self.append_log("[agent] adopted process timed out — sending SIGKILL")
                    try:
                        os.kill(pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    deadline = time.time() + timeout
                    while time.time() < deadline and _pid_is_boat_gateway(pid):
                        time.sleep(0.05)
                if _pid_is_boat_gateway(pid):
                    self.append_log(f"[agent] adopted PID {pid} is still alive after SIGKILL")
                    raise RuntimeError(
                        f"adopted gateway PID {pid} did not exit after SIGKILL")
                self.exit_code = None
                self.adopted_pid = None
                self.append_log(f"[agent] adopted PID {pid} exited")
                return
            if not self.running or self.process is None:
                return
            self.append_log("[agent] sending SIGTERM…")
            self.process.terminate()
            try:
                self.process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                self.append_log("[agent] timeout — sending SIGKILL")
                self.process.kill()
                self.process.wait()
            self.exit_code = self.process.returncode
            self.append_log(f"[agent] exited with code {self.exit_code}")
            self.process = None

    def _drain_output(self) -> None:
        assert self.process is not None
        assert self.process.stdout is not None
        try:
            for line in self.process.stdout:
                self.append_log(line)
        except ValueError:
            pass
        with self._lock:
            if self.process:
                self.exit_code = self.process.wait()
                self.process = None
        _save_state()

    def to_definition(self) -> dict:
        """The restart-safe half of to_dict(): no PID/process/status fields."""
        return {
            "id": self.id,
            "name": self.name,
            "gateway_bin": self.gateway_bin,
            "can_ifaces": list(self.can_ifaces),
            "eth_ifaces": list(self.eth_ifaces),
            "node_plugins": list(self.node_plugins),
            "grpc_port": self.grpc_port,
            "tick_ms": self.tick_ms,
            "tick_us": self.tick_us,
            "created_at": self.created_at,
        }

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "gateway_bin": self.gateway_bin,
            "can_ifaces": self.can_ifaces,
            "eth_ifaces": self.eth_ifaces,
            "node_plugins": self.node_plugins,
            "grpc_port": self.grpc_port,
            "tick_ms": self.tick_ms,
            "tick_us": self.tick_us,
            "status": self.status,
            "pid": self.pid(),
            "uptime_sec": self.uptime(),
            "exit_code": self.exit_code,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "managed": True,
            "adopted": self.adopted_pid is not None,
        }


# ── Registry ──────────────────────────────────────────────────────────────────

class InstanceRegistry:
    def __init__(self) -> None:
        self._instances: Dict[str, GatewayInstance] = {}
        self._lock = threading.RLock()

    def create(
        self,
        name: str,
        can_ifaces: List[str],
        eth_ifaces: List[str],
        node_plugins: List[dict],
        grpc_port: Optional[int],
        tick_ms: Optional[int],
        tick_us: Optional[int],
        gateway_bin: Optional[str],
    ) -> GatewayInstance:
        with self._lock:
            reserved = {inst.grpc_port for inst in self._instances.values()}
            port = _allocate_port(grpc_port, reserved)
            inst_id = uuid.uuid4().hex[:8]
            inst = GatewayInstance(
                id=inst_id,
                name=name or inst_id,
                gateway_bin=gateway_bin or _GW_BIN_DEFAULT,
                can_ifaces=list(can_ifaces or []),
                eth_ifaces=list(eth_ifaces or []),
                node_plugins=list(node_plugins or []),
                grpc_port=port,
                tick_ms=tick_ms,
                tick_us=tick_us,
            )
            self._instances[inst_id] = inst
            return inst

    def adopt(self, pid: int, name: str, row: dict) -> GatewayInstance:
        """Promote an external:<pid> row into a tracked definition.

        The process is already running and was not spawned by this agent, so
        there is no Popen handle: GatewayInstance.adopted_pid is the handle.
        Its configuration comes from /proc/<pid>/environ (row), the same data
        discovery already recovered.
        """
        with self._lock:
            for existing in self._instances.values():
                if existing.adopted_pid == pid or existing.pid() == pid:
                    raise RuntimeError(f"gateway pid {pid} is already adopted")
                if existing.grpc_port == row["grpc_port"]:
                    raise ValueError(
                        f"port {row['grpc_port']} is already assigned to tracked "
                        f"instance '{existing.id}'; delete/stop that definition first"
                    )
            inst_id = uuid.uuid4().hex[:8]
            inst = GatewayInstance(
                id=inst_id,
                name=name or f"adopted-{pid}",
                gateway_bin=row.get("gateway_bin") or _GW_BIN_DEFAULT,
                can_ifaces=list(row.get("can_ifaces") or []),
                eth_ifaces=list(row.get("eth_ifaces") or []),
                node_plugins=list(row.get("node_plugins") or []),
                grpc_port=row["grpc_port"],
                tick_ms=row.get("tick_ms"),
                tick_us=row.get("tick_us"),
                created_at=row.get("started_at") or time.time(),
                started_at=row.get("started_at"),
                adopted_pid=pid,
            )
            self._instances[inst_id] = inst
            return inst

    def restore(self, inst: GatewayInstance) -> None:
        """Insert a definition loaded from the agent state file."""
        with self._lock:
            if inst.id in self._instances:
                raise ValueError(f"duplicate instance id '{inst.id}'")
            self._instances[inst.id] = inst

    def get(self, instance_id: str) -> GatewayInstance:
        with self._lock:
            inst = self._instances.get(instance_id)
            if inst is None:
                raise KeyError(instance_id)
            return inst

    def list(self) -> List[GatewayInstance]:
        with self._lock:
            return list(self._instances.values())

    def delete(self, instance_id: str) -> None:
        with self._lock:
            inst = self.get(instance_id)
            if inst.running:
                raise RuntimeError(f"instance '{instance_id}' is running; stop it first")
            del self._instances[instance_id]

    def update(
        self,
        instance_id: str,
        name: str,
        can_ifaces: List[str],
        eth_ifaces: List[str],
        node_plugins: List[dict],
        grpc_port: Optional[int],
        tick_ms: Optional[int],
        tick_us: Optional[int],
        gateway_bin: Optional[str],
    ) -> GatewayInstance:
        """Edit a stopped instance's definition in place -- same id, same
        semantics as CanTp's re-run-configure-to-edit pattern: refused while
        running (see ICanTp / CanTpServiceImpl for the precedent this
        follows). grpc_port re-runs through _allocate_port with the
        instance's *own current port* excluded from the collision set, so
        submitting the same port back (the common case -- the Edit dialog
        pre-fills it) is never mistaken for a conflict with itself."""
        with self._lock:
            inst = self.get(instance_id)
            if inst.running:
                raise RuntimeError(f"instance '{instance_id}' is running; stop it first")
            # An adopted process that exited on its own leaves a stale pid;
            # editing the recovered definition is a normal stopped-instance
            # operation from here on.
            inst.adopted_pid = None
            reserved = {i.grpc_port for i in self._instances.values() if i.id != instance_id}
            port = _allocate_port(grpc_port, reserved)
            inst.name = name or inst.name
            inst.can_ifaces = list(can_ifaces or [])
            inst.eth_ifaces = list(eth_ifaces or [])
            inst.node_plugins = list(node_plugins or [])
            inst.grpc_port = port
            inst.tick_ms = tick_ms
            inst.tick_us = tick_us
            inst.gateway_bin = gateway_bin or inst.gateway_bin
            return inst


_registry = InstanceRegistry()


# ── Node instances ───────────────────────────────────────────────────────────
#
# A "node" here is a script under boat-platform/nodes/ (see AGENTS.md) -- an
# SDK-driven process (FrameNode-based sender/responder/simulated ECU), not a
# boat_gateway. Deliberately a separate registry from GatewayInstance/
# InstanceRegistry above rather than a generalization of it: the domains
# genuinely differ (a node has no port to allocate, no CAN/Eth ifaces or
# plugins of its own -- it has a target gateway to talk to, via BOAT_HOST, and
# arbitrary script-specific CLI args). Same subprocess-lifecycle shape though.

@dataclass
class NodeInstance:
    id: str
    name: str
    script_path: str
    target_host: str = ""              # BOAT_HOST value set in the child's env
    extra_args: List[str] = field(default_factory=list)  # appended to the command line as-is
    created_at: float = field(default_factory=time.time)
    started_at: Optional[float] = None
    exit_code: Optional[int] = None
    process: Optional[subprocess.Popen] = field(default=None, repr=False)
    _log: deque = field(default_factory=lambda: deque(maxlen=_LOG_LINES), repr=False)
    _lock: threading.RLock = field(default_factory=threading.RLock, repr=False)
    _log_thread: Optional[threading.Thread] = field(default=None, repr=False)

    def append_log(self, line: str) -> None:
        from datetime import datetime
        ts = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        with self._lock:
            self._log.append({"ts": ts, "text": line.rstrip()})

    def get_log(self) -> List[dict]:
        with self._lock:
            return list(self._log)

    @property
    def running(self) -> bool:
        if self.process is None:
            return False
        return self.process.poll() is None

    @property
    def status(self) -> str:
        if self.process is None:
            return "stopped"
        code = self.process.poll()
        if code is None:
            return "running"
        return "stopped" if code == 0 else f"exited:{code}"

    def pid(self) -> Optional[int]:
        if self.running and self.process is not None:
            return self.process.pid
        return None

    def uptime(self) -> Optional[float]:
        if self.started_at is None or not self.running:
            return None
        return time.time() - self.started_at

    def start(self) -> None:
        with self._lock:
            if self.running:
                raise RuntimeError(f"node '{self.id}' is already running (PID {self.pid()})")
            if not os.path.isfile(self.script_path):
                raise FileNotFoundError(f"node script not found: {self.script_path}")
            env = os.environ.copy()
            if self.target_host:
                env["BOAT_HOST"] = self.target_host
            # CPython fully block-buffers stdout (unlike stderr, which is
            # always unbuffered) whenever it isn't a tty -- which a piped
            # subprocess never is. Without this, a node's ordinary print()
            # output sits invisibly in the child's own libc buffer (~8KB)
            # until it fills or the process exits; bufsize=1 below only
            # controls how *this* process reads the pipe, it has no effect
            # on how the *child* fills it. Every node script's routine log
            # line was silently subject to this -- only their stderr
            # warnings (e.g. the retry/backoff messages added for gateway-
            # restart resilience) were ever actually showing up promptly.
            env["PYTHONUNBUFFERED"] = "1"
            self.exit_code = None
            self.started_at = time.time()
            cmd = [sys.executable, self.script_path] + list(self.extra_args)
            self.process = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                env=env,
                text=True,
                bufsize=1,
            )
            self.append_log(f"[agent] started PID {self.process.pid} "
                             f"(BOAT_HOST={self.target_host or '(unset)'})")
            self._log_thread = threading.Thread(target=self._drain_output, daemon=True, name=f"node-log-{self.id}")
            self._log_thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        with self._lock:
            if not self.running or self.process is None:
                return
            self.append_log("[agent] sending SIGTERM…")
            self.process.terminate()
            try:
                self.process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                self.append_log("[agent] timeout — sending SIGKILL")
                self.process.kill()
                self.process.wait()
            self.exit_code = self.process.returncode
            self.append_log(f"[agent] exited with code {self.exit_code}")
            self.process = None

    def _drain_output(self) -> None:
        assert self.process is not None
        assert self.process.stdout is not None
        try:
            for line in self.process.stdout:
                self.append_log(line)
        except ValueError:
            pass
        with self._lock:
            if self.process:
                self.exit_code = self.process.wait()
                self.process = None
        _save_state()

    def to_definition(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "script_path": self.script_path,
            "target_host": self.target_host,
            "extra_args": list(self.extra_args),
            "created_at": self.created_at,
        }

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "script_path": self.script_path,
            "target_host": self.target_host,
            "extra_args": self.extra_args,
            "status": self.status,
            "pid": self.pid(),
            "uptime_sec": self.uptime(),
            "exit_code": self.exit_code,
            "created_at": self.created_at,
            "started_at": self.started_at,
        }


class NodeRegistry:
    def __init__(self) -> None:
        self._nodes: Dict[str, NodeInstance] = {}
        self._lock = threading.RLock()

    def create(self, name: str, script_path: str, target_host: str, extra_args: List[str]) -> NodeInstance:
        with self._lock:
            node_id = uuid.uuid4().hex[:8]
            inst = NodeInstance(
                id=node_id,
                name=name or node_id,
                script_path=script_path,
                target_host=target_host or "",
                extra_args=list(extra_args or []),
            )
            self._nodes[node_id] = inst
            return inst

    def restore(self, inst: NodeInstance) -> None:
        with self._lock:
            if inst.id in self._nodes:
                raise ValueError(f"duplicate node id '{inst.id}'")
            self._nodes[inst.id] = inst

    def get(self, node_id: str) -> NodeInstance:
        with self._lock:
            inst = self._nodes.get(node_id)
            if inst is None:
                raise KeyError(node_id)
            return inst

    def list(self) -> List[NodeInstance]:
        with self._lock:
            return list(self._nodes.values())

    def delete(self, node_id: str) -> None:
        with self._lock:
            inst = self.get(node_id)
            if inst.running:
                raise RuntimeError(f"node '{node_id}' is running; stop it first")
            del self._nodes[node_id]

    def update(self, node_id: str, name: str, script_path: str, target_host: str, extra_args: List[str]) -> NodeInstance:
        """Edit a stopped node's definition in place -- same
        edit-refused-while-running pattern as InstanceRegistry.update()."""
        with self._lock:
            inst = self.get(node_id)
            if inst.running:
                raise RuntimeError(f"node '{node_id}' is running; stop it first")
            inst.name = name or inst.name
            inst.script_path = script_path or inst.script_path
            inst.target_host = target_host if target_host is not None else inst.target_host
            inst.extra_args = list(extra_args) if extra_args is not None else inst.extra_args
            return inst


_node_registry = NodeRegistry()


def _introspect_node_args(py: Path) -> List[dict]:
    """Imports a node script as a module -- by convention (see
    boat-platform/nodes/cyclic_can_sender.py's docstring) never running its
    main(), only calling build_parser() if the script defines one at module
    level -- and turns its argparse actions into a JSON-serializable schema
    admin_gui uses to build one input field per argument. --address is
    skipped (that's the dialog's separate Target gateway field); so is -h.

    Deliberately swallows *any* failure into an empty list: a script with
    no build_parser(), one that isn't valid Python, one whose module-level
    imports fail in this particular environment, etc. should just fall back
    to a flat free-text field client-side, not break discovery for every
    other script under boat-platform/nodes/."""
    mod_name = f"_boat_node_introspect_{py.stem}"
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location(mod_name, py)
        if spec is None or spec.loader is None:
            return []
        module = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = module
        try:
            spec.loader.exec_module(module)
            build_parser = getattr(module, "build_parser", None)
            if not callable(build_parser):
                return []
            parser = build_parser()
        finally:
            sys.modules.pop(mod_name, None)

        actions = []
        for action in parser._actions:
            if not action.option_strings:
                continue  # positional args -- none of our scripts use these
            if "--address" in action.option_strings or "-h" in action.option_strings:
                continue
            default = action.default
            if not isinstance(default, (str, int, float, bool)) and default is not None:
                default = str(default)
            actions.append({
                "flag": action.option_strings[-1],  # prefer the long form (assumes short-then-long order)
                "help": action.help or "",
                "default": default,
                "is_flag": action.nargs == 0,  # store_true/store_false/store_const -- no value typed
            })
        return actions
    except Exception:
        return []


def _discover_node_scripts() -> List[dict]:
    """Mirrors ui/control_panel.py's node discovery: any *.py file directly
    under boat-platform/nodes/, not prefixed with '_', with its module
    docstring's first line and whether it uses input() (can't run headlessly,
    so the client can grey out Start for it the same way control_panel.py
    disables its own start button). Also carries each script's argument
    schema (see _introspect_node_args()) when discoverable."""
    out: List[dict] = []
    if not _NODES_DIR.is_dir():
        return out
    for py in sorted(_NODES_DIR.glob("*.py")):
        if py.name.startswith("_"):
            continue
        try:
            src = py.read_text(encoding="utf-8")
        except OSError:
            src = ""
        docstring = ""
        m = re.search(r'"""(.*?)"""', src, re.DOTALL)
        if m:
            lines = m.group(1).strip().splitlines()
            if lines:
                docstring = lines[0].strip()[:200]
        out.append({
            "name": py.stem,
            "path": str(py.absolute()),
            "docstring": docstring,
            "interactive": "input(" in src,
            "args": _introspect_node_args(py),
        })
    return out


# ── Test runs ─────────────────────────────────────────────────────────────────
#
# A "test run" is one invocation of `boat test run <manifest.json>` -- the
# automated, CI-style HIL suite runner (boat_cli/test.py + sdk/python/boat/
# test/). Not to be confused with this repo's manual test/*.md TestSuite
# (hand-verified, release-oriented, never touched by anything here) or the
# C++/pytest unit tests -- see AGENTS.md's "Three distinct things..." note.
# Tracked the same way as a node: a subprocess this agent spawns and tails
# the log of. `boat test run` already owns its own gateway lifecycle (per
# its --config environment) and its own report generation, so this agent's
# job is the same as it is for a node -- run the command, somewhere, and
# let a client watch it -- not to re-implement any of that.

def _discover_boat_cli() -> Optional[str]:
    """Locates the `boat` console script -- a pip-installed entry point
    (`pip install -e ./boat-platform/cli`), not something under
    build/{debug,release} like the gateway binary. shutil.which() alone
    isn't fully reliable here: an agent started from a non-interactive
    context (a service manager, a plain `python3 ui/launcher_agent.py`
    from a script) may not have ~/.local/bin on PATH even though `boat`
    is installed there -- the common case for a per-user pip install.
    BOAT_CLI_BIN overrides both, for anything this doesn't find."""
    override = os.environ.get("BOAT_CLI_BIN")
    if override and os.path.isfile(override):
        return override
    found = shutil.which("boat")
    if found:
        return found
    candidate = Path.home() / ".local" / "bin" / "boat"
    if candidate.is_file():
        return str(candidate)
    return None


_BOAT_CLI_BIN = _discover_boat_cli()


@dataclass
class TestRunInstance:
    id: str
    name: str
    manifest_path: str                 # relative to boat-platform/, e.g. "config/tests/manifest_x.json"
    env_config_path: str = ""          # "" = let the manifest's own environment_config decide
    extra_args: List[str] = field(default_factory=list)  # e.g. --stop-on-failure, --parallel 2
    report_dir: str = ""               # auto-assigned (relative to boat-platform/) on first start()
    created_at: float = field(default_factory=time.time)
    started_at: Optional[float] = None
    exit_code: Optional[int] = None
    process: Optional[subprocess.Popen] = field(default=None, repr=False)
    _log: deque = field(default_factory=lambda: deque(maxlen=_LOG_LINES), repr=False)
    _lock: threading.RLock = field(default_factory=threading.RLock, repr=False)
    _log_thread: Optional[threading.Thread] = field(default=None, repr=False)

    def append_log(self, line: str) -> None:
        from datetime import datetime
        ts = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        with self._lock:
            self._log.append({"ts": ts, "text": line.rstrip()})

    def get_log(self) -> List[dict]:
        with self._lock:
            return list(self._log)

    @property
    def running(self) -> bool:
        if self.process is None:
            return False
        return self.process.poll() is None

    @property
    def status(self) -> str:
        if self.process is None:
            return "stopped"
        code = self.process.poll()
        if code is None:
            return "running"
        return "stopped" if code == 0 else f"exited:{code}"

    @property
    def result(self) -> Optional[str]:
        """Friendlier than status/exit_code for a UI badge: None until
        this run has actually finished at least once, then PASS/FAIL
        matching TestSuiteRunner.run()'s own exit-code contract (0 =
        every test in the manifest passed, matching every test file's
        own subprocess-returncode convention -- see runner.py)."""
        if self.exit_code is None:
            return None
        return "PASS" if self.exit_code == 0 else "FAIL"

    def pid(self) -> Optional[int]:
        if self.running and self.process is not None:
            return self.process.pid
        return None

    def uptime(self) -> Optional[float]:
        if self.started_at is None or not self.running:
            return None
        return time.time() - self.started_at

    def start(self) -> None:
        with self._lock:
            if self.running:
                raise RuntimeError(f"test run '{self.id}' is already running (PID {self.pid()})")
            if _BOAT_CLI_BIN is None:
                raise FileNotFoundError(
                    "'boat' CLI not found on this host -- install it "
                    "(pip install -e ./boat-platform/cli) or set BOAT_CLI_BIN")
            manifest_abs = _PROJECT_ROOT / self.manifest_path
            if not manifest_abs.is_file():
                raise FileNotFoundError(f"manifest not found: {self.manifest_path}")
            if not self.report_dir:
                # Relative (like manifest_path/env_config_path) so it's
                # meaningful from either this process's cwd or the
                # subprocess's -- both are _PROJECT_ROOT, see cwd= below.
                self.report_dir = str(Path("reports") / "admin_gui" / self.id)
            cmd = [_BOAT_CLI_BIN, "test", "run", self.manifest_path,
                   "--report-dir", self.report_dir]
            if self.env_config_path:
                cmd += ["--config", self.env_config_path]
            cmd += list(self.extra_args)
            env = os.environ.copy()
            # Same reasoning as NodeInstance.start(): CPython block-buffers
            # stdout whenever it isn't a tty, which a piped subprocess
            # never is -- without this, boat test run's own progress
            # output (and everything the test files under it print) sits
            # invisibly in the child's own libc buffer until it fills or
            # the process exits.
            env["PYTHONUNBUFFERED"] = "1"
            self.exit_code = None
            self.started_at = time.time()
            self.process = subprocess.Popen(
                cmd,
                cwd=str(_PROJECT_ROOT),  # manifest/env/report paths are relative to boat-platform/
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                env=env,
                text=True,
                bufsize=1,
            )
            self.append_log(f"[agent] started PID {self.process.pid} ({' '.join(cmd)})")
            self._log_thread = threading.Thread(target=self._drain_output, daemon=True,
                                                 name=f"testrun-log-{self.id}")
            self._log_thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        with self._lock:
            if not self.running or self.process is None:
                return
            self.append_log("[agent] sending SIGTERM…")
            self.process.terminate()
            try:
                self.process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                self.append_log("[agent] timeout — sending SIGKILL")
                self.process.kill()
                self.process.wait()
            self.exit_code = self.process.returncode
            self.append_log(f"[agent] exited with code {self.exit_code}")
            self.process = None

    def _drain_output(self) -> None:
        assert self.process is not None
        assert self.process.stdout is not None
        try:
            for line in self.process.stdout:
                self.append_log(line)
        except ValueError:
            pass
        with self._lock:
            if self.process:
                self.exit_code = self.process.wait()
                self.process = None
        _save_state()

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "manifest_path": self.manifest_path,
            "env_config_path": self.env_config_path,
            "extra_args": self.extra_args,
            "report_dir": self.report_dir,
            "status": self.status,
            "result": self.result,
            "pid": self.pid(),
            "uptime_sec": self.uptime(),
            "exit_code": self.exit_code,
            "created_at": self.created_at,
            "started_at": self.started_at,
        }


class TestRunRegistry:
    def __init__(self) -> None:
        self._runs: Dict[str, TestRunInstance] = {}
        self._lock = threading.RLock()

    def create(self, name: str, manifest_path: str, env_config_path: str,
               extra_args: List[str]) -> TestRunInstance:
        with self._lock:
            run_id = uuid.uuid4().hex[:8]
            inst = TestRunInstance(
                id=run_id,
                name=name or run_id,
                manifest_path=manifest_path,
                env_config_path=env_config_path or "",
                extra_args=list(extra_args or []),
            )
            self._runs[run_id] = inst
            return inst

    def get(self, run_id: str) -> TestRunInstance:
        with self._lock:
            inst = self._runs.get(run_id)
            if inst is None:
                raise KeyError(run_id)
            return inst

    def list(self) -> List[TestRunInstance]:
        with self._lock:
            return list(self._runs.values())

    def delete(self, run_id: str) -> None:
        with self._lock:
            inst = self.get(run_id)
            if inst.running:
                raise RuntimeError(f"test run '{run_id}' is running; stop it first")
            del self._runs[run_id]

    def update(self, run_id: str, name: str, manifest_path: str, env_config_path: str,
               extra_args: List[str]) -> TestRunInstance:
        """Edit a stopped test run's definition in place -- same
        edit-refused-while-running pattern as NodeRegistry.update()."""
        with self._lock:
            inst = self.get(run_id)
            if inst.running:
                raise RuntimeError(f"test run '{run_id}' is running; stop it first")
            inst.name = name or inst.name
            inst.manifest_path = manifest_path or inst.manifest_path
            inst.env_config_path = env_config_path if env_config_path is not None else inst.env_config_path
            inst.extra_args = list(extra_args) if extra_args is not None else inst.extra_args
            return inst


_test_run_registry = TestRunRegistry()

# ── Persistent definitions ──────────────────────────────────────────────────
#
# Only stopped definitions are stored. A running gateway survives an agent
# restart as a process, and discovery reports it as external:<pid>; saving its
# definition too would produce a second row for the same port/process. After a
# normal stop (or adoption then stop) it is saved and loaded stopped next time.

_STATE_LOCK = threading.Lock()


def _state_payload() -> dict:
    instances = [i.to_definition() for i in _registry.list() if not i.running]
    nodes = [n.to_definition() for n in _node_registry.list() if not n.running]
    return {"version": 1, "instances": instances, "nodes": nodes}


def _save_state() -> None:
    """Atomically persist stopped registry definitions. Failure is logged,
    not raised into the API: a read-only home directory must not turn a
    successful create/stop into an HTTP error."""
    path = _state_file_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with _STATE_LOCK:
            # Snapshot under the same lock as the write: otherwise two
            # concurrent mutations can snapshot out of order and the older
            # snapshot can overwrite the newer one.
            payload = json.dumps(_state_payload(), indent=2, sort_keys=True)
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_text(payload, encoding="utf-8")
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            os.replace(tmp, path)
    except OSError as e:
        print(f"[agent] warning: could not persist registry to {path}: {e}",
              file=sys.stderr)


def _load_state() -> None:
    path = _state_file_path()
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return
    except OSError as e:
        print(f"[agent] warning: could not read registry {path}: {e}",
              file=sys.stderr)
        return
    try:
        doc = json.loads(raw)
        if not isinstance(doc, dict) or doc.get("version") != 1:
            raise ValueError("unsupported state file format")
    except (ValueError, TypeError) as e:
        print(f"[agent] warning: ignoring malformed registry {path}: {e}",
              file=sys.stderr)
        return

    for item in doc.get("instances", []):
        try:
            inst = GatewayInstance(
                id=str(item["id"]),
                name=str(item.get("name") or item["id"]),
                gateway_bin=str(item.get("gateway_bin") or _GW_BIN_DEFAULT),
                can_ifaces=list(item.get("can_ifaces") or []),
                eth_ifaces=list(item.get("eth_ifaces") or []),
                node_plugins=list(item.get("node_plugins") or []),
                grpc_port=int(item["grpc_port"]),
                tick_ms=item.get("tick_ms"),
                tick_us=item.get("tick_us"),
                created_at=float(item.get("created_at") or time.time()),
            )
            _registry.restore(inst)
        except (AttributeError, KeyError, TypeError, ValueError) as e:
            print(f"[agent] warning: skipping invalid persisted instance: {e}",
                  file=sys.stderr)
    for item in doc.get("nodes", []):
        try:
            node = NodeInstance(
                id=str(item["id"]),
                name=str(item.get("name") or item["id"]),
                script_path=str(item["script_path"]),
                target_host=str(item.get("target_host") or ""),
                extra_args=list(item.get("extra_args") or []),
                created_at=float(item.get("created_at") or time.time()),
            )
            _node_registry.restore(node)
        except (AttributeError, KeyError, TypeError, ValueError) as e:
            print(f"[agent] warning: skipping invalid persisted node: {e}",
                  file=sys.stderr)


def _manifest_environment(manifest: Path, env_config: str) -> str:
    """A manifest's environment_config in the form _discover_test_environments()
    uses (relative to boat-platform/), so a client can match the two lists.

    Same rule as ManifestConfig.resolve(): relative to the manifest first;
    if nothing is there, the value stays as written."""
    if not env_config:
        return ""
    candidate = (manifest.parent / env_config).resolve()
    if not candidate.exists():
        return env_config
    try:
        return candidate.relative_to(Path(_PROJECT_ROOT).resolve()).as_posix()
    except ValueError:
        return str(candidate)


def _discover_test_manifests() -> List[dict]:
    """Scans boat-platform/config/tests/ for manifest_*.json files -- the
    naming convention every manifest in this repo follows (see
    manifest_can_loopback.json). Each entry carries enough to populate a
    picker without a client needing to fetch and parse the file itself.
    Swallows any read/parse failure into skipping that file, same
    defensive reasoning as _discover_node_scripts()."""
    out: List[dict] = []
    if not _TESTS_DIR.is_dir():
        return out
    for f in sorted(_TESTS_DIR.glob("manifest_*.json")):
        try:
            doc = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        out.append({
            "path": str(f.relative_to(_PROJECT_ROOT)).replace("\\", "/"),
            "name": doc.get("name", f.stem),
            "description": doc.get("description", ""),
            "environment_config": _manifest_environment(f, doc.get("environment_config", "")),
            "test_count": len(doc.get("tests", [])),
        })
    return out


def _discover_test_environments() -> List[dict]:
    """Scans boat-platform/config/tests/ for env_*.json files -- disjoint
    from manifest_*.json and *.schema.json by naming convention alone, no
    extra filtering needed."""
    out: List[dict] = []
    if not _TESTS_DIR.is_dir():
        return out
    for f in sorted(_TESTS_DIR.glob("env_*.json")):
        try:
            doc = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        gw = doc.get("gateway", {})
        buses = doc.get("buses", {})
        out.append({
            "path": str(f.relative_to(_PROJECT_ROOT)).replace("\\", "/"),
            "name": doc.get("name", f.stem),
            "description": doc.get("description", ""),
            "gateway_address": gw.get("address", ""),
            "buses": {bus_name: b.get("interface", "") for bus_name, b in buses.items()},
        })
    return out


def _read_test_run_report(report_dir: str) -> dict:
    """Reads back what TestSuiteRunner._run_single_test() wrote for a
    given run's report_dir: one subfolder per manifest test entry
    (`<timestamp>_<test_id>/`), each with its own report.json (the
    boat.test.report.TestReport schema -- verdict, steps, assertions,
    ...), report.junit.xml, report.html, stdout.txt/stderr.txt. There is
    no aggregate top-level report file (TestSuiteRunner's own summary is
    stderr-only, never persisted -- see runner.py's _print_summary()), so
    this walks the subfolders and returns each parsed report.json
    directly -- letting a client (admin_gui's report viewer) render
    pass/fail results without needing filesystem/SSH access to this
    host, the same problem the Report directory field's own "no Open
    button" comment describes for the raw path."""
    if not report_dir:
        return {"report_dir": report_dir, "exists": False, "tests": []}
    abs_dir = _PROJECT_ROOT / report_dir
    if not abs_dir.is_dir():
        return {"report_dir": report_dir, "exists": False, "tests": []}
    tests: List[dict] = []
    for entry in sorted(abs_dir.iterdir()):
        if not entry.is_dir():
            continue
        item: Dict[str, object] = {
            "folder": entry.name,
            "has_stdout": (entry / "stdout.txt").is_file(),
            "has_stderr": (entry / "stderr.txt").is_file(),
            "has_html": (entry / "report.html").is_file(),
            "has_junit": (entry / "report.junit.xml").is_file(),
        }
        report_json = entry / "report.json"
        if report_json.is_file():
            try:
                item["report"] = json.loads(report_json.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as e:
                item["error"] = f"failed to parse report.json: {e}"
        else:
            item["error"] = "no report.json in this folder yet"
        tests.append(item)
    return {"report_dir": report_dir, "exists": True, "tests": tests}


# ── Host introspection ───────────────────────────────────────────────────────

def _parse_can_phase(bt: dict) -> dict:
    """One CAN bittiming phase block (`ip -d -j link show`'s
    `linkinfo.info_data.bittiming` or `.data_bittiming`) into a compact
    dict: `bitrate`, `sample_point_pct` (the raw `sample_point` -- a
    0-1 fraction like "0.875" -- converted to a percentage, e.g. 87.5),
    and whichever of `prop_seg`/`phase_seg1`/`phase_seg2`/`sjw` `ip`
    actually reported. Assumes `bt` has a `bitrate` key -- callers check
    that first, same convention as the rest of this file's best-effort
    parsing."""
    phase = {"bitrate": bt["bitrate"]}
    sp = bt.get("sample_point")
    if sp is not None:
        try:
            phase["sample_point_pct"] = round(float(sp) * 100, 1)
        except (TypeError, ValueError):
            pass
    for key in ("prop_seg", "phase_seg1", "phase_seg2", "sjw"):
        if key in bt:
            phase[key] = bt[key]
    return phase


def _parse_can_info_data(info_data: dict) -> Optional[dict]:
    """A type-can link's `linkinfo.info_data` (from `ip -d -j link show`)
    into `{"fd": bool, "nominal": {...}, "data": {...}?}` -- "nominal" is
    the classic-CAN phase (present whenever there's a real bittiming
    block, i.e. this link has actually been configured with a bitrate at
    all), "data" is the FD data-phase (present only when FD is active
    *and* `data_bittiming` was reported). Returns None when there's no
    bittiming to report at all (link exists but was never configured) --
    the caller treats that the same as "config unknown", not an error."""
    bt = info_data.get("bittiming")
    if not bt or "bitrate" not in bt:
        return None
    fd = "FD" in info_data.get("ctrlmode", [])
    result = {"fd": fd, "nominal": _parse_can_phase(bt)}
    if fd:
        dbt = info_data.get("data_bittiming")
        if dbt and "bitrate" in dbt:
            result["data"] = _parse_can_phase(dbt)
    return result


def _list_interfaces() -> List[dict]:
    """Interface listing, mirroring (and now a superset of) ui/launcher.py's
    version -- that tool's own vcan/veth create/delete endpoints are
    unaffected by this agent also having equivalents; either can be used
    against the same host, they just both shell out to the same `ip`
    commands.

    Uses `-d` (details) so `linkinfo.info_kind` -- "can" for physical CAN,
    "vcan" for virtual -- classifies type directly from this one call,
    replacing the separate `ip ... type vcan` lookup an earlier version
    needed just to build a vcan-name set. Also embeds `can_config` (see
    `_parse_can_info_data()`) for a "can" interface, and `None` for
    everything else (vcan has genuinely no bitrate/FD config to report --
    the client shows "virtual" for that case instead, keyed off `type`,
    not off `can_config` being empty)."""
    try:
        raw = subprocess.run(["ip", "-d", "-j", "link", "show"], capture_output=True, text=True, check=True)
        all_ifaces: list = json.loads(raw.stdout)

        out = []
        for iface in all_ifaces:
            name = iface["ifname"]
            flags = iface.get("flags", [])
            link_type = iface.get("link_type", "")
            info = iface.get("linkinfo") or {}
            info_kind = info.get("info_kind")

            if info_kind == "vcan":
                iface_type = "vcan"
            elif info_kind == "can":
                iface_type = "can"
            elif info_kind == "veth":
                iface_type = "veth"
            elif link_type == "ether":
                iface_type = "ether"
            elif link_type == "loopback":
                iface_type = "loopback"
            else:
                iface_type = link_type or "other"

            can_config = None
            if iface_type == "can":
                can_config = _parse_can_info_data(info.get("info_data") or {})

            out.append({
                "name": name,
                "type": iface_type,
                "up": "UP" in flags,
                "lower_up": "LOWER_UP" in flags,
                "operstate": iface.get("operstate", "UNKNOWN"),
                "mac": iface.get("address", ""),
                "can_config": can_config,
            })
        return out
    except (subprocess.CalledProcessError, json.JSONDecodeError, FileNotFoundError) as e:
        raise HTTPException(status_code=500, detail=f"Failed to list interfaces: {e}")


def _sudo_ip(args: List[str], check: bool = True) -> subprocess.CompletedProcess:
    """`sudo -n ip <args>` -- non-interactive (-n), so this fails cleanly
    with a permission error instead of hanging on a password prompt if
    passwordless sudo isn't set up for `ip`/`modprobe` on this host (same
    prerequisite ui/launcher.py's own interface endpoints already
    document)."""
    return subprocess.run(["sudo", "-n", "ip"] + args, capture_output=True, text=True, check=check)


def _ip_error_detail(e: subprocess.CalledProcessError) -> str:
    return (e.stderr or str(e)).strip()


def _is_interface_up(name: str) -> bool:
    return any(i["name"] == name and i["up"] for i in _list_interfaces())


def _read_can_config(name: str) -> Optional[dict]:
    """Current bitrate/data-bitrate/FD state for a real `type can` link
    (physical hardware, never vcan -- vcan's own `linkinfo.info_kind` is
    `"vcan"`, with no `bittiming` at all, matching its own real lack of a
    bitrate concept), as the flat `{"bitrate", "dbitrate", "fd"}` shape
    CanConfigDialog's prefill expects. Built on the same
    `_parse_can_info_data()` the richer per-row `can_config` in
    `_list_interfaces()` uses -- this just flattens it and drops the
    sample-point/seg/sjw detail that shape doesn't need. Returns None for
    anything that isn't a real, already-configured CAN link -- the caller
    falls back to fixed defaults rather than erroring, same reasoning as
    every other best-effort introspection in this file."""
    try:
        raw = subprocess.run(["ip", "-d", "-j", "link", "show", name],
                              capture_output=True, text=True, check=True)
        data = json.loads(raw.stdout)
    except (subprocess.CalledProcessError, json.JSONDecodeError, FileNotFoundError):
        return None
    if not data:
        return None
    info = data[0].get("linkinfo", {})
    if info.get("info_kind") != "can":
        return None
    parsed = _parse_can_info_data(info.get("info_data") or {})
    if not parsed:
        return None
    return {
        "bitrate": parsed["nominal"]["bitrate"],
        "dbitrate": parsed.get("data", {}).get("bitrate"),
        "fd": parsed["fd"],
    }


def _discover_gateway_bins() -> List[str]:
    out = []
    for preset in ("debug", "release"):
        b = _PROJECT_ROOT / "build" / preset / "src" / "gateway" / "grpc_gateway" / "boat_gateway"
        if b.is_file():
            out.append(str(b))
    return out


def _introspect_plugin_config(so_path: Path) -> dict:
    """Reads a plugin's optional config-schema sidecar file --
    <name>.schema.json next to <name>.so, written by the plugin's own
    author and copied there at build time by add_boat_plugin()
    (cmake/BoAtPlugin.cmake) -- describing the JSON config a plugin
    accepts (the ?{...} appended to its .so path) as
    {"key": {"type", "default", "help", ...}, ...}.

    Unlike node scripts, a compiled .so has nothing to import/introspect
    at runtime the way build_parser() lets _introspect_node_args() work --
    this is a static, hand-maintained equivalent instead. Swallows any
    failure (no sidecar file, unreadable, invalid JSON) into an empty
    dict, same reasoning as _introspect_node_args(): a plugin without one
    just doesn't get per-key fields client-side, it never breaks discovery
    for every other plugin."""
    schema_path = so_path.with_suffix("").with_suffix(".schema.json")
    try:
        return json.loads(schema_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def _discover_plugins() -> List[dict]:
    out = []
    for preset in ("debug", "release"):
        plugin_dir = _PROJECT_ROOT / "build" / preset / "src" / "plugins"
        if plugin_dir.is_dir():
            for so_path in sorted(plugin_dir.glob("*/*.so")):
                out.append({
                    "path": str(so_path),
                    "config_schema": _introspect_plugin_config(so_path),
                })
    return out


# ── External (unmanaged) gateway discovery ──────────────────────────────────
#
# This agent only ever *manages* boat_gateway processes it spawned itself
# (InstanceRegistry). But "what gateways are running on this host" is a
# reasonable question regardless of who started them -- someone SSHed in and
# ran one by hand, or a previous agent process exited without stopping its
# children first. Answer it by scanning /proc for boat_gateway processes this
# registry doesn't already know about, recovering their config from
# /proc/<pid>/environ -- the same BOAT_* env vars this agent itself sets when
# it spawns one. Rows can then be stopped by pid or adopted into the registry.
# Linux-only (matches this project's deployment target); returns [] anywhere
# /proc doesn't exist rather than erroring.

def _parse_plugins_env(value: str) -> List[dict]:
    """Parse a BOAT_NODE_PLUGINS env value (path?{json},path2?{json2},...)
    into the structured [{"path", "config"}, ...] form. Splits on commas
    that are NOT inside a {...} span, since a plugin's JSON config can
    itself contain commas (multiple keys)."""
    parts = []
    depth = 0
    current: List[str] = []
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
            except json.JSONDecodeError:
                cfg = {}
            plugins.append({"path": path, "config": cfg})
        else:
            plugins.append({"path": part, "config": {}})
    return plugins


def _absolute_plugin_path(path: str, cwd: Optional[str]) -> str:
    """A plugin path as it was meant in the gateway's own folder, so that it
    still works when this agent starts the gateway again from another one.

    A name without a slash stays as it is: dlopen() looks for those in the
    library search path, not in the current folder."""
    if cwd is None or "/" not in path or os.path.isabs(path):
        return path
    return os.path.normpath(os.path.join(cwd, path))


_CONFIG_UNREADABLE = (
    "the gateway is running, but its configuration cannot be read: it belongs "
    "to another user, is still starting, or its binary has file capabilities "
    "and is older than v0.2.0"
)


def _external_gateway_row(pid: int) -> Optional[dict]:
    """Recover one external gateway's row from /proc, or None if it is not a
    running boat_gateway process. Shared by discovery and adoption.

    A gateway whose environment is not readable is still listed, because it
    occupies a port and a bus: `grpc_port` is then None and `config_error`
    says why (#136)."""
    env: Dict[str, str] = {}
    config_error = None
    try:
        with open(f"/proc/{pid}/comm") as f:
            if f.read().strip() != "boat_gateway":
                return None
        try:
            with open(f"/proc/{pid}/environ", "rb") as f:
                raw_env = f.read()
        except PermissionError:
            raw_env = b""
            config_error = _CONFIG_UNREADABLE
        for kv in raw_env.split(b"\0"):
            if b"=" in kv:
                k, _, v = kv.partition(b"=")
                env[k.decode(errors="replace")] = v.decode(errors="replace")
        try:
            gateway_bin = os.readlink(f"/proc/{pid}/exe")
        except OSError:
            gateway_bin = None
        try:
            cwd = os.readlink(f"/proc/{pid}/cwd")
        except OSError:
            cwd = None
        try:
            # /proc/<pid>'s ctime approximates process start time on Linux --
            # not exact, but good enough for an uptime display.
            started_at = os.stat(f"/proc/{pid}").st_ctime
        except OSError:
            started_at = None
    except OSError:
        return None  # exited mid-scan

    grpc_port: Optional[int] = None
    if config_error is None:
        try:
            grpc_port = int(env.get("BOAT_GRPC_PORT", "50051"))
        except ValueError:
            grpc_port = 50051
    tick_ms_str = env.get("BOAT_NODE_TICK_MS", "")
    tick_us_str = env.get("BOAT_NODE_TICK_US", "")

    return {
        "id": f"external:{pid}",
        "name": "(unmanaged)",
        "gateway_bin": gateway_bin,
        "can_ifaces": [s for s in env.get("BOAT_CAN_INTERFACES", "").split(",") if s],
        "eth_ifaces": [s for s in env.get("BOAT_ETH_INTERFACES", "").split(",") if s],
        "node_plugins": [
            {**p, "path": _absolute_plugin_path(p["path"], cwd)}
            for p in _parse_plugins_env(env.get("BOAT_NODE_PLUGINS", ""))
        ],
        "grpc_port": grpc_port,
        "tick_ms": int(tick_ms_str) if tick_ms_str.isdigit() else None,
        "tick_us": int(tick_us_str) if tick_us_str.isdigit() else None,
        "status": "running",
        "pid": pid,
        "uptime_sec": (time.time() - started_at) if started_at else None,
        "exit_code": None,
        "created_at": started_at,
        "started_at": started_at,
        "managed": False,
        "config_error": config_error,
    }


def _discover_external_gateways(known_pids: set) -> List[dict]:
    if not os.path.isdir("/proc"):
        return []
    out = []
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        pid = int(entry)
        if pid in known_pids:
            continue
        row = _external_gateway_row(pid)
        if row is not None:
            out.append(row)
    return out


# ── FastAPI app ───────────────────────────────────────────────────────────────

app = FastAPI(title="BoAt Launcher Agent")


@app.middleware("http")
async def _guard_agent_requests(request, call_next):
    """Reject DNS-rebinding Host headers and cross-origin browser writes.

    The agent is unauthenticated by decision (#39); these checks remove the
    browser-only attack paths without adding a secret to manage.
    """
    if not _host_allowed(request.headers.get("host", "")):
        return JSONResponse(status_code=403,
                            content={"detail": "Host header is not allowed"})
    if request.method not in ("GET", "HEAD", "OPTIONS") and not _origin_allowed(
            request.headers.get("origin")):
        return JSONResponse(status_code=403,
                            content={"detail": "cross-origin request rejected"})
    return await call_next(request)


class NodePluginSpec(BaseModel):
    path: str
    config: dict = {}


class CreateInstanceRequest(BaseModel):
    name: str = ""
    can_ifaces: List[str] = []
    eth_ifaces: List[str] = []
    node_plugins: List[NodePluginSpec] = []
    grpc_port: Optional[int] = None
    tick_ms: Optional[int] = None
    tick_us: Optional[int] = None
    gateway_bin: Optional[str] = None


@app.get("/api/health")
def api_health():
    return {"ok": True, "hostname": socket.gethostname(), "instance_count": len(_registry.list())}


@app.get("/api/host/info")
def api_host_info():
    return {
        "hostname": socket.gethostname(),
        "interfaces": _list_interfaces(),
        "gateway_bins": _discover_gateway_bins(),
        "plugins": _discover_plugins(),
        "boat_cli_bin": _BOAT_CLI_BIN,  # None = 'boat' not found on this host; New Test Run should grey out
    }


def _reject_if_external(instance_id: str) -> None:
    """external:<pid> ids are discovered, not created by this agent -- it
    has no stored definition for them, so Edit/Start/Delete don't make sense
    until adopted. Stop is handled separately (plain signal by pid), and
    Adopt creates the tracked definition."""
    if instance_id.startswith("external:"):
        raise HTTPException(
            status_code=400,
            detail="this gateway isn't managed by this agent (discovered "
                   "running, not started via this API) -- only Stop and "
                   "Adopt are supported for it",
        )


class AdoptInstanceRequest(BaseModel):
    name: str = ""


@app.post("/api/instances/{instance_id}/adopt")
def api_adopt_instance(instance_id: str, req: AdoptInstanceRequest):
    """Promote a discovered external:<pid> gateway into the tracked registry.

    Adoption changes only ownership/tracking -- it does not restart the
    gateway. The recovered config becomes editable once the process is
    stopped, and Start then spawns a normal agent-owned process.
    """
    if not instance_id.startswith("external:"):
        raise HTTPException(status_code=400,
                            detail="only an external:<pid> row can be adopted")
    pid = _external_pid(instance_id)
    row = _external_gateway_row(pid)
    if row is None:
        raise HTTPException(status_code=404,
                            detail="process not found (it may have already exited)")
    if row.get("config_error"):
        raise HTTPException(status_code=409,
                            detail=f"cannot adopt pid {pid}: {row['config_error']}")
    try:
        inst = _registry.adopt(pid, req.name, row)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e))
    _save_state()
    return inst.to_dict()


@app.get("/api/instances")
def api_list_instances():
    managed = [i.to_dict() for i in _registry.list()]
    known_pids = {pid for pid in (i.pid() for i in _registry.list()) if pid is not None}
    external = _discover_external_gateways(known_pids)
    return {"instances": managed + external}


@app.post("/api/instances")
def api_create_instance(req: CreateInstanceRequest):
    try:
        inst = _registry.create(
            name=req.name,
            can_ifaces=req.can_ifaces,
            eth_ifaces=req.eth_ifaces,
            node_plugins=[p.model_dump() for p in req.node_plugins],
            grpc_port=req.grpc_port,
            tick_ms=req.tick_ms,
            tick_us=req.tick_us,
            gateway_bin=req.gateway_bin,
        )
    except (ValueError, RuntimeError) as e:
        raise HTTPException(status_code=400, detail=str(e))
    _save_state()
    return inst.to_dict()


@app.get("/api/instances/{instance_id}")
def api_get_instance(instance_id: str):
    _reject_if_external(instance_id)
    try:
        return _registry.get(instance_id).to_dict()
    except KeyError:
        raise HTTPException(status_code=404, detail="instance not found")


@app.put("/api/instances/{instance_id}")
def api_update_instance(instance_id: str, req: CreateInstanceRequest):
    _reject_if_external(instance_id)
    try:
        inst = _registry.update(
            instance_id=instance_id,
            name=req.name,
            can_ifaces=req.can_ifaces,
            eth_ifaces=req.eth_ifaces,
            node_plugins=[p.model_dump() for p in req.node_plugins],
            grpc_port=req.grpc_port,
            tick_ms=req.tick_ms,
            tick_us=req.tick_us,
            gateway_bin=req.gateway_bin,
        )
    except KeyError:
        raise HTTPException(status_code=404, detail="instance not found")
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    _save_state()
    return inst.to_dict()


@app.post("/api/instances/{instance_id}/start")
def api_start_instance(instance_id: str):
    _reject_if_external(instance_id)
    try:
        inst = _registry.get(instance_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="instance not found")
    try:
        inst.start()
    except (RuntimeError, FileNotFoundError) as e:
        raise HTTPException(status_code=409, detail=str(e))
    _save_state()
    return inst.to_dict()


@app.post("/api/instances/{instance_id}/stop")
def api_stop_instance(instance_id: str):
    if instance_id.startswith("external:"):
        pid = _external_pid(instance_id)
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            raise HTTPException(status_code=404, detail="process not found (it may have already exited)")
        except PermissionError:
            raise HTTPException(status_code=403, detail=f"no permission to signal pid {pid} (owned by a different user?)")
        return {"id": instance_id, "pid": pid, "status": "stopping"}
    try:
        inst = _registry.get(instance_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="instance not found")
    try:
        inst.stop()
    except PermissionError:
        raise HTTPException(status_code=403,
                            detail="no permission to signal the adopted gateway")
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e))
    _save_state()
    return inst.to_dict()


@app.get("/api/instances/{instance_id}/log")
def api_instance_log(instance_id: str):
    if instance_id.startswith("external:"):
        return {"log": [{"ts": "", "text": "(log not captured -- this gateway "
                                            "wasn't started by this agent, so "
                                            "its stdout/stderr was never piped here)"}]}
    try:
        inst = _registry.get(instance_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="instance not found")
    return {"log": inst.get_log()}


@app.delete("/api/instances/{instance_id}")
def api_delete_instance(instance_id: str):
    _reject_if_external(instance_id)
    try:
        _registry.delete(instance_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="instance not found")
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e))
    _save_state()
    return {"ok": True}


@app.get("/api/instances/{instance_id}/sim-state")
def api_instance_sim_state(instance_id: str):
    _reject_if_external(instance_id)
    try:
        inst = _registry.get(instance_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="instance not found")
    if not inst.running:
        return {"connected": False, "error": "instance not running"}
    try:
        from boat.client import BoAtClient
        from boat.v1 import simulation_pb2
        client = BoAtClient(f"localhost:{inst.grpc_port}")
        req = simulation_pb2.GetSimulationStateRequest(simulation_id="")
        resp = client.simulation.GetSimulationState(req)
        sim = resp.simulation
        return {
            "connected": True,
            "state": _SIM_STATE_NAMES.get(sim.state, "UNKNOWN"),
            "state_code": sim.state,
            "tick": sim.tick,
            "simulation_id": sim.simulation_id,
            "scenario_id": sim.scenario_id,
        }
    except Exception as e:
        return {"connected": False, "error": str(e)}


# ── Node endpoints ────────────────────────────────────────────────────────────

class CreateNodeRequest(BaseModel):
    name: str = ""
    script_path: str
    target_host: str = ""
    extra_args: List[str] = []


@app.get("/api/node-scripts")
def api_list_node_scripts():
    return {"scripts": _discover_node_scripts()}


@app.get("/api/nodes")
def api_list_nodes():
    return {"nodes": [n.to_dict() for n in _node_registry.list()]}


@app.post("/api/nodes")
def api_create_node(req: CreateNodeRequest):
    n = _node_registry.create(req.name, req.script_path, req.target_host, req.extra_args)
    _save_state()
    return n.to_dict()


@app.get("/api/nodes/{node_id}")
def api_get_node(node_id: str):
    try:
        return _node_registry.get(node_id).to_dict()
    except KeyError:
        raise HTTPException(status_code=404, detail="node not found")


@app.put("/api/nodes/{node_id}")
def api_update_node(node_id: str, req: CreateNodeRequest):
    try:
        n = _node_registry.update(node_id, req.name, req.script_path, req.target_host, req.extra_args)
    except KeyError:
        raise HTTPException(status_code=404, detail="node not found")
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e))
    _save_state()
    return n.to_dict()


@app.post("/api/nodes/{node_id}/start")
def api_start_node(node_id: str):
    try:
        n = _node_registry.get(node_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="node not found")
    try:
        n.start()
    except (RuntimeError, FileNotFoundError) as e:
        raise HTTPException(status_code=409, detail=str(e))
    _save_state()
    return n.to_dict()


@app.post("/api/nodes/{node_id}/stop")
def api_stop_node(node_id: str):
    try:
        n = _node_registry.get(node_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="node not found")
    n.stop()
    _save_state()
    return n.to_dict()


@app.get("/api/nodes/{node_id}/log")
def api_node_log(node_id: str):
    try:
        n = _node_registry.get(node_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="node not found")
    return {"log": n.get_log()}


@app.delete("/api/nodes/{node_id}")
def api_delete_node(node_id: str):
    try:
        _node_registry.delete(node_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="node not found")
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e))
    _save_state()
    return {"ok": True}


# ── Test run endpoints ───────────────────────────────────────────────────────

class CreateTestRunRequest(BaseModel):
    name: str = ""
    manifest_path: str
    env_config_path: str = ""
    extra_args: List[str] = []


@app.get("/api/test-manifests")
def api_list_test_manifests():
    return {"manifests": _discover_test_manifests()}


@app.get("/api/test-environments")
def api_list_test_environments():
    return {"environments": _discover_test_environments()}


@app.get("/api/test-runs")
def api_list_test_runs():
    return {"runs": [r.to_dict() for r in _test_run_registry.list()]}


@app.post("/api/test-runs")
def api_create_test_run(req: CreateTestRunRequest):
    r = _test_run_registry.create(req.name, req.manifest_path, req.env_config_path, req.extra_args)
    return r.to_dict()


@app.get("/api/test-runs/{run_id}")
def api_get_test_run(run_id: str):
    try:
        return _test_run_registry.get(run_id).to_dict()
    except KeyError:
        raise HTTPException(status_code=404, detail="test run not found")


@app.put("/api/test-runs/{run_id}")
def api_update_test_run(run_id: str, req: CreateTestRunRequest):
    try:
        r = _test_run_registry.update(run_id, req.name, req.manifest_path,
                                       req.env_config_path, req.extra_args)
    except KeyError:
        raise HTTPException(status_code=404, detail="test run not found")
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e))
    return r.to_dict()


@app.post("/api/test-runs/{run_id}/start")
def api_start_test_run(run_id: str):
    try:
        r = _test_run_registry.get(run_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="test run not found")
    try:
        r.start()
    except (RuntimeError, FileNotFoundError) as e:
        raise HTTPException(status_code=409, detail=str(e))
    return r.to_dict()


@app.post("/api/test-runs/{run_id}/stop")
def api_stop_test_run(run_id: str):
    try:
        r = _test_run_registry.get(run_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="test run not found")
    r.stop()
    return r.to_dict()


@app.get("/api/test-runs/{run_id}/log")
def api_test_run_log(run_id: str):
    try:
        r = _test_run_registry.get(run_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="test run not found")
    return {"log": r.get_log()}


@app.get("/api/test-runs/{run_id}/report")
def api_test_run_report(run_id: str):
    try:
        r = _test_run_registry.get(run_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="test run not found")
    return _read_test_run_report(r.report_dir)


@app.delete("/api/test-runs/{run_id}")
def api_delete_test_run(run_id: str):
    try:
        _test_run_registry.delete(run_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="test run not found")
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e))
    return {"ok": True}


# ── Interface endpoints ──────────────────────────────────────────────────────
# Create/configure/up/down for network interfaces on this host -- vcan/veth
# creation mirrors ui/launcher.py's own equivalent endpoints exactly (same
# `ip`/`modprobe` commands; either tool can be used against the same host).
# CAN bitrate configuration is new here -- it applies to any `type can` link
# (virtual or physical), matching the reference commands in
# boat_cli/bus_setup_context.py's "Physical CAN" section. Deliberately no
# *delete* for anything but vcan/veth: a real network device isn't something
# this tool should be able to remove, only bring up/down or reconfigure.

@app.get("/api/interfaces")
def api_list_interfaces():
    return {"interfaces": _list_interfaces()}


class CreateVcanRequest(BaseModel):
    name: str = "vcan0"


class CreateVethRequest(BaseModel):
    name: str = "veth0"


class CanConfigRequest(BaseModel):
    bitrate: int
    dbitrate: Optional[int] = None
    fd: bool = False


_MAX_IFNAME_LEN = 15  # Linux IFNAMSIZ - 1 -- a kernel-enforced hard limit on
                      # any interface name, not a convention. Checked here so
                      # a too-long name fails with a clear message instead of
                      # `ip`'s own cryptic '"name" not a valid ifname' --
                      # found by hitting exactly this with a 20-char veth
                      # peer name during this feature's own verification.


def _check_ifname(name: str) -> None:
    if not name or len(name) > _MAX_IFNAME_LEN:
        raise HTTPException(
            status_code=400,
            detail=f"'{name}' is not a valid interface name -- Linux interface "
                   f"names must be 1-{_MAX_IFNAME_LEN} characters",
        )


@app.post("/api/interfaces/vcan")
def api_create_vcan(req: CreateVcanRequest):
    _check_ifname(req.name)
    try:
        subprocess.run(["sudo", "-n", "modprobe", "vcan"], capture_output=True, check=False)
        _sudo_ip(["link", "add", req.name, "type", "vcan"])
        _sudo_ip(["link", "set", req.name, "up"])
    except subprocess.CalledProcessError as e:
        raise HTTPException(status_code=400, detail=_ip_error_detail(e))
    return {"ok": True, "name": req.name}


@app.delete("/api/interfaces/vcan/{name}")
def api_delete_vcan(name: str):
    try:
        _sudo_ip(["link", "delete", name])
    except subprocess.CalledProcessError as e:
        raise HTTPException(status_code=400, detail=_ip_error_detail(e))
    return {"ok": True, "name": name}


@app.post("/api/interfaces/veth")
def api_create_veth(req: CreateVethRequest):
    _check_ifname(req.name)
    peer = f"{req.name}_peer"
    if len(peer) > _MAX_IFNAME_LEN:
        raise HTTPException(
            status_code=400,
            detail=f"'{req.name}' is too long for a veth pair -- the "
                   f"auto-generated peer name '{peer}' would be {len(peer)} "
                   f"characters, over Linux's {_MAX_IFNAME_LEN}-character "
                   f"interface name limit. Use a name of "
                   f"{_MAX_IFNAME_LEN - len('_peer')} characters or fewer.",
        )
    try:
        _sudo_ip(["link", "add", req.name, "type", "veth", "peer", "name", peer])
        _sudo_ip(["link", "set", req.name, "up"])
        _sudo_ip(["link", "set", peer, "up"])
    except subprocess.CalledProcessError as e:
        raise HTTPException(status_code=400, detail=_ip_error_detail(e))
    return {"ok": True, "interfaces": [req.name, peer]}


@app.delete("/api/interfaces/veth/{name}")
def api_delete_veth(name: str):
    # Deleting either end of a veth pair removes both -- ip's own behavior,
    # not something this endpoint needs to special-case.
    try:
        _sudo_ip(["link", "delete", name])
    except subprocess.CalledProcessError as e:
        raise HTTPException(status_code=400, detail=_ip_error_detail(e))
    return {"ok": True, "name": name}


@app.post("/api/interfaces/{name}/up")
def api_interface_up(name: str):
    try:
        _sudo_ip(["link", "set", name, "up"])
    except subprocess.CalledProcessError as e:
        raise HTTPException(status_code=400, detail=_ip_error_detail(e))
    return {"ok": True, "name": name}


@app.post("/api/interfaces/{name}/down")
def api_interface_down(name: str):
    try:
        _sudo_ip(["link", "set", name, "down"])
    except subprocess.CalledProcessError as e:
        raise HTTPException(status_code=400, detail=_ip_error_detail(e))
    return {"ok": True, "name": name}


@app.get("/api/interfaces/{name}/can-config")
def api_get_can_config(name: str):
    cfg = _read_can_config(name)
    if cfg is None:
        raise HTTPException(
            status_code=404,
            detail=f"'{name}' is not a real CAN interface, or its current "
                   f"config couldn't be read (vcan has no bitrate to read back)",
        )
    return cfg


@app.post("/api/interfaces/{name}/can-config")
def api_can_config(name: str, req: CanConfigRequest):
    """`ip link set <name> {up|down} type can bitrate <b> [dbitrate <d> fd
    {on|off}]` -- the exact reference commands in bus_setup_context.py's
    "Physical CAN" section, for any type-can link (real hardware or vcan,
    though vcan has no physical bitrate and the kernel will reject it --
    that error comes back to the caller same as any other, not
    special-cased here).

    Two real bugs, found on real hardware (a PEAK PCAN-USB Pro FD) and
    fixed here:

    1. `fd` is *always* passed explicitly now, `on` or `off` -- the CAN
       netlink interface only updates the fields a `type can` message
       actually includes; anything omitted keeps its *previous* value.
       The original version only ever appended `fd on` (when requested)
       and never `fd off`, so unchecking CAN FD against an
       already-FD-enabled interface silently left FD (and its stale
       `dbitrate`) untouched while the classic bitrate still applied --
       confirmed directly: `bitrate` changed, `ctrlmode` kept `["FD"]`
       and the old `data_bittiming.bitrate`.
    2. The interface is restored to whatever up/down state it was in
       *before* this call, instead of unconditionally ending up "up". A
       bitrate change is rejected by the kernel while the link is up, so
       this still has to bring it down first regardless -- but previously
       it then always brought it back up, silently undoing a Down a
       caller had just performed deliberately right before configuring."""
    was_up = _is_interface_up(name)
    try:
        _sudo_ip(["link", "set", name, "down"], check=False)
        state = "up" if was_up else "down"
        args = ["link", "set", name, state, "type", "can", "bitrate", str(req.bitrate)]
        if req.fd:
            args += ["dbitrate", str(req.dbitrate or req.bitrate), "fd", "on"]
        else:
            args += ["fd", "off"]
        _sudo_ip(args)
    except subprocess.CalledProcessError as e:
        raise HTTPException(status_code=400, detail=_ip_error_detail(e))
    return {"ok": True, "name": name, "bitrate": req.bitrate, "dbitrate": req.dbitrate,
            "fd": req.fd, "up": was_up}


_load_state()


if __name__ == "__main__":
    print(f"BoAt Launcher Agent → http://{_AGENT_BIND}:{_AGENT_PORT}")
    if not _is_loopback_bind(_AGENT_BIND):
        print(f"WARNING: listening on {_AGENT_BIND}; anyone who can reach this port "
              "can run processes on this host (see SECURITY.md)")
    print(f"Default gateway binary: {_GW_BIN_DEFAULT}")
    print(f"Base gRPC port for auto-allocation: {_BASE_PORT}")
    uvicorn.run(app, host=_AGENT_BIND, port=_AGENT_PORT, log_level="warning")
