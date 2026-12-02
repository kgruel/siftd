"""OSC 11 coverage at the parser, tty exchange, and real CLI help boundaries."""

import io
import itertools
import os
from types import SimpleNamespace

import pytest

from siftd.cli import main
from siftd.output import terminal_bg as bg

DA1 = "\x1b[?62;1;6;9;15;22c"
LIGHT = "\x1b]11;rgb:eaea/f0f0/f6f6\x07"
DARK = "\x1b]11;rgb:0b/14/21\x07"
REQUEST = b"\x1b]11;?\x07\x1b[c"


@pytest.mark.parametrize("terminator", ["\x07", "\x1b\\"])
def test_parse_osc11_supports_independent_component_widths(terminator):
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
    truecolor, terminal_streams, monkeypatch, capsys, fake_terminal,
    stdout_tty, stderr_tty, no_color, flags, expected,
):
    terminal_streams(stdout=stdout_tty, stderr=stderr_tty)
    monkeypatch.delenv("COLORFGBG", raising=False)
    monkeypatch.delenv("NO_COLOR", raising=False)
    if no_color:
        monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setenv("SIFTD_DEBUG_THEME", "1")

    for reply, scheme, ink in ((LIGHT, "light", "19;31;46"), (DARK, "dark", "234;240;246")):
        fake_terminal.chunks = [(reply + DA1).encode()]
        fake_terminal.writes.clear()
        with pytest.raises(SystemExit) as exc:
            main([*flags, "--help"])
        assert exc.value.code == 0
        out, err = capsys.readouterr()
        assert "Aggregate and query LLM conversation logs" in out
        assert fake_terminal.writes == ([REQUEST] if expected else [])
        if expected:
            assert f"theme detect -> {scheme}" in err and " ms)" in err
        else:
            assert err == ""
        ansi = "always" in flags or "--color=always" in flags
        assert ("\x1b[" in out) is (ansi and "--color=never" not in flags)
        if expected and ansi:
            assert f"38;2;{ink}m" in out


def test_config_can_select_a_theme_without_probing(
    truecolor, tmp_path, terminal_streams, monkeypatch, capsys, fake_terminal,
):
    terminal_streams(stdout=True)
    config = tmp_path / "_xdg_config" / "siftd" / "config.toml"
    config.parent.mkdir(parents=True)
    config.write_text('[ui]\ntheme = "nord"\n')
    monkeypatch.delenv("COLORFGBG", raising=False)
    fake_terminal.chunks = [(LIGHT + DA1).encode()]
    with pytest.raises(SystemExit) as exc:
        main(["--color=always", "--help"])
    assert exc.value.code == 0
    out, err = capsys.readouterr()
    assert "38;2;129;161;193m" in out
    assert err == "" and fake_terminal.writes == []


@pytest.fixture
def fake_terminal(monkeypatch):
    select = pytest.importorskip("select")
    termios = pytest.importorskip("termios")
    tty = pytest.importorskip("tty")
    saved = ["original tty attributes"]
    raw = ["noncanonical tty attributes"]
    state = SimpleNamespace(
        foreground=True, chunks=[], writes=[], streams=[], mode=saved.copy(),
        clock=0.0, read_delay=0.0, modes=[],
    )
    fd = 42

    class Terminal(io.BytesIO):
        def fileno(self):
            return fd

        def write(self, packet):
            assert state.mode == raw, "the reply would be line buffered"
            state.writes.append(packet)
            return super().write(packet)

    def open_tty(path, *args, **kwargs):
        assert path == "/dev/tty"
        stream = Terminal()
        state.streams.append(stream)
        return stream

    def read(descriptor, size):
        assert descriptor == fd
        chunk = state.chunks.pop(0)
        if isinstance(chunk, Exception):
            raise chunk
        assert len(chunk) <= size
        state.clock += state.read_delay
        return chunk

    def ready(fds, _, __, timeout):
        assert fd in fds
        assert 0 < timeout <= 0.1
        return ([fd] if state.chunks else [], [], [])

    def set_mode(descriptor, when, attrs):
        assert descriptor == fd
        state.modes.append(attrs.copy())
        assert state.foreground, "a background job would receive SIGTTOU"
        state.mode = attrs.copy()

    monkeypatch.setattr(bg, "open", open_tty, raising=False)
    monkeypatch.setattr(bg, "os", SimpleNamespace(
        tcgetpgrp=lambda fd: 1, getpgrp=lambda: 1 if state.foreground else 2, read=read,
        environ=os.environ,
    ))
    monkeypatch.setattr(bg, "time", SimpleNamespace(monotonic=lambda: state.clock))
    monkeypatch.setattr(select, "select", ready)
    monkeypatch.setattr(tty, "setcbreak", lambda fd, when: set_mode(fd, when, raw))
    monkeypatch.setattr(termios, "tcgetattr", lambda *_: state.mode.copy())
    monkeypatch.setattr(termios, "tcsetattr", set_mode)
    state.original_mode = saved
    return state


@pytest.mark.parametrize(("chunks", "read_delay", "expected", "unread"), [
    ([LIGHT.encode(), DA1.encode(), b"unread"], 0.0, "light", [b"unread"]),
    ([DA1.encode(), b"unread"], 0.0, None, [b"unread"]),
    ([LIGHT.encode(), b"late"], 0.1, "light", [b"late"]),
    ([], 0.0, None, []),
    ([b""], 0.0, None, []),
    ([OSError("hung up")], 0.0, None, []),
])
def test_exchange_restores_termios_after_receipt_timeout_or_failure(
    fake_terminal, chunks, read_delay, expected, unread,
):
    fake_terminal.chunks = chunks.copy()
    fake_terminal.read_delay = read_delay
    assert bg.detect_scheme(env={}) == expected
    assert fake_terminal.writes == [REQUEST]
    assert fake_terminal.chunks == unread
    assert fake_terminal.mode == fake_terminal.original_mode
    assert fake_terminal.streams and all(s.closed for s in fake_terminal.streams)


@pytest.mark.parametrize("process_group", ["background", "missing", "failed"])
def test_unknown_or_background_job_never_changes_terminal_mode(
    fake_terminal, monkeypatch, process_group,
):
    fake_terminal.foreground = False

    def unavailable(_):
        raise OSError("not a tty")

    if process_group == "missing":
        monkeypatch.delattr(bg.os, "tcgetpgrp")
    elif process_group == "failed":
        monkeypatch.setattr(bg.os, "tcgetpgrp", unavailable)
    assert bg.detect_scheme(env={}) is None
    assert fake_terminal.writes == fake_terminal.modes == []
    assert fake_terminal.mode == fake_terminal.original_mode
    assert all(s.closed for s in fake_terminal.streams)


def test_colorfgbg_is_available_without_posix_process_groups(monkeypatch):
    import runpy

    monkeypatch.delattr(os, "tcgetpgrp", raising=False)
    monkeypatch.delattr(os, "getpgrp", raising=False)
    detector = runpy.run_path(bg.__file__)
    assert detector["detect_scheme"](env={"COLORFGBG": "0;7"}) == "light"


@pytest.mark.parametrize("exc", [ImportError, RuntimeError])
def test_other_query_failures_are_also_undetermined(exc):
    def query(*_):
        raise exc

    assert bg.detect_scheme(env={}, query=query) is None
