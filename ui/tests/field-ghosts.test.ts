// A bay's ghosts: with the hand on a bay, where its catch would go were its filter lifted.
import { afterAll, beforeEach, describe as group, expect, test } from 'bun:test';
import { BAY_TOP, NOTE_LINE, PAD, PLATE_LINE, layoutTable } from '../lib/table';
import { targetsFor, type Targets } from '../lib/field/store';
import { crestAt, skyAt } from '../lib/field/strata';
import { xOf } from '../lib/field/clock';
import { GHOSTS, ghostCounts, ghostsOf, readoutBox } from '../lib/field/ghosts';
import { seedCorpus, sifted } from '../lib/corpus';
import { exactly } from '../lib/filter';
import { conv } from './fixtures';
import { Stage, forget, shownAtPoint, type Mark } from './field-canvas';
import { DAY, HOUR, NOW, all, boxOf, floorOf, input, isJewel, isKept, isMerged, itemOf, lay, meet, noise, pan, range, sieve, world, type Box } from './field-kit';

beforeEach(forget);

/** The page at rest on an answer with the hand on a bay, and what is drawn of its ghosts. */
function hover(t: Targets, bay: number, o: ConstructorParameters<typeof Stage>[0] = {}) {
  const s = new Stage({ reduced: true, ...o });
  s.show(t); s.rest();
  s.show(null, { bay }); s.rest();
  const marks = s.fly.marks, text = marks.filter((m) => m.how === 'text');
  return { s, g: ghostsOf(t, bay), arcs: marks.filter((m) => m.shape === 'curve' && m.how === 'stroke' && m.dash.length > 0), rings: marks.filter((m) => m.shape === 'circle' && m.how === 'stroke'), text, says: text.map((m) => m.text) };
}
/** A bay holding every `k`th conversation, or the newest and the oldest few, over what is left. */
const lifted = (n: number, held: (i: number) => boolean, over: Parameters<typeof lay>[1] = {}, o: Parameters<typeof world>[1] = {}) => {
  const items = world(n, { every: DAY / 25, ...o }), band = items.map((_, i) => (held(i) ? 0 : 1));
  return { items, band, ...lay(items, { committed: 1, band, route: items.map(() => 1), stack: 'q', ...over }) };
};
/** Three bays, the first of whose catch goes on to each of the others and to the pan. */
const three = (arrange = 'when', n = 3000, drops?: number[]) => {
  const items = world(n, { every: DAY / 25 }), band = items.map((_, i) => (i % 5 === 0 ? 0 : i < 400 && i % 5 === 1 ? 1 : i < 1000 && i % 5 === 2 ? 2 : 3));
  return lay(items, { committed: 3, band, route: items.map((_, i) => (i % 5 === 0 ? [1, 2, 3, 3][(i / 5) % 4]! : 3)), stack: 'a|b|c', arrange, drops }).t;
};
const number = (s: string) => Number(s.replace(/[^\d]/g, ''));

group('the ghosts go where the catch would', () => {
  const LABS = ['anthropic', 'openai', 'google'], WS = ['alpha', 'beta', 'gamma', 'delta'];
  const seed = (n: number) => {
    const list = range(0, n).map((i) => conv({ id: `g${i}`, vendor: LABS[i % 3]!, name: i < 20 && i % 3 === 1 ? 'fresh' : WS[Math.floor(i / 3) % 4]!, harness: Math.floor(i / 7) % 3 ? 'claude_code' : 'codex_cli', at: NOW - i * 3 * HOUR, tokens: 1000 + i * 37, cost: i % 7 === 0 ? null : 0.5 + noise(i) * 90 }));
    seedCorpus(list);
    return list;
  };
  afterAll(() => seedCorpus(null));

  test('each to the bay, the compartment or the side of the clock it is in once the filter is lifted; the counts drawn are what the key that removes it says and come to all the bay holds', async () => {
    seed(400);
    let bays = 0;
    for (const [stack, draft] of [['by:anthropic|in:alpha|via:codex', ''], ['by:anthropic|-in:alpha|via:claude', ''], ['-by:openai|in:gamma', 'via:codex'], ['7d|by:anthropic', ''], ['', 'in:beta']] as const) {
      const tokens = [...(stack === '' ? [] : stack.split('|')), ...(draft === '' ? [] : [draft])], here = await sifted(stack, draft, NOW, 'UTC');
      for (const arrange of ['when', 'plate', 'ws', 'via', 'by']) for (const [m, token] of tokens.entries()) {
        forget();
        const now = await sieve({ stack, draft, arrange }), t = targetsFor(now.fieldSeq)!;
        const left = tokens.filter((_, k) => k !== m), then = await sifted(left.slice(0, left.length - (draft !== '' && token !== draft ? 1 : 0)).join('|'), token === draft ? '' : draft, NOW, 'UTC');
        const { bins } = layoutTable(input(then.all.map(itemOf), { arrange, committed: left.length, band: then.band })), key = { ws: 'name', via: 'harness', by: 'vendor' }[arrange as 'ws'] as 'name' | undefined;
        const { g, says } = hover(t, m), where = [stack, draft, arrange, token];
        const mine = range(0, 400).filter((i) => here.band[i] === m), goes = (i: number) => (then.band[i] === left.length ? -1 : then.band[i]! + (then.band[i]! >= m ? 1 : 0));
        expect([...where, mine.length > 0, mine.filter((i) => goes(i) === -1).length, ...range(m + 1, tokens.length).map((k) => mine.filter((i) => goes(i) === k).length)]).toEqual([...where, true, g.pan, ...range(m + 1, tokens.length).map((k) => g.bays.get(k) ?? 0)]);
        for (let q = 0; q < g.n; q++) {
          const i = g.i[q]!, to = goes(i), x = g.bx[q]!, at = here.all[i]!.at;
          if (g.to[q] !== to) throw new Error(`${where.join(' ')}: ${i} is drawn to ${g.to[q]}, and would go to ${to}`);
          if (to >= 0) { const b = t.bays[to]!; expect(x >= b.x0 - 1 && x <= b.x1 + 1).toBe(true); continue; }
          const spot = key ? now.bins.find((b) => x >= b.x && x <= b.x + b.w)?.token ?? 'none' : at < t.clock!.t0 ? 'earlier' : at > t.clock!.t1 ? 'later' : 'in';
          if (key) { const own = exactly(arrange as 'ws', here.all[i]![key]); expect([...where, `${i}`, spot]).toEqual([...where, `${i}`, now.bins.some((b) => b.token === own) ? own : '+new']); expect(bins.some((b) => b.token === own)).toBe(true); } else expect([...where, `${i}`, x < t.clock!.x0 ? 'earlier' : x > t.clock!.x1 ? 'later' : 'in']).toEqual([...where, `${i}`, spot]);
        }
        const button = [...now.filters[m]!.liftNote.matchAll(/(\d+) more|holds back (\d+)/g)].map((x) => Number(x[1] ?? x[2]));
        expect([...where, ...ghostCounts(g).map((c) => c.n)]).toEqual([...where, ...button]);
        // Drawn: one count a bay downstream and one for the pan, or one a compartment; what falls past the clock says so.
        const onBays = [...g.bays.values()], rest = says.map(number).sort((a, b) => a - b);
        for (const n of onBays) expect(rest.splice(rest.indexOf(n), 1)).toEqual([n]);
        if (key) expect([...where, rest.reduce((a, b) => a + b, 0)]).toEqual([...where, g.pan]);
        else if (g.pan > 0) { expect([...where, rest.includes(g.pan)]).toEqual([...where, true]); expect(rest.length).toBeLessThanOrEqual(3); }
        const out = (side: (at: number) => boolean) => mine.filter((i) => goes(i) === -1 && !key && side(here.all[i]!.at)).length;
        for (const [word, n] of [['EARLIER', out((at) => at < t.clock!.t0)], ['LATER', out((at) => at > t.clock!.t1)]] as const) expect([...where, says.filter((x) => x.endsWith(word))]).toEqual([...where, n === 0 ? [] : [`${n} ${word}`]]);
        bays++;
      }
    }
    expect(bays).toBe(60);
  });

  test('two hundred of them at most, every place its share and at least one, the heaviest first and the unpriced among them', () => {
    const items = world(4000, { every: DAY / 40 }), held = range(0, 4000).filter((i) => i % 4 === 0), route = items.map(() => 3);
    held.forEach((i, k) => { route[i] = k < 2 ? 1 : k < 62 ? 2 : 3; });
    const t = lay(items, { committed: 3, band: items.map((_, i) => i % 4), route, stack: 'a|b|c' }).t, g = ghostsOf(t, 0), to = (m: number) => Array.from(g.to).filter((x) => x === m).length;
    expect([g.n, to(1), Math.abs(to(2) - 12) <= 1]).toEqual([GHOSTS, 1, true]);
    const drawn = new Set(g.i), pan = held.filter((i) => route[i] === 3), priced = pan.filter((i) => items[i]!.cost !== null), least = Math.min(...priced.filter((i) => drawn.has(i)).map((i) => items[i]!.cost!));
    expect(priced.filter((i) => !drawn.has(i) && items[i]!.cost! > least)).toEqual([]);
    expect(Math.abs(pan.filter((i) => items[i]!.cost === null && drawn.has(i)).length - (to(-1) * (pan.length - priced.length)) / pan.length)).toBeLessThan(2);
    // A dozen compartments that would take one or two each beside one that would take nine hundred.
    const { t: rows } = lifted(4000, (i) => i % 4 === 0, { arrange: 'ws' }, { ws: (i) => (i % 40 < 2 && i < 2400 ? `one${Math.floor(i / 40)}` : 'all') }), many = ghostsOf(rows, 0), boxes = (these: Iterable<number>) => new Set([...these].map((i) => rows.facet[i]));
    expect([many.n, boxes(many.i).size]).toEqual([GHOSTS, boxes(all(rows).filter((i) => !isKept(rows, i))).size]);
    expect(boxes(many.i).size).toBeGreaterThan(8);
    const few = lifted(500, (i) => i < 12).t;
    expect([ghostsOf(few, 0).n, hover(lifted(500, () => false).t, 0).says]).toEqual([12, []]);
  });
});

group('where a ghost lands', () => {
  test('by when, at its minute on top of what lies there; on the plate at its minute and its cost; past the clock in the gutter on its own side, the nearer in time the nearer', () => {
    for (const n of [900, 3000]) for (const arrange of ['when', 'plate']) {
      const { t, items } = lifted(n, (i) => i % 5 === 0 || i < 100 || i >= n - 100, { arrange }), { g } = hover(t, 0), c = t.clock!;
      const past: Record<string, [number, number][]> = { early: [], late: [] };
      let landed = 0;
      for (let q = 0; q < g.n; q++) {
        const i = g.i[q]!, at = items[i]!.at, x = g.bx[q]!, y = g.by[q]!, r = g.br[q]!, says = [n, arrange, i];
        if (at < c.t0 || at > c.t1) { past[at < c.t0 ? 'early' : 'late']!.push([at < c.t0 ? c.t0 - at : at - c.t1, at < c.t0 ? c.x0 - x : x - c.x1]); expect([...says, y + r <= floorOf(t) + 0.01]).toEqual([...says, true]); continue; }
        landed++;
        expect([...says, Math.abs(x - xOf(c, at)) < 0.01]).toEqual([...says, true]);
        if (arrange === 'plate') { const p = t.plate!; expect(y).toBeCloseTo(items[i]!.cost === null ? p.gutter : p.bottom - ((Math.log10(Math.max(0.01, items[i]!.cost!)) - p.lo) / (p.hi - p.lo)) * (p.bottom - p.top), 1); continue; }
        // On the ridge of a horizon (its peak may stand between two samples), or on a jewel that floats over it there; on the topmost bead of a mound.
        const beads = (reach: number) => all(t).filter((k) => isKept(t, k) && !isMerged(t, k) && Math.abs(t.x[k]! - x) < t.r[k]! + reach).map((k) => t.y[k]! - t.r[k]!), ground = (at: number) => t.horizon ? floorOf(t) - crestAt(pan(t), at) : floorOf(t);
        const low = t.horizon ? Math.max(ground(x - r), ground(x), ground(x + r)) : Math.min(ground(x), ...beads(-1)), high = Math.min(ground(x - r), ...range(Math.floor(x - r), Math.ceil(x + r) + 1).map(ground), ground(x + r), ...beads(1));
        expect([...says, y + r <= low + 2.1, y + r >= high - 2]).toEqual([...says, true, true]);
      }
      expect(landed).toBeGreaterThan(10);
      for (const side of Object.values(past)) {
        expect(side.length).toBeGreaterThan(10);
        side.sort((a, b) => a[0] - b[0]);
        side.forEach(([, off], k) => expect([off > 2, off < PAD, k === 0 || off >= side[k - 1]![1] - 1e-3]).toEqual([true, true, true]));
      }
    }
  });

  test('in a compartment, in the next free places of its pile: on no grain that is kept and on no other ghost, under the field\'s top', () => {
    for (const [n, width] of [[1000, 1440], [3000, 1440], [1000, 900]] as const) for (const arrange of ['ws', 'via', 'by']) {
      const { t } = lifted(n, (i) => i % 7 === 0 || i % 18 === 0, { arrange, width }, { ws: (i) => (i % 18 === 0 ? `fresh${i % 3}` : `ws${i % 16}`) }), { g, rings } = hover(t, 0);
      const kept = all(t).filter((i) => isKept(t, i)), says = [n, width, arrange], spots = rings.map((m) => `${m.x.toFixed(1)},${m.y.toFixed(1)}`);
      expect([...says, new Set(spots).size]).toEqual([...says, rings.length]);
      expect(rings.length).toBeGreaterThan(10);
      // The one on a pile that is full sits against its top.
      expect([...says, rings.filter((m) => kept.some((i) => Math.hypot(m.x - t.x[i]!, m.y - t.y[i]!) < m.r + t.r[i]! - 1.1)).length]).toEqual([...says, 0]);
      expect([...says, rings.filter((m) => m.y - m.r < t.fieldY || m.y + m.r > floorOf(t) + 0.01).length]).toEqual([...says, 0]);
      expect(g.pan).toBe(all(t).filter((i) => !isKept(t, i)).length);
    }
  });

  test('in a bay downstream, spread along its crest and clear of its readout', () => {
    for (const arrange of ['when', 'plate']) {
      const t = three(arrange), { g } = hover(t, 0);
      for (const m of [1, 2]) {
        const mine = range(0, g.n).filter((q) => g.to[q] === m && g.own[q]), box = readoutBox(t, m)!, b = t.bays[m]!;
        expect(mine.length).toBeGreaterThanOrEqual(3);
        expect(new Set(mine.map((q) => `${Math.round(2 * g.bx[q]!)},${Math.round(2 * g.by[q]!)}`)).size).toBe(mine.length);
        expect(mine.filter((q) => meet({ x0: g.bx[q]! - g.br[q]!, x1: g.bx[q]! + g.br[q]!, y0: g.by[q]! - g.br[q]!, y1: g.by[q]! + g.br[q]! }, box))).toEqual([]);
        if (!b.drift) expect(mine.filter((q) => g.by[q]! + g.br[q]! > skyAt(b.sky, g.bx[q]!, b.floor) + 0.01)).toEqual([]);
      }
    }
  });
});

group('the arcs', () => {
  /** Where a stroke may be seen: its points inside what it is clipped to. */
  const seen = (m: Mark) => m.points.filter(([x, y]) => shownAtPoint(m, x, y));
  test('leave from the crest and, as drawn, pass over the mounds, the readouts, the columns and the nameplates, never through them', () => {
    // Made one at a time: the store keeps the last few answers.
    const cases: [string, () => Targets][] = [['when', () => three()], ['plate', () => three('plate')], ['where', () => three('ws')], ['where, dense', () => lifted(3000, (i) => i % 7 === 0, { arrange: 'ws' }, { ws: (i) => `ws${i % 16}` }).t], ['past the clock', () => lifted(2400, (i) => i >= 1800).t]];
    // One plate with a second line, and one with a note besides.
    for (const drops of [[PLATE_LINE, 0, 0], [0, PLATE_LINE, 0], [0, 0, PLATE_LINE + NOTE_LINE]]) for (const by of ['when', 'plate', 'ws']) cases.push([`${by}, plates lower by ${drops}`, () => three(by, 3000, drops)]);
    for (const [name, make] of cases) {
      const t = make();
      const { g, arcs } = hover(t, 0), b = t.bays[0]!, readouts = t.bays.map((_, m) => readoutBox(t, m)!), kept = all(t).filter((i) => isKept(t, i) && !isMerged(t, i));
      for (let q = 0; q < g.n; q++) {
        const x = g.arc[8 * q]!, y = g.arc[8 * q + 1]!;
        if (!b.drift) expect([name, q, x >= b.x0 && x <= b.x1, y <= skyAt(b.sky, x, b.floor) + 0.01, y >= Math.min(...[-1, 0, 1].map((d) => skyAt(b.sky, x + d, b.floor))) - 3]).toEqual([name, q, true, true, true]);
      }
      let points = 0; const wrong = { readout: 0, nameplate: 0, mound: 0, column: 0 };
      for (const m of arcs) for (const [x, y] of seen(m)) {
        points++;
        if (readouts.some((r) => x > r.x0 + 1 && x < r.x1 - 1 && y > r.y0 + 1 && y < r.y1 - 1)) wrong.readout++;
        const bay = t.bays.find((o) => x > o.x0 && x < o.x1);
        if (y < (bay ? bay.top - 3.5 : x < t.clock!.x0 - PAD && t.mode !== 'plate' ? BAY_TOP - 3.5 : t.fieldY - 2.5)) wrong.nameplate++;
        if (bay && !bay.drift && y > skyAt(bay.sky, x, bay.floor) + 2.5) wrong.mound++;
        if (t.mode === 'ws' && t.sky && x > t.clock!.x0 && y > skyAt(t.sky, x, Infinity) + 3 && kept.some((i) => Math.abs(t.x[i]! - x) < t.r[i]! - 0.5 && Math.abs(t.y[i]! - y) < t.r[i]! - 0.5)) wrong.column++;
      }
      expect(points).toBeGreaterThan(1500);
      expect([name, ...Object.entries(wrong).filter(([, n]) => n > 0.005 * points)]).toEqual([name]);
    }
  });

  test('go under a taller plate where there is room, not behind it: 0.97 of them is to be seen', () => {
    for (const arrange of ['when', 'ws']) for (const drop of [0, PLATE_LINE, PLATE_LINE + NOTE_LINE]) {
      const { arcs } = hover(three(arrange, 3000, [0, drop, drop]), 0), all = arcs.reduce((n, m) => n + m.points.length, 0);
      expect([arrange, drop, all > 1500, arcs.reduce((n, m) => n + seen(m).length, 0) > 0.97 * all]).toEqual([arrange, drop, true, true]);
    }
  });

  test('a landing dot and its count keep under the plate of their own bay', () => {
    for (const drop of [0, PLATE_LINE, PLATE_LINE + NOTE_LINE]) for (const arrange of ['when', 'ws']) {
      const t = three(arrange, 3000, [0, drop, drop]), { g } = hover(t, 0);
      for (const m of [1, 2]) {
        const top = t.bays[m]!.top, mine = range(0, g.n).filter((q) => g.to[q] === m && g.own[q]);
        expect([arrange, drop, m, top, mine.filter((q) => g.by[q]! - g.br[q]! < top).length, g.labels.filter((l) => l.to === m && l.y - 9 < top - 1).length]).toEqual([arrange, drop, m, BAY_TOP + drop, 0, 0]);
      }
    }
  });

  test('each has one highest point, ticked, and the farther it sails the higher it goes', () => {
    for (const t of [lifted(2400, (i) => i >= 1800).t, three(), lifted(1000, (i) => i % 5 === 0).t]) {
      const { g, s } = hover(t, 0), ticks = s.fly.marks.filter((m) => m.how === 'stroke' && m.shape === 'line' && m.points.length === 2 && m.x0 === m.x1 && Math.abs(m.y1 - m.y0 - 4) < 1e-3 && m.width === 0.75);
      const y = (q: number, u: number) => { const a = g.arc, o = 8 * q + 1, v = 1 - u; return v ** 3 * a[o]! + 3 * v * v * u * a[o + 2]! + 3 * v * u * u * a[o + 4]! + u ** 3 * a[o + 6]!; };
      const tops = range(0, g.n).map((q) => Math.min(...range(0, 65).map((k) => y(q, k / 64))));
      expect(ticks.length).toBeGreaterThan(g.n / 2);
      expect(ticks.filter((m) => !tops.some((v) => Math.abs(v - m.y) < 0.3))).toEqual([]);
      const sail = range(0, g.n).filter((q) => g.to[q] === -1).map((q) => [Math.abs(g.arc[8 * q + 6]! - g.arc[8 * q]!), Math.min(y(q, 0), y(q, 1)) - tops[q]!] as const).sort((a, b) => a[0] - b[0]), third = Math.floor(sail.length / 3);
      const mean = (of: typeof sail) => of.reduce((sum, [, h]) => sum + h, 0) / of.length;
      if (sail.at(-1)![0] > 3 * sail[0]![0]) expect(mean(sail.slice(-third))).toBeGreaterThan(1.3 * mean(sail.slice(0, third)));
    }
  });

  test('bound for one place fan out, no two through one highest point, and together burn no brighter than half', () => {
    for (const t of [three(), three('ws'), lifted(1000, (i) => i % 7 === 0, { arrange: 'via' }).t, lifted(3000, (i) => i % 5 === 0).t]) {
      const { g, arcs } = hover(t, 0), at = (q: number, k: 0 | 1, u: number) => { const o = 8 * q + k, v = 1 - u; return v ** 3 * g.arc[o]! + 3 * v * v * u * g.arc[o + 2]! + 3 * v * u * u * g.arc[o + 4]! + u ** 3 * g.arc[o + 6]!; };
      // An arc is a parabola, so its height is a square in u: its top is where that turns.
      const top = range(0, g.n).map((q) => { const [a, b, c] = [at(q, 1, 0), at(q, 1, 0.5), at(q, 1, 1)], u = Math.min(1, Math.max(0, (3 * a - 4 * b + c) / (4 * (a - 2 * b + c)))); return [at(q, 0, u), at(q, 1, u)] as const; });
      const rises = range(0, g.n).filter((q) => g.own[q] && Math.hypot(top[q]![0] - at(q, 0, 0), top[q]![1] - at(q, 1, 0)) > 6 && (g.to[q]! >= 0 || t.mode !== 'when')), place = (q: number) => (g.to[q]! >= 0 ? `bay ${g.to[q]}` : `box ${t.facet[g.i[q]!]}`);
      expect(rises.filter((q) => rises.some((r) => r < q && place(r) === place(q) && Math.hypot(top[q]![0] - top[r]![0], top[q]![1] - top[r]![1]) < 0.5))).toEqual([]);
      if (t.mode !== 'when') continue;
      const ink = (m: Mark) => m.alpha * Number(/([\d.]+)\)$/.exec(m.ink)![1]);
      for (let q = 0; q < g.n; q++) {
        const here = arcs.filter((m) => { const [x, y] = m.points.at(-1)!; return Math.hypot(x - at(q, 0, 1), y - at(q, 1, 1)) < 3; });
        expect([t.mode, q, 1 - here.reduce((p, m) => p * (1 - ink(m)), 1) < 0.55]).toEqual([t.mode, q, true]);
      }
    }
  });

  test('are never drawn over a compartment\'s column, and their dashes run on from piece to piece', () => {
    let seen = 0;
    for (const [n, width, held, ws] of [[300, 1440, (i: number) => i >= 225, undefined], [300, 900, (i: number) => i >= 225, undefined], [900, 1440, (i: number) => i >= 675 || i % 18 === 0, (i: number) => (i % 18 === 0 ? `fresh${i % 3}` : `ws${i % 30}`)]] as const) {
      forget();
      const { t } = lifted(n, held, { arrange: 'ws', width }, ws ? { ws } : {}), { arcs } = hover(t, 0), kept = all(t).filter((i) => isKept(t, i) && !isMerged(t, i));
      const points = arcs.flatMap((m) => m.points.filter(([x, y]) => shownAtPoint(m, x, y)));
      expect([n, width, points.filter(([x, y]) => kept.some((i) => Math.abs(t.x[i]! - x) < t.r[i]! - 0.3 && Math.abs(t.y[i]! - y) < t.r[i]! - 0.3)).length]).toEqual([n, width, 0]);
      seen += points.length;
    }
    expect(seen).toBeGreaterThan(1000);
    // A dash starts afresh with every piece, so a piece is whole dashes long.
    const off = hover(three(), 0).arcs.map((m) => { const period = m.dash.reduce((a, b) => a + b, 0), long = m.points.slice(1).reduce((l, p, k) => l + Math.hypot(p[0] - m.points[k]![0], p[1] - m.points[k]![1]), 0); return Math.abs(long - period * Math.round(long / period)); });
    expect(off.reduce((a, b) => a + b, 0) / off.length).toBeLessThan(0.25);
  });

  test('are drawn while the hand is on the bay and the field is at rest, another bay\'s for another bay, in few strokes however many they are, none too faint to see', () => {
    const t = three(), s = new Stage();
    s.show(lay(world(3000, { every: DAY / 25 })).t); s.rest();
    const curves = () => s.fly.marks.filter((m) => m.shape === 'curve' && m.how === 'stroke' && m.dash.length > 0);
    s.show(t, { bay: 0 }); s.frame(); s.frame();
    expect(curves()).toEqual([]);
    s.rest();
    const ops = s.fly.ops, first = curves().map((m) => m.x0).join();
    expect(first.length).toBeGreaterThan(0);
    s.show(null, { bay: 1 }); s.rest();
    expect(s.fly.ops - ops).toBeLessThan(400);
    expect(curves().map((m) => m.x0).join()).not.toBe(first);
    const faint = curves().filter((m) => Number(/([\d.]+)\)$/.exec(m.ink)![1]) < 0.01);
    expect(faint).toEqual([]);
    s.show(null, { bay: -1 }); s.rest();
    expect(curves()).toEqual([]);
  });
});

test('no count is on another, on a readout or on a grain; past 9,999 it is grouped', () => {
  const cases = ['when', 'plate', 'ws'].flatMap((arrange) => [() => three(arrange), () => lifted(2400, (i) => i >= 1800, { arrange }).t, () => lifted(2400, (i) => i < 500 || i > 2100, { arrange }).t, () => lifted(900, (i) => i % 3 === 0, { arrange }).t]);
  // Many places in a narrow window: compartments stand nearer than their counts are wide, so one count steps aside.
  cases.push(() => lifted(9000, (i) => i % 3 !== 0, { arrange: 'ws', width: 900 }, { ws: (i) => `ws${Math.floor(40 * noise(i) ** 2)}` }).t);
  for (const make of cases) {
    const t = make(), { text } = hover(t, 0), box = (m: Mark): Box => ({ x0: m.x0 + 1, x1: m.x1 - 1, y0: m.y0, y1: m.y1 }), readouts = t.bays.map((_, m) => readoutBox(t, m)!), says = [t.mode, t.n];
    expect(text.length).toBeGreaterThan(0);
    text.forEach((a, p) => text.slice(p + 1).forEach((b) => expect([...says, a.text, b.text, meet(box(a), box(b))]).toEqual([...says, a.text, b.text, false])));
    for (const m of text) {
      expect([...says, m.text, readouts.some((r) => meet(box(m), r))]).toEqual([...says, m.text, false]);
      if (t.mode !== 'ws') expect([...says, m.text, all(t).filter((i) => !isMerged(t, i) && (isKept(t, i) || (t.mode === 'when' && isJewel(t, i))) && meet(boxOf(t, i), box(m))).length]).toEqual([...says, m.text, 0]);
    }
  }
  expect(hover(lifted(20_000, (i) => i % 5 < 3).t, 0).says).toContain('+12,000');
});
