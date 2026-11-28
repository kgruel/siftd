// The heap at a normal count (1,200 or fewer), from the requirements: beads in mounds under the
// band's top, clear of each other, near their true time, a swarm's children against their bunch,
// and the same answer for the same input.
import { describe as group, expect, test } from 'bun:test';
import { BUNCH, CREST_AIR, NORMAL, type Item } from '../lib/table';
import { FIELD, targetsFor, type Targets } from '../lib/field/store';
import { xOf } from '../lib/field/clock';
import { DAY, HOUR, NOW, ORES, range, targets, world } from './pass2-kit';

/** Deterministic noise in [0, 1). */
const noise = (k: number) => ((Math.sin(k * 78.233 + 1.7) * 43758.5453) % 1 + 1) % 1;

/** `n` conversations in `bursts` bursts of about `spread` ms across `days` days, newest first. */
function bursty(n: number, bursts: number, spread: number, days = 30): Item[] {
  const items = world(n);
  items.forEach((c, i) => { c.at = NOW - ((i % bursts) / bursts) * days * DAY - noise(i) * spread; c.ended = c.at + 600_000; });
  return items.sort((a, b) => b.at - a.at);
}

/** Single beads, and swarms: a parent with `kids` sub-agents a minute apart. */
function withSwarms(singles: number, swarms: number, kids: number): Item[] {
  const items = world(singles, { every: DAY / 8 });
  for (let s = 0; s < swarms; s++) {
    const at = NOW - (s + 0.5) * (singles / swarms) * (DAY / 8), id = `sw${s}`;
    items.push({ ...items[0]!, id, at, ended: at + HOUR, tokens: 90_000, parent: '', kin: '', vendor: 'anthropic', ore: ORES.anthropic! });
    for (let k = 0; k < kids; k++) items.push({ ...items[1]!, id: `${id}k${k}`, at: at + (k + 1) * 60_000, ended: at + (k + 2) * 60_000, tokens: [500, 2000, 8000][k % 3]!, parent: id, kin: 'subagent', vendor: 'anthropic', ore: ORES.anthropic! });
  }
  return items.sort((a, b) => b.at - a.at);
}

const fieldOf = (t: Targets) => range(0, t.n).filter((i) => t.f[i]! & FIELD);
const gap = (t: Targets, a: number, b: number) => Math.hypot(t.x[a]! - t.x[b]!, t.y[a]! - t.y[b]!) - t.r[a]! - t.r[b]!;

/** The smallest gap between any two of `idx`, by a sweep over x (beads are at most 12 px wide). */
function tightest(t: Targets, idx: number[]): { gap: number; a: number; b: number } {
  const sorted = [...idx].sort((a, b) => t.x[a]! - t.x[b]!);
  let best = { gap: Infinity, a: -1, b: -1 };
  for (let p = 0; p < sorted.length; p++) {
    for (let q = p + 1; q < sorted.length && t.x[sorted[q]!]! - t.x[sorted[p]!]! < 14; q++) {
      const g = gap(t, sorted[p]!, sorted[q]!);
      if (g < best.gap) best = { gap: g, a: sorted[p]!, b: sorted[q]! };
    }
  }
  return best;
}

const corpora: [string, () => Item[]][] = [
  ['20 evenly spread', () => world(20, { every: DAY })],
  ['400 evenly spread', () => world(400, { every: DAY / 6 })],
  ['1,200 evenly spread', () => world(NORMAL, { every: DAY / 30 })],
  ['1,200 in 5 bursts', () => bursty(NORMAL, 5, 6 * HOUR)],
  ['1,200 in 2 tight bursts', () => bursty(NORMAL, 2, HOUR)],
  ['900 in a single hour (plus one 60 days back)', () => { const w = world(900, { every: 4000 }); w.push({ ...w[0]!, id: 'old', at: NOW - 60 * DAY, ended: NOW - 60 * DAY + 600_000 }); return w; }],
  ['swarms among singles', () => withSwarms(300, 25, 7)],
];

group('mounds at a normal count', () => {
  for (const [label, make] of corpora) {
    const items = make();
    test(`${label}: every bead is under the band's top and above the floor, and none overlaps another beyond a pixel`, () => {
      const t = targets(items);
      expect(t.beads).toBe(true);
      expect(t.horizon).toBe(false);
      const field = fieldOf(t), floor = t.fieldY + t.fieldH;
      expect(field.length).toBe(items.length);
      for (const i of field) {
        expect(Number.isFinite(t.x[i]!) && Number.isFinite(t.y[i]!)).toBe(true);
        expect(t.y[i]! - t.r[i]!).toBeGreaterThanOrEqual(t.fieldY - 1e-3);
        expect(t.y[i]! + t.r[i]!).toBeLessThanOrEqual(floor + 1e-3);
        expect(t.x[i]!).toBeGreaterThanOrEqual(t.clock!.x0 - 1);
        expect(t.x[i]!).toBeLessThanOrEqual(t.clock!.x1 + 1);
      }
      const tight = tightest(t, field);
      expect([label, tight.gap >= -1]).toEqual([label, true]);
    });
  }

  test('with room to spare the beads keep the air under the top that the mounds promise', () => {
    for (const n of [20, 100, 400]) {
      const t = targets(world(n, { every: DAY / 6 }));
      for (const i of fieldOf(t)) expect(t.y[i]! - t.r[i]!).toBeGreaterThanOrEqual(t.fieldY + CREST_AIR - 0.5);
    }
  });

  test('beads do not touch: a gap stays between neighbours when the field is not crowded', () => {
    for (const n of [20, 100, 400]) {
      const t = targets(world(n, { every: DAY / 6 }));
      expect(tightest(t, fieldOf(t)).gap).toBeGreaterThan(0);
    }
  });

  test('time order is roughly kept: a bead sits near its true time (evenly spread: p95 within 40 px, none past 100)', () => {
    for (const [label, make] of corpora.slice(0, 3)) {
      const t = targets(make()), k = t.clock!;
      const d = fieldOf(t).map((i) => Math.abs(t.x[i]! - xOf(k, t.at[i]!))).sort((a, b) => a - b);
      expect([label, d[Math.floor(d.length * 0.95)]! <= 40]).toEqual([label, true]);
      expect([label, d[d.length - 1]! <= 100]).toEqual([label, true]);
    }
  });

  // DEFECT (table.ts, placeMounds()/pour(): the bunch of a swarm of 4 or more): a child can rest well clear of every other
  // bead of its bunch. Input: one parent (90,000 tokens) and 7 sub-agents a minute apart (500, 2000, 8000, 500, ... tokens),
  // alone on a 1440 px window: child `k3` rests 10.0 px from the nearest bead of its bunch (the builders' own bound for a 39-bead
  // swarm is BEAD_GAP + GAP_JITTER + 1 = 4.7). Among 300 singles and 25 such swarms, 3 swarms have a child 9.8 to 25.3 px adrift.
  test.skip('a swarm\'s children touch their bunch: each has a bunch-mate within a few px', () => {
    const items = withSwarms(300, 25, 7), t = targets(items);
    const index = new Map(items.map((c, i) => [c.id, i]));
    for (let s = 0; s < 25; s++) {
      const parent = index.get(`sw${s}`)!, kids = range(0, 7).map((k) => index.get(`sw${s}k${k}`)!), bunch = [parent, ...kids];
      for (const c of kids) {
        const near = Math.min(...bunch.filter((m) => m !== c).map((m) => gap(t, c, m)));
        expect([s, c, near]).toEqual([s, c, Math.min(near, 4.7)]);
      }
    }
  });

  test('a swarm is one lump: no child is further from its parent than a handful of beads', () => {
    const items = withSwarms(300, 25, 7), t = targets(items);
    const index = new Map(items.map((c, i) => [c.id, i]));
    for (let s = 0; s < 25; s++) {
      const parent = index.get(`sw${s}`)!, kids = range(0, 7).map((k) => index.get(`sw${s}k${k}`)!);
      expect(kids.length + 1).toBeGreaterThanOrEqual(BUNCH);
      for (const c of kids) expect(Math.hypot(t.x[c]! - t.x[parent]!, t.y[c]! - t.y[parent]!)).toBeLessThanOrEqual(7 * 14);
    }
  });

  test('the same input gives the same mounds, grain for grain, and the layout does not depend on a previous one', () => {
    for (const [, make] of corpora) {
      const items = make();
      const a = targets(items);
      targets(world(300)); // another layout in between
      const b = targetsFor(targets(items).seq)!;
      expect(Array.from(b.x)).toEqual(Array.from(a.x));
      expect(Array.from(b.y)).toEqual(Array.from(a.y));
      expect(Array.from(b.r)).toEqual(Array.from(a.r));
    }
  });
});
