import type { Frame } from '../../app.contract.d.ts';
import type { Days } from '../days';
import type { Dial } from '../dial';
import type { Rule } from '../economy';
import { drawGlyph, parsePath, vendorGlyph } from './glyphs';
import { display, fillKind, mono, sans, sectionLines, STAMP_PX, stampText, type C2 } from './ink';
import { alpha, oreColour, type Palette } from './palette';
import { drawDays, drawDial } from './time';

export const CARD_W = 1200;
export const CARD_H = 675;

export interface CardCount { key: string; name: string; count: number }

/** What the assay leads with, on the page and on the card (lib/assay.ts `leadOf`). */
export interface Lead {
  /** "What it cost", or what stands for it when nothing has a price. */
  title: string;
  figure: string;
  /** What the figure is of: "at API prices", "tokens". */
  unit: string;
  /** "Caching saved $447,726.", or '' when it saved nothing that is known. */
  saved: string;
}

export interface CardData {
  /** Of what: "all conversations", or how many filters stand. */
  scope: string;
  /** The filters as they are written, shown only with names on ('' when none stands). */
  filters: string;
  span: string;
  /** The day it was drawn, the viewer's (`29 Nov 2026`). */
  issued: string;
  lead: Lead;
  /** The figures beside it, label and value. */
  figures: [string, string][];
  /** How much of it has a known price (lib/assay.ts `coverageOf`). */
  coverage: string;
  rule: Rule;
  dial: Dial;
  /** The calendar, in the room CARD_DAYS gives it. */
  days: Days;
  /** The card counts by cost: a day with no known price is hollow. */
  cost: boolean;
  /** The labs, the one with the most first: they name the colours. */
  labs: CardCount[];
}


/** The ground's margin round the slab, and the slab's height above it (its offset). */
export const GROUND = 22, LIFT = 6;
/** The slab: struck from the ground's margin, leaving room for its offset. */
export const SLAB = { x: GROUND, y: GROUND, w: CARD_W - 2 * GROUND - LIFT, h: CARD_H - 2 * GROUND - LIFT } as const;
const PAD = 32;
const L = SLAB.x + PAD, R = SLAB.x + SLAB.w - PAD, T = SLAB.y + PAD;
const LEFT_W = 600;
/** The calendar's room on the card, under the lead and beside the figures. */
export const CARD_DAYS = { w: 610, h: 160 } as const;
const RIGHT_X = 712;
const PITCH = 14;


function mulberry(seed: number) {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

const seedOf = (s: string) => {
  let h = 0x811c9dc5;
  for (let i = 0; i < s.length; i++) { h ^= s.charCodeAt(i); h = Math.imul(h, 0x01000193) >>> 0; }
  return h;
};

function ground(c: C2, p: Palette, seed: number) {
  c.fillStyle = p.page;
  c.fillRect(0, 0, CARD_W, CARD_H);
  if (!p.dark) {
    const r = mulberry(seed);
    c.fillStyle = alpha(p.ink, 0.05);
    for (let i = 0; i < 2400; i++) c.fillRect(Math.round(r() * CARD_W), Math.round(r() * CARD_H), 1, 1);
    c.fillStyle = alpha(p.raised, 0.7);
    for (let i = 0; i < 900; i++) c.fillRect(Math.round(r() * CARD_W), Math.round(r() * CARD_H), 1, 1);
  }
  c.fillStyle = alpha(p.ink, 0.1);
  for (let y = PITCH / 2; y < CARD_H; y += PITCH) for (let x = PITCH / 2; x < CARD_W; x += PITCH) c.fillRect(x, y, 1, 1);
  c.fillStyle = alpha(p.ink, 0.16);
  for (let y = PITCH / 2; y < CARD_H; y += 5 * PITCH) {
    for (let x = PITCH / 2; x < CARD_W; x += 5 * PITCH) { c.fillRect(x - 3, y, 7, 1); c.fillRect(x, y - 3, 1, 7); }
  }
}

function slab(c: C2, p: Palette) {
  const { x, y, w, h } = SLAB;
  if (p.dark) {
    c.strokeStyle = p.lineStrong;
    c.lineWidth = 1.5;
    c.strokeRect(x + LIFT + 0.75, y + LIFT + 0.75, w - 1.5, h - 1.5);
  } else {
    c.fillStyle = p.shadow;
    c.fillRect(x + LIFT, y + LIFT, w, h);
  }
  c.fillStyle = p.raised;
  c.fillRect(x, y, w, h);
  c.strokeStyle = p.ink;
  c.lineWidth = 2;
  c.strokeRect(x + 1, y + 1, w - 2, h - 2);
}


const RIFFLES = [
  { ops: parsePath('M54 32A24 24 0 1 1 32 8'), width: 5.6, opacity: 1 },
  { ops: parsePath('M44 35A16 16 0 1 1 28 19'), width: 5, opacity: 0.72 },
  { ops: parsePath('M34 38A8.5 8.5 0 1 1 25.5 29.5'), width: 4.4, opacity: 0.45 },
];

/** The mark at (x, y), `size` px square: riffles in `ink`, the fleck in `fleck` (none: an empty pan). */
export function panMark(c: C2, x: number, y: number, size: number, ink: string, fleck: string | null): void {
  c.save();
  c.translate(x, y);
  c.scale(size / 64, size / 64);
  c.strokeStyle = ink;
  c.lineCap = 'butt';
  for (const r of RIFFLES) {
    c.globalAlpha = r.opacity;
    c.lineWidth = r.width;
    c.beginPath();
    for (const op of r.ops) {
      if (op[0] === 'M') c.moveTo(op[1], op[2]);
      else if (op[0] === 'L') c.lineTo(op[1], op[2]);
      else if (op[0] === 'C') c.bezierCurveTo(op[1], op[2], op[3], op[4], op[5], op[6]);
    }
    c.stroke();
  }
  c.globalAlpha = 1;
  if (fleck) {
    c.fillStyle = fleck;
    c.beginPath();
    c.arc(24, 40, 6.2, 0, Math.PI * 2);
    c.fill();
  }
  c.restore();
}


function tracked(c: C2, text: string, x: number, y: number, colour: string, px: number, track: number, align: CanvasTextAlign = 'left', weight = 400) {
  c.save();
  c.font = mono(px, weight);
  c.fillStyle = colour;
  c.textAlign = align;
  c.textBaseline = 'alphabetic';
  (c as { letterSpacing?: string }).letterSpacing = `${track}px`;
  c.fillText(text, x, y);
  c.restore();
}

export interface CardOptions { names: boolean; frame: Frame }

/** The foot's labs, each a mark, its name and its count in Martian Mono. */
const LEGEND = { px: 12, mark: 14, markGap: 6, itemGap: 22 } as const;
const labText = (l: CardCount) => `${l.name} ${l.count.toLocaleString('en-US')}`;

/** How many labs the foot names in `room` px: as many as it holds whole, the largest first. */
export function labsIn(labs: readonly CardCount[], room: number, measure: (text: string) => number): number {
  let w = -LEGEND.itemGap, n = 0;
  for (const l of labs) {
    w += LEGEND.mark + LEGEND.markGap + measure(labText(l)) + LEGEND.itemGap;
    if (w > room) break;
    n++;
  }
  return n;
}

export function drawCard(c: C2, p: Palette, d: CardData, o: CardOptions): void {
  const f = o.frame;
  c.clearRect(0, 0, f.width, f.height);
  c.save();
  c.scale(f.width / CARD_W, f.height / CARD_H);

  ground(c, p, seedOf(`${d.scope} ${d.filters} ${d.span}`));
  slab(c, p);

  panMark(c, L, T - 2, 26, p.ink, p.kept);
  stampText(c, 'siftd', L + 38, T + 18, p.ink, 2 * STAMP_PX, 'left');
  tracked(c, d.issued, R, T + 17, p.inkSoft, 14, 0, 'right');
  c.fillStyle = p.ink;
  c.fillRect(L, T + 32, R - L, 1.5);

  const scope = o.names && d.filters !== '' ? d.filters : d.scope;
  tracked(c, `${scope}  ·  ${d.span}`, L, T + 60, p.inkSoft, 13, 0);

  c.save();
  c.textBaseline = 'alphabetic';
  c.textAlign = 'left';
  c.font = sans(38, true);
  c.fillStyle = p.ink;
  c.fillText(d.lead.title, L - 2, T + 116);
  (c as { fontVariantNumeric?: string }).fontVariantNumeric = 'tabular-nums';
  let size = 132;
  for (; size > 60; size -= 4) {
    c.font = display(size);
    (c as { letterSpacing?: string }).letterSpacing = `${-0.03 * size}px`;
    if (c.measureText(d.lead.figure).width <= LEFT_W) break;
  }
  c.fillStyle = p.kept;
  c.fillText(d.lead.figure, L - 6, T + 230);
  c.restore();
  tracked(c, d.lead.saved === '' ? d.lead.unit : `${d.lead.unit}. ${d.lead.saved}`, L, T + 268, p.inkSoft, 15, 0);

  const RY = T + 284, RH = 14;
  const r = d.rule;
  if (r.present) {
    const k = LEFT_W / Math.max(1, r.tick, r.paidWidth + r.over.w);
    c.save();
    c.translate(L, 0);
    for (const s of r.paid) fillKind(c, p, s.hatch, s.x * k, RY, s.w * k, RH);
    if (r.paidWidth > 0) sectionLines(c, p, [], 0, r.paidWidth * k, RY, RH);
    if (r.kept.w > 0) {
      fillKind(c, p, 'saved', r.kept.x * k, RY, r.kept.w * k, RH);
    }
    c.restore();
  }

  c.save();
  c.translate(L - 4, T + 328 + Math.max(0, (CARD_DAYS.h - d.days.height) / 2));
  drawDays(c, p, { days: d.days, cost: d.cost, hot: '', from: '', to: '' }, f, false);
  for (const l of d.days.labels) if (l.kind === 'month') stampText(c, l.text, l.x, l.y, p.inkSoft);
  c.restore();

  const DIAL = 270;
  c.save();
  c.translate(R - DIAL, T + 46);
  drawDial(c, p, { dial: d.dial, oreOf: (lab) => labOre(lab), px: -1, py: -1, focus: '' }, { ...f, width: DIAL, height: DIAL } as Frame, false);
  c.restore();
  figures(c, p, d, RIGHT_X, T + 330, R - RIGHT_X);

  c.fillStyle = alpha(p.ink, 0.35);
  c.fillRect(L, T + 500, R - L, 1);
  const measure = (t: string) => { c.font = mono(LEGEND.px); return c.measureText(t).width; };
  let x = L;
  for (const l of d.labs.slice(0, labsIn(d.labs, R - L - measure(d.coverage) - 40, measure))) {
    drawGlyph(c, vendorGlyph(l.key), x, T + 525, LEGEND.mark, oreColour(p, labOre(l.key)));
    x += LEGEND.mark + LEGEND.markGap;
    tracked(c, labText(l), x, T + 536, p.inkSoft, LEGEND.px, 0);
    x += measure(labText(l)) + LEGEND.itemGap;
  }
  tracked(c, d.coverage, R, T + 536, p.inkSoft, 12, 0, 'right');

  c.restore();
}

const labOre = (lab: string) => (lab === 'anthropic' ? 'ore.clay' : lab === 'openai' ? 'ore.jade' : lab === 'google' ? 'ore.lapis' : 'ore.slate');

function figures(c: C2, p: Palette, d: CardData, x: number, y: number, w: number) {
  const colW = w / 2, rowH = 32, base = 22;
  c.fillStyle = p.lineStrong;
  c.fillRect(x, y, w, 1.5);
  d.figures.forEach(([label, value], i) => {
    const col = i % 2, row = Math.floor(i / 2);
    const lx = x + col * colW, ly = y + row * rowH;
    stampText(c, label, lx + (col ? 12 : 0), ly + base, p.inkSoft);
    c.save();
    c.font = mono(15, 500);
    c.fillStyle = p.ink;
    c.textAlign = 'right';
    c.textBaseline = 'alphabetic';
    c.fillText(value, lx + colW - (col ? 0 : 12), ly + base);
    c.restore();
    c.fillStyle = p.line;
    c.fillRect(lx, ly + rowH, colW, 1);
    if (col === 1) c.fillRect(lx, ly + 4, 1, rowH - 8);
  });
}

