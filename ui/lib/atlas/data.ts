import { baseName, getJson, projectOf } from '../corpus';
import { group } from '../format';
import { extentOf, type Extent } from './view';
import { sigmaOf } from './relief';

/** siftd names a place after the folder most of it is in. A worktree's is its project's here, as everywhere. */
function placed(name: string, workspace: { name: string; path: string; share: number } | null): { name: string; workspace: { name: string; path: string; share: number } | null } {
  if (workspace === null || projectOf(workspace.path).trees.length === 0) return { name, workspace };
  const project = baseName(workspace.path).toLowerCase(), folder = `${workspace.name} / `;
  return { name: name.startsWith(folder) ? `${project} / ${name.slice(folder.length)}` : name, workspace: { ...workspace, name: project } };
}

/** One named place (a cluster on the wire). */
export interface AtlasCluster {
  id: number;
  size: number;
  name: string;
  terms: string[];
  /** The workspace and the service that dominate it, with their shares, when the wire says. */
  workspace: { name: string; path: string; share: number } | null;
  harness: { name: string; share: number } | null;
  /** Where its name stands (a real member near its middle), in sheet units. */
  cx: number;
  cy: number;
  exemplars: string[];
}

export interface AtlasData {
  /** 0 until a survey has loaded; each load takes the next number. */
  seq: number;
  /** ready, no_index, empty, needs_rebuild, building (the wire's), or missing (no route, or it failed). */
  status: string;
  /** What the server says to run when it is not ready ("siftd rebuild"), or ''. */
  hint: string;
  survey: string;
  surveyedAt: string;
  method: string;
  model: string;
  dims: number;
  /** The share of each grain's 10 nearest neighbours that stay its neighbours on the sheet, 0 to 1; -1 unknown. */
  neighboursKept: number;
  indexed: number;
  total: number;
  /** Conversations with no exchange to embed (`index.conversations_empty`; 0 from a server that does not say). */
  empty: number;
  placedLater: number;
  unplaced: string[];
  /** The points: n of them, by index. */
  n: number;
  ids: string[];
  x: Float32Array;
  y: Float32Array;
  cluster: Int32Array;
  /** Three a point, indices into `ids`, its nearest by meaning that are not its kin; -1 pads. */
  nn: Int32Array;
  clusters: AtlasCluster[];
  /** Conversation id to point index. */
  index: Map<string, number>;
  /** Where the survey lies on the sheet: its home centre and padded half extents (lib/atlas/view.ts). */
  extent: Extent;
}

/** A coordinate on the wire (-1 to 1) in sheet units (0 to 1000), to a thousandth. */
export const toSheet = (v: number): number => Math.round((v + 1) * 500 * 1000) / 1000;
export const SHEET = 1000;

const num = (v: unknown, fallback: number): number => (typeof v === 'number' && Number.isFinite(v) ? v : fallback);
const str = (v: unknown): string => (typeof v === 'string' ? v : '');
const list = (v: unknown): unknown[] => (Array.isArray(v) ? v : []);

export function emptyAtlas(status: string, hint = ''): AtlasData {
  return {
    seq: 0, status, hint, survey: '', surveyedAt: '', method: '', model: '', dims: 0, neighboursKept: -1,
    indexed: 0, total: 0, empty: 0, placedLater: 0, unplaced: [], n: 0, ids: [], x: new Float32Array(0), y: new Float32Array(0),
    cluster: new Int32Array(0), nn: new Int32Array(0), clusters: [], index: new Map(), extent: { cx: 500, cy: 500, hx: 500, hy: 500 },
  };
}

/** The wire's answer as columns. Anything malformed is read as not there, never half a sheet. */
export function toAtlas(body: any, seq: number): AtlasData {
  const status = str(body?.status) || 'missing';
  const hint = str(body?.hint);
  if (status !== 'ready') return { ...emptyAtlas(status, hint), seq };
  const p = body?.points ?? {};
  const ids = list(p.ids).map(String), xs = list(p.x), ys = list(p.y), cs = list(p.cluster), nns = list(p.nn);
  const n = ids.length;
  if (xs.length !== n || ys.length !== n || cs.length !== n || (nns.length !== 0 && nns.length !== 3 * n)) return { ...emptyAtlas('missing'), seq };
  const x = new Float32Array(n), y = new Float32Array(n), cluster = new Int32Array(n), nn = new Int32Array(3 * n).fill(-1);
  const index = new Map<string, number>();
  for (let i = 0; i < n; i++) {
    x[i] = toSheet(num(xs[i], 0));
    y[i] = toSheet(num(ys[i], 0));
    cluster[i] = Math.trunc(num(cs[i], -1));
    index.set(ids[i]!, i);
  }
  for (let k = 0; k < nns.length; k++) nn[k] = Math.trunc(num(nns[k], -1));
  const clusters: AtlasCluster[] = list(body?.clusters).map((c: any) => {
    const centre = list(c?.centre);
    return {
      id: Math.trunc(num(c?.id, -1)),
      size: Math.trunc(num(c?.size, 0)),
      ...placed(str(c?.name), c?.workspace && typeof c.workspace === 'object' ? { name: str(c.workspace.name), path: str(c.workspace.path), share: num(c.workspace.share, 0) } : null),
      terms: list(c?.terms).map(String),
      harness: c?.harness && typeof c.harness === 'object' ? { name: str(c.harness.name), share: num(c.harness.share, 0) } : null,
      cx: toSheet(num(centre[0], 0)),
      cy: toSheet(num(centre[1], 0)),
      exemplars: list(c?.exemplars).map(String),
    };
  }).filter((c) => c.id >= 0);
  const layout = body?.layout ?? {}, idx = body?.index ?? {}, unplaced = body?.unplaced ?? {};
  return {
    seq, status, hint, n, ids, x, y, cluster, nn, clusters, index, extent: extentOf(x, y, n, 3 * sigmaOf(n)),
    survey: str(layout.survey),
    surveyedAt: str(layout.surveyed_at),
    method: str(layout.method),
    model: str(idx.model),
    dims: Math.trunc(num(idx.dimension, 0)),
    neighboursKept: num(layout.neighbours_kept, -1),
    indexed: Math.trunc(num(idx.conversations_indexed, n)),
    total: Math.trunc(num(idx.conversations_total, n)),
    empty: Math.max(0, Math.trunc(num(idx.conversations_empty, 0))),
    placedLater: Math.trunc(num(layout.placed_later, 0)),
    unplaced: list(unplaced.ids).map(String),
  };
}


let atlas: Promise<AtlasData> | null = null;
let loaded: AtlasData = emptyAtlas('');
let seqs = 0;

export function loadAtlas(): Promise<AtlasData> {
  atlas ??= getJson<any>('/api/v1/atlas').then(
    (body) => {
      loaded = toAtlas(body, ++seqs);
      if (loaded.status === 'building') atlas = null;
      return loaded;
    },
    (error) => {
      const gone = error instanceof Error && / 404 /.test(error.message);
      if (!gone) atlas = null;
      return (loaded = { ...emptyAtlas('missing'), seq: ++seqs });
    },
  );
  return atlas;
}

/** The atlas last loaded, if it is the one `seq` names (the draw's and the lens's way to it). */
export const atlasFor = (seq: number): AtlasData | undefined => (seq > 0 && loaded.seq === seq ? loaded : undefined);
/** The atlas last loaded, whatever it is (an empty one before the first load). */
export const latestAtlas = (): AtlasData => loaded;

/** For tests: answer from this body instead of the network (null forgets it). */
export function seedAtlas(body: unknown | null): void {
  if (body === null) { atlas = null; loaded = emptyAtlas(''); return; }
  loaded = toAtlas(body, ++seqs);
  atlas = Promise.resolve(loaded);
}


const pointMaps = new WeakMap<readonly string[], { seq: number; at: Int32Array }>();

/**
 * For each conversation of the corpus (by its index there: `Targets.ids`), its point on the sheet, or -1.
 * Built once per corpus and atlas.
 */
export function pointsOf(a: AtlasData, ids: readonly string[]): Int32Array {
  const kept = pointMaps.get(ids);
  if (kept && kept.seq === a.seq) return kept.at;
  const at = new Int32Array(ids.length).fill(-1);
  for (let i = 0; i < ids.length; i++) at[i] = a.index.get(ids[i]!) ?? -1;
  pointMaps.set(ids, { seq: a.seq, at });
  return at;
}

/** The place a conversation lies in, or undefined (not on the sheet, or in none). */
export function placeOf(a: AtlasData, id: string): AtlasCluster | undefined {
  const i = a.index.get(id);
  if (i === undefined) return undefined;
  const c = a.cluster[i]!;
  return a.clusters.find((k) => k.id === c);
}


export interface Tally {
  /** Not yet surveyed: what `siftd rebuild` would still place. */
  pending: number;
  /** Nothing to survey. */
  empty: number;
  /** The datum note's stamped line: `X OF Y SURVEYED` (Y the total less the empty) while some are pending, else
   *  `X SURVEYED` when some are empty (the view adds `· N EMPTY`), else ''. */
  surveyed: string;
}

export function tallyOf(a: AtlasData): Tally {
  const empty = Math.min(a.empty, Math.max(0, a.total - a.indexed));
  const pending = Math.max(0, a.total - a.indexed - empty);
  const surveyed = pending > 0 ? `${group(a.indexed)} OF ${group(a.total - empty)} SURVEYED` : empty > 0 ? `${group(a.indexed)} SURVEYED` : '';
  return { pending, empty, surveyed };
}


export const GRID = 10;
/** The grid's origin and its squares' sides (sheet units), on an extent (the whole sheet when none is given). */
export function gridOf(e?: Extent): { x0: number; y0: number; sw: number; sh: number } {
  if (!e) return { x0: 0, y0: 0, sw: SHEET / GRID, sh: SHEET / GRID };
  return { x0: e.cx - e.hx, y0: e.cy - e.hy, sw: (2 * e.hx) / GRID, sh: (2 * e.hy) / GRID };
}
export function squareOf(x: number, y: number, e?: Extent): string {
  const g = gridOf(e);
  const col = Math.min(GRID - 1, Math.max(0, Math.floor((x - g.x0) / g.sw)));
  const row = Math.min(GRID - 1, Math.max(0, Math.floor((y - g.y0) / g.sh)));
  return `${String.fromCharCode(65 + col)}${row + 1}`;
}
