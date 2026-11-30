// The X-Ray's log (lib/xray.ts): every track laid from the core's own beds, so a bed in the core, its calls, its
// curve step and its bar are one band; stepped curves; the log scale; wraparound; the tops and their culling; a
// missing number drawing nothing.
import { expect, test } from 'bun:test';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import {
  CALLS_W, CTX_MAX, LOG, bandsOf, callBedsOf, callsOf, callsTrack, lanesOf, logScale, niceCeil, stepOf, steppedCurve, xrayOf,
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
  expect(CALLS_W).toBe(7 * LOG.cell + LOG.notch);
  expect([at1440.topsW, at1440.callsW, at1440.timeW]).toEqual([at1280.topsW, at1280.callsW, at1280.timeW]);
  expect(at1440.callsX).toBe(LOG.topsW + LOG.gap);
  expect(at1440.ctxX).toBe(at1440.callsX + CALLS_W + LOG.gap);
  expect(at1440.timeX + at1440.timeW).toBe(348);
  expect(at1440.ctxW - at1280.ctxW).toBe(13);
  expect(at1280.ctxW).toBeGreaterThanOrEqual(LOG.ctxMin);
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
  const items = [[{ kind: 'call', family: 'read', count: 1, failed: 0 }], [{ kind: 'call', family: 'ran', count: 3, failed: 1 }, { kind: 'call', family: 'delegated', count: 6, failed: 0 }]] as never;
  const calls = callsOf(items);
  expect(calls.map((c) => [c.families, c.failed, c.delegated])).toEqual([[[0, 1, 0, 0, 0, 0, 0], 0, 0], [[3, 0, 0, 0, 0, 6, 0], 1, 6]]);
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
  // One unpriced turn breaks the running cost there, and its readout says –.
  const gap = xrayOf(conv([{}, { cost: null }, {}]), 348, 600);
  expect(gap.cost.solid.match(/M/g)!.length).toBe(2);
  expect(gap.read[1]!.cost).toBe('–');
  // A turn with no context or duration measured draws nothing on those tracks.
  const none = xrayOf(conv([{ ctx: null, ms: null }]), 348, 600);
  expect([none.ctx.solid, none.time.fill, none.ctx.said, none.time.said]).toEqual(['', '', 'NOT MEASURED', 'NOT MEASURED']);
  expect([none.read[0]!.ctx, none.read[0]!.took]).toEqual(['–', '–']);
  // A server from before the metrics: CALLS from the narrative, the curves not measured.
  const old = xrayOf({ ...conv([{ calls: [call('file.read', 2)] }]), turn_metrics: undefined }, 348, 600);
  expect([old.status, old.ctx.said, old.cost.said, old.time.said, old.calls2 !== '']).toEqual(['none', 'NOT MEASURED', 'NOT MEASURED', 'NOT MEASURED', true]);
  for (const v of [priced, unpriced, session, gap, none, old]) exactly(v, 'XRayView', 'view');
});

test('context takes the common scale, or the long one when a turn passes 200K; TIME\'s bars have a stepped edge', () => {
  expect(xrayOf(conv([{ ctx: 150_000 }]), 348, 600).ctx.hi).toBe('200K');
  const long = xrayOf(conv([{ ctx: 150_000 }, { ctx: 900_000 }, { ctx: 1_200_000 }]), 348, 600);
  expect(long.ctx.hi).toBe('1M');
  expect(long.ctx.marks.map((m) => m.label)).toEqual(['x2']);
  const t = xrayOf(conv([{ ms: 500 }, { ms: 60_000 }, { ms: 14 * 3_600_000 }]), 348, 600);
  expect(t.time.fill.match(/Z/g)!.length).toBe(3);
  expect(t.time.marks.map((m) => m.label)).toEqual(['x2']);
  expect(t.time.solid.startsWith('M0.5 ')).toBe(true);
});
