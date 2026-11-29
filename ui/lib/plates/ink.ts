// How a plate fills a region: the billing kinds are ink and hatch (economy.ts's
// `Hatch`), never ore, re-inked as an architect's section through a wall of
// materials: poché (uncached, solid), a grey poché (output), single and double
// 45-degree hatching, vertical and horizontal courses, and the concrete stipple of
// aggregate for the reasoning inside output. Prussian ink on plaster by Day; chalk
// line on the bath by Night, as a blueprint's sections are. Every colour is a token
// (no alpha), so the legend's CSS swatches are the same inks. Hatch lines are
// anchored to the canvas, not to the region, so a segment that moves in the morph
// slides under a still hatch instead of dragging its lines with it (no crawl, no
// moire from re-phasing).
import type { Ctx2D } from '../../app.contract.d.ts';
import type { Hatch } from '../economy';
import { alpha, type Palette } from './palette';
import { DISPLAY, MONO, SANS, STAMP, STAMP_PX, STAMP_TRACK } from '../type';

export type C2 = Ctx2D;

/** Line width and pitch: light lines read heavier on dark, so dark hatches are thinner and wider apart. */
export function hatchMetrics(p: Palette): { width: number; pitch: number } {
  return p.dark ? { width: 1, pitch: 4.5 } : { width: 1, pitch: 4 };
}

function clipRect(c: C2, x: number, y: number, w: number, h: number) {
  c.beginPath();
  c.rect(x, y, w, h);
  c.clip();
}

/** Parallel lines across a box: `dir` 1 is "/", -1 is "\", 0 vertical, 2 horizontal. Unclosed subpaths, one stroke. */
function lines(c: C2, x: number, y: number, w: number, h: number, dir: number, pitch: number) {
  c.beginPath();
  if (dir === 0) {
    for (let k = Math.ceil(x / pitch); k * pitch <= x + w; k++) {
      const lx = Math.round(k * pitch) + 0.5;
      c.moveTo(lx, y); c.lineTo(lx, y + h);
    }
  } else if (dir === 2) {
    for (let k = Math.ceil(y / pitch); k * pitch <= y + h; k++) {
      const ly = Math.round(k * pitch) + 0.5;
      c.moveTo(x, ly); c.lineTo(x + w, ly);
    }
  } else {
    // "/" lines satisfy x + y = s; "\" lines x - y = s. Spaced so the perpendicular pitch is `pitch`.
    const step = pitch * Math.SQRT2;
    if (dir === 1) {
      for (let k = Math.floor((x + y) / step); k * step <= x + w + y + h; k++) {
        const s = k * step;
        c.moveTo(s - (y + h), y + h); c.lineTo(s - y, y);
      }
    } else {
      for (let k = Math.floor((x - y - h) / step); k * step <= x + w - y; k++) {
        const s = k * step;
        c.moveTo(s + y, y); c.lineTo(s + y + h, y + h);
      }
    }
  }
  c.stroke();
}

/** A 32-bit hash of a canvas cell, so the stipple's aggregate is fixed to the canvas, not the region. */
const cellHash = (i: number, j: number) => {
  let h = Math.imul(i, 0x27d4eb2d) ^ Math.imul(j, 0x165667b1);
  h = Math.imul(h ^ (h >>> 15), 0x85ebca6b);
  return (h ^ (h >>> 13)) >>> 0;
};

/**
 * The concrete section's aggregate: on a 4 px lattice fixed to the canvas, about one cell in three
 * holds a 1 px seed and one in nine a small triangle of stone, each nudged within its cell by the
 * cell's hash. Seeds are the slab's own ground over the grey poché of output. One fill.
 */
function aggregate(c: C2, p: Palette, x: number, y: number, w: number, h: number) {
  const s = 4;
  c.fillStyle = p.raised;
  // Seeds are fillRects and the stones one path of open triangles (a fill closes them): never a
  // long path of closed subpaths (ui/README.md, "Squares are fillRect").
  c.beginPath();
  for (let j = Math.floor(y / s); j * s < y + h; j++) {
    for (let i = Math.floor(x / s); i * s < x + w; i++) {
      const r = cellHash(i, j), k = r % 9;
      const gx = i * s + ((r >>> 4) % 3), gy = j * s + ((r >>> 8) % 3);
      if (gx < x || gy < y || gx >= x + w - 1 || gy >= y + h - 1) continue;
      if (k === 0) {
        // A stone: a small triangle, its point turned by the hash.
        const up = (r >>> 12) & 1;
        c.moveTo(gx, gy + (up ? 2.5 : 0)); c.lineTo(gx + 3, gy + (up ? 2.5 : 0)); c.lineTo(gx + 1.5, gy + (up ? 0 : 2.5));
      } else if (k <= 3) {
        c.fillRect(gx, gy, 1, 1);
      }
    }
  }
  c.fill();
}

/** Fill a rectangle as its kind is filled. `a` scales every alpha (lighting, the morph's fades). */
export function fillKind(c: C2, p: Palette, hatch: Hatch, x: number, y: number, w: number, h: number, a = 1): void {
  if (!(w > 0.01) || !(h > 0.01)) return;
  const { width, pitch } = hatchMetrics(p);
  c.save();
  c.globalAlpha = a;
  switch (hatch) {
    case 'solid':
      // Poché: the wall cut through, solid.
      c.fillStyle = p.ink; c.fillRect(x, y, w, h); break;
    case 'mute':
      // A grey poché.
      c.fillStyle = p.inkMute; c.fillRect(x, y, w, h); break;
    case 'diagonal':
      // The commonest material: single 45-degree section hatching, the quietest ink.
      c.fillStyle = p.raised; c.fillRect(x, y, w, h);
      clipRect(c, x, y, w, h);
      c.strokeStyle = p.inkFaint; c.lineWidth = width;
      lines(c, x, y, w, h, 1, pitch);
      break;
    case 'vertical':
      c.fillStyle = p.raised; c.fillRect(x, y, w, h);
      clipRect(c, x, y, w, h);
      c.strokeStyle = p.inkSoft; c.lineWidth = width;
      lines(c, x, y, w, h, 0, pitch * 0.75);
      break;
    case 'cross':
      c.fillStyle = p.raised; c.fillRect(x, y, w, h);
      clipRect(c, x, y, w, h);
      c.strokeStyle = p.inkSoft; c.lineWidth = width * 0.8;
      lines(c, x, y, w, h, 1, pitch * 1.25);
      lines(c, x, y, w, h, -1, pitch * 1.25);
      break;
    case 'horizontal':
      c.fillStyle = p.raised; c.fillRect(x, y, w, h);
      clipRect(c, x, y, w, h);
      c.strokeStyle = p.inkSoft; c.lineWidth = width;
      lines(c, x, y, w, h, 2, pitch * 0.75);
      break;
    case 'stipple':
      // Reasoning inside output: the concrete section's aggregate over output's grey poché.
      aggregate(c, p, x, y, w, h);
      break;
    case 'dashed':
      // No known price: drawn as what a section does not cut, dashed.
      c.fillStyle = alpha(p.inkFaint, p.dark ? 0.16 : 0.12); c.fillRect(x, y, w, h);
      c.strokeStyle = p.inkMute; c.lineWidth = 1; c.setLineDash([3, 2.5]);
      c.strokeRect(x + 0.5, y + 0.5, Math.max(0, w - 1), Math.max(0, h - 1));
      c.setLineDash([]);
      break;
    case 'kept':
      c.fillStyle = p.keptWash; c.fillRect(x, y, w, h);
      clipRect(c, x, y, w, h);
      c.strokeStyle = alpha(p.kept, p.dark ? 0.75 : 0.62); c.lineWidth = width;
      lines(c, x, y, w, h, 1, pitch + 0.4);
      break;
  }
  c.restore();
}

/** The ink of a section's cut line: the heaviest line of a section, round what was cut. */
export const cutInk = (p: Palette) => (p.dark ? p.inkSoft : p.ink);

/**
 * A bar drawn as a section through a wall of materials: its cut line round the whole run from `x0`
 * to `x1`, and a fine joint between neighbouring materials (a joint only where both sides are 3 px
 * or more, so a sliver stays its own material, not a stack of lines).
 */
export function sectionLines(c: C2, p: Palette, joints: readonly number[], x0: number, x1: number, y: number, h: number, a = 1): void {
  if (!(x1 - x0 > 0.5)) return;
  c.save();
  c.globalAlpha = a;
  c.lineWidth = 1;
  c.strokeStyle = p.inkMute;
  c.beginPath();
  for (const j of joints) { const jx = Math.round(j) + 0.5; c.moveTo(jx, y + 1); c.lineTo(jx, y + h - 1); }
  c.stroke();
  c.strokeStyle = cutInk(p);
  c.strokeRect(Math.round(x0) + 0.5, Math.round(y) + 0.5, Math.max(0, Math.round(x1) - Math.round(x0) - 1), Math.max(0, Math.round(h) - 1));
  c.restore();
}

/** A ragged right edge: the unpriced stub's end, "no known price". */
export function raggedEdge(c: C2, p: Palette, x: number, y: number, h: number, a = 1): void {
  c.save();
  c.globalAlpha = a;
  c.fillStyle = p.raised;
  c.beginPath();
  const teeth = Math.max(2, Math.round(h / 4));
  c.moveTo(x, y - 1);
  for (let i = 0; i <= teeth; i++) {
    const ty = y + (h * i) / teeth;
    c.lineTo(x + (i % 2 === 0 ? 0 : -3), ty);
  }
  c.lineTo(x + 4, y + h + 1);
  c.lineTo(x + 4, y - 1);
  c.fill();
  c.restore();
}

/** Text with a plate of the slab's own ground behind it, so it reads over ribbons and hatches. */
export function haloText(c: C2, p: Palette, text: string, x: number, y: number, colour: string, font: string, align: CanvasTextAlign = 'left', a = 1): number {
  c.save();
  c.globalAlpha = a;
  c.font = font;
  c.textAlign = align;
  c.textBaseline = 'middle';
  const w = c.measureText(text).width;
  const left = align === 'left' ? x : align === 'right' ? x - w : x - w / 2;
  c.fillStyle = alpha(p.raised, p.dark ? 0.82 : 0.86);
  c.fillRect(left - 3, y - 7, w + 6, 14);
  c.fillStyle = colour;
  c.fillText(text, x, y + 0.5);
  c.restore();
  return w;
}

// The four type roles (ui/README.md, "Type"), as a canvas's `font` strings (stacks in lib/type.ts).
export { DISPLAY, MONO, SANS, STAMP };
/** Departure Mono is drawn for 11 px (one design pixel is 1/11 em), so it is set at 11 (or 22) px, untracked (lib/type.ts). */
export { STAMP_PX, STAMP_TRACK };
const weighted = (weight: number) => (weight === 400 ? '' : `${weight} `);
/** Telemetry: counts, figures, code. Martian Mono is one advance (0.65 em at the width the cuts are instanced at). */
export const mono = (px: number, weight = 400) => `${weighted(weight)}${px}px ${MONO}`;
/** UI and prose: Schibsted Grotesk, with a true italic. */
export const sans = (px: number, italic = false, weight = 400) => `${italic ? 'italic ' : ''}${weighted(weight)}${px}px ${SANS}`;
/** Display: Syne 700, never italic. */
export const display = (px: number, weight = 700) => `${weight} ${px}px ${DISPLAY}`;

/**
 * An engraving: Departure Mono capitals at 11 px (22 for a large stamp), tracked in whole pixels, as
 * the `Stamp` style sets them. A stamp is ASCII: a `·` in the text is drawn in Martian Mono between
 * the stamped words (6 px either side at 11, as the DOM's), never in the stamp's own face, and the
 * room it takes is whole pixels, so every word after it still starts on one. Returns the width drawn.
 */
export function stampText(c: C2, text: string, x: number, y: number, colour: string, px = STAMP_PX, align: CanvasTextAlign = 'left', tracking = STAMP_TRACK): number {
  const parts = text.toUpperCase().split(/\s*·\s*/);
  const sepFont = mono(px), sep = '·', gap = Math.round(px * 0.55);
  c.save();
  c.fillStyle = colour;
  c.textAlign = 'left';
  c.textBaseline = 'alphabetic';
  const ls = c as { letterSpacing?: string };
  const widths = parts.map((t) => { c.font = `${px}px ${STAMP}`; ls.letterSpacing = `${tracking}px`; return c.measureText(t).width; });
  c.font = sepFont; ls.letterSpacing = '0px';
  const sepW = c.measureText(sep).width, sepRoom = Math.round(sepW) + 2 * gap;
  const total = widths.reduce((a, w) => a + w, 0) + (parts.length - 1) * sepRoom;
  let at = Math.round(align === 'left' || align === 'start' ? x : align === 'right' || align === 'end' ? x - total : x - total / 2);
  parts.forEach((t, i) => {
    if (i > 0) { c.font = sepFont; ls.letterSpacing = '0px'; c.fillText(sep, at + gap, y); at += sepRoom; }
    c.font = `${px}px ${STAMP}`; ls.letterSpacing = `${tracking}px`;
    c.fillText(t, at, Math.round(y));
    at += widths[i]!;
  });
  c.restore();
  return total;
}
