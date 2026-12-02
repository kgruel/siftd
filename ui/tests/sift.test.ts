import { afterEach, beforeEach, describe as group, expect, test } from 'bun:test';
import {
  configure, findConversation, ftsQuery, loadCorpus, plainPassage, postJson, seedCorpus, setTags, sifted, toConversation, toQuote, type Conversation,
} from '../lib/corpus';
import { hintsFor, level, pct, readDraft, sift, quotes } from '../lib/sift';
import { targetsFor } from '../lib/field/store';

const at = (iso: string) => Date.parse(iso);
const NOW = at('2026-11-28T12:00:00Z');

/** server.ts's five, as the corpus keeps them, with harnesses. */
const raw = [
  { id: '01A', workspace: '/home/ada/code/siftd', model: 'claude-fable-5-2', harness: 'claude_code', started_at: '2026-11-20T10:00:00Z', prompts: 3, tokens: 12_000_000, cost: 9.5, tags: ['review'], opening: 'Review the sqlite migration before we merge it.' },
  { id: '01B', workspace: '/home/ada/code/siftd', model: 'gpt-6.2-astra', harness: 'codex_cli', started_at: '2026-11-19T09:00:00Z', prompts: 1, tokens: 800_000, cost: 0.4, tags: [], opening: 'Rename the adapter interface.' },
  { id: '01C', workspace: '/home/ada/code/portal', model: 'claude-opus-5-5', harness: 'claude_code', started_at: '2026-11-18T09:00:00Z', prompts: 5, tokens: 30_000_000, cost: 22, tags: [], opening: 'Draw the reading room for the portal.' },
  { id: '01D', workspace: '/home/ada/code/portal', model: 'gemini-4-neon', harness: 'antigravity_cli', started_at: '2026-11-17T09:00:00Z', prompts: 2, tokens: 400_000, cost: null, tags: [], opening: 'Does the sqlite cache survive a restart?' },
  { id: '01E', workspace: '/home/ada/code/archive', model: 'gpt-6.2-astra', harness: 'codex_cli', started_at: '2026-11-16T09:00:00Z', prompts: 0, preamble: true, tokens: 90_000, cost: 0.1, tags: [] },
];
const five = () => raw.map(toConversation);

type Args = Parameters<typeof sift>[0];
const ask = (over: Partial<{ stack: string; draft: string; tray: string; limit: number; arrange: string; openId: string; width: number; height: number; offset: number; folds: string }> = {}) => {
  const a = { stack: '', draft: '', tray: '', limit: 120, arrange: 'when', openId: '', width: 1440, height: 900, offset: 0, folds: '', ...over };
  const args: Args = [a.stack, a.draft, a.tray, a.limit, a.arrange, a.openId, a.width, a.height, a.offset, a.folds, NOW];
  return sift(args, {} as never, {} as never) as Promise<Awaited<ReturnType<typeof sift>>>;
};

// The network, stubbed: the full-text search answers from the five, or fails.
const realFetch = globalThis.fetch;
let asked: string[] = [];
let searchFails = false;
function stubFetch() {
  asked = [];
  globalThis.fetch = (async (input: Request | string) => {
    const url = new URL(typeof input === 'string' ? input : input.url);
    asked.push(url.pathname + url.search);
    if (url.pathname === '/api/v1/conversations' && url.searchParams.has('search')) {
      if (searchFails) return Response.json({ error: 'fts5: syntax error' }, { status: 500 });
      const terms = [...url.searchParams.get('search')!.matchAll(/"([^"]+)"/g)].map((m) => m[1]!.toLowerCase());
      const hits = raw.filter((c) => terms.every((t) => (c.opening ?? '').toLowerCase().includes(t)));
      return Response.json({ conversations: hits.map((c) => ({ id: c.id })) });
    }
    if (url.pathname === '/api/v1/conversations') return Response.json({ conversations: [...raw].reverse() });
    if (url.pathname === '/api/v1/search') {
      return Response.json({ results: [{ conversation_id: '01A', best_excerpt: 'Review the >>>sqlite<<< migration before we merge it.' }] });
    }
    if (url.pathname === '/api/v1/tags') return Response.json({ error: 'that tag is reserved' }, { status: 409 });
    return new Response('', { status: 404 });
  }) as typeof fetch;
}

beforeEach(() => {
  configure('http://siftd.test');
  searchFails = false;
  stubFetch();
  seedCorpus(five());
});
afterEach(() => {
  globalThis.fetch = realFetch;
  seedCorpus(null);
});

group('the corpus', () => {
  test('an entry as the sieve keeps it: harness, lab, ore', () => {
    const [a, , , d, e] = five();
    expect(a).toMatchObject({ name: 'siftd', vendor: 'anthropic', ore: 'ore.clay', harness: 'claude_code', turns: 3 });
    expect(d).toMatchObject({ vendor: 'google', ore: 'ore.lapis', cost: null });
    expect(e).toMatchObject({ vendor: 'openai', ore: 'ore.jade', opening: '', turns: 1 });
    // A server that predates visible=harness says nothing of it.
    expect(toConversation({ id: 'x', model: 'kimi-k2' })).toMatchObject({ harness: 'unknown', vendor: 'moonshot', ore: 'ore.slate', name: 'unknown', at: 0 });
  });

  test('loaded once, newest first, asking for the opening and the harness; a failure is not kept', async () => {
    seedCorpus(null);
    const list = await loadCorpus();
    expect(list.map((c) => c.id)).toEqual(['01A', '01B', '01C', '01D', '01E']);
    expect(asked).toEqual(['/api/v1/conversations?n=1000000&visible=opening,harness,lineage,timing,economy&omit=token_coverage']);
    await loadCorpus();
    expect(asked).toHaveLength(1);
    expect((await findConversation('01C'))?.workspace).toBe('/home/ada/code/portal');
    expect(await findConversation('nope')).toBeUndefined();

    seedCorpus(null);
    globalThis.fetch = (async () => new Response('', { status: 503 })) as unknown as typeof fetch;
    await expect(loadCorpus()).rejects.toThrow('siftd answered 503 for /api/v1/conversations');
    stubFetch();
    expect(await loadCorpus()).toHaveLength(5);
  });

  test('a refused POST says what the server said', async () => {
    await expect(postJson('/api/v1/tags', { name: 'x' })).rejects.toThrow('that tag is reserved');
    await expect(postJson('/api/v1/nowhere', {})).rejects.toThrow('siftd answered 404 for /api/v1/nowhere');
  });

  test('a tag write is seen by the next sift', async () => {
    expect((await ask({ stack: '#urgent' })).kept).toBe(0);
    setTags('01B', ['urgent']);
    const after = await ask({ stack: '#urgent' });
    expect(after.kept).toBe(1);
    expect(after.rows[0]!.tags).toEqual(['urgent']);
  });
});

group('sifted', () => {
  test('bands: the first mesh that holds each and where its catch goes when lifted', async () => {
    const s = await sifted('ws:siftd|by:openai', '', NOW, 0);
    expect(s.tokens).toEqual(['ws:siftd', 'by:openai']);
    expect(s.committed).toBe(2);
    expect(s.band).toEqual([1, 2, 0, 0, 0]);
    expect(s.held).toEqual([3, 1]);
    expect(s.kept.map((c) => c.id)).toEqual(['01B']);
    const sieve = await ask({ stack: 'ws:siftd|by:openai' });
    expect(sieve.meshes.slice(0, 2).map((m) => m.liftNote)).toEqual([
      'Lift it out: 1 to the pan, 2 to by:openai',
      'Lift it out: 1 to the pan',
    ]);
  });

  test('the draft counts as a mesh, after the committed ones', async () => {
    const s = await sifted('ws:portal', '  via:anti ', NOW, 0);
    expect(s.tokens).toEqual(['ws:portal', 'via:anti']);
    expect(s.committed).toBe(1);
    expect(s.band).toEqual([0, 0, 1, 2, 0]);
  });

  test('a text mesh asks the server once; a failed one passes everything and says so', async () => {
    const s = await sifted('sqlite', '', NOW, 0);
    expect(s.kept.map((c) => c.id)).toEqual(['01A', '01D']);
    expect(s.failed).toEqual([false]);
    await sifted('sqlite|ws:portal', '', NOW, 0);
    expect(asked.filter((p) => p.includes('search='))).toHaveLength(1);
    expect(ftsQuery('sqlite "reading room"')).toBe('"sqlite"* "reading room"');

    searchFails = true;
    const f = await sifted('ws:portal', 'migration', NOW, 0);
    expect(f.failed).toEqual([false, true]);
    expect(f.kept.map((c) => c.id)).toEqual(['01C', '01D']);
    const sieve = await ask({ stack: 'ws:portal', draft: 'migration' });
    expect(sieve.meshes.map((m) => m.state)).toEqual(['ok', 'error']);
    searchFails = false;
    const retried = await sifted('ws:siftd', 'migration', NOW, 0);
    expect(retried.failed).toEqual([false, false]);
    expect(retried.kept.map((c) => c.id)).toEqual(['01A']);
  });

  test('on: under the viewer\'s offset', async () => {
    // In UTC-11, 01B (09:00 UTC on the 19th) began on the 18th and 01A (10:00 UTC on the 20th) on the 19th.
    expect((await sifted('2026-11-19', '', NOW, 0)).kept.map((c) => c.id)).toEqual(['01B']);
    expect((await sifted('2026-11-19', '', NOW, -660)).kept.map((c) => c.id)).toEqual(['01A']);
    expect((await sifted('2026-W47', '', NOW, 0)).kept).toHaveLength(5);
  });
});

/** The keys a shape declares, in shapes.contract's order. */
const SHAPES = {
  Sieve: ['ready', 'total', 'kept', 'drawn', 'geo', 'meshes', 'fieldSeq', 'via', 'by', 'arrange', 'bins', 'decades', 'level', 'quoted', 'rows', 'more', 'threads', 'tallyTokens', 'tallyCost', 'tallyWorkspaces', 'span', 'hints', 'trayOf', 'trayKind', 'trayValue', 'trayHeld', 'tray', 'trayMore', 'openAt', 'prevId', 'nextId', 'viaShown', 'viaMore', 'byShown', 'byMore', 'shareBar'],
  Geo: ['wide', 'width', 'height', 'hopper', 'unit', 'screen', 'panX', 'panW', 'pad', 'head', 'assayY', 'assayH', 'fieldY', 'fieldH', 'axisH', 'listY', 'railW', 'spineX', 'stripH', 'stageH', 'slotW', 'ribbonH'],
  Mesh: ['key', 'n', 'kind', 'value', 'mark', 'held', 'pass', 'grade', 'slot', 'state', 'x', 'readout', 'readLabs', 'readY', 'heldSaid', 'liftNote'],
  Decade: ['token', 'y', 'label'],
  Share: ['token', 'mark', 'name', 'count', 'pct', 'ore', 'on'],
  Bin: ['token', 'x', 'w', 'label', 'mark', 'kept', 'total', 'title'],
  Row: ['id', 'workspace', 'opening', 'when', 'model', 'via', 'viaName', 'by', 'ore', 'turns', 'tokens', 'cost', 'tags', 'why', 'fold', 'swarm', 'swarmOf', 'sum', 'child', 'ghost', 'agent', 'parentAt', 'said'],
  Hint: ['token', 'kind', 'value', 'mark', 'count'],
};
const keys = (o: object) => Object.keys(o).sort();

group('the sieve', () => {
  test('answers exactly its shape, all the way down', async () => {
    const s = await ask({ stack: 'ws:siftd', draft: 'o', tray: 'ws:siftd' });
    expect(keys(s)).toEqual([...SHAPES.Sieve].sort());
    expect(keys(s.geo)).toEqual([...SHAPES.Geo].sort());
    for (const m of s.meshes) expect(keys(m)).toEqual([...SHAPES.Mesh].sort());
    for (const d of (await ask({ arrange: 'plate' })).decades) expect(keys(d)).toEqual([...SHAPES.Decade].sort());
    for (const x of [...s.via, ...s.by]) expect(keys(x)).toEqual([...SHAPES.Share].sort());
    for (const b of s.bins) expect(keys(b)).toEqual([...SHAPES.Bin].sort());
    for (const r of [...s.rows, ...s.tray]) expect(keys(r)).toEqual([...SHAPES.Row].sort());
    expect(s.hints.length).toBeGreaterThan(0);
    for (const h of s.hints) expect(keys(h)).toEqual([...SHAPES.Hint].sort());
    expect(s.tray.length).toBeGreaterThan(0);
  });

  test('meshes: each committed one, then the slot', async () => {
    const s = await ask({ stack: 'ws:siftd|via:codex' });
    expect(s.meshes.map((m) => [m.key, m.n, m.kind, m.value, m.mark, m.held, m.pass, m.slot])).toEqual([
      ['ws:siftd', 1, 'in', 'siftd', '', 3, 2, false],
      ['via:codex', 2, 'via', 'codex', 'codex_cli', 1, 1, false],
      ['', 3, '', '', '', 0, 1, true],
    ]);
    expect(s.meshes.map((m) => m.grade)).toEqual(['medium', 'medium', 'coarse']);
    expect(s.meshes.map((m) => m.x)).toEqual([56, 56 + s.geo.unit, 56 + 2 * s.geo.unit]);
    // With no draft the slot is a slim wire, not a bay.
    expect(s.geo.panX).toBe(56 + 2 * s.geo.unit + s.geo.slotW);

    const d = await ask({ stack: 'ws:siftd', draft: ' -by:anthropic ' });
    expect(d.meshes).toHaveLength(2);
    expect(d.meshes[1]).toMatchObject({ key: '-by:anthropic', n: 2, kind: 'not by', value: 'Anthropic', mark: 'anthropic', held: 1, pass: 1, slot: true });
    // Typing a draft opens the slot to a bay's width: the pan gives up that room.
    expect(d.geo.slotW).toBe(d.geo.unit);
    expect(d.geo.panX).toBe(56 + 2 * d.geo.unit);
  });

  test('what the pan is made of', async () => {
    const s = await ask({ stack: 'via:codex_cli' });
    expect(s.via).toEqual([{ token: 'via:codex_cli', mark: 'codex_cli', name: 'Codex CLI', count: 2, pct: '100%', ore: 'ink', on: true }]);
    const all = await ask();
    expect(all.via.map((x) => [x.token, x.count, x.pct, x.ore])).toEqual([
      ['via:claude_code', 2, '40%', 'ink'], ['via:codex_cli', 2, '40%', 'ink.soft'], ['via:antigravity_cli', 1, '20%', 'ink.mute'],
    ]);
    expect(all.by.map((x) => [x.token, x.mark, x.name, x.ore, x.on])).toEqual([
      ['by:anthropic', 'anthropic', 'Anthropic', 'ore.clay', false], ['by:openai', 'openai', 'OpenAI', 'ore.jade', false], ['by:google', 'google', 'Google', 'ore.lapis', false],
    ]);
  });

  test('at most five, then other; a sliver is <1%', async () => {
    const models = ['claude-x', 'gpt-x', 'gemini-x', 'deepseek-x', 'grok-x', 'mistral-x', 'llama-x'];
    const many: Conversation[] = Array.from({ length: 300 }, (_, i) => toConversation({
      id: `m${i}`, workspace: `/w/${i % 3}`, model: models[i < 290 ? 0 : (i % 6) + 1], harness: `h${i % 7}`, started_at: new Date(NOW - i * 3_600_000).toISOString(), prompts: 1, tokens: 10,
    }));
    seedCorpus(many);
    const s = await ask();
    expect(s.by).toHaveLength(6);
    expect(s.by[0]).toMatchObject({ token: 'by:anthropic', pct: '97%' });
    expect(s.by.slice(1, 5).every((x) => x.pct === '<1%')).toBe(true);
    expect(s.by[5]).toEqual({ token: '', mark: 'unknown', name: 'other', count: s.by[5]!.count, pct: s.by[5]!.pct, ore: 'ore.slate', on: false });
    expect(s.via).toHaveLength(6);
    expect(s.via.map((x) => x.ore)).toEqual(['ink', 'ink.soft', 'ink.mute', 'ink.faint', 'ink', 'ink.soft']);
    // A harness the marks do not know keeps its own name and the unknown mark.
    expect(s.via[0]).toMatchObject({ token: 'via:h0', mark: 'unknown', name: 'h0' });
    expect(pct(0, 10)).toBe('0%');
    expect(pct(1, 3)).toBe('33%');
  });

  test('levels: rows past twelve, tall from five to twelve, slabs for a handful, the rail', async () => {
    expect(level(false, 0)).toBe('rows');
    expect(level(false, 1)).toBe('slabs');
    expect(level(false, 4)).toBe('slabs');
    expect(level(false, 5)).toBe('tall');
    expect(level(false, 12)).toBe('tall');
    expect(level(false, 13)).toBe('rows');
    expect(level(true, 3)).toBe('rail');
    expect((await ask()).level).toBe('tall');
    expect((await ask({ stack: 'ws:portal' })).level).toBe('slabs');
    expect((await ask({ openId: '01C' })).level).toBe('rail');
  });

  test('rows: the first `limit` kept, formatted; the rest counted', async () => {
    const s = await ask({ limit: 2 });
    expect(s.rows.map((r) => r.id)).toEqual(['01A', '01B']);
    expect(s.more).toBe(3);
    expect(s.rows[0]).toEqual({
      id: '01A', workspace: 'siftd', opening: 'Review the sqlite migration before we merge it.', when: '20 Nov', model: 'claude-fable-5-2',
      via: 'claude_code', viaName: 'Claude Code', by: 'anthropic', ore: 'ore.clay', turns: '3 turns', tokens: '12.0M', cost: '$9.50', tags: ['review'], why: '',
      fold: '', swarm: 0, swarmOf: 0, sum: false, child: false, ghost: false, agent: '', parentAt: -1, said: '',
    });
    expect(s.tallyTokens).toBe('43.3M');
    expect(s.tallyCost).toBe('$32.00');
    expect(s.tallyWorkspaces).toBe(3);
    expect(s.span).toBe('16 Nov – 20 Nov');
    expect(s.total).toBe(5);
    expect(s.kept).toBe(5);
    expect(s.drawn).toBe(5);
  });

  test('reading lists at least through the open one and twenty past it', async () => {
    const many = Array.from({ length: 200 }, (_, i) => toConversation({ id: `r${i}`, model: 'claude', started_at: new Date(NOW - i * 60_000).toISOString() }));
    seedCorpus(many);
    const s = await ask({ limit: 30, openId: 'r50' });
    expect(s.openAt).toBe(50);
    expect(s.rows).toHaveLength(71);
    expect(s.more).toBe(129);
    expect([s.prevId, s.nextId]).toEqual(['r49', 'r51']);
    expect((await ask({ limit: 30 })).rows).toHaveLength(30);
  });

  test('the open one\'s neighbours among the kept', async () => {
    const s = await ask({ stack: 'by:openai', openId: '01B' });
    expect([s.openAt, s.prevId, s.nextId]).toEqual([0, '', '01E']);
    const last = await ask({ stack: 'by:openai', openId: '01E' });
    expect([last.openAt, last.prevId, last.nextId]).toEqual([1, '01B', '']);
    const away = await ask({ stack: 'by:openai', openId: '01A' });
    expect([away.openAt, away.prevId, away.nextId]).toEqual([-1, '', '01B']);
    const none = await ask({ stack: 'by:openai' });
    expect([none.openAt, none.prevId, none.nextId]).toEqual([-1, '', '01B']);
  });

  test('the tray: what one mesh is holding', async () => {
    const s = await ask({ stack: 'ws:siftd|by:openai', tray: 'ws:siftd' });
    expect([s.trayOf, s.trayKind, s.trayValue, s.trayHeld, s.trayMore]).toEqual(['ws:siftd', 'in', 'siftd', 3, 0]);
    expect(s.tray.map((r) => r.id)).toEqual(['01C', '01D', '01E']);
    const draft = await ask({ stack: 'ws:siftd', draft: '-by:openai', tray: '-by:openai' });
    expect([draft.trayOf, draft.trayKind, draft.trayHeld]).toEqual(['-by:openai', 'not by', 1]);
    expect(draft.tray.map((r) => r.id)).toEqual(['01B']);
    const stale = await ask({ stack: 'ws:siftd', tray: 'ws:portal' });
    expect([stale.trayOf, stale.trayKind, stale.trayValue, stale.trayHeld, stale.tray, stale.trayMore]).toEqual(['', '', '', 0, [], 0]);
  });

  test('a long tray lists sixty and counts the rest', async () => {
    seedCorpus(Array.from({ length: 100 }, (_, i) => toConversation({ id: `t${i}`, workspace: '/w/a', model: 'claude', started_at: new Date(NOW - i * 60_000).toISOString() })));
    const s = await ask({ stack: '-ws:a', tray: '-ws:a' });
    expect(s.tray).toHaveLength(60);
    expect(s.trayMore).toBe(40);
    expect(s.trayHeld).toBe(100);
  });

  test('the tray says why its mesh holds each one; the list says nothing', async () => {
    const why = async (stack: string, tray = stack) => (await ask({ stack, tray })).tray.map((r) => [r.id, r.why]);
    expect(await why('$>1')).toEqual([['01B', '$0.40'], ['01D', 'no cost'], ['01E', '$0.10']]);
    // Turned over, the unknown cost passes: it is neither over nor under.
    expect(await why('-$>1')).toEqual([['01A', '$9.50'], ['01C', '$22.00']]);
    expect(await why('tokens:>1m')).toEqual([['01B', '800k tokens'], ['01D', '400k tokens'], ['01E', '90.0k tokens']]);
    expect(await why('turns:>2')).toEqual([['01B', '1 turn'], ['01D', '2 turns'], ['01E', '1 turn']]);
    expect(await why('7d')).toEqual([['01A', '20 Nov 2026'], ['01B', '19 Nov 2026'], ['01C', '18 Nov 2026'], ['01D', '17 Nov 2026'], ['01E', '16 Nov 2026']]);
    expect((await why('on:2026-11-20')).slice(0, 2)).toEqual([['01B', '19 Nov 2026'], ['01C', '18 Nov 2026']]);
    expect(await why('in:siftd')).toEqual([['01C', 'portal'], ['01D', 'portal'], ['01E', 'archive']]);
    expect((await why('in:code/siftd'))[0]).toEqual(['01C', '/home/ada/code/portal']);
    expect(await why('via:codex')).toEqual([['01A', 'Claude Code'], ['01C', 'Claude Code'], ['01D', 'Antigravity']]);
    expect(await why('by:openai')).toEqual([['01A', 'Anthropic'], ['01C', 'Anthropic'], ['01D', 'Google']]);
    expect(await why('model:gpt')).toEqual([['01A', 'claude-fable-5-2'], ['01C', 'claude-opus-5-5'], ['01D', 'gemini-4-neon']]);
    expect((await why('#review'))[0]).toEqual(['01B', 'no label']);
    setTags('01A', ['review', 'keep']);
    expect(await why('-#review')).toEqual([['01A', 'review, keep']]);
    expect(await why('sqlite')).toEqual([['01B', 'no mention'], ['01C', 'no mention'], ['01E', 'no mention']]);
    expect(await why('-sqlite')).toEqual([['01A', 'mentions it'], ['01D', 'mentions it']]);
    // The tray of the second mesh says what that one tests.
    expect(await why('in:siftd|$<1', '$<1')).toEqual([['01A', '$9.50']]);
    const s = await ask({ stack: '$>1', tray: '$>1' });
    expect(s.rows.every((r) => r.why === '')).toBe(true);
  });

  test('quoted: a word mesh stands, in the stack or the draft, and is not turned over', async () => {
    expect((await ask()).quoted).toBe(false);
    expect((await ask({ stack: 'sqlite' })).quoted).toBe(true);
    expect((await ask({ stack: 'ws:siftd', draft: 'sqlite' })).quoted).toBe(true);
    expect((await ask({ stack: 'ws:siftd|sqlite', draft: 'via:codex' })).quoted).toBe(true);
    expect((await ask({ stack: '-sqlite' })).quoted).toBe(false);
    expect((await ask({ stack: 'ws:siftd', draft: 'via:codex' })).quoted).toBe(false);
    // The same test the quotes source answers by: whenever it is true, quotes asks.
    for (const [stack, draft] of [['sqlite', ''], ['-sqlite', ''], ['ws:siftd', 'sqlite'], ['ws:siftd', '']]) {
      seedCorpus(five()); // forgets the kept passages, so each asks afresh
      asked = [];
      const s = await ask({ stack, draft });
      await quotes([stack, draft], {} as never, {} as never);
      expect(asked.some((p) => p.startsWith('/api/v1/search'))).toBe(s.quoted);
    }
  });

  test('a filter that did not parse stands as odd; a failed search is still an error', async () => {
    const s = await ask({ stack: 'ws:siftd|on:yesterday', draft: 'sqlite' });
    expect(s.meshes.map((m) => m.state)).toEqual(['ok', 'odd', 'ok']);
    expect(s.meshes[1]).toMatchObject({ kind: 'mentions', value: 'on:yesterday' });
    expect((await ask({ draft: 'date:2026-11-20' })).meshes[0]!.state).toBe('odd');
    expect((await ask({ draft: 'http://localhost' })).meshes[0]!.state).toBe('ok');
    searchFails = true;
    seedCorpus(five()); // forgets the search that worked
    expect((await ask({ draft: 'date:2026-11-20' })).meshes[0]!.state).toBe('error');
  });

  test('hints: none for an empty draft; a value\'s kind and name as its nameplate reads them', async () => {
    expect((await ask()).hints).toEqual([]);
    expect((await ask({ draft: 'co' })).hints).toEqual([
      { token: 'via:claude_code', kind: 'via', value: 'Claude Code', mark: 'claude_code', count: 2 },
      { token: 'via:codex_cli', kind: 'via', value: 'Codex CLI', mark: 'codex_cli', count: 2 },
    ]);
    expect((await ask({ draft: 'goo' })).hints).toEqual([{ token: 'by:google', kind: 'by', value: 'Google', mark: 'google', count: 1 }]);
    expect((await ask({ draft: 'port' })).hints).toEqual([{ token: 'ws:portal', kind: 'in', value: 'portal', mark: '', count: 2 }]);
    expect((await ask({ draft: 'rev' })).hints).toEqual([{ token: 'tag:review', kind: 'label', value: 'review', mark: '', count: 1 }]);
    // Hints offer what reaches the draft: past ws:siftd, no portal.
    expect((await ask({ stack: 'ws:siftd', draft: 'port' })).hints).toEqual([]);
  });

  test('hints: a prefix narrows them to its facet; with nothing after it, every value', async () => {
    const tokens = async (draft: string) => (await ask({ draft })).hints.map((h) => [h.token, h.kind, h.value, h.count]);
    expect(await tokens('via:')).toEqual([
      ['via:claude_code', 'via', 'Claude Code', 2], ['via:codex_cli', 'via', 'Codex CLI', 2], ['via:antigravity_cli', 'via', 'Antigravity', 1],
    ]);
    expect(await tokens('via:cod')).toEqual([['via:claude_code', 'via', 'Claude Code', 2], ['via:codex_cli', 'via', 'Codex CLI', 2]]);
    expect(await tokens('harness:anti')).toEqual([['via:antigravity_cli', 'via', 'Antigravity', 1]]);
    expect(await tokens('by:')).toEqual([['by:anthropic', 'by', 'Anthropic', 2], ['by:openai', 'by', 'OpenAI', 2], ['by:google', 'by', 'Google', 1]]);
    expect(await tokens('in:')).toEqual([['ws:portal', 'in', 'portal', 2], ['ws:siftd', 'in', 'siftd', 2], ['ws:archive', 'in', 'archive', 1]]);
    expect(await tokens('workspace:SIF')).toEqual([['ws:siftd', 'in', 'siftd', 2]]);
    expect(await tokens('model:gpt')).toEqual([['model:gpt-6.2-astra', 'model', 'gpt-6.2-astra', 2]]);
    expect((await tokens('model:')).map((h) => h[0])).toEqual(['model:gpt-6.2-astra', 'model:claude-fable-5-2', 'model:claude-opus-5-5', 'model:gemini-4-neon']);
    expect(await tokens('#')).toEqual([['tag:review', 'label', 'review', 1]]);
    expect(await tokens('tag:re')).toEqual([['tag:review', 'label', 'review', 1]]);
    // Only the prefix's own facet: `by:co` is no service.
    expect(await tokens('by:co')).toEqual([]);
    // Not one of ours: matched as words against every facet, like any draft.
    expect(await tokens('date:')).toEqual([]);
    expect(readDraft('constructor:x')).toEqual({ negate: false, facet: null, needle: 'constructor:x' });
    expect(readDraft(' -#Rev ')).toEqual({ negate: true, facet: 'tag', needle: 'rev' });
  });

  test('hints: a leading - is carried onto the token, and the count is what it keeps', async () => {
    const tokens = async (draft: string) => (await ask({ draft })).hints.map((h) => [h.token, h.kind, h.value, h.count]);
    expect(await tokens('-via:')).toEqual([
      ['-via:claude_code', 'not via', 'Claude Code', 3], ['-via:codex_cli', 'not via', 'Codex CLI', 3], ['-via:antigravity_cli', 'not via', 'Antigravity', 4],
    ]);
    expect(await tokens('-co')).toEqual([['-via:claude_code', 'not via', 'Claude Code', 3], ['-via:codex_cli', 'not via', 'Codex CLI', 3]]);
    expect(await tokens('-#')).toEqual([['-tag:review', 'not label', 'review', 4]]);
  });

  test('hints: each count is what its mesh keeps when pressed, a name inside another counted with it', async () => {
    const at = (id: string, workspace: string, model: string, tags: string[] = []) => toConversation({ id, workspace, model, harness: 'claude_code', started_at: '2026-11-20T10:00:00Z', tags });
    seedCorpus([
      at('u1', '/w/ui', 'gpt-6', ['review']), at('u2', '/x/ui', 'gpt-6-mini', ['review-later']), at('u3', '/w/build', 'gpt-6'),
      at('u4', '/w/guide', 'claude-opus', ['review', 'review-later']), at('u5', '/w/api', 'claude-opus'),
    ]);
    const ui = (await ask({ draft: 'in:ui' })).hints;
    expect(ui.map((h) => [h.token, h.count])).toEqual([['ws:ui', 4], ['ws:build', 1], ['ws:guide', 1]]);
    for (const stack of ['', 'model:gpt']) {
      for (const draft of ['in:', 'in:ui', '-in:ui', 'model:', 'model:gpt', '#', '#review', '-#', 'u', 'gpt']) {
        for (const h of (await ask({ stack, draft })).hints) {
          const pressed = await ask({ stack: stack === '' ? h.token : `${stack}|${h.token}` });
          expect([draft, h.token, pressed.kept]).toEqual([draft, h.token, h.count]);
        }
      }
    }
  });

  test('hints: at most eight; none that keeps everything or nothing', async () => {
    seedCorpus(Array.from({ length: 30 }, (_, i) => toConversation({ id: `h${i}`, workspace: `/w/space${i % 12}`, model: 'claude', started_at: new Date(NOW - i * 60_000).toISOString() })));
    const s = await ask({ draft: 'in:space' });
    expect(s.hints).toHaveLength(8);
    expect(s.hints.every((h) => h.kind === 'in' && h.count > 0 && h.count < 30)).toBe(true);
    // Every one is by claude: offering by:anthropic would change nothing.
    expect((await ask({ draft: 'by:' })).hints).toEqual([]);
    expect(hintsFor('-by:', (await sifted('', '', NOW, 0)).all)).toEqual([]);
  });

  test('the field and its grains come from the table, every one, in corpus order', async () => {
    const s = await ask({ stack: 'by:openai' });
    expect(targetsFor(s.fieldSeq)!.ids).toEqual(['01A', '01B', '01C', '01D', '01E']);
    expect(s.arrange).toBe('when');
    expect(s.bins.reduce((n, b) => n + b.kept, 0)).toBe(2);
    const v = await ask({ stack: 'by:openai', arrange: 'via' });
    expect(v.arrange).toBe('via');
    // The strata stand on what the committed meshes pass (table.test.ts holds the rule).
    // A10: after the compartments, the new-strata zone's label when a bay holds what no compartment takes.
    expect(v.bins.map((b) => b.token)).toEqual(['via:codex_cli', '+new']);
    const narrow = await ask({ width: 700 });
    expect(narrow.geo.wide).toBe(false);
    // A narrow window draws them all too, in its strip.
    expect(targetsFor(narrow.fieldSeq)!.mode).toBe('strip');
    expect(narrow.drawn).toBe(5);
    expect(narrow.rows).toHaveLength(5);
  });

  test('a big corpus draws every grain and counts them all', async () => {
    const N = 20_000;
    seedCorpus(Array.from({ length: N }, (_, i) => toConversation({ id: `b${i}`, model: 'claude', started_at: new Date(NOW - i * 600_000).toISOString() })));
    const s = await ask({ limit: 50 });
    expect(s.total).toBe(N);
    expect(s.kept).toBe(N);
    expect(s.drawn).toBe(N);
    expect(targetsFor(s.fieldSeq)!.n).toBe(N);
    expect(s.more).toBe(N - 50);
  });
});

test('quotes: the passage around the hit, for the last text mesh', async () => {
  expect(await quotes(['ws:siftd', ''], {} as never, {} as never)).toEqual([]);
  const q = await quotes(['ws:siftd|sqlite', ''], {} as never, {} as never);
  expect(q).toEqual([{ id: '01A', before: 'Review the ', hit: 'sqlite', after: ' migration before we merge it.' }]);
  expect(asked.some((p) => p.startsWith('/api/v1/search?q=sqlite'))).toBe(true);
});

group('a passage without its markdown', () => {
  const quote = (excerpt: string) => {
    const { before, hit, after } = toQuote('q', excerpt);
    return [before, hit, after];
  };

  test('bold, code ticks and heading marks come off; the hit stays', () => {
    expect(quote('**Bold** words then >>>sqlite<<< here')).toEqual(['Bold words then ', 'sqlite', ' here']);
    expect(quote('A **much longer** run of words before the >>>sqlite<<< hit')[0]).toBe('… words before the ');
    expect(quote('run `>>>sqlite<<<3 db.sqlite` now')).toEqual(['run ', 'sqlite', '3 db.sqlite now']);
    expect(quote('## The >>>sqlite<<< cache\nmore below')).toEqual(['The ', 'sqlite', ' cache more below']);
    expect(quote('**>>>sqlite<<<** is fast')).toEqual(['', 'sqlite', ' is fast']);
    expect(quote('```ts\nconst a = 1;\n```\n>>>sqlite<<<')).toEqual(['const a = 1; ', 'sqlite', '']);
    expect(quote('> quoted >>>sqlite<<< line\n- a bullet')).toEqual(['quoted ', 'sqlite', ' line a bullet']);
  });

  test('a table loses its pipes and its rule row', () => {
    expect(quote('| name | >>>sqlite<<< |\n|---|:---:|\n| a | b |')).toEqual(['name ', 'sqlite', ' a b']);
  });

  test('a link keeps its label; its address too when the hit is in it', () => {
    expect(quote('see [the >>>sqlite<<< docs](https://example.org/x) now')).toEqual(['see the ', 'sqlite', ' docs now']);
    expect(quote('see [docs](https://>>>sqlite<<<.example.org) now')).toEqual(['see docs https://', 'sqlite', '.example.org now']);
    expect(quote('![diagram](a.png) and >>>sqlite<<<')).toEqual(['diagram and ', 'sqlite', '']);
  });

  test('code that only looks like markdown stays', () => {
    expect(plainPassage('if a || b then __init__ and 3 * 4')).toBe('if a || b then __init__ and 3 * 4');
    expect(quote('>>>sqlite<<< a || b')).toEqual(['', 'sqlite', ' a || b']);
  });

  test('a second hit loses its markers; no hit reads as an opening does', () => {
    expect(quote('the >>>sqlite<<< and >>>cache<<< both')).toEqual(['the ', 'sqlite', ' and cache both']);
    expect(quote('<command-name>/clear</command-name> <command-message>clear</command-message> <command-args></command-args>')).toEqual(['/clear', '', '']);
    expect(quote('**Plain** prompt with `code`')).toEqual(['Plain prompt with code', '', '']);
  });
});

// ---- Wave 1: swarms in the list, the new meshes' words, the meaning mesh ----------------------------

import { NEAR_DRAFT, NEAR_WORDS, OPEN_BELOW, foldChoices, plateOf, threadsOf, whyHeld } from '../lib/sift';
import { parseMesh } from '../lib/mesh';

const stamp = (m: number) => new Date(at('2026-11-20T10:00:00Z') + m * 60_000).toISOString();
const sub = (id: string, parent: string, m: number, over: object = {}) => ({
  id, workspace: '/w/siftd', model: 'claude-opus-5-5', harness: 'claude_code', started_at: stamp(m), prompts: 1, tokens: 1000, cost: 1, tags: [],
  parent_id: parent, links: [{ kind: 'subagent', parent_id: parent }], agent_type: 'Explore', agent_description: `task ${id}`, opening: `open ${id}`, ...over,
});
const root = (id: string, m: number, over: object = {}) => ({
  id, workspace: '/w/siftd', model: 'claude-opus-5-5', harness: 'claude_code', started_at: stamp(m), prompts: 1, tokens: 1000, cost: 1, tags: [], opening: `open ${id}`, ...over,
});

/** A swarm of three under P, a lone root R (newer than P) and a root Q (older). `more` adds that many roots, older still. */
function swarmCorpus(more = 0) {
  return [
    root('R', 100),
    sub('K3', 'P', 60, { cost: null, tokens: 3000 }),
    sub('K2', 'P', 30, { tokens: 2000, opening: undefined }),
    sub('K1', 'P', 10, { tokens: 1000, opening: undefined, agent_description: undefined }),
    root('P', 0, { tokens: 4000, cost: 4 }),
    root('Q', -50),
    ...Array.from({ length: more }, (_, i) => root(`Z${i}`, -100 - i)),
  ].map(toConversation);
}

group('threads and rows', () => {
  test('a parent and its kept sub-agents are one thread, by the parent\'s start, children in the order they began', async () => {
    seedCorpus(swarmCorpus());
    const s = await sifted('', '', NOW, 0);
    const threads = threadsOf(s.kept, new Map(s.all.map((c) => [c.id, c])));
    expect(threads.map((t) => [t.head.id, t.ghost, t.kids.map((k) => k.id)])).toEqual([['R', false, []], ['P', false, ['K1', 'K2', 'K3']], ['Q', false, []]]);
  });

  test('five to twelve kept: the swarm is open, each child under its parent with its own figures', async () => {
    const s = await ask({});
    expect(s.rows.map((r) => r.id)).toEqual(['01A', '01B', '01C', '01D', '01E']);
    seedCorpus(swarmCorpus());
    const open = await ask({});
    expect(open.rows.map((r) => r.id)).toEqual(['R', 'P', 'K1', 'K2', 'K3', 'Q']);
    expect(open.rows[1]).toMatchObject({ fold: 'open', swarm: 3, swarmOf: 3, sum: false, child: false, tokens: '4.0k', cost: '$4.00', said: '3 sub-agents, unfolded' });
    expect(open.rows[2]).toMatchObject({ child: true, agent: 'Explore', parentAt: 1, fold: '', said: 'Sub-agent of open P', opening: 'Explore' });
    // An untitled child goes by its task, then by its agent type; a titled one by its opening.
    expect(open.rows[3]).toMatchObject({ opening: 'task K2' });
    expect(open.rows[4]).toMatchObject({ opening: 'open K3' });
    expect(open.kept).toBe(6);
    expect(open.threads).toBe(3);
    expect(open.more).toBe(0);
  });

  test('a child with no opening and no task goes by its agent type; with no type, by nothing (the view uses the workspace)', async () => {
    seedCorpus([root('P', 0), sub('K', 'P', 5, { opening: undefined, agent_description: undefined }), sub('J', 'P', 6, { opening: undefined, agent_description: undefined, agent_type: undefined })].map(toConversation));
    const s = await ask({});
    expect(s.rows.map((r) => r.opening)).toEqual(['open P', 'Explore', '']);
  });

  test('more than twelve kept: folded by default, one row with Σ figures, ◆ counts; the count stays in conversations', async () => {
    seedCorpus(swarmCorpus(OPEN_BELOW));
    const s = await ask({});
    expect(s.kept).toBe(6 + OPEN_BELOW);
    expect(s.threads).toBe(3 + OPEN_BELOW);
    expect(s.rows.slice(0, 3).map((r) => r.id)).toEqual(['R', 'P', 'Q']);
    // 4,000 + 1,000 + 2,000 + 3,000 tokens; $4 + $1 + $1 (one child is unpriced and counts as nothing).
    expect(s.rows[1]).toMatchObject({ fold: 'closed', swarm: 3, swarmOf: 3, sum: true, tokens: '10.0k', cost: '$6.00', said: '3 sub-agents, folded' });
    expect(s.more).toBe(0);
  });

  test('unfolded by a choice, folded by a choice, over the default either way', async () => {
    seedCorpus(swarmCorpus(OPEN_BELOW));
    const opened = await ask({ folds: '+P' });
    expect(opened.rows.map((r) => r.id).slice(0, 6)).toEqual(['R', 'P', 'K1', 'K2', 'K3', 'Q']);
    expect(opened.rows[1]).toMatchObject({ fold: 'open', sum: false });
    seedCorpus(swarmCorpus());
    expect((await ask({ folds: '-P' })).rows.map((r) => r.id)).toEqual(['R', 'P', 'Q']);
    expect(foldChoices('+a,-b,+c,junk,,-').size).toBe(3);
    expect(foldChoices('+a,-a').get('a')).toBe(false);
    expect(foldChoices('').size).toBe(0);
  });

  test('the limit counts visible rows, not conversations, and what is left is counted the same way', async () => {
    seedCorpus(swarmCorpus());
    const s = await ask({ limit: 4 });
    expect(s.rows.map((r) => r.id)).toEqual(['R', 'P', 'K1', 'K2']);
    expect(s.more).toBe(2);
    seedCorpus(swarmCorpus(OPEN_BELOW));
    expect((await ask({ limit: 2 })).more).toBe(3 + OPEN_BELOW - 2);
  });

  test('a mesh that holds the parent and keeps the children: a dim header, uncounted, over them', async () => {
    seedCorpus(swarmCorpus());
    const s = await ask({ stack: 'is:subagent' });
    expect(s.kept).toBe(3);
    expect(s.threads).toBe(1);
    expect(s.rows.map((r) => r.id)).toEqual(['P', 'K1', 'K2', 'K3']);
    expect(s.rows[0]).toMatchObject({ ghost: true, fold: '', swarm: 3, swarmOf: 3, said: 'Held back by a mesh; 3 sub-agents kept' });
    expect(s.rows[1]).toMatchObject({ child: true, parentAt: 0 });
    // Held by a mesh and kept: nine of fourteen.
    seedCorpus(swarmCorpus());
    const some = await ask({ stack: 'tag:none|-agent:zzz' });
    expect(some.kept).toBe(0);
  });

  test('some of the children held: ◆k of n, and the parent\'s said words', async () => {
    seedCorpus([root('P', 0), sub('A', 'P', 1), sub('B', 'P', 2, { tokens: 9_000_000 }), sub('C', 'P', 3)].map(toConversation));
    const s = await ask({ stack: 'tokens:<1m' });
    expect(s.kept).toBe(3);
    expect(s.rows[0]).toMatchObject({ id: 'P', fold: 'open', swarm: 2, swarmOf: 3, said: '2 of 3 sub-agents, unfolded' });
  });

  test('is:root, is:subagent and their opposites, by thread', async () => {
    seedCorpus(swarmCorpus());
    expect((await ask({ stack: 'is:root' })).rows.map((r) => r.id)).toEqual(['R', 'P', 'Q']);
    expect((await ask({ stack: '-is:subagent' })).rows.map((r) => r.id)).toEqual(['R', 'P', 'Q']);
    expect((await ask({ stack: 'has:agents' })).rows.map((r) => r.id)).toEqual(['P']);
  });

  test('reading: the swarm of the open conversation stands open, the order is the list\'s, and the rail shows it', async () => {
    seedCorpus(swarmCorpus(OPEN_BELOW));
    const s = await ask({ openId: 'K2', limit: 1 });
    expect(s.rows.map((r) => r.id).slice(0, 6)).toEqual(['R', 'P', 'K1', 'K2', 'K3', 'Q']);
    // In the list's own order: R, P, K1, K2, K3, Q, then the rest.
    expect(s.openAt).toBe(3);
    expect([s.prevId, s.nextId]).toEqual(['K1', 'K3']);
    const first = await ask({ openId: 'R' });
    expect([first.prevId, first.nextId]).toEqual(['', 'P']);
    expect((await ask({ openId: 'K3' })).nextId).toBe('Q');
  });

  test('a conversation whose parent is not in the archive stands alone', async () => {
    seedCorpus([root('R', 1), sub('O', 'gone', 0)].map(toConversation));
    const s = await ask({});
    expect(s.rows.map((r) => [r.id, r.child, r.fold])).toEqual([['R', false, ''], ['O', false, '']]);
    expect(s.threads).toBe(2);
  });

  test('swarms and the tray: a tray lists flat rows', async () => {
    seedCorpus(swarmCorpus());
    const s = await ask({ stack: 'is:root', tray: 'is:root' });
    expect(s.tray.map((r) => [r.id, r.child, r.fold])).toEqual([['K3', false, ''], ['K2', false, ''], ['K1', false, '']]);
    expect(s.tray.map((r) => r.why)).toEqual(['sub-agent, Explore', 'sub-agent, Explore', 'sub-agent, Explore']);
  });
});

group('nameplates and reasons for the new meshes', () => {
  const one = (over: object = {}) => toConversation({
    id: 'x', workspace: '/w/siftd', model: 'claude-opus-5-5', harness: 'claude_code', started_at: '2026-11-20T22:10:00Z', prompts: 1, tokens: 1, cost: 1,
    branch: 'feat/sieve', error_count: 2, tool_calls: { 'file.edit': 3, 'shell.execute': 2 }, tool_errors: { 'file.edit': 2 }, tool_tags: { 'shell:vcs': 2 },
    parent_id: 'p', links: [{ kind: 'subagent', parent_id: 'p' }], agent_type: 'Explore', ...over,
  });
  const why = (token: string, offset = 0) => whyHeld(parseMesh(token), one(), offset);

  test('a plate says what the mesh tests', () => {
    expect(plateOf(parseMesh('is:subagent'))).toEqual({ kind: 'is', value: 'subagent' });
    expect(plateOf(parseMesh('-has:error'))).toEqual({ kind: 'not has', value: 'error' });
    expect(plateOf(parseMesh('tool:edit'))).toEqual({ kind: 'used tool', value: 'edit' });
    expect(plateOf(parseMesh('shell:git'))).toEqual({ kind: 'shell', value: 'vcs' });
    expect(plateOf(parseMesh('on:2026-11-10..2026-11-17'))).toEqual({ kind: 'during', value: '10 Nov – 17 Nov 2026' });
    expect(plateOf(parseMesh('at:21-02'))).toEqual({ kind: 'at', value: '21:00 – 02:59' });
  });

  test('a ~ draft waits for Return; a committed one is its text, or says it went by words', () => {
    const near = parseMesh('~migration plan');
    expect(plateOf(near, { draft: true })).toEqual({ kind: 'near', value: NEAR_DRAFT });
    expect(NEAR_DRAFT).toBe('Return to search by meaning');
    expect(plateOf(near)).toEqual({ kind: 'near', value: 'migration plan' });
    expect(plateOf(near, { words: true }).value).toContain(NEAR_WORDS);
    expect(NEAR_WORDS).toBe('by words: no meaning index here');
  });

  test('why a mesh holds a conversation, in words', () => {
    expect(why('is:subagent')).toBe('sub-agent, Explore');
    expect(why('is:root')).toBe('sub-agent, Explore');
    expect(whyHeld(parseMesh('is:subagent'), one({ parent_id: undefined, links: undefined }), 0)).toBe('no parent');
    expect(whyHeld(parseMesh('has:error'), one({ error_count: 0 }), 0)).toBe('no failure');
    expect(whyHeld(parseMesh('has:agents'), one(), 0)).toBe('no sub-agents');
    expect(whyHeld(parseMesh('-has:agents'), one(), 0)).toBe('spawned sub-agents');
    expect(why('has:error')).toBe('2 failed');
    expect(why('tool:edit')).toBe('file.edit ×3');
    expect(why('failed:edit')).toBe('file.edit ×2 failed');
    expect(why('shell:vcs')).toBe('shell:vcs ×2');
    expect(why('branch:feat')).toBe('feat/sieve');
    expect(why('agent:expl')).toBe('Explore');
    expect(why('at:22')).toBe('22:10');
    expect(why('at:22', 120)).toBe('00:10');
    expect(why('dow:fri')).toBe('Friday');
    expect(why('dow:fri', 120)).toBe('Saturday');
    expect(why('on:2026-11-20T22:00..22:30')).toBe('20 Nov 2026 22:10');
    expect(whyHeld(parseMesh('~x'), one(), 0, new Map([['x', 0.714]]))).toBe('near, 0.71');
    expect(whyHeld(parseMesh('~x'), one(), 0, new Map())).toBe('not near');
  });
});

group('suggestions for the new meshes', () => {
  const list = [
    { id: 'a', tool_calls: { 'file.edit': 1, 'shell.execute': 2 }, tool_errors: { 'shell.execute': 1 }, error_count: 1, tool_tags: { 'shell:vcs': 2 }, branch: 'main' },
    { id: 'b', tool_calls: { edit_file: 1 }, branch: 'feat/sieve' },
    { id: 'c', agent_type: 'Explore', parent_id: 'a', links: [{ kind: 'subagent', parent_id: 'a' }] },
    { id: 'd', agent_type: 'general-purpose', parent_id: 'a', links: [{ kind: 'subagent', parent_id: 'a' }] },
    { id: 'e' },
  ].map((c) => toConversation({ model: 'claude', started_at: '2026-11-20T10:00:00Z', ...c }));
  const parents = new Set(['a']);
  const counts = (draft: string) => Object.fromEntries(hintsFor(draft, list, parents).map((h) => [h.token, h.count]));

  test('a prefix lists the values it takes, with what each would keep', () => {
    expect(counts('is:')).toEqual({ 'is:root': 3, 'is:subagent': 2 });
    expect(counts('has:')).toEqual({ 'has:error': 1, 'has:agents': 1 });
    expect(counts('tool:')).toEqual({ 'tool:file.edit': 1, 'tool:shell.execute': 1, 'tool:edit_file': 1 });
    expect(counts('failed:')).toEqual({ 'failed:shell.execute': 1 });
    expect(counts('shell:')).toEqual({ 'shell:vcs': 1 });
    expect(counts('branch:')).toEqual({ 'branch:main': 1, 'branch:feat/sieve': 1 });
    expect(counts('agent:')).toEqual({ 'agent:Explore': 1, 'agent:general-purpose': 1 });
    expect(counts('dow:')).toEqual({});
  });

  test('a needle narrows; a leading - turns each over and counts what it would keep', () => {
    expect(counts('tool:edit')).toEqual({ 'tool:file.edit': 1, 'tool:edit_file': 1 });
    expect(counts('-is:')).toEqual({ '-is:root': 2, '-is:subagent': 3 });
    expect(counts('agent:exp')).toEqual({ 'agent:Explore': 1 });
  });

  test('weekdays are the viewer\'s', () => {
    // 2026-11-20 10:00 UTC is Friday in London and Friday 23:00 in Honolulu; fourteen hours east it is Saturday.
    expect(Object.keys(hintsFor('dow:', [list[0]!, list[1]!], parents, 0))).toEqual([]);
    const two = [...list, toConversation({ id: 'z', model: 'claude', started_at: '2026-11-21T10:00:00Z' })];
    expect(hintsFor('dow:', two, parents, 0).map((h) => [h.token, h.count])).toEqual([['dow:fri', 5], ['dow:sat', 1]]);
    expect(hintsFor('dow:', two, parents, 840).map((h) => [h.token, h.count])).toEqual([['dow:sat', 5], ['dow:sun', 1]]);
  });

  test('a bare word offers them too, after the older facets', () => {
    const errors = list.map((c, i) => i === 0 ? { ...c, name: 'errors', workspace: '/w/errors' } : c);
    expect(hintsFor('err', errors, parents).map((h) => h.token)).toEqual(['ws:errors', 'has:error']);
    expect(hintsFor('port', list, parents).map((h) => h.token)).toEqual([]);
  });
});

group('the meaning mesh in a sift', () => {
  const searchBody = (mode: string) => Response.json({ mode, view: 'conversations', results: [{ conversation_id: '01C', max_score: 0.712 }, { conversation_id: '01A', max_score: 0.5 }] });
  const withSearch = (mode: string) => {
    const inner = globalThis.fetch;
    globalThis.fetch = (async (input: Request | string) => {
      const url = new URL(typeof input === 'string' ? input : input.url);
      if (url.pathname === '/api/v1/search' && url.searchParams.get('mode') === 'auto' && url.searchParams.get('q') === 'plan') { asked.push(url.pathname + url.search); return searchBody(mode); }
      return inner(input);
    }) as typeof fetch;
  };

  test('a draft: the slot says it waits; nothing is asked; everything passes', async () => {
    withSearch('hybrid');
    const s = await ask({ draft: '~plan' });
    expect(s.meshes[0]).toMatchObject({ kind: 'near', value: 'Return to search by meaning', slot: true, state: 'ok' });
    expect(s.kept).toBe(5);
    expect(asked.filter((a) => a.startsWith('/api/v1/search'))).toEqual([]);
  });

  test('committed: the server\'s order, each row\'s score in words, one search however often it is drawn again', async () => {
    withSearch('hybrid');
    const s = await ask({ stack: '~plan' });
    expect(s.meshes[0]).toMatchObject({ kind: 'near', value: 'plan', slot: false, held: 3 });
    expect(s.rows.map((r) => [r.id, r.why])).toEqual([['01C', 'near, 0.71'], ['01A', 'near, 0.50']]);
    await ask({ stack: '~plan', limit: 10 });
    await ask({ stack: '~plan|ws:siftd' });
    expect(asked.filter((a) => a.startsWith('/api/v1/search'))).toHaveLength(1);
    // The tray of a mesh turned over holds what it found, with its score.
    const flipped = await ask({ stack: '-~plan', tray: '-~plan' });
    expect(flipped.tray.map((r) => [r.id, r.why])).toEqual([['01A', 'near, 0.50'], ['01C', 'near, 0.71']]);
    const tray = await ask({ stack: '~plan', tray: '~plan' });
    expect(tray.tray.map((r) => r.why)).toEqual(['not near', 'not near', 'not near']);
  });

  test('answered by words: the plate says so and the mesh still works', async () => {
    withSearch('fts');
    const s = await ask({ stack: '~plan' });
    expect(s.meshes[0]!.value).toContain('by words: no meaning index here');
    expect(s.rows.map((r) => r.why)).toEqual(['word match, 0.71', 'word match, 0.50']);
    expect(s.kept).toBe(2);
  });

  test('quotes ask for mode=auto without logging (a passage is not a search the owner made), and only for a word mesh', async () => {
    await quotes(['sqlite', '', 'x'] as never, {} as never, {} as never);
    expect(asked.filter((a) => a.startsWith('/api/v1/search'))).toEqual(['/api/v1/search?q=sqlite&view=conversations&mode=auto&n=200&log=false']);
    asked = [];
    expect(await quotes(['~plan', '', 'x'] as never, {} as never, {} as never)).toEqual([]);
    expect(asked).toEqual([]);
  });
});
