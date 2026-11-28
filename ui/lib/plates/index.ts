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
import { drawCard, type CardData } from './card';
import { drawFlow, flowHitAt, flowMorph, type FlowGeo } from './flow';
import { drawOne, oneMorph, type OneGeo } from './one';
import { darkFromInk, palette, type Palette } from './palette';
import { Ring, morphs, type Kept } from './store';
import { daysMorph, dialMorph, drawDays, drawDial } from './time';
import { drawSwarm, swarms } from './swarm';
import type { Morph } from './ease';

export interface Plates {
  one: OneGeo;
  flow: FlowGeo;
  days: Days;
  dial: Dial;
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
      drawOne(c, p, at.geo, frame, labelAlpha(at.moving, at.t));
      return at.moving;
    }
    case 'plateFlow': {
      const [seq, still, seen, px, py, focus] = args as [number, boolean, boolean, number, number, string];
      const p = paletteOf(c);
      if (!follow(surface, seq, still || !seen, frame.time, flowMorph, (d) => d.flow)) { c.clearRect(0, 0, frame.width, frame.height); return false; }
      if (!seen) return false;
      const at = flowMorph.at(frame.time)!;
      const hit = !at.moving && px >= 0 ? flowHitAt(at.geo, px, py) : null;
      return drawFlow(c, p, { geo: at.geo, moving: at.moving, lit: focus !== '' ? focus : hit?.key ?? '', still, labOf: vendorOf }, frame, seq);
    }
    case 'plateDays': {
      const [seq, still, seen, px, py, x0, y0, down] = args as [number, boolean, boolean, number, number, number, number, boolean];
      const p = paletteOf(c);
      const kept = follow(surface, seq, still || !seen, frame.time, daysMorph, (d) => d.days);
      if (!kept) { c.clearRect(0, 0, frame.width, frame.height); return false; }
      if (!seen) return false;
      const at = daysMorph.at(frame.time)!;
      const hot = px >= 0 ? hitDays(at.geo, px, py) ?? '' : '';
      const from = down && x0 >= 0 ? hitDays(at.geo, x0, y0) ?? '' : '';
      drawDays(c, p, { days: at.geo, cost: kept.data.cost, hot, from, to: from === '' ? '' : hot === '' ? from : hot }, frame);
      return at.moving;
    }
    case 'plateDial': {
      const [seq, still, seen, px, py, focus] = args as [number, boolean, boolean, number, number, string];
      const p = paletteOf(c);
      if (!follow(surface, seq, still || !seen, frame.time, dialMorph, (d) => d.dial)) { c.clearRect(0, 0, frame.width, frame.height); return false; }
      if (!seen) return false;
      const at = dialMorph.at(frame.time)!;
      drawDial(c, p, { dial: at.geo, oreOf, px, py, focus }, frame);
      return at.moving;
    }
    case 'card': {
      const [seq, theme, names, seen] = args as [number, string, boolean, boolean];
      if (!seen) return false;
      const kept = plates.get(seq);
      const page = paletteOf(c);
      const dark = theme === 'obsidian' ? true : theme === 'paper' ? false : page.dark;
      if (!kept) { c.clearRect(0, 0, frame.width, frame.height); return false; }
      drawCard(c, palette(dark, true), kept.data.card, { names, frame });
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
