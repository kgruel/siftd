import { expect, test } from 'bun:test';
import { daysOf, hitDays, NUMERAL, NUMERAL_CLEAR, type DayRecord, type Days, type Dot } from '../lib/days';

// Plate III on a page: a day's numeral has its cell's top left, and no dot (the heaviest
// included) reaches its own numeral, a neighbour's, or a neighbour's dot.
const at = (m: number, d: number) => Date.UTC(2026, m - 1, d, 12) / 1000;
// A 21-day span like the archive's (7 to 28 Nov), one day far heavier than the rest.
const records: DayRecord[] = [];
for (let d = 7; d <= 28; d++) {
  if (d === 19) continue; // an empty day: a seed
  const weight = d === 11 ? 400 : d === 27 ? 260 : d === 8 ? 1 : 10 + ((d * 37) % 90);
  records.push({ start: at(11, d), weight, lab: d % 3 === 0 ? 'openai' : 'anthropic' });
}

/** The numeral's ink box for a dot's cell: two digits, cap height 7 px at 8.5 px. */
function numeral(days: Days, d: Dot) {
  const left = d.x - days.pitch / 2 - days.nudge + NUMERAL.x;
  const base = d.y - days.pitch / 2 - days.nudge + NUMERAL.baseline;
  return { x0: left, x1: left + (d.dom >= 10 ? NUMERAL.width : NUMERAL.width / 2), y0: base - 7, y1: base };
}
const toBox = (x: number, y: number, b: { x0: number; x1: number; y0: number; y1: number }) =>
  Math.hypot(Math.max(b.x0 - x, 0, x - b.x1), Math.max(b.y0 - y, 0, y - b.y1));

for (const width of [344, 300]) {
  test(`a ${width} px page: the widest dot clears every numeral and every other dot`, () => {
    const days = daysOf(records, { utcOffset: 0, width });
    expect(days.form).toBe('page');
    const dots = days.dots.filter((d) => d.inSpan);
    expect(dots).toHaveLength(22);
    const heaviest = dots.reduce((a, b) => (b.weight > a.weight ? b : a));
    expect(heaviest.key).toBe('2026-11-11');
    expect(heaviest.r).toBeCloseTo(days.rMax);
    // Still heavy: the widest dot spans most of its cell.
    expect(2 * days.rMax).toBeGreaterThan(days.pitch * 0.7);
    for (const d of dots) {
      // Every dot, as wide as the page allows, against every numeral on the page.
      for (const o of dots) expect(toBox(d.x, d.y, numeral(days, o)) - days.rMax).toBeGreaterThanOrEqual(NUMERAL_CLEAR - 0.01);
      for (const o of dots) {
        if (o === d) continue;
        expect(Math.hypot(d.x - o.x, d.y - o.y) - d.r - o.r).toBeGreaterThan(2);
      }
    }
  });
}

test('the page: a light day is still seen, an empty one is a seed', () => {
  const days = daysOf(records, { utcOffset: 0, width: 344 });
  const light = days.dots.find((d) => d.key === '2026-11-08')!;
  expect(light.r).toBeGreaterThanOrEqual(2);
  expect(days.dots.find((d) => d.key === '2026-11-19')).toMatchObject({ count: 0, r: 1.5 });
});

test('the page: weekday and week names sit on their dots, and a numeral points at its own day', () => {
  const days = daysOf(records, { utcOffset: 0, width: 344 });
  const dots = days.dots.filter((d) => d.inSpan);
  for (const l of days.labels.filter((x) => x.kind === 'weekday')) {
    const col = dots.find((d) => d.col === days.labels.filter((x) => x.kind === 'weekday').indexOf(l))!;
    expect(l.x).toBeCloseTo(col.x);
  }
  for (const [i, l] of days.labels.filter((x) => x.kind === 'week').entries()) {
    expect(l.y).toBeCloseTo(dots.find((d) => d.row === i)!.y);
  }
  for (const d of dots) {
    const b = numeral(days, d);
    expect(hitDays(days, (b.x0 + b.x1) / 2, (b.y0 + b.y1) / 2)).toBe(d.key);
    expect(hitDays(days, d.x, d.y)).toBe(d.key);
  }
});

test('bands keep their dots centred', () => {
  const days = daysOf([{ start: at(1, 2), weight: 1, lab: 'a' }, { start: at(12, 30), weight: 2, lab: 'a' }], { utcOffset: 0, width: 1000 });
  expect(days.form).toBe('bands');
  expect(days.nudge).toBe(0);
  expect(days.rMax).toBeCloseTo(days.pitch * 0.45);
  expect(days.dots.find((d) => d.key === '2026-01-02')!.x).toBeCloseTo(1000 / 53 / 2);
});
