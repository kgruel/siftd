// The assay's canvas surfaces: its plates and the specimen card.
// `app.ts` hands every surface named here to `drawPlate`.
//
// Every plate reads its geometry from `plates` by the sequence number the view
// passes, so the DOM's numbers and the drawing come from one answer. When the
// next answer weighs the same sift on another basis, the plate morphs to it over
// 460 ms and asks for frames only meanwhile; any other change (a sift, reduced
// motion) is a cut.
import type { Ctx2D, Frame } from '../../app.contract.d.ts';
import type { Days } from '../days';
import { hitDays } from '../days';
import type { Dial } from '../dial';
import { vendorOf } from '../marks';
import { oreOf } from '../corpus';
import { drawCard, hallmark, type CardData } from './card';
import { drawFlow, flowHitAt, flowLighting, flowMorph, FLOW_TOP, type FlowGeo } from './flow';
import { drawOne, oneMorph, type OneGeo } from './one';
import { darkFromInk, palette, type Palette } from './palette';
import { Ring, morphs, type Kept } from './store';
import { daysMorph, dialGeometry, dialMorph, drawDays, drawDial } from './time';
import { hitDial } from '../dial';
import { drawSwarm, swarms } from './swarm';
import { CROP, cropMarks, onFigure, percentTicks, scale } from './frame';
import type { Morph } from './ease';

export interface Plates {
  one: OneGeo;
  flow: FlowGeo;
  days: Days;
  dial: Dial;
  /** The dial's figure, px square (its canvas adds the crop margin). */
  dialSize: number;
  card: CardData;
  /** The basis is cost: unpriced days are hollow. */
  cost: boolean;
}

/** Every answer of the `assay` source, by its sequence number. */
export const plates = new Ring<Plates>();

/** Surface name to its number of arguments. */
export const plateSurfaces: Record<string, number> = {
  plateOne: 3,
  plateFlow: 6,
  plateDays: 8,
  plateDial: 6,
  card: 4,
  hallmark: 1,
  swarm: 2,
};

/** The canvas's own `color` is ink: its luminance says paper or obsidian. */
function paletteOf(c: Ctx2D): Palette {
  c.fillStyle = 'currentColor';
  return palette(darkFromInk(String(c.fillStyle)), true);
}

/** What each plate canvas last followed, so a new answer can be told from a repeat. */
const followed = new Map<string, Kept<Plates>>();

/** Follow the answer `seq` on one surface: begin the morph, or cut to it. */
function follow<G>(surface: string, seq: number, still: boolean, now: number, morph: Morph<G>, pick: (p: Plates) => G): Kept<Plates> | undefined {
  const kept = plates.get(seq);
  if (!kept) return undefined;
  const was = followed.get(surface);
  if (was?.seq !== seq) {
    if (!still && morphs(was, kept)) morph.begin(pick(kept.data), now);
    else morph.snap(pick(kept.data));
    followed.set(surface, kept);
  }
  return kept;
}

/**
 * A plate's canvas as a specimen: cleared whole, its crop marks in the margin, then `draw` given the
 * figure's frame (CROP in from every edge) with the context translated there, and put back after.
 */
function specimen<T>(c: Ctx2D, p: Palette, f: Frame, draw: (inner: Frame) => T, margin?: (inner: Frame) => void): T {
  c.clearRect(0, 0, f.width, f.height);
  const inner = { ...f, width: Math.max(0, f.width - 2 * CROP), height: Math.max(0, f.height - 2 * CROP) } as Frame;
  cropMarks(c, p, inner.width, inner.height);
  margin?.(inner);
  c.save();
  c.translate(CROP, CROP);
  const out = draw(inner);
  c.restore();
  return out;
}

/**
 * What each plate last drew, as a signature of everything its picture depends on. A pointer move
 * changes a plate's arguments on every event; when nothing it shows has changed (the same node lit,
 * the same day ringed) and the draw was asked for by those arguments alone, the canvas keeps the
 * bitmap it has and the plate draws nothing. Any other cause (a mount, a size, a font, the scheme, a
 * frame of a fade or a morph) draws.
 */
const drawn = new Map<string, string>();
export function unchanged(surface: string, sig: string, f: Frame): boolean {
  if (f.causes.length > 0 && f.causes.every((c) => c === 'args') && drawn.get(surface) === sig) return true;
  drawn.set(surface, sig);
  return false;
}
const sizeOf = (f: Frame, p: Palette) => `${f.width}x${f.height}@${f.scale}${p.dark ? 'n' : 'd'}`;

/** Plate II's stations: a registration tick over each of the five stages' columns. */
function stationTicks(g: FlowGeo) {
  return g.flow.stages.map((s) => ({ at: (g.vertical ? FLOW_TOP : 0) + s.x + g.flow.nodeWidth / 2, len: 6 }));
}

/** Labels fade out over the morph's first half and in, with the new figures, over its second. */
const labelAlpha = (moving: boolean, t: number) => (moving ? Math.abs(1 - 2 * t) : 1);

/** Draws one plate; true asks for another frame. */
export function drawPlate(surface: string, args: any[], ctx: Ctx2D, frame: Frame): boolean {
  const c = ctx;
  switch (surface) {
    case 'plateOne': {
      const [seq, still, seen] = args as [number, boolean, boolean];
      const p = paletteOf(c);
      if (!follow(surface, seq, still || !seen, frame.time, oneMorph, (d) => d.one)) { c.clearRect(0, 0, frame.width, frame.height); return false; }
      if (!seen) return false;
      const at = oneMorph.at(frame.time)!;
      // Its scale is the bar above's: a tick every tenth of what it weighs, the ends as long as a crop mark.
      specimen(c, p, frame, (f) => drawOne(c, p, at.geo, f, labelAlpha(at.moving, at.t)), () => scale(c, p, percentTicks(at.geo.pricedW), 'top'));
      return at.moving;
    }
    case 'plateFlow': {
      const [seq, still, seen, px, py, focus] = args as [number, boolean, boolean, number, number, string];
      const p = paletteOf(c);
      if (!follow(surface, seq, still || !seen, frame.time, flowMorph, (d) => d.flow)) { c.clearRect(0, 0, frame.width, frame.height); return false; }
      if (!seen) return false;
      const at = flowMorph.at(frame.time)!;
      const [fx, fy] = [onFigure(px), onFigure(py)];
      const hit = !at.moving && fx >= 0 ? flowHitAt(at.geo, fx, fy) : null;
      const d = { geo: at.geo, moving: at.moving, lit: focus !== '' ? focus : hit?.key ?? '', still, labOf: vendorOf };
      const l = flowLighting(d, frame.time, seq);
      if (unchanged(surface, `${seq}|${l.key}|${l.dim.toFixed(4)}|${at.moving ? frame.time : ''}|${sizeOf(frame, p)}`, frame)) return l.fading;
      // Its registration marks stand at the five stations, harness to bill.
      return specimen(c, p, frame, (f) => drawFlow(c, p, d, f, seq), (f) => scale(c, p, stationTicks(at.geo), at.geo.vertical ? 'left' : 'top', f.height));
    }
    case 'plateDays': {
      const [seq, still, seen, px, py, x0, y0, down] = args as [number, boolean, boolean, number, number, number, number, boolean];
      const p = paletteOf(c);
      const kept = follow(surface, seq, still || !seen, frame.time, daysMorph, (d) => d.days);
      if (!kept) { c.clearRect(0, 0, frame.width, frame.height); return false; }
      if (!seen) return false;
      const at = daysMorph.at(frame.time)!;
      const [fx, fy, fx0, fy0] = [onFigure(px), onFigure(py), onFigure(x0), onFigure(y0)];
      const hot = fx >= 0 ? hitDays(at.geo, fx, fy) ?? '' : '';
      const from = down && fx0 >= 0 ? hitDays(at.geo, fx0, fy0) ?? '' : '';
      if (unchanged(surface, `${seq}|${hot}|${from}|${at.moving ? frame.time : ''}|${sizeOf(frame, p)}`, frame)) return at.moving;
      specimen(c, p, frame, (f) => drawDays(c, p, { days: at.geo, cost: kept.data.cost, hot, from, to: from === '' ? '' : hot === '' ? from : hot }, f));
      return at.moving;
    }
    case 'plateDial': {
      const [seq, still, seen, px, py, focus] = args as [number, boolean, boolean, number, number, string];
      const p = paletteOf(c);
      const kept = follow(surface, seq, still || !seen, frame.time, dialMorph, (d) => d.dial);
      if (!kept) { c.clearRect(0, 0, frame.width, frame.height); return false; }
      if (!seen) return false;
      const at = dialMorph.at(frame.time)!;
      const g = dialGeometry(kept.data.dialSize);
      const hit = px >= 0 ? hitDial(onFigure(px), onFigure(py), g) : null;
      const hot = focus !== '' ? focus : hit === null ? '' : hit.kind === 'rim' ? `h${hit.hour}` : `d${hit.day}`;
      if (unchanged(surface, `${seq}|${hot}|${at.moving ? frame.time : ''}|${sizeOf(frame, p)}`, frame)) return at.moving;
      specimen(c, p, frame, (f) => drawDial(c, p, { dial: at.geo, oreOf, px: onFigure(px), py: onFigure(py), focus }, f));
      return at.moving;
    }
    case 'card': {
      const [seq, theme, names, seen] = args as [number, string, boolean, boolean];
      if (!seen) return false;
      const kept = plates.get(seq);
      const page = paletteOf(c);
      // `day` or `night`, or the page's own scheme ('' follows it); `paper` and `obsidian` are the old names.
      const dark = theme === 'night' || theme === 'obsidian' ? true : theme === 'day' || theme === 'paper' ? false : page.dark;
      if (!kept) { c.clearRect(0, 0, frame.width, frame.height); return false; }
      drawCard(c, palette(dark, true), kept.data.card, { names, frame });
      return false;
    }
    case 'hallmark': {
      // The page's certificate is struck as the card is: its hallmark in the foot, in rows as wide as
      // the canvas (the view sizes it by `hallmarkLayout`). Drawn once an answer; nothing at rest.
      const [seq] = args as [number];
      const kept = plates.get(seq);
      c.clearRect(0, 0, frame.width, frame.height);
      if (kept) hallmark(c, paletteOf(c), kept.data.card, 0, 0, 8, frame.width);
      return false;
    }
    case 'swarm': {
      const [key] = args as [number, boolean];
      const s = swarms.get(key);
      const p = paletteOf(c);
      c.clearRect(0, 0, frame.width, frame.height);
      if (s) drawSwarm(c, p, s, frame);
      return false;
    }
  }
  return false;
}
