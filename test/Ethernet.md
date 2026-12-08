# TestSet: Ethernet

System-level tests for Ethernet frame handling: veth pairs and physical NICs (both
via `raw:`), send/subscribe, and capability requirements.

Common precondition: gateway running with `BOAT_ETH_INTERFACES=raw:veth0` and
`CAP_NET_RAW` (from `boat-platform/`: `cmake --build --preset <preset> --target setcap`,
rerun after every rebuild), where a veth
pair `veth0`/`veth1` exists and is up (unless stated otherwise). The interface is
still registered as `veth0` (no `raw:` in `--iface`/`--eth-iface`).

> **Why `raw:` even for a veth pair.** A plain `veth0` entry does **not** open the
> Linux interface: it selects `VirtualEthernetDriver`, which carries frames as UDP
> multicast (`239.255.0.1:51000`, TTL 1, loopback off) and uses `veth0` only as a
> label. Nothing reaches the `veth0` link, so `tcpdump -i veth1` sees nothing and
> frames injected on `veth1` never reach the gateway. Only `raw:<ifname>`
> (`RawSocketEthernetDriver`, `AF_PACKET`) puts frames on the actual link — for a
> veth pair exactly as for a physical NIC.

---

### TC_Ethernet_001_send_frame_cli

**TestSets:** [Ethernet], [CLI]

**Preconditions:**
- Running gateway with veth0 interface via:`BOAT_ETH_INTERFACES=raw:veth0 ./build/debug/src/gateway/grpc_gateway/boat_gateway`
- `tcpdump -i veth1 -x` running (captures what leaves via veth0's peer)

**TestSteps:**
1. `boat frame send --bus-type ethernet --ethertype 0x0800 --dst-ip 10.0.0.1 --data AABB`

**Expected:**
- CLI reports success
- `tcpdump` on the peer interface shows the frame with EtherType 0x0800 and the payload

---

### TC_Ethernet_002_subscribe

**TestSets:** [Ethernet], [CLI]

**Preconditions:**
- `boat frame subscribe --bus-types ethernet` running
- Root/CAP_NET_RAW (raw `AF_PACKET` send, same privilege the replay path needs)

**TestSteps:**
1. Inject a frame from outside the gateway onto `veth1`:
   `sudo python3 test/fixtures/eth/send_raw_frame.py --iface veth1 --src 02:00:00:00:00:01 --dst 02:00:00:00:00:02 --ethertype 0x88B5 --data DEADBEEF`
   (no scapy/tcpreplay dependency; the script builds the Ethernet header and
   sends one frame on a raw socket)

**Expected:**
- The subscriber prints one line with the local time as `hh:mm:ss:ms`, for example
  `14:03:27:512  [ETHERNET]  veth0  02:00:00:00:00:01 -> 02:00:00:00:00:02  type=0x88B5  [4B]  DE AD BE EF`
  (#121). The payload may be padded with zeros to the minimum Ethernet length

---

### TC_Ethernet_003_mixed_subscribe_can_and_eth

**TestSets:** [Ethernet], [CAN], [CLI]

**Preconditions:**
- Gateway running with both `BOAT_CAN_INTERFACES=vcan0` and `BOAT_ETH_INTERFACES=raw:veth0`
- `boat frame subscribe --bus-types can,ethernet` running

**TestSteps:**
1. `cansend vcan0 100#01`
2. Send an Ethernet frame via `boat frame send --bus-type ethernet ...`

**Expected:**
- The single subscriber stream shows both frames, each tagged with its bus type

---

### TC_Ethernet_004_physical_nic_requires_raw_prefix_and_cap

**TestSets:** [Ethernet], [Hardware], [Error]

**Preconditions:**
- Gateway binary WITHOUT `cap_net_raw`

**TestSteps:**
1. Start the gateway with `BOAT_ETH_INTERFACES=raw:eth0` (no setcap applied)
2. Apply `cmake --build --preset <preset> --target setcap` (or the `sudo setcap` line
   printed in step 1) and start again

**Expected:**
- Step 1: `[Gateway] ERROR: raw Ethernet interface 'eth0' needs CAP_NET_RAW (Operation
  not permitted)`, followed by the exact `sudo setcap cap_net_raw+ep <path>` for the
  binary that was started and a note that rebuilding drops the capability — not a
  silent failure. `boat config show` lists the same warning with `<gateway binary>` in
  place of the path
- Step 2: gateway starts and registers `eth0`

---

### TC_Ethernet_005_self_sent_flag

**TestSets:** [Ethernet], [Plugins]

**Preconditions:**
- The test metadata plugin declaring `eth`, logging received frame flags:
  `BOAT_NODE_PLUGINS='<build>/src/tests/frame_meta_plugin.so?{"out":"/tmp/eth_meta.log","buses":"eth"}'`

**TestSteps:**
1. Have the plugin publish one Ethernet frame
2. Send eth frame via gateway like:`boat frame send --bus-type ethernet --ethertype 0x0800 --dst-ip 10.0.0.1 --data AABB`
3. Send eth frame from outside gateway like: `sudo python3 test/fixtures/eth/send_raw_frame.py --iface veth1 --src 02:00:00:00:00:01 --dst 02:00:00:00:00:02 --ethertype 0x88B5 --data DEADBEEF`
4. Inspect the flags of the echo the plugin receives back via: `cat /tmp/eth_meta.log`

**Expected:**
- Step 2. Flag shall be 1
- Step 3. Flag shall be 0


---

### TC_Ethernet_006_tcp_send_unimplemented

**TestSets:** [Ethernet], [Frame], [Error]

**Preconditions:**
- Gateway running

**TestSteps:**
1. Attempt a raw frame send with bus type TCP via the gRPC `FrameService.SendFrame`
   (e.g. from the Python SDK)

**Expected:**
- The call returns gRPC status `UNIMPLEMENTED` — TCP is driven through the TCP
  plugin's connection API, not raw frame send
