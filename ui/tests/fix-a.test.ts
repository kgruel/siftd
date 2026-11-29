// Fix round, lane A ("truth and bays"): the director's rulings A1 to A10 as tests.
import { describe as group, expect, test } from 'bun:test';
import { crestAt, smooth } from '../lib/field/strata';
import { FIELD, JEWEL, MERGED } from '../lib/field/store';
import { xOf } from '../lib/field/clock';
import { readoutOf, wordFits } from '../lib/sift';
import { conv } from './fixtures';
import { DAY, lay, targets, world } from './pass2-kit';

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
  const held = (costs: (number | null)[]) => costs.map((c) => conv({ cost: c }));
  test('`held` only if every bay has room for it', () => {
    for (const unit of [72, 90, 116]) {
      const bays = [held([0.5]), held([12_000.5, 900]), held([null])];
      const word = bays.every((b) => wordFits(b, unit));
      const reads = bays.map((b) => readoutOf(b, unit, { pan: 0, to: [] }, word).readout);
      expect(new Set(reads.map((s) => s.endsWith(' held'))).size).toBe(1);
      for (const s of reads) expect(s.length * 6.9).toBeLessThanOrEqual(unit - 10 - 16 + 1);
    }
    // A wide unit with short figures says `held` in every bay.
    expect([held([0.5]), held([3])].every((b) => wordFits(b, 116))).toBe(true);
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
