import { expect, test } from 'bun:test';
import { makeReader, took, inputText, outputText, type Deps } from '../lib/reader';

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
  const written: [string, string[]][] = [];
  const posts: unknown[] = [];
  const deps: Deps = {
    async getJson(path: string) {
      log.push(path);
      const m = path.match(/^\/api\/v1\/conversations\/(\w+)\?(.*)$/);
      if (m) {
        if (m[1] === 'nope') throw new Error('siftd answered 404 for ' + path);
        const q = new URLSearchParams(m[2]);
        const head = { id: m[1], workspace: '/w/siftd', model: 'claude-fable-5-2', started_at: '2026-11-20T10:00:00Z', tags: ['review'], total_tokens: 1000, cost: 1 };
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
      return id === 'c1' ? { id, workspace: 'siftd', name: '', model: 'claude-fable-5-2', vendor: 'anthropic', harness: 'claude_code', opening: '', ore: 'ore.clay', at: 0, turns: 1, tokens: 1, cost: 1, tags: ['review'] } : undefined;
    },
    setTags: (id, tags) => { written.push([id, tags]); },
    oreOf: (v) => `ore.${v}`,
    ...over,
  };
  return { reader: makeReader(deps), log, written, posts };
}

test('without call layers the plain narrative is fetched once per conversation', async () => {
  const { reader, log } = setup();
  const a = await reader.transcript(['c1', '', 8, 0, 0]);
  await reader.transcript(['c1', 'thought', 8, 0, 0]);
  expect(log).toEqual(['/api/v1/conversations/c1?include_thinking=true&visible=metrics']);
  expect(a.via).toBe('claude_code');
  expect(a.viaName).toBe('Claude Code');
  expect(a.by).toBe('anthropic');
  expect(a.ore).toBe('ore.clay');
  expect(a.turns).toHaveLength(8);
});

test('a call layer fetches rich blocks of six turns that cover what is shown, once each', async () => {
  const { reader, log } = setup(8);
  const t = await reader.transcript(['c1', 'calls', 2, 0, 0]);
  expect(log).toEqual([
    '/api/v1/conversations/c1?include_thinking=true&visible=metrics',
    '/api/v1/conversations/c1?include_thinking=true&include_tool_content=true&anchor=at_turn&anchor_value=0&window_start=0&window_end=5',
  ]);
  expect(t.turns).toHaveLength(2);
  expect(t.turns[0]!.events[0]).toMatchObject({ kind: 'call', name: 'shell.execute', body: 'echo 0', count: 1, callId: 'K0' });
  expect(t.turns[1]!.events[0]).toMatchObject({ failed: 1 });
  await reader.transcript(['c1', 'ran', 7, 0, 0]);
  expect(log).toHaveLength(3);
  expect(log[2]).toContain('anchor_value=6&window_start=0&window_end=1'); // clamped to the last turn
  await reader.transcript(['c1', 'failed', 8, 0, 0]);
  expect(log).toHaveLength(3);
});

test('turns outside the fetched blocks keep the plain narrative', async () => {
  const { reader } = setup(8);
  const t = await reader.transcript(['c1', 'calls', 3, 0, 0]);
  expect(t.turns.map((turn) => turn.prompt)).toEqual(['Prompt 0', 'Prompt 1', 'Prompt 2']);
  expect(t.total).toBe(8);
  expect(t.beds.map((bed) => bed.calls)).toEqual([1, 1, 1, 1, 1, 1, 2, 2]);
  const all = await setup(8).reader.transcript(['c1', 'calls', 0, 0, 0]);
  expect(all.turns).toHaveLength(0);
});

test('a failed base fetch throws and is not cached; a corpus miss still answers', async () => {
  const { reader, log } = setup();
  await expect(reader.transcript(['nope', '', 5, 0, 0])).rejects.toThrow('404');
  await expect(reader.transcript(['nope', '', 5, 0, 0])).rejects.toThrow('404');
  expect(log).toHaveLength(2);
  const t = await reader.transcript(['c9', '', 5, 0, 0]);
  expect(t.via).toBe('unknown');
  expect(t.by).toBe('anthropic');
  expect(t.ore).toBe('ore.anthropic');
});

test('callDetail answers from remembered calls, else from the events route', async () => {
  const { reader, log } = setup();
  await reader.transcript(['c1', 'calls', 2, 0, 0]);
  const n = log.length;
  const mem = await reader.callDetail(['K1']);
  expect(log).toHaveLength(n);
  expect(mem).toEqual({ id: 'K1', name: 'shell.execute', status: 'error', input: 'echo 1', output: 'out 1', took: '', cut: 0 });
  const ev = await reader.callDetail(['E1']);
  expect(ev).toEqual({ id: 'E1', name: 'shell.execute', status: 'success', input: 'ls', output: 'a\nb', took: '2.4 s', cut: 0 });
  await expect(reader.callDetail(['zzz'])).rejects.toThrow('404');
});

test('call text helpers', () => {
  expect(took('2026-11-20T10:00:00Z', '2026-11-20T10:00:00.340Z')).toBe('340 ms');
  expect(took('2026-11-20T10:00:00Z', '2026-11-20T10:01:12Z')).toBe('1 m 12 s');
  expect(took('', '2026-11-20T10:01:12Z')).toBe('');
  expect(took('2026-11-20T10:00:00Z', '')).toBe('');
  expect(inputText('{"file_path":"a","n":1}')).toBe('file_path: a\nn: 1');
  expect(inputText('raw words')).toBe('raw words');
  expect(inputText(JSON.stringify({ command: 'x'.repeat(5000) }))).toHaveLength(4000);
  expect(outputText('{"content":[{"type":"text","text":"a"},{"type":"text","text":"b"}]}', undefined)).toBe('a\nb');
  expect(outputText('{"k":1}', { stdout: 'o', stderr: 'e' })).toBe('o\ne');
  expect(outputText('{"k":1}', undefined)).toBe('k: 1');
});

// Synthetic payloads in each harness's shape. None may come back as JSON text.
const noEscapes = (s: string) => { expect(s).not.toContain('\\"'); expect(s).not.toContain('\\n'); };

test('an opened call reads its command as the command itself, with real newlines', () => {
  const cases: [object | string, string][] = [
    [{ command: 'cd /w &&\nmake "all"', description: 'build' }, 'cd /w &&\nmake "all"'], // claude, pi
    [{ CommandLine: 'ls -la\npwd', WaitMsBeforeAsync: 500, toolSummary: 'list' }, 'ls -la\npwd'], // antigravity
    [{ raw: 'const c=eval(load("cmd"));\ntext((await c("git status")).output)' }, 'const c=eval(load("cmd"));\ntext((await c("git status")).output)'], // codex
    [{ code: 'text(await tools.bash({command:"ls"}))' }, 'text(await tools.bash({command:"ls"}))'], // pi code mode
    [{ command: ['bash', '-lc', 'echo "hi"'] }, 'echo "hi"'], // an argv
    [JSON.stringify({ cmd: 'ls\n-a' }), 'ls\n-a'], // a JSON string inside the string, opened once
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
  expect(out({ output: 'Exit code: 0\nWall time: 1 s' })).toBe('Exit code: 0\nWall time: 1 s'); // antigravity, pi, codex agents
  expect(out({ content: 'a\tb\nc' })).toBe('a\tb\nc'); // claude
  expect(out({ content: [{ type: 'text', text: 'done' }, { type: 'text', text: 'again' }] })).toBe('done\nagain');
  expect(out({ content: [{ type: 'image', source: { type: 'base64', data: 'AAAA' } }], output: 'Read image' })).toBe('Read image\n[image]'); // pi image
  expect(out({ content: [{ type: 'tool_reference', tool_name: 'Monitor' }] })).toBe('Monitor');
  expect(out([{ type: 'text', text: 'one' }, { type: 'text', text: 'two' }])).toBe('one\ntwo'); // a bare list of parts
  // a JSON string inside the string, unwrapped once (and only once)
  expect(out(JSON.stringify(JSON.stringify('x\ny')))).toBe('x\ny');
  expect(out({ output: JSON.stringify('quoted\ntext') })).toBe('quoted\ntext');
  expect(out({ output: JSON.stringify({ content: [{ type: 'text', text: 'deep' }] }) })).toBe('deep');
  expect(out({ output: JSON.stringify({ output: JSON.stringify({ output: 'x' }) }) })).toBe('{"output":"x"}');
  // what a command printed as JSON is kept as it printed it
  expect(out({ output: '{"rows": 2}' })).toBe('{"rows": 2}');
  // empty wrappers say nothing; the streams answer when the wrapper is empty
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
  const c = await reader.callDetail(['E']);
  expect(c.input).toBe(raw);
  expect(c.output).toHaveLength(6000);
  expect(c.output.startsWith('y'.repeat(4000) + '\n')).toBe(true);
  expect(c.cut).toBe(501); // 4000 + newline + 2500, less 6000
  expect(c.took).toBe('340 ms');
});

test('long output is cut and counted', async () => {
  const big = JSON.stringify({ content: 'z'.repeat(6500) });
  const { reader } = setup(8, { getJson: async () => ({ timestamp: '', tool_call: { tool_name: 't', status: 'success', input: '{}', result: big, attributes: {} } }) as any });
  const c = await reader.callDetail(['E']);
  expect(c.output).toHaveLength(6000);
  expect(c.cut).toBe(500);
  expect(c.input).toBe('');
});

test('tag applies, removes and updates the caches', async () => {
  const { reader, written, posts } = setup();
  await reader.transcript(['c1', '', 2, 0, 0]);
  expect(await reader.tag(['c1', ' keep ', 'apply'])).toEqual({ ok: true, error: '' });
  expect(posts[0]).toEqual(['/api/v1/tag', { action: 'apply', tags: ['keep'], entity_type: 'conversation', entity_id: 'c1' }]);
  expect(written[0]).toEqual(['c1', ['review', 'keep']]);
  expect((await reader.transcript(['c1', '', 2, 0, 0])).tags).toEqual(['review', 'keep']);
  expect(await reader.tag(['c1', 'review', 'remove'])).toEqual({ ok: true, error: '' });
  expect(posts[1]).toEqual(['/api/v1/tag', { action: 'remove', tags: ['review'], entity_type: 'conversation', entity_id: 'c1' }]);
  expect(written[1]).toEqual(['c1', ['keep']]);
  expect((await reader.transcript(['c1', '', 2, 0, 0])).tags).toEqual(['keep']);
});

test('tag refusals are replies, never throws; empty names are not asked', async () => {
  const { reader, posts } = setup(8, { postJson: async () => { throw new Error('no matching entities found'); } });
  expect(await reader.tag(['c1', '   ', 'apply'])).toEqual({ ok: false, error: 'A label needs a name.' });
  expect(posts).toHaveLength(0);
  expect(await reader.tag(['zz', 'x', 'apply'])).toEqual({ ok: false, error: 'no matching entities found' });
  const miss = setup(8, { postJson: async () => ({ results: [{ tag: 'x', status: 'not_found', count: 0 }] }) as any });
  expect((await miss.reader.tag(['c1', 'x', 'remove'])).ok).toBe(false);
});
