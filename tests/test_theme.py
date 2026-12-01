"""Tests for siftd.output.theme — the bath palettes (night/day) + domain styles.

These pin the load-bearing decisions so a future edit can't silently undo them:

* the identity's law in the bath themes — ONLY WHAT IS KEPT GLOWS: pyrite is
  spent on ``metric_strong`` and ``kept`` and nowhere else, which is why the
  inline ``metric`` is the secondary ink tone (audit P7: numbers stop glowing);
* moss is the ONE LIVING ACCENT: ``live`` (spinner/progress) and ``success``;
* an ORE NAMES A LAB, never chrome — ``model_style`` maps the same creator the
  web does, and the warm themes (which have no lab colours) collapse all four
  ores onto ``secondary``;
* ``accent`` is the STRUCTURE role and ``kept`` the "what you asked for" role —
  parting them is what lets the bath themes glow in one place without gilding
  every group label;
* the two-tier metric thread (inline vs headline) survives every transposition;
* the nord variant is a FULL swap (no tone from another theme leaks through).
"""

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

# --- The identity's tokens, as the terminal spends them ---------------------
INK_N, INK_D = WEB_TOKENS["ink"][1], WEB_TOKENS["ink"][0]
SOFT_N, SOFT_D = WEB_TOKENS["ink.soft"][1], WEB_TOKENS["ink.soft"][0]
MUTE_N, MUTE_D = WEB_TOKENS["ink.mute"][1], WEB_TOKENS["ink.mute"][0]
PYRITE_N, PYRITE_D = WEB_TOKENS["kept.ink"][1], WEB_TOKENS["kept.ink"][0]
MOSS_N, MOSS_D = WEB_TOKENS["moss"][1], WEB_TOKENS["moss"][0]

# Legacy obsidian tones (the warm theme, still selectable).
CREAM = "#e4d9bf"
TERRACOTTA = "#d69a58"
SECONDARY = "#a89a82"
WARM_MUTED = "#8f836a"

# Nord variant.
NORD_BODY = "#d8dee9"
NORD_LITERAL = "#d08770"
NORD_MARKER = "#8fbcbb"
NORD_SUCCESS = "#a3be8c"
NORD_ACCENT = "#81a1c1"


# --- The default identity: Night --------------------------------------------


def test_default_theme_is_night():
    # `siftd_theme` is what ~18 lazy importers bind, and it is also the fallback
    # whenever auto-detection says nothing.
    assert siftd_theme is SIFTD_NIGHT_THEME


def test_night_carries_the_web_ink():
    with use_theme(SIFTD_NIGHT_THEME):
        ds = domain_styles()
        p = current_palette()
    assert ds.assistant == Style(fg=INK_N)       # body — chalk on the bath
    assert ds.model == ds.summary == Style(fg=SOFT_N)
    assert p.muted == Style(fg=MUTE_N)


def test_day_carries_the_web_ink():
    with use_theme(SIFTD_DAY_THEME):
        ds = domain_styles()
        p = current_palette()
    assert ds.assistant == Style(fg=INK_D)       # body — Prussian slate, never black
    assert ds.model == ds.summary == Style(fg=SOFT_D)
    assert p.muted == Style(fg=MUTE_D)


# --- Only what is kept glows -------------------------------------------------


def test_only_kept_and_headline_totals_glow_pyrite():
    # The identity's central law, enforced as a COUNT: in each bath theme exactly
    # two roles carry pyrite. A future edit that gilds a third (tags, the model
    # column, a warning) fails here rather than at a design review.
    for theme, pyrite in ((SIFTD_NIGHT_THEME, PYRITE_N), (SIFTD_DAY_THEME, PYRITE_D)):
        with use_theme(theme):
            p = current_palette()
            ds = domain_styles()
            kept = kept_style()
        glowing = {
            name for name, style in (
                ("success", p.success), ("warning", p.warning), ("error", p.error),
                ("accent", p.accent), ("muted", p.muted), ("text", p.text),
                ("literal", p.literal), ("literal_soft", p.literal_soft),
                ("metric", p.metric), ("metric_strong", p.metric_strong),
                ("kept", p.kept), ("live", p.live), ("marker", p.marker),
                ("secondary", p.secondary), ("faint", p.faint),
                *((f"ore[{i}]", o) for i, o in enumerate(p.ores)),
            ) if style is not None and style.fg == pyrite
        }
        assert glowing == {"metric_strong", "kept"}
        assert ds.metric_strong == Style(fg=pyrite)
        assert kept == Style(fg=pyrite, bold=True)


def test_inline_metric_does_not_glow():
    # Audit P7: amber on every number meant a table of token counts glittered at
    # each cell. The inline thread is now the secondary ink tone — a number is not
    # automatically the point of its row — while the headline tier stays loud.
    for theme, soft in ((SIFTD_NIGHT_THEME, SOFT_N), (SIFTD_DAY_THEME, SOFT_D)):
        with use_theme(theme):
            ds = domain_styles()
        assert ds.metric == Style(fg=soft)
        assert ds.metric != ds.metric_strong


def test_metric_tiers_stay_distinct_in_every_theme():
    # The two-tier invariant must survive every transposition.
    for theme in (SIFTD_NIGHT_THEME, SIFTD_DAY_THEME, SIFTD_THEME, SIFTD_NORD_THEME):
        with use_theme(theme):
            ds = domain_styles()
        assert ds.metric != ds.metric_strong


def test_tags_and_agents_are_ink_and_weight_not_a_hue():
    # Ores and moss are reserved (a lab, and life); a tag is notable by WEIGHT.
    for theme, ink in ((SIFTD_NIGHT_THEME, INK_N), (SIFTD_DAY_THEME, INK_D)):
        with use_theme(theme):
            ds = domain_styles()
        assert ds.tag == ds.agent == Style(fg=ink, bold=True)


def test_warning_is_never_gold():
    # Gold would collide with pyrite and break "only kept glows": a warning is ink
    # + weight, and the ⚠ glyph carries the severity.
    for theme, ink, pyrite in (
        (SIFTD_NIGHT_THEME, INK_N, PYRITE_N), (SIFTD_DAY_THEME, INK_D, PYRITE_D)
    ):
        with use_theme(theme):
            p = current_palette()
        assert p.warning == Style(fg=ink, bold=True)
        assert p.warning.fg != pyrite


def test_error_keeps_a_red_distinct_from_the_clay_ore():
    # The one principled divergence from the web (which has no red for failure):
    # a terminal has no hatching or shape vocabulary, so the ✗ and the Error word
    # keep a red — but not a lab's clay, which would read as "anthropic".
    for theme in (SIFTD_NIGHT_THEME, SIFTD_DAY_THEME):
        with use_theme(theme):
            p = current_palette()
        assert p.error.fg is not None
        assert p.error.fg not in {o.fg for o in p.ores}


# --- Moss: the one living accent ---------------------------------------------


def test_live_chrome_and_success_are_moss():
    for theme, moss in ((SIFTD_NIGHT_THEME, MOSS_N), (SIFTD_DAY_THEME, MOSS_D)):
        with use_theme(theme):
            p = current_palette()
            assert live_style() == Style(fg=moss)
        assert p.success == Style(fg=moss)


def test_live_is_parted_from_accent_so_structure_never_moves():
    # The accent split: live chrome (motion) and kept (what you asked for) left
    # `accent` behind as the pure STRUCTURE role, so a group label, the wordmark
    # and a sub-command name stay weight-only in the bath themes.
    for theme, ink in ((SIFTD_NIGHT_THEME, INK_N), (SIFTD_DAY_THEME, INK_D)):
        with use_theme(theme):
            assert current_palette().accent == Style(bold=True)
            assert structure_style() == Style(fg=ink, bold=True)
            assert live_style() != current_palette().accent
            assert kept_style() != current_palette().accent


def test_the_warm_themes_keep_their_accent_for_kept_and_live():
    # Parting the roles must be a no-op for the themes that have no glow hue:
    # `kept` stays their structural accent, and `live` takes the tone their
    # progress bars already passed by hand, so both render as they did before.
    with use_theme(SIFTD_THEME):
        assert kept_style() == current_palette().accent == Style(bold=True)
        assert live_style() == domain_styles().metric == Style(fg="#a8884a")
    with use_theme(SIFTD_NORD_THEME):
        assert kept_style() == current_palette().accent == Style(fg=NORD_ACCENT, bold=True)
        assert live_style() == domain_styles().metric == Style(fg="#d0a85f")


# --- The ores: a lab, never chrome -------------------------------------------


def test_model_style_maps_a_lab_to_its_ore():
    # The web's mapping (anthropic→clay, openai→jade, google→lapis, else→slate),
    # read off the same parse_model_name creator, so a lab is one colour on both
    # surfaces. The values are the DERIVED terminal ores (see the palette), so this
    # asserts the mapping and ordering, not a literal token.
    with use_theme(SIFTD_NIGHT_THEME):
        ores = current_palette().ores
        assert model_style("claude-sonnet-4-5-20250929") == ores[0]
        assert model_style("gpt-5") == ores[1]
        assert model_style("gemini-2.5-pro") == ores[2]
        assert model_style("some-local-llama") == ores[3]
        assert model_style(None) == current_palette().secondary
    # Four distinct ores: a lab must be tellable from a lab.
    assert len({o.fg for o in ores}) == 4


def test_ores_are_never_used_for_chrome():
    # An ore means a lab, everywhere. No chrome role may carry one — otherwise a
    # spinner or a separator would claim a lab's colour.
    for theme in (SIFTD_NIGHT_THEME, SIFTD_DAY_THEME):
        with use_theme(theme):
            p = current_palette()
            chrome = (p.muted, p.accent, p.text, p.faint, p.live, p.kept,
                      p.metric, p.metric_strong, p.marker, p.secondary, p.success)
            ore_hexes = {o.fg for o in p.ores}
        assert not ({c.fg for c in chrome if c is not None} & ore_hexes)


def test_warm_themes_collapse_the_ores_onto_secondary():
    # Obsidian and nord have no lab colours: the model column keeps reading as
    # supporting detail, exactly as it did before ores existed.
    for theme in (SIFTD_THEME, SIFTD_NORD_THEME):
        with use_theme(theme):
            secondary = current_palette().secondary
            assert all(model_style(m) == secondary for m in
                       ("claude-sonnet-4-5-20250929", "gpt-5", "gemini-2.5-pro", "x"))


# --- Literals: two weights ---------------------------------------------------


def test_ids_are_ink_and_bold_code_recedes_to_soft():
    for theme, ink, soft in (
        (SIFTD_NIGHT_THEME, INK_N, SOFT_N), (SIFTD_DAY_THEME, INK_D, SOFT_D)
    ):
        with use_theme(theme):
            ds = domain_styles()
        assert ds.identifier == Style(fg=ink, bold=True)   # a copy-paste target
        assert ds.code == Style(fg=soft)                   # prose-adjacent, quieter
        assert ds.code != ds.assistant


def test_thinking_defaults_to_secondary_italic_brightens_when_shown():
    with use_theme(SIFTD_NIGHT_THEME):
        ds = domain_styles()
        muted = current_palette().muted
    assert ds.thinking == Style(fg=SOFT_N, italic=True)
    assert ds.thinking != muted.merge(Style(italic=True))


# --- The legacy warm themes (still selectable) -------------------------------


def test_obsidian_keeps_its_warm_identity():
    with use_theme(SIFTD_THEME):
        ds = domain_styles()
        p = current_palette()
    assert ds.assistant == Style(fg=CREAM)
    assert ds.code == ds.identifier.merge(Style(bold=False)) or ds.code == Style(fg=TERRACOTTA)
    assert ds.code == Style(fg=TERRACOTTA)
    assert ds.identifier == Style(fg=TERRACOTTA, bold=True)
    assert ds.metric == Style(fg="#a8884a")
    assert ds.metric_strong == Style(fg="#c9a84c")
    assert ds.model == ds.summary == Style(fg=SECONDARY)
    assert ds.tag == ds.agent == Style(fg="#5ba8a0")
    assert p.muted == Style(fg=WARM_MUTED)
    assert p.accent == Style(bold=True)
    assert p.success == Style(fg="#5ba8a0")
    assert p.warning == Style(fg="#d4a843")
    assert p.error == Style(fg="#c85050")


def test_nord_variant_swaps_the_whole_identity():
    with use_theme(SIFTD_NORD_THEME):
        ds = domain_styles()
    assert ds.assistant == Style(fg=NORD_BODY)
    assert ds.code == Style(fg=NORD_LITERAL)
    assert ds.identifier == Style(fg=NORD_LITERAL, bold=True)
    assert ds.tag == ds.agent == Style(fg=NORD_MARKER)
    assert ds.metric == Style(fg="#d0a85f")
    assert ds.metric_strong == Style(fg="#ebcb8b")
    assert ds.model == ds.summary == Style(fg="#9aa3b4")
    assert ds.faint == Style(fg="#434c5e")
    # And no tone from another theme leaks through.
    assert ds.assistant not in (Style(fg=CREAM), Style(fg=INK_N), Style(fg=INK_D))


def test_marker_is_its_own_role_not_success():
    # The load-bearing decision: tag/agent ride ``marker``, a categorical role
    # distinct from the ``success`` status role. They COINCIDE in obsidian by
    # design, but nord and the bath themes part them — so a success-hue edit can't
    # silently drag tags along.
    with use_theme(SIFTD_THEME):
        assert domain_styles().tag == current_palette().success  # designed coincidence
    with use_theme(SIFTD_NORD_THEME):
        assert domain_styles().tag == Style(fg=NORD_MARKER)
        assert current_palette().success == Style(fg=NORD_SUCCESS)
    with use_theme(SIFTD_NIGHT_THEME):
        assert domain_styles().tag != current_palette().success  # ink vs moss


def test_nord_accent_carries_frost_blue_bath_stays_weight_only():
    with use_theme(SIFTD_NORD_THEME):
        assert structure_style() == Style(fg=NORD_ACCENT, bold=True)
    with use_theme(SIFTD_NIGHT_THEME):
        assert structure_style() == Style(fg=INK_N, bold=True)


# --- Resolution --------------------------------------------------------------


def test_theme_for_name_resolves_every_variant():
    assert theme_for_name("night") is SIFTD_NIGHT_THEME
    assert theme_for_name("day") is SIFTD_DAY_THEME
    assert theme_for_name("obsidian") is SIFTD_THEME
    assert theme_for_name("nord") is SIFTD_NORD_THEME
    assert theme_for_name("NORD") is SIFTD_NORD_THEME        # case-insensitive
    assert theme_for_name(" day ") is SIFTD_DAY_THEME        # whitespace-tolerant


def test_siftd_stays_an_alias_for_obsidian():
    # Back-compat: `siftd` named the warm theme when it was the only identity. A
    # config file in the wild must keep resolving to the same palette.
    assert theme_for_name("siftd") is SIFTD_THEME


def test_unknown_and_unset_fall_back_to_night():
    assert theme_for_name(None) is SIFTD_NIGHT_THEME
    assert theme_for_name("dracula") is SIFTD_NIGHT_THEME    # doctor flags it
    # `auto` is NOT resolved by the pure lookup — detection belongs to
    # resolve_theme, so the lookup lands on the same Night fallback.
    assert theme_for_name("auto") is SIFTD_NIGHT_THEME


def test_resolve_theme_runs_detection_only_for_auto(monkeypatch):
    import siftd.output.terminal_bg as bg

    calls = []
    monkeypatch.setattr(bg, "auto_scheme", lambda: calls.append(1) or "light")
    assert resolve_theme("night") is SIFTD_NIGHT_THEME
    assert resolve_theme("obsidian") is SIFTD_THEME
    assert calls == []                                        # no tty touched
    assert resolve_theme("auto") is SIFTD_DAY_THEME
    assert resolve_theme(None) is SIFTD_DAY_THEME             # unset → auto
    assert len(calls) == 2


def test_resolve_theme_falls_back_to_night_when_undetermined(monkeypatch):
    import siftd.output.terminal_bg as bg

    monkeypatch.setattr(bg, "auto_scheme", lambda: None)
    assert resolve_theme("auto") is SIFTD_NIGHT_THEME


# --- Bare-palette guards ------------------------------------------------------


def test_domain_styles_falls_back_to_warm_on_bare_palette():
    # A bare painted palette (no identity roles) must not crash domain_styles() —
    # it falls back to the warm identity tones. Those aren't siftd identity, so
    # they don't follow a non-siftd swap; the universal roles still come off the
    # active palette.
    with use_palette(MONO_PALETTE):
        ds = domain_styles()
        assert kept_style() == Style(bold=True)       # the warm preset's roles
        assert live_style() == Style(fg="#a8884a")
        assert model_style("gpt-5") == Style(fg=SECONDARY)
    assert ds.code == Style(fg=TERRACOTTA)
    assert ds.tag == Style(fg="#5ba8a0")
    assert ds.tool_input == MONO_PALETTE.muted


def test_structure_style_safe_on_bare_palette():
    with use_palette(MONO_PALETTE):
        s = structure_style()
    assert s == Style(fg=CREAM).merge(MONO_PALETTE.accent)


def test_main_selects_theme_from_config(monkeypatch, capsys):
    # The integration glue: main() must wire ui.theme through resolve_theme into
    # use_theme. Override only the ui.theme config read and capture (then install)
    # the theme main() chooses.
    import painted

    import siftd.cli as cli
    import siftd.config as cfg

    captured = {}
    real_get_config = cfg.get_config
    monkeypatch.setattr(
        cfg, "get_config",
        lambda key: "nord" if key == "ui.theme" else real_get_config(key),
    )
    # Capture-only (don't install) so the process-wide theme doesn't leak into other
    # tests; the bare-palette guards keep the help render safe without it.
    monkeypatch.setattr(painted, "use_theme", lambda theme: captured.setdefault("theme", theme))

    cli.main([])  # no subcommand → prints help and returns; theme is selected first
    assert captured["theme"] is SIFTD_NORD_THEME
