"""Palette role invariants and the selectable Day, Night, Obsidian and Nord identities."""

from dataclasses import fields

import pytest
from painted import MONO_PALETTE, Style, current_palette, use_palette, use_theme

from siftd.output.theme import (
    SIFTD_DAY_THEME,
    SIFTD_NIGHT_THEME,
    SIFTD_NORD_THEME,
    SIFTD_THEME,
    domain_styles,
    kept_style,
    live_style,
    model_style,
    structure_style,
    theme_for_name,
)

MODELS = ("claude-sonnet-4-5-20250929", "gpt-5", "gemini-2.5-pro", "some-local-llama")


@pytest.mark.parametrize(("theme", "ink", "soft", "mute", "pyrite", "moss", "ores"), [
    (SIFTD_DAY_THEME, "#131f2e", "#3d4b5c", "#566270", "#7d5402", "#4a6718",
     ("#ab4631", "#1d716b", "#2658a8", "#5c6a78")),
    (SIFTD_NIGHT_THEME, "#eaf0f6", "#becde1", "#a8bbd3", "#f4be42", "#9edcae",
     ("#f3a28c", "#54c6bd", "#8ab9f0", "#a8b7c9")),
], ids=["day", "night"])
def test_bath_role_contract(theme, ink, soft, mute, pyrite, moss, ores):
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
        assert tuple(map(model_style, MODELS)) == tuple(Style(fg=ore) for ore in ores)
        assert model_style(None) == Style(fg=soft)

    roles = {f.name: getattr(p, f.name) for f in fields(p)}
    assert {key for key, value in roles.items() if isinstance(value, Style) and value.fg == pyrite} == {
        "metric_strong", "kept",
    }
    assert set(ores).isdisjoint(value.fg for value in roles.values() if isinstance(value, Style))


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
    ("obsidian", SIFTD_THEME), ("siftd", SIFTD_THEME),
    (None, SIFTD_NIGHT_THEME), ("dracula", SIFTD_NIGHT_THEME), ("auto", SIFTD_NIGHT_THEME),
])
def test_pure_theme_lookup(name, theme):
    assert theme_for_name(name) == theme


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
