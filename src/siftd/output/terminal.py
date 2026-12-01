"""Terminal capabilities used by renderers and CLI stream policy."""

import os
import sys
from typing import TextIO

# Process-wide overrides, set once at startup (``cli.__init__.main``) from a
# ``--color`` flag / ``SIFTD_ASCII`` env / ``ui.ascii`` config — the two single
# capability decision points (``should_use_ansi``, ``prefers_ascii``) stay the
# only places that *compute* colour/glyph policy; an override just short-circuits
# the computation rather than adding a second code path at every call site.
_color_override: str | None = None  # "always" | "never" | None (auto-detect)
_ascii_override: bool | None = None  # True/False force, None auto-detect


def set_color_override(mode: str | None) -> None:
    """Force (or release) the colour decision — ``--color=always|never``.

    ``mode`` is ``"always"``/``"never"`` to force, anything else (including
    ``"auto"`` or ``None``) releases the override back to the TTY/``NO_COLOR``
    auto-detection in :func:`should_use_ansi`.
    """
    global _color_override
    _color_override = mode if mode in ("always", "never") else None


def set_ascii_override(value: bool | None) -> None:
    """Force (or release) the ASCII-glyph decision — ``SIFTD_ASCII``/``ui.ascii``.

    ``None`` releases the override back to the TTY/locale auto-detection in
    :func:`prefers_ascii`.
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

    One marker for the terminal. The tables ellipsize with painted's ``…``, the
    search snippets chose per call site, and ``truncate_text`` appended ``...``
    unconditionally — so a single screen could show a value cut three characters
    wide and another cut one. The ASCII form is not a style choice but the same
    degradation gate every glyph takes: a non-UTF-8 stream cannot encode ``…``.

    File/machine surfaces (markdown export, HTML) keep their own literal ``...``:
    they are not rendering to this terminal, and their text is a contract.

    ``as_ascii`` overrides the gate for a renderer that already resolved it for
    the stream it is drawing to, so the decision is still made once per render.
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

    A process-wide override (``--color=always|never``, set once at startup via
    :func:`set_color_override`) wins over both the TTY check and ``NO_COLOR`` —
    an explicit flag is the clearer signal of intent.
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
