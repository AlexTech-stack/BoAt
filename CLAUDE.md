# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

> **Sibling file: `AGENTS.md`.** The two are split by *audience*, not by depth: Claude Code
> loads this file, every other agent/model (opencode — see `.opencode/`, and anything else
> following the AGENTS.md convention) loads `AGENTS.md`. They describe the same repository
> and must never disagree. **So: any change you make here to a fact about the codebase has
> to land in `AGENTS.md` too** — otherwise the other tools keep acting on the stale version
> and nobody notices, because neither file's readers see the other. Neither is authoritative
> over the other; the source code is authoritative over both.
>
> `AGENTS.md` is the longer file and goes deeper on several areas (see "Where AGENTS.md goes
> deeper" at the end of this file). It is *not* auto-loaded for you — read it directly when
> you need that detail.

## What this is

BoAt is a deterministic automotive simulation and testing platform (SIL/HIL/CI). Its core is a **tick-based simulation gateway** (`boat_gateway`, C++20) that bridges virtual and physical CAN/Ethernet networks, exposes a **gRPC API**, and is driven by a **Python SDK (`boat-py`) and CLI (`boat-cli`)**. Node/transport logic is loaded as **C-ABI `.so` plugins**.

**Platforms: the gateway is Linux-only; the clients are OS-agnostic.** The gateway host
(`boat_gateway`, its plugins, `ui/launcher_agent.py`, `ui/launcher.py`, `boat test run` when
it starts its own gateway, the `start_*/stop_*.sh` scripts) needs Linux — SocketCAN/vcan,
`AF_PACKET`, `timerfd`, `dlopen` — and no Windows/macOS port is planned;
`boat-platform/CMakeLists.txt` fails at configure time on any other OS. The SDK, `boat` CLI
against a remote gateway, `admin_gui/`, the other web UIs/tools and the node scripts are pure
Python with no OS-specific paths (CI only exercises Linux). Canonical statement:
`boat-platform/README.md#supported-platforms`. Don't add Windows-port scaffolding or docs that
imply one.

The bulk of the code lives under `boat-platform/`. `admin_gui/` (PySide6 desktop client) and `ui/` + `tools/` (FastAPI web services) sit at the repo root. `boat-platform/docs/architecture/system-architecture.md` covers the architecture in depth.

> **Project status is stated in one place: [`README.md`](README.md).** Neither this file nor
> its sibling carries a status or stability line — three copies of that statement had already
> drifted into three different promises, which is the thing the dual-file rule exists to
> prevent. The README is the single source; `CHANGELOG.md` records what changed and
> [`boat-platform/project-plan.md`](boat-platform/project-plan.md) says which requirements are
> unmet.

## License

The project is **Apache-2.0** (`LICENSE`, `NOTICE`, `THIRD_PARTY_NOTICES.md` at the repo root).
Community and release files sit beside them: `CONTRIBUTING.md` (build, test, and the house rules
-- including the CLAUDE.md/AGENTS.md dual-file rule, the determinism constraints, and the RFC
process for breaking changes),
`SECURITY.md` (reporting, plus an honest account of the permissive defaults: unauthenticated
gRPC, arbitrary `.so` loading, replay writing to physical buses), `CODE_OF_CONDUCT.md`,
`CHANGELOG.md` (Keep a Changelog; breaking changes marked), and `.github/ISSUE_TEMPLATE/` +
`PULL_REQUEST_TEMPLATE.md`. **If you change a fact these state, update them too** -- the PR
template's checklist is where contributors are reminded of the dual-file rule.

- **New source files get a two-line SPDX header** matching the surrounding files — the
  comment prefix follows the language (`//`, `#`, `--`):
  ```
  // Copyright 2026 Alexander Günther
  // SPDX-License-Identifier: Apache-2.0
  ```
  It goes *after* any `#!` shebang. Do not paste the full Apache boilerplate; the short
  form is what the rest of the tree uses.
- **Generated files are deliberately header-less** — the protoc stubs under
  `sdk/python/boat/stubs/boat/v1/` and `tools/wireshark/boat_pdu_db.lua`. Their generators
  would overwrite a header on the next run. Don't "fix" them.
- **Nothing third-party is vendored into this tree.** C++ deps come in via CMake
  `FetchContent` at build time; Python deps via pip. If you add a dependency, add it to
  `THIRD_PARTY_NOTICES.md` too.
- `tools/dbc/` fetches comma.ai's opendbc DBCs **on demand** (`tools/dbc/fetch_opendbc.sh`,
  download-only) into a gitignored directory. Converting one to BoAt's PDU-database JSON is
  a separate manual step — see `tools/dbc/README.md`. Don't commit fetched or derived files.

## Architecture (ABI v9) — cross-cutting invariants

These are on `master`. Read them before editing frame/plugin/replay code — they are
cross-cutting invariants, not local details. If something you read elsewhere assumes
`BoatCanFrame`/`BoatEthFrame`, a core-resident PduRouter, or `boat can`/`boat eth` as
CLI commands, it is pre-v8 and no longer correct.

1. **Unified frame type.** There is one `BoatFrame` (ABI, `sdk/cpp/include/boat/frame.h`) and one internal `core::Frame` (`src/core/`) covering **all** bus types: `can`, `canfd`, `eth`, `tcp`, `pdu`. The old separate `BoatCanFrame` / `BoatEthFrame` types and their typedefs are **deleted**. Conversions cross the ABI boundary via `core::Frame::ToAbi()` / `ProtoToCoreFrame()`. The wire/trace representation is the `boat.v1.Frame` protobuf.

2. **Plugin ABI v9** (`sdk/cpp/include/boat/plugin.h`, `BOAT_PLUGIN_ABI_VERSION = 9`). Any plugin reporting a different version is **rejected at load with a clear error** — there are no fallbacks, so a v8 build must be recompiled. The vtable has 10 fields: `initialize`, `on_tick`, `shutdown`, `set_publisher`, `set_bus_publisher`, `set_pdu_publisher`, `on_frame`, `set_frame_publisher`, `declared_buses`, `set_time_source`. `on_frame` may run concurrently with `on_tick` and from multiple bus RX threads; plugin state must be synchronized by the plugin. New plugins should implement `on_frame` (receive) + `set_frame_publisher` (send) + `declared_buses` (which bus types it handles). **v9 added `set_time_source`**: the host hands the plugin a `BoatNowNsFn` returning monotonic nanoseconds on *its* clock (real for the gateway, which always passes `kRealTime`; library callers can opt into `virtual` via `BOAT_TIME_SOURCE=virtual`). A plugin that needs time must read it there rather than calling `steady_clock::now()` — reading a system clock reintroduces the nondeterminism the tick authority removes, and three separate components have already got elapsed-time inference wrong on their own.

3. **Core owns transport; plugins own conversations.** The gateway is a thin dispatcher. The **single `FrameSink`** (`src/gateway/grpc_gateway/frame_sink.{h,cpp}`) is the *only* path a frame reaches a bus — it routes by `bus_type` to `CanBusRegistry` / `EthernetBusRegistry`. Inbound frames go through `PluginManager::DispatchFrame()`, which calls `on_frame` **only on plugins whose `declared_buses` include that bus type** (pre-filtered at load — no O(N) fan-out). Plugins publish outbound frames back through a `frame_publish_fn` (wired to the `FrameSink`). Two `PluginManager` instances exist — a simulation-scoped one and an always-on node manager — but they no longer have separate tick domains: both are ordered phases of the single `TickAuthority` (`node_plugins` → `sim_plugins` → `replay`), so the split is purely about **lifetime**, not timing. The rule: **stateless transport (CAN/Ethernet frames on/off the wire) is core; stateful conversations (TCP, ISO-TP, PDU routing, SOME/IP) are plugins.**

4. **Plugin lifetime is pinned, not assumed.** `Unload()` is reachable from gRPC and can race the tick thread. `TickAll`/`DispatchFrame` must release the mutex before calling into a `.so` (plugins call back into the host), so they **pin** `PluginManager::busy_count_` atomically with their snapshot; `Unload()` erases from both maps, then waits for the count to drain before `destroy_fn` + `dlclose`. This is what makes plugin.h's *"Host guarantees no concurrent callbacks after return"* true. From anything reachable off a gRPC handler use `AcquireService<T>()` (returns a pinning `ServiceRef<T>`), **not** bare `FindService()`. Keep refs short-lived — one held across a streaming RPC blocks `Unload` for the life of the stream, trading the use-after-free for a hang; the streaming RPCs store iface *names* and re-acquire per use instead.

5. **PduRouter is a plugin.** It lives in `src/plugins/pdu_router/` (`pdu_router.so`) and is loaded like any other plugin — it is *not* auto-loaded into the gateway core. PDU routing, transmission engine, groups, and deadline monitoring live there. gRPC PDU calls are **delegated** to the plugin. Deadline monitoring runs in host-elapsed milliseconds (the v9 clock), never a frame wall-clock timestamp; self-sent echoes do not refresh deadlines, and per-PDU miss counts surface as `pdu.<id>.deadline_timeouts` through `IPduRouter::DeadlineTimeoutCounts()`/`MetricsService`. The five built-in plugins are `pdu_router`, `can_tp`, `someip`, `tcp`, `probe`.

6. **`FrameService` gRPC + `boat frame` CLI.** A unified `FrameService` provides send/subscribe for **all** bus types. `boat frame send` / `boat frame subscribe` / `boat frame list-ifaces` are the CLI verbs. The old `boat can` / `boat eth` Typer commands are **removed outright** — not deprecated wrappers, gone (there is no `can.py`/`eth.py` in `boat_cli/`). There is no CLI hardware-detection command either; use `ip -d link show type can`. The per-bus `CanService` / `EthernetService` are **deleted** too — their send, subscribe and interface-listing RPCs all live on `FrameService` now (`FrameService.ListInterfaces` replaced `CanService.ListBuses` + `EthernetService.ListInterfaces`), and the deprecated `CanNode` / `EthernetNode` SDK classes went with them. `proto/boat/v1/` holds the protobuf files declaring the gRPC services; the counts and the per-service table are generated into `boat-platform/docs/api/protobuf-definitions.md` (`tools/gen_proto_docs.py`, checked by CI).

7. **Plugin config is data-driven.** Plugins take JSON config appended to their path as a query string: `plugin.so?{"iface":"vcan0"}`. `BOAT_NODE_PLUGINS` is split brace-aware, so commas inside a `{...}` config don't split the entry. TCP's old dedicated C API was removed — TCP is now a gateway-resident v9 plugin (`tcp.so?{"iface":"eth0"}`; keys in `src/plugins/tcp/tcp.schema.json`). **The TCP plugin is experimental:** it has a tested state machine, but nothing outside the unit tests can open a listener or a connection — no config key, gRPC service or exported C function does it, so it cannot be driven end to end yet. There is no `mode`/`listen_port` key. TCP's `iface` only tags frames published through `FrameSink`; its own AF_PACKET path is explicit `"standalone":true` and is never inferred from the publisher being null at `initialize()`.

8. **Replay pipeline.** Replay does not write to buses directly, and **owns no delivery thread, no clock and no storage writer**. `TickAuthority` (`src/hil/tick_authority.h`) runs ordered phases every tick — `node_plugins` then `replay` — and the replay phase calls `ReplayController::PumpDueRecords(tick)`. `DispatchRecord` calls `InsertBatch` on the configured `IEventStore`; the gateway wraps SQLite in `AsyncEventStore`, whose one worker batches records off the tick path. Its queue is bounded (default 16,384) and drops the oldest when full, matching the stream queues; `FlushEventStore()`/destruction drain accepted records, and drops/write errors are exposed as `event_store.dropped` / `event_store.write_errors`. Event IDs use the trace byte offset, making same-tick/same-CAN-ID records distinct and loop passes replace their own rows. Records come due on elapsed *ticks* scaled by `speed_multiplier`, never on a wall clock, which is what makes tick attribution reproducible relative to the session anchor: absolute ticks are `anchor + f(trace, speed, tick interval, loop delay)`, with the anchor depending on when `StartReplay` arrived. `ReplayEvent.authority_tick` / `SessionAnchorTick()` expose it; compare relative values, not absolute ticks. `ReplayController` (`src/replay/`) parses trace records into `core::Frame` and transmits each through the single `FrameSink` (`replay_controller.SetEventForwarder`). The registry's RX dispatch then delivers replayed frames to plugins' `on_frame`, so plugins still observe replayed traffic. There is **no FrameForwarder plugin** — that indirection (and the `can_io` direct-SocketCAN alternative) was removed; the core `FrameSink` is the one path to the wire. Interface/MAC targeting is a **replay-time** decision, not baked in at import, so one imported trace replays against different hardware without re-importing. Large trace uploads use client-streaming `ReplayService.ImportTraceDataStream` in 1 MiB chunks; the unary `ImportTraceData` remains for small callers and is still bounded by gRPC's 4 MiB default. The streaming server cap is 512 MiB.

9. **`FrameService.SendFrame` for non-wire buses.** Every producer — plugins, replay, and gRPC `FrameService.SendFrame` — transmits through the one `FrameSink`. TCP and PDU are not wire buses: a **TCP** send returns `UNIMPLEMENTED` (TCP is driven through the TCP plugin's connection API, not raw frame send); a **PDU** send is dispatched to the `pdu_router` plugin via `PluginManager::DispatchFrame`. Wire writes are truthful: `SendFrame` returns the driver result through `HilBridge`/both registries, skips the local echo on failure, and `FrameService` maps failure to `UNAVAILABLE` instead of `accepted=true`. CAN TX is bounded by `SO_SNDTIMEO` and never holds the registry mutex during `write()`; classic CAN >8, FD >64, Ethernet >1500 and FD+RTR are rejected rather than truncated. `CanFrame.flags` bit `0x20` is RTR; `PduRoute.can_flags` (proto field 13, CLI `--can-flags`) selects FD/extended/RTR for a PDU route.

10. **Determinism remains the hard invariant.** Two tests cover it. `boat_determinism_seed` runs the same seed twice and asserts **bit-identical** output — but it links only `boat_core`, so it pins the PRNG, not the product claim. `boat_determinism_replay` is the system-level one: it drives a trace through `ReplayController` → `FrameSink` → `CanBusRegistry` → driver twice and compares what reached the wire. Frame **content and ordering** are bit-identical and asserted hard. **Tick attribution** (which tick a replayed frame lands in) is asserted hard too, since both replay and the node plugins are now ordered phases of one `TickAuthority`: relative to the replay's session anchor it is 10/10 identical under 2× CPU oversubscription, the load that previously failed 0/6. Absolute ticks are anchor-dependent; compare `authority_tick - anchor`, not the raw numbers. Don't introduce unseeded randomness or nondeterministic ordering in core/scheduling/replay code, and don't give replay or a plugin its own clock — that is precisely the bug this design removes. The per-tick stream uses a SplitMix64 mix of `(seed, tick)`, not `seed ^ tick` (the latter made `(0,1)` and `(1,0)` collide); scenario JSON integers stay exact 64-bit values, not `double`. Wire builders use deterministic state: IPv4 identification is 0 (DF, no fragmentation), TCP ISNs come from the deterministic `isn_seed`/counter rather than `random_device`, and self-sent echoes preserve a producer-supplied timestamp with real time only as the zero-timestamp fallback.
11. **One live simulation session.** `SimulationService` is shaped like it hosts many, but the gateway hosts exactly one: `simulation_id` selects a stored scenario definition, and `state`/`tick` live in the single gateway-scoped `SimulationContext`. `StartSimulation` on a different id while one is RUNNING/PAUSED is refused (`FAILED_PRECONDITION`); `ListSimulations` rows all report the one session's state. All lifecycle RPCs (Create/Start/Pause/Step/Reset/Stop) are serialised by one lifecycle mutex. `StartSimulation` installs publisher callbacks, subscriptions and scenario plugins before transitioning to RUNNING; any setup failure rolls back to IDLE, so a failed plugin load cannot leave a RUNNING simulation with no scheduler. A PAUSED Start resumes without rebuilding. Scenario plugins subscribe through `SubscribeFrame`, preserving `iface`, `SELF_SENT` and IP metadata. `ResetSimulation` is a clean slate — `TickScheduler::Reset()` rewinds the clock and clears `DeterminismEngine`'s tick memory under `tick_mutex_`, the scenario's bus subscriptions and plugins are torn down, scheduled faults and queued events are dropped — and `CreateSimulation` rewinds the same way when no session is live, so a new definition reports tick 0. Resetting only one of clock/engine is what produced the `tick must be monotonically increasing` INTERNAL a long-lived gateway used to hit; the pair must stay together.

**Loopback prevention:** the registry send path is the **single site** that tags locally-sent frames — `BOAT_CAN_FLAG_SELF_SENT` (0x08) / `BOAT_ETH_FLAG_SELF_SENT` (0x01) — so plugins can tell their own echoes from wire RX in `on_frame`. Keep this tagging in the registry (not scattered across plugins) when touching frame flow.

## Build & test

C++ is CMake + Ninja via presets in `boat-platform/CMakePresets.json`. **Run from `boat-platform/`.**

```bash
# Configure + build (presets: debug, release, asan, tsan, coverage)
cmake --preset debug && cmake --build --preset debug

# Gateway binary:
build/debug/src/gateway/grpc_gateway/boat_gateway

# C++ tests (Catch2 via ctest) — a test preset exists per configure preset
ctest --preset debug                       # HIL tests Skipped unless BOAT_HIL_ENABLED=1
BOAT_HIL_ENABLED=1 BOAT_VCAN_IFACE=vcan0 ctest --preset debug   # includes the HIL tests
ctest --test-dir build/debug -R TestName --timeout 30 --output-on-failure   # single test
ctest --test-dir build/debug -N                                             # list tests
```

Every test preset sets `timeout` and **`noTestsAction: "error"`**. That last one matters:
plain `ctest -R <filter>` exits **0** when the filter matches nothing, which is how two CI
gates (`-R boat_hil_smoke`, `-R boat_determinism_seed`) passed for months while running zero
tests. `catch_discover_tests` registers Catch2 **test-case names**, not target names — so
filter on the case name ("Virtual CAN HIL smoke flow"), or on `-R HIL`, never on the binary.

Register tests with **`boat_discover_tests()`** (`cmake/BoAtTest.cmake`), not
`catch_discover_tests()` directly: it adds `SKIP_RETURN_CODE 4`, without which a Catch2
`SKIP()` is reported as a ctest *failure*.

Test-binary naming: `boat_unit_*`, `boat_integration_*`, `boat_hil_*`, `boat_determinism_{seed,replay}`. `src/tests/unit/test_frame.cpp` (`boat_unit_frame`) is a good reference for the unified frame model.

**Performance benchmarks** are `boat_benchmark` (`src/benchmarks/benchmark_main.cpp`), not ctest cases. It reports `FrameSink → CanBusRegistry → driver` throughput (synthetic or `--iface vcan0`) and real-time tick interval jitter as JSON; the measured baseline and its run-to-run/CPU-oversubscription caveats are in `boat-platform/docs/performance-baseline.md`.

**CI lives in `.github/workflows/` at the repository root**, not under `boat-platform/` —
GitHub only discovers workflows at the root, and these sat unread in `boat-platform/.github/`
for the project's whole history. The C++ project root is `boat-platform/`, so build jobs set
`working-directory: boat-platform` and the Docker jobs set `context: boat-platform`; the
Python job deliberately runs from the repo root because `ui/tests` lives there.

**Three different things are called "test" here** — be precise about which you mean:
`ctest`/`pytest` (tests of the codebase itself); `test/*.md` (the **manual**, hand-verified
release sign-off definitions — per-run verdicts live in `test/campaigns/*.yaml`, never
updated programmatically; see `tools/TEST_REPORT_HOWTO.md`. The readable reports
`test/campaigns/*.md`, the run list in `test/README.md` and the "Latest manual system test"
line in `README.md` are **generated** from that YAML by `tools/test_report.py publish` and
checked by CI's `doc-facts-in-sync` job: never hand-edit them, republish after a campaign
changes); and
`boat test run <manifest.json>` (an **automated** CI-style HIL suite runner: an
`EnvironmentConfig` + a `ManifestConfig` drive `TestSuiteRunner`, which spins up or connects
to a gateway, runs each test file as a subprocess, and writes JSON/JUnit/HTML reports —
`boat_cli/test.py`, `config/tests/{env,manifest}_*.json`).

**Relative paths inside a manifest or environment config resolve against that file's own
directory**, not the caller's working directory — `ManifestConfig.resolve()` /
`EnvironmentConfig.resolve_path()`, each falling back to the CWD so older project-root-relative
manifests still load. That is what makes `boat test run <manifest>` work from anywhere; it
used to only work from `boat-platform/`. A configured `gateway.binary` that cannot be found
now raises instead of silently not starting a gateway.

Python SDK + CLI:

```bash
pip install -e ./boat-platform/sdk/python[dev] && pip install -e ./boat-platform/cli
pytest boat-platform/sdk/python/tests boat-platform/cli/tests ui/tests tools/tests -v   # full suite
```

Toolchain: CMake **3.24+** (Ubuntu 22.04's 3.22 is too old), Ninja, g++/C++20, `libacl1-dev`, and a **Rust toolchain** (`cargo`) — build-time-only transitive dep of iceoryx2 (runtime SHM IPC for payloads >4KB).

## Running the gateway

Interfaces are inspected at startup: `vcan*` → `VirtualCanDriver`, others → `PhysicalCanDriver` (sysfs metadata). Plugins are passed via `BOAT_NODE_PLUGINS` (comma-separated `.so` paths, each optionally with `?{json}` config). CAN sockets request `SO_RCVBUF = $BOAT_CAN_RCVBUF` (default 4 MiB, `0` = kernel default; capped by `net.core.rmem_max`), receive error frames (`CAN_RAW_ERR_FILTER`) only to classify and count them, and publish bus health as `can.<iface>.*` metric points via `MetricsService` (drops, error frames, bus-off events, TEC/REC, state).

```bash
sudo modprobe vcan
sudo ip link add vcan0 type vcan && sudo ip link set vcan0 up

# Bare gateway (core FrameSink handles CAN/Eth) — gRPC on 0.0.0.0:50051
BOAT_CAN_INTERFACES=vcan0 ./build/debug/src/gateway/grpc_gateway/boat_gateway

# With PDU routing + transport plugins (note per-plugin JSON config)
BOAT_CAN_INTERFACES=vcan0 \
  BOAT_NODE_PLUGINS=./build/debug/src/plugins/pdu_router/pdu_router.so,./build/debug/src/plugins/can_tp/can_tp.so?{\"iface\":\"vcan0\"} \
  ./build/debug/src/gateway/grpc_gateway/boat_gateway
```

Key env vars (`src/gateway/grpc_gateway/main.cpp` is the authoritative list):

- `BOAT_CAN_INTERFACES` / `BOAT_ETH_INTERFACES` — interfaces to open. An Ethernet entry
  only touches the Linux link when written `raw:<ifname>` (`RawSocketEthernetDriver`,
  `AF_PACKET`) — **veth pairs included**. A bare `veth0` is `VirtualEthernetDriver`: UDP
  multicast (`239.255.0.N:5100N`, TTL 1, loopback off) where the name is only a label, so
  `tcpdump` on the peer sees nothing. `raw:` needs `CAP_NET_RAW`; grant it with
  `cmake --build --preset <preset> --target setcap` (opt-in, runs `sudo setcap` on the built
  binary) and rerun after **every rebuild** — file capabilities live on the inode. When it
  is missing, startup prints the exact `setcap` command for that binary and records a
  path-free warning in `EffectiveConfig`.
- `BOAT_NODE_PLUGINS` — plugins to load
- `BOAT_NODE_TICK_MS` / `BOAT_NODE_TICK_US` — tick = minimum cycle time (compiled-in default 1ms; `_US` overrides `_MS` when both are set)
- `BOAT_GRPC_PORT` — default 50051; set to run more than one gateway on a host. The gateway **refuses to start** if the port is taken rather than silently sharing it via gRPC's `SO_REUSEPORT`.
- `BOAT_TLS_CERT` + `BOAT_TLS_KEY` — opt-in TLS, PEM paths, **must be set together**; `BOAT_TLS_CLIENT_CA` additionally requires client certs (mTLS). The client side is configured by its own env vars, read by `TlsConfig.from_env()` in `sdk/python/boat/client.py`: `BOAT_TLS_CA` (PEM of the CA that signed the gateway's cert — setting it enables TLS), `BOAT_TLS=1` (TLS against the default root store instead), `BOAT_TLS_CLIENT_CERT` + `BOAT_TLS_CLIENT_KEY` (**together**, for an mTLS gateway), and `BOAT_TLS_SERVER_NAME` (expected cert name when reaching the gateway by an address it doesn't name). Every channel comes from the one `make_channel()` helper, so the SDK, the `boat` CLI, `trace_replay` and the test harness's readiness probe all pick this up identically. Misconfiguration raises `TlsConfigError` rather than silently falling back to plaintext.
- `BOAT_HIL_ENABLED=1` — HIL tests
- `BOAT_CONFIG_DUMP` — path to write the **effective config** JSON at startup (see below)
- `BOAT_TIME_SOURCE=realtime|virtual` — selects the `TickTimer` backend (`src/hil/pdu/tick_timer.cpp`). Unset, empty, or unrecognised values all yield real time; only the exact string `virtual` opts in, since a typo must never quietly stop a HIL bench pacing real hardware. **The gateway still passes `kRealTime` explicitly** — a bare gateway paces hardware, so going virtual is a deliberate deployment choice rather than an env default. Now that node plugins and replay share one `TickAuthority`, selecting `virtual` is meaningful (it advances the whole pipeline logically) rather than just spinning one loop.

## Python CLI / SDK

Subcommands (`cli/boat_cli/main.py`): `ai`, `sim`, `scenario`, `replay`, `plugin`, `can-tp`, `frame`, `pdu`, `db`, `fault`, `metrics`, `test`, `trace`, `config`.

```bash
boat sim create --scenario <id>|start|pause|step|state|stop|reset|list|watch   # `create`, not `init`
boat frame send --bus-type can --can-id 0x123 --iface vcan0 --data AABBCCDD   # unified send
boat frame subscribe --bus-types can                                          # unified subscribe
boat frame list-ifaces                      # list CAN + Ethernet interfaces the gateway sees
boat pdu route|group|enable-group|...       # delegated to the pdu_router plugin
boat can-tp configure|send                  # ISO-TP
boat plugin list                            # both PluginManagers, with a `scope` column
boat test run <manifest.json>               # automated HIL suite runner
boat replay import <trace> --trace-id ...   # convert+upload .asc/.blf/.pcap → boat.v1.Frame records
boat replay stream --trace <id> --speed accelerated --multiplier 2.0 --buses vcan0
boat trace replay <trace.asc> --buses vcan0 # direct, CAN-only, client-paced (no import)
boat trace score <trace.blf> [--triage-only] [--no-mask] # rate a trace's information value for RE (local, no gateway)
boat config show [-o effective-config.json]  # what the gateway actually resolved
```

**Effective configuration.** Gateway config is env vars resolved in `main()`,
and several knobs used to fall back *silently* — a typo'd `BOAT_NODE_TICK_US`
left you at the 1ms default with nothing on stderr. Resolution now happens once
into `EffectiveConfig` (`src/gateway/grpc_gateway/effective_config.{h,cpp}`),
which records the values used, which env var decided the tick, whether each
interface actually opened, each plugin's verbatim config and load result, and a
`warnings` list. It is written to `BOAT_CONFIG_DUMP` at startup and served by
`DebugService.GetEffectiveConfig` / `boat config show`, so a CI run can commit
its configuration next to the trace it produced. The document deliberately
carries **no timestamp or hostname** — two identically configured runs must emit
byte-identical JSON, or it cannot be diffed to prove they were configured the
same way. No JSON *parser* is involved in the config path (plugin config is
passed through verbatim and quoted, never re-parsed); `effective_config.cpp`
only emits. The tree does contain one hand-rolled JSON parser, in
`src/core/scenario/scenario_loader.cpp`, used solely to load scenario documents
-- don't take it as licence to parse config.

Programmatic: `from boat.client import BoAtClient` / `from boat.frame_node import FrameNode` (e.g. `node.send_can("vcan0", 0x123, b"...")`), plus `ScenarioNode`, `SimulationNode`, `DebugNode`, `FaultNode`, `MetricsNode` and `TraceNode` for the remaining service surfaces. `FrameNode` is **composed, not subclassed** — `subscribe(callback, bus_types=[...], iface_filter="")` takes a callback, and the callback receives a unified `boat.v1.Frame` whose metadata is under `.can` / `.eth` and whose bytes are `.payload`. Every `*Node` class and `BoAtClient` resolve their gateway address the same way: explicit `address=` > `BOAT_HOST` env var > `localhost:50051` — which is what keeps node scripts portable across gateways. The `boat` CLI's `--host` flag follows the same order, and exposes the same surfaces as `boat fault inject|list` and `boat metrics get|watch`. Faults are cleared by `sim create`/`reset`; inject after creating the simulation, and treat `fault list` as history.

Dispatch quirk: `python3 -m boat` routes `can|pdu|eth|db` to `boat/cmd.py` (one-shot, PDU-database-driven `can send`/`eth send` only — unrelated to the `boat` console script above, which has no `can`/`eth` subcommand), everything else to `boat/cli.py` (REPL).

**After editing any `.proto`, regenerate Python stubs**: `bash boat-platform/sdk/python/boat/stubs/generate_stubs.sh`. The generated stubs under `sdk/python/boat/stubs/boat/v1/` are committed and must stay in sync.

## Node scripts, web UI & desktop client

- **`boat-platform/nodes/`** — general-purpose node scripts (`cyclic_can_sender.py`, `can_request_responder.py`, `pdu_cyclic_publisher.py`, `can_tp_trigger_sender.py`). Each takes `--address` (default `None`, so `BOAT_HOST` decides) plus its own flags via a module-level `build_parser()`, which the tooling introspects to build UI fields. `boat-platform/demo/` holds scenario-specific demo nodes instead.
- **`ui/`** — 8 standalone `python3 ui/<name>.py` FastAPI services: launcher (8086), dashboard (8080), commander (8082), control_panel (8081), recorder (8083), debug (8084), system_dashboard (8081), launcher_agent (8090). `start_ui.sh` launches only **5** of them (launcher, dashboard, commander, control_panel, recorder); `stop_ui.sh` kills them.
- **`tools/`** — `pdu_editor.py` (8087), `trace_analyzer.py` (8088), `trace_editor.py` (8089), `eth_trace_analyzer.py` (8090) are services launched by `start_tools.sh`/`stop_tools.sh`; `dbc2boatjson.py` and `test_vw_mlb_replay.py` are plain scripts, not services.
- **`admin_gui/`** — PySide6 desktop client (at the **repo root**, not under `boat-platform/`) for one or more launcher agents; pages: Gateway, Nodes, Test Runs, Interfaces, Settings. `python3 admin_gui/main.py`; headless verification via `QT_QPA_PLATFORM=offscreen`.

Each web service resolves the SDK via `sys.path.insert(0, ...)` relative to its own script; `dashboard.py` additionally consumes the `MetricsService` stream for its live metrics panel. **Port collisions to know about:** `control_panel` and `system_dashboard` both default to 8081, and `launcher_agent` and `eth_trace_analyzer` both default to 8090 — each has a `BOAT_*_PORT` env override. Every `ui/`/`tools/` web service also binds `127.0.0.1` by default, with a `BOAT_*_BIND` override; a routable address is an explicit opt-in. PDU/trace editing endpoints are confined to their config/traces roots; `BOAT_CMD_PDU_DIRS` (separated like `PATH`) replaces the Commander's database folder.

`ui/launcher_agent.py` is the one service that is remote process execution rather than a
dashboard: it spawns gateway binaries and node scripts from caller-supplied paths. It binds
`127.0.0.1` by default; `BOAT_AGENT_BIND=0.0.0.0` is the explicit opt-in for federated
`admin_gui` use (`SECURITY.md`, issue #39). An empty `BOAT_AGENT_BIND` also means loopback.
Host/Origin checks block DNS-rebinding and cross-origin browser writes, and `external:<pid>`
stop only signals a positive pid whose `/proc/<pid>/comm` is `boat_gateway`. Stopped instance/node
definitions persist to `~/.boat/launcher_agent_state.json` (`BOAT_AGENT_STATE_FILE`); running
gateways are deliberately not persisted because discovery reports them as `external:<pid>`, and
`POST /api/instances/external:<pid>/adopt` promotes one to a tracked instance without restarting it.
Discovery reads `/proc/<pid>/environ`. With `cap_net_raw` on the binary that only works because
`MakeReadableForOwnUser()` in `main.cpp` drops the capability on the **main thread** after startup
(#136), so never open raw sockets or start threads from there after that call. An unreadable
gateway is listed with `grpc_port: null` and a `config_error`.

## Other conventions & gotchas

- **`vcan*` vs physical** driver selection is decided at gateway startup — new driver behavior usually belongs in `VirtualCanDriver` vs `PhysicalCanDriver`.
- **CAN frame format is explicit, never inferred from the ID's magnitude.** 29-bit format is `CanFrame.flags & 0x10` (`kCanFlagExtended` / `BOAT_CAN_FLAG_EXTENDED`): an extended `0x123` is a different frame from a standard `0x123`. The driver sets it from `CAN_EFF_FLAG` on RX and honours it on TX (`can_id > 0x7FF` remains a fallback only); import sets it from the file's IDE and export writes `CAN_EFF_FLAG` back.
- **Every gRPC stream is bounded.** All streaming RPCs use the heap-owned drop-oldest queue in `src/gateway/grpc_gateway/subscriber_queue.h` (cap `BOAT_STREAM_QUEUE_CAPACITY`, default 4096, recorded in `EffectiveConfig`); the metrics stream conflates latest-value-per-name instead. Overflow is cumulative and visible as `grpc.<stream>.dropped` via `MetricsService` (zeros included) plus a rate-limited stderr line; `SignalRouter`'s upstream ring drops the newest event and reports `signal_router.dropped`, and `EventBus` drops events for unsubscribed types at publish time, caps its queue at 4096 with drop-oldest, and reports `event_bus.dropped` — details in AGENTS.md § gRPC streaming backpressure. Never block a producer callback to apply backpressure: those run on bus-dispatch threads.
- **Event-store writes are async and bounded.** The gateway wraps `SqliteEventStore` in `AsyncEventStore` (`src/store/event_store/`); `InsertBatch` enqueues, one worker batches into SQLite, and the queue drops the oldest record when full. Default cap is 16,384 (`BOAT_EVENT_STORE_QUEUE_CAPACITY`, recorded in `EffectiveConfig`); `Query()` flushes first, and `Flush()`/destruction drain accepted records. Drops/write errors surface as `event_store.dropped` / `event_store.write_errors`. See AGENTS.md § Effective configuration and `docs/database/database-design.md`.
- **Plugin crash attribution, not containment (#19).** `src/core/plugin/crash_attribution.{h,cpp}`. The gateway's `main()` (and only it — library code never takes over signal dispositions) installs a fatal-signal handler that names the crashing plugin on stderr (`[Gateway] FATAL: plugin '<so>' (key '<key>') via=pc|stack|callback`), then chains to the previous disposition so the process still dies by the original signal. A crash still takes the gateway down. Two rules when touching `PluginManager`: **every host → plugin call must sit inside a `crash::ActiveCallbackScope`** (that marker is what attributes `abort()`, exceptions, and host-code faults inside a callback); and a handle's `crash_slot` is freed in `DestroyHandle`, after `destroy_fn` and before `dlclose`, so it follows the existing lifetime rules. Tests: `boat_unit_plugin_crash_attribution`, and `boat_integration_plugin_crash`, which spawns `boat_crash_host` / `boat_gateway` with the test-only `crash_plugin.so` fixture and expects them to die.
- **Gateway shutdown (#133).** SIGINT/SIGTERM first stops the tick authority and the simulation scheduler, so nothing periodic reaches the bus any more; then running RPCs get 2 s (`kShutdownGrace` in `main.cpp`) before gRPC cancels them, and only then are registries and plugins torn down. Keep the total below the 5 s after which the Launcher and the test harness send SIGKILL. A second Ctrl+C exits at once. The streaming CLI commands read through `boat_cli/stream.py`, which reconnects for `--reconnect-timeout` seconds (default 60) after a lost connection, but not if the gateway was never reachable.
- **Scenarios live only in `boat_config.db`** (gateway CWD), read by both `ScenarioService` and `SimulationService`. Don't add an in-memory copy: that is how a deleted scenario could still be simulated (#123).
- **`ScenarioDef.seed` is the run's seed** — applied with `DeterminismEngine::SetSeed()` at `StartSimulation`, restored on `ResetSimulation`, so a reset run replays identically (issue #53).
- `add_boat_plugin()` (`cmake/BoAtPlugin.cmake`) is the macro for registering a new plugin target; it also copies an optional `<name>.schema.json` config sidecar next to the `.so`, which `admin_gui` reads to build per-key config fields. `BoAtProto.cmake` wraps protobuf generation.
- **Patched deps are fetched via `boat_populate()`** in `boat-platform/CMakeLists.txt` (fully-specified `FetchContent_Populate`, not the CMP0169-deprecated single-arg form; download details live in the call). `spdlog`/`protobuf`/`tomlplusplus` use `FetchContent_MakeAvailable`. Never reintroduce a bare `FetchContent_Populate(<name>)`.
- **Shipped binaries (TGZ/DEB/RPM + container image) come only from `.github/workflows/portable-build.yml`**: native amd64 and arm64 builds inside `boat-platform/Dockerfile.build` (AlmaLinux 8, glibc 2.28), checked by `packaging/check-portable-binary.sh` (ELF arch, glibc/libstdc++ baseline, allowed libs) and started on ten distro images. `Dockerfile.runtime` COPYs `dist/<TARGETARCH>/boat_gateway` — it used to COPY one x86 binary into both platforms (issue #51). On glibc < 2.34 `pthread`/`dl`/`rt` are separate libraries, so link `Threads::Threads` / `${CMAKE_DL_LIBS}` explicitly; and fetched deps' install rules (`protobuf_INSTALL`, `ABSL_ENABLE_INSTALL`, `utf8_range_ENABLE_INSTALL`) stay OFF or they leak into the packages. AGENTS.md has the detail.
- Coverage: `gcovr --root . --exclude build/ --xml coverage.xml`. Packaging: `cpack -G "TGZ;DEB;RPM"`. Docker: images are tagged `ghcr.io/<owner>/<repo>` lowercased, derived from `github.repository` in CI -- so `ghcr.io/alextech-stack/boat:*` for this repo. It was hardcoded to `ghcr.io/boat-platform/...`, a namespace the repo does not live in, which GHCR would have denied on the first tag push.
- System-test structure/conventions: `test/Structure.md`. Per-feature manual runbooks: `boat-platform/docs/testing/`. LLM cost-control guidance: `boat-platform/docs/ai/llm-cost-control.md`.
- Open issues and incident write-ups live in `backlog/*.md` — worth grepping before assuming a rough edge is unknown.

## AUTOSAR spec reference

Specs live under `spec/` (symlinked, **gitignored** — populate per machine): `spec/latest/` (PDFs), `spec/text/` (flat UTF-8), `spec/search.db` (SQLite FTS5), `spec/GUIDE.md`. Query `search.db` (FTS5 `docs MATCH`) to find the right document, then `grep` the matching `spec/text/*.txt`. Open gap analyses are in `backlog/`.

## Specialized subagents

`.opencode/agents/*.md` define 15 domain-scoped subagents (cpp-build-test, hil-testing, plugin-sdk, pdu-database, proto-codegen, py-sdk-cli, storage-layer, trace-analysis, web-ui, devops-ci, spec-reference, ai-codegen, boat-test-engineer, docs-arch, e2e-integration) — a useful map of how the codebase is partitioned by responsibility.

## Where AGENTS.md goes deeper

`AGENTS.md` is ~6× this file. Nothing in it contradicts what's above — it just carries
operational detail this file summarizes in a line or two. Read the relevant section there
(it is not auto-loaded) before doing real work in these areas:

| Topic | AGENTS.md section | Why you'd want it |
|---|---|---|
| Admin GUI internals | `## Admin GUI (PySide6 client)` (~208 lines) | Per-page behavior, dialog wiring, the dark-theme conventions, session save/load format, and several real hardware bugs found + fixed |
| CanTp / ISO-TP | `### CanTp — CAN Transport Protocol` (~134 lines) | N_Bs/N_Cr watchdog semantics, addressing modes, CAN FD padding, multi-instance `--iface` rules, and the PDU-bus echo-loop hazard |
| Launcher Agent REST API | `## Launcher Agent` (~91 lines) | Full endpoint list, `external:<pid>` discovery of unmanaged gateways, node registry, `PYTHONUNBUFFERED` gotcha |
| PDU groups & schedules | `### I-PDU Groups`, `### Transmission Schedules` (~71 lines) | Every `boat pdu route` flag, the three send types, and the three ways to stop a cyclic send; `send()` on a scheduled route only updates the payload (the schedule decides wire timing), and a cyclic route emits nothing until its first payload |
| Probe plugin | `### Probe Plugin` (~33 lines) | Config keys and what each conformance check proves — also the canonical minimal v9 plugin example |
| Replay internals | `## Replay System` + subsections | Trace record layout, the full import/stream flag surface, the sink dataflow diagram |
| Test-runner detail | `## Test` | The three-meanings-of-"test" distinction in full, plus `backlog/test_runner_backlog.md` context |

If you change a fact in one of those sections, change it here too — and vice versa.
