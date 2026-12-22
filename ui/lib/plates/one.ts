import type { Frame } from '../../app.contract.d.ts';
import { KIND_HATCH, ledger, type Economy, type Hatch, type KindKey, type Rule } from '../economy';
import { stampWidth } from '../type';
import { Morph } from './ease';
import { fillKind, haloText, mono, raggedEdge, sectionLines, stampText, type C2 } from './ink';
import { alpha, type Palette } from './palette';

export type Basis = 'count' | 'tokens' | 'cost';

export interface Seg { key: KindKey; hatch: Hatch; x: number; w: number; share: number }
export interface Span { x: number; w: number }

export interface OneGeo {
  width: number;
  /** The priced part of either bar (the unpriced stub follows a gap): the plate's scale spans it. */
  pricedW: number;
  /** 0 with tokens above, 1 with dollars above; the morph moves it, the labels cross-fade by it. */
  up: number;
  top: Seg[];
  bottom: Seg[];
  topStub: Span;
  bottomStub: Span;
  topReason: Span;
  bottomReason: Span;
  /** Basis-free: the cost, what caching saved, the tick at full price. */
  rule: Rule;
}

/** Above, the sum the page says in words: the cost and what caching saved, end to end. Below, the tokens against their cost. */
const RULE_Y = 3;
const RULE_H = 18;
const RULE_NAME_Y = 36;
const LABEL_Y = 70;
const TOP_Y = 78;
const TOP_H = 24;
const BOTTOM_Y = 150;
const BOTTOM_H = 16;
const BOTTOM_NAME_Y = 200;
export const ONE_H = 202;
/** The least a figure is set in. */
const FIGURE_PX = 11;

/** The plate's geometry for a bar `width` px long, stood on `basis`. */
export function oneGeo(e: Economy, width: number, basis: string): OneGeo {
  const L = ledger(e, width);
  const tokensUp = basis !== 'cost';
  const pricedOut = e.kinds.find((k) => k.key === 'output')?.pricedTokens ?? 0;
  const reasonShare = pricedOut > 0 ? Math.min(1, e.pricedReasoning / pricedOut) : 0;
  const tokenSegs: Seg[] = L.kinds.map((k, i) => ({
    key: k.key, hatch: KIND_HATCH[k.key], x: k.tokens.x, w: k.tokens.w,
    share: e.pricedTokens > 0 ? e.kinds[i]!.pricedTokens / e.pricedTokens : 0,
  }));
  const dollarSegs: Seg[] = L.kinds.map((k, i) => ({
    key: k.key, hatch: KIND_HATCH[k.key], x: k.dollars.x, w: k.dollars.w, share: e.kinds[i]!.dollarShare ?? 0,
  }));
  const outD = L.kinds.find((k) => k.key === 'output')!.dollars;
  const dollarReason = { x: outD.x + outD.w * (1 - reasonShare), w: outD.w * reasonShare };
  const tokenReason = { x: L.reasoning.x, w: L.reasoning.w };
  const stub = { x: L.stub.x, w: L.stub.w };
  const none = { x: L.pricedWidth + L.gap, w: 0 };
  return {
    width: L.width,
    pricedW: L.pricedWidth,
    up: tokensUp ? 0 : 1,
    top: tokensUp ? tokenSegs : dollarSegs,
    bottom: tokensUp ? dollarSegs : tokenSegs,
    topStub: tokensUp ? stub : none,
    bottomStub: tokensUp ? none : stub,
    topReason: tokensUp ? tokenReason : dollarReason,
    bottomReason: tokensUp ? dollarReason : tokenReason,
    rule: L.rule,
  };
}

const lerp = (a: number, b: number, t: number) => a + (b - a) * t;
const mixSpan = (a: Span, b: Span, t: number): Span => ({ x: lerp(a.x, b.x, t), w: lerp(a.w, b.w, t) });
function mixSegs(a: Seg[], b: Seg[], t: number): Seg[] {
  const by = new Map(a.map((s) => [s.key, s]));
  return b.map((s) => {
    const f = by.get(s.key);
    return f ? { ...s, x: lerp(f.x, s.x, t), w: lerp(f.w, s.w, t), share: t < 0.5 ? f.share : s.share } : s;
  });
}

/** The morph's in-between: every segment, stub and stipple by key; the figures switch at the half. */
export function mixOne(a: OneGeo, b: OneGeo, t: number): OneGeo {
  if (t <= 0) return a;
  if (t >= 1) return b;
  return {
    ...(t < 0.5 ? a : b),
    width: lerp(a.width, b.width, t),
    up: lerp(a.up, b.up, t),
    top: mixSegs(a.top, b.top, t),
    bottom: mixSegs(a.bottom, b.bottom, t),
    topStub: mixSpan(a.topStub, b.topStub, t),
    bottomStub: mixSpan(a.bottomStub, b.bottomStub, t),
    topReason: mixSpan(a.topReason, b.topReason, t),
    bottomReason: mixSpan(a.bottomReason, b.bottomReason, t),
  };
}

const LABELS: Record<KindKey, string> = {
  cacheRead: 'cache read', uncached: 'uncached', write5m: 'write 5m', write1h: 'write 1h', writeOther: 'write', output: 'output',
};

const pct = (s: number) => (s > 0 && s < 0.001 ? '<0.1%' : `${(s * 100).toFixed(s >= 0.1 ? 0 : 1)}%`);

function band(c: C2, x0: number, x1: number, b0: number, b1: number, y0: number, y1: number) {
  const m = (y0 + y1) / 2;
  c.beginPath();
  c.moveTo(x0, y0);
  c.bezierCurveTo(x0, m, b0, m, b0, y1);
  c.lineTo(b1, y1);
  c.bezierCurveTo(b1, m, x1, m, x1, y0);
  c.closePath();
}

function bar(c: C2, p: Palette, segs: Seg[], reason: Span, stub: Span, y: number, h: number, labels: number, below: boolean) {
  for (const s of segs) fillKind(c, p, s.hatch, s.x, y, s.w, h);
  fillKind(c, p, 'stipple', reason.x, y, reason.w, h);
  const shown = segs.filter((s) => s.w > 0.05);
  const joints: number[] = [];
  for (let i = 1; i < shown.length; i++) if (shown[i - 1]!.w >= 3 && shown[i]!.w >= 3) joints.push(shown[i]!.x);
  if (shown.length > 0) sectionLines(c, p, joints, shown[0]!.x, shown[shown.length - 1]!.x + shown[shown.length - 1]!.w, y, h);
  if (stub.w > 0.5) {
    fillKind(c, p, 'dashed', stub.x, y, stub.w, h);
    raggedEdge(c, p, stub.x + stub.w, y, h);
  }
  if (labels <= 0) return;
  c.save();
  c.font = mono(FIGURE_PX);
  for (const s of segs) {
    const room = s.w - (below ? 10 : 14);
    const text = `${LABELS[s.key]} ${pct(s.share)}`;
    if (c.measureText(text).width > room) continue;
    const a = labels;
    if (a <= 0.02) continue;
    const ink = s.key === 'uncached' || s.key === 'output' ? p.inkSoft : p.inkMute;
    if (below) {
      c.globalAlpha = a;
      c.textBaseline = 'alphabetic';
      c.textAlign = 'left';
      c.fillStyle = ink;
      c.fillText(text, s.x + 1, y + h + 13);
    } else {
      haloText(c, p, text, s.x + 7, y + h / 2, p.inkSoft, mono(FIGURE_PX), 'left', a);
    }
  }
  c.restore();
}

/** Plate I on its canvas. `g` is the geometry at this frame. */
export function drawOne(c: C2, p: Palette, g: OneGeo, f: Frame, labels: number): void {
  c.clearRect(0, 0, f.width, f.height);
  const yA = TOP_Y + TOP_H, yB = BOTTOM_Y;
  c.save();
  const by = new Map(g.bottom.map((s) => [s.key, s]));
  for (const s of g.top) {
    const o = by.get(s.key);
    if (!o || (s.w < 0.05 && o.w < 0.05)) continue;
    band(c, s.x, s.x + s.w, o.x, o.x + o.w, yA, yB);
    c.fillStyle = alpha(p.ink, p.dark ? 0.1 : 0.065);
    c.fill();
    c.strokeStyle = alpha(p.ink, p.dark ? 0.3 : 0.22);
    c.lineWidth = 0.6;
    c.stroke();
  }
  const ts = g.topStub, bs = g.bottomStub;
  if (ts.w > 0.05 || bs.w > 0.05) {
    band(c, ts.x, ts.x + ts.w, bs.x, bs.x + bs.w, yA, yB);
    c.fillStyle = alpha(p.inkFaint, p.dark ? 0.12 : 0.1);
    c.fill();
    c.setLineDash([2, 2.5]);
    c.strokeStyle = alpha(p.inkMute, 0.6);
    c.lineWidth = 0.7;
    c.stroke();
    c.setLineDash([]);
  }
  c.restore();

  bar(c, p, g.top, g.topReason, g.topStub, TOP_Y, TOP_H, labels, false);
  bar(c, p, g.bottom, g.bottomReason, g.bottomStub, BOTTOM_Y, BOTTOM_H, labels, true);

  const name = (up: boolean) => (up ? 'cost, of what has a price' : 'tokens, all of them');
  const fade = (text: string, x: number, y: number, a: number) => {
    if (a <= 0.01) return;
    c.save();
    c.globalAlpha = a;
    stampText(c, text, x, y, p.inkMute);
    c.restore();
  };
  const out = Math.max(0, 1 - 2 * g.up), into = Math.max(0, 2 * g.up - 1);
  fade(name(false), 0, LABEL_Y, out);
  fade(name(true), 0, LABEL_Y, into);
  fade(name(true), 0, BOTTOM_NAME_Y, out);
  fade(name(false), 0, BOTTOM_NAME_Y, into);

  const r = g.rule;
  if (!r.present) return;
  for (const s of r.paid) fillKind(c, p, s.hatch, s.x, RULE_Y, s.w, RULE_H);
  if (r.paidWidth > 0.5) sectionLines(c, p, [], 0, r.paidWidth, RULE_Y, RULE_H);
  if (r.kept.w > 0) fillKind(c, p, 'saved', r.kept.x, RULE_Y, r.kept.w, RULE_H);
  if (r.negative && r.over.w > 0) fillKind(c, p, 'cross', r.over.x, RULE_Y - 3, r.over.w, 3);
  stampText(c, 'cost', 0, RULE_NAME_Y, p.inkMute);
  if (r.kept.w > 0) stampText(c, 'saved by caching', Math.min(Math.max(r.kept.x, stampWidth('cost') + 14), g.width - stampWidth('saved by caching')), RULE_NAME_Y, p.inkMute);
}

/** One morph per Plate I canvas (there is one on the page). */
export const oneMorph = new Morph<OneGeo>(mixOne);
