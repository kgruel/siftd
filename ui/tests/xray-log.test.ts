// The X-Ray's log (lib/xray.ts): every track laid from the core's own beds, so a bed in the core, its calls, its
// curve step and its bar are one band; stepped curves; the log scale; wraparound; the tops and their culling; a
// missing number drawing nothing.
import { expect, test } from 'bun:test';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import {
  CTX_MAX, bandsOf, callBedsOf, callsOf, callsTrack, lanesOf, logScale, niceCeil, readOf, stepOf, steppedCurve, xrayOf,
} from '../lib/xray';
import { toTranscript } from '../lib/transcript';
import { shapeFields } from './fixtures';

const SHAPES = shapeFields(readFileSync(join(import.meta.dir, '..', 'shapes.contract'), 'utf8'));
function exactly(value: unknown, type: string, where: string) {
  if (type.endsWith('[]')) {
    expect(Array.isArray(value), where).toBe(true);
    (value as unknown[]).forEach((v, i) => exactly(v, type.slice(0, -2), `${where}[${i}]`));
    return;
  }
  if (type === 'string') return expect(typeof value, where).toBe('string');
  if (type === 'number') { expect(typeof value, where).toBe('number'); return expect(Number.isFinite(value as number), where).toBe(true); }
  if (type === 'bool') return expect(typeof value, where).toBe('boolean');
  const fields = SHAPES.get(type);
  expect(fields, `shape ${type}`).toBeDefined();
  expect(Object.keys(value as object).sort(), where).toEqual(fields!.map((f) => f.name).sort());
  for (const f of fields!) exactly((value as Record<string, unknown>)[f.name], f.type, `${where}.${f.name}`);
}

// ---- A fixture: a conversation as the base fetch brings it ------------------------------------------------------------
const call = (name: string, count = 1, status = 'success') => ({ type: 'tool_call', name, count, status });
const said = (content: string) => ({ type: 'text', content });
interface Spec { prompt?: string; calls?: object[]; text?: string; ctx?: number | null; cost?: number | null; ms?: number | null; models?: string[]; errors?: number; tags?: Record<string, number> }
export function conv(specs: Spec[], basis = 'responses') {
  let cum = 0;
  const t0 = Date.parse('2026-11-20T18:00:00Z');
  const rows = specs.map((s, i) => {
    const cost = s.cost === undefined ? 0.1 : s.cost;
    if (cost !== null) cum += cost;
    return {
      turn: i, started_at: new Date(t0 + i * 600_000).toISOString(), ended_at: new Date(t0 + i * 600_000 + (s.ms ?? 30_000)).toISOString(),
      duration_ms: s.ms === undefined ? 30_000 : s.ms, responses: 2, input_tokens: 1000, output_tokens: 100, cache_read_tokens: 0, cache_creation_tokens: 0,
      context_tokens: s.ctx === undefined ? 10_000 * (i + 1) : s.ctx, cost: basis === 'session' ? null : cost, cumulative_cost: basis === 'session' || cost === null ? null : Math.round(cum * 1e6) / 1e6,
      cumulative_tokens: 1100 * (i + 1), models: s.models ?? ['claude-sonnet-5-5'], tool_calls: (s.calls ?? []).reduce((n: number, c: any) => n + (c.count ?? 1), 0),
      tool_errors: s.errors ?? (s.calls ?? []).filter((c: any) => c.status !== 'success').reduce((n: number, c: any) => n + (c.count ?? 1), 0), tool_tags: s.tags ?? {},
    };
  });
  return {
    id: 'c1', workspace: '/h/siftd', model: 'claude-sonnet-5-5', started_at: new Date(t0).toISOString(), tags: [], total_tokens: 1000, cost: cum,
    turns: specs.map((s, i) => ({ timestamp: new Date(t0 + i * 600_000).toISOString(), prompt: s.prompt ?? `Ask ${i + 1}`, narrative: [...(s.calls ?? []), said(s.text ?? 'Done.')] })),
    turn_metrics: { cost_basis: basis, rows },
  };
}

test('the log\'s lanes: the tops\' names, CALLS (seven columns and a notch), CTX taking the rest, TIME; fixed but CTX', () => {
  const at1440 = lanesOf(348), at1280 = lanesOf(335);
  expect(at1440).toEqual({ topsX: 0, topsW: 70, callsX: 76, callsW: 84, ctxX: 166, ctxW: 110, timeX: 282, timeW: 66 });
  expect(at1280).toEqual({ ...at1440, ctxW: 97, timeX: 269 });
  expect(lanesOf(200)).toEqual({ ...at1440, ctxW: 72, timeX: 244 });
});

test('a turn\'s band is its bed\'s; a bed several turns share is cut in equal bands, one a turn', () => {
  const beds = [{ first: 0, last: 0, top: 0, span: 0.25 }, { first: 1, last: 3, top: 0.25, span: 0.75 }] as never;
  const { top, span } = bandsOf(beds, 4);
  expect(top).toEqual([0, 0.25, 0.5, 0.75]);
  expect(span).toEqual([0.25, 0.25, 0.25, 0.25]);
});

test('the log is laid from the core\'s own beds: the same tops and spans the transcript gives the core', () => {
  const c = conv([{ calls: [call('file.read', 3)] }, { prompt: 'x'.repeat(4000), calls: [call('shell.execute', 6), call('file.edit')] }, { calls: [] }]);
  const core = toTranscript(c, { show: '', shown: 3, offset: 0, via: 'claude_code', viaName: 'Claude Code', by: 'anthropic', ore: 'ore.clay' }).beds;
  const v = xrayOf(c, 348, 600);
  core.forEach((b, i) => {
    expect(v.edge[i]).toBe(Math.round(b.top * 600 * 10) / 10);
    expect(v.mid[i]).toBe(Math.round((b.top + b.span / 2) * 600));
  });
  exactly(v, 'XRayView', 'log');
});

test('CALLS: a family keeps its column; a cell is a bed; its hatch denser in three steps with the count (per turn of a shared bed)', () => {
  expect([0, 1, 2, 4, 5, 40].map((n) => stepOf(n))).toEqual([0, 1, 2, 2, 3, 3]);
  expect([7, 8, 28, 29].map((n) => stepOf(n, 7))).toEqual([1, 2, 2, 3]);
  const items = [[{ kind: 'call', name: 'file.read', family: 'read', count: 1, failed: 0 }], [{ kind: 'call', name: 'shell.execute', family: 'ran', count: 3, failed: 1 }, { kind: 'call', name: 'task.output', family: 'delegated', count: 6, failed: 0 }]] as never;
  const calls = callsOf(items);
  // Six polls of an agent already out are delegated calls, and spawn none.
  expect(calls.map((c) => [c.families, c.failed, c.spawned])).toEqual([[[0, 1, 0, 0, 0, 0, 0], 0, 0], [[3, 0, 0, 0, 0, 6, 0], 1, 0]]);
  const beds = callBedsOf([{ first: 0, last: 0, top: 0, span: 0.5 }, { first: 1, last: 1, top: 0.5, span: 0.5 }] as never, calls);
  const t = callsTrack(beds, 100);
  // read (column 1) one call: one line in its middle, over bed 0's band less its foot pixel.
  expect(t.calls[0]).toBe('M16.5 0V49');
  // ran (column 0) three calls: every third px; delegated (column 5) six: every second.
  expect(t.calls[1]).toBe('M2.5 50V99M5.5 50V99M8.5 50V99');
  expect(t.calls[2]).toBe(['1.5', '3.5', '5.5', '7.5', '9.5'].map((x) => `M${55 + Number(x)} 50V99`).join(''));
  // the failure is a notch at the edge of bed 1, as the core cuts it.
  expect(t.notches).toEqual([{ y: 50, h: 50, turn: 1 }]);
  expect(t.callRules.startsWith('M11.5 0V100')).toBe(true);
});

test('a curve is stepped: each turn a constant down its band, joined across its foot; a turn not measured breaks it', () => {
  const top = [0, 0.25, 0.5, 0.75], span = [0.25, 0.25, 0.25, 0.25];
  const c = steppedCurve([0.1, 0.5, null, 0.2], top, span, 100, 100);
  expect(c.solid).toBe('M10.5 0.5V25.5H50.5V50.5M20.5 75.5V100.5');
  expect(c.wrapped).toBe('');
  expect(c.marks).toEqual([]);
});

test('a curve that leaves its scale wraps: out at the right, in at the left, dashed, stamped x2', () => {
  const top = [0, 0.25, 0.5, 0.75], span = [0.25, 0.25, 0.25, 0.25];
  const c = steppedCurve([0.9, 1.4, 1.5, 0.3], top, span, 100, 100);
  expect(c.solid).toBe('M90.5 0.5V25.5H100M100 75.5H30.5V100.5');
  expect(c.wrapped).toBe('M0 25.5H40.5V50.5H50.5V75.5H0');
  expect(c.marks).toEqual([{ x: 2, y: 25.5, label: 'x2' }]);
  // context on its fixed scale: 300K is 1.5 passes of 200K.
  expect(300_000 / CTX_MAX).toBe(1.5);
});

test('TIME is a log scale from 1 s to 1 h; the cost scale is the conversation\'s own, 1-2-5', () => {
  expect(logScale(500)).toBe(0);
  expect(logScale(1000)).toBe(0);
  expect(logScale(60_000)).toBeCloseTo(0.5, 2);
  expect(logScale(3_600_000)).toBeCloseTo(1, 10);
  expect(logScale(7_200_000)).toBeGreaterThan(1);
  expect([0.4, 1, 1.2, 3, 7.7, 125.95, 0].map(niceCeil)).toEqual([0.5, 1, 2, 5, 10, 200, 1]);
});

test('a missing number draws nothing: an unpriced conversation has no cost curve and says so; one billed by session says SESSION', () => {
  const priced = xrayOf(conv([{}, {}, {}]), 348, 600);
  expect(priced.cost.said).toBe('');
  expect(priced.cost.solid).not.toBe('');
  expect([priced.cost.lo, priced.cost.hi]).toEqual(['$0', '$0.50']);
  const unpriced = xrayOf(conv([{ cost: null }, { cost: null }]), 348, 600);
  expect([unpriced.cost.said, unpriced.cost.solid, unpriced.cost.lo, unpriced.cost.hi]).toEqual(['UNPRICED', '', '', '']);
  const session = xrayOf(conv([{}, {}], 'session'), 348, 600);
  expect([session.costBasis, session.cost.said, session.cost.solid]).toEqual(['session', 'SESSION', '']);
  expect(session.read[0]!.cost).toBe('session');
  // One unpriced turn breaks the running cost there, and its readout says $–: a missing figure keeps its unit (X21).
  const gap = xrayOf(conv([{}, { cost: null }, {}]), 348, 600);
  expect(gap.cost.solid.match(/M/g)!.length).toBe(2);
  expect(gap.read[1]!.cost).toBe('$–');
  // A prompt nobody answered has none of the three: the view drops the row (xray.contract), and says why beneath.
  const asked = conv([{}, { ms: null, ctx: null, cost: null, models: [] }]);
  Object.assign(asked.turn_metrics.rows[1] as any, { responses: 0, ended_at: null });
  const r = xrayOf(asked, 348, 600).read[1]!;
  expect([r.took, r.cost, r.ctx, r.said]).toEqual(['–', '$–', '–', 'no response']);
  // A turn with no context or duration measured draws nothing on those tracks; a log with no context left says the
  // log did not record it (X19).
  const none = xrayOf(conv([{ ctx: null, ms: null }]), 348, 600);
  expect([none.ctx.solid, none.time.fill, none.ctx.said, none.time.said]).toEqual(['', '', 'NOT RECORDED', 'NOT MEASURED']);
  expect([none.read[0]!.ctx, none.read[0]!.took]).toEqual(['–', '–']);
  // A server from before the metrics: CALLS from the narrative, the curves not measured.
  const old = xrayOf({ ...conv([{ calls: [call('file.read', 2)] }]), turn_metrics: undefined }, 348, 600);
  expect([old.status, old.ctx.said, old.cost.said, old.time.said, old.calls2 !== '']).toEqual(['none', 'NOT MEASURED', 'NOT MEASURED', 'NOT MEASURED', true]);
  for (const v of [priced, unpriced, session, gap, none, old]) exactly(v, 'XRayView', 'view');
});

test('context takes the common scale, or the long one when a turn passes 200K; TIME\'s bars have a stepped edge', () => {
  expect(xrayOf(conv([{ ctx: 200_000 }]), 348, 600).ctx.hi).toBe('200K');
  expect(xrayOf(conv([{ ctx: 200_001 }]), 348, 600).ctx.hi).toBe('1M');
  const long = xrayOf(conv([{ ctx: 150_000 }, { ctx: 900_000 }, { ctx: 1_200_000 }]), 348, 600);
  expect(long.ctx.hi).toBe('1M');
  expect(long.ctx.marks.map((m) => m.label)).toEqual(['x2']);
  const t = xrayOf(conv([{ ms: 500 }, { ms: 60_000 }, { ms: 14 * 3_600_000 }]), 348, 600);
  expect(t.time.fill.match(/Z/g)!.length).toBe(3);
  expect(t.time.solid.startsWith('M0.5 ')).toBe(true);
});

test('TIME does not wrap: a turn past 1 h is a full bar with its duration stamped at its right end', () => {
  const t = xrayOf(conv([{ ms: 60_000 }, { ms: 14 * 3_600_000 }]), 348, 600);
  const w = t.lanes.timeW;
  expect(t.time.wrapped).toBe('');
  expect(t.time.marks.map((m) => m.label)).toEqual(['14H']);
  expect(t.time.marks[0]!.x).toBe(w - 4 - 3 * 7);
  // The second bar runs the track's whole width.
  expect(t.time.fill.split('M')[2]).toContain(`H${w}V`);
});

test('every name on the log is a measurement: SWARM counts agents sent (linked children, else spawn calls), never polls or messages', () => {
  const specs: Spec[] = [{}, { calls: [call('task.output', 3), call('task.message', 2), call('send_message', 9)] }, { calls: [call('task.spawn', 5)] }, { calls: [call('spawn_agent', 3)] }];
  const v = xrayOf(conv(specs), 348, 2000);
  expect(v.tops.filter((t) => t.kind === 'swarm').map((t) => [t.turn, t.name])).toEqual([[2, 'SWARM 5'], [3, 'SWARM 3']]);
  // Where the archive links the children sent from a turn, the top counts them, as the SWARM paper does.
  const linked = xrayOf(conv(specs), 348, 2000, 0, new Map([[2, 4], [3, 1]]));
  expect(linked.tops.filter((t) => t.kind === 'swarm').map((t) => [t.turn, t.name])).toEqual([[2, 'SWARM 4']]);
});

test('the largest swarm on a log is named: 20 agents or more outrank a gap and a change of model; the readout names both kinds on one turn (X12)', () => {
  // The shape of 01M3ESSG (F8): 174 agents sent at turn 7, which began an hour after turn 6 ended; swarms of 4 and 18
  // later, and a change of model between.
  const specs: Spec[] = Array.from({ length: 27 }, (_, i) => ({ ms: 60_000, models: [i >= 14 ? 'claude-opus-5-5' : 'claude-fable-5-1'] }));
  const c = conv(specs);
  const rows = c.turn_metrics.rows;
  let at = Date.parse(rows[0]!.started_at);
  rows.forEach((r, i) => { if (i > 0) at += i === 6 ? 60_000 + 3_600_000 : 120_000; r.started_at = new Date(at).toISOString(); });
  const linked = new Map([[6, 174], [15, 4], [20, 18]]);
  for (const h of [2000, 600, 300]) {
    const v = xrayOf(c, 348, h, 0, linked);
    const at6 = v.tops.find((t) => t.turn === 6);
    expect([h, at6?.kind, at6?.name]).toEqual([h, 'swarm', 'SWARM 174']);
    expect(v.read[6]!.top).toBe('SWARM\u00a0174 ·\u00a0AWAY\u00a01H');
    // A turn with one kind names it as before.
    expect(v.read[14]!.top).toBe(v.tops.some((t) => t.turn === 14) ? 'TO OPUS' : '');
  }
  // A swarm under 20 still gives way to a gap on its turn.
  const small = xrayOf(c, 348, 2000, 0, new Map([[6, 12]]));
  expect(small.tops.find((t) => t.turn === 6)?.name).toBe('AWAY 1H');
  expect(small.read[6]!.top).toBe('AWAY\u00a01H ·\u00a0SWARM\u00a012');
  // A compaction still outranks the largest swarm.
  const comp = conv([{ ctx: 150_000 }, { ctx: 20_000 }, { ctx: 30_000 }]);
  expect(xrayOf(comp, 348, 2000, 0, new Map([[1, 40]])).tops.map((t) => [t.turn, t.name])).toEqual([[1, 'COMPACTED']]);
});

test('a top\'s name is never cut: dollars and counts are formatted to fit the lane\'s ten letters', () => {
  const specs = Array.from({ length: 12 }, () => ({ cost: 1 } as Spec));
  specs[4] = { cost: 123.4 };
  const v = xrayOf(conv(specs), 348, 2000);
  expect(v.tops.find((t) => t.kind === 'spike')!.name).toBe('SPIKE $123');
  expect(v.lanes.topsW).toBe(10 * 7);
  const big = xrayOf(conv([...specs.slice(0, 11), { cost: 12_340 }]), 348, 2000);
  expect(big.tops.filter((t) => t.kind === 'spike').map((t) => t.name)).toEqual(['SPIKE $123', 'SPIKE $12K']);
  for (const t of [...v.tops, ...big.tops]) expect(t.name.length).toBeLessThanOrEqual(10);
});

test('part priced: a conversation with a cost whose every turn is null says PART PRICED, not UNPRICED', () => {
  const c = conv([{ cost: null }, { cost: null }]);
  expect(xrayOf({ ...c, cost: 0 }, 348, 600).cost.said).toBe('UNPRICED');
  expect(xrayOf({ ...c, cost: null }, 348, 600).cost.said).toBe('UNPRICED');
  expect(xrayOf({ ...c, cost: 0.58 }, 348, 600).cost.said).toBe('PART PRICED');
});

test('formation tops: a compaction, a change of model, a swarm, a run of failures, a cost spike and the longest turn', () => {
  const specs = Array.from({ length: 12 }, (_, i) => ({ ctx: 30_000 + i * 10_000, cost: 0.2, ms: 20_000 } as Spec));
  specs[3] = { ...specs[3], ctx: 15_000 };                                                      // context falls by more than half
  specs[5] = { ...specs[5], models: ['claude-opus-5-5'] };                                      // the model changes
  specs[6] = { ...specs[6], models: ['claude-opus-5-5'], calls: [call('task.spawn', 4)] };      // four sent out
  specs[7] = { ...specs[7], models: ['claude-opus-5-5'], calls: [call('shell.execute', 2, 'error')] };
  specs[8] = { ...specs[8], models: ['claude-opus-5-5'], calls: [call('shell.execute', 1, 'error')] };  // a run of three failures
  specs[9] = { ...specs[9], models: ['claude-opus-5-5'], cost: 4.2 };                          // a spike: 21 times the median
  specs[10] = { ...specs[10], models: ['claude-opus-5-5'], ms: 40 * 60_000 };                  // the longest turn
  specs[11] = { ...specs[11], models: ['claude-opus-5-5'] };
  const c = conv(specs);
  // On a tall depth box every top fits.
  const tall = xrayOf(c, 348, 2000);
  expect(tall.tops.map((t) => [t.turn, t.kind, t.name])).toEqual([
    [3, 'compacted', 'COMPACTED'], [5, 'model', 'TO OPUS'], [6, 'swarm', 'SWARM 4'], [7, 'failed', 'FAILED 3'], [9, 'spike', 'SPIKE $4'], [10, 'longest', 'LONG 40M'],
  ]);
  // On a short one they are culled so no two names touch, the heaviest winning: each kept clear of the others.
  const short = xrayOf(c, 348, 120);
  const ys = short.tops.map((t) => t.y);
  ys.slice(1).forEach((y, i) => expect(y - ys[i]!).toBeGreaterThanOrEqual(15));
  expect(short.tops.map((t) => t.kind)).toContain('compacted');
  expect(short.tops.length).toBeLessThan(tall.tops.length);
  // The readout says the changed model where it changed, the one it left first (X22), and the failures.
  expect(tall.read[5]!.model).toBe('claude-sonnet-5-5 to claude-opus-5-5');
  expect(tall.read[6]!.model).toBe('');
  expect(tall.read[7]!.failed).toBe('2 failed');
  expect(tall.read[6]!.calls).toBe('delegated 4');
});

test('a change within one family names the version: Opus 4.6 to Opus 4.7 reads TO 4.7; the readout names both in full (X22)', async () => {
  const { changeWord } = await import('../lib/xray');
  // 01KPEPB1's turn 58: claude-opus-4-6 to claude-opus-4-7, across the harness's own turns.
  const specs: Spec[] = [{ models: ['claude-opus-4-6'] }, { models: ['claude-opus-4-6'] }, { models: ['<synthetic>'], ctx: 0, cost: null }, { models: ['claude-opus-4-7'] }, { models: ['claude-opus-4-7'] }];
  const v = xrayOf(conv(specs), 348, 2000);
  expect(v.tops.map((t) => [t.turn, t.name])).toEqual([[3, 'TO 4.7']]);
  expect([v.read[3]!.top, v.read[3]!.model]).toEqual(['TO 4.7', 'claude-opus-4-6 to claude-opus-4-7']);
  // A change of family still names the family; a date stamp is no version; a variant names its word; every name fits.
  expect(changeWord(['claude-fable-5-1'], 'claude-opus-5-5')).toBe('OPUS');
  expect(changeWord(['claude-sonnet-4-5-20250929'], 'claude-sonnet-4-6')).toBe('4.6');
  expect(changeWord(['claude-opus-4-5-20251101'], 'claude-opus-4-5')).toBe('OPUS');
  expect(changeWord(['gpt-6.2-codex'], 'gpt-6.2-codex-max')).toBe('MAX');
  expect(changeWord(['gpt-6.2-codex'], 'gpt-6.3-codex')).toBe('GPT6.3');
  for (const t of v.tops) expect(t.name.length).toBeLessThanOrEqual(10);
});

test('a turn only the harness answered (`<synthetic>`: an API error, an interrupt) is not measured: no top, the curve held, the readout says so (X10)', () => {
  const SYN: Spec = { models: ['<synthetic>'], ctx: 0, cost: null, ms: 500 };
  const fable = (ctx: number): Spec => ({ ctx, models: ['claude-fable-5-1'] });
  const opus = (ctx: number): Spec => ({ ctx, models: ['claude-opus-5-5'] });
  // The three shapes of the owner's logs: 358,576 / synthetic / 359,955; opus / synthetic / opus; 234K / synthetic 0 /
  // 266K, the last with a run of them and an empty turn among them, as 01M626BM has at its turns 208 to 218.
  const shapes: Spec[][] = [
    [fable(300_000), fable(358_576), SYN, fable(359_955), fable(361_000)],
    [opus(80_000), opus(82_344), SYN, opus(86_702), opus(91_691)],
    [opus(230_595), opus(234_232), SYN, { ctx: null, cost: null, models: [] }, SYN, SYN, SYN, opus(266_287), opus(268_787)],
  ];
  for (const specs of shapes) {
    const v = xrayOf(conv(specs), 348, 2000);
    expect(v.tops.filter((t) => t.kind === 'compacted' || t.kind === 'model'), JSON.stringify(specs[1])).toEqual([]);
    // The curve never drops to its scale's 0 at the harness's turn: it holds the reading before it.
    expect(v.ctx.solid).not.toMatch(/(M|H)0\.5[ V]/);
    const r = v.read[2]!;
    expect([r.ctx, r.model, r.said, r.calls]).toEqual(['–', '', 'no model reply', '']);
    // The turn after it is compared with the turn before: the same model, no change to name.
    expect(v.read[3]!.model).toBe('');
  }
  // Held: the synthetic turn's step stands where the turn before it stood.
  const held = xrayOf(conv(shapes[0]!), 348, 2000);
  const xs = [...held.ctx.solid.matchAll(/H([0-9.]+)V/g)].map((m) => m[1]);
  expect(xs).toEqual(['39.5', '39.5', '39.5', '39.5']);
  // A model's turn that the harness's response closed keeps its model, but its context of 0 is the harness's: held too.
  const mixed = xrayOf(conv([opus(150_000), { ctx: 0, models: ['claude-opus-5-5', '<synthetic>'] }, opus(152_000)]), 348, 2000);
  expect(mixed.tops).toEqual([]);
  expect([mixed.read[1]!.ctx, mixed.read[1]!.said]).toEqual(['–', '']);
  expect(mixed.rows[1]!.models).toEqual(['claude-opus-5-5']);
  // A real compaction across a harness's turn still stands: the measured turns either side are compared.
  const real = xrayOf(conv([opus(180_000), SYN, opus(30_000)]), 348, 2000);
  expect(real.tops.map((t) => [t.turn, t.name])).toEqual([[2, 'COMPACTED']]);
});

test('a context that was not recorded is not drawn (X19): under 1,000 tokens is no reading, draws nothing, reads – ctx, makes no top', () => {
  // 01KFMBEE: Claude Code recorded only the uncached tail (8 or 10 tokens a turn), and one turn of 21,198 among them;
  // its turns 1 to 3 and 10 nobody answered.
  const ctxs: (number | null)[] = [null, null, null, 8, 10, 8, 8, 10, 8, null, 8, 8, 8, 8, 8, 10, 21_198, 8, 10, 10, 8, 8, 8, 8];
  const shape = (cs: (number | null)[]) => {
    const c = conv(cs.map((ctx) => (ctx === null ? { ctx: null, ms: null, cost: null, models: [] } : { ctx, models: ['claude-opus-4-5'] })));
    cs.forEach((ctx, i) => { if (ctx === null) Object.assign(c.turn_metrics.rows[i] as any, { responses: 0, ended_at: null }); });
    return c;
  };
  const v = xrayOf(shape(ctxs), 348, 2000);
  expect(v.tops.filter((t) => t.kind === 'compacted')).toEqual([]);
  expect(v.rows[17]!.context).toBe(-1);
  expect([v.read[16]!.ctx, v.read[17]!.ctx, v.read[3]!.ctx]).toEqual(['21.2k', '–', '–']);
  // The one reading is drawn, alone (one step, nothing on 0), and the scale stands.
  expect(v.ctx.solid.match(/M/g)?.length).toBe(1);
  expect(v.ctx.said).toBe('');
  // A log with no reading left says NOT RECORDED where its scale would stand; every readout reads – ctx.
  const bare = xrayOf(shape(ctxs.map((c) => (c === 21_198 ? 9 : c))), 348, 2000);
  expect([bare.ctx.said, bare.ctx.solid, bare.tops.filter((t) => t.kind === 'compacted').length]).toEqual(['NOT RECORDED', '', 0]);
  expect(new Set(bare.read.map((r) => r.ctx))).toEqual(new Set(['–']));
  // 999 is no reading; 1,000 is.
  expect(xrayOf(conv([{ ctx: 999 }, { ctx: 1000 }]), 348, 600).read.map((r) => r.ctx)).toEqual(['–', '1.0k']);
});

test('the readout\'s family lines wrap inside the log only before a family\'s dot: a family and its count stay whole (X9, X14)', () => {
  const r = readOf(undefined, { families: [4, 2, 2, 3, 1, 0, 0], failed: 0 } as never, [], 0, 0, 'turn');
  expect(r.calls.replace(/\u00a0/g, ' ')).toBe('ran 4 · read 2 · edited 2 · searched 3 · fetched 1');
  // The only places a line may break are the spaces before the dots, so a dot heads a line and never ends one (X14).
  expect(r.calls.split(' ')).toEqual(['ran\u00a04', '·\u00a0read\u00a02', '·\u00a0edited\u00a02', '·\u00a0searched\u00a03', '·\u00a0fetched\u00a01']);
  for (const piece of r.calls.split(' ')) expect(piece.endsWith('·')).toBe(false);
});

test('no tops where nothing changes: a short steady conversation has none, and its log still stands', () => {
  const v = xrayOf(conv([{}, {}, {}]), 348, 600);
  expect(v.tops).toEqual([]);
  expect(v.mid.length).toBe(3);
  expect(v.ctx.solid).not.toBe('');
});

test('a log ruled every inch reads as none: two spikes at most, three runs of failures, ten tops in all', () => {
  const specs = Array.from({ length: 60 }, (_, i) => ({ cost: i % 7 === 3 ? 3 : 0.1, calls: i % 9 === 4 ? [call('shell.execute', 3, 'error')] : [] } as Spec));
  const v = xrayOf(conv(specs), 348, 6000);
  const kinds = v.tops.map((t) => t.kind);
  expect(kinds.filter((k) => k === 'spike').length).toBe(2);
  expect(kinds.filter((k) => k === 'failed').length).toBe(3);
  expect(v.tops.length).toBeLessThanOrEqual(10);

  const busy = specs.map((spec, i) => ({
    ...spec,
    models: [i % 2 === 0 ? 'claude-opus-5-5' : 'claude-sonnet-5-5'],
    calls: [...(spec.calls ?? []), ...(i % 10 === 1 ? [call('task.spawn', 5)] : [])],
  }));
  expect(xrayOf(conv(busy), 348, 6000).tops).toHaveLength(10);
});

test('sittings: where the person went away 45 minutes or more, the record stops, an unconformity named with the gap; the foot says the sittings', () => {
  const c = conv([{ ms: 60_000 }, { ms: 60_000 }, { ms: 60_000 }, { ms: 60_000 }]);
  // Turns every 10 minutes; push the third to three hours after the second ended.
  const rows = c.turn_metrics.rows;
  const t2 = Date.parse(rows[1]!.started_at) + 60_000 + 3 * 3_600_000;
  rows[2]!.started_at = new Date(t2).toISOString();
  rows[3]!.started_at = new Date(t2 + 600_000).toISOString();
  const v = xrayOf(c, 348, 600);
  expect(v.tops.map((t) => [t.turn, t.kind, t.name])).toEqual([[2, 'away', 'AWAY 3H']]);
  expect(v.waves.startsWith(`M${v.lanes.callsX} ${v.tops[0]!.y}`)).toBe(true);
  expect(v.sittings).toBe('2 sittings · 4m at work · over 3h 22m');
  expect(v.stops).toEqual([2]);
  expect(v.read[2]!.top).toBe('AWAY 3H');
  // One quiet zigzag: a crest and a trough 1 px either side of the rule.
  expect(v.waves).toContain(`L${v.lanes.callsX + 3} ${v.tops[0]!.y - 1}L${v.lanes.callsX + 6} ${v.tops[0]!.y + 1}`);
  // One sitting still says its span when the span is a tenth or more over the work (turns every 10 minutes here).
  expect(xrayOf(conv([{ ms: 60_000 }, { ms: 60_000 }]), 348, 600).sittings).toBe('1 sitting · 2m at work · over 11m');
  expect(xrayOf(conv([{ ms: 590_000 }, { ms: 600_000 }]), 348, 600).sittings).toBe('1 sitting · 19m 50s at work');
  expect(xrayOf(conv([{ ms: null }]), 348, 600).sittings).toBe('1 sitting');
  const boundary = stamped([
    ['2026-11-20T10:00:00.000Z', 60_000], ['2026-11-20T10:46:00.000Z', 60_000],
    ['2026-11-20T11:31:59.999Z', 60_000],
  ]);
  expect(xrayOf(boundary, 348, 600).tops.map(({ turn, name }) => [turn, name])).toEqual([[1, 'AWAY 45M']]);
});

test('a prompt nobody answered says NO RESPONSE, and neither ends a sitting nor opens a gap, though stamped after the next prompt (X15, X16)', () => {
  // Five turns 10 minutes apart; the third nobody answered (no response, no end), as the server sends it.
  const shape = (late: number) => {
    const c = conv([{ ms: 60_000 }, { ms: 60_000 }, { ms: null, ctx: null, cost: null, models: [] }, { ms: 60_000 }, { ms: 60_000 }]);
    const r = c.turn_metrics.rows as any[];
    Object.assign(r[2], { responses: 0, ended_at: null, duration_ms: null });
    // Its stamp `late` ms after the next prompt's (01M8G6PN's turn 39 is stamped 17:12:22, its turn 40 17:10:36).
    r[2].started_at = new Date(Date.parse(r[3].started_at) + late).toISOString();
    return c;
  };
  for (const late of [106_000, 3 * 3_600_000]) {
    const v = xrayOf(shape(late), 348, 600);
    // No AWAY, and the foot reads one sitting whatever the late stamp says.
    expect([late, v.tops.filter((t) => t.kind === 'away').length, v.sittings.split(' · ')[0]]).toEqual([late, 0, '1 sitting']);
    expect(v.read[2]!.said).toBe('no response');
    expect(v.read[2]!.calls).toBe('');
    expect([v.read[1]!.said, v.read[3]!.said]).toEqual(['', '']);
  }
  // Stamped in order (before the next prompt), it is a start like any other (X17): a true gap after it is measured
  // from its stamp and named on the next turn that began.
  const c = shape(0);
  const r = c.turn_metrics.rows as any[];
  const t3 = Date.parse(r[1].started_at) + 60_000 + 4 * 3_600_000;
  r[2].started_at = new Date(Date.parse(r[1].started_at) + 5 * 60_000).toISOString();
  r[3].started_at = new Date(t3).toISOString();
  r[4].started_at = new Date(t3 + 600_000).toISOString();
  const v = xrayOf(c, 348, 600);
  expect(v.tops.map((t) => [t.turn, t.name])).toEqual([[3, 'AWAY 4H']]);
  expect(v.sittings.startsWith('2 sittings')).toBe(true);
});

// A log stamped as the owner's are: each turn its start (ISO) and its duration in ms, null for a prompt nobody answered.
function stamped(turns: [string, number | null, string?][]) {
  const c = conv(turns.map(([, ms, model]) => (ms === null ? { ms: null, ctx: null, cost: null, models: [] } : { ms, models: [model ?? 'claude-opus-5-5'] })));
  turns.forEach(([at, ms], i) => {
    const r = c.turn_metrics.rows[i] as any;
    r.started_at = at;
    c.turns[i]!.timestamp = at;
    if (ms === null) Object.assign(r, { responses: 0, ended_at: null, duration_ms: null });
    else r.ended_at = new Date(Date.parse(at) + ms).toISOString();
  });
  return c;
}

test('a real absence stays where it happened: a prompt nobody answered ends a gap like any start, unless its stamp runs past the next answered turn (X17)', async () => {
  const { gapsOf, metricOf } = await import('../lib/xray');
  // 01M3ESSG: turn 8 (the harness's, a 52-minute interrupt) ended at 22:58:33; turns 9 to 14 are the owner back at
  // 06:16 running `/model` and `/effort`, nobody answering; turn 15 began at 06:17:31 on another model.
  const before = Array.from({ length: 6 }, (_, i) => [`2026-09-22T12:${String(i * 6).padStart(2, '0')}:00.000Z`, 60_000, 'claude-fable-5-1'] as [string, number, string]);
  const essg = stamped([...before,
    ['2026-09-22T12:42:21.724Z', 264_594, 'claude-fable-5-1'], ['2026-09-22T22:06:14.743Z', 3_138_530, 'claude-fable-5-1'],
    ['2026-09-23T06:16:49.710Z', null], ['2026-09-23T06:16:49.710Z', null], ['2026-09-23T06:16:49.710Z', null],
    ['2026-09-23T06:16:54.983Z', null], ['2026-09-23T06:16:54.983Z', null], ['2026-09-23T06:16:54.983Z', null],
    ['2026-09-23T06:17:31.563Z', 95_974], ['2026-09-23T06:38:05.616Z', 872_428], ['2026-09-23T07:10:24.840Z', 59_361]]);
  const v = xrayOf(essg, 348, 2000);
  // `AWAY 7H` on turn 9 (index 8), the first prompt back; turn 15 began 37 s after turn 14, and is the model's change only.
  expect(v.tops.filter((t) => t.kind === 'away' || t.kind === 'model').map((t) => [t.turn + 1, t.name])).toEqual([[8, 'AWAY 9H'], [9, 'AWAY 7H'], [15, 'TO OPUS']]);
  expect([v.read[8]!.top, v.read[14]!.top]).toEqual(['AWAY 7H', 'TO OPUS']);
  expect(v.sittings.split(' · ')[0]).toBe('3 sittings');

  // 01M8G6PN: turns 40 to 43 nobody answered, 40 stamped 17:12:22 and 41 17:10:36, all before turn 44's start: still
  // no gap, and none negative.
  const pn = stamped([['2026-11-21T16:43:46.270Z', 51_504], ['2026-11-21T16:45:59.171Z', 69_211], ['2026-11-21T16:48:26.885Z', 42_213],
    ['2026-11-21T17:12:22.439Z', null], ['2026-11-21T17:10:36.837Z', null], ['2026-11-21T17:10:36.837Z', null], ['2026-11-21T17:12:22.889Z', null],
    ['2026-11-21T17:18:51.402Z', 788_765], ['2026-11-21T17:33:20.041Z', 18_984], ['2026-11-21T17:33:45.556Z', 2_822], ['2026-11-21T17:55:53.299Z', 477_188]]);
  const rows = pn.turn_metrics.rows.map(metricOf);
  expect(gapsOf(rows, [])).toEqual([]);
  const vp = xrayOf(pn, 348, 600);
  expect([vp.tops.filter((t) => t.kind === 'away'), vp.sittings.split(' · ')[0]]).toEqual([[], '1 sitting']);
  // A prompt stamped later than the next answered turn's start (a stamp that runs backwards) is still passed over.
  const late = stamped([['2026-11-21T16:00:00.000Z', 60_000], ['2026-11-21T19:00:00.000Z', null], ['2026-11-21T16:10:00.000Z', 60_000]]);
  expect(gapsOf(late.turn_metrics.rows.map(metricOf), [])).toEqual([]);

  // 01M626BM: turn 241 ended 15:16:32; turn 242, a summary nobody answered, is stamped 55 minutes later; turn 243 began
  // 1.9 hours after that. Two absences stay two.
  const bm = stamped([['2026-10-27T14:54:34.130Z', 44_326], ['2026-10-27T15:03:51.478Z', 760_670], ['2026-10-27T16:11:46.546Z', null],
    ['2026-10-27T18:06:52.763Z', 58_688], ['2026-10-27T18:09:49.797Z', 342_720]]);
  const gaps = gapsOf(bm.turn_metrics.rows.map(metricOf), []);
  expect(gaps.map((g) => g.turn)).toEqual([2, 3]);
  expect(gaps.every((g) => g.ms > 0)).toBe(true);
  expect(xrayOf(bm, 348, 2000).tops.filter((t) => t.kind === 'away').map((t) => t.name)).toEqual(['AWAY 55M', 'AWAY 2H']);
});

test('time at work is the union of the turns\' spans: turns that overlap are counted once (X20)', async () => {
  const { workOf } = await import('../lib/xray');
  // An overlapping pair: the first runs 30 minutes, the second begins 10 minutes in and runs 30 (01M8G6PG2MF6's turns
  // 8, 18, 22, 54 and 91 end after the next began): 40 minutes at work, not 60.
  const pair = stamped([['2026-11-20T18:00:00.000Z', 30 * 60_000], ['2026-11-20T18:10:00.000Z', 30 * 60_000]]);
  expect(xrayOf(pair, 348, 600).sittings).toBe('1 sitting · 40m at work');
  // One inside another is counted once; one apart is added whole; a prompt nobody answered adds nothing.
  const nested = stamped([['2026-11-20T18:00:00.000Z', 100 * 60_000], ['2026-11-20T18:10:00.000Z', 10 * 60_000], ['2026-11-20T18:30:00.000Z', null], ['2026-11-20T21:00:00.000Z', 5 * 60_000]]);
  expect(workOf(xrayOf(nested, 348, 600).rows, [])).toBe(105 * 60_000);
  expect(xrayOf(nested, 348, 600).sittings).toBe('2 sittings · 1h 45m at work · over 3h 05m');
  // Turns that never overlap: the union is the sum, as before.
  expect(xrayOf(conv([{ ms: 60_000 }, { ms: 60_000 }]), 348, 600).sittings).toBe('1 sitting · 2m at work · over 11m');
});

test('every break drawn can be stepped to, named or not; none is drawn within 8 px of another top\'s rule', () => {
  // Nine sittings in 40 turns on a short box: their names cannot all fit, their breaks are all drawn and all stops.
  const specs = Array.from({ length: 40 }, () => ({ ms: 60_000 } as Spec));
  const c = conv(specs);
  let at = Date.parse(c.turn_metrics.rows[0]!.started_at);
  c.turn_metrics.rows.forEach((r, i) => { if (i > 0) at += i % 4 === 0 ? 2 * 3_600_000 : 120_000; r.started_at = new Date(at).toISOString(); });
  const v = xrayOf(c, 348, 300);
  const gapTurns = [4, 8, 12, 16, 20, 24, 28, 32, 36];
  expect(v.tops.filter((t) => t.kind === 'away').length).toBeLessThan(gapTurns.length);
  expect(v.stops).toEqual(gapTurns);
  for (const t of gapTurns) expect(v.read[t]!.top).toBe('AWAY 2H');
  // A break at the depth of a compaction is not drawn over its rule (and is not a stop of its own).
  const specs2: Spec[] = Array.from({ length: 6 }, (_, i) => ({ ctx: 80_000 + i * 1000, ms: 60_000 }));
  specs2[3] = { ctx: 10_000, ms: 60_000 };
  const c2 = conv(specs2);
  c2.turn_metrics.rows[3]!.started_at = new Date(Date.parse(c2.turn_metrics.rows[2]!.started_at) + 3 * 3_600_000).toISOString();
  c2.turn_metrics.rows[4]!.started_at = new Date(Date.parse(c2.turn_metrics.rows[3]!.started_at) + 600_000).toISOString();
  c2.turn_metrics.rows[5]!.started_at = new Date(Date.parse(c2.turn_metrics.rows[4]!.started_at) + 600_000).toISOString();
  const v2 = xrayOf(c2, 348, 600);
  expect(v2.tops.map((t) => [t.turn, t.kind])).toEqual([[3, 'compacted']]);
  expect(v2.waves).toBe('');
  expect(v2.stops).toEqual([3]);
});

test('no name lands on another: one near the foot stands above its rule only where no name hangs there', async () => {
  const { cullTops, nameTop } = await import('../lib/xray');
  // Two tops 15 px apart, the second too near the foot to hang below its rule: its name would land on the first's.
  const h = 100, top = [0.70, 0.85];
  const candidates = [{ kind: 'away', name: 'AWAY 2H', turn: 0, weight: 4.5 }, { kind: 'compacted', name: 'COMPACTED', turn: 1, weight: 6 }];
  expect(cullTops(candidates, top, h).map((t) => t.name)).toEqual(['COMPACTED']);
  expect(cullTops(candidates, [0.70, 0.87], h).map((t) => t.name)).toEqual(['COMPACTED']);
  const clear = cullTops(candidates, [0.59, 0.87], h);
  expect(clear.map((t) => [t.name, nameTop(t.y, h)])).toEqual([['AWAY 2H', 61], ['COMPACTED', 74]]);
});
