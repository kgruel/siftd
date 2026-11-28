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

The grains fly over the table and **under the list**: the list and an open
conversation are opaque, and everything else in the pan lets the grains show
through. A grain never crosses a line you are reading. (Amended: the first
build drew them on top, and a reviewer counted 222 of 462 grains in flight
inside the list's rectangle.)

## Tokens

Three durations and two curves carry about everything (LottieFiles: one
signature easing, a three-value palette).

| Token | Value | Use | Source |
|---|---|---|---|
| quick | 120 ms | hover, press, a chip appearing, an exit | Emil 100 to 160 press; LottieFiles 120 to 180 |
| standard | 200 ms | a panel, a bay, a bar re-proportioning | Emil dropdowns 150 to 250 |
| travel | 280 / 360 / 460 ms by lane | a grain crossing the table | LottieFiles distance scaling: 200 px is 1.3x, a full crossing 1.8 to 2x of a 240 ms base |
| out | `cubic-bezier(0.23, 1, 0.32, 1)` | everything that enters, lands or travels | Emil's strong ease-out |
| drawer | `cubic-bezier(0.32, 0.72, 0, 1)` | the pan's edge, the rail, the tray | Emil (Ionic's drawer curve) |
| exit | 0.7 of the entrance, same path back | every exit | LottieFiles 65 to 75%; the reel's toast measured about 300 in, 170 out |

Travel uses `out`, not an ease-in-out, because a grain is retargeted on every
keystroke and a CSS transition restarts its curve from rest: a curve that starts
at full speed hides the restart (motion.dev's ai-kit: a sampled curve cannot
carry velocity through an interruption). No overshoot anywhere: this is a tool
for reading counts (ai-kit: "serious UI, no overshoot"; LottieFiles budget for
error and data is 0%). The first version's 1.25 overshoot is gone.

Lanes are fixed per conversation (index mod 3), so a pile lands as a scatter and
not as a slab. They change only the duration, never the curve (LottieFiles:
vary start time or length, not the curve). Everything a sift moves starts in
the same frame (LottieFiles: one trigger, starts within 50 ms; arrivals may
differ).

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
| The screen's shake | Decoration | 0 | 200 | translate x: 0, -3, 2, -1, 0 px | lands with the commit |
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

### 7. The assay page and back

| Element | Role | Starts | Duration | Motion | Relationship |
|---|---|---|---|---|---|
| The incoming face | Lead | 0 | 180 `out` | opacity only | |
| The outgoing face | Static | 0 | 0 | gone at once | |
| Its bars and tracks, on a later sift | Static | 0 | 0 | redrawn | |

Bars do not grow from nothing when the page opens, and they do not ease on a
sift: the assay is redrawn like the list. (Amended: the bars eased while the
tracks beside them jumped.)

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
| Every grain | Decoration | 0 to 158 by lane and column | 420 `out` | from the hopper, at the field's height, to its place; opacity from 0 | a wave, under 600 ms in all |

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
pour and the shake are not played. Colour changes on hover and selection stay,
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
- Whether the commit shake reads as "the sieve shook" or as an error.
- Whether the reader arriving and the list folding read as one object. Scrub
  the first 240 ms of an open.
