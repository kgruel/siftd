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
import { compact, dollars, group, longWhen } from '../format';
import { CARD, fitCard } from '../field/card';
import { HELD, targetsFor, type Targets } from '../field/store';
import { harnessKey, harnessName } from '../table';
import { atlasFor, latestAtlas, loadAtlas, pointsOf, squareOf, type AtlasData } from './data';
import { placeToken, readAtlasToken } from './mesh';
import { claimOf, closeClaim, papersOf, NO_PAPERS } from './claim';
import { KEYS_BOX, NAMES_MODES, labelsAt, pieceAt, placeNames, type GrainIn, type Label, type NamesMode, type Pieces, type PlaceIn } from './names';
import { groundsOf } from './relief';
import { corpusOf, costSteps, keeps, surveyOf, UNPRICED, zMaxOf, type Survey } from './sheet';
import { BEAD_R, SQUARE_HALF, growOf } from './draw-sizes';
import { drawnHalf, hotOf, lensCard, placeCard, ON_GRAIN, threadsOf } from './lens';
import { COLLAR, fitScale, frameBox, mapRect, toSheetX, toSheetY, viewOf, type View } from './view';

type AtlasView = Result<'atlasView'>;
type AtlasPlace = AtlasView['places'][number];
type Lens = Result<'atlasLens'>;

/** What the draw has done, for the probe. */
export const seen = { draws: 0, awake: 0, overDraws: 0, inView: 0, painted: 0, beads: false, segments: 0, hot: '', labels: 0 };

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
  // Its station: its rank by survey size (1 the largest), the number the sketch's `stations` sets by its triangle.
  const station = new Map([...a.clusters].sort((p, q) => q.size - p.size || p.id - q.id).map((c, i) => [c.id, i + 1]));
  return a.clusters
    .map((c): AtlasPlace => {
      const top = s ? anchorOf(a, s, c.id) : undefined;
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
        x, y,
        square: squareOf(x, y, a.extent),
        gx: Math.round(g.x * 1000) / 1000, gy: Math.round(g.y * 1000) / 1000, gz: Math.round(g.z * 1000) / 1000,
        on: on.has(c.id),
        // The workspace is the head only when the name begins with it (else both words are terms).
        head: c.workspace && c.name.startsWith(`${c.workspace.name} / `) ? c.workspace.name : '',
        term: c.workspace && c.name.startsWith(`${c.workspace.name} / `) ? c.name.slice(c.workspace.name.length + 3) : c.name,
        station: station.get(c.id) ?? 0,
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

/** The costliest kept grains in a view, how many grains are in it, and the place that holds the most of them (-1 none). */
function grainsIn(a: AtlasData, t: Targets | undefined, corpus: readonly Conversation[] | null, v: View, z: number): { grains: GrainIn[]; inView: number; most: number; walk: string[] } {
  const r = mapRect(v.w, v.h);
  const x0 = toSheetX(v, r.x0), x1 = toSheetX(v, r.x1), y0 = toSheetY(v, r.y0), y1 = toSheetY(v, r.y1);
  const of = t ? corpusOf(a, t) : null;
  const steps = t ? costSteps(t.cost) : null;
  const cand: { p: number; cost: number }[] = [];
  const unpriced: number[] = [];
  const count = new Map<number, number>();
  let inView = 0;
  for (let p = 0; p < a.n; p++) {
    const x = a.x[p]!, y = a.y[p]!;
    if (x < x0 || x > x1 || y < y0 || y > y1) continue;
    inView++;
    const c = a.cluster[p]!;
    if (c >= 0) count.set(c, (count.get(c) ?? 0) + 1);
    const i = of ? of[p]! : -1;
    if (!t || i < 0 || t.f[i]! & HELD) continue;
    if (!Number.isFinite(t.cost[i]!)) { unpriced.push(p); continue; }
    cand.push({ p, cost: t.cost[i]! });
  }
  cand.sort((p, q) => q.cost - p.cost || p.p - q.p);
  let most = -1, mostN = 0;
  for (const [c, n] of count) if (n > mostN || (n === mostN && c < most)) { most = c; mostN = n; }
  const grains: GrainIn[] = [];
  for (const { p, cost } of cand.slice(0, 40)) {
    const i = of![p]!, c = corpus?.[i];
    if (!c || c.id !== a.ids[p]) continue;
    const st = steps![i]!, s = st === UNPRICED ? 1 : st;
    grains.push({ id: c.id, title: sheetTitleOf(c), cost, x: a.x[p]!, y: a.y[p]!, r: SQUARE_HALF[s]! * growOf(z) });
  }
  // The keys' walk: the kept in view, costliest first, the unpriced after them.
  const walk = [...cand.map((c) => c.p), ...unpriced].slice(0, 200).map((p) => a.ids[p]!);
  return { grains, inView, most, walk };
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
  }
  pieced = { seq: a.seq, pieces };
  return pieces;
}

/**
 * Where the names stand at a zoom, once a survey, a sheet's size and a zoom: never re-placed for a sift, a draft
 * or a claim (names.ts `placeNames`). Bounded by every view this zoom can pan to; the keys kept clear when the view
 * cannot pan at all.
 */
let named: { key: string; names: Label[] } = { key: '', names: [] };

/**
 * The sketch round's switch: `?names=plates|stations|heights|own` on the address (app.contract `namesSwitch`),
 * handed in with the view's arguments; anything else is the sheet as it stands. A prototype: it goes when one
 * is chosen.
 */
let namesMode: NamesMode = '';
export const namesModeOf = (): NamesMode => namesMode;
/** Set the switch (the names are placed again, once, on the next ask). */
export function setNamesMode(m: string): void {
  const next = (NAMES_MODES as readonly string[]).includes(m) ? (m as NamesMode) : '';
  if (next !== namesMode) { namesMode = next; named = { key: '', names: [] }; }
}

/**
 * Each place's own peak: its member with the most of its own place round it (its own place's grains counted in
 * cells of one bandwidth, a member's 3 by 3 cells summed), once a survey. The relief's summit is the member on
 * the densest ground of every place together, so where places meet in a dense core most summits fall into one
 * knot, some far from where their own grains gather; the sketch's `own` anchors a place here instead.
 */
let peaked: { seq: number; peaks: Map<number, { x: number; y: number }> } = { seq: -1, peaks: new Map() };
export function peaksOf(a: AtlasData, s: Survey): Map<number, { x: number; y: number }> {
  if (peaked.seq === a.seq) return peaked.peaks;
  const sig = s.relief.sigma, cells = new Map<number, number>();
  // A cell's key: its place and its column and row (sheet units are 0 to 1000, so a row is under 2^12 cells).
  const keyOf = (c: number, i: number, j: number) => (c * 4096 + i + 1) * 4096 + j + 1;
  for (let p = 0; p < a.n; p++) {
    const c = a.cluster[p]!;
    if (c < 0) continue;
    const q = keyOf(c, Math.floor(a.x[p]! / sig), Math.floor(a.y[p]! / sig));
    cells.set(q, (cells.get(q) ?? 0) + 1);
  }
  const best = new Map<number, { x: number; y: number; d: number }>();
  for (let p = 0; p < a.n; p++) {
    const c = a.cluster[p]!;
    if (c < 0) continue;
    const i = Math.floor(a.x[p]! / sig), j = Math.floor(a.y[p]! / sig);
    let d = 0;
    for (let u = -1; u <= 1; u++) for (let v = -1; v <= 1; v++) d += cells.get(keyOf(c, i + u, j + v)) ?? 0;
    const top = best.get(c);
    if (!top || d > top.d) best.set(c, { x: a.x[p]!, y: a.y[p]!, d });
  }
  peaked = { seq: a.seq, peaks: new Map([...best].map(([c, t]) => [c, { x: t.x, y: t.y }])) };
  return peaked.peaks;
}
/** Where a place's triangle and name stand: its own peak under the sketch's `own`, else the relief's summit. */
export function anchorOf(a: AtlasData, s: Survey, id: number): { x: number; y: number } | undefined {
  return namesMode === 'own' ? peaksOf(a, s).get(id) : s.relief.summits.get(id);
}
/** Every place's anchor (the draw's triangles). */
export function anchorsOf(a: AtlasData, s: Survey): Iterable<{ x: number; y: number }> {
  return namesMode === 'own' ? peaksOf(a, s).values() : s.relief.summits.values();
}

export function namesFor(a: AtlasData, s: Survey, w: number, h: number, v: View, z: number): Label[] {
  const key = `${a.seq}|${w}|${h}|${v.k}|${namesMode}`;
  if (named.key === key) return named.names;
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
    const top = anchorOf(a, s, c.id);
    const x = top ? top.x : c.cx, y = top ? top.y : c.cy;
    // Under `own` the island is the one its own peak stands on.
    const piece = namesMode === 'own' && pieces ? pieceAt(pieces, x, y) : -2;
    const island = piece === -2 ? s.relief.islands.get(c.id) ?? -1 - c.id : piece >= 0 ? piece : -1 - c.id;
    ins.push({ id: c.id, name: c.name, workspace: c.workspace?.name ?? '', size: c.size, x, y, island, token: placeToken(c.id, a.survey), on: false, big: big.has(c.id) });
  }
  named = { key, names: placeNames(v.k, bound, ins, s.hits, footOf(z), pieces, keys, namesMode, z) };
  return named.names;
}

/** A title printed on the sheet: a sub-agent by the task its parent gave it (its opening is its brief, "You are…"). */
const sheetTitleOf = (c: Conversation): string => (c.kin === 'subagent' && c.agentNote !== '' ? c.agentNote : titleOf(c));
const titleOf = (c: Conversation): string => (c.opening !== '' ? c.opening.slice(0, 160) : c.agent !== '' ? `${c.agent} · ${c.name}` : c.name);

const NO_CLAIM: AtlasView['claim'] = { ...NO_PAPERS, labs: [] };

/** The names as last placed (at the settled view), for the draw: it knocks the linework out behind them and leads each to its summit. */
let placed: { seq: number; labels: Label[] } = { seq: -1, labels: [] };
export const placedNames = (seq: number): Label[] => (placed.seq === seq ? placed.labels : []);

export function sheetView(a: AtlasData, t: Targets | undefined, corpus: readonly Conversation[] | null, w: number, h: number, vx: number, vy: number, vz: number, claim: string, stack: string, draft: string): AtlasView {
  const say = sayOf(a.status, a.hint);
  const ready = a.status === 'ready' && a.n > 0;
  const s = ready ? surveyOf(a) : null;
  const on = ready ? placesOn(stack, draft, a.survey) : new Set<number>();
  const places = ready ? placesOf(a, t, w, h, on) : [];
  let labels: AtlasView['labels'] = [];
  let walk: string[] = [];
  let inView = '';
  if (ready && w > 0 && h > 0) {
    const v = viewOf(a.extent, w, h, vx, vy, vz, zMaxOf(a, w, h));
    const z = v.k / fitScale(a.extent, w, h);
    const { grains, most, walk: walking } = grainsIn(a, t, corpus, v, z);
    walk = walking;
    // Where the names stand is the survey's, the size's and the zoom's; only whether a name is in the sift is the sift's.
    const names = namesFor(a, s!, w, h, v, z).map((l) => (on.has(l.place) === l.on ? l : { ...l, on: on.has(l.place) }));
    const at = labelsAt(v, names, grains, z, s!.hits, footOf(z));
    placed = { seq: a.seq, labels: at };
    labels = at.map((l) => ({ key: l.key, kind: l.kind, place: l.place, id: l.id, text: l.text, token: l.token, x: l.x, y: l.y, dx: l.dx, dy: l.dy, w: l.w, h: l.h, track: l.track, tone: l.tone, height: l.height, on: l.on, term: l.term, term2: l.term2, px: l.px, termPx: l.termPx, plate: l.plate === true }));
    // No place named in view: the title block says whose ground it is.
    if (most >= 0 && !at.some((l) => l.kind === 'place')) inView = a.clusters.find((c) => c.id === most)?.name ?? '';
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
    surveyed: ready && a.indexed < a.total ? `${group(a.indexed)} OF ${group(a.total)} SURVEYED` : '',
    unsurveyed: ready ? Math.max(0, a.total - a.indexed) : 0,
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
    names: namesMode,
    claim: { token: papers.token, count: papers.count, kept: papers.kept, cost: papers.cost, squares: papers.squares, labs: papers.labs },
  };
}

// The corpus once loaded (it is loaded once and kept): known here so the view and the card answer at once.
let known: readonly Conversation[] | null = null;

export const atlasView: Sources['atlasView'] = (args) => {
  const [fieldSeq, w, h, vx, vy, vz, claim, stack, draft, names] = args as unknown as [number, number, number, number, number, number, string, string, string, string | undefined];
  setNamesMode(names ?? '');
  // The sheet does not wait for the corpus: it is drawn as soon as the atlas is in (every grain kept, in slate,
  // until the sift answers), and the titles and a claim's labs follow when the corpus is known.
  if (!known) void loadCorpus().then((all) => { known = all; });
  const a = latestAtlas();
  if (a.seq > 0 && a.status !== 'building') return sheetView(a, targetsFor(fieldSeq), known, w, h, vx, vy, vz, claim, stack, draft);
  return loadAtlas().then((b) => sheetView(b, targetsFor(fieldSeq), known, w, h, vx, vy, vz, claim, stack, draft));
};

// ---- The card ---------------------------------------------------------------------------------------------

const NO_LENS: Lens = { id: '', x: 0, y: 0, title: '', workspace: '', via: '', viaName: '', by: '', ore: '', model: '', when: '', took: '', tokens: '', cost: '', cache: '', agents: '', errors: '', branch: '', kin: '', near: false, fresh: 0, spill: false, w: 0, h: 0, eh: CARD.eyebrow, cx: 0, cy: 0, lines: 1, lineage: false, cross: false };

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
    const fitted = fitCard({
      title: titleOf(c).slice(0, 120),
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
    });
    const th = threadsOf(a, t, p);
    const ends = [...th.near, ...th.kin].map((q) => [(a.x[q]! - v.cx) * v.k + v.w / 2, (a.y[q]! - v.cy) * v.k + v.h / 2] as const);
    const at = placeCard(a.seq, p, Math.round(gx), Math.round(gy), fitted.w, fitted.h, w!, h!, ends);
    const f = fitted.facts;
    card = {
      seq: a.seq, p, fresh: card.fresh + 1,
      lens: {
        id: c.id, x: Math.round(gx), y: Math.round(gy), title: f.title, workspace: f.workspace, via: harnessKey(c.harness), viaName: f.via, by: c.vendor, ore: c.ore,
        model: f.model, when: f.when, took: f.took, tokens: f.tokens, cost: f.cost, cache: f.cache, agents: f.agents, errors: f.errors, branch: f.branch, kin: c.kin,
        near: false, fresh: card.fresh + 1, spill: false, w: fitted.w, h: fitted.h, eh: CARD.eyebrow, cx: at.x, cy: at.y, lines: fitted.lines, lineage: fitted.lineage, cross: false,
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
