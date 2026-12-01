"""Tests for siftd.output.terminal's process-wide colour/ascii overrides.

P4/P6: ``--color=always|never`` and ``SIFTD_ASCII``/``ui.ascii`` short-circuit
the TTY/locale auto-detection in ``should_use_ansi``/``prefers_ascii`` without
adding a second decision point — this pins that override behaviour and that it
releases cleanly back to auto-detect.
"""

from __future__ import annotations

import io

import pytest

from siftd.output import terminal


class _FakeTTY(io.StringIO):
    def isatty(self) -> bool:
        return True


@pytest.fixture(autouse=True)
def _reset_overrides():
    """Overrides are process-wide globals; every test starts and ends clean."""
    terminal.set_color_override(None)
    terminal.set_ascii_override(None)
    yield
    terminal.set_color_override(None)
    terminal.set_ascii_override(None)


class TestColorOverride:
    def test_always_forces_ansi_on_a_pipe(self, monkeypatch):
        monkeypatch.delenv("NO_COLOR", raising=False)
        terminal.set_color_override("always")
        assert terminal.should_use_ansi(io.StringIO()) is True

    def test_never_forces_off_on_a_tty(self, monkeypatch):
        terminal.set_color_override("never")
        assert terminal.should_use_ansi(_FakeTTY()) is False

    def test_always_wins_over_no_color(self, monkeypatch):
        """An explicit --color=always is a clearer signal than NO_COLOR."""
        monkeypatch.setenv("NO_COLOR", "1")
        terminal.set_color_override("always")
        assert terminal.should_use_ansi(_FakeTTY()) is True

    def test_invalid_mode_releases_to_auto_detect(self, monkeypatch):
        monkeypatch.delenv("NO_COLOR", raising=False)
        terminal.set_color_override("auto")
        assert terminal.should_use_ansi(_FakeTTY()) is True
        assert terminal.should_use_ansi(io.StringIO()) is False

    def test_none_is_auto_detect(self, monkeypatch):
        monkeypatch.setenv("NO_COLOR", "1")
        terminal.set_color_override(None)
        assert terminal.should_use_ansi(_FakeTTY()) is False


class TestAsciiOverride:
    def test_true_forces_ascii_on_a_capable_tty(self, monkeypatch):
        monkeypatch.setattr(terminal, "supports_unicode", lambda *_: True)
        terminal.set_ascii_override(True)
        assert terminal.prefers_ascii(_FakeTTY()) is True

    def test_false_forces_unicode_even_when_detection_would_degrade(self, monkeypatch):
        monkeypatch.setattr(terminal, "supports_unicode", lambda *_: False)
        terminal.set_ascii_override(False)
        assert terminal.prefers_ascii(_FakeTTY()) is False

    def test_none_is_auto_detect(self, monkeypatch):
        monkeypatch.setattr(terminal, "supports_unicode", lambda *_: True)
        terminal.set_ascii_override(None)
        assert terminal.prefers_ascii(_FakeTTY()) is False  # unicode-capable TTY
        assert terminal.prefers_ascii(io.StringIO()) is True  # a pipe


@pytest.mark.parametrize(("stdout_encoding", "stderr_encoding", "expected"), [
    ("ascii", "utf-8", False),
    ("utf-8", "ascii", True),
])
def test_ascii_detection_uses_target_encoding(monkeypatch, stdout_encoding, stderr_encoding, expected):
    class TTY(_FakeTTY):
        def __init__(self, encoding):
            self._encoding = encoding

        @property
        def encoding(self):
            return self._encoding

    monkeypatch.setattr("sys.stdout", TTY(stdout_encoding))
    assert terminal.prefers_ascii(TTY(stderr_encoding)) is expected


def test_terminal_dimensions_follow_the_target_stream(monkeypatch):
    import os

    class Terminal(io.StringIO):
        def fileno(self):
            return 42

    def get_size(fd):
        assert fd == 42
        return os.terminal_size((31, 7))

    stream = Terminal()
    monkeypatch.delenv("COLUMNS", raising=False)
    monkeypatch.delenv("LINES", raising=False)
    monkeypatch.setattr(os, "get_terminal_size", get_size)
    assert terminal.term_width(stream=stream) == 31
    assert terminal.term_height(stream=stream) == 7
    monkeypatch.setenv("COLUMNS", "55")
    assert terminal.term_width(stream=stream) == 55


class TestResolveAsciiOverride:
    """cli._resolve_ascii_override: SIFTD_ASCII env, then ui.ascii config."""

    def test_env_true_wins(self, monkeypatch):
        from siftd.cli import _resolve_ascii_override

        monkeypatch.setenv("SIFTD_ASCII", "1")
        assert _resolve_ascii_override() is True

    def test_env_false(self, monkeypatch):
        from siftd.cli import _resolve_ascii_override

        monkeypatch.setenv("SIFTD_ASCII", "0")
        assert _resolve_ascii_override() is False

    def test_env_unset_falls_back_to_config(self, monkeypatch):
        from siftd.cli import _resolve_ascii_override

        monkeypatch.delenv("SIFTD_ASCII", raising=False)
        monkeypatch.setattr("siftd.config.get_config", lambda key: "true" if key == "ui.ascii" else None)
        assert _resolve_ascii_override() is True

    def test_neither_set_is_none(self, monkeypatch):
        from siftd.cli import _resolve_ascii_override

        monkeypatch.delenv("SIFTD_ASCII", raising=False)
        monkeypatch.setattr("siftd.config.get_config", lambda key: None)
        assert _resolve_ascii_override() is None


class TestPrescanColorFlag:
    def test_space_separated(self):
        from siftd.cli import _prescan_color_flag

        assert _prescan_color_flag(["query", "--color", "always"]) == "always"

    def test_equals_form(self):
        from siftd.cli import _prescan_color_flag

        assert _prescan_color_flag(["--color=never", "query"]) == "never"
        assert _prescan_color_flag(["--color", "always", "--color=never", "--help"]) == "never"
        assert _prescan_color_flag(["--color=never", "search", "--", "--color=always"]) == "never"

    def test_absent_is_none(self):
        from siftd.cli import _prescan_color_flag

        assert _prescan_color_flag(["query", "-n", "5"]) is None
