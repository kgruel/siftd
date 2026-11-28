// The service and lab marks on a canvas: lib/marks.ts holds them as SVG path data
// (a 24 px box, fill = currentColor); a canvas has no Path2D here, so each path is
// read once into absolute moves, lines and cubic curves (arcs and quadratics become
// cubics) and replayed into the context at any size.
import { HARNESS_MARKS, VENDOR_MARKS, type Mark } from '../marks';

type Op = ['M', number, number] | ['L', number, number] | ['C', number, number, number, number, number, number] | ['Z'];

export interface Glyph { ops: Op[]; evenodd: boolean }

const NUMBER = /[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?/g;

/** An SVG arc (endpoint form) as cubic Beziers, by the SVG spec's centre conversion. */
function arcToCubics(x1: number, y1: number, rx: number, ry: number, phiDeg: number, large: boolean, sweep: boolean, x2: number, y2: number): Op[] {
  if (rx === 0 || ry === 0) return [['L', x2, y2]];
  const phi = (phiDeg * Math.PI) / 180;
  const cos = Math.cos(phi), sin = Math.sin(phi);
  const dx = (x1 - x2) / 2, dy = (y1 - y2) / 2;
  const x1p = cos * dx + sin * dy, y1p = -sin * dx + cos * dy;
  rx = Math.abs(rx); ry = Math.abs(ry);
  const lambda = (x1p * x1p) / (rx * rx) + (y1p * y1p) / (ry * ry);
  if (lambda > 1) { const s = Math.sqrt(lambda); rx *= s; ry *= s; }
  const num = rx * rx * ry * ry - rx * rx * y1p * y1p - ry * ry * x1p * x1p;
  const den = rx * rx * y1p * y1p + ry * ry * x1p * x1p;
  let co = den === 0 ? 0 : Math.sqrt(Math.max(0, num / den));
  if (large === sweep) co = -co;
  const cxp = (co * rx * y1p) / ry, cyp = (-co * ry * x1p) / rx;
  const cx = cos * cxp - sin * cyp + (x1 + x2) / 2;
  const cy = sin * cxp + cos * cyp + (y1 + y2) / 2;
  const angle = (ux: number, uy: number, vx: number, vy: number) => Math.atan2(ux * vy - uy * vx, ux * vx + uy * vy);
  const t1 = angle(1, 0, (x1p - cxp) / rx, (y1p - cyp) / ry);
  let dt = angle((x1p - cxp) / rx, (y1p - cyp) / ry, (-x1p - cxp) / rx, (-y1p - cyp) / ry);
  if (!sweep && dt > 0) dt -= 2 * Math.PI;
  if (sweep && dt < 0) dt += 2 * Math.PI;
  const parts = Math.max(1, Math.ceil(Math.abs(dt) / (Math.PI / 2)));
  const step = dt / parts;
  const k = (4 / 3) * Math.tan(step / 4);
  const out: Op[] = [];
  let a = t1;
  const point = (t: number) => {
    const ex = rx * Math.cos(t), ey = ry * Math.sin(t);
    return [cos * ex - sin * ey + cx, sin * ex + cos * ey + cy] as const;
  };
  const deriv = (t: number) => {
    const ex = -rx * Math.sin(t), ey = ry * Math.cos(t);
    return [cos * ex - sin * ey, sin * ex + cos * ey] as const;
  };
  for (let i = 0; i < parts; i++) {
    const b = a + step;
    const [px, py] = point(a), [qx, qy] = point(b);
    const [dax, day] = deriv(a), [dbx, dby] = deriv(b);
    out.push(['C', px + k * dax, py + k * day, qx - k * dbx, qy - k * dby, i === parts - 1 ? x2 : qx, i === parts - 1 ? y2 : qy]);
    a = b;
  }
  return out;
}

/** Read an SVG path into absolute moves, lines and cubics. */
export function parsePath(d: string): Op[] {
  const out: Op[] = [];
  const re = /([MmLlHhVvCcSsQqTtAaZz])([^MmLlHhVvCcSsQqTtAaZz]*)/g;
  let x = 0, y = 0, sx = 0, sy = 0;
  let lastC: [number, number] | null = null; // the last cubic's second control, for S
  let lastQ: [number, number] | null = null; // the last quadratic's control, for T
  for (let m; (m = re.exec(d)); ) {
    const cmd = m[1]!;
    const n = (m[2]!.match(NUMBER) ?? []).map(Number);
    const rel = cmd === cmd.toLowerCase();
    const C = cmd.toUpperCase();
    let i = 0;
    const take = (k: number) => { const v = n.slice(i, i + k); i += k; return v; };
    const cubic = (c1x: number, c1y: number, c2x: number, c2y: number, ex: number, ey: number) => {
      out.push(['C', c1x, c1y, c2x, c2y, ex, ey]);
      lastC = [c2x, c2y]; lastQ = null; x = ex; y = ey;
    };
    const quad = (qx: number, qy: number, ex: number, ey: number) => {
      cubic(x + (2 / 3) * (qx - x), y + (2 / 3) * (qy - y), ex + (2 / 3) * (qx - ex), ey + (2 / 3) * (qy - ey), ex, ey);
      lastQ = [qx, qy]; lastC = null;
    };
    if (C === 'Z') { out.push(['Z']); x = sx; y = sy; lastC = lastQ = null; continue; }
    let first = true;
    while (i < n.length) {
      const ox = rel ? x : 0, oy = rel ? y : 0;
      switch (C) {
        case 'M': {
          const [a, b] = take(2);
          x = a! + ox; y = b! + oy;
          if (first) { out.push(['M', x, y]); sx = x; sy = y; } else out.push(['L', x, y]);
          lastC = lastQ = null;
          break;
        }
        case 'L': { const [a, b] = take(2); x = a! + ox; y = b! + oy; out.push(['L', x, y]); lastC = lastQ = null; break; }
        case 'H': { const [a] = take(1); x = a! + ox; out.push(['L', x, y]); lastC = lastQ = null; break; }
        case 'V': { const [a] = take(1); y = a! + oy; out.push(['L', x, y]); lastC = lastQ = null; break; }
        case 'C': { const [a, b, c, e, f, g] = take(6); cubic(a! + ox, b! + oy, c! + ox, e! + oy, f! + ox, g! + oy); break; }
        case 'S': {
          const [c, e, f, g] = take(4);
          const [rx, ry] = lastC ? [2 * x - lastC[0], 2 * y - lastC[1]] : [x, y];
          cubic(rx, ry, c! + ox, e! + oy, f! + ox, g! + oy);
          break;
        }
        case 'Q': { const [a, b, c, e] = take(4); quad(a! + ox, b! + oy, c! + ox, e! + oy); break; }
        case 'T': {
          const [c, e] = take(2);
          const [qx, qy] = lastQ ? [2 * x - lastQ[0], 2 * y - lastQ[1]] : [x, y];
          quad(qx, qy, c! + ox, e! + oy);
          break;
        }
        case 'A': {
          const [rx, ry, rot, la, sw, ex, ey] = take(7);
          const tx = ex! + ox, ty = ey! + oy;
          out.push(...arcToCubics(x, y, rx!, ry!, rot!, la !== 0, sw !== 0, tx, ty));
          x = tx; y = ty; lastC = lastQ = null;
          break;
        }
        default: i = n.length;
      }
      first = false;
    }
  }
  return out;
}

const glyphs = new Map<string, Glyph>();

function glyphOf(table: Record<string, Mark>, key: string): Glyph {
  const id = `${table === HARNESS_MARKS ? 'h' : 'v'}:${key}`;
  let g = glyphs.get(id);
  if (!g) {
    const mark = Object.hasOwn(table, key) ? table[key]! : table.unknown!;
    g = { ops: parsePath(mark.d), evenodd: mark.evenodd };
    glyphs.set(id, g);
  }
  return g;
}

export const harnessGlyph = (key: string) => glyphOf(HARNESS_MARKS, key);
export const vendorGlyph = (key: string) => glyphOf(VENDOR_MARKS, key);

/** The part of a 2D context a glyph needs. */
export interface PathCtx {
  save(): void;
  restore(): void;
  translate(x: number, y: number): void;
  scale(x: number, y: number): void;
  beginPath(): void;
  moveTo(x: number, y: number): void;
  lineTo(x: number, y: number): void;
  bezierCurveTo(a: number, b: number, c: number, d: number, e: number, f: number): void;
  closePath(): void;
  fill(rule?: CanvasFillRule): void;
  fillStyle: string | CanvasGradient | CanvasPattern;
}

/** Fill a glyph with its top-left at (x, y), `size` px square. */
export function drawGlyph(ctx: PathCtx, g: Glyph, x: number, y: number, size: number, colour: string): void {
  ctx.save();
  ctx.translate(x, y);
  ctx.scale(size / 24, size / 24);
  ctx.beginPath();
  for (const op of g.ops) {
    switch (op[0]) {
      case 'M': ctx.moveTo(op[1], op[2]); break;
      case 'L': ctx.lineTo(op[1], op[2]); break;
      case 'C': ctx.bezierCurveTo(op[1], op[2], op[3], op[4], op[5], op[6]); break;
      case 'Z': ctx.closePath(); break;
    }
  }
  ctx.fillStyle = colour;
  ctx.fill(g.evenodd ? 'evenodd' : 'nonzero');
  ctx.restore();
}
