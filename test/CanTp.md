# TestSet: CanTp

System-level tests for the CAN Transport Protocol plugin (ISO 15765-2): session
configuration, segmentation, flow control, timeouts, addressing modes, CAN FD,
padding, error/event reporting, and always-on behavior.

Common precondition: gateway running with `BOAT_CAN_INTERFACES=vcan2` and
`BOAT_NODE_PLUGINS=<path>/can_tp.so?{"iface":"vcan2"}`. `--nsdu-id` must be
numeric (hex or decimal) -- the CLI parses it via `int(x, 0)`, so a
non-numeric identifier like the literal string `diag` is rejected, not
accepted as an opaque label.

Several cases below need two independently-addressable connections talking to
each other (a "tester(1)" and an "ECU(2)") to observe real protocol behavior rather
than injecting raw frames by hand.
There are different way to get that:
1. One gateway with two plugins in virtual environment vcan2 and vcan3 (Recommended)

1.1 Prepare environment:
Create and start virtual cans:
	- sudo modprobe vcan
	- sudo ip link add dev vcan2 type vcan
	- sudo ip link add dev vcan3 type vcan
	- sudo ip link set up vcan2
	- sudo ip link set up vcan3
Use can-gw kernel to connect the created vcans
	- sudo modprobe can-gw
	- sudo cangw -A -s vcan2 -d vcan3 -e
	- sudo cangw -A -s vcan3 -d vcan2 -e

1.2 Start gateway:
One instance with two can-tp plugin instances with different interfaces:
	- `BOAT_NODE_PLUGINS='build/debug/src/plugins/can_tp/can_tp.so?{"iface":"vcan2"}','build/debug/src/plugins/can_tp/can_tp.so?{"iface":"vcan3"}' BOAT_CAN_INTERFACES=vcan2,vcan3 ./build/debug/src/gateway/grpc_gateway/boat_gateway`

1.3 Remove environment:
Remove cangw rules and unload the module
	- sudo cangw -F
	- sudo rmmod can-gw
Remove interfaces:
	- sudo ip link set down vcan2
	- sudo ip link set down vcan3
	- sudo ip link delete vcan2
	- sudo ip link delete vcan3

2. Same as 1. but with two real interfaces and connect them physically on a bus.
3. Run one gateway with one plugin and use canutils or a python script to simulate communication partner
4. Run two instances of the gateway with one can-tp plugin each. Address the different gateway via --host flag (not tested at this point)

---

### TC_CanTp_001_configure_session

**TestSets:** [CanTp], [CLI]

**Preconditions:**
- running gateway with cantp plugin:
Recommended:
BOAT_NODE_PLUGINS='build/debug/src/plugins/can_tp/can_tp.so?{"iface":"vcan2"}','build/debug/src/plugins/can_tp/can_tp.so?{"iface":"vcan3"}' BOAT_CAN_INTERFACES=vcan2,vcan3 ./build/debug/src/gateway/grpc_gateway/boat_gateway

**TestSteps:**
1. `boat can-tp configure --nsdu-id 0x1 --source-addr 0x101 --target-addr 0x102 --iface vcan2` 

**Expected:**
- Configuration is accepted; subsequent `send`/`remove`/`subscribe` calls with
  `--nsdu-id 0x1` use these addresses without needing them again

---

### TC_CanTp_002_single_frame_send

**TestSets:** [CanTp], [CAN]

**Preconditions:**
- Session configured (TC_CanTp_001); `candump vcan2` running

**TestSteps:**
1. `boat can-tp send --nsdu-id 0x1 --data 0102030405 --iface vcan2` (≤ 7 bytes, no
   addresses on `send` -- they come from `configure`)

**Expected:**
- Exactly one CAN frame with ID 0x101: a Single Frame (PCI 0x05) carrying the
  payload, padded to the connection's `can_dlc` with the configured pad byte
  (default `0xCC`)

---

### TC_CanTp_003_multi_frame_segmentation

**TestSets:** [CanTp], [CAN]

**Preconditions:**
- Two connections configured as a tester/ECU pair (see top-of-file note);
  `candump` running on the bus

**TestSteps:**
1. Send a payload larger than one frame (e.g. 20 bytes) via e.g.:
  `boat can-tp send --nsdu-id 1 --data 0102030405060708090A12344848845315168468161354354511544477487484840011235551 --iface vcan2`

**Expected:**
- A First Frame (PCI `0x1x`) with the total length, followed -- after the
  peer's Flow Control -- by Consecutive Frames (PCI `0x2x`) with incrementing
  sequence numbers until the payload is complete; the peer's reassembled data
  matches the input exactly

---

### TC_CanTp_004_always_on_reception

**TestSets:** [CanTp], [Plugins]

**Preconditions:**
- Session configured (TC_CanTp_001)

**TestSteps:**
1. subscribe to a nsdu-id e.g. `boat can-tp subscribe --nsdu-id 1 `
2. Inject a Single Frame onto `vcan2` addressed to the
   configured target (e.g. `cansend vcan2 102#0102030405`)

**Expected:**
- The CanTp plugin reacts (visible via `boat can-tp subscribe` or the gateway
  log).
- message is received and ISO-TP payload is displayed. "02"

---

### TC_CanTp_005_send_without_configuration

**TestSets:** [CanTp], [Error]

**Preconditions:**
- Freshly started gateway; `nsdu-id` `0x999` never configured

**TestSteps:**
1. `boat can-tp send --nsdu-id 0x999 --data 01`

**Expected:**
- A clear error (`FAILED_PRECONDITION`, "no N-SDU connection configured") --
  no partial transmission

---

### TC_CanTp_006_n_bs_timeout

**TestSets:** [CanTp], [Timeout]

**Preconditions:**
- Session configured as a sender with a long `--n-bs-ms` (e.g. `3000`) and a
  `--target-addr` nobody is configured to respond on e.g.
`boat can-tp configure --nsdu-id 0x3 --source-addr 0x103 --target-addr 0x104 --iface vcan3  --n-bs-ms 3000`

**TestSteps:**
1. `boat can-tp send --nsdu-id 0x3 --data 1122334455667788 --iface vcan3` (forces multi-frame)
2. Poll `boat can-tp list-sessions` for `tx_state`

**Expected:**
- `tx_state` shows `WAIT_FC` immediately after the send, then reverts to
  `IDLE` once `--n-bs-ms` elapses -- the session self-recovers instead of
  hanging forever

---

### TC_CanTp_007_n_cr_timeout

**TestSets:** [CanTp], [Timeout]

**Preconditions:**
- Session configured as a receiver with a longer `--n-cr-ms` (e.g. `3000`)
`boat can-tp configure --nsdu-id 0x4 --source-addr 0x105 --target-addr 0x106 --iface vcan2  --n-cr-ms 3000`
**TestSteps:**
1. Inject a First Frame via `cansend vcan2 106#1026010203040506` addressed to the configured session,
   then send no Consecutive Frames at all
2. Poll `boat can-tp list-sessions` for `rx_state`

**Expected:**
- `rx_state` shows `WAIT_CF` after the FF, then reverts to `IDLE` once
  `--n-cr-ms` elapses

---

### TC_CanTp_008_extended_addressing

**TestSets:** [CanTp], [CAN]

**Preconditions:**
- Two connections configured with `--addressing-mode extended`
`boat can-tp configure --nsdu-id 0x5 --source-addr 0x107 --target-addr 0x108 --iface vcan2  --n-cr-ms 3000 --addressing-mode extended`
`boat can-tp configure --nsdu-id 0x6 --source-addr 0x108 --target-addr 0x107 --iface vcan3  --n-cr-ms 3000 --addressing-mode extended`

**TestSteps:**
1. Start obeservation of vcan2 or vcan3 (they are connected) via `candump vcan2`
   and in other terminal `boat can-tp subscribe`
2. Send a multi-frame payload from one to the other
`boat can-tp send --nsdu-id 0x5 --data 1122334466778899AABBCCDDEEFFAABBCCDDDDDD --iface vcan2`
`boat can-tp send --nsdu-id 0x6 --data 1122334466778899AABBCCDDEEFFAABBCCDDDDDD --iface vcan3`

**Expected:**
- Every SF/FF/CF/FC carries the address byte (N_TA) (by default low byte of the target address -> in this case 07 and 08) as its first payload
  byte 
- The receiver reassembles the payload correctly. Shown in `boat can-tp subscribe`

---

### TC_CanTp_009_mixed_addressing_disambiguation

**TestSets:** [CanTp], [CAN]

**Preconditions:**
- Two connections configured with `--addressing-mode mixed`, the **same**
  `--target-addr`, and distinct `--address-byte` values
`boat can-tp configure --nsdu-id 0x7 --source-addr 0x111 --target-addr 0x110 --iface vcan3 --addressing-mode mixed --address-byte 0xA`
`boat can-tp configure --nsdu-id 0x8 --source-addr 0x111 --target-addr 0x110 --iface vcan3 --addressing-mode mixed --address-byte 0xB`

**TestSteps:**
1. Subscribe to both receiving connections `boat can-tp subscribe` (subscribes to all)
2. Send different payloads to each of the two `nsdu_id`s sharing the
   `target_addr`
   `cansend vcan3 110#0A0411223344CCCC` for nsdu-id 0x7
   `cansend vcan3 110#0B0411223344CCCC` for nsdu-id 0x8

**Expected:**
- Each receiver gets only the payload addressed to it, disambiguated by the
  address byte -- this is the actual functional point of extended/mixed
  addressing (multiplexing several logical connections onto one CAN ID)

---

### TC_CanTp_010_configure_rejects_ambiguous_target_addr

**TestSets:** [CanTp], [Error]

**Preconditions:**
- A connection already configured with a `--target-addr` and
  `--addressing-mode normal` (no address byte)
  e.g. `boat can-tp configure --nsdu-id 0x1 --source-addr 0x101 --target-addr 0x102 --iface vcan2`

**TestSteps:**
1. configure a second connection (different `nsdu_id`) with same target address as in precondition
`boat can-tp configure --nsdu-id 0x3 --source-addr 0x101 --target-addr 0x102 --iface vcan2`

**Expected:**
- Rejected with `FAILED_PRECONDITION` -- sharing a `target_addr` is only
  permitted when every sharer has a distinct address byte (`extended`/
  `mixed`); anything else has no way to be told apart on RX

---

### TC_CanTp_011_configure_rejects_busy_session

**TestSets:** [CanTp], [Error]

**Preconditions:**
- A session that can be held in the middle of a multi-frame reception for 5 s
  (`--n-cr-ms 5000`):
  `boat can-tp configure --nsdu-id 0x3 --source-addr 0x101 --target-addr 0x103 --iface vcan2 --n-cr-ms 5000`

**TestSteps:**
1. Start a multi-frame transfer with a First Frame and send no Consecutive Frames:
   `cansend vcan2 103#1026010203040506`
2. Within 5 s, configure the same session again, on the **same** `--iface`:
   `boat can-tp configure --nsdu-id 0x3 --source-addr 0x101 --target-addr 0x103 --iface vcan2 --n-cr-ms 5000`
   (optional: `boat can-tp list-sessions` shows `rx_state` = `WAIT_CF`)
3. Wait until the 5 s are over, then repeat the command from step 2

**Expected:**
- Step 2: rejected with `FAILED_PRECONDITION` (`nsdu_id=0x3 has an active transfer in progress`)
  rather than silently discarding the in-flight transfer (AUTOSAR CanTp123)
- Step 3: accepted, because the transfer has timed out

Note: `--iface` selects the CanTp plugin instance, and every instance has its own sessions.
With `--iface vcan3` step 2 would create a second, independent session and be accepted, even
though can-gw connects vcan2 and vcan3 to one bus.

---

### TC_CanTp_012_29bit_normal_fixed_addressing

**TestSets:** [CanTp], [CAN]

**Preconditions:**
- Two connections configured with 29-bit `--source-addr`/`--target-addr`
  values in the conventional `0x18DA<TA><SA>`/`0x18DB<TA><SA>` ("Normal
  Fixed") form, e.g. `--source-addr 0x18DAF110 --target-addr 0x18DA10F1`
  `boat can-tp configure --nsdu-id 0x4 --source-addr 0x18DAF110 --target-addr 0x18DA10F1 --iface vcan2`
  `boat can-tp configure --nsdu-id 0x5 --target-addr 0x18DAF110 --source-addr 0x18DA10F1 --iface vcan3`


**TestSteps:**
1. Send a payload from one to the other
  `boat can-tp send --nsdu-id 0x4 --data 112AAAAAAAAAAAAAAAAAAAAAA23344 --iface vcan2`
  `boat can-tp send --nsdu-id 0x5 --data 11223344 --iface vcan3`

**Expected:**
- The frame goes out with a 29-bit (extended-format) CAN ID; the peer
  receives and reassembles it correctly

---

### TC_CanTp_013_can_fd_brs

**TestSets:** [CanTp], [CAN]

**Preconditions:**
- Bus/interfaces configured for (virtual) CAN FD and added to gateway and plugins 
  e.g.
 `sudo ip link add dev vcanfd0 type vcan`
 `sudo ip link add dev vcanfd1 type vcan`
 `sudo ip link set dev vcanfd0 mtu 72`
 `sudo ip link set dev vcanfd1 mtu 72`
 `sudo ip link set dev vcanfd0 up`
 `sudo ip link set dev vcanfd1 up`
 `sudo cangw -A -X -s vcanfd0 -d vcanfd1 -e`
 `sudo cangw -A -X -s vcanfd1 -d vcanfd0 -e`
 `BOAT_NODE_PLUGINS='build/debug/src/plugins/can_tp/can_tp.so?{"iface":"vcanfd0"}','build/debug/src/plugins/can_tp/can_tp.so?{"iface":"vcanfd1"}'  BOAT_CAN_INTERFACES=vcanfd0,vcanfd1  ./build/debug/src/gateway/grpc_gateway/boat_gateway`
- Connection configured with `--dlc 64 --brs`
- Connection without `--brs`
 `boat can-tp configure --nsdu-id 0xA --source-addr 0xA01 --target-addr 0xA02 --iface vcanfd0 --dlc 64 --brs`
 `boat can-tp configure --nsdu-id 0xB --source-addr 0xA02 --target-addr 0xA01 --iface vcanfd1 --dlc 64`

**TestSteps:**
1. capture with `candump -x vcanfd0` (shows the BRS flag)
2. send message from 0xA e.g.
 `boat can-tp send --nsdu-id 0xA --data 11223344 --iface vcanfd0`
3. send message from 0xB e.g
 `boat can-tp send --nsdu-id 0xB --data 11223344 --iface vcanfd1` 

**Expected:**
- Step 2: Frames go out with the BRS flag set
- Step 3: Frames go out with the BRS flag not set
- optional: Messages are filled up to 64Byte with padding bytes (default CC)

---

### TC_CanTp_014_pad_byte_configurable

**TestSets:** [CanTp], [CAN]

**Preconditions:**
- Connection configured with a custom `--pad-byte` (hex or decimal) e.g.
  `boat can-tp configure --nsdu-id 0xA --source-addr 0xA01 --target-addr 0xA02 --iface vcanfd0 --dlc 64 --brs --pad-byte 0xAB`

**TestSteps:**
1. Start capture with `candump -x vcanfd0`
2. Send a short payload (triggers padding) e.g:
  `boat can-tp send --nsdu-id 0xA --data 11223344 --iface vcanfd0`

**Expected:**
- Unused trailing bytes are filled with the configured pad byte, not the
  ISO/AUTOSAR default `0xCC`

---

### TC_CanTp_015_subscribe_errors

**TestSets:** [CanTp], [Error]

**Preconditions:**
- Gateway running with two CanTp instances on vcan2/vcan3, connected via can-gw (see top of file)
- A session with a small receive buffer and long timeouts:
  `boat can-tp configure --nsdu-id 0x9 --source-addr 0x121 --target-addr 0x122 --iface vcan2 --rx-buffer 20 --n-bs-ms 10000 --n-cr-ms 5000`
- In a second terminal: `PYTHONUNBUFFERED=1 boat can-tp subscribe-errors --iface vcan2`
- Optional, in a third terminal: `candump vcan2`

**TestSteps:**
1. Wrong sequence number: First Frame, then a Consecutive Frame with number 2 instead of 1
   (paste both at once):
   `cansend vcan3 122#100A010203040506; cansend vcan3 122#220708090ACCCCCC`
2. Local buffer overflow: announce 38 bytes, the buffer holds 20:
   `cansend vcan3 122#1026010203040506`
3. Overflow reported by the peer: start a multi-frame send, then answer with FC(Overflow)
   within 10 s:
   `boat can-tp send --nsdu-id 0x9 --data 112233445566778899AA --iface vcan2`
   `cansend vcan3 122#320000`
4. Missing Consecutive Frame: send only a First Frame and wait 5 s:
   `cansend vcan3 122#100A010203040506`

**Expected:**
- Each step produces exactly one error event with `nsdu_id` `0x9` and `iface` `vcan2`:

| Step | result | message |
|---|---|---|
| 1 | `WRONG_SN` | `expected CF seq 1, got 2` |
| 2 | `BUFFER_OVFLW` | `FF_DL (38) exceeds rx_buffer_size (20)` |
| 3 | `BUFFER_OVFLW` | `peer sent FC(Overflow) -- aborting transfer` |
| 4 | `TIMEOUT_CR` | `N_Cr expired after 5000ms waiting for the next Consecutive Frame` |

- Optional, step 2: `candump` shows the gateway's FC(Overflow) `121#320000CCCCCCCCCC`

Note: `TIMEOUT_BS`, `INVALID_FS` and `WFT_OVRN` are covered by TC_CanTp_017.

---

### TC_CanTp_016_ff_dl_4095_limit

**TestSets:** [CanTp], [Error]

**Preconditions:**
- Gateway with running e.g.
  `BOAT_NODE_PLUGINS='build/debug/src/plugins/can_tp/can_tp.so?{"iface":"vcan2"}','build/debug/src/plugins/can_tp/can_tp.so?{"iface":"vcan3"}'  BOAT_CAN_INTERFACES=vcan2,vcan3  ./build/debug/src/gateway/grpc_gateway/boat_gateway`
- `boat can-tp configure --nsdu-id 0x1 --source-addr 0x101 --target-addr 0x102 --iface vcan2`
- `boat can-tp configure --nsdu-id 0x2 --source-addr 0x102 --target-addr 0x101 --iface vcan3`

**TestSteps:**
1. `boat can-tp send --nsdu-id 0x1 --data $(python3 -c "print('AB'*4096)") --iface vcan2; echo rc=$?`
2. `boat can-tp send --nsdu-id 0x1 --data $(python3 -c "print('AB'*4095)") --iface vcan2; echo rc=$?`

**Expected:**
- Step 1: `RPC error [INVALID_ARGUMENT]: payload exceeds the 4095-byte ISO 15765-2 FF_DL limit;
  the 32-bit length escape is not implemented`, `rc=1`, nothing on the bus (#71)
- Step 2: `multi-frame initiated`, `rc=0`; `candump` shows a First Frame `101#1FFFABABAB...`
  (FF_DL = 0xFFF) goes up to 101#29ABCCCCCCCCCCCC 
- optional Step 2: with no peer it ends in an N_Bs timeout

---

### TC_CanTp_017_malformed_flow_control

**TestSets:** [CanTp], [Error], [Timeout]

**Preconditions:**
- running config with long --n-bs-ms value to have time to inject e.g. 10s
 `boat can-tp configure --nsdu-id 0x3 --source-addr 0x104 --target-addr 0x105 --iface vcan2 --n-bs-ms 10000`
- `PYTHONUNBUFFERED=1 boat can-tp subscribe-errors` running in a second terminal
  (unbuffered, or redirected output is lost when the subscriber is stopped)

**TestSteps:**
1. Send a message with multi frame payload (`boat can-tp send --nsdu-id 0x3 --data $(python3 -c "print('AB'*4095)") --iface vcan2`), then immediately
   `cansend vcan3 105#33000000` (Flow Status 3 is invalid)
2. Send again, then `cansend vcan3 105#30` (FC missing its BS/STmin bytes)
3. Send again, then six times `cansend vcan3 105#31000000` (FC Wait) in quick succession

**Expected:**
- Step 1: error `INVALID_FS` -- `peer sent invalid Flow Status 3`
- Step 2: the short FC is ignored; ~10000 ms later `TIMEOUT_BS` -- `N_Bs expired after 10000ms
  waiting for Flow Control`
- Step 3: `WFT_OVRN` -- `N_WFTmax exceeded (4 consecutive FC(Wait) frames)`
- Each error carries `nsdu_id 0x3` and `iface vcan2`
- the gateway stays up
