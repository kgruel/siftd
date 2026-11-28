// Ghost arcs (Note 8): where a bay's grains would really go were its mesh lifted.
// The sift routes each held grain (`Targets.route`): to the next mesh downstream
// that would hold it too, or to the pan. Here each of a bay's 200 heaviest gets
// its landing: on that bay's pile or crest; or in the pan as it is arranged now
// (WHEN at its true time on the surface there, PLATE at its time and cost, the
// compartments on top of its own, or a new-strata zone). A grain outside the
// pan's clock lands in the gutter beyond that edge, spread by how far outside it
// is, never on the edge itself. Computed once per answer and bay, when hovered.
import { HELD, type Targets } from './store';
import { crestAt, skyAt } from './strata';
import { xOf } from './clock';

/** A bay hovered shows at most this many arcs, the heaviest. */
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
  const x = b.x0 + (0.1 + 0.8 * hash(i, 5)) * (b.x1 - b.x0);
  return [x, skyAt(b.sky, x, b.floor) - 1];
}

/** Every held grain of `bay`, its route, and the landings of the heaviest GHOSTS. Memoised per answer. */
export function ghostsOf(t: Targets, bay: number): Ghosts {
  if (memo && memo.seq === t.seq && memo.bay === bay) return memo;
  const all: number[] = [];
  let pan = 0, edge = 0;
  const bays = new Map<number, number>();
  const k = t.clock;
  for (let i = 0; i < t.n; i++) {
    if (t.bay[i] !== bay || !(t.f[i]! & HELD)) continue;
    all.push(i);
    const to = t.route[i]!;
    if (to >= 0) bays.set(to, (bays.get(to) ?? 0) + 1);
    else {
      pan++;
      if (k && (t.mode === 'when' || t.mode === 'plate') && t.at[i]! > 0 && (t.at[i]! < k.t0 || t.at[i]! > k.t1)) edge++;
    }
  }
  all.sort((a, b) => t.mass[b]! - t.mass[a]! || a - b);
  const pick = all.slice(0, GHOSTS), n = pick.length;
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
    const scale = Math.max(3_600_000, (k.t1 - k.t0) * 0.35);
    for (const side of [-1, 1]) {
      const these = out.filter((o) => o.side === side).sort((a, b) => a.d - b.d || a.q - b.q);
      let lastX = NaN, row = 0;
      for (const o of these) {
        const u = 1 - Math.exp(-o.d / scale);
        const reach = EDGE_IN + u * (GUTTER_W - EDGE_IN - EDGE_OUT);
        const x = side < 0 ? k.x0 - reach : k.x1 + reach;
        // Two on one pixel stack a row up instead.
        row = Math.round(x) === Math.round(lastX) ? row + 1 : 0;
        lastX = x;
        g.x[o.q] = x;
        const base = g.y[o.q]! >= 0 ? g.y[o.q]! : floorY - 1;
        g.y[o.q] = base - row * 2.5;
        // The arc fades toward the edge: the further outside, the fainter.
        g.a[o.q] = 1 - 0.6 * u;
      }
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
