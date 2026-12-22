# ui/tools

Two developer tools for the web UI. They read `ui/` builds and never write into them.

## standin.ts: a big stand-in for `siftd serve --ui`

Serves a build's static files and the JSON API the UI uses (`/api/v1/health`,
`/conversations`, `/conversations/:id`, `/search`) on one 127.0.0.1 origin, over a
deterministic synthetic archive (seeded PRNG, "now" fixed at 2026-11-28T12:00:00Z).
Unknown non-API paths fall back to `index.html`, so `/c/<id>` deep-links. HTML carries
the same Content-Security-Policy as `siftd serve --ui` (with `'wasm-unsafe-eval'`).
`visible=opening,harness` on the list adds those fields, as the real API does; `shape=columns` answers the
list as the page asks for it, with an `ETag` and a 304.

```sh
bun ui/tools/standin.ts --n 20000 --dist ui/dist.next --port 8794 [--seed 7] [--no-index]
```

`ui/server.ts` stays the 5-row stand-in for the unit and browser tests.

### Wave 2's routes, in both fakes

Both answer the shapes of "The wire" (`ui/target/wave2/direction.md`), from the same generators:

- `standin-atlas.ts`: `GET /api/v1/atlas` and `GET /conversations/:id/related` (`?n=`, `?kin=flag|exclude`).
  One island a workspace (a bent, lopsided spine cut into lobes; a few satellites; two islands joined by an
  isthmus; open water between), places named from the conversations' own titles, `nn` three non-kin neighbours
  with about one in ten far away. The survey is built at startup (about 250 ms at 20,000) and is the same bytes for
  a seed. `--no-index` makes both answer `no_index` with the hint `siftd embed`.
- `standin-detail.ts`: the 20,000 stand-in's detail as the real route sends it (without `include_tool_content`,
  a response's run of one name and status as one `tool_call` block with its count, an id only for one call, no
  input or result; single `tool_call` blocks with `tool_call_id`, `input`, `result` with it; thinking,
  `anchor=at_turn` windows, per-turn `tokens`), `GET /api/v1/events/:id`, `POST /api/v1/tag` (in memory),
  `GET /conversations/:id/files`, and `turn_metrics` (`visible=metrics`, also `tags` on tool_call blocks) through
  `turnMetrics`, shared with `server.ts`. A few conversations are 200 turns and more; startup prints the ids worth
  capturing (`notable: {...}`: longest, compaction, model change, failed run, swarm parent, session-billed, unpriced).
- `standin-search.ts`: how both stand-ins search, as siftd does: every term in one prompt or reply, whole or
  (starred) as a prefix; `view=passages` and `view=hits` with `ids`; and a conversation's `resume`. No stemmer.
- `standin-files.ts`: how both say who touched a file: `file=`, `wrote=`, `files_recorded=` and `fields=id,touched`
  on the list, `view=files` and `view=wrote` on the search. `/files` narrows by the same names and adds the calls.
- `server-wave2.ts` (beside `server.ts`): the same routes for the journeys' five rows; `POST /__index {"on": false}`
  takes the index away. `GET /api/v1/search` takes `log=` in both and ignores it.

### columns.ts: the server's column encoder, for the fakes

`encodeRows(rows)` runs `src/siftd/index/columns.py` by path (any `python3`, 3.12 or later; `PYTHON` names another) and
`answerColumns` answers it as siftd does, once a version of the rows. Both fakes and the unit tests use it, so there is
no second encoder to keep in step.

### check-wire.ts: does a server answer the wire?

```sh
bun ui/tools/check-wire.ts http://127.0.0.1:8794 [--sample 8]
```

Starts nothing; reads the list both ways and holds `shape=columns` to the rows (values too, and its 304), then calls
every Wave 2 route (GET only) and checks names, types, array lengths and the invariants the
wire states (`nn` is 3 a point and never kin, `x` and `y` within [-1, 1], cost null and never 0 where unpriced,
cumulative values never falling, and so on). Shapes, not values, so it is also the check for the real backend.
Exit 0 all held, 1 a check failed, 2 no answer.

## sample.mjs: a motion and frame sampler

Motion is verified by measurement. The sampler records, on every animation frame, the
rect and opacity of up to `--watch-max` elements matching `--watch` while the actions run.
It uses headless Chromium (`CHROME`, default `/usr/bin/chromium`) through the Exact
checkout's playwright-core: the one `EXACT` names, else the sibling checkout beside the
repository (`../../../exact` from this folder). In a worktree there is no sibling, so set
`EXACT`; with neither, it says where it looked and exits 2.

```sh
bun ui/tools/sample.mjs --url http://127.0.0.1:8794/ --watch '[data-testid="tower"] > div' \
  --do 'type:field:sqlite' [--do ...] [--ms 1500] [--reduced-motion] [--width 1440 --height 900] \
  [--json out.json] [--count '<css>']... [--nodes]
```

Actions: `type:<testid>:<text>`, `key:<Key>`, `click:<testid>`, `clicksel:<css>`,
`hover:<testid>`, `wait:<ms>`, `goto:<path>`. A testid is matched as `[data-testid="..."]`
(Exact emits `testId=` as `data-testid`). Exit 2 means the page failed to load or a
selector or action target never matched (or no playwright-core was found); 1 means a
`--max-ms` budget was exceeded; otherwise 0.

### The canvas field (`--canvas`, `--pointer-cost`)

The grains are drawn on two canvases, so DOM rectangles see nothing of them. With
`--canvas` the sampler records, per animation frame, the interval, whether a field
canvas (`fieldStill`, `fieldFly`, `fieldStrip`) still asks for frames and its draws
(`exact.canvas2dState()`), every Exact frame callback (`exact.wasm.exact_advance`
timed: the clock, every due draw, the recorder and the replay), and the first and
last change under `--list` (default the list) after the input. The motion window
runs from the input to the last frame a field canvas asked for; a further second at
rest must show 0 draws and 0 callbacks.

```sh
bun ui/tools/sample.mjs --url http://127.0.0.1:8821/ --canvas [--scale 2] [--dark] \
  --do 'type:field:sqlite' --do 'key:Enter'          # a commit
bun ui/tools/sample.mjs --url 'http://127.0.0.1:8821/?m=sqlite' --canvas --do 'click:mesh-1-lift'
bun ui/tools/sample.mjs --url http://127.0.0.1:8821/ --canvas --do 'click:arrange-plate'
bun ui/tools/sample.mjs --url http://127.0.0.1:8821/ --canvas --do 'drag:500:262:1000:262:900'   # a brush
bun ui/tools/sample.mjs --url http://127.0.0.1:8821/ --pointer-cost [--scale 2] [--max-ms 4]     # one hover move
```

More actions for the canvas: `mouse:<x>:<y>` (a move) and `drag:<x0>:<y0>:<x1>:<y1>:<ms>`
(a mouse drag, one move a frame). `--pointer-cost` traces the main thread over 90
frames (`--frames`) of one synthetic move a frame across the field band, less a control
that sends the same events to the page's root, and prints what one move costs (script,
style, layout, paint; script counts nested calls more than once, so it can exceed the
total) and whether the loupe's card is showing at the end. With `--max-ms <n>` it exits 1
when one move costs more than `n` ms, so a check can assert the budget. The number moves
by a millisecond or two between runs on a busy machine: compare medians of interleaved
runs. The journeys read the draw itself through the `fieldProbe` source
(`app.test.contract`).

## gen-sounds.ts: the sieve's sound family

Writes nine very short, very quiet WAV one-shots to `ui/assets/sounds/` (and the README table
beside them): grains, a held grain, stand, lift, turn, open, brush. All but `brush` are two or
three damped inharmonic sine modes plus a 1-2 ms click (wood, ceramic, stone; no sustained
noise); `brush` is soft noise. Mono 16-bit 44.1 kHz, seeded, so every run writes the same bytes.
`--check` re-measures the written files (peak, edges, DC, size, length, mode energy,
fundamentals, `brush`'s hash) and exits 1 if a constraint breaks. Nothing in the app plays them yet.

```sh
bun ui/tools/gen-sounds.ts [--check]
```

## card.mjs: the specimen card as a PNG

This Exact revision cannot save a canvas from the page (`share` refuses a picture on the
web; `saveFile` takes a file or text). So the card has its own address,
`/assay/card?m=…&theme=day|night&names=0|1` (`paper` and `obsidian` still read), drawn on one
1200 × 675 canvas by the same code as the preview on the assay page, and this script
photographs it at 2× in headless Chromium. A canvas draws with whatever face is loaded when
it draws, so the script loads every face the certificate uses first, then has the card drawn
afresh (back to the assay and a pushed address forward) before it saves. Point it at a running
`siftd serve --ui` (or the stand-in); it only reads.

```sh
bun ui/tools/card.mjs --url http://127.0.0.1:8794 [--m 'ws:siftd|7d'] [--theme night] [--names] --out card.png
```

## Reading the output

- **frames / interval**: median near 16.7 ms is a healthy 60 Hz. `>20ms` and `>34ms`
  count dropped or badly late frames. A big p95 or max means the main thread was busy.
- **dx dy dw dh**: distinct x, y, width, height values (half-pixel buckets) across frames.
- **travel**: total path length in px. **first / last**: when the element first and last
  changed, in ms after time zero. Time zero is the last trusted input of the last action
  (the final keydown of a `type`, or the click or pointerdown), stamped inside the page by a
  capture-phase listener; an action with no input (`wait`, `hover`, `goto`) falls back to its
  start. Negative times mean it moved before the input.
- **verdict**: `still` (never moved), `eased` (it moved in at least 4 consecutive frames: it
  travelled), `jumped` (it moved, but in fewer: it teleported or stepped through a state or
  two). **run**: its longest streak of moving frames, the number behind the verdict (one
  repeated frame inside a streak is forgiven, two end it).
- **longest frame**: the single longest gap between frames and when it ended after time
  zero: a stall right after the input is jank the user feels.
- **first move**: the smallest first-move among the watched elements, the delay before
  anything starts moving (per element it is the `first` column).
- **settled after N ms**: the latest last-move among the watched elements.
- Compare a run with `--reduced-motion`: elements should be `jumped` or `still`, never `eased`.
- `--count` and `--nodes` report how heavy the settled page is.
- Watched elements are spread evenly through the match list, so a verdict of `still` for
  some and `eased` for others is normal (a sift moves only some grains).
