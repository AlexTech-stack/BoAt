# AGENTS.md — BoAt Platform

> **Sibling file: `CLAUDE.md`.** The two are split by *audience*, not by depth: this file is
> what opencode (see `.opencode/`) and any other agent following the AGENTS.md convention
> loads; `CLAUDE.md` is what Claude Code loads. They describe the same repository and must
> never disagree. **Any change you make here to a fact about the codebase has to land in
> `CLAUDE.md` too** — otherwise Claude Code keeps acting on the stale version and nobody
> notices, because neither file's readers see the other. Neither is authoritative over the
> other; the source code is authoritative over both. This file is the longer of the two and
> carries operational detail `CLAUDE.md` only summarizes.

> **Project status is stated in one place: [`README.md`](README.md).** Neither this file nor
> its sibling carries a status or stability line — three copies of that statement had already
> drifted into three different promises, which is the thing the dual-file rule exists to
> prevent. The README is the single source; `CHANGELOG.md` records what changed and
> [`boat-platform/project-plan.md`](boat-platform/project-plan.md) says which requirements are
> unmet.

## Supported platforms

**The gateway is Linux-only; the clients are OS-agnostic.** Split by which machine a component
runs on:

- **Gateway host — Linux only** (Ubuntu 22.04 / 24.04): `boat_gateway` and its `.so` plugins,
  `ui/launcher_agent.py` and `ui/launcher.py` (they shell out to `ip`/`modprobe`/`sudo` and
  read `/proc`), `boat test run` when it starts its own gateway (`boat/test/check.py` reads
  `/sys/class/net`), and the `start_*.sh`/`stop_*.sh` scripts. The gateway is built on
  SocketCAN/vcan, `AF_PACKET`, `timerfd` and `dlopen`; no Windows or macOS port is planned.
  `boat-platform/CMakeLists.txt` fails at configure time when `CMAKE_SYSTEM_NAME` is not
  `Linux`, and the `_WIN32` branches in `src/core/plugin/plugin_manager.cpp` are a deliberate
  rejection, not an unfinished port.
- **Clients — any OS** with Python 3.11+: the `boat-py` SDK, the `boat` CLI against a remote
  gateway (`--host` / `BOAT_HOST`), `admin_gui/`, the other web UIs and `tools/` services, node
  scripts, and offline tools (`boat trace score`, `tools/dbc2boatjson.py`). Pure Python with no
  OS-specific code paths, but CI only exercises Linux.

Canonical user-facing statement: `boat-platform/README.md#supported-platforms`. Don't add
Windows-port scaffolding or docs that imply one.

## Repository structure

- **`boat-platform/`** — Main platform (C++20, CMake+Ninja, gRPC)
  - `src/core/` — Simulation engine (scheduler, signal router, determinism, plugin mgr, `core::Frame`)
  - `src/gateway/grpc_gateway/` — gRPC server → `boat_gateway` binary, listens on `0.0.0.0:50051` by default (`BOAT_GRPC_PORT` overrides — needed to run more than one instance on one host; the gateway refuses to start rather than silently sharing a port via gRPC's `SO_REUSEPORT`, see `backlog/gateway_backlog.md`)
  - `src/hil/` — HIL bridge (CAN/Ethernet drivers, bus registries, tick timer)
    - `can/` — `SocketCanDriver` (raw AF_CAN/SOCK_RAW), `PhysicalCanDriver` (sysfs-probing physical HW)
    - `virtual/` — `VirtualCanDriver` (SocketCan wrapper for vcan*)
    - `ethernet/` — Ethernet drivers (virtual multicast, raw AF_PACKET)
    - `pdu/com/` — COM signal library (bit pack/unpack, E2E CRC, Intel/Motorola)
    - `pdu/tick_timer.h/.cpp` — Dual-backend tick timer (sleep_for / timerfd)
  - `src/store/` — SQLite event/trace/config stores
  - `src/ipc/` — Inter-process comm (gRPC, iceoryx2 SHM, UDS)
  - `src/plugins/` — Built-in plugins (all v9 ABI, `on_frame`/`set_frame_publisher`).
    Plugins own **stateful conversations / variation** only; stateless CAN/Ethernet
    transport is core (see the `FrameSink` note under Replay).
    - `pdu_router/` — PduRouter plugin (routes PDUs over CAN/Ethernet, transmission engine, deadline monitoring, groups)
    - `can_tp/` — ISO 15765-2 CAN Transport Protocol (segmentation/reassembly)
    - `someip/` — SOME/IP plugin (experimental: protocol constants + a service-discovery stub; the request/response responder is not wired)
    - `tcp/` — TCP transport plugin (experimental: state machine only, no API yet to open a listener or connection; transmits via the core Eth registry when gateway-resident)
    - `probe/` — gateway conformance probe (verifies delivery, declared_buses filtering, self-sent tagging, round-trip from inside the dispatch loop)
  - `src/replay/` — Replay engine
  - `proto/boat/v1/` — the protobuf files declaring the gRPC services; counts and the
    per-service RPC lists are generated into `docs/api/protobuf-definitions.md`
    (`tools/gen_proto_docs.py`, checked by CI)
  - `sdk/python/` — `boat-py` package (BoAtClient gRPC client, frame/PDU/scenario/simulation/debug/fault/metrics/trace nodes, trace tools)
  - `sdk/cpp/include/boat/` — C++ SDK headers
    - `plugin.h` — Plugin ABI v9 (unified `on_frame`, `set_frame_publisher`, `declared_buses`, `set_time_source`)
    - `frame.h` — Unified `BoatFrame` type (CAN, CANFD, Ethernet, TCP, PDU bus types)
    - `can_tp.h` — Standalone CanTp C API (can_tp_send, can_tp_configure, can_tp_remove)
    - `someip.h` — SOME/IP protocol constants
  - `cli/` — `boat-cli` package (Typer CLI: `boat ai|sim|scenario|replay|plugin|can-tp|frame|pdu|db|fault|metrics|test|trace` — there is no `can`/`eth` subcommand, see "CLI CAN commands" below)
  - `config/` — PDU database JSON files
  - `demo/` — Demo node scripts (not web UI; scenario-specific, e.g. `cyclic_sender_node.py`'s CAN-ID start/stop trigger)
  - `nodes/` — General-purpose node scripts, discoverable/runnable two ways: `ui/control_panel.py`'s "Nodes" web UI (any `.py` file not prefixed `_`, auto-listed with its module docstring's first line), and `ui/launcher_agent.py`/`admin_gui`'s Nodes tab (same discovery, but as a tracked, multi-node, multi-host registry -- see "Launcher Agent"/"Admin GUI" below). Each script accepts `--address` (default `None`, so `BOAT_HOST` decides when omitted) and its own behavior flags -- see `cyclic_can_sender.py` (configurable periodic CAN(FD) frame) and `can_request_responder.py` (replies to one CAN ID with a fixed response) for the raw-CAN pattern, or `pdu_cyclic_publisher.py`/`can_tp_trigger_sender.py` for the equivalent pattern **through a plugin** (`pdu_router`/`can_tp` respectively) instead of the gateway's core FrameSink -- see "Plugin-based node scripts" below. `control_panel.py` always passes `--address <its gateway field>` explicitly; `launcher_agent.py` sets `BOAT_HOST` in the spawned process's env instead -- both work since `--address` defaults to `None`.
- **`ui/`** — 8 standalone FastAPI/uvicorn web services requiring a running gateway (launcher:8086, dashboard:8080, commander:8082, control_panel:8081, recorder:8083, debug:8084, system_dashboard:8081, launcher_agent:8090). `start_ui.sh` launches only 5 of them — see "UI services" below. Every port has a `BOAT_*_PORT` env override; note `control_panel` and `system_dashboard` share 8081 by default, as do `launcher_agent` and `tools/eth_trace_analyzer.py` on 8090. The dashboard also streams `MetricsService` into a live metrics panel. Every `ui/`/`tools/` web service binds `127.0.0.1` by default; each has a `BOAT_*_BIND` override, and a routable address is an explicit opt-in. The PDU/trace editing endpoints are confined to their config/traces roots; `BOAT_CMD_PDU_DIRS` (separated like `PATH`) replaces the Commander's database folder.
- **`tools/`** — 4 standalone web tools started by `start_tools.sh` (pdu_editor:8087, trace_analyzer:8088, trace_editor:8089, eth_trace_analyzer:8090), plus the plain scripts `dbc2boatjson.py` (DBC → PDU-database JSON) and `test_vw_mlb_replay.py`
- **`tools/dbc/`** — on-demand fetch of comma.ai's opendbc DBC files (`fetch_opendbc.sh`, download-only; the fetched files and any derived JSON are gitignored and must not be committed — see `tools/dbc/README.md`)
- **`admin_gui/`** — PySide6 desktop client for one or more launcher agents (repo root, **not** under `boat-platform/`) — see "Admin GUI" below
- **`traces/`** — Trace output directory (gitignored)

## Build & run

```bash
# Build C++ (presets: debug, release, asan, tsan, coverage)
cmake --preset debug && cmake --build --preset debug

# Gateway binary
build/debug/src/gateway/grpc_gateway/boat_gateway

# Prerequisites (Ubuntu 22.04 ships CMake 3.22 — need 3.24+)
# Rust toolchain required (transitive dep of iceoryx2 for SHM IPC)
# libacl1-dev for sys/acl.h (CMake auto-downloads if missing)
sudo apt install cmake ninja-build g++ libacl1-dev
curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh

# Run gateway with virtual CAN
sudo modprobe vcan
sudo ip link add vcan0 type vcan && sudo ip link set vcan0 up
BOAT_CAN_INTERFACES=vcan0 ./build/debug/src/gateway/grpc_gateway/boat_gateway

# Run gateway with physical CAN (e.g. PEAK PCAN-USB Pro FD)
sudo ip link set can0 up type can bitrate 500000
sudo ip link set can1 up type can bitrate 500000
BOAT_CAN_INTERFACES=can0,can1,vcan0 ./build/debug/src/gateway/grpc_gateway/boat_gateway

# Enable CAN FD (optional, requires FD-capable hardware)
sudo ip link set can0 up type can bitrate 500000 dbitrate 2000000 fd on

# Run gateway with plugins (PduRouter for PDU routing + CanTp for transport)
BOAT_CAN_INTERFACES=vcan0 \
  BOAT_NODE_PLUGINS=./build/debug/src/plugins/pdu_router/pdu_router.so,\
./build/debug/src/plugins/can_tp/can_tp.so?{\"iface\":\"vcan0\"} \
  ./build/debug/src/gateway/grpc_gateway/boat_gateway

# Run gateway with all kept plugins
BOAT_CAN_INTERFACES=vcan0 \
  BOAT_NODE_PLUGINS=./build/debug/src/plugins/pdu_router/pdu_router.so,\
./build/debug/src/plugins/can_tp/can_tp.so?{\"iface\":\"vcan0\"},\
./build/debug/src/plugins/someip/someip.so,\
./build/debug/src/plugins/tcp/tcp.so?{\"iface\":\"eth0\"} \
  ./build/debug/src/gateway/grpc_gateway/boat_gateway

# Ethernet onto a real link (veth pair or physical NIC) needs the raw: prefix
# and CAP_NET_RAW. The setcap target is opt-in and must be rerun after every
# rebuild (file capabilities live on the binary's inode).
sudo ip link add veth0 type veth peer name veth1 && sudo ip link set veth0 up && sudo ip link set veth1 up
cmake --build --preset debug --target setcap
BOAT_ETH_INTERFACES=raw:veth0 ./build/debug/src/gateway/grpc_gateway/boat_gateway
```

**Ethernet entries: `raw:<ifname>` vs bare name.** Only `raw:<ifname>` opens the Linux
interface (`RawSocketEthernetDriver`, `AF_PACKET`) — for a veth pair exactly as for a
physical NIC; it is registered under the bare name, so `--iface veth0` still applies. A
bare entry (`veth0`, or `veth0:<mcast>:<port>`) selects `VirtualEthernetDriver`: a
BoAt-to-BoAt UDP multicast bus (default `239.255.0.(N+1):(51000+N)` by position, TTL 1,
multicast loopback off) on which the name is only a label. Nothing it sends reaches the
named link or any socket on this host, and nothing injected on the link reaches it — so
`tcpdump -i veth1` against a bare `veth0` stays empty. Without `CAP_NET_RAW` a `raw:`
entry fails to open; startup then prints `[Gateway] ERROR: raw Ethernet interface '<if>'
needs CAP_NET_RAW ... sudo setcap cap_net_raw+ep <this binary's path>` (the driver keeps
the failing errno in `open_errno()`, rendered by `DescribeRawOpenFailure()`), and
`EffectiveConfig.warnings` gets the same text with `<gateway binary>` in place of the path,
since that document must stay byte-identical across hosts. The gateway keeps running
without the interface. `ENODEV` (no such interface) gets its own message.

TCP's `iface` is a tag on frames it publishes through the gateway's `FrameSink`; it does
**not** open a second wire path. The plugin's own AF_PACKET socket/RX thread is opt-in with
`"standalone":true` and requires an iface. Gateway-resident instances leave it false.

**The TCP plugin is experimental.** Its state machine is unit-tested (`boat_unit_tcp_state`,
`boat_unit_tcp_options`), but nothing outside those tests can open a listener or a connection:
there is no config key, gRPC service or exported C function that does it, so the plugin cannot
be driven end to end yet. Its config keys are the ones in `src/plugins/tcp/tcp.schema.json` —
there is no `mode` or `listen_port` key. The `demo/tcp_plugin/` scripts that used the removed
`boat.tcp` C-API wrapper are gone with it.

## CAN Hardware Integration

The gateway distinguishes between virtual (`vcan*`) and physical CAN interfaces at startup:
- `vcan*` → `VirtualCanDriver` (wraps SocketCAN)
- all others → `PhysicalCanDriver` (reads sysfs for driver metadata, e.g. `peak_usb`)

The `ListBuses` gRPC response now returns per-interface metadata (driver name, state, FD support, bitrate).

**RX buffer and bus health.** SocketCAN sockets request a larger `SO_RCVBUF` at
open (`BOAT_CAN_RCVBUF` bytes, default 4 MiB; `0` leaves the kernel default) —
the stock ~208 KB is a few milliseconds of a loaded FD bus, and an overflow used
to drop frames with no counter and no log line. The kernel caps the value at
`net.core.rmem_max`; the driver reads back the applied size and says so on
stderr when it is smaller than requested. Error frames are opted in via
`CAN_RAW_ERR_FILTER`, classified (bus-off, error-passive, error-warning,
restarted) and counted; they are never delivered to plugins as data. Bus health
is exposed as `can.<iface>.<field>` metric points (`rx_dropped`,
`device_rx_dropped`, `device_rx_errors`, `error_frames`, `bus_off_events`,
`tec`, `rec`, `bus_state`) through `MetricsService` — `GetMetrics` appends a
snapshot, `StreamMetrics` pushes one per second. Controller state and TEC/REC
come from netlink (`IFLA_CAN_STATE` / `IFLA_CAN_BERR_COUNTER`, physical CAN
only); before this, bus-off and idle looked identical from the outside.

**Frame format is explicit, not inferred from the ID.** `CanFrame.flags` bit
`0x10` (`boat::hil::kCanFlagExtended` / `BOAT_CAN_FLAG_EXTENDED` in the plugin
ABI) carries 29-bit format, because `can_id > 0x7FF` is not a format signal —
an extended `0x123` is a different frame from a standard `0x123` and arbitrates
differently. `SocketCanDriver::ReadFrame` sets it from `CAN_EFF_FLAG` (which is
then masked off `can_id`), `WriteFrame` honours it and masks BoAt's own bits
before handing the kernel its flag byte, and the fallback (`can_id > 0x7FF`)
still covers producers that never set it. The trace importer sets it from the
source file's IDE and `boat replay export` writes `CAN_EFF_FLAG` back, so an
extended identifier below `0x800` round-trips through replay, export and RX —
before this it was silently emitted as a standard frame (issue #34).

**TX reports what the driver did, and never mangles a frame.** `CanFrame.flags`
bit `0x20` (`kCanFlagRtr` / `BOAT_CAN_FLAG_RTR`) carries classic-CAN remote
frames; CAN FD cannot also be RTR. `HilBridge::SendFrame` returns the driver
result, `CanBusRegistry`/`EthernetBusRegistry` propagate it (and skip the local
self-sent echo on failure), `FrameSink` validates lengths before dispatch, and
`FrameService.SendFrame` returns `UNAVAILABLE` rather than `accepted=true` when
the wire write fails. CAN writes are bounded by a 100 ms `SO_SNDTIMEO` and are
not made while the registry mutex is held. Classic CAN >8 bytes, CAN FD >64,
Ethernet >1500 and FD+RTR are rejected; use `PduRoute.can_flags` (proto field
13, CLI `--can-flags`) for FD/extended/RTR routes.

### CLI CAN commands

The standalone `boat can` / `boat eth` Typer commands (including `list-buses` and
`detect`) were retired in favor of the unified `boat frame` command; there is
no CLI hardware-detection command anymore — inspect `/sys/class/net/` or use
`ip -d link show type can` directly.

```bash
# List interfaces the gateway has access to, with metadata (requires gateway)
boat frame list-ifaces
boat --json frame list-ifaces

# Unified frame send/subscribe
boat frame send --bus-type can --can-id 0x123 --iface vcan0 --data AABBCCDD
boat frame subscribe --bus-types can
boat frame send --bus-type ethernet --ethertype 0x0800 --dst-ip 10.0.0.1 --data AABB
```

## Test

```bash
# C++ (Catch2) — one test preset per configure preset: debug, release, asan, tsan, coverage
ctest --preset debug                     # the HIL tests report Skipped unless opted in
BOAT_HIL_ENABLED=1 BOAT_VCAN_IFACE=vcan0 ctest --preset debug   # includes the HIL tests
ctest --test-dir build/debug -R TestName --timeout 30 --output-on-failure
ctest --test-dir build/debug -N  # list tests

# Python SDK + CLI (run from the REPO ROOT: ui/tests and tools/tests live there, not under boat-platform/)
pip install -e ./boat-platform/sdk/python[dev] && pip install -e ./boat-platform/cli
pip install -r ui/requirements.txt       # ui/ services import fastapi/uvicorn/pydantic
pytest boat-platform/sdk/python/tests boat-platform/cli/tests ui/tests tools/tests -v   # full suite
```

Three things that made `ctest` lie, all now fixed — don't reintroduce them:

- **Register with `boat_discover_tests()`** (`cmake/BoAtTest.cmake`), never
  `catch_discover_tests()` directly. It adds `SKIP_RETURN_CODE 4`; without it a Catch2
  `SKIP()` is reported as a ctest **failure**, which is how the 7 HIL tests showed up as 7
  red entries in an otherwise green run.
- **`-R` filters match Catch2 test-case names, not target names.** `-R boat_hil_smoke` and
  `-R boat_determinism_seed` both match *zero* tests, and plain `ctest` exits **0** on a
  zero-match filter — so two CI gates reported success while running nothing. Every test
  preset now sets `noTestsAction: "error"`. Filter on the case name, or on `-R HIL`.
- **Third-party deps must not register their tests.** `gRPC_BUILD_TESTS=OFF` does not reach
  gRPC's bundled `third_party/re2` (whose `RE2_BUILD_TESTING` defaults ON) or its `zlib`
  (which calls `add_test` unconditionally, with no option at all). `CMakeLists.txt` forces
  `RE2_BUILD_TESTING=OFF` and patches zlib's `add_test` lines out. They were 22 phantom
  "Not Run" failures, because `EXCLUDE_FROM_ALL` means their binaries never get built.

**CI lives in `.github/workflows/` at the repository root.** It previously sat in
`boat-platform/.github/workflows/`, which GitHub Actions never reads — so it had never run
once, which is why the above could rot undetected. The C++ project root is `boat-platform/`,
so build jobs set `working-directory: boat-platform` and Docker jobs `context: boat-platform`.
`release.yml` fires on a `v*.*.*` tag. It ran for v0.1.0 and v0.1.1, but was restructured
after them (portable per-architecture builds, issue #51), so its current shape is unproven until
the next tag.

Test binary naming: `boat_unit_*` (unit), `boat_integration_*`, `boat_hil_*`, `boat_determinism_*`.

**Performance benchmarks** are `boat_benchmark` (`src/benchmarks/benchmark_main.cpp`), not
ctest cases. It reports `FrameSink → CanBusRegistry → driver` throughput (synthetic or
`--iface vcan0`) and real-time tick interval jitter as JSON; the measured baseline and its
run-to-run/CPU-oversubscription caveats live in
`boat-platform/docs/performance-baseline.md`.

Two determinism tests, and the difference matters. `boat_determinism_seed` links only `boat_core`: it seeds
a `mt19937_64` twice and compares the streams, so it verifies the PRNG and nothing else — it cannot fail.
`boat_determinism_replay` (`src/tests/determinism/test_replay_determinism.cpp`) is the system-level test:
it writes a length-delimited `boat.v1.Frame` trace, replays it twice through
`ReplayController` → `FrameSink` → `CanBusRegistry` → a recording driver, and diffs the wire log. A 1 ms
tick thread mirrors the gateway's node tick thread so delivery races tick advancement as it does in
production.

It asserts two different things:

- **Frame content and ordering** — hard `REQUIRE`. Bit-identical across runs, including under CPU
  oversubscription (measured 10/10).
- **Tick attribution** — hard `REQUIRE`. Replay delivery and node-plugin ticks are ordered
  phases of a single `TickAuthority`, so which tick a record lands in is computed from elapsed
  ticks, not from wall-clock scheduling. Verified 10/10 identical under 2× CPU oversubscription,
  the load that previously failed 0/6.

Manual verification runbooks for specific feature areas live under `boat-platform/docs/testing/`, e.g. `cantp-plugin-manager-verification.md` (CanTp gRPC bridge, multi-instance `--iface`, `NodePluginService`/`boat plugin list`, PDU-bus dispatch).

**Three distinct things are all called some variant of "test" in this
repo -- worth being precise about which one is meant:**
1. `ctest`/`pytest` above -- unit/integration tests of the codebase itself.
2. `test/*.md` (`test/Structure.md`: TestSuite → TestSet → TestCase) --
   the **manual**, hand-verified definitions used for release sign-off. The
   definitions carry no verdict; what a run observed is recorded per campaign
   in `test/campaigns/<date>-<name>.yaml` (one verdict + notes per TestCase),
   produced by an actual human/agent running it against real hardware, not by
   any script. Never update those verdicts programmatically. Workflow:
   `tools/TEST_REPORT_HOWTO.md`; tool: `tools/test_report.py`. The
   readable side is generated, not written: `tools/test_report.py publish`
   renders each campaign into `test/campaigns/<name>.md` (next to its
   YAML), the run list between the `campaign-index` markers in
   `test/README.md`, and the "Latest manual system test" line between the
   `latest-system-test` markers in the root `README.md`. CI's
   `doc-facts-in-sync` job runs `publish --check` and fails on drift, so
   never hand-edit those files -- change the YAML and republish.
3. `boat test run <manifest.json>` (`boat_cli/test.py` +
   `sdk/python/boat/test/`) -- a separate, **automated** CI-style HIL
   suite runner: `EnvironmentConfig` (gateway/buses/DUT/plugins, JSON,
   `config/tests/env_*.json`) + `ManifestConfig` (setup/teardown actions
   + a list of test-file subprocesses to run, JSON) → `TestSuiteRunner`
   spins up (or connects to, if `gateway.binary` is left unset) one
   gateway per run,    executes each test file with a timeout
   (sequentially or `--parallel N`), and writes a JSON/JUnit/HTML/
   optional-Allure report per test. A **script test** -- a subprocess whose
   exit code is the verdict -- has no steps to map, so its JUnit report is one
   `<testcase>` named after the test, with the failure element carrying the
   reason (`script exited with code N`, a timeout, or a missing file) and the
   same reason stored as `summary` in `report.json`. Before issue #50 the
   generator emitted `tests="0" failures="0"` for those, so a CI JUnit reader
   saw a green run for a script that had exited 1.
   **Relative paths inside a manifest or env config resolve against that
   file's own directory**, not the caller's CWD -- `ManifestConfig.resolve()`
   and `EnvironmentConfig.resolve_path()`, both falling back to the CWD so
   older project-root-relative manifests keep loading, and each test
   subprocess runs with `cwd` set to the manifest's directory. Before that,
   `boat test run config/tests/manifest_can_loopback.json` only worked from
   `boat-platform/`: from anywhere else it died with "Config not found", and
   an unresolvable `gateway.binary` was skipped **silently**, so no gateway
   started and the test failed with an opaque connection error instead. A
   `gateway.binary` that cannot be found now raises. `boat test list-environments/
   show-config/validate-config/check-env/run`. As of 2026-08-17 this had
   never actually been executed end-to-end in this repo -- verifying it
   for real surfaced and fixed two genuine bugs (a preflight check that
   always falsely reported "no driver detected" for any physical CAN
   interface, and a spawned-gateway port/tick that silently ignored the
   environment config). See `backlog/test_runner_backlog.md` for the
   full account, the real HIL test built to verify it
   (`config/tests/{env,manifest}_can_loopback.json` +
   `can_loopback_routing_test.py`), and open questions before anything
   builds further on top of this (e.g. surfacing it in `admin_gui`).

## Python SDK / CLI

```bash
# Editable installs
pip install -e ./boat-platform/sdk/python
pip install -e ./boat-platform/cli

# Regenerate gRPC stubs after proto changes
bash boat-platform/sdk/python/boat/stubs/generate_stubs.sh

# CLI
boat --help
boat sim create --scenario <id>|start|pause|step|state|stop|reset|list|watch   # `create`, not `init`
boat frame send|subscribe|list-ifaces
boat scenario create|validate|get|list
boat fault inject <signal> --type stuck|noise|dropout|invert|delay --tick N
boat fault list
boat metrics get|watch

# SDK (programmatic) -- omit the address to resolve BOAT_HOST env var,
# then "localhost:50051"; pass one explicitly to pin a specific gateway
from boat.client import BoAtClient
from boat.frame_node import FrameNode
client = BoAtClient()          # or BoAtClient("192.168.1.50:50052")
node = FrameNode()              # or FrameNode("192.168.1.50:50052")
node.send_can("vcan0", 0x123, b"hello")
```

Faults are scheduled on the live simulation context; creating or resetting a
run clears them, so inject after `sim create` (before or during the run).
`boat fault list` keeps the injection history.

All `*Node` classes (`FrameNode`, `BusNode`, `PduNode`, `PduMessageNode`,
`ScenarioNode`, `SimulationNode`, `DebugNode`, `FaultNode`, `MetricsNode`,
`TraceNode`) and `BoAtClient` resolve their gateway address the same way:
explicit `address=` argument > `BOAT_HOST` env var > `localhost:50051`. This is
what keeps a node script portable across gateways/devices -- write it once with
no address hardcoded, then `BOAT_HOST=192.168.1.50:50052 python my_node.py`
points the same script at a different gateway without touching its code. The
`boat` CLI's `--host` flag follows the identical resolution order.

`FrameNode` survives its gateway restarting: `send()`/`send_can()`/etc.
re-raise on failure (so a caller sees the error) but also discard and
recreate the underlying gRPC channel first, and `subscribe()`'s background
stream auto-reconnects with capped exponential backoff on any failure.
Both matter -- just retrying an RPC against the *same* channel can stay
stuck behind grpc-python's own internal reconnect backoff (up to ~120s by
default) long after the gateway is reachable again; recreating the
channel forces an immediate fresh attempt instead. See
`backlog/nodes_backlog.md`'s "gateway restart left nodes stuck" entry for
the full incident (a real bug caught via a user manually stopping a
gateway with two different node types pointed at it).

**Plugin-based node scripts.** `FrameNode.send_can()`/`send_eth()` go
straight through the gateway's core `FrameSink` -- stateless, nothing to
lose on a restart. `PduNode`/`CanTpHandle` are different: they're thin
gRPC wrappers around a *plugin's* own service (`PduService`/
`CanTpService`), and the plugin holds its configuration (routes, N-SDU
sessions) in the gateway process's memory. A gateway restart wipes that
state along with the connection -- a node using either must re-run
`configure_route()`/`configure()` on reconnect, not just retry the data
call, or it'll keep silently talking to a route/session that no longer
exists server-side. `nodes/pdu_cyclic_publisher.py` (`pdu_router` plugin)
and `nodes/can_tp_trigger_sender.py` (`can_tp` plugin) are the reference
examples for this pattern -- each requires its plugin loaded via
`BOAT_NODE_PLUGINS` (see their docstrings for the exact flag) and prints a
clear "is the plugin loaded?" hint if `configure()`/`configure_route()`
fails. One asymmetry worth knowing if writing a new one:
`PduNode.configure_route()`/`send()` catch `grpc.RpcError` internally and
return `False`; `CanTpHandle.configure()`/`send()`/`subscribe()`
(`sdk/python/boat/can_tp.py`) do **not** -- they raise. A node built on
`CanTpHandle` needs its own `try/except` around those calls (see
`can_tp_trigger_sender.py`'s `ensure_configured()`) or a transient
disconnect crashes it instead of retrying.

`can_tp_trigger_sender.py` is a rework of an earlier version
(`can_tp_echo_responder.py`) that tried to echo back whatever ISO-TP
message it received -- discovered on real hardware to be untestable by
hand: reassembling an incoming multi-frame message requires being a full
ISO-TP *requester* yourself (send Consecutive Frames in response to the
plugin's own Flow Control), not something a single `cansend` can do. The
rework flips the direction: a plain CAN trigger frame (no plugin
involved) causes the node to `send()` a fresh incrementing-byte payload
through the plugin's own segmentation -- a human only needs to supply
Flow Control by hand to watch a real multi-frame exchange, which
`cansend` *can* do. See `backlog/nodes_backlog.md` for the full account.

## UI services

```bash
bash start_ui.sh   # launches 5 of the 8 services in background
bash stop_ui.sh    # kills them all
```

`start_ui.sh` starts `launcher`, `dashboard`, `commander`, `control_panel` and `recorder`.
`debug.py`, `system_dashboard.py` and `launcher_agent.py` are **not** in it -- run those by hand
(`launcher_agent.py` deliberately so; it's the headless per-host agent, see below).

Each service is a standalone `python3 ui/<name>.py` FastAPI/uvicorn app with embedded HTML. SDK path is resolved via `sys.path.insert(0, ...)` relative to the script location.

## Launcher Agent (gateway administration, in progress)

`ui/launcher_agent.py` is a **separate** service from `ui/launcher.py` (which
stays as-is, single-instance, browser-facing). It's a per-host, headless REST
API for running **multiple** `boat_gateway` instances on one machine, each
with its own `BOAT_GRPC_PORT` (explicit or auto-allocated), CAN/Eth
interfaces, and `BOAT_NODE_PLUGINS` set. It's the foundation of a **federated
admin-tool architecture**: one small agent per host (no SSH, agents only ever
touch their own machine), with a single client aggregating several agents
over the network into one view. See `backlog/launcher_agent_backlog.md` for
status/known gaps and `test/LauncherAgent.md` for verified behavior.

It binds **`127.0.0.1` by default**; `BOAT_AGENT_BIND` is the override and
`0.0.0.0` is the explicit opt-in for reaching it from another host. An empty
or whitespace-only value also means loopback. That default is deliberate: the
API is unauthenticated and starts processes from caller-supplied paths, so
reaching it is equivalent to running code on the host (see `SECURITY.md`,
issue #39). Mutating requests are rejected unless the `Host` header is an IP
literal, a local name or in `BOAT_AGENT_ALLOWED_HOSTS`, and the `Origin` is
absent or loopback (DNS-rebinding/CSRF guard). `external:<pid>` stop requires
a positive pid whose `/proc/<pid>/comm` is `boat_gateway`.

```bash
BOAT_AGENT_PORT=8090 python3 ui/launcher_agent.py   # default port 8090
# Stopped definitions persist here; override for tests/containers:
BOAT_AGENT_STATE_FILE=/var/lib/boat/agent_state.json python3 ui/launcher_agent.py

# Define + start an instance (grpc_port auto-allocated if omitted)
curl -X POST localhost:8090/api/instances -H 'Content-Type: application/json' \
  -d '{"name": "main", "can_ifaces": ["vcan0"], "node_plugins": [{"path": ".../pdu_router.so"}]}'
curl -X POST localhost:8090/api/instances/<id>/start

# Inspect / control
curl localhost:8090/api/instances                  # list all, with status/pid/port
curl localhost:8090/api/instances/<id>/log          # tail stdout/stderr
curl -X POST localhost:8090/api/instances/<id>/stop
curl -X PUT localhost:8090/api/instances/<id> -d '...'  # edit in place, refused (409) while running
curl -X DELETE localhost:8090/api/instances/<id>    # refused (409) while running
curl localhost:8090/api/host/info                   # interfaces, gateway binaries, plugins found on this host

# Take ownership of a discovered gateway without restarting it
curl -X POST localhost:8090/api/instances/external:<pid>/adopt \
  -H 'Content-Type: application/json' -d '{"name":"rescued"}'
```

`GET /api/host/info`'s `"plugins"` entries carry a `"config_schema"` alongside each `.so`'s `"path"`, read from an optional `<name>.schema.json` sidecar file next to it (`{"key": {"type","default","help",...}}`, written by the plugin's own author and copied there at build time by `add_boat_plugin()` -- `cmake/BoAtPlugin.cmake`). A compiled `.so` has nothing to import/introspect at runtime the way a node script's `build_parser()` does (see "Plugin-based node scripts" above), so this is a static, hand-maintained equivalent for the same purpose: `admin_gui`'s New/Edit Instance dialog builds one field per key from it. `can_tp.so`/`tcp.so`/`probe.so`/`someip.so` ship one; `pdu_router.so` takes no config and has none. A plugin with no sidecar just isn't offered per-key fields -- the dialog's flat JSON config field still works exactly as before.

`PUT` takes the same body shape as `POST` and replaces the stopped
instance's definition in place (same id) -- the same
edit-refused-while-running pattern `CanTpService`'s re-run-`configure`
already uses. `grpc_port` re-runs through the same allocator, with this
instance's own current port excluded from the collision check, so
resubmitting the same port (what the Edit dialog pre-fills) never conflicts
with itself.

`GET /api/instances` doesn't only return instances this agent created --
it also scans `/proc` for any other `boat_gateway` process on the host
(started by hand, by a script, or by a now-exited earlier agent) and
recovers its config from `/proc/<pid>/environ`, the same `BOAT_*` vars this
agent itself sets. With `cap_net_raw` on the binary that only works because
`MakeReadableForOwnUser()` in `main.cpp` drops the capability on the **main
thread** after startup (#136; the kernel compares the reader's capabilities with
that thread's), so never open raw sockets or start threads from there after that
call. A gateway that is still unreadable (another user's, or an older build) is
listed with `grpc_port: null` and a `config_error`, and adopting it returns 409.
Relative plugin paths are resolved against the gateway's own folder
(`/proc/<pid>/cwd`), because the agent restarts an adopted gateway from its own. Those entries get `"id": "external:<pid>"`,
`"managed": false` (vs. `true` for agent-created ones), and can be stopped
(`POST .../external:<pid>/stop`, a plain `SIGTERM` by pid) or **adopted**
(`POST .../external:<pid>/adopt`, optional `{"name": ...}`), which creates a
tracked `GatewayInstance` with `"adopted": true` and a real (new) id without
restarting the process. Adopted stops use the same pid-based SIGTERM/SIGKILL
path; after it exits, the instance is editable/startable like any other.
`start`/`edit`/`delete`/`GET` on an *unadopted* `external:` id are refused
with 400, and `log` returns "not captured" (stdout was never piped here).

Stopped gateway and node definitions persist to
`~/.boat/launcher_agent_state.json` (override `BOAT_AGENT_STATE_FILE`), written
atomically with mode 0600 after every create/update/start/stop/delete. A
**running** instance is deliberately not written: on restart it survives as a
process and discovery reports it as `external:<pid>`, so persisting it too
would create a duplicate row. Stop it normally and the definition is saved, or
adopt it to recover ownership without a restart. A malformed/unreadable state
file is logged and ignored, never fatal. Nodes are persisted the same
stopped-only way; there is no external node discovery.

**Nodes** (scripts under `boat-platform/nodes/`, see below) get a parallel
but separate registry -- `GET /api/node-scripts` (discovery),
`GET/POST /api/nodes`, `GET/PUT/DELETE /api/nodes/<id>`,
`POST /api/nodes/<id>/start|stop`, `GET /api/nodes/<id>/log` -- same
create/edit/start/stop/delete shape as instances, but a node has no port to
allocate or ifaces/plugins of its own: it just needs `target_host` (sets
`BOAT_HOST` in the spawned process's env) and `extra_args` (a plain list of
CLI args, since each node script's own flags differ). No external-discovery
equivalent for nodes (arbitrary Python scripts aren't reliably identifiable
by process name the way `boat_gateway` is). Node subprocesses are spawned
with `PYTHONUNBUFFERED=1` -- without it, CPython fully block-buffers
stdout whenever it isn't a tty (which a piped subprocess never is), so a
node's ordinary `print()` output would sit invisibly in its own ~8KB libc
buffer until it filled or the process exited; only `stderr` writes (always
unbuffered in Python) showed up promptly. This was a real, previously
unnoticed gap -- every node's live log in `admin_gui`/`control_panel` was
effectively silent except for stderr warnings and the buffer's eventual
flush.

`GET /api/node-scripts` also carries each script's argument schema under
`"args"`, when discoverable: `_introspect_node_args()` imports the script
(never running `main()`) and, if it defines a module-level
`build_parser() -> argparse.ArgumentParser` (the convention
`cyclic_can_sender.py`/`can_request_responder.py` follow), turns
`parser._actions` into `[{"flag", "help", "default", "is_flag"}, ...]` --
skipping `--address`/`-h`. Any failure (no `build_parser()`, an import
error in this environment, anything) degrades to an empty list, never a
broken response. `admin_gui`'s New/Edit Node dialog uses this to build one
input field per argument (see below).

```bash
curl -X POST localhost:8090/api/nodes -H 'Content-Type: application/json' \
  -d '{"name":"responder","script_path":".../nodes/can_request_responder.py",
       "target_host":"localhost:50051","extra_args":["--iface","vcan0"]}'
curl -X POST localhost:8090/api/nodes/<id>/start
curl localhost:8090/api/node-scripts   # discovered boat-platform/nodes/*.py, with docstrings
```

## Admin GUI (PySide6 client)

`admin_gui/` is the desktop client for one or more launcher agents above.
A dark-themed sidebar (`QListWidget` + `QStackedWidget`, not a literal
`QTabWidget` -- gives full control over the selected-item highlight and
icons a plain tab bar's own styling can't easily reach) navigates five
pages: **Gateway**, **Nodes**, **Test Runs**, **Interfaces**, and
**Settings**. The dark theme (`_DARK_STYLESHEET` in `main.py`, applied
once app-wide via `QApplication.setStyleSheet()`) covers every page and
every dialog -- buttons tagged `primary` (blue, the main affirmative
action in a row -- Start, a dialog's OK) or `danger` (red -- Stop, Down,
Delete) via a `_mark()` helper setting a Qt dynamic `class` property the
stylesheet's `QPushButton[class="..."]` selectors key off of, plus a few
colorized status cells (green "Yes"/"running"/"PASS", red "exited:N" for
N≠0, muted gray for "stopped"/"No"). Adapted from a mockup the user
provided; approximated the exact palette from the image rather than
guessing blind.

Host management -- host list (persisted to `~/.boat/admin_hosts.json`),
**+ Add Host**/**Remove Host**, and **Save Session…**/**Load Session…**
-- lives at the top of the **Gateway** page (briefly moved to a separate
Settings page, then moved back by request). **Settings** is currently
empty, reserved for future app-wide config. The **Gateway** page shows
the aggregated instance table (with a **Managed** column, `Yes`/`No` per
the `external:` discovery above), polled every 2s on a background
`QThread` → create/**edit**/start/stop/delete, plus **Adopt…** for a
selected external row (confirmation, then the agent takes ownership without
restarting the process), a log viewer and an
**equivalent command line** panel (the `BOAT_*=... ./boat_gateway` form
of whatever instance is selected, with a Copy button -- for pasting into
a script) for the selected instance. The line is shell-quoted, and **From
command line** reads shell quoting as well as the unquoted form shown before
v0.2.0 (`admin_gui/command_line.py`, Qt-free, tested in `ui/tests`). The New/Edit Instance dialog has
dedicated **Node tick (ms)**/**Node tick (µs)** fields (`BOAT_NODE_TICK_MS`/
`_US` -- the gateway's own compiled-in default is 1ms, which **Node tick
(ms)** starts pre-filled with; a note under both fields states `_US`
overrides `_MS` when both are set, matching `main.cpp`'s own precedence)
-- previously only reachable via **From command line** paste, with no
dedicated fields and no round-trip through `result_payload()` at all, so
a pasted tick value was silently dropped even though the agent-side
`create_instance`/`update_instance` calls already accepted it.
The New/Edit Instance dialog also runs the *reverse* direction: paste a
command line into **From command line** and **Parse && Fill** populates
every field from it (now including these two). **Save Session…**/**Load Session…** write/read a
docker-compose-style YAML file (`session.py`, using `PyYAML`) capturing
every host plus its agent-managed instance definitions (never
`managed: false` rows -- nothing owned to save for those) *and* every
node *and* test-run definition (every node and every test run is
agent-created already, so all of them are saved); loading recreates each
one fresh (new id every time, never a resume) but leaves it **stopped**
-- unlike `docker-compose up`, nothing auto-starts. A node's saved
`target_host` is the concrete address it had already resolved to, so it
round-trips regardless of whether the gateway it points at is even in the
same session file; a test run's saved `manifest_path`/`env_config_path`
are the relative paths the agent itself reported (relative to
`boat-platform/` on that host), so a load just needs the same files to
still exist on that host. `agent_client.py`/`host_store.py`/`session.py`
have no Qt import, so they're usable/testable headlessly.

A second tab, **Nodes**, is the same shape (table, New/Edit/Start/Stop/
Delete, log viewer, equivalent command line) driving the `/api/nodes`
endpoints above instead. Its New/Edit dialog's **Script** dropdown is
populated from the selected host's `GET /api/node-scripts` and shows each
script's module docstring underneath; **Target gateway** is a dropdown
spanning *every configured host's* `GET /api/instances`, not just the
node's own -- same-host entries resolve to `localhost:<port>` (robust, no
DNS), cross-host entries resolve to that other host's own address (parsed
from its agent URL, tagged `[host-name]` in the label) since `localhost`
from the node's point of view would mean itself, not the other machine.
(A host added as `localhost:<agent-port>` rather than its real hostname/IP
will produce a `localhost` cross-host entry too, which is only actually
correct if the node's own host is that literal same box -- add hosts by
real address to target them from nodes elsewhere.) Typing a bare port
normalizes to `localhost:<port>`; typing a full `host:port` by hand always
works too. **Script arguments** builds one input field per argument the
selected script's schema declares (see `/api/node-scripts`'s `"args"`
above) -- a checkbox per boolean flag, a text field for everything else
with an `e.g. <default>` placeholder (falling back to the argument's help
text when the default is empty, e.g. `--data`). Empty/hidden for a script
with no discoverable schema. **Extra args** remains a free-text field
(`shlex.split()` on submit) as the escape hatch for anything outside that
schema -- populated per-argument fields are combined with it on submit;
in Edit mode, `_prefill_arg_fields()` walks the node's saved `extra_args`
and pulls recognized `--flag [value]` pairs back into their matching
field, leaving only the unrecognized leftovers here. Also has its own
**From command line** / **Parse && Fill** (`_parse_node_command_line()`,
shlex-based -- not the brace-aware tokenizer the Gateways one uses, since
node args can contain quoted values with no JSON to protect), which does
the same recognized/leftover split.

A third tab, **Test Runs**, treats one `boat test run <manifest.json>`
invocation (the automated CI-style HIL suite runner -- `boat_cli/test.py`,
distinct from the manual, hand-verified `test/*.md` TestSuite and from
ctest/pytest unit tests) as a third kind of agent-managed process, reusing
the exact subprocess-lifecycle plumbing built for Nodes (`TestRunInstance`/
`TestRunRegistry` in `launcher_agent.py`, its own registry -- deliberately
not folded into `NodeRegistry`). Table columns: Host, Name, ID, Manifest,
Environment, Result (PASS/FAIL/— once it's exited), Status, PID, Uptime.
The New/Edit dialog's **Manifest** dropdown is populated from the selected
host's `GET /api/test-manifests` (scans `boat-platform/config/tests/
manifest_*.json`) and **Environment** from `GET /api/test-environments`
(scans `env_*.json`) -- unlike a node's Target gateway, an environment
config is a local file read by `boat test run` on the same host, so there's
no cross-host resolution here. Selecting a manifest pre-selects its own
declared `environment_config` in the Environment dropdown (still
overridable), mirroring `boat test run <manifest> --config <override>`'s
own semantics: the manifest's own choice is the default, an explicit
override wins. **Extra args** is a flat free-text field (`shlex.split()` on
submit, e.g. `--stop-on-failure --parallel 2 -v`) rather than one field per
flag -- the `boat test run` flag surface is small and fixed regardless of
manifest, so there's no per-manifest schema to build fields from the way
node scripts have. The agent locates the `boat` CLI itself via
`_discover_boat_cli()` (`BOAT_CLI_BIN` env override → `shutil.which("boat")`
→ literal `~/.local/bin/boat` fallback, since a non-interactively-started
agent process may not have `~/.local/bin` on `PATH` even when `boat` is
installed there) and reports it back as `"boat_cli_bin"` in
`GET /api/host/info`. A **Report directory** field under the log viewer
shows the run's `report_dir` (relative to `boat-platform/` on the *agent's*
host) with a Copy button -- deliberately no "Open" button, since in the
federated multi-host case admin_gui may not be running on that same
machine. A **View Report** button opens `TestReportDialog`, which instead
fetches the actual report content over HTTP (`GET /api/test-runs/{id}/
report`, reading back the per-test `report.json` files
`TestSuiteRunner._run_single_test()` wrote under `report_dir` -- there's
no single aggregate report file, one subfolder per manifest test entry)
and renders a verdict-colored tree (one row per test: id, verdict,
duration, summary) with a per-test detail pane (steps, assertions,
description, which raw artifact files -- `report.html`/`.junit.xml`/
stdout/stderr -- exist alongside it). This is what actually retires the
Report directory field's own federated-host limitation for the report
*content* specifically: the agent reads the file, the client never needs
filesystem access to that host. Test run definitions are also captured by
**Save Session…**/**Load Session…**, same as instances and nodes (see
above) -- wired in a later follow-up after this tab first landed.

A fourth tab, **Interfaces**, manages network interfaces on a host --
create/delete vcan and veth pairs, bring any interface up/down, and
configure a `type can` link's bitrate (virtual or physical -- the exact
`ip link set ... type can bitrate ...` commands `boat_cli/
bus_setup_context.py`'s "Physical CAN" section documents). Table columns:
Host, Name, Type, **CAN Config**, Up, Operstate, MAC -- one row per host per interface,
aggregating `GET /api/interfaces` across every configured host on the
same 2s poll cycle as the other tabs, so it reflects real system state
including physical hardware and interfaces created by any other means
(`ip` by hand, `ui/launcher.py`'s own equivalent endpoints -- either tool
shells out to the same commands against the same host). **New vcan…**/
**New veth…** pick a host + name (veth auto-derives a `<name>_peer` for
the pair's other end, live-validated in the dialog -- see the ifname
length note below); **Configure CAN…** opens a small dialog for bitrate
+ optional CAN FD data-bitrate against the selected interface; **Up**/
**Down** act on any selected interface, including physical hardware
(a confirmation guards **Down** specifically, since bringing down an
interface a running gateway is actively using will disrupt it); **Delete**
is refused for anything but a vcan/veth row -- a real network device isn't
something this tool should be able to remove, only reconfigure or toggle.
Interface names are capped at 15 characters by the kernel (`IFNAMSIZ`),
checked both client-side (live in the New veth… dialog, since the
`_peer` suffix is what most often pushes a name over the limit) and
server-side, with a clear message either way instead of `ip`'s own
cryptic `"name" not a valid ifname` -- found by hitting exactly that
during this feature's own real-hardware verification.

**Configure CAN…** pre-fills from the interface's *actual* current state
(`GET /api/interfaces/{name}/can-config`, parsing `ip -d -j link show`'s
structured `linkinfo.info_data` -- `bittiming.bitrate`,
`data_bittiming.bitrate`, and whether `ctrlmode` contains `"FD"`; `None`
for vcan or anything not a real CAN link, which the dialog falls back to
fixed defaults for) rather than always showing fixed placeholder values.
The `POST` side had two real bugs, both found on real hardware (a PEAK
PCAN-USB Pro FD) by the user directly and now fixed: (1) the CAN netlink
interface only updates fields a `type can` message actually includes, so
`fd` is now always sent explicitly (`on` or `off`) -- previously omitting
it when unchecked silently left an already-FD-enabled interface's FD mode
and stale data-bitrate untouched even though the classic bitrate field
did change; (2) the interface is now restored to whatever up/down state
it was in *before* the call (still has to come down first to apply a
bitrate change, same as always) instead of unconditionally ending up
`up` -- previously this silently undid an explicit **Down** the user had
just pressed.

The **CAN Config** column shows `virtual` for a vcan row (it has no real
bitrate/FD for the kernel to report), a compact `<bitrate> bps, <sample
point>% SP[ / FD <dbitrate> bps, <sample point>% SP]` for a real,
already-configured `can`-type link, or `—` otherwise -- a tooltip on
that cell carries the fuller `prop_seg`/`phase_seg1`/`phase_seg2`/`sjw`
detail for each phase that doesn't fit the cell itself.
`_list_interfaces()` now calls `ip -d -j link show` (details, once for
the whole table -- not one call per row) and classifies `type` directly
from `linkinfo.info_kind` (`"can"`/`"vcan"`), which also replaced an
earlier separate `ip ... type vcan` lookup the old classification needed
just to build a vcan-name set. `_parse_can_info_data()`/`_parse_can_phase()`
are the shared parse both this column and `_read_can_config()` (the
dialog's own prefill) build on. **Configure CAN…** itself now refuses to
open for a vcan (or anything non-CAN) with a clear message instead of
showing a bitrate-editing dialog pre-filled with fixed defaults that
looked like real config but weren't -- reported directly: "a virtual can
shall not show any [baudrate], as it does now when clicking on
configure can."

```bash
pip install -r admin_gui/requirements.txt   # Debian/Ubuntu: add --break-system-packages
sudo apt install libxcb-cursor0             # Linux only -- system dep Qt6's xcb plugin needs
python3 admin_gui/main.py
```

See `admin_gui/README.md` for usage and `test/AdminGui.md` for what's
verified. Headless verification uses `QT_QPA_PLATFORM=offscreen` — exercises
every code path (construction, polling, every button's action method,
including ones gated behind a modal confirmation) without a display. A real
`xcb` render pass (Xvfb + a real screenshot) has also confirmed the layout
looks right, and specifically caught the missing `libxcb-cursor0` system
dependency above.

## Quirks & gotchas

- **Plugin lifetime under concurrent unload.** `Unload()` is reachable from gRPC
  (`PluginService.UnloadPlugin`, `NodePluginService.UnloadNodePlugin`), so it can race the
  tick thread. `TickAll`/`DispatchFrame` snapshot raw `BoatPlugin*` and release the mutex
  before calling into the `.so` (holding it across a callback deadlocks — plugins call back
  into the host), so the snapshot **pins** the manager's `busy_count_` atomically with the
  snapshot itself. `Unload()` erases from `plugins_` and `services_` first, then waits for
  `busy_count_` to drain before `destroy_fn` + `dlclose`. That is what lets the host honor
  plugin.h's *"Host guarantees no concurrent callbacks after return"*.
  - Use `PluginManager::AcquireService<T>(name)` — it returns a `ServiceRef<T>` that pins the
    plugin for its lifetime — not bare `FindService()`, from anything reachable off a gRPC
    handler. Returned by value, so `GetRouter()->Send(...)` is safe for that statement.
  - **Keep refs short-lived.** A `ServiceRef` held for a whole streaming RPC would block
    `Unload` until the client disconnects — a hang instead of a crash. The streaming RPCs in
    `can_tp_service_impl.cpp` / `pdu_service_impl.cpp` deliberately store iface **names** and
    re-acquire per use, treating a null ref as "the plugin went away".
  - Acquire and release a ref on the same thread; the re-entrancy check is a per-thread counter.

- **Plugin crash attribution, not containment (#19).** Plugins are in-process, so a crash in
  one still kills the gateway. `src/core/plugin/crash_attribution.{h,cpp}` makes it say which
  plugin did it:
  - **Image registry.** `PluginManager::Load` registers each plugin's `PT_LOAD` address ranges
    (found with `dl_iterate_phdr`) before running any plugin code. `DestroyHandle` frees the
    slot after `destroy_fn` and before `dlclose` (`PluginHandle::crash_slot`). The registry has
    a fixed 64 slots and is lock-free for readers. When full, attribution degrades and loading
    never fails. Ranges identify a `.so`, not an instance: instances sharing a mapping are all
    listed.
  - **Per-thread marker.** `crash::ActiveCallbackScope` wraps every host → plugin call: the
    `load` steps, `on_tick`, `on_frame`, `destroy_fn`. It is what attributes `abort()`, an
    exception escaping a callback, or a fault in host code a plugin called back into, where the
    faulting PC is not in the plugin. **Any new host → plugin call site must use it.** The
    first scope on a thread also gives that thread an alternate signal stack, so a stack
    overflow in a plugin is still reported. Plugin-owned threads (e.g. the TCP plugin's
    `raw_rx_thread`) get no marker and no alternate stack, but they are still attributed by PC
    or stack walk.
  - **Handler.** `crash::InstallFatalSignalHandler()` is called once at the top of the
    gateway's `main()`, before any plugin loads; failure lands in `EffectiveConfig.warnings`.
    `PluginManager` never installs it itself. On `SIGSEGV`/`SIGBUS`/`SIGILL`/`SIGFPE`/`SIGABRT`
    it writes `[Gateway] FATAL: …` lines with `write(2)` only: the signal, then
    `plugin '<so>' (key '<key>') via=pc|stack|callback`, `thread was inside <kind> of …`,
    `faulting pc is outside the plugin …` or `not attributed to any loaded plugin`, then a
    backtrace. It then restores the previous disposition and re-raises (signals sent by
    kill/raise/abort) or returns so the instruction faults again (hardware faults). The
    process dies by the original signal, and sanitizer handlers still run.
  - Tests: `boat_unit_plugin_crash_attribution` (registry, marker, no signal takeover) and
    `boat_integration_plugin_crash`. The integration test spawns `boat_crash_host` and the
    real `boat_gateway` with the test-only `crash_plugin.so` fixture (`src/tests/fixtures/`)
    and asserts both the FATAL lines and the exit signal. Exit-signal assertions are relaxed
    under ASan/TSan.

- **Plugin ABI v9** (current, merged to `master`):
  - Unified `BoatFrame` type (CAN, CANFD, Ethernet, TCP, PDU)
  - Plugin vtable (10 fields): `initialize`, `on_tick`, `shutdown`, `set_publisher`, `set_bus_publisher`, `set_pdu_publisher`, `on_frame`, `set_frame_publisher`, `declared_buses`, `set_time_source`
  - `on_frame` may run concurrently with `on_tick` and from multiple bus RX threads; a plugin with mutable state must synchronize it. The host only guarantees no callbacks after `shutdown` returns.
  - `BOAT_PLUGIN_ABI_VERSION = 9` — any other version rejected with a clear error
    (`boat_unit_plugin_time_source` loads a deliberately stale fixture to prove it)
  - `set_time_source(ctx, BoatNowNsFn, host_ctx)` — v9. The host hands each plugin a clock
    returning monotonic nanoseconds: real time for the gateway, which always passes
    `kRealTime`; library callers can opt into `virtual` through `BOAT_TIME_SOURCE=virtual`.
    Called once, after `initialize()` succeeds and before the
    first tick; optional in both directions (a NULL entry, or a host that never calls
    `PluginManager::SetTimeSource`, are both fine). Plugins that need time **must** use it
    instead of `steady_clock::now()` — a plugin reading a system clock puts back exactly the
    nondeterminism the tick authority takes out, and every component that inferred elapsed
    time for itself has had that wrong at least once (pdu_router read a tick counter as
    milliseconds, replay multiplied milliseconds by nanoseconds-per-tick, TestHarness assumed
    10 ms per tick). The gateway supplies `TickAuthority::NowNs()`.
    `can_tp`, `tcp`, `pdu_router` and `probe` use it. `someip` passes NULL, legitimately —
    its `on_tick` is empty and nothing it does depends on elapsed time.
  - `PduRouter` is a plugin (`pdu_router.so`), loaded by the gateway
  - `boat plugin list` shows loaded plugins from **both** `PluginManager` instances (sim-scoped + always-on `node_manager`) in one table with a `scope` column — `PluginService` (register/list/info/unload) only ever reaches the sim-scoped one; `NodePluginService` (list/info/unload, no register) reaches `node_manager`. `boat plugin info|unload` need `--scope {sim,node}`; `--scope node` unload additionally needs `--yes`. See `README.md`'s "Dual PluginManager".
  - `FrameService` gRPC provides unified send/subscribe for all bus types
  - `boat frame send` / `boat frame subscribe` CLI replaces `boat can` / `boat eth`
  - TCP plugin uses v9 ABI (gateway-resident, experimental — no listen/connect API yet); old C API removed
  - `BoatCanFrame`, `BoatEthFrame` and their associated typedefs are removed
  - Architecture reference: `boat-platform/docs/architecture/system-architecture.md`

- Gateway binary path: `build/{preset}/src/gateway/grpc_gateway/boat_gateway`
- **TLS is opt-in, on both sides.** Server: `BOAT_TLS_CERT` + `BOAT_TLS_KEY` (PEM paths) must
  be set *together* or the gateway refuses to start; adding `BOAT_TLS_CLIENT_CA` additionally
  requires client certificates (mTLS).

  Client: `TlsConfig.from_env()` (`sdk/python/boat/client.py`) reads its own set --
  `BOAT_TLS_CA` (PEM of the CA that signed the gateway's certificate; setting it is what
  enables TLS), `BOAT_TLS=1` (TLS against gRPC's default root store, for a gateway whose cert
  chains to a public CA), `BOAT_TLS_CLIENT_CERT` + `BOAT_TLS_CLIENT_KEY` (**together**, or it
  raises -- mirroring the gateway's own refusal with half a pair), and `BOAT_TLS_SERVER_NAME`
  (sets `grpc.ssl_target_name_override` for a gateway reached by an address its certificate
  does not name, e.g. an IP on a bench; hostname verification still happens, against this
  name). With none of them set the channel is insecure, which is still the right default for
  vcan work on localhost.

  All four channel sites go through the single `make_channel()` helper -- `BoAtClient`,
  `trace_replay.py`'s `_get_stub()`, and `boat/test/harness.py`'s readiness probe -- so TLS
  cannot be supported in one entry point and missing from another, which is how the SDK came
  to have no TLS at all while the gateway had supported it for some time. The `boat` CLI
  inherits it for free via `BoAtClient(address=host)`; `admin_gui` has no gRPC client of its
  own (it drives launcher agents over REST and only passes `grpc_port` through), so nothing
  there needs changing.

  Anything unusable -- a missing or empty PEM, half a client identity -- raises
  `TlsConfigError` at construction. It never degrades to an insecure channel: a client that
  quietly downgrades sends traffic in the clear that the operator believed was encrypted.
  Only the exact strings `1`/`true` opt `BOAT_TLS` in, for the same reason
  `BOAT_TIME_SOURCE` accepts only `virtual`.
- `boat` CLI entry point (boat_cli/main.py): Typer app with subcommands. Uses `BoAtClient(address)` from `boat-py`.
- `python3 -m boat` dispatches: subcommands `can|pdu|eth|db` → `boat/cmd.py` (one-shot), anything else → `boat/cli.py` (interactive REPL).
- Proto stubs in `sdk/python/boat/stubs/boat/v1/` must be regenerated when proto files change (`generate_stubs.sh`).
- iceoryx2 requires `cargo` (Rust) at build time only; the resulting shared-memory IPC is used at runtime for large payloads (>4KB).
- HIL tests need `BOAT_HIL_ENABLED=1` and a real or virtual CAN interface (`vcan0`).

### Effective configuration (reproducibility artifact)

The gateway is configured entirely by environment variables read in `main()`, and
several of them used to fall back **silently** — an unparsable `BOAT_NODE_TICK_US`
left the gateway at the 1 ms default with nothing on stderr, so a bench could be
pacing hardware at a rate nobody asked for and look healthy. Worse for a tool
selling reproducible CI runs, nothing recorded what the run had actually been
configured with.

Resolution now happens once, into `EffectiveConfig`
(`src/gateway/grpc_gateway/effective_config.{h,cpp}`), which records:

- gRPC port; TLS on/off, mTLS required, and the cert/key/CA paths
- CAN and Ethernet interfaces **as requested**, each paired with whether it opened
- the CAN receive buffer (`can_rcvbuf_bytes`, plus whether `BOAT_CAN_RCVBUF` or the
  default decided it)
- every node plugin: `.so` path, its config **verbatim**, and loaded/error
- tick interval, plus `resolved_from` — which of `BOAT_NODE_TICK_US` /
  `BOAT_NODE_TICK_MS` / `default` actually decided it
- the tick phase order, the time source, `hil_enabled`
- a `warnings` list: anything malformed, ignored, or fallen back to a default

Two ways to get it out, both rendering the same document via `ToJson()`:

```bash
BOAT_CONFIG_DUMP=./effective-config.json ./boat_gateway   # written at startup
boat config show -o effective-config.json                 # DebugService.GetEffectiveConfig
```

- **No timestamp and no hostname**, deliberately. Two identically configured runs
  must produce byte-identical documents, or the artifact cannot be diffed to prove
  "these two runs were configured the same way", which is most of its value. Don't
  add a capture time to it.
- A plugin's config is emitted as a JSON **string**, not an inlined object. The
  gateway never parses plugin config, and quoting it is the only way to guarantee
  the document stays well-formed whatever the operator passed.
- **No JSON parser is involved in the config path**, by choice — `effective_config.cpp`
  only *emits*, which needs nothing but string escaping (`JsonEscape`). Don't pull in
  a JSON dependency to "improve" this without a reason that needs parsing. (The tree
  does have one hand-rolled parser, `src/core/scenario/scenario_loader.cpp`, for scenario
  documents only — it is not a precedent for config.)
- Validation is warn-not-fatal: a plugin that fails to load, or an interface that
  fails to open, still leaves the gateway running (a bench that dies over one
  optional plugin is worse) but is now recorded rather than scrolling past on stderr.
  The one previously *fatal* case is fixed: a non-numeric port in
  `BOAT_ETH_INTERFACES` used to throw `std::invalid_argument` out of `main()` from an
  unguarded `std::stoul`; it is now reported and the entry skipped.
- `stream_queue_capacity` (`BOAT_STREAM_QUEUE_CAPACITY`, default 4096, max 1,000,000)
  and its `resolved_from` — see the next section for what it bounds.
- `event_store_queue_capacity` (`BOAT_EVENT_STORE_QUEUE_CAPACITY`, default 16384,
  max 1,000,000) and its `resolved_from` — the bounded FIFO in front of
  `AsyncEventStore`'s SQLite writer. When full it drops the oldest record and
  reports `event_store.dropped`; see `docs/database/database-design.md`.

### gRPC streaming backpressure

Every streaming RPC (frames, PDUs, bus signals, signal router values, CanTp RX/errors,
metrics, debug audit, replay) hands each subscriber a **bounded** queue and drops the
**oldest** events once it is full (issue #21). Before this, a fast producer plus a slow
client grew the process until it was OOM-killed, and `ReplayController` queued every
replayed frame forever even with no subscriber. Blocking the producer instead was
rejected on purpose: the callbacks run on bus-dispatch threads, so backpressure would
stall hardware RX for every other subscriber. A consumer that needs lossless capture
should use the gateway's own trace recording, not a client stream.

- `subscriber_queue.h` (heap-owned, bounded, drop-oldest) is the one queue
  implementation all handlers use. `StreamDropRegistry` counts per-stream overflow;
  `BOAT_STREAM_QUEUE_CAPACITY` sets the cap (resolution into `EffectiveConfig`).
- The metrics stream is the exception: it **conflates by metric name**
  (latest-value-wins) so a slow consumer sees the current value of every series
  rather than a stale tail.
- Drops surface as cumulative `grpc.<stream>.dropped` points (`stream_metrics::` in
  `stream_drop_registry.h`) through `GetMetrics` and `StreamMetrics` — zeros included,
  so "no drops" and "does not report" are distinguishable. Three overflow sources are
  not registry-backed and are appended from their own counters:
  `ReplayController::DroppedEventCount()`, `SignalRouter::DroppedEventCount()`
  (`signal_router.dropped`) and `EventBus::DroppedEventCount()`
  (`event_bus.dropped`). The router's ring sits *upstream* of the signal/bus
  streams and drops the *newest* event when full — a lock-free SPSC ring cannot
  overwrite the oldest without a second producer — while the stream queues drop the
  oldest; both policies are counted, neither is silent anymore (issue #55).
  `EventBus` drops events for types with no subscriber at publish time and drops the
  oldest queued event once its 4096-entry cap is reached (issue #64).
- The first drop and every 1000th log one `[Gateway] stream '...': dropped N event(s)`
  line on stderr, so a stalled client leaves a diagnostic, not just a metric.
- `bus_service_impl`, `signal_service_impl` and `debug_service_impl` were still using
  the stack-local queue captured by reference that #49's UAF fix converted elsewhere
  (`SignalBus::Publish`, `SignalRouter` dispatch and `RpcAuditLog::Push` all invoke
  callbacks after releasing their own lock, and `Unsubscribe` does not wait). They now
  use the same heap-owned queue; the teardown integration test races all five streams.
- Tests: `boat_unit_subscriber_queue` (birth/drop/conflate/unbounded) and the
  `boat_integration_gateway` case that overflows a real TCP subscriber (in-process
  channels don't apply transport flow control) and asserts the metric.

### Tick timer backends

`boat::hil::TickTimer` (`src/hil/pdu/tick_timer.{h,cpp}`) has two live backends, chosen by
`TickTimer::Create`:

- `TimerfdTickTimer` — Linux timerfd, drift-free absolute scheduling. The default, and what
  every production caller uses today.
- `VirtualTickTimer` — a logical clock. `WaitForNextTick()` advances virtual now by one
  interval and returns immediately; `WaitUntil(deadline)` jumps virtual now to the deadline.
  Virtual now is anchored to a real `steady_clock` reading taken in `Init()`, so a caller that
  derives deadlines from its own `steady_clock::now()` still lands on sensible offsets.

`Create(interval)` consults `BOAT_TIME_SOURCE` (`realtime` by default; unset, empty, or
unrecognised values all yield real time — a typo must never quietly stop a HIL run pacing real
hardware). `Create(interval, TimeSource)` ignores the environment.

The gateway passes `TimeSource::kRealTime` explicitly: a bare gateway paces real hardware, so
going virtual is a deliberate deployment choice, not an env default. Covered by
`boat_unit_tick_timer`.

### TickAuthority — one clock, ordered phases

`boat::hil::TickAuthority` (`src/hil/tick_authority.{h,cpp}`) owns one `TickTimer` and runs a
fixed, ordered list of phases every tick, each to completion, on its own thread. `main.cpp`
registers two:

1. `node_plugins` — `node_manager.TickAll(tick)`, which drives the PDU transmission engine
2. `sim_plugins` — `TickScheduler::TickIfRunning()`, the deterministic tick pipeline for a
   running scenario (reseed → `EventBus::Dispatch` → plugin ticks → `SimClock::Step`); a no-op
   when no simulation is active
3. `replay` — `ReplayController::PumpDueRecords(tick)`

The gateway prints the interval and phase order at startup
(`[Gateway] Tick authority: 1000 us/tick, phases: node_plugins -> replay`).

This replaced two independent wall-clock threads. **`ReplayController` owns no delivery thread,
no clock and no storage writer**: `Start()` maps the trace and anchors the pass, and the replay
phase pumps it. `DispatchRecord` calls `InsertBatch` on the configured `IEventStore`; the
gateway wraps SQLite in `AsyncEventStore`, whose one worker batches records off the tick path.
Its queue is bounded (default 16,384); when full it drops the oldest and counts it, matching
the stream queues, and `FlushEventStore()`/destruction drain accepted records. Store failures
are counted/logged (`event_store.dropped`, `event_store.write_errors`), not allowed to abort
the replay. Records are keyed by the trace byte offset, so same-tick/same-ID frames do not
overwrite each other and loop passes replace their own rows rather than growing the DB forever.
A record is due when elapsed *authority ticks* (scaled by `speed_multiplier`) reach its
offset from the session anchor — no wall clock is read, so a loaded host makes the authority
tick later in real terms without ever changing which tick a record lands in. The session
anchor is the first authority tick at which a started replay is pumped; the absolute tick is
`anchor + f(trace, speed, tick interval, loop delay)`, and only `f` is reproducible across
different `StartReplay` arrival times. Compare `authority_tick - anchor` (exposed as
`ReplayEvent.authority_tick` / `SessionAnchorTick()`), not absolute ticks. That is what made
`boat_determinism_replay`'s tick-attribution case a hard `REQUIRE`: 10/10 identical under 2×
CPU oversubscription, where the old design managed 0/6.

Consequences worth knowing:

- A standalone `ReplayController` makes no progress unless something pumps it. Tests use a
  small `Pump` helper; embedders need a `TickAuthority` or an equivalent loop.
- `SetTickInterval()` must match the driving authority's interval, since due-times are
  measured in ticks. Calling it pins the interval so a later `Start()` won't fall back to
  `BOAT_NODE_TICK_US/_MS`.
- Pause is now exact: zero records are delivered while paused, rather than "however many the
  running thread had already begun".
- Phases run in registration order and a throwing phase is caught (see `PhaseErrorCount()`),
  so one bad plugin cannot strand replay.

`TickScheduler` (`src/core/scheduler/`) likewise owns no thread and no clock any more. Its
coordinator loop is gone, and so is the worker pool behind it: `ExecuteTick` used to enqueue
an empty lambda onto that pool and wait for it, which barriered against nothing, since
`EnqueueTask` had no other caller. `Start`/`Pause`/`Resume`/`Stop` now only set the state the
`sim_plugins` phase reads; `Step(n)` advances ticks directly for `boat sim step`. Both paths
run the same pipeline under one `tick_mutex_`, which also closes a latent race: two threads
computing `clock_.tick() + 1` concurrently could claim the same tick, and
`DeterminismEngine::BeforeTick` throws on a non-increasing tick. Simulation ticks now advance
at `BOAT_NODE_TICK_MS`/`_US` rather than a hard-coded 1 ms.

**One live simulation session.** `SimulationService` is shaped like it hosts many, but the
gateway hosts exactly one: `simulation_id` selects a stored scenario definition, and `state`
and `tick` live in the single gateway-scoped `SimulationContext`. `StartSimulation` on a
different id while one is RUNNING/PAUSED is refused with `FAILED_PRECONDITION`;
`ListSimulations` rows all report the one session's state. `ResetSimulation` is a clean slate
-- `TickScheduler::Reset()` rewinds the clock and clears `DeterminismEngine`'s tick memory
under `tick_mutex_`, the scenario's bus subscriptions and plugins are torn down, scheduled
faults and queued events are dropped -- and `CreateSimulation` rewinds the same way when no
session is live, so a new definition reports tick 0. Resetting only one of clock/engine is
what produced the `tick must be monotonically increasing` INTERNAL a long-lived gateway used
to hit; the pair must stay together.

**Simulation lifecycle is serialised, and setup precedes RUNNING.** `SimulationService` holds
one `lifecycle_mutex_` across Create/Start/Pause/Step/Reset/Stop, so plugin-manager setters,
registry subscriptions and teardown cannot interleave. `StartSimulation` now installs the
publisher callbacks, subscriptions and scenario plugins first and only then transitions to
RUNNING; any setup failure runs `PrepareFreshRun()` and leaves the service IDLE, so a failed
plugin load can never leave a "running" simulation with no scheduler. Starting a PAUSED run
resumes it without rebuilding the runtime. Scenario plugins subscribe through the unified
`SubscribeFrame` paths, preserving `iface`, `SELF_SENT` and Ethernet IP metadata (issue #70),
rather than rebuilding frames from the raw CAN/Ethernet callbacks.

**Gateway shutdown (#133).** SIGINT/SIGTERM first stops the tick authority and the simulation scheduler, so nothing periodic reaches the bus any more; then running RPCs get 2 s (`kShutdownGrace` in `main.cpp`) before gRPC cancels them, and only then are registries and plugins torn down. Keep the total below the 5 s after which the Launcher and the test harness send SIGKILL. A second Ctrl+C exits at once. The streaming CLI commands read through `boat_cli/stream.py`, which reconnects for `--reconnect-timeout` seconds (default 60) after a lost connection, but not if the gateway was never reachable.

**Scenarios live only in `boat_config.db`** (gateway CWD), read by both `ScenarioService` and `SimulationService`. Don't add an in-memory copy: that is how a deleted scenario could still be simulated (#123).

**The scenario's seed is the run's seed.** `ScenarioDef.seed` is applied with
`DeterminismEngine::SetSeed()` at `StartSimulation` and restored by `ResetSimulation`, so
`"seed": N` in a scenario actually decides that run's random stream (fault-injector noise and
plugin randomness) and a reset run replays it identically. Before issue #53 the field was
parsed and ignored — every scenario ran on the gateway's fixed seed, so two scenarios asking
for different streams got the same one. The per-tick stream is now seeded from a SplitMix64
mix of `(seed, tick)`, not `seed ^ tick`: the old expression made `(seed 0, tick 1)` and
`(seed 1, tick 0)` select the same stream. Scenario JSON integers are parsed into 64-bit
integer values rather than `double`, so seeds and ticks above 2^53 survive exactly.

**Deterministic wire state.** The IPv4 identification field is fixed at 0 (DF is set and this
builder never fragments) rather than a process-global counter, and TCP's initial sequence
number comes from the deterministic `isn_seed`/counter instead of `random_device`. A
self-sent echo preserves a producer-supplied timestamp (replay) and falls back to real time
only when the input timestamp is 0 (gRPC/CLI); timestamps are observability metadata, not wire
bytes.

- Determinism test runs simulation twice with same seed and expects bit-exact output.
- Coverage report: `gcovr --root . --exclude build/ --xml coverage.xml`.
- Release packaging: `cpack -G "TGZ;DEB;RPM"`. **Everything shipped -- the TGZ/DEB/RPM and
  the container image -- is built by `.github/workflows/portable-build.yml`**, natively per
  architecture (amd64 on `ubuntu-24.04`, arm64 on `ubuntu-24.04-arm`) inside
  `boat-platform/Dockerfile.build` (AlmaLinux 8, glibc 2.28, gcc-toolset-14), and called by both
  `ci.yml` and `release.yml`. The result runs on any distribution with glibc >= 2.28 and GCC 8's
  libstdc++; `packaging/check-portable-binary.sh` enforces that baseline, the ELF architecture
  and the allowed `NEEDED` libraries, and the job then starts the gateway on ten distro images.
  Don't build release artifacts on an Ubuntu runner directly: that binary needs the runner's
  glibc (2.35 on 22.04) and fails to load on RHEL 9 (2.34).
- `Dockerfile.runtime` compiles nothing; it COPYs `dist/<TARGETARCH>/boat_gateway`. It used to
  COPY one `build/release/...` binary, so buildx put the same x86-64 file into the linux/arm64
  image too (issue #51). `boat-platform/.dockerignore` keeps the context to `dist/`.
- Build portability on glibc < 2.34: `pthread_*`, `dlopen` and `shm_open` live in separate
  `libpthread`/`libdl`/`librt` there, so a target that uses them must link `Threads::Threads` /
  `${CMAKE_DL_LIBS}` explicitly (`boat_core` and `add_boat_plugin()` export Threads). On newer
  glibc a missing link goes unnoticed; the portable build catches it.
- Fetched deps must not install into our tree: `protobuf_INSTALL`, `ABSL_ENABLE_INSTALL` and
  `utf8_range_ENABLE_INSTALL` are forced OFF. Without that CPack shipped ~1080 protobuf/absl/upb
  files, and their `.pc` files made the RPM require `pkgconfig(absl_*)`, i.e. uninstallable.
- **Fetching a dep you need to patch goes through `boat_populate()`**
  (`boat-platform/CMakeLists.txt`): a wrapper around the fully-specified
  `FetchContent_Populate(<name> SUBBUILD_DIR ... SOURCE_DIR ... BINARY_DIR ... <download
  details>)`, which CMP0169 does not deprecate. The single-argument form (details only from
  `FetchContent_Declare`) warns under CMake >= 3.30 and is slated for removal; the direct form
  ignores declares, so the `GIT_REPOSITORY`/`GIT_TAG`/`URL` have to be in the `boat_populate()`
  call. It preserves the `build/<preset>/_deps` layout, `boat_unpatch_dep()`'s paths and the
  `FETCHCONTENT_SOURCE_DIR_<NAME>` override. `spdlog`, `protobuf` and `tomlplusplus` have no
  patch step and still use `FetchContent_MakeAvailable`.
- Docker images are tagged `ghcr.io/<owner>/<repo>` lowercased, derived from `github.repository` in CI, i.e. `ghcr.io/alextech-stack/boat:*` for this repo.
  GHCR namespaces follow the GitHub owner and the registry rejects uppercase, so the old
  hardcoded `ghcr.io/boat-platform/boat-platform` would have been denied on the first tag.

## Project meta files

Beside `LICENSE` / `NOTICE` / `THIRD_PARTY_NOTICES.md` at the repo root:

- `CONTRIBUTING.md` — prerequisites, both test invocations, the three ctest gotchas
  (`boat_discover_tests`, `-R` matching case names not target names, third-party deps
  registering their tests), the SPDX header rule, stub regeneration, the CLAUDE.md/AGENTS.md
  dual-file rule, the determinism constraints, the versioning policy (project semver
  pre-1.0, the separately versioned plugin ABI, gRPC additive-where-possible), and the RFC
  process for breaking changes.
- `SECURITY.md` — private reporting, and the permissive-by-design defaults stated plainly:
  the gRPC API is unauthenticated and plaintext unless TLS is enabled, the gateway `dlopen()`s
  whatever plugin path it is given, and frame-send/replay write to real hardware when a physical
  interface is open.
- `CODE_OF_CONDUCT.md` — Contributor Covenant 2.1 by reference.
- `CHANGELOG.md` — Keep a Changelog. `[0.1.0]` describes the state at the first tag rather than
  replaying the ~320 commits before it; breaking changes are marked **BREAKING**.
- `.github/ISSUE_TEMPLATE/{bug_report,feature_request,rfc,config}.yml` and
  `.github/PULL_REQUEST_TEMPLATE.md` — the PR checklist is where the dual-file rule is enforced
  socially, since nothing fails when the two files disagree.

If you change a fact one of these states, update it there too.

## License

Apache-2.0. `LICENSE`, `NOTICE` and `THIRD_PARTY_NOTICES.md` live at the repo root
(`boat-platform/LICENSE` is a second copy, kept because CPack ships from that directory --
`CPACK_RESOURCE_FILE_LICENSE` in `cmake/Packaging.cmake` resolves relative to it).

New source files carry a two-line SPDX header, comment prefix per language, after any
`#!` shebang -- not the full Apache boilerplate:

```
// Copyright 2026 Alexander Günther
// SPDX-License-Identifier: Apache-2.0
```

Two categories are intentionally header-less because their generators would overwrite it:
the protoc stubs under `sdk/python/boat/stubs/boat/v1/` and `tools/wireshark/boat_pdu_db.lua`.

No third-party code is vendored: C++ deps arrive via CMake `FetchContent` at build time,
Python deps via pip. Adding a dependency means adding it to `THIRD_PARTY_NOTICES.md`.
The opendbc DBC files `tools/dbc/fetch_opendbc.sh` downloads (MIT, comma.ai) are gitignored
and deliberately never redistributed by this repo.

## PDU Features

### I-PDU Groups

Groups enable/disable sets of PDUs at runtime. PDUs in a disabled group are silently dropped.

```bash
# Create a group with two PDUs, disabled
boat pdu group --id 1 --name "Safety" --pdu 0x100 --pdu 0x200 --disabled

# Create a group with two PDUs, enabled (--enabled/--disabled toggle)
boat pdu group --id 2 --name "Chassis" --pdu 0x300 --pdu 0x400 --enabled

# Enable/disable at runtime
boat pdu enable-group --id 1
boat pdu disable-group --id 1

# List groups
boat pdu list-groups

# Programmatic (Python)
node = PduNode()
node.configure_group(group_id=1, name="Safety", pdu_ids=[0x100, 0x200], enabled=False)
node.enable_group(1)
node.disable_group(1)
groups = node.list_groups()
```

### Transmission Schedules

Routes can specify automatic sending behavior (Cyclic, OnChange, Mixed with n-times fast repetitions).

**`send()` on a scheduled route updates the payload; it never transmits
directly.** For a route with a `send_type`, `PduService.SendPdu` (and
`boat pdu send`, `PduNode.send()`, or a `BOAT_BUS_PDU` frame) goes to the
transmission engine's payload-update path instead of putting a frame on the
wire immediately, matching AUTOSAR's PERIODIC/DIRECT/MIXED modes:

- `cyclic` (PERIODIC) — the schedule alone decides wire timing.
- `onchange` (DIRECT) — one send per payload change, plus the configured fast reps.
- `mixed` — on-change reps plus the cyclic background.
- `none` — no schedule: `send()` transmits immediately (manual/event-driven).

A cyclic (or mixed) route emits **nothing until its first payload is set** —
there is no meaningful payload before then, and a DLC-0 frame is a malformed
message to a receiving ECU. Set the payload first (via `send()`), then the
next cyclic slot carries it. This is what lets a restbus drive a cyclic PDU
without `send()` doubling the message rate or jittering its timing.

```bash
# Cyclic: send every 100ms
boat pdu route --id 0x100 --transport can --iface vcan0 --send-type cyclic --cycle-ms 100

# OnChange: send only when payload changes, with 3 fast repetitions at 10ms intervals
boat pdu route --id 0x200 --transport can --iface vcan0 --send-type onchange --fast-ms 10 --reps 3

# Mixed: cyclic background at 200ms + OnChange triggers with 2 fast reps at 20ms
boat pdu route --id 0x300 --transport can --iface vcan0 --send-type mixed --cycle-ms 200 --fast-ms 20 --reps 2

# Additional optional parameters for routes:
#   --can-id N         CAN frame ID override (default: same as pdu_id)
#   --ethertype 0x0800 EtherType (default 0x88B5 sim-only; set 0x0800 for IPv4)
#   --src-ip A.B.C.D   Source IP (enables IP/UDP/IpduM transport)
#   --dst-ip A.B.C.D   Destination IP (required for IP/UDP transport)
#   --src-port N       UDP source port
#   --dst-port N       UDP destination port
#   --ttl N            IPv4 TTL / IPv6 Hop Limit (default 64)
#   --vlan N           802.1Q VLAN ID

# The gateway's OnTick() drives the transmission engine (1ms default tick interval,
# set via BOAT_NODE_TICK_MS).  The tick interval is the minimum cycle time — e.g.
# a 1ms tick supports cycle_ms >= 1ms.  For sub-ms precision use BOAT_NODE_TICK_US
# (e.g. BOAT_NODE_TICK_US=100 for 100μs ticks, uses high-precision timerfd backend).
# Lower intervals increase CPU load — 100μs tick on a typical x86 adds ~1-2% CPU per
# 10 scheduled PDUs.
#
# Timer backend: Linux timerfd with absolute-time scheduling, no drift.
# TickTimer::Create always returns a TimerfdTickTimer on this platform.

# ── STOP sending ──────────────────────────────────────────────────────────

# Option A: Reconfigure with --send-type none to keep the route but stop auto-sends
boat pdu route --id 0x100 --transport can --iface vcan0 --send-type none

# Option B: Remove the route and schedule entirely
boat pdu remove-route --id 0x100

# Option C: Disable the PDU's group (keeps config, silences the PDU)
boat pdu group --id 1 --pdu 0x100
boat pdu disable-group --id 1
```

**PDU deadline monitoring.** `PduRouter::ConfigureDeadline(pdu_id, {cycle_time_ms,
timeout_factor})` arms a receive deadline; `OnTick` is fed host-elapsed milliseconds by the
plugin wrapper, and reception stamps the same domain (never a frame's wall-clock timestamp or
the raw tick counter). Self-sent registry echoes still reach PDU subscribers but do not refresh
the deadline. A miss increments a per-PDU counter, exposed through
`IPduRouter::DeadlineTimeoutCounts()` and `MetricsService` as
`pdu.<decimal-id>.deadline_timeouts`.

### CanTp — CAN Transport Protocol (Plugin)

ISO 15765-2 segmentation/reassembly for PDUs larger than 8 bytes. Operates as a `BOAT_NODE_PLUGINS` node plugin using the v9 ABI (`on_frame`/`set_frame_publisher`). `boat can-tp configure`/`send` talk to the live plugin instance inside the gateway process via the `CanTpService` gRPC service (`CanTpServiceImpl` looks it up via `PluginManager::FindService("can_tp:" + iface)`) — there is no offline/local mode.

Each connection is identified by `nsdu_id` and represents a session between
`source_addr` (this node) and `target_addr` (peer node) — both required,
non-zero, and set only via `configure`; there is no fallback to `nsdu_id`
(a single-ID session, one CAN ID for both directions, is expressed by
passing the same value for both explicitly). `send`/`remove`/`subscribe`
then only need `--nsdu-id` — addressing lives entirely in the prior
`configure` call. `nsdu_id` must be numeric (`int(x, 0)` — hex or decimal,
not a symbolic name).

```bash
# Build plugin
cmake --build --preset debug

# Run gateway with CanTp plugin
BOAT_NODE_PLUGINS=./build/debug/src/plugins/can_tp/can_tp.so?{"iface":"vcan0"} \
  BOAT_CAN_INTERFACES=vcan0 \
  ./build/debug/src/gateway/grpc_gateway/boat_gateway

# Configure a session (dual-ID, tester→ECU) -- also how you edit one:
# re-running configure for an already-configured nsdu_id overwrites it in place
boat can-tp configure --nsdu-id 0x7E0 --source-addr 0x7E0 --target-addr 0x7E8 --bs 0 --stmin 0

# Send large PDU via CanTp CLI -- SF or FF+CF is chosen automatically by
# payload length. No addressing here -- it comes from configure, above.
boat can-tp send --nsdu-id 0x7E0 --data 0123456789ABCDEF...

# Stream decoded RX payloads (completed SF, or fully reassembled FF+CF...)
boat can-tp subscribe --nsdu-id 0x7E0

# Delete a configured session (fails while a multi-frame transfer is in flight)
boat can-tp remove --nsdu-id 0x7E0

# List currently-configured sessions (nsdu_id, addrs, rx/tx state) --
# across every loaded instance, or scoped to one with --iface
boat can-tp list-sessions

# Stream N_Result error/abort events (N_Bs/N_Cr timeout, wrong CF sequence
# number, buffer overflow) -- fires instead of a subscribe() event for an
# attempt that didn't complete
boat can-tp subscribe-errors --nsdu-id 0x7E0
```

**Tick-driven, not thread-driven.** CanTp has no TX thread. `tp_on_tick` calls
`can_tp_service_pending()`, which does one pass: send every CF whose STmin has
elapsed, then fire any N_Bs/N_Cr deadline that has passed. Time comes from the
v9 host clock (`CanTpPlugin::NowNs()`), falling back to `steady_clock` only when
the plugin is loaded without a host that supplies one. Consequences:

- STmin resolution is the tick interval. A connection asking for STmin below
  `BOAT_NODE_TICK_MS`/`_US` gets the tick interval instead; set
  `BOAT_NODE_TICK_US` if you need finer separation.
- STmin=0 still streams. `tp_on_tick` drains while CFs remain immediately due,
  bounded by `kMaxCfBurstPerTick` (256) so one large transfer cannot stall the
  `sim_plugins` and `replay` phases that run after it in the same tick.
- ISO-TP timeouts are now testable without waiting. `boat_unit_can_tp_tick`
  trips N_Bs by assigning to a variable rather than sleeping for the 100 ms
  deadline, and the whole file runs in microseconds.

**N_Bs/N_Cr watchdogs.** Of ISO 15765-2's six timing parameters, only N_Bs
(TX waiting for FC) and N_Cr (RX waiting for the next CF) are enforced — the
two whose expiry actually leaves a session stuck forever. `--n-bs-ms`/
`--n-cr-ms` on `configure` (default 1000ms each, ISO default; OBD-II/ISO
15765-4 uses 75/150). N_As/N_Ar have no analogue in this software transport
(`frame_publish_fn` is synchronous — nothing to time out waiting for);
N_Br/N_Cs are soft performance targets, not correctness bugs, and aren't
enforced. The single `n_bs_ms` value (`kDefaultTimeoutMs` in
`can_tp_plugin.cpp`, resolved from the `n_bs_ms=0` "use ISO default"
sentinel by `resolve_timeout_ms()`) governs *every* wait for a Flow
Control on a TX connection, not just the first one: the deadline
(`tx_fc_deadline`) is (re)armed after sending the First Frame, again at
every Block Size boundary once a full block of Consecutive Frames has
gone out (still waiting for FC = still `TX_WAIT_FC`, ISO 15765-2 §9.8
doesn't distinguish the two cases), and again on each FC(Wait) response
(which *extends* the deadline rather than aborting — an unresponsive peer
that keeps sending WT can hold a session open indefinitely; only genuine
silence trips the watchdog). Relevant when hand-driving a session via
`cansend` (`nodes/can_tp_trigger_sender.py`, see its docstring): you have
~1000ms after the First Frame *and* after every subsequent block to get
the next Flow Control frame out by hand before the plugin aborts the
transfer.

**Addressing modes** (`--addressing-mode {normal,extended,mixed}`, ISO
15765-2 §10.3). `normal` (default) has no address byte — `source_addr`/
`target_addr` are the literal CAN IDs. `extended`/`mixed` prepend an address
byte (N_TA/N_AE respectively — wire-identical, only the AUTOSAR/ISO semantic
label differs) and, combined with `--address-byte` (independently settable,
not derived from `target_addr`), let multiple connections share one
`target_addr`, disambiguated by that byte — the actual point of those modes.
11-bit vs. 29-bit CAN ID isn't a separate mode — any `source_addr`/
`target_addr` value > `0x7FF` gets the CAN extended-frame flag automatically,
so conventional 29-bit "Normal Fixed" (`0x18DA<TA><SA>`/`0x18DB<TA><SA>`) and
"Mixed 29-bit" (`0x18CE<TA><SA>`/`0x18CD<TA><SA>`) IDs are just constructed by
the caller and passed like any other CAN ID.

**CAN FD and padding.** `--dlc 64` for CAN FD (SF/FF gain a 2-byte PCI escape
format per ISO 15765-2:2016 Table 11, since a 1-byte nibble-encoded length
caps out at 7); `--brs` sets the Bit Rate Switch flag (not forced on, since
not every CAN FD bus has a distinct data-phase bit rate configured). Every
emitted frame is padded to the connection's `can_dlc` with `--pad-byte`
(default `0xCC`, ISO/AUTOSAR default).

**Multiple instances (one per CAN interface).** Each loaded CanTp instance is
bound to exactly one interface at load time and registers itself under an
iface-scoped service name. Load one entry per interface in `BOAT_NODE_PLUGINS`
(comma-separated, each with its own `?{"iface":...}` config):

```bash
BOAT_NODE_PLUGINS='./build/debug/src/plugins/can_tp/can_tp.so?{"iface":"vcan0"},./build/debug/src/plugins/can_tp/can_tp.so?{"iface":"vcan1"}' \
  BOAT_CAN_INTERFACES=vcan0,vcan1 \
  ./build/debug/src/gateway/grpc_gateway/boat_gateway

boat can-tp configure --nsdu-id 0x7E0 --source-addr 0x7E0 --target-addr 0x7E8 --iface vcan1
boat can-tp send --nsdu-id 0x7E0 --data 0123 --iface vcan1
```

`--iface` is only *required* once more than one instance is loaded — while
there's exactly one, omitting it falls back to that instance automatically.
That fallback is fragile across config changes: a command that worked without
`--iface` today will start failing with a `FAILED_PRECONDITION` "multiple
CanTp instances loaded... specify --iface" error the moment a second
interface is added, with no other warning. Prefer always passing `--iface`
in scripts/automation that might later run against a multi-interface gateway.

The plugin's raw C ABI (`boat/can_tp.h`'s `can_tp_configure`/`can_tp_send`)
is still what the gRPC layer calls into internally, and remains available for
plugins/tests that link against `can_tp.so` directly in-process (see
`src/tests/hw_can_tp_hil_test.py`) — but it operates on whatever instance's
`ctx` you pass it, with no gRPC/CLI path involved.

**Two ways to trigger a send.** CanTp declares `["can","pdu"]` in
`declared_buses()`, so a send can be triggered either via the bespoke
`CanTpService.Send` RPC (above), or generically via any `BOAT_BUS_PDU`
frame whose `pdu_id` matches a configured connection's `nsdu_id` (e.g.
`boat frame send --bus-type pdu --iface vcan0 --id 0x7E0 --data 0123`) --
symmetric with the RX side, which already emits reassembled I-PDUs as
`BOAT_BUS_PDU` frames the same way (`pdu_id = nsdu_id`). **The PDU-bus path
requires `iface` to be set and match the target instance** -- unlike the
CAN-bus RX path, where an absent iface means "accept from anyone". This is
deliberate: the plugin's own RX-reassembly-complete handler republishes
onto the same PDU bus with no iface set, and if an absent iface were
accepted here that internal echo would loop straight back into
`can_tp_send()` and re-transmit the payload it just finished receiving.
Practical implication: if you drive CanTp via the generic PDU bus rather
than `CanTpService`, `nsdu_id` must stay unique across every CanTp instance
sharing that PDU-bus namespace, since there's no ambiguity-detection here
the way `CanTpService.Send`'s "multiple instances loaded" error provides.

### SOME/IP Plugin (experimental)

SOME/IP protocol constants and a **service-discovery stub** over Ethernet UDP. The
request/response responder is **not functional yet**: `local_services` is never
populated, so no service can be registered and no REQUEST is answered. Treat the
plugin as a stub, not as working SOME/IP middleware.

```bash
BOAT_NODE_PLUGINS=./build/debug/src/plugins/someip/someip.so \
  BOAT_ETH_INTERFACES=veth0 \
  ./build/debug/src/gateway/grpc_gateway/boat_gateway
```

Config: `{"sd_port": 30490}` is parsed; the plugin currently offers and answers no services.

### Probe Plugin (gateway conformance)

A test/diagnostic plugin that verifies the gateway's frame plumbing from *inside*
the dispatch loop — things a gRPC client can't observe. Useful for HW bring-up.

It checks: **delivery** (`on_frame` fires for declared buses), **filtering**
(no deliveries for undeclared buses → `unexpected_bus` stays 0), **self-sent
tagging** (a frame it publishes returns with `SELF_SENT` set), and **round-trip**
(active mode injects a tagged CAN frame and asserts the self-sent echo arrives
within a timeout — PASS/FAIL). Results go to stderr *and* the signal bus
(`probe.rx_total`, `probe.self_echoes`, `probe.unexpected_bus`, `probe.checks_pass`,
`probe.checks_fail`, …), watchable live via `boat`/dashboards.

```bash
# Passive observer (never injects — safe alongside real ECU traffic)
BOAT_CAN_INTERFACES=vcan0 \
  BOAT_NODE_PLUGINS=./build/debug/src/plugins/probe/probe.so?{\"mode\":\"passive\",\"buses\":[\"can\"]} \
  ./build/debug/src/gateway/grpc_gateway/boat_gateway

# Active self-test on vcan0 (injects probe frames, asserts self-sent echo)
BOAT_CAN_INTERFACES=vcan0 \
  BOAT_NODE_PLUGINS=./build/debug/src/plugins/probe/probe.so?{\"mode\":\"active\",\"iface\":\"vcan0\",\"probe_id\":\"0x7FF\",\"probe_period_ticks\":1000} \
  ./build/debug/src/gateway/grpc_gateway/boat_gateway
```

Config keys: `iface` (default `vcan0`), `buses` (default `["can"]`), `mode`
(`passive`|`active`|`both`, default `both`), `probe_id` (default `0x7FF`),
`probe_period_ticks` (1000), `echo_timeout_ticks` (50), `report_period_ticks`
(5000). It's also the canonical minimal v9 plugin example. Note: periods are in
node ticks (tick length = `BOAT_NODE_TICK_MS`/`_US`).

> Plugin config JSON may contain commas — `BOAT_NODE_PLUGINS` is split
> brace-aware, so commas inside a `{...}` config do not split the entry.

## Replay System (ABI v9) — Core-Sink Architecture

The replay system reads trace files (.asc, .blf, .pcap), converts them to protobuf
`boat.v1.Frame` records, and transmits them through the single core `FrameSink`.

### Architecture overview

```
Import                Replay Engine                Core Sink                 Hardware
───────             ───────────────             ──────────────────         ────────
.asc/.blf/.pcap  →  convert_to_binary()     →  Frame protobuf records
                        │                          │
                        ▼                          ▼
              ImportTraceDataStream gRPC   ReplayLoop parsing
                        │                          │
                        ▼                          ▼
                   trace_store               ProtoToCoreFrame()
                      (mmap)                      │
                                                  ▼
                                     replay_controller.SetEventForwarder
                                                  │  (core::Frame)
                                                  ▼
                                          ┌─────────────────┐
                                          │ FrameSink::      │  single frame→wire sink
                                          │ Publish()        │  (routes by bus_type)
                                          └───────┬─────────┘
                                                  ▼
                                   can_registry.SendFrame(iface)
                                   eth_registry.SendFrame(iface)
                                                  │  writes wire + DispatchRx
                                                  ▼
                            Physical bus (vcan0, can1, eth0,...)  +  plugins' on_frame
```

The registry's RX dispatch delivers each replayed frame to plugins' `on_frame`
(tagged self-sent), so plugins still observe replayed traffic — no forwarder
plugin is involved.

### Key components

#### Trace format

Each event is stored as a length-delimited `boat.v1.Frame` protobuf record:
```
┌──────────────┬───────────────────┐
│ uint32 len   │ Frame protobuf    │
│ (4 bytes)    │ (variable)        │
└──────────────┴───────────────────┘
```

The `Frame` message contains full bus-agnostic metadata: `bus_type`, `iface`,
`timestamp_ns`, `payload`, plus CAN metadata (`can_id`, `dlc`, `flags`,
`channel`) or Ethernet metadata (`dst_mac`, `src_mac`, `ethertype`, `src_ip`,
`dst_ip`, `ip_version`, `flags`).

Import is hardware-independent: `convert_to_binary()` does not bake a target
interface into CAN records (it stores the original trace `channel` in
`CanMetadata.channel` instead, leaving `Frame.iface` empty), and Ethernet
records only get an `iface` baked in if the caller explicitly set
`eth_iface`/`buses` on `TraceReplayer` (the CLI's `boat replay import` never
does). Interface (and MAC) targeting is a replay-time decision, resolved in
`ProtoToCoreFrame` (`replay_engine.cpp`) from `ReplayConfig.buses` /
`.eth_iface` / `.mac_map` — see below. This means the same imported trace can
be replayed against different interfaces/MACs without re-importing it.

#### FrameSink (`src/gateway/grpc_gateway/frame_sink.{h,cpp}`)

The single path a frame reaches a bus. It routes a `core::Frame` by `bus_type`
to `CanBusRegistry` / `EthernetBusRegistry`. Every producer uses it — plugins
(via `frame_publish_fn`), replay (`SetEventForwarder`), and gRPC
`FrameService.SendFrame`. There is no forwarder plugin and no `can_io`
direct-socket alternative. Loopback prevention lives in the registry send path
(the one site that tags `BOAT_CAN_FLAG_SELF_SENT` / `BOAT_ETH_FLAG_SELF_SENT`).

#### ReplayController (`src/replay/`)

Manages the replay thread (`ReplayLoop`), timing (absolute-time `timerfd`
scheduling), pause/resume/seek, loop with gap, and event buffering for
gRPC streaming via `ConsumeEvents()`.

### Usage

#### Import
```bash
# Convert and upload a trace file with filters
boat replay import trace.asc --trace-id myrun \
  --channel 1                     # CAN channel filter
  --id 0x100,0x200                # CAN ID filter
  --ip-map 10.0.0.1=192.168.0.1  # IP rewriting (Ethernet)
  --ethertype ipv4                # EtherType filter
  --protocol udp                  # L4 protocol filter
  --ip-filter 192.168.0.0/24      # Post-rewrite IP filter
  --src-ip-filter 192.168.0.100   # Source IP filter
  --dst-ip-filter 192.168.0.101   # Destination IP filter
  --src-port 67,68                # Source port filter
  --dst-port 30490                # Destination port filter
  --replay-src-ip 10.0.0.1        # IP override for reconstruction
  --replay-dst-ip 10.0.0.2        # IP override for reconstruction
```

`boat replay import` uploads through the client-streaming
`ReplayService.ImportTraceDataStream` in 1 MiB chunks. The old unary
`ImportTraceData` remains for compatibility with small callers, but it is bounded
by gRPC's default 4 MiB receive limit; the streaming path handles realistic
tens-of-megabytes traces. The server caps one streamed import at 512 MiB.

#### Stream (replay)
```bash
# Replay an imported trace -- interface/MAC targeting happens here, not at
# import time, so the same trace_id can be replayed with different flags
# against different hardware without re-importing.
boat replay stream --trace myrun \
  --speed accelerated             # real-time / accelerated / step
  --multiplier 2.0                # speed factor
  --loop 1000                     # loop with 1s gap between passes
  --verbose                       # print per-frame hex
  --buses vcan0,can1              # CAN channel->interface mapping (ch1->vcan0, ch2->can1)
  --eth-iface eth0                # Ethernet target interface (overrides broadcast-to-all)
  --mac-map 192.168.0.1=02:de:ad:be:ef:01  # rewritten-IP->MAC mappings
```

`boat replay start` accepts the same `--buses`/`--eth-iface`/`--mac-map`/
`--loop` flags (it just doesn't block to stream events afterward).

#### `boat trace replay` (direct, CAN-only)
```bash
# Sends each frame individually via gRPC, paced in real time by the client
# process -- no import/upload, no server-side session, no pause/resume/seek.
# CAN (.asc/.blf) only; .pcap is rejected -- use `boat replay import` +
# `boat replay start`/`stream` above for Ethernet.
boat trace replay trace.asc --loop 250 --verbose --buses vcan0
```

#### `boat trace score` (local, no gateway)
```bash
# Rates a trace's information value for reverse engineering (stage 1:
# per-bit entropy triage + "worth the RE pass?" gate; stage 2 then runs
# TraceReverseEngineer and classifies every bit into entropy buckets,
# audits claimed signals, and grades the capture). Fully local -- reads
# the file, talks to nothing. Concept + thresholds:
# backlog/trace_information_value.md; SDK: boat/trace_information.py.
boat trace score capture.blf                 # full two-stage scoring
boat trace score capture.log --triage-only   # fast stage-1 gate only
boat trace score capture.log --no-mask       # don't feed stage-1 back into the RE pass
boat --json trace score capture.log          # machine-readable, all messages
```

Stage 1 also feeds *back* into reverse engineering: `search_mask()` marks payload
regions whose statistics rule out an application signal (high surprise, no
structure -- rolling codes, MACs), and `TraceReverseEngineer(..., search_mask=)`
skips them. It gates **only** the statistical clustering in
`find_application_signals`; `find_counters`/`find_crcs`/`find_multiplexors` keep
full access, because they prove what they find. On a real capture this removed 58
confabulated signals and 0 genuine ones. Note the mask and the stage-2 audit are
*not* independent (same failure mode, same constants) -- use `--no-mask` when
measuring the RE pass itself.

`counter_lsb_hints()` is the second feedback path, and unconditional: a counter's
LSB alternates on every frame for any stride the code accepts, so a candidate span
containing no such bit cannot be a counter. `TraceReverseEngineer(...,
counter_lsb_hints=)` drops those spans before extracting frames. Being a *necessary*
condition it cannot change the result -- verified byte-identical on two captures --
and it cut `find_counters` by ~49%.

#### The merge pass (`_post_process_signals`)

Runs on each stage's output and again on the merged list in `combine_results()`,
which is where it matters -- only there are a message's counters, CRCs and
clustered signals in one list. Three jobs, all of which the pre-existing version
claimed in its docstring and none of which it did:

- **`_coalesce_opaque_runs`** fuses runs of bit-adjacent one-bit signals whose every
  bit is an independent fair coin (`p1` and `p_change` both within 4 SE of 0.5, with
  the band floored at 0.02 and capped at 0.15, judged on at most 4096 frames and
  declined below 128). Correlation clustering *cannot* hold such a field together --
  independence is the property it groups by -- so a truncated SecOC MAC or CRC32
  trailer arrives as 32 consecutive one-bit "flags". `_merge_adjacent_smooth_signals`
  cannot do this job either: it keeps a merge only when the combined value varies
  smoothly, and this one is the opposite of smooth. The result is exported as
  `Opaque_<n>` with `is_opaque` set. It finds the *longest qualifying sub-run*, not
  the whole run: on a real capture a 33-bit run began one bit before the field it
  belonged to (that bit `p1=0.82` against its neighbours' 0.50), and swallowing it
  would have shifted the field's start.
- **`_resolve_overlaps`** drops signals whose bits a stronger one already claimed --
  protocol fields (verified against an actual algorithm) outrank clustered guesses,
  then confidence, then width, then position. Dropped rather than trimmed: a field
  narrowed after the fact no longer means what it was measured to mean.
- **Identity** is assigned here and nowhere else. Every stage numbers from 1, so the
  merged list arrives with ids colliding across stages. That is not cosmetic:
  `to_pdu_db()` keys `SigSendType` by signal id, so colliding ids silently gave one
  signal another's answer.

Measured on 100 messages / 268k frames of a CAN FD capture: internal overlaps
78 -> 0, duplicate-id messages 13 -> 0. On a different 60-message / 514k-frame
subset of the same capture: signals 2410 -> 1352, one-bit signals 1995 -> 901,
36 opaque fields recovered (32 of them exactly 32 bits wide -- the MAC trailers).

#### Sample sufficiency: does the partition reproduce?

`_partition_agreement()` clusters the first half of a message's frames and the
second half separately and scores how far the two agree about each *pair* of bits,
as an **adjusted** Rand index -- 0 meaning no more reproducible than chance. Each
application signal's confidence is then multiplied by that score (clamped to
[0,1]) and the ordinary `min_confidence` filter removes what falls short. Set
`min_confidence=0` to keep everything.

Three measurements shaped this, each ruling out a simpler design:

- **A frame-count gate does not work.** Subsampling one message from 60 frames to
  18630 left its signal count flat (26 -> 25); another jumped from 16 active bits
  to 344 as more of the capture was seen. And frame count does not identify the
  bad cases: `0x1C46001D` fails to reproduce at 295 frames while `0x16A9556C`
  reproduces perfectly at 1078.
- **A threshold on the agreement would be arbitrary.** Across 148 real messages it
  is a continuum (deciles 0.22, 0.47, 0.56 ... 0.94, 0.99 for the plain index)
  with no gap wider than 0.065. Scaling degrades along it instead of cutting.
- **The index must be chance-adjusted.** The plain Rand index's baseline rises
  with the number of singleton clusters, and singletons are what a shredded
  message is made of, so it flatters exactly the case this must catch. It scored
  the worst offenders 0.22; adjusted, they are -0.02 to -0.10 -- no better than
  chance, which is the honest reading.

Opaque fields are assembled *before* the scaling and are exempt from it: "every
bit here is a fair coin" is a measurement of the bits, not a guess about a
boundary, and an opaque region is often *why* a message clusters irreproducibly.
Gating it on that reproducibility discarded 29 of 34 opaque fields in an earlier
revision. Counters and CRCs never enter this path at all.

Measured on 60 messages / 514k frames: signals 1288 -> 248, one-bit signals
901 -> 67, opaque fields 34 -> 34 (all kept), 6 of 60 messages left with no
application signals, at +26% runtime. On a second subset deliberately selected
for pathology, 60 of 100 messages lost all application signals -- that selection
is not representative, but the gate is aggressive by design.

**Known blind spot:** when neither half finds any structure, both return
all-singleton partitions, which agree perfectly and score 1.0. The gate measures
reproducibility, not opacity; a fair-coin region is `_coalesce_opaque_runs`'
responsibility.

#### Byte order is decided once per capture

A vehicle network is laid out in one byte order throughout; mixed-order networks
exist but are rare enough that guessing per signal costs more than it buys.
`_decide_capture_byte_order()` settles it from the capture's **multi-byte
counters**: read in the wrong order a counter's value jumps around, in the right
one it advances by exactly one per frame. Multi-byte CRCs vote too (theirs is
verified, not guessed). Fields of <=8 bits are silent by construction and never
vote. No evidence at all falls back to Intel. `find_application_signals()` decides
it before clustering starts, and `_build_signal` then uses it for every multi-byte
field in place of `_detect_byte_order`'s per-signal smoothness heuristic -- which
never ran on the ~95% of signals that fit inside one byte, and whose asymmetric
threshold (`motorola_jitter < intel_jitter * 0.7`) quietly favoured Intel.

That bias mattered, because **Intel cannot express an arbitrary span**.
Clustering only ever produces a contiguous run of internal MSB-first bit
positions. Motorola takes any of them -- its `StartPos` *is* that numbering. An
Intel field occupies LSB0-absolute bits `[s, s+L)`, which maps back to a
contiguous internal run only when the field sits inside one byte, or covers whole
bytes from a byte boundary (`_is_representable`, verified against the real bit
layout by exhaustive test). A 22-bit span at internal bit 82 is not an Intel
field, and `_to_dbc_start_bit` used to export it at bit 80 -- two bits off, no
warning. On one 100-message subset, 209 of 303 multi-byte signals were in that
state.

So a span the capture's byte order cannot express is treated as a **wrong
boundary**, not an exotic layout, and is dropped in the merge pass. Counters and
CRCs are exempt -- byte-aligned by construction and verified against an
algorithm, so a disagreement there would mean the test is wrong, not them.
Measured on that subset: every exported signal's `StartPos` now describes the
bits it was measured on (0 misplaced, was 209).

### Loopback prevention

The registry send path is the single site that tags locally-sent frames to
prevent infinite dispatch loops:

- **CAN**: `CanBusRegistry::SendFrame()` sets `BOAT_CAN_FLAG_SELF_SENT = 0x08`
  in `CanFrame.flags`, then `DispatchRx`. Propagates through `core::Frame` →
  `BoatFrame.meta.can.flags`.
- **Ethernet**: `EthernetBusRegistry::SendFrame()` sets
  `BOAT_ETH_FLAG_SELF_SENT = 0x01` in `EthernetFrame.flags`, then `DispatchRx`.
  Propagates through `core::Frame` → `BoatFrame.meta.eth.flags`.

Plugins that only want wire RX check these flags in `on_frame` to skip their own
echoes. Because there is no forwarder plugin re-transmitting frames, echo-safety
is no longer per-plugin discipline — it's owned by the one registry send path.

### Frame dispatch filtering

`PluginManager::DispatchFrame()` calls `on_frame` **only** on plugins whose
`declared_buses()` includes the frame's `bus_type` (parsed once at load into a
bitmask). A plugin that declares nothing receives all bus types. This avoids
fanning every frame out to every plugin.

## AUTOSAR specification reference

AUTOSAR specs are available locally via `spec/` (symlinked, gitignored — populate on each machine):

```bash
# Content expected under spec/:
spec/
├── GUIDE.md          # Search workflow
├── latest/           # 266 PDFs
├── text/             # Flat UTF-8 text (97 MB)
└── search.db         # SQLite FTS5 index (115 MB)
```

Search workflow (see `spec/GUIDE.md` for details):
```bash
# Find which document covers your topic
python3 -c "
import sqlite3
conn = sqlite3.connect('spec/search.db')
cur = conn.execute(
    \"SELECT rank, filename FROM docs WHERE docs MATCH ? ORDER BY rank LIMIT 5\",
    ('\"remote frame\" CAN',)
)
for rank, fname in cur:
    print(f'  [{rank:.1f}] {fname}')
"

# Read the relevant section
grep -n -B 2 -A 10 -i "remote frame" spec/text/AUTOSAR_SWS_CAN_Driver.txt
```
