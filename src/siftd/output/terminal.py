"""Terminal capabilities used by renderers and CLI stream policy."""

import os
import shutil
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


def supports_unicode() -> bool:
    """Whether stdout can encode the Unicode glyphs the painted UI draws.

    A terminal under a non-UTF-8 locale (e.g. ``LANG=C``) is a TTY but can't
    render box-drawing/check glyphs; callers route it to a plain ASCII path
    instead of crashing or garbling. Evaluated against the live ``sys.stdout``
    (not cached) so redirected/captured streams are respected.
    """
    enc = getattr(sys.stdout, "encoding", None) or "ascii"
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

    The single capability gate behind ASCII degradation: a non-TTY (a pipe) or a
    non-UTF-8 TTY (``LANG=C``) can't render — or shouldn't be sent — the painted
    Unicode set (severity marks, the ``─`` rules, box corners), so it gets the
    ``-``/``x``/``!`` forms instead. This is the ``not (isatty and
    supports_unicode())`` couplet the status, doctor, and table surfaces each
    used to compute by hand, named once. ``stream`` defaults to ``sys.stdout``.

    A process-wide override (``SIFTD_ASCII``/``ui.ascii``, set once at startup via
    :func:`set_ascii_override`) wins over detection either direction — forcing
    ASCII on a Unicode-capable TTY (a terminal whose font lacks the glyphs despite
    reporting UTF-8), or forcing Unicode when the locale heuristic would otherwise
    degrade.
    """
    if _ascii_override is not None:
        return _ascii_override
    out = stream if stream is not None else sys.stdout
    return not (out.isatty() and supports_unicode())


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


def term_width(fallback: int = 80) -> int:
    """Current terminal width in columns.

    The single terminal-width helper for the whole output layer (tables,
    search snippets, doctor progress). Uses ``shutil.get_terminal_size`` so the
    ``COLUMNS`` env var is honored — which lets callers and tests pin a width
    (e.g. eyeballing at ``COLUMNS=80``) and degenerate ptys fall back cleanly
    instead of reporting 0.
    """
    return shutil.get_terminal_size((fallback, 24)).columns


def term_height(fallback: int = 24) -> int:
    """Current terminal height in rows.

    The companion of :func:`term_width`, for live frames that must stay inside
    the viewport: the ephemeral in-place tier addresses its rows *relatively*,
    so a frame taller than the terminal scrolls its own top rows away and every
    later repaint lands off by the overflow. Callers derive a height budget from
    this and elide the remainder (``+k more``). ``LINES`` is honoured the same
    way ``COLUMNS`` is, so tests can pin a short terminal.
    """
    return shutil.get_terminal_size((80, fallback)).lines
