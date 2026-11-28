import { afterEach, expect, test } from 'bun:test';
import { assayOf, assay, forgetStats, type Stats } from '../lib/assay';
import { configure, seedCorpus, type Conversation } from '../lib/corpus';

const OFFSET = 120; // UTC+2
const EPOCH = Date.UTC(2026, 10, 28, 12, 0);
const at = (m: number, d: number, h = 12, min = 0) => Date.UTC(2026, m - 1, d, h, min);

let n = 0;
function conv(over: Partial<Conversation> & { at: number }): Conversation {
  n++;
  const model = over.model ?? 'claude-opus-5-5';
  const vendor = over.vendor ?? 'anthropic';
  return {
    id: `c${n}`, workspace: '/w/siftd', name: 'siftd', model, vendor, harness: 'claude_code', opening: `open ${n}`,
    ore: vendor === 'anthropic' ? 'ore.clay' : vendor === 'openai' ? 'ore.jade' : 'ore.lapis',
    turns: 2, tokens: 50_000, cost: 1, tags: [], ...over,
  };
}
const gpt = { model: 'GPT-6.2-Astra', vendor: 'openai', harness: 'codex_cli' };
const gem = { model: 'gemini-3', vendor: 'google', harness: 'codex_cli' };

// Sat 31 Oct 21:00Z is Sat 23:00 local (W44, Oct); Sun 1 Nov 22:30Z is Mon 2 Nov 00:30 local (W45, Nov).
const kept: Conversation[] = [
  conv({ at: at(10, 31, 21), tokens: 5_000, cost: 0.5 }),
  conv({ at: at(11, 1, 22, 30), tokens: 120_000, cost: 2, tags: ['review', 'fix'], ...gpt, workspace: '/w/a|b', name: 'a|b' }),
  conv({ at: at(11, 3, 11), tokens: 2_000_000, cost: 40, tags: ['review'], name: 'api', workspace: '/w/api' }),
  conv({ at: at(11, 3, 11, 30), tokens: 900_000, cost: null, ...gem }),
  conv({ at: at(11, 17, 11), tokens: 50_000_000, cost: 300, name: 'api', workspace: '/w/api', turns: 1000 }),
  conv({ at: at(11, 17, 12), tokens: 200_000_000, cost: 90, ...gpt }),
  conv({ at: at(11, 18, 8), tokens: 20_000, cost: 0.2, ...gpt, name: 'web', workspace: '/w/web' }),
  conv({ at: at(11, 19, 9), tokens: 8_000_000, cost: 12, tags: ['fix'] }),
  conv({ at: at(11, 20, 10), tokens: 400_000, cost: 3, harness: 'aider' }),
  conv({ at: at(11, 21, 10), tokens: 25_000, cost: 0.1, ...gem, name: 'web', workspace: '/w/web' }),
  conv({ at: at(11, 22, 10), tokens: 10_000, cost: 0.05, tags: ['x'] }),
  conv({ at: at(11, 27, 22), tokens: 1_500_000, cost: 6, ...gpt, name: 'web', workspace: '/w/web' }),
];

const stats: Stats = {
  db_size_bytes: 688852992, last_ingest_at: '2026-11-28T07:40:06.768035+00:00',
  counts: { conversations: 472, prompts: 2870, responses: 36817, tool_calls: 39734, workspaces: 52, models: 28 },
  top_tools: [{ name: 'read', usage_count: 10 }, { name: 'shell.execute', usage_count: 40 }],
};
const run = (weigh = 'count', stack = '', st: Stats | null = stats, list = kept, width = 1440) =>
  assayOf(list, list, { stack, weigh, epoch: EPOCH, offset: OFFSET, width, stats: st });

test('facts', () => {
  const a = run();
  expect(a.ready).toBe(true);
  expect(a.facts.map((f) => f.label)).toEqual(['conversations', 'tokens', 'cost', 'workspaces', 'turns', 'days']);
  expect(a.facts[0]!.value).toBe('12');
  expect(a.facts[1]!.value).toBe('263M');
  expect(a.facts[2]!.value).toBe('$453.85');
  expect(a.facts[3]!.value).toBe('4');
  expect(a.facts[4]!.value).toBe('1,022');
  expect(a.facts[5]!.value).toBe('10');
  expect(run('nonsense').weigh).toBe('count');
});

// A span over 62 days draws week by week: one early conversation stretches `kept`, and the
// last five weeks are the ones the tests below read.
const stretched = [conv({ at: at(8, 1), tokens: 1, cost: 0 }), ...kept];
const lastWeeks = (weigh = 'count') => run(weigh, '', stats, stretched).weeks.slice(-5);

test('weeks include empty ones and read in local time', () => {
  const w = lastWeeks();
  expect(w.map((x) => x.key)).toEqual(['2026-W44', '2026-W45', '2026-W46', '2026-W47', '2026-W48']);
  expect(w[0]!.token).toBe('on:2026-W44');
  // Monday's day, month first on a new month; a month label is wider than its bar, so it crowds out the next
  expect(w.map((x) => x.label)).toEqual(['26', '2 Nov', '', '16', '23']);
  expect(w[2]!.parts).toEqual([]);
  expect(w[2]!.title).toBe('week 46, 2026 · 0 conversations · 0 tokens · $0.00');
  expect(w[0]!.title).toBe('week 44, 2026 · 1 conversation · 5.0k tokens · $0.50');
  // 1 Nov 22:30Z is Monday locally: it is in W45 with the 3 Nov pair, not in W44.
  expect(w[1]!.title).toContain('3 conversations');
  expect(w[3]!.title).toBe('week 47, 2026 · 7 conversations · 258M tokens · $405.35');
});

test('week parts: order, heights', () => {
  const w = lastWeeks();
  expect(w[1]!.parts.map((p) => p.ore)).toEqual(['ore.clay', 'ore.jade', 'ore.lapis']);
  const totals = w.map((x) => x.parts.reduce((s, p) => s + p.h, 0));
  expect(Math.max(...totals)).toBeCloseTo(128, 6);
  for (const x of w) for (const p of x.parts) expect(p.h).toBeGreaterThanOrEqual(2);
  expect(w[0]!.parts).toEqual([{ ore: 'ore.clay', h: 128 / 7 }]);
  // by tokens the tallest week is W47
  const t = lastWeeks('tokens').map((x) => x.parts.reduce((s, p) => s + p.h, 0));
  expect(t.indexOf(Math.max(...t))).toBe(3);
  expect(Math.max(...t)).toBeCloseTo(128, 6);
});

test('week cap keeps the most recent 60', () => {
  const long = Array.from({ length: 80 }, (_, i) => conv({ at: at(1, 5) + i * 7 * 86_400_000 }));
  const w = run('count', '', null, long).weeks;
  expect(w.length).toBe(60);
  expect(w[59]!.parts.length).toBe(1);
  expect(w[0]!.label).not.toBe('');
  expect(w[0]!.label).toMatch(/^\d+ [A-Z][a-z]{2}$/);
});

test('a span over 62 days stays week by week', () => {
  const a = run('count', '', stats, stretched);
  expect(a.period).toBe('week');
  expect(a.weeks[0]!.key).toBe('2026-W31');
  expect(a.weeks[0]!.label).toBe('27 Jul'); // 1 Aug is a Saturday; its week starts Mon 27 Jul
  // exactly 62 local days is still day by day, 63 is not
  const day = 86_400_000;
  const edge = (days: number) => run('count', '', null, [conv({ at: at(9, 1, 10) }), conv({ at: at(9, 1, 10) + (days - 1) * day })]);
  expect(edge(62).period).toBe('day');
  expect(edge(62).weeks.length).toBe(62);
  expect(edge(63).period).toBe('week');
});

test('a short span is day by day, empty days included', () => {
  const a = run();
  expect(a.period).toBe('day');
  const w = a.weeks;
  // 31 Oct 23:00 local .. 28 Nov 00:00 local: 29 days
  expect(w.length).toBe(29);
  expect(w[0]!.key).toBe('2026-10-31');
  expect(w[0]!.token).toBe('on:2026-10-31');
  expect(w[28]!.key).toBe('2026-11-28');
  expect(w[1]!.key).toBe('2026-11-01');
  expect(w[0]!.title).toBe('Sat 31 Oct 2026 · 1 conversation · 5.0k tokens · $0.50');
  // 1 Nov 22:30Z is 2 Nov 00:30 local
  expect(w[1]!.parts).toEqual([]);
  expect(w[1]!.title).toBe('Sun 1 Nov 2026 · 0 conversations · 0 tokens · $0.00 · no conversations');
  expect(w[2]!.title).toBe('Mon 2 Nov 2026 · 1 conversation · 120k tokens · $2.00');
  expect(w[17]!.key).toBe('2026-11-17');
  expect(w[17]!.title).toBe('Tue 17 Nov 2026 · 2 conversations · 250M tokens · $390.00');
  const tops = w.map((x) => x.parts.reduce((s, p) => s + p.h, 0));
  expect(Math.max(...tops)).toBeCloseTo(128, 6);
  for (const x of w) for (const p of x.parts) expect(p.h).toBeGreaterThanOrEqual(2);
});

test('day labels: day first, month on the first slot and the first of a month', () => {
  const l = run().weeks.map((x) => x.label);
  // wide window, 29 slots at 47 px: a "31 Oct" label (55 px) crowds out slot 1's "1 Nov", which is then placed only if it fits
  expect(l[0]).toBe('31 Oct');
  expect(l[1]).toBe(''); // "1 Nov" would run into "31 Oct"
  expect(l[4]).toBe('4');
  expect(l[28]).toBe('28');
  expect(l.every((x) => !/^[A-Z]/.test(x))).toBe(true);
});

test('day labels: thinned by width, month-bearing first', () => {
  const day = 86_400_000;
  const list = [conv({ at: at(10, 20, 10) }), conv({ at: at(10, 20, 10) + 39 * day })]; // 40 days, Tue 20 Oct..Sun 29 Nov
  const wide = run('count', '', null, list).weeks.map((x) => x.label);
  expect(wide[0]).toBe('20 Oct');
  expect(wide[12]).toBe('1 Nov'); // the month label wins its place over the bare days around it
  expect(wide[11]).toBe('31');
  expect(wide[13]).toBe('');
  const narrow = run('count', '', null, list, 390).weeks.map((x) => x.label);
  // 358 px chart, 40 slots: 9 px pitch; a bare day is 25 px wide, so about every third slot
  expect(narrow.filter((x) => x !== '').length).toBeLessThan(wide.filter((x) => x !== '').length);
  const at390 = narrow.map((x, i) => [i, x] as const).filter(([, x]) => x !== '');
  const pitch = (390 - 32 + 3) / 40;
  for (let k = 1; k < at390.length; k++) {
    const [i0, t0] = at390[k - 1]!, [i1] = at390[k]!;
    expect(i1 * pitch).toBeGreaterThanOrEqual(i0 * pitch + t0.length * 7.5 + 10 - 1e-9);
  }
  expect(narrow[0]).toBe('20 Oct');
  expect(narrow[12]).toBe('1 Nov');
});

test('day labels: a few slots: month labels are wider than a bar and crowd the next', () => {
  const day = 86_400_000;
  const list = [conv({ at: at(10, 29, 10) }), conv({ at: at(10, 29, 10) + 5 * day })]; // 29 Oct..3 Nov
  const l = run('count', '', null, list).weeks.map((x) => x.label);
  expect(l).toEqual(['29 Oct', '', '31', '1 Nov', '', '3']);
});

test('the chart is as wide as the pan: committed meshes narrow it', () => {
  const day = 86_400_000;
  const list = [conv({ at: at(10, 20, 10) }), conv({ at: at(10, 20, 10) + 39 * day })];
  const count = (stack: string) => run('count', stack, null, list, 1000).weeks.filter((x) => x.label !== '').length;
  expect(count('via:aider|by:openai|ws:api')).toBeLessThanOrEqual(count(''));
});

test('peak: the tallest bar in words, by the weighing', () => {
  expect(run().peak).toBe('most: 2 on 3 Nov'); // 3 Nov and 17 Nov tie; the first wins
  expect(run('tokens').peak).toBe('most: 250M tokens on 17 Nov');
  expect(run('cost').peak).toBe('most: $390.00 on 17 Nov');
  expect(run('count', '', stats, stretched).peak).toBe('most: 7 in the week of 16 Nov');
  expect(run('count', '', null, []).peak).toBe('');
});

test('empty day bars have no token and say so', () => {
  const w = run().weeks;
  expect(w[1]!.token).toBe('');
  expect(w[1]!.title.endsWith(' · no conversations')).toBe(true);
  expect(w[2]!.token).toBe('on:2026-11-02');
  expect(w[2]!.title.endsWith('no conversations')).toBe(false);
});

test('rhythm note names the three busiest cells', () => {
  expect(run().rhythmNote).toBe('Busiest: Tuesday 13:00 (3 conversations), Monday 00:00 (1), Tuesday 14:00 (1).');
  const busy = [
    ...Array.from({ length: 3 }, () => conv({ at: at(11, 3, 12) })), // Tue 14:00 local
    ...Array.from({ length: 2 }, () => conv({ at: at(11, 4, 8) })), // Wed 10:00
    conv({ at: at(11, 2, 19) }), // Mon 21:00
    conv({ at: at(11, 5, 7) }), // Thu 09:00
  ];
  expect(run('count', '', null, busy).rhythmNote).toBe('Busiest: Tuesday 14:00 (3 conversations), Wednesday 10:00 (2), Monday 21:00 (1).');
  expect(run('count', '', null, [busy[0]!]).rhythmNote).toBe('Busiest: Tuesday 14:00 (1 conversation).');
  expect(run('cost', '', null, busy).rhythmNote).toBe('Busiest: Tuesday 14:00 ($3.00), Wednesday 10:00 ($2.00), Monday 21:00 ($1.00).');
  expect(run('count', '', null, []).rhythmNote).toBe('');
});

test('lines: via, by, ordering, marks, share', () => {
  const a = run();
  expect(a.via.map((l) => l.token)).toEqual(['via:codex_cli', 'via:claude_code', 'via:aider']);
  expect(a.via[1]).toEqual({ token: 'via:claude_code', mark: 'claude_code', name: 'Claude Code', count: 5, share: 5 / 6, tokens: '60.0M', cost: '$352.55', ore: 'ink.soft', on: false });
  expect(a.by.map((l) => l.name)).toEqual(['Anthropic', 'OpenAI', 'Google']);
  expect(a.by[1]).toMatchObject({ token: 'by:openai', mark: 'openai', ore: 'ore.jade', count: 4, share: 4 / 6 });
  expect(a.by[2]).toMatchObject({ cost: '$0.10' });
  expect(a.via[2]!.share).toBeCloseTo(1 / 6);
  expect(a.via[0]!.share).toBe(1);
});

test('weigh changes order and shares', () => {
  const t = run('tokens');
  expect(t.by.map((l) => l.name)).toEqual(['OpenAI', 'Anthropic', 'Google']);
  expect(t.by[0]!.share).toBe(1);
  const c = run('cost');
  expect(c.by[0]!.name).toBe('Anthropic');
  expect(c.models[0]!.share).toBe(1);
  expect(c.models.at(-1)!.count).toBeGreaterThan(0);
});

test('models, workspaces, labels: tokens, pipes, unpriced', () => {
  const a = run();
  const m = a.models.find((l) => l.name === 'GPT-6.2-Astra')!;
  expect(m).toMatchObject({ token: 'model:gpt-6.2-astra', mark: 'openai', ore: 'ore.jade', count: 4 });
  const g = a.models.find((l) => l.name === 'gemini-3')!;
  expect(g).toMatchObject({ count: 2, cost: '$0.10' });
  const ws = a.workspaces.find((l) => l.name === 'a|b')!;
  expect(ws.token).toBe('');
  expect(a.workspaces.find((l) => l.name === 'api')!).toMatchObject({ token: 'ws:api', mark: '', ore: 'ink.soft' });
  expect(a.labels.map((l) => [l.name, l.count])).toEqual([['fix', 2], ['review', 2], ['x', 1]]);
  expect(a.labels[0]!.token).toBe('tag:fix');
  const unpriced = run('count', '', stats, [kept[3]!]);
  expect(unpriced.by[0]!.cost).toBe('');
});

test('caps and the other line', () => {
  const many = Array.from({ length: 20 }, (_, i) => conv({ at: at(11, 10), model: `m${String(i).padStart(2, '0')}`, name: `w${String(i).padStart(2, '0')}`, workspace: `/w/w${i}`, tags: [`t${String(i).padStart(2, '0')}`], tokens: 1000 * (20 - i), cost: i === 19 ? null : 1 }));
  const a = run('count', '', null, many);
  expect(a.models.length).toBe(11);
  expect(a.workspaces.length).toBe(15);
  expect(a.labels.length).toBe(13);
  expect(a.models[0]!.name).toBe('m00');
  const other = a.models.at(-1)!;
  expect(other).toEqual({ token: '', mark: '', name: 'other', count: 10, share: 1, tokens: '55.0k'.replace('55.0k', other.tokens), cost: '$9.00', ore: 'ink.soft', on: false });
  expect(a.workspaces.at(-1)!.count).toBe(6);
  expect(a.labels.at(-1)!.name).toBe('other');
  const t = run('tokens', '', null, many);
  expect(t.models[0]!.share).toBe(1);
  expect(t.models.at(-1)!.share).toBeLessThanOrEqual(1);
});

test('on follows the committed stack', () => {
  const a = run('count', 'via:aider|model:gpt-6.2-astra|tag:fix|ws:api');
  expect(a.via.find((l) => l.name === 'Aider')!.on).toBe(true);
  expect(a.via[1]!.on).toBe(false);
  expect(a.models.find((l) => l.name === 'GPT-6.2-Astra')!.on).toBe(true);
  expect(a.labels[0]!.on).toBe(true);
  expect(a.workspaces.find((l) => l.name === 'api')!.on).toBe(true);
});

test('rhythm: 168 cells, local weekday and hour', () => {
  const r = run().rhythm;
  expect(r.length).toBe(168);
  expect(r[0]!.key).toBe('0-0');
  expect(r[167]!.key).toBe('6-23');
  expect(r.map((c) => c.key)).toEqual(Array.from({ length: 168 }, (_, i) => `${Math.floor(i / 24)}-${i % 24}`));
  // Mon 2 Nov 00:30 local
  expect(r[0]!.title).toBe('Mon 00:00 · 1 conversation');
  // Tue 3 Nov 13:00, 13:30 and Tue 17 Nov 13:00 local
  expect(r[24 + 13]!.title).toBe('Tue 13:00 · 3 conversations');
  // Sat 31 Oct 23:00 local
  expect(r[5 * 24 + 23]!.title).toBe('Sat 23:00 · 1 conversation');
  expect(r[3]!.level).toBe(0);
  expect(r[3]!.title).toBe('Mon 03:00 · 0 conversations');
  const levels = r.map((c) => c.level);
  expect(Math.max(...levels)).toBe(4);
  expect(levels.every((l) => l >= 0 && l <= 4)).toBe(true);
  expect(r[24 + 13]!.level).toBe(4);
  expect(run('cost').rhythm[24 + 13]!.level).toBeGreaterThan(0);
});

test('sizes', () => {
  const s = run().sizes;
  expect(s.map((b) => b.label)).toEqual(['<10k', '10k', '30k', '100k', '300k', '1M', '3M', '10M', '30M', '100M']);
  expect(s.map((b) => b.key)).toEqual(Array.from({ length: 10 }, (_, i) => String(i)));
  expect(s[0]!.title).toBe('under 10k tokens · 1 conversation');
  expect(s[5]!.title).toBe('1M to 3M tokens · 2 conversations');
  expect(s[9]!.title).toBe('100M or more tokens · 1 conversation');
  expect(Math.max(...s.map((b) => b.h))).toBe(80);
  expect(s[1]!.h).toBeGreaterThanOrEqual(2);
  expect(run('cost').sizes.map((b) => b.h)).toEqual(s.map((b) => b.h));
  expect(run('count', '', null, []).sizes.every((b) => b.h === 0)).toBe(true);
});

test('heaviest: cost first, unpriced last', () => {
  const h = run().heaviest;
  expect(h.length).toBe(6);
  expect(h.map((r) => r.cost)).toEqual(['$300.00', '$90.00', '$40.00', '$12.00', '$6.00', '$3.00']);
  expect(h[0]).toMatchObject({
    id: kept[4]!.id, workspace: 'api', opening: kept[4]!.opening, when: '17 Nov', model: 'claude-opus-5-5',
    via: 'claude_code', viaName: 'Claude Code', by: 'anthropic', ore: 'ore.clay', turns: '1000 turns', tokens: '50.0M', cost: '$300.00', tags: [],
  });
  const few = run('count', '', null, kept.filter((c) => c.cost === null || c.cost < 1));
  expect(few.heaviest.at(-1)!.cost).toBe('');
  expect(few.heaviest[0]!.cost).toBe('$0.50');
});

test('tools and archive', () => {
  const a = run();
  expect(a.tools).toEqual([
    { token: '', mark: '', name: 'shell.execute', count: 40, share: 1, tokens: '', cost: '', ore: 'ink.soft', on: false },
    { token: '', mark: '', name: 'read', count: 10, share: 0.25, tokens: '', cost: '', ore: 'ink.soft', on: false },
  ]);
  expect(a.archive).toEqual([
    { label: 'conversations', value: '472' }, { label: 'prompts', value: '2,870' }, { label: 'responses', value: '36,817' },
    { label: 'tool calls', value: '39,734' }, { label: 'workspaces', value: '52' }, { label: 'models', value: '28' },
    { label: 'on disk', value: '657 MB' }, { label: 'last poured', value: '09:40' },
  ]);
  expect(run('count', '', { ...stats, db_size_bytes: 1.2 * 1024 ** 3 }).archive[6]!.value).toBe('1.2 GB');
  const none = run('count', '', null);
  expect(none.tools).toEqual([]);
  expect(none.archive).toEqual([]);
});

test('empty sift still answers its whole shape', () => {
  const a = run('count', '', null, []);
  expect(a.weeks).toEqual([]);
  expect(a.period).toBe('week');
  expect(a.rhythm.length).toBe(168);
  expect(a.sizes.length).toBe(10);
  expect(a.facts[0]!.value).toBe('0');
  expect(Object.keys(a).sort()).toEqual(['archive', 'by', 'facts', 'heaviest', 'labels', 'models', 'peak', 'period', 'ready', 'rhythm', 'rhythmNote', 'sizes', 'tools', 'via', 'weeks', 'weigh', 'workspaces']);
});

// ---- the source, with a stand-in network ------------------------------------------

const realFetch = globalThis.fetch;
afterEach(() => { globalThis.fetch = realFetch; forgetStats(); seedCorpus(null); });

test('the source wraps it and asks for stats once', async () => {
  configure('http://stand-in');
  seedCorpus(kept);
  let asked = 0;
  globalThis.fetch = (async () => { asked++; return new Response(JSON.stringify(stats), { status: 200 }); }) as any;
  const a = await assay(['via:aider', '', 'tokens', 1440, OFFSET, EPOCH]);
  expect(a.weigh).toBe('tokens');
  expect(a.facts[0]!.value).toBe('1');
  expect(a.tools.length).toBe(2);
  await assay(['', '', 'count', 1440, OFFSET, EPOCH]);
  expect(asked).toBe(1);
});

test('a failed stats request leaves the page whole', async () => {
  configure('http://stand-in');
  seedCorpus(kept);
  globalThis.fetch = (async () => new Response('no', { status: 500 })) as any;
  const a = await assay(['', '', 'count', 1440, OFFSET, EPOCH]);
  expect(a.tools).toEqual([]);
  expect(a.archive).toEqual([]);
  expect(a.facts[0]!.value).toBe('12');
});
