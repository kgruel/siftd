// The atlas (/atlas): its data, its sources, its mesh and its canvases. `app.ts` hands every surface named
// here to `drawAtlas`, and puts the sources beside its own.
//
//   data.ts     /api/v1/atlas loaded once into columns, keyed by `seq`; sheet units; the index grid
//   sources.ts  atlasView, atlasLens, atlasProbe
//   mesh.ts     the atlas mesh (`atlas:c7@5f1c9a`, a claim's polygon): its token, its found set, its nameplate
import type { Ctx2D, Frame } from '../../app.contract.d.ts';
import { seen } from './sources';

export { atlasView, atlasLens, atlasProbe } from './sources';

/** Surface name to its number of arguments. None yet: the atlas builder adds the sheet's canvases. */
export const atlasSurfaces: Record<string, number> = {};

/** Draws one atlas surface; true asks for another frame. */
export function drawAtlas(surface: string, args: any[], ctx: Ctx2D, frame: Frame): boolean {
  seen.draws++;
  void surface; void args; void ctx; void frame;
  return false;
}
