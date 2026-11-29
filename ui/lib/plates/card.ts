// Section VII, the specimen card: the pan's assay as a 1200 x 675 poster on one
// canvas. The preview on the assay page and the card at its own address
// (/assay/card?m=…) are this one drawing, scaled, so a screenshot of the card is the
// artefact. It carries figures, marks and shapes only: never a conversation's text,
// and workspace names only when they are switched on.
import type { Frame } from '../../app.contract.d.ts';
import type { Flow } from '../alluvial';
import { ribbonPath } from '../alluvial';
import type { Dial } from '../dial';
import { KIND_HATCH, type Hatch, type KindKey, type Rule } from '../economy';
import { compact, dollars } from '../format';
import { drawGlyph, harnessGlyph, vendorGlyph } from './glyphs';
import { display, fillKind, mono, sans, STAMP_PX, stampText, type C2 } from './ink';
import { alpha, oreColour, type Palette } from './palette';
import { drawDial } from './time';

export const CARD_W = 1200;
/** Names on the card's small flow (models, floors, bill): off, so the poster prints clean. */
const CARD_FLOW_NAMES = false;
export const CARD_H = 675;

export interface CardCount { key: string; name: string; count: number }

export interface CardData {
  number: string;
  /** "THE PAN", or the floor's name when one workspace stands (shown only with names on). */
  scope: string;
  floorName: string;
  conversations: number;
  span: string;
  issued: string;
  days: number;
  tokens: number;
  hitShare: number;
  pricedShare: number;
  unpricedConversations: number;
  paid: number | null;
  kept: number | null;
  full: number | null;
  rule: Rule;
  calls: number;
  failed: number;
  flow: Flow;
  /** Workspace node keys to names, drawn only with names on. */
  wsNames: Record<string, string>;
  dial: Dial;
  /** The span's days, one dot each (weeks, past 120 days): weight 0..1 and the lab ore that holds two thirds, or null. */
  strip: { w: number; ore: string | null }[];
  stripUnit: string;
  harnesses: CardCount[];
  labs: CardCount[];
  basis: string;
}

// ---- Paper --------------------------------------------------------------------------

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

/** Texture never carries data: fibre and specks on paper, a fine speckle with sparse inclusions on obsidian. */
function grain(c: C2, p: Palette, seed: number) {
  const r = mulberry(seed);
  c.save();
  if (!p.dark) {
    // Fibres: short, faint, mostly along the sheet.
    c.strokeStyle = alpha(p.inkSoft, 0.045);
    c.lineWidth = 0.6;
    c.beginPath();
    for (let i = 0; i < 420; i++) {
      const x = r() * CARD_W, y = r() * CARD_H, len = 3 + r() * 9, a = (r() - 0.5) * 0.9;
      c.moveTo(x, y);
      c.lineTo(x + len * Math.cos(a), y + len * Math.sin(a));
    }
    c.stroke();
    c.fillStyle = alpha(p.ink, 0.05);
    for (let i = 0; i < 2600; i++) c.fillRect(r() * CARD_W, r() * CARD_H, 0.9, 0.9);
    c.fillStyle = alpha(p.raised, 0.6);
    for (let i = 0; i < 2200; i++) c.fillRect(r() * CARD_W, r() * CARD_H, 1.2, 1.2);
  } else {
    c.fillStyle = alpha(p.ink, 0.04);
    for (let i = 0; i < 3600; i++) c.fillRect(r() * CARD_W, r() * CARD_H, 0.9, 0.9);
    c.fillStyle = alpha(p.ink, 0.16);
    for (let i = 0; i < 160; i++) c.fillRect(r() * CARD_W, r() * CARD_H, 1, 1);
  }
  c.restore();
}

const seedOf = (s: string) => {
  let h = 0x811c9dc5;
  for (let i = 0; i < s.length; i++) { h ^= s.charCodeAt(i); h = Math.imul(h, 0x01000193) >>> 0; }
  return h;
};

/** Telemetry set small and tracked: Martian Mono, as written (figures keep their case). */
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

// ---- The card ------------------------------------------------------------------------

const M = 64;
const LEFT_W = 560;
const RIGHT_X = 724;

export interface CardOptions { names: boolean; frame: Frame }

export function drawCard(c: C2, p: Palette, d: CardData, o: CardOptions): void {
  const f = o.frame;
  c.clearRect(0, 0, f.width, f.height);
  c.save();
  c.scale(f.width / CARD_W, f.height / CARD_H);

  // The sheet, its grain and its border: a double rule, as an engraver's plate.
  c.fillStyle = p.page;
  c.fillRect(0, 0, CARD_W, CARD_H);
  grain(c, p, seedOf(d.number));
  c.strokeStyle = alpha(p.ink, p.dark ? 0.5 : 0.62);
  c.lineWidth = 1;
  c.strokeRect(24.5, 24.5, CARD_W - 49, CARD_H - 49);
  c.strokeStyle = alpha(p.ink, p.dark ? 0.28 : 0.3);
  c.lineWidth = 0.5;
  c.strokeRect(30.25, 30.25, CARD_W - 60.5, CARD_H - 60.5);

  // The head: what it is, and which.
  // A large stamp (twice STAMP_PX: two device pixels a design pixel on the 1200 px card).
  stampText(c, 'siftd · assay certificate', M, 68, p.ink, 2 * STAMP_PX, 'left');
  stampText(c, `no. ${d.number} · issued ${d.issued}`, CARD_W - M, 68, p.inkMute, 2 * STAMP_PX, 'right');
  c.fillStyle = alpha(p.ink, 0.4);
  c.fillRect(M, 84, CARD_W - 2 * M, 1);

  const scope = o.names && d.floorName !== '' ? d.floorName : d.scope;
  tracked(c, `${scope}  ·  ${d.conversations.toLocaleString('en-US')} conversation${d.conversations === 1 ? '' : 's'}  ·  ${d.span}`, M, 122, p.inkSoft, 12.5, 0.4);

  // The dividend: the one number the card is for.
  c.save();
  c.textBaseline = 'alphabetic';
  c.textAlign = 'left';
  const negative = d.kept !== null && d.kept < -0.005;
  c.font = sans(42, true);
  c.fillStyle = p.ink;
  c.fillText(d.kept === null ? 'No known price' : negative ? 'Caching cost' : 'Caching kept', M - 2, 160);
  // The hero numeral: Syne 700, tabular, tracked in by 0.03 em.
  c.font = display(140);
  (c as { fontVariantNumeric?: string }).fontVariantNumeric = 'tabular-nums';
  c.fillStyle = d.kept === null ? p.inkMute : negative ? p.inkSoft : p.kept;
  (c as { letterSpacing?: string }).letterSpacing = '-4px';
  const numeral = d.kept === null ? '–' : dollars(Math.abs(d.kept));
  c.fillText(numeral, M - 6, 296);
  c.restore();
  c.save();
  c.font = mono(15);
  c.fillStyle = p.inkSoft;
  c.textBaseline = 'alphabetic';
  const line = d.full === null || d.paid === null
    ? 'nothing in the pan has a known price'
    : negative ? `more than it saved · paid ${dollars(d.paid)}` : `of ${dollars(d.full)} at full price  ·  paid ${dollars(d.paid)}`;
  c.fillText(line, M, 350);
  c.restore();

  // The rule under it: paid by kind, then what caching kept, to the tick at full price.
  const RY = 366, RH = 14;
  const r = d.rule;
  if (r.present) {
    const k = LEFT_W / Math.max(1, r.tick, r.paidWidth + r.over.w);
    c.save();
    c.translate(M, 0);
    for (const s of r.paid) fillKind(c, p, s.hatch, s.x * k, RY, s.w * k, RH);
    if (r.kept.w > 0) {
      fillKind(c, p, 'kept', r.kept.x * k, RY, r.kept.w * k, RH);
      c.strokeStyle = alpha(p.kept, 0.7);
      c.lineWidth = 1;
      c.strokeRect(r.kept.x * k + 0.5, RY + 0.5, r.kept.w * k - 1, RH - 1);
    }
    c.strokeStyle = p.ink;
    c.setLineDash([2, 2]);
    c.beginPath();
    c.moveTo(r.tick * k - 0.5, RY - 6);
    c.lineTo(r.tick * k - 0.5, RY + RH + 6);
    c.stroke();
    c.setLineDash([]);
    c.restore();
  }

  // A small course of the weight: harness, lab, model, workspace, bill.
  drawMiniFlow(c, p, d, o.names, M, 418, LEFT_W, 150);

  // The hours, on the right: the dial and its figures.
  c.save();
  c.translate(RIGHT_X + 40, 104);
  drawDial(c, p, { dial: d.dial, oreOf: (lab) => labOre(lab), px: -1, py: -1, focus: '' }, { ...f, width: 300, height: 300 } as Frame, false);
  c.restore();
  figures(c, p, d, RIGHT_X, 444);

  // The calendar band: each day of the span (or week), area as weight, colour the lab.
  drawStrip(c, p, d, M, 596, CARD_W - 2 * M);

  // The foot: the marks with their counts, and what the dollars cover.
  c.fillStyle = alpha(p.ink, 0.3);
  c.fillRect(M, 616, CARD_W - 2 * M, 0.75);
  let x = M;
  const mark = (glyph: ReturnType<typeof harnessGlyph>, colour: string, n: number) => {
    drawGlyph(c, glyph, x, 628, 14, colour);
    c.font = mono(12);
    c.fillStyle = p.inkSoft;
    c.textAlign = 'left';
    c.textBaseline = 'middle';
    const t = n.toLocaleString('en-US');
    c.fillText(t, x + 19, 635.5);
    x += 19 + c.measureText(t).width + 18;
  };
  for (const h of d.harnesses.slice(0, 5)) mark(harnessGlyph(h.key), p.ink, h.count);
  x += 14;
  for (const l of d.labs.slice(0, 5)) mark(vendorGlyph(l.key), oreColour(p, labOre(l.key)), l.count);
  tracked(c, d.pricedShare >= 0.9995 ? 'every token priced' : `priced ${(d.pricedShare * 100).toFixed(1)}% of tokens · the rest unpriced`, CARD_W - M, 640, p.inkMute, 10.5, 0, 'right');

  c.restore();
}

const labOre = (lab: string) => (lab === 'anthropic' ? 'ore.clay' : lab === 'openai' ? 'ore.jade' : lab === 'google' ? 'ore.lapis' : 'ore.slate');

function figures(c: C2, p: Palette, d: CardData, x: number, y: number) {
  const rows: [string, string][] = [
    ['conversations', d.conversations.toLocaleString('en-US')],
    ['tokens', compact(d.tokens)],
    ['days worked', String(d.days)],
    ['from cache', `${(d.hitShare * 100).toFixed(1)}%`],
    ['rises', d.dial.facts.rises || '–'],
    ['sets', d.dial.facts.sets || '–'],
    ['busiest', d.dial.facts.busiest || '–'],
    ['failed calls', d.calls > 0 ? `${d.failed.toLocaleString('en-US')}†` : '–'],
  ];
  const colW = 196, gapX = 28;
  rows.forEach(([label, value], i) => {
    const col = i % 2, row = Math.floor(i / 2);
    const lx = x + col * (colW + gapX), ly = y + row * 30;
    stampText(c, label, lx, ly, p.inkMute);
    c.save();
    c.font = mono(14);
    c.fillStyle = p.ink;
    c.textAlign = 'right';
    c.textBaseline = 'alphabetic';
    c.fillText(value, lx + colW, ly);
    c.restore();
    c.fillStyle = alpha(p.ink, 0.12);
    c.fillRect(lx, ly + 9, colW, 0.75);
  });
}

function drawMiniFlow(c: C2, p: Palette, d: CardData, names: boolean, x: number, y: number, w: number, h: number) {
  const flow = d.flow;
  if (flow.nodes.length === 0) return;
  c.save();
  c.translate(x, y);
  for (const s of flow.stages) stampText(c, s.title, s.x, -8, p.inkMute);
  c.globalCompositeOperation = p.dark ? 'screen' : 'multiply';
  for (const rb of flow.ribbons) {
    const top = ribbonPath(rb, 'top'), bottom = ribbonPath(rb, 'bottom');
    c.beginPath();
    c.moveTo(top[0], top[1]);
    c.bezierCurveTo(top[2], top[3], top[4], top[5], top[6], top[7]);
    c.lineTo(bottom[6], bottom[7]);
    c.bezierCurveTo(bottom[4], bottom[5], bottom[2], bottom[3], bottom[0], bottom[1]);
    c.closePath();
    c.fillStyle = alpha(oreColour(p, rb.ore), 0.42);
    c.fill();
  }
  c.globalCompositeOperation = 'source-over';
  let floor = 0;
  const below = new Map<string, number>();
  for (const n of flow.nodes) {
    if (n.h <= 0.05) continue;
    if (n.stage === 'bill') {
      const hatch: Hatch = n.value === 'unpriced' ? 'dashed' : n.value === 'priced' ? 'mute' : KIND_HATCH[n.value as KindKey] ?? 'mute';
      fillKind(c, p, hatch, n.x, n.y, flow.nodeWidth, n.h);
    } else if (n.pooled) {
      fillKind(c, p, 'horizontal', n.x, n.y, flow.nodeWidth, n.h);
    } else {
      c.fillStyle = n.stage === 'harness' ? p.ink : n.stage === 'workspace' ? p.inkSoft : oreColour(p, n.ore);
      c.fillRect(n.x, n.y, flow.nodeWidth, n.h);
    }
    if (n.stage === 'workspace') floor++;
    if (n.h < 11) continue;
    const lx = n.x + flow.nodeWidth + 4, ly = n.y + n.h / 2;
    if (ly - 6 < (below.get(n.stage) ?? -Infinity) + 1) continue;
    below.set(n.stage, ly + 6);
    const glyph = n.stage === 'harness' ? harnessGlyph(n.value) : n.stage === 'lab' ? vendorGlyph(n.value) : null;
    if (glyph && !n.pooled) drawGlyph(c, glyph, lx, ly - 6, 12, n.stage === 'harness' ? p.ink : oreColour(p, n.ore));
    // The poster keeps the flow's marks and no names: its columns are too narrow to set them clean.
    if (!CARD_FLOW_NAMES) continue;
    let label = '';
    if (n.stage === 'model' && !n.pooled) label = n.label;
    if (n.stage === 'workspace') label = n.pooled ? n.label : names ? (d.wsNames[n.key] ?? '') : `floor ${floor}`;
    if (n.stage === 'bill') label = n.label.toLowerCase();
    if (label === '') continue;
    c.font = mono(9.5);
    c.textAlign = 'left';
    c.textBaseline = 'middle';
    const tw = c.measureText(label).width;
    c.fillStyle = alpha(p.page, 0.85);
    c.fillRect(lx - 2, ly - 6, tw + 4, 12);
    c.fillStyle = p.inkSoft;
    c.fillText(label, lx, ly + 0.5);
  }
  void w; void h;
  c.restore();
}

function drawStrip(c: C2, p: Palette, d: CardData, x: number, y: number, w: number) {
  const n = d.strip.length;
  if (n === 0) return;
  const pitch = Math.min(22, w / n);
  const rMax = Math.min(8, pitch * 0.46);
  const left = x + (w - pitch * n) / 2;
  d.strip.forEach((s, i) => {
    const cx = left + pitch * (i + 0.5);
    if (s.w <= 0) {
      c.fillStyle = p.line;
      c.fillRect(cx - 0.75, y - 0.75, 1.5, 1.5);
      return;
    }
    c.beginPath();
    c.arc(cx, y, Math.max(1.2, rMax * Math.sqrt(s.w)), 0, Math.PI * 2);
    c.fillStyle = s.ore ? oreColour(p, s.ore) : p.inkSoft;
    c.fill();
  });
}
