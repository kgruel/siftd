import type { Result } from '../app.contract.d.ts';
import { ASIDE, asksAside, parseFilter, passes, splitDraft, taggedAside, type FilterSpec } from './filter';
import { askAtlas, atlasAnswer } from './atlas/filter';
import { latestAtlas } from './atlas/data';
import { liveIds, liveIdsNow } from './live';
import { ofFile, touching } from './touched';
import { bearerFor, mend, settled } from './auth';
import { decodeColumns, Unread, type Columns, type Conversation } from './columns';
import { bestOf, forgetSearches, ftsQuery, matching, nearTo, typedSoFar, type Near } from './search';

export { calledOf, projectsAmong, oreOf, toConversation, type Conversation } from './columns';

let API = '';

export function configure(api: string): void {
  API = api;
}

/**
 * A refusal from siftd, with its status. A 401 that a refresh could not mend
 * carries `reason` `signin`, and a 403 `barred`: siftd knows who asks, and they
 * may not. An id that fits several conversations carries `several`, and which
 * they are. The view reads it as `failure(x).code`.
 */
const NO_INDEX: Readonly<Record<string, string>> = { making_index: 'making', index_not_made: 'unmade', newer_index: 'behind' };

export class Refusal extends Error {
  readonly status: number;
  readonly reason: string;
  /** The first of the conversations an id fits, and how many there are; null for any other refusal. */
  readonly several: { ids: string[]; total: number } | null;
  /** siftd's own name for why, and of how many it speaks; '' and 0 where it gives none. */
  readonly kind: string;
  readonly total: number;
  constructor(message: string, status: number, several: Refusal['several'] = null, kind = '', total = 0) {
    super(message);
    this.status = status;
    this.kind = kind;
    this.total = total;
    this.several = several;
    this.reason = status === 401 ? 'signin' : status === 403 ? 'barred' : several ? 'several' : NO_INDEX[kind] ?? '';
  }
}

/** `no-store` unless `init` says otherwise: only the list is worth a browser's keeping (`LIST`). */
function request(path: string, init: RequestInit = {}, bearer: string | null = null): Request {
  return new Request(`${API}${path}`, {
    cache: 'no-store',
    ...init,
    headers: bearer === null ? init.headers : { ...(init.headers as Record<string, string> | undefined), authorization: `Bearer ${bearer}` },
    mode: API === '' ? 'same-origin' : 'cors',
    credentials: API === '' ? 'same-origin' : 'omit',
    redirect: 'error',
  });
}

/**
 * Every request to siftd goes out here: after any sign-in callback's code
 * exchange, with the token on a same-origin `/api/v1/` path (`lib/auth.ts`),
 * and asked once more, never twice, when a 401 was mended.
 */
async function send(path: string, init: RequestInit, timeout: number): Promise<Response> {
  await settled();
  const sent = bearerFor(API, path);
  const response = await fetch(request(path, init, sent), { exactTimeout: timeout });
  if (response.status !== 401 || !(await mend(sent))) return response;
  return await fetch(request(path, init, bearerFor(API, path)), { exactTimeout: timeout });
}

const where = (path: string) => path.split('?')[0];

const refused = (status: number, path: string, said = '', several: Refusal['several'] = null, kind = '', total = 0) =>
  new Refusal(status === 401 ? 'siftd asks you to sign in.' : said || `siftd answered ${status} for ${where(path)}`, status, several, kind, total);

async function severalIn(response: Response): Promise<Refusal['several']> {
  if (response.status !== 400) return null;
  const said: any = await response.json().catch(() => null);
  if (said?.kind !== 'ambiguous_prefix' || !Array.isArray(said.matched_ids) || said.matched_ids.length === 0) return null;
  return { ids: said.matched_ids.map(String), total: Math.max(said.matched_ids.length, Number(said.total) || 0) };
}

const CORPUS_WAIT = 180_000;

export async function getJson<T>(path: string, timeout = 30_000): Promise<T> {
  const response = await send(path, {}, timeout);
  if (!response.ok) throw refused(response.status, path, '', await severalIn(response));
  return await response.json() as T;
}

/** A file siftd makes: its text, under the name the answer gives it. */
export async function getFile(path: string): Promise<{ name: string; text: string }> {
  const response = await send(path, {}, 120_000);
  if (!response.ok) throw refused(response.status, path);
  const named = /filename\*=UTF-8''([^;]+)/i.exec(response.headers.get('content-disposition') ?? '');
  if (!named) throw new Refusal('This siftd is older than its page, and has no file to give.', response.status);
  return { name: decodeURIComponent(named[1]!), text: await response.text() };
}

/** A JSON POST. A refusal throws the server's own words when it sent any (`error`, or a 403's `detail`), with its `kind` and `total`. */
export async function postJson<T>(path: string, body: unknown, timeout = 30_000): Promise<T> {
  const response = await send(path, {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify(body),
  }, timeout);
  const text = await response.text();
  if (!response.ok) {
    let said = '', kind = '', total = 0;
    try {
      const reply = JSON.parse(text) as { error?: unknown; detail?: unknown; kind?: unknown; total?: unknown };
      const words = reply?.error ?? reply?.detail;
      if (typeof words === 'string') said = words;
      if (typeof reply?.kind === 'string') kind = reply.kind;
      total = Number(reply?.total) || 0;
    } catch {   }
    throw refused(response.status, path, said, null, kind, total);
  }
  return (text.trim() === '' ? null : JSON.parse(text)) as T;
}


const sent = new WeakMap<readonly Conversation[], ReadonlyMap<string, readonly string[]>>();

/**
 * Who sent out whom: for each conversation that sent any sub-agent itself, their ids, in the corpus's order. A fork
 * is a child too, and no agent. The one place that says what is a conversation's agent: `has:agents` keeps those that
 * have an entry here, the cards count it, and a project goes down it. Built once per corpus load: the array is its key.
 */
export function agentsSent(all: readonly Conversation[]): ReadonlyMap<string, readonly string[]> {
  let by = sent.get(all);
  if (!by) {
    const made = new Map<string, string[]>();
    for (const c of all) {
      if (c.parent === '' || c.kin !== 'subagent') continue;
      const agents = made.get(c.parent);
      if (agents) agents.push(c.id); else made.set(c.parent, [c.id]);
    }
    sent.set(all, by = made);
  }
  return by;
}

/** The ids of the conversations that sent out at least one sub-agent. */
export const agentParents = (all: readonly Conversation[]): Set<string> => new Set(agentsSent(all).keys());

/**
 * Every conversation, as columns. The browser keeps the answer and asks again each time (`no-cache`): when
 * nothing was written to the index since, siftd says so in a few bytes and the kept answer stands.
 */
const LIST = '/api/v1/conversations?shape=columns&n=0';

/** The list as siftd answered it once. The page shows one of these, whole, until it takes the next. */
interface Edition {
  /** Counts them, from 1. */
  seq: number;
  /** The answer's own name for itself (its ETag); '' when it gave none, and once the page has changed what is in it. */
  tag: string;
  /** Which ask it answers, or was last said to be the answer to (`asks`). */
  asked: number;
  /** Newest first. */
  all: Conversation[];
  byId: Map<string, Conversation>;
}

let shown: Edition | null = null;
/** One read since, that waits to be taken. */
let waiting: Edition | null = null;
let editions = 0;
let asking: Promise<void> | null = null;
let asks = 0;
/** Counts the page's own writes that siftd has taken: tags, projects and erasures alike. A list that was asked for before the last of them may not have it, and is not shown. */
let writes = 0;
/** A write moved more than the page can work out: the next list that is read is shown at once, whoever's hand is on this one. */
let due = false;
/** What `pourNews` last said. */
let told: Result<'pour'> | null = null;

const edition = (list: Conversation[], tag: string, asked: number): Edition => {
  // siftd sends it so, and a list left as it came keeps what its columns said of it (`alikeIn`).
  if (list.some((c, i) => i > 0 && c.at > list[i - 1]!.at)) list = [...list].sort((a, b) => b.at - a.at);
  return { seq: ++editions, tag, asked, all: list, byId: new Map(list.map((c) => [c.id, c])) };
};

/** Reads the list, to wait until it is taken. One that a write has overtaken meanwhile is not kept. */
async function readList(): Promise<void> {
  const since = writes, asked = ++asks;
  const response = await send(LIST, { cache: 'no-cache' }, CORPUS_WAIT);
  // It says so when there is no index to list from, and whether it is making one.
  if (!response.ok) throw refused(response.status, LIST, '', null, String((response.status === 503 ? await response.json().catch(() => null) : null)?.kind ?? ''));
  const tag = response.headers.get('etag') ?? '';
  // Known by its name: its body need not be read again.
  const known = tag === '' ? null : [shown, waiting].find((e) => e?.tag === tag);
  if (since !== writes || known) void response.body?.cancel();
  if (since !== writes) return;
  if (known) { known.asked = asked; if (known === shown) waiting = null; return came(); }
  // A page or a file that something else sent in siftd's place is an answer too, and not columns; a body cut short is none.
  const answer = await response.json().catch((e: unknown) => { if ((e as Error)?.name === 'SyntaxError') return null; throw e; });
  if (since !== writes) return;
  waiting = edition(decodeColumns(answer as Columns), tag, asked);
  came();
}
/** The list is as siftd has it now. */
function came(): void { if (due) { due = false; takeEdition(Infinity); } }

/**
 * A read, and one more where a write overtook it, whether it came or failed: what it was asked for is still wanted.
 * One that is overtaken again is left to the next ask, which is never long in coming, so that writes that go on do not
 * keep the page asking.
 */
async function askAnew(): Promise<void> {
  const since = writes;
  try { await readList(); } catch (error) { if (since === writes) throw error; }
  if (since !== writes) await readList();
}
/** Ask for the list, once however many callers want it now. */
function askList(): Promise<void> {
  asking ??= askAnew().finally(() => { asking = null; });
  return asking;
}

/**
 * Ask before the view does: the page's program takes longer to start than siftd to answer, so the answer is here when
 * the first `pour` wants it. One that fails is not said: that `pour` asks again and says it.
 */
export function askEarly(): void { askList().catch(() => {}); }

/** Show the newest edition read, if it is no later than `seq`. What was searched in the one before is asked again. */
export function takeEdition(seq: number): void {
  if (waiting === null || waiting.seq > seq) return;
  if (shown !== null) forgetAnswers();
  shown = waiting;
  waiting = null;
}

/** The conversations the page shows, newest first, or null before the first answer. */
export const corpusNow = (): Conversation[] | null => shown?.all ?? null;

/** The same, once there are any. The first answer is asked for once; a failed ask is not kept. */
export async function loadCorpus(): Promise<Conversation[]> {
  while (shown === null) {
    await askList();
    takeEdition(Infinity);
  }
  return shown.all;
}

/** Whether the filter nobody writes holds it back (lib/filter.ts `ASIDE`). A running session has no reply yet, and is no noise. */
export const setAside = (c: Conversation): boolean => !passes(ASIDE, c, 0, 'UTC', taggedAside(c) ? liveIdsNow() : null);
/** In the last edition, and not set aside there: one that was, and has its reply now, is news. */
const inView = (c: Conversation | undefined): boolean => c !== undefined && !setAside(c);

/**
 * Ask whether there is anything new. The first answer is shown at once; a later one waits, and is counted, until the
 * view takes it (`takeEdition`), because only the view knows whose hand is on the list. Once something is shown, a
 * failed ask says so in `trouble` and changes nothing else. Told the same, it answers the same object, and nothing is
 * drawn.
 */
export async function pourNews(): Promise<Result<'pour'>> {
  let trouble = '';
  try { await (shown === null ? loadCorpus() : askList()); } catch (error) {
    if (shown === null) throw error;
    trouble = (error instanceof Refusal || error instanceof Unread) && error.reason !== '' ? error.reason : 'silent';
  }
  const old = shown!.byId;
  const now = {
    shown: shown!.seq,
    newest: (waiting ?? shown!).seq,
    fresh: waiting === null ? 0 : waiting.all.reduce((n, c) => n + (setAside(c) || inView(old.get(c.id)) ? 0 : 1), 0),
    trouble,
  };
  return told = told && now.shown === told.shown && now.newest === told.newest && now.trouble === told.trouble ? told : now;
}

/** For tests: answer from these instead of the network (null forgets them). Either way every kept search is forgotten. */
export function seedCorpus(conversations: readonly Conversation[] | null): void {
  forgetAnswers();
  waiting = null;
  whole = null;
  due = false;
  shown = conversations === null ? null : edition([...conversations], '', ++asks);
}

/** One the page shows, without waiting for the corpus. */
export function conversationNow(id: string): Conversation | undefined { return shown?.byId.get(id); }

export async function findConversation(id: string): Promise<Conversation | undefined> {
  await loadCorpus();
  return shown?.byId.get(id);
}

/** Tags with this one put on, or taken off. */
export const tagsWith = (tags: readonly string[], tag: string, on: boolean): string[] =>
  !on ? tags.filter((t) => t !== tag) : tags.includes(tag) ? [...tags] : [...tags, tag];

/**
 * After a tag was put on a conversation or taken off, that and nothing else is changed in its row: in the list shown and
 * in one that waits, for both were read before it. Neither is what its ETag names any more, so the next answer is read,
 * and believed whatever it says. The page waits for no list here, and none moves under a hand.
 */
export function putTag(id: string, tag: string, on: boolean): void {
  writes++;
  for (const list of [shown, waiting]) {
    const c = list?.byId.get(id);
    if (c) c.tags = tagsWith(c.tags, tag, on);
    if (list) list.tag = '';
  }
}

/**
 * Asked for as a conversation is read: which tags are on it since. None while the list shown is no later than that, for
 * then what was read knows better; once a later one is shown, those of its row.
 */
export function tagsSince(id: string): () => readonly string[] | undefined {
  const since = asks;
  return () => (shown !== null && shown.asked > since ? shown.byId.get(id)?.tags : undefined);
}

/** After an erasure: the list without them, at once. One read before it, waiting or on its way, is not shown. */
export function dropConversations(ids: readonly string[]): void {
  writes++;
  waiting = null;
  if (shown === null) return;
  const gone = new Set(ids);
  forgetAnswers();
  shown = edition(shown.all.filter((c) => !gone.has(c.id)), '', shown.asked);
}

/** After something was said that many conversations go by: the list as siftd has it now, shown as soon as it is read, though that takes more than one ask. */
export async function renewCorpus(): Promise<void> {
  writes++;
  waiting = null;
  due = true;
  await askList();
}

/** What was found in one edition says nothing of the next. */
function forgetAnswers(): void {
  forgetSearches();
  answers.clear();
  sought++;
}


/** A stack as the address writes it: tokens joined by `|`. */
export const splitStack = (stack: string): string[] =>
  stack === '' ? [] : stack.split('|').map((t) => t.trim()).filter((t) => t !== '');

/** What the server said to one filter: the ids it found, and for a filter the list is ranked by, their order. */
interface Answered { found: Set<string> | null; failed: boolean; near: Near | null; best: Near | null; resurveyed?: boolean }
const ANSWERED: Answered = { found: null, failed: false, near: null, best: null };
const FAILED: Answered = { ...ANSWERED, failed: true };

/** What a filter needs of the server: its name, how to ask, and for one the page may already hold, that answer. */
interface Question { key: string; ask: () => Promise<Answered>; here?: () => Answered | null }

/** Each answer, by what was asked. It is here or it is not, so a sift never waits for one. */
const answers = new Map<string, Answered>();
/** Counts the edition the searches are of, and the answers that have come. */
let sought = 0, landed = 0;

/** null when the page can answer this filter alone. `typing`: its last word may not be finished. `ranks`: the list is to be in this filter's order. */
function questionOf(spec: FilterSpec, token: string, typing: boolean, ranks: boolean): Question | null {
  if (spec.kind === 'is' && spec.value === 'live') {
    const said = (ids: Set<string>): Answered => ({ ...ANSWERED, found: ids });
    return { key: 'live', ask: async () => said(await liveIds()), here: () => { const ids = liveIdsNow(); return ids && said(ids); } };
  }
  if (spec.kind === 'atlas') {
    // A sheet that is here answers at once: a claim is drawn with the hand on it.
    return { key: `atlas ${token}`, ask: async () => ({ ...ANSWERED, ...await askAtlas(spec.token) }), here: () => { const sheet = latestAtlas(), said = sheet.status === 'ready' ? atlasAnswer(spec.token, sheet) : null; return said && { ...ANSWERED, ...said }; } };
  }
  if (spec.kind === 'near' && !typing) return { key: `near ${spec.value}`, ask: async () => { const near = await nearTo(spec.value); return { ...ANSWERED, found: new Set(near.ids), near, best: near }; } };
  // Who touched a file; one with no name yet is nobody's to answer.
  if (ofFile(spec)) return spec.value === '' ? null : { key: `${spec.kind} ${spec.value}`, ask: async () => ({ ...ANSWERED, found: (await touching(spec)).ids }) };
  const words = !typing || spec.kind !== 'text' ? spec.value : typedSoFar(spec.value), query = spec.kind === 'text' ? ftsQuery(words) : '';
  if (query === '') return null;
  // One that cannot be ranked leaves the list newest first.
  if (ranks) return { key: `best ${query}`, ask: async () => { const [found, best] = await Promise.all([matching(words), bestOf(words).catch(() => null)]); return { ...ANSWERED, found, best }; } };
  return { key: `text ${query}`, ask: async () => ({ ...ANSWERED, found: await matching(words) }) };
}
const hereOf = (q: Question): Answered | null => q.here?.() ?? answers.get(q.key) ?? null;

/**
 * The filters that stand and those the draft would stand, as tokens. `committed` of them stand. The draft's last, at
 * `typing` (-1: there is no draft), is the one the hand is on; the ones before it are as they will stand.
 */
export interface Tokens { tokens: string[]; committed: number; typing: number }
export function tokensOf(stack: string, draft: string): Tokens {
  const stood = splitStack(stack), tokens = [...stood, ...splitDraft(draft)];
  return { tokens, committed: stood.length, typing: tokens.length > stood.length ? tokens.length - 1 : -1 };
}

interface Asked extends Tokens { stack: string; draft: string; specs: FilterSpec[]; ranks: number; questions: (Question | null)[] }

/**
 * A stack and a draft, read. `order` is the list's as the address has it: a meaning reads best first unless it says
 * `newest`, a word newest first unless it says `best`. `ranks` is the filter whose order that is, -1 for none.
 */
function readStack(stack: string, draft: string, order = ''): Asked {
  const read = tokensOf(stack, draft), { tokens, committed, typing } = read, specs = tokens.map(parseFilter);
  const last = (test: (spec: FilterSpec) => boolean) => specs.findLastIndex((spec, m) => m < committed && !spec.negate && test(spec));
  const near = last((spec) => spec.kind === 'near');
  const ranks = order === 'newest' ? -1 : near >= 0 ? near : order === 'best' ? last((spec) => spec.kind === 'text' && ftsQuery(spec.value) !== '') : -1;
  return { ...read, stack, draft, specs, ranks, questions: specs.map((spec, m) => questionOf(spec, tokens[m]!, m === typing, m === ranks)) };
}

/**
 * Ask the server what this stack needs of it and does not have; one that failed is asked again. Resolves when all of
 * it is here, to a number that changes when any of it came. It never rejects: a search that failed is an answer.
 */
export async function answerStack(stack: string, draft: string, order = ''): Promise<number> {
  const of = sought;
  const open = readStack(stack, draft, order).questions.filter((q): q is Question => q !== null && (hereOf(q)?.failed ?? true));
  if (open.length === 0) return landed;
  await Promise.all(open.map(async (q) => {
    const answer = await q.ask().catch(() => FAILED);
    if (of === sought) answers.set(q.key, answer);
  }));
  return ++landed;
}

export interface Sifted extends Tokens {
  all: Conversation[];
  specs: FilterSpec[];
  /** Per conversation of `all`: the first filter that holds it, or `specs.length` when it passes them all; `SET_ASIDE` for one set aside. */
  band: number[];
  /**
   * Per conversation: were the filter that holds it lifted, the next filter that would
   * hold it too (`specs.length`: none, it would reach the pan). For a kept one, `specs.length`. For one set aside, the
   * first that would hold it.
   */
  next: number[];
  /** Per filter: how many it holds. */
  held: number[];
  /** Per filter: its text search failed (it then passes everything). */
  failed: boolean[];
  /** Per filter: the server has not answered it yet. It then lets through what the last whole answer kept. */
  asking: boolean[];
  /** Per filter: it is not asked about while it is written so (a meaning before Return, a word of a letter or two), so what it would hold is not known. */
  unasked: boolean[];
  /** Per filter: the ids it asked for (null: none, or it failed, or it waits). */
  found: (Set<string> | null)[];
  /** Per filter: a committed `~` filter's answer (rank, scores, whether the server fell back to words); null for any other. */
  near: (Near | null)[];
  /** The order the list is to be in, best first; null for newest first. */
  best: Near | null;
  /** What passes them all, newest first. */
  kept: Conversation[];
  /** What would too and is set aside, newest first: none while the sift asks for such (`asksAside`, lib/filter.ts). And how many are, whatever the sift. */
  aside: Conversation[];
  asideAll: number;
}
/** The band of what the filter nobody writes holds back: before every other, and no bay. */
export const SET_ASIDE = -1;

/** An answer with no filter waiting: what was asked, and what the page goes on showing of it while the next one waits. */
export interface Whole { stack: string; draft: string; kept: readonly Conversation[]; aside: readonly Conversation[]; best: Near | null }
let whole: Whole | null = null;
const NOTHING: Conversation[] = [];

/** The answer before there is one: every filter stands and waits, and nothing has come. */
export function unsifted(stack: string, draft: string): Sifted & { whole: Whole } {
  const { tokens, committed, typing, specs } = readStack(stack, draft);
  return {
    tokens, committed, typing, specs, all: NOTHING, band: [], next: [], kept: [], aside: [], asideAll: 0, best: null, held: specs.map(() => 0), failed: specs.map(() => false),
    asking: specs.map(() => true), unasked: specs.map(() => false), found: specs.map(() => null), near: specs.map(() => null), whole: { stack: '', draft: '', kept: NOTHING, aside: NOTHING, best: null },
  };
}

/** The whole answer: every filter that asks the server is waited for. */
export async function sifted(stack: string, draft: string, epoch: number, zone: string): Promise<Sifted> {
  await loadCorpus();
  // A newer corpus taken meanwhile has forgotten what was asked of this one.
  for (;;) {
    await answerStack(stack, draft);
    const s = siftBy(readStack(stack, draft), epoch, zone, null);
    if (s) return s;
  }
}

/**
 * What the page shows now, or null before there has been a whole answer. A filter that waits for the server holds back
 * only what the last whole answer did not keep, and the list keeps that one's order, so nothing on screen goes away
 * for a question.
 */
export function siftedNow(stack: string, draft: string, order: string, epoch: number, zone: string): (Sifted & { whole: Whole }) | null {
  const asked = readStack(stack, draft, order), s = siftBy(asked, epoch, zone, whole);
  if (s === null) return null;
  if (!s.asking.includes(true)) whole = { stack, draft, kept: s.kept, aside: s.aside, best: s.best };
  return { ...s, whole: whole! };
}

function siftBy({ tokens, committed, typing, specs, ranks, questions }: Asked, epoch: number, zone: string, before: Whole | null): Sifted | null {
  const all = corpusNow();
  if (all === null) return null;
  const parents = specs.some((spec) => spec.kind === 'has' && spec.value === 'agents') ? agentParents(all) : null;
  const given = questions.map((q, m): Answered | null => {
    const spec = specs[m]!;
    const answer = q !== null ? hereOf(q) : spec.kind === 'has' && spec.value === 'agents' ? { ...ANSWERED, found: parents } : spec.kind === 'is' && spec.value === 'aside' ? { ...ANSWERED, found: liveIdsNow() } : ANSWERED;
    if (spec.kind === 'atlas') spec.resurveyed = answer?.resurveyed ?? false;
    // A name nobody touched holds nothing back while it is typed.
    if (ofFile(spec)) spec.unnamed = spec.value === '' || (m === typing && answer?.found?.size === 0);
    return answer;
  });
  // Nor does a whole name that is nobody's yet.
  const unmet = specs.map((spec, m) => m === typing && 'exact' in spec && spec.exact === true && !all.some((c) => passes({ ...spec, negate: false }, c, epoch, zone, null)));
  const asking = given.map((a) => a === null), waits = asking.includes(true);
  if (waits && before === null) return null;
  const last = waits ? new Set([...before!.kept, ...before!.aside].map((c) => c.id)) : null;
  const lets = (m: number, c: Conversation) => { if (unmet[m]) return true; const a = given[m]!; return a === null ? last!.has(c.id) : passes(specs[m]!, c, epoch, zone, a.found); };

  const band: number[] = new Array(all.length);
  const next: number[] = new Array(all.length);
  const held: number[] = specs.map(() => 0);
  const kept: Conversation[] = [], aside: Conversation[] = [];
  // It stands unless the sift asks for what it holds.
  const setting = !specs.some(asksAside), running = liveIdsNow();
  let asideAll = 0;
  for (let i = 0; i < all.length; i++) {
    const c = all[i]!;
    let stop = 0;
    while (stop < specs.length && lets(stop, c)) stop++;
    const noise = !passes(ASIDE, c, epoch, zone, running);
    if (noise) asideAll++;
    if (noise && setting) {
      band[i] = SET_ASIDE;
      next[i] = stop;
      if (stop === specs.length) aside.push(c);
      continue;
    }
    band[i] = stop;
    let then = stop + 1;
    while (then < specs.length && lets(then, c)) then++;
    next[i] = Math.min(then, specs.length);
    if (stop === specs.length) kept.push(c); else held[stop]!++;
  }
  return {
    all, tokens, committed, typing, specs, band, next, held, asking, unasked: specs.map((spec, m) => m === typing && questions[m] === null && (spec.kind === 'near' || spec.kind === 'text' || ofFile(spec))), kept, aside, asideAll,
    failed: given.map((a) => a?.failed ?? false), found: given.map((a) => a?.found ?? null), near: given.map((a) => a?.near ?? null),
    best: waits ? before!.best : given[ranks]?.best ?? null,
  };
}
