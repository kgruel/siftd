// Who touched a file: what a `file:` or a `wrote:` filter asks of siftd.
//
// siftd holds the paths that file tools named, so an answer here is of recorded paths. A conversation that
// worked through the shell alone names none, and `unnamed` says which those are: a filter holds them back like
// any other, and its tray says so.
//
// One answer holds all the list needs of a filter: which conversations, and what each did to the file. So the
// rows say why they are here in the frame they are drawn, where a word's passages come after.
import { getJson, type Conversation } from './corpus';
import { group } from './format';
import type { FilterSpec } from './filter';
import type { Moment, Quote } from './search';

export type FileSpec = Extract<FilterSpec, { kind: 'file' | 'wrote' }>;
export const ofFile = (spec: FilterSpec | undefined): spec is FileSpec => spec?.kind === 'file' || spec?.kind === 'wrote';

/** What a conversation did to the files a name means: how often, to how many of them, and which one when it was one. */
export interface Touch { reads: number; edits: number; writes: number; files: number; path: string }
export interface Touched { ids: Set<string>; by: Map<string, Touch> }

const whole = (v: unknown): number => (typeof v === 'number' && Number.isFinite(v) && v > 0 ? Math.trunc(v) : 0);
const query = (spec: FileSpec) => `${spec.kind}=${encodeURIComponent(spec.value)}`;

const asked = new Map<string, Promise<Touched>>();
/** The answers that are here, by the same names: a tray and a row read them without waiting. */
const here = new Map<string, Touched>();
let unnamed: Promise<void> | null = null;
let nameless: ReadonlySet<string> = new Set();

/** The conversations that did file work and name no file: asked once, with the first filter; without an answer the tray does not speak of them. */
function askUnnamed(): Promise<void> {
  unnamed ??= getJson<{ conversations?: { id: string }[] }>('/api/v1/conversations?n=1000000&fields=id&files_recorded=false')
    .then((body) => { nameless = new Set((body.conversations ?? []).map((c) => String(c.id))); }, () => { unnamed = null; });
  return unnamed;
}
export const namesNoFile = (id: string): boolean => nameless.has(id);

/** Who touched the file a filter names (changed it, for `wrote:`). Nobody touched a file with no name yet, and siftd is not asked. */
export function touching(spec: FileSpec): Promise<Touched> {
  const key = query(spec);
  if (spec.value === '') return Promise.resolve({ ids: new Set(), by: new Map() });
  let answer = asked.get(key);
  if (!answer) {
    answer = Promise.all([
      getJson<{ conversations?: { id: string; touched?: any }[] }>(`/api/v1/conversations?n=1000000&fields=id,touched&${key}`),
      askUnnamed(),
    ]).then(([body]) => {
      const by = new Map((body.conversations ?? []).map(({ id, touched: t }): [string, Touch] =>
        [String(id), { reads: whole(t?.r), edits: whole(t?.e), writes: whole(t?.w), files: whole(t?.files), path: typeof t?.path === 'string' ? t.path : '' }]));
      const found = { ids: new Set(by.keys()), by };
      here.set(key, found);
      return found;
    });
    answer.catch(() => asked.delete(key));
    asked.set(key, answer);
  }
  return answer;
}

// ---- Said ------------------------------------------------------------------------------------

/** `edited 3×, wrote 1×` and `read 5×`: what changed it, then what did not. */
function deeds(t: Touch): { changed: string; read: string } {
  const times = (n: number, did: string) => (n > 0 ? [`${did} ${group(n)}×`] : []);
  return { changed: [...times(t.edits, 'edited'), ...times(t.writes, 'wrote')].join(', '), read: times(t.reads, 'read').join('') };
}
const didTo = (t: Touch) => { const { changed, read } = deeds(t); return [changed, read].filter((x) => x !== '').join(', '); };

/** A path as a row says it: from its conversation's own folder when it is in there, else whole, a person's home as `~`. */
export function pathSaid(path: string, workspace: string): string {
  const home = workspace.replace(/\/+$/, '');
  return home !== '' && path.toLowerCase().startsWith(`${home.toLowerCase()}/`) ? path.slice(home.length + 1) : path.replace(/^\/(?:home|Users)\/[^/]+\//, '~/');
}

const lines = new WeakMap<Touched, Quote[]>();
/** Why each row is here, for the rows of a list under this filter: `edited 3×, read 5× · lib/corpus.ts`. None before the answer is here. */
export function touchLines(spec: FileSpec, all: readonly Conversation[]): Quote[] {
  const found = here.get(query(spec));
  if (!found) return [];
  let said = lines.get(found);
  if (!said) {
    lines.set(found, said = all.flatMap((c) => {
      const t = found.by.get(c.id);
      if (!t) return [];
      const { changed, read } = deeds(t);
      const where = t.files > 1 ? `${t.files} files` : pathSaid(t.path, c.workspace);
      return [{ id: c.id, before: '', hit: changed || read, after: `${changed !== '' && read !== '' ? `, ${read}` : ''} · ${where}` }];
    }));
  }
  return said;
}

/** Why a filter holds this one back: what is recorded of it, which is not all that it may have done. */
export function whyUntouched(spec: FileSpec, id: string): string {
  if (spec.negate) { const t = here.get(query(spec))?.by.get(id); return t ? didTo(t) : ''; }
  return namesNoFile(id) ? 'files not recorded' : spec.kind === 'wrote' ? 'no change recorded' : 'no touch recorded';
}

// ---- Inside one conversation -----------------------------------------------------------------

/** Where a conversation touched the file, in reading order, and where to open it: at the first change, else the first touch. */
export interface Calls { moments: Moment[]; opens: Moment | null }
const inside = new Map<string, Promise<Calls>>();

export function callsOn(id: string, spec: FileSpec): Promise<Calls> {
  const key = `${id} ${query(spec)}`;
  let answer = inside.get(key);
  if (!answer) {
    answer = getJson<{ files?: { calls?: { event_id?: string; turn?: number; ordinal?: number; op?: string }[] }[] }>(
      `/api/v1/conversations/${encodeURIComponent(id)}/files?${query(spec)}`,
    ).then((body) => {
      const calls = (body.files ?? []).flatMap((f) => f.calls ?? [])
        .map((c) => ({ changed: c.op !== 'r', at: { event: String(c.event_id ?? ''), turn: whole(c.turn), kind: 'call' as const, ordinal: whole(c.ordinal) } }))
        .sort((a, b) => a.at.turn - b.at.turn || a.at.ordinal - b.at.ordinal);
      return { moments: calls.map((c) => c.at), opens: (calls.find((c) => c.changed) ?? calls[0])?.at ?? null };
    });
    answer.catch(() => inside.delete(key));
    inside.set(key, answer);
  }
  return answer;
}

/** The filter a path on the page stands, as the address writes it; '' for one the grammar cannot carry. */
export const fileToken = (path: string): string => (path === '' || /[|*]/.test(path) ? '' : `file:${path.toLowerCase()}`);

// ---- Offered ---------------------------------------------------------------------------------

/** A file name worth offering while one is typed, whether it begins as typed, and who touched it: its filter's own answer, so it can be counted under any sift. */
export interface Named { token: string; name: string; ids: readonly string[]; begins: boolean }
interface Part { kind: FileSpec['kind']; part: string }
/** As many as are asked for: more than are shown, since a standing sift may keep none of some. */
const NAMED = 16;
const PATHLIKE = /^(?![a-z]+:)(?:\S*[^\s/]\/\S*|\S*[\w)\]-]\.[a-z][a-z0-9]{0,7})$/i;

/** The part of a file name a draft holds: after `file:` or `wrote:`, or a bare word that is written like one (`corpus.ts`, `lib/corp`). */
export function partOf(draft: string): Part | null {
  const t = draft.trim().replace(/^-(?=\S)/, '').trim(), m = t.match(/^(file|wrote):(.*)$/i);
  const part = m ? m[2]!.trim() : PATHLIKE.test(t) ? t : null;
  return part === null || part.includes('*') ? null : { kind: m?.[1]!.toLowerCase() === 'wrote' ? 'wrote' : 'file', part: part.toLowerCase() };
}

const offered = new Map<string, Named[]>();
const offering = new Map<string, Promise<void>>();
let landings = 0;
/** Counts the answers that brought names: a sift reads them again when it changes. */
export const namesLanded = (): number => landings;
const nameKey = ({ kind, part }: Part) => `view=${kind === 'wrote' ? 'wrote' : 'files'}&q=${encodeURIComponent(part)}`;

/** Ask for the names a draft could mean, once each; nothing for a draft that means no file. It never rejects: without an answer nothing is offered. */
export function askNames(draft: string): Promise<void> {
  const of = partOf(draft);
  if (!of) return Promise.resolve();
  const key = nameKey(of);
  let answer = offering.get(key);
  if (!answer) {
    answer = getJson<{ results?: { name?: string; ids?: string[] }[] }>(`/api/v1/search?${key}&mode=fts&log=false&n=${NAMED}`).then(
      (body) => {
        landings++;
        offered.set(key, (body.results ?? []).filter((r) => typeof r.name === 'string' && r.name !== '').map(({ name, ids }) => {
          const low = name!.toLowerCase();
          return { name: name!, token: `${of.kind}:${low}`, ids: ids ?? [], begins: low.startsWith(of.part.replace(/^[./]+/, '')) };
        }));
      },
      () => { offering.delete(key); },
    );
    offering.set(key, answer);
  }
  return answer;
}
export const namesNow = (draft: string): readonly Named[] => { const of = partOf(draft); return of ? offered.get(nameKey(of)) ?? [] : []; };

/** Every kept answer is forgotten. */
export function forgetTouched(): void {
  for (const kept of [asked, here, inside, offered, offering]) kept.clear();
  unnamed = null;
  nameless = new Set();
}
