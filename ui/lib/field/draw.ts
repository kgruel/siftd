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
import { ALPHAS, COLOURS, darkFromInk, paint, type Paint } from './palette';
import { DIAMOND, ERRORED, FIELD, HELD, HOLLOW, WEAVE, targetsFor, type Targets } from './store';
import { NODES, S, followed, landAll, retarget, step, wires, wiresAwake } from './sim';
import { LOUPE_OMEGA, LOUPE_R, distort, inBand, magnification, pick } from './lens';
import { snapSpan, xOf } from './clock';
import { eachIn } from './grid';

type C = Ctx2D;

/** What the draws did, for the probe. */
export const seen = { draws: 0, stillWhole: 0, stillAdds: 0, flyRenders: 0, flyIdle: 0, shed: 0, hot: -1, loupe: 0, error: '' };

// ---- Following the committed answer -------------------------------------------------

let followedSeq = -1;
/** A new answer, whichever canvas sees it first. */
function follow(seq: number, still: boolean, now: number): Targets | undefined {
  if (seq !== followedSeq) {
    const t = targetsFor(seq);
    // Over budget at the last flight, the toss is the last thing given up.
    if (t) retarget(t, still, now, shed >= 4);
    followedSeq = seq;
  }
  const f = followed();
  setBeads(!!f?.beads, f?.mode === 'plate');
  return f;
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
function drawGrains(c: C, P: Paint, pick: Int32Array, count: number, scale: number, fx = 0, m = 1, snap = false): number {
  room(count);
  counts.fill(0);
  const { x, y, r, a, f } = S;
  for (let k = 0; k < count; k++) {
    const i = pick[k]!, step = Math.round(a[i]! * ALPHAS) - 1;
    if (step < 0) { keyOf[k] = -1; continue; }
    const fl = f[i]!, shape = (beadMode && fl & FIELD ? 4 : 0) + (fl & HOLLOW ? 2 : 0) + (fl & DIAMOND ? 1 : 0);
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
    if (!(f[i]! & ERRORED) || a[i]! < 0.3 || f[i]! & HELD) continue;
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
    if (r[i]! < 1.5 || a[i]! < 0.9 || f[i]! & (HOLLOW | HELD | DIAMOND)) continue;
    // On a round bead the glint sits inside its upper left, not at its box's corner.
    const off = beadMode && f[i]! & FIELD ? r[i]! * 0.45 : r[i]!;
    c.fillRect(Math.round((x[i]! - off) * scale) / scale, Math.round((y[i]! - off) * scale) / scale, 1, 1);
  }
}

/** The heaviest few glow (dark only): shadowBlur on a capped batch. Shed first. */
function drawGlow(c: C, P: Paint, t: Targets, only: Uint8Array | null) {
  if (shed >= 1 || t.glow.length === 0) return;
  c.save();
  c.globalCompositeOperation = 'lighter';
  c.globalAlpha = 0.3;
  c.shadowBlur = 12;
  for (let k = 0; k < t.glow.length; k++) {
    const i = t.glow[k]!;
    if (S.isAwake[i] || (only && !only[i])) continue;
    c.shadowColor = P.ore[S.c[i]!]!;
    c.fillStyle = P.ore[S.c[i]!]!;
    const s = S.r[i]!;
    c.fillRect(S.x[i]! - s, S.y[i]! - s, 2 * s, 2 * s);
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
  const whole = frame.causes.some((k) => k === 'mount' || k === 'size' || k === 'style') || t.seq !== stillLast.seq || dark !== stillLast.dark;
  c.globalCompositeOperation = 'source-over';
  if (whole) {
    seen.stillWhole++;
    if (rest.length < t.n) rest = new Int32Array(t.n);
    let m = 0;
    for (let i = 0; i < t.n; i++) if (!S.isAwake[i]) rest[m++] = i;
    c.clearRect(0, 0, frame.width, frame.height);
    drawRuler(c, P, t);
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
      drawGlow(c, P, t, null);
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
      drawGlow(c, P, t, landedMark);
    }
    if (t.mode === 'plate' && S.awakeN === 0) drawTethers(c, P.comb, t, 0.5);
    S.landedN = 0;
  }
  c.globalCompositeOperation = 'source-over';
  return S.awakeN > 0;
}

// ---- The fly layer --------------------------------------------------------------------------

const flyLast = { drew: false, moved: false, key: '', loupe: 0, loupeV: 0, loupeAt: -1, time: -1 };
let ids: { of: readonly string[]; map: Map<string, number> } | null = null;
const indexOf = (t: Targets, id: string): number => {
  if (id === '') return -1;
  if (!ids || ids.of !== t.ids) ids = { of: t.ids, map: new Map(t.ids.map((v, i) => [v, i])) };
  return ids.map.get(id) ?? -1;
};
let near = new Int32Array(0);

function ring(c: C, i: number, x: number, style: string, grow = 2, y = S.y[i]!) {
  const s = Math.max(2, S.r[i]!) + grow;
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
  const moving = S.awakeN > 0 || wiresAwake();
  // Paint once a frame: while grains move, a pointer's args draw waits for the frame's.
  if (moving && argsOnly(frame)) return true;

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
  // The frame after a flight still clears it: its threads would otherwise stay on this layer.
  if (!moving && !easing && !flyLast.moved && key === flyLast.key && !frame.causes.some((k) => k === 'mount' || k === 'size' || k === 'style')) { seen.flyIdle++; return false; }
  flyLast.key = key;
  flyLast.moved = moving;
  seen.flyRenders++;

  const dark = schemeOf(c);
  const P = paint(dark);
  c.globalCompositeOperation = 'source-over';
  c.clearRect(0, 0, frame.width, frame.height);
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
    drawGrains(c, P, awake, awakeN, frame.scale);
    c.globalCompositeOperation = 'source-over';
  } else shed = 0;

  // The loupe: a raised slab over the band, the grains under it seen through a 1D fisheye.
  if (lensing && t.clock) {
    seen.loupe++;
    const fx = flyLast.loupeAt, m = 1 + (magnification(t) - 1) * flyLast.loupe * (still ? 0 : 1);
    const y0 = t.fieldY - 2, y1 = t.fieldY + t.fieldH + 2;
    const x0 = Math.max(t.clock.x0 - 6, fx - LOUPE_R), x1 = Math.min(t.clock.x1 + 6, fx + LOUPE_R);
    if (m > 1.02 && t.grid) {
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
  // (on the plate the comb instead). Then the hovered grain's ink ring.
  const sel = indexOf(t, selId);
  const litFx = lensing ? fxNow : 0, litM = lensing ? mNow : 1;
  const hotStrand = hot >= 0 ? t.strandOf[hot]! : -1, selStrand = sel >= 0 && sel < t.n ? t.strandOf[sel]! : -1;
  if (selStrand >= 0 && selStrand !== hotStrand && t.beads && t.mode !== 'plate' && S.awakeN === 0) litStrand(c, P, t, selStrand, frame.scale, litFx, litM);
  if (hot >= 0) {
    if (t.mode === 'plate') drawTethers(c, P.combLit, t, 1, hot, fxNow, mNow);
    else if (hotStrand >= 0 && t.beads) litStrand(c, P, t, hotStrand, frame.scale, litFx, litM);
    // Past a normal count the threads are drawn at rest: the hovered one is drawn again, lit.
    else if (hotStrand >= 0) drawStrands(c, P, t, (k) => k === hotStrand, P.combLit, litFx, litM);
    ring(c, hot, xAt(hot), P.t.ink);
  }
  // A row under the pointer rings its grain; the selected row's grain carries a kept ring, at once.
  const rowHot = indexOf(t, hotId);
  if (rowHot >= 0 && rowHot !== hot && !S.isAwake[rowHot]) ring(c, rowHot, xAt(rowHot), P.t.ink);
  // At a normal count the plate's combs are drawn only for the hovered swarm, and the selected one.
  if (sel >= 0 && t.mode === 'plate' && t.beads && hot < 0) drawTethers(c, P.combLit, t, 1, sel);
  // The keys' ring sits on the selected grain's rest point, undistorted, at once.
  if (sel >= 0 && sel < t.n) ring(c, sel, S.tx[sel]!, P.t.kept, 3, S.ty[sel]!);
  const open = indexOf(t, openId);
  if (open >= 0 && open < t.n) ring(c, open, S.tx[open]!, P.t.kept, 3, S.ty[open]!);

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

function drawGhosts(c: C, P: Paint, t: Targets, bay: number) {
  const picked: number[] = [];
  for (let i = 0; i < t.n; i++) if (t.bay[i] === bay) picked.push(i);
  picked.sort((a, b) => t.mass[b]! - t.mass[a]!);
  const k = t.clock!;
  const floorY = t.fieldY + t.fieldH - 2;
  c.save();
  c.setLineDash([1, 3]);
  c.lineWidth = 1;
  for (let col = 0; col < COLOURS; col++) {
    c.strokeStyle = P.streak[col]!;
    c.beginPath();
    let any = false;
    for (const i of picked.slice(0, 200)) {
      if (S.c[i] !== col) continue;
      const x0 = S.x[i]!, y0 = S.y[i]!;
      const x1 = Math.max(k.x0, Math.min(k.x1, xOf(k, t.at[i]! || k.t0))), y1 = floorY;
      // The apex a toss of J/m would reach: lower for the dear.
      const apex = Math.min(y0, y1) - 120 / Math.sqrt(t.mass[i]!);
      c.moveTo(x0, y0); c.quadraticCurveTo((x0 + x1) / 2, apex, x1, y1);
      any = true;
    }
    if (any) c.stroke();
  }
  c.restore();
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
  const moving = S.awakeN > 0 || wiresAwake();
  if (moving && argsOnly(frame)) return true;
  const key = `${t.seq}|${px}|${down}|${bx}|${selId}`;
  if (!moving && key === stripLast.key && !frame.causes.some((k) => k === 'mount' || k === 'size' || k === 'style')) return false;
  stripLast.key = key;
  const dark = schemeOf(c);
  const P = paint(dark);
  c.globalCompositeOperation = 'source-over';
  c.clearRect(0, 0, frame.width, frame.height);
  drawRuler(c, P, t);
  drawScreens(c, P, Math.min(frame.height, t.fieldY + t.fieldH + 4));
  if (all.length < t.n) all = new Int32Array(t.n);
  for (let i = 0; i < t.n; i++) all[i] = i;
  drawStrands(c, P, t, () => true, P.thread);
  drawGrains(c, P, all, t.n, frame.scale, 0, 1, !moving);
  c.globalCompositeOperation = 'source-over';
  const sel = indexOf(t, selId);
  if (sel >= 0 && sel < t.n) ring(c, sel, S.tx[sel]!, P.t.kept, 2, S.ty[sel]!);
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
  stillLast.seq = -1; flyLast.key = ''; flyLast.moved = false; flyLast.loupe = 0; flyLast.loupeV = 0; flyLast.loupeAt = -1; flyLast.time = -1; stripLast.key = '';
  void landAll;
}
