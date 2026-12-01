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
import { DIAMOND, DRAFT, ERRORED, FIELD, HELD, HOLLOW, JEWEL, MARK_NAMED, MARK_SPAN, MARK_YEAR, MERGED, WEAVE, blankTargets, keepTargets, type Bay, type Clock, type Screen, type Sky, type Solid, type Strata, type Targets } from './field/store';
import { crestAt, extentAt, skyOf, smooth } from './field/strata';
import { minorFor, ticksOf } from './field/clock';
import { oreIndex } from './field/palette';
import { massOf } from './field/sim';
import { MONO_EM } from './type';

type Sieve = Result<'sift'>;
export type Geo = Sieve['geo'];
export type Bin = Sieve['bins'][number];
export type Decade = Sieve['decades'][number];

/** The bar above the table; below 900 px it is two rows (the mark, the faces and the count; then the well). */
export const BAR = 52;
export const BAR_NARROW = 94;
/** Below this the table is a strip. */
export const WIDE = 900;
export const HOPPER = 56;
/** The hopper's count as its key shows it (parts.contract `grouped`: plain under 10,000 and from 1,000,000). */
const hopperFigure = (n: number): string => (n < 10_000 || n >= 1_000_000 ? `${n}` : n.toLocaleString('en-US'));
/** The hopper's key (ruling K1): its count in Martian Mono 12 (0.65 em a figure, whole px) with 3 px of air inside each
 *  1.5 px border, never under 44; app.contract `hopperKeyW` is the same rule, so it holds 21,094 and 1,000,000 whole. */
export function hopperKeyW(total: number): number {
  return Math.max(44, Math.ceil(hopperFigure(total).length * 0.65 * 12) + 9);
}
/** The hopper's column: `HOPPER`, or its key with 6 px a side once the key outgrows that. */
export function hopperOf(total: number): number {
  return Math.max(HOPPER, hopperKeyW(total) + 12);
}
export const UNIT_MIN = 72;
/** The widest a bay stands. A nameplate is the unit less 19 (its insets), its border and padding take 13 more: at 124 it has 92 px, the 13 stamped letters of `not used tool` (91) whole. */
export const UNIT_MAX = 124;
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
/** The dense horizon fills this share of the band; the rest is headroom for its jewels. */
export const HORIZON_FILL = 0.7;
/** The dense pan's jewels: this share of the kept, within these bounds; its kernel (px). */
export const JEWEL_SHARE = 0.006, JEWELS_MIN = 60, JEWELS_MAX = 120, HORIZON_SIGMA = 5;
/** The dense pan's jewels against a normal count's beads; a smoothed horizon is raised to its line by at most this. */
export const JEWEL_SCALE = 0.82, HORIZON_LIFT = 3;
/** A dense pan's jewel floats JEWEL_CLEAR px over the crest under it, lifted up to JEWEL_LIFT more by cost rank (A7). */
export const JEWEL_CLEAR = 3, JEWEL_LIFT = 16;
/** A bay holding more than this is sediment; this many or fewer are beads. */
export const BAY_BEADS = 35;
/** A sediment bay's crest jewels: this share of its catch, within these bounds. */
export const BAY_JEWEL_SHARE = 0.03, BAY_JEWELS_MIN = 8, BAY_JEWELS_MAX = 12;
/** A readout's height; the room a mound leaves above it for the readout and its jewels. */
export const READ_H = 14, MOUND_ROOM = 34;
/**
 * A bay's height is monotone in what it holds (A2): a bead pile stands at most TALUS_FILL of the
 * bay's maximum (its beads shrink, to TALUS_MIN_SCALE, before it would stand higher), and a mound
 * never lower than that. A mound's lab layers waver at most DRAPE_WAVER before normalising (±8% after).
 */
export const TALUS_FILL = 0.55, TALUS_MIN_SCALE = 0.35, DRAPE_WAVER = 0.035;
/** On the plate a drift jewel whose seat at its cost height is taken slides along the outline at most this far (px, A4). */
export const PLATE_SLIDE = 14;
/** The new-strata zone: at least this far right of the last compartment (px), and its label's token (not a mesh: A10). */
export const FRESH_GAP = 18, FRESH_TOKEN = '+new';
/** A bay's beads and jewels against the pan's (smaller: the bay is narrow); a held bead's alpha. */
export const BAY_BEAD_SCALE = 0.78, BAY_JEWEL_SCALE = 0.72, BEAD_HELD_ALPHA = 0.85;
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
  /** Per item held by a mesh: the next mesh that would hold it were that one lifted (the mesh count: none, the pan). */
  route?: readonly number[];
  /** Per committed mesh: how far its bay's readout runs (px, figure and lab marks; lib/sift.ts sets it), so the plate's beads keep clear of all of it. */
  readW?: readonly number[];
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
  /** Per mesh (committed, then the draft): its readout's top, in table px. */
  readY: number[];
}

// ---- Horizontal -----------------------------------------------------------------

export function unitWidth(width: number, committed: number, hopper = HOPPER): number {
  return clamp(UNIT_MIN, Math.floor((0.4 * width - hopper) / (committed + 1)), UNIT_MAX);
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
  /** The ore of each lab rank (rank 0 the commonest). */
  rankOre: Uint8Array;
  costRank: Float32Array;
  at: Float64Array;
  tokens: Float64Array;
  /** Cost, NaN when unpriced. */
  cost: Float32Array;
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
  const rankOre = new Uint8Array(Math.max(1, rankOf.size));
  for (const [c, r] of rankOf) rankOre[r] = c;
  f = {
    ids, mass, colour, size, flags, parentOf, children, labRank, rankOre, costRank, at: Float64Array.from(items, (c) => c.at),
    tokens: Float64Array.from(items, (c) => c.tokens), cost: Float32Array.from(items, (c) => (c.cost === null ? NaN : c.cost)),
  };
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

/** A stratum's name is set in `Meta` (Martian Mono 10 px, untracked): this wide a letter (lib/type.ts). */
export const LABEL_CHAR = MONO_EM * 10;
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
  // A label that names a year goes first (A6); then the months.
  const yearOf = (text: string) => /'\d\d$/.test(text);
  for (const i of order) if (yearOf(bins[i]!.label)) place(i, bins[i]!.label);
  for (const i of order) if (out[i] === '' && lettered(bins[i]!.label)) place(i, bins[i]!.label);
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

/**
 * A compartment arrangement: the finest grouping with the largest pitch that fits the band, in the
 * field's width less `reserve(pitch)` (the new-strata zone's, when held grains would open one).
 */
function chooseFacet(groupings: readonly Grouping[], fieldW: number, band: number, reserve: (p: number) => number = () => 0): { pick: number; pitch: number; rows: number } {
  for (let g = 0; g < groupings.length; g++) {
    const counts = groupings[g]!.bins.map((b) => b.count);
    for (const p of PITCHES) {
      const rows = Math.max(1, Math.floor(band / p)), avail = Math.floor((fieldW - reserve(p)) / p);
      if (columnsAt(counts, 2, rows) <= avail) return { pick: g, pitch: p, rows };
    }
  }
  const last = groupings.length - 1, p = PITCHES[PITCHES.length - 1]!;
  return { pick: last, pitch: p, rows: Math.max(1, Math.floor(band / p)) };
}

/**
 * The new-strata zone at a pitch: its gap from the last compartment (A10) and its own width, room
 * for its label `new` and two columns of the pile a lifted mesh would start there (R2).
 */
export const freshGap = (pitch: number) => Math.max(3 * pitch, FRESH_GAP);
export const freshWidth = (pitch: number) => Math.ceil(Math.max(2 * pitch, 3 * LABEL_CHAR + LABEL_GAP) / pitch) * pitch;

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
  // A clock that crosses a year names it (A6): the first label of each year carries it (`Jan '26`, `1 Jun '25`).
  if (unit !== 'year' && unit !== 'quarter') {
    const yearAt = (i: number) => new Date(spans[i]!.start).getUTCFullYear();
    const years = [...new Set(spans.map((_, i) => yearAt(i)))];
    // On the year's first label that says a month, else its first label.
    if (years.length > 1) for (const year of years) {
      const of = bins.map((_, i) => i).filter((i) => yearAt(i) === year && bins[i]!.label !== '');
      const at = of.find((i) => /[a-z]/i.test(bins[i]!.label)) ?? of[0];
      if (at !== undefined) bins[at]!.label = `${bins[at]!.label} '${String(year).slice(2)}`;
    }
  }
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
    // A place or a claim on the atlas is a meaning's, as `~` is.
    case 'near': case 'atlas': return WEAVE.near;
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
  const W = input.width, wide = W >= WIDE, tableH = input.height - (wide ? BAR : BAR_NARROW);
  const reading = input.openId !== '';
  const arrange = normaliseArrange(input.arrange);
  const n = input.committed + 1;
  const meshCount = input.committed + (input.drafting ? 1 : 0);
  // Every standing mesh and a draft has a bay; with no draft the slot is a slim wire. The hopper is as wide as its
  // key's count needs (`hopperOf`).
  const HOPPER = hopperOf(input.items.length);
  const unit = unitWidth(W, Math.max(0, meshCount - 1), HOPPER);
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
  t.ids = f.ids; t.at = f.at; t.mass = f.mass; t.parentOf = f.parentOf; t.cost = f.cost; t.size = f.size;
  if (input.route) for (let i = 0; i < N; i++) { const r = input.route[i] ?? meshCount; t.route[i] = r >= meshCount || band[i]! >= meshCount ? -1 : r; }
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
    // Dense, the strip is the same horizon as the stage's, its jewels a little smaller.
    const dense = baseN > NORMAL;
    const heap = placeHeap(t, items, f, base, isKept, clock, dense ? Math.floor((floorY - 4) * HORIZON_FILL) : floorY - 4, STRIP_PITCHES, keptN > MANY ? SIDES_MANY : SIDES, 1, floorY);
    if (dense) horizonOf(t, f, isKept, clock, heap, floorY, 4, JEWEL_SCALE * 0.75);
    for (let i = 0; i < N; i++) {
      if (isKept(i)) continue;
      t.x[i] = Math.min(sw - 8, STRIP_CHIP_X + band[i]! * STRIP_CHIP_W);
      t.y[i] = -STRIP_CHIP_UP;
      t.r[i] = 1;
      t.a[i] = 0;
    }
    t.clock = clock; t.fieldY = 4; t.fieldH = floorY - 4; t.hopperX = 0; t.hopperY = sh / 2;
    t.screens = [];
    t.grid = buildGrid(t.x, t.y, t.r, N, sw, sh, (i) => t.a[i]! > 0 && !(t.f[i]! & MERGED));
    const seq = keepTargets(t);
    return { geo, meshX, bins, decades: [], arrange, rows: 0, pitch: t.pitch, drawn: N, seq, targets: t, readY: [] };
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
      // Dense (Note 4): the heap fills 70% of the band and is drawn as a horizon; its jewels float in the rest.
      const heap = placeHeap(t, items, f, base, isKept, clock, Math.floor(bandH * HORIZON_FILL), PITCHES, sides, reading ? 0 : 1, floorY);
      pitch = heap.pitch; rows = Math.round(bandH / heap.py);
      if (!reading) horizonOf(t, f, isKept, clock, heap, floorY, fieldY, JEWEL_SCALE);
    } else {
      const scale = scaleMemo.get(items) ?? scaleOf(items);
      scaleMemo.set(items, scale);
      const top = fieldY + 6, bottom = floorY - GUTTER - 4;
      const yOf = (cost: number) => bottom - ((Math.log10(Math.max(0.01, cost)) - scale.lo) / (scale.hi - scale.lo)) * (bottom - top);
      plateY = yOf;
      // Each decade's y, once: its label stands on it and the still layer draws its dashed line along it.
      const ys: number[] = [];
      for (let e = scale.lo; e <= scale.hi; e++) ys.push(Math.round(yOf(10 ** e)));
      decades = ys.map((y, k) => ({ token: decadeToken(scale.lo + k), y, label: decadeLabel(scale.lo + k) }));
      // The labels are 9 px Martian Mono, right-aligned 4 px in from the viewport's edge (never touching it, however
      // long the figure: `$10k`, `$100k`); the longest, counted whole, sets where the dashes end (3 px short of it).
      const labelW = Math.ceil(Math.max(...decades.map((d) => d.label.length)) * MONO_EM * 9);
      t.plate = { top, bottom, lo: scale.lo, hi: scale.hi, gutter: floorY - GUTTER / 2, decades: ys, labelX: W - 4 - labelW };
      // The unpriced gutter's label (A5): unknown cost is `–`, never "under a cent". No token: not a mesh.
      decades.push({ token: '', y: Math.round(floorY - GUTTER / 2), label: '–' });
      if (!reading) placePlate(t, items, f, isKept, clock, yOf, floorY - GUTTER / 2, sides, keptN, beads);
      pitch = 0; rows = 0;
    }
  } else {
    const groupings = groupingsFor(items, base, arrange, input.offset);
    const fieldW = fieldX1 - fieldX;
    const keyOf = arrange === 'ws' ? (c: Item) => c.name : arrange === 'via' ? (c: Item) => c.harness : (c: Item) => c.vendor;
    const present = new Set<string>();
    for (let i = 0; i < N; i++) if (base[i]) present.add(keyOf(items[i]!));
    // A held grain whose value the pan has none of would open a compartment there were its mesh
    // lifted: the new-strata zone's room (its gap, its pile, its label) is then kept at layout time,
    // the compartments compressed for it, so it is never laid over the last of them (R2).
    let opens = false;
    for (let i = 0; i < N && !opens; i++) if (band[i]! < meshCount && !present.has(keyOf(items[i]!))) opens = true;
    const reserve = (p: number) => (opens && !reading ? freshGap(p) + freshWidth(p) : 0);
    const choice = chooseFacet(groupings, fieldW, bandH, reserve);
    const grouping = groupings[choice.pick]!;
    pitch = choice.pitch; rows = choice.rows;
    const avail = Math.floor((fieldW - reserve(pitch)) / pitch);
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
    // Where a held grain would land were its mesh lifted: its own compartment, the `other`
    // that took its value, or a new-strata zone right of the last one (Note 8).
    t.boxes = Float32Array.from(bins.flatMap((b) => [b.x, b.w]));
    t.boxFill = Int32Array.from(kept);
    t.rows = rows;
    const last = bins[bins.length - 1];
    // The new-strata zone stands a clear gutter right of the last compartment (A10), in the room kept for it.
    t.freshX = Math.min(opens ? fieldX1 - freshWidth(pitch) : fieldX1 - 24, last ? last.x + last.w + freshGap(pitch) : fieldX);
    t.freshW = opens ? freshWidth(pitch) : 0;
    const prefix = `${arrange}:`;
    const named = new Map<string, number>();
    grouping.bins.forEach((b, k) => { if (b.token.startsWith(prefix)) named.set(b.token.slice(prefix.length), k); });
    const otherAt = grouping.bins.findIndex((b) => b.token === '');
    for (let i = 0; i < N; i++) {
      if (grouping.of[i]! >= 0) { t.facet[i] = grouping.of[i]!; continue; }
      const key = keyOf(items[i]!), at = named.get(key);
      t.facet[i] = at !== undefined ? at : otherAt >= 0 && present.has(key) ? otherAt : -1;
    }
    if (!reading) {
      // At a normal count the beads lie in offset rows (A10): each row shifted a quarter pitch the other
      // way from the one below, so they nest a little lower than a square grid. Dense, the grid stands.
      const py = beads ? pitch * 0.9 : pitch;
      const placed = new Int32Array(grouping.bins.length);
      for (let i = N - 1; i >= 0; i--) {
        if (!isKept(i) || grouping.of[i]! < 0) continue;
        const b = grouping.of[i]!, k = placed[b]!++;
        const c = binCol[b]! + Math.floor(k / rows), r = k % rows;
        t.x[i] = fieldX + c * pitch + pitch / 2 + (beads ? (r % 2 === 0 ? -pitch / 4 : pitch / 4) : 0);
        t.y[i] = floorY - r * py - pitch / 2;
        t.r[i] = beads ? Math.max(1, Math.min(BEADS[f.size[i]!]!, pitch - BEAD_GAP)) / 2 : sides[f.size[i]!]! / 2;
        t.a[i] = 1;
        t.f[i]! |= FIELD;
      }
    }
    // The new-strata zone's quiet label (A10), while a bay holds grains that would start a stratum there.
    let fresh = 0;
    for (let i = 0; i < N; i++) if (band[i]! < meshCount && t.facet[i] === -1) fresh++;
    if (fresh > 0 && !reading) bins.push({ token: FRESH_TOKEN, x: t.freshX, w: t.freshW, label: 'new', mark: '', kept: 0, total: fresh, title: `new: ${fresh} held would start a stratum here` });
  }
  const fitted = fitLabels(bins, arrange, Math.max(1, pitch));
  // A label never runs past the table's edge.
  bins.forEach((b, i) => { b.label = clipLabel(b.x, fitted[i]!, fieldX, fieldX1); });
  // The ruler's graduations (lib/field/draw.ts, drawRuler): each period's start on the clock, longer where
  // it is named, longest where a year begins (its token's year differs from the period before it).
  if (arrange === 'when' || arrange === 'plate') {
    const time = bins.map((b, i) => [b, i] as const).filter(([b]) => b.token !== FRESH_TOKEN);
    const yearOf = (k: number) => bins[k]!.token.slice(3, 7);
    const shown = time.filter(([b]) => b.x > clock.x0 + 0.5);
    clock.marks = Float32Array.from(shown.map(([b]) => b.x));
    clock.markKind = Uint8Array.from(shown.map(([b, i]) => (i > 0 && yearOf(i) !== yearOf(i - 1) ? MARK_YEAR : b.label !== '' ? MARK_NAMED : MARK_SPAN)));
    // Each name the ruler shows (the first period's too, though it has no graduation), counted as the view sets it.
    clock.names = Float32Array.from(time.filter(([b]) => b.label !== '').flatMap(([b]) => [b.x, b.label.length * LABEL_CHAR]));
  }
  // The new-strata zone's label gives way to the last compartment's name (at the field's edge they can meet).
  const freshAt = bins.findIndex((b) => b.token === FRESH_TOKEN);
  if (freshAt > 0) {
    const prev = bins[freshAt - 1]!;
    if (bins[freshAt]!.x < prev.x + prev.label.length * LABEL_CHAR + (prev.mark === '' ? 0 : MARK_W) + LABEL_GAP) bins[freshAt]!.label = '';
  }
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

  // ---- The bays: each catch piled against its screen, beads or sediment (Note 7) ----------------
  // On the stage's floor, the same line as the heap's: each bay's pile under its nameplate, against its wire.
  const written0 = (input.stack ?? '') === '' ? [] : input.stack!.split('|');
  const unsign = (k: string) => (k.startsWith('-') ? k.slice(1) : k);
  const bayKey = (b: number) => `bay:${unsign(b < input.committed ? (written0[b] ?? `${b}`) : (input.draft ?? ''))}`;
  const readY = pileBays(t, f, band, meshCount, input.drafting, input.committed,
    (b) => ({ x0: HOPPER + b * unit + 6, x1: HOPPER + b * unit + unit - SCREEN - 2, y0: BAY_TOP, y1: floorY - 1, key: bayKey(b), readW: b < input.committed ? input.readW?.[b] : undefined }),
    arrange === 'plate' && plateY ? { yOf: (i) => (Number.isNaN(f.cost[i]!) ? floorY - GUTTER / 2 : plateY!(f.cost[i]!)), top: fieldY + 6, gutterY: floorY - GUTTER / 2 } : null);
  // The pan's surface, where a lifted bay's grains would land.
  if (!t.sky && !reading) t.sky = skyFromGrains(t, fieldX - PAD, fieldX1 + PAD, floorY, (i) => isKept(i) && (t.f[i]! & FIELD) !== 0);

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

  // The heaviest of the kept glow in dark mode (dense, the jewels: horizonOf chose them).
  if (!t.horizon) {
    const priced: number[] = [];
    for (let i = 0; i < N; i++) if (isKept(i) && f.costRank[i]! > 0 && !reading) priced.push(i);
    priced.sort((a, b) => f.costRank[b]! - f.costRank[a]!);
    t.glow = Int32Array.from(priced.slice(0, Math.min(GLOW_MAX, Math.ceil(keptN * GLOW_SHARE))));
  }

  // Hit-testing: every grain not under the list, a tray or the reader.
  const under = (i: number) => solids.some((s) => t.x[i]! > s.x0 && t.x[i]! < s.x1 && t.y[i]! > s.y0 && t.y[i]! < s.y1);
  // The floor is a wall: a grain whose rest overlapped it would be held off its rest by the contact and
  // never sleep (the field would never come to rest). Every rest above the floor clears it.
  for (let i = 0; i < N; i++) if (t.y[i]! < floorY && t.y[i]! + t.r[i]! > floorY) t.y[i] = floorY - t.r[i]! - 0.01;
  // A merged grain is part of a body of strata at rest: never picked there.
  t.grid = buildGrid(t.x, t.y, t.r, N, W, tableH, (i) => t.a[i]! > 0 && !(t.f[i]! & MERGED) && !under(i));
  const seq = keepTargets(t);
  return { geo, meshX, bins, decades, arrange, rows, pitch, drawn: N, seq, targets: t, readY };
}

/** The heap: each unit in its column from the floor, a strand folding at FOLD. Writes kept grains and strands. */
function placeHeap(
  t: Targets, items: readonly Item[], f: Facts, base: Uint8Array, isKept: (i: number) => boolean, clock: Clock, band: number,
  pitches: readonly number[], sides: readonly number[], live: number, floorAt?: number,
): Heap {
  const heap = heapFor(items, f, base, clock, band, pitches);
  t.pitch = heap.pitch;
  if (!live) return heap;
  const { pitch: p, py, cols, unitStart, members, unitCol } = heap;
  const h = new Int32Array(cols + 64);
  const floorY = floorAt ?? clock.y0 + band;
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
  // Which class rows a view still needs: after the last unit that reads a row, raising it changes nothing.
  // `single` is read by single beads (their class); `swarm` by every bead of a swarm (dropped, or under it as it is set down).
  const units = unitAt.length - 1;
  const lastSingle = new Int32Array(4).fill(-1), lastSwarm = new Int32Array(4).fill(-1);
  for (let u = 0; u < units; u++) {
    const from = unitAt[u]!, to = unitAt[u + 1]!;
    if (to - from === 1) lastSingle[sizeOf(seq[from]!)] = u;
    else for (let j = from; j < to; j++) lastSwarm[sizeOf(seq[j]!)] = u;
  }
  /** The rows (a bit a class) a view is still read in after unit u. */
  const rowsAfter = (last: Int32Array, u: number) => (last[0]! > u ? 1 : 0) | (last[1]! > u ? 2 : 0) | (last[2]! > u ? 4 : 0) | (last[3]! > u ? 8 : 0);
  // The swarm being built, as each class would rest on it (0 where it would not touch it), and the cells it covers.
  const own = new Float32Array(4 * cells);
  let ownLo = cells, ownHi = -1;
  /**
   * Raise the class rows `rows` of `view` round a bead at cell cx, height h, bulk R (plus `pad`):
   * each cell to `h + √(D² − u²)` at u cells from cx (D = R + pad + the class's bulk), never lower.
   */
  const stamp = (view: Float32Array, cx: number, h: number, R: number, pad: number, rows = 15) => {
    for (let s = 0; s < 4; s++) {
      if (!(rows & (1 << s))) continue;
      const D = R + pad + bulkOf[s]!, K = Math.floor(D / CELL), base = s * cells, DD = D * D;
      if (view === own) { if (cx - K < ownLo) ownLo = Math.max(0, cx - K); if (cx + K > ownHi) ownHi = Math.min(cells - 1, cx + K); }
      // Symmetric about cx: one root for u and -u (CELL is 1, so u·CELL·u·CELL is u·u, never over D², since u ≤ ⌊D⌋).
      // To the right, cx + u for u in aLo..aHi; to the left, cx − u for u in bLo..bHi: only cells on the field.
      const aLo = Math.max(0, -cx), aHi = Math.min(K, cells - 1 - cx), bLo = Math.max(1, cx - (cells - 1)), bHi = Math.min(K, cx);
      for (let u = Math.min(aLo, bLo), end = Math.max(aHi, bHi); u <= end; u++) {
        const v = h + Math.sqrt(DD - u * u);
        if (u >= aLo && u <= aHi) { const p = base + cx + u; if (v > view[p]!) view[p] = v; }
        if (u >= bLo && u <= bHi) { const p = base + cx - u; if (v > view[p]!) view[p] = v; }
      }
    }
  };
  /** The height bead class row `base` would rest at in cell k: on `view`, or on the swarm being built when it stands higher. */
  const restOf = (view: Float32Array, base: number, k: number, child: boolean) => {
    const v = view[base + k]!;
    if (!child) return v;
    const o = own[base + k]!;
    return o > v ? o : v;
  };
  let dropH = 0;
  /**
   * Where bead i dropped at x0 comes to rest (its cell; its centre's height in dropH): the
   * pocket that costs least, a pocket's cost its height plus `slope · d + CURVE · d²` for
   * its distance d from x0. A swarm's child rests only where it touches its swarm
   * (clings: its swarm stands there within 0.75 px of the ground), so a bunch grows as one
   * lump, not a coat.
   *
   * Searched outward from x0, one distance at a time: nothing at distance d can cost less
   * than resting on the floor there (R + slope · d + CURVE · d²), so the search stops when
   * that passes the best fit. Equal costs go to the nearer of the windows of 24, 48, 96 …
   * cells round x0, then to the left (the order the pocket search has always kept).
   */
  const drop = (i: number, x0: number, slope: number, view: Float32Array, child: boolean, least = 0): number => {
    const s = sizeOf(i), R = bulkOf[s]!, top = topAt(i), base = s * cells;
    const lo = Math.ceil(R / CELL), hi = cells - 1 - lo;
    dropH = R;
    if (lo > hi) return Math.floor(cells / 2);
    const x0c = clamp(lo, Math.round(x0 / CELL), hi);
    let fit = -1, fitCost = Infinity, fitJ = 0, free = -1, freeCost = Infinity, freeJ = 0, loose = -1, looseCost = Infinity, looseJ = 0;
    let touch = -1, touchCost = Infinity, touchJ = 0, touchFit = -1, touchFitCost = Infinity, touchFitJ = 0;
    // A child clings only where its swarm is (own is 0 elsewhere, and the ground is never under 0.75).
    const c0 = child ? ownLo : lo, c1 = child ? ownHi : hi;
    // Two walkers, out to the left (kl = x0c − d) and to the right (kr = x0c + d), each carrying the
    // resting height of its cell (Lh, Rh) and of the cell inside it (Lin, Rin).
    let Lh = restOf(view, base, x0c, child), Lin = x0c < hi ? restOf(view, base, x0c + 1, child) : 0;
    let Rin = Lh, Rh = Lin;
    const span = Math.max(x0c - lo, hi - x0c);
    for (let d = 0, j = 0, jr = 24; d <= span; d++) {
      if (d > jr) { j++; jr *= 2; }
      const sd = slope * d, cd = CURVE * d * d;
      const floor = R + sd + cd;
      if (floor > fitCost) break;
      // Past the swarm's cells only `loose` can still change.
      if (floor > looseCost && x0c - d < c0 && x0c + d > c1) break;
      const kl = x0c - d;
      if (kl >= lo) {
        const out = kl > lo ? restOf(view, base, kl - 1, child) : 0, h = Lh;
        if (child && own[base + kl]! >= view[base + kl]! - 0.75 && !(h < least)) {
          const cost = h + sd + cd;
          if (cost < touchCost || (cost === touchCost && j === touchJ)) { touchCost = cost; touch = kl; touchJ = j; }
          if (h + top <= ceiling && (cost < touchFitCost || (cost === touchFitCost && j === touchFitJ))) { touchFitCost = cost; touchFit = kl; touchFitJ = j; }
        }
        // Only a pocket holds a bead: nothing lower beside it.
        if (!((kl > lo && out < h) || (kl < hi && Lin < h))) {
          // Of two equals in one window, the left was always found first.
          const cost = h + sd + cd;
          if (cost < looseCost || (cost === looseCost && j === looseJ)) { looseCost = cost; loose = kl; looseJ = j; }
          if (!child || (own[base + kl]! >= view[base + kl]! - 0.75 && !(h < least))) {
            if (cost < freeCost || (cost === freeCost && j === freeJ)) { freeCost = cost; free = kl; freeJ = j; }
            if (h + top <= ceiling && (cost < fitCost || (cost === fitCost && j === fitJ))) { fitCost = cost; fit = kl; fitJ = j; }
          }
        }
        Lin = h; Lh = out;
      }
      const kr = x0c + d;
      if (d > 0 && kr <= hi) {
        const out = kr < hi ? restOf(view, base, kr + 1, child) : 0, h = Rh;
        if (child && own[base + kr]! >= view[base + kr]! - 0.75 && !(h < least)) {
          const cost = h + sd + cd;
          if (cost < touchCost) { touchCost = cost; touch = kr; touchJ = j; }
          if (h + top <= ceiling && cost < touchFitCost) { touchFitCost = cost; touchFit = kr; touchFitJ = j; }
        }
        if (!((kr > lo && Rin < h) || (kr < hi && out < h))) {
          const cost = h + sd + cd;
          if (cost < looseCost) { looseCost = cost; loose = kr; looseJ = j; }
          if (!child || (own[base + kr]! >= view[base + kr]! - 0.75 && !(h < least))) {
            if (cost < freeCost) { freeCost = cost; free = kr; freeJ = j; }
            if (h + top <= ceiling && cost < fitCost) { fitCost = cost; fit = kr; fitJ = j; }
          }
        }
        Rin = h; Rh = out;
      }
    }
    // A child with no pocket on its swarm (beside a lone parent on level ground there is none, only the
    // floor clear of it) rests where it touches its swarm, on its flank, before anywhere else (A9).
    if (free < 0 && touch >= 0) {
      free = touch; freeCost = touchCost;
      if (touchFit >= 0) { fit = touchFit; fitCost = touchFitCost; }
    }
    if (free < 0) { free = loose; freeCost = looseCost; }
    if (free < 0) return x0c;
    if (freeCost < fitCost) wanted = Math.max(wanted, restOf(view, base, free, child) + top);
    const k = fit >= 0 ? fit : free;
    dropH = restOf(view, base, k, child);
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
    const c0 = Math.max(0, a - pad), c1 = Math.min(cells, b + pad + 1);
    for (let s = 0; s < 4; s++) own.fill(0, s * cells + c0, s * cells + c1);
    if (c0 <= ownLo && c1 - 1 >= ownHi) { ownLo = cells; ownHi = -1; }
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
    /** The lift at origin k, or -1 as soon as it passes `cut` (then that origin cannot win). */
    const liftAt = (k: number, cut: number) => {
      let z = 0, under = 0;
      for (let q = 0; q < n; q++) {
        const s = sizeOf(seq[from + q]!), v = swarm[s * cells + k + dxOf[q]!]! - hOf[q]!;
        if (v > z) { z = v; if (z > cut) return -1; }
        if (hOf[q]! < bulkOf[s]! + 0.5) under += v;
      }
      hang = z - under / Math.max(1, feet);
      return z;
    };
    // Searched outward from x0c, a distance at a time, in the windows of 24, 48, 96 … cells the search has
    // always kept (equal costs to the nearer window, then the left). A cost is never under its lift plus
    // REPOSE_BUNCH · d (hang is never negative), so what cannot pass the best so far is not lifted whole.
    const EPS = 1e-6;
    let best = -1, bestCost = Infinity, bestZ = 0, bestJ = 0, loose = x0c, looseCost = Infinity, looseJ = 0;
    const span = hi >= lo ? Math.max(x0c - lo, hi - x0c) : -1;
    for (let d = 0, j = 0, jr = 24; d <= span; d++) {
      if (d > jr) {
        // A window is enough when its cheapest costs no more than its reach.
        if (Math.min(looseCost, bestCost) <= REPOSE_BUNCH * (jr * CELL)) break;
        j++; jr *= 2;
      }
      const near = REPOSE_BUNCH * d - EPS;
      if (near > bestCost) break;
      for (let side = 0; side < 2; side++) {
        if (side === 1 && d === 0) break;
        const k = side === 0 ? x0c - d : x0c + d;
        if (k < lo || k > hi) continue;
        const z = liftAt(k, Math.min(bestCost - near, Math.max(looseCost - near, ceiling - top + EPS)));
        if (z < 0) continue;
        const cost = z + HANG * hang + REPOSE_BUNCH * d, tie = side === 0;
        if (cost < looseCost || (tie && cost === looseCost && j === looseJ)) { looseCost = cost; loose = k; looseJ = j; }
        if (z + top <= ceiling && (cost < bestCost || (tie && cost === bestCost && j === bestJ))) { bestCost = cost; best = k; bestZ = z; bestJ = j; }
      }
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
  for (let u = 0; u < units; u++) {
    const from = unitAt[u]!, to = unitAt[u + 1]!;
    const singleRows = rowsAfter(lastSingle, u), swarmRows = rowsAfter(lastSwarm, u);
    if (to - from === 1) {
      const i = seq[from]!;
      const k = drop(i, timeX[from]!, REPOSE, single, false), h = dropH;
      X[from] = k * CELL; H[from] = h;
      if (singleRows) stamp(single, k, h, bulkAt(i), 0, singleRows);
      if (swarmRows) stamp(swarm, k, h, bulkAt(i), air, swarmRows);
      continue;
    }
    setDown(from, to);
    for (let j = from; j < to; j++) {
      const k = Math.round(X[j]! / CELL), R = bulkAt(seq[j]!);
      if (singleRows) stamp(single, k, H[j]!, R, air, singleRows);
      if (swarmRows) stamp(swarm, k, H[j]!, R, air, swarmRows);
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

// ---- Strata: the dense horizon, a bay's sediment, the plate's drift ----------------------------

const fract = (v: number) => v - Math.floor(v);
/** A deterministic number in [0, 1) per grain and salt: no clock, no Math.random. */
export const hash01 = (i: number, salt: number) => fract(Math.sin((i + 1) * 12.9898 + salt * 78.233) * 43758.5453);
const hashKey = (k: string) => { let h = 7; for (let q = 0; q < k.length; q++) h = (h * 31 + k.charCodeAt(q)) | 0; return (h >>> 0) / 4294967296; };

/** The `k` costliest of `list`: the priced by cost, then the unpriced by tokens; the dearest first. */
export function costliest(list: readonly number[], cost: Float32Array, tokens: Float64Array, k: number): number[] {
  if (k <= 0) return [];
  return [...list].sort((a, b) => {
    const pa = Number.isNaN(cost[a]!) ? 0 : 1, pb = Number.isNaN(cost[b]!) ? 0 : 1;
    if (pa !== pb) return pb - pa;
    if (pa === 1 && cost[a] !== cost[b]) return cost[b]! - cost[a]!;
    return tokens[b]! - tokens[a]! || a - b;
  }).slice(0, k);
}

/** How many jewels a dense pan of `kept` carries. */
export const jewelCount = (kept: number) => Math.min(kept, clamp(JEWELS_MIN, Math.round(kept * JEWEL_SHARE), JEWELS_MAX));
/** How many crest jewels a sediment bay of `held` carries (at most). */
export const bayJewelCount = (held: number) => Math.min(held, clamp(BAY_JEWELS_MIN, Math.round(held * BAY_JEWEL_SHARE), BAY_JEWELS_MAX));

interface Placed { x: number; y: number; r: number }
const clear = (placed: readonly Placed[], x: number, y: number, r: number, gap: number) => {
  for (const p of placed) {
    const dx = p.x - x, d = p.r + r + gap;
    if (dx > d || dx < -d) continue;
    const dy = p.y - y;
    if (dx * dx + dy * dy < d * d) return false;
  }
  return true;
};

/**
 * The dense pan at rest (Note 4): a horizon of stacked lab strata over the heap's
 * own columns, so it and the real grains agree, with the costliest of the kept
 * floating above it as jewels. Every other kept grain is MERGED: it keeps a rest
 * point in its time column inside its lab's layer, and is drawn only in flight.
 */
function horizonOf(t: Targets, f: Facts, isKept: (i: number) => boolean, clock: Clock, heap: Heap, floorY: number, topY: number, beadScale: number): void {
  const N = t.n, p = heap.pitch, py = heap.py, cols = heap.cols, L = f.rankOre.length;
  const kept: number[] = [];
  for (let i = 0; i < N; i++) if (isKept(i) && t.f[i]! & FIELD) kept.push(i);
  const jewels = costliest(kept, f.cost, f.tokens, jewelCount(kept.length));
  const isJewel = new Uint8Array(N);
  for (const i of jewels) isJewel[i] = 1;
  const pad = Math.ceil((3 * HORIZON_SIGMA) / p) + 1, n = cols + 2 * pad;
  const count = new Float32Array(L * n), col = new Int32Array(N);
  for (const i of kept) {
    if (isJewel[i]) continue;
    const c = clamp(0, Math.floor((t.x[i]! - clock.x0) / p), cols - 1) + pad;
    col[i] = c;
    count[f.labRank[i]! * n + c]!++;
  }
  // Cumulative by layer, then smoothed: a kernel over the columns, so it reads as terrain and keeps its valleys.
  // The kernel is normalised over the span the kept grains cover (the oldest to the newest), so a steady
  // rate stands as high at "now" as in the middle; past the newest it is cut, not tapered into the empty.
  let tlo = Infinity, thi = -Infinity;
  for (const i of kept) { const at = f.at[i]!; if (at > 0) { if (at < tlo) tlo = at; if (at > thi) thi = at; } }
  // In columns, as the heap binned them (`heapOf`: cols across the clock).
  const uAt = (ms: number) => ((ms - clock.t0) / (clock.t1 - clock.t0 || 1)) * cols;
  const ulo = tlo === Infinity ? 0 : uAt(tlo), uhi = tlo === Infinity ? cols : uAt(thi);
  const cover = new Float32Array(n);
  for (let k = pad; k < pad + cols; k++) {
    const a = k - pad, b = a + 1;
    if (b <= ulo || a > uhi) continue;
    // A column the span only partly covers weighs as much as it covers (never under a quarter: it holds a grain).
    cover[k] = clamp(0.25, Math.min(b, uhi) - Math.max(a, ulo), 1);
  }
  // A column the heap folded a grain into is in the domain, wherever its time is.
  for (let k = pad; k < pad + cols; k++) if (cover[k] === 0) for (let l = 0; l < L; l++) if (count[l * n + k]! > 0) { cover[k] = 1; break; }
  const tops = new Float32Array(L * n), run = new Float32Array(n);
  for (let l = 0; l < L; l++) {
    for (let k = 0; k < n; k++) run[k]! += count[l * n + k]! * py;
    tops.set(smooth(run, HORIZON_SIGMA / p, cover), l * n);
  }
  // Smoothing lowers the peaks: the horizon is raised (never more than HORIZON_LIFT times) until its
  // highest crest meets the line the heap was fitted to, so it fills its 70% and the jewels keep the rest.
  let peak = 0;
  for (let k = 0; k < n; k++) peak = Math.max(peak, tops[(L - 1) * n + k]!);
  const lift = peak > 0 ? Math.min(HORIZON_LIFT, (floorY - topY) * HORIZON_FILL / peak) : 1;
  if (lift > 1) for (let q = 0; q < tops.length; q++) tops[q]! *= lift;
  const body: Strata = { key: 'pan', side: 0, base: floorY, s0: clock.x0 + p / 2 - pad * p, ds: p, n, layers: L, ore: f.rankOre.slice(), tops, alpha: 1, bay: -1, ground: 0 };
  // Each merged grain rests inside its own layer in its column, spread through the layer's thickness there.
  const seen = new Int32Array(L * n);
  for (const i of kept) {
    if (isJewel[i]) continue;
    const l = f.labRank[i]!, k = col[i]!, cnt = count[l * n + k]!, j = seen[l * n + k]!++;
    const lo = l > 0 ? tops[(l - 1) * n + k]! : 0, hi = tops[l * n + k]!;
    t.y[i] = floorY - (lo + ((j + 0.5) / Math.max(1, cnt)) * Math.max(0, hi - lo));
    t.f[i]! |= MERGED;
  }
  // The jewels (A7): motes just above the ridge, following it. Each wants to float a small clearance over
  // the crest under it at its true time, lifted a little more the dearer it is (by rank among the jewels,
  // the whole lift within JEWEL_LIFT), then is relaxed into the nearest free place: up or down, or up to
  // 12 px sideways, never into the crest or above the field.
  const span = clock.t1 - clock.t0 || 1, J = jewels.length;
  const liftMax = Math.min(JEWEL_LIFT, (floorY - topY) * 0.12);
  const placed: Placed[] = [];
  /** The highest crest under a jewel's footprint. */
  const crestUnder = (X: number, r: number) => { let m = 0; for (let x = X - r; x <= X + r + 1e-6; x += Math.max(0.5, r / 3)) m = Math.max(m, crestAt(body, x)); return m; };
  const blocked: [number, number][] = [];
  // Rank: how many jewels are cheaper (the dearest first; ties share a rank; the unpriced below the priced, by tokens).
  const below = new Int32Array(J);
  for (let q = J - 2; q >= 0; q--) {
    const a = jewels[q]!, b = jewels[q + 1]!;
    const tie = Number.isNaN(f.cost[a]!) ? Number.isNaN(f.cost[b]!) && f.tokens[a] === f.tokens[b] : f.cost[a] === f.cost[b];
    below[q] = tie ? below[q + 1]! : J - 1 - q;
  }
  jewels.forEach((i, q) => {
    const r = (BEADS[f.size[i]!]! * beadScale) / 2;
    const at = f.at[i]! > 0 ? f.at[i]! : clock.t0;
    const x = clock.x0 + ((at - clock.t0) / span) * (clock.x1 - clock.x0);
    const lift = J > 1 ? (liftMax * below[q]!) / (J - 1) : liftMax;
    let best: [number, number] | null = null, bestCost = Infinity;
    for (let dx = 0; dx <= 24; dx++) {
      const X = x + (dx % 2 === 0 ? dx / 2 : -(dx + 1) / 2), side = Math.abs(X - x) * 1.5;
      if (side >= bestCost || X < clock.x0 - 4 || X > clock.x1 + 4) continue;
      const lo = topY + r, hi = floorY - crestUnder(X, r) - r - 1;
      if (hi < lo) continue;
      const want = clamp(lo, hi - JEWEL_CLEAR - lift, hi);
      // The heights the placed jewels block at X, then the free height nearest the wanted one.
      blocked.length = 0;
      for (const p of placed) {
        const d = p.r + r + 1, ex = p.x - X;
        if (ex >= d || ex <= -d) continue;
        const h = Math.sqrt(d * d - ex * ex);
        blocked.push([p.y - h, p.y + h]);
      }
      const free = (Y: number) => Y >= lo - 1e-6 && Y <= hi + 1e-6 && blocked.every(([a, b]) => Y <= a || Y >= b);
      let Y = free(want) ? want : NaN;
      if (Number.isNaN(Y)) {
        let near = Infinity;
        for (const [a, b] of blocked) for (const c of [a - 1e-3, b + 1e-3]) if (Math.abs(c - want) < near && free(c)) { near = Math.abs(c - want); Y = c; }
      }
      if (Number.isNaN(Y)) continue;
      const cost = Math.abs(Y - want) + side;
      if (cost < bestCost) { bestCost = cost; best = [X, Y]; }
    }
    const [X, Y] = best ?? [x, topY + r];
    placed.push({ x: X, y: Y, r });
    t.x[i] = X; t.y[i] = Y; t.r[i] = r; t.a[i] = 1;
    t.f[i] = (t.f[i]! & ~MERGED) | JEWEL | FIELD;
  });
  // Threads would run through grains that are not drawn: the dense pan has none at rest.
  t.strandStart = new Int32Array(1); t.strand = new Int32Array(0); t.strandOf.fill(-1);
  t.strata.push(body);
  t.horizon = true;
  t.sky = skyOf(body, clock.x0 - PAD, clock.x1 + PAD);
  t.glow = Int32Array.from(jewels.slice(0, GLOW_MAX));
}

/** A sky from the tops of resting grains (the beads' mounds, the compartments). */
function skyFromGrains(t: Targets, x0: number, x1: number, floorY: number, admit: (i: number) => boolean): Sky {
  const top = new Float32Array(Math.max(1, Math.ceil(x1 - x0) + 1)).fill(floorY);
  for (let i = 0; i < t.n; i++) {
    if (!admit(i)) continue;
    const r = t.r[i]!, a = Math.max(0, Math.floor(t.x[i]! - r - x0)), b = Math.min(top.length - 1, Math.ceil(t.x[i]! + r - x0));
    for (let k = a; k <= b; k++) top[k] = Math.min(top[k]!, t.y[i]! - r);
  }
  return { x0, top };
}

/** The readout's top above a pile: over its first `span` px from the bay's left, clear of the crest and its jewels. */
function readAbove(sky: Sky, x0: number, span: number, y0: number, y1: number): number {
  let top = y1;
  for (let x = x0; x <= x0 + span; x++) { const k = Math.round(x - sky.x0); if (k >= 0 && k < sky.top.length) top = Math.min(top, sky.top[k]!); }
  return Math.round(clamp(y0 + 2, top - 5 - READ_H, y1 - READ_H - 2));
}

interface BayArea { x0: number; x1: number; y0: number; y1: number; key: string; readW?: number }
interface BayGrains { alpha: number; beadAlpha: number; heldAlpha: number }

/** The tallest a bay's bead pile may stand: TALUS_FILL of the bay's maximum (A2). A mound never stands lower. */
const talusCap = (a: BayArea) => TALUS_FILL * Math.max(1, a.y1 - a.y0 - MOUND_ROOM);

/** Per grain, its id hashed (FNV-1a), as the pour wants it for its gap jitter. */
function bayKeys(f: Facts, list: readonly number[]): Uint32Array {
  const keys = new Uint32Array(f.ids.length);
  for (const i of list) {
    const id = f.ids[i]!;
    let h = 2166136261;
    for (let k = 0; k < id.length; k++) { h ^= id.charCodeAt(k); h = Math.imul(h, 16777619); }
    keys[i] = h >>> 0;
  }
  return keys;
}

/**
 * A small catch (A2): a talus poured against the wire with the mounds' own packer
 * (`pour`), the dearest first so they lie at the foot against the screen. Every bead
 * is dropped at the wire and rolls to the cheapest pocket, so the pile leans on the
 * wire at its angle of repose in offset rows and grows with the count. Full size
 * (BAY_BEAD_SCALE) while the pile stands under `talusCap`; past that the beads shrink.
 */
function beadPile(t: Targets, f: Facts, list: readonly number[], a: BayArea, g: BayGrains): Sky {
  const fieldW = Math.max(4, Math.floor(a.x1 - a.x0)), ceiling = talusCap(a);
  const seq = Int32Array.from(costliest(list, f.cost, f.tokens, list.length));
  const unitAt = Int32Array.from({ length: seq.length + 1 }, (_, k) => k);
  const timeX = new Float32Array(seq.length).fill(fieldW);
  const keys = bayKeys(f, list);
  // Under the cap a bead that would stand too high rolls sideways (the pour's own rule); only when one
  // still stands above it do the beads shrink.
  const topOf = (p: { h: Float32Array }, s: number) => {
    let m = 0;
    for (let k = 0; k < seq.length; k++) m = Math.max(m, p.h[k]! + (BEADS[f.size[seq[k]!]!]! * s) / 2 * (f.flags[seq[k]!]! & DIAMOND ? 1.2 : 1));
    return m;
  };
  let scale = BAY_BEAD_SCALE, poured = pour(seq, unitAt, f, keys, timeX, fieldW, ceiling, scale), top = topOf(poured, scale);
  for (let tries = 0; top > ceiling && scale > TALUS_MIN_SCALE && tries < 12; tries++) {
    scale = Math.max(TALUS_MIN_SCALE, scale * Math.min(0.95, Math.sqrt(ceiling / top)));
    poured = pour(seq, unitAt, f, keys, timeX, fieldW, ceiling, scale);
    top = topOf(poured, scale);
  }
  for (let k = 0; k < seq.length; k++) {
    const i = seq[k]!;
    t.x[i] = a.x0 + poured.x[k]!;
    t.y[i] = a.y1 - poured.h[k]!;
    t.r[i] = (BEADS[f.size[i]!]! * scale) / 2;
    t.a[i] = g.beadAlpha;
    t.f[i]! |= JEWEL;
  }
  const mine = new Set(list);
  return skyFromGrains(t, a.x0, a.x1, a.y1, (i) => mine.has(i));
}

/**
 * Per layer and sample, each layer's thickness wavers a little along the dune, like
 * sediment (A3): exact at the wire (v = 0), never more than ±8% of its share elsewhere
 * (an amplitude of 3.5% before the layers are normalised to fill the crest).
 */
function drape(cnt: Float32Array, held: number, v: number, seed: number, out: Float32Array): void {
  let sum = 0;
  const fade = Math.min(1, v / 0.15);
  for (let l = 0; l < cnt.length; l++) {
    const ph = seed * 6.283 + l * 1.7;
    const noise = 0.6 * Math.sin(6.283 * (1.3 * v) + ph) + 0.4 * Math.sin(6.283 * (2.9 * v) + ph * 2.3);
    out[l] = cnt[l]! === 0 ? 0 : (cnt[l]! / held) * (1 + DRAPE_WAVER * fade * noise);
    sum += out[l]!;
  }
  for (let l = 0; l < cnt.length; l++) out[l] = sum > 0 ? out[l]! / sum : 0;
}

/**
 * The drift's profile at v (0 at the wire, 1 at the toe), as a share of its height (A3):
 * a concave toe meeting the floor tangentially, a convex shoulder that keeps rising, gently,
 * to a rounded crest `vc` back from the wire (it falls away from the crest as the square of
 * the distance, so there is no plateau), and a short slip face falling `drop` (a share of
 * the height) to the wire.
 */
function driftProfile(v: number, vc: number, drop: number): number {
  if (v >= 1) return 0;
  if (v < vc) return 1 - drop * Math.pow(1 - v / vc, 1.5);
  const u = (1 - v) / (1 - vc), w = 1 - (1 - u) * (1 - u);
  return Math.pow(w, 1.5);
}

/** A sediment bay's height (A2): from the tallest bead pile at 36 held up to its maximum at everything, on a log of the count. */
export function moundHeight(held: number, total: number, cap: number, hmax: number): number {
  const lo = BAY_BEADS, g = total <= lo + 1 ? 1 : clamp(0, Math.log(held / lo) / Math.log(total / lo), 1);
  return Math.max(cap, cap + (hmax - cap) * g);
}

/**
 * A large catch (Note 7): a silky sediment drift the bay's full width, its crest a
 * few px back from the wire over a short slip face, rounded, falling away upstream
 * over a shoulder to a concave toe (`driftProfile`). Its height (`moundHeight`) is never
 * lower than the tallest bead pile and grows with what it holds. Stacked by lab, the
 * commonest lowest, the layers draping with the dune and thinning toward its toe.
 * Its 8 to 12 costliest rest along the crest as jewels; the rest are MERGED inside
 * their own layer.
 */
function mound(t: Targets, f: Facts, list: readonly number[], a: BayArea, g: BayGrains, total: number, b: number): { body: Strata; sky: Sky; jewels: number } {
  const L = f.rankOre.length, w = a.x1 - a.x0, held = list.length;
  const hmax = Math.max(1, a.y1 - a.y0 - MOUND_ROOM);
  const H = moundHeight(held, total, talusCap(a), hmax);
  // The full bay wide, so its area goes as its height; the crest a few px back from the wire, then the slip face.
  const len = w;
  const n = Math.max(3, Math.round(len) + 1), ds = len / (n - 1), s0 = a.x1 - len;
  const back = clamp(3, len * 0.05, 6), vc = back / len, drop = Math.min(0.15, (0.67 * back) / Math.max(1, H));
  const cnt = new Float32Array(L);
  for (const i of list) cnt[f.labRank[i]!]!++;
  const seed = hashKey(a.key), th = new Float32Array(L), tops = new Float32Array(L * n);
  for (let k = 0; k < n; k++) {
    const pos = s0 + k * ds, v = (a.x1 - pos) / len;
    const prof = driftProfile(v, vc, drop);
    // The crest's character: a long swell and a fine ripple, fading toward the toe, and calm over the
    // crown (the last 40% of the height), so the rise to the peak is never broken.
    const calm = Math.min(1, Math.max(0, (1 - prof) / 0.4)) ** 2;
    const ripple = Math.min(1, H / 28) * Math.sqrt(prof) * calm * (0.9 * Math.sin(pos * 0.21 + seed * 9) + 0.45 * Math.sin(pos * 0.73 + seed * 17));
    const crest = Math.max(0, H * prof + ripple);
    drape(cnt, held, v, seed, th);
    let cum = 0;
    for (let l = 0; l < L; l++) { cum += th[l]!; tops[l * n + k] = l === L - 1 ? crest : crest * Math.min(1, cum); }
  }
  const body: Strata = { key: a.key, side: 0, base: a.y1, s0, ds, n, layers: L, ore: f.rankOre.slice(), tops, alpha: g.alpha, bay: b, ground: 1 };
  const sky = skyOf(body, a.x0, a.x1);
  // The costliest along the crest (A3), the dearest at the wire: always 8 to 12 (shrunk to fit a narrow bay,
  // down to the smallest bead), at uneven spacing (a hash per jewel), each settled a little into the crest.
  const want = costliest(list, f.cost, f.tokens, bayJewelCount(held));
  const isJewel = new Set<number>();
  const xR = a.x1 - 1, xL = s0 + len * 0.05, avail = xR - xL, J = want.length;
  const rMin = (BEADS[0] * BAY_JEWEL_SCALE) / 2;
  const r0 = want.map((i) => (BEADS[f.size[i]!]! * BAY_JEWEL_SCALE) / 2);
  let gap = 0.5, sum = r0.reduce((s, r) => s + 2 * r, 0);
  // Shrink the larger jewels toward the smallest bead until the row fits.
  let k = 1;
  for (; sum + (J - 1) * gap > avail && k > 0.2; k -= 0.02) sum = r0.reduce((s, r) => s + 2 * Math.max(rMin, Math.min(r, r * k)), 0);
  const rs = r0.map((r) => Math.max(rMin, r * Math.min(1, k)));
  sum = rs.reduce((s, r) => s + 2 * r, 0);
  if (sum + (J - 1) * gap > avail) gap = Math.max(0, (avail - sum) / Math.max(1, J - 1));
  const spare = Math.max(0, avail - sum - (J - 1) * gap), spread = Math.min(spare, sum * 0.6);
  const wts = want.map((i) => 0.25 + 1.5 * hash01(i, 11) ** 2), wsum = wts.slice(1).reduce((s, v) => s + v, 0) || 1;
  let x = xR;
  want.forEach((i, q) => {
    const r = rs[q]!;
    if (q > 0) x -= gap + (spread * wts[q]!) / wsum;
    const cx = x - r;
    x = cx - r;
    const y = a.y1 - crestAt(body, cx) - r + Math.min(0.9, 0.35 * r);
    t.x[i] = cx; t.y[i] = y; t.r[i] = r; t.a[i] = g.beadAlpha;
    t.f[i]! |= JEWEL;
    isJewel.add(i);
    for (let p = Math.floor(cx - r - a.x0); p <= Math.ceil(cx + r - a.x0); p++) if (p >= 0 && p < sky.top.length) sky.top[p] = Math.min(sky.top[p]!, y - r);
  });
  for (const i of list) {
    if (isJewel.has(i)) continue;
    const l = f.labRank[i]!;
    let pos = a.x1 - (0.03 + 0.85 * Math.pow(hash01(i, 1), 1.5)) * len;
    if (extentAt(body, l, pos) - extentAt(body, l - 1, pos) < 0.6) pos = a.x1 - (0.02 + 0.2 * hash01(i, 3)) * len;
    const lo = extentAt(body, l - 1, pos), hi = extentAt(body, l, pos);
    t.x[i] = pos;
    t.y[i] = a.y1 - (lo + (0.2 + 0.6 * hash01(i, 2)) * Math.max(0, hi - lo));
    t.r[i] = Math.max(0.5, ((t.kept > MANY ? SIDES_MANY : SIDES)[f.size[i]!]! * HELD_SIZE) / 2);
    t.a[i] = g.heldAlpha;
    t.f[i]! |= MERGED;
  }
  return { body, sky, jewels: isJewel.size };
}

/**
 * On the plate a bay's readout sits at its top, under the nameplate (A4): its box, which beads keep clear of.
 * The readout starts 2 px in (the view's left=8 on its unit) and runs its figure and its lab marks (`readW`);
 * given no width the box is 78 px wide, and a lab mark past that sat among the costliest jewels.
 */
const plateRead = (a: BayArea) => ({ y: a.y0 + 2, x1: a.readW !== undefined ? Math.min(a.x1, a.x0 + 2 + a.readW + 2) : a.x0 + Math.min(a.x1 - a.x0, 78) });

/**
 * Seat each grain of `order` at its own height `y`, as near the wire as it fits (`reach(y)`: how far
 * from the wire something there already stands, the drift's outline): touching the outline, or a
 * neighbour outward of it, never over another and never under the readout's box: a grain with no
 * place beside the readout at its height goes just below it. When a grain finds no room inside the
 * bay, every radius shrinks a step and all are seated again (never below `rMin`; at that, the last
 * falls back to the free place that overlaps least, still off the readout).
 */
function seatAtHeights(
  t: Targets, order: readonly number[], a: BayArea, ys: Map<number, number>, r0: Map<number, number>,
  reach: (y: number) => number, rMin: number, sink: number, slide = 0,
): void {
  const box = plateRead(a);
  for (let k = 1; ; k *= 0.9) {
    const placed: Placed[] = [];
    let fits = true;
    for (const i of order) {
      const r = Math.max(rMin, r0.get(i)! * k);
      let y = ys.get(i)!;
      const under = (yy: number) => yy + r > box.y - 1 && yy - r < box.y + READ_H + 1;
      const seatAt = (yy: number) => Math.min(a.x1 - r, a.x1 - reach(yy) - r + sink * r);
      // Taken: the jewels gather round their height against the outline, a cluster, not a row: each height
      // within `slide` offers its nearest free place outward of the outline, costing its distance from the
      // true height plus how far out it stands (and much more under the readout's box).
      if (slide > 0 && !clear(placed, seatAt(y), y, r, 1)) {
        let best = y, bestCost = Infinity;
        for (let d = -slide; d <= slide; d += 0.5) {
          const yy = y + d, s = seatAt(yy);
          let xx = s;
          while (xx - r >= a.x0 && !clear(placed, xx, yy, r, 1)) xx -= 0.5;
          // Never onto the readout.
          if (xx - r < a.x0 || (under(yy) && xx - r < box.x1)) continue;
          const cost = Math.abs(d) + (s - xx);
          if (cost < bestCost) { bestCost = cost; best = yy; }
        }
        y = best;
      }
      /** The seat at height yy: from the wire inward to the first free place, beside the readout where it is (NaN: none in the bay). */
      const seatOf = (yy: number) => {
        const u = under(yy);
        let x = seatAt(yy);
        while (x - r >= a.x0 && (!clear(placed, x, yy, r, 1) || (u && x - r < box.x1))) x -= 0.5;
        return x - r >= a.x0 ? x : NaN;
      };
      let x = seatOf(y);
      const least = k * Math.max(...r0.values()) <= rMin + 1e-6;
      // Never under the readout (the dearest crowd the top of the scale, where it is): at the least size, a
      // grain with no place beside it at its height takes the nearest height just below it that has one.
      // A jewel never slides more than `slide` from its true height (A4).
      const below = box.y + READ_H + 1 + r + 0.01, lowest = slide > 0 ? ys.get(i)! + slide : Infinity;
      if (Number.isNaN(x) && least && under(y)) {
        for (let yy = below; yy <= Math.min(below + 2 * READ_H, lowest) && yy + r <= a.y1; yy += 0.5) {
          const xx = seatOf(yy);
          if (!Number.isNaN(xx)) { y = yy; x = xx; break; }
        }
      }
      if (Number.isNaN(x)) {
        fits = false;
        if (!least) break;
        // At the least size: off the readout (below it when that is within its slide), then the free place
        // nearest its seat (beside the readout first), else its seat itself (inside the bay). Only a bay too
        // narrow and too crowded for all of that leaves a grain under the readout, never over another.
        const freeAt = (yy: number, edge: number) => { for (let X = seatAt(yy); X - r >= edge; X -= 0.5) if (clear(placed, X, yy, r, 0)) return X; return NaN; };
        const off = under(y) && below <= lowest ? freeAt(below, a.x0) : NaN;
        if (!Number.isNaN(off)) { y = below; x = off; } else {
          const seat = seatAt(y);
          x = Math.max(a.x0 + r, seat);
          const X = under(y) ? freeAt(y, Math.max(a.x0, box.x1)) : NaN, Y = Number.isNaN(X) ? freeAt(y, a.x0) : X;
          if (!Number.isNaN(Y)) x = Y;
        }
      }
      placed.push({ x, y, r });
      t.x[i] = x; t.y[i] = y; t.r[i] = r;
    }
    if (fits || k * Math.max(...r0.values()) <= rMin + 1e-6) return;
  }
}

/** The plate's small catch: beads at their cost's height, seated from the wire, clear of each other and the readout. */
function plateBeads(t: Targets, f: Facts, list: readonly number[], a: BayArea, g: BayGrains, yOf: (i: number) => number): void {
  const ys = new Map<number, number>(), r0 = new Map<number, number>();
  for (const i of list) { ys.set(i, yOf(i)); r0.set(i, Math.min(3.5, (BEADS[f.size[i]!]! * BAY_BEAD_SCALE) / 2)); }
  seatAtHeights(t, costliest(list, f.cost, f.tokens, list.length), a, ys, r0, () => 0, 0.8, 0);
  for (const i of list) { t.a[i] = g.beadAlpha; t.f[i]! |= JEWEL; }
}

/**
 * The plate's large catch: the same grammar on its side. A smooth drift against
 * the wire whose reach at each height is the count there, stacked by lab from the
 * wire; the costliest as beads at their true cost height, just outside it.
 */
function plateDrift(t: Targets, f: Facts, list: readonly number[], a: BayArea, g: BayGrains, yOf: (i: number) => number, top: number, gutterY: number, b: number): { body: Strata; jewels: number; readY: number } {
  const L = f.rankOre.length, w = a.x1 - a.x0, ds = 1.5;
  const s0 = top - 6, n = Math.max(3, Math.ceil((gutterY + 6 - s0) / ds) + 1);
  const count = new Float32Array(L * n), kOf = new Map<number, number>();
  for (const i of list) {
    const k = clamp(0, Math.round((yOf(i) - s0) / ds), n - 1);
    kOf.set(i, k);
    count[f.labRank[i]! * n + k]!++;
  }
  const tops = new Float32Array(L * n), run = new Float32Array(n);
  for (let l = 0; l < L; l++) {
    for (let k = 0; k < n; k++) run[k]! += count[l * n + k]!;
    tops.set(smooth(run, 5 / ds), l * n);
  }
  let most = 0;
  for (let k = 0; k < n; k++) most = Math.max(most, tops[(L - 1) * n + k]!);
  // Its widest reach leaves the bay a margin outward, where its jewels are seated against it.
  const kx = Math.min(2.2, (w - 10) * 0.72 / Math.max(1e-6, most));
  for (let q = 0; q < tops.length; q++) tops[q]! *= kx;
  // Only where the drift reaches (A4): no crest runs up the wire past its ends.
  let first = 0, last = n - 1;
  while (first < n && tops[(L - 1) * n + first]! < 0.25) first++;
  while (last > first && tops[(L - 1) * n + last]! < 0.25) last--;
  const k0 = Math.max(0, first - 1), k1 = Math.min(n - 1, last + 1), m = Math.max(3, k1 - k0 + 1);
  const cut = new Float32Array(L * m);
  for (let l = 0; l < L; l++) for (let k = 0; k < m; k++) cut[l * m + k] = k0 + k < n ? tops[l * n + k0 + k]! : 0;
  const body: Strata = { key: a.key, side: 1, base: a.x1, s0: s0 + k0 * ds, ds, n: m, layers: L, ore: f.rankOre.slice(), tops: cut, alpha: g.alpha, bay: b, ground: 1 };
  // The costliest (A4): every one seated on the drift's outline at its true cost height (stacked outward
  // against a neighbour where several share a height, shrunk to fit before any is left out), never demoted.
  const want = costliest(list, f.cost, f.tokens, bayJewelCount(list.length));
  const isJewel = new Set(want), ys = new Map<number, number>(), r0 = new Map<number, number>();
  for (const i of want) { ys.set(i, yOf(i)); r0.set(i, (BEADS[f.size[i]!]! * BAY_JEWEL_SCALE) / 2); }
  seatAtHeights(t, want, a, ys, r0, (y) => crestAt(body, y), (BEADS[0] * BAY_JEWEL_SCALE) / 2, 0, PLATE_SLIDE);
  for (const i of want) { t.a[i] = g.beadAlpha; t.f[i]! |= JEWEL; }
  for (const i of list) {
    if (isJewel.has(i)) continue;
    const l = f.labRank[i]!, y = s0 + kOf.get(i)! * ds + (hash01(i, 2) - 0.5) * ds;
    const lo = extentAt(body, l - 1, y), hi = extentAt(body, l, y);
    t.x[i] = a.x1 - (lo + (0.2 + 0.6 * hash01(i, 1)) * Math.max(0, hi - lo));
    t.y[i] = y;
    t.r[i] = Math.max(0.5, ((t.kept > MANY ? SIDES_MANY : SIDES)[f.size[i]!]! * HELD_SIZE) / 2);
    t.a[i] = g.heldAlpha;
    t.f[i]! |= MERGED;
  }
  // The readout at the bay's top, under the nameplate (A4): never at a height on the shared cost scale.
  return { body, jewels: isJewel.size, readY: plateRead(a).y };
}

/**
 * Held grains, each bay's catch (Note 7): 35 or fewer are beads piled against the
 * wire; more are a sediment mound (or on the plate, a drift) with crest jewels.
 * Returns each bay's readout top.
 */
function pileBays(
  t: Targets, f: Facts, band: readonly number[], meshCount: number, drafting: boolean, committed: number,
  area: (bay: number) => BayArea, plate: { yOf: (i: number) => number; top: number; gutterY: number } | null,
): number[] {
  const N = band.length;
  const LABS = Math.max(4, f.rankOre.length);
  // Counting sort by bay, then lab (commonest lowest), corpus order within.
  const startOf = new Int32Array((meshCount + 1) * LABS + 1);
  for (let i = 0; i < N; i++) if (band[i]! < meshCount) startOf[band[i]! * LABS + f.labRank[i]! + 1]!++;
  for (let k = 0; k < startOf.length - 1; k++) startOf[k + 1]! += startOf[k]!;
  const fill = startOf.slice(), order = new Int32Array(startOf[startOf.length - 1]!);
  for (let i = 0; i < N; i++) if (band[i]! < meshCount) order[fill[band[i]! * LABS + f.labRank[i]!]!++] = i;
  const readY: number[] = [];
  t.bays = [];
  for (let b = 0; b < meshCount; b++) {
    const list = Array.from(order.subarray(startOf[b * LABS]!, startOf[(b + 1) * LABS]!));
    const a = area(b);
    const draftBay = drafting && b === committed;
    const g: BayGrains = { alpha: draftBay ? DRAFT_ALPHA : 1, beadAlpha: draftBay ? DRAFT_ALPHA : BEAD_HELD_ALPHA, heldAlpha: draftBay ? DRAFT_ALPHA : HELD_ALPHA };
    const flat: Sky = { x0: a.x0, top: new Float32Array(Math.max(1, Math.ceil(a.x1 - a.x0) + 1)).fill(a.y1) };
    const bay: Bay = { mode: 'none', held: list.length, jewels: 0, x0: a.x0, x1: a.x1, floor: a.y1, sky: flat, readY: a.y1 - READ_H - 4, drift: null };
    if (list.length > 0 && plate) {
      if (list.length <= BAY_BEADS) {
        plateBeads(t, f, list, a, g, plate.yOf);
        bay.mode = 'beads'; bay.jewels = list.length;
        bay.sky = skyFromGrains(t, a.x0, a.x1, a.y1, (i) => band[i] === b);
        bay.readY = plateRead(a).y;
      } else {
        const d = plateDrift(t, f, list, a, g, plate.yOf, plate.top, plate.gutterY, b);
        t.strata.push(d.body);
        bay.mode = 'strata'; bay.jewels = d.jewels; bay.drift = d.body; bay.readY = d.readY;
      }
    } else if (list.length > 0 && list.length <= BAY_BEADS) {
      bay.sky = beadPile(t, f, list, a, g);
      bay.mode = 'beads'; bay.jewels = list.length;
      bay.readY = readAbove(bay.sky, a.x0, (a.x1 - a.x0) * 0.72, a.y0, a.y1);
    } else if (list.length > 0) {
      const m = mound(t, f, list, a, g, N, b);
      t.strata.push(m.body);
      bay.mode = 'strata'; bay.jewels = m.jewels; bay.sky = m.sky;
      bay.readY = readAbove(m.sky, a.x0, (a.x1 - a.x0) * 0.72, a.y0, a.y1);
    }
    t.bays.push(bay);
    readY.push(bay.readY);
  }
  return readY;
}
