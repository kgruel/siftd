import { beforeEach, describe as group, expect, test } from 'bun:test';
import { readFileSync } from 'node:fs';
import { DARK, LIGHT, TOKENS, darkFromInk } from '../lib/field/palette';
import { FIELD, blankTargets, keepTargets, resetTargets, type Targets } from '../lib/field/store';
import { H, J, MAX_DT, S, TOSS, landAll, massOf, resetSim, retarget, step, triggerOf, wires } from '../lib/field/sim';
import { minorFor, snapSpan, spanToken, ticksOf, xOf } from '../lib/field/clock';
import { distort, pick, resetLens } from '../lib/field/lens';
import { buildGrid } from '../lib/field/grid';
import { drawField } from '../lib/field';
import { resetDraw } from '../lib/field/draw';
import { fieldLandings, fieldProbe, took } from '../lib/field/sources';
import { parseRange } from '../lib/mesh';

const DAY = 86_400_000;

function targets(n: number, at: (i: number) => [number, number], over: Partial<Targets> = {}, mass: (i: number) => number = () => 1): Targets {
  const t = blankTargets(n);
  for (let i = 0; i < n; i++) {
    const [x, y] = at(i);
    t.x[i] = x; t.y[i] = y; t.r[i] = 2; t.a[i] = 1; t.mass[i] = mass(i); t.f[i] = FIELD;
  }
  t.ids = Array.from({ length: n }, (_, i) => `g${i}`);
  t.width = 1440; t.height = 900; t.fieldY = 128; t.fieldH = 160;
  Object.assign(t, over);
  keepTargets(t);
  return t;
}

beforeEach(() => { resetSim(); resetTargets(); resetLens(); resetDraw(); });

group('the palette', () => {
  test('is app.tamber\'s, light and dark', () => {
    const tamber = readFileSync(new URL('../app.tamber', import.meta.url), 'utf8');
    for (const token of TOKENS) {
      const m = new RegExp(`^\\s*${token.replace('.', '\\.')} = light-dark\\((#[0-9a-f]{6}), (#[0-9a-f]{6})\\)`, 'm').exec(tamber);
      expect(m, token).not.toBeNull();
      expect([LIGHT[token], DARK[token]]).toEqual([m![1]!, m![2]!]);
    }
  });
  test('the scheme is read from the ink', () => {
    expect(darkFromInk(LIGHT.ink)).toBe(false);
    expect(darkFromInk(DARK.ink)).toBe(true);
    expect(darkFromInk('rgb(234, 240, 246)')).toBe(true);
  });
});

group('flight', () => {
  test('mass is cost: 1 free or unpriced, 2 at $1, 3.3 at $20, 5 at $1,000', () => {
    expect(massOf(null)).toBe(1);
    expect(massOf(0)).toBe(1);
    expect(massOf(0.9)).toBeCloseTo(2, 2);
    expect(massOf(20)).toBeCloseTo(3.3, 1);
    expect(massOf(1000)).toBeCloseTo(5, 1);
  });

  function lift(m: number) {
    resetSim(); resetTargets();
    const a = targets(1, () => [0, 500], { stack: 'a' }, () => m);
    retarget(a, true, 0);
    const b = targets(1, () => [900, 500], { stack: '' }, () => m);
    expect(triggerOf(a, b)).toBe('lift');
    retarget(b, false, 0);
    let apex = 500, within = -1, asleep = -1;
    for (let ms = 0; ms <= 2000; ms += 1000 / 60) {
      step(ms);
      apex = Math.min(apex, S.y[0]!);
      const near = Math.abs(S.x[0]! - 900) < 2 && Math.abs(S.y[0]! - 500) < 2;
      if (near && within < 0) within = ms;
      if (!near) within = -1;
      if (asleep < 0 && S.awakeN === 0) asleep = ms;
    }
    return { rise: 500 - apex, within, asleep };
  }

  test('a toss lofts the free about 120 px and a $20 stone about 66; the free land first', () => {
    const free = lift(1), twenty = lift(massOf(20)), dear = lift(massOf(1000));
    expect(free.rise).toBeGreaterThan(105);
    expect(free.rise).toBeLessThan(135);
    expect(twenty.rise).toBeGreaterThan(55);
    expect(twenty.rise).toBeLessThan(78);
    expect(dear.rise).toBeLessThan(twenty.rise);
  });

  test('a full-toss 900 px trip is within 2 px in about 300 to 660 ms by mass, and sleeps soon after', () => {
    const runs = [1, massOf(1), massOf(20), massOf(1000)].map(lift);
    expect(runs[0]!.within).toBeGreaterThanOrEqual(290);
    expect(runs[0]!.within).toBeLessThanOrEqual(360);
    expect(runs[3]!.within).toBeLessThanOrEqual(660);
    for (let k = 1; k < runs.length; k++) expect(runs[k]!.within).toBeGreaterThan(runs[k - 1]!.within);
    for (const r of runs) {
      expect(r.within).toBeGreaterThan(0);
      expect(r.asleep).toBeGreaterThan(r.within);
      expect(r.asleep - r.within).toBeLessThanOrEqual(200);
      expect(r.asleep).toBeLessThanOrEqual(820);
    }
  });

  test('the trigger sets the toss: a keystroke half, a commit a quarter, a lift whole, an open none', () => {
    const base = targets(1, () => [0, 0], { stack: 'a', draft: '' });
    retarget(base, true, 0);
    const at = (over: Partial<Targets>) => ({ ...base, ...over }) as Targets;
    expect(triggerOf(base, at({ draft: 'x' }))).toBe('draft');
    expect(triggerOf(base, at({ draft: 'on:2026-11-01..2026-11-03' }))).toBe('brush');
    expect(triggerOf(base, at({ stack: 'a|x' }))).toBe('commit');
    expect(triggerOf(base, at({ stack: '' }))).toBe('lift');
    expect(triggerOf(base, at({ stack: '-a' }))).toBe('turn');
    expect(triggerOf(base, at({ arrange: 'plate' }))).toBe('arrange');
    expect(triggerOf(base, at({ openId: 'g0' }))).toBe('open');
    expect([TOSS.draft, TOSS.commit, TOSS.lift, TOSS.turn, TOSS.arrange, TOSS.open, TOSS.brush, TOSS.pour]).toEqual([0.5, 0.25, 1, 1, 0.35, 0, 0.5, 1]);
  });

  test('interruption moves rest points only: velocity carries, and no re-toss within 350 ms', () => {
    const a = targets(1, () => [0, 500], { stack: 'a' });
    retarget(a, true, 0);
    const b = targets(1, () => [900, 500], { stack: '' });
    retarget(b, false, 0);
    expect(S.vy[0]).toBeCloseTo(-J, 0);
    for (let ms = 16; ms <= 100; ms += 16) step(ms);
    const vx = S.vx[0]!, vy = S.vy[0]!;
    const c = targets(1, () => [100, 500], { stack: 'b' });
    retarget(c, false, 96);
    expect(S.vx[0]).toBe(vx);
    expect(S.vy[0]).toBe(vy);
    for (let ms = 116; ms <= 500; ms += 16) step(ms);
    const d = targets(1, () => [700, 500], { stack: '' });
    retarget(d, false, 500);
    expect(S.vy[0]!).toBeLessThan(-J * 0.9 + 400);
    step(800);
    expect(S.awakeN).toBe(1);
    step(2000);
    expect(S.awakeN).toBe(0);
  });

  test('only grains whose rest moved wake; a sleeping field steps nothing', () => {
    const a = targets(100, (i) => [i * 10, 300]);
    retarget(a, true, 0);
    expect(S.awakeN).toBe(0);
    const b = targets(100, (i) => [i * 10, i < 10 ? 100 : 300], { draft: 'x' });
    retarget(b, false, 10);
    expect(S.awakeN).toBe(10);
    const before = S.grainSteps;
    for (let ms = 10; ms < 3000; ms += 16) step(ms);
    expect(S.awakeN).toBe(0);
    const after = S.grainSteps;
    step(4000); step(5000);
    expect(S.grainSteps).toBe(after);
    expect(after).toBeGreaterThan(before);
  });

  test('reduced motion and a clock jump land at once; a long frame takes more steps and never explodes', () => {
    retarget(targets(50, (i) => [i, 300]), true, 0);
    retarget(targets(50, (i) => [i + 500, 600], { stack: 'q' }), true, 0);
    expect(S.awakeN).toBe(0);
    expect(S.x[3]).toBe(503);
    retarget(targets(50, (i) => [i, 300], { stack: '' }), false, 100);
    expect(S.awakeN).toBe(50);
    step(100 + (MAX_DT * 1000) + 1);
    expect(S.awakeN).toBe(0);
    expect(S.y[7]).toBe(300);
    retarget(targets(50, (i) => [i + 900, 300], { stack: 'z' }), false, 1000);
    step(1000 + 200);
    for (let i = 0; i < 50; i++) expect(Math.abs(S.x[i]!)).toBeLessThan(2000);
    expect(H).toBeCloseTo(1 / 120, 6);
  });

  test('the list is a wall: a grain bound for the pan climbs its left face and spills over', () => {
    const wall = [{ x0: 400, y0: 300, x1: 1400, y1: 2000 }];
    retarget(targets(1, () => [100, 700], { solids: wall, stack: 'a' }), true, 0);
    retarget(targets(1, () => [800, 200], { solids: wall, stack: '' }), false, 0);
    let entered = false;
    for (let ms = 0; ms < 2000; ms += 1000 / 60) {
      step(ms);
      const x = S.x[0]!, y = S.y[0]!, r = 2;
      if (x + r > 400 && x - r < 1400 && y + r > 300) entered = true;
    }
    expect(entered).toBe(false);
    expect(S.x[0]).toBe(800);
    expect(S.y[0]).toBe(200);
  });

  test('the first answer pours from the hopper, oldest first, over 500 ms; then it is spent', () => {
    const t = targets(10, (i) => [500 + i * 10, 200], { hopperX: 28, hopperY: 200 });
    expect(S.poured).toBe(false);
    expect(retarget(t, false, 1000)).toBe('pour');
    expect(S.x[4]).toBe(28);
    expect(S.launch[9]).toBe(1000);
    expect(S.launch[0]).toBe(1500);
    retarget(targets(10, (i) => [600 + i, 200], { stack: 'x' }), false, 1100);
    expect(S.trigger).toBe('commit');
    landAll();
    expect(S.awakeN).toBe(0);
  });

  test('a newer corpus: every conversation keeps its body, moving or still; the new fall from the hopper; the gone are gone', () => {
    let seed = 5;
    const r = () => (seed = (seed * 48271) % 2147483647) / 2147483647;
    for (let round = 0; round < 40; round++) {
      resetSim(); resetTargets();
      const at = new Map(Array.from({ length: 60 }, (_, i) => [`g${i}`, [100 + r() * 900, 150 + r() * 600]] as const));
      const some = (p: number) => [...at.keys()].filter(() => r() < p);
      const lay = (ids: string[], over: object) => targets(ids.length, (i) => at.get(ids[i]!)! as [number, number], { ids, hopperX: 28, hopperY: 90, ...over });
      const bodies = (ids: string[]) => new Map(ids.map((id, i) => [id, [S.x[i], S.y[i], S.vx[i], S.vy[i], S.isAwake[i]]]));
      const old = some(0.7), now = some(0.7).reverse();
      retarget(lay(old, { stack: 'a' }), true, 0);
      // Some are caught in flight.
      for (const id of some(0.3)) at.set(id, [at.get(id)![0]! + 200, 300]);
      retarget(lay(old, { stack: '' }), false, 100);
      for (let ms = 100; ms < 220; ms += 16) step(ms);
      const prev = bodies(old);
      expect([...prev.values()].some((b) => b[4] === 1)).toBe(true);
      expect(retarget(lay(now, { stack: '' }), false, 220)).toBe('news');
      const after = bodies(now);
      for (const [id, body] of after) expect([id, body]).toEqual([id, prev.get(id) ?? [28, 90, 0, 0, 1]]);
      expect([...S.awake.subarray(0, S.awakeN)].sort((a, b) => a - b)).toEqual(now.flatMap((id, i) => (after.get(id)![4] === 1 ? [i] : [])));
      for (let ms = 220; ms < 5000; ms += 16) step(ms);
      expect([S.awakeN, S.isAwake.includes(1)]).toEqual([0, false]);
      now.forEach((id, i) => { expect(S.x[i]!).toBeCloseTo(at.get(id)![0]!, 1); expect(S.y[i]!).toBeCloseTo(at.get(id)![1]!, 1); });
    }
  });

  test('a screen\'s wire rides with its unit and rings when grains pass it', () => {
    const screen = { key: 'in:x', x: 200, weave: 2, spacing: 6, negate: false, draft: false, empty: false };
    retarget(targets(40, (i) => [100, 200 + i], { screens: [screen], stack: 'in:x' }), true, 0);
    expect(wires.get('in:x')!.x).toBe(200);
    retarget(targets(40, (i) => [600, 200 + i], { screens: [{ ...screen, x: 300 }], stack: '' }), false, 0);
    let rung = 0;
    for (let ms = 0; ms < 600; ms += 16) { step(ms); rung = Math.max(rung, ...Array.from(wires.get('in:x')!.d).map(Math.abs)); }
    expect(rung).toBeGreaterThan(0.2);
    expect(rung).toBeLessThanOrEqual(3);
    expect(wires.get('in:x')!.x).toBeCloseTo(300, 0);
  });
});

group('the brush', () => {
  const clock = (days: number) => {
    const t0 = Date.UTC(2026, 10, 1), t1 = t0 + days * DAY;
    const minor = minorFor((t1 - t0) / 1000);
    const c = { x0: 200, x1: 1200, y0: 128, y1: 288, t0, t1, offset: 0, minor, days: minor >= DAY, ticks: new Float32Array(0) };
    c.ticks = ticksOf(c);
    return c;
  };
  test('snaps outwards to the minor unit and writes a range the grammar reads', () => {
    const c = clock(20);
    expect(c.minor).toBe(3 * 3_600_000);
    const s = snapSpan(c, xOf(c, Date.UTC(2026, 10, 3, 10)), xOf(c, Date.UTC(2026, 10, 5, 4)));
    expect(spanToken(c, s)).toBe('on:2026-11-03T09:00..2026-11-05T05:59');
    const long = clock(120);
    expect(long.days).toBe(true);
    const d = snapSpan(long, xOf(long, Date.UTC(2026, 10, 3, 10)), xOf(long, Date.UTC(2026, 10, 9, 4)));
    const token = spanToken(long, d);
    expect(token).toBe('on:2026-11-03..2026-11-09');
    const range = parseRange(token.slice(3))!;
    expect(range.start).toBe(Date.UTC(2026, 10, 3));
    expect(range.end).toBe(Date.UTC(2026, 10, 10));
    expect(spanToken(long, snapSpan(long, xOf(long, Date.UTC(2026, 10, 9, 4)), xOf(long, Date.UTC(2026, 10, 3, 10))))).toBe(token);
    const hour = clock(0.25);
    const h = snapSpan(hour, xOf(hour, Date.UTC(2026, 10, 1, 1, 7)), xOf(hour, Date.UTC(2026, 10, 1, 2, 40)));
    expect(spanToken(hour, h)).toBe('on:2026-11-01T01:00..02:44');
  });
  test('ticks cover the clock', () => {
    const c = clock(20);
    expect(c.ticks.length).toBeGreaterThan(100);
    expect(c.ticks[0]!).toBeGreaterThanOrEqual(c.x0);
    expect(c.ticks.at(-1)!).toBeLessThanOrEqual(c.x1);
  });
});

group('the loupe', () => {
  test('a fisheye on x only: the focus magnified, the window\'s edges fixed', () => {
    expect(distort(500, 500, 6)).toBe(500);
    expect(distort(410, 500, 6)).toBe(410);
    expect(distort(590, 500, 6)).toBe(590);
    expect(distort(409, 500, 6)).toBe(409);
    expect(distort(591, 500, 6)).toBe(591);
    expect(distort(503, 500, 6) - 500).toBeGreaterThan(14);
    expect(distort(503, 500, 1)).toBe(503);
    for (let x = 400; x < 600; x += 3) expect(distort(x + 3, 500, 6)).toBeGreaterThanOrEqual(distort(x, 500, 6));
  });
  test('picks the nearest in the loupe\'s space and holds it within 4 px', () => {
    const t = targets(3, (i) => [500 + i, 280], { mode: 'when', pitch: 2, kept: 3 });
    t.clock = { x0: 200, x1: 1200, y0: 128, y1: 288, t0: 0, t1: 1, offset: 0, minor: 1, days: false, ticks: new Float32Array(0) };
    t.grid = buildGrid(t.x, t.y, t.r, 3, 1440, 900, () => true);
    expect(pick(t, 501, 280)).toBe(1);
    expect(pick(t, 501.6, 280)).toBe(1);
    expect(pick(t, 502.1, 280)).toBe(2);
    t.solids = [{ x0: 0, y0: 300, x1: 1440, y1: 900 }];
    expect(pick(t, 502, 400)).toBe(-1);
  });
});

function fake() {
  const calls: string[] = [];
  const ctx: any = new Proxy({ fillStyle: '#131f2e', strokeStyle: '', lineWidth: 1, globalAlpha: 1, globalCompositeOperation: 'source-over', shadowBlur: 0, shadowColor: '' }, {
    get(target, k) {
      if (k in target) return (target as any)[k];
      return (...a: unknown[]) => { calls.push(String(k)); void a; };
    },
    set(target, k, v) {
      if (k === 'fillStyle' && v === 'currentColor') v = '#131f2e';
      (target as any)[k] = v; calls.push(`set:${String(k)}`); return true;
    },
  });
  return { ctx, calls };
}
const frame = (time: number, cause = 'args', causes = [cause]) => ({ time, mounted: 0, cause, causes, width: 1440, height: 848, pixelWidth: 1440, pixelHeight: 848, scale: 1 }) as any;

group('the draw', () => {
  test('one fillRect a square at rest, no closePath and no rect(); nothing at all once still', () => {
    const t = targets(500, (i) => [200 + i * 2, 280]);
    const { ctx, calls } = fake();
    expect(drawField('fieldStill', [t.seq, true], ctx, frame(0, 'mount'))).toBe(false);
    expect(calls.filter((c) => c === 'fillRect').length).toBe(500);
    expect(calls).not.toContain('closePath');
    expect(calls).not.toContain('rect');
    calls.length = 0;
    expect(drawField('fieldStill', [t.seq, true], ctx, frame(16, 'args'))).toBe(false);
    expect(calls.filter((c) => c === 'fillRect')).toHaveLength(0);
  });

  test('a flight draws only what moves on the fly layer, then lands on the still one', () => {
    const a = targets(200, (i) => [200 + i * 2, 280]);
    const still = fake(), fly = fake();
    drawField('fieldStill', [a.seq, false], still.ctx, frame(0, 'mount'));
    drawField('fieldFly', [a.seq, false, -1, -1, false, -1, '', '', -1, ''], fly.ctx, frame(0, 'mount'));
    const b = targets(200, (i) => [200 + i * 2, i < 20 ? 150 : 280], { draft: 'x' });
    fly.calls.length = 0;
    expect(drawField('fieldFly', [b.seq, false, -1, -1, false, -1, '', '', -1, ''], fly.ctx, frame(16))).toBe(true);
    expect(drawField('fieldFly', [b.seq, false, -1, -1, false, -1, '', '', -1, ''], fly.ctx, frame(32, 'frame'))).toBe(true);
    expect(fly.calls.filter((c) => c === 'fillRect').length).toBeLessThanOrEqual(20 + 4);
    still.calls.length = 0;
    let more = true;
    for (let ms = 48; more && ms < 3000; ms += 16) {
      drawField('fieldStill', [b.seq, false], still.ctx, frame(ms, 'frame'));
      more = drawField('fieldFly', [b.seq, false, -1, -1, false, -1, '', '', -1, ''], fly.ctx, frame(ms, 'frame'));
    }
    expect(more).toBe(false);
    expect(still.calls.filter((c) => c === 'fillRect').length).toBeGreaterThanOrEqual(200);
    fly.calls.length = 0;
    expect(drawField('fieldFly', [b.seq, false, -1, -1, false, -1, '', '', -1, ''], fly.ctx, frame(4000, 'frame'))).toBe(false);
  });

  test('the probe says what the draw knows', () => {
    const t = targets(5, (i) => [300 + i * 5, 280]);
    drawField('fieldStill', [t.seq, true], fake().ctx, frame(0, 'mount'));
    const p = fieldProbe([0], {} as never, {} as never) as ReturnType<typeof fieldProbe> & { n: number };
    expect(p).toMatchObject({ n: 5, awake: 0, animating: false, seq: t.seq });
  });
});

group('sound', () => {
  test('a lift\'s landings are scheduled from the flight: the heaviest first chosen, twelve at most, four a frame', () => {
    const a = targets(40, (i) => [100, 300 + i], { stack: 'q', width: 1440 }, (i) => 1 + (i % 5));
    retarget(a, true, 0);
    const b = targets(40, (i) => [800 + i * 3, 250], { stack: '', width: 1440 }, (i) => 1 + (i % 5));
    const l = fieldLandings([b.seq], {} as never, {} as never) as { seq: number; hits: { src: string; dt: number; rate: number; pan: number; gain: number }[] };
    expect(l.hits.length).toBeGreaterThan(0);
    expect(l.hits.length).toBeLessThanOrEqual(12);
    for (let k = 1; k < l.hits.length; k++) expect(l.hits[k]!.dt).toBeGreaterThanOrEqual(l.hits[k - 1]!.dt);
    const frames = new Map<number, number>();
    for (const h of l.hits) frames.set(Math.floor(h.dt / 16.7), (frames.get(Math.floor(h.dt / 16.7)) ?? 0) + 1);
    expect(Math.max(...frames.values())).toBeLessThanOrEqual(4);
    for (const h of l.hits) {
      expect(h.rate).toBeGreaterThanOrEqual(0.6);
      expect(h.rate).toBeLessThanOrEqual(1.8);
      expect(Math.abs(h.pan)).toBeLessThanOrEqual(0.8);
      expect(h.src).toMatch(/^assets\/sounds\/grain-[abc]\.wav$/);
    }
    const c = targets(40, (i) => [100, 300 + i], { stack: '', draft: 'x', width: 1440 });
    expect((fieldLandings([c.seq], {} as never, {} as never) as { hits: unknown[] }).hits).toEqual([]);
    const mass = (i: number) => i < 16 ? 1 : 5;
    retarget(targets(40, () => [100, 280], { stack: 'q' }, mass), true, 0);
    const lift = targets(40, () => [900, 280], { stack: '' }, mass);
    const heavy = fieldLandings([lift.seq], {} as never, {} as never) as typeof l;
    expect(heavy.hits).toHaveLength(4);
    expect(heavy.hits.map(({ src, gain, rate, pan }) => ({ src, gain, rate, pan }))).toEqual(
      Array.from({ length: 4 }, () => ({ src: 'assets/sounds/grain-c.wav', gain: 0.25, rate: 0.6, pan: 0.2 })),
    );
  });
  test('durations in words', () => {
    expect(took(0)).toBe('');
    expect(took(42_000)).toBe('42 s');
    expect(took(12 * 60_000)).toBe('12 min');
    expect(took(125 * 60_000)).toBe('2 h 5 min');
  });
});
