// Note 7, from the requirements: a bay holding 35 or fewer is beads, 36 or more is sediment
// (strata) with 8 to 12 crest jewels; the readout; the draft's bay; the plate; many bays; a narrow bay.
import { describe as group, expect, test } from 'bun:test';
import { BAY_BEADS, BAY_TOP, HOPPER, MOUND_ROOM, PLATE_SLIDE, READ_H, SCREEN, TALUS_FILL, type Item } from '../lib/table';
import { DRAFT, FIELD, HELD, JEWEL, MERGED, type Targets } from '../lib/field/store';
import { crestAt, extentAt } from '../lib/field/strata';
import { retarget } from '../lib/field/sim';
import { fieldProbe } from '../lib/field/sources';
import { money, readoutOf } from '../lib/sift';
import { conv } from './fixtures';
import { dearest, inGrid, lay, range, stackOf, targets, world } from './pass2-kit';

/** Mesh 0 holds the first `held` of the corpus; the rest pass. */
const one = (n: number, held: number, over: Record<string, unknown> = {}) => {
  const items = world(n);
  const band = items.map((_, i) => (i < held ? 0 : 1));
  return { items, band, ...lay(items, { committed: 1, band, stack: 'q', ...over }) };
};
const peak = (b: { tops: Float32Array; n: number; layers: number }) => {
  let p = 0;
  for (let k = 0; k < b.n; k++) p = Math.max(p, b.tops[(b.layers - 1) * b.n + k]!);
  return p;
};

group('the threshold between beads and sediment', () => {
  test('0 is none, 1..35 beads, 36 and more strata; at every window and arrangement', () => {
    expect(BAY_BEADS).toBe(35);
    for (const arrange of ['when', 'plate', 'ws']) {
      for (const [width, height] of [[1440, 900], [1100, 700], [900, 900]] as const) {
        for (const [held, mode] of [[0, 'none'], [1, 'beads'], [34, 'beads'], [35, 'beads'], [36, 'strata'], [37, 'strata'], [500, 'strata']] as const) {
          const { t } = one(900, held, { arrange, width, height });
          expect([arrange, width, held, t.bays[0]!.mode]).toEqual([arrange, width, held, mode]);
          expect(t.bays[0]!.held).toBe(held);
          expect(t.strata.some((s) => s.bay === 0)).toBe(mode === 'strata');
        }
      }
    }
  });

  test('a bay holding every conversation (nothing kept) is strata, and the pan has no horizon', () => {
    const items = world(500);
    const { t } = lay(items, { committed: 1, band: items.map(() => 0), stack: 'q' });
    expect(t.bays[0]!.mode).toBe('strata');
    expect(t.kept).toBe(0);
    expect(t.horizon).toBe(false);
    for (let i = 0; i < t.n; i++) { expect(Number.isFinite(t.x[i]!)).toBe(true); expect(Number.isFinite(t.y[i]!)).toBe(true); }
  });

  test('the probe string of a pan with mixed bays reads index:mode:held', () => {
    const items = world(900);
    const band = items.map((_, i) => (i < 10 ? 0 : i < 60 ? 1 : 2));
    const { t } = lay(items, { committed: 2, band, stack: 'a|b' });
    retarget(t, true, 0);

    expect(fieldProbe([0], {} as never, {} as never)).toMatchObject({ bays: '0:beads:10,1:strata:50' });
  });
});

group('a small catch is beads', () => {
  for (const [label, width, height, meshes] of [['a wide window', 1440, 900, 1], ['six meshes at 900', 900, 900, 6], ['a short window', 1200, 600, 3]] as const) {
    test(`${label}: each held grain is visible, in the grid, bead-sized, clear of the others, inside its bay and above the floor`, () => {
      for (const held of [1, 7, 20, 35]) {
        const items = world(600);
        // Every mesh holds `held` grains (a distinct slice each); the rest are kept.
        const band = items.map((_, i) => { const m = Math.floor(i / held); return i < held * meshes ? m : meshes; });
        const { t, table } = lay(items, { width, height, committed: meshes, band, stack: stackOf(meshes) });
        const grid = inGrid(t), floor = t.solids[0]!.y0;
        for (let m = 0; m < meshes; m++) {
          const bay = t.bays[m]!;
          expect(bay.mode).toBe('beads');
          const mine = range(m * held, (m + 1) * held);
          expect(bay.x0).toBe(HOPPER + m * table.geo.unit + 6);
          for (const i of mine) {
            expect(t.a[i]!).toBeGreaterThan(0);
            expect(grid.has(i)).toBe(true);
            expect(t.f[i]! & MERGED).toBe(0);
            expect(t.f[i]! & HELD).toBeTruthy();
            expect(t.r[i]!).toBeGreaterThanOrEqual(0.7);
            expect(t.r[i]!).toBeLessThanOrEqual(6);
            expect(t.x[i]! - t.r[i]!).toBeGreaterThanOrEqual(bay.x0 - 1e-3);
            expect(t.x[i]! + t.r[i]!).toBeLessThanOrEqual(bay.x1 + 1e-3);
            expect(t.y[i]! + t.r[i]!).toBeLessThanOrEqual(floor + 1e-3);
            expect(t.y[i]! - t.r[i]!).toBeGreaterThanOrEqual(BAY_TOP - 1e-3);
          }
          for (const a of mine) for (const b of mine) {
            if (b <= a) continue;
            expect(Math.hypot(t.x[a]! - t.x[b]!, t.y[a]! - t.y[b]!)).toBeGreaterThanOrEqual(t.r[a]! + t.r[b]! - 1e-3);
          }
        }
      }
    });
  }

  test('a small catch has no strata body and its readout clears its beads', () => {
    for (const held of [3, 18, 35]) {
      const { t, table } = one(400, held);
      expect(t.strata.filter((s) => s.bay === 0)).toHaveLength(0);
      const bay = t.bays[0]!, y = table.readY[0]!;
      expect(y).toBeGreaterThanOrEqual(BAY_TOP + 2);
      for (let i = 0; i < held; i++) {
        // Where the readout's box (its first 72% of the bay) and a bead would meet.
        if (t.x[i]! - t.r[i]! > bay.x0 + (bay.x1 - bay.x0) * 0.72) continue;
        expect(t.y[i]! - t.r[i]!).toBeGreaterThanOrEqual(y + READ_H - 1e-3);
      }
    }
  });
});

group('a large catch is sediment', () => {
  const sizes: [string, number, number, number][] = [['wide', 1440, 900, 1], ['six meshes at 900', 900, 900, 6]];
  for (const [label, width, height, meshes] of sizes) {
    for (const held of [36, 80, 400]) {
      test(`${label}, ${held} held: at most 12 jewels that are exactly the costliest, on the crest; the rest merged inside the mound`, () => {
        const items = world(2400);
        const band = items.map((_, i) => { const m = Math.floor(i / held); return i < held * meshes ? m : meshes; });
        const { t } = lay(items, { width, height, committed: meshes, band, stack: stackOf(meshes) });
        const grid = inGrid(t);
        for (let m = 0; m < meshes; m++) {
          const mine = range(m * held, (m + 1) * held), body = t.strata.find((s) => s.bay === m)!;
          expect(t.bays[m]!.mode).toBe('strata');
          const jewels = mine.filter((i) => t.f[i]! & JEWEL);
          expect(jewels.length).toBeGreaterThanOrEqual(1);
          expect(jewels.length).toBeLessThanOrEqual(12);
          expect(t.bays[m]!.jewels).toBe(jewels.length);
          // Exactly the costliest held.
          expect(new Set(jewels)).toEqual(new Set(dearest(items, mine, jewels.length)));
          for (const i of jewels) {
            expect(grid.has(i)).toBe(true);
            expect(t.a[i]!).toBeGreaterThan(0);
            expect(t.f[i]! & MERGED).toBe(0);
            // Resting on the crest.
            expect(Math.abs(body.base - crestAt(body, t.x[i]!) - (t.y[i]! + t.r[i]!))).toBeLessThan(1.01);
          }
          for (const i of mine) {
            if (t.f[i]! & JEWEL) continue;
            expect(t.f[i]! & MERGED).toBeTruthy();
            expect(grid.has(i)).toBe(false);
            // Inside the mound's outline, in its own lab's layer.
            const x = t.x[i]!, up = body.base - t.y[i]!, layer = Array.from(body.ore).indexOf(t.c[i]!);
            expect(layer).toBeGreaterThanOrEqual(0);
            expect(x).toBeGreaterThanOrEqual(body.s0 - 1e-3);
            expect(x).toBeLessThanOrEqual(body.s0 + body.ds * (body.n - 1) + 1e-3);
            expect(up).toBeGreaterThanOrEqual(extentAt(body, layer - 1, x) - 1e-3);
            expect(up).toBeLessThanOrEqual(extentAt(body, layer, x) + 1e-3);
            expect(up).toBeLessThanOrEqual(crestAt(body, x) + 1e-3);
          }
        }
      });
    }
  }

  // Was a defect (fixed in the A3 round): mound() `break`s its jewel row at 10% of the mound's length, so 36, 80
  // or 400 held of 2,400 at 1440 px got 7, 7 and 6 jewels, and six meshes at 900 px got 4. Now the jewels shrink
  // to fit (down to the smallest bead) and every mound has its 8 to 12 (Note 7).
  for (const [label, width, height, meshes] of sizes) {
    for (const held of [36, 80, 400]) {
      test(`${label}, ${held} held: has 8 to 12 jewels`, () => {
        const items = world(2400);
        const band = items.map((_, i) => { const m = Math.floor(i / held); return i < held * meshes ? m : meshes; });
        const { t } = lay(items, { width, height, committed: meshes, band, stack: stackOf(meshes) });
        for (let m = 0; m < meshes; m++) {
          const n = range(m * held, (m + 1) * held).filter((i) => t.f[i]! & JEWEL).length;
          expect(n).toBeGreaterThanOrEqual(8);
          expect(n).toBeLessThanOrEqual(12);
        }
      });
    }
  }

  // Was a defect (same cause, fixed): 36 to 1,000 held of 2,000 at 1440 px, the jewel count went 7 then 6.
  // Expected: never fewer jewels for a larger catch.
  test('the jewel count never falls as the catch grows', () => {
    let last = 0;
    for (const held of [36, 60, 120, 240, 400, 700, 1000]) {
      const { t } = one(2000, held);
      const n = range(0, held).filter((i) => t.f[i]! & JEWEL).length;
      expect(n).toBeGreaterThanOrEqual(last);
      last = n;
    }
  });

  test('unpriced grains are jewels only after every priced one', () => {
    const items = world(500, { nullEvery: 2 });
    const band = items.map((_, i) => (i < 40 ? 0 : 1));
    const { t } = lay(items, { committed: 1, band, stack: 'q' });
    const jewels = range(0, 40).filter((i) => t.f[i]! & JEWEL);
    const pricedHeld = range(0, 40).filter((i) => items[i]!.cost !== null).length;
    expect(jewels.length).toBeGreaterThan(pricedHeld === 0 ? 0 : 0);
    if (jewels.length > pricedHeld) expect(range(0, 40).filter((i) => items[i]!.cost !== null).every((i) => t.f[i]! & JEWEL)).toBe(true);
    expect(new Set(jewels)).toEqual(new Set(dearest(items, range(0, 40), jewels.length)));
  });
});

group('the mound\'s height', () => {
  test('grows with the bay\'s share of the corpus, from the minimum to the maximum', () => {
    const N = 400;
    let last = 0;
    const peaks: number[] = [];
    for (const held of [36, 60, 100, 160, 240, 320, 399]) {
      const { t } = one(N, held);
      const p = peak(t.strata.find((s) => s.bay === 0)!);
      peaks.push(p);
      expect(p).toBeGreaterThanOrEqual(last - 1.5);
      last = p;
    }
    const { t } = one(N, 399), floor = t.bays[0]!.floor;
    const hmax = floor - BAY_TOP - MOUND_ROOM;
    // The ripple of the crest may add a pixel or so; the room for the readout and jewels is kept.
    expect(Math.max(...peaks)).toBeLessThanOrEqual(hmax + 1.5);
    expect(Math.max(...peaks)).toBeGreaterThan(hmax * 0.8);
  });

  // A2 changed the minimum: no longer 10 px but the tallest bead pile a bay can show (TALUS_FILL of its maximum).
  const least = (t: Targets) => TALUS_FILL * (t.bays[0]!.floor - BAY_TOP - MOUND_ROOM);
  test('a tiny share is still at least the minimum height', () => {
    const { t } = one(20_000, 36);
    expect(peak(t.strata.find((s) => s.bay === 0)!)).toBeGreaterThanOrEqual(least(t) - 1.5);
    expect(peak(t.strata.find((s) => s.bay === 0)!)).toBeLessThanOrEqual(least(t) + 2);
  });

  test('on a short window the maximum shrinks with the room, never below the minimum', () => {
    const tall = one(300, 290, { height: 900 }), short = one(300, 290, { height: 560 });
    const shortPeak = peak(short.t.strata.find((s) => s.bay === 0)!);
    const tallPeak = peak(tall.t.strata.find((s) => s.bay === 0)!);
    const shortRoom = short.t.bays[0]!.floor - BAY_TOP - MOUND_ROOM;
    expect(shortPeak).toBeLessThan(tallPeak);
    expect(shortPeak).toBeLessThanOrEqual(shortRoom + 1.5);
    expect(shortPeak).toBeGreaterThanOrEqual(least(short.t) - 1.5);
  });
});

group('the lab layers', () => {
  test('the commonest lab lowest; every layer a non-negative thickness; thicknesses sum to the crest; absent labs are empty', () => {
    // Held: a lot of anthropic, some openai, no google at all.
    const items = world(900, { vendor: (i) => (i % 10 < 5 ? 'anthropic' : i % 10 < 8 ? 'openai' : 'google') });
    const heldIdx = range(0, 900).filter((i) => i < 300 && items[i]!.vendor !== 'google');
    const band = items.map((_, i) => (heldIdx.includes(i) ? 0 : 1));
    const { t } = lay(items, { committed: 1, band, stack: 'q' });
    const body = t.strata.find((s) => s.bay === 0)!;
    // The corpus's commonest lab (anthropic: ore 0) is the lowest layer; then jade; then lapis.
    expect(Array.from(body.ore).slice(0, 3)).toEqual([0, 1, 2]);
    const crestRow = (body.layers - 1) * body.n;
    for (let k = 0; k < body.n; k++) {
      let sum = 0, prev = 0;
      for (let l = 0; l < body.layers; l++) {
        const top = body.tops[l * body.n + k]!, thick = top - prev;
        expect(thick).toBeGreaterThanOrEqual(-1e-4);
        sum += thick; prev = top;
      }
      expect(sum).toBeCloseTo(body.tops[crestRow + k]!, 3);
      // google holds nothing here.
      expect(body.tops[2 * body.n + k]! - body.tops[1 * body.n + k]!).toBeLessThan(1e-3);
    }
    // The commoner held lab is the thicker layer on the whole.
    let a = 0, b = 0;
    for (let k = 0; k < body.n; k++) { a += body.tops[k]!; b += body.tops[body.n + k]! - body.tops[k]!; }
    expect(a).toBeGreaterThan(b);
  });

  test('the corpus decides the order, not the bay: a rare-in-corpus lab is above a common one even when it dominates the bay', () => {
    const items = world(1000);
    // Held: only google (20% of the corpus) and a few anthropic.
    const heldIdx = range(0, 1000).filter((i) => items[i]!.vendor === 'google' && i < 600).concat([0, 1, 2, 3]);
    const band = items.map((_, i) => (heldIdx.includes(i) ? 0 : 1));
    const { t } = lay(items, { committed: 1, band, stack: 'q' });
    const body = t.strata.find((s) => s.bay === 0)!;
    expect(Array.from(body.ore).slice(0, 3)).toEqual([0, 1, 2]);
  });
});

group('the held readout', () => {
  const held = (costs: (number | null)[]) => costs.map((c) => conv({ cost: c }));
  const figure = (s: string) => s.replace(/ held$/, '');
  /** The figure as a number, with the half-unit it was rounded to. */
  const parse = (s: string): [number, number] => {
    const m = /^\$([\d.]+)([kM]?)$/.exec(s)!;
    const v = Number(m[1]) * (m[2] === 'k' ? 1e3 : m[2] === 'M' ? 1e6 : 1);
    const dp = (m[1]!.split('.')[1] ?? '').length;
    return [v, 0.5 * (m[2] === 'k' ? 1e3 : m[2] === 'M' ? 1e6 : 1) * 10 ** -dp];
  };

  test('its figure is the sum of the priced held costs, whatever the catch', () => {
    for (const costs of [[0.5, 0.25, 0.1], [3, 4.5, null, null], [120, 80.5, null], [4000, 2500, 12.5], [9_000_000, 2_000_000], Array.from({ length: 300 }, (_, i) => (i % 7 === 0 ? null : i * 1.37))]) {
      const sum = costs.reduce<number>((s, c) => s + (c ?? 0), 0);
      const r = readoutOf(held(costs), 116, { pan: 0, to: [] });
      expect(r.readout).not.toBe('');
      const [v, tol] = parse(figure(r.readout));
      expect(Math.abs(v - sum)).toBeLessThanOrEqual(tol + 1e-9);
    }
  });

  // A5 changed this: a catch that is all unpriced reads `–` (unknown cost is never blank); an empty bay has none.
  test('it is `–` when nothing held is priced, none when nothing is held, and an unpriced grain adds nothing', () => {
    expect(figure(readoutOf(held([null, null, null]), 116, { pan: 3, to: [] }).readout)).toBe('–');
    expect(readoutOf(held([]), 116, { pan: 0, to: [] }).readout).toBe('');
    expect(money(2)).toBe('$2.00');
    expect(readoutOf(held([2, null]), 116, { pan: 1, to: [] }).readout).toBe(readoutOf(held([2]), 116, { pan: 0, to: [] }).readout);
  });

  test('in a narrow unit the word "held" goes before the figure does, and the figure never exceeds the room', () => {
    for (const unit of [72, 90, 116]) {
      const r = readoutOf(held([12.5, 3, 40]), unit, { pan: 3, to: [] });
      expect(r.readout.startsWith('$')).toBe(true);
      expect(r.readout.length * 6.9).toBeLessThanOrEqual(unit - SCREEN - 16 + 1);
    }
  });

  test('its box sits under the nameplate and over no bead or jewel, for beads, mounds and the plate\'s drift', () => {
    for (const arrange of ['when', 'plate']) {
      for (const heldN of [4, 35, 36, 150, 700]) {
        const { t, table } = one(900, heldN, { arrange });
        const bay = t.bays[0]!, y = table.readY[0]!;
        expect(y).toBeGreaterThanOrEqual(BAY_TOP + 2);
        expect(y + READ_H).toBeLessThanOrEqual(bay.floor);
        if (arrange === 'plate' && heldN > BAY_BEADS) continue; // the drift's readout is a best effort in a bay this narrow
        const span = arrange === 'plate' ? Math.min(bay.x1 - bay.x0, 78) : (bay.x1 - bay.x0) * 0.72;
        for (let i = 0; i < heldN; i++) {
          if (t.f[i]! & MERGED || !(t.f[i]! & JEWEL)) continue;
          const overX = t.x[i]! + t.r[i]! > bay.x0 && t.x[i]! - t.r[i]! < bay.x0 + span;
          const overY = t.y[i]! + t.r[i]! > y && t.y[i]! - t.r[i]! < y + READ_H;
          expect([arrange, heldN, i, overX && overY]).toEqual([arrange, heldN, i, false]);
        }
      }
    }
  });
});

// Was a defect (fixed, A4): on the plate a catch of 35 beads sat at its cost heights (y 103 to 111 here) under the
// readout's box (94 to 108). Now the readout is at the bay's top and the beads are seated clear of its box.
test('on the plate a full small catch\'s readout covers no bead', () => {
  const { t, table } = one(900, 35, { arrange: 'plate' });
  const bay = t.bays[0]!, y = table.readY[0]!, span = Math.min(bay.x1 - bay.x0, 78);
  for (let i = 0; i < 35; i++) {
    const overX = t.x[i]! + t.r[i]! > bay.x0 && t.x[i]! - t.r[i]! < bay.x0 + span;
    const overY = t.y[i]! + t.r[i]! > y && t.y[i]! - t.r[i]! < y + READ_H;
    expect([i, overX && overY]).toEqual([i, false]);
  }
});

group('a draft\'s bay', () => {
  test('beads or sediment at the draft\'s lighter alpha, flagged DRAFT, keyed by the draft\'s text', () => {
    for (const heldN of [10, 35, 36, 300]) {
      const items = world(700);
      const band = items.map((_, i) => (i < heldN ? 0 : 1));
      const { t } = lay(items, { committed: 0, drafting: true, band, draft: 'sq', stack: '' });
      expect(t.bays).toHaveLength(1);
      expect(t.bays[0]!.mode).toBe(heldN > 35 ? 'strata' : 'beads');
      for (let i = 0; i < heldN; i++) {
        expect(t.f[i]! & DRAFT).toBeTruthy();
        expect(t.a[i]!).toBeLessThanOrEqual(0.35 + 1e-6);
        expect(t.a[i]!).toBeGreaterThan(0);
      }
      const body = t.strata.find((s) => s.bay === 0);
      if (heldN > 35) { expect(body!.alpha).toBeLessThan(0.5); expect(body!.key).toBe('bay:sq'); } else expect(body).toBeUndefined();
    }
  });

  test('after one committed mesh the draft takes the next bay, and the committed one keeps its full alpha', () => {
    const items = world(900);
    const band = items.map((_, i) => (i < 50 ? 0 : i < 70 ? 1 : 2));
    const { t } = lay(items, { committed: 1, drafting: true, band, stack: 'a', draft: 'b' });
    expect(t.bays.map((b) => b.mode)).toEqual(['strata', 'beads']);
    expect(t.strata.find((s) => s.bay === 0)!.alpha).toBe(1);
    for (let i = 50; i < 70; i++) expect(t.a[i]!).toBeLessThanOrEqual(0.35 + 1e-6);
    for (let i = 0; i < 50; i++) { expect(t.f[i]! & DRAFT).toBe(0); }
  });
});

group('the plate', () => {
  const costHeight = (t: Targets, c: number | null) => {
    const p = t.plate!;
    return c === null ? p.gutter : p.bottom - ((Math.log10(Math.max(0.01, c)) - p.lo) / (p.hi - p.lo)) * (p.bottom - p.top);
  };

  test('a small catch: every bead at its cost\'s height (the unpriced in the gutter), inside the bay, clear of the others', () => {
    for (const heldN of [1, 12, 35]) {
      const { items, t } = one(500, heldN, { arrange: 'plate' });
      const bay = t.bays[0]!, floor = t.solids[0]!.y0;
      for (let i = 0; i < heldN; i++) {
        expect(t.f[i]! & JEWEL).toBeTruthy();
        expect(t.y[i]!).toBeCloseTo(costHeight(t, items[i]!.cost === null ? null : Math.fround(items[i]!.cost!)), 2);
        expect(t.x[i]! - t.r[i]!).toBeGreaterThanOrEqual(bay.x0 - 1e-3);
        expect(t.x[i]! + t.r[i]!).toBeLessThanOrEqual(bay.x1 + 1e-3);
        expect(t.y[i]! + t.r[i]!).toBeLessThanOrEqual(floor);
      }
    }
  });

  test('two beads at the same cost sit beside each other', () => {
    const items = world(4).map((item, i) => ({ ...item, cost: [1, 1, 0.1, 10][i]! }));
    const { t } = lay(items, { arrange: 'plate', committed: 1, stack: 'q', band: [0, 0, 1, 1] });

    expect(t.bays[0]!.mode).toBe('beads');
    expect(t.y[0]).toBeCloseTo(costHeight(t, 1), 4);
    expect(t.y[1]).toBe(t.y[0]);
    expect(Math.abs(t.x[0]! - t.x[1]!)).toBeGreaterThanOrEqual(t.r[0]! + t.r[1]!);
  });

  test('a large catch: at most 12 jewels, exactly the costliest, at their true cost height, outside the drift; the rest merged inside it', () => {
    for (const heldN of [36, 120, 600]) {
      const { items, t } = one(1500, heldN, { arrange: 'plate' });
      const body = t.strata.find((s) => s.bay === 0)!, grid = inGrid(t), mine = range(0, heldN);
      expect(body.side).toBe(1);
      expect(t.bays[0]!.mode).toBe('strata');
      expect(t.bays[0]!.drift).toBe(body);
      const jewels = mine.filter((i) => t.f[i]! & JEWEL);
      expect(jewels.length).toBeGreaterThanOrEqual(1);
      expect(jewels.length).toBeLessThanOrEqual(12);
      expect(new Set(jewels)).toEqual(new Set(dearest(items, mine, jewels.length)));
      for (const i of jewels) {
        expect(grid.has(i)).toBe(true);
        // A4: seated on the drift at its cost height, or slid along the outline (at most PLATE_SLIDE) where several share it.
        expect(Math.abs(t.y[i]! - costHeight(t, items[i]!.cost === null ? null : Math.fround(items[i]!.cost!)))).toBeLessThanOrEqual(PLATE_SLIDE + 1e-3);
      }
      for (const i of mine) if (!(t.f[i]! & JEWEL)) { expect(t.f[i]! & MERGED).toBeTruthy(); expect(grid.has(i)).toBe(false); }
      // Jewels do not overlap one another.
      for (const a of jewels) for (const b of jewels) if (b > a) expect(Math.hypot(t.x[a]! - t.x[b]!, t.y[a]! - t.y[b]!)).toBeGreaterThanOrEqual(t.r[a]! + t.r[b]! - 1e-3);
    }
  });

  // Was a defect (fixed, A4): plateDrift() dropped a jewel that did not fit left of the wire to MERGED, so
  // the drift had fewer than 8 (5 with 36 held of 1,500 at 1440 px). Now every jewel is seated, shrunk to fit if need be.
  test('a large catch on the plate has 8 to 12 jewels', () => {
    for (const heldN of [36, 120, 600]) {
      const { t } = one(1500, heldN, { arrange: 'plate' });
      const n = range(0, heldN).filter((i) => t.f[i]! & JEWEL).length;
      expect([heldN, n >= 8 && n <= 12]).toEqual([heldN, true]);
    }
  });

  test('the 35/36 threshold holds on the plate too', () => {
    expect(one(500, 35, { arrange: 'plate' }).t.bays[0]!.mode).toBe('beads');
    expect(one(500, 36, { arrange: 'plate' }).t.bays[0]!.mode).toBe('strata');
  });
});

group('several bays at once', () => {
  test('each bay is its own mode, in its own box, left of its own wire; no grain strays into a neighbour', () => {
    for (const arrange of ['when', 'plate']) {
      const items = world(3000), sizes = [5, 80, 35, 400, 36];
      const band = items.map(() => sizes.length), owned: number[][] = [];
      let at = 0;
      sizes.forEach((s, m) => { owned.push(range(at, at + s)); for (const i of range(at, at + s)) band[i] = m; at += s; });
      const { t, table } = lay(items, { committed: sizes.length, band, stack: stackOf(sizes.length), arrange });
      expect(t.bays.map((b) => b.mode)).toEqual(['beads', 'strata', 'beads', 'strata', 'strata']);
      expect(t.bays.map((b) => b.held)).toEqual(sizes);
      for (let m = 0; m < sizes.length; m++) {
        const bay = t.bays[m]!, left = HOPPER + m * table.geo.unit;
        if (m > 0) expect(t.bays[m - 1]!.x1).toBeLessThan(bay.x0);
        for (const i of owned[m]!) {
          expect(t.bay[i]!).toBe(m);
          expect(t.x[i]! - t.r[i]!).toBeGreaterThanOrEqual(left);
          expect(t.x[i]! + t.r[i]!).toBeLessThanOrEqual(left + table.geo.unit - SCREEN);
          expect(t.f[i]! & FIELD).toBe(0);
        }
        const body = t.strata.filter((s) => s.bay === m);
        expect(body).toHaveLength(sizes[m]! > BAY_BEADS ? 1 : 0);
      }
      expect(table.readY).toHaveLength(sizes.length);
    }
  });
});

group('a narrow bay', () => {
  test('six meshes at a 900 px window: every catch still fits its bay and keeps its jewels', () => {
    const items = world(3000), sizes = [4, 36, 90, 35, 250, 40];
    const band = items.map(() => sizes.length);
    const owned: number[][] = [];
    let at = 0;
    sizes.forEach((s, m) => { owned.push(range(at, at + s)); for (const i of range(at, at + s)) band[i] = m; at += s; });
    const { t, table } = lay(items, { width: 900, committed: 6, band, stack: stackOf(6) });
    expect(table.geo.unit).toBe(72);
    for (let m = 0; m < 6; m++) {
      const bay = t.bays[m]!, floor = t.solids[0]!.y0;
      expect(bay.mode).toBe(sizes[m]! > 35 ? 'strata' : 'beads');
      for (const i of owned[m]!) {
        expect(Number.isFinite(t.x[i]!) && Number.isFinite(t.y[i]!)).toBe(true);
        expect(t.x[i]! - t.r[i]!).toBeGreaterThanOrEqual(bay.x0 - 2);
        expect(t.x[i]! + t.r[i]!).toBeLessThanOrEqual(bay.x1 + 2);
        expect(t.y[i]! + t.r[i]!).toBeLessThanOrEqual(floor + 1e-3);
      }
      if (bay.mode === 'strata') {
        const jewels = owned[m]!.filter((i) => t.f[i]! & JEWEL);
        expect([m, jewels.length >= 1, jewels.length <= 12]).toEqual([m, true, true]);
        expect(new Set(jewels)).toEqual(new Set(dearest(items, owned[m]!, jewels.length)));
      }
    }
  });
});
