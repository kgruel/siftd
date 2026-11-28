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
// A leading "-" turns any of them over: it keeps what it would have held.
import { dayKey } from './format';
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

// ---- The grammar --------------------------------------------------------------

export type MeshSpec = { negate: boolean } & (
  /** `odd`: it looks like a filter that did not parse; it still searches the words. */
  | { kind: 'text'; value: string; odd: boolean }
  | { kind: 'ws' | 'model' | 'tag' | 'via' | 'by'; value: string }
  | { kind: 'when'; value: string; amount: number }
  | { kind: 'on'; value: string; unit: Period; key: string; start: number; end: number }
  | { kind: 'cost' | 'tokens' | 'turns'; value: string; op: '<' | '>'; amount: number }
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

const OURS = new Set(['ws', 'workspace', 'in', 'via', 'harness', 'by', 'model', 'tag', 'on', 'when', 'since', 'last', 'cost', 'tokens', 'turns']);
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
  if (/^\$(?:[<>].*)?$/.test(w) || /^[<>]=?[$\d]/.test(w)) return true;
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
};

/** How a mesh reads on its nameplate. */
export function describe(spec: MeshSpec): { kind: string; value: string } {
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

/**
 * Whether a conversation passes a mesh. `now` and `offset` (minutes) place the
 * time meshes; `found` is a text mesh's matches (null passes everything: no
 * search, or a failed one). An unknown cost passes no cost test, either way, so
 * a cost mesh turned over keeps it.
 */
export function passes(spec: MeshSpec, c: Sample, now: number, offset: number, found: Set<string> | null): boolean {
  let ok: boolean;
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
