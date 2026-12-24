import { atlasAt, layDial, loadAtlas, placeOf, squareOf, type AtlasData } from './data';
import { settingSaid } from './dial';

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
  /** The pull the dial was at when it was drawn, where that is not where the survey opens; else 0. A place is the same at all of them. */
  pull: number;
}

/** The part after `atlas:`, read; null when it is not a place or a claim (it is then words, and odd). */
export function readAtlasToken(body: string): AtlasToken | null {
  const m = body.trim().match(/^([^@\s]+)@([0-9a-f]{4,16})(?:~(\d{1,3}(?:\.\d{1,4})?))?$/i);
  if (!m) return null;
  const what = m[1]!, survey = m[2]!.toLowerCase();
  const place = what.match(/^c(\d{1,6})$/i);
  if (place) return m[3] === undefined ? { survey, place: Number(place[1]), poly: [], pull: 0 } : null;
  const parts = what.split(',');
  if (parts.length < 6 || parts.length % 2 !== 0 || parts.length > 2 * CLAIM_MAX) return null;
  const poly = parts.map((p) => (/^-?\d+(?:\.\d+)?$/.test(p) ? Number(p) : NaN));
  return poly.every(Number.isFinite) ? { survey, place: -1, poly, pull: Number(m[3] ?? 0) } : null;
}

const three = (v: number) => String(Math.round(v * 1000) / 1000);

/** A place's token on this survey. */
export const placeToken = (place: number, survey: string): string => `atlas:c${place}@${survey.slice(0, SURVEY_CHARS)}`;

/** A claim's token: its vertices to a thousandth of a sheet unit (at most CLAIM_MAX; the caller simplifies), and its `pull`. */
export function claimToken(poly: readonly number[], survey: string, pull = 0): string {
  const v = poly.slice(0, 2 * CLAIM_MAX);
  return `atlas:${v.map(three).join(',')}@${survey.slice(0, SURVEY_CHARS)}${pull === 0 ? '' : `~${pull}`}`;
}
/** The pull a claim drawn on `a` names: 0 where the survey opens. */
export const claimPull = (a: AtlasData): number => (a.dial && a.pull !== a.dial.stops[a.dial.opens]!.pull ? a.pull : 0);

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

/** The conversations a token keeps, on a survey that stands and is at the token's pull. */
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
  /** What it keeps; null when the atlas is not there (the filter then passes everything and says the ask failed). */
  found: Set<string> | null;
  failed: boolean;
  /** Drawn on another survey: it keeps nothing, turned over or not. */
  resurveyed: boolean;
}

const asked = new Map<string, { seq: number; found: Set<string> }>();

/** A token asked of the atlas, loaded once; each answer kept by token and survey. */
export async function askAtlas(t: AtlasToken): Promise<Asked> {
  const a = await loadAtlas();
  if (t.pull !== 0 && a.dial && standing(t, a)) await layDial();
  return atlasAnswer(t, a) ?? { found: null, failed: true, resurveyed: false };
}

/** The same, of a sheet already here; null when it has to be asked for at the token's pull. */
export function atlasAnswer(t: AtlasToken, sheet: AtlasData): Asked | null {
  if (sheet.status !== 'ready') return { found: null, failed: true, resurveyed: false };
  if (!standing(t, sheet)) return { found: new Set(), failed: false, resurveyed: true };
  const a = t.place >= 0 ? sheet : atlasAt(t.pull);
  if (!a) return null;
  const key = t.place >= 0 ? `c${t.place}@${t.survey}` : `${t.poly.join(',')}@${t.survey}~${t.pull}`;
  const kept = asked.get(key);
  if (kept && kept.seq === a.seq) return { found: kept.found, failed: false, resurveyed: false };
  const found = foundIn(t, a);
  asked.set(key, { seq: a.seq, found });
  return { found, failed: false, resurveyed: false };
}

/**
 * A token's nameplate: a place's reads IN and its name, a claim's reads CLAIM; one drawn on another survey
 * reads MAP REDRAWN. `a` is the atlas as loaded (its names), or one with none.
 */
export function atlasPlate(t: AtlasToken, resurveyed: boolean, negate: boolean, a: AtlasData): { kind: string; value: string } {
  if (resurveyed) return { kind: 'map redrawn', value: t.place >= 0 ? 'a place on an earlier map' : 'an area on an earlier map' };
  if (t.place < 0) {
    let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    for (let k = 0; k < t.poly.length; k += 2) {
      x0 = Math.min(x0, t.poly[k]!); x1 = Math.max(x1, t.poly[k]!);
      y0 = Math.min(y0, t.poly[k + 1]!); y1 = Math.max(y1, t.poly[k + 1]!);
    }
    // Its squares are those of the map it was drawn on.
    const on = atlasAt(t.pull) ?? a, extent = on.status === 'ready' ? on.extent : undefined, from = squareOf(x0, y0, extent), to = squareOf(x1, y1, extent);
    return { kind: negate ? 'outside area' : 'area', value: from === to ? from : `${from} to ${to}` };
  }
  const name = a.clusters.find((c) => c.id === t.place)?.name ?? '';
  return { kind: negate ? 'not in' : 'in', value: name !== '' ? name : 'a place on the map' };
}

/** What it asks for, in words, for its plate's tip: never its token, which is numbers. */
export function atlasAsks(t: AtlasToken, resurveyed: boolean, a: AtlasData): string {
  const { value } = atlasPlate(t, resurveyed, false, a);
  if (t.place < 0) return resurveyed ? 'An area on an earlier map' : `The area ${value} on the map${t.pull !== 0 && a.dial ? `, drawn with the dial at ${settingSaid(a.dial, t.pull)}` : ''}`;
  return resurveyed ? 'A place on an earlier map' : a.clusters.some((c) => c.id === t.place) ? `The place ${value} on the map` : 'A place on the map';
}

/** Why a place or a claim holds a conversation: the place it lies in, or that it is not on the sheet. */
export function atlasWhy(resurveyed: boolean, id: string, a: AtlasData): string {
  if (resurveyed) return 'an earlier map';
  const i = a.index.get(id);
  if (i === undefined) return 'not on the map';
  return placeOf(a, id)?.name || 'no place';
}
