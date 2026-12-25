import type { Result, Sources } from '../app.contract.d.ts';
import { personSaid } from './people';
import { SET_ASIDE, agentParents, answerStack, conversationNow, corpusNow, pourNews, setAside, siftedNow, oreOf, takeEdition, unsifted, type Conversation } from './corpus';
import { alikeIn, projectSaid, projectsAmong, type Alike } from './columns';
import { folderOf } from './folders';
import { nearTo, passagesOf, soughtBy, type Near } from './search';
import { askNames, namesLanded, namesNoFile, namesNow, ofFile, touchLines, whyUntouched } from './touched';
import { ASIDE_SAID, NAMING, answers, asksAside, asksFor, describe, exactly, dowOf, markOf, parseDays, parseFilter, passes, spanAt, splitDraft, taggedAside, tagSaid, valueSaid, type FilterSpec, splitStack, tokensOf } from './filter';
import { LIST_HEAD, NOTE_LINE, PLATE_LINE, SCREEN, harnessKey, harnessName, hopperOf, layoutTable, sizer, unitWidth } from './table';
import { compact, dollars, group, plural, shortWhen } from './format';
import { toLocal } from './zone';
import { drawLane } from './live';
import { OPEN_BELOW, idsRound, keepPassages, layList, threadsOf, toRow, type Row } from './list';
import { HARNESS_MARKS, VENDOR_MARKS, vendorMark } from './marks';
import { atlasAsks, atlasPlate, atlasWhy } from './atlas/filter';
import { latestAtlas } from './atlas/data';
import { MONO_EM, monoWidth, sansWidth } from './type';

type Sieve = Result<'sift'>;
type Filter = Sieve['filters'][number];
type Share = Sieve['via'][number];
type Hint = Sieve['hints'][number];

/** A tray lists this many of what its filter holds. */
export const TRAY = 60;
/** The pan's make-up names this many, then `other`. */
export const SHARES = 5;
const VIA_INK = ['ink', 'ink.soft', 'ink.mute', 'ink.faint'];
/**
 * A bay's readout: a letter as it is set there (Martian Mono 10 px, capitals, tracked READ_TRACK: one
 * advance a letter, lib/type.ts, 6.9 px), a mark and its gap, the room left of the wire.
 */
export const READ_TRACK = 0.4;
export const READ_CHAR = MONO_EM * 10 + READ_TRACK, READ_MARK = 13, READ_PAD = 8;

/** Money as a readout says it: $0.42, $8.10, $214, $2.4k, $31k, $1.2M. */
export function money(n: number): string {
  if (n < 10) return `$${n.toFixed(2)}`;
  if (n < 1000) return `$${Math.round(n)}`;
  if (n < 1e6) { const k = n / 1000; return `$${k < 10 ? k.toFixed(1) : Math.round(k)}k`; }
  const m = n / 1e6;
  return `$${m < 10 ? m.toFixed(1) : Math.round(m)}M`;
}

/**
 * What a bay's readout says of its catch: what the priced part of it cost
 * and its commonest labs, as many marks as the bay's width holds; a sentence of
 * the same for its nameplate; and, for the key that removes the filter, where the catch would go.
 * An empty bay has no readout; one whose catch is all unpriced reads `–`
 * (unknown cost is never blank).
 */
export function readoutOf(held: readonly Conversation[], unit: number, routes: { pan: number; to: [string, number][] }): { readout: string; readLabs: string[]; heldSaid: string; liftNote: string } {
  const { cost, priced, top } = catchOf(held);
  const parts = [routes.pan > 0 ? `${group(routes.pan)} more in the pan` : '', ...routes.to.map(([k, n]) => `${k} holds back ${group(n)}`)].filter((x) => x !== '');
  const liftNote = parts.length === 0 ? 'Remove it' : `Remove it: ${parts.join(', ')}`;
  if (held.length === 0) return { readout: '', readLabs: [], heldSaid: '', liftNote };
  const figure = priced === 0 ? '–' : money(cost), room = unit - SCREEN - 2 * READ_PAD;
  const marks = Math.max(0, Math.min(top.length, Math.floor((room - figure.length * READ_CHAR - 4) / READ_MARK)));
  const most = `most by ${top.map((k) => vendorMark(k).name).join(', ')}`;
  return {
    readout: figure,
    readLabs: top.slice(0, marks),
    heldSaid: priced === 0 ? `, unpriced, ${most}` : `, ${figure} at API prices, ${most}`,
    liftNote,
  };
}

function catchOf(held: readonly Conversation[]): { cost: number; priced: number; top: string[] } {
  let cost = 0, priced = 0;
  const labs = new Map<string, number>();
  for (const c of held) {
    if (c.cost !== null) { cost += c.cost; priced++; }
    labs.set(c.vendor, (labs.get(c.vendor) ?? 0) + 1);
  }
  return { cost, priced, top: [...labs].sort((a, b) => b[1] - a[1] || (a[0] < b[0] ? -1 : 1)).slice(0, 3).map(([k]) => k) };
}

/** How far a readout runs from its left, in px: its letters, then each lab mark (10 px) after a 4 px gap, as the view lays them. */
export const readoutWidth = (r: { readout: string; readLabs: readonly string[] }) => (r.readout === '' ? 0 : r.readout.length * READ_CHAR + r.readLabs.length * 14);

const perCorpus = new WeakMap<Conversation[], { sizeOf: (n: number) => 0 | 1 | 2; harnesses: Map<string, number>; vendors: Map<string, number>; people: number; parents: Set<string> }>();
function corpusFacts(all: Conversation[]) {
  let facts = perCorpus.get(all);
  if (!facts) {
    const harnesses = new Map<string, number>(), vendors = new Map<string, number>(), people = new Set<string>();
    for (const c of all) {
      if (c.owner !== '') people.add(c.owner);
      harnesses.set(c.harness, (harnesses.get(c.harness) ?? 0) + 1);
      vendors.set(c.vendor, (vendors.get(c.vendor) ?? 0) + 1);
    }
    facts = { sizeOf: sizer(all.map((c) => c.tokens)), harnesses, vendors, people: people.size, parents: agentParents(all) };
    perCorpus.set(all, facts);
  }
  return facts;
}

export const grade = (pass: number, arriving: number) => {
  const share = arriving === 0 ? 1 : pass / arriving;
  return share > 0.5 ? 'coarse' : share > 0.12 ? 'medium' : 'fine';
};

/** What a `~` filter's plate says before and after the server has been asked. */
export const NEAR_DRAFT = 'Return to search';
export const NEAR_WORDS = 'by words: no meaning index here';

/**
 * A filter's nameplate. A service or lab named by its exact key goes by its name:
 * `codex_cli` reads Codex CLI. A `~` draft says it waits for Return; one the
 * server answered by words says so.
 */
export function plateOf(spec: FilterSpec, note: { draft?: boolean; words?: boolean } = {}): { kind: string; value: string } {
  if (spec.kind === 'atlas') return atlasPlate(spec.token, spec.resurveyed, spec.negate, latestAtlas());
  const plate = describe(spec);
  if (spec.kind === 'near') {
    if (note.draft) return { kind: plate.kind, value: NEAR_DRAFT };
    if (note.words) return { kind: plate.kind, value: `${spec.value} (${NEAR_WORDS})` };
  }
  if (ofFile(spec)) return { kind: plate.kind, value: fileSaid(spec.value) };
  if (spec.kind === 'via' && Object.hasOwn(HARNESS_MARKS, spec.value)) return { kind: plate.kind, value: HARNESS_MARKS[spec.value]!.name };
  if (spec.kind === 'by' && Object.hasOwn(VENDOR_MARKS, spec.value)) return { kind: plate.kind, value: VENDOR_MARKS[spec.value]!.name };
  return plate;
}

/** What the widest bay's plate has room for on a line, in letters. */
const PLATE = 11;
/** The same for a bay `unit` px wide: its insets, border and padding are 32 (UNIT_MAX), and the name is Martian Mono 12. */
export const plateRoom = (unit: number): number => Math.floor((unit - 32) / (MONO_EM * 12));
/** After a separator, and before what follows it: where a name may go to a second line. */
const JOINTS = /[^\s\-_./:,=]+[\s\-_./:,=]*|[\s\-_./:,=]+/g;
/**
 * A name as a plate sets it, on a line of `room` letters or on two. It goes to the second at a separator, and is cut
 * only when two will not hold it: at its end, or, with no separator in reach, in the middle, since names that begin
 * alike end apart (`claude-opus-5`, `claude-opus-5-5`).
 */
export function plateLines(value: string, room: number): string[] {
  if (value.length <= room) return [value];
  const cut = (text: string) => (text.length <= room ? text : `${text.slice(0, Math.max(1, room - 1)).trimEnd()}…`);
  const parts = value.match(JOINTS) ?? [];
  let first = '';
  for (const part of parts) { if ((first + part).trimEnd().length > room) break; first += part; }
  if (first !== '') return [first.trimEnd(), cut(value.slice(first.length))];
  let last = '';
  for (const part of parts.slice(1).reverse()) { if ((part + last).length > room - 1) break; last = part + last; }
  return last === '' ? [cut(value)] : [cut(value), `…${last}`];
}
/** A file's name as a plate says it: whole when it fits its two lines, else its last part, which is what tells it apart (`…/corpus.ts`). */
export function fileSaid(value: string): string {
  if (value === '') return '…';
  const last = value.replace(/\/$/, '').split('/').pop()!;
  return last === value || !plateLines(value, PLATE).join('').includes('…') ? value : `…/${last}${value.endsWith('/') ? '/' : ''}`;
}

/** How tall the list's rows stand: dense among more than twelve, taller among five to twelve, slabs among a handful. */
export function level(reading: boolean, kept: number): string {
  if (reading) return 'rail';
  if (kept > 12) return 'rows';
  if (kept >= 5) return 'tall';
  return kept >= 1 ? 'slabs' : 'rows';
}

export function pct(count: number, total: number): string {
  if (total === 0 || count === 0) return '0%';
  const p = (100 * count) / total;
  return p < 1 ? '<1%' : `${Math.round(p)}%`;
}


const DAYS = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'];
const hhmm = (ms: number, zone: string) => {
  const d = new Date(toLocal(zone, ms));
  return `${String(d.getUTCHours()).padStart(2, '0')}:${String(d.getUTCMinutes()).padStart(2, '0')}`;
};
const named = (counts: Record<string, number>, test: (key: string) => boolean, suffix = '') =>
  Object.keys(counts).filter(test).sort((a, b) => counts[b]! - counts[a]!).slice(0, 2).map((k) => `${k} ×${group(counts[k]!)}${suffix}`).join(', ');

export function whyHeld(spec: FilterSpec, c: Conversation, zone: string, scores?: ReadonlyMap<string, number>): string {
  switch (spec.kind) {
    case 'text': return spec.negate ? 'mentions it' : 'no mention';
    // A worktree is shown as its project, so the tray says which one it is.
    case 'ws': return (!spec.exact && (spec.value.includes('/') || folderOf(c).names.length > 0) && c.workspace) || projectSaid(c.name);
    case 'who': return c.owner === '' ? 'nobody recorded' : c.owner;
    case 'via': return harnessName(c.harness);
    case 'by': return vendorMark(c.vendor).name;
    case 'model': return c.model;
    case 'tag': return c.tags.length === 0 ? 'no tag' : c.tags.map(tagSaid).join(', ');
    case 'when': return c.at === 0 ? 'no date' : spanAt('day', c.at, zone).name;
    case 'on': return c.at === 0 ? 'no date' : spec.key.includes('T') ? `${spanAt('day', c.at, zone).name} ${hhmm(c.at, zone)}` : spanAt('day', c.at, zone).name;
    case 'cost': return c.cost === null ? 'unpriced' : dollars(c.cost);
    case 'tokens': return `${compact(c.tokens)} tokens`;
    case 'turns': return plural(c.turns, 'turn');
    case 'is': return spec.value === 'aside' ? (setAside(c) ? 'set aside' : 'not set aside') : c.kin === 'subagent' ? (c.agent === '' ? 'sub-agent' : `sub-agent, ${c.agent}`) : c.parent === '' ? 'no parent' : 'has a parent';
    case 'has': return spec.value === 'project' ? projectSaid(c.name) : spec.value === 'error' ? (c.errors > 0 ? `${group(c.errors)} failed` : 'no failure') : spec.negate ? 'sent out sub-agents' : 'no sub-agents';
    case 'tool': return named(c.tools, (k) => answers(spec, k)) || 'no such tool';
    case 'failed': return spec.value === '*' && !spec.exact ? `${group(c.errors)} failed` : named(c.toolErrors, (k) => answers(spec, k), ' failed') || 'no failure';
    case 'shell': return named(c.toolTags, (k) => k.startsWith('shell:') && ((spec.value === '*' && !spec.exact) || k.slice(6) === spec.value)) || 'no such command';
    case 'branch': return c.branch === '' ? 'no branch' : c.branch;
    case 'agent': return c.agent === '' ? 'no agent type' : c.agent;
    case 'at': return c.at === 0 ? 'no date' : hhmm(c.at, zone);
    case 'dow': return c.at === 0 ? 'no date' : DAYS[dowOf(c.at, zone)]!;
    case 'file': case 'wrote': return whyUntouched(spec, c.id);
    case 'atlas': return atlasWhy(spec.resurveyed, c.id, latestAtlas());
    case 'near': {
      const score = scores?.get(c.id);
      return score === undefined ? 'not near' : `near, ${score.toFixed(2)}`;
    }
  }
}

/** What the pan is made of, by harness or by vendor: the largest SHARES, then `other`. */
export const sharesOf = (kept: readonly Conversation[], facet: 'via' | 'by', stack: ReadonlySet<string>): Share[] => sharesFrom(tallyOf(kept)[facet], kept.length, facet, stack);
function sharesFrom(counts: ReadonlyMap<string, number>, total: number, facet: 'via' | 'by', stack: ReadonlySet<string>): Share[] {
  const ranked = [...counts].sort((a, b) => b[1] - a[1] || (a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : 0));
  const named = ranked.length > SHARES ? ranked.slice(0, SHARES) : ranked;
  const shares: Share[] = named.map(([key, count], i) => {
    const token = exactly(facet, key);
    return {
      token,
      mark: facet === 'via' ? harnessKey(key) : key,
      name: facet === 'via' ? harnessName(key) : vendorMark(key).name,
      count,
      pct: pct(count, total),
      ore: facet === 'via' ? VIA_INK[i % VIA_INK.length]! : oreOf(key),
      on: stack.has(token),
    };
  });
  if (ranked.length > SHARES) {
    const count = ranked.slice(SHARES).reduce((n, [, c]) => n + c, 0);
    shares.push({
      token: '',
      mark: 'unknown',
      name: 'other',
      count,
      pct: pct(count, total),
      ore: facet === 'via' ? VIA_INK[SHARES % VIA_INK.length]! : oreOf('unknown'),
      on: false,
    });
  }
  return shares;
}


/** The strip's lengths, as ShareLine sets them: names in Schibsted Grotesk, counts in Martian Mono (lib/type.ts). */
export const STRIP = {
  name: 12, count: 11,
  label: 20, bar: 168, barMin: 56, gap: 12,
  lineGap: 28, buttonGap: 16, mark: 13, inner: 6,
  slack: 6,
} as const;

export interface StripFit { viaShown: number; viaMore: number; byShown: number; byMore: number; shareBar: number }

/** One share's width on the strip: a button (mark, name, count), or the unpressable `other` and its count. */
export const shareWidth = (s: Share) => {
  const count = monoWidth(group(s.count), STRIP.count);
  return s.token === '' ? sansWidth('other', STRIP.name) + STRIP.inner + count : STRIP.mark + STRIP.inner + sansWidth(s.name, STRIP.name) + STRIP.inner + count;
};
/** The `+N` for the names not shown. */
export const moreWidth = (n: number) => sansWidth(`+${n}`, STRIP.name);

/**
 * How many of each line's shares fit whole on a strip `width` px wide, and the `+N` for the
 * rest (`names` is how many each facet has). The lines take turns, so each keeps its largest;
 * the bars keep their 168 px unless a name of each does not fit beside them: a bar with no name says nothing.
 */
export function fitShares(via: readonly Share[], by: readonly Share[], width: number, names: { via: number; by: number }): StripFit {
  const named = (shares: readonly Share[], k: number) => shares.slice(0, k).filter((s) => s.token !== '').length;
  const more = (shares: readonly Share[], k: number, n: number) => (k >= shares.length ? 0 : Math.max(1, n - named(shares, k)));
  const line = (shares: readonly Share[], k: number, n: number, bar: number) => {
    if (shares.length === 0) return 0;
    let w = STRIP.label + STRIP.gap + bar + STRIP.gap + STRIP.slack;
    for (let i = 0; i < k; i++) w += shareWidth(shares[i]!) + (i > 0 ? STRIP.buttonGap : 0);
    const m = more(shares, k, n);
    return m > 0 ? w + (k > 0 ? STRIP.buttonGap : 0) + moreWidth(m) : w;
  };
  const total = (kv: number, kb: number, bar: number) => line(via, kv, names.via, bar) + STRIP.lineGap + line(by, kb, names.by, bar);
  let bar: number = STRIP.bar;
  const least = total(Math.min(1, via.length), Math.min(1, by.length), bar);
  if (least > width) bar = Math.max(STRIP.barMin, Math.floor(bar - (least - width) / 2));
  let kv = 0, kb = 0, doneV = via.length === 0, doneB = by.length === 0;
  while (!doneV || !doneB) {
    if (!doneV && (doneB || kv <= kb)) {
      if (total(kv + 1, kb, bar) <= width) kv++;
      else doneV = true;
      if (kv >= via.length) doneV = true;
    } else {
      if (total(kv, kb + 1, bar) <= width) kb++;
      else doneB = true;
      if (kb >= by.length) doneB = true;
    }
  }
  return { viaShown: kv, viaMore: more(via, kv, names.via), byShown: kb, byMore: more(by, kb, names.by), shareBar: bar };
}

/** What the kept come to: how many of each harness and lab, and the pan's tally. One reading of them. */
function tallyOf(kept: readonly Conversation[]) {
  const via = new Map<string, number>(), by = new Map<string, number>();
  let tokens = 0, cost = 0, subagents = 0;
  for (const c of kept) {
    via.set(c.harness, (via.get(c.harness) ?? 0) + 1);
    by.set(c.vendor, (by.get(c.vendor) ?? 0) + 1);
    tokens += c.tokens; cost += c.cost ?? 0;
    if (c.kin === 'subagent') subagents++;
  }
  return { via, by, workspaces: projectsAmong(kept), subagents, tokens, cost };
}

interface Reading { parents: ReadonlySet<string>; zone: string }

interface Facet {
  prefix: 'ws' | 'who' | 'via' | 'by' | 'model' | 'tag' | 'is' | 'has' | 'tool' | 'failed' | 'shell' | 'branch' | 'agent' | 'dow';
  valuesOf: (c: Conversation, reading: Reading) => readonly string[];
  nameOf: (value: string) => string;
  markOf: (value: string) => string;
  /** Values it holds too that are offered only to a draft that names one: the folders in a project, each as part of a path. */
  alsoOf?: (c: Conversation) => readonly string[];
  /** The columns that settle its values: conversations alike in all of them (one or two) hold the same. None: it is read of each. */
  reads?: readonly (keyof Alike)[];
}
const keysOf = (counts: Record<string, number>) => Object.keys(counts);
const FACETS: readonly Facet[] = [
  // Two conversations of one folder may be in two projects.
  { prefix: 'ws', reads: ['workspace', 'project'], valuesOf: (c) => (c.name === '' ? [] : [c.name]), alsoOf: (c) => folderOf(c).names.filter((name) => !name.includes('|')).map((name) => `${name.toLowerCase()}/`), nameOf: (v) => v, markOf: () => '' },
  // A folder's place in the columns is one person's.
  { prefix: 'who', reads: ['workspace'], valuesOf: (c) => (c.owner === '' ? [] : [c.owner]), nameOf: personSaid, markOf: () => '' },
  { prefix: 'via', reads: ['harness'], valuesOf: (c) => [c.harness], nameOf: harnessName, markOf: harnessKey },
  { prefix: 'by', reads: ['model'], valuesOf: (c) => [c.vendor], nameOf: (v) => vendorMark(v).name, markOf: (v) => v },
  { prefix: 'model', reads: ['model'], valuesOf: (c) => [c.model], nameOf: (v) => v, markOf: () => '' },
  { prefix: 'tag', valuesOf: (c) => c.tags, nameOf: (v) => v, markOf: () => '' },
  { prefix: 'is', valuesOf: (c) => [...(c.kin === 'subagent' ? ['subagent'] : []), ...(c.parent === '' ? ['root'] : []), ...(taggedAside(c) ? ['aside'] : [])], nameOf: (v) => valueSaid('is', v), markOf: () => '' },
  { prefix: 'has', valuesOf: (c, r) => [...(c.name === '' ? [] : ['project']), ...(c.errors > 0 ? ['error'] : []), ...(r.parents.has(c.id) ? ['agents'] : [])], nameOf: (v) => v, markOf: () => '' },
  { prefix: 'tool', reads: ['tools'], valuesOf: (c) => keysOf(c.tools), nameOf: (v) => v, markOf: () => '' },
  { prefix: 'failed', reads: ['toolErrors'], valuesOf: (c) => keysOf(c.toolErrors), nameOf: (v) => v, markOf: () => '' },
  { prefix: 'shell', reads: ['toolTags'], valuesOf: (c) => keysOf(c.toolTags).filter((k) => k.startsWith('shell:')).map((k) => k.slice(6)), nameOf: (v) => v, markOf: () => '' },
  { prefix: 'branch', reads: ['branch'], valuesOf: (c) => (c.branch === '' ? [] : [c.branch]), nameOf: (v) => v, markOf: () => '' },
  { prefix: 'agent', reads: ['agent', 'links'], valuesOf: (c) => (c.kin === 'subagent' && c.agent !== '' ? [c.agent] : []), nameOf: (v) => v, markOf: () => '' },
  { prefix: 'dow', valuesOf: (c, r) => (c.at === 0 ? [] : [DAYS[dowOf(c.at, r.zone)]!.slice(0, 3).toLowerCase()]), nameOf: (v) => parseDays(v)?.name ?? v, markOf: () => '' },
];
const PREFIXES = new Map<string, Facet['prefix']>([...Object.entries(NAMING), ['is', 'is'], ['has', 'has'], ['dow', 'dow']]);

const HINTS_EACH = 3;
export const HINTS = 8;
const HINTS_COUNTED = 16;
/** How many filters an empty pan offers to lift. */
const WITHOUT = 3;

/** What a draft asks for: turned over or not, the facet its prefix names (none: any), and the text to match. */
export function readDraft(draft: string): { negate: boolean; facet: Facet['prefix'] | null; needle: string } {
  let t = draft.trim();
  const negate = t.length > 1 && t.startsWith('-');
  if (negate) t = t.slice(1).trim();
  const m = t.match(/^([a-z]+):(.*)$/i) ?? t.match(/^(#)(.*)$/);
  const facet = m ? PREFIXES.get(m[1]!.toLowerCase()) : undefined;
  if (m && facet) return { negate, facet, needle: m[2]!.trim().replace(/^=/, '').toLowerCase() };
  return { negate, facet: null, needle: t.toLowerCase() };
}

/** A facet over the whole corpus. Conversations that hold the same values of it are one group. */
interface Grouped {
  /** Per conversation: its group; per group: one of it, and the values it holds (places in `values`). */
  of: Int32Array;
  groups: { one: Conversation; has: readonly number[] }[];
  values: string[];
  /** Per value: what a draft is looked for in, its own words and its name's. */
  low: string[];
  /** The values that nothing but `alsoOf` gives. */
  aside: Set<number>;
}
const grouped = new WeakMap<readonly Conversation[], { zone: string; parents: ReadonlySet<string>; by: Map<Facet, Grouped> }>();

/** One number a conversation, the same for those alike in all of these columns; null when the corpus did not come in columns. */
function likeIn(all: readonly Conversation[], reads: readonly (keyof Alike)[]): Int32Array | null {
  const alike = alikeIn(all);
  return alike === undefined ? null : reads.map((column) => alike[column]).reduce((a, b) => { const span = b.reduce((most, n) => Math.max(most, n), 0) + 1; return a.map((n, i) => n * span + b[i]!); });
}

/**
 * Who holds which values of a facet. No sift changes that, so it is read once a corpus, the first
 * time a draft could mean the facet, and a keystroke counts groups instead of reading 21,000
 * conversations' tools. Most of it is there already: the columns say which conversations are alike. Labels are read afresh: a tag write changes them in place.
 */
function groupsOf(f: Facet, all: readonly Conversation[], reading: Reading): Grouped {
  let kept = grouped.get(all);
  if (!kept || kept.zone !== reading.zone || kept.parents !== reading.parents) grouped.set(all, kept = { ...reading, by: new Map() });
  const known = kept.by.get(f);
  if (known && f.prefix !== 'tag') return known;
  const g: Grouped = { of: new Int32Array(all.length), groups: [], values: [], low: [], aside: new Set() };
  const like = f.reads ? likeIn(all, f.reads) : null;
  const seen = new Map<string | number, number>(), at = new Map<string, number>();
  const placeOf = (v: string) => {
    let k = at.get(v);
    if (k === undefined) { at.set(v, k = g.values.length); g.values.push(v); g.low.push(`${v.toLowerCase()}\n${f.nameOf(v).toLowerCase()}`); }
    return k;
  };
  for (let i = 0; i < all.length; i++) {
    const c = all[i]!, values = like === null ? f.valuesOf(c, reading) : null;
    const key = values === null ? like![i]! : f.alsoOf ? [...values, ...f.alsoOf(c)].join('\u0000') : values.join('\u0000');
    let n = seen.get(key);
    if (n === undefined) {
      seen.set(key, n = g.groups.length);
      const has = (values ?? f.valuesOf(c, reading)).map(placeOf), known = g.values.length, also = f.alsoOf?.(c).map(placeOf) ?? [];
      for (const v of has) g.aside.delete(v);
      for (const v of also) if (v >= known) g.aside.add(v);
      g.groups.push({ one: c, has: [...new Set([...has, ...also])] });
    }
    g.of[i] = n;
  }
  kept.by.set(f, g);
  return g;
}

const NO_PARENTS: ReadonlySet<string> = new Set();

/**
 * Facets worth offering while a draft is typed: what it could mean, and how many
 * each would keep. A prefix (`via:`, `in:`, `tool:`, `#` …) narrows them to its
 * facet, and with nothing after it lists that facet's values. A leading `-` is
 * carried onto each token. A hint names one thing, asks for it by its whole name
 * (`exactly`) and counts what that keeps. A folder inside a project is asked for as part of a path
 * (`in:ui-flow/`), and is counted by that. `parents` are the conversations that spawned
 * sub-agents (`has:agents`); `zone` places the viewer's weekdays; `reaches`
 * says which of `all` the standing filters let through to the draft, and `asides`
 * which would come too were they not set aside: a hint that asks for such counts them.
 */
export function hintsFor(draft: string, all: readonly Conversation[], parents: ReadonlySet<string> = NO_PARENTS, zone = 'UTC', reaches?: (i: number) => boolean, asides?: (i: number) => boolean): Hint[] {
  const { negate, facet, needle } = readDraft(draft);
  if (facet === null && needle === '') return [];
  const each = facet === null ? HINTS_EACH : HINTS;
  const sign = negate ? '-' : '';
  const reading: Reading = { parents, zone };
  // Per conversation: 1, it reaches the draft; 2, it would and is set aside.
  const reach = new Uint8Array(all.length);
  let reaching = 0;
  for (let i = 0; i < all.length; i++) if (!reaches || reaches(i)) { reach[i] = 1; reaching++; } else if (asides?.(i)) reach[i] = 2;

  const offer = (f: Facet): Hint[] => {
    const g = groupsOf(f, all, reading), counts = new Int32Array(g.groups.length), aside = new Int32Array(g.groups.length), seen = new Int32Array(g.values.length);
    for (let i = 0; i < all.length; i++) { if (reach[i] === 1) counts[g.of[i]!]!++; else if (reach[i] === 2) aside[g.of[i]!]!++; }
    const naming = NAMING[f.prefix];
    const tokenOf = (v: number) => sign + (naming === undefined || g.aside.has(v) ? `${f.prefix}:${g.values[v]!}` : exactly(naming, g.values[v]!));
    // A tag of theirs keeps them with whoever else has it, and `is:aside` them alone. No other facet asks for them.
    const asking = f.prefix === 'tag' || f.prefix === 'is' ? g.values.map((_, v) => asksAside(parseFilter(tokenOf(v)))) : [];
    const countOf = (v: number, n: number) => (asking[v] ? aside[n]! + (f.prefix === 'tag' ? counts[n]! : 0) : counts[n]!);
    g.groups.forEach(({ has }, n) => { if (counts[n]! + aside[n]! > 0) for (const v of has) seen[v]! += countOf(v, n); });
    return g.values
      .map((value, v) => ({ value, v, n: seen[v]! }))
      .filter(({ v, n }) => n > 0 && (needle === '' ? !g.aside.has(v) : g.low[v]!.includes(needle)))
      .sort((a, b) => b.n - a.n || (a.value < b.value ? -1 : a.value > b.value ? 1 : 0))
      .slice(0, HINTS_COUNTED)
      .map(({ value, v, n }) => {
        const token = tokenOf(v), spec = parseFilter(token);
        // A path may hold a folder of that name higher up: the filter says how many do.
        if (g.aside.has(v)) n = g.groups.reduce((sum, { one }, i) => sum + (passes({ ...spec, negate: false }, one, 0, zone, null) ? counts[i]! : 0), 0);
        return { value, token, spec, asks: asking[v] === true, n, count: negate ? reaching - n : n };
      })
      .sort((a, b) => b.n - a.n || (a.value < b.value ? -1 : a.value > b.value ? 1 : 0))
      .filter((h) => h.count > 0 && (h.asks || h.count < reaching))
      .slice(0, each)
      .map(({ value, token, spec, count }) => ({ token, kind: describe(spec).kind, value: f.nameOf(value), mark: f.markOf(value), count }));
  };
  return FACETS.filter((f) => facet === null || f.prefix === facet).flatMap(offer).slice(0, HINTS);
}

/** Files worth offering while a draft names one, each counted by whom of those that reach the draft it would keep: the conversations siftd names for it. */
export function fileHints(draft: string, all: readonly Conversation[], reaches: (i: number) => boolean): Hint[] {
  const named = namesNow(draft);
  if (named.length === 0) return [];
  const reach = new Set<string>();
  all.forEach((c, i) => { if (reaches(i)) reach.add(c.id); });
  const { negate } = readDraft(draft), bare = !/^-?\s*(?:file|wrote):/i.test(draft.trim());
  return named
    .map(({ token, name, begins, ids }) => ({ token: `${negate ? '-' : ''}${token}`, name, begins, matched: ids.reduce((n, id) => n + (reach.has(id) ? 1 : 0), 0) }))
    .filter(({ matched }) => matched > 0 && matched < reach.size)
    .sort((a, b) => Number(b.begins) - Number(a.begins) || b.matched - a.matched)
    .slice(0, bare ? HINTS_EACH : HINTS)
    .map(({ token, name, matched }) => ({ token, kind: describe(parseFilter(token)).kind, value: name, mark: '', count: negate ? reach.size - matched : matched }));
}

/** Whether siftd has anything new (`pourNews`, lib/corpus.ts). */
export const pour: Sources['pour'] = () => pourNews();

/**
 * The server's part of a stack, and the file names a draft could mean: asked here, read by `sift` when the number
 * changes. A newer corpus is taken first, whichever of the two is asked for it before the other: what was found in the
 * last one is not an answer in it.
 */
export const answered: Sources['answered'] = async ([stack, draft, order, edition]) => {
  takeEdition(edition);
  const { tokens, typing } = tokensOf(stack, draft);
  const [landed] = await Promise.all([answerStack(stack, draft, order), askNames(tokens[typing] ?? '')]);
  return { landed: landed + namesLanded() };
};

/** What Return would stand of a draft (`splitDraft`). It is asked at every letter, so that Return never waits for the sift. */
export const typed: Sources['typed'] = ([draft]) => ({ tokens: splitDraft(draft) });

/** A sift as the field is told of it: the filter the hand is on is the draft, in the slot, and all before it have bays of their own. */
function laidAs({ stack, draft }: { stack: string; draft: string }): { stack: string; draft: string; committed: number } {
  const { tokens, committed, typing } = tokensOf(stack, draft), bays = typing < 0 ? committed : typing;
  return { stack: tokens.slice(0, bays).join('|'), draft: tokens[bays] ?? '', committed: bays };
}

/**
 * The view's whole answer, given at once, always. Before the first it is the frame: every part at its size
 * (`counted`, the last total this browser saw, sizes the hopper) and nothing in it. While a filter waits for the server
 * it is the last whole answer with that filter standing in it (`siftedNow`), and `answered` brings the next.
 * `edition` is the newest corpus the view takes.
 */
export const sift: Sources['sift'] = ([stack, draft, tray, arrange, openId, began, width, height, zone, folds, order, edition, , counted, epoch]): Sieve => {
  takeEdition(edition);
  const answer = siftedNow(stack, draft, order, epoch, zone), corpus = corpusNow();
  const s = answer ?? unsifted(stack, draft);
  const { all, tokens, typing, specs, band, held, failed, asking, near, kept } = s, waits = asking.includes(true);
  const total = corpus?.length ?? counted;
  const committed = s.committed;
  const drafting = typing >= 0;
  const facts = corpusFacts(all);
  const reading = openId !== '';

  const heldBy: Conversation[][] = specs.map(() => []);
  const routes = specs.map(() => ({ pan: 0, to: new Map<number, number>() }));
  for (let i = 0; i < all.length; i++) {
    const b = band[i]!;
    if (b === SET_ASIDE || b >= specs.length) continue;
    heldBy[b]!.push(all[i]!);
    const to = s.next[i]!;
    if (to >= specs.length) routes[b]!.pan++; else routes[b]!.to.set(to, (routes[b]!.to.get(to) ?? 0) + 1);
  }
  const unit = unitWidth(width, Math.max(0, specs.length - 1), hopperOf(total));
  const reads = specs.map((_, m) => readoutOf(heldBy[m]!, unit, {
    pan: routes[m]!.pan,
    to: [...routes[m]!.to].sort((a, b) => a[0] - b[0]).map(([k, n]) => [k === typing ? 'the draft' : tokens[k]!, n]),
  }));

  const trayOut = tray.trim() !== '' && tokens.indexOf(tray.trim()) >= 0 && !reading;
  const plates = specs.map((spec, m) => plateOf(spec, { draft: m === typing, words: near[m]?.words }));
  // One that went by words says so under its plate, which has the meaning alone.
  const byWords = (m: number) => near[m]?.words === true;
  const plated = plates.map((plate, m) => {
    const value = byWords(m) ? (specs[m] as { value: string }).value : plate.value;
    const lines = plateLines(value, plateRoom(unit));
    // Where a path is cut, its last name is what is wanted of it.
    return ofFile(specs[m]) && lines.join('').includes('…') ? plateLines(value.slice(value.lastIndexOf('/', value.length - 2) + 1), plateRoom(unit)) : lines;
  });
  const stateOf = specs.map((spec, m) => (failed[m] ? 'error' : asking[m] ? 'wait' : spec.kind === 'text' && spec.odd ? 'odd' : spec.kind === 'near' && splitDraft(spec.value).length > 1 ? 'within' : s.unasked[m] ? 'unasked' : byWords(m) ? 'words' : ofFile(spec) && spec.value !== '' && s.found[m]!.size === 0 ? 'nofile' : 'ok'));
  const table = layoutTable({
    width, height, drafting, items: all, total, band, openId, arrange, zone, epoch, sizeOf: facts.sizeOf,
    specs, ...laidAs({ stack, draft }), whole: laidAs(s.whole), tray: trayOut, route: s.next,
    readW: reads.slice(0, committed).map(readoutWidth), 
    drops: plated.map((lines, m) => (lines.length - 1) * PLATE_LINE + (stateOf[m] === 'odd' || stateOf[m] === 'within' ? NOTE_LINE : 0)),
  });

  let arriving = all.length;
  const filters: Filter[] = specs.map((spec, m) => {
    const pass = arriving - held[m]!;
    const plate = plates[m]!;
    const read = reads[m]!;
    const filter: Filter = {
      key: tokens[m]!,
      n: m + 1,
      kind: plate.kind,
      value: plate.value,
      plate: plated[m]!.join('\n'),
      mark: markOf(spec, facts.harnesses, facts.vendors),
      asks: spec.kind === 'atlas' ? atlasAsks(spec.token, spec.resurveyed, latestAtlas()) : asksFor(spec, plate.value, tokens[m]!),
      held: held[m]!,
      pass,
      grade: grade(pass, arriving),
      slot: m === typing,
      drafted: m >= committed,
      state: stateOf[m]!,
      x: table.filterX[m]!,
      readout: m < committed && !asking[m] ? read.readout : '',
      readLabs: m < committed && !asking[m] ? read.readLabs : [],
      readY: table.readY[m] ?? 0,
      heldSaid: read.heldSaid,
      liftNote: read.liftNote,
    };
    arriving = pass;
    return filter;
  });
  if (!drafting) {
    filters.push({
      key: '', n: committed + 1, kind: '', value: '', plate: '', mark: '', asks: '', held: 0, pass: kept.length,
      grade: grade(kept.length, kept.length), slot: true, drafted: false, state: 'ok', x: table.filterX[committed]!,
      readout: '', readLabs: [], readY: 0, heldSaid: '', liftNote: 'Remove it',
    });
  }

  const inStack = new Set(splitStack(stack));

  const answered = specs.map((spec, m) => (m < committed && !spec.negate && near[m] ? near[m]! : null));
  const lastNear: Near | null = answered.filter((n): n is Near => n !== null).pop() ?? null;
  // What a search ranked last or not at all keeps its date, after the rest; one that cannot be ranked is newest first,
  // and says so. While a filter waits the list is the last whole answer's, in its order and with its passages.
  const last = soughtBy(s.whole.stack, s.whole.draft).pop(), quoted = soughtOf(last);
  // What was done to a file came with the answer, so the rows stand at their height from the first.
  if (ofFile(last)) keepPassages(quoted, touchLines(last, all));
  const threads = threadsOf(s, s.best?.rank);
  const stands = level(reading, kept.length);
  const list = layList(threads, {
    kind: stands === 'rail' ? 'rail' : stands !== 'rows' ? 'whole' : 'pan', wide: table.geo.wide,
    folds, few: kept.length <= OPEN_BELOW, openId, began, sought: quoted, epoch, zone,
    width: table.geo.width, port: table.geo.height - (!table.geo.wide ? table.geo.stripH + 8 : table.geo.listY + (reading ? 0 : LIST_HEAD)),
    scores: lastNear?.scores ?? null, scored: lastNear?.words ? 'word match' : 'near',
  });

  const t = tray.trim();
  const trayAt = t === '' ? -1 : tokens.indexOf(t);
  const trayRows: Row[] = [];
  if (trayAt >= 0) {
    const holding = specs[trayAt]!;
    for (let i = 0; i < all.length && trayRows.length < TRAY; i++) {
      if (band[i] === trayAt) trayRows.push(toRow(all[i]!, epoch, zone, whyHeld(holding, all[i]!, zone, near[trayAt]?.scores)));
    }
  }
  // A file filter speaks for recorded paths alone, so its tray says how many of what it holds have none.
  const unnamedHeld = trayAt >= 0 && ofFile(specs[trayAt]) ? heldBy[trayAt]!.reduce((n, c) => n + (namesNoFile(c.id) ? 1 : 0), 0) : 0;
  const trayPlate = trayAt >= 0 ? plateOf(specs[trayAt]!) : { kind: '', value: '' };
  const trayHeld = trayAt >= 0 ? held[trayAt]! : 0;

  // Nothing got through: the standing filters that would let something through, were one of them lifted.
  const worded = kept.length === 0 && specs.some((spec) => spec.kind === 'text' && !spec.negate);
  const without = kept.length > 0 ? [] : filters.flatMap(({ key: token, kind, value, mark }, m): Hint[] =>
    (m < committed && routes[m]!.pan > 0 ? [{ token, kind, value, mark, count: routes[m]!.pan }] : []));

  const tally = tallyOf(kept), opened = conversationNow(openId);
  const via = sharesFrom(tally.via, kept.length, 'via', inStack), by = sharesFrom(tally.by, kept.length, 'by', inStack);
  return {
    ready: answer !== null,
    waits: corpus === null ? 'loading' : waits ? 'searching' : '',
    total,
    kept: kept.length,
    drawn: table.drawn,
    geo: table.geo,
    filters,
    fieldSeq: table.seq,
    via,
    by,
    arrange: table.arrange,
    bins: table.bins,
    decades: table.decades,
    level: stands,
    order: soughtBy(stack).every(ofFile) ? '' : (answer === null ? order === 'best' : s.best !== null) ? 'best' : 'newest',
    sought: quoted,
    ...list,
    openHeld: opened !== undefined,
    ...drawLane(stack, order, answer === null || waits ? null : s, zone, epoch),
    aside: s.aside.length,
    asideAll: s.asideAll,
    asideKinds: ASIDE_SAID,
    people: facts.people,
    openAside: opened !== undefined && list.openAt < 0 && setAside(opened),
    subagents: tally.subagents,
    tallyTokens: compact(tally.tokens),
    tallyCost: dollars(tally.cost),
    tallyWorkspaces: tally.workspaces,
    span: kept.length === 0 ? '' : `${shortWhen(kept[kept.length - 1]!.at, epoch, zone)} – ${shortWhen(kept[0]!.at, epoch, zone)}`,
    hints: drafting ? offeredFor(tokens[typing]!, all, facts.parents, zone, (i) => band[i]! >= typing, (i) => band[i] === SET_ASIDE && s.next[i]! >= typing) : [],
    worded,
    without: without.sort((a, b) => a.count - b.count).slice(0, WITHOUT),
    trayOf: trayAt >= 0 ? tokens[trayAt]! : '',
    trayKind: trayPlate.kind,
    trayValue: trayPlate.value,
    trayHeld,
    tray: trayRows,
    trayMore: trayHeld - trayRows.length,
    trayNote: unnamedHeld === 0 ? '' : `${group(unnamedHeld)} of them worked on files that are not recorded; some may have touched it.`,
    ...fitShares(via, by, table.geo.panW - 2 * table.geo.pad, { via: tally.via.size, by: tally.by.size }),
  };
};

/** Every suggestion for the filter the hand is on: files alone after `file:` or `wrote:`, and after the other facets for a bare word written like a file's name. */
function offeredFor(draft: string, all: readonly Conversation[], parents: ReadonlySet<string>, zone: string, reaches: (i: number) => boolean, asides: (i: number) => boolean): Hint[] {
  const files = fileHints(draft, all, reaches);
  return ofFile(parseFilter(draft.trim())) ? files : [...hintsFor(draft, all, parents, zone, reaches, asides), ...files].slice(0, HINTS);
}

const soughtOf = (spec: FilterSpec | undefined) => (spec === undefined ? '' : `${spec.kind} ${spec.value}`);

/**
 * Why the rows near the screen are here: the passages of the last word or meaning standing, a drafted word's
 * as it is typed. They are kept for the list's rows (lib/list.ts); this answers which edition of them is in.
 */
export const passages: Sources['passages'] = async ([stack, draft, listSeq, y, seek]) => {
  const last = soughtBy(stack, draft).pop();
  const ids = last ? idsRound(listSeq, y, seek, soughtOf(last)) : [];
  if (!last || ids.length === 0) return keepPassages('', []);
  if (ofFile(last)) return keepPassages(soughtOf(last), []);
  const found = last.kind === 'near'
    ? await nearTo(last.value).then((near) => ids.flatMap((id) => near.passages.get(id) ?? []))
    : await passagesOf(last.value, ids);
  return keepPassages(soughtOf(last), found);
};
