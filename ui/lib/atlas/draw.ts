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
import { ALPHAS, COLOURS, LIGHT, ORES, PAPER, darkFromInk, paint, rgba, withAlpha, type Paint } from '../field/palette';
import { HELD, targetsFor, type Targets } from '../field/store';
import { STAMP } from '../type';
import { GRID, atlasFor, gridOf, latestAtlas, type AtlasData } from './data';
import { readAtlasToken } from './mesh';
import { LIT, PLAIN, SHADE, isIndex, type Lines } from './relief';
import { UNPRICED, corpusOf, costSteps, covers, cutFor, surveyOf, type Cut, type Survey, zMaxOf } from './sheet';
import { COLLAR, GLIDE_MS, between, ease, fitScale, mapRect, toPxX, toPxY, toSheetX, toSheetY, viewOf, type View } from './view';
import { placedNames, ringsOf, seen } from './sources';
import type { Label } from './names';
import { drawnHalf as drawnHalfFor, hotOf, lensCard, threadsOf } from './lens';
import { RETICLE as PAN_RETICLE, reticle as panReticle } from '../field/draw';
import { claimOf, closeClaim } from './claim';
import { BEADS, BEADS_OFF, BEADS_ON, BEAD_R, HELD_SIZE, SQUARE_HALF, WHOLE_Z, growOf, veilOf } from './draw-sizes';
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
  /** Per facing step, ordinary then index: stroke colour and width (Day); by Night every step is one paint. */
  line: string[];
  width: number[];
  /** By Day, the sun's side of a lit stretch: a 1 px highlight laid up and to the left of the line. */
  highlight: string;
  tick: string;
  cross: string;
  stamp: string;
  claim: string;
  claimHatch: string;
}

/**
 * Every contour is a whole line, in both schemes, in the bath's and the concrete's own tokens, opaque. By Day the
 * one sun steps it in three: lit `ink.faint` thin (with a `raised` highlight on its sun side, an extra, never the
 * only stroke), plain `ink.mute`, shade `ink` heavier; an index line heavier in each step. By Night no sun:
 * ordinary `ink.faint`, index `ink.mute`. Widths on the device grid (whole px at 1x, but the Night index's 1.5).
 * The legend's samples (atlas.contract) are these tokens and widths: tests/atlas-sheet.test.ts holds them equal.
 * Order: [lit, plain, shade] ordinary, then [lit, plain, shade] index.
 */
export const CONTOUR = {
  day: { tokens: ['ink.faint', 'ink.mute', 'ink', 'ink.faint', 'ink.mute', 'ink'], widths: [1, 1, 2, 2, 2, 3], highlight: 'raised' },
  night: { tokens: ['ink.faint', 'ink.faint', 'ink.faint', 'ink.mute', 'ink.mute', 'ink.mute'], widths: [1, 1, 1, 1.5, 1.5, 1.5], highlight: '' },
} as const;

const grounds = new Map<string, Ground>();
function groundOf(P: Paint): Ground {
  const key = `${P.dark}`;
  const hit = grounds.get(key);
  if (hit) return hit;
  const t = P.t, K = P.dark ? CONTOUR.night : CONTOUR.day;
  const g: Ground = {
    line: K.tokens.map((n) => t[n]),
    width: [...K.widths],
    highlight: K.highlight === '' ? '' : t[K.highlight],
    ...(P.dark
      ? { tick: rgba(t['ink.mute'], 0.7), cross: rgba(t['ink.mute'], 0.5), stamp: t['ink.mute'], claim: t.kept, claimHatch: rgba(t.kept, 0.32) }
      : { tick: rgba(t['ink.soft'], 0.9), cross: rgba(t['ink.soft'], 0.55), stamp: t['ink.soft'], claim: t.kept, claimHatch: rgba(t.kept, 0.38) }),
  };
  grounds.set(key, g);
  return g;
}

// ---- The graticule, the collar and the index grid ------------------------------------------------------
// The index grid is ten squares a side on the survey's fitted extent (data.ts `gridOf`, `squareOf`): letters
// across, numbers down, set in the collar at the middle of each square's visible span, so the whole sheet shows
// A to J and 1 to 10. The graticule's ticks run along the neatline at a square's halves, quarters, tenths … the
// finest that keeps them 16 px apart, longer at the grid's lines; a small cross at each of the grid's crossings
// inside (every fourth tick or more), never a full line.

const DIVS = [1, 2, 4, 10, 20, 40, 100] as const;
const snap = (v: number, scale: number) => (Math.round(v * scale - 0.5) + 0.5) / scale;
const whole1 = (v: number, scale: number) => Math.round(v * scale) / scale;

let seqOfCollar = -1, extentOfCollar: AtlasData['extent'] | undefined;
function drawCollar(c: C, P: Paint, G: Ground, v: View, scale: number) {
  const r = mapRect(v.w, v.h);
  const x0 = toSheetX(v, r.x0), x1 = toSheetX(v, r.x1), y0 = toSheetY(v, r.y0), y1 = toSheetY(v, r.y1);
  const g = gridOf(extentOfCollar);
  let dx: number = DIVS[0], dy: number = DIVS[0];
  for (const d of DIVS) { if ((g.sw / d) * v.k >= 16) dx = d; if ((g.sh / d) * v.k >= 16) dy = d; }
  const tx = g.sw / dx, ty = g.sh / dy;
  c.strokeStyle = G.tick;
  c.lineWidth = 1;
  c.beginPath();
  // Ticks out from the neatline into the collar: 3 px, 6 px on a grid line.
  for (let i = Math.ceil((x0 - g.x0) / tx); g.x0 + i * tx <= x1; i++) {
    const px = snap(toPxX(v, g.x0 + i * tx), scale), len = i % dx === 0 ? 6 : 3;
    c.moveTo(px, r.y0); c.lineTo(px, r.y0 - len);
    c.moveTo(px, r.y1); c.lineTo(px, r.y1 + len);
  }
  for (let j = Math.ceil((y0 - g.y0) / ty); g.y0 + j * ty <= y1; j++) {
    const py = snap(toPxY(v, g.y0 + j * ty), scale), len = j % dy === 0 ? 6 : 3;
    c.moveTo(r.x0, py); c.lineTo(r.x0 - len, py);
    c.moveTo(r.x1, py); c.lineTo(r.x1 + len, py);
  }
  c.stroke();
  // Crosses at the grid's crossings, 7 px, inside the map (none behind a name); closer in, at its subdivisions every fourth tick.
  const cx = dx >= 4 ? tx * 4 : g.sw, cy = dy >= 4 ? ty * 4 : g.sh;
  c.save();
  c.strokeStyle = G.cross;
  c.beginPath();
  for (let i = Math.ceil((x0 - g.x0) / cx); g.x0 + i * cx <= x1; i++) {
    const px = snap(toPxX(v, g.x0 + i * cx), scale);
    if (px < r.x0 + 6 || px > r.x1 - 6) continue;
    for (let j = Math.ceil((y0 - g.y0) / cy); g.y0 + j * cy <= y1; j++) {
      const py = snap(toPxY(v, g.y0 + j * cy), scale);
      if (py < r.y0 + 6 || py > r.y1 - 6) continue;
      c.moveTo(px - 3, py); c.lineTo(px + 4, py);
      c.moveTo(px, py - 3); c.lineTo(px, py + 4);
    }
  }
  c.stroke();
  c.restore();
  // The grid's letters and numbers, stamped in the collar, each at the middle of its square's visible span.
  c.fillStyle = G.stamp;
  c.font = `11px ${STAMP}`;
  c.textBaseline = 'alphabetic';
  c.textAlign = 'left';
  for (let col = 0; col < GRID; col++) {
    const a = Math.max(r.x0, toPxX(v, g.x0 + col * g.sw)), b = Math.min(r.x1, toPxX(v, g.x0 + (col + 1) * g.sw));
    if (b - a < 14) continue;
    const letter = String.fromCharCode(65 + col), mid = whole1((a + b) / 2 - 3.5, scale);
    c.fillText(letter, mid, whole1(r.y0 - 5, scale));
    c.fillText(letter, mid, whole1(r.y1 + 13, scale));
  }
  for (let row = 0; row < GRID; row++) {
    const a = Math.max(r.y0, toPxY(v, g.y0 + row * g.sh)), b = Math.min(r.y1, toPxY(v, g.y0 + (row + 1) * g.sh));
    if (b - a < 14) continue;
    const label = String(row + 1), w = label.length * 7, mid = whole1((a + b) / 2 + 4, scale);
    c.fillText(label, whole1((COLLAR - 1 - w) / 2, scale), mid);
    c.fillText(label, whole1(v.w - COLLAR + 1 + (COLLAR - 1 - w) / 2, scale), mid);
  }
}

// ---- The relief ------------------------------------------------------------------------------------------

/**
 * A closed ring under three strokes across is not drawn (C5): at that size its stroke fills it, an ink blot the
 * legend does not explain. `span` is its larger side (sheet units, 0 for an open line), `k` px a unit, `stroke` the
 * heaviest width it is drawn in.
 */
export const blot = (span: number, k: number, stroke: number): boolean => span > 0 && span * k < 3 * stroke;

/** Every contour in view, one path a paint: by Day the three facings, ordinary and index; by Night two. */
function drawRelief(c: C, P: Paint, G: Ground, v: View, lines: Lines, over = false): number {
  const { xy, start, level, step, top, span } = lines;
  // The heaviest stroke a line is drawn in: by Day its shade (index or ordinary), by Night its one width.
  const heavy = (index: boolean) => G.width[P.dark ? (index ? 3 : 0) : index ? 5 : 2]!;
  const r = mapRect(v.w, v.h);
  const vx0 = toSheetX(v, r.x0) - 2 / v.k, vx1 = toSheetX(v, r.x1) + 2 / v.k, vy0 = toSheetY(v, r.y0) - 2 / v.k, vy1 = toSheetY(v, r.y1) + 2 / v.k;
  const styles = P.dark ? 2 : 6;
  let drawn = 0;
  c.lineCap = 'round';
  c.lineJoin = 'round';
  // By Day the lit stretches' highlight first, 1 px up and to the left, under the lines.
  const passes: [number, boolean][] = P.dark ? [[0, false], [1, false]] : [[0, true], [3, true], [0, false], [1, false], [2, false], [3, false], [4, false], [5, false]];
  for (const [s, glint] of passes) {
    const index = P.dark ? s === 1 : s >= 3, facing = P.dark ? -1 : s % 3;
    const off = glint ? -1 : 0;
    c.strokeStyle = glint ? G.highlight : G.line[P.dark ? (index ? 3 : 0) : s]!;
    c.lineWidth = glint ? 1 : G.width[P.dark ? (index ? 3 : 0) : s]!;
    c.beginPath();
    for (let q = 0; q < start.length - 1; q++) {
      if (isIndex(level[q]!) !== index) continue;
      // Over the grains again: the index lines and each summit's ring, in the same paint.
      if (over && !index && !top[q]) continue;
      if (span && blot(span[q]!, v.k, heavy(index))) continue;
      let open = false;
      for (let i = start[q]!; i < start[q + 1]! - 1; i++) {
        const ax = xy[2 * i]!, ay = xy[2 * i + 1]!, bx = xy[2 * i + 2]!, by = xy[2 * i + 3]!;
        const inView = !((ax < vx0 && bx < vx0) || (ax > vx1 && bx > vx1) || (ay < vy0 && by < vy0) || (ay > vy1 && by > vy1));
        if (!inView || (facing >= 0 && step[i] !== facing)) { open = false; continue; }
        if (!open) { c.moveTo((ax - v.cx) * v.k + v.w / 2 + off, (ay - v.cy) * v.k + v.h / 2 + off); open = true; }
        c.lineTo((bx - v.cx) * v.k + v.w / 2 + off, (by - v.cy) * v.k + v.h / 2 + off);
        if (!glint) drawn++;
      }
    }
    c.stroke();
  }
  c.lineCap = 'butt';
  c.lineJoin = 'miter';
  void styles;
  return drawn;
}

// ---- The names' room, the spot heights and their leaders ------------------------------------------------
// A name stands on open ground or on a clearing (names.ts): no grain is drawn under it (a clearing's are left
// out whole, `clearingsIn`); behind it the sheet knocks out its linework alone (contours, the graticule's
// crosses, threads, a claim's hatch), 2 px round the name's box. The spot height is a 5 px triangle on the ground
// at the summit, the place's own peak (ink by Day, chalk by Night, a 1 px halo of the floor so it reads on
// grains); a 1 px leader joins a name standing off its summit to the triangle, cased 1 px each side in the floor
// so it reads where it crosses grains.

const KNOCK = 2;
/** Linework already drawn behind every name's box (and 2 px) cleared away: before the grains are laid, so no grain is touched. */
export function knockOutDrawn(c: C, v: View, seq: number, names = -1) {
  for (const l of placedNames(seq, names)) {
    const x = Math.round(toPxX(v, l.x)) + l.dx, y = Math.round(toPxY(v, l.y)) + l.dy;
    c.clearRect(x - KNOCK, y - KNOCK, l.w + 2 * KNOCK, l.h + 2 * KNOCK);
  }
}

/** The map with every name's box (and 2 px) taken out: a clip for linework drawn over the grains. */
export function knockout(c: C, v: View, seq: number, names = -1) {
  const r = mapRect(v.w, v.h);
  c.beginPath();
  c.rect(r.x0, r.y0, r.x1 - r.x0, r.y1 - r.y0);
  for (const l of placedNames(seq, names)) {
    const x = Math.round(toPxX(v, l.x)) + l.dx, y = Math.round(toPxY(v, l.y)) + l.dy;
    c.rect(x - KNOCK, y - KNOCK, l.w + 2 * KNOCK, l.h + 2 * KNOCK);
  }
  c.clip('evenodd');
}

function drawSpotHeights(c: C, P: Paint, a: AtlasData, s: Survey, v: View, scale: number, names: number) {
  const r = mapRect(v.w, v.h);
  const ink = P.t.ink, floor = P.t.page;
  // Leaders first, under the triangles: from the summit (or a title's grain) to the nearest point of its box.
  c.beginPath();
  for (const l of placedNames(a.seq, names)) {
    const sx = Math.round(toPxX(v, l.x)), sy = Math.round(toPxY(v, l.y));
    const bx = sx + l.dx, by = sy + l.dy;
    const ex = Math.max(bx, Math.min(bx + l.w, sx)), ey = Math.max(by, Math.min(by + l.h, sy));
    const d = Math.hypot(ex - sx, ey - sy);
    if (d < 6) continue;
    c.moveTo(sx + ((ex - sx) / d) * 4, sy + ((ey - sy) / d) * 4);
    c.lineTo(ex, ey);
  }
  // Cased in the floor, as the triangle is, then the line.
  c.strokeStyle = floor; c.lineWidth = 3; c.lineCap = 'round'; c.stroke(); c.lineCap = 'butt';
  c.strokeStyle = rgba(P.t['ink.mute'], 0.9);
  c.lineWidth = 1;
  c.stroke();
  for (const top of s.relief.summits.values()) {
    const x = Math.round(toPxX(v, top.x) * scale) / scale, y = Math.round(toPxY(v, top.y) * scale) / scale;
    if (x < r.x0 + 4 || x > r.x1 - 4 || y < r.y0 + 4 || y > r.y1 - 4) continue;
    c.beginPath();
    c.moveTo(x, y - 3); c.lineTo(x + 2.5, y + 2); c.lineTo(x - 2.5, y + 2); c.lineTo(x, y - 3);
    c.strokeStyle = floor; c.lineWidth = 2; c.lineJoin = 'round'; c.stroke();
    c.fillStyle = ink; c.fill();
  }
  c.lineJoin = 'miter';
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
    // The hatch: sparse, 45 degrees, 16 px apart, 1 px, clipped to the claim (and, with the linework, out from behind names).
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
    for (let d = Math.floor((x0 + y0) / 16) * 16; d <= x1 + y1; d += 16) { c.moveTo(d - y0, y0); c.lineTo(d - y1, y1); }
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
// with cost; an unpriced grain is hollow. Squares (`fillRect`) unless about BEADS or fewer are in view (the kept
// counted alone: a narrow sift's few are beads over the matte held squares);
// grains grow slower than the ground as the sheet is zoomed. Bucketed by paint with a counting sort, held
// first and kept over them, the costliest last, so a frame sets a few dozen styles at most.

/** Kept grains are drawn at this alpha step (of ALPHAS): whole. */
export const KEPT_STEP = ALPHAS - 1;
/**
 * Held is matte, by Day as by Night, one neutral for every lab: by Day `line` (no hue), by Night the
 * unexposed print (the paper, chalk over the bath at half strength). Drawn first; kept grains lie over them.
 */
export const HELD_DAY = LIGHT.line;
export const HELD_NIGHT = withAlpha(PAPER, 0.5);
export const heldOf = (dark: boolean): string => (dark ? HELD_NIGHT : HELD_DAY);

const KEYS = 2 * 5 * COLOURS; // held/kept × (4 cost steps + unpriced) × ore
/**
 * Beads or squares, each with its hysteresis: the kept are beads when BEADS or fewer kept grains are in view (so a
 * narrow sift's few are found, as beads over the matte held squares); the held only when BEADS or fewer grains of
 * any kind are.
 */
let beadMode = false, heldBeadMode = false;

// The paint order, made once an answer (the sift's, on this survey), not once a frame: every point by its
// paint key with a counting sort, and each key's bounds. A frame then only places, culls and paints.
const sortedFor = { seq: -1, t: null as Targets | null | undefined, order: new Int32Array(0), bounds: new Int32Array(KEYS + 1) };
function paintOrder(a: AtlasData, t: Targets | undefined): { order: Int32Array; bounds: Int32Array } {
  if (sortedFor.seq === a.seq && sortedFor.t === t) return sortedFor;
  const n = a.n, of = t ? corpusOf(a, t) : null, stepOf = t ? costSteps(t.cost) : null;
  const key = new Int32Array(n), counts = new Int32Array(KEYS + 1);
  for (let p = 0; p < n; p++) {
    const i = of ? of[p]! : -1;
    const kept = !t || (i >= 0 && !(t.f[i]! & HELD));
    const st = i >= 0 && stepOf ? stepOf[i]! : 0;
    // A held grain carries no lab: one neutral for every lab, so its key ignores the ore.
    const ore = !kept ? 0 : i >= 0 && t ? t.c[i]! : COLOURS - 1;
    const k = ((kept ? 1 : 0) * 5 + (st === UNPRICED ? 4 : st)) * COLOURS + ore;
    key[p] = k; counts[k + 1]!++;
  }
  for (let q = 0; q < KEYS; q++) counts[q + 1]! += counts[q]!;
  const at = counts.slice(0, KEYS), order = new Int32Array(n);
  for (let p = 0; p < n; p++) order[at[key[p]!]!++] = p;
  sortedFor.seq = a.seq; sortedFor.t = t; sortedFor.order = order; sortedFor.bounds = counts;
  return sortedFor;
}

// Grains of one paint on one pixel are one stroke of paint: a square that lands where one of its own paint
// already landed this frame is not painted again (dense ground at the whole sheet is mostly that).
let marks = new Int32Array(0), marksW = 0, stamp = 0;

/** A frame's grains: in view and painted, and of them the kept (a narrow sift's are never hidden: A10). */
export interface GrainPass { inView: number; beads: boolean; painted: number; keptInView: number; keptPainted: number }

// A name's clearing (names.ts): its box grown by `veilOf` px, laid into a raster of the frame's px each frame (a
// stamp a frame, as `marks`); a grain whose centre's px lies in it is not drawn at all. Laid from where the names
// stand this frame, so it is true under the hand as at rest.
let veil = new Int32Array(0), veilW = 0, veilStamp = 0;

/** The clearings' boxes in a view's px, grown by `veilOf(z)`: where no grain is drawn. */
export function clearingsIn(v: View, seq: number, z: number, names = -1): [number, number, number, number][] {
  const g = veilOf(z), out: [number, number, number, number][] = [];
  for (const l of placedNames(seq, names)) {
    if (!l.clearing) continue;
    const x = Math.round(toPxX(v, l.x)) + l.dx, y = Math.round(toPxY(v, l.y)) + l.dy;
    out.push([x - g, y - g, x + l.w + g, y + l.h + g]);
  }
  return out;
}

/** Every grain in view as the sift paints it, but those whose centre lies in a clearing (`veils`, px), not drawn at all. */
export function drawGrains(c: C, P: Paint, a: AtlasData, t: Targets | undefined, v: View, z: number, scale: number, veils: readonly (readonly number[])[] = []): GrainPass {
  const { order, bounds } = paintOrder(a, t);
  const W = Math.ceil(v.w) + 1, rows = Math.ceil(v.h) + 1;
  const veiled = veils.length > 0;
  if (veiled) {
    if (veil.length < W * rows || veilW !== W) { veil = new Int32Array(W * rows); veilW = W; veilStamp = 0; }
    if (++veilStamp > 2_000_000_000) { veil.fill(0); veilStamp = 1; }
    for (const b of veils) {
      const i0 = Math.max(0, Math.ceil(b[0]!)), i1 = Math.min(W - 1, Math.floor(b[2]!)), j0 = Math.max(0, Math.ceil(b[1]!)), j1 = Math.min(rows - 1, Math.floor(b[3]!));
      for (let j = j0; j <= j1 && i0 <= i1; j++) veil.fill(veilStamp, j * W + i0, j * W + i1 + 1);
    }
  }
  const vs = veilStamp, V = veil;
  const off = (x: number, y: number) => veiled && V[(y < 0 ? 0 : Math.round(y)) * W + (x < 0 ? 0 : Math.round(x))] === vs;
  const r = mapRect(v.w, v.h);
  const grow = growOf(z);
  const pad = 6, x0 = r.x0 - pad, x1 = r.x1 + pad, y0 = r.y0 - pad, y1 = r.y1 + pad;
  const half = v.w / 2 - v.cx * v.k, halfY = v.h / 2 - v.cy * v.k, k = v.k, X = a.x, Y = a.y;
  // Beads below BEADS in view, squares above; a little either side holds the mode while the count wavers. Counted
  // in this frame (a cheap pass: no paint): every grain in view for the held, the kept in view (the paint order's
  // kept keys, so a narrow sift counts only its few) for the kept.
  let about = 0, aboutKept = 0;
  for (let p = 0; p < a.n; p++) { const x = X[p]! * k + half, y = Y[p]! * k + halfY; if (x >= x0 && x <= x1 && y >= y0 && y <= y1) about++; }
  for (let q = bounds[5 * COLOURS]!; q < bounds[KEYS]!; q++) { const p = order[q]!, x = X[p]! * k + half, y = Y[p]! * k + halfY; if (x >= x0 && x <= x1 && y >= y0 && y <= y1) aboutKept++; }
  beadMode = beadMode ? aboutKept <= BEADS_OFF : aboutKept <= BEADS_ON;
  heldBeadMode = heldBeadMode ? about <= BEADS_OFF : about <= BEADS_ON;
  const beads = beadMode, heldBeads = heldBeadMode && beadMode;
  const px = (q: number) => Math.round(q * scale) / scale;
  let inView = 0, painted = 0, keptIn = 0, keptPainted = 0;
  // By Day a kept bead stands 1 px proud: its hard shadow first, one path for them all.
  if (beads && !P.dark && P.cast !== '') {
    c.fillStyle = P.cast;
    c.beginPath();
    for (let key = 5 * COLOURS; key < KEYS; key++) {
      const st = Math.floor(key / COLOURS) % 5;
      if (st === 4) continue;
      const R = BEAD_R[st]! * grow;
      for (let q = bounds[key]!; q < bounds[key + 1]!; q++) {
        const p = order[q]!, x = X[p]! * k + half, y = Y[p]! * k + halfY;
        if (x < x0 || x > x1 || y < y0 || y > y1 || off(x, y)) continue;
        c.moveTo(x + 1 + R, y + 1); c.arc(x + 1, y + 1, R, 0, TAU);
      }
    }
    c.fill();
  }
  const squares = !beads || !heldBeads;
  if (squares && (marks.length < W * rows || marksW !== W)) { marks = new Int32Array(W * rows); marksW = W; stamp = 0; }
  if (squares) { stamp += KEYS; if (stamp > 2_000_000_000) { marks.fill(0); stamp = KEYS; } }
  for (let key = 0; key < KEYS; key++) {
    const from = bounds[key]!, to = bounds[key + 1]!;
    if (from === to) continue;
    const kept = key >= 5 * COLOURS, st = Math.floor(key / COLOURS) % 5, ore = key % COLOURS;
    const beads = kept ? beadMode : heldBeads;
    const style = ore * ALPHAS + KEPT_STEP;
    const size = kept ? 1 : HELD_SIZE;
    const mark = stamp + key;
    // Held is matte, by Day as by Night: one neutral for every lab (`heldOf`); kept is its lab's ore.
    const fill = kept ? P.fills[style]! : heldOf(P.dark);
    if (st === 4) {
      // Unpriced: hollow, at the second step's size.
      c.strokeStyle = fill;
      c.lineWidth = 1;
      if (beads) {
        const R = Math.max(1.2, BEAD_R[1]! * grow * size - 0.5);
        c.beginPath();
        for (let q = from; q < to; q++) {
          const p = order[q]!, x = X[p]! * k + half, y = Y[p]! * k + halfY;
          if (x < x0 || x > x1 || y < y0 || y > y1) continue;
          inView++; if (kept) keptIn++;
          if (off(x, y)) continue;
          painted++; if (kept) keptPainted++;
          c.moveTo(x + R, y); c.arc(x, y, R, 0, TAU);
        }
        c.stroke();
      } else {
        const h = Math.max(1, SQUARE_HALF[1]! * grow * size), d = Math.max(1, 2 * h - 1 / scale), o = 0.5 / scale;
        for (let q = from; q < to; q++) {
          const p = order[q]!, x = X[p]! * k + half, y = Y[p]! * k + halfY;
          if (x < x0 || x > x1 || y < y0 || y > y1) continue;
          inView++; if (kept) keptIn++;
          const m = (y < 0 ? 0 : Math.round(y)) * W + (x < 0 ? 0 : Math.round(x));
          if (marks[m] === mark || (veiled && V[m] === vs)) continue;
          marks[m] = mark; painted++; if (kept) keptPainted++;
          c.strokeRect(px(x - h) + o, px(y - h) + o, d, d);
        }
      }
      continue;
    }
    c.fillStyle = fill;
    if (beads) {
      const R = BEAD_R[st]! * grow * size;
      c.beginPath();
      for (let q = from; q < to; q++) {
        const p = order[q]!, x = X[p]! * k + half, y = Y[p]! * k + halfY;
        if (x < x0 || x > x1 || y < y0 || y > y1) continue;
        inView++; if (kept) keptIn++;
        if (off(x, y)) continue;
        painted++; if (kept) keptPainted++;
        c.moveTo(x + R, y); c.arc(x, y, R, 0, TAU);
      }
      c.fill();
      // The rim of a kept bead: by Day the ramp's shade, by Night its lit tint. A held bead has none (no lab).
      if (kept) {
        c.strokeStyle = P.rims[style]!;
        c.lineWidth = P.rimW;
        c.stroke();
      }
    } else {
      // At the whole sheet (1.5 times the fit or less) a square is at most 2 px, so the ground shows between them.
      const h = Math.min(SQUARE_HALF[st]! * grow * size, z <= WHOLE_Z ? 1 : Infinity), d = 2 * h;
      for (let q = from; q < to; q++) {
        const p = order[q]!, x = X[p]! * k + half, y = Y[p]! * k + halfY;
        if (x < x0 || x > x1 || y < y0 || y > y1) continue;
        inView++; if (kept) keptIn++;
        const m = (y < 0 ? 0 : Math.round(y)) * W + (x < 0 ? 0 : Math.round(x));
        if (marks[m] === mark || (veiled && V[m] === vs)) continue;
        marks[m] = mark; painted++; if (kept) keptPainted++;
        c.fillRect(px(x - h), px(y - h), d, d);
      }
    }
  }
  return { inView, beads, painted, keptInView: keptIn, keptPainted };
}

// ---- atlasSheet -----------------------------------------------------------------------------------------

const sheetLast = { key: '', args: '' };
let lastCut: Cut | null = null;

export function drawSheet(c: C, args: any[], frame: Frame): boolean {
  // `heed`: the place of attention the printed names were made with (G4); `namesArg`: the number the view filed the
  // names it prints under (sources.ts `placedNames`), so the draw lays exactly those. Either changes what is drawn,
  // with no other argument changing: both are in the args' key, so a change asks for a frame.
  const [seq, fieldSeq, ax, ay, az, vx, vy, vz, glideN, still, stack, draft, heed, namesArg] = args as [number, number, number, number, number, number, number, number, number, boolean, string, string, number | undefined, number | undefined];
  const names = namesArg ?? -1;
  const a = atlasFor(seq);
  if (!a || a.status !== 'ready' || frame.width <= 2 * COLLAR || frame.height <= 2 * COLLAR) {
    c.clearRect(0, 0, frame.width, frame.height);
    sheetLast.key = ''; sheetLast.args = '';
    return false;
  }
  const target = viewOf(a.extent, frame.width, frame.height, ax, ay, az, zMaxOf(a, frame.width, frame.height));
  // An args draw only retargets (a glide starts now) and asks for the frame, where the painting is done:
  // a burst of wheel events paints once a frame.
  const argsKey = `${seq}|${fieldSeq}|${target.cx}|${target.cy}|${target.k}|${vx}|${vy}|${vz}|${stack}|${draft}|${heed ?? -1}|${names}`;
  if (argsOnly(frame)) {
    const g = viewNow(target, glideN, frame.time, still);
    return g.gliding || argsKey !== sheetLast.args;
  }
  const { v, gliding } = viewNow(target, glideN, frame.time, still);
  const dark = schemeOf(c);
  const key = `${seq}|${fieldSeq}|${v.cx}|${v.cy}|${v.k}|${vx}|${vy}|${vz}|${stack}|${draft}|${dark}|${frame.width}|${frame.height}|${heed ?? -1}|${names}`;
  if (key === sheetLast.key && !whole(frame) && !gliding) return false;
  sheetLast.key = key;
  sheetLast.args = argsKey;
  seen.draws++;
  const s = surveyOf(a);
  const P = paint(dark, false), G = groundOf(P);
  const t = targetsFor(fieldSeq);
  c.globalCompositeOperation = 'source-over';
  c.clearRect(0, 0, frame.width, frame.height);
  seqOfCollar = a.seq; extentOfCollar = a.extent;
  drawCollar(c, P, G, v, frame.scale);
  const r = mapRect(v.w, v.h);
  c.save();
  c.beginPath();
  c.rect(r.x0, r.y0, r.x1 - r.x0, r.y1 - r.y0);
  c.clip();
  // The ground is re-cut for the view once it settles (sheet.ts `cutFor`); while the hand moves, the last cut
  // where it covers the view, else the whole sheet's.
  const settled = !gliding && Math.abs(vx - ax) < 1e-6 && Math.abs(vy - ay) < 1e-6 && Math.abs(vz - az) < 1e-6;
  const home = viewOf(a.extent, frame.width, frame.height, -1, -1, 1, zMaxOf(a, frame.width, frame.height));
  if (settled || !lastCut || lastCut.key.split('|')[0] !== String(a.seq)) lastCut = cutFor(a, s, settled ? v : home);
  const lines = lastCut && covers(lastCut, v) ? lastCut.lines : cutFor(a, s, home).lines;
  seen.segments = drawRelief(c, P, G, v, lines);
  for (const k of claimsIn(stack, draft, a.survey)) drawClaim(c, G, v, k.poly, k.draft, k.negate, frame.scale);
  c.restore();
  // Behind a name the linework drawn so far is cleared (the graticule's crosses, contours, a claim's hatch and
  // line): the grains come after, so none is touched.
  knockOutDrawn(c, v, a.seq, names);
  // The grains, whole: no name covers one (a clearing's are left out whole), so nothing is clipped from them.
  c.save();
  c.beginPath();
  c.rect(r.x0, r.y0, r.x1 - r.x0, r.y1 - r.y0);
  c.clip();
  const z = v.k / fitScale(a.extent, frame.width, frame.height);
  const pass = drawGrains(c, P, a, t, v, z, frame.scale, clearingsIn(v, a.seq, z, names));
  c.restore();
  // The hill's top is the figure: the index lines and the summits' rings are stroked again over the grains.
  c.save();
  knockout(c, v, a.seq, names);
  drawRelief(c, P, G, v, lines, true);
  drawSpotHeights(c, P, a, s, v, frame.scale, names);
  c.restore();
  seen.inView = pass.inView;
  seen.beads = pass.beads;
  seen.painted = pass.painted;
  seen.keptInView = pass.keptInView;
  seen.keptPainted = pass.keptPainted;
  seen.awake = gliding ? 1 : 0;
  return gliding;
}

// ---- atlasOver ------------------------------------------------------------------------------------------
// The loupe on the sheet, as on the pan: the reticle ring and its four ticks round the grain, a drafted
// leader to the card's nearest corner, and the threads: a dashed construction line with a tick at its middle
// to each of its three nearest by meaning (the wire's `nn`), a solid line to its swarm (parent, children).
// A thread whose far end is off the map runs to the neatline and stops there with a stake: the sheet admits
// it folded there. A claim being drawn is its freehand line in pyrite.

const overLast = { key: '' };

export function drawOver(c: C, args: any[], frame: Frame): boolean {
  const [seq, fieldSeq, ax, ay, az, glideN, still, apx, apy, adown, claim, claimDrag, walked, attendArg, namesArg] = args as [number, number, number, number, number, number, boolean, number, number, boolean, string, boolean, string, number | undefined, number | undefined];
  const attend = attendArg ?? -1, names = namesArg ?? -1;
  void glideN; void still;
  const a = atlasFor(seq);
  if (!a || a.status !== 'ready') { c.clearRect(0, 0, frame.width, frame.height); overLast.key = ''; return false; }
  const target = viewOf(a.extent, frame.width, frame.height, ax, ay, az, zMaxOf(a, frame.width, frame.height));
  // The sheet owns the glide; the loupe waits for it (none while the ground moves).
  const v = gliding() ? null : shownView() ?? target;
  const view = v ?? target;
  const t = targetsFor(fieldSeq);
  // The keys' walk names a grain (`j`, `k`); else the pointer picks one.
  const hot = !v || adown ? -1 : walked !== '' ? a.index.get(walked) ?? -1 : hotOf(a, t, view, apx, apy);
  const key = `${seq}|${fieldSeq}|${view.cx}|${view.cy}|${view.k}|${hot}|${claim}|${claimDrag}|${frame.width}|${frame.height}|${v ? 1 : 0}|${attend}|${names}`;
  if (argsOnly(frame) && key !== overLast.key) return true;
  if (key === overLast.key && !whole(frame)) return gliding();
  overLast.key = key;
  seen.overDraws++;
  const dark = schemeOf(c);
  const P = paint(dark, false), G = groundOf(P);
  c.clearRect(0, 0, frame.width, frame.height);
  c.save();
  knockout(c, view, a.seq, names);
  if (claim !== '') {
    // While drawn, the stroke as the hand made it; let go, the claim as it is written (closed, simplified, or a box).
    const poly = claimDrag ? claimOf(claim) : closeClaim(claimOf(claim));
    if (claimDrag) {
      c.strokeStyle = G.claim;
      c.lineWidth = 1.5;
      claimPath(c, view, poly);
      c.stroke();
    } else drawClaim(c, G, view, poly, true, false, frame.scale);
  }
  c.restore();
  // The place of attention (a name under the pointer, the gazetteer's row): its grains lit in pyrite, the selection.
  // Outside the names' clip, each ring whole: one a name would cut is left out (A11).
  const z = view.k / fitScale(a.extent, frame.width, frame.height);
  if (attend >= 0) {
    const r = mapRect(view.w, view.h);
    c.save();
    c.beginPath();
    c.rect(r.x0, r.y0, r.x1 - r.x0, r.y1 - r.y0);
    c.clip();
    drawAttention(c, P, a, view, attend, z, placedNames(a.seq, names));
    c.restore();
  }
  c.save();
  knockout(c, view, a.seq, names);
  // A grain under a name's clearing is not drawn on the sheet, but the loupe on it draws it, over the clearing:
  // its threads stay out from behind the names, its reticle and itself do not.
  const hx = hot >= 0 ? Math.round(toPxX(view, a.x[hot]!)) : 0, hy = hot >= 0 ? Math.round(toPxY(view, a.y[hot]!)) : 0;
  const under = hot >= 0 && clearingsIn(view, a.seq, z, names).some((b) => hx >= b[0] && hx <= b[2] && hy >= b[1] && hy <= b[3]);
  if (hot >= 0) drawThreads(c, P, a, t, view, hot);
  if (hot >= 0 && !under) drawLoupe(c, P, a, t, view, hot, z);
  c.restore();
  if (under) drawLoupe(c, P, a, t, view, hot, z);
  return gliding();
}

/**
 * A place with attention: each of its grains in view ringed in pyrite (`kept`, the identity's selection), a 1.5 px
 * square round the largest it is drawn at this zoom, so every grain of the place is found and none is covered. Whole
 * or not at all: a ring whose square meets a printed name's box (`labels`) grown by 2 px is left out (sources.ts
 * `ringsOf`, which the place card counts by). Returns how many are drawn.
 */
export function drawAttention(c: C, P: Paint, a: AtlasData, v: View, place: number, z: number, labels: readonly Label[] = []): number {
  const { at, h } = ringsOf(a, v, place, z, labels);
  c.strokeStyle = P.t.kept;
  c.lineWidth = 1.5;
  c.beginPath();
  for (let i = 0; i < at.length; i += 2) c.rect(at[i]! - h, at[i + 1]! - h, 2 * h, 2 * h);
  c.stroke();
  return at.length / 2;
}

/** The loupe's threads, under its reticle, each starting at the ring (as the leader does). */
function drawThreads(c: C, P: Paint, a: AtlasData, t: Targets | undefined, v: View, hot: number) {
  const x = toPxX(v, a.x[hot]!), y = toPxY(v, a.y[hot]!);
  const r = mapRect(v.w, v.h);
  const R = PAN_RETICLE.r, from = R + 0.65;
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
  const fromRing = (ex: number, ey: number): [number, number] | null => {
    const d = Math.hypot(ex - x, ey - y);
    return d <= from ? null : [x + ((ex - x) / d) * from, y + ((ey - y) / d) * from];
  };
  const ink = rgba(P.t.ink, P.dark ? 0.75 : 0.8);
  c.lineWidth = 1;
  c.strokeStyle = ink;
  // Swarm: solid.
  c.beginPath();
  for (const q of th.kin) { const [ex, ey] = ends(q); const s0 = fromRing(ex, ey); if (s0) { c.moveTo(s0[0], s0[1]); c.lineTo(ex, ey); } }
  c.stroke();
  // Meaning: dashed, with a tick across its middle (none on a thread under 24 px: it would be all tick).
  c.setLineDash([4, 3]);
  c.beginPath();
  for (const q of th.near) { const [ex, ey] = ends(q); const s0 = fromRing(ex, ey); if (s0) { c.moveTo(s0[0], s0[1]); c.lineTo(ex, ey); } }
  c.stroke();
  c.setLineDash([]);
  c.beginPath();
  // A neighbour's ring is drawn only where it keeps clear of the reticle's ring.
  const clearOfRing = (ex: number, ey: number, rr: number) => Math.hypot(ex - x, ey - y) > R + PAN_RETICLE.gap + PAN_RETICLE.tick + rr + 1;
  for (const q of th.near) {
    const [ex, ey] = ends(q);
    const tx = toPxX(v, a.x[q]!), ty = toPxY(v, a.y[q]!);
    const mx = (x + tx) / 2, my = (y + ty) / 2, L = Math.hypot(tx - x, ty - y);
    if (L >= 24 && mx >= r.x0 && mx <= r.x1 && my >= r.y0 && my <= r.y1 && Math.hypot(mx - x, my - y) > from + 3) {
      const nx = -(ty - y) / L, ny = (tx - x) / L;
      c.moveTo(mx - nx * 3, my - ny * 3); c.lineTo(mx + nx * 3, my + ny * 3);
    }
    // At its far end: a ring round the neighbour, or a stake on the neatline where it leaves the map.
    if (ex === tx && ey === ty) { if (clearOfRing(ex, ey, 4)) { c.moveTo(ex + 4, ey); c.arc(ex, ey, 4, 0, TAU); } }
    else { c.moveTo(ex - 3, ey - 3); c.lineTo(ex + 3, ey + 3); c.moveTo(ex - 3, ey + 3); c.lineTo(ex + 3, ey - 3); }
  }
  for (const q of th.kin) {
    const [ex, ey, inside] = ends(q);
    if (inside && clearOfRing(ex, ey, 3)) { c.moveTo(ex + 3, ey); c.arc(ex, ey, 3, 0, TAU); }
  }
  c.stroke();
}

/** The loupe on a grain: the Pan's reticle, the grain itself, and the leader to the card. */
function drawLoupe(c: C, P: Paint, a: AtlasData, t: Targets | undefined, v: View, hot: number, z: number) {
  const x = toPxX(v, a.x[hot]!), y = toPxY(v, a.y[hot]!);
  const R = PAN_RETICLE.r, from = R + 0.65;
  // The reticle is the Pan's own (lib/field/draw.ts): its light beneath (by Night its emission), the ring and
  // ticks, drawn on the field's flags for the grain. The field's simulation holds no state for the sheet, so the
  // sheet then lays its own grain back over the Pan's stone, as the sheet draws it (kept in ore, held matte).
  const of = t ? corpusOf(a, t) : null, i = of ? of[hot]! : -1;
  const beads = !t || (i >= 0 && !(t.f[i]! & HELD)) ? beadMode : beadMode && heldBeadMode;
  const half = drawnHalfFor(t, of, hot, z, beads);
  if (t && i >= 0) panReticle(c, P, t, i, x, y, half, beads, 0, false);
  drawOne(c, P, t, of, hot, x, y, half, beads);
  // The leader, from the ring to the card's nearest corner (the sheet's card: lens.ts `placeCard`).
  const card = lensCard(a.seq, hot);
  if (card) {
    const dx = card.cornerX - x, dy = card.cornerY - y, d = Math.hypot(dx, dy);
    if (d > R + 2) {
      c.strokeStyle = rgba(P.t.kept, 0.9);
      c.lineWidth = 1;
      c.beginPath(); c.moveTo(x + (dx / d) * from, y + (dy / d) * from); c.lineTo(card.cornerX, card.cornerY); c.stroke();
    }
  }
  void withAlpha; void ORES; void PLAIN; void LIT; void SHADE; void latestAtlas;
}

/** One grain as the sheet draws it, at (x, y): kept in its ore (a bead with its rim), held matte; unpriced hollow. */
function drawOne(c: C, P: Paint, t: Targets | undefined, of: Int32Array | null, p: number, x: number, y: number, h: number, bead: boolean) {
  const i = of ? of[p]! : -1;
  const kept = !t || (i >= 0 && !(t.f[i]! & HELD));
  const st = t && i >= 0 ? costSteps(t.cost)[i]! : 0;
  const ore = kept && t && i >= 0 ? t.c[i]! : 0;
  const fill = kept ? P.fills[ore * ALPHAS + KEPT_STEP]! : heldOf(P.dark);
  c.beginPath();
  if (bead) { c.moveTo(x + h, y); c.arc(x, y, h, 0, TAU); } else c.rect(x - h, y - h, 2 * h, 2 * h);
  if (st === UNPRICED) { c.strokeStyle = fill; c.lineWidth = 1; c.stroke(); return; }
  c.fillStyle = fill; c.fill();
  if (bead && kept) { c.strokeStyle = P.rims[ore * ALPHAS + KEPT_STEP]!; c.lineWidth = P.rimW; c.stroke(); }
}

export type { Survey };
