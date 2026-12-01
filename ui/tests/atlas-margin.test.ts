// The atlas's margin (atlas.contract's title block, datum note, gazetteer and place card): what the survey
// covers, read from the wire (lib/atlas/data.ts `tallyOf`), and what the view says of it (lib/atlas/sources.ts).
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

/** The fixture's six grains under an index that counts `total` conversations, `empty` of them with no exchange. */
const wire = (total: number, empty: number | undefined) => ({
  ...WIRE,
  index: { ...WIRE.index, conversations_indexed: 6, conversations_total: total, ...(empty === undefined ? {} : { conversations_empty: empty }) },
});
const viewOf = (body: unknown) => sheetView(toAtlas(body, 1), undefined, null, 1000, 700, -1, -1, 1, '', '', '');

test('empty is not unsurveyed: with nothing pending the empty are said as empty, and siftd embed is not asked for', () => {
  // The owner's archive today: 20,504 surveyed, 590 empty, nothing pending.
  const a = toAtlas(wire(6 + 590, 590), 1);
  expect(a.empty).toBe(590);
  expect(tallyOf(a)).toEqual({ pending: 0, empty: 590, surveyed: '6 SURVEYED' });
  const v = viewOf(wire(6 + 590, 590));
  expect([v.unsurveyed, v.empty, v.surveyed, v.indexed]).toEqual([0, 590, '6 SURVEYED', 6]);
});

test('some pending: N not yet surveyed counts the pending only, and the datum leaves the empty out of the whole', () => {
  // 6 surveyed, 12,000 empty, 9,000 pending: 6 OF 9006 SURVEYED.
  const a = toAtlas(wire(6 + 12000 + 9000, 12000), 1);
  expect(tallyOf(a)).toEqual({ pending: 9000, empty: 12000, surveyed: '6 OF 9006 SURVEYED' });
  const v = viewOf(wire(6 + 12000 + 9000, 12000));
  expect([v.unsurveyed, v.empty, v.surveyed]).toEqual([9000, 12000, '6 OF 9006 SURVEYED']);
  // Pending with none empty.
  expect(tallyOf(toAtlas(wire(7, 0), 1))).toEqual({ pending: 1, empty: 0, surveyed: '6 OF 7 SURVEYED' });
});

test('the gazetteer\'s head breaks anywhere inside its own cell, as the term does; the figures stay on line one', () => {
  // A workspace with no space in it (`-users-kaygee-code-siftd--7`) ran under the square's stamp while the head was
  // `flex="none"`: it must shrink to its cell and break there.
  const contract = readFileSync(join(import.meta.dir, '..', 'atlas.contract'), 'utf8');
  const line = (needle: string) => contract.split('\n').find((l) => l.includes(needle)) ?? '';
  const head = line('text bindHyphens(p.head) font-size=12.5'), term = line('text bindHyphens(p.head != "" ? `/ ${p.term}` : p.term)');
  for (const l of [head, term]) {
    expect(l).toContain('min-width=0');
    expect(l).toContain('overflow-wrap="anywhere"');
    expect(l).not.toContain('flex="none"');
  }
  // The square and the figures beside it do not shrink or wrap: they hold the first line.
  for (const needle of ['text p.square class=Stamp', 'text `${grouped(p.kept)}/${grouped(p.size)}`', 'text p.cost class=Fact']) expect(line(needle)).toContain('flex="none"');
});

test('a name breaks only at its ` / `, never at its own hyphen: the card\'s WORKSPACE and HARNESS rows and the gazetteer bind them (R5-6)', () => {
  const contract = readFileSync(join(import.meta.dir, '..', 'atlas.contract'), 'utf8');
  // A word joiner after each hyphen: no break there, nothing drawn, no width; the hyphen stays the face's own.
  expect(contract).toContain('fn bindHyphens(s: string): string = s.replaceAll("-", "-\\u{2060}")');
  const lines = contract.split('\n');
  for (const needle of ['text bindHyphens(c.workspace) class=Fact', 'text bindHyphens(c.harness) class=Fact', 'text bindHyphens(p.head) font-size=12.5', 'text bindHyphens(p.head != "" ? `/ ${p.term}` : p.term) font-size=12.5']) {
    expect(lines.filter((l) => l.includes(needle)).length).toBe(1);
  }
  // None of these is set unbound any more.
  for (const bare of ['text c.workspace class', 'text c.harness class', 'text p.head font-size', 'text (p.head != "" ? `/ ${p.term}`']) expect(contract).not.toContain(bare);
  // The card counts its rows at spaces alone, as the view now breaks them: `meta-discussion` is one word.
  expect(monoLines('agent-auth 17% · meta-discussion 17%', 11, 10 * 0.65 * 11)).toBe(4);
});

test('the labs row counts the grains the sheet shows: its marks and its +N sum to the loud figure', () => {
  const a = toAtlas(WIRE, 1);
  // Six labs on the sheet's six grains, and z9 (unknown) off the sheet: the row is five marks and one +N.
  const vendors = ['anthropic', 'openai', 'google', 'xai', 'mistral', 'deepseek'];
  const corpus = [...WIRE.points.ids.map((id, i) => conv({ id, vendor: vendors[i]! })), conv({ id: 'z9', vendor: 'unknown' })];
  const sum = (labs: { count: number }[]) => labs.reduce((n, s) => n + s.count, 0);
  const all = labsOf(a, undefined, corpus);
  expect(sum(all)).toBe(shownOf(a, undefined));
  expect(sum(all)).toBe(6);
  expect(all.map((s) => s.token)).toEqual(['by:anthropic', 'by:deepseek', 'by:google', 'by:mistral', 'by:openai', '']);
  // Under a sift: a1 and b2 held, z9 kept but not on the sheet (the Pan's own labs would count it).
  const t = blankTargets(corpus.length);
  (t as { ids: readonly string[] }).ids = corpus.map((c) => c.id);
  t.f[0] = HELD;
  t.f[4] = HELD;
  const kept = labsOf(a, t, corpus);
  expect(sum(kept)).toBe(shownOf(a, t));
  expect(sum(kept)).toBe(4);
  expect(kept.some((s) => s.token === 'by:unknown' || s.token === 'by:anthropic')).toBe(false);
  // Not yet known: no row rather than a wrong one.
  expect(labsOf(a, t, null)).toEqual([]);
});

// The fixture's place 0 (`siftd / sieve`: a1, a2, a3; workspace siftd 83%, claude_code 60%) and place 1 (`core /
// assignment`: b1, b2, b3; the wire says no workspace or harness), with z9 off the sheet.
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
  // Place 1: no workspace or harness on the wire, one sub-agent of three, and no opening that begins half of it.
  expect(p1).toMatchObject({ id: 1, head: '', term: 'core / assignment', workspace: '', harness: '', agents: '33%', opens: '', opensShare: '', cost: '$104.50' });
  // Under a sift the cost is the kept's of all: b2 held.
  const t = blankTargets(corpus.length);
  (t as { ids: readonly string[] }).ids = corpus.map((c) => c.id);
  t.cost.set(corpus.map((c) => c.cost ?? NaN));
  t.f[4] = HELD;
  t.bay.set(corpus.map((_, i) => (i === 4 ? 0 : -1)));
  const sifted = cardsOf(a, corpus, placesOf(a, t), true).find((c) => c.id === 1)!;
  expect([sifted.kept, sifted.cost]).toEqual(['2 of 3', '$4.50 of $104.50']);
  // Not known yet: no cards rather than empty ones.
  expect(cardsOf(a, null, placesOf(a, undefined), false)).toEqual([]);
});

test('the card does not overstate: a leading workspace or harness under 40% names the two leading with their shares; the unpriced are said', () => {
  const wire = structuredClone(WIRE);
  wire.clusters[0]!.workspace!.share = 0.34;
  wire.clusters[0]!.harness!.share = 0.34;
  const a = toAtlas(wire, 1);
  const corpus = corpusOf().map((c) => (c.id === 'a3' ? { ...c, workspace: '/w/loops', name: 'loops', harness: 'codex_cli' } : c.id.startsWith('a') ? { ...c, workspace: '/w/siftd', name: 'siftd', harness: 'claude_code' } : c));
  const p0 = cardsOf(a, corpus, placesOf(a, undefined), false).find((c) => c.id === 0)!;
  // Each share is bound to its leaf (a no-break space), so a wrap never leaves a share alone on a line.
  expect([p0.workspace, p0.workspaceShare]).toEqual(['siftd 67% · loops 33%', '']);
  expect([p0.harness, p0.harnessShare]).toEqual(['Claude Code 67% · Codex CLI 33%', '']);
  // At 40% or more the wire's leader stands alone with its share.
  const whole = cardsOf(toAtlas(WIRE, 1), corpus, placesOf(toAtlas(WIRE, 1), undefined), false).find((c) => c.id === 0)!;
  expect([whole.workspace, whole.workspaceShare]).toEqual(['siftd', '83%']);
  // The unpriced: on the figures' line when it fits there whole, else on a line of its own, and the rows below end lower.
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
  // The wire's exemplars in its order: a2 (Warmup, a preamble: its workspace), a1 (the same: it reads as a2 does, so
  // it gives way, R5-4), a3 (cut at a whole word).
  expect(p0!.exemplars.map((e) => [e.id, e.title, e.cost])).toEqual([['a2', 'siftd', '$2.00'], ['a3', p0!.exemplars[1]!.title, '–']]);
  const title = p0!.exemplars[1]!.title;
  expect('fix the ranking of the vertex search in the sheet'.startsWith(title)).toBe(true);
  expect(title).not.toContain('…');
  expect(title.split(' ').length).toBeGreaterThan(3);
  expect(p1!.exemplars.map((e) => e.title)).toEqual(['tidy']);
  expect(exemplarTitle(corpus[5]!)).toBe('Find where the card is drawn');
  expect(exemplarTitle(corpus[3]!)).toBe('core');
  // Each row ends 25 px below the last (a rule, 4 + 16 + 4), the first below the counted top part; the view lays
  // only the rows that end inside the legend's box.
  const b = p0!.exemplars.map((e) => e.bottom);
  expect([b[1]! - b[0]!]).toEqual([25]);
  // The top part: 1.5 rule, 7, the name (1 line), the figures, a hairline, four facts (workspace, harness, sub-agents,
  // opens, days: five), 7, and the foot's 1.5 rule after the row.
  expect(b[0]).toBe(1.5 + 7 + 14 + 3 + 14 + 3 + 1 + 3 + (5 * 14 + 4 * 3) + 7 + 25 + 1.5);
});

test('the card\'s rows never read as a glitch: no label twice, the next distinct one takes the row, and a fraction of a cent is <$0.01 (R5-4)', () => {
  // warmup / ready on the real archive: its exemplars were two `.config` rows at $0.0029 and $0.0026, read `$0.00`.
  const wire = structuredClone(WIRE);
  wire.clusters[0]!.exemplars = ['a1', 'a2', 'a3'];
  const corpus = corpusOf().map((c) => (c.id === 'a1' ? { ...c, cost: 0.0029 } : c.id === 'a2' ? { ...c, cost: 0.0026 } : c));
  const a = toAtlas(wire, 1);
  const p0 = cardsOf(a, corpus, placesOf(a, undefined), false).find((c) => c.id === 0)!;
  expect(p0.exemplars.map((e) => [e.id, e.cost])).toEqual([['a1', '<$0.01'], ['a3', '–']]);
  expect(new Set(p0.exemplars.map((e) => e.title)).size).toBe(p0.exemplars.length);
  // Fewer distinct, fewer rows: with every exemplar reading `siftd`, one row.
  const same = corpus.map((c) => (c.id === 'a3' ? { ...c, opening: 'Warmup' } : c));
  expect(cardsOf(a, same, placesOf(a, undefined), false).find((c) => c.id === 0)!.exemplars.map((e) => e.title)).toEqual(['siftd']);
  // Nothing spent is $0.00; a cent or more in dollars.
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
  // Every grain kept: three a place, the lower id first.
  expect([whole.inView, whole.inViewKept]).toEqual(['siftd / sieve', 3]);
  // a1 and a2 held: core / assignment holds the most kept.
  const t = blankTargets(6);
  (t as { ids: readonly string[] }).ids = ['a1', 'a2', 'a3', 'b1', 'b2', 'b3'];
  t.f[0] = HELD;
  t.f[1] = HELD;
  const kept = sheetView(a, t, null, 1000, 700, -1, -1, 1, '', '', '');
  expect([kept.inView, kept.inViewKept]).toEqual(['core / assignment', 3]);
  // One line of room here; a name and count past 29 letters of Fact at 11.5 take two.
  expect(whole.inViewRoom).toBe(14);
  expect(monoLines('-users-kaygee-code-siftd--7 / embeddings 695', 11.5, 219)).toBe(2);
  expect(monoLines('vouch / vertex 43', 11.5, 219)).toBe(1);
  expect(monoLines('a'.repeat(70), 11.5, 219)).toBe(3);
});

test('a server that does not say what is empty is read as none empty; everything surveyed says nothing', () => {
  // The fixture's own wire: 6 of 7, no `conversations_empty`.
  expect(toAtlas(WIRE, 1).empty).toBe(0);
  expect(tallyOf(toAtlas(WIRE, 1))).toEqual({ pending: 1, empty: 0, surveyed: '6 OF 7 SURVEYED' });
  expect(tallyOf(toAtlas(wire(6, undefined), 1))).toEqual({ pending: 0, empty: 0, surveyed: '' });
  // More empty than is off the sheet is a server's mistake: never a negative pending, never more empty than missing.
  expect(tallyOf(toAtlas(wire(8, 5), 1))).toEqual({ pending: 0, empty: 2, surveyed: '6 SURVEYED' });
  // Not ready: nothing is said.
  const none = viewOf({ status: 'no_index', hint: 'siftd embed', index: { conversations_total: 9, conversations_empty: 3 } });
  expect([none.unsurveyed, none.empty, none.surveyed]).toEqual([0, 0, '']);
});
