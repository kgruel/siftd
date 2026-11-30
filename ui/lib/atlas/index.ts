// The atlas (/atlas): its data, its sources, its mesh and its canvases. `app.ts` hands every surface named
// here to `drawAtlas`, and puts the sources beside its own.
//
//   data.ts     /api/v1/atlas loaded once into columns, keyed by `seq`; sheet units; the index grid
//   view.ts     the view maths: the fit, a zoom about a point, the clamp, a glide
//   relief.ts   the density, its contours at doubling levels, the sun's side of each stretch, the summits
//   sheet.ts    what is made once a survey: the relief, the hit grid, the cost steps, points to the corpus
//   names.ts    which names and titles print at a settled view, and where
//   claim.ts    a claim closed and simplified, and its papers
//   lens.ts     the grain under the pointer, its card's place, its threads
//   draw.ts     the canvases: the sheet and its overlay
//   sources.ts  atlasView, atlasLens, atlasProbe
//   mesh.ts     the atlas mesh (`atlas:c7@5f1c9a`, a claim's polygon): its token, its found set, its nameplate
import type { Ctx2D, Frame } from '../../app.contract.d.ts';
import { drawOver, drawSheet } from './draw';

export { atlasView, atlasLens, atlasProbe } from './sources';

/** Surface name to its number of arguments. */
export const atlasSurfaces: Record<string, number> = { atlasSheet: 12, atlasOver: 12 };

/** Draws one atlas surface; true asks for another frame. */
export function drawAtlas(surface: string, args: any[], ctx: Ctx2D, frame: Frame): boolean {
  if (surface === 'atlasSheet') return drawSheet(ctx, args, frame);
  if (surface === 'atlasOver') return drawOver(ctx, args, frame);
  return false;
}
