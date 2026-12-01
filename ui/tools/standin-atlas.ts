// The atlas stand-in: `/api/v1/atlas` and `/api/v1/conversations/:id/related`, in the exact shapes of
// ui/target/wave2/direction.md ("The wire"), over any list of conversations. Both fakes use it:
// tools/standin.ts (up to 20,000) and server-wave2.ts (the journeys' five rows and their extras).
// Deterministic for a seed; no Math.random, no clock.
//
// How the ground is made (the real backend measures it; this draws what it will measure):
//   * one island per big workspace, sized by that workspace's count (radius ~ count^0.45, so a small
//     workspace is not a speck); the workspaces too small for an island of their own are taken in by one;
//   * an island is a bent spine with a width that swells and thins, one side fatter than the other,
//     so it is elongated and lopsided and never a circle; a big island is cut into lobes along its spine,
//     each lobe a place (a topic: the conversations whose first real title word hashes to it);
//   * a few satellites: small places set just off the big islands' shores;
//   * the 2nd and 3rd islands are joined by an isthmus, a thin string of grains between their shores;
//   * everything else is open water: islands are kept apart by a gap;
//   * a grain's offset across the spine is heavy-tailed (|g|^1.5): a dense core and a thin shore;
//   * a sub-agent is set down on its parent (a small jitter), as the real index puts swarms together;
//   * the whole is centred, rotated so its long axis is x, and scaled by ONE factor so the larger of
//     max|x| and max|y| is 1.
// `nn` is the three nearest grains on the sheet that are not kin, with about one in ten swapped for a
// grain on another island (the sheet's folds). Places are named like the real backend names them: the
// workspace leaf when it holds 60% or more of the place, then terms from the members' own titles (c-TF-IDF).

export interface AtlasConv { id: string; workspace: string; harness: string; title: string; parent?: string | null }

export function mulberry32(seed: number) {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}
type Rng = () => number;
export const gauss = (r: Rng) => Math.sqrt(-2 * Math.log(1 - r())) * Math.cos(2 * Math.PI * r());
export const hash32 = (s: string) => {
  let h = 0x811c9dc5;
  for (let i = 0; i < s.length; i++) { h ^= s.charCodeAt(i); h = Math.imul(h, 16777619); }
  return h >>> 0;
};

// Words that never name a place: function words, the imperative verbs of a title, the tool names, the
// harness vocabulary (the backend strikes the same classes out).
const STOP = new Set(`a an the and or but if of to in on at by for with from into onto as is are was were be been am do does did can could
  should would will may might must not no yes it its this that these those there here we you i me my our your us they them their he she him her
  what why how when where which who whom whose so than then too very just also only about over under again before after while until
  without within up down out off any all each every both few more most other some such same own more much many one two three
  fix add refactor review debug write rename remove explain optimize move clean investigate document port split simplify check update wire
  walk through use using used keep stable public existing helpers little new code small commits tell changed change changes explained
  last session discussed discussed fails ci only trade offs tradeoffs behave behaves differently production structure cleanest way handle
  safe right now merge build green behavior behaviour regression api work works windows too make since old approach slow
  shell execute file read edit search grep glob web fetch task plan tool tools call calls command commands system reminder claude codex
  antigravity gemini copilot aider opencode harness src conversation`.split(/\s+/).filter(Boolean));

const wordsOf = (title: string) => title.toLowerCase().match(/[a-z][a-z0-9_]{2,}/g) ?? [];
const keyWord = (title: string) => wordsOf(title).find((w) => !STOP.has(w)) ?? '';
const leafOf = (path: string) => path.split('/').filter(Boolean).pop() ?? path;

// ---- the model ---------------------------------------------------------------------------------

export interface Atlas {
  n: number;
  ids: string[];
  x: number[]; y: number[]; cluster: number[]; nn: number[];
  clusters: unknown[];
  layout: { method: string; version: number; k: number; epochs: number; seed: number; survey: string; surveyed_at: string; placed_later: number; neighbours_kept: number };
  index: { built_at: string; model: string; dimension: number; conversations_indexed: number; conversations_empty: number; conversations_total: number; chunks: number };
  parent: Int32Array;
  index_of: Map<string, number>;
  grid: { cells: Int32Array; start: Int32Array; size: number };
  json: string;
  built_ms: number;
}

interface Island {
  weight: number; lobes: number; cx: number; cy: number; len: number; hw: number; ux: number; uy: number; bend: number; skew: number; f: number; ph: number; r: number;
  places: number[];
}
interface Place { island: number; lobe: number; sat: boolean; members: number[] }

const spine = (s: Island, t: number) => {
  const nx = -s.uy, ny = s.ux, h = s.len / 2;
  const p0x = s.cx - s.ux * h, p0y = s.cy - s.uy * h, p2x = s.cx + s.ux * h, p2y = s.cy + s.uy * h;
  const p1x = s.cx + nx * s.bend * s.len, p1y = s.cy + ny * s.bend * s.len;
  const a = (1 - t) * (1 - t), b = 2 * (1 - t) * t, c = t * t;
  const x = a * p0x + b * p1x + c * p2x, y = a * p0y + b * p1y + c * p2y;
  let dx = 2 * (1 - t) * (p1x - p0x) + 2 * t * (p2x - p1x), dy = 2 * (1 - t) * (p1y - p0y) + 2 * t * (p2y - p1y);
  const m = Math.hypot(dx, dy) || 1; dx /= m; dy /= m;
  return { x, y, nx: -dy, ny: dx };
};
const widthAt = (s: Island, t: number) => s.hw * (0.22 + 0.78 * Math.pow(Math.sin(Math.PI * t), 0.8)) * (1 + 0.32 * Math.sin(2 * Math.PI * (t * s.f + s.ph)));
function grainAt(s: Island, t: number, g: number) {
  const p = spine(s, t);
  const off = Math.sign(g) * Math.pow(Math.abs(g), 1.5) * 0.5 * widthAt(s, t) * (g > 0 ? 1 : s.skew);
  return [p.x + p.nx * off, p.y + p.ny * off] as const;
}

/** Conversations the index does not place: `empty` have no exchange to embed, `pending` wait for `siftd embed`. */
export interface Held { empty: number; pending: number }

export function buildAtlas(all: AtlasConv[], seed: number, held: Held = { empty: 0, pending: 0 }): Atlas {
  const t0 = performance.now();
  // The held are drawn by a hash of the id (never the whole archive: one grain is always placed).
  const nEmpty = Math.max(0, Math.min(held.empty, all.length - 1));
  const nPending = Math.max(0, Math.min(held.pending, all.length - 1 - nEmpty));
  const drawn = all.map((c) => c.id).sort((a, b) => hash32(`${a}:held:${seed}`) - hash32(`${b}:held:${seed}`) || (a < b ? -1 : 1));
  const emptyIds = new Set(drawn.slice(0, nEmpty)), pendingIds = new Set(drawn.slice(nEmpty, nEmpty + nPending));
  const convs = all.filter((c) => !emptyIds.has(c.id) && !pendingIds.has(c.id));
  const unplaced = all.map((c) => c.id).filter((id) => emptyIds.has(id) || pendingIds.has(id)).sort();
  const n = convs.length;
  const ids = convs.map((c) => c.id);
  const index_of = new Map(ids.map((id, i) => [id, i]));
  const parent = new Int32Array(n).fill(-1);
  // A parent left unplaced is -2, -3, …: no grain, but its children are still siblings (-1 is no parent).
  const heldAt = new Map(unplaced.map((id, k) => [id, -2 - k]));
  convs.forEach((c, i) => { if (c.parent) parent[i] = index_of.get(c.parent) ?? heldAt.get(c.parent) ?? -1; });
  const r0 = mulberry32(seed * 2654435761 + 17);

  // --- workspaces, islands, lobes, satellites
  const wsCount = new Map<string, number>();
  for (const c of convs) wsCount.set(c.workspace, (wsCount.get(c.workspace) ?? 0) + 1);
  const wsOrder = [...wsCount].sort((a, b) => b[1] - a[1] || (a[0] < b[0] ? -1 : 1)).map(([w]) => w);
  const K = Math.min(n, Math.max(4, Math.min(40, Math.round(Math.sqrt(n / 4)))));
  const sat = K >= 8 ? Math.min(4, Math.floor(K / 6)) : 0;
  const main = K - sat;
  const W = Math.max(1, Math.min(wsOrder.length, Math.ceil(main * 0.6)));
  const islandOfWs = new Map<string, number>();
  wsOrder.forEach((w, i) => islandOfWs.set(w, i < W ? i : hash32(w + seed) % W));
  const weight = new Array<number>(W).fill(0);
  for (const [w, k] of wsCount) weight[islandOfWs.get(w)!]! += k;
  // Lobes: one each, the rest by weight (largest remainder).
  const lobes = new Array<number>(W).fill(1);
  const extra = Math.max(0, main - W), wsum = weight.reduce((a, b) => a + b, 0) || 1;
  const quota = weight.map((w) => (w / wsum) * extra);
  quota.forEach((q, i) => { lobes[i]! += Math.floor(q); });
  let left = extra - quota.reduce((a, q) => a + Math.floor(q), 0);
  [...quota.keys()].sort((a, b) => (quota[b]! % 1) - (quota[a]! % 1) || a - b).forEach((i) => { if (left-- > 0) lobes[i]!++; });

  // --- geometry: place islands, largest first, with open water between them
  const wmax = Math.max(...weight, 1);
  const islands: Island[] = weight.map((w, i) => {
    const len = 0.45 + 2.3 * Math.pow(w / wmax, 0.45);
    const ang = r0() * Math.PI;
    return {
      weight: w, lobes: lobes[i]!, cx: 0, cy: 0, len, hw: len * (0.24 + 0.12 * r0()), ux: Math.cos(ang), uy: Math.sin(ang),
      bend: (r0() < 0.5 ? -1 : 1) * (0.1 + 0.28 * r0()), skew: 0.45 + 0.25 * r0(), f: 1 + Math.floor(r0() * 2), ph: r0(), r: 0.6 * len + 0.2 * len, places: [],
    };
  });
  const placed: Island[] = [];
  const GAP = 0.2;
  const fits = (s: Island, joinedTo?: Island) => placed.every((o) => (o === joinedTo ? true : Math.hypot(o.cx - s.cx, o.cy - s.cy) > (o.r + s.r) * 0.95 + GAP));
  let arena = 0.55 * Math.sqrt(islands.reduce((a, s) => a + s.len * s.len, 0));
  for (let i = 0; i < islands.length; i++) {
    const s = islands[i]!;
    const joined = i === 2 && islands.length >= 3 ? islands[1]! : undefined;
    for (let attempt = 0; ; attempt++) {
      if (joined) {
        const a = r0() * 2 * Math.PI, d = (joined.r + s.r) * 0.85;
        s.cx = joined.cx + Math.cos(a) * d; s.cy = joined.cy + Math.sin(a) * d;
      } else {
        s.cx = gauss(r0) * arena * 0.55; s.cy = gauss(r0) * arena * 0.3;
      }
      if (fits(s, joined)) break;
      if (attempt % 60 === 59) arena *= 1.12;
      if (attempt > 4000) break;
    }
    placed.push(s);
  }
  const places: Place[] = [];
  for (let i = 0; i < W; i++) for (let l = 0; l < lobes[i]!; l++) { islands[i]!.places.push(places.length); places.push({ island: i, lobe: l, sat: false, members: [] }); }
  // Satellites: small places just off the shore of the biggest islands.
  const satIsland: Island[] = [];
  for (let k = 0; k < sat; k++) {
    const host = islands[k % W]!;
    const s: Island = { weight: 0, lobes: 1, cx: 0, cy: 0, len: 0.22 + 0.2 * r0(), hw: 0, ux: 0, uy: 0, bend: 0.2, skew: 0.6, f: 1, ph: r0(), r: 0, places: [] };
    s.hw = s.len * 0.3; const ang = r0() * Math.PI; s.ux = Math.cos(ang); s.uy = Math.sin(ang); s.r = s.len * 0.8;
    for (let attempt = 0; attempt < 400; attempt++) {
      const a = r0() * 2 * Math.PI, d = host.r + s.r + GAP * (0.5 + 0.3 * r0()) + attempt * 0.01;
      s.cx = host.cx + Math.cos(a) * d; s.cy = host.cy + Math.sin(a) * d;
      if (fits(s, host)) break;
    }
    placed.push(s); satIsland.push(s);
    s.places.push(places.length); places.push({ island: k % W, lobe: 0, sat: true, members: [] });
  }

  // --- set every grain down
  const keys = convs.map((c) => keyWord(c.title));
  const px = new Float64Array(n), py = new Float64Array(n), placeOf = new Int32Array(n).fill(-1);
  const top = (i: number) => parent[i] < 0;
  const satSlot = (isl: number, key: string) => { for (let k = 0; k < sat; k++) if (k % W === isl && key !== '' && hash32(key + 'sat') % 19 === k) return k; return -1; };
  for (let i = 0; i < n; i++) {
    if (!top(i)) continue;
    const c = convs[i]!, isl = islandOfWs.get(c.workspace)!, r = mulberry32(hash32(c.id) ^ seed);
    const sk = satSlot(isl, keys[i]!);
    if (sk >= 0) {
      const s = satIsland[sk]!;
      [px[i]!, py[i]!] = grainAt(s, Math.min(0.95, Math.max(0.05, 0.5 + 0.28 * gauss(r))), gauss(r));
      placeOf[i] = s.places[0]!;
    } else {
      const s = islands[isl]!, L = s.lobes;
      const lobe = hash32((keys[i] || c.id) + seed) % L;
      const t = Math.min(0.97, Math.max(0.03, (lobe + 0.5 + 0.5 * gauss(r)) / L));
      [px[i]!, py[i]!] = grainAt(s, t, gauss(r));
      placeOf[i] = s.places[lobe]!;
    }
  }
  // The isthmus: a string of the smaller joined island's own grains between the two shores.
  if (islands.length >= 3) {
    const A = islands[1]!, B = islands[2]!;
    let best = 1e9, pa = [0, 0], pb = [0, 0];
    for (let a = 0; a <= 40; a++) for (let b = 0; b <= 40; b++) {
      const u = spine(A, a / 40), v = spine(B, b / 40), d = Math.hypot(u.x - v.x, u.y - v.y);
      if (d < best) { best = d; pa = [u.x, u.y]; pb = [v.x, v.y]; }
    }
    const mine = [...Array(n).keys()].filter((i) => top(i) && islandOfWs.get(convs[i]!.workspace) === 2 && !placeIsSat(placeOf[i]!)).sort((a, b) => hash32(ids[a]! + 'br') - hash32(ids[b]! + 'br'));
    const m = Math.min(mine.length, Math.max(4, Math.round(0.04 * (mine.length + 1))));
    for (let k = 0; k < m; k++) {
      const i = mine[k]!, r = mulberry32(hash32(ids[i]! + 'bridge') ^ seed), s = (k + 0.5 + 0.3 * (r() - 0.5)) / m;
      const nx = -(pb[1]! - pa[1]!), ny = pb[0]! - pa[0]!, nm = Math.hypot(nx, ny) || 1;
      const o = 0.012 * gauss(r);
      px[i] = pa[0]! + (pb[0]! - pa[0]!) * s + (nx / nm) * o; py[i] = pa[1]! + (pb[1]! - pa[1]!) * s + (ny / nm) * o;
    }
  }
  function placeIsSat(p: number) { return places[p]!.sat; }
  // Sub-agents on their parent.
  const resolve = (i: number, depth = 0): number => {
    if (placeOf[i]! >= 0) return placeOf[i]!;
    const p = parent[i]!, r = mulberry32(hash32(ids[i]!) ^ (seed + 1));
    const base = depth > 8 ? 0 : resolve(p, depth + 1);
    px[i] = px[p]! + 0.018 * gauss(r); py[i] = py[p]! + 0.018 * gauss(r);
    return (placeOf[i] = base);
  };
  for (let i = 0; i < n; i++) resolve(i);

  // --- centre, rotate so the long axis is x, scale by one factor
  let mx = 0, my = 0;
  for (let i = 0; i < n; i++) { mx += px[i]!; my += py[i]!; }
  mx /= Math.max(1, n); my /= Math.max(1, n);
  let sxx = 0, syy = 0, sxy = 0;
  for (let i = 0; i < n; i++) { const a = px[i]! - mx, b = py[i]! - my; sxx += a * a; syy += b * b; sxy += a * b; }
  const th = 0.5 * Math.atan2(2 * sxy, sxx - syy), co = Math.cos(th), si = Math.sin(th);
  const X = new Float64Array(n), Y = new Float64Array(n);
  let skew = 0;
  for (let i = 0; i < n; i++) { const a = px[i]! - mx, b = py[i]! - my; X[i] = a * co + b * si; Y[i] = -a * si + b * co; skew += X[i]! ** 3; }
  if (skew < 0) for (let i = 0; i < n; i++) X[i] = -X[i]!;
  let big = 1e-9;
  for (let i = 0; i < n; i++) big = Math.max(big, Math.abs(X[i]!), Math.abs(Y[i]!));
  const x = Array.from(X, (v) => Math.round((v / big) * 1e4) / 1e4), y = Array.from(Y, (v) => Math.round((v / big) * 1e4) / 1e4);

  // --- places that hold a grain, numbered by size
  places.forEach((p) => { p.members = []; });
  for (let i = 0; i < n; i++) places[placeOf[i]!]!.members.push(i);
  const live = places.filter((p) => p.members.length > 0).sort((a, b) => b.members.length - a.members.length || places.indexOf(a) - places.indexOf(b));
  const cluster = new Array<number>(n).fill(0);
  live.forEach((p, id) => p.members.forEach((i) => { cluster[i] = id; }));

  // --- names: the workspace leaf at 60%, then terms from the members' own titles (c-TF-IDF)
  const wsLeaves = new Set<string>();
  for (const w of wsCount.keys()) for (const t of wordsOf(leafOf(w))) wsLeaves.add(t);
  const tf: Map<string, number>[] = live.map(() => new Map());
  const df = new Map<string, number>();
  live.forEach((p, id) => {
    const m = tf[id]!;
    for (const i of p.members) for (const w of new Set(wordsOf(convs[i]!.title))) if (!STOP.has(w) && !wsLeaves.has(w)) m.set(w, (m.get(w) ?? 0) + 1);
    for (const w of m.keys()) df.set(w, (df.get(w) ?? 0) + 1);
  });
  const used = new Set<string>();
  const clusters = live.map((p, id) => {
    const wsN = new Map<string, number>(), hN = new Map<string, number>();
    let mxx = 0, myy = 0;
    for (const i of p.members) { const c = convs[i]!; wsN.set(c.workspace, (wsN.get(c.workspace) ?? 0) + 1); hN.set(c.harness, (hN.get(c.harness) ?? 0) + 1); mxx += x[i]!; myy += y[i]!; }
    const size = p.members.length;
    const topOf = (m: Map<string, number>) => [...m].sort((a, b) => b[1] - a[1] || (a[0] < b[0] ? -1 : 1))[0]!;
    const [wsPath, wsK] = topOf(wsN), [hName, hK] = topOf(hN);
    const ranked = [...tf[id]!].map(([w, f]) => [w, f * Math.log(Math.max(1, live.length) / (df.get(w) ?? 1)) + f * 1e-6] as const)
      .sort((a, b) => b[1] - a[1] || (a[0] < b[0] ? -1 : 1)).map(([w]) => w);
    const share = wsK / size, dominant = share >= 0.6;
    let terms = ranked.slice(0, 2), name = dominant ? (terms[0] ? `${leafOf(wsPath)} / ${terms[0]}` : leafOf(wsPath)) : terms.join(' / ') || leafOf(wsPath);
    if (used.has(name) && ranked[2]) { terms = [terms[0]!, ranked[2]]; name = dominant ? `${leafOf(wsPath)} / ${terms[1]}` : terms.join(' / '); }
    while (used.has(name)) name += ' II';
    used.add(name);
    // The centre is a real member nearest the middle; the exemplars are the three nearest it.
    mxx /= size; myy /= size;
    const near = p.members.map((i) => [i, (x[i]! - mxx) ** 2 + (y[i]! - myy) ** 2] as const).sort((a, b) => a[1] - b[1] || a[0] - b[0]);
    const c0 = near[0]![0];
    const byCentre = p.members.map((i) => [i, (x[i]! - x[c0]!) ** 2 + (y[i]! - y[c0]!) ** 2] as const).sort((a, b) => a[1] - b[1] || a[0] - b[0]);
    return {
      id, size, name, terms,
      workspace: { name: leafOf(wsPath), path: wsPath, share: Math.round(share * 100) / 100 },
      harness: { name: hName, share: Math.round((hK / size) * 100) / 100 },
      centre: [x[c0]!, y[c0]!], exemplars: byCentre.slice(0, 3).map(([i]) => ids[i]!),
    };
  });

  // --- the grid and the neighbours
  const G = 300, cell = 2 / G;
  const cellOf = (i: number) => Math.min(G - 1, Math.max(0, Math.floor((x[i]! + 1) / cell))) * G + Math.min(G - 1, Math.max(0, Math.floor((y[i]! + 1) / cell)));
  const start = new Int32Array(G * G + 1), cells = new Int32Array(n);
  for (let i = 0; i < n; i++) start[cellOf(i) + 1]!++;
  for (let c = 0; c < G * G; c++) start[c + 1]! += start[c]!;
  const fill = start.slice(0, G * G);
  for (let i = 0; i < n; i++) cells[fill[cellOf(i)]!++] = i;
  const atlas = { n, x, y, parent, grid: { cells, start, size: G } } as unknown as Atlas;
  const nn = new Array<number>(n * 3).fill(-1);
  for (let i = 0; i < n; i++) {
    const found = nearest(atlas, i, 3, false);
    for (let k = 0; k < 3; k++) nn[i * 3 + k] = found[k]?.[0] ?? -1;
    if (n > 8 && hash32(ids[i]! + 'far' + seed) % 10 === 0) {
      const r = mulberry32(hash32(ids[i]!) ^ (seed + 5));
      for (let tries = 0; tries < 30; tries++) {
        const j = Math.floor(r() * n);
        if (j === i || isKin(parent, i, j) || nn.slice(i * 3, i * 3 + 3).includes(j)) continue;
        if (islandOfWs.get(convs[j]!.workspace) === islandOfWs.get(convs[i]!.workspace)) continue;
        nn[i * 3 + (hash32(ids[i]!) % 3)] = j; break;
      }
    }
  }

  const built_ms = performance.now() - t0;
  const survey = (hash32(`${seed}:${n}:${ids[0] ?? ''}:${ids[n - 1] ?? ''}`).toString(16).padStart(8, '0'));
  const layout = { method: 'knn-force', version: 1, k: 15, epochs: 200, seed, survey, surveyed_at: '2026-11-28T12:30:00Z', placed_later: 0, neighbours_kept: Math.round((0.56 + 0.08 * mulberry32(seed + 3)()) * 100) / 100 };
  const index = {
    built_at: '2026-11-28T12:00:00Z', model: 'BAAI/bge-small-en-v1.5', dimension: 384,
    conversations_indexed: n, conversations_empty: nEmpty, conversations_total: all.length, chunks: n * 22,
  };
  const out: Atlas = {
    n, ids, x, y, cluster, nn, clusters, layout, index, parent, index_of, grid: { cells, start, size: G }, built_ms, json: '',
  };
  out.json = JSON.stringify({ status: 'ready', index, layout, points: { ids, x, y, cluster, nn }, clusters, unplaced: { count: unplaced.length, ids: unplaced } });
  return out;
}

const isKin = (parent: Int32Array, i: number, j: number) => parent[i] === j || parent[j] === i || (parent[i] !== -1 && parent[i] === parent[j]);
const kinOf = (parent: Int32Array, i: number, j: number) => (parent[i] === j ? 'parent' : parent[j] === i ? 'child' : parent[i] !== -1 && parent[i] === parent[j] ? 'sibling' : null);

/** The `want` nearest grains to i on the sheet, nearest first: [index, distance]. Kin are skipped unless `withKin`. */
function nearest(a: Atlas, i: number, want: number, withKin: boolean): [number, number][] {
  const G = a.grid.size, cell = 2 / G, { cells, start } = a.grid;
  const cx = Math.min(G - 1, Math.max(0, Math.floor((a.x[i]! + 1) / cell))), cy = Math.min(G - 1, Math.max(0, Math.floor((a.y[i]! + 1) / cell)));
  const best: [number, number][] = [];
  const visit = (gx: number, gy: number) => {
    if (gx < 0 || gy < 0 || gx >= G || gy >= G) return;
    const c = gx * G + gy;
    for (let k = start[c]!; k < start[c + 1]!; k++) {
      const j = cells[k]!;
      if (j === i || (!withKin && isKin(a.parent, i, j))) continue;
      const dx = a.x[i]! - a.x[j]!, dy = a.y[i]! - a.y[j]!, d = dx * dx + dy * dy;
      if (best.length < want || d < best[best.length - 1]![1]) {
        let p = best.length;
        while (p > 0 && (best[p - 1]![1] > d || (best[p - 1]![1] === d && best[p - 1]![0] > j))) p--;
        best.splice(p, 0, [j, d]);
        if (best.length > want) best.pop();
      }
    }
  };
  for (let ring = 0; ring <= G; ring++) {
    if (best.length >= want && ((ring - 1) * cell) ** 2 > best[want - 1]![1]) break;
    if (ring === 0) visit(cx, cy);
    else {
      for (let d = -ring; d <= ring; d++) { visit(cx + d, cy - ring); visit(cx + d, cy + ring); }
      for (let d = -ring + 1; d <= ring - 1; d++) { visit(cx - ring, cy + d); visit(cx + ring, cy + d); }
    }
  }
  return best.map(([j, d]) => [j, Math.sqrt(d)] as [number, number]);
}

// ---- the routes ----------------------------------------------------------------------------------

/** `held`: how many conversations the index leaves unplaced, empty and pending (none by default). */
export interface AtlasHost { convs: () => AtlasConv[]; seed: number; noIndex: boolean; held?: Held; json: (body: unknown, status?: number) => Response }

export function atlasHandlers(host: AtlasHost) {
  let kept: { sig: string; atlas: Atlas } | null = null;
  const get = () => {
    const cs = host.convs(), held = host.held ?? { empty: 0, pending: 0 };
    const sig = `${cs.length}:${cs[0]?.id}:${cs[cs.length - 1]?.id}:${held.empty}:${held.pending}`;
    if (!kept || kept.sig !== sig) kept = { sig, atlas: buildAtlas(cs, host.seed, held) };
    return kept.atlas;
  };
  const hint = 'siftd embed';
  const notReady = (status: string) => ({
    status, hint, index: null, layout: null, points: { ids: [], x: [], y: [], cluster: [], nn: [] }, clusters: [], unplaced: { count: 0, ids: [] },
  });
  return {
    atlas(): Response {
      const cs = host.convs();
      if (host.noIndex) return host.json(notReady('no_index'));
      if (cs.length === 0) return host.json(notReady('empty'));
      return new Response(get().json, { headers: { 'content-type': 'application/json', 'cache-control': 'no-store', 'access-control-allow-origin': '*' } });
    },
    related(id: string, q: URLSearchParams): Response {
      const cs = host.convs();
      if (!cs.some((c) => c.id === id)) return host.json({ error: 'conversation not found' }, 404);
      let n = 12;
      if (q.get('n') !== null) {
        n = Number(q.get('n'));
        if (!Number.isInteger(n) || n < 1) return host.json({ error: 'n must be a whole number from 1 to 50' }, 400);
        n = Math.min(50, n);
      }
      const kin = q.get('kin') ?? 'flag';
      if (kin !== 'flag' && kin !== 'exclude') return host.json({ error: 'kin must be flag or exclude' }, 400);
      if (host.noIndex) return host.json({ id, status: 'no_index', basis: 'conversation-mean-centred', index: null, related: [] });
      const a = get(), i = a.index_of.get(id);
      const index = { built_at: a.index.built_at, model: a.index.model };
      if (i === undefined) return host.json({ id, status: 'not_indexed', basis: 'conversation-mean-centred', index, related: [] });
      const found = nearest(a, i, n, kin === 'flag');
      const related = found.map(([j, d], k) => ({
        id: a.ids[j]!, score: Math.round((0.82 - 0.019 * k - 0.006 * ((hash32(a.ids[j]! + id) % 100) / 100) - Math.min(0.08, d * 0.05)) * 1000) / 1000, kin: kinOf(a.parent, i, j),
      }));
      // Scores fall: the sort keeps them honest after the distance term.
      related.sort((p, r) => r.score - p.score);
      return host.json({ id, status: 'ready', basis: 'conversation-mean-centred', index: { built_at: a.index.built_at, model: a.index.model }, related });
    },
  };
}
