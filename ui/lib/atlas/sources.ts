// The atlas's sources: what the view reads of the sheet. Each answers from the atlas loaded once
// (lib/atlas/data.ts) and, for what the sift keeps, from the field's answer by its `seq`
// (lib/field/store.ts `targetsFor`), read only. Once the atlas and the corpus are known they answer at
// once, not a microtask later, so a move or a settle is one commit (README, "The hover card…").
//
//   atlasView   the sheet's status and datum, its places with what the sift keeps in each, the names that
//               print at the settled view, the legend, and a claim's papers
//   atlasLens   the grain under the pointer, for the loupe's card (`LoupeCard`)
//   atlasProbe  what the atlas's draw knows, for the journeys
import type { Result, Sources } from '../../app.contract.d.ts';
import { kinOf, loadCorpus, type Conversation } from '../corpus';
import { compact, dollars, longWhen } from '../format';
import { ATLAS_FACT_PX, CARD, fitCard, roomOf } from '../field/card';
import { monoWidth } from '../type';
import { HELD, targetsFor, type Targets } from '../field/store';
import { harnessKey, harnessName } from '../table';
import { atlasFor, latestAtlas, loadAtlas, pointsOf, squareOf, tallyOf, type AtlasData } from './data';
import { placeToken, readAtlasToken } from './mesh';
import { cardsOf, inViewRoom, labsOf, underNames } from './place';
import { claimOf, closeClaim, papersOf, NO_PAPERS } from './claim';
import { CLEARING_HIDES, KEYS_BOX, KNOCK, figureOf, labelsAt, ownersOf, placeNames, precede, titled, wordSpace, type GrainIn, type Label, type Pieces, type PlaceIn } from './names';
import { eachIn } from '../field/grid';
import { groundsOf } from './relief';
import { corpusOf, costSteps, keeps, surveyOf, UNPRICED, zMaxOf, type Survey } from './sheet';
import { BEAD_R, BEADS_OFF, SQUARE_HALF, WHOLE_Z, growOf, veilOf } from './draw-sizes';
import { drawnHalf, hotOf, lensCard, placeCard, ON_GRAIN, threadsOf } from './lens';
import { COLLAR, fitScale, frameBox, mapRect, toPxX, toPxY, toSheetX, toSheetY, viewOf, type View } from './view';

type AtlasView = Result<'atlasView'>;
type AtlasPlace = AtlasView['places'][number];
type Lens = Result<'atlasLens'>;

/** What the draw has done, for the probe. */
export const seen = { draws: 0, awake: 0, overDraws: 0, inView: 0, painted: 0, keptInView: 0, keptPainted: 0, beads: false, segments: 0, hot: '', labels: 0 };

/** The line the sheet says when it has nothing to draw, and the command it names. */
export function sayOf(status: string, hint: string): { said: string; run: string } {
  switch (status) {
    case 'ready': case '': return { said: '', run: '' };
    case 'building': return { said: 'The survey is being drawn; the sheet asks again every few seconds.', run: '' };
    case 'needs_rebuild': return { said: 'The index is out of date: run', run: hint || 'siftd embed' };
    case 'empty': return { said: 'The index holds nothing yet: run', run: hint || 'siftd embed' };
    default: return { said: 'Nothing is surveyed: run', run: hint || 'siftd embed' };
  }
}

/** The place tokens that stand or are drafted (`atlas:c7@…`), by cluster id. */
function placesOn(stack: string, draft: string, survey: string): Set<number> {
  const on = new Set<number>();
  for (const tok of [...(stack === '' ? [] : stack.split('|')), ...draft.split(/\s+/)]) {
    const t = tok.trim().replace(/^-/, '');
    if (!t.toLowerCase().startsWith('atlas:')) continue;
    const a = readAtlasToken(t.slice(6));
    if (a && a.place >= 0 && survey.toLowerCase().startsWith(a.survey)) on.add(a.place);
  }
  return on;
}

/** The places, with what the sift keeps in each (all of each before the field has answered), ranked by it. */
export function placesOf(a: AtlasData, t: Targets | undefined, w = 0, h = 0, on: ReadonlySet<number> = new Set()): AtlasPlace[] {
  const kept = new Map<number, number>(), cost = new Map<number, number>(), priced = new Map<number, number>();
  if (t) {
    const at = pointsOf(a, t.ids);
    for (let i = 0; i < t.n; i++) {
      const p = at[i]!;
      if (p < 0 || t.bay[i]! >= 0) continue;
      const c = a.cluster[p]!;
      kept.set(c, (kept.get(c) ?? 0) + 1);
      const dollarsOf = t.cost[i]!;
      if (Number.isFinite(dollarsOf)) { cost.set(c, (cost.get(c) ?? 0) + dollarsOf); priced.set(c, (priced.get(c) ?? 0) + 1); }
    }
  }
  const s = a.status === 'ready' && a.n > 0 ? surveyOf(a) : null;
  return a.clusters
    .map((c): AtlasPlace => {
      const top = s?.relief.summits.get(c.id);
      const x = top ? top.x : c.cx, y = top ? top.y : c.cy;
      const box = s?.relief.boxes.get(c.id);
      const g = box && w > 0 ? frameBox(a.extent, w, h, box[0], box[1], box[2], box[3]) : { x, y, z: 4 };
      return {
        id: c.id,
        token: placeToken(c.id, a.survey),
        name: c.name,
        terms: [...c.terms],
        workspace: c.workspace?.name ?? '',
        via: c.harness?.name ?? '',
        size: c.size,
        kept: t ? kept.get(c.id) ?? 0 : c.size,
        cost: (priced.get(c.id) ?? 0) > 0 ? dollars(cost.get(c.id)!) : '–',
        spent: (priced.get(c.id) ?? 0) > 0 ? Math.round(cost.get(c.id)! * 100) / 100 : -1,
        x, y,
        square: squareOf(x, y, a.extent),
        gx: Math.round(g.x * 1000) / 1000, gy: Math.round(g.y * 1000) / 1000, gz: Math.round(g.z * 1000) / 1000,
        on: on.has(c.id),
        // The workspace is the head only when the name begins with it (else both words are terms).
        head: c.workspace && c.name.startsWith(`${c.workspace.name} / `) ? c.workspace.name : '',
        term: c.workspace && c.name.startsWith(`${c.workspace.name} / `) ? c.name.slice(c.workspace.name.length + 3) : c.name,
      };
    })
    .sort((p, q) => q.kept - p.kept || q.size - p.size || p.id - q.id);
}

const pct = (v: number) => `${Math.round(v * 100)}%`;

/** The kept grains the sheet can show: kept by the sift and surveyed (every grain on it before the sift answers). */
export function shownOf(a: AtlasData, t: Targets | undefined): number {
  if (!t) return a.n;
  const at = pointsOf(a, t.ids);
  let n = 0;
  for (let i = 0; i < t.n; i++) if (at[i]! >= 0 && !(t.f[i]! & HELD)) n++;
  return n;
}

/** The costliest kept grains in a view, how many grains are in it, and the place holding the most kept there (-1 none) with how many. */
function grainsIn(a: AtlasData, t: Targets | undefined, corpus: readonly Conversation[] | null, v: View, z: number): { grains: GrainIn[]; inView: number; most: number; mostN: number; walk: string[] } {
  const r = mapRect(v.w, v.h);
  const x0 = toSheetX(v, r.x0), x1 = toSheetX(v, r.x1), y0 = toSheetY(v, r.y0), y1 = toSheetY(v, r.y1);
  const of = t ? corpusOf(a, t) : null;
  const steps = t ? costSteps(t.cost) : null;
  const cand: { p: number; cost: number }[] = [];
  const unpriced: number[] = [];
  // The kept in view by place: a count by cluster id (ids are whole numbers from 0; a larger one is counted aside).
  const count = new Int32Array(a.clusters.length + 1), aside = new Map<number, number>();
  let inView = 0;
  for (let p = 0; p < a.n; p++) {
    const x = a.x[p]!, y = a.y[p]!;
    if (x < x0 || x > x1 || y < y0 || y > y1) continue;
    inView++;
    // The kept in view, by place (every grain before the sift answers): IN VIEW names the place holding the most.
    const i = of ? of[p]! : -1;
    const kept = !t || (i >= 0 && !(t.f[i]! & HELD));
    const c = a.cluster[p]!;
    if (c >= 0 && kept) { if (c < count.length) count[c]!++; else aside.set(c, (aside.get(c) ?? 0) + 1); }
    if (!t || !kept) continue;
    if (!Number.isFinite(t.cost[i]!)) { unpriced.push(p); continue; }
    cand.push({ p, cost: t.cost[i]! });
  }
  cand.sort((p, q) => q.cost - p.cost || p.p - q.p);
  // The most kept, the lowest id of equals.
  let most = -1, mostN = 0;
  for (let c = 0; c < count.length; c++) if (count[c]! > mostN) { most = c; mostN = count[c]!; }
  for (const [c, n] of aside) if (n > mostN || (n === mostN && c < most)) { most = c; mostN = n; }
  const grains: GrainIn[] = [];
  for (const { p, cost } of cand.slice(0, 40)) {
    const i = of![p]!, c = corpus?.[i];
    if (!c || c.id !== a.ids[p]) continue;
    const st = steps![i]!, s = st === UNPRICED ? 1 : st;
    grains.push({ id: c.id, title: sheetTitleOf(c), cost, x: a.x[p]!, y: a.y[p]!, r: SQUARE_HALF[s]! * growOf(z) });
  }
  // The keys' walk: the kept in view, costliest first, the unpriced after them.
  const walk = [...cand.map((c) => c.p), ...unpriced].slice(0, 200).map((p) => a.ids[p]!);
  return { grains, inView, most, mostN, walk };
}

/** The largest a grain is ever drawn at a zoom (px from its centre): a kept bead of the costliest step, and its 1 px Day shadow. */
export const footOf = (z: number): number => BEAD_R[BEAD_R.length - 1]! * growOf(z) + 1;

/** The survey's first-level ground as pieces, once a survey: a name reads which place's ground it stands on. */
let pieced: { seq: number; pieces: Pieces | null } = { seq: -1, pieces: null };
function piecesOf(a: AtlasData, s: Survey): Pieces | null {
  if (pieced.seq === a.seq) return pieced.pieces;
  const g = s.relief.grid, levels = s.relief.levels;
  let pieces: Pieces | null = null;
  if (levels.length >= 1) {
    const { label, top } = groundsOf(g, levels[0]!);
    // A piece's first contour is drawn only where its ground reaches the second level (relief.ts `groundOn`).
    const drawn = new Uint8Array(top.length);
    for (let q = 0; q < top.length; q++) drawn[q] = levels.length >= 2 && top[q]! >= levels[1]! ? 1 : 0;
    pieces = { x0: g.x0, y0: g.y0, s: g.s, nx: g.nx, ny: g.ny, label, drawn };
    // Whose ground each piece is: a place may name itself from any island it holds the most of.
    pieces.owner = ownersOf(pieces, a.x, a.y, a.cluster, a.n);
  }
  pieced = { seq: a.seq, pieces };
  return pieces;
}

/**
 * Where the names stand at a zoom, once a survey, a sheet's size and a zoom: never re-placed for a sift, a draft
 * or a claim (names.ts `placeNames`). Bounded by every view this zoom can pan to; the keys kept clear when the view
 * cannot pan at all (`fixed`: then the zoom's names are the view's). The places as placed (`ins`), for the view's
 * own chance (names.ts `labelsAt`).
 */
let named: { key: string; names: Label[]; ins: PlaceIn[]; fixed: boolean } = { key: '', names: [], ins: [], fixed: true };
/** The names the view's own chance printed at the last settle, at the zoom `key` names. */
let viewed: { key: string; labels: Label[] } = { key: '', labels: [] };
/**
 * The zooms placed lately, the latest last (NAMED_KEPT of them): a zoom returned to (a wheel run back to the whole
 * sheet, `+` then `-`) is not placed again. The key is all a placement reads: the survey, the sheet's size, the zoom.
 */
const NAMED_KEPT = 12;
const namedKept: (typeof named)[] = [];

export function namesFor(a: AtlasData, s: Survey, w: number, h: number, v: View, z: number): Label[] {
  const key = `${a.seq}|${w}|${h}|${v.k}`;
  if (named.key === key) return named.names;
  const again = namedKept.findIndex((e) => e.key === key);
  if (again >= 0) {
    named = namedKept[again]!;
    namedKept.splice(again, 1);
    namedKept.push(named);
    return named.names;
  }
  const e = a.extent, hw = (w - 2 * COLLAR) / (2 * v.k), hh = (h - 2 * COLLAR) / (2 * v.k);
  const bound: [number, number, number, number] = [Math.min(e.cx - e.hx, e.cx - hw), Math.min(e.cy - e.hy, e.cy - hh), Math.max(e.cx + e.hx, e.cx + hw), Math.max(e.cy + e.hy, e.cy + hh)];
  const fixed = hw >= e.hx * (1 - 1e-9) && hh >= e.hy * (1 - 1e-9);
  // The keys at the one view there is, in sheet px.
  const ox = e.cx * v.k - w / 2, oy = e.cy * v.k - h / 2;
  const keys: [number, number, number, number] | null = fixed ? [ox + KEYS_BOX.left - 4, oy + h - KEYS_BOX.bottom - KEYS_BOX.h - 4, ox + KEYS_BOX.left + KEYS_BOX.w, oy + h - KEYS_BOX.bottom + 4] : null;
  const big = new Set([...a.clusters].sort((p, q) => q.size - p.size || p.id - q.id).slice(0, 5).map((c) => c.id));
  const ins: PlaceIn[] = [];
  const pieces = piecesOf(a, s);
  for (const c of a.clusters) {
    const top = s.relief.summits.get(c.id);
    const x = top ? top.x : c.cx, y = top ? top.y : c.cy;
    ins.push({ id: c.id, name: c.name, workspace: c.workspace?.name ?? '', size: c.size, x, y, island: s.relief.islands.get(c.id) ?? -1 - c.id, token: placeToken(c.id, a.survey), on: false, big: big.has(c.id) });
  }
  named = { key, names: placeNames(v.k, bound, ins, s.hits, footOf(z), pieces, keys, veilOf(z)), ins, fixed };
  namedKept.push(named);
  if (namedKept.length > NAMED_KEPT) namedKept.shift();
  return named.names;
}

/** A title printed on the sheet: a sub-agent by the task its parent gave it (its opening is its brief, "You are…"). */
const sheetTitleOf = (c: Conversation): string => (c.kin === 'subagent' && c.agentNote !== '' ? c.agentNote : titleOf(c));
const titleOf = (c: Conversation): string => (c.opening !== '' ? c.opening.slice(0, 160) : c.agent !== '' ? `${c.agent} · ${c.name}` : c.name);

const NO_CLAIM: AtlasView['claim'] = { ...NO_PAPERS, labs: [] };

/**
 * The names the view printed, for the draw: it knocks the linework out behind them, leaves a clearing's grains out,
 * and leads each to its summit. Each set the view prints is filed under a number (`AtlasView.names`, the same number
 * for the same names) and the canvases are handed that number, so a draw lays exactly the names the view shows,
 * whichever of the two runs first (an attended name, or a narrow sift's names, change the set with no other argument
 * of the draw changing).
 */
const placed: { id: number; seq: number; sig: string; labels: Label[] }[] = [];
let placedLast = 0;
function fileNames(seq: number, labels: Label[]): number {
  const sig = labels.map((l) => `${l.key}:${l.dx},${l.dy},${l.w},${l.h},${l.clearing ? 1 : 0}`).join('|');
  const hit = placed.find((e) => e.seq === seq && e.sig === sig);
  if (hit) { hit.labels = labels; return hit.id; }
  placed.push({ id: ++placedLast, seq, sig, labels });
  if (placed.length > 16) placed.shift();
  return placedLast;
}
/** The names filed under `id` (the latest filed when none is given) on survey `seq`. */
export const placedNames = (seq: number, id = -1): Label[] => {
  const e = id >= 0 ? placed.find((q) => q.id === id) : placed[placed.length - 1];
  return e && e.seq === seq ? e.labels : [];
};

/** A clearing's box in a view's px, grown by its veil `g`: a grain whose centre's px (rounded) lies inside is not drawn. */
export function veilBox(l: Label, v: View, g: number): [number, number, number, number] {
  const x0 = Math.round(toPxX(v, l.x)) + l.dx - g, y0 = Math.round(toPxY(v, l.y)) + l.dy - g;
  return [x0, y0, x0 + l.w + 2 * g, y0 + l.h + 2 * g];
}

/**
 * How many grains the printed clearings hide in a view: every grain of the survey (kept or held) whose centre's px
 * lies within `veilOf(z)` of a clearing's box, as the draw leaves them out.
 */
export function hiddenIn(s: Survey, labels: readonly Label[], v: View, z: number): number {
  const g = veilOf(z), X = s.hits.x, Y = s.hits.y, seen = new Set<number>();
  for (const l of labels) {
    if (!l.clearing) continue;
    const [x0, y0, x1, y1] = veilBox(l, v, g);
    eachIn(s.hits, toSheetX(v, x0 - 1), toSheetY(v, y0 - 1), toSheetX(v, x1 + 1), toSheetY(v, y1 + 1), (p) => {
      const px = Math.round(toPxX(v, X[p]!)), py = Math.round(toPxY(v, Y[p]!));
      if (px >= x0 && px <= x1 && py >= y0 && py <= y1) seen.add(p);
    });
  }
  return seen.size;
}

/**
 * The place of attention's rings at a view (A11): a square round each of its grains inside the map, at the largest
 * a grain is drawn at this zoom and 1.5 px more (`h` from the centre). Drawn whole or not at all: a ring whose square
 * meets a printed name's box grown by KNOCK px is left out, and counted (`under`), so the place card can say so.
 */
export function ringsOf(a: AtlasData, v: View, place: number, z: number, labels: readonly Label[]): { at: number[]; h: number; under: number } {
  const r = mapRect(v.w, v.h), h = Math.max(SQUARE_HALF[3]! * growOf(z), z <= WHOLE_Z ? 1 : 0) + 1.5;
  const boxes = labels.map((l) => { const x = Math.round(toPxX(v, l.x)) + l.dx, y = Math.round(toPxY(v, l.y)) + l.dy; return [x - KNOCK, y - KNOCK, x + l.w + KNOCK, y + l.h + KNOCK] as const; });
  const at: number[] = [];
  let under = 0;
  for (let p = 0; p < a.n; p++) {
    if (a.cluster[p] !== place) continue;
    const x = toPxX(v, a.x[p]!), y = toPxY(v, a.y[p]!);
    if (x < r.x0 || x > r.x1 || y < r.y0 || y > r.y1) continue;
    if (boxes.some((b) => x + h >= b[0] && x - h <= b[2] && y + h >= b[1] && y - h <= b[3])) { under++; continue; }
    at.push(x, y);
  }
  return { at, h, under };
}

/**
 * The kept grains in a view as the draw counts them for its beads (draw.ts `drawGrains`): every grain the sift keeps
 * (all of them before it answers) whose centre lies within the map and 6 px round it: as rounded px (`x`, `y`, where
 * the draw tests a clearing), and as drawn at zoom `z`, the bead's centre (`cx`, `cy`) and radius (`r`: its cost
 * step's; an unpriced one's ring to its outer edge).
 */
export function keptPx(a: AtlasData, t: Targets | undefined, v: View, z = 1): { x: Int32Array; y: Int32Array; cx: Float64Array; cy: Float64Array; r: Float64Array; n: number } {
  const r = mapRect(v.w, v.h), x0 = r.x0 - 6, x1 = r.x1 + 6, y0 = r.y0 - 6, y1 = r.y1 + 6;
  const of = t ? corpusOf(a, t) : null, half = v.w / 2 - v.cx * v.k, halfY = v.h / 2 - v.cy * v.k;
  const steps = t ? costSteps(t.cost) : null, grow = growOf(z);
  // Room for every grain, cut to those in view (no list grown a grain at a time).
  const xs = new Int32Array(a.n), ys = new Int32Array(a.n), cxs = new Float64Array(a.n), cys = new Float64Array(a.n), rs = new Float64Array(a.n);
  let n = 0;
  for (let p = 0; p < a.n; p++) {
    if (t) { const i = of![p]!; if (i < 0 || t.f[i]! & HELD) continue; }
    const x = a.x[p]! * v.k + half, y = a.y[p]! * v.k + halfY;
    if (x < x0 || x > x1 || y < y0 || y > y1) continue;
    const st = steps ? steps[of![p]!]! : 0;
    xs[n] = Math.round(x); ys[n] = Math.round(y); cxs[n] = x; cys[n] = y;
    rs[n] = st === UNPRICED ? Math.max(1.2, BEAD_R[1]! * grow - 0.5) + 0.5 : BEAD_R[st]! * grow;
    n++;
  }
  return { x: xs.subarray(0, n), y: ys.subarray(0, n), cx: cxs.subarray(0, n), cy: cys.subarray(0, n), r: rs.subarray(0, n), n };
}

/** Whether a disc (px) meets a box (px): the box's nearest point to its centre lies inside it. */
const discMeets = (b: readonly number[], x: number, y: number, r: number): boolean => {
  const dx = Math.max(b[0]! - x, 0, x - b[2]!), dy = Math.max(b[1]! - y, 0, y - b[3]!);
  return dx * dx + dy * dy < r * r;
};

/**
 * How many kept beads (`keptPx`) a box (px) meets, and whether any does (`stop` 1): a bead's whole disc counts, and its
 * Day shadow 1 px down and right with it (tested by Night too, so the two print the same names).
 */
const keptMeet = (k: ReturnType<typeof keptPx>, b: readonly number[], stop = Infinity): number => {
  let n = 0;
  for (let i = 0; i < k.n && n < stop; i++) if (discMeets(b, k.cx[i]!, k.cy[i]!, k.r[i]!) || discMeets(b, k.cx[i]! + 1, k.cy[i]! + 1, k.r[i]!)) n++;
  return n;
};

/**
 * A narrow sift's kept beads are whole (A10, R5-2). While the kept are drawn as beads (BEADS_OFF or fewer kept in
 * view, so whichever way the draw's hysteresis stands), a name on a clearing whose plate (its box and veil) meets a
 * kept bead's disc is not printed at this view: the names that print are the unsifted ones, each in its own box, less
 * those. (A name on open ground is clear of every grain by more than a bead.) Under a broader sift nothing steps down.
 */
export function siftedNames(labels: readonly Label[], kept: ReturnType<typeof keptPx>, v: View, g: number): Label[] {
  return kept.n <= BEADS_OFF ? labels.filter((l) => !l.clearing || keptMeet(kept, veilBox(l, v, g), 1) === 0) : [...labels];
}

/** How many kept grains the printed clearings hide: those whose rounded centre lies in a clearing's box and veil. */
export function keptHiddenIn(labels: readonly Label[], kept: ReturnType<typeof keptPx>, v: View, g: number): number {
  const boxes = labels.filter((l) => l.clearing).map((l) => veilBox(l, v, g));
  if (boxes.length === 0) return 0;
  // Each kept grain once, in any box. A grain's px are whole, so the boxes over each whole row y (those from
  // ceil(top) to floor(bottom)) are all a grain on that row is tested against.
  let y0 = Infinity, y1 = -Infinity;
  for (const b of boxes) { y0 = Math.min(y0, Math.ceil(b[1])); y1 = Math.max(y1, Math.floor(b[3])); }
  if (y1 < y0) return 0;
  const over: (readonly number[])[][] = Array.from({ length: y1 - y0 + 1 }, () => []);
  for (const b of boxes) for (let y = Math.ceil(b[1]); y <= Math.floor(b[3]); y++) over[y - y0]!.push(b);
  let under = 0;
  for (let i = 0; i < kept.n; i++) {
    const y = kept.y[i]!;
    if (y < y0 || y > y1) continue;
    const x = kept.x[i]!;
    for (const b of over[y - y0]!) if (x >= b[0] && x <= b[2]) { under++; break; }
  }
  return under;
}

export function sheetView(a: AtlasData, t: Targets | undefined, corpus: readonly Conversation[] | null, w: number, h: number, vx: number, vy: number, vz: number, claim: string, stack: string, draft: string, attend = -1, ahead = attend): AtlasView {
  const say = sayOf(a.status, a.hint);
  const ready = a.status === 'ready' && a.n > 0;
  const s = ready ? surveyOf(a) : null;
  const on = ready ? placesOn(stack, draft, a.survey) : new Set<number>();
  const places = ready ? placesOf(a, t, w, h, on) : [];
  let labels: AtlasView['labels'] = [];
  let walk: string[] = [];
  let inView = '';
  let inViewKept = 0;
  let hidden = 0, hiddenKept = -1, names = 0, heedUnder = 0;
  if (ready && w > 0 && h > 0) {
    const v = viewOf(a.extent, w, h, vx, vy, vz, zMaxOf(a, w, h));
    const z = v.k / fitScale(a.extent, w, h);
    const { grains, most, mostN, walk: walking } = grainsIn(a, t, corpus, v, z);
    walk = walking;
    // Where the names stand is the survey's, the size's and the zoom's (and, at the view's edge, the view's); only
    // whether a name is in the sift is the sift's.
    const zoomNames = namesFor(a, s!, w, h, v, z);
    const chance = named.fixed ? null : { places: named.ins, pieces: piecesOf(a, s!), veil: veilOf(z), cap: CLEARING_HIDES, prior: viewed.key === named.key ? viewed.labels : [] };
    const printed = labelsAt(v, zoomNames, grains, z, s!.hits, footOf(z), chance);
    const zoom = new Map(zoomNames.map((l) => [l.place, l]));
    viewed = { key: named.key, labels: printed.filter((l) => l.kind === 'place' && zoom.get(l.place) !== l) };
    // Under a standing sift or a draft, a narrow sift's kept beads are whole (A10, R5-2): a name whose plate would
    // meet one does not print here; the rest stand where they stood.
    const sifted = stack !== '' || draft !== '', keptIn = new Map(places.map((p) => [p.id, p]));
    const kept = sifted ? keptPx(a, t, v, z) : null, g = veilOf(z);
    const standing = kept ? siftedNames(printed, kept, v, g) : printed;
    // The place a row or the card holds (`ahead`; G4, A13) prints ahead of every other name while it has it, on a
    // clearing if need be. It is placed afresh while it has attention, by the same test (a clearing whose plate meets
    // a narrow sift's kept bead is passed over for the next least), so under a sift it may stand elsewhere (R5-2). A
    // name attended under the pointer is not placed again: it prints where it prints, and when it steps down the App
    // lets it go (R5-1). The canvases draw the names this view files (`names`), so its clearing's grains are left out
    // with it.
    const heeded = ahead >= 0 ? named.ins.find((p) => p.id === ahead) : undefined;
    const forbid = kept && kept.n <= BEADS_OFF ? (b: readonly number[]) => keptMeet(kept, [b[0]! - g, b[1]! - g, b[2]! + g, b[3]! + g], 1) > 0 : undefined;
    const shown = heeded ? precede(v, standing, heeded, named.ins, s!.hits, footOf(z), piecesOf(a, s!), g, forbid) : standing;
    const at = shown.map((l) => (l.kind !== 'place' || on.has(l.place) === l.on ? l : { ...l, on: on.has(l.place) }));
    names = fileNames(a.seq, at);
    hidden = hiddenIn(s!, at, v, z);
    hiddenKept = kept ? keptHiddenIn(at, kept, v, g) : -1;
    // The place of attention's grains whose rings the names cover (A11): its card says how many.
    if (attend >= 0) heedUnder = ringsOf(a, v, attend, z, at).under;
    // The names answer the sift: under a standing sift or a draft, kept of size; a place keeping nothing is quiet.
    labels = at.map((l) => {
      const p = keptIn.get(l.place), kept = p ? p.kept : 0, size = p ? p.size : 0;
      return {
        key: l.key, kind: l.kind, place: l.place, id: l.id, text: l.text, token: l.token, x: l.x, y: l.y, dx: l.dx, dy: l.dy, w: l.w, h: l.h, track: l.track, tone: l.tone,
        height: l.height, figure: l.kind === 'place' ? figureOf(kept, size, sifted) : '', fw: l.fw, space: l.kind === 'place' ? wordSpace(l.termPx) : 0, none: l.kind === 'place' && sifted && kept === 0,
        on: l.on, term: l.term, term2: l.term2, px: l.px, termPx: l.termPx, clearing: l.clearing,
      };
    });
    // The title block says whose ground the view is, at every view whether names print or not (F15): the place holding
    // the most kept grains here.
    inView = most >= 0 ? a.clusters.find((c) => c.id === most)?.name ?? '' : '';
    inViewKept = most >= 0 ? mostN : 0;
  }
  const poly = closeClaim(claimOf(claim));
  const papers = ready && poly.length >= 6 ? papersOf(poly, a, t, corpus, (x, y) => squareOf(x, y, a.extent)) : NO_CLAIM;
  seen.labels = labels.length;
  return {
    seq: a.seq,
    status: a.status,
    said: say.said,
    run: say.run,
    survey: a.survey,
    method: a.method,
    dims: a.dims,
    neighboursKept: a.neighboursKept,
    points: a.n,
    indexed: a.indexed,
    total: a.total,
    placedLater: a.placedLater,
    unplaced: a.unplaced.length,
    shown: ready ? shownOf(a, t) : 0,
    // What the sheet does not show: pending (`siftd embed` would place it) and empty (nothing to survey).
    surveyed: ready ? tallyOf(a).surveyed : '',
    unsurveyed: ready ? tallyOf(a).pending : 0,
    empty: ready ? tallyOf(a).empty : 0,
    // The margin's own readings (lib/atlas/place.ts): the labs of the grains the sheet shows, the IN VIEW line's
    // count and room, and each place's card.
    labs: ready ? labsOf(a, t, corpus) : [],
    inViewKept,
    inViewRoom: ready ? inViewRoom(a) : 0,
    cards: ready ? underNames(cardsOf(a, corpus, places, stack !== '' || draft !== ''), attend, heedUnder) : [],
    inView,
    places,
    homeX: a.extent.cx,
    homeY: a.extent.cy,
    spanX: 2 * a.extent.hx,
    spanY: 2 * a.extent.hy,
    zoomMax: ready && w > 0 && h > 0 ? zMaxOf(a, w, h) : 64,
    cell: s ? s.relief.cell : 0,
    levels: s ? s.relief.levels.join(' ') : '',
    index: s && s.relief.levels.length >= 5 ? s.relief.levels[4]! : 0,
    datum: a.method !== '' ? `${a.method.toUpperCase()} OF ${a.dims} DIMS` : '',
    kept10: a.neighboursKept >= 0 ? `${pct(a.neighboursKept)} OF 10 NEAREST KEPT` : '',
    walk,
    labels,
    hidden,
    hiddenKept,
    names,
    heed: attend,
    claim: { token: papers.token, count: papers.count, kept: papers.kept, cost: papers.cost, squares: papers.squares, labs: papers.labs },
  };
}

// The corpus once loaded (it is loaded once and kept): known here so the view and the card answer at once.
let known: readonly Conversation[] | null = null;

export const atlasView: Sources['atlasView'] = (args) => {
  const [fieldSeq, w, h, vx, vy, vz, claim, stack, draft, attend, ahead] = args as unknown as [number, number, number, number, number, number, string, string, string, number | undefined, number | undefined];
  // The sheet does not wait for the corpus: it is drawn as soon as the atlas is in (every grain kept, in slate,
  // until the sift answers), and the titles and a claim's labs follow when the corpus is known.
  if (!known) void loadCorpus().then((all) => { known = all; });
  const a = latestAtlas();
  if (a.seq > 0 && a.status !== 'building') return sheetView(a, targetsFor(fieldSeq), known, w, h, vx, vy, vz, claim, stack, draft, attend ?? -1, ahead ?? attend ?? -1);
  return loadAtlas().then((b) => sheetView(b, targetsFor(fieldSeq), known, w, h, vx, vy, vz, claim, stack, draft, attend ?? -1, ahead ?? attend ?? -1));
};

// ---- The card ---------------------------------------------------------------------------------------------

const NO_LENS: Lens = { id: '', x: 0, y: 0, title: '', workspace: '', via: '', viaName: '', by: '', ore: '', model: '', when: '', took: '', tokens: '', cost: '', cache: '', agents: '', errors: '', branch: '', kin: '', near: false, fresh: 0, spill: false, w: 0, h: 0, eh: CARD.eyebrow, cx: 0, cy: 0, lines: 1, lineage: false, cross: false, place: '', placeLines: 0 };

/** A duration in words: "40 s", "12 min", "2 h 5 min", "3 d" (as the pan's card says it). */
export function took(ms: number): string {
  if (!(ms > 0)) return '';
  const s = Math.round(ms / 1000);
  if (s < 60) return `${s} s`;
  const m = Math.round(s / 60);
  if (m < 60) return `${m} min`;
  const h = Math.floor(m / 60);
  if (h < 48) return m % 60 === 0 ? `${h} h` : `${h} h ${m % 60} min`;
  return `${Math.round(h / 24)} d`;
}
const cacheShare = (u: Conversation['usage']): string => (u && u.input > 0 ? `${Math.round((u.cacheRead / u.input) * 100)}% cache` : '');

let card = { seq: -1, p: -1, fresh: 0, lens: NO_LENS };

/** The loupe card's place line: the stamp `IN` (two 7 px letters) and its 6 px gap before it; the gap above it (px). */
export const PLACE_STAMP = 20, PLACE_GAP = 4;

/**
 * The place a grain is in, as the loupe's card says it: its name, its square (where its name and triangle stand) and
 * its size, `vertex / tick · D5 · 734`; broken at spaces into lines of at most `room` px in the 11 px telemetry face,
 * never cut (a word longer than the room keeps its own line). No place, no line.
 */
export function placeLineOf(a: AtlasData, p: number, room: number): { text: string; lines: number } {
  const id = a.cluster[p] ?? -1, c = id >= 0 ? a.clusters.find((q) => q.id === id) : undefined;
  if (!c) return { text: '', lines: 0 };
  const top = surveyOf(a).relief.summits.get(c.id);
  const words = `${c.name.replace(/\s+/g, ' ').trim()} · ${squareOf(top ? top.x : c.cx, top ? top.y : c.cy, a.extent)} · ${c.size}`.split(' ');
  const out: string[] = [];
  for (const wd of words) {
    const last = out.length - 1;
    if (last >= 0 && monoWidth(`${out[last]} ${wd}`, 11) <= room) out[last] = `${out[last]} ${wd}`;
    else out.push(wd);
  }
  return { text: out.join('\n'), lines: out.length };
}

function lensOf(args: unknown[], all: readonly Conversation[]): Lens {
  const [px, py, ax, ay, az, seq, fieldSeq, offset, w, h] = args as number[];
  const key = String(args[10] ?? '');
  const a = atlasFor(seq!);
  if (!a || a.status !== 'ready' || (px! < 0 && key === '') || !(w! > 0)) { seen.hot = ''; return NO_LENS; }
  const t = targetsFor(fieldSeq!);
  const v = viewOf(a.extent, w!, h!, ax!, ay!, az!, zMaxOf(a, w!, h!));
  // The keys' walk names a grain (`j`, `k`); else the pointer picks one.
  const p = key !== '' ? a.index.get(key) ?? -1 : hotOf(a, t, v, px!, py!);
  if (p < 0) { seen.hot = ''; return NO_LENS; }
  const of = t ? corpusOf(a, t) : null;
  const i = of ? of[p]! : -1;
  const c = i >= 0 ? all[i] : undefined;
  if (!c || c.id !== a.ids[p]) { seen.hot = ''; return NO_LENS; }
  seen.hot = c.id;
  const gx = (a.x[p]! - v.cx) * v.k + v.w / 2, gy = (a.y[p]! - v.cy) * v.k + v.h / 2;
  const z = v.k / fitScale(a.extent, w, h);
  const near = key !== '' || Math.hypot(gx - px!, gy - py!) <= Math.max(ON_GRAIN, drawnHalf(t, of, p, z, false) + 3);
  if (card.seq !== a.seq || card.p !== p || lensCard(a.seq, p) === null) {
    const kids = kinOf(all).get(c.id)?.length ?? 0;
    // Its title through `titled()`, as the sheet's are: a harness preamble (or a bare command) shows the workspace.
    const said = titleOf(c);
    const fitted = fitCard({
      title: (titled(said) ? said : c.name).slice(0, 120),
      via: c.harness === 'unknown' ? '' : harnessName(c.harness),
      model: c.model === 'unknown' ? '' : c.model,
      workspace: c.name,
      when: longWhen(c.at, offset!),
      took: took(c.ended - c.at),
      tokens: `${compact(c.tokens)} tokens`,
      cost: c.cost === null ? '–' : dollars(c.cost),
      cache: cacheShare(c.usage),
      agents: kids > 0 ? `◆${kids} sub-agent${kids === 1 ? '' : 's'}` : c.kin === 'subagent' ? `sub-agent${c.agent !== '' ? `: ${c.agent}` : ''}` : '',
      errors: c.errors > 0 ? `${c.errors}† failed call${c.errors === 1 ? '' : 's'}` : '',
      branch: c.branch,
    }, ATLAS_FACT_PX);
    // The place the grain is in (G4): `IN vertex / tick · D5 · 734`, on as many lines as its words take.
    const pl = placeLineOf(a, p, roomOf(fitted.w) - PLACE_STAMP);
    const ch = fitted.h + (pl.lines > 0 ? PLACE_GAP + pl.lines * CARD.row : 0);
    const th = threadsOf(a, t, p);
    const ends = [...th.near, ...th.kin].map((q) => [(a.x[q]! - v.cx) * v.k + v.w / 2, (a.y[q]! - v.cy) * v.k + v.h / 2] as const);
    const at = placeCard(a.seq, p, Math.round(gx), Math.round(gy), fitted.w, ch, w!, h!, ends);
    const f = fitted.facts;
    card = {
      seq: a.seq, p, fresh: card.fresh + 1,
      lens: {
        id: c.id, x: Math.round(gx), y: Math.round(gy), title: f.title, workspace: f.workspace, via: harnessKey(c.harness), viaName: f.via, by: c.vendor, ore: c.ore,
        model: f.model, when: f.when, took: f.took, tokens: f.tokens, cost: f.cost, cache: f.cache, agents: f.agents, errors: f.errors, branch: f.branch, kin: c.kin,
        near: false, fresh: card.fresh + 1, spill: false, w: fitted.w, h: ch, eh: CARD.eyebrow, cx: at.x, cy: at.y, lines: fitted.lines, lineage: fitted.lineage, cross: false,
        place: pl.text, placeLines: pl.lines,
      },
    };
  }
  return near === card.lens.near ? card.lens : { ...card.lens, near };
}

export const atlasLens: Sources['atlasLens'] = (args) => {
  const list = args as unknown as unknown[];
  return known ? lensOf(list, known) : loadCorpus().then((all) => { known = all; return lensOf(list, all); });
};

export const atlasProbe: Sources['atlasProbe'] = () => {
  const a = latestAtlas();
  return {
    seq: a.seq, status: a.status, points: a.n, places: a.clusters.length, draws: seen.draws, awake: seen.awake,
    overDraws: seen.overDraws, inView: seen.inView, beads: seen.beads, segments: seen.segments, hot: seen.hot, labels: seen.labels,
  };
};

export { keeps, threadsOf };
