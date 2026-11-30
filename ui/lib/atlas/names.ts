// The names on the sheet: which print, and where, at the view as it last settled. Pure: no clock, no drawing.
//
// A place's name stands on open ground beside its place: clear of every grain by NAME_CLEAR px, of every other
// name, of the sheet's keys and of the neatline. The positions round the place are tried the sun's side first
// (upper left), then round the compass, and the first clear one is taken; a name that cannot stand clear at this
// view does not print at it (the gazetteer still names it). So no name ever covers a grain, and nothing is cut
// from a grain to make room: the sheet knocks out its linework alone behind a name (draw.ts), 2 px round it.
//
// Which: first every island (a connected piece of the first level's ground) is named by its largest place, the
// islands largest first; then every other place by size. No quota: the only limit is collision.
//
// How: a place whose name begins with its workspace (`siftd / pan`) sets the workspace as the stamp (capitals,
// spaced) and the term beneath; any other name is terms both (`lean / interop`), set on the term line alone in
// the telemetry face, with no stamp. The five largest places on the survey are stamped at 22 px, the rest at 11.
// The spot height's figure is the term line's last word; its triangle is on the ground at the place's summit, and
// a 1 px leader joins the name to it (draw.ts), since the name stands off the summit.
import { monoWidth, sansWidth, stampWidth } from '../type';
import { COLLAR, toPxX, toPxY, type View } from './view';

/** A name's distance from any grain (px), and from another name. */
export const NAME_CLEAR = 6, NAME_ROOM = 4;
/** The name block: padding inside its 1.5 px (transparent at rest) border, the stamp's line at 11 and at 22, the term line. */
export const BLOCK_PAD_X = 4, BLOCK_PAD_Y = 2, BLOCK_BORDER = 1.5, STAMP_LINE = 12, BIG_LINE = 24, TERM_LINE = 13, LINE_GAP = 1;
/** The rare large stamp: this many of the largest places on the survey, at 22 px, spaced 4 px. */
export const BIG = 5, BIG_PX = 22, BIG_TRACK = 4;
/** A title: Schibsted Grotesk 500 at 12 px on a 15 px line, at most this wide. */
export const TITLE_PX = 12, TITLE_LINE = 15, TITLE_MAX = 230;
/** Titles print zoomed in past this, at most TITLES of them; a title that is a bare command (`/clear`) or a word or two is not one. */
export const TITLE_ZOOM = 3, TITLES = 6;
export const titled = (s: string): boolean => { const t = s.trim(); return t.length >= 12 && !t.startsWith('/') && t.split(/\s+/).length >= 3; };
/** The sheet's keys stand in its lower left corner (atlas.contract `atlas-keys`): no name prints over them (px, from the box's corner). */
export const KEYS_BOX = { left: 28, bottom: 28, w: 200, h: 26 } as const;
/** The raster grains are entered in to keep names clear of them (px a cell). */
export const RASTER = 2;

export interface PlaceIn {
  id: number;
  name: string;
  /** Its workspace's name ('' when none holds most of it). */
  workspace: string;
  size: number;
  /** Its summit (the spot height), sheet units. */
  x: number;
  y: number;
  /** The box round its grains, and round its island's (the places sharing its ground), sheet units: a name stands outside the island. */
  box: [number, number, number, number];
  around: [number, number, number, number];
  /** Its island (connected first-level ground; a place on none is its own). */
  island: number;
  token: string;
  on: boolean;
  /** Among the BIG largest on the survey. */
  big: boolean;
}
export interface GrainIn { id: string; title: string; cost: number; x: number; y: number; r: number }
/** A grain in view as drawn: its place in px and its half-size. */
export interface Spot { x: number; y: number; r: number }

export interface Label {
  key: string;
  kind: string;
  place: number;
  id: string;
  /** The stamp ('' when the name is terms only), the term line's words. */
  text: string;
  term: string;
  token: string;
  /** The anchor: the summit (a place) or the grain (a title), sheet units; the block's offset from it (px) and size. */
  x: number;
  y: number;
  dx: number;
  dy: number;
  w: number;
  h: number;
  track: number;
  /** The stamp's size (11 or 22) and its line. */
  px: number;
  tone: string;
  height: string;
  on: boolean;
}

type Box = [number, number, number, number];
const overlaps = (a: Box, b: Box, room: number) => a[0] < b[2] + room && b[0] < a[2] + room && a[1] < b[3] + room && b[1] < a[3] + room;

/** The longest stamp and term a name sets (characters); longer is cut at a word or a hyphen and ends in `.`. */
export const STAMP_MAX = 18, TERM_MAX = 28;
const cut = (s: string, max: number): string => {
  if (s.length <= max) return s;
  const at = Math.max(s.lastIndexOf('-', max - 1), s.lastIndexOf(' ', max - 1));
  return `${(at >= max / 2 ? s.slice(0, at) : s.slice(0, max - 1)).trim()}.`;
};

/**
 * A place's name as the sheet sets it. The stamp is used only for a workspace: when the name begins with the
 * place's workspace and ` / `, that workspace is the stamp (ASCII capitals) and the rest the term; any other
 * name is terms throughout and sets no stamp.
 */
export function nameParts(name: string, workspace = ''): { stamp: string; term: string } {
  const clean = name.replace(/\s+/g, ' ').trim();
  if (workspace !== '' && clean.startsWith(`${workspace} / `)) {
    const stamp = cut(workspace.toUpperCase().replace(/[^\x20-\x7e]/g, ''), STAMP_MAX);
    return { stamp, term: cut(clean.slice(workspace.length + 3), TERM_MAX) };
  }
  return { stamp: '', term: cut(clean, TERM_MAX) };
}
export const stampOf = (name: string, workspace = ''): string => nameParts(name, workspace).stamp;

/** The tracking an 11 px stamp is spaced by, by its place's size against the largest (whole px); a long name is never spaced wide. */
export function trackOf(size: number, largest: number, chars = 0): number {
  const share = largest > 0 ? size / largest : 0;
  if (chars > 12) return share >= 0.5 ? 1 : 0;
  return share >= 0.5 ? 3 : share >= 0.2 ? 1 : 0;
}

/** A name's block: its width and height (border box), counted as the view sets it. */
export function nameBlock(stamp: string, term: string, height: string, track: number, px = 11): { w: number; h: number } {
  const line = px === BIG_PX ? BIG_LINE : STAMP_LINE;
  const sw = stamp === '' ? 0 : stampWidth(stamp, px) + track * [...stamp].length;
  const tw = (term !== '' ? monoWidth(term, 11) + 5 : 0) + monoWidth(height, 11);
  const w = Math.ceil(Math.max(sw, tw)) + 2 * (BLOCK_PAD_X + BLOCK_BORDER);
  const h = (stamp === '' ? 0 : line + LINE_GAP) + TERM_LINE + 2 * (BLOCK_PAD_Y + BLOCK_BORDER);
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

/** Where every grain in view lies, as cells of RASTER px, grown by `clear` px: a box is clear if it touches none. */
export class Raster {
  readonly cols: number; readonly rows: number; readonly bits: Uint8Array;
  constructor(readonly w: number, readonly h: number) {
    this.cols = Math.ceil(w / RASTER) + 1; this.rows = Math.ceil(h / RASTER) + 1;
    this.bits = new Uint8Array(this.cols * this.rows);
  }
  private sat: Int32Array | null = null;
  mark(x: number, y: number, r: number) {
    this.sat = null;
    const c0 = Math.max(0, Math.floor((x - r) / RASTER)), c1 = Math.min(this.cols - 1, Math.floor((x + r) / RASTER));
    const r0 = Math.max(0, Math.floor((y - r) / RASTER)), r1 = Math.min(this.rows - 1, Math.floor((y + r) / RASTER));
    for (let j = r0; j <= r1; j++) this.bits.fill(1, j * this.cols + c0, j * this.cols + c1 + 1);
  }
  /** Whether a box touches no marked cell: one lookup in a summed-area table, made once the marks are in. */
  clear(b: Box): boolean {
    const W = this.cols + 1;
    if (!this.sat) {
      const t = new Int32Array(W * (this.rows + 1));
      for (let j = 0; j < this.rows; j++) {
        let row = 0;
        for (let i = 0; i < this.cols; i++) { row += this.bits[j * this.cols + i]!; t[(j + 1) * W + i + 1] = t[j * W + i + 1]! + row; }
      }
      this.sat = t;
    }
    const c0 = Math.max(0, Math.floor(b[0] / RASTER)), c1 = Math.min(this.cols - 1, Math.floor(b[2] / RASTER));
    const r0 = Math.max(0, Math.floor(b[1] / RASTER)), r1 = Math.min(this.rows - 1, Math.floor(b[3] / RASTER));
    if (c1 < c0 || r1 < r0) return true;
    const t = this.sat;
    return t[(r1 + 1) * W + c1 + 1]! - t[r0 * W + c1 + 1]! - t[(r1 + 1) * W + c0]! + t[r0 * W + c0]! === 0;
  }
}

/** How far past its own half-diagonal a name may stand from its summit (px), in rings this far apart. */
export const REACH = 220, RING = 6;
/** A title reads best beside its grain: right first, then left, then the rest of the compass. */
const TITLE_COMPASS: readonly (readonly [number, number])[] = [[1, 0], [-1, 0], [1, -1], [-1, -1], [1, 1], [-1, 1], [0, -1], [0, 1]];
/** The compass round a place, the sun's side (upper left) first: unit steps across and down. */
const COMPASS: readonly (readonly [number, number])[] = [[-1, -1], [0, -1], [-1, 0], [1, -1], [-1, 1], [1, 0], [0, 1], [1, 1]];

/** Which names and titles print at a settled view, and where. `spots` are every grain in view as drawn. */
export function labelsAt(v: View, places: readonly PlaceIn[], grains: readonly GrainIn[], z: number, spots: readonly Spot[]): Label[] {
  const x0 = COLLAR + 2, y0 = COLLAR + 2, x1 = v.w - COLLAR - 2, y1 = v.h - COLLAR - 2;
  const raster = new Raster(v.w, v.h);
  for (const s of spots) raster.mark(s.x, s.y, s.r + NAME_CLEAR);
  const placed: Box[] = [[KEYS_BOX.left - 4, v.h - KEYS_BOX.bottom - KEYS_BOX.h - 4, KEYS_BOX.left + KEYS_BOX.w, v.h - KEYS_BOX.bottom + 4]];
  const out: Label[] = [];
  const largest = places.reduce((m, p) => Math.max(m, p.size), 0);
  // Islands first, by their largest place, the islands largest first; then every other place by size.
  const byIsland = new Map<number, PlaceIn[]>();
  for (const p of places) { const l = byIsland.get(p.island); if (l) l.push(p); else byIsland.set(p.island, [p]); }
  const islands = [...byIsland.values()].map((ps) => ps.sort((p, q) => q.size - p.size || p.id - q.id))
    .sort((a, b) => b.reduce((n, p) => n + p.size, 0) - a.reduce((n, p) => n + p.size, 0) || a[0]!.id - b[0]!.id);
  const first = islands.map((ps) => ps[0]!);
  const rest = places.filter((p) => !first.includes(p)).sort((p, q) => q.size - p.size || p.id - q.id);
  const inMap = (b: Box) => b[0] >= x0 && b[1] >= y0 && b[2] <= x1 && b[3] <= y1;
  for (const p of [...first, ...rest]) {
    const { stamp, term } = nameParts(p.name, p.workspace);
    if (stamp === '' && term === '') continue;
    const sx = Math.round(toPxX(v, p.x)), sy = Math.round(toPxY(v, p.y));
    if (sx < x0 || sx > x1 || sy < y0 || sy > y1) continue;
    const height = String(p.size);
    // The large stamp first for the largest places; where it finds no open ground, the ordinary one.
    let at: Box | null = null, px = 11, track = 0, b = { w: 0, h: 0 };
    for (const size of p.big && stamp !== '' ? [BIG_PX, 11] : [11]) {
      px = size;
      track = px === BIG_PX ? BIG_TRACK : trackOf(p.size, largest, stamp.length);
      b = nameBlock(stamp, term, height, track, px);
      // Outward from the summit in rings, the sun's side first round each: the nearest open ground that holds the
      // whole block clear of every grain, every name and the neatline. Its leader is then as short as it can be.
      const start = Math.hypot(b.w, b.h) / 2;
      for (let d = start; d <= start + REACH && !at; d += RING) {
        for (const [ux, uy] of COMPASS) {
          const n = Math.hypot(ux, uy), cx = sx + (ux / n) * d, cy = sy + (uy / n) * d;
          const box: Box = [Math.round(cx - b.w / 2), Math.round(cy - b.h / 2), Math.round(cx - b.w / 2) + b.w, Math.round(cy - b.h / 2) + b.h];
          if (!inMap(box) || !raster.clear(box) || placed.some((q) => overlaps(box, q, NAME_ROOM))) continue;
          at = box; break;
        }
      }
      if (at) break;
    }
    if (!at) continue;
    placed.push(at);
    out.push({
      key: `p${p.id}`, kind: 'place', place: p.id, id: '', text: stamp, term, token: p.token, x: p.x, y: p.y,
      dx: at[0] - sx, dy: at[1] - sy, w: b.w, h: b.h, track, px, tone: p.size / Math.max(1, largest) >= 0.2 ? 'ink' : 'ink.soft', height, on: p.on,
    });
  }
  if (z >= TITLE_ZOOM) {
    const costliest = grains.filter((g) => Number.isFinite(g.cost) && titled(g.title)).sort((p, q) => q.cost - p.cost || (p.id < q.id ? -1 : 1));
    let n = 0;
    for (const g of costliest) {
      if (n >= TITLES) break;
      const text = fitTitle(g.title);
      if (text === '') continue;
      const w = Math.ceil(sansWidth(text, TITLE_PX, 500)) + 2 * BLOCK_PAD_Y, h = TITLE_LINE + 2 * BLOCK_PAD_Y;
      const gx = Math.round(toPxX(v, g.x)), gy = Math.round(toPxY(v, g.y));
      // Like a name: on the nearest open ground clear of every grain, outward from its grain, the sun's side
      // first; a leader joins it to its grain (draw.ts). In a dense core that may be beyond the island's edge.
      let at: Box | null = null;
      const start = g.r + 4 + Math.hypot(w, h) / 2;
      for (let d = start; d <= start + REACH && !at; d += RING) {
        for (const [ux, uy] of TITLE_COMPASS) {
          const n = Math.hypot(ux, uy), cx = gx + (ux / n) * d, cy = gy + (uy / n) * d;
          const box: Box = [Math.round(cx - w / 2), Math.round(cy - h / 2), Math.round(cx - w / 2) + w, Math.round(cy - h / 2) + h];
          if (!inMap(box) || !raster.clear(box) || placed.some((q) => overlaps(box, q, NAME_ROOM))) continue;
          at = box; break;
        }
      }
      if (!at) continue;
      placed.push(at);
      out.push({ key: `g${g.id}`, kind: 'title', place: -1, id: g.id, text, term: '', token: '', x: g.x, y: g.y, dx: at[0] - gx, dy: at[1] - gy, w, h, track: 0, px: TITLE_PX, tone: 'ink', height: '', on: false });
      n++;
    }
  }
  return out;
}
