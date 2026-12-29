import { afterEach, beforeEach, describe as group, expect, test } from 'bun:test';
import { agentParents, agentsSent, corpusNow, loadCorpus, pourNews, seedCorpus, setAside, sifted, takeEdition, toConversation } from '../lib/corpus';
import { configure } from '../lib/http';
import { nearTo } from '../lib/search';
import { answered, sift } from '../lib/sift';
import { targetsFor } from '../lib/field/store';
import { lane, running } from '../lib/live';
import { allRows } from '../lib/list';
import { encodeRows } from '../tools/columns';
import { conv } from './fixtures';

const at = (iso: string) => Date.parse(iso);
const NOW = at('2026-11-28T12:00:00Z');

const raw = [
  { id: 'p1', workspace: '/w/siftd', project: 'siftd', model: 'claude-opus-5-5', harness: 'claude_code', started_at: '2026-11-20T10:00:00Z', prompts: 2, tokens: 1000, cost: 1, tags: [], branch: 'main', error_count: 1, tool_calls: { 'file.edit': 2 }, tool_errors: { 'file.edit': 1 }, tool_tags: { 'shell:vcs': 1, 'invalid': '2' } },
  { id: 'c1', workspace: '/w/siftd', project: 'siftd', model: 'claude-opus-5-5', harness: 'claude_code', started_at: '2026-11-20T10:05:00Z', ended_at: '2026-11-20T10:09:00Z', prompts: 1, tokens: 500, cost: 0.5, tags: [], parent_id: 'p1', agent_type: 'Explore', agent_description: 'Survey the adapters', links: [{ kind: 'subagent', parent_id: 'p1' }] },
  { id: 'f1', workspace: '/w/siftd', project: 'siftd', model: 'gpt-6', harness: 'codex_cli', started_at: '2026-11-21T10:00:00Z', prompts: 1, tokens: 100, cost: null, tags: [], parent_id: 'p1', links: [{ kind: 'fork', parent_id: 'p1' }] },
  { id: 'r1', workspace: '/w/portal', project: 'portal', model: 'gpt-6', harness: 'codex_cli', started_at: '2026-11-22T10:00:00Z', prompts: 1, tokens: 50, cost: 0.1, tags: [] },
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
    expect(toConversation({ id: 'x', links: [{ kind: 'subagent', parent_id: 'p' }, { kind: 'fork', parent_id: 'p' }] }).kin).toBe('subagent');
  });

  test('timing and tools: ended, branch, errors and the three counts', () => {
    const [p, c] = raw.map(toConversation);
    expect(c!.ended).toBe(at('2026-11-20T10:09:00Z'));
    expect(p).toMatchObject({ branch: 'main', errors: 1, tools: { 'file.edit': 2 }, toolErrors: { 'file.edit': 1 }, toolTags: { 'shell:vcs': 1 } });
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
    expect(toConversation({
      id: 'u', cost: null, input_tokens: 10, cache_read_tokens: 0, cache_creation_tokens: 7, cache_creation_5m_tokens: null, cache_creation_1h_tokens: null,
      output_tokens: 4, reasoning_tokens: 3, cost_uncached_input: null, cost_cache_read: null, cost_cache_write: null, cost_output: null, cache_dividend: null,
    }).usage).toEqual({
      input: 10, cacheRead: 0, cacheWrite5m: 0, cacheWrite1h: 0, cacheWriteOther: 7, output: 4, reasoning: 3,
      cost: null, costUncached: null, costCacheRead: null, costCacheWrite: null, costOutput: null, dividend: null,
    });
  });

});

/** siftd, answering the list from `rows` by name, and a word search from their titles once let go. */
function siftd(rows: { id: string; title: string }[]) {
  const said = { rows, status: 200, sends: '', kind: '', bodies: 0, cache: [] as string[], fail: false, hold: null as Promise<void> | null };
  globalThis.fetch = (async (request: Request) => {
    const { pathname, searchParams: q } = new URL(request.url);
    if (pathname !== '/api/v1/conversations' || q.has('search') || q.has('file')) await said.hold;
    if (pathname === '/api/v1/live') return Response.json({ live: true, sessions: [{ id: said.rows[0]!.id, state: 'working', since: '' }] });
    if (pathname === '/api/v1/atlas') return Response.json({ status: 'missing' });
    if (pathname === '/api/v1/search') return Response.json({ results: q.has('view') && q.get('view') !== 'conversations' ? [] : said.rows.map((r) => ({ conversation_id: r.id, score: 1 })) });
    if (q.has('file') || q.has('files_recorded')) return Response.json({ conversations: said.rows.slice(0, 1).map((r) => ({ id: r.id, touched: { r: 1, files: 1, path: '/w/siftd/a.ts' } })) });
    if (q.has('search')) {
      const word = /"([^"]+)"/.exec(q.get('search')!)![1]!;
      return said.fail ? Response.json({ error: 'busy' }, { status: 503 }) : Response.json({ conversations: said.rows.filter((r) => r.title.includes(word)) });
    }
    said.cache.push(request.cache);
    if (said.sends !== '') return new Response(said.sends);
    const body = new ReadableStream({ pull(to) { said.bodies++; to.enqueue(Buffer.from(encodeRows(said.rows.map(full)))); to.close(); } }, { highWaterMark: 0 });
    return new Response(said.status === 200 ? body : JSON.stringify(said.kind === '' ? {} : { kind: said.kind }), { status: said.status, headers: { etag: `"${said.rows.map((r) => r.id)}"` } });
  }) as unknown as typeof fetch;
  return said;
}
const tokens = Object.fromEntries(['input', 'output', 'cache_read', 'cache_creation'].map((k) => [`${k}_tokens`, 0]));
const full = (r: { id: string; title: string }) => ({ ...tokens, model: 'gpt-6', harness: 'codex_cli', workspace: '/w/siftd', project: 'siftd', started_at: `2026-11-2${r.id.length}T10:00:00Z`, prompts: 1, tokens: 0, cost: null, tags: [], ...r });
const row = (id: string, title = '') => ({ id, title });
const shownIds = () => corpusNow()?.map((c) => c.id);

/** The view's sift, at `edition`, before or after the server's part has landed. */
type Args = Parameters<typeof sift>[0];
const look = (stack: string, edition = 0, counted = 0, order = '') => sift([stack, '', '', 'when', '', '', 1440, 900, 'UTC', '', order, edition, 0, counted, NOW] as Args, {} as never, {} as never) as Awaited<ReturnType<typeof sift>>;
const land = (stack: string, edition = 0, order = '') => answered([stack, '', order, edition], {} as never, {} as never);

group('one corpus after another', () => {
  test('a newer one waits, counted, until it is taken; one already here is known by its name and not read again', async () => {
    const server = siftd([row('a', 'sqlite'), row('b')]);
    seedCorpus(null);
    const first = await pourNews();
    expect([first.fresh, first.trouble, first.newest]).toEqual([0, '', first.shown]);
    expect(await pourNews()).toBe(first);
    expect([server.bodies, server.cache]).toEqual([1, ['no-cache', 'no-cache']]);

    await land('sqlite');
    expect(look('sqlite', first.newest).kept).toBe(1);
    server.rows = [row('new', 'sqlite'), ...server.rows, row('gone', 'x')];
    const second = await pourNews();
    expect([second.shown, second.fresh, second.newest > first.newest]).toEqual([first.shown, 2, true]);
    expect(look('', first.newest).total).toBe(2);

    // Taken, and what was searched in the old one is asked of the new.
    expect(look('', second.newest).total).toBe(4);
    await land('sqlite');
    expect(look('sqlite', second.newest).kept).toBe(2);
    expect((await pourNews()).fresh).toBe(0);
  });

  test('one that comes set aside is not news, though it is there once taken; one that was, and has its reply now, is', async () => {
    const aside = (id: string, tags: string[]) => Object.assign(row(id), { tags });
    const server = siftd([row('a'), aside('late', ['siftd:unanswered'])]);
    seedCorpus(null);
    const first = await pourNews();
    server.rows = [aside('warm', ['siftd:warmup']), ...server.rows];
    const second = await pourNews();
    expect([second.fresh, second.newest > first.newest]).toEqual([0, true]);
    expect([look('', second.newest).kept, look('', second.newest).asideAll]).toEqual([1, 2]);
    server.rows = [aside('warm', ['siftd:warmup']), row('a'), aside('late', []), row('xyz')];
    expect((await pourNews()).fresh).toBe(2);
  });

  test('an ask that fails leaves the last answer up and says why; with nothing up yet it is the page\'s failure', async () => {
    const server = siftd([row('a')]);
    seedCorpus(null);
    server.status = 503;
    await expect(pourNews()).rejects.toThrow('siftd answered 503');
    server.status = 401;
    await expect(pourNews()).rejects.toMatchObject({ reason: 'signin' });
    server.status = 403;
    await expect(pourNews()).rejects.toMatchObject({ reason: 'barred' });
    server.status = 200;
    await pourNews();
    for (const [status, trouble] of [[503, 'silent'], [401, 'signin'], [403, 'barred'], [200, '']] as const) {
      server.status = status;
      expect([(await pourNews()).trouble, shownIds()]).toEqual([trouble, ['a']]);
    }
  });

  test('a siftd without an index it can read says why, and whether it is making one, before there is any list and after', async () => {
    const server = siftd([row('a')]);
    for (const [kind, reason] of [['making_index', 'making'], ['index_not_made', 'unmade'], ['newer_index', 'behind'], ['another', '']] as const) {
      seedCorpus(null);
      Object.assign(server, { status: 503, kind });
      await expect(pourNews()).rejects.toMatchObject({ reason });
      server.status = 200;
      await pourNews();
      server.status = 503;
      expect([(await pourNews()).trouble, shownIds()]).toEqual([reason || 'silent', ['a']]);
    }
  });

  test('an answer that is not columns is a failure too, and says which of the two is older', async () => {
    const server = siftd([row('a')]);
    for (const [sends, reason] of [['{"conversations":[{"id":"a"}]}', 'older'], ['<!doctype html>', 'older'], ['{"v":99}', 'newer']] as const) {
      seedCorpus(null);
      server.sends = sends;
      await expect(pourNews()).rejects.toMatchObject({ reason });
      server.sends = '';
      await pourNews();
      server.sends = sends;
      expect([(await pourNews()).trouble, shownIds()]).toEqual([reason, ['a']]);
    }
  });
});

group('nothing on screen goes away for a question', () => {
  test('before the corpus: the frame at the sizes it will have, and nothing in it', async () => {
    siftd([row('a')]);
    seedCorpus(null);
    const frame = look('sqlite|ws:siftd', 0, 1);
    expect([frame.ready, frame.waits, frame.rows]).toEqual([false, 'loading', 0]);
    expect(frame.filters.slice(0, 2).map((m) => [m.value, m.state])).toEqual([['sqlite', 'wait'], ['siftd', 'wait']]);
    await pourNews();
    await land('sqlite|ws:siftd');
    const whole = look('sqlite|ws:siftd');
    expect([whole.ready, whole.waits, whole.geo]).toEqual([true, '', frame.geo]);
  });

  test('a corpus that comes before the word it is to be sifted by: still the frame, which now asks, and no grain falls', async () => {
    siftd([row('a', 'sqlite'), row('b')]);
    seedCorpus(null);
    await pourNews();
    const frame = look('sqlite');
    expect([frame.ready, frame.waits, frame.total, frame.kept, targetsFor(frame.fieldSeq)!.n]).toEqual([false, 'searching', 2, 0, 0]);
    await land('sqlite');
    expect([look('sqlite').ready, look('sqlite').kept]).toEqual([true, 1]);
  });

  test('while a word is searched: the last whole answer, less what the other filters hold, and the plate says it waits', async () => {
    const server = siftd([row('a', 'sqlite'), row('bb', 'sqlite'), row('ccc')]);
    seedCorpus(null);
    await pourNews();
    expect(look('').kept).toBe(3);
    let letGo = () => {};
    server.hold = new Promise((go) => { letGo = go; });
    const landing = land('sqlite');
    const waiting = look('sqlite');
    expect(targetsFor(waiting.fieldSeq)!.stack).toBe('');
    expect([waiting.waits, waiting.kept, waiting.sought, waiting.filters[0]!.state, waiting.filters[0]!.held]).toEqual(['searching', 3, '', 'wait', 0]);
    expect(look('sqlite|is:subagent').kept).toBe(0);
    letGo();
    await landing;
    expect([look('sqlite').waits, look('sqlite').kept, look('sqlite').sought, targetsFor(look('sqlite').fieldSeq)!.stack]).toEqual(['', 2, 'text sqlite', 'sqlite']);

    // A failed one holds nothing, says so, and is asked again when the stack next is.
    server.fail = true;
    await land('sqlite|tantivy');
    expect(look('sqlite|tantivy').filters.slice(0, 2).map((m) => m.state)).toEqual(['ok', 'error']);
    expect(look('sqlite|tantivy').kept).toBe(2);
    server.fail = false;
    await land('sqlite|tantivy');
    expect(look('sqlite|tantivy').kept).toBe(0);
  });
});

group('whatever a sift asks the server', () => {
  // Every kind of question there is, and how many it keeps of three. A search ranks `a` first, which the list has last.
  const KINDS: [name: string, stack: string, order: string, kept: number][] = [
    ['a word', 'sqlite', '', 2], ['a word\'s order', 'sqlite', 'best', 2], ['a meaning', '~moving the tables', '', 3], ['a file', 'file:a.ts', '', 1],
    ['what runs', 'is:live', '', 1], ['a place of the atlas', 'atlas:c0@abcdef', '', 3],
  ];
  for (const [name, stack, order, kept] of KINDS) {
    test(`${name}: the page keeps its rows, its lane and its grains until the answer, and its plate says it asks`, async () => {
      const server = siftd([row('a', 'sqlite'), row('bb', 'sqlite'), row('ccc')]);
      seedCorpus(null);
      await pourNews();
      if (order !== '') await land(stack);
      const before = look(order === '' ? '' : stack), rows = allRows(before.listSeq).map((r) => r.id);
      let letGo = () => {};
      server.hold = new Promise((go) => { letGo = go; });
      const landing = land(stack, 0, order), waiting = look(stack, 0, 0, order);
      expect([waiting.ready, waiting.waits, waiting.filters[0]!.state]).toEqual([true, 'searching', 'wait']);
      expect([waiting.kept, waiting.laneSeq, allRows(waiting.listSeq).map((r) => r.id)]).toEqual([before.kept, before.laneSeq, rows]);
      expect(targetsFor(waiting.fieldSeq)!.stack).toBe(targetsFor(before.fieldSeq)!.stack);
      const told = (await Promise.all([land('', 0), Promise.resolve(letGo()), landing]))[2].landed;
      const whole = look(stack, 0, 0, order);
      expect([told > 0, whole.waits, whole.kept]).toEqual([true, '', kept]);
      expect(whole.laneSeq).not.toBe(before.laneSeq);
      if (order === 'best') expect([rows, allRows(whole.listSeq).map((r) => r.id)]).toEqual([['bb', 'a'], ['a', 'bb']]);
    });
  }

  test('the names of files a draft could mean are news too: the number changes when they land', async () => {
    siftd([row('a')]);
    seedCorpus(null);
    await pourNews();
    const before = (await land('')).landed;
    expect((await answered(['', 'file:', '', 0], {} as never, {} as never)).landed).toBeGreaterThan(before);
  });
});

group('who sent out whom', () => {
  test('each conversation\'s own agents, in the corpus\'s order: no fork, no agent of an agent, and a sender that is not here is named', async () => {
    const agent = (id: string, parent: string) => conv({ id, parent, kin: 'subagent' }), fork = (id: string, parent: string) => conv({ id, parent, kin: 'fork' });
    const all = [conv({ id: 'p' }), agent('a', 'p'), fork('f', 'p'), agent('b', 'a'), agent('c', 'f'), agent('d', 'p'), agent('e', 'gone'), conv({ id: 'x', parent: 'p' }), fork('g', 'd')];
    expect([...agentsSent(all)]).toEqual([['p', ['a', 'd']], ['a', ['b']], ['f', ['c']], ['gone', ['e']]]);
    expect([...agentParents(all)]).toEqual(['p', 'a', 'f', 'gone']);
    // A card asks at every row the pointer meets: it is worked out once a list.
    expect(agentsSent(all)).toBe(agentsSent(all));
    const loaded = await loadCorpus();
    expect([...agentsSent(loaded)]).toEqual([['p1', ['c1']]]);
  });
});

group('the filter of meaning asks the server once, when it is committed', () => {
  test('a draft asks nothing and passes everything; Return asks, mode=auto, and keeps the server\'s order and scores', async () => {
    const draft = await sifted('', '~migration plan', NOW, 'UTC');
    expect(searches()).toEqual([]);
    expect(draft.kept).toHaveLength(4);
    expect(draft.near).toEqual([null]);

    const stood = await sifted('~migration plan', '', NOW, 'UTC');
    expect(searches()).toEqual(['/api/v1/search?q=migration%20plan&mode=auto&view=conversations&n=200']);
    expect(stood.kept.map((c) => c.id).sort()).toEqual(['c1', 'r1']);
    expect(stood.held).toEqual([2]);
    const near = stood.near[0]!;
    expect(near.ids).toEqual(['r1', 'c1']);
    expect(near.scores.get('r1')).toBe(0.71);
    expect(near.words).toBe(false);

    await sifted('~migration plan|ws:siftd', '', NOW, 'UTC');
    await sifted('ws:siftd|~migration plan', 'x', NOW, 'UTC');
    expect(searches()).toHaveLength(1);
  });

  test('a committed filter and a draft of another: one search, the draft none', async () => {
    const s = await sifted('~a b', '~c d', NOW, 'UTC');
    expect(searches()).toHaveLength(1);
    expect(s.near[1]).toBeNull();
    expect(s.kept.map((c) => c.id).sort()).toEqual(['c1', 'r1']);
  });

  test('a server that fell back to word search says so', async () => {
    mode = 'fts';
    expect((await sifted('~migration', '', NOW, 'UTC')).near[0]!.words).toBe(true);
  });

  test('turned over, it holds what the server returned', async () => {
    expect((await sifted('-~migration', '', NOW, 'UTC')).kept.map((c) => c.id).sort()).toEqual(['f1', 'p1']);
  });

  test('a failed search passes everything and says so; it is not kept', async () => {
    searchFails = true;
    const s = await sifted('~migration', '', NOW, 'UTC');
    expect(s.failed).toEqual([true]);
    expect(s.kept).toHaveLength(4);
    searchFails = false;
    expect((await sifted('~migration', '', NOW, 'UTC')).kept).toHaveLength(2);
  });

  test('text with nothing to read in it asks nothing', async () => {
    expect((await nearTo('((( ')).ids).toEqual([]);
    expect(searches()).toEqual([]);
  });

  test('has:agents is answered from the corpus', async () => {
    expect((await sifted('has:agents', '', NOW, 'UTC')).kept.map((c) => c.id)).toEqual(['p1']);
    expect((await sifted('is:subagent', '', NOW, 'UTC')).kept.map((c) => c.id)).toEqual(['c1']);
    expect((await sifted('is:root', '', NOW, 'UTC')).kept.map((c) => c.id)).toEqual(['r1', 'p1']);
    expect((await sifted('has:error', '', NOW, 'UTC')).kept.map((c) => c.id)).toEqual(['p1']);
  });
});

// Last in this file: `what runs`, above, waits for the first answer there is.
test('one look at the board is all it takes: the filter, the lane and what is never set aside go by that answer', async () => {
  const none = undefined as never, wire = (id: string) => ({ id, title: id, harness: 'claude_code', workspace: '/w', project: 'siftd', model: 'm', state: 'working', minutes: 0, since: '', started_at: null, rev: '1', turns: 1, tokens: 1, running: 0, said: '' });
  let sessions = [wire('a')], looks = 0;
  globalThis.fetch = (async (request: Request) => { if (!request.url.endsWith('/api/v1/live')) throw new Error(request.url); looks++; return Response.json({ live: true, sessions }); }) as unknown as typeof fetch;
  seedCorpus([conv({ id: 'a' }), conv({ id: 'b' }), conv({ id: 'w', tags: ['siftd:warmup'] })]);
  const poll = () => lane(['', 'UTC', NOW, 'visible', ''], none, none, none);
  const says = (stack: string) => {
    const s = look(stack), lines = running([s.laneSeq, 3, 0, false], none, none, none) as Awaited<ReturnType<typeof running>>;
    return [allRows(s.listSeq).map((r) => r.id).sort(), lines.lines.map((l) => l.id).sort()];
  };
  const noise = () => corpusNow()!.filter(setAside).map((c) => c.id);
  await poll();
  expect([says('is:live'), says(''), noise()]).toEqual([[['a'], ['a']], [['a', 'b'], ['a']], ['w']]);
  sessions = [wire('b'), wire('w')];
  await poll();
  expect([says('is:live'), says(''), noise(), looks]).toEqual([[['b', 'w'], ['b', 'w']], [['a', 'b', 'w'], ['b', 'w']], [], 2]);
  sessions = []; await poll();
});
