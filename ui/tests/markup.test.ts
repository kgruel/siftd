// A name comes from a log, a folder, a branch or another person, and may be written to be read as markup or as an address:
// git takes `<svg/onload=…>` for a branch. So nothing here hands text to a parser, Markdown is of what was said alone, and
// a link goes to a page of ours.
import { expect, test } from 'bun:test';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { pages } from './vocabulary';

const lines = pages().flatMap((file) => readFileSync(join(import.meta.dir, '..', file), 'utf8').split('\n').map((line) => ({ file, line })));
const having = (word: RegExp) => lines.filter(({ line }) => word.test(line)).map(({ file, line }) => `${file}: ${line.trim()}`);

test('no text is handed to a parser of markup or of code', () => {
  expect(having(/\b(?:innerHTML|outerHTML|insertAdjacentHTML|createContextualFragment|srcdoc|DOMParser)\b|document\.write\b(?!')|\beval\(|\bnew Function\b/)).toEqual([]);
});

test('Markdown is what was asked, said or thought, and no name', () => {
  const laid = lines.flatMap(({ line }) => /\btext (\S+) markup="(\w+)"/.exec(line)?.slice(1, 3).join(' ') ?? []);
  expect([...new Set(laid)].sort()).toEqual(['c.text markdown', 'e.body markdown', 'p.text markdown', 't.prompt markdown']);
  expect(having(/\bmarkup=/)).toHaveLength(laid.length);
});

test('a link goes to a page of ours, by a conversation\'s id and by nothing else that a log says', () => {
  const to = lines.filter(({ file }) => file.endsWith('.contract')).flatMap(({ line }) => [...line.matchAll(/\bhref=(\((?:[^()]|\([^()]*\))*\)|`[^`]*`|[^\s,]+)/g)].map((m) => m[1]!));
  expect(to.length).toBeGreaterThan(15);
  for (const href of new Set(to)) expect(href).toMatch(/^(?:href|back|\(?path\("(?:home|assay|atlas|card)"\)(?: \+ query\))?|\(path\("conv", (?:\w+\.)?(?:id|sender|agent)\) \+ query\)|`\/c\/\$\{\w+\.id\}\$\{query\}`)$/);
});
