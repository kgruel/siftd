import { vendorOf } from './marks';
import { parseMesh, passes, type MeshSpec } from './mesh';
import { askAtlas } from './atlas/mesh';
import { liveIds } from './live';
import { cleanOpening } from './opening';
import { forgetSearches, ftsQuery, matching, nearTo, typedSoFar, type Near } from './search';
import { ofFile, touching } from './touched';
import type { Usage } from './economy';
import { bearerFor, mend, settled } from './auth';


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

function request(path: string, init: RequestInit = {}, bearer: string | null = null): Request {
  return new Request(`${API}${path}`, {
    ...init,
    headers: bearer === null ? init.headers : { ...(init.headers as Record<string, string> | undefined), authorization: `Bearer ${bearer}` },
    mode: API === '' ? 'same-origin' : 'cors',
    credentials: API === '' ? 'same-origin' : 'omit',
    redirect: 'error',
    cache: 'no-store',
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
  forgetSearches();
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
  /** Per mesh: the ids it asked for (null: none, or it failed). */
  found: (Set<string> | null)[];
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

  const parents = specs.some((spec) => spec.kind === 'has' && spec.value === 'agents') ? agentParents(all) : null;
  const asked = await Promise.all(specs.map(async (spec, m): Promise<{ found: Set<string> | null; failed: boolean; near: Near | null }> => {
    if (spec.kind === 'has') return { found: spec.value === 'agents' ? parents : null, failed: false, near: null };
    if (spec.kind === 'is' && spec.value === 'live') return { found: await liveIds(), failed: false, near: null };
    if (spec.kind === 'atlas') {
      const a = await askAtlas(spec.token);
      spec.resurveyed = a.resurveyed;
      return { found: a.found, failed: a.failed, near: null };
    }
    if (spec.kind === 'near' && m < committed.length) {
      try { const near = await nearTo(spec.value); return { found: new Set(near.ids), failed: false, near }; } catch { return { found: null, failed: true, near: null }; }
    }
    if (ofFile(spec)) {
      try { const { ids } = await touching(spec); spec.unnamed = spec.value === '' || (m >= committed.length && ids.size === 0); return { found: ids, failed: false, near: null }; } catch { return { found: null, failed: true, near: null }; }
    }
    const words = m < committed.length ? spec.value : typedSoFar(spec.value);
    if (spec.kind !== 'text' || ftsQuery(words) === '') return { found: null, failed: false, near: null };
    try { return { found: await matching(words), failed: false, near: null }; } catch { return { found: null, failed: true, near: null }; }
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
    let then = specs.length;
    for (let m = stop + 1; m < specs.length; m++) {
      if (!passes(specs[m]!, c, epoch, offset, found[m]!)) { then = m; break; }
    }
    next[i] = then;
    if (stop === specs.length) kept.push(c); else held[stop]!++;
  }
  return { all, tokens, committed: committed.length, specs, band, next, held, failed, found, near, kept };
}
