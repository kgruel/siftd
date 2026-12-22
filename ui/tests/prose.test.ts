// A reply with a table in it, cut into its parts (lib/prose.ts). The cut follows Exact's Markdown, which reads a table
// and draws its source: what Exact reads as something else must stay in the words, or it would be drawn as nothing.
import { expect, test } from 'bun:test';
import { partsOf, type Part } from '../lib/prose';

const said = (parts: Part[]) => parts.map((p) => (p.text !== '' ? p.text : [p.head, ...p.rows.map((r) => r.cells)].map((cells) => cells.map((c) => c.text))));
const table = (text: string) => { const parts = partsOf(text); expect(parts.map((p) => p.text)).toEqual(['']); return parts[0]!; };

test('a table is cut from the words round it, and they stay as they were written', () => {
  expect(said(partsOf('Two runs.\n\n| run | took |\n|---|---:|\n| a | 4 s |\n| b | 9 s |\n\n**Take** a.\n\nx|y\n-|-\n1|2'))).toEqual([
    'Two runs.\n', [['run', 'took'], ['a', '4 s'], ['b', '9 s']], '\n**Take** a.\n', [['x', 'y'], ['1', '2']],
  ]);
});

test.each([
  ['no bar', 'Two runs.\n---\nboth fine'],
  ['a bar and no rule', 'a | b\nc | d'],
  ['in a fence', '```\n| a | b |\n|---|---|\n| 1 | 2 |\n```'],
  ['in a longer fence that holds a shorter', '~~~~md\n~~~\n| a |\n|---|\n~~~~'],
  ['quoted', '> | a | b |\n> |---|---|\n> | 1 | 2 |'],
  ["a list's line", '- a | b\n--|--\n'],
])('%s: no table, and the text is laid whole', (_, text) => {
  expect(partsOf(text)).toEqual([]);
});

test('nothing in a row is lost or moved: a short row ends empty, one with a bar too many keeps it, a bar written \\| is a bar', () => {
  const rows = table('| flag | means |\n|---|---|\n| `a\\|b` | either |\n| only |\n| x | y | z |\n| one<br>two | |').rows.map((r) => r.cells.map((c) => c.text));
  expect(rows).toEqual([['`a|b`', 'either'], ['only', ''], ['x', 'y | z'], ['one\ntwo', '']]);
});

test('columns stand as the rule says; a head with no names is none', () => {
  const t = table('| | | |\n|:--|:-:|--:|\n| a | b | c |');
  expect([t.head, t.rows[0]!.cells.map((c) => c.align)]).toEqual([[], ['left', 'center', 'right']]);
});

test("Markdown in a cell is Markdown, but a cell never begins a list, a heading or a quotation of its own", () => {
  const cells = table('| a |\n|---|\n| **3** of 4 |\n| 1. run `x` |\n| # of `x` |\n| - `x` |\n| - |\n| 7 |').rows.map((r) => r.cells[0]!);
  expect(cells.map((c) => [c.text, c.marked])).toEqual([['**3** of 4', true], ['1\\. run `x`', true], ['\\# of `x`', true], ['\\- `x`', true], ['-', false], ['7', false]]);
});
