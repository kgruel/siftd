// The loupe on the sheet: which grain is under the pointer, where its card stands, and its threads. The
// pick is one function the source (the card) and the draw (the reticle) both ask, memoised on what it reads,
// so the card and the ring never disagree.
import { HELD, type Targets } from '../field/store';
import type { AtlasData } from './data';
import { corpusOf, costSteps, keeps, pickNear, surveyOf, UNPRICED } from './sheet';
import { BEAD_R, HELD_SIZE, SQUARE_HALF, growOf } from './draw-sizes';
import { COLLAR, fitScale, onMap, toSheetX, toSheetY, type View } from './view';

/** The pointer picks a grain this many px away at most (or its drawn size and 3 px, if larger). */
export const REACH_PX = 8;
/** A press this close to the grain (px) opens it. */
export const ON_GRAIN = 6;

const memo = { key: '', hot: -1 };

/** The grain's half-size as drawn at this zoom (px). */
export function drawnHalf(t: Targets | undefined, of: Int32Array | null, p: number, z: number, beads: boolean): number {
  const i = of ? of[p]! : -1;
  const st = t && i >= 0 ? costSteps(t.cost)[i]! : 0;
  const s = st === UNPRICED ? 1 : st;
  const held = t && i >= 0 && t.f[i]! & HELD ? HELD_SIZE : 1;
  return (beads ? BEAD_R[s]! : SQUARE_HALF[s]!) * growOf(z) * held;
}

/** The grain under (px, py) in view v: the nearest within reach, a kept one before a held one at the same reach; -1 none. */
export function hotOf(a: AtlasData, t: Targets | undefined, v: View, px: number, py: number): number {
  if (px < 0 || !onMap(v.w, v.h, px, py) || a.n === 0) return -1;
  const key = `${a.seq}|${t?.seq ?? 0}|${v.cx}|${v.cy}|${v.k}|${v.w}|${v.h}|${px}|${py}`;
  if (key === memo.key) return memo.hot;
  const s = surveyOf(a);
  const of = t ? corpusOf(a, t) : null;
  const reach = Math.max(REACH_PX, 4 + 3) / v.k;
  const hot = pickNear(s, toSheetX(v, px), toSheetY(v, py), reach, (p) => keeps(t, of, p));
  memo.key = key; memo.hot = hot;
  return hot;
}

// ---- Where the card stands -------------------------------------------------------------------------------
// Beside the grain, up and to the right at 45 degrees as a draughtsman's leader runs, inside the map; to the
// left or below where it would leave the map. The draw reads the placement for its leader.

export interface CardAt { seq: number; p: number; x: number; y: number; w: number; h: number; cornerX: number; cornerY: number }
let shown: CardAt | null = null;
export const CARD_REACH = 34;

/** Whether a segment crosses a box (Liang-Barsky). */
export function crosses(ax: number, ay: number, bx: number, by: number, x0: number, y0: number, x1: number, y1: number): boolean {
  let t0 = 0, t1 = 1;
  const dx = bx - ax, dy = by - ay;
  for (const [p, q] of [[-dx, ax - x0], [dx, x1 - ax], [-dy, ay - y0], [dy, y1 - ay]] as const) {
    if (p === 0) { if (q < 0) return false; continue; }
    const r = q / p;
    if (p < 0) { if (r > t1) return false; if (r > t0) t0 = r; } else { if (r < t0) return false; if (r < t1) t1 = r; }
  }
  return true;
}

/**
 * Where the card stands: in one of the four corners off the grain at 45 degrees (up and right first), the one
 * whose box crosses the fewest of the grain's threads (`threads`, their far ends in px) and stays inside the map.
 */
export function placeCard(seq: number, p: number, gx: number, gy: number, w: number, h: number, W: number, H: number, threads: readonly (readonly [number, number])[] = []): CardAt {
  const x0 = COLLAR + 6, y0 = COLLAR + 6, x1 = W - COLLAR - 6, y1 = H - COLLAR - 6;
  const R = CARD_REACH;
  const tries: [number, number][] = [[gx + R, gy - R - h], [gx - R - w, gy - R - h], [gx + R, gy + R], [gx - R - w, gy + R]];
  let best: [number, number] = tries[0]!, bestScore = Infinity;
  for (const [tx, ty] of tries) {
    const cx = Math.max(x0, Math.min(x1 - w, tx)), cy = Math.max(y0, Math.min(y1 - h, ty));
    // Moved to fit, it may come over the grain: that costs most.
    const over = gx > cx - 8 && gx < cx + w + 8 && gy > cy - 8 && gy < cy + h + 8 ? 100 : 0;
    const moved = cx !== tx || cy !== ty ? 3 : 0;
    let cut = 0;
    for (const [ex, ey] of threads) if (crosses(gx, gy, ex, ey, cx, cy, cx + w, cy + h)) cut++;
    const score = over + moved + cut * 4;
    if (score < bestScore) { bestScore = score; best = [cx, cy]; }
  }
  const x = Math.round(best[0]), y = Math.round(best[1]);
  const cornerX = Math.abs(gx - x) <= Math.abs(gx - (x + w)) ? x : x + w;
  const cornerY = Math.abs(gy - y) <= Math.abs(gy - (y + h)) ? y : y + h;
  shown = { seq, p, x, y, w, h, cornerX, cornerY };
  return shown;
}
export const lensCard = (seq: number, p: number): CardAt | null => (shown && shown.seq === seq && shown.p === p ? shown : null);
export function hideCard(): void { shown = null; }

// ---- Threads ---------------------------------------------------------------------------------------------

/** A grain's threads: its three nearest by meaning that are not its kin (the wire's), and its swarm (parent and children) on the sheet. */
export function threadsOf(a: AtlasData, t: Targets | undefined, p: number): { near: number[]; kin: number[] } {
  const near: number[] = [];
  for (let k = 0; k < 3; k++) { const q = a.nn[3 * p + k]!; if (q >= 0 && q < a.n && q !== p) near.push(q); }
  const kin: number[] = [];
  if (t) {
    const of = corpusOf(a, t);
    const i = of[p]!;
    if (i >= 0) {
      const toPoint = (ci: number) => a.index.get(t.ids[ci]!) ?? -1;
      const parent = t.parentOf[i]!;
      if (parent >= 0) { const q = toPoint(parent); if (q >= 0) kin.push(q); }
      for (let c = 0; c < t.n; c++) if (t.parentOf[c] === i) { const q = toPoint(c); if (q >= 0) kin.push(q); }
    }
  }
  return { near, kin };
}

export { fitScale };
