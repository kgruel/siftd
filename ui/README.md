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
of days, a cost, a meaning) and stands as a screen across the table. What it
holds back rests as dust in the **bay** before it; the rest goes on. What passes
every screen lands in the **pan**, the field at the end of the table.

On a wide window the whole sieve is one full-width **stage** under the bar,
about 240 px tall, with every part on one floor line at eye level. The list sits
below it at the full width of the window.

```
 stage (about 240 px, one floor line)
 hopper │ bay ║ bay ║ slot ┆ the pan: the field
  all   │ ▒▒  ║ ▒   ║ ╎    ┆   beads in mounds, or the plate
  472   │ ▒▒▒ ║ ▒▒  ║ ╎    ┆   (a bay's grains pile on the floor, against its wire)
 ────────────────────────────────────────────────────────────────────────────
 list (full width)           the conversations: the real interface
 tray (when a bay is open)   opens below the stage, at the left; the list moves aside
```

- **The hopper** is compact, about 56 px: the count of every conversation. Then
  come a bay and its wire screen for each standing mesh.
- **The slot** is where the next mesh will stand, a dashed wire. A draft fills it
  as you type: the grains move before you commit. With no mesh standing there is
  no empty lane: the hopper and a slim slot wire, then the field.
- **A bay shows its catch.** 35 or fewer held are beads poured against the bay's
  wire, the dearest at its foot. More are a sediment mound the bay's width,
  rising without a plateau to a rounded crown by the wire, stacked by lab (the
  commonest lowest), with 8 to 12 of its costliest along the crest as jewels.
  Its strata read as sediment: a faint bedding line along each contact and one
  faint contour inside each band thick enough to hold one, read as a section's
  lines; what a bay holds casts nothing and is a flat body with its lab in the
  line: by Day each band one flat fill of its lab's ore, matte; by Night the
  unexposed paper of the print, one tone for every lab, its crest, each contact
  and each bead's rim drawn 1 px in its lab's ore, so the lit ores are what is
  kept and a bay still says which labs it holds. Height follows the catch: a pile grows with
  its count up to a cap, and a mound starts at that cap and grows on a log of
  what it holds to the bay's full height at everything. The readout says what
  the priced part cost (`$X`, with `held` only when every bay has room for it,
  and the commonest labs' marks), or `–` when none of it is priced. On `PLATE`
  the catch lies on its side against the wire at its cost heights, the costliest
  seated on it at their own height, and the readout stays at the bay's top,
  under the nameplate, with its jewels kept clear of it, lab marks included.
- **Ghost arcs.** Hovering a bay, or focusing its lift button, shows where its
  grains would really go were it lifted: up to 200 of them, shared among the
  destinations in proportion. Each is one parabola from the catch, its apex
  higher the farther it sails, and the arcs bound for one place fan their apexes
  by rank, so none runs along a shared ceiling. Each lands as a small ghost bead:
  in a short talus along the crest of the next bay that would hold it, or in the
  pan as it is arranged. On `WHERE`, `VIA` and `BY` the beads pile at the
  compartment's own pitch, continuing its column, and every pile carries its
  true `+N`; there is no pan total there. A downstream bay carries its count
  (`+237`), and so does the pan on `WHEN` and `PLATE`, where those older or newer
  than its clock land in a small talus in the gutter past that edge, under
  `N EARLIER` or `N LATER`. Counts above 9,999 are grouped (`19,691`).
- **What runs now lies over the list.** While an agent session is running on
  the machine siftd serves from, a lane between the stage and the list has a line
  for it: whose turn it is, what it is in, its sub-agents as diamonds. `YOUR TURN`
  comes first, then `WORKING`, then `QUIET`. A state says what the log shows and
  no more: `QUIET 6M` is a call that has not come back, not a verdict; `GREW 2M`
  is all that is known of a tool that does not record the end of a turn; `DONE` is
  a run that a program asked for (`claude -p`, `codex exec`), which waits for nobody.
  A standing sift narrows the lane, and its head says how many it holds
  (`1 WORKING, 2 HELD BY THE SIFT`). The lane has a line for each session it has when
  the list is drawn, three at most (two when narrow), and keeps that room until the
  list is drawn again: one that starts meanwhile takes a blank line, or is counted in
  the head and shown by `N MORE`; one that leaves leaves its line blank. Press a
  line and the reader opens at the session's foot and stays with it while the foot
  is in sight; from anywhere else it counts (`3 NEW BELOW`). Opened from words or a
  meaning it stands at the match instead, with one key to the foot. `RESUME` is not
  offered while a session is in the lane, waiting or not: a log does not say that
  its process has ended, and two on one session would write over each other. A running
  conversation's grain wears a moss ring.
- **What waits for you is said everywhere.** The bar has one key, `1 YOUR TURN`, on
  every page, while a session waits for you that you have not opened since it began
  to; it, or `g`, opens the one that has waited least, at its last words, and then the
  next. The tab's title carries the count, `(1) siftd`, so a tab behind others says it
  too. A session that already waited when the page was opened counts for its first
  15 minutes; one that comes to wait after that counts until you open it or it goes on,
  also once it is off the lane. What you opened is kept in the browser, nowhere else.
- **A bay pulls out as a tray**, below the stage: press a mesh's nameplate to
  see what it is holding and why. Turn the mesh over to keep those instead, or
  lift it out.
- **The assay strip** says what the pan is made of, by service (`via`) and by
  lab (`by`), each with its own mark. Every part is a mesh: press it and it
  stands up. It shows the shares that fit whole, then one `+N` for the rest
  (named to a screen reader; not pressable, so type `by:` for them).
- **The field** draws every conversation, none left out, on Canvas 2D surfaces
  in the stage. At 1,200 kept or fewer a grain is a bead (a diamond for a
  sub-agent, hollow when unpriced), sized by tokens and coloured by lab, and
  beads are poured into mounds on a true clock (`WHEN`): x is time. Above that,
  on `WHEN`, the field is a smoothed horizon stacked by lab with a crest, and the
  costliest 60 to 120 float just above the ridge as jewels and follow it. A
  second arrangement, `PLATE`, puts start time across and log cost up, a dashed
  line along each cost decade at the height its label names; each
  conversation's duration is a fading trail behind it and its sub-agents hang
  from it. Strata by workspace, service and lab remain (`WHERE`, `VIA`, `BY`; at
  a normal count each compartment's beads lie in offset rows; when a mesh holds
  grains of a value the pan has none of, room for a `new` compartment is kept at
  layout time, right of the last and never over `OTHER`). Above 1,200,
  `PLATE`, `WHERE`, `VIA` and `BY` are still small squares. A stratum's label is
  a mesh too, and the ruler names the year where the clock crosses one. In dark
  mode the heaviest glow, the light laid beneath the stone so it keeps its lab's
  ore.
- **Flight is weighed.** Cost is mass: a dear conversation is slower to move and
  settles harder than a cheap one. The screens are weir fins drawn on the
  canvas, their openings the mesh's weave, and they bow where grains strike.
  Hovering the field opens a **time loupe** and a card for the grain under it,
  ringed in its own shape inside a pyrite reticle, a leader from the reticle to
  the card's corner; under the loupe the grain drops a crosshair to the ruler
  (and on `PLATE` to the cost scale) with its reading stamped there, on the
  floor's own ground 2 px clear all round; a ruler or scale label it lands on is
  hidden whole while it is there, never cut (the ruler's names are painted over
  on the loupe's canvas in the floor's tone, `floorOf`, so a pointer move
  restyles nothing; the plate's few scale labels are hidden by the view). The card's
  size is counted from its lines and it never cuts its own text. Over the dense horizon the loupe is a
  pane of glass that shows every real conversation under it as a bead, with the
  horizon's crest running on through it; it rings a bead only where the reticle
  stands whole inside it (`PANE_CLEAR`, 23 px in from either edge), so the
  pane's edge, clamped at the gate, never runs through the ring. Dragging on the field is a **brush**:
  it writes a date range (`on:A..B`) into the draft. Sound is opt-in (the
  `quiet`/`sound` switch in the bar), quiet, and generated by
  `tools/gen-sounds.ts`. On a window narrower than 900px the field is a strip.
- **The list** is the interface. Its rows grow as the count falls: dense rows
  among many, taller ones with the matching passage among a few dozen, slabs
  among a handful. Its columns give way as meshes take the pan's room; the
  title never does. A conversation and the sub-agents it ran that are kept fold
  into one row (a swarm); the row opens and closes in place. Conversations a
  machine launched one after another fold the same way (a run, `×24`): the same
  service, the same project, the same first 60 characters, three or more, each
  begun within 30 minutes of the one before, none with a parent or sub-agents
  (`RUN` in `lib/list.ts`). What a run is does not turn on the sift; what folds
  is the kept of it, three or more (`×3/34`), and it stays folded however few are
  kept. Every row is in reach of a scroll and of a key, and only those near the
  screen are mounted (about 40 of 21,000). The rows are a `list` of `listitem`s with `aria-level` 1,
  or 2 for one folded under another, each one Tab stop and numbered in the whole
  list for a screen reader. An unknown cost is `–`, never a blank.
- **A conversation opens at the full width of the window.** The stage collapses
  to a slim full-width ribbon of the standing meshes (each with its count, its
  weave or mark, a held-versus-kept mini-bar, and flip, lift and press-to-inspect
  controls) and the sift stays where it was. The
  conversation is a sieve of its own: what was asked and said always passes;
  thinking and tool calls are folded to one line until their layer is switched
  on (`thought`, `tools`, one family of tool, `failed`). It is laid out as a
  core log: the conversation is one lifted slab, and beside it, in a tray sunk
  into the floor, is its **drill core**: the whole conversation edge on, a bed a
  turn from the top down, as thick as the turn is heavy, its depth stamped
  every ten turns and the turn you are on marked by a pyrite line. Press a bed
  and the conversation goes to that turn. A tool call opens to what it was
  given and what came back. Labels go on and come off here.
- **The assay** (`/assay`) is an almanac of whatever is in the pan. The stage is the same slim ribbon there, and the plates take the full width. Its figure
  is the cache dividend. Then a token ledger that morphs between tokens and
  dollars when the basis changes; a five-stage flow (harness, lab, model,
  workspace, bill); a dot calendar of the days (Plate III; a day's dot stands
  clear of its numeral); a 24-hour dial; tools and failures; and workspace
  floors. Every named line is a mesh. The tables and notes sit behind closed
  disclosures. Its basis (count, tokens, cost) is three latched keys on the
  pan's title line. `/assay/card` is the same almanac struck as one
  certificate, with a hallmark, and `tools/card.mjs` saves it as a PNG; its
  colophon says what share of tokens is priced and "the rest unpriced".

| You write | It keeps conversations that |
|---|---|
| `sqlite migration` | say every word, in any of its forms, in one prompt or reply. A word you have not finished (`migr`) and one with a star (`sqlite*`) match what begins with them; quote a phrase to match it exactly |
| `~migration plan` | are near that meaning. It asks the server once, when you press Return, and keeps the server's order. A draft never asks: each search writes a row to the owner's search log |
| `in:siftd` `ws:siftd` | are in that workspace; a worktree (`…/siftd/.claude/worktrees/x`, `…/.worktrees/siftd/x`) is its project, and answers to its own name too |
| `via:codex` `by:anthropic` `model:fable` | ran in that service, were made by that lab, used that model |
| `tag:review` `#review` | carry that label |
| `tool:edit` | called a tool whose name contains that |
| `failed:edit` `failed:*` | had a tool of that name fail, or any tool fail |
| `shell:vcs` | ran shell commands of that kind (`git` reads as `vcs`; `*` is any) |
| `file:corpus.ts` `file:lib/corpus.ts` `file:ui/lib/` | read, edited or wrote a file whose path ends so, in whole segments and on any machine; a trailing `/` is a folder and all under it, and `*` stands for part of the last name (`file:*.sql`). A draft that names no recorded file yet holds nothing back |
| `wrote:corpus.ts` | edited or wrote it, not only read it |
| `branch:main` | were on a branch whose name contains that |
| `agent:explore` | are sub-agents of that type |
| `has:error` `has:agents` | had a tool error, or ran sub-agents |
| `is:subagent` `is:root` | are a sub-agent, or are not one |
| `is:live` | are running now, on the machine siftd serves from (the lane shows the ones not in the archive yet) |
| `7d` `24h` `2w` | started within that long |
| `on:2026-11-20` `on:2026-W47` `on:2026-11` `2026` | started on that day, week, month, quarter or year |
| `on:2026-11-10..2026-11-17` `on:2026-11-27T13:45..18:15` | started in that span of days, or of minutes (both ends inclusive) |
| `at:22` `at:21-02` | started in that hour of the day, or those hours (a range may wrap midnight) |
| `dow:mon` `dow:weekend` | started on that day of the week |
| `$>5` `$<1` `tokens:>1m` `turns:>10` | cost, weigh or run that much |
| `atlas:c7@5f1c9a` `atlas:412.4,455.3,…@5f1c9a` | lie in that place on the atlas, or inside that claim drawn on it (written by the sheet, not typed); drawn on another survey it keeps nothing and says `resurveyed` |
| `-in:bench` | fail the test: a leading `-` turns any mesh over |

The stack lives in the address on every route (`/?m=in:siftd|sqlite`,
`/c/<id>?m=…`, `/assay?m=…`), so a sift survives a reload, can be sent, and is
still there behind a conversation.

Keys: `/` focuses the field, Return stands the mesh up (a `~` mesh waits for it
and asks the server then), Tab picks through the suggestions (Return then takes
the picked one), Backspace on an empty field lifts the last mesh, the arrows
walk the list, PageUp and PageDown by a screenful, Home and End (with the field
empty) to its ends, Return opens the selected conversation, Escape steps back
out, `?` shows all of this. With a row selected and the field empty, Right
unfolds its swarm or run, Left folds it, and Left on a row inside one goes to
the row it folds under. In a
conversation `j`/`k` move by turn, the up and down arrows step to the
neighbouring kept conversation, and Escape closes a tool call, then returns to
the pan. On the assay Escape closes the floor opened last, then the next, then
returns to the pan.

Wave 2's keys. In a conversation (wide) `x` latches the X-Ray's log, and with
it on `[` and `]` step the cursor from one formation top (or sitting) to the
next; `j`/`k` and the arrows move it, and the readout follows. On `/atlas`, with
the sheet focused, `+` and `-` zoom (a step of 1.5, one glide), `0` is the
whole sheet, the arrows pan, `j` and `k` walk the loupe through the kept grains
in view (costliest first), Return opens the one under it and Escape comes back
to the same view and grain; Shift and drag, or `CLAIM` latched and drag, stakes
a claim; in the gazetteer the arrows walk, Return glides to a place and Space
writes it into the draft. The wheel zooms about the pointer; a drag pans 1 to
1.

Writing a mesh that is the opposite of one already standing turns that one
over. A mesh that looks like a filter but does not parse (`on:banana`) is read
as words and says so on its nameplate.

Under a word or a meaning every row says why it is there: the passage that
matched. The list is the newest first for a word and the best first for a
meaning; `BEST` and `NEWEST` change it, and the address keeps the choice
(`&o=best`). A conversation opened from there opens at that passage, with the
words marked, a tick beside every bed of the core that has a match, and
`MATCH 3 OF 7` in the head (`n` and `N` step through them, tool calls and
thinking included). Under a file every row says what was done to it (`edited 3×,
read 5× · lib/corpus.ts`), and a conversation opens at the first call that
changed it, else the first that read it, with that call open. A file on the page
stands its own mesh: `+n OTHERS` in the X-Ray's `FILES`, and `WHO TOUCHED IT` in
an open call. siftd knows the files that file tools named and no others, so the
tray of a file mesh says how many of those it holds worked on files that are not
recorded. `RESUME` copies the command that reopens the session in its
own harness, `REF` the one an agent reads it with.

A window narrower than 900px gets the same sift as a page: the meshes are a
strip of chips, the pan is the list, a conversation takes the screen, and the
field is a short strip of the grains instead of the stage.

## How it is put together

| File | Holds |
|---|---|
| `app.contract` | The table: the bar, the hopper, bays and screens, the slot, the pan, the field's canvases and the hover card, the tray, the keyboard, and the routes. |
| `parts.contract` | The type roles (`Stamp`, `Fact`, `Meta`, `Tag`, `Display`), the boxed key and its family (`Key`, `KeyButton`, `KeySwitch`, `KeyPick`, `KeyOpen`, `KeyLink`, `KeyGlyph`, `KeyGlyphSwitch`, `KeyAim`), the pixel glyphs (`Glyph`), a drawn keycap (`KeyName`), a plate's rivets (`Rivets`), the mark (`PanMark`), the loupe's card (`LoupeCard`, the pan's and the atlas's), and a conversation as one row at each size the pan shows it, with the swarm's gutter. |
| `reader.contract` | A conversation inside the pan: its slab and head, its drill core in its tray, its layer keys (the core's legend), its turns with their plugs, a tool call opened, its labels; and the Reader's own keys (`LayerKey`, `StepKey`, `ExportKey`). |
| `assay.contract` | The almanac and the specimen card: the plates' canvases, their tables and notes. |
| `atlas.contract` | The atlas (`/atlas`, wide only): the survey sheet in its neatline and its margin (Wave 2). |
| `xray.contract` | The Session X-Ray: the log in the slot only the wide Reader fills (Wave 2). |
| `live.contract` | What runs now: the lane and its lengths, the bar's key to what waits for you (`WaitKey`, and the room it is always given, `waitRoom`), and the reader's foot (`LiveFoot`: the sessions beside this one, and the bar that stands at the window's bottom). |
| `marks.contract` | The service and lab marks as SVG paths. Generated by `tools/gen-marks.ts` from `lib/marks.ts` and `assets/marks/` (sources and licences in `assets/marks/SOURCES.md`). |
| `shapes.contract` | The seam: every shape a source answers with. |
| `app.tamber` | The palette: concrete and Prussian slate by Day, the cyanotype bath and chalk by Night; pyrite for what is kept, moss the one living accent, a mineral ore per lab ("Identity", below). |
| `app.ts` | Wiring only: the sources, the grants, and the surfaces handed to `lib/field`, `lib/atlas` and `lib/plates`. |
| `lib/corpus.ts` | Holds every conversation and answers each sift from memory. The list is asked for as columns (`/api/v1/conversations?shape=columns&n=0`), and asked again when the page is come back to and every 20 s in view: siftd answers 304 while nothing was written, so the browser's own copy stands. An answer is an *edition*: one is shown, whole; a newer one waits until the view takes it (`pourNews`, `takeEdition`). Only a text mesh asks the server; a `~` mesh asks `/api/v1/search?mode=auto`, once, on Return. A sift never waits for either (`siftedNow`, `answerStack`; "Nothing goes blank", below). Every request goes through `send`, the one place a bearer is put on and a 401 is mended; a refusal is a `Refusal` (its `reason` is `signin` for a 401). |
| `lib/columns.ts` | What a conversation is here (`Conversation`), read from a row (`toConversation`) or from the columns (`decodeColumns`), and what it is called wherever one is named (`calledOf`: the server's title, else its agent's type, else its workspace; `tests/called.test.ts` has every surface that names one). Also which project a folder is of (`projectOf`, `baseName`): a worktree is shown and counted as its project; the full path is in the reader's head and in a tray. The encoder is the server's, `src/siftd/index/columns.py`; `tools/columns.ts` runs that file for the stand-ins and the tests, so there is one. `tests/columns.test.ts` holds the two readings equal over generated rows. |
| `lib/auth.ts` | Sign-in as the data module sees it: the bearer for a same-origin `/api/v1/` path and nothing else (`bearerFor`), one refresh after a 401 (`mend`), and the `signin`, `enter` and `leave` sources. The flow is siftd's `/static/oidc.js`, shared with the htmx UI and loaded by `app.json`'s head; this reads only its page global, `siftdAuth`. |
| `lib/mesh.ts` | The mesh grammar above. |
| `lib/table.ts` | The geometry: the only place a length is decided, so the columns and the grains land on the same numbers. Also where every grain rests: the mounds (`placeMounds`, `pour`), the dense horizon and its jewels (`horizonOf`), the bays (`pileBays`: `beadPile`, `mound`, `plateDrift`). |
| `lib/sift.ts` | The `sift` source: meshes, shares and the strip's `+N`, the tray, hints, a bay's readout and lift note (`readoutOf`); and `passages`, why the rows near the screen are here. |
| `lib/list.ts` | The list: which conversations fold under which row (a swarm, a run), how far down each row stands, and the rows round a scroll (`listRows`), which is all the view mounts. |
| `lib/field/` | The field: `sim.ts` (the mass-weighted springs), `draw.ts` (the surfaces: still, fly, the loupe's own, the narrow strip), `store.ts` (what a sift writes for the draw, by sequence number), `grid.ts` (hit-testing), `lens.ts` (the loupe, its reveal of the dense pan's real grains, and the nearest-grain rule), `strata.ts` (the one strata renderer: the dense horizon, a bay's sediment, the plate's drift, and their morph), `ghosts.ts` (where a bay's grains would land were its mesh lifted: the sample, the arcs, the counts), `clock.ts` (the time axis, the brush and the crosshair's reading), `palette.ts` (the field's colours, copied from `app.tamber`, one ramp a lab, and by Night the held paper), `card.ts` (the loupe's card: its facts, its counted size, where it stands), `sources.ts` (what the draw cannot say to the view: the card, the brush, the probe), `index.ts`. |
| `lib/live.ts` | From one answer (`/api/v1/live`), three things. The `lane` source is the board, whatever the sift: the ids for `is:live` and the rings, the open conversation's state, and what waits for the person (`waitsAfter`, `counted`). `drawLane` is called by the sift as it draws a list and says at once how many lines the lane has for it; while a mesh waits it is the drawing that stays. The board is first asked beside the list (`lookEarly`). The `running` source is that lane: the lines at their places (`placesOf`), their order and how it holds under a hand. And `getLively`, through which the reader asks for a conversation, from its log while it runs and from the archive otherwise. |
| `lib/search.ts` | Everything the UI asks siftd to find: what a word mesh is as a query (`ftsQuery`), which conversations hold it (`matching`) or are near a meaning (`nearTo`), a row's passage (`passagesOf`, asked for the ids of the rows near the screen, 40 at a time), and where the words are in one conversation (`soughtIn`; `passageIn` answers sooner, with the row's passage alone). |
| `lib/touched.ts` | Who touched a file: what a `file:` or `wrote:` mesh asks (`touching`: one answer has the ids and what each did, so a row says it in its first frame), the names offered for a draft (`askNames`, once a part), where in one conversation the calls are (`callsOn`), and the mesh a path on the page stands (`fileToken`). |
| `lib/reader.ts`, `lib/transcript.ts` | The Reader's sources: `cover` (its head from the listing, at once), `transcript` (its turns, from where the sift opens it), `sought` (answers when every match is known), `callDetail`, `copied` and `tag`; a conversation as events, layers, folds, matches and strata. siftd finds words in a prompt as the log has it; a match in nothing but a tag's name is on no page and is dropped (`inSight`). |
| `modules/web/` | The page module, for what only the page can do: `words.js` finds the words in a text, and `index.js` marks them in the transcript with CSS highlights (no node changes, so Markdown, code and links stay as laid), brings the match to the window, and writes the clipboard and says whether it could; `list.js` gives the list's mounted rows their place in the whole list for a screen reader, and keeps the row under the hand still when rows above it grow. |
| `lib/assay.ts` | The `assay` source. |
| `lib/atlas/` | The atlas: `place.ts` (the place card's facts, the labs row, the title block's room), `data.ts` (`/api/v1/atlas` loaded once into columns under a `seq`, in sheet units, 0 to 1000 a side; the index grid), `view.ts` (the fit, zoom about a point, the clamp, the 160 ms glide), `relief.ts` (the density, the contours at doubling levels, the sun's side, the summits: each place's own peak), `names.ts` (where each place's name stands at a zoom, on open ground or a clearing, and which print at a view), `sheet.ts` (what the sheet keeps of a survey: the relief, the hit grid, the cost steps, the point-to-corpus map), `draw.ts` and `draw-sizes.ts` (the two canvases and a grain's drawn size), `lens.ts` (the loupe's pick and its threads), `claim.ts` (a drawn claim and its papers), `sources.ts` (`atlasView`, `atlasLens`, `atlasProbe`), `mesh.ts` (the atlas mesh: its token, its found set, its plate), `index.ts` (its canvases). |
| `lib/xray.ts`, `lib/files.ts`, `lib/related.ts`, `lib/lineage.ts` | The X-Ray's log (`turn_metrics` from the Reader's own base fetch: the tracks, the tops, the sittings, the readout) and the bore's papers: `/files`, `/related`, and the swarm (`lineage.ts`: the corpus's `parent` and `kin`, drawn as a bore). |
| `lib/economy.ts`, `lib/alluvial.ts`, `lib/days.ts`, `lib/dial.ts` | The almanac's numbers, with no clock and no drawing: the cache dividend and token ledger, the five-stage flow, the dot calendar, the 24-hour dial. |
| `lib/plates/` | The assay's canvases: one file a plate (`one.ts` the ledger, `flow.ts`, `time.ts` the calendar and dial, `swarm.ts` the floors), `card.ts` the struck certificate and its hallmark, and what they share (`frame.ts` a plate's crop margin, corner marks and scale; `ink.ts` the section hatches and the type; `glyphs.ts`, `ease.ts`, `palette.ts`, `store.ts`). |
| `lib/opening.ts` | A prompt, a harness's wrapping taken off. The reader shows a whole one told apart (`spokenIn`): the person's words, a command as it was typed (`/effort med`), and under them what the harness said, folded when it is long; a tag the person wrote about stays as written. A search's passage is one line of what may be cut (`cleanOpening`). A conversation's title is not made here: the server sends it (`conversation_title`, `src/siftd/index/_rules.py`: the name a person gave it, else the harness's, else its opening when that says something, else the task its parent gave it, else nothing). |
| `lib/format.ts`, `lib/marks.ts` | Numbers and dates; which mark and name a service or lab goes by. |
| `lib/type.ts` | The four type roles' font stacks for the canvases, and their advance tables, so the data module can lay out text it cannot measure (`sansWidth`, `monoWidth`, `stampWidth`). |
| `MOTION.md` | The timing sheet: what moves, how long, on which curve, the flight's mass and springs, and what deliberately does not. |
| `server.ts`, `server-wave2.ts`, `server-live.ts` | A five-conversation stand-in for `siftd serve`, for the tests only. A journey that needs a big pan posts `{"n": N}` to `/__fixture` and reloads: N more deterministic rows until it posts 0; `"run": K` adds K a machine launched alike. `POST /__fault {"list": …, "search": …}` holds an answer back (`"hold"`), refuses it (`"fail"`), answers the list as an older siftd does (`"rows"`) or answers (`""`). `server-wave2.ts` answers Wave 2's routes for its five rows; `POST /__index {"on": false}` takes the index away so a journey can reach the empty sheet. `server-live.ts` holds a script of running sessions: `POST /__live {"step": "working"}` puts them in a step of it. |
| `tools/` | A 20,000-conversation stand-in (`standin.ts`, with `standin-atlas.ts` and `standin-detail.ts` for Wave 2's routes, and `standin-search.ts` and `standin-files.ts`, how both stand-ins search and say who touched a file), `check-wire.ts` (does any server answer Wave 2's wire: GET only, names, types and invariants), a frame sampler, a screenshot tool, the specimen card's PNG saver (`card.mjs`) and the sound generator (`gen-sounds.ts`); see `tools/README.md`. |
| `app.test.contract`, `live.test.contract`, `pour.test.contract`, `tests/` | Browser journeys (the last: how the corpus comes, and comes again); unit tests (the field's are `tests/field-*.test.ts`, each named for what it protects, on one kit of fixtures: `field-kit.ts` and `field-canvas.ts`, a canvas that remembers what is on it). |
| `assets/fonts/` | Static cuts of the four roles, each with its SIL OFL 1.1 licence beside it ("Identity", below, says where they came from and what was done to them). |
| `assets/brand/` | The mark: `siftd-mark.svg` (the 64 px master) and `favicon.svg` (the 16 px snap under 24 px, the master from 24 px; follows the scheme). |
| `assets/sounds/` | The generated one-shots (`tools/gen-sounds.ts` writes them): grains landing, a mesh stood up, lifted or turned, a conversation opened, the brush. `assets/sounds/README.md` lists them. |

The server side it relies on: `shape=columns` on the conversation list,
`/api/v1/stats/economy`, `/api/v1/workspaces/{id}`,
`/api/v1/tags?visible=activity` and `/api/v1/search?mode=auto` (and `ids` with
`view=passages` for the rows' passages and `view=hits` for one conversation's
matches); for Wave 2, `/api/v1/atlas`,
`/api/v1/conversations/{id}/related` and `/files`, and `visible=metrics` on a
conversation; for a file, `file=`, `wrote=`, `files_recorded=` and
`fields=id,touched` on the conversation list, `file=` and `wrote=` on `/files`,
and `view=files` and `view=wrote` on the search; for the lane, `/api/v1/live` and `/api/v1/live/{id}`. A server
without them still answers the rest: the atlas then says nothing is surveyed, the
X-Ray has no rows, and there is no lane.

Rules that are easy to break:

- **Nothing goes blank.** The page is its frame from the first commit, every
  part at its true size (`counted`, the last total this browser saw, sizes the
  hopper; `laneRoom`, the lane's lines in the last list, its room), and `sift`
  answers at once, always. While a mesh waits for the
  server the last whole answer stands and the mesh's own plate says `asking`;
  when the server has answered, `answered` changes and `sift` is asked again.
  An `await` in `sift`, or a gate on a resource around the page, breaks this.
  A later ask that fails says so under the hopper's key and changes nothing.
  An answer that is not columns this page reads is a failure too (`Unread`,
  `lib/columns.ts`): the page says whether siftd or the page is the older, and
  does not ask again by itself.
- **Rows never move under a hand.** A newer corpus is taken at once only when the
  list is at its top and no row is selected, pointed at or open; otherwise the
  hopper says how many wait and a press takes them. In the field a body
  belongs to a conversation, not to a place in the corpus (`reseat`,
  `lib/field/sim.ts`): the news falls from the hopper and nothing else stirs.
- **The list never animates.** Rows and counts are redrawn in the frame the
  answer lands. Grains explain; they may trail, they may not block. `MOTION.md`
  has the reasons.
- **Grains are drawn only in the stage.** The list sits below it at the full
  width of the window, so no grain crosses a row.
- **A count is written one way.** Whole to 9,999, grouped by thousands above:
  `grouped` in `parts.contract` (and `plural`, which uses it) in the view,
  `group` in `lib/format.ts` for a width the data module counts. The bar's room
  adds a comma's advance for each, read from the font. A count before a stamp
  (`monoW`) has a whole-pixel room so the stamp starts on a pixel at 1x. A
  nameplate holds its widest kind (`not used tool`, 13 stamped letters) whole:
  that is why a bay stands 124 px at most (`UNIT_MAX`).
- **A build's exit code is the check, not a grep for "error".** Exact's
  `lower-attr-value` failures print without that word (a `calc()` in a gradient
  stop is one) and leave the old build in place.
- **Every control leaves the focus somewhere.** An action that removes the
  thing it was pressed on says where the focus goes next.
- **Squares are `fillRect`.** Never build one long path of closed subpaths (a
  batched `rect()` is lowered to them): Chrome's `closePath` is linear in the
  path's length, and 20,000 squares took 3 seconds. Circles cost seven times a
  square; the beads are the exception because they are few.
- **A canvas needs `width`, `height` and `min-height=0`.** `position="absolute"
  inset=0` alone leaves it 300 by 150, and without `min-height=0` Exact's
  `min-height: min-content` and a canvas's 2:1 ratio made the stage's 1440 by
  720 instead of 238. A resize is a new generation: a cleared bitmap and a
  fresh context.
- **The hover card stays mounted, in its wrapper, and `fieldLens` answers at
  once.** A node mounted among the table's own children makes Exact's sibling
  `:has()` rules restyle the whole table (about 11 ms at 20,000); an async card
  source made each pointer move two commits. The grain cursor is set on the
  pan's ground and the bays, never on the table: `cursor` is inherited, so
  changing it there restyled everything.
- **A row's styles are literals, or turn on its level alone.** Exact writes a
  computed style inline on every row as it mounts, unless every computed row of
  that node turns on one value (the level), which it lowers to a class per value.
  A lift mounts every row near the screen at once: a colour that followed
  `selected` on eleven facts, and a title weight that followed the row, were
  about 1,500 inline properties and 14 ms at 20,000 when that was 120 rows (`target/identity/reports/perf-lift-2.md`).
  A conditional class (`class=(c ? A : B)`) is lowered to the same inline rows. A
  tone that follows the selection is set once, on the row's link, and its facts
  take it as `color="currentColor"`.
- **A row's height is counted, not measured.** `ROW` and `narrowRow` in
  `lib/table.ts` say how tall a row stands; `lib/list.ts` adds them up to place
  every row it does not mount, and the boxes above and below the mounted ones
  are that tall. Change a row's padding, type or line height in `RowLine` and
  change it there, in the same commit. A narrow window's rows wrap, so theirs is
  close, not exact; the browser's own scroll anchoring takes up the difference
  (without it a narrow list may move a few pixels as it scrolls; not checked in
  Safari).
- **The list asks for its rows by number.** `sift` answers how many there are and
  a sequence number (`listSeq`); the view asks `listRows` for those round the
  scroll, a step (`ROW.step`) at a time, so a scroll is a commit a few times a
  screen and not every frame. The selected row stays mounted wherever the list
  is scrolled, because it may hold the focus.
- **A passage makes its row a line taller when it lands, and the row under the
  hand does not move.** `passages` asks about the rows near the screen, a page of
  40 at a time, and keeps what it finds (`keepPassages`); its number is an
  argument of `listRows`, so the rows are asked for again. What grew above the
  row pointed at, else the selected one, else the first in sight goes up instead
  (`modules/web/list.js`), at the top of the list too. With no hand on the list
  and the list at its top, the first row stays and the ones below it move down.
- **Exact's virtualized list is not used here.** It re-reads all 21,000 keys
  whenever anything one row reads changes (the pointer, the selection), and a
  pointer move cost more with it than with 120 rows mounted; and it puts its own
  `listitem` round each row, so the row's `aria-level` is lost.
- **The loupe's column index is linear.** A lift with the pointer at rest over
  the field asks the card (`fieldLens`) of the new answer in the same commit that
  redraws the list, so `lib/field/lens.ts` `columnsOf` counts the columns with a
  stable counting sort over the corpus's start order, not a sort per column.
- **The loupe's card is counted, not measured.** `lib/field/card.ts` (`CARD`)
  sets its padding, border, tier line heights and widths, and the view sets
  exactly those (`height=lens.h`): the leader on the loupe's canvas aims at the
  corner that count gives. Change one, change both, in the same commit.
- **A record reaches `draw` as a positional array.** Pass numbers, strings and
  bools, or a sequence number that names what the data module holds.
- **The draw cannot reach the view and cannot play a sound.** It has no channel
  back; what the view needs of the field (the card, the brush's span) comes from
  a source over the same module state (`lib/field/sources.ts`). Sounds are played
  from actions.
- **Resting grains are drawn `source-over`.** `lighter` burnt the peaks white in
  light mode; added light is kept for the heaviest few in dark mode. No stone
  carries a glint: the lit ore is the fill itself.
- **Held is a flat body; the lab is in the line.** A bay's band is one flat fill,
  no tone ramp (only the pan's horizon, kept matter, keeps its ramp): its ore by
  Day; by Night the paper (`PAPER`, chalk at 0.16 over the bath, the same for
  every lab) with its crest and contacts, and a held bead's rim, 1 px in its
  Night ore, no light added (`lib/field/strata.ts`, `palette.ts`).
- **Two shadow densities, by what casts.** What lies on the floor (a bead, a
  fin, and the wall seen through a fin's openings) casts `shadow` at 0.30
  (`CAST_ALPHA`); what stands in the chrome (a key, a slab) casts it solid. Two
  offset recipes, the slab's and the key's, and no third.
- **A `~` draft must not search.** Each search writes a row to the owner's
  search log, so a meaning is asked for once, when Return commits it.
- **Never query `/api/v1/search` against a real archive in development.** For
  the same reason. Use the stand-in.
- **`testId="grains"` stays on the first canvas, inside the wide branch**: a
  journey asserts it is missing on a narrow window. `testId="field"` is the text
  input.
- **`lib/table.ts` decides every length.** A padding changed in a contract and
  not there puts the grains beside their columns.
- **The data module reads no clock.** Exact refuses it there; the launch time
  arrives as an argument (`with time.epochAtZero`), and a draw's only time is
  `frame.time`.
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
- **The lane's room changes with the list or not at all.** The sift answers how many
  lines the lane has (`laneLines`) under a number for that drawing of the list
  (`laneSeq`), so both land in one commit; the same sift asked again (a letter, the
  window's width, a poll under `is:live`) is the same drawing and settles nothing. A
  person's key settles it at once (`settleLane`), and while the list is out of sight
  (another page, a hidden tab) it follows what runs. Do not derive the room from
  `running`: the list would move under a hand.
- **The board must not read the sift.** `sift` reads `lane.marks` for `is:live`, so a
  `lane` that took anything of `sieve` would be a resource that reads itself, which
  Exact refuses only when that mesh stands. What needs both is `running`'s.
- **A poll that is told the same must draw nothing.** The board is asked every two
  seconds on every page (`lanePoll`; every 15 while the page is hidden, for the title's
  count, `laneGlance`; never once a server has said it does not read its logs). `lib/live.ts` then answers the same object, and Exact
  commits nothing. So an answer holds no clock: the server counts whole minutes, and
  a duration that ticks would redraw the page each time. News that arrives in the
  middle of a flight waits for the next poll, for the reason below.
- **No timer may change the App's state just to end a flourish.** A state change
  in the middle of the grains' flight splits the field's step into stalls (and
  the journeys' `clock +N` jump past `MAX_DT` with it), so they land late. The
  strike's cooling is CSS alone for that reason.
- **`::placeholder` takes a colour only**, and on `sunk` it is `ink.soft`
  (`ink.mute` on `sunk` is Lc 58 by Day).
- **Do not edit a contract while the journeys run**: each test checks the build
  is fresh, and an edit leaves the run reporting nothing.
- **A token inside a computed gradient is written bare** (`ink.soft`, not
  `var(--ink.soft)`). The build folds a literal's `var()`; a computed string
  keeps it, the browser refuses it, and the background is `none`. A computed
  `clip-path` is refused too unless it is `path()`, `url()` or `none`: the
  core's wash was cut to its bed by an `inset()` and washed every bed instead,
  so it is a window placed by `top` and `height`.
- **A refused style is said only in the runtime's journal** (`invalid <row>
  value …; unset`, `… trapped …; unset`, `unset <row>: … is not a value it
  takes`), and the build passes. The field's probe reads the journal
  (`probed.refused`, `lib/field/sources.ts` `refusedStyles`) and two journeys
  expect it empty after the pan, a sift, a conversation's core stepped through
  (wide and narrow) and the assay. A computed length that can go negative
  while its data loads (`crop - 7`) is one: hold it at zero.
- **One moving box among many siblings restyles them all.** Exact's sibling
  `:has()` rules re-run on every sibling when one's inline style changes, so
  the core's pyrite line lives in a box apart from its sixty beds.
- **A transform must not reach past the content's foot.** A translated box
  gives `main` room to scroll, and a `scrollIntoView` (j, k) then scrolls the
  bar and the ribbon away. The core's line is framed above the core and moved
  down into it.
- **A long run of small things to press is views with `press`, not buttons,
  and is laid when it is first pointed at.** Each Exact button brings its button
  machinery (inline custom properties, `:has()` rules): sixty of them made
  opening a conversation a third dearer, and even sixty bare boxes cost the
  opening frame 5 ms. So the drill core opens painted, every bed's solid and
  flat bands the stops of at most four gradients on one element
  (`lib/transcript.ts` `coreArt`), and its beds are laid when a pointer first
  comes to it.
- **A token inside a gradient is named, not `var()`'d.** Exact refuses
  `var(--ink.soft)` inside `background-image` (the value is dropped to `unset`)
  and takes `ink.soft` itself; Plate I's legend swatches never drew their hatch
  until they named their inks so (`tests/plates.test.ts` holds them to the
  canvas's).
- **A plate draws nothing when nothing it shows changed.** A pointer move
  changes a plate's arguments on every event; `lib/plates/index.ts`
  (`unchanged`) keeps a signature of what each plate last drew and, for a draw
  asked by arguments alone, leaves the canvas's bitmap as it is. Put anything a
  plate's picture depends on into its signature.

## Identity: concrete and the bath

Day is poured concrete under one sun, upper left: what stands above the floor
casts a hard shadow down-right as long as it is high, and ink is Prussian
slate, never black. Night is the same print in its cyanotype bath: chalk line on
Prussian blue, nothing casts, and only what is kept glows (pyrite). Geometry
never changes between the two; only the material does.

**Tokens** (`app.tamber`; mirrored in `lib/field/palette.ts` and
`lib/plates/palette.ts`, whose tests hold them equal; `tests/identity.test.ts`
proves the pairs with APCA 0.0.98G-4g and the ores apart in OKLab):

| Token | Day | Night | For |
|---|---|---|---|
| `page` / `raised` / `sunk` | `#e3e5df` / `#f2f3ee` / `#d8dbd3` | `#0b1421` / `#121f31` / `#070e18` | the floor, a slab, a recess |
| `ink` / `ink.soft` / `ink.mute` | `#131f2e` / `#3d4b5c` / `#566270` | `#eaf0f6` / `#becde1` / `#a8bbd3` | text: body, secondary, quiet (all >= Lc 60) |
| `ink.faint` | `#8b949e` | `#415978` | hairlines and marks, never text |
| `line` / `line.soft` | `#bdc3ba` / `#cdd2ca` | `#213552` / `#17273e` | rules |
| `line.strong` | `#131f2e` | `#406291` | structural borders: a slab's edge, a key's |
| `kept` / `kept.ink` / `kept.wash` | `#ad7408` / `#7d5402` / `#e8dfc5` | `#f4be42` / `#f4be42` / `#2a2715` | pyrite: fills and large numerals / small text / the selected row |
| `moss` | `#4a6718` | `#9edcae` | the one living accent: text and hairlines, never a data fill |
| `shadow` | `#131f2e` | `#040810` | the one cast colour (a slab's and a key's offsets are `slab.*` and `key.edge`, equal to it by Day) |
| `key.on` / `key.on.ink` | `#131f2e` / `#e3e5df` | `#406291` / `#eaf0f6` | a latched key: ink and page by Day; the structural blue and chalk by Night, so a latch never outshines the pyrite (no canvas draws it, so it has no mirror) |
| `key.edge` | `#131f2e` | `#243b5c` | a key's 2 px offset: the sun's shadow by Day, a solid deep cobalt edge by Night |
| `slab.fill` / `slab.edge` | `#131f2e` ×2 | `#0b1421` / `#406291` | a lifted slab's 4 px offset (`Slab`, the pyrite-edged loupe's too): solid shadow by Day; by Night the displaced slab's 1 px outline in blueprint line with the bath inside |
| `ore.clay` / `ore.jade` / `ore.lapis` / `ore.slate` | `#bc533b` / `#1d716b` / `#2658a8` / `#6f7e8d` | `#e6836b` / `#54c6bd` / `#61a2ea` / `#77889b` | a lab, everywhere; never chrome |

Small text in pyrite is `kept.ink`; `kept` is for fills, borders and numerals
of 18 px and more. On a P3 canvas Night's ores and pyrite are pushed past sRGB
at their own lightness and hue (`p3Pushed`).

**Type** is four roles, one class each in `parts.contract`, so a face changes
in one line; `lib/type.ts` gives the canvases the same stacks.

| Role | Face | Contract | Canvas |
|---|---|---|---|
| UI and prose | Schibsted Grotesk 400, 400 italic, 500, 600, 700 | the root's face (no class) | `sans()` |
| Telemetry | Martian Mono 400, 500, 600 | `Fact` (11.5 px), `Meta` (10 px, names as written) | `mono()` |
| Stamps | Departure Mono 400 | `Stamp`, `Tag`, `Key` (11 px on a 12 px line, untracked) | `stampText()` |
| Display | Syne 700 | `Display` | `display()` |

- A stamp is 11 px (22 for a rare large one, never between: the face is a
  bitmap drawn for 11 px, a capital 8 px tall in a 7 px cell), untracked (the
  face keeps 2 px between letters), on a 12 px line, capitals and ASCII only.
  `STAMP_PX` and `STAMP_TRACK` in `lib/type.ts` are the canvases' and the
  counts'; `tests/identity.test.ts` holds the classes to them. A `·` between
  stamped words is `Fact`'s: split the text, as `PlateHead` does; "and" is `+`.
- A stamp is sharp only where its text starts on a whole pixel: first in its
  box, or after things of whole-pixel width (a key, a mark, a stamp, a fixed
  box; the loupe's `·` is a 6 px box for this). After proportional or Martian
  Mono text it starts on a fraction and the browser draws it soft (a tag after
  a title, `held` after a count). Contract cannot round a box's own width
  (`calc-size()` is refused), so a run of Martian Mono before a stamp sits in a
  box of whole pixels (`monoW` in `parts.contract`, `monoBox` in the Reader and
  the assay: 0.65 em a letter, rounded up), or the stamp goes first. A place
  given in percent can be rounded: `left=round(nearest, calc(…), 1px)` is taken
  (the narrow core's depth stamps). The canvases round their stamps' origins
  (`stampText`, the reading's tag).
- The data module cannot measure text, so `lib/type.ts` carries each face's
  advances (`tests/identity.test.ts` reads them back from the font files).
  What counts on a class's size or tracking: `READ_CHAR` and `READ_TRACK` (a
  bay's readout), `LABEL_CHAR` (the strata's names, `Meta`), `STRIP` (the share
  strip: names in Schibsted at 12 px, counts in Martian Mono at 11), `CARD`
  (the loupe's card, `Meta` and `Fact`; its eyebrow `STAMP_PX + 2`),
  `captionW` (the arcs' counts) and `READING` (the crosshair's tag,
  `STAMP_PX + 5`). Change a size and change its constant.
- Exact's markdown sets inline `code` in `ui-monospace, monospace` itself, so
  code in the Reader's prose is the system's mono, not Martian Mono.
- The cuts: from google/fonts (`ofl/syne`, `ofl/schibstedgrotesk`,
  `ofl/martianmono`, November 2026) and Departure Mono 1.500's release
  (github.com/rektdeckard/departure-mono; its OTF's outlines converted to
  TrueType, exactly, since every point is a whole design pixel), instanced to static
  weights with fontTools (Martian Mono at width 87.5, where every dense row's
  figures still fit their columns at 12 px; 100 overflows them), subset to
  Latin with the punctuation, currency, arrows, mathematical, box-drawing and
  geometric blocks a face has, keeping `kern liga calt ccmp locl mark mkmk case
  tnum pnum lnum onum zero frac numr dnom sups subs sinf ordn`. Martian Mono's
  cuts have five glyphs drawn for siftd on its advance, the symbols the app
  writes that no face had: `◆ ▾ ▴ ▸ ⑂`. Syne has no tilde of its own (its
  `asciitilde` is a raised period), so the cut of `Syne-Bold.ttf` leaves U+007E
  out and the display stack's Schibsted Grotesk draws it (commit `4e8f4c2e`).

**Slabs.** What stands 4 px above the floor (the loupe's card, a tray, the help
card) takes `class=Slab`, the pyrite-edged loupe too, one declaration that
never branches on the scheme:

```contract
style Slab
  box-shadow="4px 4px 0 -1px var(--slab.fill), 4px 4px 0 0 var(--slab.edge)"
```

A copy of the slab 4 px down-right in the edge, and over it a copy 1 px smaller
in the fill. By Day both are `shadow`, so it is the sun's solid offset; by Night
nothing casts, so it is the displaced slab drawn as a wireframe: its outline,
1 px of blueprint line, with the bath inside it. The slab's border, radius and
ground stay its own. Write no `4px 4px 0` by hand (`tests/identity.test.ts`).
There are two offset recipes and only two, the slab's and the key's (below): a
pyrite rim never gets a pyrite offset behind it.

**Keys.** A control in a box is the `Key` style: a 1.5 px `line.strong`
border, radius 2, the sun's `2px 2px 0` offset in `key.edge` (solid deep cobalt
by Night: a 1 px wireframe at 2 px doubles every key's edge at 1x), a stamp for its label. Exact's
`:active` takes paint only (no translate, no shadow), so the travel down the
shadow is each key's own pointer state (about 4 ms an edge at 20,000, measured;
the action is the button's `press` and never waits on it). Focus is Exact's own
ring, a solid 2 px line in AccentColor (`kept.ink`) 2 px out. `:checked` (from
`aria-pressed`) inverts a latched key. `aria-pressed` and `aria-expanded` cannot
be left out conditionally, so there is one key a semantics:

| Part | Is | Used for |
|---|---|---|
| `KeyButton(label, said, tip, tid, still, press)` | a key that presses | keep these instead, esc, try again |
| `KeySwitch(label, said, tip, tid, on, still, press)` | a switch, latched down and inverted while on | sound, the strata bank |
| `KeyPick(name, said, tid, on, still, press)` + face | one of a bank, latched down in pyrite while picked (`name` is its id) | the suggestions: Tab moves the latch, Return takes it |
| `KeyOpen(name, said, tip, tid, open, still, press)` + face | opens something; down in pyrite while open; `name` is its id, so the focus can come back | the help, a ribbon or strip chip's tray |
| `KeyLink(label, href, tid, current, still)` | a link in a box, latched while it is the page you are on | `pan` and `assay` in the bar, back to the sieve |
| `KeyGlyph(glyph, …)`, `KeyGlyphSwitch(glyph, …, on, …)`, `KeyAim(glyph, …, aim, unaim)` | 24 square, a pixel glyph for a face; the switch latches; `KeyAim` says when it has the focus | lift, push back; turn over (latched while turned over); a bay's lift, whose focus shows its arcs |
| `Glyph(name)` | `turn` (two opposed arrows), `lift`/`shut` (an X): whole-pixel rects in an 8 by 8 box (a capital's height), the stamp face's own grid | inside a glyph key |
| `KeyName(name)` | a key drawn, never pressed: a stamp in a 1 px box with a 2 px skirt, no shadow | the bar's hint, the help's keys, `tab` on a suggestion |
| `Rivets(tone)` | four 2 px squares 2 px in from a plate's corners | a bay's nameplate, a tray's front |
| `LayerKey`, `StepKey`, `ExportKey` (`reader.contract`) | the same box, travel and latch: a switch with a face and an id that sits flush when it has nothing to pass; a glyph key that sits flush when there is nowhere to step; a link key that opens a new window | the Reader's layer keys; before and after; export |

A component is inlined at every use, so a key with travel costs about 16 KB of
`app.js` a use (about 1 KB gzipped): `PanHead` (the stage's, with the strata
bank) and `PanTally` (the tally and the faces alone, for the assay and a narrow
window) are two components so the bank is compiled once, not four times.
`PanHead` and `Hints` are used inside the stage's lines, so they read `still`
from the App's `provide` instead of a prop.

**The chrome.** Right of the wordmark, on every route and in the same place,
`pan` and `assay` are a latched pair of keys (in a conversation `pan` is the
latched one and is Escape's way back). Below 900 px the bar is two rows
(`BAR_NARROW`): the mark and wordmark, the faces, help and the count (and the
sound key from 440 px, since a phone plays nothing), then the well at full
width, so the query keeps its room. The well is one component (`Well`) used in
either place. The bar's well is sunk into it (`sunk`, a 1.5 px rim, the sun's
2 px cast into it by Day), its rim pyrite while it has the focus; at its head
the `SIFT` die, a solid stamp on a latched key's ground at rest (`key.on`: ink by
Day, the structural blue by Night) and pyrite while a draft is live.
The count is the bar's one loud number, in Syne's tabular figures with its room
kept for the most it can be (on a narrow window `of N` stands under it, as on a
gauge). A bay's nameplate is a riveted plate bolted over the bay (a draft's is a
dashed outline, not bolted yet); while its tray is out it is the pyrite one, and
the tray, a drawer and one lifted slab, has a pyrite rule down its front. The
hopper's key sits flush until there is a mesh to lift. A mesh stood up or turned
over is struck: the die is driven 1 px into the plate and the nameplate comes
off it hot and cools (`MOTION.md`, "The strike"). With no mesh standing the
ribbon shows the slot's dashed wire and `no mesh standing`. Nothing in the
chrome wears a lab's ore; a note that a mesh is odd or failed is set in italic
`ink.soft`. A caption beside keys is never in the keys' stamp or boxed: the
strata bank has none (its group is named and titled), and `via`, `by`, `or`,
the bar's hint and a tray's `held by` are telemetry (`Meta`). Nothing a person
reads to act sits on a fixed stamp line: keys are 24 high with the stamp inside,
tags and plates are sized by their padding, so the stamp face can grow.

```contract
// A plain key that travels.
KeyButton(label="export", said="Export as Markdown", tip="", tid="export", still=still, press=exportIt)
// A latched switch.
KeySwitch(label=(soundOn ? "sound" : "quiet"), said="Sound", tip="", tid="sound", on=soundOn, still=still, press=toggleSound)
// A segmented row: one switch a choice, latched while it is the one.
row gap=6 role="group" aria-label="Arrange the field"
  KeySwitch(label="when", said="Arrange the field by when", tip="", tid="arrange-when", on=(arrange == "when"), still=still, press=byWhen)
  KeySwitch(label="plate", said="Arrange the field as a plate", tip="", tid="arrange-plate", on=(arrange == "plate"), still=still, press=byPlate)
// A key without travel, latched in pyrite (a primary key).
button press=go class=Key aria-pressed=on translate=(on ? "2px 2px" : "0px 0px")
  :checked
    background-color="kept.ink"
    border-color="kept.ink"
  text "go"
```

**The Reader** is a core log. The conversation is one lifted slab on the
concrete (plaster by Day, a slate-indigo plate in the bath by Night), lifted
4 px by the shared `Slab` recipe (the sun's shadow by Day, the displaced slab's
blueprint outline by Night), the Reader's only offset; nothing inside it is a card. Its head stamps
where you are (`242 OF 600 IN THE PAN`, the turn you are on counted on drums,
the service and the model with their marks), then the title in Syne and the
facts as one Martian Mono line. Its keys are boxed: before, after and back;
export; each label a latching key beside the key that takes it off; and the
layer keys, latched down while their layer passes, which are also the core's
legend, each carrying the hatch it lights. A turn's heading is a section line:
a plug cut from its own bed, `TURN 07` (pyrite for the turn you are on), its
time, then its calls and failures. What was asked is Schibsted 500 under a
3 px ink rule; what was said is plain 16 px prose, about 72 characters a line;
thought is true italic under a moss rule; a call is a line of telemetry on
`sunk`, its family stamped, and opened it is the log's selected row
(`kept.wash`, a 3 px pyrite rule).

The **drill core** stands in a tray sunk into the floor beside the slab (across
the top on a narrow window): `CORE` and its turn count stamped on the tray, a
bed a turn from the top down, each as thick as the root of what it holds and
never thinner than 0.4 of the average bed, the depth stamped every ten turns
(wider when beds are shared: past 60 turns neighbours share one), and a pyrite
depth line at the turn you are on. Inside a bed its kinds lie in the order a
turn runs, told apart by ink and hatch, never by a lab's ore: asked is solid
ink, said is ruled like lines of prose (the core's own ground), thought leans
in moss hairlines as its italic does, tools stand upright, a failure is a
cross-hatched notch cut into the core's edge (a failed grain's rim is notched
too). A kind the layers hold back is a flat matte band, as held dust lies on
the stage; turning its layer on lights its hatch. A failure is never red. At
rest the core is one painted element (what was asked, what is held back); a
lit kind, a notch and a depth stamp are laid only where there is one, and the
beds to press only when a pointer comes to the core, so a conversation opens no
dearer than before and a step lays nothing out.

**The assay** is a drafting table: a ground of tie holes every 14 px with a
small cross at every fifth crossing (an SVG pattern, painted once), and on it
one slab a plate (`raised`, a hairline frame, flat), so nothing of the ground
lies behind text. A plate's header is its numeral as the rare large stamp
(`PLATE I`, 22 px on a 24 px line) and its name at 11 px beside it. A plate's
figure stands `CROP` (14 px) inside its canvas, and the margin carries corner
brackets (5 px out, so 4 px clear of the figure's text) and a drafted scale
that measures the figure: Plate I a tick every tenth of the bar above, Plate II one over each
station, the days a tick every week (longer where a month begins), the dial its
own graduated ring. The billing kinds are an architect's section: poché
(uncached), a grey poché (output), 45-degree hatching (cache reads), courses
and cross-hatching (the writes), the concrete stipple of aggregate (reasoning),
each bar in a cut line; ink by Day, chalk on the bath by Night. The flow's nodes
are hard ink bars, its ribbons translucent with a 1 px edge by Day and a dim fill
with lit edges by Night. The dial is a surveyor's, with one pyrite needle on the
busiest hour. The certificate (`/assay/card`) is struck: a slab in a 2 px ink
border on its own ground, lifted 6 px with the offset drawn into the picture (by
Night a hollow outline in `line.strong`, since nothing casts), and a hallmark of
four punched cartouches: the maker's mark, the fineness (the cache share in
millesimal), the office (one fin a standing mesh, hollow when turned over;
`ALL` when none stands) and the date struck; a figure that is not known leaves
its punch blank. Its legends carry `via` and `by`. Its themes are `day` and
`night` (`paper` and `obsidian` still read). The page's hero is the same
certificate struck (`Struck`: the 2 px ink border, the 6 px offset in the slab
recipe's tokens, the hallmark in its foot from `hallmarkLayout`, in rows on a
narrow window, and the card's two legends right-aligned beside it, under it
where they do not fit: `legendOf` in `lib/plates/card.ts` decides how many marks
for both), the page's one lifted slab, which words its figures as the card does
(`at full price`, `97.0% cached`, `from cache 97.0%`); it stands 6 px short of the table's
edge, where the scroll would clip its offset. Every control on the assay is a
key, never a stamp: a table, the notes or a floor opens as a key latched in
pyrite while open, the hours and weekdays are switches latched while their mesh
stands, and none of them travels or eases: the press darkens the face and the
latch is a cut. They are pressed once in a while, and a component is inlined at
every use: measured here, a transition gated on reduced motion
(`transition=(still ? …)`) is about 13 KB of `app.js` a copy, the latch's
conditional colours and translate about 2 KB. At rest a figure's label is whole
or absent; only a morph fades one.

**The mark** is P1, the riffled pan: `PanMark(size=, state=)` draws it in the
text colour with a `kept` fleck; `state` is `kept`, `empty` (nothing got
through: no fleck) or `dashed` (siftd is not answering). The favicon is
`app.json`'s first `icons` entry: Exact's web build writes the page's
`<link rel="icon">` from it, one link without `sizes` (and refuses one in
`host.web.head`), so that one file holds both drawings and picks by the width
it is drawn at, with a media query in its own style: under 24 px the 16 px
snap (two riffles on the pixel grid), at 24 px and up the master's three
riffles, each in the scheme's ink and pyrite (measured as an image in
Chromium at 16, 20, 23, 24, 32, 48 and 64 px). The second entry, the 64 px
master, reaches only `manifest.json`.

## Sanity checks (November 28, 2026)

These were run against the build before Wave 1 (commit `94229167`). Wave 1's
are in the next section, "Sanity checks: Wave 1".

Run against the build of that commit. "The archive" is a real one of 472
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

## Sanity checks: Wave 1

Run against `ui/sieve` at `ea27708a`, the end of Wave 1, unless a number says
otherwise. "The archive copy" is a disposable copy of a real archive
(nothing here wrote to the real one); "the stand-in" is `tools/standin.ts` at
20,000 conversations. Headless Chromium, software raster, 1440 by 900.

**1. The suites.**

```sh
(cd ui && bun test tests)                            # the unit tests
flock /tmp/siftd-ui-journeys.lock ./dev ui --test    # the unit tests again, then the browser journeys
./dev check --serve                                  # the Python side, with the serve lane
```

At `ea27708a` 712 unit tests pass and none is skipped, and the 44 journeys in
`app.test.contract` pass. The journeys run against `ui/server.ts` on the fixed
port 8793, so when agents share the machine each takes the lock above first. A journey that needs a big pan posts `{"n": N}` to `/__fixture` on
`ui/server.ts` for N more deterministic rows (a bay of 36 or more, a horizon of
1,201) and posts 0 to put it back; the route exists for the journeys only.

**2. The independent judgment.** The build at `4e99dfe7` was judged by four
that did not build it: two Opus critics, one of material, light and spectacle
(19 findings, ids `M`) and one of truth and legibility (20, ids `T`); a Sonnet
gridlines and accessibility audit (6 major findings, all from before this pass,
and 18 minor; ids `A`); and a test writer (5 defects, ids `D`, pinned by 10
tests, skipped until each was fixed). The material verdict: the bays
"nearly", the ghost arcs "no" (truthful, but a bundle of cables with no counts),
the pan "nearly". The truth critic found three marks that said something false:
a bay's height was not monotone in what it held, the dense horizon sank to the
floor at "now", and an unknown cost showed as a blank. The director ruled on
every finding: accepted into a fix lane, declined with a reason, or deferred.

Accepted, lane A, truth and bays (merged in `4529899c`):

| Id | Fix | From |
|---|---|---|
| A1 | The horizon's smoothing renormalised at the clock's ends, so a busy last week stands at "now" | T2 |
| A2 | A bay's height monotone in what it holds: 35 or fewer a poured talus growing with its count, more a mound never lower than the tallest pile | T1, M12 |
| A3 | 8 to 12 crest jewels on every mound at uneven spacing; a fuller drift; each lab layer exact at the wire, wavering within ±8% | D1, D2, M6, T14 |
| A4 | `PLATE`'s bay: its jewels seated on the drift at their cost height, never demoted; its readout clear of the cost scale and the beads; no hairline up the wire | D3, D4, M14, T4 |
| A5 | Unknown cost is `–`: the list's cost cell, a bay holding only unpriced grains, `PLATE`'s unpriced gutter | T3, T4 |
| A6 | The ruler names the year where the clock crosses one | T9 |
| A7 | The dense pan's jewels float just above the ridge and follow it, not in a band of their own | M9, T11 |
| A8 | One readout format across bays: `$X`, with `held` only if every bay has room | M18 |
| A9 | A swarm's child never rests clear of its bunch (landed later, in `e59dc15e`, with its test on) | D5 |
| A10 | `WHERE`/`VIA`/`BY` at a normal count in offset rows, not a square grid; the new-strata zone set apart and labelled `new` | M7, T7 (parts) |

Accepted, lane B, light (merged in `d259b9ee`) and the arcs (merged in `2317c1c2`):

| Id | Fix | From |
|---|---|---|
| B1 | Ghost arcs: 200 sampled across the destinations in proportion, leaving the crest, the apex rising with distance and lower for the dear, one smooth grade, landing as ghost beads, a count at each destination, a gutter talus with `N EARLIER` / `N LATER` (revised by R1 to R8, below) | M1, M2, M3, T5, T6, T7 |
| B2 | The hover and selection ring takes the grain's shape; in the dense loupe it rings one revealed bead | M4 |
| B3 | Dark mode keeps hue = lab: the glow beneath the stone, one ramp a lab, the crest tinted by the stratum on top | M5, T15, M10, M17 |
| B4 | The dense loupe: beads on offset rows, a glass edge, the jewels crisp, the horizon's crest running through it | M8, T10 |
| B5 | The hover card never cuts its own text | T12 |
| B6 | A failure is a notch cut into the bead's rim | M11 |
| B7 | Display-P3 canvases: tried and reverted to sRGB ("Exact", below) | the builder |

Accepted, lane C, alignment and targets (merged in `9a8bd293`): the assay's
masthead and body share one right line (A M-1); the reader rail's fold caret is
centred on its row (A M-4); the bar's logo sits on the hopper's text line, and
at 390 px its count reaches the content edge (A M-2, M-3); `arrange-by` and the
fold carets have a 24 px hit area; the narrow nameplate's name says the held
dollars (A N-3).

Declined:

| Finding | Why |
|---|---|
| M2 (part): the arcs re-fan when the arrangement changes | The pointer must leave the bay to press the control, so there is no hovered state to animate between. |
| M15: opaque `PLATE` stones | The owner asked for luminous translucent discs there. |
| M19: obsidian as a textured material | Dark mode was approved as it stands. |
| M16: tapered streaks; M13: the last hex rows in bunches | Within the owner's bar at arm's length; a big flight already sheds its streaks. |
| T8: `WITHIN 7 days / 379 HELD` misread; T17: clipped nameplates and a short head at six meshes; T19: the `STRATA` label; A N-2 | The stage and its giving way were approved (`e5e15d5a`, `56e494cd`); each control's accessible name is whole. |
| T9 (part): the clock should span the mesh's window | The clock is of what is in the pan. |
| T13, A N-4: `+N` cannot be pressed and reads as arithmetic | The owner asked for a clean `+N`; its hidden text names what it hides, and those labs are reachable by typing `by:`. |
| T16: Plate III's caption | The assay's prose is locked. |
| T18: four number formats | The readout's compact money is deliberate in a 72 px bay. |
| A M-5: no programmatic state on the selected row | The `role=status` line says it; a combobox and listbox pattern would undo the list semantics just verified. |
| A M-6: plain-word drafts call `/api/v1/search` | By design since v1 (only `~` waits for Return). Each draft writes a row to the owner's search log: raised with the owner as a backend decision for Wave 2. |
| A N-5, N-9, N-10, P-1 to P-5 | Sub-pixel and density-dependent lines from before this pass; no harm to a reader measured. |
| Plate III's hover ring touching the heaviest day's numeral | A passing hover state. |

Deferred to Wave 2: M7 and M15 above 1,200 kept (`WHERE`/`VIA`/`BY` and `PLATE`
are still small squares, a static barcode; this pass's notes named `WHEN`); T20
(dates on the narrow strip and the specimen card's calendar band); T3 in part
(the pan head's `$` total does not say how many are unpriced).

The arcs were then judged again, twice, by one independent Opus critic who did
not build them; both times every count reconciled against the archive (read
only). At `2317c1c2`: the arcs on `WHEN` "nearly", on `PLATE` "nearly", on
`WHERE` "no" (landings collapsed into capsules, the `new` block drawn on
`OTHER`'s beads, a flat cable under the strip), the bays "nearly". The rulings,
built as arcs pass three (merged in `76ace5e3`; ids are the recheck's own):

| Id | Ruling | From |
|---|---|---|
| R1 | Accept. `WHERE` ghost piles stack at the compartment's own pitch, continuing its column; a pile that would overflow is capped and carries its own `+N`; the pan is not re-laid on hover | M1 |
| R2 | Accept. The `new` slot (its width and label) is kept at layout time whenever a mesh's held grains would open new compartments; never drawn over `OTHER` | M2 |
| R3 | Accept. No shared ceiling: farther arcs sit higher and none coincide; within one destination the apexes fan by rank | M3 |
| R4 | Accept. Short fans are visible in light: an arc's ink ramps in over its first 24 px, with a floor for every arc drawn | M4 |
| R5 | Accept in part. Ghosts bound for a downstream bay land along its crest as a short talus in their labs' colours. Declined: routing pan-bound arcs around that bay (they do fly past its mesh) | M5 |
| R6 | Accept. In dark, arcs and rings in each lab's lit tint, added as light under the same cap | M6 |
| R7 | Accept. `PLATE`'s bay jewels clear of the readout | M7 |
| R8 | Accept. The pan's `+N` by its landings; edge captions inset 4 px and clear of the grains under them; counts above 9,999 grouped; the `later` talus slopes and fades like the `earlier` one | m1 to m4 |
| R9 | Accept. A faint bedding line between a bay's strata and a faint contour inside each, following the crest; in dark the bays' strata lifted a step toward their jewels | m5 |

At `76ace5e3`: `WHEN` "yes", `PLATE` "yes", `WHERE` "nearly" (an uncapped pile
showed only the sample, with no count; the pan total read as one column's), the
bays "nearly" (the contours too faint at 1x). The rulings, merged in
`ea27708a`:

| Id | Ruling |
|---|---|
| S1 | Accept. On `WHERE`, `VIA` and `BY` every ghost pile carries its true `+N`, and the pan total is not drawn there |
| S2 | Accept. Bedding lines and contours made visible at 1x in both themes |
| S3 | Accept. On dense compartments an arc that cannot clear the columns draws only its rise from the crest, fading out before the column |
| S4 | Declined: grouping four-digit counts. The pan head does not group its own |
| S5 | Declined: a larger talus on a downstream bay. Its `+N` states the count, and the crest the arcs can reach is short |
| S6 | Declined: arcs grazing the two tallest mounds. The approved 238 px stage leaves no more headroom, and the ink there is under 20% |

S1 to S3 were accepted on the director's own look. There was no third
independent pass.

The audit also re-checked two gaps from the earlier checks: the hopper is still
a Tab stop that does nothing at rest, and the assay no longer scrolls sideways
(none at 390, 720, 820, 900, 1440 or 1920 px).

**3. The numbers.** An independent Sonnet profiler that did not build it ran
`tools/sample.mjs` against `ea27708a`: three runs a cell, one after another,
medians below. One table, so a new profile replaces cells and not prose;
`MOTION.md` ("Measured", "A pointer move") carries the same numbers with their
detail. "Before pass two" is the pointer move at the start of pass two and the
flights at `0d42391d`.

| Measure | Corpus | Scale 1 | Scale 2 | Before pass two (1 / 2) | Aim |
|---|---|---|---|---|---|
| One pointer move over the field | archive copy | 5.2 ms | 6.4 ms | 13.9 / 16.0 ms | under 4 ms |
| | stand-in | 7.8 ms | 10.8 ms | 20.8 / 26.8 ms | under 4 ms |
| A pointer action that writes nothing (one trace, after the perf pass) | archive copy | about 2.9 ms | | | |
| Commit (`sqlite`, Return): frames over 34 ms | stand-in | 1% | 3% | 1% / 5% | none |
| Commit: longest frame | stand-in | 150 ms | 167 ms | 133 / 167 ms | 34 ms |
| Commit: frame callback median | stand-in | 0.6 ms | 0.5 ms | 1.7 / 1.0 ms | under 8 ms |
| Lift: the first field frame after the input | stand-in | 211 to 227 ms | 225 to 227 ms | 233 / 567 ms | |
| Lift, after it: frames over 34 ms | stand-in | 0% | 7% | 4% / 19% | none |
| Lift, after it: longest frame | stand-in | 33 ms | 50 ms | 50 / 383 ms | 34 ms |
| Lift: frame callback median | stand-in | 3.5 ms | 2.4 ms | 3.0 / 1.8 ms | under 8 ms |
| Heap to plate: frames over 34 ms | stand-in | 3% | 4% | 5% / 21% | none |
| Heap to plate: longest frame | stand-in | 100 ms | 117 ms | 133 / 417 ms | 34 ms |
| Heap to plate: frame callback median | stand-in | 16.0 ms | 17.4 ms | 4.4 / 2.8 ms | under 8 ms |
| Brush, a 500 px drag over 0.9 s | stand-in | not comparable: the window held only its first 150 ms | | 7% / 13% over 34 ms | |
| Plate to heap | stand-in | not re-measured | | 2% / 38% over 34 ms | |
| Ghost arcs shown on a bay hover | both | cannot be timed with the tool as it stands | | | |
| The second at rest after each event | stand-in | 0 draws, 0 frame callbacks in 24 of 24 runs | | 0, 0 | none |

Frame intervals are better than before pass two in every row measured, most of
all heap to plate at scale 2 (longest frame 117 ms against 417, frames over
34 ms 4% against 21%) and the lift at scale 2, whose stall before the first
field frame fell from 567 ms to about 226. Within those rows two figures moved
the other way, by less than 15%: a commit's longest frame at scale 1 (150 ms against 133) and the
share of heap to plate's frames over 20 ms at scale 2 (43% against 39%). A 20,000 lift visibly flies: after
the stall, grains are in the air for about 0.6 s (screencast frames, scale 1).

The field's own frame callback went the other way on heap to plate: its median
is 16 to 17 ms, over the 8 ms aim, against 4.4 and 2.8 before. The likely
reading, not traced, is that pass two's shedding moved the cost out of the
compositor's raster and into the callback. The lift's callback is up too (p95
at scale 2 21 ms against 13). Not chased in Wave 1: dense `PLATE` is to be
redrawn in Wave 2.

Three rows say what is missing rather than keep old numbers standing. The
sampler's window for the brush closed about 150 ms into the 900 ms drag, so
that row is not like for like. Plate to heap was not run. Showing the arcs asks
for no animated field frame, so the sampler records nothing to time; the
longest frame seen around it was 33 ms on the stand-in.

The pointer move misses its aim, and cannot meet it as the list stands. A
pointer action that changes nothing already costs about 2.9 ms: Exact's commit
and the whole-document scans that follow it, over the page's 2,348 elements,
2,173 of them the list's 120 mounted rows. On the archive copy at scale 1 a move
adds the card's update (about 1.5 ms) and the loupe's canvas (about 0.6 ms).
Under 4 ms is declined for Wave 1: it needs the list virtualized, a Wave 2
candidate.

How to measure (`tools/README.md` has every action and flag):

```sh
bun ui/tools/standin.ts --n 20000 --dist ui/dist.next --port 8794
bun ui/tools/sample.mjs --url http://127.0.0.1:8794/ --pointer-cost [--scale 2] [--max-ms 4]
bun ui/tools/sample.mjs --url http://127.0.0.1:8794/ --canvas [--scale 2] --do 'type:field:sqlite' --do 'key:Enter'
```

`--pointer-cost` traces 90 frames of one synthetic move a frame across the field
band, less a control that sends the same events to the page's root, and prints
what one move costs; with `--max-ms <n>` it exits 1 when a move costs more.
`--canvas` records each frame's interval and Exact's frame callback from the
input to the last frame a field canvas asks for, then a second at rest that must
show 0 draws and 0 callbacks. A lift is `--do 'click:mesh-1-lift'` on
`?m=sqlite`, an arrangement `--do 'click:arrange-plate'`, a brush
`--do 'drag:500:262:1000:262:900'`. A run moves by a millisecond or two on a busy
machine: compare medians of interleaved runs. A typed word searches, and against
a real archive each search writes the owner's search log: measure on the
stand-in or a copy.

## Sanity checks: the identity slice (November 29, 2026)

The identity ("Identity: concrete and the bath", above) was built on a slice
branch off `ui/sieve` at `74836551`: a foundation (tokens, the four faces, the
mark), four builders in parallel (the stage, the chrome, the Reader, the assay),
then a swap of the stamp face, a polish pass and two rounds of fixes. The
builders' reports, the critics' verdicts, the director's rulings and every
capture are in `ui/target/identity/` on the machine that built it (not in the
repository).

**Suites.** `./dev ui --test`: 841 unit tests and 53 journeys, all passing (712
and 44 before the slice). `./dev check --serve` passes. New with the slice:
`tests/identity.test.ts` (APCA 0.0.98G-4g for every text pair on every ground it
sits on, the stage's Day floor included; the ores and moss apart in OKLab; the
bundled faces' advances read back from the TTFs; no stamp carries a glyph
outside ASCII), and a journey check that fails when Exact journals a style it
refused (`invalid ...; unset`): a refused `clip-path` once washed every bed of
the Reader's core and nothing noticed.

**What the owner said from the live build, and what it changed.** The pan's
first floor was "busy and hard on the eyes": the panel joints became a small
cross at every fifth intersection, the tie holes dropped to about a tenth of
their ink, and nothing is drawn behind the head's text. The 8 px Silkscreen
stamps were "tiny as hell": the stamp face is Departure Mono at 11 px, its own
bitmap size. On the assay the way back "drops down a level": `PAN` and `ASSAY`
are a latched pair in the bar on every route. "No difference between 'strata'
and the things you click": whatever is pressed is a boxed key, and a caption is
never boxed. He loved `PLATE`, the motion and the sound; none of the three was
changed, except that `PLATE`'s dashed lines now sit on its cost decades (they
were evenly spaced, and only `$1k` and `$.01` met their labels).

**The judgment.** Agents that built nothing judged captures, Day and Night, at
1440, 1280 and 390, and from the second round at device scale 1 as well as 2.

| Round | Judges | Verdict |
|---|---|---|
| r1 | two critics: material and craft; truth and use | one `yes` from each (the certificate PNG; the mark and favicon); the sifted pan by Night `no` (its bays could not say which labs they held); the assay `no` (captions and controls looked alike); the rest `nearly` |
| r2 | a third critic, rechecking every ruling | 26 of 29 accepted rulings fixed, 2 partly, 1 not; loupe and certificate PNG `yes`; the rest `nearly`; twelve new findings, the Reader's core gone backwards |
| r3 | the director's own look, after the last fixes | no fourth independent pass was run |

Every finding was ruled on, and all but these were fixed. Declined: moving
Night's moss toward yellow-green (the owner asked for seafoam by name, and it
passes its distance from jade); printing Night's stage on a brighter Prussian
sheet (offered to the owner instead); moving the loupe's card off the stage
head's count (the card is taller than the field under the head, so it covers
either that text or the grains beside the one hovered, as it did in Wave 1).
One rule came out of round one and is now in the drawing code: **what is held
is a flat body, and its lab is in the line.** A bay's sediment is one flat fill
a stratum; by Night the fill is the unexposed paper and each band's crest, each
contact and each held bead's rim is 1 px in its lab's ore.

**The profile** (20,000-row stand-in, headless software raster, Wave 1 and the
slice interleaved on a quiet machine; medians; `reports/profile-final.md`):

| | Wave 1 | The slice | |
|---|---|---|---|
| Idle draws and callbacks | 0 and 0 | 0 and 0 | |
| A pointer move, Night, scale 1 / 2 | 8.88 / 12.34 ms | 9.16 / 12.42 ms | within the spread |
| A pointer move, Day, scale 1 / 2 | 7.89 / 10.74 ms | 8.19 / 11.01 ms | within the spread |
| Commit: callback median, scale 1 / 2 | 0.6 / 0.6 ms | 0.7 / 0.6 ms | within the spread |
| Commit: callback p95, scale 1 / 2 | 9.6 / 9.9 ms | 12.4 / 11.8 ms | beyond it at scale 2 (+1.9 ms) |
| Commit: frames over 34 ms, scale 1 / 2 | 1% / 5% | 1% / 5% | |
| Commit: the list's first redraw, scale 1 / 2 | 23.4 / 24.0 ms | 24.0 / 24.7 ms | within the spread |
| Commit: the list's last change, scale 1 / 2 | 129.4 / 124.5 ms | 129.4 / 133.5 ms | beyond it at scale 2 (+9.0 ms) |
| Heap to plate: callback median, scale 1 / 2 | 14.0 / 15.8 ms | 15.4 / 16.7 ms | beyond it at scale 1 (+1.4 ms) |
| Heap to plate: frames over 34 ms | 3% / 3% | 3% / 3% | |

The fins, the grains' shadows and the drafted lines are what the commit's and
the plate's extra milliseconds buy. Wave 1's two missed aims are still missed
and for the same reasons (a pointer move over 4 ms: the list is not virtual;
heap to plate at 20,000 over 8 ms a callback: dense `PLATE` is small squares).

**A lift from the pointer was slower, and is nearly back.** The first profile
found the list redrawing 18 ms later than Wave 1 after a press on a mesh's lift
key (40.6 against 58.3 ms to the first redraw; a typed commit was not slower).
Three causes, found by bisecting and by splitting the click's task: every boxed
key set state on pointerdown and again on pointerup (about 11 ms before the
action ran); each row mounted by a lift wrote about 14 more inline styles than
Wave 1's (its selected tone was computed on eleven facts, and its title's
weight); and the loupe sorted all 20,000 grains for its column index in the same
commit. All three are gone: the keys that start a heavy redraw (lift, turn
over, the hopper, the ribbon's chips) press with `:active` paint only
(`KeyHeavy`), a row computes its tone once, the index is a counting sort. Over
three interleaved sessions the lift's first redraw is now 1 to 5 ms behind Wave
1 and its last change between 3 ms ahead and 13 ms behind, at the edge of the
run-to-run spread (about 5 ms): not zero. What remains is what a lift unmounts
(a riveted nameplate and its keys); closing it means drawing less.

**What that cost.** The bar's keys travel 2 px and their shadow collapses when
pressed; the stage's keys (lift, turn over, the hopper, the chips) only shrink
under the pointer, because any pointer handler on a key forces style reads at
pointerup (3 to 16 ms on the lift at 20,000). The assay's keys latch without
the 70 ms ease the bar's have (a key with an ease is inlined at every use: 126
KB against 32). `app.js` is 346 KB gzipped against 281 (1.70 MB against 1.11),
most of it the key family inlined at each use; the fonts are 728 KB against 928.

**Left as found, and said.** A stamp that follows proportional text on one line
(a tag after a title) can start between pixels and look soft at device scale 1;
counts before stamps have whole-pixel boxes, titles cannot. The favicon's two
drawings (two riffles at 16 px, the master's three from 24 px) were checked as
images, not in a browser's tab. Code inside a reply is the system's monospace
(Exact's markdown sets it inline). `/assay/card` opened cold can draw with
fallback faces until the next answer (`font-display: optional`); the saved PNG
waits for the faces. Syne's tabular zero is a ring, so a count of 0 reads near
an O.

## Sanity checks: Wave 2 (November 29 to 30, 2026)

Wave 2 ("The Sheet and the Log") was built on `ui/wave2`, off `82d66d00`: the
Atlas (`/atlas`), the Session X-Ray (`XRAY` in the Reader), the routes they
read, and a load-path slice so the owner's own archive of 21,094 conversations
opens. It was built by a foundation (the seams: the route, the fences, the
atlas mesh, `LoupeCard`, the Reader's slot), then in parallel by a backend, a
stand-in, a load-path, an Atlas and an X-Ray builder, each in its own worktree
and its own fence of the shared files. A capture agent made the pictures the
critics judged. Critics that built nothing judged them, and the director ruled
on every finding. The briefs, the builders' reports, the captures, the critics'
verdicts and the rulings are in `ui/target/wave2/` on the machine that built it
(not in the repository; `direction.md`, `reports/`, `shots/`).

**Suites.** `./dev ui --test` on the merged tree: 915 unit tests across 42
files, and 70 journeys, all passing (`merged3-ui-test.log`, `[OK] UI tests
passed`). At the start of the wave
it was 841 and 53 (the identity slice's figures); after the foundation 865 and
57; the Atlas's last round ended at 913 and 70 and the X-Ray's at 910 and 70,
each on its own branch (`reports/atlas.md`, `reports/xray.md`). New unit files:
`tests/atlas.test.ts`, `atlas-mesh`, `atlas-sheet`, `xray`, `xray-log`,
`xray-papers`, `xray-view` (the last reads the room, the spacers and the wrap
off the contracts, since a journey cannot read a box), and a constraint in
`tests/identity.test.ts` for the relief's lines. Backend and load-path:
`tests/test_turn_metrics.py`, `test_atlas.py`, `test_files.py`,
`test_serve_wave2.py`, `test_whole_archive_reads.py`,
`test_serve_compression.py`, `test_serve_list_fields.py`; `./dev check` and
`./dev check --serve` were green on each builder's last commit (base lane 5,746
passed, serve lane 415 on the backend's; `reports/backend.md`).

**The wire, and the stand-ins.** The routes (`reports/backend.md`):
`/api/v1/atlas` (a survey computed cold once and kept; `building` while it is
made), `/api/v1/conversations/{id}/related`, `/files`, `visible=metrics` on a
conversation (`turn_metrics` is a key of `conversation`, beside `turns`: the
director's ruling, not the brief's envelope), `log=false` on search, and no
recorded open for an anchored refetch. The standing survey is the director's
rule that the ground does not move: grains added to the index are set down at
the mean of their nearest surveyed neighbours and no old grain moves (20,060
conversations, 200 added: 1.49 s, 0 of 20,060 old points moved, `placed_later`
200). `tools/check-wire.ts <base-url>` (GET only, starts nothing) checks every
Wave 2 route's names, types, lengths and invariants; the stand-ins answer it:
9,123 checks on the 20,000 stand-in, 8,492 on the 600, 8,209 with `--no-index`
(`reports/standin.md`), and 475 on `server.ts` after the X-Ray builder's change
(`reports/xray.md`). The stand-in's atlas is islands, one a workspace, not
noise, so the sheet's relief and names are judged on ground shaped like the
real one; its `neighbours_kept` is 0.6, the real 590's is 0.61. A real server
has not been run through `check-wire` in this wave: it checks shapes, not
values.

**The measured budgets.** Everything below was measured on a loaded, shared
machine (load average 11 to 18 on 10 cores over the Atlas's rounds, 11 to 15
over the X-Ray's, from an indexing job), headless Chromium on
a software raster, before-and-after runs interleaved on the same machine. The
interleaved profile on a quiet machine that the identity slice ran **was not
done for Wave 2**: compare these figures with each other, not with that
section's. The Atlas's first figures were taken at load 1 to 2.5.

| Atlas, 20,000 stand-in, scale 1 | Aim | First cut (load 1 to 2.5) | After r1 (load 13 to 18) | After r2 (load 11 to 15) |
|---|---|---|---|---|
| Idle | 0 and 0 | 0 draws, 0 callbacks | 0 and 0 | 0 and 0 |
| A pointer move | under 4 ms | 1.9 ms | 4.9 to 6.4 ms | 4.0 to 5.7 ms |
| A zoom frame, median callback | under 8 ms | 3.2 to 4.7 ms in | 5.7 to 9.8 ms in | 6.6 to 11.4 ms in |
| A pan frame, median callback | | 1.4 to 1.6 ms | 3.4 to 3.8 ms | 3.1 to 4.0 ms |
| The settle after the hand rests 180 ms | | 4 to 13 ms | 46 to 75 ms | 29 to 83 ms |
| First draw after the wire's answer | 300 ms | about 640 ms (missed) | not done (A9) | not done |
| The names alone, a new zoom | | | | 2.6 to 3.1 ms (0.3 to 6.6 ms before) |
| The names alone, a sift, a draft, a claim | | | | 0.2 to 0.5 ms (0.2 to 9.9 ms before) |

At that load both builds miss the 8 ms zoom median and the 4 ms move; the
builder's reading is that the fixes add 1 to 2 ms a zoom frame and 1 ms a pan
frame, that the settle is the real cost (the ground re-cut and the names
placed clear of 20,000 grains, once), and that the round-2 figures overlap the
judged build's from run to run (`reports/atlas.md`). On the real 21,094 the
names cost 2.0 to 2.4 ms a new zoom (13.8 ms before). The sheet draws 14 to 17
ms after its page mounts; the 640 ms is the App's "pouring" gate, which holds
every page until the sift is ready and is outside the Atlas's fence.

| X-Ray, 20,000 stand-in, the 420-turn conversation | Before | XRAY off | XRAY on |
|---|---|---|---|
| Open (ArrowDown to the transcript on the page), first cut | 320 ms | 302 ms | 125 ms (the rail is not mounted) |
| Open, after r1 (judged build, then fixed) | | 288, 267 then 311, 246 ms | 115 to 152 then 131 to 185 ms |
| `j`/`k`, first cut | 41.9 ms | 33.1 ms | 17.1 ms |
| `j`/`k`, after r1 | | 32.4, 32.9 then 40.3, 31.6 ms | 13.4 to 18.3 then 13.6 to 20.0 ms |
| A scrub step (handler and commit) | | | 26.8 ms over laid turns, 39.3 ms dragging down all 420 |

A drag down 420 turns cost 139 ms a step until the transcript was laid as a
window round the scrubbed turn. The X-Ray reports no difference beyond the
machine's noise between the judged build and its fixes. With XRAY off the
Reader mounts one new element, the key: 389 elements before, 392 after.

`app.js` gzip -9: 345,915 B on the identity build, 353,358 B after the
foundation, 379,496 B with the Atlas (+26.1 KB of 40), 379,602 B with the
X-Ray (+26.2 KB of 30), 413,688 B on the merged tree after the r1 fixes (the
Atlas's share about 31.3 KB of 40, the X-Ray's about 29.3 of 30), and
416,164 B on the landed tree after the round-2 fixes (`./dev ui` on
`ui/sieve`, December 1). The finishing passes took it to 437,808 B
("Sanity checks: the finishing passes", below).

**The owner's real archive.** Kyle's server holds 21,094 conversations; this
machine held 590. A disposable copy of the 21,094 (1,800,434 events, per the
scout) was pulled to `ui/target/wave2/archive` and served on :8796 for the
builders and critics (590 on :8792); 
Before the slice the UI's own list request (`visible=opening,harness,lineage,
timing,economy`, 23,201,143 bytes) took 23.6 to 95.2 s, median 56.7 s, on 11
runs (`reports/recon-loadpath.md`), and the corpus load failed on the real
archive unless its timeout was raised. After it: 14.8 to 15.4 s down to 4.8 to 5.7 s warm in
process, the same bytes, the same sha256 (`10831b51...a338dd`, before and after;
`reports/loadpath.md`), and 4,179,859 B on the wire with gzip level 1. The
slice has four commits: a whole-corpus ask reads each table once (tag counts,
openings, the unpriced names, the preamble set), gzip, `fields=id` (all 21,094
ids in 0.05 to 0.1 s, 332,256 B gzipped) and `omit=token_coverage` (1.75 MB
less raw). The cold read of a cold page cache was not measured. The embeddings
index for the real archive was still building when this was written: the
critic found 11,109 of 21,094 on the wire, and the Atlas builder 11,740 a day
later. The sheet says so (N5, below) and the owner's server would need its own
index before the Atlas works there.

**The judgment.** Agents that built nothing judged captures at device scale 2,
Day and Night, on the 20,000 stand-in and on the real previews. "Verdict" is
the critic's: `yes`, `nearly` or `no`.

| Round | Judges | Verdict |
|---|---|---|
| r1 | two critics, on `a000d759`: material and craft (M1 to M21), truth and use (T1 to T13) | `yes`: the empty sheet, the scrub readout (material), the short, unpriced and session logs, the Reader with XRAY off, a claim (truth). `no`: the zoomed sheet (the ground was not re-cut), the sifted sheet by Day (the kept were lost among the held), the SWARM paper (a horizontal rule and a fan). The rest `nearly` |
| r2 | one independent critic, rechecking every ruling on `502a1a85` | of the 16 rulings 12 met, 4 partly (A2, A3, A5, X4), 0 failed; nothing protected was broken. Atlas `nearly`, X-Ray `nearly, close to yes`; ten findings, R1 to R10 |
| r3 | none | no independent judge saw the round-2 fixes |

Round r1, the director's rulings (`reports/rulings-r1.md`), the builders'
outcome (`reports/atlas.md`, `reports/xray.md`) and the recheck's verdict:

| Ruling | What | Outcome | Recheck |
|---|---|---|---|
| A1 | Held grains are matte, no lab hue, by Day as by Night | done (`5085c89c`): OKLab chroma 0.011, held under 0.02 | met |
| A2 | Every contour is a whole line, one table for the sheet and the legend | done (`313ec10f`) except Night's ordinary line: `ink.faint` is Lc 16.4 and the ruling asked 25, no bath token lies between 25 and 55; the builder kept the token and the test holds 15 | partly; the director then amended the floor to Lc 15 |
| A3 | The ground re-cut with zoom, smooth | done (`1c449851`): Chaikin twice, re-cut on settle, fit padded three bandwidths, deepest zoom clamped so the closest view is a hillside (`a cell: 107 px here` at 20k) | partly: the legend's cell is 33 to 107 px against a 12 px aim; the director amended A3: the levels count grains per survey cell at every zoom |
| A4 | The summit shows through the grains | done (`23a54072`) | met |
| A5 | A name never covers a grain; names on open ground; hierarchy | done (`026f6e17`, `c0133eb9`) | partly: names stood far from their place and moved with a sift (R1, R2, R5, R6) |
| A6 | The ground takes the keyboard (`j`, `k`, Return, Escape) | done (`719b3986`) | met |
| A7 | The loupe is the Pan's reticle, exported, not forked | done (`0117c83d`): one word, `export`, in `lib/field/draw.ts` | met |
| A8 | The margin: wrapped gazetteer, the list's selected row, `THE DRAFT`, the grid on the fitted extent | done (`b22f1f03`) | met |
| A9 | The sheet's first draw at 20k | not done: the page mounts inside the App's "pouring" gate; it would take mounting the atlas branch outside it | not rechecked |
| X1 | Every name on the log is a measurement (`SWARM n`, whole tops, no `x2` on TIME, `PART PRICED`, the foot's `over`) | done (`1d1d41f0`) | met |
| X2 | The cursor never strikes a name: a 6 px stub in the TOPS lane | done (`433ebd61`) | met |
| X3 | Sittings kept, demoted to one faint zigzag; every drawn break is a stop | done (`342cfb74`; `610a68d2` kept two names apart near the foot) | met |
| X4 | The readout follows `j`, `k`, `[`, `]` | done (`9d580f30`) | partly: it left the log's box (R3) and stayed after the pointer moved (R9) |
| X5 | The papers' keys open things, in one place; `RELATED –`; a workspace on each row | done (`11696209`) | met |
| X6 | `FILES`: `50+`, a plain `shared`, colliding basenames told apart, each strip a control | done (`25b44869`) | met |
| X7 | The `SWARM` paper is a bore drawn down, a comb at each depth | done (`c2949258`) | met |
| X8 | `XRAY` seated inside the tray; 4 px inside every header box | done (`97ffe86a`) | met |

Round r2 (`reports/rulings-r2.md`): findings R1 to R10 from the recheck
(`reports/critic-r2.md`), the director's rulings N1 to N7 and X9, and the
builders' outcome (`reports/atlas.md`, "Round r2 fixes"; `reports/xray.md`).

| Finding | Ruling | Outcome (no independent judge has seen it) |
|---|---|---|
| R1 A sift moves 14 of 40 names | N1 A sift never moves a name | done (`24d2cc39`, `3b6410dd`): placed against every grain's largest footprint, cached on survey, size and zoom; 27 of 27 name boxes identical with and without a sift, a draft or a claim |
| R2 A name far from its place, its leader across other ground | N2 A name stays within reach (48 px of the place's contour, leader 64 px at most, no crossing) | done (`24d2cc39`). The cost: names print where the rule lets them: 27 of 40 places at `0` on the 20k stand-in (was 40), 11 of 40 on the real 21,094 (was 33) |
| R3 The readout cut by the window's edge | X9 The readout never leaves the log's box | done (`c35d8e1e`): the case that was at x = -17 is at `[24, 399, 340, 98]` against a log at `[16, 168, 348, 662]`; 60 stops and 11 pointer depths probed at two window sizes; held by `tests/xray-view.test.ts`. Not checked on the real 21,094 |
| R4 The sheet does not say half the archive is missing | N5 State how much is surveyed | done (`24d2cc39`): `11,740 OF 21,094 SURVEYED`, the loud figure of the surveyed, `9354 NOT YET SURVEYED: siftd embed` |
| R5 No hierarchy on real ground | N3 Rank sets the size, truth sets the face | done (`24d2cc39`): the five largest are large, as a 22 px stamp when workspace-led, as 15 px Martian Mono when term-only; on the real 21,094 two of five are at 15 px, one fell back to 11, two have no position within 64 px |
| R6 Names cut with an invented full stop | N4 Never cut | done (`24d2cc39`): wrapped to a second line or not printed |
| R7 Under a narrow sift the kept cannot be found | N6 Beads by the kept in view | done (`07408579`): 1,200 or fewer kept in view are beads with the Day shadow over matte held squares; 136 kept at `0` on `by:anthropic|7d` |
| R8 Ordinary rings under dense grains read as stipple | not this round | open (see "Not here yet") |
| R9 The keyed readout stays after the pointer moves | amended: stays until the pointer next comes to the log or a key moves the cursor | as built |
| R10 No place is named at the clamp in the densest island | N7 Only if cheap: the title block says `IN VIEW: siftd / argument` | done (`24d2cc39`) |

Round two's numbers are in the table above. Tests moved 908 to 913 unit on the
Atlas's branch (journeys 70) and 908 to 910 on the X-Ray's.

**What the builders invented beyond the brief.**

- **Sittings** (the X-Ray). The log's axis is turns, so a second's pause and a
  night away lie the same. Where the next turn began 45 minutes or more after
  the last ended, the log draws a gap in the record: a wavy rule across every
  track (after r1, one faint zigzag), a top named `AWAY 3H` that `[` and `]`
  step to, and a foot that says `5 sittings · 5h 39m at work · over 38h 32m`
  (work is the turns' own durations). On the real archive's longest it is
  three compactions inside five sittings over a day and a half.
- **The transcript's window** (the X-Ray). A scrub lays the transcript as a
  window round the scrubbed turn, so a step deep in a long conversation is
  one action, one commit and no fetch.
- **The Atlas's collar**: the index grid's letters and numbers between the 2 px
  rule and the hairline; the gazetteer and a claim's plate cite the same
  squares. **A straight stroke stakes a box.** **The loupe's card stands in the
  corner that crosses fewest threads.** **A sub-agent's title on the sheet is
  its parent's task for it.** **The legend draws the cell at the current
  zoom.** **An atlas mesh in the title block reads in its nameplate's words**
  (`claim E1 to G3`).
- **The stand-ins' extras**: `--no-index`, `POST /__index` on the journeys'
  server to take the index away and back, `GET /events/:id` and `POST
  /tag` on the 20,000 stand-in.

**What the director decided.** The "Expression Axis" (`Stark`, `Instrument`,
`Folio`) was not built: one identity is locked, and it is a question for Kyle.
`XRAY` takes the rail's place: the log stands in the rail's slot with the
rail's width, so the tray and the slab do not move a pixel. `turn_metrics` is
inside `conversation`. The standing survey is defining. The files route's
`shared_status` (`ready` or `building`) was the director's addition. On names,
**rank sets the size and truth sets the face**: the five largest places are
large whatever their face, and the 22 px stamp is used only when the name
begins with its workspace (A5, N3). The Night contour floor and the legend's
cell were amended, not fixed (above). `SWARM n` counts the sub-agents linked
to the turn where the archive links any, else its spawn calls: the builder also
counts Codex's `spawn_agent` and Antigravity's `invoke_subagent`, where the
ruling said `task.spawn` only, and no ruling answered that.

**Said plainly: what was not judged.** No independent judge saw the round-2
fixes: the Atlas's names (N1 to N7) and the readout (X9) were looked at by
their builders, on the 20,000 stand-in and the real preview, Day and Night, and
by tests. The X-Ray's keyed readout and
the strip's keys rest on journeys. No fourth pass was run. **What could not be
run:** `bun exact.mjs verify`. It passed on the Atlas's first cut (63 passed, 0
failed, the same 2 compiler warnings and 1 run-time refusal) and ran cleanly
on the foundation (57); at the X-Ray's last commits, twice, the machine's load
made Chromium not answer and the semantic difftest's `lean` die, (load average 25 to 130, another user's embedding job) so only its
static checks ran (158 fixed-type findings, no new kind, no refusal). It was not
run after the r1 and r2 fixes. The director adds the landing checks below.

### Landing checks

- `./dev ui --test` on the merged `ui/wave2` (`350409dc`): 915 unit tests and 70 journeys, green.
- `./dev check --serve` on the same tree: lint, spec, tests, serve tests and docs all passed.
- `bun exact.mjs verify` has not run whole on Wave 2. The builders could not finish it on the loaded
  machine (their reports). A last run on the merged branch, with the index build stopped, was ended
  part way by the session's low-memory guard: its `lean` difference test takes about 5 GB a process
  on this 15 GB machine. The same journeys pass in `./dev ui --test`. Run it where there is room
  before a release.
- Not done: the interleaved profile against the identity build at 20,000 on a quiet machine. Not
  judged: no independent judge has seen the round r2 fixes (N1 to N7, X9); the director looked at
  the fixers' own captures.
- The director's answer to the one open question: `SWARM n` counts agents sent, which includes
  Codex's `spawn_agent` and Antigravity's `invoke_subagent` beside `task.spawn`.

## Sanity checks: the finishing passes (December 1, 2026)

Wave 2 had landed on `ui/sieve` (`232ca4da`). The owner had seen both surfaces
on his whole archive of 21,094 conversations and said of the Atlas: "I love the
atlas concept, even if it seems slightly sparse at the moment." This slice
finished the Atlas and the X-Ray. It was built by fixers in their own
worktrees, each inside a fence of files, and judged three times by independent
judges who built nothing, on the owner's real data (read only) and on the 590.
The briefs, rulings, reports and captures are in `ui/target/finish/` on the
machine that built it (not in the repository; `direction.md`, `reports/`,
`shots/`). The slice's last commit is `82dde0e1` on `ui/finish-xray`.

**The merge with main.** `ui/finish` carries main at v0.15.1 (merge `74c4976e`,
`reports/integration.md`). For the UI: the atlas and `/related` now read their
vectors from main's loaded matrix (`storage.embeddings.conversation_vectors`)
and the Atlas's own blob reader is gone; a v2 embeddings index not yet upgraded
still draws the sheet. The pricing caveat is main's page-scoped form, and the
Wave 2 rollup read for it was removed. Search logging is off by default, so
`log=false` matters only where it is on. Main's per-owner stats cache makes a
repeated `/api/v1/stats` cost milliseconds. Reads write nothing. **One break:**
until `siftd embed` upgrades a v2 index in place (no re-embedding), every
`~text` mesh and the word mesh's passages (`mode=auto`) answer 503.

**How the Atlas's interior is named (`own`).** The sketch round found that a
place's summit was the densest ground of every place together, so for 18 of 40
places the triangle stood in someone else's hill (`gruel.network`'s name stood by
a hill holding 2 of its 335 grains). The rule now: one anchor a place, its own
peak (`relief.ts peaksOf`); the triangle, the name, the leader and the
gazetteer's square all stand on it. A name takes open ground first (clear of
grains by 6 px, within reach, leader at most 64 px, never crossing; a place may
stand on any piece of ground that is mostly its own, and the search tries every
bearing, not eight). The largest places left stand on a clearing: the `page`
tone, no border, where it hides the fewest grains, at most 160. A grain under a
clearing is not drawn, whole; the loupe's own grain always is, and the walk
reaches every grain. A name is placed on the survey, the size and the zoom step
alone, so a sift, a draft or a claim moves none. The legend says what a
clearing is (`a name's clearing: 598 hidden here`). Under a sift each name reads
kept of size (`43/663`), and a place keeping nothing is set in `ink.mute`.
**Under a narrow sift** (the kept drawn as beads) a name whose clearing would
hide a kept bead, its whole disc and shadow, is not printed at that view; it
never moves instead. The legend then reads `clearing: 222 hidden · none kept`.

Names printed on the 21,094 at 1440x900, the pointer about the centre, a notch
being a wheel step of 50 (zoom 1.39 at 3 notches, 1.94 at 6, 3.0 at 10):

| | whole view | 3 notches | 6 notches | 10 notches |
|---|---|---|---|---|
| Unsifted, before (`critic-r3`) | 10 of 40 | 6 | 1 | 0 |
| Unsifted, judged (`critic-r4-atlas`) | 22 of 40; 598 grains under clearings | 26 of 36; 1,322 | 26 of 32; 1,359 | 15 of 16; 157 |
| `7d`, before the narrow-sift rule | 22, with 57 to 74 of the 189 kept grains under names | 26 | 26 | |
| `7d`, after (the fixer's count, not judged) | 18 | 19 | 17 | |

The 590: 11 of 12 places named before, 12 of 12 after. At 20 steps in
(zoom 9) the r4 judge saw 2 names and 3 grain titles: the sheet is still thin
there. Under `7d` the r5 judge counted 187 kept where the r4 judge counted 189.
Placement cost for a new zoom at the settle, best of 15, on the 20,000
stand-in, **measured under load** (load 23 to 26 on 10 cores for the open-water
fix: 5.8, 5.5, 4.5 and 4.4 ms at the four zooms; load 9.5 after the narrow-sift
rule: 5.4, 5.8, 4.7 and 5.0 ms, medians 6 to 9 ms). The aim was 6 ms. Frames
were not re-measured. A profile on a quiet machine is recorded below once taken.

Other Atlas changes: the margin says `590 EMPTY: NOTHING TO SURVEY`, not that
they are unsurveyed; the gazetteer's head wraps; the labs row sums to the loud
figure (16,710 + 2,090 + 1,396 + 291 + 9 + 8 = 20,504); `GRAINS` and `COST` keys
order the gazetteer; a **place card** lies over the legend while a place has
attention (a printed name under the pointer, a gazetteer row, or the card) with
what the wire measures (workspace and harness shares, sub-agents, the opening
most of it begins with, its days and cost, `· 356 unpriced`, three exemplars
that open the Reader). The place's grains are ringed in pyrite, whole or not at
all, and the card counts the rings left out (`25 under names`). The loupe's card
says `IN canvas / nodes · G6 · 420`, and its read text is 11 px. Titles at the
closest view are whole on one or two lines or not printed. Escape lets
attention go before it leaves; a hovered name that stops printing under the
pointer is let go as if the pointer had left. Where one ring is under three
strokes across it is not drawn.

**The server** (`ui/finish-backend`, one commit a ruling): `index.conversations_empty`
on `/api/v1/atlas` (590 on the archive: 20,504 + 590 = 21,094, held equal to
the chunker's own rule by a test); `FILES` is `recorded: false` per conversation
that made shell calls or path-less file calls and named no file (1,855 and 2,352
shell calls on two Codex logs), replacing a per-harness list; `/api/v1/stats/economy`
is behind the stats cache (2.17 s first, 6 ms after, on the archive); a prompt
with no response is a turn, in `check-wire` and the stand-in.

**The X-Ray.** A turn that was only the harness's (`<synthetic>`) is not
measured: no false `COMPACTED` or `TO OPUS`, `NO MODEL REPLY` in the readout.
A paper opened from deep in a log is laid as a sheet under the Reader's head
over the transcript (at most 60% of its room, its own scroll), which does not
move, so putting the paper away leaves the reader at the turn (before: opened
50,000 px out of sight). The largest swarm on a log is named; RELATED's workspace
is never cut and a title that is only a harness preamble gives way to the
agent's task (a title that is cut says so with `…`); an unanswered turn reads
`NO RESPONSE`; a real absence stays on the turn where it happened; a context
under 1,000 tokens (about 950 older logs) is no reading and CTX says
`NOT RECORDED`; time at work is the union of the turns' spans (30h 27m, not
45h 07m, on one log); a missing figure keeps its unit (`$–`); a change within a
family reads `TO 4.7`. `FILES` not recorded says so in its head and counts the
shell calls as the `RAN` key does (1,864). The Reader's head is cleaned by the
Pan's rule and no longer says the workspace twice. After stepping to another
conversation the transcript stands where the head says. The bar's hopper figure
fits its key at 21,094 (and at 1,000,000 by a unit test), and its placeholder is
never cut mid-word.

**The judging.**

| Round | Judge | Verdict |
|---|---|---|
| r3, on `232ca4da` | one independent judge | Atlas **not finished** on the 21,094 (nearly on the 590): 10 of 40 places named, the title block said 590 were unsurveyed when they are empty, names did not answer a sift. X-Ray **nearly**: false tops from `<synthetic>` turns, a paper opened out of sight, the largest swarm unnamed |
| r4 | two (Atlas, X-Ray), on the live previews | Atlas **nearly**: 11 rulings met, 4 partly, 0 failed; found a narrow sift's kept grains hidden under names (57 to 74 of 189), the lit place's rings cut by every name, Escape leaving the page. X-Ray **nearly**: 12 of 13 met, 1 partly; found a real 7-hour absence moved to the wrong turn, 950 logs' context drawn as a reading, `0 touched` under a `–` key, time at work counted twice, an ellipsis in RELATED |
| r5 | one, on the real data | Atlas **nearly**: A10, A11, A12, A14, A15 met; the attended name moved under a sift and clipped a bead, and a hover lost to a name that stepped down left the card lit. X-Ray **nearly**: X17 to X24 and X26 met, X25 partly: Codex logs headed `<environment_context>` and `/clear`; the head's `~` drew as a dot. Also found the loupe card at 10 px, RELATED cutting silently, a card repeating a label, two counts of shell work, names broken at their hyphens |

The r5 findings were fixed (R5-1 to R5-8). **No judge has seen those fixes.**
The tilde: Syne has no tilde of its own, so its cut leaves U+007E out and
Schibsted Grotesk draws it ("Identity", above). Names break only at a place's
` / ` (a word joiner after each hyphen: the gazetteer's face has no no-break
hyphen).

Where rulings differed with their own words, the later stands: a name under a
narrow sift steps down and never moves (the ruling asked both); `SIFTD pan 93`
on the 590 was withdrawn as a defect (what read as a clearing's edge is the 2 px
knockout of the linework).

**Suites.** `./dev ui --test` on `eec7888e` (after the performance pass): 964 unit
tests and 78 journeys, green (962 and 78 on `82dde0e1`; 915 and 70 before the
finishing passes). `./dev check --serve` was green on `ffa8f702`, and only
`ui/` changed after it. `bun exact.mjs verify` was not run in this slice.

**Bundle.** `app.js` gzip -9 from `web-build` on `eec7888e`: 438,778 B (437,808 B
on `82dde0e1`), against 416,164 B on the landed Wave 2 (+22.6 KB; most of it the
Atlas's and the margin's work). The X-Ray's own growth is about 4.8 KB, which puts it at about 34 KB against
its 30 KB aim. Its papers' sheet first cost 10.3 KB gzip because the Reader
was compiled twice; as one box the round's X-Ray growth was 4.3 KB. The builders' figures of 265 to 270 KB are the
journeys' `web-dist` build, which is a different artefact; do not compare them.

**Profile.** Taken afterwards on a quiet machine (load 0.9 to 2.5 for the finished
build's three runs; the landed Wave 2's third run was at 7.6, from someone else's
tests), headless Chromium 1440x900, both builds served by the 20,000 stand-in,
interleaved old, new, old, new, old, new; best of three (median of three).
Placement is `sheetView` at a new zoom, best of 15, on the sheet's 1056x760. Headless
frames sit at 16.7 ms, so what tells the builds apart is the count of late frames
(over 25 ms). Scripts and raw figures: `ui/target/finish/profile/`, `reports/profile-r5.md`.

| | Landed Wave 2 | Finished |
|---|---|---|
| Placement: whole, 3, 6, 10 notches | 2.3, 1.8, 1.6, 1.7 ms | 8.3, 5.2, 4.1, 4.2 ms |
| Placement under `7d` (142 kept) | 2.5, 1.9, 1.8, 1.8 ms | 9.7, 6.0, 5.3, 4.8 ms |
| Late frames in a ten-notch wheel run | 0 to 3 of about 120 | 3 to 5 |
| The same with a place held (p95) | 0 to 3 late (16.8 ms) | 6 late (33.3 ms) |
| Atlas, navigation to settled sheet | 993 ms | 993 ms |
| X-Ray `j` x 50: late frames | 0 | 0 |
| Papers FILES, RELATED, SWARM | 5.2, 3.5, 5.6 ms | 6.3, 3.7, 6.9 ms |
| Pan: first rows; fast-scroll late frames | 903 ms; 2 | 903 ms; 4 |

The names' placement is about two and a half to three and a half times the old
build's and **misses the 6 ms aim at the whole view (8.3 ms) and at 3 notches in
under a sift (6.0 ms)**; the other steps are under it, so the figures taken under
load above were not load. A place held while zooming doubles the p95 frame, and the
two papers are about 1 ms slower. The settle, the X-Ray's stepping, the Pan, and
every other frame measure the same as before within the machine's noise. `app.js`
is 5.2% larger.

**After the performance pass.** The pass cut the Atlas's name placement to between
half and two thirds of the time without changing a name, a box or a figure: occupancy rows come
out sorted without a sort and carry a bucket index, the search around a place reuses
its boxes, repeated occupancies are reused, and the last twelve zooms placed are
kept. `tests/atlas-pin.test.ts` pins the printed names, their boxes, the figures and
the lit rings at 45 views (four zooms, plain, under `7d`, with places held, panned)
and passed unchanged. The held place's late frames were found and **knowingly left**:
they are the stroke of its rings (about 1,100 a view) under software rasterisation,
2 to 3 more late frames in a 20-notch wheel run with nothing recomputed per frame, and
every cure offered draws something else while the hand moves (rings only at the
settle, a lighter mark, a cap on the squares). A lit place that blinks or thins
while it is zoomed is worse than two late frames. Measured on `eec7888e` on a quiet
machine (load 0.7 to 1.7; the preview stopped), the same scripts, three runs; best
(median of the three runs' bests). Raw figures: `reports/profile-r6.md`.

| | Before (`b3ce5ac4`) | After (`eec7888e`) |
|---|---|---|
| Placement, plain: whole, 3, 6, 10 notches | 8.3, 5.2, 4.1, 4.2 ms | 4.4, 2.9, 2.8, 2.8 ms (4.7, 3.1, 2.8, 2.9) |
| Placement under `7d` | 9.7, 6.0, 5.3, 4.8 ms | 5.3, 3.5, 3.0, 3.1 ms (5.7, 3.6, 3.5, 3.2) |
| Placement, a place held | 7.7, 5.6, 4.4, 4.9 ms | 4.4, 3.4, 2.9, 2.9 ms (4.9, 3.4, 3.2, 3.1) |
| Wheel in and out: late frames of about 115 | 3 to 5 | 2 (median 4) |
| Drag: late frames | 2 | 1 (median 2) |
| Wheel under `7d`: late frames | 3 to 4 | 2 (median 3) |
| Wheel, a place held: p95; late frames | 33.3 ms; 6 | 16.8 ms; 5 (every run) |

The slowest of the twelve cells is 5.3 ms, so every one is under the 6 ms aim.
The held place still has the most late frames of the four runs. Navigation to the
settled sheet was 1,078 ms best (1,113 median; the first run, 1,562 ms, was cold).

## Exact

Exact is pre-1.0 and has no packaged release: this app runs from a checkout,
by default the sibling `../../exact` (`EXACT` names another). It was built
against revision `bb94e796116ed257544b7bfa9d88bb4afd03af1b`; upgrade on purpose.
Its guide for agents is `docs/start-here.md` in that checkout, and
`bun exact.mjs contract vocab <name>` answers any name.

What this revision does on the web that shaped the code (measured with probe
apps and a canvas prototype; the field's numbers were taken in headless
Chromium at 1440 by 900 with software raster, so they are pessimistic for the
main thread):

- One layout persists across routes: nothing remounts, so the table, the
  canvases and their running state survive opening a conversation.
- Transitions run on translate, scale, rotate, opacity, colours, box-shadow and
  a numeric height. They are refused on width, flex, left, filter and
  clip-path, which is why the pan's edge is its own translated line.
- A spring costs about 1.3 ms of main thread per node per commit; a CSS easing
  costs nothing. The first version's springs looked unplayed for that reason.
  Every DOM curve here is a CSS easing. The field's springs are in the data
  module, on typed arrays, in closed form.
- **Why a canvas.** The grains were once 2,000 DOM boxes: that held 60 fps in
  isolation, dropped frames at 5,000, took 41 ms of main thread per hover and a
  330 to 450 ms long frame per sift at 20,000 conversations. Now every grain is
  drawn.
- **What the canvas costs.** 20,000 `fillRect` squares in full flight hold 60 fps
  at device scale 1 and 2 (the frame callback is 4.4 to 4.8 ms median, 6.5 ms
  p95). A sift that moves a tenth of them costs 0.5 to 0.7 ms a frame with two
  layers. A resting field costs nothing: no draws, no frame callbacks. One
  pointer move costs the prototype about 1.8 ms; the app's whole move, with its
  list and card, is in "Sanity checks: Wave 1".
- **Two canvases, because one cannot be drawn onto another.** `still` keeps every
  resting grain in its bitmap and is redrawn whole once per answer; `fly`
  clears and draws only what moves, plus the wires and rings; the loupe and the
  hovered grain have a third, 480 px wide, that stands round the pointer, so a
  move redraws that alone. A grain within 0.3 px and under 6 px/s snaps and
  sleeps. Each sets `min-height=0`, or Exact's `min-height: min-content` and a
  canvas's 2:1 ratio make it half as tall as it is wide (the stage's were 1440
  by 720, not 238).
- **A draw runs on the main thread, in the same module instance as the
  sources.** A source writes the answer into module state under a sequence
  number (a small ring, since a draft may never be committed) and the view
  passes the number. Nothing per grain crosses the view. Fewest calls per grain
  wins: each call is a float64 record the recorder replays.
- **`postMessage` does not reach a 2D canvas**, and neither does a sound: the
  draw has no way back to the view. Pointer input goes through ordinary actions
  into state that is a surface argument; the card and the brush's span come back
  through sources over the same grid the draw uses (build 0.15 to 0.18 ms at
  20,000, a query about a microsecond).
- **A canvas sees one colour of the design**, its own `currentColor`, so the
  field's and the plates' palettes are tables in TypeScript held equal to
  `app.tamber` by a unit test. A canvas can declare its bitmap's colour space
  (`color-space="display-p3"`, HTML's `getContext` setting), and the field's
  draw then paints dark mode's ores past sRGB (`RAMPS_P3_DARK`). The field's
  canvases were given it in pass two and reverted to sRGB: in headless
  Chromium's software raster a P3 bitmap added about 1.5 to 1.8 ms to a pointer
  move at device scale 2 (both archives, four interleaved runs each). The ramps
  and the draw's question to its canvas stay, so turning it back on is one
  attribute a canvas.
- **Timing traps.** The step clock restarts on a retarget, or the first step
  after an idle spell covers minutes and the grains teleport. An args draw runs
  in the input's task and a frame draw in the animation frame, so a pointer move
  during flight draws twice unless the args draw defers. `wheel` is not
  coalesced. Under the test driver `clock settle` does not move a canvas: use
  `clock +N`, and assert through a probe source, since a journey cannot read
  pixels.
- **Sound needs a first press or key**; a voice before it is dropped, and hover
  alone never unlocks it. At most 32 voices sound.
- **No `-exact-layout-transition` on a page with the canvases.** A profile found
  that one such transition made the framework flush style and layout around
  every update and call `getAnimations()` on every frame. There is none now.
- **A canvas cannot save itself to a file** in this revision: `tools/card.mjs`
  photographs the card's own address in headless Chromium.
- Markdown is rendered by a WebAssembly module, so `siftd serve --ui` adds
  `'wasm-unsafe-eval'` to its Content-Security-Policy (and only then).
- **A data module cannot see the page's `location`, `history`, `document` or
  storage**: the bundler hands it `undefined` for each, even through
  `globalThis`. Any other page global it can read, and call in the page. Its
  `fetch` is Exact's admission wrapper over the page's, captured when the app
  boots, so a later wrapper on `window.fetch` never sees its requests. That is
  why sign-in is a plain script in the head (`/static/oidc.js`, which owns the
  address and sessionStorage) and the token is put on in `send`
  (`lib/corpus.ts`) from its one global, `siftdAuth`.

## Not here yet

- **More of what runs now.** The lane is on the pan only, and no key goes to it but
  Tab. A log does not say that its terminal was closed, so a session you left for good
  waits in the bar until you open it. A running session the archive does not hold
  cannot be labelled, and its `EXPORT .MD` and the bore's papers have nothing to
  read. The server reads only its own machine, so siftd on one machine does not
  show another's.
- **Signing in with a pasted token.** On a server whose `[serve.auth]` offers
  no browser sign-in (a static token, introspection, or an issuer without
  `browser_client_id`), the sign-in panel says so and has no key; the htmx UI
  takes a pasted token there, this one does not yet.
- **Signing out of the IdP.** `sign out` forgets the page's tokens; the IdP's
  own session stays, so `sign in` may come straight back without a prompt.
- **Packaging.** `ui/dist` is not in the wheel. Shipping it means either
  committing the build or giving CI an Exact checkout.
- **Lighting a share across every plate** when one is pointed at on the assay.
- **Scrubbing a standing brush.** A brush writes a range into the draft; once
  stood up as a mesh it cannot be dragged.
- **The hopper's finder.** Left for later; the hopper is still only the count.
- **The dense pan's other arrangements.** Above 1,200 kept, `PLATE`, `WHERE`,
  `VIA` and `BY` are still the dense field's small squares; only `WHEN` is a
  horizon with jewels. Arranging 20,000 onto `PLATE` costs the field's frame
  callback 16 to 17 ms a frame (median), over its 8 ms aim. Not done in Wave 2;
  next, since about 21,000 is the real case.
- **Dates on the narrow strip and the specimen card's calendar band.** The strip
  has ticks and the band has dots, with no date at either end.
- **The unpriced in the pan's head.** Its `$` total is of the priced
  conversations and does not say how many are unpriced.
- **The tool-station replay.** The X-Ray is the log beside the core; the
  orbital replay of a conversation's tools was a ride-along and was cut.
- **Tag rename and delete.** A global rename or delete of a label was a
  ride-along and was cut.
- **Soundings, the locator inset, tagging a claim.** The Atlas's three
  ride-alongs were not started.
- **The held place's late frames.** With a place held, zooming draws about 1,100
  rings a view, and their stroke under software rasterisation costs a wheel run
  5 late frames of about 115 (2 to 3 more than without). Left on purpose: every
  cure offered draws something else while the hand moves. If it shows on real
  hardware, try a ring drawn once to a sprite and laid down per grain, which keeps
  the picture.
- **The Atlas on touch.** A two-finger pinch cannot be done in Exact: its web
  input gives a handler one pointer at a time and sends two fingers to its own
  drag gesture, which would also take the one-finger pan and the claim.
- **Contour labels in the line.** The relief's levels are in the legend, not
  printed along the lines.
- **Ordinary rings under dense grains read as stipple.** Inside the first index
  contour a plain ring under 2 px squares shows as a row of dashes among them
  (the recheck's R8). Either redraw them over the grains or skip them where
  most of the ring lies under grains.
- **An "open water" tier for names.** A name takes open ground (clear of
  grains) and its linework is knocked out round it; a tier before that, a box
  clear of the drawn contours too, would move most names on both sheets after
  they were judged, so it was not built. Most names cross some linework (10 of
  the 12 on the 590).
- **The Atlas is thin at the closest zoom and under a narrow sift.** At the
  whole view 22 of 40 places are named (18 stand bare, among them the largest
  interior places and the four `-users-kaygee-code-siftd--7 / …` places). At 20
  steps in the r4 judge saw 2 names and 3 titles. Under `7d` names step down so
  no kept bead is hidden (18, 19 and 17 names at 0, 3 and 6 notches, against 22,
  26 and 26 unsifted), and the sparseness grows with depth because beads grow
  with zoom. Still named by `IN VIEW`, the gazetteer and the card.
- **Conversations with no title.** 7,474 of the owner's 21,094 have none: their
  opening is a harness's (`Warmup` 2,444, `/clear` 989, `[SUGGESTION MODE`
  1,030, `# AGENTS.md` 412, `<recommended_plugins>` 388, `<environment_context>`
  306 …) or empty, and no agent's task was recorded. They go by their workspace.
  Where a harness's preamble comes before what the person wrote, the index
  keeps only its first 240 characters: the cure is in the fold.
- **The Reader's transcript shows raw `<local-command-stdout>` and
  `<command-name>` tags** as the person's words, and Nerd Font glyphs as empty
  boxes.
- **`exact verify` was not run in this slice.**
- **Zoom on the log.** A long conversation is 1.7 px a turn at 1440 wide; the
  scrub and the readout resolve it, the tracks do not.
- **One file under many roots.** `+n OTHERS` stands the file's whole path, so
  it keeps exactly the conversations it counts, and not those that touched the
  same file in a worktree or on another machine. `file:lib/corpus.ts`, typed,
  keeps all of them, and with them any other project's file of that name.
- **The transcript's foot sentinel with XRAY off.** `reader.contract` asks
  `turnsShown < script.turns.length`, which is never true, so a long
  conversation scrolls through its first six turns and stops. With the log on
  it uses `script.total` and works; with it off it was left as it was to keep
  the budget. One word mends it.
- **Ingest: titles and workspace names.** A Codex conversation's title can be
  its raw `<environment_context>` block, and some workspace names are encoded
  paths such as `-users-kaygee-code-siftd--7`; both reach the sheet and the
  list as they are.
- **The Atlas on the owner's server.** It needs its own embeddings index (about
  half was built when this was written).
- **Display-P3 field canvases.** Tried and reverted ("Exact"): a P3 bitmap cost
  a pointer move about 1.5 ms more at device scale 2.
- **Isolated preview services.** The preview services share the project's
  `.venv`, so a dependency change under one shows in the others.
- **`j` past the loaded turns.** In a long conversation `j` beyond what has
  loaded leaves its turn low on the page with the focus behind it, as before
  the identity slice; the fix is a task in the App after the transcript lands.
- **The core on touch.** The first tap on the drill core lays its beds; the
  second goes to a turn.
- **Press travel on the stage's keys.** They shrink under the pointer instead
  of travelling ("Sanity checks: the identity slice"); travel there needs a
  press state Exact can paint without a handler.
- **Night on a Prussian sheet.** A critic's boldest move, not taken: the stage
  and the certificate printed on a true Prussian ground (about `#173a6b`) lying
  in the deep bath. It would need every ore, the chalk and the pyrite proved
  again on that ground, and lapis kept from sinking into it.
