import { afterEach, beforeEach, describe as group, expect, test } from 'bun:test';
import { answerStack, findConversation, loadCorpus, putTag, seedCorpus, sifted, toConversation, type Conversation } from '../lib/corpus';
import { configure, postJson } from '../lib/http';
import { allRows, foldChoices, listRows, threadsOf, OPEN_BELOW } from '../lib/list';
import { plainPassage, toQuote } from '../lib/search';
import { hintsFor, level, passages, pct, readDraft, sift } from '../lib/sift';
import { targetsFor } from '../lib/field/store';
import { encodeRows } from '../tools/columns';

const at = (iso: string) => Date.parse(iso);
const NOW = at('2026-11-28T12:00:00Z');

const raw = [
  { id: '01A', workspace: '/home/ada/code/siftd', project: 'siftd', model: 'claude-fable-5-2', harness: 'claude_code', started_at: '2026-11-20T10:00:00Z', prompts: 3, tokens: 12_000_000, cost: 9.5, tags: ['review'], title: 'Review the sqlite migration before we merge it.' },
  { id: '01B', workspace: '/home/ada/code/siftd', project: 'siftd', model: 'gpt-6.2-astra', harness: 'codex_cli', started_at: '2026-11-19T09:00:00Z', prompts: 1, tokens: 800_000, cost: 0.4, tags: [], title: 'Rename the adapter interface.' },
  { id: '01C', workspace: '/home/ada/code/portal', project: 'portal', model: 'claude-opus-5-5', harness: 'claude_code', started_at: '2026-11-18T09:00:00Z', prompts: 5, tokens: 30_000_000, cost: 22, tags: [], title: 'Draw the reading room for the portal.' },
  { id: '01D', workspace: '/home/ada/code/portal', project: 'portal', model: 'gemini-4-neon', harness: 'antigravity_cli', started_at: '2026-11-17T09:00:00Z', prompts: 2, tokens: 400_000, cost: null, tags: [], title: 'Does the sqlite cache survive a restart?' },
  { id: '01E', workspace: '/home/ada/code/archive', project: 'archive', model: 'gpt-6.2-astra', harness: 'codex_cli', started_at: '2026-11-16T09:00:00Z', prompts: 0, preamble: true, tokens: 90_000, cost: 0.1, tags: [] },
];
const NO_ECONOMY = Object.fromEntries(['input', 'cache_read', 'cache_creation', 'cache_creation_5m', 'cache_creation_1h', 'output', 'reasoning'].map((k) => [`${k}_tokens`, 0]));
const five = () => raw.map(toConversation);
const COLUMNS = encodeRows([...raw].reverse().map((c) => ({ ...NO_ECONOMY, ...c })));

type Args = Parameters<typeof sift>[0];
type Asked = Partial<{ stack: string; draft: string; tray: string; arrange: string; openId: string; began: string; width: number; height: number; zone: string; folds: string; order: string }>;
/** The view's whole answer, once the server has answered its part (as `answered` and `sift` give it between them). */
const sieveOf = async (over: Asked = {}) => {
  const a = { stack: '', draft: '', tray: '', arrange: 'when', openId: '', began: '', width: 1440, height: 900, zone: 'UTC', folds: '', order: '', ...over };
  await loadCorpus();
  await answerStack(a.stack, a.draft, a.order);
  const args: Args = [a.stack, a.draft, a.tray, a.arrange, a.openId, a.began, a.width, a.height, a.zone, a.folds, a.order, 0, 0, 0, NOW];
  return sift(args, {} as never, {} as never) as Awaited<ReturnType<typeof sift>>;
};
/** The sieve, with every row of its list in `rows` (the view is given how many, and asks for those it shows). */
const ask = async (over: Asked = {}) => { const s = await sieveOf(over); return { ...s, rows: allRows(s.listSeq) }; };
const passagesOf = async (stack: string, draft: string) => {
  const s = await sieveOf({ stack, draft }), edition = await passages([stack, draft, s.listSeq, 0, -1], {} as never, {} as never);
  return listRows([s.listSeq, edition, 0, -1, -1], {} as never, {} as never) as Awaited<ReturnType<typeof listRows>>;
};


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
      const hits = raw.filter((c) => terms.every((t) => (c.title ?? '').toLowerCase().includes(t)));
      return Response.json({ conversations: hits.map((c) => ({ id: c.id })) });
    }
    if (url.pathname === '/api/v1/conversations') return new Response(COLUMNS);
    if (url.pathname === '/api/v1/search') {
      return Response.json({ results: [{ conversation_id: '01A', best_excerpt: 'Review the sqlite migration before we merge it.'.replace(/"?(\w+)/.exec(url.searchParams.get('q') ?? '')![1]!, '>>>$&<<<') }] });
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
    expect(e).toMatchObject({ vendor: 'openai', ore: 'ore.jade', title: '', turns: 1 });
    expect(toConversation({ id: 'x', model: 'kimi-k2' })).toMatchObject({ harness: 'unknown', vendor: 'moonshot', ore: 'ore.slate', name: '', at: 0 });
  });

  test('loaded once, newest first, as columns; a failure is not kept', async () => {
    seedCorpus(null);
    const list = await loadCorpus();
    expect(list.map((c) => c.id)).toEqual(['01A', '01B', '01C', '01D', '01E']);
    expect(asked).toEqual(['/api/v1/conversations?shape=columns&n=0']);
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
    putTag('01B', 'urgent', true);
    const after = await ask({ stack: '#urgent' });
    expect(after.kept).toBe(1);
    expect(after.rows[0]!.tags).toEqual(['urgent']);
  });
});

group('sifted', () => {
  test('bands: the first filter that holds each and where its catch goes when lifted', async () => {
    const s = await sifted('ws:siftd|by:openai', '', NOW, 'UTC');
    expect(s.tokens).toEqual(['ws:siftd', 'by:openai']);
    expect(s.committed).toBe(2);
    expect(s.band).toEqual([1, 2, 0, 0, 0]);
    expect(s.held).toEqual([3, 1]);
    expect(s.kept.map((c) => c.id)).toEqual(['01B']);
    const sieve = await ask({ stack: 'ws:siftd|by:openai' });
    expect(sieve.filters.slice(0, 2).map((m) => m.liftNote)).toEqual([
      'Remove it: 1 more in the pan, by:openai holds back 2',
      'Remove it: 1 more in the pan',
    ]);
  });

  test('the draft counts as a filter, after the committed ones', async () => {
    const s = await sifted('ws:portal', '  via:anti ', NOW, 'UTC');
    expect(s.tokens).toEqual(['ws:portal', 'via:anti']);
    expect(s.committed).toBe(1);
    expect(s.band).toEqual([0, 0, 1, 2, 0]);
  });

  const kept = async (stack: string, draft = '') => (await sifted(stack, draft, NOW, 'UTC')).kept.map((c) => c.id);
  test('typed together in either order, two filters keep what they keep typed one at a time', async () => {
    const each = ['in:siftd', 'in:"portal"', '-in:portal', 'via:codex', 'by:anthropic', '-by:anthropic', 'model:gpt', '#review', '$>1', '$<10', 'tokens:>1m', 'turns:>1', '7d', '2026-11-18', 'on:2026-11-17 .. 2026-11-19', 'at:9', 'sqlite', '"sqlite migration"', '-sqlite'];
    const alone = new Map<string, string[]>();
    for (const filter of each) alone.set(filter, await kept('', filter));
    expect(alone.get('in:"portal"')).toEqual(await kept('ws:portal'));
    const words = (filter: string) => /sqlite/.test(filter);
    let some = 0;
    for (const a of each) for (const b of each) {
      // Two runs of words side by side are one filter.
      if (a === b || (words(a) && words(b))) continue;
      const both = alone.get(a)!.filter((id) => alone.get(b)!.includes(id));
      expect([a, b, await kept('', `${a} ${b}`)]).toEqual([a, b, both]);
      if (both.length > 0) some++;
    }
    expect(some).toBeGreaterThan(100);
  });

  test('an address is not read as a draft is: each token is the one filter it always was', async () => {
    const s = await sifted('in:siftd migration|sqlite in:siftd|ws:my project|-tag:to do', '', NOW, 'UTC');
    expect(s.specs.map(({ kind, value, negate }) => [kind, value, negate])).toEqual([
      ['ws', 'siftd migration', false], ['text', 'sqlite in:siftd', false], ['ws', 'my project', false], ['tag', 'to do', true],
    ]);
  });

  test('a text filter asks the server once; a failed one passes everything and says so', async () => {
    const s = await sifted('sqlite', '', NOW, 'UTC');
    expect(s.kept.map((c) => c.id)).toEqual(['01A', '01D']);
    expect(s.failed).toEqual([false]);
    await sifted('sqlite|ws:portal', '', NOW, 'UTC');
    expect(asked.filter((p) => p.includes('search='))).toHaveLength(1);

    searchFails = true;
    const f = await sifted('ws:portal', 'migration', NOW, 'UTC');
    expect(f.failed).toEqual([false, true]);
    expect(f.kept.map((c) => c.id)).toEqual(['01C', '01D']);
    const sieve = await ask({ stack: 'ws:portal', draft: 'migration' });
    expect(sieve.filters.map((m) => m.state)).toEqual(['ok', 'error']);
    searchFails = false;
    const retried = await sifted('ws:siftd', 'migration', NOW, 'UTC');
    expect(retried.failed).toEqual([false, false]);
    expect(retried.kept.map((c) => c.id)).toEqual(['01A']);
  });

  test('on: in the viewer\'s zone', async () => {
    expect((await sifted('2026-11-19', '', NOW, 'UTC')).kept.map((c) => c.id)).toEqual(['01B']);
    expect((await sifted('2026-11-19', '', NOW, 'Pacific/Pago_Pago')).kept.map((c) => c.id)).toEqual(['01A']);
    expect((await sifted('2026-W47', '', NOW, 'UTC')).kept).toHaveLength(5);
  });
});

const SHAPES = {
  Sieve: ['ready', 'waits', 'total', 'kept', 'drawn', 'geo', 'filters', 'fieldSeq', 'via', 'by', 'arrange', 'bins', 'decades', 'level', 'order', 'sought', 'listSeq', 'rows', 'gutter', 'step', 'page', 'openRow', 'openTop', 'panRow', 'panTop', 'laneSeq', 'laneLines', 'aside', 'asideAll', 'asideKinds', 'people', 'subagents', 'tallyTokens', 'tallyCost', 'tallyWorkspaces', 'span', 'hints', 'worded', 'without', 'trayOf', 'trayKind', 'trayValue', 'trayHeld', 'tray', 'trayMore', 'trayNote', 'openAt', 'openHeld', 'openAside', 'prevId', 'nextId', 'viaShown', 'viaMore', 'byShown', 'byMore', 'shareBar'],
  Geo: ['wide', 'width', 'height', 'hopper', 'unit', 'screen', 'panX', 'panW', 'pad', 'head', 'assayY', 'assayH', 'fieldY', 'fieldH', 'axisH', 'listY', 'railW', 'spineX', 'stripH', 'stageH', 'slotW', 'ribbonH'],
  Filter: ['key', 'n', 'kind', 'value', 'plate', 'mark', 'asks', 'held', 'pass', 'grade', 'slot', 'drafted', 'state', 'x', 'readout', 'readLabs', 'readY', 'heldSaid', 'liftNote'],
  Decade: ['token', 'y', 'label'],
  Share: ['token', 'mark', 'name', 'count', 'pct', 'ore', 'on'],
  Bin: ['token', 'x', 'w', 'label', 'mark', 'kept', 'total', 'title'],
  Row: ['at', 'id', 'workspace', 'who', 'owner', 'task', 'opening', 'when', 'model', 'via', 'viaName', 'by', 'ore', 'turns', 'tokens', 'cost', 'tags', 'own', 'why', 'fold', 'swarm', 'swarmOf', 'run', 'sum', 'child', 'ghost', 'agent', 'failed', 'parentAt', 'said', 'before', 'hit', 'after'],
  List: ['from', 'to', 'above', 'below', 'laid', 'rows'],
  Hint: ['token', 'kind', 'value', 'mark', 'count'],
};
const keys = (o: object) => Object.keys(o).sort();

group('the sieve', () => {
  test('answers exactly its shape, all the way down', async () => {
    const s = await sieveOf({ stack: 'ws:siftd', draft: 'o', tray: 'ws:siftd' });
    expect(keys(s)).toEqual([...SHAPES.Sieve].sort());
    expect(keys(s.geo)).toEqual([...SHAPES.Geo].sort());
    for (const m of s.filters) expect(keys(m)).toEqual([...SHAPES.Filter].sort());
    for (const d of (await ask({ arrange: 'plate' })).decades) expect(keys(d)).toEqual([...SHAPES.Decade].sort());
    for (const x of [...s.via, ...s.by]) expect(keys(x)).toEqual([...SHAPES.Share].sort());
    for (const b of s.bins) expect(keys(b)).toEqual([...SHAPES.Bin].sort());
    const near = await passagesOf('ws:siftd', 'o');
    expect(keys(near)).toEqual([...SHAPES.List].sort());
    expect(near.rows.length).toBeGreaterThan(0);
    for (const r of [...near.rows, ...s.tray]) expect(keys(r)).toEqual([...SHAPES.Row].sort());
    expect(s.hints.length).toBeGreaterThan(0);
    for (const h of s.hints) expect(keys(h)).toEqual([...SHAPES.Hint].sort());
    expect(s.tray.length).toBeGreaterThan(0);
  });

  test('filters: each committed one, then the slot', async () => {
    const s = await ask({ stack: 'ws:siftd|via:codex' });
    expect(s.filters.map((m) => [m.key, m.n, m.kind, m.value, m.mark, m.held, m.pass, m.slot])).toEqual([
      ['ws:siftd', 1, 'in', 'siftd', '', 3, 2, false],
      ['via:codex', 2, 'via', 'codex', 'codex_cli', 1, 1, false],
      ['', 3, '', '', '', 0, 1, true],
    ]);
    expect(s.filters.map((m) => m.grade)).toEqual(['medium', 'medium', 'coarse']);
    expect(s.filters.map((m) => m.x)).toEqual([56, 56 + s.geo.unit, 56 + 2 * s.geo.unit]);
    expect(s.geo.panX).toBe(56 + 2 * s.geo.unit + s.geo.slotW);

    const d = await ask({ stack: 'ws:siftd', draft: ' -by:anthropic ' });
    expect(d.filters).toHaveLength(2);
    expect(d.filters[1]).toMatchObject({ key: '-by:anthropic', n: 2, kind: 'not by', value: 'Anthropic', mark: 'anthropic', held: 1, pass: 1, slot: true });
    expect(d.geo.slotW).toBe(d.geo.unit);
    expect(d.geo.panX).toBe(56 + 2 * d.geo.unit);
  });

  test('a draft of several shows every filter it would stand, each in its bay, the last in the slot; then they stand where they were shown', async () => {
    const s = await ask({ stack: 'ws:siftd', draft: 'sqlite 2026-11 via:cl' }), stood = await ask({ stack: 'ws:siftd|sqlite|2026-11|via:cl' });
    expect(s.filters.map((m) => [m.key, m.drafted, m.slot])).toEqual([['ws:siftd', false, false], ['sqlite', true, false], ['2026-11', true, false], ['via:cl', true, true]]);
    const told = (x: typeof s) => x.filters.slice(0, 4).map((m) => [m.kind, m.value, m.held, m.pass, m.x]);
    expect(told(s)).toEqual(told(stood));
    expect(s.rows.map((r) => r.id)).toEqual(stood.rows.map((r) => r.id));
    expect(targetsFor(s.fieldSeq)!).toMatchObject({ stack: 'ws:siftd|sqlite|2026-11', draft: 'via:cl' });
    // Suggestions are for the one in the slot, among what reaches it.
    expect(s.hints.map((h) => h.token)).toEqual((await ask({ stack: 'ws:siftd|sqlite|2026-11', draft: 'via:cl' })).hints.map((h) => h.token));
  });

  test('only the filter the hand is on is unfinished: a short word before a filter is looked for', async () => {
    await ask({ draft: 'in:siftd go' });
    expect(asked.filter((p) => p.includes('search='))).toEqual([]);
    await ask({ draft: 'go in:siftd' });
    expect(asked.filter((p) => p.includes('search='))).toHaveLength(1);
  });

  test('an empty pan says where words are looked for, and which standing filters would each let something through, the fewest first', async () => {
    const said = async (stack: string, draft = '') => { const s = await ask({ stack, draft }); return [s.kept, s.worded, s.without.map((h) => [h.token, h.count])]; };
    expect(await said('ws:portal|7d|migration')).toEqual([0, true, []]);
    expect(await said('ws:portal|migration')).toEqual([0, true, [['ws:portal', 1], ['migration', 2]]]);
    // What is being written is not one of them: it is cleared, not removed.
    expect(await said('ws:archive|$>1', 'sqlite')).toEqual([0, true, [['ws:archive', 1]]]);
    expect(await said('ws:archive', 'sqlite')).toEqual([0, true, [['ws:archive', 2]]]);
    expect(await said('ws:portal|#review')).toEqual([0, false, [['ws:portal', 1], ['#review', 2]]]);
    expect(await said('zzzxqv')).toEqual([0, true, [['zzzxqv', 5]]]);
    expect(await said('sqlite')).toEqual([2, false, []]);
  });

  test('what the pan is made of', async () => {
    const s = await ask({ stack: 'via:=codex_cli' });
    expect(s.via).toEqual([{ token: 'via:=codex_cli', mark: 'codex_cli', name: 'Codex CLI', count: 2, pct: '100%', ore: 'ink', on: true }]);
    const all = await ask();
    expect(all.via.map((x) => [x.token, x.count, x.pct, x.ore])).toEqual([
      ['via:=claude_code', 2, '40%', 'ink'], ['via:=codex_cli', 2, '40%', 'ink.soft'], ['via:=antigravity_cli', 1, '20%', 'ink.mute'],
    ]);
    expect(all.by.map((x) => [x.token, x.mark, x.name, x.ore, x.on])).toEqual([
      ['by:=anthropic', 'anthropic', 'Anthropic', 'ore.clay', false], ['by:=openai', 'openai', 'OpenAI', 'ore.jade', false], ['by:=google', 'google', 'Google', 'ore.lapis', false],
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
    expect(s.by[0]).toMatchObject({ token: 'by:=anthropic', pct: '97%' });
    expect(s.by.slice(1, 5).every((x) => x.pct === '<1%')).toBe(true);
    expect(s.by[5]).toEqual({ token: '', mark: 'unknown', name: 'other', count: s.by[5]!.count, pct: s.by[5]!.pct, ore: 'ore.slate', on: false });
    expect(s.via).toHaveLength(6);
    expect(s.via.map((x) => x.ore)).toEqual(['ink', 'ink.soft', 'ink.mute', 'ink.faint', 'ink', 'ink.soft']);
    expect(s.via[0]).toMatchObject({ token: 'via:=h0', mark: 'unknown', name: 'h0' });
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

  test('rows: every one kept, formatted', async () => {
    const s = await ask();
    expect(s.rows.map((r) => r.id)).toEqual(['01A', '01B', '01C', '01D', '01E']);
    expect(s.rows[0]).toEqual({
      at: 0, id: '01A', workspace: 'siftd', who: '', owner: '', task: '', opening: 'Review the sqlite migration before we merge it.', when: '20 Nov', model: 'claude-fable-5-2',
      via: 'claude_code', viaName: 'Claude Code', by: 'anthropic', ore: 'ore.clay', turns: '3 turns', tokens: '12.0M', cost: '$9.50', tags: ['review'], own: '', why: '',
      fold: '', swarm: 0, swarmOf: 0, run: false, sum: false, child: false, ghost: '', agent: '', failed: 0, parentAt: -1, said: '', before: '', hit: '', after: '',
    });
    expect(s.tallyTokens).toBe('43.3M');
    expect(s.tallyCost).toBe('$32.00');
    expect(s.tallyWorkspaces).toBe(3);
    expect(s.span).toBe('16 Nov – 20 Nov');
    expect(s.total).toBe(5);
    expect(s.kept).toBe(5);
    expect(s.drawn).toBe(5);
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

  test('the tray: what one filter is holding', async () => {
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
    seedCorpus(Array.from({ length: 100 }, (_, i) => toConversation({ id: `t${i}`, workspace: '/w/a', project: 'a', model: 'claude', started_at: new Date(NOW - i * 60_000).toISOString() })));
    const s = await ask({ stack: '-ws:a', tray: '-ws:a' });
    expect(s.tray).toHaveLength(60);
    expect(s.trayMore).toBe(40);
    expect(s.trayHeld).toBe(100);
  });

  test('the tray says why its filter holds each one; the list says nothing', async () => {
    const why = async (stack: string, tray = stack) => (await ask({ stack, tray })).tray.map((r) => [r.id, r.why]);
    expect(await why('$>1')).toEqual([['01B', '$0.40'], ['01D', 'unpriced'], ['01E', '$0.10']]);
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
    expect((await why('#review'))[0]).toEqual(['01B', 'no tag']);
    putTag('01A', 'keep', true);
    expect(await why('-#review')).toEqual([['01A', 'review, keep']]);
    expect(await why('sqlite')).toEqual([['01B', 'no mention'], ['01C', 'no mention'], ['01E', 'no mention']]);
    expect(await why('-sqlite')).toEqual([['01A', 'mentions it'], ['01D', 'mentions it']]);
    expect(await why('in:siftd|$<1', '$<1')).toEqual([['01A', '$9.50']]);
    const s = await ask({ stack: '$>1', tray: '$>1' });
    expect(s.rows.every((r) => r.why === '')).toBe(true);
  });

  test('the rows name the word they are here for: the last one standing, or the one being typed, and none turned over', async () => {
    for (const [stack, draft, hits] of [
      ['', '', ''], ['sqlite', '', 'sqlite'], ['ws:siftd', 'sqlite', 'sqlite'], ['ws:siftd|sqlite', 'via:claude', 'sqlite'],
      ['sqlite', 'migration', 'migration'], ['sqlite', 'migration re', 'migration'], ['-sqlite', '', ''], ['ws:siftd', 'via:codex', ''],
    ] as const) {
      const { rows } = await passagesOf(stack, draft);
      expect([stack, draft, [...new Set(rows.map((r) => r.hit).filter((h) => h !== ''))].join()]).toEqual([stack, draft, hits]);
    }
  });

  test('a filter that did not parse stands as odd; a failed search is still an error', async () => {
    const s = await ask({ stack: 'ws:siftd|on:yesterday', draft: 'sqlite' });
    expect(s.filters.map((m) => m.state)).toEqual(['ok', 'odd', 'ok']);
    expect(s.filters[1]).toMatchObject({ kind: 'mentions', value: 'on:yesterday' });
    expect((await ask({ draft: 'date:2026-11-20' })).filters[0]!.state).toBe('odd');
    expect((await ask({ draft: 'http://localhost' })).filters[0]!.state).toBe('ok');
    searchFails = true;
    seedCorpus(five());
    expect((await ask({ draft: 'date:2026-11-20' })).filters[0]!.state).toBe('error');
  });

  test('hints: none for an empty draft; a value\'s kind and name as its nameplate reads them', async () => {
    expect((await ask()).hints).toEqual([]);
    expect((await ask({ draft: 'co' })).hints).toEqual([
      { token: 'via:=claude_code', kind: 'via', value: 'Claude Code', mark: 'claude_code', count: 2 },
      { token: 'via:=codex_cli', kind: 'via', value: 'Codex CLI', mark: 'codex_cli', count: 2 },
    ]);
    expect((await ask({ draft: 'goo' })).hints).toEqual([{ token: 'by:=google', kind: 'by', value: 'Google', mark: 'google', count: 1 }]);
    expect((await ask({ draft: 'port' })).hints).toEqual([{ token: 'ws:=portal', kind: 'in', value: 'portal', mark: '', count: 2 }]);
    expect((await ask({ draft: 'rev' })).hints).toEqual([{ token: 'tag:=review', kind: 'tag', value: 'review', mark: '', count: 1 }]);
    expect((await ask({ stack: 'ws:siftd', draft: 'port' })).hints).toEqual([]);
  });

  test('hints: a prefix narrows them to its facet; with nothing after it, every value', async () => {
    const tokens = async (draft: string) => (await ask({ draft })).hints.map((h) => [h.token, h.kind, h.value, h.count]);
    expect(await tokens('via:')).toEqual([
      ['via:=claude_code', 'via', 'Claude Code', 2], ['via:=codex_cli', 'via', 'Codex CLI', 2], ['via:=antigravity_cli', 'via', 'Antigravity', 1],
    ]);
    expect(await tokens('via:cod')).toEqual([['via:=claude_code', 'via', 'Claude Code', 2], ['via:=codex_cli', 'via', 'Codex CLI', 2]]);
    expect(await tokens('harness:anti')).toEqual([['via:=antigravity_cli', 'via', 'Antigravity', 1]]);
    expect(await tokens('by:')).toEqual([['by:=anthropic', 'by', 'Anthropic', 2], ['by:=openai', 'by', 'OpenAI', 2], ['by:=google', 'by', 'Google', 1]]);
    expect(await tokens('in:')).toEqual([['ws:=portal', 'in', 'portal', 2], ['ws:=siftd', 'in', 'siftd', 2], ['ws:=archive', 'in', 'archive', 1]]);
    expect(await tokens('workspace:SIF')).toEqual([['ws:=siftd', 'in', 'siftd', 2]]);
    expect(await tokens('model:gpt')).toEqual([['model:=gpt-6.2-astra', 'model', 'gpt-6.2-astra', 2]]);
    expect((await tokens('model:')).map((h) => h[0])).toEqual(['model:=gpt-6.2-astra', 'model:=claude-fable-5-2', 'model:=claude-opus-5-5', 'model:=gemini-4-neon']);
    expect(await tokens('#')).toEqual([['tag:=review', 'tag', 'review', 1]]);
    expect(await tokens('tag:re')).toEqual([['tag:=review', 'tag', 'review', 1]]);
    expect(await tokens('by:co')).toEqual([]);
    expect(await tokens('date:')).toEqual([]);
    expect(readDraft('constructor:x')).toEqual({ negate: false, facet: null, needle: 'constructor:x' });
    expect(readDraft(' -#Rev ')).toEqual({ negate: true, facet: 'tag', needle: 'rev' });
  });

  test('hints: a leading - is carried onto the token, and the count is what it keeps', async () => {
    const tokens = async (draft: string) => (await ask({ draft })).hints.map((h) => [h.token, h.kind, h.value, h.count]);
    expect(await tokens('-via:')).toEqual([
      ['-via:=claude_code', 'not via', 'Claude Code', 3], ['-via:=codex_cli', 'not via', 'Codex CLI', 3], ['-via:=antigravity_cli', 'not via', 'Antigravity', 4],
    ]);
    expect(await tokens('-co')).toEqual([['-via:=claude_code', 'not via', 'Claude Code', 3], ['-via:=codex_cli', 'not via', 'Codex CLI', 3]]);
    expect(await tokens('-#')).toEqual([['-tag:=review', 'not tag', 'review', 4]]);
  });

  test('hints: each count is what its filter keeps when pressed, and no name inside another with it', async () => {
    const at = (id: string, workspace: string, model: string, tags: string[] = []) => toConversation({ id, workspace, project: workspace.split('/').pop(), model, harness: 'claude_code', started_at: '2026-11-20T10:00:00Z', tags });
    seedCorpus([
      at('u1', '/w/ui', 'gpt-6', ['review']), at('u2', '/x/ui', 'gpt-6-mini', ['review-later']), at('u3', '/w/build', 'gpt-6'),
      at('u4', '/w/guide', 'claude-opus', ['review', 'review-later']), at('u5', '/w/api', 'claude-opus'),
    ]);
    const ui = (await ask({ draft: 'in:ui' })).hints;
    expect(ui.map((h) => [h.token, h.count])).toEqual([['ws:=ui', 2], ['ws:=build', 1], ['ws:=guide', 1]]);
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
    seedCorpus(Array.from({ length: 30 }, (_, i) => toConversation({ id: `h${i}`, workspace: `/w/space${i % 12}`, project: `space${i % 12}`, model: 'claude', started_at: new Date(NOW - i * 60_000).toISOString() })));
    const s = await ask({ draft: 'in:space' });
    expect(s.hints).toHaveLength(8);
    expect(s.hints.every((h) => h.kind === 'in' && h.count > 0 && h.count < 30)).toBe(true);
    expect((await ask({ draft: 'by:' })).hints).toEqual([]);
    expect(hintsFor('-by:', (await sifted('', '', NOW, 'UTC')).all)).toEqual([]);
  });

  test('the field and its grains come from the table, every one, in corpus order', async () => {
    const s = await ask({ stack: 'by:openai' });
    expect(targetsFor(s.fieldSeq)!.ids).toEqual(['01A', '01B', '01C', '01D', '01E']);
    expect(s.arrange).toBe('when');
    expect(s.bins.reduce((n, b) => n + b.kept, 0)).toBe(2);
    const v = await ask({ stack: 'by:openai', arrange: 'via' });
    expect(v.arrange).toBe('via');
    expect(v.bins.map((b) => b.token)).toEqual(['via:=codex_cli', '+new']);
    const narrow = await ask({ width: 700 });
    expect(narrow.geo.wide).toBe(false);
    expect(targetsFor(narrow.fieldSeq)!.mode).toBe('strip');
    expect(narrow.drawn).toBe(5);
    expect(narrow.rows).toHaveLength(5);
  });

  test('a big corpus draws every grain and counts them all', async () => {
    const N = 20_000;
    seedCorpus(Array.from({ length: N }, (_, i) => toConversation({ id: `b${i}`, model: 'claude', started_at: new Date(NOW - i * 600_000).toISOString() })));
    const s = await sieveOf();
    expect(s.total).toBe(N);
    expect(s.kept).toBe(N);
    expect(s.drawn).toBe(N);
    expect(targetsFor(s.fieldSeq)!.n).toBe(N);
    expect(s.rows).toBe(N);
  });
});

test('the passage around the hit, for the last text filter, on the row it was found in', async () => {
  expect((await passagesOf('ws:siftd', '')).rows.every((r) => r.before + r.hit + r.after === '')).toBe(true);
  const { rows } = await passagesOf('ws:siftd|sqlite', '');
  expect(rows.map((r) => [r.id, r.before, r.hit, r.after])).toEqual([['01A', 'Review the ', 'sqlite', ' migration before we merge it.']]);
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


import { NEAR_DRAFT, NEAR_WORDS, fileSaid, plateLines, plateOf, whyHeld } from '../lib/sift';
import { parseFilter } from '../lib/filter';

const stamp = (m: number) => new Date(at('2026-11-20T10:00:00Z') + m * 60_000).toISOString();
const sub = (id: string, parent: string, m: number, over: object = {}) => ({
  id, workspace: '/w/siftd', project: 'siftd', model: 'claude-opus-5-5', harness: 'claude_code', started_at: stamp(m), prompts: 1, tokens: 1000, cost: 1, tags: [],
  parent_id: parent, links: [{ kind: 'subagent', parent_id: parent }], agent_type: 'Explore', agent_description: `task ${id}`, title: `open ${id}`, ...over,
});
const root = (id: string, m: number, over: object = {}) => ({
  id, workspace: '/w/siftd', project: 'siftd', model: 'claude-opus-5-5', harness: 'claude_code', started_at: stamp(m), prompts: 1, tokens: 1000, cost: 1, tags: [], title: `open ${id}`, ...over,
});

function swarmCorpus(more = 0) {
  return [
    root('R', 100),
    sub('K3', 'P', 60, { cost: null, tokens: 3000 }),
    sub('K2', 'P', 30, { tokens: 2000, title: 'task K2' }),
    sub('K1', 'P', 10, { tokens: 1000, title: '' }),
    root('P', 0, { tokens: 4000, cost: 4 }),
    root('Q', -50),
    ...Array.from({ length: more }, (_, i) => root(`Z${i}`, -100 - i)),
  ].map(toConversation);
}

group('threads and rows', () => {
  test('a parent and its kept sub-agents are one thread, by the parent\'s start, children newest first as the list is', async () => {
    seedCorpus(swarmCorpus());
    const s = await sifted('', '', NOW, 'UTC');
    const threads = threadsOf(s);
    expect(threads.map((t) => [t.head.id, t.ghost, t.kids.map((k) => k.id)])).toEqual([['R', false, []], ['P', false, ['K3', 'K2', 'K1']], ['Q', false, []]]);
  });

  test('five to twelve kept: the swarm is open, each child under its parent with its own figures', async () => {
    const s = await ask({});
    expect(s.rows.map((r) => r.id)).toEqual(['01A', '01B', '01C', '01D', '01E']);
    seedCorpus(swarmCorpus());
    const open = await ask({});
    expect(open.rows.map((r) => r.id)).toEqual(['R', 'P', 'K3', 'K2', 'K1', 'Q']);
    expect(open.rows[1]).toMatchObject({ fold: 'open', swarm: 3, swarmOf: 3, sum: false, child: false, tokens: '4.0k', cost: '$4.00', said: '3 sub-agents, unfolded' });
    expect(open.rows[2]).toMatchObject({ child: true, agent: 'Explore', parentAt: 1, fold: '', said: 'Sub-agent of open P' });
    expect(open.rows.slice(1, 5).map((r) => [r.task, r.opening])).toEqual([['', 'open P'], ['task K3', 'open K3'], ['task K2', ''], ['task K1', '']]);
    expect([open.kept, open.subagents]).toEqual([6, 3]);
  });

  test('a child given no task and with no title goes by its agent type; with no type, by nothing (the view uses the workspace)', async () => {
    seedCorpus([root('P', 0), sub('K', 'P', 5, { title: '', agent_description: null }), sub('J', 'P', 6, { title: '', agent_type: undefined, agent_description: null })].map(toConversation));
    const s = await ask({});
    expect(s.rows.map((r) => r.opening)).toEqual(['open P', '', 'Explore']);
  });

  test('more than twelve kept: folded by default, one row with Σ figures, ◆ counts; the count stays in conversations', async () => {
    seedCorpus(swarmCorpus(OPEN_BELOW));
    const s = await ask({});
    expect(s.kept).toBe(6 + OPEN_BELOW);
    expect(s.subagents).toBe(3);
    expect(s.rows.slice(0, 3).map((r) => r.id)).toEqual(['R', 'P', 'Q']);
    expect(s.rows[1]).toMatchObject({ fold: 'closed', swarm: 3, swarmOf: 3, sum: true, tokens: '10.0k', cost: '$6.00', said: '3 sub-agents, folded' });
  });

  test('unfolded by a choice, folded by a choice, over the default either way', async () => {
    seedCorpus(swarmCorpus(OPEN_BELOW));
    const opened = await ask({ folds: '+P' });
    expect(opened.rows.map((r) => r.id).slice(0, 6)).toEqual(['R', 'P', 'K3', 'K2', 'K1', 'Q']);
    expect(opened.rows[1]).toMatchObject({ fold: 'open', sum: false });
    seedCorpus(swarmCorpus());
    expect((await ask({ folds: '-P' })).rows.map((r) => r.id)).toEqual(['R', 'P', 'Q']);
    expect(foldChoices('+a,-b,+c,junk,,-').size).toBe(3);
    expect(foldChoices('+a,-a').get('a')).toBe(false);
    expect(foldChoices('').size).toBe(0);
  });

  test('a filter that holds the parent and keeps the children: a dim header, uncounted, over them', async () => {
    seedCorpus(swarmCorpus());
    const s = await ask({ stack: 'is:subagent' });
    expect([s.kept, s.subagents]).toEqual([3, 3]);
    expect(s.rows.map((r) => r.id)).toEqual(['P', 'K3', 'K2', 'K1']);
    expect(s.rows[0]).toMatchObject({ ghost: 'held back', fold: '', swarm: 3, swarmOf: 3, said: 'Held back by a filter; 3 sub-agents kept' });
    expect(s.rows[1]).toMatchObject({ child: true, parentAt: 0 });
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
    // It keeps none of the agents, and its row still says how many were sent, as with no filter, with nothing to unfold.
    const [sent, whole] = [(await ask({ stack: 'has:agents' })).rows, (await ask({})).rows.find((r) => r.id === 'P')!];
    expect(sent.map((r) => [r.id, r.swarm, r.swarmOf, r.fold, r.sum, r.said])).toEqual([['P', whole.swarm, 3, '', false, '3 sub-agents, none kept']]);
  });

  test('reading: the swarm of the open conversation stands open, the order is the list\'s, and the rail shows it', async () => {
    seedCorpus(swarmCorpus(OPEN_BELOW));
    const s = await ask({ openId: 'K2' });
    expect(s.rows.map((r) => r.id).slice(0, 6)).toEqual(['R', 'P', 'K3', 'K2', 'K1', 'Q']);
    expect(s.openAt).toBe(3);
    expect([s.prevId, s.nextId]).toEqual(['K3', 'K1']);
    const first = await ask({ openId: 'R' });
    expect([first.prevId, first.nextId]).toEqual(['', 'P']);
    expect((await ask({ openId: 'K1' })).nextId).toBe('Q');
  });

  test('a conversation whose parent is not in the archive stands alone', async () => {
    seedCorpus([root('R', 1), sub('O', 'gone', 0)].map(toConversation));
    const s = await ask({});
    expect(s.rows.map((r) => [r.id, r.child, r.fold])).toEqual([['R', false, ''], ['O', false, '']]);
    expect(s.subagents).toBe(1);
  });

  test('swarms and the tray: a tray lists flat rows', async () => {
    seedCorpus(swarmCorpus());
    const s = await ask({ stack: 'is:root', tray: 'is:root' });
    expect(s.tray.map((r) => [r.id, r.child, r.fold])).toEqual([['K3', false, ''], ['K2', false, ''], ['K1', false, '']]);
    expect(s.tray.map((r) => r.why)).toEqual(['sub-agent, Explore', 'sub-agent, Explore', 'sub-agent, Explore']);
  });
});

group('nameplates and reasons for the new filters', () => {
  const one = (over: object = {}) => toConversation({
    id: 'x', workspace: '/w/siftd', project: 'siftd', model: 'claude-opus-5-5', harness: 'claude_code', started_at: '2026-11-20T22:10:00Z', prompts: 1, tokens: 1, cost: 1,
    branch: 'feat/sieve', error_count: 2, tool_calls: { 'file.edit': 3, 'shell.execute': 2 }, tool_errors: { 'file.edit': 2 }, tool_tags: { 'shell:vcs': 2 },
    parent_id: 'p', links: [{ kind: 'subagent', parent_id: 'p' }], agent_type: 'Explore', ...over,
  });
  const why = (token: string, zone = 'UTC') => whyHeld(parseFilter(token), one(), zone);

  test('a plate says what the filter tests', () => {
    expect(plateOf(parseFilter('is:subagent'))).toEqual({ kind: 'is', value: 'subagent' });
    expect(plateOf(parseFilter('-has:error'))).toEqual({ kind: 'not has', value: 'error' });
    expect(plateOf(parseFilter('tool:edit'))).toEqual({ kind: 'used tool', value: 'edit' });
    expect(plateOf(parseFilter('shell:git'))).toEqual({ kind: 'shell', value: 'vcs' });
    expect(plateOf(parseFilter('who:ada'))).toEqual({ kind: 'who', value: 'ada' });
    expect(plateOf(parseFilter('on:2026-11-10..2026-11-17'))).toEqual({ kind: 'during', value: '10 Nov – 17 Nov 2026' });
    expect(plateOf(parseFilter('at:21-02'))).toEqual({ kind: 'at', value: '21:00 – 02:59' });
  });

  test('a plate takes a second line, at a separator, before it cuts a name', () => {
    expect([plateLines('claude-opus-5', 11), plateLines('claude-opus-5-5', 11)]).toEqual([['claude-', 'opus-5'], ['claude-', 'opus-5-5']]);
    expect([plateLines('siftd', 11), plateLines('sqlite lock', 11), plateLines('sqlite lock expiry', 11), plateLines('shell:test', 6)]).toEqual([['siftd'], ['sqlite lock'], ['sqlite lock', 'expiry'], ['shell:', 'test']]);
    // Two lines do not hold it: cut at the end. No separator in reach: both ends, since names that begin alike end apart.
    expect(plateLines('claude-haiku-4-5-20251001', 11)).toEqual(['claude-', 'haiku-4-5-…']);
    expect([plateLines('claude-opus-5-5', 5), plateLines('consolidation', 11)]).toEqual([['clau…', '…5-5'], ['consolidat…']]);
    const names = ['a', 'claude-opus-5-5', 'ui/lib/field/strata.ts', 'the last words of a long search', 'gemini_4_neon_high', '2026-11-10..2026-11-17', '-', '---------------', 'averyveryverylongwordindeed'];
    for (const name of names) for (let room = 3; room < 24; room++) {
      const lines = plateLines(name, room), whole = !lines.join('').includes('…');
      expect([name, room, lines.length <= 2, lines.every((line) => line !== '' && line.length <= room)]).toEqual([name, room, true, true]);
      if (whole) expect([name, room, lines.join('').replaceAll(' ', '')]).toEqual([name, room, name.replaceAll(' ', '')]);
      if (name.length <= room) expect([name, room, lines]).toEqual([name, room, [name]]);
    }
    expect([fileSaid('ui/lib/corpus.ts'), fileSaid('src/siftd/index/columns.py')]).toEqual(['ui/lib/corpus.ts', '…/columns.py']);
  });

  test('a ~ draft waits for Return; a committed one is its text, or says it went by words', () => {
    const near = parseFilter('~migration plan');
    expect(plateOf(near, { draft: true })).toEqual({ kind: 'near', value: NEAR_DRAFT });
    expect(NEAR_DRAFT).toBe('Return to search');
    expect(plateOf(near)).toEqual({ kind: 'near', value: 'migration plan' });
    expect(plateOf(near, { words: true }).value).toContain(NEAR_WORDS);
    expect(NEAR_WORDS).toBe('by words: no meaning index here');
  });

  test('why a filter holds a conversation, in words', () => {
    expect(why('is:subagent')).toBe('sub-agent, Explore');
    expect(why('is:root')).toBe('sub-agent, Explore');
    expect(whyHeld(parseFilter('is:subagent'), one({ parent_id: undefined, links: undefined }), 'UTC')).toBe('no parent');
    expect(whyHeld(parseFilter('has:error'), one({ error_count: 0 }), 'UTC')).toBe('no failure');
    expect(whyHeld(parseFilter('has:agents'), one(), 'UTC')).toBe('no sub-agents');
    expect(whyHeld(parseFilter('-has:agents'), one(), 'UTC')).toBe('sent out sub-agents');
    expect(why('has:error')).toBe('2 failed');
    expect(why('tool:edit')).toBe('file.edit ×3');
    expect(why('failed:edit')).toBe('file.edit ×2 failed');
    expect(why('shell:vcs')).toBe('shell:vcs ×2');
    expect(why('branch:feat')).toBe('feat/sieve');
    expect(why('agent:expl')).toBe('Explore');
    expect(whyHeld(parseFilter('who:bob'), one({ owner: 'ada' }), 'UTC')).toBe('ada');
    expect(why('who:bob')).toBe('nobody recorded');
    expect(why('at:22')).toBe('22:10');
    expect(why('at:22', 'Africa/Maputo')).toBe('00:10');
    expect(why('dow:fri')).toBe('Friday');
    expect(why('dow:fri', 'Africa/Maputo')).toBe('Saturday');
    expect(why('on:2026-11-20T22:00..22:30')).toBe('20 Nov 2026 22:10');
    expect(whyHeld(parseFilter('~x'), one(), 'UTC', new Map([['x', 0.714]]))).toBe('near, 0.71');
    expect(whyHeld(parseFilter('~x'), one(), 'UTC', new Map())).toBe('not near');
  });
});

group('suggestions for the new filters', () => {
  const list = [
    { id: 'a', tool_calls: { 'file.edit': 1, 'shell.execute': 2 }, tool_errors: { 'shell.execute': 1 }, error_count: 1, tool_tags: { 'shell:vcs': 2 }, branch: 'main' },
    { id: 'b', tool_calls: { edit_file: 1 }, branch: 'feat/sieve' },
    { id: 'c', agent_type: 'Explore', parent_id: 'a', links: [{ kind: 'subagent', parent_id: 'a' }] },
    { id: 'd', agent_type: 'general-purpose', parent_id: 'a', links: [{ kind: 'subagent', parent_id: 'a' }] },
    { id: 'e' },
  ].map((c) => toConversation({ model: 'claude', started_at: '2026-11-20T10:00:00Z', ...c }));
  const parents = new Set(['a']);
  /** The same, where a and c are Ada's and b is Bob's; nobody is recorded for the others. */
  const ours = list.map((c) => ({ ...c, owner: ({ a: 'ada', b: 'bob', c: 'ada' } as Record<string, string>)[c.id] ?? '' }));
  const counts = (draft: string) => Object.fromEntries(hintsFor(draft, list, parents).map((h) => [h.token, h.count]));

  test('a prefix lists the values it takes, with what each would keep', () => {
    expect(counts('is:')).toEqual({ 'is:root': 3, 'is:subagent': 2 });
    expect(counts('has:')).toEqual({ 'has:error': 1, 'has:agents': 1 });
    expect(counts('tool:')).toEqual({ 'tool:=file.edit': 1, 'tool:=shell.execute': 1, 'tool:=edit_file': 1 });
    expect(counts('failed:')).toEqual({ 'failed:=shell.execute': 1 });
    expect(counts('shell:')).toEqual({ 'shell:=vcs': 1 });
    expect(counts('branch:')).toEqual({ 'branch:=main': 1, 'branch:=feat/sieve': 1 });
    expect(counts('agent:')).toEqual({ 'agent:=Explore': 1, 'agent:=general-purpose': 1 });
    expect(Object.fromEntries(hintsFor('who:', ours, parents).map((h) => [h.token, h.count]))).toEqual({ 'who:=ada': 2, 'who:=bob': 1 });
    expect(hintsFor('bob', ours, parents).map((h) => [h.token, h.kind, h.value])).toEqual([['who:=bob', 'who', 'bob']]);
    // On a machine of one's own nobody is recorded, and there is nobody to offer; nor is the one whose all of it is.
    expect([counts('who:'), hintsFor('who:', list.map((c) => ({ ...c, owner: 'ada' })), parents)]).toEqual([{}, []]);
    expect(counts('dow:')).toEqual({});
  });

  test('a needle narrows; a leading - turns each over and counts what it would keep', () => {
    expect(counts('tool:edit')).toEqual({ 'tool:=file.edit': 1, 'tool:=edit_file': 1 });
    expect(counts('-is:')).toEqual({ '-is:root': 2, '-is:subagent': 3 });
    expect(counts('agent:exp')).toEqual({ 'agent:=Explore': 1 });
  });

  test('weekdays are the viewer\'s', () => {
    expect(Object.keys(hintsFor('dow:', [list[0]!, list[1]!], parents, 'UTC'))).toEqual([]);
    const two = [...list, toConversation({ id: 'z', model: 'claude', started_at: '2026-11-21T10:00:00Z' })];
    expect(hintsFor('dow:', two, parents, 'UTC').map((h) => [h.token, h.count])).toEqual([['dow:fri', 5], ['dow:sat', 1]]);
    expect(hintsFor('dow:', two, parents, 'Pacific/Kiritimati').map((h) => [h.token, h.count])).toEqual([['dow:sat', 5], ['dow:sun', 1]]);
  });

  test('a bare word offers them too, after the older facets', () => {
    const errors = list.map((c, i) => i === 0 ? { ...c, name: 'errors', workspace: '/w/errors' } : c);
    expect(hintsFor('err', errors, parents).map((h) => h.token)).toEqual(['ws:=errors', 'has:error']);
    expect(hintsFor('port', list, parents).map((h) => h.token)).toEqual([]);
  });
});

group('the meaning filter in a sift', () => {
  const searchBody = (mode: string) => Response.json({ mode, view: 'conversations', results: [{ conversation_id: '01C', max_score: 0.712, best_excerpt: 'The reading room is drawn.' }, { conversation_id: '01A', max_score: 0.5, best_excerpt: 'Merge the migration.' }] });
  const withSearch = (mode: string) => {
    const inner = globalThis.fetch;
    globalThis.fetch = (async (input: Request | string) => {
      const url = new URL(typeof input === 'string' ? input : input.url);
      if (url.pathname === '/api/v1/search' && url.searchParams.get('mode') === 'auto' && url.searchParams.get('q') === 'plan') { asked.push(url.pathname + url.search); return searchBody(mode); }
      return inner(input);
    }) as typeof fetch;
  };

  test('it takes all that follows it, and says so when a filter is among that', async () => {
    const states = async (stack: string, draft = '') => (await ask({ stack, draft })).filters.filter((m) => m.key !== '').map((m) => [m.key, m.state]);
    expect(await states('', 'in:siftd ~lease expiry')).toEqual([['ws:siftd', 'ok'], ['~lease expiry', 'unasked']]);
    expect(await states('~lease 7d', '~lease expiry in:siftd')).toEqual([['~lease 7d', 'within'], ['~lease expiry in:siftd', 'within']]);
  });

  test('a draft: the slot says it waits; nothing is asked; everything passes', async () => {
    withSearch('hybrid');
    const s = await ask({ draft: '~plan' });
    expect(s.filters[0]).toMatchObject({ kind: 'near', value: 'Return to search', slot: true, state: 'unasked' });
    expect(s.kept).toBe(5);
    expect(asked.filter((a) => a.startsWith('/api/v1/search'))).toEqual([]);
  });

  test('committed: the server\'s order, each row\'s score in words, one search however often it is drawn again', async () => {
    withSearch('hybrid');
    const s = await ask({ stack: '~plan' });
    expect(s.filters[0]).toMatchObject({ kind: 'near', value: 'plan', slot: false, held: 3 });
    expect(s.rows.map((r) => [r.id, r.why])).toEqual([['01C', 'near, 0.71'], ['01A', 'near, 0.50']]);
    await ask({ stack: '~plan', width: 1200 });
    await ask({ stack: '~plan|ws:siftd' });
    expect(asked.filter((a) => a.startsWith('/api/v1/search'))).toHaveLength(1);
    const flipped = await ask({ stack: '-~plan', tray: '-~plan' });
    expect(flipped.tray.map((r) => [r.id, r.why])).toEqual([['01A', 'near, 0.50'], ['01C', 'near, 0.71']]);
    const tray = await ask({ stack: '~plan', tray: '~plan' });
    expect(tray.tray.map((r) => r.why)).toEqual(['not near', 'not near', 'not near']);
  });

  test('a row with no nearness of its own says so, so the column of it holds', async () => {
    withSearch('hybrid');
    seedCorpus([root('P', 0), sub('01C', 'P', 10), sub('01A', 'P', 20)].map(toConversation).sort((x, y) => y.at - x.at));
    const s = await ask({ stack: '~plan' });
    expect(allRows(s.listSeq).map((r) => [r.id, r.ghost, r.why])).toEqual([['P', 'held back', '–'], ['01C', '', 'near, 0.71'], ['01A', '', 'near, 0.50']]);
    expect((await ask()).rows.map((r) => r.why)).toEqual(['', '', '']);
  });

  test('best first, a swarm\'s agents are in that order too, and folded it stands, and is scored, by the nearest of them', async () => {
    withSearch('hybrid');
    // 01C is nearer (0.71) than 01A (0.50); 01B is not near at all.
    const swarm = [root('01A', 0), sub('01C', '01A', 10), sub('01B', '01A', 20), ...Array.from({ length: OPEN_BELOW }, (_, i) => root(`Z${i}`, -100 - i))].map(toConversation).sort((x, y) => y.at - x.at);
    seedCorpus(swarm);
    const rows = async (over: Asked) => (await ask({ stack: '~plan', ...over })).rows.map((r) => [r.id, r.why]);
    expect(await rows({ folds: '-01A' })).toEqual([['01A', 'near, ◆0.71']]);
    expect(await rows({ folds: '+01A' })).toEqual([['01A', 'near, 0.50'], ['01C', 'near, 0.71']]);
    // One the search ranked nothing of comes after those it did, the last begun first; by date, all are so.
    const s = await sifted('', '', NOW, 'UTC'), order = (rank?: ReadonlyMap<string, number>) => threadsOf(s, rank).find((t) => t.head.id === '01A')!.kids.map((k) => k.id);
    expect([order(), order(new Map([['01C', 0], ['01A', 1]])), order(new Map([['01B', 0], ['01C', 1]]))]).toEqual([['01B', '01C'], ['01C', '01B'], ['01B', '01C']]);
  });

  test('answered by words: the plate says so and the filter still works', async () => {
    withSearch('fts');
    const s = await ask({ stack: '~plan' });
    expect(s.filters[0]!.value).toContain('by words: no meaning index here');
    expect(s.filters[0]).toMatchObject({ plate: 'plan', state: 'words' });
    expect(s.rows.map((r) => r.why)).toEqual(['word match, 0.71', 'word match, 0.50']);
    expect(s.kept).toBe(2);
  });

  test('a row\'s passage is asked for without logging (it is not a search the owner made); a meaning\'s is in the answer already had', async () => {
    withSearch('hybrid');
    await passagesOf('sqlite', '');
    expect(asked.filter((a) => a.startsWith('/api/v1/search') && !a.includes('log=false'))).toEqual([]);
    asked = [];
    const { rows } = await passagesOf('~plan', '');
    expect(rows.map((r) => [r.id, r.before !== '']).sort()).toEqual([['01A', true], ['01C', true]]);
    expect(asked.filter((a) => a.startsWith('/api/v1/search'))).toHaveLength(1);
    asked = [];
    await passagesOf('~plan', '');
    expect(asked).toEqual([]);
  });
});
