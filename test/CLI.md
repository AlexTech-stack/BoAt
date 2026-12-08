# TestSet: CLI

System-level tests for CLI-wide behavior: global flags, output modes, help,
dispatch, and failure behavior. Command-specific functionality is tested in the
feature TestSets ([CAN], [Replay], [PDU], ...); a case here focuses on the CLI
surface itself.

Common precondition: CLI installed (`pip install -e ./boat-platform/sdk/python[dev]
&& pip install -e ./boat-platform/cli`).

---

### TC_CLI_001_help_all_subcommands

**TestSets:** [CLI]

**Preconditions:**
- Common preconditions of this TestSet (see top of file)

**TestSteps:**
1. `boat --help`
2. `boat <sub> --help` for every listed subcommand (sim, scenario, replay, frame,
   can-tp, pdu, plugin, db, trace, test, ai)

**Expected:**
- Every subcommand documents its options; help text matches actual accepted flags
  (spot-check: `boat trace start --format` lists asc | blf | pcap | pcapng)

---

### TC_CLI_002_host_flag

**TestSets:** [CLI]

**Preconditions:**
- One gateway, on port 50099: start it with `BOAT_GRPC_PORT=50099`

**TestSteps:**
1. `boat --host localhost:50099 frame list-ifaces`
2. `boat frame list-ifaces`

**Expected:**
- Step 1: the interface table
- Step 2: `RPC error [UNAVAILABLE]`, because nothing listens on the default port 50051

---

### TC_CLI_003_json_mode

**TestSets:** [CLI]

**Preconditions:**
- Gateway running; some routes/interfaces configured

**TestSteps:**
1. `boat --json frame list-ifaces | jq .`
2. `boat --json pdu list-routes | jq '.[] | select(.transport == "CAN")'`

**Expected:**
- Output is a valid JSON array (jq parses it); content matches the table output of
  the same command without `--json`

---

### TC_CLI_004_gateway_unreachable_error

**TestSets:** [CLI], [Error]

**Preconditions:**
- No gateway running

**TestSteps:**
1. `boat sim list`
2. `boat frame send --bus-type can --can-id 0x1 --iface vcan0 --data 00`

**Expected:**
- Clean, non-traceback error messages indicating the gateway is unreachable
  (gRPC UNAVAILABLE), with non-zero exit codes

---

### TC_CLI_005_invalid_argument_handling

**TestSets:** [CLI], [Error]

**Preconditions:**
- Common preconditions of this TestSet (see top of file)

**TestSteps:**
1. `boat frame send --bus-type can --can-id notahex --iface vcan0 --data 00`
2. `boat frame send --bus-type can --can-id 0x123 --iface vcan0 --data GGHH`
3. `boat trace replay missing_file.blf --buses vcan0`

**Expected:**
- Each rejects with a specific message (invalid CAN id / invalid hex data / file not
  found) and non-zero exit code; nothing is sent

---

### TC_CLI_006_system_test_runner

**TestSets:** [CLI]

**Preconditions:**
- A CAN adapter with `can0` and `can1` connected to each other, both up at 500 kbit/s
- Recorder running (`python3 ui/recorder.py`): without `--recorder-url` no trace is recorded

**TestSteps:**
1. `boat test list-environments -p boat-platform/config/tests`
2. `boat test run boat-platform/config/tests/manifest_can_loopback.json --trace-format pcapng --recorder-url http://localhost:8083`

**Expected:**
- Step 1: four environments, among them `can-loopback-routing`
- Step 2: the runner starts its own gateway and prints `Results: 1/1 passed`. The report
  (`report.html`, `.json`, `.junit.xml`) is in a new folder below `reports/`, the `.pcapng` with 100
  frames each from `can0` and `can1` in `traces/`

---

### TC_CLI_007_ai_assistants

**TestSets:** [CLI], [AI]

**Preconditions:**
- AI backend reachable (`boat ai config set --endpoint http://localhost:11434/v1 --model <m>`)

**TestSteps:**
1. `boat ai cli --query "How do I subscribe to CAN frames?"`
2. `boat ai bus-setup --query "vcan0 with pdu_router"`

**Expected:**
- Each returns a plausible, relevant answer/config; with the backend down, a clean
  error (no traceback)

---

### TC_CLI_008_boat_host_env_var

**TestSets:** [CLI]

**Preconditions:**
- Common preconditions of this TestSet (see top of file)

**TestSteps:**
1. `BOAT_HOST=192.168.9.9:50052 boat --help` and inspect the `--host` option's
   shown default
2. `BOAT_HOST=192.168.9.9:50052 boat --host explicit:1234 ...` against a
   reachable gateway at `explicit:1234`
3. In Python: `BoAtClient()`, `FrameNode()` with `BOAT_HOST` set and unset;
   inspect `BoAtClient().address` and `FrameNode().client.address` (`FrameNode`
   itself exposes no public `.address`)

**Expected:**
- Resolution order everywhere is: explicit `--host`/`address=` argument >
  `BOAT_HOST` env var > `localhost:50051`
- Step 1's `--help` shows `[default: 192.168.9.9:50052]`
- Step 2 talks to `explicit:1234`, not the `BOAT_HOST` value — explicit wins
- Step 3: `BoAtClient()`/`FrameNode()` resolve to `BOAT_HOST` when set, and to
  `localhost:50051` when unset
