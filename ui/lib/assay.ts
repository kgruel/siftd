import type { Result, Sources } from '../app.contract.d.ts';
import { oreOf, sifted, splitStack, type Conversation } from './corpus';
import { daysOf, isoWeek, PAGE_DAYS, rangeFacts, rangeToken, hitDays, type Days, type Dot } from './days';
import { dayToken, dialOf, hitDial, hourToken, weekdayName, type Dial } from './dial';
import { KIND_HATCH, ledger, weigh as weighUsage, type Economy, type Usage } from './economy';
import { compact, dollars } from './format';
import { toRow } from './list';
import { HARNESS_MARKS, VENDOR_MARKS, harnessMark, vendorMark, vendorOf } from './marks';
import { parseMesh } from './mesh';
import { plates } from './plates';
import { CARD_DAYS, CARD_W, type CardData, type Lead } from './plates/card';
import { CROP, onFigure } from './plates/frame';
import { ONE_H, oneGeo } from './plates/one';
import { DIAL_SIZE, dialGeometry } from './plates/time';
import { PAD, WIDE } from './table';

type Assay = Result<'assay'>;
type Figure = Assay['beside'][number];
type Named = Assay['projects'][number];
type Spot = Assay['hours'][number];
type ToolRow = Assay['tools'][number];

/** What the page counts by. */
export type Weigh = 'count' | 'tokens' | 'cost';

export interface Options {
  /** The committed stack, tokens joined by `|`. */
  stack: string;
  /** What is being typed: part of what was sifted, so a draft and a commit are not the same sift. */
  draft?: string;
  weigh: string;
  epoch: number;
  offset: number;
  /** The viewport's width in CSS px. */
  width: number;
  /** What the filters would keep and is set aside (`setAside`). */
  aside?: readonly Conversation[];
}

const DAY = 86_400_000;
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
const WEEKDAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
const LABS = ['anthropic', 'openai', 'google'];

const asked = (weigh: string): Weigh => (weigh === 'tokens' || weigh === 'count' ? weigh : 'cost');
const thousands = (n: number) => Math.round(n).toLocaleString('en-US');
const noun = (n: number, one: string, many: string) => `${thousands(n)} ${n === 1 ? one : many}`;
const conversations = (n: number) => noun(n, 'conversation', 'conversations');
const two = (n: number) => String(n).padStart(2, '0');
const sum = (xs: Iterable<number>) => { let n = 0; for (const x of xs) n += x; return n; };
const bump = <K>(m: Map<K, number>, k: K, n: number) => m.set(k, (m.get(k) ?? 0) + n);
const cmpName = (a: string, b: string) => (a < b ? -1 : a > b ? 1 : 0);
const safe = (token: string, name: string) => (name.includes('|') ? '' : token);
const known = (table: Record<string, unknown>, key: string) => (Object.hasOwn(table, key) ? key : 'unknown');
const callsOf = (c: Conversation) => sum(Object.values(c.tools ?? {}));

function measureOf(c: Conversation, weigh: Weigh): number {
  return weigh === 'tokens' ? c.tokens : weigh === 'cost' ? (c.cost ?? 0) : 1;
}

/** An amount of what the page counts by, as it is written: "38", "2.1B", "$973.40". */
export function amount(weigh: Weigh, v: number): string {
  return weigh === 'tokens' ? compact(v) : weigh === 'cost' ? dollars(v) : thousands(v);
}
const measureName = (weigh: Weigh) => (weigh === 'tokens' ? 'tokens' : weigh === 'cost' ? 'cost' : 'conversations');
/** The same where a mark's size stands for it. */
const sizeName = (weigh: Weigh) => (weigh === 'count' ? 'number of conversations' : measureName(weigh));
/** The same with its noun, for a sentence: "$973.40", "2.1B tokens", "38 conversations". */
const amountSaid = (weigh: Weigh, v: number) => (weigh === 'cost' ? dollars(v) : weigh === 'tokens' ? `${compact(v)} tokens` : conversations(v));
const share = (s: number) => (s > 0 && s < 0.005 ? '<1%' : `${Math.round(s * 100)}%`);
/** A share to a tenth, and never 0% or 100% for what is only near it. */
const nearly = (s: number) => (s >= 1 ? '100%' : s <= 0 ? '0%' : `${Math.min(99.9, Math.max(0.1, s * 100)).toFixed(1)}%`);

const localDay = (at: number, offset: number) => Math.floor((at + offset * 60_000) / DAY);
function dayText(day: number, year = true): string {
  const d = new Date(day * DAY);
  return `${d.getUTCDate()} ${MONTHS[d.getUTCMonth()]}${year ? ` ${d.getUTCFullYear()}` : ''}`;
}

/** "7 – 28 Nov 2026", "28 Oct – 3 Nov 2026", "28 Dec 2025 – 3 Jan 2026", "17 Nov 2026". */
export function spanText(first: number, last: number): string {
  if (first === last) return dayText(first);
  const a = new Date(first * DAY), b = new Date(last * DAY);
  if (a.getUTCFullYear() !== b.getUTCFullYear()) return `${dayText(first)} – ${dayText(last)}`;
  if (a.getUTCMonth() !== b.getUTCMonth()) return `${dayText(first, false)} – ${dayText(last)}`;
  return `${a.getUTCDate()} – ${dayText(last)}`;
}

/** The first and the last local day of them, or null of none. */
function reach(list: readonly Conversation[], offset: number): { first: number; last: number } | null {
  let first = Infinity, last = -Infinity;
  for (const c of list) { const d = localDay(c.at, offset); first = Math.min(first, d); last = Math.max(last, d); }
  return list.length === 0 ? null : { first, last };
}

/** The width between a section's edge line and its content, and between two things side by side in it. */
const SLAB_BORDER = 1;
export const GAP = 44;

/** The page's measures: `fullW` a section's width, `figW` what stands inside its edge line and its figures' corner marks. */
export interface Measures { wide: boolean; fullW: number; figW: number }

export function measures(width: number): Measures {
  const wide = width >= WIDE;
  const fullW = Math.floor(wide ? width - 2 * PAD : Math.max(240, width - 32));
  return { wide, fullW, figW: fullW - 2 * SLAB_BORDER - 2 * CROP };
}

/** The tags siftd puts on what it sets aside, one a conversation at most: the page counts the rest, and says what these are and cost. */
const ASIDE: readonly { tag: string; one: string; many: string }[] = [
  { tag: 'siftd:warmup', one: 'warm-up', many: 'warm-ups' },
  { tag: 'siftd:suggestion', one: 'guess at your next prompt', many: 'guesses at your next prompt' },
  { tag: 'siftd:unanswered', one: 'prompt no model answered', many: 'prompts no model answered' },
];

/** What the filters keep, and what of it is set aside; a filter that asks for one of those tags keeps its conversations in. */
export function setAside(sift: readonly Conversation[], stack: string): { kept: readonly Conversation[]; aside: readonly Conversation[] } {
  const wanted = splitStack(stack).map(parseMesh).filter((m) => m.kind === 'tag' && !m.negate).map((m) => (m as { value: string }).value);
  const tags = ASIDE.map((a) => a.tag).filter((tag) => !wanted.some((w) => tag.includes(w)));
  const isAside = (c: Conversation) => c.tags.length > 0 && tags.some((tag) => c.tags.includes(tag));
  const aside = sift.filter(isAside);
  return { kept: aside.length === 0 ? sift : sift.filter((c) => !isAside(c)), aside };
}

/** How many are set aside and what they cost, and how many of each kind. */
function asideOf(aside: readonly Conversation[]): Pick<Assay, 'aside' | 'asideSaid'> {
  const priced = aside.filter((c) => c.cost !== null);
  const kinds = ASIDE.map((a) => ({ ...a, n: aside.filter((c) => c.tags.includes(a.tag)).length })).filter((k) => k.n > 0);
  return {
    asideSaid: aside.length === 0 ? '' : `${thousands(aside.length)} set aside and not counted${priced.length === 0 ? '' : `, ${dollars(sum(priced.map((c) => c.cost!)))} at API prices`}`,
    aside: kinds.map(({ tag, one, many, n }) => ({ label: n === 1 ? one : many, value: thousands(n), token: `tag:${tag}` })),
  };
}

/** What the page counts by: what was asked for, or the next thing recorded when none of these conversations has it. */
export function countedBy(want: Weigh, kept: readonly Conversation[]): Weigh {
  const by = want === 'cost' && !kept.some((c) => (c.cost ?? 0) > 0) ? 'tokens' : want;
  return by === 'tokens' && !kept.some((c) => c.tokens > 0) ? 'count' : by;
}

const usagesOf = (kept: readonly Conversation[]): Usage[] => kept.map((c) => c.usage ?? null).filter((u): u is Usage => u !== null);

const TITLES: Record<Weigh, string> = { cost: 'What it cost', tokens: 'What it used', count: 'How many there were' };
const UNITS: Record<Weigh, string> = { cost: 'at API prices', tokens: 'tokens', count: 'conversations' };

const savedSaid = (e: Economy) =>
  e.dividend === null || Math.abs(e.dividend) < 0.005 ? '' : e.dividend > 0 ? `Caching saved ${dollars(e.dividend)}.` : `Caching cost ${dollars(-e.dividend)} more than it saved.`;

const costOf = (kept: readonly Conversation[]) => (kept.some((c) => c.cost !== null) ? dollars(sum(kept.map((c) => c.cost ?? 0))) : '–');

/** What the page leads with: the total of what it counts by, and what caching saved beside a cost. */
export function leadOf(kept: readonly Conversation[], e: Economy, by: Weigh): Lead {
  return { title: TITLES[by], figure: by === 'cost' ? costOf(kept) : amount(by, sum(kept.map((c) => measureOf(c, by)))), unit: UNITS[by], saved: savedSaid(e) };
}

/** Why the page leads with something other than what was asked for, or ''. */
function whyNot(kept: readonly Conversation[], want: Weigh, by: Weigh): string {
  if (want === by) return '';
  const free = kept.some((c) => c.cost !== null);
  const lacks = by === 'count' ? (want === 'cost' ? 'No tokens and no price were recorded' : 'No tokens were recorded') : free ? 'All of it is free at API prices' : 'None of it has a known price';
  return `${lacks}, so the page counts ${measureName(by)}.`;
}

/** How much of it has a known price, by tokens; '' when that says nothing. */
export const coverageOf = (e: Economy): string =>
  e.tokens <= 0 || e.paid === null ? '' : e.unpriced.tokens === 0 ? 'Every token has a known price' : `${nearly(e.pricedShare)} of the tokens have a known price`;

function unpricedSaid(kept: readonly Conversation[], e: Economy): string {
  const said = coverageOf(e), none = kept.filter((c) => c.cost === null);
  if (said === '') return '';
  if (none.length === 0) return `${said}.`;
  const empty = none.filter((c) => c.tokens === 0).length;
  const why = empty === 0 ? '' : empty === none.length ? `, and recorded no tokens` : `; ${thousands(empty)} of those recorded no tokens`;
  return `${said}. ${conversations(none.length)} ${none.length === 1 ? 'has' : 'have'} none${why}.`;
}

const daysWorked = (kept: readonly Conversation[], offset: number) => new Set(kept.map((c) => localDay(c.at, offset))).size;

function besideOf(kept: readonly Conversation[], by: Weigh, offset: number): Figure[] {
  const days = daysWorked(kept, offset);
  const all: [Weigh | '', Figure][] = [
    ['cost', { label: 'at API prices', value: costOf(kept), token: '' }],
    ['tokens', { label: 'tokens', value: compact(sum(kept.map((c) => c.tokens))), token: '' }],
    ['count', { label: kept.length === 1 ? 'conversation' : 'conversations', value: thousands(kept.length), token: '' }],
    ['', { label: days === 1 ? 'day worked' : 'days worked', value: thousands(days), token: '' }],
  ];
  return all.filter(([w, f]) => w !== by && f.value !== '–').map(([, f]) => f);
}

/** The calendar's height: a longer span's rows beside the dial and its keys, and in a window too narrow for the two; a page of weeks. */
const CALENDAR_H = 600, CALENDAR_H_NARROW = 700, PAGE_H = 400;
/** In a narrow window with this much room the dial is smaller, and its keys stand beside it. */
const BESIDE = 632, DIAL_BESIDE = 280;
/** The room the dial's keys take in a column of their own, and a month's name beside a page of weeks. */
const KEYS_W = 320, MONTH_W = 36;

const dayRecords = (kept: readonly Conversation[], weigh: Weigh) =>
  kept.map((c) => ({ start: c.at / 1000, weight: measureOf(c, weigh), lab: c.vendor, priced: c.cost !== null }));

export function daysPlate(kept: readonly Conversation[], weigh: Weigh, offset: number, m: Measures): { days: Days; width: number } {
  const span = reach(kept, offset);
  const page = span === null || span.last - span.first + 1 <= PAGE_DAYS;
  const beside = DIAL_SIZE + 2 * CROP + GAP, room = !m.wide ? m.figW : m.figW - beside - (page ? KEYS_W + GAP : 0);
  const days = daysOf(dayRecords(kept, weigh), { utcOffset: offset, width: page ? room - MONTH_W : room, height: page ? PAGE_H : m.wide ? CALENDAR_H : CALENDAR_H_NARROW, labs: LABS, ore: oreOf });
  return { days, width: Math.min(room, Math.ceil(days.width + (page ? MONTH_W : 0))) };
}

/**
 * How the calendar, the dial and the dial's keys lie together, so that none leaves a hole beside another: a `page` of
 * weeks is the first of three columns; a `tall` calendar has the two under one another beside it, a `short` one has the
 * keys under itself. In a narrow window the dial and its keys lie under it, `beside` one another or in a `stack`.
 */
export const whenFormOf = (m: Measures, days: Days): 'page' | 'tall' | 'short' | 'beside' | 'stack' =>
  !m.wide ? (m.figW >= BESIDE ? 'beside' : 'stack') : days.form === 'page' ? 'page' : days.height >= DIAL_SIZE + 2 * CROP ? 'tall' : 'short';

const daySaid = (d: Dot, weigh: Weigh) => {
  const date = new Date(d.day * DAY);
  return `${WEEKDAYS[(date.getUTCDay() + 6) % 7]} ${dayText(d.day)}: ${weigh === 'count' ? '' : `${amountSaid(weigh, d.weight)}, `}${conversations(d.count)}`;
};

function daySpots(days: Days): Spot[] {
  const said = (kind: string, text: string, token: string) =>
    kind === 'weekday' ? `Every ${weekdayName(WEEKDAYS.findIndex((d) => d.toLowerCase() === token.slice(4)))}. Filter by it.` : kind === 'week' ? `Week ${text}. Filter by it.` : `${kind === 'month' ? `${text} ${token.slice(3, 7)}` : text}. Filter by it.`;
  return days.labels
    .filter((l) => l.text !== '')
    .map((l) => ({ key: `${l.kind}-${l.token}`, kind: l.kind, text: l.text, token: l.token, x: l.x, y: l.y, said: said(l.kind, l.text, l.token) }));
}

function weeksOf(days: Days, weigh: Weigh): Assay['weeks'] {
  const by = new Map<string, Dot[]>();
  for (const d of days.dots) {
    if (!d.inSpan || d.count === 0) continue;
    const monday = d.day - ((((d.day + 3) % 7) + 7) % 7);
    const w = isoWeek(monday);
    const key = `${w.year}-W${two(w.week)}`;
    const list = by.get(key) ?? [];
    list.push(d);
    by.set(key, list);
  }
  return [...by.entries()].sort((a, b) => cmpName(a[0], b[0])).map(([key, list]) => {
    const monday = list[0]!.day - ((((list[0]!.day + 3) % 7) + 7) % 7);
    const count = sum(list.map((d) => d.count));
    return {
      key,
      label: `Week of ${dayText(monday, false)}`,
      token: `on:${key}`,
      value: weigh === 'count' ? conversations(count) : `${amount(weigh, sum(list.map((d) => d.weight)))} · ${conversations(count)}`,
      days: list.map((d) => ({ key: d.key, kind: 'day', text: String(d.dom), token: d.mesh, x: d.x, y: d.y, said: `${daySaid(d, weigh)}. Filter by it.` })),
    };
  });
}

function dialPlate(kept: readonly Conversation[], weigh: Weigh, offset: number): Dial {
  return dialOf(kept.map((c) => ({ start: c.at / 1000, weight: measureOf(c, weigh), lab: c.vendor })), offset, LABS);
}

const hourSaid = (hour: number, weigh: Weigh, v: number) => `${two(hour)}:00 to ${two((hour + 1) % 24)}:00: ${amountSaid(weigh, v)}`;

function hourSpots(dial: Dial, weigh: Weigh): { hours: Spot[]; weekdays: Spot[] } {
  const byDay = new Array<number>(7).fill(0);
  for (const cell of dial.cells) byDay[cell.day]! += cell.weight;
  const hours = dial.rim.map((bar) => ({
    key: `h${bar.hour}`, kind: 'hour', text: two(bar.hour), token: hourToken(bar.hour), x: 0, y: bar.length,
    said: `${hourSaid(bar.hour, weigh, bar.weight)}. Filter by it.`,
  }));
  const weekdays = byDay.map((w, d) => ({
    key: `d${d}`, kind: 'weekday', text: WEEKDAYS[d]!, token: dayToken(d), x: 0, y: 0,
    said: `${weekdayName(d)}s: ${amountSaid(weigh, w)}. Filter by it.`,
  }));
  return { hours, weekdays };
}

function whenFacts(days: Days, dial: Dial, weigh: Weigh): Figure[] {
  const top = days.facts.heaviest, day = top === null ? null : days.dots.find((d) => d.key === top.key)!;
  return [
    { label: 'most in a day', value: day === null ? '–' : `${amount(weigh, day.weight)} on ${dayText(day.day)}`, token: day?.mesh ?? '' },
    { label: 'longest streak', value: noun(days.facts.longestRun, 'day', 'days'), token: '' },
    { label: 'busiest hour', value: dial.facts.busiest || '–', token: dial.busiest === null ? '' : hourToken(dial.busiest) },
    { label: 'after 21:00', value: dial.total > 0 ? share(dial.nightShare) : '–', token: dial.total > 0 ? 'at:21-03' : '' },
  ];
}


function strip(list: readonly Conversation[], first: number, last: number, slots: number, weigh: Weigh, offset: number): number[] {
  const span = Math.max(1, last - first + 1);
  const n = Math.max(1, Math.min(slots, span));
  const out = new Array<number>(n).fill(0);
  for (const c of list) out[Math.min(n - 1, Math.max(0, Math.floor(((localDay(c.at, offset) - first) * n) / span)))]! += measureOf(c, weigh);
  const top = Math.max(0, ...out);
  return out.map((v) => (v <= 0 || top <= 0 ? 0 : Math.max(1, Math.min(4, Math.ceil((4 * v) / top)))));
}

/** The names among them, the one with the most first (of conversations, or of `measure`). */
function most(list: readonly Conversation[], key: (c: Conversation) => string, measure: (c: Conversation) => number = () => 1): string[] {
  const m = new Map<string, number>();
  for (const c of list) bump(m, key(c), measure(c));
  return [...m.entries()].sort((a, b) => b[1] - a[1] || cmpName(a[0], b[0])).map(([k]) => k);
}

/** What a list says of one of its groups beyond its figures. */
type Dress = (name: string, list: readonly Conversation[]) => Partial<Named> & { token: string };

/** The kept in groups, the one with the most of what the page counts by first. A conversation may be in several (its tags). */
function namedOf(kept: readonly Conversation[], keys: (c: Conversation) => readonly string[], weigh: Weigh, dress: Dress): Named[] {
  const groups = new Map<string, Conversation[]>();
  for (const c of kept) for (const k of keys(c)) { const g = groups.get(k); if (g) g.push(c); else groups.set(k, [c]); }
  const total = sum(kept.map((c) => measureOf(c, weigh)));
  const ranked = [...groups].map(([key, list]) => ({ key, list, m: sum(list.map((c) => measureOf(c, weigh))) }))
    .sort((a, b) => b.m - a.m || b.list.length - a.list.length || cmpName(a.key, b.key));
  const top = ranked[0]?.m ?? 0;
  return ranked.map(({ key, list, m }) => {
    const calls = sum(list.map(callsOf)), failed = sum(list.map((c) => c.errors ?? 0));
    const row: Named = {
      key, name: key, title: '', mark: '', marks: [], ore: '', dots: [], said: '', with: '', withToken: '',
      share: top > 0 ? m / top : 0,
      of: share(total > 0 ? m / total : 0),
      cost: costOf(list),
      tokens: compact(sum(list.map((c) => c.tokens))),
      count: thousands(list.length),
      failed: calls > 0 ? nearly(failed / calls) : '–',
      ...dress(key, list),
    };
    const figure = weigh === 'count' ? '' : `${weigh === 'cost' && row.cost === '–' ? 'no known price' : amountSaid(weigh, m)}, `;
    row.said = `${row.name}: ${figure}${conversations(list.length)}. ${row.token === '' ? '' : 'Filter by it.'}`.trim();
    return row;
  });
}

const projectsOf = (kept: readonly Conversation[], weigh: Weigh, offset: number): Named[] => {
  const span = reach(kept, offset);
  return namedOf(kept, (c) => [c.name], weigh, (name, list) => {
    const model = most(list, (c) => c.model, (c) => measureOf(c, weigh))[0]!;
    return {
      token: safe(`ws:${name}`, name),
      title: most(list, (c) => c.workspace)[0] ?? '',
      marks: most(list, (c) => c.harness).slice(0, 3).map((h) => known(HARNESS_MARKS, h)),
      ore: oreOf(most(list, (c) => c.vendor)[0] ?? 'unknown'),
      dots: strip(list, span!.first, span!.last, 24, weigh, offset),
      mark: known(VENDOR_MARKS, vendorOf(model)), with: model, withToken: safe(`model:${model.toLowerCase()}`, model),
    };
  });
};

const modelsOf = (kept: readonly Conversation[], weigh: Weigh): Named[] =>
  namedOf(kept, (c) => [c.model], weigh, (model, list) => {
    const lab = most(list, (c) => c.vendor)[0]!;
    return { token: safe(`model:${model.toLowerCase()}`, model), mark: known(VENDOR_MARKS, lab), ore: oreOf(lab), title: `${model}, ${vendorMark(lab).name}` };
  });

const harnessesOf = (kept: readonly Conversation[], weigh: Weigh): Named[] =>
  namedOf(kept, (c) => [c.harness], weigh, (h) => ({ token: `via:${h}`, name: Object.hasOwn(HARNESS_MARKS, h) ? harnessMark(h).name : h, mark: known(HARNESS_MARKS, h), ore: 'ink' }));

/** The tags a person put on: siftd's own say how it treats a conversation, not what it is about. */
const tagsOf = (kept: readonly Conversation[], weigh: Weigh): Named[] =>
  namedOf(kept, (c) => c.tags.filter((t) => !t.startsWith('siftd:')), weigh, (tag) => ({ token: safe(`tag:${tag}`, tag) }));

/** The labs, which name the colours of the calendar and the dial; not one with none of what the page counts by, which draws nothing. */
const labsOf = (kept: readonly Conversation[], weigh: Weigh): Named[] =>
  namedOf(kept, (c) => [c.vendor], weigh, (lab) => ({ token: `by:${lab}`, name: vendorMark(lab).name, mark: known(VENDOR_MARKS, lab), ore: oreOf(lab) })).filter((l) => l.share > 0);


/** The conversations with the most of what the page counts by; counting conversations, the longest. */
function costliestOf(kept: readonly Conversation[], weigh: Weigh, epoch: number, offset: number): Pick<Assay, 'costliest' | 'costliestTitle'> {
  const m = (c: Conversation) => (weigh === 'count' ? c.turns : measureOf(c, weigh));
  const order = (a: Conversation, b: Conversation) => m(b) - m(a) || b.tokens - a.tokens || cmpName(a.id, b.id);
  return {
    costliestTitle: weigh === 'cost' ? 'costliest conversations' : weigh === 'tokens' ? 'conversations with the most tokens' : 'longest conversations',
    costliest: [...kept].sort(order).slice(0, 6).map((c) => toRow(c, epoch, offset)),
  };
}


interface ToolTally { calls: number; errors: number; byModel: Map<string, number> }

/** A tool failing at over twice the usual rate, in calls enough to say so. */
const LOUD = { calls: 20, failed: 3, times: 2 } as const;
/** The tools shown: those with the most failures, then the loud ones, up to so many. */
const TOOLS = { first: 10, most: 12 } as const;

function toolsOf(kept: readonly Conversation[]): Pick<Assay, 'calls' | 'failed' | 'failRate' | 'usual' | 'tools' | 'shells'> {
  const tools = new Map<string, ToolTally>();
  const shells = new Map<string, number>();
  const tally = (name: string) => {
    let t = tools.get(name);
    if (!t) { t = { calls: 0, errors: 0, byModel: new Map() }; tools.set(name, t); }
    return t;
  };
  for (const c of kept) {
    for (const [name, n] of Object.entries(c.tools ?? {})) tally(name).calls += n;
    for (const [name, n] of Object.entries(c.toolErrors ?? {})) {
      const t = tally(name);
      // A failure of a call that was not counted is still a call.
      if (!c.tools?.[name]) t.calls += n;
      t.errors += n;
      bump(t.byModel, c.model, n);
    }
    for (const [tag, n] of Object.entries(c.toolTags ?? {})) if (tag.startsWith('shell:')) bump(shells, tag, n);
  }
  const calls = sum([...tools.values()].map((t) => t.calls)), failed = sum([...tools.values()].map((t) => t.errors));
  const usual = calls > 0 ? failed / calls : 0;
  const rateOf = (t: ToolTally) => (t.calls > 0 ? Math.min(1, t.errors / t.calls) : 0);
  const loud = (t: ToolTally) => t.calls >= LOUD.calls && t.errors >= LOUD.failed && usual > 0 && rateOf(t) > LOUD.times * usual;
  const ranked = [...tools].sort((a, b) => b[1].errors - a[1].errors || b[1].calls - a[1].calls || cmpName(a[0], b[0]));
  const shown = ranked.filter(([, t], i) => i < TOOLS.first || loud(t)).slice(0, TOOLS.most);
  // The bars' length is the rate; the scale runs to the highest that is worth the name.
  const scale = Math.max(4 * usual, ...shown.filter(([, t]) => loud(t)).map(([, t]) => rateOf(t)), 0);
  const rows: ToolRow[] = shown.map(([name, t]) => {
    const [model, n] = [...t.byModel].sort((a, b) => b[1] - a[1] || cmpName(a[0], b[0]))[0] ?? ['', 0];
    const times = usual > 0 ? rateOf(t) / usual : 0;
    return {
      name, token: safe(`tool:${name.toLowerCase()}`, name), failToken: t.errors > 0 ? safe(`failed:${name.toLowerCase()}`, name) : '',
      calls: thousands(t.calls), failed: t.errors > 0 ? thousands(t.errors) : '0', rate: t.errors > 0 ? nearly(rateOf(t)) : '–',
      share: scale > 0 ? Math.min(1, rateOf(t) / scale) : 0,
      loud: loud(t),
      over: loud(t) ? `${times >= 10 ? Math.round(times) : times.toFixed(1)} times the usual` : '',
      most: loud(t) && 2 * n >= t.errors ? `${n < t.errors ? thousands(n) : 'all'} with ${model}` : '',
      mostToken: loud(t) && 2 * n >= t.errors ? safe(`model:${model.toLowerCase()}`, model) : '',
    };
  });
  const shellTop = Math.max(0, ...shells.values());
  return {
    calls: thousands(calls), failed: thousands(failed), failRate: calls > 0 ? nearly(usual) : '',
    usual: scale > 0 ? usual / scale : 0,
    tools: rows,
    shells: [...shells].sort((a, b) => b[1] - a[1] || cmpName(a[0], b[0]))
      .map(([tag, n]) => ({ label: tag.slice('shell:'.length), token: safe(tag, tag), value: thousands(n), share: shellTop > 0 ? n / shellTop : 0 })),
  };
}


const kindsOf = (e: Economy): Assay['kinds'] => e.kinds.filter((k) => k.tokens > 0).map((k) => ({
  key: k.key, label: k.label, hatch: KIND_HATCH[k.key],
  tokens: compact(k.tokens), share: nearly(k.tokenShare),
  dollars: k.dollars === null ? '–' : dollars(k.dollars), dollarShare: k.dollarShare === null ? '–' : nearly(k.dollarShare),
}));

function savedOf(e: Economy): Pick<Assay, 'sum' | 'cached' | 'priced' | 'kinds' | 'savedNotes'> {
  const cached = e.input > 0 && e.cacheRead === 0 ? 'None of the input was read from a cache.' : e.input > 0 ? `${nearly(e.hitShare)} of the input was read from the cache, which is charged at a fraction of the input price.` : '';
  const sumOf = (): Figure[] => (e.paid === null || e.dividend === null || e.full === null || Math.abs(e.dividend) < 0.005 ? [] : [
    { label: 'cost', value: dollars(e.paid), token: '' },
    { label: e.dividend > 0 ? 'saved by caching' : 'more for caching than it saved', value: dollars(Math.abs(e.dividend)), token: e.dividend > 0 ? '+' : '−' },
    { label: 'the same tokens at full price', value: dollars(e.full), token: '=' },
  ]);
  const notes: string[] = [];
  if (e.paid !== null) notes.push('“At API prices” is the tokens at list price. It is not what you were billed.');
  if (e.write1h > 0 && e.paid !== null) notes.push('One-hour cache writes are priced here at the five-minute rate, so the cost reads a little low and the saving a little high.');
  if (e.unpriced.tokens > 0 && e.paid !== null) notes.push(`The dashed end is ${compact(e.unpriced.tokens)} tokens with no known price: in the tokens, in no cost.`);
  if (e.reasoning > 0) notes.push(`${compact(e.reasoning)} of the output is known to be reasoning. Only Codex CLI says; elsewhere it is counted as output and not told apart.`);
  return { sum: sumOf(), cached: e.paid === null && e.tokens > 0 ? `Nothing here has a known price, so what caching saved is not known. ${cached}`.trim() : cached, priced: e.paid !== null, kinds: kindsOf(e), savedNotes: notes };
}


function cardOf(kept: readonly Conversation[], e: Economy, weigh: Weigh, dial: Dial, now: Date, stack: string, offset: number): CardData {
  const span = reach(kept, offset)!;
  const filters = splitStack(stack), calls = sum(kept.map(callsOf)), facts = dial.facts;
  return {
    scope: filters.length === 0 ? 'every conversation' : filters.length === 1 ? 'under one filter' : `under ${filters.length} filters`,
    filters: filters.join('  '),
    span: spanText(span.first, span.last),
    issued: `${now.getUTCDate()} ${MONTHS[now.getUTCMonth()]} ${now.getUTCFullYear()}`,
    lead: leadOf(kept, e, weigh),
    coverage: coverageOf(e),
    figures: [
      ...besideOf(kept, weigh, offset).map((f): [string, string] => [f.label, f.value]),
      ['input from cache', e.input > 0 ? nearly(e.hitShare) : '–'],
      ['first start', facts.rises || '–'],
      ['last start', facts.sets || '–'],
      ['busiest hour', facts.busiest || '–'],
      ['failed calls', calls > 0 ? nearly(sum(kept.map((c) => c.errors ?? 0)) / calls) : '–'],
    ],
    rule: ledger(e, CARD_W).rule,
    dial,
    days: daysOf(dayRecords(kept, weigh), { utcOffset: offset, width: CARD_DAYS.w, height: CARD_DAYS.h, form: 'bands', ore: oreOf }),
    cost: weigh === 'cost',
    labs: labsOf(kept, 'count').map((l) => ({ key: l.key, name: l.name, count: Number(l.count.replaceAll(',', '')) })),
  };
}

/** Everything the page shows, and the plates' geometry kept under the answer's `seq`. `kept` is what the filters keep. */
export function assayOf(kept: readonly Conversation[], opts: Options): Assay {
  const { offset, epoch, stack } = opts;
  const want = asked(opts.weigh), weigh = countedBy(want, kept);
  const m = measures(opts.width);
  const e = weighUsage(usagesOf(kept));
  const lead = leadOf(kept, e, weigh);
  const span = reach(kept, offset);
  const now = new Date(epoch + offset * 60_000);

  const daysP = daysPlate(kept, weigh, offset, m);
  const dialSize = m.wide ? DIAL_SIZE : m.figW >= BESIDE ? DIAL_BESIDE : Math.min(DIAL_SIZE, m.figW);
  const dial = dialPlate(kept, weigh, offset);
  const hollow = weigh === 'cost' && daysP.days.dots.some((d) => d.inSpan && d.count > 0 && d.weight <= 0);

  const oneW = m.wide ? Math.floor((m.figW - GAP) * 0.6) : m.figW;
  const tools = toolsOf(kept);
  const seq = plates.put(`${stack}\u0000${(opts.draft ?? '').trim()}\u0000${m.fullW}`, weigh, {
    one: oneGeo(e, oneW, weigh), days: daysP.days, dial, dialSize, cost: weigh === 'cost',
    card: () => cardOf(kept, e, weigh, dial, now, stack, offset),
  });

  return {
    ready: true,
    seq,
    weigh,
    count: kept.length,
    span: span === null ? '' : spanText(span.first, span.last),
    crop: CROP,
    fullW: m.fullW,

    title: lead.title,
    figure: lead.figure,
    unit: lead.unit,
    why: whyNot(kept, want, weigh),
    saved: lead.saved,
    coverage: unpricedSaid(kept, e),
    beside: besideOf(kept, weigh, offset),
    ...asideOf(opts.aside ?? []),

    whenForm: whenFormOf(m, daysP.days),
    daysW: daysP.width + 2 * CROP,
    daysH: Math.max(40, Math.ceil(daysP.days.height)) + 2 * CROP,
    daysSentence: `${daysP.days.sentence}. Each dot is a day, its area the ${sizeName(weigh)}, its colour the lab with two thirds of it or more.${hollow ? ' A dashed ring is a day with no known price.' : ''}`,
    mixed: daysP.days.dots.some((d) => d.weight > 0 && d.ore === null),
    hollow,
    daySpots: daySpots(daysP.days),
    weeks: weeksOf(daysP.days, weigh),
    labs: labsOf(kept, weigh),
    dialSize: dialSize + 2 * CROP,
    dialSentence: `${dial.sentence} The outer bars are the ${sizeName(weigh)} by hour, by lab; the rings are the week, Monday innermost.`,
    whenFacts: whenFacts(daysP.days, dial, weigh),
    ...hourSpots(dial, weigh),

    projects: projectsOf(kept, weigh, offset),
    projectCount: new Set(kept.filter((c) => c.workspace !== '').map((c) => c.name)).size,
    models: modelsOf(kept, weigh),
    harnesses: harnessesOf(kept, weigh),
    tags: tagsOf(kept, weigh),
    ...costliestOf(kept, weigh, epoch, offset),

    ...tools,
    codex: kept.some((c) => c.harness === 'codex_cli') ? 'Codex CLI does not record failed calls, so its own are counted as if none did.' : '',

    oneW: oneW + 2 * CROP,
    oneH: ONE_H + 2 * CROP,
    ...savedOf(e),
  };
}

export const assay: Sources['assay'] = async ([stack, draft, weigh, width, offset, epoch]) => {
  const { kept, aside } = setAside((await sifted(stack, draft, epoch, offset)).kept, stack);
  return assayOf(kept, { stack, draft, weigh, epoch, offset, width, aside });
};

type AimResult = Result<'plateAim'>;
const nothing: AimResult = { key: '', token: '', caption: '' };
const press = (said: string) => `${said}. Press to filter by it.`;

/** The calendar under the pointer, and a dragged run: the day's filter, or the run's, and what it holds. */
function dayAim(px: number, py: number, x0: number, y0: number, down: boolean, seq: number): AimResult {
  const kept = plates.get(seq);
  if (!kept) return nothing;
  const days = kept.data.days;
  const weigh = asked(kept.basis);
  const at = px >= 0 ? hitDays(days, px, py) : null;
  const from = down && x0 >= 0 ? hitDays(days, x0, y0) : null;
  if (from !== null) {
    const to = at ?? from;
    const r = rangeFacts(days.dots, from, to);
    return {
      key: to, token: rangeToken(from, to),
      caption: `${noun(r.days, 'day', 'days')}: ${weigh === 'count' ? '' : `${amountSaid(weigh, r.weight)}, `}${conversations(r.count)}. Let go to filter by ${r.days === 1 ? 'it' : 'them'}.`,
    };
  }
  if (at === null) return nothing;
  const dot = days.dots.find((d) => d.key === at)!;
  return { key: at, token: dot.count > 0 ? dot.mesh : '', caption: dot.count > 0 ? press(daySaid(dot, weigh)) : `${dayText(dot.day)}: nothing.` };
}

/** The dial under the pointer, or its key with the focus: the rim is an hour (`at:22`), a ring is a weekday (`dow:mon`). */
function dialAim(px: number, py: number, focus: string, seq: number): AimResult {
  const kept = plates.get(seq);
  if (!kept) return nothing;
  const dial = kept.data.dial, weigh = asked(kept.basis);
  const hit = px >= 0 ? hitDial(px, py, dialGeometry(kept.data.dialSize)) : null;
  const key = px >= 0 ? (hit === null ? '' : hit.kind === 'rim' ? `h${hit.hour}` : `d${hit.day}`) : focus;
  if (key === '') return nothing;
  const spots = hourSpots(dial, weigh), s = [...spots.hours, ...spots.weekdays].find((x) => x.key === key);
  return s ? { key, token: s.token, caption: press(s.said.replace('. Filter by it.', '')) } : nothing;
}

/** What the pointer is on, the calendar or the dial. The pointer's
 * offsets are the canvas's; each figure stands CROP inside it. */
export const plateAim: Sources['plateAim'] = ([plate, cx, cy, cx0, cy0, down, focus, seq]) => {
  const [x, y, x0, y0] = [onFigure(cx), onFigure(cy), onFigure(cx0), onFigure(cy0)];
  return plate === 'days' ? dayAim(x, y, x0, y0, down, seq) : plate === 'dial' ? dialAim(x, y, focus, seq) : nothing;
};
