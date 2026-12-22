# Copyright 2026 Alexander Günther
# SPDX-License-Identifier: Apache-2.0

"""Tests for ``tools/test_report.py`` (manual system-test campaign tooling)."""

from __future__ import annotations

import itertools
import sys
from pathlib import Path

import pytest
import yaml

_TOOLS_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_TOOLS_DIR))

from test_report import (  # noqa: E402
    Context,
    FilterForm,
    LineEditor,
    ReviewFilter,
    ReviewPlain,
    ReviewSession,
    ReviewTUI,
    case_label,
    load_campaign,
    main,
    markup_kinds,
    md_cell,
    osc52_sequence,
    parse_definitions,
    publish_outputs,
    resolve_definition,
    section_offsets,
    validate_campaign,
)

_ROOT = Path(__file__).resolve().parents[2]


SUITE_MD = """\
# Suite

| TestSet | File | Cases | Covers |
|---|---|---:|---|
| [Alpha] | [Alpha.md](Alpha.md) | 2 | things |
| [Beta] | [Beta.md](Beta.md) | 1 | more |

**Total: 3 TestCases.**

## Cross-cutting TestSets (no own file)

These sets exist only as `[tags]`.

| TestSet | Meaning | Index |
|---|---|---|
| [Cross] | cross-cutting | TC_Alpha_002_two |
"""

STRUCTURE_MD = """\
# Structure

```markdown
### TC_<TestSet>_<NNN>_<short_description>

**TestSets:** [TestSet1]
```
"""


def _case(test_id: str, sets: str, extra: str = "") -> str:
    return (
        f"### {test_id}\n\n"
        f"**TestSets:** {sets}\n\n"
        "**Preconditions:**\n- none\n\n"
        "**TestSteps:**\n1. do it\n\n"
        "**Expected:**\n- it works\n"
        f"{extra}"
    )


@pytest.fixture()
def tree(tmp_path: Path) -> dict[str, Path]:
    tests_dir = tmp_path / "test"
    tests_dir.mkdir()
    (tests_dir / "TestSuite.md").write_text(SUITE_MD)
    (tests_dir / "Structure.md").write_text(STRUCTURE_MD)
    (tests_dir / "Alpha.md").write_text(
        "# Alpha\n\n"
        + _case("TC_Alpha_001_one", "[Alpha]")
        + "\n---\n\n"
        + _case("TC_Alpha_002_two", "[Alpha], [Cross]")
    )
    (tests_dir / "Beta.md").write_text("# Beta\n\n" + _case("TC_Beta_001_one", "[Beta]"))
    campaigns = tmp_path / "campaigns"
    campaigns.mkdir()
    return {"tests": tests_dir, "campaigns": campaigns, "root": tmp_path}


def _args(tree: dict[str, Path], *rest: str) -> list[str]:
    return [
        "--tests-dir",
        str(tree["tests"]),
        "--campaigns-dir",
        str(tree["campaigns"]),
        *rest,
    ]


def test_parse_definitions_skips_template_and_follows_suite_order(tree):
    defs = parse_definitions(tree["tests"])
    assert [d.id for d in defs] == [
        "TC_Alpha_001_one",
        "TC_Alpha_002_two",
        "TC_Beta_001_one",
    ]
    assert defs[0].file == "Alpha.md"
    assert defs[1].sets == ["Alpha", "Cross"]
    assert all("<" not in d.id for d in defs)


def test_new_creates_empty_campaign_with_metadata(tree):
    rc = main(
        _args(
            tree,
            "new",
            "run1",
            "--date",
            "2026-11-25",
            "--product-version",
            "0.2.0",
            "--operator",
            "tester",
        )
    )
    assert rc == 0
    path = tree["campaigns"] / "run1.yaml"
    campaign = load_campaign(path)
    assert campaign.name == "run1"
    assert campaign.date == "2026-11-25"
    assert campaign.product_version == "0.2.0"
    assert campaign.results == []


def test_set_records_appends_and_roundtrips_multiline_notes(tree):
    assert main(_args(tree, "new", "run1")) == 0
    assert (
        main(
            _args(
                tree,
                "set",
                "run1",
                "TC_Alpha_001_one",
                "OK",
                "--notes",
                "line one\nline two",
            )
        )
        == 0
    )
    assert (
        main(
            _args(
                tree,
                "set",
                "run1",
                "TC_Alpha_001_one",
                "NOK",
                "--notes",
                "more",
                "--append",
            )
        )
        == 0
    )
    path = tree["campaigns"] / "run1.yaml"
    campaign = load_campaign(path)
    result = campaign.get("TC_Alpha_001_one")
    assert result.verdict == "NOK"
    assert result.notes == "line one\nline two\nmore"
    # Multi-line notes are written as a literal block for readable diffs.
    assert "notes: |" in path.read_text()


def test_validate_strict_requires_every_case(tree, tmp_path):
    path = tree["campaigns"] / "partial.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "campaign": "partial",
                "date": "2026-11-25",
                "results": [
                    {"id": "TC_Alpha_001_one", "verdict": "OK"},
                    {"id": "TC_NoSuch_001_ghost", "verdict": "OK"},
                    {"id": "TC_Alpha_001_one", "verdict": "NOK"},
                ],
            }
        )
    )
    defs = parse_definitions(tree["tests"])
    campaign = load_campaign(path)
    errors, _warnings = validate_campaign(defs, campaign)
    text = "\n".join(errors)
    assert "missing result" in text
    assert "no matching TestCase definition" in text
    assert "duplicate result entry" in text

    assert main(_args(tree, "validate", "partial")) == 1
    assert main(_args(tree, "validate", "partial", "--allow-partial")) == 1


def test_validate_accepts_complete_campaign(tree):
    assert main(_args(tree, "new", "run1")) == 0
    for test_id in ("TC_Alpha_001_one", "TC_Alpha_002_two"):
        assert main(_args(tree, "set", "run1", test_id, "OK")) == 0
    assert main(_args(tree, "set", "run1", "TC_Beta_001_one", "NOT_TESTED")) == 0
    assert main(_args(tree, "validate", "run1")) == 0


def test_invalid_verdict_is_rejected(tree, capsys):
    assert main(_args(tree, "new", "run1")) == 0
    with pytest.raises(SystemExit) as exc:
        main(_args(tree, "set", "run1", "TC_Alpha_001_one", "MAYBE"))
    assert exc.value.code == 2
    assert "invalid choice" in capsys.readouterr().err


def test_unknown_id_is_rejected(tree, capsys):
    assert main(_args(tree, "new", "run1")) == 0
    rc = main(_args(tree, "set", "run1", "TC_Ghost_001_x", "OK"))
    assert rc == 2
    assert "unknown test id" in capsys.readouterr().err


def test_status_and_summary_report_progress(tree, capsys):
    assert main(_args(tree, "new", "run1")) == 0
    assert main(_args(tree, "set", "run1", "TC_Alpha_001_one", "OK")) == 0

    capsys.readouterr()
    assert main(_args(tree, "status", "run1", "--next", "1")) == 0
    out = capsys.readouterr().out
    assert "Progress: 1/3 recorded, 2 missing" in out
    assert "TC_Alpha_002_two" in out

    capsys.readouterr()
    assert main(_args(tree, "summary", "run1")) == 0
    out = capsys.readouterr().out
    assert "OK=1" in out
    assert "Alpha" in out


def test_render_contains_summary_and_notes(tree, capsys):
    assert main(_args(tree, "new", "run1", "--date", "2026-11-25")) == 0
    assert (
        main(
            _args(tree, "set", "run1", "TC_Alpha_001_one", "NOK", "--notes", "it broke")
        )
        == 0
    )
    assert main(_args(tree, "set", "run1", "TC_Alpha_002_two", "OK", "--notes", "fine")) == 0
    out_file = tree["root"] / "out" / "report.md"
    assert main(_args(tree, "render", "run1", "--out", str(out_file))) == 0
    text = out_file.read_text()
    assert "# System test: run1" in text
    assert "**1 of 3 cases ✅ OK** · 1 ❌ NOK · 1 ⬜ Not recorded" in text
    # Links are relative to --out's folder: the case to its definition, the
    # page to the YAML it was generated from.
    assert "[TC_Alpha_001](../test/Alpha.md#tc_alpha_001_one)<br>one | ❌ NOK | it broke |" in text
    assert "[`run1.yaml`](../campaigns/run1.yaml)" in text
    assert "## Failed or inconclusive" in text
    assert "## Not tested or not recorded" in text
    assert "[TC_Beta_001](../test/Beta.md#tc_beta_001_one)<br>one | ⬜ Not recorded |  |" in text
    # A TestSet with a failure is unfolded, a clean one is not.
    assert "<details open><summary><b>Alpha</b> · 2 cases · 1 ✅ OK · 1 ❌ NOK</summary>" in text
    assert "<details open><summary><b>Beta</b> · 1 case · 1 ⬜ Not recorded</summary>" in text
    assert "| [Alpha](../test/Alpha.md) | 2 | 1 | 1 | 0 | 0 | 0 |" in text


def test_md_cell_keeps_notes_literal_in_a_table_cell():
    # Pipes would split the cell, <...> would vanish as HTML, * and ~ pairs
    # would become emphasis/strikethrough.
    assert md_cell("can|vcan0|8 for own") == "can\\|vcan0\\|8 for own"
    assert md_cell("uses <gateway binary>") == "uses &lt;gateway binary&gt;"
    assert md_cell("can.vcan0.* and *x*") == "can.vcan0.\\* and \\*x\\*"
    assert md_cell("~100 ms then ~200") == "\\~100 ms then \\~200"
    # Underscores inside words stay readable; only edge ones are escaped.
    assert md_cell("frame_meta.log, _US wins") == "frame_meta.log, \\_US wins"
    # Code spans are kept verbatim apart from the pipe.
    assert md_cell("ran `-R 'A|B'` and `<port>`") == "ran `-R 'A\\|B'` and `<port>`"
    # Wrapped YAML prose: soft breaks join, paragraphs and list items do not.
    assert md_cell("one\ntwo\n\nthree") == "one two<br><br>three"
    assert md_cell("steps:\n- a\n- b") == "steps:<br>- a<br>- b"
    assert md_cell("") == ""


def test_case_label_splits_id_and_title():
    assert case_label("TC_Gateway_001_start_with_vcan") == ("TC_Gateway_001", "start with vcan")
    assert case_label("weird-id") == ("weird-id", "")


def _publish_tree(tmp_path: Path) -> dict[str, Path]:
    """A repository layout: README.md at the root, the suite in test/."""
    tests_dir = tmp_path / "test"
    campaigns = tests_dir / "campaigns"
    campaigns.mkdir(parents=True)
    (tests_dir / "TestSuite.md").write_text(SUITE_MD)
    (tests_dir / "Alpha.md").write_text(
        "# Alpha\n\n" + _case("TC_Alpha_001_one", "[Alpha]") + "\n---\n\n"
        + _case("TC_Alpha_002_two", "[Alpha], [Cross]")
    )
    (tests_dir / "Beta.md").write_text("# Beta\n\n" + _case("TC_Beta_001_one", "[Beta]"))
    block = (
        "<!-- BEGIN {0}: old marker text -->\nstale\n<!-- END {0} -->\n"
    )
    (tests_dir / "README.md").write_text("# System test\n\n" + block.format("campaign-index") + "\ntail\n")
    (tmp_path / "README.md").write_text("# Repo\n\n" + block.format("latest-system-test") + "\nrest\n")
    return {"root": tmp_path, "tests": tests_dir, "campaigns": campaigns}


def _publish_args(tree: dict[str, Path], *rest: str) -> list[str]:
    return ["--root", str(tree["root"]), *rest]


def test_publish_writes_reports_index_and_latest_line(tmp_path, capsys):
    tree = _publish_tree(tmp_path)
    assert main(_publish_args(tree, "new", "2026-01-01-old", "--date", "2026-01-01")) == 0
    assert main(_publish_args(tree, "new", "2026-02-01-v1", "--date", "2026-02-01",
                              "--product-version", "1.0.0")) == 0
    for test_id in ("TC_Alpha_001_one", "TC_Alpha_002_two"):
        assert main(_publish_args(tree, "set", "2026-02-01-v1", test_id, "OK")) == 0
    assert main(_publish_args(tree, "set", "2026-02-01-v1", "TC_Beta_001_one", "NOT_TESTED",
                              "--notes", "no hardware")) == 0

    assert main(_publish_args(tree, "publish", "--check")) == 1
    assert main(_publish_args(tree, "publish")) == 0
    assert main(_publish_args(tree, "publish", "--check")) == 0

    report = (tree["campaigns"] / "2026-02-01-v1.md").read_text()
    assert report.startswith("<!-- Generated by tools/test_report.py from 2026-02-01-v1.yaml.")
    assert "[TC_Alpha_001](../Alpha.md#tc_alpha_001_one)" in report
    assert "no hardware" in report
    assert (tree["campaigns"] / "2026-01-01-old.md").is_file()

    index = (tree["tests"] / "README.md").read_text()
    assert "stale" not in index and index.endswith("\ntail\n")
    rows = [line for line in index.splitlines() if line.startswith("| [")]
    assert rows[0].startswith("| [2026-02-01-v1](campaigns/2026-02-01-v1.md) | 1.0.0 | 2026-02-01 | 3 | 2 | 0 | 0 | 1 | 0 |")
    assert rows[1].startswith("| [2026-01-01-old](campaigns/2026-01-01-old.md) | – |")

    readme = (tree["root"] / "README.md").read_text()
    assert (
        "**Latest manual system test:** [BoAt 1.0.0, run on 2026-02-01]"
        "(test/campaigns/2026-02-01-v1.md): 2 of 3 cases ✅ OK · 0 ❌ NOK · 1 ⏭️ Not tested "
        "([all runs](test/README.md))"
    ) in readme
    assert readme.endswith("\nrest\n")

    # A changed verdict makes the published pages stale again.
    assert main(_publish_args(tree, "set", "2026-02-01-v1", "TC_Beta_001_one", "NOK")) == 0
    capsys.readouterr()
    assert main(_publish_args(tree, "publish", "--check")) == 1
    out = capsys.readouterr().out
    assert "2026-02-01-v1.md" in out and "README.md" in out


def test_publish_removes_a_report_whose_campaign_is_gone(tmp_path):
    tree = _publish_tree(tmp_path)
    assert main(_publish_args(tree, "new", "gone", "--date", "2026-01-01")) == 0
    assert main(_publish_args(tree, "publish")) == 0
    (tree["campaigns"] / "gone.yaml").unlink()
    hand_written = tree["campaigns"] / "notes.md"
    hand_written.write_text("# kept: not generated\n")

    assert main(_publish_args(tree, "publish", "--check")) == 1
    assert main(_publish_args(tree, "publish")) == 0
    assert not (tree["campaigns"] / "gone.md").exists()
    assert hand_written.is_file()
    assert "No campaign has been recorded yet." in (tree["tests"] / "README.md").read_text()


def test_publish_leaves_the_repository_readme_alone_for_another_suite(tree):
    # --tests-dir elsewhere while --root defaults to this checkout: the real
    # README.md must not be rewritten from a foreign suite's campaigns.
    assert main(_args(tree, "new", "run1", "--date", "2026-11-25")) == 0
    ctx_outputs, _stale = publish_outputs(
        Context(_ROOT, tree["tests"], tree["campaigns"], parse_definitions(tree["tests"]))
    )
    assert _ROOT / "README.md" not in ctx_outputs
    assert set(ctx_outputs) == {tree["campaigns"] / "run1.md"}


def test_unbalanced_block_markers_are_an_error(tmp_path, capsys):
    tree = _publish_tree(tmp_path)
    (tree["tests"] / "README.md").write_text("<!-- BEGIN campaign-index: x -->\nno end\n")
    assert main(_publish_args(tree, "publish")) == 2
    assert "unbalanced 'campaign-index' block markers" in capsys.readouterr().err


def test_committed_reports_match_the_campaigns():
    """The same gate as CI's doc-facts job: published pages equal the YAML."""
    tests_dir = _ROOT / "test"
    ctx = Context(_ROOT, tests_dir, tests_dir / "campaigns", parse_definitions(tests_dir))
    outputs, stale = publish_outputs(ctx)
    out_of_date = [
        str(path.relative_to(_ROOT))
        for path, text in outputs.items()
        if not path.is_file() or path.read_text(encoding="utf-8") != text
    ]
    assert out_of_date == [], "run 'python3 tools/test_report.py publish' and commit the result"
    assert stale == []


def test_diff_classifies_regressions_and_fixes(tree, capsys):
    assert main(_args(tree, "new", "a")) == 0
    assert main(_args(tree, "new", "b")) == 0
    for test_id in ("TC_Alpha_001_one", "TC_Alpha_002_two", "TC_Beta_001_one"):
        assert main(_args(tree, "set", "a", test_id, "OK")) == 0
    assert main(_args(tree, "set", "b", "TC_Alpha_001_one", "NOK")) == 0
    assert main(_args(tree, "set", "b", "TC_Alpha_002_two", "OK")) == 0
    assert main(_args(tree, "set", "b", "TC_Beta_001_one", "OK")) == 0

    capsys.readouterr()
    assert main(_args(tree, "diff", "a", "b")) == 0
    out = capsys.readouterr().out
    assert "regressions (OK->NOK): 1" in out
    assert "TC_Alpha_001_one: OK -> NOK" in out

    assert main(_args(tree, "diff", "a", "b", "--fail-on-regression")) == 1


def test_new_from_seeds_previous_verdicts(tree):
    assert main(_args(tree, "new", "base")) == 0
    assert main(_args(tree, "set", "base", "TC_Alpha_001_one", "OK", "--notes", "seen")) == 0
    assert main(_args(tree, "new", "next", "--from", "base")) == 0
    campaign = load_campaign(tree["campaigns"] / "next.yaml")
    assert set(campaign.by_id()) == {"TC_Alpha_001_one"}
    assert campaign.get("TC_Alpha_001_one").verdict == "OK"
    assert campaign.get("TC_Alpha_001_one").notes == "seen"


def test_real_suite_parses_and_baseline_validates():
    tests_dir = _ROOT / "test"
    defs = parse_definitions(tests_dir)
    assert len(defs) == 205

    baseline = tests_dir / "campaigns" / "2026-11-24-baseline.yaml"
    if not baseline.is_file():
        pytest.skip("baseline campaign not present")
    # The baseline is a historical run: cases added later have no result in it.
    # Unknown ids, duplicates and bad verdicts are still errors.
    errors, _warnings = validate_campaign(
        defs, load_campaign(baseline), allow_partial=True, tests_dir=tests_dir)
    assert errors == []


# ── QoL: campaign memory, short ids, review, discovery ───────────────────────


def _session(tree: dict[str, Path], campaign: str) -> ReviewSession:
    defs = parse_definitions(tree["tests"])
    ctx = Context(tree["root"], tree["tests"], tree["campaigns"], defs)
    return ReviewSession(ctx, tree["campaigns"] / f"{campaign}.yaml")


def test_resolve_definition_accepts_short_forms(tree):
    defs = parse_definitions(tree["tests"])
    assert resolve_definition("TC_Alpha_001_one", defs).id == "TC_Alpha_001_one"
    assert resolve_definition("Alpha_001", defs).id == "TC_Alpha_001_one"
    assert resolve_definition("two", defs).id == "TC_Alpha_002_two"
    assert resolve_definition("@3", defs).id == "TC_Beta_001_one"
    with pytest.raises(Exception, match="ambiguous"):
        resolve_definition("001", defs)
    with pytest.raises(Exception, match="unknown"):
        resolve_definition("does-not-exist", defs)


def test_campaign_is_remembered_and_env_overrides(tree, monkeypatch):
    assert main(_args(tree, "new", "run1")) == 0
    assert main(_args(tree, "new", "run2")) == 0

    # run2 is current after `new`; set it explicitly to run1 for the test.
    assert main(_args(tree, "use", "run1")) == 0
    # No campaign positional: resolves through the remembered campaign.
    assert main(_args(tree, "set", "TC_Alpha_001_one", "OK")) == 0
    assert load_campaign(tree["campaigns"] / "run1.yaml").get("TC_Alpha_001_one").verdict == "OK"
    assert load_campaign(tree["campaigns"] / "run2.yaml").results == []

    monkeypatch.setenv("BOAT_TEST_CAMPAIGN", "run2")
    assert main(_args(tree, "set", "TC_Alpha_002_two", "NOK")) == 0
    assert load_campaign(tree["campaigns"] / "run2.yaml").get("TC_Alpha_002_two").verdict == "NOK"

    # Explicit positional wins over the env var.
    assert main(_args(tree, "set", "run1", "TC_Beta_001_one", "NOT_TESTED")) == 0
    assert load_campaign(tree["campaigns"] / "run1.yaml").get("TC_Beta_001_one") is not None
    assert load_campaign(tree["campaigns"] / "run2.yaml").get("TC_Beta_001_one") is None


def test_review_plain_records_and_advances(tree):
    assert main(_args(tree, "new", "run1")) == 0
    session = _session(tree, "run1")
    inputs = iter(["o", "q"])
    view = ReviewPlain(
        session,
        input_fn=lambda _prompt: next(inputs),
        output=lambda _line: None,
        ask_notes=False,
    )
    assert view.run() == 0
    campaign = load_campaign(tree["campaigns"] / "run1.yaml")
    assert campaign.get("TC_Alpha_001_one").verdict == "OK"
    assert campaign.get("TC_Alpha_002_two") is None


def test_review_session_undo_and_filters(tree):
    assert main(_args(tree, "new", "run1")) == 0
    session = _session(tree, "run1")
    assert session.current().id == "TC_Alpha_001_one"
    session.set_verdict("NOK")
    assert load_campaign(tree["campaigns"] / "run1.yaml").get("TC_Alpha_001_one").verdict == "NOK"
    assert session.undo() == "TC_Alpha_001_one"
    assert load_campaign(tree["campaigns"] / "run1.yaml").get("TC_Alpha_001_one") is None

    session.filter = ReviewFilter(kind="set", set_name="Beta")
    session.rebuild()
    assert [tid for tid in session.visible] == ["TC_Beta_001_one"]


def test_review_handle_key_navigation_and_verdict(tree):
    assert main(_args(tree, "new", "run1")) == 0
    session = _session(tree, "run1")
    tui = ReviewTUI(session, ask_notes=False)
    assert tui._handle_key(None, ord("j")) is True
    assert session.current().id == "TC_Alpha_002_two"
    assert tui._handle_key(None, ord("o")) is True
    assert session.campaign.get("TC_Alpha_002_two").verdict == "OK"
    assert tui._handle_key(None, ord("u")) is True
    assert session.campaign.get("TC_Alpha_002_two") is None
    assert tui._handle_key(None, ord("q")) is False


def test_list_filters_and_ids_only(tree, capsys):
    assert main(_args(tree, "new", "run1")) == 0
    assert main(_args(tree, "set", "run1", "TC_Alpha_001_one", "OK")) == 0

    capsys.readouterr()
    assert main(_args(tree, "list", "run1", "--set", "Alpha", "--ids-only")) == 0
    assert capsys.readouterr().out.splitlines() == ["TC_Alpha_001_one", "TC_Alpha_002_two"]

    assert main(_args(tree, "list", "run1", "--set", "Alpha", "--unrecorded", "--ids-only")) == 0
    assert capsys.readouterr().out.splitlines() == ["TC_Alpha_002_two"]

    assert main(_args(tree, "list", "run1", "--verdict", "OK", "--ids-only")) == 0
    assert capsys.readouterr().out.splitlines() == ["TC_Alpha_001_one"]


def test_unset_clears_a_result(tree, capsys):
    assert main(_args(tree, "new", "run1")) == 0
    assert main(_args(tree, "set", "run1", "TC_Alpha_001_one", "OK")) == 0
    assert main(_args(tree, "unset", "run1", "Alpha_001")) == 0
    assert load_campaign(tree["campaigns"] / "run1.yaml").get("TC_Alpha_001_one") is None
    assert main(_args(tree, "unset", "run1", "Alpha_001")) == 0
    assert "not recorded" in capsys.readouterr().out


def test_completion_and_campaigns(tree, capsys):
    assert main(_args(tree, "new", "run1")) == 0
    capsys.readouterr()
    assert main(_args(tree, "campaigns")) == 0
    assert "run1" in capsys.readouterr().out
    assert main(_args(tree, "completion", "bash")) == 0
    script = capsys.readouterr().out
    assert "_test_report_complete" in script
    assert "list --ids-only" in script


# ── TUI UX: line editor, filter form, focus, clear ───────────────────────────


def test_line_editor_accept_cancel_and_edit():
    editor = LineEditor("ab")
    assert editor.feed(ord("c")) is None
    assert editor.text == "abc"
    assert editor.feed(127) is None
    assert editor.text == "ab"
    assert editor.feed(21) is None
    assert editor.text == ""
    for char in "hey":
        assert editor.feed(ord(char)) is None
    assert editor.feed(10) == ("accept", "hey")
    assert LineEditor().feed(27) == ("cancel", None)
    assert LineEditor("x").feed("\x1b") == ("cancel", None)


def test_filter_form_navigation_apply_and_clear():
    form = FilterForm(sets=["CAN", "Gateway"], tags=["AI", "Timeout"])
    assert form.handle_key(9) is None                 # Tab: Set -> Tag
    assert form.handle_key(ord("l")) is None          # Tag: any -> AI
    assert form.handle_key(9) is None                 # Tag -> Verdict
    assert form.handle_key(ord("l")) is None          # Verdict: any -> OK
    assert form.handle_key(9) is None                 # Verdict -> Unrecorded
    assert form.handle_key(ord(" ")) is None          # toggle on
    assert form.handle_key(9) is None                 # Unrecorded -> Text
    for char in "abc":
        assert form.handle_key(ord(char)) is None
    review_filter = form.to_filter()
    assert review_filter.set_name == ""
    assert review_filter.tag == "AI"
    assert review_filter.verdict == "OK"
    assert review_filter.unrecorded is True
    assert review_filter.text == "abc"

    # 'c' clears from a non-text field, but types in the text field.
    assert form.handle_key(9) is None                 # Text -> Set
    assert form.handle_key(ord("c")) == "clear"
    assert form.to_filter() == ReviewFilter()


def test_filter_form_preview_and_cancel(tree):
    defs = parse_definitions(tree["tests"])
    form = FilterForm.from_filter(ReviewFilter(kind="set", set_name="Alpha"), ["Alpha", "Beta"], [])
    assert form.preview_count(defs, {}) == 2
    assert form.handle_key(27) == "cancel"
    # From the current filter round-trip.
    assert FilterForm.from_filter(ReviewFilter(tag="Cross"), ["Alpha"], ["Cross"]).to_filter().tag == "Cross"


def _with_intro(tree: dict[str, Path]) -> None:
    (tree["tests"] / "Alpha.md").write_text(
        "# TestSet: Alpha\n\nWhat Alpha covers.\n\nCommon precondition: gateway running.\n\n---\n\n"
        + _case("TC_Alpha_001_one", "[Alpha]")
        + "\n---\n\n"
        + _case("TC_Alpha_002_two", "[Alpha], [Cross]")
    )


def test_definitions_carry_their_testset_intro(tree):
    _with_intro(tree)
    one, two, beta = parse_definitions(tree["tests"])
    assert one.intro == (
        "# TestSet: Alpha\n\nWhat Alpha covers.\n\nCommon precondition: gateway running."
    )
    assert two.intro == one.intro
    assert beta.intro == "# Beta"


def test_handle_key_toggles_testset_intro(tree):
    _with_intro(tree)
    assert main(_args(tree, "new", "run1")) == 0
    session = _session(tree, "run1")
    tui = ReviewTUI(session, ask_notes=False)

    # `!` opens the intro at the top, a second `!` returns to the same place.
    session.detail_scroll = 7
    tui.show_help = True
    tui._handle_key(None, ord("!"))
    assert (tui.show_intro, tui.show_help, session.detail_scroll) == (True, False, 0)
    text = [line for line, _attr in tui._intro_lines(session.current(), 60)]
    assert text[0] == "TestSet: Alpha"
    assert "Common precondition: gateway running." in text
    tui._handle_key(None, ord("!"))
    assert (tui.show_intro, session.detail_scroll) == (False, 7)

    # Esc closes it too; after moving on, the new case starts at its top.
    tui._handle_key(None, ord("!"))
    tui._handle_key(None, ord("j"))
    assert tui.show_intro is True
    tui._handle_key(None, 27)
    assert (tui.show_intro, session.detail_scroll) == (False, 0)


def _kinds_of(text: str, search: str = "") -> dict[str, list[str]]:
    """Highlighted pieces of ``text`` by kind."""
    out: dict[str, list[str]] = {}
    position = 0
    for kind, group in itertools.groupby(markup_kinds(text, search)):
        length = len(list(group))
        out.setdefault(kind, []).append(text[position:position + length])
        position += length
    return out


def test_markup_kinds_highlights_case_structure():
    kinds = _kinds_of(
        "**TestSteps:**\n1. Run `boat frame\n   send` on the **same** bus\n\n"
        "**Expected:**\n- Step 2: it works\n"
    )
    assert kinds["section"] == ["**TestSteps:**", "**Expected:**"]
    assert kinds["step"] == ["1.", "Step 2:"]
    assert kinds["code"] == ["`boat frame\n   send`"]
    assert kinds["bold"] == ["**same**"]


def test_markup_kinds_commands_without_backticks():
    kinds = _kinds_of("Setup:\n\t- sudo modprobe vcan\n3. Import:\n   boat replay import a \\\n     --x 1\nboats")
    assert kinds["code"] == ["sudo modprobe vcan", "boat replay import a \\\n     --x 1"]


def test_markup_kinds_stray_backtick_and_search():
    kinds = _kinds_of("- a ` stray\n- `ok`\n- needle NEEDLE", search="needle")
    assert kinds["code"] == ["`ok`"]
    assert kinds["match"] == ["needle", "NEEDLE"]


def test_wrap_text_keeps_every_character(tree):
    """Highlighting must never change the text of a real case or intro."""
    assert main(_args(tree, "new", "run1")) == 0
    tui = ReviewTUI(_session(tree, "run1"))
    for definition in parse_definitions(_ROOT / "test"):
        for text in (definition.body, definition.intro):
            lines = tui._wrap_text(text, 50)
            expected = "".join(raw.expandtabs() for raw in text.splitlines())
            assert "".join(line for line, _runs in lines) == expected, definition.id
            assert all(sum(n for n, _attr in runs) == len(line) for line, runs in lines)


def test_plain_review_prints_testset_intro(tree):
    _with_intro(tree)
    assert main(_args(tree, "new", "run1")) == 0
    inputs = iter(["!", "q"])
    printed: list[str] = []
    view = ReviewPlain(
        _session(tree, "run1"),
        input_fn=lambda _prompt: next(inputs),
        output=printed.append,
        ask_notes=False,
    )
    assert view.run() == 0
    assert any("Common precondition: gateway running." in line for line in printed)


def test_handle_key_scroll_and_clear(tree):
    assert main(_args(tree, "new", "run1")) == 0
    session = _session(tree, "run1")
    tui = ReviewTUI(session, ask_notes=False)

    assert session.current().id == "TC_Alpha_001_one"
    assert tui._handle_key(None, ord("j")) is True
    assert session.current().id == "TC_Alpha_002_two"
    assert tui._handle_key(None, ord("k")) is True
    assert session.current().id == "TC_Alpha_001_one"

    import curses

    session.detail_scroll = 0
    tui._handle_key(None, ord("J"))
    assert session.detail_scroll == 1
    tui._handle_key(None, ord("K"))
    assert session.detail_scroll == 0
    tui._handle_key(None, curses.KEY_NPAGE)
    assert session.detail_scroll == 10
    tui._handle_key(None, curses.KEY_PPAGE)
    assert session.detail_scroll == 0

    session.set_filter(ReviewFilter(kind="set", set_name="Alpha", text="alpha_001"))
    assert session.visible == ["TC_Alpha_001_one"]
    assert tui._handle_key(None, ord("x")) is True
    assert session.filter.set_name == ""
    assert session.filter.text == ""
    assert len(session.visible) == 3


def test_handle_key_copy_and_section_jumps(tree):
    assert main(_args(tree, "new", "run1")) == 0
    session = _session(tree, "run1")
    tui = ReviewTUI(session, ask_notes=False)

    copied = []
    tui._copy = lambda stdscr, text, label: copied.append((label, text))
    assert tui._handle_key(None, ord("y")) is True
    assert copied == [("case id", "TC_Alpha_001_one")]

    tui._detail_text = "RENDERED"
    assert tui._handle_key(None, ord("Y")) is True
    assert copied[-1] == ("definition", "RENDERED")

    tui._section_offsets = [0, 5, 10]
    session.detail_scroll = 6
    assert tui._handle_key(None, ord("{")) is True
    assert session.detail_scroll == 5
    assert tui._handle_key(None, ord("}")) is True
    assert session.detail_scroll == 10


def test_osc52_sequence_and_section_offsets():
    lines = [
        ("TC_X_001_one  [X.md]", 0),
        ("TestSets: [X]", 0),
        ("**Preconditions:**", 0),
        ("- a", 0),
        ("**TestSteps:**", 0),
        ("**Expected:**", 0),
        ("Notes:", 0),
        ("text", 0),
    ]
    assert section_offsets(lines) == [0, 2, 4, 5, 6]
    assert osc52_sequence("abc") == "\x1b]52;c;YWJj\x07"


def test_cycle_filter_clears_a_stale_set(tree):
    assert main(_args(tree, "new", "run1")) == 0
    session = _session(tree, "run1")
    session.set_filter(ReviewFilter(kind="set", set_name="Alpha"))
    session.cycle_filter()
    assert session.filter.kind == "all"
    assert session.filter.set_name == ""


def test_filter_composition_set_and_tag(tree):
    defs = parse_definitions(tree["tests"])
    review_filter = ReviewFilter(kind="set", set_name="Alpha", tag="Cross")
    matched = [d.id for d in defs if review_filter.matches(d, None)]
    assert matched == ["TC_Alpha_002_two"]
