import { toLocal } from './zone';

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
const DAYS = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
const DAY = 86_400_000;

const local = (ms: number, zone: string) => new Date(toLocal(zone, ms));
const two = (n: number) => String(n).padStart(2, '0');

/** 1234 -> "1.2k", 36_318_336 -> "36.3M". */
export function compact(n: number): string {
  if (n < 1000) return `${Math.round(n)}`;
  for (const [unit, size] of [['B', 1e9], ['M', 1e6], ['k', 1e3]] as const) {
    if (n >= size) {
      const value = n / size;
      return `${value >= 100 ? Math.round(value) : value.toFixed(1)}${unit}`;
    }
  }
  return `${n}`;
}

/** A count as the page writes it, grouped by thousands (parts.contract `grouped`). */
export const group = (n: number): string => (n < 1000 ? `${n}` : `${n}`.replace(/\B(?=(\d{3})+$)/g, ','));

/** So many of a thing: `1 turn`, `1,204 turns`. */
export const plural = (n: number, one: string, many = `${one}s`): string => `${group(n)} ${n === 1 ? one : many}`;

export function dollars(n: number): string {
  if (n >= 1000) return `$${Math.round(n).toLocaleString('en-US')}`;
  return `$${n.toFixed(2)}`;
}

export function dayKey(ms: number, zone: string): string {
  const d = local(ms, zone);
  return `${d.getUTCFullYear()}-${two(d.getUTCMonth() + 1)}-${two(d.getUTCDate())}`;
}

export function clock(ms: number, zone: string): string {
  const d = local(ms, zone);
  return `${two(d.getUTCHours())}:${two(d.getUTCMinutes())}`;
}

/** Today "14:32", this week "Fri 14:32"; else "27 Nov" for the last one there was, and "27 Nov 2025" for any before. */
export function shortWhen(ms: number, now: number, zone: string): string {
  if (!ms) return '';
  const d = local(ms, zone), today = local(now, zone);
  if (dayKey(ms, zone) === dayKey(now, zone)) return clock(ms, zone);
  if (now - ms < 6 * DAY && ms <= now) return `${DAYS[d.getUTCDay()]} ${clock(ms, zone)}`;
  const yearDay = (t: Date) => 100 * t.getUTCMonth() + t.getUTCDate(), years = today.getUTCFullYear() - d.getUTCFullYear();
  return years === 0 || (years === 1 && yearDay(d) > yearDay(today)) ? dayMonth(d) : dated(d);
}

const dayMonth = (d: Date) => `${d.getUTCDate()} ${MONTHS[d.getUTCMonth()]}`;
const dated = (d: Date) => `${dayMonth(d)} ${d.getUTCFullYear()}`;
/** "29 Nov 2026"; '' for no moment. */
export const dateSaid = (ms: number, zone: string): string => (ms ? dated(local(ms, zone)) : '');
/** From one day to another, the year once where both have the same: "3 Nov – 29 Nov 2026"; "29 Nov 2026" for one. */
export function datesSaid(first: number, last: number, zone: string): string {
  if (!first) return '';
  const a = local(first, zone), b = local(last, zone);
  return dated(a) === dated(b) ? dated(a) : `${a.getUTCFullYear() === b.getUTCFullYear() ? dayMonth(a) : dated(a)} – ${dated(b)}`;
}

/** "Fri 27 Nov 2026, 23:48" for a transcript's header. */
export function longWhen(ms: number, zone: string): string {
  if (!ms) return '';
  const d = local(ms, zone);
  return `${DAYS[d.getUTCDay()]} ${dated(d)}, ${clock(ms, zone)}`;
}
