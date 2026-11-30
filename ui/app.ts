// siftd's data module: the wiring only. Each source lives in lib/ beside the
// pure functions it is made of. The corpus is loaded once and every sift is
// answered from memory; only a text mesh, a transcript and a write ask the server.
import type { Answer, Ctx2D, Frame, Sources } from './app.contract.d.ts';
import { configure } from './lib/corpus';
import { sift, quotes } from './lib/sift';
import { transcript, callDetail, tag } from './lib/reader';
import { assay, assaySources } from './lib/assay';
import { fieldSurfaces, drawField, fieldBrush, fieldLandings, fieldLens, fieldProbe } from './lib/field';
import { plateSurfaces, drawPlate } from './lib/plates';
import { atlasSurfaces, drawAtlas, atlasView, atlasLens, atlasProbe } from './lib/atlas';
import { xray } from './lib/xray';
import { files } from './lib/files';
import { related } from './lib/related';
import { swarm } from './lib/lineage';

// The page is served by `siftd serve`, wherever that listens, so the API is
// the page's own origin: any http(s) origin is admitted and every request is
// same-origin by construction. SIFTD_API is unset in a real build; the tests
// set it to the stand-in server (server.ts), which is another origin.
const API: string = import.meta.env.SIFTD_API ?? '';
configure(API);
export const grants = 'net.fetch http:\nnet.fetch https:';

const sources: Sources = { sift, quotes, transcript, callDetail, tag, assay, ...assaySources, fieldLens, fieldBrush, fieldLandings, fieldProbe, atlasView, atlasLens, atlasProbe, xray, files, related, swarm };

export const answer: Answer = (source, args, store, storage, native) =>
  sources[source](args, store, storage, native);

// The canvases. Exact wants the roster and `draw` declared here; each surface
// belongs to the field (the table's grains), the atlas's sheet or the assay's plates.
export const surfaces: Record<string, number> = { ...fieldSurfaces, ...atlasSurfaces, ...plateSurfaces };
export function draw(surface: string, args: any[], ctx: Ctx2D, frame: Frame): boolean {
  if (surface in fieldSurfaces) return drawField(surface, args, ctx, frame);
  if (surface in atlasSurfaces) return drawAtlas(surface, args, ctx, frame);
  return drawPlate(surface, args, ctx, frame);
}
