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
        if (!q.get('anchor')) return { conversation: { ...head, turns: plain(total) } };
        const at = Number(q.get('anchor_value')), end = Number(q.get('window_end'));
        return { conversation: { ...head, turns: rich(end + 1, at) } };
      }
      if (path === '/api/v1/events/E1') return { timestamp: '2026-11-20T10:00:00Z', tool_call: { tool_name: 'shell.execute', status: 'success', input: '{"command":"ls"}', result: '{"x":1}', attributes: { completed_at: '2026-11-20T10:00:02.400Z', stdout: 'a\nb' } } };
      throw new Error('siftd answered 404 for ' + path);
    },
    async postJson(path: string, body: unknown) {
      posts.push([path, body]);
      return { action: 'apply', results: [{ tag: 'x', status: 'applied', count: 1 }] } as any;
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
  expect(log).toEqual(['/api/v1/conversations/c1?include_thinking=true']);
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
    '/api/v1/conversations/c1?include_thinking=true',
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
  const full = await reader.transcript(['c1', 'calls', 3, 0, 0]);
  expect(full.turns).toHaveLength(3);
  expect(t.total).toBe(8);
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
  expect(inputText('{"file_path":"a","n":1}')).toBe('{\n  "file_path": "a",\n  "n": 1\n}');
  expect(inputText('raw words')).toBe('raw words');
  expect(inputText(JSON.stringify({ command: 'x'.repeat(5000) }))).toHaveLength(4000);
  expect(outputText('{"content":[{"type":"text","text":"a"},{"type":"text","text":"b"}]}', undefined)).toBe('a\nb');
  expect(outputText('{"k":1}', { stdout: 'o', stderr: 'e' })).toBe('o\ne');
  expect(outputText('{"k":1}', undefined)).toBe('{"k":1}');
});

test('long output is cut and counted', async () => {
  const big = JSON.stringify({ content: 'z'.repeat(6500) });
  const { reader } = setup(8, { getJson: async () => ({ timestamp: '', tool_call: { tool_name: 't', status: 'success', input: '{}', result: big, attributes: {} } }) as any });
  const c = await reader.callDetail(['E']);
  expect(c.output).toHaveLength(6000);
  expect(c.cut).toBe(500);
});

test('tag applies, removes and updates the caches', async () => {
  const { reader, written, posts } = setup();
  await reader.transcript(['c1', '', 2, 0, 0]);
  expect(await reader.tag(['c1', ' keep ', 'apply'])).toEqual({ ok: true, error: '' });
  expect(posts[0]).toEqual(['/api/v1/tag', { action: 'apply', tags: ['keep'], entity_type: 'conversation', entity_id: 'c1' }]);
  expect(written[0]).toEqual(['c1', ['review', 'keep']]);
  expect((await reader.transcript(['c1', '', 2, 0, 0])).tags).toEqual(['review', 'keep']);
  await reader.tag(['c1', 'review', 'remove']);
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
