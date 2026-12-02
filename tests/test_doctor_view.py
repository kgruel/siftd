"""Tests for the painted doctor progress view (siftd/doctor/view.py).

Regression coverage for the TTY crash: under a degenerate terminal that reports
0 columns (e.g. a pty opened by `script`), the two-column progress layout
derived negative widths and painted raised
``ValueError: Block row 0 width 0 != block width -10``. The live panel now
leaves a column free and suppresses frames when no usable viewport fits.
"""

import io

import pytest
from painted.core._text_width import display_width

from siftd.doctor.checks import Finding
from siftd.doctor.view import render_findings_block, render_progress_block, severity_glyph
from siftd.output.status import severity_rank

pytest.importorskip("painted")


def _text(block) -> str:
    """Render a Block to plain (no-ANSI) text for content assertions."""
    from painted import print_block

    sink = io.StringIO()
    print_block(block, sink, use_ansi=False)
    return sink.getvalue()


def test_severity_glyph_contract():
    """The single severity-glyph source: Unicode by default, ASCII on request.

    Pins the four severities, the pass/all-clear (None) glyph, and the neutral
    marker for an unrecognized severity (e.g. the declared-but-unused "hint") —
    which must NOT alias onto the pass glyph.
    """
    assert severity_glyph("error") == ("✗", "error")
    assert severity_glyph("warning") == ("⚠", "warning")
    assert severity_glyph("info") == ("ℹ", "muted")
    assert severity_glyph(None) == ("✓", "success")  # pass / all-clear

    assert severity_glyph("error", as_ascii=True) == ("x", "error")
    assert severity_glyph("warning", as_ascii=True) == ("!", "warning")
    assert severity_glyph("info", as_ascii=True) == ("i", "muted")
    assert severity_glyph(None, as_ascii=True) == ("+", "success")

    # Unknown / "hint" -> neutral marker, never the pass glyph (regression guard).
    assert severity_glyph("hint") == ("?", "muted")
    assert severity_glyph("hint", as_ascii=True) == ("?", "muted")
    assert severity_glyph("nonsense", as_ascii=True) == ("?", "muted")


def _findings():
    return {
        "schema-version": [],  # passed
        "ingest-errors": [
            Finding(
                check="ingest-errors",
                severity="warning",
                message="claude_code: 8 file(s) failed",
                fix_available=True,
                fix_command="siftd doctor --verbose",
            )
        ],
        # "pricing-provenance" intentionally absent from completed -> pending
    }


@pytest.fixture
def terminal_size(monkeypatch, capfd):
    import os

    from painted import IconSet, use_icons

    monkeypatch.delenv("COLUMNS", raising=False)
    monkeypatch.delenv("LINES", raising=False)

    def set_size(cols, rows=24):
        monkeypatch.setattr(os, "get_terminal_size", lambda fd: os.terminal_size((cols, rows)))

    with use_icons(IconSet()):
        yield set_size


@pytest.mark.parametrize(("reported_cols", "usable_cols"), [
    (0, 80), (-5, 0), (1, 0), (10, 10), (40, 40), (120, 120),
])
def test_render_progress_block_survives_any_terminal_width(reported_cols, usable_cols, terminal_size):
    terminal_size(reported_cols)
    text = _text(render_progress_block(
        ["schema-version", "ingest-errors", "pricing-provenance"], _findings(),
    ))
    if usable_cols:
        assert text.strip()
        assert all(display_width(line) < usable_cols for line in text.splitlines())
    else:
        assert text == ""


@pytest.mark.parametrize("width", [20, 30, 60, 100])
def test_progress_panel_clips_long_names_and_messages(width, terminal_size):
    terminal_size(width)
    name = "an-extremely-long-check-name-number-1-well-past-the-cap"
    completed = {
        name: [Finding(check=name, severity="error", message="x" * 200, fix_available=False)],
    }
    text = _text(render_progress_block([name, "next"], completed, current="非常に長い日本語のチェック名です"))
    lines = text.splitlines()
    assert lines and all(display_width(line) < width for line in lines)
    assert "…" in lines[0] and "…" in lines[-1]


def test_fit_truncates_row_to_width():
    from siftd.doctor.view import _fit

    assert _fit([("x" * 100, None)], 20).width <= 20  # long row clipped to width
    assert _fit([("short", None)], 20).width <= 20  # short row stays natural


def test_clean_progress_panel_survives_a_zero_width_pty(terminal_size):
    terminal_size(0)
    text = _text(render_progress_block(
        ["schema-version", "fts-stale"],
        {"schema-version": [], "fts-stale": []},
    ))
    assert "2/2" in text and "✓" in text
    assert "↳" not in text


# --- severity vocabulary -----------------------------------------------------


def test_severity_rank_orders_worst_first():
    """error < warning < info < anything-else; unknown / hint sort last (tie)."""
    assert severity_rank("error") < severity_rank("warning") < severity_rank("info")
    assert severity_rank("hint") == severity_rank("nonsense") == severity_rank(None)
    assert severity_rank("info") < severity_rank("hint")


# --- the live progress panel -------------------------------------------------


def test_progress_panel_bar_carries_current_and_count_over_issue_feed(terminal_size):
    """The live panel is a single activity bar (current check + done/total count)
    over an accumulating issue feed — no passed/pending lists, no running tally
    (those belong to the settled report)."""
    terminal_size(100)

    completed = {
        "schema-version": [],  # a clean check — does NOT get its own line
        "cost-coverage": [],
        "ingest-errors": [
            Finding(
                check="ingest-errors", severity="warning",
                message="8 file(s) failed", fix_available=True,
                fix_command="siftd doctor --verbose",
            )
        ],
    }
    # 5 names total, 3 completed → the bar reads 3/5; the just-resolved check is
    # the bar's label.
    block = render_progress_block(
        ["schema-version", "cost-coverage", "ingest-errors", "fts-stale", "config-valid"],
        completed,
        current="cost-coverage",
    )
    text = _text(block)

    assert "cost-coverage" in text  # the current check rides the bar label
    assert "3/5" in text  # the done/total count
    assert "ingest-errors: 8 file(s) failed" in text  # the issue, one-line shape
    # No passed/pending lists and no running tally in the live panel.
    assert "pending" not in text
    assert "passed" not in text
    # A clean check never gets its own feed line.
    assert "schema-version" not in text
    assert "more" not in text  # every issue fits, so nothing is elided


def test_progress_panel_handles_no_checks_without_a_false_pass(terminal_size):
    terminal_size(80)
    text = _text(render_progress_block([], {}))
    assert "0/0" in text
    assert "✓" not in text


# --- the settled findings report --------------------------------------------


def test_findings_report_all_passed_message():
    text = _text(render_findings_block([], show_fixes=False, total_checks=17))
    assert "All 17 checks passed." in text


def test_findings_report_lists_issues_tally_and_fixes():
    findings = [
        Finding(check="db-fk", severity="error", message="2 orphaned rows",
                fix_available=True, fix_command="siftd doctor fix"),
        Finding(check="ingest-errors", severity="warning", message="8 file(s) failed",
                fix_available=False),
    ]
    text = _text(render_findings_block(findings, show_fixes=True, total_checks=10))

    # Issues, worst-first (error before warning), as "check: message".
    assert text.index("db-fk:") < text.index("ingest-errors:")
    assert "2 orphaned rows" in text
    # Severity tally: 1 error, 1 warning, and 10 - 2-with-findings = 8 passed.
    assert "1 error" in text and "1 warning" in text and "8 passed" in text
    # The "To fix" section lists the deduped fix command.
    assert "To fix" in text
    assert "siftd doctor fix" in text


def test_findings_report_hides_fix_continuation_in_show_fixes_mode():
    """With show_fixes the fix command moves to the 'To fix' section, so the
    inline ``↳ fix_command`` continuation is suppressed (no duplication)."""
    findings = [
        Finding(check="x", severity="warning", message="m",
                fix_available=True, fix_command="siftd fix-it"),
    ]
    inline = _text(render_findings_block(findings, show_fixes=False, total_checks=1))
    sectioned = _text(render_findings_block(findings, show_fixes=True, total_checks=1))
    assert "↳" in inline and "siftd fix-it" in inline  # inline continuation
    assert "↳" not in sectioned  # suppressed; the command is in "To fix"
    assert "To fix" in sectioned and "siftd fix-it" in sectioned


@pytest.mark.parametrize("rows", [1, 2, 3, 6, 12, 24])
def test_progress_panel_fits_the_terminal_height(rows, terminal_size):
    terminal_size(100, rows)
    names = [f"check-{i}" for i in range(30)]
    completed = {
        n: [Finding(check=n, severity="warning", message=f"issue {i}", fix_available=False)]
        for i, n in enumerate(names)
    }
    lines = _text(render_progress_block(names, completed, current="check-3")).splitlines()
    assert len(lines) < rows, "the live panel grew past the viewport"
    if rows > 1:
        assert "30/30" in lines[0]


@pytest.mark.parametrize(("rows", "visible", "hidden"), [(8, 2, 10), (24, 12, 0)])
def test_elided_issues_are_counted_in_the_live_panel(terminal_size, rows, visible, hidden):
    terminal_size(100, rows)
    names = [f"check-{i:02}" for i in range(12)]
    completed = {
        n: [Finding(check=n, severity="warning", message=f"issue {i}", fix_available=False)]
        for i, n in enumerate(names)
    }

    out = _text(render_progress_block(names, completed))
    issue_lines = [line.strip() for line in out.splitlines() if "issue " in line]
    assert issue_lines == [f"⚠ check-{i:02}: issue {i}" for i in range(visible)]
    more_lines = [line.strip() for line in out.splitlines() if "more" in line]
    assert more_lines == ([f"… +{hidden} more"] if hidden else [])
