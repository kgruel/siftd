import { readTwice, toLocal, toMoment } from '../zone';
import type { Clock } from './store';

const MIN = 60_000, HOUR = 60 * MIN, DAY = 24 * HOUR;
const two = (n: number) => String(n).padStart(2, '0');

/** Minor units, finest first: the brush snaps to the first that is at least MINOR_PX wide. */
export const MINORS = [15 * MIN, HOUR, 3 * HOUR, 6 * HOUR, DAY, 7 * DAY, 30 * DAY] as const;
export const MINOR_PX = 6;

export const xOf = (c: Clock, t: number) => c.x0 + ((t - c.t0) / (c.t1 - c.t0 || 1)) * (c.x1 - c.x0);
export const tOf = (c: Clock, x: number) => c.t0 + ((x - c.x0) / (c.x1 - c.x0 || 1)) * (c.t1 - c.t0);

/** The minor unit for a clock this many ms per px. */
export function minorFor(msPerPx: number): number {
  for (const m of MINORS) if (m / msPerPx >= MINOR_PX) return m;
  return MINORS[MINORS.length - 1]!;
}

const shift = (c: Clock, t: number) => toLocal(c.zone, t);
const unshift = (c: Clock, s: number) => toMoment(c.zone, s);

/** What a clock put back reads twice, where a unit does not hold both: one unit then, as a span of minutes that has one has the other. */
const twice = (c: Clock, t: number) => { const both = c.minor < DAY ? readTwice(c.zone, t) : null; return both && c.minor <= (both[1] - both[0]) / 2 ? both : null; };

/** The start of the minor unit holding real instant t, as a real instant. */
export function floorUnit(c: Clock, t: number): number {
  const s = shift(c, t), m = c.minor, both = twice(c, t);
  if (both) return both[0];
  if (m < DAY) return unshift(c, Math.floor(s / m) * m);
  const d = new Date(Math.floor(s / DAY) * DAY);
  if (m === DAY) return unshift(c, d.getTime());
  if (m === 7 * DAY) return unshift(c, d.getTime() - ((d.getUTCDay() + 6) % 7) * DAY);
  return unshift(c, Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), 1));
}

/** The start of the unit after the one starting at real instant `start`. */
export function nextUnit(c: Clock, start: number): number {
  const m = c.minor, s = shift(c, start), both = twice(c, start);
  if (both) return both[1];
  // From a whole unit: a clock put forward can begin one late.
  if (m < DAY) return unshift(c, (Math.floor(s / m) + 1) * m);
  const d = new Date(s);
  if (m <= 7 * DAY) return unshift(c, Math.floor(s / DAY) * DAY + m);
  return unshift(c, Date.UTC(d.getUTCFullYear(), d.getUTCMonth() + 1, 1));
}

/** Minor tick positions across the clock (at most `cap`; fewer when the unit is dense). */
export function ticksOf(c: Clock, cap = 400): Float32Array {
  const out: number[] = [];
  let t = floorUnit(c, c.t0);
  if (t < c.t0) t = nextUnit(c, t);
  while (t <= c.t1 && out.length < cap) { out.push(xOf(c, t)); t = nextUnit(c, t); }
  return Float32Array.from(out);
}

export interface Span { a: number; b: number; x0: number; x1: number }

/** A drag from x `from` to x `to`, snapped outwards to whole minor units: real instants [a, b) and their x. */
export function snapSpan(c: Clock, from: number, to: number): Span {
  const lo = Math.max(c.x0, Math.min(from, to)), hi = Math.min(c.x1, Math.max(from, to));
  const a = floorUnit(c, tOf(c, lo));
  let b = floorUnit(c, tOf(c, hi));
  if (b <= tOf(c, hi) || b <= a) b = nextUnit(c, b);
  if (b <= a) b = nextUnit(c, a);
  return { a, b, x0: xOf(c, a), x1: xOf(c, b) };
}

const dayOf = (s: number) => {
  const d = new Date(s);
  return `${d.getUTCFullYear()}-${two(d.getUTCMonth() + 1)}-${two(d.getUTCDate())}`;
};
const hm = (s: number) => {
  const d = new Date(s);
  return `${two(d.getUTCHours())}:${two(d.getUTCMinutes())}`;
};

/** The filter a snapped span writes: whole days when the unit is a day or longer, else minutes. */
export function spanToken(c: Clock, span: Span): string {
  // Its last minute, read in the offset that holds there: the clock may change at its end.
  const a = shift(c, span.a), last = shift(c, span.b - MIN);
  if (c.minor >= DAY) return `on:${dayOf(a)}..${dayOf(last)}`;
  return dayOf(a) === dayOf(last) ? `on:${dayOf(a)}T${hm(a)}..${hm(last)}` : `on:${dayOf(a)}T${hm(a)}..${dayOf(last)}T${hm(last)}`;
}

const MONTHS = ['JAN', 'FEB', 'MAR', 'APR', 'MAY', 'JUN', 'JUL', 'AUG', 'SEP', 'OCT', 'NOV', 'DEC'] as const;
/** The crosshair's reading of instant t on this clock, to the minute in the viewer's calendar, as stamped: `13 FEB 26 14:06`. */
export function readingOf(c: Clock, t: number): string {
  const d = new Date(shift(c, t));
  return `${d.getUTCDate()} ${MONTHS[d.getUTCMonth()]} ${String(d.getUTCFullYear()).slice(2)} ${hm(shift(c, t))}`;
}
