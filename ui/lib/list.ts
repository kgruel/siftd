// The list: what a sift keeps, as rows you can reach.
//
// About 21,000 conversations is the real case, so the view is never given the list. A sift lays
// it (`layList`): which conversations fold under which row, how many rows there are, and how far
// down each one stands. The view holds a number for it (`listSeq`) and asks for the rows round
// where it is scrolled to (`listRows`); only those are made and only those are mounted. What is
// above and below them is one empty box each, as tall as the rows it stands for, so the
// scrollbar is the whole list's and the page stays about forty rows whatever is kept.
//
// Three things fold rows, and they are one mechanism (`Thread`): a parent and its kept
// sub-agents, a parent a filter holds back (a ghost) over its kept ones, and a run: conversations
// a machine launched one after another with the same words. All three are a view of what is kept,
// derived on every sift and stored nowhere.
import { whoSaid } from './people';
import type { Result, Sources } from '../app.contract.d.ts';
import { calledOf, projectSaid, sentAs, STEM } from './columns';
import { SET_ASIDE, type Conversation, type Sifted } from './corpus';
import { compact, dollars, group, plural, shortWhen } from './format';
import { isOwnTag, tagSaid } from './filter';
import { PAGE, type Quote } from './search';
import { ROW, harnessKey, harnessName, narrowRow } from './table';

type List = Result<'listRows'>;
export type Row = List['rows'][number];
type Laid = Pick<Result<'sift'>, 'listSeq' | 'rows' | 'gutter' | 'step' | 'page' | 'openRow' | 'openTop' | 'panRow' | 'panTop' | 'openAt' | 'prevId' | 'nextId'>;

/** A swarm opens by itself when this few conversations are kept. A run does not: its rows say the same thing. */
export const OPEN_BELOW = 12;
/**
 * What makes a run: this many or more, alike for this many characters, each begun this soon after the one before, in one
 * project. Not in one folder: a machine that launches many at once gives each a worktree of its own, and that is one run.
 */
export const RUN = { least: 3, alike: STEM, gap: 30 * 60_000 } as const;

// ---- What folds ------------------------------------------------------------------------------

export interface Thread {
  head: Conversation;
  /** The head is not kept: it only introduces its kept children. And whether that is because it is set aside. */
  ghost: boolean;
  aside: boolean;
  /** A run: `head` is the first of it, `kids` the rest. Otherwise `kids` are the head's kept sub-agents. */
  run: boolean;
  /** A run's in the order they were launched; sub-agents in the list's own order, as its head states it. */
  kids: Conversation[];
  /** How many there are of them in the archive, kept or not: the head's sub-agents, or the whole run. */
  of: number;
}

interface Kinship {
  /** Per conversation: where the parent that spawned it stands in the corpus, or -1. */
  parent: Int32Array;
  /** Per conversation: how many sub-agents it has. */
  subs: Int32Array;
  /** Per conversation: which run it is of, or -1; and how many each run is. */
  run: Int32Array;
  runs: number[];
}
const kinships = new WeakMap<readonly Conversation[], Kinship>();

/** Who folds under whom, over the whole corpus: read once a load, since no sift changes it. */
function kinshipOf(all: readonly Conversation[]): Kinship {
  let k = kinships.get(all);
  if (k) return k;
  const at = new Map(all.map((c, i) => [c.id, i]));
  const parent = new Int32Array(all.length).fill(-1), subs = new Int32Array(all.length);
  all.forEach((c, i) => {
    let p = c.kin === 'subagent' && c.parent !== '' ? at.get(c.parent) : undefined;
    if (p === undefined || p === i) return;
    // A sub-agent's own sub-agents stand under the conversation it all began with.
    for (let up = 0; up < 8; up++) {
      const above: Conversation = all[p]!, q: number | undefined = above.kin === 'subagent' && above.parent !== '' ? at.get(above.parent) : undefined;
      if (q === undefined || q === i || q === p) break;
      p = q;
    }
    parent[i] = p;
    subs[p]!++;
  });
  const same = new Map<string, number[]>();
  for (let i = all.length - 1; i >= 0; i--) {
    const c = all[i]!;
    if (c.parent !== '' || subs[i]! > 0 || c.at === 0 || c.stem === '') continue;
    const key = `${c.owner}\n${c.harness}\n${c.name}\n${c.stem}`;
    const group = same.get(key);
    if (group) group.push(i); else same.set(key, [i]);
  }
  // Whether two were launched together does not turn on what a sift keeps, so it is settled here.
  const run = new Int32Array(all.length).fill(-1), runs: number[] = [];
  for (const group of same.values()) {
    for (let from = 0, j = 1; j <= group.length; j++) {
      if (j < group.length && all[group[j]!]!.at - all[group[j - 1]!]!.at <= RUN.gap) continue;
      if (j - from >= RUN.least) { for (let m = from; m < j; m++) run[group[m]!] = runs.length; runs.push(j - from); }
      from = j;
    }
  }
  k = { parent, subs, run, runs };
  kinships.set(all, k);
  return k;
}

/**
 * The kept conversations as threads, in the order the list reads them: by their head's start,
 * newest first, or by the best rank of any of its members when a `~` filter stands. A child whose
 * parent is not in the archive stands alone.
 */
export function threadsOf({ all, band, specs }: Pick<Sifted, 'all' | 'band' | 'specs'>, rank?: ReadonlyMap<string, number>): Thread[] {
  const { parent, subs, run, runs } = kinshipOf(all), n = all.length, kept = specs.length;
  // A run is headed by the first of it that is kept, which the corpus, newest first, reads last.
  const inRun = new Int32Array(runs.length), first = new Int32Array(runs.length);
  for (let i = 0; i < n; i++) if (run[i]! >= 0 && band[i] === kept) { inRun[run[i]!]!++; first[run[i]!] = i; }
  const folds = (i: number) => run[i]! >= 0 && inRun[run[i]!]! >= RUN.least;
  const heads = new Uint8Array(n), kids = new Map<number, Conversation[]>();
  for (let i = 0; i < n; i++) {
    if (band[i] !== kept) continue;
    const h = parent[i]! >= 0 ? parent[i]! : folds(i) ? first[run[i]!]! : i;
    if (h === i) { heads[i] = 1; continue; }
    heads[h] = 1;
    const mine = kids.get(h);
    if (mine) mine.push(all[i]!); else kids.set(h, [all[i]!]);
  }
  const of = (c: Conversation) => rank?.get(c.id) ?? Infinity, began = (a: Conversation, b: Conversation) => a.at - b.at || (a.id < b.id ? -1 : 1);
  // What a search ranked first, then what it did not, the last begun first.
  const listed = (a: Conversation, b: Conversation) => (of(a) === of(b) ? began(b, a) : of(a) - of(b));
  for (const [h, mine] of kids) if (mine.length > 1) mine.sort(folds(h) ? began : listed);
  // The corpus is newest first, so its heads, read in its order, are the list's order.
  const list: Thread[] = [], none: Conversation[] = [];
  for (let h = 0; h < n; h++) if (heads[h]) list.push({ head: all[h]!, ghost: band[h] !== kept, aside: band[h] === SET_ASIDE, run: folds(h), kids: kids.get(h) ?? none, of: folds(h) ? runs[run[h]!]! : subs[h]! });
  if (rank) {
    const best = new Map(list.map((t) => [t, t.kids.reduce((r, k) => Math.min(r, of(k)), t.ghost ? Infinity : of(t.head))]));
    list.sort((a, b) => best.get(a)! - best.get(b)! || b.head.at - a.head.at);
  }
  return list;
}

/** `+id` unfolded, `-id` folded: what a person set, over the default. */
export function foldChoices(written: string): Map<string, boolean> {
  const out = new Map<string, boolean>();
  for (const part of String(written ?? '').split(',')) {
    if (part.length > 1 && (part[0] === '+' || part[0] === '-')) out.set(part.slice(1), part[0] === '+');
  }
  return out;
}

// ---- A row -----------------------------------------------------------------------------------

/** Siftd's own tags on a conversation, in words. */
export const ownSaid = (tags: readonly string[]): string => tags.filter(isOwnTag).map(tagSaid).join(', ');

/** A conversation as a row. `why` is a tray's reason its filter holds this one, or a `~` filter's score in the list. `over` makes it a thread's row. */
export function toRow(c: Conversation, epoch: number, zone: string, why = '', over: Partial<Row> = {}): Row {
  return {
    at: 0,
    id: c.id,
    workspace: projectSaid(c.name),
    who: whoSaid(c),
    owner: c.owner,
    task: '',
    opening: c.title || c.agent,
    when: shortWhen(c.at, epoch, zone),
    model: c.model,
    via: harnessKey(c.harness),
    viaName: harnessName(c.harness),
    by: c.vendor,
    ore: c.ore,
    turns: plural(c.turns, 'turn'),
    tokens: compact(c.tokens),
    cost: c.cost === null ? '' : dollars(c.cost),
    tags: c.tags.filter((tag) => !isOwnTag(tag)),
    own: ownSaid(c.tags),
    why,
    fold: '',
    swarm: 0,
    swarmOf: 0,
    run: false,
    sum: false,
    child: false,
    ghost: '',
    agent: '',
    failed: 0,
    parentAt: -1,
    said: '',
    before: '',
    hit: '',
    after: '',
    ...over,
  };
}


/** What stands for one the search said nothing of; '' when no meaning stands. */
const unscored = ({ scores }: Laying): string => (scores === null ? '' : '–');
/** How well a conversation answers the meaning that stands, as its row says it. */
function scoreSaid(list: Laying, c: Conversation, sign = ''): string {
  const score = list.scores?.get(c.id);
  return score === undefined ? unscored(list) : `${list.scored}, ${sign}${score.toFixed(2)}`;
}
/** A folded thread stands where the best of it does, so that one's score is the row's, with the thread's sign when it is not the head's own. */
function bestSaid(list: Laying, t: Thread): string {
  const of = (c: Conversation) => list.scores?.get(c.id) ?? -Infinity, best = t.kids.reduce((a, b) => (of(b) > of(a) ? b : a), t.head);
  return scoreSaid(list, best, best === t.head ? '' : t.run ? '×' : '◆');
}

/** A thread's own row: its figures are the whole thread's while it is folded. */
function headRow(t: Thread, open: boolean, list: Listing): Row {
  const { epoch, zone } = list;
  // None of the agents it sent out is kept (`has:agents` keeps none): it still sent them, and there is nothing to unfold.
  if (t.kids.length === 0) return toRow(t.head, epoch, zone, scoreSaid(list, t.head), t.of > 0 && !t.run ? { swarm: t.of, swarmOf: t.of, said: `${plural(t.of, 'sub-agent')}, none kept` } : {});
  const swarm = t.run ? t.kids.length + 1 : t.kids.length, of = t.of;
  const some = of === swarm ? '' : `${group(swarm)} of `;
  const count = t.run ? `${some === '' ? 'A' : `${some}a`} batch of ${plural(of, 'conversation')}` : `${some}${plural(of, 'sub-agent')}`;
  const head = toRow(t.head, epoch, zone, t.ghost ? unscored(list) : open ? scoreSaid(list, t.head) : bestSaid(list, t), {
    fold: t.ghost ? '' : open ? 'open' : 'closed',
    swarm,
    swarmOf: of,
    run: t.run,
    ghost: !t.ghost ? '' : t.aside ? 'set aside' : 'held back',
    said: t.ghost ? `${t.aside ? 'Set aside' : 'Held back by a filter'}; ${count} kept` : `${count}, ${open ? 'unfolded' : 'folded'}`,
  });
  if (!t.ghost && !open) {
    const group = [t.head, ...t.kids], priced = group.filter((c) => c.cost !== null);
    head.sum = true;
    head.tokens = compact(group.reduce((sum, c) => sum + c.tokens, 0));
    head.cost = priced.length === 0 ? '' : dollars(priced.reduce((sum, c) => sum + c.cost!, 0));
  }
  return head;
}

function kidRow(t: Thread, k: number, parentAt: number, list: Listing): Row {
  const c = t.kids[k]!, { epoch, zone } = list;
  if (t.run) return toRow(c, epoch, zone, scoreSaid(list, c), { child: true, run: true, parentAt, said: `${group(k + 2)} of ${group(t.kids.length + 1)} in this batch` });
  const { task, title } = sentAs(c);
  return toRow(c, epoch, zone, scoreSaid(list, c), { child: true, task, opening: title, agent: c.agent, failed: c.errors, parentAt, said: `Sub-agent of ${calledOf(t.head).slice(0, 60)}` });
}

// ---- The passages ----------------------------------------------------------------------------
// Why a row is here (`passages`, lib/sift.ts) is asked about the rows near the screen and arrives
// after they are drawn; a row stands taller by a line once its own is in. They are kept here, by
// what they are of, so the rows' heights and the rows themselves read the same ones; `edition`
// goes up when some arrive and is how the view asks for its rows again.

const NO_PASSAGES: ReadonlyMap<string, Quote> = new Map();
/** The last few words' and meanings', the newest last: a draft's are looked at again when it is stood up. */
const passages = new Map<string, Map<string, Quote>>();
const REMEMBERED = 6;
let edition = 0;

/** Keep the passages found for what is sought; answers the edition of all there are. */
export function keepPassages(sought: string, found: readonly Quote[]): number {
  let of = passages.get(sought);
  const fresh = found.filter((q) => (q.hit !== '' || q.before !== '') && !of?.has(q.id));
  if (fresh.length === 0) return edition;
  if (!of) passages.set(sought, of = new Map());
  for (const q of fresh) of.set(q.id, q);
  if (passages.size > REMEMBERED) passages.delete(passages.keys().next().value!);
  return ++edition;
}
const passagesFor = (sought: string) => passages.get(sought) ?? NO_PASSAGES;

// ---- The list, laid --------------------------------------------------------------------------

export interface Laying {
  /** Which rows stand here: the side list's, the pan's, or so few that all are mounted. */
  kind: 'rail' | 'pan' | 'whole';
  /** A narrow window's rows wrap, so each is as tall as what it says. */
  wide: boolean;
  /** What a person folded and unfolded (`foldChoices`). */
  folds: string;
  /** Few enough are kept for a swarm to stand open by itself. */
  few: boolean;
  /** The conversation being read, or ''; and the one the reading began with. */
  openId: string;
  began: string;
  /** The word or meaning the rows' passages are of, or ''. */
  sought: string;
  epoch: number;
  zone: string;
  /** The window's width, and the height of the box the list scrolls in. */
  width: number;
  port: number;
  /** What the search for the `~` filter that stands gave each conversation (null: none stands), and what such a figure is called. */
  scores: ReadonlyMap<string, number> | null;
  scored: string;
}

interface Listing extends Laying {
  seq: number;
  threads: readonly Thread[];
  /** Per row: its thread, and which of the thread's kids it is (-1: the head). */
  thread: Int32Array;
  kid: Int32Array;
  gutter: boolean;
  /** Every row's top and, last, the list's height; read again when passages arrive. */
  tops: { edition: number; at: Float64Array };
  /** The last scroll it was asked about, and how far its rows have gone down since that was read. */
  read: { y: number; since: number };
  /** The rows made so far, for the passages in `tops`. */
  made: Map<number, Row>;
}

/** The lists of the last few sifts, as the field keeps its targets: a draft's answer may never be committed. */
const KEEP = 4;
const listings: Listing[] = [];
let nextSeq = 1;

const rowsIn = (threads: readonly Thread[], open: (t: Thread) => boolean) => threads.reduce((n, t) => n + 1 + (open(t) ? t.kids.length : 0), 0);

/** The row a conversation is on, and that row's top: its own, or its folded thread's. Row -1 when it is not in the list. */
function placeOf(threads: readonly Thread[], id: string, open: (t: Thread) => boolean, height: (c: Conversation, child: boolean) => number): { row: number; top: number } {
  let row = 0, top = 0;
  for (const t of threads) {
    if (t.head.id === id) return { row, top };
    const k = t.kids.length === 0 ? -1 : t.kids.findIndex((c) => c.id === id);
    if (k >= 0 && !open(t)) return { row, top };
    row++; top += height(t.head, false);
    if (!open(t)) continue;
    for (let j = 0; j < t.kids.length; j++) {
      if (j === k) return { row, top };
      row++; top += height(t.kids[j]!, true);
    }
  }
  return { row: -1, top: 0 };
}

/** Lay a sift's threads as rows, and say of the whole what the view needs before it asks for any. */
export function layList(threads: readonly Thread[], laying: Laying): Laid {
  const { openId, began, few, port } = laying, choices = foldChoices(laying.folds), reading = openId !== '';
  const inPan = (t: Thread) => t.kids.length > 0 && (t.ghost || (choices.get(t.head.id) ?? (few && !t.run)));
  const holding = (id: string) => (t: Thread) => inPan(t) || (id !== '' && t.kids.some((k) => k.id === id));
  const open = reading ? holding(openId) : inPan;

  const count = rowsIn(threads, open);
  const thread = new Int32Array(count), kid = new Int32Array(count);
  let i = 0, gutter = false;
  threads.forEach((t, n) => {
    if (t.kids.length > 0) gutter = true;
    thread[i] = n; kid[i++] = -1;
    if (t.kids.length > 0 && open(t)) for (let k = 0; k < t.kids.length; k++) { thread[i] = n; kid[i++] = k; }
  });
  const list: Listing = { ...laying, seq: nextSeq++, threads, thread, kid, gutter, tops: { edition: -1, at: new Float64Array(0) }, read: { y: 0, since: 0 }, made: new Map() };
  listings.push(list);
  if (listings.length > KEEP) listings.shift();

  const laid: Laid = { listSeq: list.seq, rows: count, gutter, step: ROW.step, page: Math.max(1, Math.floor(port / (laying.wide ? ROW.dense : ROW.narrow)) - 1), openRow: -1, openTop: 0, panRow: -1, panTop: 0, openAt: -1, prevId: '', nextId: threads[0] ? (threads[0].ghost ? threads[0].kids[0]!.id : threads[0].head.id) : '' };
  if (!reading) return laid;

  // The reading order: every kept conversation, folded away or not.
  const ordered: Conversation[] = [];
  for (const t of threads) { if (!t.ghost) ordered.push(t.head); for (const k of t.kids) ordered.push(k); }
  laid.openAt = ordered.findIndex((c) => c.id === openId);
  if (laid.openAt >= 0) { laid.prevId = ordered[laid.openAt - 1]?.id ?? ''; laid.nextId = ordered[laid.openAt + 1]?.id ?? ''; }
  // The side list opens with the conversation the reading began with in the middle of it, and is
  // the person's from then on; and closing it needs that conversation's row back in the pan.
  laid.openRow = placeOf(threads, openId, open, () => ROW.rail).row;
  const first = placeOf(threads, began === '' ? openId : began, holding(began === '' ? openId : began), () => ROW.rail);
  laid.openTop = Math.max(0, Math.round(first.top - (port - ROW.rail) / 2));
  const back = placeOf(threads, openId, inPan, panHeight(laying, gutter));
  laid.panRow = back.row; laid.panTop = back.top;
  return laid;
}

const listOf = (seq: number) => listings.find((l) => l.seq === seq);
const conversationAt = (list: Listing, i: number) => { const t = list.threads[list.thread[i]!]!, k = list.kid[i]!; return k < 0 ? t.head : t.kids[k]!; };

/** How tall a conversation's row stands in the pan, for the passages that are in. */
function panHeight({ wide, width, epoch, zone, sought }: Laying, gutter: boolean): (c: Conversation) => number {
  const of = passagesFor(sought);
  if (wide) return (c) => ROW.dense + (of.has(c.id) ? ROW.passage : 0);
  return (c) => narrowRow(c, width, gutter, epoch, zone) + (of.has(c.id) ? ROW.passageNarrow : 0);
}

/** Every row's top, for the passages that are in. */
function topsOf(list: Listing): Float64Array {
  if (list.tops.edition === edition) return list.tops.at;
  const n = list.thread.length, at = new Float64Array(n + 1), height = list.kind === 'rail' ? () => ROW.rail : panHeight(list, list.gutter);
  for (let i = 0; i < n; i++) at[i + 1] = at[i]! + height(conversationAt(list, i));
  list.tops = { edition, at };
  list.made.clear();
  return at;
}

function rowOf(list: Listing, i: number): Row {
  let row = list.made.get(i);
  if (!row) {
    const t = list.threads[list.thread[i]!]!, k = list.kid[i]!;
    row = k < 0 ? headRow(t, list.kid[i + 1] === 0, list) : kidRow(t, k, i - 1 - k, list);
    row.at = i;
    const quote = list.kind === 'rail' ? undefined : passagesFor(list.sought).get(row.id);
    if (quote) { row.before = quote.before; row.hit = quote.hit; row.after = quote.after; }
    list.made.set(i, row);
  }
  return row;
}

/** The first row that ends below `y`. */
function rowAt(tops: Float64Array, y: number): number {
  let lo = 0, hi = tops.length - 1;
  while (lo < hi) { const mid = (lo + hi) >> 1; if (tops[mid + 1]! > y) hi = mid; else lo = mid + 1; }
  return lo;
}

/**
 * The rows near the screen, for a list scrolled to `y`, or round row `seek` when a key asked for one (-1: none).
 * `y` was read before the passages that have come since, and a page of them may be more than a screen: the rows
 * that stood there are the ones answered, and the page's module scrolls after them.
 */
function windowOf(list: Listing, y: number, seek: number): { from: number; to: number } {
  const was = list.tops.at, tops = topsOf(list), n = list.thread.length, sought = seek >= 0 && seek < n;
  if (list.kind === 'whole') return { from: 0, to: n };
  let since = list.read.y === y ? list.read.since : 0;
  if (was !== tops && was.length > 0) { const r = rowAt(was, y + since); since += tops[r]! - was[r]!; }
  list.read = { y, since };
  y += since;
  const top = sought ? tops[seek]! - list.port : Math.min(y, Math.max(0, tops[n]! - list.port));
  const foot = sought ? tops[seek + 1]! + list.port : top + ROW.step + list.port;
  return { from: Math.min(n - 1, rowAt(tops, Math.max(0, top - ROW.over))), to: Math.min(n, rowAt(tops, foot + ROW.over) + 1) };
}

/**
 * The rows to mount, with the height of what is above and below them. `y` is how far the list is
 * scrolled, to the last ROW.step of it, so a scroll changes the answer a few times a screen and
 * not every frame; ROW.over more are laid each side, so a step's rows are there before they show.
 * `seek` (-1: none) is a row a key asked for that is not mounted: the answer is round that row
 * instead, a screen either way, and the view scrolls to it. `hold` is the selected row, which
 * stays mounted wherever the list is scrolled to, because it may have the focus: when it is out
 * of the answer it is laid beside it, off the screen, and the empty box there is shorter by it.
 * `laid` says which list this is and how far down it each row stands, for the page's module, which
 * keeps the row under the hand where it is when passages arrive above it (modules/web/list.js).
 */
export const listRows: Sources['listRows'] = ([seq, , y, hold, seek]): List => {
  const list = listOf(seq);
  if (!list || list.thread.length === 0) return { from: 0, to: 0, above: 0, below: 0, laid: '', rows: [] };
  const { from, to } = windowOf(list, y, seek), n = list.thread.length, tops = topsOf(list);
  const rows: Row[] = [];
  for (let i = from; i < to; i++) rows.push(rowOf(list, i));
  let above = tops[from]!, below = tops[n]! - tops[to]!;
  if (hold >= 0 && hold < from) { rows.unshift(rowOf(list, hold)); above -= tops[hold + 1]! - tops[hold]!; }
  if (hold >= to && hold < n) { rows.push(rowOf(list, hold)); below -= tops[hold + 1]! - tops[hold]!; }
  return { from, to, above, below, laid: [seq, ...rows.map((r) => tops[r.at]!)].join(' '), rows };
};

/**
 * The conversations whose passages the rows near the screen want, a whole page of them at a time, so
 * a scroll asks once every PAGE rows. None for the side list, which shows no passage, and none for a
 * list that is not of what is `sought` yet; a parent a filter holds back was not found by the words, so
 * it is not asked about.
 */
export function idsRound(seq: number, y: number, seek: number, sought: string): string[] {
  const list = listOf(seq);
  if (!list || list.kind === 'rail' || list.sought !== sought || list.thread.length === 0) return [];
  const { from, to } = windowOf(list, y, seek), ids: string[] = [];
  for (let i = Math.floor(from / PAGE) * PAGE; i < Math.min(list.thread.length, Math.ceil(to / PAGE) * PAGE); i++) {
    if (list.kid[i]! >= 0 || !list.threads[list.thread[i]!]!.ghost) ids.push(conversationAt(list, i).id);
  }
  return ids;
}

/** The row a conversation is on (its folded thread's, when it is folded away), or -1: a grain pressed in the field is found in the list by it. */
export const listRowWith: Sources['listRowWith'] = ([seq, id]) => {
  const list = listOf(seq);
  if (!list) return -1;
  for (let i = 0; i < list.thread.length; i++) {
    const t = list.threads[list.thread[i]!]!;
    if (conversationAt(list, i).id === id || (list.kid[i]! < 0 && list.kid[i + 1] !== 0 && t.kids.some((k) => k.id === id))) return i;
  }
  return -1;
};

/** Every row of a list, for the tests. */
export const allRows = (seq: number): Row[] => { const list = listOf(seq); return list ? Array.from(list.thread, (_, i) => rowOf(list, i)) : []; };
