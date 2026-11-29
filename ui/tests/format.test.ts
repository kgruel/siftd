import { expect, test } from 'bun:test';
import { compact, dayKey, dollars, group, longWhen, shortWhen } from '../lib/format';

const at = (iso: string) => Date.parse(iso);
const NOW = at('2026-11-28T08:00:00Z');

test('compact', () => {
  expect(compact(999)).toBe('999');
  expect(compact(1234)).toBe('1.2k');
  expect(compact(36_318_336)).toBe('36.3M');
  expect(compact(102_000_000)).toBe('102M');
  expect(compact(6_400_000_000)).toBe('6.4B');
});

test('dollars', () => {
  expect(dollars(0.4)).toBe('$0.40');
  expect(dollars(20.0614)).toBe('$20.06');
  expect(dollars(2937.57)).toBe('$2,938');
});

test('a time reads by how far back it is, in the viewer’s zone', () => {
  expect(shortWhen(at('2026-11-28T06:17:00Z'), NOW, 0)).toBe('06:17');
  expect(shortWhen(at('2026-11-27T23:48:00Z'), NOW, 0)).toBe('Fri 23:48');
  expect(shortWhen(at('2026-11-07T10:00:00Z'), NOW, 0)).toBe('7 Nov');
  expect(shortWhen(at('2025-11-07T10:00:00Z'), NOW, 0)).toBe('7 Nov 25');
  // Eight hours west it was still Friday evening when this was started.
  expect(shortWhen(at('2026-11-28T06:17:00Z'), NOW, -480)).toBe('Fri 22:17');
  expect(dayKey(at('2026-11-28T06:17:00Z'), -480)).toBe('2026-11-27');
  expect(longWhen(at('2026-11-27T23:48:00Z'), 0)).toBe('Fri 27 Nov 2026, 23:48');
});

test('group: whole to 9,999, grouped by thousands above', () => {
  expect([0, 9999, 10000, 12279, 20000, 100005, 999999].map(group)).toEqual(['0', '9999', '10,000', '12,279', '20,000', '100,005', '999,999']);
});
