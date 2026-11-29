// Ghost arcs (Note 8): where a bay's grains would really go were its mesh lifted.
// The sift routes each held grain (`Targets.route`): to the next mesh downstream
// that would hold it too, or to the pan. Up to 200 are drawn, a sample across
// those destinations in proportion to how many go to each (every destination at
// least one; within one the heaviest first, its unpriced never left out), and
// each lands as a small ghost bead (an open ring): on that bay's crest; or in the
// pan as it is arranged now (WHEN on the surface at its true time, PLATE at its
// time and cost, the compartments on top of its own column, or a new-strata
// zone). A grain outside the pan's clock lands in the gutter beyond that edge, in
// a small talus of beads ordered by time (the nearest in time at the clock's
// edge, the older further out and fainter; on PLATE at its cost height), with a
// caption beside it: `379 EARLIER`. Computed once per answer and bay, when hovered.
import { FIELD, HELD, JEWEL, MERGED, type Targets } from './store';
import { crestAt, skyAt } from './strata';
import { xOf } from './clock';
import { eachIn } from './grid';
import { BAY_TOP, BEAD_GAP, BEADS, MANY, PAD, SCREEN, SIDES, SIDES_MANY } from '../table';
import { READ_CHAR, READ_MARK, READ_PAD, money } from '../sift';
import { rgba, type Paint } from './palette';
import { stampWidth } from '../type';
import { STAMP, STAMP_PX, STAMP_TRACK, stampText } from '../plates/ink';
import type { Ctx2D } from '../../app.contract.d.ts';

/** A bay hovered shows at most this many arcs, sampled across where they go. */
export const GHOSTS = 200;
/** How far outside the clock a gutter bead starts, and how far it stays from the gutter's outer edge. */
const EDGE_IN = 3, EDGE_OUT = 4;
/** A ghost bead's radius by token size class; the gutter's beads, their pitch across and up. */
export const BEAD_R = [2, 2.15, 2.3, 2.5] as const;
export const GUTTER_R = 1.6, GUTTER_PITCH = 3.4, GUTTER_ROW = 2.95;
/** The gutter's talus stands at most this share of the field band, its outer column this share of its inner. */
const TALUS_H = 0.33, TALUS_TOE = 0.3;
/**
 * The captions' type: counts stamped on the drawing, so the Stamp face at its own size and tracking
 * (`STAMP_PX`, `STAMP_TRACK`, what `stampText` sets; never a number of its own here, so the face can
 * change in one place).
 */
export const CAPTION_PX = STAMP_PX, CAPTION_TRACK = STAMP_TRACK;
/** A caption's width as placed: the face's own advances (lib/type.ts, `stampWidth` at its default size); the draw measures the real one for its plate. */
export const captionW = (s: string) => stampWidth(s);

/**
 * A count drawn while the arcs show: its text, where its baseline starts (or ends, or centres), and
 * whose it is (-1 the pan; a bay's mesh index; -4 the new-strata zone's capped pile, -10 - box a
 * compartment's).
 */
export interface GhostLabel { text: string; x: number; y: number; align: 'left' | 'right' | 'center'; to: number }

export interface Ghosts {
  seq: number;
  bay: number;
  n: number;
  /** The grain, its landing (on the surface it would rest on, or its point on the plate) and its ink (fainter the older past an edge). */
  i: Int32Array;
  x: Float32Array;
  y: Float32Array;
  a: Float32Array;
  /** Where it goes: a bay's mesh index, or -1 the pan. */
  to: Int16Array;
  /** Its ghost bead: centre and radius. */
  bx: Float32Array;
  by: Float32Array;
  br: Float32Array;
  /** 1: a bead of its own; 0: it lands on another's, at the top of a capped pile (no ring of its own). */
  own: Uint8Array;
  /**
   * Its arc: a cubic from the crest (a crest jewel's top, or the crest above a merged grain's place)
   * to its bead's top, `arc[q * 8 .. q * 8 + 8]` = x0 y0 x1 y1 x2 y2 x3 y3; and how high its apex
   * rises above the higher end (px).
   */
  arc: Float32Array;
  rise: Float32Array;
  /** Per arc, a share of its ink (1, or less where many arcs land together, so a crowd stays a beam, never a ribbon). */
  w: Float32Array;
  /** Per arc, how many arcs share its cells on average (its share's reason; dark mode adds light, so shares less). */
  crowd: Float32Array;
  /**
   * Per arc, how far along it (px of its length) it is drawn: all of it (Infinity), or on the
   * compartments, where it would run into a column it cannot clear, only its rise from the crest,
   * fading to nothing before that column (its pile's `+N` says the rest).
   */
  cut: Float32Array;
  /** Of all the bay holds (not only the drawn), how many go to the pan, past its clock's edges (before, after), and to each bay. */
  pan: number;
  edge: number;
  early: number;
  late: number;
  bays: Map<number, number>;
  /** The counts on the canvas, one per destination. */
  labels: GhostLabel[];
}

const fract = (v: number) => v - Math.floor(v);
const hash = (i: number, salt: number) => fract(Math.sin((i + 1) * 12.9898 + salt * 78.233) * 43758.5453);

let memo: Ghosts | null = null;

/** The plate's height for a cost (the gutter when unpriced), as table.ts places it. */
export function plateHeight(t: Targets, cost: number): number {
  const p = t.plate!;
  if (Number.isNaN(cost)) return p.gutter;
  return p.bottom - ((Math.log10(Math.max(0.01, cost)) - p.lo) / (p.hi - p.lo || 1)) * (p.bottom - p.top);
}

/**
 * A bay's `$X` readout, as table.ts reserves room for it: over the first 72% of the bay from its
 * left and a little more (78 px on the plate), 14 px tall from `readY`. Arcs keep out of it.
 */
export function readoutBox(t: Targets, m: number): { x0: number; x1: number; y0: number; y1: number } | null {
  const b = t.bays[m];
  if (!b || b.mode === 'none') return null;
  const w = readoutWidths(t)[m] ?? b.x1 - b.x0;
  // It stands 8 px into the mesh's column, which starts 6 px left of the bay.
  return { x0: b.x0, x1: b.x0 + 2 + w + 2, y0: b.readY - 1, y1: b.readY + 15 };
}

/**
 * Each bay's readout's width, as lib/sift.ts sets it: its figure (`$563`, `–` when nothing is
 * priced), `held` after it only when every bay has room for that, then as many lab marks as fit
 * (labs counted by their ore here, the grey one counted as two since it holds every lab without its
 * own; never more than three).
 */
const widthMemo = new WeakMap<Targets, number[]>();
function readoutWidths(t: Targets): number[] {
  const hit = widthMemo.get(t);
  if (hit) return hit;
  const B = t.bays.length, cost = new Float64Array(B), priced = new Int32Array(B), ores = Array.from({ length: B }, () => new Set<number>());
  for (let i = 0; i < t.n; i++) {
    const m = t.bay[i]!;
    if (m < 0 || m >= B || !(t.f[i]! & HELD)) continue;
    if (!Number.isNaN(t.cost[i]!)) { cost[m]! += t.cost[i]!; priced[m]!++; }
    ores[m]!.add(t.c[i]!);
  }
  const room = (m: number) => t.bays[m]!.x1 - t.bays[m]!.x0 + SCREEN + 8 - SCREEN - 2 * READ_PAD;
  const figure = (m: number) => (priced[m] === 0 ? '–' : money(cost[m]!));
  const labs = (m: number) => Math.min(3, ores[m]!.size + (ores[m]!.has(3) ? 1 : 0));
  const fits = (m: number) => t.bays[m]!.held === 0 || (figure(m).length + 5) * READ_CHAR + 4 + Math.min(1, labs(m)) * READ_MARK <= room(m);
  const say = t.bays.every((_, m) => fits(m));
  const out = t.bays.map((_, m) => {
    const textW = (figure(m).length + (say ? 5 : 0)) * READ_CHAR;
    const marks = Math.max(0, Math.min(labs(m), Math.floor((room(m) - textW - 4) / READ_MARK)));
    return textW + (marks > 0 ? 4 + marks * READ_MARK : 0);
  });
  widthMemo.set(t, out);
  return out;
}

/** A downstream bay's talus of ghost beads stands at most this many rows on its crest. */
const BAY_TALUS_ROWS = 4;

/**
 * The ghosts bound for a bay downstream (R5): a short talus of ghost beads along its crest, in their
 * labs' colours, never one ring at its corner. Slots run along the crest at the gutter's pitch, each row
 * a half pitch over and a pitch shorter at each end than the one under it, clear of the readout and
 * under the nameplate, and only where an arc from this bay can come down on them; they are filled row by
 * row from the crest up (a row not filled spread evenly along it), the heaviest first. Past the last
 * slot the rest land on the topmost beads. On the plate each keeps its cost height against the drift's
 * edge, stepping upstream off another. `x, y` is where it lands on the pile, `bx, by` its bead's centre.
 */
function bayTalus(t: Targets, g: Ghosts, env: ArcEnv, m: number, qs: readonly number[]): void {
  const b = t.bays[m];
  const set = (q: number, x: number, y: number, bx: number, by: number, r: number) => { g.x[q] = x; g.y[q] = y; g.bx[q] = bx; g.by[q] = by; g.br[q] = r; };
  if (!b) { for (const q of qs) { const i = g.i[q]!; set(q, t.x[i]!, t.y[i]!, t.x[i]!, t.y[i]!, g.br[q]!); } return; }
  const r = GUTTER_R, box = readoutBox(t, m);
  if (b.drift) {
    const placed: [number, number][] = [];
    const d = b.drift, edgeAt = (y: number) => d.base - crestAt(d, y) - 1.5;
    for (const q of qs) {
      const i = g.i[q]!, lx = g.arc[q * 8]!, ly = g.arc[q * 8 + 1]!;
      let y = plateHeight(t, t.cost[i]!), x = edgeAt(y);
      // Never under the readout at the bay's top. Its height is its cost, kept wherever it can be: on the
      // drift's edge below the readout, or just right of it (by the wire), whichever an arc can come down
      // on (else the first, its arc grazing the readout's corner). Only with no room at its height, just
      // over or under the readout, on the side its arc comes from.
      if (box && x - 2 * r < box.x1 && y + r > box.y0 && y - r < box.y1 + 12) {
        const beside = box.x1 + 2 * r + 1.5, alt = ly < box.y0 ? box.y0 - r - 2 : Math.max(y, box.y1 + r + 5);
        const tries: [number, number][] = [];
        if (y - r > box.y1 + 1) tries.push([x, y]);
        if (beside + r + 0.5 <= d.base) tries.push([beside, y]);
        if (tries.length === 0) tries.push([edgeAt(alt), alt]);
        [x, y] = tries.find(([tx, ty]) => reaches(env, lx, ly, tx - r + 0.5, ty, r)) ?? tries[0]!;
      }
      // Off another bead, upstream along its height; never under the readout or just below it, where no
      // arc from over it could come down (there it shares the bead it met).
      let bx = x - r + 0.5;
      const near = () => placed.find(([px, py]) => (px - bx) ** 2 + (py - y) ** 2 < (2 * r + 0.4) ** 2);
      const shadowed = box !== null && ly < box.y0 && y + r > box.y0 - 1 && y - r < box.y1 + 12;
      for (let k = 0; k < 12 && near(); k++) {
        const next = bx - GUTTER_PITCH;
        if (box && next - r < box.x1 + 1 && next + r > box.x0 - 1 && (shadowed || (y + r > box.y0 - 1 && y - r < box.y1 + 1))) break;
        bx = next;
      }
      const met = near();
      if (met) { set(q, x, y, met[0], met[1], r); g.own[q] = 0; continue; }
      placed.push([bx, y]);
      set(q, x, y, bx, y, r);
    }
    return;
  }
  // The crest seen from above, jewels included: a bead rests on the highest point under it.
  const restOn = (x: number) => {
    let top = Infinity;
    for (let p = Math.floor(x - r); p <= Math.ceil(x + r); p++) top = Math.min(top, p >= 0 && p < env.W ? env.surf[p]! : Infinity);
    return Math.min(top, skyAt(b.sky, x, b.floor));
  };
  let lo = -1, hi = -1;
  for (let k = 0; k < b.sky.top.length; k++) if (b.sky.top[k]! < b.floor - 0.5) { if (lo < 0) lo = k; hi = k; }
  const xa = (lo < 0 ? b.x0 : b.sky.x0 + lo) + r, xb = (lo < 0 ? b.x1 : b.sky.x0 + hi) - r;
  // The launch an arc to here typically leaves from (the middle of these).
  const mid = qs[Math.floor(qs.length / 2)]!, lx = g.arc[mid * 8]!, ly = g.arc[mid * 8 + 1]!;
  const all: [number, number, number][] = [];
  for (let row = 0; row < BAY_TALUS_ROWS; row++) {
    for (let x = xa + row * GUTTER_PITCH + (row % 2) * GUTTER_PITCH / 2; x <= xb - row * GUTTER_PITCH + 1e-6; x += GUTTER_PITCH) {
      const y = restOn(x) - 0.5 - r - row * GUTTER_ROW;
      if (y - r < BAY_TOP + 1) continue;
      if (box && x + r > box.x0 - 1 && x - r < box.x1 + 1 && y + r > box.y0 - 1 && y - r < box.y1 + 1) continue;
      all.push([x, y, row]);
    }
  }
  let slots = all.filter(([x, y]) => reaches(env, lx, ly, x, y, r));
  if (slots.length === 0) slots = all;
  if (slots.length === 0) {
    // No crest to speak of: on the floor in the middle of the bay.
    const x = (b.x0 + b.x1) / 2, y = skyAt(b.sky, x, b.floor) - 1;
    qs.forEach((q, j) => { set(q, x, y, x, y - r - (j % 4) * GUTTER_ROW, r); if (j >= 4) g.own[q] = 0; });
    return;
  }
  // Row by row from the crest up; the last row filled spread evenly along it.
  const chosen: [number, number][] = [];
  const rows = [...new Set(slots.map((s) => s[2]))].sort((a, z) => a - z);
  let left = qs.length;
  for (const row of rows) {
    if (left <= 0) break;
    const these = slots.filter((s) => s[2] === row);
    const take = Math.min(left, these.length);
    for (let j = 0; j < take; j++) { const s = these[Math.floor(((j + 0.5) * these.length) / take)]!; chosen.push([s[0], s[1]]); }
    left -= take;
  }
  chosen.sort((p, z) => p[0] - z[0]);
  qs.forEach((q, j) => {
    if (j < chosen.length) {
      const [x, y] = chosen[j]!;
      set(q, x, skyAt(b.sky, x, b.floor) - 1, x, y, r);
      return;
    }
    // Past the last slot: on the talus's beads in turn, so their arcs still come down along it.
    const [x, y] = chosen[j % chosen.length]!;
    set(q, x, skyAt(b.sky, x, b.floor) - 1, x, y, r);
    g.own[q] = 0;
  });
}

/** The top of whatever rests in the pan between x0 and x1: its surface, and every grain drawn there (the dense pan's jewels too). */
function topUnder(t: Targets, x0: number, x1: number): number {
  let top = Infinity;
  if (t.sky) for (let x = Math.floor(x0); x <= Math.ceil(x1); x++) top = Math.min(top, skyAt(t.sky, x, Infinity));
  for (let i = 0; i < t.n; i++) {
    if (!(t.f[i]! & FIELD) || t.f[i]! & (HELD | MERGED)) continue;
    if (t.x[i]! + t.r[i]! >= x0 && t.x[i]! - t.r[i]! <= x1) top = Math.min(top, t.y[i]! - t.r[i]!);
  }
  return top;
}

/** An edge's caption stands this far in from the slot's line (R8). */
const CAPTION_INSET = 4;

/** The gutter's columns, and how many beads its talus holds (on the plate, where they keep their heights, a third more). */
function gutterOf(t: Targets): { cols: number; rows: number; cap: number } {
  const usable = PAD - EDGE_IN - EDGE_OUT;
  const cols = Math.max(1, Math.floor((usable - 2 * GUTTER_R) / GUTTER_PITCH) + 1);
  const rows = Math.max(2, Math.floor((TALUS_H * t.fieldH) / GUTTER_ROW));
  const cap = talusSlots(rows, cols).length;
  return { cols, rows, cap: t.mode === 'plate' ? Math.round(1.3 * cap) : cap };
}

/**
 * A talus `rows` high at the clock's edge, sloping to TALUS_TOE of that at its outer column: its
 * slots as (how far out, row), each odd row half a pitch out in the hollows of the row under it
 * (a pile, not a lattice), nearest the edge first, then lowest.
 */
function talusSlots(rows: number, cols: number): [number, number][] {
  const slots: [number, number][] = [];
  for (let col = 0; col < cols; col++) {
    const h = Math.max(1, Math.round(rows * (1 - (1 - TALUS_TOE) * (cols === 1 ? 0 : col / (cols - 1)))));
    for (let row = 0; row < h; row++) {
      const out = col * GUTTER_PITCH + (row % 2) * 0.5 * GUTTER_PITCH;
      if (out <= (cols - 1) * GUTTER_PITCH + 1e-6) slots.push([out, row]);
    }
  }
  return slots.sort((a, b) => a[0] - b[0] || a[1] - b[1]);
}

/**
 * Beyond a clock's edge (side -1 before it, 1 after): the drawn landings there, nearest in time
 * first, as a talus of beads leaning on the edge, the order in time running outward, the older
 * fainter. On the plate each keeps its cost height (moving up only to clear another), ordered across
 * the gutter by time, so the gutter shows a faint column.
 */
function gutterTalus(t: Targets, g: Ghosts, qs: number[], side: number): void {
  const k = t.clock!, n = qs.length;
  if (n === 0) return;
  const { cols, rows } = gutterOf(t);
  const floorY = t.fieldY + t.fieldH;
  const edge = side < 0 ? k.x0 - EDGE_IN - GUTTER_R : k.x1 + EDGE_IN + GUTTER_R;
  // The lowest talus that holds them all.
  let h = 1;
  while (h < rows && talusSlots(h, cols).length < n) h++;
  const slots = talusSlots(h, cols);
  const plate = t.mode === 'plate' && t.plate;
  // On the plate the rings may overlap a little where costs crowd (centres 2.2 px apart, never one pixel).
  const placed: [number, number][] = [], span = (cols - 1) * GUTTER_PITCH, near = 2.2;
  for (let r = 0; r < n; r++) {
    const q = qs[r]!;
    let x: number, y: number;
    if (plate) {
      // Across the gutter by rank in time; up only, to clear another bead, never far.
      x = edge + side * (n === 1 ? 0 : r / (n - 1)) * span;
      y = g.y[q]!;
      // Never above the field (a crowd at the top overlaps instead).
      const ceil = t.fieldY + GUTTER_R;
      for (let tries = 0; tries < 46 && y - 1 >= ceil && placed.some(([px, py]) => (px - x) ** 2 + (py - y) ** 2 < near * near); tries++) y -= 1;
      placed.push([x, y]);
    } else {
      const [out, rw] = slots[Math.min(r, slots.length - 1)]!;
      x = edge + side * out;
      y = floorY - GUTTER_R - 0.5 - rw * GUTTER_ROW - (r >= slots.length ? (r - slots.length + 1) * GUTTER_ROW : 0);
    }
    g.x[q] = x; g.y[q] = y; g.bx[q] = x; g.by[q] = y; g.br[q] = GUTTER_R;
    // The further out in time, the fainter.
    g.a[q] = 1 - 0.62 * (n === 1 ? 0 : r / (n - 1));
  }
}

/** A compartment's pile keeps this much air under the field's top: room for its count above it, and for the arcs coming in. */
export const PILE_AIR = CAPTION_PX + 5;

/** A count as the canvas writes it: grouped by thousands past 9,999 (`11,935`). */
export const countText = (n: number) => (n > 9999 ? n.toLocaleString('en-US') : String(n));

/**
 * A compartment's pile of ghosts (`box` -1: the new-strata zone's), R1: each lands in the next slot of
 * that compartment's own packing (column by column from the floor, `rows` high, at its pitch, the
 * offset rows of beads), continuing its column upward as a bead the size the grain would be there, the
 * heaviest lowest. Where the compartment has no slot left under PILE_AIR the pile is capped: the rest
 * land on its top beads without beads of their own. Every pile, capped or not, carries its own `+N`
 * (all it would take, not only the drawn). The pan is never re-laid.
 */
function pileUp(t: Targets, g: Ghosts, box: number, qs: readonly number[], total: number): void {
  const p = t.pitch, rows = Math.max(1, t.rows || Math.floor(t.fieldH / p)), beads = t.beads;
  const py = beads ? p * 0.9 : p, floorY = t.fieldY + t.fieldH;
  const x0 = box >= 0 ? t.boxes[box * 2]! : t.freshX, w = box >= 0 ? t.boxes[box * 2 + 1]! : t.freshW || 2 * p;
  const cols = Math.max(1, Math.round(w / p)), fill = box >= 0 ? (t.boxFill[box] ?? 0) : 0;
  const sides = t.kept > MANY ? SIDES_MANY : SIDES;
  const radius = (i: number) => {
    const own = beads ? Math.max(1, Math.min(BEADS[t.size[i]! & 3]!, p - BEAD_GAP)) / 2 : sides[t.size[i]! & 3]! / 2;
    return Math.max(0.8, Math.min(own * (beads ? 0.92 : 1), p / 2 - 0.45));
  };
  const slot = (k: number): [number, number] | null => {
    const c = Math.floor(k / rows), r = k % rows;
    return c >= cols ? null : [x0 + c * p + p / 2 + (beads ? (r % 2 === 0 ? -p / 4 : p / 4) : 0), floorY - r * py - p / 2];
  };
  let k = fill;
  const mine: number[] = [];
  for (const q of qs) {
    const r = radius(g.i[q]!);
    let s = slot(k);
    // (A slot up in the air kept under the field's top is skipped: the next column starts at the floor.)
    while (s && s[1] - r < t.fieldY + PILE_AIR) s = slot(++k);
    if (!s) break;
    k++;
    g.x[q] = s[0]; g.y[q] = s[1]; g.bx[q] = s[0]; g.by[q] = s[1]; g.br[q] = r;
    mine.push(q);
  }
  const rest = qs.slice(mine.length);
  if (rest.length > 0 && mine.length === 0) {
    // No slot at all: one bead on the compartment's top, over its last column.
    const q = rest.shift()!, r = radius(g.i[q]!), x = x0 + (cols - 0.5) * p, top = t.sky ? skyAt(t.sky, x, floorY) : floorY;
    const y = Math.max(t.fieldY + r + 0.5, top - r - 0.5);
    g.x[q] = x; g.y[q] = y; g.bx[q] = x; g.by[q] = y; g.br[q] = r;
    mine.push(q);
  }
  // Capped: the rest land on its topmost few beads (their arcs still fly, the sample's proportions hold).
  const tops = mine.slice().sort((a, b) => g.by[a]! - g.br[a]! - (g.by[b]! - g.br[b]!)).slice(0, 3);
  rest.forEach((q, j) => {
    const o = tops[j % tops.length]!;
    g.x[q] = g.bx[o]!; g.y[q] = g.by[o]!; g.bx[q] = g.bx[o]!; g.by[q] = g.by[o]!; g.br[q] = g.br[o]!;
    g.own[q] = 0;
  });
  // Every pile says all it would take (the drawn are a sample of it), over its top, capped or not.
  let top = Infinity, sx = 0;
  for (const q of tops) { top = Math.min(top, g.by[q]! - g.br[q]!); sx += g.bx[q]!; }
  g.labels.push({ text: `+${countText(total)}`, x: sx / tops.length, y: Math.max(t.fieldY + CAPTION_PX + 1, top - 3), align: 'center', to: box >= 0 ? boxDest(box) : PAN_FRESH });
}

/**
 * How many of `cap` draws each destination gets: in proportion to its size (largest remainder),
 * at least one for every destination that has any, never more than it has.
 */
export function allocate(sizes: readonly number[], cap: number): number[] {
  const total = sizes.reduce((s, n) => s + n, 0);
  if (total <= cap) return sizes.slice();
  const live = sizes.map((n, d) => [n, d] as const).filter(([n]) => n > 0);
  const out = sizes.map(() => 0);
  // More destinations than draws: the largest each get one.
  if (live.length >= cap) {
    live.sort((a, b) => b[0] - a[0] || a[1] - b[1]).slice(0, cap).forEach(([, d]) => { out[d] = 1; });
    return out;
  }
  const quota = sizes.map((n) => (cap * n) / total);
  let left = cap;
  for (const [n, d] of live) { out[d] = Math.min(n, Math.max(1, Math.floor(quota[d]!))); left -= out[d]!; }
  // The minimum of one can overshoot: take back from the largest above their quota.
  while (left < 0) {
    let d = -1;
    for (const [, e] of live) if (out[e]! > 1 && (d < 0 || out[e]! - quota[e]! > out[d]! - quota[d]!)) d = e;
    if (d < 0) break;
    out[d]!--; left++;
  }
  // The rest by largest remainder, ties to the larger destination, then the earlier.
  while (left > 0) {
    let d = -1;
    for (const [n, e] of live) {
      if (out[e]! >= n) continue;
      if (d < 0) { d = e; continue; }
      const re = quota[e]! - out[e]!, rd = quota[d]! - out[d]!;
      if (re > rd + 1e-9 || (Math.abs(re - rd) <= 1e-9 && sizes[e]! > sizes[d]!)) d = e;
    }
    if (d < 0) break;
    out[d]!++; left--;
  }
  return out;
}

/**
 * The `k` drawn of one destination's grains: the heaviest first, but its unpriced (the lightest)
 * get their share too, at least one when it has any and draws two or more.
 */
export function pickOf(t: Targets, list: readonly number[], k: number): number[] {
  if (k >= list.length) return list.slice();
  const heavy = (a: number, b: number) => t.mass[b]! - t.mass[a]! || a - b;
  const priced = list.filter((i) => !Number.isNaN(t.cost[i]!)).sort(heavy);
  const unpriced = list.filter((i) => Number.isNaN(t.cost[i]!)).sort(heavy);
  // On the plate a landing's height is its cost: the heaviest alone would all land in the top decade,
  // so past the dozen heaviest the rest are taken evenly through the ranks by mass.
  const take = (xs: number[], n: number) => {
    if (t.mode !== 'plate' || n >= xs.length) return xs.slice(0, n);
    const top = Math.min(n, PLATE_TOP), rest = xs.slice(top), m = n - top;
    return [...xs.slice(0, top), ...Array.from({ length: m }, (_, j) => rest[Math.floor(((j + 0.5) * rest.length) / m)]!)];
  };
  if (unpriced.length === 0 || priced.length === 0) return take(priced.length > 0 ? priced : unpriced, k);
  const share = unpriced.length / list.length;
  const u = k >= 2 ? Math.min(unpriced.length, k - 1, Math.max(1, Math.round(k * share))) : Math.round(share);
  const p = Math.min(priced.length, k - u);
  return [...take(priced, p), ...unpriced.slice(0, k - p)];
}
/** On the plate, how many of a destination's heaviest are always drawn before the rest are sampled through the ranks. */
const PLATE_TOP = 12;

/** Where a held grain goes, for the sample: a bay (its mesh index), or a part of the pan. */
const PAN_IN = -1, PAN_EARLY = -2, PAN_LATE = -3, PAN_FRESH = -4;
const boxDest = (box: number) => -10 - box;

/** Every held grain of `bay`, its route, and the landings of a sample of GHOSTS across its destinations. Memoised per answer. */
export function ghostsOf(t: Targets, bay: number): Ghosts {
  if (memo && memo.seq === t.seq && memo.bay === bay) return memo;
  let pan = 0, edge = 0;
  const bays = new Map<number, number>();
  const k = t.clock, timed = t.mode === 'when' || t.mode === 'plate';
  const byDest = new Map<number, number[]>();
  for (let i = 0; i < t.n; i++) {
    if (t.bay[i] !== bay || !(t.f[i]! & HELD)) continue;
    const to = t.route[i]!;
    let dest = to;
    if (to >= 0) bays.set(to, (bays.get(to) ?? 0) + 1);
    else {
      pan++;
      dest = PAN_IN;
      if (k && timed && t.at[i]! > 0 && (t.at[i]! < k.t0 || t.at[i]! > k.t1)) { edge++; dest = t.at[i]! < k.t0 ? PAN_EARLY : PAN_LATE; }
      else if (!timed) { const box = t.facet[i]!; dest = box >= 0 && box * 2 + 1 < t.boxes.length ? boxDest(box) : PAN_FRESH; }
    }
    let list = byDest.get(dest);
    if (!list) byDest.set(dest, (list = []));
    list.push(i);
  }
  const dests = [...byDest.keys()].sort((a, b) => b - a);
  const sizes = dests.map((d) => byDest.get(d)!.length);
  // The gutter holds a talus of so many: past it, every destination's share shrinks alike, so the proportions hold.
  const room = k && timed ? gutterOf(t).cap : Infinity;
  let cap = GHOSTS, shares = allocate(sizes, cap);
  for (let tries = 0; tries < 8; tries++) {
    let over = 1;
    dests.forEach((d, j) => { if ((d === PAN_EARLY || d === PAN_LATE) && shares[j]! > room) over = Math.min(over, room / shares[j]!); });
    if (over >= 1) break;
    cap = Math.max(1, Math.min(cap - 1, Math.floor(cap * over)));
    shares = allocate(sizes, cap);
  }
  const pick = dests.flatMap((d, j) => pickOf(t, byDest.get(d)!, shares[j]!));
  pick.sort((a, b) => t.mass[b]! - t.mass[a]! || a - b);
  const n = pick.length;
  const f32 = () => new Float32Array(n);
  const g: Ghosts = {
    seq: t.seq, bay, n, i: Int32Array.from(pick), x: f32(), y: f32(), a: new Float32Array(n).fill(1), to: new Int16Array(n),
    bx: f32(), by: f32(), br: f32(), own: new Uint8Array(n).fill(1), arc: new Float32Array(n * 8), rise: f32(), w: new Float32Array(n).fill(1), crowd: new Float32Array(n).fill(1), cut: new Float32Array(n).fill(Infinity), pan, edge, early: 0, late: 0, bays, labels: [],
  };
  for (const [d, list] of byDest) { if (d === PAN_EARLY) g.early = list.length; else if (d === PAN_LATE) g.late = list.length; }
  if (n === 0 || !t.bays[bay]) { memo = g; return g; }
  const floorY = t.fieldY + t.fieldH - 1;
  // What every arc keeps clear of, and where each leaves (before any lands: a landing in a bay is chosen where an arc can reach it).
  const env = arcEnv(t, bay);
  for (let q = 0; q < n; q++) { const [x0, y0] = launchOf(t, pick[q]!, bay, env.own); g.arc[q * 8] = x0; g.arc[q * 8 + 1] = y0; }
  // Past an edge: to the gutter's talus, in order of how far outside.
  const out: { q: number; d: number; side: number }[] = [];
  // The compartments' piles (-1 the new-strata zone's), each in its drawn order: the heaviest lowest; a bay's talus the same.
  const piles = new Map<number, number[]>(), taluses = new Map<number, number[]>();
  const sizeOf = (d: number) => byDest.get(d)?.length ?? 0;
  for (let q = 0; q < n; q++) {
    const i = pick[q]!, to = t.route[i]!, r = BEAD_R[t.size[i]! & 3]!;
    g.to[q] = to;
    g.br[q] = r;
    const land = (x: number, y: number, bx = x, by = y - r + 0.5) => { g.x[q] = x; g.y[q] = y; g.bx[q] = bx; g.by[q] = by; };
    if (to >= 0) { (taluses.get(to) ?? taluses.set(to, []).get(to)!).push(q); continue; }
    if (!k) { land(t.x[i]!, floorY); continue; }
    if (timed) {
      const at = t.at[i]! > 0 ? t.at[i]! : k.t0;
      const y = t.mode === 'plate' && t.plate ? plateHeight(t, t.cost[i]!) : -1;
      if (at < k.t0 || at > k.t1) { out.push({ q, d: at < k.t0 ? k.t0 - at : at - k.t1, side: at < k.t0 ? -1 : 1 }); g.y[q] = y >= 0 ? y : floorY; continue; }
      const x = xOf(k, at);
      if (y >= 0) land(x, y, x, y);
      else land(x, t.sky ? skyAt(t.sky, x, floorY) - 1 : floorY);
      continue;
    }
    // The compartments: the pile it would join, continuing its column upward at its own pitch; or the
    // new-strata zone's, right of the last (laid below, once every landing of a pile is known).
    const box = t.facet[i]!;
    const key = box >= 0 && box * 2 + 1 < t.boxes.length ? box : -1;
    (piles.get(key) ?? piles.set(key, []).get(key)!).push(q);
  }
  for (const [m, qs] of taluses) bayTalus(t, g, env, m, qs);
  for (const [box, qs] of piles) pileUp(t, g, box, qs, sizeOf(box < 0 ? PAN_FRESH : boxDest(box)));
  if (out.length > 0 && k) {
    for (const side of [-1, 1]) {
      const these = out.filter((o) => o.side === side).sort((a, b) => a.d - b.d || a.q - b.q);
      gutterTalus(t, g, these.map((o) => o.q), side);
      const count = side < 0 ? g.early : g.late;
      if (these.length === 0 || count === 0) continue;
      // The caption over the talus, reading into the field: inset CAPTION_INSET from the slot's line (the
      // window's edge on the right), lifted clear of the highest grain under it (R8).
      const text = `${countText(count)} ${side < 0 ? 'earlier' : 'later'}`.toUpperCase();
      const w = captionW(text), x = side < 0 ? k.x0 - PAD + CAPTION_INSET + 2 : k.x1 + PAD - CAPTION_INSET - 2, x0 = side < 0 ? x : x - w;
      let top = Infinity;
      for (const o of these) top = Math.min(top, g.by[o.q]! - g.br[o.q]!);
      top = Math.min(top, topUnder(t, x0 - 2, x0 + w + 2));
      g.labels.push({ text, x, y: Math.max(t.fieldY + CAPTION_PX + 1, top - 4), align: side < 0 ? 'left' : 'right', to: -1 });
    }
  }
  arcsOf(t, g, env);
  countLabels(t, g);
  memo = g;
  return g;
}

/**
 * Where the whole catch would go, in the lift button's order (`Lift it out: 142 to the pan, 237 to
 * BY Anthropic`): the pan, then each bay downstream. The counts on the canvas are these numbers.
 */
export function ghostCounts(g: Ghosts): { to: number; n: number }[] {
  const out = g.pan > 0 ? [{ to: -1, n: g.pan }] : [];
  for (const [m, n] of [...g.bays].sort((a, b) => a[0] - b[0])) out.push({ to: m, n });
  return out;
}

/**
 * One count per destination while the arcs show, beside where its arcs land: `+237` over a bay
 * downstream (above its beads, clear of its readout), `+142` by the pan's landings. When every one the
 * pan would take lies past one edge of its clock, that edge's caption (`142 EARLIER`) is its count. On
 * the compartments the pan's count is its piles' (pileUp), each over its own.
 */
function countLabels(t: Targets, g: Ghosts): void {
  const k = t.clock;
  const boxesOf = () => g.labels.map((l) => { const w = captionW(l.text), x = l.align === 'left' ? l.x : l.align === 'right' ? l.x - w : l.x - w / 2; return { x0: x - 2, x1: x + w + 2, y0: l.y - CAPTION_PX - 1, y1: l.y + 2 }; });
  for (const { to, n } of ghostCounts(g)) {
    const text = `+${countText(n)}`, w = captionW(text);
    if (to >= 0) {
      const b = t.bays[to];
      if (!b) continue;
      let sx = 0, c = 0, top = b.floor;
      for (let q = 0; q < g.n; q++) if (g.to[q] === to) { sx += g.bx[q]!; c++; top = Math.min(top, g.by[q]! - g.br[q]!); }
      const cx = Math.min(b.x1 - w / 2 - 1, Math.max(b.x0 + w / 2 + 1, c > 0 ? sx / c : (b.x0 + b.x1) / 2));
      // Over its beads; else over its readout, under it, or beside it: the first of these clear of it.
      const box = readoutBox(t, to), lowest = BAY_TOP + CAPTION_PX;
      const clear = (x: number, y: number) => y >= lowest && y <= b.floor && (!box || !(x + w / 2 > box.x0 - 1 && x - w / 2 < box.x1 + 1 && y + 1 > box.y0 && y - CAPTION_PX - 1 < box.y1));
      const tries: [number, number][] = [[cx, top - 5]];
      if (box) tries.push([cx, box.y0 - 3], [cx, box.y1 + CAPTION_PX + 2], [Math.min(b.x1 - w / 2, box.x1 + 2 + w / 2), Math.max(lowest, top - 5)]);
      const [x, y] = tries.find(([x, y]) => clear(x, y)) ?? [cx, Math.max(lowest, top - 5)];
      g.labels.push({ text, x, y, align: 'center', to });
      continue;
    }
    if (!k) continue;
    // On the compartments each pile says its own count: a total beside them would read as one's.
    if (t.mode !== 'when' && t.mode !== 'plate') continue;
    // All past one edge: the caption there says it.
    if ((g.early === g.pan && g.late === 0) || (g.late === g.pan && g.early === 0)) continue;
    let sx = 0, sy = 0, c = 0, drawn = 0;
    for (let q = 0; q < g.n; q++) if (g.to[q] === -1) { drawn++; if (g.bx[q]! >= k.x0 && g.bx[q]! <= k.x1) { sx += g.bx[q]!; sy += g.by[q]! - g.br[q]!; c++; } }
    // Nearly all past an edge: over that edge's caption, the two read as one note.
    const counted = (l: GhostLabel) => Number(l.text.split(' ')[0]!.replace(/,/g, ''));
    const edgeCap = g.labels.filter((l) => l.to === -1).sort((a, b) => counted(b) - counted(a))[0];
    if (edgeCap && c < 0.1 * drawn) {
      const minY = t.fieldY + CAPTION_PX + 1, y = edgeCap.y - CAPTION_PX - 3;
      if (y >= minY) { g.labels.push({ text, x: edgeCap.x, y, align: edgeCap.align, to: -1 }); continue; }
      // (No room above it at the field's top: beside it, toward the field, clear of what rests there.)
      const cw = captionW(edgeCap.text), inner = edgeCap.align === 'left' ? edgeCap.x + cw + 6 + w / 2 : edgeCap.x - cw - 6 - w / 2;
      const [x, yy] = clearSpot(t, g, w, inner, edgeCap.y, boxesOf());
      g.labels.push({ text, x, y: yy, align: 'center', to: -1 });
      continue;
    }
    // By its landings (R8): the clear spot nearest just over the middle of where they come down, clear
    // of every grain, ghost bead and count, never adrift at the ceiling.
    const [x, y] = clearSpot(t, g, w, c > 0 ? sx / c : (k.x0 + k.x1) / 2, c > 0 ? sy / c - 6 : t.fieldY + CAPTION_PX + 1, boxesOf());
    g.labels.push({ text, x, y, align: 'center', to: -1 });
  }
  spread(t, g);
}

/**
 * Where a count `w` wide stands nearest (cx, cy) (its baseline's middle) inside the pan's field, clear
 * of every grain resting there (the surface of a dense heap included), every ghost bead and every
 * count already placed. Tried on a 6 by 4 px lattice outward from there; the field's top if none is.
 */
function clearSpot(t: Targets, g: Ghosts, w: number, cx: number, cy: number, taken: { x0: number; x1: number; y0: number; y1: number }[]): [number, number] {
  const k = t.clock!, minY = t.fieldY + CAPTION_PX + 1, maxY = t.fieldY + t.fieldH - 4;
  const xLo = k.x0 + w / 2 + 2, xHi = k.x1 - w / 2 - 2;
  const clear = (x: number, y: number) => {
    const x0 = x - w / 2 - 2, x1 = x + w / 2 + 2, y0 = y - CAPTION_PX - 1, y1 = y + 3;
    if (taken.some((o) => x1 > o.x0 && x0 < o.x1 && y1 > o.y0 && y0 < o.y1)) return false;
    if (t.sky && t.mode !== 'plate') for (let px = Math.floor(x0); px <= Math.ceil(x1); px++) if (skyAt(t.sky, px, Infinity) < y1) return false;
    for (let q = 0; q < g.n; q++) if (g.bx[q]! + g.br[q]! > x0 && g.bx[q]! - g.br[q]! < x1 && g.by[q]! + g.br[q]! > y0 && g.by[q]! - g.br[q]! < y1) return false;
    let hit = false;
    const visit = (i: number) => { if (!hit && t.f[i]! & FIELD && !(t.f[i]! & (HELD | MERGED)) && t.x[i]! + t.r[i]! > x0 && t.x[i]! - t.r[i]! < x1 && t.y[i]! + t.r[i]! > y0 && t.y[i]! - t.r[i]! < y1) hit = true; };
    if (t.grid) eachIn(t.grid, x0 - 8, y0 - 8, x1 + 8, y1 + 8, visit);
    else for (let i = 0; i < t.n && !hit; i++) visit(i);
    return !hit;
  };
  const x0 = Math.min(xHi, Math.max(xLo, cx)), y0 = Math.min(maxY, Math.max(minY, cy));
  for (let ring = 0; ring <= 60; ring++) {
    // The ring of lattice points `ring` steps out, nearest first.
    const pts: [number, number, number][] = [];
    for (let a = -ring; a <= ring; a++) for (const b of [-ring, ring]) { pts.push([a, b, 0]); if (Math.abs(a) !== ring) pts.push([b, a, 0]); }
    for (const p of pts) p[2] = (p[0] * 6) ** 2 + (p[1] * 4) ** 2;
    pts.sort((p, q) => p[2] - q[2] || p[1] - q[1]);
    for (const [a, b] of pts) {
      const x = x0 + a * 6, y = y0 + b * 4;
      if (x < xLo || x > xHi || y < minY || y > maxY) continue;
      if (clear(x, y)) return [x, y];
    }
  }
  return [x0, minY];
}

/** Counts that would overlap step apart: a later one up a line where there is room, else along. */
function spread(t: Targets, g: Ghosts): void {
  const minY = t.fieldY + CAPTION_PX + 1;
  const boxOf = (l: GhostLabel) => { const w = captionW(l.text), x = l.align === 'left' ? l.x : l.align === 'right' ? l.x - w : l.x - w / 2; return { x0: x - 2, x1: x + w + 2, y0: l.y - CAPTION_PX - 1, y1: l.y + 2 }; };
  const meets = (a: ReturnType<typeof boxOf>, b: ReturnType<typeof boxOf>) => a.x0 < b.x1 && b.x0 < a.x1 && a.y0 < b.y1 && b.y0 < a.y1;
  for (let j = 1; j < g.labels.length; j++) {
    const l = g.labels[j]!;
    for (let tries = 0; tries < 12; tries++) {
      const me = boxOf(l), other = g.labels.slice(0, j).map(boxOf).find((o) => meets(me, o));
      if (!other) break;
      if (other.y0 - 3 >= minY && l.to !== -1) l.y = other.y0 - 3;
      else l.x += other.x1 - me.x0 + 1;
    }
  }
}

// ---- The arcs -----------------------------------------------------------------------------------

/** The arcs' ceiling: under the nameplates over the bays, the field band's top over the pan. */
const NAMEPLATE_GAP = 3, FIELD_GAP = 1;
/** Clearance over a surface, and how close to an end a surface may come (it is where the arc starts or lands). */
const CLEAR = 1.5, END_FREE = 2.5, CEIL_MARGIN = 1;
/** The sum of coincident arcs' ink is capped near this alpha. */
export const BEAM_CAP = 0.5;

/** A bay's surface seen from above at each whole px from x0 (its crest, its jewels; on the plate its drift's silhouette). */
function bayTop(t: Targets, m: number): { x0: number; top: Float32Array } {
  const b = t.bays[m]!, x0 = Math.floor(b.x0), top = new Float32Array(Math.ceil(b.x1) - x0 + 2).fill(b.floor + 1);
  if (b.drift) {
    const s = b.drift;
    for (let k = 0; k < s.n; k++) {
      // (A sliver of a few dear grains against the wire is no wall.)
      const reach = s.tops[(s.layers - 1) * s.n + k]!;
      if (reach < 2.5) continue;
      const y = s.s0 + k * s.ds;
      for (let x = Math.max(x0, Math.ceil(s.base - reach)); x <= Math.min(x0 + top.length - 1, s.base); x++) top[x - x0] = Math.min(top[x - x0]!, y);
    }
  } else for (let k = 0; k < top.length; k++) top[k] = Math.min(top[k]!, skyAt(b.sky, x0 + k, b.floor + 1));
  // Its beads (a small catch's, the crest's and the plate's jewels) by their tops.
  for (let i = 0; i < t.n; i++) {
    if (t.bay[i] !== m || !(t.f[i]! & JEWEL)) continue;
    const r = t.r[i]!;
    for (let x = Math.ceil(t.x[i]! - r); x <= Math.floor(t.x[i]! + r); x++) if (x >= x0 && x < x0 + top.length) top[x - x0] = Math.min(top[x - x0]!, t.y[i]! - r);
  }
  return { x0, top };
}

/**
 * Where an arc leaves: the crest above the grain's place (a crest jewel's own top), or just right of
 * the readout if that is above it. The plate's drift lies on its side, its crest facing upstream and its
 * foot on the wire: there each grain leaves from the foot at its own cost height, so the fan keeps cost.
 */
function launchOf(t: Targets, i: number, m: number, surf: { x0: number; top: Float32Array }): [number, number] {
  const b = t.bays[m]!, at = (x: number) => surf.top[Math.round(x) - surf.x0] ?? b.floor;
  if (b.drift) {
    // (Every bay's readout stands at its top, in one band: one leaving inside that band, with bays
    // downstream to pass, leaves just above it, so it can pass over their readouts.)
    let y = t.y[i]!;
    const down = t.bays.map((_, k) => (k > m ? readoutBox(t, k) : null)).filter((x): x is NonNullable<typeof x> => x !== null);
    if (down.length > 0) {
      const top = Math.min(...down.map((x) => x.y0)), bottom = Math.max(...down.map((x) => x.y1));
      if (y > top - 3 && y < bottom + 6) y = top - 3;
    }
    return [b.drift.base + 0.5, y];
  }
  let x = Math.min(b.x1 - 0.5, Math.max(b.x0 + 0.5, t.x[i]!));
  const box = readoutBox(t, m);
  if (box && x >= box.x0 - 2 && x <= box.x1 + 2 && at(x) > box.y0 && box.x1 + 3 < b.x1 - 1) {
    x = box.x1 + 3 + hash(i, 11) * (b.x1 - 1 - box.x1 - 3);
  }
  return [x, Math.min(at(x), b.floor) - 0.5];
}

/** A cubic's point at u (one coordinate). */
const cub = (a: number, b: number, c: number, d: number, u: number) => { const v = 1 - u; return v * v * v * a + 3 * v * v * u * b + 3 * v * u * u * c + u * u * u * d; };

/** How high an arc rises above its higher end: with the distance it sails (a hop low, a sail across the pan high), lower for the dear. */
export function liftFor(dx: number, span: number, room: number, mass: number): number {
  const reach = Math.min(1, Math.max(0, Math.abs(dx) / Math.max(1, span)));
  return Math.max(4, room * Math.pow(reach, 0.6) * Math.max(0.5, 1 / Math.sqrt(Math.max(1, mass))));
}

/** The least an arc rises over its higher end (px): a hop, never a slide; a long flight a little more, never a skim along a flat top. */
export const MIN_RISE = 2.5;
export const minRise = (dx: number) => Math.max(MIN_RISE, Math.min(10, 0.02 * Math.abs(dx)));
/** The farthest arcs' apexes stay this share of their room under the ceiling: a band, never a run along it. */
const TOP_SHARE = 0.94;
/** A bundle to one place fans its apexes by rank over this much (px) per arc, at most FAN_MAX: a spray of rays, apexes apart. */
const FAN_PER = 0.8, FAN_MAX = 36;
/** Arcs landing in the pan in the window are a bundle when their landings are within this many px. */
const BUNDLE_W = 48;
/** An arc cut short of a column it cannot clear ends this far (px of its length) before it. */
const CUT_PX = 6;
/** Two apexes of one bundle stand at least this far apart in height (px), where the room allows. */
const APEX_GAP = 0.6;

/** The bulge (px, at the chord's middle) of the parabola through two ends that rises `lift` over the higher one. */
export function bulgeFor(dy: number, lift: number): number {
  const s = Math.abs(dy) / 2 + Math.max(0, lift);
  return 2 * s + Math.sqrt(Math.max(0, 4 * s * s - dy * dy));
}
/** How far a parabola of bulge `A` rises over its higher end (0 when its apex is that end). */
export function liftOf(dy: number, A: number): number {
  if (A <= Math.abs(dy)) return 0;
  return -Math.abs(dy) / 2 + A / 4 + (dy * dy) / (4 * A);
}


/** What an arc must keep clear of, for one hovered bay: built once, asked of every arc and every landing tried. */
interface ArcEnv {
  W: number;
  /** The surfaces seen from above (bays' crests and jewels, the pan's heap or columns), at each px. */
  surf: Float32Array;
  /** Bodies to pass over or under: readouts (a box) and drifts on their side (a span at each px). */
  bodies: { x0: number; x1: number; y0: number; y1: number; span?: Float32Array }[];
  panLeft: number;
  ceil0: (x: number) => number;
  span: number;
  /** The launching bay's surface. */
  own: { x0: number; top: Float32Array };
  /** Where along an arc it is tested: half crowd toward both ends, where it meets the crest it leaves and what it lands on. */
  U: number[];
}

function arcEnv(t: Targets, bay: number): ArcEnv {
  const W = Math.max(1, Math.ceil(t.width)) + 2;
  const surf = new Float32Array(W).fill(Infinity);
  const put = (x0: number, top: ArrayLike<number>) => { for (let k = 0; k < top.length; k++) { const x = x0 + k; if (x >= 0 && x < W) surf[x] = Math.min(surf[x]!, top[k]!); } };
  const tops = t.bays.map((b, m) => (b.mode === 'none' ? null : bayTop(t, m)));
  tops.forEach((s, m) => { if (s && !t.bays[m]!.drift) put(s.x0, s.top); });
  // The pan's heap or columns (not the plate's scatter, which arcs fly through like the sky).
  if (t.sky && t.mode !== 'plate') put(Math.round(t.sky.x0), t.sky.top);
  // A drift on its side is no surface seen from above: an arc may pass beside it at any height its
  // reach leaves clear, so each is a body, its span at each px (a drift's own arcs leave from its foot
  // on the wire, rightwards: its body is behind them).
  const bodies: ArcEnv['bodies'] = [];
  for (const [m, b] of t.bays.entries()) {
    if (!b.drift || m === bay) continue;
    const d = b.drift, xa = Math.floor(b.x0) - 2, xb = Math.ceil(d.base) + 2, span = new Float32Array((xb - xa + 1) * 2).fill(NaN);
    for (let k = 0; k < d.n; k++) {
      const reach = crestAt(d, d.s0 + k * d.ds);
      if (reach < 2.5) continue;
      const y = d.s0 + k * d.ds;
      for (let x = Math.max(xa, Math.floor(d.base - reach - CLEAR)); x <= Math.min(xb, Math.ceil(d.base + CLEAR)); x++) {
        const o = (x - xa) * 2;
        span[o] = Number.isNaN(span[o]!) ? y : Math.min(span[o]!, y);
        span[o + 1] = Number.isNaN(span[o + 1]!) ? y : Math.max(span[o + 1]!, y);
      }
    }
    bodies.push({ x0: xa, x1: xb, y0: 0, y1: 0, span });
  }
  for (const box of t.bays.map((_, m) => readoutBox(t, m))) if (box) bodies.push({ x0: box.x0 - 1, x1: box.x1 + 1, y0: box.y0 - 1, y1: box.y1 + 1 });
  const panLeft = t.clock ? t.clock.x0 - PAD : t.width;
  // (On the plate every readout stands at its bay's top, under the nameplate: there the arcs may use the
  // field band up to its top over the bays too, or nothing high could pass a bay.)
  const ceil0 = (x: number) => (x < panLeft && t.mode !== 'plate' ? BAY_TOP - NAMEPLATE_GAP : t.fieldY + FIELD_GAP);
  const S = 32, U: number[] = [];
  for (let s = 1; s < 2 * S - 1; s++) U.push(s < S ? (1 - Math.cos((Math.PI * s) / S)) / 2 : (s - S + 0.5) / (S - 1));
  return { W, surf, bodies, panLeft, ceil0, span: Math.max(1, t.width - t.bays[0]!.x0), own: tops[bay] ?? { x0: 0, top: new Float32Array(1) }, U };
}

/**
 * An arc's tilts, tried in order: 0 a parabola with an upright axis (its control point midway across),
 * then its control point moved toward the landing (1: straight over it) or toward the launch (-1), a
 * parabola still, whose fall is steeper at the end, or whose climb is steeper at the start: so an arc
 * can drop past a readout into the slot beside it, or leave a crest steeply over a readout beside it.
 */
const TILTS = [0, 0.35, -0.35, 0.7, -0.7, 1, -1] as const;

/** Where an arc of this tilt is across at u (a quadratic's x, its control `0.5 + tilt / 2` of the way). */
const acrossAt = (x0: number, D: number, tilt: number, u: number) => x0 + D * (2 * u * (1 - u) * (0.5 + tilt / 2) + u * u);

type Free = { parts: [number, number][]; clean: boolean; tilt: number; grazes?: boolean };

/**
 * The bulges of the parabolas from (x0, y0) to (x3, y3) that keep clear of everything (`clean`), at
 * the first tilt that has any; or, when none does, the upper part of those at no tilt that cross no
 * readout under the ceiling (a graze of a surface is better than a readout: a pan with no headroom
 * over its columns is flown over, high, as a fan); or else the one that meets least; as intervals of
 * A, lowest first.
 */
function freeBulges(env: ArcEnv, x0: number, y0: number, x3: number, y3: number, end: number): Free {
  let best: Free | null = null, least = Infinity, grazing: Free | null = null;
  for (const tilt of TILTS) {
    const f = freeAt(env, x0, y0, x3, y3, end, tilt);
    if (f.clean) return f;
    if (f.grazes) { grazing ??= f; continue; }
    // None clean (a slot no parabola can reach unscathed): of a few arcs at each tilt under the ceiling,
    // the one that meets least, a readout weighed far over a crest (a crest grazed, never a readout's text).
    const a0 = bulgeFor(y3 - y0, minRise(x3 - x0)), a1 = Math.max(a0, f.parts[f.parts.length - 1]![1]);
    for (let k = 0; k <= 15; k++) {
      const A = a0 + ((a1 - a0) * k) / 15, met = missesOf(env, x0, y0, x3, y3, end, tilt, A);
      if (met < least) { least = met; best = { parts: [[A, A]], clean: false, tilt }; }
    }
  }
  return grazing ?? best!;
}

/** How much an arc meets on its way: its samples inside a surface or a drift, and inside a readout (forty each). */
function missesOf(env: ArcEnv, x0: number, y0: number, x3: number, y3: number, end: number, tilt: number, A: number): number {
  let n = 0;
  for (const u of env.U) {
    const x = acrossAt(x0, x3 - x0, tilt, u), y = y0 + (y3 - y0) * u - A * u * (1 - u);
    const ends = Math.abs(x - x0) < END_FREE || Math.abs(x - x3) < end + END_FREE, xi = Math.round(x);
    if (!ends && xi >= 0 && xi < env.W && y > env.surf[xi]! - CLEAR) n++;
    for (const o of env.bodies) {
      if (x < o.x0 || x > o.x1) continue;
      if (!o.span) { if (y > o.y0 && y < o.y1) n += 40; continue; }
      const at = (xi - o.x0) * 2;
      if (!ends && !Number.isNaN(o.span[at]!) && y > o.span[at]! - CLEAR && y < o.span[at + 1]! + CLEAR) n++;
    }
  }
  return n;
}

function freeAt(env: ArcEnv, x0: number, y0: number, x3: number, y3: number, end: number, tilt: number): Free {
  const { W, surf, bodies, panLeft, ceil0, U } = env;
  const D = x3 - x0, dy = y3 - y0;
  // (On the plate a bay's dearest can rest above its nameplate's foot: an arc from one may start up there.)
  const reach = Math.min(ceil0(x0) <= y0 ? Infinity : y0 - 6, ceil0(x3) <= y3 ? Infinity : y3 - 6);
  const ceil = (x: number) => (x < panLeft ? Math.min(ceil0(x), reach) : ceil0(x));
  let aCeil = Infinity, aSurf = 0;
  const over = new Float64Array(bodies.length).fill(-Infinity), under = new Float64Array(bodies.length).fill(Infinity), met = new Uint8Array(bodies.length);
  for (const u of U) {
    const x = acrossAt(x0, D, tilt, u), lin = y0 + dy * u, b = u * (1 - u);
    aCeil = Math.min(aCeil, (lin - ceil(x) - CEIL_MARGIN) / b);
    // (Where it leaves and lands it touches a surface, or a drift's edge: those are not met there. A
    // readout is, right up to the landing.)
    const ends = Math.abs(x - x0) < END_FREE || Math.abs(x - x3) < end + END_FREE;
    const xi = Math.round(x);
    if (!ends && xi >= 0 && xi < W && surf[xi]! < Infinity) aSurf = Math.max(aSurf, (lin - surf[xi]! + CLEAR) / b);
    for (let k = 0; k < bodies.length; k++) {
      const o = bodies[k]!;
      if (x < o.x0 || x > o.x1 || (ends && o.span)) continue;
      let top = o.y0, bottom = o.y1;
      if (o.span) {
        const at = (Math.round(x) - o.x0) * 2;
        top = o.span[at]!; bottom = o.span[at + 1]!;
        if (Number.isNaN(top)) continue;
        top -= CLEAR; bottom += CLEAR;
      }
      met[k] = 1;
      over[k] = Math.max(over[k]!, (lin - top) / b);
      under[k] = Math.min(under[k]!, (lin - bottom) / b);
    }
  }
  const aMin = bulgeFor(dy, minRise(D));
  // What is free: [low, high] less each body's gap (under it ..< over it).
  const cut = (lo: number, hi: number): [number, number][] => {
    let parts: [number, number][] = hi >= lo ? [[lo, hi]] : [];
    for (let k = 0; k < bodies.length; k++) {
      if (!met[k] || under[k]! >= over[k]!) continue;
      parts = parts.flatMap(([a, z]): [number, number][] => [...(a < under[k]! ? [[a, Math.min(z, under[k]!)] as [number, number]] : []), ...(z > over[k]! ? [[Math.max(a, over[k]!), z] as [number, number]] : [])]);
    }
    return parts.filter(([a, z]) => z >= a);
  };
  const parts = cut(Math.max(aMin, aSurf), aCeil);
  if (parts.length > 0) return { parts, clean: true, tilt };
  // Nothing clears every surface under the ceiling: the highest free arcs (a graze is better than a readout).
  const all = cut(aMin, aCeil);
  if (all.length > 0) { const [a, z] = all[all.length - 1]!; return { parts: [[a + 0.5 * (z - a), z]], clean: false, tilt, grazes: true }; }
  // Not even that: the highest under the ceiling, which clips a readout's corner by its landing rather
  // than running through it.
  return { parts: aCeil > aMin ? [[aMin + 0.9 * (aCeil - aMin), aCeil]] : [[aMin, aMin]], clean: false, tilt };
}

/** Whether an arc from (x0, y0) can come down cleanly on a bead at (x, y) of radius r. */
const reaches = (env: ArcEnv, x0: number, y0: number, x: number, y: number, r: number) => freeBulges(env, x0, y0, x, y - r, r).clean;

/**
 * Every drawn ghost's arc (R3): from its launch on the crest to its bead's top, one parabola (a single
 * apex, no flat run), chosen among those that clear every surface on its way (the bays' crests, the
 * pan's heap and columns, a drift on its side) and never cross a readout or the ceiling. Within what is
 * free its apex height follows the distance it sails (a hop low, a sail across the pan high, lower for
 * the dear), the farthest kept a band under the ceiling, never on it: a curve that would rise past
 * the ceiling is scaled down whole, not clipped. Arcs bound for one place (a bay, a gutter, a
 * compartment, a stretch of the pan) fan their apexes by rank, the nearer landing lower, so a bundle is
 * a spread of rays, not a rope.
 *
 * A parabola through both ends is `y(u) = lin(u) - A·u(1-u)`, x linear in u: every constraint at a
 * sample is a bound on its bulge A (the ceiling an upper one, a surface a lower one, a readout or a
 * drift a gap: over it or under it), so what is free is a few intervals, found exactly at the samples.
 */
function arcsOf(t: Targets, g: Ghosts, env: ArcEnv): void {
  if (g.n === 0 || !t.bays[g.bay]) return;
  const W = env.W;
  const free: number[][] = [];
  const natural = new Float32Array(g.n), tilts = new Float32Array(g.n);
  for (let q = 0; q < g.n; q++) {
    const i = g.i[q]!, x0 = g.arc[q * 8]!, y0 = g.arc[q * 8 + 1]!;
    // (Arcs sharing a capped pile's top bead come down across its top, not on one point.)
    const dx = g.own[q] ? 0 : ((q % 5) - 2) * Math.min(0.7, g.br[q]! / 2.5);
    const x3 = g.bx[q]! + dx, y3 = g.by[q]! - Math.sqrt(Math.max(0, g.br[q]! ** 2 - dx * dx));
    g.arc[q * 8 + 6] = x3; g.arc[q * 8 + 7] = y3;
    const { parts, tilt } = freeBulges(env, x0, y0, x3, y3, g.br[q]!);
    tilts[q] = tilt;
    // As lifts over the higher end (monotone in the bulge).
    free.push(parts.flatMap(([a, z]) => [liftOf(y3 - y0, a), liftOf(y3 - y0, z)]));
    natural[q] = Math.pow(Math.min(1, Math.abs(x3 - x0) / env.span), 0.6) * Math.max(0.5, 1 / Math.sqrt(Math.max(1, t.mass[i]!)));
  }
  // The bundles: arcs bound for one place, ranked by where their distance and weight put them, each
  // given its share of a fan centred there; then, apex by apex from the lowest, none within APEX_GAP of
  // the one under it (raised a little where its room allows).
  const groupOf = (q: number) => {
    const to = g.to[q]!;
    if (to >= 0) return `b${to}`;
    const x = g.bx[q]!, k = t.clock;
    if (k && x < k.x0) return 'early';
    if (k && x > k.x1) return 'late';
    if (t.mode !== 'when' && t.mode !== 'plate') return `c${t.facet[g.i[q]!]}`;
    return `p${Math.floor(x / BUNDLE_W)}`;
  };
  const groups = new Map<string, number[]>();
  for (let q = 0; q < g.n; q++) { const k = groupOf(q); (groups.get(k) ?? groups.set(k, []).get(k)!).push(q); }
  const lift = new Float32Array(g.n), top = new Float32Array(g.n);
  /** A lift from a measure along an arc's free room, across its free intervals in order. */
  const liftAt = (parts: number[], v: number) => {
    for (let k = 0; k < parts.length; k += 2) {
      const w = parts[k + 1]! - parts[k]!;
      if (v <= w) return parts[k]! + Math.max(0, v);
      v -= w;
    }
    return parts[parts.length - 1]!;
  };
  for (const qs of groups.values()) {
    qs.sort((p, q) => natural[p]! - natural[q]! || g.arc[q * 8 + 7]! - g.arc[p * 8 + 7]! || p - q);
    const n = qs.length;
    qs.forEach((q, j) => {
      const parts = free[q]!;
      let room = 0;
      for (let k = 0; k < parts.length; k += 2) room += parts[k + 1]! - parts[k]!;
      // The fan: px per arc, never more than the room.
      const fan = Math.min(FAN_MAX, FAN_PER * (n - 1), 0.9 * room);
      const centre = Math.min(room - fan / 2 - 0.1, Math.max(fan / 2 + 0.1, TOP_SHARE * natural[q]! * room));
      lift[q] = liftAt(parts, Math.max(0, Math.min(room, n === 1 ? centre : centre + (j / (n - 1) - 0.5) * fan)));
      top[q] = parts[parts.length - 1]!;
    });
    // Apart: from the lowest apex up, each at least APEX_GAP over the one before (where its room allows).
    const hi = (q: number) => Math.min(g.arc[q * 8 + 1]!, g.arc[q * 8 + 7]!);
    const byApex = qs.slice().sort((p, q) => hi(q) - lift[q]! - (hi(p) - lift[p]!));
    for (let k = 1; k < byApex.length; k++) {
      const p = byApex[k - 1]!, q = byApex[k]!, want = hi(q) - (hi(p) - lift[p]! - APEX_GAP);
      if (lift[q]! < want && want <= top[q]!) lift[q] = want;
    }
  }
  for (let q = 0; q < g.n; q++) {
    const o = q * 8, x0 = g.arc[o]!, y0 = g.arc[o + 1]!, x3 = g.arc[o + 6]!, y3 = g.arc[o + 7]!;
    const A = bulgeFor(y3 - y0, lift[q]!), xm = x0 + (x3 - x0) * (0.5 + tilts[q]! / 2), ym = (y0 + y3) / 2 - A / 2;
    g.arc[o + 2] = x0 + (2 / 3) * (xm - x0); g.arc[o + 3] = y0 + (2 / 3) * (ym - y0);
    g.arc[o + 4] = x3 + (2 / 3) * (xm - x3); g.arc[o + 5] = y3 + (2 / 3) * (ym - y3);
    g.rise[q] = liftOf(y3 - y0, A);
  }
  // On the compartments an arc that would run into a column it cannot clear is drawn only up to CUT_PX
  // short of it (the draw fades it out before there): never in pieces through the gaps between columns.
  if (t.mode !== 'when' && t.mode !== 'plate' && t.sky) {
    const sky = t.sky;
    for (let q = 0; q < g.n; q++) {
      const o = q * 8, x3 = g.arc[o + 6]!;
      let s = 0, px = g.arc[o]!, py = g.arc[o + 1]!;
      for (let k = 1; k <= 480; k++) {
        const u = k / 480, x = cub(g.arc[o]!, g.arc[o + 2]!, g.arc[o + 4]!, g.arc[o + 6]!, u), y = cub(g.arc[o + 1]!, g.arc[o + 3]!, g.arc[o + 5]!, g.arc[o + 7]!, u);
        const was = s;
        s += Math.hypot(x - px, y - py); px = x; py = y;
        if (Math.abs(x - x3) < g.br[q]! + END_FREE) break;
        // (Inside it, not a graze over its top: a clean arc keeps CLEAR over it at its samples.)
        const top = skyAt(sky, x, Infinity);
        if (top < t.fieldY + t.fieldH - 0.5 && y > top + 0.5) { g.cut[q] = Math.max(0, was - CUT_PX); break; }
      }
    }
  }
  // Where arcs run together, each takes a share of the ink, so their sum stays near BEAM_CAP: every arc
  // is laid on a 3 px grid past the first few px it flies (where its ink ramps in), and its share follows
  // how many others share its cells.
  const C = 3, cols = Math.ceil(W / C) + 1, rows = Math.ceil((t.fieldY + t.fieldH + 40) / C) + 1;
  const count = new Uint16Array(cols * rows), mark = new Int32Array(cols * rows).fill(-1), cells: number[][] = [];
  const NS = 48;
  for (let q = 0; q < g.n; q++) {
    const mine: number[] = [], o = q * 8;
    let s = 0, px = g.arc[o]!, py = g.arc[o + 1]!;
    for (let k = 1; k <= NS; k++) {
      const u = k / NS, x = cub(g.arc[o]!, g.arc[o + 2]!, g.arc[o + 4]!, g.arc[o + 6]!, u), y = cub(g.arc[o + 1]!, g.arc[o + 3]!, g.arc[o + 5]!, g.arc[o + 7]!, u);
      s += Math.hypot(x - px, y - py); px = x; py = y;
      if (s < RAMP_PX / 2) continue;
      const cx = Math.floor(x / C), cy = Math.floor(y / C);
      if (cx < 0 || cy < 0 || cx >= cols || cy >= rows) continue;
      const c = cy * cols + cx;
      if (mark[c] === q) continue;
      mark[c] = q; count[c]!++; mine.push(c);
    }
    cells.push(mine);
  }
  for (let q = 0; q < g.n; q++) {
    const mine = cells[q]!;
    let sum = 0;
    for (const c of mine) sum += count[c]!;
    const c = mine.length === 0 ? 1 : sum / mine.length;
    g.crowd[q] = c;
    const a = c <= 1 ? ARC_PEAK : Math.min(ARC_PEAK, 1 - Math.pow(1 - BEAM_CAP, 1 / c));
    // A share too faint to draw is thinned instead: a fixed part of the bundle is drawn at the least
    // visible ink, the rest not at all, so the bundle's sum is the same and some strands still show.
    g.w[q] = a >= ARC_MIN ? a / ARC_PEAK : hash(g.i[q]!, 13) < a / ARC_MIN ? ARC_MIN / ARC_PEAK : 0;
  }
}
/** An arc's ink where it lands, before its share (the draw's light-scheme top; dark is a little higher), and the least drawn. */
const ARC_PEAK = 0.42, ARC_MIN = 0.12;
/** An arc's ink ramps in over this much of its length from the crest (px), R4: a short hop is as visible as a long sail. */
export const RAMP_PX = 24;

/** A ghost set's summary for the probe: `pan:142,bay1:237,edge:120`. */
export function ghostSummary(g: Ghosts | null): string {
  if (!g) return '';
  const parts = [`pan:${g.pan}`];
  for (const [m, c] of [...g.bays].sort((a, b) => a[0] - b[0])) parts.push(`bay${m}:${c}`);
  parts.push(`edge:${g.edge}`);
  return parts.join(',');
}

export function resetGhosts(): void { memo = null; strokesMemo = null; }

// ---- The stroke -----------------------------------------------------------------------------------

/** Each arc is drawn as this many pieces (RAMP_SEGS of them over its first RAMP_PX), its ink in this many steps; a bead's ring in RING_LEVELS. */
export const ARC_SEGS = 10, RAMP_SEGS = 6, ARC_LEVELS = 16, RING_LEVELS = 8;

/** An arc's ink by how far along its ramp it is (0 at the crest, 1 at RAMP_PX and beyond): faint where it leaves, full soon after. */
export const arcRamp = (f: number) => 0.1 + 0.9 * Math.min(1, Math.max(0, f));

/** A cut arc fades out over this share of what is drawn of it, at most FADE_PX: its rise shows, then it is gone before the column. */
const FADE_SHARE = 0.6, FADE_PX = 48;
/** The least ink a drawn arc carries at full ramp (a share of ARC_PEAK), R4: a thinned bundle's strands still show. */
export const ARC_FLOOR = ARC_MIN / ARC_PEAK;

/**
 * Dark mode adds the arcs' light (`lighter`), so a crowd's sum grows with each one: an arc's share
 * there is the cap split evenly (BEAM_CAP / crowd), against the paper's share of the same crowd.
 */
export const darkShare = (crowd: number) => (crowd <= 1 ? 1 : Math.min(1, BEAM_CAP / crowd / (1 - Math.pow(1 - BEAM_CAP, 1 / crowd))));

/**
 * The fan as strokes: every arc cut into ARC_SEGS cubic pieces (`seg`, 8 numbers each), the first
 * RAMP_SEGS over its first RAMP_PX of length and the rest evenly over what is left (a hop shorter than
 * twice that is cut evenly), each piece's ink a step of ARC_LEVELS by the length it has flown, and the
 * pieces bucketed by ore and step (`arcAt[arcStart[b]..arcStart[b+1]]`, b = ore * ARC_LEVELS + step - 1),
 * so the whole fan is at most a few dozen strokes. Rings the same, by ore and RING_LEVELS. With many
 * steps and butt ends the grade has no visible joins.
 */
export interface GhostStrokes {
  seg: Float32Array; arcAt: Int32Array; arcStart: Int32Array; ringAt: Int32Array; ringStart: Int32Array;
  /** Per arc its apex (x, y; NaN where its apex is an end or is not drawn), and the apexes bucketed as the pieces are. */
  apex: Float32Array; apexAt: Int32Array; apexStart: Int32Array;
}

/**
 * The arcs are construction lines, drafted: a hairline dash of this on and off (px). Its period is the
 * ramp's piece (RAMP_PX / RAMP_SEGS), and the pieces past the ramp are cut at whole periods, so the
 * dash runs on unbroken from one piece to the next.
 */
export const DASH = [2.25, 1.75] as const;
export const DASH_PERIOD = DASH[0] + DASH[1];
/** The tick across each arc at its apex: this long (px), square to the arc (upright, as the arc is level there). */
export const APEX_TICK = 4;
let strokesMemo: { g: Ghosts; dark: boolean; s: GhostStrokes } | null = null;

export function ghostStrokes(t: Targets, g: Ghosts, colours = 4, dark = false): GhostStrokes {
  if (strokesMemo && strokesMemo.g === g && strokesMemo.dark === dark) return strokesMemo.s;
  const K = ARC_SEGS, seg = new Float32Array(g.n * K * 8);
  const P = (o: number, u: number, d: number) => cub(g.arc[o + d]!, g.arc[o + d + 2]!, g.arc[o + d + 4]!, g.arc[o + d + 6]!, u);
  const dP = (o: number, u: number, d: number) => {
    const v = 1 - u, a = g.arc;
    return 3 * (v * v * (a[o + d + 2]! - a[o + d]!) + 2 * v * u * (a[o + d + 4]! - a[o + d + 2]!) + u * u * (a[o + d + 6]! - a[o + d + 4]!));
  };
  const arcB = new Int32Array(g.n * K).fill(-1), ringB = new Int32Array(g.n), apexB = new Int32Array(g.n).fill(-1), apex = new Float32Array(g.n * 2);
  const NS = 64, len = new Float32Array(NS + 1);
  for (let q = 0; q < g.n; q++) {
    const i = g.i[q]!, o = q * 8, col = Math.min(colours - 1, t.c[i]!);
    // Its length along u, to cut it by length.
    for (let k = 1; k <= NS; k++) len[k] = len[k - 1]! + Math.hypot(P(o, k / NS, 0) - P(o, (k - 1) / NS, 0), P(o, k / NS, 1) - P(o, (k - 1) / NS, 1));
    // (A cut arc is drawn only so far, and fades out over the last of that.)
    const cut = g.cut[q]!, total = Math.min(len[NS]!, cut), fadeOut = (sv: number) => (cut === Infinity ? 1 : Math.max(0, Math.min(1, (cut - sv) / Math.max(1, Math.min(FADE_PX, FADE_SHARE * cut)))));
    const uAt = (s: number) => {
      if (s <= 0) return 0;
      if (s >= len[NS]!) return 1;
      let k = 1;
      while (k < NS && len[k]! < s) k++;
      return (k - 1 + (s - len[k - 1]!) / Math.max(1e-6, len[k]! - len[k - 1]!)) / NS;
    };
    // Past the ramp, cut at whole dash periods (the last piece ends where the arc does).
    const cutAt = (k: number) => (total < 2 * RAMP_PX ? (k / K) * total : k <= RAMP_SEGS ? (k / RAMP_SEGS) * RAMP_PX
      : k >= K ? total : Math.min(total, RAMP_PX + Math.round((((k - RAMP_SEGS) / (K - RAMP_SEGS)) * (total - RAMP_PX)) / DASH_PERIOD) * DASH_PERIOD));
    // The dear a little stronger; a crowd shares its ink (less in the dark, where it adds); past an edge
    // the older fainter; never under the floor while it is drawn at all.
    const share = g.w[q]! * (dark ? darkShare(g.crowd[q]!) : 1);
    const ink = share <= 0 ? 0 : Math.max(ARC_FLOOR, share * g.a[q]! * (0.72 + 0.28 * Math.min(1, (t.mass[i]! - 1) / 3)));
    for (let k = 0; k < K; k++) {
      const sa = cutAt(k), sb = cutAt(k + 1), ua = uAt(sa), ub = uAt(sb), h = (ub - ua) / 3, s = (q * K + k) * 8;
      for (let d = 0; d < 2; d++) {
        seg[s + d] = P(o, ua, d);
        seg[s + 2 + d] = P(o, ua, d) + h * dP(o, ua, d);
        seg[s + 4 + d] = P(o, ub, d) - h * dP(o, ub, d);
        seg[s + 6 + d] = P(o, ub, d);
      }
      const lv = Math.min(ARC_LEVELS, Math.round(ink * arcRamp((sa + sb) / 2 / RAMP_PX) * fadeOut((sa + sb) / 2) * ARC_LEVELS));
      if (lv > 0) arcB[q * K + k] = col * ARC_LEVELS + lv - 1;
    }
    // Its apex: the highest point drawn, ticked where it is not an end (a hop that only climbs or falls has none).
    let top = 0;
    for (let k = 1; k <= NS; k++) if (P(o, k / NS, 1) < P(o, top / NS, 1)) top = k;
    const sTop = len[top]!;
    apex[q * 2] = NaN; apex[q * 2 + 1] = NaN;
    if (top > 0 && top < NS && sTop < total - DASH_PERIOD && g.rise[q]! >= 1) {
      const lv = Math.min(ARC_LEVELS, Math.round(ink * arcRamp(sTop / RAMP_PX) * fadeOut(sTop) * ARC_LEVELS));
      if (lv > 0) { apex[q * 2] = P(o, top / NS, 0); apex[q * 2 + 1] = P(o, top / NS, 1); apexB[q] = col * ARC_LEVELS + lv - 1; }
    }
    ringB[q] = g.own[q] ? col * RING_LEVELS + Math.max(1, Math.min(RING_LEVELS, Math.round(g.a[q]! * Math.max(0.45, g.w[q]!) * RING_LEVELS))) - 1 : -1;
  }
  const sort = (keys: Int32Array, buckets: number) => {
    const start = new Int32Array(buckets + 1);
    for (const b of keys) if (b >= 0) start[b + 1]!++;
    for (let b = 0; b < buckets; b++) start[b + 1]! += start[b]!;
    const at = new Int32Array(start[buckets]!), fill = start.slice();
    keys.forEach((b, j) => { if (b >= 0) at[fill[b]!++] = j; });
    return { at, start };
  };
  const arcs = sort(arcB, colours * ARC_LEVELS), rings = sort(ringB, colours * RING_LEVELS), apexes = sort(apexB, colours * ARC_LEVELS);
  const s: GhostStrokes = { seg, arcAt: arcs.at, arcStart: arcs.start, ringAt: rings.at, ringStart: rings.start, apex, apexAt: apexes.at, apexStart: apexes.start };
  strokesMemo = { g, dark, s };
  return s;
}

/** The counts while the arcs show, stamped (`stampText`, the Stamp face at its own size), each on a plate of the page sized to the text. */
export function drawGhostLabels(c: Ctx2D, P: Paint, g: Ghosts): void {
  if (g.labels.length === 0 || typeof c.fillText !== 'function') return;
  c.save();
  c.textBaseline = 'alphabetic';
  for (const l of g.labels) {
    // Measured in the face as it is set, its plate the text and 2 px about it.
    c.font = `${STAMP_PX}px ${STAMP}`;
    (c as { letterSpacing?: string }).letterSpacing = `${CAPTION_TRACK}px`;
    const m = typeof c.measureText === 'function' ? c.measureText(l.text.toUpperCase()) : null;
    const w = m && m.width > 0 ? m.width : captionW(l.text);
    const left = l.align === 'left' ? l.x : l.align === 'right' ? l.x - w : l.x - w / 2;
    c.fillStyle = rgba(P.t.page, P.dark ? 0.78 : 0.82);
    c.fillRect(left - 2, l.y - CAPTION_PX + 1, w + 4, CAPTION_PX + 2);
    // `stampText` measures as it sets; a canvas that cannot measure is given the text as it is.
    if (m) stampText(c as never, l.text, left, l.y, P.t['ink.soft']);
    else { c.fillStyle = P.t['ink.soft']; c.textAlign = 'left'; c.fillText(l.text, left, l.y); }
  }
  c.restore();
}
