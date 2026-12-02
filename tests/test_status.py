"""Contract tests for the status vocabulary (output/status.py).

Under capsys the captured streams are not TTYs, so status emits ASCII glyphs and
no ANSI — deterministic to assert on. The Unicode/color path is exercised
separately with a fake-TTY stream.
"""

from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest
from fakes.live_screen import LiveScreen

from siftd.output import status


def test_confirm_goes_to_stdout_with_ascii_glyph(capsys):
    status.confirm("Imported 412 files")
    out, err = capsys.readouterr()
    assert "+ Imported 412 files" in out
    assert err == ""
    assert "\x1b[" not in out  # color stripped for a non-TTY stream


def test_error_goes_to_stderr(capsys):
    status.error("Database not found")
    out, err = capsys.readouterr()
    assert out == ""
    assert "x Database not found" in err


def test_info_and_warning_go_to_stderr(capsys):
    status.info("No results for: error")
    status.warning("adapter failed")
    out, err = capsys.readouterr()
    assert out == ""
    assert "i No results for: error" in err
    assert "! adapter failed" in err


def test_hint_renders_as_arrow_continuation(capsys):
    status.error("Database not found", hint="Run 'siftd ingest'")
    _, err = capsys.readouterr()
    lines = [ln for ln in err.splitlines() if ln.strip()]
    assert "x Database not found" in lines[0]
    assert "-> Run 'siftd ingest'" in lines[1]


def test_detail_renders_as_continuation(capsys):
    status.error("Failed", detail="permission denied")
    _, err = capsys.readouterr()
    assert "permission denied" in err


def test_db_missing_is_the_couplet(capsys):
    status.db_missing("/tmp/x.db")
    _, err = capsys.readouterr()
    assert "Database not found: /tmp/x.db" in err
    assert "Run 'siftd ingest'" in err


def test_caveats_map_severity_to_glyph(capsys):
    items = [
        SimpleNamespace(severity="warning", message="deprecated flag", fix_command=None),
        SimpleNamespace(severity="info", message="indexing pending", fix_command="siftd ingest"),
    ]
    status.caveats(items)
    _, err = capsys.readouterr()
    assert "! deprecated flag" in err
    assert "i indexing pending" in err
    assert "-> siftd ingest" in err


def test_stream_override_redirects(capsys):
    status.error("to stdout", stream=sys.stdout)
    out, err = capsys.readouterr()
    assert "x to stdout" in out
    assert err == ""


def test_unicode_glyph_and_color_on_a_tty(monkeypatch, terminal_streams):
    from painted import ASCII_ICONS, use_icons

    from siftd.output import terminal

    terminal.set_color_override(None)
    terminal.set_ascii_override(None)
    monkeypatch.delenv("NO_COLOR", raising=False)
    buf = LiveScreen()
    with use_icons(ASCII_ICONS):
        status.info("index ready", stream=buf)
    assert buf.lines == ("ℹ index ready",)
    assert "\x1b[" in buf.getvalue()


# --- severity_glyph / severity_mark (the severity-vocabulary primitives) ---


def test_severity_glyph_is_sourced_from_the_status_module():
    # severity_glyph now lives beside the callout severity vocabulary (it used to
    # live in doctor.view, forcing a cli -> doctor import). The contract holds.
    from siftd.output.status import severity_glyph

    assert severity_glyph("error") == ("✗", "error")
    assert severity_glyph(None) == ("✓", "success")  # pass / all-clear
    assert severity_glyph("error", as_ascii=True) == ("x", "error")
    assert severity_glyph("nonsense") == ("?", "muted")  # unknown → neutral, never all-clear


def test_severity_mark_resolves_the_glyph_to_a_palette_style():
    from painted import Style, use_theme

    from siftd.output.status import severity_mark
    from siftd.output.theme import siftd_theme

    with use_theme(siftd_theme):
        warn_glyph, warn_style = severity_mark("warning")
        ok_glyph, ok_style = severity_mark(None)
    assert warn_glyph == "⚠" and ok_glyph == "✓"
    assert isinstance(warn_style, Style) and isinstance(ok_style, Style)
    # Distinct roles (warning vs success) → distinct styles, so a glyph dropped
    # into a definitions value carries its own colour.
    assert warn_style != ok_style
    # ASCII degradation is forwarded to the glyph.
    assert severity_mark("warning", as_ascii=True)[0] == "!"


def _assert_interrupted(capsys, hint=None):
    out, err = capsys.readouterr()
    assert out == ""
    expected = ["! Interrupted."]
    if hint is not None:
        expected.append(f"-> {hint}")
    assert [line.strip() for line in err.splitlines() if line.strip()] == expected


def test_interrupted_says_so_on_stderr(capsys):
    status.interrupted()
    _assert_interrupted(capsys)


def test_interrupted_carries_the_hint_resolved_as_the_interrupt_passed(capsys):
    phase = "connecting"
    with pytest.raises(KeyboardInterrupt) as caught, status.interrupt_hint(lambda: f"Stopped while {phase}."):
        phase = "uploading"
        raise KeyboardInterrupt
    phase = "merging"
    status.interrupted(caught.value)
    _assert_interrupted(capsys, "Stopped while uploading.")


def test_a_hint_provider_with_nothing_true_to_say_stays_silent(capsys):
    with pytest.raises(KeyboardInterrupt) as caught, status.interrupt_hint(lambda: None):
        raise KeyboardInterrupt
    status.interrupted(caught.value)
    _assert_interrupted(capsys)


def test_a_failing_hint_provider_does_not_mask_the_interrupt(capsys):
    def boom():
        raise RuntimeError

    with pytest.raises(KeyboardInterrupt) as caught, status.interrupt_hint(boom):
        raise KeyboardInterrupt
    status.interrupted(caught.value)
    _assert_interrupted(capsys)


@pytest.mark.parametrize(("outer", "expected"), [("outer", "outer"), (None, "inner")])
def test_nested_hint_uses_outer_when_it_has_one(capsys, outer, expected):
    with (
        pytest.raises(KeyboardInterrupt) as caught,
        status.interrupt_hint(lambda: outer),
        status.interrupt_hint(lambda: "inner"),
    ):
        raise KeyboardInterrupt
    status.interrupted(caught.value)
    _assert_interrupted(capsys, expected)


def test_a_completed_block_leaves_no_hint_behind(capsys):
    with status.interrupt_hint(lambda: "finished operation"):
        pass
    status.interrupted(KeyboardInterrupt())
    _assert_interrupted(capsys)
