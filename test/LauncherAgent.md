# TestSet: LauncherAgent

System-level tests for `ui/launcher_agent.py`: a REST API that manages several gateways, nodes and
test runs on one host. The Admin GUI uses it. See `AGENTS.md`, section "Launcher Agent", for the API.

Common precondition: no gateway running; agent started with its own state file, from the repository
root: `BOAT_AGENT_STATE_FILE=/tmp/agent_state.json python3 ui/launcher_agent.py`

In the terminal for the test steps, define two shortcuts:

`A=http://localhost:8090/api`
`post() { curl -s -w '  HTTP %{http_code}\n' -X POST -H 'content-type: application/json' "$A/$1" -d "$2"; }`

`curl -s $A/instances | jq` lists everything the agent knows. `<id>` is the `id` from an answer.

Cases 008, 011 and 012 look into a gateway process the agent did not start. They must also work with
the binary that has the raw Ethernet capability (`setcap`).

---

### TC_LauncherAgent_001_create_and_auto_allocate_port

**TestSets:** [LauncherAgent]

**Preconditions:**
- Common preconditions of this TestSet (see top of file)

**TestSteps:**
1. `post instances '{"name":"a","can_ifaces":["vcan0"]}'`
2. `post instances '{"name":"b","can_ifaces":["vcan0"]}'`

**Expected:**
- Step 1: `"grpc_port":50051`; step 2: `50052`. A defined instance reserves its port, also while it
  is stopped

---

### TC_LauncherAgent_002_start_independent_instances

**TestSets:** [LauncherAgent]

**Preconditions:**
- Two instances defined per TC_LauncherAgent_001, both referencing `vcan0`

**TestSteps:**
1. `post instances/<id>/start` for both
2. `boat --host localhost:50051 frame list-ifaces`, then the same with port 50052
3. `curl -s $A/instances/<id>/log` for both

**Expected:**
- Both start with distinct PIDs, both log `[Gateway] gRPC server listening
  on 0.0.0.0:<their own port>`
- Both independently reachable via the CLI at their respective ports

---

### TC_LauncherAgent_003_rejects_duplicate_explicit_port

**TestSets:** [LauncherAgent], [Error]

**Preconditions:**
- An instance already defined with `grpc_port: 50051` (running or not)

**TestSteps:**
1. `post instances '{"name":"c","grpc_port":50051}'`

**Expected:**
- Rejected with HTTP 400 and a message naming the port conflict; the
  existing instance is unaffected

---

### TC_LauncherAgent_004_delete_refused_while_running

**TestSets:** [LauncherAgent], [Error]

**Preconditions:**
- A running instance

**TestSteps:**
1. `curl -s -w '  HTTP %{http_code}\n' -X DELETE $A/instances/<id>`
2. `post instances/<id>/stop`, then repeat step 1

**Expected:**
- Step 1 refused with HTTP 409 naming the instance as still running
- Step 2's stop succeeds (`exit_code: 0`); the delete then succeeds

---

### TC_LauncherAgent_005_host_info

**TestSets:** [LauncherAgent]

**Preconditions:**
- Common preconditions of this TestSet (see top of file)

**TestSteps:**
1. `curl -s $A/host/info | jq`

**Expected:**
- Returns the host's hostname, its system CAN/Ethernet interfaces
  (read-only listing), discovered `boat_gateway` binaries under
  `build/{debug,release}`, and discovered plugin `.so` files

---

### TC_LauncherAgent_006_update_edit_in_place

**TestSets:** [LauncherAgent]

**Preconditions:**
- Common preconditions of this TestSet (see top of file)

**TestSteps:**
1. Change a stopped instance, but keep its port:
   `curl -s -X PUT -H 'content-type: application/json' $A/instances/<id> -d '{"name":"b2","can_ifaces":["vcan0","vcan1"],"grpc_port":50052}'`
2. `post instances/<id>/start`, then repeat step 1 with another name

**Expected:**
- Step 1 applies cleanly (same id, updated fields) -- submitting the
  instance's own current port back is not mistaken for a port conflict
  with itself
- Step 2 is refused with 409 (`"... is running; stop it first"`), matching
  `DELETE`'s running-refusal; the instance keeps running unaffected

---

### TC_LauncherAgent_007_invocation_independent_paths

**TestSets:** [LauncherAgent]

**Preconditions:**
- Agent NOT already running

**TestSteps:**
1. Start the agent via a relative path that itself contains `..`, from a
   sibling directory: `cd admin_gui && python3 ../ui/launcher_agent.py`
2. `curl -s $A/host/info | jq .gateway_bins`

**Expected:**
- Discovered gateway binary path is clean (`.../boat-platform/build/...`),
  not `.../admin_gui/../boat-platform/build/...` -- the agent's own path
  resolution must not depend on which directory or which relative path it
  was launched from

---

### TC_LauncherAgent_008_discovers_external_gateways

**TestSets:** [LauncherAgent]

**Preconditions:**
- Agent running
- A gateway started by hand, from `boat-platform/`:
  `BOAT_CAN_INTERFACES=vcan0 BOAT_GRPC_PORT=50077 BOAT_NODE_PLUGINS='build/debug/src/plugins/can_tp/can_tp.so?{"iface":"vcan0"}' ./build/debug/src/gateway/grpc_gateway/boat_gateway`

**TestSteps:**
1. `curl -s $A/instances | jq`
2. `post instances/external:<pid>/start`
   `curl -s -X DELETE $A/instances/external:<pid>`
   `curl -s $A/instances/external:<pid>`
3. `curl -s $A/instances/external:<pid>/log`
4. `post instances/external:<pid>/stop`

**Expected:**
- Step 1 includes an entry with `id: "external:<pid>"`, `managed: false`,
  and correct `can_ifaces`/`eth_ifaces`/`grpc_port`/`node_plugins`
  (including per-plugin config) recovered from the process's own
  environment -- alongside any agent-managed instances (`managed: true`)
- Step 2's three calls are each refused with HTTP 400 and a clear message
  ("... isn't managed by this agent ... only Stop and Adopt are supported")
- Step 3 returns a fixed explanatory log entry instead of erroring
- Step 4 actually terminates the process (`SIGTERM`); it no longer appears
  in a subsequent `GET /api/instances`

---

### TC_LauncherAgent_009_node_lifecycle

**TestSets:** [LauncherAgent]

**Preconditions:**
- Common preconditions of this TestSet (see top of file)
- A gateway on `vcan0` with port 50051; `candump vcan0` running

**TestSteps:**
1. `curl -s $A/node-scripts | jq -r '.scripts[].path'`
2. With the path of `cyclic_can_sender.py` from step 1:
   `post nodes '{"name":"n1","script_path":"<path>","target_host":"localhost:50051","extra_args":["--iface","vcan0","--can-id","0x345","--data","AB","--cycle-ms","200"]}'`
   `post nodes/<id>/start`
3. `curl -s -w '  HTTP %{http_code}\n' -X DELETE $A/nodes/<id>`
4. `curl -s $A/nodes/<id>/log`
5. `post nodes/<id>/stop`, then repeat step 3

**Expected:**
- Step 1: the four scripts in `boat-platform/nodes/`
- Step 2: `345  [1]  AB` appears every 200 ms
- Step 3: refused with HTTP 409, the node keeps running
- Step 4: the node's output, for example `sending 0x345 on vcan0 every 200 ms`
- Step 5: the frames stop, and the node is deleted

---

### TC_LauncherAgent_010_loopback_bind_by_default

**TestSets:** [LauncherAgent], [Error]

**Preconditions:**
- No agent on port 8095

**TestSteps:**
1. `BOAT_AGENT_PORT=8095 python3 ui/launcher_agent.py`; `ss -ltn | grep 8095`
2. Repeat with `BOAT_AGENT_BIND=` (set but empty)
3. Repeat with `BOAT_AGENT_BIND=0.0.0.0`
4. In each configuration, use this computer's network address (`hostname -I`):
   `curl http://<address>:8095/api/host/info`

**Expected:**
- Steps 1 and 2: listens on `127.0.0.1:8095` only -- an empty value means loopback, not every
  interface (this is a **BREAKING** change in v0.2.0)
- Step 3: listens on `0.0.0.0:8095` (the explicit opt-in for federated `admin_gui` use)
- Step 4: refused in steps 1-2, answered in step 3

---

### TC_LauncherAgent_011_adopt_external_gateway

**TestSets:** [LauncherAgent]

**Preconditions:**
- Agent running; a gateway started by hand as in TC_LauncherAgent_008

**TestSteps:**
1. `curl -s $A/instances | jq` -- find the `external:<pid>` row
2. `post instances/external:<pid>/adopt '{"name":"adopted-gw"}'`
3. `curl -s $A/instances | jq`
4. `post instances/<id>/stop`, then `post instances/<id>/start`

**Expected:**
- Step 1: row with `"managed": false`, `"status": "running"`, the gateway's real port,
  interfaces and plugin configs (recovered from `/proc/<pid>/environ`)
- Step 2: returns a new short id, `"name": "adopted-gw"`, `"managed": true`, same pid --
  the gateway is **not** restarted
- Step 3: the `external:` row is gone, replaced by the managed one
- Step 4: Stop signals the adopted pid and the gateway exits; Start spawns a fresh,
  normally-managed gateway with the same config (#40)

---

### TC_LauncherAgent_012_stopped_definitions_persist

**TestSets:** [LauncherAgent]

**Preconditions:**
- Common preconditions of this TestSet (see top of file)

**TestSteps:**
1. `post instances '{"name":"persist-me","can_ifaces":["vcan0"],"grpc_port":50071}'`
2. `ls -l /tmp/agent_state.json; cat /tmp/agent_state.json`
3. Start a gateway by hand as in TC_LauncherAgent_008. Restart the agent with the same state file,
   then `curl -s $A/instances | jq`

**Expected:**
- Step 2: mode `-rw-------` (0600); contains `persist-me` with `status` absent (definitions
  only); a *running* adopted/managed gateway is deliberately **not** in the file
- Step 3: `persist-me` is back as `stopped`, `managed: true`; a still-running hand-started
  gateway reappears as `external:<pid>`, not duplicated
