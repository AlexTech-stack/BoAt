# Copyright 2026 Alexander Günther
# SPDX-License-Identifier: Apache-2.0

"""AUTOSAR PDU stage of the Ethernet analyzer, on the system test fixtures (#134)."""

from __future__ import annotations

from pathlib import Path

import pytest

from boat.eth_trace_analyzer import EthTraceAnalyzer, _parse_ip

_FIXTURES = Path(__file__).resolve().parents[4] / "test" / "fixtures" / "eth"


def _pdus(name: str) -> dict[str, dict]:
    analyzer = EthTraceAnalyzer(str(_FIXTURES / name))
    analyzer.analyze()
    return {row["header_id"]: row for row in analyzer.pdu_summary(analyzer.find_autosar_pdus())}


def test_ipv4_pdus_are_found():
    pdus = _pdus("capture_rich.pcap")
    assert {hid: (row["count"], row["length_values"]) for hid, row in pdus.items()} == {
        "0x10001": (1, [8]), "0x10002": (1, [8])}


def test_ipv6_pdus_and_routed_duplicate():
    """The expected results of TC_Tools_015."""
    pdus = _pdus("capture_autosar.pcap")
    assert {hid: (row["count"], row["length_values"], row["send_type"]) for hid, row in pdus.items()} == {
        "0x20001": (50, [8], "Cyclic"), "0x20002": (50, [4], "Cyclic"), "0x20003": (3, [2], "Spontaneous")}
    assert [(hid, d["count"]) for hid, row in pdus.items() for d in row["duplicate_flows"]] == [("0x20001", 50)]


@pytest.mark.parametrize("options", [b"", bytes(4)])
def test_ipv4_header_length_is_respected(options):
    header = bytes([0x45 + len(options) // 4]) + bytes(8) + bytes([17]) + bytes(2) + bytes([10, 0, 0, 1, 10, 0, 0, 2])
    assert _parse_ip(0x0800, header + options + b"data") == (17, "10.0.0.1", "10.0.0.2", b"data")


@pytest.mark.parametrize("ethertype, payload", [
    (0x0800, b"\x45" + bytes(10)), (0x0800, b"\x4f" + bytes(30)), (0x86DD, bytes(39)), (0x88B5, bytes(60))])
def test_incomplete_or_other_packets(ethertype, payload):
    assert _parse_ip(ethertype, payload) is None
