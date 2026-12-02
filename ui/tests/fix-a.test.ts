// Fix round, lane A ("truth and bays"): the director's rulings A1 to A10 as tests.
import { describe as group, expect, test } from 'bun:test';
import { crestAt, smooth } from '../lib/field/strata';
import { FIELD, JEWEL, MERGED, type Targets } from '../lib/field/store';
import { xOf } from '../lib/field/clock';
import { BAY_BEAD_SCALE, BAY_JEWEL_SCALE, BAY_TOP, BEADS, bayJewelCount, costliest } from '../lib/table';
import { seedCorpus } from '../lib/corpus';
import { readoutOf, sift } from '../lib/sift';
import { conv } from './fixtures';
import { DAY, lay, range, stackOf, targets, world } from './pass2-kit';

group('A1: the horizon does not sink at its ends', () => {
  test('smoothing is normalised at the domain\'s edges: a steady signal stays steady to both ends', () => {
    const out = smooth(new Float32Array(40).fill(5), 4);
    for (const v of out) expect(v).toBeCloseTo(5, 4);
    // Outside the cover answers nothing; a half-covered sample weighs half.
    const cover = Float32Array.from({ length: 40 }, (_, k) => (k < 30 ? 1 : 0));
    const src = Float32Array.from({ length: 40 }, (_, k) => (k < 30 ? 5 : 0));
    const cut = smooth(src, 4, cover);
    expect(cut[29]!).toBeCloseTo(5, 4);
    expect(cut[30]!).toBe(0);
  });

  for (const [n, every] of [[6000, DAY / 40], [20_000, DAY / 36]] as const) {
    test(`${n} kept at a flat daily rate: the crest is flat right to both ends, within a few percent`, () => {
      const items = world(n, { every });
      const t = targets(items), body = t.strata.find((s) => s.key === 'pan')!;
      // The ends of the heap's columns: where the newest and the oldest merged grains rest.
      const xs = items.map((_, i) => i).filter((i) => t.f[i]! & MERGED).map((i) => t.x[i]!);
      const newest = Math.max(...xs), oldest = Math.min(...xs), mid = crestAt(body, (newest + oldest) / 2);
      expect(mid).toBeGreaterThan(10);
      for (const d of [0, 1, 3, 6, 12, 24]) {
        expect([d, Math.abs(crestAt(body, newest - d) / mid - 1) < 0.06]).toEqual([d, true]);
        expect([d, Math.abs(crestAt(body, oldest + d) / mid - 1) < 0.06]).toEqual([d, true]);
      }
    });
  }
});

group('A5: unknown cost is `–`, never blank', () => {
  const held = (costs: (number | null)[], vendor = 'google') => costs.map((c) => conv({ cost: c, vendor }));
  test('a bay holding only unpriced grains reads `–` with its lab marks; an empty bay reads nothing', () => {
    const r = readoutOf(held([null, null, null]), 116, { pan: 3, to: [] });
    expect(r.readout.replace(/ held$/, '')).toBe('–');
    expect(r.readLabs).toEqual(['google']);
    expect(r.heldSaid).toContain('none of it priced');
    expect(readoutOf([], 116, { pan: 0, to: [] }).readout).toBe('');
  });

  test('the plate\'s unpriced gutter has a `–` label after the decades, at the gutter, with no token (not a mesh)', () => {
    const items = world(300);
    const { table, t } = lay(items, { arrange: 'plate' });
    const last = table.decades[table.decades.length - 1]!;
    expect(last).toEqual({ token: '', y: Math.round(t.plate!.gutter), label: '–' });
    expect(table.decades.filter((d) => d.token === '')).toHaveLength(1);
    expect(table.decades.slice(0, -1).every((d) => d.token.startsWith('$>') && d.y < last.y)).toBe(true);
    expect(lay(items, { arrange: 'when' }).table.decades).toHaveLength(0);
  });
});

group('A8: one readout format across a stage\'s bays', () => {
  test('`held` only if every bay has room for it', async () => {
    seedCorpus([
      conv({ vendor: 'google', cost: null }),
      conv({ name: 'beta', cost: 12_900 }),
      conv({ name: 'alpha', harness: 'codex_cli', cost: 3 }),
      conv({ name: 'alpha' }),
    ]);
    try {
      const args = (width: number): Parameters<typeof sift>[0] =>
        ['by:anthropic|in:alpha|via:claude', '', '', 120, 'when', '', width, 900, 0, '', Date.UTC(2026, 10, 28)];
      const narrow = await sift(args(900), {} as never, {} as never);
      const wide = await sift(args(1440), {} as never, {} as never);
      expect(narrow.meshes.filter((m) => !m.slot).map((m) => m.readout)).toEqual(['–', '$13k', '$3.00']);
      expect(wide.meshes.filter((m) => !m.slot).map((m) => m.readout)).toEqual(['– held', '$13k held', '$3.00 held']);
    } finally {
      seedCorpus(null);
    }
  });
});

/** How high a bay's catch stands: the floor to the top of its sky (beads, or the mound with its jewels). */
const standing = (t: Targets, b: number) => t.bays[b]!.floor - Math.min(...Array.from(t.bays[b]!.sky.top));
const oneBay = (n: number, held: number, over: Record<string, unknown> = {}) => {
  const items = world(n);
  return lay(items, { committed: 1, band: items.map((_, i) => (i < held ? 0 : 1)), stack: 'q', ...over }).t;
};

group('A2: a bay\'s height is monotone in what it holds', () => {
  test('5, 19, 35, 36, 68, 379 of 521 and 283 of 20,000: the crest never falls as the count grows', () => {
    for (const width of [1440, 900]) {
      const cases: [number, number][] = [[5, 521], [19, 521], [35, 521], [36, 521], [68, 521], [283, 20_000], [379, 521]];
      const hs = cases.map(([held, n]) => standing(oneBay(n, held, { width }), 0));
      for (let k = 1; k < hs.length; k++) expect([width, cases[k]![0], hs[k]! >= hs[k - 1]! - 1e-6]).toEqual([width, cases[k]![0], true]);
      // 283 of 20,000 (1.4%) stands clear of the tallest bead pile, not at a floor of 10 px.
      expect(hs[5]!).toBeGreaterThan(hs[2]!);
    }
  });

  test('across the bays of one stage, ordered by what they hold', () => {
    const items = world(3000), sizes = [5, 19, 35, 36, 68, 379];
    const band = items.map(() => sizes.length);
    let at = 0;
    sizes.forEach((s, m) => { for (let i = at; i < at + s; i++) band[i] = m; at += s; });
    for (const width of [1440, 1100]) {
      const { t } = lay(items, { width, committed: sizes.length, band, stack: stackOf(sizes.length) });
      const hs = sizes.map((_, m) => standing(t, m));
      for (let k = 1; k < hs.length; k++) expect(hs[k]!).toBeGreaterThanOrEqual(hs[k - 1]! - 1e-6);
    }
  });

  test('a small catch is a poured talus: offset rows, the dearest at the wire\'s foot, no bead outside the bay', () => {
    for (const held of [7, 19, 35]) {
      const t = oneBay(600, held), bay = t.bays[0]!, mine = range(0, held);
      const ys = new Set(mine.map((i) => Math.round(t.y[i]! * 2) / 2));
      // Not a square lattice: the bead centres do not share a handful of rows and columns.
      const xs = new Set(mine.map((i) => Math.round(t.x[i]! * 2) / 2));
      expect(xs.size + ys.size).toBeGreaterThan(Math.min(held, 8));
      for (const i of mine) {
        expect(t.x[i]! - t.r[i]!).toBeGreaterThanOrEqual(bay.x0 - 1e-3);
        expect(t.x[i]! + t.r[i]!).toBeLessThanOrEqual(bay.x1 + 1e-3);
        expect(t.y[i]! + t.r[i]!).toBeLessThanOrEqual(bay.floor + 1e-3);
      }
      // The dearest rests on the floor against the wire.
      const dear = costliest(mine, t.cost, Float64Array.from(mine.map(() => 0)), 1)[0]!;
      expect(t.x[dear]!).toBeGreaterThan(bay.x1 - 2 * t.r[dear]! - 3);
      expect(t.y[dear]! + t.r[dear]!).toBeGreaterThan(bay.floor - 3);
      // The pile leans on the wire: the right half holds more beads than the left.
      const midX = (bay.x0 + bay.x1) / 2;
      expect(mine.filter((i) => t.x[i]! > midX).length).toBeGreaterThanOrEqual(mine.filter((i) => t.x[i]! <= midX).length);
    }
  });

  test('full-size beads when there is room', () => {
    const t = oneBay(600, 12);
    for (let i = 0; i < 12; i++) expect(t.r[i]!).toBeCloseTo((BEADS[t.size[i]!]! * BAY_BEAD_SCALE) / 2, 5);
  });
});

group('A3: crest jewels and the drift\'s profile', () => {
  test('8 to 12 jewels for every mound, never fewer as the catch grows, six meshes at 900 px included', () => {
    let last = 0;
    for (const held of [36, 50, 90, 150, 300, 400, 800, 1500]) {
      const t = oneBay(2400, held);
      const n = range(0, held).filter((i) => t.f[i]! & JEWEL).length;
      expect([held, n >= 8 && n <= 12, n >= last]).toEqual([held, true, true]);
      last = n;
    }
    const items = world(3000), sizes = [400, 380, 360, 340, 320, 300];
    const band = items.map(() => 6);
    let at = 0;
    sizes.forEach((s, m) => { for (let i = at; i < at + s; i++) band[i] = m; at += s; });
    const { t } = lay(items, { width: 900, committed: 6, band, stack: stackOf(6) });
    at = 0;
    for (let m = 0; m < 6; m++) {
      const mine = range(at, at + sizes[m]!); at += sizes[m]!;
      const jewels = mine.filter((i) => t.f[i]! & JEWEL), bay = t.bays[m]!;
      expect([m, jewels.length]).toEqual([m, bayJewelCount(sizes[m]!)]);
      for (const a of jewels) {
        expect(t.x[a]! - t.r[a]!).toBeGreaterThanOrEqual(bay.x0 - 1e-3);
        expect(t.x[a]! + t.r[a]!).toBeLessThanOrEqual(bay.x1 + 1e-3);
        expect(t.r[a]!).toBeGreaterThanOrEqual((BEADS[0] * BAY_JEWEL_SCALE) / 2 - 1e-6);
        for (const b of jewels) if (b > a) expect(Math.hypot(t.x[a]! - t.x[b]!, t.y[a]! - t.y[b]!)).toBeGreaterThanOrEqual(t.r[a]! + t.r[b]! - 1e-3);
      }
    }
  });

  test('settled into the crest at uneven spacing', () => {
    const t = oneBay(2400, 400), body = t.strata.find((s) => s.bay === 0)!;
    const jewels = range(0, 400).filter((i) => t.f[i]! & JEWEL).sort((a, b) => t.x[b]! - t.x[a]!);
    const gaps: number[] = [];
    for (let k = 1; k < jewels.length; k++) gaps.push(t.x[jewels[k - 1]!]! - t.r[jewels[k - 1]!]! - (t.x[jewels[k]!]! + t.r[jewels[k]!]!));
    for (const i of jewels) {
      const sink = t.y[i]! + t.r[i]! - (body.base - crestAt(body, t.x[i]!));
      expect(sink).toBeGreaterThan(0.2);
      expect(sink).toBeLessThan(1.01);
    }
    expect(Math.max(...gaps) - Math.min(...gaps)).toBeGreaterThan(1);
  });

  test('a rounded shoulder and a slip face at the wire: the crest stands a few px back, then falls to the wire', () => {
    for (const held of [36, 400]) {
      const t = oneBay(2400, held), body = t.strata.find((s) => s.bay === 0)!, L = body.layers;
      const crest = (k: number) => body.tops[(L - 1) * body.n + k]!;
      let top = 0;
      for (let k = 0; k < body.n; k++) if (crest(k) > crest(top)) top = k;
      const back = body.s0 + (body.n - 1) * body.ds - (body.s0 + top * body.ds);
      expect(back).toBeGreaterThanOrEqual(1.5);
      expect(back).toBeLessThanOrEqual(8);
      expect(crest(body.n - 1)).toBeLessThan(crest(top));
      expect(crest(body.n - 1)).toBeGreaterThan(crest(top) * 0.8);
      // Not a straight ramp: the crest's slope changes along the dune (concave toe, convex shoulder).
      const q = (u: number) => crest(Math.round(u * (body.n - 1)));
      expect(q(0.1) - q(0)).toBeLessThan(q(0.2) - q(0.1));
      expect(q(0.8) - q(0.7)).toBeLessThan(q(0.6) - q(0.5));
    }
  });

  test('each lab layer is exactly its share at the wire, and wavers within ±8% along the dune', () => {
    const items = world(2400);
    const t = lay(items, { committed: 1, band: items.map((_, i) => (i < 600 ? 0 : 1)), stack: 'q' }).t;
    const body = t.strata.find((s) => s.bay === 0)!, L = body.layers, n = body.n;
    const share = Array.from({ length: L }, (_, l) => range(0, 600).filter((i) => Array.from(body.ore).indexOf(t.c[i]!) === l).length / 600);
    for (let k = 0; k < n; k++) {
      const crest = body.tops[(L - 1) * n + k]!;
      if (crest < 4) continue;
      for (let l = 0; l < L; l++) {
        if (share[l]! === 0) continue;
        const thick = (body.tops[l * n + k]! - (l > 0 ? body.tops[(l - 1) * n + k]! : 0)) / crest;
        const off = thick / share[l]! - 1;
        if (k === n - 1) expect(Math.abs(off)).toBeLessThan(1e-3);
        else expect(Math.abs(off)).toBeLessThanOrEqual(0.08 + 1e-6);
      }
    }
  });
});

group('A4: the plate\'s bay', () => {
  for (const [label, width, meshes] of [['wide', 1440, 1], ['six meshes at 900', 900, 6]] as const) {
    test(`${label}: every jewel seated against the drift or a neighbour, none demoted, none over another`, () => {
      for (const heldN of [36, 120, 600]) {
        const items = world(4000);
        const band = items.map((_, i) => { const m = Math.floor(i / heldN); return i < heldN * meshes ? m : meshes; });
        const { t } = lay(items, { width, committed: meshes, band, stack: stackOf(meshes), arrange: 'plate' });
        for (let m = 0; m < meshes; m++) {
          const mine = range(m * heldN, (m + 1) * heldN), body = t.strata.find((s) => s.bay === m)!, bay = t.bays[m]!;
          const jewels = mine.filter((i) => t.f[i]! & JEWEL);
          expect([heldN, m, jewels.length]).toEqual([heldN, m, bayJewelCount(heldN)]);
          for (const a of jewels) {
            expect(t.x[a]! - t.r[a]!).toBeGreaterThanOrEqual(bay.x0 - 1e-3);
            const outline = body.base - crestAt(body, t.y[a]!);
            expect(t.x[a]! + t.r[a]!).toBeLessThanOrEqual(outline + 1e-3);
            // Touching: the outline (or the wire), or a neighbour within a pixel and a half.
            const onDrift = outline - (t.x[a]! + t.r[a]!) <= 0.6;
            const onMate = jewels.some((b) => b !== a && Math.hypot(t.x[a]! - t.x[b]!, t.y[a]! - t.y[b]!) <= t.r[a]! + t.r[b]! + 1.6);
            expect([heldN, m, a, onDrift || onMate]).toEqual([heldN, m, a, true]);
            for (const b of jewels) if (b > a) expect(Math.hypot(t.x[a]! - t.x[b]!, t.y[a]! - t.y[b]!)).toBeGreaterThanOrEqual(t.r[a]! + t.r[b]! - 1e-3);
          }
        }
      }
    });
  }

  test('the readout sits at the bay\'s top, under the nameplate, for beads and drift alike', () => {
    for (const heldN of [4, 35, 36, 600]) {
      const items = world(1500);
      const { table } = lay(items, { committed: 1, band: items.map((_, i) => (i < heldN ? 0 : 1)), stack: 'q', arrange: 'plate' });
      expect(table.readY[0]).toBe(BAY_TOP + 2);
    }
  });

  test('the drift ends where it reaches: no crest runs up the wire past it', () => {
    const items = world(1500);
    const { t } = lay(items, { committed: 1, band: items.map((_, i) => (i < 300 ? 0 : 1)), stack: 'q', arrange: 'plate' });
    const body = t.strata.find((s) => s.bay === 0)!, crest = (k: number) => body.tops[(body.layers - 1) * body.n + k]!;
    expect(crest(1)).toBeGreaterThanOrEqual(0.25);
    expect(crest(body.n - 2)).toBeGreaterThanOrEqual(0.25);
    // It spans less than the plate's whole height (the old body ran from the plate's top to below its gutter).
    expect(body.ds * (body.n - 1)).toBeLessThan(t.plate!.gutter + 6 - (t.plate!.top - 6));
  });
});

group('A6: the ruler names the year where the clock crosses one', () => {
  for (const [label, width] of [['wide', 1440], ['1100', 1100], ['the narrow strip', 700], ['390', 390]] as const) {
    test(`20,000 over 18 months, ${label}: the years are named; inside one year, none is`, () => {
      const items = world(20_000, { every: (548 * DAY) / 20_000 });
      const { table } = lay(items, { width });
      const said = table.bins.map((b) => b.label).filter((l) => l !== '');
      expect(said.some((l) => l.endsWith("'26"))).toBe(true);
      expect(said.filter((l) => /'\d\d$/.test(l)).length).toBeGreaterThanOrEqual(1);
      // A year is said once.
      for (const y of ["'25", "'26"]) expect(said.filter((l) => l.endsWith(y)).length).toBeLessThanOrEqual(1);
      // Inside one year (this clock: 2 Feb to 28 Nov 2026) no label carries a year.
      const inside = world(3000, { every: (290 * DAY) / 3000 });
      expect(lay(inside, { width }).table.bins.some((b) => /'\d\d$/.test(b.label))).toBe(false);
    });
  }

  test('the plate\'s ruler names them too', () => {
    const items = world(20_000, { every: (548 * DAY) / 20_000 });
    expect(lay(items, { arrange: 'plate' }).table.bins.some((b) => b.label.endsWith("'26"))).toBe(true);
  });
});

group('A10: compartments at a normal count, and the new-strata zone', () => {
  for (const arrange of ['ws', 'via', 'by'] as const) {
    test(`${arrange}: offset rows, not a square grid; none overlapping; dense compartments unchanged`, () => {
      const items = world(900, { ws: (i) => `ws${i % 7}`, vendor: (i) => (i % 10 < 5 ? 'anthropic' : i % 10 < 8 ? 'openai' : 'google') });
      const t = targets(items, { arrange });
      const kept = range(0, 900).filter((i) => t.f[i]! & FIELD);
      // Rows alternate their offset: the x positions of row 0 and row 1 in one compartment differ by half a pitch.
      const byRow = new Map<number, number[]>();
      for (const i of kept) { const y = Math.round(t.y[i]! * 10) / 10; byRow.set(y, [...(byRow.get(y) ?? []), t.x[i]!]); }
      const rows = [...byRow.keys()].sort((a, b) => b - a);
      expect(rows.length).toBeGreaterThan(1);
      const frac = (x: number) => ((x - t.clock!.x0) / t.pitch) % 1;
      expect(Math.abs(frac(byRow.get(rows[0]!)![0]!) - frac(byRow.get(rows[1]!)![0]!))).toBeCloseTo(0.5, 3);
      for (let a = 0; a < kept.length; a += 7) for (let b = a + 1; b < kept.length; b++) {
        const i = kept[a]!, j = kept[b]!;
        expect(Math.hypot(t.x[i]! - t.x[j]!, t.y[i]! - t.y[j]!)).toBeGreaterThanOrEqual(t.r[i]! + t.r[j]! - 1e-3);
      }
      // Dense (over 1,200): the grid stands as it was, every row at one x per column.
      const dense = targets(world(3000, { ws: (i) => `ws${i % 7}` }), { arrange });
      const d0 = range(0, 3000).filter((i) => dense.f[i]! & FIELD).map((i) => ((dense.x[i]! - dense.clock!.x0) / dense.pitch) % 1);
      expect(Math.max(...d0) - Math.min(...d0)).toBeLessThan(1e-3);
    });
  }

  test('the new-strata zone stands a clear gap right of the last compartment, with a quiet `new` label that is not a mesh', () => {
    const items = world(900, { ws: (i) => (i < 40 ? `fresh${i % 3}` : `ws${i % 4}`) });
    const { table, t } = lay(items, { arrange: 'ws', committed: 1, band: items.map((_, i) => (i < 40 ? 0 : 1)), stack: 'q' });
    const comps = table.bins.filter((b) => b.token !== '+new'), last = comps.at(-1)!;
    expect(t.freshX - (last.x + last.w)).toBeGreaterThanOrEqual(18);
    const fresh = table.bins.find((b) => b.token === '+new')!;
    expect(fresh.label).toBe('new');
    expect(fresh.x).toBe(t.freshX);
    // It never runs into the last compartment's name.
    const prev = comps.at(-1)!;
    if (fresh.label !== '') expect(fresh.x).toBeGreaterThanOrEqual(prev.x + prev.label.length * 7.5 + 10 - 1e-6);
    // Nothing held lands there: no label.
    const none = lay(items, { arrange: 'ws' }).table;
    expect(none.bins.some((b) => b.token === '+new')).toBe(false);
  });
});

group('A7: the dense pan\'s jewels float just above the ridge and follow it', () => {
  for (const [n, every, width] of [[20_000, DAY / 36, 1440], [6000, DAY / 9, 1440], [20_000, DAY / 36, 700]] as const) {
    test(`${n} kept at ${width} px: each jewel near its time, clear of the crest, and close over it`, () => {
      const items = world(n, { every });
      const t = targets(items, { width }), body = t.strata.find((s) => s.key === 'pan')!, k = t.clock!;
      const jewels = items.map((_, i) => i).filter((i) => (t.f[i]! & (JEWEL | FIELD)) === (JEWEL | FIELD));
      expect(jewels.length).toBeGreaterThanOrEqual(60);
      const airs: number[] = [];
      for (const i of jewels) {
        const air = body.base - crestAt(body, t.x[i]!) - (t.y[i]! + t.r[i]!);
        expect(air).toBeGreaterThanOrEqual(-0.01);
        airs.push(air);
        expect(Math.abs(t.x[i]! - xOf(k, items[i]!.at))).toBeLessThanOrEqual(12.5);
      }
      // Not a band at the top of the field: most within the lift (about 30 px) of the ridge under them.
      airs.sort((a, b) => a - b);
      expect(airs[Math.floor(airs.length * 0.8)]!).toBeLessThanOrEqual(30);
      for (let a = 0; a < jewels.length; a++) for (let b = a + 1; b < jewels.length; b++) {
        const i = jewels[a]!, j = jewels[b]!;
        expect(Math.hypot(t.x[i]! - t.x[j]!, t.y[i]! - t.y[j]!)).toBeGreaterThanOrEqual(t.r[i]! + t.r[j]! - 1e-3);
      }
    });
  }
});
