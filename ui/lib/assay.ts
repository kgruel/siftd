// The assay: the pan, weighed. `assayOf` is pure (a sift, the viewer's offset and
// "now" in; a record out) and leaves each plate's geometry in `plates` under the
// answer's sequence number; the view passes that number to the canvases. The
// sources at the bottom fetch, sift and call it, and answer the plates' pointers
// (what is under them, as a caption and a mesh) from the same kept geometry.
//
// Unknown cost is "–" and never 0. Every caption names its basis and unit.
import type { Result, Sources } from '../app.contract.d.ts';
import { captionOf, flowOf, stageLists, type Flow, type FlowRecord, type Lookups, type StageName } from './alluvial';
import { getJson, kinOf, oreOf, sifted, splitStack, type Conversation } from './corpus';
import { daysOf, isoWeek, rangeFacts, rangeToken, hitDays, type Days, type Dot } from './days';
import { dayToken, dialOf, hitDial, hourToken, weekdayName, type Dial } from './dial';
import { KIND_HATCH, headline, inWords, ledger, percent, tableOfKinds, weigh as weighUsage, type Economy, type KindKey, type Usage } from './economy';
import { compact, dollars, shortWhen } from './format';
import { HARNESS_MARKS, VENDOR_MARKS, harnessMark, vendorMark, vendorOf } from './marks';
import { plates } from './plates';
import { CARD_W, hallmarkLayout, legendOf, pct1, pricedLine, type CardData } from './plates/card';
import { FLOW_LABELS, FLOW_TOP, flowHitAt } from './plates/flow';
import { CROP, onFigure } from './plates/frame';
import { ONE_H, oneGeo } from './plates/one';
import { keepSwarm, SWARM_FOLD, SWARM_PITCH, SWARM_TOP } from './plates/swarm';
import { DIAL_SIZE, dialGeometry } from './plates/time';
import { toRow } from './sift';
import { HOPPER, PAD, WIDE, unitWidth } from './table';
import { MONO_EM } from './type';

type Assay = Result<'assay'>;
type Figure = Assay['certificate'][number];
type Fact = Assay['archive'][number];
type Spot = Assay['hours'][number];
type ToolRow = Assay['tools'][number];
type FloorRow = Assay['floors'][number];
type LabelRow = Assay['labels'][number];
type Legend = Assay['legendVia'][number];

export type Weigh = 'count' | 'tokens' | 'cost';

/** The parts of `GET /api/v1/stats` the assay reads. */
export interface Stats {
  db_size_bytes?: number;
  last_ingest_at?: string;
  counts?: Record<string, number>;
  top_tools?: { name: string; usage_count: number }[];
}

/** The parts of `GET /api/v1/stats/economy` the colophon reads (the whole archive). */
export interface ArchiveEconomy {
  conversations?: number;
  tokens?: { input?: number; output?: number };
  cache?: { hit_pct?: number };
  cost?: { total?: number | null; cache_dividend?: number | null; priced_token_pct?: number | null };
}

/** One tag of `GET /api/v1/tags?visible=activity`. */
export interface TagActivity {
  name: string;
  conversation_count?: number;
  auto?: boolean;
  activity?: number[] | null;
}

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
  stats: Stats | null;
  economy?: ArchiveEconomy | null;
  tags?: TagActivity[] | null;
}

const DAY = 86_400_000;
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
const WEEKDAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
const LABS = ['anthropic', 'openai', 'google'];

// ---- Small helpers -----------------------------------------------------------------

export const normal = (weigh: string): Weigh => (weigh === 'tokens' || weigh === 'cost' ? weigh : 'count');
const thousands = (n: number) => Math.round(n).toLocaleString('en-US');
const noun = (n: number, one: string, many: string) => `${thousands(n)} ${n === 1 ? one : many}`;
const two = (n: number) => String(n).padStart(2, '0');
const sum = (xs: Iterable<number>) => { let n = 0; for (const x of xs) n += x; return n; };
const bump = <K>(m: Map<K, number>, k: K, n: number) => m.set(k, (m.get(k) ?? 0) + n);
const cmpName = (a: string, b: string) => (a < b ? -1 : a > b ? 1 : 0);
/** A name that would split the stack's `|` cannot be a token. */
const safe = (token: string, name: string) => (name.includes('|') ? '' : token);
const known = (table: Record<string, unknown>, key: string) => (Object.hasOwn(table, key) ? key : 'unknown');

function measureOf(c: Conversation, weigh: Weigh): number {
  return weigh === 'tokens' ? c.tokens : weigh === 'cost' ? (c.cost ?? 0) : 1;
}

/** A weight in the basis's own unit: "38", "2.1B", "$973.40". */
export function inBasis(weigh: Weigh, v: number): string {
  return weigh === 'tokens' ? compact(v) : weigh === 'cost' ? dollars(v) : thousands(v);
}
const basisNoun = (weigh: Weigh) => (weigh === 'tokens' ? 'tokens' : weigh === 'cost' ? 'cost' : 'conversations');
const share = (s: number) => (s > 0 && s < 0.005 ? '<1%' : `${Math.round(s * 100)}%`);

/** Local day number (days since 1970-01-01 of the viewer's calendar). */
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

/** The certificate's number: a short hash of the stack, so the same sift is the same certificate. */
export function certificateNumber(stack: string): string {
  let h = 0x811c9dc5;
  for (let i = 0; i < stack.length; i++) { h ^= stack.charCodeAt(i); h = Math.imul(h, 0x01000193) >>> 0; }
  const s = h.toString(16).toUpperCase().padStart(8, '0');
  return `${s.slice(0, 2)}-${s.slice(2, 5)}`;
}

// ---- The page's measures ----------------------------------------------------------

/** The pan content width: the window less the padding each side, the masthead's own line (the body ends where the head ends). */
function contentWidth(width: number, stack: string): number {
  if (width < WIDE) return Math.max(240, width - 32);
  // The assay has the full width under the stage's ribbon now: no bays beside it.
  void stack; void HOPPER; void unitWidth;
  return width - 2 * PAD;
}

/** A plate's slab: a hairline frame this wide round the canvas, whose figure stands CROP inside it. */
export const SLAB_BORDER = 1;

/**
 * The page's measures. `fullW` is the page's width; a full-width plate is a slab that wide, its
 * canvas `plateW` (inside the hairline) and its figure `figW` (inside the crop marks). Everything a
 * slab sets in text has the figure's inset, so a header stands over its figure's left edge; the
 * hero's and the tools' slabs split that width into a body and a margin beside it (`twoCols`).
 */
export interface Measures { wide: boolean; fullW: number; plateW: number; figW: number; bodyW: number; marginW: number; twoCols: boolean }

export function measures(width: number, stack: string): Measures {
  const wide = width >= WIDE;
  const fullW = Math.floor(contentWidth(width, stack));
  const plateW = fullW - 2 * SLAB_BORDER;
  const figW = plateW - 2 * CROP;
  const twoCols = wide && fullW >= 940;
  const gap = 44;
  const bodyW = twoCols ? Math.floor((figW - gap) * 0.66) : figW;
  return { wide, fullW, plateW, figW, bodyW, marginW: twoCols ? figW - gap - bodyW : figW, twoCols };
}

// ---- The economy -------------------------------------------------------------------

const usagesOf = (kept: readonly Conversation[]): Usage[] => kept.map((c) => c.usage ?? null).filter((u): u is Usage => u !== null);

const KIND_ROW_LABEL: Record<KindKey, string> = {
  cacheRead: 'Cache read', uncached: 'Uncached input', write5m: 'Cache write, 5 minutes', write1h: 'Cache write, 1 hour',
  writeOther: 'Cache write, tier not recorded', output: 'Output',
};

/** The hero's four stamped cells: how many, how much, over how many days, and what failed (a mesh). */
function tilesOf(kept: readonly Conversation[], e: Economy, offset: number, notes: Notes): Figure[] {
  const days = new Set(kept.map((c) => localDay(c.at, offset))).size;
  const failed = sum(kept.map((c) => c.errors ?? 0));
  const f = (label: string, value: string, token = '', note = ''): Figure => ({ label, value, token, mark: '', note: notes.of(note) });
  return [
    f('conversations', thousands(kept.length)),
    f('tokens', compact(e.tokens)),
    f('days worked', thousands(days)),
    f('failed calls', failed > 0 ? `${thousands(failed)}†` : '0', failed > 0 ? 'has:error' : '', 'codex'),
  ];
}

function certificateOf(kept: readonly Conversation[], e: Economy, offset: number, notes: Notes): Figure[] {
  const turns = sum(kept.map((c) => c.turns));
  const days = new Set(kept.map((c) => localDay(c.at, offset))).size;
  const workspaces = new Set(kept.map((c) => c.workspace)).size;
  const failed = sum(kept.map((c) => c.errors ?? 0));
  const f = (label: string, value: string, token = '', note = ''): Figure => ({ label, value, token, mark: '', note: notes.of(note) });
  return [
    f('conversations', thousands(kept.length)),
    f('turns', thousands(turns)),
    f('days worked', thousands(days)),
    f('workspaces', thousands(workspaces)),
    f('input tokens', compact(e.input)),
    f('from cache', e.input > 0 ? pct1(e.hitShare) : '–'),
    f('output tokens', compact(e.output)),
    f('of it reasoning', e.reasoning > 0 ? compact(e.reasoning) : '–', '', 'reasoning'),
    f('cost', e.paid === null ? '–' : dollars(e.paid), '', 'hour'),
    f('at full price', e.full === null ? '–' : dollars(e.full), '', 'priced'),
    f('priced', e.tokens > 0 ? `${pct1(e.pricedShare)} of tokens` : '–'),
    f('unpriced', e.unpriced.conversations > 0 ? `${noun(e.unpriced.conversations, 'conversation', 'conversations')} · –` : 'none', '', 'unpriced'),
    f('failed calls', failed > 0 ? `${thousands(failed)} †` : '0', failed > 0 ? 'has:error' : '', 'codex'),
  ];
}

// ---- Plate II: the flow ------------------------------------------------------------

const BILL_NAMES: Record<string, string> = {
  cacheRead: 'cache read', uncached: 'uncached', write5m: 'write 5m', write1h: 'write 1h', writeOther: 'write, tier unrecorded',
  output: 'output', unpriced: 'unpriced –', priced: 'priced', unsplit: 'not split',
};

/** What a conversation's weight is made of at the bill, on the basis. */
export function billOf(c: Conversation, weigh: Weigh): { key: string; weight: number }[] {
  if (weigh === 'count') return [{ key: c.cost === null ? 'unpriced' : 'priced', weight: 1 }];
  const u = c.usage ?? null;
  if (weigh === 'tokens') {
    if (c.cost === null) return [{ key: 'unpriced', weight: c.tokens }];
    if (!u) return [{ key: 'unsplit', weight: c.tokens }];
    const writes = u.cacheWrite5m + u.cacheWrite1h + u.cacheWriteOther;
    return [
      { key: 'cacheRead', weight: u.cacheRead },
      { key: 'uncached', weight: Math.max(0, u.input - u.cacheRead - writes) },
      { key: 'write5m', weight: u.cacheWrite5m },
      { key: 'write1h', weight: u.cacheWrite1h },
      { key: 'writeOther', weight: u.cacheWriteOther },
      { key: 'output', weight: u.output },
    ];
  }
  if (c.cost === null) return [];
  if (!u) return [{ key: 'unsplit', weight: c.cost }];
  const writes = u.cacheWrite5m + u.cacheWrite1h + u.cacheWriteOther;
  const w = u.costCacheWrite ?? 0;
  const tier = (n: number) => (writes > 0 ? (w * n) / writes : 0);
  return [
    { key: 'cacheRead', weight: u.costCacheRead ?? 0 },
    { key: 'uncached', weight: u.costUncached ?? 0 },
    { key: 'write5m', weight: tier(u.cacheWrite5m) },
    { key: 'write1h', weight: tier(u.cacheWrite1h) },
    { key: 'writeOther', weight: writes > 0 ? tier(u.cacheWriteOther) : w },
    { key: 'output', weight: u.costOutput ?? 0 },
  ];
}

export const flowLookups: Lookups = {
  name: (stage, v) => (stage === 'harness' ? harnessMark(v).name : stage === 'lab' ? vendorMark(v).name : stage === 'bill' ? BILL_NAMES[v] ?? v : v),
  mesh: (stage, v) => (stage === 'harness' ? `via:${v}` : stage === 'lab' ? `by:${v}` : stage === 'model' ? safe(`model:${v.toLowerCase()}`, v) : stage === 'workspace' ? safe(`ws:${v}`, v) : ''),
  ore: (stage, v) => (stage === 'lab' ? oreOf(v) : stage === 'model' ? oreOf(vendorOf(v)) : null),
};

const flowRecords = (kept: readonly Conversation[], weigh: Weigh): FlowRecord[] =>
  kept.map((c) => ({ harness: c.harness, lab: c.vendor, model: c.model, workspace: c.name, weight: measureOf(c, weigh), bill: billOf(c, weigh) }));

export const FLOW_H = 470;
export const FLOW_H_TURNED = 880;

function flowNames(flow: Flow, key: string): string[] {
  const label = new Map(flow.nodes.map((n) => [n.key, n.label]));
  return key.split('>').map((k) => label.get(k) ?? k);
}

function stagesOf(flow: Flow, weigh: Weigh): Assay['stages'] {
  return stageLists(flow).map((s) => ({
    stage: s.stage,
    title: s.title,
    items: s.items.map((it) => {
      const node = flow.nodes.find((n) => n.key === it.key)!;
      const pooled = node.pooled;
      const mark = pooled ? '' : s.stage === 'harness' ? known(HARNESS_MARKS, node.value) : s.stage === 'lab' ? known(VENDOR_MARKS, node.value) : s.stage === 'model' ? known(VENDOR_MARKS, vendorOf(node.value)) : '';
      const next = it.top.length > 0 ? ` Most goes on to ${it.top.map((t) => `${t.label} (${share(t.share)})`).join(', ')}.` : '';
      const act = it.token !== '' ? ' Sift by it.' : pooled && s.stage === 'workspace' ? ' Go to the floors.' : '';
      return {
        key: it.key,
        label: it.label,
        token: it.token,
        mark,
        ore: node.ore ?? '',
        value: inBasis(weigh, it.weight),
        share: share(it.share),
        said: `${it.label}, ${inBasis(weigh, it.weight)}, ${share(it.share)} of ${basisNoun(weigh)}.${next}${act}`,
        pooled,
      };
    }),
  }));
}

/** The running caption for a node or ribbon of the flow: "Codex CLI → OpenAI → gpt-6.2-astra: $551.68, 38 conversations, 19% of cost." */
export function flowCaption(flow: Flow, key: string, weigh: Weigh): string {
  const c = captionOf(flow, key);
  if (c.names.length === 0) return '';
  return `${c.names.join(' → ')}: ${weigh === 'count' ? '' : `${inBasis(weigh, c.weight)}, `}${noun(c.conversations, 'conversation', 'conversations')}, ${share(c.share)} of ${basisNoun(weigh)}.`;
}

function heaviestPaths(flow: Flow, weigh: Weigh): string {
  if (flow.threads.length === 0) return '';
  const top = flow.threads.slice(0, 3).map((t) => `${flowNames(flow, t.nodes.join('>')).join(' → ')} (${share(flow.total > 0 ? t.weight / flow.total : 0)})`);
  return `Heaviest paths, by ${basisNoun(weigh)}: ${top.join('; ')}.`;
}

// ---- Plate III: the days -----------------------------------------------------------

export const PAGE_GRID = 36 + 7 * 44;
export const PAGE_W = PAGE_GRID + 64;

/** Plate III's figure for `fullW` px of room (its canvas adds the crop margin). */
function daysPlate(kept: readonly Conversation[], weigh: Weigh, offset: number, fullW: number): { days: Days; width: number } {
  const records = kept.map((c) => ({ start: c.at / 1000, weight: measureOf(c, weigh), lab: c.vendor, priced: c.cost !== null }));
  let first = Infinity, last = -Infinity;
  for (const c of kept) { const d = localDay(c.at, offset); first = Math.min(first, d); last = Math.max(last, d); }
  const page = kept.length === 0 || last - first + 1 <= 62;
  const width = page ? Math.min(fullW, PAGE_GRID) : Math.max(300, fullW);
  const days = daysOf(records, { utcOffset: offset, width, labs: LABS, ore: oreOf });
  return { days, width: page ? Math.min(fullW, width + 64) : width };
}

const daySaid = (d: Dot, weigh: Weigh) => {
  const date = new Date(d.day * DAY);
  return `${WEEKDAYS[(date.getUTCDay() + 6) % 7]} ${dayText(d.day)}: ${noun(d.count, 'conversation', 'conversations')}${weigh === 'count' ? '' : `, ${inBasis(weigh, d.weight)}`}. Sift by it.`;
};

function daySpots(days: Days): Spot[] {
  const said = (kind: string, text: string, token: string) =>
    kind === 'weekday' ? `Every ${token.slice(4)} in the pan. Sift by it.` : kind === 'week' ? `Week ${text}. Sift by it.` : kind === 'month' ? `${text}. Sift by it.` : `${text}. Sift by it.`;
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
    const weight = sum(list.map((d) => d.weight));
    return {
      key,
      label: `W${key.slice(-2)} · ${dayText(monday, false)}`,
      token: `on:${key}`,
      value: weigh === 'count' ? noun(count, 'conversation', 'conversations') : `${noun(count, 'conversation', 'conversations')} · ${inBasis(weigh, weight)}`,
      days: list.map((d) => ({ key: d.key, kind: 'day', text: String(d.dom), token: d.mesh, x: d.x, y: d.y, said: daySaid(d, weigh) })),
    };
  });
}

// ---- Plate IV: the hours ------------------------------------------------------------

function dialPlate(kept: readonly Conversation[], weigh: Weigh, offset: number): Dial {
  return dialOf(kept.map((c) => ({ start: c.at / 1000, weight: measureOf(c, weigh), lab: c.vendor })), offset, LABS);
}

function hourSpots(dial: Dial, weigh: Weigh): { hours: Spot[]; weekdays: Spot[] } {
  const byDay = new Array<number>(7).fill(0);
  for (const cell of dial.cells) byDay[cell.day]! += cell.weight;
  const hours = dial.rim.map((bar) => ({
    key: `h${bar.hour}`, kind: 'hour', text: two(bar.hour), token: hourToken(bar.hour), x: 0, y: bar.length,
    said: `${two(bar.hour)}:00 to ${two((bar.hour + 1) % 24)}:00: ${inBasis(weigh, bar.weight)}${weigh === 'count' ? ' conversations' : ''}. Sift by it.`,
  }));
  const weekdays = byDay.map((w, d) => ({
    key: `d${d}`, kind: 'weekday', text: WEEKDAYS[d]!, token: dayToken(d), x: 0, y: 0,
    said: `${weekdayName(d)}s: ${inBasis(weigh, w)}${weigh === 'count' ? ' conversations' : ''}. Sift by it.`,
  }));
  return { hours, weekdays };
}

function dialFacts(dial: Dial): Figure[] {
  const f = (label: string, value: string, token = ''): Figure => ({ label, value: value === '' ? '–' : value, token, mark: '', note: '' });
  return [
    f('rises', dial.facts.rises),
    f('sets', dial.facts.sets),
    f('busiest', dial.facts.busiest, dial.busiest === null ? '' : hourToken(dial.busiest)),
    f('after 21:00', dial.total > 0 ? `${Math.round(dial.nightShare * 100)}%` : '', dial.total > 0 ? 'at:21-03' : ''),
    f('centre of work', dial.facts.centre),
  ];
}

// ---- Table V: the tools --------------------------------------------------------------

interface ToolTally { calls: number; errors: number; conv: number; failedConv: number; byModel: Map<string, number> }

function toolsOf(kept: readonly Conversation[]): Pick<Assay, 'callsTotal' | 'failedTotal' | 'failRate' | 'tools' | 'shells' | 'toolNotes'> {
  const tools = new Map<string, ToolTally>();
  const shells = new Map<string, { calls: number; conv: number }>();
  for (const c of kept) {
    for (const [name, n] of Object.entries(c.tools ?? {})) {
      let t = tools.get(name);
      if (!t) { t = { calls: 0, errors: 0, conv: 0, failedConv: 0, byModel: new Map() }; tools.set(name, t); }
      t.calls += n; t.conv++;
    }
    for (const [name, n] of Object.entries(c.toolErrors ?? {})) {
      let t = tools.get(name);
      if (!t) { t = { calls: n, errors: 0, conv: 1, failedConv: 0, byModel: new Map() }; tools.set(name, t); }
      t.errors += n; t.failedConv++;
      bump(t.byModel, c.model, n);
    }
    for (const [tag, n] of Object.entries(c.toolTags ?? {})) {
      if (!tag.startsWith('shell:')) continue;
      const s = shells.get(tag) ?? { calls: 0, conv: 0 };
      s.calls += n; s.conv++;
      shells.set(tag, s);
    }
  }
  const calls = sum([...tools.values()].map((t) => t.calls));
  const failed = sum([...tools.values()].map((t) => t.errors));
  const mean = calls > 0 ? failed / calls : 0;
  const rate = (e: number, n: number) => (n > 0 ? `${((e / n) * 100).toFixed(e / n >= 0.1 ? 0 : 1)}%` : '–');
  const ranked = [...tools.entries()].sort((a, b) => b[1].calls - a[1].calls || cmpName(a[0], b[0]));
  const most = ranked.length > 0 ? ranked[0]![1].calls : 0;
  const loud = (t: ToolTally) => t.calls >= 20 && t.errors >= 3 && mean > 0 && t.errors / t.calls > 2 * mean;
  const rows: ToolRow[] = ranked.slice(0, 14).map(([name, t]) => ({
    name,
    token: safe(`tool:${name.toLowerCase()}`, name),
    failToken: t.errors > 0 ? safe(`failed:${name.toLowerCase()}`, name) : '',
    calls: thousands(t.calls),
    failed: t.errors > 0 ? `${thousands(t.errors)}†` : '',
    rate: t.errors > 0 ? rate(t.errors, t.calls) : '–',
    conv: thousands(t.conv),
    share: most > 0 ? t.calls / most : 0,
    failShare: t.calls > 0 ? Math.min(1, t.errors / t.calls) : 0,
    loud: loud(t),
  }));
  const shellRanked = [...shells.entries()].sort((a, b) => b[1].calls - a[1].calls || cmpName(a[0], b[0]));
  const shellMost = shellRanked.length > 0 ? shellRanked[0]![1].calls : 0;
  const shellRows: ToolRow[] = shellRanked.map(([tag, s]) => ({
    name: tag, token: safe(tag, tag), failToken: '', calls: thousands(s.calls), failed: '', rate: '–', conv: thousands(s.conv),
    share: shellMost > 0 ? s.calls / shellMost : 0, failShare: 0, loud: false,
  }));
  const notes = ranked.filter(([, t]) => loud(t)).slice(0, 4).map(([name, t]) => {
    const [model, n] = [...t.byModel.entries()].sort((a, b) => b[1] - a[1] || cmpName(a[0], b[0]))[0] ?? ['', 0];
    return {
      tool: name, token: safe(`failed:${name.toLowerCase()}`, name),
      failed: thousands(t.errors), conv: thousands(t.failedConv),
      model: n > 0 ? `${thousands(n)} under ${model}` : '', modelToken: n > 0 ? safe(`model:${model.toLowerCase()}`, model) : '',
      rate: rate(t.errors, t.calls),
    };
  });
  return {
    callsTotal: thousands(calls),
    failedTotal: thousands(failed),
    failRate: calls > 0 ? rate(failed, calls) : '–',
    tools: rows,
    shells: shellRows,
    toolNotes: notes,
  };
}

// ---- Section VI: the floors ---------------------------------------------------------

/** A strip of the pan's span in at most `slots` parts: level 0 to 4 per part, by the basis. */
function strip(list: readonly Conversation[], first: number, last: number, slots: number, weigh: Weigh, offset: number): number[] {
  const span = Math.max(1, last - first + 1);
  const n = Math.max(1, Math.min(slots, span));
  const out = new Array<number>(n).fill(0);
  for (const c of list) {
    const d = localDay(c.at, offset);
    const i = Math.min(n - 1, Math.max(0, Math.floor(((d - first) * n) / span)));
    out[i]! += weigh === 'count' ? 1 : measureOf(c, weigh);
  }
  const top = Math.max(0, ...out);
  return out.map((v) => (v <= 0 || top <= 0 ? 0 : Math.max(1, Math.min(4, Math.ceil((4 * v) / top)))));
}

function floorsOf(kept: readonly Conversation[], weigh: Weigh, offset: number): FloorRow[] {
  let first = Infinity, last = -Infinity;
  for (const c of kept) { const d = localDay(c.at, offset); first = Math.min(first, d); last = Math.max(last, d); }
  const groups = new Map<string, Conversation[]>();
  for (const c of kept) { const g = groups.get(c.name) ?? []; g.push(c); groups.set(c.name, g); }
  const measured = [...groups.entries()].map(([name, list]) => ({ name, list, m: sum(list.map((c) => measureOf(c, weigh))) }));
  measured.sort((a, b) => b.m - a.m || b.list.length - a.list.length || cmpName(a.name, b.name));
  return measured.map(({ name, list }, i) => {
    const paths = new Map<string, number>();
    const harness = new Map<string, number>();
    const labs = new Map<string, number>();
    for (const c of list) { bump(paths, c.workspace, 1); bump(harness, c.harness, 1); bump(labs, c.vendor, measureOf(c, weigh) || 1); }
    const top = <K extends string>(m: Map<K, number>) => [...m.entries()].sort((a, b) => b[1] - a[1] || cmpName(a[0], b[0])).map(([k]) => k);
    const priced = list.filter((c) => c.cost !== null);
    const us = usagesOf(list);
    const input = sum(us.map((u) => u.input)), read = sum(us.map((u) => u.cacheRead));
    const calls = sum(list.map((c) => sum(Object.values(c.tools ?? {}))));
    const errors = sum(list.map((c) => c.errors ?? 0));
    return {
      n: two(i + 1),
      name,
      path: top(paths)[0] ?? '',
      token: safe(`ws:${name}`, name),
      marks: top(harness).slice(0, 3).map((h) => known(HARNESS_MARKS, h)),
      ore: oreOf(top(labs)[0] ?? 'unknown'),
      count: noun(list.length, 'conv', 'conv'),
      cost: priced.length > 0 ? dollars(sum(priced.map((c) => c.cost!))) : '–',
      cache: input > 0 ? `cache ${Math.round((read / input) * 100)}%` : 'cache –',
      fail: calls > 0 ? `${((errors / calls) * 100).toFixed(1)}%†` : '–',
      dots: strip(list, first, last, 32, weigh, offset),
    };
  });
}

// ---- The colophon -------------------------------------------------------------------

function bytesOf(n: number): string {
  if (n >= 1024 ** 3) return `${(n / 1024 ** 3).toFixed(1)} GB`;
  if (n >= 1024 ** 2) return `${Math.round(n / 1024 ** 2)} MB`;
  if (n >= 1024) return `${Math.round(n / 1024)} KB`;
  return `${Math.round(n)} B`;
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

/** The whole archive's economy as figures: input, cache hit, cost, the dividend, the priced share. */
function archiveEconomyOf(e: ArchiveEconomy | null | undefined): Fact[] {
  if (!e || typeof e !== 'object') return [];
  const input = Number(e.tokens?.input ?? 0);
  if (!(input > 0)) return [];
  const total = e.cost?.total, div = e.cost?.cache_dividend, priced = e.cost?.priced_token_pct;
  return [
    { label: 'input tokens', value: compact(input) },
    { label: 'from cache', value: `${Number(e.cache?.hit_pct ?? 0).toFixed(1)}%` },
    { label: 'cost', value: typeof total === 'number' ? dollars(total) : '–' },
    { label: 'caching kept', value: typeof div === 'number' ? dollars(div) : '–' },
    { label: 'priced', value: typeof priced === 'number' ? `${priced.toFixed(1)}%` : '–' },
  ];
}

function labelsOf(tags: TagActivity[] | null | undefined): LabelRow[] {
  if (!Array.isArray(tags)) return [];
  return tags
    .filter((t) => t && typeof t.name === 'string' && t.auto !== true && Number(t.conversation_count ?? 0) > 0)
    .sort((a, b) => Number(b.conversation_count ?? 0) - Number(a.conversation_count ?? 0) || cmpName(a.name, b.name))
    .slice(0, 12)
    .map((t) => {
      const weeks = Array.isArray(t.activity) ? t.activity.map(Number) : [];
      const top = Math.max(0, ...weeks);
      return { name: t.name, token: safe(`tag:${t.name}`, t.name), count: thousands(Number(t.conversation_count ?? 0)), weeks: weeks.map((w) => (top > 0 ? w / top : 0)) };
    });
}

function heaviestOf(kept: readonly Conversation[], epoch: number, offset: number): Assay['heaviest'] {
  const order = (a: Conversation, b: Conversation) => {
    if ((a.cost === null) !== (b.cost === null)) return a.cost === null ? 1 : -1;
    return (b.cost ?? 0) - (a.cost ?? 0) || b.tokens - a.tokens || cmpName(a.id, b.id);
  };
  return [...kept].sort(order).slice(0, 6).map((c) => toRow(c, epoch, offset));
}

/** The pricing and data caveats, numbered, and the number each figure they qualify carries. */
interface Notes { list: string[]; of(key: string): string }

function notesOf(kept: readonly Conversation[], e: Economy): Notes {
  const keys: string[] = [];
  const list: string[] = [];
  const add = (key: string, text: string) => { keys.push(key); list.push(text); };
  if (e.pricedConversations > 0) add('priced', 'The dividend counts priced conversations only: their input at the input rate, less what caching cost.');
  if (e.write1h > 0) add('hour', '1-hour cache writes are priced at the 5-minute rate (1.25× input, not 2×): cost reads low, the dividend high.');
  if (e.unpriced.conversations > 0) add('unpriced', `${noun(e.unpriced.conversations, 'conversation has', 'conversations have')} no known price: ${compact(e.unpriced.tokens)} tokens counted, in no dollar.`);
  if (kept.some((c) => c.harness === 'codex_cli')) add('codex', 'Codex CLI records no failed tool calls.');
  if (e.output > 0) add('reasoning', 'Reasoning is recorded by Codex CLI only; elsewhere it is inside output, so “–” is unknown.');
  add('model', 'A multi-model conversation goes by its main model in the flow.');
  add('time', 'Days and hours are local; the dial’s day runs 04:00 to 04:00.');
  return { list, of: (key) => (key === '' || !keys.includes(key) ? '' : String(keys.indexOf(key) + 1)) };
}

// ---- The specimen card ----------------------------------------------------------------

/**
 * The certificate. `now` is the viewer's local time of the assay (epoch plus offset): the day it is
 * struck. The hallmark's figures are the card's own: the fineness is the cache share in millesimal
 * (null when no input was read), the office the sift's meshes (turned over or not), the date the day
 * struck.
 */
function cardOf(kept: readonly Conversation[], e: Economy, weigh: Weigh, dial: Dial, number: string, span: string, now: Date, stack: string, floor: string, offset: number): CardData {
  const records = flowRecords(kept, weigh);
  const flow = flowOf(records, { width: 560 - 92, height: 108, maxWorkspaces: 6, maxModels: 6, nodeWidth: 7, gap: 3, minNode: 1.5 }, flowLookups);
  const wsNames: Record<string, string> = {};
  for (const n of flow.nodes) if (n.stage === 'workspace' && !n.pooled) wsNames[n.key] = n.label;
  let first = Infinity, last = -Infinity;
  for (const c of kept) { const d = localDay(c.at, offset); first = Math.min(first, d); last = Math.max(last, d); }
  const spanDays = kept.length > 0 ? last - first + 1 : 0;
  const weekly = spanDays > 120;
  const slot = (d: number) => (weekly ? Math.floor((d - first) / 7) : d - first);
  const slots = kept.length === 0 ? 0 : slot(last) + 1;
  const w = new Array<number>(slots).fill(0);
  const labs = Array.from({ length: slots }, () => new Map<string, number>());
  for (const c of kept) {
    const i = slot(localDay(c.at, offset));
    const m = measureOf(c, weigh);
    w[i]! += m;
    bump(labs[i]!, c.vendor, m);
  }
  const top = Math.max(0, ...w);
  const strip = w.map((v, i) => {
    let ore: string | null = null;
    for (const [lab, x] of labs[i]!) if (x * 3 >= v * 2 && v > 0) ore = oreOf(lab);
    return { w: top > 0 ? v / top : 0, ore };
  });
  const count = (key: (c: Conversation) => string, name: (k: string) => string) => {
    const m = new Map<string, number>();
    for (const c of kept) bump(m, key(c), 1);
    return [...m.entries()].sort((a, b) => b[1] - a[1] || cmpName(a[0], b[0])).map(([k, n]) => ({ key: k, name: name(k), count: n }));
  };
  const days = new Set(kept.map((c) => localDay(c.at, offset))).size;
  return {
    number, scope: 'the pan', floorName: floor, conversations: kept.length, span, days,
    struck: `${now.getUTCFullYear()}-${two(now.getUTCMonth() + 1)}-${two(now.getUTCDate())}`,
    issued: `${now.getUTCDate()} ${MONTHS[now.getUTCMonth()]} ${now.getUTCFullYear()}`,
    tokens: e.tokens, hitShare: e.hitShare,
    fineness: e.input > 0 ? Math.round(e.hitShare * 1000) : null,
    meshes: splitStack(stack).map((t) => t.startsWith('-')),
    pricedShare: e.pricedShare, unpricedConversations: e.unpriced.conversations,
    paid: e.paid, kept: e.dividend, full: e.full, rule: ledger(e, CARD_W).rule,
    calls: sum(kept.map((c) => sum(Object.values(c.tools ?? {})))), failed: sum(kept.map((c) => c.errors ?? 0)),
    flow, wsNames, dial, strip, stripUnit: weekly ? 'week' : 'day',
    harnesses: count((c) => known(HARNESS_MARKS, c.harness), (k) => harnessMark(k).name),
    labs: count((c) => known(VENDOR_MARKS, c.vendor), (k) => vendorMark(k).name),
    basis: weigh,
  };
}

/** The room of a run of Martian Mono at `px` in whole pixels (lib/type.ts MONO_EM): the page boxes each run so. */
const monoBox = (t: string, px: number) => Math.ceil([...t].length * MONO_EM * px);
/** Between the hallmark and the legends beside it, as on the card. */
export const LEGEND_CLEAR = 40;

/**
 * The hero's foot sets the card's legends (lib/plates/card.ts `legendOf`): right of the hallmark when they fit
 * there with each kind's heaviest two, else on a row of their own under it. Counted in the whole-pixel boxes the
 * view lays them in, so the view's wrap and this fit agree.
 */
export function legendsOf(card: CardData, figW: number, hallmarkW: number): { via: Legend[]; by: Legend[]; beside: boolean } {
  const beside = legendOf(card, figW - hallmarkW - LEGEND_CLEAR, monoBox);
  const fit = beside.w <= figW - hallmarkW - LEGEND_CLEAR ? beside : legendOf(card, figW, monoBox);
  const item = (ore: (key: string) => string) => (c: { key: string; count: number }): Legend => ({ mark: c.key, ore: ore(c.key), count: c.count.toLocaleString('en-US') });
  return {
    via: card.harnesses.slice(0, fit.hs).map(item(() => 'ink')),
    by: card.labs.slice(0, fit.ls).map(item(oreOf)),
    beside: fit === beside,
  };
}

// ---- The assay ---------------------------------------------------------------------

export interface Hero { label: string; figure: string; line: string; said: string; cache: string }

/**
 * The hero as the card sets it: "Caching kept", the dividend, and one line of
 * figures; `said` is headline()'s sentence, its equivalent for a screen reader.
 */
export function heroOf(kept: readonly Conversation[], e: Economy, economic: boolean): Hero {
  if (!economic) {
    const tokens = sum(kept.map((c) => c.tokens));
    return { label: 'Caching kept', figure: '–', line: 'this siftd sends no economy', said: `${noun(kept.length, 'conversation', 'conversations')}, ${inWords(tokens)} tokens. This siftd does not say how they were billed, so there is no dividend to weigh.`, cache: '' };
  }
  const said = headline(e).map((p) => p.text).join('');
  const cover = e.paid !== null && e.tokens > 0 && e.pricedShare < 0.5 ? ` · dollars cover ${Math.round(e.pricedShare * 100)}% of tokens` : '';
  // The cache share is the line's one living figure (set in moss): `cache` is that part of `line`. Worded and
  // rounded as the card says it (lib/plates/card.ts): `at full price`, `97.0% cached`.
  const cache = e.input > 0 ? `${pct1(e.hitShare)} cached` : '';
  const hit = cache === '' ? '' : ` · ${cache}`;
  if (e.paid === null || e.dividend === null || e.full === null) return { label: 'Caching kept', figure: '–', line: 'no price known in the pan', said, cache: '' };
  const noCache = e.cacheRead === 0 && e.write5m + e.write1h + e.writeOther === 0;
  if (noCache) return { label: 'The pan cost', figure: dollars(e.paid), line: `no cache in the pan${cover}`, said, cache: '' };
  if (e.dividend < -0.005) return { label: 'Caching cost', figure: dollars(-e.dividend), line: `more than it saved · paid ${dollars(e.paid)}${hit}${cover}`, said, cache };
  return { label: 'Caching kept', figure: dollars(Math.max(0, e.dividend)), line: `of ${dollars(e.full)} at full price · paid ${dollars(e.paid)}${hit}${cover}`, said, cache };
}

/** The floor the stack names, when exactly one workspace mesh stands and the pan is all of it. */
function floorOfStack(stack: string, kept: readonly Conversation[]): string {
  const ws = splitStack(stack).filter((t) => /^(ws|in|workspace):/i.test(t));
  if (ws.length !== 1 || kept.length === 0) return '';
  const name = kept[0]!.name;
  return kept.every((c) => c.name === name) ? name : '';
}

/**
 * Everything the page shows, and the plates' geometry kept under the answer's
 * `seq`. `kept` is what the sift kept; `all` is the whole corpus (for lineage).
 */
export function assayOf(kept: readonly Conversation[], all: readonly Conversation[], opts: Options): Assay {
  void all;
  const weigh = normal(opts.weigh);
  const { offset, epoch } = opts;
  const m = measures(opts.width, opts.stack);
  const usages = usagesOf(kept);
  const e = weighUsage(usages);
  const economic = usages.length > 0;

  // The masthead.
  let first = Infinity, last = -Infinity;
  for (const c of kept) { const d = localDay(c.at, offset); first = Math.min(first, d); last = Math.max(last, d); }
  const span = kept.length > 0 ? spanText(first, last) : '';
  const now = new Date(epoch + offset * 60_000);
  const issued = `issued ${now.getUTCDate()} ${MONTHS[now.getUTCMonth()]}, ${two(now.getUTCHours())}:${two(now.getUTCMinutes())}`;
  const floor = floorOfStack(opts.stack, kept);
  const number = certificateNumber(opts.stack);
  const notes = notesOf(kept, e);
  const hero = heroOf(kept, e, economic);

  // Plate I: the figure across the slab, inside its crop marks.
  const one = oneGeo(e, m.figW, weigh);
  const up = weigh === 'cost' ? 'dollars' : 'tokens';
  const down = weigh === 'cost' ? 'tokens' : 'dollars';
  const oneCaption = `Plate I. ${weigh === 'count' ? 'Counted by conversations, which have no kinds, so the plate reads in tokens' : `Weighed by ${basisNoun(weigh)}`}: ${up} above, ${down} below, each kind of token joined to itself by a band. Tokens are of every conversation; dollars of the ${thousands(e.pricedConversations)} priced ones.${e.unpriced.tokens > 0 ? ` ${compact(e.unpriced.tokens)} unpriced tokens sit after the gap and end in “–”: in the ledger, in no dollar.` : ''} Reasoning is stippled inside output where it is reported.`;

  // Plate II.
  const vertical = !m.wide;
  const flowH = vertical ? FLOW_H_TURNED : FLOW_H;
  const flow = flowOf(
    flowRecords(kept, weigh),
    vertical
      ? { width: flowH - FLOW_TOP - 24, height: m.figW, maxWorkspaces: 7, maxModels: 8, nodeWidth: 14, gap: 4 }
      : { width: m.figW - FLOW_LABELS, height: flowH - FLOW_TOP },
    flowLookups,
  );
  const pooledWs = flow.nodes.find((n) => n.stage === 'workspace' && n.pooled);
  const flowNote = weigh === 'cost' && e.unpriced.tokens > 0 ? `${compact(e.unpriced.tokens)} unpriced not drawn` : weigh === 'count' ? 'bill: priced or not' : '';

  // Plates III and IV.
  const daysP = daysPlate(kept, weigh, offset, m.figW);
  const dialSize = Math.min(DIAL_SIZE, m.figW);
  const dial = dialPlate(kept, weigh, offset);
  const { hours, weekdays } = hourSpots(dial, weigh);
  const unpricedDays = weigh === 'cost' && daysP.days.dots.some((d) => d.inSpan && d.count > 0 && d.weight <= 0);

  const card = cardOf(kept, e, weigh, dial, number, span, now, opts.stack, floor, offset);
  const mark = hallmarkLayout(card, m.figW);
  const legend = legendsOf(card, m.figW, Math.ceil(mark.w));
  const seq = plates.put(`${opts.stack}\u0000${(opts.draft ?? '').trim()}\u0000${m.fullW}`, weigh, {
    one, flow: { flow, vertical }, days: daysP.days, dial, dialSize, card, cost: weigh === 'cost',
  });

  return {
    ready: true,
    seq,
    weigh,
    title: floor !== '' ? `The assay of ${floor}` : 'The assay of the pan',
    number,
    weighed: `${noun(kept.length, 'conversation', 'conversations')} weighed`,
    span,
    issued,
    heroLabel: hero.label,
    heroFigure: hero.figure,
    heroLine: hero.line,
    heroSaid: hero.said,
    heroCache: hero.cache,
    tiles: tilesOf(kept, e, offset, notes),
    hallmarkW: Math.ceil(mark.w),
    hallmarkH: Math.ceil(mark.h),
    legendVia: legend.via,
    legendBy: legend.by,
    legendPriced: pricedLine(card),
    bodyW: m.bodyW,
    marginW: m.marginW,
    fullW: m.fullW,
    twoCols: m.twoCols,
    crop: CROP,
    oneW: m.plateW,
    oneH: ONE_H + 2 * CROP,
    oneCaption,
    kinds: tableOfKinds(e).map((k) => ({
      key: k.key, label: KIND_ROW_LABEL[k.key], hatch: KIND_HATCH[k.key], tokens: k.tokensText, share: k.shareText,
      dollars: k.dollarsText, dollarShare: e.kinds.find((x) => x.key === k.key)?.dollarShare == null ? '–' : percent(e.kinds.find((x) => x.key === k.key)!.dollarShare!),
    })),
    certificate: certificateOf(kept, e, offset, notes),
    flowW: m.plateW,
    flowH: flowH + 2 * CROP,
    vertical,
    flowCaption: heaviestPaths(flow, weigh),
    flowNote,
    stages: stagesOf(flow, weigh),
    daysForm: daysP.days.form,
    daysW: daysP.width + 2 * CROP,
    daysH: Math.max(40, Math.ceil(daysP.days.height)) + 2 * CROP,
    daysSentence: `${daysP.days.sentence}. Area is ${basisNoun(weigh)}; colour is the lab that holds two thirds of the day.${unpricedDays ? ' A hollow ring was worked but has no known price.' : ''}`,
    daySpots: daySpots(daysP.days),
    weeks: weeksOf(daysP.days, weigh),
    dialSize: dialSize + 2 * CROP,
    dialSentence: `${dial.sentence} The rim is ${basisNoun(weigh)} by hour, stacked by lab; the rings are the week, Monday innermost.`,
    dialFacts: dialFacts(dial),
    hours,
    weekdays,
    ...toolsOf(kept),
    floors: floorsOf(kept, weigh, offset),
    archive: [...archiveOf(opts.stats, epoch, offset), ...archiveEconomyOf(opts.economy)],
    labels: labelsOf(opts.tags),
    heaviest: heaviestOf(kept, epoch, offset),
    footnotes: notes.list,
  };
}

// ---- The sources --------------------------------------------------------------------

/** One GET kept for the session; a failure answers null and is asked again next time. */
function once<T>(path: string): { get(): Promise<T | null>; forget(): void } {
  let kept: Promise<T | null> | null = null;
  return {
    get() {
      kept ??= getJson<T>(path).then(
        (body) => (body && typeof body === 'object' ? body : null),
        () => { kept = null; return null; },
      );
      return kept;
    },
    forget() { kept = null; },
  };
}

const statsOnce = once<Stats>('/api/v1/stats');
const economyOnce = once<ArchiveEconomy>('/api/v1/stats/economy');
const tagsOnce = once<{ tags?: TagActivity[] }>('/api/v1/tags?visible=activity');
const workspacesOnce = once<{ workspaces?: { id: string; path: string }[] }>('/api/v1/workspaces?n=100000');
const floorDetails = new Map<string, Promise<WorkspaceDetail | null>>();

export const archiveStats = () => statsOnce.get();

/** For tests: forget everything kept. */
export function forgetStats(): void {
  statsOnce.forget(); economyOnce.forget(); tagsOnce.forget(); workspacesOnce.forget(); floorDetails.clear();
}

export const assay: Sources['assay'] = async ([stack, draft, weigh, width, offset, epoch]) => {
  const [sift, stats, economy, tags] = await Promise.all([sifted(stack, draft, epoch, offset), statsOnce.get(), economyOnce.get(), tagsOnce.get()]);
  return assayOf(sift.kept, sift.all, { stack, draft, weigh, epoch, offset, width, stats, economy, tags: tags?.tags ?? null });
};

type AimResult = Result<'plateAim'>;
const nothing: AimResult = { key: '', token: '', pooled: false, caption: '' };

/** What is under the pointer on Plate II (or the focused twin): its mesh and its running caption. */
export function flowAim(px: number, py: number, focus: string, seq: number): AimResult {
  const kept = plates.get(seq);
  if (!kept) return nothing;
  const { flow } = kept.data.flow;
  const key = focus !== '' ? focus : px >= 0 ? flowHitAt(kept.data.flow, px, py)?.key ?? '' : '';
  if (key === '') return nothing;
  const node = flow.nodes.find((n) => n.key === key);
  return { key, token: node?.mesh ?? '', pooled: node?.pooled ?? false, caption: flowCaption(flow, key, normal(kept.basis)) };
}

/** Plate III under the pointer, and a dragged run: the day's mesh, or the run's, and what it holds. */
export function dayAim(px: number, py: number, x0: number, y0: number, down: boolean, seq: number): AimResult {
  const kept = plates.get(seq);
  if (!kept) return nothing;
  const days = kept.data.days;
  const weigh = normal(kept.basis);
  const at = px >= 0 ? hitDays(days, px, py) : null;
  const from = down && x0 >= 0 ? hitDays(days, x0, y0) : null;
  if (from !== null) {
    const to = at ?? from;
    const r = rangeFacts(days.dots, from, to);
    return {
      key: to, token: rangeToken(from, to), pooled: false,
      caption: `${noun(r.days, 'day', 'days')} · ${noun(r.count, 'conversation', 'conversations')}${weigh === 'count' ? '' : ` · ${inBasis(weigh, r.weight)}`}: release to sift by ${r.days === 1 ? 'it' : 'them'}.`,
    };
  }
  if (at === null) return nothing;
  const dot = days.dots.find((d) => d.key === at)!;
  return { key: at, token: dot.count > 0 ? dot.mesh : '', pooled: false, caption: dot.count > 0 ? daySaid(dot, weigh) : `${dayText(dot.day)}: nothing.` };
}

/** Plate IV under the pointer: the rim is an hour (`at:22`), a ring is a weekday (`dow:mon`). */
export function dialAim(px: number, py: number, focus: string, seq: number): AimResult {
  const kept = plates.get(seq);
  if (!kept) return nothing;
  if (px < 0) {
    // A focused hour or weekday button lights its part of the dial.
    const spots = hourSpots(kept.data.dial, normal(kept.basis));
    const s = [...spots.hours, ...spots.weekdays].find((x) => x.key === focus);
    return s ? { key: s.key, token: s.token, pooled: false, caption: s.said.replace(' Sift by it.', '') } : nothing;
  }
  const dial = kept.data.dial;
  const weigh = normal(kept.basis);
  const hit = hitDial(px, py, dialGeometry(kept.data.dialSize));
  if (!hit) return nothing;
  if (hit.kind === 'rim') {
    const bar = dial.rim[hit.hour]!;
    return { key: `h${hit.hour}`, token: hourToken(hit.hour), pooled: false, caption: `${two(hit.hour)}:00 to ${two((hit.hour + 1) % 24)}:00: ${inBasis(weigh, bar.weight)}${weigh === 'count' ? ' conversations' : ''}. Press to sift by the hour.` };
  }
  const w = sum(dial.cells.filter((c) => c.day === hit.day).map((c) => c.weight));
  return { key: `d${hit.day}`, token: dayToken(hit.day), pooled: false, caption: `${weekdayName(hit.day)}s: ${inBasis(weigh, w)}${weigh === 'count' ? ' conversations' : ''}. Press to sift by the weekday.` };
}

/** What the pointer is on, on whichever plate it is over: the flow, the days or the dial. */
/** What the pointer is on, on whichever plate it is over: the flow, the days or the dial. The pointer's
 * offsets are the canvas's; each figure stands CROP inside it. */
export const plateAim: Sources['plateAim'] = ([plate, cx, cy, cx0, cy0, down, focus, seq]) => {
  const [x, y, x0, y0] = [onFigure(cx), onFigure(cy), onFigure(cx0), onFigure(cy0)];
  return plate === 'flow' ? flowAim(x, y, focus, seq) : plate === 'days' ? dayAim(x, y, x0, y0, down, seq) : plate === 'dial' ? dialAim(x, y, focus, seq) : nothing;
};

// ---- A floor, opened ------------------------------------------------------------------

interface WorkspaceDetail {
  git_remote?: string | null;
  model_mix?: { name: string; conversations?: number; input_tokens?: number; output_tokens?: number; cost?: number | null }[];
  tags?: { name: string; count?: number }[];
}

/** The server's word on a workspace: its id from the list (kept), then its detail (kept per id). */
async function detailOf(path: string): Promise<WorkspaceDetail | null> {
  const list = await workspacesOnce.get();
  const id = list?.workspaces?.find((w) => w.path === path)?.id;
  if (!id) return null;
  let d = floorDetails.get(id);
  if (!d) {
    d = getJson<WorkspaceDetail>(`/api/v1/workspaces/${encodeURIComponent(id)}`).then(
      (body) => (body && typeof body === 'object' ? body : null),
      () => { floorDetails.delete(id); return null; },
    );
    floorDetails.set(id, d);
  }
  return d;
}

/** A floor's sheet is inset this much inside the floors' slab (its 2 px rule, margin and padding), so its swarm is the figure's width less this. */
export const FLOOR_W_PAD = 56;

/** A floor's sheet: the pan's conversations there, and what only the server holds (its models over all time, labels, remote). */
export function floorSheetOf(name: string, path: string, kept: readonly Conversation[], all: readonly Conversation[], detail: WorkspaceDetail | null, weigh: Weigh, offset: number, width: number): Result<'floors'>[number] {
  const here = kept.filter((c) => c.name === name);
  const fig = (label: string, value: string, token = '', mark = ''): Figure => ({ label, value, token, mark, note: '' });
  const priced = here.filter((c) => c.cost !== null);
  const e = weighUsage(usagesOf(here));
  const kin = kinOf(all);
  const byId = new Map(all.map((c) => [c.id, c]));
  const parents = here.filter((c) => (kin.get(c.id) ?? []).some((id) => byId.get(id)?.kin === 'subagent')).sort((a, b) => a.at - b.at);
  const children = parents.map((p) => (kin.get(p.id) ?? []).map((id) => byId.get(id)!).filter((c) => c && c.kin === 'subagent').sort((a, b) => a.at - b.at));
  const n = sum(children.map((c) => c.length));
  let first = Infinity, last = -Infinity;
  for (const c of here) { const d = localDay(c.at, offset); first = Math.min(first, d); last = Math.max(last, d); }
  const sentence = here.length === 0 ? 'none in the pan'
    : [noun(here.length, 'conversation', 'conversations'), priced.length > 0 ? dollars(sum(priced.map((c) => c.cost!))) : '–',
      ...(e.dividend !== null && e.dividend > 0.005 ? [`kept ${dollars(e.dividend)}`] : []),
      ...(parents.length > 0 ? [`${noun(n, 'sub-agent', 'sub-agents')} in ${noun(parents.length, 'swarm', 'swarms')}`] : [])].join(' · ');

  // The swarms: parents on the floor's line of time, sub-agents hanging beneath.
  let swarm = 0, swarmH = 0;
  if (parents.length > 0) {
    const w = Math.max(200, width - FLOOR_W_PAD);
    const t0 = parents[0]!.at, t1 = parents[parents.length - 1]!.at;
    const x = (t: number) => (t1 > t0 ? 8 + ((t - t0) / (t1 - t0)) * (w - 16) : w / 2);
    const r = (c: Conversation) => (c.tokens >= 1e8 ? 6 : c.tokens >= 1e7 ? 4.5 : c.tokens >= 1e6 ? 3.5 : 2.5);
    const deepest = Math.min(SWARM_FOLD, Math.max(0, ...children.map((c) => c.length)));
    swarmH = SWARM_TOP + 10 + deepest * SWARM_PITCH + 20;
    swarm = keepSwarm({
      width: w, height: swarmH,
      from: dayText(localDay(t0, offset)), to: dayText(localDay(t1, offset)),
      parents: parents.map((p, i) => ({ x: x(p.at), r: r(p), ore: oreOf(p.vendor), children: children[i]!.map((c) => ({ r: 2.4, ore: oreOf(c.vendor) })) })),
    });
  }

  const tools = new Map<string, { calls: number; errors: number }>();
  for (const c of here) {
    for (const [t, k] of Object.entries(c.tools ?? {})) { const x = tools.get(t) ?? { calls: 0, errors: 0 }; x.calls += k; tools.set(t, x); }
    for (const [t, k] of Object.entries(c.toolErrors ?? {})) { const x = tools.get(t) ?? { calls: 0, errors: 0 }; x.errors += k; tools.set(t, x); }
  }
  const models = detail?.model_mix && detail.model_mix.length > 0
    ? detail.model_mix.slice(0, 6).map((mx) => fig(mx.name, `${thousands(Number(mx.conversations ?? 0))} conv · ${typeof mx.cost === 'number' ? dollars(mx.cost) : '–'}`, safe(`model:${mx.name.toLowerCase()}`, mx.name), known(VENDOR_MARKS, vendorOf(mx.name))))
    : [...new Map(here.map((c) => [c.model, here.filter((x) => x.model === c.model)])).entries()]
      .sort((a, b) => b[1].length - a[1].length || cmpName(a[0], b[0])).slice(0, 6)
      .map(([model, list]) => fig(model, `${thousands(list.length)} conv`, safe(`model:${model.toLowerCase()}`, model), known(VENDOR_MARKS, vendorOf(model))));
  return {
    ready: true,
    name,
    path,
    sentence,
    remote: typeof detail?.git_remote === 'string' ? detail.git_remote : '',
    days: here.length > 0 ? strip(here, first, last, 60, weigh, offset) : [],
    models,
    tools: [...tools.entries()].sort((a, b) => b[1].calls - a[1].calls || cmpName(a[0], b[0])).slice(0, 6)
      .map(([t, x]) => fig(t, `${thousands(x.calls)}${x.errors > 0 ? ` · ${thousands(x.errors)}†` : ''}`, safe(`tool:${t.toLowerCase()}`, t))),
    labels: (detail?.tags ?? []).slice(0, 8).map((t) => fig(t.name, thousands(Number(t.count ?? 0)), safe(`tag:${t.name}`, t.name))),
    swarm,
    swarmH,
    swarmNote: parents.length === 0 ? 'no swarms' : `${noun(parents.length, 'parent', 'parents')} · ${noun(n, 'sub-agent', 'sub-agents')}${n > SWARM_FOLD ? ` · past ${SWARM_FOLD}, a count` : ''}`,
  };
}

/** The floors opened in place (names joined by `|`), each with its sheet. Opening a floor never re-sifts. */
export const floors: Sources['floors'] = async ([open, stack, draft, weigh, width, offset, epoch]) => {
  const names = open === '' ? [] : open.split('|');
  const sift = await sifted(stack, draft, epoch, offset);
  const pathOf = (name: string) => {
    const paths = new Map<string, number>();
    for (const c of sift.kept) if (c.name === name) bump(paths, c.workspace, 1);
    return [...paths.entries()].sort((a, b) => b[1] - a[1] || cmpName(a[0], b[0]))[0]?.[0] ?? '';
  };
  return Promise.all(names.map(async (name) => {
    const path = pathOf(name);
    const detail = path === '' ? null : await detailOf(path).catch(() => null);
    return floorSheetOf(name, path, sift.kept, sift.all, detail, normal(weigh), offset, measures(width, stack).figW);
  }));
};

/** The assay's other sources, for app.ts's roster. */
export const assaySources = { plateAim, floors };

/** For the plates' tests. */
export { flowRecords, cardOf, daysPlate };
export type { StageName };
