# Copyright 2026 Alexander Günther
# SPDX-License-Identifier: Apache-2.0

"""Launcher: only a click on Import may create interfaces (#131)."""

import re
import sys
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
_ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(_ROOT / "ui"), str(_ROOT / "boat-platform" / "sdk" / "python")]

import launcher  # noqa: E402


def test_preview_changes_nothing(monkeypatch):
    def fail(*args, **kwargs):
        raise AssertionError(f"preview changed the system: {args}")

    monkeypatch.setattr(launcher, "_sudo_ip", fail)
    monkeypatch.setattr(launcher, "_list_interfaces", lambda: [{"name": "motor_can"}])
    monkeypatch.setattr(launcher, "_virtual_eth_ifaces", set())
    monkeypatch.setattr(launcher.subprocess, "run", fail)

    preview = launcher.api_pdu_select("pdu_db_example.json")
    assert preview["existing_can"] == ["motor_can"]
    assert preview["needed_can"] == ["body_canfd"]
    assert preview["needed_eth"] == ["eth_backbone"]
    assert launcher._virtual_eth_ifaces == set()


def test_page_load_does_not_import():
    init = re.search(r"async function init\(\) \{.*?\n\}", launcher.HTML, re.S).group()
    assert "previewPduDb()" in init and "importPduDb" not in init
    assert launcher.HTML.count('onclick="importPduDb()"') == 1
