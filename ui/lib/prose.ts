// A text cut at its Markdown tables. Exact's Markdown reads a table and draws the lines it is written in, so a table
// here is rows and cells for the reader to lay as one. Where a table begins and ends is Exact's own rule
// (markdown/src/block.rs), so nothing it reads as something else (code, a quotation, a list's line) is cut.
import type { Result } from '../app.contract.d.ts';

export type Part = Result<'transcript'>['turns'][number]['events'][number]['parts'][number];
type Cell = Part['head'][number];

const FENCE = /^ {0,3}(`{3,}|~{3,})(.*)$/;
/** A line that is something else however many bars it has: a quotation, a heading, a list's, a footnote's. */
const OTHER = /^\s*(>|#{1,6}\s|[-*+]\s|\d+[.)]\s|\[\^[^\]\s]+\]:)/;
const isRule = (line: string | undefined): boolean => line !== undefined && line.includes('-') && line.includes('|') && /^[|\-: \t\r]*$/.test(line);
const isRow = (line: string | undefined): boolean => line !== undefined && line.includes('|') && line.trim() !== '';

/** The cells of a row, as they are written: a bar in one is `\|`. */
const split = (line: string): string[] => line.trim().replace(/^\|/, '').replace(/(?<!\\)\|$/, '').split(/(?<!\\)\|/).map((c) => c.replaceAll('\\|', '|').replace(/<br\s*\/?>/gi, '\n').trim());

/** Longer than this and a cell's words wrap; a shorter one stands on its line. */
const ONE_LINE = 28;
/** What Markdown inside a cell can be. A cell is one line of a table, so what would begin a block there is only text. */
const MARKED = /[`*_~[\\<]|https?:/;
const literal = (text: string): string => text.replace(/^(\d+)([.)])(?=\s)/, '$1\\$2').replace(/^([-+*>]|#{1,6})(?=\s)/, '\\$1');

const cell = (text: string, align: string, key: string): Cell => {
  const marked = MARKED.test(text) && /[\p{L}\p{N}]/u.test(text);
  return { key, text: marked ? literal(text) : text, marked, align, long: text.length > ONE_LINE };
};

/** The parts of a text in order, its tables apart from what is between them; none when it has no table, and is laid whole. */
export function partsOf(text: string): Part[] {
  if (!text.includes('|')) return [];
  const lines = text.split('\n'), parts: Part[] = [];
  let from = 0, fence = '', tables = 0;
  const words = (to: number) => {
    const said = lines.slice(from, to).join('\n');
    if (said.trim() !== '') parts.push({ key: `p${parts.length}`, text: said, head: [], rows: [] });
  };
  for (let i = 0; i < lines.length; i++) {
    const mark = FENCE.exec(lines[i]!);
    if (fence !== '') { if (mark && mark[1]!.startsWith(fence) && mark[2]!.trim() === '') fence = ''; continue; }
    if (mark && !(mark[1]![0] === '`' && mark[2]!.includes('`'))) { fence = mark[1]!; continue; }
    if (!isRow(lines[i]) || !isRule(lines[i + 1]) || OTHER.test(lines[i]!)) continue;
    let last = i + 1;
    while (isRow(lines[last + 1])) last += 1;
    words(i);
    const head = split(lines[i]!);
    const aligns = split(lines[i + 1]!).map((r) => (/^:.*:$/.test(r) ? 'center' : r.endsWith(':') ? 'right' : 'left'));
    // As wide as its head. A row that is short has empty cells; one with a bar too many keeps the rest in its last.
    const row = (cells: string[], r: number) => head.map((_, k) => cell(k === head.length - 1 ? cells.slice(k).join(' | ') : cells[k] ?? '', aligns[k] ?? 'left', `${r}.${k}`));
    parts.push({ key: `p${parts.length}`, text: '', head: head.some((h) => h !== '') ? row(head, 0) : [], rows: lines.slice(i + 2, last + 1).map((line, r) => ({ key: `r${r}`, cells: row(split(line), r + 1) })) });
    tables += 1;
    from = i = last;
    from += 1;
  }
  if (tables === 0) return [];
  words(lines.length);
  return parts;
}
