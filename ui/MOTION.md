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

Every conversation is drawn, to 20,000, on two Canvas 2D layers under the list
(`lib/field/`): `fieldStill` keeps what rests and redraws whole once per
answer; `fieldFly` draws what moves, the screens' wire, the loupe, the rings
and the brush. A resting field draws nothing and asks for no frame (measured:
0 draws and 0 frame callbacks in the second after every event below).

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
selected swarm. Past 1,200 the dense heap and its 1.5 to 6 px squares are
unchanged.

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

| | free | $1 | $20 | $1,000 |
|---|---|---|---|---|
| apex of a full toss (lift, turn-over, first pour) | 119 px | 83 | 66 | 53 |
| within 2 px of a 900 px trip, full toss | 333 ms | 450 | 542 | 633 |
| asleep (0.3 px, 6 px/s) | 425 ms | 567 | 683 | 800 |

Measured by stepping the model itself at 120 Hz (`tests/field.test.ts` holds it:
the free within 290 to 360 ms, the dearest by 660, each asleep within 200 ms of
arriving). The apexes are the direction's to the pixel. (Amended, November 28:
at the direction's K 680 / 340 and J 4,800 the same trips came within 2 px at
400 / 542 / 650 / 758 ms and slept at 500 / 675 / 817 / 983, later than its
"300 / 540 / 660 ms", which were for a trip without a toss; with one, the
vertical spring (ζ 0.7) rings out the loft. Sieve-A's remedy is taken: K × 1.5,
and J × √1.5, because an apex goes as J/√(K·m), so the lofts are unchanged and
the whole flight is the old one 1/√1.5 as long. ζ is kept: with it the arrivals
fall inside the direction's 300 to 660 ms. The sound's landings are predicted
from the same constants, so they moved with them; the screens' wire has its own
springs and is unchanged.)

The 20,000-conversation measurements below were taken before this retune (the
pointer move's "after" on this branch alone, with it); the 20,000 and hover
numbers are re-measured after the merge.

| Trigger | Toss | Measured with 20,000 (stand-in) |
|---|---|---|
| draft keystroke, brush | 0.5 | |
| commit | 0.25 | all 20,000 move (the field refits); arrivals 400 to 1,700 ms |
| lift, turn-over | 1 | |
| arrange (heap ⇄ plate is the showpiece) | 0.35 | |
| open, close (to the spine and back) | 0 | |
| first pour, once a visit | 1, oldest first over 500 ms from the hopper | |

No stagger anywhere but the pour: mass spreads the arrivals. A new answer
moves rest points only; velocity carries (no re-toss within 350 ms). A frame
longer than 100 ms advances the flight by 50 ms, so a stall does not swallow
the motion; a clock jump of a second or more (the test driver, a hidden tab)
lands everything at once, as reduced motion does. A streak trails each flying
grain (its velocity over the last 80 ms, 1 px, its ore at 35%). A swarm is
threaded: in flight the thread stretches between its beads.

**Painting.** A new answer's paint waits for the next animation frame: the
args draw in the input's own task only retargets, so the list's task carries
no canvas work (measured: the field adds about 5 ms to a commit's 86 to 99 ms
task, against 81 to 93 ms with the draw stubbed out; the DOM field's stall was
330 to 450 ms). Grains are drawn `source-over` in both schemes (amended from
the direction's `multiply` and `lighter`: at 20,000 multiply charred a dense
heap's base to black and `lighter` burnt dark mode's peaks to white, erasing
the ores); added light is kept for dark mode's trails and the capped glow
(`lighter` at 0.3). A flight of more than 2,000 awake grains (`SHED_AWAKE`)
sheds by count, whatever the clock says: no streaks, no threads or trails in
flight, and its diamonds fly as `fillRect` squares (each of those was one long
path, 100 to 500 ms of software raster in an arrangement's first frames at
20,000). At 1,200 or fewer nothing is shed. Over budget besides (two frames in
a row over 20 ms; the draw has no clock to time itself) the field sheds, in
order: the glow, streaks, trails and tethers in flight, then the toss. Never a
grain.

The stage's canvases are the stage's size (1440 × 238 at that width) only
because they set `min-height=0`: Exact gives a box `min-height: min-content`,
and a canvas's default 2:1 ratio then made them 1440 × 720, three times the
bitmap to clear, raster and copy on every paint (until November 28, pass 2).

**The screens' wire.** Each screen is 16 nodes (K 900, ζ 0.25) that bow up to
3 px where grains pass or strike, and ring out in about 550 ms; the screen
rides with its unit on a critically damped spring of the drawer's 240 ms. It
replaces the commit shake (gone, with its two keyframes).

**The loupe.** Over the band in WHEN or PLATE: a 180 px slab, a 1D fisheye on x
(Sarkar–Brown), its magnification 12 / pitch up to ×6 in the heap and up to ×6
by how many are kept on the plate (amended: a fixed ×6 over five grains at a
12 px pitch only threw them apart). It eases in on a critically damped spring
(ω 30, K 900); with reduced motion it does not distort. The nearest grain
(Euclidean in the loupe's space, held within 4 px) is ringed, its strand or comb
lit, its row washed, and the card above the field fades in fresh (120 ms) and
never slides. A row hovered rings its grain; the selected row's grain carries a
kept ring at its rest point at once, undistorted.

**The brush.** A press on empty field or the ruler (not within 6 px of a
grain: that press opens the grain) and a drag: two 1.5 px dams with the kept
wash between, snapped outward to the axis's minor unit (15 min to a month, the
first at least 6 px wide), writing the draft `on:A..B` as typing would. The
list follows at most every 100 ms while it is dragged. Return stands it up;
Escape clears it.

**Measured** (`tools/sample.mjs --canvas`, headless Chromium, software raster,
1440 × 900, 20,000 conversations, from the trusted input; intervals over the
motion window, "callback" is Exact's frame callback: step, draw, record, replay):

| Event | scale | interval median / p95 / max | > 20 / > 34 ms | callback median / p95 | list redrawn |
|---|---|---|---|---|---|
| commit (`sqlite`, Return) | 1 | 16.7 / 33.3 / 133 | 8% / 1% | 1.7 / 12.4 | first change 24 ms, rows by 112 |
| | 2 | 16.7 / 33.4 / 167 | 13% / 5% | 1.0 / 10.5 | 22 ms, rows by 136 |
| lift (all 20,000 move) | 1 | 16.7 / 33.4 / 50, after a 233 ms first frame | 19% / 4% | 3.0 / 15.8 | 43 ms, rows by 143 |
| | 2 | 16.7 / 117 / 383, after a 567 ms first frame | 28% / 19% | 1.8 / 13.0 | 44 ms, rows by 149 |
| heap → plate (all move) | 1 | 16.7 / 33.4 / 133 | 25% / 5% | 4.4 / 17.4 | no list change |
| | 2 | 16.7 / 200 / 417 | 39% / 21% | 2.8 / 20.7 | |
| plate → heap | 1 | 16.7 / 33.4 / 67 | 23% / 2% | 7.4 / 12.2 | |
| | 2 | 33.3 / 433 / 517 | 52% / 38% | 4.4 / 16.4 | |
| brush (a 500 px drag over 0.9 s) | 1 | 16.7 / 117 / 200 | 11% / 7% | 4.2 / 10.5 | first at 289 ms, then every ≥ 100 ms |
| | 2 | 16.7 / 167 / 217 | 36% / 13% | 4.4 / 12.2 | 366 ms |

The target was no frame over 34 ms and a callback median under 8 ms. The
callback median holds everywhere (1 to 7 ms) and the field's own frame
callbacks stay under 38 ms. The target is missed by the long frames, which are
not the field's callback: in a commit and a lift they are the list's and the
router's task (style 33 to 47 ms, `replaceState` 12 to 15 ms); at device scale 2
on an arrangement they are outside every callback. (Amended, November 28, by a
trace with Skia's categories: they are the software raster of the fly layer in
the compositor's commit, 400 to 500 ms of `SkCanvas::drawPath` in the first
frames of heap → plate. The paths are the streaks, one stroked path a lab with a
segment a flying grain, 12,105 for clay; and the sub-agents' diamonds, one filled
path a style, 5,605 quads for clay. Removing either alone left the other's;
removing both (an experiment, not this build) took heap → plate at scale 2 from
19% of frames over 34 ms and a longest of 483 to 500 ms to 2% and 83 ms, and a
commit's frames over 20 ms from 14% to 1%. In a lift on the heap the largest
path is the strands' threads, one stroked path of 700 strands and 10,000
segments, 35 to 71 ms a frame at scale 2. A GPU takes the raster off the main
thread.)

**A pointer move, pass 2.** The fly layer no longer repaints on a move. The
loupe, the hovered grain's ring and its lit swarm are drawn on a canvas of
their own (`fieldLoupe`, 480 px wide), moved only when the pointer leaves its
middle 240 px (moving it costs a restyle and a layer update); inside the
loupe's slab it also redraws what the fly layer shows there (the selected
swarm and ring, a hovered row's ring), so the slab never covers them. A hovered
swarm that reaches past it (a long comb on the plate) is drawn by the fly
layer outside the slab: the card's source says `spill` and the view then hands
the fly layer the pointer. The card's optional facts are shown and hidden, not
mounted, and a row is its own paint layer (`position: relative`), so a wash
repaints one row rather than the document (0.7 to 0.8 ms of paint down to 0.2).
What one move still costs on the archive at scale 1 (self time, one trace):
Exact's commit of the pointer state with its whole-document scans (each a
`getElementsByTagName("*")` over the page's 2,350 elements, 2,170 of them the
list's 120 rows), measured alone as an action that writes nothing: about
2.9 ms; the card's update (its text, its restarted fade and the layer update
that follows): about 1.5 ms; the loupe canvas: about 0.6 ms. A move cannot cost
less than that first figure here, so 4 ms is out of reach while the list keeps
120 rows mounted.

**A pointer move** (`--pointer-cost`, medians of five interleaved runs, load
1.4 to 4). Profiled at 20,000 (23 ms a move): 7.5 ms was style, a 12 ms
restyle of all 2,371 elements on most moves, because the card was mounted
among the table's own children (Exact's sibling `:has()` rules then restyle the
table) and the cursor binding sat on the table (an inherited property); the
card's source was async, so each move made two commits, and Exact runs two
whole-document scans after every commit; and the fly layer painted the loupe
twice a frame while it eased. Now the card lives in a wrapper that is always
mounted and is updated in place, the cursor is set on the ground and the bays,
the card is answered in the move's own commit, and the fly layer paints once a
frame:

| | scale 1 | scale 2 |
|---|---|---|
| 20,000 (stand-in), before → after | 20.8 → 10.2 ms | 26.8 → 15.1 ms |
| the archive (472), before → after | 13.9 → 6.2 ms | 16.0 → 8.8 ms |

Still over the 4 ms aim. What is left, at 20,000 and scale 1: the fly layer's
one repaint a move, about 6 ms (the loupe redraws every grain and every strand
under it, then the whole bitmap is cleared, rasterised and uploaded in
software); the list's rendering, about 1.6 ms (a washed row repaints its
4,600 px scrolling layer); and Exact's commit with its whole-document scans and
the pointer flush, about 3 ms. The archive's fly layer costs about 1.6 ms.

## The events

Roles are the choreography skill's: lead, support, decoration, static.

### 1. Typing a draft mesh (every keystroke, 110 ms after the last)

| Element | Role | Starts | Duration | Motion | Relationship |
|---|---|---|---|---|---|
| Rows, counts, held numbers | Static | 0 | 0 | redrawn | the answer |
| Grains that change pile | Lead | 0 | 280 / 360 / 460 | translate to the new pile; scale and opacity to dust (0.4, 38%) or back, 200 ms | together |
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
table 37 px.) A word mesh keeps a line in each row for the passage that
matched, so the list does not move again when the passages arrive.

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

The shake is the one place this sheet spends motion on a keyboard action. It is
3 px on a 10 px strip, it is over in 200 ms, and it is not on anything you
read. LottieFiles' error shake is 300 to 400 ms at 10 to 15 px; this must not
read as one.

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
the core may glide there.

Stepping to the next kept conversation while reading (up, down) is a keyboard
action repeated quickly: the reader's content is replaced with no transition at
all. The spine's marked grain changes scale over 120 ms, because it is one node.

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
| A flow lineage lit (pointer or a focused twin) | Decoration | 0 | 120 `out` | the rest fades to 10%; on obsidian the lit paths glow (8 px, their ore) | opacity only |
| A floor opening | Support | 0 | 200 `out` | opacity from 0, 6 px down; closing is a cut | |
| The card | Static | | | drawn once per answer; never moves | |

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
| A press | the host's | a dim | the framework's own press paint, on every pressable |
| A grain under the pointer | 120 `out` | scale 1.6; its line of text is redrawn, not faded | |
| The selected row | 0 | a wash and a 2 px rule | keyboard |
| A label added | 120 `out` | opacity from 0, scale from 0.95 | Emil: never from scale 0 |

### 9. The first pour (once a visit)

| Element | Role | Starts | Duration | Motion | Relationship |
|---|---|---|---|---|---|
| Rows, counts | Static | 0 | 0 | there as soon as the archive answers | |
| Every grain | Decoration | oldest first over 500 ms | its flight, tossed at full force | from the hopper, at the field's height, to its place; faded in from 0 | Wave 1: the canvas pour; the only stagger in the field |

The only delight on the sheet, spent where Emil's table allows it (rare, first
time). It runs on the compositor and nothing waits for it. The stream runs
left to right along the field and never over the list. After it, no grain
carries an animation. (Amended: delays ran to 237 ms, so the wave took 657;
and it rose from below, across the first rows.)

### 10. A conversation's own sieve (showing thinking, tools, one family, failures)

| Element | Role | Starts | Duration | Motion | Relationship |
|---|---|---|---|---|---|
| The blocks that appear | Static | 0 | 0 | there at once; the turn being read stays put | expand in place |
| The core's strata | Support | 0 | 200 `out` | opacity: what is held back is at 25%, what passes is full | together |

(Amended: the blocks never faded, and a layer chip is pressed often enough
that they should not. The strata keep their family's colour at 25%; they used
to go grey.)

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

Also declined, knowingly: overshoot and springs on grains, anticipation,
ambient loops, hover lift, the 100 to 200 ms "stillness after a sequence"
(LottieFiles) that would swallow the next keystroke, and its "under 20 animated
elements" rule, which this breaks on purpose with compositor-only transforms
and then measures (see the README's sanity checks).

## Reduced motion

Every transition and keyframe is `none`: the same states, reached at once. The
pour, the toss, the streaks and the wire's ring are not played; the field's
springs are solved to rest in one step; the loupe does not distort, its ring
and readout stay; sound plays only a commit, a lift and a turn-over. Colour changes on hover and selection stay,
because they are state, not motion. The list, the keyboard and the screen
reader's view are the same as without it.

## How it is checked

By measurement, not a screenshot. `tools/sample.mjs` samples positions on every
animation frame, from the input itself: an element that moved in at least four
consecutive frames eased; in fewer, it jumped. It also reports the longest
frame and how long after the input the first thing moved.
For each event above: the lead eases, the static things do not move, the last
move lands inside its budget, and with `--reduced-motion` everything jumps.

## What cannot be judged from the code

- Whether three lanes read as sand settling or as three slabs. Scrub the
  first 300 ms of a sift at quarter speed.
- Whether the wire's ring reads as "the sieve shook" (it replaced the shake).
- Whether the heap at 20,000 reads as strand spikes (swarms fold at 8, so a busy
  day of swarms is a tall column) or as a contour.
- Whether the reader arriving and the list folding read as one object. Scrub
  the first 240 ms of an open.
