// The time loupe (sieve-B §8): a one-dimensional fisheye on x only (Sarkar and
// Brown, distortion M - 1), 180 px wide, so a swarm's teeth and a dense
// column part while every height stays exact. And the nearest-grain rule the
// draw and the hover card share: Euclidean, in the loupe's distorted space,
// held while the pointer stays within HOLD px of it.
import type { Targets } from './store';
import { eachIn, nearest } from './grid';

export const LOUPE_R = 90;
export const LOUPE_MAX = 6;
/** The loupe's ease: a critically damped spring, K 900. */
export const LOUPE_OMEGA = 30;
/** Keep the ringed grain while the pointer is this close to it. */
export const HOLD = 4;
/** Outside the loupe (a bay, the spine) a grain is found this close. */
export const REACH = 10;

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
  return x >= c.x0 - 6 && x <= c.x1 + 6 && y >= t.fieldY - 8 && y <= t.fieldY + t.fieldH + 6;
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
  if (inBand(t, x, y)) {
    const m = magnification(t);
    // The last grain stays while the pointer is within HOLD px of where the loupe shows it.
    if (held.seq === t.seq && held.i >= 0 && held.i < t.n) {
      const dx = distort(t.x[held.i]!, x, m) - x, dy = t.y[held.i]! - y;
      if (dx * dx + dy * dy <= HOLD * HOLD) return held.i;
    }
    let best = -1, bestD = LOUPE_R * LOUPE_R;
    eachIn(g, x - LOUPE_R, t.fieldY - 8, x + LOUPE_R, t.fieldY + t.fieldH + 8, (i) => {
      const dx = distort(t.x[i]!, x, m) - x, dy = t.y[i]! - y, d = dx * dx + dy * dy;
      if (d < bestD || (d === bestD && i < best)) { bestD = d; best = i; }
    });
    return best;
  }
  return nearest(g, x, y, REACH);
}

/** For tests. */
export function resetLens() {
  memo = { seq: -1, x: NaN, y: NaN, hot: -1 };
  held = { seq: -1, i: -1 };
}
