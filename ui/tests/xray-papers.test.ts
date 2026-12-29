import { expect, test } from 'bun:test';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { filesOf, stripOf } from '../lib/files';
import { combOf, depthOf, holeY, spawnedIn, swarmOf } from '../lib/lineage';
import { shapeFields } from './fixtures';
import type { Conversation } from '../lib/corpus';

const SHAPES = shapeFields(readFileSync(join(import.meta.dir, '..', 'shapes.contract'), 'utf8'));
function exactly(value: unknown, type: string, where: string) {
  if (type.endsWith('[]')) { expect(Array.isArray(value), where).toBe(true); (value as unknown[]).forEach((v, i) => exactly(v, type.slice(0, -2), `${where}[${i}]`)); return; }
  if (type === 'string') return expect(typeof value, where).toBe('string');
  if (type === 'number') { expect(typeof value, where).toBe('number'); return expect(Number.isFinite(value as number), where).toBe(true); }
  if (type === 'bool') return expect(typeof value, where).toBe('boolean');
  const fields = SHAPES.get(type);
  expect(fields, `shape ${type}`).toBeDefined();
  expect(Object.keys(value as object).sort(), where).toEqual(fields!.map((f) => f.name).sort());
  for (const f of fields!) exactly((value as Record<string, unknown>)[f.name], f.type, `${where}.${f.name}`);
}

test('a file\'s depth strip: a tick at each turn that touched it, depth running right over the conversation\'s turns', () => {
  expect(stripOf([0, 9], 10)).toBe('M7.5 6V18M151.5 6V18');
  const v = filesOf({ files: [{ path: '/a/b.py', ops: { r: 2, e: 1 }, turns: [1, 3] }], coverage: { recorded: true } }, 8);
  expect(v.files[0]!.strip).toBe('M29.5 6V18M69.5 6V18');
  expect(filesOf({ files: [{ path: '/a', turns: [4] }] }).files[0]!.strip).toBe('M143.5 6V18');
  exactly(v, 'FilesView', 'files');
});

test('FILES says what was changed before what was only read, each by path', () => {
  const files = [['/a', { r: 3 }], ['/b', { e: 1 }], ['/c', { r: 1 }], ['/d', { r: 9, w: 1 }]].map(([path, ops]) => ({ path, ops, turns: [0] }));
  expect(filesOf({ files }).files.map((f) => f.path)).toEqual(['/b', '/d', '/a', '/c']);
});

const C = (id: string, over: Partial<Conversation> = {}): Conversation => ({
  id, workspace: '/h/siftd', name: 'siftd', model: 'claude-sonnet-5-5', vendor: 'anthropic', harness: 'claude_code', title: `Opening of ${id}`, ore: 'ore.clay',
  at: 0, turns: 1, tokens: 0, cost: 0.5, tags: [], parent: '', kin: '', agent: '', agentNote: '', ended: 0, branch: '', errors: 0, tools: {}, toolErrors: {}, toolTags: {}, usage: null, ...over,
});

test('the swarm as a drafted bore: each sidetrack leaves the hole at the turn that had begun when it began', () => {
  const t0 = Date.parse('2026-11-20T10:00:00Z');
  const starts = [t0, t0 + 60_000, t0 + 120_000];
  expect(depthOf(starts, t0 - 1)).toBe(-1);
  expect(depthOf(starts, t0 + 90_000)).toBe(1);
  expect(depthOf(starts, t0 + 999_000)).toBe(2);
  const all = [
    C('p', { turns: 3, at: t0 }),
    C('k1', { parent: 'p', kin: 'subagent', agent: 'Explore', at: t0 + 70_000, cost: null }),
    C('k2', { parent: 'p', kin: 'subagent', at: t0 + 80_000 }),
    C('k3', { parent: 'p', kin: 'fork', at: t0 + 130_000 }),
    C('x', { parent: 'p', kin: '', at: t0 }),
  ];
  const v = swarmOf('p', all, starts, t0, 'UTC');
  expect([v.status, v.rootId, v.open, v.rootTurns]).toEqual(['ready', 'p', true, 3]);
  expect(v.sidetracks.map((s) => [s.id, s.turn, s.kin, s.self, s.cost])).toEqual([['k1', 1, 'subagent', false, '–'], ['k2', 1, 'subagent', false, '$0.50'], ['k3', 2, 'fork', false, '$0.50']]);
  expect(v.sent.map((s) => [s.turn, s.count])).toEqual([[1, 2], [2, 1]]);
  expect(v.sidetracks.map((s) => s.spent)).toEqual([-1, 0.5, 0.5]);
  expect(v.sent[0]!.y).toBe(84.5);
  expect(v.comb).toBe('M30.5 84.5H39.5M36.5 84.5V92.5M39.5 84.5V92.5M30.5 133.5H36.5M36.5 133.5V141.5');
  expect([0, 1, 2].map((turn) => holeY(turn, 3))).toEqual([35.5, 84.5, 133.5]);
  expect(v.selfLeg).toBe('');
  exactly(v, 'SwarmView', 'swarm');
  const fromKid = swarmOf('k2', all, starts, t0, 'UTC');
  expect([fromKid.rootId, fromKid.open, fromKid.sidetracks.filter((s) => s.self).map((s) => s.id)]).toEqual(['p', false, ['k2']]);
  expect(fromKid.selfLeg).toBe('M39.5 84.5V92.5');
  const many = combOf([{ turn: 0, count: 38 }, { turn: 1, count: 2 }], 60, null);
  expect((many.comb.match(/V/g) ?? []).length).toBe(37);
  const turns = [{ narrative: [{ type: 'tool_call', name: 'spawn_agent', count: 2, status: 'success' }, { type: 'tool_call', name: 'send_message', count: 9, status: 'success' }] }];
  expect(spawnedIn(turns)).toBe(2);
  const unlinked = swarmOf('k3', [C('k3')], [], t0, 'UTC', spawnedIn(turns));
  expect([unlinked.spawned, unlinked.sidetracks.length]).toEqual([2, 0]);
  exactly(unlinked, 'SwarmView', 'unlinked');
  expect(swarmOf('k3', [C('k3')], [], t0, 'UTC').sidetracks).toEqual([]);
  expect(swarmOf('nope', all, starts, t0, 'UTC').status).toBe('none');
  exactly(swarmOf('nope', all, starts, t0, 'UTC'), 'SwarmView', 'none');
});

test('every group of a swarm has its count, and none of a comb lies on another or on a count, however close they left', () => {
  for (const turns of [1, 3, 43, 400]) for (const n of [1, 2, 11, 12, 30]) for (const from of [0, turns - n]) {
    if (n > turns) continue;
    const sent = Array.from({ length: n }, (_, i) => ({ turn: Math.max(0, from) + i, count: 1 + ((i * 7) % 40) })), { stamps, tall, comb } = combOf(sent, turns, null);
    expect(stamps.map((s) => s.count)).toEqual(sent.map((s) => s.count));
    for (let i = 0; i < n; i++) {
      const y = stamps[i]!.y, next = stamps[i + 1]?.y ?? tall;
      // A comb's legs are 8 px, its count's capitals 4 px either side of its spine.
      expect([turns, n, i, y >= 4 && y + 8 <= tall && next - y >= (i + 1 < n ? 13 : 8), Number.isInteger(y - 0.5)]).toEqual([turns, n, i, true, true]);
    }
    // Each still leaves the hole at its own depth.
    expect(comb.match(/M30\.5 [\d.]+/g)).toEqual(sent.map((s) => `M30.5 ${holeY(s.turn, turns, tall)}`));
  }
  expect(combOf([{ turn: 0, count: 1 }, { turn: 42, count: 3 }], 43, null).tall).toBe(168);
});

test("SWARM's head sums the agents alone, not the session that sent them; what is not priced is counted, never a nought", () => {
  const head = (...kids: Partial<Conversation>[]) => { const v = swarmOf('p', [C('p', { tokens: 9e6, cost: 90, errors: 4 }), ...kids.map((k, i) => C(`k${i}`, { parent: 'p', kin: 'subagent', ...k }))], [], 0, 'UTC'); return [v.tokens, v.cost, v.unpriced, v.failed]; };
  expect(head({ tokens: 1500, cost: 1.25, errors: 3 }, { tokens: 500, cost: null }, { cost: 2, errors: 1 })).toEqual(['2.0k', '$3.25', 1, 2]);
  expect(head({ cost: null }, { cost: null })).toEqual(['0', '', 2, 0]);
});

test('FILES: rows whose basenames collide are named by the nearest directory where they differ; the shared count is a floor at the cap', async () => {
  const { labelsOf, SHARED_CAP } = await import('../lib/files');
  expect(labelsOf(['/h/a/docs/sql/worker.sql', '/h/a/src/sql/worker.sql', '/h/a/README.md'])).toEqual(['docs/worker.sql', 'src/worker.sql', 'README.md']);
  expect(labelsOf(['/x/worker.sql', '/y/worker.sql', '/y/z/worker.sql'])).toEqual(['x/worker.sql', 'y/worker.sql', 'z/worker.sql']);
  expect(SHARED_CAP).toBe(50);
  const v = filesOf({ files: [{ path: '/a/w.sql', turns: [0] }, { path: '/b/w.sql', turns: [1] }], shared_status: 'building' }, 2);
  expect([v.files.map((f) => f.label), v.sharing]).toEqual([['a/w.sql', 'b/w.sql'], 'building']);
  exactly(v, 'FilesView', 'files');
});
