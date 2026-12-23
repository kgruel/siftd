import { afterEach, expect, test } from 'bun:test';
import { agentsOf, makeErase, type Deps } from '../lib/erase';
import { configure, corpusNow, dropConversations, postJson, pourNews, Refusal, seedCorpus } from '../lib/corpus';
import { encodeRows } from '../tools/columns';
import { useAuth, type PageAuth } from '../lib/auth';
import { conv } from './fixtures';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';

const A = conv({ id: 'a', owner: 'ada', harness: 'claude_code' });
const SENT = conv({ id: 'a1', owner: 'ada', parent: 'a', kin: 'subagent' });
const DEEPER = conv({ id: 'a2', owner: 'ada', parent: 'a1', kin: 'subagent' });
const FORK = conv({ id: 'f', owner: 'ada', parent: 'a', kin: 'fork' });
const BOBS = conv({ id: 'b', owner: 'bob' });
const NOBODYS = conv({ id: 'n', owner: '' });
const ALL = [A, SENT, DEEPER, FORK, BOBS, NOBODYS];

function setup(me: unknown, over: Partial<Deps> = {}) {
  const posts: [string, unknown][] = [], dropped: string[][] = [], asked: string[] = [];
  const made = makeErase({
    getJson: async <T>(path: string) => { asked.push(path); if (me instanceof Error) throw me; return me as T; },
    postJson: async <T>(path: string, body: unknown) => { posts.push([path, body]); return { erased: ['a'], in_old_database: [], indexed: true } as T; },
    findConversation: async (id) => ALL.find((c) => c.id === id),
    loadCorpus: async () => ALL,
    drop: (ids) => { dropped.push([...ids]); },
    ...over,
  });
  const may = async (id: string) => made.may([id, 0]);
  const erase = async (id: string, agents = '', why = '') => made.erase([id, agents, why]);
  return { may, erase, posts, dropped, asked };
}
const signed = (name: string, erase: string, tag = true) => ({ name, may: { tag, erase } });

afterEach(() => seedCorpus(null));

test('what is erased with a conversation is every sub-agent under it, however deep, and no fork', () => {
  expect(agentsOf('a', ALL).sort()).toEqual(['a1', 'a2']);
  expect(agentsOf('a1', ALL)).toEqual(['a2']);
  expect(agentsOf('b', ALL)).toEqual([]);
});

test('who may erase what: one\'s own, anybody\'s, nothing; and where nobody signs in, everything', async () => {
  const over = async (me: unknown) => { const { may } = setup(me); return Promise.all(['a', 'b', 'n'].map(async (id) => (await may(id)).erase)); };
  expect(await over(signed('ada', 'own'))).toEqual([true, false, false]);
  expect(await over(signed('bob', 'any'))).toEqual([true, true, true]);
  expect(await over(signed('eve', 'none', false))).toEqual([false, false, false]);
  expect(await over({ name: null, may: { tag: true, erase: 'any' } })).toEqual([true, true, true]);
  // An answer that is not this one gives nobody the key.
  expect(await over({})).toEqual([false, false, false]);
  expect(await over(signed('', 'own'))).toEqual([false, false, false]);
});

test('whose it is said of somebody else\'s alone, and only where siftd knows who asks', async () => {
  const admin = setup(signed('bob', 'any'));
  expect(await admin.may('a')).toEqual({ id: 'a', tag: true, erase: true, signed: true, agents: 2, whose: 'ada', machines: "ada's" });
  expect(await admin.may('b')).toMatchObject({ whose: '', machines: 'your' });
  // Nobody is recorded: no machine of anybody's pulls it.
  expect(await admin.may('n')).toMatchObject({ whose: '', machines: '' });
  expect(await setup({ name: null, may: { tag: true, erase: 'any' } }).may('a')).toMatchObject({ signed: false, whose: '', machines: '' });
  expect((await setup(signed('eve', 'none', false)).may('a')).tag).toBe(false);
});

test('one that only runs, and is not in the archive, has nothing to erase', async () => {
  expect(await setup(signed('bob', 'any')).may('running')).toMatchObject({ erase: false, agents: 0 });
});

test('who asks is asked once; a siftd that cannot say erases nothing and still takes tags, and one that did not answer is asked again', async () => {
  const once = setup(signed('ada', 'own'));
  await Promise.all([once.may('a'), once.may('b')]);
  expect(once.asked).toEqual(['/api/v1/me']);
  const older = setup(new Refusal('siftd answered 404', 404));
  expect(await older.may('a')).toMatchObject({ tag: true, erase: false });
  await older.may('a');
  expect(older.asked).toHaveLength(1);
  const silent = setup(new Error('offline'));
  await silent.may('a'); await silent.may('a');
  expect(silent.asked).toHaveLength(2);
});

test('it is asked for by its id, with what was said of its sub-agents and why, and nothing where nothing was said', async () => {
  const { erase, posts, dropped } = setup(signed('ada', 'own'), {
    postJson: async <T>(path: string, body: unknown) => { posts.push([path, body]); return { erased: ['a', 'a1', 'a2'], in_old_database: ['a1'], indexed: true } as T; },
  });
  expect(await erase('a', 'with', '  a key was in it ')).toEqual({ id: 'a', ok: true, sent: 2, machines: 'your', old: true, late: false, agents: 0, error: '' });
  await erase('a', 'alone'); await erase('a/b');
  expect(posts).toEqual([
    ['/api/v1/conversations/a/erase', { agents: true, reason: 'a key was in it' }], ['/api/v1/conversations/a/erase', { agents: false }], ['/api/v1/conversations/a%2Fb/erase', {}],
  ]);
  expect(dropped[0]).toEqual(['a', 'a1', 'a2']);
});

test('whose machines erase it: another\'s are named, and where nobody signs in none are', async () => {
  expect((await setup(signed('bob', 'any')).erase('a')).machines).toBe("ada's");
  expect((await setup({ name: null, may: { tag: true, erase: 'any' } }).erase('a')).machines).toBe('');
});

test('while siftd\'s index has not followed, the page says so and takes nothing away: siftd still answers with it', async () => {
  const { erase, dropped } = setup(signed('ada', 'own'), { postJson: async <T>() => ({ erased: ['a'], in_old_database: [], indexed: false }) as T });
  expect(await erase('a')).toMatchObject({ ok: true, late: true });
  expect(dropped).toEqual([]);
});

test('refused, it stays, and the page says why in words', async () => {
  const told = async (e: unknown) => {
    const { erase, dropped } = setup(signed('ada', 'own'), { postJson: async () => { throw e; } });
    const said = await erase('a');
    expect([said.ok, dropped]).toEqual([false, []]);
    return said;
  };
  const refusal = (kind: string, total = 0, status = 409) => new Refusal(`the server's words for ${kind}`, status, null, kind, total);
  expect(await told(refusal('has_agents', 12))).toMatchObject({ agents: 12, error: '' });
  expect((await told(refusal('old_database'))).error).toBe('Nothing was erased: only the database of siftd 0.17 has it, which siftd reads and never changes.');
  expect((await told(refusal('shared_log', 1400))).error).toBe('Nothing was erased: Claude Code keeps 1,400 other conversations in the same file, and siftd erases a file whole or not at all.');
  expect((await told(refusal('', 0, 403))).error).toBe("Nothing was erased. siftd refused it: the server's words for ");
  useAuth({ token: () => 't' } as PageAuth);
  try { expect((await told(refusal('', 0, 403))).error).toBe('Nothing was erased. This sign-in does not permit it.'); } finally { useAuth(undefined); }
  expect((await told(refusal('', 0, 404))).error).toBe('siftd no longer has it.');
  expect((await told(refusal('index_unavailable', 0, 503))).error).toBe("the server's words for index_unavailable");
  // Without an answer nobody can say which it is.
  expect((await told(new Error('timed out'))).error).toBe('siftd has not answered, so it may be erased or not. Open it again to see.');
});

test('erased, they are out of the list at once, and what is left stands in its order', () => {
  seedCorpus(ALL);
  dropConversations(['a', 'a1', 'a2']);
  expect(corpusNow()!.map((c) => c.id)).toEqual(['f', 'b', 'n']);
});

test('a list that was asked for before an erasure is not shown after it: it is asked for again', async () => {
  const row = (id: string) => ({ id, workspace: '/w', project: 'w', model: 'm', started_at: '2026-11-20T10:00:00Z', prompts: 1, responses: 1, tokens: 1, cost: null, tags: [], harness: 'claude_code', title: id,
    ended_at: '2026-11-20T10:01:00Z', error_count: 0, tool_calls: {}, tool_errors: {}, tool_tags: {}, input_tokens: 1, cache_read_tokens: 0, cache_creation_tokens: 0,
    cache_creation_5m_tokens: null, cache_creation_1h_tokens: null, output_tokens: 0, reasoning_tokens: null, cost_uncached_input: null, cost_cache_read: null,
    cost_cache_write: null, cost_output: null, cache_dividend: null });
  const real = globalThis.fetch, held: (() => void)[] = []; let asks = 0;
  globalThis.fetch = (async () => {
    const first = ++asks === 1;
    if (first) await new Promise<void>((go) => { held.push(go); });
    return new Response(encodeRows(first ? [row('a'), row('b')] : [row('b')]), { headers: { etag: `"v${asks}"` } });
  }) as unknown as typeof fetch;
  configure('http://siftd.test');
  try {
    seedCorpus([A, BOBS]);
    const news = pourNews();
    for (let i = 0; i < 1000 && held.length === 0; i++) await new Promise((go) => setTimeout(go, 1));
    dropConversations(['a']);
    held[0]!();
    expect(await news).toMatchObject({ fresh: 0, trouble: '' });
    expect(asks).toBe(2);
    expect(corpusNow()!.map((c) => c.id)).toEqual(['b']);
  } finally { globalThis.fetch = real; configure(''); }
});

test('no key and no letter erases by itself: it is asked for first, and Return in the box for why sends nothing', () => {
  const read = (p: string) => readFileSync(join(import.meta.dir, '..', p), 'utf8');
  const app = read('app.contract'), ask = read('erase.contract');
  // The one place it is sent from is the action of the keys under the question.
  expect(app.match(/send erasing = /g)).toHaveLength(1);
  expect(app.match(/\beraseIt\b(?!=)/g)!.length).toBe(3);
  expect(ask.match(/press=erase\(/g)).toHaveLength(3);
  expect(ask).not.toContain('submit=');
  expect(ask).not.toContain('autofocus');
});

test('a refusal is told in the server\'s words, whichever of its two shapes they come in', async () => {
  const real = globalThis.fetch; configure('http://siftd.test');
  const said = async (status: number, body: unknown) => {
    globalThis.fetch = (async () => Response.json(body, { status })) as unknown as typeof fetch;
    return postJson('/api/v1/tag', {}).then(() => null, (e) => [e.message, e.status, e.kind, e.total]);
  };
  try {
    expect(await said(403, { status_code: 403, detail: 'a page of another site may change nothing here' })).toEqual(['a page of another site may change nothing here', 403, '', 0]);
    expect(await said(409, { error: 'it sent 2 agents', kind: 'has_agents', total: 2 })).toEqual(['it sent 2 agents', 409, 'has_agents', 2]);
    expect(await said(500, 'nothing to read')).toEqual(['siftd answered 500 for /api/v1/tag', 500, '', 0]);
  } finally { globalThis.fetch = real; configure(''); }
});
