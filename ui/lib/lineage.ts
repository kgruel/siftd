// The bore's papers: its swarm, as a drafted bore. The hole is the conversation the sub-agents were sent out
// from (this one, or its parent when this one is a sub-agent); each sub-agent or fork is a sidetrack leaving it
// at the depth it was sent: the parent's last turn that had begun when the sidetrack began. Everything is read
// from what the sieve already holds (lib/corpus.ts: `parent`, `kin`, `agent`) and the hole's own base fetch
// (its turns' times), so opening the paper asks the server for nothing new unless the hole is another
// conversation. A sidetrack the corpus does not hold is not drawn.
import type { Result, Sources } from '../app.contract.d.ts';
import { loadCorpus, type Conversation } from './corpus';
import { conversationBase } from './reader';
import { shortWhen, dollars } from './format';
import { harnessKey } from './table';
import { itemsOf } from './transcript';

type SwarmView = Result<'swarm'>;
type Sidetrack = SwarmView['sidetracks'][number];

const NONE: SwarmView = { status: 'none', rootId: '', rootTitle: '', rootTurns: 0, open: false, spawned: 0, sent: [], comb: '', selfLeg: '', sidetracks: [] };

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

/** The drafted bore, drawn down as everywhere on this instrument: a `BORE` px square, the hole down its left (from
 *  `HOLE_TOP` to `BORE - HOLE_TOP`, at `HOLE_X`), and each depth the swarm left it a comb running right: one 8 px leg
 *  a sidetrack, 3 px apart, the count stamped once at its end. */
export const BORE = 168, HOLE_X = 30.5, HOLE_TOP = 10, LEG = 8, PITCH = 3;
/** The most legs a comb draws (its count is stamped whole). */
export const LEGS_MAX = Math.floor((BORE - HOLE_X - 6 - 26) / PITCH);

/** A turn's depth down the hole, on a pixel's middle (a sidetrack sent before the first turn leaves at its top). */
export function holeY(turn: number, turns: number): number {
  return Math.round(HOLE_TOP + ((Math.max(0, turn) + 0.5) / Math.max(1, turns)) * (BORE - 2 * HOLE_TOP)) + 0.5;
}

/** Each depth's comb: its spine from the hole, its legs, and where its count is stamped (`x`, the spine's `y`); a stamp
 *  is left out within a stamp's height of the last one kept. `self` is the leg of the conversation open now. */
export function combOf(sent: { turn: number; count: number }[], turns: number, self: { turn: number; at: number } | null): { comb: string; self: string; stamps: { turn: number; count: number; y: number; x: number; stamp: boolean }[] } {
  let comb = '', mine = '';
  let lastStamp = -Infinity;
  const stamps = sent.map((s) => {
    const y = holeY(s.turn, turns), legs = Math.min(LEGS_MAX, s.count);
    const end = HOLE_X + 6 + (legs - 1) * PITCH;
    comb += `M${HOLE_X} ${y}H${end}`;
    for (let k = 0; k < legs; k += 1) {
      const leg = `M${HOLE_X + 6 + k * PITCH} ${y}V${y + LEG}`;
      if (self && self.turn === s.turn && k === Math.min(self.at, legs - 1)) mine += leg;
      else comb += leg;
    }
    const stamp = y - lastStamp >= 13;
    if (stamp) lastStamp = y;
    return { turn: s.turn, count: s.count, y, x: Math.ceil(end + 5), stamp };
  });
  return { comb, self: mine, stamps };
}

const titleOf = (c: Conversation) => (c.opening !== '' ? c.opening : c.name);

/** The swarm of `id` drawn as a bore: its hole, the depths sidetracks left it at (and how many at each), each sidetrack. */
export function swarmOf(id: string, all: readonly Conversation[], starts: number[], epoch: number, offset: number, spawned = 0): SwarmView {
  const me = all.find((c) => c.id === id);
  if (!me) return NONE;
  const rootId = me.parent !== '' && me.kin !== '' ? me.parent : id;
  const root = all.find((c) => c.id === rootId);
  const kids = all.filter((c) => c.parent === rootId && c.kin !== '' && c.id !== rootId).sort((a, b) => a.at - b.at || (a.id < b.id ? -1 : 1));
  if (!root || kids.length === 0) return { ...NONE, status: 'ready', rootId, rootTitle: root ? titleOf(root) : '', rootTurns: Math.max(root?.turns ?? 0, starts.length), open: rootId === id, spawned };
  const sidetracks: Sidetrack[] = kids.map((c) => ({
    id: c.id, title: titleOf(c), turn: depthOf(starts, c.at), when: shortWhen(c.at, epoch, offset), turns: c.turns,
    cost: c.cost === null ? '–' : dollars(c.cost), via: harnessKey(c.harness), by: c.vendor, ore: c.ore, agent: c.agent, kin: c.kin, self: c.id === id,
  }));
  const at = new Map<number, number>();
  for (const s of sidetracks) at.set(s.turn, (at.get(s.turn) ?? 0) + 1);
  const rootTurns = Math.max(root.turns, starts.length);
  // The open conversation's own leg, when it is one of the sidetracks: its place among those sent at its depth.
  const me2 = sidetracks.find((s) => s.self);
  const self = me2 ? { turn: me2.turn, at: sidetracks.filter((s) => s.turn === me2.turn).indexOf(me2) } : null;
  const drawn = combOf([...at.entries()].sort((a, b) => a[0] - b[0]).map(([turn, count]) => ({ turn, count })), rootTurns, self);
  return { status: 'ready', rootId, rootTitle: titleOf(root), rootTurns, open: rootId === id, spawned, sent: drawn.stamps, comb: drawn.comb, selfLeg: drawn.self, sidetracks };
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
