// The heap at a normal count: beads poured into mounds (lib/table.ts, placeMounds), and
// how a swarm's thread is kept for the draw (one streak, a beaded string in flight).
import { describe as group, expect, test } from 'bun:test';
import {
  BEADS, BEAD_GAP, BEAD_MIN_SCALE, BUNCH, CREST_AIR, GAP_JITTER, NORMAL, SWARM_AIR, layoutTable, type Item, type TableInput,
} from '../lib/table';
import { DIAMOND, FIELD, targetsFor, type Targets } from '../lib/field/store';

const HOUR = 3_600_000, DAY = 24 * HOUR;
const NOW = Date.parse('2026-11-28T12:00:00Z');
const ORES: Record<string, string> = { anthropic: 'ore.clay', openai: 'ore.jade', google: 'ore.lapis' };

/** A conversation at `at`, of `vendor`, `tokens` big. */
function item(id: string, at: number, vendor = 'anthropic', tokens = 1000, over: Partial<Item> = {}): Item {
  return {
    id, at, ended: at + HOUR, name: 'ws', harness: 'claude_code', vendor, tokens, cost: 1, ore: ORES[vendor]!, parent: '', kin: '', errors: 0, ...over,
  };
}

/** Deterministic noise in [0, 1). */
const noise = (k: number) => ((Math.sin(k * 12.9898) * 43758.5453) % 1 + 1) % 1;

/** `n` conversations, newest first, spread round `centres` (ms) with a spread of `spread` ms. */
function busy(n: number, centres: number[], spread: number, vendors = ['anthropic', 'anthropic', 'openai', 'google']): Item[] {
  return Array.from({ length: n }, (_, k) => item(
    `b${String(k).padStart(4, '0')}`, centres[k % centres.length]! + (noise(k) - 0.5) * spread, vendors[k % vendors.length]!, [500, 2000, 8000, 60000][k % 4]!,
  )).sort((a, b) => b.at - a.at);
}

/** A swarm: a parent and `kids` sub-agents spawned a minute apart after it. */
function swarm(id: string, at: number, kids: number, vendor = 'anthropic'): Item[] {
  return [
    item(id, at, vendor, 90_000),
    ...Array.from({ length: kids }, (_, k) => item(`${id}k${k}`, at + (k + 1) * 60_000, vendor, [500, 2000, 8000][k % 3]!, { parent: id, kin: 'subagent' })),
  ];
}

function lay(items: Item[], over: Partial<TableInput> = {}) {
  const sorted = [...items].sort((a, b) => b.at - a.at);
  const table = layoutTable({
    width: 1440, height: 900, committed: 0, drafting: false, items: sorted, band: sorted.map(() => 0), openId: '', arrange: 'when', offset: 0, epoch: NOW, ...over,
  });
  const g = targetsFor(table.seq)!;
  const field: number[] = [];
  for (let i = 0; i < g.n; i++) if (g.f[i]! & FIELD) field.push(i);
  return { table, g, items: sorted, field, top: table.geo.fieldY, floor: table.geo.fieldY + table.geo.fieldH };
}

/** Where a conversation's start falls on the clock. */
const timeX = (g: Targets, at: number) => g.clock!.x0 + ((at - g.clock!.t0) / (g.clock!.t1 - g.clock!.t0)) * (g.clock!.x1 - g.clock!.x0);
const gapOf = (g: Targets, a: number, b: number) => Math.hypot(g.x[a]! - g.x[b]!, g.y[a]! - g.y[b]!) - g.r[a]! - g.r[b]!;
const strandOf = (g: Targets, i: number) => Array.from(g.strand.slice(g.strandStart[g.strandOf[i]!]!, g.strandStart[g.strandOf[i]! + 1]!));

group('mounds at a normal count', () => {
  test('beads never touch: every pair keeps a gap, at any density, at the scale chosen', () => {
    for (const n of [60, 400, NORMAL]) {
      const { g, field } = lay(busy(n, [NOW - 3 * DAY, NOW - DAY, NOW - 10 * DAY], 8 * HOUR));
      expect(g.beads).toBe(true);
      for (let a = 0; a < field.length; a++) for (let b = a + 1; b < field.length; b++) expect(gapOf(g, field[a]!, field[b]!)).toBeGreaterThan(0);
    }
  });

  test('the tallest crest fits under the band with air above; a crowded field shrinks the beads, never below half', () => {
    for (const n of [80, 500, NORMAL]) {
      // All within two hours of three weeks (the clock refits to what is kept): the tallest pile a normal count can make.
      const anchors = [item('first', NOW - 21 * DAY), item('last', NOW)];
      const { g, field, top, floor } = lay([...busy(n - 2, [NOW - 2 * DAY], 2 * HOUR), ...anchors]);
      for (const i of field) {
        // Diamonds' tips reach 1.2 r.
        expect(g.y[i]! - g.r[i]! * (g.f[i]! & DIAMOND ? 1.2 : 1)).toBeGreaterThanOrEqual(top + CREST_AIR - 0.01);
        expect(g.y[i]! + g.r[i]!).toBeLessThanOrEqual(floor);
      }
      const scale = Math.max(...field.map((i) => g.r[i]!)) * 2 / BEADS[3];
      expect(scale).toBeGreaterThanOrEqual(BEAD_MIN_SCALE - 1e-6);
      if (n === 80) expect(scale).toBe(1);
      if (n === NORMAL) expect(scale).toBeLessThan(1);
      // One scale for all: every bead is its class's size at that scale.
      for (const i of field) expect((BEADS as readonly number[]).includes(Math.round((g.r[i]! * 2 / scale) * 100) / 100)).toBe(true);
    }
  });

  test('x is time: a sparse field rests on the floor, each bead at its own minute', () => {
    const items = Array.from({ length: 30 }, (_, k) => item(`s${k}`, NOW - k * DAY));
    const { g, items: sorted, field, floor } = lay(items);
    for (const i of field) {
      expect(Math.abs(g.x[i]! - timeX(g, sorted[i]!.at))).toBeLessThanOrEqual(1);
      expect(floor - (g.y[i]! + g.r[i]!)).toBeLessThan(1.5);
    }
  });

  test('a busy hour is a mound, not a column: a rounded crest, flanks at an angle of repose', () => {
    const { g, field, floor } = lay(busy(240, [NOW - 2 * DAY], HOUR / 2, ['anthropic']));
    const xs = field.map((i) => g.x[i]!), height = Math.max(...field.map((i) => floor - g.y[i]!));
    const width = Math.max(...xs) - Math.min(...xs);
    // Wider than it is tall, though every bead started within half an hour (about 1 px of the clock).
    expect(width).toBeGreaterThan(1.4 * height);
    // No column: the crest is never a stack of beads one over another.
    const crest = field.reduce((a, b) => (g.y[a]! < g.y[b]! ? a : b));
    expect(field.filter((i) => Math.abs(g.x[i]! - g.x[crest]!) < 1).length).toBeLessThanOrEqual(3);
    // Rounded: the top tenth of the height spans more than one bead.
    const cap = field.filter((i) => floor - g.y[i]! > 0.9 * height);
    expect(Math.max(...cap.map((i) => g.x[i]!)) - Math.min(...cap.map((i) => g.x[i]!)) + 0.001).toBeGreaterThan(0);
  });

  test('no lattice: beads of one size never stand one over another in columns', () => {
    const items = Array.from({ length: 150 }, (_, k) => item(`e${k}`, NOW - DAY + (noise(k) - 0.5) * 3 * HOUR, 'anthropic', 1000)).sort((a, b) => b.at - a.at);
    const { g, field } = lay(items);
    // A grid stacks nearly every bead straight over the one below; a pour nests each in a pocket.
    let over = 0;
    for (const a of field) for (const b of field) if (a !== b && Math.abs(g.x[a]! - g.x[b]!) < 1.5 && g.y[a]! < g.y[b]! && g.y[b]! - g.y[a]! < 2.5 * g.r[a]! + BEAD_GAP + GAP_JITTER) over++;
    expect(over).toBeLessThan(field.length * 0.1);
    expect(new Set(field.map((i) => Math.round(g.x[i]!))).size).toBeGreaterThan(field.length / 4);
  });

  test('labs lie commonest lowest', () => {
    const { g, items, field } = lay(busy(300, [NOW - 2 * DAY], 6 * HOUR, ['anthropic', 'anthropic', 'anthropic', 'openai', 'openai', 'google']));
    const mean = (v: string) => { const of = field.filter((i) => items[i]!.vendor === v); return of.reduce((s, i) => s + g.y[i]!, 0) / of.length; };
    expect(mean('anthropic')).toBeGreaterThan(mean('openai'));
    expect(mean('openai')).toBeGreaterThan(mean('google'));
  });

  test('the same corpus pours the same, whatever array it arrives in', () => {
    const items = [...busy(300, [NOW - 2 * DAY, NOW - 5 * DAY], 12 * HOUR), ...swarm('p', NOW - 2 * DAY, 20)];
    const a = lay(items), b = lay(items.map((c) => ({ ...c })));
    for (let i = 0; i < a.items.length; i++) {
      expect(b.g.x[i]).toBe(a.g.x[i]!);
      expect(b.g.y[i]).toBe(a.g.y[i]!);
    }
  });
});

group('a swarm at a normal count', () => {
  const field = () => [...busy(160, [NOW - 2 * DAY], 8 * HOUR), ...swarm('big', NOW - 2 * DAY, 38), ...swarm('small', NOW - 6 * DAY, 2)];

  test('is a bunch: its parent at the foot, its children clinging round and above it, rounded, wider at the base', () => {
    const { g, items } = lay(field());
    const p = items.findIndex((c) => c.id === 'big');
    const bunch = strandOf(g, p);
    expect(bunch).toHaveLength(39);
    expect(bunch[0]).toBe(p);
    // At the foot: nothing of its swarm rests lower.
    expect(Math.max(...bunch.map((i) => g.y[i]! + g.r[i]!))).toBeLessThanOrEqual(g.y[p]! + g.r[p]! + 1);
    // One lump: every child within a gap of another bead of its swarm.
    for (const i of bunch.slice(1)) expect(Math.min(...bunch.filter((o) => o !== i).map((o) => gapOf(g, i, o)))).toBeLessThan(BEAD_GAP + GAP_JITTER + 1);
    // Tapered: the lowest quarter of its height is wider than the highest quarter.
    const lo = Math.min(...bunch.map((i) => g.y[i]!)), hi = Math.max(...bunch.map((i) => g.y[i]!));
    const span = (sel: number[]) => Math.max(...sel.map((i) => g.x[i]!)) - Math.min(...sel.map((i) => g.x[i]!));
    expect(span(bunch.filter((i) => g.y[i]! > hi - (hi - lo) / 4))).toBeGreaterThan(span(bunch.filter((i) => g.y[i]! < lo + (hi - lo) / 4)));
    // Not a ribbon: far more than three columns.
    expect(new Set(bunch.map((i) => Math.round(g.x[i]!))).size).toBeGreaterThan(12);
  });

  test('keeps a breath of air round it: nothing else comes nearer than its air', () => {
    const { g, items, field: all } = lay(field());
    const p = items.findIndex((c) => c.id === 'big');
    const bunch = new Set(strandOf(g, p));
    for (const i of bunch) for (const o of all) if (!bunch.has(o)) expect(gapOf(g, i, o)).toBeGreaterThan(BEAD_GAP + SWARM_AIR - GAP_JITTER / 2 - 1.5);
  });

  test('stays near its time: beside a busy mound of its own minute, within a few bunch-widths; alone, on it', () => {
    const { g, items } = lay(field());
    const p = items.findIndex((c) => c.id === 'big');
    const bunch = strandOf(g, p), width = Math.max(...bunch.map((i) => g.x[i]!)) - Math.min(...bunch.map((i) => g.x[i]!));
    // It would rather stand at the mound's foot than on its crest (REPOSE_BUNCH), so it moves aside.
    expect(Math.abs(g.x[p]! - timeX(g, items[p]!.at))).toBeLessThan(3 * width);
    // Alone, it stands on its minute.
    const alone = lay(swarm('solo', NOW - 2 * DAY, 20));
    const q = alone.items.findIndex((c) => c.id === 'solo');
    expect(Math.abs(alone.g.x[q]! - timeX(alone.g, alone.items[q]!.at))).toBeLessThanOrEqual(1);
  });

  test('threads root first, then its children in spawn order; a lone bead has no thread', () => {
    const { g, items } = lay(field());
    const p = items.findIndex((c) => c.id === 'small');
    expect(strandOf(g, p).map((i) => items[i]!.id)).toEqual(['small', 'smallk0', 'smallk1']);
    const lone = items.findIndex((c) => c.id.startsWith('b'));
    expect(g.strandOf[lone]).toBe(-1);
    expect(BUNCH).toBeGreaterThan(3);
  });

  test('on the plate a swarm is threaded too (for flight), root first, children by start', () => {
    const items = [...busy(100, [NOW - 2 * DAY], 8 * HOUR), ...swarm('pl', NOW - 2 * DAY, 6)];
    const { g, items: sorted } = lay(items, { arrange: 'plate' });
    const p = sorted.findIndex((c) => c.id === 'pl');
    const strand = strandOf(g, p).map((i) => sorted[i]!.id);
    expect(strand).toEqual(['pl', ...Array.from({ length: 6 }, (_, k) => `plk${k}`)]);
    // The comb is the plate's device at rest; at a normal count it is drawn only when lit.
    expect(Array.from(g.tethers)).toEqual([]);
  });
});
