// The archive as the sieve holds it: every conversation, loaded once and kept,
// so a sift is answered from memory. Only a text mesh asks the server (which
// conversations match), and each answer is kept, so lifting and re-adding a
// mesh costs nothing.
import type { Result } from '../app.contract.d.ts';
import { vendorOf } from './marks';
import { parseMesh, passes, type MeshSpec } from './mesh';
import { cleanOpening } from './opening';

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

export async function getJson<T>(path: string): Promise<T> {
  const response = await fetch(request(path), { exactTimeout: 30_000 });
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

/** One entry of `/api/v1/conversations`, as the sieve keeps it. */
export function toConversation(c: any): Conversation {
  const model = String(c?.model ?? 'unknown');
  const vendor = vendorOf(model);
  const workspace = String(c?.workspace ?? '');
  return {
    id: String(c?.id ?? ''),
    workspace,
    name: baseName(workspace),
    model,
    vendor,
    harness: typeof c?.harness === 'string' && c.harness !== '' ? c.harness : 'unknown',
    opening: cleanOpening(String(c?.opening ?? '')),
    ore: oreOf(vendor),
    at: Date.parse(String(c?.started_at ?? '')) || 0,
    // A turn per prompt, plus the one before the first prompt when there is one.
    turns: Number(c?.prompts ?? 0) + (c?.preamble === true ? 1 : 0),
    tokens: Number(c?.tokens ?? 0),
    cost: typeof c?.cost === 'number' ? c.cost : null,
    tags: Array.isArray(c?.tags) ? c.tags.map(String) : [],
  };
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
  corpus ??= getJson<{ conversations?: unknown[] }>('/api/v1/conversations?n=1000000&visible=opening,harness').then(
    (body) => keep((Array.isArray(body?.conversations) ? body.conversations : []).map(toConversation)),
    (error) => { corpus = null; throw error; },
  );
  return corpus;
}

/** For tests: answer from these instead of the network (null forgets them). Either way every kept search is forgotten. */
export function seedCorpus(conversations: readonly Conversation[] | null): void {
  matches.clear();
  quoted.clear();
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
      `/api/v1/conversations?n=1000000&search=${encodeURIComponent(query)}`,
    ).then((body) => new Set(body.conversations.map((c) => String(c.id))));
    found.catch(() => matches.delete(query));
    matches.set(query, found);
  }
  return found;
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

export function quoting(text: string): Promise<Quote[]> {
  let answer = quoted.get(text);
  if (!answer) {
    answer = getJson<{ results?: { conversation_id: string; best_excerpt?: string }[] }>(
      `/api/v1/search?q=${encodeURIComponent(text)}&view=conversations&mode=fts&n=200`,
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
  /** Per mesh: how many it holds. */
  held: number[];
  /** Per mesh: its text search failed (it then passes everything). */
  failed: boolean[];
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
  const asked = await Promise.all(specs.map(async (spec) => {
    if (spec.kind !== 'text' || ftsQuery(spec.value) === '') return { found: null, failed: false };
    try { return { found: await matching(spec.value), failed: false }; } catch { return { found: null, failed: true }; }
  }));
  const found = asked.map((a) => a.found);
  const failed = asked.map((a) => a.failed);

  const band: number[] = new Array(all.length);
  const held: number[] = specs.map(() => 0);
  const kept: Conversation[] = [];
  for (let i = 0; i < all.length; i++) {
    const c = all[i]!;
    let stop = specs.length;
    for (let m = 0; m < specs.length; m++) {
      if (!passes(specs[m]!, c, epoch, offset, found[m]!)) { stop = m; break; }
    }
    band[i] = stop;
    if (stop === specs.length) kept.push(c); else held[stop]!++;
  }
  return { all, tokens, committed: committed.length, specs, band, held, failed, kept };
}
