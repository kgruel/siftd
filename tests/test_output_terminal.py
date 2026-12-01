"""Terminal policies not exercised at the CLI boundary: stream choice and reset."""

import io
import os

import pytest
from fakes.terminal import FakeTTY

from siftd.output import terminal


@pytest.mark.parametrize(("override", "tty", "no_color", "ansi"), [
    ("always", False, False, True),
    ("always", True, True, True),
    ("never", True, False, False),
    ("auto", True, False, True),
    ("auto", False, False, False),
    (None, True, True, False),
])
def test_color_overrides_and_release_to_auto(monkeypatch, override, tty, no_color, ansi):
    monkeypatch.setenv("NO_COLOR", "1" if no_color else "")
    monkeypatch.setattr(terminal, "_color_override", "never")
    terminal.set_color_override(override)
    assert terminal.should_use_ansi(FakeTTY() if tty else io.StringIO()) is ansi


@pytest.mark.parametrize(("target", "stdout", "ascii_mode"), [
    ("utf-8", "ascii", False),
    ("ascii", "utf-8", True),
])
def test_ascii_detection_uses_target_encoding(monkeypatch, target, stdout, ascii_mode):
    # Mixed stdout/stderr encoding is hard to arrange through argparse alone.
    from types import SimpleNamespace

    monkeypatch.setattr(terminal, "sys", SimpleNamespace(stdout=FakeTTY(stdout)))
    monkeypatch.setattr(terminal, "_ascii_override", True)
    terminal.set_ascii_override(None)
    assert terminal.prefers_ascii() is not ascii_mode
    assert terminal.prefers_ascii(FakeTTY(target)) is ascii_mode


def test_terminal_dimensions_follow_target_unless_overridden(monkeypatch):
    class SizedTTY(FakeTTY):
        def fileno(self):
            return 42

    def get_size(fd):
        assert fd == 42
        return os.terminal_size((31, 7))

    stream = SizedTTY()
    monkeypatch.delenv("COLUMNS", raising=False)
    monkeypatch.delenv("LINES", raising=False)
    monkeypatch.setattr(os, "get_terminal_size", get_size)
    assert terminal.term_width(stream=stream) == 31
    assert terminal.term_height(stream=stream) == 7
    monkeypatch.setenv("COLUMNS", "55")
    assert terminal.term_width(stream=stream) == 55


def test_color_prescan_ignores_an_option_like_search_term_after_the_separator():
    from siftd.cli import _prescan_color_flag

    assert _prescan_color_flag(["--color=never", "search", "--", "--color=always"]) == "never"
