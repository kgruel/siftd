// Fix round, lane A ("truth and bays"): the director's rulings A1 to A10 as tests.
import { describe as group, expect, test } from 'bun:test';
import { crestAt, smooth } from '../lib/field/strata';
import { FIELD, JEWEL, MERGED } from '../lib/field/store';
import { xOf } from '../lib/field/clock';
import { DAY, targets, world } from './pass2-kit';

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
