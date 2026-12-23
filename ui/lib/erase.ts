import type { Result, Sources } from '../app.contract.d.ts';
import { dropConversations, findConversation, getJson, kinOf, loadCorpus, postJson, Refusal, type Conversation } from './corpus';
import { dropReader } from './reader';
import { barredBy } from './auth';
import { plural } from './format';
import { harnessMark } from './marks';

export interface Deps {
  getJson<T>(path: string): Promise<T>;
  postJson<T>(path: string, body: unknown, timeout?: number): Promise<T>;
  findConversation(id: string): Promise<Conversation | undefined>;
  loadCorpus(): Promise<readonly Conversation[]>;
  /** The page keeps nothing of these any more: neither in the list nor what was read of them. */
  drop(ids: readonly string[]): void;
}

/** Who siftd says is asking (`GET /api/v1/me`): the name their conversations have as `owner`, null where nobody signs in. */
interface Me { name: string | null; tag: boolean; erase: 'own' | 'any' | 'none' }
/** A siftd without that route has no way to erase, and refuses a tag only when it is sent. */
const UNSAID: Me = { name: null, tag: true, erase: 'none' };

/** siftd answers an erasure once its index has followed. */
const ERASE_WAIT = 180_000;

/** The sub-agents a conversation sent, and those that they sent: `siftd` erases all of them with it, or none. */
export function agentsOf(id: string, all: readonly Conversation[]): string[] {
  const kin = kinOf(all), byId = new Map(all.map((c) => [c.id, c])), found = new Set([id]);
  for (const one of found) for (const child of kin.get(one) ?? []) if (byId.get(child)?.kin === 'subagent') found.add(child);
  found.delete(id);
  return [...found];
}

const others = (n: number) => plural(n, 'other conversation');

export function makeErase(deps: Deps): Pick<Sources, 'may' | 'erase'> {
  let me: Promise<Me> | null = null;
  // Kept for as long as the page is open: signing in or out loads it again.
  const whoAsks = (): Promise<Me> => me ??= deps.getJson<any>('/api/v1/me').then((said): Me => ({
    name: typeof said?.name === 'string' ? said.name : null,
    tag: said?.may?.tag !== false,
    erase: said?.may?.erase === 'any' || said?.may?.erase === 'own' ? said.may.erase : 'none',
  }), (e) => {
    if (!(e instanceof Refusal && e.status === 404)) me = null;
    return UNSAID;
  });

  /** What whoever asks may do to a conversation, and what erasing it would take along. One that only runs is not in the archive yet. */
  const standing = async (id: string): Promise<Result<'may'>> => {
    const c = await deps.findConversation(id), who = await whoAsks(), owner = c?.owner ?? '', whose = who.name !== null && owner !== who.name ? owner : '';
    return {
      id, tag: who.tag, signed: who.name !== null,
      erase: c !== undefined && (who.erase === 'any' || (who.erase === 'own' && owner !== '' && owner === who.name)),
      agents: c ? agentsOf(id, await deps.loadCorpus()).length : 0,
      whose,
      machines: who.name === null || owner === '' ? '' : whose === '' ? 'your' : `${whose}'s`,
    };
  };

  const may: Sources['may'] = ([id]) => standing(id);

  /** Why it was not erased, for the person who asked. siftd leaves a conversation it cannot erase whole. */
  const whyNot = (e: unknown, via: string): string => {
    if (!(e instanceof Refusal)) return 'siftd has not answered, so it may be erased or not. Open it again to see.';
    if (e.kind === 'old_database') return 'Nothing was erased: only the database of siftd 0.17 has it, which siftd reads and never changes.';
    if (e.kind === 'shared_log') return `Nothing was erased: ${via} keeps ${others(e.total)} in the same file, and siftd erases a file whole or not at all.`;
    if (e.status === 403) return `Nothing was erased. ${barredBy('This sign-in does not permit it.', e.message)}`;
    if (e.status === 404) return 'siftd no longer has it.';
    return e.message;
  };

  /**
   * Erases a conversation for good. `agents` is `with` or `alone`, and '' while the page knows of none it sent: siftd
   * may know better, erases nothing then, and says how many (`agents` in the answer), for the person to choose.
   */
  const erase: Sources['erase'] = async ([id, agents, why]) => {
    const kept = { id, ok: false, sent: 0, machines: '', old: false, late: false, agents: 0, error: '' }, reason = why.trim();
    // Known now: once it is erased nothing says whose it was.
    const machines = await standing(id).then((said) => said.machines, () => '');
    const via = harnessMark((await deps.findConversation(id).catch(() => undefined))?.harness || 'unknown').name;
    try {
      const said = await deps.postJson<any>(`/api/v1/conversations/${encodeURIComponent(id)}/erase`, {
        ...(agents === '' ? {} : { agents: agents === 'with' }), ...(reason === '' ? {} : { reason }),
      }, ERASE_WAIT);
      const erased: string[] = Array.isArray(said?.erased) ? said.erased.map(String) : [id], late = said?.indexed === false;
      // Until its index follows, siftd lists them and answers with their text: the page says so, and hides nothing.
      if (!late) deps.drop(erased);
      return { ...kept, ok: true, sent: Math.max(0, erased.length - 1), machines, old: Array.isArray(said?.in_old_database) && said.in_old_database.length > 0, late };
    } catch (e) {
      if (e instanceof Refusal && e.kind === 'has_agents') return { ...kept, agents: e.total };
      return { ...kept, error: whyNot(e, via) };
    }
  };

  return { may, erase };
}

const made = makeErase({
  getJson, postJson, findConversation, loadCorpus,
  drop: (ids) => { dropConversations(ids); dropReader(ids); },
});
export const may: Sources['may'] = made.may;
export const erase: Sources['erase'] = made.erase;
