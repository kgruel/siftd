// Hit-testing: a uniform grid of CELL px over the table in compressed rows (a
// counting sort: `items[start[c]..start[c+1]]` are the grains whose rest centre
// is in cell c). Built once per answer from its targets, in O(n). Tested
// against where grains rest, never where they fly.

export const CELL = 16;

export interface Grid {
  cols: number;
  rows: number;
  start: Int32Array;
  items: Int32Array;
  x: Float32Array;
  y: Float32Array;
  r: Float32Array;
}

/** A grid over the grains `pick(i)` admits (the rest are left out of every query). */
export function buildGrid(x: Float32Array, y: Float32Array, r: Float32Array, n: number, width: number, height: number, pick: (i: number) => boolean): Grid {
  const cols = Math.max(1, Math.ceil(width / CELL)), rows = Math.max(1, Math.ceil(height / CELL));
  const cells = cols * rows, start = new Int32Array(cells + 1), of = new Int32Array(n).fill(-1);
  let m = 0;
  for (let i = 0; i < n; i++) {
    if (!pick(i)) continue;
    const cx = Math.min(cols - 1, Math.max(0, Math.floor(x[i]! / CELL))), cy = Math.min(rows - 1, Math.max(0, Math.floor(y[i]! / CELL)));
    const c = cy * cols + cx;
    of[i] = c; start[c + 1]!++; m++;
  }
  for (let c = 0; c < cells; c++) start[c + 1]! += start[c]!;
  const fill = start.slice(0, cells), items = new Int32Array(m);
  for (let i = 0; i < n; i++) if (of[i]! >= 0) items[fill[of[i]!]!++] = i;
  return { cols, rows, start, items, x, y, r };
}

/** Calls `visit` for each grain in the cells covering [x0, x1] x [y0, y1]. */
export function eachIn(g: Grid, x0: number, y0: number, x1: number, y1: number, visit: (i: number) => void): void {
  const c0 = Math.max(0, Math.floor(x0 / CELL)), c1 = Math.min(g.cols - 1, Math.floor(x1 / CELL));
  const r0 = Math.max(0, Math.floor(y0 / CELL)), r1 = Math.min(g.rows - 1, Math.floor(y1 / CELL));
  for (let ry = r0; ry <= r1; ry++) {
    for (let cx = c0; cx <= c1; cx++) {
      const c = ry * g.cols + cx;
      for (let k = g.start[c]!; k < g.start[c + 1]!; k++) visit(g.items[k]!);
    }
  }
}

/** The grain nearest (x, y) within `reach` px (Euclidean, from its rest centre); -1 for none. */
export function nearest(g: Grid, x: number, y: number, reach: number): number {
  let best = -1, bestD = reach * reach;
  eachIn(g, x - reach, y - reach, x + reach, y + reach, (i) => {
    const dx = g.x[i]! - x, dy = g.y[i]! - y, d = dx * dx + dy * dy;
    if (d < bestD || (d === bestD && i < best)) { bestD = d; best = i; }
  });
  return best;
}
