// What a sift writes for the field, kept in module state and keyed by a
// sequence number. The sift source writes one `Targets` per answer (every grain,
// where it rests and how it looks, plus the screens, the solid rectangles and
// the clock), and answers only its `seq`; the view passes that number to the
// canvases, and the draw looks it up here. Nothing per grain crosses the view.
//
// The ring matters: a source is asked for drafts the view may never commit,
// and the draw must follow the answer the view committed, not the latest one
// computed.
import type { Grid } from './grid';

/** Grain flags. */
export const DIAMOND = 1, HOLLOW = 2, ERRORED = 4, HELD = 8, DRAFT = 16, FIELD = 32;
/**
 * A grain drawn as a bead whatever the pan's mode: a jewel above the dense horizon,
 * a crest jewel on a bay's sediment, a bead in a small catch. MERGED: part of a
 * body of strata at rest (it has a real rest point inside its lab's layer, is not
 * drawn there and is not in the resting hit grid); it is drawn only while it flies.
 */
export const JEWEL = 64, MERGED = 128;

/**
 * A body of strata ("mineral strata"): smooth stacked areas by lab with a crisp
 * crest, the one grammar of the dense pan's horizon, a bay's sediment and the
 * plate's drift. Side 0 grows up from a floor at y = `base`, sampled along x;
 * side 1 grows leftwards from a wire at x = `base`, sampled along y.
 */
export interface Strata {
  /** What it is across answers, for the morph: `pan`, or `bay:<the mesh's token>`. */
  key: string;
  side: number;
  base: number;
  /** Sample k is at `s0 + k * ds` along the axis. */
  s0: number;
  ds: number;
  n: number;
  /** Layers, lowest (commonest lab) first, and each one's ore. */
  layers: number;
  ore: Uint8Array;
  /** Cumulative extent from the base (px) per layer and sample, `tops[l * n + k]`; the last layer's is the crest. */
  tops: Float32Array;
  /** 1, or a draft's lighter alpha. */
  alpha: number;
  /** -1 the pan, else the bay (mesh index). */
  bay: number;
  /** The page under it, for its colours: 0 the pan's page, 1 a bay's sunk ground. */
  ground: number;
}

/** A surface a ghost lands on: the top y at each whole px from `x0`. */
export interface Sky { x0: number; top: Float32Array }

/** A bay as the field shows it. */
export interface Bay {
  /** `beads` (35 or fewer held), `strata` (more), or `none`. */
  mode: string;
  held: number;
  /** Crest jewels (strata) or beads (beads). */
  jewels: number;
  x0: number;
  x1: number;
  floor: number;
  sky: Sky;
  /** Its readout's top (table px), above the low side of the pile. */
  readY: number;
  /** The plate's drift: the wire x and, per held grain's height, how far the drift reaches (sampled like its Strata). */
  drift: Strata | null;
}

/**
 * The plate's cost scale, for a ghost's landing height; `decades` is each priced decade's y, lo to hi, the y its
 * label stands on (lib/table.ts), so the drafted graticule lies under its own labels. `labelX` is where the
 * scale's labels begin (right-aligned 4 px in from the viewport's edge); the dashes end 3 px before it.
 */
export interface PlateScale { top: number; bottom: number; lo: number; hi: number; gutter: number; decades: number[]; labelX: number }

/** The weave a screen's strip shows, by what its mesh tests (sieve-A §6). */
export const WEAVE = { words: 0, near: 1, facet: 2, time: 3, plate: 4, twist: 5, bar: 6, comb: 7 } as const;

export interface Screen {
  /** The mesh's key without its sign: a screen keeps its place when turned over. */
  key: string;
  /** The strip's left edge (table px). */
  x: number;
  weave: number;
  /** Wire spacing by how much the mesh holds back: 12 coarse, 6 medium, 3 fine. */
  spacing: number;
  negate: boolean;
  draft: boolean;
  /** The empty slot: a faint dashed strip. */
  empty: boolean;
}

export interface Solid { x0: number; y0: number; x1: number; y1: number }

/** The field band's time axis, for the ruler, the brush and the loupe. */
export interface Clock {
  /** The band, in table px. */
  x0: number; x1: number; y0: number; y1: number;
  /** Real milliseconds at x0 and x1. */
  t0: number; t1: number;
  /** The viewer's UTC offset (minutes): the calendar's days are shifted by it. */
  offset: number;
  /** The brush snaps to this many milliseconds (15 min to a week); `days` when it writes whole days. */
  minor: number;
  days: boolean;
  /** Minor tick positions, for the canvas ruler. */
  ticks: Float32Array;
  /**
   * The ruler's graduations past the minor ticks: where each of its periods starts (x), and what it is
   * (MARK_SPAN a period; MARK_NAMED one whose label shows beside it; MARK_YEAR the first of a year).
   */
  marks?: Float32Array;
  markKind?: Uint8Array;
  /**
   * The ruler's names as the view sets them: for each, where its box starts (its graduation, x) and its
   * text's width, in pairs. The crosshair's reading hides a name it lands on whole (draw.ts, `groundOfReading`).
   */
  names?: Float32Array;
}
export const MARK_SPAN = 0, MARK_NAMED = 1, MARK_YEAR = 2;

export interface Targets {
  seq: number;
  n: number;
  /** Rest centre, half-size, alpha, colour (ore index), flags. */
  x: Float32Array;
  y: Float32Array;
  r: Float32Array;
  a: Float32Array;
  c: Uint8Array;
  f: Uint8Array;
  /** The plate: each trail's end x (0 for none) and its ink step (0..2). */
  trail: Float32Array;
  trailW: Uint8Array;
  /** Swarm strands at rest: `strand[start[k]..start[k+1]]` are one thread's grains, in order. */
  strandStart: Int32Array;
  strand: Int32Array;
  /** Per grain, the strand it is threaded on (-1 for none). */
  strandOf: Int32Array;
  /** The plate's comb teeth: pairs (parent, child). */
  tethers: Int32Array;
  /** The heaviest of the kept (dark mode glows them). */
  glow: Int32Array;
  screens: Screen[];
  solids: Solid[];
  clock: Clock | null;
  mode: string;
  /** What asked for this answer, so the draw can tell a commit from a keystroke. */
  stack: string;
  draft: string;
  arrange: string;
  openId: string;
  width: number;
  height: number;
  wide: boolean;
  /** Where a pour starts (the hopper). */
  hopperX: number;
  hopperY: number;
  /** The field band (also the strip's), for the loupe and the brush. */
  fieldY: number;
  fieldH: number;
  pitch: number;
  /** Per grain, the bay (mesh index) holding it, or -1 when it is kept. */
  bay: Int16Array;
  /** Conversation ids, start times and masses, by corpus index (shared per corpus). */
  ids: readonly string[];
  at: Float64Array;
  mass: Float32Array;
  /** Per corpus index, its parent's index (-1 for none): strands and combs. */
  parentOf: Int32Array;
  grid: Grid | null;
  kept: number;
  /** A normal count (NORMAL or fewer pass the committed meshes): the field's grains are beads. */
  beads: boolean;
  /** Dense and arranged by time: the horizon is drawn at rest instead of every grain. */
  horizon: boolean;
  /** Every body of strata at rest: the pan's horizon, the bays' sediment, the plate's drifts. */
  strata: Strata[];
  /** Per bay (mesh index), how it shows its catch. */
  bays: Bay[];
  /** The pan's surface by time, for a ghost's landing (WHEN and the compartments). */
  sky: Sky | null;
  /** Per grain held by a bay: the next bay that would hold it were its own lifted, or -1 for the pan. */
  route: Int16Array;
  /** Per grain: its cost (NaN when unpriced) and token size class (0..3), by corpus index (shared per corpus). */
  cost: Float32Array;
  size: Uint8Array;
  /** The compartments (x, w pairs) and, per grain, the one it belongs to (-1 none: the new-strata zone at `freshX`). */
  boxes: Float32Array;
  facet: Int16Array;
  /** Per compartment, how many kept fill it (its packing: column by column, `rows` high, from the floor); and those rows. */
  boxFill: Int32Array;
  rows: number;
  /** The new-strata zone's left edge, and its width when it is kept for held grains that would open it (0: none). */
  freshX: number;
  freshW: number;
  plate: PlateScale | null;
  /** The stage's height: the screens' wires run its height. */
  stageH: number;
}

const KEEP = 8;
const ring: Targets[] = [];
let nextSeq = 1;

/** An empty answer for `n` grains: the caller fills the arrays and the rest. */
export function blankTargets(n: number): Targets {
  return {
    seq: 0, n,
    x: new Float32Array(n), y: new Float32Array(n), r: new Float32Array(n), a: new Float32Array(n),
    c: new Uint8Array(n), f: new Uint8Array(n), trail: new Float32Array(n), trailW: new Uint8Array(n),
    strandStart: new Int32Array(1), strand: new Int32Array(0), strandOf: new Int32Array(n).fill(-1), tethers: new Int32Array(0), glow: new Int32Array(0),
    screens: [], solids: [], clock: null, mode: 'when',
    stack: '', draft: '', arrange: 'when', openId: '', width: 0, height: 0, wide: true,
    hopperX: 0, hopperY: 0, fieldY: 0, fieldH: 0, pitch: 12,
    bay: new Int16Array(n).fill(-1), ids: [], at: new Float64Array(n), mass: new Float32Array(n), parentOf: new Int32Array(n).fill(-1), grid: null, kept: 0, beads: false, horizon: false, strata: [], bays: [], sky: null,
    route: new Int16Array(n).fill(-1), cost: new Float32Array(n), size: new Uint8Array(n), boxes: new Float32Array(0), facet: new Int16Array(n).fill(-1), boxFill: new Int32Array(0), rows: 0, freshX: 0, freshW: 0, plate: null, stageH: 0,
  };
}

/** Keep an answer's targets; returns its sequence number. */
export function keepTargets(t: Targets): number {
  t.seq = nextSeq++;
  ring.push(t);
  if (ring.length > KEEP) ring.shift();
  return t.seq;
}
export const targetsFor = (seq: number): Targets | undefined => {
  for (let k = ring.length - 1; k >= 0; k--) if (ring[k]!.seq === seq) return ring[k];
  return undefined;
};
export const latestTargets = (): Targets | undefined => ring[ring.length - 1];
/** For tests: forget every answer. */
export function resetTargets(): void {
  ring.length = 0;
}
