import { describe, expect, test } from 'bun:test';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { flowOf, type FlowRecord } from '../lib/alluvial';
import { weigh, type Usage } from '../lib/economy';
import { HARNESS_MARKS, VENDOR_MARKS } from '../lib/marks';
import { cubicBezier, Morph, OUT } from '../lib/plates/ease';
import { drawFlow, flowMorph } from '../lib/plates/flow';
import { harnessGlyph, parsePath, vendorGlyph } from '../lib/plates/glyphs';
import { fillKind } from '../lib/plates/ink';
import { drawOne, mixOne, oneGeo } from '../lib/plates/one';
import { alpha, darkFromInk, palette, TOKENS } from '../lib/plates/palette';
import { Ring, morphs } from '../lib/plates/store';
import { drawCard, CARD_H, CARD_W } from '../lib/plates/card';
import { drawPlate, plateSurfaces, plates } from '../lib/plates';

// ---- A context that records what is drawn ------------------------------------------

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
      // `currentColor` reads back as the canvas's ink, as the recorder resolves it.
      state[key] = value === 'currentColor' ? fill : value;
      calls.push({ op: `=${key}`, args: [value] });
      return true;
    },
  });
  return { ctx: ctx as any, calls };
}
const frame = (w: number, h: number, time = 0, cause = 'args') => ({ time, mounted: 0, cause, causes: [cause], width: w, height: h, pixelWidth: w, pixelHeight: h, scale: 1 }) as any;

// ---- The palette is app.tamber's ---------------------------------------------------

test('the plates draw app.tamber’s colours, light and dark', () => {
  const tamber = readFileSync(join(import.meta.dir, '..', 'app.tamber'), 'utf8');
  for (const [token, [light, dark]] of Object.entries(TOKENS)) {
    const line = tamber.split('\n').find((l) => l.trim().startsWith(`${token} =`));
    expect(line, token).toBeDefined();
    expect(line!).toContain(`light-dark(${light}, ${dark})`);
  }
  expect(palette(false).ink).toBe('#131f2e');
  expect(palette(true).ores['ore.jade']).toBe('#54c6bd');
  // P3 only on obsidian, where the ores glow; paper keeps its sRGB inks.
  expect(palette(true, true).ores['ore.clay']).toStartWith('color(display-p3');
  expect(palette(false, true).ores['ore.clay']).toBe('#bc533b');
  expect(alpha('#102030', 0.5)).toBe('rgba(16, 32, 48, 0.500)');
  expect(alpha('color(display-p3 1 0 0)', 0.25)).toBe('color(display-p3 1 0 0 / 0.250)');
  expect(darkFromInk('#eaf0f6')).toBe(true);
  expect(darkFromInk('#131f2e')).toBe(false);
  expect(darkFromInk('rgb(234, 240, 246)')).toBe(true);
});

// ---- Time ----------------------------------------------------------------------------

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
  // A linear bezier is the identity.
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
  // Interrupted: back to 0 from where it is, not from 100.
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

// ---- Marks ---------------------------------------------------------------------------

test('every mark reads into moves, lines and curves, with finite numbers', () => {
  for (const table of [HARNESS_MARKS, VENDOR_MARKS]) {
    for (const [key, mark] of Object.entries(table)) {
      const ops = parsePath(mark.d);
      expect(ops.length, key).toBeGreaterThan(2);
      expect(ops[0]![0], key).toBe('M');
      for (const op of ops) for (const n of op.slice(1) as number[]) expect(Number.isFinite(n), key).toBe(true);
    }
  }
  // An arc becomes cubics that end where it ends.
  const arc = parsePath('M0 0A10 10 0 0 1 20 0');
  expect(arc.every((o) => o[0] === 'M' || o[0] === 'C')).toBe(true);
  const last = arc[arc.length - 1]!;
  expect(last.slice(-2)).toEqual([20, 0]);
  // H, V and relative commands.
  expect(parsePath('M1 1H5V4h-2v-1z')).toEqual([['M', 1, 1], ['L', 5, 1], ['L', 5, 4], ['L', 3, 4], ['L', 3, 3], ['Z']]);
  expect(harnessGlyph('codex_cli').evenodd).toBe(true);
  expect(vendorGlyph('nobody').ops.length).toBeGreaterThan(0);
});

// ---- Plate I --------------------------------------------------------------------------

const usage = (over: Partial<Usage>): Usage => ({
  input: 0, cacheRead: 0, cacheWrite5m: 0, cacheWrite1h: 0, cacheWriteOther: 0, output: 0, reasoning: 0,
  cost: null, costUncached: null, costCacheRead: null, costCacheWrite: null, costOutput: null, dividend: null, ...over,
});
const E = weigh([
  usage({ input: 1_000_000, cacheRead: 950_000, cacheWrite5m: 20_000, cacheWrite1h: 10_000, output: 40_000, reasoning: 5_000, cost: 2, costUncached: 0.2, costCacheRead: 0.5, costCacheWrite: 0.3, costOutput: 1, dividend: 8 }),
  usage({ input: 200_000, cacheRead: 0, output: 10_000 }),
]);

test('Plate I at rest draws a label whole or not at all, and its small pyrite text in the deeper brass', () => {
  // The alpha each text is drawn at, the recorder's globalAlpha carried across saves as set.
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
    // Mid-morph the names may fade with it (and only then).
    partial += alphas(0.5, w, 'tokens').out.filter(([, a]) => a > 0 && a < 1).length;
  }
  expect(partial).toBeGreaterThan(0);
  // "caching kept $…" is 10.5 px: kept.ink, never the fill pyrite.
  const p = palette(false);
  const { calls } = alphas(1, 900, 'tokens');
  const at = calls.findIndex((c) => c.op === 'fillText' && String(c.args[0]).startsWith('caching kept'));
  expect(at).toBeGreaterThan(-1);
  expect(calls.slice(0, at).filter((c) => c.op === '=fillStyle').at(-1)!.args[0]).toBe(p.keptInk);
});

test('a plate’s corner marks stand at least 4 px clear of the figure they frame', async () => {
  const { cropMarks, CROP, OUT } = await import('../lib/plates/frame');
  const { ctx, calls } = fakeCtx();
  const w = 600, h = 200;
  cropMarks(ctx, palette(false), w, h);
  const xs = calls.filter((c) => c.op === 'moveTo' || c.op === 'lineTo').map((c) => c.args as number[]);
  expect(xs).toHaveLength(12);
  // Every point of a mark lies in the crop margin, its 1 px line 4 px or more outside the trim on one axis.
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
  // The cache-read field collapses from tokens to dollars.
  const read = (g: typeof t) => g.top.find((s) => s.key === 'cacheRead')!.w;
  expect(read(t)).toBeGreaterThan(read(c) * 2);
  // Output swells.
  const out = (g: typeof t) => g.top.find((s) => s.key === 'output')!.w;
  expect(out(c)).toBeGreaterThan(out(t) * 5);
  // The unpriced stub is on the tokens bar, wherever that is; dollars cannot reach it.
  expect(t.topStub.w).toBeGreaterThan(0);
  expect(t.bottomStub.w).toBe(0);
  expect(c.bottomStub.w).toBe(t.topStub.w);
  expect(c.topStub.w).toBe(0);
  // The rule does not depend on the basis.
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

test('Plate I draws without a long closed path, and says "–" for what has no price', () => {
  const { ctx, calls } = fakeCtx();
  drawOne(ctx, palette(false), oneGeo(E, 800, 'tokens'), frame(800, 200), 1);
  const texts = calls.filter((c) => c.op === 'fillText').map((c) => String(c.args[0]));
  expect(texts).toContain('–');
  expect(texts.some((t) => t.startsWith('paid $'))).toBe(true);
  expect(texts.some((t) => t.includes('at full price'))).toBe(true);
  // Every path is short: no closePath after hundreds of subpaths.
  let since = 0, worst = 0;
  for (const c of calls) {
    if (c.op === 'beginPath') since = 0;
    if (c.op === 'moveTo') since++;
    if (c.op === 'closePath') worst = Math.max(worst, since);
  }
  expect(worst).toBeLessThan(4);
  // Nothing priced: the rule says so instead of drawing a zero.
  const none = weigh([usage({ input: 1000, output: 10 })]);
  const { ctx: c2, calls: k2 } = fakeCtx();
  drawOne(c2, palette(false), oneGeo(none, 800, 'tokens'), frame(800, 200), 1);
  expect(k2.some((c) => c.op === 'fillText' && String(c.args[0]).includes('no known price'))).toBe(true);
});

test('hatches keep their lines anchored to the canvas', () => {
  const lines = (x: number) => {
    const { ctx, calls } = fakeCtx();
    fillKind(ctx, palette(false), 'vertical', x, 0, 40, 10);
    return calls.filter((c) => c.op === 'moveTo').map((c) => c.args[0]);
  };
  // Shifted by a pixel, the same lines are drawn (clipped elsewhere), not re-phased.
  const a = new Set(lines(10)), b = new Set(lines(11));
  expect(a.size).toBeGreaterThan(0);
  const shared = [...a].filter((x) => b.has(x));
  expect(shared.length).toBeGreaterThan(a.size - 2);
});

// ---- Plate II -------------------------------------------------------------------------

const records: FlowRecord[] = [
  { harness: 'claude_code', lab: 'anthropic', model: 'claude-opus-5-5', workspace: 'siftd', weight: 10, bill: [{ key: 'cacheRead', weight: 8 }, { key: 'output', weight: 2 }] },
  { harness: 'codex_cli', lab: 'openai', model: 'gpt-6.2-astra', workspace: 'portal', weight: 4, bill: [{ key: 'unpriced', weight: 4 }] },
];
const look = { name: (_: string, v: string) => v, mesh: (s: string, v: string) => `${s}:${v}`, ore: (s: string, v: string) => (s === 'lab' ? (v === 'anthropic' ? 'ore.clay' : 'ore.jade') : null) };

test('the flow draws ribbons in their lab’s ore, and lights a lineage then rests', () => {
  const flow = flowOf(records, { width: 600, height: 300 }, look);
  flowMorph.snap({ flow, vertical: false });
  const { ctx, calls } = fakeCtx();
  const p = palette(false);
  const resting = drawFlow(ctx, p, { geo: { flow, vertical: false }, moving: false, lit: '', still: false, labOf: () => 'anthropic' }, frame(750, 330, 0), 1);
  expect(resting).toBe(false);
  const fills = calls.filter((c) => c.op === '=fillStyle').map((c) => String(c.args[0]));
  expect(fills.some((f) => f.startsWith('rgba(188, 83, 59'))).toBe(true);
  // By Day a ribbon is a flat translucent band with an edge in the fuller ore; nothing is blurred.
  const strokes = calls.filter((c) => c.op === '=strokeStyle').map((c) => String(c.args[0]));
  expect(fills.some((f) => f === 'rgba(188, 83, 59, 0.300)')).toBe(true);
  expect(strokes.some((f) => f === 'rgba(188, 83, 59, 0.750)')).toBe(true);
  expect(calls.some((c) => c.op === '=shadowBlur' && Number(c.args[0]) > 0)).toBe(false);
  // Nodes are hard bars in ink.
  expect(fills).toContain(p.ink);
  // Lit: the fade asks for frames for 120 ms, then stops.
  const lit = { geo: { flow, vertical: false }, moving: false, lit: 'harness:codex_cli', still: false, labOf: () => 'openai' };
  expect(drawFlow(fakeCtx().ctx, p, lit, frame(750, 330, 1000), 1)).toBe(true);
  expect(drawFlow(fakeCtx().ctx, p, lit, frame(750, 330, 1200), 1)).toBe(false);
  // By Night a dim fill with lit edges, and still no blur.
  // (Unlit from 2000, the fade back runs 120 ms: read it once it has rested.)
  drawFlow(fakeCtx('#eaf0f6').ctx, palette(true, true), { ...lit, lit: '' }, frame(750, 330, 2000), 1);
  const { ctx: d, calls: dc } = fakeCtx('#eaf0f6');
  expect(drawFlow(d, palette(true, true), { ...lit, lit: '' }, frame(750, 330, 2200), 1)).toBe(false);
  const nightFill = dc.filter((c) => c.op === '=fillStyle').map((c) => String(c.args[0])).find((f) => f.startsWith('color(display-p3'))!;
  const nightEdge = dc.filter((c) => c.op === '=strokeStyle').map((c) => String(c.args[0])).find((f) => f.startsWith('color(display-p3'))!;
  expect(nightFill).toEndWith('/ 0.160)');
  expect(nightEdge).toEndWith('/ 0.850)');
  expect(dc.some((c) => c.op === '=shadowBlur' && Number(c.args[0]) > 0)).toBe(false);
});

// ---- The roster ------------------------------------------------------------------------

test('every surface has a draw, and an unknown sequence clears and rests', () => {
  for (const [name, n] of Object.entries(plateSurfaces)) {
    const { ctx, calls } = fakeCtx();
    const args = name === 'card' ? [99999, '', false, true] : name === 'swarm' ? [99999, false] : name === 'plateDays' ? [99999, false, true, -1, -1, -1, -1, false] : [99999, false, true, -1, -1, ''].slice(0, n);
    expect(drawPlate(name, args, ctx, frame(200, 100))).toBe(false);
    expect(calls.some((c) => c.op === 'clearRect')).toBe(true);
  }
  plates.clear();
});

test('the card is 1200 × 675 at any size: drawn once, scaled, and never asks for a frame', async () => {
  const { assayOf } = await import('../lib/assay');
  const { conv } = await import('./fixtures');
  const a = assayOf([conv({}), conv({ harness: 'codex_cli', model: 'gpt-6.2-astra', vendor: 'openai' })], [], { stack: '', weigh: 'tokens', epoch: Date.UTC(2026, 10, 28), offset: 0, width: 1440, stats: null });
  const kept = plates.get(a.seq)!;
  const { ctx, calls } = fakeCtx();
  drawCard(ctx, palette(false), kept.data.card, { names: false, frame: frame(600, 338) });
  const scale = calls.find((c) => c.op === 'scale')!;
  expect(scale.args[0]).toBeCloseTo(600 / CARD_W, 6);
  expect(scale.args[1]).toBeCloseTo(338 / CARD_H, 2);
  const texts = calls.filter((c) => c.op === 'fillText').map((c) => String(c.args[0]));
  // The dividend, never a conversation's words, and no workspace names unless asked.
  expect(texts.some((t) => t.startsWith('$'))).toBe(true);
  expect(texts.join(' ')).not.toContain('open 1');
  expect(texts.join(' ')).not.toContain('siftd ');
  expect(drawPlate('card', [a.seq, 'paper', false, true], fakeCtx().ctx, frame(1200, 675))).toBe(false);
  // Out of view, the card draws nothing at all.
  const off = fakeCtx();
  drawPlate('card', [a.seq, 'paper', false, false], off.ctx, frame(1200, 675));
  expect(off.calls.length).toBe(0);
});

// ---- The legend is the canvas's ink ----------------------------------------------------------

test('Plate I’s legend swatches name the same token inks the canvas fills and hatches with', () => {
  const contract = readFileSync(join(import.meta.dir, '..', 'assay.contract'), 'utf8');
  const color = /fn swatchColor\(h: string\): string = (.+)/.exec(contract)![1]!;
  const image = /fn swatchImage\(h: string\): string =\n(.+)/.exec(contract)![1]!;
  // The contract's two functions, read as JavaScript (they are ternaries over strings).
  const js = (body: string) => new Function('h', `return ${body.replace(/ == /g, ' === ').replace(/ or /g, ' || ')};`) as (h: string) => string;
  const swatchColor = js(color), swatchImage = js(image);
  for (const dark of [false, true]) {
    const p = palette(dark);
    // A colour's first token (by Day ink, shadow and line.strong are one colour; ink is the name).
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

test('the assay’s plates are minted specimens: each numeral the rare large stamp; a floor’s marks in ink; no text in the faint ink', () => {
  const contract = readFileSync(join(import.meta.dir, '..', 'assay.contract'), 'utf8');
  const head = contract.split('\ncomponent PlateHead\n')[1]!.split('\n\n')[0]!;
  expect(head).toContain('${roman(n)}` class=Stamp font-size=22 line-height="24px"');
  expect(head).toContain('text title class=Stamp color="ink.soft"');
  expect(contract).toContain('text "section VI" class=Stamp font-size=22 line-height="24px"');
  // Hue is the lab's alone: a service's mark is ink, as on the pan's strip.
  const floor = contract.split('\ncomponent FloorLine\n')[1]!.split('\n\n')[0]!;
  expect(floor).toContain('row gap=3 flex="0 0 3.4rem" color="ink.soft" aria-hidden=true');
  // A floor's labels are tags, as the list's are: the stamp face in a 1 px box of the faint ink.
  expect(contract).toMatch(/for l in sheet\.labels key=l\.label\n\s*button press=pick\(l\.token\)[^\n]*\n\s*text `\$\{l\.label\} \$\{l\.value\}` class=Tag padding="1px 4px" border="1px solid var\(--ink\.faint\)" border-radius=2/);
  // `ink.faint` is for hairlines and marks, never text (a "–" is the quiet ink).
  for (const l of contract.split('\n').filter((l) => /^\s*text\b/.test(l))) expect([l.trim(), l.includes('"ink.faint"')]).toEqual([l.trim(), false]);
});

test('on the assay a control is a key, never a caption: no pressable stamp, no resting pyrite, no glyph in a stamp', () => {
  const contract = readFileSync(join(import.meta.dir, '..', 'assay.contract'), 'utf8');
  const controls = contract.split('\n').filter((l) => /^\s*(button|link)\b/.test(l)).map((l) => l.trim());
  expect(controls.length).toBeGreaterThan(20);
  for (const l of controls) {
    // A pressable thing set in the stamp face reads as a caption: a stamp that presses is a boxed key.
    expect([l, /class=Stamp\b/.test(l)]).toEqual([l, false]);
    // Pyrite on a control only while it is open or latched, never as its resting colour.
    expect([l, /color="kept(\.ink)?"/.test(l)]).toEqual([l, false]);
  }
  // The disclosures, a floor's open and the notes open as keys, latched in pyrite while open.
  const disclose = contract.split('\ncomponent Disclose\n')[1]!.split('\n\n')[0]!;
  expect(disclose).toContain('class=Key');
  expect(disclose).toContain('border-color=(open ? "kept" : "line.strong") background-color=(open ? "kept.wash" : "raised") color=(open ? "kept.ink" : "ink.soft")');
  // The hours and the weekdays are switches for their meshes, latched while the mesh stands.
  for (const v of ['h', 'd']) expect(contract).toContain(`aria-pressed=standing(query, ${v}.token)`);
  const body = /fn standing\(query: string, token: string\): bool = (.+)/.exec(contract)![1]!;
  const standing = new Function('query', 'token', `return ${body.replace(/ and /g, ' && ').replace(/ != /g, ' !== ')};`) as (q: string, t: string) => boolean;
  const query = `?m=${encodeURIComponent('at:09|dow:tue|-in:siftd')}`;
  expect([standing(query, 'at:09'), standing(query, 'dow:tue'), standing(query, '-in:siftd'), standing(query, 'at:1'), standing('', 'at:09')]).toEqual([true, true, true, false, false]);
  // A stamp's face is ASCII: no drawn triangle says open or shut (the latch does).
  expect(contract).not.toMatch(/[▾▴]/);
});

test('the hatches are a section: the stipple is aggregate fixed to the canvas, and a bar has its cut line', () => {
  const seeds = (x: number) => {
    const { ctx, calls } = fakeCtx();
    fillKind(ctx, palette(false), 'stipple', x, 0, 60, 24);
    return calls.filter((c) => c.op === 'fillRect').map((c) => `${c.args[0]},${c.args[1]}`);
  };
  // Shifted, the same seeds lie where they lay (the aggregate is the canvas's, not the region's).
  const a = new Set(seeds(0)), b = seeds(8);
  expect(a.size).toBeGreaterThan(10);
  expect(b.filter((k) => a.has(k)).length).toBeGreaterThan(b.length * 0.8);
  // The bar's cut line: one rectangle round the priced run, in the ink.
  const { ctx, calls } = fakeCtx();
  drawOne(ctx, palette(false), oneGeo(E, 800, 'tokens'), frame(800, 200), 1);
  const rects = calls.filter((c) => c.op === 'strokeRect');
  expect(rects.length).toBeGreaterThanOrEqual(2);
});

// ---- Plates III and IV ------------------------------------------------------------------------

test('the dial is a surveyor’s: a graduated ring, stamped quarters, one pyrite needle on the busiest hour', async () => {
  const { dialOf, HOUR_ANGLE } = await import('../lib/dial');
  const { drawDial, dialGeometry } = await import('../lib/plates/time');
  const hr = (h: number) => ({ start: Date.UTC(2026, 10, 16, h, 10) / 1000, weight: 1, lab: 'anthropic' });
  const dial = dialOf([hr(9), hr(14), hr(14), hr(14), hr(20)], 0, ['anthropic']);
  expect(dial.busiest).toBe(14);
  const { ctx, calls } = fakeCtx();
  const p = palette(false);
  drawDial(ctx, p, { dial, oreOf: () => 'ore.clay', px: -1, py: -1, focus: '' }, frame(380, 380));
  // The graduation: 96 ticks, a quarter hour each, in one stroke.
  const moves = calls.filter((c) => c.op === 'moveTo').length;
  expect(moves).toBeGreaterThanOrEqual(96);
  // The quarters are stamped, not set in the telemetry face.
  const fonts = calls.filter((c) => c.op === '=font').map((c) => String(c.args[0]));
  expect(fonts.some((f) => f.includes('Departure Mono'))).toBe(true);
  const texts = calls.filter((c) => c.op === 'fillText').map((c) => String(c.args[0]));
  for (const q of ['00', '06', '12', '18']) expect(texts).toContain(q);
  // One pyrite needle: its tip on the busiest hour's middle, inside the rim.
  const g = dialGeometry(380);
  const kept = calls.findIndex((c) => c.op === '=fillStyle' && c.args[0] === p.kept);
  expect(kept).toBeGreaterThan(-1);
  const tip = calls.slice(kept).find((c) => c.op === 'moveTo')!.args as number[];
  const angle = (Math.atan2(tip[0]! - g.cx, -(tip[1]! - g.cy)) + 2 * Math.PI) % (2 * Math.PI);
  expect(angle / HOUR_ANGLE).toBeCloseTo(14.5, 3);
  expect(Math.hypot(tip[0]! - g.cx, tip[1]! - g.cy)).toBeLessThan(g.rimInner);
  // Nothing on the dial blurs.
  expect(calls.some((c) => c.op === '=shadowBlur' && Number(c.args[0]) > 0)).toBe(false);
});

test('the calendar drafts a tick for every week, longer where a month begins', async () => {
  const { daysOf } = await import('../lib/days');
  const { weekTicks } = await import('../lib/plates/time');
  const day = (m: number, d: number) => ({ start: Date.UTC(2026, m, d, 12) / 1000, weight: 1, lab: 'a' });
  const days = daysOf([day(0, 5), day(5, 10), day(10, 20)], { utcOffset: 0, width: 1100 });
  expect(days.form).toBe('bands');
  const { ctx, calls } = fakeCtx();
  weekTicks(ctx, palette(false), days);
  const ticks = calls.filter((c) => c.op === 'lineTo').map((c, i) => [calls.filter((k) => k.op === 'moveTo')[i]!.args, c.args] as const);
  const weeks = days.labels.filter((l) => l.kind === 'week').length;
  expect(ticks.length).toBe(weeks);
  const lengths = ticks.map(([a, b]) => Math.abs((b[1] as number) - (a[1] as number)));
  // Twelve months begin in the year's band: twelve long ticks, the rest short.
  expect(lengths.filter((l) => l === 5).length).toBe(12);
  expect(lengths.filter((l) => l === 2).length).toBe(weeks - 12);
});

// ---- The struck certificate --------------------------------------------------------------------

test('the certificate is struck: its hallmark’s figures are the card’s own, an unknown one blank', async () => {
  const { assayOf } = await import('../lib/assay');
  const { conv, usageOf } = await import('./fixtures');
  const { hallmarkOf } = await import('../lib/plates/card');
  const epoch = Date.UTC(2026, 10, 28, 23, 30);
  const a = assayOf([conv({}), conv({ harness: 'codex_cli', model: 'gpt-6.2-astra', vendor: 'openai' })], [], { stack: 'by:anthropic|-via:codex_cli', weigh: 'tokens', epoch, offset: 60, width: 1440, stats: null });
  const card = plates.get(a.seq)!.data.card;
  // The fineness is the cache share in millesimal; the office, the sift's meshes (the second turned over);
  // the date, the viewer's own day it was struck (23:30 UTC is the 29th at +01:00).
  expect(card.fineness).toBe(Math.round(card.hitShare * 1000));
  expect(card.meshes).toEqual([false, true]);
  expect(card.struck).toBe('2026-11-29');
  expect(card.issued).toBe('29 Nov 2026');
  const punches = hallmarkOf(card);
  expect(punches.map((x) => x.kind)).toEqual(['maker', 'fineness', 'office', 'date']);
  expect(punches[1]!.text).toBe(String(card.fineness).padStart(3, '0'));
  expect(punches[3]!.text).toBe('2026-11-29');
  // Nothing read from input: the fineness punch is struck blank, never 000.
  const none = assayOf([conv({ usage: usageOf(0, null) })], [], { stack: '', weigh: 'tokens', epoch, offset: 0, width: 1440, stats: null });
  const blank = plates.get(none.seq)!.data.card;
  expect(blank.fineness).toBeNull();
  expect(hallmarkOf(blank)[1]!.text).toBe('');
  expect(blank.meshes).toEqual([]);
});

test('the page’s certificate is struck as the card is: its hallmark in the foot, the office stamped ALL with no mesh standing', async () => {
  const { assayOf } = await import('../lib/assay');
  const { conv } = await import('./fixtures');
  const { hallmarkLayout, hallmarkOf, PUNCH_H } = await import('../lib/plates/card');
  const epoch = Date.UTC(2026, 10, 28, 12);
  const a = assayOf([conv({})], [], { stack: '', weigh: 'tokens', epoch, offset: 0, width: 1440, stats: null });
  const card = plates.get(a.seq)!.data.card;
  // No mesh standing: the whole pan was assayed, and the office says so in its stamp.
  expect(hallmarkOf(card)[2]!.text).toBe('ALL');
  // The view sizes the canvas by the layout: one row on a wide page.
  expect([a.hallmarkW, a.hallmarkH]).toEqual([Math.ceil(hallmarkLayout(card).w), PUNCH_H]);
  // The surface strikes the four punches with their figures, and asks for no frame.
  const { ctx, calls } = fakeCtx();
  expect(drawPlate('hallmark', [a.seq], ctx, frame(a.hallmarkW, a.hallmarkH))).toBe(false);
  const texts = calls.filter((c) => c.op === 'fillText').map((c) => String(c.args[0]));
  for (const t of [String(card.fineness).padStart(3, '0'), 'ALL', card.struck]) expect(texts).toContain(t);
  // With meshes standing, one fin a mesh; on a narrow page the punches break into rows the slab holds.
  const narrow = assayOf([conv({})], [], { stack: 'by:anthropic|-via:codex_cli|tool:edit', weigh: 'tokens', epoch, offset: 0, width: 390, stats: null });
  expect(hallmarkOf(plates.get(narrow.seq)!.data.card)[2]!.text).toBe('');
  expect(narrow.hallmarkW).toBeLessThanOrEqual(narrow.bodyW);
  expect(narrow.hallmarkH).toBe(2 * PUNCH_H + 8);
});

test('the page’s hero says its figures as the card does, and its foot carries the card’s legends beside the punches (under them when narrow)', async () => {
  const { assayOf, legendsOf, LEGEND_CLEAR } = await import('../lib/assay');
  const { conv } = await import('./fixtures');
  const { hallmarkLayout, legendOf, pct1, pricedLine } = await import('../lib/plates/card');
  const { dollars } = await import('../lib/format');
  const epoch = Date.UTC(2026, 10, 28, 12);
  const pan = [conv({}), conv({}), conv({ harness: 'codex_cli', model: 'gpt-6.2-astra', vendor: 'openai' }), conv({ harness: 'antigravity_cli', model: 'gemini-3-pro', vendor: 'google' })];
  for (const width of [1440, 1280, 390]) {
    const a = assayOf(pan, [], { stack: '', weigh: 'tokens', epoch, offset: 0, width, stats: null });
    const card = plates.get(a.seq)!.data.card;
    // One wording and one precision: the card's.
    if (card.full !== null && card.paid !== null && card.fineness !== null) {
      expect(a.heroLine).toContain(`of ${dollars(card.full)} at full price · paid ${dollars(card.paid)}`);
      expect(a.heroCache).toBe(`${pct1(card.hitShare)} cached`);
    }
    const figure = Object.fromEntries(a.certificate.map((f) => [f.label, f.value]));
    expect(figure['from cache']).toBe(card.fineness === null ? '–' : pct1(card.hitShare));
    expect(figure.priced).toBe(`${pct1(card.pricedShare)} of tokens`);
    // The legends: the card's marks and counts, services in ink and labs in their ores, and its priced line.
    expect(a.legendPriced).toBe(pricedLine(card));
    expect(a.legendVia.map((l) => [l.mark, l.count, l.ore])).toEqual(card.harnesses.slice(0, a.legendVia.length).map((h) => [h.key, h.count.toLocaleString('en-US'), 'ink']));
    expect(a.legendBy.map((l) => l.mark)).toEqual(card.labs.slice(0, a.legendBy.length).map((l) => l.key));
    expect(a.legendBy.map((l) => l.ore)).toEqual(a.legendBy.map((l) => (l.mark === 'anthropic' ? 'ore.clay' : l.mark === 'openai' ? 'ore.jade' : l.mark === 'google' ? 'ore.lapis' : 'ore.slate')));
    // Beside the punches on a wide page, 40 px clear; under them on a narrow one; never wider than the slab's text.
    const m = { 1440: true, 1280: true, 390: false }[width];
    const placed = legendsOf(card, a.bodyW + (a.twoCols ? 44 + a.marginW : 0), a.hallmarkW);
    expect(placed.beside).toBe(m);
    const box = (t: string, px: number) => Math.ceil(t.length * 0.65 * px);
    const fit = legendOf(card, placed.beside ? a.bodyW + (a.twoCols ? 44 + a.marginW : 0) - a.hallmarkW - LEGEND_CLEAR : a.bodyW, box);
    expect([fit.hs, fit.ls]).toEqual([a.legendVia.length, a.legendBy.length]);
    expect(a.hallmarkW).toBe(Math.ceil(hallmarkLayout(card, a.bodyW + (a.twoCols ? 44 + a.marginW : 0)).w));
  }
  // The view lays them in the boxes the fit counts: whole-pixel Martian Mono, a 14 px mark 5 px before its count,
  // 16 between items, 10 between the kinds.
  const contract = readFileSync(join(import.meta.dir, '..', 'assay.contract'), 'utf8');
  expect(contract).toContain('fn monoBox(s: string, px: number): number = ceil(s.length * 0.65 * px)');
  const foot = contract.slice(contract.indexOf('testId="hallmark"'), contract.indexOf('testId="hero-priced"'));
  expect(foot).toContain('column flex="none" margin-left="auto" align-items="flex-end" gap=4 aria-hidden=true testId="hero-legend"');
  expect(foot).toContain('row flex="none" height=34 align-items="center"');
  expect(foot.match(/row flex="none" align-items="center" gap=5 margin-right=/g)).toHaveLength(2);
  expect(foot.match(/Mark\(name=l\.mark, size=14\)/g)).toHaveLength(2);
  expect(foot).toContain('view flex="none" width=(10 + monoBox("by", 11)) padding-left=10 margin-right=7 box-sizing="border-box"');
});

test('the page’s hero is its one struck slab: a 2 px ink border, lifted 6 px by the slab recipe; the plates lie flat', () => {
  const contract = readFileSync(join(import.meta.dir, '..', 'assay.contract'), 'utf8');
  const style = (name: string) => contract.split(`\nstyle ${name}\n`)[1]!.split('\n\n')[0]!;
  expect(style('Struck')).toContain('border="2px solid var(--ink)"');
  expect(style('Struck')).toContain('box-shadow="6px 6px 0 -1px var(--slab.fill), 6px 6px 0 0 var(--slab.edge)"');
  expect(style('Specimen')).not.toContain('box-shadow');
  expect(contract.match(/class=Struck\b/g)!.length).toBe(1);
  expect(contract).toMatch(/class=Struck[^\n]*testId="hero-slab"/);
  expect(contract).toContain('canvas surface=hallmark(assay.seq)');
  // Its line of figures never ends on a separator: each `·` is bound to the figure after it.
  expect(contract).toContain('for part, i in assay.heroLine.split(" · ") key=i');
});

test('the certificate stands on its ground, lifted 6 px: a solid shadow by Day, a hollow outline by Night', async () => {
  const { assayOf } = await import('../lib/assay');
  const { conv } = await import('./fixtures');
  const { SLAB, LIFT } = await import('../lib/plates/card');
  const a = assayOf([conv({})], [], { stack: '', weigh: 'tokens', epoch: Date.UTC(2026, 10, 28), offset: 0, width: 1440, stats: null });
  const card = plates.get(a.seq)!.data.card;
  const day = fakeCtx(), dp = palette(false);
  drawCard(day.ctx, dp, card, { names: false, frame: frame(1200, 675) });
  // By Day the offset is filled with the shadow, at the slab's size, LIFT down and right.
  const shadowAt = day.calls.findIndex((c) => c.op === '=fillStyle' && c.args[0] === dp.shadow);
  const offset = day.calls.slice(shadowAt).find((c) => c.op === 'fillRect')!.args;
  expect(offset).toEqual([SLAB.x + LIFT, SLAB.y + LIFT, SLAB.w, SLAB.h]);
  // The slab's border is 2 px of ink.
  expect(day.calls.some((c) => c.op === '=lineWidth' && c.args[0] === 2)).toBe(true);
  // By Night nothing casts: the displaced slab is a 1.5 px outline in the structural blue, nothing filled.
  const night = fakeCtx('#eaf0f6'), np = palette(true, true);
  drawCard(night.ctx, np, card, { names: false, frame: frame(1200, 675) });
  expect(night.calls.some((c) => c.op === '=fillStyle' && c.args[0] === np.shadow)).toBe(false);
  const blue = night.calls.findIndex((c) => c.op === '=strokeStyle' && c.args[0] === np.lineStrong);
  expect(blue).toBeGreaterThan(-1);
  const outline = night.calls.slice(blue).find((c) => c.op === 'strokeRect')!.args as number[];
  expect(outline[0]).toBeCloseTo(SLAB.x + LIFT + 0.75, 5);
  // Struck in the bundled faces: the display numeral, the stamp, the telemetry.
  const fonts = day.calls.filter((c) => c.op === '=font').map((c) => String(c.args[0]));
  for (const face of ['Syne', 'Departure Mono', 'Martian Mono', 'Schibsted Grotesk']) expect(fonts.some((f) => f.includes(face)), face).toBe(true);
});

test('the certificate’s legends carry their captions: `via` before the services, `by` before the labs, in the quiet ink', async () => {
  const { assayOf } = await import('../lib/assay');
  const { conv } = await import('./fixtures');
  const a = assayOf([conv({}), conv({ harness: 'codex_cli', model: 'gpt-6.2-astra', vendor: 'openai' })], [], { stack: '', weigh: 'tokens', epoch: Date.UTC(2026, 10, 28), offset: 0, width: 1440, stats: null });
  const card = plates.get(a.seq)!.data.card;
  for (const dark of [false, true]) {
    const p = palette(dark, true);
    const { ctx, calls } = fakeCtx(dark ? '#eaf0f6' : '#131f2e');
    drawCard(ctx, p, card, { names: false, frame: frame(1200, 675) });
    const at = (t: string) => calls.findIndex((c) => c.op === 'fillText' && c.args[0] === t);
    const via = at('via'), by = at('by');
    expect([via > -1, by > via]).toEqual([true, true]);
    for (const i of [via, by]) {
      const before = calls.slice(0, i);
      expect(before.filter((c) => c.op === '=fillStyle').at(-1)!.args[0]).toBe(p.inkMute);
      expect(String(before.filter((c) => c.op === '=font').at(-1)!.args[0])).toContain('Martian Mono');
    }
    // Each caption stands before its own kind's counts, on the same line.
    const x = (i: number) => calls[i]!.args[1] as number;
    const count = (n: number) => calls.findIndex((c, k) => k > via && c.op === 'fillText' && c.args[0] === String(n));
    expect(x(via)).toBeLessThan(x(count(card.harnesses[0]!.count)));
    expect(x(by)).toBeGreaterThan(x(count(card.harnesses.at(-1)!.count)));
    expect(calls[via]!.args[2]).toBe(calls[by]!.args[2]);
  }
});

test('the certificate’s marks never run past its slab, however large their counts', async () => {
  const { assayOf } = await import('../lib/assay');
  const { conv } = await import('./fixtures');
  const { SLAB } = await import('../lib/plates/card');
  const many = ['claude_code', 'codex_cli', 'antigravity_cli', 'pi', 'aider'].flatMap((h, i) => Array.from({ length: 3 }, () => conv({ harness: h, vendor: ['anthropic', 'openai', 'google', 'xai', 'meta'][i]! })));
  const a = assayOf(many, [], { stack: '', weigh: 'tokens', epoch: Date.UTC(2026, 10, 28), offset: 0, width: 1440, stats: null });
  const card = { ...plates.get(a.seq)!.data.card };
  card.harnesses = card.harnesses.map((h) => ({ ...h, count: 123_456 }));
  card.labs = card.labs.map((l) => ({ ...l, count: 98_765 }));
  const { ctx, calls } = fakeCtx();
  // The recorder's measureText is 6 px a character, about Martian Mono's at 12 px (7.8): the rule is the same.
  drawCard(ctx, palette(false), card, { names: false, frame: frame(1200, 675) });
  const counts = calls.filter((c) => c.op === 'fillText' && /^[\d,]+$/.test(String(c.args[0])) && String(c.args[0]).length >= 6);
  expect(counts.length).toBeGreaterThan(0);
  for (const c of counts) expect((c.args[1] as number) + String(c.args[0]).length * 6).toBeLessThanOrEqual(SLAB.x + SLAB.w);
});
