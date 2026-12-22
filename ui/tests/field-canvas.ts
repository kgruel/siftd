// A canvas that remembers what is on it, and a stage that shows the field's answers on it as the page does. The
// field's tests read these, so they say what a person sees, not which of its helpers drew it.
import { drawField } from '../lib/field';
import { resetDraw } from '../lib/field/draw';
import { resetGhosts } from '../lib/field/ghosts';
import { hideCard } from '../lib/field/card';
import { resetLens } from '../lib/field/lens';
import { DARK, LIGHT, paint } from '../lib/field/palette';
import { resetSim } from '../lib/field/sim';
import { resetTargets, type Targets } from '../lib/field/store';
import { STAMP } from '../lib/plates/ink';
import { stampWidth } from '../lib/type';

type Point = [number, number];

/** One shape on a canvas: a filled or stroked subpath, a rectangle, or a run of text. */
export interface Mark {
  how: 'fill' | 'stroke' | 'text';
  shape: 'circle' | 'diamond' | 'square' | 'box' | 'line' | 'curve' | 'area';
  /** Its centre and half-extent; for a line or an area, of its bounds. */
  x: number; y: number; r: number;
  x0: number; y0: number; x1: number; y1: number;
  points: Point[];
  ink: string; width: number; blend: string; alpha: number; dash: readonly number[];
  text: string;
  /** Which path it was a part of, and its place in it: a bead's fill and its rim share both. */
  path: number; part: number;
  clips: Point[][][];
}

interface State {
  fillStyle: unknown; strokeStyle: unknown; lineWidth: number; globalAlpha: number; globalCompositeOperation: string;
  font: string; letterSpacing: string; textAlign: string; textBaseline: string; lineCap: string; lineJoin: string;
  tx: number; ty: number; dash: readonly number[]; clips: Point[][][];
}
interface Part { points: Point[]; circle: [number, number, number] | null; curved: boolean }

const inkOf = (style: unknown): string => {
  const stops = (style as { stops?: string[] }).stops;
  return stops ? `gradient(${stops.join(' > ')})` : String(style);
};
const near = (a: number, b: number) => Math.abs(a - b) < 1e-6;

/** Whether a point lies in a path's subpaths (non-zero winding). */
const within = (parts: Point[][], x: number, y: number) => parts.some((pts) => {
  let wind = 0;
  for (let a = 0, b = pts.length - 1; a < pts.length; b = a++) {
    const [xa, ya] = pts[b]!, [xb, yb] = pts[a]!;
    if ((ya > y) !== (yb > y) && x < ((xb - xa) * (y - ya)) / (yb - ya) + xa) wind += yb > ya ? 1 : -1;
  }
  return wind !== 0;
});
/** Whether a filled shape covers a point. */
export const covers = (m: Mark, x: number, y: number) => m.how === 'fill' && within([m.points], x, y);
/** Whether what a mark is clipped to lets a point of it be seen. */
export const shownAtPoint = (m: Mark, x: number, y: number) => m.clips.every((c) => within(c, x, y));

/**
 * The part of Canvas 2D the field may use. Anything else raises: `closePath` and `rect` by the rule in README.md
 * (Chrome's closePath is linear in the path's length), a number that is not one because a browser would drop the
 * shape without a word.
 */
export class Canvas {
  marks: Mark[] = [];
  /** Paint operations since the canvas was made: a fill, a stroke, a rectangle, a text, a clear. */
  ops = 0;
  /** Path calls (moveTo, lineTo, arc…) since the canvas was made. */
  steps = 0;
  readonly ctx: any;
  private s: State;
  private stack: State[] = [];
  private path: Part[] = [];
  private paths = 0;

  constructor(readonly dark = false, readonly p3 = false, readonly width = 1440, readonly height = 238) {
    this.s = {
      fillStyle: '#000000', strokeStyle: '#000000', lineWidth: 1, globalAlpha: 1, globalCompositeOperation: 'source-over', font: '', letterSpacing: '0px',
      textAlign: 'start', textBaseline: 'alphabetic', lineCap: 'butt', lineJoin: 'miter', tx: 0, ty: 0, dash: [], clips: [],
    };
    const own = new Set(['fillStyle', 'strokeStyle', 'lineWidth', 'globalAlpha', 'globalCompositeOperation', 'font', 'letterSpacing', 'textAlign', 'textBaseline', 'lineCap', 'lineJoin']);
    this.ctx = new Proxy({}, {
      get: (_, k) => {
        if (own.has(String(k))) return (this.s as any)[k];
        const f = (this.calls as any)[k];
        if (!f) throw new Error(`the field may not use canvas.${String(k)}`);
        return (...a: unknown[]) => {
          for (const v of a) if (typeof v === 'number' && !Number.isFinite(v)) throw new Error(`${String(k)}(${a.join(', ')})`);
          return f(...a);
        };
      },
      set: (_, k, v) => {
        if (!own.has(String(k))) throw new Error(`the field may not set canvas.${String(k)}`);
        (this.s as any)[k] = v === 'currentColor' ? (dark ? DARK : LIGHT).ink : v;
        return true;
      },
    });
  }

  private last(): Part { const p = this.path[this.path.length - 1]; if (!p) throw new Error('a path with no moveTo'); return p; }
  private to(x: number, y: number, curved = false) { this.steps++; const p = this.last(); p.points.push([x + this.s.tx, y + this.s.ty]); p.curved ||= curved; }

  private put(how: Mark['how'], part: Part, at: number, style: unknown, text = '') {
    const pts = part.points, xs = pts.map((p) => p[0]), ys = pts.map((p) => p[1]);
    let [x0, y0, x1, y1] = [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)], shape: Mark['shape'] = part.curved ? 'curve' : how === 'stroke' ? 'line' : 'area';
    if (part.circle) { const [x, y, r] = part.circle; [x0, y0, x1, y1] = [x - r, y - r, x + r, y + r]; shape = 'circle'; } else if ((pts.length === 4 || pts.length === 5) && !part.curved) {
      const [n, e, s, w] = pts as [Point, Point, Point, Point];
      if (near(n[0], s[0]) && near(e[1], w[1]) && near(e[0] - n[0], n[0] - w[0]) && near(e[1] - n[1], s[1] - e[1]) && near(e[0] - n[0], e[1] - n[1])) shape = 'diamond';
    }
    this.marks.push({
      how, shape, x: (x0 + x1) / 2, y: (y0 + y1) / 2, r: (x1 - x0) / 2, x0, y0, x1, y1, points: pts, ink: inkOf(style), width: this.s.lineWidth,
      blend: this.s.globalCompositeOperation, alpha: this.s.globalAlpha, dash: this.s.dash, text, path: this.paths, part: at, clips: this.s.clips,
    });
  }
  private box(how: 'fill' | 'stroke', x: number, y: number, w: number, h: number) {
    this.ops++; this.paths++;
    const X = x + this.s.tx, Y = y + this.s.ty;
    this.put(how, { points: [[X, Y], [X + w, Y], [X + w, Y + h], [X, Y + h]], circle: null, curved: false }, 0, how === 'fill' ? this.s.fillStyle : this.s.strokeStyle);
    this.marks[this.marks.length - 1]!.shape = near(w, h) ? 'square' : 'box';
  }

  private readonly calls = {
    save: () => { this.stack.push({ ...this.s }); },
    restore: () => { const s = this.stack.pop(); if (!s) throw new Error('restore without a save'); this.s = s; },
    translate: (x: number, y: number) => { this.s.tx += x; this.s.ty += y; },
    setLineDash: (d: readonly number[]) => { this.s.dash = [...d]; },
    beginPath: () => { this.path = []; this.paths++; },
    moveTo: (x: number, y: number) => { this.steps++; this.path.push({ points: [[x + this.s.tx, y + this.s.ty]], circle: null, curved: false }); },
    lineTo: (x: number, y: number) => this.to(x, y),
    quadraticCurveTo: (_cx: number, _cy: number, x: number, y: number) => this.to(x, y, true),
    /** Kept as points along it, so a test can ask where it runs. */
    bezierCurveTo: (ax: number, ay: number, bx: number, by: number, x: number, y: number) => {
      const p = this.last().points, [x0, y0] = p[p.length - 1]!, { tx, ty } = this.s;
      for (let k = 1; k <= 6; k++) {
        const u = k / 6, v = 1 - u, at = (a: number, b: number, c: number, d: number) => v * v * v * a + 3 * v * v * u * b + 3 * v * u * u * c + u * u * u * d;
        p.push([at(x0, ax + tx, bx + tx, x + tx), at(y0, ay + ty, by + ty, y + ty)]);
      }
      this.steps++; this.last().curved = true;
    },
    arc: (x: number, y: number, r: number, a: number, b: number) => {
      if (Math.abs(b - a) < Math.PI * 2 - 1e-9) throw new Error('only whole circles');
      this.steps++; this.last().circle = [x + this.s.tx, y + this.s.ty, r];
    },
    clip: () => { this.s.clips = [...this.s.clips, this.path.map((p) => p.points)]; },
    fill: () => { this.ops++; this.path.forEach((p, k) => this.put('fill', p, k, this.s.fillStyle)); },
    stroke: () => { this.ops++; this.path.forEach((p, k) => this.put('stroke', p, k, this.s.strokeStyle)); },
    fillRect: (x: number, y: number, w: number, h: number) => this.box('fill', x, y, w, h),
    strokeRect: (x: number, y: number, w: number, h: number) => this.box('stroke', x, y, w, h),
    clearRect: (x: number, y: number, w: number, h: number) => {
      if (x > 0 || y > 0 || w < this.width || h < this.height) throw new Error('only the whole canvas is cleared');
      this.ops++; this.marks = [];
    },
    fillText: (text: string, x: number, y: number) => {
      this.ops++; this.paths++;
      const w = this.calls.measureText(text).width, X = x + this.s.tx - (this.s.textAlign === 'center' ? w / 2 : this.s.textAlign === 'right' ? w : 0), Y = y + this.s.ty;
      this.put('text', { points: [[X, Y - 8], [X + w, Y]], circle: null, curved: false }, 0, this.s.fillStyle, text);
    },
    measureText: (s: string) => ({ width: this.s.font.includes(STAMP) ? stampWidth(s) : s.length * 7 }),
    createLinearGradient: () => gradient(),
    createRadialGradient: () => gradient(),
    createImageData: () => ({ colorSpace: this.p3 ? 'display-p3' : 'srgb' }),
  };
}
const gradient = () => { const stops: string[] = []; return { stops, addColorStop: (_at: number, c: string) => { stops.push(c); } }; };

/** A grain as drawn: a bead, a diamond or a square, solid or hollow. */
export interface Drawn { x: number; y: number; r: number; shape: Mark['shape']; hollow: boolean; ink: string; rim: string; rimW: number }

/** The grains on a canvas: each stone once, its rim with it; shadows and added light are not grains. */
export function stones(c: Canvas): Drawn[] {
  const cast = paint(c.dark, c.p3).cast, out = new Map<string, Drawn>();
  for (const m of c.marks) {
    if (m.shape !== 'circle' && m.shape !== 'diamond' && m.shape !== 'square') continue;
    if (m.blend !== 'source-over' || m.ink === cast || m.how === 'text') continue;
    const key = `${m.path}/${m.part}`, was = out.get(key);
    if (was) { was.rim = m.ink; was.rimW = m.width; } else out.set(key, { x: m.x, y: m.y, r: m.r, shape: m.shape, hollow: m.how === 'stroke', ink: m.ink, rim: m.how === 'stroke' ? m.ink : '', rimW: m.width });
  }
  return [...out.values()];
}

/** Forget everything the field remembers between answers. */
export function forget(): void { resetSim(); resetTargets(); resetLens(); resetDraw(); resetGhosts(); hideCard(); }

/** What the person's hand is doing, as the view tells the draws; `spill`: the swarm it is on reaches past the loupe's canvas. */
export interface Hand { px: number; py: number; down: boolean; from: number; sel: string; row: string; bay: number; open: string; lx: number; live: string; spill: boolean }
const NO_HAND: Hand = { px: -1, py: -1, down: false, from: -1, sel: '', row: '', bay: -1, open: '', lx: 0, live: '', spill: false };
type Surface = 'fieldStill' | 'fieldFly' | 'fieldLoupe' | 'fieldStrip';

/**
 * The page round the field: each surface has its canvas, is drawn when an argument of it changed, and then once a
 * frame for as long as it asks to be. A draw that stops asking too soon leaves its grains in the air here too.
 */
export class Stage {
  readonly still: Canvas; readonly fly: Canvas; readonly loupe: Canvas; readonly strip: Canvas;
  now = 0;
  private asks = new Set<Surface>();
  private args = new Map<Surface, string>();
  private t: Targets | null = null;
  private hand = NO_HAND;
  constructor(readonly o: { dark?: boolean; reduced?: boolean; p3?: boolean } = {}) {
    const make = (w = 1440) => new Canvas(o.dark, o.p3, w);
    this.still = make(); this.fly = make(); this.loupe = make(480); this.strip = new Canvas(o.dark, o.p3, 358, 96);
  }
  private surfaces(): [Surface, Canvas, unknown[]][] {
    const t = this.t!, h = this.hand, still = this.o.reduced ?? false;
    if (!t.wide) return [['fieldStrip', this.strip, [t.seq, still, h.px, h.down, h.from, h.sel, h.live]]];
    return [
      ['fieldStill', this.still, [t.seq, still]],
      ['fieldFly', this.fly, [t.seq, still, h.down || h.spill ? h.px : -1, h.down || h.spill ? h.py : -1, h.down, h.from, h.sel, h.row, h.bay, h.open, false, h.live]],
      ['fieldLoupe', this.loupe, [t.seq, still, h.px, h.py, h.lx, h.sel, h.row, h.down]],
    ];
  }
  private draw(name: Surface, c: Canvas, args: unknown[], cause: string) {
    const more = drawField(name, args, c.ctx, { time: this.now, mounted: 0, cause, causes: [cause], width: c.width, height: c.height, pixelWidth: c.width, pixelHeight: c.height, scale: 1 } as never);
    if (more) this.asks.add(name); else this.asks.delete(name);
  }
  /** Give the page an answer, or move the hand: the surfaces whose arguments changed are drawn. */
  show(t: Targets | null, hand: Partial<Hand> = {}): this {
    if (t) this.t = t;
    this.hand = { ...this.hand, ...hand };
    for (const [name, c, args] of this.surfaces()) {
      const was = this.args.get(name), is = JSON.stringify(args);
      if (was === is) continue;
      this.args.set(name, is);
      this.draw(name, c, args, was === undefined ? 'mount' : 'args');
    }
    return this;
  }
  /** One frame: the surfaces that asked for it are drawn. Answers whether any asks for another. */
  frame(ms = 1000 / 60): boolean {
    this.now += ms;
    for (const [name, c, args] of this.surfaces()) if (this.asks.has(name)) this.draw(name, c, args, 'frame');
    return this.asks.size > 0;
  }
  /** Frames until none is asked for; answers how long that took (ms). `each` sees every frame. */
  rest(each?: () => void, limit = 4000): number {
    const from = this.now;
    while (this.frame()) {
      each?.();
      if (this.now - from > limit) throw new Error(`still drawing after ${limit} ms`);
    }
    each?.();
    return this.now - from;
  }
  /** The grains to be seen now, on whichever layer. */
  grains(): Drawn[] { return this.t!.wide ? [...stones(this.still), ...stones(this.fly)] : stones(this.strip); }
  get ops() { return this.still.ops + this.fly.ops + this.loupe.ops + this.strip.ops; }
  get asking() { return this.asks.size > 0; }
}
