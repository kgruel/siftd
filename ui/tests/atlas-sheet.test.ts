// The atlas's sheet (lib/atlas): the view maths, the relief and its contours, the sun's side of a stretch,
// the names that print, a claim closed and its token round trip, and the map from the corpus to the sheet.
// The wire and the sources are tests/atlas.test.ts; the mesh is tests/atlas-mesh.test.ts.
import { expect, test } from 'bun:test';
import { COLLAR, between, clampCentre, ease, extentOf, fitScale, frameBox, toPxX, toPxY, toSheetX, toSheetY, viewOf, zoomAbout, type View } from '../lib/atlas/view';
import { LIT, PLAIN, SHADE, spansOf, cellFor, chaikin, contours, densityAt, densityGrid, facingOf, isIndex, levelsUpTo, peaksOf, reliefOf, sampleAt, simplify, zoomMaxOf } from '../lib/atlas/relief';
import { CLEARING_HIDES, TITLE_MAX, figureRoom, labelsAt, leaderOf, nameBlock, nameParts, ownersOf, placeNames, precede, segmentInBox, segmentsCross, termLines, titleSettings, titled, trackOf, wordSpace, type Label, type Pieces, type PlaceIn, type ViewChance } from '../lib/atlas/names';
import { veilOf } from '../lib/atlas/draw-sizes';
import { keptPx, placeLineOf, ringsOf, sheetView, shownOf, veilBox } from '../lib/atlas/sources';
import { underNames } from '../lib/atlas/place';
import { isPreamble } from '../lib/opening';
import { buildGrid } from '../lib/field/grid';
import { claimOf, closeClaim, papersOf } from '../lib/atlas/claim';
import { CLAIM_MAX, claimToken, inPolygon, readAtlasToken } from '../lib/atlas/mesh';
import { corpusOf, costSteps, keeps, UNPRICED } from '../lib/atlas/sheet';
import { blot, claimsIn, clearingsIn, drawAttention, drawGrains, drawSheet, heldOf, CONTOUR, HELD_DAY, HELD_NIGHT } from '../lib/atlas/draw';
import { paint } from '../lib/field/palette';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { oklchOf, PAPER, LIGHT } from '../lib/field/palette';
import { latestAtlas, seedAtlas, squareOf, toAtlas } from '../lib/atlas/data';
import { blankTargets, HELD } from '../lib/field/store';
import { monoWidth, sansWidth, stampWidth } from '../lib/type';
import { ATLAS_WIRE as WIRE } from './fixtures';

// canon() as app.contract writes it: a token lowercased, its spaces taken out.
const canon = (t: string) => t.trim().toLowerCase();

const E = { cx: 500, cy: 400, hx: 300, hy: 150 };

test('the fit: the survey inside the collar with one scale for both axes, the narrower side deciding', () => {
  // 1000 by 500 px less the collar: 964 / 600 across, 464 / 300 down; down decides.
  expect(fitScale(E, 1000, 500)).toBeCloseTo((500 - 2 * COLLAR) / 300, 9);
  const v = viewOf(E, 1000, 500, -1, -1, 1);
  expect([v.cx, v.cy]).toEqual([500, 400]);
  // The home centre is the middle of the box; a sheet point and its px go there and back.
  expect(toPxX(v, 500)).toBe(500);
  expect(toPxY(v, 400)).toBe(250);
  expect(toSheetX(v, toPxX(v, 612.5))).toBeCloseTo(612.5, 9);
  expect(toSheetY(v, toPxY(v, 333))).toBeCloseTo(333, 9);
  // The extent of points: their box, padded 5%, never thinner than 50 a side.
  const ex = extentOf(new Float32Array([100, 300]), new Float32Array([500, 500]), 2);
  expect([ex.cx, ex.cy, ex.hx, ex.hy]).toEqual([200, 500, 102, 50]);
  // Padded by the relief's reach (three bandwidths) so no first contour meets the neatline at the whole sheet.
  const padded = extentOf(new Float32Array([100, 300]), new Float32Array([500, 500]), 2, 30);
  expect([padded.hx, padded.hy]).toEqual([130 * 1.02, 50 * 1]);
});

test('zoom about a point keeps the sheet point under it, and the clamp keeps the map on the survey', () => {
  const v = viewOf(E, 1000, 500, -1, -1, 2);
  const px = 800, py = 120;
  const sx = toSheetX(v, px), sy = toSheetY(v, py);
  const k2 = v.k * 1.5;
  const [cx, cy] = zoomAbout(v, px, py, k2);
  const w = { ...v, cx, cy, k: k2 };
  expect(toSheetX(w, px)).toBeCloseTo(sx, 9);
  expect(toSheetY(w, py)).toBeCloseTo(sy, 9);
  // At zoom 1 the whole survey shows: any centre asked is its middle.
  expect(clampCentre(E, 1000, 500, 1, 900, 10)).toEqual([500, 400]);
  // Zoomed 4: the half view across is 964 / (2 k), and the centre stops that far inside the survey's edge.
  const k = fitScale(E, 1000, 500) * 4, hw = (1000 - 2 * COLLAR) / (2 * k);
  const [x] = clampCentre(E, 1000, 500, 4, 10_000, 400);
  expect(x).toBeCloseTo(500 + 300 - hw, 9);
  // The app.contract sums (`acx`, `atlasSet`) are these: spanX is 2 hx.
  const spanX = 2 * E.hx, ak0 = Math.min((1000 - 36) / spanX, (500 - 36) / (2 * E.hy));
  expect(ak0).toBeCloseTo(fitScale(E, 1000, 500), 9);
  // The wheel's sum: the new centre from the pointer, the zoom before and after.
  const z1 = 2, z2 = 3, ux = (px - 1000 / 2) / ak0;
  expect(v.cx + ux * (1 / z1 - 1 / z2)).toBeCloseTo(cx, 9);
});

test('a glide moves every point on a straight line at the curve’s pace; the curve runs 0 to 1 and eases out', () => {
  const a = viewOf(E, 1000, 500, 450, 380, 2), b = viewOf(E, 1000, 500, 620, 430, 5);
  for (const p of [0, 0.25, 0.5, 0.9, 1]) {
    const m = between(a, b, p);
    for (const [x, y] of [[300, 300], [700, 450], [512, 401]] as const) {
      expect(toPxX(m, x)).toBeCloseTo(toPxX(a, x) + (toPxX(b, x) - toPxX(a, x)) * p, 6);
      expect(toPxY(m, y)).toBeCloseTo(toPxY(a, y) + (toPxY(b, y) - toPxY(a, y)) * p, 6);
    }
  }
  expect(ease(0)).toBe(0);
  expect(ease(1)).toBe(1);
  expect(ease(0.5)).toBeGreaterThan(0.85);
  // Framing a place: a zoom between 2 and 16, centred on its box.
  const f = frameBox(E, 1000, 500, 480, 390, 520, 410);
  expect([f.x, f.y]).toEqual([500, 400]);
  expect(f.z).toBeGreaterThanOrEqual(2);
  expect(f.z).toBeLessThanOrEqual(16);
});

test('the density grid holds each grain whole, and reads in grains a cell', () => {
  const n = 400, x = new Float32Array(n), y = new Float32Array(n);
  for (let i = 0; i < n; i++) { x[i] = 500 + ((i * 37) % 21) - 10; y[i] = 500 + ((i * 53) % 21) - 10; }
  const g = densityGrid(x, y, n, 400, 400, 600, 600, 2, 5, 1);
  // Mass: the sum of grains a unit cell over the grid's area is the count.
  let sum = 0;
  for (const v of g.v) sum += v;
  expect(sum * g.s * g.s).toBeCloseTo(n, 0);
  // Densest at the middle, nothing far out; a cell four times the area reads four times the grains.
  expect(densityAt(g, 500, 500)).toBeGreaterThan(densityAt(g, 520, 500));
  expect(densityAt(g, 595, 595)).toBeLessThan(0.01);
  const g4 = densityGrid(x, y, n, 400, 400, 600, 600, 2, 5, 2);
  expect(densityAt(g4, 500, 500)).toBeCloseTo(4 * densityAt(g, 500, 500), 3);
  // The levels double from one up to the peak; every fifth is an index line; the cell aims the peak at about 2^6.5.
  expect(levelsUpTo(70)).toEqual([1, 2, 4, 8, 16, 32, 64]);
  expect([0, 1, 2, 3, 4, 9].map(isIndex)).toEqual([false, false, false, false, true, true]);
  const c = cellFor(0.5);
  expect(Math.abs(Math.log2(0.5 * c * c) - 6.5)).toBeLessThan(1.2);
});

test('marching squares on a known cone: one ring a level, unclosed (it ends where it began), of the right radius', () => {
  // A cone of height 10 at (50, 50): v = max(0, 10 - r / 4); the level 6 ring has radius 16.
  const nx = 101, ny = 101, v = new Float32Array(nx * ny);
  for (let j = 0; j < ny; j++) for (let i = 0; i < nx; i++) v[j * nx + i] = Math.max(0, 10 - Math.hypot(i - 50, j - 50) / 4);
  const g = { x0: 0, y0: 0, s: 1, nx, ny, v };
  const lines = contours(g, [2, 6], 0);
  expect(lines.start.length - 1).toBe(2);
  for (let q = 0; q < 2; q++) {
    const a = lines.start[q]!, b = lines.start[q + 1]! - 1;
    // A ring comes back to its first vertex by a line, never by closePath.
    expect(lines.xy[2 * a]).toBeCloseTo(lines.xy[2 * b]!, 6);
    expect(lines.xy[2 * a + 1]).toBeCloseTo(lines.xy[2 * b + 1]!, 6);
    const R = q === 0 ? 32 : 16;
    for (let i = a; i <= b; i++) expect(Math.abs(Math.hypot(lines.xy[2 * i]! - 50, lines.xy[2 * i + 1]! - 50) - R)).toBeLessThan(0.6);
  }
  // The inner ring holds no ring of a higher level: it is the summit's; the outer one is not.
  expect([...lines.top]).toEqual([0, 1]);
  // Simplifying keeps a ring's ends and drops what lies within the tolerance.
  const raw = [0, 0, 1, 0.01, 2, 0, 3, 0.01, 4, 0];
  expect(simplify(raw, 0.1)).toEqual([0, 0, 4, 0]);
  expect(simplify(raw, 0.001).length).toBe(raw.length);
});

test('the sun’s side of a stretch: lit facing the upper left, in shade facing away, plain across', () => {
  // The gradient points uphill; downhill toward the sun (upper left, y down) is lit.
  expect(facingOf(1, 1)).toBe(LIT); // uphill down-right: the slope falls to the upper left
  expect(facingOf(-1, -1)).toBe(SHADE);
  expect(facingOf(1, -1)).toBe(PLAIN);
  expect(facingOf(0, 0)).toBe(PLAIN);
  // On the cone, the upper-left stretch of a ring is lit and the lower-right in shade.
  const nx = 61, v = new Float32Array(nx * nx);
  for (let j = 0; j < nx; j++) for (let i = 0; i < nx; i++) v[j * nx + i] = Math.max(0, 10 - Math.hypot(i - 30, j - 30) / 3);
  const lines = contours({ x0: 0, y0: 0, s: 1, nx, ny: nx, v }, [5], 0);
  let ul = 0, ulLit = 0, lr = 0, lrShade = 0;
  for (let i = lines.start[0]!; i < lines.start[1]! - 1; i++) {
    const mx = (lines.xy[2 * i]! + lines.xy[2 * i + 2]!) / 2 - 30, my = (lines.xy[2 * i + 1]! + lines.xy[2 * i + 3]!) / 2 - 30;
    if (mx < -5 && my < -5) { ul++; if (lines.step[i] === LIT) ulLit++; }
    if (mx > 5 && my > 5) { lr++; if (lines.step[i] === SHADE) lrShade++; }
  }
  expect(ul).toBeGreaterThan(3);
  expect(ulLit).toBe(ul);
  expect(lrShade).toBe(lr);
});

test('a survey’s relief: rings round a place of many grains, none round a grain alone; its summit a real member, its box round its members', () => {
  // Forty grains round (300, 300), and one alone at (700, 700).
  const n = 41, x = new Float32Array(n), y = new Float32Array(n), cluster = new Int32Array(n);
  for (let i = 0; i < 40; i++) { x[i] = 300 + ((i * 7) % 31) - 15; y[i] = 300 + ((i * 13) % 31) - 15; cluster[i] = 0; }
  x[40] = 700; y[40] = 700; cluster[40] = 1;
  const r = reliefOf(1, x, y, n, cluster, { x0: 250, y0: 250, x1: 750, y1: 750 });
  expect(r.levels[0]).toBe(1);
  expect(r.lines.segments).toBeGreaterThan(0);
  let nearLone = 0;
  for (let i = 0; i < r.lines.xy.length; i += 2) if (Math.hypot(r.lines.xy[i]! - 700, r.lines.xy[i + 1]! - 700) < 80) nearLone++;
  expect(nearLone).toBe(0);
  expect(r.ground(300, 300)).toBe(true);
  const top = r.summits.get(0)!;
  expect([...x].some((v, i) => v === top.x && y[i] === top.y)).toBe(true);
  expect(r.boxes.get(1)).toEqual([700, 700, 700, 700]);
  // A grain alone never reaches the second level: the legend's cell is held under sqrt(4 pi) sigma.
  expect(r.cell).toBeLessThan(Math.sqrt(4 * Math.PI) * r.sigma);
});

test('a name stamps its workspace only when it begins with it; any other name is terms throughout, set with no stamp', () => {
  expect(nameParts('siftd / pan', 'siftd')).toEqual({ stamp: 'SIFTD', term: 'pan' });
  expect(nameParts('stream-archiver / youtube', 'stream-archiver')).toEqual({ stamp: 'STREAM-ARCHIVER', term: 'youtube' });
  // `lean / interop`: the workspace holds under 60% of the place, so both words are terms.
  expect(nameParts('lean / interop', 'core')).toEqual({ stamp: '', term: 'lean / interop' });
  expect(nameParts('lean / interop')).toEqual({ stamp: '', term: 'lean / interop' });
  expect(nameParts('a-very-long-workspace-name / x', 'a-very-long-workspace-name').stamp).toBe('A-VERY-LONG-WORKSPACE-NAME');
  expect(trackOf(100, 100)).toBe(3);
  expect(trackOf(30, 100)).toBe(1);
  expect(trackOf(10, 100)).toBe(0);
  expect(trackOf(100, 100, 15)).toBe(1);
  // The block is counted as the view sets it: padding 2 by 4 inside a 1.5 px border, the stamp tracked on every letter.
  const b = nameBlock('SIFTD', 'pan', '93', 3);
  expect(b.w).toBe(Math.ceil(Math.max(stampWidth('SIFTD') + 15, 3 * 7.15 + 5 + 2 * 7.15)) + 11);
  expect(b.h).toBe(12 + 1 + 13 + 7);
  expect(nameBlock('', 'lean / interop', '61', 0).h).toBe(13 + 7);
  expect(nameBlock('SIFTD', 'pan', '93', 4, 22).h).toBe(24 + 1 + 13 + 7);
  expect(titleSettings('short').map((t) => t.text)).toEqual(['short']);
  expect(titleSettings('word '.repeat(80)).every((t) => !t.text.includes('…'))).toBe(true);
});

// A sheet for the names: a dense block of grains (sheet units 300 to 414 by 200 to 314) and a small island at 700, 300.
const gridOf = (pts: readonly (readonly [number, number])[]) =>
  buildGrid(Float32Array.from(pts.map((p) => p[0])), Float32Array.from(pts.map((p) => p[1])), new Float32Array(pts.length), pts.length, 1000, 1000, () => true);
const BLOCK: [number, number][] = [];
for (let i = 0; i < 400; i++) BLOCK.push([300 + (i % 20) * 6, 200 + Math.floor(i / 20) * 6]);
for (let i = 0; i < 9; i++) BLOCK.push([700 + (i % 3) * 5, 300 + Math.floor(i / 3) * 5]);
// A wide block (300 to 534 by 200 to 434): from its middle no position within reach leaves it.
const WIDE: [number, number][] = [];
for (let i = 0; i < 1600; i++) WIDE.push([300 + (i % 40) * 6, 200 + Math.floor(i / 40) * 6]);
const P = (id: number, name: string, workspace: string, size: number, x: number, y: number, island: number, big = false): PlaceIn =>
  ({ id, name, workspace, size, x, y, island, token: `t${id}`, on: false, big });
const boxOf = (l: { x: number; y: number; dx: number; dy: number; w: number; h: number }, k: number): [number, number, number, number] => {
  const sx = Math.round(l.x * k), sy = Math.round(l.y * k);
  return [sx + l.dx, sy + l.dy, sx + l.dx + l.w, sy + l.dy + l.h];
};
/** Every rule a placed name keeps: clear of every grain, its leader at most 64 px, no leader across another's leader or box. */
function holdsTheRules(at: readonly { x: number; y: number; dx: number; dy: number; w: number; h: number }[], pts: readonly (readonly [number, number])[], k: number, foot: number) {
  const boxes = at.map((l) => boxOf(l, k));
  const leads = at.map((l, i) => leaderOf(Math.round(l.x * k), Math.round(l.y * k), boxes[i]!));
  at.forEach((l, i) => {
    const b = boxes[i]!;
    for (const [gx, gy] of pts) {
      const dx = Math.max(b[0] - gx * k, 0, gx * k - b[2]), dy = Math.max(b[1] - gy * k, 0, gy * k - b[3]);
      expect(Math.max(dx, dy)).toBeGreaterThanOrEqual(foot + 6 - 1);
    }
    const ld = leads[i];
    if (ld) expect(Math.hypot(ld[2] - Math.round(l.x * k), ld[3] - Math.round(l.y * k))).toBeLessThanOrEqual(64);
    at.forEach((_, j) => {
      if (i === j) return;
      if (ld) expect(segmentInBox(ld, boxes[j]!)).toBe(false);
      if (ld && leads[j]) expect(segmentsCross(ld, leads[j]!)).toBe(false);
    });
  });
}

/** The rules a clearing keeps: its count is the grains within `veil` of its box, at most the cap; it covers no triangle; no box overlaps another. */
function holdsTheClearingRules(at: readonly Label[], places: readonly PlaceIn[], pts: readonly (readonly [number, number])[], k: number, veil: number, cap: number) {
  const boxes = at.map((l) => boxOf(l, k));
  at.forEach((l, i) => {
    const b = boxes[i]!;
    at.forEach((_, j) => { if (j !== i) expect(apart(b, boxes[j]!)).toBe(true); });
    const ld = leaderOf(Math.round(l.x * k), Math.round(l.y * k), b);
    if (ld) expect(Math.hypot(ld[2] - Math.round(l.x * k), ld[3] - Math.round(l.y * k))).toBeLessThanOrEqual(64);
    if (!l.clearing) return;
    const under = pts.filter(([x, y]) => x * k >= b[0] - veil && x * k <= b[2] + veil && y * k >= b[1] - veil && y * k <= b[3] + veil).length;
    expect(l.hides).toBeGreaterThanOrEqual(under);
    expect(l.hides).toBeLessThanOrEqual(cap);
    for (const p of places) {
      const tx = Math.round(p.x * k), ty = Math.round(p.y * k);
      expect(tx > b[0] - 4 && tx < b[2] + 4 && ty > b[1] - 4 && ty < b[3] + 4).toBe(false);
    }
  });
}
const apart = (a: number[], b: number[]) => a[2]! <= b[0]! || b[2]! <= a[0]! || a[3]! <= b[1]! || b[3]! <= a[1]!;

test('a name stands on open ground within reach of its place, or failing that the largest left stand on clearings: never over a triangle, at most CLEARING_HIDES grains under one', () => {
  const hits = gridOf(BLOCK);
  const places = [
    P(0, 'siftd / argument', 'siftd', 300, 306, 206, 1, true),
    P(1, 'siftd / step', 'siftd', 200, 408, 206, 1),
    P(2, 'siftd / lockfile', 'siftd', 150, 306, 308, 1),
    P(3, 'siftd / buried', 'siftd', 120, 357, 257, 1),
    P(4, 'lean / interop', 'core', 9, 705, 305, 2),
    P(5, 'siftd / helper', 'siftd', 110, 408, 308, 1),
    P(6, 'siftd / fixtures', 'siftd', 100, 357, 206, 1),
  ];
  const at = placeNames(1, [0, 0, 1000, 800], places, hits, 4.8, null);
  const got = at.map((l) => l.place);
  // Every island named; the small island's place is named though larger places of the first island exist.
  expect(got).toContain(4);
  expect(at.find((l) => l.place === 4)!.text).toBe('');
  expect(at.find((l) => l.place === 0)!.px).toBe(22);
  // Open ground keeps every rule; a name on it is no clearing.
  const open = at.filter((l) => !l.clearing);
  expect(open.length).toBeGreaterThanOrEqual(4);
  holdsTheRules(open, BLOCK, 1, 4.8);
  // A summit buried in the middle of the block has no open ground within 64 px: it stands on a clearing.
  const buried = at.find((l) => l.place === 3)!;
  expect(buried.clearing).toBe(true);
  holdsTheClearingRules(at, places, BLOCK, 1, 2, CLEARING_HIDES);
  for (const l of at) {
    const b = boxOf(l, 1);
    expect(b[0]).toBeGreaterThanOrEqual(3);
    expect(b[3]).toBeLessThanOrEqual(797);
  }
  // Deep in a wide block every clearing within reach hides grains, the fewest it can; under a lower cap it does not print.
  const wide = gridOf(WIDE);
  const deepIn = [P(3, 'siftd / buried', 'siftd', 120, 417, 317, 1)];
  const cleared = placeNames(1, [0, 0, 1000, 800], deepIn, wide, 4.8, null);
  expect([cleared.length, cleared[0]!.clearing]).toEqual([1, true]);
  expect(cleared[0]!.hides).toBeGreaterThan(0);
  holdsTheClearingRules(cleared, deepIn, WIDE, 1, 2, CLEARING_HIDES);
  expect(placeNames(1, [0, 0, 1000, 800], deepIn, wide, 4.8, null, null, 2, cleared[0]!.hides - 1)).toEqual([]);
  // Zoomed in, the same rules at the zoom's own px.
  const deep = placeNames(2.5, [0, 0, 1000, 800], places, hits, 7.5, null, null, veilOf(2.5));
  holdsTheRules(deep.filter((l) => !l.clearing), BLOCK, 2.5, 7.5);
  holdsTheClearingRules(deep, places, BLOCK, 2.5, veilOf(2.5), CLEARING_HIDES);
});

test('a large name whose clearing would hide too many falls back to 11 px', () => {
  // A place among the largest, deep in a wide block: at 22 px its clearing hides more than its 11 px one would.
  const wide = gridOf(WIDE);
  const big = [P(3, 'siftd / buried', 'siftd', 400, 417, 317, 1, true)];
  const at22 = placeNames(1, [0, 0, 1000, 800], big, wide, 4.8, null);
  expect([at22[0]!.clearing, at22[0]!.px]).toEqual([true, 22]);
  const fell = placeNames(1, [0, 0, 1000, 800], big, wide, 4.8, null, null, 2, at22[0]!.hides - 1);
  expect(fell.length).toBe(1);
  expect(fell[0]!.px).toBe(11);
  expect(fell[0]!.hides).toBeLessThan(at22[0]!.hides);
});

test('a place is anchored at its own peak, not at the densest ground of every place together', () => {
  // Place 0: a dense knot at (300, 300). Place 1: thirty grains round (600, 300) and two strays inside place 0's knot.
  const xs: number[] = [], ys: number[] = [], cs: number[] = [];
  for (let i = 0; i < 200; i++) { xs.push(300 + (i % 14) - 7); ys.push(300 + Math.floor(i / 14) - 7); cs.push(0); }
  for (let i = 0; i < 30; i++) { xs.push(600 + ((i * 7) % 11) - 5); ys.push(300 + ((i * 5) % 11) - 5); cs.push(1); }
  xs.push(301, 299); ys.push(301, 300); cs.push(1, 1);
  const n = xs.length;
  const r = reliefOf(1, Float32Array.from(xs), Float32Array.from(ys), n, Int32Array.from(cs), { x0: 250, y0: 250, x1: 650, y1: 350 });
  const top = r.summits.get(1)!;
  expect(Math.hypot(top.x - 600, top.y - 300)).toBeLessThan(10);
  expect(cs[top.i]).toBe(1);
  expect(peaksOf(Float32Array.from(xs), Float32Array.from(ys), n, Int32Array.from(cs), r.sigma).get(1)).toEqual(top);
});

test('the view’s own chance: a name the neatline cuts stands inside the view, and keeps that place on a pan while it fits', () => {
  // One island far from others; a view that cuts its zoom-placed name.
  const hits = gridOf(BLOCK);
  const lean = [P(4, 'lean / interop', 'core', 9, 705, 305, 2)];
  const k = 2;
  const names = placeNames(k, [0, 0, 1000, 800], lean, hits, 6, null);
  expect(names.length).toBe(1);
  const l = names[0]!;
  // A view whose right neatline stands just past the summit: the placed block (if it is right of the summit) is cut.
  const viewAt = (cx: number): View => ({ cx, cy: 305, k, w: 600, h: 400 });
  const edge = (v: View) => labelsAt(v, names, [], 1, hits, 6);
  const chance = (prior: Label[] = []): ViewChance => ({ places: lean, pieces: null, veil: 2, cap: CLEARING_HIDES, prior });
  // Find a centre where the zoom's own block is cut but the summit is in view.
  let cx = 705, cut: View | null = null;
  for (; cx > 500; cx -= 2) {
    const v = viewAt(cx), sx = toPxX(v, 705);
    if (sx < 600 - COLLAR - 2 && edge(v).length === 0) { cut = v; break; }
  }
  expect(cut).not.toBeNull();
  const second = labelsAt(cut!, names, [], 1, hits, 6, chance());
  expect(second.length).toBe(1);
  const b = [Math.round(toPxX(cut!, 705)) + second[0]!.dx, Math.round(toPxY(cut!, 305)) + second[0]!.dy];
  expect(b[0]! + second[0]!.w).toBeLessThanOrEqual(600 - COLLAR - 2);
  expect(b[0]!).toBeGreaterThanOrEqual(COLLAR + 2);
  // A step's pan the other way: the place it took is kept while it fits, rather than hopping.
  const v2 = viewAt(cx - 3);
  const kept = labelsAt(v2, names, [], 1, hits, 6, chance(second));
  expect([kept[0]!.dx, kept[0]!.dy]).toEqual([second[0]!.dx, second[0]!.dy]);
  void l;
});

test('a name stands on no other place’s drawn ground, and within 48 px of its own place’s outer contour', () => {
  // The ground on a grid of 10 units: the block's piece (0), the small island's (2), and a drawn piece (1) all round it.
  const ground = (drawn1: boolean): Pieces => {
    const nx = 100, ny = 80, s = 10, label = new Int32Array(nx * ny).fill(-1);
    for (let j = 0; j < ny; j++) for (let i = 0; i < nx; i++) {
      const x = i * s, y = j * s;
      if (x >= 290 && x <= 424 && y >= 190 && y <= 324) label[j * nx + i] = 0;
      else if (x >= 690 && x <= 720 && y >= 290 && y <= 320) label[j * nx + i] = 2;
      else if (x >= 560 && x <= 900 && y >= 150 && y <= 450) label[j * nx + i] = 1;
      else if (x >= 95 && x <= 105 && y >= 595 && y <= 605) label[j * nx + i] = 3;
    }
    return { x0: 0, y0: 0, s, nx, ny, label, drawn: Uint8Array.from([1, drawn1 ? 1 : 0, 1, 1]) };
  };
  const hits = gridOf(BLOCK);
  const lean = [P(4, 'lean / interop', 'core', 9, 705, 305, 2)];
  // Wrapped in another place's drawn ground, the small island's name has nowhere to stand; undrawn ground is open.
  expect(placeNames(1, [0, 0, 1000, 800], lean, hits, 4.8, ground(true))).toEqual([]);
  expect(placeNames(1, [0, 0, 1000, 800], lean, hits, 4.8, ground(false)).length).toBe(1);
  // A ring of grains 50 units round a summit whose ground is one sample: the nearest open ground is 64 px off, a
  // leader the rule allows, but about 59 px past the place's outer contour, so with the ground known it does not
  // stand there; it takes a clearing inside the ring instead, within reach.
  const ring: [number, number][] = [];
  for (let q = 0; q < 90; q++) ring.push([100 + 50 * Math.cos((q / 90) * 2 * Math.PI), 600 + 50 * Math.sin((q / 90) * 2 * Math.PI)]);
  const lone = [P(7, 'dotfiles / obsidian-style', 'dotfiles', 90, 100, 600, 3)];
  const ringHits = gridOf([[100, 600], ...ring]);
  const unknown = placeNames(1, [0, 0, 1000, 800], lone, ringHits, 4.8, null);
  expect([unknown.length, unknown[0]!.clearing]).toEqual([1, false]);
  const known = placeNames(1, [0, 0, 1000, 800], lone, ringHits, 4.8, ground(true));
  expect(known.every((l) => l.clearing)).toBe(true);
  for (const l of known) {
    const ld = leaderOf(100, 600, [100 + l.dx, 600 + l.dy, 100 + l.dx + l.w, 600 + l.dy + l.h]);
    expect(ld ? Math.hypot(ld[2] - 100, ld[3] - 600) : 0).toBeLessThanOrEqual(64);
  }
});

// Grains every 6 units over 300 to 800 by 200 to 600, but for a window of open water south-east of (500, 400) that
// only a bearing of 20 to 35 degrees reaches: east and south of the summit the grains run on, and at 45 the block
// would stand on them.
const OPEN_AT = { x0: 523, y0: 408, x1: 701, y1: 452 } as const;
const MOAT: [number, number][] = [];
for (let x = 300; x <= 800; x += 6) for (let y = 200; y <= 600; y += 6) if (x < OPEN_AT.x0 || x > OPEN_AT.x1 || y < OPEN_AT.y0 || y > OPEN_AT.y1) MOAT.push([x, y]);
// Its ground: the summit's piece (0) everywhere but the window, which is a piece of its own (1).
const moatGround = (owner?: Int32Array): Pieces => {
  const nx = 100, ny = 80, s = 10, label = new Int32Array(nx * ny).fill(-1);
  for (let j = 0; j < ny; j++) for (let i = 0; i < nx; i++) {
    const x = i * s, y = j * s;
    if (x >= 530 && x <= 700 && y >= 410 && y <= 450) label[j * nx + i] = 1;
    else if (x >= 290 && x <= 810 && y >= 190 && y <= 610) label[j * nx + i] = 0;
  }
  return { x0: 0, y0: 0, s, nx, ny, label, drawn: Uint8Array.from([1, 1]), ...(owner ? { owner } : {}) };
};

test('open ground off the compass’s eight points is found: a name stands at whatever bearing its open water lies', () => {
  const place = [P(9, 'warmup / ready', '', 50, 500, 400, 0)];
  // No clearing (cap 0): open ground or nothing.
  const got = placeNames(1, [0, 0, 1000, 800], place, gridOf(MOAT), 4.8, null, null, 2, 0);
  expect(got.length).toBe(1);
  const l = got[0]!, b = boxOf(l, 1);
  expect(l.clearing).toBe(false);
  // South-east of the summit, between east and the diagonal; its leader within reach, the block clear of every grain.
  expect(b[0]).toBeGreaterThan(500);
  expect(b[1]).toBeGreaterThan(400);
  const lead = leaderOf(500, 400, b)!;
  const bearing = (Math.atan2(lead[3] - 400, lead[2] - 500) * 180) / Math.PI;
  expect(bearing).toBeGreaterThan(5);
  expect(bearing).toBeLessThan(40);
  expect(Math.hypot(lead[2] - 500, lead[3] - 400)).toBeLessThanOrEqual(64);
  for (const [x, y] of MOAT) expect(x < b[0] - 10.8 || x > b[2] + 10.8 || y < b[1] - 10.8 || y > b[3] + 10.8).toBe(true);
});

test('a place’s own ground is every piece it holds the most of: a name may stand on its own outlying island, never on another’s', () => {
  const place = [P(9, 'warmup / ready', '', 50, 500, 400, 0)];
  const at = (ground: Pieces) => placeNames(1, [0, 0, 1000, 800], place, gridOf(MOAT), 4.8, ground, null, 2, 0);
  // The window is its own island: the name stands there.
  expect(at(moatGround(Int32Array.from([9, 9]))).map((l) => l.clearing)).toEqual([false]);
  // Another place's island, or ground whose owner is unknown: not there.
  expect(at(moatGround(Int32Array.from([9, 4])))).toEqual([]);
  expect(at(moatGround())).toEqual([]);
  // Whose ground a piece is: the place holding the most of the grains on it; two holding as many, nobody's.
  const g = moatGround();
  expect([...ownersOf(g, [600, 610, 620, 400, 410], [430, 430, 430, 300, 300], [9, 9, 4, 4, 7], 5)]).toEqual([-1, 9]);
  expect([...ownersOf(g, [600, 610, 400], [430, 430, 300], [9, 4, 4], 3)]).toEqual([4, -1]);
});

test('rank sets the size, truth sets the face: the five largest set large, a stamp at 22 or a term line at 15 in ink; the rest at 11', () => {
  const hits = gridOf(BLOCK);
  const at = placeNames(1, [0, 0, 1000, 800], [
    P(0, 'siftd / argument', 'siftd', 300, 306, 206, 1, true),
    P(4, 'beats / evaluative', 'core', 290, 705, 305, 2, true),
    P(2, 'siftd / lockfile', 'siftd', 150, 306, 308, 1),
  ], hits, 4.8, null);
  const by = (id: number) => at.find((l) => l.place === id)!;
  expect([by(0).px, by(0).termPx, by(0).text]).toEqual([22, 11, 'SIFTD']);
  expect([by(4).px, by(4).termPx, by(4).text, by(4).tone]).toEqual([11, 15, '', 'ink']);
  expect([by(2).px, by(2).termPx]).toEqual([11, 11]);
  // The block counts the 15 px line: taller and wider than at 11.
  expect(nameBlock('', 'beats / evaluative', '290', 0, 11, 15).h).toBe(18 + 7);
  expect(nameBlock('', 'beats / evaluative', '290', 0, 11, 15).w).toBeGreaterThan(nameBlock('', 'beats / evaluative', '290', 0).w);
});

test('a name on the sheet is never cut: the workspace whole, a long term line wrapped once at its best break', () => {
  expect(nameParts('-users-kaygee-code-siftd--7 / autofix', '-users-kaygee-code-siftd--7')).toEqual({ stamp: '-USERS-KAYGEE-CODE-SIFTD--7', term: 'autofix' });
  expect(nameParts('café / x', 'café').stamp).toBe('CAFE');
  expect(nameParts('東京 / x', '東京')).toEqual({ stamp: '', term: '東京 / x' });
  expect(termLines('beats / evaluative / misunderstanding', '157')).toEqual(['beats / evaluative', '/ misunderstanding']);
  expect(termLines('step', '1172')).toEqual(['step', '']);
  expect(termLines('verified_per_second_with_retries_on', '157')).toEqual(['verified_per_second_', 'with_retries_on']);
  expect(termLines('averyveryverylongwordwithnobreakatall', '3')).toEqual(['averyveryverylongwordwithnobreakatall', '']);
  // Every letter kept: the two lines joined are the term.
  const [l1, l2] = termLines('beats / evaluative / misunderstanding', '157');
  expect(`${l1} ${l2}`).toBe('beats / evaluative / misunderstanding');
  // Two lines: the block is a term line taller, as wide as its longer line.
  const one = nameBlock('', 'beats / evaluative', '157', 0), two = nameBlock('', 'beats / evaluative', '157', 0, 11, 11, '/ misunderstanding');
  expect(two.h).toBe(one.h + 13 + 1);
  // Placed whole: the label carries both lines.
  const at = placeNames(1, [0, 0, 1000, 800], [P(4, 'beats / evaluative / misunderstanding', 'core', 157, 705, 305, 2)], gridOf(BLOCK), 4.8, null);
  expect([at[0]!.term, at[0]!.term2]).toEqual(['beats / evaluative', '/ misunderstanding']);
});

/** A wire of one wide block (place 0, its summit deep inside) and a small island (place 1). */
function blockWire() {
  const ids: string[] = [], x: number[] = [], y: number[] = [], cluster: number[] = [];
  WIDE.forEach(([px, py], i) => { ids.push(`w${i}`); x.push(px / 500 - 1); y.push(py / 500 - 1); cluster.push(0); });
  // A knot at its middle, so its own peak is there.
  for (let i = 0; i < 100; i++) { ids.push(`k${i}`); x.push((415 + (i % 10) * 0.5) / 500 - 1); y.push((315 + Math.floor(i / 10) * 0.5) / 500 - 1); cluster.push(0); }
  for (let i = 0; i < 9; i++) { ids.push(`s${i}`); x.push(0.6 + (i % 3) * 0.01); y.push(-0.4 + Math.floor(i / 3) * 0.01); cluster.push(1); }
  return {
    ...WIRE,
    index: { ...WIRE.index, conversations_indexed: ids.length, conversations_total: ids.length },
    points: { ids, x, y, cluster, nn: [] },
    clusters: [
      { id: 0, size: WIDE.length, name: 'siftd / buried', terms: ['buried'], workspace: { name: 'siftd', path: '/s', share: 0.9 }, harness: null, centre: [-0.17, -0.17], exemplars: [] },
      { id: 1, size: 9, name: 'lean / interop', terms: ['interop'], workspace: null, harness: null, centre: [0.61, -0.39], exemplars: [] },
    ],
    unplaced: { count: 0, ids: [] },
  };
}

test('the legend’s count: the grains under the names’ clearings at this view, as the draw leaves them out, whatever the sift', () => {
  const a = toAtlas(blockWire(), 41);
  const view = sheetView(a, undefined, null, 1000, 700, -1, -1, 1, '', '', '');
  const clearings = view.labels.filter((l) => l.clearing);
  expect(clearings.length).toBeGreaterThan(0);
  const v = viewOf(a.extent, 1000, 700, -1, -1, 1), g = veilOf(1);
  let under = 0;
  for (let p = 0; p < a.n; p++) {
    const px = Math.round(toPxX(v, a.x[p]!)), py = Math.round(toPxY(v, a.y[p]!));
    if (clearings.some((l) => { const x0 = Math.round(toPxX(v, l.x)) + l.dx, y0 = Math.round(toPxY(v, l.y)) + l.dy; return px >= x0 - g && px <= x0 + l.w + g && py >= y0 - g && py <= y0 + l.h + g; })) under++;
  }
  expect(view.hidden).toBe(under);
  expect(view.hidden).toBeGreaterThan(0);
  // A sift changes nothing of it.
  const t = blankTargets(3);
  (t as { ids: readonly string[] }).ids = ['w0', 'w1', 's0'];
  expect(sheetView(a, t, null, 1000, 700, -1, -1, 1, '', '7d', '').hidden).toBe(view.hidden);
  // A sheet whose names all stand on open ground hides none.
  expect(sheetView(toAtlas(WIRE, 42), undefined, null, 1000, 700, -1, -1, 1, '', '', '').hidden).toBe(0);
});

test('a grain under a name’s clearing is not drawn, whole; every other grain is', () => {
  const a = toAtlas(WIRE, 31);
  const v = viewOf(a.extent, 1000, 700, -1, -1, 1);
  // Six grains in view: beads (each an arc, and by Day its shadow's).
  const arcs: number[][] = [];
  const ctx: any = new Proxy({ fillStyle: '', strokeStyle: '', lineWidth: 1 }, {
    get(target, k) { if (k in target) return (target as any)[k]; return (...args: number[]) => { if (k === 'arc' || k === 'fillRect') arcs.push(args); }; },
    set(target, k, val) { (target as any)[k] = val; return true; },
  });
  const P = paint(false);
  drawGrains(ctx, P, a, undefined, v, 1, 1);
  const all = arcs.length;
  expect(all % a.n).toBe(0);
  // A clearing over the first grain: it alone is left out (bead and shadow), and nothing is drawn inside the clearing.
  const gx = toPxX(v, a.x[0]!), gy = toPxY(v, a.y[0]!);
  const veil = [gx - 6, gy - 4, gx + 30, gy + 8];
  arcs.length = 0;
  drawGrains(ctx, P, a, undefined, v, 1, 1, [veil]);
  expect(arcs.length).toBe((all / a.n) * (a.n - 1));
  for (const [x, y] of arcs) expect(x! < veil[0]! - 1 || x! > veil[2]! + 1 || y! < veil[1]! - 1 || y! > veil[3]! + 1).toBe(true);
});

test('the names answer the sift: kept of size under a sift or a draft, quiet where nothing is kept, in a room kept for the widest figure', () => {
  const a = toAtlas(WIRE, 24);
  const t = blankTargets(5);
  (t as { ids: readonly string[] }).ids = ['b1', 'a1', 'a2', 'a3', 'x'];
  // The sift keeps a2 of place 0 and nothing of place 1 (the rest in a bay).
  t.f.set([HELD, HELD, 0, HELD, 0]);
  t.bay.set([0, 0, -1, 0, -1]);
  const names = (tt: typeof t | undefined, stack = '', draft = '') => sheetView(a, tt, null, 1000, 700, -1, -1, 1, '', stack, draft).labels.filter((l) => l.kind === 'place');
  const rest = names(undefined), sifted = names(t, '7d'), drafted = names(t, '', 'in:siftd');
  expect(rest.length).toBe(2);
  expect(rest.map((l) => [l.place, l.figure, l.none])).toEqual([[0, '3', false], [1, '3', false]].filter(([id]) => rest.some((l) => l.place === id)));
  for (const got of [sifted, drafted]) {
    expect(got.find((l) => l.place === 0)!.figure).toBe('1/3');
    expect(got.find((l) => l.place === 0)!.none).toBe(false);
    expect(got.find((l) => l.place === 1)!.figure).toBe('0/3');
    expect(got.find((l) => l.place === 1)!.none).toBe(true);
    // No name moves or changes its box.
    expect(got.map((l) => [l.key, l.dx, l.dy, l.w, l.h])).toEqual(rest.map((l) => [l.key, l.dx, l.dy, l.w, l.h]));
  }
  // The room is the widest figure's: the block holds `size/size` beside the term.
  for (const l of rest) expect(l.fw).toBe(Math.ceil(monoWidth(`${a.clusters.find((c) => c.id === l.place)!.size}/${a.clusters.find((c) => c.id === l.place)!.size}`, 11)));
});

test('a name’s figure follows its term at one word space; the room kept for the widest figure lies empty after it', () => {
  // One space of the term line's face: 0.65 em at 11 px, and at 15 for a large term-only name.
  expect(wordSpace(11)).toBeCloseTo(monoWidth(' ', 11), 9);
  expect(wordSpace(15)).toBeCloseTo(0.65 * 15, 9);
  // The block is the term, the word space and the room, and no more (the padding and the border either side).
  expect(nameBlock('', 'lean / interop', figureRoom(663), 0).w).toBe(Math.ceil(monoWidth('lean / interop', 11) + wordSpace(11) + monoWidth('663/663', 11)) + 2 * (4 + 1.5));
  expect(nameBlock('', 'warmup / ready', figureRoom(1056), 0, 11, 15).w).toBe(Math.ceil(monoWidth('warmup / ready', 15) + wordSpace(15) + monoWidth('1056/1056', 11)) + 2 * (4 + 1.5));
  const a = toAtlas(WIRE, 26);
  const labels = sheetView(a, undefined, null, 1000, 700, -1, -1, 1, '', '', '').labels.filter((l) => l.kind === 'place');
  expect(labels.length).toBeGreaterThan(0);
  for (const l of labels) expect(l.space).toBeCloseTo(wordSpace(l.termPx), 9);
  // The view: the term's margin is that space, and the figure starts at its left in its room (never right-aligned,
  // which stood it off its term across the room).
  const src = readFileSync(join(import.meta.dir, '..', 'atlas.contract'), 'utf8');
  const figure = src.split('\n').find((s) => s.includes('testId=`atlas-figure-'))!;
  expect(figure).toContain('width=l.fw');
  expect(figure).toContain('text-align="left"');
  expect(figure).not.toContain('text-align="right"');
  const term = src.split('\n')[src.split('\n').indexOf(figure) - 1]!;
  expect(term).toContain('margin-right=l.space');
});

test('the place of attention: every one of its grains in view ringed in pyrite, and nothing else', () => {
  const a = toAtlas(WIRE, 25);
  const v = viewOf(a.extent, 1000, 700, -1, -1, 1);
  const rects: number[][] = [];
  const ctx: any = new Proxy({ strokeStyle: '', lineWidth: 1 }, {
    get(target, k) { if (k in target) return (target as any)[k]; return (...args: number[]) => { if (k === 'rect') rects.push(args); }; },
    set(target, k, val) { (target as any)[k] = val; return true; },
  });
  const P = paint(false);
  expect(drawAttention(ctx, P, a, v, 1, 1)).toBe(3);
  expect(ctx.strokeStyle).toBe(P.t.kept);
  // Each ring stands round one of place 1's grains (b1, b2, b3), centred on it.
  for (const [x, y, w, h] of rects) expect([3, 4, 5].some((p) => Math.abs(x! + w! / 2 - toPxX(v, a.x[p]!)) < 1e-6 && Math.abs(y! + h! / 2 - toPxY(v, a.y[p]!)) < 1e-6)).toBe(true);
  // Whole or not at all (A11): a name's box over b2 leaves its ring out, and no ring drawn meets the box grown by 2 px.
  const bx = Math.round(toPxX(v, a.x[4]!)) - 3, by = Math.round(toPxY(v, a.y[4]!)) - 5;
  const name = { key: 'p0', kind: 'place', place: 0, id: '', text: '', term: 'x', term2: '', token: '', x: toSheetX(v, bx), y: toSheetY(v, by), dx: 0, dy: 0, w: 40, h: 14, track: 0, px: 11, termPx: 11, tone: 'ink', height: '3', fw: 0, on: false, clearing: false, hides: 0 } as Label;
  rects.length = 0;
  expect(drawAttention(ctx, P, a, v, 1, 1, [name])).toBe(2);
  const nb = [Math.round(toPxX(v, name.x)) - 2, Math.round(toPxY(v, name.y)) - 2, Math.round(toPxX(v, name.x)) + 42, Math.round(toPxY(v, name.y)) + 16];
  for (const [x, y, w, h] of rects) expect(x! + w! < nb[0]! || x! > nb[2]! || y! + h! < nb[1]! || y! > nb[3]!).toBe(true);
  expect(ringsOf(a, v, 1, 1, [name]).under).toBe(1);
  // The card says so, on a line of its own, and its exemplars end that much lower; with none under, nothing changes.
  const card = { id: 1, head: '', term: 'x', square: 'A1', kept: '3 of 3', cost: '–', workspace: '', workspaceShare: '', harness: '', harnessShare: '', agents: '', opens: '', opensShare: '', first: 0, last: 0, under: '', exemplars: [{ id: 'b2', title: 't', cost: '–', bottom: 100 }] };
  expect(underNames([card], 1, 5)[0]!.under).toBe('5 under names');
  expect(underNames([card], 1, 5)[0]!.exemplars[0]!.bottom).toBe(117);
  expect(underNames([card], 1, 0)).toEqual([card]);
  expect(underNames([card], 2, 5)).toEqual([card]);
});

test('a sift never moves a name: the names that print under it are the unsifted ones, each in its own box, or fewer', () => {
  const a = toAtlas(WIRE, 23);
  const t = blankTargets(5);
  (t as { ids: readonly string[] }).ids = ['b1', 'a1', 'a2', 'a3', 'x'];
  t.f.set([HELD, HELD, 0, HELD, 0]);
  const at = (tt: typeof t | undefined, claim = '', stack = '', draft = '') =>
    sheetView(a, tt, null, 1000, 700, -1, -1, 1, claim, stack, draft).labels.filter((l) => l.kind === 'place').map((l) => [l.key, l.dx, l.dy, l.w, l.h]);
  const whole = at(undefined);
  expect(whole.length).toBeGreaterThan(0);
  // Names on open ground are untouched by any sift.
  expect(at(t)).toEqual(whole);
  expect(at(t, '-0.9,-0.5,0.2,-0.5,0.2,0.5', 'by:anthropic|7d', 'in:siftd')).toEqual(whole);
  // On a sheet with a clearing: under a narrow sift that keeps a grain under it, that name steps down and no other
  // moves; under a broad one nothing steps down.
  const b = toAtlas(blockWire(), 43);
  const box = (tt: ReturnType<typeof blankTargets> | undefined, stack: string) => sheetView(b, tt, null, 1000, 700, -1, -1, 1, '', stack, '').labels.filter((l) => l.kind === 'place').map((l) => JSON.stringify([l.key, l.dx, l.dy, l.w, l.h]));
  const plain = box(undefined, '');
  for (const tt of [keptOf(b, underClearing(b).slice(0, 3)), keptOf(b, b.ids.slice())]) for (const l of box(tt, '7d')) expect(plain).toContain(l);
  expect(box(keptOf(b, underClearing(b).slice(0, 3)), '7d').length).toBe(plain.length - 1);
  expect(box(keptOf(b, b.ids.slice()), '7d')).toEqual(plain);
});

/** Targets keeping exactly `ids` (every other grain of the sheet held). */
function keptOf(a: ReturnType<typeof toAtlas>, ids: string[]) {
  const t = blankTargets(ids.length);
  (t as { ids: readonly string[] }).ids = ids;
  return t;
}
/** The grains under the unsifted sheet's clearings at the whole view (1000 by 700), as the draw leaves them out. */
function underClearing(a: ReturnType<typeof toAtlas>): string[] {
  const view = sheetView(a, undefined, null, 1000, 700, -1, -1, 1, '', '', '');
  const v = viewOf(a.extent, 1000, 700, -1, -1, 1), g = veilOf(1), out: string[] = [];
  for (let p = 0; p < a.n; p++) {
    const px = Math.round(toPxX(v, a.x[p]!)), py = Math.round(toPxY(v, a.y[p]!));
    if (view.labels.some((l) => { if (!l.clearing) return false; const x0 = Math.round(toPxX(v, l.x)) + l.dx, y0 = Math.round(toPxY(v, l.y)) + l.dy; return px >= x0 - g && px <= x0 + l.w + g && py >= y0 - g && py <= y0 + l.h + g; })) out.push(a.ids[p]!);
  }
  return out;
}

test('a narrow sift’s kept grains are never hidden: every kept bead in view is painted, and the legend says how many kept a broad one hides', () => {
  const a = toAtlas(blockWire(), 44);
  const under = underClearing(a);
  expect(under.length).toBeGreaterThan(3);
  const v = viewOf(a.extent, 1000, 700, -1, -1, 1);
  const ctx: any = new Proxy({ fillStyle: '', strokeStyle: '', lineWidth: 1 }, {
    get(target, k) { if (k in target) return (target as any)[k]; return () => {}; },
    set(target, k, val) { (target as any)[k] = val; return true; },
  });
  // Narrow: three kept under the clearing and one on the island. Every one of them is painted, as beads.
  const narrow = keptOf(a, [...under.slice(0, 3), 's0']);
  const sifted = sheetView(a, narrow, null, 1000, 700, -1, -1, 1, '', '7d', '');
  expect(sifted.hiddenKept).toBe(0);
  const pass = drawGrains(ctx, paint(false), a, narrow, v, 1, 1, clearingsIn(v, a.seq, 1, sifted.names));
  expect(pass.beads).toBe(true);
  expect(pass.keptInView).toBe(4);
  expect(pass.keptPainted).toBe(pass.keptInView);
  // A draft is a sift too.
  expect(sheetView(a, narrow, null, 1000, 700, -1, -1, 1, '', '', 'in:siftd').labels.length).toBe(sifted.labels.length);
  // Broad (every grain kept, past the beads' count): the clearings stand, and the legend counts the kept they hide.
  const broad = keptOf(a, a.ids.slice());
  const wide = sheetView(a, broad, null, 1000, 700, -1, -1, 1, '', '7d', '');
  expect(wide.hidden).toBeGreaterThan(0);
  expect(wide.hiddenKept).toBe(wide.hidden);
  // With no sift standing the legend says nothing of the kept.
  expect(sheetView(a, undefined, null, 1000, 700, -1, -1, 1, '', '', '').hiddenKept).toBe(-1);
});

test('a narrow sift’s kept bead is whole: no kept bead’s disc meets a printed plate, and the held place is placed afresh clear of them (R5-2)', () => {
  // A grain beside the clearing's plate (box and veil): its centre is outside, so the old test let it be kept under a
  // printed name, but its bead (3.8 px) reaches in.
  const a = toAtlas(blockWire(), 46), v = viewOf(a.extent, 1000, 700, -1, -1, 1), g = veilOf(1);
  const plain = sheetView(a, undefined, null, 1000, 700, -1, -1, 1, '', '', '');
  const lit = plain.labels.find((l) => l.clearing)!;
  const p0 = veilBox(lit, v, g);
  const near = a.ids.filter((_, p) => {
    const x = toPxX(v, a.x[p]!), y = toPxY(v, a.y[p]!), rx = Math.round(x), ry = Math.round(y);
    if (rx >= p0[0] && rx <= p0[2] && ry >= p0[1] && ry <= p0[3]) return false;
    const dx = Math.max(p0[0] - x, 0, x - p0[2]), dy = Math.max(p0[1] - y, 0, y - p0[3]);
    return dx * dx + dy * dy < 3.8 * 3.8;
  });
  expect(near.length).toBeGreaterThan(0);
  const t = keptOf(a, [near[0]!, 's0']), kept = keptPx(a, t, v, 1);
  expect(kept.n).toBe(2);
  expect(kept.r[0]!).toBeCloseTo(3.8, 6);
  const meets = (b: readonly number[]) => [...kept.cx].some((x, j) => [0, 1].some((s) => {
    const dx = Math.max(b[0]! - (x + s), 0, x + s - b[2]!), dy = Math.max(b[1]! - (kept.cy[j]! + s), 0, kept.cy[j]! + s - b[3]!);
    return dx * dx + dy * dy < kept.r[j]! * kept.r[j]!;
  }));
  // Under the sift the name whose plate would cut it steps down; every other stands where it stood.
  const sifted = sheetView(a, t, null, 1000, 700, -1, -1, 1, '', '7d', '');
  expect(sifted.labels.some((l) => l.place === lit.place)).toBe(false);
  expect(sifted.labels.length).toBe(plain.labels.length - 1);
  for (const l of sifted.labels) expect(meets(veilBox(l, v, g))).toBe(false);
  // Held from its row, it is placed afresh: it prints, elsewhere, and its plate meets no kept bead either.
  const held = sheetView(a, t, null, 1000, 700, -1, -1, 1, '', '7d', '', lit.place).labels.find((l) => l.place === lit.place)!;
  expect(held).toBeDefined();
  expect(veilBox(held, v, g)).not.toEqual(p0);
  expect(meets(veilBox(held, v, g))).toBe(false);
});

test('the sheet says how much of the archive is on it: the surveyed of all, the kept it can show, the rest', () => {
  const a = toAtlas(WIRE, 24);
  const t = blankTargets(5);
  (t as { ids: readonly string[] }).ids = ['b1', 'a1', 'a2', 'a3', 'x'];
  t.f.set([0, HELD, 0, 0, 0]);
  const v = sheetView(a, t, null, 1000, 700, -1, -1, 1, '', '', '');
  // 6 of 7 surveyed; of the four kept, x is not on the sheet and a1 is held: three it can show.
  expect([v.surveyed, v.unsurveyed, v.shown]).toEqual(['6 OF 7 SURVEYED', 1, 3]);
  expect(sheetView(a, undefined, null, 1000, 700, -1, -1, 1, '', '', '').shown).toBe(6);
  const whole = toAtlas({ ...WIRE, index: { ...WIRE.index, conversations_total: 6 } }, 25);
  expect([sheetView(whole, t, null, 1000, 700, -1, -1, 1, '', '', '').surveyed]).toEqual(['']);
  expect(shownOf(whole, t)).toBe(3);
});

test('a claim is closed and simplified to at most 24 vertices, and its token survives canon() and reads back', () => {
  const raw: number[] = [];
  for (let k = 0; k < 400; k++) { const t = (k / 400) * Math.PI * 2; raw.push(500 + 100 * Math.cos(t) + (k % 3) * 0.01, 400 + 60 * Math.sin(t)); }
  const poly = closeClaim(raw);
  expect(poly.length / 2).toBeLessThanOrEqual(CLAIM_MAX);
  expect(poly.length / 2).toBeGreaterThanOrEqual(6);
  const tok = claimToken(poly, '5F1C9A2E');
  expect(tok.length).toBeLessThanOrEqual(400);
  expect(tok.includes(' ') || tok.includes('|')).toBe(false);
  const back = readAtlasToken(canon(tok).slice(6))!;
  expect(back.survey).toBe('5f1c9a');
  expect(back.poly).toEqual(poly);
  expect(inPolygon(500, 400, back.poly)).toBe(true);
  expect(inPolygon(650, 400, back.poly)).toBe(false);
  expect(claimOf('1,2,3')).toEqual([]);
  expect(claimOf('')).toEqual([]);
  expect(closeClaim([1, 2])).toEqual([]);
  // A stroke drawn straight, corner to corner, stakes the box it spans.
  expect(closeClaim([100, 200, 150, 260, 200, 330, 250, 400])).toEqual([100, 200, 250, 200, 250, 400, 100, 400]);
  expect(closeClaim([100, 200, 300, 200])).toEqual([]);
  // The claims a stack and a draft hold, on this survey only: committed, then drafted; turned over said so.
  const ks = claimsIn(`in:siftd|-${tok.toLowerCase()}`, tok.toLowerCase(), '5f1c9a2e');
  expect(ks.map((k) => [k.draft, k.negate])).toEqual([[false, true], [true, false]]);
  expect(claimsIn(tok.toLowerCase(), '', 'deadbeef')).toEqual([]);
});

test('a claim’s papers: the grains inside, the kept of them, their cost; the corpus mapped onto the sheet', () => {
  const a = toAtlas(WIRE, 21);
  // The corpus in its own order: b1, a1, a2, a3, x (not on the sheet); a1 held; b1 unpriced.
  const t = blankTargets(5);
  (t as { ids: readonly string[] }).ids = ['b1', 'a1', 'a2', 'a3', 'x'];
  t.f.set([0, HELD, 0, 0, 0]);
  t.cost.set([NaN, 3, 2.5, 1, 9]);
  const of = corpusOf(a, t);
  expect([...of]).toEqual([1, 2, 3, 0, -1, -1]);
  expect([...corpusOf(a, t)]).toEqual([1, 2, 3, 0, -1, -1]);
  expect([0, 1, 2, 3].map((p) => keeps(t, of, p))).toEqual([false, true, true, true]);
  // Round cluster 0 (x 50 to 150, y 200 to 300).
  const papers = papersOf([20, 180, 180, 180, 180, 320, 20, 320], a, t, null, squareOf);
  expect([papers.count, papers.kept, papers.cost, papers.squares]).toEqual([3, 2, '$3.50', 'A2 to B4']);
  // Cost steps: four by the priced costs' 40th, 75th and 93rd percentiles; unpriced apart.
  const steps = costSteps(Float32Array.from([NaN, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10]));
  expect(steps[0]).toBe(UNPRICED);
  expect([...steps.slice(1)]).toEqual([0, 0, 0, 0, 1, 1, 1, 2, 2, 3]);
});

test('held is matte, by Day as by Night: one neutral for every lab, with no hue by Day (OKLab chroma under 0.02)', () => {
  expect(heldOf(false)).toBe(HELD_DAY);
  expect(heldOf(true)).toBe(HELD_NIGHT);
  expect(HELD_DAY).toBe(LIGHT.line);
  expect(oklchOf(HELD_DAY)[1]).toBeLessThan(0.02);
  // By Night the unexposed print: the paper (chalk over the bath), at half strength, the same for every lab.
  expect(HELD_NIGHT.startsWith('rgba(') || HELD_NIGHT.startsWith('#')).toBe(true);
  expect(oklchOf(PAPER)[1]).toBeLessThan(0.05);
});

test("the legend draws the contours with the sheet's own tokens and widths, Day and Night", () => {
  const src = readFileSync(join(import.meta.dir, '..', 'atlas.contract'), 'utf8');
  const legend = src.indexOf('testId="atlas-legend"');
  const end = src.indexOf('text (atlas.cell * k <= 26', legend);
  expect(legend).toBeGreaterThanOrEqual(0);
  expect(end).toBeGreaterThan(legend);
  const block = src.slice(legend, end);
  const D = CONTOUR.day, N = CONTOUR.night;
  // Ordinary: Day's lit (with its highlight) and shade, Night's one chalk.
  expect(block).toContain(`stroke="var(--${D.highlight})" stroke-width=1`);
  expect(block).toContain(`stroke="var(--${D.tokens[0]})" stroke-width=${D.widths[0]}`);
  expect(block).toContain(`stroke=(dark ? "var(--${N.tokens[2]})" : "var(--${D.tokens[2]})") stroke-width=(dark ? ${N.widths[2]} : ${D.widths[2]})`);
  // Index: Day's lit and shade, Night's one.
  expect(block).toContain(`stroke=(dark ? "var(--${N.tokens[3]})" : "var(--${D.tokens[3]})") stroke-width=(dark ? ${N.widths[3]} : ${D.widths[3]})`);
  expect(block).toContain(`stroke=(dark ? "var(--${N.tokens[5]})" : "var(--${D.tokens[5]})") stroke-width=(dark ? ${N.widths[5]} : ${D.widths[5]})`);
  // Every contour is opaque and a whole line: no step is the floor's own colour or under 1 px.
  for (const K of [D, N]) for (const w of K.widths) expect(w).toBeGreaterThanOrEqual(1);
  expect(D.tokens.includes('raised' as never)).toBe(false);
  // An index line is heavier than the ordinary in each step.
  for (const K of [D, N]) for (let s = 0; s < 3; s++) expect(K.widths[s + 3]!).toBeGreaterThan(K.widths[s]!);
});

test('the ground is re-cut with zoom: sampled at the survey cell halved or doubled to 6 to 12 px on screen, on the one anchored grid; smoothed twice', () => {
  // A cell of 8 units: at 1.15 px a unit it is 9.2 px (kept); at 4 px a unit 32 px, halved twice to 8 px; at 0.4, doubled to 6.4 px.
  expect(sampleAt(8, 1.15)).toBe(8);
  expect(sampleAt(8, 4)).toBe(2);
  expect(sampleAt(8, 0.4)).toBe(16);
  for (const k of [0.3, 0.9, 1.7, 3.3, 9, 27]) { const s = sampleAt(8, k); expect(s * k).toBeGreaterThanOrEqual(6); expect(s * k).toBeLessThanOrEqual(12); expect(Math.abs(Math.log2(s / 8) % 1)).toBe(0); }
  // It changes only when the zoom crosses a doubling.
  expect(sampleAt(8, 2.0)).toBe(sampleAt(8, 2.9));
  // Chaikin: a ring stays a ring (it ends where it began), corners are cut, an open line keeps its ends.
  const square = [0, 0, 10, 0, 10, 10, 0, 10, 0, 0];
  const ring = chaikin(square, 2);
  expect(ring.length / 2).toBe(2 * 2 * 4 + 1);
  expect([ring[0], ring[1]]).toEqual([ring[ring.length - 2], ring[ring.length - 1]]);
  for (let i = 0; i < ring.length; i += 2) expect(Math.hypot(ring[i]! - 5, ring[i + 1]! - 5)).toBeLessThan(Math.hypot(5, 5));
  const open = chaikin([0, 0, 10, 0, 10, 10], 1);
  expect([open[0], open[1], open[open.length - 2], open[open.length - 1]]).toEqual([0, 0, 10, 10]);
  // The deepest zoom: the map's shorter side still spans six bandwidths.
  expect(zoomMaxOf(9, 1.15, 724)).toBeCloseTo(724 / (6 * 9 * 1.15), 9);
  expect(zoomMaxOf(9, 1.15, 50)).toBe(2);
});

test('the place of attention prints its name ahead of every other, on a clearing if need be; without it the names are as they were', () => {
  // A summit in the middle of a wide block: no open ground within reach, so only a clearing names it.
  const all = [P(3, 'deep / inland', '', 40, 417, 317, 0), P(5, 'lean / interop', 'core', 9, 705, 305, 2)];
  const hits = gridOf(WIDE);
  const v: View = { cx: 500, cy: 400, k: 1, w: 1000, h: 800 };
  const before = labelsAt(v, [], [], 1, hits, 4.8, null);
  expect(before).toEqual([]);
  const got = precede(v, before, all[0]!, all, hits, 4.8, null, 2);
  expect(got.map((l) => [l.place, l.clearing])).toEqual([[3, true]]);
  // A printed name in its way steps aside while it has attention.
  const inWay: Label = { ...got[0]!, key: 'p5', place: 5, x: all[0]!.x, y: all[0]!.y, clearing: false };
  expect(precede(v, [inWay], all[0]!, all, hits, 4.8, null, 2).map((l) => l.place)).toEqual([3]);
  // A place already printed keeps its place, and the others theirs.
  expect(precede(v, got, all[0]!, all, hits, 4.8, null, 2)).toEqual(got);
  // A place whose summit is out of view is not printed.
  expect(precede(v, [], P(8, 'far / away', '', 5, 5000, 5000, 1), all, hits, 4.8, null, 2)).toEqual([]);
});

test('the sheet prints the attended name and lets it go: with attention gone the labels are exactly as before', () => {
  const a = toAtlas(WIRE, 27);
  const names = (attend: number) => sheetView(a, undefined, null, 1000, 700, -1, -1, 1, '', '', '', attend).labels.filter((l) => l.kind === 'place');
  const rest = names(-1);
  expect(rest.length).toBeGreaterThan(0);
  for (const p of a.clusters) {
    const lit = names(p.id);
    // A printed name stays printed while it has attention; and with attention gone every name is where it was.
    if (rest.some((l) => l.place === p.id)) expect(lit.some((l) => l.place === p.id)).toBe(true);
    expect(sheetView(a, undefined, null, 1000, 700, -1, -1, 1, '', '', '', p.id).heed).toBe(p.id);
    expect(names(-1)).toEqual(rest);
  }
});

/** A wire whose one large place lies in ground too dense for any clearing under the cap (place 0), and an island (1). */
function denseWire() {
  const ids: string[] = [], x: number[] = [], y: number[] = [], cluster: number[] = [];
  for (let i = 0; i < 10000; i++) { ids.push(`d${i}`); x.push(-0.2 + (i % 100) * 0.002); y.push(-0.2 + Math.floor(i / 100) * 0.002); cluster.push(0); }
  for (let i = 0; i < 100; i++) { ids.push(`k${i}`); x.push(-0.1 + (i % 10) * 0.0003); y.push(-0.1 + Math.floor(i / 10) * 0.0003); cluster.push(0); }
  for (let i = 0; i < 9; i++) { ids.push(`s${i}`); x.push(0.6 + (i % 3) * 0.01); y.push(-0.4 + Math.floor(i / 3) * 0.01); cluster.push(1); }
  return { ...blockWire(), points: { ids, x, y, cluster, nn: [] }, index: { ...WIRE.index, conversations_indexed: ids.length, conversations_total: ids.length } };
}

test('the place of attention prints its name, on a clearing if need be, and no grain is painted under it; the draw asks for the frame', () => {
  seedAtlas(denseWire());
  const a = latestAtlas();
  const plain = sheetView(a, undefined, null, 1000, 700, -1, -1, 1, '', '', '');
  expect(plain.labels.some((l) => l.place === 0)).toBe(false);
  const lit = sheetView(a, undefined, null, 1000, 700, -1, -1, 1, '', '', '', 0);
  const own = lit.labels.find((l) => l.place === 0)!;
  expect(own.clearing).toBe(true);
  expect(lit.hidden - plain.hidden).toBeGreaterThan(CLEARING_HIDES);
  expect(lit.names).not.toBe(plain.names);
  // No grain painted under the attended clearing.
  const v = viewOf(a.extent, 1000, 700, -1, -1, 1), b = veilBox(own, v, veilOf(1));
  const centers: [number, number][] = [];
  const noop = () => {};
  const ctx = {
    fillStyle: '', strokeStyle: '', lineWidth: 1,
    arc(x: number, y: number) { centers.push([x, y]); },
    fillRect(x: number, y: number, w: number, h: number) { centers.push([x + w / 2, y + h / 2]); },
    beginPath: noop, clearRect: noop, clip: noop, fill: noop, fillText: noop,
    lineTo: noop, moveTo: noop, rect: noop, restore: noop, save: noop, stroke: noop,
  } as Parameters<typeof drawSheet>[0];
  const under = ([x, y]: [number, number]) => x >= b[0] + 1 && x <= b[2] - 1 && y >= b[1] + 1 && y <= b[3] - 1;
  const frame = (cause: Parameters<typeof drawSheet>[2]['cause']): Parameters<typeof drawSheet>[2] => ({
    causes: [cause], time: 0, width: 1000, height: 700, scale: 1, mounted: 1, cause, pixelWidth: 1000, pixelHeight: 700,
  });
  const args = (heed: number, names: number) => [a.seq, -1, -1, -1, 1, -1, -1, 1, 0, true, '', '', heed, names];
  drawSheet(ctx, args(-1, plain.names), frame('mount'));
  expect(centers.some(under)).toBe(true);
  expect(drawSheet(ctx, args(0, lit.names), frame('args'))).toBe(true);
  centers.length = 0;
  drawSheet(ctx, args(0, lit.names), frame('frame'));
  expect(centers.length).toBeGreaterThan(0);
  expect(centers.some(under)).toBe(false);
  // Under a narrow sift keeping grains under that clearing, the attended name takes the next least that hides none
  // of them (A10's rule, like any name's).
  const keptThere = a.ids.filter((_, p) => { const px = Math.round(toPxX(v, a.x[p]!)), py = Math.round(toPxY(v, a.y[p]!)); return px >= b[0] && px <= b[2] && py >= b[1] && py <= b[3]; }).slice(0, 3);
  expect(keptThere.length).toBe(3);
  const narrow = sheetView(a, keptOf(a, keptThere), null, 1000, 700, -1, -1, 1, '', '7d', '', 0);
  const moved = narrow.labels.find((l) => l.place === 0)!;
  expect(moved.clearing).toBe(true);
  expect(narrow.hiddenKept).toBe(0);
  // With attention gone every name is where it was.
  expect(sheetView(a, undefined, null, 1000, 700, -1, -1, 1, '', '', '').labels).toEqual(plain.labels);
  seedAtlas(null);
});

test('the loupe card says the place a grain is in: its name, square and size, broken at spaces, never cut', () => {
  const a = toAtlas(WIRE, 28);
  const one = placeLineOf(a, 0, 1000);
  expect(one).toEqual({ text: 'siftd / sieve · A2 · 3', lines: 1 });
  // A narrow room breaks it at spaces: every word whole, nothing dropped.
  const narrow = placeLineOf(a, 0, 40);
  expect(narrow.lines).toBeGreaterThan(1);
  expect(narrow.text.split('\n').join(' ')).toBe(one.text);
  // A grain in no place says nothing.
  const withoutPlace = toAtlas({ ...WIRE, points: { ...WIRE.points, cluster: [0, 0, 0, 1, 1, -1] } }, 29);
  expect(placeLineOf(withoutPlace, 5, 1000)).toEqual({ text: '', lines: 0 });
});

test('a closed ring under three strokes across is not drawn; a larger ring and an open line are', () => {
  // By Day an ordinary ring's heaviest stroke is 2 px: 6 px across is the least drawn.
  expect(blot(5.9, 1, 2)).toBe(true);
  expect(blot(6, 1, 2)).toBe(false);
  expect(blot(3, 2, 2)).toBe(false);
  expect(blot(0, 1, 2)).toBe(false);
  // The contours know each ring's larger side, and 0 for an open line.
  const ring = [0, 0, 4, 0, 4, 2, 0, 2, 0, 0], open = [0, 0, 10, 0, 10, 10];
  const span = spansOf(Float32Array.from([...ring, ...open]), Int32Array.from([0, 5, 8]));
  expect([...span]).toEqual([4, 0]);
});

test('a title is fitted to the room found for it: whole, or its first words whole on two lines or one, never an ellipsis; a harness preamble is no title', () => {
  expect(titleSettings('short').map((t) => t.text)).toEqual(['short']);
  // Whole or not at all (A14): a title too long for two lines is left out, never its first words alone.
  expect(titleSettings('word '.repeat(80))).toEqual([]);
  const two = titleSettings('Excited to try working with the new survey sheet on the whole archive today');
  expect(two.length).toBe(1);
  expect(two[0]!.text.split('\n').length).toBe(2);
  expect(two[0]!.text.replace('\n', ' ')).toBe('Excited to try working with the new survey sheet on the whole archive today');
  for (const line of two[0]!.text.split('\n')) expect(sansWidth(line, 12, 500)).toBeLessThanOrEqual(TITLE_MAX);
  expect(two[0]!.h).toBe(2 * 15 + 4);
  for (const p of ['Warmup', '/clear', '[SUGGESTION MODE: Suggest the next', '<environment_context> cwd here', '<command-name>/model</command-name> x', '<teammate-message> from a peer', '<recommended_plugins> a b c', '# AGENTS.md for the whole repo', 'This session is being continued from a previous', 'Implement the following plan: # the plan',
    '[Request interrupted by user for tool use]', '# Eval Context You are working in an Obsidian vault', '{ "file": "a.md" }',
    // A listed tag that carries attributes is the same tag.
    '<teammate-message teammate_id="team-lead" color="blue"> the plan is', '  <environment_context cwd="/x">']) {
    expect(isPreamble(p)).toBe(true);
    expect(titled(p)).toBe(false);
  }
  // An unlisted tag, or a listed one's name as a prefix of another, is not.
  expect(isPreamble('<teammate-messages> plural')).toBe(false);
  expect(isPreamble('<div class="x"> hello there friend')).toBe(false);
  expect(titled('Fix the warmup in the scheduler')).toBe(true);
});

test('a zoom returned to prints what it printed when first placed (even after attention changes)', () => {
  const a = toAtlas(WIRE, 61);
  const at = (z: number, attend = -1) => JSON.stringify(sheetView(a, undefined, null, 1000, 700, -1, -1, z, '', '', '', attend, attend).labels);
  const first = [1, 1.7, 2.4, 3.3].map((z) => at(z));
  // Out and back, and again with a place held: each zoom as it was, whatever came between.
  expect([3.3, 2.4, 1.7, 1].map((z) => at(z))).toEqual([...first].reverse());
  const held = at(1.7, 0);
  // The same as on a survey never placed before (nothing kept for it).
  expect(JSON.stringify(sheetView(toAtlas(WIRE, 62), undefined, null, 1000, 700, -1, -1, 1.7, '', '', '', 0, 0).labels)).toBe(held);
});
