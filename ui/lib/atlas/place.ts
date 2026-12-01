// The margin's own readings of the sheet (atlas.contract: the title block, the gazetteer, the place card), each
// measured from the wire and the corpus the page already holds, never estimated:
//
//   labsOf       the title block's labs row: the labs of the grains the sheet shows (kept and surveyed), so its
//                marks and its `+N` sum to the loud figure
//   inViewRoom   the IN VIEW line's room: as many lines as any place's name and count can take, so it never grows
//   cardsOf      each place's card: what it is (its workspace and harness with the wire's shares, its sub-agent
//                share, the opening half or more of it begins with, its first and last day, its cost) and its three
//                exemplars as rows that open, each counted to where it ends so the view drops whole rows to fit
//
// Pure apart from what it reads of the loaded atlas, the corpus and the sift.
import { isPreamble } from '../opening';
import type { Result } from '../../app.contract.d.ts';
import type { Conversation } from '../corpus';
import { HELD, type Targets } from '../field/store';
import { dollars, group } from '../format';
import { sharesOf } from '../sift';
import { harnessName } from '../table';
import { MONO_EM, monoWidth, sansWidth, stampWidth } from '../type';
import { pointsOf, type AtlasData } from './data';

type AtlasView = Result<'atlasView'>;
type Share = AtlasView['labs'][number];
type AtlasPlace = AtlasView['places'][number];
type AtlasCard = AtlasView['cards'][number];

// ---- The corpus by id --------------------------------------------------------------------------------------

const byIds = new WeakMap<readonly Conversation[], Map<string, Conversation>>();
/** The corpus by conversation id, once a corpus. */
export function byIdOf(corpus: readonly Conversation[]): Map<string, Conversation> {
  let m = byIds.get(corpus);
  if (!m) { m = new Map(corpus.map((c) => [c.id, c])); byIds.set(corpus, m); }
  return m;
}

// ---- The labs row ------------------------------------------------------------------------------------------

/** The conversations the sheet shows: kept by the sift and surveyed (every surveyed one before the sift answers). */
export function shownRows(a: AtlasData, t: Targets | undefined, corpus: readonly Conversation[]): Conversation[] {
  const rows: Conversation[] = [];
  if (!t) {
    for (const c of corpus) if (a.index.has(c.id)) rows.push(c);
    return rows;
  }
  const at = pointsOf(a, t.ids), ids = byIdOf(corpus);
  for (let i = 0; i < t.n; i++) {
    if (at[i]! < 0 || t.f[i]! & HELD) continue;
    const c = corpus[i]?.id === t.ids[i] ? corpus[i] : ids.get(t.ids[i]!);
    if (c) rows.push(c);
  }
  return rows;
}

let labsKept: { seq: number; t: Targets | undefined; corpus: readonly Conversation[] | null; labs: Share[] } = { seq: -1, t: undefined, corpus: null, labs: [] };
/**
 * The title block's labs row: the labs of the grains the sheet shows, the largest five by their marks and the rest
 * as one `+N` (a share with no token), so the row sums to the loud figure. [] until the corpus is known.
 */
export function labsOf(a: AtlasData, t: Targets | undefined, corpus: readonly Conversation[] | null): Share[] {
  if (a.status !== 'ready' || !corpus) return [];
  if (labsKept.seq === a.seq && labsKept.t === t && labsKept.corpus === corpus) return labsKept.labs;
  const labs = sharesOf(shownRows(a, t, corpus), 'by', new Set());
  labsKept = { seq: a.seq, t, corpus, labs };
  return labs;
}
// ---- The IN VIEW line ----------------------------------------------------------------------------------------
// The title block always keeps the line's room, and as many lines as the longest place's name and count can take
// beside its stamp, so the margin never moves as the view does (atlas.contract `atlas-in-view`).

/** The IN VIEW line: its name and count in Fact at 11.5 on a 14 px line, beside the `IN VIEW:` stamp and a 6 px gap,
 *  in the title block's 281 px (304, less its 1.5 px rules and 10 px sides). */
export const IN_VIEW = { px: 11.5, line: 14, room: 281 - stampWidth('in view:') - 6 };

/** How many lines `s` takes in Martian Mono at `px` in `width`: broken at spaces, and anywhere in a word too long
 *  for a line (`overflow-wrap: anywhere`). A hyphen the browser also breaks at only ever saves a line. */
export function monoLines(s: string, px: number, width: number): number {
  const per = Math.max(1, Math.floor(width / (MONO_EM * px)));
  let lines = 1, col = 0;
  for (const word of s.split(' ')) {
    let w = [...word].length;
    if (w === 0) continue;
    if ((col === 0 ? w : col + 1 + w) <= per) { col = col === 0 ? w : col + 1 + w; continue; }
    if (col > 0) lines++;
    while (w > per) { lines++; w -= per; }
    col = w;
  }
  return lines;
}

let roomKept: { seq: number; h: number } = { seq: -1, h: IN_VIEW.line };
/** The IN VIEW line's room in px: the most lines any place's `name size` takes, once a survey. */
export function inViewRoom(a: AtlasData): number {
  if (roomKept.seq === a.seq) return roomKept.h;
  let lines = 1;
  for (const c of a.clusters) lines = Math.max(lines, monoLines(`${c.name} ${group(c.size)}`, IN_VIEW.px, IN_VIEW.room));
  roomKept = { seq: a.seq, h: lines * IN_VIEW.line };
  return roomKept.h;
}

// ---- The place card ------------------------------------------------------------------------------------------
// While a place has attention its card lies over the legend and the datum note, in exactly their box
// (atlas.contract `atlas-card`). It says only what is measured, from the wire (the workspace and harness with their
// shares, the exemplars) and the corpus (each conversation's parent, opening, start and cost). The card is counted,
// not measured, as the loupe's is: CARD is the contract's sizes, and each exemplar row carries where it ends, so the
// view drops whole rows from the bottom to fit the box it is given, and shrinks nothing.

export const CARD = {
  /** The margin's width; the card's rule (1.5 px `line.strong`) and its top part's padding. */
  width: 304, border: 1.5, padTop: 7, padBottom: 7, padX: 10,
  /** Every line above the exemplars (stamps on it, Fact 11 and 11.5), the gap between them, a hairline. */
  line: 14, gap: 3, rule: 1,
  /** The facts: the stamped label's column (`SUB-AGENTS`, ten letters at 7 px), the share's (`100%`), their gaps. */
  label: 72, share: 32, colGap: 6, fact: 11,
  /** The name: Fact at 11.5 after the workspace's stamp, beside the square's 21 px and an 8 px gap. */
  name: 11.5, square: 21,
  /** An exemplar row (the gazetteer's GazRow): a 1 px rule above, 4 px, a 16 px line of Schibsted at 12.5, 4 px;
   *  3 px of rule and 7 px before the title, 8 px after the cost's 52 px column and an 8 px gap before it. */
  rowRule: 1, rowPad: 4, rowLine: 16, title: 12.5, rowLeft: 10, rowRight: 8, cost: 52, rowGap: 8,
};
const INNER = CARD.width - 2 * CARD.border - 2 * CARD.padX;
/** A fact's value beside its label and share; DAYS, with no share, runs to the edge. */
const VALUE = INNER - CARD.label - 2 * CARD.colGap - CARD.share;
const NAME = INNER - CARD.square - 8;
const TITLE = CARD.width - 2 * CARD.border - CARD.rowLeft - CARD.rowRight - CARD.rowGap - CARD.cost;

/**
 * Harness preambles: an opening that begins so is the harness's, not a title (ruling G6 puts this list in
 * lib/opening.ts for the whole app; until it lands there the card keeps it here).
 */
// The harness preambles are one list, in lib/opening.ts (the sheet's titles reject them too).
export { isPreamble };

/** The first words of `s`, whole, that fit `fits` ('' when not even the first does): never an ellipsis. */
export function firstWords(s: string, fits: (t: string) => boolean): string {
  let out = '';
  for (const w of s.split(' ')) {
    if (w === '') continue;
    const next = out === '' ? w : `${out} ${w}`;
    if (!fits(next)) break;
    out = next;
  }
  return out;
}

/** An opening's first words, whole, at most 28 characters: the key OPENS counts by. */
export const openingKey = (s: string): string => firstWords(s, (t) => t.length <= 28);

/** A share as a whole percent that never says all or none when it is not: 0.996 is 99%, 0.004 is <1%. */
export function pctOf(n: number, of: number): string {
  if (!(of > 0)) return '';
  if (n >= of) return '100%';
  if (n <= 0) return '0%';
  const r = Math.round((n / of) * 100);
  return r >= 100 ? '99%' : r <= 0 ? '<1%' : `${r}%`;
}
const sharePct = (s: number): string => pctOf(Math.round(s * 1000), 1000);

interface Facts {
  n: number;
  agents: number;
  opens: string;
  opensN: number;
  first: number;
  last: number;
  cost: number;
  priced: number;
  /** Its conversations by workspace (path: its leaf and how many) and by harness. */
  ws: Map<string, { name: string; n: number }>;
  hs: Map<string, number>;
}

/** Below this share the leading workspace or harness is not the place's: the card names the two leading, with theirs. */
export const LEADS = 0.4;

let factsKept: { seq: number; corpus: readonly Conversation[] | null; facts: Map<number, Facts> } = { seq: -1, corpus: null, facts: new Map() };
/** Each place's measured facts from the corpus, once a survey and a corpus. */
export function factsOf(a: AtlasData, corpus: readonly Conversation[]): Map<number, Facts> {
  if (factsKept.seq === a.seq && factsKept.corpus === corpus) return factsKept.facts;
  const facts = new Map<number, Facts>(), opens = new Map<number, Map<string, number>>();
  for (const c of corpus) {
    const p = a.index.get(c.id);
    if (p === undefined) continue;
    const k = a.cluster[p]!;
    if (k < 0) continue;
    let f = facts.get(k);
    if (!f) { f = { n: 0, agents: 0, opens: '', opensN: 0, first: 0, last: 0, cost: 0, priced: 0, ws: new Map(), hs: new Map() }; facts.set(k, f); opens.set(k, new Map()); }
    f.n++;
    const w = f.ws.get(c.workspace);
    if (w) w.n++; else f.ws.set(c.workspace, { name: c.name, n: 1 });
    f.hs.set(c.harness, (f.hs.get(c.harness) ?? 0) + 1);
    if (c.parent !== '') f.agents++;
    if (c.at > 0) { f.first = f.first === 0 ? c.at : Math.min(f.first, c.at); f.last = Math.max(f.last, c.at); }
    if (c.cost !== null && Number.isFinite(c.cost)) { f.cost += c.cost; f.priced++; }
    const key = openingKey(c.opening);
    if (key !== '') { const m = opens.get(k)!; m.set(key, (m.get(key) ?? 0) + 1); }
  }
  for (const [k, f] of facts) {
    // The opening most of it begins with, when half or more does (ties to the first counted).
    for (const [key, n] of opens.get(k)!) if (n > f.opensN) { f.opens = key; f.opensN = n; }
    if (f.opensN * 2 < f.n) { f.opens = ''; f.opensN = 0; }
  }
  factsKept = { seq: a.seq, corpus, facts };
  return facts;
}

/** An exemplar's title: its opening (a sub-agent's, the task its parent gave it), or its workspace when that is a
 *  harness's preamble or nothing; its first words, whole, that fit the row's one line. */
export function exemplarTitle(c: Conversation): string {
  const said = c.kin === 'subagent' && c.agentNote !== '' ? c.agentNote : c.opening;
  const text = said === '' || isPreamble(said) ? c.name : said;
  const fits = (t: string) => sansWidth(t, CARD.title) <= TITLE - 4;
  return firstWords(text, fits) || firstWords(c.name, fits) || c.name;
}

/** An exemplar's cost: unpriced `–`; above nothing but under a cent `<$0.01`, never `$0.00` (R5-4); else in dollars. */
export function exemplarCost(cost: number | null): string {
  if (cost === null) return '–';
  return cost > 0 && cost < 0.01 ? '<$0.01' : dollars(cost);
}

/** How many 14 px lines a place's name takes beside its square: the workspace's stamp, then `/ term` in Fact at
 *  11.5, which wraps beneath it when the two do not share a line. */
export function nameLines(head: string, term: string): number {
  const rest = head !== '' ? `/ ${term}` : term;
  if (head === '') return monoLines(rest, CARD.name, NAME);
  if (stampWidth(head) + 4 + monoWidth(rest, CARD.name) <= NAME) return 1;
  const per = Math.max(1, Math.floor(NAME / stampWidth('m')));
  return Math.ceil([...head].length / per) + monoLines(rest, CARD.name, NAME);
}

/**
 * Every place's card, in the order of `places` (whose kept and kept cost follow the sift). `sifted`: a sift or a
 * draft stands, so the cost reads kept of all (`$412 of $13,189`).
 */
export function cardsOf(a: AtlasData, corpus: readonly Conversation[] | null, places: readonly AtlasPlace[], sifted: boolean): AtlasCard[] {
  if (a.status !== 'ready' || !corpus) return [];
  const facts = factsOf(a, corpus), ids = byIdOf(corpus);
  const clusters = new Map(a.clusters.map((c) => [c.id, c]));
  return places.map((p): AtlasCard => {
    const c = clusters.get(p.id)!, f = facts.get(p.id);
    const all = f && f.priced > 0 ? dollars(f.cost) : '–';
    const kept = p.spent >= 0 ? dollars(p.spent) : '–';
    // When the leading workspace or harness holds under LEADS of the place, it is not the place's: the two leading,
    // each with its share of the place's conversations (`agent-auth 17% · meta-discussion 17%`).
    const two = (rows: { name: string; n: number }[]): string => rows.sort((x, y) => y.n - x.n || (x.name < y.name ? -1 : 1)).slice(0, 2).map((r) => `${r.name} ${pctOf(r.n, f!.n)}`).join(' · '); // a share never wraps from its leaf
    const wsTwo = !!c.workspace && c.workspace.share < LEADS && !!f && f.ws.size >= 2;
    const hsTwo = !!c.harness && c.harness.share < LEADS && !!f && f.hs.size >= 2;
    const workspace = wsTwo ? two([...f!.ws.values()].map((r) => ({ ...r }))) : c.workspace?.name ?? '';
    const harness = hsTwo ? two([...f!.hs].map(([h, n]) => ({ name: harnessName(h), n }))) : c.harness ? harnessName(c.harness.name) : '';
    const opens = f && f.opens !== '' ? `"${f.opens}"` : '';
    // The cost says how many of the place are unpriced (its sum leaves them out): on the figures' line when it fits
    // there whole, else on a line of its own beneath.
    const unpriced = f && f.n > f.priced ? `${group(f.n - f.priced)} unpriced` : '';
    const keptText = `${group(p.kept)} of ${group(p.size)}`, costText = sifted && all !== '–' ? `${kept} of ${all}` : all;
    const inline = unpriced !== '' && monoWidth(keptText, CARD.name) + 20 + monoWidth(`${costText} · ${unpriced}`, CARD.name) <= INNER;
    const card = {
      id: p.id, head: p.head, term: p.term, square: p.square,
      kept: keptText,
      cost: inline ? `${costText} · ${unpriced}` : costText,
      unpriced: inline ? '' : unpriced,
      workspace, workspaceShare: c.workspace && !wsTwo ? sharePct(c.workspace.share) : '',
      harness, harnessShare: c.harness && !hsTwo ? sharePct(c.harness.share) : '',
      agents: f && f.agents > 0 ? pctOf(f.agents, f.n) : '',
      opens, opensShare: f && opens !== '' ? pctOf(f.opensN, f.n) : '',
      first: f?.first ?? 0, last: f?.last ?? 0,
    };
    // Where the card's top part ends: its rule and padding, the name, the figures, a hairline, each fact.
    const lines = [nameLines(p.head, p.term), 1, ...(card.unpriced !== '' ? [1] : []), 0];
    if (workspace !== '') lines.push(monoLines(workspace, CARD.fact, VALUE));
    if (harness !== '') lines.push(monoLines(harness, CARD.fact, VALUE));
    if (card.agents !== '') lines.push(1);
    if (opens !== '') lines.push(monoLines(opens, CARD.fact, VALUE));
    if (card.first > 0) lines.push(1);
    const top = CARD.border + CARD.padTop + lines.reduce((h, n) => h + (n === 0 ? CARD.rule : n * CARD.line), 0) + (lines.length - 1) * CARD.gap + CARD.padBottom;
    const row = CARD.rowRule + 2 * CARD.rowPad + CARD.rowLine;
    // Never two rows that read the same (R5-4): where an exemplar's title repeats one above, the next with a title of
    // its own takes the row; fewer distinct, fewer rows.
    const said = new Set<string>();
    const distinct = c.exemplars.flatMap((id) => (ids.has(id) ? [ids.get(id)!] : [])).flatMap((e) => {
      const title = exemplarTitle(e);
      if (said.has(title)) return [];
      said.add(title);
      return [{ e, title }];
    });
    const exemplars = distinct.slice(0, 3).map(({ e, title }, i) => ({
      id: e.id, title, cost: exemplarCost(e.cost), bottom: top + (i + 1) * row + CARD.border,
    }));
    return { ...card, under: '', exemplars };
  });
}

/**
 * The attended place's card says how many of its grains in view the names cover (their rings are left out whole:
 * A11), `5 under names`, on a line of its own beneath its figures; its exemplars end that much lower.
 */
export function underNames(cards: AtlasCard[], attend: number, under: number): AtlasCard[] {
  if (attend < 0 || under <= 0) return cards;
  const by = CARD.line + CARD.gap;
  return cards.map((c) => (c.id !== attend ? c : { ...c, under: `${group(under)} under names`, exemplars: c.exemplars.map((e) => ({ ...e, bottom: e.bottom + by })) }));
}
