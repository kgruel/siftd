// The atlas's canvases. Two, because one cannot be drawn onto another (README, "Exact"):
//
//   atlasSheet  the ground (graticule, the collar's ticks and index letters, the relief) with every grain on
//               it and the claims that stand. Redrawn whole on each frame the view moves, and once when an
//               answer lands; at rest it draws nothing.
//   atlasOver   what the pointer brings: the reticle on the grain under the loupe, its leader to the card,
//               its threads, and a claim being drawn. Redrawn only when one of those changes.
//
// An args draw runs in the input's own task: a draw caused by arguments alone only asks for a frame and the
// painting waits for it (`argsOnly`, as the field's), so a burst of wheel events paints once a frame.
//
// The view is the App's (`ax`, `ay`, `az`, clamped in app.contract). Under the hand it is taken as it is,
// 1 to 1; a jump (the glide counter moved) is one eased glide from what is shown to it (view.ts `between`),
// on the same curve and in the same time as the names' CSS transition, so names and ground move together.
import type { Ctx2D, Frame } from '../../app.contract.d.ts';
import { ALPHAS, COLOURS, ORES, darkFromInk, paint, rgba, withAlpha, type Paint } from '../field/palette';
import { HELD, targetsFor, type Targets } from '../field/store';
import { STAMP } from '../type';
import { atlasFor, latestAtlas, type AtlasData } from './data';
import { readAtlasToken } from './mesh';
import { LIT, PLAIN, SHADE, isIndex, type Lines } from './relief';
import { UNPRICED, WINDOW_ZOOM, corpusOf, costSteps, surveyOf, windowOf, type Survey } from './sheet';
import { COLLAR, GLIDE_MS, between, ease, fitScale, mapRect, toPxX, toPxY, toSheetX, toSheetY, viewOf, type View } from './view';
import { seen } from './sources';
import { hotOf, lensCard, threadsOf } from './lens';
import { BEADS, BEAD_R, HELD_SIZE, SQUARE_HALF, growOf } from './draw-sizes';
export { BEADS, BEAD_R, HELD_SIZE, SQUARE_HALF, growOf };

type C = Ctx2D;
const TAU = Math.PI * 2;
const argsOnly = (frame: Frame) => frame.causes.every((k) => k === 'args');
const whole = (frame: Frame) => frame.causes.some((k) => k === 'mount' || k === 'size' || k === 'style' || k === 'font');

function schemeOf(c: C): boolean {
  (c as any).fillStyle = 'currentColor';
  return darkFromInk(String((c as any).fillStyle));
}

// ---- The view as shown: the hand's, or a glide's ------------------------------------------------------

const shown = { n: -1, from: null as View | null, to: null as View | null, t0: 0, gliding: false, now: null as View | null };

/** The view to draw at `time`, starting a glide when the counter moved; and whether it still glides. */
function viewNow(target: View, n: number, time: number, still: boolean): { v: View; gliding: boolean } {
  if (n !== shown.n) {
    const start = shown.now && shown.n >= 0 && !still ? shown.now : target;
    shown.n = n; shown.from = start; shown.t0 = time; shown.gliding = !still && start !== target;
  }
  if (shown.gliding && shown.from) {
    const u = (time - shown.t0) / GLIDE_MS;
    if (u >= 1) shown.gliding = false;
    else {
      // The glide's target moves with the hand too (a wheel during a glide): aim at the target as it is now.
      shown.now = between(shown.from, target, ease(u));
      return { v: shown.now, gliding: true };
    }
  }
  shown.now = target;
  return { v: target, gliding: false };
}
/** The view the sheet showed last (the overlay draws on it). */
export const shownView = (): View | null => shown.now;
export const gliding = (): boolean => shown.gliding;

// ---- Paints ---------------------------------------------------------------------------------------------

interface Ground {
  /** Per facing step, index or not: stroke colour and width (Day); by Night every step is one chalk. */
  line: string[];
  width: number[];
  tick: string;
  cross: string;
  stamp: string;
  claim: string;
  claimHatch: string;
}
const grounds = new Map<string, Ground>();
function groundOf(P: Paint): Ground {
  const key = `${P.dark}`;
  const hit = grounds.get(key);
  if (hit) return hit;
  const t = P.t;
  // [lit, plain, shade] for an ordinary contour, then the same for an index contour (heavier by 2 to 1).
  const g: Ground = P.dark
    ? {
        line: [rgba(t.ink, 0.2), rgba(t.ink, 0.2), rgba(t.ink, 0.2), rgba(t.ink, 0.42), rgba(t.ink, 0.42), rgba(t.ink, 0.42)],
        width: [0.75, 0.75, 0.75, 1.5, 1.5, 1.5],
        tick: rgba(t['ink.mute'], 0.7), cross: rgba(t['ink.mute'], 0.5), stamp: t['ink.mute'],
        claim: t.kept, claimHatch: rgba(t.kept, 0.32),
      }
    : {
        line: [t.raised, rgba(t['ink.faint'], 0.75), rgba(t['ink.soft'], 0.85), t.raised, rgba(t['ink.faint'], 0.9), rgba(t['ink.soft'], 0.95)],
        width: [1, 0.75, 1.25, 2, 1.5, 2.5],
        tick: rgba(t['ink.soft'], 0.9), cross: rgba(t['ink.soft'], 0.55), stamp: t['ink.soft'],
        claim: t.kept, claimHatch: rgba(t.kept, 0.38),
      };
  grounds.set(key, g);
  return g;
}

// ---- The graticule, the collar and the index grid ------------------------------------------------------
// The index grid is ten squares a side of the sheet's 1000 units (data.ts `squareOf`): letters across, numbers
// down, set in the collar at the middle of each square's visible span. The graticule's ticks run along the
// neatline at the finest of a 1-2-5 run of steps that keeps them 16 px apart or more, longer at the index
// grid's lines; a small cross at every fourth tick's crossing inside, never a full line.

const SQUARE = 100;
const TICK_STEPS = [100, 50, 25, 10, 5, 2.5, 1, 0.5] as const;
const snap = (v: number, scale: number) => (Math.round(v * scale - 0.5) + 0.5) / scale;
const whole1 = (v: number, scale: number) => Math.round(v * scale) / scale;

function drawCollar(c: C, P: Paint, G: Ground, v: View, scale: number) {
  const r = mapRect(v.w, v.h);
  const x0 = toSheetX(v, r.x0), x1 = toSheetX(v, r.x1), y0 = toSheetY(v, r.y0), y1 = toSheetY(v, r.y1);
  let step: number = TICK_STEPS[0];
  for (const s of TICK_STEPS) { if (s * v.k >= 16) step = s; else break; }
  const crossEvery = step * 4;
  c.strokeStyle = G.tick;
  c.lineWidth = 1;
  c.beginPath();
  // Ticks out from the neatline into the collar: 3 px, 6 px on an index line.
  for (let gx = Math.ceil(x0 / step) * step; gx <= x1; gx += step) {
    const px = snap(toPxX(v, gx), scale), len = Math.abs(gx % SQUARE) < 1e-6 ? 6 : 3;
    c.moveTo(px, r.y0); c.lineTo(px, r.y0 - len);
    c.moveTo(px, r.y1); c.lineTo(px, r.y1 + len);
  }
  for (let gy = Math.ceil(y0 / step) * step; gy <= y1; gy += step) {
    const py = snap(toPxY(v, gy), scale), len = Math.abs(gy % SQUARE) < 1e-6 ? 6 : 3;
    c.moveTo(r.x0, py); c.lineTo(r.x0 - len, py);
    c.moveTo(r.x1, py); c.lineTo(r.x1 + len, py);
  }
  c.stroke();
  // Crosses at every fourth crossing, 7 px, inside the map.
  c.strokeStyle = G.cross;
  c.beginPath();
  for (let gx = Math.ceil(x0 / crossEvery) * crossEvery; gx <= x1; gx += crossEvery) {
    const px = snap(toPxX(v, gx), scale);
    if (px < r.x0 + 6 || px > r.x1 - 6) continue;
    for (let gy = Math.ceil(y0 / crossEvery) * crossEvery; gy <= y1; gy += crossEvery) {
      const py = snap(toPxY(v, gy), scale);
      if (py < r.y0 + 6 || py > r.y1 - 6) continue;
      c.moveTo(px - 3, py); c.lineTo(px + 4, py);
      c.moveTo(px, py - 3); c.lineTo(px, py + 4);
    }
  }
  c.stroke();
  // The index grid's letters and numbers, stamped in the collar, each at the middle of its square's visible span.
  c.fillStyle = G.stamp;
  c.font = `11px ${STAMP}`;
  c.textBaseline = 'alphabetic';
  c.textAlign = 'left';
  for (let col = Math.max(0, Math.floor(x0 / SQUARE)); col <= Math.min(9, Math.floor(x1 / SQUARE)); col++) {
    const a = Math.max(r.x0, toPxX(v, col * SQUARE)), b = Math.min(r.x1, toPxX(v, (col + 1) * SQUARE));
    if (b - a < 14) continue;
    const letter = String.fromCharCode(65 + col), mid = whole1((a + b) / 2 - 3.5, scale);
    c.fillText(letter, mid, whole1(r.y0 - 5, scale));
    c.fillText(letter, mid, whole1(r.y1 + 13, scale));
  }
  for (let row = Math.max(0, Math.floor(y0 / SQUARE)); row <= Math.min(9, Math.floor(y1 / SQUARE)); row++) {
    const a = Math.max(r.y0, toPxY(v, row * SQUARE)), b = Math.min(r.y1, toPxY(v, (row + 1) * SQUARE));
    if (b - a < 14) continue;
    const label = String(row + 1), w = label.length * 7, mid = whole1((a + b) / 2 + 4, scale);
    c.fillText(label, whole1((COLLAR - 1 - w) / 2, scale), mid);
    c.fillText(label, whole1(v.w - COLLAR + 1 + (COLLAR - 1 - w) / 2, scale), mid);
  }
}

// ---- The relief ------------------------------------------------------------------------------------------

/** Every contour in view, one path a paint: by Day the three facings, ordinary and index; by Night two. */
function drawRelief(c: C, P: Paint, G: Ground, v: View, lines: Lines): number {
  const { xy, start, level, step } = lines;
  const r = mapRect(v.w, v.h);
  const vx0 = toSheetX(v, r.x0) - 2 / v.k, vx1 = toSheetX(v, r.x1) + 2 / v.k, vy0 = toSheetY(v, r.y0) - 2 / v.k, vy1 = toSheetY(v, r.y1) + 2 / v.k;
  const styles = P.dark ? 2 : 6;
  let drawn = 0;
  for (let s = 0; s < styles; s++) {
    const index = P.dark ? s === 1 : s >= 3, facing = P.dark ? -1 : s % 3;
    c.strokeStyle = G.line[P.dark ? (index ? 3 : 0) : s]!;
    c.lineWidth = G.width[P.dark ? (index ? 3 : 0) : s]!;
    c.beginPath();
    for (let q = 0; q < start.length - 1; q++) {
      if (isIndex(level[q]!) !== index) continue;
      let open = false;
      for (let i = start[q]!; i < start[q + 1]! - 1; i++) {
        const ax = xy[2 * i]!, ay = xy[2 * i + 1]!, bx = xy[2 * i + 2]!, by = xy[2 * i + 3]!;
        const inView = !((ax < vx0 && bx < vx0) || (ax > vx1 && bx > vx1) || (ay < vy0 && by < vy0) || (ay > vy1 && by > vy1));
        if (!inView || (facing >= 0 && step[i] !== facing)) { open = false; continue; }
        if (!open) { c.moveTo((ax - v.cx) * v.k + v.w / 2, (ay - v.cy) * v.k + v.h / 2); open = true; }
        c.lineTo((bx - v.cx) * v.k + v.w / 2, (by - v.cy) * v.k + v.h / 2);
        drawn++;
      }
    }
    c.stroke();
  }
  return drawn;
}

// ---- Claims that stand -----------------------------------------------------------------------------------
// A claim is a selection, so it is pyrite: staked at its corners, hatched sparsely inside. One still in the
// draft is dashed, as a draft's nameplate is; one turned over is its outline alone.

export function claimPath(c: C, v: View, poly: readonly number[]) {
  c.beginPath();
  for (let k = 0; k < poly.length; k += 2) {
    const x = toPxX(v, poly[k]!), y = toPxY(v, poly[k + 1]!);
    if (k === 0) c.moveTo(x, y); else c.lineTo(x, y);
  }
  // Back to the first vertex by a line, never closePath (a long path's closePath is linear: README).
  if (poly.length >= 2) c.lineTo(toPxX(v, poly[0]!), toPxY(v, poly[1]!));
}

export function drawClaim(c: C, G: Ground, v: View, poly: readonly number[], draft: boolean, negate: boolean, scale: number) {
  if (poly.length < 6) return;
  if (!negate) {
    // The hatch: 45 degrees, 7 px apart, clipped to the claim.
    let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    for (let k = 0; k < poly.length; k += 2) {
      const x = toPxX(v, poly[k]!), y = toPxY(v, poly[k + 1]!);
      x0 = Math.min(x0, x); x1 = Math.max(x1, x); y0 = Math.min(y0, y); y1 = Math.max(y1, y);
    }
    c.save();
    claimPath(c, v, poly);
    c.clip();
    c.strokeStyle = G.claimHatch;
    c.lineWidth = 1;
    c.beginPath();
    for (let d = Math.floor((x0 + y0) / 7) * 7; d <= x1 + y1; d += 7) { c.moveTo(d - y0, y0); c.lineTo(d - y1, y1); }
    c.stroke();
    c.restore();
  }
  c.strokeStyle = G.claim;
  c.lineWidth = 1.5;
  c.setLineDash(draft ? [5, 3] : []);
  claimPath(c, v, poly);
  c.stroke();
  c.setLineDash([]);
  // The stakes: a 3 px square at every corner, on the pixel grid.
  c.fillStyle = G.claim;
  for (let k = 0; k < poly.length; k += 2) {
    const x = whole1(toPxX(v, poly[k]!), scale), y = whole1(toPxY(v, poly[k + 1]!), scale);
    c.fillRect(x - 1.5, y - 1.5, 3, 3);
  }
}

/** The claims in a stack and draft (`|`-joined), as polygons: committed first, then the draft's. */
export function claimsIn(stack: string, draft: string, survey: string): { poly: number[]; draft: boolean; negate: boolean }[] {
  const out: { poly: number[]; draft: boolean; negate: boolean }[] = [];
  const take = (tok: string, isDraft: boolean) => {
    const t = tok.trim();
    const negate = t.startsWith('-');
    const body = (negate ? t.slice(1) : t);
    if (!body.toLowerCase().startsWith('atlas:')) return;
    const a = readAtlasToken(body.slice(6));
    if (!a || a.place >= 0 || !survey.toLowerCase().startsWith(a.survey)) return;
    out.push({ poly: a.poly, draft: isDraft, negate });
  };
  for (const tok of stack === '' ? [] : stack.split('|')) take(tok, false);
  for (const tok of draft.split(/\s+/)) if (tok !== '') take(tok, true);
  return out;
}

// ---- The grains -------------------------------------------------------------------------------------------
// Exactly the pan's rule: kept is its lab's ore (by Day with its 1 px shadow once it is a bead; by Night
// luminous), held is a flat body (by Day matte, by Night the pale unexposed print), smaller. Size steps
// with cost; an unpriced grain is hollow. Squares (`fillRect`) unless about BEADS or fewer are in view;
// grains grow slower than the ground as the sheet is zoomed. Bucketed by paint with a counting sort, held
// first and kept over them, the costliest last, so a frame sets a few dozen styles at most.

/** Held grains and kept ones are drawn at these alpha steps (of ALPHAS). */
export const HELD_STEP = 3, KEPT_STEP = ALPHAS - 1;

let order = new Int32Array(0), keyOf = new Int32Array(0), sx = new Float32Array(0), sy = new Float32Array(0);
const KEYS = 2 * 5 * COLOURS; // held/kept × (4 cost steps + unpriced) × ore
const counts = new Int32Array(KEYS + 1), fillAt = new Int32Array(KEYS);
let beadMode = false;

export interface GrainPass { inView: number; beads: boolean }

export function drawGrains(c: C, P: Paint, a: AtlasData, t: Targets | undefined, v: View, z: number, scale: number): GrainPass {
  const n = a.n;
  if (order.length < n) { order = new Int32Array(n); keyOf = new Int32Array(n); sx = new Float32Array(n); sy = new Float32Array(n); }
  const of = t ? corpusOf(a, t) : null;
  const stepOf = t ? costSteps(t.cost) : null;
  const r = mapRect(v.w, v.h);
  const grow = growOf(z);
  counts.fill(0);
  let inView = 0;
  const pad = 6;
  for (let p = 0; p < n; p++) {
    const x = (a.x[p]! - v.cx) * v.k + v.w / 2, y = (a.y[p]! - v.cy) * v.k + v.h / 2;
    if (x < r.x0 - pad || x > r.x1 + pad || y < r.y0 - pad || y > r.y1 + pad) { keyOf[p] = -1; continue; }
    inView++;
    const i = of ? of[p]! : -1;
    const kept = !t || (i >= 0 && !(t.f[i]! & HELD));
    const st = i >= 0 && stepOf ? stepOf[i]! : 0;
    const ore = i >= 0 && t ? t.c[i]! : COLOURS - 1;
    const k = ((kept ? 1 : 0) * 5 + (st === UNPRICED ? 4 : st)) * COLOURS + ore;
    keyOf[p] = k; counts[k + 1]!++;
    sx[p] = x; sy[p] = y;
  }
  for (let q = 0; q < KEYS; q++) { fillAt[q] = counts[q]!; counts[q + 1]! += counts[q]!; }
  for (let p = 0; p < n; p++) { const k = keyOf[p]!; if (k >= 0) order[fillAt[k]!++] = p; }
  // Beads below BEADS in view, squares above; a little either side holds the mode while the count wavers.
  beadMode = beadMode ? inView <= BEADS * 1.1 : inView <= BEADS * 0.9;
  const beads = beadMode;
  const px = (q: number) => Math.round(q * scale) / scale;
  // By Day a kept bead stands 1 px proud: its hard shadow first, one path for them all.
  if (beads && !P.dark && P.cast !== '') {
    c.fillStyle = P.cast;
    c.beginPath();
    for (let key = 5 * COLOURS; key < KEYS; key++) {
      const st = Math.floor(key / COLOURS) % 5;
      if (st === 4) continue;
      const R = BEAD_R[st]! * grow;
      for (let q = counts[key]!; q < counts[key + 1]!; q++) { const p = order[q]!; c.moveTo(sx[p]! + 1 + R, sy[p]! + 1); c.arc(sx[p]! + 1, sy[p]! + 1, R, 0, TAU); }
    }
    c.fill();
  }
  for (let key = 0; key < KEYS; key++) {
    const from = counts[key]!, to = counts[key + 1]!;
    if (from === to) continue;
    const kept = key >= 5 * COLOURS, st = Math.floor(key / COLOURS) % 5, ore = key % COLOURS;
    const Q = !kept && P.dark ? P.held : P;
    const style = ore * ALPHAS + (kept ? KEPT_STEP : HELD_STEP);
    const size = kept ? 1 : HELD_SIZE;
    if (st === 4) {
      // Unpriced: hollow, at the second step's size.
      c.strokeStyle = Q.fills[style]!;
      c.lineWidth = 1;
      if (beads) {
        const R = Math.max(1.2, BEAD_R[1]! * grow * size - 0.5);
        c.beginPath();
        for (let q = from; q < to; q++) { const p = order[q]!; c.moveTo(sx[p]! + R, sy[p]!); c.arc(sx[p]!, sy[p]!, R, 0, TAU); }
        c.stroke();
      } else {
        const h = Math.max(1, SQUARE_HALF[1]! * grow * size);
        for (let q = from; q < to; q++) { const p = order[q]!; c.strokeRect(px(sx[p]! - h) + 0.5 / scale, px(sy[p]! - h) + 0.5 / scale, Math.max(1, 2 * h - 1 / scale), Math.max(1, 2 * h - 1 / scale)); }
      }
      continue;
    }
    c.fillStyle = Q.fills[style]!;
    if (beads) {
      const R = BEAD_R[st]! * grow * size;
      c.beginPath();
      for (let q = from; q < to; q++) { const p = order[q]!; c.moveTo(sx[p]! + R, sy[p]!); c.arc(sx[p]!, sy[p]!, R, 0, TAU); }
      c.fill();
      // The rim: by Day the ramp's shade, by Night its lit tint (a held one by Night its ore: the lab in the line).
      c.strokeStyle = Q.rims[style]!;
      c.lineWidth = Q.rimW;
      c.stroke();
    } else {
      const h = SQUARE_HALF[st]! * grow * size, d = 2 * h;
      for (let q = from; q < to; q++) { const p = order[q]!; c.fillRect(px(sx[p]! - h), px(sy[p]! - h), d, d); }
    }
  }
  return { inView, beads };
}

// ---- atlasSheet -----------------------------------------------------------------------------------------

const sheetLast = { key: '', args: '' };

export function drawSheet(c: C, args: any[], frame: Frame): boolean {
  const [seq, fieldSeq, ax, ay, az, vx, vy, vz, glideN, still, stack, draft] = args as [number, number, number, number, number, number, number, number, number, boolean, string, string];
  const a = atlasFor(seq);
  if (!a || a.status !== 'ready' || frame.width <= 2 * COLLAR || frame.height <= 2 * COLLAR) {
    c.clearRect(0, 0, frame.width, frame.height);
    sheetLast.key = ''; sheetLast.args = '';
    return false;
  }
  const target = viewOf(a.extent, frame.width, frame.height, ax, ay, az);
  // An args draw only retargets (a glide starts now) and asks for the frame, where the painting is done:
  // a burst of wheel events paints once a frame.
  if (argsOnly(frame)) {
    const g = viewNow(target, glideN, frame.time, still);
    return g.gliding || `${seq}|${fieldSeq}|${target.cx}|${target.cy}|${target.k}|${vx}|${vy}|${vz}|${stack}|${draft}` !== sheetLast.args;
  }
  const { v, gliding } = viewNow(target, glideN, frame.time, still);
  const dark = schemeOf(c);
  const key = `${seq}|${fieldSeq}|${v.cx}|${v.cy}|${v.k}|${vx}|${vy}|${vz}|${stack}|${draft}|${dark}|${frame.width}|${frame.height}`;
  if (key === sheetLast.key && !whole(frame) && !gliding) return false;
  sheetLast.key = key;
  sheetLast.args = `${seq}|${fieldSeq}|${target.cx}|${target.cy}|${target.k}|${vx}|${vy}|${vz}|${stack}|${draft}`;
  seen.draws++;
  const s = surveyOf(a);
  const P = paint(dark, false), G = groundOf(P);
  const t = targetsFor(fieldSeq);
  c.globalCompositeOperation = 'source-over';
  c.clearRect(0, 0, frame.width, frame.height);
  drawCollar(c, P, G, v, frame.scale);
  const r = mapRect(v.w, v.h);
  c.save();
  c.beginPath();
  c.rect(r.x0, r.y0, r.x1 - r.x0, r.y1 - r.y0);
  c.clip();
  // The settled view zoomed in has its window contoured afresh; while moving, the survey's own lines.
  const settled = !gliding && Math.abs(vx - ax) < 1e-6 && Math.abs(vy - ay) < 1e-6 && Math.abs(vz - az) < 1e-6;
  const lines = settled && az >= WINDOW_ZOOM
    ? windowOf(a, s, toSheetX(v, r.x0), toSheetY(v, r.y0), toSheetX(v, r.x1), toSheetY(v, r.y1), v.k)
    : s.relief.lines;
  seen.segments = drawRelief(c, P, G, v, lines);
  for (const k of claimsIn(stack, draft, a.survey)) drawClaim(c, G, v, k.poly, k.draft, k.negate, frame.scale);
  const pass = drawGrains(c, P, a, t, v, v.k / fitScale(a.extent, frame.width, frame.height), frame.scale);
  c.restore();
  seen.inView = pass.inView;
  seen.beads = pass.beads;
  seen.awake = gliding ? 1 : 0;
  return gliding;
}

// ---- atlasOver ------------------------------------------------------------------------------------------
// The loupe on the sheet, as on the pan: the reticle ring and its four ticks round the grain, a drafted
// leader to the card's nearest corner, and the threads: a dashed construction line with a tick at its middle
// to each of its three nearest by meaning (the wire's `nn`), a solid line to its swarm (parent, children).
// A thread whose far end is off the map runs to the neatline and stops there with a stake: the sheet admits
// it folded there. A claim being drawn is its freehand line in pyrite.

export const RETICLE = { r: 13, width: 1.3, gap: 2.5, tick: 4 } as const;
const overLast = { key: '' };

export function drawOver(c: C, args: any[], frame: Frame): boolean {
  const [seq, fieldSeq, ax, ay, az, glideN, still, apx, apy, adown, claim, claimDrag] = args as [number, number, number, number, number, number, boolean, number, number, boolean, string, boolean];
  void glideN; void still;
  const a = atlasFor(seq);
  if (!a || a.status !== 'ready') { c.clearRect(0, 0, frame.width, frame.height); overLast.key = ''; return false; }
  const target = viewOf(a.extent, frame.width, frame.height, ax, ay, az);
  // The sheet owns the glide; the loupe waits for it (none while the ground moves).
  const v = gliding() ? null : shownView() ?? target;
  const view = v ?? target;
  const t = targetsFor(fieldSeq);
  const hot = v && !adown ? hotOf(a, t, view, apx, apy) : -1;
  const key = `${seq}|${fieldSeq}|${view.cx}|${view.cy}|${view.k}|${hot}|${claim}|${claimDrag}|${frame.width}|${frame.height}|${v ? 1 : 0}`;
  if (argsOnly(frame) && key !== overLast.key) return true;
  if (key === overLast.key && !whole(frame)) return gliding();
  overLast.key = key;
  seen.overDraws++;
  const dark = schemeOf(c);
  const P = paint(dark, false), G = groundOf(P);
  c.clearRect(0, 0, frame.width, frame.height);
  const r = mapRect(view.w, view.h);
  c.save();
  c.beginPath();
  c.rect(r.x0, r.y0, r.x1 - r.x0, r.y1 - r.y0);
  c.clip();
  if (claim !== '') {
    const poly = claim.split(',').map(Number);
    if (claimDrag) {
      c.strokeStyle = G.claim;
      c.lineWidth = 1.5;
      claimPath(c, view, poly);
      c.stroke();
    } else drawClaim(c, G, view, poly, true, false, frame.scale);
  }
  if (hot >= 0) drawLoupe(c, P, a, t, view, hot, frame.scale);
  c.restore();
  return gliding();
}

function drawLoupe(c: C, P: Paint, a: AtlasData, t: Targets | undefined, v: View, hot: number, scale: number) {
  const x = toPxX(v, a.x[hot]!), y = toPxY(v, a.y[hot]!);
  const r = mapRect(v.w, v.h);
  // The threads first, under the reticle.
  const th = threadsOf(a, t, hot);
  const ends = (q: number): [number, number, boolean] => {
    let ex = toPxX(v, a.x[q]!), ey = toPxY(v, a.y[q]!);
    if (ex >= r.x0 && ex <= r.x1 && ey >= r.y0 && ey <= r.y1) return [ex, ey, true];
    // Clipped to the map: where the line meets the neatline.
    const dx = ex - x, dy = ey - y;
    let u = 1;
    if (dx > 0) u = Math.min(u, (r.x1 - x) / dx); if (dx < 0) u = Math.min(u, (r.x0 - x) / dx);
    if (dy > 0) u = Math.min(u, (r.y1 - y) / dy); if (dy < 0) u = Math.min(u, (r.y0 - y) / dy);
    ex = x + dx * u; ey = y + dy * u;
    return [ex, ey, false];
  };
  const ink = rgba(P.t.ink, P.dark ? 0.75 : 0.8);
  c.lineWidth = 1;
  c.strokeStyle = ink;
  // Swarm: solid.
  c.beginPath();
  for (const q of th.kin) { const [ex, ey] = ends(q); c.moveTo(x, y); c.lineTo(ex, ey); }
  c.stroke();
  // Meaning: dashed, with a tick across its middle.
  c.setLineDash([4, 3]);
  c.beginPath();
  for (const q of th.near) { const [ex, ey] = ends(q); c.moveTo(x, y); c.lineTo(ex, ey); }
  c.stroke();
  c.setLineDash([]);
  c.beginPath();
  for (const q of th.near) {
    const [ex, ey] = ends(q);
    const tx = toPxX(v, a.x[q]!), ty = toPxY(v, a.y[q]!);
    const mx = (x + tx) / 2, my = (y + ty) / 2, L = Math.hypot(tx - x, ty - y);
    if (L > 0 && mx >= r.x0 && mx <= r.x1 && my >= r.y0 && my <= r.y1) {
      const nx = -(ty - y) / L, ny = (tx - x) / L;
      c.moveTo(mx - nx * 3, my - ny * 3); c.lineTo(mx + nx * 3, my + ny * 3);
    }
    // At its far end: a ring round the neighbour, or a stake on the neatline where it leaves the map.
    if (ex === tx && ey === ty) { c.moveTo(ex + 4, ey); c.arc(ex, ey, 4, 0, TAU); }
    else { c.moveTo(ex - 3, ey - 3); c.lineTo(ex + 3, ey + 3); c.moveTo(ex - 3, ey + 3); c.lineTo(ex + 3, ey - 3); }
  }
  for (const q of th.kin) {
    const [ex, ey, inside] = ends(q);
    if (inside) { c.moveTo(ex + 3, ey); c.arc(ex, ey, 3, 0, TAU); }
  }
  c.stroke();
  // The reticle: the ring and its ticks in pyrite.
  const R = RETICLE.r;
  c.fillStyle = rgba(P.t.kept, P.dark ? 0.16 : 0.18);
  c.beginPath(); c.moveTo(x + R - 2, y); c.arc(x, y, R - 2, 0, TAU); c.fill();
  c.strokeStyle = P.t.kept;
  c.lineWidth = RETICLE.width;
  c.beginPath(); c.moveTo(x + R, y); c.arc(x, y, R, 0, TAU); c.stroke();
  c.lineWidth = 1;
  c.beginPath();
  const g0 = R + RETICLE.gap, g1 = g0 + RETICLE.tick;
  c.moveTo(x, y - g0); c.lineTo(x, y - g1); c.moveTo(x + g0, y); c.lineTo(x + g1, y);
  c.moveTo(x, y + g0); c.lineTo(x, y + g1); c.moveTo(x - g0, y); c.lineTo(x - g1, y);
  c.stroke();
  // The leader, from the ring to the card's nearest corner.
  const card = lensCard(a.seq, hot);
  if (card) {
    const dx = card.cornerX - x, dy = card.cornerY - y, d = Math.hypot(dx, dy);
    if (d > R + 2) {
      c.strokeStyle = rgba(P.t.kept, 0.9);
      c.beginPath(); c.moveTo(x + (dx / d) * (R + 0.65), y + (dy / d) * (R + 0.65)); c.lineTo(card.cornerX, card.cornerY); c.stroke();
    }
  }
  void scale; void withAlpha; void ORES; void PLAIN; void LIT; void SHADE; void latestAtlas;
}

export type { Survey };
