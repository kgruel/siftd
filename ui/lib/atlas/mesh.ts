// The atlas mesh: one token that keeps the conversations in a place on the sheet, or inside a claim drawn
// on it. It survives `canon()` (lower case) and the `|`-joined `?m=`: no spaces, at most about 400
// characters, ending in the survey it was drawn on.
//
//   atlas:c7@5f1c9a                                a place: the wire's cluster 7
//   atlas:412.377,455.301,430.1,470,401.5,480@5f1c9a  a claim: a polygon in sheet units (lib/atlas/data.ts), 3 to 24 vertices
//
// It is evaluated like `near`: a `found` set made once from the loaded atlas (place membership, or point
// in polygon), then `passes` reads the set. A token drawn on another survey keeps nothing, turned over or
// not, and its nameplate says RESURVEYED: it never quietly keeps something else.
import { loadAtlas, placeOf, squareOf, type AtlasData } from './data';

/** How much of the survey id a token carries. */
export const SURVEY_CHARS = 6;
/** The most vertices a claim keeps (simplify before writing more). */
export const CLAIM_MAX = 24;

export interface AtlasToken {
  /** The survey prefix it was drawn on. */
  survey: string;
  /** A place's cluster id, or -1 for a claim. */
  place: number;
  /** A claim's vertices, x and y by turns, in sheet units; [] for a place. */
  poly: number[];
}

/** The part after `atlas:`, read; null when it is not a place or a claim (it is then words, and odd). */
export function readAtlasToken(body: string): AtlasToken | null {
  const m = body.trim().match(/^([^@\s]+)@([0-9a-f]{4,16})$/i);
  if (!m) return null;
  const what = m[1]!, survey = m[2]!.toLowerCase();
  const place = what.match(/^c(\d{1,6})$/i);
  if (place) return { survey, place: Number(place[1]), poly: [] };
  const parts = what.split(',');
  if (parts.length < 6 || parts.length % 2 !== 0 || parts.length > 2 * CLAIM_MAX) return null;
  const poly = parts.map((p) => (/^-?\d+(?:\.\d+)?$/.test(p) ? Number(p) : NaN));
  return poly.every(Number.isFinite) ? { survey, place: -1, poly } : null;
}

const three = (v: number) => String(Math.round(v * 1000) / 1000);

/** A place's token on this survey. */
export const placeToken = (place: number, survey: string): string => `atlas:c${place}@${survey.slice(0, SURVEY_CHARS)}`;

/** A claim's token: its vertices to a thousandth of a sheet unit (at most CLAIM_MAX; the caller simplifies). */
export function claimToken(poly: readonly number[], survey: string): string {
  const v = poly.slice(0, 2 * CLAIM_MAX);
  return `atlas:${v.map(three).join(',')}@${survey.slice(0, SURVEY_CHARS)}`;
}

/** Whether a point is inside a polygon (x and y by turns): an even-odd ray cast, so a self-crossing claim is read as drawn. */
export function inPolygon(px: number, py: number, poly: readonly number[]): boolean {
  let inside = false;
  const n = poly.length / 2;
  for (let i = 0, j = n - 1; i < n; j = i++) {
    const xi = poly[2 * i]!, yi = poly[2 * i + 1]!, xj = poly[2 * j]!, yj = poly[2 * j + 1]!;
    if ((yi > py) !== (yj > py) && px < ((xj - xi) * (py - yi)) / (yj - yi) + xi) inside = !inside;
  }
  return inside;
}

/** Whether the token was drawn on the survey that stands now. */
export const standing = (t: AtlasToken, a: AtlasData): boolean => a.status === 'ready' && a.survey !== '' && a.survey.toLowerCase().startsWith(t.survey);

/** The conversations a token keeps, on a survey that stands. */
export function foundIn(t: AtlasToken, a: AtlasData): Set<string> {
  const out = new Set<string>();
  if (t.place >= 0) {
    for (let i = 0; i < a.n; i++) if (a.cluster[i] === t.place) out.add(a.ids[i]!);
    return out;
  }
  let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
  for (let k = 0; k < t.poly.length; k += 2) {
    x0 = Math.min(x0, t.poly[k]!); x1 = Math.max(x1, t.poly[k]!);
    y0 = Math.min(y0, t.poly[k + 1]!); y1 = Math.max(y1, t.poly[k + 1]!);
  }
  for (let i = 0; i < a.n; i++) {
    const x = a.x[i]!, y = a.y[i]!;
    if (x >= x0 && x <= x1 && y >= y0 && y <= y1 && inPolygon(x, y, t.poly)) out.add(a.ids[i]!);
  }
  return out;
}

export interface Asked {
  /** What it keeps; null when the atlas is not there (the mesh then passes everything and says the ask failed). */
  found: Set<string> | null;
  failed: boolean;
  /** Drawn on another survey: it keeps nothing, turned over or not. */
  resurveyed: boolean;
}

const asked = new Map<string, { seq: number; found: Set<string> }>();

/** A token asked of the atlas, loaded once; each answer kept by token and survey. */
export async function askAtlas(t: AtlasToken): Promise<Asked> {
  const a = await loadAtlas();
  if (a.status !== 'ready') return { found: null, failed: true, resurveyed: false };
  if (!standing(t, a)) return { found: new Set(), failed: false, resurveyed: true };
  const key = t.place >= 0 ? `c${t.place}@${t.survey}` : `${t.poly.join(',')}@${t.survey}`;
  const kept = asked.get(key);
  if (kept && kept.seq === a.seq) return { found: kept.found, failed: false, resurveyed: false };
  const found = foundIn(t, a);
  asked.set(key, { seq: a.seq, found });
  return { found, failed: false, resurveyed: false };
}

/**
 * A token's nameplate: a place's reads IN and its name, a claim's reads CLAIM; one drawn on another survey
 * reads RESURVEYED. `a` is the atlas as loaded (its names), or one with none.
 */
export function atlasPlate(t: AtlasToken, resurveyed: boolean, negate: boolean, a: AtlasData): { kind: string; value: string } {
  if (resurveyed) return { kind: 'resurveyed', value: t.place >= 0 ? 'a place on an earlier sheet' : 'a claim on an earlier sheet' };
  if (t.place < 0) {
    // A claim by the index grid's squares it spans (`C4 to E6`), as the gazetteer cites a place.
    let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    for (let k = 0; k < t.poly.length; k += 2) {
      x0 = Math.min(x0, t.poly[k]!); x1 = Math.max(x1, t.poly[k]!);
      y0 = Math.min(y0, t.poly[k + 1]!); y1 = Math.max(y1, t.poly[k + 1]!);
    }
    const from = squareOf(x0, y0, a.status === 'ready' ? a.extent : undefined), to = squareOf(x1, y1, a.status === 'ready' ? a.extent : undefined);
    return { kind: negate ? 'outside claim' : 'claim', value: from === to ? from : `${from} to ${to}` };
  }
  const name = a.clusters.find((c) => c.id === t.place)?.name ?? '';
  return { kind: negate ? 'not in' : 'in', value: name !== '' ? name : 'a place on the sheet' };
}

/** Why a place or a claim holds a conversation: the place it lies in, or that it is not on the sheet. */
export function atlasWhy(resurveyed: boolean, id: string, a: AtlasData): string {
  if (resurveyed) return 'an earlier sheet';
  const i = a.index.get(id);
  if (i === undefined) return 'not on the sheet';
  return placeOf(a, id)?.name || 'no place';
}
