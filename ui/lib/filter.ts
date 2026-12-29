import { NO_PROJECT } from './columns';
import { folderOf } from './folders';
import { dayKey } from './format';
import { readAtlasToken, type AtlasToken } from './atlas/filter';
import { toLocal } from './zone';
import { HARNESS_MARKS, VENDOR_MARKS, vendorMark } from './marks';

const HOUR = 3_600_000;
const DAY = 24 * HOUR;
const SPAN: Record<string, number> = { h: HOUR, d: DAY, w: 7 * DAY, m: 30 * DAY };
const SPAN_NAME: Record<string, string> = { h: 'hour', d: 'day', w: 'week', m: 'month' };
const SCALE: Record<string, number> = { '': 1, k: 1e3, m: 1e6, b: 1e9 };
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];


export type Period = 'day' | 'week' | 'month' | 'quarter' | 'year';
/** Finest first. */
export const PERIODS: readonly Period[] = ['day', 'week', 'month', 'quarter', 'year'];

export interface Span {
  unit: Period;
  /** `2026-11-20`, `2026-W47`, `2026-11`, `2026-Q4`, `2026`: what follows `on:`. */
  key: string;
  /** Local milliseconds (lib/zone.ts): the first instant in it, and the first after it. */
  start: number;
  end: number;
  /** `20 Nov 2026`, `week 47, 2026`, `Nov 2026`, `Q4 2026`, `2026`. */
  name: string;
}

const two = (n: number) => String(n).padStart(2, '0');
const weekday = (utc: number) => (new Date(utc).getUTCDay() + 6) % 7;

function isoWeek(year: number, month: number, day: number): { year: number; week: number } {
  const t = Date.UTC(year, month, day);
  const thursday = t + (3 - weekday(t)) * DAY;
  const y = new Date(thursday).getUTCFullYear();
  return { year: y, week: Math.floor((thursday - Date.UTC(y, 0, 1)) / DAY / 7) + 1 };
}

const isoWeekStart = (year: number, week: number) => {
  const jan4 = Date.UTC(year, 0, 4);
  return jan4 - weekday(jan4) * DAY + (week - 1) * 7 * DAY;
};

const weeksIn = (year: number) => isoWeek(year, 11, 28).week;

function daySpan(y: number, m: number, d: number): Span {
  const start = Date.UTC(y, m, d);
  return { unit: 'day', key: `${y}-${two(m + 1)}-${two(d)}`, start, end: start + DAY, name: `${d} ${MONTHS[m]} ${y}` };
}
function weekSpan(y: number, w: number): Span {
  const start = isoWeekStart(y, w);
  return { unit: 'week', key: `${y}-W${two(w)}`, start, end: start + 7 * DAY, name: `week ${w}, ${y}` };
}
function monthSpan(y: number, m: number): Span {
  return { unit: 'month', key: `${y}-${two(m + 1)}`, start: Date.UTC(y, m, 1), end: Date.UTC(y, m + 1, 1), name: `${MONTHS[m]} ${y}` };
}
function quarterSpan(y: number, q: number): Span {
  return { unit: 'quarter', key: `${y}-Q${q + 1}`, start: Date.UTC(y, 3 * q, 1), end: Date.UTC(y, 3 * q + 3, 1), name: `Q${q + 1} ${y}` };
}
function yearSpan(y: number): Span {
  return { unit: 'year', key: `${y}`, start: Date.UTC(y, 0, 1), end: Date.UTC(y + 1, 0, 1), name: `${y}` };
}

/** The span of `unit` that holds a moment, in the viewer's calendar. */
export const spanAt = (unit: Period, ms: number, zone: string): Span => spanOn(unit, toLocal(zone, ms));
/** The span of `unit` that holds a local time. */
export function spanOn(unit: Period, local: number): Span {
  const d = new Date(local);
  const y = d.getUTCFullYear(), m = d.getUTCMonth(), day = d.getUTCDate();
  switch (unit) {
    case 'day': return daySpan(y, m, day);
    case 'week': { const w = isoWeek(y, m, day); return weekSpan(w.year, w.week); }
    case 'month': return monthSpan(y, m);
    case 'quarter': return quarterSpan(y, Math.floor(m / 3));
    case 'year': return yearSpan(y);
  }
}

export const weekKey = (ms: number, zone: string) => spanAt('week', ms, zone).key;
export const monthKey = (ms: number, zone: string) => spanAt('month', ms, zone).key;
export const quarterKey = (ms: number, zone: string) => spanAt('quarter', ms, zone).key;
export const yearKey = (ms: number, zone: string) => spanAt('year', ms, zone).key;
/** `periodKey('day', …)` is format.ts's `dayKey`. */
export const periodKey = (unit: Period, ms: number, zone: string) =>
  unit === 'day' ? dayKey(ms, zone) : spanAt(unit, ms, zone).key;

/** A written span, or null. `bare` admits only the three forms that cannot be anything else. */
export function parseSpan(text: string, bare = false): Span | null {
  let m: RegExpMatchArray | null;
  if ((m = text.match(/^(\d{4})-(\d{2})-(\d{2})$/)) || (!bare && (m = text.match(/^(\d{4})-(\d{1,2})-(\d{1,2})$/)))) {
    const y = Number(m[1]), mo = Number(m[2]) - 1, d = Number(m[3]);
    if (mo < 0 || mo > 11 || d < 1 || d > new Date(Date.UTC(y, mo + 1, 0)).getUTCDate()) return null;
    return daySpan(y, mo, d);
  }
  if ((m = text.match(bare ? /^(\d{4})-W(\d{2})$/i : /^(\d{4})-W(\d{1,2})$/i))) {
    const y = Number(m[1]), w = Number(m[2]);
    return w >= 1 && w <= weeksIn(y) ? weekSpan(y, w) : null;
  }
  if ((m = text.match(bare ? /^(\d{4})-(\d{2})$/ : /^(\d{4})-(\d{1,2})$/))) {
    const y = Number(m[1]), mo = Number(m[2]) - 1;
    return mo >= 0 && mo <= 11 ? monthSpan(y, mo) : null;
  }
  if (bare) return null;
  if ((m = text.match(/^(\d{4})-Q([1-4])$/i))) return quarterSpan(Number(m[1]), Number(m[2]) - 1);
  if ((m = text.match(/^(\d{4})$/))) return yearSpan(Number(m[1]));
  return null;
}



interface Stamp { y: number; m: number; d: number; minute: number | null }

const validDay = (y: number, m: number, d: number) => m >= 0 && m <= 11 && d >= 1 && d <= new Date(Date.UTC(y, m + 1, 0)).getUTCDate();

function parseStamp(text: string): Stamp | null {
  const m = text.match(/^(\d{4})-(\d{1,2})-(\d{1,2})(?:[Tt ](\d{1,2}):(\d{2}))?$/);
  if (!m) return null;
  const y = Number(m[1]), mo = Number(m[2]) - 1, d = Number(m[3]);
  if (!validDay(y, mo, d)) return null;
  if (m[4] === undefined) return { y, m: mo, d, minute: null };
  const h = Number(m[4]), mi = Number(m[5]);
  return h > 23 || mi > 59 ? null : { y, m: mo, d, minute: h * 60 + mi };
}

const stampDay = (s: Stamp) => `${s.y}-${two(s.m + 1)}-${two(s.d)}`;
const stampKey = (s: Stamp) => (s.minute === null ? stampDay(s) : `${stampDay(s)}T${two(Math.floor(s.minute / 60))}:${two(s.minute % 60)}`);
const clock = (minute: number) => `${two(Math.floor(minute / 60))}:${two(minute % 60)}`;
const stampName = (s: Stamp, withYear: boolean) => `${s.d} ${MONTHS[s.m]}${withYear ? ` ${s.y}` : ''}${s.minute === null ? '' : ` ${clock(s.minute)}`}`;

/** A written range of days or minutes, or null. Reversed ends are put in order. */
export function parseRange(text: string): Span | null {
  const m = text.match(/^(.+?)\.\.(.+)$/);
  if (!m) return null;
  const a = parseStamp(m[1]!.trim());
  if (!a) return null;
  let b = parseStamp(m[2]!.trim());
  if (!b) {
    const short = a.minute !== null ? m[2]!.trim().match(/^(\d{1,2}):(\d{2})$/) : null;
    if (!short || Number(short[1]) > 23 || Number(short[2]) > 59) return null;
    b = { y: a.y, m: a.m, d: a.d, minute: Number(short[1]) * 60 + Number(short[2]) };
  }
  const edges = (s: Stamp) => {
    const day = Date.UTC(s.y, s.m, s.d);
    return s.minute === null ? { start: day, end: day + DAY } : { start: day + s.minute * 60_000, end: day + s.minute * 60_000 + 60_000 };
  };
  const ea = edges(a), eb = edges(b);
  const reversed = ea.start > eb.start;
  const [from, to] = reversed ? [b, a] : [a, b];
  const timed = from.minute !== null || to.minute !== null;
  const sameDay = stampDay(from) === stampDay(to);
  const name = !timed
    ? (sameDay ? stampName(from, true) : from.y === to.y ? `${stampName(from, false)} – ${stampName(to, true)}` : `${stampName(from, true)} – ${stampName(to, true)}`)
    : sameDay ? `${stampName(from, false)} – ${clock(to.minute ?? 0)}` : `${stampName(from, false)} – ${stampName(to, false)}`;
  return {
    unit: 'day',
    key: `${stampKey(from)}..${stampKey(to)}`,
    start: Math.min(ea.start, eb.start),
    end: Math.max(ea.end, eb.end),
    name,
  };
}


const DOW_NAMES = ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun'];
const DOW_LONG = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'];

/** `mon`, `monday`, `weekday`, `weekend` → the days (Monday 0) and how they read. */
export function parseDays(word: string): { days: number[]; name: string } | null {
  const w = word.toLowerCase();
  if (w === 'weekday' || w === 'weekdays') return { days: [0, 1, 2, 3, 4], name: 'weekdays' };
  if (w === 'weekend' || w === 'weekends') return { days: [5, 6], name: 'weekends' };
  const i = DOW_NAMES.findIndex((d, k) => w === d || w === DOW_LONG[k]!.toLowerCase());
  return i < 0 ? null : { days: [i], name: DOW_LONG[i]! };
}

/** Whether the instant `ms` falls in the hours `from`..`to` (inclusive, wrapping midnight when from > to), in the viewer's day. */
export function inHours(ms: number, zone: string, from: number, to: number): boolean {
  const h = Math.floor(toLocal(zone, ms) / HOUR) % 24;
  return from <= to ? h >= from && h <= to : h >= from || h <= to;
}

export const dowOf = (ms: number, zone: string) => weekday(toLocal(zone, ms));


/** The kinds that ask for something by its name. */
export type Naming = 'ws' | 'via' | 'by' | 'model' | 'tag' | 'tool' | 'failed' | 'shell' | 'branch' | 'agent' | 'who';

export type FilterSpec = { negate: boolean } & (
  | { kind: 'text'; value: string; odd: boolean }
  // `exact`: the one thing of that name, to the letter. Without it a value is part of a name, in small letters.
  | { kind: Naming; value: string; exact?: true }
  | { kind: 'when'; value: string; amount: number }
  | { kind: 'on'; value: string; unit: Period; key: string; start: number; end: number }
  | { kind: 'cost' | 'tokens' | 'turns'; value: string; op: '<' | '>'; amount: number }
  | { kind: 'is'; value: 'subagent' | 'root' | 'live' | 'aside' }
  | { kind: 'has'; value: 'error' | 'agents' | 'project' }
  | { kind: 'at'; value: string; from: number; to: number }
  | { kind: 'dow'; value: string; days: number[] }
  | { kind: 'near'; value: string }
  // `unnamed`: no recorded file has that name (yet, for a draft). A draft then holds nothing back.
  | { kind: 'file' | 'wrote'; value: string; unnamed: boolean }
  | { kind: 'atlas'; value: string; token: AtlasToken; resurveyed: boolean }
);


const OURS = new Set(['ws', 'workspace', 'in', 'who', 'via', 'harness', 'by', 'model', 'tag', 'on', 'when', 'since', 'last', 'cost', 'tokens', 'turns', 'is', 'has', 'tool', 'failed', 'shell', 'branch', 'agent', 'at', 'dow', 'atlas', 'file', 'wrote']);
/** Words a person may reach for meaning one of ours. */
export const LOOKALIKE: ReadonlySet<string> = new Set([
  'project', 'proj', 'repo', 'repository', 'dir', 'directory', 'folder', 'path', 'cwd', 'workspaces',
  'service', 'tool', 'app', 'client', 'cli', 'agent', 'harnesses', 'source', 'adapter', 'platform',
  'lab', 'labs', 'vendor', 'provider', 'maker', 'company', 'org', 'models', 'llm',
  'label', 'labels', 'tags', 'tagged',
  'owner', 'person', 'people', 'user', 'author',
  'date', 'day', 'days', 'week', 'month', 'year', 'time', 'during', 'before', 'after', 'until', 'from', 'ago', 'started', 'age',
  'price', 'spend', 'spent', 'dollars', 'usd', 'token', 'size', 'turn', 'prompts', 'messages', 'length',
  'text', 'word', 'words', 'mentions', 'query', 'search', 'has', 'is',
]);

function oddWord(word: string): boolean {
  const w = /^-[a-z0-9$]/i.test(word) ? word.slice(1) : word;
  if (/^\$(?:[<>].*)?$/.test(w) || /^[<>]=?[$\d]/.test(w) || w === '~') return true;
  const prefix = w.match(/^([a-z]+):(?![/:])/i);
  if (prefix) {
    const p = prefix[1]!.toLowerCase();
    return OURS.has(p) || LOOKALIKE.has(p);
  }
  if (/^\d{4}-(?:W\d{2}|\d{2}(?:-\d{2})?)$/i.test(w)) return parseSpan(w, true) === null;
  return false;
}

/** Whether a word search looks like a filter that did not parse. */
export function looksLikeFilter(text: string): boolean {
  const words = text.replace(/"[^"]*"?/g, ' ').split(/\s+/).filter((w) => w !== '');
  return words.some(oddWord);
}

/** What each of their prefixes asks for. */
export const NAMING: Readonly<Record<string, Naming>> = {
  ws: 'ws', in: 'ws', workspace: 'ws', via: 'via', harness: 'via', by: 'by', model: 'model', tag: 'tag', '#': 'tag',
  tool: 'tool', failed: 'failed', shell: 'shell', branch: 'branch', agent: 'agent', who: 'who',
};
const EXACT = new RegExp(`^(#|(?:${Object.keys(NAMING).filter((p) => p !== '#').join('|')}):)=(.*)$`, 'i');

/** What a token cannot carry as it is: the bar between two of them, what `trim` and a line's end would take, and the sign that says so. */
const UNSAFE = /[%|\p{Cc}\u2028\u2029]|^\s+|\s+$/gu;
const uncoded = (value: string) => value.replace(/(?:%[\da-f]{2})+/gi, (coded) => { try { return decodeURIComponent(coded); } catch { return coded; } });

/**
 * The filter that keeps those of exactly this name, and nothing else: `model:=claude-opus-5` is not
 * `claude-opus-5-5`. Whatever on the page names one thing and counts it writes this, always, and not only where a
 * part of the name would keep more today: that turns on what the archive holds, so the same line would write two
 * filters in two weeks, and an address would come to keep what it did not. '' for a name that is none.
 */
export const exactly = (kind: Naming, name: string): string => (name === '' ? '' : `${kind}:=${name.replace(UNSAFE, encodeURIComponent)}`);
/** The filter that keeps a project and nothing else; for '', the conversations that are in none. */
export const inProject = (name: string): string => exactly('ws', name) || '-has:project';

export function parseFilter(token: string): FilterSpec {
  const raw = token.trim();
  const negate = raw.length > 1 && raw.startsWith('-');
  const t = negate ? raw.slice(1).trim() : raw;
  let m: RegExpMatchArray | null;

  if ((m = t.match(EXACT))) {
    const kind = NAMING[m[1]!.toLowerCase().replace(/(?<=.):$/, '')]!, value = uncoded(m[2]!);
    return value === '' ? { negate, kind: 'text', value: t, odd: true } : { negate, kind, value, exact: true };
  }

  if ((m = t.match(/^~\s*(\S.*)$/))) return { negate, kind: 'near', value: m[1]!.trim() };
  if ((m = t.match(/^atlas:(\S+)$/i))) {
    const token = readAtlasToken(m[1]!);
    if (token) return { negate, kind: 'atlas', value: token.place >= 0 ? 'a place on the map' : 'on the map', token, resurveyed: false };
  }
  if ((m = t.match(/^is:\s*(\S.*)$/i))) {
    const v = m[1]!.trim().toLowerCase();
    if (v === 'subagent' || v === 'agent' || v === 'sub-agent') return { negate, kind: 'is', value: 'subagent' };
    if (v === 'root' || v === 'live') return { negate, kind: 'is', value: v };
    if (/^(?:set[ -])?aside$/.test(v)) return { negate, kind: 'is', value: 'aside' };
  } else if ((m = t.match(/^has:\s*(\S.*)$/i))) {
    const v = m[1]!.trim().toLowerCase();
    if (v === 'error' || v === 'errors') return { negate, kind: 'has', value: 'error' };
    if (v === 'agents' || v === 'agent' || v === 'subagents') return { negate, kind: 'has', value: 'agents' };
    if (v === 'project') return { negate, kind: 'has', value: 'project' };
  } else if ((m = t.match(/^(tool|failed|branch|agent|who):\s*(\S.*)$/i))) {
    return { negate, kind: m[1]!.toLowerCase() as 'tool' | 'failed' | 'branch' | 'agent' | 'who', value: m[2]!.trim().toLowerCase() };
  } else if ((m = t.match(/^(file|wrote):(.*)$/i))) {
    const kind = m[1]!.toLowerCase() as 'file' | 'wrote', value = m[2]!.trim().toLowerCase().replace(/^[./]+$/, '');
    // `*` stands in the last segment alone (siftd refuses it elsewhere), so this one names nothing it could look for.
    return value.replace(/[^/]*$/, '').includes('*') ? { negate, kind: 'text', value: t, odd: true } : { negate, kind, value, unnamed: false };
  } else if ((m = t.match(/^shell:\s*(\S.*)$/i))) {
    const v = m[1]!.trim().toLowerCase().replace(/^shell:/, '');
    return { negate, kind: 'shell', value: v === 'git' ? 'vcs' : v };
  } else if ((m = t.match(/^at:\s*(\d{1,2})h?(?:\s*[-–]\s*(\d{1,2})h?)?$/i))) {
    const from = Number(m[1]), to = m[2] === undefined ? from : Number(m[2]);
    if (from <= 23 && to <= 23) {
      return { negate, kind: 'at', from, to, value: from === to ? `${two(from)}:00` : `${two(from)}:00 – ${two(to)}:59` };
    }
  } else if ((m = t.match(/^dow:\s*([a-z]+)$/i))) {
    const days = parseDays(m[1]!);
    if (days) return { negate, kind: 'dow', value: days.name, days: days.days };
  } else if ((m = t.match(/^on:(.+)$/i)) && m[1]!.includes('..')) {
    const range = parseRange(m[1]!.trim());
    if (range) return { negate, kind: 'on', value: range.name, unit: range.unit, key: range.key, start: range.start, end: range.end };
  }
  if ((m = t.match(/^(?:ws|workspace|in):\s*(\S.*)$/i))) return { negate, kind: 'ws', value: m[1]!.trim().toLowerCase() };
  if ((m = t.match(/^(?:via|harness):\s*(\S.*)$/i))) return { negate, kind: 'via', value: m[1]!.trim().toLowerCase() };
  if ((m = t.match(/^by:\s*(\S.*)$/i))) return { negate, kind: 'by', value: m[1]!.trim().toLowerCase() };
  if ((m = t.match(/^model:\s*(\S.*)$/i))) return { negate, kind: 'model', value: m[1]!.trim().toLowerCase() };
  if ((m = t.match(/^(?:tag:\s*|#)(\S.*)$/i))) return { negate, kind: 'tag', value: m[1]!.trim().toLowerCase() };
  const span = (m = t.match(/^on:(.+)$/i)) ? parseSpan(m[1]!.trim()) : parseSpan(t, true);
  if (span) return { negate, kind: 'on', value: span.name, unit: span.unit, key: span.key, start: span.start, end: span.end };
  if ((m = t.match(/^(?:(?:when|since|last):)?(\d+)([hdwm])$/i))) {
    const count = Number(m[1]), unit = m[2]!.toLowerCase();
    return { negate, kind: 'when', value: `${count} ${SPAN_NAME[unit]}${count === 1 ? '' : 's'}`, amount: count * SPAN[unit]! };
  }
  if ((m = t.match(/^(?:cost:|\$)([<>])\$?(\d+(?:\.\d+)?)$/i)) || (m = t.match(/^([<>])\$(\d+(?:\.\d+)?)$/))) {
    const op = m[1] as '<' | '>', amount = Number(m[2]);
    return { negate, kind: 'cost', op, amount, value: `${op === '>' ? 'over' : 'under'} $${amount}` };
  }
  if ((m = t.match(/^(tokens|turns):([<>])(\d+(?:\.\d+)?)([kmb]?)$/i))) {
    const kind = m[1]!.toLowerCase() as 'tokens' | 'turns', op = m[2] as '<' | '>';
    const amount = Number(m[3]) * SCALE[m[4]!.toLowerCase()]!;
    return { negate, kind, op, amount, value: `${op === '>' ? 'over' : 'under'} ${m[3]}${m[4]!.toUpperCase()}` };
  }
  return { negate, kind: 'text', value: t, odd: looksLikeFilter(t) };
}

/** Kinds that take whatever is written as their value: one word of it in a draft, or more in quotes. The other filters have a form of their own. */
const OPEN: ReadonlySet<FilterSpec['kind']> = new Set(['ws', 'via', 'by', 'model', 'tag', 'tool', 'failed', 'shell', 'branch', 'agent', 'who', 'file', 'wrote']);
/** A piece of a draft: what stands between two spaces, or in quotes. `said` has the quotes round a filter's value off. */
interface Piece { from: number; to: number; said: string }
const PIECE = /-?(?:(?:[a-z]+:|#)=?)?"[^"]*"?|\S+/gi;
/** `tool::run`, `file://…`: code and addresses, whatever word they begin with. */
const CODE = /^[a-z]+:(?::|\/\/)/i;
/** A filter not finished: one of our keys, a bound, a lone `#` or `~`. */
const BEGUN = new RegExp(`^-?(?:(?:${[...OURS].join('|')}):|\\$[<>]|[#~]$)`, 'i');
/** The most pieces a filter with a form is written in: `on: 2026-11-27 13:45 .. 2026-11-27 18:15`. */
const PIECES = 6;

const isExact = (spec: FilterSpec) => 'exact' in spec && spec.exact === true;
const written = (spec: FilterSpec) => `${spec.negate ? '-' : ''}${isExact(spec) ? exactly(spec.kind as Naming, String(spec.value)) : `${spec.kind}:${spec.value}`}`;

/** The filter that begins at piece `i`, as a token, and the piece after it; null when a word does. `fresh`: no word stands before it. */
function filterAt(text: string, pieces: readonly Piece[], i: number, fresh: boolean): { token: string; next: number } | null {
  const { from, said } = pieces[i]!, after = pieces[i + 1], bare = said.replace(/^-/, '');
  if (said === '-') {
    const turned = fresh && after && !after.said.startsWith('-') ? filterAt(text, pieces, i + 1, true) : null;
    return turned && { ...turned, token: `-${turned.token}` };
  }
  if (CODE.test(bare) && pieces.length > 1) return null;
  // After a word `#123` is an issue, `~/code` a path and `~5` about five.
  if (!fresh && /^[~#](?!["\p{L}])/u.test(bare) && (after || bare.length > 1)) return null;
  if (bare.startsWith('~')) return { token: text.slice(from), next: pieces.length };
  for (let next = Math.min(pieces.length, i + (/^(?:on|at|dow|is|has):/i.test(bare) ? PIECES : 1)); next > i; next--) {
    const token = next === i + 1 ? said : text.slice(from, pieces[next - 1]!.to), spec = parseFilter(token);
    if (spec.kind === 'is' || spec.kind === 'has') return { token: written(spec), next };
    if (spec.kind !== 'text' && !OPEN.has(spec.kind)) return { token, next };
  }
  const spec = parseFilter(said);
  if (OPEN.has(spec.kind) && spec.value !== '') return { token: written(spec), next: i + 1 };
  if (fresh && after && said.endsWith(':') && !after.said.startsWith('-"') && !BEGUN.test(after.said) && parseFilter(after.said).kind === 'text') {
    const taken = parseFilter(`${said} ${after.said.replace(/^"([^"]*)"?$/, '$1')}`);
    if (OPEN.has(taken.kind)) return { token: written(taken), next: i + 2 };
  }
  return !after && BEGUN.test(said) ? { token: said, next: i + 1 } : null;
}

/**
 * What is typed together, as the filters Return would stand, in the order they are written: each filter is one, and
 * words with no filter between them are one (README.md, "Typed together", has the rules as a table). A token is
 * written as the address keeps it, in small letters and with no quotes round a filter's value, and `parseFilter` reads
 * it as it was read here. An address is never split so: its tokens are what they were when they were stood.
 */
export function splitDraft(draft: string): string[] {
  // A phone writes its quotes curled.
  const text = draft.trim().replace(/[“”„]/g, '"');
  const pieces = [...text.matchAll(PIECE)].map((m): Piece => ({ from: m.index, to: m.index + m[0].length, said: m[0].replace(/^(-?(?:[a-z]+:|#)=?)"([^"]*)"?$/i, '$1$2') }));
  const tokens: string[] = [];
  let words = -1;
  const stand = (end: number) => {
    if (words < 0) return;
    const said = text.slice(pieces[words]!.from, pieces[end - 1]!.to), whole = words === 0 && end === pieces.length;
    words = -1;
    // Signs with no word among them ask for nothing, and a word that would be read as a filter in the address is quoted.
    if (whole || /[\p{L}\p{N}]/u.test(said)) tokens.push(parseFilter(said).kind === 'text' ? said : said.replace(/^(-?\s*)(\S+)/, '$1"$2"'));
  };
  for (let i = 0; i < pieces.length;) {
    const filter = filterAt(text, pieces, i, words < 0);
    if (filter === null) { if (words < 0) words = i; i++; continue; }
    stand(i);
    tokens.push(filter.token);
    i = filter.next;
  }
  stand(pieces.length);
  // A name asked for to the letter keeps its capitals.
  return tokens.map((token) => (isExact(parseFilter(token)) ? token : token.toLowerCase()));
}

/** A stack as the address writes it: tokens joined by `|`. */
export const splitStack = (stack: string): string[] =>
  stack === '' ? [] : stack.split('|').map((t) => t.trim()).filter((t) => t !== '');

/**
 * The filters that stand and those the draft would stand, as tokens. `committed` of them stand. The draft's last, at
 * `typing` (-1: there is no draft), is the one the hand is on; the ones before it are as they will stand.
 */
export interface Tokens { tokens: string[]; committed: number; typing: number }
export function tokensOf(stack: string, draft: string): Tokens {
  const stood = splitStack(stack), tokens = [...stood, ...splitDraft(draft)];
  return { tokens, committed: stood.length, typing: tokens.length > stood.length ? tokens.length - 1 : -1 };
}

const NOUN: Record<FilterSpec['kind'], string> = {
  text: 'mentions', ws: 'in', via: 'via', by: 'by', model: 'model', tag: 'tag',
  when: 'within', on: 'during', cost: 'cost', tokens: 'tokens', turns: 'turns',
  is: 'is', has: 'has', tool: 'used tool', failed: 'failed', shell: 'shell', branch: 'branch', agent: 'agent', who: 'who',
  at: 'at', dow: 'on', near: 'near', atlas: 'in', file: 'touched', wrote: 'wrote',
};

/** A filter's value as it reads, where that is not how it is written. */
export const valueSaid = (kind: FilterSpec['kind'], value: string): string => (kind === 'is' && value === 'aside' ? 'set aside' : value);

const NAMED: Record<Naming, string> = {
  ws: 'project', via: 'harness', by: 'lab', model: 'model', tag: 'tag', tool: 'tool', failed: 'tool that failed', shell: 'kind of command', branch: 'branch', agent: 'type of agent', who: 'person',
};
/** What a filter by a name asks for, in words: its plate says `name`, and this whether others like it answer too. The token itself for any other. */
export function asksFor(spec: FilterSpec, name: string, token: string): string {
  const noun = NAMED[spec.kind as Naming];
  if (noun === undefined || (!isExact(spec) && /[/*]/.test(String(spec.value)))) return token;
  return isExact(spec) || spec.kind === 'shell' ? `The ${noun} ${name}, and no other` : `Any ${noun} with ${name} in its name`;
}

/** How a filter reads on its nameplate. */
export function describe(spec: FilterSpec): { kind: string; value: string } {
  if (spec.kind === 'atlas' && spec.token.place < 0) return { kind: spec.negate ? 'outside area' : 'area', value: spec.value };
  if (spec.kind === 'has' && spec.value === 'project' && spec.negate) return { kind: NOUN.ws, value: NO_PROJECT };
  const kind = NOUN[spec.kind];
  return { kind: !spec.negate ? kind : spec.kind === 'text' ? 'no mention of' : `not ${kind}`, value: valueSaid(spec.kind, spec.value) };
}


/**
 * What siftd tags as noise (`siftd:derivative` is made the same way), each with what it is called: a harness's own
 * calls, and a prompt left alone. One line here is all that another takes. They are set aside: a filter that nobody writes,
 * `-is:aside`, stands before the others. It has no bay, and what it holds back is always counted (lib/corpus.ts `siftBy`).
 */
export const ASIDE_KINDS: Readonly<Record<string, { one: string; many: string }>> = {
  'siftd:warmup': { one: 'warm-up', many: 'warm-ups' },
  'siftd:suggestion': { one: 'guess at your next prompt', many: 'guesses at your next prompt' },
  'siftd:unanswered': { one: 'prompt no model answered', many: 'prompts no model answered' },
};
export const ASIDE_TAGS: readonly string[] = Object.keys(ASIDE_KINDS);
/** The kinds in a sentence. */
export const ASIDE_SAID = Object.values(ASIDE_KINDS).map((kind) => kind.many).join(', ').replace(/, ([^,]*)$/, ', and $1');
export const ASIDE = parseFilter('-is:aside');
/** Siftd's own other tags, in words. One line here is all that another takes. */
const OWN_TAGS: Readonly<Record<string, string>> = { 'siftd:derivative': 'searched siftd' };
export const isOwnTag = (tag: string): boolean => tag.startsWith('siftd:');
/** What a tag is called where a page names it: siftd's own in words, a person's as it is. A filter keeps the tag itself. */
export const tagSaid = (tag: string): string => ASIDE_KINDS[tag]?.one ?? OWN_TAGS[tag] ?? (isOwnTag(tag) ? tag.slice('siftd:'.length) : tag);
/** Whether one is tagged so. One that is running never counts as set aside, so ask `passes(ASIDE, …)` for that. */
export const taggedAside = (c: { tags: readonly string[] }): boolean => c.tags.some((t) => ASIDE_TAGS.includes(t));
/** Whether a filter asks for some of them, and so for none to be set aside: `is:aside` itself, or a tag that one of theirs answers to. */
export const asksAside = (spec: FilterSpec): boolean =>
  !spec.negate && ((spec.kind === 'is' && spec.value === 'aside') || (spec.kind === 'tag' && ASIDE_TAGS.some((t) => answers(spec, t))));

/** What a filter reads of a conversation. */
export interface Sample {
  id: string;
  name: string;
  workspace: string;
  remote?: string;
  owner?: string;
  model: string;
  vendor: string;
  harness: string;
  tags: string[];
  at: number;
  cost: number | null;
  tokens: number;
  turns: number;
  parent?: string;
  kin?: '' | 'subagent' | 'fork';
  agent?: string;
  branch?: string;
  errors?: number;
  tools?: Record<string, number>;
  toolErrors?: Record<string, number>;
  toolTags?: Record<string, number>;
}

const VENDOR_NAMES = new Map(Object.keys(VENDOR_MARKS).map((k) => [k, VENDOR_MARKS[k]!.name.toLowerCase()]));
const vendorName = (vendor: string) => VENDOR_NAMES.get(vendor) ?? vendorMark(vendor).name.toLowerCase();

/** Whether a name is what one of these asks for: that name, or one with the value in it. */
export const answers = (spec: { value: string; exact?: true }, name: string): boolean => (spec.exact ? name === spec.value : name.toLowerCase().includes(spec.value));

/** Whether `vendor` (a key) answers to a `by:` value. */
export const byMatches = (vendor: string, value: string) => vendor === value || vendorName(vendor).startsWith(value);

/**
 * Whether a workspace answers to an `in:` value. A name holds it anywhere, so
 * `in:sift` is siftd, and `in:code` is not every workspace under ~/code. The names
 * are the project's, and all the folder goes by besides (`folderOf`). A value
 * with a `/` is read against the whole path, the folder's or its project's, or its git remote, and starts
 * at a segment (`code/siftd`, `/home/ada`); a trailing `/` ends one too
 * (`siftd/` is siftd and what is under it, not siftd-old).
 */
export function inWorkspace(value: string, c: Pick<Sample, 'name' | 'workspace' | 'remote'>): boolean {
  const { name, workspace } = c;
  if (value === '/') return workspace === '/';  // The root itself, not every path that has one.
  const { names, paths } = folderOf(c);
  if (!value.includes('/')) return name.toLowerCase().includes(value) || names.some((other) => other.toLowerCase().includes(value));
  const from = value.startsWith('/') ? value : `/${value}`;
  return paths.some((path) => path.includes(from));
}

function isIt(value: 'subagent' | 'root' | 'live' | 'aside', c: Sample, running: Set<string> | null): boolean {
  switch (value) {
    case 'subagent': return c.kin === 'subagent';
    case 'root': return (c.parent ?? '') === '';
    case 'live': return running?.has(c.id) === true;
    case 'aside': return taggedAside(c) && running?.has(c.id) !== true;
  }
}

const compare = (op: '<' | '>', n: number, amount: number) => (op === '<' ? n < amount : n > amount);

/** `failed:*` and `shell:*`: any at all. */
const anyOf = (spec: { value: string; exact?: true }) => spec.value === '*' && !spec.exact;

const anyKey = (counts: Record<string, number> | undefined, test: (key: string) => boolean) =>
  counts !== undefined && Object.keys(counts).some(test);

/**
 * Whether a conversation passes a filter. `now` and the viewer's `zone` place the
 * time filters; `found` is a text, `~` or file filter's matches, or for `has:agents` the
 * ids that sent sub-agents out and for `is:live` and `is:aside` those that run now (null passes everything for a text,
 * `~` or file filter: no search, a draft, or a failed one). An unknown cost passes no cost test,
 * either way, so a cost filter turned over keeps it.
 */
export function passes(spec: FilterSpec, c: Sample, now: number, zone: string, found: Set<string> | null): boolean {
  let ok: boolean;
  if (spec.kind === 'near' && found === null) return true;
  if ((spec.kind === 'file' || spec.kind === 'wrote') && (found === null || spec.unnamed)) return true;
  if (spec.kind === 'atlas' && spec.resurveyed) return false;
  switch (spec.kind) {
    case 'text': ok = found === null || found.has(c.id); break;
    case 'ws': ok = spec.exact ? c.name === spec.value : inWorkspace(spec.value, c); break;
    case 'via': ok = answers(spec, c.harness); break;
    case 'by': ok = spec.exact ? c.vendor === spec.value : byMatches(c.vendor, spec.value); break;
    case 'model': ok = answers(spec, c.model); break;
    case 'tag': ok = c.tags.some((t) => answers(spec, t)); break;
    case 'when': ok = c.at >= now - spec.amount; break;
    case 'on': { const t = toLocal(zone, c.at); ok = c.at !== 0 && t >= spec.start && t < spec.end; break; }
    case 'cost': ok = c.cost !== null && compare(spec.op, c.cost, spec.amount); break;
    case 'tokens': ok = compare(spec.op, c.tokens, spec.amount); break;
    case 'turns': ok = compare(spec.op, c.turns, spec.amount); break;
    case 'is': ok = isIt(spec.value, c, found); break;
    case 'has': ok = spec.value === 'error' ? (c.errors ?? 0) > 0 : spec.value === 'project' ? c.name !== '' : found?.has(c.id) === true; break;
    case 'tool': ok = anyKey(c.tools, (k) => answers(spec, k)); break;
    case 'failed': ok = anyOf(spec) ? (c.errors ?? 0) > 0 : anyKey(c.toolErrors, (k) => answers(spec, k)); break;
    case 'shell': ok = anyKey(c.toolTags, (k) => k.startsWith('shell:') && (anyOf(spec) || k.slice(6) === spec.value)); break;
    case 'branch': ok = answers(spec, c.branch ?? ''); break;
    case 'agent': ok = c.kin === 'subagent' && answers(spec, c.agent ?? ''); break;
    case 'who': ok = answers(spec, c.owner ?? ''); break;
    case 'at': ok = c.at !== 0 && inHours(c.at, zone, spec.from, spec.to); break;
    case 'dow': ok = c.at !== 0 && spec.days.includes(dowOf(c.at, zone)); break;
    case 'near': case 'file': case 'wrote': ok = found!.has(c.id); break;
    case 'atlas': ok = found === null || found.has(c.id); break;
  }
  return spec.negate ? !ok : ok;
}


const rank = (key: string, value: string) => (key === value ? 0 : key.startsWith(value) ? 1 : 2);

/**
 * The known harness a `via:` value most likely means: an exact key, then one
 * it starts, then one it is inside; among equals the commonest in `counts`.
 * 'unknown' when none is.
 */
export function harnessFor(value: string, counts?: ReadonlyMap<string, number>): string {
  const v = value.toLowerCase();
  const known = Object.keys(HARNESS_MARKS).filter((k) => k.includes(v));
  if (known.length === 0) return 'unknown';
  known.sort((a, b) => rank(a, v) - rank(b, v) || (counts?.get(b) ?? 0) - (counts?.get(a) ?? 0));
  return known[0]!;
}

/** The vendor a `by:` value most likely means, by the same order. */
export function vendorFor(value: string, counts?: ReadonlyMap<string, number>): string {
  const v = value.toLowerCase();
  const known = Object.keys(VENDOR_MARKS).filter((k) => byMatches(k, v));
  if (known.length === 0) return 'unknown';
  known.sort((a, b) => rank(a, v) - rank(b, v) || (counts?.get(b) ?? 0) - (counts?.get(a) ?? 0));
  return known[0]!;
}

/** A filter's mark: the harness for `via`, the vendor for `by`, else ''. */
export function markOf(spec: FilterSpec, harnesses?: ReadonlyMap<string, number>, vendors?: ReadonlyMap<string, number>): string {
  if (spec.kind === 'via') return !spec.exact ? harnessFor(spec.value, harnesses) : Object.hasOwn(HARNESS_MARKS, spec.value) ? spec.value : 'unknown';
  if (spec.kind === 'by') return spec.exact ? spec.value : vendorFor(spec.value, vendors);
  return '';
}
