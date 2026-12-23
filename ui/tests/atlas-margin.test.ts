import { afterEach, expect, test } from 'bun:test';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { seedAtlas, tallyOf, toAtlas } from '../lib/atlas/data';
import { cardsOf, exemplarCost, exemplarTitle, labsOf, monoLines, openingKey, pctOf } from '../lib/atlas/place';
import { placesOf, sheetView } from '../lib/atlas/sources';
import { seedCorpus } from '../lib/corpus';
import { blankTargets, HELD } from '../lib/field/store';
import { ATLAS_WIRE as WIRE, conv } from './fixtures';

afterEach(() => { seedAtlas(null); seedCorpus(null); });

const wire = (total: number, empty: number | undefined) => ({
  ...WIRE,
  index: { ...WIRE.index, conversations_indexed: 6, conversations_total: total, ...(empty === undefined ? {} : { conversations_empty: empty }) },
});

/** Those on the map, and `off` that are not; the first `held` of all these are held back. */
const sifted = (off: number, held = 0) => {
  const t = blankTargets(6 + off);
  (t as { ids: readonly string[] }).ids = [...Array.from({ length: off }, (_, i) => `off${i}`), ...WIRE.points.ids];
  for (let i = 0; i < held; i++) t.f[i] = HELD;
  return t;
};
const offIn = (body: unknown, t: ReturnType<typeof sifted> | undefined) => sheetView(toAtlas(body, 1), t, null, 1000, 700, -1, -1, 1, '', '', '').off;

test('of the kept, those not on the map are counted, and only they; why is said as far as the wire tells', () => {
  // Nothing was said in any of them: they have no place, and a rebuild gives them none.
  const wordless = wire(6 + 5, 5);
  expect(tallyOf(toAtlas(wordless, 1))).toEqual({ pending: 0, empty: 5 });
  expect(offIn(wordless, sifted(5))).toBe('5 of the kept are not on the map: nothing was said in them.');
  expect(offIn(wordless, sifted(5, 4))).toBe('1 of the kept is not on the map: nothing was said in it.');
  expect(offIn(wordless, sifted(5, 5))).toBe('');
  // They wait to be set down.
  const waiting = wire(6 + 5, 0);
  expect(tallyOf(toAtlas(waiting, 1))).toEqual({ pending: 5, empty: 0 });
  expect(offIn(waiting, sifted(5, 2))).toBe('3 of the kept are not on the map yet: run siftd rebuild.');
  // Some of each, and the wire does not say which.
  expect(tallyOf(toAtlas(wire(6 + 5, 2), 1))).toEqual({ pending: 3, empty: 2 });
  expect(offIn(wire(6 + 5, 2), sifted(5))).toBe('5 of the kept are not on the map: nothing was said in them, or they wait for siftd rebuild.');
  // Before the sift answers nothing is known to be kept.
  expect(offIn(wordless, undefined)).toBe('');
});

test('the gazetteer\'s head breaks anywhere inside its own cell, as the term does; the figures stay on line one', () => {
  const contract = readFileSync(join(import.meta.dir, '..', 'atlas.contract'), 'utf8');
  const line = (needle: string) => contract.split('\n').find((l) => l.includes(needle)) ?? '';
  const head = line('testId=`gaz-head-${p.id}`');
  const term = line('p.head != "" ? `/ ${p.term}` : p.term');
  for (const l of [head, term]) {
    expect(l).toContain('min-width=0');
    expect(l).toContain('overflow-wrap="anywhere"');
    expect(l).not.toContain('flex="none"');
  }
  for (const needle of ['text p.square class=Stamp', '`${grouped(p.kept)}/${grouped(p.size)}`) class=Fact', 'p.cost) class=Fact']) expect(line(needle)).toContain('flex="none"');
});

test('a name among others on the card never breaks at its own hyphen (R5-6); in the list of places, where only one longer than its line breaks, it does so there and not inside a word', () => {
  const contract = readFileSync(join(import.meta.dir, '..', 'atlas.contract'), 'utf8');
  const bind = contract.match(/^fn (\w+)\((\w+): string\): string = \2\.replaceAll\("-", "-\\u\{2060\}"\)$/m)?.[1];
  expect(bind).toBeDefined();
  const lines = contract.split('\n');
  for (const value of ['c.workspace', 'c.harness']) expect(lines.filter((l) => l.trimStart().startsWith(`text ${bind}(${value}) `))).toHaveLength(1);
  for (const value of ['p.head', '(p.head != "" ? `/ ${p.term}` : p.term)']) expect(lines.filter((l) => l.trimStart().startsWith(`text ${value} `))).toHaveLength(1);
  expect(monoLines('agent-auth 17% · meta-discussion 17%', 11, 10 * 0.65 * 11)).toBe(4);
});

test('the labs row counts the kept, on the map or not: its marks and its +N sum to the count in the bar', () => {
  const a = toAtlas(WIRE, 1);
  const vendors = ['anthropic', 'openai', 'google', 'xai', 'mistral', 'deepseek'];
  const corpus = [...WIRE.points.ids.map((id, i) => conv({ id, vendor: vendors[i]! })), conv({ id: 'z9', vendor: 'unknown' })];
  const sum = (labs: { count: number }[]) => labs.reduce((n, s) => n + s.count, 0);
  const all = labsOf(a, undefined, corpus);
  expect(sum(all)).toBe(corpus.length);
  expect(all.map((s) => s.token)).toEqual(['by:=anthropic', 'by:=deepseek', 'by:=google', 'by:=mistral', 'by:=openai', '']);
  const t = blankTargets(corpus.length);
  (t as { ids: readonly string[] }).ids = corpus.map((c) => c.id);
  t.f[0] = HELD;
  t.f[4] = HELD;
  const kept = labsOf(a, t, corpus);
  expect(sum(kept)).toBe(corpus.length - 2);
  expect(kept.map((s) => s.token)).toContain('by:=unknown');
  expect(kept.map((s) => s.token)).not.toContain('by:=anthropic');
  expect(labsOf(a, t, null)).toEqual([]);
});

const DAY = 86_400_000, T0 = Date.UTC(2026, 2, 2, 15);
const corpusOf = () => [
  conv({ id: 'a1', title: 'Tidy it', at: T0, cost: 1 }),
  conv({ id: 'a2', title: 'Tidy it', at: T0 + 3 * DAY, cost: 2, parent: 'a1', kin: 'subagent', agentNote: '' }),
  conv({ id: 'a3', title: 'fix the ranking of the vertex search in the sheet', at: T0 + 9 * DAY, cost: null }),
  conv({ id: 'b1', title: '', name: 'core', at: T0 + DAY, cost: 0.5 }),
  conv({ id: 'b2', title: 'tidy', name: 'core', at: T0 + 2 * DAY, cost: 100 }),
  conv({ id: 'b3', title: '', name: 'core', kin: 'subagent', parent: 'b2', agentNote: 'Find where the card is drawn', at: T0 + 2 * DAY, cost: 4 }),
  conv({ id: 'z9', title: '' }),
];

test('a place card says what a place is, only in measured things: the wire\'s shares, the sub-agents, the opening, the days, the cost', () => {
  const a = toAtlas(WIRE, 1), corpus = corpusOf();
  const [p0, p1] = cardsOf(a, corpus, placesOf(a, undefined), false);
  expect(p0).toMatchObject({
    id: 0, head: 'siftd', term: 'sieve', kept: '3 of 3', cost: '$3.00 · 1 unpriced', unpriced: '',
    workspace: 'siftd', workspaceShare: '83%', harness: 'Claude Code', harnessShare: '60%',
    agents: '33%', opens: '"Tidy it"', opensShare: '67%', first: T0, last: T0 + 9 * DAY,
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

test('an exemplar is a row that opens: its title\'s first words whole, and that there are more, its agent\'s type or its workspace when it has none', () => {
  const a = toAtlas(WIRE, 1), corpus = corpusOf();
  const [p0, p1] = cardsOf(a, corpus, placesOf(a, undefined), false);
  expect(p0!.exemplars.map((e) => [e.id, e.title, e.cost])).toEqual([
    ['a2', 'Tidy it', '$2.00'],
    ['a3', 'fix the ranking of the vertex search…', '–'],
  ]);
  expect(p1!.exemplars.map((e) => e.title)).toEqual(['tidy']);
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
  const same = corpus.map((c) => (c.id === 'a3' ? { ...c, title: 'Tidy it' } : c));
  expect(cardsOf(a, same, placesOf(a, undefined), false).find((c) => c.id === 0)!.exemplars.map((e) => e.title)).toEqual(['Tidy it']);
  expect([exemplarCost(0), exemplarCost(0.004), exemplarCost(0.0099), exemplarCost(0.01), exemplarCost(null)]).toEqual(['$0.00', '<$0.01', '<$0.01', '$0.01', '–']);
});

test('a share never says all or none when it is not, and an opening is its first words whole, at most 28 characters', () => {
  expect([pctOf(996, 1000), pctOf(1000, 1000), pctOf(4, 1000), pctOf(0, 5), pctOf(1, 3), pctOf(1, 0)]).toEqual(['99%', '100%', '<1%', '0%', '33%', '']);
  expect(openingKey('[SUGGESTION MODE: Suggest what the user might type next]')).toBe('[SUGGESTION MODE: Suggest');
  expect(openingKey('You classify Discord image attachments for the crew')).toBe('You classify Discord image');
  expect(openingKey('Warmup')).toBe('Warmup');
  expect(openingKey('/home/kaygee/code/siftd/ui/target/finish/shots/r3')).toBe('');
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

test('a server that does not say what is empty is read as none empty', () => {
  expect(toAtlas(WIRE, 1).empty).toBe(0);
  expect(tallyOf(toAtlas(WIRE, 1))).toEqual({ pending: 1, empty: 0 });
  expect(tallyOf(toAtlas(wire(6, undefined), 1))).toEqual({ pending: 0, empty: 0 });
  expect(tallyOf(toAtlas(wire(8, 5), 1))).toEqual({ pending: 0, empty: 2 });
  const none = sheetView(toAtlas({ status: 'no_index', hint: 'siftd rebuild', index: { conversations_total: 9, conversations_empty: 3 } }, 1), sifted(3), null, 1000, 700, -1, -1, 1, '', '', '');
  expect(none.off).toBe('');
});
