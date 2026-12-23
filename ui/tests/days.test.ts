import { expect, test } from 'bun:test';
import { daysOf, hitDays, isoOf, isoWeek, dayNumber, mixDays, rangeFacts, rangeToken, weekday, BAND_GUTTER, PAGE_PITCH, SEED, type DayRecord } from '../lib/days';

const at = (y: number, m: number, d: number, h = 12) => Date.UTC(y, m - 1, d, h) / 1000;
const rec = (y: number, m: number, d: number, weight = 1, lab = 'a', h = 12): DayRecord => ({ start: at(y, m, d, h), weight, lab });
const opts = { zone: 'UTC', width: 1000 };
const dot = (days: ReturnType<typeof daysOf>, key: string) => days.dots.find((d) => d.key === key)!;

test('a span of up to 62 days is a page, longer is bands', () => {
  const sixtyTwo = daysOf([rec(2026, 10, 1), rec(2026, 12, 1)], opts);
  expect(sixtyTwo.facts.spanDays).toBe(62);
  expect(sixtyTwo.form).toBe('page');
  const sixtyThree = daysOf([rec(2026, 10, 1), rec(2026, 12, 2)], opts);
  expect(sixtyThree.facts.spanDays).toBe(63);
  expect(sixtyThree.form).toBe('bands');
  expect(daysOf([], opts).form).toBe('page');
});

test('the page: Monday-first week rows, its cells as large as they may be, or as the height and the width leave', () => {
  const d = daysOf([rec(2026, 11, 11), rec(2026, 11, 20)], opts);
  expect(d.pitch).toBe(PAGE_PITCH);
  expect(daysOf([rec(2026, 11, 11), rec(2026, 11, 20)], { ...opts, height: 24 + 2 * 31 }).pitch).toBe(31);
  expect(d.dots.map((x) => x.key)).toEqual(Array.from({ length: 10 }, (_, i) => `2026-11-${String(11 + i).padStart(2, '0')}`));
  const wed = dot(d, '2026-11-11'), mon = dot(d, '2026-11-16'), next = dot(d, '2026-11-12');
  expect(wed).toMatchObject({ row: 0, col: 2 });
  expect(mon).toMatchObject({ row: 1, col: 0 });
  expect(next.x - wed.x).toBeCloseTo(PAGE_PITCH);
  expect(mon.y - wed.y).toBeCloseTo(PAGE_PITCH);
  expect(d.labels.filter((l) => l.kind === 'weekday').map((l) => l.text).join('')).toBe('MTWTFSS');
  expect(d.labels.find((l) => l.kind === 'weekday')!.token).toBe('dow:mon');
  expect([d.width, d.height]).toEqual([36 + 7 * PAGE_PITCH, 24 + 2 * PAGE_PITCH]);
  expect(d.dots.every((x) => x.token === `on:${x.key}`)).toBe(true);
});

test('a narrow page shrinks its pitch', () => {
  expect(daysOf([rec(2026, 11, 11)], { zone: 'UTC', width: 200 }).pitch).toBeCloseTo((200 - 36) / 7);
});

test('bands start at the first month that has something and end with the last, whole months to a row', () => {
  const d = daysOf([rec(2025, 11, 9), rec(2026, 11, 28)], { zone: 'UTC', width: 900, height: 600 });
  expect(d.form).toBe('bands');
  expect([d.dots[0]!.key, d.dots.at(-1)!.key]).toEqual(['2025-11-01', '2026-11-30']);
  expect(d.dots.filter((x) => x.inSpan)).toHaveLength(d.facts.spanDays);
  const months = d.labels.filter((l) => l.kind === 'month');
  expect(months.map((l) => l.token)).toEqual(['on:2025-11', 'on:2025-12', ...Array.from({ length: 11 }, (_, i) => `on:2026-${String(i + 1).padStart(2, '0')}`)]);
  // A year is named once, where it begins on the calendar, on its month's line.
  const years = d.labels.filter((l) => l.kind === 'year');
  expect(years.map((l) => [l.text, l.token])).toEqual([['2025', 'on:2025'], ['2026', 'on:2026']]);
  expect(years.map((l) => l.y)).toEqual([months[0]!.y, months[2]!.y]);
  expect(d.bands.map((b) => [isoOf(b.from), isoOf(b.to)])).toEqual([['2025-11-01', '2026-05-31'], ['2026-06-01', '2026-11-30']]);
  expect(daysOf([rec(2026, 11, 9)], { ...opts, form: 'bands' }).form).toBe('bands');
});

test('bands have a cell a day, in the room they are given, as large as any other number of rows would make it', () => {
  for (const [first, last] of [['2026-01-31', '2026-04-04'], ['2025-11-09', '2026-11-28'], ['2023-02-01', '2026-11-28'], ['2026-06-15', '2026-09-01']] as const) {
    const noon = (key: string): DayRecord => ({ start: Date.parse(`${key}T12:00:00Z`) / 1000, weight: 1, lab: 'a' });
    for (const [width, height] of [[330, 700], [640, 700], [902, 600], [1400, 600], [610, 160]] as const) {
      const d = daysOf([noon(first), noon(last)], { zone: 'UTC', width, height }), at = [first, last, width];
      expect([...at, d.width <= width + 1e-6, d.height <= height + 1e-6]).toEqual([...at, true, true]);
      expect(new Set(d.dots.map((x) => `${x.x.toFixed(3)},${x.y.toFixed(3)}`)).size).toBe(d.dots.length);
      expect(d.dots.every((x) => x.x - d.pitch / 2 >= 0 && x.x + d.pitch / 2 <= d.width + 1e-6 && x.row === weekday(x.day))).toBe(true);
      // One row of all of it is the plainest other way to lay it.
      const weeks = Math.floor((d.dots.at(-1)!.day - (d.dots[0]!.day - weekday(d.dots[0]!.day))) / 7) + 1;
      expect(d.pitch).toBeGreaterThanOrEqual(Math.min(PAGE_PITCH, (width - BAND_GUTTER) / weeks, (height - 28) / 7) - 1e-6);
    }
  }
});

test('ISO weeks at a year edge', () => {
  expect(isoOf(dayNumber(2026, 11, 31))).toBe('2026-12-31');
  const monday = dayNumber(2026, 11, 28);
  expect(weekday(monday)).toBe(0);
  expect(isoWeek(monday)).toEqual({ year: 2026, week: 53 });
  expect(isoWeek(dayNumber(2027, 0, 4))).toEqual({ year: 2027, week: 1 });
  expect(isoWeek(dayNumber(2026, 10, 16))).toEqual({ year: 2026, week: 47 });
  const d = daysOf([rec(2026, 12, 30), rec(2027, 1, 5)], opts);
  expect(d.form).toBe('page');
  expect(d.labels.filter((l) => l.kind === 'week').map((l) => [l.text, l.token])).toEqual([
    ['W53', 'on:2026-W53'], ['W01', 'on:2027-W01'],
  ]);
  expect(dot(d, '2026-12-31').row).toBe(dot(d, '2027-01-01').row);
});

test('month labels on the page name the month where it begins', () => {
  const d = daysOf([rec(2026, 10, 28), rec(2026, 11, 5)], opts);
  const m = d.labels.filter((l) => l.kind === 'month');
  expect(m).toHaveLength(1);
  expect(m[0]).toMatchObject({ text: 'Nov', token: 'on:2026-11' });
  expect(m[0]!.y).toBe(dot(d, '2026-11-01').y);
});

test('range tokens are ordered', () => {
  expect(rangeToken('2026-11-10', '2026-11-17')).toBe('on:2026-11-10..2026-11-17');
  expect(rangeToken('2026-11-17', '2026-11-10')).toBe('on:2026-11-10..2026-11-17');
  expect(rangeToken('2026-11-10', '2026-11-10')).toBe('on:2026-11-10');
  expect(rangeToken('2026-12-01', '2027-01-01')).toBe('on:2026-12-01..2027-01-01');
});

test('a dot is the lab only when one lab holds two thirds', () => {
  const d = daysOf([
    rec(2026, 11, 1, 2, 'a'), rec(2026, 11, 1, 1, 'b'),
    rec(2026, 11, 2, 1, 'a'), rec(2026, 11, 2, 1, 'b'),
    rec(2026, 11, 3, 5, 'b'),
    rec(2026, 11, 4, 3, 'a'), rec(2026, 11, 4, 2, 'b'),
  ], { ...opts, ore: (lab) => `ore.${lab}` });
  expect(dot(d, '2026-11-01').ore).toBe('ore.a');
  expect(dot(d, '2026-11-02').ore).toBeNull();
  expect(dot(d, '2026-11-03').ore).toBe('ore.b');
  expect(dot(d, '2026-11-04').ore).toBeNull();
  expect(daysOf([rec(2026, 11, 1)], opts).dots[0]!.ore).toBe('a');
});

test('area is weight, an empty day is a seed', () => {
  const d = daysOf([rec(2026, 11, 1, 4), rec(2026, 11, 3, 1), rec(2026, 11, 5, 0)], opts);
  expect(dot(d, '2026-11-01').r).toBeCloseTo(d.rMax);
  expect(dot(d, '2026-11-03').r).toBeCloseTo(d.rMax / 2);
  expect(dot(d, '2026-11-02').r).toBe(SEED);
  expect(dot(d, '2026-11-02')).toMatchObject({ count: 0, weight: 0 });
  expect(dot(d, '2026-11-05')).toMatchObject({ r: SEED, count: 1 });
});

test('priced: only a day of nothing but unpriced records is hollow', () => {
  const d = daysOf([
    { ...rec(2026, 11, 1, 0), priced: false },
    { ...rec(2026, 11, 2, 1), priced: false }, { ...rec(2026, 11, 2, 1), priced: true },
    rec(2026, 11, 3, 1),
  ], opts);
  expect(dot(d, '2026-11-01').priced).toBe(false);
  expect(dot(d, '2026-11-02').priced).toBe(true);
  expect(dot(d, '2026-11-03').priced).toBe(true);
});

test('local days follow the zone', () => {
  const late = [{ start: at(2026, 11, 1, 23), weight: 1, lab: 'a' }];
  expect(daysOf(late, opts).dots[0]!.key).toBe('2026-11-01');
  expect(daysOf(late, { ...opts, zone: 'Africa/Maputo' }).dots[0]!.key).toBe('2026-11-02');
});

test('hitDays finds the cell under the point', () => {
  const d = daysOf([rec(2026, 11, 11), rec(2026, 11, 20)], opts);
  const w = dot(d, '2026-11-11');
  expect(hitDays(d, w.x + 10, w.y - 10)).toBe('2026-11-11');
  expect(hitDays(d, w.x + 30, w.y)).toBe('2026-11-12');
  expect(hitDays(d, 2, 2)).toBeNull();
  expect(hitDays(d, 900, 900)).toBeNull();
});

test('summary facts: active days, longest run, heaviest', () => {
  const d = daysOf([
    rec(2026, 11, 10, 1), rec(2026, 11, 11, 2), rec(2026, 11, 12, 9),
    rec(2026, 11, 14, 1), rec(2026, 11, 16, 3),
  ], opts);
  expect(d.facts).toEqual({ activeDays: 5, spanDays: 7, longestRun: 3, heaviest: { key: '2026-11-12', weight: 9, label: '12 Nov' } });
  expect(d.sentence).toBe('Active 5 of 7 days; longest run 3; heaviest 12 Nov');
  expect(daysOf([], opts).sentence).toBe('No days to read.');
});

test('rangeFacts', () => {
  const d = daysOf([rec(2026, 11, 10, 1), rec(2026, 11, 11, 2), rec(2026, 11, 11, 2), rec(2026, 11, 16, 3)], opts);
  expect(rangeFacts(d.dots, '2026-11-11', '2026-11-10')).toEqual({ from: '2026-11-10', to: '2026-11-11', days: 2, weight: 5, count: 3 });
  expect(rangeFacts(d.dots, '2026-11-10', '2026-11-16')).toMatchObject({ days: 7, weight: 8, count: 4 });
});

test('mixDays moves radii only', () => {
  const a = daysOf([rec(2026, 11, 1, 4), rec(2026, 11, 3, 1)], opts);
  const b = daysOf([rec(2026, 11, 1, 1), rec(2026, 11, 3, 4)], opts);
  expect(mixDays(a, a, 0.4)).toEqual(a);
  expect(mixDays(a, b, 0)).toEqual(a);
  expect(mixDays(a, b, 1)).toEqual(b);
  const m = mixDays(a, b, 0.5);
  expect(dot(m, '2026-11-01').r).toBeCloseTo((dot(a, '2026-11-01').r + dot(b, '2026-11-01').r) / 2);
  expect(m.dots.map((x) => [x.x, x.y])).toEqual(b.dots.map((x) => [x.x, x.y]));
});
