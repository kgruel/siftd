// What a bay shows of its catch: how many, how dear, whose, and what the readout over it says.
import { afterAll, describe as group, expect, test } from 'bun:test';
import { BAY_BEADS, BAY_TOP, PLATE_LINE, PLATE_SLIDE, READ_H } from '../lib/table';
import { DRAFT, targetsFor, type Targets } from '../lib/field/store';
import { crestAt } from '../lib/field/strata';
import { monoWidth } from '../lib/type';
import { seedCorpus } from '../lib/corpus';
import { conv } from './fixtures';
import { HOUR, NOW, all, boxOf, dearest, holding, isJewel, isMerged, meet, noise, range, sieve, world } from './field-kit';

const SIZES = [5, 19, 35, 36, 68, 150, 379, 700];
const bodyOf = (t: Targets, m: number) => t.strata.find((s) => s.bay === m)!;
/** How high a bay's catch stands (px). */
const height = (t: Targets, m: number) => t.bays[m]!.floor - Math.min(...t.bays[m]!.sky.top);
/** Where a cost stands on the plate, from the line of its own decade and the next. */
const costLine = (t: Targets, cost: number | null) => {
  const p = t.plate!;
  return cost === null ? p.gutter : p.bottom - ((Math.log10(Math.max(0.01, cost)) - p.lo) / (p.hi - p.lo)) * (p.bottom - p.top);
};

group('a bay\'s catch', () => {
  test('is counted whole; 35 or fewer are beads, more are sediment under their dearest eight to twelve', () => {
    for (const [arrange, width] of [['when', 1440], ['when', 900], ['ws', 1440], ['plate', 1440], ['plate', 900]] as const) {
      const items = world(2400), sizes = [0, ...SIZES], { t, mine } = holding(items, sizes, { arrange, width });
      let last = 0;
      sizes.forEach((held, m) => {
        const says = [arrange, width, held], bay = t.bays[m]!, crest = mine[m]!.filter((i) => isJewel(t, i));
        expect([...says, bay.held, bay.mode, bodyOf(t, m) !== undefined]).toEqual([...says, held, held === 0 ? 'none' : held > BAY_BEADS ? 'strata' : 'beads', held > BAY_BEADS]);
        expect(mine[m]!.filter((i) => isMerged(t, i)).length + crest.length).toBe(held);
        if (held <= BAY_BEADS) { expect(crest.length).toBe(held); return; }
        expect([...says, crest.length >= Math.max(8, last), crest.length <= 12]).toEqual([...says, true, true]);
        expect(new Set(crest)).toEqual(dearest(items, mine[m]!, crest.length));
        last = crest.length;
      });
    }
  });

  test('stands higher the more it holds, across the bays of one stage and from one sift to the next', () => {
    const items = world(3000);
    for (const width of [1440, 900]) {
      const { t } = holding(items, SIZES, { width }), stage = SIZES.map((_, m) => height(t, m)), alone = SIZES.map((held) => height(holding(items, [held], { width }).t, 0));
      for (const h of [stage, alone]) h.slice(1).forEach((v, k) => expect([width, SIZES[k + 1]!, v >= h[k]! - 1e-6]).toEqual([width, SIZES[k + 1]!, true]));
      expect(alone[7]!).toBeGreaterThan(1.2 * alone[2]!);
    }
    // A short window has less room, and the catch keeps to it.
    const short = holding(items, [2000], { height: 560 }).t, bay = short.bays[0]!;
    expect(bay.floor - height(short, 0)).toBeGreaterThan(BAY_TOP + READ_H);
  });

  test('of sediment is a flat body of its labs in their shares, rising without a plateau to a crown by the wire, the dearest seated on its crest', () => {
    const items = world(2400).map((c, i) => (i < 600 && i % 3 ? { ...c, vendor: 'openai', ore: 'ore.jade' } : c));
    for (const held of [36, 120, 600]) {
      const { t, mine } = holding(items, [held]), s = bodyOf(t, 0), n = s.n, at = (l: number, k: number) => (l < 0 ? 0 : s.tops[l * n + k]!), crest = range(0, n).map((k) => at(s.layers - 1, k));
      const share = range(0, s.layers).map((l) => mine[0]!.filter((i) => t.c[i] === s.ore[l]).length / held);
      const area = range(0, s.layers).map((l) => range(0, n).reduce((sum, k) => sum + at(l, k) - at(l - 1, k), 0));
      const whole = crest.reduce((a, b) => a + b, 0);
      area.forEach((a, l) => expect(Math.abs(a / whole - share[l]!)).toBeLessThan(0.02));
      const top = crest.indexOf(Math.max(...crest)), third = Math.round((n - 1) * 2 / 3);
      expect((n - 1 - top) * s.ds).toBeLessThanOrEqual(8);
      range(third, top).forEach((k) => expect([held, k, crest[k + 1]! > crest[k]!]).toEqual([held, k, true]));
      expect(crest[top]! - crest[third]!).toBeGreaterThan(0.1 * crest[top]!);
      for (const i of mine[0]!.filter((i) => isJewel(t, i))) expect(Math.abs(t.y[i]! + t.r[i]! - (s.base - crestAt(s, t.x[i]!)))).toBeLessThan(1.01);
    }
  });

  test('of beads has its dearest at the foot of the wire', () => {
    for (const held of [7, 19, 35]) {
      const items = world(600), { t } = holding(items, [held]), [i] = dearest(items, range(0, held), 1), bay = t.bays[0]!;
      expect(bay.x1 - t.x[i!]!).toBeLessThan(2 * t.r[i!]! + 3);
      expect(bay.floor - t.y[i!]! - t.r[i!]!).toBeLessThan(3);
    }
  });

  test('on the plate lies at its own costs: a bead on its line, the sediment\'s dearest within a little of theirs and outside the drift, the drift no longer than its catch', () => {
    const items = world(3000);
    for (const held of [1, 12, 35, 36, 120, 600]) for (const width of [1440, 900]) {
      const { t, mine } = holding(items, [held], { arrange: 'plate', width }), s = bodyOf(t, 0);
      for (const i of mine[0]!) {
        const off = Math.abs(t.y[i]! - costLine(t, items[i]!.cost)), most = held <= BAY_BEADS ? 0.01 : isJewel(t, i) ? PLATE_SLIDE + 1e-3 : 1.5 * s.ds;
        if (off > most) throw new Error(`${held} held: ${i} is ${off} px off its cost`);
        if (s && isJewel(t, i)) expect(t.x[i]! + t.r[i]!).toBeLessThanOrEqual(s.base - crestAt(s, t.y[i]!) + 1e-3);
      }
      if (!s) continue;
      const ys = mine[0]!.map((i) => t.y[i]!);
      expect(s.s0).toBeGreaterThan(Math.min(...ys) - 20);
      expect(s.s0 + s.ds * (s.n - 1)).toBeLessThan(Math.max(...ys) + 20);
    }
  });

  test('of a draft is the same, lighter, and the committed ones are not; a filter turned over keeps its body', () => {
    const items = world(900);
    for (const typed of [10, 300]) {
      const { t, mine } = holding(items, [50, typed], { drafting: true }), solid = holding(items, [50, typed]).t;
      expect(mine[1]!.filter((i) => !(t.f[i]! & DRAFT) || t.a[i]! >= solid.a[i]!)).toEqual([]);
      expect(mine[0]!.filter((i) => t.f[i]! & DRAFT || t.a[i]! !== solid.a[i]!)).toEqual([]);
      expect(t.strata.map((s) => s.alpha < 1)).toEqual(typed > BAY_BEADS ? [false, true] : [false]);
    }
    expect(bodyOf(holding(items, [50], { stack: '-in:x' }).t, 0).key).toBe(bodyOf(holding(items, [50], { stack: 'in:x' }).t, 0).key);
  });
});

group('a bay\'s readout', () => {
  afterAll(() => seedCorpus(null));
  const LABS = ['anthropic', 'openai', 'google'];
  /** `n` conversations, the dearest first held, so a plate's beads stand as high as its readout. */
  const seed = (n: number, cost: (i: number) => number | null) => {
    const list = range(0, n).map((i) => conv({ vendor: LABS[i % 3]!, name: `ws${i % 7}`, at: NOW - i * 3 * HOUR, tokens: 1000 + Math.round(noise(i) * 90_000), cost: cost(i) }));
    seedCorpus(list);
    return list;
  };

  test('is what the priced of the catch cost, `–` when none is priced, nothing when nothing is held, and the same in a narrow bay', async () => {
    const list = [...range(0, 3).map(() => conv({ vendor: 'google', cost: null })), conv({ name: 'beta', cost: 12_900 }), conv({ name: 'beta', cost: 0.6 }), conv({ name: 'beta', cost: null }), conv({ name: 'alpha', harness: 'codex_cli', cost: 3 }), conv({ name: 'alpha' })];
    seedCorpus(list);
    const stack = 'by:anthropic|in:alpha|via:claude', said = async (width: number) => (await sieve({ stack, width })).filters.filter((m) => !m.slot).map((m) => m.readout);
    for (const width of [1440, 900]) expect([width, await said(width)]).toEqual([width, ['–', '$13k', '$3.00']]);
    expect((await sieve({ stack: 'by:anthropic|by:anthropic' })).filters[1]!.readout).toBe('');
    seed(30, (i) => (i % 2 ? 0.25 : 1.5));
    expect((await sieve({ stack: '-in:ws1' })).filters[0]!.readout).toBe('$3.75'); // 1, 8, 15, 22 and 29 are ws1's: three at $0.25 and two at $1.50.
  });

  test('keeps inside its bay, under the nameplate, and no grain of the catch crosses it, however wide it is, nor the keys over it', async () => {
    let read = 0;
    for (const cost of [(i: number) => 400 / (i + 1), (i: number) => 9000 * noise(i), (i: number) => (i % 3 ? null : 0.4 * noise(i))]) {
      seed(900, cost);
      for (const arrange of ['when', 'plate']) for (const width of [1440, 900]) for (const stack of ['by:openai', 'in:ws1|-in:ws2', '-in:ws1|in:ws2|via:codex', '-on:2026-11-24..2026-11-28|by:google', 'in:=ws1|-model:=a-name-of-two-lines']) {
        const s = await sieve({ stack, arrange, width }), t = targetsFor(s.fieldSeq)!;
        s.filters.filter((m) => m.readout !== '').forEach((m) => {
          const bay = t.bays[m.n - 1]!, x0 = bay.x0 + 2, box = { x0, x1: x0 + monoWidth(m.readout, 10, 0.4) + 14 * m.readLabs.length, y0: m.readY, y1: m.readY + READ_H }, says = [arrange, width, stack, m.n];
          expect([...says, box.x1 <= bay.x1 + 1, box.y0 >= BAY_TOP + 2 + (m.plate.includes('\n') ? PLATE_LINE : 0), box.y1 <= bay.floor]).toEqual([...says, true, true, true]);
          // Its letters and marks are 10 px in a line of 14; by WHEN a jewel at the wire may come 1 px over their foot.
          expect([...says, all(t).filter((i) => t.bay[i] === m.n - 1 && !isMerged(t, i) && meet(boxOf(t, i), { ...box, y1: box.y1 - 3 }))]).toEqual([...says, []]);
          // The two keys under the nameplate: 24 px each and 5 between, the last with its offset, the pile's room under them.
          const keys = { x0: bay.x0 - 1, x1: bay.x0 + 55, y0: bay.top - 30, y1: bay.top - 4 };
          expect([...says, 'keys', all(t).filter((i) => t.bay[i] === m.n - 1 && !isMerged(t, i) && meet(boxOf(t, i), keys))]).toEqual([...says, 'keys', []]);
          read++;
        });
      }
    }
    expect(read).toBeGreaterThan(60);
  });
});
