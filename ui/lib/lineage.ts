import type { Result, Sources } from '../app.contract.d.ts';
import { calledOf, loadCorpus, type Conversation } from './corpus';
import { sentAs } from './columns';
import { conversationBase } from './reader';
import { compact, shortWhen, dollars } from './format';
import { harnessKey } from './table';
import { itemsOf } from './transcript';

type SwarmView = Result<'swarm'>;
type Sidetrack = SwarmView['sidetracks'][number];

const NONE: SwarmView = { status: 'none', rootId: '', rootTitle: '', rootTurns: 0, open: false, spawned: 0, tokens: '', cost: '', unpriced: 0, failed: 0, sent: [], tall: 0, comb: '', selfLeg: '', sidetracks: [] };

/** The calls that send an agent out: the canonical spawn, and the harnesses' own names for it where they are not
 *  mapped to it (Codex's `spawn_agent`, Antigravity's `invoke_subagent`). Never a poll, a kill or a message to one
 *  already out (`task.output`, `task.kill`, `task.message`, `send_message`), never a skill or a workflow. */
export const SPAWNS = ['task.spawn', 'spawn_agent', 'invoke_subagent'];

/** How many agents a conversation's narrative sent out (its spawn calls). */
export function spawnedIn(turns: any[]): number {
  let n = 0;
  for (const t of turns) for (const it of itemsOf(Array.isArray(t?.narrative) ? t.narrative : [])) if (it.kind === 'call' && SPAWNS.includes(it.name)) n += it.count;
  return n;
}

/** The turn of a hole that had begun last when a sidetrack began (its turns' start times, ascending), or -1 before the first. */
export function depthOf(starts: number[], at: number): number {
  let t = -1;
  for (let i = 0; i < starts.length; i += 1) if (starts[i]! > 0 && starts[i]! <= at) t = i;
  return t;
}

/** The drafted bore, drawn down as everywhere on this instrument: the hole down its left (from `HOLE_TOP` to as much
 *  short of its foot, at `HOLE_X`), and for each depth the swarm left it at a comb running right: one 8 px leg a
 *  sidetrack, 3 px apart, the count stamped once at its end. It is `BORE` px wide, and as tall unless the combs need more. */
export const BORE = 168, HOLE_X = 30.5, HOLE_TOP = 10, LEG = 8, PITCH = 3, SPINE = 6;
/** The least from one comb to the next: its legs and a stamp's height keep clear of the next one's spine and stamp. */
export const COMB_GAP = 13;
/** The most legs a comb draws (its count is stamped whole). */
export const LEGS_MAX = Math.floor((BORE - HOLE_X - SPINE - 26) / PITCH);

/** A turn's depth down the hole, on a pixel's middle (a sidetrack sent before the first turn leaves at its top). */
export function holeY(turn: number, turns: number, tall = BORE): number {
  return Math.round(HOLE_TOP + ((Math.max(0, turn) + 0.5) / Math.max(1, turns)) * (tall - 2 * HOLE_TOP)) + 0.5;
}

/** Each depth's comb: its spine from the hole, its legs, and where its count is stamped (`x`, and the comb's `y`). One
 *  that would lie on another stands clear of it, and its spine slants from the depth it left at. `self` is the leg of
 *  the conversation open now; `tall` is how tall it all is. */
export function combOf(sent: { turn: number; count: number }[], turns: number, self: { turn: number; at: number } | null): { comb: string; self: string; tall: number; stamps: { turn: number; count: number; y: number; x: number }[] } {
  const tall = Math.max(BORE, 2 * HOLE_TOP + 1 + (sent.length - 1) * COMB_GAP + LEG);
  const left = sent.map((s) => holeY(s.turn, turns, tall)), rows = left.slice();
  for (let i = 1; i < rows.length; i++) rows[i] = Math.max(rows[i]!, rows[i - 1]! + COMB_GAP);
  for (let i = rows.length - 1, foot = tall - LEG - 0.5; i >= 0; i--, foot = rows[i + 1]! - COMB_GAP) rows[i] = Math.min(rows[i]!, foot);
  let comb = '', mine = '';
  const stamps = sent.map((s, i) => {
    const y = rows[i]!, legs = Math.min(LEGS_MAX, s.count), end = HOLE_X + SPINE + (legs - 1) * PITCH;
    comb += `M${HOLE_X} ${left[i]}${y === left[i] ? '' : `L${HOLE_X + SPINE} ${y}`}H${end}`;
    for (let k = 0; k < legs; k += 1) {
      const leg = `M${HOLE_X + SPINE + k * PITCH} ${y}V${y + LEG}`;
      if (self && self.turn === s.turn && k === Math.min(self.at, legs - 1)) mine += leg;
      else comb += leg;
    }
    return { turn: s.turn, count: s.count, y, x: Math.ceil(end + 5) };
  });
  return { comb, self: mine, tall, stamps };
}

/** The swarm of `id` drawn as a bore: its hole, the depths sidetracks left it at (and how many at each), each sidetrack. */
export function swarmOf(id: string, all: readonly Conversation[], starts: number[], epoch: number, offset: number, spawned = 0): SwarmView {
  const me = all.find((c) => c.id === id);
  if (!me) return NONE;
  const rootId = me.parent !== '' && me.kin !== '' ? me.parent : id;
  const root = all.find((c) => c.id === rootId);
  const kids = all.filter((c) => c.parent === rootId && c.kin !== '' && c.id !== rootId).sort((a, b) => a.at - b.at || (a.id < b.id ? -1 : 1));
  if (!root || kids.length === 0) return { ...NONE, status: 'ready', rootId, rootTitle: root ? calledOf(root) : '', rootTurns: Math.max(root?.turns ?? 0, starts.length), open: rootId === id, spawned };
  const sidetracks: Sidetrack[] = kids.map((c) => ({
    id: c.id, ...sentAs(c), turn: depthOf(starts, c.at), when: shortWhen(c.at, epoch, offset), turns: c.turns,
    cost: c.cost === null ? '–' : dollars(c.cost), spent: c.cost ?? -1, failed: c.errors, via: harnessKey(c.harness), by: c.vendor, ore: c.ore, agent: c.agent, kin: c.kin, self: c.id === id,
  }));
  const at = new Map<number, number>();
  for (const s of sidetracks) at.set(s.turn, (at.get(s.turn) ?? 0) + 1);
  const rootTurns = Math.max(root.turns, starts.length);
  const me2 = sidetracks.find((s) => s.self);
  const self = me2 ? { turn: me2.turn, at: sidetracks.filter((s) => s.turn === me2.turn).indexOf(me2) } : null;
  const drawn = combOf([...at.entries()].sort((a, b) => a[0] - b[0]).map(([turn, count]) => ({ turn, count })), rootTurns, self);
  const priced = kids.filter((c) => c.cost !== null);
  const sums = {
    tokens: compact(kids.reduce((n, c) => n + c.tokens, 0)), cost: priced.length === 0 ? '' : dollars(priced.reduce((n, c) => n + c.cost!, 0)),
    unpriced: kids.length - priced.length, failed: kids.filter((c) => c.errors > 0).length,
  };
  return { status: 'ready', rootId, rootTitle: calledOf(root), rootTurns, open: rootId === id, spawned, ...sums, sent: drawn.stamps, comb: drawn.comb, tall: drawn.tall, selfLeg: drawn.self, sidetracks };
}

export const swarm: Sources['swarm'] = async ([id, offset, epoch]) => {
  try {
    const all = await loadCorpus();
    const me = all.find((c) => c.id === id);
    const rootId = me && me.parent !== '' && me.kin !== '' ? me.parent : id;
    let starts: number[] = [], spawned = 0;
    try {
      const base = await conversationBase(rootId);
      const turns: any[] = Array.isArray(base?.turns) ? base.turns : [];
      starts = turns.map((t: any) => Date.parse(String(t?.timestamp ?? '')) || 0);
      spawned = spawnedIn(turns);
    } catch { starts = []; }
    return swarmOf(id, all, starts, epoch, offset, spawned);
  } catch { return NONE; }
};
