"""Terminal background detection — the ``ui.theme = "auto"`` input.

One question: is the terminal's background light or dark? Two answers, in order
of cost: the ``COLORFGBG`` environment variable (free, set by rxvt-likes and by
some shells' theme hooks), then an OSC 11 query written to ``/dev/tty``. Anything
else — no tty, a terminal that ignores the query, Windows, an exception — is
*undetermined*, and the caller falls back to Night.

The query is the interesting part. OSC 11 has no "unsupported" reply, so a
terminal that doesn't implement it simply says nothing and a naive reader waits
out its whole timeout on every single command. The fix is the standard one: write
OSC 11 immediately followed by DA1 (``CSI c``), which *every* terminal answers.
The DA1 reply is therefore a receipt that the terminal has finished processing
both — if it arrives with no OSC 11 reply before it, the terminal does not support
the query and we stop at once, having waited only one round-trip. A 100 ms ceiling
backstops the case where neither reply ever comes.

Gating lives here so there is one decision point, not two: detection runs only
when colour is enabled for stdout (``should_use_ansi`` — which is what honours
``--color`` and ``NO_COLOR``) *and* stdout is a real TTY. Nothing is cached across
processes: a terminal following the system appearance changes its background
underneath a long-running shell, and a cached answer would be wrong until logout.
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

# The hard ceiling on the whole exchange. A terminal that answers at all answers
# in a few ms over a local pty; 100 ms is the budget for an ssh round-trip, and
# the DA1 receipt means the common no-support case never approaches it.
QUERY_TIMEOUT_S = 0.100

# OSC 11 ("what is your background?") followed by DA1 ("who are you?"). The order
# is load-bearing: see the module docstring.
QUERY = "\x1b]11;?\x07\x1b[c"

# ``rgb:RRRR/GGGG/BBBB`` — xterm's answer, with 1-4 hex digits per component
# (4 is universal, but the spec allows fewer and some emulators send 2).
_OSC11_RE = re.compile(r"\x1b\]11;rgb:([0-9a-fA-F]{1,4})/([0-9a-fA-F]{1,4})/([0-9a-fA-F]{1,4})(?:\x07|\x1b\\)")
# DA1: ``CSI ? ... c``. Its arrival ends the read.
DA1_RE = re.compile(r"\x1b\[\?[0-9;]*c")

# COLORFGBG is "fg;bg" (or "fg;<cursor>;bg"). Its background field is an ANSI
# colour index; 7 (light grey) and 15 (white) are the two that mean "light".
_LIGHT_BG_INDICES = frozenset({"7", "15"})

# The lightness boundary, in OKLab L (not relative luminance: sRGB's Y puts mid
# grey at 0.22, so a 0.5 threshold there would call a #999 background "dark").
# OKLab L is perceptual and roughly uniform, so 0.5 sits where the eye does —
# around #5f5f5f, below which a terminal reads as a dark one.
LIGHT_THRESHOLD = 0.5


def parse_osc11(reply: str) -> str | None:
    """Extract ``#rrggbb`` from an OSC 11 reply, or ``None`` if there isn't one.

    Each component is scaled from its own width to 8 bits (xterm sends 16-bit
    ``rgb:eaea/f0f0/f6f6``; 2- and 4-digit forms both appear in the wild), which
    is why this takes the component's *high* bits rather than truncating.
    """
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
    """OKLab L (0 = black, 1 = white) for an ``#rrggbb`` colour."""
    h = hex_color.lstrip("#")
    srgb = [int(h[i : i + 2], 16) / 255 for i in (0, 2, 4)]
    r, g, b = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in srgb]
    l_ = (0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b) ** (1 / 3)
    m_ = (0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b) ** (1 / 3)
    s_ = (0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b) ** (1 / 3)
    return 0.2104542553 * l_ + 0.7936177850 * m_ - 0.0040720468 * s_


def classify(hex_color: str) -> Scheme:
    """Light or dark, by OKLab L against :data:`LIGHT_THRESHOLD`."""
    return "light" if oklab_lightness(hex_color) > LIGHT_THRESHOLD else "dark"


def scheme_from_env(env: Mapping[str, str]) -> Scheme | None:
    """``COLORFGBG``'s verdict, or ``None`` when it is absent or unreadable.

    The free answer, tried first. The variable's background field is the last
    one ("fg;bg", or "fg;cursor;bg"), an ANSI colour index.
    """
    raw = env.get("COLORFGBG", "")
    _, sep, background = raw.rpartition(";")
    index = background.strip()
    if not sep or not re.fullmatch(r"[0-9]{1,3}", index) or int(index) > 255:
        return None
    return "light" if index in _LIGHT_BG_INDICES else "dark"


def _is_foreground(fd: int) -> bool:
    """Whether this process owns the terminal (is its foreground process group).

    A background job (``siftd query &``) that touches the tty's attributes is
    stopped by SIGTTOU — the command would hang until ``fg``. Only the foreground
    job may ask the terminal anything.
    """
    try:
        return os.tcgetpgrp(fd) == os.getpgrp()
    except (AttributeError, OSError):  # process groups are POSIX-only
        return False


def _tty_query(request: str, timeout_s: float) -> str:
    """Write ``request`` to ``/dev/tty`` and read the reply until DA1 or timeout.

    Puts the tty in cbreak (no echo, no line buffering) for the exchange and
    restores the previous attributes in a ``finally`` — a process that died
    here with the terminal still raw would leave the user's shell unusable.
    Returns whatever was read; the caller decides what it means.
    """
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
                # DA1 is the receipt that both queries have been processed.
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
    """Detect the terminal background: ``"light"``, ``"dark"``, or ``None``.

    Pure but for the injected ``query`` (the only thing that touches a tty), so
    the whole decision table is testable without one. ``None`` is "undetermined"
    — not "dark": the caller owns the fallback, and conflating them would hide a
    broken detector behind a plausible answer.
    """
    environ = os.environ if env is None else env
    from_env = scheme_from_env(environ)
    if from_env is not None:
        return from_env
    reader = _tty_query if query is None else query
    try:
        reply = reader(QUERY, timeout_s)
    except Exception:
        # Every failure is the same failure: no tty (cron, a container without
        # one), no termios (Windows), a terminal that hung up mid-exchange.
        return None
    hex_color = parse_osc11(reply or "")
    return None if hex_color is None else classify(hex_color)


def auto_scheme() -> Scheme | None:
    """The gated entry point ``ui.theme = "auto"`` calls — ``None`` when skipped.

    Detection is a write to the user's terminal, so it happens only where output
    *is* a styled terminal: colour enabled (``should_use_ansi``, the
    one place ``--color`` and ``NO_COLOR`` are honoured) on stdout or stderr, and that stream a real TTY.
    A piped or ``--color never`` run detects nothing and costs nothing.

    ``SIFTD_DEBUG_THEME=1`` prints the verdict and the elapsed milliseconds to
    stderr — the only way to measure the cost in a real terminal, since the thing
    being measured is the terminal's own responsiveness and no pty harness can
    stand in for it.
    """
    from siftd.output.terminal import should_use_ansi

    # Either stream may be the painted one: since live chrome moved to stderr,
    # `siftd ingest > log` paints only stderr, and it should still match the
    # terminal it paints on.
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
