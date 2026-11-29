// The ghost arcs' fix round (B1): a sample that says where the catch goes, out-of-window
// landings as a talus of ghost beads in the gutter, arcs that leave from the crest and rise
// with the distance they sail, and a count at every destination.
import { beforeEach, describe as group, expect, test } from 'bun:test';
import { HELD, resetTargets } from '../lib/field/store';
import { GHOSTS, allocate, ghostSummary, ghostsOf, resetGhosts } from '../lib/field/ghosts';
import { resetLens } from '../lib/field/lens';
import { resetSim } from '../lib/field/sim';
import { resetDraw } from '../lib/field/draw';
import { DAY, lay, range, world } from './pass2-kit';

beforeEach(() => { resetGhosts(); resetSim(); resetTargets(); resetLens(); resetDraw(); });

group('the sample', () => {
  test('allocate: in proportion, at least one each, never more than there are, summing to the cap', () => {
    expect(allocate([100, 50, 50], 200)).toEqual([100, 50, 50]);
    expect(allocate([300, 100], 200)).toEqual([150, 50]);
    const a = allocate([7880, 3, 1, 0, 40], 200);
    expect(a.reduce((s, n) => s + n, 0)).toBe(200);
    expect(a[1]).toBeGreaterThanOrEqual(1);
    expect(a[2]).toBe(1);
    expect(a[3]).toBe(0);
    expect(a[4]).toBeGreaterThanOrEqual(1);
    for (const [sizes, cap] of [[[237, 142], 200], [[1, 1, 1, 1000], 10], [[5, 5, 5], 2]] as const) {
      const out = allocate(sizes, cap);
      expect(out.reduce((s, n) => s + n, 0)).toBe(Math.min(cap, sizes.reduce((s, n) => s + n, 0)));
      out.forEach((n, d) => { expect(n).toBeLessThanOrEqual(sizes[d]!); });
    }
    // 237 to a bay, 142 to the pan: 125 and 75.
    expect(allocate([237, 142], 200)).toEqual([125, 75]);
  });

  test('a bay sending most to the pan and a few to two bays downstream draws arcs to each, in proportion', () => {
    const items = world(4000, { every: DAY / 40 });
    // Bay 0 holds every 4th: 1000. Of those, 8 go to bay 1, 60 to bay 2, the rest to the pan.
    const held = range(0, 4000).filter((i) => i % 4 === 0);
    const band = items.map((_, i) => (i % 4 === 0 ? 0 : i % 4 === 1 ? 1 : i % 4 === 2 ? 2 : 3));
    const route = items.map((_, i) => 3);
    held.forEach((i, k) => { route[i] = k < 8 ? 1 : k < 68 ? 2 : 3; });
    const { t } = lay(items, { committed: 3, band, route, stack: 'a|b|c' });
    const g = ghostsOf(t, 0);
    expect(g.n).toBe(GHOSTS);
    const to = (m: number) => Array.from(g.to).filter((x) => x === m).length;
    expect(to(1)).toBeGreaterThanOrEqual(1);
    expect(Math.abs(to(1) - 2)).toBeLessThanOrEqual(1);
    expect(Math.abs(to(2) - 12)).toBeLessThanOrEqual(1);
    expect(Math.abs(to(-1) - 186)).toBeLessThanOrEqual(2);
    // The counts are of the whole bay.
    expect(g.bays.get(1)).toBe(8);
    expect(g.bays.get(2)).toBe(60);
    expect(g.pan).toBe(932);
    expect(ghostSummary(g)).toBe(`pan:932,bay1:8,bay2:60,edge:${g.edge}`);
  });

  test('every compartment that would take any gets an arc, however few', () => {
    // 1,800 kept over five workspaces; the bay holds 600 of ws0..ws3 and 2 of ws4.
    const items = world(2400, { ws: (i) => `ws${i % 5}` });
    const band = items.map((_, i) => (i < 600 ? (i % 5 === 4 ? 1 : 0) : i < 610 && i % 5 === 4 ? 0 : 1));
    for (const arrange of ['ws', 'via', 'by']) {
      const { t } = lay(items, { committed: 1, band, route: items.map(() => 1), stack: 'q', arrange });
      const g = ghostsOf(t, 0);
      const boxes = new Set<number>(), want = new Set<number>();
      for (let i = 0; i < t.n; i++) if (t.bay[i] === 0 && t.f[i]! & HELD) want.add(t.facet[i]!);
      for (let q = 0; q < g.n; q++) boxes.add(t.facet[g.i[q]!]!);
      expect([arrange, [...boxes].sort()]).toEqual([arrange, [...want].sort()]);
    }
  });

  test('a destination\'s unpriced are drawn (they weigh least, so the heaviest alone would hide them)', () => {
    // Every third unpriced; the bay holds 900.
    const items = world(3000, { every: DAY / 30, nullEvery: 3 });
    const band = items.map((_, i) => (i % 10 < 3 ? 0 : 1));
    const { t } = lay(items, { committed: 1, band, route: items.map(() => 1), stack: 'q' });
    const g = ghostsOf(t, 0);
    const unpriced = Array.from(g.i).filter((i) => Number.isNaN(t.cost[i]!)).length;
    expect(unpriced).toBeGreaterThan(GHOSTS / 3 - 10);
    expect(unpriced).toBeLessThan(GHOSTS / 3 + 10);
  });

  test('all unpriced, few held: every one drawn', () => {
    const items = world(500, { nullEvery: 1 });
    const band = items.map((_, i) => (i < 13 ? 0 : 1));
    const { t } = lay(items, { committed: 1, band, route: items.map(() => 1), stack: 'q' });
    expect(ghostsOf(t, 0).n).toBe(13);
  });
});

group('out of the window: a talus of ghost beads in the gutter, and a caption', () => {
  /** A bay holding the oldest `b` (and the newest `a`); everything held goes to the pan, mostly outside its clock. */
  const split = (a: number, b: number, arrange = 'when', n = 2400) => {
    const items = world(n, { every: DAY / 20 });
    const band = items.map((_, i) => (i < a || i >= n - b ? 0 : 1));
    return lay(items, { committed: 1, band, route: items.map(() => 1), stack: 'q', arrange }).t;
  };

  test('WHEN: beads on the gutter\'s floor, ordered by time (older further out and fainter), never a stack of dashes', () => {
    const t = split(0, 600), g = ghostsOf(t, 0), k = t.clock!, floor = t.fieldY + t.fieldH;
    expect(g.early).toBe(g.edge);
    expect(g.early).toBeGreaterThan(500);
    const out = range(0, g.n).filter((q) => t.at[g.i[q]!]! < k.t0);
    // (The clock is padded a little: the newest of them land inside it.)
    expect(out.length).toBeGreaterThan(g.n - 8);
    // Nearest in time first.
    out.sort((p, q) => t.at[g.i[q]!]! - t.at[g.i[p]!]!);
    let lastX = Infinity, lastA = Infinity;
    const cols = new Map<number, number[]>();
    for (const q of out) {
      const x = g.bx[q]!, y = g.by[q]!, r = g.br[q]!;
      expect(r).toBeGreaterThanOrEqual(2);
      expect(r).toBeLessThanOrEqual(2.5);
      // Inside the gutter: between its outer edge and the clock's start, clear of both.
      expect(x - r).toBeGreaterThanOrEqual(k.x0 - 28 + 3);
      expect(x + r).toBeLessThanOrEqual(k.x0 - 2);
      expect(y + r).toBeLessThanOrEqual(floor);
      expect(x).toBeLessThanOrEqual(lastX + 1e-6);
      expect(g.a[q]!).toBeLessThanOrEqual(lastA + 1e-6);
      lastX = x; lastA = g.a[q]!;
      const col = Math.round(x * 10);
      cols.set(col, [...(cols.get(col) ?? []), y]);
    }
    // A talus, not a ladder: several columns, the one at the clock's edge the tallest, each resting on the floor.
    expect(cols.size).toBeGreaterThanOrEqual(3);
    const heights = [...cols.entries()].sort((p, q) => q[0] - p[0]).map(([, ys]) => ys.length);
    expect(heights[0]).toBe(Math.max(...heights));
    for (const [, ys] of cols) expect(Math.max(...ys) + 2).toBeGreaterThan(floor - 1.5);
    // The oldest is fainter than the nearest, but still there.
    expect(g.a[out[out.length - 1]!]!).toBeLessThan(0.5);
    expect(g.a[out[out.length - 1]!]!).toBeGreaterThan(0.3);
    // The caption: the whole count, over the talus, starting at the gutter's outer edge.
    const cap = g.labels.find((l) => l.text.endsWith('EARLIER'))!;
    expect(cap.text).toBe(`${g.early} EARLIER`);
    expect(cap.align).toBe('left');
    expect(cap.x).toBeLessThan(k.x0 - 20);
    const top = Math.min(...out.map((q) => g.by[q]! - g.br[q]!));
    expect(cap.y).toBeLessThan(top);
    expect(cap.y).toBeGreaterThan(t.fieldY);
  });

  test('later ones: the right pad, the caption ending at its outer edge', () => {
    const t = split(500, 0), g = ghostsOf(t, 0), k = t.clock!;
    expect(g.late).toBeGreaterThan(400);
    for (let q = 0; q < g.n; q++) {
      if (t.at[g.i[q]!]! <= k.t1) continue;
      expect(g.bx[q]! - g.br[q]!).toBeGreaterThanOrEqual(k.x1 + 2);
      expect(g.bx[q]! + g.br[q]!).toBeLessThanOrEqual(k.x1 + 28 - 3);
    }
    const cap = g.labels.find((l) => l.text.endsWith('LATER'))!;
    expect(cap.text).toBe(`${g.late} LATER`);
    expect(cap.align).toBe('right');
  });

  test('PLATE: they keep their cost height, ordered across the gutter by time, as a column', () => {
    const t = split(0, 600, 'plate'), g = ghostsOf(t, 0), k = t.clock!;
    expect(g.n).toBeGreaterThan(60);
    const ys = Array.from(g.by);
    expect(Math.max(...ys) - Math.min(...ys)).toBeGreaterThan(30);
    for (let q = 0; q < g.n; q++) {
      if (t.at[g.i[q]!]! >= k.t0) continue;
      expect(g.bx[q]!).toBeLessThan(k.x0);
      expect(g.by[q]!).toBeGreaterThanOrEqual(t.fieldY);
    }
  });

  test('no window to leave (WHERE): no gutter and no caption', () => {
    const t = split(0, 600, 'ws'), g = ghostsOf(t, 0);
    expect(g.edge).toBe(0);
    expect(g.labels.some((l) => /EARLIER|LATER/.test(l.text))).toBe(false);
  });
});

group('the sample, small', () => {
  test('a few held: all drawn', () => {
    const items = world(500, { nullEvery: 1 });
    const band = items.map((_, i) => (i < 13 ? 0 : 1));
    const { t } = lay(items, { committed: 1, band, route: items.map(() => 1), stack: 'q' });
    expect(ghostsOf(t, 0).n).toBe(13);
  });
});
