import { afterEach, beforeEach, describe as group, expect, test } from 'bun:test';
import {
  configure, findConversation, ftsQuery, loadCorpus, postJson, seedCorpus, setTags, sifted, toConversation, type Conversation,
} from '../lib/corpus';
import { level, pct, sift, quotes } from '../lib/sift';
import { MAX_GRAINS } from '../lib/table';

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
const ask = (over: Partial<{ stack: string; draft: string; tray: string; limit: number; arrange: string; openId: string; width: number; height: number; offset: number }> = {}) => {
  const a = { stack: '', draft: '', tray: '', limit: 120, arrange: 'when', openId: '', width: 1440, height: 900, offset: 0, ...over };
  const args: Args = [a.stack, a.draft, a.tray, a.limit, a.arrange, a.openId, a.width, a.height, a.offset, NOW];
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
    expect(asked).toEqual(['/api/v1/conversations?n=1000000&visible=opening,harness']);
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
  test('bands: the first mesh that holds each, or past them all', async () => {
    const s = await sifted('ws:siftd|by:openai', '', NOW, 0);
    expect(s.tokens).toEqual(['ws:siftd', 'by:openai']);
    expect(s.committed).toBe(2);
    expect(s.band).toEqual([1, 2, 0, 0, 0]);
    expect(s.held).toEqual([3, 1]);
    expect(s.kept.map((c) => c.id)).toEqual(['01B']);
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
  Sieve: ['ready', 'total', 'kept', 'drawn', 'geo', 'meshes', 'grains', 'via', 'by', 'arrange', 'bins', 'level', 'rows', 'more', 'tallyTokens', 'tallyCost', 'tallyWorkspaces', 'span', 'hints', 'trayOf', 'trayKind', 'trayValue', 'trayHeld', 'tray', 'trayMore', 'openAt', 'prevId', 'nextId'],
  Geo: ['wide', 'width', 'height', 'hopper', 'unit', 'screen', 'panX', 'panW', 'pad', 'head', 'assayY', 'assayH', 'fieldY', 'fieldH', 'axisH', 'listY', 'railW', 'spineX'],
  Mesh: ['key', 'n', 'kind', 'value', 'mark', 'held', 'pass', 'grade', 'slot', 'state', 'x'],
  Grain: ['id', 'x', 'y', 's', 'o', 'ore', 'lane', 'd', 'label'],
  Share: ['token', 'mark', 'name', 'count', 'pct', 'ore', 'on'],
  Bin: ['token', 'x', 'w', 'label', 'mark', 'kept', 'total', 'title'],
  Row: ['id', 'workspace', 'opening', 'when', 'model', 'via', 'viaName', 'by', 'ore', 'turns', 'tokens', 'cost', 'tags'],
  Hint: ['token', 'kind', 'value', 'mark', 'count'],
};
const keys = (o: object) => Object.keys(o).sort();

group('the sieve', () => {
  test('answers exactly its shape, all the way down', async () => {
    const s = await ask({ stack: 'ws:siftd', draft: 'o', tray: 'ws:siftd' });
    expect(keys(s)).toEqual([...SHAPES.Sieve].sort());
    expect(keys(s.geo)).toEqual([...SHAPES.Geo].sort());
    for (const m of s.meshes) expect(keys(m)).toEqual([...SHAPES.Mesh].sort());
    for (const g of s.grains) expect(keys(g)).toEqual([...SHAPES.Grain].sort());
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
    expect(s.geo.panX).toBe(56 + 3 * s.geo.unit);

    const d = await ask({ stack: 'ws:siftd', draft: ' -by:anthropic ' });
    expect(d.meshes).toHaveLength(2);
    expect(d.meshes[1]).toMatchObject({ key: '-by:anthropic', n: 2, kind: 'not by', value: 'Anthropic', mark: 'anthropic', held: 1, pass: 1, slot: true });
    // Typing a draft never moves the pan.
    expect(d.geo.panX).toBe((await ask({ stack: 'ws:siftd' })).geo.panX);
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

  test('levels: rows, tall, slabs, the rail', async () => {
    expect(level(false, 0)).toBe('rows');
    expect(level(false, 1)).toBe('slabs');
    expect(level(false, 6)).toBe('slabs');
    expect(level(false, 7)).toBe('tall');
    expect(level(false, 24)).toBe('tall');
    expect(level(false, 25)).toBe('rows');
    expect(level(true, 3)).toBe('rail');
    expect((await ask()).level).toBe('slabs');
    expect((await ask({ openId: '01C' })).level).toBe('rail');
  });

  test('rows: the first `limit` kept, formatted; the rest counted', async () => {
    const s = await ask({ limit: 2 });
    expect(s.rows.map((r) => r.id)).toEqual(['01A', '01B']);
    expect(s.more).toBe(3);
    expect(s.rows[0]).toEqual({
      id: '01A', workspace: 'siftd', opening: 'Review the sqlite migration before we merge it.', when: '20 Nov', model: 'claude-fable-5-2',
      via: 'claude_code', viaName: 'Claude Code', by: 'anthropic', ore: 'ore.clay', turns: '3 turns', tokens: '12.0M', cost: '$9.50', tags: ['review'],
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

  test('hints: none for an empty draft; ws, via, by, model and tag with their marks', async () => {
    expect((await ask()).hints).toEqual([]);
    const s = await ask({ draft: 'co' });
    expect(s.hints).toContainEqual({ token: 'via:codex_cli', kind: 'via', value: 'codex_cli', mark: 'codex_cli', count: 2 });
    expect(s.hints).toContainEqual({ token: 'via:claude_code', kind: 'via', value: 'claude_code', mark: 'claude_code', count: 2 });
    const g = await ask({ draft: 'goo' });
    expect(g.hints).toEqual([{ token: 'by:google', kind: 'by', value: 'google', mark: 'google', count: 1 }]);
    const w = await ask({ draft: 'port' });
    expect(w.hints).toContainEqual({ token: 'ws:portal', kind: 'ws', value: 'portal', mark: '', count: 2 });
    expect((await ask({ draft: 'ws:' })).hints).toEqual([]);
  });

  test('the field and the grains come from the table, in corpus order', async () => {
    const s = await ask({ stack: 'by:openai' });
    expect(s.grains.map((g) => g.id)).toEqual(['01A', '01B', '01C', '01D', '01E']);
    expect(s.arrange).toBe('when');
    expect(s.bins.reduce((n, b) => n + b.kept, 0)).toBe(2);
    const v = await ask({ stack: 'by:openai', arrange: 'via' });
    expect(v.arrange).toBe('via');
    expect(v.bins.map((b) => b.token)).toEqual(['via:claude_code', 'via:codex_cli', 'via:antigravity_cli']);
    const narrow = await ask({ width: 700 });
    expect(narrow.geo.wide).toBe(false);
    expect(narrow.grains).toEqual([]);
    expect(narrow.drawn).toBe(0);
    expect(narrow.rows).toHaveLength(5);
  });

  test('a big corpus draws the newest and counts them all', async () => {
    seedCorpus(Array.from({ length: MAX_GRAINS + 100 }, (_, i) => toConversation({ id: `b${i}`, model: 'claude', started_at: new Date(NOW - i * 600_000).toISOString() })));
    const s = await ask({ limit: 50 });
    expect(s.total).toBe(MAX_GRAINS + 100);
    expect(s.kept).toBe(MAX_GRAINS + 100);
    expect(s.drawn).toBe(MAX_GRAINS);
    expect(s.more).toBe(MAX_GRAINS + 50);
  });
});

test('quotes: the passage around the hit, for the last text mesh', async () => {
  expect(await quotes(['ws:siftd', ''], {} as never, {} as never)).toEqual([]);
  const q = await quotes(['ws:siftd|sqlite', ''], {} as never, {} as never);
  expect(q).toEqual([{ id: '01A', before: 'Review the ', hit: 'sqlite', after: ' migration before we merge it.' }]);
  expect(asked.some((p) => p.startsWith('/api/v1/search?q=sqlite'))).toBe(true);
});
