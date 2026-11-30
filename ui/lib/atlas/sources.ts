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
import { CARD, fitCard } from '../field/card';
import { HELD, targetsFor, type Targets } from '../field/store';
import { harnessKey, harnessName } from '../table';
import { atlasFor, latestAtlas, loadAtlas, pointsOf, squareOf, type AtlasData } from './data';
import { placeToken, readAtlasToken } from './mesh';
import { claimOf, closeClaim, papersOf, NO_PAPERS } from './claim';
import { labelsAt, nameParts, type GrainIn, type Label, type PlaceIn, type Spot } from './names';
import { corpusOf, costSteps, keeps, surveyOf, UNPRICED, zMaxOf } from './sheet';
import { BEAD_R, SQUARE_HALF, growOf, BEADS } from './draw-sizes';
import { drawnHalf, hotOf, lensCard, placeCard, ON_GRAIN, threadsOf } from './lens';
import { fitScale, frameBox, mapRect, toSheetX, toSheetY, viewOf, type View } from './view';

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

/** The costliest kept grains in a view, and how many grains are in it. */
function grainsIn(a: AtlasData, t: Targets | undefined, corpus: readonly Conversation[] | null, v: View, z: number): { grains: GrainIn[]; inView: number; spots: Spot[]; walk: string[] } {
  const r = mapRect(v.w, v.h);
  const x0 = toSheetX(v, r.x0), x1 = toSheetX(v, r.x1), y0 = toSheetY(v, r.y0), y1 = toSheetY(v, r.y1);
  const of = t ? corpusOf(a, t) : null;
  const steps = t ? costSteps(t.cost) : null;
  const cand: { p: number; cost: number }[] = [];
  const unpriced: number[] = [];
  const inside: number[] = [];
  let inView = 0;
  for (let p = 0; p < a.n; p++) {
    const x = a.x[p]!, y = a.y[p]!;
    if (x < x0 || x > x1 || y < y0 || y > y1) continue;
    inView++;
    inside.push(p);
    const i = of ? of[p]! : -1;
    if (!t || i < 0 || t.f[i]! & HELD) continue;
    if (!Number.isFinite(t.cost[i]!)) { unpriced.push(p); continue; }
    cand.push({ p, cost: t.cost[i]! });
  }
  cand.sort((p, q) => q.cost - p.cost || p.p - q.p);
  const beads = inView <= BEADS;
  // Every grain in view as it is drawn, for the names to stand clear of.
  const spots: Spot[] = inside.map((p) => ({ x: (a.x[p]! - v.cx) * v.k + v.w / 2, y: (a.y[p]! - v.cy) * v.k + v.h / 2, r: drawnHalf(t, of, p, z, beads) }));
  const grains: GrainIn[] = [];
  for (const { p, cost } of cand.slice(0, 40)) {
    const i = of![p]!, c = corpus?.[i];
    if (!c || c.id !== a.ids[p]) continue;
    const st = steps![i]!, s = st === UNPRICED ? 1 : st;
    grains.push({ id: c.id, title: sheetTitleOf(c), cost, x: a.x[p]!, y: a.y[p]!, r: (beads ? BEAD_R[s]! : SQUARE_HALF[s]!) * growOf(z) });
  }
  // The keys' walk: the kept in view, costliest first, the unpriced after them.
  const walk = [...cand.map((c) => c.p), ...unpriced].slice(0, 200).map((p) => a.ids[p]!);
  return { grains, inView, spots, walk };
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
  if (ready && w > 0 && h > 0) {
    const v = viewOf(a.extent, w, h, vx, vy, vz, zMaxOf(a, w, h));
    const z = v.k / fitScale(a.extent, w, h);
    const { grains, spots, walk: walking } = grainsIn(a, t, corpus, v, z);
    walk = walking;
    const big = new Set([...a.clusters].sort((p, q) => q.size - p.size || p.id - q.id).slice(0, 5).map((c) => c.id));
    // Each island's box: the union of its places' boxes.
    const islandBox = new Map<number, [number, number, number, number]>();
    for (const c of a.clusters) {
      const isl = s!.relief.islands.get(c.id) ?? -1 - c.id, b = s!.relief.boxes.get(c.id);
      if (!b) continue;
      const u = islandBox.get(isl);
      islandBox.set(isl, u ? [Math.min(u[0], b[0]), Math.min(u[1], b[1]), Math.max(u[2], b[2]), Math.max(u[3], b[3])] : [...b]);
    }
    const ins: PlaceIn[] = places.map((p) => {
      const c = a.clusters.find((k) => k.id === p.id)!;
      return {
        id: p.id, name: p.name, workspace: c.workspace?.name ?? '', size: p.size, x: p.x, y: p.y,
        box: s!.relief.boxes.get(p.id) ?? [p.x, p.y, p.x, p.y], island: s!.relief.islands.get(p.id) ?? -1 - p.id,
        around: islandBox.get(s!.relief.islands.get(p.id) ?? -1 - p.id) ?? s!.relief.boxes.get(p.id) ?? [p.x, p.y, p.x, p.y],
        token: p.token, on: p.on, big: big.has(p.id),
      };
    });
    const at = labelsAt(v, ins, grains, z, spots);
    placed = { seq: a.seq, labels: at };
    labels = at.map((l) => ({ key: l.key, kind: l.kind, place: l.place, id: l.id, text: l.text, token: l.token, x: l.x, y: l.y, dx: l.dx, dy: l.dy, w: l.w, h: l.h, track: l.track, tone: l.tone, height: l.height, on: l.on, term: l.term, px: l.px }));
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
    claim: { token: papers.token, count: papers.count, kept: papers.kept, cost: papers.cost, squares: papers.squares, labs: papers.labs },
  };
}

// The corpus once loaded (it is loaded once and kept): known here so the view and the card answer at once.
let known: readonly Conversation[] | null = null;

export const atlasView: Sources['atlasView'] = (args) => {
  const [fieldSeq, w, h, vx, vy, vz, claim, stack, draft] = args as unknown as [number, number, number, number, number, number, string, string, string];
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
