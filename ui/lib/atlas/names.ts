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
// largest first; then every other place, the larger first. No quota: the only limit is room.
//
// How: rank sets the size, truth sets the face. A place whose name begins with its workspace (`siftd / pan`) sets
// the workspace as the stamp (capitals, spaced) and the term beneath; any other name is terms both (`lean /
// interop`), set on the term line alone in the telemetry face. The five largest places on the survey are set
// large: the 22 px stamp, or a term-only name's term line at 15 px in `ink`; the rest at 11. Nothing is cut: a
// long term line wraps once, at the break nearest its middle. The spot height's figure ends the term line.
import { monoWidth, sansWidth, stampWidth } from '../type';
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
export const titled = (s: string): boolean => { const t = s.trim(); return t.length >= 12 && !t.startsWith('/') && t.split(/\s+/).length >= 3; };
/** The sheet's keys stand in its lower left corner (atlas.contract `atlas-keys`): no name prints over them (px, from the box's corner). */
export const KEYS_BOX = { left: 28, bottom: 28, w: 200, h: 26 } as const;
/** A name's reach: within OUTSIDE px of its place's outer contour, its leader at most LEADER_MAX px; the gaps tried are GAP apart. */
export const OUTSIDE = 48, LEADER_MAX = 64, GAP = 4;
/** The room kept round a name's box for a leader (the knockout, draw.ts), and where a drawn leader starts and the shortest drawn. */
export const KNOCK = 2, LEAD_FROM = 4, LEAD_MIN = 6;
/** A term line longer than this (characters, its figure included) wraps to a second line. */
export const TERM_MAX = 28;

// ---- The sketch round's switch (`?names=` on /atlas; it goes when one is chosen) ---------------------------
// What marks the places open ground cannot name. '' is the sheet as it stands: open ground only.
//   plates    the largest of them get their name on an opaque plate in the page tone, where it hides the fewest grains
//   stations  every place carries its station number (its rank by survey size) on a small plate by its triangle
//   heights   every unnamed summit carries its spot height (its grain count) on a small plate by its triangle
//   own       every place anchored at its own peak (sources.ts `peaksOf`), then names as `plates` sets them, the
//             plate a clearing in the page tone with no border
export type NamesMode = '' | 'plates' | 'stations' | 'heights' | 'own';
export const NAMES_MODES: readonly NamesMode[] = ['', 'plates', 'stations', 'heights', 'own'];
/** Plates at the whole view; as the zoom opens the sheet, as many a view's worth of sheet (PLATES z²). */
export const PLATES = 12;
/**
 * A plate hides at most this many grains (counted by their centres, every grain the survey has, kept or held);
 * a large name over it tries the ordinary setting, and failing that does not print at this zoom. On the owner's
 * 21,094 at the whole view under `own`: 80 names 21 places, 120 names 24, 160 names 24 with 11 of the 12 largest
 * (842 grains hidden), 200 all 12 (1,004); none, 24 (1,775). The sketch report has the rest.
 */
export const PLATE_HIDES = 160;
/** A mark with no room beside its triangle stands at most this far off it (px), led to it. */
export const MARK_REACH = 24;
/** A mark: a station number or a spot height on a small plate beside its triangle: padding, border, line. */
export const MARK_PAD_X = 3, MARK_PAD_Y = 1, MARK_BORDER = 1, MARK_LINE = 13;
/** A mark's size: its figure in Martian Mono at 11 px. */
export const markBlock = (text: string): { w: number; h: number } =>
  ({ w: Math.ceil(monoWidth(text, 11)) + 2 * (MARK_PAD_X + MARK_BORDER), h: MARK_LINE + 2 * (MARK_PAD_Y + MARK_BORDER) });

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

/** The survey's first-level ground on its base grid: each sample's piece (-1 none), and whether a piece's contour is drawn. */
export interface Pieces { x0: number; y0: number; s: number; nx: number; ny: number; label: Int32Array; drawn: Uint8Array }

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
  height: string;
  on: boolean;
  /** The sketch: the name stands on an opaque plate (it hides `hides` grains); a mark's is always one. */
  plate?: boolean;
  hides?: number;
}

type Box = [number, number, number, number];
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

/** A name's block: its width and height (border box), counted as the view sets it. */
export function nameBlock(stamp: string, term: string, height: string, track: number, px = 11, termPx = 11, term2 = ''): { w: number; h: number } {
  const line = px === BIG_PX ? BIG_LINE : STAMP_LINE, termLine = termPx > 11 ? BIG_TERM_LINE : TERM_LINE;
  const sw = stamp === '' ? 0 : stampWidth(stamp, px) + track * [...stamp].length;
  const end = (s: string) => (s !== '' ? monoWidth(s, termPx) + 5 : 0) + monoWidth(height, 11);
  const tw = term2 === '' ? end(term) : Math.max(monoWidth(term, termPx), end(term2));
  const w = Math.ceil(Math.max(sw, tw)) + 2 * (BLOCK_PAD_X + BLOCK_BORDER);
  const h = (stamp === '' ? 0 : line + LINE_GAP) + (term2 === '' ? 0 : termLine + LINE_GAP) + termLine + 2 * (BLOCK_PAD_Y + BLOCK_BORDER);
  return { w, h };
}

/** A title cut to whole words so it fits TITLE_MAX (an ellipsis where it was cut). */
export function fitTitle(s: string): string {
  const clean = s.replace(/\s+/g, ' ').trim();
  if (sansWidth(clean, TITLE_PX, 500) <= TITLE_MAX) return clean;
  const words = clean.split(' ');
  let out = '';
  for (const w of words) {
    const next = out === '' ? w : `${out} ${w}`;
    if (sansWidth(`${next}…`, TITLE_PX, 500) > TITLE_MAX) break;
    out = next;
  }
  if (out === '') for (const ch of clean) { if (sansWidth(`${out}${ch}…`, TITLE_PX, 500) > TITLE_MAX) break; out += ch; }
  return `${out}…`;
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
  let t0 = 0, t1 = 1;
  const dx = s[2]! - s[0]!, dy = s[3]! - s[1]!;
  for (const [p, q] of [[-dx, s[0]! - b[0]], [dx, b[2] - s[0]!], [-dy, s[1]! - b[1]], [dy, b[3] - s[1]!]] as const) {
    if (p === 0) { if (q < 0) return false; continue; }
    const r = q / p;
    if (p < 0) { if (r > t1) return false; if (r > t0) t0 = r; } else { if (r < t0) return false; if (r < t1) t1 = r; }
  }
  return t0 <= t1;
}

class Room {
  boxes: Box[] = [];
  leaders: number[][] = [];
  /** A box and its leader stand clear of every box and leader placed: names NAME_ROOM apart, a leader KNOCK clear of a box. */
  clear(b: Box, lead: number[] | null): boolean {
    for (const q of this.boxes) if (overlaps(b, q, NAME_ROOM)) return false;
    const grown: Box = [b[0] - KNOCK, b[1] - KNOCK, b[2] + KNOCK, b[3] + KNOCK];
    for (const l of this.leaders) if (segmentInBox(l, grown)) return false;
    if (lead) {
      for (const q of this.boxes) if (segmentInBox(lead, [q[0] - KNOCK, q[1] - KNOCK, q[2] + KNOCK, q[3] + KNOCK])) return false;
      for (const l of this.leaders) if (segmentsCross(lead, l)) return false;
    }
    return true;
  }
  take(b: Box, lead: number[] | null) { this.boxes.push(b); if (lead) this.leaders.push(lead); }
}

/** The occupancy's rows (px): a grain is counted up to a row nearer across, never nearer along. */
export const ROW = 2;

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
    for (let i = 0; i < n; i++) if (row[i]! >= 0) x[fill[row[i]!]!++] = xs[i]! * scale + offX - ox;
    for (let r = 0; r < this.rows; r++) if (start[r + 1]! - start[r]! > 1) x.subarray(start[r]!, start[r + 1]!).sort();
    this.start = start; this.x = x;
  }
  /** Whether a box (frame px) grown by `reach` px holds a grain. */
  any(b: Box, reach: number): boolean {
    const r0 = Math.max(0, Math.floor((b[1] - reach - this.oy) / ROW)), r1 = Math.min(this.rows - 1, Math.floor((b[3] + reach - this.oy) / ROW));
    const lo = b[0] - reach - this.ox, hi = b[2] + reach - this.ox, x = this.x, start = this.start;
    for (let r = r0; r <= r1; r++) {
      let a = start[r]!, z = start[r + 1]!;
      if (a === z || x[z - 1]! < lo || x[a]! > hi) continue;
      // The first grain at or past lo: inside the box if it is not past hi.
      while (a < z) { const m = (a + z) >> 1; if (x[m]! < lo) a = m + 1; else z = m; }
      if (a < start[r + 1]! && x[a]! <= hi) return true;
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
      let a = s0, z = s1;
      while (a < z) { const m = (a + z) >> 1; if (x[m]! < lo) a = m + 1; else z = m; }
      let c = a, d = s1;
      while (c < d) { const m = (c + d) >> 1; if (x[m]! <= hi) c = m + 1; else d = m; }
      n += c - a;
      if (n >= stop) return n;
    }
    return n;
  }
}

/**
 * The grains counted on a grid of CENSUS px cells over a frame, summed (a summed-area table): how many lie under
 * a box is four reads, whatever its size. A box counts the cells whose centres it covers: near enough to rank a
 * plate's positions; the count a plate reports is the Occupancy's, exact.
 */
export const CENSUS = 4;
export class Census {
  private readonly nx: number;
  private readonly ny: number;
  private readonly sum: Int32Array;
  constructor(readonly ox: number, readonly oy: number, w: number, h: number, xs: ArrayLike<number>, ys: ArrayLike<number>, n: number, scale: number) {
    const nx = (this.nx = Math.max(1, Math.ceil(w / CENSUS))), ny = (this.ny = Math.max(1, Math.ceil(h / CENSUS)));
    const sum = (this.sum = new Int32Array((nx + 1) * (ny + 1)));
    for (let i = 0; i < n; i++) {
      const cx = Math.floor((xs[i]! * scale - ox) / CENSUS), cy = Math.floor((ys[i]! * scale - oy) / CENSUS);
      if (cx >= 0 && cy >= 0 && cx < nx && cy < ny) sum[(cy + 1) * (nx + 1) + cx + 1]!++;
    }
    for (let j = 1; j <= ny; j++) for (let i = 1; i <= nx; i++) sum[j * (nx + 1) + i]! += sum[(j - 1) * (nx + 1) + i]! + sum[j * (nx + 1) + i - 1]! - sum[(j - 1) * (nx + 1) + i - 1]!;
  }
  count(b: Box): number {
    const W = this.nx + 1, at = (v: number, o: number, m: number) => Math.max(0, Math.min(m, Math.round((v - o) / CENSUS)));
    const i0 = at(b[0], this.ox, this.nx), i1 = at(b[2], this.ox, this.nx), j0 = at(b[1], this.oy, this.ny), j1 = at(b[3], this.oy, this.ny);
    const s = this.sum;
    return s[j1 * W + i1]! - s[j0 * W + i1]! - s[j1 * W + i0]! + s[j0 * W + i0]!;
  }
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
 * GAP, 2 GAP, … LEADER_MAX px off, round the compass at each; the first that `ok` passes, or null.
 */
function seek(sx: number, sy: number, w: number, h: number, compass: typeof COMPASS, ok: (b: Box, lead: number[] | null) => boolean): Box | null {
  // Above or below, the block centred on the anchor or slid to bring either end over it; beside, centred or slid
  // to either edge's line. The leader's length is the same for each.
  const across = [w / 2, Math.min(w / 2, 12), Math.max(w / 2, w - 12)], down = [h / 2, Math.min(h / 2, 6), Math.max(h / 2, h - 6)];
  for (let g = GAP; g <= LEADER_MAX; g += GAP) {
    for (const [ux, uy] of compass) {
      const o = ux !== 0 && uy !== 0 ? g / Math.SQRT2 : g;
      for (const slide of ux === 0 ? across : uy === 0 ? down : [0]) {
        const x0 = Math.round(ux < 0 ? sx - o - w : ux > 0 ? sx + o : sx - slide);
        const y0 = Math.round(uy < 0 ? sy - o - h : uy > 0 ? sy + o : sy - slide);
        const b: Box = [x0, y0, x0 + w, y0 + h];
        if (ok(b, leaderOf(sx, sy, b))) return b;
      }
    }
  }
  return null;
}
/** The positions `seek` tries, in its order (the sketch's plates score every one). */
function* positions(sx: number, sy: number, w: number, h: number, compass: typeof COMPASS): Generator<Box> {
  // Above or below, the block centred on the anchor or slid to bring either end over it; beside, centred or slid
  // to either edge's line. The leader's length is the same for each.
  const across = [w / 2, Math.min(w / 2, 12), Math.max(w / 2, w - 12)], down = [h / 2, Math.min(h / 2, 6), Math.max(h / 2, h - 6)];
  for (let g = GAP; g <= LEADER_MAX; g += GAP) {
    for (const [ux, uy] of compass) {
      const o = ux !== 0 && uy !== 0 ? g / Math.SQRT2 : g;
      for (const slide of ux === 0 ? across : uy === 0 ? down : [0]) {
        const x0 = Math.round(ux < 0 ? sx - o - w : ux > 0 ? sx + o : sx - slide);
        const y0 = Math.round(uy < 0 ? sy - o - h : uy > 0 ? sy + o : sy - slide);
        yield [x0, y0, x0 + w, y0 + h];
      }
    }
  }
}
/** Of every position `seek` would try, the one `ok` passes that scores least (the nearest of equals), and its score. */
function seekLeast(sx: number, sy: number, w: number, h: number, cheap: (b: Box) => boolean, ok: (b: Box, lead: number[] | null) => boolean, score: (b: Box) => number): { at: Box; score: number } | null {
  // Scored first (cheap), then the costly tests asked in the order of the score, the nearest of equals first.
  const tried: { b: Box; s: number; i: number }[] = [];
  for (const b of positions(sx, sy, w, h, COMPASS)) if (cheap(b)) tried.push({ b, s: score(b), i: tried.length });
  tried.sort((p, q) => p.s - q.s || p.i - q.i);
  for (const t of tried) if (ok(t.b, leaderOf(sx, sy, t.b))) return { at: t.b, score: t.s };
  return null;
}

/** The marks' places round a triangle (its 5 px and the 1 px halo): right of it first, as a spot height is set. */
function markPositions(sx: number, sy: number, w: number, h: number): Box[] {
  const cy = Math.round(sy - h / 2), cx = Math.round(sx - w / 2);
  const at = (x0: number, y0: number): Box => [x0, y0, x0 + w, y0 + h];
  return [
    at(sx + 5, cy), at(sx + 3, sy - 4 - h), at(sx + 3, sy + 4), at(sx - 5 - w, cy),
    at(sx - 3 - w, sy - 4 - h), at(sx - 3 - w, sy + 4), at(cx, sy - 5 - h), at(cx, sy + 4),
  ];
}

/**
 * Where every place's name stands at a zoom of `k` px a sheet unit: placed in sheet px (sheet units times k),
 * inside `bound` (sheet units) and clear of `keys` (sheet px, or null), against every grain in `grains` grown by
 * `foot` px (the largest a grain is drawn at this zoom). Offsets are from the summit at (round(x k), round(y k)).
 * Pure in its arguments: the same survey, size and zoom place the same names.
 */
export function placeNames(k: number, bound: Box, places: readonly PlaceIn[], grains: HitGrid, foot: number, pieces: Pieces | null, keys: Box | null = null, mode: NamesMode = '', z = 1): Label[] {
  const room = new Room();
  if (keys) room.boxes.push(keys);
  const fx0 = bound[0] * k + 3, fy0 = bound[1] * k + 3, fx1 = bound[2] * k - 3, fy1 = bound[3] * k - 3;
  const reach = foot + NAME_CLEAR;
  const { xs, ys, n } = allOf(grains);
  const occ = new Occupancy(0, fy0 - reach - 1, fy1 - fy0 + 2 * reach + 2, xs, ys, n, k);
  const largest = places.reduce((m, p) => Math.max(m, p.size), 0);
  // Islands first, by their largest place, the islands largest first; then every other place, the larger first.
  const byIsland = new Map<number, PlaceIn[]>();
  for (const p of places) { const l = byIsland.get(p.island); if (l) l.push(p); else byIsland.set(p.island, [p]); }
  const islands = [...byIsland.values()].map((ps) => [...ps].sort((p, q) => q.size - p.size || p.id - q.id))
    .sort((a, b) => b.reduce((n, p) => n + p.size, 0) - a.reduce((n, p) => n + p.size, 0) || a[0]!.id - b[0]!.id);
  const first = islands.map((ps) => ps[0]!);
  const firsts = new Set(first);
  const rest = places.filter((p) => !firsts.has(p)).sort((p, q) => q.size - p.size || p.id - q.id);
  const out: Label[] = [];
  const inFrame = (b: Box) => b[0] >= fx0 && b[1] >= fy0 && b[2] <= fx1 && b[3] <= fy1;
  // A place as the sheet sets it at this zoom: its summit in px, its name's parts, and the ground its name may take.
  const setting = (p: PlaceIn) => {
    const { stamp, term } = nameParts(p.name, p.workspace);
    if (stamp === '' && term === '') return null;
    const sx = Math.round(p.x * k), sy = Math.round(p.y * k);
    if (sx < fx0 || sx > fx1 || sy < fy0 || sy > fy1) return null;
    const own = pieces ? pieceAt(pieces, p.x, p.y) : -1;
    const height = String(p.size);
    const [t1, t2] = termLines(term, height);
    // Ground: no sample of the box on another place's drawn ground; along the leader none either, and no more
    // than OUTSIDE px of it off the place's own.
    const onOther = (x: number, y: number) => { const q = pieceAt(pieces!, x, y); return q >= 0 && q !== own && pieces!.drawn[q] === 1; };
    const groundOk = (b: Box, lead: number[] | null): boolean => {
      if (!pieces) return true;
      const step = Math.max(4, Math.min(10, pieces.s * k));
      const nx = Math.ceil((b[2] - b[0]) / step), ny = Math.ceil((b[3] - b[1]) / step);
      for (let j = 0; j <= ny; j++) {
        for (let i = 0; i <= nx; i++) if (onOther((b[0] + ((b[2] - b[0]) * i) / nx) / k, (b[1] + ((b[3] - b[1]) * j) / ny) / k)) return false;
      }
      if (!lead) return true;
      const len = Math.hypot(lead[2]! - sx, lead[3]! - sy), n = Math.max(2, Math.ceil(len / Math.max(1, Math.min(4, (pieces.s * k) / 2))));
      let lastOwn = 0;
      for (let i = 0; i <= n; i++) {
        const f = i / n, x = (sx + (lead[2]! - sx) * f) / k, y = (sy + (lead[3]! - sy) * f) / k;
        if (onOther(x, y)) return false;
        if (own >= 0 && pieceAt(pieces, x, y) === own) lastOwn = f;
      }
      return own < 0 || (1 - lastOwn) * len <= OUTSIDE;
    };
    // Rank sets the size, truth sets the face: a large place tries its large setting first, then the ordinary one.
    const sizes: [number, number][] = p.big ? (stamp !== '' ? [[BIG_PX, 11], [11, 11]] : [[11, BIG_TERM_PX], [11, 11]]) : [[11, 11]];
    return { stamp, sx, sy, height, t1, t2, groundOk, sizes };
  };
  const labelOf = (p: PlaceIn, s: NonNullable<ReturnType<typeof setting>>, at: Box, px: number, termPx: number, track: number, w: number, h: number): Label => ({
    key: `p${p.id}`, kind: 'place', place: p.id, id: '', text: s.stamp, term: s.t1, term2: s.t2, token: p.token, x: p.x, y: p.y,
    dx: at[0] - s.sx, dy: at[1] - s.sy, w, h, track, px, termPx,
    tone: termPx > 11 ? 'ink' : p.size / Math.max(1, largest) >= 0.2 ? 'ink' : 'ink.soft', height: s.height, on: p.on,
  });
  const named = new Set<number>();
  for (const p of [...first, ...rest]) {
    const s = setting(p);
    if (!s) continue;
    for (const [px, termPx] of s.sizes) {
      const track = px === BIG_PX ? BIG_TRACK : trackOf(p.size, largest, s.stamp.length);
      const b = nameBlock(s.stamp, s.t1, s.height, track, px, termPx, s.t2);
      const at = seek(s.sx, s.sy, b.w, b.h, COMPASS, (box, lead) =>
        inFrame(box) && !occ.any(box, reach) && room.clear(box, lead) && s.groundOk(box, lead));
      if (!at) continue;
      room.take(at, leaderOf(s.sx, s.sy, at));
      out.push(labelOf(p, s, at, px, termPx, track, b.w, b.h));
      named.add(p.id);
      break;
    }
  }
  if (mode === '') return out;

  // ---- The sketch: what marks the places open ground did not name ----------------------------------------
  // Every summit in the frame, in px: no plate or mark covers a triangle (its 5 px and halo, and a px more).
  const tops = places.map((p) => [Math.round(p.x * k), Math.round(p.y * k)] as const);
  // Its own triangle may stand as near a plate as a name stands to it unled (4 px); another's no nearer than 5.
  // Only the triangles a block round (sx, sy) could reach are asked.
  let near: (readonly [number, number])[] = [], nearOf = '';
  const bare = (b: Box, sx: number, sy: number) => {
    const key = `${sx}|${sy}`;
    if (key !== nearOf) {
      const r = LEADER_MAX + 260;
      near = tops.filter(([x, y]) => Math.abs(x - sx) < r && Math.abs(y - sy) < r);
      nearOf = key;
    }
    for (const [x, y] of near) {
      const m = x === sx && y === sy ? 4 : 5;
      if (x > b[0] - m && x < b[2] + m && y > b[1] - m && y < b[3] + m) return false;
    }
    return true;
  };
  // A grain is hidden when its centre lies under a plate (every grain the survey has: a sift moves nothing).
  const bySize = [...places].sort((p, q) => q.size - p.size || p.id - q.id);
  if (mode === 'plates' || mode === 'own') {
    // The largest places left unnamed, up to PLATES a view's worth of sheet; each where it hides the fewest grains
    // (its positions ranked by the census, the count it reports the occupancy's, exact).
    const census = new Census(fx0, fy0, fx1 - fx0, fy1 - fy0, xs, ys, n, k);
    const hidden = (b: Box) => census.count(b);
    const cap = Math.round(PLATES * Math.max(1, z) * Math.max(1, z));
    let plates = 0;
    for (const p of bySize) {
      if (plates >= cap) break;
      if (named.has(p.id)) continue;
      const s = setting(p);
      if (!s) continue;
      for (const [px, termPx] of s.sizes) {
        const track = px === BIG_PX ? BIG_TRACK : trackOf(p.size, largest, s.stamp.length);
        const b = nameBlock(s.stamp, s.t1, s.height, track, px, termPx, s.t2);
        const best = seekLeast(s.sx, s.sy, b.w, b.h, (box) => inFrame(box) && bare(box, s.sx, s.sy), (box, lead) => room.clear(box, lead) && s.groundOk(box, lead), hidden);
        const hides = best ? occ.count(best.at, 0) : Infinity;
        if (!best || hides > PLATE_HIDES) continue;
        room.take(best.at, leaderOf(s.sx, s.sy, best.at));
        out.push({ ...labelOf(p, s, best.at, px, termPx, track, b.w, b.h), plate: true, hides });
        named.add(p.id);
        plates++;
        break;
      }
    }
  }
  if (mode === 'stations' || mode === 'heights') {
    // A mark by every triangle (stations), or by every summit left unnamed (heights): beside it where it hides the
    // fewest grains; where triangles crowd (no room beside), within MARK_REACH px, led to it.
    bySize.forEach((p, rank) => {
      if (mode === 'heights' && named.has(p.id)) return;
      const sx = Math.round(p.x * k), sy = Math.round(p.y * k);
      if (sx < fx0 || sx > fx1 || sy < fy0 || sy > fy1) return;
      const text = mode === 'heights' ? String(p.size) : String(rank + 1);
      const { w, h } = markBlock(text);
      let at: Box | null = null, least = Infinity;
      for (const b of markPositions(sx, sy, w, h)) {
        if (!inFrame(b) || !room.clear(b, null) || !bare(b, sx, sy)) continue;
        const n = occ.count(b, 0, least);
        if (n < least) { at = b; least = n; }
        if (n === 0) break;
      }
      if (!at) {
        for (const b of positions(sx, sy, w, h, COMPASS)) {
          const lead = leaderOf(sx, sy, b);
          if (lead && Math.hypot(lead[2]! - sx, lead[3]! - sy) > MARK_REACH) break;
          if (!inFrame(b) || !bare(b, sx, sy) || !room.clear(b, lead)) continue;
          const n = occ.count(b, 0, least);
          if (n < least) { at = b; least = n; }
        }
      }
      if (!at) return;
      room.take(at, leaderOf(sx, sy, at));
      out.push({
        key: `${mode === 'heights' ? 'h' : 's'}${p.id}`, kind: mode === 'heights' ? 'height' : 'station', place: p.id, id: '', text,
        term: p.name, term2: '', token: p.token, x: p.x, y: p.y, dx: at[0] - sx, dy: at[1] - sy, w, h, track: 0, px: 11, termPx: 11,
        tone: 'ink', height: String(p.size), on: p.on, plate: true, hides: least,
      });
    });
  }
  return out;
}

/**
 * Which names print at a settled view, and the titles beside them: a placed name whose summit and whole block are
 * inside the neatline and clear of the keys; zoomed in past TITLE_ZOOM, the costliest kept grains' titles
 * (`grains`, costliest first), placed as a name is but in this view's px, round the names that print.
 */
export function labelsAt(v: View, names: readonly Label[], grains: readonly GrainIn[], z: number, hits: HitGrid | null, foot: number): Label[] {
  const x0 = COLLAR + 2, y0 = COLLAR + 2, x1 = v.w - COLLAR - 2, y1 = v.h - COLLAR - 2;
  const keys: Box = [KEYS_BOX.left - 4, v.h - KEYS_BOX.bottom - KEYS_BOX.h - 4, KEYS_BOX.left + KEYS_BOX.w, v.h - KEYS_BOX.bottom + 4];
  const inMap = (b: Box) => b[0] >= x0 && b[1] >= y0 && b[2] <= x1 && b[3] <= y1;
  const room = new Room();
  room.boxes.push(keys);
  const out: Label[] = [];
  for (const l of names) {
    const sx = Math.round(toPxX(v, l.x)), sy = Math.round(toPxY(v, l.y));
    if (sx < x0 || sx > x1 || sy < y0 || sy > y1) continue;
    const b: Box = [sx + l.dx, sy + l.dy, sx + l.dx + l.w, sy + l.dy + l.h];
    if (!inMap(b) || overlaps(b, keys, 0)) continue;
    room.take(b, leaderOf(sx, sy, b));
    out.push(l);
  }
  if (z >= TITLE_ZOOM && hits && grains.length > 0) {
    const reach = foot + NAME_CLEAR;
    const { xs, ys, n: all } = allOf(hits);
    const occ = new Occupancy(0, -reach - 1, v.h + 2 * reach + 2, xs, ys, all, v.k, v.w / 2 - v.cx * v.k, v.h / 2 - v.cy * v.k);
    let n = 0;
    for (const g of grains) {
      if (n >= TITLES) break;
      if (!Number.isFinite(g.cost) || !titled(g.title)) continue;
      const text = fitTitle(g.title);
      if (text === '') continue;
      const w = Math.ceil(sansWidth(text, TITLE_PX, 500)) + 2 * BLOCK_PAD_Y, h = TITLE_LINE + 2 * BLOCK_PAD_Y;
      const gx = Math.round(toPxX(v, g.x)), gy = Math.round(toPxY(v, g.y));
      if (gx < x0 || gx > x1 || gy < y0 || gy > y1) continue;
      // Like a name: on the nearest open ground clear of every grain, beside its grain, a leader joining them.
      // The grain itself is one of the grains it stands clear of.
      const at = seek(gx, gy, w, h, TITLE_COMPASS, (box, lead) => inMap(box) && !occ.any(box, reach) && room.clear(box, lead));
      if (!at) continue;
      room.take(at, leaderOf(gx, gy, at));
      out.push({ key: `g${g.id}`, kind: 'title', place: -1, id: g.id, text, term: '', term2: '', token: '', x: g.x, y: g.y, dx: at[0] - gx, dy: at[1] - gy, w, h, track: 0, px: TITLE_PX, termPx: TITLE_PX, tone: 'ink', height: '', on: false });
      n++;
    }
  }
  return out;
}
