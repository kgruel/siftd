"""Visual language — domain styles composed from painted primitives.

Defines the Theme (palette + borders) and domain-specific styles
that map semantic roles onto painted Style objects. The domain styles
derive from the ambient palette so they adapt when the palette changes.

Four palettes ship: ``night`` and ``day`` carry the Sieve web identity's tokens
(see ``WEB_TOKENS``) into the terminal and are what ``auto`` picks between;
``obsidian`` is the legacy warm theme and ``nord`` its cool transposition.
All four are foreground-only — the terminal owns its background.

Usage:
    from siftd.output.theme import siftd_theme, domain_styles

    with use_theme(siftd_theme):
        s = domain_styles()
        # s.identifier, s.temporal, s.prompt, s.thinking, ...
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from painted import LIGHT, Palette, Style, Theme, current_palette

if TYPE_CHECKING:
    from painted import Fidelity


@dataclass(frozen=True)
class DomainStyles:
    """Siftd semantic styles — the full visual vocabulary.

    Organized by attention hierarchy:
        High:   identifier, prompt, tag
        Medium: workspace, model, assistant
        Low:    temporal, metric, adapter, summary
        Accent: tool_name, agent
        Dim:    thinking, tool_input, tool_result
        Error:  tool_error
    """

    # --- Identifiers & labels ---
    identifier: Style    # session/conversation IDs — actionable, copy-paste target
    tag: Style           # user-applied tags — notable but not loud

    # --- Narrative roles ---
    prompt: Style        # user prompt label + text
    assistant: Style     # assistant response text
    thinking: Style      # model thinking/reasoning — depth-gated prominence
    code: Style          # inline/fenced code in narrative bodies — readable, not
                         # dimmed (the web keeps code at full fg + a bg chip; the
                         # terminal can't chip, so it recedes by weight, not by
                         # going unreadable). Distinct from tool_input (tool I/O).

    # --- Tool rendering ---
    tool_name: Style     # tool call header (shell.execute, file.read, etc.)
    tool_input: Style    # tool input content (commands, paths, patterns)
    tool_result: Style   # tool output/result content
    tool_error: Style    # error status/output

    # --- Table / list data ---
    temporal: Style      # timestamps, "ago" values — recedes
    metric: Style        # tokens, cost, counts — a quiet inline thread. In the bath
                         # themes it is the secondary text tone, NOT a hue: a number
                         # is not automatically the point of its row (audit P7).
    metric_strong: Style # headline totals — the loud tier (pyrite in the bath themes)
    workspace: Style     # project context — moderate prominence
    model: Style         # AI model name — informational
    adapter: Style       # source tool adapter — supporting detail
    agent: Style         # child agent count — notable when present

    # --- Structural ---
    label: Style         # section headers, field labels
    summary: Style       # summary hints, overflow indicators
    separator: Style     # visual dividers
    faint: Style         # tertiary chrome BELOW the muted floor — help defaults
                         # ((default 10)), example comments, the breadcrumb chevron
                         # and the version dash. A second, dimmer grey that buys the
                         # help surface the design concept's tonal depth (muted for
                         # connective tissue, faint for the things that recede
                         # further). Deliberately recessive: on a near-black
                         # terminal it sits close to the substrate (the point — it's
                         # tertiary), which is why muted, not this, stays the floor
                         # for anything that must stay legible.


# --- Identity roles ---------------------------------------------------------
# painted's Palette names five UNIVERSAL semantic roles (success/warning/error/
# accent/muted) plus the text/surface substrate. siftd's identity needs a handful
# that vocabulary can't name. They extend the Palette by SUBCLASSING it, so they
# ride the SAME ambient channel: ``use_theme`` installs the whole SiftdPalette
# into painted's palette contextvar, ``current_palette()`` returns it, and
# ``domain_styles()`` reads the roles off it — one value, one setter, swapped as a
# unit. (Cream isn't a new role: the body foreground is what painted already names
# ``text``.) Naming is by MEANING, not hue, so a variant in another key — nord, or
# a future mono — assigns its own values to the same roles; "terracotta"/"amber"/
# "teal" would have been lies the moment the warm theme stopped being the only one.

# Warm body foreground — the palette's ``text`` substrate. Kept as a named constant
# because it is also the defensive fallback when a bare (non-identity) painted
# palette is active and ``text`` is unset.
_CREAM = "#e4d9bf"

# --- The web identity's tokens ----------------------------------------------
# Copied from ``ui/app.tamber`` (the Sieve web UI's ``theme`` block), the single
# source of the shared identity: Day is poured concrete with Prussian-slate ink,
# Night the same print in a cyanotype bath with chalk ink; only what is KEPT glows
# (pyrite), moss is the one living accent, and each model lab has an ore that is
# never chrome. A canvas cannot read a CSS token, so the web mirrors this table in
# ``lib/field/palette.ts`` / ``lib/plates/palette.ts`` and holds them equal by test;
# this is the terminal's third mirror, held equal the same way
# (``tests/test_theme_tokens.py`` parses ``ui/app.tamber`` when that tree is present).
#
# Only the tokens the terminal can USE are copied: the terminal owns its own
# background, so page/raised/sunk/line/shadow/key/slab have no terminal meaning.
WEB_TOKENS: dict[str, tuple[str, str]] = {
    # token: (Day, Night)
    "ink": ("#131f2e", "#eaf0f6"),
    "ink.soft": ("#3d4b5c", "#becde1"),
    "ink.mute": ("#566270", "#a8bbd3"),
    "ink.faint": ("#8b949e", "#415978"),   # hairlines and marks, never text
    "kept": ("#ad7408", "#f4be42"),
    "kept.ink": ("#7d5402", "#f4be42"),     # small-text pyrite — the terminal's only one
    "moss": ("#4a6718", "#9edcae"),
    "line.strong": ("#131f2e", "#406291"),
    "ore.clay": ("#bc533b", "#e6836b"),     # anthropic
    "ore.jade": ("#1d716b", "#54c6bd"),     # openai
    "ore.lapis": ("#2658a8", "#61a2ea"),    # google
    "ore.slate": ("#6f7e8d", "#77889b"),    # anything else
}


def _tok(name: str, mode: int) -> str:
    """A web token's hex — ``mode`` 0 = Day, 1 = Night. Reads WEB_TOKENS."""
    return WEB_TOKENS[name][mode]


# Lab -> ore index. The web's mapping (``ui/lib/plates/card.ts``), re-expressed
# over ``model_names.parse_model_name()``'s ``creator`` so the terminal and the web
# colour a lab the same way from the same raw model id.
_ORE_ORDER: tuple[str, ...] = ("clay", "jade", "lapis", "slate")
_LAB_ORE: dict[str, int] = {"anthropic": 0, "openai": 1, "google": 2}


@dataclass(frozen=True)
class SiftdPalette(Palette):
    """painted's Palette carrying siftd's identity — defaulted to legacy obsidian.

    Re-declares painted's five universal roles with the warm obsidian values and
    adds the identity roles that vocabulary can't name, so a default-constructed
    ``SiftdPalette()`` IS the legacy warm theme and each preset below overrides the
    fields. ``domain_styles()`` maps these roles onto the domain vocabulary.
    Frozen, like the base — a swap installs a whole new value, never mutates one.
    (Re-declaring the base roles also keeps each one a field the subclass owns, so
    the presets can set them by keyword. The hexes render truecolor and downsample
    on lesser terminals.)

    Every preset is FOREGROUND-ONLY: the terminal owns its background, and a theme
    that painted one would fight the user's own. ``night``/``day`` carry the web
    identity's ink; obsidian and nord assume a dark background (obsidian's bright
    amber in particular loses contrast on a light one) — which is why the shipped
    default is ``auto``, not obsidian.
    """

    # --- painted's universal roles, defaulted to the warm-obsidian values ---
    success: Style = field(default_factory=lambda: Style(fg="#5ba8a0"))   # teal
    warning: Style = field(default_factory=lambda: Style(fg="#d4a843"))   # gold
    error: Style = field(default_factory=lambda: Style(fg="#c85050"))     # soft red
    # accent is the STRUCTURE role — group labels, the wordmark, sub-command names
    # (see structure_style). It carries no hue in obsidian (the one cool note, a
    # blue, read as an intruder in an otherwise-warm identity), so structure pops by
    # WEIGHT. It is deliberately NOT the "what you asked for" role: that is `kept`.
    accent: Style = field(default_factory=lambda: Style(bold=True))
    # The dim chrome floor — timestamps, tool-status, arrows, separators. Warm
    # grey-gold; single point of control (every muted consumer lifts at once).
    muted: Style = field(default_factory=lambda: Style(fg="#8f836a"))
    # The body substrate — default fg for every role-less cell (search snippets,
    # plain table cells, tool output), layered UNDER each cell's explicit style.
    text: Style | None = field(default_factory=lambda: Style(fg=_CREAM))
    # Categorical ramp in the identity hues (error/warning/success + bright amber);
    # unused today but kept blue-free so a future chart inherits the warm identity.
    series: tuple[Style, ...] = field(
        default_factory=lambda: (
            Style(fg="#c85050"),
            Style(fg="#d4a843"),
            Style(fg="#5ba8a0"),
            Style(fg="#c9a84c"),
        )
    )

    # --- the siftd-identity roles painted's vocabulary can't name ---
    # The warm literal hue — code + copy-paste identifiers, distinct from prose.
    # (accent is hue-less, so the literal hue can't ride it; it is a role of its own.)
    literal: Style = field(default_factory=lambda: Style(fg="#d69a58"))
    # The amber "sifting for gold" metric thread at two weights: inline (quiet) and
    # headline (loud). Distinct from `warning` (a status colour, a different gold).
    metric: Style = field(default_factory=lambda: Style(fg="#a8884a"))
    metric_strong: Style = field(default_factory=lambda: Style(fg="#c9a84c"))
    # The marker hue — tags and agent badges. A CATEGORICAL accent, not a status
    # signal; equals `success` in the warm theme by designed coincidence, but it is
    # its own role so a variant can part them (nord does: Frost teal vs Aurora green)
    # without one swap dragging the other.
    marker: Style = field(default_factory=lambda: Style(fg="#5ba8a0"))
    # The third text weight, between `text` and the `muted` floor — field labels,
    # model names, summary hints recede to it.
    secondary: Style = field(default_factory=lambda: Style(fg="#a89a82"))
    # Tertiary chrome BELOW the muted floor — help defaults, example comments, the
    # breadcrumb chevron, the version dash. Deliberately sub-floor (see DomainStyles).
    faint: Style = field(default_factory=lambda: Style(fg="#56564e"))
    # The quieter literal weight — code bodies, as against `literal`'s copy-paste
    # identifiers. Two weights of one idea, like metric/metric_strong: in the bath
    # themes an id is ink+bold and code recedes to ink.soft; in the warm themes both
    # carry the one literal hue, so this equals `literal` there.
    literal_soft: Style = field(default_factory=lambda: Style(fg="#d69a58"))
    # KEPT — "what you asked for": the search match highlight, the top hit's rail,
    # the query echo, a selected row. The bath themes make this the one thing that
    # GLOWS (pyrite); obsidian/nord keep their structural accent here, so parting
    # `accent` into structure-vs-kept is a no-op for them.
    kept: Style = field(default_factory=lambda: Style(bold=True))
    # LIVE chrome — spinners, the progress fill, the shimmer window: motion, not
    # meaning. Parted from `accent` so a theme can say "this is alive" (moss, in the
    # bath themes) without recolouring structure, and so a glow stays reserved for
    # what is kept. Never an ore: a lab's colour means a lab, everywhere. Obsidian
    # keeps the tone its progress bars already used (the inline metric amber), so
    # the role names what it was already doing.
    live: Style = field(default_factory=lambda: Style(fg="#a8884a"))
    # The ORES, in `_ORE_ORDER` (clay, jade, lapis, slate) — a model's lab, the one
    # categorical hue family in the vocabulary. Never chrome. The warm themes have
    # no lab colours, so they set all four to their `secondary` and a model name
    # keeps reading as supporting detail.
    ores: tuple[Style, Style, Style, Style] = field(
        default_factory=lambda: (
            Style(fg="#a89a82"), Style(fg="#a89a82"),
            Style(fg="#a89a82"), Style(fg="#a89a82"),
        )
    )


# The warm-obsidian identity is the default-constructed palette (one home for the
# warm values: the field defaults above).
SIFTD_PALETTE = SiftdPalette()

# --- The bath themes --------------------------------------------------------
# Night and Day are the terminal's half of the Sieve identity: the SAME tokens as
# the web (WEB_TOKENS above), mapped onto the roles this vocabulary already has.
# Four decisions carry the identity across the medium gap:
#
#   * ONLY WHAT IS KEPT GLOWS. Pyrite is spent on exactly two roles —
#     `metric_strong` (a headline total) and `kept` (the match highlight, the top
#     hit, the query echo). The inline `metric` is the secondary ink tone, so a
#     table of token counts no longer glitters at every number (audit P7).
#   * MOSS IS THE ONE LIVING ACCENT, so it takes the two living things: `live`
#     (spinner / progress fill / shimmer) and `success` — a ✓ is the quiet,
#     living all-clear, and routing it to moss keeps gold meaning "kept" alone.
#   * ORES NAME A LAB, never chrome. They colour the model column and the Model
#     field, and nothing else (see `model_style`).
#   * NOTHING ELSE IS A HUE. Tags, agent badges and identifiers are ink + weight;
#     a warning is ink + weight behind its ⚠ (gold would collide with pyrite).
#     The single principled divergence from the web, which has no red for failure:
#     `error` keeps a red, because a terminal has no hatching or shape vocabulary
#     to carry failure instead — and it is spent only on the ✗ glyph and the Error
#     word/status line.
#
# DERIVED VALUES. The web's tokens are tuned against its own page (#e3e5df) and
# bath (#0b1421); a terminal background is whatever the user chose. A few tones per
# mode are therefore adjusted (hue kept, lightness moved) so every text role clears
# APCA Lc 60 (body/secondary) or Lc 45 (muted/faint) on #000000/#1e1e1e/#0b1421
# (Night) and #ffffff/#f5f5f5/#e3e5df (Day) — see tests/test_theme_contrast.py,
# which is the ratchet. Each derived value is marked DERIVED with its reason.

SIFTD_NIGHT_PALETTE = SiftdPalette(
    success=Style(fg=_tok("moss", 1)),             # moss — the living all-clear
    warning=Style(fg=_tok("ink", 1), bold=True),   # ink + weight; the ⚠ carries it
    # DERIVED: a red at all is the terminal divergence, and ore.clay (Lc 48 on
    # #1e1e1e) is both too dim for a status word and a lab's colour. A rose red,
    # lifted to Lc 61, says failure without borrowing anthropic's ore.
    error=Style(fg="#ff9a9a"),
    accent=Style(bold=True),                       # structure pops by weight
    muted=Style(fg=_tok("ink.mute", 1)),
    text=Style(fg=_tok("ink", 1)),
    # The categorical ramp is the ore family (see the derived ores below).
    series=(
        Style(fg="#f3a28c"), Style(fg=_tok("ore.jade", 1)),
        Style(fg="#8ab9f0"), Style(fg="#a8b7c9"),
    ),
    literal=Style(fg=_tok("ink", 1)),              # an id is ink; domain adds weight
    literal_soft=Style(fg=_tok("ink.soft", 1)),    # code recedes by tone, not dimming
    metric=Style(fg=_tok("ink.soft", 1)),          # P7: a number is not a highlight
    metric_strong=Style(fg=_tok("kept.ink", 1)),   # pyrite — a headline total
    kept=Style(fg=_tok("kept.ink", 1), bold=True),  # pyrite — what you asked for
    live=Style(fg=_tok("moss", 1)),                # moss — the one living accent
    marker=Style(fg=_tok("ink", 1), bold=True),    # tags/agents: ink + weight
    secondary=Style(fg=_tok("ink.soft", 1)),
    # DERIVED: ink.faint is a hairline tone on the web and never text (Lc 15 here).
    # Lifted toward ink.mute to Lc 47 — still clearly sub-floor, still legible.
    faint=Style(fg="#8c9eb4"),
    # DERIVED ores: jade already clears Lc 60 on a near-black terminal and is kept
    # verbatim; clay (48), lapis (48) and slate (36) are tuned for the web's own
    # bath and are lifted at constant hue to Lc 61.
    ores=(
        Style(fg="#f3a28c"),                       # clay  ← #e6836b, anthropic
        Style(fg=_tok("ore.jade", 1)),             # jade  (verbatim), openai
        Style(fg="#8ab9f0"),                       # lapis ← #61a2ea, google
        Style(fg="#a8b7c9"),                       # slate ← #77889b, anything else
    ),
)

SIFTD_DAY_PALETTE = SiftdPalette(
    success=Style(fg=_tok("moss", 0)),
    warning=Style(fg=_tok("ink", 0), bold=True),
    # DERIVED: a deepened clay-red (Lc 66 on #e3e5df) — far enough from the
    # anthropic ore to never be read as a lab.
    error=Style(fg="#9e3c27"),
    accent=Style(bold=True),
    muted=Style(fg=_tok("ink.mute", 0)),
    text=Style(fg=_tok("ink", 0)),
    series=(
        Style(fg="#ab4631"), Style(fg=_tok("ore.jade", 0)),
        Style(fg=_tok("ore.lapis", 0)), Style(fg="#5c6a78"),
    ),
    literal=Style(fg=_tok("ink", 0)),
    literal_soft=Style(fg=_tok("ink.soft", 0)),
    metric=Style(fg=_tok("ink.soft", 0)),
    # Small text in pyrite is kept.ink on the web too; `kept` (#ad7408) is for
    # fills and 18px+ numerals, and would sit at Lc 51 on #e3e5df as a word.
    metric_strong=Style(fg=_tok("kept.ink", 0)),
    kept=Style(fg=_tok("kept.ink", 0), bold=True),
    live=Style(fg=_tok("moss", 0)),
    marker=Style(fg=_tok("ink", 0), bold=True),
    secondary=Style(fg=_tok("ink.soft", 0)),
    # DERIVED: ink.faint reaches only Lc 42 on the web's own page. Darkened to
    # Lc 56 — below the muted floor, above the legibility bar.
    faint=Style(fg="#6e7781"),
    # DERIVED ores: jade and lapis clear Lc 60 verbatim; clay (56) and slate (53)
    # are darkened at constant hue to Lc 62.
    ores=(
        Style(fg="#ab4631"),                       # clay  ← #bc533b, anthropic
        Style(fg=_tok("ore.jade", 0)),             # jade  (verbatim), openai
        Style(fg=_tok("ore.lapis", 0)),            # lapis (verbatim), google
        Style(fg="#5c6a78"),                       # slate ← #6f7e8d, anything else
    ),
)

# The "nord" variant — the same identity story transposed into the official Nord
# palette. Aurora carries the meaning-colours, Frost the accent, Snow Storm the
# body, Polar Night the chrome floor. The one principled divergence from the warm
# law: nord RE-ADMITS blue as accent (Frost #81a1c1 + weight). The warm theme's
# no-blue rule was a temperature-clash mitigation, and a cool palette's native
# Frost blue is no intruder — so structure_style() pops blue-and-bold here and
# bold-only in warm from ONE unchanged definition. (nord sets `kept` and `live` to
# the same Frost blue it gives `accent`, so parting those roles out of accent leaves
# nord's rendering byte-identical to before the split.) Two tones are DERIVED midtones
# — Nord's 16 colours leave gaps the warm ramp filled by darkening/midpointing
# (metric inline #d0a85f, secondary #9aa3b4) — the spots to eyeball on a real
# terminal. (The dark-substrate/light-terminal caveat above applies here too.)
SIFTD_NORD_PALETTE = SiftdPalette(
    success=Style(fg="#a3be8c"),            # Aurora green
    warning=Style(fg="#ebcb8b"),            # Aurora yellow
    error=Style(fg="#bf616a"),              # Aurora red
    accent=Style(fg="#81a1c1", bold=True),  # Frost blue + weight — nord is cool
    muted=Style(fg="#4c566a"),              # Polar Night 3 — the chrome floor
    text=Style(fg="#d8dee9"),               # Snow Storm 0 — body substrate
    series=(
        Style(fg="#bf616a"),
        Style(fg="#ebcb8b"),
        Style(fg="#a3be8c"),
        Style(fg="#81a1c1"),
    ),
    literal=Style(fg="#d08770"),            # Aurora orange — the literal hue
    literal_soft=Style(fg="#d08770"),       # nord has one literal weight, like warm
    kept=Style(fg="#81a1c1", bold=True),    # = accent: nord has no "glow" hue
    live=Style(fg="#d0a85f"),               # the tone nord's bars already used
    ores=(                                  # no lab colours — all four = secondary
        Style(fg="#9aa3b4"), Style(fg="#9aa3b4"),
        Style(fg="#9aa3b4"), Style(fg="#9aa3b4"),
    ),
    metric=Style(fg="#d0a85f"),             # derived dim Aurora yellow — inline metric
    metric_strong=Style(fg="#ebcb8b"),      # Aurora yellow — headline metric
    marker=Style(fg="#8fbcbb"),             # Frost teal — Nord's real teal
    secondary=Style(fg="#9aa3b4"),          # derived Snow→Polar midtone
    faint=Style(fg="#434c5e"),              # Polar Night 2 — sub-muted floor
)

# Themes bundle a palette with border chrome. Borders/icons are siftd's STRUCTURAL
# identity (LIGHT, chosen over painted's ROUNDED default), held constant across
# variants — a theme swap is a pure RECOLOUR, one axis of change.
SIFTD_THEME: Theme = Theme(palette=SIFTD_PALETTE, borders=LIGHT)
SIFTD_NORD_THEME: Theme = Theme(palette=SIFTD_NORD_PALETTE, borders=LIGHT)
SIFTD_NIGHT_THEME: Theme = Theme(palette=SIFTD_NIGHT_PALETTE, borders=LIGHT)
SIFTD_DAY_THEME: Theme = Theme(palette=SIFTD_DAY_PALETTE, borders=LIGHT)

# The default identity — Night, the fallback whenever the background is unknown
# (see `resolve_theme`). Importers (cli, doctor, tests) bind this by name.
siftd_theme: Theme = SIFTD_NIGHT_THEME

# The config-selectable variants. THEME_NAMES is the single source the `ui.theme`
# help text and the doctor `config-valid` check validate against; `auto` is in it
# because it is a legal (and the default) config value, resolved by `resolve_theme`.
_THEMES: dict[str, Theme] = {
    "night": SIFTD_NIGHT_THEME,
    "day": SIFTD_DAY_THEME,
    "obsidian": SIFTD_THEME,
    "nord": SIFTD_NORD_THEME,
}
# Legacy spelling: `siftd` named the warm theme back when it was the only identity.
# Kept resolving (a config file in the wild must not break) but out of THEME_NAMES,
# so the help text and the doctor advertise one name per theme.
_THEME_ALIASES: dict[str, str] = {"siftd": "obsidian"}

AUTO_THEME_NAME = "auto"
DEFAULT_THEME_NAME = AUTO_THEME_NAME
THEME_NAMES: tuple[str, ...] = (AUTO_THEME_NAME, *_THEMES)


def theme_for_name(name: str | None) -> Theme:
    """Resolve a concrete ``ui.theme`` value to a Theme.

    ``auto`` is NOT resolved here — detection is a side-effecting, TTY-touching
    decision and belongs to :func:`resolve_theme`; this stays a pure lookup, so
    ``auto`` lands on the Night fallback like any other unrecognised name.

    Unknown or unset names fall back to Night — graceful by design; the doctor
    ``config-valid`` check is what surfaces a bad name (mirroring how
    ``search.formatter`` is validated), not this lookup.
    """
    key = (name or "").strip().lower()
    key = _THEME_ALIASES.get(key, key)
    return _THEMES.get(key, SIFTD_NIGHT_THEME)


def resolve_theme(name: str | None) -> Theme:
    """Resolve a ``ui.theme`` value, running background detection for ``auto``.

    ``auto`` (the default) asks the terminal what it is sitting on — see
    :mod:`siftd.output.terminal_bg`, which owns the gating (colour must be on and a
    TTY attached) and the 100 ms ceiling. A light background gets Day; anything
    else, including every failure mode, gets Night. One call site (``cli.main``),
    one decision, no caching: a terminal that follows the system appearance changes
    its background underneath a long-running shell.
    """
    if (name or DEFAULT_THEME_NAME).strip().lower() != AUTO_THEME_NAME:
        return theme_for_name(name)
    from siftd.output.terminal_bg import auto_scheme

    return SIFTD_DAY_THEME if auto_scheme() == "light" else SIFTD_NIGHT_THEME


def identity_palette() -> SiftdPalette:
    """The ambient palette as a SiftdPalette, or the warm preset if it isn't one.

    The one guard behind every identity-role read: a bare painted palette (a test
    installing ``MONO_PALETTE``) carries none of these roles, and they aren't its
    to carry, so reads fall back to the warm preset rather than crashing.
    """
    p = current_palette()
    return p if isinstance(p, SiftdPalette) else SIFTD_PALETTE


def kept_style() -> Style:
    """The KEPT role — what the user asked for (match highlight, top hit, query)."""
    return identity_palette().kept


def live_style() -> Style:
    """The LIVE role — chrome that is moving (spinner, progress fill, shimmer)."""
    return identity_palette().live


def model_style(raw_model: str | None) -> Style:
    """The ore for a raw model id's lab — the model column's and Model field's hue.

    anthropic → clay, openai → jade, google → lapis, anything else → slate: the
    web's mapping (``ui/lib/plates/card.ts``), read off the same
    ``parse_model_name`` creator every other surface reads, so a lab is one colour
    across both surfaces. In the warm themes all four ores equal ``secondary``, so
    this is exactly the old ``ds.model`` there.
    """
    sp = identity_palette()
    if not raw_model:
        return sp.secondary
    from siftd.model_names import parse_model_name

    creator = parse_model_name(raw_model).get("creator")
    return sp.ores[_LAB_ORE.get(creator or "", 3)]


def structure_style() -> Style:
    """The structure role — bold body text (``palette.text`` merged with ``accent``).

    Deliberately *not* a ``DomainStyles`` field: it composes two roles the theme
    already owns — the body substrate and the accent — enacting the "structure pops
    by weight (and, where the palette gives accent a hue, by colour)" law rather
    than naming a new role. In the warm theme accent is weight-only, so structure
    pops by weight; in nord accent carries Frost blue, so it pops blue-and-bold —
    the temperature-appropriate behaviour falls out of the palette swap, no branch.
    Named here so the one concept (group labels, the breadcrumb's command, the
    wordmark's letters, sub-command names) has a single definition the help
    renderer, the mark, and any role-fidelity test can anchor on.
    """
    p = current_palette()
    # Same bare-palette guard as domain_styles(): a palette with text=None (a bare
    # painted palette) would otherwise crash this merge. Both ambient-palette readers
    # fall back to the warm cream substrate.
    text = p.text or Style(fg=_CREAM)
    return text.merge(p.accent)


def body_style() -> Style:
    """The body substrate — ``palette.text``, with the bare-palette fallback."""
    return current_palette().text or Style(fg=_CREAM)


def domain_styles(fidelity: Fidelity | None = None) -> DomainStyles:
    """Build domain styles from the ambient palette.

    Reads the identity roles off the active SiftdPalette (installed by
    ``use_theme``), so a palette swap (``ui.theme``) recolours the whole vocabulary
    at once: ``identifier`` rides ``literal`` and ``code`` its quieter twin
    ``literal_soft``; the metric thread rides ``metric``/``metric_strong``;
    ``tag``/``agent`` ride ``marker``; ``label``/``model``/``summary`` ride
    ``secondary``; the body is the palette's ``text`` substrate. The five universal
    roles (muted/error/...) are read straight off the palette as before.

    When fidelity is provided, depth-gated styles adjust:
        - thinking: secondary italic at default, body (brighter) when shown
    """
    p = current_palette()
    # Fall back to the warm preset when a bare (non-identity) painted palette is
    # active — e.g. a test installing MONO_PALETTE: such palettes lack the identity
    # roles, and those roles aren't theirs to carry, so a bare-palette swap doesn't
    # recolour them. This keeps domain_styles() from ever crashing on a missing role.
    sp = p if isinstance(p, SiftdPalette) else SIFTD_PALETTE

    body = sp.text or Style(fg=_CREAM)  # the body substrate

    # Thinking prominence: secondary italic by default, body when explicitly shown.
    thinking_visible = fidelity is not None and fidelity.shows("thinking")
    if thinking_visible:
        thinking = body.merge(Style(italic=True))
    else:
        thinking = sp.secondary.merge(Style(italic=True))

    return DomainStyles(
        # Identifiers & labels — ids get the literal hue + bold (copy-paste targets
        # keep their weight). The palette `accent` role stays hue-less, so
        # pure-structural accents (rank rail, match highlight) stay weight-only.
        identifier=sp.literal.merge(Style(bold=True)),
        tag=sp.marker,

        # Narrative roles — the body substrate; prompt/role labels body + weight.
        prompt=body.merge(Style(bold=True)),
        assistant=body,
        thinking=thinking,
        code=sp.literal_soft,  # the quiet literal weight — distinct from prose

        # Tool rendering
        tool_name=body.merge(Style(bold=True)),
        tool_input=p.muted,
        tool_result=Style(),
        tool_error=p.error,

        # Table / list data
        temporal=p.muted,
        metric=sp.metric,
        metric_strong=sp.metric_strong,
        workspace=Style(),
        # The default/unknown-lab model tone. A surface that knows the raw model id
        # calls `model_style()` for its lab's ore instead; this is the fallback.
        model=sp.secondary,
        adapter=p.muted,
        agent=sp.marker,

        # Structural — labels recede to secondary (the structural accent is weight,
        # carried by identifier/prompt/tool_name above, not a colour on the labels).
        label=sp.secondary,
        summary=sp.secondary,
        separator=p.muted,
        faint=sp.faint,
    )
