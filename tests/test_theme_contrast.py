"""Contrast ratchet for the bath palettes — APCA Lc, not WCAG."""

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

BODY_BAR = 60.0
CHROME_BAR = 45.0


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
    if y_bg > y_txt:
        sapc = (y_bg**0.56 - y_txt**0.57) * 1.14
        out = 0.0 if sapc < 0.1 else sapc - 0.027
    else:
        sapc = (y_bg**0.65 - y_txt**0.62) * 1.14
        out = 0.0 if sapc > -0.1 else sapc + 0.027
    return abs(out * 100)


def _text_roles(theme) -> dict[str, tuple[str | None, float]]:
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
    return {n: (None if s is None else s.fg, bar) for n, (s, bar) in roles.items()}


@pytest.mark.parametrize(
    ("theme", "backgrounds"),
    [(SIFTD_NIGHT_THEME, NIGHT_BACKGROUNDS), (SIFTD_DAY_THEME, DAY_BACKGROUNDS)],
    ids=["night", "day"],
)
def test_every_text_role_clears_its_bar(theme, backgrounds):
    failures = []
    for name, (fg, bar) in _text_roles(theme).items():
        assert fg is not None, f"{name} has no foreground"
        for bg in backgrounds:
            lc = apca_lc(fg, bg)
            if lc < bar:
                failures.append(f"{name} {fg} on {bg}: Lc {lc:.1f} < {bar:.0f}")
    assert not failures, "APCA failures:\n  " + "\n  ".join(failures)


def test_the_palettes_cover_every_identity_role():
    import dataclasses

    non_text = {"accent", "surface", "series", "ores"}
    with use_theme(SIFTD_NIGHT_THEME):
        p = identity_palette()
    fields = {f.name for f in dataclasses.fields(p)} - non_text
    assert fields <= set(_text_roles(SIFTD_NIGHT_THEME)) | {"accent"}


def test_the_web_tokens_that_are_kept_verbatim_pass_on_their_own_page():
    assert apca_lc(WEB_TOKENS["ink"][1], "#0b1421") >= 60
    assert apca_lc(WEB_TOKENS["ink.mute"][1], "#0b1421") >= 60
    assert apca_lc(WEB_TOKENS["ink"][0], "#e3e5df") >= 60
    assert apca_lc(WEB_TOKENS["ink.mute"][0], "#e3e5df") >= 60
    assert apca_lc(WEB_TOKENS["ink.faint"][1], "#0b1421") < CHROME_BAR
    assert apca_lc(WEB_TOKENS["ink.faint"][0], "#e3e5df") < CHROME_BAR
