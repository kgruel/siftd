// Plate II, the course of the weight: harness -> lab -> model -> workspace -> bill,
// laid out as numbers. No DOM, no canvas: a drawer places nodes and strokes the
// ribbon paths it is given; hit-testing and drawing share `ribbonPath`'s maths.
import { lend } from './economy';

export type StageName = 'harness' | 'lab' | 'model' | 'workspace' | 'bill';
export const STAGES: readonly StageName[] = ['harness', 'lab', 'model', 'workspace', 'bill'];
export const STAGE_TITLES: Record<StageName, string> = {
  harness: 'HARNESS', lab: 'LAB', model: 'MODEL', workspace: 'WORKSPACE', bill: 'BILL',
};

/** The bill's kinds in their fixed order; any other key follows, by name. */
export const BILL_ORDER: readonly string[] = ['cacheRead', 'uncached', 'write5m', 'write1h', 'writeOther', 'output', 'unpriced'];

export interface FlowRecord {
  harness: string;
  lab: string;
  model: string;
  workspace: string;
  /** In the caller's basis: a count, tokens or dollars. 0 or less is not drawn. */
  weight: number;
  /** Splits `weight` into the final stage's kinds (rescaled to `weight` if it does not sum to it). */
  bill: { key: string; weight: number }[];
}

export interface FlowOptions {
  width: number;
  height: number;
  nodeWidth?: number;
  gap?: number;
  minNode?: number;
  maxWorkspaces?: number;
  maxModels?: number;
  /** Ribbons under this share of the total merge into one remainder ribbon per source node. */
  minRibbon?: number;
  billOrder?: readonly string[];
}

export interface Lookups {
  name(stage: StageName, value: string): string;
  /** The mesh token that stands this value up, or '' when it has none. */
  mesh(stage: StageName, value: string): string;
  /** The ore token the value wears, or null. */
  ore(stage: StageName, value: string): string | null;
}

export interface FlowNode {
  /** Stable across layouts: `model:fable-5-2`; a pool is `model:others` or `workspace:others`. */
  key: string;
  stage: StageName;
  value: string;
  label: string;
  /** '' when this is not a mesh (the pools, and whatever the lookup says). */
  mesh: string;
  ore: string | null;
  pooled: boolean;
  x: number;
  y: number;
  h: number;
  weight: number;
  share: number;
}

export interface FlowRibbon {
  /** `from>to`; below the lab-bearing stages `from>to~lab`, since one pair can carry several labs. */
  key: string;
  from: string;
  to: string;
  /** The lab whose ore it wears. */
  lab: string;
  ore: string | null;
  x0: number; y0: number; h0: number;
  x1: number; y1: number; h1: number;
  weight: number;
  /** It ends in a pool: the remainder that was too thin or too far down to be named. */
  pooled: boolean;
}

export interface Thread {
  key: string;
  /** Five node keys, harness to bill. */
  nodes: string[];
  /** Four ribbon keys. */
  ribbons: string[];
  weight: number;
  /** Indices of the input records on this path. */
  records: number[];
}

export interface Flow {
  width: number;
  height: number;
  nodeWidth: number;
  total: number;
  conversations: number;
  stages: { key: StageName; title: string; x: number }[];
  nodes: FlowNode[];
  ribbons: FlowRibbon[];
  threads: Thread[];
}

const POOL = 'others';

interface Item {
  idx: number;
  weight: number;
  lab: string;
  vals: [string, string, string, string]; // raw harness, lab, model, workspace
  keys: [string, string, string, string]; // displayed node keys
  bill: { key: string; weight: number }[];
}

const nodeKey = (stage: StageName, value: string) => `${stage}:${value}`;
const byWeightThenKey = (w: Map<string, number>) => (a: string, b: string) => w.get(b)! - w.get(a)! || (a < b ? -1 : a > b ? 1 : 0);

function emptyFlow(o: Required<Pick<FlowOptions, 'width' | 'height' | 'nodeWidth'>>, conversations: number): Flow {
  return { width: o.width, height: o.height, nodeWidth: o.nodeWidth, total: 0, conversations, stages: stagesAt(o.width, o.nodeWidth), nodes: [], ribbons: [], threads: [] };
}

function stagesAt(width: number, nodeWidth: number): Flow['stages'] {
  const span = Math.max(0, width - nodeWidth);
  return STAGES.map((key, i) => ({ key, title: STAGE_TITLES[key], x: (span * i) / (STAGES.length - 1) }));
}

/** The key of the ribbon between two displayed nodes; `stage` is the index of its source stage. */
function ribbonKey(stage: number, from: string, to: string, lab: string): string {
  const split = stage === 3 || (stage === 2 && from === nodeKey('model', POOL));
  return split ? `${from}>${to}~${lab}` : `${from}>${to}`;
}

export function flowOf(records: readonly FlowRecord[], opts: FlowOptions, look: Lookups): Flow {
  const o = {
    nodeWidth: 12, gap: 6, minNode: 2, maxWorkspaces: 11, maxModels: 10, minRibbon: 0.004, billOrder: BILL_ORDER,
    ...opts,
  };
  const order = [...o.billOrder];
  const billRank = (key: string) => {
    const i = order.indexOf(key);
    return i < 0 ? order.length : i;
  };

  // 1. Normalise: drop what has no weight, rescale each bill to its record's weight.
  const items: Item[] = [];
  records.forEach((r, idx) => {
    if (!(r.weight > 0) || !Number.isFinite(r.weight)) return;
    const merged = new Map<string, number>();
    for (const b of r.bill) if (b.weight > 0 && Number.isFinite(b.weight)) merged.set(b.key, (merged.get(b.key) ?? 0) + b.weight);
    const sum = [...merged.values()].reduce((n, x) => n + x, 0);
    const bill = sum > 0
      ? [...merged].map(([key, w]) => ({ key, weight: (w * r.weight) / sum }))
      : [{ key: 'unpriced', weight: r.weight }];
    items.push({
      idx, weight: r.weight, lab: r.lab,
      vals: [r.harness, r.lab, r.model, r.workspace],
      keys: [nodeKey('harness', r.harness), nodeKey('lab', r.lab), nodeKey('model', r.model), nodeKey('workspace', r.workspace)],
      bill,
    });
  });
  const total = items.reduce((n, it) => n + it.weight, 0);
  if (!(total > 0)) return emptyFlow(o, 0);

  // 2. Pool beyond the caps.
  const pooledValues: Record<'model' | 'workspace', Set<string>> = { model: new Set(), workspace: new Set() };
  const caps: [2 | 3, 'model' | 'workspace', number][] = [[2, 'model', o.maxModels], [3, 'workspace', o.maxWorkspaces]];
  for (const [at, stage, cap] of caps) {
    const w = new Map<string, number>();
    for (const it of items) w.set(it.vals[at], (w.get(it.vals[at]) ?? 0) + it.weight);
    const ranked = [...w.keys()].sort(byWeightThenKey(w));
    const pooled = new Set(ranked.slice(cap));
    for (const it of items) if (pooled.has(it.vals[at])) {
      it.keys[at] = nodeKey(stage, POOL);
      pooledValues[stage].add(it.vals[at]);
    }
  }

  // 3. Ribbons under minRibbon of the total merge into the stage's pool, one ribbon per source node.
  for (const [at, stage] of caps) {
    const edge = new Map<string, number>();
    const pool = nodeKey(stage, POOL);
    for (const it of items) {
      const k = `${it.keys[at - 1]}>${it.keys[at]}`;
      edge.set(k, (edge.get(k) ?? 0) + it.weight);
    }
    // Split by lab at the lab-bearing stages is not needed to decide thinness: a ribbon is a node pair.
    for (const it of items) {
      if (it.keys[at] === pool) continue;
      if (edge.get(`${it.keys[at - 1]}>${it.keys[at]}`)! < o.minRibbon * total) {
        it.keys[at] = pool;
        pooledValues[stage].add(it.vals[at]);
      }
    }
  }

  // 4. Nodes and edges.
  interface Meta { stage: StageName; value: string; pooled: boolean }
  const meta = new Map<string, Meta>();
  const weight = new Map<string, number>();
  const bump = (m: Map<string, number>, k: string, w: number) => m.set(k, (m.get(k) ?? 0) + w);
  const see = (key: string, stage: StageName, value: string, pooled: boolean) => {
    if (!meta.has(key)) meta.set(key, { stage, value, pooled });
  };
  interface Edge { key: string; from: string; to: string; lab: string; weight: number; stage: number }
  const edges = new Map<string, Edge>();
  const link = (stage: number, from: string, to: string, lab: string, w: number) => {
    const key = ribbonKey(stage, from, to, lab);
    const e = edges.get(key);
    if (e) e.weight += w; else edges.set(key, { key, from, to, lab, weight: w, stage });
  };
  const modelLab = new Map<string, Map<string, number>>();
  for (const it of items) {
    for (let s = 0; s < 4; s++) {
      const key = it.keys[s]!;
      const pooled = (s === 2 || s === 3) && key === nodeKey(STAGES[s]!, POOL);
      see(key, STAGES[s]!, pooled ? '' : it.vals[s]!, pooled);
      bump(weight, key, it.weight);
    }
    if (it.keys[2] !== nodeKey('model', POOL)) {
      const m = modelLab.get(it.keys[2]) ?? new Map<string, number>();
      bump(m, it.vals[1], it.weight);
      modelLab.set(it.keys[2], m);
    }
    link(0, it.keys[0], it.keys[1], it.lab, it.weight);
    link(1, it.keys[1], it.keys[2], it.lab, it.weight);
    link(2, it.keys[2], it.keys[3], it.lab, it.weight);
    for (const b of it.bill) {
      const bk = nodeKey('bill', b.key);
      see(bk, 'bill', b.key, false);
      bump(weight, bk, b.weight);
      link(3, it.keys[3], bk, it.lab, b.weight);
    }
  }

  // 5. Order each stage.
  const keysOf = (stage: StageName) => [...meta].filter(([, m]) => m.stage === stage).map(([k]) => k);
  const poolLast = (keys: string[]) => {
    const pool = keys.filter((k) => meta.get(k)!.pooled);
    return [...keys.filter((k) => !meta.get(k)!.pooled), ...pool];
  };
  const heavy = byWeightThenKey(weight);
  const orders: Record<StageName, string[]> = {
    harness: keysOf('harness').sort(heavy),
    lab: keysOf('lab').sort(heavy),
    model: [], workspace: [], bill: [],
  };
  const labRank = new Map(orders.lab.map((k, i) => [k, i]));
  const labOf = (modelKey: string) => {
    const m = modelLab.get(modelKey)!;
    return [...m.keys()].sort((a, b) => m.get(b)! - m.get(a)! || (a < b ? -1 : 1))[0]!;
  };
  orders.model = poolLast(keysOf('model').sort((a, b) => {
    const pa = meta.get(a)!.pooled, pb = meta.get(b)!.pooled;
    if (pa || pb) return pa === pb ? 0 : pa ? 1 : -1;
    const la = labRank.get(nodeKey('lab', labOf(a)))!, lb = labRank.get(nodeKey('lab', labOf(b)))!;
    return la - lb || heavy(a, b);
  }));
  // Workspaces by the barycentre of their incoming ribbons, in the model stage's weight coordinates.
  const mid = new Map<string, number>();
  let run = 0;
  for (const k of orders.model) { mid.set(k, run + weight.get(k)! / 2); run += weight.get(k)!; }
  const bary = new Map<string, number>();
  const into = new Map<string, number>();
  for (const e of edges.values()) if (e.stage === 2) {
    bump(bary, e.to, mid.get(e.from)! * e.weight);
    bump(into, e.to, e.weight);
  }
  orders.workspace = poolLast(keysOf('workspace').sort((a, b) => {
    const ba = bary.get(a)! / into.get(a)!, bb = bary.get(b)! / into.get(b)!;
    return ba - bb || heavy(a, b);
  }));
  orders.bill = keysOf('bill').sort((a, b) => billRank(meta.get(a)!.value) - billRank(meta.get(b)!.value) || (a < b ? -1 : a > b ? 1 : 0));

  // 6. Place nodes: one pixel scale for every stage, so a ribbon is as thick at either end.
  const stages = stagesAt(o.width, o.nodeWidth);
  let k = Infinity;
  for (const s of STAGES) k = Math.min(k, (o.height - o.gap * Math.max(0, orders[s].length - 1)) / total);
  k = Math.max(0, k);
  const nodes: FlowNode[] = [];
  const nodeBy = new Map<string, FlowNode>();
  const position = new Map<string, number>(); // index in its stage
  for (const [si, s] of STAGES.entries()) {
    const keys = orders[s];
    const hs = lend(keys.map((key) => weight.get(key)!), total, k * total, o.minNode);
    const used = hs.reduce((n, h) => n + h, 0) + o.gap * Math.max(0, keys.length - 1);
    let y = Math.max(0, (o.height - used) / 2);
    keys.forEach((key, i) => {
      const m = meta.get(key)!;
      const w = weight.get(key)!;
      const node: FlowNode = {
        key, stage: s, value: m.value,
        label: m.pooled ? (s === 'workspace' ? `${pooledValues.workspace.size} more floors` : `${pooledValues.model.size} more`) : look.name(s, m.value),
        mesh: m.pooled ? '' : look.mesh(s, m.value),
        ore: m.pooled ? null : look.ore(s, m.value),
        pooled: m.pooled, x: stages[si]!.x, y, h: hs[i]!, weight: w, share: w / total,
      };
      nodes.push(node);
      nodeBy.set(key, node);
      position.set(key, i);
      y += hs[i]! + o.gap;
    });
  }

  // 7. Ribbons: stacked in each node in the order of their far end, so none cross inside a node.
  const labIndex = (lab: string) => labRank.get(nodeKey('lab', lab)) ?? 0;
  const list = [...edges.values()].sort((a, b) =>
    a.stage - b.stage || position.get(a.from)! - position.get(b.from)! || position.get(a.to)! - position.get(b.to)! || labIndex(a.lab) - labIndex(b.lab) || (a.key < b.key ? -1 : 1));
  const outCursor = new Map<string, number>();
  const inCursor = new Map<string, number>();
  const ribbonBy = new Map<string, FlowRibbon>();
  const outs = [...list];
  for (const e of outs) {
    const from = nodeBy.get(e.from)!;
    const c = outCursor.get(e.from) ?? from.y;
    const h = (e.weight * from.h) / from.weight;
    outCursor.set(e.from, c + h);
    ribbonBy.set(e.key, {
      key: e.key, from: e.from, to: e.to, lab: e.lab, ore: look.ore('lab', e.lab),
      x0: from.x + o.nodeWidth, y0: c, h0: h, x1: 0, y1: 0, h1: 0, weight: e.weight,
      pooled: nodeBy.get(e.to)!.pooled,
    });
  }
  const ins = [...list].sort((a, b) =>
    a.stage - b.stage || position.get(a.to)! - position.get(b.to)! || position.get(a.from)! - position.get(b.from)! || labIndex(a.lab) - labIndex(b.lab) || (a.key < b.key ? -1 : 1));
  for (const e of ins) {
    const to = nodeBy.get(e.to)!;
    const c = inCursor.get(e.to) ?? to.y;
    const h = (e.weight * to.h) / to.weight;
    inCursor.set(e.to, c + h);
    const r = ribbonBy.get(e.key)!;
    r.x1 = to.x; r.y1 = c; r.h1 = h;
  }
  const ribbons = list.map((e) => ribbonBy.get(e.key)!);

  // 8. Threads: every distinct path.
  const threads = new Map<string, Thread>();
  for (const it of items) for (const b of it.bill) {
    const nodesOf = [...it.keys, nodeKey('bill', b.key)];
    const key = nodesOf.join('>');
    let t = threads.get(key);
    if (!t) {
      const rs = [0, 1, 2, 3].map((s) => ribbonKey(s, nodesOf[s]!, nodesOf[s + 1]!, it.lab));
      t = { key, nodes: nodesOf, ribbons: rs, weight: 0, records: [] };
      threads.set(key, t);
    }
    t.weight += b.weight;
    t.records.push(it.idx);
  }

  return {
    width: o.width, height: o.height, nodeWidth: o.nodeWidth, total, conversations: items.length,
    stages, nodes, ribbons, threads: [...threads.values()].sort((a, b) => b.weight - a.weight || (a.key < b.key ? -1 : 1)),
  };
}

// ---- Tracing -----------------------------------------------------------------------

export interface Trace {
  nodes: Set<string>;
  ribbons: Set<string>;
  weight: number;
  share: number;
}

function through(flow: Flow, key: string): Thread[] {
  return flow.threads.filter((t) => t.nodes.includes(key) || t.ribbons.includes(key));
}

/** Everything on any path through that node or ribbon. */
export function trace(flow: Flow, key: string): Trace {
  const nodes = new Set<string>(), ribbons = new Set<string>();
  let weight = 0;
  for (const t of through(flow, key)) {
    for (const n of t.nodes) nodes.add(n);
    for (const r of t.ribbons) ribbons.add(r);
    weight += t.weight;
  }
  return { nodes, ribbons, weight, share: flow.total > 0 ? weight / flow.total : 0 };
}

export interface Caption {
  key: string;
  /** The names the path is sure of: one per stage where the trace passes through a single node. */
  names: string[];
  weight: number;
  share: number;
  /** Distinct input records on any path through it. */
  conversations: number;
  /** The three heaviest paths through it. */
  heaviest: { names: string[]; weight: number; share: number }[];
}

export function captionOf(flow: Flow, key: string): Caption {
  const label = new Map(flow.nodes.map((n) => [n.key, n]));
  const ts = through(flow, key);
  const tr = trace(flow, key);
  const names: string[] = [];
  for (const s of STAGES) {
    const here = [...tr.nodes].filter((k) => label.get(k)?.stage === s);
    if (here.length === 1) names.push(label.get(here[0]!)!.label);
  }
  const records = new Set<number>();
  for (const t of ts) for (const r of t.records) records.add(r);
  const heaviest = [...ts].sort((a, b) => b.weight - a.weight || (a.key < b.key ? -1 : 1)).slice(0, 3).map((t) => ({
    names: t.nodes.map((n) => label.get(n)?.label ?? n),
    weight: t.weight,
    share: flow.total > 0 ? t.weight / flow.total : 0,
  }));
  return { key, names, weight: tr.weight, share: tr.share, conversations: records.size, heaviest };
}

// ---- Drawing and hit-testing -------------------------------------------------------

/**
 * A ribbon's top edge as a cubic Bezier with horizontal tangents:
 * [x0, y0, cx, y0, cx, y1, x1, y1]. `'bottom'` is the same curve lowered by each end's height.
 * Fill the region between the two (the second reversed) to draw the band.
 */
export function ribbonPath(r: FlowRibbon, edge: 'top' | 'bottom' = 'top'): [number, number, number, number, number, number, number, number] {
  const a = edge === 'top' ? r.y0 : r.y0 + r.h0;
  const b = edge === 'top' ? r.y1 : r.y1 + r.h1;
  const c = (r.x0 + r.x1) / 2;
  return [r.x0, a, c, a, c, b, r.x1, b];
}

/** The band's top and bottom at x, or null outside it; uses `ribbonPath`'s curve. */
export function bandAt(r: FlowRibbon, x: number): { top: number; bottom: number } | null {
  if (x < r.x0 || x > r.x1) return null;
  const p = ribbonPath(r);
  const xAt = (t: number) => {
    const u = 1 - t;
    return u * u * u * p[0] + 3 * u * u * t * p[2] + 3 * u * t * t * p[4] + t * t * t * p[6];
  };
  let lo = 0, hi = 1;
  for (let i = 0; i < 40; i++) {
    const m = (lo + hi) / 2;
    if (xAt(m) < x) lo = m; else hi = m;
  }
  const t = (lo + hi) / 2;
  const s = 3 * t * t - 2 * t * t * t; // y runs y0 -> y1 by this, since both of its controls sit at the ends
  const top = r.y0 + (r.y1 - r.y0) * s;
  return { top, bottom: top + r.h0 + (r.h1 - r.h0) * s };
}

export type Hit = { kind: 'node'; key: string } | { kind: 'ribbon'; key: string } | null;

/** The node under the point, else the topmost ribbon (the last drawn) whose band contains it. */
export function hitFlow(flow: Flow, x: number, y: number, pad = 0): Hit {
  for (const n of flow.nodes) {
    if (x >= n.x - pad && x <= n.x + flow.nodeWidth + pad && y >= n.y - pad && y <= n.y + n.h + pad) return { kind: 'node', key: n.key };
  }
  for (let i = flow.ribbons.length - 1; i >= 0; i--) {
    const band = bandAt(flow.ribbons[i]!, x);
    if (band && y >= band.top && y <= band.bottom) return { kind: 'ribbon', key: flow.ribbons[i]!.key };
  }
  return null;
}

// ---- The morph ---------------------------------------------------------------------

const lerp = (a: number, b: number, t: number) => a + (b - a) * t;

/** Interpolate matched nodes and ribbons by key; the unmatched grow from, or shrink to, zero height where they stand. */
export function mixFlow(a: Flow, b: Flow, t: number): Flow {
  if (t <= 0) return a;
  if (t >= 1) return b;
  const bn = new Map(b.nodes.map((n) => [n.key, n]));
  const an = new Map(a.nodes.map((n) => [n.key, n]));
  const flat = (n: FlowNode, to: number): FlowNode => ({
    ...n, y: n.y + (n.h * (1 - to)) / 2, h: n.h * to, weight: n.weight * to, share: n.share * to,
  });
  const nodes: FlowNode[] = a.nodes.map((n) => {
    const m = bn.get(n.key);
    if (!m) return flat(n, 1 - t);
    return {
      ...(t < 0.5 ? n : m),
      x: lerp(n.x, m.x, t), y: lerp(n.y, m.y, t), h: lerp(n.h, m.h, t), weight: lerp(n.weight, m.weight, t), share: lerp(n.share, m.share, t),
    };
  });
  for (const m of b.nodes) if (!an.has(m.key)) nodes.push(flat(m, t));

  const br = new Map(b.ribbons.map((r) => [r.key, r]));
  const ar = new Map(a.ribbons.map((r) => [r.key, r]));
  const thin = (r: FlowRibbon, to: number): FlowRibbon => ({
    ...r, y0: r.y0 + (r.h0 * (1 - to)) / 2, h0: r.h0 * to, y1: r.y1 + (r.h1 * (1 - to)) / 2, h1: r.h1 * to, weight: r.weight * to,
  });
  const ribbons: FlowRibbon[] = a.ribbons.map((r) => {
    const m = br.get(r.key);
    if (!m) return thin(r, 1 - t);
    return {
      ...(t < 0.5 ? r : m),
      x0: lerp(r.x0, m.x0, t), y0: lerp(r.y0, m.y0, t), h0: lerp(r.h0, m.h0, t),
      x1: lerp(r.x1, m.x1, t), y1: lerp(r.y1, m.y1, t), h1: lerp(r.h1, m.h1, t),
      weight: lerp(r.weight, m.weight, t),
    };
  });
  for (const m of b.ribbons) if (!ar.has(m.key)) ribbons.push(thin(m, t));

  const near = t < 0.5 ? a : b;
  return {
    width: lerp(a.width, b.width, t), height: lerp(a.height, b.height, t), nodeWidth: lerp(a.nodeWidth, b.nodeWidth, t),
    total: lerp(a.total, b.total, t), conversations: near.conversations,
    stages: a.stages.map((s, i) => (b.stages[i] ? { ...s, x: lerp(s.x, b.stages[i]!.x, t) } : s)),
    nodes, ribbons, threads: near.threads,
  };
}

// ---- The keyboard twin -------------------------------------------------------------

export interface StageItem {
  key: string;
  label: string;
  /** The mesh token, '' when there is none. */
  token: string;
  weight: number;
  share: number;
  /** Where its weight goes next: the three largest shares of this node's own weight. */
  top: { key: string; label: string; share: number }[];
}

export function stageLists(flow: Flow): { stage: StageName; title: string; items: StageItem[] }[] {
  const nodeBy = new Map(flow.nodes.map((n) => [n.key, n]));
  const out = new Map<string, Map<string, number>>();
  for (const r of flow.ribbons) {
    const m = out.get(r.from) ?? new Map<string, number>();
    m.set(r.to, (m.get(r.to) ?? 0) + r.weight);
    out.set(r.from, m);
  }
  return STAGES.map((stage) => ({
    stage,
    title: STAGE_TITLES[stage],
    items: flow.nodes.filter((n) => n.stage === stage).map((n) => ({
      key: n.key,
      label: n.label,
      token: n.mesh,
      weight: n.weight,
      share: n.share,
      top: [...(out.get(n.key) ?? [])]
        .sort((a, b) => b[1] - a[1] || (a[0] < b[0] ? -1 : 1))
        .slice(0, 3)
        .map(([to, w]) => ({ key: to, label: nodeBy.get(to)!.label, share: n.weight > 0 ? w / n.weight : 0 })),
    })),
  }));
}
