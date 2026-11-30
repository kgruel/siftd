// The atlas's sources: what the view reads of the sheet. Each answers from the atlas loaded once
// (lib/atlas/data.ts) and, for what the sift keeps, from the field's answer by its `seq`
// (lib/field/store.ts `targetsFor`), read only.
//
//   atlasView   the sheet's status and datum, and its places with what the sift keeps in each
//   atlasLens   the grain under the pointer, for the loupe's card (a stub: the atlas builder writes the pick)
//   atlasProbe  what the atlas's draw knows, for the journeys
import type { Result, Sources } from '../../app.contract.d.ts';
import { dollars } from '../format';
import { CARD } from '../field/card';
import { targetsFor, type Targets } from '../field/store';
import { loadAtlas, latestAtlas, pointsOf, squareOf, type AtlasData } from './data';
import { placeToken } from './mesh';

type AtlasView = Result<'atlasView'>;
type AtlasPlace = AtlasView['places'][number];
type Lens = Result<'atlasLens'>;

/** What the draw has done, for the probe: the atlas builder's draw counts here. */
export const seen = { draws: 0, awake: 0 };

/** The line the sheet says when it has nothing to draw, and the command it names. */
export function sayOf(status: string, hint: string): { said: string; run: string } {
  switch (status) {
    case 'ready': case '': return { said: '', run: '' };
    case 'building': return { said: 'The survey is being drawn.', run: '' };
    case 'needs_rebuild': return { said: 'The index is out of date: run', run: hint || 'siftd embed' };
    default: return { said: 'Nothing is surveyed: run', run: hint || 'siftd embed' };
  }
}

/** The places, with what the sift keeps in each (all of each before the field has answered), ranked by it. */
export function placesOf(a: AtlasData, t: Targets | undefined): AtlasPlace[] {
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
  return a.clusters
    .map((c): AtlasPlace => ({
      id: c.id,
      token: placeToken(c.id, a.survey),
      name: c.name,
      terms: [...c.terms],
      workspace: c.workspace?.name ?? '',
      via: c.harness?.name ?? '',
      size: c.size,
      kept: t ? kept.get(c.id) ?? 0 : c.size,
      cost: (priced.get(c.id) ?? 0) > 0 ? dollars(cost.get(c.id)!) : '–',
      x: c.cx,
      y: c.cy,
      square: squareOf(c.cx, c.cy),
    }))
    .sort((p, q) => q.kept - p.kept || q.size - p.size || p.id - q.id);
}

export function viewOf(a: AtlasData, t: Targets | undefined): AtlasView {
  const say = sayOf(a.status, a.hint);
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
    places: a.status === 'ready' ? placesOf(a, t) : [],
  };
}

export const atlasView: Sources['atlasView'] = async ([fieldSeq]) => viewOf(await loadAtlas(), targetsFor(fieldSeq));

const NO_LENS: Lens = { id: '', x: 0, y: 0, title: '', workspace: '', via: '', viaName: '', by: '', ore: '', model: '', when: '', took: '', tokens: '', cost: '', cache: '', agents: '', errors: '', branch: '', kin: '', near: false, fresh: 0, spill: false, w: 0, h: 0, eh: CARD.eyebrow, cx: 0, cy: 0, lines: 1, lineage: false, cross: false };

/** The grain under the pointer on the sheet. A stub: none, until the atlas builder writes the pick over the draw's own grid. */
export const atlasLens: Sources['atlasLens'] = () => NO_LENS;

export const atlasProbe: Sources['atlasProbe'] = () => {
  const a = latestAtlas();
  return { seq: a.seq, status: a.status, points: a.n, places: a.clusters.length, draws: seen.draws, awake: seen.awake };
};
