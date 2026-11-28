import { expect, test } from 'bun:test';
import { familyOf, summarizeInput, toTranscript } from '../lib/transcript';

const call = (name: string, extra: object = {}) => ({ type: 'tool_call', name, count: 1, status: 'success', ...extra });
const conv = (turns: object[], extra: object = {}) => ({
  id: 'c1', workspace: '/home/ada/code/siftd', model: 'claude-fable-5-2', started_at: '2026-11-27T23:48:00Z',
  total_tokens: 11_525_408, cost: 9.8925, tags: ['review'], turns, ...extra,
});
const base = { shown: 99, offset: 0, via: 'claude_code', viaName: 'Claude Code', by: 'anthropic', ore: 'ore.clay' };
const run = (c: any, show = '') => toTranscript(c, { ...base, show });

const TURN = {
  timestamp: '2026-11-27T23:48:00Z', prompt: 'Review it.\nPlease.',
  narrative: [
    { type: 'thinking', content: 'hmm' },
    call('shell.execute', { count: 2 }),
    call('file.read', { status: 'error' }),
    { type: 'text', content: 'Read it.' },
    { type: 'text', content: '   ' },
    call('search.grep'),
    call('file.edit'),
  ],
};

test('tools fall into families by name', () => {
  const fam = (n: string) => familyOf(n);
  expect(['shell.execute', 'shell.wait', 'code.execute'].map(fam)).toEqual(['ran', 'ran', 'ran']);
  expect(['file.read', 'file.glob', 'read_file'].map(fam)).toEqual(['read', 'read', 'read']);
  expect(['file.write', 'file.edit', 'notebook.edit', 'document.write', 'edit_file', 'write_file'].map(fam).every((f) => f === 'edited')).toBe(true);
  expect(['search.grep', 'tool.search', 'search.code'].map(fam)).toEqual(['searched', 'searched', 'searched']);
  expect(['search.web', 'web.fetch'].map(fam)).toEqual(['fetched', 'fetched']);
  expect(['task.spawn', 'workflow.run', 'skill.invoke', 'send_message', 'manage_task'].map(fam).every((f) => f === 'delegated')).toBe(true);
  expect(['ui.ask', 'call_mcp_tool', 'mcp__x__y', 'unheard'].map(fam).every((f) => f === 'other')).toBe(true);
});

test('layers count the whole conversation and leave out empty families', () => {
  const t = run(conv([TURN]), 'ran,thought');
  expect(t.layers).toEqual([
    { key: 'thought', name: 'thought', count: 1, on: true },
    { key: 'calls', name: 'tools', count: 5, on: false },
    { key: 'ran', name: 'ran', count: 2, on: true },
    { key: 'read', name: 'read', count: 1, on: false },
    { key: 'edited', name: 'edited', count: 1, on: false },
    { key: 'searched', name: 'searched', count: 1, on: false },
    { key: 'failed', name: 'failed', count: 1, on: false },
  ]);
  const empty = run(conv([{ timestamp: '', prompt: 'x', narrative: [] }]));
  expect(empty.layers.map((l) => [l.key, l.count])).toEqual([['thought', 0], ['calls', 0], ['failed', 0]]);
});

const shape = (t: ReturnType<typeof run>, n = 0) => t.turns[n]!.events.map((e) => [e.key, e.kind, e.count, e.failed, e.body]);

test('with nothing on, prose passes and every run held back is one fold', () => {
  expect(shape(run(conv([TURN])))).toEqual([
    ['t0-0', 'fold', 4, 1, '3 tool calls · shell.execute ×2 · file.read · 1 thought'],
    ['t0-3', 'said', 0, 0, 'Read it.'],
    ['t0-5', 'fold', 2, 0, '2 tool calls · search.grep · file.edit'],
  ]);
});

test('thought passes alone, and a family passes only its own calls', () => {
  expect(shape(run(conv([TURN]), 'thought')).map((e) => e[1])).toEqual(['thought', 'fold', 'said', 'fold']);
  const ran = run(conv([TURN]), 'ran');
  expect(shape(ran)).toEqual([
    ['t0-0', 'fold', 1, 0, '1 thought'],
    ['t0-1', 'call', 2, 0, ''],
    ['t0-2', 'fold', 1, 1, '1 tool call · file.read'],
    ['t0-3', 'said', 0, 0, 'Read it.'],
    ['t0-5', 'fold', 2, 0, '2 tool calls · search.grep · file.edit'],
  ]);
  expect(ran.turns[0]!.events[1]).toEqual({ key: 't0-1', kind: 'call', family: 'ran', name: 'shell.execute', body: '', count: 2, failed: 0, callId: '' });
});

test('calls passes every call; failed passes only failures', () => {
  expect(shape(run(conv([TURN]), 'calls')).map((e) => e[1])).toEqual(['fold', 'call', 'call', 'said', 'call', 'call']);
  const failed = run(conv([TURN]), 'failed');
  expect(shape(failed).map((e) => e[1])).toEqual(['fold', 'call', 'said', 'fold']);
  expect(failed.turns[0]!.events[1]).toMatchObject({ name: 'file.read', failed: 1, family: 'read' });
  // failed together with a family: only that family's failures
  const both = run(conv([TURN]), 'failed,ran');
  expect(shape(both).map((e) => e[1])).toEqual(['fold', 'said', 'fold']);
  const readFailed = run(conv([TURN]), 'failed,read');
  expect(shape(readFailed).map((e) => e[1])).toEqual(['fold', 'call', 'said', 'fold']);
});

test('a call carries its input summary and id when known', () => {
  const rich = conv([{ timestamp: '', prompt: 'p', narrative: [
    call('shell.execute', { input: JSON.stringify({ command: 'ls   -la\n/tmp', description: 'list' }), tool_call_id: 'K1' }),
    call('file.read', { input: JSON.stringify({ file_path: '/a/b.ts' }), tool_call_id: 'K2' }),
  ] }]);
  const events = run(rich, 'calls').turns[0]!.events;
  expect(events.map((e) => [e.body, e.callId])).toEqual([['ls -la /tmp', 'K1'], ['/a/b.ts', 'K2']]);
});

test('input summaries', () => {
  expect(summarizeInput(JSON.stringify({ description: 'd', pattern: 'p' }))).toBe('p');
  expect(summarizeInput(JSON.stringify({ query: 'q', url: 'u' }))).toBe('q');
  expect(summarizeInput(JSON.stringify({ other: 1 }))).toBe('');
  expect(summarizeInput(undefined)).toBe('');
  expect(summarizeInput('not json at all')).toBe('not json at all');
  expect(summarizeInput('x'.repeat(300))).toHaveLength(160);
  const long = summarizeInput(JSON.stringify({ command: 'y'.repeat(300) }));
  expect(long).toHaveLength(160);
  expect(long.endsWith('…')).toBe(true);
});

test('folds name at most four tools, most used first, then count the rest', () => {
  const names = ['a.one', 'b.two', 'c.three', 'd.four', 'e.five', 'f.six'];
  const narrative = [...names.map((n, i) => call(n, { count: i === 3 ? 5 : 1 })), { type: 'thinking', content: 'x' }, { type: 'thinking', content: 'y' }];
  const [fold] = run(conv([{ timestamp: '', prompt: 'p', narrative }])).turns[0]!.events;
  expect(fold!.body).toBe('10 tool calls · d.four ×5 · a.one · b.two · c.three · +2 more · 2 thoughts');
  expect(fold!.count).toBe(12);
});

test('strata: one per family present plus thought, in order, sized by count', () => {
  const t = run(conv([TURN]), 'ran,thought').turns[0]!;
  expect(t.strata).toEqual([
    { family: 'ran', h: 6, on: true },
    { family: 'read', h: 4, on: false },
    { family: 'edited', h: 4, on: false },
    { family: 'searched', h: 4, on: false },
    { family: 'thought', h: 4, on: true },
  ]);
  expect(t.calls).toBe(5);
  expect(t.failed).toBe(1);
  const big = run(conv([{ timestamp: '', prompt: 'p', narrative: [call('shell.execute', { count: 400 })] }])).turns[0]!;
  expect(big.strata[0]!.h).toBe(28);
  expect(run(conv([TURN]), 'calls').turns[0]!.strata.every((s) => s.family === 'thought' || s.on)).toBe(true);
});

test('title, headers and turn fields', () => {
  const t = run(conv([TURN, { timestamp: '2026-11-28T00:10:00Z', prompt: null, narrative: [] }]));
  expect(t.title).toBe('Review it.');
  expect(t.workspace).toBe('siftd');
  expect(t.path).toBe('/home/ada/code/siftd');
  expect(t.started).toBe('Fri 27 Nov 2026, 23:48');
  expect(t.tokens).toBe('11.5M');
  expect(t.cost).toBe('$9.89');
  expect(t.total).toBe(2);
  expect(t.via).toBe('claude_code');
  expect(t.turns.map((x) => [x.key, x.n, x.when, x.prompt])).toEqual([['turn-0', '01', '23:48', 'Review it.\nPlease.'], ['turn-1', '02', '00:10', '']]);
  expect(t.turns[1]!.weight).toBe(1);
  expect(run(conv([{ timestamp: '', prompt: null, narrative: [] }])).title).toBe('siftd');
  expect(run(conv([{ timestamp: '', prompt: 'z'.repeat(200), narrative: [] }])).title).toHaveLength(140);
  expect(toTranscript(conv([TURN, TURN]), { ...base, show: '', shown: 1 }).turns).toHaveLength(1);
  expect(toTranscript(conv([TURN, TURN]), { ...base, show: '', shown: 1 }).total).toBe(2);
});
