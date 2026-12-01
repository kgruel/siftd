"""Contrast ratchet for the bath palettes — APCA Lc, not WCAG.

**Method: APCA 0.0.98G-4g**, the algorithm the web side already proves its own
pairs with (``ui/tests/identity.test.ts``), so the two halves of one identity are
judged by one measure. It is also the right measure here: WCAG 2.x's ratio is
famously wrong about light-text-on-dark (it over-rates it), which is precisely
the Night case — a WCAG-green Night palette could still be a grey mush on
``#1e1e1e``. The implementation below is the published formula; it is ~20 lines,
which is why it is inline rather than a dependency.

**Bars** (the brief's): Lc >= 60 for body and secondary-weight text, Lc >= 45 for
the muted/faint chrome floor. **Backgrounds**: a theme cannot know the terminal's
background, so each palette is held against three plausible ones — Night against
``#000000`` / ``#1e1e1e`` / ``#0b1421`` (the web's own bath), Day against
``#ffffff`` / ``#f5f5f5`` / ``#e3e5df`` (the web's own page). Passing on all
three is the claim; a user on a mid-grey background is outside what any
foreground-only theme can promise.

This is the ratchet behind the DERIVED values in ``theme.py``: every tone that
moved off its web token moved because it failed here.
"""

import pytest
from painted import use_theme

from siftd.output.theme import (
    SIFTD_DAY_THEME,
    SIFTD_NIGHT_THEME,
    WEB_TOKENS,
    domain_styles,
    identity_palette,
    model_style,
)

NIGHT_BACKGROUNDS = ("#000000", "#1e1e1e", "#0b1421")
DAY_BACKGROUNDS = ("#ffffff", "#f5f5f5", "#e3e5df")

BODY_BAR = 60.0   # body, secondary, and any role carrying data text
CHROME_BAR = 45.0  # the muted floor and the faint tier below it


def _luminance(hex_color: str) -> float:
    """APCA's Y — sRGB components raised to 2.4 and weighted (no linearisation)."""
    h = hex_color.lstrip("#")
    r, g, b = (int(h[i : i + 2], 16) / 255 for i in (0, 2, 4))
    return 0.2126729 * r**2.4 + 0.7151522 * g**2.4 + 0.0721750 * b**2.4


def apca_lc(text: str, background: str) -> float:
    """APCA 0.0.98G-4g lightness contrast, as an absolute Lc value."""
    y_txt, y_bg = _luminance(text), _luminance(background)
    # Black soft-clamp: below the threshold, flare lifts the perceived level.
    if y_txt < 0.022:
        y_txt += (0.022 - y_txt) ** 1.414
    if y_bg < 0.022:
        y_bg += (0.022 - y_bg) ** 1.414
    if abs(y_bg - y_txt) < 0.0005:
        return 0.0
    if y_bg > y_txt:  # dark text on a light background
        sapc = (y_bg**0.56 - y_txt**0.57) * 1.14
        out = 0.0 if sapc < 0.1 else sapc - 0.027
    else:             # light text on a dark background
        sapc = (y_bg**0.65 - y_txt**0.62) * 1.14
        out = 0.0 if sapc > -0.1 else sapc + 0.027
    return abs(out * 100)


def _text_roles(theme) -> dict[str, tuple[str, float]]:
    """Every role that renders as TEXT, with the bar it must clear.

    Enumerated off the live palette rather than listed by hand where possible, so
    a role added to the palette has to be classified here before it can ship.
    """
    with use_theme(theme):
        p = identity_palette()
        ds = domain_styles()
        ores = {
            f"ore:{lab}": model_style(raw)
            for lab, raw in (
                ("anthropic", "claude-sonnet-4-5-20250929"),
                ("openai", "gpt-5"),
                ("google", "gemini-2.5-pro"),
                ("other", "some-local-model"),
            )
        }
    roles = {
        "text": (p.text, BODY_BAR),
        "secondary": (p.secondary, BODY_BAR),
        "literal": (p.literal, BODY_BAR),
        "literal_soft": (p.literal_soft, BODY_BAR),
        "metric": (p.metric, BODY_BAR),
        "metric_strong": (p.metric_strong, BODY_BAR),
        "kept": (p.kept, BODY_BAR),
        "marker": (p.marker, BODY_BAR),
        "success": (p.success, BODY_BAR),
        "warning": (p.warning, BODY_BAR),
        "error": (p.error, BODY_BAR),
        "live": (p.live, BODY_BAR),
        "muted": (p.muted, CHROME_BAR),
        "faint": (p.faint, CHROME_BAR),
        "thinking": (ds.thinking, CHROME_BAR),
        **{name: (style, BODY_BAR) for name, style in ores.items()},
    }
    return {n: (s.fg, bar) for n, (s, bar) in roles.items() if s is not None and s.fg}


@pytest.mark.parametrize(
    ("theme", "backgrounds"),
    [(SIFTD_NIGHT_THEME, NIGHT_BACKGROUNDS), (SIFTD_DAY_THEME, DAY_BACKGROUNDS)],
    ids=["night", "day"],
)
def test_every_text_role_clears_its_bar(theme, backgrounds):
    failures = []
    for name, (fg, bar) in _text_roles(theme).items():
        for bg in backgrounds:
            lc = apca_lc(fg, bg)
            if lc < bar:
                failures.append(f"{name} {fg} on {bg}: Lc {lc:.1f} < {bar:.0f}")
    assert not failures, "APCA failures:\n  " + "\n  ".join(failures)


def test_the_palettes_cover_every_identity_role():
    # The ratchet's own guard: _text_roles enumerates by hand, so a new palette
    # role could be added and never measured. Every field that holds a Style with
    # a foreground must be named above (or be a non-text role, listed here).
    import dataclasses

    non_text = {"accent", "surface", "series", "ores"}  # weight-only, or measured via model_style
    with use_theme(SIFTD_NIGHT_THEME):
        p = identity_palette()
    fields = {f.name for f in dataclasses.fields(p)} - non_text
    assert fields <= set(_text_roles(SIFTD_NIGHT_THEME)) | {"accent"}


def test_the_web_tokens_that_are_kept_verbatim_pass_on_their_own_page():
    # Sanity on the measure itself: the web's ink ladder is tuned to clear Lc 60
    # on its own page/bath, and our implementation should agree with that claim.
    assert apca_lc(WEB_TOKENS["ink"][1], "#0b1421") >= 60
    assert apca_lc(WEB_TOKENS["ink.mute"][1], "#0b1421") >= 60
    assert apca_lc(WEB_TOKENS["ink"][0], "#e3e5df") >= 60
    assert apca_lc(WEB_TOKENS["ink.mute"][0], "#e3e5df") >= 60
    # ...and that ink.faint is indeed not a text tone, which is why both bath
    # palettes derive their `faint` instead of copying it.
    assert apca_lc(WEB_TOKENS["ink.faint"][1], "#0b1421") < CHROME_BAR
    assert apca_lc(WEB_TOKENS["ink.faint"][0], "#e3e5df") < CHROME_BAR
