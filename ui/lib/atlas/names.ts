// The names on the sheet: which print, and where, at the view as it last settled. Pure: no clock, no drawing.
//
// A place's name is a stamp at its summit with its spot height under it (a small triangle and the count of
// grains there, in Martian Mono). Large places first; one prints only where it overlaps nothing printed
// before it and stands inside the map; zoomed in, more find room. Close in (or with few grains in view),
// the costliest few kept grains in view carry their titles, set beside the grain where they overlap nothing.
// The view places each block from its anchor in sheet units and the offsets here, so a name moves with the
// ground under the hand and only the choice of which print waits for the view to settle.
import { monoWidth, sansWidth, stampWidth } from '../type';
import { COLLAR, toPxX, toPxY, type View } from './view';

/** A name's block: the stamp's line, the gap, the spot height's line (px). */
export const NAME_LINE = 12, HEIGHT_LINE = 13, NAME_PAD = 2, NAME_GAP = 1;
/** Room left between two names (px), and the map's area a name is given (px²): the whole sheet prints about one name a square this size, so it stays a map to read, not a list. */
export const NAME_ROOM = 6, NAME_AREA = 42000;
/** A title: Schibsted Grotesk 500 at 12 px on a 15 px line, at most this wide. */
export const TITLE_PX = 12, TITLE_LINE = 15, TITLE_MAX = 230;
/** Titles print zoomed in past this, at most TITLES of them; a title that is a bare command (`/clear`) or a word or two is not one. */
export const TITLE_ZOOM = 3, TITLES = 6;
export const titled = (s: string): boolean => { const t = s.trim(); return t.length >= 12 && !t.startsWith('/') && t.split(/\s+/).length >= 3; };
/** The sheet's keys stand in its lower left corner (atlas.contract `atlas-keys`): no name prints over them (px, from the box's corner). */
export const KEYS_BOX = { left: 28, bottom: 28, w: 200, h: 26 } as const;

export interface PlaceIn {
  id: number;
  name: string;
  size: number;
  /** Its summit, sheet units. */
  x: number;
  y: number;
  token: string;
  on: boolean;
}
export interface GrainIn { id: string; title: string; cost: number; x: number; y: number; r: number }

export interface Label {
  key: string;
  kind: string;
  place: number;
  id: string;
  text: string;
  token: string;
  x: number;
  y: number;
  dx: number;
  dy: number;
  w: number;
  h: number;
  track: number;
  tone: string;
  height: string;
  on: boolean;
  /** A two-part name's second part (its distinctive term), set quieter under the stamp; ''. */
  term: string;
}

type Box = [number, number, number, number];
const overlaps = (a: Box, b: Box, room: number) => a[0] < b[2] + room && b[0] < a[2] + room && a[1] < b[3] + room && b[1] < a[3] + room;

/** The longest stamp and term a name sets (characters); longer is cut at a word or a hyphen and ends in `.`. */
export const STAMP_MAX = 18, TERM_MAX = 24;
const cut = (s: string, max: number): string => {
  if (s.length <= max) return s;
  const at = Math.max(s.lastIndexOf('-', max - 1), s.lastIndexOf(' ', max - 1));
  return `${(at >= max / 2 ? s.slice(0, at) : s.slice(0, max - 1)).trim()}.`;
};
/**
 * A place's name as the sheet sets it. The wire's name is lowercase, its parts joined by ` / ` (the workspace
 * first when one holds most of the place, then a distinctive term): the first part is the stamp (Departure
 * Mono's ASCII capitals), the rest the term, set quieter beneath it in the telemetry face, as written.
 */
export function nameParts(name: string): { stamp: string; term: string } {
  const parts = name.split(' / ').map((p) => p.replace(/\s+/g, ' ').trim()).filter((p) => p !== '');
  if (parts.length === 0) return { stamp: '', term: '' };
  // ASCII only on the stamp: anything else is dropped (the face has no glyph for it).
  const stamp = cut(parts[0]!.toUpperCase().replace(/[^\x20-\x7e]/g, ''), STAMP_MAX);
  return { stamp, term: cut(parts.slice(1).join(' / '), TERM_MAX) };
}
export const stampOf = (name: string): string => nameParts(name).stamp;

/** The tracking a name is spaced by, by its place's size against the largest: wide for the big, tight for the small (whole px); a long name is never spaced. */
export function trackOf(size: number, largest: number, chars = 0): number {
  const share = largest > 0 ? size / largest : 0;
  if (chars > 12) return share >= 0.5 ? 1 : 0;
  return share >= 0.5 ? 3 : share >= 0.2 ? 1 : 0;
}

/** The name's key: the stamp in a 20 px box, 4 px padding and a 1.5 px border each side (atlas.contract `AtlasName`). */
export const KEY_PAD = 4 + 1.5;
/** The second line: the term (Martian Mono 11), a gap, the triangle (7 px), 2 px, the count. */
export const TERM_GAP = 5, TRIANGLE = 7;

/** A name's block: its width and height, and its offset from the summit (the second line's middle is the summit). */
export function nameBlock(text: string, height: string, track: number, term = ''): { w: number; h: number; dx: number; dy: number } {
  // The stamp's last letter carries no tracking after it (the view sets it on every letter but the box is counted so).
  const sw = stampWidth(text) + track * [...text].length + 2 * KEY_PAD;
  const hw = (term !== '' ? monoWidth(term, 11) + TERM_GAP : 0) + TRIANGLE + 2 + monoWidth(height, 11) + 4;
  const w = Math.ceil(Math.max(sw, hw)) + 2 * NAME_PAD;
  const h = NAME_LINE + NAME_GAP + HEIGHT_LINE + 2 * NAME_PAD;
  // Centred on the summit across; the spot height's triangle sits on the summit, its line's middle there.
  return { w, h, dx: -Math.round(w / 2), dy: -(NAME_PAD + NAME_LINE + NAME_GAP + Math.round(HEIGHT_LINE / 2)) };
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
  if (out === '') {
    // One long word: cut it by characters.
    for (const ch of clean) { if (sansWidth(`${out}${ch}…`, TITLE_PX, 500) > TITLE_MAX) break; out += ch; }
  }
  return `${out}…`;
}

/** Which names and titles print at a settled view, and where. */
export function labelsAt(v: View, places: readonly PlaceIn[], grains: readonly GrainIn[], z: number, inView: number): Label[] {
  const x0 = COLLAR + 2, y0 = COLLAR + 2, x1 = v.w - COLLAR - 2, y1 = v.h - COLLAR - 2;
  const placed: Box[] = [[KEYS_BOX.left - 4, v.h - KEYS_BOX.bottom - KEYS_BOX.h - 4, KEYS_BOX.left + KEYS_BOX.w, v.h - KEYS_BOX.bottom + 4]];
  const out: Label[] = [];
  const largest = places.reduce((m, p) => Math.max(m, p.size), 0);
  const ranked = [...places].sort((p, q) => q.size - p.size || p.id - q.id);
  const most = Math.max(4, Math.round(((x1 - x0) * (y1 - y0)) / NAME_AREA));
  for (const p of ranked) {
    if (out.length >= most) break;
    const { stamp: text, term } = nameParts(p.name);
    if (text === '') continue;
    const track = trackOf(p.size, largest, text.length);
    const height = String(p.size);
    const b = nameBlock(text, height, track, term);
    const ax = Math.round(toPxX(v, p.x)), ay = Math.round(toPxY(v, p.y));
    const box: Box = [ax + b.dx, ay + b.dy, ax + b.dx + b.w, ay + b.dy + b.h];
    if (box[0] < x0 || box[1] < y0 || box[2] > x1 || box[3] > y1) continue;
    if (placed.some((q) => overlaps(box, q, NAME_ROOM))) continue;
    placed.push(box);
    const share = largest > 0 ? p.size / largest : 0;
    out.push({
      key: `p${p.id}`, kind: 'place', place: p.id, id: '', text, token: p.token, x: p.x, y: p.y, dx: b.dx, dy: b.dy, w: b.w, h: b.h,
      track, tone: share >= 0.2 ? 'ink' : 'ink.soft', height, on: p.on, term,
    });
  }
  void inView;
  if (z >= TITLE_ZOOM) {
    const costliest = grains.filter((g) => Number.isFinite(g.cost) && titled(g.title)).sort((p, q) => q.cost - p.cost || (p.id < q.id ? -1 : 1));
    let n = 0;
    for (const g of costliest) {
      if (n >= TITLES) break;
      const text = fitTitle(g.title);
      if (text === '') continue;
      const w = Math.ceil(sansWidth(text, TITLE_PX, 500)) + 2 * NAME_PAD, h = TITLE_LINE + 2 * NAME_PAD;
      const gx = toPxX(v, g.x), gy = toPxY(v, g.y);
      // Right of the grain, its line's middle on the grain; else left.
      const tries: [number, number][] = [[Math.round(gx + g.r + 4), Math.round(gy - h / 2)], [Math.round(gx - g.r - 4 - w), Math.round(gy - h / 2)]];
      for (const [bx, by] of tries) {
        const box: Box = [bx, by, bx + w, by + h];
        if (box[0] < x0 || box[1] < y0 || box[2] > x1 || box[3] > y1) continue;
        if (placed.some((q) => overlaps(box, q, 3))) continue;
        placed.push(box);
        out.push({ key: `g${g.id}`, kind: 'title', place: -1, id: g.id, text, token: '', x: g.x, y: g.y, dx: bx - Math.round(gx), dy: by - Math.round(gy), w, h, track: 0, tone: 'ink', height: '', on: false, term: '' });
        n++;
        break;
      }
    }
  }
  return out;
}
