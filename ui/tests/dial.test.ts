import { expect, test } from 'bun:test';
import {
  cellArc, dayToken, dialOf, heatLevels, hhmm, hitDial, hourRangeToken, hourToken, rimBar, HOUR_ANGLE,
  type DialGeometry, type DialRecord,
} from '../lib/dial';

const at = (m: number, d: number, h: number, min = 0) => Date.UTC(2026, m - 1, d, h, min) / 1000;
const r = (start: number, lab = 'a', weight = 1): DialRecord => ({ start, weight, lab });

// Mon 16 Nov 2026 is a Monday. The Thursday 01:30 start belongs to Wednesday's day.
const week: DialRecord[] = [
  r(at(11, 16, 9)), r(at(11, 16, 17)),
  r(at(11, 17, 10)), r(at(11, 17, 23, 30)),
  r(at(11, 18, 8)), r(at(11, 19, 1, 30)),
  r(at(11, 19, 9)), r(at(11, 19, 18)),
  r(at(11, 20, 9, 30)), r(at(11, 20, 20)),
];
const dial = dialOf(week, 0, ['a']);

test('cells: 7 by 24, Monday first, clock hours', () => {
  expect(dial.cells).toHaveLength(168);
  expect(dial.cells[0 * 24 + 9]).toMatchObject({ day: 0, hour: 9, weight: 1 });
  expect(dial.cells[3 * 24 + 1]!.weight).toBe(1); // Thursday 01:30 is in Thursday's cell
  expect(dial.cells[4 * 24 + 9]!.weight).toBe(1);
  expect(dial.cells.reduce((n, c) => n + c.weight, 0)).toBe(10);
  expect(dial.cells[6 * 24 + 6]!.level).toBe(0);
});

test('a time zone offset moves the cell', () => {
  // Sun 15 Nov 22:30 UTC is Mon 00:30 at +02:00.
  const d = dialOf([r(at(11, 15, 22, 30))], 120);
  expect(d.cells[0]!.weight).toBe(1);
  expect(dialOf([r(at(11, 15, 22, 30))], 0).cells[6 * 24 + 22]!.weight).toBe(1);
  expect(dialOf([r(at(11, 16, 1, 0))], -120).cells[6 * 24 + 23]!.weight).toBe(1);
});

test('heat levels rank the filled cells', () => {
  expect(heatLevels([0, 1, 2, 3, 4])).toEqual([0, 1, 2, 3, 4]);
  expect(heatLevels([0, 0])).toEqual([0, 0]);
  expect(heatLevels([5])).toEqual([4]);
  expect(dial.cells.filter((c) => c.weight > 0).every((c) => c.level >= 1 && c.level <= 4)).toBe(true);
});

test('rises and sets are medians over days that run 04:00 to 04:00', () => {
  expect(dial.activeDays).toBe(5);
  expect(dial.rises).toEqual({ hour: 9, label: '09:00' });
  expect(dial.sets).toEqual({ hour: 20, label: '20:00' });
});

test('the 04:00 boundary: 03:59 belongs to the evening before, 04:00 starts a day', () => {
  const same = dialOf([r(at(11, 16, 22)), r(at(11, 17, 3, 59))], 0);
  expect(same.activeDays).toBe(1);
  expect(same.rises!.label).toBe('22:00');
  expect(same.sets!.label).toBe('03:59');
  expect(same.sets!.hour).toBeCloseTo(3 + 59 / 60);
  const two = dialOf([r(at(11, 16, 22)), r(at(11, 17, 4, 0))], 0);
  expect(two.activeDays).toBe(2);
  expect(two.rises!.label).toBe('13:00'); // median of 22:00 and 04:00 in 04:00-shifted time (18h, 0h) = 9h -> 13:00
});

test('an even count takes the middle of the two, and nothing gives null', () => {
  const d = dialOf([r(at(11, 16, 8)), r(at(11, 17, 10))], 0);
  expect(d.rises!.label).toBe('09:00');
  const none = dialOf([], 0);
  expect(none.rises).toBeNull();
  expect(none.sets).toBeNull();
  expect(none.busiest).toBeNull();
  expect(none.centre).toBeNull();
  expect(none.nightShare).toBe(0);
  expect(none.sentence).toBe('No hours to read.');
});

test('busiest hour and night share', () => {
  expect(dial.busiest).toBe(9);
  expect(dial.nightShare).toBeCloseTo(0.2); // 23:30 and 01:30
  const edge = dialOf([r(at(11, 16, 20, 59)), r(at(11, 16, 21)), r(at(11, 17, 3, 59)), r(at(11, 17, 4), 'a', 5)], 0);
  expect(edge.nightShare).toBe(0.25);
  expect(dial.facts.busiest).toBe('09:00');
  expect(dial.sentence).toBe('Work begins around 09:00 and ends around 20:00; busiest at 09:00; 20% started after 21:00 or before 04:00.');
});

test('the circular mean wraps midnight', () => {
  const d = dialOf([r(at(11, 16, 23)), r(at(11, 17, 1))], 0);
  expect(d.centre!.label).toBe('00:00');
  expect(dialOf([r(at(11, 16, 10)), r(at(11, 17, 14))], 0).centre!.label).toBe('12:00');
  expect(dialOf([r(at(11, 16, 0)), r(at(11, 16, 12))], 0).centre).toBeNull(); // opposite: no direction
});

test('the rim is a stack by lab, as fractions of the tallest hour', () => {
  const d = dialOf([r(at(11, 16, 9), 'a', 3), r(at(11, 17, 9), 'b', 1), r(at(11, 17, 17), 'b', 2)], 0, ['b', 'a']);
  const nine = d.rim[9]!;
  expect(nine.length).toBe(1);
  expect(nine.stack.map((s) => s.lab)).toEqual(['b', 'a']);
  expect(nine.stack[0]).toMatchObject({ from: 0, to: 0.25 });
  expect(nine.stack[1]!.from).toBeCloseTo(0.25);
  expect(nine.stack[1]!.to).toBeCloseTo(1);
  expect(d.rim[17]).toMatchObject({ length: 0.5, stack: [{ lab: 'b', weight: 2, from: 0, to: 0.5 }] });
  expect(d.rim[3]).toMatchObject({ length: 0, stack: [] });
  expect(d.rim).toHaveLength(24);
});

test('hhmm', () => {
  expect(hhmm(9.6667)).toBe('09:40');
  expect(hhmm(23.999)).toBe('00:00');
  expect(hhmm(0)).toBe('00:00');
});

test('geometry: midnight at the top, clockwise, 15 degrees an hour', () => {
  expect(cellArc(0, 0, 60, 10, 2)).toEqual({ a0: 0, a1: HOUR_ANGLE, r0: 60, r1: 70 });
  expect(HOUR_ANGLE).toBeCloseTo((15 * Math.PI) / 180);
  const c = cellArc(6, 23, 60, 10, 2);
  expect(c).toMatchObject({ r0: 132, r1: 142 });
  expect(c.a1).toBeCloseTo(2 * Math.PI);
  expect(rimBar(6, 150, 30)).toEqual({ a0: 6 * HOUR_ANGLE, a1: 7 * HOUR_ANGLE, r0: 150, r1: 180 });
});

const g: DialGeometry = { cx: 200, cy: 200, r0: 60, ringWidth: 10, gap: 2, rimInner: 150, rimMax: 38 };
test('hitDial', () => {
  // Due east is 06:00; r 65 is Monday's ring.
  expect(hitDial(265, 200, g)).toEqual({ kind: 'cell', day: 0, hour: 6 });
  // Just right of north at r 137: Sunday's ring, hour 0.
  const a = (7.5 * Math.PI) / 180;
  expect(hitDial(200 + Math.sin(a) * 137, 200 - Math.cos(a) * 137, g)).toEqual({ kind: 'cell', day: 6, hour: 0 });
  // Due south on the rim is 12.
  expect(hitDial(200, 360, g)).toEqual({ kind: 'rim', hour: 12 });
  // Just left of north: hour 23.
  expect(hitDial(199, 200 - 165, g)).toEqual({ kind: 'rim', hour: 23 });
  expect(hitDial(200, 200, g)).toBeNull(); // the hub
  expect(hitDial(200, 200 - 70.5, g)).toBeNull(); // the gap between rings
  expect(hitDial(500, 500, g)).toBeNull();
});

test('mesh tokens', () => {
  expect(hourToken(22)).toBe('at:22');
  expect(hourToken(9)).toBe('at:09');
  expect(hourRangeToken(21, 2)).toBe('at:21-02');
  expect(hourRangeToken(9, 17)).toBe('at:09-17');
  expect(dayToken(0)).toBe('dow:mon');
  expect(dayToken(6)).toBe('dow:sun');
});
