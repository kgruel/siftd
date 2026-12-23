// The one kit of the field's tests: conversations, the answers laid from them, and the questions asked of an answer.
// What changes shape elsewhere is named once here: a conversation is `conv` (fixtures.ts), a sift is `sieve`.
import { DIAMOND, FIELD, HELD, JEWEL, MERGED, blankTargets, keepTargets, targetsFor, type Targets } from '../lib/field/store';
import { eachIn } from '../lib/field/grid';
import { layoutTable, type Item, type Table, type TableInput } from '../lib/table';
import { sift } from '../lib/sift';
import type { Conversation } from '../lib/corpus';

export const HOUR = 3_600_000, DAY = 24 * HOUR;
export const NOW = Date.parse('2026-11-28T12:00:00Z');
const ORES: Record<string, string> = { anthropic: 'ore.clay', openai: 'ore.jade', google: 'ore.lapis' };
const SERVICES = ['claude_code', 'codex_cli', 'antigravity_cli', 'pi_agent'];

export const range = (lo: number, hi: number) => Array.from({ length: Math.max(0, hi - lo) }, (_, k) => lo + k);
/** A number in [0, 1) for each k and salt: the same every run. */
export const noise = (k: number, salt = 0) => { const v = Math.sin((k + 1) * 78.233 + salt * 12.9898) * 43758.5453; return v - Math.floor(v); };

export interface WorldOptions {
  /** Between one conversation and the next. */
  every?: number;
  /** One in this many has no known cost (0: none). */
  unpriced?: number;
  ws?: (i: number) => string;
}
/** `n` conversations, newest first: half Anthropic's, three tenths OpenAI's, a fifth Google's; no two of one cost or weight. */
export function world(n: number, o: WorldOptions = {}): Item[] {
  const every = o.every ?? DAY / 3, unpriced = o.unpriced ?? 9;
  return Array.from({ length: n }, (_, i) => {
    const vendor = i % 10 < 5 ? 'anthropic' : i % 10 < 8 ? 'openai' : 'google', at = NOW - i * every;
    return {
      id: `w${i}`, at, ended: at + (i % 4) * HOUR, name: o.ws ? o.ws(i) : `ws${i % 5}`, harness: SERVICES[[0, 0, 0, 1, 1, 2, 3][i % 7]!]!, vendor,
      tokens: 100 + ((i * 7919) % 99991), cost: unpriced > 0 && i % unpriced === unpriced - 1 ? null : 0.02 + ((i * 6007) % 100003) / 997,
      ore: ORES[vendor]!, parent: '', kin: '', errors: i % 13 === 0 ? 2 : 0,
    };
  });
}
const newestFirst = (items: Item[]) => items.sort((a, b) => b.at - a.at || (a.id < b.id ? -1 : 1));
/** `n` conversations in a few busy hours of a month. */
export const bursts = (n: number, count: number, spread: number) =>
  newestFirst(world(n).map((c, i) => { const at = NOW - ((i % count) / count) * 30 * DAY - noise(i) * spread; return { ...c, at, ended: at + HOUR }; }));
/** `items`, and among them `count` swarms: a parent and `kids` sub-agents a minute apart. */
export function withSwarms(items: Item[], count: number, kids: number): Item[] {
  const span = items[0]!.at - items[items.length - 1]!.at;
  const swarms = range(0, count).flatMap((s) => {
    const at = NOW - ((s + 0.5) / count) * span, root = { ...items[0]!, id: `swarm${s}`, at, ended: at + HOUR };
    return [root, ...range(0, kids).map((k) => ({ ...root, id: `swarm${s}.${k}`, at: at + (k + 1) * 60_000, tokens: 500 * 4 ** (k % 3), parent: root.id, kin: 'subagent' }))];
  });
  return newestFirst([...items, ...swarms]);
}

export const input = (items: Item[], over: Partial<TableInput> = {}): TableInput => ({
  width: 1440, height: 900, committed: 0, drafting: false, items, band: items.map(() => 0), openId: '', arrange: 'when', zone: 'UTC', epoch: NOW, ...over,
});
export function lay(items: Item[], over: Partial<TableInput> = {}): { table: Table; t: Targets } {
  const table = layoutTable(input(items, over));
  return { table, t: targetsFor(table.seq)! };
}
/** `items` under bays that hold these many each, the newest in the first, and what is left in the pan. */
export function holding(items: Item[], sizes: readonly number[], over: Partial<TableInput> = {}) {
  const band = items.map(() => sizes.length), mine: number[][] = [];
  let at = 0;
  sizes.forEach((n, m) => { mine.push(range(at, at + n)); for (let i = at; i < at + n; i++) band[i] = m; at += n; });
  const committed = over.drafting ? sizes.length - 1 : sizes.length;
  return { mine, ...lay(items, { committed, band, stack: range(0, committed).map((m) => `m${m}`).join('|'), draft: over.drafting ? 'typed' : '', ...over }) };
}

/** A sift as the page asks for it. */
export const sieve = async (o: { stack?: string; draft?: string; arrange?: string; width?: number; open?: string } = {}): Promise<Awaited<ReturnType<typeof sift>>> =>
  sift([o.stack ?? '', o.draft ?? '', '', o.arrange ?? 'when', o.open ?? '', '', o.width ?? 1440, 900, 'UTC', '', '', 0, 0, 0, NOW, ''], {} as never, {} as never);
/** What `conv` takes to give a conversation its title. */
export const titled = (text: string) => ({ title: text });
/** A conversation as the table reads it. */
export const itemOf = ({ id, at, ended, name, harness, vendor, tokens, cost, ore, parent, kin, errors }: Conversation): Item => ({ id, at, ended, name, harness, vendor, tokens, cost, ore, parent, kin, errors });

/** An answer of `n` grains set by hand: for a flight, where one grain and its weight are the question. */
export function place(n: number, at: (i: number) => [number, number], over: Partial<Targets> = {}, mass: (i: number) => number = () => 1): Targets {
  const t = blankTargets(n);
  for (let i = 0; i < n; i++) { [t.x[i], t.y[i]] = at(i); t.r[i] = 3; t.a[i] = 1; t.mass[i] = mass(i); t.f[i] = FIELD; }
  Object.assign(t, { ids: range(0, n).map((i) => `g${i}`), width: 1440, height: 900, fieldY: 74, fieldH: 140, stageH: 238, hopperX: 28, hopperY: 144, beads: n <= 1200, kept: n }, over);
  keepTargets(t);
  return t;
}

// Questions of an answer.
export const all = (t: Targets) => range(0, t.n);
export const isKept = (t: Targets, i: number) => !(t.f[i]! & HELD);
export const isMerged = (t: Targets, i: number) => (t.f[i]! & MERGED) !== 0;
export const isJewel = (t: Targets, i: number) => (t.f[i]! & JEWEL) !== 0;
export const floorOf = (t: Targets) => t.fieldY + t.fieldH;
export const pan = (t: Targets) => t.strata.find((s) => s.key === 'pan')!;
/** How far apart two grains' edges are: under 0 they overlap. A diamond is measured as its circle. */
export const gap = (t: Targets, a: number, b: number) => Math.hypot(t.x[a]! - t.x[b]!, t.y[a]! - t.y[b]!) - t.r[a]! - t.r[b]!;
/** The pairs of `these` whose edges come nearer than `least`. */
export function closer(t: Targets, these: readonly number[], least: number): [number, number, number][] {
  const byX = [...these].sort((a, b) => t.x[a]! - t.x[b]!), out: [number, number, number][] = [];
  const most = Math.max(0, ...these.map((i) => t.r[i]!));
  byX.forEach((a, p) => { for (let q = p + 1; q < byX.length && t.x[byX[q]!]! - t.x[a]! < 2 * most + least + 1; q++) if (gap(t, a, byX[q]!) < least) out.push([a, byX[q]!, gap(t, a, byX[q]!)]); });
  return out;
}
/** How far a grain's ink reaches: a diamond's points past its circle. */
export const reachOf = (t: Targets, i: number) => t.r[i]! * (t.f[i]! & DIAMOND ? 1.2 : 1);
/** The grains a pointer can find. */
export function pickable(t: Targets): Set<number> {
  const out = new Set<number>();
  eachIn(t.grid!, -10, -10, t.width + 10, t.height + 10, (i) => out.add(i));
  return out;
}
/** The `k` dearest of these: the priced by cost, then the unpriced by tokens. */
export const dearest = (items: readonly Item[], these: readonly number[], k: number) =>
  new Set([...these].sort((a, b) => (items[b]!.cost ?? -1) - (items[a]!.cost ?? -1) || items[b]!.tokens - items[a]!.tokens).slice(0, k));
export interface Box { x0: number; y0: number; x1: number; y1: number }
export const meet = (a: Box, b: Box) => a.x0 < b.x1 && b.x0 < a.x1 && a.y0 < b.y1 && b.y0 < a.y1;
export const boxOf = (t: Targets, i: number): Box => ({ x0: t.x[i]! - t.r[i]!, y0: t.y[i]! - t.r[i]!, x1: t.x[i]! + t.r[i]!, y1: t.y[i]! + t.r[i]! });
