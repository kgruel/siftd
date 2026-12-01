// The sift source: one answer per stack, draft and viewport, from memory.
// corpus.ts decides what each mesh holds, table.ts where everything sits; this
// puts the answer together field by field (an extra field fails the resource).
import type { Result, Sources } from '../app.contract.d.ts';
import { agentParents, kinOf, quoting, sifted, splitStack, oreOf, type Conversation, type Near } from './corpus';
import { describe, dowOf, markOf, parseDays, parseMesh, passes, spanAt, type MeshSpec } from './mesh';
import { SCREEN, harnessKey, harnessName, hopperOf, layoutTable, sizer, unitWidth } from './table';
import { compact, dollars, group, shortWhen } from './format';
import { HARNESS_MARKS, VENDOR_MARKS, vendorMark } from './marks';
import { atlasPlate, atlasWhy } from './atlas/mesh';
import { latestAtlas } from './atlas/data';
import { MONO_EM, monoWidth, sansWidth } from './type';

type Sieve = Result<'sift'>;
type Mesh = Sieve['meshes'][number];
type Share = Sieve['via'][number];
type Row = Sieve['rows'][number];
type Hint = Sieve['hints'][number];

/** A tray lists this many of what its mesh holds. */
export const TRAY = 60;
/** While reading, the list runs at least this far past the open conversation. */
export const READ_AHEAD = 20;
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
 * What a bay's readout says of its catch (Note 7): what the priced part of it cost
 * and its commonest labs, fitted to the bay's width (the marks first, then the word
 * "held"); a sentence of the same for its nameplate; and, for its lift button, where
 * the catch would go (Note 8). An empty bay has no readout; one whose catch is all
 * unpriced reads `–` (unknown cost is never blank, A5). `word` is the stage's
 * choice (A8: one format across its bays, `held` only if every bay has room for
 * it: `wordFits`); left out, this bay decides alone.
 */
export function readoutOf(held: readonly Conversation[], unit: number, routes: { pan: number; to: [string, number][] }, word?: boolean): { readout: string; readLabs: string[]; heldSaid: string; liftNote: string } {
  const { cost, priced, top } = catchOf(held);
  const parts = [routes.pan > 0 ? `${routes.pan} to the pan` : '', ...routes.to.map(([k, n]) => `${n} to ${k}`)].filter((x) => x !== '');
  const liftNote = parts.length === 0 ? 'Lift it out' : `Lift it out: ${parts.join(', ')}`;
  if (held.length === 0) return { readout: '', readLabs: [], heldSaid: '', liftNote };
  const figure = priced === 0 ? '–' : money(cost), room = unit - SCREEN - 2 * READ_PAD;
  const say = word ?? wordFits(held, unit);
  const textW = (figure.length + (say ? 5 : 0)) * READ_CHAR;
  const marks = Math.max(0, Math.min(top.length, Math.floor((room - textW - 4) / READ_MARK)));
  const most = `most by ${top.map((k) => vendorMark(k).name).join(', ')}`;
  return {
    readout: say ? `${figure} held` : figure,
    readLabs: top.slice(0, marks),
    heldSaid: priced === 0 ? `, none of it priced, ${most}` : `, ${figure} of it priced, ${most}`,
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

/** Whether a bay's readout has room for `$X held` and a lab mark (an empty bay always has). */
export function wordFits(held: readonly Conversation[], unit: number): boolean {
  if (held.length === 0) return true;
  const { cost, priced, top } = catchOf(held);
  const figure = priced === 0 ? '–' : money(cost);
  return (figure.length + 5) * READ_CHAR + 4 + Math.min(1, top.length) * READ_MARK <= unit - SCREEN - 2 * READ_PAD;
}

// Per corpus (the same array until it is loaded again): sizes and how common each harness and vendor is.
const perCorpus = new WeakMap<Conversation[], { sizeOf: (n: number) => 0 | 1 | 2; harnesses: Map<string, number>; vendors: Map<string, number>; byId: Map<string, Conversation>; parents: Set<string> }>();
function corpusFacts(all: Conversation[]) {
  let facts = perCorpus.get(all);
  if (!facts) {
    const harnesses = new Map<string, number>(), vendors = new Map<string, number>();
    for (const c of all) {
      harnesses.set(c.harness, (harnesses.get(c.harness) ?? 0) + 1);
      vendors.set(c.vendor, (vendors.get(c.vendor) ?? 0) + 1);
    }
    facts = { sizeOf: sizer(all.map((c) => c.tokens)), harnesses, vendors, byId: new Map(all.map((c) => [c.id, c])), parents: agentParents(all) };
    perCorpus.set(all, facts);
  }
  return facts;
}

export const grade = (pass: number, arriving: number) => {
  const share = arriving === 0 ? 1 : pass / arriving;
  return share > 0.5 ? 'coarse' : share > 0.12 ? 'medium' : 'fine';
};

/** What a `~` mesh's plate says before and after the server has been asked. */
export const NEAR_DRAFT = 'Return to search by meaning';
export const NEAR_WORDS = 'by words: no meaning index here';

/**
 * A mesh's nameplate. A service or lab named by its exact key goes by its name:
 * `codex_cli` reads Codex CLI. A `~` draft says it waits for Return; one the
 * server answered by words says so.
 */
export function plateOf(spec: MeshSpec, note: { draft?: boolean; words?: boolean } = {}): { kind: string; value: string } {
  if (spec.kind === 'atlas') return atlasPlate(spec.token, spec.resurveyed, spec.negate, latestAtlas());
  const plate = describe(spec);
  if (spec.kind === 'near') {
    if (note.draft) return { kind: plate.kind, value: NEAR_DRAFT };
    if (note.words) return { kind: plate.kind, value: `${spec.value} (${NEAR_WORDS})` };
  }
  if (spec.kind === 'via' && Object.hasOwn(HARNESS_MARKS, spec.value)) return { kind: plate.kind, value: HARNESS_MARKS[spec.value]!.name };
  if (spec.kind === 'by' && Object.hasOwn(VENDOR_MARKS, spec.value)) return { kind: plate.kind, value: VENDOR_MARKS[spec.value]!.name };
  return plate;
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

/** A conversation as a row. `why` is a tray's reason its mesh holds this one, or a `~` mesh's score in the list. `over` makes it a swarm's row. */
export function toRow(c: Conversation, epoch: number, offset: number, why = '', over: Partial<Row> = {}): Row {
  return {
    id: c.id,
    workspace: c.name,
    opening: c.opening,
    when: shortWhen(c.at, epoch, offset),
    model: c.model,
    via: harnessKey(c.harness),
    viaName: harnessName(c.harness),
    by: c.vendor,
    ore: c.ore,
    turns: `${c.turns} ${c.turns === 1 ? 'turn' : 'turns'}`,
    tokens: compact(c.tokens),
    cost: c.cost === null ? '' : dollars(c.cost),
    tags: [...c.tags],
    why,
    fold: '',
    swarm: 0,
    swarmOf: 0,
    sum: false,
    child: false,
    ghost: false,
    agent: '',
    parentAt: -1,
    said: '',
    ...over,
  };
}

const plural = (n: number, one: string) => `${n} ${n === 1 ? one : `${one}s`}`;

/**
 * Why a mesh holds a conversation, in the words of what it tests: its cost, its
 * day, its workspace, its service. Turned over, the same fact explains it (what
 * `-in:bench` holds is in bench), except a word mesh, which then holds what
 * mentions it.
 */
const DAYS = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'];
const hhmm = (ms: number, offset: number) => {
  const d = new Date(ms + offset * 60_000);
  return `${String(d.getUTCHours()).padStart(2, '0')}:${String(d.getUTCMinutes()).padStart(2, '0')}`;
};
const named = (counts: Record<string, number>, test: (key: string) => boolean, suffix = '') =>
  Object.keys(counts).filter(test).slice(0, 2).map((k) => `${k} ×${counts[k]}${suffix}`).join(', ');

export function whyHeld(spec: MeshSpec, c: Conversation, offset: number, scores?: ReadonlyMap<string, number>): string {
  switch (spec.kind) {
    case 'text': return spec.negate ? 'mentions it' : 'no mention';
    case 'ws': return spec.value.includes('/') ? c.workspace : c.name;
    case 'via': return harnessName(c.harness);
    case 'by': return vendorMark(c.vendor).name;
    case 'model': return c.model;
    case 'tag': return c.tags.length === 0 ? 'no label' : c.tags.join(', ');
    case 'when': return c.at === 0 ? 'no date' : spanAt('day', c.at, offset).name;
    case 'on': return c.at === 0 ? 'no date' : spec.key.includes('T') ? `${spanAt('day', c.at, offset).name} ${hhmm(c.at, offset)}` : spanAt('day', c.at, offset).name;
    case 'cost': return c.cost === null ? 'no cost' : dollars(c.cost);
    case 'tokens': return `${compact(c.tokens)} tokens`;
    case 'turns': return plural(c.turns, 'turn');
    // What a conversation is, whichever way the mesh stands: the same fact explains holding it or keeping it.
    case 'is': return c.kin === 'subagent' ? (c.agent === '' ? 'sub-agent' : `sub-agent, ${c.agent}`) : c.parent === '' ? 'no parent' : 'has a parent';
    case 'has': return spec.value === 'error' ? (c.errors > 0 ? `${c.errors} failed` : 'no failure') : spec.negate ? 'spawned sub-agents' : 'no sub-agents';
    case 'tool': return named(c.tools, (k) => k.toLowerCase().includes(spec.value)) || 'no such tool';
    case 'failed': return spec.value === '*' ? `${c.errors} failed` : named(c.toolErrors, (k) => k.toLowerCase().includes(spec.value), ' failed') || 'no failure';
    case 'shell': return named(c.toolTags, (k) => k.startsWith('shell:') && (spec.value === '*' || k.slice(6) === spec.value)) || 'no shell tag';
    case 'branch': return c.branch === '' ? 'no branch' : c.branch;
    case 'agent': return c.agent === '' ? 'no agent type' : c.agent;
    case 'at': return c.at === 0 ? 'no date' : hhmm(c.at, offset);
    case 'dow': return c.at === 0 ? 'no date' : DAYS[dowOf(c.at, offset)]!;
    case 'atlas': return atlasWhy(spec.resurveyed, c.id, latestAtlas());
    case 'near': {
      const score = scores?.get(c.id);
      return score === undefined ? 'not near' : `near, ${score.toFixed(2)}`;
    }
  }
}

/** The word mesh whose passages the list shows: the last one in the stack and the draft that is not turned over. */
export function quotedMesh(tokens: readonly string[]): MeshSpec | undefined {
  return tokens.filter((t) => t.trim() !== '').map(parseMesh).filter((spec) => spec.kind === 'text' && !spec.negate).pop();
}

/** What the pan is made of, by harness or by vendor: the largest SHARES, then `other`. */
export function sharesOf(kept: readonly Conversation[], facet: 'via' | 'by', stack: ReadonlySet<string>): Share[] {
  const counts = new Map<string, number>();
  for (const c of kept) {
    const key = facet === 'via' ? c.harness : c.vendor;
    counts.set(key, (counts.get(key) ?? 0) + 1);
  }
  const ranked = [...counts].sort((a, b) => b[1] - a[1] || (a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : 0));
  const named = ranked.length > SHARES ? ranked.slice(0, SHARES) : ranked;
  const shares: Share[] = named.map(([key, count], i) => {
    const token = `${facet}:${key}`;
    return {
      token,
      mark: facet === 'via' ? harnessKey(key) : key,
      name: facet === 'via' ? harnessName(key) : vendorMark(key).name,
      count,
      pct: pct(count, kept.length),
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
      pct: pct(count, kept.length),
      ore: facet === 'via' ? VIA_INK[SHARES % VIA_INK.length]! : oreOf('unknown'),
      on: false,
    });
  }
  return shares;
}

// ---- The assay strip's room: whole shares only, then one `+N` ------------------------------
// The strip (ShareLine in app.contract) is two lines side by side across the pan, each a label,
// a stacked bar and its shares as buttons. A share that does not fit whole is not drawn: the
// rest are one `+N`, N the names not shown (those in `other` too). The bar keeps every share.

/** The strip's lengths, as ShareLine sets them: names in Schibsted Grotesk, counts in Martian Mono (lib/type.ts). */
export const STRIP = {
  /** A share's name and the `+N` at 12 px; its count at 11 px. */
  name: 12, count: 11,
  /** A line: its stamped label (`via`, `by`), then its bar, with a gap after each. */
  label: 20, bar: 168, barMin: 56, gap: 12,
  /** Between the two lines; between buttons; a button's mark and the gaps inside it. */
  lineGap: 28, buttonGap: 16, mark: 13, inner: 6,
  /** Room kept back on each line for rounding. */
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
 * the bars keep their 168 px unless two bars and two `+N` alone do not fit.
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
  const bare = total(0, 0, bar);
  if (bare > width) bar = Math.max(STRIP.barMin, Math.floor(bar - (bare - width) / 2));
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

/** The strip's fit for the kept, across the pan's room less its two pads. */
function stripFit(kept: readonly Conversation[], stack: ReadonlySet<string>, geo: Sieve['geo']): StripFit {
  const names = { via: new Set(kept.map((c) => c.harness)).size, by: new Set(kept.map((c) => c.vendor)).size };
  return fitShares(sharesOf(kept, 'via', stack), sharesOf(kept, 'by', stack), geo.panW - 2 * geo.pad, names);
}

/** What a facet reads of the corpus besides the conversation: who spawned agents, and the viewer's offset. */
interface Reading { parents: ReadonlySet<string>; offset: number }

/** A facet a hint can offer: its canonical prefix, the values a conversation has, and how a value reads. */
interface Facet {
  prefix: 'ws' | 'via' | 'by' | 'model' | 'tag' | 'is' | 'has' | 'tool' | 'failed' | 'shell' | 'branch' | 'agent' | 'dow';
  valuesOf: (c: Conversation, reading: Reading) => readonly string[];
  nameOf: (value: string) => string;
  markOf: (value: string) => string;
}
const keysOf = (counts: Record<string, number>) => Object.keys(counts);
const FACETS: readonly Facet[] = [
  { prefix: 'ws', valuesOf: (c) => [c.name], nameOf: (v) => v, markOf: () => '' },
  { prefix: 'via', valuesOf: (c) => [c.harness], nameOf: harnessName, markOf: harnessKey },
  { prefix: 'by', valuesOf: (c) => [c.vendor], nameOf: (v) => vendorMark(v).name, markOf: (v) => v },
  { prefix: 'model', valuesOf: (c) => [c.model], nameOf: (v) => v, markOf: () => '' },
  { prefix: 'tag', valuesOf: (c) => c.tags, nameOf: (v) => v, markOf: () => '' },
  { prefix: 'is', valuesOf: (c) => [...(c.kin === 'subagent' ? ['subagent'] : []), ...(c.parent === '' ? ['root'] : [])], nameOf: (v) => v, markOf: () => '' },
  { prefix: 'has', valuesOf: (c, r) => [...(c.errors > 0 ? ['error'] : []), ...(r.parents.has(c.id) ? ['agents'] : [])], nameOf: (v) => v, markOf: () => '' },
  { prefix: 'tool', valuesOf: (c) => keysOf(c.tools), nameOf: (v) => v, markOf: () => '' },
  { prefix: 'failed', valuesOf: (c) => keysOf(c.toolErrors), nameOf: (v) => v, markOf: () => '' },
  { prefix: 'shell', valuesOf: (c) => keysOf(c.toolTags).filter((k) => k.startsWith('shell:')).map((k) => k.slice(6)), nameOf: (v) => v, markOf: () => '' },
  { prefix: 'branch', valuesOf: (c) => (c.branch === '' ? [] : [c.branch]), nameOf: (v) => v, markOf: () => '' },
  { prefix: 'agent', valuesOf: (c) => (c.kin === 'subagent' && c.agent !== '' ? [c.agent] : []), nameOf: (v) => v, markOf: () => '' },
  { prefix: 'dow', valuesOf: (c, r) => (c.at === 0 ? [] : [DAYS[dowOf(c.at, r.offset)]!.slice(0, 3).toLowerCase()]), nameOf: (v) => parseDays(v)?.name ?? v, markOf: () => '' },
];
/** The prefixes a draft may start with, by the facet each names. */
const PREFIXES = new Map<string, Facet['prefix']>([
  ['in', 'ws'], ['ws', 'ws'], ['workspace', 'ws'], ['via', 'via'], ['harness', 'via'], ['by', 'by'], ['model', 'model'], ['tag', 'tag'], ['#', 'tag'],
  ['is', 'is'], ['has', 'has'], ['tool', 'tool'], ['failed', 'failed'], ['shell', 'shell'], ['branch', 'branch'], ['agent', 'agent'], ['dow', 'dow'],
]);

/** A hint offers this many of one facet among all of them, and this many of the one a prefix names. */
const HINTS_EACH = 3;
export const HINTS = 8;
/** Values counted exactly (by the mesh's own test) per facet, the commonest first. */
const HINTS_COUNTED = 16;

/** What a draft asks for: turned over or not, the facet its prefix names (none: any), and the text to match. */
export function readDraft(draft: string): { negate: boolean; facet: Facet['prefix'] | null; needle: string } {
  let t = draft.trim();
  const negate = t.length > 1 && t.startsWith('-');
  if (negate) t = t.slice(1).trim();
  const m = t.match(/^([a-z]+):(.*)$/i) ?? t.match(/^(#)(.*)$/);
  const facet = m ? PREFIXES.get(m[1]!.toLowerCase()) : undefined;
  if (m && facet) return { negate, facet, needle: m[2]!.trim().toLowerCase() };
  return { negate, facet: null, needle: t.toLowerCase() };
}

/**
 * Facets worth offering while a draft is typed: what it could mean, and how many
 * each would keep. A prefix (`via:`, `in:`, `tool:`, `#` …) narrows them to its
 * facet, and with nothing after it lists that facet's values. A leading `-` is
 * carried onto each token. A hint's count is what its mesh keeps when pressed:
 * each is counted by the mesh's own test (`in:sift` keeps every name holding
 * it), not by its value. `parents` are the conversations that spawned
 * sub-agents (`has:agents`); `offset` places the viewer's weekdays.
 */
export function hintsFor(draft: string, reaching: readonly Conversation[], parents: ReadonlySet<string> = new Set(), offset = 0): Hint[] {
  const { negate, facet, needle } = readDraft(draft);
  if (facet === null && needle === '') return [];
  const each = facet === null ? HINTS_EACH : HINTS;
  const sign = negate ? '-' : '';
  const reading: Reading = { parents, offset };

  const offer = (f: Facet): Hint[] => {
    // How often each value occurs, and the conversations grouped by their values in this facet:
    // a facet's mesh reads only that facet, so one of a group answers for all of it.
    const seen = new Map<string, number>();
    const groups = new Map<string, { one: Conversation; n: number }>();
    for (const c of reaching) {
      const values = f.valuesOf(c, reading);
      for (const v of values) seen.set(v, (seen.get(v) ?? 0) + 1);
      const key = values.join('\u0000');
      const group = groups.get(key);
      if (group) group.n++; else groups.set(key, { one: c, n: 1 });
    }
    const candidates = [...seen]
      .filter(([value]) => needle === '' || value.toLowerCase().includes(needle) || f.nameOf(value).toLowerCase().includes(needle))
      .sort((a, b) => b[1] - a[1] || (a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : 0))
      .slice(0, HINTS_COUNTED);
    return candidates
      .map(([value]) => {
        const token = `${f.prefix}:${value}`;
        const spec = parseMesh(token);
        const found = spec.kind === 'has' ? parents as Set<string> : null;
        let matched = 0;
        for (const { one, n } of groups.values()) if (passes(spec, one, 0, offset, found)) matched += n;
        return { value, token: `${sign}${token}`, matched };
      })
      .sort((a, b) => b.matched - a.matched || (a.value < b.value ? -1 : a.value > b.value ? 1 : 0))
      .map(({ value, token, matched }) => ({
        token,
        kind: describe(parseMesh(token)).kind,
        value: f.nameOf(value),
        mark: f.markOf(value),
        count: negate ? reaching.length - matched : matched,
      }))
      // A hint that keeps everything changes nothing, and one that keeps nothing is no use.
      .filter((h) => h.count > 0 && h.count < reaching.length)
      .slice(0, each);
  };
  return FACETS.filter((f) => facet === null || f.prefix === facet).flatMap(offer).slice(0, HINTS);
}

// ---- Swarms ---------------------------------------------------------------------------
// A parent and its kept sub-agents are one thread. The list folds a thread to
// one row (the parent's, with its sub-agents' sums) or unfolds it to the parent
// and each kept child. A parent that a mesh holds back but whose children are
// kept stays as a dim, uncounted header over them.

/** A swarm opens by itself when this few conversations are kept. */
export const OPEN_BELOW = 12;

export interface Thread {
  head: Conversation;
  /** The head is held by a mesh: it only introduces its kept children. */
  ghost: boolean;
  /** Kept sub-agents, in the order they started. */
  kids: Conversation[];
}

/** `+id` unfolded, `-id` folded: what a person set, over the default. */
export function foldChoices(written: string): Map<string, boolean> {
  const out = new Map<string, boolean>();
  for (const part of String(written ?? '').split(',')) {
    if (part.length > 1 && (part[0] === '+' || part[0] === '-')) out.set(part.slice(1), part[0] === '+');
  }
  return out;
}

/**
 * The kept conversations as threads, in the order the list reads them: by their
 * head's start, newest first, or by the best rank of any of its members when a
 * `~` mesh stands. A child whose parent is not in the archive stands alone.
 */
export function threadsOf(kept: readonly Conversation[], byId: ReadonlyMap<string, Conversation>, rank?: ReadonlyMap<string, number>): Thread[] {
  const keptIds = new Set(kept.map((c) => c.id));
  const index = new Map<string, Thread>();
  const list: Thread[] = [];
  let swarmed = false;
  for (const c of kept) {
    const parent = c.kin === 'subagent' && c.parent !== '' ? byId.get(c.parent) : undefined;
    const headId = parent ? parent.id : c.id;
    let t = index.get(headId);
    if (!t) {
      t = { head: parent ?? c, ghost: parent !== undefined && !keptIds.has(parent.id), kids: [] };
      index.set(headId, t);
      list.push(t);
    }
    if (parent) { t.kids.push(c); swarmed = true; }
  }
  for (const t of list) if (t.kids.length > 1) t.kids.sort((a, b) => a.at - b.at || (a.id < b.id ? -1 : 1));
  if (rank) {
    const best = (t: Thread) => Math.min(t.ghost ? Infinity : (rank.get(t.head.id) ?? Infinity), ...t.kids.map((k) => rank.get(k.id) ?? Infinity));
    const keyed = new Map(list.map((t) => [t, best(t)]));
    list.sort((a, b) => keyed.get(a)! - keyed.get(b)! || b.head.at - a.head.at);
  } else if (swarmed) {
    list.sort((a, b) => b.head.at - a.head.at);
  }
  return list;
}

export const sift: Sources['sift'] = async ([stack, draft, tray, limit, arrange, openId, width, height, offset, folds, epoch]): Promise<Sieve> => {
  const s = await sifted(stack, draft, epoch, offset);
  const { all, tokens, specs, band, held, failed, near, kept } = s;
  const committed = s.committed;
  const drafting = tokens.length > committed;
  const facts = corpusFacts(all);
  const reading = openId !== '';

  // Each bay's catch, for its readout and its lift's note: what it holds, and where each would go.
  const heldBy: Conversation[][] = specs.map(() => []);
  const routes = specs.map(() => ({ pan: 0, to: new Map<number, number>() }));
  for (let i = 0; i < all.length; i++) {
    const b = band[i]!;
    if (b >= specs.length) continue;
    heldBy[b]!.push(all[i]!);
    const to = s.next[i]!;
    if (to >= specs.length) routes[b]!.pan++; else routes[b]!.to.set(to, (routes[b]!.to.get(to) ?? 0) + 1);
  }
  // The readouts come before the field, which keeps the plate's beads clear of each one's whole width.
  // A unit is as wide as layoutTable makes it: one per standing mesh and the draft.
  const unit = unitWidth(width, Math.max(0, specs.length - 1), hopperOf(all.length));
  // One readout format across the stage's bays (A8): the word `held` only if every bay has room for it.
  const word = specs.every((_, m) => m >= committed || wordFits(heldBy[m]!, unit));
  const reads = specs.map((_, m) => readoutOf(heldBy[m]!, unit, {
    pan: routes[m]!.pan,
    to: [...routes[m]!.to].sort((a, b) => a[0] - b[0]).map(([k, n]) => [k >= committed ? 'the draft' : tokens[k]!, n]),
  }, word));

  // The field: where every grain rests, written into the data module under one number (lib/field).
  const trayOut = tray.trim() !== '' && tokens.indexOf(tray.trim()) >= 0 && !reading;
  const table = layoutTable({
    width, height, committed, drafting, items: all, band, openId, arrange, offset, epoch, sizeOf: facts.sizeOf,
    specs, stack: splitStack(stack).join('|'), draft: drafting ? tokens[committed]! : '', tray: trayOut, route: s.next,
    readW: reads.slice(0, committed).map(readoutWidth),
  });

  // One mesh per committed token, then the slot (holding the draft when there is one).
  let arriving = all.length;
  const meshes: Mesh[] = specs.map((spec, m) => {
    const pass = arriving - held[m]!;
    const plate = plateOf(spec, { draft: m >= committed, words: near[m]?.words });
    const read = reads[m]!;
    const mesh: Mesh = {
      key: tokens[m]!,
      n: m + 1,
      kind: plate.kind,
      value: plate.value,
      mark: markOf(spec, facts.harnesses, facts.vendors),
      held: held[m]!,
      pass,
      grade: grade(pass, arriving),
      slot: m >= committed,
      // A failed search passes everything; an odd one still searches its words but looks like a filter that did not parse.
      state: failed[m] ? 'error' : spec.kind === 'text' && spec.odd ? 'odd' : 'ok',
      x: table.meshX[m]!,
      readout: m < committed ? read.readout : '',
      readLabs: m < committed ? read.readLabs : [],
      readY: table.readY[m] ?? 0,
      heldSaid: read.heldSaid,
      liftNote: read.liftNote,
    };
    arriving = pass;
    return mesh;
  });
  if (!drafting) {
    meshes.push({
      key: '', n: committed + 1, kind: '', value: '', mark: '', held: 0, pass: kept.length,
      grade: grade(kept.length, kept.length), slot: true, state: 'ok', x: table.meshX[committed]!,
      readout: '', readLabs: [], readY: 0, heldSaid: '', liftNote: 'Lift it out',
    });
  }

  const inStack = new Set(splitStack(stack));

  // The list: threads of kept conversations (a parent and its kept sub-agents), the first `limit` visible
  // rows of them, and while reading at least through the open one and some way past it.
  // A `~` mesh that stands orders the threads by the server's rank and says each one's score.
  const answered = specs.map((spec, m) => (m < committed && !spec.negate && near[m] ? near[m]! : null));
  const lastNear: Near | null = answered.filter((n): n is Near => n !== null).pop() ?? null;
  const threads = threadsOf(kept, facts.byId, lastNear?.rank);
  const choices = foldChoices(folds);
  const kin = kinOf(all);
  const subagentsOf = (id: string) => (kin.get(id) ?? []).filter((k) => facts.byId.get(k)?.kin === 'subagent').length;
  const isOpen = (t: Thread) =>
    t.kids.length > 0 && (t.ghost || (reading && t.kids.some((k) => k.id === openId)) || (choices.get(t.head.id) ?? kept.length <= OPEN_BELOW));

  // What the list holds in its own order, and where the open conversation stands in it and among the rows.
  const ordered: Conversation[] = [];
  let visible = 0, openRow = -1;
  for (const t of threads) {
    const open = isOpen(t);
    if (!t.ghost) ordered.push(t.head);
    ordered.push(...t.kids);
    if (reading && openRow < 0) {
      if (t.head.id === openId) openRow = visible;
      else {
        const k = t.kids.findIndex((c) => c.id === openId);
        if (k >= 0 && open) openRow = visible + 1 + k;
      }
    }
    visible += 1 + (open ? t.kids.length : 0);
  }
  const openAt = reading ? ordered.findIndex((c) => c.id === openId) : -1;
  const shown = Math.max(0, Math.floor(Number.isFinite(limit) ? limit : 0), openRow >= 0 ? openRow + 1 + READ_AHEAD : 0);

  const scoreOf = (c: Conversation) => {
    const score = lastNear?.scores.get(c.id);
    return score === undefined ? '' : `${lastNear!.words ? 'word match' : 'near'}, ${score.toFixed(2)}`;
  };
  const rows: Row[] = [];
  for (let n = 0; n < threads.length && rows.length < shown; n++) {
    const t = threads[n]!;
    const open = isOpen(t);
    const swarm = t.kids.length;
    const headAt = rows.length;
    const title = t.head.opening === '' ? t.head.name : t.head.opening;
    if (swarm === 0) { rows.push(toRow(t.head, epoch, offset, scoreOf(t.head))); continue; }
    const of = subagentsOf(t.head.id);
    const count = of === swarm ? plural(swarm, 'sub-agent') : `${swarm} of ${of} sub-agents`;
    const head = toRow(t.head, epoch, offset, t.ghost ? '' : scoreOf(t.head), {
      fold: t.ghost ? '' : open ? 'open' : 'closed',
      swarm,
      swarmOf: of,
      ghost: t.ghost,
      said: t.ghost ? `Held back by a mesh; ${count} kept` : `${count}, ${open ? 'unfolded' : 'folded'}`,
    });
    if (!t.ghost && !open) {
      // Folded: what the thread cost, the parent's own and its kept children's.
      const group = [t.head, ...t.kids];
      const priced = group.filter((c) => c.cost !== null);
      head.sum = true;
      head.tokens = compact(group.reduce((sum, c) => sum + c.tokens, 0));
      head.cost = priced.length === 0 ? '' : dollars(priced.reduce((sum, c) => sum + c.cost!, 0));
    }
    rows.push(head);
    if (!open) continue;
    for (const k of t.kids) {
      if (rows.length >= shown) break;
      rows.push(toRow({ ...k, opening: k.opening || k.agentNote || k.agent }, epoch, offset, scoreOf(k), {
        child: true,
        agent: k.agent,
        parentAt: headAt,
        said: `Sub-agent of ${title.slice(0, 60)}`,
      }));
    }
  }

  // The tray: what one mesh of the stack (or the draft) is holding.
  const t = tray.trim();
  const trayAt = t === '' ? -1 : tokens.indexOf(t);
  const trayRows: Row[] = [];
  if (trayAt >= 0) {
    const holding = specs[trayAt]!;
    for (let i = 0; i < all.length && trayRows.length < TRAY; i++) {
      if (band[i] === trayAt) trayRows.push(toRow(all[i]!, epoch, offset, whyHeld(holding, all[i]!, offset, near[trayAt]?.scores)));
    }
  }
  const trayPlate = trayAt >= 0 ? plateOf(specs[trayAt]!) : { kind: '', value: '' };
  const trayHeld = trayAt >= 0 ? held[trayAt]! : 0;

  const cost = kept.reduce((sum, c) => sum + (c.cost ?? 0), 0);
  return {
    ready: true,
    total: all.length,
    kept: kept.length,
    drawn: table.drawn,
    geo: table.geo,
    meshes,
    fieldSeq: table.seq,
    via: sharesOf(kept, 'via', inStack),
    by: sharesOf(kept, 'by', inStack),
    arrange: table.arrange,
    bins: table.bins,
    decades: table.decades,
    level: level(reading, kept.length),
    // The rows keep a line for the passage before `quotes` answers, so the list is drawn once.
    quoted: quotedMesh(tokens) !== undefined,
    rows,
    more: visible - rows.length,
    threads: threads.length,
    tallyTokens: compact(kept.reduce((sum, c) => sum + c.tokens, 0)),
    tallyCost: dollars(cost),
    tallyWorkspaces: new Set(kept.map((c) => c.workspace)).size,
    span: kept.length === 0 ? '' : `${shortWhen(kept[kept.length - 1]!.at, epoch, offset)} – ${shortWhen(kept[0]!.at, epoch, offset)}`,
    // Offer facets of what reaches the draft, not of what it leaves: a half-typed word keeps nothing.
    hints: drafting ? hintsFor(draft, all.filter((_, i) => band[i]! >= committed), facts.parents, offset) : [],
    trayOf: trayAt >= 0 ? tokens[trayAt]! : '',
    trayKind: trayPlate.kind,
    trayValue: trayPlate.value,
    trayHeld,
    tray: trayRows,
    trayMore: trayHeld - trayRows.length,
    openAt,
    prevId: openAt > 0 ? ordered[openAt - 1]!.id : '',
    nextId: openAt >= 0 ? (ordered[openAt + 1]?.id ?? '') : (ordered[0]?.id ?? ''),
    // The assay strip: the shares that fit whole, then one `+N` (fitShares, beside sharesOf).
    ...stripFit(kept, inStack, table.geo),
  };
};

// Why each conversation matched: the passage around the hit, for the last text mesh in the stack.
export const quotes: Sources['quotes'] = async ([stack, draft]) => {
  const last = quotedMesh([...splitStack(stack), draft]);
  return last ? quoting(last.value) : [];
};
