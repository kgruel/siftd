# ui: the sieve

A web front end for siftd, built with [Exact](https://github.com/expo/exact) and
served by `siftd serve --ui ui/dist`. It is opt-in and experimental: without
`--ui`, `siftd serve` serves the built-in htmx UI exactly as before.

```sh
./dev ui                         # build ui/dist
siftd serve --ui ui/dist         # serve it at / beside the API
./dev ui --test                  # unit tests, then browser journeys
```

## The idea

One instrument instead of pages, read left to right. Every conversation is a
**grain**. A **mesh** is one test (a word, a workspace, a service, a lab, a span
of days, a cost) and stands as a screen across the table. What it holds back
rests as dust in the **bay** before it; the rest goes on. What passes every
screen lands in the **pan**, which is most of the window.

```
 hopper │ bay ║ bay ║ slot ┆ the pan
  all   │     ║     ║ next ┆   assay strip   what it is made of, by service and by lab
  472   │ ▒▒  ║ ▒   ║      ┆   field         the kept grains, in strata
        │ ▒▒▒ ║ ▒▒  ║      ┆   list          the conversations: the real interface
```

- **The slot** is where the next mesh will stand. It is always there, so the
  pan does not jump sideways on a first keystroke. A draft fills it as you type:
  the grains move before you commit.
- **A bay pulls out as a tray**, beside the list: press a mesh's nameplate to
  see what it is holding and why. Turn the mesh over to keep those instead, or
  lift it out.
- **The assay strip** says what the pan is made of, by service (`via`) and by
  lab (`by`), each with its own mark. Every part is a mesh: press it and it
  stands up.
- **The field** draws the kept grains in strata: by day, week or month
  (the finest that fits what the committed meshes keep), by workspace, by
  service or by lab. A stratum's label is a mesh too. Grain size is the
  conversation's tokens; colour is the lab. Grains fly under the list, never
  across it.
- **The list** is the interface. Its rows grow as the count falls: dense rows
  among many, taller ones with the matching passage among a few dozen, slabs
  among a handful. Its columns give way as meshes take the pan's room; the
  title never does.
- **A conversation opens inside the pan.** The list folds to a rail, the kept
  grains line up as a spine beside it, and the sift stays where it was. The
  conversation is a sieve of its own: what was asked and said always passes;
  thinking and tool calls are folded to one line until their layer is switched
  on (`thought`, `tools`, one family of tool, `failed`). Its **core** is the
  whole conversation edge on, a column a turn. A tool call opens to what it was
  given and what came back. Labels go on and come off here.
- **The assay** (`/assay`) weighs whatever is in the pan: six figures, day by
  day or week by week, by service, lab, model and workspace, when in the week,
  how big, labels, tools, the heaviest. Every named line is a mesh.

| You write | It keeps conversations that |
|---|---|
| `sqlite migration` | mention every word (each as a prefix); quote a phrase to match it exactly |
| `in:siftd` `ws:siftd` | are in that workspace |
| `via:codex` `by:anthropic` `model:fable` | ran in that service, were made by that lab, used that model |
| `tag:review` `#review` | carry that label |
| `7d` `24h` `2w` | started within that long |
| `on:2026-11-20` `on:2026-W47` `on:2026-11` `2026` | started on that day, week, month, quarter or year |
| `$>5` `$<1` `tokens:>1m` `turns:>10` | cost, weigh or run that much |
| `-in:bench` | fail the test: a leading `-` turns any mesh over |

The stack lives in the address on every route (`/?m=in:siftd|sqlite`,
`/c/<id>?m=…`, `/assay?m=…`), so a sift survives a reload, can be sent, and is
still there behind a conversation.

Keys: `/` focuses the field, Return stands the mesh up, Tab picks through the
suggestions (Return then takes the picked one), Backspace on an empty field
lifts the last mesh, the arrows walk the list, Return opens the selected
conversation, Escape steps back out, `?` shows all of this. In a conversation
`j`/`k` move by turn, the arrows step to the neighbouring kept conversation,
Space and Page Down scroll, and Escape returns to the pan.

Writing a mesh that is the opposite of one already standing turns that one
over. A mesh that looks like a filter but does not parse (`on:banana`) is read
as words and says so on its nameplate.

A window narrower than 900px gets the same sift as a page: the meshes are a
strip of chips, the pan is the list, a conversation takes the screen, and no
grains are drawn.

## How it is put together

| File | Holds |
|---|---|
| `app.contract` | The table: the bar, the hopper, bays and screens, the slot, the pan, the grain layer, the tray, the keyboard, and the routes. |
| `parts.contract` | The two type styles, and a conversation as one row at each size the pan shows it. |
| `reader.contract` | A conversation inside the pan: its core, its layers, its turns, a tool call opened, its labels. |
| `assay.contract` | The stats page. |
| `marks.contract` | The service and lab marks as SVG paths. Generated by `tools/gen-marks.ts` from `lib/marks.ts` and `assets/marks/` (sources and licences in `assets/marks/SOURCES.md`). |
| `shapes.contract` | The seam: every shape a source answers with. |
| `app.tamber` | The palette: paper and ink, one accent for what is kept, a mineral tint per lab. |
| `app.ts` | Wiring only: the sources and the grants. |
| `lib/corpus.ts` | Loads every conversation once (`/api/v1/conversations?visible=opening,harness`) and answers each sift from memory. Only a text mesh asks the server. |
| `lib/mesh.ts` | The mesh grammar above. |
| `lib/table.ts` | The geometry: the only place a length is decided, so the columns and the grains land on the same numbers. |
| `lib/sift.ts` | The `sift` source: meshes, shares, rows, the tray, hints. |
| `lib/reader.ts`, `lib/transcript.ts` | The `transcript`, `callDetail` and `tag` sources; a conversation as events, layers, folds and strata. |
| `lib/assay.ts` | The `assay` source. |
| `lib/format.ts`, `lib/marks.ts` | Numbers and dates; which mark and name a service or lab goes by. |
| `MOTION.md` | The timing sheet: what moves, how long, on which curve, and what deliberately does not. Written before the build. |
| `server.ts` | A five-conversation stand-in for `siftd serve`, for the tests only. |
| `tools/` | A 20,000-conversation stand-in, a frame sampler and a screenshot tool (`tools/README.md`). |
| `app.test.contract`, `tests/` | Browser journeys; unit tests. |
| `assets/fonts/` | Ioskeley Mono and Newsreader, subset to Latin plus code symbols. Both are OFL; the licences sit beside them. |

Rules that are easy to break:

- **The list never animates.** Rows and counts are redrawn in the frame the
  answer lands. Grains explain; they may trail, they may not block. `MOTION.md`
  has the reasons.
- **Only the list and an open conversation are opaque** in the pan. The
  grain layer is drawn over the pan's ground and under its contents, and the
  pan's row passes pointer events through, so a grain can be hovered in the
  field and never covers a row.
- **Every control leaves the focus somewhere.** An action that removes the
  thing it was pressed on says where the focus goes next.
- **Grains keep the corpus's order** in the list the source returns, whichever
  pile they are in. A node that changes place in a list is re-inserted by the
  browser, which ends its transition, and then nothing travels.
  `tests/table.test.ts` holds this.
- **`lib/table.ts` decides every length.** A padding changed in a contract and
  not there puts the grains beside their columns.
- **The data module reads no clock.** Exact refuses it there; the launch time
  arrives as an argument (`with time.epochAtZero`).
- **Every request is same-origin.** `SIFTD_API` is unset in a real build. The
  tests set it to the stand-in, which is why `./dev ui` unsets it before building.
- **A source answers exactly its declared shape.** An extra field fails the
  resource: build each record field by field, and change `shapes.contract` in
  the same commit (`bun exact.mjs contract types app.contract -o app.contract.d.ts`
  regenerates the types).
- **A second top-level route is a tab**, and the router will not replace one
  tab's root with another's. The conversation and the assay are children of
  `home` for that reason.
- **Work in progress builds to `ui/dist.next`**, never `ui/dist`: Exact refuses
  an `--out` outside `dist` or `target`, so build to `target/next` and copy.

## Sanity checks (November 28, 2026)

Run against the build of this commit. "The archive" is a real one of 472
conversations over 21 days (a disposable copy, so nothing here wrote to it);
"the stand-in" is `tools/standin.ts`. Headless Chromium, 1440 by 900 unless
said. The checks were run by agents that did not write the code.

**1. The suites.** `./dev check --serve` and `./dev ui --test` are green: 260
unit tests and 18 browser journeys. The journeys cover the horizontal flow (a
draft in the slot, a mesh stood up, turned over, lifted), a tray, a
conversation inside the pan and its own layers, labels, the assay, a narrow
window, reduced motion, the keys (Tab through suggestions, Return on a
control) and the two failure pages.

**2. Keyboard, screen reader, reduced motion, without the decoration.**
Checked twice by independent agents with the accessibility tree and keys only
(no screen reader was run: that is the limit of this check).

- Every grain is out of the Tab order and hidden from assistive technology.
  From the field, the first row is the 19th Tab stop; a full cycle is 142.
- Return on a control is that control's. The arrows walk the list from the
  field and a `role=status` line says the row; Return opens it.
- The pan has one level-1 heading; the list, a tray and an open conversation
  are named regions; a conversation's turns are headings with "Asked" and
  "Answered" under them; the assay's rhythm chart has a sentence.
- Focus goes into a tray and back to its bay, to a conversation's text when
  it opens (also from its address) and back to the field when it closes, and
  stays put or goes somewhere sensible after a lift, a turn-over, a label and
  a face change. Page Down, Space and End scroll an open conversation.
- Text contrast in light mode: placeholder 5.8, the plates 4.8 to 5.4 (all at
  least 4.5:1).
- With reduced motion no transition or animation runs (measured on eleven
  interactions). The framework's own press dim still fades; nothing moves.
- Known gaps: Shift+Tab does not walk the suggestions backwards (the key
  handler is given the key's name only); on a narrow window the suggestions
  are a strip that pushes the list down 37 px.

**3. Motion, by measurement** (`tools/sample.mjs`, per animation frame, timed
from the input). On the archive:

| Event | What was measured | Sheet |
|---|---|---|
| Typing a draft | rows redrawn once, 235 ms after the last key; grains ease; longest frame 50 to 67 ms | rows at once; travel up to 460 |
| Committing | the pan's edge eases 108 to 291 ms | 240 |
| Lifting | grains ease, last lands at 531 ms; one 117 ms frame | 460 |
| Arranging the field | grains ease, last lands at 418 ms | 460 |
| Opening a conversation | reader eases in; grains to the spine by 511 ms; one 117 ms frame | 220 / 460 |
| Closing | a cut: the reader is gone on the first frame | cut |
| A tray | eases 12 px in 150 ms; the pan and its grains stay still | 200 |
| The first pour | plays once, under the list, left to right | under 600 |
| Reduced motion | everything jumps or stays; nothing eases | none |

Every event still begins with one long frame (50 to 120 ms at 472 grains)
before anything moves: the grain layer's update. The sheet's "starts at 0" is
therefore "starts after one long frame". Lifting misses its budget by that
much.

**4. Independent critique.** Nine agents (Impeccable's critique, audit and
detector, its finish reviewer, a gridlines pass, a review against Emil
Kowalski's rules, an accessibility walk, a motion measurer and a first-time
designer) returned 137 findings; verifiers confirmed 125, refuted 4 and marked
8 as taste. The material ones were fixed and a further agent then tried to
break 22 of the fixes: 14 held and 8 held in part. Most of those parts were
then fixed (focus after a deep link under a word mesh, opposite meshes spelled
differently, the legend on a narrow window, a picked suggestion scrolled into
view and said); what was not is listed under "known gaps" above and here: the
assay page overflows sideways by a pixel or two, and at rest the hopper is a
Tab stop that does nothing. What was declined, and why:

- *The bays are dead space; the hopper and slot take 172 px at rest.* The
  brief asks for the sieve to run left to right with the pan as most of the
  window. The pan is 88% of a 1440 window at rest and at least 60% with six
  meshes.
- *The commit shake reads as "rejected"; grain travel of up to 460 ms follows
  every keystroke.* Deliberate, argued in `MOTION.md`: 3 px on a 10 px strip,
  and the grains never block the list.
- *The phone loses the sieve.* A narrow window gets the list, the meshes as
  chips and the tray as a page. A table 390 px wide would leave the pan no
  room.
- *Small capitals above headings; the paper palette.* The instrument's
  engraving, kept.
- *Functional text under 11 px.* The plates are 10.5 px tracked capitals at
  4.8:1 or better. The 8.5 px note is gone; the 9 px chart ticks remain.
- *Press feedback and hover washes are the framework's, not the sheet's.* The
  sheet now says so.
- *The spine of grains does not line up with the rail's rows.* It is a map of
  everything kept, not of the rows on screen.
- *About a quarter of conversations have no title of their own.* Slash-command
  wrappers are now read (`/goal …`), but 113 openings are a harness's preamble
  that the server cuts at 240 characters before the request begins. Those rows
  go by their workspace. The fix is in `fetch_opening_prompt_texts`, not here.
- *Label everything in the pan; rename and delete labels.* Not built: a bulk
  write to the archive wants its own confirmation design.
- *Lab colours for colour-blind viewers.* Jade and slate are close in
  deuteranopia. Every coloured thing also has a mark or a name beside it.

**5. A dozen conversations someone might look for** (the archive; targets
varied by age, workspace, service, model, cost, length, a word said inside,
no first prompt, near-identical openings, a date). All twelve were reachable.
Typed in full, the sifts took a median of 12.5 keystrokes (4 to 39) and ten of
twelve landed on the first screen. With a suggestion (a few letters, Tab,
Return) the long ones take 4 to 7. The two misses were the oldest of sixteen
in one service, and the seventh of sixteen under a loose time mesh: each needs
one more mesh. Rows now stay dense until twelve or fewer are kept, which was
the cause of one miss.

**6. Twenty thousand conversations** (the stand-in). The page loads and shows
rows in about 350 ms. The newest 2,000 grains are drawn and the field says so;
counts, the list and the assay are of all 20,000. The list still redraws
140 ms after the last key. The grains do not keep up: the layer's update
blocks for 330 to 450 ms on a sift or on opening a conversation, and the
travel then drops frames (10 of about 60 over 34 ms). It is usable and it is
not smooth. A lower cap or the canvas path would fix it; neither is done.

## Exact

Exact is pre-1.0 and has no packaged release: this app runs from a checkout,
by default the sibling `../../exact` (`EXACT` names another). It was built
against revision `bb94e796116ed257544b7bfa9d88bb4afd03af1b`; upgrade on purpose.
Its guide for agents is `docs/start-here.md` in that checkout, and
`bun exact.mjs contract vocab <name>` answers any name.

What this revision does on the web that shaped the code (measured with probe
apps before the build):

- One layout persists across routes: nothing remounts, so the table, the
  grains and their running transitions survive opening a conversation.
- Transitions run on translate, scale, rotate, opacity, colours, box-shadow and
  a numeric height. They are refused on width, flex, left, filter and
  clip-path, which is why the pan's edge is its own translated line and the
  grains are 10px boxes moved by translate and sized by scale.
- A spring costs about 1.3 ms of main thread per node per commit; a CSS easing
  costs nothing. The first version's springs looked unplayed for that reason.
  Every curve here is a CSS easing.
- CSS-eased translate holds 60 fps to about 2,000 nodes in isolation and
  drops frames at 5,000, so at most 2,000 grains are drawn (the newest) and
  the field says so. Counts, the list and the assay are always exact.
- **No `-exact-layout-transition` on a page with the grains.** A profile of
  this app found that one such transition (on the assay strip's segments) made
  the framework flush style and layout around every update and call
  `getAnimations()` on every frame, re-ticking every flying grain: a lift at
  20,000 conversations took 1,739 ms with it and 420 without. There is none
  now.
- **A grain must not keep a finished animation.** The first pour's animation,
  left on each node, stops the browser moving that node's transitions off the
  main thread. A `poured` state drops it after the pour.
- What is left of the long frame is the framework's own writes (about 200 ms
  per sift at 2,000 grains: a remove, a set and a read-back per new
  `translate`) and the compositor's 2,000 layers. That needs fewer grains or
  one drawn surface, not another attribute.
- Markdown is rendered by a WebAssembly module, so `siftd serve --ui` adds
  `'wasm-unsafe-eval'` to its Content-Security-Policy (and only then).

## Not here yet

- **Live sessions.** The server has no JSON route for them.
- **Sub-agent links.** A conversation that spawned others does not say so: the
  API does not serialise the link.
- **Sign-in.** The UI sends no token. It works against `siftd serve --no-auth`
  or a server with no `[serve.auth]`; against an authenticated server every read
  is refused and the page says the archive is not answering.
- **Packaging.** `ui/dist` is not in the wheel. Shipping it means either
  committing the build or giving CI an Exact checkout.
- **Every grain past 2,000.** The data module's canvas could draw 20,000, in
  one colour and without the travel; it is not used.
