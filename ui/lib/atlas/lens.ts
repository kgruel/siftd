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

export function placeCard(seq: number, p: number, gx: number, gy: number, w: number, h: number, W: number, H: number): CardAt {
  const x0 = COLLAR + 6, y0 = COLLAR + 6, x1 = W - COLLAR - 6, y1 = H - COLLAR - 6;
  let x = gx + CARD_REACH, y = gy - CARD_REACH - h;
  if (x + w > x1) x = gx - CARD_REACH - w;
  if (x < x0) x = Math.max(x0, Math.min(x1 - w, gx + CARD_REACH));
  if (y < y0) y = gy + CARD_REACH;
  if (y + h > y1) y = Math.max(y0, y1 - h);
  x = Math.round(x); y = Math.round(y);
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
