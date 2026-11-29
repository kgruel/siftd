// Mineral strata: the one grammar of the dense pan's horizon, a bay's sediment
// and the plate's drift. Smooth stacked areas by lab (the commonest lowest),
// each in its ore with a gentle gradient (lighter at its top), a few hundred
// flecks of grain clipped inside (texture never carries data) and a crisp crest.
//
// Each layer is filled from the base to its own cumulative top, the highest
// first, so a lower layer covers the one above it exactly: no seams. The colours
// are the ore laid over the ground at the layer's alpha, mixed here to opaque, so
// overlap cannot darken. A body is a few paths whatever its count: drawing the
// horizon of 20,000 conversations costs about what forty beads do.
import type { Ctx2D } from '../../app.contract.d.ts';
import { DARK_P3, ORES, type Paint } from './palette';
import type { Sky, Strata } from './store';

type C = Ctx2D;

/**
 * Gaussian smoothing with `sigma` in samples, normalised at the edges: each output
 * divides by the kernel's weight that falls on the domain, so a steady rate stays
 * steady right to the domain's ends (nothing past them counts as zero). `cover`
 * (0..1 per sample) says how much of each sample lies in the domain: a sample
 * outside it (0) answers 0, and a partly covered one weighs as much as it covers.
 */
export function smooth(src: ArrayLike<number>, sigma: number, cover?: ArrayLike<number>): Float32Array {
  const n = src.length, out = new Float32Array(n);
  const cov = (q: number) => (cover ? cover[q]! : 1);
  if (sigma < 0.3) { for (let k = 0; k < n; k++) out[k] = cov(k) > 0 ? src[k]! / cov(k) : 0; return out; }
  const R = Math.ceil(3 * sigma), w = new Float32Array(2 * R + 1);
  for (let j = -R; j <= R; j++) w[j + R] = Math.exp(-(j * j) / (2 * sigma * sigma));
  for (let k = 0; k < n; k++) {
    if (cov(k) <= 0) { out[k] = 0; continue; }
    let v = 0, mass = 0;
    const lo = Math.max(0, k - R), hi = Math.min(n - 1, k + R);
    for (let q = lo; q <= hi; q++) { const wq = w[q - k + R]!; v += src[q]! * wq; mass += cov(q) * wq; }
    out[k] = mass > 0 ? v / mass : 0;
  }
  return out;
}

/** A layer's cumulative extent at a position along the axis: linear between samples, tapering to 0 one sample outside. */
export function extentAt(s: Strata, l: number, pos: number): number {
  if (s.n === 0 || l < 0) return 0;
  const u = (pos - s.s0) / s.ds, k = Math.floor(u), f = u - k, row = Math.min(l, s.layers - 1) * s.n;
  const a = k >= 0 && k < s.n ? s.tops[row + k]! : 0, b = k + 1 >= 0 && k + 1 < s.n ? s.tops[row + k + 1]! : 0;
  return a * (1 - f) + b * f;
}
export const crestAt = (s: Strata, pos: number) => extentAt(s, s.layers - 1, pos);

/** The surface y at x on a sky (the floor where it has none). */
export function skyAt(sky: Sky, x: number, floor: number): number {
  const k = Math.round(x - sky.x0);
  return k >= 0 && k < sky.top.length ? sky.top[k]! : floor;
}

/** A sky from a floor body: its crest's y at each px. */
export function skyOf(s: Strata, x0: number, x1: number): Sky {
  const top = new Float32Array(Math.max(1, Math.ceil(x1 - x0) + 1));
  for (let k = 0; k < top.length; k++) top[k] = s.base - crestAt(s, x0 + k);
  return { x0, top };
}

const lerp = (a: number, b: number, p: number) => a + (b - a) * p;

/**
 * A body between two answers' bodies, at progress p (0 the first, 1 the second).
 * Interpolated along each body's own extent, so a bay that slides as its unit
 * moves carries its mound with it. A missing end is the same body flat on its base.
 */
export function lerpStrata(a: Strata | null, b: Strata | null, p: number, into?: Strata): Strata | null {
  const to = b ?? a;
  if (!to) return null;
  const from = a ?? b!;
  const n = to.n, L = Math.max(from.layers, to.layers);
  const span = (s: Strata) => s.ds * Math.max(1, s.n - 1);
  const s0 = lerp(from.s0, to.s0, p), ds = lerp(span(from), span(to), p) / Math.max(1, n - 1);
  // A morph redraws every frame: it may write into last frame's body instead of a new one.
  const tops = into && into.tops.length === L * n ? into.tops : new Float32Array(L * n);
  for (let l = 0; l < L; l++) {
    for (let k = 0; k < n; k++) {
      const u = n === 1 ? 0 : k / (n - 1);
      const va = a ? sampleAt(a, l, u) : 0, vb = b ? (l < b.layers ? b.tops[l * n + k]! : b.tops[(b.layers - 1) * n + k]!) : 0;
      tops[l * n + k] = lerp(va, vb, p);
    }
  }
  const body: Strata = into ?? ({} as Strata);
  Object.assign(body, {
    key: to.key, side: to.side, base: lerp(from.base, to.base, p), s0, ds, n, layers: L,
    ore: to.layers >= from.layers ? to.ore : from.ore, tops, alpha: lerp(from.alpha, to.alpha, p), bay: to.bay, ground: to.ground,
  });
  return body;
}
function sampleAt(s: Strata, l: number, u: number): number {
  const x = u * (s.n - 1), k = Math.min(s.n - 2, Math.max(0, Math.floor(x))), f = x - k, row = Math.min(l, s.layers - 1) * s.n;
  if (s.n === 1) return s.tops[row]!;
  return s.tops[row + k]! * (1 - f) + s.tops[row + k + 1]! * f;
}

// ---- Colour ---------------------------------------------------------------------------------

const hex3 = (h: string): [number, number, number] => [parseInt(h.slice(1, 3), 16) / 255, parseInt(h.slice(3, 5), 16) / 255, parseInt(h.slice(5, 7), 16) / 255];
const p3Of = (s: string): [number, number, number] => s.replace(/^color\(display-p3 /, '').replace(/\).*$/, '').split(' ').map(Number) as [number, number, number];
const mixes = new Map<string, string>();
/** An ore laid over the ground at alpha a, as one opaque colour (Display-P3 in the dark). */
function oreOver(P: Paint, ore: number, ground: string, a: number, lift = 0): string {
  const key = `${P.dark}|${ore}|${ground}|${a.toFixed(3)}|${lift.toFixed(3)}`;
  let v = mixes.get(key);
  if (v) return v;
  const g = hex3(ground);
  const o = P.dark ? p3Of(DARK_P3[ore]!) : hex3(P.t[ORES[ore]!]);
  // `lift` brightens toward white (the dark's fluorescent top) or the page (light's paler top).
  const toward = P.dark ? [1, 1, 1] : hex3(P.t.page);
  const m = [0, 1, 2].map((c) => lerp(lerp(g[c]!, o[c]!, a), toward[c]!, lift));
  v = P.dark
    ? `color(display-p3 ${m.map((x) => x.toFixed(4)).join(' ')})`
    : `rgb(${m.map((x) => Math.round(x * 255)).join(', ')})`;
  mixes.set(key, v);
  return v;
}

// ---- Drawing --------------------------------------------------------------------------------

/** One point of a layer's edge: side 0 up from a floor, side 1 leftwards from a wire. */
const px = (s: Strata, pos: number, ext: number) => (s.side === 0 ? pos : s.base - ext);
const py = (s: Strata, pos: number, ext: number) => (s.side === 0 ? s.base - ext : pos);

/** Trace a layer's edge from the base at its first sample to the base past its last, as a smooth curve through the midpoints. */
function trace(c: C, s: Strata, l: number, fromBase: boolean) {
  const row = l * s.n, n = s.n;
  const pos = (k: number) => s.s0 + k * s.ds;
  const e = (k: number) => s.tops[row + k]!;
  if (fromBase) { c.moveTo(px(s, pos(0) - s.ds, 0), py(s, pos(0) - s.ds, 0)); c.lineTo(px(s, pos(0), e(0)), py(s, pos(0), e(0))); }
  else c.moveTo(px(s, pos(0), e(0)), py(s, pos(0), e(0)));
  for (let k = 1; k < n - 1; k++) {
    const mx = (pos(k) + pos(k + 1)) / 2, me = (e(k) + e(k + 1)) / 2;
    c.quadraticCurveTo(px(s, pos(k), e(k)), py(s, pos(k), e(k)), px(s, mx, me), py(s, mx, me));
  }
  if (n > 1) c.lineTo(px(s, pos(n - 1), e(n - 1)), py(s, pos(n - 1), e(n - 1)));
  if (fromBase) c.lineTo(px(s, pos(n - 1) + s.ds, 0), py(s, pos(n - 1) + s.ds, 0));
}

const fract = (v: number) => v - Math.floor(v);
const hashOf = (k: string) => { let h = 7; for (let q = 0; q < k.length; q++) h = (h * 31 + k.charCodeAt(q)) | 0; return (h >>> 0) / 4294967296; };

/** What one body drew, for the probe and the tests. */
export const drewStrata = { bodies: 0, flecks: 0 };

/**
 * Draw a body of strata: its layers (highest first, each from the base, so a
 * lower layer covers the one above it exactly), its grain, its crest.
 */
export function drawStrata(c: C, P: Paint, s: Strata, scale: number, texture = true): void {
  if (s.n < 2 || s.layers < 1) return;
  const L = s.layers, n = s.n;
  let crestMax = 0;
  for (let k = 0; k < n; k++) crestMax = Math.max(crestMax, s.tops[(L - 1) * n + k]!);
  if (crestMax < 0.25) return;
  drewStrata.bodies++;
  const ground = s.ground === 1 ? P.t.sunk : P.t.page;
  const a = (P.dark ? 0.8 : 0.86) * s.alpha;
  c.save();
  c.globalAlpha = 1;
  c.globalCompositeOperation = 'source-over';
  for (let l = L - 1; l >= 0; l--) {
    let top = 0;
    for (let k = 0; k < n; k++) top = Math.max(top, s.tops[l * n + k]!);
    if (top < 0.25) continue;
    const o = s.ore[l]!;
    const deep = oreOver(P, o, ground, a), light = oreOver(P, o, ground, a * (P.dark ? 1 : 0.8), P.dark ? 0.1 : 0.16);
    const g = typeof c.createLinearGradient === 'function'
      ? (s.side === 0 ? c.createLinearGradient(0, s.base - top, 0, s.base) : c.createLinearGradient(s.base - top, 0, s.base, 0))
      : null;
    if (g && typeof (g as CanvasGradient).addColorStop === 'function') {
      // Lighter at the layer's own top: side 0's top is its smaller y, side 1's its smaller x.
      g.addColorStop(0, light);
      g.addColorStop(1, deep);
      c.fillStyle = g;
    } else c.fillStyle = deep;
    c.beginPath();
    trace(c, s, l, true);
    c.fill();
  }
  // Grain: a few hundred deterministic flecks, clipped inside. Texture never carries data.
  if (texture) {
    const along = s.ds * (n - 1), area = along * crestMax * 0.5;
    const count = Math.min(360, Math.floor(area / 55));
    if (count > 8) {
      c.save();
      c.beginPath();
      trace(c, s, L - 1, true);
      c.clip();
      const seed = hashOf(s.key);
      const dot = 1 / Math.max(1, scale) + (scale > 1 ? 0.5 : 0);
      for (let pass = 0; pass < 2; pass++) {
        c.fillStyle = pass === 0 ? (P.dark ? 'rgba(255, 244, 226, 0.13)' : 'rgba(255, 252, 244, 0.30)') : (P.dark ? 'rgba(0, 0, 0, 0.28)' : 'rgba(40, 28, 16, 0.12)');
        for (let q = pass; q < count; q += 2) {
          const u = fract(Math.sin((q + 1) * 12.9898 + seed * 78.233) * 43758.5453);
          const v = fract(Math.sin((q + 1) * 39.3468 + seed * 11.135) * 24634.6345);
          const pos = s.s0 + u * along;
          const ext = v * crestAt(s, pos);
          c.fillRect(Math.round(px(s, pos, ext) * scale) / scale, Math.round(py(s, pos, ext) * scale) / scale, dot, dot);
        }
        drewStrata.flecks += Math.ceil(count / 2);
      }
      c.restore();
    }
  }
  // The crest: a crisp line, dark ink on paper; luminous on obsidian, with one added-light pass.
  c.beginPath();
  trace(c, s, L - 1, false);
  c.lineJoin = 'round';
  if (P.dark) {
    c.strokeStyle = `rgba(233, 228, 216, ${(0.62 * s.alpha).toFixed(3)})`;
    c.lineWidth = 1;
    c.stroke();
    c.globalCompositeOperation = 'lighter';
    c.globalAlpha = 0.3 * s.alpha;
    c.shadowColor = 'rgba(214, 226, 255, 0.95)';
    c.shadowBlur = 7;
    c.strokeStyle = 'rgba(214, 226, 255, 0.85)';
    c.lineWidth = 1.25;
    c.stroke();
  } else {
    c.strokeStyle = `rgba(28, 26, 22, ${(0.62 * s.alpha).toFixed(3)})`;
    c.lineWidth = 1;
    c.stroke();
  }
  c.restore();
}
