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
import { HELD, type Targets } from './store';
import { crestAt, skyAt } from './strata';
import { xOf } from './clock';
import { PAD } from '../table';
import { rgba, type Paint } from './palette';
import type { Ctx2D } from '../../app.contract.d.ts';

/** A bay hovered shows at most this many arcs, sampled across where they go. */
export const GHOSTS = 200;
/** How far outside the clock a gutter bead starts, and how far it stays from the gutter's outer edge. */
const EDGE_IN = 3, EDGE_OUT = 4;
/** A ghost bead's radius by token size class; the gutter's beads, their pitch across and up. */
export const BEAD_R = [2, 2.15, 2.3, 2.5] as const;
export const GUTTER_R = 2, GUTTER_PITCH = 4.2, GUTTER_ROW = 3.8;
/** The gutter's talus stands at most this share of the field band, its outer column this share of its inner. */
const TALUS_H = 0.5, TALUS_TOE = 0.4;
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
 * left (78 px on the plate), 14 px tall from `readY`. Arcs keep out of it.
 */
export function readoutBox(t: Targets, m: number): { x0: number; x1: number; y0: number; y1: number } | null {
  const b = t.bays[m];
  if (!b || b.mode === 'none') return null;
  const w = b.x1 - b.x0, span = b.drift || t.mode === 'plate' ? Math.min(w, 78) : w * 0.72;
  return { x0: b.x0, x1: b.x0 + 2 + span, y0: b.readY - 1, y1: b.readY + 15 };
}

/**
 * A landing in a bay: on the plate its drift's edge at the grain's height, else on its pile's
 * surface (clear of its readout where the pile allows). Returns the landing and the bead's centre.
 */
function inBay(t: Targets, i: number, m: number, r: number): [number, number, number, number] {
  const b = t.bays[m];
  if (!b) return [t.x[i]!, t.y[i]!, t.x[i]!, t.y[i]!];
  if (b.drift) {
    const y = plateHeight(t, t.cost[i]!), x = b.drift.base - crestAt(b.drift, y) - 1.5;
    return [x, y, x - r + 0.5, y];
  }
  // On the pile itself: where its surface stands above the floor, right of the readout if any of it is.
  let lo = -1, hi = -1;
  for (let k = 0; k < b.sky.top.length; k++) if (b.sky.top[k]! < b.floor - 0.5) { if (lo < 0) lo = k; hi = k; }
  let a = lo < 0 ? b.x0 : b.sky.x0 + lo;
  const z = lo < 0 ? b.x1 : b.sky.x0 + hi, box = readoutBox(t, m);
  if (box && box.x1 + 2 < z - 2 && skyAt(b.sky, box.x1, b.floor) > box.y0) a = Math.max(a, box.x1 + 2);
  const x = a + (0.08 + 0.84 * hash(i, 5)) * (z - a), y = skyAt(b.sky, x, b.floor) - 1;
  return [x, y, x, y - r + 0.5];
}

/** The gutter's columns, and how many beads its talus holds (on the plate, where they keep their heights, a third more). */
function gutterOf(t: Targets): { cols: number; rows: number; cap: number } {
  const usable = PAD - EDGE_IN - EDGE_OUT;
  const cols = Math.max(1, Math.floor((usable - 2 * GUTTER_R) / GUTTER_PITCH) + 1);
  const rows = Math.max(2, Math.floor((TALUS_H * t.fieldH) / GUTTER_ROW));
  let cap = 0;
  for (let c = 0; c < cols; c++) cap += talusRows(rows, c, cols);
  return { cols, rows, cap: t.mode === 'plate' ? Math.round(1.3 * cap) : cap };
}
const talusRows = (rows: number, c: number, cols: number) => Math.max(1, Math.round(rows * (1 - (1 - TALUS_TOE) * (cols === 1 ? 0 : c / (cols - 1)))));

/**
 * Beyond a clock's edge (side -1 before it, 1 after): the drawn landings there, nearest in time
 * first, as a talus of beads leaning on the edge. Column by column outward, each from the floor up,
 * so the order in time runs outward; the older fainter. On the plate each keeps its cost height
 * (moving up only to clear another in its column), so the gutter shows a faint column.
 */
function gutterTalus(t: Targets, g: Ghosts, qs: number[], side: number): void {
  const k = t.clock!, n = qs.length;
  if (n === 0) return;
  const { cols, rows } = gutterOf(t);
  const floorY = t.fieldY + t.fieldH;
  const edge = side < 0 ? k.x0 - EDGE_IN - GUTTER_R : k.x1 + EDGE_IN + GUTTER_R;
  const colX = (c: number) => edge + side * c * GUTTER_PITCH;
  // The talus: the lowest height whose columns hold them all.
  let h = 1;
  const heights = (H: number) => Array.from({ length: cols }, (_, c) => talusRows(H, c, cols));
  while (h < rows && heights(h).reduce((s, v) => s + v, 0) < n) h++;
  const per = heights(h);
  const plate = t.mode === 'plate' && t.plate;
  // On the plate the rings may overlap a little where costs crowd (centres 2.2 px apart, never one pixel).
  const placed: [number, number][] = [], span = (cols - 1) * GUTTER_PITCH, near = 2.2;
  let c = 0, row = 0;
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
      if (row >= per[c]! && c < cols - 1) { c++; row = 0; }
      x = colX(c);
      y = floorY - GUTTER_R - 0.5 - row * GUTTER_ROW;
    }
    row++;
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
  if (unpriced.length === 0 || priced.length === 0) return (priced.length > 0 ? priced : unpriced).slice(0, k);
  const share = unpriced.length / list.length;
  const u = k >= 2 ? Math.min(unpriced.length, k - 1, Math.max(1, Math.round(k * share))) : Math.round(share);
  const p = Math.min(priced.length, k - u);
  return [...priced.slice(0, p), ...unpriced.slice(0, k - p)];
}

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
    bx: f32(), by: f32(), br: f32(), pan, edge, early: 0, late: 0, bays, labels: [],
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
      // In rows across the column's top, the heaviest lowest; a crowd overlaps rather than towers (a cap of 14 px at most).
      const j = onTop.get(box) ?? 0;
      onTop.set(box, j + 1);
      const perRow = Math.max(1, Math.floor((hi - lo + 2) / (2 * GUTTER_R + 0.6))), rowsAll = Math.ceil((boxN.get(box) ?? 1) / perRow);
      const pitch = Math.min(2 * GUTTER_R * 0.9, 14 / Math.max(1, rowsAll - 1)), row = Math.floor(j / perRow);
      const x = Math.min(hi, lo + ((j % perRow) + (row % 2 ? 0.9 : 0.5)) * ((hi - lo) / perRow));
      const y = (t.sky ? skyAt(t.sky, x, floorY) : floorY) - 1;
      land(x, y, x, y - r + 0.5 - row * pitch);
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
      const y = Math.max(t.fieldY + CAPTION_PX + 1, top - 5);
      g.labels.push(side < 0
        ? { text, x: k.x0 - PAD + 2, y, align: 'left', to: -1 }
        : { text, x: k.x1 + PAD - 2, y, align: 'right', to: -1 });
    }
  }
  memo = g;
  return g;
}

/** A ghost set's summary for the probe: `pan:142,bay1:237,edge:120`. */
export function ghostSummary(g: Ghosts | null): string {
  if (!g) return '';
  const parts = [`pan:${g.pan}`];
  for (const [m, c] of [...g.bays].sort((a, b) => a[0] - b[0])) parts.push(`bay${m}:${c}`);
  parts.push(`edge:${g.edge}`);
  return parts.join(',');
}

export function resetGhosts(): void { memo = null; }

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
