// Note 4, from the requirements: above 1,200 kept the pan is a stacked horizon by lab with the
// costliest as jewels; the loupe over it reveals every real grain of its span; nothing rests
// below the stage floor, in any arrangement, at any size.
import { beforeEach, describe as group, expect, test } from 'bun:test';
import { HORIZON_FILL, JEWELS_MAX, JEWELS_MIN, NORMAL, type Item } from '../lib/table';
import { FIELD, HELD, JEWEL, MERGED, type Targets } from '../lib/field/store';
import { crestAt, extentAt, skyAt } from '../lib/field/strata';
import { xOf } from '../lib/field/clock';
import { LOUPE_R, PANE_CLEAR, magnification, pick, resetLens, reveal } from '../lib/field/lens';
import { DAY, HOUR, NOW, dearest, inGrid, lay, range, targets, world } from './pass2-kit';

beforeEach(() => resetLens());

const keptJewels = (t: Targets) => range(0, t.n).filter((i) => (t.f[i]! & (JEWEL | FIELD | HELD)) === (JEWEL | FIELD));
const clampJ = (n: number) => Math.min(n, Math.max(JEWELS_MIN, Math.min(JEWELS_MAX, Math.round(n * 0.006))));

group('where the horizon begins', () => {
  test('1,200 kept is beads with no horizon; 1,201 is a horizon', () => {
    const a = targets(world(1200, { every: DAY / 30 }));
    expect(a.horizon).toBe(false);
    expect(a.beads).toBe(true);
    expect(a.strata).toHaveLength(0);
    expect(range(0, a.n).some((i) => a.f[i]! & MERGED)).toBe(false);
    const b = targets(world(1201, { every: DAY / 30 }));
    expect(b.horizon).toBe(true);
    expect(b.beads).toBe(false);
    expect(b.strata.filter((s) => s.key === 'pan')).toHaveLength(1);
  });

  test('it is what is kept that counts: 1,200 kept with a bay holding hundreds more is beads; 1,201 is not', () => {
    for (const [kept, horizon] of [[1200, false], [1201, true]] as const) {
      const items = world(kept + 500, { every: DAY / 30 });
      const band = items.map((_, i) => (i < 500 ? 0 : 1));
      const t = targets(items, { committed: 1, band, stack: 'q' });
      expect(t.kept).toBe(kept);
      expect(t.horizon).toBe(horizon);
    }
  });

  test('the narrow strip draws the same horizon, at the same threshold', () => {
    expect(targets(world(1200, { every: DAY / 30 }), { width: 700 }).horizon).toBe(false);
    expect(targets(world(1201, { every: DAY / 30 }), { width: 700 }).horizon).toBe(true);
  });

  test('a reading window (the spine) draws no horizon', () => {
    const t = targets(world(3000, { every: DAY / 30 }), { openId: 'w000010' });
    expect(t.horizon).toBe(false);
  });
});

group('the jewels', () => {
  for (const n of [1201, 2400, 10_000, 15_000, 20_000, 30_000]) {
    test(`${n} kept: clamp(60, round(kept x 0.006), 120) jewels, exactly the costliest, none overlapping, all above the crest`, () => {
      const items = world(n, { every: DAY / 100 });
      const t = targets(items);
      const jewels = keptJewels(t);
      expect(jewels.length).toBe(clampJ(n));
      expect(clampJ(n)).toBe(Math.min(120, Math.max(60, Math.round(n * 0.006))));
      expect(new Set(jewels)).toEqual(new Set(dearest(items, range(0, n), jewels.length)));
      const body = t.strata.find((s) => s.key === 'pan')!;
      const k = t.clock!;
      for (const i of jewels) {
        expect(t.a[i]!).toBeGreaterThan(0);
        expect(t.f[i]! & MERGED).toBe(0);
        expect(t.y[i]! + t.r[i]!).toBeLessThanOrEqual(body.base - crestAt(body, t.x[i]!) + 0.01);
        expect(t.y[i]! - t.r[i]!).toBeGreaterThanOrEqual(t.fieldY - 1e-3);
        // Near its true time.
        expect(Math.abs(t.x[i]! - xOf(k, t.at[i]!))).toBeLessThanOrEqual(12.5);
      }
      for (let a = 0; a < jewels.length; a++) for (let b = a + 1; b < jewels.length; b++) {
        const i = jewels[a]!, j = jewels[b]!;
        expect(Math.hypot(t.x[i]! - t.x[j]!, t.y[i]! - t.y[j]!)).toBeGreaterThanOrEqual(t.r[i]! + t.r[j]! - 1e-3);
      }
    });
  }

  test('unpriced grains are jewels only when the priced run out, the largest first', () => {
    const items = world(2000, { every: DAY / 100, nullEvery: 2 });
    const t = targets(items);
    const jewels = keptJewels(t), priced = range(0, 2000).filter((i) => items[i]!.cost !== null);
    expect(priced.length).toBeGreaterThan(jewels.length);
    expect(jewels.every((i) => items[i]!.cost !== null)).toBe(true);
    // Almost nothing priced: the priced all become jewels, then the unpriced by tokens.
    const sparse = world(2000, { every: DAY / 100, nullEvery: 1 });
    sparse[5]!.cost = 3; sparse[900]!.cost = 40;
    const s = targets(sparse), sj = keptJewels(s);
    expect(sj.length).toBe(60);
    expect(new Set(sj)).toEqual(new Set(dearest(sparse, range(0, 2000), 60)));
    expect(sj).toContain(5);
    expect(sj).toContain(900);
  });

  test('a corpus with nothing priced still has its 60 largest as jewels, apart', () => {
    const items = world(3000, { every: DAY / 100, nullEvery: 1 });
    const t = targets(items), jewels = keptJewels(t);
    expect(jewels.length).toBe(60);
    expect(new Set(jewels)).toEqual(new Set(dearest(items, range(0, 3000), 60)));
    for (let a = 0; a < jewels.length; a++) for (let b = a + 1; b < jewels.length; b++) {
      expect(Math.hypot(t.x[jewels[a]!]! - t.x[jewels[b]!]!, t.y[jewels[a]!]! - t.y[jewels[b]!]!)).toBeGreaterThanOrEqual(t.r[jewels[a]!]! + t.r[jewels[b]!]! - 1e-3);
    }
  });

  // A bulk import: 1,500 conversations within two hours, one old one 60 days back, so the whole cluster is a few px wide.
  const clustered = (): Item[] => {
    const items = world(1501, { every: 4000 });
    items[1500]!.at = NOW - 60 * DAY; items[1500]!.ended = items[1500]!.at + 600_000;
    return items;
  };
  test('a dense cluster in time: the jewels still do not overlap and stay above the crest', () => {
    const items = clustered(), t = targets(items);
    expect(t.horizon).toBe(true);
    const jewels = keptJewels(t), body = t.strata.find((s) => s.key === 'pan')!;
    expect(jewels.length).toBe(60);
    for (const i of jewels) expect(t.y[i]! + t.r[i]!).toBeLessThanOrEqual(body.base - crestAt(body, t.x[i]!) + 0.01);
    for (let a = 0; a < jewels.length; a++) for (let b = a + 1; b < jewels.length; b++) {
      expect(Math.hypot(t.x[jewels[a]!]! - t.x[jewels[b]!]!, t.y[jewels[a]!]! - t.y[jewels[b]!]!)).toBeGreaterThanOrEqual(t.r[jewels[a]!]! + t.r[jewels[b]!]! - 1e-3);
    }
  });
});

group('merged grains and the strata', () => {
  test('every other kept grain is merged: out of the resting hit grid, resting inside its own lab\'s layer, above the floor', () => {
    for (const n of [1500, 6000]) {
      const items = world(n, { every: DAY / 60 });
      const t = targets(items), body = t.strata.find((s) => s.key === 'pan')!, grid = inGrid(t);
      const floor = t.fieldY + t.fieldH;
      for (let i = 0; i < n; i++) {
        if (t.f[i]! & JEWEL) { expect(grid.has(i)).toBe(true); continue; }
        expect(t.f[i]! & MERGED).toBeTruthy();
        expect(grid.has(i)).toBe(false);
        const up = body.base - t.y[i]!, layer = Array.from(body.ore).indexOf(t.c[i]!);
        expect(layer).toBeGreaterThanOrEqual(0);
        expect(t.y[i]!).toBeLessThanOrEqual(floor);
        expect(up).toBeGreaterThanOrEqual(extentAt(body, layer - 1, t.x[i]!) - 1.2);
        expect(up).toBeLessThanOrEqual(extentAt(body, layer, t.x[i]!) + 1.2);
      }
    }
  });

  test('the crest never exceeds the band\'s share; the layers stack in order and sum to the crest at every sample', () => {
    for (const [n, every] of [[1500, DAY / 20], [6000, DAY / 80], [20_000, DAY / 200], [3000, 4000]] as const) {
      const t = targets(world(n, { every }));
      const body = t.strata.find((s) => s.key === 'pan')!, L = body.layers;
      let peak = 0;
      for (let k = 0; k < body.n; k++) {
        let prev = 0, sum = 0;
        for (let l = 0; l < L; l++) {
          const top = body.tops[l * body.n + k]!;
          expect(top - prev).toBeGreaterThanOrEqual(-1e-4);
          sum += top - prev; prev = top;
        }
        expect(sum).toBeCloseTo(body.tops[(L - 1) * body.n + k]!, 3);
        peak = Math.max(peak, prev);
      }
      expect(peak).toBeLessThanOrEqual(t.fieldH * HORIZON_FILL + 1e-3);
      expect(peak).toBeGreaterThan(0);
      // The commonest lab (anthropic here) lowest.
      expect(body.ore[0]).toBe(0);
      expect(body.base).toBe(t.fieldY + t.fieldH);
    }
  });

  test('a bay\'s sediment and the pan\'s horizon can stand together; the surface the ghosts land on is the crest', () => {
    const items = world(3000, { every: DAY / 60 });
    const band = items.map((_, i) => (i < 400 ? 0 : 1));
    const t = targets(items, { committed: 1, band, stack: 'q' });
    expect(t.horizon).toBe(true);
    expect(t.strata.map((s) => s.key).sort()).toEqual(['bay:q', 'pan']);
    const pan = t.strata.find((s) => s.key === 'pan')!;
    for (let x = t.clock!.x0; x < t.clock!.x1; x += 37) expect(skyAt(t.sky!, x, pan.base)).toBeCloseTo(pan.base - crestAt(pan, x), 0);
  });

  test('the same input gives the same horizon, to the grain', () => {
    const items = world(4000, { every: DAY / 70 });
    const a = targets(items), b = targets(items);
    expect(Array.from(b.x)).toEqual(Array.from(a.x));
    expect(Array.from(b.y)).toEqual(Array.from(a.y));
    expect(Array.from(b.strata[0]!.tops)).toEqual(Array.from(a.strata[0]!.tops));
  });
});

group('the loupe over the horizon', () => {
  const dense = () => targets(world(6000, { every: DAY / 100 }));

  test('reveals every real grain of its span exactly once, and nothing that is held or not a grain', () => {
    const t = dense(), k = t.clock!, m = magnification(t), half = LOUPE_R / m;
    const kept = range(0, t.n).filter((i) => (t.f[i]! & FIELD) && !(t.f[i]! & HELD));
    expect(kept.length).toBe(t.n);
    for (const fx of [k.x0 + 5, k.x0 + 300, (k.x0 + k.x1) / 2, k.x1 - 200, k.x1 - 3]) {
      resetLens();
      const r = reveal(t, fx, m), seen = new Map<number, number>();
      for (let q = 0; q < r.n; q++) seen.set(r.i[q]!, (seen.get(r.i[q]!) ?? 0) + 1);
      for (const [, c] of seen) expect(c).toBe(1);
      const p = t.pitch;
      for (const i of kept) {
        const tx = xOf(k, t.at[i]!);
        // Well inside the span: shown. Well outside it: not.
        if (Math.abs(tx - fx) <= half - 2 * p) expect([fx, i, seen.has(i)]).toEqual([fx, i, true]);
        if (Math.abs(tx - fx) > half + 2 * p) expect([fx, i, seen.has(i)]).toEqual([fx, i, false]);
      }
      for (let q = 0; q < r.n; q++) {
        expect(r.x[q]!).toBeGreaterThanOrEqual(fx - LOUPE_R - 1e-3);
        expect(r.x[q]!).toBeLessThanOrEqual(fx + LOUPE_R + 1e-3);
        expect(r.y[q]! + r.r[q]!).toBeLessThanOrEqual(t.fieldY + t.fieldH + 1e-3);
        expect(r.y[q]! - r.r[q]!).toBeGreaterThanOrEqual(t.fieldY - 1e-3);
        expect(r.r[q]!).toBeGreaterThan(0.4);
      }
      expect(r.n).toBeGreaterThan(0);
    }
  });

  test('a bulk import (1,500 in two hours): the loupe over it still shows each of them once, none lost to the window', () => {
    const items = world(1501, { every: 4000 });
    items[1500]!.at = NOW - 60 * DAY; items[1500]!.ended = items[1500]!.at + 600_000;
    const t = targets(items), k = t.clock!, m = magnification(t);
    const cx = xOf(k, NOW - 3600_000);
    resetLens();
    const r = reveal(t, cx, m), seen = new Set(Array.from(r.i.subarray(0, r.n)));
    expect(seen.size).toBe(r.n);
    // Every conversation of the cluster whose time is within the span is among them.
    const missing = range(0, 1500).filter((i) => Math.abs(xOf(k, t.at[i]!) - cx) <= LOUPE_R / m - 2 * t.pitch && !seen.has(i));
    expect(missing).toEqual([]);
    expect(r.n).toBeGreaterThan(1000);
  });

  test('with bays holding grains, the held ones are never revealed', () => {
    const items = world(5000, { every: DAY / 100 });
    const band = items.map((_, i) => (i % 3 === 0 ? 0 : 1));
    const t = targets(items, { committed: 1, band, stack: 'q' });
    expect(t.horizon).toBe(true);
    const r = reveal(t, (t.clock!.x0 + t.clock!.x1) / 2, magnification(t));
    expect(r.n).toBeGreaterThan(0);
    for (let q = 0; q < r.n; q++) expect(t.f[r.i[q]!]! & HELD).toBe(0);
  });

  test('columns are stable as the pointer moves a pixel: the beads slide, they do not reshuffle', () => {
    const t = dense(), k = t.clock!, m = magnification(t);
    const fx0 = (k.x0 + k.x1) / 2;
    let sameSize = 0, steps = 0;
    let prev = reveal(t, fx0, m);
    for (let s = 1; s <= 30; s++) {
      const next = reveal(t, fx0 + s, m);
      steps++;
      if (next.pitch === prev.pitch) {
        sameSize++;
        const at = new Map<number, number>();
        for (let q = 0; q < next.n; q++) at.set(next.i[q]!, q);
        let both = 0;
        for (let q = 0; q < prev.n; q++) {
          const q2 = at.get(prev.i[q]!);
          if (q2 === undefined) continue;
          both++;
          // The same bead keeps its height, and its x slides by at most the magnification a pixel.
          expect(next.y[q2]!).toBeCloseTo(prev.y[q]!, 3);
          expect(Math.abs(next.x[q2]! - prev.x[q]!)).toBeLessThanOrEqual(m + 1.5);
        }
        expect(both).toBeGreaterThan(prev.n * 0.8);
      }
      prev = next;
    }
    expect(sameSize).toBeGreaterThanOrEqual(steps * 0.8);
  });

  test('the pick is one of the revealed grains: the nearest bead to the pointer in the loupe\'s own layout', () => {
    const t = dense(), k = t.clock!, m = magnification(t);
    let picked = 0;
    for (let px = k.x0 + 40; px < k.x1 - 40; px += 97) {
      for (const py of [t.fieldY + 10, t.fieldY + t.fieldH * 0.5, t.fieldY + t.fieldH - 6]) {
        resetLens();
        const got = pick(t, px, py), r = reveal(t, px, m);
        let best = -1, bestD = LOUPE_R * LOUPE_R;
        for (let q = 0; q < r.n; q++) {
          // A bead in the pane's edge strip is shown but not ringed: the reticle would cross the edge (N4).
          if (r.x[q]! < r.x0 + PANE_CLEAR || r.x[q]! > r.x1 - PANE_CLEAR) continue;
          const d = (r.x[q]! - px) ** 2 + (r.y[q]! - py) ** 2;
          if (d < bestD || (d === bestD && r.i[q]! < best)) { bestD = d; best = r.i[q]!; }
        }
        expect([px, py, got]).toEqual([px, py, best]);
        if (got >= 0) { expect(t.f[got]! & HELD).toBe(0); picked++; }
      }
    }
    expect(picked).toBeGreaterThan(10);
    // Outside the band nothing is revealed: a pointer under the floor picks nothing here.
    resetLens();
    expect(pick(t, (k.x0 + k.x1) / 2, t.fieldY + t.fieldH + 40)).toBe(-1);
  });
});

group('nothing rests below the stage floor', () => {
  const kinds: [string, number, number][] = [['5', 5, DAY / 2], ['521-like', 521, DAY / 24], ['1,300', 1300, DAY / 60], ['20,000-like', 20_000, DAY / 400]];
  for (const [label, n, every] of kinds) {
    test(`${label}: every arrangement, with and without a bay, wide and narrow`, () => {
      const items = world(n, { every });
      const bands = [items.map(() => 0), items.map((_, i) => (i % 3 === 0 ? 0 : i % 11 === 0 ? 1 : 2)), items.map((_, i) => (i < Math.min(60, n - 1) ? 0 : 1))];
      for (const width of [1440, 700]) {
        for (const arrange of width === 1440 ? ['when', 'plate', 'ws', 'via', 'by'] : ['when']) {
          for (const band of bands) {
            const committed = Math.max(...band) === 0 && band[0] === 0 && band.every((b) => b === 0) ? 0 : Math.min(2, Math.max(...band));
            const used = committed === 0 ? band : band.map((b) => Math.min(b, committed));
            const t = targets(items, { width, committed, band: used, arrange, stack: committed === 0 ? '' : committed === 1 ? 'a' : 'a|b' });
            const floor = t.fieldY + t.fieldH;
            const strayed: number[] = [];
            for (let i = 0; i < t.n; i++) {
              if (!Number.isFinite(t.x[i]!) || !Number.isFinite(t.y[i]!)) { strayed.push(i); continue; }
              // Grains parked off the table's top-left (the strip's chips) and held ones are placed by their own rules.
              if (t.y[i]! < 0) continue;
              if (t.y[i]! > floor + 1e-3) strayed.push(i);
            }
            expect([label, width, arrange, strayed.slice(0, 5)]).toEqual([label, width, arrange, []]);
          }
        }
      }
    });
  }
});

group('the narrow strip\'s horizon', () => {
  test('is the same stack of strata under jewels: jewels the costliest, clear of each other and of the crest; merged grains out of the grid', () => {
    const items = world(5000, { every: DAY / 100 });
    const t = targets(items, { width: 700 });
    expect(t.horizon).toBe(true);
    const body = t.strata.find((s) => s.key === 'pan')!, jewels = keptJewels(t), grid = inGrid(t);
    expect(jewels.length).toBe(clampJ(5000));
    expect(new Set(jewels)).toEqual(new Set(dearest(items, range(0, 5000), jewels.length)));
    let peak = 0;
    for (let k = 0; k < body.n; k++) peak = Math.max(peak, body.tops[(body.layers - 1) * body.n + k]!);
    expect(peak).toBeLessThanOrEqual((body.base - 4) * HORIZON_FILL + 1e-3);
    for (const i of jewels) {
      expect(t.y[i]! + t.r[i]!).toBeLessThanOrEqual(body.base - crestAt(body, t.x[i]!) + 0.01);
      expect(grid.has(i)).toBe(true);
    }
    for (let a = 0; a < jewels.length; a++) for (let b = a + 1; b < jewels.length; b++) {
      expect(Math.hypot(t.x[jewels[a]!]! - t.x[jewels[b]!]!, t.y[jewels[a]!]! - t.y[jewels[b]!]!)).toBeGreaterThanOrEqual(t.r[jewels[a]!]! + t.r[jewels[b]!]! - 1e-3);
    }
    for (let i = 0; i < t.n; i++) if (!(t.f[i]! & JEWEL)) { expect(t.f[i]! & MERGED).toBeTruthy(); expect(grid.has(i)).toBe(false); }
  });

  test('a strip with a mesh holding grains: the held are parked (invisible, not pickable), the kept still a horizon', () => {
    const items = world(3000, { every: DAY / 100 });
    const band = items.map((_, i) => (i % 4 === 0 ? 0 : 1));
    const t = targets(items, { width: 700, committed: 1, band, stack: 'q' });
    const grid = inGrid(t);
    expect(t.horizon).toBe(true);
    for (let i = 0; i < t.n; i++) if (t.f[i]! & HELD) { expect(t.a[i]).toBe(0); expect(grid.has(i)).toBe(false); }
    expect(keptJewels(t).length).toBe(clampJ(2250));
  });
});

void HOUR;
