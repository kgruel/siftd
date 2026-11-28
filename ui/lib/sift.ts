// The sift source: one answer per stack, draft and viewport, from memory.
// corpus.ts decides what each mesh holds, table.ts where everything sits; this
// puts the answer together field by field (an extra field fails the resource).
import type { Result, Sources } from '../app.contract.d.ts';
import { quoting, sifted, splitStack, oreOf, type Conversation } from './corpus';
import { describe, markOf, parseMesh, passes, spanAt, type MeshSpec } from './mesh';
import { harnessKey, harnessName, layoutTable, sizer } from './table';
import { compact, dollars, shortWhen } from './format';
import { HARNESS_MARKS, VENDOR_MARKS, vendorMark } from './marks';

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

// Per corpus (the same array until it is loaded again): sizes and how common each harness and vendor is.
const perCorpus = new WeakMap<Conversation[], { sizeOf: (n: number) => 0 | 1 | 2; harnesses: Map<string, number>; vendors: Map<string, number> }>();
function corpusFacts(all: Conversation[]) {
  let facts = perCorpus.get(all);
  if (!facts) {
    const harnesses = new Map<string, number>(), vendors = new Map<string, number>();
    for (const c of all) {
      harnesses.set(c.harness, (harnesses.get(c.harness) ?? 0) + 1);
      vendors.set(c.vendor, (vendors.get(c.vendor) ?? 0) + 1);
    }
    facts = { sizeOf: sizer(all.map((c) => c.tokens)), harnesses, vendors };
    perCorpus.set(all, facts);
  }
  return facts;
}

export const grade = (pass: number, arriving: number) => {
  const share = arriving === 0 ? 1 : pass / arriving;
  return share > 0.5 ? 'coarse' : share > 0.12 ? 'medium' : 'fine';
};

/** A mesh's nameplate. A service or lab named by its exact key goes by its name: `codex_cli` reads Codex CLI. */
export function plateOf(spec: MeshSpec): { kind: string; value: string } {
  const plate = describe(spec);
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

/** A conversation as a row. `why` is said only in a tray: why its mesh holds this one. */
export function toRow(c: Conversation, epoch: number, offset: number, why = ''): Row {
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
  };
}

const plural = (n: number, one: string) => `${n} ${n === 1 ? one : `${one}s`}`;

/**
 * Why a mesh holds a conversation, in the words of what it tests: its cost, its
 * day, its workspace, its service. Turned over, the same fact explains it (what
 * `-in:bench` holds is in bench), except a word mesh, which then holds what
 * mentions it.
 */
export function whyHeld(spec: MeshSpec, c: Conversation, offset: number): string {
  switch (spec.kind) {
    case 'text': return spec.negate ? 'mentions it' : 'no mention';
    case 'ws': return spec.value.includes('/') ? c.workspace : c.name;
    case 'via': return harnessName(c.harness);
    case 'by': return vendorMark(c.vendor).name;
    case 'model': return c.model;
    case 'tag': return c.tags.length === 0 ? 'no label' : c.tags.join(', ');
    case 'when':
    case 'on': return c.at === 0 ? 'no date' : spanAt('day', c.at, offset).name;
    case 'cost': return c.cost === null ? 'no cost' : dollars(c.cost);
    case 'tokens': return `${compact(c.tokens)} tokens`;
    case 'turns': return plural(c.turns, 'turn');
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

/** A facet a hint can offer: its canonical prefix, the values a conversation has, and how a value reads. */
interface Facet {
  prefix: 'ws' | 'via' | 'by' | 'model' | 'tag';
  valuesOf: (c: Conversation) => readonly string[];
  nameOf: (value: string) => string;
  markOf: (value: string) => string;
}
const FACETS: readonly Facet[] = [
  { prefix: 'ws', valuesOf: (c) => [c.name], nameOf: (v) => v, markOf: () => '' },
  { prefix: 'via', valuesOf: (c) => [c.harness], nameOf: harnessName, markOf: harnessKey },
  { prefix: 'by', valuesOf: (c) => [c.vendor], nameOf: (v) => vendorMark(v).name, markOf: (v) => v },
  { prefix: 'model', valuesOf: (c) => [c.model], nameOf: (v) => v, markOf: () => '' },
  { prefix: 'tag', valuesOf: (c) => c.tags, nameOf: (v) => v, markOf: () => '' },
];
/** The prefixes a draft may start with, by the facet each names. */
const PREFIXES = new Map<string, Facet['prefix']>([
  ['in', 'ws'], ['ws', 'ws'], ['workspace', 'ws'], ['via', 'via'], ['harness', 'via'], ['by', 'by'], ['model', 'model'], ['tag', 'tag'], ['#', 'tag'],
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
 * each would keep. A prefix (`via:`, `in:`, `#` …) narrows them to its facet, and
 * with nothing after it lists that facet's values. A leading `-` is carried onto
 * each token. A hint's count is what its mesh keeps when pressed: each is counted
 * by the mesh's own test (`in:sift` keeps every name holding it), not by its value.
 */
export function hintsFor(draft: string, reaching: readonly Conversation[]): Hint[] {
  const { negate, facet, needle } = readDraft(draft);
  if (facet === null && needle === '') return [];
  const each = facet === null ? HINTS_EACH : HINTS;
  const sign = negate ? '-' : '';

  const offer = (f: Facet): Hint[] => {
    // How often each value occurs, and the conversations grouped by their values in this facet:
    // a facet's mesh reads only that facet, so one of a group answers for all of it.
    const seen = new Map<string, number>();
    const groups = new Map<string, { one: Conversation; n: number }>();
    for (const c of reaching) {
      const values = f.valuesOf(c);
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
        let matched = 0;
        for (const { one, n } of groups.values()) if (passes(spec, one, 0, 0, null)) matched += n;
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

export const sift: Sources['sift'] = async ([stack, draft, tray, limit, arrange, openId, width, height, offset, epoch]): Promise<Sieve> => {
  const s = await sifted(stack, draft, epoch, offset);
  const { all, tokens, specs, band, held, failed, kept } = s;
  const committed = s.committed;
  const drafting = tokens.length > committed;
  const facts = corpusFacts(all);
  const reading = openId !== '';

  const table = layoutTable({
    width, height, committed, drafting, items: all, band, openId, arrange, offset, epoch, sizeOf: facts.sizeOf,
  });

  // One mesh per committed token, then the slot (holding the draft when there is one).
  let arriving = all.length;
  const meshes: Mesh[] = specs.map((spec, m) => {
    const pass = arriving - held[m]!;
    const plate = plateOf(spec);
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
    };
    arriving = pass;
    return mesh;
  });
  if (!drafting) {
    meshes.push({
      key: '', n: committed + 1, kind: '', value: '', mark: '', held: 0, pass: kept.length,
      grade: grade(kept.length, kept.length), slot: true, state: 'ok', x: table.meshX[committed]!,
    });
  }

  const inStack = new Set(splitStack(stack));

  // The list: the first `limit` kept, and while reading at least through the open one and some way past it.
  const openAt = reading ? kept.findIndex((c) => c.id === openId) : -1;
  const shown = Math.max(0, Math.floor(Number.isFinite(limit) ? limit : 0), openAt >= 0 ? openAt + 1 + READ_AHEAD : 0);
  const rows = kept.slice(0, shown).map((c) => toRow(c, epoch, offset));

  // The tray: what one mesh of the stack (or the draft) is holding.
  const t = tray.trim();
  const trayAt = t === '' ? -1 : tokens.indexOf(t);
  const trayRows: Row[] = [];
  if (trayAt >= 0) {
    const holding = specs[trayAt]!;
    for (let i = 0; i < all.length && trayRows.length < TRAY; i++) {
      if (band[i] === trayAt) trayRows.push(toRow(all[i]!, epoch, offset, whyHeld(holding, all[i]!, offset)));
    }
  }
  const trayPlate = trayAt >= 0 ? plateOf(specs[trayAt]!) : { kind: '', value: '' };
  const trayHeld = trayAt >= 0 ? held[trayAt]! : 0;

  const cost = kept.reduce((sum, c) => sum + (c.cost ?? 0), 0);
  return {
    ready: true,
    total: all.length,
    kept: kept.length,
    drawn: table.grains.length,
    geo: table.geo,
    meshes,
    grains: table.grains,
    via: sharesOf(kept, 'via', inStack),
    by: sharesOf(kept, 'by', inStack),
    arrange: table.arrange,
    bins: table.bins,
    level: level(reading, kept.length),
    // The rows keep a line for the passage before `quotes` answers, so the list is drawn once.
    quoted: quotedMesh(tokens) !== undefined,
    rows,
    more: kept.length - rows.length,
    tallyTokens: compact(kept.reduce((sum, c) => sum + c.tokens, 0)),
    tallyCost: dollars(cost),
    tallyWorkspaces: new Set(kept.map((c) => c.workspace)).size,
    span: kept.length === 0 ? '' : `${shortWhen(kept[kept.length - 1]!.at, epoch, offset)} – ${shortWhen(kept[0]!.at, epoch, offset)}`,
    // Offer facets of what reaches the draft, not of what it leaves: a half-typed word keeps nothing.
    hints: drafting ? hintsFor(draft, all.filter((_, i) => band[i]! >= committed)) : [],
    trayOf: trayAt >= 0 ? tokens[trayAt]! : '',
    trayKind: trayPlate.kind,
    trayValue: trayPlate.value,
    trayHeld,
    tray: trayRows,
    trayMore: trayHeld - trayRows.length,
    openAt,
    prevId: openAt > 0 ? kept[openAt - 1]!.id : '',
    nextId: openAt >= 0 ? (kept[openAt + 1]?.id ?? '') : (kept[0]?.id ?? ''),
  };
};

// Why each conversation matched: the passage around the hit, for the last text mesh in the stack.
export const quotes: Sources['quotes'] = async ([stack, draft]) => {
  const last = quotedMesh([...splitStack(stack), draft]);
  return last ? quoting(last.value) : [];
};
