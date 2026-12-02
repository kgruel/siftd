import { expect, test } from 'bun:test';
import {
  bandAt, captionOf, flowOf, hitFlow, mixFlow, ribbonPath, stageLists, trace, STAGES,
  type Flow, type FlowRecord, type Lookups,
} from '../lib/alluvial';

const look: Lookups = {
  name: (stage, v) => `${stage[0]!.toUpperCase()}-${v}`,
  mesh: (stage, v) => (stage === 'bill' ? '' : `${stage}:${v}`),
  ore: (stage, v) => (stage === 'lab' ? `ore.${v}` : null),
};
const bill = (w: number, cache = 0.6) => [{ key: 'cacheRead', weight: w * cache }, { key: 'output', weight: w * (1 - cache) }];
const rec = (harness: string, lab: string, model: string, workspace: string, weight: number): FlowRecord =>
  ({ harness, lab, model, workspace, weight, bill: bill(weight) });

const records: FlowRecord[] = [
  rec('cc', 'anthropic', 'opus', 'w1', 40),
  rec('cc', 'anthropic', 'opus', 'w2', 10),
  rec('cc', 'anthropic', 'sonnet', 'w1', 15),
  rec('cc', 'anthropic', 'sonnet', 'w3', 5),
  rec('codex', 'openai', 'gpt-a', 'w2', 12),
  rec('codex', 'openai', 'gpt-a', 'w4', 8),
  rec('codex', 'openai', 'gpt-b', 'w3', 3),
  rec('codex', 'google', 'gem', 'w5', 6),
  rec('pi', 'google', 'gem', 'w1', 1),
];
const base = { width: 900, height: 500, minRibbon: 0 };
const flow = flowOf(records, base, look);
const stageNodes = (f: Flow, s: string) => f.nodes.filter((n) => n.stage === s);
const sum = (xs: number[]) => xs.reduce((n, x) => n + x, 0);

test('stages are equal in total, weight and height', () => {
  const total = sum(records.map((r) => r.weight));
  expect(flow.total).toBe(total);
  for (const s of STAGES) {
    const ns = stageNodes(flow, s);
    expect(sum(ns.map((n) => n.weight))).toBeCloseTo(total);
    expect(sum(ns.map((n) => n.h))).toBeCloseTo(sum(stageNodes(flow, 'harness').map((n) => n.h)));
    expect(sum(ns.map((n) => n.share))).toBeCloseTo(1);
  }
  expect(flow.stages.map((s) => s.title)).toEqual(['HARNESS', 'LAB', 'MODEL', 'WORKSPACE', 'BILL']);
  expect(flow.stages.map((s) => s.x)).toEqual([0, 222, 444, 666, 888]);
});

test('keys are stable and nodes carry their lookups', () => {
  const m = flow.nodes.find((n) => n.key === 'model:opus')!;
  expect(m).toMatchObject({ stage: 'model', value: 'opus', label: 'M-opus', mesh: 'model:opus', ore: null, pooled: false, weight: 50 });
  expect(flow.nodes.find((n) => n.key === 'lab:anthropic')!.ore).toBe('ore.anthropic');
  expect(flow.nodes.find((n) => n.key === 'bill:output')!.mesh).toBe('');
});

test('order: by weight, models grouped under their lab, bill in its fixed order', () => {
  expect(stageNodes(flow, 'harness').map((n) => n.value)).toEqual(['cc', 'codex', 'pi']);
  const labs = stageNodes(flow, 'lab').map((n) => n.value);
  expect(labs).toEqual(['anthropic', 'openai', 'google']);
  expect(stageNodes(flow, 'model').map((n) => n.value)).toEqual(['opus', 'sonnet', 'gpt-a', 'gpt-b', 'gem']);
  expect(stageNodes(flow, 'bill').map((n) => n.value)).toEqual(['cacheRead', 'output']);
});

test('no lab to model ribbon crosses another', () => {
  const rs = flow.ribbons.filter((r) => r.from.startsWith('lab:'));
  expect(rs.length).toBe(5);
  const byTop = [...rs].sort((a, b) => a.y0 - b.y0);
  for (let i = 1; i < byTop.length; i++) {
    expect(byTop[i]!.y1).toBeGreaterThanOrEqual(byTop[i - 1]!.y1);
    expect(byTop[i]!.y0).toBeGreaterThanOrEqual(byTop[i - 1]!.y0 + byTop[i - 1]!.h0 - 1e-9);
  }
});

test('workspaces sit at the barycentre of their incoming ribbons', () => {
  // w1 and w2 are fed by the top models; w5 only by gem, the last.
  const order = stageNodes(flow, 'workspace').map((n) => n.value);
  expect(order.indexOf('w5')).toBe(order.length - 1);
  expect(order.indexOf('w1')).toBeLessThan(order.indexOf('w4'));
});

test('ribbon sums equal node weights and heights at both ends', () => {
  for (const n of flow.nodes) {
    const out = flow.ribbons.filter((r) => r.from === n.key);
    const inn = flow.ribbons.filter((r) => r.to === n.key);
    if (n.stage !== 'bill') {
      expect(sum(out.map((r) => r.weight))).toBeCloseTo(n.weight);
      expect(sum(out.map((r) => r.h0))).toBeCloseTo(n.h);
    }
    if (n.stage !== 'harness') {
      expect(sum(inn.map((r) => r.weight))).toBeCloseTo(n.weight);
      expect(sum(inn.map((r) => r.h1))).toBeCloseTo(n.h);
    }
  }
});

test('ribbons wear their lab end to end, even into the bill', () => {
  for (const r of flow.ribbons) expect(r.ore).toBe(`ore.${r.lab}`);
  const toBill = flow.ribbons.filter((r) => r.to === 'bill:output' && r.from === 'workspace:w1');
  expect(toBill.map((r) => r.lab).sort()).toEqual(['anthropic', 'google']);
});

test('ribbons start at the right edge of their node and end at the left', () => {
  const r = flow.ribbons[0]!;
  const from = flow.nodes.find((n) => n.key === r.from)!, to = flow.nodes.find((n) => n.key === r.to)!;
  expect(r.x0).toBe(from.x + 12);
  expect(r.x1).toBe(to.x);
});

test('caps pool the rest: one node per stage', () => {
  const f = flowOf(records, { ...base, maxModels: 2, maxWorkspaces: 3 }, look);
  const models = stageNodes(f, 'model');
  expect(models.map((n) => n.key)).toEqual(['model:opus', 'model:gpt-a', 'model:others']); // sonnet ties gpt-a at 20: by name
  expect(models.at(-1)).toMatchObject({ label: '3 more', mesh: '', ore: null, pooled: true });
  const ws = stageNodes(f, 'workspace');
  expect(ws).toHaveLength(4);
  expect(ws.at(-1)).toMatchObject({ key: 'workspace:others', label: '2 more floors', pooled: true });
  expect(ws.at(-1)!.weight).toBe(records.filter((r) => !['w1', 'w2', 'w3'].includes(r.workspace)).reduce((n, r) => n + r.weight, 0));
  for (const s of STAGES) expect(sum(stageNodes(f, s).map((n) => n.weight))).toBeCloseTo(f.total);
  // Pooled ribbons are flagged, and the sums still close.
  expect(f.ribbons.some((r) => r.pooled)).toBe(true);
  for (const n of f.nodes.filter((n) => n.stage !== 'bill')) {
    expect(sum(f.ribbons.filter((r) => r.from === n.key).map((r) => r.weight))).toBeCloseTo(n.weight);
  }
});

test('one value past the cap is still pooled, and counted', () => {
  const f = flowOf(records, { ...base, maxWorkspaces: 4 }, look);
  expect(stageNodes(f, 'workspace').at(-1)!.label).toBe('1 more floors');
});

test('thin ribbons merge into one remainder per source node', () => {
  const f = flowOf(records, { ...base, minRibbon: 0.1 }, look); // under 10.9 of 109
  const pool = f.ribbons.filter((r) => r.to === 'workspace:others');
  expect(pool.length).toBeGreaterThan(0);
  // One per source node (and lab, since the pool mixes labs).
  const keys = pool.map((r) => `${r.from}~${r.lab}`);
  expect(new Set(keys).size).toBe(keys.length);
  for (const s of STAGES) expect(sum(stageNodes(f, s).map((n) => n.weight))).toBeCloseTo(f.total);
  for (const n of f.nodes) {
    if (n.stage !== 'harness') expect(sum(f.ribbons.filter((r) => r.to === n.key).map((r) => r.weight))).toBeCloseTo(n.weight);
    if (n.stage !== 'bill') expect(sum(f.ribbons.filter((r) => r.from === n.key).map((r) => r.weight))).toBeCloseTo(n.weight);
  }
});

test('a minimum node is lent from the largest', () => {
  const tiny = [...records, rec('cc', 'anthropic', 'opus', 'w9', 0.01)];
  const f = flowOf(tiny, { ...base, minRibbon: 0 }, look);
  const n = f.nodes.find((x) => x.key === 'workspace:w9')!;
  expect(n.h).toBe(2);
  expect(sum(stageNodes(f, 'workspace').map((x) => x.h))).toBeCloseTo(sum(stageNodes(f, 'harness').map((x) => x.h)));
});

test('threads: every distinct path, summing to the total', () => {
  expect(sum(flow.threads.map((t) => t.weight))).toBeCloseTo(flow.total);
  expect(new Set(flow.threads.map((t) => t.key)).size).toBe(flow.threads.length);
  for (const t of flow.threads) {
    expect(t.nodes).toHaveLength(5);
    expect(t.ribbons).toHaveLength(4);
    for (const k of t.nodes) expect(flow.nodes.some((n) => n.key === k)).toBe(true);
    for (const k of t.ribbons) expect(flow.ribbons.some((r) => r.key === k)).toBe(true);
  }
});

test('trace of a model is exactly the threads through it', () => {
  const t = trace(flow, 'model:gem');
  const through = flow.threads.filter((x) => x.nodes.includes('model:gem'));
  expect(t.weight).toBeCloseTo(7);
  expect(t.weight).toBeCloseTo(sum(through.map((x) => x.weight)));
  expect(t.share).toBeCloseTo(7 / flow.total);
  expect(new Set(through.flatMap((x) => x.nodes))).toEqual(t.nodes);
  expect(new Set(through.flatMap((x) => x.ribbons))).toEqual(t.ribbons);
  expect([...t.nodes].filter((k) => k.startsWith('harness:')).sort()).toEqual(['harness:codex', 'harness:pi']);
  expect([...t.nodes].filter((k) => k.startsWith('lab:'))).toEqual(['lab:google']);
  expect(trace(flow, 'nope').weight).toBe(0);
});

test('trace of a ribbon', () => {
  const r = flow.ribbons.find((x) => x.key === 'harness:codex>lab:google')!;
  const t = trace(flow, r.key);
  expect(t.weight).toBeCloseTo(6);
  expect(t.nodes.has('model:gem')).toBe(true);
  expect(t.nodes.has('harness:pi')).toBe(false);
});

test('captionOf names what the path is sure of', () => {
  const c = captionOf(flow, 'model:gem');
  expect(c.names).toEqual(['L-google', 'M-gem']);
  expect(c.weight).toBeCloseTo(7);
  expect(c.conversations).toBe(2);
  expect(c.heaviest.map((t) => t.names)).toEqual([
    ['H-codex', 'L-google', 'M-gem', 'W-w5', 'B-cacheRead'],
    ['H-codex', 'L-google', 'M-gem', 'W-w5', 'B-output'],
    ['H-pi', 'L-google', 'M-gem', 'W-w1', 'B-cacheRead'],
  ]);
  expect(c.heaviest.map((t) => Number(t.weight.toFixed(3)))).toEqual([3.6, 2.4, 0.6]);
  const b = captionOf(flow, 'model:gpt-b');
  expect(b.names).toEqual(['H-codex', 'L-openai', 'M-gpt-b', 'W-w3']);
});

test('ribbonPath and hitFlow agree', () => {
  const r = flow.ribbons.find((x) => x.key === 'harness:pi>lab:google')!;
  const p = ribbonPath(r);
  expect(p).toEqual([r.x0, r.y0, (r.x0 + r.x1) / 2, r.y0, (r.x0 + r.x1) / 2, r.y1, r.x1, r.y1]);
  expect(ribbonPath(r, 'bottom')[1]).toBeCloseTo(r.y0 + r.h0);
  const mid = bandAt(r, (r.x0 + r.x1) / 2)!;
  expect(mid.top).toBeCloseTo((r.y0 + r.y1) / 2);
  expect(mid.bottom - mid.top).toBeCloseTo((r.h0 + r.h1) / 2);
  expect(bandAt(r, r.x0 - 1)).toBeNull();
  const hit = hitFlow(flow, (r.x0 + r.x1) / 2, (mid.top + mid.bottom) / 2);
  expect(hit).toEqual({ kind: 'ribbon', key: r.key });
  const n = flow.nodes[0]!;
  expect(hitFlow(flow, n.x + 3, n.y + n.h / 2)).toEqual({ kind: 'node', key: n.key });
  expect(hitFlow(flow, -50, -50)).toBeNull();
});

test('mixFlow: identity and ends', () => {
  const other = flowOf(records.slice(0, 5), base, look);
  expect(mixFlow(flow, flow, 0.37)).toEqual(flow);
  expect(mixFlow(flow, other, 0)).toEqual(flow);
  expect(mixFlow(flow, other, 1)).toEqual(other);
});

test('mixFlow: matched interpolate, unmatched grow and shrink in place', () => {
  const other = flowOf(records.slice(0, 5), base, look); // no google, no w5, no pi
  const mid = mixFlow(flow, other, 0.5);
  const gem = flow.nodes.find((n) => n.key === 'model:gem')!;
  const gone = mid.nodes.find((n) => n.key === 'model:gem')!;
  expect(gone.h).toBeCloseTo(gem.h / 2);
  expect(gone.y + gone.h / 2).toBeCloseTo(gem.y + gem.h / 2);
  const a = flow.nodes.find((n) => n.key === 'model:opus')!, b = other.nodes.find((n) => n.key === 'model:opus')!;
  expect(mid.nodes.find((n) => n.key === 'model:opus')!.y).toBeCloseTo((a.y + b.y) / 2);
  const grown = mixFlow(other, flow, 0.25);
  expect(grown.nodes.find((n) => n.key === 'model:gem')!.h).toBeCloseTo(gem.h * 0.25);
});

test('stageLists: five lists with the top three outgoing shares', () => {
  const lists = stageLists(flow);
  expect(lists.map((l) => l.stage)).toEqual([...STAGES]);
  const cc = lists[0]!.items.find((i) => i.key === 'harness:cc')!;
  expect(cc).toMatchObject({ label: 'H-cc', token: 'harness:cc', weight: 70 });
  expect(cc.top).toEqual([{ key: 'lab:anthropic', label: 'L-anthropic', share: 1 }]);
  const ws = lists[3]!.items.find((i) => i.key === 'workspace:w1')!;
  expect(ws.top.map((t) => t.label)).toEqual(['B-cacheRead', 'B-output']);
  expect(ws.top[0]!.share).toBeCloseTo(0.6);
  const lab = lists[1]!.items.find((i) => i.key === 'lab:openai')!;
  expect(lab.top.length).toBe(2);
  expect(lists[4]!.items.every((i) => i.top.length === 0)).toBe(true);
});

test('empty and zero-weight records draw nothing', () => {
  expect(flowOf([], base, look).nodes).toEqual([]);
  const f = flowOf([rec('a', 'x', 'm', 'w', 0)], base, look);
  expect(f.nodes).toEqual([]);
  expect(f.stages).toHaveLength(5);
});

test('a record with no bill falls to unpriced; a bill is rescaled to its weight', () => {
  const f = flowOf([{ ...rec('a', 'x', 'm', 'w', 10), bill: [] }, { ...rec('a', 'x', 'm', 'w', 10), bill: [{ key: 'output', weight: 5 }] }], base, look);
  expect(f.nodes.find((n) => n.key === 'bill:unpriced')!.weight).toBe(10);
  expect(f.nodes.find((n) => n.key === 'bill:output')!.weight).toBe(10);
  expect(f.total).toBe(20);
});
