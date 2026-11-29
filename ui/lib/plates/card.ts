// Section VII, the specimen card: the pan's assay struck as a certificate, 1200 x 675 on one
// canvas. It stands on its own ground (concrete with its tie holes by Day, the bath by Night), so
// a saved PNG looks minted wherever it is pasted: a slab with a 2 px ink border lifted 6 px, its
// offset drawn into the picture (by Day the sun's solid shadow; by Night, where nothing casts, a
// hollow blueprint outline of the displaced slab). Its hallmark is a row of punched cartouches,
// as on assayed metal: the maker's mark (P1), the fineness (the cache share, in millesimal), the
// office (the sift's meshes, one fin a mesh) and the date it was struck. Every figure is the
// card's own; one that is not known leaves its punch blank.
//
// The preview on the assay page and the card at its own address (/assay/card?m=…) are this one
// drawing, scaled, so a screenshot of the card is the artefact. It carries figures, marks and
// shapes only: never a conversation's text, and workspace names only when they are switched on.
import type { Frame } from '../../app.contract.d.ts';
import type { Flow } from '../alluvial';
import { ribbonPath } from '../alluvial';
import type { Dial } from '../dial';
import { KIND_HATCH, type Hatch, type KindKey, type Rule } from '../economy';
import { compact, dollars } from '../format';
import { drawGlyph, harnessGlyph, parsePath, vendorGlyph } from './glyphs';
import { display, fillKind, mono, sans, sectionLines, STAMP_PX, stampText, type C2 } from './ink';
import { alpha, oreColour, type Palette } from './palette';
import { drawDial } from './time';

export const CARD_W = 1200;
export const CARD_H = 675;
/** Names on the card's small flow (models, floors, bill): off, so the certificate prints clean. */
const CARD_FLOW_NAMES = false;

export interface CardCount { key: string; name: string; count: number }

export interface CardData {
  number: string;
  /** "the pan", or the floor's name when one workspace stands (shown only with names on). */
  scope: string;
  floorName: string;
  conversations: number;
  span: string;
  /** When it was struck, the viewer's local date of the assay: ISO for the date punch (`2026-11-29`). */
  struck: string;
  /** The same date as read, for the head (`29 Nov 2026`). */
  issued: string;
  days: number;
  tokens: number;
  hitShare: number;
  /** The fineness: the cache share in millesimal (97.0% cached is 970); null when no input was read. */
  fineness: number | null;
  /** The sift's meshes, in the order they stand: true for one turned over. */
  meshes: boolean[];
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

// ---- The geometry --------------------------------------------------------------------------

/** The ground's margin round the slab, and the slab's height above it (its offset). */
export const GROUND = 22, LIFT = 6;
/** The slab: struck from the ground's margin, leaving room for its offset. */
export const SLAB = { x: GROUND, y: GROUND, w: CARD_W - 2 * GROUND - LIFT, h: CARD_H - 2 * GROUND - LIFT } as const;
const PAD = 32;
const L = SLAB.x + PAD, R = SLAB.x + SLAB.w - PAD, T = SLAB.y + PAD;
const LEFT_W = 600;
const RIGHT_X = 712;
/** The tie holes' pitch, the page's own. */
const PITCH = 14;

// ---- The ground ----------------------------------------------------------------------------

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

/**
 * The ground the certificate is struck on: the page's colour, a tie hole every 14 px and a small
 * cross at every fifth crossing (the assay page's own ground), and by Day the concrete's fine
 * aggregate. Texture never carries data.
 */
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

/**
 * The slab, lifted LIFT px: by Day the sun's solid shadow down-right; by Night a hollow outline of
 * the displaced slab, 1.5 px in the structural blue, the bath showing inside it. Then the slab
 * itself, raised, in a 2 px ink border.
 */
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

// ---- The maker's mark ----------------------------------------------------------------------

/** P1, the riffled pan, from the 64 px master (assets/brand/siftd-mark.svg): three riffles and a fleck. */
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

// ---- The hallmark --------------------------------------------------------------------------

/** A hallmark's punches, left to right, each with what it says (or '' where it says nothing). */
export interface Punch { kind: 'maker' | 'fineness' | 'office' | 'date'; text: string; w: number }

/** The cartouches' height and their clipped corners. */
export const PUNCH_H = 34;
const CLIP = 6;
const PUNCH_PX = 2 * STAMP_PX;
/** A large stamp's advance: Departure Mono is one advance, 7/11 em. */
const stampAdvance = (px: number) => (px * 7) / 11;

/**
 * The hallmark's punches from the card's own figures: unknown ones are blank, never invented. The
 * office is one fin a mesh standing; with none standing the whole pan was assayed, stamped `ALL`;
 * past eight meshes, their count.
 */
export function hallmarkOf(d: CardData): Punch[] {
  const pad = 12, adv = stampAdvance(PUNCH_PX);
  const fine = d.fineness === null ? '' : String(Math.max(0, Math.min(1000, d.fineness))).padStart(3, '0');
  const fins = d.meshes.length;
  const office = fins === 0 ? 'ALL' : fins > 8 ? String(fins) : '';
  return [
    { kind: 'maker', text: '', w: PUNCH_H + 4 },
    { kind: 'fineness', text: fine, w: Math.round(2 * pad + 3 * adv) },
    { kind: 'office', text: office, w: office !== '' ? Math.round(2 * pad + office.length * adv) : Math.max(PUNCH_H, 2 * pad + fins * 7 - 3) },
    { kind: 'date', text: d.struck, w: Math.round(2 * pad + Math.max(10, d.struck.length) * adv) },
  ];
}

/** Where each punch is struck, in rows no wider than the room, and the whole hallmark's size. */
export interface HallmarkLayout { at: { punch: Punch; x: number; y: number }[]; w: number; h: number }

/**
 * The hallmark laid out: its punches in a row `gap` apart, breaking to a new row only where the next
 * punch would run past `room` (the assay page's narrow certificate; the card has room for one row).
 */
export function hallmarkLayout(d: CardData, room = Infinity, gap = 8): HallmarkLayout {
  const at: HallmarkLayout['at'] = [];
  let x = 0, y = 0, w = 0;
  for (const punch of hallmarkOf(d)) {
    if (x > 0 && x + punch.w > room) { x = 0; y += PUNCH_H + gap; }
    at.push({ punch, x, y });
    w = Math.max(w, x + punch.w);
    x += punch.w + gap;
  }
  return { at, w, h: y + PUNCH_H };
}

/** A clipped-corner rectangle's path. */
function cartouchePath(c: C2, x: number, y: number, w: number, h: number) {
  c.beginPath();
  c.moveTo(x + CLIP, y); c.lineTo(x + w - CLIP, y); c.lineTo(x + w, y + CLIP); c.lineTo(x + w, y + h - CLIP);
  c.lineTo(x + w - CLIP, y + h); c.lineTo(x + CLIP, y + h); c.lineTo(x, y + h - CLIP); c.lineTo(x, y + CLIP);
  c.closePath();
}

/**
 * One punch, struck into the slab: a recess in a pyrite rim. By Day the sun, upper left, puts the
 * recess's upper and left walls in shadow; by Night nothing casts and the rim is lit pyrite.
 */
function cartouche(c: C2, p: Palette, x: number, y: number, w: number, h: number) {
  cartouchePath(c, x, y, w, h);
  c.fillStyle = p.dark ? p.sunk : p.keptWash;
  c.fill();
  if (!p.dark) {
    c.save();
    cartouchePath(c, x, y, w, h);
    c.clip();
    c.strokeStyle = alpha(p.shadow, 0.32);
    c.lineWidth = 2;
    c.beginPath();
    c.moveTo(x + 1.5, y + h - CLIP); c.lineTo(x + 1.5, y + CLIP); c.lineTo(x + CLIP, y + 1.5); c.lineTo(x + w - CLIP, y + 1.5);
    c.stroke();
    c.restore();
  }
  cartouchePath(c, x + 0.75, y + 0.75, w - 1.5, h - 1.5);
  c.strokeStyle = p.kept;
  c.lineWidth = 1.5;
  c.stroke();
}

/**
 * The hallmark at (x, y): its punches in a row `gap` apart, or in rows no wider than `room` (the
 * assay page's certificate on a narrow window). Returns its width.
 */
export function hallmark(c: C2, p: Palette, d: CardData, x: number, y: number, gap = 8, room = Infinity): number {
  const ink = p.dark ? p.kept : p.keptInk;
  const laid = hallmarkLayout(d, room, gap);
  for (const { punch, x: px, y: py } of laid.at) {
    const at = x + px, top = y + py;
    cartouche(c, p, at, top, punch.w, PUNCH_H);
    const cx = at + punch.w / 2, base = top + PUNCH_H / 2 + Math.round(PUNCH_PX * 0.36);
    if (punch.kind === 'maker') {
      panMark(c, cx - 13, top + PUNCH_H / 2 - 13, 26, ink, p.kept);
    } else if (punch.kind === 'office' && punch.text === '') {
      // One fin a mesh standing, as the stage's screens stand; a turned one is hollow.
      const n = d.meshes.length, fy = top + 9, fh = PUNCH_H - 18;
      d.meshes.forEach((turned, i) => {
        const fx = Math.round(cx - (n * 7 - 3) / 2 + i * 7);
        if (turned) { c.strokeStyle = ink; c.lineWidth = 1; c.strokeRect(fx + 0.5, fy + 0.5, 3, fh - 1); }
        else { c.fillStyle = ink; c.fillRect(fx, fy, 4, fh); }
      });
    } else if (punch.text !== '') {
      stampText(c, punch.text, cx, base, ink, PUNCH_PX, 'center');
    }
  }
  return laid.w;
}

// ---- The card ------------------------------------------------------------------------------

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

export interface CardOptions { names: boolean; frame: Frame }

/** A share as the card says it, always to a tenth: 0.97 is "97.0%" (the page's hero says it the same way). */
export const pct1 = (s: number) => `${(s * 100).toFixed(1)}%`;

/** What the dollars cover, the line under the card's marks (and the page's hero's foot). */
export const pricedLine = (d: CardData): string => (d.pricedShare >= 0.9995 ? 'every token priced' : `priced ${pct1(d.pricedShare)} of tokens · the rest unpriced`);

/**
 * The foot's marks with their counts: `via` and the services, then `by` and the labs, Martian Mono (captions
 * at 11 in the quiet ink, counts at 12), a 14 px mark 5 px before its count, 16 px between items and 10 more
 * between the kinds.
 */
export const LEGEND = { caption: 11, captionGap: 7, count: 12, mark: 14, markGap: 5, itemGap: 16, kindsGap: 10 } as const;

/**
 * How many of each kind the foot shows in `room` px, and how wide that is: as many as the row holds whole,
 * each kind keeping at least its heaviest two (a lab is never dropped for a fourth harness). `measure` is the
 * width of a run of Martian Mono at a size: the card's canvas measures it, the page counts it in whole pixels.
 */
export function legendOf(d: CardData, room: number, measure: (text: string, px: number) => number): { hs: number; ls: number; w: number } {
  const captionW = (t: string) => measure(t, LEGEND.caption) + LEGEND.captionGap;
  const captions = captionW('via') + captionW('by');
  const item = (n: number) => LEGEND.mark + LEGEND.markGap + measure(n.toLocaleString('en-US'), LEGEND.count) + LEGEND.itemGap;
  let hs = Math.min(4, d.harnesses.length), ls = Math.min(4, d.labs.length);
  const width = () => captions + d.harnesses.slice(0, hs).reduce((a, h) => a + item(h.count), 0) + LEGEND.kindsGap + d.labs.slice(0, ls).reduce((a, l) => a + item(l.count), 0) - LEGEND.itemGap;
  while (width() > room && (hs > 2 || ls > 2)) { if (hs >= ls && hs > 2) hs--; else ls--; }
  return { hs, ls, w: width() };
}

export function drawCard(c: C2, p: Palette, d: CardData, o: CardOptions): void {
  const f = o.frame;
  c.clearRect(0, 0, f.width, f.height);
  c.save();
  c.scale(f.width / CARD_W, f.height / CARD_H);

  ground(c, p, seedOf(d.number));
  slab(c, p);

  // The head: the maker's mark, what it is, and at the right which one and when it was struck.
  panMark(c, L, T - 2, 26, p.ink, p.kept);
  stampText(c, 'siftd · assay certificate', L + 38, T + 18, p.ink, 2 * STAMP_PX, 'left');
  tracked(c, `NO. ${d.number}  ·  ${d.issued.toUpperCase()}`, R, T + 17, p.inkSoft, 14, 0.5, 'right');
  c.fillStyle = p.ink;
  c.fillRect(L, T + 32, R - L, 1.5);
  c.fillRect(L, T + 36, R - L, 0.5);

  const scope = o.names && d.floorName !== '' ? d.floorName : d.scope;
  tracked(c, `${scope}  ·  ${d.conversations.toLocaleString('en-US')} conversation${d.conversations === 1 ? '' : 's'}  ·  ${d.span}`, L, T + 64, p.inkSoft, 13, 0.3);

  // The dividend: the one number the card is for.
  const negative = d.kept !== null && d.kept < -0.005;
  c.save();
  c.textBaseline = 'alphabetic';
  c.textAlign = 'left';
  c.font = sans(38, true);
  c.fillStyle = p.ink;
  c.fillText(d.kept === null ? 'No known price' : negative ? 'Caching cost' : 'Caching kept', L - 2, T + 116);
  // The hero numeral: Syne 700, tabular, tracked in by 0.03 em, as large as the left column holds.
  const numeral = d.kept === null ? '–' : dollars(Math.abs(d.kept));
  (c as { fontVariantNumeric?: string }).fontVariantNumeric = 'tabular-nums';
  let size = 132;
  for (; size > 60; size -= 4) {
    c.font = display(size);
    (c as { letterSpacing?: string }).letterSpacing = `${-0.03 * size}px`;
    if (c.measureText(numeral).width <= LEFT_W) break;
  }
  c.fillStyle = d.kept === null ? p.inkMute : negative ? p.inkSoft : p.kept;
  c.fillText(numeral, L - 6, T + 230);
  c.restore();

  // One line of figures under it, its cache share the card's one living figure, in moss.
  const before = d.full === null || d.paid === null
    ? 'nothing in the pan has a known price'
    : negative ? `more than it saved  ·  paid ${dollars(d.paid)}` : `of ${dollars(d.full)} at full price  ·  paid ${dollars(d.paid)}`;
  const cache = d.fineness === null ? '' : `${pct1(d.hitShare)} cached`;
  c.save();
  c.font = mono(15);
  c.textBaseline = 'alphabetic';
  c.textAlign = 'left';
  c.fillStyle = p.inkSoft;
  c.fillText(before, L, T + 268);
  if (cache !== '') {
    const w = c.measureText(`${before}  ·  `).width;
    c.fillText('  ·  ', L + c.measureText(before).width, T + 268);
    c.fillStyle = p.moss;
    c.fillText(cache, L + w, T + 268);
  }
  c.restore();

  // The rule under it: paid by kind, then what caching kept, to the tick at full price.
  const RY = T + 284, RH = 14;
  const r = d.rule;
  if (r.present) {
    const k = LEFT_W / Math.max(1, r.tick, r.paidWidth + r.over.w);
    c.save();
    c.translate(L, 0);
    for (const s of r.paid) fillKind(c, p, s.hatch, s.x * k, RY, s.w * k, RH);
    if (r.paidWidth > 0) sectionLines(c, p, [], 0, r.paidWidth * k, RY, RH);
    if (r.kept.w > 0) {
      fillKind(c, p, 'kept', r.kept.x * k, RY, r.kept.w * k, RH);
      c.strokeStyle = alpha(p.kept, 0.8);
      c.lineWidth = 1;
      c.strokeRect(r.kept.x * k + 0.5, RY + 0.5, r.kept.w * k - 1, RH - 1);
    }
    c.strokeStyle = p.ink;
    c.setLineDash([2, 2]);
    c.beginPath();
    c.moveTo(Math.round(r.tick * k) - 0.5, RY - 6);
    c.lineTo(Math.round(r.tick * k) - 0.5, RY + RH + 6);
    c.stroke();
    c.setLineDash([]);
    c.restore();
  }

  // A small course of the weight: harness, lab, model, workspace, bill.
  drawMiniFlow(c, p, d, o.names, L, T + 346);

  // The hours, on the right: the surveyor's dial and the figures in stamped cells under it.
  const DIAL = 270;
  c.save();
  c.translate(R - DIAL, T + 46);
  drawDial(c, p, { dial: d.dial, oreOf: (lab) => labOre(lab), px: -1, py: -1, focus: '' }, { ...f, width: DIAL, height: DIAL } as Frame, false);
  c.restore();
  figures(c, p, d, RIGHT_X, T + 330, R - RIGHT_X);

  // The calendar band: each day of the span (or week), area as weight, colour the lab.
  drawStrip(c, p, d, L, T + 482, R - L);

  // The foot: the hallmark, the marks with their counts, and what the dollars cover.
  c.fillStyle = alpha(p.ink, 0.35);
  c.fillRect(L, T + 500, R - L, 1);
  const struck = L + hallmark(c, p, d, L, T + 514);
  // The marks with their counts, harnesses then labs, each legend after its caption as the pan's strip
  // says it (`via` a service, `by` a lab, telemetry in the quiet ink), ending on the slab's right margin
  // over the colophon, as many of each as the row holds whole and 40 px clear of the hallmark (a lab is
  // never dropped for a fourth harness: each kind keeps at least its heaviest two). The assay page's hero
  // sets the same legends in its foot (lib/assay.ts, assay.contract).
  const measure = (t: string, px: number) => { c.font = mono(px); return c.measureText(t).width; };
  const { hs, ls, w } = legendOf(d, R - struck - 40, measure);
  let x = R - w;
  const caption = (t: string) => {
    c.font = mono(LEGEND.caption);
    c.fillStyle = p.inkMute;
    c.textAlign = 'left';
    c.textBaseline = 'middle';
    c.fillText(t, x, T + 531.5);
    x += measure(t, LEGEND.caption) + LEGEND.captionGap;
  };
  const mark = (glyph: ReturnType<typeof harnessGlyph>, colour: string, n: number) => {
    drawGlyph(c, glyph, x, T + 524, LEGEND.mark, colour);
    const t = n.toLocaleString('en-US');
    const tw = measure(t, LEGEND.count);
    c.fillStyle = p.inkSoft;
    c.textAlign = 'left';
    c.textBaseline = 'middle';
    c.fillText(t, x + LEGEND.mark + LEGEND.markGap, T + 531.5);
    x += LEGEND.mark + LEGEND.markGap + tw + LEGEND.itemGap;
  };
  caption('via');
  for (const h of d.harnesses.slice(0, hs)) mark(harnessGlyph(h.key), p.ink, h.count);
  x += LEGEND.kindsGap;
  caption('by');
  for (const l of d.labs.slice(0, ls)) mark(vendorGlyph(l.key), oreColour(p, labOre(l.key)), l.count);
  tracked(c, pricedLine(d), R, T + 562, p.inkSoft, 11, 0, 'right');

  c.restore();
}

const labOre = (lab: string) => (lab === 'anthropic' ? 'ore.clay' : lab === 'openai' ? 'ore.jade' : lab === 'google' ? 'ore.lapis' : 'ore.slate');

/** The figures as stamped cells, two to a row: a stamp for the label, telemetry for the figure. */
function figures(c: C2, p: Palette, d: CardData, x: number, y: number, w: number) {
  const rows: [string, string][] = [
    ['conversations', d.conversations.toLocaleString('en-US')],
    ['tokens', compact(d.tokens)],
    ['days worked', String(d.days)],
    ['from cache', d.fineness === null ? '–' : pct1(d.hitShare)],
    ['rises', d.dial.facts.rises || '–'],
    ['sets', d.dial.facts.sets || '–'],
    ['busiest', d.dial.facts.busiest || '–'],
    ['failed calls', d.calls > 0 ? `${d.failed.toLocaleString('en-US')}†` : '–'],
  ];
  const colW = w / 2, rowH = 32;
  c.fillStyle = p.lineStrong;
  c.fillRect(x, y, w, 1.5);
  rows.forEach(([label, value], i) => {
    const col = i % 2, row = Math.floor(i / 2);
    const lx = x + col * colW, ly = y + row * rowH;
    stampText(c, label, lx + (col ? 12 : 0), ly + 13, p.inkSoft);
    c.save();
    c.font = mono(15, 500);
    c.fillStyle = p.ink;
    c.textAlign = 'right';
    c.textBaseline = 'alphabetic';
    c.fillText(value, lx + colW - (col ? 0 : 12), ly + 28);
    c.restore();
    c.fillStyle = p.line;
    c.fillRect(lx, ly + rowH, colW, 1);
    if (col === 1) c.fillRect(lx, ly + 4, 1, rowH - 8);
  });
}

function drawMiniFlow(c: C2, p: Palette, d: CardData, names: boolean, x: number, y: number) {
  const flow = d.flow;
  if (flow.nodes.length === 0) return;
  c.save();
  c.translate(x, y);
  for (const s of flow.stages) stampText(c, s.title, s.x, -9, p.inkSoft);
  // The ribbons as the plate draws them: translucent with an edge by Day, a dim fill and lit edges by Night.
  for (const rb of flow.ribbons) {
    const top = ribbonPath(rb, 'top'), bottom = ribbonPath(rb, 'bottom');
    const ore = oreColour(p, rb.ore);
    c.beginPath();
    c.moveTo(top[0], top[1]);
    c.bezierCurveTo(top[2], top[3], top[4], top[5], top[6], top[7]);
    c.lineTo(bottom[6], bottom[7]);
    c.bezierCurveTo(bottom[4], bottom[5], bottom[2], bottom[3], bottom[0], bottom[1]);
    c.closePath();
    c.fillStyle = alpha(ore, p.dark ? 0.16 : 0.3);
    c.fill();
    c.beginPath();
    c.moveTo(top[0], top[1]);
    c.bezierCurveTo(top[2], top[3], top[4], top[5], top[6], top[7]);
    c.moveTo(bottom[0], bottom[1]);
    c.bezierCurveTo(bottom[2], bottom[3], bottom[4], bottom[5], bottom[6], bottom[7]);
    c.strokeStyle = alpha(ore, p.dark ? 0.8 : 0.7);
    c.lineWidth = 0.75;
    c.stroke();
  }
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
      c.fillStyle = n.stage === 'workspace' ? p.inkSoft : p.ink;
      c.fillRect(n.x, n.y, flow.nodeWidth, n.h);
    }
    if (n.stage === 'workspace') floor++;
    if (n.h < 11) continue;
    const lx = n.x + flow.nodeWidth + 4, ly = n.y + n.h / 2;
    if (ly - 6 < (below.get(n.stage) ?? -Infinity) + 1) continue;
    below.set(n.stage, ly + 6);
    const glyph = n.stage === 'harness' ? harnessGlyph(n.value) : n.stage === 'lab' ? vendorGlyph(n.value) : null;
    if (glyph && !n.pooled) drawGlyph(c, glyph, lx, ly - 6, 12, n.stage === 'harness' ? p.ink : oreColour(p, n.ore));
    // The certificate keeps the flow's marks and no names: its columns are too narrow to set them clean.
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
    c.fillStyle = alpha(p.raised, 0.85);
    c.fillRect(lx - 2, ly - 6, tw + 4, 12);
    c.fillStyle = p.inkSoft;
    c.fillText(label, lx, ly + 0.5);
  }
  c.restore();
}

function drawStrip(c: C2, p: Palette, d: CardData, x: number, y: number, w: number) {
  const n = d.strip.length;
  if (n === 0) return;
  const pitch = Math.min(22, w / n);
  const rMax = Math.min(7, pitch * 0.46);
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
