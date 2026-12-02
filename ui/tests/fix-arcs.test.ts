// The ghost arcs' fix round (B1): a sample that says where the catch goes, out-of-window
// landings as a talus of ghost beads in the gutter, arcs that leave from the crest and rise
// with the distance they sail, and a count at every destination.
import { beforeEach, describe as group, expect, test } from 'bun:test';
import { FIELD, HELD, MERGED, resetTargets } from '../lib/field/store';
import { ARC_LEVELS, ARC_SEGS, BEAM_CAP, CAPTION_PX, GHOSTS, allocate, arcRamp, captionW, ghostCounts, ghostStrokes, ghostSummary, ghostsOf, liftFor, readoutBox, resetGhosts } from '../lib/field/ghosts';
import { skyAt } from '../lib/field/strata';
import { BAY_TOP } from '../lib/table';
import { targetsFor } from '../lib/field/store';
import { seedCorpus } from '../lib/corpus';
import { sift } from '../lib/sift';
import { conv } from './fixtures';
import { HOUR, NOW } from './pass2-kit';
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

  test('on the plate (where height is cost) the dozen heaviest, then the rest evenly through the ranks: not the costliest tail', () => {
    const items = world(3000, { every: DAY / 30 });
    const band = items.map((_, i) => (i % 3 === 0 ? 0 : 1));
    const plate = lay(items, { committed: 1, band, route: items.map(() => 1), stack: 'q', arrange: 'plate' }).t;
    const g = ghostsOf(plate, 0);
    const priced = range(0, plate.n).filter((i) => band[i] === 0 && !Number.isNaN(plate.cost[i]!)).sort((a, b) => plate.mass[b]! - plate.mass[a]! || a - b);
    const drawn = new Set(g.i);
    // The dozen heaviest are all drawn; the drawn reach down to the lightest decile.
    for (const i of priced.slice(0, 12)) expect(drawn.has(i)).toBe(true);
    const rank = new Map(priced.map((i, r) => [i, r]));
    const ranks = Array.from(g.i).filter((i) => rank.has(i)).map((i) => rank.get(i)! / priced.length);
    expect(Math.max(...ranks)).toBeGreaterThan(0.9);
    expect(ranks.filter((r) => r > 0.5).length).toBeGreaterThan(ranks.length * 0.4);
    resetGhosts();
    // On WHEN the same catch draws its heaviest first.
    const when = lay(items, { committed: 1, band, route: items.map(() => 1), stack: 'q' }).t, w = ghostsOf(when, 0);
    expect(Math.max(...Array.from(w.i).filter((i) => rank.has(i)).map((i) => rank.get(i)! / priced.length))).toBeLessThan(0.3);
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
      // Small: the gutter's beads are a little smaller than a landing's (2 to 2.5 px), so the talus stays low.
      expect(r).toBeGreaterThanOrEqual(1.5);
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
    // A talus, not a ladder: several columns, staggered, tallest at the clock's edge and lower outward, standing on the floor.
    expect(cols.size).toBeGreaterThanOrEqual(5);
    const byOut = [...cols.entries()].sort((p, q) => q[0] - p[0]);
    const tops = byOut.map(([, ys]) => Math.min(...ys));
    expect(Math.min(tops[0]!, tops[1]!)).toBe(Math.min(...tops));
    expect(tops[tops.length - 1]!).toBeGreaterThan(tops[0]! + 10);
    expect(Math.max(...out.map((q) => g.by[q]! + g.br[q]!))).toBeGreaterThan(floor - 1.5);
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
    expect(g.n).toBeGreaterThan(40);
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

group('the arcs\' geometry', () => {
  /** A point of arc q at u. */
  const at = (g: ReturnType<typeof ghostsOf>, q: number, u: number): [number, number] => {
    const a = g.arc, o = q * 8, v = 1 - u;
    const f = (k: number) => v * v * v * a[o + k]! + 3 * v * v * u * a[o + k + 2]! + 3 * v * u * u * a[o + k + 4]! + u * u * u * a[o + k + 6]!;
    return [f(0), f(1)];
  };
  /** Three bays (a mound of 600, 20 beads, a mound of 200) then the pan; bay 0 sends to each. */
  const three = (arrange = 'when') => {
    const items = world(3000, { every: DAY / 25 });
    const band = items.map((_, i) => (i % 5 === 0 ? 0 : i < 400 && i % 5 === 1 ? 1 : i < 1000 && i % 5 === 2 ? 2 : 3));
    const route = items.map((_, i) => (i % 5 === 0 ? [1, 2, 3, 3][(i / 5) % 4]! : 3));
    return lay(items, { committed: 3, band, route, stack: 'a|b|c', arrange }).t;
  };

  test('liftFor: higher the further it sails, lower for the dear', () => {
    let last = 0;
    for (const dx of [20, 80, 200, 500, 900, 1300]) { const h = liftFor(dx, 1300, 100, 1); expect(h).toBeGreaterThan(last); last = h; }
    expect(liftFor(1300, 1300, 100, 1)).toBeCloseTo(100, 3);
    expect(liftFor(600, 1300, 100, 4)).toBeLessThan(liftFor(600, 1300, 100, 1));
    expect(liftFor(600, 1300, 100, 4)).toBeGreaterThanOrEqual(liftFor(600, 1300, 100, 1) / 2 - 1e-6);
  });

  for (const arrange of ['when', 'plate', 'ws']) {
    test(`${arrange}: every arc leaves from the crest (never inside the mound), never crosses a surface on its way, a readout, or the ceiling`, () => {
      const t = three(arrange), g = ghostsOf(t, 0), b = t.bays[0]!;
      expect(b.mode).toBe('strata');
      expect(g.n).toBe(GHOSTS);
      const boxes = t.bays.map((_, m) => readoutBox(t, m)).filter((x) => x !== null);
      let misses = 0, samples = 0;
      for (let q = 0; q < g.n; q++) {
        const x0 = g.arc[q * 8]!, y0 = g.arc[q * 8 + 1]!;
        expect(x0).toBeGreaterThanOrEqual(b.x0);
        expect(x0).toBeLessThanOrEqual(b.x1 + 1);
        // The plate's drift lies on its side, its foot on the wire: each leaves from there, at its own cost
        // height (one inside the band of the readouts at the bays' tops leaves just above that band).
        if (b.drift) {
          expect(x0).toBeCloseTo(b.drift.base + 0.5, 3);
          const band = boxes.slice(1), top = Math.min(...band.map((r) => r!.y0)), bottom = Math.max(...band.map((r) => r!.y1));
          const own = t.y[g.i[q]!]!;
          expect(y0).toBeCloseTo(own > top - 3 && own < bottom + 6 ? top - 3 : own, 3);
        }
        // On the surface there (not inside the body, not floating above it).
        if (!b.drift) {
          const top = Math.min(skyAt(b.sky, x0, b.floor), ...[-1, 0, 1].map((d) => skyAt(b.sky, x0 + d, b.floor)));
          expect(y0).toBeLessThanOrEqual(skyAt(b.sky, x0, b.floor));
          expect(y0).toBeGreaterThanOrEqual(top - 3);
        }
        // The arc ends on its bead's top.
        // (One sharing a capped pile's top bead comes down across its top, not on one point.)
        expect(Math.hypot(g.arc[q * 8 + 6]! - g.bx[q]!, g.arc[q * 8 + 7]! - g.by[q]!)).toBeCloseTo(g.br[q]!, 3);
        if (g.own[q]) expect(g.arc[q * 8 + 6]!).toBeCloseTo(g.bx[q]!, 3);
        for (let s = 1; s < 64; s++) {
          const [x, y] = at(g, q, s / 64);
          samples++;
          // The ceiling: under the nameplates over the bays, the field's top over the pan. (On the plate the
          // readouts stand at the bays' tops, A4: there the field's top over the bays as well.)
          const ceil = x < t.clock!.x0 - 28 && arrange !== 'plate' ? BAY_TOP - 3 : t.fieldY + 1;
          if (y < ceil - 0.5 && y0 >= ceil) misses++;
          for (const r of boxes) if (x > r!.x0 + 1 && x < r!.x1 - 1 && y > r!.y0 + 1 && y < r!.y1 - 1) misses++;
          // Over the launching bay, clear of its body once it has left the crest.
          if (!b.drift && x > x0 + 4 && x <= b.x1 && x >= b.x0) { if (y > skyAt(b.sky, x, b.floor) + 0.5) misses++; }
        }
      }
      // A handful may graze (on the plate an arc from a bay's top to the floor of the next, right of its
      // readout, has no smooth path clear of it); none in bulk.
      expect(misses / samples).toBeLessThan(arrange === 'plate' ? 0.01 : 0.005);
    });
  }

  test('a merged grain leaves from the crest above its own place, unless its readout is overhead', () => {
    const t = three(), g = ghostsOf(t, 0), b = t.bays[0]!, box = readoutBox(t, 0)!;
    let own = 0;
    for (let q = 0; q < g.n; q++) {
      const i = g.i[q]!, x0 = g.arc[q * 8]!;
      if (!(t.f[i]! & MERGED)) continue;
      const under = t.x[i]! >= box.x0 - 2 && t.x[i]! <= box.x1 + 2;
      if (!under) { expect(x0).toBeCloseTo(t.x[i]!, 3); own++; } else expect(x0).toBeGreaterThan(box.x1);
      expect(x0).toBeLessThanOrEqual(b.x1);
    }
    expect(own).toBeGreaterThan(0);
  });

  test('the apex rises with the distance sailed: the far sails high, the short hops low', () => {
    const t = three(), g = ghostsOf(t, 0);
    // Among the arcs into the pan (a hop into a bay downstream lobs over its readout and drops by its
    // wire, high however short: the readout, not the distance, sets that one).
    const rows = range(0, g.n).filter((q) => g.to[q] === -1).map((q) => {
      const [x0, y0] = at(g, q, 0), [x1, y1] = at(g, q, 1);
      const apex = Math.min(...Array.from({ length: 65 }, (_, k) => at(g, q, k / 64)[1]));
      return { d: Math.abs(x1 - x0), rise: Math.min(y0, y1) - apex };
    }).sort((a, b) => a.d - b.d);
    expect(rows.length).toBeGreaterThan(60);
    const quarter = Math.floor(rows.length / 4);
    const mean = (xs: typeof rows) => xs.reduce((s, r) => s + r.rise, 0) / xs.length;
    const near = rows.slice(0, quarter), far = rows.slice(-quarter);
    expect(mean(far)).toBeGreaterThan(mean(near) * 1.5);
    // Nothing flies out of the field band.
    for (let q = 0; q < g.n; q++) for (let s = 0; s <= 32; s++) expect(at(g, q, s / 32)[1]).toBeGreaterThanOrEqual(t.fieldY - 0.5);
  });
});

group('the stroke', () => {
  test('one smooth grade per arc (faint at the crest, strongest at the landing), and a crowd landing together stays under the beam cap', () => {
    const items = world(3000, { every: DAY / 25 });
    // Bay 0 holds 600; a third of them land in one day of the pan (a crowd).
    const band = items.map((_, i) => (i % 5 === 0 ? 0 : 1));
    const { t } = lay(items, { committed: 1, band, route: items.map(() => 1), stack: 'q' });
    const g = ghostsOf(t, 0);
    expect(arcRamp(0)).toBeLessThan(0.15);
    expect(arcRamp(1)).toBeCloseTo(1, 6);
    for (let u = 0; u < 1; u += 0.05) expect(arcRamp(u + 0.05)).toBeGreaterThan(arcRamp(u));
    // Pieces of one arc step up by at most a few of ARC_LEVELS at a time: no visible jumps.
    const s = ghostStrokes(t, g);
    const lv = new Int16Array(g.n * ARC_SEGS);
    for (let b = 0; b < s.arcStart.length - 1; b++) for (let j = s.arcStart[b]!; j < s.arcStart[b + 1]!; j++) lv[s.arcAt[j]!] = (b % ARC_LEVELS) + 1;
    for (let q = 0; q < g.n; q++) for (let k = 1; k < ARC_SEGS; k++) {
      expect(lv[q * ARC_SEGS + k]!).toBeGreaterThanOrEqual(lv[q * ARC_SEGS + k - 1]!);
      expect(lv[q * ARC_SEGS + k]! - lv[q * ARC_SEGS + k - 1]!).toBeLessThanOrEqual(3);
    }
    // A bundle too crowded to share its ink is thinned, never drawn as nothing: every arc either has ink
    // enough to show along its landing half, or none at all.
    const drawnArcs = new Set<number>();
    for (const j of s.arcAt) drawnArcs.add(Math.floor(j / ARC_SEGS));
    for (let q = 0; q < g.n; q++) {
      if (g.w[q] === 0) continue;
      expect(drawnArcs.has(q)).toBe(true);
      expect(g.w[q]! * 0.42).toBeGreaterThanOrEqual(0.12 - 1e-6);
    }
    expect(drawnArcs.size).toBeGreaterThan(0);
    // Arcs landing in one 4 px cell share their ink: the sum of their alphas there stays near the cap.
    const cells = new Map<string, number[]>();
    for (let q = 0; q < g.n; q++) { const k = `${Math.round(g.bx[q]! / 4)},${Math.round(g.by[q]! / 4)}`; cells.set(k, [...(cells.get(k) ?? []), q]); }
    const crowd = [...cells.values()].sort((a, b) => b.length - a.length)[0]!;
    expect(crowd.length).toBeGreaterThan(1);
    const top = 0.5;
    const sum = 1 - crowd.reduce((p, q) => p * (1 - top * g.w[q]! * g.a[q]!), 1);
    expect(sum).toBeLessThanOrEqual(BEAM_CAP + 0.02);
  });
});

group('how many: a count at each destination', () => {
  test('the canvas\'s counts are the lift button\'s, one per destination, beside where its arcs land', async () => {
    const VENDORS = ['anthropic', 'openai', 'google'], WS = ['alpha', 'beta', 'gamma'];
    const all = Array.from({ length: 300 }, (_, i) => conv({
      vendor: VENDORS[i % 3]!, name: WS[Math.floor(i / 3) % 3]!, workspace: `/w/${WS[Math.floor(i / 3) % 3]}`,
      at: NOW - i * 3 * HOUR, tokens: 1000 + i * 37, cost: i % 7 === 0 ? null : 0.5 + i * 0.31,
    }));
    seedCorpus(all);
    try {
      for (const [stack, arrange] of [['by:anthropic|in:alpha', 'when'], ['by:anthropic|in:alpha', 'ws'], ['7d|by:anthropic', 'when'], ['7d|by:anthropic', 'plate']] as const) {
        const sieve = await sift([stack, '', '', 120, arrange, '', 1440, 900, 0, '', NOW], {} as never, {} as never) as Awaited<ReturnType<typeof sift>>;
        const t = targetsFor(sieve.fieldSeq)!;
        for (const mesh of sieve.meshes.filter((m) => !m.slot)) {
          resetGhosts();
          const g = ghostsOf(t, mesh.n - 1);
          // The lift note's numbers, in its order, are ghostCounts'.
          // Every ghost bead inside the field band (never up in the assay strip).
          for (let q = 0; q < g.n; q++) {
            expect([stack, arrange, g.by[q]! - g.br[q]! >= t.fieldY - 0.01]).toEqual([stack, arrange, true]);
            expect(g.by[q]! + g.br[q]!).toBeLessThanOrEqual(t.fieldY + t.fieldH + 0.01);
          }
          // No two counts overlap, and an edge's caption stands clear of the pan's grains beside it.
          const boxes = g.labels.map((l) => { const w = captionW(l.text), x = l.align === 'left' ? l.x : l.align === 'right' ? l.x - w : l.x - w / 2; return [x, l.y - CAPTION_PX, x + w, l.y] as const; });
          boxes.forEach((a, p) => boxes.forEach((b, q) => { if (p < q) expect([stack, arrange, a[0] < b[2] && b[0] < a[2] && a[1] < b[3] && b[1] < a[3]]).toEqual([stack, arrange, false]); }));
          g.labels.forEach((l, p) => {
            if (!/ (EARLIER|LATER)$/.test(l.text)) return;
            const [x0, y0, x1, y1] = boxes[p]!;
            for (let i = 0; i < t.n; i++) {
              if (!(t.f[i]! & FIELD) || t.f[i]! & HELD || t.f[i]! & MERGED) continue;
              const hit = t.x[i]! + t.r[i]! > x0 && t.x[i]! - t.r[i]! < x1 && t.y[i]! + t.r[i]! > y0 && t.y[i]! - t.r[i]! < y1;
              expect([stack, arrange, l.text, hit]).toEqual([stack, arrange, l.text, false]);
            }
          });
          const said = [...mesh.liftNote.matchAll(/(\d+) to /g)].map((m) => Number(m[1]));
          expect([stack, mesh.n, ghostCounts(g).map((c) => c.n)]).toEqual([stack, mesh.n, said]);
          // Each is on the canvas: `+N` over a bay downstream; the pan's as `+N`, or as its edge's caption when all lie past it.
          for (const { to, n } of ghostCounts(g)) {
            const mine = g.labels.filter((l) => l.to === to);
            if (to >= 0) {
              expect(mine.map((l) => l.text)).toEqual([`+${n}`]);
              const b = t.bays[to]!;
              expect(mine[0]!.x).toBeGreaterThanOrEqual(b.x0);
              expect(mine[0]!.x).toBeLessThanOrEqual(b.x1);
              expect(mine[0]!.y).toBeGreaterThanOrEqual(BAY_TOP);
              const box = readoutBox(t, to);
              if (box) {
                const w = captionW(mine[0]!.text), l = mine[0]!;
                const overlap = l.x + w / 2 > box.x0 && l.x - w / 2 < box.x1 && l.y > box.y0 && l.y - CAPTION_PX < box.y1;
                expect(overlap).toBe(false);
              }
            } else if (arrange !== 'when' && arrange !== 'plate') {
              // On the compartments the pan's count is its piles', each over its own (no total beside them).
              expect(mine.length).toBe(0);
              const piles = g.labels.filter((l) => l.to <= -4).reduce((s, l) => s + Number(l.text.slice(1).replace(/,/g, '')), 0);
              expect([stack, arrange, piles]).toEqual([stack, arrange, n]);
            } else {
              const texts = mine.map((l) => l.text);
              expect(texts.includes(`+${n}`) || texts.includes(`${n} EARLIER`) || texts.includes(`${n} LATER`)).toBe(true);
              const plus = mine.find((l) => l.text === `+${n}`);
              // By the pan's landings (R8, which replaced "at the field's top"): near the middle of where
              // they come down, clear of every grain; or over its edge's caption when nearly all lie past it.
              if (plus) {
                expect(plus.y).toBeGreaterThan(t.fieldY);
                const cap = mine.find((l) => / (EARLIER|LATER)$/.test(l.text));
                if (cap && plus.align !== 'center') { expect(plus.x).toBe(cap.x); expect(plus.y).toBeLessThan(cap.y); } else {
                  const k = t.clock!, inside = range(0, g.n).filter((q) => g.to[q] === -1 && g.bx[q]! >= k.x0 && g.bx[q]! <= k.x1);
                  const cx = inside.reduce((s, q) => s + g.bx[q]!, 0) / inside.length;
                  expect([stack, arrange, Math.abs(plus.x - cx) < 240]).toEqual([stack, arrange, true]);
                  const w = captionW(plus.text);
                  for (let i = 0; i < t.n; i++) {
                    if (!(t.f[i]! & FIELD) || t.f[i]! & (HELD | MERGED)) continue;
                    const hit = t.x[i]! + t.r[i]! > plus.x - w / 2 && t.x[i]! - t.r[i]! < plus.x + w / 2 && t.y[i]! + t.r[i]! > plus.y - CAPTION_PX && t.y[i]! - t.r[i]! < plus.y;
                    expect([stack, arrange, hit]).toEqual([stack, arrange, false]);
                  }
                }
              }
            }
          }
        }
      }
    } finally { seedCorpus(null); }
  });

  test('ghostCounts covers the whole bay: the pan and every bay downstream, summing to what it holds', () => {
    const items = world(4000, { every: DAY / 40 });
    const band = items.map((_, i) => (i % 4 === 0 ? 0 : i % 4 === 1 ? 1 : i % 4 === 2 ? 2 : 3));
    const route = items.map((_, i) => (i % 4 === 0 ? [1, 2, 3][(i / 4) % 3]! : 3));
    const { t } = lay(items, { committed: 3, band, route, stack: 'a|b|c' });
    const g = ghostsOf(t, 0), counts = ghostCounts(g);
    expect(counts.map((c) => c.to)).toEqual([-1, 1, 2]);
    expect(counts.reduce((s, c) => s + c.n, 0)).toBe(1000);
    expect(g.labels.map((l) => l.text).filter((s) => s.startsWith('+')).sort()).toEqual(counts.map((c) => `+${c.n}`).sort());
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
