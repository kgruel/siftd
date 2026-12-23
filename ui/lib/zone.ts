// The viewer's calendar: what a wall clock in an IANA time zone reads at a moment, and which moment reads so. A zone
// that changes its clock has no one offset for a year, so nothing here or elsewhere takes "the offset": every moment
// is read in the one that held at it. *Local* milliseconds are a wall clock's reading written as if it were UTC, so
// that a day is `floor(local / DAY)`.

const DAY = 86_400_000;
/** A stretch of time (about six days) that holds one change of the clock at most. */
const CELL = 2 ** 29;

/** One stretch of a zone: the offset (ms) before `edge`, and from it on. With no change in it they are the same. */
interface Cell { edge: number; before: number; after: number }
interface Rules { asks: Intl.DateTimeFormat; cells: Map<number, Cell>; at: number; cell: Cell }

const zones = new Map<string, Rules>();
let last = { zone: '', rules: null as Rules | null };

function rulesOf(zone: string): Rules {
  if (last.rules !== null && last.zone === zone) return last.rules;
  let rules = zones.get(zone);
  if (!rules) {
    // '' is a host that does not say: the browser's own.
    const asks = new Intl.DateTimeFormat('en-US', { timeZone: zone || undefined, calendar: 'gregory', numberingSystem: 'latn', hourCycle: 'h23', era: 'short', year: 'numeric', month: 'numeric', day: 'numeric', hour: 'numeric', minute: 'numeric', second: 'numeric' });
    zones.set(zone, rules = { asks, cells: new Map(), at: NaN, cell: { edge: 0, before: 0, after: 0 } });
  }
  last = { zone, rules };
  return rules;
}

/** The offset (ms) the zone's own rules give for a moment: slow, so asked for a few of them. */
function asked({ asks }: Rules, ms: number): number {
  const whole = Math.floor(ms / 1000) * 1000, p: Record<string, string> = {};
  for (const { type, value } of asks.formatToParts(whole)) p[type] = value;
  const year = p.era === 'BC' ? 1 - Number(p.year) : Number(p.year), local = new Date(0);
  local.setUTCFullYear(year, Number(p.month) - 1, Number(p.day));
  return local.setUTCHours(Number(p.hour), Number(p.minute), Number(p.second)) - whole;
}

function cellOf(rules: Rules, n: number): Cell {
  let cell = rules.cells.get(n);
  if (cell) return cell;
  let lo = n * CELL, hi = lo + CELL;
  const before = asked(rules, lo), after = asked(rules, hi);
  // A clock changes on a whole second.
  if (before !== after) while (hi - lo > 1000) { const mid = Math.floor((lo + hi) / 2000) * 1000; if (mid <= lo) break; if (asked(rules, mid) === before) lo = mid; else hi = mid; }
  rules.cells.set(n, cell = { edge: Math.floor(hi / 1000) * 1000, before, after });
  return cell;
}

/** How far the zone's clock is ahead of UTC at a moment, in milliseconds. */
function ahead(zone: string, ms: number): number {
  const rules = rulesOf(zone), n = Math.floor(ms / CELL);
  if (rules.at !== n) { rules.cell = cellOf(rules, n); rules.at = n; }
  return ms < rules.cell.edge ? rules.cell.before : rules.cell.after;
}

/** What the wall clock reads at a moment, as local milliseconds. */
export const toLocal = (zone: string, ms: number): number => ms + ahead(zone, ms);

/** The change of the clock nearest a local time, when one is within a day or so of it; else null. */
function changeNear(zone: string, local: number): { edge: number; before: number; after: number } | null {
  let lo = local - DAY, hi = local + DAY;
  const before = ahead(zone, lo), after = ahead(zone, hi);
  if (before === after) return null;
  while (hi - lo > 1) { const mid = Math.floor((lo + hi) / 2); if (ahead(zone, mid) === before) lo = mid; else hi = mid; }
  return { edge: hi, before, after };
}

/**
 * The first moment the wall clock reads `local`. An hour that is read twice gives the first of the two; one that is
 * never read (the clock was put forward over it) gives the moment it was put forward.
 */
export function toMoment(zone: string, local: number): number {
  const change = changeNear(zone, local);
  if (change === null) return local - ahead(zone, local);
  if (local - change.before < change.edge) return local - change.before;
  return Math.max(change.edge, local - change.after);
}

/** The moments round `ms` in which the clock reads the same times twice (`[from, to)`), or null when it reads each once. */
export function readTwice(zone: string, ms: number): [number, number] | null {
  const change = changeNear(zone, toLocal(zone, ms));
  if (change === null || change.after >= change.before) return null;
  const by = change.before - change.after;
  return ms >= change.edge - by && ms < change.edge + by ? [change.edge - by, change.edge + by] : null;
}

/** The local day a moment is in, counted from 1 January 1970. */
export const dayAt = (zone: string, ms: number): number => Math.floor(toLocal(zone, ms) / DAY);
