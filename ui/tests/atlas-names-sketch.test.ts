// The Atlas's names, the sketch round (`?names=`, lib/atlas/names.ts `NamesMode`): with no switch nothing changes;
// a plate never overlaps another name or plate or leaves the frame, and says how many grains it hides; a mark
// stands by its own triangle; a sift still moves nothing. A prototype's tests: they go with the switch.
import { afterEach, expect, test } from 'bun:test';
import { Census, Occupancy, PLATE_HIDES, leaderOf, markBlock, placeNames, segmentInBox, type Label, type PlaceIn } from '../lib/atlas/names';
import { setNamesMode, sheetView } from '../lib/atlas/sources';
import { buildGrid } from '../lib/field/grid';
import { toAtlas } from '../lib/atlas/data';
import { ATLAS_WIRE as WIRE } from './fixtures';

const gridOf = (pts: readonly (readonly [number, number])[]) =>
  buildGrid(Float32Array.from(pts.map((p) => p[0])), Float32Array.from(pts.map((p) => p[1])), new Float32Array(pts.length), pts.length, 1000, 1000, () => true);
// A dense block (300 to 414 by 200 to 314) whose middle has no open ground, and a small island at 700, 300.
const BLOCK: [number, number][] = [];
for (let i = 0; i < 400; i++) BLOCK.push([300 + (i % 20) * 6, 200 + Math.floor(i / 20) * 6]);
for (let i = 0; i < 9; i++) BLOCK.push([700 + (i % 3) * 5, 300 + Math.floor(i / 3) * 5]);
const P = (id: number, name: string, size: number, x: number, y: number, island: number, big = false): PlaceIn =>
  ({ id, name, workspace: 'siftd', size, x, y, island, token: `t${id}`, on: false, big });
const PLACES = [
  P(0, 'siftd / argument', 300, 306, 206, 1, true),
  P(1, 'siftd / step', 200, 408, 206, 1),
  P(2, 'siftd / lockfile', 150, 306, 308, 1),
  P(3, 'siftd / buried', 120, 357, 257, 1),
  P(4, 'lean / interop', 9, 705, 305, 2),
  P(5, 'siftd / helper', 110, 408, 308, 1),
  P(6, 'siftd / fixtures', 100, 357, 206, 1),
];
const boxOf = (l: Label, k: number): [number, number, number, number] => {
  const sx = Math.round(l.x * k), sy = Math.round(l.y * k);
  return [sx + l.dx, sy + l.dy, sx + l.dx + l.w, sy + l.dy + l.h];
};
const apart = (a: number[], b: number[]) => a[2]! <= b[0]! || b[2]! <= a[0]! || a[3]! <= b[1]! || b[3]! <= a[1]!;

afterEach(() => setNamesMode(''));

test('with no switch the names are the sheet’s as it stands: no plate and no mark', () => {
  const hits = gridOf(BLOCK);
  const today = placeNames(1, [0, 0, 1000, 800], PLACES, hits, 4.8, null);
  expect(placeNames(1, [0, 0, 1000, 800], PLACES, hits, 4.8, null, null, '')).toEqual(today);
  expect(today.some((l) => l.plate || l.kind !== 'place')).toBe(false);
  // On the same anchors, the names open ground holds stand where they stand today under every switch (`own`
  // moves the anchors themselves, sources.ts `peaksOf`).
  for (const mode of ['plates', 'stations', 'heights', 'own'] as const) {
    const at = placeNames(1, [0, 0, 1000, 800], PLACES, hits, 4.8, null, null, mode);
    expect(at.filter((l) => l.kind === 'place' && !l.plate)).toEqual(today);
  }
});

test('plates: a buried place gets its name on a plate, clear of every name, plate and the frame, its hidden grains counted', () => {
  const hits = gridOf(BLOCK);
  const at = placeNames(1, [0, 0, 1000, 800], PLACES, hits, 4.8, null, null, 'plates');
  const plates = at.filter((l) => l.plate);
  expect(plates.map((l) => l.place)).toContain(3);
  const occ = new Occupancy(0, -20, 840, Float32Array.from(BLOCK.map((p) => p[0])), Float32Array.from(BLOCK.map((p) => p[1])), BLOCK.length, 1);
  const boxes = at.map((l) => boxOf(l, 1));
  at.forEach((l, i) => {
    const b = boxes[i]!;
    expect(b[0]).toBeGreaterThanOrEqual(3);
    expect(b[3]).toBeLessThanOrEqual(797);
    at.forEach((_, j) => { if (j !== i) expect(apart(b, boxes[j]!)).toBe(true); });
    if (!l.plate) return;
    expect(l.hides).toBe(occ.count(b, 0));
    expect(l.hides!).toBeLessThanOrEqual(PLATE_HIDES);
    const lead = leaderOf(Math.round(l.x), Math.round(l.y), b);
    if (lead) {
      expect(Math.hypot(lead[2] - Math.round(l.x), lead[3] - Math.round(l.y))).toBeLessThanOrEqual(64);
      boxes.forEach((q, j) => { if (j !== i) expect(segmentInBox(lead, q)).toBe(false); });
    }
    // No plate covers a triangle.
    for (const p of PLACES) {
      const x = Math.round(p.x), y = Math.round(p.y);
      expect(x > b[0] - 4 && x < b[2] + 4 && y > b[1] - 4 && y < b[3] + 4).toBe(false);
    }
  });
});

test('stations and heights: a mark by its own triangle, numbered by survey rank or set with its count; heights only where no name stands', () => {
  const hits = gridOf(BLOCK);
  const st = placeNames(1, [0, 0, 1000, 800], PLACES, hits, 4.8, null, null, 'stations').filter((l) => l.kind === 'station');
  expect(st.length).toBe(PLACES.length);
  for (const l of st) {
    const rank = [...PLACES].sort((p, q) => q.size - p.size).findIndex((p) => p.id === l.place) + 1;
    expect(l.text).toBe(String(rank));
    expect([l.w, l.h]).toEqual([markBlock(l.text).w, markBlock(l.text).h]);
    // Beside its triangle: its nearest point at most MARK_REACH px off.
    const b = boxOf(l, 1), sx = Math.round(l.x), sy = Math.round(l.y);
    expect(Math.hypot(Math.max(b[0], Math.min(b[2], sx)) - sx, Math.max(b[1], Math.min(b[3], sy)) - sy)).toBeLessThanOrEqual(24);
  }
  const all = placeNames(1, [0, 0, 1000, 800], PLACES, hits, 4.8, null, null, 'heights');
  const named = new Set(all.filter((l) => l.kind === 'place').map((l) => l.place));
  for (const l of all.filter((l) => l.kind === 'height')) {
    expect(named.has(l.place)).toBe(false);
    expect(l.text).toBe(String(PLACES.find((p) => p.id === l.place)!.size));
  }
});

test('the census counts what the occupancy counts, near enough to rank a plate’s places', () => {
  const xs = Float32Array.from(BLOCK.map((p) => p[0])), ys = Float32Array.from(BLOCK.map((p) => p[1]));
  const occ = new Occupancy(0, -20, 840, xs, ys, BLOCK.length, 1), census = new Census(0, 0, 1000, 800, xs, ys, BLOCK.length, 1);
  for (const b of [[300, 200, 420, 320], [0, 0, 100, 100], [296, 196, 340, 260], [690, 290, 720, 320]] as [number, number, number, number][]) {
    expect(Math.abs(census.count(b) - occ.count(b, 0))).toBeLessThanOrEqual(Math.ceil(((b[2] - b[0] + b[3] - b[1]) * 2) / 6));
  }
  expect(occ.count([300, 200, 420, 320], 0)).toBe(400);
  // Asked to stop at 10, it stops at the row that reaches it.
  expect(occ.count([300, 200, 420, 320], 0, 10)).toBe(20);
});

test('under every switch a sift never moves a name', () => {
  const a = toAtlas(WIRE, 31);
  for (const mode of ['plates', 'stations', 'heights', 'own']) {
    setNamesMode(mode);
    const at = (stack = '', draft = '') => sheetView(a, undefined, null, 1000, 700, -1, -1, 1, '', stack, draft).labels.map((l) => [l.key, l.dx, l.dy, l.w, l.h]);
    const whole = at();
    expect(at('by:anthropic|7d', 'in:siftd')).toEqual(whole);
    expect(sheetView(a, undefined, null, 1000, 700, -1, -1, 1, '', '', '').names).toBe(mode);
  }
});
