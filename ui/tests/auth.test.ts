import { afterEach, beforeEach, expect, test } from 'bun:test';
import { bearerFor, enter, leave, mend, signin, settled, useAuth, type PageAuth } from '../lib/auth';
import { configure, getJson, postJson, Refusal } from '../lib/corpus';
import { saved } from '../lib/reader';

/** The page's sign-in (`/static/oidc.js`), as a stand-in: a token, a refresh that hands out the next one. */
function stand(over: Partial<PageAuth> & { tokens?: string[]; renew?: boolean } = {}) {
  const tokens = over.tokens ?? ['t1', 't2'];
  let held: string | null = tokens[0] ?? null;
  const calls = { refresh: 0, config: 0, signIn: [] as unknown[], signOut: 0 };
  const auth: PageAuth = {
    token: () => held,
    who: () => (held ? 'ada' : ''),
    config: async () => { calls.config++; return { enabled: true }; },
    callback: () => null,
    refresh: async () => {
      calls.refresh++;
      if (over.renew === false) return false;
      held = tokens[tokens.indexOf(held ?? '') + 1] ?? held;
      return true;
    },
    signIn: async (here) => { calls.signIn.push(here); },
    signOut: () => { calls.signOut++; held = null; },
    ...over,
  };
  return { auth, calls, set: (t: string | null) => { held = t; } };
}

// The page's own origin: a real build's API is '' and every path relative.
const PAGE = 'http://page.test';
const RealRequest = globalThis.Request;
const realFetch = globalThis.fetch;
let sent: { url: string; authorization: string | null }[] = [];
let reply: (authorization: string | null, n: number) => Response = () => Response.json({ ok: true });

beforeEach(() => {
  globalThis.Request = class extends RealRequest {
    constructor(input: string, init?: RequestInit) { super(new URL(input, PAGE), init); }
  } as typeof Request;
  sent = [];
  globalThis.fetch = (async (request: Request) => {
    const authorization = request.headers.get('authorization');
    sent.push({ url: request.url, authorization });
    return reply(authorization, sent.length);
  }) as typeof fetch;
  configure('');
});
afterEach(() => {
  globalThis.Request = RealRequest;
  globalThis.fetch = realFetch;
  useAuth(undefined);
  reply = () => Response.json({ ok: true });
});

test('the bearer goes only on a same-origin /api/v1/ path', () => {
  useAuth(stand().auth);
  expect(bearerFor('', '/api/v1/conversations?n=5')).toBe('t1');
  expect(bearerFor('', '/auth/config')).toBeNull();
  expect(bearerFor('', '/export?id=1')).toBeNull();
  expect(bearerFor('http://elsewhere.test', '/api/v1/conversations')).toBeNull();
  useAuth(null);
  expect(bearerFor('', '/api/v1/conversations')).toBeNull();
});

test('a request carries the token in its header, never in its address', async () => {
  useAuth(stand().auth);
  await getJson('/api/v1/conversations?n=5');
  await postJson('/api/v1/tag', { tags: ['keep'] });
  expect(sent).toEqual([
    { url: `${PAGE}/api/v1/conversations?n=5`, authorization: 'Bearer t1' },
    { url: `${PAGE}/api/v1/tag`, authorization: 'Bearer t1' },
  ]);
});

test('a conversation is saved as a file with the sign-in a link could not carry, under the name siftd gave it; one that is not says why', async () => {
  const { auth } = stand();
  useAuth(auth);
  const given: unknown[] = [], none = undefined as never;
  const native = { available: true, later: async (request: unknown) => { given.push(request); return { saved: true }; } } as never;
  reply = (authorization) => (authorization === 'Bearer t2'
    ? new Response('# Mend the lock\n', { headers: { 'content-disposition': "attachment; filename*=UTF-8''2026-11-20%20Caf%C3%A9%2C%20mended.md" } })
    : new Response('', { status: 401 }));
  expect(await saved(['01 A'], none, none, native)).toMatchObject({ line: '2026-11-20 Café, mended.md', said: 'saved' });
  expect(given).toEqual([{ save: { name: '2026-11-20 Café, mended.md', text: '# Mend the lock\n' } }]);
  const url = `${PAGE}/api/v1/conversations/01%20A?format=md`;
  expect(sent).toEqual([{ url, authorization: 'Bearer t1' }, { url, authorization: 'Bearer t2' }]);
  reply = () => Response.json({ error: 'conversation not found' }, { status: 404 });
  expect(await saved(['01A'], none, none, native)).toMatchObject({ line: 'siftd answered 404 for /api/v1/conversations/01A', said: 'not saved' });
  // A siftd that knows no `format` answers the conversation as the reader asks for it.
  reply = () => Response.json({ conversation: {} });
  expect(await saved(['01A'], none, none, native)).toMatchObject({ line: 'This siftd is older than its page, and has no file to give.', said: 'not saved' });
  globalThis.fetch = (async () => { throw new TypeError('Failed to fetch'); }) as unknown as typeof fetch;
  expect(await saved(['01A'], none, none, native)).toMatchObject({ line: 'siftd did not answer.', said: 'not saved' });
  expect(given).toHaveLength(1);
});

test('without the page sign-in a request goes out as it always did', async () => {
  useAuth(null);
  await getJson('/api/v1/conversations');
  expect(sent).toEqual([{ url: `${PAGE}/api/v1/conversations`, authorization: null }]);
});

test('a 401 is mended by one refresh, and asked once more with the new token', async () => {
  const { auth, calls } = stand();
  useAuth(auth);
  reply = (authorization) => (authorization === 'Bearer t2' ? Response.json({ ok: true }) : new Response('', { status: 401 }));
  expect(await getJson<{ ok: boolean }>('/api/v1/conversations')).toEqual({ ok: true });
  expect(sent.map((s) => s.authorization)).toEqual(['Bearer t1', 'Bearer t2']);
  expect(calls.refresh).toBe(1);
});

test('a refused refresh asks to sign in, without asking again', async () => {
  const { auth, calls } = stand({ renew: false });
  useAuth(auth);
  reply = () => new Response('', { status: 401 });
  const error = await getJson('/api/v1/conversations').catch((e) => e);
  expect(error).toBeInstanceOf(Refusal);
  expect([error.status, error.reason, error.message]).toEqual([401, 'signin', 'siftd asks you to sign in.']);
  expect(sent).toHaveLength(1);
  expect(calls.refresh).toBe(1);
});

test('a 401 after a refresh asks to sign in: once more at most, never a loop', async () => {
  const { auth, calls } = stand({ tokens: ['t1', 't2', 't3'] });
  useAuth(auth);
  reply = () => new Response('', { status: 401 });
  const error = await postJson('/api/v1/tag', {}).catch((e) => e);
  expect(error.reason).toBe('signin');
  expect(sent.map((s) => s.authorization)).toEqual(['Bearer t1', 'Bearer t2']);
  expect(calls.refresh).toBe(1);
});

test('no token, no refresh: a 401 asks to sign in at once', async () => {
  const { auth, calls } = stand({ tokens: [] });
  useAuth(auth);
  reply = () => new Response('', { status: 401 });
  expect((await getJson('/api/v1/conversations').catch((e) => e)).reason).toBe('signin');
  expect(calls.refresh).toBe(0);
  expect(sent).toEqual([{ url: `${PAGE}/api/v1/conversations`, authorization: null }]);
});

test('a token another request renewed meanwhile is tried as it is, without refreshing again', async () => {
  const { auth, calls, set } = stand();
  useAuth(auth);
  set('t2');
  expect(await mend('t1')).toBe(true);
  expect(calls.refresh).toBe(0);
});

test('other refusals keep their words; the one that says who may not read has a reason of its own', async () => {
  useAuth(stand().auth);
  reply = () => Response.json({ error: 'no matching entities found' }, { status: 404 });
  const posted = await postJson('/api/v1/tag', {}).catch((e) => e);
  expect([posted.status, posted.reason, posted.message]).toEqual([404, '', 'no matching entities found']);
  reply = () => Response.json({ status_code: 403, detail: 'Insufficient scope for write operation' }, { status: 403 });
  const read = await getJson('/api/v1/stats').catch((e) => e);
  expect([read.status, read.reason, read.message]).toEqual([403, 'barred', 'siftd answered 403 for /api/v1/stats']);
});

test('the first request waits out a callback, and carries the token it brought', async () => {
  let land = (_: boolean) => {};
  const exchange = new Promise<boolean>((resolve) => { land = resolve; });
  const { auth, set } = stand({ tokens: [], callback: () => exchange });
  useAuth(auth);
  const asking = getJson('/api/v1/conversations');
  await Bun.sleep(5);
  expect(sent).toHaveLength(0);
  expect((await signin([false, false])).signing).toBe(true);
  set('fresh');
  land(true);
  await asking;
  expect(sent).toEqual([{ url: `${PAGE}/api/v1/conversations`, authorization: 'Bearer fresh' }]);
  expect((await signin([false, true])).signing).toBe(false);
});

test('signin asks /auth/config only once a request was refused, and says who holds the token', async () => {
  const { auth, calls, set } = stand();
  useAuth(auth);
  expect(await signin([false, true])).toEqual({ can: false, signing: false, on: true, who: 'ada' });
  expect(calls.config).toBe(0);
  set(null);
  expect(await signin([true, false])).toEqual({ can: true, signing: false, on: false, who: '' });
  expect(calls.config).toBe(1);
  useAuth(null);
  expect(await signin([true, false])).toEqual({ can: false, signing: false, on: false, who: '' });
});

test('signing in comes back here; a flow that cannot start says why; signing out is the page\'s', async () => {
  const { auth, calls } = stand();
  useAuth(auth);
  expect(await enter([])).toEqual({ ok: true, error: '' });
  expect(calls.signIn).toEqual([true]);
  useAuth({ ...auth, signIn: async () => { throw new Error('token endpoint returned 502'); } });
  expect(await enter([])).toEqual({ ok: false, error: 'Could not start sign-in: token endpoint returned 502.' });
  useAuth(auth);
  expect(await leave([])).toEqual({ ok: true, error: '' });
  expect(calls.signOut).toBe(1);
});

test('settled is quiet without a callback', async () => {
  useAuth(stand().auth);
  await settled();
  useAuth(null);
  await settled();
});
