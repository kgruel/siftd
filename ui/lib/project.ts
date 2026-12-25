import type { Sources } from '../app.contract.d.ts';
import { agentsSent, corpusNow, renewCorpus, type Conversation } from './corpus';
import { postJson, Refusal } from './http';
import { conversationBase, renewReader } from './reader';
import { knownBy } from './transcript';
import { barredBy } from './auth';
import { plural } from './format';

export interface Deps {
  postJson<T>(path: string, body: unknown, timeout?: number): Promise<T>;
  /** Every conversation the page shows, newest first. */
  all(): readonly Conversation[];
  /** A conversation as siftd answers it: `project`, `project_by` and `project_from` say where it is and why, `ran_in` where it ran. */
  read(id: string): Promise<any>;
  /** Where any is may have changed: the list and what was read are asked for again. */
  renew(id: string): Promise<unknown>;
}

/** siftd answers once its index has followed, and a folder may have many thousands in it. */
const SAY_WAIT = 180_000;
/** How many projects are offered at once. */
const OFFERED = 5;

/**
 * The place that all of can be said to be in a project with this one: what a rule names, where one decides; else the
 * repository, which other checkouts of it are in too; else the folder. A folder's path begins with a slash, and an
 * address with its host, which alone is no repository's. It is this conversation's own, and not what its folder is now.
 */
function placeOf(answer: any): string {
  const { folder, repository } = answer?.project_by === 'place' ? answer.project_from ?? {} : {}, ran = answer?.ran_in ?? {};
  if (typeof (folder ?? repository) === 'string') return folder ?? repository;
  return typeof ran.repository === 'string' && ran.repository.includes('/') ? ran.repository : typeof ran.folder === 'string' ? ran.folder : '';
}
const placed = (place: string, project: string | null) => ({ [place.startsWith('/') ? 'folder' : 'repository']: place, project });

/** What was said, of the conversation or of its place, and not of the one that sent it: that is taken back there. */
const backOf = (answer: any, place: string): 'it' | 'place' | '' =>
  answer?.project_by === 'said' && !answer.project_from ? 'it' : answer?.project_by === 'place' && place !== '' ? 'place' : '';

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

export function makeProject(deps: Deps): Pick<Sources, 'projectAt' | 'projectGoes' | 'sayProject'> {
  const projectAt: Sources['projectAt'] = async ([id, ask, draft, signed]) => {
    const answer = await deps.read(id), all = deps.all();
    const project = String(answer?.project ?? ''), typed = draft.trim(), count = projectsIn(all);
    // Where nobody signs in, what is said of a place is of this machine's own, and not of those that somebody is recorded for.
    const place = signed || !answer?.owner ? placeOf(answer) : '';
    return {
      id, ask, project, known: knownBy(answer).known, back: backOf(answer, place), agents: agentsBelow(id, all), place,
      names: offered(typed, count, project), fresh: typed !== '' && !count.has(typed),
    };
  };

  /**
   * What a word about the whole place would do, as siftd says it of a project that nobody has yet: how many ran there, how many
   * would go, and how many of those are in other projects than this one now, and in which.
   */
  const projectGoes: Sources['projectGoes'] = async ([id, ask, place]) => {
    const project = String((await deps.read(id))?.project ?? ''), count = projectsIn(deps.all());
    let name = 'somewhere new';
    while (count.has(name)) name += ' yet';
    const told = await deps.postJson<any>('/api/v1/projects/places', { ...placed(place, name), dry_run: true }, SAY_WAIT).catch(() => null);
    const from: any[] = Array.isArray(told?.from) ? told.from : [], away = from.filter((one) => one?.project && one.project !== project);
    return {
      id, ask, place, known: typeof told?.ran === 'number', ran: Number(told?.ran) || 0, go: Number(told?.moved) || 0,
      away: away.reduce((n, one) => n + (Number(one.conversations) || 0), 0), others: away.length === 1 ? String(away[0].project) : plural(away.length, 'other project'),
    };
  };

  /** Why nothing was said, for the person who said it. */
  const whyNot = (e: unknown): string => {
    if (!(e instanceof Refusal)) return 'siftd has not answered, so it may have been said or not. Load the page again to see.';
    if (e.status === 403) return `Nothing was said. ${barredBy('This sign-in does not permit it.', e.message)}`;
    if (e.status === 404) return 'siftd no longer has it.';
    return `Nothing was said: ${e.message}`;
  };

  /**
   * Says that a conversation ("it"), or all that ran in `place` ("place"), is in a project; with none, takes back what was
   * said of that. The place is the one the page shows, so that what goes is what it said would go.
   */
  const sayProject: Sources['sayProject'] = async ([id, ask, name, about, place]) => {
    const project = name.trim() || null, whole = about === 'place';
    if (whole && place === '') return { id, ask, said: '', error: 'Nothing was said: siftd does not know where it ran.' };
    try {
      const reply = whole
        ? await deps.postJson<any>('/api/v1/projects/places', placed(place, project), SAY_WAIT)
        : await deps.postJson<any>('/api/v1/projects/conversations', { conversations: [id], project }, SAY_WAIT);
      await deps.renew(id).catch(() => {});
      const moved = Number(reply?.moved) || 0, now = String((await deps.read(id).catch(() => null))?.project ?? '');
      return { id, ask, error: '', said: whatIsSo(project, whole, moved, now) };
    } catch (e) {
      return { id, ask, said: '', error: whyNot(e) };
    }
  };

  return { projectAt, projectGoes, sayProject };
}

/** What is so once it is said. `moved` counts all that are in another project than before; `now` is where this one is. */
function whatIsSo(project: string | null, whole: boolean, moved: number, now: string): string {
  const more = moved > 1 ? `, and ${plural(moved - 1, 'other')} moved with it` : '';
  if (project === null) return `Taken back. It is ${inIt(now)} now${more}.`;
  if (!whole) return moved === 0 ? `It is in ${project}, as you say.` : `It is in ${project} now${more}.`;
  const stays = now === project ? '' : ` This one stays ${inIt(now)}.`, later = `What runs there later goes to ${project} too.`;
  return `${moved === 0 ? 'None had to move.' : `${plural(moved, 'conversation')} moved to ${project}.`}${stays} ${later}`;
}

const made = makeProject({
  postJson, all: () => corpusNow() ?? [], read: conversationBase,
  renew: (id) => Promise.all([renewCorpus(), renewReader(id)]),
});
export const projectAt: Sources['projectAt'] = made.projectAt;
export const projectGoes: Sources['projectGoes'] = made.projectGoes;
export const sayProject: Sources['sayProject'] = made.sayProject;
