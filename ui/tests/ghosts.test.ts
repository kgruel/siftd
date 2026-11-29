// Truthful ghost arcs (Note 8): each held grain is routed to where it would go
// were its mesh lifted (the next mesh downstream that holds it too, or the pan),
// and lands there as the pan is arranged now.
import { beforeEach, describe as group, expect, test } from 'bun:test';
import { layoutTable, PAD, type Item, type TableInput } from '../lib/table';
import { HELD, targetsFor, type Targets } from '../lib/field/store';
import { ARC_LEVELS, ARC_SEGS, GHOSTS, RING_LEVELS, ghostStrokes, ghostSummary, ghostsOf, plateHeight, resetGhosts } from '../lib/field/ghosts';
import { xOf } from '../lib/field/clock';
import { skyAt } from '../lib/field/strata';
import { drawField } from '../lib/field';
import { resetDraw, seen } from '../lib/field/draw';
import { resetSim } from '../lib/field/sim';
import { resetLens } from '../lib/field/lens';
import { resetTargets } from '../lib/field/store';
import { seedCorpus, sifted } from '../lib/corpus';
import { conv } from './fixtures';

const DAY = 86_400_000;
const NOW = Date.parse('2026-11-28T12:00:00Z');
const VENDORS = ['anthropic', 'openai', 'google'];
const ORES: Record<string, string> = { anthropic: 'ore.clay', openai: 'ore.jade', google: 'ore.lapis' };

function corpus(n: number, every = DAY / 3, name = (i: number) => `ws${i % 5}`): Item[] {
  return Array.from({ length: n }, (_, i) => {
    const vendor = VENDORS[i % 3]!;
    return {
      id: `c${String(i).padStart(5, '0')}`, at: NOW - i * every, ended: NOW - i * every + 600_000,
      name: name(i), harness: 'claude_code', vendor, tokens: ((i * 37) % 100) * 1000 + 10,
      cost: i % 11 === 0 ? null : ((i * 53) % 97) * 0.37 + 0.01, ore: ORES[vendor]!, parent: '', kin: '', errors: 0,
    };
  });
}
const range = (lo: number, hi: number) => Array.from({ length: Math.max(0, hi - lo) }, (_, k) => lo + k);
const layout = (items: Item[], over: Partial<TableInput>): Targets => targetsFor(layoutTable({
  width: 1440, height: 900, committed: 0, drafting: false, items, band: items.map(() => 0), openId: '', arrange: 'when', offset: 0, epoch: NOW, ...over,
}).seq)!;

beforeEach(() => { resetGhosts(); resetSim(); resetTargets(); resetLens(); resetDraw(); });

group('routing', () => {
  test('a held grain goes to the next mesh that would also hold it, else to the pan', async () => {
    const all = Array.from({ length: 12 }, (_, i) => conv({
      vendor: i % 2 === 0 ? 'anthropic' : 'openai', name: i % 3 === 0 ? 'beta' : 'alpha', workspace: i % 3 === 0 ? '/w/beta' : '/w/alpha', at: NOW - i * 3_600_000,
    }));
    seedCorpus(all);
    const s = await sifted('by:openai|in:alpha', '', NOW, 0);
    all.forEach((c, i) => {
      const stop = s.band[i]!;
      if (stop === 2) { expect(s.next[i]).toBe(2); return; }
      if (stop === 0) {
        // Held for its lab; were that lifted, its workspace decides.
        expect(c.vendor).toBe('anthropic');
        expect(s.next[i]).toBe(c.name === 'beta' ? 1 : 2);
      } else {
        expect(c.name).toBe('beta');
        expect(s.next[i]).toBe(2);
      }
    });
    seedCorpus(null);
  });

  test('a bay\'s ghosts are 200 sampled across where they go, landing in the bay downstream or in the pan', () => {
    const items = corpus(3000, DAY / 40);
    const band = items.map((_, i) => (i % 3 === 0 ? 0 : i % 3 === 1 ? 1 : 2));
    const route = items.map((_, i) => (band[i] === 0 ? (i % 2 === 0 ? 1 : 2) : 2));
    const t = layout(items, { committed: 2, band, route, stack: 'a|b' });
    const g = ghostsOf(t, 0);
    expect(g.n).toBe(GHOSTS);
    // Half go to bay 1, half to the pan: so do half the arcs (not the costliest wherever they go).
    const toBay = Array.from(g.to).filter((to) => to === 1).length;
    expect(Math.abs(toBay - 100)).toBeLessThanOrEqual(2);
    // Within bay 1's share the priced drawn are its heaviest priced.
    const drawn = new Set(g.i);
    const mine = range(0, t.n).filter((i) => band[i] === 0 && route[i] === 1 && !Number.isNaN(t.cost[i]!));
    const lightest = Math.min(...mine.filter((i) => drawn.has(i)).map((i) => t.mass[i]!));
    for (const i of mine) if (!drawn.has(i)) expect(t.mass[i]!).toBeLessThanOrEqual(lightest);
    const b1 = t.bays[1]!;
    for (let q = 0; q < g.n; q++) {
      const i = g.i[q]!;
      expect(t.f[i]! & HELD).toBeTruthy();
      if (i % 2 === 0) {
        expect(g.to[q]).toBe(1);
        expect(g.x[q]!).toBeGreaterThanOrEqual(b1.x0);
        expect(g.x[q]!).toBeLessThanOrEqual(b1.x1);
        // On that bay's pile: its surface there.
        expect(g.y[q]!).toBeCloseTo(skyAt(b1.sky, g.x[q]!, b1.floor) - 1, 3);
      } else {
        expect(g.to[q]).toBe(-1);
        expect(g.x[q]!).toBeGreaterThan(t.clock!.x0 - PAD);
      }
    }
    // Every held grain is counted, not only the drawn.
    expect(g.pan + (g.bays.get(1) ?? 0)).toBe(1000);
    expect(g.bays.get(1)).toBe(500);
    expect(ghostSummary(g)).toBe(`pan:500,bay1:500,edge:${g.edge}`);
  });
});

group('landing in the pan', () => {
  test('WHEN: at its true time on the surface there; outside the clock, a monotone spread in the gutter, never on the edge', () => {
    for (const older of [true, false]) {
      const items = corpus(1600, DAY / 20);
      // Mesh 0 holds the oldest 500 (or the newest): all outside the clock of what passes.
      const band = items.map((_, i) => ((older ? i >= 1100 : i < 500) ? 0 : 1));
      const t = layout(items, { committed: 1, band, route: items.map(() => 1), stack: 'q' });
      const k = t.clock!, g = ghostsOf(t, 0);
      // The clock is padded a little each side: those in the padding land at their time.
      const outside = (i: number) => t.at[i]! < k.t0 || t.at[i]! > k.t1;
      expect(g.edge).toBe(items.filter((_, i) => band[i] === 0 && outside(i)).length);
      expect(g.edge).toBeGreaterThan(450);
      const seenAt = new Set<string>();
      const order = Array.from({ length: g.n }, (_, q) => q).filter((q) => outside(g.i[q]!))
        .sort((a, b) => (older ? t.at[g.i[b]!]! - t.at[g.i[a]!]! : t.at[g.i[a]!]! - t.at[g.i[b]!]!));
      // The gutter's talus holds a few dozen: the caption carries the count.
      expect(order.length).toBeGreaterThan(30);
      let last = older ? Infinity : -Infinity;
      for (const q of order) {
        const x = g.x[q]!;
        if (older) { expect(x).toBeLessThan(k.x0 - 2); expect(x).toBeGreaterThanOrEqual(k.x0 - PAD); expect(x).toBeLessThanOrEqual(last + 1e-6); }
        else { expect(x).toBeGreaterThan(k.x1 + 2); expect(x).toBeLessThanOrEqual(k.x1 + PAD); expect(x).toBeGreaterThanOrEqual(last - 1e-6); }
        last = x;
        const key = `${Math.round(x)},${Math.round(g.y[q]!)}`;
        expect(seenAt.has(key)).toBe(false);
        seenAt.add(key);
        expect(g.a[q]!).toBeLessThanOrEqual(1);
        expect(g.a[q]!).toBeGreaterThan(0.3);
      }
    }
    // Inside the clock: its true time, on the surface.
    const items = corpus(900, DAY / 10);
    const band = items.map((_, i) => (i % 4 === 0 ? 0 : 1));
    const t = layout(items, { committed: 1, band, route: items.map(() => 1), stack: 'q' });
    const g = ghostsOf(t, 0);
    for (let q = 0; q < g.n; q++) {
      const i = g.i[q]!;
      if (t.at[i]! < t.clock!.t0 || t.at[i]! > t.clock!.t1) continue;
      expect(g.x[q]!).toBeCloseTo(xOf(t.clock!, t.at[i]!), 3);
      expect(g.y[q]!).toBeCloseTo(skyAt(t.sky!, g.x[q]!, 0) - 1, 3);
    }
  });

  test('PLATE: at its time and its cost\'s height, the unpriced in the gutter', () => {
    const items = corpus(900, DAY / 10);
    const band = items.map((_, i) => (i % 4 === 0 ? 0 : 1));
    const t = layout(items, { committed: 1, band, route: items.map(() => 1), stack: 'q', arrange: 'plate' });
    const g = ghostsOf(t, 0);
    expect(g.n).toBeGreaterThan(100);
    for (let q = 0; q < g.n; q++) {
      const i = g.i[q]!, c = items[i]!.cost;
      if (t.at[i]! < t.clock!.t0 || t.at[i]! > t.clock!.t1) continue;
      expect(g.x[q]!).toBeCloseTo(xOf(t.clock!, t.at[i]!), 3);
      expect(g.y[q]!).toBeCloseTo(c === null ? t.plate!.gutter : plateHeight(t, c), 2);
    }
  });

  test('WHERE: on top of its own compartment; a facet with none yet in a new-strata zone right of the last', () => {
    const items = corpus(900, DAY / 10, (i) => (i % 9 === 0 ? `fresh${i % 2}` : `ws${i % 5}`));
    // Mesh 0 holds every ninth (the fresh workspaces) and every seventh.
    const band = items.map((_, i) => (i % 9 === 0 || i % 7 === 0 ? 0 : 1));
    for (const arrange of ['ws', 'via', 'by']) {
      const t = layout(items, { committed: 1, band, route: items.map(() => 1), stack: 'q', arrange });
      const g = ghostsOf(t, 0);
      const lastEnd = t.boxes[t.boxes.length - 2]! + t.boxes[t.boxes.length - 1]!;
      for (let q = 0; q < g.n; q++) {
        const i = g.i[q]!, box = t.facet[i]!;
        if (arrange === 'ws' && items[i]!.name.startsWith('fresh')) {
          expect(box).toBe(-1);
          expect(g.x[q]!).toBeGreaterThanOrEqual(t.freshX);
          expect(t.freshX).toBeGreaterThan(lastEnd);
          continue;
        }
        expect(box).toBeGreaterThanOrEqual(0);
        expect(g.x[q]!).toBeGreaterThanOrEqual(t.boxes[box * 2]!);
        expect(g.x[q]!).toBeLessThanOrEqual(t.boxes[box * 2]! + t.boxes[box * 2 + 1]!);
        // (R1, which replaced "level with the compartment's top": a slot of the compartment's own
        // packing, continuing its column upward, at its pitch; tests/arcs3.test.ts holds the rest.)
        const p = t.pitch, py = t.beads ? 0.9 * p : p, row = (t.fieldY + t.fieldH - p / 2 - g.y[q]!) / py;
        expect(Math.abs(row - Math.round(row))).toBeLessThan(1e-3);
        expect(Math.round(row)).toBeGreaterThanOrEqual(0);
      }
    }
  });
});

group('the draw', () => {
  test('a hovered bay draws its arcs as a few bucketed strokes and a ring where each lands; the probe says where they went', () => {
    const calls: string[] = [];
    const ctx: any = new Proxy({ fillStyle: '#1c1a16', strokeStyle: '', lineWidth: 1, globalAlpha: 1, globalCompositeOperation: 'source-over', shadowBlur: 0, shadowColor: '', lineCap: 'butt', lineJoin: 'miter' }, {
      get(target, k) { if (k in target) return (target as any)[k]; return (...a: unknown[]) => { calls.push(String(k)); void a; }; },
      set(target, k, v) { if (k === 'fillStyle' && v === 'currentColor') v = '#1c1a16'; (target as any)[k] = v; calls.push(`set:${String(k)}`); return true; },
    });
    const frame = (time: number, cause = 'args') => ({ time, mounted: 0, cause, causes: [cause], width: 1440, height: 848, pixelWidth: 1440, pixelHeight: 848, scale: 1 }) as any;
    const items = corpus(900, DAY / 10);
    const band = items.map((_, i) => (i % 4 === 0 ? 0 : 1));
    const t = layout(items, { committed: 1, band, route: items.map(() => 1), stack: 'q' });
    drawField('fieldStill', [t.seq, true], ctx, frame(0, 'mount'));
    drawField('fieldFly', [t.seq, true, -1, -1, false, -1, '', '', -1, ''], ctx, frame(0, 'mount'));
    calls.length = 0;
    drawField('fieldFly', [t.seq, true, -1, -1, false, -1, '', '', 0, ''], ctx, frame(16));
    // Bucketed by ore and ink step: at most one stroke per ore and step, arcs and rings (and the screens' few).
    expect(calls.filter((c) => c === 'stroke').length).toBeLessThanOrEqual(4 * ARC_LEVELS + 4 * RING_LEVELS + 8);
    const g = ghostsOf(t, 0), s = ghostStrokes(t, g);
    expect(calls.filter((c) => c === 'bezierCurveTo').length).toBe(s.arcAt.length);
    // (Every arc drawn is drawn nearly whole; a crowd's thinned strands are not drawn at all, R4.)
    expect(s.arcAt.length).toBeGreaterThan(Array.from(g.w).filter((w) => w > 0).length * (ARC_SEGS - 1));
    expect(calls.filter((c) => c === 'arc').length).toBeGreaterThanOrEqual(g.n);
    expect(calls).not.toContain('closePath');
    expect(seen.ghosts).toBe(ghostSummary(ghostsOf(t, 0)));
    expect(seen.ghosts.startsWith('pan:')).toBe(true);
  });
});
