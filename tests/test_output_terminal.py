"""Terminal policy as observed by help readers and stream-dimension callers."""

import os
import re

import pytest
from fakes.terminal import FakeTTY

from siftd.cli import main
from siftd.output import terminal


@pytest.mark.parametrize(("flags", "tty", "no_color", "ansi"), [
    (["--color=always"], False, False, True),
    (["--color=always"], True, True, True),
    (["--color=never"], True, False, False),
    ([], True, False, True),
    ([], False, False, False),
    ([], True, True, False),
])
def test_help_emits_color_only_on_the_requested_stream(
    terminal_streams, monkeypatch, capsys, flags, tty, no_color, ansi,
):
    terminal_streams(stdout=tty)
    monkeypatch.setenv("NO_COLOR", "1" if no_color else "")
    monkeypatch.setenv("COLORFGBG", "15;0")
    monkeypatch.delenv("SIFTD_DEBUG_THEME", raising=False)
    # Prime the process-wide override. A later invocation without --color
    # must use its own TTY and environment, not the previous command's flag.
    with pytest.raises(SystemExit) as previous:
        main([f"--color={'never' if ansi else 'always'}", "--help"])
    assert previous.value.code == 0
    capsys.readouterr()
    with pytest.raises(SystemExit) as result:
        main([*flags, "--help"])
    assert result.value.code == 0
    out, err = capsys.readouterr()
    assert "Aggregate and query LLM conversation logs" in out
    assert bool(re.search(r"\x1b\[[\d;]*m", out)) is ansi
    assert err == ""


@pytest.mark.parametrize(("encoding", "glyph"), [("ascii", "..."), ("utf-8", "…")])
def test_ellipsis_uses_the_target_encoding(
    terminal_streams, monkeypatch, encoding, glyph,
):
    from types import SimpleNamespace

    stdout_encoding = "ascii" if encoding == "utf-8" else "utf-8"
    monkeypatch.setattr(terminal, "sys", SimpleNamespace(stdout=FakeTTY(stdout_encoding)))
    terminal.set_ascii_override(True)
    terminal.set_ascii_override(None)
    assert terminal.ellipsis(FakeTTY(encoding)) == glyph


def test_terminal_dimensions_follow_target_unless_overridden(monkeypatch):
    class SizedTTY(FakeTTY):
        def fileno(self):
            return 42

    def get_size(fd):
        if fd == 42:
            return os.terminal_size((31, 7))
        raise OSError("not a terminal")

    stream = SizedTTY()
    monkeypatch.delenv("COLUMNS", raising=False)
    monkeypatch.delenv("LINES", raising=False)
    monkeypatch.setattr(os, "get_terminal_size", get_size)
    assert terminal.term_width(stream=stream) == 31
    assert terminal.term_height(stream=stream) == 7
    monkeypatch.setenv("COLUMNS", "55")
    monkeypatch.setenv("LINES", "12")
    assert terminal.term_width(stream=stream) == 55
    assert terminal.term_height(stream=stream) == 12


def test_option_like_search_term_does_not_override_color(
    test_db, terminal_streams, monkeypatch, capsys,
):
    terminal_streams(stdout=True, stderr=True)
    monkeypatch.setenv("COLORFGBG", "15;0")
    for mode, ansi in (("never", False), ("always", True)):
        assert main(["--db", str(test_db), f"--color={mode}",
                     "search", "--mode=fts", "--", "--color=always"]) == 0
        out, err = capsys.readouterr()
        assert out == ""
        assert "No results for: --color=always" in err
        assert bool(re.search(r"\x1b\[[\d;]*m", err)) is ansi
