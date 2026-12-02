import type { Ctx2D, Frame } from '../../app.contract.d.ts';
import { drawOver, drawSheet } from './draw';

export { atlasView, atlasLens, atlasProbe } from './sources';

/** Surface name to its number of arguments. */
export const atlasSurfaces: Record<string, number> = { atlasSheet: 12, atlasOver: 13 };

/** Draws one atlas surface; true asks for another frame. */
export function drawAtlas(surface: string, args: any[], ctx: Ctx2D, frame: Frame): boolean {
  if (surface === 'atlasSheet') return drawSheet(ctx, args, frame);
  if (surface === 'atlasOver') return drawOver(ctx, args, frame);
  return false;
}
