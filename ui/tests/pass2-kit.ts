// Shared by the pass-two tests (bays, ghosts, horizon, mounds): a corpus whose costs and
// tokens are all distinct (so "the costliest" has one answer), three labs in uneven shares, and
// layout helpers. Written from the requirements, not from the builders' tests.
import { layoutTable, type Item, type TableInput } from '../lib/table';
import { targetsFor, type Targets } from '../lib/field/store';
import { eachIn } from '../lib/field/grid';

export const HOUR = 3_600_000, DAY = 86_400_000;
export const NOW = Date.parse('2026-11-28T12:00:00Z');
export const ORES: Record<string, string> = { anthropic: 'ore.clay', openai: 'ore.jade', google: 'ore.lapis' };

export interface WorldOpts {
  /** ms between consecutive conversations (newest first). */
  every?: number;
  /** Every `nullEvery`th is unpriced (0: none). */
  nullEvery?: number;
  ws?: (i: number) => string;
  vendor?: (i: number) => string;
}

/** `n` conversations, newest first. Anthropic half, OpenAI three tenths, Google a fifth; costs and tokens distinct. */
export function world(n: number, o: WorldOpts = {}): Item[] {
  const every = o.every ?? DAY / 3, nullEvery = o.nullEvery ?? 9;
  return Array.from({ length: n }, (_, i) => {
    const r = i % 10;
    const vendor = o.vendor ? o.vendor(i) : r < 5 ? 'anthropic' : r < 8 ? 'openai' : 'google';
    return {
      id: `w${String(i).padStart(6, '0')}`, at: NOW - i * every, ended: NOW - i * every + 600_000,
      name: o.ws ? o.ws(i) : `ws${i % 5}`, harness: 'claude_code', vendor,
      tokens: 100 + ((i * 7919) % 99991),
      cost: nullEvery > 0 && i % nullEvery === nullEvery - 1 ? null : 0.02 + ((i * 6007) % 100003) / 997,
      ore: ORES[vendor]!, parent: '', kin: '', errors: 0,
    };
  });
}

export const frame = (items: Item[], over: Partial<TableInput> = {}): TableInput => ({
  width: 1440, height: 900, committed: 0, drafting: false, items, band: items.map(() => 0), openId: '', arrange: 'when', offset: 0, epoch: NOW, ...over,
});
export const lay = (items: Item[], over: Partial<TableInput> = {}) => { const table = layoutTable(frame(items, over)); return { table, t: targetsFor(table.seq)! }; };
export const targets = (items: Item[], over: Partial<TableInput> = {}): Targets => lay(items, over).t;

/** Every grain index the resting hit grid holds. */
export function inGrid(t: Targets): Set<number> {
  const seen = new Set<number>();
  eachIn(t.grid!, -10, -10, t.width + 10, t.height + 10, (i) => seen.add(i));
  return seen;
}

/** The `k` costliest of `idx`: priced by cost (dearest first), then unpriced by tokens. Costs here are distinct. */
export function dearest(items: Item[], idx: number[], k: number): number[] {
  return [...idx].sort((a, b) => {
    const ca = items[a]!.cost, cb = items[b]!.cost;
    if (ca === null && cb === null) return items[b]!.tokens - items[a]!.tokens;
    if (ca === null) return 1;
    if (cb === null) return -1;
    return cb - ca;
  }).slice(0, k);
}

export const range = (lo: number, hi: number) => Array.from({ length: Math.max(0, hi - lo) }, (_, k) => lo + k);
export const stackOf = (m: number) => Array.from({ length: m }, (_, k) => `m${k}`).join('|');
