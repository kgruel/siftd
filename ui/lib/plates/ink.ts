// How a plate fills a region: the billing kinds are ink and hatch (economy.ts's
// `Hatch`), never ore. Hatch lines are anchored to the canvas, not to the region,
// so a segment that moves in the morph slides under a still hatch instead of
// dragging its lines with it (no crawl, no moire from re-phasing).
import type { Ctx2D } from '../../app.contract.d.ts';
import type { Hatch } from '../economy';
import { alpha, type Palette } from './palette';

export type C2 = Ctx2D;

/** Line width and pitch: light lines read heavier on dark, so dark hatches are thinner and wider apart. */
export function hatchMetrics(p: Palette): { width: number; pitch: number } {
  return p.dark ? { width: 1, pitch: 4.5 } : { width: 1.1, pitch: 3.6 };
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

/** Fill a rectangle as its kind is filled. `a` scales every alpha (lighting, the morph's fades). */
export function fillKind(c: C2, p: Palette, hatch: Hatch, x: number, y: number, w: number, h: number, a = 1): void {
  if (!(w > 0.01) || !(h > 0.01)) return;
  const { width, pitch } = hatchMetrics(p);
  c.save();
  c.globalAlpha = a;
  switch (hatch) {
    case 'solid':
      c.fillStyle = p.ink; c.fillRect(x, y, w, h); break;
    case 'mute':
      c.fillStyle = p.inkMute; c.fillRect(x, y, w, h); break;
    case 'diagonal':
      c.fillStyle = p.lineSoft; c.fillRect(x, y, w, h);
      clipRect(c, x, y, w, h);
      c.strokeStyle = p.dark ? p.inkFaint : alpha(p.inkFaint, 0.95); c.lineWidth = width * 0.9;
      lines(c, x, y, w, h, 1, pitch + 0.6);
      break;
    case 'vertical':
      c.fillStyle = p.page; c.fillRect(x, y, w, h);
      clipRect(c, x, y, w, h);
      c.strokeStyle = p.inkSoft; c.lineWidth = width;
      lines(c, x, y, w, h, 0, pitch);
      break;
    case 'cross':
      c.fillStyle = p.page; c.fillRect(x, y, w, h);
      clipRect(c, x, y, w, h);
      c.strokeStyle = p.inkSoft; c.lineWidth = width * 0.8;
      lines(c, x, y, w, h, 1, pitch * 1.25);
      lines(c, x, y, w, h, -1, pitch * 1.25);
      break;
    case 'horizontal':
      c.fillStyle = p.page; c.fillRect(x, y, w, h);
      clipRect(c, x, y, w, h);
      c.strokeStyle = p.inkSoft; c.lineWidth = width;
      lines(c, x, y, w, h, 2, pitch);
      break;
    case 'stipple': {
      // Page-coloured seeds over whatever is under (reasoning inside output).
      c.fillStyle = p.dark ? alpha(p.page, 0.85) : alpha(p.page, 0.9);
      const s = 3;
      for (let gy = Math.ceil(y / s) * s; gy < y + h; gy += s) {
        const off = (Math.round(gy / s) % 2) * 1.5;
        for (let gx = Math.ceil((x - off) / s) * s + off; gx < x + w; gx += s) c.fillRect(gx, gy, 1, 1);
      }
      break;
    }
    case 'dashed':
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

/** A ragged right edge: the unpriced stub's end, "no known price". */
export function raggedEdge(c: C2, p: Palette, x: number, y: number, h: number, a = 1): void {
  c.save();
  c.globalAlpha = a;
  c.fillStyle = p.page;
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

/** Text with a page-coloured plate behind it, so it reads over ribbons and hatches. */
export function haloText(c: C2, p: Palette, text: string, x: number, y: number, colour: string, font: string, align: CanvasTextAlign = 'left', a = 1): number {
  c.save();
  c.globalAlpha = a;
  c.font = font;
  c.textAlign = align;
  c.textBaseline = 'middle';
  const w = c.measureText(text).width;
  const left = align === 'left' ? x : align === 'right' ? x - w : x - w / 2;
  c.fillStyle = alpha(p.page, p.dark ? 0.82 : 0.86);
  c.fillRect(left - 3, y - 7, w + 6, 14);
  c.fillStyle = colour;
  c.fillText(text, x, y + 0.5);
  c.restore();
  return w;
}

export const MONO = "'Ioskeley Mono', ui-monospace, monospace";
export const SERIF = "Newsreader, Georgia, serif";
export const mono = (px: number, weight = 400) => `${weight === 400 ? '' : `${weight} `}${px}px ${MONO}`;
export const serif = (px: number, italic = false, weight = 400) => `${italic ? 'italic ' : ''}${weight === 400 ? '' : `${weight} `}${px}px ${SERIF}`;

/** Small tracked capitals, the instrument's engraving, as the `Plate` style sets them. */
export function plateText(c: C2, text: string, x: number, y: number, colour: string, px = 10.5, align: CanvasTextAlign = 'left', tracking = 1.1): void {
  c.save();
  c.font = mono(px);
  c.fillStyle = colour;
  c.textAlign = align;
  c.textBaseline = 'alphabetic';
  (c as { letterSpacing?: string }).letterSpacing = `${tracking}px`;
  c.fillText(text.toUpperCase(), x, y);
  c.restore();
}
