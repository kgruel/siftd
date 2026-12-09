"""Terminal capabilities used by renderers and CLI stream policy."""

import os
import sys
from typing import Literal, TextIO

ColorMode = Literal["always", "never"]
COLOR_MODES: dict[str, ColorMode] = {"always": "always", "never": "never"}

_color_override: ColorMode | None = None
_ascii_override: bool | None = None


def set_color_override(mode: str | None) -> None:
    global _color_override
    _color_override = COLOR_MODES.get(mode or "")


def set_ascii_override(value: bool | None) -> None:
    global _ascii_override
    _ascii_override = value


def supports_unicode(stream: TextIO | None = None) -> bool:
    out = stream if stream is not None else sys.stdout
    enc = getattr(out, "encoding", None) or "ascii"
    try:
        # The full glyph surface the painted UI draws: severity marks, the
        # progress bar fill, rounded box corners, separators, the search rank
        # rail (◆ top / │ mid / · tail) and context caret (▸), and the ``…``
        # truncation marker.
        "✓⚠ℹ✗─│█░╭╮╰╯↳·◆▸…".encode(enc)
    except (UnicodeEncodeError, LookupError):
        return False
    return True


def prefers_ascii(stream: "TextIO | None" = None) -> bool:
    if _ascii_override is not None:
        return _ascii_override
    out = stream if stream is not None else sys.stdout
    return not (out.isatty() and supports_unicode(out))


def ellipsis(stream: "TextIO | None" = None, *, as_ascii: bool | None = None) -> str:
    ascii_mode = prefers_ascii(stream) if as_ascii is None else as_ascii
    return "..." if ascii_mode else "…"


def should_use_ansi(stream: "TextIO | None" = None) -> bool:
    """Whether ``stream`` should receive ANSI colour/style escapes.

    Resolves ``--color`` override, ``stream.isatty()``, and ``NO_COLOR``
    (https://no-color.org) in one place: ``--color=always`` forces colour even
    under ``NO_COLOR``, ``--color=never`` suppresses it, and ``auto`` enables
    colour on an interactive TTY when ``NO_COLOR`` is unset or empty. Callers
    passing ``use_ansi=should_use_ansi(...)`` to painted's ``print_block`` should
    also pass ``no_color=not use_ansi`` so painted's writer does not re-read
    ``NO_COLOR`` and override ``--color=always``. ``stream`` defaults to
    ``sys.stdout``.
    """
    if _color_override == "always":
        return True
    if _color_override == "never":
        return False
    out = stream if stream is not None else sys.stdout
    isatty = hasattr(out, "isatty") and out.isatty()
    return isatty and not os.environ.get("NO_COLOR")


def _terminal_dimension(stream: TextIO | None, axis: int, name: str, fallback: int) -> int:
    try:
        override = int(os.environ.get(name, "0"))
    except ValueError:
        override = 0
    if override > 0:
        return override
    try:
        out = stream if stream is not None else sys.stdout
        return os.get_terminal_size(out.fileno())[axis] or fallback
    except (AttributeError, OSError, ValueError):
        return fallback


def term_width(fallback: int = 80, *, stream: TextIO | None = None) -> int:
    return _terminal_dimension(stream, 0, "COLUMNS", fallback)


def term_height(fallback: int = 24, *, stream: TextIO | None = None) -> int:
    return _terminal_dimension(stream, 1, "LINES", fallback)
