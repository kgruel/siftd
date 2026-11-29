// Note 8, from the requirements: where a bay's held grains would really go were its mesh lifted.
// The route (the next mesh downstream that would also hold the grain, else the pan) is checked against
// an oracle written here from the meshes' meanings; the landings against the arrangement the pan is in.
import { beforeEach, describe as group, expect, test } from 'bun:test';
import { PAD, type Item } from '../lib/table';
import { FIELD, HELD, resetTargets, type Targets } from '../lib/field/store';
import { GHOSTS, ghostSummary, ghostsOf, resetGhosts } from '../lib/field/ghosts';
import { xOf } from '../lib/field/clock';
import { crestAt } from '../lib/field/strata';
import { resetLens } from '../lib/field/lens';
import { resetSim } from '../lib/field/sim';
import { resetDraw } from '../lib/field/draw';
import { seedCorpus, sifted, type Conversation } from '../lib/corpus';
import { conv } from './fixtures';
import { DAY, HOUR, NOW, lay, range, world } from './pass2-kit';

beforeEach(() => { resetGhosts(); resetSim(); resetTargets(); resetLens(); resetDraw(); });

const toItem = (c: Conversation): Item => ({
  id: c.id, at: c.at, ended: c.ended, name: c.name, harness: c.harness, vendor: c.vendor, tokens: c.tokens, cost: c.cost, ore: c.ore, parent: '', kin: '', errors: 0,
});

group('the route of a held grain', () => {
  // 90 conversations over three labs, three workspaces, two services, so every mesh below holds some of each.
  const VENDORS = ['anthropic', 'openai', 'google'], WS = ['alpha', 'beta', 'gamma'], HARNESS = ['claude_code', 'codex_cli'];
  const all = Array.from({ length: 90 }, (_, i) => conv({
    vendor: VENDORS[i % 3]!, name: WS[Math.floor(i / 3) % 3]!, workspace: `/w/${WS[Math.floor(i / 3) % 3]}`, harness: HARNESS[Math.floor(i / 9) % 2]!,
    at: NOW - i * 5 * HOUR, tokens: 1000 + i * 37, cost: 0.5 + i * 0.31,
  }));
  type Pred = (c: Conversation) => boolean;
  const by = (v: string): Pred => (c) => c.vendor === v;
  const ws = (v: string): Pred => (c) => c.name === v;
  const via = (v: string): Pred => (c) => c.harness.includes(v);
  const not = (p: Pred): Pred => (c) => !p(c);

  /** From a conversation list and meshes' predicates: the holding mesh, and the next one that would hold it. */
  const oracle = (preds: Pred[]) => all.map((c) => {
    const failing = preds.map((p, m) => (p(c) ? -1 : m)).filter((m) => m >= 0);
    return { stop: failing[0] ?? preds.length, next: failing[1] ?? preds.length };
  });

  const cases: [string, string, string, Pred[]][] = [
    ['three meshes: a bay\'s grains go to the next bay, a later one, or the pan', 'by:anthropic|in:alpha|via:codex', '', [by('anthropic'), ws('alpha'), via('codex')]],
    ['a turned-over mesh in the middle', 'by:anthropic|-in:alpha|via:claude', '', [by('anthropic'), not(ws('alpha')), via('claude')]],
    ['the first mesh turned over', '-by:anthropic|in:gamma', '', [not(by('anthropic')), ws('gamma')]],
    ['a draft as the last mesh', 'by:anthropic|in:alpha', 'via:codex', [by('anthropic'), ws('alpha'), via('codex')]],
    ['a draft that is the only mesh', '', 'in:beta', [ws('beta')]],
  ];
  for (const [label, stack, draft, preds] of cases) {
    test(label, async () => {
      seedCorpus(all);
      const s = await sifted(stack, draft, NOW, 0);
      const o = oracle(preds), meshCount = preds.length, committed = s.committed;
      all.forEach((_, i) => { expect([i, s.band[i], s.next[i]]).toEqual([i, o[i]!.stop, o[i]!.next]); });
      const items = all.map(toItem);
      const { t } = lay(items, { committed, drafting: draft !== '', band: s.band, route: s.next, stack, draft });
      const clock = t.clock!;
      for (let b = 0; b < meshCount; b++) {
        const g = ghostsOf(t, b), mine = range(0, all.length).filter((i) => o[i]!.stop === b);
        expect(mine.length).toBeGreaterThan(0);
        // Every drawn ghost goes where the oracle says.
        for (let q = 0; q < g.n; q++) {
          const i = g.i[q]!, want = o[i]!.next === meshCount ? -1 : o[i]!.next;
          expect(o[i]!.stop).toBe(b);
          expect([b, i, g.to[q]]).toEqual([b, i, want]);
          if (want >= 0) {
            const bay = t.bays[want]!;
            expect(g.x[q]!).toBeGreaterThanOrEqual(bay.x0 - 1e-3);
            expect(g.x[q]!).toBeLessThanOrEqual(bay.x1 + 1e-3);
          }
        }
        // The counts are of everything held, not only what is drawn.
        const to = new Map<number, number>();
        let pan = 0, edge = 0;
        for (const i of mine) {
          const n = o[i]!.next;
          if (n === meshCount) { pan++; if (all[i]!.at < clock.t0 || all[i]!.at > clock.t1) edge++; } else to.set(n, (to.get(n) ?? 0) + 1);
        }
        expect(g.pan).toBe(pan);
        expect(g.edge).toBe(edge);
        expect(Object.fromEntries(g.bays)).toEqual(Object.fromEntries(to));
        const text = [`pan:${pan}`, ...[...to].sort((a, c) => a[0] - c[0]).map(([m, n]) => `bay${m}:${n}`), `edge:${edge}`].join(',');
        expect(ghostSummary(g)).toBe(text);
      }
      seedCorpus(null);
    });
  }

  test('the first case really mixes: one bay\'s grains split between a later bay, the last bay and the pan', async () => {
    seedCorpus(all);
    const s = await sifted('by:anthropic|in:alpha|via:codex', '', NOW, 0);
    const targets = new Set(all.map((_, i) => s.next[i]!).filter((_, i) => s.band[i] === 0));
    expect([...targets].sort()).toEqual([1, 2, 3]);
    seedCorpus(null);
  });

  test('a kept grain has no route, and nothing routes backwards', async () => {
    seedCorpus(all);
    const s = await sifted('by:anthropic|in:alpha|via:codex', '', NOW, 0);
    all.forEach((_, i) => { if (s.band[i] === 3) expect(s.next[i]).toBe(3); else expect(s.next[i]!).toBeGreaterThan(s.band[i]!); });
    const { t } = lay(all.map(toItem), { committed: 3, band: s.band, route: s.next, stack: 'a|b|c' });
    for (let i = 0; i < t.n; i++) if (!(t.f[i]! & HELD)) expect(t.route[i]).toBe(-1);
    seedCorpus(null);
  });

  test('ghostSummary of nothing is empty', () => { expect(ghostSummary(null)).toBe(''); });
});

group('landing in the pan: WHEN', () => {
  /** A bay holding the newest `a` and the oldest `b` of the corpus; the rest pass. Everything held goes to the pan. */
  const split = (n: number, a: number, b: number, over: Record<string, unknown> = {}, every = DAY / 20) => {
    const items = world(n, { every });
    const band = items.map((_, i) => (i < a || i >= n - b ? 0 : 1));
    return { items, band, ...lay(items, { committed: 1, band, route: items.map(() => 1), stack: 'q', ...over }) };
  };
  const outside = (t: Targets, i: number) => t.at[i]! < t.clock!.t0 || t.at[i]! > t.clock!.t1;

  for (const [label, n] of [['beads (a normal count)', 1000], ['the dense horizon', 3000]] as const) {
    test(`${label}: an in-window grain lands at its true time, on top of what lies there, not on the floor`, () => {
      const { t } = split(n, 0, 0, {}, DAY / 20);
      // Hold every 5th by banding afresh.
      const items = world(n, { every: DAY / 20 });
      const band = items.map((_, i) => (i % 5 === 0 ? 0 : 1));
      const l = lay(items, { committed: 1, band, route: items.map(() => 1), stack: 'q' });
      void t;
      const T = l.t, g = ghostsOf(T, 0), floorY = T.fieldY + T.fieldH - 1;
      expect(T.horizon).toBe(n > 1200);
      let onPile = 0;
      for (let q = 0; q < g.n; q++) {
        const i = g.i[q]!;
        if (outside(T, i)) continue;
        const x = xOf(T.clock!, T.at[i]!);
        expect(g.x[q]!).toBeCloseTo(x, 3);
        if (T.horizon) {
          const body = T.strata.find((s) => s.key === 'pan')!;
          // On the crest there (to within a pixel either side, the surface is sampled by whole pixels).
          const cs = [-1, 0, 1].map((d) => body.base - crestAt(body, x + d) - 1);
          expect(g.y[q]!).toBeGreaterThanOrEqual(Math.min(...cs) - 0.5);
          expect(g.y[q]!).toBeLessThanOrEqual(Math.max(...cs) + 0.5);
        } else {
          // The highest kept bead whose disc covers this x.
          let top = floorY + 1;
          for (let k = 0; k < T.n; k++) {
            if (!(T.f[k]! & FIELD) || T.f[k]! & HELD) continue;
            if (Math.abs(T.x[k]! - x) <= T.r[k]! - 1) top = Math.min(top, T.y[k]! - T.r[k]!);
          }
          if (top <= floorY) { expect(g.y[q]!).toBeLessThanOrEqual(top + 1.01); onPile++; } else expect(g.y[q]!).toBeLessThanOrEqual(floorY + 0.01);
        }
        expect(g.y[q]!).toBeLessThanOrEqual(floorY + 0.01);
      }
      if (!T.horizon) expect(onPile).toBeGreaterThan(5);
      else expect(g.n).toBeGreaterThan(50);
    });
  }

  test('an out-of-window grain lands in the gutter on its own side, nearer the clock the nearer in time, none on a clock edge, none sharing a pixel', () => {
    for (const arrange of ['when', 'plate']) {
      const { t } = split(2400, 300, 400, { arrange });
      const k = t.clock!, g = ghostsOf(t, 0);
      const out = range(0, g.n).filter((q) => outside(t, g.i[q]!));
      // Each gutter holds a talus of a few dozen (the caption carries the whole count).
      expect(out.length).toBeGreaterThan(60);
      const px = new Set<string>();
      for (const side of [-1, 1]) {
        const mine = out.filter((q) => (t.at[g.i[q]!]! < k.t0 ? -1 : 1) === side)
          .sort((a, b) => Math.abs(t.at[g.i[a]!]! - (side < 0 ? k.t0 : k.t1)) - Math.abs(t.at[g.i[b]!]! - (side < 0 ? k.t0 : k.t1)));
        expect(mine.length).toBeGreaterThan(20);
        let last = side < 0 ? Infinity : -Infinity;
        for (const q of mine) {
          const x = g.x[q]!;
          if (side < 0) { expect(x).toBeLessThan(k.x0); expect(x).toBeGreaterThanOrEqual(k.x0 - PAD); expect(x).toBeLessThanOrEqual(last + 1e-6); } else { expect(x).toBeGreaterThan(k.x1); expect(x).toBeLessThanOrEqual(k.x1 + PAD); expect(x).toBeGreaterThanOrEqual(last - 1e-6); }
          last = x;
          expect(x).not.toBe(k.x0);
          expect(x).not.toBe(k.x1);
          expect(g.y[q]!).toBeLessThanOrEqual(t.fieldY + t.fieldH);
          expect(g.y[q]!).toBeGreaterThanOrEqual(t.fieldY - 30);
          const key = `${Math.round(x)},${Math.round(g.y[q]!)}`;
          expect(px.has(key)).toBe(false);
          px.add(key);
        }
      }
      // The nearest in time of each side is nearer the edge than the farthest.
      const left = out.filter((q) => t.at[g.i[q]!]! < k.t0).sort((a, b) => t.at[g.i[b]!]! - t.at[g.i[a]!]!);
      expect(g.x[left[0]!]!).toBeGreaterThan(g.x[left[left.length - 1]!]!);
    }
  });

  test('on the plate an out-of-window grain keeps its cost height (or the unpriced gutter), moving up only to clear another', () => {
    const { t } = split(2400, 300, 400, { arrange: 'plate' });
    const g = ghostsOf(t, 0), p = t.plate!;
    const yOf = (c: number | null) => (c === null ? p.gutter : p.bottom - ((Math.log10(Math.max(0.01, c)) - p.lo) / (p.hi - p.lo)) * (p.bottom - p.top));
    let checked = 0;
    for (let q = 0; q < g.n; q++) {
      const i = g.i[q]!;
      if (!outside(t, i)) continue;
      const want = yOf(Number.isNaN(t.cost[i]!) ? null : t.cost[i]!);
      expect(g.y[q]!).toBeLessThanOrEqual(want + 1e-3);
      expect(want - g.y[q]!).toBeLessThanOrEqual(2.5 * 20);
      checked++;
    }
    // (The gutter on each side holds a few dozen.)
    expect(checked).toBeGreaterThan(60);
  });

  test('the summary\'s edge counts only what the pan would take past its clock; routed-elsewhere grains and other arrangements add none', () => {
    const items = world(1600, { every: DAY / 20 });
    const band = items.map((_, i) => (i < 300 ? 0 : i >= 1300 ? 1 : 2));
    const route = items.map((_, i) => (i % 2 === 0 ? 1 : 2));
    for (const arrange of ['when', 'plate', 'ws']) {
      const { t } = lay(items, { committed: 2, band, route, stack: 'a|b', arrange });
      const g = ghostsOf(t, 0), k = t.clock!;
      const toPan = range(0, 300).filter((i) => route[i] === 2);
      const want = arrange === 'ws' ? 0 : toPan.filter((i) => t.at[i]! < k.t0 || t.at[i]! > k.t1).length;
      expect(g.pan).toBe(toPan.length);
      expect(g.edge).toBe(want);
      expect(ghostSummary(g)).toBe(`pan:${toPan.length},bay1:${300 - toPan.length},edge:${want}`);
    }
  });
});

group('landing in the pan: PLATE, in the window', () => {
  test('at its time and its cost\'s height; an unpriced one in the gutter', () => {
    const items = world(1000, { every: DAY / 10, nullEvery: 2 });
    const band = items.map((_, i) => (i % 5 === 0 ? 0 : 1));
    const { t } = lay(items, { committed: 1, band, route: items.map(() => 1), stack: 'q', arrange: 'plate' });
    const g = ghostsOf(t, 0), p = t.plate!;
    let priced = 0, unpriced = 0;
    for (let q = 0; q < g.n; q++) {
      const i = g.i[q]!, c = items[i]!.cost;
      if (t.at[i]! < t.clock!.t0 || t.at[i]! > t.clock!.t1) continue;
      expect(g.x[q]!).toBeCloseTo(xOf(t.clock!, t.at[i]!), 3);
      if (c === null) { expect(g.y[q]!).toBeCloseTo(p.gutter, 3); unpriced++; } else {
        expect(g.y[q]!).toBeCloseTo(p.bottom - ((Math.log10(Math.max(0.01, Math.fround(c))) - p.lo) / (p.hi - p.lo)) * (p.bottom - p.top), 2);
        priced++;
      }
    }
    expect(priced).toBeGreaterThan(50);
    expect(unpriced).toBeGreaterThan(0);
  });
});

group('landing in the pan: WHERE, VIA, BY', () => {
  const facets = (n: number, held: (i: number) => boolean, name: (i: number) => string) => {
    const items = world(n, { ws: name });
    const band = items.map((_, i) => (held(i) ? 0 : 1));
    return { items, band };
  };

  test('on top of its own compartment, in every facet arrangement', () => {
    const { items, band } = facets(900, (i) => i % 7 === 0, (i) => `ws${i % 5}`);
    for (const arrange of ['ws', 'via', 'by']) {
      const { t } = lay(items, { committed: 1, band, route: items.map(() => 1), stack: 'q', arrange });
      const g = ghostsOf(t, 0);
      expect(g.n).toBeGreaterThan(50);
      for (let q = 0; q < g.n; q++) {
        const box = t.facet[g.i[q]!]!;
        expect(box).toBeGreaterThanOrEqual(0);
        expect(g.x[q]!).toBeGreaterThanOrEqual(t.boxes[box * 2]!);
        expect(g.x[q]!).toBeLessThanOrEqual(t.boxes[box * 2]! + t.boxes[box * 2 + 1]!);
        expect(g.y[q]!).toBeLessThanOrEqual(t.fieldY + t.fieldH);
        // Not inside a kept grain of that compartment: above every kept grain whose disc covers the landing.
        for (let k = 0; k < t.n; k++) {
          if (!(t.f[k]! & FIELD) || t.f[k]! & HELD) continue;
          if (Math.abs(t.x[k]! - g.x[q]!) < t.r[k]! - 1) expect(g.y[q]!).toBeLessThanOrEqual(t.y[k]! - t.r[k]! + 1.01);
        }
      }
    }
  });

  for (const width of [1440, 900]) {
    test(`a facet with no compartment lands in a zone right of the last, at ${width} px, even when the compartments fill the field`, () => {
      // 16 workspaces among the kept (more than are named), plus held grains of workspaces the pan has none of.
      const { items, band } = facets(1800, (i) => i % 9 === 0 && i % 2 === 0, (i) => (i % 9 === 0 && i % 2 === 0 ? `fresh${i % 3}` : `ws${i % 16}`));
      const { t } = lay(items, { width, committed: 1, band, route: items.map(() => 1), stack: 'q', arrange: 'ws' });
      const g = ghostsOf(t, 0), lastEnd = t.boxes[t.boxes.length - 2]! + t.boxes[t.boxes.length - 1]!;
      let fresh = 0;
      for (let q = 0; q < g.n; q++) {
        if (t.facet[g.i[q]!]! >= 0) continue;
        fresh++;
        expect(g.x[q]!).toBeGreaterThanOrEqual(lastEnd);
        expect(g.x[q]!).toBeLessThanOrEqual(t.width);
        expect(g.y[q]!).toBeGreaterThanOrEqual(t.fieldY);
        expect(g.y[q]!).toBeLessThanOrEqual(t.fieldY + t.fieldH);
      }
      expect(fresh).toBeGreaterThan(20);
    });
  }
});

group('landing in a bay', () => {
  test('into a bay of beads, a mound or a plate drift: inside that bay, on its pile (WHEN) or at its cost height (PLATE)', () => {
    for (const arrange of ['when', 'plate']) {
      const items = world(2000);
      // Bay 0 holds 300 and sends them to bay 1 (20 beads), bay 2 (200: a mound) or the pan.
      const band = items.map((_, i) => (i < 300 ? 0 : i < 320 ? 1 : i < 520 ? 2 : 3));
      const route = items.map((_, i) => (i < 300 ? [1, 2, 3][i % 3]! : 3));
      const { t } = lay(items, { committed: 3, band, route, stack: 'a|b|c', arrange });
      const g = ghostsOf(t, 0);
      expect(t.bays.map((b) => b.mode)).toEqual(['strata', 'beads', 'strata']);
      const seen = new Set<number>();
      for (let q = 0; q < g.n; q++) {
        const to = g.to[q]!;
        seen.add(to);
        if (to < 0) continue;
        const bay = t.bays[to]!;
        expect(g.x[q]!).toBeGreaterThanOrEqual(bay.x0 - 1e-3);
        expect(g.x[q]!).toBeLessThanOrEqual(bay.x1 + 1e-3);
        expect(g.y[q]!).toBeLessThanOrEqual(bay.floor);
        if (arrange === 'when') expect(g.y[q]!).toBeLessThan(bay.floor - 0.5);
        else if (bay.drift) {
          const p = t.plate!, c = t.cost[g.i[q]!]!;
          const want = Number.isNaN(c) ? p.gutter : p.bottom - ((Math.log10(Math.max(0.01, c)) - p.lo) / (p.hi - p.lo)) * (p.bottom - p.top);
          expect(g.y[q]!).toBeCloseTo(want, 2);
        }
      }
      expect([...seen].sort()).toEqual([-1, 1, 2]);
    }
  });
});

group('the cap and the order', () => {
  test('a bay\'s ghosts are 200 of it, the heaviest of one destination first with its unpriced in their share; drawn heaviest first, ties by corpus order; the counts cover all it holds', () => {
    const items = world(2500, { every: DAY / 30 });
    const band = items.map((_, i) => (i % 5 === 0 ? 0 : 1));
    const { t } = lay(items, { committed: 1, band, route: items.map(() => 1), stack: 'q' });
    const g = ghostsOf(t, 0), mine = range(0, 2500).filter((i) => band[i] === 0);
    expect(mine.length).toBe(500);
    expect(g.n).toBe(GHOSTS);
    const drawn = new Set(Array.from(g.i));
    // One destination (the pan, in its window): the priced drawn are its heaviest priced, and its unpriced
    // (one in nine) are drawn in about their share, not left out because they weigh least.
    const priced = mine.filter((i) => !Number.isNaN(t.cost[i]!)), unpriced = mine.filter((i) => Number.isNaN(t.cost[i]!));
    expect(unpriced.length).toBeGreaterThan(30);
    const lightestDrawn = Math.min(...priced.filter((i) => drawn.has(i)).map((i) => t.mass[i]!));
    for (const i of priced) if (!drawn.has(i)) expect(t.mass[i]!).toBeLessThanOrEqual(lightestDrawn);
    const u = unpriced.filter((i) => drawn.has(i)).length;
    expect(Math.abs(u - Math.round((GHOSTS * unpriced.length) / mine.length))).toBeLessThanOrEqual(1);
    for (let q = 1; q < g.n; q++) {
      const a = g.i[q - 1]!, b = g.i[q]!;
      expect(t.mass[a]!).toBeGreaterThanOrEqual(t.mass[b]!);
      if (t.mass[a] === t.mass[b]) expect(a).toBeLessThan(b);
    }
    expect(g.pan + (g.bays.get(1) ?? 0)).toBe(500);
    expect(g.pan).toBe(500);
    expect(ghostSummary(g).startsWith('pan:500,')).toBe(true);
  });

  test('fewer than 200 held: all of them; none held: none', () => {
    const items = world(500);
    const small = lay(items, { committed: 1, band: items.map((_, i) => (i < 12 ? 0 : 1)), route: items.map(() => 1), stack: 'q' }).t;
    expect(ghostsOf(small, 0).n).toBe(12);
    const none = lay(items, { committed: 1, band: items.map(() => 1), route: items.map(() => 1), stack: 'q' }).t;
    expect(ghostsOf(none, 0).n).toBe(0);
    expect(ghostSummary(ghostsOf(none, 0))).toBe('pan:0,edge:0');
  });

  test('the same answer gives the same ghosts', () => {
    const items = world(1500);
    const band = items.map((_, i) => (i % 4 === 0 ? 0 : 1));
    const a = ghostsOf(lay(items, { committed: 1, band, route: items.map(() => 1), stack: 'q' }).t, 0);
    const first = { x: Array.from(a.x), y: Array.from(a.y) };
    resetGhosts();
    const b = ghostsOf(lay(items, { committed: 1, band, route: items.map(() => 1), stack: 'q' }).t, 0);
    expect(Array.from(b.x)).toEqual(first.x);
    expect(Array.from(b.y)).toEqual(first.y);
  });
});
