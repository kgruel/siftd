// The poured mounds are made faster, never different: every placed x, y and r (and the
// flags, alphas and threads) of a set of corpora, hashed, must stay what it was before the
// speed work (lib/table.ts: placeMounds, pour). A changed hash is a moved bead.
import { describe as group, expect, test } from 'bun:test';
import { NORMAL, READ_H, type Item, type TableInput } from '../lib/table';
import { READ_CHAR, readoutOf, readoutWidth } from '../lib/sift';
import { JEWEL, type Targets } from '../lib/field/store';
import { crestAt } from '../lib/field/strata';
import { DAY, HOUR, NOW, ORES, lay, world } from './pass2-kit';

/** FNV-1a over the bytes of every typed array that says where a grain rests and how it is drawn. */
function hashOf(t: Targets): string {
  let h = 2166136261;
  const eat = (a: ArrayBufferView) => {
    const b = new Uint8Array(a.buffer, a.byteOffset, a.byteLength);
    for (let k = 0; k < b.length; k++) { h ^= b[k]!; h = Math.imul(h, 16777619); }
  };
  for (const a of [t.x, t.y, t.r, t.a, t.f, t.strandStart, t.strand, t.strandOf]) eat(a);
  eat(new Float64Array([t.pitch, t.bays.length, t.strata.length]));
  return (h >>> 0).toString(16).padStart(8, '0');
}

/** Deterministic noise in [0, 1). */
const noise = (k: number) => ((Math.sin(k * 12.9898) * 43758.5453) % 1 + 1) % 1;

function item(id: string, at: number, vendor = 'anthropic', tokens = 1000, over: Partial<Item> = {}): Item {
  return { id, at, ended: at + HOUR, name: 'ws', harness: 'claude_code', vendor, tokens, cost: 1, ore: ORES[vendor]!, parent: '', kin: '', errors: 0, ...over };
}
function busy(n: number, centres: number[], spread: number, vendors = ['anthropic', 'anthropic', 'openai', 'google']): Item[] {
  return Array.from({ length: n }, (_, k) => item(
    `b${String(k).padStart(4, '0')}`, centres[k % centres.length]! + (noise(k) - 0.5) * spread, vendors[k % vendors.length]!, [500, 2000, 8000, 60000][k % 4]!,
  ));
}
function swarm(id: string, at: number, kids: number, vendor = 'anthropic'): Item[] {
  return [
    item(id, at, vendor, 90_000),
    ...Array.from({ length: kids }, (_, k) => item(`${id}k${k}`, at + (k + 1) * 60_000, vendor, [500, 2000, 8000][k % 3]!, { parent: id, kin: 'subagent' })),
  ];
}
function bursty(n: number, bursts: number, spread: number, days = 30): Item[] {
  const n2 = (k: number) => ((Math.sin(k * 78.233 + 1.7) * 43758.5453) % 1 + 1) % 1;
  const items = world(n);
  items.forEach((c, i) => { c.at = NOW - ((i % bursts) / bursts) * days * DAY - n2(i) * spread; c.ended = c.at + 600_000; });
  return items;
}
function withSwarms(singles: number, swarms: number, kids: number): Item[] {
  const items = world(singles, { every: DAY / 8 });
  for (let s = 0; s < swarms; s++) {
    const at = NOW - (s + 0.5) * (singles / swarms) * (DAY / 8), id = `sw${s}`;
    items.push({ ...items[0]!, id, at, ended: at + HOUR, tokens: 90_000, parent: '', kin: '', vendor: 'anthropic', ore: ORES.anthropic! });
    for (let k = 0; k < kids; k++) items.push({ ...items[1]!, id: `${id}k${k}`, at: at + (k + 1) * 60_000, ended: at + (k + 2) * 60_000, tokens: [500, 2000, 8000][k % 3]!, parent: id, kin: 'subagent', vendor: 'anthropic', ore: ORES.anthropic! });
  }
  return items;
}
/** The real archive's shape: 521 over 21 days, busier toward now, two swarms of 39. */
function archiveShape(): Item[] {
  const singles = 521 - 78;
  const items = world(singles);
  items.forEach((c, i) => { c.at = NOW - 21 * DAY * (i / singles) ** 1.4 - noise(i) * 3 * HOUR; c.ended = c.at + 20 * 60_000 * (1 + noise(i + 7) * 6); });
  return [...items, ...swarm('swA', NOW - 2 * DAY, 38), ...swarm('swB', NOW - 9 * DAY, 38, 'openai')];
}
const newestFirst = (items: Item[]) => [...items].sort((a, b) => b.at - a.at || (a.id < b.id ? -1 : 1));

/** A draft that holds every third grain (by hash), with nothing committed: a keystroke. */
const drafted = (items: Item[]): Partial<TableInput> => ({ drafting: true, draft: 'x', band: items.map((_, i) => (noise(i + 3) < 0.34 ? 0 : 1)) });
/** One committed mesh holding a few (a bead pile in its bay) and a draft holding more. */
const committedAndDraft = (items: Item[], few: number): Partial<TableInput> => ({
  committed: 1, drafting: true, stack: 'm0', draft: 'x',
  band: items.map((_, i) => (i % Math.max(1, Math.floor(items.length / few)) === 0 ? 0 : noise(i + 9) < 0.3 ? 1 : 2)),
});

export const CORPORA: [string, () => Item[], (items: Item[]) => Partial<TableInput>][] = [
  ['20 evenly spread', () => world(20, { every: DAY }), () => ({})],
  ['400 evenly spread', () => world(400, { every: DAY / 6 }), () => ({})],
  ['1,200 evenly spread', () => world(NORMAL, { every: DAY / 30 }), () => ({})],
  ['1,200 in 5 bursts', () => bursty(NORMAL, 5, 6 * HOUR), () => ({})],
  ['1,200 in 2 tight bursts', () => bursty(NORMAL, 2, HOUR), () => ({})],
  ['900 in an hour, one 60 days back', () => { const w = world(900, { every: 4000 }); w.push({ ...w[0]!, id: 'old', at: NOW - 60 * DAY, ended: NOW - 60 * DAY + 600_000 }); return w; }, () => ({})],
  ['300 singles, 25 swarms of 8', () => withSwarms(300, 25, 7), () => ({})],
  ['1,200 busy round three days', () => busy(NORMAL, [NOW - 3 * DAY, NOW - DAY, NOW - 10 * DAY], 8 * HOUR), () => ({})],
  ['1,200 within two hours of three weeks', () => [...busy(NORMAL - 2, [NOW - 2 * DAY], 2 * HOUR), item('first', NOW - 21 * DAY), item('last', NOW)], () => ({})],
  ['500 within two hours of three weeks', () => [...busy(498, [NOW - 2 * DAY], 2 * HOUR), item('first', NOW - 21 * DAY), item('last', NOW)], () => ({})],
  ['240 in half an hour, one lab', () => busy(240, [NOW - 2 * DAY], HOUR / 2, ['anthropic']), () => ({})],
  ['160 busy, a swarm of 39 and one of 3', () => [...busy(160, [NOW - 2 * DAY], 8 * HOUR), ...swarm('big', NOW - 2 * DAY, 38), ...swarm('small', NOW - 6 * DAY, 2)], () => ({})],
  ['a swarm of 21 alone', () => swarm('solo', NOW - 2 * DAY, 20), () => ({})],
  ['a swarm of 8 alone', () => swarm('sw0', NOW - 2 * DAY, 7), () => ({})],
  ['the archive\'s shape', archiveShape, () => ({})],
  ['the archive\'s shape, a draft holding a third', archiveShape, drafted],
  ['the archive\'s shape, a bay of 20 and a draft', archiveShape, (items) => committedAndDraft(items, 20)],
  ['the archive\'s shape at 1,000 px', archiveShape, () => ({ width: 1000 })],
  ['the archive\'s shape at 2,400 px', archiveShape, () => ({ width: 2400, height: 1300 })],
  ['1,200 in 5 bursts, a bay of 30 and a draft', () => bursty(NORMAL, 5, 6 * HOUR), (items) => committedAndDraft(items, 30)],
];

/** Hashes taken before the speed work (commit d259b9ee); those marked A9 after a swarm's child came to rest against its bunch, where only swarm members moved. */
const BEFORE: Record<string, string> = {
  "20 evenly spread": '051d66f3',
  "400 evenly spread": '703bf9f3',
  "1,200 evenly spread": 'b9b73ad1',
  "1,200 in 5 bursts": '7d3315f9',
  "1,200 in 2 tight bursts": '6d9f5c67',
  "900 in an hour, one 60 days back": '18c9c532',
  "300 singles, 25 swarms of 8": '601f5539', // A9: its swarms' beads moved
  "1,200 busy round three days": '1dd85f1c',
  "1,200 within two hours of three weeks": 'acd11a8e',
  "500 within two hours of three weeks": 'c9f5ca72',
  "240 in half an hour, one lab": 'a0e7d7b2',
  "160 busy, a swarm of 39 and one of 3": '9f41365c', // A9: its swarms' beads moved
  "a swarm of 21 alone": 'd779c83a', // A9: its swarms' beads moved
  "a swarm of 8 alone": 'a15f38ab', // A9: its swarms' beads moved
  "the archive's shape": 'd426687b', // A9: its swarms' beads moved
  "the archive's shape, a draft holding a third": '6408e698', // A9 (its swarms), then the crown (its drafted bay); then the bays' unit max 116 -> 124 (a nameplate that holds `not used tool`)
  "the archive's shape, a bay of 20 and a draft": '01688782', // A9 (its swarms), then the crown (its drafted bay); then the bays' unit max 116 -> 124
  "the archive's shape at 1,000 px": '79773cfc', // A9: its swarms' beads moved
  "the archive's shape at 2,400 px": '89675f75', // A9: its swarms' beads moved
  "1,200 in 5 bursts, a bay of 30 and a draft": '5cc92d30', // the crown: its drafted bay's mound and merged grains moved; then the bays' unit max 116 -> 124
};

group('the mounds are placed exactly as before', () => {
  for (const [label, make, over] of CORPORA) {
    test(label, () => {
      const items = newestFirst(make());
      const { t } = lay(items, over(items));
      const h = hashOf(t);
      if (process.env.PRINT_HASHES) console.log(`  ${JSON.stringify(label)}: '${h}',`);
      expect([label, h]).toEqual([label, BEFORE[label] ?? '(none)']);
    });
  }
});

// Touch-up (a): past 35 held a bay's mound has no plateau. Its crest rises, gently and all the way, to a
// rounded peak a few px back from the wire, then the slip face falls to the wire.
group('the mound\'s crown', () => {
  const oneBay = (n: number, held: number) => {
    const items = world(n);
    return lay(items, { committed: 1, band: items.map((_, i) => (i < held ? 0 : 1)), stack: 'q' }).t;
  };
  for (const held of [36, 120, 400]) {
    test(`${held} held: it keeps rising over the last third before the wire, to a rounded peak, its jewels on it`, () => {
      const t = oneBay(2400, held), body = t.strata.find((s) => s.bay === 0)!, L = body.layers, n = body.n;
      const crest = (k: number) => body.tops[(L - 1) * n + k]!;
      let top = 0;
      for (let k = 0; k < n; k++) if (crest(k) > crest(top)) top = k;
      const H = crest(top), third = Math.round((n - 1) * 2 / 3);
      // Rising every px from two thirds of the way to the peak, never level for long.
      for (let k = third; k < top; k++) expect([held, k, crest(k + 1) > crest(k)]).toEqual([held, k, true]);
      // A gentle rise, not a plateau: the last third climbs a tenth of the height or more, and 16 px short
      // of the peak the crest stands 2% of the height lower (a rounded peak; the plateau was within 0.6%).
      expect(H - crest(third)).toBeGreaterThan(0.1 * H);
      expect(H - crest(Math.max(0, top - Math.round(16 / body.ds)))).toBeGreaterThan(0.02 * H);
      // The slip face at the wire stays: the wire is lower than the peak, not by more than a fifth.
      expect(crest(n - 1)).toBeLessThan(H);
      expect(crest(n - 1)).toBeGreaterThan(0.8 * H);
      // The crest jewels are seated on the new crest.
      for (let i = 0; i < held; i++) {
        if (!(t.f[i]! & JEWEL)) continue;
        const sink = t.y[i]! + t.r[i]! - (body.base - crestAt(body, t.x[i]!));
        expect(sink).toBeGreaterThan(0.2);
        expect(sink).toBeLessThan(1.01);
      }
    });
  }
});

// Touch-up (b): on PLATE a bay's readout (its figure and lab marks, at the bay's top) is never crossed by
// its beads or crest jewels, however wide it runs, when the costliest sit at the top of the scale.
group('the plate\'s readout', () => {
  test('a readout is as wide as its letters and its marks', () => {
    const r = { readout: '$31K HELD', readLabs: ['anthropic', 'openai'] };
    expect(readoutWidth(r)).toBeCloseTo(9 * READ_CHAR + 2 * 14, 6);
    expect(readoutWidth({ readout: '', readLabs: [] })).toBe(0);
    expect(readoutOf([], 116, { pan: 0, to: [] }).readout).toBe('');
  });
  for (const held of [20, 36, 600]) {
    for (const readW of [62, 76, 90]) {
      test(`${held} held, the costliest, a readout ${readW} px wide: nothing of the bay crosses it`, () => {
        const items = world(4000);
        // The bay holds the dearest: on the shared cost scale they sit at its top, by the readout.
        const dear = new Set([...items.keys()].sort((a, b) => (items[b]!.cost ?? -1) - (items[a]!.cost ?? -1)).slice(0, held));
        const { t, table } = lay(items, { committed: 1, band: items.map((_, i) => (dear.has(i) ? 0 : 1)), stack: 'q', arrange: 'plate', readW: [readW] });
        const bay = t.bays[0]!, y0 = table.readY[0]!, x0 = bay.x0 + 2, x1 = bay.x0 + 2 + readW;
        let beads = 0;
        for (const i of dear) {
          if (!(t.f[i]! & JEWEL)) continue;
          beads++;
          const crosses = t.x[i]! + t.r[i]! > x0 && t.x[i]! - t.r[i]! < x1 && t.y[i]! + t.r[i]! > y0 && t.y[i]! - t.r[i]! < y0 + READ_H;
          expect([i, crosses]).toEqual([i, false]);
        }
        expect(beads).toBeGreaterThan(0);
      });
    }
  }
});
