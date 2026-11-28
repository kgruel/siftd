# The sieve: timing sheet

Written before the build, from the raw material (the saved posts and what is
behind them, the reel's filmstrips, Emil Kowalski's skills, Interface Lineage),
and amended where a measurement disagreed. The source of each number is named.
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
| Assay segments | Support | 0 | 200 `out` | box moves and resizes | together |
| The next slot (the dashed screen the draft fills) | Static | | | its label is the draft, redrawn | |

The slot for the next mesh is always there, so the pan does not jump sideways
under the eyes on a first keystroke.

### 2. Committing a mesh (Return)

| Element | Role | Starts | Duration | Motion | Relationship |
|---|---|---|---|---|---|
| The slot becomes a screen | Lead | 0 | 0 | dashed to solid, redrawn | |
| The screen's shake | Decoration | 0 | 200 | translate x: 0, -3, 2, -1, 0 px | lands with the commit |
| The pan's edge, the next slot | Support | 0 | 240 `drawer` | the pan moves right one unit | together |
| Kept grains | Support | 0 | travel | follow the pan | carried |
| Rows | Static | | | | |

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
| The bay's pile | Support | 0 | 120 | opacity 38% to 85% | together |
| The pan | Static | | | not dimmed: it is still the answer | |
| The tray's rows | Static | | | one entrance per container | carried |

### 5. Arranging the field (when, workspace, via, model)

| Element | Role | Starts | Duration | Motion | Relationship |
|---|---|---|---|---|---|
| Kept grains | Lead | 0 | travel | translate to the new strata | together |
| Strata labels | Support | 0 | 120 | opacity only | together |

This is the showpiece and it is a pointer action on a control used a few times
a session. It gets the same travel as a sift; nothing is added for show.

### 6. Opening a conversation inside the pan

| Element | Role | Starts | Duration | Motion | Relationship |
|---|---|---|---|---|---|
| The reader | Lead | 0 | 220 `out` | opacity from 0, translate x from 12 px | |
| The list becoming the rail | Support | 0 | 240 `drawer` | the box narrows; row detail is cut, not faded | together: one object folding |
| Assay and field | Support | 0 | 240 `drawer` | height to 0 | together |
| Kept grains | Support | 0 | travel | to the spine beside the rail | together |
| Headings, core, turns | Static | | | one entrance per container | carried |

Closing is the same path back at 0.7: reader 150 ms, rail 170 ms.

Stepping to the next kept conversation while reading (up, down) is a keyboard
action repeated quickly: the reader's content is replaced with no transition at
all. The spine's marked grain changes scale over 120 ms, because it is one node.

### 7. The assay page and back

| Element | Role | Starts | Duration | Motion | Relationship |
|---|---|---|---|---|---|
| The incoming face | Lead | 0 | 180 `out` | opacity only | crossfade in one container |
| The outgoing face | Support | 0 | 120 | opacity to 0, out of the layout at once | together |
| Its bars, on a later sift | Support | 0 | 200 `out` | height, or the box | each change shows its cause |

Bars do not grow from nothing when the page opens.

### 8. Feedback

| Element | Duration | Motion | Source |
|---|---|---|---|
| Row, chip, legend hover | 0 in, 120 out | a wash; nothing moves | the reel's source (ui-moments): hover is opacity only; LottieFiles: hover exit slower than enter |
| Boxed button press | 120 `out` | scale 0.97 | Emil |
| Small unboxed things (a legend row, a grain) | 60 | opacity 0.78 | ui-moments: 45 ms, opacity .78, no scale |
| A grain under the pointer | 120 `out` | scale 1.6; its line of text is redrawn, not faded | |
| The selected row | 0 | a wash and a 2 px rule | keyboard |
| A label added | 120 `out` | opacity from 0, scale from 0.95 | Emil: never from scale 0 |

### 9. The first pour (once a visit)

| Element | Role | Starts | Duration | Motion | Relationship |
|---|---|---|---|---|---|
| Rows, counts | Static | 0 | 0 | there as soon as the archive answers | |
| Every grain | Decoration | 0 to 180 by lane and column | 420 `out` | from the hopper to its place, opacity from 0 | a wave, under 600 ms in all |

The only delight on the sheet, spent where Emil's table allows it (rare, first
time). It runs on the compositor and nothing waits for it.

### 10. A conversation's own sieve (showing thinking, tools, one family, failures)

| Element | Role | Starts | Duration | Motion | Relationship |
|---|---|---|---|---|---|
| The blocks that appear | Lead | 0 | 120 | opacity only; the turn being read stays put | expand in place |
| The core's strata | Support | 0 | 200 `out` | opacity of what is not passing drops to 25% | together |

## What does not move, and why

1. Rows. They are the interface; a stagger on a list that is redrawn per
   keystroke is a queue (choreography: never stagger keyboard-triggered UI).
2. Numbers. No digit roll: the Stageshow roll is lovely at one change a
   minute and noise at ten a second.
3. Row hover. No lift, no scale: a dense list under a moving pointer shimmers.
4. The pan when a tray is out. No dimming: it is still the answer.
5. Anything while data loads. No skeleton shimmer: the data is local, and a
   shimmer claims a wait that is not there.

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
animation frame: an element with two distinct positions jumped; many, it eased.
For each event above: the lead eases, the static things do not move, the last
move lands inside its budget, and with `--reduced-motion` everything jumps.

## What cannot be judged from the code

- Whether three lanes read as sand settling or as three slabs. Scrub the
  first 300 ms of a sift at quarter speed.
- Whether the commit shake reads as "the sieve shook" or as an error.
- Whether the reader arriving and the list folding read as one object. Scrub
  the first 240 ms of an open.
