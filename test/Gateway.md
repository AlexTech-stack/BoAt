# TestSet: Gateway

System-level tests for `boat_gateway` lifecycle: startup, interface registration,
driver selection, plugin loading, tick configuration, and shutdown.

---

### TC_Gateway_001_start_with_vcan

**TestSets:** [Gateway]

**Preconditions:**
- Gateway built (`cmake --preset debug && cmake --build --preset debug`)
- `vcan0` exists and is up (`sudo modprobe vcan && sudo ip link add vcan0 type vcan && sudo ip link set vcan0 up`)

**TestSteps:**
1. Start `BOAT_CAN_INTERFACES=vcan0 ./build/debug/src/gateway/grpc_gateway/boat_gateway`
2. From a second shell run `boat frame list-ifaces`

**Expected:**
- Gateway starts without error and logs that it is serving gRPC on `0.0.0.0:50051`
- `list-ifaces` shows `vcan0` as a CAN interface using the virtual driver

---

### TC_Gateway_002_start_with_multiple_interfaces

**TestSets:** [Gateway]

**Preconditions:**
- `vcan0`, `vcan1` exist and are up

**TestSteps:**
1. Start the gateway with `BOAT_CAN_INTERFACES=vcan0,vcan1`
2. Run `boat frame list-ifaces`

**Expected:**
- Both interfaces are listed and usable (a frame can be sent on each)

---

### TC_Gateway_003_driver_selection_physical_vs_virtual

**TestSets:** [Gateway], [Hardware]

**Preconditions:**
- One physical CAN adapter (e.g. PEAK PCAN) available as `can0`, brought up with
  `sudo ip link set can0 up type can bitrate 500000`
- `vcan0` exists and is up

**TestSteps:**
1. Start the gateway with `BOAT_CAN_INTERFACES=can0,vcan0`
2. Run `boat frame list-ifaces` (and `boat --json frame list-ifaces`)

**Expected:**
- `can0` is registered with the physical driver (hardware metadata from sysfs visible),
  `vcan0` with the virtual driver
- No error at startup; both interfaces accept frames

---

### TC_Gateway_004_start_with_ethernet_interface

**TestSets:** [Gateway], [Ethernet]

**Preconditions:**
- A veth pair exists (`sudo ip link add veth0 type veth peer name veth1 && sudo ip link set veth0 up && sudo ip link set veth1 up`)

**TestSteps:**
1. Start the gateway with `BOAT_ETH_INTERFACES=raw:veth0` and `CAP_NET_RAW`
   (`cmake --build --preset <preset> --target setcap`, rerun after every rebuild)
2. Run `boat frame list-ifaces`

**Expected:**
- Startup log shows `Registered raw Ethernet interface 'veth0'`
- `veth0` is listed as an Ethernet interface (registered without the `raw:` prefix)

> A plain `veth0` entry would also be listed, but it selects the UDP-multicast
> virtual driver and never opens the veth link (see `Ethernet.md`) — so it would not
> prove the gateway can use the interface.

---

### TC_Gateway_005_node_plugin_loading_with_json_config

**TestSets:** [Gateway], [Plugins]

**Preconditions:**
- Gateway and plugins built; `vcan0` up

**TestSteps:**
1. From `boat-platform/`:
   `BOAT_NODE_PLUGINS='build/debug/src/plugins/pdu_router/pdu_router.so,build/debug/src/plugins/can_tp/can_tp.so?{"iface":"vcan0"}' ./build/debug/src/gateway/grpc_gateway/boat_gateway`
2. `boat plugin list`

**Expected:**
- Step 1: `Loaded plugin ...` for both plugins, no error
- Step 2: both plugins have `scope` `node` and `loaded` `True`; `can_tp.so` has the config
  `{"iface":"vcan0"}`

---

### TC_Gateway_006_outdated_abi_plugin_rejected

**TestSets:** [Gateway], [Plugins], [Error]

**Preconditions:**
- `build/debug/src/tests/stale_abi_plugin.so` built (a test plugin that reports the previous plugin
  ABI, v8 instead of v9)

**TestSteps:**
1. From `boat-platform/`:
   `BOAT_NODE_PLUGINS=build/debug/src/tests/stale_abi_plugin.so ./build/debug/src/gateway/grpc_gateway/boat_gateway`
2. `boat frame list-ifaces`

**Expected:**
- Step 1: `Failed to load plugin '...': Plugin ABI version mismatch (8 != 9)`
- Step 2: the gateway runs without the plugin and answers

---

### TC_Gateway_007_tick_interval_configuration

**TestSets:** [Gateway]

**Preconditions:**
- `candump -t d vcan0` running (shows the time between two frames)

**TestSteps:**
1. Start the gateway with a 4 ms tick (from `boat-platform/`):
   `BOAT_NODE_TICK_US=4000 BOAT_NODE_PLUGINS=build/debug/src/plugins/pdu_router/pdu_router.so ./build/debug/src/gateway/grpc_gateway/boat_gateway`
2. Ask for a 1 ms cycle, which is shorter than the tick:
   `boat pdu route --id 0x100 --transport can --iface vcan0 --send-type cyclic --cycle-ms 1`
   `boat pdu send --id 0x100 --data AABBCCDD`
3. Repeat steps 1 and 2 with `BOAT_NODE_TICK_MS=2` instead of `BOAT_NODE_TICK_US=4000`
4. Repeat them with both variables set

**Expected:**
- The tick is the shortest possible cycle time. `0x100` appears every
  - step 2: 4 ms
  - step 3: 2 ms
  - step 4: 4 ms, because `BOAT_NODE_TICK_US` has priority

---

### TC_Gateway_008_graceful_shutdown

**TestSets:** [Gateway]

**Preconditions:**
- All commands from `boat-platform/`; `candump vcan0` running in a separate terminal
- Gateway running with one CAN interface and a plugin that sends ID `0x456` once per second:
  `BOAT_CAN_INTERFACES=vcan0 BOAT_NODE_PLUGINS='build/debug/src/tests/traffic_plugin.so?{"iface":"vcan0","can_id":"0x456","period_ticks":1000}' ./build/debug/src/gateway/grpc_gateway/boat_gateway`

**TestSteps:**
1. Without any client connected, press Ctrl+C in the gateway terminal, then run `echo $?`
2. Start the gateway again with the same command
3. Connect two streaming clients, each in its own terminal, and leave them running:
   `boat frame subscribe`
   `python3 nodes/can_request_responder.py --iface vcan0`
4. Press Ctrl+C in the gateway terminal, then run `echo $?`. Do not touch the clients
5. Wait 30 s (the time to notice an unintended stop), then start the gateway again
6. Wait 10 s, then send a request: `cansend vcan0 7E0#01`

**Expected:**
- Step 1: the gateway exits within 5 s, exit code 0, no crash; `0x456` stops
- Step 2: starts normally -- no "address already in use", no stale lock files
- Step 4: the gateway prints `Shutting down` and exits within 5 s with exit code 0, although both
  clients are still connected; `0x456` stops at once. `boat frame subscribe` prints that it waits up
  to 60 s for the gateway (#133)
- Step 5: starts normally; `0x456` is sent once per second, not twice (no old gateway is left
  running)
- Step 6: both clients have reconnected by themselves: the node answers on `0x7E8`, and
  `boat frame subscribe` shows the frames again (#133)

---

### TC_Gateway_009_missing_interface_error

**TestSets:** [Gateway], [Error]

**Preconditions:**
- Interface `vcan99` does NOT exist

**TestSteps:**
1. Start the gateway with `BOAT_CAN_INTERFACES=vcan99`

**Expected:**
- A clear error naming the missing interface (not a crash or silent success)

---

### TC_Gateway_010_configurable_grpc_port

**TestSets:** [Gateway]

**Preconditions:**
- Gateway built

**TestSteps:**
1. Start one instance with no `BOAT_GRPC_PORT` set
2. Start a second instance with `BOAT_GRPC_PORT=50052`
3. `boat --host localhost:50051 frame list-ifaces` and
   `boat --host localhost:50052 frame list-ifaces`

**Expected:**
- Both instances start and log the port they bound (`gRPC server listening on
  0.0.0.0:<port>`)
- Both remain independently reachable at their respective ports; neither
  affects the other

---

### TC_Gateway_011_refuses_duplicate_port_binding

**TestSets:** [Gateway], [Error]

**Preconditions:**
- A gateway instance already running on the default port (or any port)

**TestSteps:**
1. Start a second instance targeting the *same* port (no `BOAT_GRPC_PORT`
   override, or the same explicit value as the first instance)

**Expected:**
- The second instance refuses to start, exits non-zero, and prints a clear
  error naming the port and suggesting `BOAT_GRPC_PORT` for an intentional
  second instance
- The first instance is completely unaffected

---

### TC_Gateway_012_same_port_restart_after_active_connection

**TestSets:** [Gateway]

**Preconditions:**
- None

**TestSteps:**
1. Start the gateway and connect a client (both from `boat-platform/`, in two terminals):
   `BOAT_CAN_INTERFACES=vcan0 ./build/debug/src/gateway/grpc_gateway/boat_gateway`
   `python3 nodes/cyclic_can_sender.py --iface vcan0`
2. Kill the gateway: `pkill -9 -x boat_gateway`, then `ss -tan | grep 50051`
3. Start the gateway again at once

**Expected:**
- Step 2: the port still has a connection in the state `TIME-WAIT`
- Step 3: the gateway starts immediately, without "port already in use"

---

### TC_Gateway_013_effective_config_dump_and_show

**TestSets:** [Gateway], [CLI]

**Preconditions:**
- vcan0 up; no gateway on port 50061

**TestSteps:**
1. Start: `BOAT_GRPC_PORT=50061 BOAT_CAN_INTERFACES=vcan0 BOAT_CONFIG_DUMP=/tmp/eff1.json BOAT_NODE_PLUGINS='build/debug/src/plugins/pdu_router/pdu_router.so,build/debug/src/plugins/can_tp/can_tp.so?{"iface":"vcan0"}' ./build/debug/src/gateway/grpc_gateway/boat_gateway`
2. `BOAT_HOST=localhost:50061 boat config show -o /tmp/eff2.json`
3. Stop the gateway, start it again with identical settings, dump to `/tmp/eff3.json`
4. Restart once more with `BOAT_NODE_TICK_US=abc` (a typo) and dump again
5. Restart with `BOAT_CAN_INTERFACES=vcan0,vcan_missing`

**Expected:**
- Step 1: stderr ends with `1 configuration warning(s)` / `TLS not configured; gRPC is serving
  in the clear on all interfaces` and `Effective config written to '/tmp/eff1.json'`
- `/tmp/eff1.json` has `"schema": "boat.gateway.effective_config/v1"`, `"version": "0.2.0"`,
  `grpc.port` 50061, `event_store.queue_capacity` 16384, `buses.can_opened: [true]`, both
  plugins with `"loaded": true` and can_tp's verbatim `{"iface":"vcan0"}` config,
  `tick.interval_ns` 1000000 / `resolved_from: "default"`
- Step 2: `/tmp/eff2.json` is byte-identical to `/tmp/eff1.json`
- Step 3: `cmp /tmp/eff1.json /tmp/eff3.json` reports no difference (no timestamp/hostname)
- Step 4: `warnings` contains `BOAT_NODE_TICK_US='abc' is not a positive integer; ignored`
  and `tick.interval_ns` stays 1000000 -- recorded, not silent
- Step 5: `buses.can` is `["vcan0","vcan_missing"]`, `can_opened` is `[true, false]`, and
  `warnings` contains `CAN interface 'vcan_missing' failed to open`

---

### TC_Gateway_014_tls_and_mtls

**TestSets:** [Gateway], [CLI], [Error]

**Preconditions:**
- Certificates created with `python3 test/fixtures/make_fixtures.py` (they expire after 2 days;
  running it again renews them): a throwaway CA, and a gateway and a client certificate signed by it
- All commands from `boat-platform/`; in both terminals first run `export T=../test/fixtures/tls`

**TestSteps:**
1. `BOAT_GRPC_PORT=50062 BOAT_TLS_CERT=$T/gw.pem BOAT_TLS_KEY=$T/gw.key BOAT_TLS_CLIENT_CA=$T/ca.pem ./build/debug/src/gateway/grpc_gateway/boat_gateway`
2. `export BOAT_HOST=localhost:50062`; `boat frame list-ifaces` (plaintext)
3. `BOAT_TLS_CA=$T/ca.pem boat frame list-ifaces` (TLS, no client cert)
4. `BOAT_TLS_CA=$T/ca.pem BOAT_TLS_CLIENT_CERT=$T/cl.pem BOAT_TLS_CLIENT_KEY=$T/cl.key boat frame list-ifaces`
5. `BOAT_TLS_CA=$T/ca.pem BOAT_TLS_CLIENT_CERT=$T/cl.pem boat frame list-ifaces` (key missing)
6. Start a gateway with only `BOAT_TLS_CERT` set

**Expected:**
- Step 1: starts; no "TLS not configured" warning
- Steps 2 and 3: refused (`UNAVAILABLE ... Socket closed`), non-zero exit
- Step 4: interface table printed
- Step 5: one line that says the client cert and key must be set together, `rc=1`. No traceback and
  no silent fallback to plaintext
- Step 6: `[tls] BOAT_TLS_CERT and BOAT_TLS_KEY must be set together; refusing to start`, exit 1
