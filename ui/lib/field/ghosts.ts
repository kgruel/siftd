// Ghost arcs (Note 8): where a bay's grains would really go were its mesh lifted.
// The sift routes each held grain (`Targets.route`): to the next mesh downstream
// that would hold it too, or to the pan. Up to 200 are drawn, a sample across
// those destinations in proportion to how many go to each (every destination at
// least one; within one the heaviest first, its unpriced never left out), and
// each gets its landing: on that bay's pile or crest; or in the pan as it is arranged now
// (WHEN at its true time on the surface there, PLATE at its time and cost, the
// compartments on top of its own, or a new-strata zone). A grain outside the
// pan's clock lands in the gutter beyond that edge, spread by how far outside it
// is, never on the edge itself. Computed once per answer and bay, when hovered.
import { HELD, type Targets } from './store';
import { crestAt, skyAt } from './strata';
import { xOf } from './clock';

/** A bay hovered shows at most this many arcs, sampled across where they go. */
export const GHOSTS = 200;
/** The pan's gutter each side of the clock (table.ts's PAD), and how far inside it a landing stays. */
const GUTTER_W = 28, EDGE_IN = 3, EDGE_OUT = 4;

export interface Ghosts {
  seq: number;
  bay: number;
  n: number;
  /** The grain, its landing and the arc's ink (fading toward an edge). */
  i: Int32Array;
  x: Float32Array;
  y: Float32Array;
  a: Float32Array;
  /** Where it goes: a bay's mesh index, or -1 the pan. */
  to: Int16Array;
  /** Of all the bay holds (not only the drawn), how many go to the pan, past its clock's edges, and to each bay. */
  pan: number;
  edge: number;
  bays: Map<number, number>;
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

/** A landing in a bay: its drift's edge at the grain's height on the plate, else its pile's surface. */
function inBay(t: Targets, i: number, m: number): [number, number] {
  const b = t.bays[m];
  if (!b) return [t.x[i]!, t.y[i]!];
  if (b.drift) {
    const y = plateHeight(t, t.cost[i]!);
    return [b.drift.base - crestAt(b.drift, y) - 1.5, y];
  }
  // On the pile itself: where its surface stands above the floor.
  let lo = -1, hi = -1;
  for (let k = 0; k < b.sky.top.length; k++) if (b.sky.top[k]! < b.floor - 0.5) { if (lo < 0) lo = k; hi = k; }
  const a = lo < 0 ? b.x0 : b.sky.x0 + lo, z = lo < 0 ? b.x1 : b.sky.x0 + hi;
  const x = a + (0.08 + 0.84 * hash(i, 5)) * (z - a);
  return [x, skyAt(b.sky, x, b.floor) - 1];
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
  const shares = allocate(dests.map((d) => byDest.get(d)!.length), GHOSTS);
  const pick = dests.flatMap((d, j) => pickOf(t, byDest.get(d)!, shares[j]!));
  pick.sort((a, b) => t.mass[b]! - t.mass[a]! || a - b);
  const n = pick.length;
  const g: Ghosts = {
    seq: t.seq, bay, n, i: Int32Array.from(pick), x: new Float32Array(n), y: new Float32Array(n), a: new Float32Array(n).fill(1), to: new Int16Array(n), pan, edge, bays,
  };
  const floorY = t.fieldY + t.fieldH - 1;
  // Past an edge: sorted by how far outside, so the spread is monotone and none share a pixel.
  const out: { q: number; d: number; side: number }[] = [];
  let fresh = 0;
  for (let q = 0; q < n; q++) {
    const i = pick[q]!, to = t.route[i]!;
    g.to[q] = to;
    if (to >= 0) { [g.x[q], g.y[q]] = inBay(t, i, to); continue; }
    if (!k) { g.x[q] = t.x[i]!; g.y[q] = floorY; continue; }
    if (t.mode === 'when' || t.mode === 'plate') {
      const at = t.at[i]! > 0 ? t.at[i]! : k.t0;
      const y = t.mode === 'plate' && t.plate ? plateHeight(t, t.cost[i]!) : -1;
      if (at < k.t0 || at > k.t1) { out.push({ q, d: at < k.t0 ? k.t0 - at : at - k.t1, side: at < k.t0 ? -1 : 1 }); g.y[q] = y; continue; }
      const x = xOf(k, at);
      g.x[q] = x;
      g.y[q] = y >= 0 ? y : t.sky ? skyAt(t.sky, x, floorY) - 1 : floorY;
      continue;
    }
    // The compartments: on top of its own, or in a tidy zone of new strata right of the last.
    const box = t.facet[i]!;
    if (box >= 0 && box * 2 + 1 < t.boxes.length) {
      const x = t.boxes[box * 2]! + (0.12 + 0.76 * hash(i, 7)) * t.boxes[box * 2 + 1]!;
      g.x[q] = x;
      g.y[q] = (t.sky ? skyAt(t.sky, x, floorY) : floorY) - 1;
    } else {
      const j = fresh++;
      g.x[q] = t.freshX + (j % 6) * 3.5;
      g.y[q] = floorY - 1.5 - Math.floor(j / 6) * 3.5;
    }
  }
  if (out.length > 0 && k) {
    // Beyond an edge the gutter takes them as a small pile: columns outward by how far outside each
    // is (nearest at the clock's edge), a few to a column, so the spread is monotone and no two share a pixel.
    const usable = GUTTER_W - EDGE_IN - EDGE_OUT, taken = new Set<string>();
    for (const side of [-1, 1]) {
      const these = out.filter((o) => o.side === side).sort((a, b) => a.d - b.d || a.q - b.q);
      const per = Math.max(1, Math.ceil(these.length / (usable + 1))), cols = Math.max(1, Math.ceil(these.length / per));
      these.forEach((o, r) => {
        const col = Math.floor(r / per), u = cols === 1 ? 0 : col / (cols - 1);
        const x = side < 0 ? k.x0 - EDGE_IN - u * usable : k.x1 + EDGE_IN + u * usable;
        let y = g.y[o.q]! >= 0 ? g.y[o.q]! : floorY - 1;
        while (taken.has(`${Math.round(x)},${Math.round(y)}`)) y -= 2.5;
        taken.add(`${Math.round(x)},${Math.round(y)}`);
        g.x[o.q] = x;
        g.y[o.q] = y;
        // The arc fades toward the edge: the further outside, the fainter.
        g.a[o.q] = 1 - 0.6 * u;
      });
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
