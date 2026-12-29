# The sieve: timing sheet

`README.md` says what the page is and what its words mean ("Words"); this file says what moves, how
long, on which curve, and what deliberately does not. A number here is the code's: change one,
change both. A name in backticks is the code's too, which keeps its old words for now: a filter's
`bay` is what it holds back, the `tray` the list of that, the `slot` the place for the next
filter, the `hopper` the `ALL` key and where conversations fall from, the `core` the column of
turns, the `lane` the rows of what runs now, the `papers` the X-Ray's three lists. A **dot** is one
conversation in the picture, whatever its shape.

## The stance

The list is the interface and it never animates: a sift redraws the rows in the frame the answer
lands. The dots are the explanation: they trail the list by a few hundred milliseconds and
show the cause, a moved thing sliding to where it went. Nothing waits for them and nothing is
blocked by them. So the budget is split in two:

| Layer | Budget | Why |
|---|---|---|
| What you act on: rows, counts, field, focus, selection | 0 ms | Driven from the keyboard, tens to hundreds of times a day |
| What explains: dots, `bays`, the pan's edge, the reader arriving | 120 to 460 ms, transform and opacity only | It keeps your sense of place; it may lag, it may not block |

The dots fly on the stage above the list, so a dot never crosses a line you are reading.
(The first build drew them on top, and a reviewer counted 222 of 462 dots in flight inside the
list's rectangle.)

## Tokens

Two curves and a few durations carry everything in the DOM. Every one of them is `none` under
reduced motion (`still`).

| Token | Value | Use |
|---|---|---|
| press | 70 ms `out` | a boxed key down its shadow, and a latch |
| quick | 120 ms `out` | a card fading in, a tag added |
| exit | 140 ms | a `bay` removed, a `tray` put away: shorter than the way in |
| standard | 180 to 240 ms | the assay's face (180), a `tray` (200), the reader (220), the pan's edge and the `bays` (240) |
| flight | springs, not durations: "The field" | a dot crossing the table |
| out | `cubic-bezier(0.23, 1, 0.32, 1)` | what enters, lands or travels |
| drawer | `cubic-bezier(0.32, 0.72, 0, 1)` | the pan's edge, the `bays`, the `tray` |

## The field

**The stage.** The `hopper`, every `bay` with its wire, and the pan's field share one full-width
stage under the bar (238 px at a window 900 px tall), all on one floor line; the list runs under
it and never moves with it. With no draft the `slot` is an 18 px dashed wire; a draft or a filter
opens a `bay` to its width and the field gives up that room, on the drawer's 240 ms. The stage's
floor is the only wall in a flight. On the assay and in a conversation the stage is a 48 px
ribbon of chips. A narrow window's strip is the field alone: what a filter holds is said on its
chip, and its dots leave the strip toward the chip, up and to the left, fading as they go.

**The surfaces** (`lib/field/draw.ts`). `fieldStill` keeps what rests and redraws whole once per
answer. `fieldFly` draws what moves, the screens' wire, the layers while they morph, the
selected, open and running dots' rings, the brush and the ghost arcs. `fieldLoupe`, 480 px
wide, stands round the pointer and draws the loupe and the hovered dot's ring and swarm. A
resting field draws nothing and asks for no frame.

**Sizes and shapes.** At 1,200 or fewer passing the committed filters (and by `WHEN` the draft too, so that
Return changes nothing in the pan but its place; a span under the hand would pour again at every move, and
waits until it stands), the dots are large: circles
(diamonds for sub-agents) of 5, 7, 9 or 12 px by token class, one scale for all: the largest,
not below half, at which the tallest crest stands 8 px under the band's top.

- The mounds are poured. Every single dot, lab by lab and in an order hashed from its id, drops
  at its true time and rests in the pocket that is lowest for the least travel, so a busy hour
  is a mound with a rounded crest and flanks at an angle of repose, never a column. Dots keep
  1.5 px between, give or take 1.1 by hash, so equal dots do not settle into rows.
- A swarm of four or more is a bunch: its parent at the foot, its children clinging round it,
  set down whole where it fits near the parent's time. Everything else keeps 4 px of air from
  it. At rest no thread is drawn: a bunch reads by adjacency and its air. Pointed at or
  selected, its thread lights in short hops behind its dots.
- On `PLATE` they are translucent discs with a 1 px full-ore rim, all alike; trails are thin curves that
  fade to nothing; a session over 12 hours (one that was resumed) has a 24 px tail; a swarm's
  comb shows only when it is pointed at or selected. In `WHERE`, `VIA` and `BY` a compartment's
  dots lie in offset rows.
- Past 1,200, `WHEN` is a smoothed horizon stacked by lab, the commonest lowest, raised to fill
  70% of the band; its kernel is renormalised at the clock's ends, so a steady rate stands as
  high at "now" as in the middle. The costliest 60 to 120 float as jewels a few px above the
  ridge. Every other kept dot rests inside its own lab's layer and is drawn only while it
  flies. The other four arrangements are squares of 1.5 to 6 px.

**Flight** (`lib/field/sim.ts`). Every dot is a body on two springs to its rest point: across
K 1,020 and ζ 0.9, up and down K 510 and ζ 0.7, `c = 2ζ√(K·m)`. Its mass is `1 + log10(1 +
cost/$0.10)`, and 1 when unpriced: a dear conversation is slower to move and settles harder. A
departure is tossed upward `J/m`, J = 5,880 px/s times the trigger's factor. It is stepped in
fixed 1/120 s steps, each the damped spring's exact transition for that mass (semi-implicit
Euler at that step lofted a free dot 96 px, not 120). Contact is resolved between steps: the
stage's floor is the wall (restitution 0.2, friction 0.85), so a dot that overshoots lands on
it.

| The model, stepped at 60 Hz | free | $1 | $20 | $1,000 |
|---|---|---|---|---|
| apex of a full toss (a filter removed or reversed, first pour) | 119 px | 83 | 66 | 53 |
| within 2 px of a 900 px trip, full toss | 333 ms | 450 | 533 | 633 |
| asleep (0.3 px, 6 px/s) | 417 ms | 567 | 683 | 817 |

`tests/field-flight.test.ts` holds the bounds, as the dots are drawn.

| Trigger | Toss |
|---|---|
| a letter typed, a brush | 0.5 |
| commit | 0.25 |
| a filter removed, or reversed | 1 |
| arrange (heap to plate and back is the showpiece) | 0.35 |
| open, close (to the spine and back) | 0 |
| news of the archive: the new fall from the `hopper` | 0 |
| first pour, once a visit | 1, oldest first over 500 ms from the `hopper` |

No stagger anywhere but the pour: mass spreads the arrivals. A new answer moves rest points
only; velocity carries, and nothing is tossed again within 350 ms. A frame longer than 100 ms
advances the flight by 50 ms, so a stall does not swallow the motion; a clock jump of a second
or more (the test driver, a hidden tab) lands everything at once, as reduced motion does. A
streak trails each flying dot: its velocity over the last 80 ms, 1 px, its ore at 35%. A
flying swarm streaks once, behind its parent, and its children ride the stretching thread as
dots.

**One sun on a flight.** By Day a kept dot casts a hard 1 px shadow down-right; one in flight
is lifted off the plane, so its shadow is 1 px longer for every 36 px it still has to travel (to
4 px) and settles to 1 px as it lands. By Night nothing casts; a dot bound for a `bay` flies as
the unexposed paper with its ore as its rim, one bound for the pan in its lab's own colour, so a commit
shows what each filter caught the moment it is caught. A dot flies as it will rest: all ore if it
is one of the costliest, thinned if it is not (README, "Colour").

**The layers' morph.** A new answer's horizon, mounds and drifts grow from the last answer's
shapes over 460 ms on `out`, drawn on the fly layer meanwhile and laid into the still bitmap
once. A dot that rests inside a layer dissolves into it over the last 24 px of its flight and
emerges from it over its first.

**Painting.** The args draw in the input's own task only retargets, and the paint waits for the
next animation frame, so the list's task carries no canvas work. Dots are `source-over` in
both schemes: at 20,000 `multiply` charred a dense heap's base to black and `lighter` burnt dark
mode's peaks to white. Added light is kept for dark mode's trails and the capped glow, a halo of
the stone's own ore laid beneath the stone.

- A flight of more than 2,000 awake dots (`SHED_AWAKE`) sheds by count, whatever the clock
  says: no streaks, no threads or trails in flight, no shadows, and its diamonds fly as
  `fillRect` squares. Each of those was one long path, 100 to 500 ms of software raster in an
  arrangement's first frames. Every dot is still drawn.
- Over budget besides (two frames in a row over 20 ms; the draw has no clock to time itself) the
  field sheds a level each time: the streaks, the plate's trails, then the toss. Never a dot,
  and never the glow, or a stone that landed during a heavy flight would stay unlit.

**The screens' wire.** Each screen is a weir fin standing on the floor line, its openings its
weave: 16 nodes (K 900, ζ 0.25) that bow up to 3 px where dots pass or strike, and ring out in
about 550 ms. By Day its slatted shadow bows with it. The screen rides with its unit on a
critically damped spring of the drawer's 240 ms.

**The loupe** (`lib/field/lens.ts`, on its own canvas). Over `WHEN` and `PLATE` at a normal
count it is a 180 px slab, a fisheye on x that magnifies up to 6 times. Over the dense horizon
it is a pane of glass: under it every kept conversation of its span but the jewels is a dot,
magnified evenly and stacked from the floor in its own time column. It eases in on a critically damped spring (ω
30, K 900); nothing else in it eases. The nearest dot, held within 4 px, is ringed in its own
shape inside a pyrite reticle, with a leader to the card's nearest corner and a crosshair to its
true start on the ruler, all drawn at once with the move. It rings a dot only where the reticle
stands whole inside the pane (`PANE_CLEAR`, 23 px in from either edge). The jewels lie on the pane where
they stand at rest. What is on top under the pointer is ringed, a jewel before a dot, else the
nearest of either; a jewel is held until the pointer is 1.5 px off its ink. The card fades in fresh
(120 ms) and never slides. The loupe's canvas moves only when the pointer leaves its middle 240
px; a hovered swarm that reaches past it is drawn by the fly layer outside the slab (the card's
source says `spill`).

**Ghost arcs** (`lib/field/ghosts.ts`). Pointing at a `bay`, or focusing the key that removes its filter, draws where
up to 200 of its catch would land were it gone. The sample is shared among the destinations in
proportion, every one at least one; within one, the heaviest first, the unpriced given their
share. Nothing in them moves: they are drawn in the paint of the hover that asks for them and
cleared with it, only while the field rests, and not beside an open conversation.

- *The curve.* Each arc is one parabola from the catch's crest to its dot, chosen among those
  that clear the `bays`' crests, the pan's heap and every readout. Its apex rises with the
  distance and is lower for the dear. Arcs bound for one place fan their apexes by rank, so a
  bundle is a spray and none runs along a shared ceiling. On the compartments one that would run
  inside a column it cannot clear is drawn only from the crest, fading out short of it.
- *The ink.* A drafted line, dashed 2.25 on and 1.75 off, with a tick at its apex. It ramps in
  over the first 24 px, so a short hop is as visible as a long sail. Arcs that run together
  share their ink. On paper it is the lab's ore laid over; by Night the lab's lit tint, added as
  light.
- *The landings.* An open ring on the pan's surface at its true time (and cost, on `PLATE`), in
  a short talus along a downstream `bay`'s crest, or in the next `slot` of its compartment's own
  packing. One outside the pan's clock lands in the gutter past that edge, under `N EARLIER` or
  `N LATER`. Every destination carries its true count, not the sample's.

**The brush.** A press on empty field or the ruler (within 6 px of a dot it opens the dot)
and a drag: two 1.5 px dams with the kept wash between, snapped outward to the axis's minor
unit, writing the draft `on:A..B` as typing would. The list follows at most every 100 ms. Return
adds it; Escape clears it.

**Measured** (`tools/sample.mjs --canvas`, headless Chromium, software raster, 1440 by 900,
20,000 conversations, November 28; medians of three runs, from the input; "callback" is Exact's
frame callback: step, draw, record, replay).

| Event | scale | longest frame | frames over 34 ms | callback median / p95 |
|---|---|---|---|---|
| commit (`sqlite`, Return) | 1 | 150 ms | 1% | 0.6 / 10.9 ms |
| | 2 | 167 | 3% | 0.5 / 12.4 |
| a filter removed (all 20,000 move) | 1 | 33, after a first frame at 211 to 227 | 0% | 3.5 / 16.7 |
| | 2 | 50, after a first frame at 225 to 227 | 7% | 2.4 / 21 |
| heap to plate (all move) | 1 | 100 | 3% | 16.0 / 22.3 |
| | 2 | 117 | 4% | 17.4 / 29.4 |

The aim is no frame over 34 ms and a callback median under 8 ms. Heap to plate misses the
second, as long as dense `PLATE` is small squares. These were taken before the list was virtual,
and a removal's first frame was mostly the list's. The pointer move's cost is in `README.md`,
"Testing and measuring".

## The events

Roles: the lead is what you watch; support carries it; decoration could go; static does not
move. Where a table says "travel", read "Flight" above.

### 1. Typing a draft (every letter; the sift follows 110 ms after the last)

| Element | Role | Duration | Motion |
|---|---|---|---|
| Rows, counts, held numbers, the assay strip | Static | 0 | redrawn: the answer |
| Dots that change pile | Lead | travel, toss 0.5 | fly to the new pile; a draft's `bay` is drawn at 35% |
| The `slot` | Static | 0 | its label is the filter the hand is on |
| The next filter of the same draft | as Return, below | | the `slot` rides on one unit; the one before has its `bay`, under a dashed plate |
| A filter that waits for the server | Feedback | 1,600, endless | the word `SEARCHING` on its plate breathes; the last answer stands |

The `slot` is always there, so the pan does not jump sideways on a first letter. The suggestions
take the place of the pan's nameplate while you type, so they push nothing down on a wide
window. (On a narrow one they are a strip that pushes the list down.) A row under a word is its
short form until its passage arrives and then stands a line taller; the row under the hand stays
where it is ("The list", `README.md`).

### 2. Committing a filter (Return)

| Element | Role | Duration | Motion |
|---|---|---|---|
| The `slot` becomes a screen | Lead | 0 | dashed to solid |
| The pan's edge and its ground, the next `slot` | Support | 240 `drawer` | ride right one unit |
| Kept dots | Support | travel | follow the pan; the field also refits to what is kept |
| The screen's wire | Decoration | about 550 of ringing | bows up to 3 px where dots strike or pass |
| Rows, the pan's head, the assay strip | Static | 0 | redrawn where the pan now stands |

The pan is two things here: its ground and edge, which ride, and what is in it, which is redrawn
at once. The wire's ring is the one place this sheet spends motion on a keyboard action besides
the strike: it is drawn on the stage, not on anything you read.

### 3. Removing a filter (its key, or Backspace with nothing written)

| Element | Role | Duration | Motion |
|---|---|---|---|
| The unit | Lead | 140 | opacity to 0; out of the layout at once |
| Units to its right, the pan | Support | 240 `drawer` | close the gap, together with the exit |
| Its dots | Support | travel | to the next filter that holds them, or the pan |

Keeping what it holds back instead is the same without the exit: the dots trade places.

### 4. Pulling out a `bay`'s `tray`

| Element | Role | Duration | Motion |
|---|---|---|---|
| The `tray` | Lead | 200 `drawer` in, 140 out | translate x from -12 px, opacity from 0 |
| The list | Static | 0 | redrawn narrower, beside the `tray` |
| The pan | Static | | not dimmed: it is still the answer |

The `tray` comes out beside the list, under the field, so what is held and what is kept are read
side by side and no title is cut.

### 5. Arranging the picture (`WHEN`, `PLATE`, `WHERE`, `VIA`, `BY`)

The kept dots travel to the new columns together, toss 0.35; the columns' names are redrawn,
because they are controls. This is the showpiece, a pointer action used a few times a session.
It gets the same travel as a sift; nothing is added for show.

### 6. Opening a conversation

| Element | Role | Duration | Motion |
|---|---|---|---|
| The reader | Lead | 220 `out` | opacity from 0, translate x from 12 px |
| The list becoming the rail, the assay strip, the field | Static | 0 | cut |
| Kept dots | Support | travel, no toss | to the spine beside the rail |
| The head | Static | 0 | there at once, from the listing; `OPENING` comes late (300, linear) under it if the turns do |

Closing is a cut: the reader is gone and the list is back in one frame, and the dots travel
home. A width cannot be eased in Exact, and easing the height of the stage slid the rows and
cost a layout a frame. Opening and closing are keyboard actions: cuts, with one entrance.

Stepping by turn (`j`, `k`) is instant; the pyrite line on the `core` moves in the frame of the
key, and nothing rolls. A press on the `core` may glide
there. Stepping to the next kept conversation is repeated quickly: its content is replaced with
no transition.

### 7. The assay, and its one performance

| Element | Role | Duration | Motion |
|---|---|---|---|
| The incoming face | Lead | 180 `out` | opacity only; the outgoing one is gone at once |
| **What it counts by, switched (conversations, tokens, cost)**: every figure on screen | Lead | 460 `out` | geometry: the tokens' bars, the days' radii, the dial's rim |
| Numbers, sentences, captions, tables, the card | Static | 0 | redrawn in that same frame |
| The tokens' bar names and kinds | Support | 460 | the old fade out over the first half, the new in over the second; never overprinted |
| A figure scrolled out of view | Static | | draws nothing; cut to the answer when it comes back |
| A sift, a draft, a resize | Static | 0 | every figure cut to the new answer |

Switching what it counts by is the page's one performance: it re-proportions the tokens (cache reads
collapse from nearly all the tokens to about half the dollars while output swells), and the days
and the dial with it. The canvas tweens from the geometry it shows, so a second switch
in mid-flight starts from where it is. Bars do not grow from nothing when the page opens, and a
sift is not a performance.

### 8. Feedback

| Element | Duration | Motion |
|---|---|---|
| A row, chip or legend pointed at | the host's | a wash; nothing moves |
| A press on a boxed key | 70 `out` | down its shadow, 2 px and 2 px, and back up on release. The travel is the key's own pointer state, so nothing else redraws |
| A press on a key that starts a heavy redraw (`KeyHeavy`) | the host's | it shrinks under the pointer |
| A switch latched | 70 `out` | stays down and inverted (pyrite for a pick) until released |
| An assay key latched (the weeks, an hour, a weekday) | 0 | down and inverted at once |
| The `hopper`'s key rising or settling flush | 70 `out` | the same travel: it gains its shadow when there is a filter to remove |
| A filter struck (added, reversed) | die 170 `out`; plate 900 `out` | "The strike" |
| A dot under the pointer | 0; its card 120 `out` | "The loupe" |
| The selected row | 0 | a wash and a 3 px pyrite rule |
| A tag added | 120 `out` | opacity from 0, scale from 0.95 |

**The strike.** Adding a filter is the instrument's one verb, so it is the one that gets a
flourish in the chrome: Return drives the field's `SIFT` die into the plate (a 1 px press, a
flash of pyrite, back), in the frame the `stand` sound clacks (with sound on) and the wire
starts to ring, and the filter's nameplate arrives hot and cools. Nothing waits for it: the stack,
the list and the counts are redrawn in the same action. It is CSS alone, and no timer ends it: a
timer that let the plate go changed the App's state in the middle of the flight, and the dots
landed late.

### 9. The first pour (once a visit)

Every dot falls from the `hopper` to its place, oldest first over 500 ms, tossed at full force
and faded in from 0: the only stagger in the field. Rows and counts are there as soon as the
archive answers, and nothing waits for the pour. It is the only delight on the sheet, spent
where it is rare and first.

### 10. What a conversation shows (thinking, tools, one family, failures)

The blocks that appear are there at once and the turn being read stays put. The `core`'s beds
switch at once too: a kind that is shown has its hatch, one that is not is a flat matte band. A
layer key travels 70 `out` and stays latched while its layer is shown.

### 11. The atlas

Two canvases redrawn on every frame the view moves, and a third for a span of days that moves; the names are DOM (`lib/atlas/view.ts`,
`lib/atlas/draw.ts`, `atlas.contract`).

| Element | Duration | Motion |
|---|---|---|
| The view, on a jump (`+`, `-`, `0`, the boxed keys, a name pressed, Return in the list of places) | 160 `out` (`GLIDE_MS`) | one glide in which every point moves on a straight line; the names follow with a CSS `translate` on the same curve |
| The view, in the hand (a drag, the wheel, a trackpad's pinch) | 0 | 1 to 1, no ease: the wheel zooms about the pointer. A wheel during a glide moves the glide's target |
| The contours and the names that print | 0, 180 after the view rests | cut again once for the settled view; while the hand moves, the last cut is drawn |
| A sift, a draft, an area standing | 0 | the dots' ink changes in that frame; no name moves |
| The loupe's ring, threads and card | 0 | not drawn while a glide runs; then the shared card, which never slides |
| A span of days in the hand | 0 | 1 to 1: its dots are lit in that frame. The figures, the places and the box follow about every 320 ms, and at once when it is let go |
| `PLAY` | 16,000 for all the days there are (`PLAY_MS`), linear | the span goes on to the last day, or fills from the first. What came in the last 7 days is drawn 0.9 px larger (`FRESH`); behind a span that goes along, the 21 days it has left fade (`FADE`). With reduced motion it steps every 700 ms, with neither |
| The dial, turned | 60 to 320 `out` by how far (`TURN_MS`) | every dot goes on a straight line from where one setting has it to where the next does, and a dial in the hand is followed as it goes. The contours, the names and the areas are off meanwhile and come with a cut, 330 after the hand rests. With reduced motion: a cut |
| An area being drawn | 0 | the pyrite line follows the pointer, a vertex each 4 px |
| A place with attention (its row in the list, its card, a printed name pointed at) | 0 | its card over the legend, its dots ringed in pyrite, its name placed ahead of the others: all of it a cut, on and off. Escape lets it go before it leaves the page |

At rest the sheet draws nothing. A map still being made is asked for again every 4 s with no
spinner and no skeleton.

### 12. The X-Ray

`X-RAY` and the `papers`' keys travel 70 `out`, as boxed keys do. Everything else is a cut: the
rail and the log trade places in one frame, a `paper`'s section is there at once (above the
transcript while its top is in view, else as a sheet over it that moves nothing), and the
cursor, the scrub and the readout stand at the turn in the frame of the pointer or the key. Text
is never animated in a scrub.

### 13. What runs now

| Element | Duration | Motion |
|---|---|---|
| `WORKING`'s mark | 2,400, endless | its opacity breathes to 40% and back; nothing else on the line moves |
| A line that changes, begins or ends | 0 | redrawn at once. The order holds while a pointer or the focus is in the `lane` |
| The `lane`'s room | 0 | changes with the list's own redraw, or for its key |
| `1 YOUR TURN` | 70 `out` under a press | there or not, at once, in a room that is always kept; no pulse, no sound |
| New words at the reader's foot | 0 | there at once, and the page with them while the foot is in sight; else the page stays and `N NEW BELOW` counts |
| A running dot's ring | 0 | drawn with the fly layer, carried by its dot in a flight |

## What does not move, and why

1. Rows. They are the interface; a stagger on a list that is redrawn per letter is a queue.
2. Numbers. No digit roll: it is lovely at one change a minute and noise at ten a second.
3. A row pointed at. No lift, no scale: a dense list under a moving pointer shimmers.
4. The pan when a `tray` is out. No dimming: it is still the answer.
5. Anything while data loads. No skeleton shimmer: it claims more of a wait than there is.
6. The assay's bars, the list beside a `tray`, the list becoming the rail, the reader leaving:
   cuts, for the reasons given at each.
7. The atlas in the hand. A wheel, a drag and a pinch are 1 to 1: an ease on them would trail
   the pointer, so only a jump glides.
8. The log's cursor, its readout, and the atlas's place card. A pointer run down a log or a
   list of places is a scrub: what faded in would still be arriving when the next row took it.
9. The transcript under a `paper`'s sheet: it is what the reader is reading.

Also declined, knowingly: anticipation, ambient loops, hover lift, and a rest after each
sequence, which would swallow the next letter.

## Reduced motion

Every transition and keyframe is `none`: the same states, reached at once. The pour, the toss,
the streaks and the wire's ring are not played; the field's springs are solved to rest in one
step and the layers do not morph; the loupe does not magnify or ease, its ring and card stay;
the ghost arcs, which never move, are the same; the atlas's jumps do not glide; sound plays only
a filter added, removed or reversed. A boxed key still goes down and a switch still latches, with
no travel between; the die does not strike and a struck plate arrives cool. Colour changes on
hover and selection stay, because they are state.

## How it is checked

By measurement, not a screenshot. `tools/sample.mjs` samples positions on every animation frame
from the input itself: an element that moved in at least four consecutive frames eased; in
fewer, it jumped. For each event above the lead eases, the static things do not move, the last
move lands inside its budget, and with `--reduced-motion` everything jumps. The field has no
elements to watch: `--canvas` records each frame's interval and Exact's frame callback until the
last frame a field canvas asks for, and a second at rest after it must show 0 draws and 0
callbacks. `--pointer-cost` times one hover move. The journeys read the draw through the
`fieldProbe` source, since a journey cannot read pixels.

Some of it only an eye can judge: whether a dot merging into the horizon reads as joining it
and not vanishing (scrub a commit at 20,000 at quarter speed), whether the arcs read at a glance
as where the catch would go, and whether the reader arriving and the list folding read as one
object.
