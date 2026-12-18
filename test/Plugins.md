# TestSet: Plugins

System-level tests for plugin lifecycle and dispatch semantics: loading, config,
bus-type filtering, the dual plugin-manager architecture, and unloading.

Common precondition: gateway running with `BOAT_CAN_INTERFACES=vcan0`; plugin `.so`
files built under `build/debug/src/plugins/`.

`BOAT_CAN_INTERFACES=vcan0 ./build/debug/src/gateway/grpc_gateway/boat_gateway`


---

### TC_Plugins_001_register_list_info_unload

**TestSets:** [Plugins], [CLI]

**Preconditions:**
- Common preconditions of this TestSet (see top of file)

**TestSteps:**
1. Load a plugin into the running gateway. The path is absolute or relative to the gateway's folder:
   `boat plugin register --path build/debug/src/plugins/pdu_router/pdu_router.so`
2. `boat plugin list`
   `boat plugin info build/debug/src/plugins/pdu_router/pdu_router.so --scope sim`
3. `boat plugin unload build/debug/src/plugins/pdu_router/pdu_router.so --scope sim`
   `boat plugin list`

**Expected:**
- Step 2: the plugin is listed with the scope `sim`: plugins loaded at runtime belong to the
  simulation, those from `BOAT_NODE_PLUGINS` have the scope `node`
- Step 3: `unloaded True`, and the list is empty

---

### TC_Plugins_002_json_config_applied

**TestSets:** [Plugins]

**Preconditions:**
- No gateway running; `candump vcan0 -t d` running in a separate terminal

**TestSteps:**
1. Start the gateway with a valid plugin config, then run `boat config show`:
   `BOAT_CAN_INTERFACES=vcan0 BOAT_NODE_PLUGINS='build/debug/src/tests/traffic_plugin.so?{"iface":"vcan0","can_id":"0x456","period_ticks":1000}' ./build/debug/src/gateway/grpc_gateway/boat_gateway`
2. Stop the gateway. Start it again with malformed JSON (closing `}` missing), then run
   `boat config show`:
   `BOAT_CAN_INTERFACES=vcan0 BOAT_NODE_PLUGINS='build/debug/src/tests/traffic_plugin.so?{"iface":"vcan0","can_id":"0x456","period_ticks":1000' ./build/debug/src/gateway/grpc_gateway/boat_gateway`
3. Stop the gateway. Start it again with a config the plugin rejects (the required key `out`
   is missing), then run `boat config show`:
   `BOAT_CAN_INTERFACES=vcan0 BOAT_NODE_PLUGINS='build/debug/src/tests/frame_meta_plugin.so?{"buses":"can"}' ./build/debug/src/gateway/grpc_gateway/boat_gateway`

**Expected:**
- Step 1: ID `0x456` appears about once per second, so the config reached the plugin;
  `boat config show` lists the config exactly as given, with `"loaded": true`
- Step 2: the gateway starts and lists the malformed text unchanged. There is **no** load-time
  error: the host passes the config through without parsing it, and validating it is up to the
  plugin. `traffic_plugin` still finds its keys, so `0x456` is sent as in step 1
- Step 3: the gateway log shows `Failed to load plugin '...': Plugin initialize() failed` and
  the plugin's own reason; `boat config show` lists `"loaded": false` with the same error. The
  gateway keeps running (`boat frame list-ifaces` answers)

---

### TC_Plugins_003_declared_buses_filtering

**TestSets:** [Plugins], [CAN], [Ethernet]

**Preconditions:**
- Gateway with a CAN and an Ethernet interface and the test plugin `frame_meta_plugin`, which here
  asks for CAN frames only and logs what it receives (from `boat-platform/`):
  `BOAT_CAN_INTERFACES=vcan0 BOAT_ETH_INTERFACES=raw:veth0 BOAT_NODE_PLUGINS='build/debug/src/tests/frame_meta_plugin.so?{"out":"/tmp/can_only.log","buses":"can"}' ./build/debug/src/gateway/grpc_gateway/boat_gateway`

**TestSteps:**
1. `boat frame send --bus-type can --can-id 0x123 --iface vcan0 --data AABBCCDD`
   `boat frame send --bus-type ethernet --iface veth0 --ethertype 0x88B5 --data AABB`
2. `cat /tmp/can_only.log`

**Expected:**
- Only `can|vcan0|8|291`. The gateway does not pass Ethernet frames to a plugin that has not declared
  `eth`

---

### TC_Plugins_004_publish_path_through_frame_sink

**TestSets:** [Plugins], [CAN]

**Preconditions:**
- The test traffic plugin, publishing a CAN frame from `on_tick`:
  `BOAT_NODE_PLUGINS='build/debug/src/tests/traffic_plugin.so?{"iface":"vcan0","can_id":"0x321","period_ticks":100}' BOAT_CAN_INTERFACES=vcan0 BOAT_ETH_INTERFACES=raw:veth0 ./build/debug/src/gateway/grpc_gateway/boat_gateway`


**TestSteps:**
1. Load the plugin; watch `candump vcan0`

**Expected:**
- The published frame reaches the wire (plugin → frame publisher → FrameSink →
  registry → SocketCAN) with correct ID/data

---

### TC_Plugins_005_dual_manager_independence

**TestSets:** [Plugins], [Simulation]

**Preconditions:**
- Gateway is running, with traffic_plugin:
  `BOAT_CAN_INTERFACES=vcan0 BOAT_NODE_PLUGINS='build/debug/src/tests/traffic_plugin.so?{"iface":"vcan0","can_id":"0x322","period_ticks":1000}' ./build/debug/src/gateway/grpc_gateway/boat_gateway` 
- `test/fixtures/scenarios/scenario_traffic.json` available declaring the simulation-scoped `traffic_plugin.so`

**TestSteps:**
1. run `candump vcan0 -t d` in a seperate terminal to observe the bus
2. create the scenario and start the simulation from scenario_traffic.json
  `boat scenario create --file test/fixtures/scenarios/scenario_traffic.json`
  remember <simulation_id> from return of create command
  `boat sim start <simulation_id>`
3. check if both traffic_plugins are loaded via:
  `boat plugin list`
4. Stop the simulation
  `boat sim stop <simulation_id>`
5. check if sim scope traffic_plugins was removed via:
  `boat plugin list`

**Expected:**
- Step 1. Message with id 0x322 is sent cyclicly.
- Step 2. Message with id 0x321 is sent cyclicly.
- Step 3. both plugins are shown. One in sim and one in node scope.
- Step 4. simulation shall stop (`STOPPED`) and message 0x321 is not sent any more.
- Step 5. The sim plugin is removed, the node plugin keeps running unaffected.

---

### TC_Plugins_006_replayed_frames_reach_plugins

**TestSets:** [Plugins], [Replay]

**Preconditions:**
- gateway running;CAN-declaring test plugin loaded; a CAN trace imported as `demo`
  `BOAT_CAN_INTERFACES=vcan0 BOAT_NODE_PLUGINS='build/debug/src/tests/frame_meta_plugin.so?{"out":"/tmp/replay_frames.log","buses":"can"}' ./build/debug/src/gateway/grpc_gateway/boat_gateway`
  `boat replay import test/fixtures/can/recording_short.blf --trace-id demo`

**TestSteps:**
1. `boat replay stream --trace demo --buses vcan0`
2. Inspect the plugin's `on_frame` log via `cat /tmp/replay_frames.log`

**Expected:**
- Replayed frames are delivered to the plugin's `on_frame` like live traffic
  (replay transmits through the same FrameSink/registry RX dispatch)

---

### TC_Plugins_007_nonexistent_so_error

**TestSets:** [Plugins], [Error]

**Preconditions:**
- Common preconditions of this TestSet (see top of file)

**TestSteps:**
1. Start the gateway with `BOAT_NODE_PLUGINS=/no/such/plugin.so`
2. `boat plugin register --path /no/such/plugin.so` on a running gateway

**Expected:**
- Both paths produce a clear "cannot load" error naming the path; the gateway stays
  functional
