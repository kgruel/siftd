// Time on the atlas: the strip of days under the map, the span on it, and Play. The strip writes the filter anybody
// can type (`on:A..B`) and keeps nothing of its own. What it knows is here, with no canvas and no page: which day each
// conversation began, what a press, a drag or a key makes of the span, and where Play has come to.
//
// Days are counted as the viewer's calendar has them, from 1 January 1970 (lib/zone.ts `dayAt`). A span is `from` to
// `to`, both in it; as a stretch it is `[from, to + 1)`, so Play can stand between two days.
import { splitStack } from '../corpus';
import { COLOURS } from '../field/palette';
import { DRAFT, HELD, type Targets } from '../field/store';
import { parseFilter } from '../filter';
import { toLocal } from '../zone';
import { pointsOf, type AtlasData } from './data';
import { UNPRICED, costSteps } from './sheet';

export const DAY = 86_400_000;

export interface Days { from: number; to: number }
export const NO_DAYS: Days = { from: 0, to: -1 };
export const some = (d: Days): boolean => d.to >= d.from;

const two = (n: number) => String(n).padStart(2, '0');
const dayText = (day: number) => { const d = new Date(day * DAY); return `${d.getUTCFullYear()}-${two(d.getUTCMonth() + 1)}-${two(d.getUTCDate())}`; };

/** The whole days a token asks for, or none: another filter, one turned over, or a span of minutes is not the strip's. */
export function daysOf(token: string): Days {
  const spec = parseFilter(token);
  if (spec.kind !== 'on' || spec.negate || spec.start % DAY !== 0 || spec.end % DAY !== 0) return NO_DAYS;
  return { from: spec.start / DAY, to: spec.end / DAY - 1 };
}

/** The filter for some days, as short as it can be said: a day, a whole month, or from one to another. */
export function daysToken({ from, to }: Days): string {
  if (to < from) return '';
  if (from === to) return `on:${dayText(from)}`;
  const a = new Date(from * DAY), z = new Date((to + 1) * DAY);
  if (a.getUTCDate() === 1 && z.getUTCDate() === 1 && (z.getUTCFullYear() - a.getUTCFullYear()) * 12 + z.getUTCMonth() - a.getUTCMonth() === 1) return `on:${dayText(from).slice(0, 7)}`;
  return `on:${dayText(from)}..${dayText(to)}`;
}

/** The span that stands: which filter of the stack it is, by its place there, and the token; the last, when there are several. */
export function standingDays(stack: string): Days & { at: number; token: string } {
  const on = splitStack(stack);
  for (let k = on.length - 1; k >= 0; k--) { const d = daysOf(on[k]!); if (some(d)) return { ...d, at: k, token: on[k]! }; }
  return { ...NO_DAYS, at: -1, token: '' };
}

/** Everything the other filters keep, in the order it began, and the days the archive runs over. */
export interface Lane {
  /** The first day there is a conversation in view, and the last; filters do not move them. */
  first: number;
  last: number;
  /** When each began, in days with their fraction, ascending; its point on the map (-1: none); and its paint (draw.ts `paintOrder`). */
  at: Float64Array;
  point: Int32Array;
  key: Int32Array;
}
const NO_LANE: Lane = { first: 0, last: -1, at: new Float64Array(0), point: new Int32Array(0), key: new Int32Array(0) };
/** When each conversation of a corpus began, in the viewer's days (NaN: nobody knows), and all of them in that order. */
interface Calendar { zone: string; local: Float64Array; order: Int32Array }
const calendars = new WeakMap<Float64Array, Calendar>();
function calendarOf(at: Float64Array, zone: string): Calendar {
  const had = calendars.get(at);
  if (had && had.zone === zone) return had;
  const local = Float64Array.from(at, (ms) => (ms === 0 ? NaN : toLocal(zone, ms) / DAY));
  const order = Int32Array.from(local.keys()).filter((i) => local[i] === local[i]).sort((p, q) => local[p]! - local[q]! || p - q);
  const calendar = { zone, local, order };
  calendars.set(at, calendar);
  return calendar;
}

const lanes = new WeakMap<Targets, { index: AtlasData['index']; zone: string; time: number; lane: Lane }>();

/** `time` is where the span stands in the answer's stack (-1: it does not): what that filter alone holds back is on the strip. */
export function laneOf(a: AtlasData, t: Targets | undefined, zone: string, time: number): Lane {
  if (!t || t.n === 0) return NO_LANE;
  const had = lanes.get(t);
  if (had && had.index === a.index && had.zone === zone && had.time === time) return had.lane;
  const points = pointsOf(a, t.ids), step = costSteps(t.cost), { local, order } = calendarOf(t.at, zone), on: number[] = [];
  let lo = -1, hi = -1;
  for (const i of order) {
    const held = (t.f[i]! & HELD) !== 0;
    if (held && t.bay[i]! < 0) continue;  // Set aside: held, and by no filter.
    if (lo < 0) lo = i;
    hi = i;
    if (!held || t.f[i]! & DRAFT || (time >= 0 && t.bay[i] === time && t.route[i] === -1)) on.push(i);
  }
  if (lo < 0) return NO_LANE;
  const lane: Lane = {
    first: Math.floor(local[lo]!), last: Math.floor(local[hi]!),
    at: Float64Array.from(on, (i) => local[i]!), point: Int32Array.from(on, (i) => points[i]!),
    key: Int32Array.from(on, (i) => (5 + (step[i] === UNPRICED ? 4 : step[i]!)) * COLOURS + t.c[i]!),
  };
  lanes.set(t, { index: a.index, zone, time, lane });
  return lane;
}

/** How many of a lane began before a moment (days). */
export function before(lane: Lane, day: number): number {
  let lo = 0, hi = lane.at.length;
  while (lo < hi) { const mid = (lo + hi) >> 1; if (lane.at[mid]! < day) lo = mid + 1; else hi = mid; }
  return lo;
}
export const countIn = (lane: Lane, d: Days): number => (some(d) ? before(lane, d.to + 1) - before(lane, d.from) : 0);


/** The strip's margins, px: its first day begins here, and its last ends as far from its other edge. */
export const EDGE = 10;
/** How near an end of the span the pointer takes hold of that end. */
export const GRIP = 6;

/** Where a moment stands on a strip `w` px wide, and the day under a place on it (held to the days there are). */
export const xOfDay = (lane: Lane, w: number, day: number): number => EDGE + ((day - lane.first) / Math.max(1, lane.last + 1 - lane.first)) * Math.max(1, w - 2 * EDGE);
export const dayAtX = (lane: Lane, w: number, x: number): number =>
  Math.min(lane.last, Math.max(lane.first, lane.first + Math.floor(((x - EDGE) / Math.max(1, w - 2 * EDGE)) * (lane.last + 1 - lane.first))));

export type Grip = 'new' | 'slide' | 'from' | 'to';
/** What a press at `x` takes hold of: an end of the span, the span, or nothing yet, which draws a new one. */
export function gripAt(lane: Lane, w: number, span: Days, x: number): Grip {
  if (!some(span)) return 'new';
  const a = xOfDay(lane, w, span.from), z = xOfDay(lane, w, span.to + 1), inside = Math.min(GRIP, (z - a) / 4);
  if (x >= a - GRIP && x <= a + inside) return 'from';
  if (x >= z - inside && x <= z + GRIP) return 'to';
  return x > a && x < z ? 'slide' : 'new';
}

/** A span moved by some days, whole, as far as there are days. */
export function slid(lane: Lane, span: Days, by: number): Days {
  const long = Math.min(span.to - span.from, lane.last - lane.first), from = Math.min(lane.last - long, Math.max(lane.first, span.from + by));
  return { from, to: from + long };
}

/** What a drag from `x0` to `x` makes of the span it took hold of. */
export function dragged(lane: Lane, w: number, grip: Grip, span: Days, x0: number, x: number): Days {
  const a = dayAtX(lane, w, x0), b = dayAtX(lane, w, x);
  switch (grip) {
    case 'slide': return slid(lane, span, b - a);
    case 'from': return { from: Math.min(b, span.to), to: Math.max(b, span.to) };
    // An end is dragged by its far side: the day before the place, until it passes the other end.
    case 'to': { const end = dayAtX(lane, w, x - (xOfDay(lane, w, lane.first + 1) - EDGE) / 2); return { from: Math.min(end, span.from), to: Math.max(end, span.from) }; }
    case 'new': return { from: Math.min(a, b), to: Math.max(a, b) };
  }
}

/** What a press that drags nothing asks for: the span, with its middle there; with none, the month that is there. */
export function pressed(lane: Lane, w: number, span: Days, x: number): Days {
  const day = dayAtX(lane, w, x);
  if (some(span)) return slid(lane, span, day - Math.floor((span.from + span.to) / 2));
  const d = new Date(day * DAY), y = d.getUTCFullYear(), m = d.getUTCMonth();
  return { from: Date.UTC(y, m, 1) / DAY, to: Date.UTC(y, m + 1, 1) / DAY - 1 };
}

/** What a key makes of the span: a day or a month on, or to the ends. With none it begins as the last 30 days. */
export function keyed(lane: Lane, span: Days, key: string): Days {
  if (!some(span)) return { from: Math.max(lane.first, lane.last - 29), to: lane.last };
  switch (key) {
    case 'ArrowLeft': case 'ArrowDown': return slid(lane, span, -1);
    case 'ArrowRight': case 'ArrowUp': return slid(lane, span, 1);
    case 'PageDown': return slid(lane, span, -30);
    case 'PageUp': return slid(lane, span, 30);
    case 'Home': return slid(lane, span, lane.first - span.from);
    case 'End': return slid(lane, span, lane.last - span.to);
    default: return span;
  }
}


/** Play goes over all the days there are in this long; a span that starts later has less of the way to go. */
export const PLAY_MS = 16_000;
/** With reduced motion it goes a step at a time. */
export const PLAY_STEP_MS = 700;

/** Where Play stands: the stretch shown, `[from, end)` in days with their fraction, and whether it has arrived. */
export interface Head { from: number; end: number; done: boolean }
const run = { n: 0, t0: 0, head: { from: 0, end: 0, done: true } as Head };

/**
 * Play number `n` at a frame's time (ms); it begins at the first frame that asks. A span goes along to the last day; one
 * that `grows` keeps its start and only its end goes, so that the archive fills. Both canvases ask with the frame's own
 * time, so they agree; the page reads where it stood last (`headNow`).
 */
export function headAt(lane: Lane, n: number, span: Days, time: number, grows: boolean, still: boolean): Head {
  if (run.n !== n) { run.n = n; run.t0 = time; }
  const end = lane.last + 1;
  let gone = Math.max(0, time - run.t0);
  if (still) gone = Math.floor(gone / PLAY_STEP_MS) * PLAY_STEP_MS;
  const by = (gone / PLAY_MS) * (end - lane.first), z0 = span.to + 1, z = Math.min(end, z0 + by);
  return run.head = { from: grows ? span.from : span.from + (z - z0), end: z, done: z >= end };
}
/**
 * What Play sets out from. With no span, or with all the days in one, it fills from nothing; a span that has come to the
 * last day goes back to the first and along again; any other goes on from where it is. One that begins at the first day
 * is still filling.
 */
export function playFrom(lane: Pick<Lane, 'first' | 'last'>, span: Days): Days & { grows: boolean } {
  if (!some(span) || (span.from <= lane.first && span.to >= lane.last)) return { from: lane.first, to: lane.first - 1, grows: true };
  if (span.to >= lane.last) return { from: lane.first, to: lane.first + span.to - span.from, grows: false };
  return { from: Math.max(lane.first, span.from), to: span.to, grows: span.from <= lane.first };
}
export const headNow = (n: number): Head | null => (run.n === n && n > 0 ? run.head : null);
/** The whole days a stretch covers, to write as a filter. */
export const daysIn = (h: Head): Days => ({ from: Math.floor(h.from + 1e-6), to: Math.max(Math.floor(h.from + 1e-6), Math.ceil(h.end - 1e-6) - 1) });


/** The strip's bars: how many began in each day, week or month, whichever is the first to be wide enough to see. */
export interface Bars { unit: 'day' | 'week' | 'month'; x0: Float32Array; x1: Float32Array; n: Int32Array; most: number }
const BAR = 5;
const monthStart = (day: number, on = 0): number => { const d = new Date(day * DAY); return Date.UTC(d.getUTCFullYear(), d.getUTCMonth() + on, 1) / DAY; };
const barred = new WeakMap<Lane, { w: number; bars: Bars }>();
export function barsOf(lane: Lane, w: number): Bars {
  const had = barred.get(lane);
  if (had && had.w === w) return had.bars;
  const px = (w - 2 * EDGE) / Math.max(1, lane.last + 1 - lane.first), unit = px >= BAR ? 'day' : 7 * px >= BAR ? 'week' : 'month';
  // 1 January 1970 was a Thursday; a week begins on a Monday, as `on:2026-W47` has it.
  const start = (day: number) => (unit === 'day' ? day : unit === 'week' ? Math.floor((day + 3) / 7) * 7 - 3 : monthStart(day));
  const next = (day: number) => (unit === 'day' ? day + 1 : unit === 'week' ? day + 7 : monthStart(day, 1));
  const x0: number[] = [], x1: number[] = [], n: number[] = [];
  for (let day = start(lane.first); day <= lane.last; day = next(day)) {
    x0.push(xOfDay(lane, w, Math.max(lane.first, day)));
    x1.push(xOfDay(lane, w, Math.min(lane.last + 1, next(day))));
    n.push(before(lane, next(day)) - before(lane, day));
  }
  const bars: Bars = { unit, x0: Float32Array.from(x0), x1: Float32Array.from(x1), n: Int32Array.from(n), most: Math.max(1, ...n) };
  barred.set(lane, { w, bars });
  return bars;
}

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'] as const;
/** The strip's months: where each begins, and its name where there is room for it (`wide(text)` px). The first says its year, and each January. */
export function monthsOf(lane: Lane, w: number, wide: (text: string) => number): { x: number; name: string }[] {
  const out: { x: number; name: string }[] = [];
  let free = -Infinity;
  for (let day = monthStart(lane.first); day <= lane.last; day = monthStart(day, 1)) {
    const d = new Date(day * DAY), x = xOfDay(lane, w, Math.max(lane.first, day));
    const name = MONTHS[d.getUTCMonth()]! + (out.length === 0 || d.getUTCMonth() === 0 ? ` '${String(d.getUTCFullYear()).slice(2)}` : ''), long = wide(name);
    const fits = x >= free && x + 4 + long <= w;
    out.push({ x, name: fits ? name : '' });
    if (fits) free = x + 4 + long + 6;
  }
  return out;
}
