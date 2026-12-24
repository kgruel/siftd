// A conversation, and the two forms siftd sends the list of them in: rows, one
// object each (`toConversation`), which is the reference; and columns, one array
// a field (`decodeColumns`), which is what the page asks for. The writer of the
// columns is src/siftd/index/columns.py, and says there how each is packed.
// tests/columns.test.ts holds the two forms to one meaning, by running it.
import { vendorOf } from './marks';
import type { Usage } from './economy';

export interface Conversation {
  id: string;
  /** Whose it is, on a server that several people push to: their account's name; '' when nobody is recorded. */
  owner: string;
  /** The full path. */
  workspace: string;
  /** Its project's name, which the server alone decides, for this conversation and not for its folder; '' for none. */
  name: string;
  /** Its folder's git remote (`github.com/ada/siftd`); ''. */
  remote: string;
  model: string;
  /** `vendorOf(model)`: a key of VENDOR_MARKS. */
  vendor: string;
  /** `claude_code`, `codex_cli`, …; 'unknown' when the server does not say. */
  harness: string;
  /**
   * What a person would call it, on one line of 160 characters at most: the server's one rule
   * (`conversation_title`, src/siftd/index/_rules.py). '' when nothing in it says.
   */
  title: string;
  /**
   * How its opening begins, `STEM` characters of it, or '' when the opening is shorter: conversations a machine
   * launched alike have it in common (lib/list.ts `RUN`). A harness's own words are no opening.
   */
  stem: string;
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

/** What stands for the project where there is none. */
export const NO_PROJECT = 'no project';
/** A project as a page names it wherever it has a place for one. */
export const projectSaid = (name: string): string => name || NO_PROJECT;

/** How many projects these are of; none is not one. */
export const projectsAmong = (all: readonly Pick<Conversation, 'name'>[]): number => {
  const names = new Set<string>();
  for (const c of all) if (c.name !== '') names.add(c.name);
  return names.size;
};

/**
 * What a conversation is called wherever one is named: its title, which the server alone makes; one with nothing to
 * go by is called by its agent's type, else by its project.
 */
export const calledOf = (c: Pick<Conversation, 'title' | 'agent' | 'name'>): string => c.title || c.agent || projectSaid(c.name);

/**
 * What an agent is called in a row under the session that sent it: first the task that one gave it, then its title
 * where that is another. The two are one unless its harness, or a person, gave it a name of its own.
 */
export const sentAs = (c: Pick<Conversation, 'title' | 'agent' | 'agentNote'>): { task: string; title: string } =>
  (c.agentNote === '' ? { task: '', title: c.title || c.agent } : { task: c.agentNote, title: c.title === c.agentNote ? '' : c.title });

/** Which lab a model came from decides its grain's colour. */
export function oreOf(vendor: string): string {
  switch (vendor) {
    case 'anthropic': return 'ore.clay';
    case 'openai': return 'ore.jade';
    case 'google': return 'ore.lapis';
    default: return 'ore.slate';
  }
}

export const STEM = 60;
const stemOf = (opening: string) => (opening.length < STEM ? '' : opening.slice(0, STEM));

// What each fact is when a server leaves it out, for both forms.
const place = (path: unknown, remote: unknown, owner: unknown) => ({ owner: text(owner), workspace: text(path), remote: text(remote) });
const maker = (name: unknown) => { const model = String(name ?? 'unknown'), vendor = vendorOf(model); return { model, vendor, ore: oreOf(vendor) }; };
const harnessOf = (name: unknown) => (typeof name === 'string' && name !== '' ? name : 'unknown');
const text = (v: unknown) => (typeof v === 'string' ? v : '');
const kinOfLinks = (kinds: readonly string[]): Conversation['kin'] =>
  kinds.includes('subagent') ? 'subagent' : kinds.some((k) => k === 'fork' || k === 'resume' || k === 'branch') ? 'fork' : '';

const counts = (value: unknown): Record<string, number> => {
  const out: Record<string, number> = {};
  if (value !== null && typeof value === 'object' && !Array.isArray(value)) {
    for (const [key, n] of Object.entries(value as Record<string, unknown>)) if (typeof n === 'number') out[key] = n;
  }
  return out;
};

const number = (v: unknown): number | null => (typeof v === 'number' && Number.isFinite(v) ? v : null);

function usageOf(c: any): Usage | null {
  if (number(c?.input_tokens) === null) return null;
  const t5 = number(c.cache_creation_5m_tokens) ?? 0, t1 = number(c.cache_creation_1h_tokens) ?? 0;
  return {
    input: number(c.input_tokens) ?? 0,
    cacheRead: number(c.cache_read_tokens) ?? 0,
    cacheWrite5m: t5,
    cacheWrite1h: t1,
    cacheWriteOther: Math.max(0, (number(c.cache_creation_tokens) ?? 0) - t5 - t1),
    output: number(c.output_tokens) ?? 0,
    reasoning: number(c.reasoning_tokens) ?? 0,
    cost: number(c.cost),
    costUncached: number(c.cost_uncached_input),
    costCacheRead: number(c.cost_cache_read),
    costCacheWrite: number(c.cost_cache_write),
    costOutput: number(c.cost_output),
    dividend: number(c.cache_dividend),
  };
}

/** One entry of `/api/v1/conversations`, as the sieve keeps it. */
export function toConversation(c: any): Conversation {
  const links: { kind?: unknown }[] = Array.isArray(c?.links) ? c.links : [];
  const at = Date.parse(String(c?.started_at ?? '')) || 0;
  const ended = Date.parse(String(c?.ended_at ?? ''));
  return {
    id: String(c?.id ?? ''),
    ...place(c?.workspace, c?.git_remote, c?.owner),
    name: text(c?.project),
    ...maker(c?.model),
    harness: harnessOf(c?.harness),
    title: text(c?.title),
    stem: stemOf(text(c?.opening)),
    at,
    turns: Number(c?.prompts ?? 0) + (c?.preamble === true ? 1 : 0),
    tokens: Number(c?.tokens ?? 0),
    cost: number(c?.cost),
    tags: Array.isArray(c?.tags) ? c.tags.map(String) : [],
    parent: text(c?.parent_id),
    kin: kinOfLinks(links.map((l) => String(l?.kind ?? ''))),
    agent: text(c?.agent_type),
    agentNote: text(c?.agent_description),
    ended: Number.isFinite(ended) ? ended : at,
    branch: text(c?.branch),
    errors: Number(c?.error_count ?? 0) || 0,
    tools: counts(c?.tool_calls),
    toolErrors: counts(c?.tool_errors),
    toolTags: counts(c?.tool_tags),
    usage: usageOf(c),
  };
}


/** Each value once, in order of appearance, and for each row how far back from the newest its own is (0: the next new one). */
type Words = [vocabulary: (string | null)[], back: number[]];
/** Names; each set of them once (how many, then their places in the names); which set each row has, counted back as in `Words`; each row's counts. */
type Tallies = [names: string[], sizes: number[], at: number[], back: number[], counts: number[]];

/** `/api/v1/conversations?shape=columns`, as src/siftd/index/columns.py writes it. */
export interface Columns {
  v: number;
  n: number;
  /** The ids; or, when each is `s_` and 24 letters, those letters end to end. */
  id: string[] | string;
  title: Words;
  /** How its opening begins; null: as its title does; '' when the opening is too short to tell. */
  stem: Words;
  /** Each row's start before the one above it, in milliseconds (the first: before the epoch). */
  began: number[];
  took: (number | null)[];
  turns: number[];
  /** Folders by path; one that two accounts have is there once for each. */
  workspace: Words;
  /** For each of them, whose it is (null: nobody is recorded), and its git remote. */
  owner: (string | null)[];
  remote: (string | null)[];
  /** null: in none. */
  project: Words;
  model: Words;
  harness: Words;
  branch: Words;
  agent: Words;
  task: Words;
  /** The kinds of its links, in words. */
  links: Words;
  /** Its parent's row, or its id when it is not in the answer. */
  parent: (number | string | null)[];
  tags: string[][];
  tools: Tallies;
  failed: Tallies;
  shell: Tallies;
  /** null: in every row, the sum of its `failed`. */
  errors: number[] | null;
  /** Input neither read from the cache nor written to it (below 0 where a harness counts those apart from its input). */
  fresh: number[];
  read: number[];
  /** Cache writes whose tier was not recorded; then the two tiers. */
  written: number[];
  written5m: number[];
  written1h: number[];
  output: number[];
  reasoning: number[];
  /** null: in every row, its input and its output. */
  tokens: number[] | null;
  /** For each model, its dollars a million tokens by part (uncached, read, written, output). */
  rates: number[][];
  /** By part, each row's micro-dollars over what its tokens at that rate come to. */
  paid: (number | null)[][];
  /** Each row's micro-dollars over the sum of its parts. */
  cost: (number | null)[];
  /** Each row's micro-dollars over what its cached tokens at the uncached rate come to, less what they cost. */
  dividend: (number | null)[];
}

const COLUMNS_VERSION = 5;
const ID_BODY = 24;

/** Which entry of a vocabulary each row has: rows of one number hold the same. */
function placesIn(back: readonly number[]): Int32Array {
  const at = new Int32Array(back.length);
  for (let i = 0, seen = 0; i < at.length; i++) at[i] = back[i] === 0 ? seen++ : seen - back[i]!;
  return at;
}

/** A column of repeated values: each, read once; and which of them each row has. */
interface Column<T> { of: T[]; at: Int32Array }
const words = <T>([vocabulary, back]: Words, read: (value: string | null) => T): Column<T> => ({ of: vocabulary.map(read), at: placesIn(back) });

const NO_COUNTS: Record<string, number> = Object.freeze({});

/** Each row's counters, and which set of names it has. */
function tallies([names, sizes, places, back, counts]: Tallies): { rows: Record<string, number>[]; at: Int32Array } {
  let from = 0;
  const sets = sizes.map((size) => places.slice(from, from += size).map((place) => names[place]!)), at = placesIn(back);
  let k = 0;
  const rows = Array.from(at, (n) => {
    const set = sets[n]!;
    if (set.length === 0) return NO_COUNTS;
    const out: Record<string, number> = {};
    for (const name of set) out[name] = counts[k++]!;
    return out;
  });
  return { rows, at };
}

const total = (tally: Record<string, number>) => { let n = 0; for (const key in tally) n += tally[key]!; return n; };
const dollars = (micro: number | null) => (micro === null ? null : micro / 1e6);

/** What a list came in columns of: for each, a number a row; two rows with one number hold the same. */
export type Alike = Readonly<Record<'workspace' | 'project' | 'harness' | 'model' | 'branch' | 'agent' | 'links' | 'tools' | 'toolErrors' | 'toolTags', Int32Array>>;
const alike = new WeakMap<readonly Conversation[], Alike>();
/** The columns `all` was read from, while it stands in their order; undefined for a list made any other way. */
export const alikeIn = (all: readonly Conversation[]): Alike | undefined => alike.get(all);

/**
 * An answer that came and is not columns this page reads. `reason`, which the view reads as `failure(x).code`, says
 * which of the two is behind: `newer` when the answer names a later version of the columns, so the page was kept from
 * before; `older` for anything else, since a siftd from before the columns sends rows and says nothing of it.
 */
export class Unread extends Error {
  constructor(readonly reason: 'older' | 'newer') {
    super('siftd answered in a form this page does not read.');
  }
}

/** The conversations in a columns answer, in its order: what `toConversation` makes of the same rows. Anything else is `Unread`. */
export function decodeColumns(c: Columns): Conversation[] {
  if (c?.v !== COLUMNS_VERSION) throw new Unread(typeof c?.v === 'number' && c.v > COLUMNS_VERSION ? 'newer' : 'older');
  const { n, paid } = c;
  const packed = c.id;
  const ids = typeof packed === 'string' ? Array.from({ length: n }, (_, i) => `s_${packed.slice(i * ID_BODY, (i + 1) * ID_BODY)}`) : packed;
  const titles = words(c.title, text), stems = words(c.stem, (stem) => stem), branches = words(c.branch, text);
  const harnesses = words(c.harness, harnessOf), agents = words(c.agent, text), tasks = words(c.task, text), projects = words(c.project, text);
  const kins = words(c.links, (kinds) => kinOfLinks((kinds ?? '').split(' ')));
  let nth = 0, folder = 0;
  const places = words(c.workspace, (path) => place(path, c.remote[folder], c.owner[folder++]));
  const makers = words(c.model, (model) => ({ ...maker(model), rates: c.rates[nth++]! }));
  const tools = tallies(c.tools), failed = tallies(c.failed), shell = tallies(c.shell);
  const out: Conversation[] = new Array(n);
  let at = 0;
  for (let i = 0; i < n; i++) {
    at -= c.began[i]!;
    const { owner, workspace, remote } = places.of[places.at[i]!]!, { model, vendor, ore, rates } = makers.of[makers.at[i]!]!;
    const read = c.read[i]!, t5 = c.written5m[i]!, t1 = c.written1h[i]!, written = c.written[i]! + t5 + t1, output = c.output[i]!;
    const input = c.fresh[i]! + read + written;
    const spent = (part: number, tokens: number) => {
      const over = paid[part]![i]!;
      return over === null ? null : over + Math.floor(tokens * rates[part]! + 0.5);
    };
    const uncached = spent(0, Math.max(0, c.fresh[i]!)), fromCache = spent(1, read), toCache = spent(2, written), said = spent(3, output);
    const over = c.cost[i]!, saved = c.dividend[i]!;
    const cost = dollars(over === null ? null : over + (uncached ?? 0) + (fromCache ?? 0) + (toCache ?? 0) + (said ?? 0));
    const from = c.parent[i]!, took = c.took[i]!, title = titles.of[titles.at[i]!]!;
    out[i] = {
      id: ids[i]!,
      owner, workspace, name: projects.of[projects.at[i]!]!, remote, model, vendor, ore,
      harness: harnesses.of[harnesses.at[i]!]!,
      title,
      stem: stemOf(stems.of[stems.at[i]!] ?? title),
      at,
      turns: c.turns[i]!,
      tokens: c.tokens === null ? input + output : c.tokens[i]!,
      cost,
      tags: c.tags[i]!,
      parent: from === null ? '' : typeof from === 'number' ? ids[from]! : from,
      kin: kins.of[kins.at[i]!]!,
      agent: agents.of[agents.at[i]!]!,
      agentNote: tasks.of[tasks.at[i]!]!,
      ended: took === null ? at : at + took,
      branch: branches.of[branches.at[i]!]!,
      errors: c.errors === null ? total(failed.rows[i]!) : c.errors[i]!,
      tools: tools.rows[i]!,
      toolErrors: failed.rows[i]!,
      toolTags: shell.rows[i]!,
      usage: {
        input, cacheRead: read, cacheWrite5m: t5, cacheWrite1h: t1, cacheWriteOther: Math.max(0, c.written[i]!),
        output, reasoning: c.reasoning[i]!, cost,
        costUncached: dollars(uncached), costCacheRead: dollars(fromCache), costCacheWrite: dollars(toCache), costOutput: dollars(said),
        dividend: dollars(saved === null ? null : saved + Math.floor((read + written) * rates[0]! + 0.5) - (fromCache ?? 0) - (toCache ?? 0)),
      },
    };
  }
  alike.set(out, { workspace: places.at, project: projects.at, harness: harnesses.at, model: makers.at, branch: branches.at, agent: agents.at, links: kins.at, tools: tools.at, toolErrors: failed.at, toolTags: shell.at });
  return out;
}
