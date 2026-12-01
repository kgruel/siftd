// The archive as the sieve holds it: every conversation, loaded once and kept,
// so a sift is answered from memory. Only a text mesh asks the server (which
// conversations match), and each answer is kept, so lifting and re-adding a
// mesh costs nothing.
import type { Result } from '../app.contract.d.ts';
import { vendorOf } from './marks';
import { parseMesh, passes, type MeshSpec } from './mesh';
import { askAtlas } from './atlas/mesh';
import { cleanOpening } from './opening';
import type { Usage } from './economy';

// ---- Requests ---------------------------------------------------------------------

// '' is the page's own origin (a real build); the tests name the stand-in.
let API = '';

export function configure(api: string): void {
  API = api;
}

function request(path: string, init: RequestInit = {}): Request {
  return new Request(`${API}${path}`, {
    ...init,
    mode: API === '' ? 'same-origin' : 'cors',
    credentials: API === '' ? 'same-origin' : 'omit',
    redirect: 'error',
    cache: 'no-store',
  });
}

const where = (path: string) => path.split('?')[0];

/** How long the one ask for the whole corpus may take. A real archive of 21,000 conversations
 *  takes the server longer than the 30 s every other ask is given, and giving up only makes it
 *  start again. A stopgap until the first ask is a lean one. */
const CORPUS_WAIT = 180_000;

export async function getJson<T>(path: string, timeout = 30_000): Promise<T> {
  const response = await fetch(request(path), { exactTimeout: timeout });
  if (!response.ok) throw new Error(`siftd answered ${response.status} for ${where(path)}`);
  return await response.json() as T;
}

/** A JSON POST. A refusal throws the server's own `{"error": …}` when it sent one. */
export async function postJson<T>(path: string, body: unknown): Promise<T> {
  const response = await fetch(request(path, {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify(body),
  }), { exactTimeout: 30_000 });
  const text = await response.text();
  if (!response.ok) {
    let message = `siftd answered ${response.status} for ${where(path)}`;
    try {
      const said = JSON.parse(text) as { error?: unknown };
      if (typeof said?.error === 'string' && said.error !== '') message = said.error;
    } catch { /* not JSON: the status says it */ }
    throw new Error(message);
  }
  return (text.trim() === '' ? null : JSON.parse(text)) as T;
}

// ---- The corpus -------------------------------------------------------------------

export interface Conversation {
  id: string;
  /** The full path. */
  workspace: string;
  /** Its last segment. */
  name: string;
  model: string;
  /** `vendorOf(model)`: a key of VENDOR_MARKS. */
  vendor: string;
  /** `claude_code`, `codex_cli`, …; 'unknown' from a server that predates `visible=harness`. */
  harness: string;
  /** The first prompt, cut to a line, without the harness's wrapping (`cleanOpening`); '' when nothing is left. */
  opening: string;
  ore: string;
  at: number;
  turns: number;
  tokens: number;
  cost: number | null;
  tags: string[];
  /** The conversation this one ran inside (`parent_id`); '' for a root or an orphan. */
  parent: string;
  /** 'subagent' when its links hold a subagent link, else 'fork' for a fork, resume or branch link, else ''. */
  kin: '' | 'subagent' | 'fork';
  /** A sub-agent's type (`Explore`, `general-purpose`); ''. */
  agent: string;
  /** The task its parent gave it (`agent_description`); ''. */
  agentNote: string;
  /** When it ended, in epoch milliseconds; `at` when the server does not say. */
  ended: number;
  /** The git branch it ran on; ''. */
  branch: string;
  /** Failed tool calls. */
  errors: number;
  /** Calls by tool name, failures by tool name, and calls by tag (`shell:vcs`). */
  tools: Record<string, number>;
  toolErrors: Record<string, number>;
  toolTags: Record<string, number>;
  /** What it spent, by kind of token and of dollar; null when the server sent none. */
  usage: Usage | null;
}

export const baseName = (path: string) => path.replace(/\/+$/, '').split('/').pop() || path || 'unknown';

/** Which lab a model came from decides its grain's colour. */
export function oreOf(vendor: string): string {
  switch (vendor) {
    case 'anthropic': return 'ore.clay';
    case 'openai': return 'ore.jade';
    case 'google': return 'ore.lapis';
    default: return 'ore.slate';
  }
}

const counts = (value: unknown): Record<string, number> => {
  const out: Record<string, number> = {};
  if (value !== null && typeof value === 'object' && !Array.isArray(value)) {
    for (const [key, n] of Object.entries(value as Record<string, unknown>)) if (typeof n === 'number') out[key] = n;
  }
  return out;
};

const whole = (v: unknown): number | null => (typeof v === 'number' && Number.isFinite(v) ? v : null);
const dollar = (v: unknown): number | null => (typeof v === 'number' && Number.isFinite(v) ? v : null);

/** The economy fields (`visible=economy`) as a `Usage`; null when the server sent none. */
function usageOf(c: any): Usage | null {
  if (whole(c?.input_tokens) === null) return null;
  const t5 = whole(c.cache_creation_5m_tokens), t1 = whole(c.cache_creation_1h_tokens);
  const written = whole(c.cache_creation_tokens) ?? 0;
  return {
    input: whole(c.input_tokens) ?? 0,
    cacheRead: whole(c.cache_read_tokens) ?? 0,
    cacheWrite5m: t5 ?? 0,
    cacheWrite1h: t1 ?? 0,
    cacheWriteOther: Math.max(0, written - (t5 ?? 0) - (t1 ?? 0)),
    output: whole(c.output_tokens) ?? 0,
    reasoning: whole(c.reasoning_tokens) ?? 0,
    cost: dollar(c.cost),
    costUncached: dollar(c.cost_uncached_input),
    costCacheRead: dollar(c.cost_cache_read),
    costCacheWrite: dollar(c.cost_cache_write),
    costOutput: dollar(c.cost_output),
    dividend: dollar(c.cache_dividend),
  };
}

/** One entry of `/api/v1/conversations`, as the sieve keeps it. */
export function toConversation(c: any): Conversation {
  const model = String(c?.model ?? 'unknown');
  const vendor = vendorOf(model);
  const workspace = String(c?.workspace ?? '');
  const links: { kind?: unknown }[] = Array.isArray(c?.links) ? c.links : [];
  const kinds = new Set(links.map((l) => String(l?.kind ?? '')));
  const at = Date.parse(String(c?.started_at ?? '')) || 0;
  const ended = Date.parse(String(c?.ended_at ?? ''));
  return {
    id: String(c?.id ?? ''),
    workspace,
    name: baseName(workspace),
    model,
    vendor,
    harness: typeof c?.harness === 'string' && c.harness !== '' ? c.harness : 'unknown',
    opening: cleanOpening(String(c?.opening ?? '')),
    ore: oreOf(vendor),
    at,
    // A turn per prompt, plus the one before the first prompt when there is one.
    turns: Number(c?.prompts ?? 0) + (c?.preamble === true ? 1 : 0),
    tokens: Number(c?.tokens ?? 0),
    cost: typeof c?.cost === 'number' ? c.cost : null,
    tags: Array.isArray(c?.tags) ? c.tags.map(String) : [],
    parent: typeof c?.parent_id === 'string' ? c.parent_id : '',
    kin: kinds.has('subagent') ? 'subagent' : kinds.has('fork') || kinds.has('resume') || kinds.has('branch') ? 'fork' : '',
    agent: typeof c?.agent_type === 'string' ? c.agent_type : '',
    agentNote: typeof c?.agent_description === 'string' ? c.agent_description : '',
    ended: Number.isFinite(ended) ? ended : at,
    branch: typeof c?.branch === 'string' ? c.branch : '',
    errors: Number(c?.error_count ?? 0) || 0,
    tools: counts(c?.tool_calls),
    toolErrors: counts(c?.tool_errors),
    toolTags: counts(c?.tool_tags),
    usage: usageOf(c),
  };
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

let corpus: Promise<Conversation[]> | null = null;
let byId: Map<string, Conversation> | null = null;

function keep(list: Conversation[]): Conversation[] {
  list.sort((a, b) => b.at - a.at);
  byId = new Map(list.map((c) => [c.id, c]));
  return list;
}

/** Every conversation, newest first. Kept once loaded; a failed load is not. */
export function loadCorpus(): Promise<Conversation[]> {
  corpus ??= getJson<{ conversations?: unknown[] }>('/api/v1/conversations?n=1000000&visible=opening,harness,lineage,timing,economy&omit=token_coverage', CORPUS_WAIT).then(
    (body) => keep((Array.isArray(body?.conversations) ? body.conversations : []).map(toConversation)),
    (error) => { corpus = null; throw error; },
  );
  return corpus;
}

/** For tests: answer from these instead of the network (null forgets them). Either way every kept search is forgotten. */
export function seedCorpus(conversations: readonly Conversation[] | null): void {
  matches.clear();
  quoted.clear();
  nearby.clear();
  byId = null;
  corpus = conversations === null ? null : Promise.resolve(keep([...conversations]));
}

export async function findConversation(id: string): Promise<Conversation | undefined> {
  await loadCorpus();
  return byId?.get(id);
}

/** After a tag write, so the next sift sees it. Nothing to do before the corpus has loaded. */
export function setTags(id: string, tags: string[]): void {
  const c = byId?.get(id);
  if (c) c.tags = [...tags];
}

// ---- Text meshes ------------------------------------------------------------------
// The set of conversation ids the server's full-text index matches. Each term is
// quoted so punctuation is searched for, not parsed.

const matches = new Map<string, Promise<Set<string>>>();

export function ftsQuery(text: string): string {
  const terms = text.match(/"[^"]+"|\S+/g) ?? [];
  return terms
    .map((t) => ({ word: t.replaceAll('"', '').trim(), phrase: t.startsWith('"') }))
    .filter((t) => t.word !== '')
    // A bare word matches as a prefix, so a sift narrows as it is typed; a quoted phrase is exact.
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

// ---- Meshes of meaning --------------------------------------------------------------
// `~text` asks /api/v1/search (mode=auto) once, when the mesh is committed, and
// keeps the answer by its text for the session. A search writes a row to the
// owner's search log when the server keeps one (`search.log`, off by default since
// 0.15.0), so a draft never asks. The server's order is the rank.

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
    // Nothing to read in it (an empty or all-punctuation query would still get hybrid's nearest-everything).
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

// The hit's markers while the markdown comes off: characters no rule below touches.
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
    // A table's rule row (|---|:--:|), then the pipes between cells; `||` is code and stays.
    .replace(/^[ \t]*\|?[ \t]*:?-{3,}:?[ \t]*(?:\|[ \t]*:?-{3,}:?[ \t]*)*\|?[ \t]*$/gm, '')
    .replace(/(^|\s)\|(?=\s|$)/gm, '$1')
    .replace(/!?\[([^\]\n]*)\]\(([^)\n]*)\)/g, (_, label: string, url: string) => (url.includes(OPEN) ? `${label} ${url}` : label))
    // Bold as asterisks only: `__` is as likely Python's __init__.
    .replace(/\*\*/g, '')
    .replace(/`+/g, '');
}

/** A harness's wrapping around a slash command (<command-name>/clear</command-name>): the tags go, what they hold stays. */
const untag = (text: string) => text
  .replace(/<\/?(?:command-name|command-message|command-args|local-command-stdout|local-command-stderr|bash-input|bash-stdout|bash-stderr|system-reminder)>/g, ' ')
  .replace(/\s+/g, ' ');

/** The server marks a hit as >>>word<<<; keep a line's worth either side of the first. */
export function toQuote(id: string, excerpt: string): Quote {
  const marked = excerpt.replaceAll('>>>', OPEN).replaceAll('<<<', CLOSE);
  const flat = plainPassage(marked).replace(/\s+/g, ' ').trim();
  const open = flat.indexOf(OPEN), close = flat.indexOf(CLOSE, open);
  const unmark = (text: string) => text.replaceAll(OPEN, '').replaceAll(CLOSE, '');
  // No hit: the passage is the first prompt, so it reads as an opening does.
  if (open < 0 || close < 0) return { id, before: cleanOpening(unmark(flat)).slice(0, 160), hit: '', after: '' };
  const before = untag(unmark(flat.slice(0, open))), after = untag(unmark(flat.slice(close + 1)));
  return { id, before: before.length > 18 ? `…${before.slice(-18)}` : before, hit: flat.slice(open + 1, close), after: after.slice(0, 140) };
}

// A word mesh's passages are asked as it is typed, so they are asked with `log=false`: a passage is not a
// search the owner made, and a server that keeps a search log writes no row for it (one from before the flag
// ignores it). A `~` mesh, asked once on Return, is logged as before (`nearTo`).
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

// ---- A sift -----------------------------------------------------------------------

/** A stack as the address writes it: tokens joined by `|`. */
export const splitStack = (stack: string): string[] =>
  stack === '' ? [] : stack.split('|').map((t) => t.trim()).filter((t) => t !== '');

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
  /** Per mesh: a committed `~` mesh's answer (rank, scores, whether the server fell back to words); null for any other. */
  near: (Near | null)[];
  /** What passes them all, newest first. */
  kept: Conversation[];
}

export async function sifted(stack: string, draft: string, epoch: number, offset: number): Promise<Sifted> {
  const all = await loadCorpus();
  const committed = splitStack(stack);
  const typed = draft.trim();
  const tokens = typed === '' ? committed : [...committed, typed];
  const specs = tokens.map(parseMesh);

  // Ask for every text mesh at once; a failed search passes everything and says so.
  const parents = specs.some((spec) => spec.kind === 'has' && spec.value === 'agents') ? agentParents(all) : null;
  const asked = await Promise.all(specs.map(async (spec, m): Promise<{ found: Set<string> | null; failed: boolean; near: Near | null }> => {
    if (spec.kind === 'has') return { found: spec.value === 'agents' ? parents : null, failed: false, near: null };
    // A place or a claim: the atlas, loaded once, says which conversations (no search, so a draft asks too).
    if (spec.kind === 'atlas') {
      const a = await askAtlas(spec.token);
      spec.resurveyed = a.resurveyed;
      return { found: a.found, failed: a.failed, near: null };
    }
    // A meaning is asked for when it is committed, never while it is a draft.
    if (spec.kind === 'near' && m < committed.length) {
      try { const near = await nearTo(spec.value); return { found: new Set(near.ids), failed: false, near }; } catch { return { found: null, failed: true, near: null }; }
    }
    if (spec.kind !== 'text' || ftsQuery(spec.value) === '') return { found: null, failed: false, near: null };
    try { return { found: await matching(spec.value), failed: false, near: null }; } catch { return { found: null, failed: true, near: null }; }
  }));
  const found = asked.map((a) => a.found);
  const failed = asked.map((a) => a.failed);
  const near = asked.map((a) => a.near);

  const band: number[] = new Array(all.length);
  const next: number[] = new Array(all.length);
  const held: number[] = specs.map(() => 0);
  const kept: Conversation[] = [];
  for (let i = 0; i < all.length; i++) {
    const c = all[i]!;
    let stop = specs.length;
    for (let m = 0; m < specs.length; m++) {
      if (!passes(specs[m]!, c, epoch, offset, found[m]!)) { stop = m; break; }
    }
    band[i] = stop;
    // Where it would go were its mesh lifted (Note 8): on through the rest until one holds it.
    let then = specs.length;
    for (let m = stop + 1; m < specs.length; m++) {
      if (!passes(specs[m]!, c, epoch, offset, found[m]!)) { then = m; break; }
    }
    next[i] = then;
    if (stop === specs.length) kept.push(c); else held[stop]!++;
  }
  return { all, tokens, committed: committed.length, specs, band, next, held, failed, near, kept };
}
