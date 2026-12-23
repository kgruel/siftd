import { afterEach, beforeEach, expect, test } from 'bun:test';
import { answerStack, configure, seedCorpus, sifted, toConversation } from '../lib/corpus';
import { ftsQuery, nearTo, passagesOf, soughtIn, toQuote, PAGE } from '../lib/search';
import { allRows } from '../lib/list';
import { sift } from '../lib/sift';

const realFetch = globalThis.fetch;
let asked: URLSearchParams[] = [];
let answer: (q: URLSearchParams) => unknown = () => ({});
beforeEach(() => {
  asked = [];
  configure('http://siftd.test');
  seedCorpus(['a', 'b', 'c'].map((id, i) => toConversation({ id, model: 'claude-opus-5-5', started_at: `2026-11-${20 - i}T10:00:00Z` })));
  globalThis.fetch = (async (input: Request | string) => {
    const q = new URL(typeof input === 'string' ? input : input.url).searchParams;
    asked.push(q);
    const body = answer(q);
    return body === null ? Response.json({ error: 'no' }, { status: 500 }) : Response.json(body);
  }) as typeof fetch;
});
afterEach(() => { globalThis.fetch = realFetch; });

test('a finished word is asked for whole, an unfinished one as a prefix, a phrase and a starred word as they say', () => {
  for (const [typed, query] of [
    ['lease', '"lease"'], ['migrating', '"migrating"'], ['migr', '"migr"*'], ['lease*', '"lease"*'], ['the', '"the"'], ['db', '"db"'],
    ['sqlite "reading room" sch', '"sqlite" "reading room" "sch"*'], ['"*"', ''], ['  ', ''],
  ] as const) expect([typed, ftsQuery(typed)]).toEqual([typed, query]);
});

test('one or two letters at the end of a draft are not asked for; standing, they are', async () => {
  answer = () => ({ conversations: [{ id: 'a' }] });
  for (const draft of ['s', 'sq', 'sluice s', 'sluice sq']) await sifted('', draft, 0, 'UTC');
  expect(asked.map((q) => q.get('search'))).toEqual(['"sluice"']);
  expect((await sifted('go', '', 0, 'UTC')).kept.map((c) => c.id)).toEqual(['a']);
});

test('each row is asked about once, a page at a time; a row without a passage has none, and a failed page is asked for again', async () => {
  const ids = Array.from({ length: PAGE + 5 }, (_, i) => `r${i}`);
  const has = (id: string) => id !== 'r3';
  answer = (q) => ({ results: q.get('ids')!.split(',').filter(has).map((id) => ({ conversation_id: id, best_excerpt: `a >>>Sluice<<< in ${id}`, event_id: `e-${id}`, turn: 2 })) });
  const found = await passagesOf('sluice', ids);
  expect(found.map((p) => p.id)).toEqual(ids.filter(has));
  expect(found[0]).toEqual({ id: 'r0', before: 'a ', hit: 'Sluice', after: ' in r0', event: 'e-r0', turn: 2, words: ['sluice'] });
  // A passage that goes on says so, and is cut between two words.
  const long = toQuote('l', `a >>>sluice<<< ${'gravel and sand '.repeat(20)}`);
  expect(long.after).toMatch(/ (gravel|and|sand)…$/);
  expect([long.after.length <= 141, toQuote('l', '>>>sluice<<< and sand').after]).toEqual([true, ' and sand']);
  await passagesOf('sluice', [...ids, 'late']);
  expect(asked.map((q) => q.get('ids')!.split(',').length)).toEqual([PAGE, 5, 1]);

  const good = answer;
  answer = () => null;
  expect(await passagesOf('gate', ['r1'])).toEqual([]);
  answer = good;
  expect((await passagesOf('gate', ['r1'])).map((p) => p.id)).toEqual(['r1']);
});

test('of a meaning\'s words only those that carry it are marked in its passages, whatever siftd marks; a word search is marked as it is', async () => {
  const says = { a: 'Not >>>a<<< word >>>for<<< the >>>Migration<<< >>>plan<<< of >>>one<<<', b: 'It is >>>a<<< thing >>>for<<< later', c: 'here >>>For a<<< >>>one-off plan<<<' };
  answer = () => ({ mode: 'hybrid', results: Object.entries(says).map(([conversation_id, best_excerpt]) => ({ conversation_id, best_excerpt, event_id: 'e', turn: 1 })) });
  const { passages } = await nearTo('a plan for one migration');
  expect([...passages.values()].map((p) => [p.hit, p.words])).toEqual([['Migration', ['migration', 'plan']], ['', []], ['one-off plan', ['one-off plan']]]);
  expect([passages.get('a')!.before.endsWith('for the '), passages.get('b')!.before]).toEqual([true, 'It is a thing for later']);
  expect((await passagesOf('for a', ['a']))[0]).toMatchObject({ hit: 'a' });
});

test('the places a sift\'s words are in a conversation are told in reading order, once each, and it opens at the passage its row shows', async () => {
  const at = (event_id: string, turn_index: number, kind: string, ordinal: number) => ({ event_id, turn_index, kind, ordinal });
  answer = (q) => q.get('view') === 'passages'
    ? { results: [{ conversation_id: 'a', best_excerpt: 'the >>>gate<<<', event_id: 'e4', turn: 4 }] }
    : q.get('q') === '"gate"'
      ? { results: [at('e1', 1, 'tool_call', 3), at('e4', 4, 'response', 9), at('e4', 4, 'thinking', 8)], words: ['gate'] }
      : { results: [at('e1', 1, 'tool_call', 3), at('e0', 0, 'prompt', 0)], words: ['sluices'] };
  const s = await soughtIn('a', 'in:x|sluice|gate');
  expect(s.moments.map((m) => [m.event, m.turn, m.kind])).toEqual([['e0', 0, 'asked'], ['e1', 1, 'call'], ['e4', 4, 'thought'], ['e4', 4, 'said']]);
  expect([s.best, s.words]).toEqual([3, ['sluices', 'gate']]);
  expect(await soughtIn('a', '-sluice|in:x')).toMatchObject({ moments: [], best: -1 });
});

test('a word\'s list is newest first and a meaning\'s best first, unless the other is asked for', async () => {
  answer = (q) => (q.has('search') ? { conversations: ['a', 'b', 'c'].map((id) => ({ id })) } : { mode: 'hybrid', results: ['c', 'a', 'b'].map((conversation_id) => ({ conversation_id, score: 1 })) });
  const list = async (stack: string, order: string) => {
    await answerStack(stack, '', order);
    const s = sift([stack, '', '', 'when', '', '', 1440, 900, 'UTC', '', order, 0, 0, 0, Date.parse('2026-11-28T12:00:00Z')], {} as never, {} as never) as Awaited<ReturnType<typeof sift>>;
    return [s.order, allRows(s.listSeq).map((r) => r.id).join('')];
  };
  expect(await list('', 'best')).toEqual(['', 'abc']);
  expect(await list('sluice', '')).toEqual(['newest', 'abc']);
  expect(await list('sluice', 'best')).toEqual(['best', 'cab']);
  expect(await list('~a sluice', '')).toEqual(['best', 'cab']);
  expect(await list('~a sluice', 'newest')).toEqual(['newest', 'abc']);
});
