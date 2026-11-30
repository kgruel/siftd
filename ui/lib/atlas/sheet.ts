// What the sheet keeps of a survey once it has loaded, made once a survey (keyed by the atlas's `seq`) and
// shared by the draw and the sources: the relief, the hit grid, the cost steps, and the map from each point
// to the conversation it is in the corpus (so the sift's flags reach a grain without a lookup by id).
import { buildGrid, nearest, eachIn, type Grid as HitGrid } from '../field/grid';
import { HELD, type Targets } from '../field/store';
import { pointsOf, type AtlasData } from './data';
import { reliefOf, windowLines, type Lines, type Relief } from './relief';

export interface Survey {
  seq: number;
  relief: Relief;
  /** The points in a hit grid over the sheet (sheet units, 16 a cell). */
  hits: HitGrid;
  /** The time it took to make (ms), for the budget. */
  ms: number;
}

let kept: Survey | null = null;

/** The survey's sheet, made on first ask. `now` is the draw's clock (the module reads none of its own). */
export function surveyOf(a: AtlasData, now = 0, after = now): Survey {
  if (kept && kept.seq === a.seq) return kept;
  const relief = reliefOf(a.seq, a.x, a.y, a.n, a.cluster, { x0: a.extent.cx - a.extent.hx, y0: a.extent.cy - a.extent.hy, x1: a.extent.cx + a.extent.hx, y1: a.extent.cy + a.extent.hy });
  const hits = buildGrid(a.x, a.y, new Float32Array(a.n), a.n, 1000, 1000, () => true);
  kept = { seq: a.seq, relief, hits, ms: Math.max(0, after - now) };
  return kept;
}

// ---- The window's contours, made when the view settles zoomed in ---------------------------------------

let windowed: { key: string; lines: Lines } | null = null;
/** Zoomed in past this, the settled view's window is contoured afresh at its own scale. */
export const WINDOW_ZOOM = 2.5;

/** The contours for a settled view's window (sheet box and px a unit), made once a settled view. */
export function windowOf(a: AtlasData, s: Survey, x0: number, y0: number, x1: number, y1: number, unitPx: number): Lines {
  const key = `${a.seq}|${x0.toFixed(2)}|${y0.toFixed(2)}|${x1.toFixed(2)}|${y1.toFixed(2)}|${unitPx.toFixed(4)}`;
  if (windowed && windowed.key === key) return windowed.lines;
  const lines = windowLines(s.relief, a.x, a.y, a.n, x0, y0, x1, y1, unitPx);
  windowed = { key, lines };
  return lines;
}
export const windowKept = (): Lines | null => windowed?.lines ?? null;

// ---- Points and the sift ------------------------------------------------------------------------------

const backs = new WeakMap<readonly string[], { seq: number; of: Int32Array }>();

/** For each point, its conversation's index in the corpus (the field's `Targets`), or -1 when the corpus lacks it. */
export function corpusOf(a: AtlasData, t: Targets): Int32Array {
  const hit = backs.get(t.ids);
  if (hit && hit.seq === a.seq) return hit.of;
  const at = pointsOf(a, t.ids);
  const of = new Int32Array(a.n).fill(-1);
  for (let i = 0; i < at.length; i++) if (at[i]! >= 0) of[at[i]!] = i;
  backs.set(t.ids, { seq: a.seq, of });
  return of;
}

/** Whether the sift keeps point p (everything is kept before the sift has answered; a point the corpus lacks is held). */
export function keeps(t: Targets | undefined, of: Int32Array | null, p: number): boolean {
  if (!t || !of) return true;
  const i = of[p]!;
  return i >= 0 && !(t.f[i]! & HELD);
}

// ---- Cost steps ---------------------------------------------------------------------------------------
// A grain's size steps with its cost, as mass does on the pan: four steps by the priced costs' 40th, 75th
// and 93rd percentiles; an unpriced grain is hollow (its cost is not known, which is not small).

const steps = new WeakMap<Float32Array, Uint8Array>();
export const UNPRICED = 255;
export function costSteps(cost: Float32Array): Uint8Array {
  const hit = steps.get(cost);
  if (hit) return hit;
  const priced: number[] = [];
  for (let i = 0; i < cost.length; i++) if (Number.isFinite(cost[i]!)) priced.push(cost[i]!);
  priced.sort((p, q) => p - q);
  const q = (f: number) => priced[Math.min(priced.length - 1, Math.floor(priced.length * f))] ?? 0;
  const c0 = q(0.4), c1 = q(0.75), c2 = q(0.93);
  const out = new Uint8Array(cost.length);
  for (let i = 0; i < cost.length; i++) {
    const v = cost[i]!;
    out[i] = !Number.isFinite(v) ? UNPRICED : v >= c2 ? 3 : v >= c1 ? 2 : v >= c0 ? 1 : 0;
  }
  steps.set(cost, out);
  return out;
}

// ---- The pick ------------------------------------------------------------------------------------------

/** The point nearest a sheet position within `reach` sheet units, the kept preferred over the held within it. */
export function pickNear(s: Survey, x: number, y: number, reach: number, isKept: (p: number) => boolean): number {
  let best = -1, bestD = Infinity, bestKept = false;
  eachIn(s.hits, x - reach, y - reach, x + reach, y + reach, (p) => {
    const dx = s.hits.x[p]! - x, dy = s.hits.y[p]! - y, d = dx * dx + dy * dy;
    if (d > reach * reach) return;
    const k = isKept(p);
    if ((k && !bestKept) || (k === bestKept && (d < bestD || (d === bestD && p < best)))) { best = p; bestD = d; bestKept = k; }
  });
  return best;
}
export { nearest };
