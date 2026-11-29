// Pass two of the pan's clarity: the mineral strata (Notes 4 and 7). The dense
// pan's horizon and jewels, a bay's beads or sediment with crest jewels, the
// plate's drift, the readout's place, and what the hit grid admits.
import { describe as group, expect, test } from 'bun:test';
import {
  BAY_BEADS, BAY_JEWELS_MAX, BAY_JEWELS_MIN, BAY_TOP, BEAD_HELD_ALPHA, HOPPER, HORIZON_FILL, JEWELS_MAX, JEWELS_MIN, MOUND_ROOM, NORMAL, PLATE_SLIDE, READ_H, SCREEN, TALUS_FILL,
  bayJewelCount, costliest, jewelCount, layoutTable, type Item, type TableInput,
} from '../lib/table';
import { FIELD, HELD, JEWEL, MERGED, targetsFor, type Targets } from '../lib/field/store';
import { crestAt, extentAt, lerpStrata, skyAt, smooth } from '../lib/field/strata';
import { eachIn } from '../lib/field/grid';
import { magnification, reveal, shownAt, pick, resetLens } from '../lib/field/lens';

const DAY = 86_400_000;
const NOW = Date.parse('2026-11-28T12:00:00Z');
const VENDORS = ['anthropic', 'openai', 'google'];
const ORES: Record<string, string> = { anthropic: 'ore.clay', openai: 'ore.jade', google: 'ore.lapis' };

/** `n` conversations, newest first, one every `every` ms; costs vary and every eleventh is unpriced. */
function corpus(n: number, every = DAY / 3): Item[] {
  return Array.from({ length: n }, (_, i) => {
    const vendor = VENDORS[(i * 7) % 3 === 0 ? 0 : i % 3]!;
    return {
      id: `c${String(i).padStart(5, '0')}`, at: NOW - i * every, ended: NOW - i * every + 600_000,
      name: `ws${i % 5}`, harness: 'claude_code', vendor, tokens: ((i * 37) % 100) * 1000 + 10,
      cost: i % 11 === 0 ? null : ((i * 53) % 97) * 0.37 + 0.01, ore: ORES[vendor]!, parent: '', kin: '', errors: 0,
    };
  });
}
const input = (items: Item[], over: Partial<TableInput> = {}): TableInput => ({
  width: 1440, height: 900, committed: 0, drafting: false, items, band: items.map(() => 0), openId: '', arrange: 'when', offset: 0, epoch: NOW, ...over,
});
const targets = (items: Item[], over: Partial<TableInput> = {}): Targets => targetsFor(layoutTable(input(items, over)).seq)!;
const costOf = (c: Item) => c.cost;
const inGrid = (t: Targets) => {
  const g = t.grid!, seen = new Set<number>();
  eachIn(g, 0, 0, 1440, 900, (i) => seen.add(i));
  return seen;
};

group('the dense horizon', () => {
  test('is drawn above 1,200 kept and not at or below', () => {
    const at = targets(corpus(NORMAL, DAY / 10));
    expect(at.horizon).toBe(false);
    expect(at.strata.some((s) => s.key === 'pan')).toBe(false);
    expect(Array.from(at.f).some((f) => f & MERGED)).toBe(false);
    const over = targets(corpus(NORMAL + 1, DAY / 10));
    expect(over.horizon).toBe(true);
    expect(over.strata.filter((s) => s.key === 'pan')).toHaveLength(1);
    // It is what passes the committed meshes that counts, not what a draft keeps.
    const items = corpus(NORMAL + 400, DAY / 10);
    const band = items.map((_, i) => (i < 450 ? 0 : 1));
    expect(targets(items, { committed: 1, band }).horizon).toBe(false);
    expect(targets(items, { committed: 0, drafting: true, band }).horizon).toBe(true);
    // A narrow strip draws the same horizon when dense.
    expect(targets(corpus(NORMAL + 300, DAY / 10), { width: 700 }).horizon).toBe(true);
    expect(targets(corpus(NORMAL - 300, DAY / 10), { width: 700 }).horizon).toBe(false);
  });

  test('its jewels are the costliest kept, priced before unpriced, as many as the share says', () => {
    for (const n of [NORMAL + 50, 15000, 30000]) {
      const items = corpus(n, DAY / 40);
      const t = targets(items);
      const jewels = items.map((_, i) => i).filter((i) => t.f[i]! & JEWEL);
      expect(jewels.length).toBe(Math.min(JEWELS_MAX, Math.max(JEWELS_MIN, Math.round(n * 0.006))));
      expect(jewels.length).toBe(jewelCount(n));
      const cheapestJewel = Math.min(...jewels.map((i) => costOf(items[i]!) ?? Infinity));
      for (let i = 0; i < n; i++) {
        if (t.f[i]! & JEWEL) continue;
        expect(t.f[i]! & MERGED).toBeTruthy();
        expect(costOf(items[i]!) ?? -1).toBeLessThanOrEqual(cheapestJewel);
      }
      // Above the crest, at their true time, none overlapping.
      const body = t.strata.find((s) => s.key === 'pan')!;
      for (const i of jewels) {
        expect(t.y[i]! + t.r[i]!).toBeLessThanOrEqual(body.base - crestAt(body, t.x[i]!) + 0.01);
        expect(t.y[i]! - t.r[i]!).toBeGreaterThanOrEqual(t.fieldY);
        for (const j of jewels) if (j > i) expect(Math.hypot(t.x[i]! - t.x[j]!, t.y[i]! - t.y[j]!)).toBeGreaterThanOrEqual(t.r[i]! + t.r[j]! - 1e-3);
      }
      // The dearer float higher over the ridge under them, give or take the settling (A7: they follow the
      // ridge, so it is their clearance over the crest that grows with cost, not their height on the page).
      const priced = jewels.filter((i) => costOf(items[i]!) !== null).sort((a, b) => costOf(items[b]!)! - costOf(items[a]!)!);
      const air = (i: number) => body.base - crestAt(body, t.x[i]!) - t.y[i]!;
      const top = priced.slice(0, 5).reduce((m, i) => m + air(i), 0) / 5, low = priced.slice(-5).reduce((m, i) => m + air(i), 0) / 5;
      // This corpus repeats its costs: equal costs float alike, so the comparison holds only where they differ.
      if (costOf(items[priced[4]!]!)! > costOf(items[priced[priced.length - 5]!]!)!) expect(top).toBeGreaterThan(low);
    }
  });

  test('costliest ranks the priced by cost, then the unpriced by tokens', () => {
    const cost = Float32Array.from([1, NaN, 5, NaN, 3]), tokens = Float64Array.from([1, 900, 1, 100, 1]);
    expect(costliest([0, 1, 2, 3, 4], cost, tokens, 5)).toEqual([2, 4, 0, 1, 3]);
    expect(costliest([0, 1, 2, 3, 4], cost, tokens, 2)).toEqual([2, 4]);
  });

  test('merged grains are not in the hit grid; jewels are', () => {
    const t = targets(corpus(4000, DAY / 30));
    const grid = inGrid(t);
    for (let i = 0; i < t.n; i++) {
      if (t.f[i]! & MERGED) expect(grid.has(i)).toBe(false);
      if (t.f[i]! & JEWEL && !(t.f[i]! & HELD)) expect(grid.has(i)).toBe(true);
    }
  });

  test('the horizon fills about 70% of the band, stacked by lab, its layers never crossing', () => {
    const t = targets(corpus(6000, DAY / 30));
    const body = t.strata.find((s) => s.key === 'pan')!;
    let peak = 0;
    for (let k = 0; k < body.n; k++) {
      for (let l = 1; l < body.layers; l++) expect(body.tops[l * body.n + k]!).toBeGreaterThanOrEqual(body.tops[(l - 1) * body.n + k]! - 1e-4);
      peak = Math.max(peak, body.tops[(body.layers - 1) * body.n + k]!);
    }
    expect(peak).toBeLessThanOrEqual(t.fieldH * HORIZON_FILL + 1e-3);
    expect(peak).toBeGreaterThan(t.fieldH * HORIZON_FILL * 0.9);
    // Its sky is its crest.
    const x = (body.s0 + body.n * body.ds / 2);
    expect(skyAt(t.sky!, x, body.base)).toBeCloseTo(body.base - crestAt(body, x), 3);
  });

  test('the loupe reveals every kept grain of its span as a bead, from one layout the pick shares', () => {
    resetLens();
    const t = targets(corpus(8000, DAY / 30));
    const k = t.clock!, fx = (k.x0 + k.x1) / 2, fy = t.fieldY + t.fieldH - 10;
    const m = magnification(t);
    const r = reveal(t, fx, m);
    expect(r.n).toBeGreaterThan(0);
    // Every kept grain whose column lies inside the span, once.
    const ids = new Set(Array.from(r.i.subarray(0, r.n)));
    expect(ids.size).toBe(r.n);
    for (let q = 0; q < r.n; q++) {
      expect(r.r[q]!).toBeGreaterThan(0.4);
      expect(r.x[q]!).toBeGreaterThanOrEqual(fx - 90);
      expect(r.x[q]!).toBeLessThanOrEqual(fx + 90);
      expect(r.y[q]! + r.r[q]!).toBeLessThanOrEqual(t.fieldY + t.fieldH + 1e-3);
      expect(r.y[q]! - r.r[q]!).toBeGreaterThanOrEqual(t.fieldY);
    }
    // Columns are anchored to time: a step of the pointer slides the beads, it does not reshuffle them.
    const r2 = reveal(t, fx + 1, m);
    const at = (rv: typeof r, i: number) => { for (let q = 0; q < rv.n; q++) if (rv.i[q] === i) return q; return -1; };
    let same = 0;
    for (let q = 0; q < r.n; q++) { const q2 = at(r2, r.i[q]!); if (q2 >= 0 && Math.abs(r2.y[q2]! - r.y[q]!) < 1e-3) same++; }
    expect(same).toBeGreaterThan(r.n * 0.8);
    // The pick is the nearest revealed bead; the card's place is where the loupe shows it.
    const hot = pick(t, fx, fy);
    expect(ids.has(hot)).toBe(true);
    const [sx, sy] = shownAt(t, hot, fx, fy);
    const q = at(reveal(t, fx, m), hot);
    expect(sx).toBe(reveal(t, fx, m).x[q]!);
    expect(sy).toBe(reveal(t, fx, m).y[q]!);
  });
});

group('a bay\'s catch', () => {
  // Mesh 0 holds the first `held` of the corpus; the rest pass.
  const one = (n: number, held: number, over: Partial<TableInput> = {}) => {
    const items = corpus(n, DAY / 6);
    const band = items.map((_, i) => (i < held ? 0 : 1));
    return { items, band, t: targets(items, { committed: 1, band, stack: 'q', ...over }) };
  };

  test(`${BAY_BEADS} or fewer are full-size beads piled against the wire; more are sediment with crest jewels`, () => {
    const small = one(300, BAY_BEADS);
    expect(small.t.bays[0]!.mode).toBe('beads');
    for (let i = 0; i < BAY_BEADS; i++) {
      expect(small.t.f[i]! & JEWEL).toBeTruthy();
      expect(small.t.f[i]! & MERGED).toBeFalsy();
      expect(small.t.a[i]).toBeCloseTo(BEAD_HELD_ALPHA, 5);
      expect(small.t.r[i]!).toBeGreaterThan(1.5);
    }
    // No two beads touch.
    for (let i = 0; i < BAY_BEADS; i++) for (let j = i + 1; j < BAY_BEADS; j++) {
      expect(Math.hypot(small.t.x[i]! - small.t.x[j]!, small.t.y[i]! - small.t.y[j]!)).toBeGreaterThan(small.t.r[i]! + small.t.r[j]!);
    }
    expect(small.t.strata.some((s) => s.bay === 0)).toBe(false);
    const big = one(300, BAY_BEADS + 1);
    expect(big.t.bays[0]!.mode).toBe('strata');
    expect(big.t.strata.filter((s) => s.bay === 0)).toHaveLength(1);
    const jewels = Array.from({ length: BAY_BEADS + 1 }, (_, i) => i).filter((i) => big.t.f[i]! & JEWEL);
    expect(jewels.length).toBeGreaterThanOrEqual(Math.min(BAY_JEWELS_MIN, 5));
    expect(jewels.length).toBeLessThanOrEqual(BAY_JEWELS_MAX);
    expect(big.t.bays[0]!.jewels).toBe(jewels.length);
  });

  test('a mound\'s crest jewels are its costliest; the rest rest inside their own layer and are never picked', () => {
    const { items, t } = one(800, 400);
    const held = Array.from({ length: 400 }, (_, i) => i);
    const jewels = held.filter((i) => t.f[i]! & JEWEL);
    expect(jewels.length).toBeGreaterThanOrEqual(BAY_JEWELS_MIN);
    expect(jewels.length).toBeLessThanOrEqual(bayJewelCount(400));
    const cheapest = Math.min(...jewels.map((i) => costOf(items[i]!) ?? Infinity));
    const grid = inGrid(t);
    const body = t.strata.find((s) => s.bay === 0)!;
    for (const i of held) {
      if (t.f[i]! & JEWEL) {
        expect(grid.has(i)).toBe(true);
        // On the crest.
        expect(Math.abs(body.base - crestAt(body, t.x[i]!) - (t.y[i]! + t.r[i]!))).toBeLessThan(1);
        continue;
      }
      expect(t.f[i]! & MERGED).toBeTruthy();
      expect(grid.has(i)).toBe(false);
      expect(costOf(items[i]!) ?? -1).toBeLessThanOrEqual(cheapest);
    }
    // The dune is highest at the wire and falls away upstream, never flat-topped.
    const first = crestAt(body, body.s0 + body.ds), last = crestAt(body, body.s0 + (body.n - 2) * body.ds);
    expect(last).toBeGreaterThan(first);
    let flat = 0;
    for (let k = 1; k < body.n; k++) if (Math.abs(body.tops[(body.layers - 1) * body.n + k]! - body.tops[(body.layers - 1) * body.n + k - 1]!) < 0.02) flat++;
    expect(flat).toBeLessThan(body.n * 0.2);
  });

  // A2 changed the floor: a mound never stands lower than the tallest bead pile (TALUS_FILL of its maximum), not 10 px.
  test('a mound\'s height follows its share of the corpus, from a floor of the tallest bead pile', () => {
    let floor = 0;
    const peaks = [40, 120, 400, 700].map((held) => {
      const { t } = one(800, held);
      const body = t.strata.find((s) => s.bay === 0)!;
      floor = TALUS_FILL * (t.bays[0]!.floor - BAY_TOP - MOUND_ROOM);
      let peak = 0;
      for (let k = 0; k < body.n; k++) peak = Math.max(peak, body.tops[(body.layers - 1) * body.n + k]!);
      return peak;
    });
    for (let k = 1; k < peaks.length; k++) expect(peaks[k]!).toBeGreaterThan(peaks[k - 1]!);
    expect(peaks[0]!).toBeGreaterThanOrEqual(floor - 1.5);
  });

  test('the readout sits above the low side of the pile, under the nameplate, clear of the crest and its jewels', () => {
    for (const held of [12, 60, 400, 700]) {
      const items = corpus(800, DAY / 6);
      const band = items.map((_, i) => (i < held ? 0 : 1));
      const table = layoutTable(input(items, { committed: 1, band, stack: 'q' }));
      const t = targetsFor(table.seq)!, bay = t.bays[0]!;
      const y = table.readY[0]!;
      expect(y).toBeGreaterThanOrEqual(BAY_TOP + 2);
      for (let x = bay.x0; x <= bay.x0 + (bay.x1 - bay.x0) * 0.7; x++) expect(y + READ_H).toBeLessThanOrEqual(skyAt(bay.sky, x, bay.floor) + 1e-3);
      for (let i = 0; i < held; i++) {
        if (!(t.f[i]! & JEWEL) || t.x[i]! - t.r[i]! > bay.x0 + (bay.x1 - bay.x0) * 0.7) continue;
        expect(t.y[i]! - t.r[i]!).toBeGreaterThanOrEqual(y + READ_H - 1e-3);
      }
    }
  });

  test('a draft\'s bay is the same at the draft\'s lighter alpha', () => {
    const items = corpus(600, DAY / 6);
    const band = items.map((_, i) => (i < 200 ? 0 : 1));
    const t = targets(items, { committed: 0, drafting: true, band, draft: 'q' });
    const body = t.strata.find((s) => s.bay === 0)!;
    expect(body.alpha).toBeLessThan(0.5);
    expect(body.key).toBe('bay:q');
  });

  test('on the plate, the same grammar on its side: jewels at their true cost height, the rest inside the drift', () => {
    const items = corpus(800, DAY / 6);
    const band = items.map((_, i) => (i < 300 ? 0 : 1));
    const t = targets(items, { committed: 1, band, stack: 'q', arrange: 'plate' });
    const body = t.strata.find((s) => s.bay === 0)!;
    expect(body.side).toBe(1);
    const p = t.plate!;
    const yOf = (c: number | null) => (c === null ? p.gutter : p.bottom - ((Math.log10(Math.max(0.01, c)) - p.lo) / (p.hi - p.lo)) * (p.bottom - p.top));
    for (let i = 0; i < 300; i++) {
      if (t.f[i]! & JEWEL) {
        // A4: at its cost height, or slid along the outline (at most PLATE_SLIDE) where several share it.
        expect(Math.abs(t.y[i]! - yOf(items[i]!.cost))).toBeLessThanOrEqual(PLATE_SLIDE + 1e-3);
        expect(t.x[i]! + t.r[i]!).toBeLessThanOrEqual(body.base - crestAt(body, t.y[i]!) + 1e-3);
      } else {
        expect(t.f[i]! & MERGED).toBeTruthy();
        expect(Math.abs(t.y[i]! - yOf(items[i]!.cost))).toBeLessThanOrEqual(body.ds * 1.5);
        const reach = body.base - t.x[i]!, l = ['ore.clay', 'ore.jade', 'ore.lapis'].indexOf(items[i]!.ore);
        const layer = Array.from(body.ore).indexOf(l);
        expect(reach).toBeGreaterThanOrEqual(extentAt(body, layer - 1, t.y[i]!) - 1e-3);
        expect(reach).toBeLessThanOrEqual(extentAt(body, layer, t.y[i]!) + 1e-3);
      }
    }
    // A small catch on the plate: beads at their cost's height.
    const small = targets(items, { committed: 1, band: items.map((_, i) => (i < 20 ? 0 : 1)), stack: 'q', arrange: 'plate' });
    for (let i = 0; i < 20; i++) { expect(small.f[i]! & JEWEL).toBeTruthy(); expect(small.y[i]!).toBeCloseTo(yOf(items[i]!.cost), 3); }
  });

  test('every held grain stays in its own bay\'s x-range, left of its wire', () => {
    const items = corpus(3000, DAY / 30);
    const band = items.map((_, i) => (i % 3 === 0 ? 0 : i % 3 === 1 ? 1 : 2));
    const table = layoutTable(input(items, { committed: 2, band, stack: 'a|b' }));
    const t = targetsFor(table.seq)!, unit = table.geo.unit;
    for (let i = 0; i < t.n; i++) {
      if (!(t.f[i]! & HELD)) continue;
      const left = HOPPER + band[i]! * unit;
      expect(t.x[i]! - t.r[i]!).toBeGreaterThanOrEqual(left);
      expect(t.x[i]! + t.r[i]!).toBeLessThanOrEqual(left + unit - SCREEN);
      expect(t.f[i]! & FIELD).toBeFalsy();
    }
  });
});

group('the strata as shapes', () => {
  test('smoothing keeps the mass and tapers to nothing at the ends', () => {
    const src = Float32Array.from({ length: 60 }, (_, k) => (k >= 20 && k < 40 ? 3 : 0));
    const out = smooth(src, 3);
    expect(out.reduce((a, b) => a + b, 0)).toBeCloseTo(60, 3);
    expect(out[0]!).toBeLessThan(1e-3);
    expect(out[30]!).toBeGreaterThan(out[20]!);
  });

  test('a morph runs from one body to the next along their own extents, and from or to nothing', () => {
    const a = { key: 'pan', side: 0, base: 200, s0: 0, ds: 10, n: 3, layers: 1, ore: Uint8Array.from([0]), tops: Float32Array.from([0, 10, 0]), alpha: 1, bay: -1, ground: 0 };
    const b = { ...a, s0: 100, tops: Float32Array.from([0, 30, 0]) };
    const half = lerpStrata(a, b, 0.5)!;
    expect(half.s0).toBe(50);
    expect(half.tops[1]).toBe(20);
    expect(lerpStrata(null, b, 0.25)!.tops[1]).toBeCloseTo(7.5, 5);
    expect(lerpStrata(a, null, 1)!.tops[1]).toBe(0);
  });
});

test('no grain rests across the stage\'s floor: the contact would hold it off its rest and the field would never sleep', () => {
  const items = corpus(3000, DAY / 30);
  for (const arrange of ['when', 'plate', 'ws', 'via', 'by']) {
    for (const band of [items.map(() => 0), items.map((_, i) => (i % 3 === 0 ? 0 : i % 5 === 0 ? 1 : 2)), items.map((_, i) => (i < 2900 ? 0 : 1))]) {
      const committed = Math.max(...band);
      const t = targets(items, { committed, band, arrange, stack: committed === 0 ? '' : committed === 1 ? 'a' : 'a|b' });
      const floor = t.solids[0]!.y0;
      for (let i = 0; i < t.n; i++) if (t.y[i]! < floor) expect(t.y[i]! + t.r[i]!).toBeLessThanOrEqual(floor);
    }
  }
});
