# TestSet: PDU

System-level tests for PDU routing, transmission schedules, I-PDU groups, and PDU
database inspection. All routing behavior is provided by the `pdu_router.so` plugin.

Common precondition: gateway running with the plugin (from `boat-platform/`):
`BOAT_CAN_INTERFACES=vcan0 BOAT_NODE_PLUGINS=build/debug/src/plugins/pdu_router/pdu_router.so ./build/debug/src/gateway/grpc_gateway/boat_gateway`

---

### TC_PDU_001_route_and_send

**TestSets:** [PDU], [CLI]

**Preconditions:**
- `candump vcan0` running

**TestSteps:**
1. `boat pdu route --id 0x100 --transport can --iface vcan0`
2. `boat pdu send --id 0x100 --data AABBCCDD`
3. `boat pdu list-routes`

**Expected:**
- The PDU is emitted on `vcan0` as a CAN frame; the route appears in `list-routes`

---

### TC_PDU_002_cyclic_transmission_schedule

**TestSets:** [PDU]

**Preconditions:**
- `candump -t d vcan0` running (delta timestamps)

**TestSteps:**
1. `boat pdu route --id 0x100 --transport can --iface vcan0 --send-type cyclic --cycle-ms 100`
2. `boat pdu send --id 0x100 --data AABBCCDD`
3. Observe the bus for ≥ 3 seconds

**Expected:**
- The PDU's frame appears every ~100 ms (within tick resolution), continuously,
  without any simulation running (the always-on node tick drives it)

---

### TC_PDU_003_remove_route_stops_transmission

**TestSets:** [PDU]

**Preconditions:**
- A cyclic route active (TC_PDU_002)

**TestSteps:**
1. `boat pdu remove-route --id 0x100`
2. Observe `candump vcan0` for 2 s; run `boat pdu list-routes`

**Expected:**
- Cyclic transmission stops; route no longer listed

---

### TC_PDU_004_ipdu_group_enable_disable

**TestSets:** [PDU], [CLI]

**Preconditions:**
- Two PDUs sent every 100 ms; `candump vcan0` running:
  `for i in 0x100 0x200; do boat pdu route --id $i --transport can --iface vcan0 --send-type cyclic --cycle-ms 100; boat pdu send --id $i --data 01; done`

**TestSteps:**
1. `boat pdu group --id 1 --name "Safety" --pdu 0x100 --pdu 0x200 --disabled`
2. Observe the bus; then `boat pdu enable-group --id 1`; observe again
3. `boat pdu list-groups`

**Expected:**
- While the group is disabled neither PDU transmits; after enable both resume
- `list-groups` shows the group with its members and current state

---

### TC_PDU_005_subscribe

**TestSets:** [PDU], [CLI]

**Preconditions:**
- A cyclic route active (TC_PDU_002)

**TestSteps:**
1. `boat pdu subscribe` in a second shell

**Expected:**
- A new row about every 100 ms with the PDU id `0x00000100` and the payload `AABBCCDD`

---

### TC_PDU_006_signal_packing_from_database

**TestSets:** [PDU], [WebUIs]

**Preconditions:**
- Database created with `python3 test/fixtures/make_fixtures.py`. It is a working copy of
  `test/fixtures/pdu_db/pdu_db_mixed_signals.json` (a message with Intel, Motorola and multiplexed
  signals)
- Commander UI running (port 8082); `candump vcan0` running

**TestSteps:**
1. Load `systemtest_pdu_db_mixed_signals.json` in the Commander. Next to "Send on", select `vcan0`
   for the bus `Test_CAN`
2. Expand `MixedSignals` (▸) and apply: MotorSpeed = 1000, OutsideTemp = 20, Torque = -100, Page = 1
3. Click ↻ to send the message once
4. Set Page = 0 and send again

**Expected:**
- Step 3: `321  [8]  D0 07 8C FC 18 01 FF 00`, with raw = (physical - offset) / factor:
  - MotorSpeed: 1000 / 0.5 = `0x07D0`, Intel, so `D0 07`
  - OutsideTemp: (20 + 50) / 0.5 = `0x8C`
  - Torque: -100 / 0.1 = -1000 = `0xFC18`, Motorola across a byte boundary, so `FC 18` (#132)
  - Page: `01`, then PageOne with its initial value `FF`
- Step 4: `321  [8]  D0 07 8C FC 18 00 00 00`. PageOne belongs to page 1 and is not sent (#132)

---

### TC_PDU_007_db_inspection_cli

**TestSets:** [PDU], [CLI]

**Preconditions:**
- A terminal with at least 150 columns, otherwise the signal table is cut off

**TestSteps:**
1. `boat db list --db boat-platform/config/pdu_db_example.json`
2. `boat db show --db boat-platform/config/pdu_db_example.json --msg Motor_1`
3. `boat db signal-routes --db boat-platform/config/pdu_db_example.json`

**Expected:**
- Step 1: 5 messages
- Step 2: the CAN ID `0x7B` and the two signals `Clamp15` and `MotorSpeed`
- Step 3: `15.2 → 31.1` and `15.1 → 32.1` (message and signal of the source and the destination)

---

### TC_PDU_008_grpc_delegation_to_plugin

**TestSets:** [PDU], [Plugins], [Error]

**Preconditions:**
- Gateway started WITHOUT the pdu_router plugin

**TestSteps:**
1. `boat pdu list-routes`

**Expected:**
- A clear error indicating the PDU router plugin is not loaded (gRPC PDU calls are
  delegated to the plugin) — not a crash, not an empty success

---

### TC_PDU_009_frame_send_pdu_dispatch

**TestSets:** [PDU], [Frame]

**Preconditions:**
- pdu_router loaded
- a route for PDU 0x100 exists e.g. `boat pdu route --id 0x100 --transport can --iface vcan0`

**TestSteps:**
1. Send a PDU bus-type frame via the unified service:
   `boat frame send --bus-type pdu --data 001122 --pdu-id 0x100` (or `FrameService.SendFrame` from the SDK)

**Expected:**
- The frame is dispatched to the pdu_router plugin (not written to a wire directly)
  and the routed result appears on the target bus

---

### TC_PDU_010_e2e_metadata_roundtrip

**TestSets:** [PDU]

**Preconditions:**
- `boat-platform/config/pdu_db_example.json` (its `Motor_1_GW` entry has `isE2E: 4`)

**TestSteps:**
1. `boat db show --db boat-platform/config/pdu_db_example.json --msg Motor_1_GW --pack`
2. Inspect the `isE2E` field and the signal layout in the printed table

**Expected:**
- `isE2E` is shown as `4`; the message and its signals (start bit, length, byte order,
  scaling) and the packed InitValue bytes are rendered as defined by the database
- **Runtime E2E protection is not implemented**: `isE2E` is import/analysis metadata, and
  nothing recomputes a rolling counter or CRC per transmitted frame. This case covers the
  metadata round-trip only; the runtime feature is tracked in `backlog/pdu_e2e.md`
