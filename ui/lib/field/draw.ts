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
// the path's length), never a per-grain shadow, gradient or sprite. Grains
// are bucketed by shape, colour and alpha step (a counting sort per draw), so a
// frame sets at most a few dozen styles. Grains are drawn source-over in both
// schemes, so the ores stay distinct at 20,000 (multiply charred a dense heap to
// black and `lighter` burnt dark mode's peaks white); added light is kept for the
// capped glow, dark mode's trails and the streaks, at modest alpha.
// A draw returns true while anything moves; at rest nothing runs.
import type { Ctx2D, Frame } from '../../app.contract.d.ts';
import { ALPHAS, COLOURS, DARK_P3, darkFromInk, paint, type Paint } from './palette';
import { DIAMOND, ERRORED, FIELD, HELD, HOLLOW, JEWEL, MERGED, WEAVE, targetsFor, type Strata, type Targets } from './store';
import { NODES, S, followed, landAll, retarget, step, wires, wiresAwake } from './sim';
import { LOUPE_OMEGA, LOUPE_R, distort, inBand, magnification, pick, reveal, revealing, shownAt } from './lens';
import { snapSpan } from './clock';
import { eachIn } from './grid';
import { crestAt, drawStrata, lerpStrata } from './strata';
import { drawGhostLabels, ghostSummary, ghostsOf } from './ghosts';
import { BAY_JEWEL_SCALE, BEADS } from '../table';

type C = Ctx2D;

/** What the draws did, for the probe. */
export const seen = { draws: 0, stillWhole: 0, stillAdds: 0, flyRenders: 0, flyIdle: 0, shed: 0, hot: -1, loupe: 0, error: '', ghosts: '', morphs: 0 };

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

// ---- Grains ---------------------------------------------------------------------------

// square, diamond, hollow square, hollow diamond; then at a normal count, in the field:
// bead, bead diamond, hollow bead, hollow bead diamond (anti-aliased, with room between).
const SHAPES = 8;
const TAU = Math.PI * 2;
/** Beads are drawn at normal counts (Targets.beads); the plate's are translucent discs with a full rim. */
let beadMode = false, plateMode = false;
export function setBeads(on: boolean, plate: boolean) { beadMode = on; plateMode = plate; }
const KEYS = SHAPES * COLOURS * ALPHAS;
let order = new Int32Array(0), keyOf = new Int16Array(0);
const counts = new Int32Array(KEYS + 1), fillAt = new Int32Array(KEYS);

function room(n: number) {
  if (order.length < n) { order = new Int32Array(n); keyOf = new Int16Array(n); }
}

/**
 * Draw the grains in `pick` (count of them), bucketed. `fx`/`m`: a loupe at fx
 * of magnification m (m 1: none). `snap`: pixel-snap squares (at rest).
 */
function drawGrains(c: C, P: Paint, pick: Int32Array, count: number, scale: number, fx = 0, m = 1, snap = false, fade: Float32Array | null = null): number {
  room(count);
  counts.fill(0);
  const { x, y, r, a, f } = S;
  for (let k = 0; k < count; k++) {
    const i = pick[k]!, fl = f[i]!;
    // A merged grain is part of its strata at rest: drawn only in flight, dissolving as it lands.
    if (fl & MERGED && !fade) { keyOf[k] = -1; continue; }
    const step = Math.round(a[i]! * (fade ? fade[i]! : 1) * ALPHAS) - 1;
    if (step < 0) { keyOf[k] = -1; continue; }
    const shape = ((beadMode && fl & FIELD) || fl & JEWEL ? 4 : 0) + (fl & HOLLOW ? 2 : 0) + (fl & DIAMOND ? 1 : 0);
    const key = (shape * COLOURS + S.c[i]!) * ALPHAS + Math.min(ALPHAS - 1, step);
    keyOf[k] = key; counts[key + 1]!++;
  }
  for (let q = 0; q < KEYS; q++) { fillAt[q] = counts[q]!; counts[q + 1]! += counts[q]!; }
  let drawn = 0;
  for (let k = 0; k < count; k++) { const key = keyOf[k]!; if (key >= 0) { order[fillAt[key]!++] = pick[k]!; drawn++; } }
  const px = (v: number) => (snap ? Math.round(v * scale) / scale : v);
  for (let key = 0; key < KEYS; key++) {
    const from = counts[key]!, to = counts[key + 1]!;
    if (from === to) continue;
    const shape = Math.floor(key / (COLOURS * ALPHAS)), style = key % (COLOURS * ALPHAS);
    if (shape === 0) {
      c.fillStyle = P.fills[style]!;
      for (let k = from; k < to; k++) {
        const i = order[k]!, s = r[i]!, gx = m > 1 ? distort(x[i]!, fx, m) : x[i]!;
        c.fillRect(px(gx - s), px(y[i]! - s), 2 * s, 2 * s);
      }
    } else if (shape === 1) {
      // Diamonds: unclosed quads, one path a style; fill closes each.
      c.fillStyle = P.fills[style]!;
      c.beginPath();
      for (let k = from; k < to; k++) {
        const i = order[k]!, s = r[i]! * 1.25, gx = m > 1 ? distort(x[i]!, fx, m) : x[i]!, gy = y[i]!;
        c.moveTo(gx, gy - s); c.lineTo(gx + s, gy); c.lineTo(gx, gy + s); c.lineTo(gx - s, gy);
      }
      c.fill();
    } else if (shape === 2) {
      // Unpriced: hollow.
      c.strokeStyle = P.fills[style]!;
      c.lineWidth = 1;
      for (let k = from; k < to; k++) {
        const i = order[k]!, s = Math.max(1, r[i]!), gx = m > 1 ? distort(x[i]!, fx, m) : x[i]!;
        c.strokeRect(px(gx - s) + 0.5, px(y[i]! - s) + 0.5, 2 * s - 1, 2 * s - 1);
      }
    } else if (shape === 3) {
      c.strokeStyle = P.fills[style]!;
      c.lineWidth = 1;
      c.beginPath();
      for (let k = from; k < to; k++) {
        const i = order[k]!, s = Math.max(1, r[i]! * 1.25), gx = m > 1 ? distort(x[i]!, fx, m) : x[i]!, gy = y[i]!;
        c.moveTo(gx, gy - s); c.lineTo(gx + s, gy); c.lineTo(gx, gy + s); c.lineTo(gx - s, gy); c.lineTo(gx, gy - s);
      }
      c.stroke();
    } else {
      drawBeads(c, P, shape, style, from, to, fx, m);
    }
  }
  // An errored grain carries a 1x3 tick on top: a crack, never red.
  let ticked = false;
  for (let k = 0; k < count; k++) {
    const i = pick[k]!;
    if (!(f[i]! & ERRORED) || a[i]! < 0.3 || f[i]! & (HELD | MERGED)) continue;
    if (!ticked) { c.fillStyle = P.tick; ticked = true; }
    const gx = m > 1 ? distort(x[i]!, fx, m) : x[i]!;
    c.fillRect(px(gx) - 0.5, px(y[i]! - r[i]!) - 3.5, 1, 3);
  }
  return drawn;
}

/**
 * Beads: one path a style, circles (`arc`) or diamonds, filled, then a rim: a thin
 * darker one in light, the ore itself on the plate's translucent discs. Unpriced
 * beads are rims alone. Dark mode's glint is drawn after, by drawGlints.
 */
function drawBeads(c: C, P: Paint, shape: number, style: number, from: number, to: number, fx: number, m: number) {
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
  c.lineWidth = hollow || plateMode ? 1 : 0.75;
  c.strokeStyle = hollow || plateMode ? P.ore[colour]! : P.dark ? P.fills[style]! : P.rim;
  c.stroke();
}

/** Dark mode's 1 px glint on a stone's lit corner (the light is at the hopper, upper left). */
function drawGlints(c: C, P: Paint, pick: Int32Array, count: number, scale: number) {
  c.fillStyle = P.glint;
  const { x, y, r, f, a } = S;
  for (let k = 0; k < count; k++) {
    const i = pick[k]!;
    if (r[i]! < 1.5 || a[i]! < 0.8 || f[i]! & (HOLLOW | DIAMOND | MERGED) || (f[i]! & HELD && !(f[i]! & JEWEL))) continue;
    // On a round bead the glint sits inside its upper left, not at its box's corner.
    const off = (beadMode && f[i]! & FIELD) || f[i]! & JEWEL ? r[i]! * 0.45 : r[i]!;
    c.fillRect(Math.round((x[i]! - off) * scale) / scale, Math.round((y[i]! - off) * scale) / scale, 1, 1);
  }
}

/** The heaviest few glow (dark only): shadowBlur on a capped batch. Shed first. */
function drawGlow(c: C, P: Paint, t: Targets, only: Uint8Array | null, scale = 1) {
  // A handful of fills (one a colour), laid down as the lit ones land: never shed, or a jewel that
  // landed during a heavy flight would stay unlit until the next answer.
  // The heaviest kept, and every crest jewel of a bay: lit from within under ultraviolet.
  const lit: number[] = [];
  for (let k = 0; k < t.glow.length; k++) lit.push(t.glow[k]!);
  for (let i = 0; i < t.n; i++) if (t.f[i]! & JEWEL && t.f[i]! & HELD && t.a[i]! > 0.5) lit.push(i);
  if (lit.length === 0) return;
  c.save();
  c.globalCompositeOperation = 'lighter';
  c.globalAlpha = 0.35;
  // The replay scales a blur by the device scale itself.
  c.shadowBlur = 9;
  void scale;
  // One fill a colour: the halo is the shadow of a P3 core, so each colour casts it once.
  for (let col = 0; col < COLOURS; col++) {
    c.shadowColor = P.ore[col]!;
    c.fillStyle = DARK_P3[col]!;
    c.beginPath();
    let any = false;
    for (const i of lit) {
      if (S.c[i] !== col || S.isAwake[i] || (only && !only[i]) || S.f[i]! & MERGED) continue;
      const s = S.r[i]!;
      if ((beadMode && S.f[i]! & FIELD) || S.f[i]! & JEWEL) { c.moveTo(S.x[i]! + s * 0.92, S.y[i]!); c.arc(S.x[i]!, S.y[i]!, s * 0.92, 0, TAU); }
      else { c.moveTo(S.x[i]! - s, S.y[i]! - s); c.lineTo(S.x[i]! + s, S.y[i]! - s); c.lineTo(S.x[i]! + s, S.y[i]! + s); c.lineTo(S.x[i]! - s, S.y[i]! + s); }
      any = true;
    }
    if (any) c.fill();
  }
  c.restore();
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
  if (P.dark && m <= 1) drawGlints(c, P, path, path.length, scale);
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

// ---- Screens: the wire, drawn on the fly layer ---------------------------------------------

function drawScreens(c: C, P: Paint, height: number) {
  if (wires.size === 0) return;
  const T = P.t;
  const nodeY = (j: number) => (j / (NODES - 1)) * height;
  for (const w of wires.values()) {
    const s = w.screen, x = w.x, d = w.d;
    const bend = (y: number) => {
      const u = (y / height) * (NODES - 1), j = Math.min(NODES - 2, Math.max(0, Math.floor(u))), f = u - j;
      return d[j]! * (1 - f) + d[j + 1]! * f;
    };
    c.save();
    if (s.empty) c.globalAlpha = 0.55;
    // Turned over: the strip is reversed out of ink.
    const ink = s.negate ? T['ink.soft'] : T['ink.mute'];
    if (s.negate) {
      c.fillStyle = T['ink.soft'];
      c.beginPath();
      c.moveTo(x + d[0]!, 0);
      for (let j = 1; j < NODES; j++) c.lineTo(x + d[j]!, nodeY(j));
      for (let j = NODES - 1; j >= 0; j--) c.lineTo(x + 10 + d[j]!, nodeY(j));
      c.fill();
    }
    const weave = s.negate ? T.page : T['ink.faint'];
    // The rails.
    c.strokeStyle = s.empty ? T['ink.faint'] : ink;
    c.lineWidth = 1;
    if (s.draft || s.empty) c.setLineDash([3, 3]);
    c.beginPath();
    for (const off of [0.5, 9.5]) {
      c.moveTo(x + off + d[0]!, 0);
      for (let j = 1; j < NODES; j++) c.lineTo(x + off + d[j]!, nodeY(j));
    }
    c.stroke();
    c.setLineDash([]);
    if (s.empty) { c.restore(); continue; }
    const gap = s.spacing;
    c.strokeStyle = weave;
    c.fillStyle = weave;
    c.beginPath();
    switch (s.weave) {
      case WEAVE.words: // square weave
        for (let y = 2; y < height; y += gap) { const b = bend(y); c.moveTo(x + 1 + b, y + 0.5); c.lineTo(x + 9 + b, y + 0.5); }
        c.moveTo(x + 5 + d[0]!, 0);
        for (let j = 1; j < NODES; j++) c.lineTo(x + 5 + d[j]!, nodeY(j));
        break;
      case WEAVE.near: // riffles
        for (let y = 2; y < height; y += gap) { const b = bend(y); c.moveTo(x + 1 + b, y + 2); c.quadraticCurveTo(x + 5 + b, y - 1, x + 9 + b, y + 2); }
        break;
      case WEAVE.facet: { // parallel wires
        const wiresN = gap >= 12 ? 1 : gap >= 6 ? 2 : 3;
        for (let k = 1; k <= wiresN; k++) {
          const off = (10 * k) / (wiresN + 1);
          c.moveTo(x + off + d[0]!, 0);
          for (let j = 1; j < NODES; j++) c.lineTo(x + off + d[j]!, nodeY(j));
        }
        break;
      }
      case WEAVE.time: // ruled wires
        for (let y = 2; y < height; y += gap) { const b = bend(y); c.moveTo(x + 1 + b, y + 0.5); c.lineTo(x + 9 + b, y + 0.5); }
        break;
      case WEAVE.twist: // twisted wire
        for (let y = 0, k = 0; y < height; y += gap / 2, k++) { const b = bend(y); if (k === 0) c.moveTo(x + 2 + b, y); else c.lineTo(x + (k % 2 ? 8 : 2) + b, y); }
        break;
      case WEAVE.comb: // a comb: teeth off the left rail
        for (let y = 2; y < height; y += gap) { const b = bend(y); c.moveTo(x + 1 + b, y + 0.5); c.lineTo(x + 6 + b, y + 0.5); }
        break;
      default: break;
    }
    c.stroke();
    if (s.weave === WEAVE.plate) {
      // A perforated plate: holes in a sheet.
      for (let y = 2; y < height; y += Math.max(3, gap / 2)) { const b = bend(y); c.fillRect(x + 2 + b, y, 1.5, 1.5); c.fillRect(x + 6.5 + b, y + gap / 4, 1.5, 1.5); }
    } else if (s.weave === WEAVE.bar) {
      c.fillStyle = s.negate ? T.page : T['ink.mute'];
      c.fillRect(x + 3 + bend(height / 2), 0, 4, height);
    }
    c.restore();
  }
}

// ---- The ruler's minor ticks (canvas; the labels are DOM buttons) ---------------------------

function drawRuler(c: C, P: Paint, t: Targets) {
  const k = t.clock;
  if (!k || (t.mode !== 'when' && t.mode !== 'plate' && t.mode !== 'strip')) return;
  const y = t.fieldY + t.fieldH;
  c.strokeStyle = P.t['ink.faint'];
  c.lineWidth = 1;
  c.beginPath();
  const step = Math.max(1, Math.ceil(k.ticks.length / 300));
  for (let j = 0; j < k.ticks.length; j += step) { const x = Math.round(k.ticks[j]!) + 0.5; c.moveTo(x, y + 1); c.lineTo(x, y + 4); }
  c.stroke();
  if (t.mode === 'plate') {
    // The decades: dashed graticule across the plate.
    c.strokeStyle = P.t['line'];
    c.setLineDash([2, 4]);
    c.beginPath();
    const top = t.fieldY + 6, bottom = t.fieldY + t.fieldH - 16;
    const decades = Math.round((bottom - top) / 20);
    for (let e = 0; e <= decades; e++) { const yy = Math.round(bottom - ((bottom - top) * e) / Math.max(1, decades)) + 0.5; c.moveTo(k.x0, yy); c.lineTo(k.x1, yy); }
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
  const P = paint(dark);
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
    drawGrains(c, P, rest, m, frame.scale, 0, 1, true);
    if (dark) {
      drawGlints(c, P, rest, m, frame.scale);
      drawGlow(c, P, t, null, frame.scale);
    }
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
    drawGrains(c, P, S.landed, n, frame.scale, 0, 1, true);
    if (dark) {
      drawGlints(c, P, S.landed, n, frame.scale);
      if (landedMark.length < t.n) landedMark = new Uint8Array(t.n); else landedMark.fill(0);
      for (let k = 0; k < n; k++) landedMark[S.landed[k]!] = 1;
      drawGlow(c, P, t, landedMark, frame.scale);
    }
    if (t.mode === 'plate' && S.awakeN === 0) drawTethers(c, P.comb, t, 0.5);
    S.landedN = 0;
  }
  c.globalCompositeOperation = 'source-over';
  return S.awakeN > 0 || shaping;
}

// ---- The fly layer --------------------------------------------------------------------------

const flyLast = { drew: false, key: '', loupe: 0, loupeV: 0, loupeAt: -1, time: -1, motion: false, easing: false };
let ids: { of: readonly string[]; map: Map<string, number> } | null = null;
const indexOf = (t: Targets, id: string): number => {
  if (id === '') return -1;
  if (!ids || ids.of !== t.ids) ids = { of: t.ids, map: new Map(t.ids.map((v, i) => [v, i])) };
  return ids.map.get(id) ?? -1;
};
let near = new Int32Array(0);

function ring(c: C, i: number, x: number, style: string, grow = 2, y = S.y[i]!, r = S.r[i]!) {
  const s = Math.max(2, r) + grow;
  c.strokeStyle = style;
  c.lineWidth = 1;
  if (S.f[i]! & DIAMOND) {
    const d = s * 1.35;
    c.beginPath(); c.moveTo(x, y - d); c.lineTo(x + d, y); c.lineTo(x, y + d); c.lineTo(x - d, y); c.lineTo(x, y - d); c.stroke();
  } else c.strokeRect(Math.round(x - s) + 0.5, Math.round(y - s) + 0.5, Math.round(2 * s), Math.round(2 * s));
}

export function drawFly(c: C, args: any[], frame: Frame): boolean {
  const [seq, still, px, py, down, bx, selId, hotId, ghost, openId] = args as [number, boolean, number, number, boolean, number, string, string, number, string];
  const fresh = seq !== followedSeq;
  const t = follow(seq, still, frame.time);
  if (fresh && argsOnly(frame)) { flyLast.key = ''; return true; }
  step(frame.time);
  budget(frame);
  if (!t) return false;
  const shaping = morphing(frame.time);
  const moving = S.awakeN > 0 || wiresAwake() || shaping;
  // Paint once a frame: while grains move, the strata morph or the loupe eases, a pointer's args
  // draw waits for the frame's (which reads the newest arguments): the frame draw comes first in
  // a frame, so painting both drew the loupe twice and showed one.
  if ((moving || flyLast.easing) && argsOnly(frame)) return true;

  // The loupe's strength eases on a critically damped spring (none under reduced motion).
  const lensOn = !moving && !down && px >= 0 && inBand(t, px, py);
  const want = lensOn ? 1 : 0;
  const dt = flyLast.time < 0 ? 0 : Math.max(0, Math.min(0.1, (frame.time - flyLast.time) / 1000));
  flyLast.time = frame.time;
  if (still) { flyLast.loupe = want; flyLast.loupeV = 0; }
  else {
    const d0 = flyLast.loupe - want, c0 = flyLast.loupeV + LOUPE_OMEGA * d0, p = d0 + c0 * dt, e = Math.exp(-LOUPE_OMEGA * dt);
    flyLast.loupe = want + p * e; flyLast.loupeV = (c0 - LOUPE_OMEGA * p) * e;
    if (Math.abs(flyLast.loupe - want) < 0.01 && Math.abs(flyLast.loupeV) < 0.1) { flyLast.loupe = want; flyLast.loupeV = 0; }
  }
  if (lensOn) flyLast.loupeAt = px;
  const lensing = flyLast.loupe > 0 && flyLast.loupeAt >= 0;
  const easing = flyLast.loupe !== want;

  const hot = moving || down ? -1 : pick(t, px, py);
  seen.hot = hot;
  const key = `${t.seq}|${px}|${py}|${down}|${bx}|${selId}|${hotId}|${ghost}|${openId}|${hot}|${flyLast.loupe.toFixed(3)}`;
  flyLast.easing = easing;
  // Once more after motion ends, so nothing that flew (or morphed) is left on the layer.
  if (!moving && !easing && !flyLast.motion && key === flyLast.key && !frame.causes.some((k) => k === 'mount' || k === 'size' || k === 'style')) { seen.flyIdle++; return false; }
  flyLast.key = key;
  flyLast.motion = moving;
  seen.flyRenders++;

  const dark = schemeOf(c);
  const P = paint(dark);
  c.globalCompositeOperation = 'source-over';
  c.clearRect(0, 0, frame.width, frame.height);
  // The strata while they morph (at rest they are in the still bitmap).
  if (shaping) for (const body of bodiesAt(frame.time)) drawStrata(c, P, body, frame.scale, false);
  // The wires run the stage's height (the answer's, not the bitmap's: Exact can report a stale box).
  drawScreens(c, P, t.stageH || frame.height);

  if (S.awakeN > 0) {
    const { awake, awakeN } = S;
    // Streaks: each flying grain trails its last 80 ms, 1 px, its tint at 35%. A swarm streaks once,
    // behind its first grain; the rest ride the thread as beads.
    if (shed < 2 && !still) {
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
    if (t.mode === 'plate' && shed < 3) drawTrails(c, P, t, awake, awakeN);
    c.globalCompositeOperation = 'source-over';
    if (t.strandStart.length > 1) drawStrands(c, P, t, (k) => !strandAsleep(t, k), P.thread);
    drawGrains(c, P, awake, awakeN, frame.scale, 0, 1, false, fades(t));
    c.globalCompositeOperation = 'source-over';
  } else shed = 0;

  // The loupe: a raised slab over the band, the grains under it seen through a 1D fisheye.
  if (lensing && t.clock) {
    seen.loupe++;
    const fx = flyLast.loupeAt, m = 1 + (magnification(t) - 1) * flyLast.loupe * (still ? 0 : 1);
    const y0 = t.fieldY - 2, y1 = t.fieldY + t.fieldH + 2;
    const x0 = Math.max(t.clock.x0 - 6, fx - LOUPE_R), x1 = Math.min(t.clock.x1 + 6, fx + LOUPE_R);
    if (revealing(t)) drawReveal(c, P, t, fx, still ? 1 : flyLast.loupe, frame.scale);
    else if (m > 1.02 && t.grid) {
      c.globalAlpha = Math.min(1, flyLast.loupe * 1.4);
      c.fillStyle = P.t.raised;
      c.fillRect(x0, y0, x1 - x0, y1 - y0);
      c.strokeStyle = P.t.line;
      c.lineWidth = 1;
      c.strokeRect(Math.round(x0) + 0.5, Math.round(y0) + 0.5, Math.round(x1 - x0) - 1, Math.round(y1 - y0) - 1);
      c.globalAlpha = 1;
      if (near.length < t.n) near = new Int32Array(t.n);
      let m2 = 0;
      eachIn(t.grid, fx - LOUPE_R, y0, fx + LOUPE_R, y1, (i) => { if (S.f[i]! & FIELD) near[m2++] = i; });
      c.save();
      c.beginPath(); c.moveTo(x0, y0); c.lineTo(x1, y0); c.lineTo(x1, y1); c.lineTo(x0, y1); c.clip();
      if (t.mode === 'plate') { drawTrails(c, P, t, near, m2, fx, m); drawTethers(c, P.comb, t, 0.5, -1, fx, m); }
      else drawStrands(c, P, t, () => true, P.thread, fx, m);
      drawGrains(c, P, near, m2, frame.scale, fx, m);
      c.restore();
    }
    // A kept hairline reads the minute.
    c.strokeStyle = P.t.kept;
    c.lineWidth = 1;
    c.beginPath(); c.moveTo(Math.round(fx) + 0.5, y0); c.lineTo(Math.round(fx) + 0.5, y1); c.stroke();
  }
  const mNow = lensing ? 1 + (magnification(t) - 1) * flyLast.loupe * (still ? 0 : 1) : 1;
  const fxNow = flyLast.loupeAt;
  const xAt = (i: number) => (lensing && S.f[i]! & FIELD ? distort(S.x[i]!, fxNow, mNow) : S.x[i]!);

  // The selected row's swarm and the hovered grain's are lit: the thread, its beads over it
  // (on the plate the comb instead). Then the hovered grain's ink ring (in the dense loupe, around its revealed bead).
  const sel = indexOf(t, selId);
  const litFx = lensing ? fxNow : 0, litM = lensing ? mNow : 1;
  const hotStrand = hot >= 0 ? t.strandOf[hot]! : -1, selStrand = sel >= 0 && sel < t.n ? t.strandOf[sel]! : -1;
  if (selStrand >= 0 && selStrand !== hotStrand && t.beads && t.mode !== 'plate' && S.awakeN === 0) litStrand(c, P, t, selStrand, frame.scale, litFx, litM);
  if (hot >= 0) {
    if (t.mode === 'plate') drawTethers(c, P.combLit, t, 1, hot, fxNow, mNow);
    else if (hotStrand >= 0 && t.beads) litStrand(c, P, t, hotStrand, frame.scale, litFx, litM);
    // Past a normal count the threads are drawn at rest: the hovered one is drawn again, lit.
    else if (hotStrand >= 0) drawStrands(c, P, t, (k) => k === hotStrand, P.combLit, litFx, litM);
    if (revealing(t) && lensing) { const [hx, hy, hr] = shownAt(t, hot, px, py); ring(c, hot, hx, P.t.ink, 2, hy, hr); }
    else ring(c, hot, xAt(hot), P.t.ink);
  }
  // A grain merged into its strata surfaces as a bead just above the crest to carry its ring.
  const marked = (i: number, style: string, grow: number, rest: boolean) => {
    const up = surfaced(t, i);
    if (up) { drawBead(c, P, i, up[0], up[1], up[2]); ring(c, i, up[0], style, grow, up[1], up[2]); }
    else if (rest) ring(c, i, S.tx[i]!, style, grow, S.ty[i]!);
    else ring(c, i, xAt(i), style, grow);
  };
  // A row under the pointer rings its grain; the selected row's grain carries a kept ring, at once.
  const rowHot = indexOf(t, hotId);
  if (rowHot >= 0 && rowHot !== hot && !S.isAwake[rowHot]) marked(rowHot, P.t.ink, 2, false);
  // At a normal count the plate's combs are drawn only for the hovered swarm, and the selected one.
  if (sel >= 0 && t.mode === 'plate' && t.beads && hot < 0) drawTethers(c, P.combLit, t, 1, sel);
  // The keys' ring sits on the selected grain's rest point, undistorted, at once.
  if (sel >= 0 && sel < t.n) marked(sel, P.t.kept, 3, true);
  const open = indexOf(t, openId);
  if (open >= 0 && open < t.n) marked(open, P.t.kept, 3, true);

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

  // Ghost arcs: hovering a bay (or focusing its lift) shows where its 200 heaviest would land.
  if (ghost >= 0 && t.clock && S.awakeN === 0 && t.mode !== 'spine') drawGhosts(c, P, t, ghost);

  flyLast.drew = true;
  return moving || easing;
}

/** A ghost arc's ink along its length: faint where it leaves the bay, strongest where it lands. */
const GHOST_RAMP = [0.16, 0.28, 0.44, 0.66] as const;
const GHOST_LEVELS = 8;

/**
 * Ghost arcs (Note 8): hovering a bay (or focusing its lift) shows where its 200
 * heaviest would truly go were it lifted: a downstream bay that would hold them
 * too, or the pan as it is arranged now. Gossamer: 0.75 px in each grain's ore,
 * graded along the arc, the dearer lower; a tiny mark where each lands. Strokes
 * are bucketed by ore and ink step, so the whole fan is a few dozen calls.
 */
function drawGhosts(c: C, P: Paint, t: Targets, bay: number) {
  const g = ghostsOf(t, bay);
  seen.ghosts = ghostSummary(g);
  if (g.n === 0) return;
  const ax = new Float32Array(g.n), ay = new Float32Array(g.n), boost = new Float32Array(g.n);
  for (let q = 0; q < g.n; q++) {
    const i = g.i[q]!, x0 = S.x[i]!, y0 = S.y[i]!, x1 = g.bx[q]!, y1 = g.by[q]! - g.br[q]!, m = t.mass[i]!;
    // The apex a toss of J/m would reach, lower for the dear; a short hop lofts less, and none leaves the stage.
    const loft = (120 / Math.sqrt(m)) * Math.max(0.45, Math.min(1, Math.abs(x1 - x0) / 300));
    ax[q] = (x0 + x1) / 2; ay[q] = Math.max(6, Math.min(y0, y1) - loft);
    boost[q] = (0.78 + 0.22 * Math.min(1, (m - 1) / 3)) * g.a[q]!;
  }
  c.save();
  c.lineWidth = 0.75;
  c.lineCap = 'round';
  for (let col = 0; col < COLOURS; col++) {
    for (let lv = 1; lv <= GHOST_LEVELS; lv++) {
      c.strokeStyle = rgbaOf(P.ore[col]!, (lv / GHOST_LEVELS) * (P.dark ? 0.72 : 0.6));
      c.beginPath();
      let any = false;
      for (let q = 0; q < g.n; q++) {
        const i = g.i[q]!;
        if (S.c[i] !== col) continue;
        const x0 = S.x[i]!, y0 = S.y[i]!, x1 = g.bx[q]!, y1 = g.by[q]! - g.br[q]!, cx = ax[q]!, cy = ay[q]!;
        for (let k = 0; k < GHOST_RAMP.length; k++) {
          if (Math.max(1, Math.round(GHOST_RAMP[k]! * boost[q]! * GHOST_LEVELS / 0.66)) !== lv) continue;
          // The k-th quarter of the quadratic, as its own quadratic (its blossom).
          const a = k / GHOST_RAMP.length, b = (k + 1) / GHOST_RAMP.length;
          const bx = (u: number) => (1 - u) * (1 - u) * x0 + 2 * u * (1 - u) * cx + u * u * x1;
          const by = (u: number) => (1 - u) * (1 - u) * y0 + 2 * u * (1 - u) * cy + u * u * y1;
          const qx = (1 - a) * (1 - b) * x0 + ((1 - a) * b + a * (1 - b)) * cx + a * b * x1;
          const qy = (1 - a) * (1 - b) * y0 + ((1 - a) * b + a * (1 - b)) * cy + a * b * y1;
          c.moveTo(bx(a), by(a)); c.quadraticCurveTo(qx, qy, bx(b), by(b));
          any = true;
        }
      }
      if (any) c.stroke();
    }
    // Where each lands: a small ghost bead, an open ring in its ore (fainter the older past an edge).
    c.lineWidth = 0.9;
    for (let lv = 1; lv <= GHOST_LEVELS; lv++) {
      c.strokeStyle = rgbaOf(P.ore[col]!, (lv / GHOST_LEVELS) * (P.dark ? 0.9 : 0.82));
      c.beginPath();
      let any = false;
      for (let q = 0; q < g.n; q++) {
        if (S.c[g.i[q]!] !== col || Math.max(1, Math.round(g.a[q]! * GHOST_LEVELS)) !== lv) continue;
        const x = g.bx[q]!, y = g.by[q]!, r = g.br[q]!;
        c.moveTo(x + r, y); c.arc(x, y, r, 0, TAU);
        any = true;
      }
      if (any) c.stroke();
    }
    c.lineWidth = 0.75;
  }
  drawGhostLabels(c, P, g);
  c.restore();
}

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
  const col = S.c[i]!, f = S.f[i]!;
  c.beginPath();
  if (f & DIAMOND) { const d = r * 1.2; c.moveTo(x, y - d); c.lineTo(x + d, y); c.lineTo(x, y + d); c.lineTo(x - d, y); c.lineTo(x, y - d); }
  else { c.moveTo(x + r, y); c.arc(x, y, r, 0, TAU); }
  if (!(f & HOLLOW)) { c.fillStyle = P.fills[col * ALPHAS + ALPHAS - 1]!; c.fill(); }
  c.lineWidth = f & HOLLOW ? 1 : 0.75;
  c.strokeStyle = f & HOLLOW ? P.ore[col]! : P.dark ? P.fills[col * ALPHAS + ALPHAS - 1]! : P.rim;
  c.stroke();
}

/** The dense pan's loupe: the horizon gives way under a page-coloured slab with soft ends, and every real grain shows as a bead. */
function drawReveal(c: C, P: Paint, t: Targets, fx: number, strength: number, scale: number) {
  const r = reveal(t, fx, magnification(t));
  const y0 = t.fieldY - 2, y1 = t.fieldY + t.fieldH, soft = 18, w = r.x1 - r.x0 + 2 * soft;
  c.save();
  c.globalAlpha = Math.min(1, strength * 1.3);
  const page = P.t.page;
  const g = typeof c.createLinearGradient === 'function' ? c.createLinearGradient(r.x0 - soft, 0, r.x1 + soft, 0) : null;
  if (g && typeof (g as CanvasGradient).addColorStop === 'function') {
    g.addColorStop(0, rgbaOf(page, 0)); g.addColorStop(soft / w, rgbaOf(page, 1)); g.addColorStop(1 - soft / w, rgbaOf(page, 1)); g.addColorStop(1, rgbaOf(page, 0));
    c.fillStyle = g;
  } else c.fillStyle = page;
  c.fillRect(r.x0 - soft, y0, w, y1 - y0);
  const round = r.pitch >= 3;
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
        else if (round) { c.moveTo(x + s, y); c.arc(x, y, s, 0, TAU); }
        else { c.moveTo(x - s, y - s); c.lineTo(x + s, y - s); c.lineTo(x + s, y + s); c.lineTo(x - s, y + s); c.lineTo(x - s, y - s); }
        any = true;
      }
      if (!any) continue;
      if (!hollow) { c.fillStyle = P.fills[col * ALPHAS + ALPHAS - 1]!; c.fill(); }
      if (hollow || round) {
        c.lineWidth = hollow ? 1 : 0.6;
        c.strokeStyle = hollow ? P.ore[col]! : P.dark ? P.fills[col * ALPHAS + ALPHAS - 1]! : P.rim;
        c.stroke();
      }
    }
  }
  void scale;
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
  const P = paint(dark);
  c.globalCompositeOperation = 'source-over';
  c.clearRect(0, 0, frame.width, frame.height);
  drawRuler(c, P, t);
  for (const body of shaping ? bodiesAt(frame.time) : t.strata) drawStrata(c, P, body, frame.scale, !shaping);
  drawScreens(c, P, Math.min(frame.height, t.fieldY + t.fieldH + 4));
  if (all.length < t.n) all = new Int32Array(t.n);
  for (let i = 0; i < t.n; i++) all[i] = i;
  drawStrands(c, P, t, () => true, P.thread);
  drawGrains(c, P, all, t.n, frame.scale, 0, 1, !moving, t.horizon || S.awakeN > 0 ? fades(t, true) : null);
  c.globalCompositeOperation = 'source-over';
  const sel = indexOf(t, selId);
  if (sel >= 0 && sel < t.n) {
    const up = surfaced(t, sel);
    if (up) { drawBead(c, P, sel, up[0], up[1], up[2]); ring(c, sel, up[0], P.t.kept, 2, up[1], up[2]); }
    else ring(c, sel, S.tx[sel]!, P.t.kept, 2, S.ty[sel]!);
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
  stillLast.seq = -1; flyLast.key = ''; flyLast.motion = false; flyLast.easing = false; flyLast.loupe = 0; flyLast.loupeV = 0; flyLast.loupeAt = -1; flyLast.time = -1; stripLast.key = '';
  void landAll;
}
