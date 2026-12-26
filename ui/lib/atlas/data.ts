import { getJson } from '../http';
import { group } from '../format';
import { extentOf, toSheet, type Extent } from './view';
import { sigmaOf } from './relief';
import { dialOf, laidOf, turned, type Dial } from './dial';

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
  /** The other settings the survey is laid out at (lib/atlas/dial.ts), or null; and the one the points are at now (0 without a dial). */
  dial: Dial | null;
  pull: number;
}

export const SHEET = 1000;

const num = (v: unknown, fallback: number): number => (typeof v === 'number' && Number.isFinite(v) ? v : fallback);
const str = (v: unknown): string => (typeof v === 'string' ? v : '');
const list = (v: unknown): unknown[] => (Array.isArray(v) ? v : []);

export function emptyAtlas(status: string, hint = ''): AtlasData {
  return {
    seq: 0, status, hint, survey: '', surveyedAt: '', method: '', model: '', dims: 0, neighboursKept: -1,
    indexed: 0, total: 0, empty: 0, placedLater: 0, unplaced: [], n: 0, ids: [], x: new Float32Array(0), y: new Float32Array(0),
    cluster: new Int32Array(0), nn: new Int32Array(0), clusters: [], index: new Map(), extent: { cx: 500, cy: 500, hx: 500, hy: 500 },
    dial: null, pull: 0,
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
      name: str(c?.name), workspace: c?.workspace && typeof c.workspace === 'object' ? { name: str(c.workspace.name), path: str(c.workspace.path), share: num(c.workspace.share, 0) } : null,
      terms: list(c?.terms).map(String),
      harness: c?.harness && typeof c.harness === 'object' ? { name: str(c.harness.name), share: num(c.harness.share, 0) } : null,
      cx: toSheet(num(centre[0], 0)),
      cy: toSheet(num(centre[1], 0)),
      exemplars: list(c?.exemplars).map(String),
    };
  }).filter((c) => c.id >= 0);
  const layout = body?.layout ?? {}, idx = body?.index ?? {}, unplaced = body?.unplaced ?? {};
  const dial = dialOf(body?.dial, num(layout.neighbours_kept, -1));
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
    dial, pull: dial ? dial.stops[dial.opens]!.pull : 0,
  };
}


let atlas: Promise<AtlasData> | null = null;
let loaded: AtlasData = emptyAtlas('');
/** The one on show: `loaded`, or that at another setting of its dial. */
let shown: AtlasData = loaded;
let seqs = 0;
/** The last few settings it was turned to. A canvas may still draw the one before. */
const settings: AtlasData[] = [];
let laying: Promise<boolean> | null = null;
/** Whether siftd may have drawn the map anew since it was asked for; and how many such have come and taken its place. */
let old = false, came = 0;
let renewing: Promise<number> | null = null;

/** A sheet as the survey's one: it is on show, and what was made of another is let go. */
function take(a: AtlasData): AtlasData {
  settings.length = 0;
  laying = null;
  return (loaded = shown = a);
}

export function loadAtlas(): Promise<AtlasData> {
  if (atlas) return atlas;
  old = false;
  return atlas = getJson<any>('/api/v1/atlas').then(
    (body) => {
      const a = take(toAtlas(body, ++seqs));
      if (a.status === 'building') atlas = null;
      return a;
    },
    (error) => {
      const gone = error instanceof Error && / 404 /.test(error.message);
      if (!gone) atlas = null;
      return take({ ...emptyAtlas('missing'), seq: ++seqs });
    },
  );
}

/** The index is another one than the sheet was asked for of, and siftd draws the map from it in its own time. */
export const atlasMayBeOld = (): void => { old = true; };

/** Whether two say the same of everything, the dial's other settings aside: those are of the survey. */
function alike(a: AtlasData, b: AtlasData): boolean {
  const said = ({ seq, index, extent, dial, pull, x, y, cluster, nn, ...rest }: AtlasData) => JSON.stringify(rest);
  return said(a) === said(b) && (['x', 'y', 'cluster', 'nn'] as const).every((k) => a[k].every((v, i) => v === b[k][i]));
}

/**
 * Ask again for a sheet that may be old. The one on show stays until another has come, and where that is the same or
 * does not come; it comes with its dial laid out if that was. Answers how many have taken another's place so far.
 */
export function renewAtlas(): Promise<number> {
  if (!old || atlas === null) return Promise.resolve(came);
  return (renewing ??= anew().finally(() => { renewing = null; }));
}
async function anew(): Promise<number> {
  const known = await atlas!;
  old = false;
  const body = await getJson<any>(known.dial?.laid ? '/api/v1/atlas?dial=1' : '/api/v1/atlas').catch(() => null);
  const a = toAtlas(body, seqs + 1);
  if (a.status === 'missing') { old = true; return came; }
  // Turning the dial brought another meanwhile, or this is the one there is.
  if (loaded !== known || alike(a, known)) return came;
  seqs++;
  if (a.dial && known.dial?.laid) a.dial.laid = laidOf(a, body);
  atlas = a.status === 'building' ? null : Promise.resolve(a);
  take(a);
  return ++came;
}

/**
 * Lay out the dial: where everything is at each of its stops, asked for when somebody first turns it. Whether it is.
 * The map may have been drawn again since the page asked for it, or have somebody new on it: the answer is all of that
 * one, and takes the place of the old.
 */
export function layDial(): Promise<boolean> {
  const a = loaded;
  if (!a.dial) return Promise.resolve(false);
  if (a.dial.laid) return Promise.resolve(true);
  return (laying ??= getJson<any>('/api/v1/atlas?dial=1').then(
    (body) => {
      if (loaded !== a) return dialIsLaid();
      let on = a, laid = laidOf(a, body);
      if (!laid) {
        const b = toAtlas(body, ++seqs);
        if (b.status !== 'ready') return false;
        atlas = Promise.resolve(on = take(b));
        laid = laidOf(b, body);
      }
      if (on.dial) on.dial.laid = laid;
      return laid !== null;
    },
    () => { laying = null; return false; },
  ));
}
export const dialIsLaid = (): boolean => loaded.dial?.laid != null;

/** The atlas at a pull (0: as it opens), or null when it is not here: nothing is loaded, or the dial is not laid out. */
export function atlasAt(pull: number): AtlasData | null {
  const d = loaded.dial;
  if (loaded.status !== 'ready') return null;
  if (pull === 0 || pull === d?.stops[d.opens]!.pull) return loaded;
  const again = settings.find((s) => s.pull === pull);
  if (again) return again;
  const a = turned(loaded, pull, seqs + 1);
  if (!a) return null;
  seqs++;
  settings.unshift(a);
  if (settings.length > 4) settings.pop();
  return a;
}
/** Put a setting on show. */
export const showAtlas = (a: AtlasData): AtlasData => (shown = a);

/** The atlas `seq` names, if it is here (the draw's and the lens's way to it). */
export const atlasFor = (seq: number): AtlasData | undefined => (seq <= 0 ? undefined : shown.seq === seq ? shown : loaded.seq === seq ? loaded : settings.find((s) => s.seq === seq));
/** The atlas on show, whatever it is (an empty one before the first load). */
export const latestAtlas = (): AtlasData => shown;

/** For tests: answer from this body instead of the network (null forgets it). */
export function seedAtlas(body: unknown | null): void {
  old = false;
  if (body === null) { atlas = null; take(emptyAtlas('')); return; }
  atlas = Promise.resolve(take(toAtlas(body, ++seqs)));
}


const pointMaps = new WeakMap<readonly string[], { index: AtlasData['index']; at: Int32Array }>();

/**
 * For each conversation of the corpus (by its index there: `Targets.ids`), its point on the sheet, or -1.
 * Built once per corpus and survey: the points are the same at every setting of the dial.
 */
export function pointsOf(a: AtlasData, ids: readonly string[]): Int32Array {
  const kept = pointMaps.get(ids);
  if (kept && kept.index === a.index) return kept.at;
  const at = new Int32Array(ids.length).fill(-1);
  for (let i = 0; i < ids.length; i++) at[i] = a.index.get(ids[i]!) ?? -1;
  pointMaps.set(ids, { index: a.index, at });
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
}

export function tallyOf(a: AtlasData): Tally {
  const empty = Math.min(a.empty, Math.max(0, a.total - a.indexed));
  const pending = Math.max(0, a.total - a.indexed - empty);
  return { pending, empty };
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
