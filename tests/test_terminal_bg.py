"""Tests for ``ui.theme = auto``'s background detection.

Nothing here touches a real tty: the one impure part (``_tty_query``) is injected,
so the whole decision table — env short-circuit, OSC 11 reply, the DA1-only
"terminal doesn't support this" exit, timeouts, and every failure mode — is
exercised as a pure function. The gate (``auto_scheme``) is tested for the thing
that matters most: that a piped or ``NO_COLOR`` run never writes to a terminal.
"""

from __future__ import annotations

import io

import pytest

from siftd.output import terminal
from siftd.output.terminal_bg import (
    DA1_RE,
    QUERY,
    auto_scheme,
    classify,
    detect_scheme,
    parse_osc11,
    scheme_from_env,
)

DA1_REPLY = "\x1b[?62;1;6;9;15;22c"


def osc11(hex6: str, *, width: int = 4, terminator: str = "\x07") -> str:
    """An OSC 11 reply carrying ``hex6``, in the given component width."""
    h = hex6.lstrip("#")
    comps = []
    for i in (0, 2, 4):
        byte = int(h[i : i + 2], 16)
        # Replicate the byte up to `width` nibbles, the way xterm does.
        comps.append((f"{byte:02x}" * 2)[:width] if width != 2 else f"{byte:02x}")
    return f"\x1b]11;rgb:{comps[0]}/{comps[1]}/{comps[2]}{terminator}"


# --- Parsing -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        ("\x1b]11;rgb:0000/0000/0000\x07", "#000000"),
        ("\x1b]11;rgb:ffff/ffff/ffff\x07", "#ffffff"),
        ("\x1b]11;rgb:eaea/f0f0/f6f6\x07", "#eaf0f6"),
        ("\x1b]11;rgb:ea/f0/f6\x07", "#eaf0f6"),           # 2-digit form
        ("\x1b]11;rgb:e/f/f\x07", "#eeffff"),              # 1-digit form
        ("\x1b]11;rgb:1e1e/1e1e/1e1e\x1b\\", "#1e1e1e"),   # ST terminator
    ],
)
def test_parse_osc11_handles_every_component_width(reply, expected):
    assert parse_osc11(reply) == expected


@pytest.mark.parametrize("reply", [
    "", DA1_REPLY, "garbage", "\x1b]11;?\x07", "rgb:ff/ff/ff",
    "\x1b]10;rgb:ff/ff/ff\x07", "\x1b]11;rgb:ff/ff/ff",
])
def test_parse_osc11_rejects_a_non_reply(reply):
    assert parse_osc11(reply) is None


@pytest.mark.parametrize(
    ("color", "expected"),
    [
        ("#000000", "dark"), ("#1e1e1e", "dark"), ("#0b1421", "dark"),
        ("#ffffff", "light"), ("#f5f5f5", "light"), ("#e3e5df", "light"),
        ("#282c34", "dark"),   # One Dark
        ("#fdf6e3", "light"),  # Solarized Light
        ("#002b36", "dark"),   # Solarized Dark
    ],
)
def test_classify_puts_real_terminal_backgrounds_on_the_right_side(color, expected):
    assert classify(color) == expected


# --- COLORFGBG ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("15;0", "dark"),       # white on black
        ("0;15", "light"),      # black on white
        ("0;7", "light"),       # black on light grey
        ("15;default;0", "dark"),  # the three-field (cursor) form
        ("0;default;15", "light"),
        ("12;8", "dark"),
    ],
)
def test_colorfgbg_is_read_before_anything_is_written(value, expected):
    # The free answer wins: no query is issued at all when COLORFGBG is set.
    def never(*_args):
        raise AssertionError("queried the tty despite COLORFGBG")

    assert detect_scheme(env={"COLORFGBG": value}, query=never) == expected
    assert scheme_from_env({"COLORFGBG": value}) == expected


@pytest.mark.parametrize("value", ["", "7", "   ", "0;default", "0;broken", "0;15;"])
def test_an_unusable_colorfgbg_falls_through_to_the_query(value):
    assert scheme_from_env({"COLORFGBG": value}) is None
    assert detect_scheme(env={"COLORFGBG": value}, query=lambda *_: osc11("#ffffff")) == "light"


# --- The query ---------------------------------------------------------------


def test_osc11_reply_decides_light_or_dark():
    seen = []

    def query(request, timeout):
        seen.append((request, timeout))
        return osc11("#fafafa") + DA1_REPLY

    assert detect_scheme(env={}, query=query) == "light"
    assert seen == [(QUERY, pytest.approx(0.100))]
    assert detect_scheme(env={}, query=lambda *_: osc11("#0b1421") + DA1_REPLY) == "dark"


def test_the_query_pairs_osc11_with_da1():
    # The order is the whole mechanism: DA1 last, so its reply is the receipt that
    # the terminal has finished with the OSC 11 it either answered or ignored.
    assert QUERY.startswith("\x1b]11;?")
    assert QUERY.endswith("\x1b[c")
    assert DA1_RE.search(DA1_REPLY)


def test_da1_without_osc11_is_undetermined_and_costs_one_round_trip():
    # A terminal that doesn't implement OSC 11 says nothing about it; the DA1
    # receipt is what stops us from waiting out the ceiling on every command.
    calls = []

    def query(request, timeout):
        calls.append(timeout)
        return DA1_REPLY  # returns immediately — DA1 ended the read

    assert detect_scheme(env={}, query=query) is None
    assert len(calls) == 1


def test_a_timeout_is_undetermined_not_dark():
    # A silent terminal yields whatever was read (nothing) at the ceiling. The
    # caller's fallback is Night; the detector refuses to *claim* dark.
    assert detect_scheme(env={}, query=lambda *_: "") is None


def test_every_failure_mode_is_undetermined():
    for exc in (OSError("no /dev/tty"), ImportError("no termios"), RuntimeError("boom")):
        def raising(*_args, _exc=exc):
            raise _exc

        assert detect_scheme(env={}, query=raising) is None


def test_the_timeout_is_passed_through():
    seen = []
    detect_scheme(env={}, query=lambda _r, t: seen.append(t) or "", timeout_s=0.05)
    assert seen == [0.05]


# --- The gate ----------------------------------------------------------------


@pytest.fixture
def _no_color_override():
    yield
    terminal.set_color_override(None)


class _FakeTTY(io.StringIO):
    def isatty(self) -> bool:
        return True


def test_auto_scheme_skips_when_output_is_piped(monkeypatch):
    monkeypatch.setattr("sys.stdout", io.StringIO())  # not a tty
    monkeypatch.setattr(
        "siftd.output.terminal_bg.detect_scheme",
        lambda **_: pytest.fail("detected despite a piped stdout"),
    )
    assert auto_scheme() is None


def test_auto_scheme_skips_under_no_color(monkeypatch):
    monkeypatch.setattr("sys.stdout", _FakeTTY())
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setattr(
        "siftd.output.terminal_bg.detect_scheme",
        lambda **_: pytest.fail("detected despite NO_COLOR"),
    )
    assert auto_scheme() is None


def test_auto_scheme_skips_under_color_never(monkeypatch, _no_color_override):
    monkeypatch.setattr("sys.stdout", _FakeTTY())
    terminal.set_color_override("never")
    monkeypatch.setattr(
        "siftd.output.terminal_bg.detect_scheme",
        lambda **_: pytest.fail("detected despite --color never"),
    )
    assert auto_scheme() is None


def test_auto_scheme_skips_when_color_is_forced_but_stdout_is_not_a_tty(
    monkeypatch, _no_color_override
):
    # --color always on a pipe means "emit escapes", not "there is a terminal to
    # interrogate": the detection needs a tty, not a colour decision.
    monkeypatch.setattr("sys.stdout", io.StringIO())
    terminal.set_color_override("always")
    monkeypatch.setattr(
        "siftd.output.terminal_bg.detect_scheme",
        lambda **_: pytest.fail("detected without a tty"),
    )
    assert auto_scheme() is None


def test_auto_scheme_runs_on_a_colour_tty(monkeypatch):
    monkeypatch.setattr("sys.stdout", _FakeTTY())
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setattr("siftd.output.terminal_bg.detect_scheme", lambda **_: "light")
    assert auto_scheme() == "light"


def test_debug_env_reports_the_verdict_and_the_cost(monkeypatch, capsys):
    monkeypatch.setattr("sys.stdout", _FakeTTY())
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("SIFTD_DEBUG_THEME", "1")
    monkeypatch.setattr("siftd.output.terminal_bg.detect_scheme", lambda **_: "dark")
    assert auto_scheme() == "dark"
    assert "theme detect -> dark" in capsys.readouterr().err


def test_nothing_is_cached_across_calls(monkeypatch):
    # A terminal that follows the system appearance flips underneath a long shell;
    # a cached verdict would be wrong until logout. Two calls, two detections.
    monkeypatch.setattr("sys.stdout", _FakeTTY())
    monkeypatch.delenv("NO_COLOR", raising=False)
    answers = iter(["light", "dark"])
    monkeypatch.setattr("siftd.output.terminal_bg.detect_scheme", lambda **_: next(answers))
    assert auto_scheme() == "light"
    assert auto_scheme() == "dark"


def test_auto_scheme_runs_when_only_stderr_is_a_tty(monkeypatch):
    # `siftd ingest > log`: stdout is a file, the live chrome paints on stderr.
    monkeypatch.setattr("sys.stdout", io.StringIO())
    monkeypatch.setattr("sys.stderr", _FakeTTY())
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setattr("siftd.output.terminal_bg.detect_scheme", lambda **_: "light")
    assert auto_scheme() == "light"


def test_module_imports_without_posix_process_groups(monkeypatch):
    import os
    import runpy

    from siftd.output import terminal_bg

    monkeypatch.delattr(os, "tcgetpgrp", raising=False)
    monkeypatch.delattr(os, "getpgrp", raising=False)
    module = runpy.run_path(terminal_bg.__file__)
    assert module["_is_foreground"](3) is False


def test_a_background_job_never_touches_the_tty(monkeypatch):
    # SIGTTOU would stop `siftd query &` the moment it changed tty attributes.
    import os

    from siftd.output.terminal_bg import _is_foreground

    monkeypatch.setattr(os, "tcgetpgrp", lambda fd: 100, raising=False)
    monkeypatch.setattr(os, "getpgrp", lambda: 100, raising=False)
    assert _is_foreground(3)
    monkeypatch.setattr(os, "getpgrp", lambda: 200)
    assert not _is_foreground(3)

    def no_tty(fd):
        raise OSError("not a tty")

    monkeypatch.setattr(os, "tcgetpgrp", no_tty)
    assert not _is_foreground(3)
