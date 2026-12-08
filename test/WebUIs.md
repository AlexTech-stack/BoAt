# TestSet: WebUIs

System-level tests for the gateway-integrated web UIs (started by `start_ui.sh`):
Launcher (8086), Dashboard (8080), Nodes/Control Panel (8081), Commander (8082),
Recorder (8083), plus the on-demand Debug inspector (8084).
Recorder-specific recording cases live in [Recording].

Common precondition: gateway running with `BOAT_CAN_INTERFACES=vcan0`; UIs started
via `./start_ui.sh`.

---

### TC_WebUIs_001_all_uis_reachable

**TestSets:** [WebUIs]

**Preconditions:**
- Common preconditions of this TestSet (see top of file)

**TestSteps:**
1. Open ports 8086, 8080, 8081, 8082, 8083 in a browser (or `curl -s` each)

**Expected:**
- Every UI serves its page (HTTP 200, BoAt-styled page with the ⛵ header)

---

### TC_WebUIs_002_shared_navigation

**TestSets:** [WebUIs]

**Preconditions:**
- Common preconditions of this TestSet (see top of file)

**TestSteps:**
1. On each gateway UI, inspect the top navigation bar
2. Click through the links

**Expected:**
- The nav lists exactly the five gateway UIs (Launcher, Dashboard, Nodes, Commander,
  Recorder) — standalone tools are NOT mixed in; the current page is highlighted;
  links resolve using the browser's current hostname

---

### TC_WebUIs_003_launcher_interface_creation

**TestSets:** [WebUIs], [Gateway]

**Preconditions:**
- Passwordless sudo for `modprobe`/`ip link` configured; `vcan7` does not exist

**TestSteps:**
1. In the Launcher (8086), create a new vcan interface `vcan7`
2. `ip link show vcan7` in a shell

**Expected:**
- The interface exists and is up; the Launcher lists it

---

### TC_WebUIs_004_launcher_gateway_lifecycle

**TestSets:** [WebUIs], [Gateway]

**Preconditions:**
- No gateway currently running; gateway binary built

**TestSteps:**
1. In the Launcher, start the gateway with `vcan0` selected
2. Observe the live log pane; run `boat frame list-ifaces`
3. Stop the gateway from the Launcher
4. Select `pdu_db_example.json` under "Import PDU DB" without clicking Import, then reload the page

**Expected:**
- Gateway starts, log lines stream into the UI, gRPC answers; stop terminates the
  process and the UI reflects the stopped state with exit code
- Step 4: below the selection the Launcher says which interfaces Import would create. Neither the
  selection nor the reload creates an interface (`ip -br link`), and `vcan0` is still assigned (#131)

---

### TC_WebUIs_005_dashboard_live_frames

**TestSets:** [WebUIs], [CAN]

**Preconditions:**
- Common preconditions of this TestSet (see top of file)

**TestSteps:**
1. Open the Dashboard (8080)
2. Send 10 single frames (paste as one line):
   `for i in 0 1 2 3 4 5 6 7 8 9; do cansend vcan0 10$i#0$i; sleep 0.3; done`

**Expected:**
- All 10 frames (`0x100` to `0x109`) appear in the live CAN trace, each within ~1 s and with the
  right data (#126)

---

### TC_WebUIs_006_nodes_start_stop

**TestSets:** [WebUIs]

**Preconditions:**
- Common preconditions of this TestSet (see top of file); `candump vcan0` running

**TestSteps:**
1. Open Nodes (8081), open the log of `cyclic_can_sender` and click Start
2. After a few seconds click Stop

**Expected:**
- Step 1: `0x300` appears once per second. While the node is running, its log shows `sending 0x300 on
  vcan0 every 1000 ms`
- Step 2: the frames stop; the log ends with `exited with code 0`

---

### TC_WebUIs_007_commander_raw_send

**TestSets:** [WebUIs], [CAN]

**Preconditions:**
- `candump vcan0` running

**TestSteps:**
1. In the Commander (8082), compose and send a raw CAN frame (ID 0x321, data 0102)

**Expected:**
- The frame appears on the bus exactly as composed

---

### TC_WebUIs_008_commander_pdu_composed_send

**TestSets:** [WebUIs], [PDU]

**Preconditions:**
- Gateway running with two interfaces: `BOAT_CAN_INTERFACES=vcan0,vcan1`; `candump vcan0` running
- `systemtest_pdu_db_mixed_signals.json` loaded in the Commander (a working copy of
  `test/fixtures/pdu_db/pdu_db_mixed_signals.json`, created with
  `python3 test/fixtures/make_fixtures.py`)

**TestSteps:**
1. Next to "Send on", select `— select —` for the bus `Test_CAN`, then send `MixedSignals` once (↻)
2. Select `vcan0` for `Test_CAN` and reload the page
3. Send `MixedSignals` once
4. Expand `MixedSignals` (▸) and apply MotorSpeed = 40000
5. Tick `MixedSignals`, click "Start Selected", and stop the gateway after a few seconds. Start it
   again after 5 s

**Expected:**
- Step 1: nothing is sent; a red text says that no interface is assigned and lists the gateway's
  interfaces (#124)
- Step 2: `vcan0` is still selected after the reload
- Step 3: `321  [8]  00 00 64 00 00 00 00 00`
- Step 4: the value is rejected; the message says that 0 to 32767.5 rpm is possible
- Step 5: `0x321` appears every ~100 ms. While the gateway is down, a red text names the message and
  the error; afterwards the message is sent again by itself

Note: TC_PDU_006 checks the signal packing.

---

### TC_WebUIs_009_debug_grpc_inspector

**TestSets:** [WebUIs]

**Preconditions:**
- Common preconditions of this TestSet (see top of file)

**TestSteps:**
1. Start `python3 ui/debug.py`, open port 8084
2. Run any CLI command (e.g. `boat frame list-ifaces`)

**Expected:**
- Without changing a filter, the inspector shows a `CALL_END` row for `FrameService/ListInterfaces`
  with caller ip:port, duration and status (#127)
- Switching on `CALL_START`, `MSG_RECV` and `MSG_SEND` adds the other events with the message sizes.
  A button is coloured exactly when its events are shown

---

### TC_WebUIs_010_ui_behavior_gateway_down

**TestSets:** [WebUIs], [Error]

**Preconditions:**
- UIs running; gateway stopped

**TestSteps:**
1. Open the Dashboard and Commander; attempt an action that needs the gateway

**Expected:**
- The UIs stay up and clearly indicate the gateway is unreachable (status badge /
  error toast) — no unhandled exceptions, no blank pages; they recover automatically
  once the gateway is back

---

### TC_WebUIs_011_node_gateway_restart_resilience

**TestSets:** [WebUIs], [Error]

**Preconditions:**
- A gateway running with `BOAT_CAN_INTERFACES=vcan0`; both `cyclic_can_sender.py`
  and `can_request_responder.py` started against it (`FrameNode`-based nodes)

**TestSteps:**
1. Confirm both nodes are genuinely functioning (cyclic traffic on the wire;
   `cansend` a request, confirm the responder's reply) via `candump`
2. Stop the gateway; observe both node processes and their logs
3. Restart the gateway (same port); without touching the node processes, repeat
   step 1's checks

**Expected:**
- Step 2: neither node process crashes or exits; each logs its own failure
  (`send failed ... will retry next cycle` / `subscribe stream failed ...
  reconnecting in Ns...`) instead of going silent or exiting
- Step 3: both nodes resume working entirely on their own — no manual
  stop/start of either node process — within a few seconds of the gateway
  becoming reachable again

---

### TC_WebUIs_012_plugin_based_nodes

**TestSets:** [WebUIs], [PDU]

**Preconditions:**
- Gateway running with both plugins (all commands from `boat-platform/`):
  `BOAT_CAN_INTERFACES=vcan0 BOAT_NODE_PLUGINS='build/debug/src/plugins/pdu_router/pdu_router.so,build/debug/src/plugins/can_tp/can_tp.so?{"iface":"vcan0"}' ./build/debug/src/gateway/grpc_gateway/boat_gateway`
- `candump vcan0 -t d` running in a separate terminal

**TestSteps:**
1. `python3 nodes/pdu_cyclic_publisher.py --iface vcan0 --pdu-id 0x100 --data 0102030405060708 --cycle-ms 500`
2. Stop the node with Ctrl+C

**Expected:**
- Step 1: ID `0x100` with data `01 02 03 04 05 06 07 08` appears every ~500 ms
- Step 2: the node prints `shutting down` and the frames stop

Note: the CAN-TP node and the error cases are covered by TC_WebUIs_015 to TC_WebUIs_018.

---

### TC_WebUIs_013_loopback_bind_by_default

**TestSets:** [WebUIs], [Error]

**Preconditions:**
- None of the UI ports in use

**TestSteps:**
1. `./start_ui.sh` and `./start_tools.sh`; `ss -ltn` for ports 8080-8089
2. Restart one service with its bind override, e.g. `BOAT_DASH_BIND=0.0.0.0 python3 ui/dashboard.py`
3. Ask for a file outside the allowed folders:
   `curl 'localhost:8087/api/db/load?path=/etc/passwd'` (PDU Editor)
   `curl 'localhost:8089/api/trace/load?path=/etc/passwd'` (Trace Editor)
   `curl -X POST 'localhost:8086/api/pdu/import?filename=../../etc/passwd'` (Launcher)
   `curl -X POST 'localhost:8082/api/pdu/import?filename=../../etc/passwd'` (Commander)
   `curl 'localhost:8083/api/files/..%2F..%2Fetc%2Fpasswd'` (Recorder)

**Expected:**
- Step 1: every service listens on `127.0.0.1` only (#96)
- Step 2: that service listens on `0.0.0.0`; the others stay on loopback
- Step 3: four times `Path must be inside ...`, from the Recorder `Not Found`; never the content of the
  file. (For a relative path the two editors ignore the folders and stay in their own one. The
  analyzers are not limited to a folder, but only read files with a trace suffix.)

---

### TC_WebUIs_014_dashboard_metrics_panel

**TestSets:** [WebUIs]

**Preconditions:**
- Gateway running with a tiny receive buffer, so that it loses frames under load (from
  `boat-platform/`):
  `BOAT_CAN_RCVBUF=2048 BOAT_CAN_INTERFACES=vcan0 ./build/debug/src/gateway/grpc_gateway/boat_gateway`
- Dashboard running

**TestSteps:**
1. Open the dashboard; find the metrics panel
2. Run `cangen vcan0 -g 0 -n 300000 -L 8` and watch the panel
3. Stop the gateway, wait 5 s and start it again

**Expected:**
- Step 1: the latest value per series from `MetricsService.StreamMetrics`: `can.vcan0.*`,
  `grpc.*.dropped`, `event_bus.dropped`, `event_store.dropped`/`write_errors`. The CAN series have a
  `CAN` badge, all counters are 0, `can.vcan0.bus_state` is `n/a` (vcan has no state), and "Sim
  tick" is `–` because no simulation is running (#28, #128)
- Step 2: `can.vcan0.rx_dropped` rises; its whole row is red and at the top of the list (#128)
- Step 3: while the gateway is down, the values are greyed out and marked as old. Afterwards the
  panel reconnects without a page reload, and the counters start at 0 again

---

### TC_WebUIs_015_can_tp_node_segmentation

**TestSets:** [WebUIs], [CanTp]

**Preconditions:**
- Gateway running with both plugins, as in TC_WebUIs_012; `candump vcan0` running
- Node running (from `boat-platform/`): `python3 nodes/can_tp_trigger_sender.py --iface vcan0`
  (trigger ID `0x111`, sends as `0x200`, expects Flow Control on `0x201`)

**TestSteps:**
1. Request 5 bytes: `cansend vcan0 111#05`
2. Request 20 bytes and send the Flow Control (paste as one line, the node waits only 1 s):
   `cansend vcan0 111#14; sleep 0.3; cansend vcan0 201#300000CCCCCCCCCC`

**Expected:**
- Step 1: one Single Frame `200#050001020304CCCC`
- Step 2: First Frame `200#1014000102030405`; after the Flow Control the two Consecutive Frames
  `200#21060708090A0B0C` and `200#220D0E0F10111213`. The bytes count up from `00` to `13`
  without a gap or duplicate

---

### TC_WebUIs_016_can_tp_node_trigger_length

**TestSets:** [WebUIs], [CanTp]

**Preconditions:**
- As TC_WebUIs_015

**TestSteps:**
1. Trigger without payload (paste as one line):
   `cansend vcan0 111#; sleep 0.3; cansend vcan0 201#300000CCCCCCCCCC`
2. Trigger that requests 0 bytes: `cansend vcan0 111#00`

**Expected:**
- Step 1: the node uses its default length of 8 bytes: First Frame `200#1008000102030405`, then
  Consecutive Frame `200#210607CCCCCCCCCC`
- Step 2: nothing is sent on `0x200`; the node prints
  `trigger requested 0 bytes -- nothing to send`

---

### TC_WebUIs_017_plugin_nodes_without_plugin

**TestSets:** [WebUIs], [Error]

**Preconditions:**
- Gateway running **without** plugins (all commands from `boat-platform/`):
  `BOAT_CAN_INTERFACES=vcan0 ./build/debug/src/gateway/grpc_gateway/boat_gateway`
- `candump vcan0` running

**TestSteps:**
1. `python3 nodes/pdu_cyclic_publisher.py --iface vcan0`; stop it after a few seconds
2. `python3 nodes/can_tp_trigger_sender.py --iface vcan0`, then `cansend vcan0 111#05`

**Expected:**
- Step 1: the node warns `configure_route() failed -- is the pdu_router plugin loaded on this
  gateway?` and keeps retrying; nothing is sent on `0x100`
- Step 2: the node reports `no CanTp plugin loaded for iface 'vcan0'` and asks `is the can_tp
  plugin loaded for vcan0?`; the trigger is dropped with a message and nothing is sent on `0x200`
- Neither node crashes or exits by itself

---

### TC_WebUIs_018_plugin_nodes_gateway_restart

**TestSets:** [WebUIs], [Error]

**Preconditions:**
- Gateway running with both plugins, as in TC_WebUIs_012; `candump vcan0` running
- Both nodes running (from `boat-platform/`):
  `python3 nodes/pdu_cyclic_publisher.py --iface vcan0`
  `python3 nodes/can_tp_trigger_sender.py --iface vcan0`

**TestSteps:**
1. `cansend vcan0 111#05` to confirm that both nodes work
2. Kill the gateway to simulate a crash: `pkill -9 -x boat_gateway`
3. Start the gateway again with the same command; leave the nodes alone
4. Wait 10 s, then send a single trigger: `cansend vcan0 111#05`

**Expected:**
- Step 1: `200#050001020304CCCC`, and `0x100` appears every ~500 ms
- Step 2: both nodes keep running and log that they retry or reconnect
- Step 3: `0x100` comes back by itself
- Step 4: this first trigger already produces `200#050001020304CCCC`. The node log shows
  `send() raised (...)` with `FAILED_PRECONDITION`, followed by `reconfiguring and retrying this
  trigger once`: the restart wiped the session, and the node configured it again
