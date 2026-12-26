import type { Ctx2D, Frame } from '../../app.contract.d.ts';
import { drawOver, drawSheet } from './draw';
import { drawDays, drawStrip } from './draw-time';

export { atlasView, atlasLens, atlasProbe, atlasDial, atlasLaid, atlasNews } from './sources';
export { atlasTime } from './source-time';

/** Surface name to its number of arguments. */
export const atlasSurfaces: Record<string, number> = { atlasSheet: 12, atlasOver: 13, atlasDays: 15, atlasStrip: 11 };

/** Draws one atlas surface; true asks for another frame. */
export function drawAtlas(surface: string, args: any[], ctx: Ctx2D, frame: Frame): boolean {
  if (surface === 'atlasSheet') return drawSheet(ctx, args, frame);
  if (surface === 'atlasOver') return drawOver(ctx, args, frame);
  if (surface === 'atlasDays') return drawDays(ctx, args, frame);
  if (surface === 'atlasStrip') return drawStrip(ctx, args, frame);
  return false;
}
