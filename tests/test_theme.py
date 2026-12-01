"""Palette role invariants and the selectable Day, Night, Obsidian and Nord identities."""

from dataclasses import fields

import pytest
from painted import MONO_PALETTE, Style, current_palette, use_palette, use_theme

from siftd.output.theme import (
    SIFTD_DAY_THEME,
    SIFTD_NIGHT_THEME,
    SIFTD_NORD_THEME,
    SIFTD_THEME,
    WEB_TOKENS,
    domain_styles,
    kept_style,
    live_style,
    model_style,
    resolve_theme,
    siftd_theme,
    structure_style,
    theme_for_name,
)

MODELS = ("claude-sonnet-4-5-20250929", "gpt-5", "gemini-2.5-pro", "some-local-llama")


@pytest.mark.parametrize(("theme", "mode"), [(SIFTD_DAY_THEME, 0), (SIFTD_NIGHT_THEME, 1)], ids=["day", "night"])
def test_bath_role_contract(theme, mode):
    ink, soft, mute, pyrite, moss = (
        WEB_TOKENS[key][mode] for key in ("ink", "ink.soft", "ink.mute", "kept.ink", "moss")
    )
    with use_theme(theme):
        p, ds = current_palette(), domain_styles()
        assert ds.assistant == Style(fg=ink)
        assert ds.code == ds.model == ds.summary == ds.metric == Style(fg=soft)
        assert ds.tag == ds.agent == ds.identifier == p.warning == Style(fg=ink, bold=True)
        assert ds.thinking == Style(fg=soft, italic=True)
        assert p.muted == Style(fg=mute)
        assert p.accent == Style(bold=True)
        assert structure_style() == Style(fg=ink, bold=True)
        assert ds.metric_strong == Style(fg=pyrite)
        assert kept_style() == Style(fg=pyrite, bold=True)
        assert live_style() == p.success == Style(fg=moss)
        assert tuple(map(model_style, MODELS)) == p.ores
        assert model_style(None) == p.secondary

    # Enumerate roles so adding a slot cannot quietly gild more chrome or reuse
    # one of the lab hues. Categorical series colors aren't text/chrome roles.
    roles = {f.name: getattr(p, f.name) for f in fields(p)}
    assert {key for key, value in roles.items() if isinstance(value, Style) and value.fg == pyrite} == {
        "metric_strong", "kept",
    }
    ores = {ore.fg for ore in p.ores}
    assert len(ores) == 4 and ores.isdisjoint({pyrite, None})
    assert p.error.fg is not None
    assert ores.isdisjoint(value.fg for value in roles.values() if isinstance(value, Style))


@pytest.mark.parametrize(("theme", "body", "code", "soft", "marker", "live", "headline", "accent", "success"), [
    (SIFTD_THEME, "#e4d9bf", "#d69a58", "#a89a82", "#5ba8a0", "#a8884a", "#c9a84c", None, "#5ba8a0"),
    (SIFTD_NORD_THEME, "#d8dee9", "#d08770", "#9aa3b4", "#8fbcbb", "#d0a85f", "#ebcb8b", "#81a1c1", "#a3be8c"),
], ids=["obsidian", "nord"])
def test_legacy_theme_swaps_all_identity_roles(theme, body, code, soft, marker, live, headline, accent, success):
    with use_theme(theme):
        p, ds = current_palette(), domain_styles()
        assert ds.assistant == Style(fg=body)
        assert ds.code == Style(fg=code)
        assert ds.identifier == Style(fg=code, bold=True)
        assert ds.model == ds.summary == Style(fg=soft)
        assert ds.tag == ds.agent == Style(fg=marker)
        assert p.success == Style(fg=success)
        assert live_style() == ds.metric == Style(fg=live)
        assert ds.metric_strong == Style(fg=headline)
        assert kept_style() == p.accent == Style(fg=accent, bold=True)
        assert structure_style() == Style(fg=accent or body, bold=True)
        assert all(model_style(model) == p.secondary for model in MODELS)
        if theme is SIFTD_THEME:
            assert p.muted == Style(fg="#8f836a")
            assert p.warning == Style(fg="#d4a843")
            assert p.error == Style(fg="#c85050")
        else:
            assert ds.faint == Style(fg="#434c5e")


@pytest.mark.parametrize(("name", "theme"), [
    ("night", SIFTD_NIGHT_THEME), (" day ", SIFTD_DAY_THEME), ("NORD", SIFTD_NORD_THEME),
    ("obsidian", SIFTD_THEME), ("siftd", SIFTD_THEME),  # Legacy config alias.
    (None, SIFTD_NIGHT_THEME), ("dracula", SIFTD_NIGHT_THEME), ("auto", SIFTD_NIGHT_THEME),
])
def test_pure_theme_lookup(name, theme):
    assert theme_for_name(name) is theme


def test_auto_theme_uses_day_only_for_a_light_terminal(monkeypatch):
    from siftd.output import terminal_bg

    answers = iter(["light", "dark", None])
    monkeypatch.setattr(terminal_bg, "auto_scheme", lambda: next(answers))
    assert resolve_theme(None) is SIFTD_DAY_THEME
    assert resolve_theme("auto") is SIFTD_NIGHT_THEME
    assert resolve_theme("auto") is siftd_theme is SIFTD_NIGHT_THEME


def test_bare_palette_inherits_identity_but_keeps_its_universal_roles():
    with use_palette(MONO_PALETTE):
        ds = domain_styles()
        assert ds.code == Style(fg="#d69a58")
        assert ds.tag == Style(fg="#5ba8a0")
        assert ds.tool_input == MONO_PALETTE.muted
        assert kept_style() == Style(bold=True)
        assert live_style() == Style(fg="#a8884a")
        assert model_style("gpt-5") == Style(fg="#a89a82")
        assert structure_style() == Style(fg="#e4d9bf").merge(MONO_PALETTE.accent)
