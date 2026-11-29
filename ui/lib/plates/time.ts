// Plates III and IV: the days (a dot-matrix calendar) and the hours (a 24-hour dial).
// days.ts and dial.ts hold the numbers; this draws them. Area is weight, colour the
// lab; empty days are seeds, and every week has its drafted tick. The dial is a
// surveyor's: a graduated ring (quarter hours, hours, the four quarters of the day),
// the four quarters named in the stamp's pixel numerals, a reticle at its centre,
// and one pyrite needle laid on the busiest hour. Where the working day rises and
// sets is drafted across the ring in ink, the wash of the working day between them.
import type { Frame } from '../../app.contract.d.ts';
import { mixDays, NUMERAL, type Days, type Dot } from '../days';
import { HOUR_ANGLE, hitDial, mixDial, type Dial, type DialGeometry } from '../dial';
import { Morph } from './ease';
import { mono, stampText, type C2 } from './ink';
import { tickInk } from './frame';
import { alpha, oreColour, type Palette } from './palette';

// ---- Plate III ---------------------------------------------------------------------

export const daysMorph = new Morph<Days>(mixDays);

export interface DaysDraw {
  days: Days;
  /** The cost basis draws an unpriced day hollow, never as a zero. */
  cost: boolean;
  hot: string;
  /** A dragged run, inclusive; '' when none. */
  from: string;
  to: string;
}

function disc(c: C2, x: number, y: number, r: number) {
  c.beginPath();
  c.arc(x, y, r, 0, Math.PI * 2);
}

/** A page's week ticks stand at the gutter's right edge, left of Monday's column. */
const PAGE_TICK_X = 33;

export function drawDays(c: C2, p: Palette, d: DaysDraw, f: Frame): void {
  c.clearRect(0, 0, f.width, f.height);
  const { days } = d;
  const run = d.from !== '' && d.to !== '';
  const [lo, hi] = d.from <= d.to ? [d.from, d.to] : [d.to, d.from];
  const page = days.form === 'page';
  // A cell's top left: its dot is nudged right and down inside it, away from the numeral.
  const cell = days.pitch / 2 + days.nudge;
  // The run's wash first, under its dots.
  if (run) {
    c.fillStyle = p.keptWash;
    for (const dot of days.dots) {
      if (!dot.inSpan || dot.key < lo || dot.key > hi) continue;
      const s = days.pitch;
      c.fillRect(dot.x - cell + (page ? 2 : 0.5), dot.y - cell + (page ? 2 : 0.5), s - (page ? 4 : 1), s - (page ? 4 : 1));
    }
  }
  if (page) {
    c.font = mono(NUMERAL.size);
    c.textAlign = 'left';
    c.textBaseline = 'alphabetic';
    c.fillStyle = p.inkFaint;
    for (const dot of days.dots) c.fillText(String(dot.dom), dot.x - cell + NUMERAL.x, dot.y - cell + NUMERAL.baseline);
  }
  weekTicks(c, p, days);
  for (const dot of days.dots) drawDot(c, p, dot, d, days);
}

/**
 * The drafted week ticks: under each band's grid a 2 px tick for every week, 5 px for the week a
 * month begins in; on a page, a tick at the gutter's edge for every week's row.
 */
export function weekTicks(c: C2, p: Palette, days: Days): void {
  const band = (y: number) => { let i = 0; days.bands.forEach((b, j) => { if (b.y <= y) i = j; }); return i; };
  const starts = new Set(days.labels.filter((l) => l.kind === 'month').map((l) => `${band(l.y)}:${Math.round(l.x)}`));
  c.save();
  c.strokeStyle = tickInk(p);
  c.lineWidth = 1;
  c.beginPath();
  for (const l of days.labels) {
    if (l.kind !== 'week') continue;
    if (days.form === 'bands') {
      const x = Math.round(l.x) + 0.5, top = Math.round(l.y - 4);
      const long = starts.has(`${band(l.y)}:${Math.round(l.x - days.pitch / 2)}`);
      c.moveTo(x, top); c.lineTo(x, top + (long ? 5 : 2));
    } else {
      const y = Math.round(l.y) + 0.5;
      c.moveTo(PAGE_TICK_X - 4, y); c.lineTo(PAGE_TICK_X, y);
    }
  }
  c.stroke();
  c.restore();
}

function drawDot(c: C2, p: Palette, dot: Dot, d: DaysDraw, days: Days) {
  if (!dot.inSpan) {
    if (days.form === 'bands') { c.fillStyle = p.lineSoft; c.fillRect(dot.x - 0.75, dot.y - 0.75, 1.5, 1.5); }
    return;
  }
  if (dot.count === 0) {
    c.fillStyle = p.line;
    c.fillRect(dot.x - 0.75, dot.y - 0.75, 1.5, 1.5);
  } else if (d.cost && dot.weight <= 0) {
    // Worked, but nothing in it has a known price: a hollow ring, never a zero.
    disc(c, dot.x, dot.y, Math.max(2.5, days.rMax * 0.32));
    c.strokeStyle = p.inkMute;
    c.lineWidth = 1;
    c.setLineDash([1.5, 1.5]);
    c.stroke();
    c.setLineDash([]);
  } else {
    disc(c, dot.x, dot.y, Math.max(1, dot.r));
    c.fillStyle = dot.ore ? oreColour(p, dot.ore) : p.inkSoft;
    c.fill();
  }
  if (dot.key === d.hot) {
    disc(c, dot.x, dot.y, Math.max(3, dot.r) + 2.5);
    c.strokeStyle = p.ink;
    c.lineWidth = 1.2;
    c.stroke();
  }
}

// ---- Plate IV ----------------------------------------------------------------------

export const DIAL_SIZE = 380;

/** The dial's rings and rim for a canvas `size` px square. */
export function dialGeometry(size: number): DialGeometry {
  const k = size / DIAL_SIZE;
  return { cx: size / 2, cy: size / 2, r0: 56 * k, ringWidth: 9.4 * k, gap: 1.4 * k, rimInner: 138 * k, rimMax: 32 * k };
}

export const dialMorph = new Morph<Dial>(mixDial);

const HEAT = [0.07, 0.22, 0.42, 0.66, 0.92];
const heat = (level: number, dark: boolean) => {
  const l = Math.max(0, Math.min(4, level));
  const i = Math.floor(l), f = l - i;
  const lo = i === 0 && dark ? 0.1 : HEAT[i]!;
  const hi = HEAT[Math.min(4, i + 1)]!;
  return lo + (hi - lo) * f;
};

function sector(c: C2, g: DialGeometry, a0: number, a1: number, r0: number, r1: number) {
  const q = -Math.PI / 2;
  c.beginPath();
  c.arc(g.cx, g.cy, r1, a0 + q, a1 + q);
  c.arc(g.cx, g.cy, Math.max(0, r0), a1 + q, a0 + q, true);
  c.closePath();
}

export interface DialDraw {
  dial: Dial;
  /** The lab's ore token. */
  oreOf: (lab: string) => string;
  px: number;
  py: number;
  /** A focused hour button ('' none), `h07`, or weekday `d2`. */
  focus: string;
}

export function drawDial(c: C2, p: Palette, d: DialDraw, f: Frame, clear = true): void {
  if (clear) c.clearRect(0, 0, f.width, f.height);
  const g = dialGeometry(Math.min(f.width, f.height));
  const k = g.rimInner / 138;
  const { dial } = d;
  const ringOuter = g.r0 + 7 * (g.ringWidth + g.gap) - g.gap;
  const hit = d.px >= 0 ? hitDial(d.px, d.py, g) : null;
  const hotHour = d.focus.startsWith('h') ? Number(d.focus.slice(1)) : hit?.kind === 'rim' ? hit.hour : -1;
  const hotDay = d.focus.startsWith('d') ? Number(d.focus.slice(1)) : hit?.kind === 'cell' ? hit.day : -1;
  const at = (hour: number, r: number) => {
    const a = hour * HOUR_ANGLE - Math.PI / 2;
    return [g.cx + r * Math.cos(a), g.cy + r * Math.sin(a)] as const;
  };

  // The working day: kept.wash from rises to sets, clockwise, behind the rings.
  if (dial.rises && dial.sets) {
    let a0 = dial.rises.hour * HOUR_ANGLE, a1 = dial.sets.hour * HOUR_ANGLE;
    if (a1 <= a0) a1 += Math.PI * 2;
    sector(c, g, a0, a1, g.r0 - 7, ringOuter + 4);
    c.fillStyle = p.keptWash;
    c.fill();
  }
  // Seven rings, Monday innermost: the week's hours bent round.
  const nudge = 0.012;
  for (const cell of dial.cells) {
    const inner = g.r0 + cell.day * (g.ringWidth + g.gap);
    sector(c, g, cell.hour * HOUR_ANGLE + nudge, (cell.hour + 1) * HOUR_ANGLE - nudge, inner, inner + g.ringWidth);
    c.fillStyle = alpha(p.ink, heat(cell.level, p.dark));
    c.fill();
  }
  if (hotDay >= 0) {
    const inner = g.r0 + hotDay * (g.ringWidth + g.gap);
    c.strokeStyle = p.ink;
    c.lineWidth = 1;
    for (const r of [inner - 0.5, inner + g.ringWidth + 0.5]) { c.beginPath(); c.arc(g.cx, g.cy, r, 0, Math.PI * 2); c.stroke(); }
  }
  // The rim: an hour's bar, stacked by lab.
  for (const bar of dial.rim) {
    const a0 = bar.hour * HOUR_ANGLE + 0.02, a1 = (bar.hour + 1) * HOUR_ANGLE - 0.02;
    for (const s of bar.stack) {
      if (s.to - s.from <= 0.0005) continue;
      sector(c, g, a0, a1, g.rimInner + s.from * g.rimMax, g.rimInner + s.to * g.rimMax);
      c.fillStyle = oreColour(p, d.oreOf(s.lab));
      c.fill();
    }
    if (bar.hour === hotHour) {
      sector(c, g, a0 - 0.01, a1 + 0.01, g.rimInner - 2, g.rimInner + Math.max(bar.length, 0.08) * g.rimMax + 2);
      c.strokeStyle = p.ink;
      c.lineWidth = 1.2;
      c.stroke();
    }
  }

  // The graduated ring between the week and the rim: a circle, and inward from it a tick every
  // quarter hour, longer every hour, longest at the day's four quarters.
  const R = g.rimInner - 3.5;
  c.strokeStyle = p.dark ? p.inkMute : p.inkSoft;
  c.lineWidth = 1;
  c.beginPath();
  c.arc(g.cx, g.cy, R, 0, Math.PI * 2);
  for (let q = 0; q < 96; q++) {
    const hour = q / 4, len = q % 24 === 0 ? 6 * k + 1 : q % 4 === 0 ? 3.5 * k : 1.5 * k;
    const [x0, y0] = at(hour, R), [x1, y1] = at(hour, R - len);
    c.moveTo(x0, y0); c.lineTo(x1, y1);
  }
  c.stroke();

  // The reticle: a drafted cross in the open centre, broken round the pivot.
  const arm = Math.max(6, g.r0 - 10), gap = 7;
  c.strokeStyle = p.dark ? alpha(p.inkSoft, 0.6) : alpha(p.ink, 0.45);
  c.beginPath();
  for (const [sx, sy] of [[1, 0], [-1, 0], [0, 1], [0, -1]] as const) {
    c.moveTo(Math.round(g.cx + sx * gap) + (sy === 0 ? 0 : 0.5), Math.round(g.cy + sy * gap) + (sx === 0 ? 0 : 0.5));
    c.lineTo(Math.round(g.cx + sx * arm) + (sy === 0 ? 0 : 0.5), Math.round(g.cy + sy * arm) + (sx === 0 ? 0 : 0.5));
  }
  c.stroke();

  // Where the working day rises and sets, drafted across the ring in ink and named outside the rim.
  const near = (h: number, x: number) => Math.min(Math.abs(h - x), 24 - Math.abs(h - x)) < 1.3;
  const hands = dial.rises && dial.sets ? [dial.rises, dial.sets] : [];
  const rl = g.rimInner + g.rimMax + 11 * k;
  if (dial.rises && dial.sets) {
    // Two marks close together fan their names apart along the rim.
    let ra = dial.rises.hour, sa = dial.sets.hour;
    if (near(ra, sa)) {
      let dd = sa - ra;
      if (dd > 12) dd -= 24;
      if (dd < -12) dd += 24;
      const mid = ra + dd / 2;
      ra = mid - 0.75 * Math.sign(dd || 1);
      sa = mid + 0.75 * Math.sign(dd || 1);
    }
    c.save();
    c.strokeStyle = p.dark ? p.inkSoft : p.ink;
    c.lineWidth = 1;
    c.setLineDash([2, 2]);
    c.beginPath();
    for (const h of hands) {
      const [x0, y0] = at(h.hour, ringOuter + 2), [x1, y1] = at(h.hour, g.rimInner + g.rimMax + 3);
      c.moveTo(x0, y0); c.lineTo(x1, y1);
    }
    c.stroke();
    c.restore();
    c.font = mono(Math.max(8.5, 9.5 * k));
    c.fillStyle = p.inkSoft;
    c.textAlign = 'center';
    c.textBaseline = 'middle';
    for (const [h, hourAt] of [[dial.rises, ra], [dial.sets, sa]] as const) {
      const [x, y] = at(hourAt, rl);
      c.fillText(h.label, x, y);
    }
  }

  // The day's four quarters in the stamp's pixel numerals, outside the rim, where no mark is named.
  for (const h of [0, 6, 12, 18]) {
    if (hands.some((x) => near(x.hour, h))) continue;
    const [x, y] = at(h, rl);
    stampText(c, String(h).padStart(2, '0'), x, Math.round(y + 4), p.inkSoft, undefined, 'center');
  }

  // The needle: pyrite, from a counterweight through the pivot to the busiest hour's middle.
  if (dial.busiest !== null) {
    const hour = dial.busiest + 0.5;
    const [tx, ty] = at(hour, g.rimInner - 6), [bx, by] = at(hour + 12, Math.max(10, g.r0 * 0.42));
    const a = hour * HOUR_ANGLE - Math.PI / 2, nx = -Math.sin(a), ny = Math.cos(a);
    c.save();
    c.fillStyle = p.kept;
    // A long thin blade to the tip, a short wide tail behind the pivot (one closed shape).
    const w = 2.2;
    c.beginPath();
    c.moveTo(tx, ty);
    c.lineTo(g.cx + nx * w, g.cy + ny * w);
    c.lineTo(bx + nx * w * 1.6, by + ny * w * 1.6);
    c.lineTo(bx - nx * w * 1.6, by - ny * w * 1.6);
    c.lineTo(g.cx - nx * w, g.cy - ny * w);
    c.closePath();
    c.fill();
    // The pivot: a pyrite boss with the slab's ground at its heart.
    c.beginPath();
    c.arc(g.cx, g.cy, 4.5, 0, Math.PI * 2);
    c.fill();
    c.fillStyle = p.raised;
    c.beginPath();
    c.arc(g.cx, g.cy, 1.6, 0, Math.PI * 2);
    c.fill();
    c.restore();
  }
}
