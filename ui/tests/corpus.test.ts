import { afterEach, beforeEach, describe as group, expect, test } from 'bun:test';
import { agentParents, configure, kinOf, loadCorpus, nearTo, seedCorpus, sifted, toConversation } from '../lib/corpus';

const at = (iso: string) => Date.parse(iso);
const NOW = at('2026-11-28T12:00:00Z');

// One sub-agent (c1) of one parent (p1), an unpriced fork (f1) of p1, a root with nothing (r1).
const raw = [
  { id: 'p1', workspace: '/w/siftd', model: 'claude-opus-5-5', harness: 'claude_code', started_at: '2026-11-20T10:00:00Z', prompts: 2, tokens: 1000, cost: 1, tags: [], branch: 'main', error_count: 1, tool_calls: { 'file.edit': 2 }, tool_errors: { 'file.edit': 1 }, tool_tags: { 'shell:vcs': 1, 'invalid': '2' } },
  { id: 'c1', workspace: '/w/siftd', model: 'claude-opus-5-5', harness: 'claude_code', started_at: '2026-11-20T10:05:00Z', ended_at: '2026-11-20T10:09:00Z', prompts: 1, tokens: 500, cost: 0.5, tags: [], parent_id: 'p1', agent_type: 'Explore', agent_description: 'Survey the adapters', links: [{ kind: 'subagent', parent_id: 'p1' }] },
  { id: 'f1', workspace: '/w/siftd', model: 'gpt-6', harness: 'codex_cli', started_at: '2026-11-21T10:00:00Z', prompts: 1, tokens: 100, cost: null, tags: [], parent_id: 'p1', links: [{ kind: 'fork', parent_id: 'p1' }] },
  { id: 'r1', workspace: '/w/portal', model: 'gpt-6', harness: 'codex_cli', started_at: '2026-11-22T10:00:00Z', prompts: 1, tokens: 50, cost: 0.1, tags: [] },
];

const realFetch = globalThis.fetch;
let asked: string[] = [];
let mode = 'hybrid';
let searchFails = false;
function stubFetch() {
  asked = [];
  globalThis.fetch = (async (input: Request | string) => {
    const request = typeof input === 'string' ? new Request(input) : input;
    const url = new URL(request.url);
    if (request.method !== 'GET' || url.origin !== 'http://siftd.test') throw new Error('Unexpected corpus request: ' + request.method + ' ' + url.href);
    asked.push(url.pathname + url.search);
    if (url.pathname === '/api/v1/conversations') return Response.json({ conversations: raw });
    if (url.pathname === '/api/v1/search') {
      if (searchFails) return Response.json({ error: 'boom' }, { status: 500 });
      return Response.json({ mode, view: 'conversations', results: [
        { conversation_id: 'r1', max_score: 0.71 }, { conversation_id: 'c1', max_score: 0.4321 }, { conversation_id: 'r1', max_score: 0.1 },
      ] });
    }
    throw new Error('Unexpected corpus route: ' + url.href);
  }) as typeof fetch;
}
const searches = () => asked.filter((a) => a.startsWith('/api/v1/search'));

beforeEach(() => { configure('http://siftd.test'); mode = 'hybrid'; searchFails = false; stubFetch(); seedCorpus(raw.map(toConversation)); });
afterEach(() => { globalThis.fetch = realFetch; seedCorpus(null); });

group('what lineage, timing and economy add to a conversation', () => {
  test('lineage: parent, kin, agent type and task', () => {
    const [p, c, f, r] = raw.map(toConversation);
    expect(p).toMatchObject({ parent: '', kin: '', agent: '', agentNote: '' });
    expect(c).toMatchObject({ parent: 'p1', kin: 'subagent', agent: 'Explore', agentNote: 'Survey the adapters' });
    expect(f).toMatchObject({ parent: 'p1', kin: 'fork' });
    expect(r).toMatchObject({ parent: '', kin: '' });
    for (const link of ['resume', 'branch']) expect(toConversation({ id: 'x', links: [{ kind: link, parent_id: 'p' }] }).kin).toBe('fork');
    // A forked sub-agent (both links) is a sub-agent.
    expect(toConversation({ id: 'x', links: [{ kind: 'subagent', parent_id: 'p' }, { kind: 'fork', parent_id: 'p' }] }).kin).toBe('subagent');
  });

  test('timing and tools: ended, branch, errors and the three counts', () => {
    const [p, c] = raw.map(toConversation);
    expect(c!.ended).toBe(at('2026-11-20T10:09:00Z'));
    expect(p).toMatchObject({ branch: 'main', errors: 1, tools: { 'file.edit': 2 }, toolErrors: { 'file.edit': 1 }, toolTags: { 'shell:vcs': 1 } });
    // Without ended_at a conversation ends when it began.
    expect(p!.ended).toBe(p!.at);
  });

  test('a server that sends none of it: every default', () => {
    expect(toConversation({ id: 'old', model: 'claude', started_at: '2026-11-20T10:00:00Z' })).toMatchObject({
      parent: '', kin: '', agent: '', agentNote: '', ended: at('2026-11-20T10:00:00Z'), branch: '', errors: 0, tools: {}, toolErrors: {}, toolTags: {}, usage: null,
    });
    expect(toConversation({ id: 'bad', tool_calls: [1], tool_errors: 'x', error_count: 'x', links: 'x' })).toMatchObject({ errors: 0, tools: {}, toolErrors: {}, kin: '' });
  });

  test('economy becomes a Usage: tiers, the rest of the writes, reasoning, dollars', () => {
    const usage = toConversation({
      id: 'e', cost: 2.5, input_tokens: 1000, cache_read_tokens: 800, cache_creation_tokens: 150, cache_creation_5m_tokens: 100, cache_creation_1h_tokens: 20,
      output_tokens: 50, reasoning_tokens: null, cost_uncached_input: 0.1, cost_cache_read: 0.4, cost_cache_write: 0.5, cost_output: 1.5, cache_dividend: 9,
    }).usage;
    expect(usage).toEqual({
      input: 1000, cacheRead: 800, cacheWrite5m: 100, cacheWrite1h: 20, cacheWriteOther: 30, output: 50, reasoning: 0,
      cost: 2.5, costUncached: 0.1, costCacheRead: 0.4, costCacheWrite: 0.5, costOutput: 1.5, dividend: 9,
    });
    // No tiers: every write is untiered. Reasoning present. Unpriced: dollars null, never 0.
    expect(toConversation({
      id: 'u', cost: null, input_tokens: 10, cache_read_tokens: 0, cache_creation_tokens: 7, cache_creation_5m_tokens: null, cache_creation_1h_tokens: null,
      output_tokens: 4, reasoning_tokens: 3, cost_uncached_input: null, cost_cache_read: null, cost_cache_write: null, cost_output: null, cache_dividend: null,
    }).usage).toEqual({
      input: 10, cacheRead: 0, cacheWrite5m: 0, cacheWrite1h: 0, cacheWriteOther: 7, output: 4, reasoning: 3,
      cost: null, costUncached: null, costCacheRead: null, costCacheWrite: null, costOutput: null, dividend: null,
    });
  });

  test('the one corpus request asks for all five', async () => {
    seedCorpus(null);
    await loadCorpus();
    expect(asked).toEqual(['/api/v1/conversations?n=1000000&visible=opening,harness,lineage,timing,economy&omit=token_coverage']);
  });
});

group('kinOf and agentParents', () => {
  test('each parent\'s children, by parent, in corpus order', async () => {
    const all = await loadCorpus();
    const kin = kinOf(all);
    expect(kin.get('p1')).toEqual(['f1', 'c1']);
    expect(kin.has('c1')).toBe(false);
    expect(Array.from(kin)).toEqual([['p1', ['f1', 'c1']]]);
    expect(Array.from(kinOf([all.find((c) => c.id === 'c1')!]))).toEqual([['p1', ['c1']]]);
    expect(Array.from(kinOf(all))).toEqual([['p1', ['f1', 'c1']]]);
  });

  test('only a sub-agent makes its parent a parent of agents', async () => {
    expect([...agentParents(await loadCorpus())]).toEqual(['p1']);
    seedCorpus([toConversation(raw[0]!), toConversation(raw[2]!)]);
    expect([...agentParents(await loadCorpus())]).toEqual([]);
  });
});

group('the mesh of meaning asks the server once, when it is committed', () => {
  test('a draft asks nothing and passes everything; Return asks, mode=auto, and keeps the server\'s order and scores', async () => {
    const draft = await sifted('', '~migration plan', NOW, 0);
    expect(searches()).toEqual([]);
    expect(draft.kept).toHaveLength(4);
    expect(draft.near).toEqual([null]);

    const stood = await sifted('~migration plan', '', NOW, 0);
    expect(searches()).toEqual(['/api/v1/search?q=migration%20plan&mode=auto&view=conversations&n=200']);
    expect(stood.kept.map((c) => c.id).sort()).toEqual(['c1', 'r1']);
    expect(stood.held).toEqual([2]);
    const near = stood.near[0]!;
    expect(near.ids).toEqual(['r1', 'c1']);
    expect(near.scores.get('r1')).toBe(0.71);
    expect(near.words).toBe(false);

    // Kept for the session by its text: the same mesh, another stack, asks nothing more.
    await sifted('~migration plan|ws:siftd', '', NOW, 0);
    await sifted('ws:siftd|~migration plan', 'x', NOW, 0);
    expect(searches()).toHaveLength(1);
  });

  test('a committed mesh and a draft of another: one search, the draft none', async () => {
    const s = await sifted('~a b', '~c d', NOW, 0);
    expect(searches()).toHaveLength(1);
    expect(s.near[1]).toBeNull();
    expect(s.kept.map((c) => c.id).sort()).toEqual(['c1', 'r1']);
  });

  test('a server that fell back to word search says so', async () => {
    mode = 'fts';
    expect((await sifted('~migration', '', NOW, 0)).near[0]!.words).toBe(true);
  });

  test('turned over, it holds what the server returned', async () => {
    expect((await sifted('-~migration', '', NOW, 0)).kept.map((c) => c.id).sort()).toEqual(['f1', 'p1']);
  });

  test('a failed search passes everything and says so; it is not kept', async () => {
    searchFails = true;
    const s = await sifted('~migration', '', NOW, 0);
    expect(s.failed).toEqual([true]);
    expect(s.kept).toHaveLength(4);
    searchFails = false;
    expect((await sifted('~migration', '', NOW, 0)).kept).toHaveLength(2);
  });

  test('text with nothing to read in it asks nothing', async () => {
    expect((await nearTo('((( ')).ids).toEqual([]);
    expect(searches()).toEqual([]);
  });

  test('has:agents is answered from the corpus', async () => {
    expect((await sifted('has:agents', '', NOW, 0)).kept.map((c) => c.id)).toEqual(['p1']);
    expect((await sifted('is:subagent', '', NOW, 0)).kept.map((c) => c.id)).toEqual(['c1']);
    expect((await sifted('is:root', '', NOW, 0)).kept.map((c) => c.id)).toEqual(['r1', 'p1']);
    expect((await sifted('has:error', '', NOW, 0)).kept.map((c) => c.id)).toEqual(['p1']);
  });
});
