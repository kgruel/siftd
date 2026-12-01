// The atlas's margin (atlas.contract's title block, datum note, gazetteer and place card): what the survey
// covers, read from the wire (lib/atlas/data.ts `tallyOf`), and what the view says of it (lib/atlas/sources.ts).
import { afterEach, expect, test } from 'bun:test';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { seedAtlas, tallyOf, toAtlas } from '../lib/atlas/data';
import { labsOf } from '../lib/atlas/place';
import { sheetView, shownOf } from '../lib/atlas/sources';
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
  const head = line('text p.head font-size=12.5'), term = line('text (p.head != "" ? `/ ${p.term}` : p.term)');
  for (const l of [head, term]) {
    expect(l).toContain('min-width=0');
    expect(l).toContain('overflow-wrap="anywhere"');
    expect(l).not.toContain('flex="none"');
  }
  // The square and the figures beside it do not shrink or wrap: they hold the first line.
  for (const needle of ['text p.square class=Stamp', 'text `${grouped(p.kept)}/${grouped(p.size)}`', 'text p.cost class=Fact']) expect(line(needle)).toContain('flex="none"');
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
