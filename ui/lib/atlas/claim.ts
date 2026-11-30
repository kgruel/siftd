// A claim: a freehand line drawn on the sheet, closed, simplified to at most CLAIM_MAX vertices, written as
// one token (lib/atlas/mesh.ts `claimToken`). Its papers: how many grains it holds, how many the sift keeps
// there, what the kept cost, and their labs. Pure apart from what it reads of the loaded atlas and the sift.
import { sharesOf } from '../sift';
import type { Conversation } from '../corpus';
import { dollars } from '../format';
import type { Targets } from '../field/store';
import { HELD } from '../field/store';
import type { AtlasData } from './data';
import { CLAIM_MAX, claimToken, inPolygon } from './mesh';
import { simplify } from './relief';
import { corpusOf } from './sheet';

/** The App's claim (`x,y,x,y,…` sheet units) as numbers; [] for none or a malformed one. */
export function claimOf(s: string): number[] {
  if (s === '') return [];
  const v = s.split(',').map(Number);
  return v.length >= 2 && v.length % 2 === 0 && v.every(Number.isFinite) ? v : [];
}

/** A stroke enclosing less than this share of its box's area is a straight stroke: the diagonal of a box claim. */
export const STRAIGHT = 0.12;

/**
 * A drawn line closed into a claim of at most `max` vertices: Douglas-Peucker, its tolerance doubled until it
 * fits. A stroke that encloses almost nothing (drawn straight, corner to corner) stakes the box it spans.
 */
export function closeClaim(raw: readonly number[], max = CLAIM_MAX): number[] {
  if (raw.length < 4) return [];
  {
    let bx0 = Infinity, bx1 = -Infinity, by0 = Infinity, by1 = -Infinity, area = 0;
    const n = raw.length / 2;
    for (let k = 0; k < n; k++) {
      const x = raw[2 * k]!, y = raw[2 * k + 1]!, x2 = raw[(2 * k + 2) % raw.length]!, y2 = raw[(2 * k + 3) % raw.length]!;
      bx0 = Math.min(bx0, x); bx1 = Math.max(bx1, x); by0 = Math.min(by0, y); by1 = Math.max(by1, y);
      area += x * y2 - x2 * y;
    }
    const box = (bx1 - bx0) * (by1 - by0);
    if (box > 0 && Math.abs(area / 2) < STRAIGHT * box) return [bx0, by0, bx1, by0, bx1, by1, bx0, by1].map((v) => Math.round(v * 1000) / 1000);
  }
  if (raw.length < 6) return [];
  // Closed: the first vertex again at the end, so the simplifier keeps the ring's shape at the join.
  const ring = [...raw, raw[0]!, raw[1]!];
  let x0 = Infinity, x1 = -Infinity, y0 = Infinity, y1 = -Infinity;
  for (let k = 0; k < raw.length; k += 2) { x0 = Math.min(x0, raw[k]!); x1 = Math.max(x1, raw[k]!); y0 = Math.min(y0, raw[k + 1]!); y1 = Math.max(y1, raw[k + 1]!); }
  let tol = Math.max(x1 - x0, y1 - y0) / 400;
  let out = simplify(ring, tol);
  while (out.length / 2 - 1 > max && tol < 1e6) { tol *= 1.5; out = simplify(ring, tol); }
  out = out.slice(0, out.length - 2); // the closing repeat
  if (out.length < 6) return [];
  return out.map((v) => Math.round(v * 1000) / 1000);
}

/** The vertices to keep while drawing: a point is added only once the pointer has gone `minPx` from the last. */
export const CLAIM_STEP_PX = 4;

export interface Papers { token: string; count: number; kept: number; cost: string; squares: string; labs: ReturnType<typeof sharesOf> }
export const NO_PAPERS: Papers = { token: '', count: 0, kept: 0, cost: '–', squares: '', labs: [] };

/** A closed claim's papers, on the atlas as loaded and the sift as it stands. */
export function papersOf(poly: readonly number[], a: AtlasData, t: Targets | undefined, corpus: readonly Conversation[] | null, square: (x: number, y: number) => string): Papers {
  if (poly.length < 6 || a.status !== 'ready') return NO_PAPERS;
  let x0 = Infinity, x1 = -Infinity, y0 = Infinity, y1 = -Infinity;
  for (let k = 0; k < poly.length; k += 2) { x0 = Math.min(x0, poly[k]!); x1 = Math.max(x1, poly[k]!); y0 = Math.min(y0, poly[k + 1]!); y1 = Math.max(y1, poly[k + 1]!); }
  const of = t ? corpusOf(a, t) : null;
  let count = 0, kept = 0, priced = 0, cost = 0;
  const keptRows: Conversation[] = [];
  for (let p = 0; p < a.n; p++) {
    const x = a.x[p]!, y = a.y[p]!;
    if (x < x0 || x > x1 || y < y0 || y > y1 || !inPolygon(x, y, poly)) continue;
    count++;
    const i = of ? of[p]! : -1;
    const isKept = !t || (i >= 0 && !(t.f[i]! & HELD));
    if (!isKept) continue;
    kept++;
    if (t && i >= 0 && Number.isFinite(t.cost[i]!)) { cost += t.cost[i]!; priced++; }
    if (corpus && i >= 0 && corpus[i]) keptRows.push(corpus[i]!);
  }
  const from = square(x0, y0), to = square(x1, y1);
  return {
    token: claimToken(poly, a.survey),
    count, kept,
    cost: priced > 0 ? dollars(cost) : '–',
    squares: from === to ? from : `${from} to ${to}`,
    labs: sharesOf(keptRows, 'by', new Set()),
  };
}
