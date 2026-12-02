import { afterEach, expect, test } from 'bun:test';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { seedAtlas, tallyOf, toAtlas } from '../lib/atlas/data';
import { cardsOf, exemplarCost, exemplarTitle, isPreamble, labsOf, monoLines, openingKey, pctOf } from '../lib/atlas/place';
import { placesOf, sheetView, shownOf } from '../lib/atlas/sources';
import { seedCorpus } from '../lib/corpus';
import { blankTargets, HELD } from '../lib/field/store';
import { ATLAS_WIRE as WIRE, conv } from './fixtures';

afterEach(() => { seedAtlas(null); seedCorpus(null); });

const wire = (total: number, empty: number | undefined) => ({
  ...WIRE,
  index: { ...WIRE.index, conversations_indexed: 6, conversations_total: total, ...(empty === undefined ? {} : { conversations_empty: empty }) },
});
const viewOf = (body: unknown) => sheetView(toAtlas(body, 1), undefined, null, 1000, 700, -1, -1, 1, '', '', '');

test('empty is not unsurveyed: with nothing pending the empty are said as empty, and siftd embed is not asked for', () => {
  const a = toAtlas(wire(6 + 590, 590), 1);
  expect(a.empty).toBe(590);
  expect(tallyOf(a)).toEqual({ pending: 0, empty: 590, surveyed: '6 SURVEYED' });
  const v = viewOf(wire(6 + 590, 590));
  expect([v.unsurveyed, v.empty, v.surveyed, v.indexed]).toEqual([0, 590, '6 SURVEYED', 6]);
});

test('some pending: N not yet surveyed counts the pending only, and the datum leaves the empty out of the whole', () => {
  const a = toAtlas(wire(6 + 12000 + 9000, 12000), 1);
  expect(tallyOf(a)).toEqual({ pending: 9000, empty: 12000, surveyed: '6 OF 9006 SURVEYED' });
  const v = viewOf(wire(6 + 12000 + 9000, 12000));
  expect([v.unsurveyed, v.empty, v.surveyed]).toEqual([9000, 12000, '6 OF 9006 SURVEYED']);
  expect(tallyOf(toAtlas(wire(7, 0), 1))).toEqual({ pending: 1, empty: 0, surveyed: '6 OF 7 SURVEYED' });
});

test('the gazetteer\'s head breaks anywhere inside its own cell, as the term does; the figures stay on line one', () => {
  const contract = readFileSync(join(import.meta.dir, '..', 'atlas.contract'), 'utf8');
  const line = (needle: string) => contract.split('\n').find((l) => l.includes(needle)) ?? '';
  const head = line('text bindHyphens(p.head) font-size=12.5'), term = line('text bindHyphens(p.head != "" ? `/ ${p.term}` : p.term)');
  for (const l of [head, term]) {
    expect(l).toContain('min-width=0');
    expect(l).toContain('overflow-wrap="anywhere"');
    expect(l).not.toContain('flex="none"');
  }
  for (const needle of ['text p.square class=Stamp', 'text `${grouped(p.kept)}/${grouped(p.size)}`', 'text p.cost class=Fact']) expect(line(needle)).toContain('flex="none"');
});

test('a name breaks only at its ` / `, never at its own hyphen: the card\'s WORKSPACE and HARNESS rows and the gazetteer bind them (R5-6)', () => {
  const contract = readFileSync(join(import.meta.dir, '..', 'atlas.contract'), 'utf8');
  expect(contract).toContain('fn bindHyphens(s: string): string = s.replaceAll("-", "-\\u{2060}")');
  const lines = contract.split('\n');
  for (const needle of ['text bindHyphens(c.workspace) class=Fact', 'text bindHyphens(c.harness) class=Fact', 'text bindHyphens(p.head) font-size=12.5', 'text bindHyphens(p.head != "" ? `/ ${p.term}` : p.term) font-size=12.5']) {
    expect(lines.filter((l) => l.includes(needle)).length).toBe(1);
  }
  for (const bare of ['text c.workspace class', 'text c.harness class', 'text p.head font-size', 'text (p.head != "" ? `/ ${p.term}`']) expect(contract).not.toContain(bare);
  expect(monoLines('agent-auth 17% · meta-discussion 17%', 11, 10 * 0.65 * 11)).toBe(4);
});

test('the labs row counts the grains the sheet shows: its marks and its +N sum to the loud figure', () => {
  const a = toAtlas(WIRE, 1);
  const vendors = ['anthropic', 'openai', 'google', 'xai', 'mistral', 'deepseek'];
  const corpus = [...WIRE.points.ids.map((id, i) => conv({ id, vendor: vendors[i]! })), conv({ id: 'z9', vendor: 'unknown' })];
  const sum = (labs: { count: number }[]) => labs.reduce((n, s) => n + s.count, 0);
  const all = labsOf(a, undefined, corpus);
  expect(sum(all)).toBe(shownOf(a, undefined));
  expect(sum(all)).toBe(6);
  expect(all.map((s) => s.token)).toEqual(['by:anthropic', 'by:deepseek', 'by:google', 'by:mistral', 'by:openai', '']);
  const t = blankTargets(corpus.length);
  (t as { ids: readonly string[] }).ids = corpus.map((c) => c.id);
  t.f[0] = HELD;
  t.f[4] = HELD;
  const kept = labsOf(a, t, corpus);
  expect(sum(kept)).toBe(shownOf(a, t));
  expect(sum(kept)).toBe(4);
  expect(kept.some((s) => s.token === 'by:unknown' || s.token === 'by:anthropic')).toBe(false);
  expect(labsOf(a, t, null)).toEqual([]);
});

const DAY = 86_400_000, T0 = Date.UTC(2026, 2, 2, 15);
const corpusOf = () => [
  conv({ id: 'a1', opening: 'Warmup', at: T0, cost: 1 }),
  conv({ id: 'a2', opening: 'Warmup', at: T0 + 3 * DAY, cost: 2, parent: 'a1', kin: 'subagent', agentNote: '' }),
  conv({ id: 'a3', opening: 'fix the ranking of the vertex search in the sheet', at: T0 + 9 * DAY, cost: null }),
  conv({ id: 'b1', opening: 'Implement the following plan: # the card', name: 'core', at: T0 + DAY, cost: 0.5 }),
  conv({ id: 'b2', opening: 'tidy', name: 'core', at: T0 + 2 * DAY, cost: 100 }),
  conv({ id: 'b3', opening: 'Warmup', name: 'core', kin: 'subagent', parent: 'b2', agentNote: 'Find where the card is drawn', at: T0 + 2 * DAY, cost: 4 }),
  conv({ id: 'z9', opening: 'Warmup' }),
];

test('a place card says what a place is, only in measured things: the wire\'s shares, the sub-agents, the opening, the days, the cost', () => {
  const a = toAtlas(WIRE, 1), corpus = corpusOf();
  const [p0, p1] = cardsOf(a, corpus, placesOf(a, undefined), false);
  expect(p0).toMatchObject({
    id: 0, head: 'siftd', term: 'sieve', kept: '3 of 3', cost: '$3.00 · 1 unpriced', unpriced: '',
    workspace: 'siftd', workspaceShare: '83%', harness: 'Claude Code', harnessShare: '60%',
    agents: '33%', opens: '"Warmup"', opensShare: '67%', first: T0, last: T0 + 9 * DAY,
  });
  expect(p1).toMatchObject({ id: 1, head: '', term: 'core / assignment', workspace: '', harness: '', agents: '33%', opens: '', opensShare: '', cost: '$104.50' });
  const t = blankTargets(corpus.length);
  (t as { ids: readonly string[] }).ids = corpus.map((c) => c.id);
  t.cost.set(corpus.map((c) => c.cost ?? NaN));
  t.f[4] = HELD;
  t.bay.set(corpus.map((_, i) => (i === 4 ? 0 : -1)));
  const sifted = cardsOf(a, corpus, placesOf(a, t), true).find((c) => c.id === 1)!;
  expect([sifted.kept, sifted.cost]).toEqual(['2 of 3', '$4.50 of $104.50']);
  expect(cardsOf(a, null, placesOf(a, undefined), false)).toEqual([]);
});

test('the card does not overstate: a leading workspace or harness under 40% names the two leading with their shares; the unpriced are said', () => {
  const wire = structuredClone(WIRE);
  wire.clusters[0]!.workspace!.share = 0.34;
  wire.clusters[0]!.harness!.share = 0.34;
  const a = toAtlas(wire, 1);
  const corpus = corpusOf().map((c) => (c.id === 'a3' ? { ...c, workspace: '/w/loops', name: 'loops', harness: 'codex_cli' } : c.id.startsWith('a') ? { ...c, workspace: '/w/siftd', name: 'siftd', harness: 'claude_code' } : c));
  const p0 = cardsOf(a, corpus, placesOf(a, undefined), false).find((c) => c.id === 0)!;
  expect([p0.workspace, p0.workspaceShare]).toEqual(['siftd 67% · loops 33%', '']);
  expect([p0.harness, p0.harnessShare]).toEqual(['Claude Code 67% · Codex CLI 33%', '']);
  const whole = cardsOf(toAtlas(WIRE, 1), corpus, placesOf(toAtlas(WIRE, 1), undefined), false).find((c) => c.id === 0)!;
  expect([whole.workspace, whole.workspaceShare]).toEqual(['siftd', '83%']);
  expect(p0.cost).toBe('$3.00 · 1 unpriced');
  const t = blankTargets(corpus.length);
  (t as { ids: readonly string[] }).ids = corpus.map((c) => c.id);
  t.cost.set(corpus.map((c) => c.cost ?? NaN));
  const big = placesOf(a, t).map((p) => (p.id === 0 ? { ...p, kept: 123456, size: 123456, spent: 1234567.89 } : p));
  const long = cardsOf(a, corpus, big, true).find((c) => c.id === 0)!;
  expect(long.unpriced).toBe('1 unpriced');
  expect(long.cost).not.toContain('unpriced');
  const short = cardsOf(a, corpus, placesOf(a, t), true).find((c) => c.id === 0)!;
  expect(long.exemplars[0]!.bottom - short.exemplars[0]!.bottom).toBe(14 + 3);
});

test('an exemplar is a row that opens: its opening\'s first words whole, a preamble shown as its workspace, a sub-agent by its task', () => {
  const a = toAtlas(WIRE, 1), corpus = corpusOf();
  const [p0, p1] = cardsOf(a, corpus, placesOf(a, undefined), false);
  expect(p0!.exemplars.map((e) => [e.id, e.title, e.cost])).toEqual([['a2', 'siftd', '$2.00'], ['a3', p0!.exemplars[1]!.title, '–']]);
  const title = p0!.exemplars[1]!.title;
  expect('fix the ranking of the vertex search in the sheet'.startsWith(title)).toBe(true);
  expect(title).not.toContain('…');
  expect(title.split(' ').length).toBeGreaterThan(3);
  expect(p1!.exemplars.map((e) => e.title)).toEqual(['tidy']);
  expect(exemplarTitle(corpus[5]!)).toBe('Find where the card is drawn');
  expect(exemplarTitle(corpus[3]!)).toBe('core');
  const b = p0!.exemplars.map((e) => e.bottom);
  expect([b[1]! - b[0]!]).toEqual([25]);
  expect(b[0]).toBe(1.5 + 7 + 14 + 3 + 14 + 3 + 1 + 3 + (5 * 14 + 4 * 3) + 7 + 25 + 1.5);
});

test('the card\'s rows never read as a glitch: no label twice, the next distinct one takes the row, and a fraction of a cent is <$0.01 (R5-4)', () => {
  const wire = structuredClone(WIRE);
  wire.clusters[0]!.exemplars = ['a1', 'a2', 'a3'];
  const corpus = corpusOf().map((c) => (c.id === 'a1' ? { ...c, cost: 0.0029 } : c.id === 'a2' ? { ...c, cost: 0.0026 } : c));
  const a = toAtlas(wire, 1);
  const p0 = cardsOf(a, corpus, placesOf(a, undefined), false).find((c) => c.id === 0)!;
  expect(p0.exemplars.map((e) => [e.id, e.cost])).toEqual([['a1', '<$0.01'], ['a3', '–']]);
  expect(new Set(p0.exemplars.map((e) => e.title)).size).toBe(p0.exemplars.length);
  const same = corpus.map((c) => (c.id === 'a3' ? { ...c, opening: 'Warmup' } : c));
  expect(cardsOf(a, same, placesOf(a, undefined), false).find((c) => c.id === 0)!.exemplars.map((e) => e.title)).toEqual(['siftd']);
  expect([exemplarCost(0), exemplarCost(0.004), exemplarCost(0.0099), exemplarCost(0.01), exemplarCost(null)]).toEqual(['$0.00', '<$0.01', '<$0.01', '$0.01', '–']);
});

test('a share never says all or none when it is not, and an opening is its first words whole, at most 28 characters', () => {
  expect([pctOf(996, 1000), pctOf(1000, 1000), pctOf(4, 1000), pctOf(0, 5), pctOf(1, 3), pctOf(1, 0)]).toEqual(['99%', '100%', '<1%', '0%', '33%', '']);
  expect(openingKey('[SUGGESTION MODE: Suggest what the user might type next]')).toBe('[SUGGESTION MODE: Suggest');
  expect(openingKey('You classify Discord image attachments for the crew')).toBe('You classify Discord image');
  expect(openingKey('Warmup')).toBe('Warmup');
  expect(openingKey('/home/kaygee/code/siftd/ui/target/finish/shots/r3')).toBe('');
  expect([isPreamble('Warmup'), isPreamble('/clear'), isPreamble('[SUGGESTION MODE: x'), isPreamble('Fix the warmup')]).toEqual([true, true, true, false]);
});

test('IN VIEW names the place holding the most kept grains at every view, and keeps the room of the longest name', () => {
  seedCorpus([]);
  const a = toAtlas(WIRE, 1);
  const whole = sheetView(a, undefined, null, 1000, 700, -1, -1, 1, '', '', '');
  expect([whole.inView, whole.inViewKept]).toEqual(['siftd / sieve', 3]);
  const t = blankTargets(6);
  (t as { ids: readonly string[] }).ids = ['a1', 'a2', 'a3', 'b1', 'b2', 'b3'];
  t.f[0] = HELD;
  t.f[1] = HELD;
  const kept = sheetView(a, t, null, 1000, 700, -1, -1, 1, '', '', '');
  expect([kept.inView, kept.inViewKept]).toEqual(['core / assignment', 3]);
  expect(whole.inViewRoom).toBe(14);
  expect(monoLines('-users-kaygee-code-siftd--7 / embeddings 695', 11.5, 219)).toBe(2);
  expect(monoLines('vouch / vertex 43', 11.5, 219)).toBe(1);
  expect(monoLines('a'.repeat(70), 11.5, 219)).toBe(3);
});

test('a server that does not say what is empty is read as none empty; everything surveyed says nothing', () => {
  expect(toAtlas(WIRE, 1).empty).toBe(0);
  expect(tallyOf(toAtlas(WIRE, 1))).toEqual({ pending: 1, empty: 0, surveyed: '6 OF 7 SURVEYED' });
  expect(tallyOf(toAtlas(wire(6, undefined), 1))).toEqual({ pending: 0, empty: 0, surveyed: '' });
  expect(tallyOf(toAtlas(wire(8, 5), 1))).toEqual({ pending: 0, empty: 2, surveyed: '6 SURVEYED' });
  const none = viewOf({ status: 'no_index', hint: 'siftd embed', index: { conversations_total: 9, conversations_empty: 3 } });
  expect([none.unsurveyed, none.empty, none.surveyed]).toEqual([0, 0, '']);
});
