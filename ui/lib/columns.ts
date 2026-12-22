// A conversation, and the two forms siftd sends the list of them in: rows, one
// object each (`toConversation`), which is the reference; and columns, one array
// a field (`decodeColumns`), which is what the page asks for. The writer of the
// columns is src/siftd/index/columns.py, and says there how each is packed.
// tests/columns.test.ts holds the two forms to one meaning, by running it.
import { vendorOf } from './marks';
import type { Usage } from './economy';

export interface Conversation {
  id: string;
  /** The full path. */
  workspace: string;
  /** Its last segment. */
  name: string;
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

export const STEM = 60;
const stemOf = (opening: string) => (opening.length < STEM ? '' : opening.slice(0, STEM));

// What each fact is when a server leaves it out, for both forms.
const place = (path: unknown) => { const workspace = String(path ?? ''); return { workspace, name: baseName(workspace) }; };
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
    ...place(c?.workspace),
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
/** Names; how many each row has; each one's place in the names; each one's count. */
type Tallies = [names: string[], sizes: number[], at: number[], counts: number[]];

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
  workspace: Words;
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

const COLUMNS_VERSION = 1;
const ID_BODY = 24;

function words<T>([vocabulary, back]: Words, read: (value: string | null) => T): T[] {
  const known = vocabulary.map(read);
  let seen = 0;
  return back.map((b) => (b === 0 ? known[seen++]! : known[seen - b]!));
}

const NO_COUNTS: Record<string, number> = Object.freeze({});

function tallies([names, sizes, at, n]: Tallies): Record<string, number>[] {
  let k = 0;
  return sizes.map((size) => {
    if (size === 0) return NO_COUNTS;
    const out: Record<string, number> = {};
    for (const end = k + size; k < end; k++) out[names[at[k]!]!] = n[k]!;
    return out;
  });
}

const total = (tally: Record<string, number>) => { let n = 0; for (const key in tally) n += tally[key]!; return n; };
const dollars = (micro: number | null) => (micro === null ? null : micro / 1e6);

/** The conversations in a columns answer, in its order: what `toConversation` makes of the same rows. */
export function decodeColumns(c: Columns): Conversation[] {
  if (c?.v !== COLUMNS_VERSION) throw new Error('siftd answered in a form this page does not read. Load the page again.');
  const { n, paid } = c;
  const packed = c.id;
  const ids = typeof packed === 'string' ? Array.from({ length: n }, (_, i) => `s_${packed.slice(i * ID_BODY, (i + 1) * ID_BODY)}`) : packed;
  const titles = words(c.title, text), stems = words(c.stem, (stem) => stem), places = words(c.workspace, place), branches = words(c.branch, text);
  const harnesses = words(c.harness, harnessOf), agents = words(c.agent, text), tasks = words(c.task, text);
  const kins = words(c.links, (kinds) => kinOfLinks((kinds ?? '').split(' ')));
  let nth = 0;
  const makers = words(c.model, (model) => ({ ...maker(model), rates: c.rates[nth++]! }));
  const tools = tallies(c.tools), failed = tallies(c.failed), shell = tallies(c.shell);
  const out: Conversation[] = new Array(n);
  let at = 0;
  for (let i = 0; i < n; i++) {
    at -= c.began[i]!;
    const { workspace, name } = places[i]!, { model, vendor, ore, rates } = makers[i]!;
    const read = c.read[i]!, t5 = c.written5m[i]!, t1 = c.written1h[i]!, written = c.written[i]! + t5 + t1, output = c.output[i]!;
    const input = c.fresh[i]! + read + written;
    const spent = (part: number, tokens: number) => {
      const over = paid[part]![i]!;
      return over === null ? null : over + Math.floor(tokens * rates[part]! + 0.5);
    };
    const uncached = spent(0, Math.max(0, c.fresh[i]!)), fromCache = spent(1, read), toCache = spent(2, written), said = spent(3, output);
    const over = c.cost[i]!, saved = c.dividend[i]!;
    const cost = dollars(over === null ? null : over + (uncached ?? 0) + (fromCache ?? 0) + (toCache ?? 0) + (said ?? 0));
    const from = c.parent[i]!, took = c.took[i]!;
    out[i] = {
      id: ids[i]!,
      workspace, name, model, vendor, ore,
      harness: harnesses[i]!,
      title: titles[i]!,
      stem: stemOf(stems[i] ?? titles[i]!),
      at,
      turns: c.turns[i]!,
      tokens: c.tokens === null ? input + output : c.tokens[i]!,
      cost,
      tags: c.tags[i]!,
      parent: from === null ? '' : typeof from === 'number' ? ids[from]! : from,
      kin: kins[i]!,
      agent: agents[i]!,
      agentNote: tasks[i]!,
      ended: took === null ? at : at + took,
      branch: branches[i]!,
      errors: c.errors === null ? total(failed[i]!) : c.errors[i]!,
      tools: tools[i]!,
      toolErrors: failed[i]!,
      toolTags: shell[i]!,
      usage: {
        input, cacheRead: read, cacheWrite5m: t5, cacheWrite1h: t1, cacheWriteOther: Math.max(0, c.written[i]!),
        output, reasoning: c.reasoning[i]!, cost,
        costUncached: dollars(uncached), costCacheRead: dollars(fromCache), costCacheWrite: dollars(toCache), costOutput: dollars(said),
        dividend: dollars(saved === null ? null : saved + Math.floor((read + written) * rates[0]! + 0.5) - (fromCache ?? 0) - (toCache ?? 0)),
      },
    };
  }
  return out;
}
