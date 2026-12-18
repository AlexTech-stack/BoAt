# TestSet: Tools

System-level tests for the standalone tools (started by `start_tools.sh`):
PDU Editor (8087), Trace Analyzer (8088), Trace Editor (8089), Eth Analyzer (8090),
and the `dbc2boatjson.py` converter. These must work **without** a running gateway
except where a test explicitly says otherwise.

Common precondition: files created with `python3 test/fixtures/make_fixtures.py`, then tools
running (`./start_tools.sh`, from the repository root).

- The `systemtest_*` files are working copies: traces are in `traces/`, PDU databases in
  `boat-platform/config/`. The PDU Editor and the Trace Editor list them
- If a case has changed a working copy, run `make_fixtures.py` again to reset it
- The two analyzers have a path field; type the path as it is written in the test case

---

### TC_Tools_001_tools_work_offline

**TestSets:** [Tools]

**Preconditions:**
- NO gateway running

**TestSteps:**
1. Trace Analyzer (8088): enter `test/fixtures/can/recording.blf`, "1. Identify Messages"
2. Eth Analyzer (8090): enter `test/fixtures/eth/capture.pcap`, "1. Analyze"
3. PDU Editor (8087): load `pdu_db_example.json`, "Validate"
4. Trace Editor (8089): load `systemtest_edited.trace`

**Expected:**
- All four tools serve their pages and perform file-based work normally — no
  gateway-connection errors except on explicitly gateway-bound actions
  (e.g. "Push to Gateway")

---

### TC_Tools_002_tool_navigation_separation

**TestSets:** [Tools], [WebUIs]

**Preconditions:**
- Common preconditions of this TestSet (see top of file)

**TestSteps:**
1. Inspect the nav bar on each tool page (8087-8090) and the Trace Editor howto page

**Expected:**
- The nav lists exactly the four standalone tools (Trace Editor, Trace Analyzer,
  Eth Analyzer, PDU Editor) in that order, current page highlighted — no gateway
  UIs mixed in

---

### TC_Tools_003_pdu_editor_create_validate_save

**TestSets:** [Tools], [PDU]

**Preconditions:**
- Common preconditions of this TestSet (see top of file)

**TestSteps:**
1. In the PDU Editor (8087), create a new database and add a message (CAN ID 291, length 8)
2. Add two signals: an Intel one (16 bits, start 0, factor 0.5) and a Motorola one (16 bits,
   start 23, offset -40)
3. Change `Bus` on the General tab and `CycleTime` on the Timing tab, then look at the Signals tab
4. Validate, then "Save As" `systemtest_pdu_db_new.json`
5. Load the saved file again
6. `boat db show --db boat-platform/config/systemtest_pdu_db_new.json --msg Message_1`

**Expected:**
- Step 3: both signals are still there with all their values (#129)
- Step 4: "Database is valid!", and it is saved without a question (#130)
- Step 5: all values are as entered
- Step 6: the message and both signals are shown, one as Intel and one as Motorola

---

### TC_Tools_004_pdu_editor_schema_violation

**TestSets:** [Tools], [Error]

**Preconditions:**
- Common preconditions of this TestSet (see top of file)

**TestSteps:**
1. Create a database with a message and three signals: one with 0 bits, two with 8 bits that both
   start at 0
2. Validate
3. Save the database as `systemtest_pdu_db_invalid.json`

**Expected:**
- Step 2: the list above the editor says that the database is not valid, names the field `Length`
  of the first signal, and warns that the other two signals overlap
- Step 3: the editor shows the error and asks before it saves an invalid file. Cancel writes
  nothing, OK saves it anyway

---

### TC_Tools_005_trace_analyzer_stage1_messages

**TestSets:** [Tools], [TraceAnalysis]

**Preconditions:**
- Common preconditions of this TestSet (see top of file)

**TestSteps:**
1. In the Trace Analyzer (8088), enter `traces/systemtest_analysis.blf` and click
   "1. Identify Messages"

**Expected:**
- 906 frames and 3 CAN IDs:
  - `0xA0`: channel 1, 300 frames, DLC 8, 20 ms, Cyclic. The badge "multi-bus" says that it was
    also seen on channel 2 (300 frames): those are relayed copies and are not counted again
  - `0xB0`: channel 1, 300 frames, DLC 8, 20 ms, Cyclic
  - `0x1A0`: channel 1, 6 frames, DLC 1, no cycle time, Spontaneous

---

### TC_Tools_006_trace_analyzer_counters_and_signals

**TestSets:** [Tools], [TraceAnalysis]

**Preconditions:**
- TC_Tools_005 done, its result is still open

**TestSteps:**
1. Click "2. Find AUTOSAR Counters & CRCs" and expand the rows
2. Click "3. Discover Application Signals" and expand the rows again

**Expected:**
- Step 1: `0xA0` has one counter, the checksum `CRC8P01` and the badge `E2E_Profile_1`; `0xB0` has
  one counter; `0x1A0` has neither
- Step 2: `0xA0` and `0xB0` each have one additional unsigned signal, whose curve is smooth and
  not a saw-tooth like the counters; `0x1A0` has one Bool signal
- Each stage reports its runtime

---

### TC_Tools_007_trace_analyzer_pdu_db_export

**TestSets:** [Tools], [TraceAnalysis], [PDU]

**Preconditions:**
- TC_Tools_006 done, its result is still open

**TestSteps:**
1. Click "Export to PDU DB" in the Trace Analyzer
2. In the PDU Editor (8087), load `systemtest_analysis_pdu_db.json` and validate it

**Expected:**
- Step 1: 4 messages are exported to `boat-platform/config/systemtest_analysis_pdu_db.json`:
  `0xA0` twice (the original on channel 1 and the relayed copy on channel 2), `0xB0` and `0x1A0`
- Step 2: validation passes. `0xA0` (160) contains an 8-bit checksum at start position 0, a 4-bit
  counter at 8 and an 8-bit signal at 16; `0xB0` (176) an 8-bit counter at 0 and an 8-bit signal
  at 16

---

### TC_Tools_008_trace_analyzer_convert_to_trace

**TestSets:** [Tools], [TraceAnalysis]

**Preconditions:**
- Common preconditions of this TestSet (see top of file)

**TestSteps:**
1. In the Trace Analyzer, run "1. Identify Messages" on `traces/systemtest_recording.blf`, then
   click "Convert & Send to Trace Editor"
2. In the Trace Editor (8089), load `traces/systemtest_recording.trace`

**Expected:**
- Step 1: the file is written to `traces/`
- Step 2: the editor shows 432 frames, as many as the source

---

### TC_Tools_009_trace_analyzer_pcapng_input

**TestSets:** [Tools], [TraceAnalysis], [PCAPNG]

**Preconditions:**
- Common preconditions of this TestSet (see top of file)

**TestSteps:**
1. Analyze `test/fixtures/mixed/mixed.pcapng` in the Trace Analyzer (8088)

**Expected:**
- CAN records are analyzed normally; Ethernet records are skipped with an explicit
  "skipped N non-CAN frame(s)" note — not an error, not silently missing

---

### TC_Tools_010_trace_editor_load_filter_edit_save

**TestSets:** [Tools], [TraceEditor]

**Preconditions:**
- Common preconditions of this TestSet (see top of file)
- `traces/systemtest_edited.trace` is unchanged (reset it with `make_fixtures.py`)

**TestSteps:**
1. In the Trace Editor (8089), select `traces/systemtest_edited.trace` and click Load
2. Enter `0x101` in the "CAN ID" filter
3. Click Edit on the remaining frame and shorten the payload to `010102`; observe the DLC field
4. Still in the dialog, set DLC to `8`
5. Set the payload to `FF010203` and click Save in the dialog
6. Click Save in the toolbar, then Load the file again
7. `cmp -l test/fixtures/mixed/edited.trace traces/systemtest_edited.trace`

**Expected:**
- Step 1: 7 frames are listed
- Step 2: `1 / 7 frames shown`
- Step 3: DLC changes from 4 to 3 by itself
- Step 4: a red warning says that the DLC (8) is more than the payload (3 bytes)
- Step 5: DLC is 4 again and the warning is gone
- Step 6: the frame with ID `0x101` has the payload `FF010203`
- Step 7: exactly one line is printed (`52   1 377`), so only the edited byte differs

---

### TC_Tools_011_trace_editor_insert_delete_warnings

**TestSets:** [Tools], [TraceEditor]

**Preconditions:**
- `traces/systemtest_edited.trace` reset with `make_fixtures.py` and loaded in the Trace Editor

**TestSteps:**
1. Click "Insert After" in the first row, change the timestamp to `99000000` and save the dialog
2. Tick the last two rows and click "Delete Selected"
3. Click Save in the toolbar

**Expected:**
- Step 1: 8 frames; the new one has the index 1 and a copy of the first frame's ID and payload
- Step 2: 6 frames with the indices 0 to 5
- Step 3: the file is saved, with a warning that frame 2 is earlier than the frame before it

---

### TC_Tools_012_trace_editor_export_pcapng

**TestSets:** [Tools], [TraceEditor], [PCAPNG]

**Preconditions:**
- `traces/systemtest_edited.trace` reset with `make_fixtures.py` and loaded in the Trace Editor
  (3 CAN, 2 Ethernet, 1 TCP and 1 PDU record)
- Gateway running (only for step 3)

**TestSteps:**
1. Click **Export to PCAPNG** and keep the suggested name `systemtest_edited.pcapng`
2. Open `traces/systemtest_edited.pcapng` in Wireshark
3. `boat replay import traces/systemtest_edited.pcapng --trace-id tools012`

**Expected:**
- Step 1: 3 CAN and 2 Ethernet frames are exported, 2 TCP/PDU frames are skipped
- Step 2: the file opens without an error and shows 5 packets
- Step 3: `accepted True`, 5 frames

---

### TC_Tools_013_trace_editor_push_to_gateway

**TestSets:** [Tools], [TraceEditor], [Replay]

**Preconditions:**
- Gateway running with `BOAT_CAN_INTERFACES=vcan0` (this action is the documented exception to
  offline operation)
- `traces/systemtest_edited.trace` reset with `make_fixtures.py` and loaded in the Trace Editor

**TestSteps:**
1. Edit a loaded trace (change one payload), **Push to Gateway** with trace id `edited`
2. `boat replay stream --trace edited --buses vcan0` with `candump vcan0` running

**Expected:**
- Push succeeds via ImportTraceData; the replay reflects the edit (modified payload
  on the bus)

---

### TC_Tools_014_eth_analyzer_full_analysis

**TestSets:** [Tools], [TraceAnalysis], [Ethernet]

**Preconditions:**
- Common preconditions of this TestSet (see top of file)

**TestSteps:**
1. In the Eth Analyzer (8090), analyze `test/fixtures/eth/capture_rich.pcap`

**Expected:**
- EtherType/VLAN histograms, MAC/IP node inventory with role hints, UDP flows with
  cyclic/event classification, reconstructed TCP sessions with client/server roles,
  and a DoIP / SOME/IP service catalog — counts consistent with the capture

---

### TC_Tools_015_eth_analyzer_autosar_pdu_stage

**TestSets:** [Tools], [TraceAnalysis]

**Preconditions:**
- Common preconditions of this TestSet (see top of file)

**TestSteps:**
1. In the Eth Analyzer (8090), analyze `test/fixtures/eth/capture_autosar.pcap` (IPv6)
2. Click "2. Find AUTOSAR PDU Messages"
3. Analyze `test/fixtures/eth/capture_rich.pcap` (IPv4) and click "2. Find AUTOSAR PDU Messages"

**Expected:**
- Step 1: 103 frames; all 3 UDP flows are flagged as PDU multiplex. Two are Cyclic with 20 ms, the
  one from `fd00::20` is Spontaneous
- Step 2: 3 PDUs:
  - `0x20001`: 50 frames, 8 bytes, 20 ms, Cyclic. Original flow from N2 (`fd00::10`) to `ff14::1`;
    the 50 routed copies from N1 (`fd00::1`) to `ff14::2` are listed as eliminated duplicates
  - `0x20002`: 50 frames, 4 bytes, 20 ms, Cyclic, no duplicates
  - `0x20003`: 3 frames, 2 bytes, Spontaneous, no duplicates
- Step 3: the 2 PDUs found in stage 1 (`0x10001` and `0x10002`) are listed with 1 frame and 8 bytes
  each (#134)

---

### TC_Tools_016_eth_analyzer_csv_export_and_pcapng

**TestSets:** [Tools], [TraceAnalysis], [PCAPNG]

**Preconditions:**
- Common preconditions of this TestSet (see top of file)

**TestSteps:**
1. In the Eth Analyzer (8090), analyze `test/fixtures/eth/capture_rich.pcap`
2. Click "CSV" next to the heading "UDP flows" and open the downloaded `udp_flows.csv`
3. Analyze `test/fixtures/mixed/mixed.pcapng` (20 CAN and 10 Ethernet records)

**Expected:**
- Step 1: "Total Frames" shows 12; the "UDP flows" table has 4 rows
- Step 2: the CSV has one header line and the same 4 flows with the same addresses, ports and
  frame counts. The columns are split up compared to the page: IP and port are separate, the
  size is in bytes instead of KB, and the tags are True/False columns
- Step 3: "Total Frames" shows 10 and there is no error: only the Ethernet records are
  analyzed, the CAN records are skipped without a message

---

### TC_Tools_017_dbc2boatjson_conversion

**TestSets:** [Tools], [PDU], [CLI]

**Preconditions:**
- `test/fixtures/dbc/sample.dbc`: messages, signals (Intel + Motorola),
  multiplexing, value tables, comments, and GenMsgCycleTime attributes

**TestSteps:**
1. `python3 tools/dbc2boatjson.py boat-platform/config/pdu_db.schema.json test/fixtures/dbc/sample.dbc boat-platform/config/systemtest_pdu_db_sample.json --validate`
2. Load `systemtest_pdu_db_sample.json` in the PDU Editor
3. `boat db show --db boat-platform/config/systemtest_pdu_db_sample.json --msg SampleMsg`

**Expected:**
- Step 1: `Schema validation passed`, 2 messages and 8 signals
- Step 2: the editor loads and validates it without errors or warnings
- Step 3 (terminal with at least 170 columns): `OutsideTemp` is Motorola; `MuxState` is marked `MUX`,
  `SignalA` and `SignalB` belong to the mux values 0 and 1; `FourWheelDrive` has the values `0=Off,
  1=On`; the cycle time is 100 ms; `VehicleSpeed` has the comment `Vehicle speed from the
  wheel-speed ECU.`

---

### TC_Tools_018_analyzer_invalid_input_errors

**TestSets:** [Tools], [Error]

**Preconditions:**
- Common preconditions of this TestSet (see top of file)

**TestSteps:**
1. In the Trace Analyzer, submit a path that does not exist, then a file with an
   unsupported suffix (`test/fixtures/eth/notes.txt`), then (CAN analyzer) `test/fixtures/eth/capture.pcap`
2. In the Eth Analyzer, submit `test/fixtures/can/recording.blf`

**Expected:**
- Each case returns a specific, human-readable error (404 file not found / 400
  unsupported format listing supported suffixes / CAN-vs-Ethernet mismatch hint) —
  no stack traces in the UI, service stays up

---

### TC_Tools_019_dbc2boatjson_minmax_unscaled

**TestSets:** [Tools], [PDU]

**Preconditions:**
- `test/fixtures/dbc/sample.dbc`, which contains the scaled signal
  `SG_ VehicleSpeed : 0|16@1+ (0.01,0) [0|400] "km/h" ECU2` and the offset signal
  `SG_ OutsideTemp : 23|8@0+ (0.5,-50) [-50|77.5] "degC" ECU2`

**TestSteps:**
1. `python3 tools/dbc2boatjson.py boat-platform/config/pdu_db.schema.json test/fixtures/dbc/sample.dbc /tmp/tc_tools_019.json --validate`
2. `grep -E '"(SignalName|Min|Max)"' /tmp/tc_tools_019.json` and find both signals

**Expected:**
- `VehicleSpeed`: Min `0.0`, Max `400.0`
- `OutsideTemp`: Min `-50.0`, Max `77.5`

Note: these are the ranges from the DBC, which are already physical values. Factor and offset
must not be applied to them again (regression check for #11).
