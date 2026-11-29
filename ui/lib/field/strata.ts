// Mineral strata: the one grammar of the dense pan's horizon, a bay's sediment
// and the plate's drift. Smooth stacked areas by lab (the commonest lowest),
// each from its lab's one ramp (palette.ts: tint where it stands highest and at
// its top contact, its ore, its shade at the floor), fine flecks laid along the
// bedding (texture never carries data) and a crest coloured by the band under it.
// What a bay holds is a flat body with its lab in the line (palette.ts, PAPER).
//
// Each layer is filled from the base to its own cumulative top, the highest
// first, so a lower layer covers the one above it exactly: no seams. The colours
// are the ramp laid over the ground at the layer's alpha, mixed here to opaque, so
// overlap cannot darken. A body is a few paths whatever its count: drawing the
// horizon of 20,000 conversations costs about what forty beads do.
import type { Ctx2D } from '../../app.contract.d.ts';
import { BAND_BASE_AT, PAPER_ALPHA, channelsOf, p3OfHex, rampsOf, withAlpha, type Paint, type Ramp } from './palette';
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

const mixes = new Map<string, string>();
/**
 * A ramp colour (an sRGB hex, or a `color(display-p3 …)` on a P3 canvas) laid over the ground (an
 * sRGB hex) at alpha a, as one opaque colour in the colour's own space, so overlap cannot darken.
 */
function over(colour: string, ground: string, a: number): string {
  const key = `${colour}|${ground}|${a.toFixed(3)}`;
  let v = mixes.get(key);
  if (v) return v;
  const p3 = !colour.startsWith('#'), g = p3 ? p3OfHex(ground) : channelsOf(ground), o = channelsOf(colour);
  const m = [0, 1, 2].map((c) => lerp(g[c]!, o[c]!, a));
  v = p3 ? `color(display-p3 ${m.map((x) => x.toFixed(4)).join(' ')})` : `rgb(${m.map((x) => Math.round(x * 255)).join(', ')})`;
  mixes.set(key, v);
  return v;
}
const rgbaHex = (colour: string, a: number) => withAlpha(colour, Math.round(a * 1000) / 1000);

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

/** A band thinner than this (px) holds no contour of its own. */
export const CONTOUR_MIN = 5;
/**
 * A bay's bedding line along each contact (by Day) and its contour, read as a section's lines: the slate
 * ink by Day, blueprint chalk by Night. Their alphas and widths are set so each reads at 1x (the bedding
 * about 9% against its band, the contour about half that), sediment, never stripes. By Night a contact is
 * its band's ore instead (HELD_LINE).
 */
export const BEDDING = { light: 0.3, width: 1.1, lightInk: '19, 31, 46', darkInk: '234, 240, 246' } as const;
export const CONTOUR = { light: 0.12, dark: 0.16, width: 0.95 } as const;
/** By Night a bay's lab is in its lines: each band's crest and its top contact, this wide, in its ore at these alphas. */
export const HELD_LINE = { width: 1, crest: 0.9, contact: 0.7 } as const;
/** By Night the horizon's crest is drawn again as a chalk line this far above it (px), at this alpha. */
export const CHALK_CREST = { lift: 1.5, alpha: 0.5, width: 0.75 } as const;

/** A band's contour: midway between its own top and the band under it (the floor for the lowest), where it is CONTOUR_MIN thick. Whether any was traced. */
function traceMid(c: C, s: Strata, l: number): boolean {
  const n = s.n, row = l * n, under = l > 0 ? (l - 1) * n : -1;
  let open = false, any = false;
  for (let k = 0; k < n; k++) {
    const top = s.tops[row + k]!, low = under >= 0 ? s.tops[under + k]! : 0;
    if (top - low < CONTOUR_MIN) { open = false; continue; }
    const e = (top + low) / 2, pos = s.s0 + k * s.ds;
    if (!open) { c.moveTo(px(s, pos, e), py(s, pos, e)); open = true; } else { c.lineTo(px(s, pos, e), py(s, pos, e)); any = true; }
  }
  return any;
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
  const a = s.alpha, bay = s.bay >= 0;
  // One ramp a lab (palette.ts, rampsOf): a band of the pan's horizon is its ore, a little lighter at
  // its top contact and deeper at its base, the same ore its beads and jewels are drawn in. A bay's
  // catch is held, and held is a flat body with its lab in the line (palette.ts, PAPER): one flat fill
  // a band, its lab's ore by Day, by Night the paper (one tone for every lab), its crest and each
  // contact drawn 1 px in its ore.
  const ramps = rampsOf(P), paper = bay && P.dark;
  const flat = (ramp: Ramp) => (paper ? over(P.t.ink, ground, PAPER_ALPHA * a) : over(ramp.base, ground, a));
  c.save();
  c.globalAlpha = 1;
  c.globalCompositeOperation = 'source-over';
  // By Day the pan's horizon is kept and stands a px proud of the floor: the one sun lays its hard
  // under-edge down-right (on the floor beside each slope that faces away from it). Held dust casts nothing.
  if (!bay && P.cast !== '' && s.side === 0 && texture) {
    c.save();
    c.translate(1, 1);
    c.beginPath();
    trace(c, s, L - 1, true);
    c.fillStyle = P.cast;
    c.fill();
    c.restore();
  }
  for (let l = L - 1; l >= 0; l--) {
    let top = 0;
    for (let k = 0; k < n; k++) top = Math.max(top, s.tops[l * n + k]!);
    if (top < 0.25) continue;
    const ramp = ramps[s.ore[l]!] ?? ramps[3]!;
    // The horizon's fill: its tint where it stands highest, its base a little lower, its shade at the
    // floor; light falls on the crests and the bed sinks into shadow. A bay's band is one flat fill.
    const g = !bay && typeof c.createLinearGradient === 'function'
      ? (s.side === 0 ? c.createLinearGradient(0, s.base - top, 0, s.base) : c.createLinearGradient(s.base - top, 0, s.base, 0))
      : null;
    if (g && typeof (g as CanvasGradient).addColorStop === 'function') {
      // Side 0's top is its smaller y, side 1's its smaller x.
      g.addColorStop(0, over(ramp.tint, ground, a));
      g.addColorStop(P.dark ? BAND_BASE_AT.dark : BAND_BASE_AT.light, over(ramp.base, ground, a));
      g.addColorStop(1, over(ramp.shade, ground, a));
      c.fillStyle = g;
    } else c.fillStyle = flat(ramp);
    c.beginPath();
    trace(c, s, l, true);
    c.fill();
    // Not while a morph redraws it each frame: the horizon's band lighter at its own top contact (its
    // tint along its top edge, inside it only: the band under it covers the rest when it is drawn
    // next); a bay's contact a section line, the slate ink by Day, by Night the band's ore, 1 px.
    if (texture && l < L - 1) {
      if (!bay || paper) {
        c.save();
        c.clip();
        c.beginPath();
        trace(c, s, l, false);
        // Twice as wide as it shows: the clip keeps the half inside the band.
        c.strokeStyle = paper ? rgbaHex(ramp.base, HELD_LINE.contact * a) : rgbaHex(ramp.tint, (P.dark ? 0.5 : 0.45) * a);
        c.lineWidth = paper ? 2 * HELD_LINE.width : 2.5;
        c.stroke();
        c.restore();
      } else {
        // The bedding: a faint darker line along the contact with the band above.
        c.beginPath();
        trace(c, s, l, false);
        c.strokeStyle = `rgba(${BEDDING.lightInk}, ${Math.round(BEDDING.light * a * 1000) / 1000})`;
        c.lineWidth = BEDDING.width;
        c.stroke();
      }
    }
    if (bay && texture) {
      // Sediment, not stripes (R9): one faint contour inside the band, midway through it and so
      // following the crest, where the band is thick enough to hold one.
      c.beginPath();
      if (traceMid(c, s, l)) {
        c.strokeStyle = `rgba(${P.dark ? BEDDING.darkInk : BEDDING.lightInk}, ${Math.round((P.dark ? CONTOUR.dark : CONTOUR.light) * a * 1000) / 1000})`;
        c.lineWidth = CONTOUR.width;
        c.stroke();
      }
    }
  }
  // Grain: fine, sparse flecks laid along the bedding (twice as long as tall), clipped inside, at a
  // few per cent of contrast: a material, never salt and pepper. Texture never carries data. A
  // body on the print (a bay by Night, the paper) is flat: it has none.
  if (texture && !(bay && P.dark)) {
    const along = s.ds * (n - 1), area = along * crestMax * 0.5;
    const count = Math.min(220, Math.floor(area / 120));
    if (count > 8) {
      c.save();
      c.beginPath();
      trace(c, s, L - 1, true);
      c.clip();
      const seed = hashOf(s.key);
      // One device px thick, two long.
      const dot = 1 / Math.max(1, scale), w = s.side === 0 ? 2 * dot : dot, h = s.side === 0 ? dot : 2 * dot;
      for (let pass = 0; pass < 2; pass++) {
        // Lit flecks in plaster white or blueprint chalk; dark ones in the slate ink or the bath's plate edge.
        c.fillStyle = pass === 0 ? (P.dark ? 'rgba(234, 240, 246, 0.07)' : 'rgba(255, 255, 255, 0.18)') : (P.dark ? 'rgba(4, 8, 16, 0.16)' : 'rgba(19, 31, 46, 0.08)');
        for (let q = pass; q < count; q += 2) {
          const u = fract(Math.sin((q + 1) * 12.9898 + seed * 78.233) * 43758.5453);
          const v = fract(Math.sin((q + 1) * 39.3468 + seed * 11.135) * 24634.6345);
          const pos = s.s0 + u * along;
          const ext = v * crestAt(s, pos);
          c.fillRect(Math.round(px(s, pos, ext) * scale) / scale, Math.round(py(s, pos, ext) * scale) / scale, w, h);
        }
        drewStrata.flecks += Math.ceil(count / 2);
      }
      c.restore();
    }
  }
  // The crest, coloured by the band under it: a lit rim of its tint with a soft added glow above
  // it on obsidian; on paper a fine line of its shade with a paler lip just inside (a sheen); a bay's
  // by Day its shade without the lip (matte), by Night 1 px of its ore on the paper's edge. The
  // crest is the one curve the top layer traces, stroked once a lab, clipped to the runs where
  // that lab's band is the top one; on an empty floor it is not drawn (the ruler is the floor).
  c.lineJoin = 'round';
  const runs = crestRuns(s), far = 10000;
  for (let l = 0; l < L; l++) {
    const mine = runs[l];
    if (!mine || mine.length === 0) continue;
    const ramp = ramps[s.ore[l]!] ?? ramps[3]!;
    c.save();
    c.beginPath();
    for (let q = 0; q < mine.length; q += 2) {
      const p0 = mine[q]!, p1 = mine[q + 1]!;
      if (s.side === 0) { c.moveTo(p0, -far); c.lineTo(p1, -far); c.lineTo(p1, far); c.lineTo(p0, far); }
      else { c.moveTo(-far, p0); c.lineTo(far, p0); c.lineTo(far, p1); c.lineTo(-far, p1); }
    }
    c.clip();
    c.beginPath();
    trace(c, s, L - 1, false);
    if (paper) {
      // Held: the paper's edge, its lab in the line, 1 px in its ore, no light added.
      c.strokeStyle = rgbaHex(ramp.base, HELD_LINE.crest * a);
      c.lineWidth = HELD_LINE.width;
      c.stroke();
    } else if (P.dark) {
      // Only what is kept emits: the pan's crest is lit.
      c.globalCompositeOperation = 'lighter';
      c.strokeStyle = rgbaHex(ramp.base, 0.06 * a);
      c.lineWidth = 4.5;
      c.stroke();
      c.strokeStyle = rgbaHex(ramp.base, 0.12 * a);
      c.lineWidth = 2.25;
      c.stroke();
      c.globalCompositeOperation = 'source-over';
      c.strokeStyle = rgbaHex(ramp.tint, 0.95 * a);
      c.lineWidth = 1;
      c.stroke();
    } else {
      c.strokeStyle = rgbaHex(ramp.shade, 0.9 * a);
      c.lineWidth = 1;
      c.stroke();
      // The sheen: a paler lip a px inside the line. Held dust is matte: none.
      if (!bay) {
        c.translate(s.side === 0 ? 0 : 1, s.side === 0 ? 1 : 0);
        c.strokeStyle = rgbaHex(ramp.tint, 0.55 * a);
        c.lineWidth = 0.75;
        c.stroke();
      }
    }
    c.restore();
  }
  // By Night the horizon is drawn as the print draws it: a chalk line along its crest, just above it.
  if (P.dark && !bay && s.side === 0 && texture) {
    c.save();
    c.translate(0, -CHALK_CREST.lift);
    c.beginPath();
    trace(c, s, L - 1, false);
    c.strokeStyle = `rgba(${BEDDING.darkInk}, ${Math.round(CHALK_CREST.alpha * a * 1000) / 1000})`;
    c.lineWidth = CHALK_CREST.width;
    c.stroke();
    c.restore();
  }
  c.restore();
}

/** A band owns the crest above it where it is at least this thick: a sub-pixel film does not colour it. */
export const CREST_OWN = 1;
/**
 * The crest's runs by the band under it: for each layer, [start, end, start, end, …] along the
 * body's axis where that layer is the topmost at least CREST_OWN thick (a sample's run reaches
 * halfway to its neighbours, where the crest's curve changes segment). Where the whole body is
 * under 0.3 px, no layer owns the crest.
 */
export function crestRuns(s: Strata): number[][] {
  const n = s.n, L = s.layers, out: number[][] = Array.from({ length: L }, () => []);
  let cur = -2, from = 0;
  const pos = (k: number) => s.s0 + k * s.ds;
  for (let k = 0; k <= n; k++) {
    let who = -1;
    if (k < n && s.tops[(L - 1) * n + k]! >= 0.3) {
      who = L - 1;
      while (who > 0 && s.tops[who * n + k]! - s.tops[(who - 1) * n + k]! < CREST_OWN) who--;
    }
    if (who !== cur) {
      const at = k === 0 ? pos(0) - s.ds : k === n ? pos(n - 1) + s.ds : pos(k) - s.ds / 2;
      if (cur >= 0) out[cur]!.push(from, at);
      cur = who; from = at;
    }
  }
  return out;
}
