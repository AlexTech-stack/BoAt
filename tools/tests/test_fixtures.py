# Copyright 2026 Alexander Günther
# SPDX-License-Identifier: Apache-2.0

"""The system-test fixtures must match the test cases that use them."""

from __future__ import annotations

import json
import re
import shutil
import sys
from pathlib import Path

import pytest

pytest.importorskip("can")

_ROOT = Path(__file__).resolve().parents[2]
_FIXTURES = _ROOT / "test" / "fixtures"
sys.path.insert(0, str(_FIXTURES))

import make_fixtures  # noqa: E402

_MANIFEST = json.loads((_FIXTURES / "manifest.json").read_text(encoding="utf-8"))
_CASE_RE = re.compile(r"^### (TC_[A-Za-z]+_\d+)\w*\n(.*?)(?=^### |\Z)", re.S | re.M)
_CASES = {
    case_id: body
    for path in sorted((_ROOT / "test").glob("*.md"))
    for case_id, body in _CASE_RE.findall(path.read_text(encoding="utf-8"))
}


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    """Run the generator on a copy, so the real fixtures and folders stay untouched."""
    fixtures = tmp_path / "test" / "fixtures"
    shutil.copytree(_FIXTURES, fixtures, ignore=shutil.ignore_patterns("*.pem", "*.key", "big.asc"))
    folders = {name: tmp_path / name for name in ("traces", "config")}
    copies = {
        fixtures / source.relative_to(_FIXTURES):
            folders["traces" if target.parent.name == "traces" else "config"] / target.name
        for source, target in make_fixtures.WORKING_COPIES.items()
    }
    tls = fixtures / "tls"
    monkeypatch.setattr(make_fixtures, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(make_fixtures, "FIXTURES", fixtures)
    monkeypatch.setattr(make_fixtures, "TRACES_DIR", folders["traces"])
    monkeypatch.setattr(make_fixtures, "CONFIG_DIR", folders["config"])
    monkeypatch.setattr(make_fixtures, "WORKING_COPIES", copies)
    monkeypatch.setattr(make_fixtures, "TLS_DIR", tls)
    monkeypatch.setattr(make_fixtures, "TLS_FILES", [tls / p.name for p in make_fixtures.TLS_FILES])
    monkeypatch.setattr(make_fixtures, "TEST_PLUGINS", [])
    return tmp_path


def _run(monkeypatch, *args: str) -> int:
    monkeypatch.setattr(sys, "argv", ["make_fixtures.py", *args])
    return make_fixtures.main()


def test_every_file_named_in_a_case_is_in_the_manifest():
    for case_id, body in _CASES.items():
        for name in re.findall(r"test/fixtures/(\w+/[\w.]+\.\w+)", body):
            assert case_id in _MANIFEST.get(name, {}).get("used_by", []), (case_id, name)


def test_manifest_names_only_existing_cases():
    for name, entry in _MANIFEST.items():
        assert set(entry["used_by"]) <= set(_CASES), name


def test_every_working_copy_named_in_a_case_is_created():
    created = {target.name for target in make_fixtures.WORKING_COPIES.values()}
    # Written by the tools during TC_Tools_003, 004, 007, 008, 012 and 017.
    outputs = {"systemtest_pdu_db_new.json", "systemtest_pdu_db_invalid.json",
               "systemtest_analysis_pdu_db.json", "systemtest_recording.trace",
               "systemtest_edited.pcapng", "systemtest_pdu_db_sample.json"}
    named = {name for body in _CASES.values() for name in re.findall(r"systemtest_\w+\.\w+", body)}
    assert named == created | outputs


@pytest.mark.skipif(not shutil.which("openssl"), reason="needs openssl")
def test_create_reset_and_clean(sandbox, monkeypatch, capsys):
    committed = set((sandbox / "test" / "fixtures").rglob("*"))
    assert _run(monkeypatch, "--check") == 1
    assert _run(monkeypatch) == 0

    trace = sandbox / "traces" / "systemtest_edited.trace"
    trace.write_bytes(b"changed by a test")
    capsys.readouterr()
    assert _run(monkeypatch, "--check") == 1
    assert "changed by a test: traces/systemtest_edited.trace" in capsys.readouterr().out
    assert _run(monkeypatch) == 0

    own_trace = sandbox / "traces" / "measurement.trace"
    own_trace.write_bytes(b"mine")
    assert _run(monkeypatch, "--clean") == 0
    assert [path.name for path in (sandbox / "traces").iterdir()] == ["measurement.trace"]
    assert not list((sandbox / "config").iterdir())
    assert set((sandbox / "test" / "fixtures").rglob("*")) == committed
