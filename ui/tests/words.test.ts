import { readFileSync } from 'node:fs';
import { expect, test } from 'bun:test';
// @ts-expect-error the page module is plain JavaScript
import { found } from '../modules/web/words.js';
// @ts-expect-error the page module is plain JavaScript
import { INK } from '../modules/web/index.js';

test('exactly the words found are marked: whole words, whatever their case and accents, phrases across whatever is between', () => {
  const marked = (text: string, words: string[]) => found(text, words).map(([from, to]: [number, number]) => text.slice(from, to));
  const words = ['sluice', 'reading room', 'cafe', 'room'];
  const hits = ['sluice', 'Sluice', 'SLUICE', 'reading room', 'Reading\n  Room', 'reading_room', 'café', 'cafe\u0301', 'room'];
  const misses = ['sluices', 'presluice', 'reading', 'rooms', 'reading the', 'slu ice', '123'];
  const between = [' ', ', ', '\n', ' (', '"', ' — '];
  let seed = 7;
  const pick = <T>(of: readonly T[]) => of[(seed = (seed * 1103515245 + 12345) % 2147483648) % of.length]!;
  for (let n = 0; n < 200; n++) {
    let text = '';
    const want: string[] = [];
    for (let k = 0; k < 8; k++) {
      const hit = pick([true, false]), said = hit ? pick(hits) : pick(misses);
      // `reading` before `room` is the phrase, so a stop word keeps them apart.
      text += `${said}${pick(between)}and${pick(between)}`;
      if (hit) want.push(said);
    }
    expect([text, marked(text, words)]).toEqual([text, want]);
  }
  expect(found('sluice', [])).toEqual([]);
});

test('the marks\' colours are app.tamber\'s', () => {
  const tamber = readFileSync(new URL('../app.tamber', import.meta.url), 'utf8');
  for (const [name, value] of Object.entries(INK)) expect(tamber).toMatch(new RegExp(`^\\s+${name.replace('.', '\\.')} = ${(value as string).replace(/[()]/g, '\\$&')}$`, 'm'));
});
