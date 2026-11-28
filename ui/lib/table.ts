// The sifting table's geometry: the only place a length is decided. The view
// places its columns from these numbers and the grains land on the same ones.
//
// Read left to right: a hopper, one unit per committed mesh plus the slot the
// next mesh will stand in (each unit a bay with its screen at the right edge),
// then the pan. Everything is in pixels from the table's top-left corner; the
// table is the viewport under the bar.
//
// A grain is a 10x10 box placed by its top-left corner and drawn at a scale
// about its centre. Grains always come back in the corpus's order, whatever
// pile they are in: a node that changes place in a list is re-inserted by the
// browser, which ends its transition, and the travel is the point.
import type { Result } from '../app.contract.d.ts';
import { HARNESS_MARKS, vendorMark } from './marks';
import { PERIODS, spanAt, type Period, type Span } from './mesh';
import { shortWhen } from './format';

type Sieve = Result<'sift'>;
export type Geo = Sieve['geo'];
export type Grain = Sieve['grains'][number];
export type Bin = Sieve['bins'][number];

/** The bar above the table. */
export const BAR = 52;
/** Below this the table is not drawn: no grains, no positions. */
export const WIDE = 900;
export const HOPPER = 56;
export const UNIT_MIN = 72;
export const UNIT_MAX = 116;
/** A mesh's strip, at its unit's right edge. */
export const SCREEN = 10;
export const PAD = 28;
export const HEAD = 64;
export const ASSAY_H = 56;
/** Between the assay and the field. */
export const ASSAY_GAP = 8;
export const AXIS_H = 20;
/** Between the field's axis and the list. */
export const LIST_GAP = 12;
export const RAIL_MIN = 240;
export const RAIL_MAX = 320;
export const GRAIN = 10;
/** Past this only the newest are drawn; counts stay exact. */
export const MAX_GRAINS = 2000;
/** The field's pitch is 12 up to this many drawn grains, 8 past it. */
export const DENSE = 900;
export const ROWS_MIN = 2;
export const ROWS_MAX = 8;
/** A bay's floor is this far above the table's bottom; a pile stops this far under `head`. */
export const FLOOR_GAP = 14;
export const PILE_GAP = 40;
/** Workspaces named in the field before the rest are `other`. */
export const WS_NAMED = 12;

export type Arrange = 'when' | 'ws' | 'via' | 'by';
export const ARRANGES: readonly Arrange[] = ['when', 'ws', 'via', 'by'];
export const normaliseArrange = (a: string): Arrange => (ARRANGES as readonly string[]).includes(a) ? a as Arrange : 'when';

const clamp = (lo: number, v: number, hi: number) => Math.min(hi, Math.max(lo, v));
const tenth = (v: number) => Math.round(v * 10) / 10;

/** A grain's size class by where its tokens fall in the corpus: most are small, the heaviest fifth large. */
export function sizer(tokens: readonly number[]): (n: number) => 0 | 1 | 2 {
  const sorted = [...tokens].sort((a, b) => a - b);
  const at = (q: number) => sorted[Math.min(sorted.length - 1, Math.floor(sorted.length * q))] ?? 0;
  const medium = at(0.45), large = at(0.82);
  return (n) => (n >= large ? 2 : n >= medium ? 1 : 0);
}
/** Scale by size class (small, medium, large) at each field pitch. */
export const FIELD_SCALE: Record<number, readonly [number, number, number]> = { 12: [0.4, 0.7, 1], 8: [0.3, 0.45, 0.6] };

/** What the table reads of a conversation. */
export interface Item {
  id: string;
  at: number;
  name: string;
  harness: string;
  vendor: string;
  tokens: number;
  ore: string;
  opening: string;
}

export interface TableInput {
  /** The viewport. */
  width: number;
  height: number;
  /** Committed meshes. */
  committed: number;
  /** A draft is being typed: it is the slot's mesh, and what it holds rests in the slot's bay. */
  drafting: boolean;
  /** The corpus, newest first. Only the first MAX_GRAINS are drawn. */
  items: readonly Item[];
  /** Per item: the index of the mesh that holds it, or the mesh count when it passes them all. */
  band: readonly number[];
  openId: string;
  arrange: string;
  offset: number;
  epoch: number;
  sizeOf: (tokens: number) => 0 | 1 | 2;
}

export interface Table {
  geo: Geo;
  /** Each unit's left edge, committed meshes then the slot. */
  meshX: number[];
  grains: Grain[];
  bins: Bin[];
  arrange: Arrange;
  /** The field's rows and pitch (also when it is folded away for reading). */
  rows: number;
  pitch: number;
  /** How many grains would be drawn on a wide table. */
  drawn: number;
}

// ---- Horizontal -----------------------------------------------------------------

export function unitWidth(width: number, committed: number): number {
  return clamp(UNIT_MIN, Math.floor((0.4 * width - HOPPER) / (committed + 1)), UNIT_MAX);
}

// ---- Strata ----------------------------------------------------------------------

/** One way to bin the drawn grains, finest first among its kind. */
interface Grouping {
  /** Per drawn item, its bin. */
  of: Int32Array;
  bins: { token: string; name: string; label: string; mark: string; count: number }[];
}

function whenGroupings(items: readonly Item[], drawn: number, offset: number): Grouping[] {
  return PERIODS.map((unit: Period) => {
    const byKey = new Map<string, { start: number; index: number[]; span: Span }>();
    for (let i = 0; i < drawn; i++) {
      const span = spanAt(unit, items[i]!.at, offset);
      let bin = byKey.get(span.key);
      if (!bin) byKey.set(span.key, bin = { start: span.start, index: [], span });
      bin.index.push(i);
    }
    const ordered = [...byKey.values()].sort((a, b) => a.start - b.start);
    const of = new Int32Array(drawn);
    let lastMonth = -1, lastYear = -1;
    const bins = ordered.map((bin, b) => {
      for (const i of bin.index) of[i] = b;
      const d = new Date(bin.start);
      const month = d.getUTCFullYear() * 12 + d.getUTCMonth(), year = d.getUTCFullYear();
      // A day or a week goes by its day of the month, and says the month when it turns.
      let label = '';
      if (unit === 'year') label = `${year}`;
      else if (unit === 'quarter') label = year !== lastYear ? `${year}` : '';
      else if (unit === 'month') label = MONTH_SHORT[d.getUTCMonth()]!;
      else label = month !== lastMonth ? `${MONTH_SHORT[d.getUTCMonth()]} ${d.getUTCDate()}` : `${d.getUTCDate()}`;
      lastMonth = month; lastYear = year;
      return { token: `on:${bin.span.key}`, name: bin.span.name, label, mark: '', count: bin.index.length };
    });
    return { of, bins };
  });
}
const MONTH_SHORT = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

const knownHarness = (h: string) => Object.hasOwn(HARNESS_MARKS, h);
export const harnessKey = (h: string) => (knownHarness(h) ? h : 'unknown');
export const harnessName = (h: string) => (knownHarness(h) ? HARNESS_MARKS[h]!.name : h);

function facetGroupings(items: readonly Item[], drawn: number, arrange: Exclude<Arrange, 'when'>): Grouping[] {
  const keyOf = arrange === 'ws' ? (c: Item) => c.name : arrange === 'via' ? (c: Item) => c.harness : (c: Item) => c.vendor;
  const counts = new Map<string, number>();
  for (let i = 0; i < drawn; i++) { const k = keyOf(items[i]!); counts.set(k, (counts.get(k) ?? 0) + 1); }
  const ranked = [...counts].sort((a, b) => b[1] - a[1] || (a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : 0));
  const rankOf = new Map(ranked.map(([k], r) => [k, r]));
  const rankOfItem = new Int32Array(drawn);
  for (let i = 0; i < drawn; i++) rankOfItem[i] = rankOf.get(keyOf(items[i]!))!;

  const describe = (key: string) => arrange === 'ws'
    ? { token: `ws:${key}`, name: key, mark: '' }
    : arrange === 'via'
      ? { token: `via:${key}`, name: harnessName(key), mark: harnessKey(key) }
      : { token: `by:${key}`, name: vendorMark(key).name, mark: key };

  // Every value named, then a bigger and bigger `other` (merging one value alone changes nothing).
  const total = ranked.length;
  const named: number[] = [];
  const first = Math.min(total, arrange === 'ws' ? WS_NAMED : total);
  for (let k = first; k >= 1; k--) if (!(k === total - 1 && first === total)) named.push(k);
  if (total === 0) named.push(0);
  return named.map((k) => {
    const bins = ranked.slice(0, k).map(([key, count]) => ({ ...describe(key), label: '', count }));
    if (k < total) {
      bins.push({ token: '', name: 'other', mark: arrange === 'ws' ? '' : 'unknown', label: '', count: ranked.slice(k).reduce((n, [, c]) => n + c, 0) });
    }
    const of = new Int32Array(drawn);
    for (let i = 0; i < drawn; i++) of[i] = Math.min(rankOfItem[i]!, k);
    return { of, bins };
  });
}

/** A stratum's name is engraved in `Plate`: this wide a letter, with its tracking. */
export const LABEL_CHAR = 7.5;
const LABEL_GAP = 10;

/**
 * Which strata are named, so no name runs into the next. Dates keep their
 * text and give way to each other (one that says a month goes first); a
 * facet's name is cut to the room its stratum has.
 */
export function fitLabels(bins: readonly { x: number; w: number; label: string; mark: string }[], arrange: Arrange, pitch: number): string[] {
  if (arrange !== 'when') {
    return bins.map((b) => {
      const room = Math.floor((b.w + pitch - LABEL_GAP - (b.mark === '' ? 0 : 15)) / LABEL_CHAR);
      if (b.label.length <= room) return b.label;
      return room >= 4 ? `${b.label.slice(0, room - 1)}…` : '';
    });
  }
  // Dates: the ones that say a month go first, the latest of them winning; one
  // that loses, and every other day, goes by its number where there is room.
  const out = bins.map(() => '');
  const taken: [number, number][] = [];
  const place = (i: number, text: string) => {
    const a = bins[i]!.x, z = a + text.length * LABEL_CHAR + LABEL_GAP;
    if (text === '' || !taken.every(([ta, tz]) => z <= ta || a >= tz)) return false;
    taken.push([a, z]);
    out[i] = text;
    return true;
  };
  const lettered = (text: string) => /[a-z]/i.test(text);
  for (let i = bins.length - 1; i >= 0; i--) if (lettered(bins[i]!.label)) place(i, bins[i]!.label);
  for (let i = 0; i < bins.length; i++) {
    if (out[i] !== '') continue;
    const short = bins[i]!.label.replace(/^[a-z]+ /i, '');
    if (!lettered(short)) place(i, short);
  }
  return out;
}

/** Columns a grouping needs at `rows` rows: each bin side by side, one empty column between. */
const columnsAt = (counts: readonly number[], minw: number, rows: number) =>
  counts.reduce((n, c) => n + Math.max(minw, Math.ceil(c / rows)), 0) + Math.max(0, counts.length - 1);

/** The fewest rows (at least ROWS_MIN) at which a grouping fits `avail` columns, or Infinity. */
export function rowsToFit(counts: readonly number[], minw: number, avail: number): number {
  if (counts.length === 0) return ROWS_MIN;
  let hi = Math.max(ROWS_MIN, ...counts);
  if (columnsAt(counts, minw, hi) > avail) return Infinity;
  let lo = ROWS_MIN;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (columnsAt(counts, minw, mid) <= avail) hi = mid; else lo = mid + 1;
  }
  return lo;
}

/**
 * The finest grouping that fits in at most ROWS_MAX rows, at the fewest rows.
 * When none does (more grains than ROWS_MAX rows can hold), the rows grow:
 * the finest grouping within two rows of the fewest any grouping needs.
 */
function choose(groupings: readonly Grouping[], minw: number, avail: number): { pick: number; rows: number } {
  const need = groupings.map((g) => rowsToFit(g.bins.map((b) => b.count), minw, avail));
  const within = need.findIndex((r) => r <= ROWS_MAX);
  if (within >= 0) return { pick: within, rows: need[within]! };
  const least = Math.min(...need);
  if (least === Infinity) {
    // Too narrow for even the coarsest: it runs past the field's right edge.
    const last = groupings.length - 1;
    return { pick: last, rows: Math.max(ROWS_MIN, ...groupings[last]!.bins.map((b) => b.count)) };
  }
  const pick = need.findIndex((r) => r <= least + 2);
  return { pick, rows: need[pick]! };
}

// One answer's groupings are kept: they depend on the corpus, the arrangement
// and the offset only, so typing a mesh never recomputes them.
let memo: { items: readonly Item[]; drawn: number; arrange: Arrange; offset: number; groupings: Grouping[] } | null = null;

function groupingsFor(items: readonly Item[], drawn: number, arrange: Arrange, offset: number): Grouping[] {
  if (memo && memo.items === items && memo.drawn === drawn && memo.arrange === arrange && memo.offset === offset) return memo.groupings;
  const groupings = arrange === 'when' ? whenGroupings(items, drawn, offset) : facetGroupings(items, drawn, arrange);
  memo = { items, drawn, arrange, offset, groupings };
  return groupings;
}

// ---- The layout ---------------------------------------------------------------------

export function layoutTable(input: TableInput): Table {
  const W = input.width, tableH = input.height - BAR;
  const wide = W >= WIDE;
  const reading = input.openId !== '';
  const arrange = normaliseArrange(input.arrange);
  const n = input.committed + 1;
  const meshCount = input.committed + (input.drafting ? 1 : 0);
  const unit = unitWidth(W, input.committed);
  const panX = wide ? HOPPER + n * unit : 0;
  const panW = W - panX;
  const drawn = Math.min(input.items.length, MAX_GRAINS);
  const pitch = drawn <= DENSE ? 12 : 8;

  // The strata: from every drawn grain, so a sift only takes grains out of them.
  const fieldX = panX + PAD;
  const avail = Math.max(1, Math.floor((panW - 2 * PAD) / pitch));
  const minw = arrange === 'when' ? 1 : 2;
  const groupings = groupingsFor(input.items, drawn, arrange, input.offset);
  const { pick, rows } = choose(groupings, minw, avail);
  const grouping = groupings[pick]!;

  const assayY = HEAD;
  const assayH = reading ? 0 : ASSAY_H;
  const fieldY = reading ? HEAD : HEAD + ASSAY_H + ASSAY_GAP;
  const fieldH = reading ? 0 : rows * pitch;
  const axisH = reading ? 0 : AXIS_H;
  const listY = reading ? HEAD : fieldY + fieldH + axisH + LIST_GAP;
  const geo: Geo = {
    wide,
    width: W,
    height: tableH,
    hopper: HOPPER,
    unit,
    screen: SCREEN,
    panX,
    panW,
    pad: PAD,
    head: HEAD,
    assayY,
    assayH,
    fieldY,
    fieldH,
    axisH,
    listY,
    railW: clamp(RAIL_MIN, Math.round(panW * 0.26), RAIL_MAX),
    spineX: panX + 9,
  };
  const meshX = Array.from({ length: n }, (_, m) => (wide ? HOPPER + m * unit : 0));

  // Bins: where each sits, and how much of it is kept.
  const kept = new Int32Array(grouping.bins.length);
  const isKept = (i: number) => input.band[i] === meshCount;
  for (let i = 0; i < drawn; i++) if (isKept(i)) kept[grouping.of[i]!]!++;
  const binCol: number[] = [];
  const binCols: number[] = [];
  let col = 0;
  const bins: Bin[] = grouping.bins.map((b, index) => {
    const cols = Math.max(minw, Math.ceil(b.count / rows));
    binCol.push(col); binCols.push(cols);
    const x = wide ? fieldX + col * pitch : 0, w = wide ? cols * pitch : 0;
    col += cols + 1;
    return {
      token: b.token,
      x,
      w,
      label: arrange === 'when' ? b.label : b.name,
      mark: b.mark,
      kept: kept[index]!,
      total: b.count,
      title: `${b.name} · ${kept[index]!} of ${b.count} kept`,
    };
  });

  const fitted = fitLabels(bins, arrange, pitch);
  bins.forEach((b, i) => { b.label = fitted[i]!; });

  if (!wide) return { geo, meshX, grains: [], bins, arrange, rows, pitch, drawn };

  const grains: Grain[] = new Array(drawn);
  const place = (i: number, cx: number, cy: number, s: number, o: number) => {
    const c = input.items[i]!;
    grains[i] = {
      id: c.id,
      x: tenth(cx - GRAIN / 2),
      y: tenth(cy - GRAIN / 2),
      s,
      o,
      ore: c.ore,
      // Three speeds, fixed per conversation, so a pile lands as a scatter and not as a slab.
      lane: i % 3,
      d: (i % 3) * 60 + (i % 40) * 3,
      label: c.opening === '' ? `${c.name} · ${shortWhen(c.at, input.epoch, input.offset)}` : `${c.name} · ${c.opening.slice(0, 64)}`,
    };
  };

  // Held grains: dust in their unit's bay, from the screen leftwards and the floor up.
  const floor = tableH - FLOOR_GAP, ceiling = HEAD + PILE_GAP;
  const inBay = new Array<number>(n).fill(0);
  for (let i = 0; i < drawn; i++) if (!isKept(i)) inBay[input.band[i]!]!++;
  const dust = inBay.map((count) => {
    for (const [p, s] of [[6, 0.4], [4, 0.3]] as const) {
      const cols = Math.max(1, Math.floor((unit - SCREEN - 12) / p));
      if (floor - Math.ceil(count / cols) * p >= ceiling || p === 4) {
        return { p, s, cols, maxRows: Math.max(1, Math.floor((floor - ceiling) / p)) };
      }
    }
    throw new Error('unreachable');
  });
  const placedInBay = new Array<number>(n).fill(0);

  // Kept grains: the field, each bin from its left column, each column from the floor up, oldest first.
  const placedInBin = new Int32Array(grouping.bins.length);
  const scale = FIELD_SCALE[pitch]!;
  const fieldFloor = fieldY + rows * pitch;

  // The spine, when reading: kept grains down the pan's left gutter, in kept order.
  let keptDrawn = 0;
  for (let i = 0; i < drawn; i++) if (isKept(i)) keptDrawn++;
  const spineTop = HEAD + 16, spineBottom = tableH - 24;
  let spineIndex = 0;

  for (let i = 0; i < drawn; i++) {
    if (isKept(i)) continue;
    const bay = input.band[i]!, d = dust[bay]!;
    const k = placedInBay[bay]!++;
    const right = HOPPER + bay * unit + unit - SCREEN - 6;
    const row = Math.min(Math.floor(k / d.cols), d.maxRows - 1);
    place(i, right - (k % d.cols) * d.p - d.p / 2, floor - row * d.p - d.p / 2, d.s, 0.4);
  }
  if (reading) {
    for (let i = 0; i < drawn; i++) {
      if (!isKept(i)) continue;
      const cy = keptDrawn === 1 ? spineTop : spineTop + ((spineBottom - spineTop) * spineIndex) / (keptDrawn - 1);
      spineIndex++;
      place(i, panX + 14, cy, input.items[i]!.id === input.openId ? 1 : 0.4, 0.9);
    }
  } else {
    for (let i = drawn - 1; i >= 0; i--) {
      if (!isKept(i)) continue;
      const b = grouping.of[i]!;
      const k = placedInBin[b]!++;
      const c = binCol[b]! + Math.floor(k / rows), r = k % rows;
      place(i, fieldX + c * pitch + pitch / 2, fieldFloor - r * pitch - pitch / 2, scale[input.sizeOf(input.items[i]!.tokens)]!, 1);
    }
  }
  return { geo, meshX, grains, bins, arrange, rows, pitch, drawn };
}
