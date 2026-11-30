// What the sheet keeps of a survey once it has loaded, made once a survey (keyed by the atlas's `seq`) and
// shared by the draw and the sources: the relief, the hit grid, the cost steps, and the map from each point
// to the conversation it is in the corpus (so the sift's flags reach a grain without a lookup by id).
import { buildGrid, nearest, eachIn, type Grid as HitGrid } from '../field/grid';
import { HELD, type Targets } from '../field/store';
import { pointsOf, type AtlasData } from './data';
import { linesAt, reliefOf, sampleAt, sigmaOf, zoomMaxOf, type Lines, type Relief } from './relief';
import { COLLAR, fitScale, mapRect, toSheetX, toSheetY, type View } from './view';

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

// ---- The ground as cut for a view, made when the view settles ------------------------------------------
// The ground is sampled at the survey's cell halved (or doubled) to 6 to 12 px on screen (relief.ts `sampleAt`),
// over the settled view and half a view round it (so a short pan needs nothing new), on the grid anchored at the
// sheet's origin. While the hand moves, the last cut is drawn where it covers the view, else the whole survey's
// cut at the whole sheet.

export interface Cut { key: string; lines: Lines; x0: number; y0: number; x1: number; y1: number; sample: number }
const cuts: Cut[] = [];

/** The ground cut for a view (cached: the last four). */
export function cutFor(a: AtlasData, s: Survey, v: View): Cut {
  const r = s.relief, sample = sampleAt(r.cell, v.k);
  const w = v.w / v.k, h = v.h / v.k, step = 8 * sample, e = a.extent, m = 3 * r.sigma;
  const x0 = Math.max(Math.floor((e.cx - e.hx - m) / step) * step, Math.floor((v.cx - w) / step) * step);
  const x1 = Math.min(Math.ceil((e.cx + e.hx + m) / step) * step, Math.ceil((v.cx + w) / step) * step);
  const y0 = Math.max(Math.floor((e.cy - e.hy - m) / step) * step, Math.floor((v.cy - h) / step) * step);
  const y1 = Math.min(Math.ceil((e.cy + e.hy + m) / step) * step, Math.ceil((v.cy + h) / step) * step);
  const key = `${a.seq}|${sample}|${x0}|${y0}|${x1}|${y1}`;
  const hit = cuts.find((c) => c.key === key);
  if (hit) return hit;
  const cut: Cut = { key, lines: linesAt(r, a.x, a.y, a.n, sample, x0, y0, x1, y1), x0, y0, x1, y1, sample };
  cuts.unshift(cut);
  if (cuts.length > 4) cuts.pop();
  return cut;
}
/** Whether a cut covers a view's map. */
export const covers = (c: Cut, v: View): boolean => {
  const r = mapRect(v.w, v.h);
  return toSheetX(v, r.x0) >= c.x0 && toSheetX(v, r.x1) <= c.x1 && toSheetY(v, r.y0) >= c.y0 && toSheetY(v, r.y1) <= c.y1;
};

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

/** The deepest zoom for a survey in a box (relief.ts `zoomMaxOf`): six bandwidths across the map's shorter side. */
export const zMaxOf = (a: AtlasData, w: number, h: number): number =>
  zoomMaxOf(sigmaOf(a.n), fitScale(a.extent, w, h), Math.max(1, Math.min(w, h) - 2 * COLLAR));
