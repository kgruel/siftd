// What a grain, a screen and a layer look like: README.md, "Identity". A colour or a size Kyle settled is pinned once here;
// the rest says what a look means (kept or held, whose, failed, chosen).
import { beforeEach, describe as group, expect, test } from 'bun:test';
import { readFileSync } from 'node:fs';
import { DIAMOND, ERRORED, FIELD, HELD, HOLLOW, JEWEL, WEAVE, type Screen, type Targets } from '../lib/field/store';
import { AGGREGATE, CAST_ALPHA, COLOURS, DARK, LIGHT, ORES, PAPER, QUIET, TOKENS, darkFromInk, floorOf as floorInk, mixed, oklchOf, oklchOfP3, paint, rampsOf } from '../lib/field/palette';
import { FIN_W } from '../lib/field/draw';
import { extentAt } from '../lib/field/strata';
import { snapSpan } from '../lib/field/clock';
import { Stage, covers, forget, shownAtPoint, stones, type Canvas, type Mark } from './field-canvas';
import { DAY, floorOf, holding, lay, pan, place, range, world } from './field-kit';

beforeEach(forget);

const rgbOf = (ink: string) => (ink.startsWith('#') ? [1, 3, 5].map((k) => parseInt(ink.slice(k, k + 2), 16)) : (ink.match(/[\d.]+/g) ?? []).slice(0, 3).map(Number));
const hexOf = (ink: string) => `#${rgbOf(ink).map((v) => v.toString(16).padStart(2, '0')).join('')}`;
/** Whose colour an ink is: the lab whose hue it is nearest; -1 when it has next to none. */
const labOf = (ink: string, dark: boolean) => {
  const [, c, h] = oklchOf(hexOf(ink)), T = dark ? DARK : LIGHT, away = ORES.map((o) => { const [, , at] = oklchOf(T[o]); return Math.abs(((h - at + 540) % 360) - 180); });
  return c < 0.02 ? -1 : away.indexOf(Math.min(...away));
};
const oklab = (ink: string) => { const [L, C, H] = oklchOf(ink), a = (H * Math.PI) / 180; return [L, C * Math.cos(a), C * Math.sin(a)]; };
const apart = (a: string, b: string) => Math.hypot(...oklab(a).map((v, k) => v - oklab(b)[k]!));
/** Whose body it is, quiet as a body is: the lab whose ore, thinned as the pan's or a bay's is, it is nearest. */
const bodyOf = (ink: string, dark: boolean, bay: boolean) => {
  const T = dark ? DARK : LIGHT, Q = dark ? QUIET.dark : QUIET.light, away = ORES.map((o) => apart(hexOf(ink), mixed(T[o], bay ? T.sunk : T.page, bay ? Q.held : Q.pan)));
  return away.indexOf(Math.min(...away));
};
/** A row of grains, one 40 px from the next, at rest. */
const row = (flags: number[], over: Partial<Targets> = {}) => { const t = place(flags.length, (i) => [400 + 40 * i, 140], over); flags.forEach((f, i) => { t.f[i] = f; t.c[i] = i % COLOURS; }); return t; };
const rest = (t: Targets, o: ConstructorParameters<typeof Stage>[0] = {}, hand = {}) => { const s = new Stage({ reduced: true, ...o }); s.show(t, hand); s.rest(); return s; };
const SCHEMES = [false, true];

group('the palette', () => {
  test('is app.tamber\'s, by Day and by Night, and the canvas tells which it is by its ink', () => {
    const tamber = readFileSync(new URL('../app.tamber', import.meta.url), 'utf8');
    for (const token of TOKENS) expect([token, new RegExp(`^\\s*${token.replace('.', '\\.')} = light-dark\\((#[0-9a-f]{6}), (#[0-9a-f]{6})\\)`, 'm').exec(tamber)?.slice(1)]).toEqual([token, [LIGHT[token], DARK[token]]]);
    const rgb = (h: string) => `rgb(${rgbOf(h).join(', ')})`;
    expect([LIGHT.ink, rgb(LIGHT.ink), DARK.ink, rgb(DARK.ink)].map(darkFromInk)).toEqual([false, false, true, true]);
  });

  test('has a ground for what stands on the canvas: by Night the page, by Day the page under the concrete\'s grain, as app.contract mixes it', () => {
    const page = readFileSync(new URL('../app.contract', import.meta.url), 'utf8'), [r, g, b] = AGGREGATE.rgb;
    expect(page).toContain(`values="0 0 0 0 ${r}  0 0 0 0 ${g}  0 0 0 0 ${b}  0 0 0 ${AGGREGATE.gain} ${AGGREGATE.bias}"`);
    expect(page).toContain(`filter="url(#fibre)" mix-blend-mode="multiply" opacity=${AGGREGATE.opacity}`);
    const darker = oklchOf(LIGHT.page)[0] - oklchOf(floorInk(false))[0];
    expect([floorInk(true), darker > 0.01, darker < 0.03]).toEqual([DARK.page, true, true]);
  });

  test('a lab\'s light and shade are its own ore, lighter and deeper; on a P3 canvas the same ore, more vivid', () => {
    for (const dark of SCHEMES) ORES.forEach((o, i) => {
      const { shade, base, tint } = rampsOf({ dark, p3: false })[i]!, [L, C, H] = oklchOf((dark ? DARK : LIGHT)[o]), hue = (h: number) => Math.abs(((h - H + 540) % 360) - 180);
      expect([o, base]).toEqual([o, (dark ? DARK : LIGHT)[o]]);
      const [Ls, , Hs] = oklchOf(shade), [Lt, Ct, Ht] = oklchOf(tint);
      expect([o, dark, Ls < L, Lt > L]).toEqual([o, dark, true, true]);
      if (C > 0.03) expect([o, dark, hue(Hs) < 12, hue(Ht) < 12, Ct > 0.6 * C]).toEqual([o, dark, true, true, true]);
    });
    ORES.forEach((o, i) => { const [L, C, H] = oklchOf(DARK[o]), [Lp, Cp, Hp] = oklchOfP3(rampsOf({ dark: true, p3: true })[i]!.base); expect([o, Math.abs(Lp - L) < 0.02, Cp >= C - 1e-3, C < 0.03 || Math.abs(((Hp - H + 540) % 360) - 180) < 4]).toEqual([o, true, true, true]); });
  });
});

group('a grain', () => {
  test('kept is filled in its lab\'s ore; held is quiet, by Day the ore thinned, by Night one paper for every lab, with a 1 px rim in all of its own', () => {
    expect([PAPER, CAST_ALPHA]).toEqual(['#2b323c', 0.3]);
    for (const dark of SCHEMES) {
      forget();
      const T = dark ? DARK : LIGHT, grains = stones(rest(row([FIELD, FIELD, FIELD, FIELD, FIELD | HELD, FIELD | HELD, FIELD | HELD, FIELD | HELD]), { dark }).still).sort((a, b) => a.x - b.x);
      expect(grains.map((g) => hexOf(g.ink))).toEqual([...ORES.map((o) => T[o]), ...ORES.map((o) => (dark ? PAPER : mixed(T[o], T.sunk, QUIET.light.held)))]);
      expect(grains.slice(4).map((g) => [hexOf(g.rim), g.rimW])).toEqual(ORES.map((o) => [T[o], 1]));
    }
  });

  test('is all of its ore when it is among the sixty costliest of the kept, however they are arranged, and the rest are thinned: beads with a 1 px rim, squares without', () => {
    for (const dark of SCHEMES) for (const [n, arrange] of [[700, 'when'], [700, 'by'], [3000, 'ws']] as const) {
      forget();
      const T = dark ? DARK : LIGHT, Q = dark ? QUIET.dark : QUIET.light, items = world(n), { t } = lay(items, { arrange }), costs = [...items].sort((a, b) => (b.cost ?? -1) - (a.cost ?? -1)), least = costs[59]!.cost!;
      const full = new Set<string>(ORES.map((o) => T[o])), thin = new Set(ORES.map((o) => mixed(T[o], floorInk(dark), Q.pan)));
      const at = new Map(items.map((_, i) => [`${Math.round(t.x[i]!)},${Math.round(t.y[i]!)}`, i])), marks = rest(t, { dark }).still.marks.filter((m) => m.how === 'fill' && ['circle', 'square', 'diamond'].includes(m.shape) && m.blend === 'source-over' && (full.has(hexOf(m.ink)) || thin.has(hexOf(m.ink))));
      const dear = marks.filter((m) => full.has(hexOf(m.ink)));
      expect([n, arrange, dear.length]).toEqual([n, arrange, 60]);
      expect(marks.length).toBeGreaterThan(0.6 * n);
      if (n === 700) {
        for (const m of dear) expect(items[at.get(`${Math.round(m.x)},${Math.round(m.y)}`)!]!.cost!).toBeGreaterThanOrEqual(least);
        const rims = stones(rest(t, { dark }).still).filter((g) => thin.has(hexOf(g.ink)));
        expect(rims.length).toBeGreaterThan(400);
        expect(rims.filter((g) => !full.has(hexOf(g.rim)) || g.rimW !== 1)).toEqual([]);
      }
    }
  });

  test('is all of its ore wherever none need stand out: sixty or fewer kept, the plate, a narrow strip of dots', () => {
    for (const [n, over] of [[60, {}], [700, { arrange: 'plate' }], [700, { width: 390 }]] as const) {
      forget();
      const s = rest(lay(world(n), over).t), thin = new Set(ORES.map((o) => mixed(LIGHT[o], floorInk(false), QUIET.light.pan)));
      const drawn = [...s.still.marks, ...s.strip.marks].filter((m) => m.how === 'fill' && ['circle', 'square', 'diamond'].includes(m.shape));
      expect([n, drawn.length > 40, drawn.filter((m) => thin.has(hexOf(m.ink))).length]).toEqual([n, true, 0]);
    }
  });

  test('casts by Day and only when kept, a pixel down and right of it, farther off in flight, under every stone; by Night none does', () => {
    const shadows = (c: Canvas) => c.marks.filter((m) => m.ink === paint(false).cast && m.shape === 'circle'), flags = [FIELD, FIELD | HELD, FIELD];
    const still = rest(row(flags)).still, casts = shadows(still);
    expect(casts.map((m) => [m.x, m.y]).sort()).toEqual([[401, 141], [481, 141]]);
    expect(still.marks.indexOf(casts.at(-1)!)).toBeLessThan(still.marks.findIndex((m) => m.shape === 'circle' && m.ink !== paint(false).cast));
    forget();
    const s = new Stage(); s.show(row(flags, { stack: 'a' })); s.rest();
    const t = row(flags); t.x = t.x.map((x) => x + 500); s.show(t); s.frame(); s.frame();
    const flown = stones(s.fly).filter((g) => g.x < 900), lifted = shadows(s.fly);
    expect(lifted.length).toBeGreaterThan(0);
    for (const m of lifted) expect(Math.min(...flown.map((g) => Math.abs(m.x - g.x - (m.y - g.y)) + (m.x - g.x > 1.5 ? 0 : 9)))).toBeLessThan(0.01);
    forget();
    const night = rest(row(flags), { dark: true }).still.marks, ink = rgbOf(DARK.shadow).join(', ');
    expect(night.filter((m) => m.ink.includes(ink))).toEqual([]);
  });

  test('glows by Night if it is among the dearest kept; what a bay holds does not', () => {
    const t = row([FIELD | JEWEL | HELD, FIELD, FIELD, FIELD | JEWEL | HELD], { glow: Int32Array.from([0, 1, 3]) });
    expect(rest(t, { dark: true }).still.marks.filter((m) => m.shape === 'circle' && m.blend === 'lighter').map((m) => m.x)).toEqual([440]);
  });

  test('of a sub-agent is a diamond, one without a cost is hollow, and one that failed is cut by a notch', () => {
    const t = row([FIELD, FIELD | DIAMOND, FIELD | HOLLOW, FIELD | ERRORED, FIELD | DIAMOND | ERRORED]), s = rest(t), got = stones(s.still).sort((a, b) => a.x - b.x);
    expect(got.map((g) => [g.shape, g.hollow])).toEqual([['circle', false], ['diamond', false], ['circle', true], ['circle', false], ['diamond', false]]);
    const cuts = s.still.marks.filter((m) => m.how === 'stroke' && m.shape === 'line' && m.ink === LIGHT.page);
    expect(cuts.map((m) => Math.round((m.x - 400) / 40)).sort()).toEqual([3, 4]);
    for (const m of cuts) { const x = 400 + 40 * Math.round((m.x - 400) / 40); expect(m.points.some((p) => Math.hypot(p[0] - x, p[1] - 140) > t.r[0]!) && m.points.some((p) => Math.hypot(p[0] - x, p[1] - 140) < t.r[0]!)).toBe(true); }
  });

  test('of a crowded field is a square on whole pixels', () => {
    const { t } = lay(world(3000, { every: DAY / 25 }), { arrange: 'ws' }), squares = rest(t).still.marks.filter((m) => m.shape === 'square' && m.how === 'fill');
    expect(squares.length).toBeGreaterThan(2000);
    expect(squares.filter((m) => Math.abs(m.x0 - Math.round(m.x0)) > 1e-3 || Math.abs(m.y0 - Math.round(m.y0)) > 1e-3).length).toBe(0);
  });
});

group('a ring', () => {
  const ringAt = (s: Stage, x: number, y: number, ink: string) => s.fly.marks.filter((m) => m.how === 'stroke' && m.width === 1 && hexOf(m.ink) === ink && Math.hypot(m.x - x, m.y - y) < 1);
  test('is round the conversation that is chosen, open, or under the hand in the list, in the grain\'s own shape and clear of it', () => {
    for (const dark of SCHEMES) for (const [by, ink] of [['sel', 'kept'], ['open', 'kept'], ['row', 'ink']] as const) {
      forget();
      const s = rest(row([FIELD, FIELD | DIAMOND]), { dark });
      for (const [i, shape, own] of [[0, 'circle', 3], [1, 'diamond', 3.6]] as const) {
        s.show(null, { sel: '', open: '', row: '', [by]: `g${i}` }); s.rest();
        const rings = ringAt(s, 400 + 40 * i, 140, (dark ? DARK : LIGHT)[ink]);
        expect([by, rings.map((m) => m.shape)]).toEqual([by, [shape]]);
        expect([by, i, rings[0]!.r > own + 1, rings[0]!.r < own + 6]).toEqual([by, i, true, true]);
      }
    }
  });

  test('is a square round a square; and a chosen one\'s stands where it will rest while it flies there', () => {
    const squares = place(1300, (i) => [100 + (i % 1200), i < 1200 ? 200 : 206]), s = rest(squares, {}, { sel: 'g700' });
    expect(ringAt(s, 800, 200, LIGHT.kept).map((m) => m.shape)).toEqual(['square']);
    forget();
    const fly = new Stage(); fly.show(row([FIELD], { stack: 'a' })); fly.rest();
    const t = row([FIELD]); t.x[0] = 1000; fly.show(t, { sel: 'g0' }); fly.frame(); fly.frame();
    expect(stones(fly.fly)[0]!.x).toBeLessThan(900);
    expect(ringAt(fly, 1000, 140, LIGHT.kept)).toHaveLength(1);
  });
});

test('a drag washes the span it would write, edge to edge, while the hand is down', () => {
  const { t } = lay(world(400)), s = rest(t), c = t.clock!, wash = () => s.fly.marks.filter((m) => m.how === 'fill' && m.shape === 'box' && m.ink === paint(false).wash).map((m) => [m.x0, m.x1]);
  s.show(null, { down: true, from: 900, px: 600, py: 150 }); s.rest();
  const span = snapSpan(c, 900, 600);
  expect(wash()).toEqual([[span.x0, span.x1]]);
  s.show(null, { down: false, from: -1 }); s.rest();
  expect(wash()).toEqual([]);
});

group('a screen', () => {
  const screens = (dark: boolean, list: Partial<Screen>[], over: Partial<Targets> = {}) => rest(row([FIELD], { screens: list.map((o, k) => ({ key: `s${k}`, x: 200 + 100 * k, weave: WEAVE.time, spacing: 6, negate: false, draft: false, empty: false, ...o })), ...over }), { dark }).fly.marks;
  /** A fin's openings, by Night, when nothing else has the wall's ink. */
  const holes = (marks: Mark[], x: number) => marks.filter((m) => m.how === 'fill' && hexOf(m.ink) === DARK.sunk && m.x0 >= x && m.x1 <= x + FIN_W);

  test('is a fin with a solid head and foot, as open as its filter is coarse, whatever its weave', () => {
    for (const weave of Object.values(WEAVE)) {
      forget();
      const marks = screens(true, [{ weave, spacing: 12 }, { weave, spacing: 3 }]), [coarse, fine] = [holes(marks, 200), holes(marks, 300)], area = ({ points: p }: Mark) => Math.abs(p.reduce((sum, [x, y], k) => { const [u, v] = p[(k + 1) % p.length]!; return sum + x * v - u * y; }, 0)) / 2, open = (list: Mark[]) => list.reduce((sum, m) => sum + area(m), 0);
      expect([weave, coarse.length > 0, fine.length > 0]).toEqual([weave, true, true]);
      for (const m of [...coarse, ...fine]) expect([weave, m.y0 >= 4, m.y1 <= 214 - 4]).toEqual([weave, true, true]);
      if (weave !== WEAVE.bar) expect([weave, open(coarse) > open(fine)]).toEqual([weave, true]);
    }
  });

  test('casts beside it by Day, and the empty slot, not built yet, does not; by Night nothing casts, and the last, the pan\'s gate, is lit', () => {
    const shade = (marks: Mark[], x: number, ink: string) => marks.filter((m) => m.how === 'fill' && m.x0 >= x + FIN_W - 0.01 && m.x1 <= x + FIN_W + 5 && m.ink.includes(rgbOf(ink).join(', ')));
    const day = screens(false, [{}, { empty: true, weave: WEAVE.words }]);
    expect([shade(day, 200, LIGHT.shadow).length > 5, shade(day, 300, LIGHT.shadow).length]).toEqual([true, 0]);
    forget();
    const night = screens(true, [{}, {}]), lit = night.filter((m) => m.blend === 'lighter' && hexOf(m.ink) === DARK.kept);
    expect(shade(night, 200, DARK.shadow)).toEqual([]);
    expect([lit.length > 0, lit.every((m) => m.x > 290 && m.x < 330)]).toEqual([true, true]);
  });
});

group('the ruler and the scale', () => {
  test('nothing kept is a plain floor line with no dates; something kept has its graduations', () => {
    const items = world(300), foot = (t: Targets) => rest(t).still.marks.flatMap((m) => (m.how === 'stroke' && m.shape === 'line' && m.x0 === m.x1 && m.y0 >= floorOf(t) - 0.6 && m.y1 > floorOf(t) + 8 ? [m.x] : []));
    const full = lay(items).t, long = foot(full);
    expect(long.length).toBeGreaterThan(4);
    expect(long.filter((x) => !Array.from(full.clock!.marks!).some((m) => Math.abs(m - x) <= 1))).toEqual([]);
    forget();
    expect(foot(holding(items, [300]).t)).toEqual([]);
  });

  test('the plate has a line across at every decade its labels name', () => {
    const { table, t } = lay(world(600), { arrange: 'plate' }), lines = rest(t).still.marks.filter((m) => m.how === 'stroke' && m.shape === 'line' && m.y0 === m.y1 && m.x1 - m.x0 > 500 && m.y < floorOf(t) - 2).map((m) => m.y);
    expect(table.decades.length).toBeGreaterThan(2);
    expect(table.decades.filter((d) => d.label.startsWith('$') && !lines.some((y) => Math.abs(y - d.y) <= 1))).toEqual([]);
  });
});

group('the strata', () => {
  const items = world(3000, { every: DAY / 60 });
  /** The ink on top at a point of a body: what a person sees there. */
  const seen = (c: Canvas, x: number, y: number) => c.marks.findLast((m) => (m.shape === 'curve' || m.shape === 'area') && covers(m, x, y) && shownAtPoint(m, x, y))?.ink ?? '';
  const inside = (ink: string) => (ink.startsWith('gradient') ? /(#\w{6}|rgba?\([^)]*\)) > (#\w{6}|rgba?\([^)]*\))/.exec(ink)![2]! : ink);

  test('show every lab where its layer lies: quiet, the pan\'s in its ramp, a bay\'s flat, by Night in paper; the lab is in its lines, in all of its ore', () => {
    for (const dark of SCHEMES) {
      forget();
      const { t } = holding(items, [900]), s = rest(t, { dark }), T = dark ? DARK : LIGHT;
      for (const body of t.strata) for (let l = 0; l < body.layers; l++) {
        const mid = body.s0 + body.ds * Math.round(body.n * 0.55), lo = l ? extentAt(body, l - 1, mid) : 0, hi = extentAt(body, l, mid), says = [dark, body.key.slice(0, 3), l];
        if (hi - lo < 4) continue;
        const ink = seen(s.still, mid, body.base - (lo + hi) / 2);
        expect([...says, ink.startsWith('gradient')]).toEqual([...says, body.bay < 0]);
        if (dark && body.bay >= 0) { expect([...says, hexOf(ink)]).toEqual([...says, PAPER]); continue; }
        expect([...says, bodyOf(inside(ink), dark, body.bay >= 0)]).toEqual([...says, body.ore[l]!]);
      }
      const bay = t.strata.find((b) => b.bay >= 0)!, x0 = bay.s0, x1 = bay.s0 + bay.ds * (bay.n - 1), lines = s.still.marks.filter((m) => m.how === 'stroke' && m.x0 >= x0 - 2 && m.x1 <= x1 + 4 && m.x1 - m.x0 > 30), of = new Set(lines.map((m) => hexOf(m.ink)));
      for (let l = 0; l < bay.layers; l++) expect([l, of.has(T[ORES[bay.ore[l]!]!])]).toEqual([l, true]);
    }
  });

  test('the pan\'s casts by Day and a bay\'s does not; its crest is in the colour of the lab that lies under it there', () => {
    // One lab stops half way across, so the topmost is not the same all along.
    const { t } = holding(items.map((c, i) => (c.ore === 'ore.lapis' && i < 1500 ? { ...c, vendor: 'openai', ore: 'ore.jade' } : c)), [900]), s = rest(t), body = pan(t), thick = (l: number, x: number) => extentAt(body, l, x) - (l ? extentAt(body, l - 1, x) : 0);
    expect(s.still.marks.filter((m) => m.how === 'fill' && m.shape === 'curve' && m.ink === paint(false).cast).map((m) => m.x0 > t.bays[0]!.x1)).toEqual([true]);
    const read = new Set<number>();
    for (const m of s.still.marks.filter((m) => m.how === 'stroke' && m.shape !== 'circle' && m.width === 1.5 && m.x0 >= body.s0 - 3)) for (const [x, y] of m.points) {
      if (Math.abs(body.base - extentAt(body, body.layers - 1, x) - y) > 0.8 || !shownAtPoint(m, x, y)) continue;
      const top = [-6, -3, 0, 3, 6].map((d) => range(0, body.layers).reverse().find((l) => thick(l, x + d) > 1)!);
      if (top[2] === undefined || top.some((l) => l !== top[2])) continue;
      read.add(top[2]!);
      expect([x, labOf(m.ink, false)]).toEqual([x, body.ore[top[2]!]!]);
    }
    expect(read.size).toBeGreaterThan(1);
  });

  test('are parted along each contact by a line in the ore of the band below, the pan\'s as a bay\'s', () => {
    const { t } = holding(items, [900]), s = rest(t);
    for (const body of t.strata) for (let l = 0; l < body.layers - 1; l++) expect([body.key, l, s.still.marks.filter((m) => m.how === 'stroke' && m.width > 1 && hexOf(m.ink) === LIGHT[ORES[body.ore[l]!]!]).some((m) => m.points.filter(([x, y]) => Math.abs(body.base - extentAt(body, l, x) - y) < 1).length > 0.8 * m.points.length)]).toEqual([body.key, l, true]);
  });

  test('of a draft are lighter than of a filter that is committed', () => {
    const ground = LIGHT.sunk, ink = (drafting: boolean) => { forget(); const { t } = holding(items, [900], { drafting }), b = t.strata.find((s) => s.bay >= 0)!, x = b.s0 + b.ds * (b.n - 6); return oklchOf(hexOf(seen(rest(t).still, x, b.base - 0.5 * extentAt(b, 0, x))))[0]; };
    expect(ink(true) - ink(false)).toBeGreaterThan(0.05);
    expect(ink(true)).toBeLessThan(oklchOf(ground)[0]);
  });
});
