// How the grains get from one answer to the next, as they are drawn: MOTION.md, "The field" and "Reduced motion".
import { beforeEach, describe as group, expect, test } from 'bun:test';
import { readFileSync } from 'node:fs';
import { DIAMOND, FIELD, WEAVE, type Screen, type Targets } from '../lib/field/store';
import { massOf } from '../lib/field/sim';
import { fieldLandings, fieldProbe } from '../lib/field/sources';
import { paint } from '../lib/field/palette';
import { Stage, forget, stones, type Drawn } from './field-canvas';
import { DAY, all, floorOf, holding, isMerged, lay, noise, place, range, withSwarms, world } from './field-kit';

beforeEach(forget);

const FRAME = 1000 / 60;
/** A stage at rest on `t`: what was there before the flight in question. */
const at = (t: Targets, o: ConstructorParameters<typeof Stage>[0] = {}) => { const s = new Stage(o); s.show(t); s.rest(); return s; };
/** One grain's path to `t`: where it is drawn at each frame. */
function path(s: Stage, t: Targets, frames = 90): Drawn[] {
  s.show(t);
  return range(0, frames).map(() => { s.frame(); return s.grains()[0]!; });
}
const one = (x: number, y: number, over: Partial<Targets> = {}, mass = 1) => place(1, () => [x, y], { fieldY: 74, fieldH: 700, ...over }, () => mass);

group('every conversation, in flight and at rest', () => {
  test('is drawn once in every frame, never under the floor, and comes to rest exactly where the layout has it', () => {
    const items = withSwarms(world(400, { every: DAY / 12 }), 6, 5);
    const answers: [string, Targets][] = [
      ['commit', holding(items, [20], { stack: 'm0' }).t], ['type', holding(items, [20, 12], { drafting: true }).t], ['commit again', holding(items, [20, 30]).t], ['arrange', holding(items, [20, 30], { arrange: 'plate' }).t],
      ['turn over', holding(items, [35, 5], { arrange: 'plate', stack: '-m0|m1' }).t], ['arrange by where', holding(items, [35, 5], { arrange: 'ws', stack: '-m0|m1' }).t], ['lift', lay(items, { arrange: 'ws' }).t],
    ];
    const s = at(lay(items).t);
    for (const [name, t] of answers) {
      let least = Infinity, most = 0, lowest = 0;
      s.show(t);
      s.rest(() => { const g = s.grains(); least = Math.min(least, g.length); most = Math.max(most, g.length); lowest = Math.max(lowest, ...g.map((o) => o.y + (o.shape === 'circle' ? o.r : 0))); });
      expect([name, least, most, lowest <= floorOf(t) + 0.01]).toEqual([name, items.length, items.length, true]);
      expect([name, stones(s.fly).length]).toEqual([name, 0]);
      // A rest that moves by half a pixel or less is not flown to.
      const drawn = stones(s.still);
      expect([name, all(t).filter((i) => !drawn.some((o) => Math.hypot(o.x - t.x[i]!, o.y - t.y[i]!) < 0.71 && Math.abs(o.r - t.r[i]! * (o.shape === 'diamond' ? 1.2 : 1)) < 0.01))]).toEqual([name, []]);
    }
  });

  test('of a dense pan too: those that lie in a layer are drawn only while they fly, the rest once at rest, wide and on the strip', () => {
    const items = world(3000, { every: DAY / 60 });
    for (const width of [1440, 390]) {
      forget();
      const s = at(lay(items, { width }).t);
      for (const over of [{ arrange: width === 390 ? 'when' : 'ws' }, {}]) {
        const t = holding(items, [500], { width, ...over }).t, alone = all(t).filter((i) => !isMerged(t, i) && t.a[i]! > 0);
        s.show(t); s.rest();
        const drawn = s.grains();
        expect([width, over, drawn.length]).toEqual([width, over, alone.length]);
        const spots = new Set(drawn.map((o) => `${Math.round(o.x)},${Math.round(o.y)}`));
        expect(alone.filter((i) => ![0, 1, -1].some((dx) => [0, 1, -1].some((dy) => spots.has(`${Math.round(t.x[i]!) + dx},${Math.round(t.y[i]!) + dy}`))))).toEqual([]);
      }
    }
  });

  test('is drawn also when thousands fly at once: diamonds as squares, no streaks, no long path; under that none is spared', () => {
    const flock = (n: number, moved: number) => {
      forget();
      const lay = (y: number) => place(n, (i) => [100 + (i % 1200), i < moved ? y : 200], { stack: `${y}` }), s = new Stage();
      const flags = (t: Targets) => { t.f.fill(FIELD | DIAMOND); return t; };
      s.show(flags(lay(200))); s.rest();
      s.show(flags(lay(120))); s.frame();
      const was = s.fly.steps; s.frame();
      const drawn = stones(s.fly).length, steps = s.fly.steps - was, streaks = s.fly.marks.filter((m) => m.shape === 'line' && m.how === 'stroke' && m.points.length === 2 && paint(false).streak.includes(m.ink)).length;
      return { drawn, diamonds: stones(s.fly).filter((o) => o.shape === 'diamond').length, steps, streaks };
    };
    const big = flock(3000, 2600), small = flock(1000, 600);
    expect([big.drawn, big.diamonds, big.streaks, big.steps < 100]).toEqual([2600, 0, 0, true]);
    expect([small.drawn, small.diamonds, small.streaks]).toEqual([600, 600, 600]);
  });
});

group('nothing is drawn at rest', () => {
  test('once the last grain lands no layer asks for a frame or paints one, whatever the hand does over it; a flight repaints the still layer once', () => {
    const items = world(500, { every: DAY / 15 }), s = at(lay(items).t);
    for (const over of [{ arrange: 'plate' }, {}, { arrange: 'by' }]) {
      let clears = 0, had = s.still.marks;
      s.show(holding(items, [200], over).t);
      expect(s.rest(() => { if (s.still.marks !== had) { clears++; had = s.still.marks; } })).toBeLessThan(1400);
      expect(clears).toBeLessThanOrEqual(2);
      expect(s.asking).toBe(false);
      const { still, fly } = s, before = [still.ops, fly.ops];
      for (let x = 500; x < 900; x += 40) { s.show(null, { px: x, py: 150 }); s.rest(); }
      s.show(null, { px: -1, py: -1 }); s.rest();
      expect([still.ops, fly.ops]).toEqual(before);
    }
  });

  test('the page asks for it as this stage does: the pointer goes to the fly layer only for a drag or a swarm past the loupe, and each canvas is the stage\'s height, not one of its own', () => {
    const page = readFileSync(new URL('../app.contract', import.meta.url), 'utf8');
    for (const [call, box] of [['fieldStill(sieve.fieldSeq, still)', 'width=geo.width'], ['fieldFly(sieve.fieldSeq, still, flyX, flyY, down, bx, selId, hot, ghost, openId, ', 'width=geo.width'], ['fieldLoupe(sieve.fieldSeq, still, px, py, loupeX, selId, hot, down)', 'width=480']]) {
      const at = page.indexOf(`canvas surface=${call}`), lines = page.slice(at, page.indexOf('pointer-events', at));
      // Without min-height Exact gives a canvas the height of its own 2:1 bitmap.
      expect([call, at > 0, lines.includes(`${box} height=geo.stageH min-height=0`)]).toEqual([call, true, true]);
    }
    expect(page).toContain('derive flyX = down or lens.spill ? px : -1');
  });

  test('only what moved flies: the others stay on the still layer', () => {
    const s = at(place(100, (i) => [200 + i * 9, 200]));
    s.show(place(100, (i) => [200 + i * 9, i < 10 ? 120 : 200], { draft: 'x' })); s.frame();
    expect([stones(s.fly).length, stones(s.still).length]).toEqual([10, 90]);
  });
});

group('arriving at once', () => {
  const items = world(1500, { every: DAY / 40 });
  /** The next answer's grains and its horizon as they stand on the canvas after `ms`. */
  const after = (s: Stage, t: Targets, ms: number) => { s.show(t); s.frame(ms); return [stones(s.fly).length, s.fly.marks.some((m) => m.shape === 'curve' && m.how === 'fill'), stones(s.still).length]; };
  test('with reduced motion, and when the window is resized, the first frame is the last: grains, screens and strata', () => {
    for (const [o, over] of [[{ reduced: true }, {}], [{}, { width: 1300 }]] as const) {
      forget();
      const s = at(lay(items).t, o), t = holding(items, [100], over).t;
      expect([o, ...after(s, t, FRAME), s.asking]).toEqual([o, 0, false, all(t).filter((i) => !isMerged(t, i)).length, false]);
    }
  });

  test('a tab that comes back a second later finds the grains landed; a stalled frame moves them on by no more than three', () => {
    const off = () => { forget(); const s = at(one(100, 600, { stack: 'a' })); return { s, end: one(1000, 600) }; };
    const gone = off(); gone.s.show(gone.end); gone.s.frame(); gone.s.frame(1200);
    expect(gone.s.grains().map((g) => [g.x, g.y])).toEqual([[1000, 600]]);
    const { s, end } = off(); s.show(end); range(0, 4).forEach(() => s.frame());
    s.frame(400);
    const stalled = s.grains()[0]!.x, steady = off(), even = path(steady.s, steady.end, 8).map((g) => g.x);
    expect(Math.abs(stalled - even[6]!)).toBeLessThan(2);
    expect(even[7]! - even[6]!).toBeGreaterThan(10);
  });
});

group('a flight is weighed', () => {
  /** A lift over 900 px: how high it goes, when it is within 2 px and stays, and when the field is at rest (ms). */
  const lift = (cost: number | null) => {
    forget();
    const m = massOf(cost), s = at(one(100, 600, { stack: 'a' }, m)), p: Drawn[] = [];
    s.show(one(1000, 600, {}, m));
    const rests = s.rest(() => p.push(s.grains()[0]!)), off = p.map((g) => Math.hypot(g.x - 1000, g.y - 600) >= 2);
    return { rise: 600 - Math.min(...p.map((g) => g.y)), lands: (off.lastIndexOf(true) + 2) * FRAME, rests };
  };
  test('as MOTION.md has it: a free one goes about 120 px up and lands in about a third of a second, a $20 one about 66, the dearest lowest and last', () => {
    const flights = [null, 1, 20, 1000].map(lift), [free, dollar, twenty, dear] = flights as [ReturnType<typeof lift>, ReturnType<typeof lift>, ReturnType<typeof lift>, ReturnType<typeof lift>];
    expect([free.rise > 105, free.rise < 135, twenty.rise > 55, twenty.rise < 78]).toEqual([true, true, true, true]);
    expect([free.rise > dollar.rise, dollar.rise > twenty.rise, twenty.rise > dear.rise]).toEqual([true, true, true]);
    expect([free.lands >= 290, free.lands <= 360, dear.lands <= 660]).toEqual([true, true, true]);
    expect([free.lands < dollar.lands, dollar.lands < twenty.lands, twenty.lands < dear.lands]).toEqual([true, true, true]);
    for (const f of flights) expect([f.rests - f.lands <= 200, f.rests <= 820]).toEqual([true, true]);
  });

  test('what was done sets how hard they are tossed: a lift or a turn whole, a letter or a brush half, arranging and committing less, opening not at all', () => {
    const rise = (from: Partial<Targets>, to: Partial<Targets>) => { forget(); return 600 - Math.min(...path(at(one(100, 600, from)), one(1000, 600, to)).map((g) => g.y)); };
    const lift = rise({ stack: 'a' }, { stack: '' });
    expect(rise({ stack: 'a' }, { stack: '-a' })).toBeCloseTo(lift, 6);
    for (const [name, from, to, share] of [['letter', {}, { draft: 'x' }, 0.5], ['brush', {}, { draft: 'on:2026-11-01..2026-11-03' }, 0.5], ['arrange', {}, { arrange: 'plate' }, 0.35], ['commit', { stack: 'a' }, { stack: 'a|b' }, 0.25], ['open', {}, { openId: 'g0' }, 0], ['close', { openId: 'g0' }, {}, 0]] as const) {
      expect([name, Math.abs(rise(from, to) / lift - share) < 0.03]).toEqual([name, true]);
    }
  });

  test('a new answer turns a grain without stopping it, and typing on does not toss it again', () => {
    const s = at(one(100, 600, { stack: 'a' })), before = path(s, one(1000, 600), 6), [was, here] = [before[4]!, before[5]!];
    // Its new rest is where it is, so only the speed it has moves it on.
    const next = path(s, one(here.x, here.y, { draft: 'x' }), 1)[0]!;
    expect([(next.x - here.x) / (here.x - was.x) > 0.5, Math.abs(next.y - here.y - (here.y - was.y)) < 20]).toEqual([true, true]);
  });

  test('the first answer pours from the hopper, the oldest first, over half a second', () => {
    const s = new Stage(), seen = new Map<number, number>();
    s.show(place(10, (i) => [500 + i * 20, 200], { hopperX: 28, hopperY: 144 }));
    let from: Drawn | undefined;
    s.rest(() => { const n = s.grains().length; from ??= s.grains()[0]; if (!seen.has(n)) seen.set(n, s.now); });
    expect(Math.hypot(from!.x - 28, from!.y - 144)).toBeLessThan(120);
    expect(seen.get(10)! - seen.get(1)!).toBeGreaterThan(400);
    expect(s.grains()).toHaveLength(10);
    forget();
    const p = new Stage(); p.show(place(2, (i) => [i === 1 ? 300 : 1200, 200], { hopperX: 700 }));
    while (p.grains().length === 0) p.frame();
    p.frame(); p.frame();
    expect(p.grains()[0]!.x).toBeLessThan(700); // The second of two, newest first, is the older.
  });

  test('a corpus that grows leaves those already there where they are', () => {
    const s = at(place(40, (i) => [200 + i * 9, 200]));
    s.show(place(400, (i) => [200 + i * 3 + (i < 40 ? i * 6 : 0), 200])); s.frame();
    const xs = s.grains().map((g) => Math.round(g.x));
    expect(range(0, 40).filter((i) => !xs.includes(200 + i * 9))).toEqual([]);
  });
});

test('a newer corpus leaves every conversation where it is, moving or still, and takes it on from there; what is new falls from the hopper, what is gone is gone', () => {
  // A grain is known on the canvas by its radius.
  const radius = (id: number) => 2 + id / 100, spot = (id: number): [number, number] => [100 + noise(id, 1) * 1200, 90 + noise(id, 2) * 110];
  const list = (ids: number[], at: (id: number) => [number, number], stack: string) => { const t = place(ids.length, (k) => at(ids[k]!), { ids: ids.map((id) => `g${id}`), stack }); ids.forEach((id, k) => { t.r[k] = radius(id); }); return t; };
  for (let round = 0; round < 20; round++) {
    forget();
    const some = (salt: number) => range(0, 60).filter((id) => noise(id, 10 * round + salt) < 0.7), old = some(1), now = some(2).reverse(), s = new Stage();
    const drawn = () => new Map(s.grains().map((g) => [Math.round((g.r - 2) * 100), g]));
    s.show(list(old, (id) => (id % 3 ? spot(id) : [spot(id)[0], 200]), 'a')); s.rest();
    s.show(list(old, spot, '')); range(0, 6).forEach(() => s.frame());
    const last = drawn(); s.frame();
    const before = drawn();
    s.show(list(now, spot, '')); s.frame(0);
    for (const [id, g] of drawn()) { const was = before.get(id); expect([round, id, was && Math.hypot(g.x - was.x, g.y - was.y) < 0.01]).toEqual([round, id, true]); }
    expect(old.filter((id) => now.includes(id) && !drawn().has(id))).toEqual([]);
    s.frame();
    // Its next step is as its last one was: 16 ms of flight changes a speed little.
    for (const [id, g] of drawn()) { const a = last.get(id), b = before.get(id); if (a && b) expect([round, id, Math.hypot(g.x - 2 * b.x + a.x, g.y - 2 * b.y + a.y) < 6]).toEqual([round, id, true]); }
    const first = new Map(drawn());
    s.rest(() => { for (const [id, g] of drawn()) if (!first.has(id)) first.set(id, g); });
    for (const id of now) if (!before.has(id)) expect([round, id, Math.hypot(first.get(id)!.x - 28, first.get(id)!.y - 144) < 250]).toEqual([round, id, true]);
    const rest = drawn();
    expect([...rest.keys()].sort((a, b) => a - b)).toEqual([...now].sort((a, b) => a - b));
    for (const [id, g] of rest) expect([id, Math.hypot(g.x - spot(id)[0], g.y - spot(id)[1]) < 0.71]).toEqual([id, true]);
  }
});

group('the screens', () => {
  const screen = (x: number): Screen => ({ key: 'in:x', x, weave: WEAVE.time, spacing: 6, negate: false, draft: false, empty: false });
  /** The fin's left edge as drawn: where it stands at the top, and how far it bows. */
  const edge = (s: Stage) => {
    const line = s.fly.marks.find((m) => m.how === 'stroke' && m.shape === 'line' && m.points.length > 8);
    if (!line) return null;
    const xs = line.points.map((p) => p[0] - 0.5);
    return { x: xs[0]!, bow: Math.max(...xs.map((x) => Math.abs(x - xs[0]!))) };
  };
  test('ride with their bay, bow a little where grains pass and come to rest; one that is lifted goes', () => {
    const s = at(place(40, (i) => [100, 80 + 3 * i], { screens: [screen(200)], stack: 'in:x' }));
    s.show(place(40, (i) => [600, 80 + 3 * i], { screens: [screen(300)], stack: 'in:x|y' }));
    const xs: number[] = []; let bow = 0;
    s.rest(() => { const e = edge(s)!; xs.push(e.x); bow = Math.max(bow, e.bow); });
    expect([xs[0]! < 240, xs.every((x, k) => k === 0 || x >= xs[k - 1]! - 1e-3), xs.at(-1)]).toEqual([true, true, 300]);
    expect([bow > 0.2, bow <= 3]).toEqual([true, true]);
    expect(edge(s)!.bow).toBe(0);
    s.show(place(40, (i) => [600, 80 + 3 * i], { screens: [], stack: '' })); s.rest();
    expect(edge(s)).toBeNull();
  });
});

group('the strata', () => {
  test('grow from the last answer\'s shape into the next one\'s over 460 ms, a new one from the floor, and are then laid on the still layer', () => {
    const items = world(3000, { every: DAY / 60 }), a = holding(items, [0]).t, b = holding(items, [1200]).t, bay = b.bays[0]!;
    const bodies = (s: Stage, layer: 'still' | 'fly') => s[layer].marks.filter((m) => m.shape === 'curve' && m.how === 'fill');
    /** How high the strata drawn on a layer stand at x. */
    const height = (s: Stage, layer: 'still' | 'fly', x: number) => floorOf(b) - Math.min(floorOf(b), ...bodies(s, layer).flatMap((m) => m.points.filter((p) => Math.abs(p[0] - x) <= 2).map((p) => p[1])));
    const s = at(a), here = range(0, 60).map((k) => 460 + 15 * k), from = here.map((x) => height(s, 'still', x)), grown: number[] = [], shapes: number[][] = [];
    s.show(b);
    s.rest(() => { if (bodies(s, 'fly').length) { shapes.push(here.map((x) => height(s, 'fly', x))); grown.push(height(s, 'fly', bay.x1 - 8)); } });
    const to = here.map((x) => height(s, 'still', x)), far = (a: number[], b: number[]) => a.reduce((sum, v, k) => sum + Math.abs(v - b[k]!), 0);
    expect(shapes.length * FRAME).toBeCloseTo(460, -2);
    expect(far(from, to)).toBeGreaterThan(50);
    expect(far(shapes[0]!, from)).toBeLessThan(0.7 * far(from, to));
    expect(far(shapes.at(-1)!, to)).toBeLessThan(0.02 * far(from, to));
    expect([grown[0]! < 0.4 * height(s, 'still', bay.x1 - 8), grown.every((h, k) => k === 0 || h >= grown[k - 1]! - 0.01)]).toEqual([true, true]);
  });
});

group('the sound of a landing', () => {
  const hitsOf = (t: Targets) => (fieldLandings([t.seq], {} as never, {} as never) as { hits: { src: string; dt: number; gain: number; rate: number; pan: number }[] }).hits;
  test('comes when the grain lands, as heavy as it is, from where it lands', () => {
    for (const [cost, src] of [[null, 'grain-a'], [2, 'grain-b'], [1000, 'grain-c']] as const) {
      forget();
      const m = massOf(cost), s = at(one(100, 600, { stack: 'a' }, m)), t = one(1000, 600, {}, m), [hit, ...more] = hitsOf(t);
      const far = path(s, t).map((g) => Math.hypot(g.x - 1000, g.y - 600) >= 2), touches = (far.indexOf(false) + 1) * FRAME, stays = (far.lastIndexOf(true) + 2) * FRAME;
      expect(more).toEqual([]);
      expect([cost, hit!.src, hit!.dt > touches - 20, hit!.dt < stays + 20]).toEqual([cost, `assets/sounds/${src}.wav`, true, true]);
      expect(hit!.pan).toBeCloseTo((1000 / 1440) * 1.6 - 0.8, 2);
    }
  });

  test('is of the twelve heaviest at most, four to a frame, and only of what was done on purpose', () => {
    const swarm = (x: number, over: Partial<Targets>) => place(60, (i) => [x + (i * 7) % 60, 150 + i], over, (i) => 1 + (i % 6));
    const s = at(swarm(100, { stack: 'q' })), hits = hitsOf(swarm(900, {}));
    expect(hits.length).toBeGreaterThan(4);
    expect(hits.length).toBeLessThanOrEqual(12);
    expect(new Set(hits.map((h) => h.src))).toEqual(new Set(['assets/sounds/grain-c.wav']));
    const frames = new Map<number, number>();
    for (const h of hits) frames.set(Math.floor(h.dt / 16.7), (frames.get(Math.floor(h.dt / 16.7)) ?? 0) + 1);
    expect(Math.max(...frames.values())).toBeLessThanOrEqual(4);
    for (const quiet of [{ stack: 'q', draft: 'x' }, { stack: 'q', openId: 'g3' }]) expect(hitsOf(swarm(900, quiet))).toEqual([]);
    void s;
  });

  test('is not heard while the hand types a draft of several filters, and is when Return stands them or a press adds one', () => {
    const swarm = (x: number, over: Partial<Targets>) => place(20, (i) => [x + (i * 7) % 60, 150 + i], over);
    const heard = (from: Partial<Targets>, to: Partial<Targets>) => { forget(); const s = at(swarm(100, from)), n = hitsOf(swarm(900, to)).length; void s; return n > 0; };
    const one = { stack: '', draft: 'migration' }, two = { stack: 'migration', draft: 'in:s' };
    expect([heard(one, two), heard(two, one), heard({ stack: '', draft: 'mig' }, two), heard(two, { stack: '', draft: '' })]).toEqual([false, false, false, false]);
    expect([heard(two, { stack: 'migration|in:siftd', draft: '' }), heard(one, { stack: 'migration', draft: '' }), heard(one, { stack: 'in:siftd', draft: 'migration' }), heard({ stack: 'a|b' }, { stack: 'a' })]).toEqual([true, true, true, true]);
  });
});

test('the probe says what the draw knows, for the journeys', () => {
  const items = world(900), { t } = holding(items, [10, 50]);
  at(t);
  expect(fieldProbe([0], {} as never, {} as never)).toMatchObject({ n: 900, awake: 0, animating: false, seq: t.seq, horizon: false, bays: '0:beads:10,1:strata:50' });
});
