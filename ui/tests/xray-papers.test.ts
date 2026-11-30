// The bore's papers (lib/files.ts, lib/related.ts, lib/lineage.ts): each source answers exactly its shape, and a
// file's strip, a neighbour's place and a sidetrack's depth are what the wire and the corpus say.
import { expect, test } from 'bun:test';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { filesOf, stripOf } from '../lib/files';
import { BORE, HOLE_X, combOf, depthOf, holeY, spawnedIn, swarmOf } from '../lib/lineage';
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
  const v = filesOf({ files: [{ path: '/a/b.py', ops: { r: 2, e: 1 }, turns: [1, 3] }], coverage: { recorded: true } }, 4);
  expect(v.files[0]!.strip).toBe(stripOf([1, 3], 4));
  // Without the conversation's length the strip's depth is the last turn that touched it.
  expect(filesOf({ files: [{ path: '/a', turns: [4] }] }).files[0]!.strip).toBe(stripOf([4], 5));
  exactly(v, 'FilesView', 'files');
});

const C = (id: string, over: Partial<Conversation> = {}): Conversation => ({
  id, workspace: '/h/siftd', name: 'siftd', model: 'claude-sonnet-5-5', vendor: 'anthropic', harness: 'claude_code', opening: `Opening of ${id}`, ore: 'ore.clay',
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
  const v = swarmOf('p', all, starts, t0, 0);
  expect([v.status, v.rootId, v.open, v.rootTurns]).toEqual(['ready', 'p', true, 3]);
  expect(v.sidetracks.map((s) => [s.id, s.turn, s.kin, s.self, s.cost])).toEqual([['k1', 1, 'subagent', false, '–'], ['k2', 1, 'subagent', false, '$0.50'], ['k3', 2, 'fork', false, '$0.50']]);
  expect(v.sent.map((s) => [s.turn, s.count])).toEqual([[1, 2], [2, 1]]);
  // Drawn down: each depth a comb leaving the hole rightward at that turn's depth, one 8 px leg a sidetrack, 3 px apart.
  const y1 = holeY(1, 3);
  expect(v.sent[0]!.y).toBe(y1);
  expect(v.comb.startsWith(`M${HOLE_X} ${y1}H${HOLE_X + 6 + 3}M${HOLE_X + 6} ${y1}V${y1 + 8}M${HOLE_X + 9} ${y1}V${y1 + 8}`)).toBe(true);
  expect(holeY(0, 3)).toBeGreaterThan(10);
  expect(holeY(2, 3)).toBeLessThan(BORE - 10);
  expect(v.selfLeg).toBe('');
  exactly(v, 'SwarmView', 'swarm');
  // Opened from a sub-agent, the hole is its parent's, and it is the sidetrack marked as this one: its leg in pyrite.
  const fromKid = swarmOf('k2', all, starts, t0, 0);
  expect([fromKid.rootId, fromKid.open, fromKid.sidetracks.filter((s) => s.self).map((s) => s.id)]).toEqual(['p', false, ['k2']]);
  expect(fromKid.selfLeg).toBe(`M${HOLE_X + 9} ${y1}V${y1 + 8}`);
  // Many at one depth are a comb, its count stamped once; a second stamp within a stamp's height is left out.
  const many = combOf([{ turn: 0, count: 38 }, { turn: 1, count: 2 }], 60, null);
  expect(many.stamps.map((s) => s.stamp)).toEqual([true, false]);
  expect((many.comb.match(/V/g) ?? []).length).toBe(Math.min(38, Math.floor((BORE - HOLE_X - 32) / 3)) + 2);
  // Agents sent (spawn calls) but none linked: the paper knows how many were sent, and has no sidetracks.
  const turns = [{ narrative: [{ type: 'tool_call', name: 'spawn_agent', count: 2, status: 'success' }, { type: 'tool_call', name: 'send_message', count: 9, status: 'success' }] }];
  expect(spawnedIn(turns)).toBe(2);
  const unlinked = swarmOf('k3', [C('k3')], [], t0, 0, spawnedIn(turns));
  expect([unlinked.spawned, unlinked.sidetracks.length]).toEqual([2, 0]);
  exactly(unlinked, 'SwarmView', 'unlinked');
  // A bore with nothing sent out has no sidetracks; an unknown one is none.
  expect(swarmOf('k3', [C('k3')], [], t0, 0).sidetracks).toEqual([]);
  expect(swarmOf('nope', all, starts, t0, 0).status).toBe('none');
  exactly(swarmOf('nope', all, starts, t0, 0), 'SwarmView', 'none');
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
