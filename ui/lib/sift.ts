// The sift source: one answer per stack, draft and viewport, from memory.
// corpus.ts decides what each mesh holds, table.ts where everything sits; this
// puts the answer together field by field (an extra field fails the resource).
import type { Result, Sources } from '../app.contract.d.ts';
import { quoting, sifted, splitStack, oreOf, type Conversation } from './corpus';
import { describe, markOf, parseMesh, type MeshSpec } from './mesh';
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

export function level(reading: boolean, kept: number): string {
  if (reading) return 'rail';
  if (kept > 24) return 'rows';
  if (kept >= 7) return 'tall';
  return kept >= 1 ? 'slabs' : 'rows';
}

export function pct(count: number, total: number): string {
  if (total === 0 || count === 0) return '0%';
  const p = (100 * count) / total;
  return p < 1 ? '<1%' : `${Math.round(p)}%`;
}

export function toRow(c: Conversation, epoch: number, offset: number): Row {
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
  };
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

/** Facets worth offering while a draft is typed: what it could mean, and how much each would keep. */
export function hintsFor(draft: string, reaching: readonly Conversation[]): Hint[] {
  const needle = draft.trim().toLowerCase();
  if (needle === '' || needle.includes(':')) return [];
  const tally = (kind: string, valueOf: (c: Conversation) => string[], nameOf: (v: string) => string, markFor: (v: string) => string): Hint[] => {
    const counts = new Map<string, number>();
    for (const c of reaching) for (const v of valueOf(c)) counts.set(v, (counts.get(v) ?? 0) + 1);
    return [...counts]
      .filter(([value]) => value.toLowerCase().includes(needle) || nameOf(value).toLowerCase().includes(needle))
      .sort((a, b) => b[1] - a[1])
      .slice(0, 3)
      .map(([value, count]) => ({ token: `${kind}:${value}`, kind, value, mark: markFor(value), count }));
  };
  const same = (v: string) => v, none = () => '';
  const hints = [
    ...tally('ws', (c) => [c.name], same, none),
    ...tally('via', (c) => [c.harness], harnessName, harnessKey),
    ...tally('by', (c) => [c.vendor], (v) => vendorMark(v).name, same),
    ...tally('model', (c) => [c.model], same, none),
    ...tally('tag', (c) => c.tags, same, none),
  ];
  return hints.filter((h) => h.count < reaching.length).slice(0, 8);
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
      state: failed[m] ? 'error' : 'ok',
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
    for (let i = 0; i < all.length && trayRows.length < TRAY; i++) if (band[i] === trayAt) trayRows.push(toRow(all[i]!, epoch, offset));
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
  const tokens = [...splitStack(stack), draft].filter((t) => t.trim() !== '');
  const last = tokens.map(parseMesh).filter((spec) => spec.kind === 'text' && !spec.negate).pop();
  return last ? quoting(last.value) : [];
};
