// The relief: how many grains lie together, drawn as a surveyor draws ground. Pure: no clock, no drawing.
//
// 1. Density: every grain splatted onto a grid (bilinear, so a grain's mass is one whatever the cell), then
//    smoothed by a Gaussian of `sigma` sheet units (separable, two passes), and read as grains a CELL, the
//    legend's own unit: a square of the sheet `cell` units a side, chosen once a survey from a 1-2-5 run so
//    the densest ground stands about seven doublings high.
// 2. Levels that double (1, 2, 4, 8 … grains a cell), so the legend says it in three words. Every fifth is
//    an index contour.
// 3. Marching squares at each level, the saddles settled by the cell's mean, chained edge to edge into
//    polylines, never closed with closePath (Chrome's is linear in the path: README): a ring is a polyline
//    that comes back to its first vertex. Simplified (Douglas-Peucker) to a tolerance in sheet units.
// 4. The sun's side (Tanaka): each segment's downhill normal against the one sun, upper left. Facing it
//    the slope is lit (thin, light), facing away it is in shade (ink, heavier), between it is plain: three
//    hard steps, no gradient. By Night nothing is lit: the draw paints every step the same chalk.
//
// The ground is the whole archive, whatever the sift: it is computed once a survey, and again only for the
// window when the view settles zoomed in (finer cells over the same smoothed ground, so the same hills).

/** Facing steps: lit, plain, shade. */
export const LIT = 0, PLAIN = 1, SHADE = 2;
/** The one sun, upper left: the unit vector toward it, in sheet coordinates (y down). */
export const SUN: readonly [number, number] = [-Math.SQRT1_2, -Math.SQRT1_2];
/** A segment's facing (its downhill normal against the sun) past this is lit, below its negative in shade. */
export const FACING_CUT = 0.38;
/** Every fifth level is an index contour. */
export const INDEX_EVERY = 5;
/** The legend's cell sides on offer, sheet units (a 1-2-5 run). */
export const CELLS = [2, 2.5, 4, 5, 8, 10, 16, 20, 25, 40, 50] as const;
/** The densest ground stands about this many doublings high. */
export const TOP_LEVELS = 7;

export interface Grid {
  /** Its top-left corner and cell side, sheet units; nx by ny samples, at cell corners. */
  x0: number;
  y0: number;
  s: number;
  nx: number;
  ny: number;
  /** Grains a legend cell, sample (i, j) at `v[j * nx + i]`. */
  v: Float32Array;
}

/**
 * The smoothing bandwidth for a survey of n grains (sheet units): wide enough that a grain alone raises no
 * hill of its own (ground is grains together), a little wider as the sheet is sparser.
 */
export const sigmaOf = (n: number): number => Math.min(18, Math.max(5, 9 * Math.pow(20000 / Math.max(1, n), 0.1)));

/** A Gaussian's taps for sigma in cells, out to three sigma, summing to one. */
export function gaussian(sc: number): Float32Array {
  const r = Math.max(1, Math.ceil(3 * sc));
  const k = new Float32Array(2 * r + 1);
  let sum = 0;
  for (let i = -r; i <= r; i++) { const w = Math.exp(-(i * i) / (2 * sc * sc)); k[i + r] = w; sum += w; }
  for (let i = 0; i < k.length; i++) k[i]! /= sum;
  return k;
}

/** One separable pass along x (dir 0) or y (dir 1), clamped at the edges as zero. */
function pass(src: Float32Array, nx: number, ny: number, k: Float32Array, dir: number): Float32Array {
  const out = new Float32Array(src.length), r = (k.length - 1) >> 1;
  if (dir === 0) {
    for (let j = 0; j < ny; j++) {
      const row = j * nx;
      for (let i = 0; i < nx; i++) {
        const v = src[row + i]!;
        if (v === 0) continue;
        const a = Math.max(0, i - r), b = Math.min(nx - 1, i + r);
        for (let q = a; q <= b; q++) out[row + q]! += v * k[q - i + r]!;
      }
    }
  } else {
    for (let j = 0; j < ny; j++) {
      const a = Math.max(0, j - r), b = Math.min(ny - 1, j + r);
      for (let q = a; q <= b; q++) {
        const w = k[q - j + r]!, from = j * nx, to = q * nx;
        for (let i = 0; i < nx; i++) { const v = src[from + i]!; if (v !== 0) out[to + i]! += v * w; }
      }
    }
  }
  return out;
}

/**
 * The density over a box of the sheet: grains a legend cell (`cell` units a side), sampled every `s` units,
 * smoothed by `sigma` units. Grains outside the box by more than three sigma are left out (they add nothing).
 */
export function densityGrid(x: Float32Array, y: Float32Array, n: number, bx0: number, by0: number, bx1: number, by1: number, s: number, sigma: number, cell: number): Grid {
  const nx = Math.max(2, Math.ceil((bx1 - bx0) / s) + 1), ny = Math.max(2, Math.ceil((by1 - by0) / s) + 1);
  const raw = new Float32Array(nx * ny);
  const reach = 3 * sigma;
  for (let p = 0; p < n; p++) {
    const px = x[p]!, py = y[p]!;
    if (px < bx0 - reach || px > bx1 + reach || py < by0 - reach || py > by1 + reach) continue;
    const fx = (px - bx0) / s, fy = (py - by0) / s;
    const i = Math.floor(fx), j = Math.floor(fy), u = fx - i, w = fy - j;
    // A grain past the box's edge but within reach still warms it: its mass lands on the nearest edge sample.
    const i0 = i < 0 ? 0 : i > nx - 1 ? nx - 1 : i, i1 = i + 1 < 0 ? 0 : i + 1 > nx - 1 ? nx - 1 : i + 1;
    const j0 = (j < 0 ? 0 : j > ny - 1 ? ny - 1 : j) * nx, j1 = (j + 1 < 0 ? 0 : j + 1 > ny - 1 ? ny - 1 : j + 1) * nx;
    raw[j0 + i0]! += (1 - u) * (1 - w);
    raw[j0 + i1]! += u * (1 - w);
    raw[j1 + i0]! += (1 - u) * w;
    raw[j1 + i1]! += u * w;
  }
  const k = gaussian(sigma / s);
  const v = pass(pass(raw, nx, ny, k, 0), nx, ny, k, 1);
  // Mass a sample is grains in an s-by-s square; a legend cell is (cell / s)^2 of them.
  const scale = (cell * cell) / (s * s);
  for (let q = 0; q < v.length; q++) v[q]! *= scale;
  return { x0: bx0, y0: by0, s, nx, ny, v };
}

/** The density at a sheet point, bilinear between samples (0 outside the grid). */
export function densityAt(g: Grid, x: number, y: number): number {
  const fx = (x - g.x0) / g.s, fy = (y - g.y0) / g.s;
  const i = Math.floor(fx), j = Math.floor(fy);
  if (i < 0 || j < 0 || i >= g.nx - 1 || j >= g.ny - 1) return 0;
  const u = fx - i, w = fy - j, v = g.v, o = j * g.nx + i;
  return v[o]! * (1 - u) * (1 - w) + v[o + 1]! * u * (1 - w) + v[o + g.nx]! * (1 - u) * w + v[o + g.nx + 1]! * u * w;
}

/** The gradient at a sheet point (uphill), central differences on the bilinear surface. */
export function gradientAt(g: Grid, x: number, y: number): [number, number] {
  const d = g.s * 0.5;
  return [(densityAt(g, x + d, y) - densityAt(g, x - d, y)) / (2 * d), (densityAt(g, x, y + d) - densityAt(g, x, y - d)) / (2 * d)];
}

/** The legend's cell for a survey: the side from CELLS (at most `most`) whose densest ground stands about TOP_LEVELS doublings. */
export function cellFor(peakAtUnit: number, most = Infinity): number {
  // Density scales with the cell's area: at side c the peak is peakAtUnit * c^2. Aim it at 2^(TOP_LEVELS - 0.5).
  const aim = Math.pow(2, TOP_LEVELS - 0.5);
  let best: number = CELLS[0], err = Infinity;
  for (const c of CELLS) {
    if (c > most) break;
    const e = Math.abs(Math.log2(Math.max(1e-9, peakAtUnit * c * c)) - Math.log2(aim));
    if (e < err) { err = e; best = c; }
  }
  return best;
}

/** The levels that double from one grain a cell up to the densest ground. */
export function levelsUpTo(peak: number): number[] {
  const out: number[] = [];
  for (let l = 1; l <= peak && out.length < 16; l *= 2) out.push(l);
  return out;
}

// ---- Marching squares --------------------------------------------------------------------------------

/** Polylines in sheet units, flat: polyline q runs over vertices start[q] to start[q + 1] - 1. */
export interface Lines {
  xy: Float32Array;
  start: Int32Array;
  /** Per polyline, its level's index (0 is one grain a cell). */
  level: Uint8Array;
  /** Per vertex, the facing of the segment from it to the next (LIT, PLAIN, SHADE); the last vertex's is unused. */
  step: Uint8Array;
  /** Segments in all, for the budget. */
  segments: number;
  /** Per polyline, 1 when it is a summit's ring: a closed ring with no ring of the next level inside it. */
  top: Uint8Array;
  /** Per polyline, a closed ring's larger side (sheet units), 0 for an open line: a ring too small for its stroke is not drawn (draw.ts `blot`). */
  span: Float32Array;
}

/** Each closed ring's larger side (sheet units); 0 for an open line. */
export function spansOf(xy: Float32Array, start: Int32Array): Float32Array {
  const n = start.length - 1, out = new Float32Array(n);
  for (let q = 0; q < n; q++) {
    const a = start[q]!, b = start[q + 1]! - 1;
    if (b <= a + 2 || xy[2 * a] !== xy[2 * b] || xy[2 * a + 1] !== xy[2 * b + 1]) continue;
    let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    for (let i = a; i <= b; i++) { const x = xy[2 * i]!, y = xy[2 * i + 1]!; if (x < x0) x0 = x; if (x > x1) x1 = x; if (y < y0) y0 = y; if (y > y1) y1 = y; }
    out[q] = Math.max(x1 - x0, y1 - y0);
  }
  return out;
}

// The 16 cases: corners tl=8, tr=4, br=2, bl=1 above the level; edges top 0, right 1, bottom 2, left 3.
// Each case's segments as pairs of edges (5 and 10, the saddles, are settled by the cell's mean below).
const CASES: readonly (readonly number[])[] = [
  [], [3, 2], [2, 1], [3, 1], [0, 1], [], [0, 2], [3, 0],
  [3, 0], [0, 2], [], [0, 1], [3, 1], [2, 1], [3, 2], [],
];

/** One level's contour segments, each endpoint keyed by the grid edge it crosses, then chained; each line with the sample on its high side where it starts. */
function contour(g: Grid, level: number): { pts: number[]; hi: number }[] {
  const { nx, ny, v } = g;
  // Edge ids: horizontal edge (i, j)-(i+1, j) is j*(nx-1)+i; vertical edge (i, j)-(i, j+1) is H + j*nx + i.
  const H = (nx - 1) * ny;
  const pos = new Map<number, [number, number]>();
  const at = (e: number): [number, number] => {
    let p = pos.get(e);
    if (p) return p;
    if (e < H) {
      const j = Math.floor(e / (nx - 1)), i = e - j * (nx - 1);
      const a = v[j * nx + i]!, b = v[j * nx + i + 1]!;
      const t = (level - a) / (b - a);
      p = [g.x0 + (i + t) * g.s, g.y0 + j * g.s];
    } else {
      const f = e - H, j = Math.floor(f / nx), i = f - j * nx;
      const a = v[j * nx + i]!, b = v[(j + 1) * nx + i]!;
      const t = (level - a) / (b - a);
      p = [g.x0 + i * g.s, g.y0 + (j + t) * g.s];
    }
    pos.set(e, p);
    return p;
  };
  const segA: number[] = [], segB: number[] = [];
  for (let j = 0; j < ny - 1; j++) {
    for (let i = 0; i < nx - 1; i++) {
      const tl = v[j * nx + i]!, tr = v[j * nx + i + 1]!, br = v[(j + 1) * nx + i + 1]!, bl = v[(j + 1) * nx + i]!;
      const c = (tl >= level ? 8 : 0) | (tr >= level ? 4 : 0) | (br >= level ? 2 : 0) | (bl >= level ? 1 : 0);
      if (c === 0 || c === 15) continue;
      const e = [j * (nx - 1) + i, H + j * nx + i + 1, (j + 1) * (nx - 1) + i, H + j * nx + i];
      let pairs: readonly number[] = CASES[c]!;
      if (c === 5 || c === 10) {
        const mid = (tl + tr + br + bl) / 4 >= level;
        // 5: tr and bl high. A high middle joins them (the ground runs through): cut off tl and br.
        pairs = c === 5 ? (mid ? [3, 0, 2, 1] : [0, 1, 3, 2]) : (mid ? [0, 1, 3, 2] : [3, 0, 2, 1]);
      }
      for (let q = 0; q < pairs.length; q += 2) { segA.push(e[pairs[q]!]!); segB.push(e[pairs[q + 1]!]!); }
    }
  }
  // Chain: each edge is the end of at most two segments.
  const ends = new Map<number, number[]>();
  for (let s = 0; s < segA.length; s++) {
    for (const e of [segA[s]!, segB[s]!]) { const l = ends.get(e); if (l) l.push(s); else ends.set(e, [s]); }
  }
  const used = new Uint8Array(segA.length);
  const out: { pts: number[]; hi: number }[] = [];
  // The sample at the high end of an edge.
  const highOf = (e: number): number => {
    if (e < H) { const j = Math.floor(e / (nx - 1)), i = e - j * (nx - 1), a = j * nx + i; return v[a]! >= level ? a : a + 1; }
    const f = e - H, j = Math.floor(f / nx), i = f - j * nx, a = j * nx + i; return v[a]! >= level ? a : a + nx;
  };
  const walk = (s0: number, from: number): { pts: number[]; hi: number } => {
    // From edge `from` along segment s0, then onward while the far edge has an unused segment.
    const pts: number[] = [];
    let s = s0, e = from;
    const p0 = at(e);
    pts.push(p0[0], p0[1]);
    for (;;) {
      used[s] = 1;
      const next = segA[s] === e ? segB[s]! : segA[s]!;
      const p = at(next);
      pts.push(p[0], p[1]);
      const l = ends.get(next)!;
      const t = l.find((q) => !used[q]);
      if (t === undefined) break;
      s = t; e = next;
    }
    return { pts, hi: highOf(from) };
  };
  // Open lines first (they start at an edge with one segment), then rings.
  for (const [e, l] of ends) if (l.length === 1 && !used[l[0]!]) out.push(walk(l[0]!, e));
  for (let s = 0; s < segA.length; s++) if (!used[s]) out.push(walk(s, segA[s]!));
  return out;
}

/** The connected pieces of ground at or above `level` (4-neighbours): each sample's piece (-1 below), and each piece's top. */
export function groundsOf(g: Grid, level: number): { label: Int32Array; top: Float32Array } {
  const { nx, ny, v } = g, label = new Int32Array(nx * ny).fill(-1), tops: number[] = [];
  const stack: number[] = [];
  for (let q = 0; q < v.length; q++) {
    if (label[q] !== -1 || v[q]! < level) continue;
    const id = tops.length;
    let top = 0;
    label[q] = id; stack.push(q);
    while (stack.length > 0) {
      const a = stack.pop()!, i = a % nx;
      if (v[a]! > top) top = v[a]!;
      for (const b of [i > 0 ? a - 1 : -1, i < nx - 1 ? a + 1 : -1, a >= nx ? a - nx : -1, a + nx < nx * ny ? a + nx : -1]) {
        if (b >= 0 && label[b] === -1 && v[b]! >= level) { label[b] = id; stack.push(b); }
      }
    }
    tops.push(top);
  }
  return { label, top: Float32Array.from(tops) };
}

/** Douglas-Peucker on a flat polyline, to `tol` units; the ends kept (a ring keeps its closing vertex). */
export function simplify(pts: number[], tol: number): number[] {
  const n = pts.length / 2;
  if (n <= 2 || tol <= 0) return pts;
  const keep = new Uint8Array(n);
  keep[0] = 1; keep[n - 1] = 1;
  const stack: number[] = [0, n - 1];
  const t2 = tol * tol;
  while (stack.length > 0) {
    const b = stack.pop()!, a = stack.pop()!;
    const ax = pts[2 * a]!, ay = pts[2 * a + 1]!, bx = pts[2 * b]!, by = pts[2 * b + 1]!;
    const dx = bx - ax, dy = by - ay, L = dx * dx + dy * dy;
    let far = -1, best = t2;
    for (let i = a + 1; i < b; i++) {
      const px = pts[2 * i]! - ax, py = pts[2 * i + 1]! - ay;
      let d: number;
      if (L === 0) d = px * px + py * py;
      else { const c = (px * dy - py * dx); d = (c * c) / L; }
      if (d > best) { best = d; far = i; }
    }
    if (far >= 0) { keep[far] = 1; stack.push(a, far, far, b); }
  }
  const out: number[] = [];
  for (let i = 0; i < n; i++) if (keep[i]) out.push(pts[2 * i]!, pts[2 * i + 1]!);
  return out;
}

/**
 * Chaikin's corner cutting, `passes` times: each segment's quarter points replace its corners, so a polyline
 * drafted from samples becomes the smooth curve a draughtsman would ink (the density is already smoothed: this
 * invents nothing). A ring (it ends where it began) is cut all the way round; an open line keeps its ends.
 */
export function chaikin(pts: number[], passes = 2): number[] {
  let p = pts;
  for (let k = 0; k < passes; k++) {
    const n = p.length / 2;
    if (n < 3) return p;
    const ring = p[0] === p[2 * n - 2] && p[1] === p[2 * n - 1];
    const out: number[] = [];
    if (!ring) out.push(p[0]!, p[1]!);
    const m = ring ? n - 1 : n - 1;
    for (let i = 0; i < m; i++) {
      const ax = p[2 * i]!, ay = p[2 * i + 1]!, bx = p[2 * i + 2]!, by = p[2 * i + 3]!;
      out.push(0.75 * ax + 0.25 * bx, 0.75 * ay + 0.25 * by, 0.25 * ax + 0.75 * bx, 0.25 * ay + 0.75 * by);
    }
    if (ring) out.push(out[0]!, out[1]!);
    else out.push(p[2 * n - 2]!, p[2 * n - 1]!);
    p = out;
  }
  return p;
}

/** A segment's facing step from its downhill normal against the sun. */
export function facingOf(gx: number, gy: number): number {
  const m = Math.hypot(gx, gy);
  if (m === 0) return PLAIN;
  // Downhill is minus the gradient.
  const d = (-gx * SUN[0] - gy * SUN[1]) / m;
  return d > FACING_CUT ? LIT : d < -FACING_CUT ? SHADE : PLAIN;
}

/**
 * Every level's contours over a grid, simplified to `tol` units, each segment's facing found. A ring of the
 * first level is drawn only round ground that reaches the second somewhere (`ground(x, y)`, asked at the
 * sample on its high side): a grain alone lies in open water as a grain, with no ring of its own.
 */
export function contours(g: Grid, levels: readonly number[], tol: number, ground: (x: number, y: number) => boolean = () => true, smooth = 0): Lines {
  const xy: number[] = [], start: number[] = [], level: number[] = [], step: number[] = [];
  let segments = 0;
  levels.forEach((l, li) => {
    for (const { pts: raw, hi } of contour(g, l)) {
      if (li === 0 && !ground(g.x0 + (hi % g.nx) * g.s, g.y0 + Math.floor(hi / g.nx) * g.s)) continue;
      // Smoothed, then thinned again: Chaikin quadruples the vertices, most of them on near-straight runs.
      const pts = smooth > 0 ? simplify(chaikin(simplify(raw, tol), smooth), tol * 0.5) : simplify(raw, tol);
      const n = pts.length / 2;
      if (n < 2) continue;
      start.push(xy.length / 2);
      level.push(li);
      for (let i = 0; i < n; i++) {
        xy.push(pts[2 * i]!, pts[2 * i + 1]!);
        if (i < n - 1) {
          const [gx, gy] = gradientAt(g, (pts[2 * i]! + pts[2 * i + 2]!) / 2, (pts[2 * i + 1]! + pts[2 * i + 3]!) / 2);
          step.push(facingOf(gx, gy));
        } else step.push(PLAIN);
      }
      segments += n - 1;
    }
  });
  start.push(xy.length / 2);
  const XY = Float32Array.from(xy), S = Int32Array.from(start), L = Uint8Array.from(level);
  return { xy: XY, start: S, level: L, step: Uint8Array.from(step), segments, top: summitsOf(XY, S, L), span: spansOf(XY, S) };
}

/** Which polylines are a summit's ring: closed, and holding no polyline of the next level (its first vertex) inside. */
export function summitsOf(xy: Float32Array, start: Int32Array, level: Uint8Array): Uint8Array {
  const n = start.length - 1, top = new Uint8Array(n);
  const closed = (q: number) => { const a = start[q]!, b = start[q + 1]! - 1; return b > a + 2 && xy[2 * a] === xy[2 * b] && xy[2 * a + 1] === xy[2 * b + 1]; };
  const inside = (q: number, px: number, py: number) => {
    let hit = false;
    for (let i = start[q]!, j = start[q + 1]! - 1; i < start[q + 1]!; j = i++) {
      const xi = xy[2 * i]!, yi = xy[2 * i + 1]!, xj = xy[2 * j]!, yj = xy[2 * j + 1]!;
      if ((yi > py) !== (yj > py) && px < ((xj - xi) * (py - yi)) / (yj - yi) + xi) hit = !hit;
    }
    return hit;
  };
  for (let q = 0; q < n; q++) {
    if (!closed(q)) continue;
    let higher = false;
    for (let r = 0; r < n && !higher; r++) if (level[r] === level[q]! + 1 && inside(q, xy[2 * start[r]!]!, xy[2 * start[r]! + 1]!)) higher = true;
    top[q] = higher ? 0 : 1;
  }
  return top;
}

export const isIndex = (levelIndex: number): boolean => (levelIndex + 1) % INDEX_EVERY === 0;

// ---- A survey's relief --------------------------------------------------------------------------------

export interface Relief {
  /** The atlas it is of (its `seq`). */
  seq: number;
  sigma: number;
  /** The legend's cell side, sheet units; the levels in grains a cell. */
  cell: number;
  levels: number[];
  /** The whole survey's grid and contours (the window's, finer, are made when a view settles). */
  grid: Grid;
  lines: Lines;
  /** Whether the ground at a sheet point (at or above the first level) reaches the second level somewhere. */
  ground: (x: number, y: number) => boolean;
  /**
   * Per cluster id, its summit: its own peak (`peaksOf`), where its triangle, name, leader and square stand, and
   * how many of its own grains lie round it there.
   */
  summits: Map<number, { x: number; y: number; d: number; i: number }>;
  /** Per cluster id, the box round its members (sheet units), for a glide that frames it. */
  boxes: Map<number, [number, number, number, number]>;
  /** Per cluster id, the island its summit stands on (a piece of first-level ground; a place on none is its own, < 0). */
  islands: Map<number, number>;
  ms: number;
}

/** The base grid's samples across the survey's long side. */
export const BASE_SAMPLES = 360;

/** The whole survey's relief: its bandwidth, its legend's cell and levels, its contours, its summits. */
export function reliefOf(seq: number, x: Float32Array, y: Float32Array, n: number, cluster: Int32Array, box: { x0: number; y0: number; x1: number; y1: number }): Relief {
  const sigma = sigmaOf(n);
  const span = Math.max(box.x1 - box.x0, box.y1 - box.y0);
  const s = Math.max(sigma / 4, span / BASE_SAMPLES);
  const m = 3 * sigma;
  // First at a unit cell, to find the peak; then the legend's cell is chosen and the grid rescaled.
  const g = densityGrid(x, y, n, box.x0 - m, box.y0 - m, box.x1 + m, box.y1 + m, s, sigma, 1);
  let peak = 0;
  for (let q = 0; q < g.v.length; q++) if (g.v[q]! > peak) peak = g.v[q]!;
  // A grain alone must not reach the second level: its peak is cell^2 / (2 pi sigma^2), so the cell stays under
  // sqrt(4 pi) sigma; then "a ring only round ground that reaches the second level" leaves a lone grain bare.
  const cell = cellFor(peak, Math.sqrt(4 * Math.PI) * sigma * 0.98);
  const c2 = cell * cell;
  for (let q = 0; q < g.v.length; q++) g.v[q]! *= c2;
  const levels = levelsUpTo(peak * c2);
  const summits = peaksOf(x, y, n, cluster, sigma);
  const boxes = new Map<number, [number, number, number, number]>();
  for (let i = 0; i < n; i++) {
    const c = cluster[i]!;
    if (c < 0) continue;
    const b = boxes.get(c);
    if (!b) boxes.set(c, [x[i]!, y[i]!, x[i]!, y[i]!]);
    else { if (x[i]! < b[0]) b[0] = x[i]!; if (y[i]! < b[1]) b[1] = y[i]!; if (x[i]! > b[2]) b[2] = x[i]!; if (y[i]! > b[3]) b[3] = y[i]!; }
  }
  const ground = groundOn(g, levels);
  const pieces = groundsOf(g, levels[0] ?? 1);
  const islands = new Map<number, number>();
  for (const [id, top] of summits) {
    const i = Math.min(g.nx - 1, Math.max(0, Math.round((top.x - g.x0) / g.s))), j = Math.min(g.ny - 1, Math.max(0, Math.round((top.y - g.y0) / g.s)));
    const label = pieces.label[j * g.nx + i]!;
    islands.set(id, label >= 0 ? label : -1 - id);
  }
  return { seq, sigma, cell, levels, grid: g, lines: contours(g, levels, s * 0.35, ground), ground, summits, boxes, islands, ms: 0 };
}

/**
 * Each place's own peak: its member with the most of its own place round it (its grains counted in cells of one
 * bandwidth, a member's 3 by 3 cells summed; the first member in order of the equals). Not the member on the
 * densest ground of every place together: where places meet in a dense core that falls into one knot for a dozen
 * of them, some far from where their own grains gather (a name stood by a hill holding 2 of its 335 grains). One
 * pass a place over a shared count grid, cleared after it.
 */
export function peaksOf(x: Float32Array, y: Float32Array, n: number, cluster: Int32Array, sigma: number): Map<number, { x: number; y: number; d: number; i: number }> {
  const nc = Math.ceil(1000 / sigma) + 3, cell = (v: number) => Math.min(nc - 2, Math.max(1, Math.floor(v / sigma) + 1));
  // The members grouped by place, in order (a counting sort).
  const ids = [...new Set(Array.from(cluster.subarray(0, n)).filter((c) => c >= 0))].sort((p, q) => p - q);
  const slot = new Map(ids.map((c, k) => [c, k])), start = new Int32Array(ids.length + 1);
  for (let i = 0; i < n; i++) if (cluster[i]! >= 0) start[slot.get(cluster[i]!)! + 1]!++;
  for (let k = 0; k < ids.length; k++) start[k + 1]! += start[k]!;
  const fill = start.slice(0, ids.length), order = new Int32Array(start[ids.length]!);
  for (let i = 0; i < n; i++) if (cluster[i]! >= 0) order[fill[slot.get(cluster[i]!)!]!++] = i;
  const counts = new Int32Array(nc * nc), out = new Map<number, { x: number; y: number; d: number; i: number }>();
  ids.forEach((c, k) => {
    for (let q = start[k]!; q < start[k + 1]!; q++) { const i = order[q]!; counts[cell(y[i]!) * nc + cell(x[i]!)]!++; }
    let best = -1, most = -1;
    for (let q = start[k]!; q < start[k + 1]!; q++) {
      const i = order[q]!, at = cell(y[i]!) * nc + cell(x[i]!);
      const d = counts[at - nc - 1]! + counts[at - nc]! + counts[at - nc + 1]! + counts[at - 1]! + counts[at]! + counts[at + 1]! + counts[at + nc - 1]! + counts[at + nc]! + counts[at + nc + 1]!;
      if (d > most) { most = d; best = i; }
    }
    for (let q = start[k]!; q < start[k + 1]!; q++) { const i = order[q]!; counts[cell(y[i]!) * nc + cell(x[i]!)] = 0; }
    if (best >= 0) out.set(c, { x: x[best]!, y: y[best]!, d: most, i: best });
  });
  return out;
}

/** Whether ground at a sheet point reaches the second level: the piece of first-level ground under it, on this grid. */
export function groundOn(g: Grid, levels: readonly number[]): (x: number, y: number) => boolean {
  if (levels.length < 2) return () => false;
  const { label, top } = groundsOf(g, levels[0]!);
  return (x, y) => {
    // The cell under the point: its corner on the most ground decides.
    const i = Math.min(g.nx - 2, Math.max(0, Math.floor((x - g.x0) / g.s))), j = Math.min(g.ny - 2, Math.max(0, Math.floor((y - g.y0) / g.s)));
    let best = -1, bv = -Infinity;
    for (const q of [j * g.nx + i, j * g.nx + i + 1, (j + 1) * g.nx + i, (j + 1) * g.nx + i + 1]) if (g.v[q]! > bv) { bv = g.v[q]!; best = q; }
    const id = label[best]!;
    return id >= 0 && top[id]! >= levels[1]!;
  };
}

/** On screen a sample of the ground is no finer than this and no coarser than twice it (CSS px). */
export const SAMPLE_PX = 6;

/**
 * The ground's sample at a view: the survey's cell halved (or doubled) until it is between 6 and 12 CSS px on
 * screen, so the relief is re-cut only when the zoom crosses a doubling, and always on the same grid as the
 * survey (anchored at the sheet's origin), so a pan at one zoom never moves a line.
 */
export function sampleAt(cell: number, unitPx: number): number {
  let s = cell;
  while (s * unitPx > 2 * SAMPLE_PX) s /= 2;
  while (s * unitPx < SAMPLE_PX) s *= 2;
  return s;
}

/** The contours over a box of the sheet at the view's sample, the box snapped out to the anchored grid, smoothed twice. */
export function linesAt(r: Relief, x: Float32Array, y: Float32Array, n: number, s: number, bx0: number, by0: number, bx1: number, by1: number): Lines {
  const x0 = Math.floor(bx0 / s) * s, y0 = Math.floor(by0 / s) * s, x1 = Math.ceil(bx1 / s) * s, y1 = Math.ceil(by1 / s) * s;
  const g = densityGrid(x, y, n, x0, y0, x1, y1, s, r.sigma, r.cell);
  return contours(g, r.levels, s * 0.04, r.ground, 2);
}

/** The deepest zoom: the map's shorter side still spans six bandwidths, so a hill and its slopes are in view. */
export const HILL_SIGMAS = 6;
export const zoomMaxOf = (sigma: number, k0: number, mapShort: number): number => Math.max(2, Math.min(64, mapShort / (HILL_SIGMAS * sigma * k0)));
