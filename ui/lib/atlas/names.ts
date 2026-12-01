// The names on the sheet: where each place's name stands at a zoom, and which print at the view. Pure: no clock,
// no drawing.
//
// Where (`placeNames`): once a survey, a sheet's size and a zoom, never again for a sift, a draft or a claim. A
// name is placed against every grain at the largest it is ever drawn at that zoom (a kept bead of the costliest
// step and its 1 px Day shadow), kept or held alike, so what the sift keeps cannot move a name. It stands on open
// ground beside its place: clear of every grain by NAME_CLEAR px, of every other name, of the sheet's edge. Its
// leader (a 1 px line to the spot height at the summit, draw.ts) is at most LEADER_MAX px, and the name stands
// within OUTSIDE px of its place's outer contour. A leader crosses no other name, no other leader and no other
// place's first contour; no name stands on another place's ground. The positions round the summit are tried the
// nearest first, the sun's side (upper left) first round each; a name with none that passes does not print at
// this zoom (the gazetteer still names it). Names are placed in sheet px at that zoom (sheet units times px a
// unit), as offsets from the summit, so a pan only moves them with their ground.
//
// Which print (`labelsAt`): at the settled view, every placed name whose summit and whole block are in view and
// clear of the sheet's keys. Zoomed in, the costliest kept grains' titles stand beside them by the same rules.
//
// Which first: every island (a connected piece of the first level's ground) by its largest place, the islands
// largest first; then every other place, the larger first. No quota: the only limit is room. Then the places open
// ground could not hold, largest first, on a clearing: the ground under the name cleared, its grains within reach
// not drawn (whole, never in part), where it hides the fewest of them, at most CLEARING_HIDES.
//
// How: rank sets the size, truth sets the face. A place whose name begins with its workspace (`siftd / pan`) sets
// the workspace as the stamp (capitals, spaced) and the term beneath; any other name is terms both (`lean /
// interop`), set on the term line alone in the telemetry face. The five largest places on the survey are set
// large: the 22 px stamp, or a term-only name's term line at 15 px in `ink`; the rest at 11. Nothing is cut: a
// long term line wraps once, at the break nearest its middle. The spot height's figure ends the term line.
import { monoWidth, sansWidth, stampWidth } from '../type';
import { isPreamble } from '../opening';
import type { Grid as HitGrid } from '../field/grid';
import { COLLAR, toPxX, toPxY, type View } from './view';

/** A name's distance from any grain (px), and from another name. */
export const NAME_CLEAR = 6, NAME_ROOM = 4;
/** The name block: padding inside its 1.5 px (transparent at rest) border, the stamp's line at 11 and at 22, the term line. */
export const BLOCK_PAD_X = 4, BLOCK_PAD_Y = 2, BLOCK_BORDER = 1.5, STAMP_LINE = 12, BIG_LINE = 24, TERM_LINE = 13, LINE_GAP = 1;
/** The large names: this many of the largest places on the survey; a stamp at 22 px spaced 4, or a term line at 15 px on 18. */
export const BIG = 5, BIG_PX = 22, BIG_TRACK = 4, BIG_TERM_PX = 15, BIG_TERM_LINE = 18;
/** A title: Schibsted Grotesk 500 at 12 px on a 15 px line, at most this wide. */
export const TITLE_PX = 12, TITLE_LINE = 15, TITLE_MAX = 230;
/** Titles print zoomed in past this, at most TITLES of them; a title that is a bare command (`/clear`) or a word or two is not one. */
export const TITLE_ZOOM = 3, TITLES = 6;
export const titled = (s: string): boolean => { const t = s.trim(); return t.length >= 12 && !t.startsWith('/') && t.split(/\s+/).length >= 3 && !isPreamble(t); };
/** The sheet's keys stand in its lower left corner (atlas.contract `atlas-keys`): no name prints over them (px, from the box's corner). */
export const KEYS_BOX = { left: 28, bottom: 28, w: 200, h: 26 } as const;
/** A name's reach: within OUTSIDE px of its place's outer contour, its leader at most LEADER_MAX px; the gaps tried are GAP apart. */
export const OUTSIDE = 48, LEADER_MAX = 64, GAP = 4;
/** The room kept round a name's box for a leader (the knockout, draw.ts), and where a drawn leader starts and the shortest drawn. */
export const KNOCK = 2, LEAD_FROM = 4, LEAD_MIN = 6;
/** A term line longer than this (characters, its figure included) wraps to a second line. */
export const TERM_MAX = 28;
/** The widest figure a place's name can read: kept of size with all of it kept (`663/663`), the room every name keeps. */
export const figureRoom = (size: number): string => `${size}/${size}`;
/** The figure a name reads: its size, or under a standing sift or a draft what it keeps of it (`43/663`). */
export const figureOf = (kept: number, size: number, sifted: boolean): string => (sifted ? `${kept}/${size}` : String(size));

/**
 * A clearing hides at most this many grains: those within the largest a grain is drawn of its box, every grain the
 * survey has, kept or held, so a sift moves nothing. A large name over it tries the ordinary setting, and failing
 * that does not print at this zoom. The sketch round's knee on the owner's 21,094 (`reports/atlas-names-sketch.md`).
 */
export const CLEARING_HIDES = 160;

export interface PlaceIn {
  id: number;
  name: string;
  /** Its workspace's name ('' when none holds most of it). */
  workspace: string;
  size: number;
  /** Its summit (the spot height), sheet units. */
  x: number;
  y: number;
  /** Its island (connected first-level ground; a place on none is its own, < 0). */
  island: number;
  token: string;
  on: boolean;
  /** Among the BIG largest on the survey. */
  big: boolean;
}
export interface GrainIn { id: string; title: string; cost: number; x: number; y: number; r: number }

/**
 * The survey's first-level ground on its base grid: each sample's piece (-1 none), whether a piece's contour is
 * drawn, and whose ground each piece is: the place holding the most of its grains (-1 none, or two holding as
 * many). A place's own ground is the piece under its summit and every piece it holds the most of: a place spread
 * over islands (`warmup / ready` on five) may name itself from any of them.
 */
export interface Pieces { x0: number; y0: number; s: number; nx: number; ny: number; label: Int32Array; drawn: Uint8Array; owner?: Int32Array }

/** Each piece's place: the cluster holding the most of the grains whose nearest sample lies on it (-1 none, or a tie). */
export function ownersOf(P: Pieces, x: ArrayLike<number>, y: ArrayLike<number>, cluster: ArrayLike<number>, n: number): Int32Array {
  const count = new Map<number, Map<number, number>>();
  for (let i = 0; i < n; i++) {
    const c = cluster[i]!, q = c >= 0 ? pieceAt(P, x[i]!, y[i]!) : -1;
    if (q < 0) continue;
    const m = count.get(q) ?? new Map<number, number>();
    m.set(c, (m.get(c) ?? 0) + 1);
    count.set(q, m);
  }
  const owner = new Int32Array(P.drawn.length).fill(-1);
  for (const [q, m] of count) {
    let best = -1, most = 0, tie = false;
    for (const [c, k] of m) { if (k > most) { most = k; best = c; tie = false; } else if (k === most) tie = true; }
    if (q < owner.length) owner[q] = tie ? -1 : best;
  }
  return owner;
}

export interface Label {
  key: string;
  kind: string;
  place: number;
  id: string;
  /** The stamp ('' when the name is terms only), the term line's words and their second line ('' for one line). */
  text: string;
  term: string;
  term2: string;
  token: string;
  /** The anchor: the summit (a place) or the grain (a title), sheet units; the block's offset from it (px) and size. */
  x: number;
  y: number;
  dx: number;
  dy: number;
  w: number;
  h: number;
  track: number;
  /** The stamp's size (11 or 22), the term line's (11 or 15). */
  px: number;
  termPx: number;
  tone: string;
  /** The spot height (the place's size), and the room its figure keeps (px): the widest it can read, `size/size`. */
  height: string;
  fw: number;
  on: boolean;
  /** The name stands on a clearing: the grains within its reach (`hides` of them) are not drawn. */
  clearing: boolean;
  hides: number;
}

export type Box = [number, number, number, number];
const overlaps = (a: Box, b: Box, room: number) => a[0] < b[2] + room && b[0] < a[2] + room && a[1] < b[3] + room && b[1] < a[3] + room;

/** A workspace in the stamp's face (ASCII capitals): accents taken off, never a letter dropped; '' when it cannot be set whole. */
const stampOfWorkspace = (w: string): string => {
  const s = w.normalize('NFD').replace(/[̀-ͯ]/g, '').toUpperCase();
  return /^[\x20-\x7e]+$/.test(s) ? s : '';
};

/**
 * A place's name as the sheet sets it, whole. The stamp is used only for a workspace: when the name begins with
 * the place's workspace and ` / `, that workspace is the stamp (ASCII capitals) and the rest the term; any other
 * name is terms throughout and sets no stamp.
 */
export function nameParts(name: string, workspace = ''): { stamp: string; term: string } {
  const clean = name.replace(/\s+/g, ' ').trim();
  if (workspace !== '' && clean.startsWith(`${workspace} / `)) {
    const stamp = stampOfWorkspace(workspace);
    if (stamp !== '') return { stamp, term: clean.slice(workspace.length + 3) };
  }
  return { stamp: '', term: clean };
}
export const stampOf = (name: string, workspace = ''): string => nameParts(name, workspace).stamp;

/**
 * The term line as set, never cut: whole on one line, or when it is longer than TERM_MAX (its figure included)
 * broken once where the two lines come nearest even, a ` / ` before a space before a hyphen or underscore. The
 * figure ends the second line.
 */
export function termLines(term: string, height: string): [string, string] {
  const last = height === '' ? 0 : height.length + 1;
  if (term.length + last <= TERM_MAX) return [term, ''];
  let best: [string, string] = [term, ''], score = Infinity;
  for (let i = 1; i < term.length - 1; i++) {
    const ch = term[i]!;
    let a = '', b = '', rank = -1;
    if (term.startsWith(' / ', i)) { a = term.slice(0, i); b = term.slice(i + 1); rank = 0; }
    else if (ch === ' ' && term[i - 1] !== '/' && term[i + 1] !== '/') { a = term.slice(0, i); b = term.slice(i + 1); rank = 1; }
    else if (ch === '-' || ch === '_') { a = term.slice(0, i + 1); b = term.slice(i + 1); rank = 2; }
    if (rank < 0 || a.trim() === '' || b.trim() === '') continue;
    const s = Math.max(a.length, b.length + last) + 4 * rank;
    if (s < score) { score = s; best = [a, b]; }
  }
  return best;
}

/** The tracking an 11 px stamp is spaced by, by its place's size against the largest (whole px); a long name is never spaced wide. */
export function trackOf(size: number, largest: number, chars = 0): number {
  const share = largest > 0 ? size / largest : 0;
  if (chars > 12) return share >= 0.5 ? 1 : 0;
  return share >= 0.5 ? 3 : share >= 0.2 ? 1 : 0;
}

/** The word space by which a name's figure follows its term: one space of the term line's face at its size (px). */
export const wordSpace = (termPx: number): number => monoWidth(' ', termPx);

/** A name's block: its width and height (border box), counted as the view sets it. */
export function nameBlock(stamp: string, term: string, height: string, track: number, px = 11, termPx = 11, term2 = ''): { w: number; h: number } {
  const line = px === BIG_PX ? BIG_LINE : STAMP_LINE, termLine = termPx > 11 ? BIG_TERM_LINE : TERM_LINE;
  const sw = stamp === '' ? 0 : stampWidth(stamp, px) + track * [...stamp].length;
  const end = (s: string) => (s !== '' ? monoWidth(s, termPx) + wordSpace(termPx) : 0) + monoWidth(height, 11);
  const tw = term2 === '' ? end(term) : Math.max(monoWidth(term, termPx), end(term2));
  const w = Math.ceil(Math.max(sw, tw)) + 2 * (BLOCK_PAD_X + BLOCK_BORDER);
  const h = (stamp === '' ? 0 : line + LINE_GAP) + (term2 === '' ? 0 : termLine + LINE_GAP) + termLine + 2 * (BLOCK_PAD_Y + BLOCK_BORDER);
  return { w, h };
}

/** A title whole on one line when it is at most this wide (px); else whole on two lines of TITLE_MAX. */
export const TITLE_WIDE = 360;

/**
 * The settings a title may take: whole on one line (at most TITLE_WIDE), or whole on two lines of at most
 * TITLE_MAX. Whole or not at all (A14): a title that fits neither is not printed, so none ends mid-phrase. Each is
 * its lines ('\n' between) and its block's size.
 */
export function titleSettings(s: string): { text: string; w: number; h: number }[] {
  const clean = s.replace(/\s+/g, ' ').trim();
  const width = (t: string) => sansWidth(t, TITLE_PX, 500);
  const set = (lines: string[]) => ({ text: lines.join('\n'), w: Math.ceil(Math.max(...lines.map(width))) + 2 * BLOCK_PAD_Y, h: lines.length * TITLE_LINE + 2 * BLOCK_PAD_Y });
  const out: { text: string; w: number; h: number }[] = [];
  if (clean === '') return out;
  if (width(clean) <= TITLE_WIDE) out.push(set([clean]));
  const lines: string[] = [];
  for (const w of clean.split(' ')) {
    const last = lines.length - 1;
    if (last >= 0 && width(`${lines[last]} ${w}`) <= TITLE_MAX) lines[last] = `${lines[last]} ${w}`;
    else if (width(w) <= TITLE_MAX && lines.length < 2) lines.push(w);
    else return out;
  }
  if (lines.length === 2) out.push(set(lines));
  return out;
}

// ---- Room: the boxes and leaders placed so far, and the tests a new one must pass --------------------------

/** A leader as drawn (draw.ts): from LEAD_FROM px out of its anchor to the nearest point of its box; null when that is under LEAD_MIN. */
export function leaderOf(sx: number, sy: number, b: Box): [number, number, number, number] | null {
  const ex = Math.max(b[0], Math.min(b[2], sx)), ey = Math.max(b[1], Math.min(b[3], sy));
  const d = Math.hypot(ex - sx, ey - sy);
  if (d < LEAD_MIN) return null;
  return [sx + ((ex - sx) / d) * LEAD_FROM, sy + ((ey - sy) / d) * LEAD_FROM, ex, ey];
}

const side = (ax: number, ay: number, bx: number, by: number, cx: number, cy: number) => Math.sign((bx - ax) * (cy - ay) - (by - ay) * (cx - ax));
/** Whether two segments cross (touching at an end counts). */
export function segmentsCross(p: readonly number[], q: readonly number[]): boolean {
  const d1 = side(q[0]!, q[1]!, q[2]!, q[3]!, p[0]!, p[1]!), d2 = side(q[0]!, q[1]!, q[2]!, q[3]!, p[2]!, p[3]!);
  const d3 = side(p[0]!, p[1]!, p[2]!, p[3]!, q[0]!, q[1]!), d4 = side(p[0]!, p[1]!, p[2]!, p[3]!, q[2]!, q[3]!);
  if (d1 * d2 > 0 || d3 * d4 > 0) return false;
  if (d1 === 0 && d2 === 0) return Math.max(p[0]!, p[2]!) >= Math.min(q[0]!, q[2]!) && Math.max(q[0]!, q[2]!) >= Math.min(p[0]!, p[2]!) && Math.max(p[1]!, p[3]!) >= Math.min(q[1]!, q[3]!) && Math.max(q[1]!, q[3]!) >= Math.min(p[1]!, p[3]!);
  return true;
}
/** Whether a segment passes through a box (Liang-Barsky). */
export function segmentInBox(s: readonly number[], b: Box): boolean {
  const ax = s[0]!, ay = s[1]!, bx = s[2]!, by = s[3]!;
  // Wholly to one side of the box: out at once (most pairs are).
  if ((ax < b[0] && bx < b[0]) || (ax > b[2] && bx > b[2]) || (ay < b[1] && by < b[1]) || (ay > b[3] && by > b[3])) return false;
  let t0 = 0, t1 = 1;
  const dx = bx - ax, dy = by - ay;
  const clip = (p: number, q: number): boolean => {
    if (p === 0) return q >= 0;
    const r = q / p;
    if (p < 0) { if (r > t1) return false; if (r > t0) t0 = r; } else { if (r < t0) return false; if (r < t1) t1 = r; }
    return true;
  };
  return clip(-dx, ax - b[0]) && clip(dx, b[2] - ax) && clip(-dy, ay - b[1]) && clip(dy, b[3] - ay) && t0 <= t1;
}

class Room {
  boxes: Box[] = [];
  /** Each box grown by KNOCK (the room a leader keeps from it). */
  grown: Box[] = [];
  leaders: number[][] = [];
  /** A box and its leader stand clear of every box and leader placed: names NAME_ROOM apart, a leader KNOCK clear of a box. */
  clear(b: Box, lead: number[] | null): boolean {
    for (const q of this.boxes) if (overlaps(b, q, NAME_ROOM)) return false;
    if (this.leaders.length > 0) {
      const grown: Box = [b[0] - KNOCK, b[1] - KNOCK, b[2] + KNOCK, b[3] + KNOCK];
      for (const l of this.leaders) if (segmentInBox(l, grown)) return false;
    }
    if (lead) {
      for (const q of this.grown) if (segmentInBox(lead, q)) return false;
      for (const l of this.leaders) if (segmentsCross(lead, l)) return false;
    }
    return true;
  }
  take(b: Box, lead: number[] | null) { this.boxes.push(b); this.grown.push([b[0] - KNOCK, b[1] - KNOCK, b[2] + KNOCK, b[3] + KNOCK]); if (lead) this.leaders.push(lead); }
}

/** The occupancy's rows (px): a grain is counted up to a row nearer across, never nearer along. */
export const ROW = 2;
/** An occupancy's rows are indexed by about this many buckets across its grains, each at least BUCKET_MIN px wide. */
const BUCKETS = 64, BUCKET_MIN = 8;

/**
 * The grains' indices in order of x (ties by index), made once for each array of xs (a survey's hit grid does not
 * change once made). An Occupancy files a row's grains in this order, and a grain's px (x times a positive scale
 * plus an offset, then as a 32-bit float) never decreases as x increases, so every row comes out sorted with no
 * sort, the same values in the same order as sorting them.
 */
const byX = new WeakMap<object, Int32Array>();
function xOrder(xs: ArrayLike<number>, n: number): Int32Array {
  const hit = byX.get(xs as object);
  if (hit && hit.length === n) return hit;
  const order = new Int32Array(n);
  for (let i = 0; i < n; i++) order[i] = i;
  order.sort((p, q) => xs[p]! - xs[q]! || p - q);
  byX.set(xs as object, order);
  return order;
}

/**
 * Where the grains lie in a frame of px (origin ox, oy; h tall): each grain's centre filed by its row of ROW px,
 * each row's x sorted. Whether a box grown by `reach` px holds any grain is a binary search a row it spans: the
 * cost is the grains, not the frame's area, so a deep zoom's whole sheet is as cheap as the view.
 */
export class Occupancy {
  readonly rows: number;
  private readonly start: Int32Array;
  private readonly x: Float32Array;
  constructor(readonly ox: number, readonly oy: number, h: number, xs: ArrayLike<number>, ys: ArrayLike<number>, n: number, scale: number, offX = 0, offY = 0) {
    this.rows = Math.max(1, Math.ceil(h / ROW));
    const row = new Int32Array(n), start = new Int32Array(this.rows + 1);
    for (let i = 0; i < n; i++) {
      const r = Math.floor((ys[i]! * scale + offY - oy) / ROW);
      row[i] = r >= 0 && r < this.rows ? r : -1;
      if (row[i]! >= 0) start[r + 1]!++;
    }
    for (let r = 0; r < this.rows; r++) start[r + 1]! += start[r]!;
    const fill = start.slice(0, this.rows), x = new Float32Array(start[this.rows]!);
    // In order of x, so each row is filed sorted (`xOrder`); a scale that is not positive is sorted as before.
    if (scale > 0) {
      const order = xOrder(xs, n);
      for (let j = 0; j < n; j++) { const i = order[j]!; if (row[i]! >= 0) x[fill[row[i]!]!++] = xs[i]! * scale + offX - ox; }
    } else {
      for (let i = 0; i < n; i++) if (row[i]! >= 0) x[fill[row[i]!]!++] = xs[i]! * scale + offX - ox;
      for (let r = 0; r < this.rows; r++) if (start[r + 1]! - start[r]! > 1) x.subarray(start[r]!, start[r + 1]!).sort();
    }
    this.start = start; this.x = x;
    // Each row's grains by bucket of `bw` whole px from `base` (about BUCKETS of them across the grains): `at[r *
    // (cols + 1) + q]` is the first of row r at or past base + q bw. A grain at or past a value v lies at or past the
    // bucket of floor(v) and before the next, so a search a row is a search of one bucket. Only while the index is
    // no larger than a few times the grains (a deep zoom's tall frame searches whole rows, as before).
    let lo = Infinity, hi = -Infinity;
    for (let r = 0; r < this.rows; r++) if (start[r + 1]! > start[r]!) { lo = Math.min(lo, x[start[r]!]!); hi = Math.max(hi, x[start[r + 1]! - 1]!); }
    this.base = lo <= hi ? Math.floor(lo) : 0;
    this.bw = Math.max(BUCKET_MIN, Math.ceil((lo <= hi ? Math.floor(hi) - this.base + 1 : 1) / BUCKETS));
    this.cols = lo <= hi ? Math.floor((Math.floor(hi) - this.base) / this.bw) + 1 : 0;
    this.indexed = this.cols > 0 && this.rows * (this.cols + 1) <= 4 * n;
    const W = this.cols + 1, at = (this.at = new Int32Array(this.indexed ? this.rows * W : 0));
    for (let r = 0; this.indexed && r < this.rows; r++) {
      let j = start[r]!;
      const end = start[r + 1]!;
      for (let q = 0; q < W; q++) { const edge = this.base + q * this.bw; while (j < end && x[j]! < edge) j++; at[r * W + q] = j; }
    }
  }
  private readonly base: number;
  private readonly bw: number;
  private readonly cols: number;
  private readonly at: Int32Array;
  private readonly indexed: boolean;
  /** The first grain of row r (its grains s0 to s1) at or past v (`past` false), or past v (`past` true): s1 if none. */
  private first(r: number, s0: number, s1: number, v: number, past: boolean): number {
    const x = this.x;
    let a = s0, z = s1;
    if (this.indexed) {
      const q = Math.floor((Math.floor(v) - this.base) / this.bw);
      if (q < 0) return s0;
      if (q >= this.cols) return s1;
      const W = this.cols + 1;
      a = this.at[r * W + q]!; z = this.at[r * W + q + 1]!;
    }
    if (past) while (a < z) { const m = (a + z) >> 1; if (x[m]! <= v) a = m + 1; else z = m; }
    else while (a < z) { const m = (a + z) >> 1; if (x[m]! < v) a = m + 1; else z = m; }
    return a;
  }
  /** Whether a box (frame px) grown by `reach` px holds a grain. */
  any(b: Box, reach: number): boolean {
    const r0 = Math.max(0, Math.floor((b[1] - reach - this.oy) / ROW)), r1 = Math.min(this.rows - 1, Math.floor((b[3] + reach - this.oy) / ROW));
    const lo = b[0] - reach - this.ox, hi = b[2] + reach - this.ox, x = this.x, start = this.start;
    for (let r = r0; r <= r1; r++) {
      const s0 = start[r]!, s1 = start[r + 1]!;
      if (s0 === s1 || x[s1 - 1]! < lo || x[s0]! > hi) continue;
      // The first grain at or past lo: inside the box if it is not past hi.
      const a = this.first(r, s0, s1, lo, false);
      if (a < s1 && x[a]! <= hi) return true;
    }
    return false;
  }
  /** How many grains a box (frame px) grown by `reach` px holds; counting stops once it reaches `stop`. */
  count(b: Box, reach: number, stop = Infinity): number {
    const r0 = Math.max(0, Math.floor((b[1] - reach - this.oy) / ROW)), r1 = Math.min(this.rows - 1, Math.floor((b[3] + reach - this.oy) / ROW));
    const lo = b[0] - reach - this.ox, hi = b[2] + reach - this.ox, x = this.x, start = this.start;
    let n = 0;
    for (let r = r0; r <= r1; r++) {
      const s0 = start[r]!, s1 = start[r + 1]!;
      if (s0 === s1 || x[s1 - 1]! < lo || x[s0]! > hi) continue;
      n += this.first(r, s0, s1, hi, true) - this.first(r, s0, s1, lo, false);
      if (n >= stop) return n;
    }
    return n;
  }
}

/**
 * The grains counted on a coarse grid over a frame (cells of at least CENSUS px, about 40,000 of them whatever
 * the zoom), summed: how many grains lie in the cells wholly inside a box is four reads, and never more than the
 * Occupancy's exact count. A clearing's search asks it first, to pass over a position that cannot hide fewer.
 */
export const CENSUS = 4;
export class Census {
  private readonly c: number;
  private readonly nx: number;
  private readonly ny: number;
  private readonly sum: Int32Array;
  constructor(readonly ox: number, readonly oy: number, w: number, h: number, xs: ArrayLike<number>, ys: ArrayLike<number>, n: number, scale: number, offX = 0, offY = 0) {
    const c = (this.c = Math.max(CENSUS, Math.ceil(Math.sqrt((w * h) / 40000))));
    const nx = (this.nx = Math.max(1, Math.ceil(w / c))), ny = (this.ny = Math.max(1, Math.ceil(h / c))), W = nx + 1;
    const sum = (this.sum = new Int32Array(W * (ny + 1)));
    for (let i = 0; i < n; i++) {
      const cx = Math.floor((xs[i]! * scale + offX - ox) / c), cy = Math.floor((ys[i]! * scale + offY - oy) / c);
      if (cx >= 0 && cy >= 0 && cx < nx && cy < ny) sum[(cy + 1) * W + cx + 1]!++;
    }
    // Summed by rows: each cell the one above it plus its own row's run so far (the same whole numbers).
    for (let j = 1; j <= ny; j++) {
      let run = 0;
      for (let i = 1; i <= nx; i++) { run += sum[j * W + i]!; sum[j * W + i] = sum[(j - 1) * W + i]! + run; }
    }
  }
  /** At least how many grains a box (frame px) grown by `reach` holds: those in the cells wholly inside it. */
  atLeast(b: Box, reach: number): number {
    const c = this.c;
    const i0 = Math.max(0, Math.ceil((b[0] - reach - this.ox) / c)), i1 = Math.min(this.nx, Math.floor((b[2] + reach - this.ox) / c));
    const j0 = Math.max(0, Math.ceil((b[1] - reach - this.oy) / c)), j1 = Math.min(this.ny, Math.floor((b[3] + reach - this.oy) / c));
    if (i1 <= i0 || j1 <= j0) return 0;
    const W = this.nx + 1, s = this.sum;
    return s[j1 * W + i1]! - s[j0 * W + i1]! - s[j1 * W + i0]! + s[j0 * W + i0]!;
  }
}

/**
 * An Occupancy or a Census made for the same grains and the same frame as one of the last two is that one (both are
 * read only once made): the view's own chance and a held place's name ask for the view's twice a settle.
 */
const occs: { args: readonly unknown[]; occ: Occupancy }[] = [], censuses: { args: readonly unknown[]; census: Census }[] = [];
const sameArgs = (p: readonly unknown[], q: readonly unknown[]) => p.length === q.length && p.every((v, i) => v === q[i]);
function occupancyOf(...args: ConstructorParameters<typeof Occupancy>): Occupancy {
  const hit = occs.find((e) => sameArgs(e.args, args));
  if (hit) return hit.occ;
  const occ = new Occupancy(...args);
  occs.push({ args, occ });
  if (occs.length > 2) occs.shift();
  return occ;
}
function censusOf(...args: ConstructorParameters<typeof Census>): Census {
  const hit = censuses.find((e) => sameArgs(e.args, args));
  if (hit) return hit.census;
  const census = new Census(...args);
  censuses.push({ args, census });
  if (censuses.length > 2) censuses.shift();
  return census;
}

/** The grains of a hit grid (every one it holds), for an Occupancy. */
const allOf = (g: HitGrid) => ({ xs: g.x, ys: g.y, n: Math.min(g.x.length, g.y.length) });

/** The piece of first-level ground under a sheet point (its nearest sample), -1 none. */
export function pieceAt(P: Pieces, x: number, y: number): number {
  const i = Math.round((x - P.x0) / P.s), j = Math.round((y - P.y0) / P.s);
  return i < 0 || j < 0 || i >= P.nx || j >= P.ny ? -1 : P.label[j * P.nx + i]!;
}

/** The compass round an anchor, the sun's side (upper left) first: unit steps across and down. */
const COMPASS: readonly (readonly [number, number])[] = [[-1, -1], [0, -1], [-1, 0], [1, -1], [-1, 1], [1, 0], [0, 1], [1, 1]];
/** A title reads best beside its grain: right first, then left, then the rest of the compass. */
const TITLE_COMPASS: readonly (readonly [number, number])[] = [[1, 0], [-1, 0], [1, -1], [-1, -1], [1, 1], [-1, 1], [0, -1], [0, 1]];

/**
 * The positions a block of w by h may take round an anchor (sx, sy), nearest first: its nearest edge or corner
 * GAP, 2 GAP, … LEADER_MAX px off, round the compass at each and then at every bearing between, each handed to
 * `visit` until it answers true. Every position is handed in the one box, rewritten for the next: a visit that
 * keeps a position copies it.
 */
function around(sx: number, sy: number, w: number, h: number, compass: typeof COMPASS, visit: (b: Box) => boolean, between = true): void {
  const b: Box = [0, 0, 0, 0];
  const at = (x0: number, y0: number): boolean => { b[0] = x0; b[1] = y0; b[2] = x0 + w; b[3] = y0 + h; return visit(b); };
  // Above or below, the block centred on the anchor or slid to bring either end over it; beside, centred or slid
  // to either edge's line. The leader's length is the same for each.
  const a0 = w / 2, a1 = Math.min(w / 2, 12), a2 = Math.max(w / 2, w - 12), d0 = h / 2, d1 = Math.min(h / 2, 6), d2 = Math.max(h / 2, h - 6);
  for (let g = GAP; g <= LEADER_MAX; g += GAP) {
    for (let c = 0; c < compass.length; c++) {
      const ux = compass[c]![0], uy = compass[c]![1];
      if (ux === 0) {
        const y0 = Math.round(uy < 0 ? sy - g - h : sy + g);
        if (at(Math.round(sx - a0), y0) || at(Math.round(sx - a1), y0) || at(Math.round(sx - a2), y0)) return;
      } else if (uy === 0) {
        const x0 = Math.round(ux < 0 ? sx - g - w : sx + g);
        if (at(x0, Math.round(sy - d0)) || at(x0, Math.round(sy - d1)) || at(x0, Math.round(sy - d2))) return;
      } else {
        const o = g / Math.SQRT2;
        if (at(Math.round(ux < 0 ? sx - o - w : sx + o), Math.round(uy < 0 ? sy - o - h : sy + o))) return;
      }
    }
    // Between the compass's points: in each quarter the block's corner g px off at every bearing, about GAP px
    // apart along the arc (`ARCS`). Open ground at 35 degrees off the summit is as open as at 45 (the eight points
    // alone left the largest place's own open water untried).
    if (!between) continue;
    const arc = ARCS[g / GAP - 1]!;
    for (let c = 0; c < compass.length; c++) {
      const ux = compass[c]![0], uy = compass[c]![1];
      if (ux === 0 || uy === 0) continue;
      for (let i = 0; i < arc.length; i += 2) {
        const dx = arc[i]!, dy = arc[i + 1]!;
        if (at(Math.round(ux < 0 ? sx - dx - w : sx + dx), Math.round(uy < 0 ? sy - dy - h : sy + dy))) return;
      }
    }
  }
}
/**
 * The bearings between the compass's points at each gap (GAP, 2 GAP, … LEADER_MAX), as the corner's offsets
 * (g cos t, g sin t) in order, the quarter's middle left out: the same for every anchor, so worked out once.
 */
const ARCS: Float64Array[] = [];
for (let g = GAP; g <= LEADER_MAX; g += GAP) {
  const steps = Math.round((Math.PI / 2) * (g / GAP)), arc: number[] = [];
  for (let i = 1; i < steps; i++) {
    if (2 * i === steps) continue;
    const t = (i / steps) * (Math.PI / 2);
    arc.push(g * Math.cos(t), g * Math.sin(t));
  }
  ARCS.push(Float64Array.from(arc));
}
/**
 * The nearest position round an anchor that `cheap` and then `ok` pass, or null. The leader is made only for a
 * position `cheap` passes (`ok` is the costly half).
 */
function seek(sx: number, sy: number, w: number, h: number, compass: typeof COMPASS, cheap: (b: Box) => boolean, ok: (b: Box, lead: number[] | null) => boolean): Box | null {
  let found: Box | null = null;
  around(sx, sy, w, h, compass, (b) => (cheap(b) && ok(b, leaderOf(sx, sy, b)) ? ((found = [b[0], b[1], b[2], b[3]]), true) : false));
  return found;
}
/**
 * Of the positions round an anchor inside `frame` that `ok` passes, the one whose box holds the fewest grains
 * within `reach`, `cap` at most (the nearest of equals), and that count. A count stops once it reaches the least
 * so far (or passes the cap), the census passing over a position first that cannot do better, and `ok` (the
 * costly tests) is asked only of a position that would be the new least.
 */
function seekLeast(sx: number, sy: number, w: number, h: number, occ: Occupancy, census: Census, reach: number, cap: number, frame: (b: Box) => boolean, ok: (b: Box, lead: number[] | null) => boolean): { at: Box; hides: number } | null {
  const best = { at: null as Box | null, hides: cap + 1 };
  // The compass's eight points only: a clearing is the fallback, and every bearing would cost it four times over.
  around(sx, sy, w, h, COMPASS, (b) => {
    if (!frame(b) || census.atLeast(b, reach) >= best.hides) return false;
    const n = occ.count(b, reach, best.hides);
    if (n < best.hides && ok(b, leaderOf(sx, sy, b))) { best.at = [b[0], b[1], b[2], b[3]]; best.hides = n; }
    return best.hides === 0;
  }, false);
  return best.at ? { at: best.at, hides: best.hides } : null;
}

/** The ground test's columns and rows of samples, reused from one box to the next. */
const COLS = new Int32Array(256), ROWS = new Int32Array(256);

/** Where a placement works: px are sheet units times k, plus (ox, oy); a block stays inside x0 to x1, y0 to y1 (px). */
interface Frame { k: number; ox: number; oy: number; x0: number; y0: number; x1: number; y1: number }
/**
 * What a placement stands against: the grains in the frame's px, a grain's largest drawn reach (`foot`) and a
 * clearing's (`veil`), the most a clearing may hide, the ground's pieces, the survey's largest place, and every
 * place (whose triangles no clearing covers).
 */
interface Against { occ: Occupancy; xs: ArrayLike<number>; ys: ArrayLike<number>; n: number; foot: number; veil: number; cap: number; pieces: Pieces | null; largest: number; all: readonly PlaceIn[]; forbid?: (b: Box) => boolean }

/**
 * Where every place's name stands at a zoom of `k` px a sheet unit: placed in sheet px (sheet units times k),
 * inside `bound` (sheet units) and clear of `keys` (sheet px, or null), against every grain in `grains` grown by
 * `foot` px (the largest a grain is drawn at this zoom). Offsets are from the summit at (round(x k), round(y k)).
 * Pure in its arguments: the same survey, size and zoom place the same names.
 */
export function placeNames(k: number, bound: Box, places: readonly PlaceIn[], grains: HitGrid, foot: number, pieces: Pieces | null, keys: Box | null = null, veil = 2, cap = CLEARING_HIDES): Label[] {
  const room = new Room();
  if (keys) room.take(keys, null);
  const f: Frame = { k, ox: 0, oy: 0, x0: bound[0] * k + 3, y0: bound[1] * k + 3, x1: bound[2] * k - 3, y1: bound[3] * k - 3 };
  const reach = foot + NAME_CLEAR;
  const { xs, ys, n } = allOf(grains);
  const occ = new Occupancy(0, f.y0 - reach - 1, f.y1 - f.y0 + 2 * reach + 2, xs, ys, n, k);
  const largest = places.reduce((m, p) => Math.max(m, p.size), 0);
  return placeIn(f, places, { occ, xs, ys, n, foot, veil, cap, pieces, largest, all: places }, room);
}

/**
 * Names for `places` in a frame, round the room already taken (and taking what they use). Open ground first:
 * every island by its largest place, the islands largest first, then every other place, the larger first. Then
 * the largest places left, largest first, each on a clearing where it hides the fewest grains (those whose centre
 * is within `veil` px of its box: draw-sizes.ts `veilOf`), at most `cap`, by the same reach, room and ground; a
 * clearing covers no place's triangle.
 */
function placeIn(f: Frame, places: readonly PlaceIn[], A: Against, room: Room): Label[] {
  const { k } = f, { occ, pieces, largest } = A;
  const reach = A.foot + NAME_CLEAR;
  const byIsland = new Map<number, PlaceIn[]>();
  for (const p of places) { const l = byIsland.get(p.island); if (l) l.push(p); else byIsland.set(p.island, [p]); }
  const islands = [...byIsland.values()].map((ps) => [...ps].sort((p, q) => q.size - p.size || p.id - q.id))
    .sort((a, b) => b.reduce((n, p) => n + p.size, 0) - a.reduce((n, p) => n + p.size, 0) || a[0]!.id - b[0]!.id);
  const first = islands.map((ps) => ps[0]!);
  const firsts = new Set(first);
  const rest = places.filter((p) => !firsts.has(p)).sort((p, q) => q.size - p.size || p.id - q.id);
  const out: Label[] = [];
  const inFrame = (b: Box) => b[0] >= f.x0 && b[1] >= f.y0 && b[2] <= f.x1 && b[3] <= f.y1;
  // A place as the sheet sets it at this zoom: its summit in px, its name's parts, and the ground its name may take.
  const setting = (p: PlaceIn) => {
    const { stamp, term } = nameParts(p.name, p.workspace);
    if (stamp === '' && term === '') return null;
    const sx = Math.round(p.x * k + f.ox), sy = Math.round(p.y * k + f.oy);
    if (sx < f.x0 || sx > f.x1 || sy < f.y0 || sy > f.y1) return null;
    const own = pieces ? pieceAt(pieces, p.x, p.y) : -1;
    // Room for the widest figure the name can ever read (`size/size`, under a sift that keeps it all), so a sift
    // that turns the spot height into kept of size moves nothing and changes no box.
    const height = String(p.size), widest = figureRoom(p.size);
    const [t1, t2] = termLines(term, widest);
    // Ground: no sample of the box on another place's drawn ground; along the leader none either, and no more
    // than OUTSIDE px of it off the place's own. Its own is the piece under its summit and every piece it holds
    // the most of (its outlying islands), not only the first.
    const mine = (q: number) => q === own || (pieces?.owner !== undefined && pieces.owner[q] === p.id);
    // Each piece once: whether it is another place's drawn ground (made the first time the ground is asked).
    let other: Uint8Array | null = null;
    const otherOf = (P: Pieces): Uint8Array => {
      if (other) return other;
      other = new Uint8Array(P.drawn.length);
      for (let q = 0; q < P.drawn.length; q++) other[q] = !mine(q) && P.drawn[q] === 1 ? 1 : 0;
      return other;
    };
    const groundOk = (b: Box, lead: number[] | null): boolean => {
      if (!pieces) return true;
      const P = pieces, off = otherOf(P);
      const isOther = (q: number) => q >= 0 && (q < off.length ? off[q] === 1 : !mine(q) && P.drawn[q] === 1);
      const step = Math.max(4, Math.min(10, P.s * k));
      const nx = Math.ceil((b[2] - b[0]) / step), ny = Math.ceil((b[3] - b[1]) / step);
      // The box's samples by column and row of the pieces' grid (`pieceAt`'s, each worked out once; -1 off it).
      const cols = nx + 1 <= COLS.length ? COLS : new Int32Array(nx + 1), rows = ny + 1 <= ROWS.length ? ROWS : new Int32Array(ny + 1);
      for (let i = 0; i <= nx; i++) { const c = Math.round(((b[0] + ((b[2] - b[0]) * i) / nx - f.ox) / k - P.x0) / P.s); cols[i] = c >= 0 && c < P.nx ? c : -1; }
      for (let j = 0; j <= ny; j++) { const r = Math.round(((b[1] + ((b[3] - b[1]) * j) / ny - f.oy) / k - P.y0) / P.s); rows[j] = r >= 0 && r < P.ny ? r : -1; }
      for (let j = 0; j <= ny; j++) {
        const r = rows[j]!;
        if (r < 0) continue;
        for (let i = 0; i <= nx; i++) if (cols[i]! >= 0 && isOther(P.label[r * P.nx + cols[i]!]!)) return false;
      }
      if (!lead) return true;
      const len = Math.hypot(lead[2]! - sx, lead[3]! - sy), n = Math.max(2, Math.ceil(len / Math.max(1, Math.min(4, (P.s * k) / 2))));
      let lastOwn = 0;
      for (let i = 0; i <= n; i++) {
        const u = i / n, q = pieceAt(P, (sx + (lead[2]! - sx) * u - f.ox) / k, (sy + (lead[3]! - sy) * u - f.oy) / k);
        if (isOther(q)) return false;
        if (q >= 0 && mine(q)) lastOwn = u;
      }
      return own < 0 || (1 - lastOwn) * len <= OUTSIDE;
    };
    // Rank sets the size, truth sets the face: a large place tries its large setting first, then the ordinary one.
    const sizes: [number, number][] = p.big ? (stamp !== '' ? [[BIG_PX, 11], [11, 11]] : [[11, BIG_TERM_PX], [11, 11]]) : [[11, 11]];
    return { stamp, sx, sy, height, widest, t1, t2, groundOk, sizes };
  };
  const labelOf = (p: PlaceIn, s: NonNullable<ReturnType<typeof setting>>, at: Box, px: number, termPx: number, track: number, w: number, h: number): Label => ({
    key: `p${p.id}`, kind: 'place', place: p.id, id: '', text: s.stamp, term: s.t1, term2: s.t2, token: p.token, x: p.x, y: p.y,
    dx: at[0] - s.sx, dy: at[1] - s.sy, w, h, track, px, termPx,
    tone: termPx > 11 ? 'ink' : p.size / Math.max(1, largest) >= 0.2 ? 'ink' : 'ink.soft', height: s.height, fw: Math.ceil(monoWidth(s.widest, 11)), on: p.on, clearing: false, hides: 0,
  });
  const named = new Set<number>();
  // The census passes over a position whose cells already hold a grain (four reads) before the exact test.
  const census = censusOf(f.x0, f.y0, f.x1 - f.x0, f.y1 - f.y0, A.xs, A.ys, A.n, k, f.ox, f.oy);
  for (const p of [...first, ...rest]) {
    const s = setting(p);
    if (!s) continue;
    for (const [px, termPx] of s.sizes) {
      const track = px === BIG_PX ? BIG_TRACK : trackOf(p.size, largest, s.stamp.length);
      const b = nameBlock(s.stamp, s.t1, s.widest, track, px, termPx, s.t2);
      const at = seek(s.sx, s.sy, b.w, b.h, COMPASS, (box) => box[0] >= f.x0 && box[1] >= f.y0 && box[2] <= f.x1 && box[3] <= f.y1 && census.atLeast(box, reach) === 0 && !occ.any(box, reach), (box, lead) => room.clear(box, lead) && s.groundOk(box, lead));
      if (!at) continue;
      room.take(at, leaderOf(s.sx, s.sy, at));
      out.push(labelOf(p, s, at, px, termPx, track, b.w, b.h));
      named.add(p.id);
      break;
    }
  }

  // ---- Clearings: the largest places open ground could not name -------------------------------------------
  // No clearing covers a triangle (its 5 px and halo, and a px more): its own may stand as near as a name stands
  // to it unled (4 px), another's no nearer than 5. Only the triangles a block round (sx, sy) could reach are asked.
  const tops = A.all.map((p) => [Math.round(p.x * k + f.ox), Math.round(p.y * k + f.oy)] as const);
  // The triangles any position of a w by h block round (sx, sy) can reach, and whether a box covers none of them.
  const bareOf = (sx: number, sy: number, w: number, h: number) => {
    const near = tops.filter(([x, y]) => Math.abs(x - sx) <= LEADER_MAX + w + 6 && Math.abs(y - sy) <= LEADER_MAX + h + 6);
    return (b: Box) => {
      for (const [x, y] of near) {
        const m = x === sx && y === sy ? 4 : 5;
        if (x > b[0] - m && x < b[2] + m && y > b[1] - m && y < b[3] + m) return false;
      }
      return true;
    };
  };
  for (const p of [...places].sort((p, q) => q.size - p.size || p.id - q.id)) {
    if (named.has(p.id)) continue;
    const s = setting(p);
    if (!s) continue;
    for (const [px, termPx] of s.sizes) {
      const track = px === BIG_PX ? BIG_TRACK : trackOf(p.size, largest, s.stamp.length);
      const b = nameBlock(s.stamp, s.t1, s.widest, track, px, termPx, s.t2);
      const bare = bareOf(s.sx, s.sy, b.w, b.h);
      const best = seekLeast(s.sx, s.sy, b.w, b.h, occ, census, A.veil, A.cap, inFrame, (box, lead) => bare(box) && room.clear(box, lead) && s.groundOk(box, lead) && !(A.forbid?.(box) ?? false));
      if (!best) continue;
      room.take(best.at, leaderOf(s.sx, s.sy, best.at));
      out.push({ ...labelOf(p, s, best.at, px, termPx, track, b.w, b.h), clearing: true, hides: best.hides });
      named.add(p.id);
      break;
    }
  }
  return out;
}

/**
 * The view's own chance for the names the zoom's could not print there: every place (`places`, as `placeNames`
 * had them), the ground's pieces, a clearing's reach and cap, and the names this second chance printed at the
 * last settle at this zoom (`prior`), kept where they stood while they still fit so a pan does not hop them.
 */
export interface ViewChance { places: readonly PlaceIn[]; pieces: Pieces | null; veil: number; cap: number; prior: readonly Label[] }

/**
 * The place of attention's name ahead of every other (G4): when the place `p` (its summit in view) is not among
 * the names `printed` at a view, it is placed first, in an empty room, by the zoom's rules (open ground first, else
 * a clearing whatever it hides), and every printed name or title its box or leader would meet steps aside for as
 * long as it has attention. Pure: with no attention the caller keeps `printed` as it was. `forbid`: a clearing's box
 * (view px) that may not be taken, whatever it hides (a narrow sift's kept under it: A10); the next least is tried.
 */
export function precede(v: View, printed: readonly Label[], p: PlaceIn, all: readonly PlaceIn[], hits: HitGrid, foot: number, pieces: Pieces | null, veil: number, forbid?: (b: Box) => boolean): Label[] {
  if (printed.some((l) => l.kind === 'place' && l.place === p.id)) return [...printed];
  const x0 = COLLAR + 2, y0 = COLLAR + 2, x1 = v.w - COLLAR - 2, y1 = v.h - COLLAR - 2;
  const keys: Box = [KEYS_BOX.left - 4, v.h - KEYS_BOX.bottom - KEYS_BOX.h - 4, KEYS_BOX.left + KEYS_BOX.w, v.h - KEYS_BOX.bottom + 4];
  const room = new Room();
  room.take(keys, null);
  const f: Frame = { k: v.k, ox: v.w / 2 - v.cx * v.k, oy: v.h / 2 - v.cy * v.k, x0, y0, x1, y1 };
  const reach = foot + NAME_CLEAR, { xs, ys, n } = allOf(hits);
  const occ = occupancyOf(0, -reach - 1, v.h + 2 * reach + 2, xs, ys, n, v.k, f.ox, f.oy);
  const largest = all.reduce((m, q) => Math.max(m, q.size), 0);
  const got = placeIn(f, [p], { occ, xs, ys, n, foot, veil, cap: Infinity, pieces, largest, all, forbid }, room);
  if (got.length === 0) return [...printed];
  const own = got[0]!, ax = Math.round(toPxX(v, own.x)), ay = Math.round(toPxY(v, own.y));
  const at = new Room(), b: Box = [ax + own.dx, ay + own.dy, ax + own.dx + own.w, ay + own.dy + own.h];
  at.take(b, leaderOf(ax, ay, b));
  const rest = printed.filter((l) => {
    const sx = Math.round(toPxX(v, l.x)), sy = Math.round(toPxY(v, l.y)), lb: Box = [sx + l.dx, sy + l.dy, sx + l.dx + l.w, sy + l.dy + l.h];
    return at.clear(lb, leaderOf(sx, sy, lb));
  });
  return [own, ...rest];
}

/**
 * Which names print at a settled view, and the titles beside them. First every name placed for the zoom whose
 * summit and whole block are inside the neatline and clear of the keys. Then, given `chance`, every other place
 * whose summit is in view: where it printed last at this zoom if that still fits, else placed again in this
 * view's px by the zoom's rules (so a name cut by the neatline, or kept out by a name now out of view, stands
 * inside it). Zoomed in past TITLE_ZOOM, the costliest kept grains' titles (`grains`, costliest first), placed as
 * a name is in this view's px, round the names that print.
 */
export function labelsAt(v: View, names: readonly Label[], grains: readonly GrainIn[], z: number, hits: HitGrid | null, foot: number, chance: ViewChance | null = null): Label[] {
  const x0 = COLLAR + 2, y0 = COLLAR + 2, x1 = v.w - COLLAR - 2, y1 = v.h - COLLAR - 2;
  const keys: Box = [KEYS_BOX.left - 4, v.h - KEYS_BOX.bottom - KEYS_BOX.h - 4, KEYS_BOX.left + KEYS_BOX.w, v.h - KEYS_BOX.bottom + 4];
  const inMap = (b: Box) => b[0] >= x0 && b[1] >= y0 && b[2] <= x1 && b[3] <= y1;
  const room = new Room();
  room.take(keys, null);
  const out: Label[] = [];
  const printed = new Set<number>();
  const boxIn = (l: Label): Box => { const sx = Math.round(toPxX(v, l.x)), sy = Math.round(toPxY(v, l.y)); return [sx + l.dx, sy + l.dy, sx + l.dx + l.w, sy + l.dy + l.h]; };
  const summitIn = (x: number, y: number) => { const sx = Math.round(toPxX(v, x)), sy = Math.round(toPxY(v, y)); return sx >= x0 && sx <= x1 && sy >= y0 && sy <= y1; };
  for (const l of names) {
    if (!summitIn(l.x, l.y)) continue;
    const b = boxIn(l);
    if (!inMap(b) || overlaps(b, keys, 0)) continue;
    room.take(b, leaderOf(Math.round(toPxX(v, l.x)), Math.round(toPxY(v, l.y)), b));
    out.push(l);
    printed.add(l.place);
  }
  const reach = foot + NAME_CLEAR;
  let occ: Occupancy | null = null;
  const occOf = (): Occupancy => {
    if (occ) return occ;
    const { xs, ys, n: all } = allOf(hits!);
    return (occ = occupancyOf(0, -reach - 1, v.h + 2 * reach + 2, xs, ys, all, v.k, v.w / 2 - v.cx * v.k, v.h / 2 - v.cy * v.k));
  };
  if (chance && hits) {
    for (const l of chance.prior) {
      if (printed.has(l.place) || !summitIn(l.x, l.y)) continue;
      const b = boxIn(l), lead = leaderOf(Math.round(toPxX(v, l.x)), Math.round(toPxY(v, l.y)), b);
      if (!inMap(b) || !room.clear(b, lead)) continue;
      room.take(b, lead);
      out.push(l);
      printed.add(l.place);
    }
    const left = chance.places.filter((p) => !printed.has(p.id) && summitIn(p.x, p.y));
    if (left.length > 0) {
      const f: Frame = { k: v.k, ox: v.w / 2 - v.cx * v.k, oy: v.h / 2 - v.cy * v.k, x0, y0, x1, y1 };
      const largest = chance.places.reduce((m, p) => Math.max(m, p.size), 0);
      const { xs, ys, n } = allOf(hits);
      for (const l of placeIn(f, left, { occ: occOf(), xs, ys, n, foot, veil: chance.veil, cap: chance.cap, pieces: chance.pieces, largest, all: chance.places }, room)) out.push(l);
    }
  }
  if (z >= TITLE_ZOOM && hits && grains.length > 0) {
    const occ = occOf();
    let n = 0;
    for (const g of grains) {
      if (n >= TITLES) break;
      if (!Number.isFinite(g.cost) || !titled(g.title)) continue;
      const gx = Math.round(toPxX(v, g.x)), gy = Math.round(toPxY(v, g.y));
      if (gx < x0 || gx > x1 || gy < y0 || gy > y1) continue;
      // Like a name: on the nearest open ground clear of every grain, beside its grain, a leader joining them (the
      // grain itself is one it stands clear of). Fitted to the room found: whole if there is room for it, else its
      // first words on two lines or one, else not printed.
      let at: Box | null = null, text = '', w = 0, h = 0;
      for (const t of titleSettings(g.title)) {
        at = seek(gx, gy, t.w, t.h, TITLE_COMPASS, (box) => inMap(box) && !occ.any(box, reach), (box, lead) => room.clear(box, lead));
        if (at) { ({ text, w, h } = t); break; }
      }
      if (!at) continue;
      room.take(at, leaderOf(gx, gy, at));
      out.push({ key: `g${g.id}`, kind: 'title', place: -1, id: g.id, text, term: '', term2: '', token: '', x: g.x, y: g.y, dx: at[0] - gx, dy: at[1] - gy, w, h, track: 0, px: TITLE_PX, termPx: TITLE_PX, tone: 'ink', height: '', fw: 0, on: false, clearing: false, hides: 0 });
      n++;
    }
  }
  return out;
}
