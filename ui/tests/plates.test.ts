import { describe, expect, test } from 'bun:test';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { weigh, type Usage } from '../lib/economy';
import { HARNESS_MARKS, VENDOR_MARKS } from '../lib/marks';
import { cubicBezier, Morph, OUT } from '../lib/plates/ease';
import { parsePath, vendorGlyph } from '../lib/plates/glyphs';
import { display, fillKind } from '../lib/plates/ink';
import { drawOne, mixOne, oneGeo } from '../lib/plates/one';
import { alpha, darkFromInk, palette, TOKENS } from '../lib/plates/palette';
import { Ring, morphs } from '../lib/plates/store';
import { drawCard, CARD_H, CARD_W } from '../lib/plates/card';
import { drawPlate, plateSurfaces, plates } from '../lib/plates';


interface Call { op: string; args: unknown[] }
function fakeCtx(fill = '#131f2e') {
  const calls: Call[] = [];
  const state: Record<string, unknown> = { fillStyle: fill, strokeStyle: '#000', globalAlpha: 1, font: '10px x' };
  const ctx = new Proxy({} as Record<string, unknown>, {
    get(_, key: string) {
      if (key === 'calls') return calls;
      if (key === 'measureText') return (t: string) => ({ width: String(t).length * 6 });
      if (key in state) return state[key];
      return (...args: unknown[]) => { calls.push({ op: key, args }); };
    },
    set(_, key: string, value) {
      state[key] = value === 'currentColor' ? fill : value;
      calls.push({ op: `=${key}`, args: [value] });
      return true;
    },
  });
  return { ctx: ctx as any, calls };
}
const frame = (w: number, h: number, time = 0, cause = 'args') => ({ time, mounted: 0, cause, causes: [cause], width: w, height: h, pixelWidth: w, pixelHeight: h, scale: 1 }) as any;


test('the plates draw app.tamber’s colours, light and dark', () => {
  const tamber = readFileSync(join(import.meta.dir, '..', 'app.tamber'), 'utf8');
  for (const [token, [light, dark]] of Object.entries(TOKENS)) {
    const line = tamber.split('\n').find((l) => l.trim().startsWith(`${token} =`));
    expect(line, token).toBeDefined();
    expect(line!).toContain(`light-dark(${light}, ${dark})`);
  }
  expect(palette(false).ink).toBe('#131f2e');
  expect(palette(true).ores['ore.jade']).toBe('#54c6bd');
  expect(palette(true, true).ores['ore.clay']).toStartWith('color(display-p3');
  expect(palette(false, true).ores['ore.clay']).toBe('#bc533b');
  expect(alpha('#102030', 0.5)).toBe('rgba(16, 32, 48, 0.500)');
  expect(alpha('color(display-p3 1 0 0)', 0.25)).toBe('color(display-p3 1 0 0 / 0.250)');
  expect(darkFromInk('#eaf0f6')).toBe(true);
  expect(darkFromInk('#131f2e')).toBe(false);
  expect(darkFromInk('rgb(234, 240, 246)')).toBe(true);
});


test('the out curve: ends fixed, quick then slow, never past 1', () => {
  expect(OUT(0)).toBe(0);
  expect(OUT(1)).toBe(1);
  let last = 0;
  for (let t = 0.02; t < 1; t += 0.02) {
    const v = OUT(t);
    expect(v).toBeGreaterThanOrEqual(last);
    expect(v).toBeLessThanOrEqual(1);
    last = v;
  }
  expect(OUT(0.25)).toBeGreaterThan(0.6);
  const lin = cubicBezier(0.25, 0.25, 0.75, 0.75);
  expect(lin(0.37)).toBeCloseTo(0.37, 4);
});

test('a morph runs 460 ms from what is shown, and a second change starts from mid-flight', () => {
  const m = new Morph<number>((a, b, t) => a + (b - a) * t);
  m.snap(0);
  expect(m.at(0)).toEqual({ geo: 0, moving: false, t: 1 });
  m.begin(100, 1000);
  const mid = m.at(1230)!;
  expect(mid.moving).toBe(true);
  expect(mid.geo).toBeGreaterThan(50);
  expect(mid.geo).toBeLessThan(100);
  m.begin(0, 1230);
  expect(m.at(1230)!.geo).toBeCloseTo(mid.geo, 6);
  expect(m.at(1689)!.moving).toBe(true);
  const end = m.at(1690)!;
  expect(end).toEqual({ geo: 0, moving: false, t: 1 });
});

test('the ring keeps recent answers, and only the same sift on another basis morphs', () => {
  const r = new Ring<string>();
  const a = r.put('ws:siftd', 'tokens', 'A');
  const b = r.put('ws:siftd', 'cost', 'B');
  const c = r.put('ws:siftd|7d', 'cost', 'C');
  expect(r.get(a)!.data).toBe('A');
  expect(morphs(r.get(a), r.get(b)!)).toBe(true);
  expect(morphs(r.get(b), r.get(c)!)).toBe(false);
  expect(morphs(undefined, r.get(c)!)).toBe(false);
  expect(morphs(r.get(c), r.get(c)!)).toBe(false);
  for (let i = 0; i < 20; i++) r.put('x', 'count', String(i));
  expect(r.get(a)).toBeUndefined();
});


test('every mark reads into moves, lines and curves, with finite numbers', () => {
  for (const table of [HARNESS_MARKS, VENDOR_MARKS]) {
    for (const [key, mark] of Object.entries(table)) {
      const ops = parsePath(mark.d);
      expect(ops.length, key).toBeGreaterThan(2);
      expect(ops[0]![0], key).toBe('M');
      for (const op of ops) for (const n of op.slice(1) as number[]) expect(Number.isFinite(n), key).toBe(true);
    }
  }
  const arc = parsePath('M0 0A10 10 0 0 1 20 0');
  expect(arc.every((o) => o[0] === 'M' || o[0] === 'C')).toBe(true);
  const last = arc[arc.length - 1]!;
  expect(last.slice(-2)).toEqual([20, 0]);
  expect(parsePath('M1 1H5V4h-2v-1z')).toEqual([['M', 1, 1], ['L', 5, 1], ['L', 5, 4], ['L', 3, 4], ['L', 3, 3], ['Z']]);
  expect(vendorGlyph('qwen').evenodd).toBe(true);
  expect(vendorGlyph('nobody').ops.length).toBeGreaterThan(0);
});


const usage = (over: Partial<Usage>): Usage => ({
  input: 0, cacheRead: 0, cacheWrite5m: 0, cacheWrite1h: 0, cacheWriteOther: 0, output: 0, reasoning: 0,
  cost: null, costUncached: null, costCacheRead: null, costCacheWrite: null, costOutput: null, dividend: null, ...over,
});
const E = weigh([
  usage({ input: 1_000_000, cacheRead: 950_000, cacheWrite5m: 20_000, cacheWrite1h: 10_000, output: 40_000, reasoning: 5_000, cost: 2, costUncached: 0.2, costCacheRead: 0.5, costCacheWrite: 0.3, costOutput: 1, dividend: 8 }),
  usage({ input: 200_000, cacheRead: 0, output: 10_000 }),
]);

test('the ledger at rest draws a label whole or not at all', () => {
  const alphas = (labels: number, width: number, basis: string) => {
    const { ctx, calls } = fakeCtx();
    drawOne(ctx, palette(false), oneGeo(E, width, basis), frame(width, 200), labels);
    let a = 1;
    const out: [string, number][] = [];
    for (const c of calls) {
      if (c.op === '=globalAlpha') a = Number(c.args[0]);
      else if (c.op === 'restore') a = 1;
      else if (c.op === 'fillText') out.push([String(c.args[0]), a]);
    }
    return { out, calls };
  };
  let partial = 0;
  for (let w = 300; w <= 1400; w += 9) {
    for (const basis of ['tokens', 'cost']) {
      for (const [text, a] of alphas(1, w, basis).out) expect([w, basis, text, a]).toEqual([w, basis, text, 1]);
    }
    partial += alphas(0.5, w, 'tokens').out.filter(([, a]) => a > 0 && a < 1).length;
  }
  expect(partial).toBeGreaterThan(0);
});

test('a plate’s corner marks stand at least 4 px clear of the figure they frame', async () => {
  const { cropMarks, CROP, OUT } = await import('../lib/plates/frame');
  const { ctx, calls } = fakeCtx();
  const w = 600, h = 200;
  cropMarks(ctx, palette(false), w, h);
  const xs = calls.filter((c) => c.op === 'moveTo' || c.op === 'lineTo').map((c) => c.args as number[]);
  expect(xs).toHaveLength(12);
  for (const [x, y] of xs) {
    const clearX = Math.max(CROP - (x! + 0.5), x! - 0.5 - (CROP + w));
    const clearY = Math.max(CROP - (y! + 0.5), y! - 0.5 - (CROP + h));
    expect([x, y, Math.max(clearX, clearY) >= 4]).toEqual([x, y, true]);
  }
  expect(OUT).toBeLessThan(CROP);
});

test('Plate I stands on the basis: tokens above for tokens and count, dollars above for cost', () => {
  const t = oneGeo(E, 800, 'tokens');
  const c = oneGeo(E, 800, 'cost');
  const n = oneGeo(E, 800, 'count');
  expect(t.up).toBe(0);
  expect(c.up).toBe(1);
  expect(n.top).toEqual(t.top);
  const read = (g: typeof t) => g.top.find((s) => s.key === 'cacheRead')!.w;
  expect(read(t)).toBeGreaterThan(read(c) * 2);
  const out = (g: typeof t) => g.top.find((s) => s.key === 'output')!.w;
  expect(out(c)).toBeGreaterThan(out(t) * 5);
  expect(t.topStub.w).toBeGreaterThan(0);
  expect(t.bottomStub.w).toBe(0);
  expect(c.bottomStub.w).toBe(t.topStub.w);
  expect(c.topStub.w).toBe(0);
  expect(c.rule).toEqual(t.rule);
});

test('Plate I morphs segment by segment, and its figures switch at the half', () => {
  const t = oneGeo(E, 800, 'tokens');
  const c = oneGeo(E, 800, 'cost');
  expect(mixOne(t, c, 0)).toBe(t);
  expect(mixOne(t, c, 1)).toBe(c);
  const m = mixOne(t, c, 0.5);
  expect(m.up).toBeCloseTo(0.5, 6);
  const at = (g: typeof t) => g.top.find((s) => s.key === 'cacheRead')!.w;
  expect(at(m)).toBeCloseTo((at(t) + at(c)) / 2, 6);
  expect(mixOne(t, c, 0.4).top[0]!.share).toBe(t.top[0]!.share);
  expect(mixOne(t, c, 0.6).top[0]!.share).toBe(c.top[0]!.share);
});

test('the ledger draws without a long closed path; the saving is drawn hollow, and without a price there is no sum to draw', () => {
  const drawnAs = (e: typeof E) => {
    const { ctx, calls } = fakeCtx();
    drawOne(ctx, palette(false), oneGeo(e, 800, 'tokens'), frame(800, 200), 1);
    return { calls, texts: calls.filter((c) => c.op === 'fillText').map((c) => String(c.args[0]).toLowerCase()) };
  };
  const { calls, texts } = drawnAs(E);
  expect(texts).toContain('saved by caching');
  let since = 0, worst = 0;
  for (const c of calls) {
    if (c.op === 'beginPath') since = 0;
    if (c.op === 'moveTo') since++;
    if (c.op === 'closePath') worst = Math.max(worst, since);
  }
  expect(worst).toBeLessThan(4);
  // Never charged, so never filled: the saving's box is stroked, dashed, from the end of the cost to the full price.
  const { rule } = oneGeo(E, 800, 'tokens');
  const box = calls.filter((c) => c.op === 'strokeRect').map((c) => c.args as number[]).find((a) => Math.abs(a[0]! - 0.5 - rule.kept.x) < 1e-6)!;
  expect(box[2]).toBeCloseTo(rule.kept.w - 1, 6);
  expect(calls.some((c) => c.op === 'fillRect' && Math.abs((c.args[0] as number) - rule.kept.x) < 1e-6 && Math.abs((c.args[2] as number) - rule.kept.w) < 1e-6)).toBe(false);
  expect(drawnAs(weigh([usage({ input: 1000, output: 10 })])).texts).not.toContain('saved by caching');
});

test('hatches keep their lines anchored to the canvas', () => {
  const lines = (x: number) => {
    const { ctx, calls } = fakeCtx();
    fillKind(ctx, palette(false), 'vertical', x, 0, 40, 10);
    return calls.filter((c) => c.op === 'moveTo').map((c) => c.args[0]);
  };
  const a = new Set(lines(10)), b = new Set(lines(11));
  expect(a.size).toBeGreaterThan(0);
  const shared = [...a].filter((x) => b.has(x));
  expect(shared.length).toBeGreaterThan(a.size - 2);
});


test('every surface has a draw, and an unknown sequence clears and rests', () => {
  for (const [name, n] of Object.entries(plateSurfaces)) {
    const { ctx, calls } = fakeCtx();
    const args = name === 'card' ? [99999, '', false] : name === 'plateDays' ? [99999, false, true, -1, -1, -1, -1, false] : [99999, false, true, -1, -1, ''].slice(0, n);
    expect(drawPlate(name, args, ctx, frame(200, 100))).toBe(false);
    expect(calls.some((c) => c.op === 'clearRect')).toBe(true);
  }
  plates.clear();
});

const NOW = Date.UTC(2026, 10, 28, 12);
async function cardFor(list: Parameters<typeof import('../lib/assay').assayOf>[0], stack = '', weigh = 'cost') {
  const { assayOf } = await import('../lib/assay');
  const a = assayOf(list, { stack, weigh, epoch: NOW, zone: 'UTC', width: 1440 });
  return { a, card: plates.get(a.seq)!.data.card() };
}
/** The font a text is drawn in: the last one set before it. */
const fontOf = (calls: Call[], text: string) => calls.slice(0, calls.findIndex((c) => c.op === 'fillText' && c.args[0] === text)).findLast((c) => c.op === '=font')?.args[0];
const textsOf = (calls: Call[]) => calls.filter((c) => c.op === 'fillText').map((c) => String(c.args[0]));

test('the card is 1200 × 675 at any size, asks for no frame, and leads with what the page leads with', async () => {
  const { conv } = await import('./fixtures');
  const { a, card } = await cardFor([conv({}), conv({ harness: 'codex_cli', model: 'gpt-6.2-astra', vendor: 'openai' })]);
  const { ctx, calls } = fakeCtx();
  drawCard(ctx, palette(false), card, { names: false, frame: frame(600, 338) });
  const scale = calls.find((c) => c.op === 'scale')!;
  expect(scale.args[0]).toBeCloseTo(600 / CARD_W, 6);
  expect(scale.args[1]).toBeCloseTo(338 / CARD_H, 2);
  const texts = textsOf(calls);
  expect(texts).toContain(a.title);
  expect(texts).toContain(a.figure);
  expect(texts).toContain(`${a.unit}. ${a.saved}`);
  // Its heading is the page's, in the page's face for one.
  expect(fontOf(calls, a.title)).toBe(display(36));
  expect(card.figures.length).toBeGreaterThan(5);
  for (const [label, value] of card.figures) { expect(texts).toContain(label.toUpperCase()); expect(texts).toContain(value); }
  // Its calendar is there, in its own room, and has not wiped what was drawn before it.
  expect(texts.map((t) => t.toLowerCase())).toContain('nov');
  expect(calls.filter((c) => c.op === 'clearRect')).toHaveLength(1);
  expect(drawPlate('card', [a.seq, 'paper', false], fakeCtx().ctx, frame(1200, 675))).toBe(false);
});

test('the card names no conversation, project or model, and a filter only when it is asked to', async () => {
  const { conv } = await import('./fixtures');
  const list = [conv({ title: 'mend the lock' }), conv({ name: 'atrium', workspace: '/w/atrium', model: 'gpt-6.2-astra', vendor: 'openai', harness: 'codex_cli', tags: ['secret'] })];
  const { card } = await cardFor(list, 'in:atrium|-via:codex_cli');
  const drawn = (names: boolean) => { const { ctx, calls } = fakeCtx(); drawCard(ctx, palette(false), card, { names, frame: frame(1200, 675) }); return textsOf(calls).join(' '); };
  for (const name of ['mend the lock', 'atrium', 'siftd ', 'astra', 'opus', 'secret']) expect([name, drawn(false).includes(name)]).toEqual([name, false]);
  expect(drawn(false)).toContain('under 2 filters');
  expect(drawn(true)).toContain('in atrium  ·  not via Codex CLI');
});

test('the card’s labs stop before its slab does, however large their counts', async () => {
  const { labsIn } = await import('../lib/plates/card');
  const { conv } = await import('./fixtures');
  const { SLAB } = await import('../lib/plates/card');
  const { card } = await cardFor(['anthropic', 'openai', 'google', 'deepseek', 'qwen'].map((vendor) => conv({ vendor })));
  card.labs = card.labs.map((l) => ({ ...l, count: 98_765 }));
  const { ctx, calls } = fakeCtx();
  drawCard(ctx, palette(false), card, { names: false, frame: frame(1200, 675) });
  const said = calls.filter((c) => c.op === 'fillText' && String(c.args[0]).endsWith(' 98,765'));
  expect(said.length).toBeGreaterThan(0);
  for (const c of said) expect((c.args[1] as number) + String(c.args[0]).length * 6).toBeLessThanOrEqual(SLAB.x + SLAB.w);
  const px = (t: string) => t.length * 7;
  expect([labsIn(card.labs, 0, px), labsIn(card.labs, 1e6, px)]).toEqual([0, 5]);
});

test('the ledger’s swatches name the same token inks the canvas fills and hatches with', () => {
  const contract = readFileSync(join(import.meta.dir, '..', 'assay.contract'), 'utf8');
  const color = /fn swatchColor\(h: string\): string = (.+)/.exec(contract)![1]!;
  const image = /fn swatchImage\(h: string\): string =\n(.+)/.exec(contract)![1]!;
  const js = (body: string) => new Function('h', `return ${body.replace(/ == /g, ' === ').replace(/ or /g, ' || ')};`) as (h: string) => string;
  const swatchColor = js(color), swatchImage = js(image);
  for (const dark of [false, true]) {
    const p = palette(dark);
    const name = new Map<string, string>();
    for (const [k, v] of Object.entries(TOKENS)) if (!name.has(v[dark ? 1 : 0])) name.set(v[dark ? 1 : 0], k);
    for (const hatch of ['solid', 'mute', 'diagonal', 'vertical', 'cross', 'horizontal'] as const) {
      const { ctx, calls } = fakeCtx();
      fillKind(ctx, p, hatch, 0, 0, 40, 12);
      const fill = name.get(String(calls.find((c) => c.op === '=fillStyle')!.args[0]));
      expect(fill, hatch).toBe(swatchColor(hatch));
      const stroke = calls.find((c) => c.op === '=strokeStyle');
      if (stroke) expect(swatchImage(hatch), hatch).toContain(`${name.get(String(stroke.args[0]))} `);
      else expect(swatchImage(hatch), hatch).toBe('none');
    }
  }
});

test('on the assay what is pressed is a key or a name in its line, never a stamp', () => {
  const contract = readFileSync(join(import.meta.dir, '..', 'assay.contract'), 'utf8');
  const controls = contract.split('\n').filter((l) => /^\s*(button|link)\b/.test(l)).map((l) => l.trim());
  expect(controls.length).toBeGreaterThan(10);
  for (const l of controls) {
    expect([l, /class=(Key|Press|Meta)\b/.test(l)]).toEqual([l, true]);
  }
  const body = /fn standing\(query: string, token: string\): bool = (.+)/.exec(contract)![1]!;
  const standing = new Function('query', 'token', `return ${body.replace(/ and /g, ' && ').replace(/ != /g, ' !== ')};`) as (q: string, t: string) => boolean;
  const query = `?m=${encodeURIComponent('at:09|dow:tue|-in:siftd')}`;
  expect([standing(query, 'at:09'), standing(query, 'dow:tue'), standing(query, '-in:siftd'), standing(query, 'at:1'), standing('', 'at:09')]).toEqual([true, true, true, false, false]);
});

test('the hatches are a section: the stipple is aggregate fixed to the canvas, and a bar has its cut line', () => {
  const seeds = (x: number) => {
    const { ctx, calls } = fakeCtx();
    fillKind(ctx, palette(false), 'stipple', x, 0, 60, 24);
    return calls.filter((c) => c.op === 'fillRect').map((c) => `${c.args[0]},${c.args[1]}`);
  };
  const a = new Set(seeds(0)), b = seeds(8);
  expect(a.size).toBeGreaterThan(10);
  expect(b.filter((k) => a.has(k)).length).toBeGreaterThan(b.length * 0.8);
  const { ctx, calls } = fakeCtx();
  drawOne(ctx, palette(false), oneGeo(E, 800, 'tokens'), frame(800, 200), 1);
  const rects = calls.filter((c) => c.op === 'strokeRect');
  expect(rects.length).toBeGreaterThanOrEqual(2);
});


test('the dial is a surveyor’s: a graduated ring, stamped quarters, one needle on the busiest hour, in ink: gold is for what is kept', async () => {
  const { dialOf, HOUR_ANGLE } = await import('../lib/dial');
  const { drawDial, dialGeometry } = await import('../lib/plates/time');
  const hr = (h: number) => ({ start: Date.UTC(2026, 10, 16, h, 10) / 1000, weight: 1, lab: 'anthropic' });
  const dial = dialOf([hr(9), hr(14), hr(14), hr(14), hr(20)], 'UTC', ['anthropic']);
  expect(dial.busiest).toBe(14);
  const { ctx, calls } = fakeCtx();
  const p = palette(false);
  drawDial(ctx, p, { dial, oreOf: () => 'ore.clay', px: -1, py: -1, focus: '' }, frame(380, 380));
  const moves = calls.filter((c) => c.op === 'moveTo').length;
  expect(moves).toBeGreaterThanOrEqual(96);
  const fonts = calls.filter((c) => c.op === '=font').map((c) => String(c.args[0]));
  expect(fonts.some((f) => f.includes('Departure Mono'))).toBe(true);
  const texts = calls.filter((c) => c.op === 'fillText').map((c) => String(c.args[0]));
  for (const q of ['00', '06', '12', '18']) expect(texts).toContain(q);
  const g = dialGeometry(380);
  expect(calls.some((c) => [p.kept, p.keptWash].includes(String(c.args[0])))).toBe(false);
  const needle = calls.findLastIndex((c) => c.op === '=fillStyle' && c.args[0] === p.ink);
  expect(needle).toBeGreaterThan(-1);
  const tip = calls.slice(needle).find((c) => c.op === 'moveTo')!.args as number[];
  const angle = (Math.atan2(tip[0]! - g.cx, -(tip[1]! - g.cy)) + 2 * Math.PI) % (2 * Math.PI);
  expect(angle / HOUR_ANGLE).toBeCloseTo(14.5, 3);
  expect(Math.hypot(tip[0]! - g.cx, tip[1]! - g.cy)).toBeLessThan(g.rimInner);
  expect(calls.some((c) => c.op === '=shadowBlur' && Number(c.args[0]) > 0)).toBe(false);
});

test('the calendar drafts a tick for every week, longer where a month begins', async () => {
  const { daysOf } = await import('../lib/days');
  const { weekTicks } = await import('../lib/plates/time');
  const day = (m: number, d: number) => ({ start: Date.UTC(2026, m, d, 12) / 1000, weight: 1, lab: 'a' });
  const days = daysOf([day(0, 5), day(5, 10), day(10, 20)], { zone: 'UTC', width: 1100 });
  expect(days.form).toBe('bands');
  const { ctx, calls } = fakeCtx();
  weekTicks(ctx, palette(false), days);
  const ticks = calls.filter((c) => c.op === 'lineTo').map((c, i) => [calls.filter((k) => k.op === 'moveTo')[i]!.args, c.args] as const);
  const weeks = days.labels.filter((l) => l.kind === 'week').length;
  expect(ticks.length).toBe(weeks);
  const lengths = ticks.map(([a, b]) => Math.abs((b[1] as number) - (a[1] as number)));
  const months = days.labels.filter((l) => l.kind === 'month').length;
  expect(months).toBe(11);
  expect(lengths.filter((l) => l === 5).length).toBe(months);
  expect(lengths.filter((l) => l === 2).length).toBe(weeks - months);
});


test('the page is five sections under headings of one kind, the first the one lifted slab', () => {
  const contract = readFileSync(join(import.meta.dir, '..', 'assay.contract'), 'utf8');
  const sections = [...contract.matchAll(/^\s+Section\(title=("[^"]+"|assay\.title), id="(\w+)", crop=assay\.crop, lead=(true|false)\)/gm)].map((m) => [m[2], m[1], m[3]]);
  expect(sections).toEqual([['cost', 'assay.title', 'true'], ['when', '"When"', 'false'], ['what', '"On what"', 'false'], ['failed', '"What failed"', 'false'], ['saved', '"What caching saved"', 'false']]);
  expect(contract.match(/aria-level=2/g)).toHaveLength(1);
  expect(contract.match(/aria-level=1/g)).toHaveLength(1);
});

test('the card stands on its ground, lifted 6 px: a solid shadow by Day, a hollow outline by Night', async () => {
  const { conv } = await import('./fixtures');
  const { SLAB, LIFT } = await import('../lib/plates/card');
  const { card } = await cardFor([conv({})]);
  const day = fakeCtx(), dp = palette(false);
  drawCard(day.ctx, dp, card, { names: false, frame: frame(1200, 675) });
  const shadowAt = day.calls.findIndex((c) => c.op === '=fillStyle' && c.args[0] === dp.shadow);
  const offset = day.calls.slice(shadowAt).find((c) => c.op === 'fillRect')!.args;
  expect(offset).toEqual([SLAB.x + LIFT, SLAB.y + LIFT, SLAB.w, SLAB.h]);
  expect(day.calls.some((c) => c.op === '=lineWidth' && c.args[0] === 2)).toBe(true);
  const night = fakeCtx('#eaf0f6'), np = palette(true, true);
  drawCard(night.ctx, np, card, { names: false, frame: frame(1200, 675) });
  expect(night.calls.some((c) => c.op === '=fillStyle' && c.args[0] === np.shadow)).toBe(false);
  const blue = night.calls.findIndex((c) => c.op === '=strokeStyle' && c.args[0] === np.lineStrong);
  expect(blue).toBeGreaterThan(-1);
  const outline = night.calls.slice(blue).find((c) => c.op === 'strokeRect')!.args as number[];
  expect(outline[0]).toBeCloseTo(SLAB.x + LIFT + 0.75, 5);
  const fonts = day.calls.filter((c) => c.op === '=font').map((c) => String(c.args[0]));
  for (const face of ['Syne', 'Departure Mono', 'Martian Mono', 'Schibsted Grotesk']) expect(fonts.some((f) => f.includes(face)), face).toBe(true);
});

