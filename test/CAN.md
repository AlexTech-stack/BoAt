# TestSet: CAN

System-level tests for CAN / CAN FD frame transmission and reception through the
gateway, verified against the kernel's own view (`candump`/`cansend`).

Common precondition for all cases: gateway running with `BOAT_CAN_INTERFACES=vcan0`
(unless stated otherwise), CLI installed and connected.

---

### TC_CAN_001_send_frame_cli

**TestSets:** [CAN], [CLI]

**Preconditions:**
- `candump vcan0` running in a second shell

**TestSteps:**
1. `boat frame send --bus-type can --can-id 0x123 --iface vcan0 --data AABBCCDD`

**Expected:**
- CLI reports success
- `candump` shows exactly one frame: ID `123`, DLC 4, data `AA BB CC DD`

---

### TC_CAN_002_receive_frame_subscribe

**TestSets:** [CAN], [CLI]

**Preconditions:**
- `boat frame subscribe --bus-types can` running in a second shell

**TestSteps:**
1. Inject a frame from outside the gateway: `cansend vcan0 456#DEADBEEF`

**Expected:**
- The subscriber prints one line with the local time as `hh:mm:ss:ms`, for example
  `14:03:27:512  [CAN]       vcan0  0x456  dlc=4  DE AD BE EF` (#121)

---

### TC_CAN_003_send_canfd_frame

**TestSets:** [CAN], [CLI]

**Preconditions:**
- `candump vcan0` running

**TestSteps:**
1. `boat frame send --bus-type canfd --can-id 0x123 --iface vcan0 --data 00112233445566778899AABBCCDDEEFF`

**Expected:**
- `candump` shows a CAN FD frame (flags indicate FDF) with a 16-byte payload
- Bus type `canfd` implies the FD flag — no separate flag argument needed

---

### TC_CAN_004_canfd_length_rounding

**TestSets:** [CAN], [Error]

**Preconditions:**
- `candump vcan0` running

**TestSteps:**
1. Send a CAN FD frame with a payload of 13 bytes (not a valid ISO 11898-1 FD length):
   `boat frame send --bus-type canfd --can-id 0x123 --iface vcan0 --data 00112233445566778899AABBCC`

**Expected:**
- The frame is transmitted with the payload padded/rounded up to the next valid FD
  length (16), not rejected and not truncated

---

### TC_CAN_005_extended_29bit_id

**TestSets:** [CAN]

**Preconditions:**
- `candump vcan0` running

**TestSteps:**
1. `boat frame send --bus-type can --can-id 0x1BFC829F --iface vcan0 --data 01`

**Expected:**
- `candump` shows the full 29-bit identifier `1BFC829F` (EFF flag set), not a
  truncated 11-bit ID

---

### TC_CAN_006_self_sent_loopback_flag

**TestSets:** [CAN], [Plugins]

**Preconditions:**
- Gateway running with the test metadata plugin in CAN-only **publish** mode.
  It logs each `on_frame` call's iface/flags/can_id and also sends one CAN frame
  every 100 ticks:
  `BOAT_NODE_PLUGINS='<build>/src/tests/frame_meta_plugin.so?{"out":"/tmp/can_meta.log","buses":"can","iface":"vcan0","publish_id":"0x123","publish_period_ticks":100,"publish_payload":"AABBCCDD"}'`
  (single-quote the value so the shell keeps the JSON quotes;
  `frame_meta_plugin` is built with the test targets)

**TestSteps:**
1. Start the gateway as above; wait ≥ 1 s so at least one publish tick fires
2. Inspect `/tmp/can_meta.log`

**Expected:**
- A line `can|vcan0|8|291` appears: flags `8` is `BOAT_CAN_FLAG_SELF_SENT`
  (0x08), `291` is `0x123`. The plugin's own transmitted frame came back through
  the registry tagged self-sent; an external wire frame would log flags `0`
- This lets a plugin distinguish its own transmissions from external RX

---

### TC_CAN_007_multi_bus_isolation

**TestSets:** [CAN]

**Preconditions:**
- Gateway running with `BOAT_CAN_INTERFACES=vcan0,vcan1`
- `candump vcan0` and `candump vcan1` running

**TestSteps:**
1. Send a frame to `vcan0` only: `boat frame send --bus-type can --can-id 0x100 --iface vcan0 --data 01`

**Expected:**
- The frame appears on `vcan0` and NOT on `vcan1` — no cross-bus leakage

---

### TC_CAN_008_list_ifaces

**TestSets:** [CAN], [CLI]

**Preconditions:**
- Gateway running with `BOAT_CAN_INTERFACES=vcan0,vcan1`

**TestSteps:**
1. `boat frame list-ifaces`
2. `boat --json frame list-ifaces`

**Expected:**
- Both interfaces listed with their metadata (driver kind, FD capability)
- JSON variant emits a machine-parseable array with the same content

---

### TC_CAN_009_pdu_db_oneshot_send

**TestSets:** [CAN], [CLI], [PDU]

**Preconditions:**
- `candump vcan0` running

**TestSteps:**
1. From `boat-platform/sdk/python`, send a database-defined message through the
   one-shot PDU-database tool:
   `python3 -m boat --db ../../config/pdu_db_example.json can send --msg Motor_1 --bus vcan0 --data AABBCCDD`
   (`--db` comes before the `can` subcommand). This is `boat/cmd.py`, a separate
   tool from the `boat` console script, which has no `can` subcommand at all.
2. `boat can --help`

**Expected:**
- Step 1: one frame appears in `candump` with `Motor_1`'s CAN ID from the database
  and payload `AABBCCDD`
- Step 2: fails with Typer's "No such command 'can'" -- the removed `boat can`/`boat eth`
  wrappers must not come back

---

### TC_CAN_010_high_rate_burst

**TestSets:** [CAN], [Performance]

**Preconditions:**
- `test/fixtures/scripts/can_burst.py` (1000 frames through `FrameNode`)
- A wire log to count: `candump vcan0 > /tmp/can_burst.log` running

**TestSteps:**
1. `python3 test/fixtures/scripts/can_burst.py --iface vcan0 --count 1000 --start-id 0x100 & boat frame list-ifaces`
2. Count the frames in `/tmp/can_burst.log`

**Expected:**
- The script reports `accepted 1000/1000` and exits 0
- The candump log contains 1000 frames with IDs `0x100..0x10F` and data `AABBCCDD`
- `boat frame list-ifaces` still answers during the burst

---

### TC_CAN_011_tx_failure_reported

**TestSets:** [CAN], [Error]

**Preconditions:**
- Gateway running with `BOAT_CAN_INTERFACES=vcan0`

**TestSteps:**
1. `sudo ip link set vcan0 down`
2. `boat frame send --bus-type can --can-id 0x123 --iface vcan0 --data AABBCCDD; echo rc=$?`
3. `sudo ip link set vcan0 up`, then repeat step 2

**Expected:**
- Step 2: `RPC error [UNAVAILABLE]: CAN transmit failed (driver rejected or timed out)`, `rc=1`
  -- a failed transmit is no longer reported as success (#66)
- Step 3: `Frame sent: bus_type=can iface=vcan0`, `rc=0`, frame visible in `candump`
- `boat metrics get` afterwards still lists every `can.vcan0.*` series
