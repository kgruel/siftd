import { getJson, tokensOf } from './corpus';
import { parseFilter, type FilterSpec } from './filter';
import { cleanOpening } from './opening';
import { callsOn, forgetTouched, ofFile } from './touched';

/**
 * Everything the UI asks siftd to find by words or by meaning (by a file: `touched.ts`): which conversations hold some words (`matching`), which are near a
 * meaning (`nearTo`), why a row is there (`passagesOf`), and where in one conversation the words are
 * (`soughtIn`). Every one of them sends the same query (`ftsQuery`), so a kept row has its passage and its
 * passage is one of the matches the reader steps through.
 */

/** Endings the index's stemmer (Porter's) takes off or changes, so a word that has one is a finished word. */
const STEMMED = /(?:[^s]s|ness|e|y|ed|ing|al|ance|ence|er|ic|able|ible|ant|ment|ent|ion|ism|iti|ous|ive|ful|ll)$/i;
const TERMS = /"[^"]+"|\S+/g;

/**
 * A word filter's text as siftd's query: every term must be there. A finished word is matched in any of its forms
 * (`lease` finds `leases`, `leased`), an unfinished one as a prefix (`migr`), `sqlite*` as a prefix because it
 * says so, a quoted phrase as it is. The index keeps stems, and a prefix is a prefix of the stem: `lease` asked
 * for as a prefix is `leas…`, and 1,627 of its 1,683 conversations said `least`.
 */
export function ftsQuery(text: string): string {
  return (text.match(TERMS) ?? [])
    .map((t) => ({ word: t.replace(/["*]/g, '').trim(), phrase: t.startsWith('"'), any: t.endsWith('*') }))
    .filter((t) => t.word !== '')
    .map((t) => (t.any || (!t.phrase && t.word.length > 2 && !STEMMED.test(t.word)) ? `"${t.word}"*` : `"${t.word}"`))
    .join(' ');
}

/** A draft's words as far as they can be asked for: one or two letters at its end are a word not yet begun, which half the archive would match. */
export function typedSoFar(draft: string): string {
  const terms = draft.match(TERMS) ?? [], last = terms[terms.length - 1] ?? '';
  return /^[a-z\d]{1,2}$/i.test(last) ? terms.slice(0, -1).join(' ') : draft;
}

/** The last word of a text when it is asked for whole because it looks finished: a guess, which `asFound` puts right. */
function lookedFinished(text: string): string {
  const last = (text.match(TERMS) ?? []).at(-1) ?? '';
  return /["*]/.test(last) || !ftsQuery(last).endsWith('"') ? '' : last.toLowerCase();
}

/** Does a passage say a word that begins so, whatever stands between its parts (`web.fe`, `web fetch`)? */
function saysBeginning(p: Passage, word: string): boolean {
  const begins = new RegExp(`(?<![\\p{L}\\p{N}])${word.replace(/[^\p{L}\p{N}]+/gu, '[^\\p{L}\\p{N}]+')}`, 'u');
  return p.words.some((said) => begins.test(said));
}

const readings = new Map<string, Promise<string>>();

/**
 * A word filter's text as it finds something. `refre` ends as a finished word does and nothing says it, but
 * `refresh` goes on from it, so it was the beginning of one and is asked for as `refre*`. `leases`, where only
 * `least` is, is in nothing: the index would give both for a prefix, so what it marked says which of the two it is.
 */
function asFound(text: string): Promise<string> {
  const word = lookedFinished(text), query = ftsQuery(text);
  if (word === '') return Promise.resolve(text);
  let answer = readings.get(query);
  if (!answer) {
    answer = holding(query).then(async (ids) => {
      const goesOn = ids.size === 0 && [...(await bestOf(`${text}*`)).passages.values()].some((p) => saysBeginning(p, word));
      return goesOn ? `${text}*` : text;
    });
    answer.catch(() => readings.delete(query));
    readings.set(query, answer);
  }
  return answer;
}

/** The conversations that hold a word filter's words. */
export const matching = async (text: string): Promise<Set<string>> => holding(ftsQuery(await asFound(text)));

const matches = new Map<string, Promise<Set<string>>>();

function holding(query: string): Promise<Set<string>> {
  let ids = matches.get(query);
  if (!ids) {
    ids = getJson<{ conversations: { id: string }[] }>(
      `/api/v1/conversations?n=1000000&fields=id&search=${encodeURIComponent(query)}`,
    ).then((body) => new Set(body.conversations.map((c) => String(c.id))));
    ids.catch(() => matches.delete(query));
    matches.set(query, ids);
  }
  return ids;
}

/** A line round a match. */
export interface Quote { id: string; before: string; hit: string; after: string }
/** Why a conversation is kept: a line around its best match, the event it is in, that event's turn (-1 when the server did not say) and the words marked in it. */
export interface Passage extends Quote { event: string; turn: number; words: string[] }

export interface Near {
  /** Conversation ids, best first. */
  ids: string[];
  rank: Map<string, number>;
  scores: Map<string, number>;
  passages: Map<string, Passage>;
  /** The server fell back to word search: no embeddings index behind it. */
  words: boolean;
}

/** Words that say nothing by themselves of what a meaning is about. siftd marks every word of the question that is in the passage. */
const SMALL = new Set(('a an and any are as at be been but by can could did do does for from had has have he her his how i if in into is it its me my no not of on one or our she should so some than '
  + 'that the their them then there these they this those to too up us was we were what when where which who why will with would you your').split(' '));
/** A meaning's passage with only the words marked that carry it. */
const unmarkSmall = (excerpt: string): string => excerpt.replace(/>>>(.*?)<<</gs, (mark, words: string) => (words.toLowerCase().split(/[^\p{L}\p{N}]+/u).every((w) => w === '' || SMALL.has(w)) ? words : mark));

interface Hit { conversation_id?: string; max_score?: number; score?: number; best_excerpt?: string; event_id?: string | null; turn?: number | null }

function toPassage(r: Hit): Passage {
  const turn = r.turn, excerpt = String(r.best_excerpt ?? '');
  return {
    ...toQuote(String(r.conversation_id ?? ''), excerpt),
    words: [...new Set([...excerpt.matchAll(/>>>(.*?)<<</gs)].map((m) => m[1]!.toLowerCase()))],
    event: typeof r.event_id === 'string' ? r.event_id : '',
    turn: typeof turn === 'number' && Number.isInteger(turn) && turn >= 0 ? turn : -1,
  };
}

function ranked(body: { mode?: string; results?: Hit[] }): Near {
  const near: Near = { ids: [], rank: new Map(), scores: new Map(), passages: new Map(), words: body?.mode === 'fts' };
  for (const r of body?.results ?? []) {
    const id = String(r?.conversation_id ?? '');
    if (id === '' || near.rank.has(id)) continue;
    near.rank.set(id, near.ids.length);
    near.ids.push(id);
    near.scores.set(id, Number(r.max_score ?? r.score ?? 0));
    near.passages.set(id, toPassage(r));
  }
  return near;
}

const nearby = new Map<string, Promise<Near>>();

/** A `~` filter's answer. Asked once, on Return: the server keeps a log of what its owner searched for. */
export function nearTo(text: string): Promise<Near> {
  const key = text.trim();
  let answer = nearby.get(key);
  if (!answer) {
    answer = /[\p{L}\p{N}]/u.test(key)
      ? getJson<{ mode?: string; results?: Hit[] }>(`/api/v1/search?q=${encodeURIComponent(key)}&mode=auto&view=conversations&n=200`)
        .then((body) => ranked({ ...body, results: body?.results?.map((r) => ({ ...r, best_excerpt: unmarkSmall(String(r?.best_excerpt ?? '')) })) }))
      : Promise.resolve(ranked({}));
    answer.catch(() => nearby.delete(key));
    nearby.set(key, answer);
  }
  return answer;
}

const best = new Map<string, Promise<Near>>();

/** A word filter's best matches, best first, for a list in `BEST` order: the first 200, the rest keep their dates. */
export async function bestOf(text: string): Promise<Near> {
  const query = ftsQuery(await asFound(text));
  let answer = best.get(query);
  if (!answer) {
    answer = getJson<{ mode?: string; results?: Hit[] }>(`/api/v1/search?q=${encodeURIComponent(query)}&mode=fts&view=conversations&n=200&log=false`).then(ranked);
    answer.catch(() => best.delete(query));
    best.set(query, answer);
  }
  return answer;
}

/** Passages are asked for this many rows at a time: what a window shows, and an address that stays short. */
export const PAGE = 40;
const passages = new Map<string, Map<string, Promise<Passage | null>>>();

/**
 * The passages of these rows under a word filter, those siftd has one for, in the rows' order. Each row is asked
 * about once; a page that fails leaves its rows without one, and they are asked about again the next time.
 */
export async function passagesOf(text: string, ids: readonly string[]): Promise<Passage[]> {
  const query = ftsQuery(await asFound(text).catch(() => text));
  if (query === '') return [];
  let known = passages.get(query);
  if (!known) passages.set(query, known = new Map());
  const asked = known, wanted = [...new Set(ids)], missing = wanted.filter((id) => !asked.has(id));
  for (let i = 0; i < missing.length; i += PAGE) {
    const page = missing.slice(i, i + PAGE);
    const answer = getJson<{ results?: Hit[] }>(
      `/api/v1/search?q=${encodeURIComponent(query)}&mode=fts&view=passages&log=false&ids=${page.map(encodeURIComponent).join(',')}`,
    ).then((body) => new Map((body.results ?? []).map((r) => [String(r.conversation_id), toPassage(r)])));
    for (const id of page) asked.set(id, answer.then((found) => found.get(id) ?? null, () => { asked.delete(id); return null; }));
  }
  return (await Promise.all(wanted.map((id) => asked.get(id)))).filter((p): p is Passage => p != null && p.hit !== '');
}

const OPEN = '\u0001', CLOSE = '\u0002';

/**
 * A passage with markdown's punctuation taken off: fences, heading marks, quote
 * marks, list bullets, table rules and pipes, bold, code ticks, and link and
 * image syntax (the label stays; the address too when the hit is in it). The
 * hit's markers (OPEN, CLOSE) come through every rule.
 */
export function plainPassage(text: string): string {
  return text
    .replace(/```[\w+.-]*/g, ' ')
    .replace(/^[ \t]*#{1,6}[ \t]+/gm, '')
    .replace(/^[ \t]*>[ \t]?/gm, '')
    .replace(/^[ \t]*[-*+][ \t]+/gm, '')
    .replace(/^[ \t]*\|?[ \t]*:?-{3,}:?[ \t]*(?:\|[ \t]*:?-{3,}:?[ \t]*)*\|?[ \t]*$/gm, '')
    .replace(/(^|\s)\|(?=\s|$)/gm, '$1')
    .replace(/!?\[([^\]\n]*)\]\(([^)\n]*)\)/g, (_, label: string, url: string) => (url.includes(OPEN) ? `${label} ${url}` : label))
    .replace(/\*\*/g, '')
    .replace(/`+/g, '');
}

const untag = (text: string) => text
  .replace(/<\/?(?:command-name|command-message|command-args|local-command-stdout|local-command-stderr|bash-input|bash-stdout|bash-stderr|system-reminder)>/g, ' ')
  .replace(/\s+/g, ' ');

/** A line's worth of a text, cut between two words where it goes on, and saying so. */
function lineOf(text: string, most: number): string {
  if (text.length <= most) return text;
  const cut = text.slice(0, most), word = cut.lastIndexOf(' ');
  return `${(word > most / 2 ? cut.slice(0, word) : cut).trimEnd()}…`;
}

/** The server marks a hit as >>>word<<<; keep a line's worth either side of the first. */
export function toQuote(id: string, excerpt: string): Quote {
  const marked = excerpt.replaceAll('>>>', OPEN).replaceAll('<<<', CLOSE);
  const flat = plainPassage(marked).replace(/\s+/g, ' ').trim();
  const open = flat.indexOf(OPEN), close = flat.indexOf(CLOSE, open);
  const unmark = (text: string) => text.replaceAll(OPEN, '').replaceAll(CLOSE, '');
  if (open < 0 || close < 0) return { id, before: lineOf(cleanOpening(unmark(flat)), 160), hit: '', after: '' };
  const before = untag(unmark(flat.slice(0, open))), after = untag(unmark(flat.slice(close + 1)));
  return { id, before: before.length > 18 ? `…${before.slice(-18)}` : before, hit: flat.slice(open + 1, close), after: lineOf(after, 140) };
}


/** The words, meanings and files of a sift that a conversation can be opened at, in the stack's order; a draft counts as words or a file, never as a meaning. */
export function soughtBy(stack: string, draft = ''): FilterSpec[] {
  const { tokens, typing } = tokensOf(stack, draft);
  return tokens.map(parseFilter)
    .flatMap((spec, m) => (m !== typing ? [spec] : spec.kind === 'text' ? [{ ...spec, value: typedSoFar(spec.value) }] : ofFile(spec) ? [spec] : []))
    .filter((spec) => !spec.negate && (spec.kind === 'near' || (ofFile(spec) && spec.value !== '') || (spec.kind === 'text' && ftsQuery(spec.value) !== '')));
}

/** One place in a conversation the sift was looking for: `asked`, `said`, `thought`, a `call` (one that holds the words, or touched the file), or a row's `passage` (asked or said, as its event is). */
export interface Moment {
  event: string;
  turn: number;
  kind: 'asked' | 'said' | 'thought' | 'call' | 'passage';
  /** Its place in the conversation: a turn's moments are in this order. */
  ordinal: number;
}
export interface Sought {
  /** In reading order. */
  moments: Moment[];
  /** The words that matched, as they are written there. */
  words: string[];
  /** Which moment the row's passage is: where the conversation opens. -1 when there is none. */
  best: number;
  /** Every match is here, not the row's passage alone. */
  all: boolean;
  /** The passage is the one nearest a meaning, not one that holds the words. */
  near: boolean;
}

const KINDS: Record<string, Moment['kind']> = { prompt: 'asked', response: 'said', thinking: 'thought', tool_call: 'call' };
const inside = new Map<string, Promise<{ moments: Moment[]; words: string[] }>>();

async function momentsIn(id: string, text: string): Promise<{ moments: Moment[]; words: string[] }> {
  const query = ftsQuery(await asFound(text)), key = `${id} ${query}`;
  let answer = inside.get(key);
  if (!answer) {
    answer = getJson<{ results?: { event_id?: string; turn_index?: number; kind?: string; ordinal?: number }[]; words?: string[] }>(
      `/api/v1/search?q=${encodeURIComponent(query)}&mode=fts&view=hits&log=false&ids=${encodeURIComponent(id)}`,
    ).then((body) => ({
      moments: (body.results ?? []).map((r) => ({ event: String(r.event_id ?? ''), turn: Number(r.turn_index ?? 0), kind: KINDS[String(r.kind)] ?? 'said', ordinal: Number(r.ordinal ?? 0) })),
      words: (body.words ?? []).map(String),
    }));
    answer.catch(() => inside.delete(key));
    inside.set(key, answer);
  }
  return answer;
}

const NOWHERE = { moments: [] as Moment[], words: [] as string[] };

/** Where a conversation opens: the passage its row shows, of the last word or meaning standing; for a file, the call that first changed it (else read it). */
interface Shown { at: Moment; words: string[]; near: boolean }
async function shownIn(id: string, specs: readonly FilterSpec[]): Promise<Shown | null> {
  const last = specs[specs.length - 1];
  if (!last) return null;
  if (ofFile(last)) {
    const at = (await callsOn(id, last).catch(() => null))?.opens;
    return at ? { at, words: [], near: false } : null;
  }
  const near = last.kind === 'near';
  const passage = near ? (await nearTo(last.value).catch(() => null))?.passages.get(id) : (await passagesOf(last.value, [id]))[0];
  return passage && passage.turn >= 0 ? { at: { event: passage.event, turn: passage.turn, kind: 'passage', ordinal: -1 }, words: near ? [] : passage.words, near } : null;
}

function opened(shown: Shown | null, moments: readonly Moment[], words: readonly string[], whole: boolean): Sought {
  const isShown = (m: Moment) => shown !== null && m.event === shown.at.event && (shown.at.kind === 'call') === (m.kind === 'call') && m.kind !== 'thought';
  const all = shown && !moments.some(isShown) ? [...moments, shown.at] : [...moments];
  all.sort((a, b) => a.turn - b.turn || a.ordinal - b.ordinal);
  const at = all.findIndex(isShown);
  return {
    moments: all, words: [...new Set([...words, ...(shown?.words ?? [])])],
    best: at >= 0 ? at : all.length > 0 ? 0 : -1, all: whole, near: shown?.near ?? false,
  };
}

/**
 * Where to open a conversation from a sift, before the rest of its matches are known: at the passage its row
 * shows, which is usually known already. A server that cannot say where leaves the first turn, never an error.
 */
export async function passageIn(id: string, stack: string): Promise<Sought> {
  return opened(await shownIn(id, soughtBy(stack)), [], [], false);
}

/** Everywhere a sift's words are in one conversation, tool calls and thinking included, every call on a file it names, and the passage nearest its meaning. */
export async function soughtIn(id: string, stack: string): Promise<Sought> {
  const specs = soughtBy(stack);
  const [shown, ...answers] = await Promise.all([
    shownIn(id, specs),
    ...specs.flatMap((spec) => {
      if (ofFile(spec)) return [callsOn(id, spec).then(({ moments }) => ({ moments, words: [] as string[] }), () => NOWHERE)];
      return spec.kind === 'text' ? [momentsIn(id, spec.value).catch(() => NOWHERE)] : [];
    }),
  ]);
  const merged = new Map(answers.flatMap((a) => a.moments).map((m) => [momentKey(m), m]));
  return opened(shown, [...merged.values()], answers.flatMap((a) => a.words), true);
}

/** A moment's name: its event and what kind of thing it is there (a reply's event holds its thinking too). */
export const momentKey = (m: Moment) => `${m.event} ${m.kind}`;

/** For tests: every kept answer is forgotten. */
export function forgetSearches(): void {
  forgetTouched();
  for (const kept of [readings, matches, nearby, best, passages, inside]) kept.clear();
}
