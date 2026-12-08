# System-test fixtures

Inputs the manual system tests in [`../`](../) refer to: CAN recordings,
Ethernet captures, mixed pcapng/trace files, PDU databases, DBCs, scenarios,
and the test-only plugins/scripts they need.

Everything here is synthetic and deterministic; nothing is a captured
production trace. [`make_fixtures.py`](make_fixtures.py) generates the traces and
captures. The PDU database, the DBC, the scenarios and the scripts are written by
hand and committed.

`manifest.json` is the machine-readable list: per-file frame counts and the
`TC_` ids that use it. `tools/tests/test_fixtures.py` checks that it matches the
test cases.

## Create the files

```bash
# create everything, then report what is still missing
python3 test/fixtures/make_fixtures.py

# only report what is missing or was changed by a test
python3 test/fixtures/make_fixtures.py --check

# after a campaign: remove everything that is not committed
python3 test/fixtures/make_fixtures.py --clean
```

Requires `python-can` (already a CLI/SDK dependency) and `openssl`. The pcapng and
`.trace` writers come from `boat-platform/sdk/python`.

## Working copies

The Commander, the Launcher and the PDU Editor only open files in
`boat-platform/config/`; the Trace Editor only those in `traces/` and `/tmp`. That
limit is intentional (#96). The script therefore puts copies where the tools look:

| Working copy | Copy of |
|---|---|
| `traces/systemtest_analysis.blf` | `can/analysis.blf` |
| `traces/systemtest_recording.blf` | `can/recording.blf` |
| `traces/systemtest_edited.trace` | `mixed/edited.trace` |
| `boat-platform/config/systemtest_pdu_db_mixed_signals.json` | `pdu_db/pdu_db_mixed_signals.json` |

Saving in a tool only changes the copy, and the next run of the script resets it. Both
places are gitignored. `--clean` removes **every** file there whose name starts with
`systemtest_`, including what the tests create, so use that prefix only for test files.

## Layout

| Path | What it is |
|---|---|
| `can/recording.blf` | 432 frames, 4 channels, ~10 s; channel 4 carries `0x040`/`0x0C0`; one 29-bit and one CAN-FD frame |
| `can/recording_short.blf` | 20 frames, ~1 s (loop test) |
| `can/analysis.blf` | 906 frames with known contents for the Trace Analyzer: relayed ID, 4-bit and 8-bit counter, E2E profile 1 CRC, two signals, one event-driven ID |
| `can/small.asc` | 47 frames (TC_Replay_024 trace-id validation) |
| `can/big.asc` | 200,000 frames, 12.8 MB, not committed (TC_Replay_023/025) |
| `eth/capture.pcap` | IPv4 UDP only, two conversations, ports incl. 30490 (global rewrite / ip-map tests) |
| `eth/capture_rich.pcap` | IPv4+IPv6, UDP/TCP/ICMPv6, VLAN, DoIP, SOME/IP, AUTOSAR PDU-mux, IPv6 extension header |
| `eth/capture_autosar.pcap` | 103 IPv6 packets with AUTOSAR PDUs: two cyclic, one event-driven, one routed to a second multicast group |
| `eth/eth_inject.pcap` | one frame for external injection |
| `eth/notes.txt` | not a trace (unsupported-suffix error case) |
| `mixed/mixed.pcapng` | 20 CAN + 10 Ethernet records, one timeline |
| `mixed/corrupt.pcapng` | `mixed.pcapng` truncated by 3 bytes |
| `mixed/edited.trace` | 3 CAN + 2 Ethernet + 1 TCP + 1 PDU native records |
| `pdu_db/pdu_db_mixed_signals.json` | one message with scaled Intel and Motorola signals (one crosses a byte boundary) and two mux pages |
| `dbc/sample.dbc` | Intel + Motorola, mux, `VAL_`, `CM_`, `GenMsgCycleTime`, scaled min/max |
| `scenarios/` | `example_b.json`, `scenario_traffic.json`, and the two invalid scenarios |
| `scripts/determinism_probe.py` | seeded signal-event determinism probe |
| `scripts/can_burst.py` | tight 1000-frame CAN burst via `FrameNode` (TC_CAN_010) |
| `eth/send_raw_frame.py` | no-scapy raw Ethernet sender |
| `tls/gen_tls_certs.sh` | generates the throwaway CA / gateway / client certs |

## Test-only plugins

The scenarios and some cases reference plugins that must be **built** first
(they are not shipped plugins):

```bash
cd boat-platform
cmake --preset debug && cmake --build --preset debug
# -> build/debug/src/tests/traffic_plugin.so
# -> build/debug/src/tests/frame_meta_plugin.so
# -> build/debug/src/tests/stale_abi_plugin.so
```

`scenarios/scenario_traffic.json` references
`build/debug/src/tests/traffic_plugin.so` **relative to the gateway's working
directory**. Start the gateway from `boat-platform/` (as the other test steps
do), or edit that path for your build preset.

When passing plugin config on the command line, **single-quote the whole
`BOAT_NODE_PLUGINS` value** so the shell does not strip the JSON quotes:

```bash
BOAT_NODE_PLUGINS='build/debug/src/tests/frame_meta_plugin.so?{"out":"/tmp/can_meta.log","buses":"can"}'
```

Without the quotes the shell removes `"`, the plugin receives
`{out:/tmp/...,buses:can}`, and `initialize()` fails.

- `traffic_plugin` publishes one CAN frame every `period_ticks` (config:
  `iface`, `can_id`, `period_ticks`, `payload`, `bus_type`).
- `frame_meta_plugin` logs the iface/flags/can_id of every frame it sees;
  `"buses"` selects what it declares (`"can"`, `"eth"`, or both). Setting
  `publish_id`/`publish_period_ticks` also makes it send a CAN frame on a
  schedule, so TC_CAN_006 can observe its own SELF_SENT echo.
- `stale_abi_plugin` reports `BOAT_PLUGIN_ABI_VERSION - 1`.

## TLS

Certificates expire after 2 days, so they are generated and gitignored, not
committed. `make_fixtures.py` calls `tls/gen_tls_certs.sh` when they are missing or
about to expire; the result is `test/fixtures/tls/{ca,gw,cl}.pem` and `.key`.

## Intentional gaps

`TC_PDU_010` covers E2E **metadata** only: the platform does not compute a
per-frame rolling counter or CRC. See
[`backlog/pdu_e2e.md`](../../backlog/pdu_e2e.md).
