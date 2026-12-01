// The margin's own readings of the sheet (atlas.contract: the title block, the gazetteer, the place card), each
// measured from the wire and the corpus the page already holds, never estimated:
//
//   labsOf       the title block's labs row: the labs of the grains the sheet shows (kept and surveyed), so its
//                marks and its `+N` sum to the loud figure
//
// Pure apart from what it reads of the loaded atlas, the corpus and the sift.
import type { Result } from '../../app.contract.d.ts';
import type { Conversation } from '../corpus';
import { HELD, type Targets } from '../field/store';
import { sharesOf } from '../sift';
import { pointsOf, type AtlasData } from './data';

type AtlasView = Result<'atlasView'>;
type Share = AtlasView['labs'][number];

// ---- The corpus by id --------------------------------------------------------------------------------------

const byIds = new WeakMap<readonly Conversation[], Map<string, Conversation>>();
/** The corpus by conversation id, once a corpus. */
export function byIdOf(corpus: readonly Conversation[]): Map<string, Conversation> {
  let m = byIds.get(corpus);
  if (!m) { m = new Map(corpus.map((c) => [c.id, c])); byIds.set(corpus, m); }
  return m;
}

// ---- The labs row ------------------------------------------------------------------------------------------

/** The conversations the sheet shows: kept by the sift and surveyed (every surveyed one before the sift answers). */
export function shownRows(a: AtlasData, t: Targets | undefined, corpus: readonly Conversation[]): Conversation[] {
  const rows: Conversation[] = [];
  if (!t) {
    for (const c of corpus) if (a.index.has(c.id)) rows.push(c);
    return rows;
  }
  const at = pointsOf(a, t.ids), ids = byIdOf(corpus);
  for (let i = 0; i < t.n; i++) {
    if (at[i]! < 0 || t.f[i]! & HELD) continue;
    const c = corpus[i]?.id === t.ids[i] ? corpus[i] : ids.get(t.ids[i]!);
    if (c) rows.push(c);
  }
  return rows;
}

let labsKept: { seq: number; t: Targets | undefined; corpus: readonly Conversation[] | null; labs: Share[] } = { seq: -1, t: undefined, corpus: null, labs: [] };
/**
 * The title block's labs row: the labs of the grains the sheet shows, the largest five by their marks and the rest
 * as one `+N` (a share with no token), so the row sums to the loud figure. [] until the corpus is known.
 */
export function labsOf(a: AtlasData, t: Targets | undefined, corpus: readonly Conversation[] | null): Share[] {
  if (a.status !== 'ready' || !corpus) return [];
  if (labsKept.seq === a.seq && labsKept.t === t && labsKept.corpus === corpus) return labsKept.labs;
  const labs = sharesOf(shownRows(a, t, corpus), 'by', new Set());
  labsKept = { seq: a.seq, t, corpus, labs };
  return labs;
}
