"""Terminal background detection — the ``ui.theme = "auto"`` input.

The OSC 11 query is followed by a DA1 query (which every terminal answers) so a
terminal without OSC 11 support is detected after one round-trip instead of a
full timeout.
"""

from __future__ import annotations

import os
import re
import sys
import time
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

Scheme = Literal["light", "dark"]

QUERY_TIMEOUT_S = 0.100

QUERY = "\x1b]11;?\x07\x1b[c"

# xterm's answer: 1-4 hex digits per component (4 is universal; some emulators send fewer).
_OSC11_RE = re.compile(r"\x1b\]11;rgb:([0-9a-fA-F]{1,4})/([0-9a-fA-F]{1,4})/([0-9a-fA-F]{1,4})(?:\x07|\x1b\\)")
DA1_RE = re.compile(r"\x1b\[\?[0-9;]*c")

# COLORFGBG background field is an ANSI colour index; 7 and 15 mean "light".
_LIGHT_BG_INDICES = frozenset({"7", "15"})

LIGHT_THRESHOLD = 0.5


def parse_osc11(reply: str) -> str | None:
    m = _OSC11_RE.search(reply)
    if not m:
        return None
    out = []
    for raw in m.groups():
        value = int(raw, 16)
        scale = (1 << (4 * len(raw))) - 1
        out.append(round(value * 255 / scale))
    return "#{:02x}{:02x}{:02x}".format(*out)


def oklab_lightness(hex_color: str) -> float:
    h = hex_color.lstrip("#")
    srgb = [int(h[i : i + 2], 16) / 255 for i in (0, 2, 4)]
    r, g, b = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in srgb]
    l_ = (0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b) ** (1 / 3)
    m_ = (0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b) ** (1 / 3)
    s_ = (0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b) ** (1 / 3)
    return 0.2104542553 * l_ + 0.7936177850 * m_ - 0.0040720468 * s_


def classify(hex_color: str) -> Scheme:
    return "light" if oklab_lightness(hex_color) > LIGHT_THRESHOLD else "dark"


def scheme_from_env(env: Mapping[str, str]) -> Scheme | None:
    """``COLORFGBG``'s verdict, or ``None`` when it is absent or unreadable.

    The background field is the last one ("fg;bg" or "fg;cursor;bg").
    """
    raw = env.get("COLORFGBG", "")
    _, sep, background = raw.rpartition(";")
    index = background.strip()
    if not sep or not re.fullmatch(r"[0-9]{1,3}", index) or int(index) > 255:
        return None
    return "light" if index in _LIGHT_BG_INDICES else "dark"


def _is_foreground(fd: int) -> bool:
    """Whether this process owns the terminal (is its foreground process group).

    A background job touching tty attributes gets SIGTTOU'd and hangs until
    ``fg``, so only the foreground job may query the terminal.
    """
    try:
        return os.tcgetpgrp(fd) == os.getpgrp()
    except (AttributeError, OSError):  # process groups are POSIX-only
        return False


def _tty_query(request: str, timeout_s: float) -> str:
    import select
    import termios
    import tty

    with open("/dev/tty", "r+b", buffering=0) as tty_io:
        fd = tty_io.fileno()
        if not _is_foreground(fd):
            return ""
        saved = termios.tcgetattr(fd)
        try:
            tty.setcbreak(fd, termios.TCSANOW)
            tty_io.write(request.encode("ascii"))
            deadline = time.monotonic() + timeout_s
            buf = ""
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return buf
                if not select.select([fd], [], [], remaining)[0]:
                    return buf
                chunk = os.read(fd, 64)
                if not chunk:
                    return buf
                buf += chunk.decode("ascii", "replace")
                if DA1_RE.search(buf):
                    return buf
        finally:
            termios.tcsetattr(fd, termios.TCSANOW, saved)


def detect_scheme(
    *,
    env: Mapping[str, str] | None = None,
    query: Callable[[str, float], str] | None = None,
    timeout_s: float = QUERY_TIMEOUT_S,
) -> Scheme | None:
    environ = os.environ if env is None else env
    from_env = scheme_from_env(environ)
    if from_env is not None:
        return from_env
    reader = _tty_query if query is None else query
    try:
        reply = reader(QUERY, timeout_s)
    except Exception:
        return None
    hex_color = parse_osc11(reply or "")
    return None if hex_color is None else classify(hex_color)


def auto_scheme() -> Scheme | None:
    from siftd.output.terminal import should_use_ansi

    if not any(
        hasattr(s, "isatty") and s.isatty() and should_use_ansi(s)
        for s in (sys.stdout, sys.stderr)
    ):
        return None
    started = time.monotonic()
    scheme = detect_scheme()
    if os.environ.get("SIFTD_DEBUG_THEME", "").strip() not in ("", "0", "false", "no"):
        elapsed_ms = (time.monotonic() - started) * 1000
        print(f"siftd: theme detect -> {scheme or 'undetermined'} ({elapsed_ms:.1f} ms)",
              file=sys.stderr)
    return scheme
