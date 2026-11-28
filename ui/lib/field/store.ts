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
/** Dense: a jewel floats above the horizon as a bead; an aggregated grain is drawn only while it flies. */
export const JEWEL = 64, MERGED = 128;

/** The dense heap at rest: a horizon of stacked lab strata over clock bins. */
export interface Horizon {
  /** Bin centres (table px), the floor, the bin width. */
  xs: Float32Array;
  floorY: number;
  binW: number;
  /** Ore index of each stratum, lowest first. */
  order: Uint8Array;
  /** Per stratum k and bin b, the top of the cumulative stack above the floor (px): tops[k * n + b]. */
  tops: Float32Array;
  /** Per bin: raw counts by ore (count[o * n + b]) and cost. */
  count: Int32Array;
  cost: Float64Array;
}

/** A bay's held grains as a bar per lab: x0, y0, x1, y1, ore, alpha (six numbers each). */
export type Bars = Float32Array;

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
}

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
  /** Dense and arranged by time: the horizon drawn at rest instead of every grain. */
  horizon: Horizon | null;
  bars: Bars;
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
    bay: new Int16Array(n).fill(-1), ids: [], at: new Float64Array(n), mass: new Float32Array(n), parentOf: new Int32Array(n).fill(-1), grid: null, kept: 0, beads: false, horizon: null, bars: new Float32Array(0), stageH: 0,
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
