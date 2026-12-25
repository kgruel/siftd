import type { Sources } from '../app.contract.d.ts';
import { agentsSent, corpusNow, findConversation, renewCorpus, type Conversation } from './corpus';
import { postJson, Refusal } from './http';
import { conversationBase, renewReader } from './reader';
import { addressOf } from './folders';
import { knownBy } from './transcript';
import { barredBy } from './auth';
import { plural } from './format';

export interface Deps {
  postJson<T>(path: string, body: unknown, timeout?: number): Promise<T>;
  findConversation(id: string): Promise<Conversation | undefined>;
  /** Every conversation the page shows, newest first. */
  all(): readonly Conversation[];
  /** A conversation as siftd answers it: `project`, `project_by` and `project_from` say where it is and why. */
  read(id: string): Promise<any>;
  /** Where any is may have changed: the list and what was read are asked for again. */
  renew(id: string): Promise<unknown>;
}

/** siftd answers once its index has followed, and a folder may have many thousands in it. */
const SAY_WAIT = 180_000;
/** How many projects are offered at once. */
const OFFERED = 5;

/** What all of can be said to be in a project: a folder with those below it, or a repository's address with those below that. */
interface Place { kind: 'folder' | 'repository'; name: string }

const below = (path: string, top: string): boolean => path === top || path.startsWith(top.endsWith('/') ? top : `${top}/`);
/** By remote: many thousands of conversations have a few hundred between them. */
const addresses = new Map<string, string>();
function addressIn(remote: string): string {
  let address = addresses.get(remote);
  if (address === undefined) addresses.set(remote, address = addressOf(remote));
  return address;
}
const ranIn = (place: Place, c: Conversation): boolean => below(place.kind === 'folder' ? c.workspace : addressIn(c.remote), place.name);

/** The place a rule speaks of, where one decides; else the repository, which other checkouts of it are in too; else the folder. */
function placeOf(c: Conversation, answer: any): Place | null {
  const from = answer?.project_from ?? {};
  if (answer?.project_by === 'place') {
    if (typeof from.folder === 'string') return { kind: 'folder', name: from.folder };
    if (typeof from.repository === 'string') return { kind: 'repository', name: from.repository };
  }
  const address = addressIn(c.remote);
  if (address.includes('/')) return { kind: 'repository', name: address };
  return c.workspace.startsWith('/') ? { kind: 'folder', name: c.workspace } : null;
}

/** What was said, of the conversation or of its place, and not of the one that sent it: that is taken back there. */
const backOf = (answer: any, place: Place | null): 'it' | 'place' | '' =>
  answer?.project_by === 'said' && !answer.project_from ? 'it' : answer?.project_by === 'place' && place !== null ? 'place' : '';

/** How many go with it: the agents it sent, those that they sent, and so on. A fork is a conversation of its own, and stays. */
function agentsBelow(id: string, all: readonly Conversation[]): number {
  const sent = agentsSent(all), below = new Set<string>();
  const from = (one: string): void => { for (const agent of sent.get(one) ?? []) if (!below.has(agent)) { below.add(agent); from(agent); } };
  from(id);
  return below.size;
}

/** The projects there are, the one that something ran in last first. */
function projectsIn(all: readonly Conversation[]): Map<string, number> {
  const count = new Map<string, number>();
  for (const c of all) if (c.name !== '') count.set(c.name, (count.get(c.name) ?? 0) + 1);
  return count;
}

/** Those offered for what is typed: the last ones worked in for nothing, else those that begin so and then those that have it in them, the largest first. */
function offered(typed: string, count: Map<string, number>, but: string): string[] {
  const small = typed.toLowerCase(), names = [...count.keys()].filter((name) => name !== but && name !== typed && name.toLowerCase().includes(small));
  if (small === '') return names.slice(0, OFFERED);
  const begins = (name: string) => (name.toLowerCase().startsWith(small) ? 0 : 1);
  return names.sort((a, b) => begins(a) - begins(b) || count.get(b)! - count.get(a)! || (a < b ? -1 : 1)).slice(0, OFFERED);
}

const inIt = (project: string): string => (project === '' ? 'in no project' : `in ${project}`);

export function makeProject(deps: Deps): Pick<Sources, 'projectAt' | 'sayProject'> {
  const projectAt: Sources['projectAt'] = async ([id, ask, draft, signed]) => {
    const [c, answer] = await Promise.all([deps.findConversation(id), deps.read(id)]), all = deps.all();
    const project = String(answer?.project ?? ''), typed = draft.trim(), count = projectsIn(all);
    // Where nobody signs in, what is said of a place is of this machine's own, and not of those that somebody is recorded for.
    const place = c && (signed || c.owner === '') ? placeOf(c, answer) : null;
    const there = place === null ? [] : all.filter((one) => one.owner === c!.owner && ranIn(place, one));
    const away = there.filter((one) => one.name !== '' && one.name !== project), others = new Set(away.map((one) => one.name));
    return {
      id, ask, project, known: knownBy(answer).known, back: backOf(answer, place), agents: agentsBelow(id, all),
      place: place?.name ?? '', ran: there.length, away: away.length, others: others.size === 1 ? [...others][0]! : plural(others.size, 'other project'),
      names: offered(typed, count, project), fresh: typed !== '' && !count.has(typed),
    };
  };

  /** Why nothing was said, for the person who said it. */
  const whyNot = (e: unknown): string => {
    if (!(e instanceof Refusal)) return 'siftd has not answered, so it may have been said or not. Load the page again to see.';
    if (e.status === 403) return `Nothing was said. ${barredBy('This sign-in does not permit it.', e.message)}`;
    if (e.status === 404) return 'siftd no longer has it.';
    return `Nothing was said: ${e.message}`;
  };

  /** Says that a conversation ("it"), or all that ran where it did ("place"), is in a project; with none, takes back what was said of that. */
  const sayProject: Sources['sayProject'] = async ([id, ask, name, about]) => {
    const project = name.trim() || null;
    try {
      const c = await deps.findConversation(id), place = about === 'place' && c ? placeOf(c, await deps.read(id)) : null;
      if (about === 'place' && place === null) return { id, ask, said: '', error: 'Nothing was said: siftd does not know where it ran.' };
      const reply = place === null
        ? await deps.postJson<any>('/api/v1/projects/conversations', { conversations: [id], project }, SAY_WAIT)
        : await deps.postJson<any>('/api/v1/projects/places', { [place.kind]: place.name, project }, SAY_WAIT);
      await deps.renew(id).catch(() => {});
      const moved = Number(reply?.moved) || 0, now = String((await deps.read(id).catch(() => null))?.project ?? '');
      return { id, ask, error: '', said: whatIsSo(project, place, moved, now) };
    } catch (e) {
      return { id, ask, said: '', error: whyNot(e) };
    }
  };

  return { projectAt, sayProject };
}

/** What is so once it is said. `moved` counts all that are in another project than before; `now` is where this one is. */
function whatIsSo(project: string | null, place: Place | null, moved: number, now: string): string {
  const more = moved > 1 ? `, and ${plural(moved - 1, 'other')} moved with it` : '';
  if (project === null) return `Taken back. It is ${inIt(now)} now${more}.`;
  if (place === null) return moved === 0 ? `It is in ${project}, as you say.` : `It is in ${project} now${more}.`;
  const stays = now === project ? '' : ` This one stays ${inIt(now)}.`, later = `What runs there later goes to ${project} too.`;
  return `${moved === 0 ? 'None had to move.' : `${plural(moved, 'conversation')} moved to ${project}.`}${stays} ${later}`;
}

const made = makeProject({
  postJson, findConversation, all: () => corpusNow() ?? [], read: conversationBase,
  renew: (id) => Promise.all([renewCorpus(), renewReader(id)]),
});
export const projectAt: Sources['projectAt'] = made.projectAt;
export const sayProject: Sources['sayProject'] = made.sayProject;
