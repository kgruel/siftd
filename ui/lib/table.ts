// The sifting table's geometry: the only place a length is decided. The view
// places its columns from these numbers and the grains land on the same ones.
//
// Read left to right: a hopper, one unit per committed mesh plus the slot the
// next mesh will stand in (each unit a bay with its screen at the right edge),
// then the pan. Everything is in pixels from the table's top-left corner; the
// table is the viewport under the bar.
//
// Every conversation is a grain, all of them (no cap): this writes where each
// one rests into a `Targets` (lib/field/store.ts) and answers its sequence
// number. The field draws from there; nothing per grain crosses the view.
//
//   WHEN   the heap: a true clock across, a count stacked from the floor; a swarm a strand
//   PLATE  the observatory plate: start time across, log10 cost up, exposure trails and combs
//   WHERE VIA BY   compartments: a bin per workspace, service or lab, filled from the floor
//
// Below 900 px the same sift is a 96 px strip: a 14 px bay per mesh, then the heap.
import type { Result } from '../app.contract.d.ts';
import { HARNESS_MARKS, vendorMark } from './marks';
import { PERIODS, spanAt, type MeshSpec, type Period, type Span } from './mesh';
import { buildGrid } from './field/grid';
import { DIAMOND, DRAFT, ERRORED, FIELD, HELD, HOLLOW, WEAVE, blankTargets, keepTargets, type Clock, type Screen, type Solid, type Targets } from './field/store';
import { minorFor, ticksOf } from './field/clock';
import { oreIndex } from './field/palette';
import { massOf } from './field/sim';

type Sieve = Result<'sift'>;
export type Geo = Sieve['geo'];
export type Bin = Sieve['bins'][number];
export type Decade = Sieve['decades'][number];

/** The bar above the table. */
export const BAR = 52;
/** Below this the table is a strip. */
export const WIDE = 900;
export const HOPPER = 56;
export const UNIT_MIN = 72;
export const UNIT_MAX = 116;
/** A mesh's strip, at its unit's right edge. */
export const SCREEN = 10;
export const PAD = 28;
/** The pan's head in the stage: the tally and its controls on one line. */
export const HEAD = 40;
export const ASSAY_H = 28;
/** Between the assay and the field. */
export const ASSAY_GAP = 6;
/** The field band: fixed, so a refit never moves the list (sieve-A §3). */
export const FIELD_H = 140;
export const FIELD_H_MIN = 96;
export const AXIS_H = 20;
/** Between the field's axis and the list. */
export const LIST_GAP = 10;
/** The slot with no draft: a slim dashed wire beside the hopper, not a resting bay. */
export const SLOT_W = 18;
/** Under the field's axis, the stage's last few px. */
export const STAGE_FOOT = 4;
/** On the assay and in a conversation the stage is a ribbon of chips this tall. */
export const RIBBON_H = 48;
/** A bay's pile starts under its nameplate. */
export const BAY_TOP = 92;
export const RAIL_MIN = 240;
export const RAIL_MAX = 320;
/** The heap's pitch, largest first: the first that fits the tallest column into the band. */
export const PITCHES = [12, 10, 8, 6, 5, 4, 3, 2.5, 2, 1.5] as const;
/** A bay's pitch, largest first. */
export const BAY_PITCHES = [6, 5, 4, 3, 2.5, 2, 1.5] as const;
/** A strand taller than this folds into the next column. */
export const FOLD = 8;
/** Past this many kept the stones are a size smaller. */
export const MANY = 2000;
/** Square sides by size class (tokens): few, and many. */
export const SIDES = [2, 3, 4, 6] as const;
export const SIDES_MANY = [1.5, 2, 3, 4] as const;
/** Held: 60% size, 50% alpha; 35% when the draft holds it. */
export const HELD_SIZE = 0.6, HELD_ALPHA = 0.5, DRAFT_ALPHA = 0.35;
/** A bay's floor is this far above the table's bottom; a pile stops this far under `head`. */
export const FLOOR_GAP = 14;
export const PILE_GAP = 40;
/** Workspaces named in the field before the rest are `other`. */
export const WS_NAMED = 12;
/** The plate: trails at least this long (12 past MANY), at most this many (the dearest). */
export const TRAIL_MIN = 3, TRAIL_MIN_MANY = 12, TRAILS_MAX = 3000;
/** The plate's unpriced gutter, under the scale. */
export const GUTTER = 12;
/** The heaviest 3% of the kept glow in dark mode, at most this many. */
export const GLOW_SHARE = 0.03, GLOW_MAX = 200;
/** At this many or fewer the field is drawn as beads (circles; diamonds for sub-agents) with room between. */
export const NORMAL = 1200;
/** Bead diameters by token class, the gap between neighbours, and the least a crowded field may shrink them. */
export const BEADS = [5, 7, 9, 12] as const;
export const BEAD_GAP = 1.5, BEAD_MIN_SCALE = 0.5;
/**
 * Mounds at a normal count: the slope a crest of single beads holds (tan of its angle
 * of repose), the steeper one a swarm's bunch holds, how fast a flank steepens away
 * from the crest (per px: it rounds the crest), the air round a swarm, and the air
 * kept over the tallest crest.
 */
export const REPOSE = 0.8, REPOSE_SWARM = 1.2, CURVE = 0.014, SWARM_AIR = 4, CREST_AIR = 8;
/**
 * A bunch set down whole moves sideways while that is this much lower per px (no curve: it
 * is wide, and a curve would stack bunches into towers), and counts each px its foot would
 * hang over the ground as this much height.
 */
export const REPOSE_BUNCH = 0.6, HANG = 2.5;
/**
 * A swarm of this many or more is poured as a bunch, after every single bead; its children
 * are dropped round its parent with a spread of DOME · √n bead pitches; a bead's gap varies
 * over GAP_JITTER px, centred on BEAD_GAP.
 */
export const BUNCH = 4, DOME = 0.55, GAP_JITTER = 2.2;
/** A session that ran longer than this was resumed: its trail is a short fading tail, not a line across the plate. */
export const RESUMED_MS = 12 * 3_600_000, TAIL = 24;
/** The strip below 900 px. */
export const STRIP_H = 96, STRIP_BAY = 14, STRIP_GUTTER = 16, STRIP_AXIS = 14;
export const STRIP_PITCHES = [4, 3, 2.5, 2, 1.5] as const;
/** Where a narrow window's mesh chips sit, seen from the strip: up and to the left of it. */
export const STRIP_CHIP_X = 40, STRIP_CHIP_W = 110, STRIP_CHIP_UP = 30;

export type Arrange = 'when' | 'plate' | 'ws' | 'via' | 'by';
export const ARRANGES: readonly Arrange[] = ['when', 'plate', 'ws', 'via', 'by'];
export const normaliseArrange = (a: string): Arrange => (ARRANGES as readonly string[]).includes(a) ? a as Arrange : 'when';

const clamp = (lo: number, v: number, hi: number) => Math.min(hi, Math.max(lo, v));
const DAY = 86_400_000;

/** A grain's size class by where its tokens fall in the corpus (three classes, for the rows' figures). */
export function sizer(tokens: readonly number[]): (n: number) => 0 | 1 | 2 {
  const sorted = [...tokens].sort((a, b) => a - b);
  const at = (q: number) => sorted[Math.min(sorted.length - 1, Math.floor(sorted.length * q))] ?? 0;
  const medium = at(0.45), large = at(0.82);
  return (n) => (n >= large ? 2 : n >= medium ? 1 : 0);
}

/** What the table reads of a conversation. */
export interface Item {
  id: string;
  at: number;
  /** When it ended; `at` when unknown. */
  ended: number;
  name: string;
  harness: string;
  vendor: string;
  tokens: number;
  cost: number | null;
  ore: string;
  /** Its parent's id; '' for a root. */
  parent: string;
  kin: string;
  errors: number;
}

export interface TableInput {
  /** The viewport. */
  width: number;
  height: number;
  /** Committed meshes. */
  committed: number;
  /** A draft is being typed: it is the slot's mesh, and what it holds rests in the slot's bay. */
  drafting: boolean;
  /** The corpus, newest first: every one is drawn. */
  items: readonly Item[];
  /** Per item: the index of the mesh that holds it, or the mesh count when it passes them all. */
  band: readonly number[];
  openId: string;
  arrange: string;
  offset: number;
  epoch: number;
  /** Unused: sizes are classed per corpus here. Kept so callers need not change. */
  sizeOf?: (tokens: number) => number;
  /** Each mesh's test (committed, then the draft): the weave its screen shows. */
  specs?: readonly MeshSpec[];
  /** The stack and the draft as written, so the field can tell a commit from a keystroke. */
  stack?: string;
  draft?: string;
  /** A tray is out beside the list (a solid wall to the grains), on the assay page (the pan is covered). */
  tray?: boolean;
  weighing?: boolean;
}

export interface Table {
  geo: Geo;
  /** Each unit's left edge, committed meshes then the slot. */
  meshX: number[];
  bins: Bin[];
  decades: Decade[];
  arrange: Arrange;
  /** The field's rows and pitch. */
  rows: number;
  pitch: number;
  /** How many grains are drawn: all of them on a wide table or a strip. */
  drawn: number;
  /** The field's answer, by sequence number (lib/field/store.ts). */
  seq: number;
  targets: Targets;
}

// ---- Horizontal -----------------------------------------------------------------

export function unitWidth(width: number, committed: number): number {
  return clamp(UNIT_MIN, Math.floor((0.4 * width - HOPPER) / (committed + 1)), UNIT_MAX);
}

/** The field band's height for a window: 160 px, less on a short one. */
export const fieldHeight = (tableH: number) => clamp(FIELD_H_MIN, Math.round(tableH * 0.165), FIELD_H);

// ---- Per corpus ------------------------------------------------------------------

interface Facts {
  ids: string[];
  mass: Float32Array;
  colour: Uint8Array;
  /** Size class 0..3 by tokens. */
  size: Uint8Array;
  flags: Uint8Array;
  parentOf: Int32Array;
  /** Children by index, in corpus order (newest first). */
  children: Map<number, number[]>;
  /** Lab rank (commonest 0): the order the heap settles in, fixed per corpus. */
  labRank: Uint8Array;
  costRank: Float32Array;
  at: Float64Array;
}
const perCorpus = new WeakMap<readonly Item[], Facts>();

function factsOf(items: readonly Item[]): Facts {
  let f = perCorpus.get(items);
  if (f) return f;
  const n = items.length;
  const ids = items.map((c) => c.id);
  const index = new Map(ids.map((id, i) => [id, i]));
  const mass = new Float32Array(n), colour = new Uint8Array(n), size = new Uint8Array(n), flags = new Uint8Array(n);
  const parentOf = new Int32Array(n).fill(-1), costRank = new Float32Array(n);
  const sorted = items.map((c) => c.tokens).sort((a, b) => a - b);
  const q = (p: number) => sorted[Math.min(n - 1, Math.floor(n * p))] ?? 0;
  const cut = [q(0.4), q(0.75), q(0.93)];
  const labs = new Map<number, number>();
  const children = new Map<number, number[]>();
  for (let i = 0; i < n; i++) {
    const c = items[i]!;
    mass[i] = massOf(c.cost);
    colour[i] = oreIndex(c.ore);
    size[i] = c.tokens >= cut[2]! ? 3 : c.tokens >= cut[1]! ? 2 : c.tokens >= cut[0]! ? 1 : 0;
    flags[i] = (c.kin === 'subagent' ? DIAMOND : 0) | (c.cost === null ? HOLLOW : 0) | (c.errors > 0 ? ERRORED : 0);
    labs.set(colour[i]!, (labs.get(colour[i]!) ?? 0) + 1);
    costRank[i] = c.cost ?? -1;
    const p = c.parent === '' ? undefined : index.get(c.parent);
    if (p !== undefined && p !== i) {
      parentOf[i] = p;
      const kids = children.get(p);
      if (kids) kids.push(i); else children.set(p, [i]);
    }
  }
  const rankOf = new Map([...labs].sort((a, b) => b[1] - a[1] || a[0] - b[0]).map(([c], r) => [c, r]));
  const labRank = new Uint8Array(n);
  for (let i = 0; i < n; i++) labRank[i] = rankOf.get(colour[i]!) ?? 0;
  f = { ids, mass, colour, size, flags, parentOf, children, labRank, costRank, at: Float64Array.from(items, (c) => c.at) };
  perCorpus.set(items, f);
  return f;
}

// ---- Strata ----------------------------------------------------------------------

/** A stratum as a grouping makes it, before it has a place. */
interface Stratum {
  token: string;
  name: string;
  label: string;
  lead: string;
  month: number;
  mark: string;
  count: number;
}

interface Grouping {
  /** Per item, its bin, or -1 when a committed mesh holds it. */
  of: Int32Array;
  bins: Stratum[];
}

const MONTH_SHORT = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

const knownHarness = (h: string) => Object.hasOwn(HARNESS_MARKS, h);
export const harnessKey = (h: string) => (knownHarness(h) ? h : 'unknown');
export const harnessName = (h: string) => (knownHarness(h) ? HARNESS_MARKS[h]!.name : h);

function facetGroupings(items: readonly Item[], base: Uint8Array, arrange: 'ws' | 'via' | 'by'): Grouping[] {
  const n = base.length;
  const keyOf = arrange === 'ws' ? (c: Item) => c.name : arrange === 'via' ? (c: Item) => c.harness : (c: Item) => c.vendor;
  const counts = new Map<string, number>();
  const rankOfItem = new Int32Array(n).fill(-1);
  const keys: string[] = new Array(n);
  for (let i = 0; i < n; i++) {
    if (base[i] === 0) continue;
    const k = keys[i] = keyOf(items[i]!);
    counts.set(k, (counts.get(k) ?? 0) + 1);
  }
  const ranked = [...counts].sort((a, b) => b[1] - a[1] || (a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : 0));
  const rankOf = new Map(ranked.map(([k], r) => [k, r]));
  for (let i = 0; i < n; i++) if (base[i] !== 0) rankOfItem[i] = rankOf.get(keys[i]!)!;
  const describe = (key: string) => arrange === 'ws'
    ? { token: `ws:${key}`, name: key, mark: '' }
    : arrange === 'via'
      ? { token: `via:${key}`, name: harnessName(key), mark: harnessKey(key) }
      : { token: `by:${key}`, name: vendorMark(key).name, mark: key };
  // Every value named, then a bigger and bigger `other` (merging one value alone changes nothing).
  const total = ranked.length;
  const named: number[] = [];
  const first = Math.min(total, arrange === 'ws' ? WS_NAMED : total);
  for (let k = first; k >= 1; k--) if (!(k === total - 1 && first === total)) named.push(k);
  if (total === 0) named.push(0);
  return named.map((k) => {
    const bins: Stratum[] = ranked.slice(0, k).map(([key, count]) => ({ ...describe(key), label: '', lead: '', month: -1, count }));
    if (k < total) {
      bins.push({ token: '', name: 'other', mark: arrange === 'ws' ? '' : 'unknown', label: '', lead: '', month: -1, count: ranked.slice(k).reduce((m, [, c]) => m + c, 0) });
    }
    const of = new Int32Array(n).fill(-1);
    for (let i = 0; i < n; i++) if (rankOfItem[i]! >= 0) of[i] = Math.min(rankOfItem[i]!, k);
    return { of, bins };
  });
}

/** A stratum's name is engraved in `Plate`: this wide a letter, with its tracking. */
export const LABEL_CHAR = 7.5;
const LABEL_GAP = 10;
/** A mark before a name, with its gap. */
const MARK_W = 15;

/** How many letters of a name a stratum this wide has room for. */
const roomFor = (w: number, mark: string, pitch: number) => Math.floor((w + pitch - LABEL_GAP - (mark === '' ? 0 : MARK_W)) / LABEL_CHAR);

/**
 * Which strata are named, so no name runs into the next. A facet's name is cut
 * to the room its stratum has. Dates keep their text and give way to each
 * other: the ones that say a month go first, then every other one by its
 * number; within each, the stratum that keeps the most goes first, then the
 * one with the most in it, then the later. So a stratum that keeps anything
 * loses its label only to a month, or to one that keeps at least as much.
 */
export function fitLabels(
  bins: readonly { x: number; w: number; label: string; mark: string; kept: number; total: number }[], arrange: Arrange, pitch: number,
): string[] {
  if (arrange !== 'when' && arrange !== 'plate') {
    return bins.map((b) => {
      const room = roomFor(b.w, b.mark, pitch);
      if (b.label.length <= room) return b.label;
      return room >= 4 ? `${b.label.slice(0, room - 1)}…` : '';
    });
  }
  const out = bins.map(() => '');
  const taken: [number, number][] = [];
  const place = (i: number, text: string) => {
    const a = bins[i]!.x, z = a + text.length * LABEL_CHAR + LABEL_GAP;
    if (text === '' || !taken.every(([ta, tz]) => z <= ta || a >= tz)) return false;
    taken.push([a, z]);
    out[i] = text;
    return true;
  };
  const lettered = (text: string) => /[a-z]/i.test(text);
  const order = bins.map((_, i) => i).sort((a, b) => bins[b]!.kept - bins[a]!.kept || bins[b]!.total - bins[a]!.total || b - a);
  for (const i of order) if (lettered(bins[i]!.label)) place(i, bins[i]!.label);
  for (const i of order) {
    if (out[i] !== '') continue;
    // One that said its month and lost goes by its number.
    const bare = bins[i]!.label.replace(/ [a-z]+$/i, '');
    if (!lettered(bare)) place(i, bare);
  }
  return out;
}

/** A label whose text would cross the axis's left or right edge is dropped (it would be clipped: "DE" for Dec). */
export const clipLabel = (x: number, label: string, x0: number, x1: number): string =>
  label === '' || x < x0 - 2 || x + label.length * LABEL_CHAR > x1 + 2 ? '' : label;

/** Columns left over go to the strata whose names are cut: one each, from the left, round and round. */
function widen(cols: number[], bins: readonly Stratum[], avail: number, pitch: number): void {
  let spare = avail - cols.reduce((n, c) => n + c, 0) - Math.max(0, cols.length - 1);
  while (spare > 0) {
    let gave = false;
    for (let b = 0; b < cols.length && spare > 0; b++) {
      if (bins[b]!.name.length > roomFor(cols[b]! * pitch, bins[b]!.mark, pitch)) { cols[b]!++; spare--; gave = true; }
    }
    if (!gave) return;
  }
}

/** Columns a grouping needs at `rows` rows: each bin side by side, one empty column between. */
const columnsAt = (counts: readonly number[], minw: number, rows: number) =>
  counts.reduce((n, c) => n + Math.max(minw, Math.ceil(c / rows)), 0) + Math.max(0, counts.length - 1);

/** The fewest rows at which a grouping fits `avail` columns, or Infinity. */
export function rowsToFit(counts: readonly number[], minw: number, avail: number): number {
  if (counts.length === 0) return 1;
  let hi = Math.max(1, ...counts);
  if (columnsAt(counts, minw, hi) > avail) return Infinity;
  let lo = 1;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (columnsAt(counts, minw, mid) <= avail) hi = mid; else lo = mid + 1;
  }
  return lo;
}

/** A compartment arrangement: the finest grouping with the largest pitch that fits the band. */
function chooseFacet(groupings: readonly Grouping[], fieldW: number, band: number): { pick: number; pitch: number; rows: number } {
  for (let g = 0; g < groupings.length; g++) {
    const counts = groupings[g]!.bins.map((b) => b.count);
    for (const p of PITCHES) {
      const rows = Math.max(1, Math.floor(band / p)), avail = Math.floor(fieldW / p);
      if (columnsAt(counts, 2, rows) <= avail) return { pick: g, pitch: p, rows };
    }
  }
  const last = groupings.length - 1, p = PITCHES[PITCHES.length - 1]!;
  return { pick: last, pitch: p, rows: Math.max(1, Math.floor(band / p)) };
}

// ---- The heap ---------------------------------------------------------------------
// A unit is a root of the base set and its descendants in it (a swarm), placed
// in the root's column, settling by lab (commonest lowest), then start time.

interface Heap {
  pitch: number;
  /** Vertical pitch: the pitch, or less when even 1.5 px does not fit the band. */
  py: number;
  cols: number;
  /** Units in placement order (by column, lab, start), each as `members[unitStart[u]..unitStart[u+1]]`. */
  unitStart: Int32Array;
  members: Int32Array;
  unitCol: Int32Array;
}

function unitsOf(items: readonly Item[], f: Facts, base: Uint8Array): { roots: number[]; start: Int32Array; members: Int32Array } {
  const n = base.length, roots: number[] = [], seen = new Uint8Array(n);
  const list: number[] = [], start: number[] = [0];
  // A root is in the base set and its parent is not (or it has none).
  for (let i = n - 1; i >= 0; i--) {
    if (!base[i] || (f.parentOf[i]! >= 0 && base[f.parentOf[i]!])) continue;
    roots.push(i);
    const stack = [i];
    const unit: number[] = [];
    while (stack.length > 0) {
      const k = stack.pop()!;
      if (seen[k]) continue;
      seen[k] = 1;
      unit.push(k);
      const kids = f.children.get(k);
      if (kids) for (const c of kids) if (base[c] && !seen[c]) stack.push(c);
    }
    // The root first, then its swarm in spawn order (oldest first: corpus order is newest first).
    const head = unit[0]!;
    const rest = unit.slice(1).sort((a, b) => items[a]!.at - items[b]!.at || b - a);
    list.push(head, ...rest);
    start.push(list.length);
  }
  return { roots, start: Int32Array.from(start), members: Int32Array.from(list) };
}

/** How many slots each column takes for these units at `cols` columns, folds included. */
function loads(unitCol: Int32Array, start: Int32Array, cols: number): Int32Array {
  const h = new Int32Array(cols + 64);
  for (let u = 0; u < unitCol.length; u++) {
    const size = start[u + 1]! - start[u]!;
    for (let k = 0, c = unitCol[u]!; k < size; k += FOLD, c++) h[Math.min(h.length - 1, c)]! += Math.min(FOLD, size - k);
  }
  return h;
}

function heapOf(items: readonly Item[], f: Facts, base: Uint8Array, clock: Clock, band: number, pitches: readonly number[]): Heap {
  const { roots, start, members } = unitsOf(items, f, base);
  const fieldW = clock.x1 - clock.x0;
  const atOf = (i: number) => (items[i]!.at > 0 ? items[i]!.at : clock.t0);
  let best: Heap | null = null;
  for (const p of pitches) {
    const cols = Math.max(1, Math.floor(fieldW / p));
    const unitCol = new Int32Array(roots.length);
    for (let u = 0; u < roots.length; u++) {
      unitCol[u] = clamp(0, Math.floor(((atOf(roots[u]!) - clock.t0) / (clock.t1 - clock.t0 || 1)) * cols), cols - 1);
    }
    const h = loads(unitCol, start, cols);
    let tallest = 0;
    for (let c = 0; c < h.length; c++) tallest = Math.max(tallest, h[c]!);
    const fits = tallest * p <= band;
    if (fits || p === pitches[pitches.length - 1]) {
      // Placement order: by column, then lab (commonest lowest), then start.
      const order = Array.from({ length: roots.length }, (_, u) => u).sort((a, b) =>
        unitCol[a]! - unitCol[b]! || f.labRank[roots[a]!]! - f.labRank[roots[b]!]! || atOf(roots[a]!) - atOf(roots[b]!) || roots[b]! - roots[a]!);
      const us = new Int32Array(order.length + 1), ms = new Int32Array(members.length), uc = new Int32Array(order.length);
      let m = 0;
      order.forEach((u, k) => {
        us[k] = m; uc[k] = unitCol[u]!;
        for (let j = start[u]!; j < start[u + 1]!; j++) ms[m++] = members[j]!;
      });
      us[order.length] = m;
      best = { pitch: p, py: fits ? p : band / Math.max(1, tallest), cols, unitStart: us, members: ms, unitCol: uc };
      break;
    }
  }
  return best!;
}

// One answer's slow parts are kept: they depend on the corpus, the base set (what
// passes every committed mesh), the arrangement, the clock and the band only, so
// typing a draft never recomputes them. The base set is compared in full.
const sameSet = (a: Uint8Array, b: Uint8Array) => a.length === b.length && a.every((v, i) => v === b[i]);
let groupMemo: { items: readonly Item[]; base: Uint8Array; arrange: string; offset: number; groupings: Grouping[] } | null = null;
let heapMemo: { items: readonly Item[]; base: Uint8Array; key: string; heap: Heap } | null = null;

function groupingsFor(items: readonly Item[], base: Uint8Array, arrange: 'ws' | 'via' | 'by', offset: number): Grouping[] {
  if (groupMemo && groupMemo.items === items && groupMemo.arrange === arrange && groupMemo.offset === offset && sameSet(groupMemo.base, base)) return groupMemo.groupings;
  const groupings = facetGroupings(items, base, arrange);
  groupMemo = { items, base, arrange, offset, groupings };
  return groupings;
}

function heapFor(items: readonly Item[], f: Facts, base: Uint8Array, clock: Clock, band: number, pitches: readonly number[]): Heap {
  const key = `${clock.x0},${clock.x1},${clock.t0},${clock.t1},${band},${pitches.join('/')}`;
  if (heapMemo && heapMemo.items === items && heapMemo.key === key && sameSet(heapMemo.base, base)) return heapMemo.heap;
  const heap = heapOf(items, f, base, clock, band, pitches);
  heapMemo = { items, base, key, heap };
  return heap;
}

// ---- The clock and its ruler -------------------------------------------------------

/** A true clock over what the committed meshes keep, padded 2% a side, at least an hour. */
function clockOf(items: readonly Item[], base: Uint8Array, x0: number, x1: number, y0: number, y1: number, offset: number): Clock {
  let lo = Infinity, hi = -Infinity;
  for (let i = 0; i < base.length; i++) {
    if (!base[i]) continue;
    const at = items[i]!.at;
    if (at > 0) { lo = Math.min(lo, at); hi = Math.max(hi, at); }
  }
  if (lo === Infinity) { lo = 0; hi = DAY; }
  if (hi - lo < 3_600_000) { const mid = (lo + hi) / 2; lo = mid - 1_800_000; hi = mid + 1_800_000; }
  const pad = (hi - lo) * 0.02;
  const t0 = lo - pad, t1 = hi + pad;
  const minor = minorFor((t1 - t0) / Math.max(1, x1 - x0));
  const c: Clock = { x0, x1, y0, y1, t0, t1, offset, minor, days: minor >= DAY, ticks: new Float32Array(0) };
  c.ticks = ticksOf(c);
  return c;
}

/** The ruler's strata: the finest period at least 16 px wide, every one across the clock. */
function rulerOf(items: readonly Item[], base: Uint8Array, kept: (i: number) => boolean, c: Clock): { bins: Stratum[]; x: number[]; w: number[]; kept: number[] } {
  const off = c.offset * 60_000;
  const xOf = (s: number) => c.x0 + ((s - off - c.t0) / (c.t1 - c.t0)) * (c.x1 - c.x0);
  let unit: Period = 'year';
  for (const u of PERIODS) {
    const s = spanAt(u, c.t0 + (c.t1 - c.t0) / 2, c.offset);
    if (xOf(s.end) - xOf(s.start) >= 16) { unit = u; break; }
  }
  const spans: Span[] = [];
  let s = spanAt(unit, c.t0, c.offset);
  while (s.start - off < c.t1 && spans.length < 400) { spans.push(s); s = spanAt(unit, s.end - off + 1, c.offset); }
  const counts = new Array(spans.length).fill(0), keptN = new Array(spans.length).fill(0);
  for (let i = 0; i < base.length; i++) {
    if (!base[i]) continue;
    const at = items[i]!.at + off;
    // Binary search for the span.
    let lo = 0, hi = spans.length - 1;
    while (lo < hi) { const mid = (lo + hi + 1) >> 1; if (spans[mid]!.start <= at) lo = mid; else hi = mid - 1; }
    if (spans[lo] && at >= spans[lo]!.start && at < spans[lo]!.end) { counts[lo]++; if (kept(i)) keptN[lo]++; }
  }
  const daily = unit === 'day' || unit === 'week';
  let lastYear = -1;
  const bins = spans.map((span, b): Stratum => {
    const d = new Date(span.start);
    const year = d.getUTCFullYear(), mon = MONTH_SHORT[d.getUTCMonth()]!, date = d.getUTCDate();
    let label = '';
    if (unit === 'year') label = `${year}`;
    else if (unit === 'quarter') label = year !== lastYear ? `${year}` : '';
    else if (unit === 'month') label = mon;
    else label = `${date}`;
    lastYear = year;
    return { token: `on:${span.key}`, name: span.name, label, lead: daily ? `${date} ${mon}` : '', month: daily ? year * 12 + d.getUTCMonth() : -1, mark: '', count: counts[b] };
  });
  const xs = spans.map((sp) => Math.max(c.x0, xOf(sp.start)));
  const ws = spans.map((sp, b) => Math.max(1, Math.min(c.x1, xOf(sp.end)) - xs[b]!));
  // A month is said once, on its first stratum that keeps anything (or its first).
  const lead = new Map<number, number>();
  bins.forEach((b, i) => {
    if (b.month < 0) return;
    const at = lead.get(b.month);
    if (at === undefined || (keptN[at] === 0 && keptN[i] > 0)) lead.set(b.month, i);
  });
  bins.forEach((b, i) => { if (b.month >= 0 && lead.get(b.month) === i) b.label = b.lead; });
  return { bins, x: xs, w: ws, kept: keptN };
}

/** The plate's cost scale: $0.01 up to the decade above the costliest, fixed per corpus. */
function scaleOf(items: readonly Item[]): { lo: number; hi: number } {
  let max = 0.01;
  for (const c of items) if (c.cost !== null && c.cost > max) max = c.cost;
  return { lo: -2, hi: Math.max(0, Math.ceil(Math.log10(max) + 1e-9)) };
}
const scaleMemo = new WeakMap<readonly Item[], { lo: number; hi: number }>();

const decadeLabel = (e: number) => (e <= -1 ? `$.${"0".repeat(-e - 1)}1` : e < 3 ? `$${10 ** e}` : e < 6 ? `$${10 ** (e - 3)}k` : `$${10 ** (e - 6)}M`);
const decadeToken = (e: number) => `$>${e <= -1 ? (10 ** e).toFixed(-e) : 10 ** e}`;

// ---- Screens ----------------------------------------------------------------------

function weaveOf(spec: MeshSpec | undefined): number {
  if (!spec) return WEAVE.words;
  switch (spec.kind as string) {
    case 'text': return WEAVE.words;
    case 'near': return WEAVE.near;
    case 'when': case 'on': case 'at': case 'dow': return WEAVE.time;
    case 'cost': case 'tokens': case 'turns': return WEAVE.plate;
    case 'tool': case 'failed': case 'shell': return WEAVE.twist;
    case 'has': return WEAVE.bar;
    case 'is': case 'agent': return WEAVE.comb;
    default: return WEAVE.facet;
  }
}

// ---- The layout ---------------------------------------------------------------------

export function layoutTable(input: TableInput): Table {
  const W = input.width, tableH = input.height - BAR;
  const wide = W >= WIDE;
  const reading = input.openId !== '';
  const arrange = normaliseArrange(input.arrange);
  const n = input.committed + 1;
  const meshCount = input.committed + (input.drafting ? 1 : 0);
  // Every standing mesh and a draft has a bay; with no draft the slot is a slim wire.
  const unit = unitWidth(W, Math.max(0, meshCount - 1));
  const slotW = input.drafting ? unit : SLOT_W;
  const panX = wide ? HOPPER + input.committed * unit + slotW : 0;
  const panW = W - panX;
  const items = input.items, N = items.length;
  const f = factsOf(items);
  const band = input.band;
  const bandH = fieldHeight(tableH);

  // The stage: one full-width plane under the bar (hopper, bays, the pan's field), the list
  // under it at full width. Reading, the stage is a ribbon and the reader has the rest.
  const fieldX = panX + PAD, fieldX1 = W - PAD;
  const assayY = HEAD;
  const assayH = reading ? 0 : ASSAY_H;
  const fieldY = HEAD + ASSAY_H + ASSAY_GAP;
  const fieldH = reading ? 0 : bandH;
  const axisH = reading ? 0 : AXIS_H;
  const stageH = fieldY + bandH + AXIS_H + STAGE_FOOT;
  const listY = reading ? RIBBON_H : stageH + LIST_GAP;
  const geo: Geo = {
    wide, width: W, height: tableH, hopper: HOPPER, unit, screen: SCREEN, panX, panW, pad: PAD, head: HEAD,
    assayY, assayH, fieldY, fieldH, axisH, listY,
    railW: clamp(RAIL_MIN, Math.round(W * 0.24), RAIL_MAX),
    spineX: panX + 9,
    stripH: STRIP_H,
    stageH, slotW, ribbonH: RIBBON_H,
  };
  const meshX = Array.from({ length: n }, (_, m) => (wide ? HOPPER + m * unit : 0));

  const base = new Uint8Array(N);
  let keptN = 0;
  for (let i = 0; i < N; i++) {
    if (band[i]! >= input.committed) base[i] = 1;
    if (band[i] === meshCount) keptN++;
  }
  const isKept = (i: number) => band[i] === meshCount;
  const sides = keptN > MANY ? SIDES_MANY : SIDES;
  let baseN = 0;
  for (let i = 0; i < N; i++) baseN += base[i]!;
  const beads = wide && baseN <= NORMAL;

  const t = blankTargets(N);
  t.ids = f.ids; t.at = f.at; t.mass = f.mass; t.parentOf = f.parentOf;
  t.mode = !wide ? 'strip' : reading ? 'spine' : arrange;
  t.stack = input.stack ?? ''; t.draft = input.draft ?? ''; t.arrange = arrange; t.openId = input.openId;
  t.width = W; t.height = input.height; t.wide = wide; t.kept = keptN; t.beads = beads;
  for (let i = 0; i < N; i++) {
    t.c[i] = f.colour[i]!;
    t.f[i] = f.flags[i]! | (isKept(i) ? 0 : HELD) | (input.drafting && band[i] === input.committed ? DRAFT : 0);
    t.bay[i] = isKept(i) ? -1 : band[i]!;
  }

  // ---- The narrow strip --------------------------------------------------------------
  if (!wide) {
    // The strip is the pan's field alone, full width. What a mesh holds is said on its chip
    // (a bar and a count); its grains leave the field toward the chip, up and to the left,
    // and fade as they reach it, and come back from it when the mesh is lifted.
    const sw = Math.max(1, W - 2 * STRIP_GUTTER), sh = STRIP_H;
    const floorY = sh - STRIP_AXIS;
    const clock = clockOf(items, base, 2, sw - 2, 4, floorY, input.offset);
    const ruler = rulerOf(items, base, isKept, clock);
    const bins = ruler.bins.map((b, i): Bin => ({ token: b.token, x: 0, w: 0, label: b.label, mark: '', kept: ruler.kept[i]!, total: b.count, title: `${b.name} · ${ruler.kept[i]} of ${b.count} kept` }));
    placeHeap(t, items, f, base, isKept, clock, floorY - 4, STRIP_PITCHES, keptN > MANY ? SIDES_MANY : SIDES, 1);
    for (let i = 0; i < N; i++) {
      if (isKept(i)) continue;
      t.x[i] = Math.min(sw - 8, STRIP_CHIP_X + band[i]! * STRIP_CHIP_W);
      t.y[i] = -STRIP_CHIP_UP;
      t.r[i] = 1;
      t.a[i] = 0;
    }
    t.clock = clock; t.fieldY = 4; t.fieldH = floorY - 4; t.hopperX = 0; t.hopperY = sh / 2;
    t.screens = [];
    t.grid = buildGrid(t.x, t.y, t.r, N, sw, sh, (i) => t.a[i]! > 0);
    const seq = keepTargets(t);
    return { geo, meshX, bins, decades: [], arrange, rows: 0, pitch: t.pitch, drawn: N, seq, targets: t };
  }

  // ---- The field band ----------------------------------------------------------------
  const floorY = fieldY + bandH;
  t.stageH = stageH;
  let bins: Bin[] = [];
  let plateY: ((cost: number) => number) | null = null;
  let decades: Decade[] = [];
  let rows = 0, pitch = 12;
  const clock = clockOf(items, base, fieldX, fieldX1, fieldY, floorY, input.offset);
  t.clock = clock; t.fieldY = fieldY; t.fieldH = bandH;

  if (arrange === 'when' || arrange === 'plate') {
    const ruler = rulerOf(items, base, isKept, clock);
    bins = ruler.bins.map((b, i): Bin => ({
      token: b.token, x: ruler.x[i]!, w: ruler.w[i]!, label: b.label, mark: '', kept: ruler.kept[i]!, total: b.count,
      title: `${b.name} · ${ruler.kept[i]} of ${b.count} kept`,
    }));
    if (arrange === 'when' && beads) {
      if (!reading) { const m = placeMounds(t, items, f, isKept, clock, bandH); pitch = m.pitch; rows = m.rows; }
    } else if (arrange === 'when') {
      const heap = placeHeap(t, items, f, base, isKept, clock, bandH, PITCHES, sides, reading ? 0 : 1);
      pitch = heap.pitch; rows = Math.round(bandH / heap.py);
    } else {
      const scale = scaleMemo.get(items) ?? scaleOf(items);
      scaleMemo.set(items, scale);
      const top = fieldY + 6, bottom = floorY - GUTTER - 4;
      const yOf = (cost: number) => bottom - ((Math.log10(Math.max(0.01, cost)) - scale.lo) / (scale.hi - scale.lo)) * (bottom - top);
      plateY = yOf;
      decades = [];
      for (let e = scale.lo; e <= scale.hi; e++) decades.push({ token: decadeToken(e), y: Math.round(yOf(10 ** e)), label: decadeLabel(e) });
      if (!reading) placePlate(t, items, f, isKept, clock, yOf, floorY - GUTTER / 2, sides, keptN, beads);
      pitch = 0; rows = 0;
    }
  } else {
    const groupings = groupingsFor(items, base, arrange, input.offset);
    const fieldW = fieldX1 - fieldX;
    const choice = chooseFacet(groupings, fieldW, bandH);
    const grouping = groupings[choice.pick]!;
    pitch = choice.pitch; rows = choice.rows;
    const avail = Math.floor(fieldW / pitch);
    const kept = new Int32Array(grouping.bins.length);
    for (let i = 0; i < N; i++) if (isKept(i) && grouping.of[i]! >= 0) kept[grouping.of[i]!]!++;
    const binCols = grouping.bins.map((b) => Math.max(2, Math.ceil(b.count / rows)));
    widen(binCols, grouping.bins, avail, pitch);
    const binCol: number[] = [];
    let col = 0;
    bins = grouping.bins.map((b, index) => {
      const cols = binCols[index]!;
      binCol.push(col);
      const x = fieldX + col * pitch, w = cols * pitch;
      col += cols + 1;
      return { token: b.token, x, w, label: b.name, mark: b.mark, kept: kept[index]!, total: b.count, title: `${b.name} · ${kept[index]!} of ${b.count} kept` };
    });
    if (!reading) {
      const placed = new Int32Array(grouping.bins.length);
      for (let i = N - 1; i >= 0; i--) {
        if (!isKept(i) || grouping.of[i]! < 0) continue;
        const b = grouping.of[i]!, k = placed[b]!++;
        const c = binCol[b]! + Math.floor(k / rows), r = k % rows;
        t.x[i] = fieldX + c * pitch + pitch / 2;
        t.y[i] = floorY - r * pitch - pitch / 2;
        t.r[i] = beads ? Math.max(1, Math.min(BEADS[f.size[i]!]!, pitch - BEAD_GAP)) / 2 : sides[f.size[i]!]! / 2;
        t.a[i] = 1;
        t.f[i]! |= FIELD;
      }
    }
  }
  const fitted = fitLabels(bins, arrange, Math.max(1, pitch));
  // A label never runs past the table's edge.
  bins.forEach((b, i) => { b.label = clipLabel(b.x, fitted[i]!, fieldX, fieldX1); });
  t.pitch = pitch;

  // ---- The spine, when reading: the kept down the pan's left gutter ----------------------
  if (reading) {
    const top = HEAD + 16, bottom = tableH - 24;
    let k = 0;
    for (let i = 0; i < N; i++) {
      if (!isKept(i)) continue;
      t.x[i] = panX + 14;
      t.y[i] = keptN === 1 ? top : top + ((bottom - top) * k) / (keptN - 1);
      const open = items[i]!.id === input.openId;
      t.r[i] = open ? 3 : 1;
      t.a[i] = open ? 1 : 0.9;
      k++;
    }
    t.strandStart = new Int32Array(1);
    t.strand = new Int32Array(0);
  }

  // ---- The bays: held grains pile against their screen, banded by lab ----------------------
  // On the stage's floor, the same line as the heap's: each bay's pile under its nameplate, against its wire.
  pileBays(t, f, band, meshCount, input.drafting, input.committed,
    (b) => ({ x0: HOPPER + b * unit + 6, x1: HOPPER + b * unit + unit - SCREEN - 2, y0: BAY_TOP, y1: floorY - 1 }), BAY_PITCHES);
  if (arrange === 'plate' && plateY) {
    // On the plate a held grain keeps its cost's height in its bay, packed from its wire leftwards.
    const used = new Map<string, number>();
    for (let i = 0; i < N; i++) {
      if (isKept(i)) continue;
      const b = band[i]!, x1 = HOPPER + b * unit + unit - SCREEN - 2, x0 = HOPPER + b * unit + 6;
      const c = items[i]!, y = c.cost === null ? floorY - GUTTER / 2 : plateY(c.cost);
      const key = `${b}:${Math.round(y / 3)}`, k = used.get(key) ?? 0;
      used.set(key, k + 1);
      const per = Math.max(1, Math.floor((x1 - x0) / 3));
      t.x[i] = x1 - (k % per) * 3 - 1.5;
      t.y[i] = y;
    }
  }

  // ---- Screens, solids, glow, the hit grid ---------------------------------------------
  t.screens = [];
  const written = (input.stack ?? '') === '' ? [] : input.stack!.split('|');
  for (let m = 0; m < n; m++) {
    const spec = input.specs?.[m];
    const slot = m >= input.committed;
    // Keyed as the view keys its unit: without the sign, so a turned-over screen keeps its wire.
    const token = written[m] ?? `${m}`;
    const key = slot ? ' slot' : token.startsWith('-') ? token.slice(1) : token;
    let arriving = 0, pass = 0;
    for (let i = 0; i < N; i++) { if (band[i]! >= m) arriving++; if (band[i]! > m) pass++; }
    const share = arriving === 0 ? 1 : pass / arriving;
    t.screens.push({
      key, x: HOPPER + m * unit + (slot ? slotW : unit) - SCREEN, weave: weaveOf(spec), spacing: share > 0.5 ? 12 : share > 0.12 ? 6 : 3,
      negate: spec?.negate ?? false, draft: slot && input.drafting, empty: slot && !input.drafting,
    });
  }
  const solids: Solid[] = [];
  const big = tableH + 400;
  const trayWide = Math.min(460, panW - 340);
  // The stage's floor is the wall now: the list is below the stage and out of every flight.
  void trayWide;
  solids.push({ x0: 0, y0: floorY, x1: W, y1: big });
  t.solids = solids;
  t.hopperX = HOPPER / 2; t.hopperY = fieldY + bandH / 2;

  // The heaviest of the kept glow in dark mode.
  const priced: number[] = [];
  for (let i = 0; i < N; i++) if (isKept(i) && f.costRank[i]! > 0 && !reading) priced.push(i);
  priced.sort((a, b) => f.costRank[b]! - f.costRank[a]!);
  t.glow = Int32Array.from(priced.slice(0, Math.min(GLOW_MAX, Math.ceil(keptN * GLOW_SHARE))));

  // Hit-testing: every grain not under the list, a tray or the reader.
  const under = (i: number) => solids.some((s) => t.x[i]! > s.x0 && t.x[i]! < s.x1 && t.y[i]! > s.y0 && t.y[i]! < s.y1);
  t.grid = buildGrid(t.x, t.y, t.r, N, W, tableH, (i) => t.a[i]! > 0 && !under(i));
  const seq = keepTargets(t);
  return { geo, meshX, bins, decades, arrange, rows, pitch, drawn: N, seq, targets: t };
}

/** The heap: each unit in its column from the floor, a strand folding at FOLD. Writes kept grains and strands. */
function placeHeap(
  t: Targets, items: readonly Item[], f: Facts, base: Uint8Array, isKept: (i: number) => boolean, clock: Clock, band: number,
  pitches: readonly number[], sides: readonly number[], live: number,
): Heap {
  const heap = heapFor(items, f, base, clock, band, pitches);
  t.pitch = heap.pitch;
  if (!live) return heap;
  const { pitch: p, py, cols, unitStart, members, unitCol } = heap;
  const h = new Int32Array(cols + 64);
  const floorY = clock.y0 + band;
  const strandStart: number[] = [0], strand: number[] = [];
  const kept: number[] = [];
  for (let u = 0; u + 1 < unitStart.length; u++) {
    kept.length = 0;
    for (let j = unitStart[u]!; j < unitStart[u + 1]!; j++) if (isKept(members[j]!)) kept.push(members[j]!);
    if (kept.length === 0) continue;
    const col0 = unitCol[u]!;
    for (let k = 0; k < kept.length; k += FOLD) {
      const seg = Math.floor(k / FOLD), len = Math.min(FOLD, kept.length - k);
      const c = Math.min(h.length - 1, col0 + seg), base0 = h[c]!;
      for (let j = 0; j < len; j++) {
        // Up the first column, down the next: a strand folds.
        const slot = seg % 2 === 0 ? base0 + j : base0 + len - 1 - j;
        const i = kept[k + j]!;
        t.x[i] = clock.x0 + Math.min(c, cols - 1) * p + p / 2;
        t.y[i] = Math.max(clock.y0 + 1, floorY - slot * py - py / 2);
        // A stone never covers its neighbour in a dense heap (so the count stays legible and
        // dark mode's added light does not sum to white); in a sparse one it may by a pixel.
        const side = Math.min(sides[f.size[i]!]!, py < 3 ? Math.max(1, py) : py + 1);
        t.r[i] = side / 2;
        t.a[i] = 1;
        t.f[i]! |= FIELD;
      }
      h[c]! += len;
    }
    if (kept.length >= 2) {
      for (const i of kept) { t.strandOf[i] = strandStart.length - 1; strand.push(i); }
      strandStart.push(strand.length);
    }
  }
  t.strandStart = Int32Array.from(strandStart);
  t.strand = Int32Array.from(strand);
  return heap;
}

/**
 * The heap at a normal count: beads poured into mounds. Every bead is dropped at
 * its true time and comes to rest in a pocket (held from both sides, or on the
 * floor), choosing the pocket that is lowest for the least sideways travel: one
 * that is `d` px from its time must sit `REPOSE · d + CURVE · d²` lower than one
 * at its time, so a flank stands no steeper than its angle of repose, steepening
 * away from a rounded crest, and a busy hour is a mound, never a column. Sizes
 * and gaps differ (`GAP_JITTER`), so rows do not line up.
 *
 * First every single bead (and every swarm smaller than `BUNCH`), lab by lab,
 * commonest first (so it lies lowest), in a shuffled order (their ids hashed), so
 * the pour has no direction and a mound does not lean toward later. Then each
 * larger swarm, lab by lab, largest first, as a bunch (`pour`): built on level
 * ground with its parent at the foot, set down whole where it fits near the
 * parent's time, and poured there for real, so it is one rounded lump; everything
 * else keeps `SWARM_AIR` from it. Bunches go last so no single bead is poured into
 * the gap between two of them, and none is buried.
 *
 * One scale for all beads: the largest at which no bead would stand higher than
 * `CREST_AIR` under the band's top; at half scale a bead that would still stand
 * too high spreads sideways instead.
 */
function placeMounds(t: Targets, items: readonly Item[], f: Facts, isKept: (i: number) => boolean, clock: Clock, band: number): { pitch: number; rows: number } {
  const N = items.length, kept = new Uint8Array(N);
  for (let i = 0; i < N; i++) if (isKept(i)) kept[i] = 1;
  const { roots, start, members } = unitsOf(items, f, kept);
  const keys = shuffleKeys(items);
  const size = (u: number) => start[u + 1]! - start[u]!;
  const bunch = (u: number) => (size(u) >= BUNCH ? 1 : 0);
  const order = Array.from({ length: roots.length }, (_, u) => u).sort((a, b) =>
    bunch(a) - bunch(b) || f.labRank[roots[a]!]! - f.labRank[roots[b]!]! || bunch(b) * (size(b) - size(a))
    || keys[roots[a]!]! - keys[roots[b]!]! || roots[b]! - roots[a]!);
  const seq = new Int32Array(members.length), unitAt = new Int32Array(order.length + 1);
  let m = 0;
  order.forEach((u, k) => { unitAt[k] = m; for (let j = start[u]!; j < start[u + 1]!; j++) seq[m++] = members[j]!; });
  unitAt[order.length] = m;
  const fieldW = clock.x1 - clock.x0, span = clock.t1 - clock.t0 || 1;
  const timeX = new Float32Array(m);
  for (let k = 0; k < m; k++) { const at = items[seq[k]!]!.at; timeX[k] = clamp(0, ((at > 0 ? at : clock.t0) - clock.t0) / span, 1) * fieldW; }
  const ceiling = band - CREST_AIR;
  let scale = 1, poured = pour(seq, unitAt, f, keys, timeX, fieldW, ceiling, scale);
  for (let tries = 0; poured.wanted > ceiling && scale > BEAD_MIN_SCALE; tries++) {
    // Heights shrink about as the scale (a little faster): the first guess is bold, then smaller steps.
    scale = Math.max(BEAD_MIN_SCALE, scale * Math.min(0.95, (ceiling / poured.wanted) ** (tries === 0 ? 0.8 : 0.5)));
    poured = pour(seq, unitAt, f, keys, timeX, fieldW, ceiling, scale);
  }
  const floorY = clock.y0 + band;
  for (let k = 0; k < m; k++) {
    const i = seq[k]!;
    t.x[i] = clock.x0 + poured.x[k]!;
    t.y[i] = floorY - poured.h[k]!;
    t.r[i] = (BEADS[f.size[i]!]! * scale) / 2;
    t.a[i] = 1;
    t.f[i]! |= FIELD;
  }
  // A swarm's thread, root first and then its children in spawn order: drawn only in flight (a
  // beaded string that stretches between time and the bunch) or lit (in short hops, by the draw).
  const strandStart: number[] = [0], strand: number[] = [];
  for (let u = 0; u < roots.length; u++) {
    if (size(u) < 2) continue;
    for (let j = start[u]!; j < start[u + 1]!; j++) { t.strandOf[members[j]!] = strandStart.length - 1; strand.push(members[j]!); }
    strandStart.push(strand.length);
  }
  t.strandStart = Int32Array.from(strandStart);
  t.strand = Int32Array.from(strand);
  const p = BEADS[3] * scale + BEAD_GAP;
  t.pitch = p;
  return { pitch: p, rows: Math.max(1, Math.floor(band / p)) };
}

/** The pour's resolution (px): a bead rests on a cell. */
const CELL = 1;
const shuffled = new WeakMap<readonly Item[], Uint32Array>();
/** Per conversation, its id hashed (FNV-1a): the single beads' pouring order, the same on every reload. */
function shuffleKeys(items: readonly Item[]): Uint32Array {
  let keys = shuffled.get(items);
  if (keys) return keys;
  keys = new Uint32Array(items.length);
  for (let i = 0; i < items.length; i++) {
    const id = items[i]!.id;
    let h = 2166136261;
    for (let k = 0; k < id.length; k++) { h ^= id.charCodeAt(k); h = Math.imul(h, 16777619); }
    keys[i] = h >>> 0;
  }
  shuffled.set(items, keys);
  return keys;
}

/**
 * Pour `seq` (units at `unitAt`, in order) at one scale. The ground is kept as
 * the height a bead's centre would rest at in each cell, one profile per size
 * class and per view: as a single bead sees it, and as a swarm's bead sees it
 * (everything else, with air round it); the swarm being poured has its own. Answers
 * each bead's centre (x from the field's left, height above the floor) and the
 * highest any bead wanted to stand.
 */
function pour(
  seq: Int32Array, unitAt: Int32Array, f: Facts, keys: Uint32Array, timeX: Float32Array, fieldW: number, ceiling: number, scale: number,
): { x: Float32Array; h: Float32Array; wanted: number } {
  const last = scale <= BEAD_MIN_SCALE;
  const cells = Math.max(3, Math.ceil(fieldW / CELL) + 1);
  // Per size class: the radius a bead keeps clear (half the gap included; a diamond's tips reach
  // 1.2 r as drawn, but against a neighbour in a pocket about 1.05 r, so round and diamond share
  // it), and how high its top stands over its centre (by shape: size class * 2 + diamond).
  const bulkOf = new Float32Array(4), topOf = new Float32Array(8);
  for (let s = 0; s < 4; s++) {
    const r = (BEADS[s]! * scale) / 2;
    bulkOf[s] = r * 1.06 + BEAD_GAP / 2;
    topOf[2 * s] = r; topOf[2 * s + 1] = r * 1.2;
  }
  const sizeOf = (i: number) => f.size[i]!;
  const topAt = (i: number) => topOf[2 * f.size[i]! + (f.flags[i]! & DIAMOND ? 1 : 0)]!;
  // A landed bead keeps a little more or less room than its class's, by its own hash: equal beads do not settle into rows.
  const bulkAt = (i: number) => bulkOf[sizeOf(i)]! + (((keys[i]! >>> 8) & 0xff) / 255 - 0.5) * GAP_JITTER;
  // The ground, per size class: the height a bead's centre would rest at in each cell.
  const single = new Float32Array(4 * cells), swarm = new Float32Array(4 * cells);
  for (let s = 0; s < 4; s++) { single.fill(bulkOf[s]!, s * cells, (s + 1) * cells); swarm.fill(bulkOf[s]!, s * cells, (s + 1) * cells); }
  const X = new Float32Array(seq.length), H = new Float32Array(seq.length);
  const air = SWARM_AIR * Math.max(0.6, scale);
  let wanted = 0;
  /** Raise every class's resting heights in `view` round a bead at cell cx, height h, bulk R (plus `pad`). */
  const stamp = (view: Float32Array, cx: number, h: number, R: number, pad: number) => {
    for (let s = 0; s < 4; s++) {
      const D = R + pad + bulkOf[s]!, K = Math.floor(D / CELL), base = s * cells;
      for (let u = -K; u <= K; u++) {
        const j = cx + u;
        if (j < 0 || j >= cells) continue;
        const v = h + Math.sqrt(Math.max(0, D * D - u * CELL * u * CELL));
        if (v > view[base + j]!) view[base + j] = v;
      }
    }
  };
  const rest = new Float32Array(cells), clings = new Uint8Array(cells);
  // The swarm being built, as each class would rest on it (0 where it would not touch it).
  const own = new Float32Array(4 * cells);
  /** Resting heights over cells k0..k1 for class row `base` of `view` (and the swarm being built, for a child). */
  const fill = (k0: number, k1: number, base: number, view: Float32Array, child: boolean) => {
    for (let k = k0; k <= k1; k++) {
      const v = view[base + k]!;
      if (!child) { rest[k] = v; continue; }
      const o = own[base + k]!;
      clings[k] = o >= v - 0.75 ? 1 : 0;
      rest[k] = o > v ? o : v;
    }
  };
  let dropH = 0;
  /**
   * Where bead i dropped at x0 comes to rest (its cell; its centre's height in dropH): the
   * pocket that costs least, a pocket's cost its height plus `slope · d + CURVE · d²` for
   * its distance d from x0. A swarm's child rests only where it touches its swarm
   * (`clings`), so a bunch grows as one lump, not a coat.
   */
  const drop = (i: number, x0: number, slope: number, view: Float32Array, child: boolean, least = 0): number => {
    const s = sizeOf(i), R = bulkOf[s]!, top = topAt(i), base = s * cells;
    const lo = Math.ceil(R / CELL), hi = cells - 1 - lo;
    dropH = R;
    if (lo > hi) return Math.floor(cells / 2);
    const x0c = clamp(lo, Math.round(x0 / CELL), hi);
    let ca = x0c, cb = x0c - 1, sa = x0c, sb = x0c - 1, reach = 24;
    let fit = -1, fitCost = Infinity, free = -1, freeCost = Infinity, loose = -1, looseCost = Infinity;
    for (;;) {
      const a0 = Math.max(lo, x0c - reach), b0 = Math.min(hi, x0c + reach);
      const ea = Math.max(lo, a0 - 1), eb = Math.min(hi, b0 + 1);
      fill(ea, ca - 1, base, view, child);
      fill(Math.max(cb + 1, ea), eb, base, view, child);
      ca = Math.min(ca, ea); cb = Math.max(cb, eb);
      for (let k = a0; k <= b0; k++) {
        if (k === sa && sb >= sa) { k = sb; continue; }
        // Only a pocket holds a bead: nothing lower beside it.
        const h = rest[k]!;
        if ((k > lo && rest[k - 1]! < h) || (k < hi && rest[k + 1]! < h)) continue;
        const d = Math.abs(k - x0c) * CELL, cost = h + slope * d + CURVE * d * d;
        if (cost < looseCost) { looseCost = cost; loose = k; }
        if (child && (!clings[k] || h < least)) continue;
        if (cost < freeCost) { freeCost = cost; free = k; }
        if (h + top <= ceiling && cost < fitCost) { fitCost = cost; fit = k; }
      }
      sa = a0; sb = b0;
      // Nothing farther out can cost less than resting on the floor that far away.
      const d = reach * CELL;
      if ((a0 === lo && b0 === hi) || fitCost <= R + slope * d + CURVE * d * d) break;
      reach *= 2;
    }
    if (free < 0) { free = loose; freeCost = looseCost; }
    if (free < 0) return x0c;
    if (freeCost < fitCost) wanted = Math.max(wanted, rest[free]! + top);
    const k = fit >= 0 ? fit : free;
    dropH = rest[k]!;
    return k;
  };
  // A swarm is built on level ground first (its parent at the foot, its children clinging onto
  // it), set down whole where it fits near the parent's time, and then poured there for real.
  const flat = new Float32Array(4 * cells);
  for (let s = 0; s < 4; s++) flat.fill(bulkOf[s]!, s * cells, (s + 1) * cells);
  const mid = Math.floor(cells / 2);
  let dxOf = new Int32Array(0), hOf = new Float32Array(0);
  /** Clear the swarm being built from `own`, over cells a..b and the reach of a bead beyond. */
  const forget = (a: number, b: number) => {
    const pad = 2 * Math.ceil((bulkOf[3]! + GAP_JITTER) / CELL) + 2;
    for (let s = 0; s < 4; s++) own.fill(0, s * cells + Math.max(0, a - pad), s * cells + Math.min(cells, b + pad + 1));
  };
  const setDown = (from: number, to: number) => {
    const n = to - from;
    if (dxOf.length < n) { dxOf = new Int32Array(n); hOf = new Float32Array(n); }
    // Children are dropped round the parent on a bell (a golden-ratio sequence through a logistic
    // quantile), not at one point: a pile poured at one point is a cone, a bell's is a dome.
    let pitch = 0;
    for (let j = from; j < to; j++) pitch += 2 * bulkOf[sizeOf(seq[j]!)]!;
    const spread = DOME * Math.sqrt(n) * (pitch / n);
    let left = 0, right = 0, top = 0;
    for (let q = 0; q < n; q++) {
      const i = seq[from + q]!, p = Math.min(0.98, Math.max(0.02, (0.5 + q * 0.6180339887) % 1));
      const k = q === 0 ? mid : drop(i, mid * CELL + spread * 0.5513 * Math.log(p / (1 - p)), REPOSE_SWARM, flat, true);
      const h = q === 0 ? bulkOf[sizeOf(i)]! : dropH;
      dxOf[q] = k - mid; hOf[q] = h;
      stamp(own, k, h, bulkAt(i), 0);
      const K = Math.ceil(bulkOf[sizeOf(i)]! / CELL);
      left = Math.max(left, K - dxOf[q]!); right = Math.max(right, K + dxOf[q]!); top = Math.max(top, h + topAt(i));
    }
    forget(mid - left, mid + right);
    // Whole: the origin (the parent's cell) that costs least, resting on the highest point under any
    // bead; its cost counts how far its foot would hang over the ground, so it chooses ground it fits.
    const lo = left, hi = cells - 1 - right;
    const x0c = clamp(lo, Math.round(timeX[from]! / CELL), Math.max(lo, hi));
    let feet = 0;
    for (let q = 0; q < n; q++) if (hOf[q]! < bulkOf[sizeOf(seq[from + q]!)]! + 0.5) feet++;
    let hang = 0;
    const liftAt = (k: number) => {
      let z = 0, under = 0;
      for (let q = 0; q < n; q++) {
        const s = sizeOf(seq[from + q]!), v = swarm[s * cells + k + dxOf[q]!]! - hOf[q]!;
        if (v > z) z = v;
        if (hOf[q]! < bulkOf[s]! + 0.5) under += v;
      }
      hang = z - under / Math.max(1, feet);
      return z;
    };
    let best = -1, bestCost = Infinity, bestZ = 0, loose = x0c, looseCost = Infinity, reach = 24, done = x0c, doneHi = x0c - 1;
    for (;;) {
      const a0 = Math.max(lo, x0c - reach), b0 = Math.min(hi, x0c + reach);
      for (let k = a0; k <= b0; k++) {
        if (k >= done && k <= doneHi) continue;
        const z = liftAt(k), d = Math.abs(k - x0c) * CELL, cost = z + HANG * hang + REPOSE_BUNCH * d;
        if (cost < looseCost) { looseCost = cost; loose = k; }
        if (z + top <= ceiling && cost < bestCost) { bestCost = cost; best = k; bestZ = z; }
      }
      done = a0; doneHi = b0;
      const d = reach * CELL;
      if ((a0 === lo && b0 === hi) || Math.min(looseCost, bestCost) <= REPOSE_BUNCH * d) break;
      reach *= 2;
    }
    // There it is poured for real: the parent first, each child aimed at its place in the bunch.
    const was = wanted;
    const crest = conform(from, n, loose);
    if (crest > ceiling) {
      // Too high where it lands: at the least scale it is set down whole where it fits, else the pour shrinks.
      if (last && best >= 0) { wanted = was; placeWhole(from, n, best, bestZ); }
      else wanted = Math.max(wanted, crest);
    }
  };
  /**
   * Pour a built swarm there: its parent into the pocket nearest cell k0, then its children
   * aimed at their places in the bunch round it, clinging, none resting lower than the
   * parent's foot. Answers its crest.
   */
  const conform = (from: number, n: number, k0: number): number => {
    let crest = 0, a = cells, b = 0, foot = 0, at = k0;
    for (let q = 0; q < n; q++) {
      const j = from + q, i = seq[j]!;
      const k = q === 0 ? drop(i, k0 * CELL, REPOSE, swarm, false) : drop(i, (at + dxOf[q]!) * CELL, REPOSE_SWARM, swarm, true, foot + bulkOf[sizeOf(i)]! - 0.5);
      const h = dropH;
      if (q === 0) { at = k; foot = h - bulkOf[sizeOf(i)]!; }
      X[j] = k * CELL; H[j] = h;
      stamp(own, k, h, bulkAt(i), 0);
      crest = Math.max(crest, h + topAt(i)); a = Math.min(a, k); b = Math.max(b, k);
    }
    forget(a, b);
    return crest;
  };
  /** Set a built swarm down whole with its parent at cell k0, lifted z0 (where it fits under the band's top). */
  const placeWhole = (from: number, n: number, k0: number, z0: number) => {
    for (let q = 0; q < n; q++) { X[from + q] = (k0 + dxOf[q]!) * CELL; H[from + q] = hOf[q]! + z0; }
  };
  for (let u = 0; u + 1 < unitAt.length; u++) {
    const from = unitAt[u]!, to = unitAt[u + 1]!;
    if (to - from === 1) {
      const i = seq[from]!;
      const k = drop(i, timeX[from]!, REPOSE, single, false), h = dropH;
      X[from] = k * CELL; H[from] = h;
      stamp(single, k, h, bulkAt(i), 0);
      stamp(swarm, k, h, bulkAt(i), air);
      continue;
    }
    setDown(from, to);
    for (let j = from; j < to; j++) {
      const k = Math.round(X[j]! / CELL), R = bulkAt(seq[j]!);
      stamp(single, k, H[j]!, R, air);
      stamp(swarm, k, H[j]!, R, air);
    }
  }
  return { x: X, h: H, wanted };
}

/** The plate: each kept grain at its start time and its cost; trails to its end; a comb per swarm. */
function placePlate(
  t: Targets, items: readonly Item[], f: Facts, isKept: (i: number) => boolean, clock: Clock,
  yOf: (cost: number) => number, gutterY: number, sides: readonly number[], keptN: number, beads = false,
): void {
  const N = items.length;
  const span = clock.t1 - clock.t0 || 1, w = clock.x1 - clock.x0;
  const xOf = (ms: number) => clock.x0 + ((ms - clock.t0) / span) * w;
  let dearest = 0;
  for (let i = 0; i < N; i++) if (isKept(i) && (items[i]!.cost ?? 0) > dearest) dearest = items[i]!.cost!;
  const minLen = keptN > MANY ? TRAIL_MIN_MANY : TRAIL_MIN;
  const ink = keptN > MANY ? 0.8 : 1;
  const trails: number[] = [];
  const tethers: number[] = [];
  for (let i = 0; i < N; i++) {
    if (!isKept(i)) continue;
    const c = items[i]!;
    const x = xOf(c.at > 0 ? c.at : clock.t0);
    t.x[i] = x;
    t.y[i] = c.cost === null ? gutterY : yOf(c.cost);
    t.r[i] = (beads ? BEADS[f.size[i]!]! : sides[f.size[i]!]!) / 2;
    // Nothing is jittered, so coincident marks multiply: the more kept, the lighter each mark's ink.
    t.a[i] = ink;
    t.f[i]! |= FIELD;
    // A session that ran past RESUMED_MS was resumed: a short tail, not a line across the plate.
    const resumed = beads && c.ended - c.at > RESUMED_MS;
    const end = resumed ? Math.min(clock.x1, x + TAIL) : Math.min(clock.x1, xOf(Math.max(c.at, c.ended)));
    if (c.cost !== null && end - x >= minLen) trails.push(i);
    const p = f.parentOf[i]!;
    // Combs at rest only when there are too many to hover one by one; at a normal count the hovered or selected swarm's.
    if (p >= 0 && isKept(p) && keptN <= MANY && !beads) tethers.push(p, i);
  }
  trails.sort((a, b) => (items[b]!.cost ?? 0) - (items[a]!.cost ?? 0));
  for (const i of trails.slice(0, TRAILS_MAX)) {
    const c = items[i]!;
    const resumed = beads && c.ended - c.at > RESUMED_MS;
    t.trail[i] = resumed ? Math.min(clock.x1, t.x[i]! + TAIL) : Math.min(clock.x1, xOf(Math.max(c.at, c.ended)));
    const share = Math.sqrt((c.cost ?? 0) / (dearest || 1));
    t.trailW[i] = share > 0.55 ? 2 : share > 0.2 ? 1 : 0;
  }
  t.tethers = Int32Array.from(tethers);
  // Each swarm's thread, root first and then its children by start: never drawn at rest on the
  // plate (the comb is), but in flight a swarm is a beaded string with one streak, its root's.
  const kept = new Uint8Array(N);
  for (let i = 0; i < N; i++) if (isKept(i)) kept[i] = 1;
  const { start, members } = unitsOf(items, f, kept);
  const strandStart: number[] = [0], strand: number[] = [];
  for (let u = 0; u + 1 < start.length; u++) {
    if (start[u + 1]! - start[u]! < 2) continue;
    for (let j = start[u]!; j < start[u + 1]!; j++) { t.strandOf[members[j]!] = strandStart.length - 1; strand.push(members[j]!); }
    strandStart.push(strand.length);
  }
  t.strandStart = Int32Array.from(strandStart);
  t.strand = Int32Array.from(strand);
}

/** Held grains: each bay's pile, from the floor up and from its screen leftwards, banded by lab. */
function pileBays(
  t: Targets, f: Facts, band: readonly number[], meshCount: number, drafting: boolean, committed: number,
  area: (bay: number) => { x0: number; x1: number; y0: number; y1: number }, pitches: readonly number[],
): void {
  const N = band.length;
  const count = new Int32Array(meshCount + 1);
  for (let i = 0; i < N; i++) if (band[i]! < meshCount) count[band[i]!]!++;
  // Counting sort by bay, then lab (commonest lowest), corpus order within.
  const LABS = 4;
  const startOf = new Int32Array((meshCount + 1) * LABS + 1);
  for (let i = 0; i < N; i++) if (band[i]! < meshCount) startOf[band[i]! * LABS + f.labRank[i]! + 1]!++;
  for (let k = 0; k < startOf.length - 1; k++) startOf[k + 1]! += startOf[k]!;
  const fill = startOf.slice(), order = new Int32Array(startOf[startOf.length - 1]!);
  for (let i = 0; i < N; i++) if (band[i]! < meshCount) order[fill[band[i]! * LABS + f.labRank[i]!]!++] = i;
  for (let b = 0; b < meshCount; b++) {
    const total = count[b]!;
    if (total === 0) continue;
    const a = area(b), w = a.x1 - a.x0, h = a.y1 - a.y0;
    let p = pitches[pitches.length - 1]!, py = p, perRow = Math.max(1, Math.floor(w / p));
    for (const q of pitches) {
      const cols = Math.max(1, Math.floor(w / q));
      if (Math.ceil(total / cols) * q <= h) { p = q; py = q; perRow = cols; break; }
      if (q === pitches[pitches.length - 1]) { p = q; perRow = cols; py = h / Math.ceil(total / cols); }
    }
    const draftBay = drafting && b === committed;
    let k = 0;
    for (let j = startOf[b * LABS]!; j < startOf[(b + 1) * LABS]!; j++, k++) {
      const i = order[j]!;
      const row = Math.floor(k / perRow), col = k % perRow;
      t.x[i] = a.x1 - col * p - p / 2;
      t.y[i] = Math.max(a.y0, a.y1 - row * py - py / 2);
      t.r[i] = Math.max(0.5, Math.min(p / 2, ((t.kept > MANY ? SIDES_MANY : SIDES)[f.size[i]!]! * HELD_SIZE) / 2));
      t.a[i] = draftBay ? DRAFT_ALPHA : HELD_ALPHA;
    }
  }
}
