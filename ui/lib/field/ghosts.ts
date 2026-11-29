// Ghost arcs (Note 8): where a bay's grains would really go were its mesh lifted.
// The sift routes each held grain (`Targets.route`): to the next mesh downstream
// that would hold it too, or to the pan. Up to 200 are drawn, a sample across
// those destinations in proportion to how many go to each (every destination at
// least one; within one the heaviest first, its unpriced never left out), and
// each lands as a small ghost bead (an open ring): on that bay's crest; or in the
// pan as it is arranged now (WHEN on the surface at its true time, PLATE at its
// time and cost, the compartments on top of its own column, or a new-strata
// zone). A grain outside the pan's clock lands in the gutter beyond that edge, in
// a small talus of beads ordered by time (the nearest in time at the clock's
// edge, the older further out and fainter; on PLATE at its cost height), with a
// caption beside it: `379 EARLIER`. Computed once per answer and bay, when hovered.
import { FIELD, HELD, JEWEL, MERGED, type Targets } from './store';
import { crestAt, skyAt } from './strata';
import { xOf } from './clock';
import { BAY_TOP, PAD, SCREEN } from '../table';
import { READ_CHAR, READ_MARK, READ_PAD, money } from '../sift';
import { rgba, type Paint } from './palette';
import type { Ctx2D } from '../../app.contract.d.ts';

/** A bay hovered shows at most this many arcs, sampled across where they go. */
export const GHOSTS = 200;
/** How far outside the clock a gutter bead starts, and how far it stays from the gutter's outer edge. */
const EDGE_IN = 3, EDGE_OUT = 4;
/** A ghost bead's radius by token size class; the gutter's beads, their pitch across and up. */
export const BEAD_R = [2, 2.15, 2.3, 2.5] as const;
export const GUTTER_R = 1.6, GUTTER_PITCH = 3.4, GUTTER_ROW = 2.95;
/** The gutter's talus stands at most this share of the field band, its outer column this share of its inner. */
const TALUS_H = 0.33, TALUS_TOE = 0.3;
/** The captions' type: the field's small tracked capitals (px, tracking px). */
export const CAPTION_PX = 9, CAPTION_TRACK = 1;
/** A caption's width as placed (the draw measures the real one for its halo). */
export const captionW = (s: string) => s.length * (CAPTION_PX * 0.6 + CAPTION_TRACK);

/** A count drawn while the arcs show: its text, where its baseline starts (or ends, or centres), and whose it is (-1 the pan). */
export interface GhostLabel { text: string; x: number; y: number; align: 'left' | 'right' | 'center'; to: number }

export interface Ghosts {
  seq: number;
  bay: number;
  n: number;
  /** The grain, its landing (on the surface it would rest on, or its point on the plate) and its ink (fainter the older past an edge). */
  i: Int32Array;
  x: Float32Array;
  y: Float32Array;
  a: Float32Array;
  /** Where it goes: a bay's mesh index, or -1 the pan. */
  to: Int16Array;
  /** Its ghost bead: centre and radius. */
  bx: Float32Array;
  by: Float32Array;
  br: Float32Array;
  /**
   * Its arc: a cubic from the crest (a crest jewel's top, or the crest above a merged grain's place)
   * to its bead's top, `arc[q * 8 .. q * 8 + 8]` = x0 y0 x1 y1 x2 y2 x3 y3; and how high its apex
   * rises above the higher end (px).
   */
  arc: Float32Array;
  rise: Float32Array;
  /** Per arc, a share of its ink (1, or less where many arcs land together, so a crowd stays a beam, never a ribbon). */
  w: Float32Array;
  /** Of all the bay holds (not only the drawn), how many go to the pan, past its clock's edges (before, after), and to each bay. */
  pan: number;
  edge: number;
  early: number;
  late: number;
  bays: Map<number, number>;
  /** The counts on the canvas, one per destination. */
  labels: GhostLabel[];
}

const fract = (v: number) => v - Math.floor(v);
const hash = (i: number, salt: number) => fract(Math.sin((i + 1) * 12.9898 + salt * 78.233) * 43758.5453);

let memo: Ghosts | null = null;

/** The plate's height for a cost (the gutter when unpriced), as table.ts places it. */
export function plateHeight(t: Targets, cost: number): number {
  const p = t.plate!;
  if (Number.isNaN(cost)) return p.gutter;
  return p.bottom - ((Math.log10(Math.max(0.01, cost)) - p.lo) / (p.hi - p.lo || 1)) * (p.bottom - p.top);
}

/**
 * A bay's `$X` readout, as table.ts reserves room for it: over the first 72% of the bay from its
 * left and a little more (78 px on the plate), 14 px tall from `readY`. Arcs keep out of it.
 */
export function readoutBox(t: Targets, m: number): { x0: number; x1: number; y0: number; y1: number } | null {
  const b = t.bays[m];
  if (!b || b.mode === 'none') return null;
  const w = readoutWidths(t)[m] ?? b.x1 - b.x0;
  // It stands 8 px into the mesh's column, which starts 6 px left of the bay.
  return { x0: b.x0, x1: b.x0 + 2 + w + 2, y0: b.readY - 1, y1: b.readY + 15 };
}

/**
 * Each bay's readout's width, as lib/sift.ts sets it: its figure (`$563`, `–` when nothing is
 * priced), `held` after it only when every bay has room for that, then as many lab marks as fit
 * (labs counted by their ore here, the grey one counted as two since it holds every lab without its
 * own; never more than three).
 */
const widthMemo = new WeakMap<Targets, number[]>();
function readoutWidths(t: Targets): number[] {
  const hit = widthMemo.get(t);
  if (hit) return hit;
  const B = t.bays.length, cost = new Float64Array(B), priced = new Int32Array(B), ores = Array.from({ length: B }, () => new Set<number>());
  for (let i = 0; i < t.n; i++) {
    const m = t.bay[i]!;
    if (m < 0 || m >= B || !(t.f[i]! & HELD)) continue;
    if (!Number.isNaN(t.cost[i]!)) { cost[m]! += t.cost[i]!; priced[m]!++; }
    ores[m]!.add(t.c[i]!);
  }
  const room = (m: number) => t.bays[m]!.x1 - t.bays[m]!.x0 + SCREEN + 8 - SCREEN - 2 * READ_PAD;
  const figure = (m: number) => (priced[m] === 0 ? '–' : money(cost[m]!));
  const labs = (m: number) => Math.min(3, ores[m]!.size + (ores[m]!.has(3) ? 1 : 0));
  const fits = (m: number) => t.bays[m]!.held === 0 || (figure(m).length + 5) * READ_CHAR + 4 + Math.min(1, labs(m)) * READ_MARK <= room(m);
  const say = t.bays.every((_, m) => fits(m));
  const out = t.bays.map((_, m) => {
    const textW = (figure(m).length + (say ? 5 : 0)) * READ_CHAR;
    const marks = Math.max(0, Math.min(labs(m), Math.floor((room(m) - textW - 4) / READ_MARK)));
    return textW + (marks > 0 ? 4 + marks * READ_MARK : 0);
  });
  widthMemo.set(t, out);
  return out;
}

/**
 * A landing in a bay: on the plate its drift's edge at the grain's height, else on its pile's
 * surface (clear of its readout where the pile allows). Returns the landing and the bead's centre.
 */
function inBay(t: Targets, i: number, m: number, r: number): [number, number, number, number] {
  const b = t.bays[m];
  if (!b) return [t.x[i]!, t.y[i]!, t.x[i]!, t.y[i]!];
  if (b.drift) {
    let y = plateHeight(t, t.cost[i]!), x = b.drift.base - crestAt(b.drift, y) - 1.5;
    // Never under the readout at the bay's top: at its own height just right of it (on the drift, by the
    // wire), so an arc can come down past the readout; where there is no room, just below it.
    const box = readoutBox(t, m);
    if (box && x - 2 * r < box.x1 && y + r > box.y0 && y - r < box.y1 + 12) {
      if (box.x1 + 2 * r + 2 <= b.drift.base) { x = box.x1 + 2 * r + 1.5; return [x, y, x - r + 0.5, y]; }
      y = box.y1 + r + 1; x = b.drift.base - crestAt(b.drift, y) - 1.5;
    }
    return [x, y, x - r + 0.5, y];
  }
  // On the pile itself: where its surface stands above the floor, right of the readout if any of it is.
  let lo = -1, hi = -1;
  for (let k = 0; k < b.sky.top.length; k++) if (b.sky.top[k]! < b.floor - 0.5) { if (lo < 0) lo = k; hi = k; }
  let a = lo < 0 ? b.x0 : b.sky.x0 + lo;
  const z = lo < 0 ? b.x1 : b.sky.x0 + hi, box = readoutBox(t, m);
  if (box && box.x1 + 2 < z - 2 && skyAt(b.sky, box.x1, b.floor) > box.y0) {
    // Right of it, far enough out that an arc passing over it has room to come down (about 3 px across for 5 down).
    let x = Math.ceil(box.x1 + 3);
    while (x < z - 1 && x - box.x1 < 0.6 * (skyAt(b.sky, x, b.floor) - 1 - box.y0)) x++;
    a = Math.max(a, x);
  }
  const x = a + (0.08 + 0.84 * hash(i, 5)) * (z - a), y = skyAt(b.sky, x, b.floor) - 1;
  return [x, y, x, y - r + 0.5];
}

/** The gutter's columns, and how many beads its talus holds (on the plate, where they keep their heights, a third more). */
function gutterOf(t: Targets): { cols: number; rows: number; cap: number } {
  const usable = PAD - EDGE_IN - EDGE_OUT;
  const cols = Math.max(1, Math.floor((usable - 2 * GUTTER_R) / GUTTER_PITCH) + 1);
  const rows = Math.max(2, Math.floor((TALUS_H * t.fieldH) / GUTTER_ROW));
  const cap = talusSlots(rows, cols).length;
  return { cols, rows, cap: t.mode === 'plate' ? Math.round(1.3 * cap) : cap };
}

/**
 * A talus `rows` high at the clock's edge, sloping to TALUS_TOE of that at its outer column: its
 * slots as (how far out, row), each odd row half a pitch out in the hollows of the row under it
 * (a pile, not a lattice), nearest the edge first, then lowest.
 */
function talusSlots(rows: number, cols: number): [number, number][] {
  const slots: [number, number][] = [];
  for (let col = 0; col < cols; col++) {
    const h = Math.max(1, Math.round(rows * (1 - (1 - TALUS_TOE) * (cols === 1 ? 0 : col / (cols - 1)))));
    for (let row = 0; row < h; row++) {
      const out = col * GUTTER_PITCH + (row % 2) * 0.5 * GUTTER_PITCH;
      if (out <= (cols - 1) * GUTTER_PITCH + 1e-6) slots.push([out, row]);
    }
  }
  return slots.sort((a, b) => a[0] - b[0] || a[1] - b[1]);
}

/**
 * Beyond a clock's edge (side -1 before it, 1 after): the drawn landings there, nearest in time
 * first, as a talus of beads leaning on the edge, the order in time running outward, the older
 * fainter. On the plate each keeps its cost height (moving up only to clear another), ordered across
 * the gutter by time, so the gutter shows a faint column.
 */
function gutterTalus(t: Targets, g: Ghosts, qs: number[], side: number): void {
  const k = t.clock!, n = qs.length;
  if (n === 0) return;
  const { cols, rows } = gutterOf(t);
  const floorY = t.fieldY + t.fieldH;
  const edge = side < 0 ? k.x0 - EDGE_IN - GUTTER_R : k.x1 + EDGE_IN + GUTTER_R;
  // The lowest talus that holds them all.
  let h = 1;
  while (h < rows && talusSlots(h, cols).length < n) h++;
  const slots = talusSlots(h, cols);
  const plate = t.mode === 'plate' && t.plate;
  // On the plate the rings may overlap a little where costs crowd (centres 2.2 px apart, never one pixel).
  const placed: [number, number][] = [], span = (cols - 1) * GUTTER_PITCH, near = 2.2;
  for (let r = 0; r < n; r++) {
    const q = qs[r]!;
    let x: number, y: number;
    if (plate) {
      // Across the gutter by rank in time; up only, to clear another bead, never far.
      x = edge + side * (n === 1 ? 0 : r / (n - 1)) * span;
      y = g.y[q]!;
      // Never above the field (a crowd at the top overlaps instead).
      const ceil = t.fieldY + GUTTER_R;
      for (let tries = 0; tries < 46 && y - 1 >= ceil && placed.some(([px, py]) => (px - x) ** 2 + (py - y) ** 2 < near * near); tries++) y -= 1;
      placed.push([x, y]);
    } else {
      const [out, rw] = slots[Math.min(r, slots.length - 1)]!;
      x = edge + side * out;
      y = floorY - GUTTER_R - 0.5 - rw * GUTTER_ROW - (r >= slots.length ? (r - slots.length + 1) * GUTTER_ROW : 0);
    }
    g.x[q] = x; g.y[q] = y; g.bx[q] = x; g.by[q] = y; g.br[q] = GUTTER_R;
    // The further out in time, the fainter.
    g.a[q] = 1 - 0.62 * (n === 1 ? 0 : r / (n - 1));
  }
}

/**
 * How many of `cap` draws each destination gets: in proportion to its size (largest remainder),
 * at least one for every destination that has any, never more than it has.
 */
export function allocate(sizes: readonly number[], cap: number): number[] {
  const total = sizes.reduce((s, n) => s + n, 0);
  if (total <= cap) return sizes.slice();
  const live = sizes.map((n, d) => [n, d] as const).filter(([n]) => n > 0);
  const out = sizes.map(() => 0);
  // More destinations than draws: the largest each get one.
  if (live.length >= cap) {
    live.sort((a, b) => b[0] - a[0] || a[1] - b[1]).slice(0, cap).forEach(([, d]) => { out[d] = 1; });
    return out;
  }
  const quota = sizes.map((n) => (cap * n) / total);
  let left = cap;
  for (const [n, d] of live) { out[d] = Math.min(n, Math.max(1, Math.floor(quota[d]!))); left -= out[d]!; }
  // The minimum of one can overshoot: take back from the largest above their quota.
  while (left < 0) {
    let d = -1;
    for (const [, e] of live) if (out[e]! > 1 && (d < 0 || out[e]! - quota[e]! > out[d]! - quota[d]!)) d = e;
    if (d < 0) break;
    out[d]!--; left++;
  }
  // The rest by largest remainder, ties to the larger destination, then the earlier.
  while (left > 0) {
    let d = -1;
    for (const [n, e] of live) {
      if (out[e]! >= n) continue;
      if (d < 0) { d = e; continue; }
      const re = quota[e]! - out[e]!, rd = quota[d]! - out[d]!;
      if (re > rd + 1e-9 || (Math.abs(re - rd) <= 1e-9 && sizes[e]! > sizes[d]!)) d = e;
    }
    if (d < 0) break;
    out[d]!++; left--;
  }
  return out;
}

/**
 * The `k` drawn of one destination's grains: the heaviest first, but its unpriced (the lightest)
 * get their share too, at least one when it has any and draws two or more.
 */
export function pickOf(t: Targets, list: readonly number[], k: number): number[] {
  if (k >= list.length) return list.slice();
  const heavy = (a: number, b: number) => t.mass[b]! - t.mass[a]! || a - b;
  const priced = list.filter((i) => !Number.isNaN(t.cost[i]!)).sort(heavy);
  const unpriced = list.filter((i) => Number.isNaN(t.cost[i]!)).sort(heavy);
  // On the plate a landing's height is its cost: the heaviest alone would all land in the top decade,
  // so past the dozen heaviest the rest are taken evenly through the ranks by mass.
  const take = (xs: number[], n: number) => {
    if (t.mode !== 'plate' || n >= xs.length) return xs.slice(0, n);
    const top = Math.min(n, PLATE_TOP), rest = xs.slice(top), m = n - top;
    return [...xs.slice(0, top), ...Array.from({ length: m }, (_, j) => rest[Math.floor(((j + 0.5) * rest.length) / m)]!)];
  };
  if (unpriced.length === 0 || priced.length === 0) return take(priced.length > 0 ? priced : unpriced, k);
  const share = unpriced.length / list.length;
  const u = k >= 2 ? Math.min(unpriced.length, k - 1, Math.max(1, Math.round(k * share))) : Math.round(share);
  const p = Math.min(priced.length, k - u);
  return [...take(priced, p), ...unpriced.slice(0, k - p)];
}
/** On the plate, how many of a destination's heaviest are always drawn before the rest are sampled through the ranks. */
const PLATE_TOP = 12;

/** Where a held grain goes, for the sample: a bay (its mesh index), or a part of the pan. */
const PAN_IN = -1, PAN_EARLY = -2, PAN_LATE = -3, PAN_FRESH = -4;
const boxDest = (box: number) => -10 - box;

/** Every held grain of `bay`, its route, and the landings of a sample of GHOSTS across its destinations. Memoised per answer. */
export function ghostsOf(t: Targets, bay: number): Ghosts {
  if (memo && memo.seq === t.seq && memo.bay === bay) return memo;
  let pan = 0, edge = 0;
  const bays = new Map<number, number>();
  const k = t.clock, timed = t.mode === 'when' || t.mode === 'plate';
  const byDest = new Map<number, number[]>();
  for (let i = 0; i < t.n; i++) {
    if (t.bay[i] !== bay || !(t.f[i]! & HELD)) continue;
    const to = t.route[i]!;
    let dest = to;
    if (to >= 0) bays.set(to, (bays.get(to) ?? 0) + 1);
    else {
      pan++;
      dest = PAN_IN;
      if (k && timed && t.at[i]! > 0 && (t.at[i]! < k.t0 || t.at[i]! > k.t1)) { edge++; dest = t.at[i]! < k.t0 ? PAN_EARLY : PAN_LATE; }
      else if (!timed) { const box = t.facet[i]!; dest = box >= 0 && box * 2 + 1 < t.boxes.length ? boxDest(box) : PAN_FRESH; }
    }
    let list = byDest.get(dest);
    if (!list) byDest.set(dest, (list = []));
    list.push(i);
  }
  const dests = [...byDest.keys()].sort((a, b) => b - a);
  const sizes = dests.map((d) => byDest.get(d)!.length);
  // The gutter holds a talus of so many: past it, every destination's share shrinks alike, so the proportions hold.
  const room = k && timed ? gutterOf(t).cap : Infinity;
  let cap = GHOSTS, shares = allocate(sizes, cap);
  for (let tries = 0; tries < 8; tries++) {
    let over = 1;
    dests.forEach((d, j) => { if ((d === PAN_EARLY || d === PAN_LATE) && shares[j]! > room) over = Math.min(over, room / shares[j]!); });
    if (over >= 1) break;
    cap = Math.max(1, Math.min(cap - 1, Math.floor(cap * over)));
    shares = allocate(sizes, cap);
  }
  const pick = dests.flatMap((d, j) => pickOf(t, byDest.get(d)!, shares[j]!));
  pick.sort((a, b) => t.mass[b]! - t.mass[a]! || a - b);
  const n = pick.length;
  const f32 = () => new Float32Array(n);
  const g: Ghosts = {
    seq: t.seq, bay, n, i: Int32Array.from(pick), x: f32(), y: f32(), a: new Float32Array(n).fill(1), to: new Int16Array(n),
    bx: f32(), by: f32(), br: f32(), arc: new Float32Array(n * 8), rise: f32(), w: new Float32Array(n).fill(1), pan, edge, early: 0, late: 0, bays, labels: [],
  };
  for (const [d, list] of byDest) { if (d === PAN_EARLY) g.early = list.length; else if (d === PAN_LATE) g.late = list.length; }
  const floorY = t.fieldY + t.fieldH - 1;
  // Past an edge: to the gutter's talus, in order of how far outside.
  const out: { q: number; d: number; side: number }[] = [];
  let fresh = 0;
  const onTop = new Map<number, number>(), boxN = new Map<number, number>();
  if (!timed) for (const i of pick) if (t.route[i]! < 0) boxN.set(t.facet[i]!, (boxN.get(t.facet[i]!) ?? 0) + 1);
  for (let q = 0; q < n; q++) {
    const i = pick[q]!, to = t.route[i]!, r = BEAD_R[t.size[i]! & 3]!;
    g.to[q] = to;
    g.br[q] = r;
    const land = (x: number, y: number, bx = x, by = y - r + 0.5) => { g.x[q] = x; g.y[q] = y; g.bx[q] = bx; g.by[q] = by; };
    if (to >= 0) { const [x, y, bx, by] = inBay(t, i, to, r); land(x, y, bx, by); continue; }
    if (!k) { land(t.x[i]!, floorY); continue; }
    if (timed) {
      const at = t.at[i]! > 0 ? t.at[i]! : k.t0;
      const y = t.mode === 'plate' && t.plate ? plateHeight(t, t.cost[i]!) : -1;
      if (at < k.t0 || at > k.t1) { out.push({ q, d: at < k.t0 ? k.t0 - at : at - k.t1, side: at < k.t0 ? -1 : 1 }); g.y[q] = y >= 0 ? y : floorY; continue; }
      const x = xOf(k, at);
      if (y >= 0) land(x, y, x, y);
      else land(x, t.sky ? skyAt(t.sky, x, floorY) - 1 : floorY);
      continue;
    }
    // The compartments: on top of its own column, the beads a small cap on it; or in a tidy zone of new strata right of the last.
    const box = t.facet[i]!;
    if (box >= 0 && box * 2 + 1 < t.boxes.length) {
      const x0 = t.boxes[box * 2]!, w = t.boxes[box * 2 + 1]!;
      // Over the part of the box its grains stand in (a column can be wider than its grains).
      let lo = x0 + w, hi = x0;
      if (t.sky) for (let x = Math.ceil(x0); x <= x0 + w; x++) if (skyAt(t.sky, x, floorY + 1) < floorY) { lo = Math.min(lo, x); hi = Math.max(hi, x); }
      if (hi < lo) { lo = x0; hi = x0 + w; }
      // On its top: over the part standing within 2 px of its highest (not down beside a short last
      // column), level with that top (not down in the gaps between its beads' columns).
      let top = floorY + 1;
      if (t.sky) {
        for (let x = Math.ceil(lo); x <= hi; x++) top = Math.min(top, skyAt(t.sky, x, floorY + 1));
        let a = hi, z = lo;
        for (let x = Math.ceil(lo); x <= hi; x++) if (skyAt(t.sky, x, floorY + 1) <= top + 2) { a = Math.min(a, x); z = Math.max(z, x); }
        if (z >= a) { lo = a; hi = z; }
      }
      // In rows across the column's top, the heaviest lowest; a crowd overlaps rather than towers (a cap of 14 px at most).
      const j = onTop.get(box) ?? 0;
      onTop.set(box, j + 1);
      const perRow = Math.max(1, Math.floor((hi - lo + 2) / (2 * GUTTER_R + 0.6))), rowsAll = Math.ceil((boxN.get(box) ?? 1) / perRow);
      // (Never above the field: under a column that fills it the cap packs into what room there is.)
      const y = top - 1, room = Math.max(0, y - r + 0.5 - (t.fieldY + r + 0.5));
      const pitch = Math.min(2 * GUTTER_R * 0.9, 14 / Math.max(1, rowsAll - 1), room / Math.max(1, rowsAll - 1)), row = Math.floor(j / perRow);
      const x = Math.min(hi, lo + ((j % perRow) + (row % 2 ? 0.9 : 0.5)) * ((hi - lo) / perRow));
      land(x, y, x, Math.max(t.fieldY + r + 0.5, y - r + 0.5 - row * pitch));
    } else {
      const j = fresh++;
      const x = t.freshX + GUTTER_R + (j % 5) * GUTTER_PITCH, y = floorY - GUTTER_R - Math.floor(j / 5) * GUTTER_ROW;
      land(x, y, x, y);
    }
  }
  if (out.length > 0 && k) {
    for (const side of [-1, 1]) {
      const these = out.filter((o) => o.side === side).sort((a, b) => a.d - b.d || a.q - b.q);
      gutterTalus(t, g, these.map((o) => o.q), side);
      const count = side < 0 ? g.early : g.late;
      if (these.length === 0 || count === 0) continue;
      // The caption over the talus: at the gutter's outer edge, reading into the field.
      let top = Infinity;
      for (const o of these) top = Math.min(top, g.by[o.q]! - g.br[o.q]!);
      const text = `${count} ${side < 0 ? 'earlier' : 'later'}`.toUpperCase();
      // Over the talus, and clear of what lies in the pan beside it (it reads into the field).
      const w = captionW(text), x0 = side < 0 ? k.x0 - PAD + 2 : k.x1 + PAD - 2 - w;
      if (t.sky) for (let x = Math.floor(x0) - 2; x <= x0 + w + 2; x++) top = Math.min(top, skyAt(t.sky, x, Infinity));
      if (t.mode === 'plate') for (let i = 0; i < t.n; i++) if (t.f[i]! & FIELD && !(t.f[i]! & HELD) && t.x[i]! + t.r[i]! >= x0 - 2 && t.x[i]! - t.r[i]! <= x0 + w + 2) top = Math.min(top, t.y[i]! - t.r[i]!);
      const y = Math.max(t.fieldY + CAPTION_PX + 1, top - 4);
      g.labels.push(side < 0
        ? { text, x: k.x0 - PAD + 2, y, align: 'left', to: -1 }
        : { text, x: k.x1 + PAD - 2, y, align: 'right', to: -1 });
    }
  }
  arcsOf(t, g);
  countLabels(t, g);
  memo = g;
  return g;
}

/**
 * Where the whole catch would go, in the lift button's order (`Lift it out: 142 to the pan, 237 to
 * BY Anthropic`): the pan, then each bay downstream. The counts on the canvas are these numbers.
 */
export function ghostCounts(g: Ghosts): { to: number; n: number }[] {
  const out = g.pan > 0 ? [{ to: -1, n: g.pan }] : [];
  for (const [m, n] of [...g.bays].sort((a, b) => a[0] - b[0])) out.push({ to: m, n });
  return out;
}

/**
 * One count per destination while the arcs show, beside where its arcs land: `+237` over a bay
 * downstream (above its beads, clear of its readout), `+142` at the top of the field over the pan's
 * landings. When every one the pan would take lies past one edge of its clock, that edge's caption
 * (`142 EARLIER`) is its count.
 */
function countLabels(t: Targets, g: Ghosts): void {
  const k = t.clock;
  const boxesOf = () => g.labels.map((l) => { const w = captionW(l.text), x = l.align === 'left' ? l.x : l.align === 'right' ? l.x - w : l.x - w / 2; return { x0: x - 2, x1: x + w + 2, y0: l.y - CAPTION_PX - 1, y1: l.y + 2 }; });
  for (const { to, n } of ghostCounts(g)) {
    const text = `+${n}`, w = captionW(text);
    if (to >= 0) {
      const b = t.bays[to];
      if (!b) continue;
      let sx = 0, c = 0, top = b.floor;
      for (let q = 0; q < g.n; q++) if (g.to[q] === to) { sx += g.bx[q]!; c++; top = Math.min(top, g.by[q]! - g.br[q]!); }
      const cx = Math.min(b.x1 - w / 2 - 1, Math.max(b.x0 + w / 2 + 1, c > 0 ? sx / c : (b.x0 + b.x1) / 2));
      // Over its beads; else over its readout, under it, or beside it: the first of these clear of it.
      const box = readoutBox(t, to), lowest = BAY_TOP + CAPTION_PX;
      const clear = (x: number, y: number) => y >= lowest && y <= b.floor && (!box || !(x + w / 2 > box.x0 - 1 && x - w / 2 < box.x1 + 1 && y + 1 > box.y0 && y - CAPTION_PX - 1 < box.y1));
      const tries: [number, number][] = [[cx, top - 5]];
      if (box) tries.push([cx, box.y0 - 3], [cx, box.y1 + CAPTION_PX + 2], [Math.min(b.x1 - w / 2, box.x1 + 2 + w / 2), Math.max(lowest, top - 5)]);
      const [x, y] = tries.find(([x, y]) => clear(x, y)) ?? [cx, Math.max(lowest, top - 5)];
      g.labels.push({ text, x, y, align: 'center', to });
      continue;
    }
    if (!k) continue;
    // All past one edge: the caption there says it.
    if ((g.early === g.pan && g.late === 0) || (g.late === g.pan && g.early === 0)) continue;
    let sx = 0, c = 0, drawn = 0;
    for (let q = 0; q < g.n; q++) if (g.to[q] === -1) { drawn++; if (g.bx[q]! >= k.x0 && g.bx[q]! <= k.x1) { sx += g.bx[q]!; c++; } }
    // Nearly all past an edge: over that edge's caption, the two read as one note.
    const edgeCap = g.labels.filter((l) => l.to === -1).sort((a, b) => Number(b.text.split(' ')[0]) - Number(a.text.split(' ')[0]))[0];
    if (edgeCap && c < 0.1 * drawn) {
      // (No room above it at the field's top: the caption steps down a line instead.)
      const minY = t.fieldY + CAPTION_PX + 1, y = Math.max(minY, edgeCap.y - CAPTION_PX - 3);
      edgeCap.y = Math.max(edgeCap.y, y + CAPTION_PX + 3);
      g.labels.push({ text, x: edgeCap.x, y, align: edgeCap.align, to: -1 });
      continue;
    }
    let x = c > 0 ? sx / c : k.x0 + w / 2;
    x = Math.min(k.x1 - w / 2, Math.max(k.x0 + w / 2, x));
    const y = t.fieldY + CAPTION_PX + 1;
    // Clear of a caption already there, and of the grains standing up there (the dense pan's jewels).
    for (const o of boxesOf()) if (x + w / 2 + 2 > o.x0 && x - w / 2 - 2 < o.x1 && y + 2 > o.y0 && y - CAPTION_PX - 1 < o.y1) x = o.x1 + w / 2 + 4;
    const hits = (cx: number) => {
      for (let i = 0; i < t.n; i++) {
        if (!(t.f[i]! & FIELD) || t.f[i]! & (HELD | MERGED)) continue;
        if (t.x[i]! + t.r[i]! > cx - w / 2 - 2 && t.x[i]! - t.r[i]! < cx + w / 2 + 2 && t.y[i]! + t.r[i]! > y - CAPTION_PX - 1 && t.y[i]! - t.r[i]! < y + 2) return true;
      }
      return false;
    };
    for (let d = 0; d <= 240 && hits(x); d += 6) {
      const l = Math.max(k.x0 + w / 2, x - d), r = Math.min(k.x1 - w / 2, x + d);
      if (!hits(l)) { x = l; break; }
      if (!hits(r)) { x = r; break; }
    }
    g.labels.push({ text, x, y, align: 'center', to: -1 });
  }
}

// ---- The arcs -----------------------------------------------------------------------------------

/** The arcs' ceiling: under the nameplates over the bays, the field band's top over the pan. */
const NAMEPLATE_GAP = 3, FIELD_GAP = 1;
/** Clearance over a surface, and how close to an end a surface may come (it is where the arc starts or lands). */
const CLEAR = 1.5, END_FREE = 2.5, CEIL_MARGIN = 1;
/** The sum of coincident arcs' ink is capped near this alpha. */
export const BEAM_CAP = 0.5;

/** A bay's surface seen from above at each whole px from x0 (its crest, its jewels; on the plate its drift's silhouette). */
function bayTop(t: Targets, m: number): { x0: number; top: Float32Array } {
  const b = t.bays[m]!, x0 = Math.floor(b.x0), top = new Float32Array(Math.ceil(b.x1) - x0 + 2).fill(b.floor + 1);
  if (b.drift) {
    const s = b.drift;
    for (let k = 0; k < s.n; k++) {
      // (A sliver of a few dear grains against the wire is no wall.)
      const reach = s.tops[(s.layers - 1) * s.n + k]!;
      if (reach < 2.5) continue;
      const y = s.s0 + k * s.ds;
      for (let x = Math.max(x0, Math.ceil(s.base - reach)); x <= Math.min(x0 + top.length - 1, s.base); x++) top[x - x0] = Math.min(top[x - x0]!, y);
    }
  } else for (let k = 0; k < top.length; k++) top[k] = Math.min(top[k]!, skyAt(b.sky, x0 + k, b.floor + 1));
  // Its beads (a small catch's, the crest's and the plate's jewels) by their tops.
  for (let i = 0; i < t.n; i++) {
    if (t.bay[i] !== m || !(t.f[i]! & JEWEL)) continue;
    const r = t.r[i]!;
    for (let x = Math.ceil(t.x[i]! - r); x <= Math.floor(t.x[i]! + r); x++) if (x >= x0 && x < x0 + top.length) top[x - x0] = Math.min(top[x - x0]!, t.y[i]! - r);
  }
  return { x0, top };
}

/**
 * Where an arc leaves: the crest above the grain's place (a crest jewel's own top), or just right of
 * the readout if that is above it. The plate's drift lies on its side, its crest facing upstream and its
 * foot on the wire: there each grain leaves from the foot at its own cost height, so the fan keeps cost.
 */
function launchOf(t: Targets, i: number, m: number, surf: { x0: number; top: Float32Array }): [number, number] {
  const b = t.bays[m]!, at = (x: number) => surf.top[Math.round(x) - surf.x0] ?? b.floor;
  if (b.drift) {
    // (Every bay's readout stands at its top, in one band: one leaving inside that band, with bays
    // downstream to pass, leaves just above it, so it can pass over their readouts.)
    let y = t.y[i]!;
    const down = t.bays.map((_, k) => (k > m ? readoutBox(t, k) : null)).filter((x): x is NonNullable<typeof x> => x !== null);
    if (down.length > 0) {
      const top = Math.min(...down.map((x) => x.y0)), bottom = Math.max(...down.map((x) => x.y1));
      if (y > top - 3 && y < bottom + 6) y = top - 3;
    }
    return [b.drift.base + 0.5, y];
  }
  let x = Math.min(b.x1 - 0.5, Math.max(b.x0 + 0.5, t.x[i]!));
  const box = readoutBox(t, m);
  if (box && x >= box.x0 - 2 && x <= box.x1 + 2 && at(x) > box.y0 && box.x1 + 3 < b.x1 - 1) {
    x = box.x1 + 3 + hash(i, 11) * (b.x1 - 1 - box.x1 - 3);
  }
  return [x, Math.min(at(x), b.floor) - 0.5];
}

/** A cubic's point at u (one coordinate). */
const cub = (a: number, b: number, c: number, d: number, u: number) => { const v = 1 - u; return v * v * v * a + 3 * v * v * u * b + 3 * v * u * u * c + u * u * u * d; };

/** How high an arc rises above its higher end: with the distance it sails (a hop low, a sail across the pan high), lower for the dear. */
export function liftFor(dx: number, span: number, room: number, mass: number): number {
  const reach = Math.min(1, Math.max(0, Math.abs(dx) / Math.max(1, span)));
  return Math.max(4, room * Math.pow(reach, 0.6) * Math.max(0.5, 1 / Math.sqrt(Math.max(1, mass))));
}

/**
 * Every drawn ghost's arc: from its launch on the crest to its bead's top, a ballistic parabola whose
 * apex rises with the horizontal distance (lower for the dear), raised only as far as it must to clear
 * every surface on its way (the bays' crests, the pan's heap and columns) and the readouts, and never
 * above the ceiling: where a parabola cannot clear under it, a cubic whose shoulders steepen and whose
 * top flattens instead.
 */
function arcsOf(t: Targets, g: Ghosts): void {
  if (g.n === 0 || !t.bays[g.bay]) return;
  const W = Math.max(1, Math.ceil(t.width)) + 2;
  const surf = new Float32Array(W).fill(Infinity);
  const put = (x0: number, top: ArrayLike<number>) => { for (let k = 0; k < top.length; k++) { const x = x0 + k; if (x >= 0 && x < W) surf[x] = Math.min(surf[x]!, top[k]!); } };
  const tops = t.bays.map((b, m) => (b.mode === 'none' ? null : bayTop(t, m)));
  // A drift on its side is no surface seen from above: an arc may pass beside it at any height its
  // reach leaves clear, so each is tested as the body it is. (A drift's own arcs leave from its foot on
  // the wire, rightwards: its body is behind them.)
  tops.forEach((s, m) => { if (s && !t.bays[m]!.drift) put(s.x0, s.top); });
  const drifts = t.bays.filter((b, m) => b.drift && m !== g.bay).map((b) => b.drift!);
  const inDrift = (x: number, y: number) => {
    for (const d of drifts) {
      if (x > d.base + CLEAR || y < d.s0 || y > d.s0 + d.ds * (d.n - 1)) continue;
      const reach = crestAt(d, y);
      if (reach >= 2.5 && x >= d.base - reach - CLEAR) return true;
    }
    return false;
  };
  // The pan's heap or columns (not the plate's scatter, which arcs fly through like the sky).
  if (t.sky && t.mode !== 'plate') put(Math.round(t.sky.x0), t.sky.top);
  const boxes = t.bays.map((_, m) => readoutBox(t, m)).filter((b): b is NonNullable<typeof b> => b !== null);
  const panLeft = t.clock ? t.clock.x0 - PAD : t.width;
  // (On the plate every readout stands at its bay's top, under the nameplate: there the arcs may use the
  // field band up to its top over the bays too, or nothing high could pass a bay.)
  const ceil0 = (x: number) => (x < panLeft && t.mode !== 'plate' ? BAY_TOP - NAMEPLATE_GAP : t.fieldY + FIELD_GAP);
  // (On the plate a bay's dearest can rest above its nameplate's foot: an arc from one may start up there.)
  let reach = Infinity;
  const ceil = (x: number) => (x < panLeft ? Math.min(ceil0(x), reach) : ceil0(x));
  const span = Math.max(1, t.width - t.bays[0]!.x0);
  const own = tops[g.bay]!;
  const S = 32;
  for (let q = 0; q < g.n; q++) {
    const i = g.i[q]!;
    const [x0, y0] = launchOf(t, i, g.bay, own);
    const x3 = g.bx[q]!, y3 = g.by[q]! - g.br[q]!;
    const D = x3 - x0, hi = Math.min(y0, y3);
    reach = Infinity;
    reach = Math.min(ceil(x0) <= y0 ? Infinity : y0 - 6, ceil(x3) <= y3 ? Infinity : y3 - 6);
    const room = Math.max(4, hi - ceil((x0 + x3) / 2) - 2);
    const want = hi - liftFor(D, span, room, t.mass[i]!);
    // Misses of a cubic's controls: samples inside a surface, inside a readout (weighed as four, and
    // never a graze), or above the ceiling. The samples crowd toward both ends, where the arc meets
    // the crest it leaves and the surface it lands on.
    let boxHits = 0;
    const misses = (c: readonly number[]): [number, number] => {
      let hit = 0, over = 0;
      boxHits = 0;
      for (let s = 1; s < 2 * S - 1; s++) {
        // The first S - 1 crowd toward the ends; the rest are even.
        const u = s < S ? (1 - Math.cos((Math.PI * s) / S)) / 2 : (s - S + 0.5) / (S - 1), x = cub(x0, c[0]!, c[2]!, x3, u), y = cub(y0, c[1]!, c[3]!, y3, u);
        if (y < ceil(x) + CEIL_MARGIN) over++;
        if (Math.abs(x - x0) < END_FREE || Math.abs(x - x3) < g.br[q]! + END_FREE) continue;
        const xi = Math.round(x);
        if ((xi >= 0 && xi < W && y > surf[xi]! - CLEAR) || (drifts.length > 0 && inDrift(x, y))) hit++;
        for (const b of boxes) if (x >= b.x0 - 1 && x <= b.x1 + 1 && y >= b.y0 - 1 && y <= b.y1 + 1) { hit += 4; boxHits++; break; }
      }
      return [hit, over];
    };
    // First a ballistic path: the parabola through both ends whose apex is at `Ya` (its apex sits
    // nearer the higher end, so a grain leaving high falls away to a low landing, never runs flat).
    const ballistic = (Ya: number): number[] => {
      if (Math.abs(D) < 1) return [x0, Ya, x3, Ya];
      const s = Math.sqrt(Math.max(1e-6, y0 - Ya) / Math.max(1e-6, y3 - Ya)), xa = (x0 + s * x3) / (1 + s);
      const a = (y0 - Ya) / Math.max(1e-6, (x0 - xa) ** 2), xm = (x0 + x3) / 2, ym = y0 + 2 * a * (x0 - xa) * (xm - x0);
      return [x0 + (2 / 3) * (xm - x0), y0 + (2 / 3) * (ym - y0), x3 + (2 / 3) * (xm - x3), y3 + (2 / 3) * (ym - y3)];
    };
    // Then, where a parabola cannot clear (a shoulder at the start, a readout over the landing), a cubic
    // whose shoulders steepen and top flattens: controls at one height H, `alpha` of the way in.
    const flat = (alpha: number, H: number) => [x0 + alpha * D, H, x3 - alpha * D, H];
    let best: { c: number[]; hit: number; box: number } = { c: ballistic(want), hit: Infinity, box: 0 };
    search: {
      for (let Ya = want; ; Ya -= 3) {
        const c = ballistic(Ya), [hit, over] = misses(c);
        if (over > 0) break;
        if (hit < best.hit) best = { c, hit, box: boxHits };
        if (hit === 0) break search;
      }
      // A graze of a crest or two is better than a run along the ceiling with every other arc (a readout never).
      if (best.hit <= 2 && best.box === 0) break search;
      // (Down to vertical: the end controls straight over the ends, for a landing in a narrow slot.)
      for (const alpha of [0.2, 0.1, 0.03, 0]) {
        for (let H = Math.min(y0, y3); H > t.fieldY - 200; H -= 3) {
          const c = flat(alpha, H), [hit, over] = misses(c);
          if (over > 0) break;
          if (hit < best.hit) best = { c, hit, box: boxHits };
          if (hit === 0) break search;
        }
      }
      // Still in the way of something: a lower arc, under it.
      for (let Ya = want + 3; Ya < hi; Ya += 3) {
        const c = ballistic(Ya), [hit, over] = misses(c);
        if (over === 0 && hit === 0) { best = { c, hit, box: 0 }; break search; }
      }
      for (const alpha of [0.1, 0]) {
        for (let H = Math.min(y0, y3) + 3; H < Math.max(y0, y3); H += 3) {
          const c = flat(alpha, H), [hit, over] = misses(c);
          if (over === 0 && hit < best.hit) best = { c, hit, box: boxHits };
          if (over === 0 && hit === 0) break search;
        }
      }
      // A lob: over to above its landing, then straight down into it (a slot beside a readout).
      for (let H = Math.min(y0, y3) - 3; H > t.fieldY - 200; H -= 3) {
        const c = [x0 + 0.85 * D, H, x3, H], [hit, over] = misses(c);
        if (over > 0) break;
        if (hit < best.hit) best = { c, hit, box: boxHits };
        if (hit === 0) break search;
      }
    }
    // Nothing within the ceiling at all: the highest parabola that stays under it.
    if (best.hit === Infinity) {
      let Ya = hi - 1;
      while (Ya > want && misses(ballistic(Ya - 1))[1] === 0) Ya -= 1;
      best = { c: ballistic(Ya), hit: 0, box: 0 };
    }
    const o = q * 8, c = best.c;
    g.arc[o] = x0; g.arc[o + 1] = y0; g.arc[o + 2] = c[0]!; g.arc[o + 3] = c[1]!;
    g.arc[o + 4] = c[2]!; g.arc[o + 5] = c[3]!; g.arc[o + 6] = x3; g.arc[o + 7] = y3;
    let apex = Infinity;
    for (let s = 0; s <= S; s++) apex = Math.min(apex, cub(y0, c[1]!, c[3]!, y3, s / S));
    g.rise[q] = hi - apex;
  }
  // Where arcs run together, each takes a share of the ink, so their sum stays near BEAM_CAP: every arc
  // is laid on a 3 px grid, and its share follows how many others share its cells over its inked half.
  const C = 3, cols = Math.ceil(W / C) + 1, rows = Math.ceil((t.fieldY + t.fieldH + 40) / C) + 1;
  const count = new Uint16Array(cols * rows), mark = new Int32Array(cols * rows).fill(-1), cells: number[][] = [];
  const NS = 40;
  for (let q = 0; q < g.n; q++) {
    const mine: number[] = [], o = q * 8;
    for (let s = Math.floor(NS / 2); s <= NS; s++) {
      const u = s / NS, x = cub(g.arc[o]!, g.arc[o + 2]!, g.arc[o + 4]!, g.arc[o + 6]!, u), y = cub(g.arc[o + 1]!, g.arc[o + 3]!, g.arc[o + 5]!, g.arc[o + 7]!, u);
      const cx = Math.floor(x / C), cy = Math.floor(y / C);
      if (cx < 0 || cy < 0 || cx >= cols || cy >= rows) continue;
      const k = cy * cols + cx;
      if (mark[k] === q) continue;
      mark[k] = q; count[k]!++; mine.push(k);
    }
    cells.push(mine);
  }
  for (let q = 0; q < g.n; q++) {
    const mine = cells[q]!;
    let sum = 0;
    for (const k of mine) sum += count[k]!;
    const c = mine.length === 0 ? 1 : sum / mine.length;
    const a = c <= 1 ? ARC_PEAK : Math.min(ARC_PEAK, 1 - Math.pow(1 - BEAM_CAP, 1 / c));
    // A share too faint to draw is thinned instead: a fixed part of the bundle is drawn at the least
    // visible ink, the rest not at all, so the bundle's sum is the same and some strands still show.
    g.w[q] = a >= ARC_MIN ? a / ARC_PEAK : hash(g.i[q]!, 13) < a / ARC_MIN ? ARC_MIN / ARC_PEAK : 0;
  }
}
/** An arc's ink where it lands, before its share (the draw's light-scheme top; dark is a little higher), and the least drawn. */
const ARC_PEAK = 0.42, ARC_MIN = 0.12;

/** A ghost set's summary for the probe: `pan:142,bay1:237,edge:120`. */
export function ghostSummary(g: Ghosts | null): string {
  if (!g) return '';
  const parts = [`pan:${g.pan}`];
  for (const [m, c] of [...g.bays].sort((a, b) => a[0] - b[0])) parts.push(`bay${m}:${c}`);
  parts.push(`edge:${g.edge}`);
  return parts.join(',');
}

export function resetGhosts(): void { memo = null; strokesMemo = null; }

// ---- The stroke -----------------------------------------------------------------------------------

/** Each arc is drawn as this many pieces, its ink in this many steps; a bead's ring in RING_LEVELS. */
export const ARC_SEGS = 8, ARC_LEVELS = 16, RING_LEVELS = 8;

/** Along an arc its ink grows: faint where it leaves the crest, strongest where it lands. */
export const arcRamp = (u: number) => 0.1 + 0.9 * Math.pow(u, 1.25);

/**
 * The fan as strokes: every arc cut into ARC_SEGS cubic pieces (`seg`, 8 numbers each), each piece's
 * ink a step of ARC_LEVELS, and the pieces bucketed by ore and step (`arcAt[arcStart[b]..arcStart[b+1]]`,
 * b = ore * ARC_LEVELS + step - 1), so the whole fan is at most a few dozen strokes. Rings the same, by
 * ore and RING_LEVELS. With many steps and butt ends the grade has no visible joins.
 */
export interface GhostStrokes { seg: Float32Array; arcAt: Int32Array; arcStart: Int32Array; ringAt: Int32Array; ringStart: Int32Array }
let strokesMemo: { g: Ghosts; s: GhostStrokes } | null = null;

export function ghostStrokes(t: Targets, g: Ghosts, colours = 4): GhostStrokes {
  if (strokesMemo && strokesMemo.g === g) return strokesMemo.s;
  const K = ARC_SEGS, seg = new Float32Array(g.n * K * 8), lvl = new Int16Array(g.n * K);
  const P = (o: number, u: number, d: number) => cub(g.arc[o + d]!, g.arc[o + d + 2]!, g.arc[o + d + 4]!, g.arc[o + d + 6]!, u);
  const dP = (o: number, u: number, d: number) => {
    const v = 1 - u, a = g.arc;
    return 3 * (v * v * (a[o + d + 2]! - a[o + d]!) + 2 * v * u * (a[o + d + 4]! - a[o + d + 2]!) + u * u * (a[o + d + 6]! - a[o + d + 4]!));
  };
  const arcB = new Int32Array(g.n * K).fill(-1), ringB = new Int32Array(g.n);
  for (let q = 0; q < g.n; q++) {
    const i = g.i[q]!, o = q * 8, col = Math.min(colours - 1, t.c[i]!);
    // The dear a little stronger; a crowd shares its ink; past an edge the older fainter.
    const ink = g.w[q]! * g.a[q]! * (0.72 + 0.28 * Math.min(1, (t.mass[i]! - 1) / 3));
    for (let k = 0; k < K; k++) {
      const ua = k / K, ub = (k + 1) / K, h = (ub - ua) / 3, s = (q * K + k) * 8;
      for (let d = 0; d < 2; d++) {
        seg[s + d] = P(o, ua, d);
        seg[s + 2 + d] = P(o, ua, d) + h * dP(o, ua, d);
        seg[s + 4 + d] = P(o, ub, d) - h * dP(o, ub, d);
        seg[s + 6 + d] = P(o, ub, d);
      }
      const lv = Math.min(ARC_LEVELS, Math.round(ink * arcRamp((ua + ub) / 2) * ARC_LEVELS));
      lvl[q * K + k] = lv;
      if (lv > 0) arcB[q * K + k] = col * ARC_LEVELS + lv - 1;
    }
    ringB[q] = col * RING_LEVELS + Math.max(1, Math.min(RING_LEVELS, Math.round(g.a[q]! * Math.max(0.45, g.w[q]!) * RING_LEVELS))) - 1;
  }
  const sort = (keys: Int32Array, buckets: number) => {
    const start = new Int32Array(buckets + 1);
    for (const b of keys) if (b >= 0) start[b + 1]!++;
    for (let b = 0; b < buckets; b++) start[b + 1]! += start[b]!;
    const at = new Int32Array(start[buckets]!), fill = start.slice();
    keys.forEach((b, j) => { if (b >= 0) at[fill[b]!++] = j; });
    return { at, start };
  };
  const arcs = sort(arcB, colours * ARC_LEVELS), rings = sort(ringB, colours * RING_LEVELS);
  const s: GhostStrokes = { seg, arcAt: arcs.at, arcStart: arcs.start, ringAt: rings.at, ringStart: rings.start };
  strokesMemo = { g, s };
  return s;
}

/** The counts while the arcs show, in the field's small tracked capitals, each on a soft halo of the page. */
export function drawGhostLabels(c: Ctx2D, P: Paint, g: Ghosts): void {
  if (g.labels.length === 0 || typeof c.fillText !== 'function') return;
  c.save();
  c.font = `${CAPTION_PX}px 'Ioskeley Mono', ui-monospace, monospace`;
  (c as { letterSpacing?: string }).letterSpacing = `${CAPTION_TRACK}px`;
  c.textBaseline = 'alphabetic';
  for (const l of g.labels) {
    const m = typeof c.measureText === 'function' ? c.measureText(l.text) : null;
    const w = m && m.width > 0 ? m.width : captionW(l.text);
    const left = l.align === 'left' ? l.x : l.align === 'right' ? l.x - w : l.x - w / 2;
    c.fillStyle = rgba(P.t.page, P.dark ? 0.78 : 0.82);
    c.fillRect(left - 2, l.y - CAPTION_PX + 1, w + 4, CAPTION_PX + 2);
    c.fillStyle = P.t['ink.soft'];
    c.textAlign = l.align;
    c.fillText(l.text, l.x, l.y);
  }
  c.restore();
}
