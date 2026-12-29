import type { Conversation } from '../lib/corpus';
import type { Usage } from '../lib/economy';

let n = 0;

/** A usage whose dollars add up: input split into a cache read, writes and the rest. */
export function usageOf(tokens: number, cost: number | null, over: Partial<Usage> = {}): Usage {
  const output = Math.round(tokens * 0.01);
  const input = tokens - output;
  const cacheRead = Math.round(input * 0.95);
  const w5 = Math.round(input * 0.02), w1 = Math.round(input * 0.01);
  const priced = cost !== null;
  return {
    input, cacheRead, cacheWrite5m: w5, cacheWrite1h: w1, cacheWriteOther: 0, output, reasoning: 0,
    cost, costUncached: priced ? cost * 0.1 : null, costCacheRead: priced ? cost * 0.4 : null,
    costCacheWrite: priced ? cost * 0.2 : null, costOutput: priced ? cost * 0.3 : null, dividend: priced ? cost * 8 : null,
    ...over,
  };
}

export function conv(over: Partial<Conversation> & { at?: number } = {}): Conversation {
  n++;
  const model = over.model ?? 'claude-opus-5-5';
  const vendor = over.vendor ?? 'anthropic';
  const tokens = over.tokens ?? 50_000;
  const cost = over.cost === undefined ? 1 : over.cost;
  const at = over.at ?? Date.UTC(2026, 10, 20, 10);
  return {
    id: `c${n}`, owner: '', workspace: `/w/${over.name ?? 'siftd'}`, name: 'siftd', remote: '', model, vendor, harness: 'claude_code', title: `open ${n}`, stem: '',
    ore: vendor === 'anthropic' ? 'ore.clay' : vendor === 'openai' ? 'ore.jade' : vendor === 'google' ? 'ore.lapis' : 'ore.slate',
    at, turns: 2, tokens, cost, tags: [],
    parent: '', kin: '', agent: '', agentNote: '', ended: at + 600_000, branch: '',
    errors: 0, tools: {}, toolErrors: {}, toolTags: {},
    usage: usageOf(tokens, cost),
    ...over,
  };
}

/** A row as siftd answers it with every `visible` value on, for `encodeRows`. */
export const wireRow = (over: Record<string, unknown> = {}): Record<string, unknown> => ({
  id: 'a', workspace: '/w', project: 'w', model: 'm', started_at: '2026-11-20T10:00:00Z', prompts: 1, responses: 1, tokens: 1, cost: null, tags: [], harness: 'claude_code', title: String(over.id ?? 'a'),
  ended_at: '2026-11-20T10:01:00Z', error_count: 0, tool_calls: {}, tool_errors: {}, tool_tags: {}, input_tokens: 1, cache_read_tokens: 0, cache_creation_tokens: 0,
  cache_creation_5m_tokens: null, cache_creation_1h_tokens: null, output_tokens: 0, reasoning_tokens: null, cost_uncached_input: null, cost_cache_read: null,
  cost_cache_write: null, cost_output: null, cache_dividend: null, ...over,
});

/** The field names of each shape in shapes.contract, for "answers exactly its shape". */
export function shapeFields(source: string): Map<string, { name: string; type: string }[]> {
  const out = new Map<string, { name: string; type: string }[]>();
  let current: { name: string; type: string }[] | null = null;
  for (const line of source.split('\n')) {
    const head = /^shape (\w+)/.exec(line);
    if (head) { current = []; out.set(head[1]!, current); continue; }
    const field = /^  (\w+): (.+)$/.exec(line);
    if (field && current) current.push({ name: field[1]!, type: field[2]!.trim() });
    else if (!/^\s*(\/\/.*)?$/.test(line)) current = null;
  }
  return out;
}

/** Six grains in two places, as the wire sends them (direction.md, "The wire"). */
export const ATLAS_WIRE = {
  status: 'ready',
  index: { built_at: '2026-11-29T18:01:34Z', model: 'BAAI/bge-small-en-v1.5', dimension: 384, conversations_indexed: 6, conversations_total: 7, chunks: 40 },
  layout: { method: 'knn-force', version: 1, k: 15, epochs: 200, seed: 0, survey: '5f1c9a2e', surveyed_at: '2026-11-29T22:10:04Z', placed_later: 1, neighbours_kept: 0.61 },
  points: {
    ids: ['a1', 'a2', 'a3', 'b1', 'b2', 'b3'],
    x: [-0.9, -0.8, -0.7, 0.5, 0.6, 1],
    y: [-0.5, -0.4, -0.6, 0.2, 0.3, 0.1],
    cluster: [0, 0, 0, 1, 1, 1],
    nn: [1, 2, -1, 0, 2, -1, 0, 1, -1, 4, 5, -1, 3, 5, -1, 3, 4, -1],
  },
  clusters: [
    { id: 0, size: 3, name: 'siftd / sieve', terms: ['sieve', 'filter'], workspace: { name: 'siftd', path: '/home/a/code/siftd', share: 0.83 }, harness: { name: 'claude_code', share: 0.6 }, centre: [-0.8, -0.4], exemplars: ['a2', 'a1', 'a3'] },
    { id: 1, size: 3, name: 'core / assignment', terms: ['assignment'], workspace: null, harness: null, centre: [0.6, 0.3], exemplars: ['b2'] },
  ],
  unplaced: { count: 1, ids: ['z9'] },
};

export function contractBlock(source: string, opening: RegExp): string {
  const lines = source.split('\n').filter((line) => !line.trimStart().startsWith('//'));
  const start = lines.findIndex((line) => opening.test(line));
  if (start < 0) throw new Error(`Missing contract block: ${opening}`);
  const indent = lines[start]!.search(/\S/);
  let end = start + 1;
  while (end < lines.length) {
    const line = lines[end]!;
    const depth = line.search(/\S/);
    if (depth >= 0 && depth <= indent) break;
    end++;
  }
  return lines.slice(start, end).join('\n');
}

/** The conditions a node of a contract is drawn under: every `if` it stands in, as a function of the names they read. */
export function drawnWhen(source: string, node: string): ((names: Record<string, unknown>) => boolean)[] {
  const lines = source.split('\n').filter((line) => line.trim() !== '' && !line.trimStart().startsWith('//'));
  const depth = (line: string) => line.search(/\S/);
  return lines.flatMap((line, at) => {
    if (!line.includes(node)) return [];
    const under: string[] = [];
    let edge = depth(line);
    for (let i = at - 1; i >= 0 && edge > 0; i--) {
      if (depth(lines[i]!) >= edge) continue;
      edge = depth(lines[i]!);
      const said = lines[i]!.match(/^\s*(?:else )?if (.+)$/)?.[1];
      if (/^\s*else/.test(lines[i]!)) throw new Error(`an else over ${node}: say what it is the other side of`);
      if (said) under.push(`(${said.replace(/\band\b/g, '&&').replace(/\bor\b/g, '||').replace(/\bnot\b/g, '!')})`);
    }
    const reads = under.join(' && ') || 'true';
    return [(names) => Boolean(new Function(...Object.keys(names), `return ${reads}`)(...Object.values(names)))];
  });
}
