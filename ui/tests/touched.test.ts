import { afterEach, beforeEach, expect, test } from 'bun:test';
import { conversationNow, corpusNow, dropConversations, seedCorpus, toConversation } from '../lib/corpus';
import { configure } from '../lib/http';
import { filesOf } from '../lib/files';
import { allRows } from '../lib/list';
import { describe, parseFilter } from '../lib/filter';
import { fileOf } from '../lib/reader';
import { bestOf, forgetSearches, matching, nearTo, passageIn, soughtIn } from '../lib/search';
import { answered, fileHints, sift } from '../lib/sift';
import { askNames, callsOn, namesLanded, namesNoFile, touching, touchLines, type FileSpec } from '../lib/touched';
import { buildFiles, type FileTouch } from '../tools/standin-detail';
import { filesFilter, namesLike } from '../tools/standin-files';

const NOW = Date.parse('2026-11-28T12:00:00Z');
let calls = 0;
const touch = (op: FileTouch['op'], path: string, turn: number): FileTouch => ({ op, path, turn, at: NOW + turn, event: `K${++calls}` });
/** Four conversations: two worked on one file, on two machines; one on a near miss; one through the shell alone. */
const DID: Record<string, FileTouch[]> = {
  '01A': [touch('r', '/home/ada/code/siftd/lib/corpus.ts', 0), touch('r', '/home/ada/code/siftd/README.md', 0), touch('e', '/home/ada/code/siftd/lib/corpus.ts', 2), touch('e', '/home/ada/code/siftd/lib/corpus.ts', 3)],
  '01B': [touch('r', '/Users/ada/Code/siftd/lib/Corpus.ts', 1), touch('r', '/Users/ada/Code/siftd/lib/Corpus.ts', 4)],
  '01C': [touch('w', '/home/ada/code/portal/oldcorpus.ts', 0), touch('r', '/home/ada/code/portal/README.md', 1)],
  '01D': [],
};
const IDS = Object.keys(DID), every = IDS.map((id) => ({ id, touches: DID[id]! }));
const WORKS: Record<string, string> = { '01A': '/home/ada/code/siftd', '01B': '/elsewhere', '01C': '/home/ada/code/portal', '01D': '/home/ada/code/portal' };

const realFetch = globalThis.fetch;
let asked: string[] = [];
beforeEach(() => {
  configure('http://touched.test');
  forgetSearches();
  asked = [];
  globalThis.fetch = (async (input: Request | string) => {
    const url = new URL(typeof input === 'string' ? input : input.url), q = url.searchParams, id = url.pathname.split('/')[4] ?? '';
    asked.push(url.pathname + url.search);
    if (url.pathname.endsWith('/files')) return Response.json(buildFiles(id, 'claude_code', DID[id]!, every, 0, q));
    if (url.pathname === '/api/v1/search') return Response.json(namesLike(q.get('view')!, q.get('q')!, Number(q.get('n')), every));
    const files = filesFilter(q, (i) => DID[i]!, (i) => i !== '01D');
    return files ? Response.json({ conversations: IDS.filter(files.keeps).map(files.row) }) : Response.json({ error: 'not here' }, { status: 404 });
  }) as typeof fetch;
  seedCorpus(IDS.map((id, i) => toConversation({ id, workspace: WORKS[id], model: 'claude-opus-5-5', harness: 'claude_code', started_at: `2026-11-2${7 - i}T10:00:00Z`, prompts: 5, tokens: 10, cost: 1, tags: [], opening: `Conversation ${id}`, title: `Conversation ${id}` })));
});
afterEach(() => { globalThis.fetch = realFetch; });

const sieve = async (stack: string, draft = '', tray = '') => {
  await answered([stack, draft, '', 0], {} as never, {} as never);
  return sift([stack, draft, tray, 'when', '', '', 1440, 900, 'UTC', '', '', 0, 0, 0, NOW], {} as never, {} as never) as Awaited<ReturnType<typeof sift>>;
};
const says = async (stack: string, draft = '') => allRows((await sieve(stack, draft)).listSeq).map((r) => [r.id, r.hit + r.after]);

test('a file filter keeps who touched it, and each row says in its first frame what was done and where', async () => {
  expect(await says('file:lib/corpus.ts')).toEqual([['01A', 'edited 2×, read 1× · lib/corpus.ts'], ['01B', 'read 2× · ~/Code/siftd/lib/Corpus.ts']]);
  expect(await says('wrote:corpus.ts')).toEqual([['01A', 'edited 2×, read 1× · lib/corpus.ts']]);
  expect(await says('file:siftd/')).toEqual([['01A', 'edited 2×, read 2× · 2 files'], ['01B', 'read 2× · ~/Code/siftd/lib/Corpus.ts']]);
  expect((await says('-file:corpus.ts')).map(([id]) => id)).toEqual(['01C', '01D']);
});

test('a draft that names no recorded file holds nothing back and says so, and one with no name yet asks for nothing; standing, it holds everything', async () => {
  const half = await sieve('', 'file:corp'), stood = await sieve('file:corp'), found = await sieve('', 'file:corpus.ts'), begun = await sieve('', 'wrote:');
  const said = (s: typeof half) => [s.kept, s.filters[0]!.state];
  expect([half, stood, found, begun].map(said)).toEqual([[4, 'nofile'], [0, 'nofile'], [2, 'ok'], [4, 'unasked']]);
});

test('files are offered by how many that reach the draft touched them, those that begin as typed first, and asked for once', async () => {
  const offered = async (stack: string, draft: string) => (await sieve(stack, draft)).hints.map((h) => [h.token, h.value, h.count]);
  expect(await offered('', 'file:corpus')).toEqual([['file:corpus.ts', 'Corpus.ts', 2], ['file:oldcorpus.ts', 'oldcorpus.ts', 1]]);
  expect(await offered('', '-wrote:lib/c')).toEqual([['-wrote:lib/corpus.ts', 'lib/corpus.ts', 3]]);
  // Of the two that touched a README, one reaches this draft.
  expect(await offered('in:portal', 'file:')).toEqual([['file:readme.md', 'README.md', 1], ['file:oldcorpus.ts', 'oldcorpus.ts', 1]]);
  await offered('', 'file:corpus');
  expect(await offered('', 'corpus.ts')).toContainEqual(['file:corpus.ts', 'Corpus.ts', 2]);
  for (const words of ['corpus', 'the corpus. Then', 'in:portal', '$>5', '7d', 'e.g.']) await offered('', words);
  expect(asked.filter((a) => a.includes('/search?view=')).map((a) => a.match(/view=\w+&q=[^&]*/)![0])).toEqual([
    'view=files&q=corpus', 'view=wrote&q=lib%2Fc', 'view=files&q=', 'view=files&q=corpus.ts',
  ]);
});

test('a conversation opens at the first call that changed the file, else at the first that read it, and steps through them all', async () => {
  const [, , edit] = DID['01A']!, [read] = DID['01B']!;
  const open = async (id: string, stack: string) => {
    const [first, all] = [await passageIn(id, stack), await soughtIn(id, stack)];
    expect(first.moments[first.best]).toEqual(all.moments[all.best]!);
    return [all.moments[all.best]!.event, all.moments.map((m) => m.turn)];
  };
  expect(await open('01A', 'file:corpus.ts')).toEqual([edit!.event, [0, 2, 3]]);
  expect(await open('01A', 'wrote:corpus.ts')).toEqual([edit!.event, [2, 3]]);
  expect(await open('01B', 'file:corpus.ts')).toEqual([read!.event, [1, 4]]);
});

test('a tray says why it holds each, and how many of them name no file at all', async () => {
  const s = await sieve('wrote:corpus.ts', '', 'wrote:corpus.ts');
  expect(s.tray.map((r) => [r.id, r.why])).toEqual([['01B', 'no change recorded'], ['01C', 'no change recorded'], ['01D', 'files not recorded']]);
  expect(s.trayNote).toStartWith('1 of them');
  // Turned over it holds those that did touch it, and there is nothing it may have missed.
  const over = await sieve('-file:corpus.ts', '', '-file:corpus.ts');
  expect([over.tray.map((r) => [r.id, r.why]), over.trayNote]).toEqual([[['01A', 'edited 2×, read 1×'], ['01B', 'read 2×']], '']);
});

test('a path on the page stands the filter that keeps as many others as it counts; one the grammar cannot carry stands none', async () => {
  for (const { id, touches } of every) {
    for (const f of filesOf(buildFiles(id, 'claude_code', touches, every, 0)).files) {
      expect(allRows((await sieve(f.token)).listSeq)).toHaveLength(f.others + 1);
    }
  }
  const given = (path: string, tool = 'file.edit') => fileOf(tool, JSON.stringify({ file_path: path }));
  expect(['/w/Lib/a.ts', './lib/a.ts', '../lib/a.ts', '/w/a|b.ts', '/w/*.ts'].map((p) => given(p))).toEqual(['file:/w/lib/a.ts', 'file:lib/a.ts', '', '', '']);
  expect(given('/w/a.ts', 'shell.execute')).toBe('');
});

test('what a file filter says of itself', () => {
  const said = (token: string) => { const spec = parseFilter(token); return [spec.kind, spec.value, describe(spec).kind]; };
  expect(['file:Lib/Corpus.ts', '-wrote: a b.md', 'FILE:src/', 'file:*.sql', 'file:', 'file:/'].map(said)).toEqual([
    ['file', 'lib/corpus.ts', 'touched'], ['wrote', 'a b.md', 'not wrote'], ['file', 'src/', 'touched'], ['file', '*.sql', 'touched'], ['file', '', 'touched'], ['file', '', 'touched'],
  ]);
  expect(parseFilter('file:src*/a.ts')).toMatchObject({ kind: 'text', odd: true });
});

/**
 * What the page asks siftd under one list, each as it is asked and as the page then has it. `n` counts the asks: siftd's
 * answer to the first is of the list before, and no answer to a later one may be touched by it.
 */
const FILE = parseFilter('file:a.ts') as FileSpec;
const QUESTIONS: Record<string, { of: (url: string) => boolean; says: (n: number) => unknown; ask: () => Promise<unknown>; now: (answer: unknown) => unknown; is: (n: number) => unknown }> = {
  'the files offered for a draft': { of: (url) => url.includes('view=files'), says: (n) => ({ results: [{ name: `a-${n}.ts`, ids: ['01A'] }] }), ask: () => askNames('file:a'), now: () => fileHints('file:a', corpusNow()!, () => true).map((h) => h.value), is: (n) => [`a-${n}.ts`] },
  'what each did to a file': { of: (url) => url.includes('touched&file='), says: (n) => ({ conversations: [{ id: '01A', touched: { r: n, files: 1, path: '/a.ts' } }] }), ask: () => touching(FILE), now: () => touchLines(FILE, [conversationNow('01A')!]).map((q) => q.hit), is: (n) => [`read ${n}×`] },
  'who names no file': { of: (url) => url.includes('files_recorded'), says: (n) => ({ conversations: [{ id: `x${n}` }] }), ask: () => touching(FILE), now: () => ['x1', 'x2', 'x3'].filter(namesNoFile), is: (n) => [`x${n}`] },
  'the calls on a file': { of: (url) => url.includes('/01A/files'), says: (n) => ({ files: [{ calls: [{ event_id: `E${n}`, turn: 0, ordinal: 0, op: 'e' }] }] }), ask: () => callsOn('01A', FILE), now: (a) => (a as Awaited<ReturnType<typeof callsOn>>).moments.map((m) => m.event), is: (n) => [`E${n}`] },
  'who says a word': { of: (url) => url.includes('search='), says: (n) => ({ conversations: [{ id: `x${n}` }] }), ask: () => matching('sqlite*'), now: (a) => [...a as Set<string>], is: (n) => [`x${n}`] },
  'who is near a meaning': { of: (url) => url.includes('mode=auto'), says: (n) => ({ results: [{ conversation_id: `x${n}` }] }), ask: () => nearTo('a meaning'), now: (a) => (a as Awaited<ReturnType<typeof nearTo>>).ids, is: (n) => [`x${n}`] },
  'who says a word best': { of: (url) => url.includes('mode=fts&view=conversations'), says: (n) => ({ results: [{ conversation_id: `x${n}` }] }), ask: () => bestOf('sqlite*'), now: (a) => (a as Awaited<ReturnType<typeof bestOf>>).ids, is: (n) => [`x${n}`] },
  'where a word is in one': { of: (url) => url.includes('view=hits'), says: (n) => ({ results: [{ event_id: `E${n}`, turn_index: 0, kind: 'prompt' }] }), ask: () => soughtIn('01A', 'sqlite*'), now: (a) => (a as Awaited<ReturnType<typeof soughtIn>>).moments.map((m) => m.event), is: (n) => [`E${n}`] },
};
const ORDERS = [['comes', 'before'], ['comes', 'after'], ['fails', 'before'], ['fails', 'after']] as const;

for (const [name, q] of Object.entries(QUESTIONS)) {
  test.each(ORDERS)(`${name}: an answer asked for under the list before %s %s the new one's, and is not the page's`, async (does, when) => {
    const gates: PromiseWithResolvers<void>[] = [];
    let asks = 0;
    globalThis.fetch = (async (input: Request) => {
      if (!q.of(input.url)) return Response.json({ results: [], conversations: [], files: [] });
      const n = ++asks, gate = Promise.withResolvers<void>(); gates.push(gate);
      await gate.promise;
      return Response.json(q.says(n));
    }) as unknown as typeof fetch;
    const reaches = async (n: number) => { while (asks < n) await Bun.sleep(0); };
    const letGo = async (n: number, fails = false) => { const gate = gates[n - 1]!; if (fails) gate.reject(new TypeError('lost')); else gate.resolve(); };
    const old = q.ask().catch(() => 'lost'); await reaches(1);
    // Another list is shown, and the same is asked of siftd again.
    dropConversations(['01D']);
    const anew = q.ask(); await reaches(2);
    const landed = namesLanded();
    if (when === 'before') { await letGo(1, does === 'fails'); await old; await letGo(2); } else { await letGo(2); await anew; expect(q.now(await anew)).toEqual(q.is(2)); await letGo(1, does === 'fails'); await old; }
    const answer = await anew; await Bun.sleep(0);
    expect(q.now(answer)).toEqual(q.is(2));
    // It has not put the new one out of its place either: nobody asks a third time, and what came late was no news.
    expect([q.now(await q.ask()), asks, namesLanded() - landed]).toEqual([q.is(2), 2, name === 'the files offered for a draft' ? 1 : 0]);
  });
}

test('one that fails is asked again, and counts as no news', async () => {
  let asks = 0;
  globalThis.fetch = (async () => (++asks === 1 ? Response.json({}, { status: 503 }) : Response.json({ results: [{ name: 'a.ts', ids: ['01A'] }] }))) as unknown as typeof fetch;
  const landed = namesLanded();
  await askNames('file:a');
  expect([namesLanded() - landed, asks]).toEqual([0, 1]);
  await askNames('file:a'); await askNames('file:a');
  expect([namesLanded() - landed, asks]).toEqual([1, 2]);
});
