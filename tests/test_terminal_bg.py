"""OSC 11 coverage at the parser, tty exchange, and real CLI help boundaries."""

import io
import itertools
from pathlib import Path
from types import SimpleNamespace

import pytest

from siftd.cli import main
from siftd.output import terminal_bg as bg
from siftd.output.theme import WEB_TOKENS

DA1 = "\x1b[?62;1;6;9;15;22c"
LIGHT = "\x1b]11;rgb:eaea/f0f0/f6f6\x07"
DARK = "\x1b]11;rgb:0b/14/21\x07"
REQUEST = b"\x1b]11;?\x07\x1b[c"


@pytest.mark.parametrize("terminator", ["\x07", "\x1b\\"])
def test_parse_osc11_supports_independent_component_widths(terminator):
    # The same intensities represented at each legal width (0, 2/3, 1 of full scale).
    for widths in itertools.product(range(1, 5), repeat=3):
        r, g, b = widths
        reply = f"noise\x1b]11;rgb:{'0' * r}/{'A' * g}/{'f' * b}{terminator}{DA1}"
        assert bg.parse_osc11(reply) == "#00aaff", widths
    assert bg.parse_osc11(LIGHT) == "#eaf0f6"


@pytest.mark.parametrize("reply", [
    "", DA1, "garbage", "\x1b]11;?\x07", "rgb:ff/ff/ff", "\x1b]10;rgb:ff/ff/ff\x07",
    "\x1b]11;rgb:ff/ff/ff", "\x1b]11;rgb:gg/ff/ff\x07", "\x1b]11;rgb:12345/f/f\x07",
])
def test_parse_osc11_rejects_a_non_reply(reply):
    assert bg.parse_osc11(reply) is None


@pytest.mark.parametrize(("expected", "colors"), [
    ("dark", ["#000000", "#1e1e1e", "#0b1421", "#282c34", "#002b36"]),
    ("light", ["#ffffff", "#f5f5f5", "#e3e5df", "#fdf6e3"]),
])
def test_classify_real_backgrounds(expected, colors):
    assert {color: bg.classify(color) for color in colors} == dict.fromkeys(colors, expected)


@pytest.mark.parametrize(("value", "expected"), [
    ("15;0", "dark"), ("0;15", "light"), ("0;7", "light"),
    ("15;default;0", "dark"), ("0;default;15", "light"), ("12;8", "dark"),
])
def test_valid_colorfgbg_never_queries_the_terminal(value, expected):
    def never(*_):
        pytest.fail("queried despite a usable COLORFGBG")

    assert bg.detect_scheme(env={"COLORFGBG": value}, query=never) == expected


@pytest.mark.parametrize("value", ["", "7", "   ", "0;default", "0;broken", "0;15;", "0;256"])
def test_invalid_colorfgbg_falls_through(value):
    def query(request, timeout):
        assert (request.encode(), timeout) == (REQUEST, 0.05)
        return LIGHT + DA1

    assert bg.detect_scheme(env={"COLORFGBG": value}, query=query, timeout_s=0.05) == "light"


@pytest.mark.parametrize(("stdout_tty", "stderr_tty", "no_color", "flags", "expected"), [
    (False, False, False, [], None),
    (False, False, False, ["--color=always"], None),
    (True, False, True, [], None),
    (True, False, False, ["--color", "always", "--color=never"], None),
    (True, False, True, ["--color", "always"], "light"),
    (False, True, False, [], "light"),
])
def test_help_queries_only_a_color_tty(
    terminal_streams, monkeypatch, capsys, stdout_tty, stderr_tty, no_color, flags, expected,
):
    terminal_streams(stdout=stdout_tty, stderr=stderr_tty)
    monkeypatch.delenv("COLORFGBG", raising=False)
    monkeypatch.delenv("NO_COLOR", raising=False)
    if no_color:
        monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setenv("SIFTD_DEBUG_THEME", "1")
    exchanges = []

    def query(request, timeout):
        exchanges.append((request.encode(), timeout))
        # A second invocation must detect an appearance change, not cache Day.
        return (LIGHT if len(exchanges) == 1 else DARK) + DA1

    monkeypatch.setattr(bg, "_tty_query", query)
    for count, scheme in enumerate(("light", "dark") if expected else (None,), 1):
        with pytest.raises(SystemExit) as exc:
            main([*flags, "--help"])
        assert exc.value.code == 0
        out, err = capsys.readouterr()
        assert "siftd" in out
        assert exchanges == [(REQUEST, pytest.approx(0.100))] * (count if scheme else 0)
        if scheme:
            assert f"theme detect -> {scheme}" in err and " ms)" in err
        else:
            assert err == ""
        ansi = "always" in flags or "--color=always" in flags
        assert ("\x1b[" in out) is (ansi and "--color=never" not in flags)
        if scheme and ansi:
            ink = WEB_TOKENS["ink"][scheme == "dark"].lstrip("#")
            rgb = ";".join(str(int(ink[i:i + 2], 16)) for i in (0, 2, 4))
            assert f"38;2;{rgb}" in out


def test_config_can_select_a_theme_without_probing(tmp_path, terminal_streams, monkeypatch, capsys):
    terminal_streams(stdout=True)
    config = Path(tmp_path, "_xdg_config", "siftd", "config.toml")
    config.parent.mkdir(parents=True)
    config.write_text('[ui]\ntheme = "nord"\n')
    monkeypatch.setattr(bg, "auto_scheme", lambda: pytest.fail("probed for a named theme"))
    with pytest.raises(SystemExit) as exc:
        main(["--color=always", "--help"])
    assert exc.value.code == 0
    assert "38;2;129;161;193" in capsys.readouterr().out  # Nord frost blue


@pytest.fixture
def fake_terminal(monkeypatch):
    """Simulate the tty file and POSIX calls without opening any real device."""
    select = pytest.importorskip("select")
    termios = pytest.importorskip("termios")
    tty = pytest.importorskip("tty")
    state = SimpleNamespace(foreground=True, chunks=[], calls=[], clock=0.0, read_delay=0.0)
    fd, saved = 42, ["original tty attributes"]

    class Terminal(io.BytesIO):
        def fileno(self):
            return fd

        def write(self, packet):
            state.calls.append(("write", packet))
            return super().write(packet)

    stream = Terminal()

    def open_tty(path, mode, *, buffering):
        assert (path, mode, buffering) == ("/dev/tty", "r+b", 0)
        return stream

    def read(_, size):
        chunk = state.chunks.pop(0)
        if isinstance(chunk, Exception):
            raise chunk
        assert len(chunk) <= size
        state.clock += state.read_delay
        return chunk

    def ready(fds, _, __, timeout):
        assert fds == [fd]
        assert timeout == pytest.approx(0.1)
        state.calls.append("select")
        return (fds if state.chunks else [], [], [])

    monkeypatch.setattr(bg, "open", open_tty, raising=False)
    monkeypatch.setattr(bg, "os", SimpleNamespace(
        tcgetpgrp=lambda fd: 1, getpgrp=lambda: 1 if state.foreground else 2, read=read,
    ))
    monkeypatch.setattr(bg, "time", SimpleNamespace(monotonic=lambda: state.clock))
    monkeypatch.setattr(select, "select", ready)
    monkeypatch.setattr(tty, "setcbreak", lambda *args: state.calls.append(("cbreak", *args)))
    monkeypatch.setattr(termios, "tcgetattr", lambda *_: saved)
    monkeypatch.setattr(termios, "tcsetattr", lambda *args: state.calls.append(("restore", *args)))
    state.cbreak = ("cbreak", fd, termios.TCSANOW)
    state.restore = ("restore", fd, termios.TCSANOW, saved)
    state.stream = stream
    return state


@pytest.mark.parametrize(("chunks", "read_delay", "expected", "reads"), [
    ([LIGHT.encode(), DA1.encode(), b"unread"], 0.0, "light", 2),
    ([DA1.encode(), b"unread"], 0.0, None, 1),  # No second read after the DA1 receipt.
    ([LIGHT.encode(), b"late"], 0.1, "light", 1),  # Overall deadline, even with data ready.
    ([], 0.0, None, 1),
    ([b""], 0.0, None, 1),
    ([OSError("hung up")], 0.0, None, 1),
])
def test_exchange_restores_termios_after_receipt_timeout_or_failure(fake_terminal, chunks, read_delay, expected, reads):
    fake_terminal.chunks = chunks.copy()
    fake_terminal.read_delay = read_delay
    assert bg.detect_scheme(env={}) == expected
    assert fake_terminal.calls == [
        fake_terminal.cbreak, ("write", REQUEST), *["select"] * reads, fake_terminal.restore,
    ]
    assert fake_terminal.stream.closed


def test_background_job_does_not_change_terminal_attributes_or_risk_sigttou(fake_terminal):
    fake_terminal.foreground = False
    assert bg.detect_scheme(env={}) is None
    assert fake_terminal.calls == []
    assert fake_terminal.stream.closed


@pytest.mark.parametrize("exc", [ImportError, RuntimeError])
def test_other_query_failures_are_also_undetermined(exc):
    def query(*_):
        raise exc

    assert bg.detect_scheme(env={}, query=query) is None


def test_module_imports_without_posix_process_groups(monkeypatch):
    import os
    import runpy

    monkeypatch.delattr(os, "tcgetpgrp", raising=False)
    monkeypatch.delattr(os, "getpgrp", raising=False)
    module = runpy.run_path(bg.__file__)
    assert not module["_is_foreground"](42)


def test_process_group_lookup_failure_is_not_foreground(monkeypatch):
    def unavailable(_):
        raise OSError("not a tty")

    monkeypatch.setattr(bg, "os", SimpleNamespace(tcgetpgrp=unavailable))
    assert not bg._is_foreground(42)
