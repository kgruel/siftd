// What this page writes, and the lists that were read before it. siftd takes a tag, a project or an erasure, and then an
// answer comes that was asked for earlier; or one had come already, and waits until no hand is on the list.
//
// A trace is a line of steps, and `play` plays it against a siftd that holds the truth and answers when it is told to. After
// every step the rules below are looked at, not what the page's own bookkeeping would say. A trace that fails is named:
// to play it alone, TRACE='open | read | tag +read | take' bun test tests/writes.test.ts
import { afterEach, expect, test } from 'bun:test';
import { conversationNow, corpusNow, dropConversations, findConversation, loadCorpus, oreOf, pourNews, putTag, rowSince, seedCorpus, sifted, takeEdition } from '../lib/corpus';
import { configure, getJson, postJson } from '../lib/http';
import { sayProject } from '../lib/project';
import { dropReader, makeReader, tag, transcript } from '../lib/reader';
import { encodeRows } from '../tools/columns';
import { wireRow } from './fixtures';

const none = undefined as never, NOW = Date.parse('2026-11-28T12:00:00Z');
const encoded = new Map<string, string>();
/** The rows as siftd's columns: its encoder is a program of its own, so what it said of the same rows is kept. */
function columns(rows: Record<string, unknown>[]): string {
  const key = JSON.stringify(rows);
  if (!encoded.has(key)) encoded.set(key, encodeRows(rows));
  return encoded.get(key)!;
}

/** `p` is in the project siftd, whose tag `client` comes with it; `review` is its own. With the project `bare` comes none. */
interface World { rows: Map<string, string[]>; project: string; version: number }
const PROJECTS: Record<string, string> = { siftd: 'client', home: 'house', bare: '' };

type Hold = 'head' | 'body';
interface Held { of: 'list' | 'conversation' | 'reply'; go: () => void; lose: () => void }

function siftd() {
  const world: World = { rows: new Map([['p', ['client', 'review']], ['q', []]]), project: 'siftd', version: 1 };
  const held: Held[] = [], holds: { list: Hold[]; conversation: Hold[]; reply: Hold[] } = { list: [], conversation: [], reply: [] };
  const s = { world, held, holds, reads: 0, lists: 0, open: 0, most: 0, refuses: false, failing: 0, late: false, came: Promise.withResolvers<void>() };
  const change = (id: string, name: string, on: boolean) => { const has = world.rows.get(id)!; world.rows.set(id, on ? [...new Set([...has, name])].sort() : has.filter((t) => t !== name)); world.version++; };
  const move = (to: string) => { change('p', PROJECTS[world.project]!, false); world.project = to; if (PROJECTS[to]) change('p', PROJECTS[to], true); };
  const list = () => columns([...world.rows].map(([id, tags]) => wireRow({ id, tags, project: id === 'p' ? world.project : 'siftd' })));
  const wait = (of: Held['of']) => { const gate = Promise.withResolvers<void>(); held.push({ of, go: gate.resolve, lose: () => gate.reject(new TypeError('the connection was lost')) }); s.came.resolve(); s.came = Promise.withResolvers(); return gate.promise; };
  globalThis.fetch = (async (request: Request) => {
    const { pathname, searchParams: q } = new URL(request.url);
    if (request.method === 'POST') {
      if (s.refuses) return Response.json({ error: 'not yours' }, { status: 403 });
      const body = await request.json() as { action: string; tags: string[]; project: string; entity_id: string };
      if (pathname === '/api/v1/tag') { change(body.entity_id === 'q' ? 'q' : 'p', body.tags[0]!, body.action === 'apply'); if (holds.reply.shift()) await wait('reply'); return Response.json({ results: [{ status: 'applied' }] }); }
      move(body.project);
      return Response.json({ moved: 1 });
    }
    if (pathname === '/api/v1/live') return Response.json({ live: false });
    // It goes by another name as well.
    if (pathname === '/api/v1/conversations/p' || pathname === '/api/v1/conversations/alias') {
      s.reads++;
      if (s.failing > 0) { s.failing--; return Response.json({ error: 'busy' }, { status: 503 }); }
      if (!world.rows.has('p')) return Response.json({ error: 'not found' }, { status: 404 });
      const said = { id: 'p', project: world.project, tags: world.rows.get('p')!, project_tags: [PROJECTS[world.project]!].filter(Boolean), turns: [] };
      if (holds.conversation.shift()) await wait('conversation');
      return Response.json({ conversation: said });
    }
    if (pathname !== '/api/v1/conversations' || q.get('shape') !== 'columns') throw new Error(`not asked for here: ${pathname}`);
    s.lists++; s.most = Math.max(s.most, ++s.open);
    // What it says is what held when it was asked, or, as `late`, when it answers: either may be.
    const early = [list(), `"${world.version}"`] as const, hold = holds.list.shift();
    try {
      if (hold === 'head') await wait('list');
      if (s.failing > 0) { s.failing--; return Response.json({ error: 'busy' }, { status: 503 }); }
      const [body, etag] = s.late ? [list(), `"${world.version}"`] : early;
      if (hold !== 'body') return new Response(body, { headers: { etag } });
      return new Response(new ReadableStream({ async pull(to) { try { await wait('list'); to.enqueue(Buffer.from(body)); to.close(); } catch (e) { to.error(e); } } }, { highWaterMark: 0 }), { headers: { etag } });
    } finally { s.open--; }
  }) as unknown as typeof fetch;
  const holding = (of: Held['of']) => held.filter((h) => h.of === of).length;
  return Object.assign(s, {
    change, move, holding,
    /** Once as many of these are held back. */
    async isHeld(of: Held['of'], n = 1): Promise<void> { while (holding(of) < n) await s.came.promise; },
    /** The one that has been held the longest, and holds no more. */
    first: (of: Held['of']): Held => held.splice(held.findIndex((h) => h.of === of), 1)[0]!,
  });
}

const real = globalThis.fetch;
let last: ReturnType<typeof siftd> | null = null;
/** A siftd, and a page that knows nothing. What a trace that failed left on its way is lost first, or the next would wait for it. */
async function anew(): Promise<ReturnType<typeof siftd>> {
  configure('http://siftd.test');
  if (last) { for (const of of ['list', 'conversation', 'reply'] as const) last.holds[of].length = 0; for (const h of last.held.splice(0)) h.lose(); await pourNews().catch(() => {}); }
  seedCorpus(null); dropReader(['p']);
  return last = siftd();
}
afterEach(async () => { await anew(); globalThis.fetch = real; configure(''); });

/** The page after a step: whose tags are what, by the row, by the open conversation and by the filters. */
const rowTags = (): string[] => [...conversationNow('p')!.tags].sort();
const read = async () => await transcript(['p', '', 0, 8, 'UTC', '', '', '', 0] as never, none, none, none);
const readerTags = async (): Promise<string[]> => (await read()).tags.map((t) => t.name).sort();
/** What its head says of its project: which that is, and which of its tags come with it. */
const readerProject = async (): Promise<[string, string[]]> => { const { workspace, tags } = await read(); return [workspace, tags.filter((t) => t.given).map((t) => t.name)]; };
const keptBy = async (name: string): Promise<string[]> => (await sifted(`tag:=${name}`, '', NOW, 'UTC')).kept.map((c) => c.id);

async function play(trace: string): Promise<void> {
  const s = await anew(), { world } = s;
  /** What siftd has taken from this page, by tag, until somebody else touches the same; and what somebody else has touched. */
  const own = new Map<string, boolean>(), theirs = new Set<string>(), erased = new Set<string>();
  let polls = 1, overtaken = 0, sound = true, opened = false, news = await pourNews();
  /** What is on its way: the list, the open conversation, and siftd's reply to a tag. */
  let list: Promise<unknown> = Promise.resolve(), reading: Promise<string[]> = Promise.resolve([]), sending: Promise<unknown> = Promise.resolve();
  const poll = () => { polls++; sound = true; return list = pourNews().then((said) => { news = said; }); };
  const shown = () => news.shown;
  const steps = trace.split(' | ');

  const look = async (at: number, quiet = false) => {
    const where = `${steps.slice(0, at + 1).join(' | ')}${quiet ? ' | (quiet)' : ''}`, row = rowTags();
    // Nothing siftd has taken from the page is undone, and nothing it refused is done.
    for (const [name, on] of own) expect([where, name, row.includes(name)]).toEqual([where, name, on]);
    expect([where, corpusNow()!.filter((c) => erased.has(c.id)).map((c) => c.id)]).toEqual([where, []]);
    // Its row, the open conversation and the filters say the same; of what somebody else did the open one may have heard before the list.
    const but = (names: string[]) => names.filter((name) => quiet || !theirs.has(name));
    if (opened && s.holding('conversation') === 0) expect([where, but(await readerTags())]).toEqual([where, but(row)]);
    for (const name of ['read', 'review', 'client', 'house', 'seen']) expect([where, name, await keptBy(name)]).toEqual([where, name, row.includes(name) ? ['p'] : []]);
    // One list is asked for at a time: once each time it is wanted, and once more where a write came between, however many did.
    expect([where, s.most, s.lists <= polls + overtaken]).toEqual([where, 1, true]);
    if (!quiet) return;
    expect([where, row, corpusNow()!.map((c) => c.id).sort()]).toEqual([where, world.rows.get('p')!, [...world.rows.keys()].sort()]);
    expect([where, conversationNow('p')!.name]).toEqual([where, world.project]);
    if (opened) expect([where, await readerProject()]).toEqual([where, [world.project, row.filter((t) => t === PROJECTS[world.project])]]);
  };
  await look(-1);

  for (const [at, step] of steps.entries()) {
    const [does, what = ''] = step.split(' '), name = what.slice(1), on = what.startsWith('+');
    const wrote = () => { if (s.holding('list') > 0 && sound) { overtaken++; sound = false; } };
    switch (does) {
      case 'open': opened = true; await readerTags(); break;
      case 'opening': opened = true; s.holds.conversation.push('head'); reading = readerTags(); await s.isHeld('conversation'); break;
      // The list is asked for: and answers; or is on its way, its head or its body; the held one goes on, or is lost.
      case 'read': await poll(); break;
      // The body of a list the page knows by its name is never read: for that one, something was written to the index.
      case 'ask': case 'send': if (does === 'send') world.version++; s.holds.list.push(does === 'ask' ? 'head' : 'body'); void poll(); await s.isHeld('list'); break;
      case 'answer': case 'lose': {
        const one = s.first(what === 'reader' ? 'conversation' : 'list');
        // The ask after it is held in its turn.
        if (what === 'held') s.holds.list.push('head');
        if (does === 'answer') one.go(); else one.lose();
        // Who asked for it before the write is told of it as well.
        if (what === 'reader') for (const [name, on] of own) expect([trace, name, (await reading).includes(name)]).toEqual([trace, name, on]);
        await (what === 'reader' ? reading : what === 'held' ? s.isHeld('list') : list);
        break;
      }
      case 'late': s.late = true; break;
      case 'busy': s.failing = 1; break;
      case 'take': takeEdition(news.newest); break;
      // Another program changes it, and siftd takes one more in.
      case 'other': own.delete(name); theirs.add(name); s.change('p', name, on); world.rows.set('new', []); break;
      // Another program puts it in another project, and the tag of that one comes with it.
      case 'moved': for (const t of Object.values(PROJECTS)) { own.delete(t); theirs.add(t); } s.move(what); break;
      case 'tag': wrote(); expect(await tag(['p', name, on ? 'apply' : 'remove'], none, none, none)).toEqual({ ok: true, error: '' }); own.set(name, on); break;
      // siftd has done it, and its reply is on its way; then it comes.
      case 'sending': s.holds.reply.push('head'); own.set(name, on); sending = tag(['p', name, on ? 'apply' : 'remove'], none, none, none); await s.isHeld('reply'); own.delete(name); break;
      case 'told': wrote(); s.first('reply').go(); await sending; break;
      case 'refused': s.refuses = true; own.set(name, !on); expect((await tag(['p', name, on ? 'apply' : 'remove'], none, none, none)).ok).toBe(false); s.refuses = false; break;
      case 'erase': wrote(); world.rows.delete('q'); world.version++; dropConversations(['q']); erased.add('q'); break;
      default: throw new Error(`no such step: ${step}`);
    }
    await look(at);
  }
  // Then nothing is written any more: the next list is siftd's, whole, and everything agrees with it.
  s.failing = 0;
  await poll(); takeEdition(news.newest); await look(steps.length, true);
  expect([trace, shown() > 0]).toEqual([trace, true]);
}

/** Where the list is that was asked for before the write, and what comes of it after. */
const OLD: Record<string, [before: string[], after: string[]]> = {
  'waits': [['read'], ['take']],
  'is on its way': [['ask'], ['answer', 'take']],
  'is half here': [['send'], ['answer', 'take']],
  'is half here, and siftd refuses the next': [['send'], ['busy', 'answer', 'take']],
  'is lost': [['ask'], ['lose', 'take']],
  'waits, and another is on its way': [['read', 'ask'], ['take', 'answer', 'take']],
  'is there, and nothing else': [[], ['take']],
};
const WRITES = ['tag +read', 'tag -review', 'tag -client', 'refused +read', 'refused -review', 'erase q'];
/** The open conversation: not read, read before all, or on its way at the write, and there before the list or after it. */
const READER: [first: string[], just: string[], then: string[]][] = [[[], [], []], [['open'], [], []], [[], ['opening'], ['answer reader']]];
/** Somebody else's edit: none; one that the older list has and the open conversation does not; one after the write, and one that undoes it; and another project, before and after. */
const OTHERS: [before: string[], after: (write: string) => string[]][] = [
  [[], () => []], [['moved home'], () => []], [[], () => ['moved home']], [['other +seen'], () => []], [[], () => ['other +seen']], [[], (write) => (/^tag [+-]/.test(write) ? [`other ${write[4] === '+' ? '-' : '+'}${write.slice(5)}`] : [])],
];

function* traces(old: string, write: string): Generator<string> {
  const [before, after] = OLD[old]!, seen = new Set<string>();
  for (const [first, just, then] of READER) for (const [had, has] of OTHERS) for (const late of [[], ['late']]) for (const readerLast of [false, true]) {
    const trace = [...first, ...had, ...before, ...just, write, ...late, ...has(write), ...(readerLast ? [...after, ...then] : [...then, ...after])].join(' | ');
    if (!seen.has(trace)) { seen.add(trace); yield trace; }
  }
}

if (process.env.TRACE) test(process.env.TRACE, () => play(process.env.TRACE!));
else {
  for (const old of Object.keys(OLD)) {
    test.each(WRITES)(`an older list ${old}, and siftd is told: %s`, async (write) => { for (const trace of traces(old, write)) await play(trace); }, 30_000);
  }

  test.each([
    // A read, the one after it, and three writes across the two.
    'open | ask | tag +read | answer held | tag -review | tag +seen | answer | take',
    'open | ask | tag +read | lose held | tag -read | lose | take',
    'read | ask | tag +read | answer held | erase q | answer | tag -read | take',
    // What was put on is taken off again, also by somebody else, under one list and the next.
    'open | tag +read | read | tag -read | take | other +read | read | take | tag -read',
    'open | read | other +seen | tag +read | read | take | other -read | read | take',
    // Somebody else undoes it before siftd's reply has come, and a list that waits says so already; or the one shown does.
    'open | sending +read | other -read | read | told | take',
    'open | sending +read | other -read | read | take | told',
    // A list that was asked for before the conversation, and has heard more: the next one says it is still so.
    'ask | open | other +seen | late | answer | take',
  ])('writes that follow one another: %s', (trace) => play(trace));

  test('a tag that meets no older list asks for none, and one that does waits for none', async () => {
    const s = await anew();
    await pourNews();
    await tag(['p', 'read', 'apply'], none, none, none);
    expect(s.lists).toBe(1);
    s.holds.list.push('head'); const list = pourNews(); await s.isHeld('list');
    expect(await tag(['p', 'read', 'remove'], none, none, none)).toEqual({ ok: true, error: '' });
    s.first('list').go(); await list;
    expect([s.lists, s.most]).toEqual([3, 1]);
  });

  test('a list that waits keeps its rows and its count when a tag is put on, and lets them in as it would have', async () => {
    const s = await anew();
    await pourNews();
    s.world.rows.set('new', []); s.world.version++;
    const news = await pourNews();
    await tag(['p', 'read', 'apply'], none, none, none);
    expect(corpusNow()!.map((c) => c.id).sort()).toEqual(['p', 'q']);
    takeEdition(news.newest);
    expect([news.fresh, corpusNow()!.map((c) => c.id).sort(), rowTags()]).toEqual([1, ['new', 'p', 'q'], ['client', 'read', 'review']]);
  });

  test('the first list, overtaken by one write after another, is still the first list', async () => {
    const s = await anew();
    s.holds.list.push('head', 'head'); const first = pourNews(), all = loadCorpus();
    for (const name of ['read', 'seen']) { await s.isHeld('list'); await tag(['p', name, 'apply'], none, none, none); s.first('list').go(); }
    expect([(await first).trouble, (await all).length, rowTags()]).toEqual(['', 2, ['client', 'read', 'review', 'seen']]);
  });

  test('what was read of a conversation after the list came stands, until a later list is shown', async () => {
    const s = await anew();
    await pourNews();
    s.change('p', 'seen', true);
    expect([await readerTags(), await readerTags(), rowTags(), s.reads]).toEqual([['client', 'review', 'seen'], ['client', 'review', 'seen'], ['client', 'review'], 1]);
    s.change('p', 'review', false);
    takeEdition((await pourNews()).newest);
    expect([await readerTags(), rowTags()]).toEqual([['client', 'seen'], ['client', 'seen']]);
  });

  test('a conversation is read again once a later list says other than it, once a list, and not for what this page wrote', async () => {
    const s = await anew(), take = async () => { takeEdition((await pourNews()).newest); await read(); await read(); };
    await pourNews(); await read(); await read();
    await tag(['p', 'read', 'apply'], none, none, none); await take();
    s.world.rows.set('new', []); s.world.version++; await take();
    expect(s.reads).toBe(1);
    s.change('p', 'seen', true); await take(); await take();
    expect([s.reads, await readerTags()]).toEqual([2, ['client', 'read', 'review', 'seen']]);
    // Where siftd does not answer, what was read stays, and it is asked again the next time.
    s.move('home'); await pourNews().then((news) => takeEdition(news.newest)); s.failing = 2;
    expect([await readerProject(), await readerProject(), s.reads]).toEqual([['siftd', ['client']], ['siftd', ['client']], 4]);
    expect([await readerProject(), s.reads]).toEqual([['home', ['house']], 5]);
    // As many tags as before, and another; and the same tags in another project.
    s.change('p', 'seen', false); s.change('p', 'kept', true); await take();
    expect([s.reads, await readerTags()]).toEqual([6, ['house', 'kept', 'read', 'review']]);
    await tag(['p', 'house', 'remove'], none, none, none); await take();
    s.move('bare'); await take();
    expect([s.reads, await readerProject(), await readerTags()]).toEqual([7, ['bare', []], ['kept', 'read', 'review']]);
  });

  test('one that was on its way when a later list was shown is outdated when it comes, for all who wait for it, and asked for once more', async () => {
    for (const fails of [false, true]) {
      const s = await anew();
      await pourNews();
      s.holds.conversation.push('head'); const first = readerProject(); await s.isHeld('conversation');
      s.move('home'); takeEdition((await pourNews()).newest);
      const later = readerProject();
      if (fails) s.failing = 1;
      s.first('conversation').go();
      const is = fails ? ['siftd', ['client']] : ['home', ['house']];
      expect([await first, await later, s.reads]).toEqual([is, is, 2]);
      expect([await readerProject(), s.reads]).toEqual([['home', ['house']], fails ? 3 : 2]);
    }
  });

  /** A reader of its own: the page's looks at the board for a name the list does not know, and that has one first answer in all these files. */
  const byAnyName = () => {
    const nowhere = async () => ({ moments: [], words: [], best: -1, all: true, near: false });
    const reader = makeReader({ getJson, getFile: none, postJson, findConversation, putTag, rowSince, oreOf, soughtIn: nowhere, passageIn: nowhere });
    return Object.assign(async (id: string) => ((await reader.base(id)).tags as string[]).slice().sort(), { reader });
  };

  test('two names of one conversation are read again once, whichever is asked for first', async () => {
    for (const names of [['p', 'alias'], ['alias', 'p']]) {
      const s = await anew(), tags = byAnyName();
      await pourNews(); await tags('alias');
      s.move('home'); takeEdition((await pourNews()).newest);
      expect([await tags(names[0]!), await tags(names[1]!), await tags(names[0]!), s.reads]).toEqual([['house', 'review'], ['house', 'review'], ['house', 'review'], 2]);
    }
  });

  test('what this page writes is there by every name, and what is erased is gone by every name', async () => {
    for (const names of [['p', 'alias'], ['alias', 'p']]) for (const said of names) {
      const s = await anew(), tags = byAnyName(), { reader } = tags;
      await pourNews(); for (const name of names) await tags(name);
      expect((await reader.tag([said, 'read', 'apply'], none, none, none)).ok).toBe(true);
      expect([await tags('p'), await tags('alias'), rowTags()]).toEqual(Array(3).fill(['client', 'read', 'review']));
      const reads = s.reads;
      s.world.rows.delete('p'); dropConversations(['p']); reader.drop(['p']);
      expect([await tags('p').catch(() => 'gone'), await tags('alias').catch(() => 'gone'), s.reads - reads]).toEqual(['gone', 'gone', 2]);
    }
  });

  test.each(['a tag', 'an erasure', 'more of its log'])('one that is on its way by another name does not undo %s when it comes, by either name', async (what) => {
    for (const known of [false, true]) for (const id of ['p', 'q']) {
      const s = await anew(), tags = byAnyName(), { reader } = tags, is = (name: string) => tags(name).catch(() => ['gone']);
      await pourNews(); if (known) await tags('p');
      s.holds.conversation.push('head'); const before = is('alias'); await s.isHeld('conversation');
      const reads = s.reads;
      if (what === 'a tag') await reader.tag([id, 'read', 'apply'], none, none, none);
      else if (what === 'an erasure') { s.world.rows.delete(id); dropConversations([id]); reader.drop([id]); }
      else { if (id === 'p') s.change('p', 'seen', true); reader.forget(id); }
      const after = is('alias'); s.first('conversation').go();
      const now = id === 'q' ? ['client', 'review'] : { 'a tag': ['client', 'read', 'review'], 'an erasure': ['gone'], 'more of its log': ['client', 'review', 'seen'] }[what]!;
      expect([known, id, await before, await after, await is('p'), await is('alias')]).toEqual([known, id, now, now, now, now]);
      // What became of another is no reason to ask for it again.
      if (id === 'q') expect(s.reads).toBe(reads);
    }
  });

  test('one that was asked for by another name is as old as that ask, by either name', async () => {
    const s = await anew(), tags = byAnyName();
    await pourNews();
    s.holds.conversation.push('head'); const old = tags('alias'); await s.isHeld('conversation');
    s.change('p', 'seen', true);
    const news = await pourNews();
    s.first('conversation').go(); await old;
    takeEdition(news.newest);
    expect([await tags('p'), await tags('alias'), rowTags()]).toEqual(Array(3).fill(['client', 'review', 'seen']));
  });

  test('while a hand is on the list, what somebody else took off again stays as this page put it, until the list is taken', async () => {
    const s = await anew(), says = async () => [rowTags().includes('read'), (await readerTags()).includes('read')];
    await pourNews(); await read();
    s.holds.reply.push('head'); const sent = tag(['p', 'read', 'apply'], none, none, none); await s.isHeld('reply');
    s.change('p', 'read', false); await pourNews();
    s.first('reply').go(); await sent;
    const news = await pourNews(); await pourNews();
    expect(await says()).toEqual([true, true]);
    takeEdition(news.newest);
    expect(await says()).toEqual([false, false]);
  });

  /** A project is said of `p` while the list stands so; then what the page shows, the view having taken nothing. */
  const say = () => sayProject(['p', 1, 'home', 'it'], none, none, none);
  const isHome = async () => { expect([conversationNow('p')!.name, rowTags(), await readerTags(), await keptBy('house')]).toEqual(['home', ['house', 'review'], ['house', 'review'], ['p']]); };

  test.each(['waits', 'is on its way', 'is lost', 'says nothing new'])('a project is shown at once, whoever\'s hand is on the list, and an older list that %s does not undo it', async (old) => {
    const s = await anew();
    await pourNews(); await readerTags();
    if (old !== 'says nothing new') { s.world.rows.set('new', []); s.world.version++; }
    let list: Promise<unknown> = Promise.resolve();
    if (old === 'waits') await pourNews();
    else { s.holds.list.push('head'); list = pourNews(); await s.isHeld('list'); }
    const said = say();
    while (s.world.project !== 'home') await Bun.sleep(0);
    for (const h of s.held) { if (old === 'is lost') h.lose(); else h.go(); }
    expect(await said).toMatchObject({ error: '', said: 'It is in home now.' });
    await list; await isHome();
    expect([s.lists, s.most]).toEqual([3, 1]);
  });

  test('a project that siftd has taken is said so though the list does not come, and is shown with the first that does', async () => {
    const s = await anew();
    await pourNews(); await readerTags();
    // One that waits is of before it as well, and does not come up in its place.
    s.world.rows.set('early', []); s.world.version++;
    const before = await pourNews();
    s.failing = 1;
    expect(await say()).toMatchObject({ error: '', said: 'It is in home now.' });
    takeEdition(before.newest);
    expect([conversationNow('p')!.name, corpusNow()!.length]).toEqual(['siftd', 2]);
    const news = await pourNews();
    await isHome();
    expect([news.newest, news.fresh]).toEqual([news.shown, 0]);
    // And once only: the next one waits for the view again.
    s.world.rows.set('new', []); s.world.version++;
    expect((await pourNews()).fresh).toBe(1);
    expect(corpusNow()!.map((c) => c.id).sort()).toEqual(['early', 'p', 'q']);
  });
}
