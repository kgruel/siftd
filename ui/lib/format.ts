// Formatting without the clock: every instant is an argument, and a date is
// shifted by the viewer's offset and read as UTC, so tests are deterministic.
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
const DAYS = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
const DAY = 86_400_000;

const local = (ms: number, offsetMinutes: number) => new Date(ms + offsetMinutes * 60_000);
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

/** A count as the page writes it: whole to 9,999, grouped by thousands above (parts.contract `grouped`). */
export const group = (n: number): string => (n < 10000 ? `${n}` : n.toLocaleString('en-US'));

export function dollars(n: number): string {
  if (n >= 1000) return `$${Math.round(n).toLocaleString('en-US')}`;
  return `$${n.toFixed(2)}`;
}

export function dayKey(ms: number, offsetMinutes: number): string {
  const d = local(ms, offsetMinutes);
  return `${d.getUTCFullYear()}-${two(d.getUTCMonth() + 1)}-${two(d.getUTCDate())}`;
}

export function clock(ms: number, offsetMinutes: number): string {
  const d = local(ms, offsetMinutes);
  return `${two(d.getUTCHours())}:${two(d.getUTCMinutes())}`;
}

/** Today "14:32", this week "Fri 14:32", this year "27 Nov", older "27 Nov 25". */
export function shortWhen(ms: number, now: number, offsetMinutes: number): string {
  if (!ms) return '';
  const d = local(ms, offsetMinutes), today = local(now, offsetMinutes);
  if (dayKey(ms, offsetMinutes) === dayKey(now, offsetMinutes)) return clock(ms, offsetMinutes);
  if (now - ms < 6 * DAY && ms <= now) return `${DAYS[d.getUTCDay()]} ${clock(ms, offsetMinutes)}`;
  const date = `${d.getUTCDate()} ${MONTHS[d.getUTCMonth()]}`;
  return d.getUTCFullYear() === today.getUTCFullYear() ? date : `${date} ${two(d.getUTCFullYear() % 100)}`;
}

/** "Fri 27 Nov 2026, 23:48" for a transcript's header. */
export function longWhen(ms: number, offsetMinutes: number): string {
  if (!ms) return '';
  const d = local(ms, offsetMinutes);
  return `${DAYS[d.getUTCDay()]} ${d.getUTCDate()} ${MONTHS[d.getUTCMonth()]} ${d.getUTCFullYear()}, ${clock(ms, offsetMinutes)}`;
}
