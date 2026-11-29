// The time loupe (sieve-B §8): a one-dimensional fisheye on x only (Sarkar and
// Brown, distortion M - 1), 180 px wide, so a swarm's teeth and a dense
// column part while every height stays exact. And the nearest-grain rule the
// draw and the hover card share: Euclidean, in the loupe's distorted space,
// held while the pointer stays within HOLD px of it.
import { FIELD, HELD, JEWEL, MERGED, type Targets } from './store';
import { eachIn, nearest } from './grid';

export const LOUPE_R = 90;
/** The loupe's own canvas (draw.ts): this wide, moved only when the pointer leaves its middle, LOUPE_ZONE in from each edge. */
export const LOUPE_W = 480, LOUPE_ZONE = 120;
export const LOUPE_MAX = 6;
/** The loupe's ease: a critically damped spring, K 900. */
export const LOUPE_OMEGA = 30;
/** Keep the ringed grain while the pointer is this close to it. */
export const HOLD = 4;
/** Outside the loupe (a bay, the spine) a grain is found this close. */
export const REACH = 10;
/** The loupe's band, its slab and the dense pan's pane reach this far past the field's ends: the pan's own span, never over its gate. */
export const EDGE = 6;
/**
 * The dense pan's pane rings a bead only this far in from its edges: the target ring's radius (draw.ts
 * `RETICLE.r`, 15), its ticks' reach past it (`gap` 2.5 and `tick` 4) and 1.5 to spare, so the pane's edge
 * never runs through the reticle (at least the radius and 4, as ruled). A bead nearer an edge is shown, and is
 * ringed once the pointer brings it further in.
 */
export const PANE_CLEAR = 23;

/** How strongly the loupe magnifies at its focus: more where grains are dense. */
export function magnification(t: Targets): number {
  if (t.mode === 'when' || t.mode === 'strip') return Math.max(1, Math.min(LOUPE_MAX, 12 / Math.max(1.5, t.pitch)));
  if (t.mode === 'plate') return Math.max(1, Math.min(LOUPE_MAX, 1 + t.kept / 40));
  return 1;
}

/** x seen through a loupe at `fx` of magnification `m` (1: none). */
export function distort(x: number, fx: number, m: number): number {
  const u = (x - fx) / LOUPE_R;
  if (m <= 1 || u <= -1 || u >= 1) return x;
  const d = m - 1, a = Math.abs(u);
  return fx + Math.sign(u) * (((d + 1) * a) / (d * a + 1)) * LOUPE_R;
}

/** Whether a point is over the field band, where the loupe opens. */
export function inBand(t: Targets, x: number, y: number): boolean {
  const c = t.clock;
  if (!c || (t.mode !== 'when' && t.mode !== 'plate' && t.mode !== 'strip')) return false;
  return x >= c.x0 - EDGE && x <= c.x1 + EDGE && y >= t.fieldY - 8 && y <= t.fieldY + t.fieldH + 6;
}

// ---- The dense pan's loupe: every real grain of its span, as a bead (Note 4) ----------------
// Over the horizon the loupe magnifies its span uniformly and restacks every kept
// grain there from the floor in its own time column (the heap's columns, anchored
// to absolute time, so nothing reshuffles as the pointer moves), at the largest
// bead the window's tallest column allows. The draw and the pick both read this
// one layout, so they cannot disagree.

/** Bead pitches the loupe tries, largest first. */
export const REVEAL_PITCHES = [12, 10, 9, 8, 7, 6, 5, 4.5, 4, 3.5, 3, 2.5, 2, 1.5] as const;
/** Bead size within its pitch by token class. */
const REVEAL_SIZE = [0.62, 0.76, 0.88, 1] as const;

export interface Reveal {
  seq: number;
  fx: number;
  m: number;
  /** The window, in table px. */
  x0: number;
  x1: number;
  /** The bead pitch it chose. */
  pitch: number;
  n: number;
  i: Int32Array;
  x: Float32Array;
  y: Float32Array;
  r: Float32Array;
}

/** Whether the loupe reveals beads here: the dense pan arranged by time. */
export const revealing = (t: Targets) => t.horizon && t.mode === 'when' && t.clock !== null;

let cols: { seq: number; start: Int32Array; items: Int32Array; p: number; count: number } | null = null;

// The corpus by start, the later index first among equal starts: the order a column keeps within a
// lab. Start times are the corpus's (`at` is shared by every answer), so it is counted once a corpus,
// and the corpus comes newest first (lib/corpus.ts), so it is usually the indices reversed, unsorted.
let byStart: { at: Float64Array; n: number; order: Int32Array } | null = null;
function startOrder(t: Targets): Int32Array {
  if (byStart && byStart.at === t.at && byStart.n === t.n) return byStart.order;
  const n = t.n, at = t.at, order = new Int32Array(n);
  let newestFirst = true;
  for (let i = 1; i < n && newestFirst; i++) if (at[i]! > at[i - 1]!) newestFirst = false;
  for (let i = 0; i < n; i++) order[i] = n - 1 - i;
  if (!newestFirst) order.sort((a, b) => at[a]! - at[b]! || b - a);
  byStart = { at, n, order };
  return order;
}

/**
 * The kept by the heap's column, each column in its strata's order (the commonest lab lowest), then
 * start, then the later index. A lift can bring every grain to the pan while the pointer rests over
 * the field, so this is counted in the commit that redraws the list: a stable counting sort by
 * (column, lab) over the corpus's start order (`startOrder`), linear in the grains, not a sort per
 * column (about 3.5 ms at 20,000).
 */
function columnsOf(t: Targets) {
  if (cols && cols.seq === t.seq) return cols;
  const k = t.clock!, p = Math.max(0.5, t.pitch), count = Math.max(1, Math.ceil((k.x1 - k.x0) / p) + 1);
  const pan = t.strata.find((s) => s.key === 'pan');
  const rank = new Int32Array(8).fill(7);
  if (pan) for (let l = 0; l < pan.layers; l++) rank[pan.ore[l]!] = l;
  // A bucket is a column's lab: (column, rank) in that order, eight ranks a column. It runs once an
  // answer, cold, so the arrays it walks are read into locals.
  const n = t.n, F = t.f, X = t.x, AT = t.at, OF = t.c, x0 = k.x0, t0 = k.t0, w = k.x1 - k.x0, span = k.t1 - k.t0 || 1, last = count - 1;
  const bucketOf = new Int32Array(n).fill(-1), start = new Int32Array(count + 1), slot = new Int32Array(count * 8 + 1);
  for (let i = 0; i < n; i++) {
    const f = F[i]!;
    if (!(f & FIELD) || f & HELD || !(f & (MERGED | JEWEL))) continue;
    // A jewel is moved off its column to float: it goes back to its time's column here.
    const x = f & JEWEL ? x0 + ((AT[i]! - t0) / span) * w : X[i]!;
    const c = Math.max(0, Math.min(last, Math.floor((x - x0) / p)));
    const b = c * 8 + rank[OF[i]!]!;
    bucketOf[i] = b; start[c + 1]!++; slot[b + 1]!++;
  }
  for (let c = 0; c < count; c++) start[c + 1]! += start[c]!;
  for (let b = 0, nb = count * 8; b < nb; b++) slot[b + 1]! += slot[b]!;
  const items = new Int32Array(start[count]!), order = startOrder(t), m = order.length;
  for (let q = 0; q < m; q++) {
    const i = order[q]!, b = bucketOf[i]!;
    if (b >= 0) items[slot[b]!++] = i;
  }
  cols = { seq: t.seq, start, items, p, count };
  return cols;
}

let revealMemo: Reveal | null = null;

/** The loupe's beads at focus `fx`, magnification `m` (one layout for the draw and the pick). */
export function reveal(t: Targets, fx: number, m: number): Reveal {
  if (revealMemo && revealMemo.seq === t.seq && revealMemo.fx === fx && revealMemo.m === m) return revealMemo;
  const k = t.clock!, C = columnsOf(t), p = C.p;
  const half = LOUPE_R / m, cw = p * m;
  const c0 = Math.max(0, Math.floor((fx - half - k.x0) / p)), c1 = Math.min(C.count - 1, Math.floor((fx + half - k.x0) / p));
  // The tallest column near the window (a little beyond it, so the size holds as the pointer moves).
  let tallest = 1;
  for (let c = Math.max(0, c0 - 2); c <= Math.min(C.count - 1, c1 + 2); c++) tallest = Math.max(tallest, C.start[c + 1]! - C.start[c]!);
  const room = t.fieldH - 3;
  let bp: number = REVEAL_PITCHES[REVEAL_PITCHES.length - 1]!, per = 1, rp = bp;
  for (const q of REVEAL_PITCHES) {
    const pr = Math.max(1, Math.floor(cw / q)), lift = rowPitch(q, cw / pr);
    if ((Math.ceil(tallest / pr) - 1) * lift + q <= room) { bp = q; per = pr; rp = lift; break; }
    if (q === REVEAL_PITCHES[REVEAL_PITCHES.length - 1]) { bp = q; per = pr; rp = lift; }
  }
  // The pane is clamped to the pan's own span (EDGE past the field's ends): near an end the magnified
  // columns that would lie past it are not shown there, and come into view as the pointer nears them.
  const floorY = t.fieldY + t.fieldH, gap = bp >= 4 ? 1.2 : 0.5, x0 = Math.max(fx - LOUPE_R, k.x0 - EDGE), x1 = Math.min(fx + LOUPE_R, k.x1 + EDGE);
  let n = 0;
  for (let c = c0; c <= c1; c++) n += C.start[c + 1]! - C.start[c]!;
  const out: Reveal = { seq: t.seq, fx, m, x0, x1, pitch: bp, n: 0, i: new Int32Array(n), x: new Float32Array(n), y: new Float32Array(n), r: new Float32Array(n) };
  const rows = Math.max(1, Math.floor((room - bp) / rp) + 1);
  for (let c = c0; c <= c1; c++) {
    const left = fx + (k.x0 + c * p - fx) * m, slot = cw / per;
    for (let q = C.start[c]!, j = 0; q < C.start[c + 1]!; q++, j++) {
      const i = C.items[q]!, row = Math.min(rows - 1, Math.floor(j / per));
      const x = left + revealSlot(j % per, row) * slot;
      if (x < x0 || x > x1) continue;
      out.i[out.n] = i;
      out.x[out.n] = x;
      out.y[out.n] = floorY - bp / 2 - row * rp;
      out.r[out.n] = Math.max(0.5, ((bp - gap) / 2) * REVEAL_SIZE[t.size[i]! & 3]!);
      out.n++;
    }
  }
  revealMemo = out;
  return out;
}

/**
 * Where the k-th bead of a row sits across its column, in slots from the column's left edge: odd
 * rows are shifted half a slot (offset packing, as beads settle), so a row's beads rest in the
 * hollows of the row under it. The shift is the same in every column, so columns keep to time.
 */
export const revealSlot = (k: number, row: number): number => k + 0.5 + (row % 2 === 1 ? 0.5 : 0);

/**
 * The rise between rows of beads of pitch q set `slot` apart across: offset rows nest, so a bead
 * clears the two it rests on by its pitch (√(q² − (slot/2)²)), and never less than half a pitch,
 * so a bead also clears the one two rows down.
 */
export function rowPitch(q: number, slot: number): number {
  const h = slot / 2;
  return h >= q ? q / 2 : Math.max(q / 2, Math.sqrt(q * q - h * h));
}

/** Where the field shows grain i to a pointer at (px, py): through the loupe's reveal, its fisheye, or at rest. */
export function shownAt(t: Targets, i: number, px: number, py: number): [number, number, number] {
  if (px >= 0 && inBand(t, px, py)) {
    if (revealing(t)) {
      const r = reveal(t, px, magnification(t));
      for (let q = 0; q < r.n; q++) if (r.i[q] === i) return [r.x[q]!, r.y[q]!, r.r[q]!];
    }
    return [distort(t.x[i]!, px, magnification(t)), t.y[i]!, t.r[i]!];
  }
  return [t.x[i]!, t.y[i]!, t.r[i]!];
}

const underSolid = (t: Targets, x: number, y: number) => t.solids.some((s) => x > s.x0 && x < s.x1 && y > s.y0 && y < s.y1);

let memo = { seq: -1, x: NaN, y: NaN, hot: -1 };
let held = { seq: -1, i: -1 };

/** The grain the pointer picks, or -1. Cached per (answer, point), so the draw and the card agree. */
export function pick(t: Targets, x: number, y: number): number {
  if (memo.seq === t.seq && memo.x === x && memo.y === y) return memo.hot;
  const hot = find(t, x, y);
  memo = { seq: t.seq, x, y, hot };
  held = { seq: t.seq, i: hot };
  return hot;
}

function find(t: Targets, x: number, y: number): number {
  const g = t.grid;
  if (!g || x < 0 || y < 0 || underSolid(t, x, y)) return -1;
  if (inBand(t, x, y) && revealing(t)) {
    const r = reveal(t, x, magnification(t));
    let best = -1, bestD = LOUPE_R * LOUPE_R;
    const in0 = r.x0 + PANE_CLEAR, in1 = r.x1 - PANE_CLEAR;
    for (let q = 0; q < r.n; q++) {
      if (r.x[q]! < in0 || r.x[q]! > in1) continue;
      const dx = r.x[q]! - x, dy = r.y[q]! - y, d = dx * dx + dy * dy;
      if (held.seq === t.seq && r.i[q] === held.i && d <= HOLD * HOLD) return held.i;
      if (d < bestD || (d === bestD && r.i[q]! < best)) { bestD = d; best = r.i[q]!; }
    }
    return best;
  }
  if (inBand(t, x, y)) {
    const m = magnification(t);
    // The last grain stays while the pointer is within HOLD px of where the loupe shows it.
    if (held.seq === t.seq && held.i >= 0 && held.i < t.n && t.f[held.i]! & FIELD) {
      const dx = distort(t.x[held.i]!, x, m) - x, dy = t.y[held.i]! - y;
      if (dx * dx + dy * dy <= HOLD * HOLD) return held.i;
    }
    // The loupe is the pan's: over its band it finds a grain of the pan's field, never one a bay holds
    // (a bay's crest jewel can lie within LOUPE_R of the field's left edge; it is found over its bay).
    let best = -1, bestD = LOUPE_R * LOUPE_R;
    eachIn(g, x - LOUPE_R, t.fieldY - 8, x + LOUPE_R, t.fieldY + t.fieldH + 8, (i) => {
      if (!(t.f[i]! & FIELD)) return;
      const dx = distort(t.x[i]!, x, m) - x, dy = t.y[i]! - y, d = dx * dx + dy * dy;
      if (d < bestD || (d === bestD && i < best)) { bestD = d; best = i; }
    });
    return best;
  }
  return nearest(g, x, y, REACH);
}

/** For tests. */
export function resetLens() {
  cols = null; revealMemo = null;
  memo = { seq: -1, x: NaN, y: NaN, hot: -1 };
  held = { seq: -1, i: -1 };
}
