// Time for the plates: the sheet's `out` curve and the one morph's clock. A draw
// has no clock of its own; `frame.time` is the only time it is given.

/** CSS `cubic-bezier(x1, y1, x2, y2)` as a function of progress 0..1. */
export function cubicBezier(x1: number, y1: number, x2: number, y2: number): (t: number) => number {
  const cx = 3 * x1, bx = 3 * (x2 - x1) - cx, ax = 1 - cx - bx;
  const cy = 3 * y1, by = 3 * (y2 - y1) - cy, ay = 1 - cy - by;
  const sx = (u: number) => ((ax * u + bx) * u + cx) * u;
  const sy = (u: number) => ((ay * u + by) * u + cy) * u;
  const dx = (u: number) => (3 * ax * u + 2 * bx) * u + cx;
  return (t: number) => {
    if (t <= 0) return 0;
    if (t >= 1) return 1;
    // Newton first, bisection when the slope is flat.
    let u = t;
    for (let i = 0; i < 8; i++) {
      const e = sx(u) - t;
      if (Math.abs(e) < 1e-6) return sy(u);
      const d = dx(u);
      if (Math.abs(d) < 1e-6) break;
      u -= e / d;
    }
    let lo = 0, hi = 1;
    u = t;
    for (let i = 0; i < 40; i++) {
      const x = sx(u);
      if (Math.abs(x - t) < 1e-6) break;
      if (x < t) lo = u; else hi = u;
      u = (lo + hi) / 2;
    }
    return sy(u);
  };
}

/** The sheet's `out`: Emil Kowalski's strong ease-out. */
export const OUT = cubicBezier(0.23, 1, 0.32, 1);

/** The page's one performance: tokens to dollars and back. */
export const MORPH_MS = 460;
/** Lineage lighting in and out: opacity only. */
export const LIGHT_MS = 120;

/**
 * A morph between two geometries of one plate. `begin` starts it from whatever is
 * on screen; `at` answers the geometry for a time and whether it is still moving.
 */
export class Morph<G> {
  private from: G | null = null;
  private to: G | null = null;
  private start = 0;
  private shown: G | null = null;

  constructor(private readonly mix: (a: G, b: G, t: number) => G, private readonly ms = MORPH_MS) {}

  /** Jump: nothing moves. */
  snap(to: G): void {
    this.from = null;
    this.to = to;
    this.shown = to;
  }

  /** Move from what is shown now (mid-morph included) to `to`, starting at `now`. */
  begin(to: G, now: number): void {
    this.from = this.shown ?? to;
    this.to = to;
    this.start = now;
  }

  /** Retarget without restarting: the width changed under a morph, say. */
  retarget(to: G): void {
    this.to = to;
    if (this.from === null) this.shown = to;
  }

  get target(): G | null {
    return this.to;
  }

  /** The geometry at `now`, and whether to ask for another frame. */
  at(now: number): { geo: G; moving: boolean; t: number } | null {
    if (this.to === null) return null;
    if (this.from === null) return { geo: this.to, moving: false, t: 1 };
    const raw = this.ms > 0 ? (now - this.start) / this.ms : 1;
    if (raw >= 1) {
      this.from = null;
      this.shown = this.to;
      return { geo: this.to, moving: false, t: 1 };
    }
    const t = OUT(Math.max(0, raw));
    this.shown = this.mix(this.from, this.to, t);
    return { geo: this.shown, moving: true, t };
  }
}
