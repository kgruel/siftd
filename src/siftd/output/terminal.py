"""Terminal capabilities used by renderers and CLI stream policy."""

import os
import sys
from typing import TextIO

# Process-wide overrides, set once at startup from --color / SIFTD_ASCII / ui.ascii.
_color_override: str | None = None  # "always" | "never" | None (auto-detect)
_ascii_override: bool | None = None  # True/False force, None auto-detect


def set_color_override(mode: str | None) -> None:
    """Force (or release) the colour decision — ``--color=always|never``.

    Anything other than ``"always"``/``"never"`` releases the override back to
    auto-detection in :func:`should_use_ansi`.
    """
    global _color_override
    _color_override = mode if mode in ("always", "never") else None


def set_ascii_override(value: bool | None) -> None:
    """Force (or release) the ASCII-glyph decision — ``SIFTD_ASCII``/``ui.ascii``.

    ``None`` releases the override back to auto-detection in :func:`prefers_ascii`.
    """
    global _ascii_override
    _ascii_override = value


def supports_unicode(stream: TextIO | None = None) -> bool:
    """Whether this stream can encode the terminal UI glyphs."""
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
    """Whether ``stream`` should get the plain ASCII glyph/rule forms.

    The explicit SIFTD_ASCII/ui.ascii choice wins; otherwise only a Unicode
    TTY gets terminal glyphs. ``stream`` defaults to ``sys.stdout``.
    """
    if _ascii_override is not None:
        return _ascii_override
    out = stream if stream is not None else sys.stdout
    return not (out.isatty() and supports_unicode(out))


def ellipsis(stream: "TextIO | None" = None, *, as_ascii: bool | None = None) -> str:
    """The truncation marker for ``stream``: ``…``, or ``...`` when it can't.

    Uses the same ASCII degradation gate as every other glyph (a non-UTF-8
    stream can't encode ``…``). File/machine surfaces (markdown export, HTML)
    keep their own literal ``...`` regardless — their text is a wire contract.
    ``as_ascii`` lets a caller that already resolved the gate skip recomputing it.
    """
    ascii_mode = prefers_ascii(stream) if as_ascii is None else as_ascii
    return "..." if ascii_mode else "…"


def should_use_ansi(stream: "TextIO | None" = None) -> bool:
    """Whether ``stream`` should receive ANSI colour/style escapes.

    painted's ``print_block`` defaults ``use_ansi`` to ``stream.isatty()`` and
    never consults ``NO_COLOR``; this honours the convention so every CLI surface
    strips colour when the user asks (https://no-color.org), not only when
    piped. A non-empty ``NO_COLOR`` (the widely-adopted reading) disables
    colour even on a TTY; otherwise an interactive TTY gets colour and a pipe
    does not. Callers pass the result as ``print_block(..., use_ansi=...)``.
    ``stream`` defaults to ``sys.stdout``.

    A ``--color=always|never`` override (:func:`set_color_override`) wins over
    both the TTY check and ``NO_COLOR``.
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
    """Columns of the painted stream, overridden by COLUMNS."""
    return _terminal_dimension(stream, 0, "COLUMNS", fallback)


def term_height(fallback: int = 24, *, stream: TextIO | None = None) -> int:
    """Rows of the painted stream, overridden by LINES."""
    return _terminal_dimension(stream, 1, "LINES", fallback)
