# TestSet: Tools

System-level tests for the standalone tools (started by `start_tools.sh`):
PDU Editor (8087), Trace Analyzer (8088), Trace Editor (8089), Eth Analyzer (8090),
and the `dbc2boatjson.py` converter. These must work **without** a running gateway
except where a test explicitly says otherwise.

Common precondition: tools running (`./start_tools.sh`); sample traces available
(`test/fixtures/can/recording.blf`, `test/fixtures/eth/capture_rich.pcap`, `test/fixtures/mixed/mixed.pcapng`).

---

### TC_Tools_001_tools_work_offline

**TestSets:** [Tools]

**Preconditions:**
- NO gateway running

**TestSteps:**
1. Open ports 8087-8090; load a file in each tool and run its main analysis/edit action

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
1. In the PDU Editor (8087), create a new database, add a message (CAN ID, length)
   with two signals (one Intel, one Motorola, with factor/offset)
2. Validate; save to JSON
3. Reopen the saved file in the editor

**Expected:**
- Validation passes against `pdu_db.schema.json`; the file round-trips losslessly;
  `boat db show` can render it

---

### TC_Tools_004_pdu_editor_schema_violation

**TestSets:** [Tools], [Error]

**Preconditions:**
- Common preconditions of this TestSet (see top of file)

**TestSteps:**
1. Create a message with an out-of-schema value (e.g. signal length 0 or overlapping
   bit ranges if checked); validate

**Expected:**
- Validation reports the specific violation; saving is possible only where the tool
  permits, and the error message names the offending field

---

### TC_Tools_005_trace_analyzer_stage1_messages

**TestSets:** [Tools], [TraceAnalysis]

**Preconditions:**
- Common preconditions of this TestSet (see top of file)

**TestSteps:**
1. In the Trace Analyzer (8088), enter the path to `test/fixtures/can/recording.blf`, run the
   message-identification stage

**Expected:**
- Per-CAN-ID table with frame counts, DLC, cycle time, Cyclic/Spontaneous
  classification; totals match the file; duplicate-channel (gateway-relayed) IDs are
  collapsed to their original channel with the duplicates noted

---

### TC_Tools_006_trace_analyzer_counters_and_signals

**TestSets:** [Tools], [TraceAnalysis]

**Preconditions:**
- Stage 1 completed on a trace known to contain AUTOSAR rolling counters

**TestSteps:**
1. Run the counter-detection stage; then the application-signal discovery stage

**Expected:**
- Known counters are detected with correct bit positions and wrap behavior;
  signal discovery yields clustered candidate signals (byte order, signedness,
  confidence) on the remaining bits; each stage reports its runtime

---

### TC_Tools_007_trace_analyzer_pdu_db_export

**TestSets:** [Tools], [TraceAnalysis], [PDU]

**Preconditions:**
- Analysis stages completed

**TestSteps:**
1. Export the PDU database JSON from the analyzer
2. Open the export in the PDU Editor and validate

**Expected:**
- A schema-valid database skeleton containing the discovered messages/signals —
  directly usable as a starting point in the PDU Editor

---

### TC_Tools_008_trace_analyzer_convert_to_trace

**TestSets:** [Tools], [TraceAnalysis]

**Preconditions:**
- Common preconditions of this TestSet (see top of file)

**TestSteps:**
1. Use the analyzer's Convert action on `test/fixtures/can/recording.blf`
2. Open the produced `.trace` in the Trace Editor

**Expected:**
- Conversion writes `<name>.trace` into the Trace Editor's scan location; the editor
  loads it with the same frame count as the source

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
- A working copy of the fixture in `traces/`. The Trace Editor only opens files below
  `traces/` and `/tmp`, and saving must not change the fixture itself:
  `cp test/fixtures/mixed/edited.trace traces/tc_tools_010.trace`

**TestSteps:**
1. In the Trace Editor (8089), select `traces/tc_tools_010.trace` and click Load
2. Enter `0x101` in the "CAN ID" filter
3. Click Edit on the remaining frame and shorten the payload to `010102`; observe the DLC field
4. Still in the dialog, set DLC to `8`
5. Set the payload to `FF010203` and click Save in the dialog
6. Click Save in the toolbar, then Load the file again
7. `cmp -l test/fixtures/mixed/edited.trace traces/tc_tools_010.trace`
8. Clean up: `rm traces/tc_tools_010.trace`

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
- Common preconditions of this TestSet (see top of file)

**TestSteps:**
1. Insert a new frame after an existing one (clone), give it an out-of-order
   timestamp; delete a selection of frames; save

**Expected:**
- Insert/delete update the table and indices correctly; save succeeds but surfaces a
  non-blocking warning about non-monotonic timestamps

---

### TC_Tools_012_trace_editor_export_pcapng

**TestSets:** [Tools], [TraceEditor], [PCAPNG]

**Preconditions:**
- The loaded `test/fixtures/mixed/edited.trace` (CAN + Ethernet + TCP + PDU records)

**TestSteps:**
1. Click **Export to PCAPNG**, give a filename
2. Open the export in Wireshark; re-import via `boat replay import`

**Expected:**
- Export reports CAN/Ethernet counts and skipped TCP/PDU count; the file is
  Wireshark-valid and re-imports with matching frame counts

---

### TC_Tools_013_trace_editor_push_to_gateway

**TestSets:** [Tools], [TraceEditor], [Replay]

**Preconditions:**
- Gateway running (this action is the documented exception to offline operation)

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
- `test/fixtures/eth/capture_rich.pcap` (AUTOSAR PDU-multiplexed UDP flows)

**TestSteps:**
1. Run stage 1; then the AUTOSAR PDU stage

**Expected:**
- PDU-multiplex flows are flagged in stage 1; stage 2 produces a per-Header-ID
  catalog (lengths, samples, sending behavior) with routed duplicates collapsed to
  the original flow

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
1. `python3 tools/dbc2boatjson.py boat-platform/config/pdu_db.schema.json test/fixtures/dbc/sample.dbc out.json --validate`
2. Open `out.json` in the PDU Editor; `boat db show --db out.json --msg <MessageName>`

**Expected:**
- Conversion succeeds and passes schema validation; messages/signals/mux/enums/
  comments/cycle times all mapped per the documented table; editor and CLI can read it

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
  `SG_ OutsideTemp : 16|8@0+ (0.5,-50) [-50|77.5] "degC" ECU2`

**TestSteps:**
1. `python3 tools/dbc2boatjson.py boat-platform/config/pdu_db.schema.json test/fixtures/dbc/sample.dbc /tmp/tc_tools_019.json --validate`
2. `grep -E '"(SignalName|Min|Max)"' /tmp/tc_tools_019.json` and find both signals

**Expected:**
- `VehicleSpeed`: Min `0.0`, Max `400.0`
- `OutsideTemp`: Min `-50.0`, Max `77.5`

Note: these are the ranges from the DBC, which are already physical values. Factor and offset
must not be applied to them again (regression check for #11).
