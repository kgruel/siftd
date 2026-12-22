# The sieve: timing sheet

Written before the build, from the raw material (the saved posts and what is
behind them, the reel's filmstrips, Emil Kowalski's skills, Interface Lineage),
and amended on November 28 where a measurement or an independent review
disagreed: each amendment says so. The source of each number is named.
`README.md` says what the sieve is; this file says how it moves and why.

## The stance

The list is the interface and it never animates: a sift redraws the rows in the
same frame the answer lands (Interface Lineage, *Filter in Place*: redraw inside
0.1 s). The grains are the explanation: they trail the list by a few hundred
milliseconds and show the cause (*Animate the cause*: a moved thing slides to
where it went). Nothing waits for them and nothing is blocked by them.

So the budget is split in two:

| Layer | Budget | Why |
|---|---|---|
| What you act on: rows, counts, field, focus, selection | 0 ms | Keyboard-driven, tens to hundreds of times a day (Emil: never animate keyboard actions) |
| What explains: grains, bays, the pan's edge, the reader arriving | 120 to 460 ms, transform and opacity only | Spatial consistency; it may lag, it may not block |

The grains fly on the stage above the list (Wave 1: "The stage", below), so a grain
never crosses a line you are reading. (Amended: the first
build drew them on top, and a reviewer counted 222 of 462 grains in flight
inside the list's rectangle.)

## Tokens

Three durations and two curves carry about everything (LottieFiles: one
signature easing, a three-value palette).

| Token | Value | Use | Source |
|---|---|---|---|
| quick | 120 ms | hover, press, a chip appearing, an exit | Emil 100 to 160 press; LottieFiles 120 to 180 |
| standard | 200 ms | a panel, a bay, a bar re-proportioning | Emil dropdowns 150 to 250 |
| flight | springs, not durations: see "The field" | a grain crossing the table | sieve-A §4–5; amended in Wave 1 |
| out | `cubic-bezier(0.23, 1, 0.32, 1)` | everything that enters, lands or travels | Emil's strong ease-out |
| drawer | `cubic-bezier(0.32, 0.72, 0, 1)` | the pan's edge, the rail, the tray | Emil (Ionic's drawer curve) |
| exit | 0.7 of the entrance, same path back | every exit | LottieFiles 65 to 75%; the reel's toast measured about 300 in, 170 out |

(Amended in Wave 1: the grains' CSS travel, its three lanes and its `out` curve
are gone with the DOM grains. Grains are drawn on a canvas and fly on springs;
"The field" below is their sheet. The tokens above still time the DOM: the
pan's edge, the tray, the reader, the units.)

## The field (Wave 1: every grain on a canvas)

**The stage** (Wave 1, from the owner's playtest). The hopper, every bay with its
wire, and the pan's field share one full-width stage under the bar (about 240 px:
the pan's head on one line, VIA and BY side by side, the field, its ruler), all on
one floor line; the list runs under it at full width and never moves with it. A
held grain piles on that floor against its wire (on PLATE, at its cost's height in
its bay). With no draft the slot is an 18 px dashed wire; a draft or a mesh opens a
bay to its width and the field gives up that room (the units ride on the drawer's
240 ms). The stage's floor is the only wall: the list is below the stage and out of
every flight. On the assay and in a conversation the stage is a 48 px ribbon of
chips (a mark, a held-versus-kept bar, the held count, turn over, lift, press for
the tray) and the page has the full width under it. A narrow window's strip is the
field alone: what a mesh holds is said on its chip, and its grains leave the strip
toward the chip, up and to the left, fading as they go.

Every conversation is drawn, to 20,000, on the stage's Canvas 2D layers
(`lib/field/`): `fieldStill` keeps what rests and redraws whole once per answer;
`fieldFly` draws what moves, the screens' wire, the strata while they morph,
the selected and the open grain's rings, a hovered row's ring, the brush and
the ghost arcs; `fieldLoupe`, 480 px wide, stands round the pointer and draws
the loupe and the hovered grain's ring and swarm ("A pointer move", below). A
resting field draws nothing and asks for no frame (measured at `ea27708a`: 0
draws and 0 frame callbacks in the second after the event, in 24 of 24 runs).

**Sizes and shapes.** At 1,200 or fewer passing the committed meshes, field
grains are beads: anti-aliased circles (diamonds for sub-agents) of 5 / 7 / 9 /
12 px by token class, one scale for all: the largest (not below half) at which
the tallest crest stands 8 px under the band's top; at half scale a bead that
would stand higher goes sideways instead. The heap is poured (pass two, from
the owner's playtest: a swarm had been a three-wide ribbon with a thread lattice
through it, mounds flat-topped blocks clipped at the band's top). Every single
bead, lab by lab (commonest lowest) and in an order hashed from its id (so the
pour has no direction), drops at its true time and rests in a pocket: the one
lowest for the least travel, a pocket d px away sitting at least 0.8 d +
0.014 d² lower. So a busy hour is a mound with a rounded crest and flanks at an
angle of repose, never a column; beads keep 1.5 px between, ± 1.1 by hash, so
equal beads do not settle into rows. Then each swarm of four or more, largest
first, is a bunch: built on level ground (its parent at the foot, its children
dropped round it on a bell, clinging to it), set down whole where it fits near
the parent's time (it moves aside while that is 0.6 px lower per px), and poured
there for real, no child lower than the parent's foot; everything else keeps
4 px of air from it. Smaller swarms pour with the single beads. At rest no
thread is drawn: a bunch reads by adjacency and its air (a faint wash of ore
round each bunch was tried and dropped: bunches tile the busy mounds, so it
muddied them). Hovered or selected, its thread lights in short hops behind its
beads. In flight a swarm streaks once, behind its parent; its children ride the
stretching thread (spawn order) as beads, and the thread is gone when the last
lands. On the plate they are translucent discs (fill about 0.55, a 1 px
full-ore rim); trails are thin curves that fade to nothing, a session over 12
hours (resumed) is a 24 px tail, and combs show only for the hovered or
selected swarm. In `WHERE`, `VIA` and `BY` a compartment's beads lie in offset
rows. Past 1,200, `PLATE`, `WHERE`, `VIA` and `BY` keep the dense field's 1.5 to
6 px squares (Wave 2); `WHEN` is the horizon.

**The dense pan** (pass two, Note 4). Past 1,200 on `WHEN` the kept are a
smoothed horizon stacked by lab (the commonest lowest) over the heap's own
columns, so it and the grains agree, raised to fill 70% of the band; its kernel
is renormalised at the clock's ends, so a steady rate stands as high at "now"
as in the middle. The costliest 60 to 120 float as jewels a few px above the
ridge, lifted up to 16 px more by cost rank and relaxed into the nearest free
place within 12 px of their time. Every other kept grain rests inside its own
lab's layer in its column and is drawn only while it flies.

**The strata's morph** (pass two). A new answer's horizon, mounds and drifts
grow from the last answer's shapes over 460 ms on `out`, drawn on the fly layer
meanwhile and laid into the still bitmap once. A grain that rests inside a
layer dissolves into it over the last 24 px of its flight and emerges from it
over its first. Reduced motion and a resize jump.

**Flight** (direction, "Flight"; sieve-A §4–5; retuned November 28, below). Every
grain is a body on two springs to its rest point, across K 1,020, ζ 0.9 and
vertical K 510, ζ 0.7, `c = 2ζ√(K·m)`, mass `1 + log10(1 + cost/$0.10)`
(unpriced: 1). A departure is tossed upward `J/m`, J = 5,880 px/s × the
trigger's factor. Stepped in fixed
1/120 s steps, each the damped spring's exact transition for that grain's mass
(amended: semi-implicit Euler at 1/120 s lofted a free grain 96 px, not 120;
its damping step is too coarse). Contact is resolved between steps: the stage's
floor is the wall (restitution 0.2, friction 0.85), so a grain that overshoots its
rest lands on it. (Amended with the stage: the list, a tray and the reader were
walls when the bays stood beside the list, and grains climbed its face.)

| model stepped at 60 Hz | free | $1 | $20 | $1,000 |
|---|---|---|---|---|
| apex of a full toss (lift, turn-over, first pour), sampled at 120 Hz | 119 px | 83 | 66 | 53 |
| within 2 px of a 900 px trip, full toss | 333 ms | 450 | 533 | 633 |
| asleep (0.3 px, 6 px/s) | 417 ms | 567 | 683 | 817 |

Measured by stepping the model itself (`lib/field/sim.ts`, unchanged at
`ea27708a`) at 60 frames a second, as `tests/field-flight.test.ts` does. The test
asserts bounds, not these figures: the free within 290 to 360 ms, the dearest
by 660, arrivals in order of mass, each asleep within 200 ms of arriving and by
820. The apexes are sampled at 120 Hz, where they are the direction's to the
pixel. The comment in `sim.ts` gives 542 ms for $20, stepped at 120 Hz: the
arrivals move by about a step with the step rate.
(Amended, November 28: at the direction's K 680 / 340 and J 4,800 the same
trips come within 2 px at about 410 / 550 / 660 / 760 ms and sleep by about
980, later than its "300 / 540 / 660 ms", which were for a trip without a toss;
with one, the vertical spring (ζ 0.7) rings out the loft. Sieve-A's remedy is
taken: K × 1.5, and J × √1.5, because an apex goes as J/√(K·m), so the lofts are
unchanged and the whole flight is about the old one 1/√1.5 as long. ζ is kept:
with it the arrivals fall inside the direction's 300 to 660 ms. The sound's
landings are predicted from the same constants, so they moved with them; the
screens' wire has its own springs and is unchanged.)

| Trigger | Toss | At 20,000 (stand-in, `ea27708a`): the last field frame after the input |
|---|---|---|
| draft keystroke, brush | 0.5 | |
| commit | 0.25 | about 1,400 ms (the field refits to what is kept) |
| lift, turn-over | 1 | about 910 ms, in the air for about 0.6 s after a stall of about 226 ms |
| arrange (heap ⇄ plate is the showpiece) | 0.35 | about 750 ms |
| open, close (to the spine and back) | 0 | |
| first pour, once a visit | 1, oldest first over 500 ms from the hopper | |

No stagger anywhere but the pour: mass spreads the arrivals. A new answer
moves rest points only; velocity carries (no re-toss within 350 ms). A frame
longer than 100 ms advances the flight by 50 ms, so a stall does not swallow
the motion; a clock jump of a second or more (the test driver, a hidden tab)
lands everything at once, as reduced motion does. A streak trails each flying
grain (its velocity over the last 80 ms, 1 px, its ore at 35%). A swarm is
threaded: in flight the thread stretches between its beads.

**One sun on a flight** (identity slice). By Day a kept bead casts a hard 1 px
shadow down-right; one in flight is lifted off the plane, so its shadow is 1 px
longer for every 36 px it still has to travel (to 4 px) and settles to 1 px as
it lands. It is laid in the same frame as the grain, one path an offset, and
only where beads are drawn: a flight of more than 2,000 awake grains, or the
dense field's squares, casts nothing. By Night nothing casts; a grain bound for
a bay flies as the unexposed paper with its ore as its rim, one bound for the pan
in its ore, so a commit shows what each mesh caught the moment it is caught.

**Painting.** A new answer's paint waits for the next animation frame: the
args draw in the input's own task only retargets, so the list's task carries
no canvas work (measured: the field adds about 5 ms to a commit's 86 to 99 ms
task, against 81 to 93 ms with the draw stubbed out; the DOM field's stall was
330 to 450 ms). Grains are drawn `source-over` in both schemes (amended from
the direction's `multiply` and `lighter`: at 20,000 multiply charred a dense
heap's base to black and `lighter` burnt dark mode's peaks to white, erasing
the ores); added light is kept for dark mode's trails and the capped glow
(`lighter` at 0.3, a halo of the stone's own ore laid beneath the stone, which
is drawn over it, so the stone keeps its lab's hue; amended in pass two: the
glow was added over the stone and whitened the heaviest). A flight of more than
2,000 awake grains (`SHED_AWAKE` in `draw.ts`) sheds by count, whatever the
clock says: no streaks, no threads or trails in flight, and its diamonds fly as
`fillRect` squares (each of those was one long path, 100 to 500 ms of software
raster in an arrangement's first frames at 20,000). Every grain is still drawn,
and at 1,200 or fewer nothing is shed. Over budget besides (two frames in a row
over 20 ms; the draw has no clock to time itself) the field sheds a level each
time: streaks from the second, the plate's trails in flight from the third, the
toss at the fourth (the first level was the glow's). Never a grain, and never
the glow: it is laid as the lit stones land, or one that landed during a heavy
flight would stay unlit until the next answer.

The stage's canvases are the stage's size (1440 × 238 at that width) only
because they set `min-height=0`: Exact gives a box `min-height: min-content`,
and a canvas's default 2:1 ratio then made them 1440 × 720, three times the
bitmap to clear, raster and copy on every paint (until November 28, pass 2).

**The screens' wire.** Each screen is 16 nodes (K 900, ζ 0.25) that bow up to
3 px where grains pass or strike, and ring out in about 550 ms; the screen
rides with its unit on a critically damped spring of the drawer's 240 ms. It
replaces the commit shake (gone, with its two keyframes). (Identity slice: the
wire is a weir fin standing on the floor line, its openings its weave; by Day
its slatted shadow, 4 px down-right, bows with it. Nothing about its motion
changed.)

**The loupe.** Over the band in WHEN or PLATE, on its own canvas ("A pointer
move", below). At a normal count, and on the plate: a 180 px slab, a 1D fisheye
on x (Sarkar–Brown), its magnification 12 / pitch up to ×6 in the heap and up
to ×6 by how many are kept on the plate (amended: a fixed ×6 over five grains at
a 12 px pitch only threw them apart). Over the dense horizon it is a pane of
glass instead (pass two): the page over a 180 px window framed as the slab is
(a structural edge held at its corners by pyrite brackets; the identity slice
took out the soft highlight), and under it every kept conversation of its
span but the jewels as a bead (a diamond for a sub-agent, hollow when unpriced), magnified
evenly and stacked from the floor in its own time column on offset rows, at
the largest pitch the window's tallest column allows. The horizon's crest runs
on through the pane as a faint hairline, magnified as the beads are, and the
jewels over its span lie on it where they stand at rest. It eases in on a critically damped spring
(ω 30, K 900); with reduced motion it opens at once and the fisheye does not
distort. The nearest grain (Euclidean in the loupe's space, held within 4 px;
over the pane, the jewel or else the bead under the pointer, then the nearest of
either, a jewel held until the pointer is 1.5 px off its ink) is ringed in its own shape (a circle
round a bead, a diamond round a diamond, a square only round the dense field's
squares; 1.5 px clear) inside a pyrite reticle (a light beneath the stone, a
1.3 px target ring of 15 px, four ticks) with a 1 px leader to the card's
nearest corner; its strand or comb lit, its row washed; in the pan it drops a
crosshair, square, to its true start on the ruler (on the plate also to the cost
scale) with the reading stamped where it meets the axis (a label it lands on is
hidden for as long as it is there, in the same move). All of it is drawn at
once with the move, on the loupe's canvas: nothing in the reticle eases. The
card at the stage's top, beside the grain, fades in fresh (120 ms) and never
slides. Its width is the narrowest of 256, 288 or 320 px that holds its lines,
its height counted from them (lib/field/card.ts), and it drops whole facts
before it would cut one. A row hovered rings its grain; the selected row's grain carries a kept
ring (2 px clear) at its rest point at once, undistorted.

**Ghost arcs** (pass two, Note 8; arcs pass three). Hovering a bay, or
focusing its lift button, draws on the fly layer where up to 200 of its catch
would truly land were it lifted (`lib/field/ghosts.ts`). The sample is shared
among the destinations in proportion to how many go to each, every destination
at least one; within one, the heaviest first with the unpriced given their share
(on the plate the dozen dearest, then evenly through the cost ranks).

*The curve.* Each arc is one parabola, a single apex and no flat run, from the
catch's crest (on the plate, the drift's foot at its own cost height) to its
bead. Its axis is upright, or tilted toward the landing to drop past a readout
into the slot beside it, or toward the launch to leave the crest steeply over
one. It is chosen among the parabolas that clear the bays' crests, the pan's
heap or columns, a drift on its side and every readout under the ceiling (the
nameplates over the bays, the field band's top over the pan). Within that room
its apex rises with the distance it sails and is lower for the dear; a curve
that would pass the ceiling is scaled down whole, and the farthest stay in a
band under it, never along it. Arcs bound for one place fan their apexes by
rank (0.8 px an arc, at most 36), each at least 0.6 px over the one under it,
so a bundle is a spray of rays and no two share a ceiling. Where nothing clears
(a pan with no headroom over its columns) the arcs fly high over it as a fan.
On the compartments they are clipped to above the kept grains, so an arc passes
behind a column; one that would run inside a column it cannot clear is drawn
only from the crest to 6 px short of it, fading out over the last 60% of that
(at most 48 px).

*The ink.* A construction line (identity slice): dashed 2.25 on, 1.75 off, the
pieces past its ramp cut at whole periods so the dash runs on, with a 4 px tick
across it at its apex; the counts are stamped (the Stamp face at its own 11 px). 0.75 px, its ink ramping in from a tenth to full over the first
24 px it flies, so a short hop is as visible as a long sail, and never under a
floor while it is drawn. Arcs that run together share their ink, so a crowd's
sum stays near a cap, and a crowd too thick to share is thinned rather than
dropped. On paper an arc is its lab's ore laid over; on obsidian it is the lab's
lit tint, added as light (`lighter`), each arc's share of a crowd split evenly
so the sum stays under the same cap. The landing rings follow the same rule.

*The landings.* Each lands as a ghost bead, an open ring 4 to 5 px across: on
the pan's surface at its true time in WHEN, at its time and cost on PLATE, or
along a downstream bay's crest in a short talus of up to four rows, filled from
the crest up (on the plate at its cost height against the drift's edge). On
WHERE, VIA and BY each takes the next slot of its compartment's own packing,
continuing its column upward at the compartment's pitch, a bead the size the
grain would be there; a pile with no slot left under the field's top is capped,
the rest landing on its top beads. The new-strata zone's room is kept at layout
time, so its pile never lands on OTHER. One outside the pan's clock lands in
the gutter past that edge, in a small talus ordered by time (the nearest in time
at the clock's edge, the older further out and fainter), captioned `N EARLIER`
or `N LATER`. A count stands at each destination: over a downstream bay
(`+237`), over every compartment's pile (its true count, not the sample's), and
on WHEN and PLATE by the pan's landings; on the compartments no pan total is
drawn. Counts above 9,999 are grouped (`19,691 EARLIER`).

*The timing.* Nothing in them moves: they are computed once per answer and bay,
drawn in the paint of the hover that asks for them and cleared with it, and only
while the field rests (not while grains fly, not beside an open conversation).
They do not re-fan when the arrangement changes: the pointer has left the bay
to press the control (declined, M2).

**The brush.** A press on empty field or the ruler (not within 6 px of a
grain: that press opens the grain) and a drag: two 1.5 px dams with the kept
wash between, snapped outward to the axis's minor unit (15 min to a month, the
first at least 6 px wide), writing the draft `on:A..B` as typing would. The
list follows at most every 100 ms while it is dragged. Return stands it up;
Escape clears it.

**Measured** (`tools/sample.mjs --canvas`, headless Chromium, software raster,
1440 × 900, 20,000 conversations, from the trusted input; intervals over the
motion window, "callback" is Exact's frame callback: step, draw, record,
replay). Taken at `ea27708a` by an independent Sonnet profiler that did not
build it: three runs a cell, one after another, medians. The last column is the
same measure at `0d42391d`, before pass two. `README.md` ("Sanity checks:
Wave 1") carries the same figures in its one table.

| Event | scale | interval median / p95 / max | > 20 / > 34 ms | callback median / p95 | before pass two: max, > 34 ms, callback median |
|---|---|---|---|---|---|
| commit (`sqlite`, Return) | 1 | 16.7 / 16.8 / 150 | 4% / 1% | 0.6 / 10.9 | 133, 1%, 1.7 |
| | 2 | 16.7 / 33.4 / 167 | 10% / 3% | 0.5 / 12.4 | 167, 5%, 1.0 |
| lift (all 20,000 move) | 1 | 16.7 / 33.3 / 33.4, after a first frame at 211 to 227 ms | 14% / 0% | 3.5 / 16.7 | 50 after a 233 ms first frame, 4%, 3.0 |
| | 2 | 16.7 / 50 / 50, after a first frame at 225 to 227 ms | 33% / 7% | 2.4 / 21 | 383 after a 567 ms first frame, 19%, 1.8 |
| heap → plate (all move) | 1 | 16.7 / 33.3 / 100 | 17% / 3% | 16.0 / 22.3 | 133, 5%, 4.4 |
| | 2 | 16.7 / 33.4 / 117 | 43% / 4% | 17.4 / 29.4 | 417, 21%, 2.8 |
| brush (a 500 px drag over 0.9 s) | 1 | 16.7 / 16.7 / 16.7, its first 9 frames only | 0% / 0% | 1.2 / 1.6 | not comparable |
| | 2 | 16.7 / 16.7 / 16.7, its first 8 frames only | 0% / 0% | 1.5 / 2.2 | not comparable |
| plate → heap | | not re-measured | | | 517, 38%, 4.4 at scale 2 |

The aim was no frame over 34 ms and a callback median under 8 ms. Frame
intervals are better than before pass two in every row measured: heap → plate
at scale 2 has its longest frame at 117 ms against 417 and 4% of frames over
34 ms against 21%; a lift's stall before its first field frame is about 226 ms
at both scales, against 233 and 567. Within those rows two figures moved the
other way, by less than 15%: a commit's longest frame at scale 1 (150 ms
against 133) and heap → plate's frames over 20 ms at scale 2 (43% against 39%).
After the stall a 20,000 lift visibly flies: grains are in the air for about
0.6 s (screencast frames, scale 1). The list is first redrawn 20 to 31 ms after
a commit's input and 38 to 53 ms after a lift's.

The field's own callback went the other way on the arrangement: 16 to 17 ms
median on heap → plate, over the aim, against 4.4 and 2.8. The likely reading,
not traced, is that shedding by count moved the cost out of the compositor's
raster and into the callback. The lift's callback is up too (its p95 at scale 2
21 ms against 13). It is left for Wave 2, which redraws dense `PLATE`.

Not measured: the brush row covers only the first 150 ms or so of the 900 ms
drag (the sampler's motion window closed there), so it is not like for like;
plate → heap was not run; and showing the ghost arcs asks for no animated field
frame, so the sampler has nothing to time (the longest frame seen around a bay
hover was 33 ms on the stand-in).

(Before pass two the callback median held everywhere, 1 to 7 ms, and the long
frames were outside it: in a commit and a lift the list's and the router's task
(style 33 to 47 ms, `replaceState` 12 to 15 ms); at device scale 2 on an
arrangement, by a trace with Skia's categories, the software raster of the fly
layer in the compositor's commit, 400 to 500 ms of `SkCanvas::drawPath` in the
first frames of heap → plate. The paths were the streaks, one stroked path a lab
with a segment a flying grain, 12,105 for clay; and the sub-agents' diamonds, one
filled path a style, 5,605 quads for clay. Removing either alone left the
other's; removing both took heap → plate at scale 2 from 19% of frames over
34 ms and a longest of 483 to 500 ms to 2% and 83 ms, and a commit's frames
over 20 ms from 14% to 1%. In a lift on the heap the largest path was the
strands' threads, one stroked path of 700 strands and 10,000 segments, 35 to
71 ms a frame at scale 2. That is why a flight of more than 2,000 awake grains
now sheds all three, above. A GPU takes the raster off the main thread.)

**A pointer move** (`--pointer-cost`, medians of interleaved runs). Pass two
took it down in two steps. First, profiled at 20,000 (23 ms a move): 7.5 ms was style,
a 12 ms restyle of all 2,371 elements on most moves, because the card was
mounted among the table's own children (Exact's sibling `:has()` rules then
restyle the table) and the cursor binding sat on the table (an inherited
property); the card's source was async, so each move made two commits, and
Exact runs two whole-document scans after every commit; and the fly layer
painted the loupe twice a frame while it eased. So the card lives in a wrapper
that is always mounted and is updated in place, the cursor is set on the ground
and the bays, the card is answered in the move's own commit, and the fly layer
paints once a frame. Then the fly layer stopped repainting on a move at all.
The loupe, the hovered grain's ring and its lit swarm are drawn on a canvas of
their own (`fieldLoupe`, 480 px wide), moved only when the pointer leaves its
middle 240 px (moving it costs a restyle and a layer update); inside the
loupe's slab it also redraws what the fly layer shows there (the selected
swarm and ring, a hovered row's ring), so the slab never covers them. A hovered
swarm that reaches past it (a long comb on the plate) is drawn by the fly
layer outside the slab: the card's source says `spill` and the view then hands
the fly layer the pointer. The card's optional facts are shown and hidden, not
mounted, and a row is its own paint layer (`position: relative`), so a wash
repaints one row rather than the document (0.7 to 0.8 ms of paint down to 0.2).
The stage's canvases took their true height in the same pass (above).

| | scale 1 | scale 2 |
|---|---|---|
| the archive copy, start of pass two → `ea27708a` | 13.9 → 5.2 ms | 16.0 → 6.4 ms |
| 20,000 (stand-in), start of pass two → `ea27708a` | 20.8 → 7.8 ms | 26.8 → 10.8 ms |

(`ea27708a`: the independent profile, medians of three runs; the tool exits 1
on `--max-ms 4` in all twelve.) Still over the 4 ms aim, and it cannot be met
as the list stands. What one
move costs on the archive copy at scale 1 (self time, one trace): Exact's
commit of the pointer state with its whole-document scans (each a
`getElementsByTagName("*")` over the page's 2,348 elements, 2,173 of them the
list's 120 rows), measured alone as an action that writes nothing: about
2.9 ms; the card's update (its text, its restarted fade and the layer update
that follows): about 1.5 ms; the loupe canvas: about 0.6 ms. A move cannot cost
less than the first figure while the list keeps its rows mounted, so the aim was
declined for Wave 1.

(Since: the list mounts only the rows near the screen, 761 elements against
2,402 at 21,000. Interleaved on a loaded machine, in thread CPU time, a move over
the field went from 13.3 to 9.4 ms and over the list from 11.7 to 6.8. What is
left is the loupe's card and canvas and the browser's layers, not the list.)

## The events

Roles are the choreography skill's: lead, support, decoration, static. Where a
table says "travel", read the field's flight: the springs, each trigger's toss
and the mass in "The field" above.

### 1. Typing a draft mesh (every keystroke, 110 ms after the last)

| Element | Role | Starts | Duration | Motion | Relationship |
|---|---|---|---|---|---|
| Rows, counts, held numbers | Static | 0 | 0 | redrawn | the answer |
| Grains that change pile | Lead | 0 | travel, toss 0.5 | fly to the new pile, their size and ink easing with the flight (a draft's bay is drawn at 35%) | together |
| Assay segments | Static | 0 | 0 | redrawn | |
| The next slot (the dashed screen the draft fills) | Static | | | its label is the draft, redrawn | |

The assay strip's segments are redrawn, not eased. (Amended: they moved with
a layout transition, and a profile found that one transition was the main
cause of the long frame before every motion: with it on the page the
framework flushes style and layout around every update and asks for every
running animation on every frame, which re-ticks each flying grain. Lifting a
mesh at 20,000 conversations took 1,739 ms with it and 420 without.)

The slot for the next mesh is always there, so the pan does not jump sideways
under the eyes on a first keystroke. The suggestions for a draft take the
place of the pan's nameplate while you type, so they push nothing down.
(Amended: they were a row under the bar, and every first keystroke moved the
table 37 px.) A row under a word mesh is its short form until its passage
arrives and then stands a line taller; the row under the hand stays where it is
and what grew above it goes up ("The rules", README.md).

### 2. Committing a mesh (Return)

| Element | Role | Starts | Duration | Motion | Relationship |
|---|---|---|---|---|---|
| The slot becomes a screen | Lead | 0 | 0 | dashed to solid, redrawn | |
| The screen's wire | Decoration | 0 | about 550 ms of ringing | bows up to 3 px where grains strike or pass (Wave 1; it replaced the shake) | lands with the grains |
| The pan's edge and its ground, the next slot | Support | 0 | 240 `drawer` | ride right one unit | together |
| Kept grains | Support | 0 | travel | follow the pan; on a commit the field also refits to what is kept | carried |
| Rows, the pan's nameplate, the assay strip | Static | 0 | 0 | redrawn where the pan now stands | |

The pan is two things here: its ground and edge, which ride (a translate), and
what is in it, which is redrawn at once. (Amended: a layout transition moved
the box but snapped its children.)

The wire's ring is the one place this sheet spends motion on a keyboard
action. It bows at most 3 px where grains strike, it rings out in about 550 ms,
and it is drawn on the stage, not on anything you read. (Amended in Wave 1: it
replaced a 3 px, 200 ms shake of the screen; LottieFiles' error shake is 300 to
400 ms at 10 to 15 px, and neither may read as one.)

### 3. Lifting a mesh (its button, or Backspace in an empty field)

| Element | Role | Starts | Duration | Motion | Relationship |
|---|---|---|---|---|---|
| The unit | Lead | 0 | 140 | opacity to 0; out of the layout at once | exits are shorter |
| Units to its right, the pan | Support | 0 | 200 `drawer` | close the gap | together with the exit, not after it |
| Its grains | Support | 0 | travel | to the next mesh that holds them, or the pan | together |

Turning a mesh over is the same without the exit: the grains trade places.

### 4. Pulling out a bay's tray (what a mesh is holding)

| Element | Role | Starts | Duration | Motion | Relationship |
|---|---|---|---|---|---|
| The tray | Lead | 0 | 200 `drawer` in, 140 out | translate x from -12 px, opacity from 0; origin at its bay | |
| The list | Static | 0 | 0 | redrawn narrower, beside the tray | |
| The pan | Static | | | not dimmed: it is still the answer | |
| The tray's rows | Static | | | one entrance per container | carried |

The tray comes out beside the list, under the field, so what is held and what
is kept are read side by side and no title is cut. Its bay's column lightens;
the pile itself does not brighten. (Amended: the tray covered the pan's head
and cut the list mid-word; the pile brightening was never built and is
dropped.)

### 5. Arranging the field (when, workspace, via, model)

| Element | Role | Starts | Duration | Motion | Relationship |
|---|---|---|---|---|---|
| Kept grains | Lead | 0 | travel | translate to the new strata | together |
| Strata labels | Static | 0 | 0 | redrawn: they are controls | |

This is the showpiece and it is a pointer action on a control used a few times
a session. It gets the same travel as a sift; nothing is added for show.

### 6. Opening a conversation inside the pan

| Element | Role | Starts | Duration | Motion | Relationship |
|---|---|---|---|---|---|
| The reader | Lead | 0 | 220 `out` | opacity from 0, translate x from 12 px | |
| The list becoming the rail | Static | 0 | 0 | cut: redrawn as the rail | |
| Assay and field | Static | 0 | 0 | gone at once | |
| Kept grains | Support | 0 | travel | to the spine beside the rail | together |
| Headings, core, turns | Static | | | one entrance per container | carried |

Closing is a cut: the reader is gone and the list is back in one frame, and
the grains travel home. (Amended twice. A width cannot be eased in this
framework, so the rail never narrowed; the height of the assay and field did
ease, which slid the rows and cost a layout a frame. And the reader's 150 ms
exit faded on top of the list that had already come back. Opening and closing
are keyboard actions: they are now cuts, with one entrance.)

Stepping through a conversation's turns with j and k is instant. A press on
the core may glide there; a turn pressed low on the core, not on the page yet,
glides there when it arrives. (j past the loaded turns still leaves its turn
low, as before: mending it in the Reader would cost every step a commit.) The pyrite depth line on the core and the turn counted on the
eyebrow's drums move in the frame of the key, and nothing rolls: both are a
translate, so a step lays nothing out.

Stepping to the next kept conversation while reading (up, down) is a keyboard
action repeated quickly: the reader's content is replaced with no transition at
all. The spine's marked grain carries a kept ring, moved at once.

### 7. The assay page and back, and its one performance

| Element | Role | Starts | Duration | Motion | Relationship |
|---|---|---|---|---|---|
| The incoming face | Lead | 0 | 180 `out` | opacity only | |
| The outgoing face | Static | 0 | 0 | gone at once | |
| **Basis switched (count, tokens, cost)**: every plate on screen | Lead | 0 | 460 `out` | geometry: Plate I's segments, bands and stub; the flow's nodes and ribbons; the days' radii; the dial's rim and shades | together, from the frame the answer lands |
| Numbers, sentences, captions, set tables, the certificate | Static | 0 | 0 | redrawn in that same frame | the answer |
| Plate I's bar names and kind labels | Support | 0 | 460 | the old fade out over the first half, the new in over the second; never overprinted | with the morph |
| A plate scrolled out of view | Static | | | draws nothing; cut to the answer when it comes back | |
| A sift, a draft, a resize | Static | 0 | 0 | every plate cut to the new answer | |
| A flow lineage lit (pointer or a focused twin) | Decoration | 0 | 120 `out` | the rest fades to 10%, its ribbons' edges gone by the time they are at 30%; by Night the lit paths' fill and edges brighten (identity slice: no blur) | opacity only |
| A floor opening | Support | 0 | 200 `out` | opacity from 0, 6 px down; closing is a cut | |
| The card | Static | | | drawn once per answer; never moves (its 6 px offset is drawn, not cast) | |
| A pointer move that lights nothing new on a plate | Static | | | the plate draws nothing; its bitmap stands | |

The basis morph is the page's one performance: switching tokens and cost
re-proportions Plate I (the bar above trades measures with the bar below: cache
reads collapse from nearly all the tokens to about half the dollars while output
swells) and the flow, the days and the dial with it. The canvas keeps the
geometry it shows, tweens from it to the new answer, asks for frames only
meanwhile, and a second switch mid-flight starts from where it is. Measured at
1440 x 900 on the stand-in (472 conversations, headless Chromium, software
raster): 28 frames in the 520 ms after the press, median 16.7 ms, the frame the
answer lands in 50 ms, three frames over 20 ms. Reduced motion: every plate cuts.

Bars do not grow from nothing when the page opens, nothing draws itself on, and
a sift is not a performance: the assay is redrawn like the list.

### 8. Feedback

| Element | Duration | Motion | Source |
|---|---|---|---|
| Row, chip, legend hover | the host's | a wash; nothing moves | the reel's source (ui-moments): hover is opacity only |
| A press on a boxed key (the bar, the stage's head, the bays, the tray, the ribbon, the help) | 70 `out` | down its shadow: `translate` 2 px, 2 px and the 2 px shadow closing; back up on release | the identity brief ("control in a box", 60 to 90 ms); the travel is the key's own pointer state, so nothing else redraws |
| A switch latched (an arrangement, sound, a turned-over mesh, a face of the pan, a picked suggestion, an open tray or card; on the assay a basis or the card's ground) | 70 `out` | stays down and inverted (pyrite for a pick or an open one) until released by the next | a tape deck's key bank |
| An assay key latched (an open table, the notes or a floor; a standing hour or weekday) | 0 | down and inverted at once (pyrite while open); no travel and no ease, as the press only darkens its face | rarely pressed, and a gated transition is about 13 KB of `app.js` a copy |
| The hopper's key rising (the first mesh stood up) or settling flush (the last lifted) | 70 `out` | the same travel, upward: it gains its shadow when there is something to lift | material state, not decoration |
| A mesh struck (stood up, turned over) | die 170 `out`; plate 900 `out` | the field's SIFT die driven 1 px into the plate with a flash of pyrite; the mesh's nameplate comes off it pyrite and cools to its resting ink | identity, the chrome's one flourish (below) |
| A press elsewhere | the host's | a dim | the framework's own press paint |
| A grain under the pointer | 0; the card 120 `out` | ringed in its own shape, at once; the card fades in fresh and never slides | "The loupe" |
| The selected row | 0 | a wash and a 3 px pyrite rule | keyboard |
| A label added | 120 `out` | opacity from 0, scale from 0.95 | Emil: never from scale 0 |

**The strike.** Standing a mesh up is the instrument's one verb, so it is the
one that gets a sound-visual flourish in the chrome: Return drives the field's
`SIFT` die into the plate (a 1 px press, a flash of pyrite, back), in the same
frame the `stand` sound clacks (with sound on) and the screen's wire starts to
ring, and the
mesh's nameplate arrives hot and cools. It is a keyboard action, so nothing
waits for it: the stack, the list and the counts are redrawn in the same action,
and the strike is CSS alone. No timer ends it. (Amended while it was built: a
900 ms task that let the plate go changed the App's state in the middle of the
grains' flight; that split the field's step into stalls, and the journeys' clock
jumps past `MAX_DT` with it, so the grains landed late. The plate's animation is
now left in place until the next strike or until the bays unmount.)

### 9. The first pour (once a visit)

| Element | Role | Starts | Duration | Motion | Relationship |
|---|---|---|---|---|---|
| Rows, counts | Static | 0 | 0 | there as soon as the archive answers | |
| Every grain | Decoration | oldest first over 500 ms | its flight, tossed at full force | from the hopper, at the field's height, to its place; faded in from 0 | Wave 1: the canvas pour; the only stagger in the field |

The only delight on the sheet, spent where Emil's table allows it (rare, first
time). It is drawn on the field's canvases and nothing waits for it. The
stream runs left to right along the field and never over the list. After it the
field rests and draws nothing. (Amended: delays ran to 237 ms, so the wave took 657;
and it rose from below, across the first rows.)

### 10. A conversation's own sieve (showing thinking, tools, one family, failures)

| Element | Role | Starts | Duration | Motion | Relationship |
|---|---|---|---|---|---|
| The blocks that appear | Static | 0 | 0 | there at once; the turn being read stays put | expand in place |
| The core's beds | Static | 0 | 0 | a kind that passes shows its hatch, one held back is a flat matte band, at once | together |
| A layer key | Feedback | 0 | 70 `out` | down its shadow while pressed; latched down while its layer passes | the boxed key |

(Amended: the blocks never faded, and a layer key is pressed often enough
that they should not. Amended again with the identity: the core's strata
faded over 200 ms at 25%; the drill core's beds switch at once, as the
blocks do, since a key that waits on its own fade is a queue.)

### 11. The atlas: a jump, the hand, and the settle (Wave 2)

The sheet's grains and relief are two canvases redrawn on every frame the view
moves; its names are DOM. Source: `lib/atlas/view.ts`, `lib/atlas/draw.ts`,
`atlas.contract`, and the `atlasSet`, `atlasWheelBy` and `atlasSettle` actions in
`app.contract`.

| Element | Role | Starts | Duration | Motion | Relationship |
|---|---|---|---|---|---|
| The view, on a jump (`+`, `-`, `0`, the boxed keys, a name pressed, Return in the gazetteer) | Lead | 0 | 160 `out` (`GLIDE_MS`; `ease` is the app's own curve) | one glide from the view shown to the target, as the single similarity that moves every point in a straight line (`between`): the scale goes from k to k2 on the curve and the centre so that the transform's fixed point stays put | the grains, relief and names on the same straight paths at the same pace |
| The names, on a jump | Support | 0 | 160 `cubic-bezier(0.23, 1, 0.32, 1)` | a CSS transition of `translate` (`atlas.contract`: `gliding and not still`), so it follows the canvases without a redraw | together |
| The view, in the hand (a drag past 3 px, the wheel, a trackpad's ctrl-wheel pinch) | Lead | 0 | 0 | 1 to 1, no ease: the wheel zooms about the pointer (`z2 = z (1 - d) / (1 + d)`, `d` clamped to 0.5: 0.0011 a pixel, 0.04 a line, 0.01 a pixel of a pinch); the names have no transition | the pointer |
| A wheel during a glide | Support | 0 | | the glide's target moves with the hand: it aims at the target as it is now, never restarts | |
| The ground's contours and the names that print | Static | 180 after the view rests | 0 | re-cut and re-chosen once for the settled view (`after(180, atlasSettle)`) and redrawn in that frame; while the hand moves, the last cut is drawn. A name the neatline would cut is placed again inside the view then, and kept where it stood while it still fits, so a pan does not hop it (names.ts `labelsAt`) | the answer |
| A name's clearing | Static | 0 | 0 | the grains under it are left out on every frame from where the name stands in that frame, so under the hand too no grain is under a name or cut by its edge (draw.ts `clearingsIn`) | the names |
| The loupe's ring, threads and card | Static | | | not drawn while a glide runs (`draw.ts`: the sheet owns the glide, the loupe waits for it); then the shared card, which never slides | "The loupe" |
| A claim being drawn | Static | 0 | 0 | the pyrite line follows the pointer 1 to 1, a vertex each 4 px | the pointer |
| A sift, a draft, a claim standing | Static | 0 | 0 | the grains' ink changes in that frame; no name moves (they are placed on the survey, the size and the zoom step alone, and at the view's edge on the view). Under a narrow sift (the kept drawn as beads) a name whose clearing would hide a kept bead is not printed at that view: it steps down in that frame and never moves | the answer |
| A place's card (a gazetteer row with the pointer or the focus, the card itself, or a printed name under the pointer) | Static | 0 | 0 | laid over the legend and the datum note in exactly their box in the frame attention arrives, and the legend back in the frame it leaves; nothing else in the margin moves (the `IN VIEW` line keeps its room at every view). `atlas.contract` declares no transition on it | a cut |
| The lit place (the same attention) | Static | 0 | 0 | each of the place's grains in view is ringed in pyrite (1.5 px, `drawAttention`) in the frame attention arrives, and the rings are gone in the frame it leaves; drawn outside the names' clip, so a ring whose square meets a printed name's box grown by 2 px is left out whole, never cut (the card counts them: `N under names`) | the card |
| The place with attention, named | Static | 0 | 0 | while a gazetteer row or the card holds a place, its name is placed afresh ahead of the other names, on a clearing if need be, and may stand elsewhere than it does unsifted; a hovered name prints only where it prints. When attention leaves the sheet is box for box as before | the card |
| Taking and letting go of attention | Static | 0 | 0 | taken by a printed name under the pointer, a gazetteer row's pointer or focus, or the card; each of these is a cut. Let go when the pointer or the focus leaves, when Escape is pressed (the first Escape lets a row's or the card's attention go and gives the ground the focus; a second leaves for the Pan), and when a hovered name stops printing under the pointer (a zoom or a sift steps it down, which fires no leave: the App lets it go at once, `after(1, atlasLetName)`, and the place does not come back lit when the view returns) | the pointer or the key |

At rest the sheet draws nothing: 0 draws and 0 frame callbacks
(`reports/atlas.md`, on the 20,000 stand-in). A survey still being made is asked
for again every 4 s with no spinner and no skeleton.

### 12. The X-Ray (Wave 2)

`xray.contract` declares one transition, the papers' keys'. The log, its cursor,
its readout and the papers' sections declare none and are cut.

| Element | Role | Starts | Duration | Motion | Relationship |
|---|---|---|---|---|---|
| `XRAY` latching (the key, or `x`) | Feedback | 0 | 70 `out` (`reader.contract`, `LayerKey`) | down its shadow: `translate` 2 px and the 2 px shadow closing, latched down while the log is out | the boxed key |
| The rail and the log | Static | 0 | 0 | the rail is unmounted and the log mounted in its slot in one frame; the tray and the slab do not move | a cut |
| A paper's key (`FILES`, `RELATED`, `SWARM`) | Feedback | 0 | 70 `out` (`xray.contract`, `PaperKey`) | the same travel, latched down while its paper is open | the boxed key |
| A paper's section opening or closing | Static | 0 | 0 | there at once: above the transcript while its top is in view, else as a sheet under the head, over the transcript (opaque ground, a hairline at its foot, its own scroll that hands no wheel on, at most `min(60vh, 60%)` of the transcript's room; no transition declared). The transcript does not move, so putting the last paper away leaves the reader at the turn (ruling X11) | |
| A change of conversation (`↓`, `↑`) | Static | 0 | | a sentinel at the transcript's top reports once a conversation and scrolls to the turn the head names (turn 1: the flow's top); an open paper's sheet stands down to above the transcript. The call names no duration or easing (ruling X24) | the head |
| The cursor and the scrub (a press or drag on the log, `j`, `k`, `[`, `]`) | Static | 0 | 0 | the pyrite line stands at the turn at once; one action, one commit and no fetch a step | the pointer or the key |
| The readout | Static | 0 | 0 | drawn at the turn it reads on each step; text is never animated in a scrub, so no fade, no slide and no digit roll | the cursor |

The X-Ray's budget is the keyboard's, not the eye's: 17.1 ms for `j`/`k` with the
log on at 20,000 (`reports/xray.md`, loaded machine), 0 ms of motion.

### 13. What runs now (the lane, the bar's key, and the reader's foot)

`live.contract` declares one animation and no transition.

| Element | Role | Starts | Duration | Motion | Relationship |
|---|---|---|---|---|---|
| `WORKING`'s mark | Feedback | while it works | 2400, endless | its opacity breathes to 40% and back; nothing else on the line moves | one mark a line, and the one in the reader's bar |
| A line that changes, begins or ends | Static | the poll it is in | 0 | redrawn at once. The order holds while a pointer or the focus is in the lane | the rows' rule |
| The lane's room | Static | the list's own redraw | 0 | as many lines as it has when the list is drawn, in the same commit; it holds until the list is drawn again, whatever starts or ends | the list moves only for a drawing or a key |
| `1 YOUR TURN` | Feedback | the poll it is in | 70 `out` under a press | there or not, at once, in a room that is always kept, so nothing in the bar moves; no pulse, no sound | the boxed key |
| `N MORE`, `FEWER` | Feedback | 0 | 70 `out` | down its shadow; the room is taller or shorter at once | the boxed key |
| New words at the reader's foot | Static | 0 | 0 | there at once, and the page with them while the foot is in sight; from anywhere else the page stays and `N NEW BELOW` counts | expand in place |
| A running grain's ring | Static | 0 | 0 | drawn with the fly layer, carried by its grain in a flight | the kept ring's place, in moss |

A poll that brings nothing new draws nothing: 0 mutations over 10 polls.

## What does not move, and why

1. Rows. They are the interface; a stagger on a list that is redrawn per
   keystroke is a queue (choreography: never stagger keyboard-triggered UI).
2. Numbers. No digit roll: the Stageshow roll is lovely at one change a
   minute and noise at ten a second.
3. Row hover. No lift, no scale: a dense list under a moving pointer shimmers.
4. The pan when a tray is out. No dimming: it is still the answer.
5. Anything while data loads. No skeleton shimmer: the data is local, and a
   shimmer claims a wait that is not there.

6. The assay's bars, the list beside a tray, the list becoming the rail, the
   reader leaving: cuts, for the reasons given at each.

7. The sheet in the hand (Wave 2). A wheel, a drag and a pinch are 1 to 1: an
   ease on them would trail the pointer, so only a jump glides.
8. The log's cursor, readout and sections (Wave 2). A scrub is a pointer held
   down the log; text that fades or slides while it is read is a queue.
9. The atlas's place card (finish). A pointer run down the gazetteer is a scrub
   through forty places: a card that faded in would still be arriving when the
   next row took it, so it is a cut, as the loupe's card is. The lit place's
   rings and the name printed for it are cuts for the same reason, and attention
   is taken and let go in the frame the pointer, the focus or Escape says so.
10. The papers' sheet under the Reader's head (finish). It is laid and put away
   in one frame with no transition, so the transcript beneath, which the reader
   is reading, is never moved by it.

Also declined, knowingly: anticipation, ambient loops, hover lift, the 100 to
200 ms "stillness after a sequence" (LottieFiles) that would swallow the next
keystroke, and its "under 20 animated elements" rule, which the field breaks on
purpose, on a canvas, and then measures (see the README's sanity checks).
(Amended in Wave 1: springs on grains were declined here too; the canvas field
flies on them, "Flight" above.)

## Reduced motion

Every transition and keyframe is `none`: the same states, reached at once. The
pour, the toss, the streaks and the wire's ring are not played; the field's
springs are solved to rest in one step and the strata do not morph; the loupe
does not distort or ease (the dense pan's pane opens at once), its ring and
card stay; the ghost arcs, which never move, are the same; sound plays only a
commit, a lift and a turn-over. The atlas's jumps do not glide (the view goes to its
target at once, the names' transition is `none`). A boxed key still goes down and a switch still
latches, with no travel between; the die does not strike and a struck plate
arrives cool. Colour changes on hover and selection stay, because they are
state, not motion. The list, the keyboard and the screen
reader's view are the same as without it.

## How it is checked

By measurement, not a screenshot. `tools/sample.mjs` samples positions on every
animation frame, from the input itself: an element that moved in at least four
consecutive frames eased; in fewer, it jumped. It also reports the longest
frame and how long after the input the first thing moved.
For each event above: the lead eases, the static things do not move, the last
move lands inside its budget, and with `--reduced-motion` everything jumps.
The field has no elements to watch: `--canvas` records each frame's interval
and Exact's frame callback from the input to the last frame a field canvas asks
for, and a second at rest after it must show 0 draws and 0 callbacks;
`--pointer-cost` times one hover move. The journeys read the draw through the
`fieldProbe` source, since a journey cannot read pixels.

## What cannot be judged from the code

- Whether the wire's ring reads as "the sieve shook" (it replaced the shake).
- Whether a grain merging into the horizon reads as joining it, not vanishing.
  Scrub a commit at 20,000 at quarter speed.
- Whether the ghost arcs read, at a glance, as where the catch would go, in each
  arrangement.
- Whether the reader arriving and the list folding read as one object. Scrub
  the first 240 ms of an open.
