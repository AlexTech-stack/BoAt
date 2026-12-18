# Security Policy

## Reporting a vulnerability

Please **don't open a public issue** for a vulnerability.

Use GitHub's private vulnerability reporting (the **Security** tab → *Report a vulnerability*),
or email **alexander.guenther@tuta.io**. Include what you did, what you expected, what happened,
and the commit you were on. A proof-of-concept helps but isn't required.

This is a small project with a single maintainer, so please don't expect same-day replies. You
should get an acknowledgement within a week. If a report is valid, you'll be told what the fix
is and when it lands, and credited in the release notes unless you'd rather not be.

## Supported versions

BoAt is **pre-1.0** and only the latest `master` is supported. There are no backported security
fixes to older tags. If you are running BoAt anywhere that matters, track `master` or a recent
tag and read [CHANGELOG.md](CHANGELOG.md).

## What BoAt is, before you deploy it

This matters more than usual here, because BoAt's job is to put traffic on real vehicle buses.
Several of its defaults are deliberately permissive — appropriate for a lab bench, not for an
untrusted network. None of the following is a vulnerability; they are the design, and you should
know them.

**The gRPC API is unauthenticated, and plaintext unless you enable TLS.** Anything that can
reach the port can send frames, load plugins, start replays and read every bus. There is no
authentication layer at all — TLS gives you transport security and, with `BOAT_TLS_CLIENT_CA`,
client-certificate *authentication of the channel*, but there are no users, roles or
permissions. Enable TLS with `BOAT_TLS_CERT` + `BOAT_TLS_KEY` (and `BOAT_TLS_CLIENT_CA` for
mTLS), and bind the gateway where only trusted clients can reach it. The gateway warns on
startup when TLS is unconfigured; that warning is the whole protection.

**The gateway loads arbitrary native code.** `BOAT_NODE_PLUGINS` and the plugin gRPC service
`dlopen()` whatever `.so` path they are given, which then runs in-process with the gateway's
full privileges. A plugin path is as trusted as the gateway binary itself. Don't accept plugin
paths from anywhere you wouldn't accept a shell command. A crashing plugin takes the whole
gateway down with it. The gateway's fatal-signal handler names the plugin responsible before
dying, but that is cooperative diagnostics, not isolation: in-process code can replace the
handler or forge what it reports.

**Replay and frame-send write to real hardware.** If the gateway has a physical CAN interface
open, `FrameService.SendFrame` and the replay pipeline put frames on that wire. On a bench
wired to an ECU — or a vehicle — that is a physical actuation path. Virtual (`vcan*`)
interfaces are the safe default; physical ones are chosen explicitly via
`BOAT_CAN_INTERFACES`.

**Physical Ethernet injection needs elevated capability.** Raw L2 frames require
`CAP_NET_RAW` (`sudo setcap cap_net_raw+ep <gateway binary>`). Prefer that over running the
gateway as root. Whoever can run such a binary can use the capability, because the gateway
loads any plugin it is given. Normally the kernel also hides such a process from its own user;
the gateway lifts that after startup (it drops the capability on its main thread and sets
`PR_SET_DUMPABLE`), so that the Launcher Agent can read its configuration. As a side effect,
core dumps are possible again.

**The web UIs and tools under `ui/` and `tools/` have no authentication either**, and some
accept paths and shell out. They are development tools meant for `localhost`, and now bind
`127.0.0.1` by default. Each has a `BOAT_*_BIND` override; setting it to `0.0.0.0` or a
routable address is an explicit opt-in and belongs only on a trusted network. PDU/trace
editing endpoints are confined to their config/traces roots. Do not expose these services.

**`ui/launcher_agent.py` is remote process execution, not just a dashboard.** It starts,
stops and deletes `boat_gateway` instances on its host and runs node scripts. Its API can:
launch any executable path as a gateway (`gateway_bin`), run any Python file with arbitrary
arguments (`script_path`/`extra_args`), run `boat test run` manifests, make the gateway
`dlopen` an arbitrary `.so` (`node_plugins` → `BOAT_NODE_PLUGINS`), and reconfigure
interfaces through passwordless `sudo ip`. Anyone who can reach its port can run code on
that machine.

It binds `127.0.0.1` by default — an empty or whitespace-only `BOAT_AGENT_BIND` also means
loopback; `BOAT_AGENT_BIND` (e.g. `0.0.0.0`) is an explicit opt-in for a federated
`admin_gui` setup, and belongs only on a trusted network. The API has no authentication or
TLS, by decision (issue #39). It does reject requests whose `Host` header is not an IP
literal, an accepted local name or `BOAT_AGENT_ALLOWED_HOSTS`, and it rejects browser-origin
(non-loopback `Origin`) mutating requests, which blocks DNS-rebinding and CSRF from a web
page. Those checks do not stop a local process or a direct network client. This is the one
service whose exposure is qualitatively different from the others.

## In scope

Reports are most useful where BoAt fails to hold a boundary it claims to hold:

- Memory-safety bugs reachable from gRPC input, a trace file, or a PDU database — the C++
  parsers for trace records, CAN/Ethernet frames and scenario JSON are the interesting surface.
- A TLS or mTLS configuration that is silently weaker than requested. `TlsConfig` is meant to
  raise `TlsConfigError` rather than fall back to plaintext; a path that degrades quietly is a
  bug.
- Path traversal or injection in the trace/report/database handling, or in `ui/`/`tools/`
  endpoints beyond their intended "it runs shell commands on purpose" surface.
- A crash or hang reachable from a malformed input file — BoAt is used in CI, so a trace that
  wedges the gateway is worth reporting.
- Anything that lets a plugin escape the lifetime guarantees in `plugin.h` (use-after-free
  around `Unload()` racing the tick thread, for instance).

## Out of scope

- The permissive defaults described above, reported as if they were bugs.
- Denial of service through resource exhaustion by an *authorised* client. The API is
  unauthenticated by design; if you can reach it you can already do worse.
- Vulnerabilities in third-party dependencies with no BoAt-specific exploit path — report those
  upstream (see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)).
- Findings against `test/`, `demo/` or example configurations.
