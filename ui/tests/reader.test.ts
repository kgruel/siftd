import { useAuth, type PageAuth } from '../lib/auth';
import { expect, test } from 'bun:test';
import { makeReader, took, inputText, outputText, type Deps } from '../lib/reader';
import { Refusal } from '../lib/http';
import { longWhen } from '../lib/format';
import type { Moment, Sought } from '../lib/search';
import { conv } from './fixtures';

const NOTHING: Sought = { moments: [], words: [], best: -1, all: true, near: false };

const rich = (n: number, from: number) => Array.from({ length: n }, (_, i) => ({
  timestamp: '2026-11-20T10:00:00Z', prompt: `Prompt ${from + i}`,
  narrative: [
    { type: 'tool_call', name: 'shell.execute', count: 1, status: from + i === 1 ? 'error' : 'success', input: JSON.stringify({ command: `echo ${from + i}` }), result: JSON.stringify({ content: `out ${from + i}` }), tool_call_id: `K${from + i}` },
    { type: 'text', content: 'done' },
  ],
}));
const plain = (n: number) => Array.from({ length: n }, (_, i) => ({
  timestamp: '2026-11-20T10:00:00Z', prompt: `Prompt ${i}`,
  narrative: [{ type: 'tool_call', name: 'shell.execute', count: 2, status: 'success', tool_call_id: `K${i}` }, { type: 'text', content: 'done' }],
}));

function setup(total = 8, over: Partial<Deps> = {}) {
  const log: string[] = [];
  const written: [string, string, boolean][] = [];
  const posts: unknown[] = [];
  const deps: Deps = {
    async getJson(path: string) {
      log.push(path);
      const m = path.match(/^\/api\/v1\/conversations\/(\w+)\?(.*)$/);
      if (m) {
        if (m[1] === 'nope') throw new Error('siftd answered 404 for ' + path);
        const q = new URLSearchParams(m[2]);
        const head = { id: m[1], workspace: '/w/siftd', project: 'siftd', model: 'claude-fable-5-2', started_at: '2026-11-20T10:00:00Z', tags: ['review'], total_tokens: 1000, cost: 1 };
        if (!q.has('anchor')) {
          expect([...q]).toEqual([['include_thinking', 'true'], ['visible', 'metrics']]);
          return { conversation: { ...head, turns: plain(total) } };
        }
        const at = Number(q.get('anchor_value')), end = Number(q.get('window_end'));
        expect([...q]).toEqual([
          ['include_thinking', 'true'], ['include_tool_content', 'true'], ['anchor', 'at_turn'],
          ['anchor_value', String(at)], ['window_start', '0'], ['window_end', String(end)],
        ]);
        expect([at >= 0, at < total, at % 6, end]).toEqual([true, true, 0, Math.min(5, total - 1 - at)]);
        return { conversation: { ...head, turns: rich(end + 1, at) } };
      }
      if (path === '/api/v1/events/E1') return { timestamp: '2026-11-20T10:00:00Z', tool_call: { tool_name: 'shell.execute', status: 'success', input: '{"command":"ls"}', result: '{"x":1}', attributes: { completed_at: '2026-11-20T10:00:02.400Z', stdout: 'a\nb' } } };
      throw new Error('siftd answered 404 for ' + path);
    },
    async postJson(path: string, body: unknown) {
      expect(path).toBe('/api/v1/tag');
      const action = (body as { action: string }).action;
      if (action !== 'apply' && action !== 'remove') throw new Error(`unexpected tag action: ${action}`);
      expect(body).toEqual({
        action, tags: [action === 'apply' ? 'keep' : 'review'], entity_type: 'conversation', entity_id: 'c1',
      });
      posts.push([path, body]);
      return {
        action, results: [{ tag: action === 'apply' ? 'keep' : 'review', status: action === 'apply' ? 'applied' : 'removed', count: 1 }],
      } as any;
    },
    async findConversation(id: string) {
      return id === 'c1' ? { id, workspace: '/w/siftd', name: 'siftd', model: 'claude-fable-5-2', vendor: 'anthropic', harness: 'claude_code', title: '', stem: '', ore: 'ore.clay', at: 0, turns: 1, tokens: 1, cost: 1, tags: ['review'] } : undefined;
    },
    putTag: (id, tag, on) => { written.push([id, tag, on]); },
    rowSince: () => () => undefined,
    oreOf: (v) => `ore.${v}`,
    soughtIn: async () => NOTHING,
    passageIn: async () => NOTHING,
    ...over,
  };
  return { reader: makeReader(deps), log, written, posts };
}

test('without call layers the plain narrative is fetched once per conversation', async () => {
  const { reader, log } = setup();
  const a = await reader.transcript(['c1', '', 0, 8, 0, '', '', '', 0]);
  await reader.transcript(['c1', 'thought', 0, 8, 0, '', '', '', 0]);
  expect(log).toEqual(['/api/v1/conversations/c1?include_thinking=true&visible=metrics']);
  expect(a.via).toBe('claude_code');
  expect(a.viaName).toBe('Claude Code');
  expect(a.by).toBe('anthropic');
  expect(a.ore).toBe('ore.clay');
  expect(a.turns).toHaveLength(8);
});

test('a call layer fetches rich blocks of six turns that cover what is shown, once each', async () => {
  const { reader, log } = setup(8);
  const t = await reader.transcript(['c1', 'calls', 0, 2, 0, '', '', '', 0]);
  expect(log).toEqual([
    '/api/v1/conversations/c1?include_thinking=true&visible=metrics',
    '/api/v1/conversations/c1?include_thinking=true&include_tool_content=true&anchor=at_turn&anchor_value=0&window_start=0&window_end=5',
  ]);
  expect(t.turns).toHaveLength(2);
  expect(t.turns[0]!.events[0]).toMatchObject({ kind: 'call', name: 'shell.execute', body: 'echo 0', count: 1, callId: 'K0' });
  expect(t.turns[1]!.events[0]).toMatchObject({ failed: 1 });
  await reader.transcript(['c1', 'ran', 0, 7, 0, '', '', '', 0]);
  expect(log).toHaveLength(3);
  expect(log[2]).toContain('anchor_value=6&window_start=0&window_end=1');
  await reader.transcript(['c1', 'failed', 0, 8, 0, '', '', '', 0]);
  expect(log).toHaveLength(3);
});

test('turns outside the fetched blocks keep the plain narrative', async () => {
  const { reader } = setup(8);
  const t = await reader.transcript(['c1', 'calls', 0, 3, 0, '', '', '', 0]);
  expect(t.turns.map((turn) => turn.prompt)).toEqual(['Prompt 0', 'Prompt 1', 'Prompt 2']);
  expect(t.total).toBe(8);
  expect(t.beds.map((bed) => bed.calls)).toEqual([1, 1, 1, 1, 1, 1, 2, 2]);
  const all = await setup(8).reader.transcript(['c1', 'calls', 0, 0, 0, '', '', '', 0]);
  expect(all.turns).toHaveLength(0);
});

test('asked for by another of its names it says which, and by its own it is not fetched again', async () => {
  const own = setup(2).reader, log: string[] = [];
  const { reader } = setup(2, { getJson: async (path: string) => { log.push(path); return { conversation: { ...(await own.base('c1')) } } as any; } });
  const t = await reader.transcript(['own-c1', '', 0, 5, 0, '', '', '', 0]);
  expect([t.asked, t.id, t.turns.length]).toEqual(['own-c1', 'c1', 2]);
  const again = await reader.transcript(['c1', '', 0, 5, 0, '', '', '', 0]);
  expect([again.asked, again.id, log.length]).toEqual(['c1', 'c1', 1]);
});

test('an id that fits several is none of them: which they are, as the listing has them; nothing for any other id', async () => {
  const { reader } = setup(2, {
    getJson: async (path: string) => { throw path.includes('/c?') ? new Refusal('several', 400, { ids: ['c1', 'c0'], total: 7 }) : new Refusal('siftd answered 404', 404); },
    findConversation: async (id: string) => (id === 'c1' ? conv({ id, title: 'The migration', owner: 'ada', at: Date.UTC(2026, 10, 20, 10) }) : undefined),
  });
  await expect(reader.transcript(['c', '', 0, 5, 0, '', '', '', 0])).rejects.toMatchObject({ reason: 'several' });
  // One the page's list has not got yet goes by its id.
  expect(await reader.fits(['c', 'UTC'])).toEqual({ total: 7, list: [
    { id: 'c1', title: 'The migration', workspace: 'siftd', who: 'ada', when: longWhen(Date.UTC(2026, 10, 20, 10), 'UTC') },
    { id: 'c0', title: 'c0', workspace: '', who: '', when: '' },
  ] });
  expect(await reader.fits(['nope', 'UTC'])).toEqual({ total: 0, list: [] });
});

test('a failed base fetch throws and is not cached; a corpus miss still answers', async () => {
  const { reader, log } = setup();
  await expect(reader.transcript(['nope', '', 0, 5, 0, '', '', '', 0])).rejects.toThrow('404');
  await expect(reader.transcript(['nope', '', 0, 5, 0, '', '', '', 0])).rejects.toThrow('404');
  expect(log).toHaveLength(2);
  const t = await reader.transcript(['c9', '', 0, 5, 0, '', '', '', 0]);
  expect(t.via).toBe('unknown');
  expect(t.by).toBe('anthropic');
  expect(t.ore).toBe('ore.anthropic');
});

test('callDetail answers from remembered calls, else from the events route', async () => {
  const { reader, log } = setup();
  await reader.transcript(['c1', 'calls', 0, 2, 0, '', '', '', 0]);
  const n = log.length;
  const mem = await reader.callDetail(['K1', '', false]);
  expect(log).toHaveLength(n);
  expect(mem).toEqual({ id: 'K1', name: 'shell.execute', status: 'error', input: 'echo 1', output: 'out 1', took: '', skipped: 0, cut: 0, file: '', agent: '' });
  const ev = await reader.callDetail(['E1', '', false]);
  expect(ev).toEqual({ id: 'E1', name: 'shell.execute', status: 'success', input: 'ls', output: 'a\nb', took: '2.4 s', skipped: 0, cut: 0, file: '', agent: '' });
  await expect(reader.callDetail(['zzz', '', false])).rejects.toThrow('404');
});

test('call text helpers', () => {
  expect(took('2026-11-20T10:00:00Z', '2026-11-20T10:00:00.340Z')).toBe('340 ms');
  expect(took('2026-11-20T10:00:00Z', '2026-11-20T10:01:12Z')).toBe('1 m 12 s');
  expect(took('', '2026-11-20T10:01:12Z')).toBe('');
  expect(took('2026-11-20T10:00:00Z', '')).toBe('');
  expect(inputText('{"file_path":"a","n":1}')).toBe('file_path: a\nn: 1');
  expect(inputText('raw words')).toBe('raw words');
  // An edit reads from what was there to what is, whichever way round its log has them.
  expect(inputText('{"file_path":"a","new_string":"y","old_string":"x","replace_all":false}')).toBe('file_path: a\nold_string: x\nnew_string: y\nreplace_all: false');
  expect(inputText('{"old_string":"x","new_string":"y"}')).toBe('old_string: x\nnew_string: y');
  expect(outputText('{"content":[{"type":"text","text":"a"},{"type":"text","text":"b"}]}', undefined)).toBe('a\nb');
  expect(outputText('{"k":1}', { stdout: 'o', stderr: 'e' })).toBe('o\ne');
  expect(outputText('{"k":1}', undefined)).toBe('k: 1');
});

const noEscapes = (s: string) => { expect(s).not.toContain('\\"'); expect(s).not.toContain('\\n'); };

test('an opened call reads its command as the command itself, with real newlines', () => {
  const cases: [object | string, string][] = [
    [{ command: 'cd /w &&\nmake "all"', description: 'build' }, 'cd /w &&\nmake "all"'],
    [{ CommandLine: 'ls -la\npwd', WaitMsBeforeAsync: 500, toolSummary: 'list' }, 'ls -la\npwd'],
    [{ raw: 'const c=eval(load("cmd"));\ntext((await c("git status")).output)' }, 'const c=eval(load("cmd"));\ntext((await c("git status")).output)'],
    [{ code: 'text(await tools.bash({command:"ls"}))' }, 'text(await tools.bash({command:"ls"}))'],
    [{ command: ['bash', '-lc', 'echo "hi"'] }, 'echo "hi"'],
    [JSON.stringify({ cmd: 'ls\n-a' }), 'ls\n-a'],
  ];
  for (const [input, want] of cases) {
    const text = inputText(typeof input === 'string' ? JSON.stringify(input) : JSON.stringify(input));
    expect(text).toBe(want);
  }
  expect(inputText('*** Begin Patch\n*** Add File: a\n+x\n*** End Patch')).toBe('*** Begin Patch\n*** Add File: a\n+x\n*** End Patch');
});

test('an opened call reads any other input as key: value lines', () => {
  const text = inputText(JSON.stringify({
    file_path: '/a/b.ts', old_string: 'const "a" = 1;\nconst b = 2;', replace_all: false, limit: null,
    tags: ['p', 'q'], opts: {}, edits: [{ oldText: 'x', newText: 'y\nz' }, 'plain'], Arguments: { item_id: 7, deep: { on: true } },
  }));
  expect(text.split('\n')).toEqual([
    'file_path: /a/b.ts',
    'old_string:',
    '  const "a" = 1;',
    '  const b = 2;',
    'replace_all: false',
    'limit: null',
    'tags: p, q',
    'opts: {}',
    'edits:',
    '  - oldText: x',
    '    newText:',
    '      y',
    '      z',
    '  - plain',
    'Arguments:',
    '  item_id: 7',
    '  deep:',
    '    on: true',
  ]);
  noEscapes(text);
  expect(inputText(JSON.stringify({ questions: [{ question: 'Which?', options: ['a', 'b'] }] }))).toBe('questions:\n  - question: Which?\n    options: a, b');
});

test('an opened call unwraps what came back into its text', () => {
  const out = (v: unknown, attributes?: any) => outputText(typeof v === 'string' ? v : JSON.stringify(v), attributes);
  const codex = { output: [{ type: 'input_text', text: 'line 1\nline "2"' }, { type: 'input_image', image_url: 'data:image/png;base64,AAAA' }] };
  expect(out(codex)).toBe('line 1\nline "2"\n[image]');
  expect(out({ output: 'Exit code: 0\nWall time: 1 s' })).toBe('Exit code: 0\nWall time: 1 s');
  expect(out({ content: 'a\tb\nc' })).toBe('a\tb\nc');
  expect(out({ content: [{ type: 'text', text: 'done' }, { type: 'text', text: 'again' }] })).toBe('done\nagain');
  expect(out({ content: [{ type: 'image', source: { type: 'base64', data: 'AAAA' } }], output: 'Read image' })).toBe('Read image\n[image]');
  expect(out({ content: [{ type: 'tool_reference', tool_name: 'Monitor' }] })).toBe('Monitor');
  expect(out([{ type: 'text', text: 'one' }, { type: 'text', text: 'two' }])).toBe('one\ntwo');
  expect(out(JSON.stringify(JSON.stringify('x\ny')))).toBe('x\ny');
  expect(out({ output: JSON.stringify('quoted\ntext') })).toBe('quoted\ntext');
  expect(out({ output: JSON.stringify({ content: [{ type: 'text', text: 'deep' }] }) })).toBe('deep');
  expect(out({ output: JSON.stringify({ output: JSON.stringify({ output: 'x' }) }) })).toBe('{"output":"x"}');
  expect(out({ output: '{"rows": 2}' })).toBe('{"rows": 2}');
  expect(out({ content: '' })).toBe('');
  expect(out({ output: '' }, { stdout: 'from stdout' })).toBe('from stdout');
  expect(out({ output: null })).toBe('');
  expect(out({ exit: 1, error: 'boom\nbang' })).toBe('exit: 1\nerror:\n  boom\n  bang');
  expect(out('not json')).toBe('not json');
  for (const v of [codex, { content: [{ type: 'text', text: 'a\nb' }] }, JSON.stringify(JSON.stringify('x\ny'))]) noEscapes(out(v));
});

test('callDetail answers codex-shaped calls as text, and counts what it cut', async () => {
  const raw = 'text(await tools.exec_command({cmd:"ls"}))';
  const result = JSON.stringify({ output: [{ type: 'input_text', text: 'y'.repeat(4000) }, { type: 'input_text', text: 'z'.repeat(2500) }] });
  const { reader } = setup(8, { getJson: async () => ({ timestamp: '2026-11-20T10:00:00Z', tool_call: { tool_name: 'shell.execute', status: 'success', input: JSON.stringify({ raw }), result, attributes: { completed_at: '2026-11-20T10:00:00.340Z' } } }) as any });
  const c = await reader.callDetail(['E', '', false]);
  expect(c.input).toBe(raw);
  expect(c.output).toHaveLength(6000);
  expect(c.output.startsWith('y'.repeat(4000) + '\n')).toBe(true);
  expect(c.cut).toBe(501);
  expect(c.took).toBe('340 ms');
});

test('long output is cut and counted', async () => {
  const big = JSON.stringify({ content: 'z'.repeat(6500) });
  const { reader } = setup(8, { getJson: async () => ({ timestamp: '', tool_call: { tool_name: 't', status: 'success', input: '{}', result: big, attributes: {} } }) as any });
  const c = await reader.callDetail(['E', '', false]);
  expect(c.output).toHaveLength(6000);
  expect(c.cut).toBe(500);
  expect(c.input).toBe('');
});

test('a long output is shown around the word that was found in it, and what is left out on either side is counted', async () => {
  const lines = Array.from({ length: 2000 }, (_, i) => (i === 1500 ? 'the Sluice gate is here' : `line ${i}`)).join('\n');
  const { reader } = setup(8, { getJson: async () => ({ timestamp: '', tool_call: { tool_name: 't', status: 'success', input: '{}', result: JSON.stringify({ content: lines }), attributes: {} } }) as any });
  const c = await reader.callDetail(['E', '["sluice gate"]', false]);
  expect(c.output).toContain('the Sluice gate is here');
  expect(lines.slice(c.skipped, c.skipped + c.output.length)).toBe(c.output);
  expect([c.skipped > 0, c.skipped + c.output.length + c.cut]).toEqual([true, lines.length]);
  expect((await reader.callDetail(['E', '["absent"]', false])).skipped).toBe(0);
});

const moment = (turn: number, kind: Moment['kind'], event = `K${turn}`): Moment => ({ event, turn, kind, ordinal: turn });
/** A conversation of twenty turns, opened from a sift whose words are in the calls of turns 3 and 9; the row shows turn 9. */
const opened = (all: Promise<Sought>) => setup(20, {
  passageIn: async () => ({ ...NOTHING, moments: [moment(9, 'call')], words: ['echo'], best: 0, all: false }),
  soughtIn: () => all,
});
const EVERY: Sought = { moments: [moment(3, 'call'), moment(9, 'call')], words: ['echo'], best: 1, all: true, near: false };

test('a conversation opens at the match its row shows without waiting for the others, and does not move when they come', async () => {
  let tell = (_: Sought) => {};
  const { reader } = opened(new Promise((ok) => { tell = ok; }));
  const first = await reader.transcript(['c1', '', 0, 6, 0, 'echo', '', '', 0]);
  expect([first.matches[first.matchAt], first.matchSaid]).toEqual([{ key: 'K9 call', turn: 9, call: 'K9' }, 'match']);
  tell(EVERY);
  const { key } = await reader.sought(['c1', 'echo']);
  const then = await reader.transcript(['c1', '', 0, 6, 0, 'echo', '', key, 0]);
  expect([then.matches[then.matchAt]!.key, then.matchSaid]).toEqual(['K9 call', 'match 2 of 2']);
  expect(then.turns.length).toBe(first.turns.length);
});

test('a match in a held-back call shows that call wherever it is, and the other folds say how many they hold and which is first', async () => {
  const { reader } = opened(Promise.resolve(EVERY));
  const at = async (match: string) => {
    const t = await reader.transcript(['c1', '', 0, match === '-' ? 14 : 6, 0, 'echo', match, 'all', 0]);
    return [3, 9].filter((i) => i < t.turns.length).map((i) => t.turns[i]!.events.filter((e) => e.kind !== 'said').map((e) => [e.kind, e.callId, e.moment, e.matches, e.match]));
  };
  const shown = (turn: number) => [['call', `K${turn}`, 'now', 0, '']], held = (turn: number) => [['fold', '', '', 1, `K${turn} call`]];
  expect(await at('')).toEqual([held(3), shown(9)]);
  expect(await at('K3 call')).toEqual([shown(3)]);
  expect(await at('K9 call')).toEqual([held(3), shown(9)]);
  expect(await at('-')).toEqual([held(3), held(9)]);
});

test('the head is known from the listing before any turn is fetched', async () => {
  const { reader, log } = setup();
  expect(await reader.cover(['c1', 0])).toMatchObject({ id: 'c1', title: 'siftd', workspace: 'siftd', via: 'claude_code', viaName: 'Claude Code', model: 'claude-fable-5-2', cost: '$1.00', total: 1 });
  expect(log).toEqual([]);
});

test('a way up or down is offered only to a session the page can open: the one that sent this, the one a call sent', async () => {
  const all = [conv({ id: 'p1' }), conv({ id: 'a1', parent: 'p1', kin: 'subagent' }), conv({ id: 'a2', parent: 'gone', kin: 'subagent' }), conv({ id: 'f1', parent: 'p1', kin: 'fork' })];
  const calls = [['K0', 'a1'], ['K1', 'gone'], ['K2', undefined]].map(([id, agent]) => ({ type: 'tool_call', name: 'task.spawn', count: 1, status: 'success', input: '{}', result: '{}', tool_call_id: id, agent_id: agent }));
  const { reader } = setup(1, {
    findConversation: async (id) => all.find((c) => c.id === id),
    getJson: async () => ({ conversation: { id: 'p1', workspace: '/w/siftd', project: 'siftd', turns: [{ timestamp: '2026-11-20T10:00:00Z', prompt: 'Go.', narrative: calls }] } }) as any,
  });
  expect(await Promise.all(all.map(async (c) => (await reader.cover([c.id, 0])).parent))).toEqual(['', 'p1', '', '']);
  await reader.transcript(['p1', 'calls', 0, 1, 0, '', '', '', 0]);
  expect(await Promise.all(['K0', 'K1', 'K2'].map(async (id) => (await reader.callDetail([id, ''])).agent))).toEqual(['a1', '', '']);
});

test('tag applies, removes and updates the caches', async () => {
  const { reader, written, posts } = setup();
  await reader.transcript(['c1', '', 0, 2, 0, '', '', '', 0]);
  expect(await reader.tag(['c1', ' keep ', 'apply'])).toEqual({ ok: true, error: '' });
  expect(posts[0]).toEqual(['/api/v1/tag', { action: 'apply', tags: ['keep'], entity_type: 'conversation', entity_id: 'c1' }]);
  expect(written[0]).toEqual(['c1', 'keep', true]);
  expect((await reader.transcript(['c1', '', 0, 2, 0, '', '', '', 0])).tags.map((t) => t.name)).toEqual(['review', 'keep']);
  expect(await reader.tag(['c1', 'review', 'remove'])).toEqual({ ok: true, error: '' });
  expect(posts[1]).toEqual(['/api/v1/tag', { action: 'remove', tags: ['review'], entity_type: 'conversation', entity_id: 'c1' }]);
  expect(written[1]).toEqual(['c1', 'review', false]);
  expect((await reader.transcript(['c1', '', 0, 2, 0, '', '', '', 0])).tags.map((t) => t.name)).toEqual(['keep']);
});

test('a tag of its project comes off this conversation, and is the project\'s again when it is put back', async () => {
  const conversation = { id: 'c1', workspace: '/w/siftd', project: 'siftd', project_by: 'repository', tags: ['client', 'mine'], project_tags: ['client'], turns: [] };
  const { reader, written } = setup(1, { getJson: async () => ({ conversation: { ...conversation } }) as any, postJson: async () => ({ results: [{ status: 'removed' }] }) as any });
  const worn = async () => (await reader.transcript(['c1', '', 0, 1, 0, '', '', '', 0])).tags.map((t) => [t.name, t.given, t.lead]);
  expect(await worn()).toEqual([['mine', false, ''], ['client', true, 'from siftd']]);
  await reader.tag(['c1', 'client', 'remove']);
  expect(await worn()).toEqual([['mine', false, '']]);
  await reader.tag(['c1', 'client', 'apply']);
  expect([await worn(), written]).toEqual([[['mine', false, ''], ['client', true, 'from siftd']], [['c1', 'client', false], ['c1', 'client', true]]]);
});

test('the calls of one that was asked for by another name are kept by its own, and go with it', async () => {
  const log: string[] = [];
  const { reader } = setup(1, { getJson: async (path: string) => { log.push(path.replace(/\?.*anchor.*/, ' calls').replace(/\?.*/, '')); return { conversation: { id: 'c1', project: 'siftd', tags: [], turns: path.includes('anchor') ? rich(1, 0) : plain(1) } } as any; } });
  const calls = async (id: string) => (await reader.transcript([id, 'calls', 0, 1, 0, '', '', '', 0])).turns.length;
  await calls('c'); await calls('c1');
  expect(log).toEqual(['/api/v1/conversations/c', '/api/v1/conversations/c1 calls']);
  reader.drop(['c1']); await calls('c');
  expect(log.slice(2)).toEqual(['/api/v1/conversations/c', '/api/v1/conversations/c1 calls']);
});

test('calls that come after their conversation was erased, or after its log grew, are laid for whoever waits and not kept', async () => {
  for (const does of ['drop', 'forget'] as const) {
    const gate = Promise.withResolvers<void>(), asked = Promise.withResolvers<void>(), log: string[] = [];
    const { reader } = setup(1, { getJson: async (path: string) => {
      log.push(path.replace(/\?.*/, ''));
      if (path.includes('/events/')) return { tool_call: { tool_name: 'now', status: 'success' } } as any;
      if (path.includes('anchor')) { asked.resolve(); await gate.promise; }
      return { conversation: { id: 'c1', project: 'siftd', tags: [], turns: path.includes('anchor') ? rich(1, 0) : plain(1) } } as any;
    } });
    const laid = reader.transcript(['c1', 'calls', 0, 1, 0, '', '', '', 0]); await asked.promise;
    if (does === 'drop') reader.drop(['c1']); else { reader.forget('c1'); await Bun.sleep(0); }
    gate.resolve();
    const call = (rich(1, 0)[0] as any).narrative.find((b: any) => b.type === 'tool_call').tool_call_id;
    expect((await laid).turns.length).toBe(1);
    expect([does, (await reader.callDetail([call, ''])).name, log.at(-1)]).toEqual([does, 'now', `/api/v1/events/${call}`]);
  }
});

test('a conversation asked for by another of its names is known by its own once it comes, unless it was forgotten on its way', async () => {
  const gates: PromiseWithResolvers<void>[] = [], asked: string[] = [];
  const { reader } = setup(1, { getJson: async (path: string) => {
    const n = asked.push(path.match(/conversations\/(\w+)/)![1]!), gate = Promise.withResolvers<void>(); gates.push(gate); await gate.promise;
    return { conversation: { id: 'c1', project: `as of ask ${n}`, tags: [], turns: [] } } as any;
  } });
  const project = async (id: string) => (await reader.base(id)).project;
  const first = project('c'); gates[0]!.resolve();
  expect([await first, await project('c1'), asked]).toEqual(['as of ask 1', 'as of ask 1', ['c']]);
  // Something was said of its project, while it was on its way: what comes of the first ask is nobody's.
  const forgotten = setup(1, { getJson: async (path: string) => {
    const n = asked.push(path.match(/conversations\/(\w+)/)![1]!) - 1, gate = Promise.withResolvers<void>(); gates.push(gate); await gate.promise;
    return { conversation: { id: 'c1', project: `as of ask ${n}`, tags: [], turns: [] } } as any;
  } }).reader;
  const old = forgotten.base('c'), anew = forgotten.renew('c');
  gates[1]!.resolve(); await old; gates[2]!.resolve(); await anew;
  expect([(await forgotten.base('c')).project, (await forgotten.base('c1')).project]).toEqual(['as of ask 2', 'as of ask 2']);
});

test('tag refusals are replies, never throws; empty names are not asked', async () => {
  const { reader, posts } = setup(8, { postJson: async () => { throw new Error('no matching entities found'); } });
  expect(await reader.tag(['c1', '   ', 'apply'])).toEqual({ ok: false, error: 'A tag needs a name.' });
  expect(posts).toHaveLength(0);
  expect(await reader.tag(['zz', 'x', 'apply'])).toEqual({ ok: false, error: 'no matching entities found' });
  const miss = setup(8, { postJson: async () => ({ results: [{ tag: 'x', status: 'not_found', count: 0 }] }) as any });
  expect((await miss.reader.tag(['c1', 'x', 'remove'])).ok).toBe(false);
});

test('a 403 on tagging says the sign-in may not tag, or where nobody signs in what siftd said, and changes no label', async () => {
  const { reader } = setup(8, { postJson: async () => { throw new Refusal('Insufficient scope for write operation', 403); } });
  const before = (await reader.transcript(['c1', '', 0, 6, 0, '', '', '', 0])).tags;
  expect(await reader.tag(['c1', 'keep', 'apply'])).toEqual({ ok: false, error: 'siftd refused it: Insufficient scope for write operation' });
  useAuth({ token: () => 't' } as PageAuth);
  try { expect(await reader.tag(['c1', 'keep', 'apply'])).toEqual({ ok: false, error: 'This sign-in does not permit tagging.' }); } finally { useAuth(undefined); }
  expect((await reader.transcript(['c1', '', 0, 6, 0, '', '', '', 0])).tags).toEqual(before);
});
