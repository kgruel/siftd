// A plate as a minted specimen: its figure sits CROP px inside its canvas, and the margin carries
// the printer's crop marks at the figure's four corners and a drafted scale along one edge, so a
// registration mark is also a graduation of what the plate measures (Plate I's percent, Plate II's
// stages, Plate III's weeks). Everything here is drawn with the plate, in the frame it is drawn
// anyway: a plate at rest asks for nothing.
import { alpha, type Palette } from './palette';
import type { C2 } from './ink';

/** The figure's margin inside its canvas: one tie-hole pitch of the page's ground. */
export const CROP = 14;
/**
 * How far a corner mark stands outside the trim, and how long its arms run. A figure's text starts on
 * the trim, so a mark 5 px out (its 1 px line on the fifth) stands 4 px clear of it.
 */
export const OUT = 5, ARM = 8;

/** The ink of the frame: drafted, quieter than the figure. */
export const frameInk = (p: Palette) => (p.dark ? alpha(p.inkSoft, 0.55) : alpha(p.ink, 0.5));
export const tickInk = (p: Palette) => (p.dark ? alpha(p.inkSoft, 0.42) : alpha(p.ink, 0.34));

/** Whole-pixel line positions: a 1 px stroke centred on a half pixel. */
const px = (v: number) => Math.round(v) + 0.5;

/**
 * The four corner marks of a figure `w` by `h` whose top left is (CROP, CROP) on the canvas: at each
 * corner an L bracket in the margin, OUT px outside the trim, its arms ARM long along the edges (the
 * stage's registration marks are the same brackets).
 */
export function cropMarks(c: C2, p: Palette, w: number, h: number): void {
  const x0 = CROP - OUT, y0 = CROP - OUT, x1 = CROP + w + OUT, y1 = CROP + h + OUT;
  c.save();
  c.strokeStyle = frameInk(p);
  c.lineWidth = 1;
  c.beginPath();
  for (const [x, sx] of [[x0, 1], [x1, -1]] as const) {
    for (const [y, sy] of [[y0, 1], [y1, -1]] as const) {
      c.moveTo(px(x), y + sy * ARM); c.lineTo(px(x), px(y)); c.lineTo(x + sx * ARM, px(y));
    }
  }
  c.stroke();
  c.restore();
}

export interface Tick { at: number; len: number }

/**
 * A drafted scale in the margin along the figure's top edge (`edge` 'top') or its left (`edge`
 * 'left'): each tick rises `len` px from the trim toward the canvas's edge, at `at` px along the
 * figure. Ticks are whole pixels.
 */
export function scale(c: C2, p: Palette, ticks: readonly Tick[], edge: 'top' | 'left' | 'bottom', h = 0): void {
  if (ticks.length === 0) return;
  c.save();
  c.strokeStyle = tickInk(p);
  c.lineWidth = 1;
  c.beginPath();
  for (const t of ticks) {
    // A corner's bracket already marks the trim's ends.
    if (t.at < ARM || t.at > (edge === 'left' ? h : Infinity)) continue;
    const len = Math.min(CROP - 2, t.len);
    if (edge === 'top') { const x = px(CROP + t.at); c.moveTo(x, CROP - 1); c.lineTo(x, CROP - 1 - len); }
    else if (edge === 'bottom') { const x = px(CROP + t.at); c.moveTo(x, CROP + h + 1); c.lineTo(x, CROP + h + 1 + len); }
    else { const y = px(CROP + t.at); c.moveTo(CROP - 1, y); c.lineTo(CROP - 1 - len, y); }
  }
  c.stroke();
  c.restore();
}

/** Plate I's scale: every tenth of the bar above, the half longer, the whole as long as a corner's arm. */
export function percentTicks(width: number): Tick[] {
  if (!(width > 20)) return [];
  const out: Tick[] = [];
  for (let i = 1; i <= 10; i++) out.push({ at: (width * i) / 10, len: i === 10 ? ARM : i === 5 ? 5 : 3 });
  return out;
}

/** A pointer offset on the canvas as a point on the figure; -1 stays "nowhere". */
export const onFigure = (v: number) => (v < 0 ? -1 : v - CROP);
