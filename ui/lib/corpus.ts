import type { Result } from '../app.contract.d.ts';
import { parseMesh, passes, type MeshSpec } from './mesh';
import { askAtlas, atlasAnswer } from './atlas/mesh';
import { latestAtlas } from './atlas/data';
import { cleanOpening } from './opening';
import { bearerFor, mend, settled } from './auth';
import { decodeColumns, type Columns, type Conversation } from './columns';

export { baseName, oreOf, toConversation, type Conversation } from './columns';

let API = '';

export function configure(api: string): void {
  API = api;
}

/**
 * A refusal from siftd, with its status. A 401 that a refresh could not mend
 * carries `reason` `signin`, which the view reads as `failure(x).code`.
 */
export class Refusal extends Error {
  readonly status: number;
  readonly reason: string;
  constructor(message: string, status: number) {
    super(message);
    this.status = status;
    this.reason = status === 401 ? 'signin' : '';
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

const refused = (status: number, path: string, said = '') =>
  new Refusal(status === 401 ? 'siftd asks you to sign in.' : said || `siftd answered ${status} for ${where(path)}`, status);

const CORPUS_WAIT = 180_000;

export async function getJson<T>(path: string, timeout = 30_000): Promise<T> {
  const response = await send(path, {}, timeout);
  if (!response.ok) throw refused(response.status, path);
  return await response.json() as T;
}

/** A JSON POST. A refusal throws the server's own `{"error": …}` when it sent one. */
export async function postJson<T>(path: string, body: unknown): Promise<T> {
  const response = await send(path, {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify(body),
  }, 30_000);
  const text = await response.text();
  if (!response.ok) {
    let said = '';
    try {
      const reply = JSON.parse(text) as { error?: unknown };
      if (typeof reply?.error === 'string') said = reply.error;
    } catch {   }
    throw refused(response.status, path, said);
  }
  return (text.trim() === '' ? null : JSON.parse(text)) as T;
}


const kinned = new WeakMap<readonly Conversation[], Map<string, string[]>>();

/**
 * For each conversation that has any, the ids of its children (by `parent`), in
 * the corpus's order. Built once per corpus load: the array is its key.
 */
export function kinOf(all: readonly Conversation[]): Map<string, string[]> {
  let kin = kinned.get(all);
  if (!kin) {
    kin = new Map();
    for (const c of all) {
      if (c.parent === '') continue;
      const children = kin.get(c.parent);
      if (children) children.push(c.id); else kin.set(c.parent, [c.id]);
    }
    kinned.set(all, kin);
  }
  return kin;
}

/** The ids of the conversations that spawned at least one sub-agent. */
export function agentParents(all: readonly Conversation[]): Set<string> {
  const byId = new Map(all.map((c) => [c.id, c]));
  const out = new Set<string>();
  for (const [parent, children] of kinOf(all)) {
    if (children.some((id) => byId.get(id)?.kin === 'subagent')) out.add(parent);
  }
  return out;
}

/**
 * Every conversation, as columns. The browser keeps the answer and asks again each time (`no-cache`): when
 * nothing was written to the index since, siftd says so in a few bytes and the kept answer stands.
 */
const LIST = '/api/v1/conversations?shape=columns&n=0';

/** The list as siftd answered it once. The page shows one of these, whole, until it takes the next. */
interface Edition {
  /** Counts them, from 1. */
  seq: number;
  /** The answer's own name for itself (its ETag), '' when it gave none. */
  tag: string;
  /** Newest first. */
  all: Conversation[];
  byId: Map<string, Conversation>;
}

let shown: Edition | null = null;
/** One read since, that waits to be taken. */
let waiting: Edition | null = null;
let editions = 0;
let asking: Promise<void> | null = null;

const edition = (list: Conversation[], tag: string): Edition => {
  list.sort((a, b) => b.at - a.at);
  return { seq: ++editions, tag, all: list, byId: new Map(list.map((c) => [c.id, c])) };
};

async function readList(): Promise<void> {
  const response = await send(LIST, { cache: 'no-cache' }, CORPUS_WAIT);
  if (!response.ok) throw refused(response.status, LIST);
  const tag = response.headers.get('etag') ?? '';
  // Known by its name: its body need not be read again.
  const known = tag === '' ? null : [shown, waiting].find((e) => e?.tag === tag);
  if (known) { waiting = known === waiting ? waiting : null; void response.body?.cancel(); return; }
  waiting = edition(decodeColumns(await response.json() as Columns), tag);
}

/** Ask for the list, once however many callers want it now. */
function askList(): Promise<void> {
  asking ??= readList().finally(() => { asking = null; });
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
  if (shown !== null) forgetSearches();
  shown = waiting;
  waiting = null;
}

/** The conversations the page shows, newest first, or null before the first answer. */
export const corpusNow = (): Conversation[] | null => shown?.all ?? null;

/** The same, once there are any. The first answer is asked for once; a failed ask is not kept. */
export async function loadCorpus(): Promise<Conversation[]> {
  if (shown === null) {
    await askList();
    takeEdition(Infinity);
  }
  return shown!.all;
}

/**
 * Ask whether there is anything new. The first answer is shown at once; a later one waits, and is counted, until the
 * view takes it (`takeEdition`), because only the view knows whose hand is on the list. Once something is shown, a
 * failed ask says so in `trouble` and changes nothing else.
 */
export async function pourNews(): Promise<Result<'pour'>> {
  let trouble = '';
  try { await askList(); } catch (error) {
    if (shown === null) throw error;
    trouble = error instanceof Refusal && error.reason !== '' ? error.reason : 'silent';
  }
  if (shown === null) takeEdition(Infinity);
  const old = shown!.byId;
  return {
    shown: shown!.seq,
    newest: (waiting ?? shown!).seq,
    fresh: waiting === null ? 0 : waiting.all.reduce((n, c) => n + (old.has(c.id) ? 0 : 1), 0),
    trouble,
  };
}

/** For tests: answer from these instead of the network (null forgets them). Either way every kept search is forgotten. */
export function seedCorpus(conversations: readonly Conversation[] | null): void {
  forgetSearches();
  waiting = null;
  whole = null;
  shown = conversations === null ? null : edition([...conversations], '');
}

export async function findConversation(id: string): Promise<Conversation | undefined> {
  await loadCorpus();
  return shown?.byId.get(id);
}

/** After a tag write, so the next sift sees it. Nothing to do before the corpus has loaded. */
export function setTags(id: string, tags: string[]): void {
  const c = shown?.byId.get(id);
  if (c) c.tags = [...tags];
}

/** What was found in one edition says nothing of the next. */
function forgetSearches(): void {
  matches.clear();
  quoted.clear();
  nearby.clear();
  answers.clear();
  sought++;
}


const matches = new Map<string, Promise<Set<string>>>();

export function ftsQuery(text: string): string {
  const terms = text.match(/"[^"]+"|\S+/g) ?? [];
  return terms
    .map((t) => ({ word: t.replaceAll('"', '').trim(), phrase: t.startsWith('"') }))
    .filter((t) => t.word !== '')
    .map((t) => (t.phrase ? `"${t.word}"` : `"${t.word}"*`))
    .join(' ');
}

export function matching(text: string): Promise<Set<string>> {
  const query = ftsQuery(text);
  let found = matches.get(query);
  if (!found) {
    found = getJson<{ conversations: { id: string }[] }>(
      `/api/v1/conversations?n=1000000&fields=id&search=${encodeURIComponent(query)}`,
    ).then((body) => new Set(body.conversations.map((c) => String(c.id))));
    found.catch(() => matches.delete(query));
    matches.set(query, found);
  }
  return found;
}


export interface Near {
  /** Conversation ids, best first. */
  ids: string[];
  rank: Map<string, number>;
  scores: Map<string, number>;
  /** The server fell back to word search: no embeddings index behind it. */
  words: boolean;
}

const nearby = new Map<string, Promise<Near>>();

export function nearTo(text: string): Promise<Near> {
  const key = text.trim();
  let answer = nearby.get(key);
  if (!answer) {
    answer = /[\p{L}\p{N}]/u.test(key)
      ? getJson<{ mode?: string; results?: { conversation_id?: string; max_score?: number; score?: number }[] }>(
        `/api/v1/search?q=${encodeURIComponent(key)}&mode=auto&view=conversations&n=200`,
      ).then((body) => {
        const near: Near = { ids: [], rank: new Map(), scores: new Map(), words: body?.mode === 'fts' };
        for (const r of body?.results ?? []) {
          const id = String(r?.conversation_id ?? '');
          if (id === '' || near.rank.has(id)) continue;
          near.rank.set(id, near.ids.length);
          near.ids.push(id);
          near.scores.set(id, Number(r.max_score ?? r.score ?? 0));
        }
        return near;
      })
      : Promise.resolve({ ids: [], rank: new Map(), scores: new Map(), words: false });
    answer.catch(() => nearby.delete(key));
    nearby.set(key, answer);
  }
  return answer;
}

export type Quote = Result<'quotes'>[number];
const quoted = new Map<string, Promise<Quote[]>>();

const OPEN = '\u0001', CLOSE = '\u0002';

/**
 * A passage with markdown's punctuation taken off: fences, heading marks, quote
 * marks, list bullets, table rules and pipes, bold, code ticks, and link and
 * image syntax (the label stays; the address too when the hit is in it). The
 * hit's markers (OPEN, CLOSE) come through every rule.
 */
export function plainPassage(text: string): string {
  return text
    .replace(/```[\w+.-]*/g, ' ')
    .replace(/^[ \t]*#{1,6}[ \t]+/gm, '')
    .replace(/^[ \t]*>[ \t]?/gm, '')
    .replace(/^[ \t]*[-*+][ \t]+/gm, '')
    .replace(/^[ \t]*\|?[ \t]*:?-{3,}:?[ \t]*(?:\|[ \t]*:?-{3,}:?[ \t]*)*\|?[ \t]*$/gm, '')
    .replace(/(^|\s)\|(?=\s|$)/gm, '$1')
    .replace(/!?\[([^\]\n]*)\]\(([^)\n]*)\)/g, (_, label: string, url: string) => (url.includes(OPEN) ? `${label} ${url}` : label))
    .replace(/\*\*/g, '')
    .replace(/`+/g, '');
}

const untag = (text: string) => text
  .replace(/<\/?(?:command-name|command-message|command-args|local-command-stdout|local-command-stderr|bash-input|bash-stdout|bash-stderr|system-reminder)>/g, ' ')
  .replace(/\s+/g, ' ');

/** The server marks a hit as >>>word<<<; keep a line's worth either side of the first. */
export function toQuote(id: string, excerpt: string): Quote {
  const marked = excerpt.replaceAll('>>>', OPEN).replaceAll('<<<', CLOSE);
  const flat = plainPassage(marked).replace(/\s+/g, ' ').trim();
  const open = flat.indexOf(OPEN), close = flat.indexOf(CLOSE, open);
  const unmark = (text: string) => text.replaceAll(OPEN, '').replaceAll(CLOSE, '');
  if (open < 0 || close < 0) return { id, before: cleanOpening(unmark(flat)).slice(0, 160), hit: '', after: '' };
  const before = untag(unmark(flat.slice(0, open))), after = untag(unmark(flat.slice(close + 1)));
  return { id, before: before.length > 18 ? `…${before.slice(-18)}` : before, hit: flat.slice(open + 1, close), after: after.slice(0, 140) };
}

export function quoting(text: string): Promise<Quote[]> {
  let answer = quoted.get(text);
  if (!answer) {
    answer = getJson<{ results?: { conversation_id: string; best_excerpt?: string }[] }>(
      `/api/v1/search?q=${encodeURIComponent(text)}&view=conversations&mode=auto&n=200&log=false`,
    ).then((body) => (body.results ?? []).map((r) => toQuote(String(r.conversation_id), String(r.best_excerpt ?? ''))));
    answer.catch(() => quoted.delete(text));
    quoted.set(text, answer);
  }
  return answer;
}


/** A stack as the address writes it: tokens joined by `|`. */
export const splitStack = (stack: string): string[] =>
  stack === '' ? [] : stack.split('|').map((t) => t.trim()).filter((t) => t !== '');

/** What the server said to one mesh. */
interface Answered { found: Set<string> | null; failed: boolean; near: Near | null; resurveyed?: boolean }
const ANSWERED: Answered = { found: null, failed: false, near: null };
const FAILED: Answered = { found: null, failed: true, near: null };

/** Each answer, by what was asked. It is here or it is not, so a sift never waits for one. */
const answers = new Map<string, Answered>();
/** Counts the edition the searches are of, and the answers that have come. */
let sought = 0, landed = 0;

/** What a mesh needs of the server, and its name; null when the page can answer it alone. */
function questionOf(spec: MeshSpec, token: string, committed: boolean): { key: string; ask: () => Promise<Answered> } | null {
  if (spec.kind === 'atlas') return { key: `atlas ${token}`, ask: async () => ({ ...ANSWERED, ...await askAtlas(spec.token) }) };
  if (spec.kind === 'near' && committed) return { key: `near ${spec.value}`, ask: async () => { const near = await nearTo(spec.value); return { found: new Set(near.ids), failed: false, near }; } };
  if (spec.kind === 'text' && ftsQuery(spec.value) !== '') return { key: `text ${ftsQuery(spec.value)}`, ask: async () => ({ ...ANSWERED, found: await matching(spec.value) }) };
  return null;
}

const tokensOf = (stack: string, draft: string): { tokens: string[]; committed: number; specs: MeshSpec[] } => {
  const stood = splitStack(stack), typed = draft.trim();
  const tokens = typed === '' ? stood : [...stood, typed];
  return { tokens, committed: stood.length, specs: tokens.map(parseMesh) };
};

/**
 * Ask the server what this stack needs of it and does not have; one that failed is asked again. Resolves when all of
 * it is here, to a number that changes when any of it came. It never rejects: a search that failed is an answer.
 */
export async function answerStack(stack: string, draft: string): Promise<number> {
  const { tokens, committed, specs } = tokensOf(stack, draft), of = sought;
  const open = specs.flatMap((spec, m) => questionOf(spec, tokens[m]!, m < committed) ?? []).filter((q) => answers.get(q.key)?.failed ?? true);
  if (open.length === 0) return landed;
  await Promise.all(open.map(async (q) => {
    const answer = await q.ask().catch(() => FAILED);
    if (of === sought) answers.set(q.key, answer);
  }));
  return ++landed;
}

export interface Sifted {
  all: Conversation[];
  /** The committed tokens, then the trimmed draft when there is one. */
  tokens: string[];
  /** How many of `tokens` are committed. */
  committed: number;
  specs: MeshSpec[];
  /** Per conversation of `all`: the first mesh that holds it, or `specs.length` when it passes them all. */
  band: number[];
  /**
   * Per conversation: were the mesh that holds it lifted, the next mesh that would
   * hold it too (`specs.length`: none, it would reach the pan). For a kept one, `specs.length`.
   */
  next: number[];
  /** Per mesh: how many it holds. */
  held: number[];
  /** Per mesh: its text search failed (it then passes everything). */
  failed: boolean[];
  /** Per mesh: the server has not answered it yet. It then lets through what the last whole answer kept. */
  asking: boolean[];
  /** Per mesh: a committed `~` mesh's answer (rank, scores, whether the server fell back to words); null for any other. */
  near: (Near | null)[];
  /** What passes them all, newest first. */
  kept: Conversation[];
  /** The last whole answer: this one, or while a mesh waits the one before, whose catch stands meanwhile. */
  whole: Whole;
}

/** An answer with no mesh waiting: what was asked, as it is told to the field (lib/field/sim.ts `triggerOf`), and what it kept. */
interface Whole { stack: string; draft: string; kept: readonly Conversation[] }
let whole: Whole | null = null;

const NOTHING: Conversation[] = [];

/** The answer before there is one: every mesh stands and waits, and nothing has come. */
export function unsifted(stack: string, draft: string): Sifted {
  const t = tokensOf(stack, draft);
  return { ...t, whole: { stack: '', draft: '', kept: NOTHING }, all: NOTHING, band: [], next: [], held: t.specs.map(() => 0), failed: t.specs.map(() => false), asking: t.specs.map(() => true), near: t.specs.map(() => null), kept: [] };
}

/** The whole answer: every mesh that asks the server is waited for. */
export async function sifted(stack: string, draft: string, epoch: number, offset: number): Promise<Sifted> {
  await loadCorpus();
  await answerStack(stack, draft);
  return siftedNow(stack, draft, epoch, offset)!;
}

/** The answer that can be given now, or null before there has been a whole one. A mesh still waiting for the server holds back only what the last whole answer did not keep, so nothing on screen goes away for a question. */
export function siftedNow(stack: string, draft: string, epoch: number, offset: number): Sifted | null {
  const all = corpusNow();
  if (all === null) return null;
  const { tokens, committed, specs } = tokensOf(stack, draft);
  const parents = specs.some((spec) => spec.kind === 'has' && spec.value === 'agents') ? agentParents(all) : null;
  const given = specs.map((spec, m): Answered | null => {
    if (spec.kind === 'has') return { ...ANSWERED, found: spec.value === 'agents' ? parents : null };
    const question = questionOf(spec, tokens[m]!, m < committed);
    if (question === null) return ANSWERED;
    if (spec.kind !== 'atlas') return answers.get(question.key) ?? null;
    // A sheet that is here answers at once: a claim is drawn with the hand on it.
    const sheet = latestAtlas(), answer = sheet.status === 'ready' ? { ...ANSWERED, ...atlasAnswer(spec.token, sheet) } : answers.get(question.key) ?? null;
    spec.resurveyed = answer?.resurveyed ?? false;
    return answer;
  });
  const asking = given.map((a) => a === null), waits = asking.includes(true);
  if (waits && whole === null) return null;
  const last = waits ? new Set(whole!.kept.map((c) => c.id)) : null;
  const lets = (m: number, c: Conversation) => { const a = given[m]!; return a === null ? last!.has(c.id) : passes(specs[m]!, c, epoch, offset, a.found); };

  const band: number[] = new Array(all.length);
  const next: number[] = new Array(all.length);
  const held: number[] = specs.map(() => 0);
  const kept: Conversation[] = [];
  for (let i = 0; i < all.length; i++) {
    const c = all[i]!;
    let stop = 0;
    while (stop < specs.length && lets(stop, c)) stop++;
    band[i] = stop;
    let then = stop + 1;
    while (then < specs.length && lets(then, c)) then++;
    next[i] = Math.min(then, specs.length);
    if (stop === specs.length) kept.push(c); else held[stop]!++;
  }
  if (!waits) whole = { stack: tokens.slice(0, committed).join('|'), draft: tokens[committed] ?? '', kept };
  return { whole: whole!, all, tokens, committed, specs, band, next, held, failed: given.map((a) => a?.failed ?? false), asking, near: given.map((a) => a?.near ?? null), kept };
}
