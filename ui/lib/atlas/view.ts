// The sheet's view: where a sheet unit lands in the sheet's px, and back. Pure: no clock, no drawing.
//
// The sheet is drawn in its own box (atlas.contract, the neatline's): a collar COLLAR px wide all round
// carries the index grid's letters and numbers, and inside it the map. The view is a centre in sheet units
// and a zoom; at zoom 1 the whole survey fits the map with one scale for both axes (distances keep their
// meaning), padded a little. Sheet y runs down the sheet as the squares are numbered (row 1 at the top):
// the projection's axes mean nothing, so nothing is flipped.
//
// app.contract does the same arithmetic in its Atlas fence (the derives `ak0`, `acx`, `acy` and the action
// `atlasSet`), since an action cannot call the data module: change one, change both (tests/atlas-view.test.ts).

/** The collar between the sheet's outer rule and its neatline (px), the hairline included. */
export const COLLAR = 18;
/** The survey's padding inside the map at zoom 1, as a share of its half extent. */
export const PAD = 0.02;
export const ZOOM_MIN = 1, ZOOM_MAX = 64;

/** Where the survey lies: its home centre and its half extents (padded), sheet units. */
export interface Extent { cx: number; cy: number; hx: number; hy: number }

/** A view: its centre (sheet units), px a sheet unit, the box's size (px). */
export interface View { cx: number; cy: number; k: number; w: number; h: number }

/**
 * The survey's extent from its points: the box round them, padded by `pad` sheet units (the relief's reach, so
 * no first contour is cut by the neatline at the whole sheet) and a little more, never thinner than a tenth.
 */
export function extentOf(x: Float32Array, y: Float32Array, n: number, pad = 0): Extent {
  if (n === 0) return { cx: 500, cy: 500, hx: 500, hy: 500 };
  let x0 = Infinity, x1 = -Infinity, y0 = Infinity, y1 = -Infinity;
  for (let i = 0; i < n; i++) {
    const a = x[i]!, b = y[i]!;
    if (a < x0) x0 = a; if (a > x1) x1 = a;
    if (b < y0) y0 = b; if (b > y1) y1 = b;
  }
  const hx = Math.max(50, ((x1 - x0) / 2 + pad) * (1 + PAD)), hy = Math.max(50, ((y1 - y0) / 2 + pad) * (1 + PAD));
  return { cx: (x0 + x1) / 2, cy: (y0 + y1) / 2, hx, hy };
}

/** px a sheet unit at zoom 1: the extent fitted into the map with one scale. */
export const fitScale = (e: Extent, w: number, h: number): number => Math.max(1e-6, Math.min((w - 2 * COLLAR) / (2 * e.hx), (h - 2 * COLLAR) / (2 * e.hy)));

/** A centre held so the map never shows past the survey's edge (or, where it shows all of it, at its middle). */
export function clampCentre(e: Extent, w: number, h: number, z: number, x: number, y: number): [number, number] {
  const k = fitScale(e, w, h) * z;
  const hw = (w - 2 * COLLAR) / (2 * k), hh = (h - 2 * COLLAR) / (2 * k);
  const cx = x < 0 || hw >= e.hx ? e.cx : Math.min(Math.max(x, e.cx - e.hx + hw), e.cx + e.hx - hw);
  const cy = y < 0 || hh >= e.hy ? e.cy : Math.min(Math.max(y, e.cy - e.hy + hh), e.cy + e.hy - hh);
  return [cx, cy];
}

export const clampZoom = (z: number): number => Math.min(ZOOM_MAX, Math.max(ZOOM_MIN, z));

/** The view the App's state names (`ax`, `ay` -1 for home), clamped (the zoom at most `zMax`). */
export function viewOf(e: Extent, w: number, h: number, x: number, y: number, z: number, zMax = ZOOM_MAX): View {
  const zz = Math.min(zMax, clampZoom(z));
  const [cx, cy] = clampCentre(e, w, h, zz, x, y);
  return { cx, cy, k: fitScale(e, w, h) * zz, w, h };
}

export const toPxX = (v: View, x: number): number => (x - v.cx) * v.k + v.w / 2;
export const toPxY = (v: View, y: number): number => (y - v.cy) * v.k + v.h / 2;
export const toSheetX = (v: View, px: number): number => (px - v.w / 2) / v.k + v.cx;
export const toSheetY = (v: View, py: number): number => (py - v.h / 2) / v.k + v.cy;

/** The zoom that keeps the sheet point under (px, py) under it: the new centre, unclamped. */
export function zoomAbout(v: View, px: number, py: number, k2: number): [number, number] {
  const sx = toSheetX(v, px), sy = toSheetY(v, py);
  return [sx - (px - v.w / 2) / k2, sy - (py - v.h / 2) / k2];
}

/** The map's own rectangle inside the collar, px. */
export const mapRect = (w: number, h: number) => ({ x0: COLLAR, y0: COLLAR, x1: w - COLLAR, y1: h - COLLAR });
export const onMap = (w: number, h: number, px: number, py: number): boolean => px >= COLLAR && py >= COLLAR && px <= w - COLLAR && py <= h - COLLAR;

/** The view that frames a box of the sheet (a place), zoomed at least `min` and at most `max`. */
export function frameBox(e: Extent, w: number, h: number, x0: number, y0: number, x1: number, y1: number, min = 2, max = 16): { x: number; y: number; z: number } {
  const k0 = fitScale(e, w, h);
  const bw = Math.max(20, x1 - x0) * 1.5, bh = Math.max(20, y1 - y0) * 1.5;
  const z = Math.min(max, Math.max(min, Math.min((w - 2 * COLLAR) / (bw * k0), (h - 2 * COLLAR) / (bh * k0))));
  return { x: (x0 + x1) / 2, y: (y0 + y1) / 2, z };
}

// ---- A glide ---------------------------------------------------------------------------------------
// A jump (a key, a name, the gazetteer) is one short eased glide. The names are DOM and glide on a CSS
// transition of their translate, which moves each in a straight line at the curve's pace; so the sheet's
// view glides as the one similarity that moves every point in a straight line too: the scale goes from k
// to k2 on the curve, and the centre so that the transform's fixed point stays put. Then every grain and
// every name are on the same straight paths at the same pace.

export const GLIDE_MS = 160;
/** The glide's curve, the app's own ease (`cubic-bezier(0.23, 1, 0.32, 1)`): its progress at time share u. */
export function ease(u: number): number {
  if (u <= 0) return 0;
  if (u >= 1) return 1;
  const x1 = 0.23, y1 = 1, x2 = 0.32, y2 = 1;
  const bx = (t: number) => 3 * x1 * t * (1 - t) ** 2 + 3 * x2 * t * t * (1 - t) + t ** 3;
  const by = (t: number) => 3 * y1 * t * (1 - t) ** 2 + 3 * y2 * t * t * (1 - t) + t ** 3;
  // Bisection on x(t) = u: monotone, 24 steps is far below a pixel.
  let lo = 0, hi = 1;
  for (let k = 0; k < 24; k++) { const m = (lo + hi) / 2; if (bx(m) < u) lo = m; else hi = m; }
  return by((lo + hi) / 2);
}

/** The view a share `p` (0 to 1, already eased) of the way from a to b, every point on a straight line. */
export function between(a: View, b: View, p: number): View {
  const k = a.k + (b.k - a.k) * p;
  if (Math.abs(b.k - a.k) < 1e-9) return { cx: a.cx + (b.cx - a.cx) * p, cy: a.cy + (b.cy - a.cy) * p, k, w: b.w, h: b.h };
  // The fixed point f: (f - a.c) a.k = (f - b.c) b.k.
  const fx = (b.cx * b.k - a.cx * a.k) / (b.k - a.k), fy = (b.cy * b.k - a.cy * a.k) / (b.k - a.k);
  return { cx: fx - ((fx - a.cx) * a.k) / k, cy: fy - ((fy - a.cy) * a.k) / k, k, w: b.w, h: b.h };
}
