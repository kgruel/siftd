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

type SwarmView = Result<'swarm'>;
type Sidetrack = SwarmView['sidetracks'][number];

const NONE: SwarmView = { status: 'none', rootId: '', rootTitle: '', rootTurns: 0, open: false, sent: [], fans: '', sidetracks: [] };

/** The turn of a hole that had begun last when a sidetrack began (its turns' start times, ascending), or -1 before the first. */
export function depthOf(starts: number[], at: number): number {
  let t = -1;
  for (let i = 0; i < starts.length; i += 1) if (starts[i]! > 0 && starts[i]! <= at) t = i;
  return t;
}

/** The drafted bore's fans, in a 1000 by 64 drawing (the hole along y 10, depth running right): at each depth the
 *  swarm left it, its sidetracks drilled off down-right, four lines at most a fan. */
export function fansOf(sent: { turn: number; count: number }[], turns: number): string {
  return sent.map((s) => {
    const x = Math.floor(((Math.max(0, s.turn) + 0.5) / Math.max(1, turns)) * 1000);
    return Array.from({ length: Math.min(4, s.count) }, (_, k) => `M${x} 10L${x + 10 + k * 7} 44`).join('');
  }).join('');
}

const titleOf = (c: Conversation) => (c.opening !== '' ? c.opening : c.name);

/** The swarm of `id` drawn as a bore: its hole, the depths sidetracks left it at (and how many at each), each sidetrack. */
export function swarmOf(id: string, all: readonly Conversation[], starts: number[], epoch: number, offset: number): SwarmView {
  const me = all.find((c) => c.id === id);
  if (!me) return NONE;
  const rootId = me.parent !== '' && me.kin !== '' ? me.parent : id;
  const root = all.find((c) => c.id === rootId);
  const kids = all.filter((c) => c.parent === rootId && c.kin !== '' && c.id !== rootId).sort((a, b) => a.at - b.at || (a.id < b.id ? -1 : 1));
  if (!root || kids.length === 0) return { ...NONE, status: 'ready', rootId, rootTitle: root ? titleOf(root) : '', rootTurns: Math.max(root?.turns ?? 0, starts.length), open: rootId === id };
  const sidetracks: Sidetrack[] = kids.map((c) => ({
    id: c.id, title: titleOf(c), turn: depthOf(starts, c.at), when: shortWhen(c.at, epoch, offset), turns: c.turns,
    cost: c.cost === null ? '–' : dollars(c.cost), via: harnessKey(c.harness), by: c.vendor, ore: c.ore, agent: c.agent, kin: c.kin, self: c.id === id,
  }));
  const at = new Map<number, number>();
  for (const s of sidetracks) at.set(s.turn, (at.get(s.turn) ?? 0) + 1);
  const sent = [...at.entries()].sort((a, b) => a[0] - b[0]).map(([turn, count]) => ({ turn, count }));
  const rootTurns = Math.max(root.turns, starts.length);
  return { status: 'ready', rootId, rootTitle: titleOf(root), rootTurns, open: rootId === id, sent, fans: fansOf(sent, rootTurns), sidetracks };
}

export const swarm: Sources['swarm'] = async ([id, offset, epoch]) => {
  try {
    const all = await loadCorpus();
    const me = all.find((c) => c.id === id);
    const rootId = me && me.parent !== '' && me.kin !== '' ? me.parent : id;
    let starts: number[] = [];
    try {
      const base = await conversationBase(rootId);
      starts = (Array.isArray(base?.turns) ? base.turns : []).map((t: any) => Date.parse(String(t?.timestamp ?? '')) || 0);
    } catch { starts = []; }
    return swarmOf(id, all, starts, epoch, offset);
  } catch { return NONE; }
};
