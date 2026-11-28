// Conversations for the assay's tests: every field the corpus keeps, with an
// economy, tools and lineage, overridable one by one.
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
    id: `c${n}`, workspace: '/w/siftd', name: 'siftd', model, vendor, harness: 'claude_code', opening: `open ${n}`,
    ore: vendor === 'anthropic' ? 'ore.clay' : vendor === 'openai' ? 'ore.jade' : vendor === 'google' ? 'ore.lapis' : 'ore.slate',
    at, turns: 2, tokens, cost, tags: [],
    parent: '', kin: '', agent: '', agentNote: '', ended: at + 600_000, branch: '',
    errors: 0, tools: {}, toolErrors: {}, toolTags: {},
    usage: usageOf(tokens, cost),
    ...over,
  };
}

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
