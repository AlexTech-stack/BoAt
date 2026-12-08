# TestSet: Recording

System-level tests for trace recording via the CLI (`boat trace start/stop/status`)
and the Recorder web UI (port 8083), across all supported output formats.

Common precondition: gateway running with `BOAT_CAN_INTERFACES=vcan0` and
`BOAT_ETH_INTERFACES=raw:veth0` with `CAP_NET_RAW` (a plain `veth0` entry is the
UDP-multicast virtual driver and never opens the veth link — see `Ethernet.md`);
Recorder running (`python3 ui/recorder.py`); the `boat trace` commands need it too. The files are
written to `traces/`.

"Generate 20 CAN frames" means: `for i in $(seq 20); do cansend vcan0 $(printf %03X $((0x200+i)))#AABB; done`

"Generate Ethernet traffic" below means, unless a case says otherwise, 10 frames
injected from outside the gateway onto the veth peer, so the recording captures
real wire RX rather than only the gateway's own echoes:
`for i in $(seq 10); do sudo python3 test/fixtures/eth/send_raw_frame.py --iface veth1 --src 02:00:00:00:00:01 --dst 02:00:00:00:00:02 --ethertype 0x88B5 --data DEADBEEF; done`

---

### TC_Recording_001_cli_record_pcapng_mixed

**TestSets:** [Recording], [PCAPNG], [CLI]

**Preconditions:**
- Common preconditions of this TestSet (see top of file)

**TestSteps:**
1. `boat trace start --format pcapng --buses vcan0 --eth veth0`
2. Generate 20 CAN frames and the Ethernet traffic (see top of file)
3. `boat trace stop`, then open the new `.pcapng` in `traces/` with Wireshark

**Expected:**
- One `.pcapng` file with 20 CAN frames (`0x201` to `0x214`) and 10 Ethernet frames on one timeline

---

### TC_Recording_002_cli_record_asc

**TestSets:** [Recording], [CAN], [CLI]

**Preconditions:**
- `python-can` installed

**TestSteps:**
1. `boat trace start --format asc --buses vcan0`; generate 20 CAN frames (see top of file);
   `boat trace stop`

**Expected:**
- A valid `.asc` file readable by python-can/Vector tooling with all 20 frames,
  correct IDs, channels, and timestamps

---

### TC_Recording_003_cli_record_blf

**TestSets:** [Recording], [CAN], [CLI]

**Preconditions:**
- `python-can` installed

**TestSteps:**
1. `boat trace start --format blf --buses vcan0`
2. `boat frame send --bus-type can --can-id 0x123 --iface vcan0 --data AABB`
   `boat frame send --bus-type canfd --brs --can-id 0x124 --iface vcan0 --data 112233445566778899AABBCC`
3. `boat trace stop`
4. `python3 -c "import can,glob; [print(m) for m in can.BLFReader(sorted(glob.glob('traces/rec_*.blf'))[-1])]"`

**Expected:**
- Both frames are listed; the one with ID `124` is marked `F` (CAN FD) and `BS` (bit rate switch)

---

### TC_Recording_004_cli_record_legacy_pcap_two_files

**TestSets:** [Recording], [CLI]

**Preconditions:**
- Common preconditions of this TestSet (see top of file)

**TestSteps:**
1. `boat trace start --format pcap --buses vcan0 --eth veth0`; generate 20 CAN
   frames and the Ethernet traffic; `boat trace stop`

**Expected:**
- Two files are produced, with 20 CAN and 10 Ethernet frames (`*_can.pcap` with DLT_CAN_SOCKETCAN, `*_eth.pcap` with
  DLT_EN10MB) — classic pcap cannot mix link types; both open in Wireshark

---

### TC_Recording_005_ui_session_lifecycle

**TestSets:** [Recording], [WebUIs]

**Preconditions:**
- Common preconditions of this TestSet (see top of file)

**TestSteps:**
1. Open `http://localhost:8083`, select format PCAPNG (default), tick `vcan0` and
   `veth0`, click **Start Recording**
2. Generate traffic; observe the Active Sessions counters
3. Stop the session; download the file from Session History

**Expected:**
- Session appears under Active Sessions with live CAN/ETH frame counters increasing
- After stop it moves to history with file name + size; the downloaded file contains
  the recorded frames

---

### TC_Recording_006_ui_format_validation

**TestSets:** [Recording], [WebUIs], [Error]

**Preconditions:**
- Common preconditions of this TestSet (see top of file)

**TestSteps:**
1. POST `/api/sessions` with `{"format":"xyz"}` (e.g. via curl)
2. In the UI, select ASC format and observe the Ethernet interface checkboxes

**Expected:**
- Step 1: HTTP 400 naming the allowed formats (asc, blf, pcap, pcapng)
- Step 2: Ethernet checkboxes are disabled for CAN-only formats (ASC/BLF), enabled
  for PCAP/PCAPNG

---

### TC_Recording_007_signals_sidecar_jsonl

**TestSets:** [Recording]

**Preconditions:**
- Commander running (`python3 ui/commander.py`, port 8082)

**TestSteps:**
1. In the Recorder (8083), tick "Include BoAt bus signals" and start a recording
2. In the Commander, under "Bus Signal", publish `vehicle.speed` as number `12.5`
3. Stop the recording, then `cat traces/*_bus.jsonl | tail -1`

**Expected:**
- `{"ts": ..., "name": "vehicle.speed", "type": "number", "value": 12.5}`: next to the trace there is
  a `_bus.jsonl` file with one line per published signal

---

### TC_Recording_008_record_replay_roundtrip

**TestSets:** [Recording], [Replay], [PCAPNG]

**Preconditions:**
- Common preconditions of this TestSet (see top of file)

**TestSteps:**
1. `boat trace start --format pcapng --buses vcan0`, generate 20 CAN frames, `boat trace stop`
2. `boat replay import traces/<recording>.pcapng --trace-id rt`
3. `boat replay stream --trace rt --buses vcan1` while `candump vcan1` runs

**Expected:**
- The replayed sequence on `vcan1` matches the originally generated sequence
  frame-for-frame — full record → import → replay round trip

---

### TC_Recording_009_asc_blf_without_python_can

**TestSets:** [Recording], [Error]

**Preconditions:**
- A Recorder that runs without `python-can` (stop the normal one first):
  `python3 -m venv /tmp/nocan && /tmp/nocan/bin/pip install -r ui/requirements.txt grpcio protobuf`
  `/tmp/nocan/bin/python ui/recorder.py`

**TestSteps:**
1. In the Recorder (8083), start an ASC recording
2. Start a PCAPNG recording

**Expected:**
- ASC/BLF: clean error stating python-can is required (HTTP 500 with message, no crash)
- PCAPNG: works — it has no third-party dependency
