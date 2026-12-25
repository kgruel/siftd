import { afterEach, expect, test } from 'bun:test';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import type { Result } from '../app.contract.d.ts';
import { assay, assayOf, countedBy, daysPlate, GAP, measures, plateAim, spanText, whenFormOf, type Weigh } from '../lib/assay';
import { seedCorpus, type Conversation } from '../lib/corpus';
import { configure } from '../lib/http';
import { parseFilter, passes, taggedAside } from '../lib/filter';
import { plates } from '../lib/plates';
import { CROP } from '../lib/plates/frame';
import { conv, shapeFields, usageOf } from './fixtures';

type Assay = Result<'assay'>;
const ZONE = 'Africa/Maputo';
const EPOCH = Date.UTC(2026, 10, 28, 12, 0);
const at = (m: number, d: number, h = 12, min = 0) => Date.UTC(2026, m - 1, d, h, min);
const read = (file: string) => readFileSync(join(import.meta.dir, '..', file), 'utf8');
const SHAPES = shapeFields(read('shapes.contract'));

const gpt = { model: 'gpt-6.2-astra', vendor: 'openai', harness: 'codex_cli' };
const gem = { model: 'Gemini 4 Neon (High)', vendor: 'google', harness: 'antigravity_cli' };
const FABLE = 'claude-fable-5-2';

const kept: Conversation[] = [
  conv({ at: at(11, 3, 9), tokens: 2_000_000, cost: 40, tags: ['review'], name: 'api', workspace: '/w/api', tools: { 'shell.execute': 40, 'file.edit': 30 }, toolErrors: { 'file.edit': 6 }, errors: 6, toolTags: { 'shell:vcs': 12, 'shell:test': 5 } }),
  conv({ at: at(11, 4, 11, 30), tokens: 900_000, cost: null, ...gem, usage: usageOf(900_000, null) }),
  conv({ at: at(11, 17, 11), tokens: 50_000_000, cost: 300, name: 'api', workspace: '/w/api', model: FABLE, turns: 1000, tools: { 'shell.execute': 300, 'file.read': 100 }, toolErrors: { 'shell.execute': 3 }, errors: 3 }),
  conv({ at: at(11, 17, 12), tokens: 200_000_000, cost: 90, ...gpt, tools: { 'shell.execute': 500 } }),
  conv({ at: at(11, 18, 8), tokens: 20_000, cost: 0.2, ...gpt, name: 'web', workspace: '/w/web' }),
  conv({ at: at(11, 19, 22), tokens: 8_000_000, cost: 12, tags: ['fix', 'siftd:derivative'] }),
  conv({ at: at(11, 20, 10), tokens: 400_000, cost: 3, harness: 'aider' }),
  conv({ at: at(11, 27, 23), tokens: 1_500_000, cost: 6, ...gpt, name: 'web', workspace: '/w/web' }),
];
const run = (weigh = 'cost', stack = '', list: readonly Conversation[] = kept, width = 1440): Assay => {
  return assayOf(list.filter((c) => !taggedAside(c)), { stack, weigh, epoch: EPOCH, zone: ZONE, width, aside: list.filter(taggedAside) });
};
const figure = (a: Assay, label: string) => a.beside.find((f) => f.label === label)?.value;

afterEach(() => plates.clear());

function exactly(value: unknown, type: string, where: string) {
  if (type.endsWith('[]')) {
    expect(Array.isArray(value), where).toBe(true);
    (value as unknown[]).forEach((v, i) => exactly(v, type.slice(0, -2), `${where}[${i}]`));
    return;
  }
  if (type === 'string') return expect(typeof value, where).toBe('string');
  if (type === 'number') { expect(typeof value, where).toBe('number'); return expect(Number.isFinite(value as number), where).toBe(true); }
  if (type === 'bool') return expect(typeof value, where).toBe('boolean');
  const fields = SHAPES.get(type);
  expect(fields, `shape ${type}`).toBeDefined();
  expect(Object.keys(value as object).sort(), where).toEqual(fields!.map((f) => f.name).sort());
  for (const f of fields!) exactly((value as Record<string, unknown>)[f.name], f.type, `${where}.${f.name}`);
}

const BARE = [conv({ cost: null, tokens: 0, usage: usageOf(0, null), at: at(11, 5) }), conv({ cost: null, tokens: 0, usage: usageOf(0, null), at: at(11, 6), turns: 9 })];
const UNPRICED = [conv({ cost: null, tokens: 4000, usage: usageOf(4000, null) })];

test('answers exactly its shape, all the way down, whatever is kept and however it is counted', () => {
  for (const weigh of ['count', 'tokens', 'cost']) for (const [is, list] of Object.entries({ kept, BARE, UNPRICED, none: [] })) for (const width of [390, 700, 1440]) exactly(run(weigh, '', list, width), 'Assay', `assay(${weigh}, ${is}, ${width})`);
});

/** Every string of an answer, with where it is. */
function strings(value: unknown, where = ''): [string, string][] {
  if (typeof value === 'string') return [[where, value]];
  if (value === null || typeof value !== 'object') return [];
  return Object.entries(value).flatMap(([k, v]) => strings(v, Array.isArray(value) ? where : `${where}.${k}`));
}

test('it leads with the total of what it counts by, and has the others beside it, but how many there are: the bar says that', () => {
  const lead = (weigh: string) => { const a = run(weigh); return [a.weigh, a.title, a.figure, a.unit, a.why, a.beside.map((f) => `${f.value} ${f.label}`)]; };
  expect(lead('cost')).toEqual(['cost', 'What it cost', '$451.20', 'at API prices', '', ['263M tokens', '6 days worked']]);
  expect(lead('tokens')).toEqual(['tokens', 'What it used', '263M', 'tokens', '', ['$451.20 at API prices', '6 days worked']]);
  expect(lead('count')).toEqual(['count', 'How many there were', '8', 'conversations', '', ['$451.20 at API prices', '263M tokens', '6 days worked']]);
  // An unknown cost has no part in the whole, not none of it; nothing at a known price has.
  const parts = run('cost', '', [conv({ harness: 'claude_code', cost: 5 }), conv({ harness: 'pi_agent', cost: null }), conv({ harness: 'codex_cli', cost: 0 })]).harnesses;
  expect(Object.fromEntries(parts.map((h) => [h.key, [h.cost, h.of]]))).toEqual({ claude_code: ['$5.00', '100%'], pi_agent: ['–', '–'], codex_cli: ['$0.00', '0%'] });
  // Anything else kept in a browser is the default.
  expect(run('').weigh).toBe('cost');
});

test('with no price it leads with tokens, with neither with conversations, and says why', () => {
  const lead = (weigh: string, list: Conversation[]) => { const a = run(weigh, '', list); return [a.weigh, a.figure, a.why, a.coverage]; };
  expect(lead('cost', UNPRICED)).toEqual(['tokens', '4.0k', 'None of it has a known price, so the page counts tokens.', '']);
  expect(lead('cost', BARE)).toEqual(['count', '2', 'No tokens and no price were recorded, so the page counts conversations.', '']);
  expect(lead('tokens', BARE)).toEqual(['count', '2', 'No tokens were recorded, so the page counts conversations.', '']);
  expect(lead('cost', [conv({ cost: 0, tokens: 4000, usage: usageOf(4000, 0) })])).toEqual(['tokens', '4.0k', 'All of it is free at API prices, so the page counts tokens.', 'Every conversation has a cost.']);
  expect(run('cost', '', UNPRICED).beside.map((f) => f.label)).toEqual(['day worked']);
  // Whatever is counted by is there to count: no figure on the page is all noughts for want of a price.
  for (const list of [kept, UNPRICED, BARE]) for (const want of ['cost', 'tokens', 'count'] as Weigh[]) {
    const by = countedBy(want, list), sum = list.reduce((n, c) => n + (by === 'count' ? 1 : by === 'tokens' ? c.tokens : c.cost ?? 0), 0);
    expect([want, by, sum > 0]).toEqual([want, by, true]);
  }
});

test('of how many conversations the cost speaks is said once, never as all while one has none, and never of the tokens in those that have one', () => {
  expect(run().coverage).toBe('7 of 8 conversations have a cost. The other has 0.3% of the tokens.');
  expect(run('cost', '', [...kept, ...BARE]).coverage).toBe('7 of 10 conversations have a cost. The others have 0.3% of the tokens; 2 of them recorded none.');
  expect(run('cost', '', [kept[0]!, BARE[0]!]).coverage).toBe('1 of 2 conversations has a cost. The other recorded no tokens.');
  expect(run('cost', '', [conv({ tokens: 9_999_999 }), conv({ tokens: 1, cost: null })]).coverage).toBe('1 of 2 conversations has a cost. The other has 0.1% of the tokens.');
  // It may have used two models, one of them without a price: siftd sends one cost, and not of how many of its tokens.
  expect(run('cost', '', [kept[0]!]).coverage).toBe('Every conversation has a cost.');
});

test('each total is said once: at the head, and in the sum that explains it', () => {
  const a = run();
  const where = (figure: string) => strings(a).filter(([, s]) => s.includes(figure)).map(([w]) => w);
  expect(where(a.figure)).toEqual(['.figure', '.sum.value']);
  expect(where('$3,610')).toEqual(['.saved', '.sum.value']);
  for (const f of a.beside) if (Number(f.value) !== Number(f.value) || Number(f.value) > 100) expect([f.label, where(f.value)]).toEqual([f.label, ['.beside.value']]);
});

test('counting by another thing changes every list, the calendar, the hours and the conversations picked out', () => {
  const [cost, tokens, count] = [run('cost'), run('tokens'), run('count')];
  expect([cost, tokens, count].map((a) => a.projects.map((p) => p.name))).toEqual([['api', 'siftd', 'web'], ['siftd', 'api', 'web'], ['siftd', 'api', 'web']]);
  expect([cost, tokens, count].map((a) => a.models[0]!.name)).toEqual([FABLE, 'gpt-6.2-astra', 'claude-opus-5-5']);
  expect([cost, tokens, count].map((a) => a.costliest[0]!.id)).toEqual([kept[2]!.id, kept[3]!.id, kept[2]!.id]);
  expect([cost, tokens, count].map((a) => a.costliestTitle)).toEqual(['costliest conversations', 'conversations with the most tokens', 'longest conversations']);
  expect([cost, tokens, count].map((a) => a.whenFacts[0]!.value)).toEqual(['$390.00 on 17 Nov 2026', '250M on 17 Nov 2026', '2 on 17 Nov 2026']);
  expect([cost, tokens, count].map((a) => a.whenFacts.find((f) => f.label === 'busiest hour')!.value)).toEqual(['13:00', '14:00', '13:00']);
});

// Names that are part of one another are in tests/exact.test.ts.
test('a line filters to what it counts: its filter keeps the conversations behind it, and no other', () => {
  const list = [...kept, ...BARE.map((c) => ({ ...c, name: 'bench', workspace: '/w/bench', model: 'local-1', vendor: 'unknown', harness: 'pi_agent' }))];
  const keeps = (token: string) => { const specs = token.split('|').map(parseFilter); return list.filter((c) => specs.every((spec) => passes(spec, c, EPOCH, ZONE, null))); };
  let lines = 0, mosts = 0;
  for (const weigh of ['cost', 'count']) {
    const a = run(weigh, '', list);
    for (const rows of [a.projects, a.models, a.harnesses, a.tags, a.labs]) for (const r of rows) {
      lines++;
      expect([r.token, `${keeps(r.token).length}`]).toEqual([r.token, r.count]);
    }
    // The model a project was mostly with is the model in that project; the one a tool failed most with, where it failed.
    for (const p of a.projects) expect([p.name, keeps(p.withToken)]).toEqual([p.name, list.filter((c) => c.name === p.name && c.model === p.with)]);
    for (const w of a.weeks) {
      expect(w.value).toEndWith(` ${keeps(w.token).length === 1 ? 'conversation' : 'conversations'}`);
      for (const d of w.days) expect([d.token, d.said.includes(`${keeps(d.token).length} conversation`)]).toEqual([d.token, true]);
    }
    for (const t of a.tools) {
      expect([t.token, keeps(t.token).length > 0]).toEqual([t.token, true]);
      if (t.failToken !== '') expect([t.failToken, keeps(t.failToken).length > 0]).toEqual([t.failToken, true]);
      if (t.mostToken !== '') { mosts++; const n = keeps(t.mostToken).reduce((sum, c) => sum + (c.toolErrors?.[t.name] ?? 0), 0); expect(t.most.replace('all', t.failed)).toStartWith(`${n} with `); }
    }
    for (const s of a.shells) expect([s.token, keeps(s.token).length > 0]).toEqual([s.token, true]);
  }
  const hours = run('count', '', list);
  for (const s of [...hours.hours, ...hours.weekdays]) expect([s.token, s.said.includes(` ${keeps(s.token).length} conversation`)]).toEqual([s.token, true]);
  expect(lines).toBeGreaterThan(20);
});

test('a project goes by the name the server gave it, whatever its folders; those in none are a line and not a project', () => {
  const a = run('count', '', [conv({ name: 'siftd', workspace: '/home/ada/.subtask/workspaces/-home-ada-siftd--7' }), conv({ name: 'siftd', workspace: '/home/ada/code/siftd/ui' }), conv({ name: 'web', workspace: '/w/web' }), conv({ name: '', workspace: '/home/ada/scratch' })]);
  expect([a.projectCount, a.projects.map((p) => [p.name, p.count])]).toEqual([2, [['siftd', '2'], ['no project', '1'], ['web', '1']]]);
});

test('a tag siftd put on is not one of the person’s, and a project says the model with the most of it', () => {
  const a = run();
  expect(a.tags.map((l) => l.name)).toEqual(['review', 'fix']);
  expect(a.projects.map((p) => [p.name, p.with, p.cost, p.failed])).toEqual([['api', FABLE, '$340.00', '1.9%'], ['siftd', 'gpt-6.2-astra', '$105.00', '0%'], ['web', 'gpt-6.2-astra', '$6.20', '–']]);
  expect(run('count').projects.find((p) => p.name === 'siftd')!.with).toBe('claude-opus-5-5');
  expect(a.models.find((m) => m.name === gem.model)).toMatchObject({ cost: '–', of: '–', share: 0, said: 'Gemini 4 Neon (High): no known price, 1 conversation. Filter by it.' });
});

const ASIDE = [conv({ at: at(11, 9), tokens: 1000, cost: 0.02, tags: ['siftd:warmup'] }), conv({ at: at(11, 9), tokens: 1000, cost: 0.03, tags: ['siftd:warmup'] }), conv({ at: at(11, 10), tokens: 500, cost: null, usage: usageOf(500, null), tags: ['siftd:unanswered', 'fix'] }), conv({ at: at(11, 10), tokens: 700, cost: 0.4, tags: ['siftd:suggestion'] })];

test('what siftd set aside is not counted anywhere, and one line says what they cost and how many of each kind', () => {
  const a = run('cost', '', [...kept, ...ASIDE]), without = run();
  expect(a.asideSaid).toBe('Set aside and not counted, $0.45 at API prices');
  expect(a.aside).toEqual([{ label: 'warm-ups', value: '2', token: 'tag:=siftd:warmup' }, { label: 'guess at your next prompt', value: '1', token: 'tag:=siftd:suggestion' }, { label: 'prompt no model answered', value: '1', token: 'tag:=siftd:unanswered' }]);
  const { seq: _a, aside: _b, asideSaid: _c, ...rest } = a, { seq: _d, aside: _e, asideSaid: _f, ...same } = without;
  expect(rest).toEqual(same);
  expect([without.asideSaid, without.aside]).toEqual(['', []]);
});

test('the page has what is set aside from the sift itself, and counts it once a filter asks for it', async () => {
  seedCorpus([...kept, ...ASIDE]);
  const said = async (stack: string) => { const a = await assay([stack, '', 'cost', 1440, ZONE, EPOCH], {} as any, {} as any); return [figure(a, 'tokens'), a.asideSaid, a.aside.map((f) => f.value)]; };
  try {
    expect(await said('')).toEqual(['263M', 'Set aside and not counted, $0.45 at API prices', ['2', '1', '1']]);
    expect(await said('tag:siftd:warmup')).toEqual(['2.0k', '', []]);
    expect(await said('-tag:siftd:warmup')).toEqual(['263M', 'Set aside and not counted, $0.40 at API prices', ['1', '1']]);
  } finally { seedCorpus(null); }
});

test('the tools: those with the most failures first, one over twice the usual rate said to be', () => {
  const a = run();
  expect([a.calls, a.failed, a.failRate]).toEqual(['970', '9', '0.9%']);
  expect(a.tools.map((t) => [t.name, t.failed, t.calls, t.rate, t.loud])).toEqual([['file.edit', '6', '30', '20.0%', true], ['shell.execute', '3', '840', '0.4%', false], ['file.read', '0', '100', '–', false]]);
  expect([a.tools[0]!.over, a.tools[0]!.most, a.tools[0]!.mostToken]).toEqual(['22 times the usual', 'all with claude-opus-5-5', 'failed:=file.edit|model:=claude-opus-5-5']);
  expect(a.tools.map((t) => t.failToken)).toEqual(['failed:=file.edit', 'failed:=shell.execute', '']);
  // The bars and the dashed line share a scale: a loud one ends past twice the line.
  for (const t of a.tools) expect([t.name, t.share > 2 * a.usual]).toEqual([t.name, t.loud]);
  // One past the end of it is drawn broken, and no other: 3 of 4 is not the length of 1 of 6.
  const past = run('cost', '', [conv({ tools: { good: 1000, odd: 4, some: 6, edit: 200 }, toolErrors: { good: 10, odd: 3, some: 1, edit: 40 }, errors: 54 })]);
  expect(past.tools.map((t) => [t.name, t.rate, t.past, t.share === 1])).toEqual([['edit', '20.0%', false, true], ['good', '1.0%', false, false], ['odd', '75.0%', true, true], ['some', '16.7%', false, false]]);
  expect(a.shells.map((s) => [s.token, s.value])).toEqual([['shell:=vcs', '12'], ['shell:=test', '5']]);
  expect(a.codex).toContain('Codex CLI does not record failed calls');
  expect(run('cost', '', kept.filter((c) => c.harness !== 'codex_cli')).codex).toBe('');
  const split = run('cost', '', [conv({ model: 'm1', tools: { a: 30, b: 900 }, toolErrors: { a: 4 }, errors: 4 }), conv({ model: 'm2', tools: { a: 30 }, toolErrors: { a: 3 }, errors: 3 }), conv({ model: 'm3', tools: { a: 30 }, toolErrors: { a: 3 }, errors: 3 })]);
  // Fewer than half of its failures were with any one model, so none is named.
  expect([split.tools[0]!.loud, split.tools[0]!.most]).toEqual([true, '']);
  // Over the usual rate is not yet loud: twice it is.
  const near = run('cost', '', [conv({ tools: { a: 1000, over: 100, twice: 100 }, toolErrors: { a: 30, over: 5, twice: 9 }, errors: 44 })]);
  expect([near.failRate, ...near.tools.map((t) => [t.name, t.rate, t.loud])]).toEqual(['3.7%', ['a', '3.0%', false], ['twice', '9.0%', true], ['over', '5.0%', false]]);
  expect(run('cost', '', [conv({})])).toMatchObject({ calls: '0', failed: '0', failRate: '', tools: [] });
});

test('what caching saved: the sum adds up, its sign follows, and without a price there is none', () => {
  const dollarsOf = (s: string) => Number(s.replace(/[$,]/g, ''));
  const sum = run().sum;
  expect(sum.map((f) => [f.token, f.label])).toEqual([['', 'cost'], ['+', 'saved by caching'], ['=', 'the same tokens at full price']]);
  expect(Math.abs(dollarsOf(sum[0]!.value) + dollarsOf(sum[1]!.value) - dollarsOf(sum[2]!.value))).toBeLessThan(1);
  const loss = run('cost', '', [conv({ usage: { ...usageOf(1000, 1), dividend: -0.25 } })]);
  expect(loss.saved).toBe('Caching cost $0.25 more than it saved.');
  expect(loss.sum.map((f) => `${f.token}${f.value}`)).toEqual(['$1.00', '−$0.25', '=$0.75']);
  const flat = run('cost', '', [conv({ usage: { ...usageOf(1000, 2), cacheRead: 0, cacheWrite5m: 0, cacheWrite1h: 0, dividend: 0 } })]);
  expect([flat.saved, flat.sum, flat.cached]).toEqual(['', [], 'None of the input was read from a cache.']);
  const none = run('cost', '', UNPRICED);
  expect([none.saved, none.sum, none.priced, none.kinds.map((k) => k.dollars)]).toEqual(['', [], false, ['–', '–', '–', '–', '–']]);
  expect(none.cached).toStartWith('Nothing here has a known price');
  expect(run('cost', '', BARE).kinds).toEqual([]);
});

test('what qualifies a figure is said beside it, only when it does', () => {
  const said = (list: readonly Conversation[]) => run('cost', '', list).savedNotes.join(' ');
  expect(said(kept)).toContain('One-hour cache writes');
  expect(said(kept)).toContain('no known price');
  const plain = said([conv({ usage: { ...usageOf(1000, 1), cacheWrite1h: 0 } })]);
  expect(plain).toBe('“At API prices” is each token at its model’s list price, where one is known. It is not what you were billed.');
  expect(said([conv({ usage: { ...usageOf(100_000, 1), reasoning: 500 } })])).toContain('500 of the output is known to be reasoning');
});

test('the span is said as short as it can be', () => {
  expect(run().span).toBe('3 – 28 Nov 2026');
  expect(spanText(20000, 20000)).toBe('4 Oct 2024');
  expect(spanText(20000, 20040)).toBe('4 Oct – 13 Nov 2024');
  expect(spanText(20000, 20100)).toBe('4 Oct 2024 – 12 Jan 2025');
});

test('the calendar, the dial and its keys fit the section at every width, whatever the span', () => {
  const spans = [1, 9, 62, 63, 150, 330, 386, 900];
  const forms = new Set<string>();
  for (let width = 360; width <= 2000; width += 41) for (const days of spans) {
    const m = measures(width), list = [conv({ at: at(11, 28) - days * 86_400_000 }), conv({ at: at(11, 28) })];
    const plate = daysPlate(list, 'cost', 'UTC', m), form = whenFormOf(m, plate.days), a = run('cost', '', list, width);
    forms.add(form);
    const [calendar, dial, room] = [a.daysW, a.dialSize, m.figW + 2 * CROP], at_ = [width, days, form];
    expect([...at_, a.whenForm]).toEqual([...at_, form]);
    // Each as wide as its canvas; the columns' gaps are the view's.
    const wide = form === 'page' ? calendar + GAP + dial + GAP + 280 : form === 'tall' || form === 'short' ? calendar + GAP + dial : form === 'beside' ? Math.max(calendar, dial + 16 + 12 * 22 + 11 * 4 + 2 * CROP) : Math.max(calendar, dial);
    expect([...at_, wide <= room ? '' : `${wide} in ${room}`]).toEqual([...at_, '']);
  }
  expect([...forms].sort()).toEqual(['beside', 'page', 'short', 'stack', 'tall']);
});

const aim = (args: [string, number, number, number, number, boolean, string, number]) => plateAim(args, {} as any, {} as any) as Result<'plateAim'>;

test('the pointer on the calendar or the dial answers a filter and says what it holds', () => {
  const a = run('cost'), days = plates.get(a.seq)!.data.days;
  const on = (key: string) => { const d = days.dots.find((x) => x.key === key)!; return [d.x + CROP, d.y + CROP] as const; };
  const [x, y] = on('2026-11-17');
  expect(aim(['days', x, y, -1, -1, false, '', a.seq])).toEqual({ key: '2026-11-17', token: 'on:2026-11-17', caption: 'Tue 17 Nov 2026: $390.00, 2 conversations. Press to filter by it.' });
  const [ex, ey] = on('2026-11-12');
  expect(aim(['days', ex, ey, -1, -1, false, '', a.seq])).toMatchObject({ token: '', caption: '12 Nov 2026: nothing.' });
  const [tx, ty] = on('2026-11-20');
  expect(aim(['days', tx, ty, x, y, true, '', a.seq])).toMatchObject({ token: 'on:2026-11-17..2026-11-20', caption: '4 days: $405.20, 5 conversations. Let go to filter by them.' });
  // Hour 13, halfway through its sector, at a radius inside the rim; the same by its key's focus.
  const c = a.dialSize / 2, r = 154, angle = (13.5 / 24) * 2 * Math.PI;
  const hour = aim(['dial', c + r * Math.sin(angle), c - r * Math.cos(angle), -1, -1, false, '', a.seq]);
  expect(hour).toEqual({ key: 'h13', token: 'at:13', caption: '13:00 to 14:00: $300.00. Press to filter by it.' });
  expect(aim(['dial', -1, -1, -1, -1, false, 'h13', a.seq])).toEqual(hour);
  expect(aim(['dial', -1, -1, -1, -1, false, 'd1', a.seq]).token).toBe('dow:tue');
  expect(aim(['dial', 4, 4, -1, -1, false, '', a.seq]).key).toBe('');
  expect(aim(['', 4, 4, -1, -1, false, '', a.seq]).key).toBe('');
});

test('the source asks siftd for nothing: the page is counted from the list it already has', async () => {
  const realFetch = globalThis.fetch;
  globalThis.fetch = (async (req: Request) => { throw new Error(`Unexpected request ${req.method} ${req.url}`); }) as any;
  try {
    configure('http://stand.in');
    seedCorpus(kept);
    const a = await assay(['', '', 'cost', 1440, ZONE, EPOCH], {} as any, {} as any);
    expect(a.figure).toBe('$451.20');
    const api = await assay(['ws:api', '', 'cost', 1440, ZONE, EPOCH], {} as any, {} as any);
    expect([api.figure, api.projects.length]).toEqual(['$340.00', 1]);
  } finally {
    globalThis.fetch = realFetch;
    configure('');
    seedCorpus(null);
  }
});
