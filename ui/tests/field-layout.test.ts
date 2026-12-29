// Where every conversation rests. `layoutTable` is the one place a length is decided, so these ask its answer.
import { describe as group, expect, test } from 'bun:test';
import { BAR, BAY_TOP, BEADS, CREST_AIR, HORIZON_FILL, JEWEL_LIFT, NORMAL, PAD, WIDE, narrowRow, type Item, type Table, type TableInput } from '../lib/table';
import { DIAMOND, ERRORED, FIELD, HOLLOW, WEAVE, type Targets } from '../lib/field/store';
import { crestAt, extentAt } from '../lib/field/strata';
import { xOf } from '../lib/field/clock';
import { exactly, parseFilter } from '../lib/filter';
import { conv } from './fixtures';
import { Stage, forget } from './field-canvas';
import { DAY, HOUR, NOW, all, bursts, closer, dearest, floorOf, gap, holding, isJewel, isKept, isMerged, lay, noise, pan, pickable, range, reachOf, titled, withSwarms, world } from './field-kit';

/** `n` in two hours, and one three weeks before. */
const crowd = (n: number) => [...bursts(n - 1, 1, 2 * HOUR), { ...world(1)[0]!, id: 'before', at: NOW - 21 * DAY, ended: NOW - 20 * DAY }];
/** An import: 1,500 in two hours, and one two months before. */
const imported = () => { const items = world(1501, { every: 4000 }); items[1500]!.at = NOW - 60 * DAY; items[1500]!.ended = items[1500]!.at + HOUR; return items; };
const CORPORA: [string, () => Item[]][] = [
  ['five', () => world(5, { every: DAY / 2 })],
  ['a month of 521', () => world(521, { every: DAY / 18 })],
  ['1,200 even', () => world(NORMAL, { every: DAY / 30 })],
  ['1,200 in two tight bursts', () => bursts(NORMAL, 2, HOUR)],
  ['swarms among singles', () => withSwarms(world(300, { every: DAY / 8 }), 25, 7)],
  ['a swarm of 39', () => withSwarms(bursts(160, 1, 8 * HOUR), 1, 38)],
  ['swarms in a crowd', () => withSwarms(crowd(600), 9, 60)],
  ['none of it priced', () => world(900, { every: DAY / 10, unpriced: 1 })],
  ['1,500 at once', imported],
  ['6,000', () => world(6000, { every: DAY / 80, ws: (i) => `ws${i % 40}` })],
  ['20,000', () => world(20_000, { every: DAY / 36 })],
];
const ARRANGES = ['when', 'plate', 'ws', 'via', 'by'];
/** Every corpus in every arrangement: alone, under a bay and a draft, and under six bays in the narrowest table; and as a strip. */
const TABLES: { name: string; items: Item[]; table: Table; t: Targets; dense: boolean }[] = CORPORA.flatMap(([name, make]) => {
  const items = make(), n = items.length;
  const one = (label: string, sizes: number[], over: Partial<TableInput>) => {
    const { table, t } = holding(items, sizes, over);
    return { name: `${name}, ${over.arrange ?? 'when'}, ${label}`, items, table, t, dense: n - (over.drafting ? sizes.slice(0, -1) : sizes).reduce((s, k) => s + k, 0) > NORMAL };
  };
  return [
    ...ARRANGES.flatMap((arrange) => [
      one('nothing held', [], { arrange }),
      one('a bay and a draft', [Math.min(1, n >> 2), n >> 2], { arrange, drafting: true }),
      one('six bays at 900', [1, 0, n >> 4, n >> 3, n >> 5, n >> 2], { arrange, width: WIDE }),
    ]),
    one('a strip', [], { width: 390 }),
    one('a strip with a filter', [n >> 1], { width: 700 }),
  ];
});
/** What breaks a law, by table: none may. */
const broken = (law: (x: (typeof TABLES)[number]) => unknown[]) => TABLES.map((x) => [x.name, law(x).slice(0, 3)] as const).filter(([, found]) => found.length > 0);

group('every conversation', () => {
  test('has one place: what is kept in the pan\'s band, what is held in its own bay left of its wire, none on or under the floor, so none on a row', () => {
    expect(broken(({ items, table, t }) => {
      const { geo } = table, floor = floorOf(t), wrong: unknown[] = [];
      if (t.ids.length !== items.length || t.ids.some((id, i) => id !== items[i]!.id)) wrong.push('not the corpus, in its order');
      if (table.drawn !== items.length) wrong.push(`${table.drawn} drawn`);
      if (geo.wide && geo.listY < floor + geo.axisH) wrong.push('the list is on the stage');
      for (const i of all(t)) {
        const x = t.x[i]!, y = t.y[i]!, r = isMerged(t, i) ? 0 : t.r[i]!, bay = t.bays[t.bay[i]!], foot = floor + (geo.wide ? 1e-3 : 0.51), head = table.arrange === 'plate' ? t.fieldY - 14 : BAY_TOP - 1e-3;
        const inPan = x >= t.clock!.x0 - 4 && x <= t.clock!.x1 + 4 && y - r >= t.fieldY - 1.01 && y + r <= foot && t.a[i]! > 0 && (t.f[i]! & FIELD) !== 0;
        const inBay = geo.wide ? bay !== undefined && x - r >= bay.x0 - 1e-3 && x + r <= bay.x1 + 1e-3 && y - r >= head && y + r <= foot && t.a[i]! > 0 && !(t.f[i]! & FIELD) : t.a[i] === 0;
        if (!(isKept(t, i) ? inPan && t.bay[i] === -1 : inBay)) wrong.push([i, isKept(t, i) ? 'kept' : `held by ${t.bay[i]}`, x, y, r, t.a[i]]);
      }
      return wrong;
    })).toEqual([]);
  });

  test('is drawn apart from every other: no bead or jewel over another, no two squares on one place', () => {
    expect(broken(({ name, items, table, t, dense }) => {
      // No room to be apart: a thousand at one moment on a strip, 35 beads at one cost in a narrow bay on the plate.
      if (/bursts|at once|crowd/.test(name) && !table.geo.wide) return [];
      const alike = table.arrange === 'plate' && items.every((c) => c.cost === null);
      const drawn = all(t).filter((i) => !isMerged(t, i) && t.a[i]! > 0), kept = drawn.filter((i) => isKept(t, i));
      const beads = [...t.bays.map((b, m) => (alike && b.mode === 'beads' ? [] : drawn.filter((i) => t.bay[i] === m))), ...(table.geo.wide && table.arrange !== 'plate' && (!dense || table.arrange === 'when') || t.horizon ? [kept] : [])];
      const spots = new Set(kept.map((i) => `${t.x[i]},${t.y[i]}`)).size;
      return [...beads.flatMap((these) => closer(t, these, -1e-3)), ...(table.arrange !== 'plate' && spots !== kept.length ? [`${kept.length} on ${spots} places`] : [])];
    })).toEqual([]);
  });

  test('that is not drawn alone lies in its own lab\'s layer, where no pointer finds it; every other is found', () => {
    expect(broken(({ items, table, t }) => {
      const found = pickable(t), body = [pan(t), ...t.bays.map((_, m) => t.strata.find((s) => s.bay === m)!)];
      return all(t).filter((i) => {
        if (table.arrange === 'plate' && !isKept(t, i) && items[i]!.cost === null) return false; // As above.
        if (!isMerged(t, i)) return found.has(i) !== t.a[i]! > 0;
        const s = body[t.bay[i]! + 1]!, l = Array.from(s.ore).indexOf(t.c[i]!), pos = s.side === 0 ? t.x[i]! : t.y[i]!, up = s.base - (s.side === 0 ? t.y[i]! : t.x[i]!);
        return found.has(i) || l < 0 || up < extentAt(s, l - 1, pos) - 0.6 || up > extentAt(s, l, pos) + 0.6;
      });
    })).toEqual([]);
  });

  test('looks what it is: bigger for more tokens, a diamond for a sub-agent, hollow when unpriced, marked when a call failed, in its lab\'s ore', () => {
    expect(broken(({ items, t }) => all(t).filter((i) => {
      const c = items[i]!, f = t.f[i]!;
      return Boolean(f & DIAMOND) !== (c.kin === 'subagent') || Boolean(f & HOLLOW) !== (c.cost === null) || Boolean(f & ERRORED) !== c.errors > 0 || t.c[i] !== ['ore.clay', 'ore.jade', 'ore.lapis'].indexOf(c.ore);
    }))).toEqual([]);
    const items = world(400), { t } = lay(items), byTokens = all(t).sort((a, b) => items[a]!.tokens - items[b]!.tokens).map((i) => 2 * t.r[i]!);
    expect(byTokens).toEqual([...byTokens].sort((a, b) => a - b));
    expect([...new Set(byTokens)]).toEqual([...BEADS]);
  });

  test('rests where the same sift always puts it, whatever was laid before', () => {
    for (const [name, make] of CORPORA) {
      if (name === '20,000') continue; // As the 6,000, for four times as long.
      const items = make(), n = items.length, places = (t: Targets) => [t.x, t.y, t.r, t.a, t.f].map((a) => Bun.hash(a.buffer));
      for (const arrange of ARRANGES) {
        // The ends are kept, so the clock is the same and only what is held between them differs.
        const over = (k: number): Partial<TableInput> => ({ arrange, committed: 1, stack: 'q', band: items.map((_, i) => (i > 0 && i < n - 1 && i % 3 === k ? 0 : 1)) });
        const fresh = [1, 2].map((k) => places(lay(items.map((c) => ({ ...c })), over(k)).t));
        expect([arrange, ...[1, 2, 1].map((k) => places(lay(items, over(k)).t))]).toEqual([arrange, fresh[0]!, fresh[1]!, fresh[0]!]);
      }
    }
  });
});

group('the table', () => {
  test('fills the window at every width and stack: hopper, a bay a filter, the slot, then the pan; and a draft gets a bay', () => {
    const items = world(50);
    for (const width of [900, 1280, 1440, 2560]) for (const filters of [0, 1, 3, 7]) for (const drafting of [false, true]) {
      const { geo, filterX } = holding(items, range(0, filters + (drafting ? 1 : 0)).map(() => 2), { width, drafting }).table;
      expect(filterX).toEqual(range(0, filters + 1).map((m) => geo.hopper + m * geo.unit));
      expect(geo.panX).toBe(geo.hopper + filters * geo.unit + geo.slotW);
      expect(geo.slotW === geo.unit).toBe(drafting);
      expect(geo.panX + geo.panW).toBe(width);
    }
  });

  test('nothing sifted, typed or arranged moves the list; what is typed leaves the strata as they stand', () => {
    const items = world(800, { every: DAY / 5 }), quarter = 200;
    const lists = new Set<number>();
    for (const arrange of ARRANGES) {
      const rest = holding(items, [quarter], { arrange }), typed = holding(items, [quarter, 150], { arrange, drafting: true });
      lists.add(rest.table.geo.listY).add(typed.table.geo.listY).add(lay(items.slice(0, 3), { arrange }).table.geo.listY);
      const strata = (x: { table: Table }) => x.table.bins.map(({ token, total }) => [token, total]).filter(([token]) => token !== '+new');
      expect([arrange, strata(typed)]).toEqual([arrange, strata(rest)]);
      const kept = (x: { table: Table }) => x.table.bins.reduce((s, b) => s + b.kept, 0);
      expect([arrange, kept(rest), kept(typed)]).toEqual([arrange, 600, 450]);
    }
    expect(lists.size).toBe(1);
  });

  test('a filter\'s screen stands at its bay\'s wire in the weave of what it tests, finer the less it lets through, and is the same one turned over', () => {
    const items = world(400), specs = ['in:ws1', '-sqlite', '$>5', '7d'].map(parseFilter);
    const { t } = holding(items, [100, 200, 90, 5], { drafting: true, specs, stack: 'in:ws1|-sqlite|$>5', draft: '7d' });
    expect(t.screens.map((s) => [s.key, s.weave, s.negate, s.draft, s.empty])).toEqual([
      ['in:ws1', WEAVE.facet, false, false, false], ['sqlite', WEAVE.words, true, false, false], ['$>5', WEAVE.plate, false, false, false], [' slot', WEAVE.time, false, true, false],
    ]);
    t.screens.forEach((s, m) => expect(s.x).toBe(t.bays[m]!.x1 + 2));
    // 300 of 400 pass, then 100 of 300, then 10 of 100.
    expect(t.screens.slice(0, 3).map((s) => s.spacing)).toEqual([12, 6, 3]);
    expect(lay(items).t.screens.map((s) => s.empty)).toEqual([true]);
  });

  test('an open conversation folds the field to a spine: what is kept, in order, the open one marked', () => {
    const items = world(120), { t, table } = holding(items, [40], { openId: 'w45' }), kept = all(t).filter((i) => isKept(t, i));
    expect(table.geo.fieldH).toBe(0);
    expect(new Set(kept.map((i) => t.x[i])).size).toBe(1);
    kept.slice(1).forEach((i, k) => expect(t.y[i]!).toBeGreaterThan(t.y[kept[k]!]!));
    expect(kept.filter((i) => t.r[i]! > 1)).toEqual([45]);
    expect(t.y[kept[79]!]! + 3).toBeLessThan(900 - BAR);
  });
});

group('by when', () => {
  test('beads to 1,200 kept, a horizon past that, wide or narrow; what a filter holds does not count, nor what is typed, but a span being dragged does', () => {
    const items = world(1700, { every: DAY / 30 });
    const dense = (sizes: number[], over: Partial<TableInput> = {}) => holding(items, sizes, over).t.horizon;
    expect([dense([500]), dense([499]), dense([500], { width: 700 }), dense([499], { width: 700 })]).toEqual([false, true, false, true]);
    expect([dense([], { openId: 'w9' }), dense([900], { drafting: true, draft: 'auth' }), dense([400], { drafting: true, draft: 'auth' })]).toEqual([false, false, true]);
    expect([dense([900], { drafting: true, draft: 'on:2026-10-04..2026-10-19' }), dense([900], { drafting: true, draft: 'auth', arrange: 'plate' })]).toEqual([true, false]);
  });

  test('Return changes nothing in the pan but its place: what is typed is drawn as it will stand', () => {
    const items = world(1700, { every: DAY / 30 }), draft = 'auth';
    const typed = holding(items, [900], { drafting: true, draft }).t, stood = holding(items, [900], { stack: draft }).t;
    const kept = all(typed).filter((i) => isKept(typed, i));
    expect([typed.beads, stood.beads, kept.length]).toEqual([true, true, 800]);
    expect(kept.filter((i) => Math.abs(typed.r[i]! - stood.r[i]!) > 0.75)).toEqual([]);
  });

  test('across is time: a bead at its minute or slid aside a little by its neighbours, a merged grain in its own column', () => {
    expect(broken(({ name, items, table, t, dense }) => {
      if (table.arrange !== 'when' || !/five|month|even|6,000|20,000/.test(name)) return [];
      const off = all(t).filter((i) => isKept(t, i)).map((i) => Math.abs(t.x[i]! - xOf(t.clock!, items[i]!.at))).sort((a, b) => a - b);
      return off[Math.floor(off.length * 0.95)]! > (dense ? t.pitch : 40) || off[off.length - 1]! > 100 ? [off[off.length - 1]] : [];
    })).toEqual([]);
  });

  test('a mound keeps its beads clear of each other and of the band\'s top, shrinks them only when it must, and is a mound, not a column', () => {
    const size = (t: Targets) => Math.max(...all(t).map((i) => t.r[i]!)) * 2;
    for (const items of [world(521, { every: DAY / 18 }), crowd(500), crowd(NORMAL), withSwarms(bursts(160, 1, 8 * HOUR), 1, 38)]) {
      const { t } = lay(items), top = Math.min(...all(t).map((i) => t.y[i]! - reachOf(t, i)));
      expect(closer(t, all(t), 0.01)).toEqual([]);
      expect(top).toBeGreaterThanOrEqual(t.fieldY + CREST_AIR - 0.01);
      expect(size(t)).toBeGreaterThanOrEqual(BEADS[3] / 2);
    }
    expect([size(lay(world(521, { every: DAY / 18 })).t), size(lay(crowd(NORMAL)).t) < BEADS[3]]).toEqual([BEADS[3], true]);
    const { t } = lay(crowd(31)), one = range(0, 30);
    const wide = Math.max(...one.map((i) => t.x[i]!)) - Math.min(...one.map((i) => t.x[i]!)), tall = floorOf(t) - Math.min(...one.map((i) => t.y[i]!));
    expect(wide).toBeGreaterThan(1.1 * tall);
  });

  test('the commonest lab lies lowest, in the mounds as in the layers', () => {
    const { t } = lay(world(1000, { every: 6 * HOUR / 1000 }));
    const height = [0, 1, 2].map((ore) => { const of = all(t).filter((i) => t.c[i] === ore); return of.reduce((s, i) => s + floorOf(t) - t.y[i]!, 0) / of.length; });
    expect(height).toEqual([...height].sort((a, b) => a - b));
    expect(Array.from(pan(lay(world(3000, { every: DAY / 60 })).t).ore)).toEqual([0, 1, 2]);
  });

  test('a swarm is one lump: the parent at its foot, every sub-agent against another of it, near its time, air round it; threaded from the parent in the order they began', () => {
    const items = withSwarms(world(300, { every: DAY / 8 }), 25, 7), { t } = lay(items), at = new Map(items.map((c, i) => [c.id, i]));
    for (const s of range(0, 25)) {
      const lump = [`swarm${s}`, ...range(0, 7).map((k) => `swarm${s}.${k}`)].map((id) => at.get(id)!), root = lump[0]!;
      const thread = t.strandOf[root]!;
      expect(Array.from(t.strand.slice(t.strandStart[thread]!, t.strandStart[thread + 1]!))).toEqual(lump);
      expect(Math.max(...lump.map((i) => t.y[i]! + t.r[i]!))).toBeLessThanOrEqual(t.y[root]! + t.r[root]! + 1);
      for (const i of lump) expect([s, Math.min(...lump.filter((o) => o !== i).map((o) => gap(t, i, o))) < 4.7]).toEqual([s, true]);
      expect(Math.abs(t.x[root]! - xOf(t.clock!, items[root]!.at))).toBeLessThan(120);
      const others = all(t).filter((i) => !lump.includes(i));
      expect([s, Math.min(...lump.flatMap((i) => others.map((o) => gap(t, i, o)))) > 1.5]).toEqual([s, true]);
    }
    expect(t.strandOf[items.findIndex((c) => c.id.startsWith('w'))]).toBe(-1);
  });

  test('the horizon stacks its labs without crossing, to its share of the band, and stands as high at now as in the middle of a steady rate', () => {
    for (const [n, every, width] of [[1500, DAY / 20, 1440], [6000, DAY / 40, 1440], [20_000, DAY / 36, 1440], [5000, DAY / 100, 700]] as const) {
      const { t } = lay(world(n, { every }), { width }), s = pan(t), crest = (k: number) => s.tops[(s.layers - 1) * s.n + k]!;
      for (const l of range(1, s.layers)) for (const k of range(0, s.n)) if (s.tops[l * s.n + k]! < s.tops[(l - 1) * s.n + k]! - 1e-4) throw new Error(`layer ${l} under the one below it at ${k}`);
      const peak = Math.max(...range(0, s.n).map(crest));
      expect(peak).toBeLessThanOrEqual(t.fieldH * HORIZON_FILL + 1e-3);
      expect(peak).toBeGreaterThan(t.fieldH * HORIZON_FILL * 0.8);
      const xs = all(t).filter((i) => isMerged(t, i)).map((i) => t.x[i]!).sort((a, b) => a - b), oldest = xs[0]!, newest = xs[xs.length - 1]!, middle = crestAt(s, (oldest + newest) / 2);
      if (n >= 6000) for (const d of [0, 3, 12]) expect([n, d, crestAt(s, newest - d) / middle > 0.94, crestAt(s, oldest + d) / middle > 0.94]).toEqual([n, d, true, true]);
    }
  });

  test('by Night the dearest of the kept glow, some three in a hundred and never over two hundred', () => {
    for (const items of [world(521, { every: DAY / 18 }), world(6000, { every: DAY / 80 })]) for (const arrange of ['when', 'plate', 'ws']) {
      const { t } = holding(items, [100], { arrange }), glow = Array.from(t.glow);
      const kept = all(t).filter((i) => isKept(t, i));
      expect([arrange, glow.length > 5, glow.length <= Math.min(200, 0.03 * kept.length + 1)]).toEqual([arrange, true, true]);
      expect(new Set(glow)).toEqual(dearest(items, kept, glow.length));
    }
  });

  test('over it float the dearest, 60 to 120 of them by how many are kept, the unpriced only when the priced run out, just clear of the ridge at their time', () => {
    const sparse = world(2000, { every: DAY / 100, unpriced: 1 });
    sparse[5]!.cost = 3; sparse[900]!.cost = 40;
    const cases: [Item[], number, number][] = [[world(1201, { every: DAY / 100 }), 60, 1440], [world(15_000, { every: DAY / 40 }), 90, 1440], [world(30_000, { every: DAY / 100 }), 120, 1440], [sparse, 60, 1440], [imported(), 60, 1440], [world(5000, { every: DAY / 100 }), 60, 700]];
    for (const [items, count, width] of cases) {
      const { t } = lay(items, { width }), s = pan(t), jewels = all(t).filter((i) => isJewel(t, i));
      expect(new Set(jewels)).toEqual(dearest(items, all(t), count));
      const air = jewels.map((i) => s.base - crestAt(s, t.x[i]!) - t.y[i]! - t.r[i]!).sort((a, b) => a - b);
      expect(air[0]!).toBeGreaterThanOrEqual(-0.01);
      if (items.length !== 1501) expect(air[Math.floor(0.8 * count)]!).toBeLessThan(2 * JEWEL_LIFT); // An import's have no room beside each other.
      expect(jewels.filter((i) => Math.abs(t.x[i]! - xOf(t.clock!, items[i]!.at)) > 12.5)).toEqual([]);
    }
  });
});

group('the plate', () => {
  /** One conversation at each power of ten of a dollar, among others. */
  const priced = () => world(300, { every: DAY / 4 }).map((c, i) => (i % 40 === 3 ? { ...c, cost: 10 ** (((i - 3) / 40) % 5 - 2) } : c));
  test('up is cost, each decade as tall, on the line that says so; across is when it began; the unpriced stand under the scale at the –; and no sift moves the scale', () => {
    const items = priced(), whole = lay(items, { arrange: 'plate' }), sifted = holding(items, [100], { arrange: 'plate' });
    for (const { table, t } of [whole, sifted]) {
      const line = new Map(table.decades.map((d) => [d.label, d.y]));
      expect([...line.keys()]).toEqual(['$.01', '$.1', '$1', '$10', '$100', '$1k', '–']);
      const kept = all(t).filter((i) => isKept(t, i));
      for (const i of kept) expect(t.x[i]!).toBeCloseTo(xOf(t.clock!, items[i]!.at), 3);
      for (const i of kept.filter((i) => i % 40 === 3)) expect(Math.abs(t.y[i]! - line.get(['$.01', '$.1', '$1', '$10', '$100'][((i - 3) / 40) % 5]!)!)).toBeLessThanOrEqual(0.51);
      for (const i of kept.filter((i) => items[i]!.cost === null)) expect(Math.abs(t.y[i]! - line.get('–')!)).toBeLessThanOrEqual(0.51);
      const byCost = kept.filter((i) => items[i]!.cost !== null).sort((a, b) => items[a]!.cost! - items[b]!.cost!).map((i) => t.y[i]!);
      expect(byCost).toEqual([...byCost].sort((a, b) => b - a));
    }
    expect(sifted.table.decades).toEqual(whole.table.decades);
    expect(whole.table.decades.map((d) => d.token)).toEqual(['$>0.01', '$>0.1', '$>1', '$>10', '$>100', '$>1000', '']);
    expect(lay(items).table.decades).toEqual([]);
  });

  // The floor is a wall: a jewel laid under it bounces there, and the field draws at 60 frames a second for good.
  test('a bay of unpriced conversations stands on the floor, its jewels apart, so the field comes to rest', () => {
    const items = world(900, { every: DAY / 10, unpriced: 1 }), bay = (held: number, arrange: string) => holding(items, [held], { arrange }).t;
    for (const held of [36, 60, 200]) {
      const t = bay(held, 'plate'), drawn = all(t).filter((i) => !isMerged(t, i));
      expect([held, drawn.filter((i) => t.y[i]! + t.r[i]! > floorOf(t) + 1e-3), closer(t, drawn.filter((i) => !isKept(t, i)), -1e-3)]).toEqual([held, [], []]);
      forget();
      const s = new Stage();
      for (const arrange of ['when', 'plate']) { s.show(bay(held, arrange)); s.rest(); } // It raises when the field still draws after 4 s.
    }
  });

  test('a trail runs to when it ended; one that was resumed leaves a short tail, not a line across the plate', () => {
    const items = world(60, { every: DAY / 2, unpriced: 0 }).map((c, i) => ({ ...c, ended: c.at + (i === 9 ? 3 * DAY : i % 2 ? 6 * HOUR : 0) }));
    const { t } = lay(items, { arrange: 'plate' });
    for (const i of all(t)) {
      if (i === 9) expect(t.trail[i]! - t.x[i]!).toBeCloseTo(24, 3);
      else if (i % 2) expect(t.trail[i]!).toBeCloseTo(Math.min(t.clock!.x1, xOf(t.clock!, items[i]!.ended)), 3);
      else expect(t.trail[i]).toBe(0);
    }
  });
});

group('by where, via and lab', () => {
  test('each kept conversation stands in its own compartment, the biggest first and what is not named under other, last; each says how many', () => {
    const items = world(2000, { every: DAY / 20, ws: (i) => `ws${Math.floor(30 * noise(i) ** 2)}` });
    for (const [arrange, of] of [['ws', (c: Item) => c.name], ['via', (c: Item) => c.harness], ['by', (c: Item) => c.vendor]] as const) for (const held of [0, 1200]) {
      const { table, t } = holding(items, [held], { arrange, width: 2560 }), boxes = table.bins.filter((b) => b.token !== '+new'), named = new Set(boxes.map((b) => b.token));
      const kept = all(t).filter((i) => isKept(t, i)), home = (i: number) => { const token = exactly(arrange, of(items[i]!)); return named.has(token) ? token : ''; };
      const count = new Map<string, number>();
      for (const i of kept) {
        count.set(home(i), (count.get(home(i)) ?? 0) + 1);
        const b = boxes.find((b) => t.x[i]! > b.x && t.x[i]! < b.x + b.w);
        if (b?.token !== home(i)) throw new Error(`${items[i]!.id} is in ${b?.token ?? 'none'}, not ${home(i)}`);
      }
      expect(boxes.map((b) => [b.token, b.kept])).toEqual(boxes.map((b) => [b.token, count.get(b.token)!]));
      expect(count.size).toBe(boxes.length);
      if (arrange !== 'ws') expect(boxes.filter((b) => b.mark === '')).toEqual([]);
      const sizes = boxes.filter((b) => b.token !== '').map((b) => b.total);
      expect(sizes).toEqual([...sizes].sort((a, b) => b - a));
      expect(boxes.findIndex((b) => b.token === '')).toBe(arrange === 'ws' ? boxes.length - 1 : -1);
    }
  });

  test('room for a new compartment is kept, right of the last and in the field, only while a filter holds what the pan has none of', () => {
    for (const [n, width] of [[1000, 1440], [3000, 1440], [1000, 900], [3000, 900]] as const) {
      const items = world(n, { ws: (i) => (i < 60 ? `fresh${i % 3}` : `ws${i % 16}`) }), { table, t } = holding(items, [60], { arrange: 'ws', width });
      const last = table.bins.filter((b) => b.token !== '+new').at(-1)!, fresh = table.bins.find((b) => b.token === '+new')!;
      expect(fresh.x).toBeGreaterThanOrEqual(last.x + last.w + 18 - 1e-3);
      expect(fresh.x + fresh.w).toBeLessThanOrEqual(width - PAD + 1e-3);
      expect([fresh.label, fresh.total, t.freshX]).toEqual(['+new', 60, fresh.x]);
      const none = holding(world(n, { ws: (i) => `ws${i % 16}` }), [60], { arrange: 'ws', width });
      expect([none.t.freshW, none.table.bins.some((b) => b.token === '+new')]).toEqual([0, false]);
    }
  });
});

test('a row of the narrow window\'s list is taller by a line for a title that wraps, and for facts that do', () => {
  const height = (title: string, tags: string[] = []) => narrowRow(conv({ ...titled(title), tags }), 390, false, NOW, 'UTC'), short = height('Tidy the shed');
  expect(height('Tidy the shed, then the garden, then the path down to the river')).toBeCloseTo(short + 17 * 1.3, 1);
  expect(height('Tidy the shed', ['one-long-tag', 'another-long-tag', 'a-third-long-tag'])).toBeGreaterThan(short + 10);
  // Siftd's own tag is words among the facts, not a box: it wraps to one more line of them at most.
  expect([0, 22].map((n) => n + short)).toContain(height('Tidy the shed', ['siftd:derivative']));
});
