// The field's physics: every grain a body on two springs to its rest point,
// mass-weighted (sieve-A §4, §5; the timing sheet in MOTION.md).
//
//   across:   K 1020, ζ 0.9     vertical: K 510, ζ 0.7      c = 2ζ√(K·m)
//   mass:     1 + log10(1 + cost / $0.10)  (1 free or unpriced, 2 at $1, 3.3 at $20, 5 at $1,000)
//   toss:     upward J/m on departure, J = 5,880 px/s × the trigger's factor; none within 350 ms
//   contact:  the stage's floor is the wall: restitution 0.2, friction 0.85
//
// K is the direction's 680 / 340 × 1.5 (sieve-A's remedy: at 680 / 340 a full-toss 900 px
// trip landed in 400 to 758 ms, later than the direction's 300 to 660). A toss's apex goes as
// J/√(K·m), so J is 4,800 × √1.5 and the apexes stay the direction's: about 119 px free,
// 84 at $1, 66 at $20, 53 at $1,000. The whole flight is the old one, 1/√1.5 as long: within
// 2 px of a 900 px trip at 333 / 450 / 542 / 633 ms, asleep at 425 / 567 / 683 / 800 ms
// (free / $1 / $20 / $1,000, this model stepped at 120 Hz; tests/field.test.ts steps it).
//
// Stepped in fixed 1/120 s steps, so a long frame takes more steps and never
// explodes; each step is the damped spring's exact transition over 1/120 s,
// precomputed per grain from its mass (semi-implicit Euler at this step lofted
// a free grain 96 px, not 120: its damping step is too coarse), with contact
// resolved between steps. A clock jump past MAX_DT (a hidden tab, the
// test driver's `clock +1000`) lands everything at once, as reduced motion does.
// Only awake grains are stepped; a grain within 0.3 px and 6 px/s of rest
// sleeps, and an idle field costs nothing.
//
// Structure of arrays (Float32Array per quantity), grown to the corpus. No
// clock of its own: `now` is the draw's `frame.time`.
import { DRAFT, FIELD, HELD, type Screen, type Targets } from './store';

export const KX = 1020, ZX = 0.9, KY = 510, ZY = 0.7;
export const J = 5880;
export const RETOSS_MS = 350;
export const RESTITUTION = 0.2, FRICTION = 0.85;
export const H = 1 / 120;
/** A step longer than this lands everything: the test driver's clock jumps, a tab comes back. */
export const MAX_DT = 1;
/** A stall shorter than that (a long frame) advances the flight this much, so the flight is still seen after it. */
export const STALL = 0.1, STALL_STEP = 0.05;
const NEAR = 0.3, SLOW = 6;

/** The trigger's toss factor (direction, "Flight"). */
export const TOSS: Record<string, number> = {
  draft: 0.5, brush: 0.5, commit: 0.25, lift: 1, turn: 1, arrange: 0.35, open: 0, close: 0, pour: 1, same: 0, size: 0, tray: 0,
};
/** The first pour runs over this long, oldest first. */
export const POUR_MS = 500;

export const massOf = (cost: number | null): number => (cost === null || !(cost > 0) ? 1 : 1 + Math.log10(1 + cost / 0.1));

// ---- The bodies ------------------------------------------------------------------

function grow(cap: number) {
  return {
    x: new Float32Array(cap), y: new Float32Array(cap), r: new Float32Array(cap), a: new Float32Array(cap),
    vx: new Float32Array(cap), vy: new Float32Array(cap),
    tx: new Float32Array(cap), ty: new Float32Array(cap), tr: new Float32Array(cap), ta: new Float32Array(cap),
    // Per grain, from its mass: each axis's step as a 2x2 transition of (offset, velocity).
    x11: new Float32Array(cap), x12: new Float32Array(cap), x21: new Float32Array(cap), x22: new Float32Array(cap),
    y11: new Float32Array(cap), y12: new Float32Array(cap), y21: new Float32Array(cap), y22: new Float32Array(cap),
    m: new Float32Array(cap),
    c: new Uint8Array(cap), f: new Uint8Array(cap),
    /** When it leaves (the pour); 0 once it has. */
    launch: new Float64Array(cap),
    tossed: new Float64Array(cap),
    awake: new Int32Array(cap), isAwake: new Uint8Array(cap),
    landed: new Int32Array(cap),
    /** x at the start of the frame, for screens a grain passes. */
    px: new Float32Array(cap),
  };
}

export const S = {
  cap: 0,
  n: 0,
  ...grow(0),
  awakeN: 0,
  landedN: 0,
  /** The answer followed, the one before it, and the clock (ms) of the last step (-1 before the first). */
  seq: 0,
  prevSeq: 0,
  t: -1,
  acc: 0,
  /** The last trigger, for the probe and the sound. */
  trigger: '',
  toss: 0,
  poured: false,
  pouring: false,
  /** Counters for the probe. */
  steps: 0,
  grainSteps: 0,
  retargets: 0,
  moved: 0,
  /** The solid rectangles in force (the list, a tray, the reader). */
  solids: [] as { x0: number; y0: number; x1: number; y1: number }[],
  solidTop: Infinity,
};

function ensure(n: number) {
  if (n <= S.cap) return;
  const cap = Math.max(n, Math.ceil(S.cap * 1.5), 64);
  const next = grow(cap);
  for (const k of Object.keys(next) as (keyof ReturnType<typeof grow>)[]) {
    (next[k] as Float32Array).set((S[k] as Float32Array).subarray(0, S.cap));
  }
  Object.assign(S, next, { cap });
}

function wake(i: number) {
  if (S.isAwake[i]) return;
  S.isAwake[i] = 1;
  S.awake[S.awakeN++] = i;
}

/** One step of h of a damped spring (stiffness K, ratio z, mass m): (offset, velocity) -> (a11 d + a12 v, a21 d + a22 v). */
export function transition(K: number, z: number, m: number, h = H): [number, number, number, number] {
  const w = Math.sqrt(K / m), s = z * w, wd = w * Math.sqrt(1 - z * z);
  const e = Math.exp(-s * h), cs = Math.cos(wd * h), sn = Math.sin(wd * h);
  return [e * (cs + (s / wd) * sn), (e * sn) / wd, (-e * w * w * sn) / wd, e * (cs - (s / wd) * sn)];
}

function setMass(i: number, m: number) {
  S.m[i] = m;
  const a = transition(KX, ZX, m), b = transition(KY, ZY, m);
  S.x11[i] = a[0]; S.x12[i] = a[1]; S.x21[i] = a[2]; S.x22[i] = a[3];
  S.y11[i] = b[0]; S.y12[i] = b[1]; S.y21[i] = b[2]; S.y22[i] = b[3];
}

const split = (s: string) => (s === '' ? [] : s.split('|'));

/** What moved the field, from the answer it followed before and this one. */
export function triggerOf(prev: Targets | undefined, t: Targets): string {
  if (!prev || S.n === 0) return 'pour';
  if (prev.wide !== t.wide || prev.width !== t.width || prev.height !== t.height) return 'size';
  if (prev.openId !== t.openId) return t.openId === '' ? 'close' : 'open';
  if (prev.stack !== t.stack) {
    const a = split(prev.stack), b = split(t.stack);
    if (b.length === a.length + 1 && a.every((k, i) => b[i] === k)) return 'commit';
    if (b.length === a.length) return 'turn';
    return 'lift';
  }
  if (prev.arrange !== t.arrange) return 'arrange';
  if (prev.draft !== t.draft) return /^on:.+\.\./.test(t.draft) || /^on:.+\.\./.test(prev.draft) ? 'brush' : 'draft';
  return 'same';
}

let followedTargets: Targets | undefined;
export const followed = () => followedTargets;

/**
 * Point the bodies at a new answer. `snap`: reduced motion, or a resize: arrive
 * at once. Returns the trigger. Velocity carries through: only rest points move,
 * plus a toss for each grain that departs (not twice within 350 ms).
 */
export function retarget(t: Targets, snap: boolean, now: number, noToss = false): string {
  ensure(t.n);
  const trigger = triggerOf(followedTargets, t);
  const was = S.n;
  // The clock starts now: an idle field's last step may be minutes old.
  if (S.awakeN === 0) { S.t = now; S.acc = 0; }
  const land = snap || trigger === 'size';
  const pour = trigger === 'pour' && !snap && !S.poured && t.n > 0;
  const factor = noToss ? 0 : (TOSS[trigger] ?? 0) * (t.wide ? 1 : 0.3);
  S.landedN = 0;
  S.prevSeq = S.seq;
  S.n = t.n; S.seq = t.seq;
  S.trigger = pour ? 'pour' : trigger;
  S.toss = factor;
  S.solids = t.solids;
  S.solidTop = t.solids.reduce((m, s) => Math.min(m, s.y0), Infinity);
  let moved = 0;
  for (let i = 0; i < t.n; i++) {
    const fresh = i >= was;
    if (fresh || S.m[i] !== t.mass[i]) setMass(i, t.mass[i]!);
    if (fresh) S.tossed[i] = -1e12;
    S.c[i] = t.c[i]!; S.f[i] = t.f[i]!;
    const nx = t.x[i]!, ny = t.y[i]!;
    const shifted = fresh || Math.abs(S.tx[i]! - nx) > 0.5 || Math.abs(S.ty[i]! - ny) > 0.5;
    const restyled = S.tr[i] !== t.r[i] || S.ta[i] !== t.a[i];
    S.tx[i] = nx; S.ty[i] = ny; S.tr[i] = t.r[i]!; S.ta[i] = t.a[i]!;
    if (land) {
      S.x[i] = nx; S.y[i] = ny; S.r[i] = t.r[i]!; S.a[i] = t.a[i]!;
      S.vx[i] = 0; S.vy[i] = 0; S.launch[i] = 0;
      continue;
    }
    if (pour) {
      // From the hopper, oldest first over POUR_MS, tossed.
      S.x[i] = t.hopperX; S.y[i] = t.hopperY; S.r[i] = t.r[i]!; S.a[i] = 0;
      S.vx[i] = 0; S.vy[i] = 0;
      S.launch[i] = now + (t.n <= 1 ? 0 : (POUR_MS * (t.n - 1 - i)) / (t.n - 1));
      S.tossed[i] = -Infinity;
      wake(i); moved++;
      continue;
    }
    if (fresh) {
      // New to the field: it appears where it rests and fades in.
      S.x[i] = nx; S.y[i] = ny; S.r[i] = t.r[i]!; S.a[i] = 0; S.vx[i] = 0; S.vy[i] = 0; S.launch[i] = 0;
      wake(i); moved++;
      continue;
    }
    if (shifted) {
      if (factor > 0 && now - S.tossed[i]! > RETOSS_MS) {
        S.vy[i] = S.vy[i]! - (J * factor) / S.m[i]!;
        S.tossed[i] = now;
      }
      wake(i); moved++;
    } else if (restyled) wake(i);
  }
  if (pour) { S.poured = true; S.pouring = true; }
  if (land) {
    for (let k = 0; k < S.awakeN; k++) S.isAwake[S.awake[k]!] = 0;
    S.awakeN = 0;
  }
  // Grains past the new count leave the field.
  for (let k = 0; k < S.awakeN; k++) {
    if (S.awake[k]! >= t.n) { S.isAwake[S.awake[k]!] = 0; S.awake[k--] = S.awake[--S.awakeN]!; }
  }
  followedTargets = t;
  S.retargets++;
  S.moved = moved;
  retargetWires(t.screens, now, land);
  return S.trigger;
}

/** Land every grain where it rests (reduced motion; a clock jump). */
export function landAll() {
  const { awake, isAwake } = S;
  for (let k = 0; k < S.awakeN; k++) {
    const i = awake[k]!;
    S.x[i] = S.tx[i]!; S.y[i] = S.ty[i]!; S.r[i] = S.tr[i]!; S.a[i] = S.ta[i]!;
    S.vx[i] = 0; S.vy[i] = 0; S.launch[i] = 0;
    isAwake[i] = 0;
    if (S.landedN < S.cap) S.landed[S.landedN++] = i;
  }
  S.awakeN = 0;
  S.pouring = false;
  for (const w of wires.values()) { w.x = w.tx; w.v = 0; w.d.fill(0); w.dv.fill(0); }
}

/**
 * Step every awake grain to clock `now` (ms). Returns how many are still moving.
 * Idempotent per clock: two canvases drawing in one frame step once.
 */
export function step(now: number): number {
  if (S.t < 0) { S.t = now; return S.awakeN; }
  if (now <= S.t) return S.awakeN;
  const dt = (now - S.t) / 1000;
  S.t = now;
  if (S.awakeN === 0 && !wiresAwake()) return 0;
  if (dt >= MAX_DT) { landAll(); return 0; }
  S.acc += dt > STALL ? STALL_STEP : dt;
  const steps = Math.floor(S.acc / H);
  S.acc -= steps * H;
  if (steps > 0) {
    stepWires(steps, now);
    stepGrains(steps, now);
  }
  return S.awakeN;
}

// Size and alpha ease, they do not fly: an exponential approach with a 60 ms time constant.
const EASE_TAU = 0.06;

function stepGrains(steps: number, now: number) {
  S.steps++;
  const { x, y, vx, vy, tx, ty, r, a, tr, ta, x11, x12, x21, x22, y11, y12, y21, y22, awake, isAwake, launch, px } = S;
  const solids = S.solids, ns = solids.length, solidTop = S.solidTop;
  const ease = 1 - Math.exp(-(steps * H) / EASE_TAU);
  let k = 0;
  while (k < S.awakeN) {
    const i = awake[k]!;
    if (launch[i]! > 0) {
      if (launch[i]! > now) { k++; continue; }
      launch[i] = 0;
      if (S.toss > 0) { vy[i] = -(J * S.toss) / S.m[i]!; S.tossed[i] = now; }
    }
    let X = x[i]!, Y = y[i]!, VX = vx[i]!, VY = vy[i]!;
    px[i] = X;
    const TX = tx[i]!, TY = ty[i]!, R = r[i]!;
    const A11 = x11[i]!, A12 = x12[i]!, A21 = x21[i]!, A22 = x22[i]!, B11 = y11[i]!, B12 = y12[i]!, B21 = y21[i]!, B22 = y22[i]!;
    for (let s = 0; s < steps; s++) {
      const ox = X, oy = Y, dx = X - TX, dy = Y - TY;
      X = TX + A11 * dx + A12 * VX; VX = A21 * dx + A22 * VX;
      Y = TY + B11 * dy + B12 * VY; VY = B21 * dy + B22 * VY;
      // Contact: only a grain that enters a solid from outside is stopped; one already under it (its rest is there) is not.
      if (ns > 0 && Y + R > solidTop) {
        for (let q = 0; q < ns; q++) {
          const b = solids[q]!;
          if (X + R <= b.x0 || X - R >= b.x1 || Y + R <= b.y0 || Y - R >= b.y1) continue;
          if (oy + R <= b.y0) {
            Y = b.y0 - R; if (VY > 0) VY = -VY * RESTITUTION; VX *= FRICTION;
          } else if (ox + R <= b.x0) {
            X = b.x0 - R; if (VX > 0) VX = -VX * RESTITUTION; VY *= FRICTION;
          } else if (ox - R >= b.x1) {
            X = b.x1 + R; if (VX < 0) VX = -VX * RESTITUTION; VY *= FRICTION;
          }
        }
      }
    }
    const nr = r[i]! + (tr[i]! - r[i]!) * ease, na = a[i]! + (ta[i]! - a[i]!) * ease;
    if (Math.abs(X - TX) < NEAR && Math.abs(Y - TY) < NEAR && Math.abs(VX) < SLOW && Math.abs(VY) < SLOW && Math.abs(nr - tr[i]!) < 0.02 && Math.abs(na - ta[i]!) < 0.01) {
      x[i] = TX; y[i] = TY; r[i] = tr[i]!; a[i] = ta[i]!; vx[i] = 0; vy[i] = 0;
      isAwake[i] = 0;
      if (S.landedN < S.cap) S.landed[S.landedN++] = i;
      awake[k] = awake[--S.awakeN]!;
      strike(i);
      continue;
    }
    x[i] = X; y[i] = Y; vx[i] = VX; vy[i] = VY; r[i] = nr; a[i] = na;
    k++;
  }
  S.grainSteps += S.awakeN * steps;
  passes();
  if (S.awakeN === 0) S.pouring = false;
}

// ---- The screens' wire -----------------------------------------------------------
// Each screen's strip is a wire of NODES springs (K 900, ζ 0.25) that bows up to
// 3 px where grains strike or pass and rings for about 250 ms. Its x rides with
// its unit on a critically damped spring of the drawer's 240 ms.

export const NODES = 16;
const WK = 900, WC = 2 * 0.25 * Math.sqrt(WK), WT = 600, WMAX = 3;
const RIDE = 6.64 / 0.24;

export interface Wire { key: string; x: number; v: number; tx: number; d: Float32Array; dv: Float32Array; screen: Screen; seen: number }
export const wires = new Map<string, Wire>();
let wireGen = 0;
let tableH = 848;

function retargetWires(screens: readonly Screen[], _now: number, land: boolean) {
  wireGen++;
  for (const s of screens) {
    let w = wires.get(s.key);
    if (!w) {
      w = { key: s.key, x: s.x, v: 0, tx: s.x, d: new Float32Array(NODES), dv: new Float32Array(NODES), screen: s, seen: wireGen };
      wires.set(s.key, w);
    }
    w.tx = s.x; w.screen = s; w.seen = wireGen;
    if (land) { w.x = s.x; w.v = 0; }
  }
  for (const [k, w] of wires) if (w.seen !== wireGen) wires.delete(k);
  tableH = followedTargets ? followedTargets.stageH || followedTargets.height - 52 : tableH;
}

export function wiresAwake(): boolean {
  for (const w of wires.values()) {
    if (Math.abs(w.x - w.tx) > 0.2 || Math.abs(w.v) > 1) return true;
    for (let j = 0; j < NODES; j++) if (Math.abs(w.d[j]!) > 0.05 || Math.abs(w.dv[j]!) > 1) return true;
  }
  return false;
}

function stepWires(steps: number, _now: number) {
  const dt = steps * H;
  for (const w of wires.values()) {
    // The ride: critically damped, closed form.
    const d0 = w.x - w.tx, c0 = w.v + RIDE * d0, p = d0 + c0 * dt, e = Math.exp(-RIDE * dt);
    w.x = w.tx + p * e; w.v = (c0 - RIDE * p) * e;
    if (Math.abs(w.x - w.tx) < 0.2 && Math.abs(w.v) < 1) { w.x = w.tx; w.v = 0; }
    const d = w.d, dv = w.dv;
    for (let s = 0; s < steps; s++) {
      for (let j = 1; j < NODES - 1; j++) {
        const acc = -WK * d[j]! - WC * dv[j]! + WT * (d[j - 1]! + d[j + 1]! - 2 * d[j]!);
        dv[j] = dv[j]! + acc * H;
      }
      for (let j = 1; j < NODES - 1; j++) {
        d[j] = Math.max(-WMAX, Math.min(WMAX, d[j]! + dv[j]! * H));
      }
    }
    let quiet = true;
    for (let j = 0; j < NODES; j++) if (Math.abs(d[j]!) > 0.05 || Math.abs(dv[j]!) > 1) { quiet = false; break; }
    if (quiet) { d.fill(0); dv.fill(0); }
  }
}

function kick(w: Wire, y: number, dv: number) {
  const j = Math.max(1, Math.min(NODES - 2, Math.round((y / Math.max(1, tableH)) * (NODES - 1))));
  w.dv[j] = Math.max(-90, Math.min(90, w.dv[j]! + dv));
}

const screenList: Wire[] = [];

/** Grains that crossed a screen this frame pull its wire the way they went. */
function passes() {
  if (wires.size === 0) return;
  screenList.length = 0;
  for (const w of wires.values()) if (!w.screen.empty) screenList.push(w);
  if (screenList.length === 0) return;
  const { x, y, px, vx, awake, m } = S;
  // A sample of the moving grains is enough to ring a wire.
  const stride = S.awakeN > 4000 ? 4 : 1;
  for (let k = 0; k < S.awakeN; k += stride) {
    const i = awake[k]!, a = px[i]!, b = x[i]!;
    if (a === b) continue;
    for (const w of screenList) {
      const sx = w.x + 5;
      if ((a < sx && b >= sx) || (a > sx && b <= sx)) kick(w, y[i]!, Math.sign(vx[i]!) * Math.min(40, 4 * m[i]! * stride));
    }
  }
}

/** A held grain landing against its screen strikes it. */
function strike(i: number) {
  if (!(S.f[i]! & HELD) || wires.size === 0) return;
  const gx = S.x[i]!;
  let best: Wire | null = null;
  for (const w of wires.values()) if (w.tx >= gx && (!best || w.tx < best.tx)) best = w;
  if (best) kick(best, S.y[i]!, (S.f[i]! & DRAFT ? 6 : 10) * S.m[i]!);
}

/** For tests: forget every body. */
export function resetSim() {
  Object.assign(S, grow(0), { cap: 0, n: 0, awakeN: 0, landedN: 0, seq: 0, prevSeq: 0, t: -1, acc: 0, trigger: '', toss: 0, poured: false, pouring: false, steps: 0, grainSteps: 0, retargets: 0, moved: 0, solids: [], solidTop: Infinity });
  followedTargets = undefined;
  wires.clear();
}

export const isField = (i: number) => (S.f[i]! & FIELD) !== 0;
