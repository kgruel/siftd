import type { Result, Sources } from '../app.contract.d.ts';
import { dropConversations, findConversation, type Conversation } from './corpus';
import { getJson, postJson, Refusal } from './http';
import { dropReader } from './reader';
import { barredBy } from './auth';
import { personSaid } from './people';
import { plural } from './format';
import { harnessMark } from './marks';

export interface Deps {
  getJson<T>(path: string): Promise<T>;
  postJson<T>(path: string, body: unknown, timeout?: number): Promise<T>;
  findConversation(id: string): Promise<Conversation | undefined>;
  /** The page keeps nothing of these any more: neither in the list nor what was read of them. */
  drop(ids: readonly string[]): void;
}

/** Who siftd says is asking (`GET /api/v1/me`): the name their conversations have as `owner`, null where nobody signs in. */
interface Me { name: string | null; tag: boolean; erase: Whose; project: Whose }
type Whose = 'own' | 'any' | 'none';
const whoseOf = (said: unknown): Whose => (said === 'any' || said === 'own' ? said : 'none');
/** A siftd without that route has no way to erase or to say a project, and refuses a tag only when it is sent. */
const UNSAID: Me = { name: null, tag: true, erase: 'none', project: 'none' };

/** siftd answers an erasure once its index has followed. */
const ERASE_WAIT = 180_000;

/** Who else keeps it, by name: a server's own archive is nobody's (null). Past four, the first three and how many more. */
export function namesOf(kept: readonly unknown[]): string {
  const names = kept.map((who) => (typeof who === 'string' && who !== '' ? personSaid(who) : 'this siftd itself')), n = names.length;
  if (n < 2) return names[0] ?? '';
  return n <= 4 ? `${names.slice(0, -1).join(', ')} and ${names[n - 1]}` : `${names.slice(0, 3).join(', ')} and ${n - 3} others`;
}

const others = (n: number) => plural(n, 'other conversation');

export function makeErase(deps: Deps): Pick<Sources, 'may' | 'erasure' | 'erase'> {
  let me: Promise<Me> | null = null;
  // Kept for as long as the page is open: signing in or out loads it again.
  const whoAsks = (): Promise<Me> => me ??= deps.getJson<any>('/api/v1/me').then((said): Me => ({
    name: typeof said?.name === 'string' ? said.name : null,
    tag: said?.may?.tag !== false,
    erase: whoseOf(said?.may?.erase),
    project: whoseOf(said?.may?.project),
  }), (e) => {
    if (!(e instanceof Refusal && e.status === 404)) me = null;
    return UNSAID;
  });

  /** What whoever asks may do to a conversation. One that only runs is not in the archive yet. */
  const standing = async (id: string): Promise<Result<'may'>> => {
    const c = await deps.findConversation(id), who = await whoAsks(), owner = c?.owner ?? '', whose = who.name !== null && owner !== who.name ? personSaid(owner) : '';
    const its = (whose: Whose): boolean => c !== undefined && (whose === 'any' || (whose === 'own' && owner !== '' && owner === who.name));
    return {
      id, tag: who.tag, signed: who.name !== null,
      erase: its(who.erase), project: its(who.project),
      whose,
      machines: who.name === null || owner === '' ? '' : whose === '' ? 'your' : `${whose}'s`,
    };
  };

  const may: Sources['may'] = ([id]) => standing(id);

  const viaOf = async (id: string): Promise<string> => harnessMark((await deps.findConversation(id).catch(() => undefined))?.harness || 'unknown').name;
  /** What stands in the way of erasing one, whoever asks; '' for nothing siftd has a name for. */
  const inTheWay = (kind: unknown, total: unknown, via: string): string =>
    kind === 'old_database' ? 'only the database of siftd 0.17 has it, which siftd reads and never changes.'
      : kind === 'shared_log' ? `${via} keeps ${others(Number(total) || 0)} in the same file, and siftd erases a file whole or not at all.` : '';

  /**
   * What erasing it would meet, said before anybody presses for it: how many sub-agents it sent, who else keeps it, and
   * whether it can be erased at all. A siftd that cannot say is not in the way: its answer to the erasure is.
   */
  const erasure: Sources['erasure'] = async ([id, ask]) => {
    const none = { id, ask, known: false, agents: 0, copies: 0, keptBy: '', refused: '' };
    try {
      const said = await deps.getJson<any>(`/api/v1/conversations/${encodeURIComponent(id)}/erase`), kept: unknown[] = Array.isArray(said?.also_kept_by) ? said.also_kept_by : [];
      const refused = said?.refused, stops = refused && refused.kind !== 'has_agents';
      return {
        ...none, known: true, agents: Number(said?.agents) || 0, copies: kept.length, keptBy: namesOf(kept),
        refused: stops ? `It cannot be erased: ${inTheWay(refused.kind, refused.total, await viaOf(id)) || String(refused.error ?? 'siftd does not say why.')}` : '',
      };
    } catch { return none; }
  };

  /** Why it was not erased, for the person who asked. siftd leaves a conversation it cannot erase whole. */
  const whyNot = (e: unknown, via: string): string => {
    if (!(e instanceof Refusal)) return 'siftd has not answered, so it may be erased or not. Open it again to see.';
    const way = inTheWay(e.kind, e.total, via);
    if (way !== '') return `Nothing was erased: ${way}`;
    if (e.status === 403) return `Nothing was erased. ${barredBy('This sign-in does not permit it.', e.message)}`;
    if (e.status === 404) return 'siftd no longer has it.';
    return e.message;
  };

  /**
   * Erases a conversation for good. `agents` is `with` or `alone`, and '' where the page knows of none it sent. One may
   * have come since: siftd then erases nothing and says how many (`agents` in the answer), for the person to choose.
   */
  const erase: Sources['erase'] = async ([id, agents, why]) => {
    const kept = { id, ok: false, sent: 0, machines: '', copies: 0, keptBy: '', old: false, late: false, agents: 0, error: '' }, reason = why.trim();
    // Known now: once it is erased nothing says whose it was.
    const machines = await standing(id).then((said) => said.machines, () => '');
    const via = await viaOf(id);
    try {
      const said = await deps.postJson<any>(`/api/v1/conversations/${encodeURIComponent(id)}/erase`, {
        ...(agents === '' ? {} : { agents: agents === 'with' }), ...(reason === '' ? {} : { reason }),
      }, ERASE_WAIT);
      const erased: string[] = Array.isArray(said?.erased) ? said.erased.map(String) : [id], late = said?.indexed === false;
      const keep: unknown[] = Array.isArray(said?.also_kept_by) ? said.also_kept_by : [];
      // Until its index follows, siftd lists them and answers with their text: the page says so, and hides nothing.
      if (!late) deps.drop(erased);
      return { ...kept, ok: true, sent: Math.max(0, erased.length - 1), machines, copies: keep.length, keptBy: namesOf(keep), old: Array.isArray(said?.in_old_database) && said.in_old_database.length > 0, late };
    } catch (e) {
      if (e instanceof Refusal && e.kind === 'has_agents') return { ...kept, agents: e.total };
      return { ...kept, error: whyNot(e, via) };
    }
  };

  return { may, erasure, erase };
}

const made = makeErase({
  getJson, postJson, findConversation,
  drop: (ids) => { dropConversations(ids); dropReader(ids); },
});
export const may: Sources['may'] = made.may;
export const erasure: Sources['erasure'] = made.erasure;
export const erase: Sources['erase'] = made.erase;
