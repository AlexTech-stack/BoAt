# TestSet: CanTp

System-level tests for the CAN Transport Protocol plugin (ISO 15765-2): session configuration,
segmentation, flow control, timeouts, addressing modes, CAN FD, padding, error reporting.

ISO-TP sends messages of up to 4095 bytes over CAN. Short ones fit into a Single Frame. Longer ones
start with a First Frame; the receiver answers with a Flow Control, then Consecutive Frames follow.

**Setup for the whole set:** two CanTp instances that talk to each other, one on `vcan2` (tester) and
one on `vcan3` (ECU). The kernel's CAN gateway connects the two interfaces like one bus.

1. Once, after `vcan2` and `vcan3` exist (see [TestSuite.md](TestSuite.md#before-you-start)):
   `sudo modprobe can-gw && sudo cangw -A -s vcan2 -d vcan3 -e && sudo cangw -A -s vcan3 -d vcan2 -e`
2. Gateway, from `boat-platform/`:
   `BOAT_CAN_INTERFACES=vcan2,vcan3 BOAT_NODE_PLUGINS='build/debug/src/plugins/can_tp/can_tp.so?{"iface":"vcan2"},build/debug/src/plugins/can_tp/can_tp.so?{"iface":"vcan3"}' ./build/debug/src/gateway/grpc_gateway/boat_gateway`
3. `candump vcan2` in another terminal

Good to know:

- `--nsdu-id` is the number of a session, hex or decimal. `--iface` selects the plugin instance; every
  instance has its own sessions
- Configuring an existing session again overwrites it. Restart the gateway if a case reports that a
  `target_addr` is already used
- With real hardware, use `can0` and `can1` on one bus instead of `vcan2`, `vcan3` and `cangw`
- Remove the connection later with `sudo cangw -F` (this deletes all `cangw` rules)

---

### TC_CanTp_001_configure_session

**TestSets:** [CanTp], [CLI]

**Preconditions:**
- Setup of this TestSet (see top of file)

**TestSteps:**
1. Tester: `boat can-tp configure --nsdu-id 0x1 --source-addr 0x101 --target-addr 0x102 --iface vcan2`
2. ECU: `boat can-tp configure --nsdu-id 0x2 --source-addr 0x102 --target-addr 0x101 --iface vcan3`
3. `boat can-tp list-sessions`

**Expected:**
- Both sessions are listed with their addresses, `rx_state` and `tx_state` are `IDLE`. The other
  commands only need `--nsdu-id` and `--iface` from now on

---

### TC_CanTp_002_single_frame_send

**TestSets:** [CanTp], [CAN]

**Preconditions:**
- Sessions from TC_CanTp_001

**TestSteps:**
1. `boat can-tp send --nsdu-id 0x1 --data 0102030405 --iface vcan2`

**Expected:**
- One Single Frame: `101  [8]  05 01 02 03 04 05 CC CC` (`05` = length, `CC` = padding)

---

### TC_CanTp_003_multi_frame_segmentation

**TestSets:** [CanTp], [CAN]

**Preconditions:**
- Sessions from TC_CanTp_001
- In another terminal: `PYTHONUNBUFFERED=1 boat can-tp subscribe`

**TestSteps:**
1. `boat can-tp send --nsdu-id 0x1 --data 000102030405060708090A0B0C0D0E0F10111213 --iface vcan2`

**Expected:**
- `candump` shows the whole transfer:
  - First Frame `101  10 14 00 01 02 03 04 05` (`0x14` = 20 bytes)
  - Flow Control of the ECU `102  30 00 00 CC CC CC CC CC`
  - Consecutive Frames `101  21 06 07 08 09 0A 0B 0C` and `101  22 0D 0E 0F 10 11 12 13`
- The subscriber shows the complete 20 bytes for `nsdu_id` `0x2`

---

### TC_CanTp_004_always_on_reception

**TestSets:** [CanTp], [Plugins]

**Preconditions:**
- Sessions from TC_CanTp_001; no simulation running
- In another terminal: `PYTHONUNBUFFERED=1 boat can-tp subscribe --nsdu-id 0x1`

**TestSteps:**
1. Send a Single Frame to the tester by hand: `cansend vcan2 102#0102030405`

**Expected:**
- The subscriber shows the data `02`: the length byte says 1, so only the first data byte counts.
  Reception works without a running simulation

---

### TC_CanTp_005_send_without_configuration

**TestSets:** [CanTp], [Error]

**Preconditions:**
- Setup of this TestSet; session `0x999` never configured

**TestSteps:**
1. `boat can-tp send --nsdu-id 0x999 --data 01 --iface vcan2`
2. `boat can-tp send --nsdu-id 0x999 --data 01`

**Expected:**
- Step 1: `RPC error [FAILED_PRECONDITION]: no N-SDU connection configured for nsdu_id=0x999; call
  Configure first`
- Step 2: `FAILED_PRECONDITION` as well, with the request to use `--iface`, because two instances are
  loaded
- Nothing on the bus

---

### TC_CanTp_006_n_bs_timeout

**TestSets:** [CanTp], [Timeout]

**Preconditions:**
- A sender whose target address nobody answers on:
  `boat can-tp configure --nsdu-id 0x3 --source-addr 0x103 --target-addr 0x104 --iface vcan3 --n-bs-ms 3000`

**TestSteps:**
1. `boat can-tp send --nsdu-id 0x3 --data 1122334455667788 --iface vcan3; boat can-tp list-sessions`
2. Wait 3 s, then `boat can-tp list-sessions`

**Expected:**
- Step 1: the `tx_state` of `0x3` is `WAIT_FC`
- Step 2: it is `IDLE` again: the session gives up after `--n-bs-ms` instead of waiting forever

---

### TC_CanTp_007_n_cr_timeout

**TestSets:** [CanTp], [Timeout]

**Preconditions:**
- `boat can-tp configure --nsdu-id 0x4 --source-addr 0x105 --target-addr 0x106 --iface vcan2 --n-cr-ms 3000`

**TestSteps:**
1. Send only a First Frame: `cansend vcan2 106#1026010203040506; boat can-tp list-sessions`
2. Wait 3 s, then `boat can-tp list-sessions`

**Expected:**
- Step 1: the `rx_state` of `0x4` is `WAIT_CF`
- Step 2: it is `IDLE` again, after `--n-cr-ms`

---

### TC_CanTp_008_extended_addressing

**TestSets:** [CanTp], [CAN]

**Preconditions:**
- Two connections configured with `--addressing-mode extended`
`boat can-tp configure --nsdu-id 0x5 --source-addr 0x107 --target-addr 0x108 --iface vcan2  --n-cr-ms 3000 --addressing-mode extended`
`boat can-tp configure --nsdu-id 0x6 --source-addr 0x108 --target-addr 0x107 --iface vcan3  --n-cr-ms 3000 --addressing-mode extended`

**TestSteps:**
1. In another terminal: `PYTHONUNBUFFERED=1 boat can-tp subscribe`
2. Send a multi-frame payload in both directions:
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
1. In another terminal: `PYTHONUNBUFFERED=1 boat can-tp subscribe`
2. Send different payloads to each of the two `nsdu_id`s sharing the
   `target_addr`
   `cansend vcan3 110#0A0411223344CCCC` for nsdu-id 0x7
   `cansend vcan3 110#0B0455667788CCCC` for nsdu-id 0x8

**Expected:**
- `0x7` receives `11223344` and `0x8` receives `55667788`, although both use the same CAN ID -- this is the actual functional point of extended/mixed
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
`boat can-tp configure --nsdu-id 0x13 --source-addr 0x101 --target-addr 0x102 --iface vcan2`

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
- Setup of this TestSet (see top of file)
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
- Sessions from TC_CanTp_001

**TestSteps:**
1. `boat can-tp send --nsdu-id 0x1 --data $(python3 -c "print('AB'*4096)") --iface vcan2; echo rc=$?`
2. `boat can-tp send --nsdu-id 0x1 --data $(python3 -c "print('AB'*4095)") --iface vcan2; echo rc=$?`

**Expected:**
- Step 1: `RPC error [INVALID_ARGUMENT]: payload exceeds the 4095-byte ISO 15765-2 FF_DL limit;
  the 32-bit length escape is not implemented`, `rc=1`, nothing on the bus (#71)
- Step 2: `multi-frame initiated`, `rc=0`; `candump` shows the First Frame `101  1F FF AB ...`
  (length `0xFFF` = 4095) and, after 585 Consecutive Frames, the last one `101  29 AB CC CC ...`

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
