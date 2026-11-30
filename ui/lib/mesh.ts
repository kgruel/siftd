// A mesh is one test a conversation passes or is held by. Its written form is
// one token, the same in the address bar, the field and the stack:
//   sqlite migration     full text (quote a phrase)
//   ws:siftd  in:siftd   in that workspace
//   via:claude_code      made with that harness (also harness:)
//   by:openai            a model from that lab (its key, or the start of its name)
//   model:fable  tag:review  #review
//   7d  24h  2w          started within
//   on:2026  on:2026-Q4  on:2026-11  on:2026-W47  on:2026-11-20
//   2026-11  2026-W47  2026-11-20     the same, the three unambiguous ones bare
//   $>5  $<1  tokens:>1m  turns:>10
//   is:subagent  is:root  has:error  has:agents
//   tool:edit  failed:edit  shell:vcs  branch:main  agent:explore
//   on:2026-11-10..2026-11-17  on:2026-11-27T13:45..18:15   a span of days or minutes
//   at:22  at:21-02  dow:mon  dow:weekend                  the hour of the day, the day of the week
//   ~migration plan                                       near that meaning (asks the server, once)
// A leading "-" turns any of them over: it keeps what it would have held.
import { dayKey } from './format';
import { readAtlasToken, type AtlasToken } from './atlas/mesh';
import { HARNESS_MARKS, VENDOR_MARKS, vendorMark } from './marks';

const HOUR = 3_600_000;
const DAY = 24 * HOUR;
const SPAN: Record<string, number> = { h: HOUR, d: DAY, w: 7 * DAY, m: 30 * DAY };
const SPAN_NAME: Record<string, string> = { h: 'hour', d: 'day', w: 'week', m: 'month' };
const SCALE: Record<string, number> = { '': 1, k: 1e3, m: 1e6, b: 1e9 };
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

// ---- The calendar -----------------------------------------------------------
// Days, weeks and months are the viewer's: an instant is shifted by the UTC
// offset (minutes) and read as UTC. A span's start and end are in that same
// shifted time, so a test is `start <= at + offset < end`.

export type Period = 'day' | 'week' | 'month' | 'quarter' | 'year';
/** Finest first. */
export const PERIODS: readonly Period[] = ['day', 'week', 'month', 'quarter', 'year'];

export interface Span {
  unit: Period;
  /** `2026-11-20`, `2026-W47`, `2026-11`, `2026-Q4`, `2026`: what follows `on:`. */
  key: string;
  /** Shifted milliseconds: the first instant in it, and the first after it. */
  start: number;
  end: number;
  /** `20 Nov 2026`, `week 47, 2026`, `Nov 2026`, `Q4 2026`, `2026`. */
  name: string;
}

const two = (n: number) => String(n).padStart(2, '0');
const shifted = (ms: number, offset: number) => new Date(ms + offset * 60_000);
const weekday = (utc: number) => (new Date(utc).getUTCDay() + 6) % 7; // Monday 0

/** The ISO week (Monday start; week 1 holds the year's first Thursday) of a calendar day. */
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

/** 52 or 53: Dec 28 is always in a year's last ISO week. */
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

/** The span of `unit` that holds an instant, in the viewer's calendar. */
export function spanAt(unit: Period, ms: number, offset: number): Span {
  const d = shifted(ms, offset);
  const y = d.getUTCFullYear(), m = d.getUTCMonth(), day = d.getUTCDate();
  switch (unit) {
    case 'day': return daySpan(y, m, day);
    case 'week': { const w = isoWeek(y, m, day); return weekSpan(w.year, w.week); }
    case 'month': return monthSpan(y, m);
    case 'quarter': return quarterSpan(y, Math.floor(m / 3));
    case 'year': return yearSpan(y);
  }
}

export const weekKey = (ms: number, offset: number) => spanAt('week', ms, offset).key;
export const monthKey = (ms: number, offset: number) => spanAt('month', ms, offset).key;
export const quarterKey = (ms: number, offset: number) => spanAt('quarter', ms, offset).key;
export const yearKey = (ms: number, offset: number) => spanAt('year', ms, offset).key;
/** `periodKey('day', …)` is format.ts's `dayKey`. */
export const periodKey = (unit: Period, ms: number, offset: number) =>
  unit === 'day' ? dayKey(ms, offset) : spanAt(unit, ms, offset).key;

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


// ---- Spans of days and of minutes ------------------------------------------------
//   on:2026-11-10..2026-11-17            whole days, both ends inclusive
//   on:2026-11-27T13:45..2026-11-27T18:15  minutes, both ends inclusive
//   on:2026-11-27T13:45..18:15           the short form: the same day as the start

interface Stamp { y: number; m: number; d: number; minute: number | null }

const validDay = (y: number, m: number, d: number) => m >= 0 && m <= 11 && d >= 1 && d <= new Date(Date.UTC(y, m + 1, 0)).getUTCDate();

function parseStamp(text: string): Stamp | null {
  const m = text.match(/^(\d{4})-(\d{1,2})-(\d{1,2})(?:[T ](\d{1,2}):(\d{2}))?$/);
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

// ---- Hours and weekdays ------------------------------------------------------------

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
export function inHours(ms: number, offset: number, from: number, to: number): boolean {
  const h = shifted(ms, offset).getUTCHours();
  return from <= to ? h >= from && h <= to : h >= from || h <= to;
}

export const dowOf = (ms: number, offset: number) => weekday(ms + offset * 60_000);

// ---- The grammar --------------------------------------------------------------

export type MeshSpec = { negate: boolean } & (
  /** `odd`: it looks like a filter that did not parse; it still searches the words. */
  | { kind: 'text'; value: string; odd: boolean }
  | { kind: 'ws' | 'model' | 'tag' | 'via' | 'by'; value: string }
  | { kind: 'when'; value: string; amount: number }
  | { kind: 'on'; value: string; unit: Period; key: string; start: number; end: number }
  | { kind: 'cost' | 'tokens' | 'turns'; value: string; op: '<' | '>'; amount: number }
  /** `is:subagent` / `is:root`; `has:error` / `has:agents`. */
  | { kind: 'is'; value: 'subagent' | 'root' }
  | { kind: 'has'; value: 'error' | 'agents' }
  /** A text a tool name, a failed tool's name, a shell tag (`vcs`, or `*`), a branch or an agent type contains. */
  | { kind: 'tool' | 'failed' | 'shell' | 'branch' | 'agent'; value: string }
  /** The hours of the day, local, both ends inclusive; `from > to` wraps midnight. */
  | { kind: 'at'; value: string; from: number; to: number }
  /** Days of the week, local, Monday 0. */
  | { kind: 'dow'; value: string; days: number[] }
  /** Near a meaning: the server decides which conversations (a draft decides nothing). */
  | { kind: 'near'; value: string }
  /**
   * A place on the atlas, or a claim drawn on it (lib/atlas/mesh.ts), on the survey it names. The sift
   * sets `resurveyed` once it has asked the atlas: drawn on another survey, it keeps nothing, turned over or not.
   */
  | { kind: 'atlas'; value: string; token: AtlasToken; resurveyed: boolean }
);

// ---- What looks like a filter ----------------------------------------------------
// A text mesh is odd when one of its words, outside a quoted phrase (a quote is
// always words to find), is:
//   - one of our prefixes (`on:`, `in:`, `tokens:` …) the parser did not take:
//     an empty or impossible value, or a filter typed inside a word search;
//   - a prefix from LOOKALIKE (`date:`, `service:`, `lab:`, `label:` …);
//   - a comparison: `$` alone or followed by `<` or `>`, or `<`/`>` (with `=`)
//     followed by `$` or a digit;
//   - a bare date of the shape on: takes bare (`2026-02-30`, `2025-W53`) that is
//     no day, week or month.
// A prefix counts only as a run of letters straight before the colon and not
// followed by `/` or another `:`, so `http://…`, `foo::bar`, `key: value` (key is
// no filter word), `a:b`, `$5`, `$HOME`, `<div>`, `->` and `#123` are content.

const OURS = new Set(['ws', 'workspace', 'in', 'via', 'harness', 'by', 'model', 'tag', 'on', 'when', 'since', 'last', 'cost', 'tokens', 'turns', 'is', 'has', 'tool', 'failed', 'shell', 'branch', 'agent', 'at', 'dow', 'atlas']);
/** Words a person may reach for meaning one of ours. */
export const LOOKALIKE: ReadonlySet<string> = new Set([
  // where
  'project', 'proj', 'repo', 'repository', 'dir', 'directory', 'folder', 'path', 'cwd', 'workspaces',
  // which service
  'service', 'tool', 'app', 'client', 'cli', 'agent', 'harnesses', 'source', 'adapter', 'platform',
  // which lab, which model
  'lab', 'labs', 'vendor', 'provider', 'maker', 'company', 'org', 'models', 'llm',
  // labels
  'label', 'labels', 'tags', 'tagged',
  // when
  'date', 'day', 'days', 'week', 'month', 'year', 'time', 'during', 'before', 'after', 'until', 'from', 'ago', 'started', 'age',
  // how much
  'price', 'spend', 'spent', 'dollars', 'usd', 'token', 'size', 'turn', 'prompts', 'messages', 'length',
  // the words themselves, GitHub style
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

export function parseMesh(token: string): MeshSpec {
  const raw = token.trim();
  const negate = raw.length > 1 && raw.startsWith('-');
  const t = negate ? raw.slice(1).trim() : raw;
  let m: RegExpMatchArray | null;

  // A prefix takes a value that is not blank: `via:` alone is still being typed.
  if ((m = t.match(/^~\s*(\S.*)$/))) return { negate, kind: 'near', value: m[1]!.trim() };
  // A place or a claim on the atlas; anything else after `atlas:` is words, and odd.
  if ((m = t.match(/^atlas:(\S+)$/i))) {
    const token = readAtlasToken(m[1]!);
    if (token) return { negate, kind: 'atlas', value: token.place >= 0 ? 'a place on the sheet' : 'a claim on the sheet', token, resurveyed: false };
  }
  if ((m = t.match(/^is:\s*(\S.*)$/i))) {
    const v = m[1]!.trim().toLowerCase();
    if (v === 'subagent' || v === 'agent' || v === 'sub-agent') return { negate, kind: 'is', value: 'subagent' };
    if (v === 'root') return { negate, kind: 'is', value: 'root' };
  } else if ((m = t.match(/^has:\s*(\S.*)$/i))) {
    const v = m[1]!.trim().toLowerCase();
    if (v === 'error' || v === 'errors') return { negate, kind: 'has', value: 'error' };
    if (v === 'agents' || v === 'agent' || v === 'subagents') return { negate, kind: 'has', value: 'agents' };
  } else if ((m = t.match(/^(tool|failed|branch|agent):\s*(\S.*)$/i))) {
    return { negate, kind: m[1]!.toLowerCase() as 'tool' | 'failed' | 'branch' | 'agent', value: m[2]!.trim().toLowerCase() };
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

const NOUN: Record<MeshSpec['kind'], string> = {
  text: 'mentions', ws: 'in', via: 'via', by: 'by', model: 'model', tag: 'label',
  when: 'within', on: 'during', cost: 'cost', tokens: 'tokens', turns: 'turns',
  is: 'is', has: 'has', tool: 'used tool', failed: 'failed', shell: 'shell', branch: 'branch', agent: 'agent',
  at: 'at', dow: 'on', near: 'near', atlas: 'in',
};

/** How a mesh reads on its nameplate. */
export function describe(spec: MeshSpec): { kind: string; value: string } {
  if (spec.kind === 'atlas' && spec.token.place < 0) return { kind: spec.negate ? 'outside claim' : 'claim', value: spec.value };
  return { kind: spec.negate ? `not ${NOUN[spec.kind]}` : NOUN[spec.kind], value: spec.value };
}

// ---- The test -------------------------------------------------------------------

/** What a mesh reads of a conversation. */
export interface Sample {
  id: string;
  name: string;
  workspace: string;
  model: string;
  vendor: string;
  harness: string;
  tags: string[];
  at: number;
  cost: number | null;
  tokens: number;
  turns: number;
  // What lineage, timing and tool calls add. Absent from a sample that has none of it.
  parent?: string;
  kin?: '' | 'subagent' | 'fork';
  agent?: string;
  branch?: string;
  errors?: number;
  tools?: Record<string, number>;
  toolErrors?: Record<string, number>;
  toolTags?: Record<string, number>;
}

/** A vendor's lowercased name, by key: `by:` matches the start of it. */
const VENDOR_NAMES = new Map(Object.keys(VENDOR_MARKS).map((k) => [k, VENDOR_MARKS[k]!.name.toLowerCase()]));
const vendorName = (vendor: string) => VENDOR_NAMES.get(vendor) ?? vendorMark(vendor).name.toLowerCase();

/** Whether `vendor` (a key) answers to a `by:` value. */
export const byMatches = (vendor: string, value: string) => vendor === value || vendorName(vendor).startsWith(value);

/**
 * Whether a workspace answers to an `in:` value. A name (the path's last
 * segment) holds it anywhere, so `in:sift` is siftd, and `in:code` is not every
 * workspace under ~/code. A value with a `/` is read against the whole path and starts
 * at a segment (`code/siftd`, `/home/ada`); a trailing `/` ends one too
 * (`siftd/` is siftd and what is under it, not siftd-old).
 */
export function inWorkspace(value: string, name: string, workspace: string): boolean {
  if (!value.includes('/')) return name.toLowerCase().includes(value);
  const path = `/${workspace.toLowerCase().replace(/\/+$/, '')}/`;
  return path.includes(value.startsWith('/') ? value : `/${value}`);
}

/** Strictly more or strictly less. */
const compare = (op: '<' | '>', n: number, amount: number) => (op === '<' ? n < amount : n > amount);

const anyKey = (counts: Record<string, number> | undefined, test: (key: string) => boolean) =>
  counts !== undefined && Object.keys(counts).some(test);

/**
 * Whether a conversation passes a mesh. `now` and `offset` (minutes) place the
 * time meshes; `found` is a text or `~` mesh's matches, or for `has:agents` the
 * ids that spawned sub-agents (null passes everything for a text or `~` mesh:
 * no search, a draft, or a failed one). An unknown cost passes no cost test,
 * either way, so a cost mesh turned over keeps it.
 */
export function passes(spec: MeshSpec, c: Sample, now: number, offset: number, found: Set<string> | null): boolean {
  let ok: boolean;
  // A meaning that has not been asked for (a draft, a failed search) holds nothing, turned over or not.
  if (spec.kind === 'near' && found === null) return true;
  // Drawn on another survey: it keeps nothing, turned over or not (it never quietly keeps something else).
  if (spec.kind === 'atlas' && spec.resurveyed) return false;
  switch (spec.kind) {
    case 'text': ok = found === null || found.has(c.id); break;
    case 'ws': ok = inWorkspace(spec.value, c.name, c.workspace); break;
    case 'via': ok = c.harness.toLowerCase().includes(spec.value); break;
    case 'by': ok = byMatches(c.vendor, spec.value); break;
    case 'model': ok = c.model.toLowerCase().includes(spec.value); break;
    case 'tag': ok = c.tags.some((t) => t.toLowerCase().includes(spec.value)); break;
    case 'when': ok = c.at >= now - spec.amount; break;
    case 'on': { const t = c.at + offset * 60_000; ok = c.at !== 0 && t >= spec.start && t < spec.end; break; }
    case 'cost': ok = c.cost !== null && compare(spec.op, c.cost, spec.amount); break;
    case 'tokens': ok = compare(spec.op, c.tokens, spec.amount); break;
    case 'turns': ok = compare(spec.op, c.turns, spec.amount); break;
    case 'is': ok = spec.value === 'subagent' ? c.kin === 'subagent' : (c.parent ?? '') === ''; break;
    case 'has': ok = spec.value === 'error' ? (c.errors ?? 0) > 0 : found?.has(c.id) === true; break;
    case 'tool': ok = anyKey(c.tools, (k) => k.toLowerCase().includes(spec.value)); break;
    case 'failed': ok = spec.value === '*' ? (c.errors ?? 0) > 0 : anyKey(c.toolErrors, (k) => k.toLowerCase().includes(spec.value)); break;
    case 'shell': ok = anyKey(c.toolTags, (k) => k.startsWith('shell:') && (spec.value === '*' || k.slice(6) === spec.value)); break;
    case 'branch': ok = (c.branch ?? '').toLowerCase().includes(spec.value); break;
    case 'agent': ok = c.kin === 'subagent' && (c.agent ?? '').toLowerCase().includes(spec.value); break;
    case 'at': ok = c.at !== 0 && inHours(c.at, offset, spec.from, spec.to); break;
    case 'dow': ok = c.at !== 0 && spec.days.includes(dowOf(c.at, offset)); break;
    case 'near': ok = found!.has(c.id); break;
    case 'atlas': ok = found === null || found.has(c.id); break;
  }
  return spec.negate ? !ok : ok;
}

// ---- Marks -----------------------------------------------------------------------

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

/** A mesh's mark: the harness for `via`, the vendor for `by`, else ''. */
export function markOf(spec: MeshSpec, harnesses?: ReadonlyMap<string, number>, vendors?: ReadonlyMap<string, number>): string {
  if (spec.kind === 'via') return harnessFor(spec.value, harnesses);
  if (spec.kind === 'by') return vendorFor(spec.value, vendors);
  return '';
}
