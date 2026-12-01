# siftd.output

This package turns already-fetched domain data into rendered output; it does not
query. [`format_registry.py`](format_registry.py) discovers formatters — built-in
(terminal, markdown, JSON, HTML), user drop-ins, and entry-point plugins — each
implementing the `OutputFormat` protocol (`render_detail` / `render_list` /
`render_search`, dispatched on the returned type). The terminal formatter renders
through [painted](painted_bridge.py) primitives; `theme.py`, `gutter.py`,
`row.py`, and `table.py` are its visual vocabulary.

Formatters are route- and transport-agnostic on purpose: they must not hardcode
serve URLs (enforced by `test_output_formatters_no_hardcoded_routes` in
[`tests/architecture/test_hard_rules.py`](../../../tests/architecture/test_hard_rules.py)),
and link bases arrive as render-context kwargs from the caller. The HTML routes use these formatters for fragments.
The CLI and REST JSON formatters share the result projections in
[serialization](../serialization/).

**One stream rule.** Live chrome — progress regions, their plain-tier
`chrome_line` fallback, and every `status.*` notice — goes to **stderr**;
stdout carries the answer (data, tables, JSON payloads, `status.confirm`). A
surface asks the capability questions (`prefers_ascii`, `should_use_ansi`,
`ellipsis`) of *the stream it is painting*, never of stdout, so `siftd db push
x > out` keeps Unicode frames on a Unicode stderr even though `cli.main`
installed the ASCII IconSet for a redirected stdout. A command whose final
frame is the answer (doctor's findings report) `dismiss()`es the panel and
prints the answer to stdout rather than depositing a frame on stderr.

**One palette.** [`theme.py`](theme.py) holds the whole visual vocabulary as
roles on a `SiftdPalette`, and `ui.theme` swaps the palette as a unit — no
surface names a colour. Four ship: **night** and **day** carry the Sieve web
UI's tokens (`WEB_TOKENS`, copied from `ui/app.tamber` and held equal by
[`tests/test_theme_tokens.py`](../../../tests/test_theme_tokens.py)) into the
terminal; **obsidian** is the legacy warm theme and **nord** its cool
transposition. All four are foreground-only: the terminal owns its background.
The bath themes enforce the identity's law — pyrite is spent only on
`metric_strong` and `kept` (*only what is kept glows*), moss only on `live` and
`success`, and an ore only on a model's lab — and
[`tests/test_theme_contrast.py`](../../../tests/test_theme_contrast.py) ratchets
every text role to APCA Lc 60/45 on three plausible backgrounds per mode. The
default, `auto`, asks the terminal for its background once at startup
([`terminal_bg.py`](terminal_bg.py)) behind the same colour/TTY gate as every
other capability decision, and falls back to night whenever the answer is
unclear.

**One table.** Every CLI table goes through [`table.py`](table.py), which owns
the decisions that used to be per-command: the width budget, the lowercase
`header_label` casing, left-ellipsis for paths, and `Col.drop_rank` — the
order in which a table sheds columns when the terminal is too narrow for all of
them (`tests/test_render_width.py` ratchets that the budgeted surfaces fit
COLUMNS 60/80/120). `terminal.ellipsis()` is the one terminal truncation
marker; file/machine surfaces keep a literal `...` because their text is a
contract.

Live output is a second axis, and it has one path: a producer emits
`ProgressEvent`s (see [domain/progress.py](../domain/progress.py)) and
[progress_view.py](progress_view.py)'s `ProgressConsumer` renders them over
[live.py](live.py)'s `LiveRegion` — two block shapes (`bars`, `steps`), one
degrade gate, one throttle, one heartbeat. Commands do not write their own
spinners; a single blocking call uses the `blocking_step` helper. Two
invariants hold the in-place tier together, both ratcheted by tests: a frame
never exceeds the terminal's **width or height** (it elides with `… +k more`),
and **nothing else writes to the stream while a frame is painting** — the
`siftd` logger is quiesced and replayed afterwards, and every `status.*` line
goes through `live.notice`, which clears the frame, writes, and repaints.

<!-- gen:begin modules -->
<sub>generated from module docstrings — run <code>./dev docs</code></sub>

| Module | Summary |
|--------|---------|
| [_id_format.py](_id_format.py) | — |
| [common.py](common.py) | Common formatting utilities for CLI output. |
| [format_registry.py](format_registry.py) | Output format registry: discovers built-in, drop-in, and entry point output formatters. |
| [gutter.py](gutter.py) | The grain gutter — a per-line left-margin mark encoding a narrative line's kind. |
| [help.py](help.py) | One help grammar for every CLI surface — root, branch, and leaf. |
| [html_fmt.py](html_fmt.py) | HTML fragment output format — renders conversations as htmx-swappable fragments. |
| [html_tags.py](html_tags.py) | HTML tag chips, editing form and fragment swap targets. |
| [json_fmt.py](json_fmt.py) | JSON output format — renders conversations as structured JSON. |
| [listing.py](listing.py) | Report-structure atoms — an underlined section heading and a key:value listing. |
| [live.py](live.py) | Live-render policy over painted's ``InPlaceRenderer``. |
| [mark.py](mark.py) | The brand mark — the ``sift▪d`` wordmark. |
| [markdown_fmt.py](markdown_fmt.py) | Markdown output format — renders conversations as GFM-compatible markdown. |
| [markdown_render.py](markdown_render.py) | Render markdown transcript bodies onto painted Lines/Blocks for the terminal. |
| [narrative.py](narrative.py) | Presentation-layer emitters for narrative rendering. |
| [painted_bridge.py](painted_bridge.py) | Bridge normalized narrative data onto painted rendering primitives. |
| [progress_view.py](progress_view.py) | The generic ``ProgressEvent`` consumer — one renderer for every action bar. |
| [row.py](row.py) | The row atom — a styled line of text segments. |
| [status.py](status.py) | Status vocabulary — themed CLI status / notice output. |
| [table.py](table.py) | Canonical CLI table rendering — one width-budgeted painted table. |
| [terminal.py](terminal.py) | Terminal capabilities used by renderers and CLI stream policy. |
| [terminal_bg.py](terminal_bg.py) | Terminal background detection — the ``ui.theme = "auto"`` input. |
| [terminal_fmt.py](terminal_fmt.py) | Terminal output format — renders via painted Block/Line/Span primitives. |
| [theme.py](theme.py) | Visual language — domain styles composed from painted primitives. |
| [tool_presenters.py](tool_presenters.py) | Format-neutral tool content extraction. |
| [validation.py](validation.py) | Public validation utilities for formatter modules. |
<!-- gen:end -->
