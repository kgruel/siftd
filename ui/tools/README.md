# ui/tools

Developer tools for the web UI. They read a build or a running server; the generators alone
write into `ui/`.

| Tool | Does |
|---|---|
| `standin.ts` | serves a build over an invented archive of any size |
| `check-wire.ts` | asks a running server whether it answers what the UI reads |
| `sample.mjs` | measures motion, frames and a pointer move |
| `shot.mjs` | takes a picture of a page, after some actions |
| `card.mjs` | saves the assay's card as a PNG |
| `gen-sounds.ts`, `gen-marks.ts` | write `assets/sounds/`, and `marks.contract` from `lib/marks.ts` and `assets/marks/` |
| `columns.ts`, `standin-*.ts` | what the stand-ins and the tests share |

The `.mjs` tools drive headless Chromium (`CHROME`, default `/usr/bin/chromium`) with the
playwright-core of the Exact checkout: the one `EXACT` names, else `~/code/exact` (`shot.mjs`,
`card.mjs`) or the sibling of the repository (`sample.mjs`). In a worktree, set `EXACT`.

## standin.ts: a big stand-in for `siftd serve --ui`

```sh
bun ui/tools/standin.ts --n 20000 --dist ui/dist --port 8794 [--seed 7] [--no-index] [--people 4]
```

It serves a build's files and the JSON API the UI uses on one 127.0.0.1 origin, over a
deterministic archive (a seeded generator, with "now" fixed at 2026-11-28T12:00:00Z), under the
Content-Security-Policy of `siftd serve --ui`. Unknown paths outside the API answer the page, so
`/c/<id>` can be opened. It has no running sessions. `ui/server.ts` is the small one, for the
journeys.

`--people 4` makes the archive that of up to four, each named as another sort of sign-in does: a
name, an address, a hash, a long name. Without it nobody is recorded, as on a machine of one's own.

- `standin-atlas.ts`: `/api/v1/atlas` and `/conversations/:id/related`. One island a project,
  places named from the conversations' own titles; the same bytes for a seed. `--no-index` makes
  both answer `no_index`.
- `standin-detail.ts`: a conversation as the real route sends it, its events, `/files`,
  `turn_metrics`, and `POST /tag` in memory. A few conversations are 200 turns and more; startup
  prints the ids worth opening (`notable: {...}`: longest, compaction, model change, failed run,
  swarm parent, session-billed, unpriced).
- `standin-search.ts`: how both stand-ins search, as siftd does but with no stemmer: every term
  in one prompt or reply, whole or (starred) as a prefix; `view=passages` and `view=hits` with
  `ids`; and a conversation's `resume`.
- `standin-files.ts`: how both say who touched a file: `file=`, `wrote=`, `files_recorded=` and
  `fields=id,touched` on the list, `view=files` and `view=wrote` on the search.
- `columns.ts`: `encodeRows` runs siftd's own encoder, `src/siftd/index/columns.py`, by path
  (any `python3`, 3.12 or later; `PYTHON` names another), so there is no second one to keep in
  step. `answerColumns` answers it as siftd does, with an `ETag` and a 304.

## check-wire.ts: does a server answer the wire?

```sh
bun ui/tools/check-wire.ts http://127.0.0.1:8794 [--sample 8]
```

It starts nothing and only reads. It takes the list both ways and holds `shape=columns` to the
rows, values and all, and its 304; then it calls the atlas, the X-Ray's routes, the file filters
and the search, and checks names, types, lengths and invariants (`nn` is 3 a point and never
kin, a cost is null and never 0 where unpriced, cumulative values never fall). So it is also the
check for a real siftd. Exit 0 all held, 1 a check failed, 2 no answer.

## sample.mjs: motion and frames

```sh
bun ui/tools/sample.mjs --url http://127.0.0.1:8794/ --watch '[data-testid="tower"] > div' --do 'type:field:sqlite'
bun ui/tools/sample.mjs --url http://127.0.0.1:8794/ --canvas --do 'type:field:sqlite' --do 'key:Enter'          # a commit
bun ui/tools/sample.mjs --url 'http://127.0.0.1:8794/?m=sqlite' --canvas --do 'click:filter-1-lift'                # a filter removed
bun ui/tools/sample.mjs --url http://127.0.0.1:8794/ --canvas --do 'click:arrange-plate'                         # an arrangement
bun ui/tools/sample.mjs --url http://127.0.0.1:8794/ --canvas --do 'drag:500:262:1000:262:900'                   # a brush
bun ui/tools/sample.mjs --url http://127.0.0.1:8794/ --pointer-cost [--max-ms 4]                                 # one hover move
```

| Mode | Records |
|---|---|
| `--watch <css>` | the rect and opacity of up to `--watch-max` matching elements on every animation frame |
| `--canvas` | each frame's interval, whether a field canvas still asks for frames, every Exact frame callback (the clock, the due draws, the replay), and when the list was redrawn (`--list` names another element); then a second at rest that must show 0 draws and 0 callbacks |
| `--pointer-cost` | what one move over the field costs on the main thread: 90 frames (`--frames`) of one synthetic move a frame, less a control that sends the same events to the page's root. Script counts nested calls more than once, so it can exceed the total |

Also `--scale 2`, `--dark`, `--reduced-motion`, `--width`, `--height`, `--ms`, `--settle`,
`--json out.json`, and `--count <css>` and `--nodes` for how heavy the settled page is.

Actions, for `--do`, in order: `type:<testid>:<text>`, `key:<Key>`, `click:<testid>`,
`clicksel:<css>`, `hover:<testid>`, `wait:<ms>`, `goto:<path>`, `mouse:<x>:<y>` and
`drag:<x0>:<y0>:<x1>:<y1>:<ms>`. A testid is matched as `[data-testid="..."]`.

Exit 0; 1 when a move costs more than `--max-ms`; 2 when the page did not load, a selector or a
target never matched, or there was no playwright-core.

**Reading it.**

- **frames, interval**: a median near 16.7 ms is a healthy 60 Hz. `>20ms` and `>34ms` count
  dropped or badly late frames; a big p95 or max means the main thread was busy.
- **first, last**: when the element first and last changed, in ms after the last trusted input
  of the last action. An action with no input (`wait`, `hover`, `goto`) counts from its start. A
  negative time means it moved before the input.
- **travel**, **dx dy dw dh**: the path's length in px; how many distinct x, y, width and height
  values it had.
- **verdict**: `still`; `eased`, it moved in at least 4 consecutive frames; `jumped`, it moved
  in fewer. With `--reduced-motion` nothing should be `eased`. Watched elements are spread
  evenly through the matches, so `still` beside `eased` is normal: a sift moves only some
  grains.
- **longest frame**: a stall right after the input is jank the user feels. **settled after**:
  the last move of all.

Compare medians of interleaved runs on a quiet machine: a figure moves by a millisecond or two
on a busy one.

## shot.mjs: a picture

```sh
bun ui/tools/shot.mjs --url 'http://127.0.0.1:8794/?m=sqlite' --out pan.png [--dark] [--scale 2] [--width 700] \
  [--clip x,y,w,h] [--settle 900] [--after 700] [--do 'click:arrange-plate']
```

It takes the actions of `sample.mjs` but `drag`, and prints the page's errors.

## card.mjs: the assay's card as a PNG

```sh
bun ui/tools/card.mjs --url http://127.0.0.1:8794 [--m 'ws:siftd|7d'] [--theme night] [--names] --out card.png
```

Exact cannot save a canvas from the page, so the card has an address of its own,
`/assay/card?m=…&theme=day|night&names=0|1`, drawn on one 1200 by 675 canvas by the code of the
assay page, and this photographs it at 2x. A canvas draws with whatever face is loaded when it
draws, so the script loads every face first and has the card drawn afresh before it saves. It
only reads.

## gen-sounds.ts: the sieve's sounds

```sh
bun ui/tools/gen-sounds.ts [--check]
```

Writes nine very short, very quiet WAV one-shots to `ui/assets/sounds/`, and the table in its
README: three grains, a held grain, stand, lift, turn, open, brush. All but `brush` are two or
three damped inharmonic sine modes and a click of 1 to 2 ms (wood, ceramic, stone); `brush` is
soft noise. Seeded, so every run writes the same bytes. `--check` measures the written files
(peak, edges, size, length, fundamentals) and exits 1 if one breaks its limits. The page plays
them only once `SOUND` is on.
