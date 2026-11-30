// Drawing the field (canvas-arch.md, "The recommended architecture"):
//
//   fieldStill  every grain at rest, kept in its bitmap: redrawn whole once per
//               answer (or on mount, size, scheme), then only adds what lands.
//   fieldFly    what moves, over it: the screens' wire, streaks, flying grains and
//               their threads and trails, and the overlays (the loupe, rings, the
//               brush, ghost arcs). Empty of grains at rest.
//   fieldStrip  the narrow window's 96 px strip: one layer, redrawn while it moves.
//
// Squares are `fillRect`; diamonds are unclosed quads in one path per style;
// never `rect()` or `closePath` in a long path (Chrome's closePath is linear in
// the path's length), never a per-grain shadow, gradient or sprite (the one
// exception is the capped glow: one radial fill a glowing stone). Grains
// are bucketed by shape, colour and alpha step (a counting sort per draw), so a
// frame sets at most a few dozen styles. Grains are drawn source-over in both
// schemes, so the ores stay distinct at 20,000 (multiply charred a dense heap to
// black and `lighter` burnt dark mode's peaks white); added light is kept for the
// capped glow (laid beneath its stone, never on it), dark mode's trails and the
// streaks, at modest alpha.
// A draw returns true while anything moves; at rest nothing runs.
import type { Ctx2D, Frame } from '../../app.contract.d.ts';
import { ALPHAS, CAST_ALPHA, COLOURS, darkFromInk, paint, type Paint } from './palette';
import { DIAMOND, ERRORED, FIELD, HELD, HOLLOW, JEWEL, MARK_NAMED, MARK_SPAN, MARK_YEAR, MERGED, WEAVE, targetsFor, type Strata, type Targets } from './store';
import { NODES, S, followed, landAll, retarget, step, wires, wiresAwake, type Wire } from './sim';
import { EDGE, LOUPE_OMEGA, LOUPE_R, LOUPE_W, LOUPE_ZONE, distort, inBand, magnification, pick, reveal, revealing, shownAt } from './lens';
import { readingOf, snapSpan, xOf } from './clock';
import { cardFor } from './card';
import { stampWidth } from '../type';
import { STAMP, STAMP_PX, STAMP_TRACK } from '../plates/ink';
import { eachIn } from './grid';
import { crestAt, drawStrata, lerpStrata } from './strata';
import { APEX_TICK, ARC_LEVELS, DASH, RING_LEVELS, drawGhostLabels, ghostStrokes, ghostSummary, ghostsOf } from './ghosts';
import { BAY_JEWEL_SCALE, BEADS } from '../table';

type C = Ctx2D;

/** What the draws did, for the probe. */
export const seen = { draws: 0, stillWhole: 0, stillAdds: 0, flyRenders: 0, flyIdle: 0, loupeRenders: 0, shed: 0, hot: -1, loupe: 0, error: '', ghosts: '', morphs: 0 };

// ---- Following the committed answer -------------------------------------------------

let followedSeq = -1;
/** A new answer, whichever canvas sees it first. */
function follow(seq: number, still: boolean, now: number): Targets | undefined {
  if (seq !== followedSeq) {
    const t = targetsFor(seq);
    // Over budget at the last flight, the toss is the last thing given up.
    if (t) { retarget(t, still, now, shed >= 4); startMorph(t, now, still || S.trigger === 'size'); }
    followedSeq = seq;
  }
  const f = followed();
  setBeads(!!f?.beads, f?.mode === 'plate');
  return f;
}

// ---- The strata's morph -------------------------------------------------------------------
// A new answer's horizon and mounds grow from the last answer's shapes as the
// grains land: 460 ms on the `out` curve, drawn on the fly layer meanwhile, then
// laid into the still bitmap once. Reduced motion and a resize jump.

export const MORPH_MS = 460;
const morph = { active: false, t0: 0, from: [] as Strata[], to: [] as Strata[], shown: [] as Strata[], dirty: false };

/** `out`: cubic-bezier(0.23, 1, 0.32, 1), solved for x. */
export function outCurve(x: number): number {
  if (x <= 0) return 0;
  if (x >= 1) return 1;
  const ax = 0.23, bx = 0.32, ay = 1, by = 1;
  const X = (u: number) => 3 * ax * u * (1 - u) ** 2 + 3 * bx * u * u * (1 - u) + u ** 3;
  const Y = (u: number) => 3 * ay * u * (1 - u) ** 2 + 3 * by * u * u * (1 - u) + u ** 3;
  let lo = 0, hi = 1;
  for (let k = 0; k < 24; k++) { const mid = (lo + hi) / 2; if (X(mid) < x) lo = mid; else hi = mid; }
  return Y((lo + hi) / 2);
}

const sameBodies = (a: readonly Strata[], b: readonly Strata[]) => a.length === b.length && a.every((s, k) => {
  const o = b[k]!;
  if (s.key !== o.key || s.n !== o.n || s.base !== o.base || s.s0 !== o.s0 || s.ds !== o.ds || s.alpha !== o.alpha || s.tops.length !== o.tops.length) return false;
  for (let q = 0; q < s.tops.length; q++) if (Math.abs(s.tops[q]! - o.tops[q]!) > 0.05) return false;
  return true;
});

function startMorph(t: Targets, now: number, snap: boolean) {
  // Interrupted, the new morph starts from where this one is (copied: the frame's bodies are reused).
  const from = morph.active ? bodiesAt(now).map((s) => ({ ...s, tops: s.tops.slice() })) : morph.shown;
  morphOut.clear();
  morph.to = t.strata;
  if (snap || sameBodies(from, t.strata)) {
    if (morph.active) morph.dirty = true;
    morph.active = false; morph.shown = t.strata;
    return;
  }
  seen.morphs++;
  morph.from = from; morph.t0 = now; morph.active = true;
}

/** Whether the morph still runs at `now`; the first canvas to see it end marks the still layer to take the shapes. */
function morphing(now: number): boolean {
  if (morph.active && now - morph.t0 >= MORPH_MS) { morph.active = false; morph.shown = morph.to; morph.dirty = true; }
  return morph.active;
}

/** The bodies at `now`, written into the same objects frame after frame (a morph allocates once). */
const morphOut = new Map<string, Strata>();
function bodiesAt(now: number): Strata[] {
  const p = outCurve((now - morph.t0) / MORPH_MS);
  const byKey = new Map(morph.from.map((s) => [s.key, s]));
  const keys = new Set(morph.to.map((s) => s.key));
  const out: Strata[] = [];
  const put = (a: Strata | null, b: Strata | null) => {
    const key = (b ?? a)!.key, s = lerpStrata(a, b, p, morphOut.get(key));
    if (s) { morphOut.set(key, s); out.push(s); }
  };
  for (const b of morph.to) put(byKey.get(b.key) ?? null, b);
  for (const a of morph.from) if (!keys.has(a.key)) put(a, null);
  return out;
}

// ---- Shedding by count: past SHED_AWAKE grains in flight the decoration is given up -----
// Measured at 20,000 in software raster: one stroked path a lab with a segment a flying grain
// (the streaks), the in-flight threads (700 strands, 10,000 segments) and one filled path a
// style of diamonds were 100 to 500 ms of raster in an arrangement's first frames. So above this
// many awake grains a flight draws no streaks, no threads or trails in flight, and its diamonds
// as squares (`fillRect`); every grain is still drawn. At a normal count (1,200 or fewer) nothing
// changes.
export const SHED_AWAKE = 2000;
/** Whether a flight of `awake` grains sheds its streaks, threads, trails and diamonds' paths. */
export const shedsByCount = (awake: number) => awake > SHED_AWAKE;

// ---- Shedding: two long frames in a row give up the decoration, in order -------------
// 1 the glow, 2 streaks, 3 trails, threads' lighting and tethers in flight, 4 the toss.
let shed = 0, strikes = 0, lastFrame = -1;
function budget(frame: Frame) {
  if (frame.cause === 'frame' && lastFrame >= 0) {
    const dt = frame.time - lastFrame;
    if (dt > 20) { if (++strikes >= 2) { shed = Math.min(4, shed + 1); strikes = 0; seen.shed = Math.max(seen.shed, shed); } }
    else strikes = 0;
  }
  lastFrame = frame.time;
}

function schemeOf(c: C): boolean {
  (c as any).fillStyle = 'currentColor';
  return darkFromInk(String((c as any).fillStyle));
}

/**
 * Whether the canvas's bitmap is Display-P3 (it declares `color-space="display-p3"` in
 * app.contract): its image data is made in the canvas's own space. Then dark mode's ores are drawn
 * past sRGB (palette.ts, RAMPS_P3_DARK).
 */
function p3Of(c: C): boolean {
  const make = (c as any).createImageData;
  if (typeof make !== 'function') return false;
  try { return (c as any).createImageData(1, 1)?.colorSpace === 'display-p3'; } catch { return false; }
}

// ---- Grains ---------------------------------------------------------------------------

// square, diamond, hollow square, hollow diamond; then at a normal count, in the field:
// bead, bead diamond, hollow bead, hollow bead diamond (anti-aliased, with room between).
const SHAPES = 8;
const TAU = Math.PI * 2;
/** Beads are drawn at normal counts (Targets.beads); the plate's are translucent discs with a full rim. */
let beadMode = false, plateMode = false;
export function setBeads(on: boolean, plate: boolean) { beadMode = on; plateMode = plate; }
/** A grain's colour in the buckets: its ore, or by Night (when held) the paper with its ore as rim, COLOURS further on. */
const TONES = COLOURS * 2;
const KEYS = SHAPES * TONES * ALPHAS;
let order = new Int32Array(0), keyOf = new Int16Array(0);
const counts = new Int32Array(KEYS + 1), fillAt = new Int32Array(KEYS);

function room(n: number) {
  if (order.length < n) { order = new Int32Array(n); keyOf = new Int16Array(n); }
}

/** A bead this big or bigger (radius, px) shows its failure as a notch in its rim; a smaller grain keeps the tick. */
export const NOTCH_MIN = 1.75, NOTCH_W = 1.1;
/**
 * The notch an errored bead carries: a short cut from just outside its rim inward, at its upper
 * right (45°), square to the rim, as deep as 0.35 r (at least 1.1 px). On a bead diamond it cuts
 * from the middle of its upper-right edge toward its centre. Returns the cut's two ends.
 */
export function notchAt(x: number, y: number, r: number, diamond: boolean): [number, number, number, number] {
  const depth = Math.max(1.1, r * 0.35), out = 0.6, u = Math.SQRT1_2;
  // The rim's point at the upper right: a circle's at r along the diagonal, a diamond's edge's middle at 0.6 r · √2.
  const rim = diamond ? r * 1.2 * u : r;
  return [x + (rim + out) * u, y - (rim + out) * u, x + (rim - depth) * u, y - (rim - depth) * u];
}
function notch(c: C, x: number, y: number, r: number, diamond: boolean) {
  const [x0, y0, x1, y1] = notchAt(x, y, r, diamond);
  c.moveTo(x0, y0); c.lineTo(x1, y1);
}

/** By Day a grain in flight is lifted off the plane: its shadow is 1 px more for every LIFT_PX it has still to travel, to LIFT_STEPS more. */
export const LIFT_PX = 36, LIFT_STEPS = 3;
/** The cast shadow's offset (px, down and right) for a grain `dist` px from where it will rest; at rest, 1. */
export const castOffset = (dist: number): number => 1 + Math.min(LIFT_STEPS, Math.floor(dist / LIFT_PX));
let castAt = new Uint8Array(0);

/**
 * By Day, the one sun: every kept bead (a bead diamond, a hollow unpriced bead) stands a px proud of the
 * floor and casts a hard shadow down-right in `shadow`, laid before any stone so it falls on the floor and
 * the strata, never on another stone. In flight it is lifted (`lift`): the shadow lengthens with the way it
 * still has to go and settles to 1 px as it lands. What a mesh holds is dust on the floor: it casts nothing.
 * Squares (the dense field) cast nothing either: above a normal count no grain is given work per grain.
 */
function castShadows(c: C, P: Paint, pick: Int32Array, count: number, fx: number, m: number, lift: boolean, squares: boolean) {
  if (P.cast === '' || squares) return;
  const { x, y, r, a, f } = S;
  if (castAt.length < count) castAt = new Uint8Array(count);
  // Which (offset, hollow) buckets hold any: only those are walked again.
  let used = 0;
  for (let k = 0; k < count; k++) {
    const i = pick[k]!, fl = f[i]!;
    castAt[k] = 0;
    if (fl & (HELD | MERGED) || a[i]! < 0.6 || !((beadMode && fl & FIELD) || fl & JEWEL)) continue;
    castAt[k] = lift && S.isAwake[i] ? castOffset(Math.hypot(x[i]! - S.tx[i]!, y[i]! - S.ty[i]!)) : 1;
    used |= 1 << (castAt[k]! * 2 + (fl & HOLLOW ? 1 : 0));
  }
  if (used === 0) return;
  for (let o = 1; o <= 1 + LIFT_STEPS; o++) {
    for (const hollow of [false, true]) {
      if (!(used & (1 << (o * 2 + (hollow ? 1 : 0))))) continue;
      c.beginPath();
      let n = 0;
      for (let k = 0; k < count; k++) {
        if (castAt[k] !== o) continue;
        const i = pick[k]!, fl = f[i]!;
        if (Boolean(fl & HOLLOW) !== hollow) continue;
        const gx = (m > 1 ? distort(x[i]!, fx, m) : x[i]!) + o, gy = y[i]! + o, s = r[i]!;
        if (fl & DIAMOND) { const d = s * 1.2; c.moveTo(gx, gy - d); c.lineTo(gx + d, gy); c.lineTo(gx, gy + d); c.lineTo(gx - d, gy); c.lineTo(gx, gy - d); }
        else { c.moveTo(gx + s, gy); c.arc(gx, gy, s, 0, TAU); }
        n++;
      }
      if (n === 0) continue;
      if (hollow) { c.strokeStyle = P.cast; c.lineWidth = 1; c.stroke(); } else { c.fillStyle = P.cast; c.fill(); }
    }
  }
}

/**
 * Draw the grains in `pick` (count of them), bucketed. `fx`/`m`: a loupe at fx
 * of magnification m (m 1: none). `snap`: pixel-snap squares (at rest). `cast`: lay the
 * kept beads' Day shadows first (not through the loupe's glass, which shows an image; not
 * when a swarm is drawn again over a shadow already laid). `lift`: a flight's shadows lengthen.
 */
function drawGrains(c: C, P: Paint, pick: Int32Array, count: number, scale: number, fx = 0, m = 1, snap = false, fade: Float32Array | null = null, squares = false, cast = false, lift = false): number {
  room(count);
  counts.fill(0);
  if (cast) castShadows(c, P, pick, count, fx, m, lift, squares);
  const { x, y, r, a, f } = S;
  for (let k = 0; k < count; k++) {
    const i = pick[k]!, fl = f[i]!;
    // A merged grain is part of its strata at rest: drawn only in flight, dissolving as it lands.
    if (fl & MERGED && !fade) { keyOf[k] = -1; continue; }
    // A crest jewel is a whole stone, its full ore like the bed it sits on (a draft's stays faint).
    const ink = fl & JEWEL && a[i]! > 0.6 ? 1 : a[i]!;
    const step = Math.round(ink * (fade ? fade[i]! : 1) * ALPHAS) - 1;
    if (step < 0) { keyOf[k] = -1; continue; }
    // A big flight's diamonds fly as squares (`squares`): one fillRect each, not a path of thousands of quads.
    const shape = ((beadMode && fl & FIELD) || fl & JEWEL ? 4 : 0) + (fl & HOLLOW ? 2 : 0) + (fl & DIAMOND && !squares ? 1 : 0);
    // By Night a held grain is the paper, its lab in its rim (palette.ts, PAPER): its own tone in the buckets.
    const tone = S.c[i]! + (P.dark && fl & HELD ? COLOURS : 0);
    const key = (shape * TONES + tone) * ALPHAS + Math.min(ALPHAS - 1, step);
    keyOf[k] = key; counts[key + 1]!++;
  }
  for (let q = 0; q < KEYS; q++) { fillAt[q] = counts[q]!; counts[q + 1]! += counts[q]!; }
  let drawn = 0;
  for (let k = 0; k < count; k++) { const key = keyOf[k]!; if (key >= 0) { order[fillAt[key]!++] = pick[k]!; drawn++; } }
  const px = (v: number) => (snap ? Math.round(v * scale) / scale : v);
  for (let key = 0; key < KEYS; key++) {
    const from = counts[key]!, to = counts[key + 1]!;
    if (from === to) continue;
    const shape = Math.floor(key / (TONES * ALPHAS)), toned = key % (TONES * ALPHAS);
    const tone = Math.floor(toned / ALPHAS), style = (tone % COLOURS) * ALPHAS + (toned % ALPHAS);
    const Q = tone >= COLOURS ? P.held : P;
    if (shape === 0) {
      c.fillStyle = Q.fills[style]!;
      for (let k = from; k < to; k++) {
        const i = order[k]!, s = r[i]!, gx = m > 1 ? distort(x[i]!, fx, m) : x[i]!;
        c.fillRect(px(gx - s), px(y[i]! - s), 2 * s, 2 * s);
      }
    } else if (shape === 1) {
      // Diamonds: unclosed quads, one path a style; fill closes each.
      c.fillStyle = Q.fills[style]!;
      c.beginPath();
      for (let k = from; k < to; k++) {
        const i = order[k]!, s = r[i]! * 1.25, gx = m > 1 ? distort(x[i]!, fx, m) : x[i]!, gy = y[i]!;
        c.moveTo(gx, gy - s); c.lineTo(gx + s, gy); c.lineTo(gx, gy + s); c.lineTo(gx - s, gy);
      }
      c.fill();
    } else if (shape === 2) {
      // Unpriced: hollow.
      c.strokeStyle = Q.fills[style]!;
      c.lineWidth = 1;
      for (let k = from; k < to; k++) {
        const i = order[k]!, s = Math.max(1, r[i]!), gx = m > 1 ? distort(x[i]!, fx, m) : x[i]!;
        c.strokeRect(px(gx - s) + 0.5, px(y[i]! - s) + 0.5, 2 * s - 1, 2 * s - 1);
      }
    } else if (shape === 3) {
      c.strokeStyle = Q.fills[style]!;
      c.lineWidth = 1;
      c.beginPath();
      for (let k = from; k < to; k++) {
        const i = order[k]!, s = Math.max(1, r[i]! * 1.25), gx = m > 1 ? distort(x[i]!, fx, m) : x[i]!, gy = y[i]!;
        c.moveTo(gx, gy - s); c.lineTo(gx + s, gy); c.lineTo(gx, gy + s); c.lineTo(gx - s, gy); c.lineTo(gx, gy - s);
      }
      c.stroke();
    } else {
      drawBeads(c, Q, shape, style, from, to, fx, m);
    }
  }
  // An errored grain is cracked, never red. A bead big enough to show it has a notch cut into its
  // rim at the upper right, in the page's colour (one path for them all); a small square of a dense
  // field keeps its 1x3 tick on top.
  let ticked = false, notched = false;
  for (let k = 0; k < count; k++) {
    const i = pick[k]!;
    if (!(f[i]! & ERRORED) || a[i]! < 0.3 || f[i]! & (HELD | MERGED)) continue;
    const gx = m > 1 ? distort(x[i]!, fx, m) : x[i]!;
    const bead = ((beadMode && f[i]! & FIELD) || f[i]! & JEWEL) && !squares;
    if (bead && r[i]! >= NOTCH_MIN) {
      if (!notched) { c.beginPath(); notched = true; }
      notch(c, gx, y[i]!, r[i]!, (f[i]! & DIAMOND) !== 0);
      continue;
    }
    if (!ticked) { c.fillStyle = P.tick; ticked = true; }
    c.fillRect(px(gx) - 0.5, px(y[i]! - r[i]!) - 3.5, 1, 3);
  }
  if (notched) { c.strokeStyle = P.t.page; c.lineWidth = NOTCH_W; c.lineCap = 'butt'; c.stroke(); }
  return drawn;
}

/**
 * Beads: one path a style, circles (`arc`) or diamonds, filled, then a rim: a thin
 * darker one in light, the ore itself on the plate's translucent discs. Unpriced
 * beads are rims alone. By Night a held bead is the paper with its lab's ore as a 1 px
 * rim (palette.ts, PAPER). No bead carries a glint: the lit ore is the fill itself.
 */
function drawBeads(c: C, P: Pick<Paint, 'fills' | 'rims' | 'ore' | 'rimW'>, shape: number, style: number, from: number, to: number, fx: number, m: number) {
  const { x, y, r } = S;
  const diamond = shape === 5 || shape === 7, hollow = shape >= 6;
  const colour = Math.floor(style / ALPHAS), step = style % ALPHAS;
  c.beginPath();
  for (let k = from; k < to; k++) {
    const i = order[k]!, gx = m > 1 ? distort(x[i]!, fx, m) : x[i]!, gy = y[i]!;
    if (diamond) { const d = r[i]! * 1.2; c.moveTo(gx, gy - d); c.lineTo(gx + d, gy); c.lineTo(gx, gy + d); c.lineTo(gx - d, gy); c.lineTo(gx, gy - d); }
    else { const s = r[i]!; c.moveTo(gx + s, gy); c.arc(gx, gy, s, 0, TAU); }
  }
  if (!hollow) {
    // The plate's discs are luminous: translucent, their rim the full ore.
    c.fillStyle = plateMode ? P.fills[colour * ALPHAS + Math.max(0, Math.round((step + 1) * 0.55) - 1)]! : P.fills[style]!;
    c.fill();
  }
  c.lineWidth = hollow || plateMode ? 1 : P.rimW;
  // The rim is the ramp's: its shade on paper, its lit tint on obsidian (the plate's discs, the full ore;
  // a held bead by Night, its ore).
  c.strokeStyle = hollow || plateMode ? P.ore[colour]! : P.rims[style]!;
  c.stroke();
}

/** A glowing stone's halo reaches this far past its edge, and adds this much of its ore's light at the edge. */
export const HALO = 7, HALO_ALPHA = 0.3;
/** The halo's falloff from the stone's edge (0) to its reach (1), as a share of HALO_ALPHA. */
const HALO_STOPS = [[0, 1], [0.3, 0.42], [0.65, 0.12], [1, 0]] as const;

/**
 * The heaviest few of the kept glow (dark only): minerals under ultraviolet. Only what is kept
 * emits; a bay's crest jewels are held, the paper of the print, and do not.
 * The glow is a soft halo of the stone's own ore, added light (`lighter` at HALO_ALPHA) laid
 * down BENEATH the stone, which is then drawn over it source-over: no added light reaches the
 * stone's own pixels, so its hue stays its lab's and it never whitens. One radial fill a glowing
 * stone, capped (GLOW_MAX); laid down as the lit ones land, never shed, or a
 * jewel that landed during a heavy flight would stay unlit until the next answer.
 */
function drawGlow(c: C, P: Paint, t: Targets, only: Uint8Array | null) {
  const lit: number[] = [];
  for (let k = 0; k < t.glow.length; k++) if (!(t.f[t.glow[k]!]! & HELD)) lit.push(t.glow[k]!);
  if (lit.length === 0) return;
  for (const i of lit) if (!(S.isAwake[i] || (only && !only[i]) || S.f[i]! & MERGED)) halo(c, P, i);
}

/** One stone's halo where it rests: its ore, added light, from its edge out HALO px. */
function halo(c: C, P: Paint, i: number) {
  const col = S.c[i]!, ore = P.ore[col]!, x = S.x[i]!, y = S.y[i]!;
  const r = S.r[i]! * (S.f[i]! & DIAMOND ? 1.1 : 1), R = r + HALO;
  const g = typeof c.createRadialGradient === 'function' ? c.createRadialGradient(x, y, r, x, y, R) : null;
  const op = c.globalCompositeOperation, alpha = c.globalAlpha;
  c.globalCompositeOperation = 'lighter';
  c.globalAlpha = alpha * HALO_ALPHA;
  if (g && typeof (g as CanvasGradient).addColorStop === 'function') {
    for (const [at, a] of HALO_STOPS) g.addColorStop(at, rgbaOf(ore, a));
    c.fillStyle = g;
  } else c.fillStyle = rgbaOf(ore, 0.3);
  c.beginPath(); c.moveTo(x + R, y); c.arc(x, y, R, 0, TAU); c.fill();
  c.globalCompositeOperation = op;
  c.globalAlpha = alpha;
}

// ---- Threads, trails, combs --------------------------------------------------------------

/**
 * Strands (swarms): 1 px threads through each strand's grains, where they are now.
 * At a normal count and on the plate a thread is drawn only lit (hovered or
 * selected, in another style) or while one of its grains flies: a bunch at rest
 * reads by adjacency, and its thread is the beaded string that stretches in flight.
 */
function drawStrands(c: C, P: Paint, t: Targets, which: (k: number) => boolean, style: string, fx = 0, m = 1) {
  const st = t.strandStart, s = t.strand;
  if (st.length < 2) return;
  const quiet = style === P.thread && (t.beads || t.mode === 'plate');
  c.strokeStyle = style;
  c.lineWidth = 1;
  c.beginPath();
  let any = false;
  for (let k = 0; k + 1 < st.length; k++) {
    if (!which(k) || (quiet && strandAsleep(t, k))) continue;
    any = true;
    for (let j = st[k]!; j < st[k + 1]!; j++) {
      const i = s[j]!, gx = m > 1 ? distort(S.x[i]!, fx, m) : S.x[i]!;
      if (j === st[k]) c.moveTo(gx, S.y[i]!); else c.lineTo(gx, S.y[i]!);
    }
  }
  if (any) c.stroke();
}

const strandAsleep = (t: Targets, k: number) => {
  for (let j = t.strandStart[k]!; j < t.strandStart[k + 1]!; j++) if (S.isAwake[t.strand[j]!]) return false;
  return true;
};

/** A grain flying on a thread behind its strand's first grain: it draws no streak of its own. */
const threaded = (t: Targets, i: number) => {
  const k = t.strandOf[i]!;
  return k >= 0 && t.strand[t.strandStart[k]!] !== i;
};

let litMemo = { seq: -1, k: -1, path: new Int32Array(0) };
/**
 * A resting strand's beads in short hops: from its root to the nearest bead not yet
 * threaded, and on, then uncrossed (2-opt), so a lit thread runs through a bunch like a
 * necklace, not a scribble. Kept for the answer and strand last asked.
 */
function litPath(t: Targets, k: number): Int32Array {
  if (litMemo.seq === t.seq && litMemo.k === k) return litMemo.path;
  const from = t.strandStart[k]!, to = t.strandStart[k + 1]!;
  const gap = (a: number, b: number) => Math.hypot(t.x[a]! - t.x[b]!, t.y[a]! - t.y[b]!);
  const left = Array.from(t.strand.subarray(from + 1, to)), path = [t.strand[from]!];
  while (left.length > 0) {
    const at = path[path.length - 1]!;
    let near = 0;
    for (let q = 1; q < left.length; q++) if (gap(at, left[q]!) < gap(at, left[near]!)) near = q;
    path.push(left[near]!); left[near] = left[left.length - 1]!; left.pop();
  }
  for (let pass = 0, better = true; better && pass < 4; pass++) {
    better = false;
    for (let a = 0; a + 2 < path.length; a++) {
      for (let b = a + 2; b < path.length; b++) {
        const tail = b + 1 < path.length;
        if (gap(path[a]!, path[a + 1]!) + (tail ? gap(path[b]!, path[b + 1]!) : 0) > gap(path[a]!, path[b]!) + (tail ? gap(path[a + 1]!, path[b + 1]!) : 0) + 1e-6) {
          for (let l = a + 1, r = b; l < r; l++, r--) [path[l], path[r]] = [path[r]!, path[l]!];
          better = true;
        }
      }
    }
  }
  litMemo = { seq: t.seq, k, path: Int32Array.from(path) };
  return litMemo.path;
}

/** A strand lit (hovered or selected) at rest: its thread in short hops, then its grains again over it, so the thread runs behind them. */
function litStrand(c: C, P: Paint, t: Targets, k: number, scale: number, fx = 0, m = 1) {
  const path = litPath(t, k);
  c.strokeStyle = P.combLit;
  c.lineWidth = 1;
  c.beginPath();
  for (let q = 0; q < path.length; q++) {
    const i = path[q]!, gx = m > 1 ? distort(S.x[i]!, fx, m) : S.x[i]!;
    if (q === 0) c.moveTo(gx, S.y[i]!); else c.lineTo(gx, S.y[i]!);
  }
  c.stroke();
  drawGrains(c, P, path, path.length, scale, fx, m);
}

/** The plate's exposure trails: start to end at the grain's height, bowed like a star trail, with an end tick. */
function drawTrails(c: C, P: Paint, t: Targets, pickL: Int32Array | null, count: number, fx = 0, m = 1) {
  if (t.beads) { fadingTrails(c, P, t, pickL, count, fx, m); return; }
  const W = [0.8, 1.4, 2.4];
  for (let col = 0; col < COLOURS; col++) {
    for (let w = 0; w < 3; w++) {
      c.strokeStyle = P.trail[col * 3 + w]!;
      c.lineWidth = W[w]!;
      c.beginPath();
      let any = false;
      const n = pickL ? count : t.n;
      for (let k = 0; k < n; k++) {
        const i = pickL ? pickL[k]! : k;
        if (t.trail[i]! === 0 || S.c[i] !== col || t.trailW[i] !== w || S.a[i]! < 0.5) continue;
        const dx = S.x[i]! - S.tx[i]!;
        const x0 = m > 1 ? distort(S.x[i]!, fx, m) : S.x[i]!, x1 = m > 1 ? distort(t.trail[i]! + dx, fx, m) : t.trail[i]! + dx, y = S.y[i]!;
        const len = x1 - x0;
        if (len < 1) continue;
        const bow = Math.min(10, len * 0.12);
        c.moveTo(x0, y); c.quadraticCurveTo((x0 + x1) / 2, y - bow, x1, y);
        // The end tick, drawn as a short stroke.
        c.moveTo(x1, y - 1.5); c.lineTo(x1, y + 1.5);
        any = true;
      }
      if (any) c.stroke();
    }
  }
}

/** At a normal count: each trail a thin bowed curve whose ink fades to nothing at its end (four steps). */
const FADE = [0.75, 0.5, 0.28, 0.1];
function fadingTrails(c: C, P: Paint, t: Targets, pickL: Int32Array | null, count: number, fx: number, m: number) {
  const n = pickL ? count : t.n;
  c.lineWidth = 1;
  for (let col = 0; col < COLOURS; col++) {
    for (let q = 0; q < FADE.length; q++) {
      c.strokeStyle = rgbaOf(P.ore[col]!, FADE[q]!);
      c.beginPath();
      let any = false;
      for (let k = 0; k < n; k++) {
        const i = pickL ? pickL[k]! : k;
        if (t.trail[i]! === 0 || S.c[i] !== col || S.a[i]! < 0.5) continue;
        const dx = S.x[i]! - S.tx[i]!, y = S.y[i]!;
        const x0 = m > 1 ? distort(S.x[i]!, fx, m) : S.x[i]!, x1 = m > 1 ? distort(t.trail[i]! + dx, fx, m) : t.trail[i]! + dx;
        const len = x1 - x0;
        if (len < 2) continue;
        const bow = Math.min(8, len * 0.12);
        // The bowed curve from (x0, y) to (x1, y), a quarter of it per ink step.
        const at = (u: number) => [x0 + len * u, y - 4 * bow * u * (1 - u)] as const;
        const a = at(q / 4), b = at((q + 0.5) / 4), e = at((q + 1) / 4);
        c.moveTo(a[0], a[1]); c.quadraticCurveTo(2 * b[0] - (a[0] + e[0]) / 2, 2 * b[1] - (a[1] + e[1]) / 2, e[0], e[1]);
        any = true;
      }
      if (any) c.stroke();
    }
  }
}
const rgbaCache = new Map<string, string>();
function rgbaOf(hex: string, a: number): string {
  const key = `${hex}${a}`;
  let v = rgbaCache.get(key);
  if (!v) {
    v = hex.startsWith('#') ? `rgba(${parseInt(hex.slice(1, 3), 16)}, ${parseInt(hex.slice(3, 5), 16)}, ${parseInt(hex.slice(5, 7), 16)}, ${a})` : hex.replace(')', ` / ${a})`);
    rgbaCache.set(key, v);
  }
  return v;
}

/** The plate's combs: a vertical hairline from the parent's trail, at the minute the child began, to the child. */
function drawTethers(c: C, style: string, t: Targets, width: number, family = -1, fx = 0, m = 1) {
  const tt = t.tethers;
  c.strokeStyle = style;
  c.lineWidth = width;
  c.beginPath();
  let any = false;
  const pairs = (p: number, ch: number) => {
    const x = m > 1 ? distort(S.x[ch]!, fx, m) : S.x[ch]!;
    c.moveTo(x, S.y[p]!); c.lineTo(x, S.y[ch]!);
    any = true;
  };
  if (family >= 0) {
    // One family: the hovered grain's parent (or itself) and every child of it among the kept.
    const root = t.parentOf[family]! >= 0 ? t.parentOf[family]! : family;
    for (let i = 0; i < t.n; i++) if (t.parentOf[i] === root && !(t.f[i]! & HELD) && t.f[i]! & FIELD) pairs(root, i);
  } else {
    for (let k = 0; k + 1 < tt.length; k += 2) {
      const p = tt[k]!, ch = tt[k + 1]!;
      if (S.isAwake[p] || S.isAwake[ch]) continue;
      pairs(p, ch);
    }
  }
  if (any) c.stroke();
}

// ---- Screens: weir fins, drawn on the fly layer ---------------------------------------------------
// Each mesh's screen is a slotted fin standing on the floor line, its strip's width (FIN_W). Its
// openings are the weave of what it tests (sieve-A §6: a square weave for words, riffles for a
// meaning, a ladder for time, a perforated plate for a measure, twisted slots for tools, bars for a
// name, a comb for a kind, one gate for `has:`), and their pitch is how much it holds back (12 px
// coarse, 6 medium, 3 fine), so a fin that lets most through is mostly open.
//
// Day: a plaster fin, its edges inked, standing FIN_LIFT px proud of the formwork, so the one sun
// lays its shadow down-right on the wall behind it, as far as the floor line: a band FIN_LIFT wide beside
// the fin, broken wherever an opening reaching the fin's far side lets the light through (slatted), and
// what shows through an opening is the wall in the fin's shadow. Night: nothing casts; the fin is chalk
// line work on the bath (its solid parts a faint chalk wash, its edges a chalk line), and the pan's gate,
// the last screen where the kept go through, is drawn in pyrite and lit. A turned-over fin is reversed
// out of ink; a draft or the empty slot is a dashed outline, not yet built, and casts nothing. Every fin
// still bows where grains strike (sim.ts): its openings and its shadow move with it, a row at a time.
// The fly layer draws the fins every frame a flight runs, so an opening is one `fillRect` (only the
// slanted weaves are paths) and the shadow is a run of rects: a fine fin is a few hundred calls.

/** A fin's width (the strip's) and how far it stands proud of the wall: its shadow's length by Day. */
export const FIN_W = 10, FIN_LIFT = 4;
/**
 * Every fin's solid head and footing, which no opening cuts: the head 4 px; the footing 4 px and as much
 * again as its cast drops (FIN_LIFT), so its slatted shadow has closed ends, 4 px of solid cast at each, and
 * stands on the floor line where the fin's foot does.
 */
export const FIN_HEAD = 4, FIN_FOOT = 4 + FIN_LIFT;
/** A bar screen's spacers: a tie across its bars every this many pitches, so a coarse screen and a fine one differ in rhythm, not only in slot width. */
export const BAR_TIES = 6;
/**
 * By Day, the fin's shadow on the wall, and how deep in it the wall seen through an opening is: what lies on the
 * floor casts `shadow` at one density, a bead's (CAST_ALPHA); what stands in the chrome (a key, a slab) casts it solid.
 */
export const FIN_SHADOW = CAST_ALPHA, FIN_VOID = CAST_ALPHA;
/** A built fin's footing (px past each side, its thickness) and the datum under it (a ▼: half its width, its gap below the floor). */
export const DATUM = { foot: 2, plate: 2, half: 3, gap: 4 } as const;

type Quad = (xa: number, ya: number, xb: number, yb: number, xc: number, yc: number, xd: number, yd: number) => void;
type Box = (x0: number, y0: number, x1: number, y1: number) => void;
/**
 * The openings of a fin of weave `weave` and pitch `gap`, standing from `top` to `bottom`, in the fin's own
 * x (0 at its left edge, FIN_W at its right): an upright one is passed to `box` (its corners), a slanted
 * one to `quad` (its four corners' x and y); with no `box`, every opening goes to `quad`. None cuts the
 * fin's head (FIN_HEAD) or its footing (FIN_FOOT).
 * Exported for the tests: a coarse fin is more open than a fine one of the same weave.
 */
export function finOpenings(weave: number, gap: number, top: number, bottom: number, quad: Quad, box?: Box): void {
  const rect: Box = box ?? ((xa, ya, xb, yb) => quad(xa, ya, xb, ya, xb, yb, xa, yb));
  const bar = 1.5, open = Math.max(1, gap - bar);
  // Only between the head and the footing.
  const y0 = top + FIN_HEAD, y1 = bottom - FIN_FOOT;
  switch (weave) {
    case WEAVE.words: // a square weave: two columns of square openings
      for (let y = y0; y + open <= y1; y += gap) { rect(1.5, y, 4.5, y + open); rect(5.5, y, 8.5, y + open); }
      break;
    case WEAVE.near: { // riffles: chevrons, as a sluice's riffle bars, deeper the coarser
      const h = Math.max(1, open * 0.5);
      for (let y = y0; y + 2 + h <= y1; y += gap) {
        quad(1.5, y + 2, 5, y, 5, y + h, 1.5, y + 2 + h);
        quad(5, y, 8.5, y + 2, 8.5, y + 2 + h, 5, y + h);
      }
      break;
    }
    case WEAVE.time: // a ladder: one rung's opening a pitch
      for (let y = y0; y + open <= y1; y += gap) rect(1.5, y, 8.5, y + open);
      break;
    case WEAVE.plate: { // a perforated plate: staggered holes, larger the coarser
      const s = gap >= 12 ? 3 : gap >= 6 ? 2 : 1.25, p = Math.max(3, gap / 2);
      for (let y = y0, k = 0; y + s <= y1; y += p, k++) { const a = k % 2 ? 5.75 : 1.75; rect(a, y, a + s, y + s); }
      break;
    }
    case WEAVE.twist: // twisted wire: slanted slots, alternating
      for (let y = y0, k = 0; y + 2 + open * 0.6 <= y1; y += gap, k++) {
        const h = open * 0.6, s = k % 2 ? 2 : -2;
        quad(1.5, y + Math.max(0, s), 8.5, y + Math.max(0, -s), 8.5, y + Math.max(0, -s) + h, 1.5, y + Math.max(0, s) + h);
      }
      break;
    case WEAVE.comb: // a comb: teeth hang off the left spine, open to the right
      for (let y = y0; y + open <= y1; y += gap) rect(3.5, y, FIN_W, y + open);
      break;
    case WEAVE.bar: // one gate down the middle
      rect(4, y0, 6, y1);
      break;
    default: { // bars: a bar screen, more bars the finer, tied across every BAR_TIES pitches (closer the finer)
      const n = gap >= 12 ? 2 : gap >= 6 ? 3 : 4, w = (FIN_W - 3 - (n - 1) * bar) / n, tie = BAR_TIES * gap;
      for (let y = y0; y + tie / 2 <= y1; y += tie) {
        const end = Math.min(y1, y + tie - bar);
        for (let k = 0; k < n; k++) { const a = 1.5 + k * (w + bar); rect(a, y, a + w, end); }
      }
    }
  }
}

const lit: number[] = [];
function drawScreens(c: C, P: Paint, t: Targets, height: number) {
  if (wires.size === 0) return;
  const T = P.t, dark = P.dark;
  // The fins stand on the floor line (the field's foot); under it is ground.
  const floor = t.fieldH > 0 ? Math.min(height, t.fieldY + t.fieldH) : height;
  const nodeY = (j: number) => (j / (NODES - 1)) * height;
  // The wall seen through an opening: the bay's ground, by Day in the fin's shadow.
  const wall = dark ? T.sunk : mixHex(T.sunk, T.shadow, FIN_VOID);
  let last: Wire | null = null;
  for (const w of wires.values()) if (!last || w.tx > last.tx) last = w;
  for (const w of wires.values()) {
    const s = w.screen, x = w.x, d = w.d;
    const bend = (y: number) => {
      const u = (y / height) * (NODES - 1), j = Math.min(NODES - 2, Math.max(0, Math.floor(u))), f = u - j;
      return d[j]! * (1 - f) + d[j + 1]! * f;
    };
    // The fin's outline, filled.
    const face = (fill: string) => {
      c.fillStyle = fill;
      c.beginPath();
      c.moveTo(x + bend(0), 0);
      for (let j = 1; j < NODES && nodeY(j) < floor; j++) c.lineTo(x + d[j]!, nodeY(j));
      c.lineTo(x + bend(floor), floor);
      c.lineTo(x + FIN_W + bend(floor), floor);
      for (let j = NODES - 1; j >= 1; j--) if (nodeY(j) < floor) c.lineTo(x + FIN_W + d[j]!, nodeY(j));
      c.lineTo(x + FIN_W + bend(0), 0);
      c.fill();
    };
    // Its openings, cut through it to the wall: an upright one a rect at its row's bend, a slanted one a quad.
    const openings = () => {
      c.fillStyle = wall;
      let path = false;
      finOpenings(s.weave, s.spacing, 0, floor, (xa, ya, xb, yb, xc, yc, xd, yd) => {
        if (!path) { c.beginPath(); path = true; }
        c.moveTo(x + xa + bend(ya), ya); c.lineTo(x + xb + bend(yb), yb); c.lineTo(x + xc + bend(yc), yc); c.lineTo(x + xd + bend(yd), yd);
      }, (x0, y0, x1, y1) => c.fillRect(x + x0 + bend((y0 + y1) / 2), y0, x1 - x0, y1 - y0));
      if (path) c.fill();
    };
    // By Day, its shadow: the band beside it, broken where an opening that reaches its far side lets light through.
    const shadow = () => {
      c.fillStyle = rgbaOf(T.shadow, FIN_SHADOW);
      const L = FIN_LIFT, b0 = FIN_W, b1 = FIN_W + L;
      const band = (y0: number, y1: number, a = b0, z = b1) => { if (y1 - y0 > 0.2 && z - a > 0.2) c.fillRect(x + a + bend((y0 + y1) / 2 - L), y0, z - a, y1 - y0); };
      let at = L, gy0 = NaN, gy1 = NaN;
      const flush = () => {
        if (Number.isNaN(gy0)) return;
        const y0 = Math.max(at, gy0), y1 = Math.min(floor, gy1);
        band(at, y0);
        if (y1 > y0) {
          let a = b0;
          for (let q = 0; q < lit.length; q += 2) { band(y0, y1, a, Math.max(a, lit[q]!)); a = Math.max(a, lit[q + 1]!); }
          band(y0, y1, a, b1);
          at = y1;
        }
        gy0 = NaN; lit.length = 0;
      };
      const reach: Box = (x0, y0, x1, y1) => {
        if (x1 + L <= b0) return;
        if (y0 + L !== gy0 || y1 + L !== gy1) { flush(); gy0 = y0 + L; gy1 = y1 + L; }
        // Kept in order of x (openings come left to right within a row).
        lit.push(Math.max(b0, x0 + L), Math.min(b1, x1 + L));
      };
      finOpenings(s.weave, s.spacing, 0, floor, (xa, ya, xb, yb, xc, yc, xd, yd) => reach(Math.min(xa, xb, xc, xd), Math.min(ya, yb, yc, yd), Math.max(xa, xb, xc, xd), Math.max(ya, yb, yc, yd)), reach);
      flush();
      band(at, floor);
    };
    const edges = () => {
      c.beginPath();
      for (const off of [0.5, FIN_W - 0.5]) {
        c.moveTo(x + off + d[0]!, 0);
        for (let j = 1; j < NODES && nodeY(j) < floor; j++) c.lineTo(x + off + d[j]!, nodeY(j));
        c.lineTo(x + off + bend(floor), floor);
      }
      c.stroke();
    };
    const gate = w === last;
    const built = !s.empty && !s.draft;
    c.save();
    c.lineWidth = 1;
    if (!built) {
      // Not yet built: a dashed outline (and a draft's openings, faint). The empty slot at the pan's edge is
      // the gate: pyrite by Night.
      c.globalAlpha = s.empty ? 0.6 : 0.85;
      if (s.draft) { face(rgbaOf(dark ? T.ink : T['ink.soft'], dark ? 0.1 : 0.12)); openings(); }
      c.strokeStyle = dark && gate ? T.kept : s.empty ? T['ink.faint'] : T['ink.mute'];
      c.setLineDash([3, 3]);
      edges();
      c.setLineDash([]);
    } else if (!dark) {
      shadow();
      // The fin's face, its openings cut through; turned over, it is reversed out of ink.
      face(s.negate ? T['ink.soft'] : T.raised);
      openings();
      c.strokeStyle = s.negate ? T.ink : T['ink.mute'];
      edges();
    } else {
      // Chalk on the bath; the gate in pyrite.
      const chalk = gate ? T.kept : T.ink;
      face(rgbaOf(chalk, s.negate ? 0.42 : gate ? 0.2 : 0.13));
      openings();
      c.strokeStyle = rgbaOf(chalk, gate ? 0.95 : 0.62);
      edges();
    }
    if (built) {
      // Where the bay meets its screen: the fin's footing on the floor line, and a datum under it.
      const fx = x + bend(floor), ink = dark ? rgbaOf(T.ink, 0.7) : T['ink.soft'];
      c.fillStyle = ink;
      c.fillRect(Math.round(fx) - DATUM.foot, floor - 1, FIN_W + 2 * DATUM.foot, DATUM.plate);
      c.beginPath();
      const cx = Math.round(fx) + FIN_W / 2;
      c.moveTo(cx - DATUM.half, floor + DATUM.gap); c.lineTo(cx + DATUM.half, floor + DATUM.gap); c.lineTo(cx, floor + DATUM.gap + DATUM.half);
      c.fill();
    }
    c.restore();
  }
  // Night: what is kept goes through the gate, and only what is kept emits. The pan's edge is lit.
  if (dark && last) {
    const gx = last.x + FIN_W;
    c.save();
    c.globalCompositeOperation = 'lighter';
    c.strokeStyle = rgbaOf(T.kept, 0.07);
    c.lineWidth = 7;
    c.beginPath(); c.moveTo(gx, 0); c.lineTo(gx, floor); c.stroke();
    c.strokeStyle = rgbaOf(T.kept, 0.14);
    c.lineWidth = 3;
    c.stroke();
    c.restore();
  }
}

const mixes = new Map<string, string>();
/** Two sRGB hex colours mixed, `p` of the way to the second, as one opaque colour. */
function mixHex(a: string, b: string, p: number): string {
  const key = `${a}${b}${p}`;
  let v = mixes.get(key);
  if (!v) {
    const ch = (h: string, k: number) => parseInt(h.slice(1 + 2 * k, 3 + 2 * k), 16);
    v = `rgb(${[0, 1, 2].map((k) => Math.round(ch(a, k) + (ch(b, k) - ch(a, k)) * p)).join(', ')})`;
    mixes.set(key, v);
  }
  return v;
}

// ---- The ruler's minor ticks (canvas; the labels are DOM buttons) ---------------------------

/**
 * The ruler, drafted: a minor graduation each unit the brush snaps to (RULE.minor), each period a longer one
 * (RULE.span), a named period's beside its name (RULE.named, the name set RULE.inset to its right), and
 * where a year begins one down the ruler's whole depth (RULE.year), in the ink a step darker.
 */
export const RULE = { minor: 2, span: 4, named: 13, year: 19, inset: 4 } as const;
function drawRuler(c: C, P: Paint, t: Targets) {
  const k = t.clock;
  if (!k || (t.mode !== 'when' && t.mode !== 'plate' && t.mode !== 'strip')) return;
  const y = t.fieldY + t.fieldH;
  c.strokeStyle = P.t['ink.faint'];
  c.lineWidth = 1;
  c.beginPath();
  const step = Math.max(1, Math.ceil(k.ticks.length / 300));
  for (let j = 0; j < k.ticks.length; j += step) { const x = Math.round(k.ticks[j]!) + 0.5; c.moveTo(x, y + 1); c.lineTo(x, y + 1 + RULE.minor); }
  c.stroke();
  const marks = k.marks, kinds = k.markKind;
  // With nothing kept the clock has no extent: the ruler is a plain floor line and its ticks, no dates and no
  // graduations that would stand beside one.
  if (marks && kinds && t.mode !== 'strip' && t.kept > 0) {
    for (const kind of [MARK_SPAN, MARK_NAMED, MARK_YEAR]) {
      c.strokeStyle = kind === MARK_YEAR ? P.t['ink.soft'] : P.t['ink.mute'];
      c.beginPath();
      let any = false;
      for (let j = 0; j < marks.length; j++) {
        if (kinds[j] !== kind) continue;
        const x = Math.round(marks[j]!) + 0.5, len = kind === MARK_YEAR ? RULE.year : kind === MARK_NAMED ? RULE.named : RULE.span;
        c.moveTo(x, y + 1); c.lineTo(x, y + 1 + len);
        any = true;
      }
      if (any) c.stroke();
    }
  }
  if (t.mode === 'plate' && t.plate) {
    // The decades: dashed graticule across the plate, one line at each decade's own y (the y its label stands
    // on), none at the unpriced gutter, so a grain on a line costs that round figure.
    c.strokeStyle = P.t['line'];
    c.setLineDash([2, 4]);
    c.beginPath();
    for (const y of t.plate.decades) { const yy = y + 0.5; c.moveTo(k.x0, yy); c.lineTo(Math.min(k.x1, t.plate.labelX - 3), yy); }
    c.stroke();
    c.setLineDash([]);
  }
}

// ---- The still layer ----------------------------------------------------------------------

const stillLast = { seq: -1, dark: false, mode: '' };
let rest = new Int32Array(0);
let landedMark = new Uint8Array(0);

/**
 * An args draw runs in the input's own task, after the commit that redrew the
 * list. A new answer there only retargets and asks for a frame: the painting
 * waits for the next animation frame, so the list's task carries no canvas work.
 */
const argsOnly = (frame: Frame) => frame.causes.every((k) => k === 'args');

export function drawStill(c: C, args: any[], frame: Frame): boolean {
  const [seq, still] = args as [number, boolean];
  const fresh = seq !== followedSeq;
  const t = follow(seq, still, frame.time);
  if (fresh && argsOnly(frame)) return true;
  const dark = schemeOf(c);
  step(frame.time);
  if (!t) { c.clearRect(0, 0, frame.width, frame.height); return false; }
  const P = paint(dark, p3Of(c));
  const shaping = morphing(frame.time);
  const whole = frame.causes.some((k) => k === 'mount' || k === 'size' || k === 'style') || t.seq !== stillLast.seq || dark !== stillLast.dark || (morph.dirty && !shaping);
  c.globalCompositeOperation = 'source-over';
  if (whole) {
    seen.stillWhole++;
    if (!shaping) morph.dirty = false;
    if (rest.length < t.n) rest = new Int32Array(t.n);
    let m = 0;
    for (let i = 0; i < t.n; i++) if (!S.isAwake[i] && !(S.f[i]! & MERGED)) rest[m++] = i;
    c.clearRect(0, 0, frame.width, frame.height);
    drawRuler(c, P, t);
    // The strata under everything; while they morph they are drawn on the fly layer instead.
    if (!shaping) for (const body of t.strata) drawStrata(c, P, body, frame.scale);
    // Threads and combs are laid down first, as ink; the stones go over them.
    drawStrands(c, P, t, (k) => strandAsleep(t, k), P.thread);
    if (t.mode === 'plate') {
      c.globalCompositeOperation = dark ? 'lighter' : 'source-over';
      drawTrails(c, P, t, rest, m);
      c.globalCompositeOperation = 'source-over';
      drawTethers(c, P.comb, t, 0.5);
    }
    // Dark mode's glow goes down first: the stones are laid over their own halos.
    if (dark) drawGlow(c, P, t, null);
    drawGrains(c, P, rest, m, frame.scale, 0, 1, true, null, false, true);
    S.landedN = 0;
    stillLast.seq = t.seq; stillLast.dark = dark; stillLast.mode = t.mode;
  } else if (S.landedN > 0) {
    // Arrivals: drawn where they now rest, over a bitmap that keeps the rest. No clear.
    seen.stillAdds++;
    const n = S.landedN;
    c.globalCompositeOperation = dark ? 'lighter' : 'source-over';
    if (t.mode === 'plate') drawTrails(c, P, t, S.landed, n);
    c.globalCompositeOperation = 'source-over';
    // A strand whose last grain just landed is threaded here.
    if (t.strandStart.length > 1) {
      const done = new Set<number>();
      for (let k = 0; k < n; k++) { const s = t.strandOf[S.landed[k]!]!; if (s >= 0 && strandAsleep(t, s)) done.add(s); }
      if (done.size > 0) drawStrands(c, P, t, (k) => done.has(k), P.thread);
    }
    if (dark) {
      if (landedMark.length < t.n) landedMark = new Uint8Array(t.n); else landedMark.fill(0);
      for (let k = 0; k < n; k++) landedMark[S.landed[k]!] = 1;
      drawGlow(c, P, t, landedMark);
    }
    drawGrains(c, P, S.landed, n, frame.scale, 0, 1, true, null, false, true);
    if (t.mode === 'plate' && S.awakeN === 0) drawTethers(c, P.comb, t, 0.5);
    S.landedN = 0;
  }
  c.globalCompositeOperation = 'source-over';
  return S.awakeN > 0 || shaping;
}

// ---- The fly layer and the loupe's own layer -----------------------------------------------
// The fly layer draws what moves and what a sift, a selection, a row or a bay hovered changes;
// under a pointer moving at rest it does not repaint. The loupe has a canvas of its own,
// LOUPE_W wide at the stage's height, standing round the pointer (`loupeLeft`, the view's
// `standLoupe`): a move clears and redraws that small bitmap only (a software canvas is
// cleared, rastered and copied to the compositor whole on every paint, and the fly layer is
// the stage's width). It draws the loupe, the hovered grain's ring and its lit swarm, and,
// clipped to the loupe's slab, what the fly layer shows under the slab (the selected swarm and
// its ring, a hovered row's ring) seen through the loupe. A hovered swarm that reaches past the
// loupe's canvas (a long comb on the plate) is drawn by the fly layer outside the slab and by
// the loupe's canvas inside it.

/** The loupe's canvas: this wide, moved only when the pointer leaves its middle (LOUPE_ZONE in from each edge): lens.ts. */
export { LOUPE_W, LOUPE_ZONE };
/**
 * Where the loupe's canvas stands after a pointer move to x, from where it stood (the view's
 * `standLoupe`, which this mirrors for the tests): moving it restyles it and updates its layer,
 * so it stays put while the pointer is in its middle, and then centres on the pointer, in whole
 * px (the bitmap is never resampled). The loupe (its focus ± LOUPE_R and the reveal's soft ends)
 * always lies inside it.
 */
export const loupeLeft = (prev: number, px: number, width: number): number =>
  px >= prev + LOUPE_ZONE && px <= prev + LOUPE_W - LOUPE_ZONE ? prev : Math.min(Math.max(Math.floor(px) - LOUPE_W / 2, 0), Math.max(0, width - LOUPE_W));

const flyLast = { drew: false, key: '', motion: false };
/** The loupe's eased strength and focus: its canvas steps them; the fly layer reads them for a swarm that spills. */
const lens = { loupe: 0, v: 0, at: -1, time: -1, key: '', easing: false };
let ids: { of: readonly string[]; map: Map<string, number> } | null = null;
const indexOf = (t: Targets, id: string): number => {
  if (id === '') return -1;
  if (!ids || ids.of !== t.ids) ids = { of: t.ids, map: new Map(t.ids.map((v, i) => [v, i])) };
  return ids.map.get(id) ?? -1;
};
let near = new Int32Array(0);

// ---- Rings: the grain's own shape, concentric, a constant gap outside it -----------------------
// A circle round a bead, a diamond round a diamond, a square only round the small squares of a
// dense field. 1 px of stroke, its inner edge `gap` px clear of the grain's edge whatever its size.

export const RING_SQUARE = 0, RING_CIRCLE = 1, RING_DIAMOND = 2;
/** The hovered grain's ink ring and the kept ring of the selected (or open) one stand this far clear of it. */
export const GAP_HOVER = 1.5, GAP_KEPT = 2;
/** A ring's shape for a grain with flags `f`, drawn as a bead (`bead`) or as the dense field's square or diamond. */
export const ringShape = (f: number, bead: boolean): number => (f & DIAMOND ? RING_DIAMOND : bead ? RING_CIRCLE : RING_SQUARE);
/**
 * Where a ring's 1 px stroke is centred, as the half-extent of its shape (a circle's radius, a
 * diamond's half-diagonal, a square's half-side) round a grain of radius r: the grain's own edge
 * as the draw makes it (a bead diamond's half-diagonal is 1.2 r, a dense one's 1.25 r), then the
 * gap and half the stroke, measured square to the edge (a diamond's edge is at 45°).
 */
export function ringExtent(shape: number, r: number, bead: boolean, gap: number): number {
  if (shape === RING_DIAMOND) return Math.max(1, r * (bead ? 1.2 : 1.25)) + (gap + 0.5) * Math.SQRT2;
  return Math.max(shape === RING_SQUARE ? 1.5 : 1, r) + gap + 0.5;
}
/** Whether grain i is drawn as a bead (a circle, or a bead diamond) where it rests. */
const isBead = (i: number) => (beadMode && (S.f[i]! & FIELD) !== 0) || (S.f[i]! & JEWEL) !== 0;

function ring(c: C, i: number, x: number, style: string, gap = GAP_HOVER, y = S.y[i]!, r = S.r[i]!, bead = isBead(i)) {
  const shape = ringShape(S.f[i]!, bead), e = ringExtent(shape, r, bead, gap);
  c.strokeStyle = style;
  c.lineWidth = 1;
  c.beginPath();
  if (shape === RING_DIAMOND) { c.moveTo(x, y - e); c.lineTo(x + e, y); c.lineTo(x, y + e); c.lineTo(x - e, y); c.lineTo(x, y - e); }
  else if (shape === RING_CIRCLE) { c.moveTo(x + e, y); c.arc(x, y, e, 0, TAU); }
  else { c.strokeRect(Math.round(x - e) + 0.5, Math.round(y - e) + 0.5, Math.round(2 * e) - 1, Math.round(2 * e) - 1); return; }
  c.stroke();
}

/** Where the dense loupe at fx shows grain i as a bead, or null when its window does not reveal it. */
function revealedAt(t: Targets, i: number, fx: number): [number, number, number] | null {
  const r = reveal(t, fx, magnification(t));
  for (let q = 0; q < r.n; q++) if (r.i[q] === i) return [r.x[q]!, r.y[q]!, r.r[q]!];
  return null;
}

/** The loupe as it stands: on (eased in at all), its focus and magnification now, and its slab's rectangle. */
interface Glass { on: boolean; fx: number; m: number; slab: boolean; x0: number; x1: number; y0: number; y1: number }
const NO_GLASS: Glass = { on: false, fx: 0, m: 1, slab: false, x0: 0, x1: 0, y0: 0, y1: 0 };
function glassOf(t: Targets, still: boolean): Glass {
  if (!(lens.loupe > 0 && lens.at >= 0) || !t.clock) return NO_GLASS;
  const fx = lens.at, m = 1 + (magnification(t) - 1) * lens.loupe * (still ? 0 : 1);
  const y0 = t.fieldY - 2, y1 = t.fieldY + t.fieldH + 2;
  if (revealing(t)) {
    const r = reveal(t, fx, magnification(t));
    return { on: true, fx, m, slab: true, x0: Math.max(t.clock.x0 - EDGE, r.x0 - REVEAL_SOFT), x1: Math.min(t.clock.x1 + EDGE, r.x1 + REVEAL_SOFT), y0, y1: t.fieldY + t.fieldH };
  }
  return { on: true, fx, m, slab: m > 1.02 && !!t.grid, x0: Math.max(t.clock.x0 - EDGE, fx - LOUPE_R), x1: Math.min(t.clock.x1 + EDGE, fx + LOUPE_R), y0, y1 };
}

/** Clip to a rectangle (unclosed: clip closes it). */
function clipTo(c: C, x0: number, y0: number, x1: number, y1: number) {
  c.beginPath(); c.moveTo(x0, y0); c.lineTo(x1, y0); c.lineTo(x1, y1); c.lineTo(x0, y1); c.clip();
}
/** Clip to everything but the slab: four rectangles round it. */
function clipOutside(c: C, g: Glass, w: number, h: number) {
  c.beginPath();
  const box = (x0: number, y0: number, x1: number, y1: number) => { c.moveTo(x0, y0); c.lineTo(x1, y0); c.lineTo(x1, y1); c.lineTo(x0, y1); };
  box(0, 0, g.x0, h); box(g.x1, 0, w, h); box(g.x0, 0, g.x1, g.y0); box(g.x0, g.y1, g.x1, h);
  c.clip();
}

/** x seen through the loupe (the fisheye on a field grain; anything else as it is). */
const seenX = (g: Glass, i: number) => (g.on && S.f[i]! & FIELD ? distort(S.x[i]!, g.fx, g.m) : S.x[i]!);

/** The loupe: a raised slab over the band, the grains under it seen through a 1D fisheye (the dense pan's: its reveal), and the minute's hairline. */
function paintGlass(c: C, P: Paint, t: Targets, g: Glass, still: boolean, scale: number) {
  seen.loupe++;
  const { fx, m, x0, x1, y0, y1 } = g;
  if (revealing(t)) drawReveal(c, P, t, fx, still ? 1 : lens.loupe, scale);
  else if (g.slab) {
    c.globalAlpha = Math.min(1, lens.loupe * 1.4);
    c.fillStyle = P.t.raised;
    c.fillRect(x0, y0, x1 - x0, y1 - y0);
    glassFrame(c, P, x0, y0, x1, y1);
    c.globalAlpha = 1;
    if (near.length < t.n) near = new Int32Array(t.n);
    let m2 = 0;
    eachIn(t.grid!, fx - LOUPE_R, y0, fx + LOUPE_R, y1, (i) => { if (S.f[i]! & FIELD) near[m2++] = i; });
    c.save();
    clipTo(c, x0, y0, x1, y1);
    if (t.mode === 'plate') { drawTrails(c, P, t, near, m2, fx, m); drawTethers(c, P.comb, t, 0.5, -1, fx, m); }
    else drawStrands(c, P, t, () => true, P.thread, fx, m);
    drawGrains(c, P, near, m2, scale, fx, m);
    c.restore();
  }
  // A kept hairline reads the minute under the pointer (a grain under it drops its own crosshair instead).
  if (seen.hot >= 0) return;
  const ly0 = t.fieldY - 2, ly1 = t.fieldY + t.fieldH + 2;
  c.strokeStyle = P.t.kept;
  c.lineWidth = 1;
  c.beginPath(); c.moveTo(Math.round(fx) + 0.5, ly0); c.lineTo(Math.round(fx) + 0.5, ly1); c.stroke();
}

/**
 * The loupe's frame, drafted, for the slab and the dense pan's pane alike: its edges a structural
 * line, its corners held by pyrite brackets, as a viewfinder's.
 */
export const FRAME = { bracket: 6, width: 1.5 } as const;
function glassFrame(c: C, P: Paint, x0: number, y0: number, x1: number, y1: number) {
  const a = Math.round(x0) + 0.5, b = Math.round(x1) - 0.5, top = Math.round(y0) + 0.5, foot = Math.round(y1) - 0.5;
  c.strokeStyle = P.t['line.strong'];
  c.lineWidth = 1;
  c.beginPath(); c.moveTo(a, top); c.lineTo(b, top); c.lineTo(b, foot); c.lineTo(a, foot); c.lineTo(a, top); c.stroke();
  const k = FRAME.bracket;
  c.strokeStyle = P.t.kept;
  c.lineWidth = FRAME.width;
  c.lineCap = 'butt';
  c.beginPath();
  c.moveTo(a, top + k); c.lineTo(a, top); c.lineTo(a + k, top);
  c.moveTo(b - k, top); c.lineTo(b, top); c.lineTo(b, top + k);
  c.moveTo(a, foot - k); c.lineTo(a, foot); c.lineTo(a + k, foot);
  c.moveTo(b - k, foot); c.lineTo(b, foot); c.lineTo(b, foot - k);
  c.stroke();
}

// ---- The reticle: the hovered grain under the loupe, locked to its card -----------------------------
// Beneath the grain a pyrite light (by Day a hard disc, the sun brought to a point by the glass; by Night
// an emission, added); round it a crisp target ring with four reticle ticks; from the ring a 1 px leader to
// the card's nearest corner (card.ts places the card and keeps where), so ring and card read as one
// instrument. Under the loupe a grain of the pan also drops its crosshair: a hairline to where its
// true start meets the ruler (through the fisheye that is a ray back to the undistorted axis), where its
// reading is stamped; on the plate a second runs to the cost scale (the view carries it past this canvas).

/** The target ring's radius and stroke, its ticks (from past the ring, this long), the light beneath. */
export const RETICLE = { r: 15, width: 1.3, gap: 2.5, tick: 4, halo: 11, glow: 20 } as const;
/**
 * The reading's tag at the ruler: its top below the floor line, its text inset, and its height: the Stamp
 * face's own size (`STAMP_PX`) and room about it, so the tag grows with the face. A capital is 8 px at
 * 11 (`STAMP_PX - 3`), so the baseline 4 px up a 16 px tag leaves 3 px clear of its 1 px edge above and below.
 * It stands on the floor's own ground, `clear` px clear all round: its top is that far under the ruler's
 * minor graduations (`RULE.minor`, which stay whole), and a ruler name it would touch is hidden whole
 * (`groundOfReading`).
 */
export const READING = { top: 1 + RULE.minor + 2, pad: 4, h: STAMP_PX + 5, under: 4, clear: 2 } as const;

export function reticle(c: C, P: Paint, t: Targets, hot: number, x: number, y: number, r: number, bead: boolean, lx: number, cross: boolean) {
  const R = RETICLE.r;
  // The reading's ground goes down first, so the light, the ring and the hairline draw over it and only the tag covers them.
  const tag = cross && t.clock ? readingGround(c, P, t, hot, lx) : null;
  // The light beneath the stone, then the stone again over it.
  if (P.dark) {
    const g = typeof c.createRadialGradient === 'function' ? c.createRadialGradient(x, y, r, x, y, RETICLE.glow) : null;
    c.save();
    c.globalCompositeOperation = 'lighter';
    if (g && typeof (g as CanvasGradient).addColorStop === 'function') {
      g.addColorStop(0, rgbaOf(P.t.kept, 0.42)); g.addColorStop(0.45, rgbaOf(P.t.kept, 0.12)); g.addColorStop(1, rgbaOf(P.t.kept, 0));
      c.fillStyle = g;
    } else c.fillStyle = rgbaOf(P.t.kept, 0.15);
    c.beginPath(); c.moveTo(x + RETICLE.glow, y); c.arc(x, y, RETICLE.glow, 0, TAU); c.fill();
    c.restore();
  } else {
    c.fillStyle = rgbaOf(P.t.kept, 0.2);
    c.beginPath(); c.moveTo(x + RETICLE.halo, y); c.arc(x, y, RETICLE.halo, 0, TAU); c.fill();
  }
  if (bead || S.f[hot]! & DIAMOND) drawBead(c, P, hot, x, y, r);
  else { c.fillStyle = (P.dark && S.f[hot]! & HELD ? P.held : P).fills[S.c[hot]! * ALPHAS + ALPHAS - 1]!; c.fillRect(x - r, y - r, 2 * r, 2 * r); }
  // The ring and its ticks.
  c.strokeStyle = P.t.kept;
  c.lineWidth = RETICLE.width;
  c.beginPath(); c.moveTo(x + R, y); c.arc(x, y, R, 0, TAU); c.stroke();
  c.lineWidth = 1;
  c.beginPath();
  const a = R + RETICLE.gap, b = a + RETICLE.tick;
  c.moveTo(x, y - a); c.lineTo(x, y - b); c.moveTo(x + a, y); c.lineTo(x + b, y);
  c.moveTo(x, y + a); c.lineTo(x, y + b); c.moveTo(x - a, y); c.lineTo(x - b, y);
  c.stroke();
  // The leader, from the ring to the card's nearest corner.
  const card = cardFor(t.seq, hot);
  if (card) {
    const dx = card.cornerX - x, dy = card.cornerY - y, d = Math.hypot(dx, dy);
    if (d > R + 2) {
      c.strokeStyle = rgbaOf(P.t.kept, 0.9);
      c.beginPath(); c.moveTo(x + (dx / d) * (R + 0.65), y + (dy / d) * (R + 0.65)); c.lineTo(card.cornerX, card.cornerY); c.stroke();
    }
  }
  if (!cross || !t.clock) return;
  // The crosshair, drafted square: down to the floor, along the ruler to the grain's true start (a heap
  // pours a grain beside its time, and the fisheye moves it further), and down that graduation; its
  // reading beside it.
  const k = t.clock, floor = t.fieldY + t.fieldH, tx = Math.round(xOf(k, t.at[hot]!)) + 0.5, foot = floor + RULE.year + 1;
  const sx = Math.round(x) + 0.5, jog = floor + CROSS_JOG + 0.5;
  const { left, top, w, h } = tag!;
  c.strokeStyle = rgbaOf(P.t.kept, 0.75);
  c.beginPath();
  c.moveTo(sx, Math.min(y + b, jog)); c.lineTo(sx, jog); c.lineTo(tx, jog); c.lineTo(tx, foot);
  if (t.mode === 'plate') {
    // To the cost scale, as far as this canvas reaches (the view draws on past it).
    const to = Math.min(lx + LOUPE_W, k.x1 + PLATE_SCALE_GAP), hy = Math.round(y) + 0.5;
    if (to > x + b) { c.moveTo(x + b, hy); c.lineTo(to, hy); }
  }
  c.stroke();
  const text = reading.text;
  c.save();
  c.font = `${STAMP_PX}px ${STAMP}`;
  (c as { letterSpacing?: string }).letterSpacing = `${STAMP_TRACK}px`;
  c.fillStyle = P.t.raised;
  c.fillRect(left, top, w, h);
  c.strokeStyle = P.t.kept;
  c.strokeRect(left + 0.5, top + 0.5, w - 1, h - 1);
  c.fillStyle = P.t.ink;
  c.textAlign = 'left';
  c.textBaseline = 'alphabetic';
  c.fillText(text, left + READING.pad, top + h - READING.under);
  c.restore();
}
let reading = { seq: -1, i: -1, text: '', w: 0 };
/**
 * Where the crosshair's reading stands at the ruler for grain `i` under the loupe at `lx`: its tag's left
 * and top and its size (table px). Right of the grain's graduation, as the ruler's own names stand; left of
 * it near the loupe canvas's right edge.
 */
export function readingAt(t: Targets, i: number, lx: number): { left: number; top: number; w: number; h: number } {
  const k = t.clock!, floor = t.fieldY + t.fieldH, tx = Math.round(xOf(k, t.at[i]!)) + 0.5;
  // The reading changes with the grain, not the move: kept for the grain, its width counted (lib/type.ts), never measured.
  if (reading.seq !== t.seq || reading.i !== i) { const text = readingOf(k, t.at[i]!); reading = { seq: t.seq, i, text, w: Math.ceil(stampWidth(text)) }; }
  const w = reading.w + 2 * READING.pad, h = READING.h, top = floor + READING.top;
  return { left: Math.round(tx + 3 + w > lx + LOUPE_W - 2 ? tx - 3 - w : tx + 3), top, w, h };
}

/**
 * The ground the reading of grain `i` stands on, as [left, right] (table px): `READING.clear` px round its tag,
 * widened over any ruler name it would touch, so the name is hidden whole and never cut to a letter beside the
 * tag. The names are the view's, counted in lib/table.ts (`clock.names`), each from its graduation and
 * `RULE.inset` in, and 1 px round.
 */
export function groundOfReading(t: Targets, i: number, lx: number): [number, number] {
  const at = readingAt(t, i, lx), names = t.clock?.names;
  let k0 = at.left - READING.clear, k1 = at.left + at.w + READING.clear;
  if (names) {
    for (let j = 0; j < names.length; j += 2) {
      const n0 = Math.floor(names[j]! + RULE.inset) - 1, n1 = Math.ceil(names[j]! + RULE.inset + names[j + 1]!) + 1;
      if (n1 > k0 && n0 < k1) { k0 = Math.min(k0, n0); k1 = Math.max(k1, n1); }
    }
  }
  return [k0, k1];
}

/**
 * The reading's ground, laid under the light, the ring and the hairline: the floor as it reads (`P.floor`: the
 * bath by Night, the concrete at its aggregate's mean by Day), from just under the ruler's minor graduations.
 * Painted here, not hidden in the view, so a pointer move restyles nothing.
 */
function readingGround(c: C, P: Paint, t: Targets, hot: number, lx: number): { left: number; top: number; w: number; h: number } {
  const at = readingAt(t, hot, lx), [k0, k1] = groundOfReading(t, hot, lx), e = READING.clear;
  c.fillStyle = P.floor;
  c.fillRect(k0, at.top - e, k1 - k0, at.h + 2 * e);
  return at;
}

/** The crosshair's jog along the ruler runs this far under the floor line. */
export const CROSS_JOG = 2;
/** On the plate the crosshair's hairline stops this far past the field's right edge, where the cost scale stands. */
export const PLATE_SCALE_GAP = 2;

/** The hovered grain's swarm, lit: on the plate its comb, at a normal count its thread in hops, dense its strand. */
function paintSwarm(c: C, P: Paint, t: Targets, hot: number, g: Glass, scale: number) {
  const k = t.strandOf[hot]!;
  if (t.mode === 'plate') drawTethers(c, P.combLit, t, 1, hot, g.fx, g.m);
  else if (k >= 0 && t.beads) litStrand(c, P, t, k, scale, g.on ? g.fx : 0, g.on ? g.m : 1);
  // Past a normal count the threads are drawn at rest: the hovered one is drawn again, lit.
  else if (k >= 0) drawStrands(c, P, t, (q) => q === k, P.combLit, g.on ? g.fx : 0, g.on ? g.m : 1);
}

let reachMemo = { seq: -1, hot: -1, x0: 0, x1: 0 };
/** How far the hovered grain's lit swarm reaches across the table at rest (its comb, its thread), and the grain itself. */
export function swarmReach(t: Targets, hot: number): [number, number] {
  if (reachMemo.seq === t.seq && reachMemo.hot === hot) return [reachMemo.x0, reachMemo.x1];
  let x0 = t.x[hot]!, x1 = x0;
  const take = (i: number) => { if (t.x[i]! < x0) x0 = t.x[i]!; if (t.x[i]! > x1) x1 = t.x[i]!; };
  const k = t.strandOf[hot]!;
  if (t.mode === 'plate') {
    const root = t.parentOf[hot]! >= 0 ? t.parentOf[hot]! : hot;
    take(root);
    for (let i = 0; i < t.n; i++) if (t.parentOf[i] === root && !(t.f[i]! & HELD) && t.f[i]! & FIELD) take(i);
  } else if (k >= 0) for (let j = t.strandStart[k]!; j < t.strandStart[k + 1]!; j++) take(t.strand[j]!);
  reachMemo = { seq: t.seq, hot, x0, x1 };
  return [x0, x1];
}
/** Whether the hovered grain's ring and lit swarm fit the loupe's canvas standing at lx (a bead's reach and a ring to spare). */
export function fitsLoupe(t: Targets, hot: number, lx: number): boolean {
  const [x0, x1] = swarmReach(t, hot);
  return x0 - 16 >= lx && x1 + 16 <= lx + LOUPE_W;
}

/**
 * The loupe's own canvas (see above): the loupe, the hovered grain's ring and lit swarm,
 * and under the slab what the fly layer shows there. Every move redraws it whole; it asks
 * for frames only while the loupe eases in or out. Drawn in table coordinates, shifted by lx.
 */
export function drawLoupe(c: C, args: any[], frame: Frame): boolean {
  const [seq, still, px, py, lx, selId, hotId, down] = args as [number, boolean, number, number, number, string, string, boolean];
  const fresh = seq !== followedSeq;
  const t = follow(seq, still, frame.time);
  if (fresh && argsOnly(frame)) { lens.key = ''; return true; }
  step(frame.time);
  if (!t) return false;
  const moving = S.awakeN > 0 || wiresAwake() || morphing(frame.time);
  // The loupe's strength eases on a critically damped spring (none under reduced motion). Its glass
  // waits for everything to rest; while only the fins still bow or the strata still morph (the grains
  // have landed) and the pointer is over the band, it asks for frames, so it opens when they rest.
  const lensOn = !moving && !down && px >= 0 && inBand(t, px, py);
  const settling = moving && S.awakeN === 0 && !down && px >= 0 && inBand(t, px, py);
  const want = lensOn ? 1 : 0;
  const dt = lens.time < 0 ? 0 : Math.max(0, Math.min(0.1, (frame.time - lens.time) / 1000));
  lens.time = frame.time;
  if (still) { lens.loupe = want; lens.v = 0; }
  else {
    const d0 = lens.loupe - want, c0 = lens.v + LOUPE_OMEGA * d0, p = d0 + c0 * dt, e = Math.exp(-LOUPE_OMEGA * dt);
    lens.loupe = want + p * e; lens.v = (c0 - LOUPE_OMEGA * p) * e;
    if (Math.abs(lens.loupe - want) < 0.01 && Math.abs(lens.v) < 0.1) { lens.loupe = want; lens.v = 0; }
  }
  if (lensOn) lens.at = px;
  lens.easing = lens.loupe !== want;
  // The hovered grain by the card's own rule (sources.ts: any grain once none flies), so a card never
  // stands without its ring and leader: not by whether the fins have stopped bowing.
  const hot = S.awakeN > 0 || down ? -1 : pick(t, px, py);
  seen.hot = hot;
  const key = `${t.seq}|${px}|${py}|${lx}|${down}|${selId}|${hotId}|${hot}|${lens.loupe.toFixed(3)}`;
  if (!lens.easing && key === lens.key && !frame.causes.some((k) => k === 'mount' || k === 'size' || k === 'style')) return settling;
  lens.key = key;
  seen.loupeRenders++;
  c.globalCompositeOperation = 'source-over';
  c.clearRect(0, 0, frame.width, frame.height);
  const g = glassOf(t, still);
  if (!g.on && hot < 0) return lens.easing || settling;
  const P = paint(schemeOf(c), p3Of(c));
  c.save();
  c.translate(-lx, 0);
  if (g.on) paintGlass(c, P, t, g, still, frame.scale);
  const sel = indexOf(t, selId), rowHot = indexOf(t, hotId);
  const selStrand = sel >= 0 && sel < t.n ? t.strandOf[sel]! : -1, hotStrand = hot >= 0 ? t.strandOf[hot]! : -1;
  const selLit = selStrand >= 0 && t.beads && t.mode !== 'plate' && S.awakeN === 0;
  // The selected swarm, seen through the slab (the fly layer draws it everywhere else).
  if (g.slab && selLit && selStrand !== hotStrand) { c.save(); clipTo(c, g.x0, g.y0, g.x1, g.y1); litStrand(c, P, t, selStrand, frame.scale, g.fx, g.m); c.restore(); }
  if (hot >= 0) {
    // Its swarm here, whole; or only under the slab when the fly layer draws the rest (it spills
    // past this canvas, or it is the selected swarm, which the fly layer already lights).
    const shared = !fitsLoupe(t, hot, lx) || (selLit && selStrand === hotStrand);
    if (!shared) paintSwarm(c, P, t, hot, g, frame.scale);
    else if (g.slab) { c.save(); clipTo(c, g.x0, g.y0, g.x1, g.y1); paintSwarm(c, P, t, hot, g, frame.scale); c.restore(); }
    // Then the reticle and its ink ring (in the dense loupe, round the one revealed bead the pick chose,
    // at that bead's drawn size).
    const cross = g.on && !(S.f[hot]! & HELD) && (t.mode === 'when' || t.mode === 'plate');
    if (revealing(t) && g.on) {
      const [hx, hy, hr] = shownAt(t, hot, px, py);
      reticle(c, P, t, hot, hx, hy, hr, true, lx, cross);
      ring(c, hot, hx, P.t.ink, GAP_HOVER, hy, hr, true);
    } else {
      reticle(c, P, t, hot, seenX(g, hot), S.y[hot]!, S.r[hot]!, isBead(hot), lx, cross);
      ring(c, hot, seenX(g, hot), P.t.ink);
    }
  }
  if (g.slab) {
    // What the fly layer rings under the slab: a hovered row's grain, the selected grain (at its rest point, undistorted).
    c.save();
    clipTo(c, g.x0, g.y0, g.x1, g.y1);
    if (rowHot >= 0 && rowHot !== hot && !S.isAwake[rowHot]) marked(c, P, t, rowHot, P.t.ink, GAP_HOVER, false, g);
    if (sel >= 0 && t.mode === 'plate' && t.beads && hot < 0) drawTethers(c, P.combLit, t, 1, sel);
    if (sel >= 0 && sel < t.n) marked(c, P, t, sel, P.t.kept, GAP_KEPT, true, g);
    c.restore();
  }
  c.restore();
  return lens.easing || settling;
}

/** A grain ringed: a merged one surfaces as a bead just above its strata's crest to carry it; `rest`, at its rest point. */
function marked(c: C, P: Paint, t: Targets, i: number, style: string, gap: number, rest: boolean, g: Glass) {
  // Under the dense loupe's slab a grain it reveals is ringed where it shows it, as a bead.
  const shown = g.slab && revealing(t) ? revealedAt(t, i, g.fx) : null;
  if (shown) { ring(c, i, shown[0], style, gap, shown[1], shown[2], true); return; }
  const up = surfaced(t, i);
  if (up) { drawBead(c, P, i, up[0], up[1], up[2]); ring(c, i, up[0], style, gap, up[1], up[2], true); }
  else if (rest) ring(c, i, S.tx[i]!, style, gap, S.ty[i]!);
  else ring(c, i, seenX(g, i), style, gap);
}

export function drawFly(c: C, args: any[], frame: Frame): boolean {
  const [seq, still, px, py, down, bx, selId, hotId, ghost, openId, hovering] = args as [number, boolean, number, number, boolean, number, string, string, number, string, boolean | undefined];
  const fresh = seq !== followedSeq;
  const t = follow(seq, still, frame.time);
  if (fresh && argsOnly(frame)) { flyLast.key = ''; return true; }
  step(frame.time);
  budget(frame);
  if (!t) return false;
  const shaping = morphing(frame.time);
  const moving = S.awakeN > 0 || wiresAwake() || shaping;
  // Paint once a frame: while grains move or the strata morph, an args draw waits for the frame's
  // (which reads the newest arguments): the frame draw comes first in a frame.
  if (moving && argsOnly(frame)) return true;

  // The view hands the pointer here only for a brush, or for a hovered swarm that spills past the
  // loupe's canvas (the card's source says so): then its lit swarm is drawn here outside the slab.
  const hot = moving || down || px < 0 ? -1 : pick(t, px, py);
  const spill = hot >= 0;
  const g = spill ? glassOf(t, still) : NO_GLASS;
  const key = `${t.seq}|${down}|${down ? `${px}|${py}` : ''}|${bx}|${selId}|${hotId}|${ghost}|${openId}|${hovering === true}|${spill ? `${hot}|${px}|${g.m.toFixed(3)}` : ''}`;
  // Once more after motion ends, so nothing that flew (or morphed) is left on the layer.
  if (!moving && !flyLast.motion && key === flyLast.key && !frame.causes.some((k) => k === 'mount' || k === 'size' || k === 'style')) { seen.flyIdle++; return false; }
  flyLast.key = key;
  flyLast.motion = moving;
  seen.flyRenders++;

  const dark = schemeOf(c);
  const P = paint(dark, p3Of(c));
  c.globalCompositeOperation = 'source-over';
  c.clearRect(0, 0, frame.width, frame.height);
  // The strata while they morph (at rest they are in the still bitmap).
  if (shaping) for (const body of bodiesAt(frame.time)) drawStrata(c, P, body, frame.scale, false);
  // The wires run the stage's height (the answer's, not the bitmap's: Exact can report a stale box).
  drawScreens(c, P, t, t.stageH || frame.height);

  if (S.awakeN > 0) {
    const { awake, awakeN } = S;
    // Streaks: each flying grain trails its last 80 ms, 1 px, its tint at 35%. A swarm streaks once,
    // behind its first grain; the rest ride the thread as beads.
    const many = shedsByCount(awakeN);
    if (shed < 2 && !still && !many) {
      c.lineWidth = 1;
      for (let col = 0; col < COLOURS; col++) {
        c.strokeStyle = P.streak[col]!;
        c.beginPath();
        let any = false;
        for (let k = 0; k < awakeN; k++) {
          const i = awake[k]!;
          if (S.c[i] !== col || S.a[i]! < 0.1 || threaded(t, i)) continue;
          const vx = S.vx[i]!, vy = S.vy[i]!, sp = Math.abs(vx) + Math.abs(vy);
          if (sp < 60) continue;
          const k8 = Math.min(0.08, 48 / sp);
          c.moveTo(S.x[i]!, S.y[i]!); c.lineTo(S.x[i]! - vx * k8, S.y[i]! - vy * k8);
          any = true;
        }
        if (any) c.stroke();
      }
    }
    c.globalCompositeOperation = dark ? 'lighter' : 'source-over';
    if (t.mode === 'plate' && shed < 3 && !many) drawTrails(c, P, t, awake, awakeN);
    c.globalCompositeOperation = 'source-over';
    if (t.strandStart.length > 1 && !many) drawStrands(c, P, t, (k) => !strandAsleep(t, k), P.thread);
    drawGrains(c, P, awake, awakeN, frame.scale, 0, 1, false, fades(t), many, !many, true);
    c.globalCompositeOperation = 'source-over';
  } else shed = 0;

  // The selected row's swarm is lit: its thread, its beads over it (on the plate the comb instead).
  // Under the loupe's slab the loupe's canvas draws it again, seen through the loupe.
  const sel = indexOf(t, selId);
  const selStrand = sel >= 0 && sel < t.n ? t.strandOf[sel]! : -1;
  if (selStrand >= 0 && t.beads && t.mode !== 'plate' && S.awakeN === 0) litStrand(c, P, t, selStrand, frame.scale);
  if (spill) { c.save(); if (g.slab) clipOutside(c, g, frame.width, frame.height); paintSwarm(c, P, t, hot, g, frame.scale); c.restore(); }
  // A row under the pointer rings its grain; the selected row's grain carries a kept ring, at once.
  const rowHot = indexOf(t, hotId);
  if (rowHot >= 0 && !S.isAwake[rowHot]) marked(c, P, t, rowHot, P.t.ink, GAP_HOVER, false, NO_GLASS);
  // At a normal count the plate's combs are drawn only for the hovered swarm, and the selected one.
  if (sel >= 0 && t.mode === 'plate' && t.beads && hovering !== true) drawTethers(c, P.combLit, t, 1, sel);
  // The keys' ring sits on the selected grain's rest point, undistorted, at once.
  if (sel >= 0 && sel < t.n) marked(c, P, t, sel, P.t.kept, GAP_KEPT, true, NO_GLASS);
  const open = indexOf(t, openId);
  if (open >= 0 && open < t.n) marked(c, P, t, open, P.t.kept, GAP_KEPT, true, NO_GLASS);

  // The brush: two dams, the kept wash between, snapped to the ruler's minor unit.
  if (down && bx >= 0 && px >= 0 && t.clock) {
    const span = snapSpan(t.clock, bx, px);
    const y0 = t.fieldY - 2, y1 = t.fieldY + t.fieldH + 20;
    c.fillStyle = P.wash;
    c.fillRect(span.x0, y0, span.x1 - span.x0, y1 - y0);
    c.fillStyle = P.t.ink;
    c.fillRect(Math.round(span.x0) - 0.75, y0, 1.5, y1 - y0);
    c.fillRect(Math.round(span.x1) - 0.75, y0, 1.5, y1 - y0);
  }

  // Ghost arcs: hovering a bay (or focusing its lift) shows where up to 200 of its catch would land, and how many.
  if (ghost >= 0 && t.clock && S.awakeN === 0 && t.mode !== 'spine') drawGhosts(c, P, t, ghost);

  flyLast.drew = true;
  return moving;
}

/**
 * Ghost arcs (Note 8): hovering a bay (or focusing its lift) shows where a sample
 * of up to 200 of its catch would truly go were it lifted (lib/field/ghosts.ts
 * decides every landing and curve, once per answer and bay). Gossamer: 0.75 px in
 * each grain's ore, one smooth grade from faint at the crest to strongest at the
 * landing, a crowd sharing its ink; a small open ring where each lands; a count
 * at each destination. The pieces are bucketed by ore and ink step, so a pointer
 * move inside a bay costs a few dozen strokes over precomputed curves.
 */
function drawGhosts(c: C, P: Paint, t: Targets, bay: number) {
  const g = ghostsOf(t, bay);
  seen.ghosts = ghostSummary(g);
  if (g.n === 0) return;
  const s = ghostStrokes(t, g, COLOURS, P.dark), seg = s.seg;
  c.save();
  // On paper the arcs are ink in each lab's ore; on obsidian they are light (R6): each lab's lit tint,
  // the jewels' rim, added (`lighter`), the crowd's sum held under the same cap by its darker share.
  c.globalCompositeOperation = P.dark ? 'lighter' : 'source-over';
  const inks = P.dark ? P.tint : P.ore;
  // On the compartments an arc passes behind a column it cannot clear (a dense one fills the band to its
  // top): drawn above the kept grains and in the gaps between columns, never over them (R2).
  const behind = t.mode !== 'when' && t.mode !== 'plate' && t.sky !== null;
  if (behind) { c.save(); c.beginPath(); traceOpen(c, t); c.clip(); }
  c.lineWidth = 0.75;
  c.lineCap = 'butt';
  const arcTop = P.dark ? 0.5 : 0.42;
  const inkOf = (b: number) => rgbaOf(inks[Math.floor(b / ARC_LEVELS)]!, Math.round((((b % ARC_LEVELS) + 1) / ARC_LEVELS) * arcTop * 1000) / 1000);
  // Construction lines: dashed hairlines, each piece starting on a whole period (ghosts.ts, DASH).
  c.setLineDash(DASH as unknown as number[]);
  for (let b = 0; b < COLOURS * ARC_LEVELS; b++) {
    const j0 = s.arcStart[b]!, j1 = s.arcStart[b + 1]!;
    if (j0 === j1) continue;
    c.strokeStyle = inkOf(b);
    c.beginPath();
    for (let j = j0; j < j1; j++) {
      const o = s.arcAt[j]! * 8;
      c.moveTo(seg[o]!, seg[o + 1]!);
      c.bezierCurveTo(seg[o + 2]!, seg[o + 3]!, seg[o + 4]!, seg[o + 5]!, seg[o + 6]!, seg[o + 7]!);
    }
    c.stroke();
  }
  c.setLineDash([]);
  // A tick across each arc at its apex, as a draughtsman marks a curve's vertex.
  for (let b = 0; b < COLOURS * ARC_LEVELS; b++) {
    const j0 = s.apexStart[b]!, j1 = s.apexStart[b + 1]!;
    if (j0 === j1) continue;
    c.strokeStyle = inkOf(b);
    c.beginPath();
    for (let j = j0; j < j1; j++) {
      const q = s.apexAt[j]!, x = s.apex[q * 2]!, y = s.apex[q * 2 + 1]!;
      c.moveTo(x, y - APEX_TICK / 2); c.lineTo(x, y + APEX_TICK / 2);
    }
    c.stroke();
  }
  if (behind) c.restore();
  // Where each lands: a small ghost bead, an open ring in its ore (fainter the older past an edge).
  c.lineWidth = 0.9;
  const ringTop = P.dark ? 0.9 : 0.8;
  for (let b = 0; b < COLOURS * RING_LEVELS; b++) {
    const j0 = s.ringStart[b]!, j1 = s.ringStart[b + 1]!;
    if (j0 === j1) continue;
    c.strokeStyle = rgbaOf(inks[Math.floor(b / RING_LEVELS)]!, Math.round((((b % RING_LEVELS) + 1) / RING_LEVELS) * ringTop * 1000) / 1000);
    c.beginPath();
    for (let j = j0; j < j1; j++) {
      const q = s.ringAt[j]!, x = g.bx[q]!, y = g.by[q]!, r = g.br[q]!;
      c.moveTo(x + r, y); c.arc(x, y, r, 0, TAU);
    }
    c.stroke();
  }
  c.globalCompositeOperation = 'source-over';
  drawGhostLabels(c, P, g);
  c.restore();
}

/**
 * Where a ghost arc may show over the compartments: everything above the kept grains' surface (a
 * slit narrower than OPEN_SLIT inside a column closed), the gaps between columns open to the floor.
 */
export function traceOpen(c: C, t: Targets): void {
  const sky = t.sky!, W = t.width, H = (t.stageH || t.height) + 40, floor = t.fieldY + t.fieldH, n = sky.top.length;
  const topAt = (k: number) => {
    let top = Infinity;
    for (let d = -OPEN_SLIT; d <= OPEN_SLIT; d++) if (k + d >= 0 && k + d < n) top = Math.min(top, sky.top[k + d]!);
    return top < floor - 0.5 ? top - 0.5 : H;
  };
  c.moveTo(-10, -10); c.lineTo(W + 10, -10); c.lineTo(W + 10, H); c.lineTo(sky.x0 + n, H);
  for (let k = n - 1; k >= 0; k--) c.lineTo(sky.x0 + k, topAt(k));
  c.lineTo(sky.x0, H); c.lineTo(-10, H); c.lineTo(-10, -10);
}
const OPEN_SLIT = 2;

/** A merged grain surfaced: where it shows as a bead, just above its strata's crest, to carry a ring. */
function surfaced(t: Targets, i: number): [number, number, number] | null {
  if (!(t.f[i]! & MERGED)) return null;
  const held = (t.f[i]! & HELD) !== 0;
  const body = held ? t.strata.find((s) => s.bay === t.bay[i]) : t.strata.find((s) => s.key === 'pan');
  if (!body) return null;
  const r = (BEADS[t.size[i]! & 3]! * (held ? BAY_JEWEL_SCALE : 1)) / 2;
  if (body.side === 1) return [body.base - crestAt(body, t.y[i]!) - r - 2, t.y[i]!, r];
  return [t.x[i]!, body.base - crestAt(body, t.x[i]!) - r - 2, r];
}

/** One bead, as the field draws a jewel: its ore, a hairline rim (hollow when unpriced, a diamond for a sub-agent). */
function drawBead(c: C, P: Paint, i: number, x: number, y: number, r: number) {
  const col = S.c[i]!, f = S.f[i]!, Q = P.dark && f & HELD ? P.held : P;
  const shape = (o: number) => {
    c.beginPath();
    if (f & DIAMOND) { const d = r * 1.2; c.moveTo(x + o, y + o - d); c.lineTo(x + o + d, y + o); c.lineTo(x + o, y + o + d); c.lineTo(x + o - d, y + o); c.lineTo(x + o, y + o - d); }
    else { c.moveTo(x + o + r, y + o); c.arc(x + o, y + o, r, 0, TAU); }
  };
  // Surfaced from its strata to carry a ring, a kept stone casts by Day as it does at rest.
  if (P.cast !== '' && !(f & HELD)) { shape(1); if (f & HOLLOW) { c.strokeStyle = P.cast; c.lineWidth = 1; c.stroke(); } else { c.fillStyle = P.cast; c.fill(); } }
  shape(0);
  if (!(f & HOLLOW)) { c.fillStyle = Q.fills[col * ALPHAS + ALPHAS - 1]!; c.fill(); }
  c.lineWidth = f & HOLLOW ? 1 : Q.rimW;
  c.strokeStyle = f & HOLLOW ? Q.ore[col]! : Q.rims[col * ALPHAS + ALPHAS - 1]!;
  c.stroke();
}

/** How far past the reveal's window its glass and what it clips reach at each end. */
const REVEAL_SOFT = 18;
let jewelsIn = new Int32Array(0);

/**
 * The dense pan's loupe: a pane of glass over the horizon. Under it the horizon gives way to every
 * real grain of its span as one of the instrument's beads (a circle, a diamond for a sub-agent,
 * hollow when unpriced) on offset rows (lens.ts `reveal`, the layout the pick reads too); the
 * horizon's own crest runs on through it as a faint hairline, magnified as the beads are, so the
 * smoothed ridge can be read against the real columns; the jewels floating in its span stay crisp
 * over it. Its frame is the slab's, drafted: a structural edge held at its corners by pyrite brackets.
 */
function drawReveal(c: C, P: Paint, t: Targets, fx: number, strength: number, scale: number) {
  const m = magnification(t), r = reveal(t, fx, m);
  const y0 = t.fieldY - 2, y1 = t.fieldY + t.fieldH, h = y1 - y0;
  c.save();
  c.globalAlpha = Math.min(1, strength * 1.3);
  // The pane: the page over the window, the horizon under it given way.
  c.fillStyle = P.t.page;
  c.fillRect(r.x0, y0, r.x1 - r.x0, h);
  // The beads, one path a lab and shape.
  for (let col = 0; col < COLOURS; col++) {
    for (let shape = 0; shape < 4; shape++) {
      const diamond = (shape & 1) === 1, hollow = (shape & 2) === 2;
      c.beginPath();
      let any = false;
      for (let q = 0; q < r.n; q++) {
        const i = r.i[q]!, f = S.f[i]!;
        if (S.c[i] !== col || Boolean(f & DIAMOND) !== diamond || Boolean(f & HOLLOW) !== hollow) continue;
        const x = r.x[q]!, y = r.y[q]!, s = r.r[q]!;
        if (diamond) { const d = s * 1.2; c.moveTo(x, y - d); c.lineTo(x + d, y); c.lineTo(x, y + d); c.lineTo(x - d, y); c.lineTo(x, y - d); }
        else { c.moveTo(x + s, y); c.arc(x, y, s, 0, TAU); }
        any = true;
      }
      if (!any) continue;
      if (!hollow) { c.fillStyle = P.fills[col * ALPHAS + ALPHAS - 1]!; c.fill(); }
      // A rim only where a bead is big enough to carry one; under 3 px a rim would only blur it.
      if (hollow || r.pitch >= 3) {
        c.lineWidth = hollow ? (r.pitch >= 3 ? 1 : 0.6) : 0.6;
        c.strokeStyle = hollow ? P.ore[col]! : P.rims[col * ALPHAS + ALPHAS - 1]!;
        c.stroke();
      }
    }
  }
  // A failed conversation's bead carries its notch here too, where the beads are big enough to show one.
  if (r.r.length > 0) {
    c.beginPath();
    let any = false;
    for (let q = 0; q < r.n; q++) {
      const i = r.i[q]!;
      if (!(S.f[i]! & ERRORED) || r.r[q]! < NOTCH_MIN) continue;
      notch(c, r.x[q]!, r.y[q]!, r.r[q]!, (S.f[i]! & DIAMOND) !== 0);
      any = true;
    }
    if (any) { c.strokeStyle = P.t.page; c.lineWidth = NOTCH_W; c.lineCap = 'butt'; c.stroke(); }
  }
  // The horizon's crest through the pane, magnified as the beads are: a faint hairline.
  const pan = t.strata.find((s) => s.key === 'pan');
  if (pan) {
    c.beginPath();
    for (let x = r.x0; x <= r.x1 + 0.01; x += 2) {
      const y = pan.base - crestAt(pan, fx + (x - fx) / m);
      if (x === r.x0) c.moveTo(x, y); else c.lineTo(x, y);
    }
    c.strokeStyle = rgbaOf(P.t.ink, P.dark ? 0.32 : 0.38);
    c.lineWidth = 0.75;
    c.stroke();
  }
  // The pane's frame, drafted as the slab's is.
  glassFrame(c, P, r.x0, y0, r.x1, y1);
  // The jewels floating over the pane's span stay as they are outside it: crisp, at full ore, lit.
  if (jewelsIn.length < t.n) jewelsIn = new Int32Array(t.n);
  let nj = 0;
  if (t.grid) eachIn(t.grid, r.x0 - 8, t.fieldY - 8, r.x1 + 8, y1, (i) => { if ((S.f[i]! & (JEWEL | FIELD | HELD)) === (JEWEL | FIELD) && !(S.f[i]! & MERGED)) jewelsIn[nj++] = i; });
  if (nj > 0) {
    c.globalAlpha = 1;
    if (P.dark) for (let k = 0; k < nj; k++) halo(c, P, jewelsIn[k]!);
    drawGrains(c, P, jewelsIn, nj, scale);
  }
  c.restore();
}

/** Per flying grain, its ink: a merged grain dissolves into its strata over its last 24 px and emerges from them over its first. */
export const DISSOLVE = 24;
let fade = new Float32Array(0);
function fades(t: Targets, all = false): Float32Array {
  if (fade.length < t.n) fade = new Float32Array(t.n);
  const prev = targetsFor(S.prevSeq);
  const one = (i: number) => {
    let v = 1;
    if (S.f[i]! & MERGED) v = Math.min(1, Math.hypot(S.x[i]! - S.tx[i]!, S.y[i]! - S.ty[i]!) / DISSOLVE);
    if (prev && prev !== t && i < prev.n && prev.f[i]! & MERGED) v *= Math.min(1, Math.hypot(S.x[i]! - prev.x[i]!, S.y[i]! - prev.y[i]!) / DISSOLVE);
    fade[i] = v;
  };
  if (all) for (let i = 0; i < t.n; i++) { if (S.isAwake[i]) one(i); else fade[i] = S.f[i]! & MERGED ? 0 : 1; }
  else for (let k = 0; k < S.awakeN; k++) one(S.awake[k]!);
  return fade;
}

// ---- The narrow strip: one layer ---------------------------------------------------------

const stripLast = { key: '' };
let all = new Int32Array(0);

export function drawStrip(c: C, args: any[], frame: Frame): boolean {
  const [seq, still, px, down, bx, selId] = args as [number, boolean, number, boolean, number, string];
  const fresh = seq !== followedSeq;
  const t = follow(seq, still, frame.time);
  if (fresh && argsOnly(frame)) { stripLast.key = ''; return true; }
  step(frame.time);
  if (!t) return false;
  const shaping = morphing(frame.time);
  const moving = S.awakeN > 0 || wiresAwake() || shaping;
  if (moving && argsOnly(frame)) return true;
  const key = `${t.seq}|${px}|${down}|${bx}|${selId}`;
  if (!moving && key === stripLast.key && !frame.causes.some((k) => k === 'mount' || k === 'size' || k === 'style')) return false;
  stripLast.key = key;
  const dark = schemeOf(c);
  const P = paint(dark, p3Of(c));
  c.globalCompositeOperation = 'source-over';
  c.clearRect(0, 0, frame.width, frame.height);
  drawRuler(c, P, t);
  for (const body of shaping ? bodiesAt(frame.time) : t.strata) drawStrata(c, P, body, frame.scale, !shaping);
  drawScreens(c, P, t, Math.min(frame.height, t.fieldY + t.fieldH + 4));
  if (all.length < t.n) all = new Int32Array(t.n);
  for (let i = 0; i < t.n; i++) all[i] = i;
  drawStrands(c, P, t, () => true, P.thread);
  drawGrains(c, P, all, t.n, frame.scale, 0, 1, !moving, t.horizon || S.awakeN > 0 ? fades(t, true) : null);
  c.globalCompositeOperation = 'source-over';
  const sel = indexOf(t, selId);
  if (sel >= 0 && sel < t.n) {
    const up = surfaced(t, sel);
    if (up) { drawBead(c, P, sel, up[0], up[1], up[2]); ring(c, sel, up[0], P.t.kept, GAP_KEPT, up[1], up[2], true); }
    else ring(c, sel, S.tx[sel]!, P.t.kept, GAP_KEPT, S.ty[sel]!);
  }
  if (down && bx >= 0 && px >= 0 && t.clock) {
    const span = snapSpan(t.clock, bx, px);
    c.fillStyle = P.wash;
    c.fillRect(span.x0, 0, span.x1 - span.x0, frame.height);
    c.fillStyle = P.t.ink;
    c.fillRect(span.x0 - 0.75, 0, 1.5, frame.height);
    c.fillRect(span.x1 - 0.75, 0, 1.5, frame.height);
  }
  return moving;
}

export function resetDraw() {
  followedSeq = -1; shed = 0; strikes = 0; lastFrame = -1;
  morph.active = false; morph.from = []; morph.to = []; morph.shown = []; morph.dirty = false; seen.ghosts = '';
  stillLast.seq = -1; flyLast.key = ''; flyLast.motion = false; stripLast.key = '';
  lens.loupe = 0; lens.v = 0; lens.at = -1; lens.time = -1; lens.key = ''; lens.easing = false; reachMemo = { seq: -1, hot: -1, x0: 0, x1: 0 };
  reading = { seq: -1, i: -1, text: '', w: 0 };
  void landAll;
}
