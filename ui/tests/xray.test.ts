import { expect, test } from 'bun:test';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { metricOf, xrayOf } from '../lib/xray';
import { filesOf } from '../lib/files';
import { neighboursOf } from '../lib/related';
import { makeReader, type Deps } from '../lib/reader';
import { shapeFields } from './fixtures';

const NOTHING = { moments: [], words: [], best: -1, all: true, near: false };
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

const ROW = {
  turn: 0, started_at: '2026-11-20T18:30:11.673Z', ended_at: '2026-11-20T18:32:30.612Z',
  duration_ms: 138939, responses: 14, input_tokens: 1098731, output_tokens: 14815,
  cache_read_tokens: 1030009, cache_creation_tokens: 68694, context_tokens: 96891,
  cost: 1.485766, cumulative_cost: 1.485766, cumulative_tokens: 1113546,
  models: ['claude-opus-5-5'], tool_calls: 21, tool_errors: 0,
  tool_tags: { 'shell:file': 6, 'shell:search': 3, 'shell:vcs': 2 },
};

test('a turn\'s measurements are read field by field; what was not measured is -1, never 0', () => {
  const m = metricOf({ ...ROW, turn: 2, cumulative_cost: 3.5 });
  expect(m).toEqual({
    turn: 2, at: Date.parse('2026-11-20T18:30:11.673Z'), duration: 138939, context: 96891, cost: 1.485766, cumulative: 3.5,
    responses: 14, calls: 21, errors: 0, models: ['claude-opus-5-5'],
    tags: [{ name: 'shell:file', calls: 6 }, { name: 'shell:search', calls: 3 }, { name: 'shell:vcs', calls: 2 }],
  });
  const unpriced = metricOf({ ...ROW, cost: null, cumulative_cost: null, context_tokens: undefined, duration_ms: null, tool_tags: null });
  expect([unpriced.cost, unpriced.cumulative, unpriced.context, unpriced.duration, unpriced.tags]).toEqual([-1, -1, -1, -1, []]);
});

test('the log is ready when the base fetch carries turn_metrics, and none when a server from before them sends none', () => {
  const v = xrayOf({ id: 'c1', turns: [], turn_metrics: { cost_basis: 'session', rows: [{ ...ROW, cost: null, cumulative_cost: null }] } });
  expect([v.status, v.costBasis, v.rows.length, v.rows[0]!.cost]).toEqual(['ready', 'session', 1, -1]);
  exactly(v, 'XRayView', 'ready');
  const legacy = xrayOf({ id: 'c1', turns: [{ prompt: 'Measure the readout', narrative: [] }] });
  expect([legacy.status, legacy.costBasis, legacy.rows]).toEqual(['none', '', []]);
  exactly(xrayOf(undefined), 'XRayView', 'none');
});

test('the Reader\'s base fetch asks for the metrics, and the X-Ray reads that same cached answer', async () => {
  const log: string[] = [];
  const deps: Deps = {
    getJson: async <T>(path: string) => { expect(path).toBe('/api/v1/conversations/c1?include_thinking=true&visible=metrics'); log.push(path); return { conversation: { id: 'c1', turns: [], turn_metrics: { cost_basis: 'responses', rows: [ROW] } } } as T; },
    postJson: async () => { throw new Error('unexpected write'); },
    findConversation: async () => undefined,
    putTag: () => {}, tagsSince: () => () => undefined,
    oreOf: () => 'ore.slate',
    soughtIn: async () => NOTHING,
    passageIn: async () => NOTHING,
  };
  const reader = makeReader(deps);
  await reader.transcript(['c1', '', 0, 6, 'UTC', '', '', '', 0], undefined as never, undefined as never, undefined as never);
  expect(xrayOf(await reader.base('c1')).rows.length).toBe(1);
  expect(log).toEqual(['/api/v1/conversations/c1?include_thinking=true&visible=metrics']);
});

test('the files a conversation touched, how many others touched each, and the filter that keeps them', () => {
  const body = {
    id: 'c1',
    files: [
      { path: '/h/siftd/serve/routes.py', basename: 'routes.py', ops: { r: 3, e: 2, w: 0 }, others: 61, turns: [4, 9], first_at: '2026-11-20T18:31:02Z', last_at: '2026-11-20T19:02:11Z' },
      { path: '/h/siftd/README.md', ops: { r: 1 }, turns: [1] },
      { path: '/h/siftd/a|b.md', ops: { r: 1 }, others: 1, turns: [1] },
    ],
    shared: [{ id: 'c2', files: 2, paths: ['/h/siftd/serve/routes.py', '/h/siftd/README.md'], last_at: '2026-11-22T10:00:00Z' }, { id: 'c3', files: 1, paths: ['/h/siftd/serve/routes.py'] }],
    coverage: { harness: 'codex_cli', recorded: false, note: 'codex_cli edits files through shell commands; no file tool calls are recorded' },
  };
  const v = filesOf(body);
  expect(v.files.map((f) => [f.basename, f.reads, f.edits, f.writes, f.turns, f.others, f.token])).toEqual([
    ['routes.py', 3, 2, 0, [4, 9], 61, 'file:/h/siftd/serve/routes.py'], ['README.md', 1, 0, 0, [1], 0, 'file:/h/siftd/readme.md'], ['a|b.md', 1, 0, 0, [1], 1, ''],
  ]);
  expect([v.status, v.recorded, v.note, v.shared.map((s) => s.last)]).toEqual(['ready', false, 'codex_cli edits files through shell commands; no file tool calls are recorded', ['2026-11-22T10:00:00Z', '']]);
  exactly(v, 'FilesView', 'files');
  exactly(filesOf({}), 'FilesView', 'empty');
});

test('related: ids and scores from the wire, best first, a kin flag kept as the wire spells it', () => {
  const n = neighboursOf({ id: 'c1', status: 'ready', related: [{ id: 'c2', score: 0.712, kin: null }, { id: 'c3', score: 0.705, kin: 'sibling' }, { score: 0.5 }] });
  expect(n).toEqual({ status: 'ready', related: [{ id: 'c2', score: 0.712, kin: '' }, { id: 'c3', score: 0.705, kin: 'sibling' }] });
  expect(neighboursOf({ status: 'no_index', related: [] })).toEqual({ status: 'no_index', related: [] });
});
