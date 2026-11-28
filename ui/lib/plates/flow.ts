// Plate II, the course of the weight: harness -> lab -> model -> workspace -> bill,
// laid out by alluvial.ts and drawn here. Ribbons wear their lab's ore end to end;
// nodes and their labels sit over them. Pointing at a node or a ribbon traces its
// lineage through all five stages and dims the rest; the morph re-proportions the
// whole figure when the basis changes. On a narrow window the same figure runs
// top to bottom.
import type { Frame } from '../../app.contract.d.ts';
import { hitFlow, mixFlow, ribbonPath, trace, type Flow, type FlowNode, type Hit, type Trace } from '../alluvial';
import { KIND_HATCH, type Hatch, type KindKey } from '../economy';
import { LIGHT_MS, Morph, OUT } from './ease';
import { drawGlyph, harnessGlyph, vendorGlyph } from './glyphs';
import { fillKind, haloText, mono, plateText, type C2 } from './ink';
import { alpha, oreColour, type Palette } from './palette';

/** The strip above the figure that holds the stage names. */
export const FLOW_TOP = 26;
/** Room at the right (or, turned, at the foot) for the bill's names. */
export const FLOW_LABELS = 150;

export interface FlowGeo {
  flow: Flow;
  /** Turned: stages run down, weight across. */
  vertical: boolean;
}

export const flowMorph = new Morph<FlowGeo>((a, b, t) => ({ flow: mixFlow(a.flow, b.flow, t), vertical: b.vertical }));

/** A node's fill: bill nodes wear Plate I's hatches; the pools are hatched; harness is ink. */
function nodeFill(c: C2, p: Palette, n: FlowNode, x: number, y: number, w: number, h: number, a: number) {
  if (n.pooled) { fillKind(c, p, 'horizontal', x, y, w, h, a); c.save(); c.globalAlpha = a; c.strokeStyle = p.inkMute; c.lineWidth = 1; c.strokeRect(x + 0.5, y + 0.5, w - 1, Math.max(0, h - 1)); c.restore(); return; }
  if (n.stage === 'bill') {
    const hatch: Hatch = n.value === 'unpriced' ? 'dashed' : n.value === 'priced' ? 'mute' : (KIND_HATCH[n.value as KindKey] ?? 'mute');
    fillKind(c, p, hatch, x, y, w, h, a);
    return;
  }
  c.save();
  c.globalAlpha = a;
  c.fillStyle = n.stage === 'harness' ? p.ink : n.stage === 'workspace' ? p.inkSoft : oreColour(p, n.ore);
  c.fillRect(x, y, w, h);
  c.restore();
}

/** The mark a node wears beside its name: the harness's own, or its lab's. */
function glyphFor(n: FlowNode, labOf: (model: string) => string) {
  if (n.pooled) return null;
  if (n.stage === 'harness') return harnessGlyph(n.value);
  if (n.stage === 'lab') return vendorGlyph(n.value);
  if (n.stage === 'model') return vendorGlyph(labOf(n.value));
  return null;
}

interface Light { key: string; from: number; dimFrom: number; dimTo: number; trace: Trace | null; seq: number }
const light: Light = { key: '', from: 0, dimFrom: 1, dimTo: 1, trace: null, seq: -1 };
const DIM = 0.1;

/** The lighting at `now`: how much the untraced fades (1 = not at all), and whether it is still fading. */
function lighting(now: number, still: boolean): { dim: number; moving: boolean } {
  const raw = still ? 1 : (now - light.from) / LIGHT_MS;
  if (raw >= 1) return { dim: light.dimTo, moving: false };
  return { dim: light.dimFrom + (light.dimTo - light.dimFrom) * OUT(Math.max(0, raw)), moving: true };
}

/** Point the lighting at `key` ('' for none) from `now`. */
function aim(key: string, flow: Flow, seq: number, now: number, still: boolean) {
  if (key === light.key && seq === light.seq) return;
  const before = lighting(now, still).dim;
  const to = key === '' ? 1 : DIM;
  light.trace = key === '' ? (seq === light.seq ? light.trace : null) : trace(flow, key);
  // Already where it is going (a new answer with nothing lit): no fade to run.
  light.from = Math.abs(before - to) < 1e-6 ? now - LIGHT_MS : now;
  light.dimFrom = before;
  light.dimTo = to;
  light.key = key;
  light.seq = seq;
}

/** What is under the point on the figure as it is drawn (null while it moves). */
export function flowHitAt(g: FlowGeo, x: number, y: number): Hit {
  const [fx, fy] = g.vertical ? [y - FLOW_TOP, x] : [x, y - FLOW_TOP];
  return hitFlow(g.flow, fx, fy, 3);
}

export interface FlowDraw {
  geo: FlowGeo;
  moving: boolean;
  /** The node or ribbon to light: a focused twin, else what is under the pointer. */
  lit: string;
  still: boolean;
  labOf: (model: string) => string;
}

export function drawFlow(c: C2, p: Palette, d: FlowDraw, f: Frame, seq: number): boolean {
  const { flow, vertical } = d.geo;
  aim(d.moving ? '' : d.lit, flow, seq, f.time, d.still);
  const { dim, moving: fading } = lighting(f.time, d.still);
  const lit = light.trace;
  c.clearRect(0, 0, f.width, f.height);

  // The stage names, over their columns (turned, down the left).
  for (const s of flow.stages) {
    if (vertical) plateText(c, s.title, 0, FLOW_TOP + s.x - 4, p.inkMute, 10);
    else plateText(c, s.title, s.x, 12, p.inkMute, 10);
  }

  c.save();
  if (vertical) c.transform(0, 1, 1, 0, 0, FLOW_TOP);
  else c.translate(0, FLOW_TOP);

  // Ribbons: the lab's ore at 42%, multiplied on paper so overlaps darken like ink,
  // screened on obsidian so they brighten like an exposure.
  const base = 0.42;
  c.globalCompositeOperation = p.dark ? 'screen' : 'multiply';
  for (const r of flow.ribbons) {
    const on = lit !== null && lit.ribbons.has(r.key);
    const a = base * (on ? 1 : dim) * (r.pooled ? 0.7 : 1);
    if (a <= 0.004) continue;
    const top = ribbonPath(r, 'top'), bottom = ribbonPath(r, 'bottom');
    c.beginPath();
    c.moveTo(top[0], top[1]);
    c.bezierCurveTo(top[2], top[3], top[4], top[5], top[6], top[7]);
    c.lineTo(bottom[6], bottom[7]);
    c.bezierCurveTo(bottom[4], bottom[5], bottom[2], bottom[3], bottom[0], bottom[1]);
    c.closePath();
    const ore = oreColour(p, r.ore);
    c.fillStyle = alpha(ore, a);
    if (p.dark && on && dim < 0.99) {
      // Minerals under ultraviolet: a lit path glows in its own ore.
      c.shadowColor = alpha(ore, 0.9 * (1 - dim));
      c.shadowBlur = 8;
    } else {
      c.shadowBlur = 0;
    }
    c.fill();
  }
  c.shadowBlur = 0;
  c.globalCompositeOperation = 'source-over';

  // Nodes over the ribbons.
  for (const n of flow.nodes) {
    if (n.h <= 0.05) continue;
    const on = lit === null || lit.nodes.has(n.key);
    nodeFill(c, p, n, n.x, n.y, flow.nodeWidth, n.h, on ? 1 : Math.max(0.18, dim));
  }
  c.restore();

  // Names: on nodes of 12 px or more, with their mark, over a page-coloured plate.
  const font = mono(vertical ? 9.5 : 10.5);
  // A name never overprints the one above it in its stage.
  const floorOf = new Map<string, number>();
  for (const n of flow.nodes) {
    if (n.h < 12) continue;
    const centre = vertical ? n.y + n.h / 2 : FLOW_TOP + n.y + n.h / 2;
    if (!vertical) {
      if (centre - 7 < (floorOf.get(n.stage) ?? -Infinity) + 1) continue;
      floorOf.set(n.stage, centre + 7);
    }
    const on = lit === null || lit.nodes.has(n.key);
    const a = on ? 1 : Math.max(0.2, dim);
    const g = glyphFor(n, d.labOf);
    const share = n.share >= 0.995 ? '' : ` ${n.share < 0.01 ? '<1' : Math.round(n.share * 100)}%`;
    const text = `${n.label}${share}`;
    if (vertical) {
      const x = n.y + 2, y = FLOW_TOP + n.x + flow.nodeWidth + 9;
      if (n.h < 44) continue;
      c.save();
      c.font = font;
      const room = n.h - 4;
      let t = text;
      while (t.length > 3 && c.measureText(t).width > room) t = `${t.slice(0, -2)}…`;
      c.restore();
      haloText(c, p, t, x, y, p.ink, font, 'left', a);
      continue;
    }
    const x = n.x + flow.nodeWidth + 6, y = FLOW_TOP + n.y + n.h / 2;
    let left = x;
    if (g) {
      c.save();
      c.globalAlpha = a;
      c.fillStyle = alpha(p.page, 0.86);
      c.fillRect(x - 3, y - 7, 16, 14);
      c.restore();
      drawGlyph(c, g, x, y - 6, 12, n.stage === 'harness' ? alpha(p.ink, a) : alpha(oreColour(p, n.ore), a));
      left = x + 16;
    }
    haloText(c, p, text, left, y, n.pooled ? p.inkMute : p.ink, font, 'left', a);
  }
  return d.moving || fading;
}
