import { readFileSync } from 'node:fs';
import { expect, test } from 'bun:test';
// @ts-expect-error the page module is plain JavaScript
import { found } from '../modules/web/words.js';
// @ts-expect-error the page module is plain JavaScript
import { INK, OVER } from '../modules/web/index.js';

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

test('what the pointer lays over a dark or a gold key leaves its words as plain as they were, or plainer than 4.5 to 1', () => {
  const tamber = readFileSync(new URL('../app.tamber', import.meta.url), 'utf8');
  const rgb = (hex: string) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16));
  const token = (name: string, night: number) => rgb(tamber.match(new RegExp(`^\\s+${name.replaceAll('.', '\\.')} = light-dark\\((#\\w{6}), (#\\w{6})\\)$`, 'm'))![1 + night]!);
  const veils = [...OVER.matchAll(/rgb\((\d+) (\d+) (\d+) \/ ([\d.]+)\)/g)].map((m) => m.slice(1).map(Number));
  // Day's is the ink of a latched key, Night's the ground under the floor.
  expect(veils.map((v) => v.slice(0, 3))).toEqual([token('key.on.ink', 0), token('sunk', 1)]);
  const light = (c: number[]) => c.map((v) => v / 255).map((v) => (v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4)).reduce((y, v, i) => y + v * [0.2126, 0.7152, 0.0722][i]!, 0);
  const contrast = (a: number[], b: number[]) => { const [lo, hi] = [light(a), light(b)].sort((x, y) => x - y); return (hi! + 0.05) / (lo! + 0.05); };
  for (const night of [0, 1]) for (const [ink, face] of [['key.on.ink', 'key.on'], ['kept.ink', 'kept.wash']] as const) {
    const [r, g, b, alpha] = veils[night]!, under = token(face, night);
    const over = [r!, g!, b!].map((v, i) => v * alpha! + under[i]! * (1 - alpha!));
    expect([night, ink, contrast(token(ink, night), over) >= 4.5]).toEqual([night, ink, true]);
    // Pressed, a gold key's face is sunk under the same ink, and a plain key's under its own.
    if (ink === 'kept.ink') expect(contrast(token(ink, night), token('sunk', night))).toBeGreaterThan(4.5);
    expect(contrast(token('ink.soft', night), token('sunk', night))).toBeGreaterThan(4.5);
  }
});
