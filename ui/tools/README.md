# ui/tools

Two developer tools for the web UI. They read `ui/` builds and never write into them.

## standin.ts: a big stand-in for `siftd serve --ui`

Serves a build's static files and the JSON API the UI uses (`/api/v1/health`,
`/conversations`, `/conversations/:id`, `/search`) on one 127.0.0.1 origin, over a
deterministic synthetic archive (seeded PRNG, "now" fixed at 2026-11-28T12:00:00Z).
Unknown non-API paths fall back to `index.html`, so `/c/<id>` deep-links. HTML carries
the same Content-Security-Policy as `siftd serve --ui` (with `'wasm-unsafe-eval'`).
`visible=opening,harness` on the list adds those fields, as the real API will.

```sh
bun ui/tools/standin.ts --n 20000 --dist ui/dist.next --port 8794 [--seed 7]
```

`ui/server.ts` stays the 5-row stand-in for the unit and browser tests.

## sample.mjs: a motion and frame sampler

Motion is verified by measurement. The sampler records, on every animation frame, the
rect and opacity of up to `--watch-max` elements matching `--watch` while the actions run.
It uses headless Chromium through `~/code/exact`'s playwright-core.

```sh
bun ui/tools/sample.mjs --url http://127.0.0.1:8794/ --watch '[data-testid="tower"] > div' \
  --do 'type:field:sqlite' [--do ...] [--ms 1500] [--reduced-motion] [--width 1440 --height 900] \
  [--json out.json] [--count '<css>']... [--nodes]
```

Actions: `type:<testid>:<text>`, `key:<Key>`, `click:<testid>`, `clicksel:<css>`,
`hover:<testid>`, `wait:<ms>`, `goto:<path>`. A testid is matched as `[data-testid="..."]`
(Exact emits `testId=` as `data-testid`). Exit 2 means the page failed to load or a
selector or action target never matched; otherwise 0.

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
