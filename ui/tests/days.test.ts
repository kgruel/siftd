import { expect, test } from 'bun:test';
import { daysOf, hitDays, isoOf, isoWeek, dayNumber, mixDays, rangeFacts, rangeToken, weekday, SEED, type DayRecord } from '../lib/days';

const at = (y: number, m: number, d: number, h = 12) => Date.UTC(y, m - 1, d, h) / 1000;
const rec = (y: number, m: number, d: number, weight = 1, lab = 'a', h = 12): DayRecord => ({ start: at(y, m, d, h), weight, lab });
const opts = { utcOffset: 0, width: 1000 };
const dot = (days: ReturnType<typeof daysOf>, key: string) => days.dots.find((d) => d.key === key)!;

test('a span of up to 62 days is a page, longer is bands', () => {
  const sixtyTwo = daysOf([rec(2026, 10, 1), rec(2026, 12, 1)], opts); // Oct 1 .. Dec 1 is 62 days
  expect(sixtyTwo.facts.spanDays).toBe(62);
  expect(sixtyTwo.form).toBe('page');
  const sixtyThree = daysOf([rec(2026, 10, 1), rec(2026, 12, 2)], opts);
  expect(sixtyThree.facts.spanDays).toBe(63);
  expect(sixtyThree.form).toBe('bands');
  expect(daysOf([], opts).form).toBe('page');
});

test('the page: Monday-first week rows at pitch 44', () => {
  const d = daysOf([rec(2026, 11, 11), rec(2026, 11, 20)], opts); // Wed .. Fri
  expect(d.pitch).toBe(44);
  expect(d.dots.map((x) => x.key)).toEqual(Array.from({ length: 10 }, (_, i) => `2026-11-${String(11 + i).padStart(2, '0')}`));
  const wed = dot(d, '2026-11-11'), mon = dot(d, '2026-11-16'), next = dot(d, '2026-11-12');
  expect(wed).toMatchObject({ row: 0, col: 2 });
  expect(mon).toMatchObject({ row: 1, col: 0 });
  expect(next.x - wed.x).toBe(44);
  expect(mon.y - wed.y).toBe(44);
  expect(d.labels.filter((l) => l.kind === 'weekday').map((l) => l.text).join('')).toBe('MTWTFSS');
  expect(d.labels.find((l) => l.kind === 'weekday')!.token).toBe('dow:mon');
  expect(d.height).toBeGreaterThan(2 * 44);
  expect(d.dots.every((x) => x.mesh === `on:${x.key}`)).toBe(true);
});

test('a narrow page shrinks its pitch', () => {
  expect(daysOf([rec(2026, 11, 11)], { utcOffset: 0, width: 200 }).pitch).toBeCloseTo((200 - 36) / 7);
});

test('bands: one per year, pitch min(20, width/53)', () => {
  const d = daysOf([rec(2025, 12, 30), rec(2027, 1, 2)], opts);
  expect(d.form).toBe('bands');
  expect(d.bands.map((b) => b.year)).toEqual([2025, 2026, 2027]);
  expect(d.dots).toHaveLength(365 * 3);
  expect(d.pitch).toBeCloseTo(1000 / 53);
  expect(daysOf([rec(2025, 12, 30), rec(2027, 1, 2)], { utcOffset: 0, width: 2000 }).pitch).toBe(20);
  expect(d.dots.filter((x) => x.inSpan)).toHaveLength(2 + 365 + 2); // Dec 30-31, all 2026, Jan 1-2
  expect(dot(d, '2026-01-01').row).toBe(weekday(dayNumber(2026, 0, 1)));
  expect(dot(d, '2026-01-01').row).toBe(3); // a Thursday
  // Years are stacked and labelled with their token.
  const years = d.labels.filter((l) => l.kind === 'year');
  expect(years.map((l) => [l.text, l.token])).toEqual([['2025', 'on:2025'], ['2026', 'on:2026'], ['2027', 'on:2027']]);
  expect(years[1]!.y).toBeGreaterThan(years[0]!.y);
  const months = d.labels.filter((l) => l.kind === 'month' && l.token.startsWith('on:2026'));
  expect(months).toHaveLength(12);
  expect(months[10]).toMatchObject({ text: 'Nov', token: 'on:2026-11' });
  // The two years' dots never share a place.
  expect(new Set(d.dots.map((x) => `${x.x},${x.y}`)).size).toBe(d.dots.length);
  expect(d.height).toBeGreaterThan(3 * 7 * d.pitch);
});

test('ISO weeks at a year edge', () => {
  expect(isoOf(dayNumber(2026, 11, 31))).toBe('2026-12-31');
  const monday = dayNumber(2026, 11, 28);
  expect(weekday(monday)).toBe(0);
  expect(isoWeek(monday)).toEqual({ year: 2026, week: 53 }); // holds 2026-12-31 and 2027-01-01
  expect(isoWeek(dayNumber(2027, 0, 4))).toEqual({ year: 2027, week: 1 });
  expect(isoWeek(dayNumber(2026, 10, 16))).toEqual({ year: 2026, week: 47 });
  const d = daysOf([rec(2026, 12, 30), rec(2027, 1, 5)], opts);
  expect(d.form).toBe('page');
  expect(d.labels.filter((l) => l.kind === 'week').map((l) => [l.text, l.token])).toEqual([
    ['W53', 'on:2026-W53'], ['W01', 'on:2027-W01'],
  ]);
  // Both edge days sit in one row.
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
    rec(2026, 11, 1, 2, 'a'), rec(2026, 11, 1, 1, 'b'), // exactly two thirds
    rec(2026, 11, 2, 1, 'a'), rec(2026, 11, 2, 1, 'b'), // half
    rec(2026, 11, 3, 5, 'b'), // all
    rec(2026, 11, 4, 3, 'a'), rec(2026, 11, 4, 2, 'b'), // 60%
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
  expect(dot(d, '2026-11-05')).toMatchObject({ r: SEED, count: 1 }); // active but weightless: a seed, not a zero day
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

test('local days follow the offset', () => {
  const late = [{ start: at(2026, 11, 1, 23), weight: 1, lab: 'a' }];
  expect(daysOf(late, opts).dots[0]!.key).toBe('2026-11-01');
  expect(daysOf(late, { ...opts, utcOffset: 120 }).dots[0]!.key).toBe('2026-11-02');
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
    rec(2026, 11, 10, 1), rec(2026, 11, 11, 2), rec(2026, 11, 12, 9), // a run of three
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
