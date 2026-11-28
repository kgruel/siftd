// Plates III and IV: the days (a dot-matrix calendar) and the hours (a 24-hour dial).
// days.ts and dial.ts hold the numbers; this draws them. Area is weight, colour the
// lab; empty days are seeds; the dial's `kept` hands are the almanac's sunrise and
// sunset, with the wash of the working day between them.
import type { Frame } from '../../app.contract.d.ts';
import { mixDays, NUMERAL, type Days, type Dot } from '../days';
import { HOUR_ANGLE, hitDial, mixDial, type Dial, type DialGeometry } from '../dial';
import { Morph } from './ease';
import { mono, type C2 } from './ink';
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
  for (const dot of days.dots) drawDot(c, p, dot, d, days);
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
  const { dial } = d;
  const ringOuter = g.r0 + 7 * (g.ringWidth + g.gap) - g.gap;
  const hit = d.px >= 0 ? hitDial(d.px, d.py, g) : null;
  const hotHour = d.focus.startsWith('h') ? Number(d.focus.slice(1)) : hit?.kind === 'rim' ? hit.hour : -1;
  const hotDay = d.focus.startsWith('d') ? Number(d.focus.slice(1)) : hit?.kind === 'cell' ? hit.day : -1;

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
  // Ticks and the four hours named.
  c.strokeStyle = p.inkFaint;
  c.lineWidth = 1;
  c.beginPath();
  for (let h = 0; h < 24; h++) {
    const a = h * HOUR_ANGLE - Math.PI / 2;
    const r0 = g.rimInner - 3, r1 = g.rimInner - (h % 6 === 0 ? 0 : 1.5);
    c.moveTo(g.cx + r0 * Math.cos(a), g.cy + r0 * Math.sin(a));
    c.lineTo(g.cx + r1 * Math.cos(a), g.cy + r1 * Math.sin(a));
  }
  c.stroke();
  // The four hours named on the outside, except where a hand's own label stands.
  const near = (h: number, x: number) => Math.min(Math.abs(h - x), 24 - Math.abs(h - x)) < 1.3;
  const hands = dial.rises && dial.sets ? [dial.rises, dial.sets] : [];
  c.font = mono(9.5);
  c.fillStyle = p.inkMute;
  c.textAlign = 'center';
  c.textBaseline = 'middle';
  const rl = g.rimInner + g.rimMax + 11;
  for (const h of [0, 6, 12, 18]) {
    if (hands.some((x) => near(x.hour, h))) continue;
    const a = h * HOUR_ANGLE - Math.PI / 2;
    c.fillText(String(h).padStart(2, '0'), g.cx + rl * Math.cos(a), g.cy + rl * Math.sin(a));
  }
  // The hands: when the working day rises and sets, named at the rim.
  const hand = (hour: number, label: string, at: number) => {
    const a = hour * HOUR_ANGLE - Math.PI / 2;
    const r0 = g.r0 - 12, r1 = g.rimInner + g.rimMax + 2;
    c.strokeStyle = p.kept;
    c.lineWidth = 1.5;
    c.beginPath();
    c.moveTo(g.cx + r0 * Math.cos(a), g.cy + r0 * Math.sin(a));
    c.lineTo(g.cx + r1 * Math.cos(a), g.cy + r1 * Math.sin(a));
    c.stroke();
    c.fillStyle = p.kept;
    c.beginPath();
    c.arc(g.cx + r0 * Math.cos(a), g.cy + r0 * Math.sin(a), 2.2, 0, Math.PI * 2);
    c.fill();
    c.font = mono(9.5, 500);
    const b = at * HOUR_ANGLE - Math.PI / 2;
    c.fillText(label, g.cx + rl * Math.cos(b), g.cy + rl * Math.sin(b));
  };
  if (dial.rises && dial.sets) {
    // Two hands close together fan their labels apart along the rim.
    let ra = dial.rises.hour, sa = dial.sets.hour;
    if (near(ra, sa)) {
      let d = sa - ra;
      if (d > 12) d -= 24;
      if (d < -12) d += 24;
      const mid = ra + d / 2;
      ra = mid - 0.75 * Math.sign(d || 1);
      sa = mid + 0.75 * Math.sign(d || 1);
    }
    hand(dial.rises.hour, dial.rises.label, ra);
    hand(dial.sets.hour, dial.sets.label, sa);
  }
}
