// The assay: statistics about whatever the sift kept. The aggregation is pure
// (assayOf: a list, the viewer's offset and "now" in, a record out); the source
// at the bottom only fetches the sift and the archive's stats and calls it.
import type { Result, Sources } from '../app.contract.d.ts';
import { getJson, oreOf, sifted, splitStack, type Conversation } from './corpus';
import { compact, dayKey, dollars, shortWhen } from './format';
import { HARNESS_MARKS, VENDOR_MARKS, harnessMark, vendorMark } from './marks';
import { toRow } from './sift';
import { HOPPER, LABEL_CHAR, PAD, WIDE, unitWidth } from './table';

type Assay = Result<'assay'>;
type Line = Assay['via'][number];
type Week = Assay['weeks'][number];
type Fact = Assay['facts'][number];

export type Weigh = 'count' | 'tokens' | 'cost';

/** The parts of `GET /api/v1/stats` the assay reads. */
export interface Stats {
  db_size_bytes?: number;
  last_ingest_at?: string;
  counts?: Record<string, number>;
  top_tools?: { name: string; usage_count: number }[];
}

export interface Options {
  /** The committed stack, tokens joined by `|`. */
  stack: string;
  weigh: string;
  epoch: number;
  offset: number;
  /** The viewport's width in CSS px: the chart's width, so its labels are thinned to fit. */
  width: number;
  /** The whole archive's stats; null when they could not be had. */
  stats: Stats | null;
}

const DAY = 86_400_000;
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
const WEEKDAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
const WEEKDAY_NAMES = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'];
const ORES = ['ore.clay', 'ore.jade', 'ore.lapis', 'ore.slate'];
const WEEK_CAP = 60;
const WEEK_H = 128;
const SIZE_H = 80;

// ---- Small helpers -----------------------------------------------------------------

const normal = (weigh: string): Weigh => (weigh === 'tokens' || weigh === 'cost' ? weigh : 'count');
const thousands = (n: number) => Math.round(n).toLocaleString('en-US');
const noun = (n: number, one: string, many: string) => `${thousands(n)} ${n === 1 ? one : many}`;

function measureOf(c: Conversation, weigh: Weigh): number {
  return weigh === 'tokens' ? c.tokens : weigh === 'cost' ? (c.cost ?? 0) : 1;
}

/** Local day number (days since 1970-01-01 of the viewer's calendar), weekday (Monday 0) and hour. */
function localParts(at: number, offset: number): { day: number; dow: number; hour: number } {
  const ms = at + offset * 60_000;
  const day = Math.floor(ms / DAY);
  return { day, dow: (((day + 3) % 7) + 7) % 7, hour: Math.floor((ms - day * DAY) / 3_600_000) };
}

/** Pixel heights for non-negative values: the largest of `ceiling` is `tall`, any non-zero value is at least 2. */
function heights(values: readonly number[], ceiling: number, tall: number): number[] {
  const out = values.map((v) => (v > 0 && ceiling > 0 ? (v / ceiling) * tall : 0));
  let deficit = 0;
  for (let i = 0; i < out.length; i++) {
    if (values[i]! > 0 && out[i]! < 2) { deficit += 2 - out[i]!; out[i] = 2; }
  }
  if (deficit > 0) {
    // Keep a stack's total: what the small parts were lent comes off its largest.
    let big = 0;
    for (let i = 1; i < out.length; i++) if (out[i]! > out[big]!) big = i;
    out[big] = Math.max(2, out[big]! - deficit);
  }
  return out;
}

// ---- Facts -------------------------------------------------------------------------

function factsOf(kept: readonly Conversation[], offset: number): Fact[] {
  const tokens = kept.reduce((n, c) => n + c.tokens, 0);
  const cost = kept.reduce((n, c) => n + (c.cost ?? 0), 0);
  const turns = kept.reduce((n, c) => n + c.turns, 0);
  const workspaces = new Set(kept.map((c) => c.workspace));
  const days = new Set(kept.map((c) => dayKey(c.at, offset)));
  return [
    { label: 'conversations', value: thousands(kept.length) },
    { label: 'tokens', value: compact(tokens) },
    { label: 'cost', value: dollars(cost) },
    { label: 'workspaces', value: thousands(workspaces.size) },
    { label: 'turns', value: thousands(turns) },
    { label: 'days', value: thousands(days.size) },
  ];
}

// ---- Weeks -------------------------------------------------------------------------

/** ISO week of the week whose Monday is local day number `monday`. */
function isoWeek(monday: number): { year: number; week: number } {
  const thursday = monday + 3;
  const year = new Date(thursday * DAY).getUTCFullYear();
  const jan1 = Date.UTC(year, 0, 1) / DAY;
  return { year, week: Math.floor((thursday - jan1) / 7) + 1 };
}

/** A span of this many local days or fewer is drawn day by day. */
const DAY_SPAN = 62;
const BAR_MAX = 44;
const BAR_GAP = 3;
const LABEL_GAP = 10;

/** How wide the chart is: as wide as the pan's content (see `table.ts`). */
function chartWidth(width: number, stack: string): number {
  if (width < WIDE) return width - 32;
  const committed = splitStack(stack).length;
  return width - (HOPPER + (committed + 1) * unitWidth(width, committed)) - 2 * PAD;
}

/**
 * Which slots carry their label: month-bearing ones first, then the rest left to right,
 * each only if its text (from its bar's left edge) would not run into one already placed.
 */
function thinned(texts: readonly string[], months: readonly boolean[], chart: number): string[] {
  const slots = texts.length;
  const pitch = Math.min(BAR_MAX + BAR_GAP, (chart + BAR_GAP) / Math.max(1, slots));
  const placed: [number, number][] = [];
  const out = texts.map(() => '');
  const place = (i: number) => {
    const from = i * pitch;
    const to = from + texts[i]!.length * LABEL_CHAR + LABEL_GAP;
    if (placed.some(([a, b]) => from < b && a < to)) return;
    placed.push([from, to]);
    out[i] = texts[i]!;
  };
  for (let i = 0; i < slots; i++) if (months[i]) place(i);
  for (let i = 0; i < slots; i++) if (!months[i]) place(i);
  return out;
}

interface Slot { n: number; tokens: number; cost: number; by: Map<string, number> }
const emptySlots = (count: number): Slot[] =>
  Array.from({ length: count }, () => ({ n: 0, tokens: 0, cost: 0, by: new Map<string, number>() }));

/** The tallest slot in words: "most: 71 on 11 Nov"; '' when there is nothing to say. */
function peakOf(slots: readonly Slot[], totals: readonly number[], weigh: Weigh, where: (i: number) => string): string {
  let at = -1;
  for (let i = 0; i < slots.length; i++) if (totals[i]! > 0 && (at < 0 || totals[i]! > totals[at]!)) at = i;
  if (at < 0) return '';
  const slot = slots[at]!;
  const value = weigh === 'tokens' ? `${compact(slot.tokens)} tokens` : weigh === 'cost' ? dollars(slot.cost) : thousands(slot.n);
  return `most: ${value} ${where(at)}`;
}

interface Strata { period: string; weeks: Week[]; peak: string }

/** Day by day: one slot per local day from the first to the last, empty days included. */
function daysOf(placed: { c: Conversation; day: number }[], first: number, last: number, weigh: Weigh, chart: number): Strata {
  const count = last - first + 1;
  const slots = emptySlots(count);
  for (const { c, day } of placed) {
    const slot = slots[day - first]!;
    slot.n++; slot.tokens += c.tokens; slot.cost += c.cost ?? 0;
    const ore = oreOf(c.vendor);
    slot.by.set(ore, (slot.by.get(ore) ?? 0) + measureOf(c, weigh));
  }
  const totals = slots.map((s) => [...s.by.values()].reduce((a, b) => a + b, 0));
  const tallest = Math.max(0, ...totals);

  const dates = slots.map((_, i) => new Date((first + i) * DAY));
  const texts = dates.map((d, i) => (i === 0 || d.getUTCDate() === 1 ? `${d.getUTCDate()} ${MONTHS[d.getUTCMonth()]}` : String(d.getUTCDate())));
  const labels = thinned(texts, dates.map((d, i) => i === 0 || d.getUTCDate() === 1), chart);
  const dayName = (i: number) => `${dates[i]!.getUTCDate()} ${MONTHS[dates[i]!.getUTCMonth()]}`;

  const weeks = slots.map((slot, i) => {
    const day = first + i;
    const dom = dates[i]!.getUTCDate();
    const dow = (((day + 3) % 7) + 7) % 7;
    const key = dayKey(day * DAY, 0);
    const present = ORES.filter((ore) => (slot.by.get(ore) ?? 0) > 0);
    const h = heights(present.map((ore) => slot.by.get(ore)!), tallest, WEEK_H);
    const quiet = slot.n === 0;
    return {
      key,
      token: quiet ? '' : `on:${key}`,
      label: labels[i]!,
      parts: present.map((ore, p) => ({ ore, h: h[p]! })),
      title: `${WEEKDAYS[dow]} ${dom} ${MONTHS[dates[i]!.getUTCMonth()]} ${dates[i]!.getUTCFullYear()} · ${noun(slot.n, 'conversation', 'conversations')} · ${compact(slot.tokens)} tokens · ${dollars(slot.cost)}${quiet ? ' · no conversations' : ''}`,
    };
  });
  return { period: 'day', weeks, peak: peakOf(slots, totals, weigh, (i) => `on ${dayName(i)}`) };
}

/** The strata: day by day when the kept span is short, else week by week. */
function strataOf(kept: readonly Conversation[], weigh: Weigh, offset: number, chart: number): Strata {
  if (kept.length === 0) return { period: 'week', weeks: [], peak: '' };
  const placed = kept.map((c) => ({ c, day: localParts(c.at, offset).day }));
  let first = Infinity, last = -Infinity;
  for (const { day } of placed) { first = Math.min(first, day); last = Math.max(last, day); }
  if (last - first + 1 <= DAY_SPAN) return daysOf(placed, first, last, weigh, chart);
  return weeksOf(kept, weigh, offset, chart);
}

function weeksOf(kept: readonly Conversation[], weigh: Weigh, offset: number, chart: number): Strata {
  const placed = kept.map((c) => {
    const p = localParts(c.at, offset);
    return { c, monday: p.day - p.dow };
  });
  let first = Infinity, last = -Infinity;
  for (const { monday } of placed) { first = Math.min(first, monday); last = Math.max(last, monday); }
  first = Math.max(first, last - 7 * (WEEK_CAP - 1));

  const count = (last - first) / 7 + 1;
  const slots = emptySlots(count);
  for (const { c, monday } of placed) {
    if (monday < first) continue;
    const slot = slots[(monday - first) / 7]!;
    slot.n++; slot.tokens += c.tokens; slot.cost += c.cost ?? 0;
    const ore = oreOf(c.vendor);
    slot.by.set(ore, (slot.by.get(ore) ?? 0) + measureOf(c, weigh));
  }
  const totals = slots.map((s) => [...s.by.values()].reduce((a, b) => a + b, 0));
  const tallest = Math.max(0, ...totals);

  const dates = slots.map((_, i) => new Date((first + i * 7) * DAY));
  const months = dates.map((d, i) => i === 0 || d.getUTCMonth() !== dates[i - 1]!.getUTCMonth());
  const texts = dates.map((d, i) => (months[i] ? `${d.getUTCDate()} ${MONTHS[d.getUTCMonth()]}` : String(d.getUTCDate())));
  const labels = thinned(texts, months, chart);
  const weeks = slots.map((slot, i) => {
    const { year, week } = isoWeek(first + i * 7);
    const key = `${year}-W${String(week).padStart(2, '0')}`;
    const present = ORES.filter((ore) => (slot.by.get(ore) ?? 0) > 0);
    const h = heights(present.map((ore) => slot.by.get(ore)!), tallest, WEEK_H);
    return {
      key,
      token: `on:${key}`,
      label: labels[i]!,
      parts: present.map((ore, p) => ({ ore, h: h[p]! })),
      title: `week ${week}, ${year} · ${noun(slot.n, 'conversation', 'conversations')} · ${compact(slot.tokens)} tokens · ${dollars(slot.cost)}`,
    };
  });
  const monday = (i: number) => `${dates[i]!.getUTCDate()} ${MONTHS[dates[i]!.getUTCMonth()]}`;
  return { period: 'week', weeks, peak: peakOf(slots, totals, weigh, (i) => `in the week of ${monday(i)}`) };
}

// ---- Lines -------------------------------------------------------------------------

interface Group {
  name: string;
  token: string;
  mark: string;
  ore: string;
  count: number;
  tokens: number;
  cost: number;
  priced: boolean;
  measure: number;
}

const known = (table: Record<string, unknown>, key: string) => (Object.hasOwn(table, key) ? key : 'unknown');

/** Group `kept` by what `of` says; a conversation may belong to several groups (tags) or none. */
function grouped(
  kept: readonly Conversation[],
  weigh: Weigh,
  of: (c: Conversation) => string[],
  make: (key: string, sample: Conversation) => Pick<Group, 'name' | 'token' | 'mark' | 'ore'>,
): Group[] {
  const groups = new Map<string, Group>();
  for (const c of kept) {
    for (const key of of(c)) {
      let g = groups.get(key);
      if (!g) {
        g = { ...make(key, c), count: 0, tokens: 0, cost: 0, priced: false, measure: 0 };
        groups.set(key, g);
      }
      g.count++; g.tokens += c.tokens; g.measure += measureOf(c, weigh);
      if (c.cost !== null) { g.cost += c.cost; g.priced = true; }
    }
  }
  return [...groups.values()].sort((a, b) => b.measure - a.measure || (a.name < b.name ? -1 : a.name > b.name ? 1 : 0));
}

function linesOf(groups: Group[], cap: number, stack: ReadonlySet<string>): Line[] {
  const top = groups.slice(0, cap);
  const rest = groups.slice(cap);
  const largest = groups.length > 0 ? groups[0]!.measure : 0;
  const share = (m: number) => (largest > 0 ? Math.min(1, m / largest) : 0);
  const lines: Line[] = top.map((g) => ({
    token: g.token,
    mark: g.mark,
    name: g.name,
    count: g.count,
    share: share(g.measure),
    tokens: compact(g.tokens),
    cost: g.priced ? dollars(g.cost) : '',
    ore: g.ore,
    on: g.token !== '' && stack.has(g.token),
  }));
  if (rest.length > 0) {
    const sum = (f: (g: Group) => number) => rest.reduce((n, g) => n + f(g), 0);
    lines.push({
      token: '', mark: '', name: 'other',
      count: sum((g) => g.count),
      share: share(sum((g) => g.measure)),
      tokens: compact(sum((g) => g.tokens)),
      cost: rest.some((g) => g.priced) ? dollars(sum((g) => g.cost)) : '',
      ore: 'ink.soft',
      on: false,
    });
  }
  return lines;
}

/** A name that would split the stack's `|` cannot be a token. */
const safe = (token: string, name: string) => (name.includes('|') ? '' : token);

// ---- Rhythm and sizes --------------------------------------------------------------

function rhythmOf(kept: readonly Conversation[], weigh: Weigh, offset: number): { cells: Assay['rhythm']; note: string } {
  const n = new Array<number>(168).fill(0);
  const m = new Array<number>(168).fill(0);
  for (const c of kept) {
    const { dow, hour } = localParts(c.at, offset);
    n[dow * 24 + hour]!++;
    m[dow * 24 + hour]! += measureOf(c, weigh);
  }
  const filled = m.filter((v) => v > 0).sort((a, b) => a - b);
  const level = (v: number) => {
    if (v <= 0) return 0;
    let upto = 0;
    while (upto < filled.length && filled[upto]! <= v) upto++;
    return Math.min(4, Math.max(1, Math.ceil((4 * upto) / filled.length)));
  };
  const cells = n.map((count, i) => {
    const d = Math.floor(i / 24), h = i % 24;
    return {
      key: `${d}-${h}`,
      level: level(m[i]!),
      title: `${WEEKDAYS[d]} ${String(h).padStart(2, '0')}:00 · ${noun(count, 'conversation', 'conversations')}`,
    };
  });
  // The three busiest cells by the current weighing, for a reader who cannot see the chart.
  const busiest = m.map((v, i) => i).filter((i) => m[i]! > 0).sort((a, b) => m[b]! - m[a]! || a - b).slice(0, 3);
  const said = (i: number, first: boolean) => {
    const v = m[i]!;
    return weigh === 'cost' ? dollars(v)
      : weigh === 'tokens' ? (first ? `${compact(v)} tokens` : compact(v))
      : first ? noun(v, 'conversation', 'conversations') : thousands(v);
  };
  const note = busiest.length === 0 ? ''
    : `Busiest: ${busiest.map((i, k) => `${WEEKDAY_NAMES[Math.floor(i / 24)]} ${String(i % 24).padStart(2, '0')}:00 (${said(i, k === 0)})`).join(', ')}.`;
  return { cells, note };
}

const EDGES = [10_000, 30_000, 100_000, 300_000, 1_000_000, 3_000_000, 10_000_000, 30_000_000, 100_000_000];
const EDGE_NAMES = ['10k', '30k', '100k', '300k', '1M', '3M', '10M', '30M', '100M'];

function sizesOf(kept: readonly Conversation[]): Assay['sizes'] {
  const bins = new Array<number>(EDGES.length + 1).fill(0);
  for (const c of kept) {
    let b = 0;
    while (b < EDGES.length && c.tokens >= EDGES[b]!) b++;
    bins[b]!++;
  }
  const h = heights(bins, Math.max(0, ...bins), SIZE_H);
  return bins.map((count, b) => {
    const range = b === 0 ? `under ${EDGE_NAMES[0]}`
      : b === EDGES.length ? `${EDGE_NAMES[b - 1]} or more`
      : `${EDGE_NAMES[b - 1]} to ${EDGE_NAMES[b]}`;
    return {
      key: String(b),
      h: h[b]!,
      label: b === 0 ? `<${EDGE_NAMES[0]}` : EDGE_NAMES[b - 1]!,
      title: `${range} tokens · ${noun(count, 'conversation', 'conversations')}`,
    };
  });
}

// ---- Heaviest ----------------------------------------------------------------------

function heaviestOf(kept: readonly Conversation[], epoch: number, offset: number): Assay['heaviest'] {
  const order = (a: Conversation, b: Conversation) => {
    if ((a.cost === null) !== (b.cost === null)) return a.cost === null ? 1 : -1;
    return (b.cost ?? 0) - (a.cost ?? 0) || b.tokens - a.tokens || (a.id < b.id ? -1 : a.id > b.id ? 1 : 0);
  };
  return [...kept].sort(order).slice(0, 6).map((c) => toRow(c, epoch, offset));
}

// ---- The archive -------------------------------------------------------------------

function bytesOf(n: number): string {
  if (n >= 1024 ** 3) return `${(n / 1024 ** 3).toFixed(1)} GB`;
  if (n >= 1024 ** 2) return `${Math.round(n / 1024 ** 2)} MB`;
  if (n >= 1024) return `${Math.round(n / 1024)} KB`;
  return `${Math.round(n)} B`;
}

function toolsOf(stats: Stats | null): Line[] {
  const list = Array.isArray(stats?.top_tools) ? stats!.top_tools! : [];
  const tools = list
    .map((t) => ({ name: String(t?.name ?? ''), count: Number(t?.usage_count ?? 0) }))
    .sort((a, b) => b.count - a.count || (a.name < b.name ? -1 : a.name > b.name ? 1 : 0));
  const largest = tools.length > 0 ? tools[0]!.count : 0;
  return tools.map((t) => ({
    token: '', mark: '', name: t.name, count: t.count,
    share: largest > 0 ? t.count / largest : 0,
    tokens: '', cost: '', ore: 'ink.soft', on: false,
  }));
}

function archiveOf(stats: Stats | null, epoch: number, offset: number): Fact[] {
  if (!stats) return [];
  const counts = stats.counts ?? {};
  const n = (key: string) => thousands(Number(counts[key] ?? 0));
  const poured = Date.parse(String(stats.last_ingest_at ?? ''));
  return [
    { label: 'conversations', value: n('conversations') },
    { label: 'prompts', value: n('prompts') },
    { label: 'responses', value: n('responses') },
    { label: 'tool calls', value: n('tool_calls') },
    { label: 'workspaces', value: n('workspaces') },
    { label: 'models', value: n('models') },
    { label: 'on disk', value: bytesOf(Number(stats.db_size_bytes ?? 0)) },
    { label: 'last poured', value: Number.isNaN(poured) ? '' : shortWhen(poured, epoch, offset) },
  ];
}

// ---- The assay ---------------------------------------------------------------------

/**
 * Everything the page shows. `kept` is what the sift kept; `all` is the whole
 * corpus (the page weighs only what is kept, so it is not read today).
 */
export function assayOf(kept: readonly Conversation[], all: readonly Conversation[], opts: Options): Assay {
  void all;
  const weigh = normal(opts.weigh);
  const { offset, epoch } = opts;
  const stack = new Set(opts.stack === '' ? [] : opts.stack.split('|'));

  const via = grouped(kept, weigh, (c) => [c.harness], (key) => ({
    name: harnessMark(key).name, token: `via:${key}`, mark: known(HARNESS_MARKS, key), ore: 'ink.soft',
  }));
  const by = grouped(kept, weigh, (c) => [c.vendor], (key) => ({
    name: vendorMark(key).name, token: `by:${key}`, mark: known(VENDOR_MARKS, key), ore: oreOf(key),
  }));
  const models = grouped(kept, weigh, (c) => [c.model], (key, c) => ({
    name: key, token: safe(`model:${key.toLowerCase()}`, key), mark: known(VENDOR_MARKS, c.vendor), ore: oreOf(c.vendor),
  }));
  const workspaces = grouped(kept, weigh, (c) => [c.name], (key) => ({
    name: key, token: safe(`ws:${key}`, key), mark: '', ore: 'ink.soft',
  }));
  const labels = grouped(kept, weigh, (c) => [...new Set(c.tags)], (key) => ({
    name: key, token: safe(`tag:${key}`, key), mark: '', ore: 'ink.soft',
  }));

  const strata = strataOf(kept, weigh, offset, chartWidth(opts.width, opts.stack));
  const rhythm = rhythmOf(kept, weigh, offset);
  return {
    ready: true,
    facts: factsOf(kept, offset),
    weigh,
    period: strata.period,
    peak: strata.peak,
    weeks: strata.weeks,
    via: linesOf(via, Infinity, stack),
    by: linesOf(by, Infinity, stack),
    models: linesOf(models, 10, stack),
    workspaces: linesOf(workspaces, 14, stack),
    rhythm: rhythm.cells,
    rhythmNote: rhythm.note,
    sizes: sizesOf(kept),
    heaviest: heaviestOf(kept, epoch, offset),
    labels: linesOf(labels, 12, stack),
    tools: toolsOf(opts.stats),
    archive: archiveOf(opts.stats, epoch, offset),
  };
}

// ---- The source --------------------------------------------------------------------

let statsOnce: Promise<Stats | null> | null = null;

/** The archive's stats, asked for once per session; a failure answers null and is asked again next time. */
export function archiveStats(): Promise<Stats | null> {
  statsOnce ??= getJson<Stats>('/api/v1/stats').then(
    (body) => (body && typeof body === 'object' ? body : null),
    () => { statsOnce = null; return null; },
  );
  return statsOnce;
}

/** For tests: forget the kept stats. */
export function forgetStats(): void {
  statsOnce = null;
}

export const assay: Sources['assay'] = async ([stack, draft, weigh, width, offset, epoch]) => {
  const [sift, stats] = await Promise.all([sifted(stack, draft, epoch, offset), archiveStats()]);
  return assayOf(sift.kept, sift.all, { stack, weigh, epoch, offset, width, stats });
};
