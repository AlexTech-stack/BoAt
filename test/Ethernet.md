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
- `sudo tcpdump -i veth1 -e -x` running: what the gateway sends on `veth0` arrives at `veth1`

**TestSteps:**
1. `boat frame send --bus-type ethernet --iface veth0 --ethertype 0x88B5 --src-mac 02:00:00:00:00:01 --dst-mac 02:00:00:00:00:02 --data AABB`

**Expected:**
- `Frame sent: bus_type=ethernet iface=veth0`
- `tcpdump` shows `02:00:00:00:00:01 > 02:00:00:00:00:02`, EtherType `0x88b5` and the data `aabb`,
  possibly padded with zeros to the minimum length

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
- Gateway binary WITHOUT `cap_net_raw`:
  `sudo setcap -r boat-platform/build/debug/src/gateway/grpc_gateway/boat_gateway`

**TestSteps:**
1. Start the gateway with `BOAT_ETH_INTERFACES=raw:eth0` (use the name of your network card, see
   `ip -br link`; no setcap applied)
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
- Gateway running with the test plugin `frame_meta_plugin`, which logs every received frame as
  `bus|interface|flags` (from `boat-platform/`):
  `BOAT_ETH_INTERFACES=raw:veth0 BOAT_NODE_PLUGINS='build/debug/src/tests/frame_meta_plugin.so?{"out":"/tmp/eth_meta.log","buses":"eth"}' ./build/debug/src/gateway/grpc_gateway/boat_gateway`

**TestSteps:**
1. Send through the gateway: `boat frame send --bus-type ethernet --iface veth0 --ethertype 0x88B5 --data AABB`
2. Send from outside: `sudo python3 test/fixtures/eth/send_raw_frame.py --iface veth1 --src 02:00:00:00:00:01 --dst 02:00:00:00:00:02 --ethertype 0x88B5 --data DEADBEEF`
3. `cat /tmp/eth_meta.log`

**Expected:**
- `eth|veth0|1` for the gateway's own frame (`BOAT_ETH_FLAG_SELF_SENT`), then `eth|veth0|0` for the
  external one

---

### TC_Ethernet_006_tcp_send_unimplemented

**TestSets:** [Ethernet], [Frame], [Error]

**Preconditions:**
- Gateway running

**TestSteps:**
1. Send a TCP frame with the Python SDK:
   `python3 -c "from boat.client import BoAtClient; from boat.v1 import frame_pb2 as f; BoAtClient().frame.SendFrame(f.SendFrameRequest(frame=f.Frame(bus_type=f.Frame.TCP)))"`

**Expected:**
- The last lines contain `StatusCode.UNIMPLEMENTED` and `TCP is connection-oriented; use the TCP
  plugin, not FrameService.SendFrame`
