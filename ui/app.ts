import type { Answer, Ctx2D, Frame, Sources } from './app.contract.d.ts';
import { configure } from './lib/http';
import { askEarly } from './lib/corpus';
import { answered, pour, passages, sift, typed } from './lib/sift';
import { listRows, listRowWith } from './lib/list';
import { transcript, sought, fits, cover, copied, saved, callDetail, tag } from './lib/reader';
import { assay, plateAim } from './lib/assay';
import { fieldSurfaces, drawField, fieldBrush, fieldLandings, fieldLens, fieldProbe } from './lib/field';
import { plateSurfaces, drawPlate } from './lib/plates';
import { atlasSurfaces, drawAtlas, atlasView, atlasLens, atlasProbe, atlasTime, atlasDial, atlasLaid, atlasNews } from './lib/atlas';
import { xray } from './lib/xray';
import { files } from './lib/files';
import { related } from './lib/related';
import { swarm } from './lib/lineage';
import { signin, enter, leave } from './lib/auth';
import { may, erasure, erase } from './lib/erase';
import { projectAt, projectGoes, sayProject } from './lib/project';
import { board } from './lib/board';
import { lane, running } from './lib/live';

const API: string = import.meta.env.SIFTD_API ?? '';
configure(API);
askEarly();
board.lookEarly();
export const grants = 'net.fetch http:\nnet.fetch https:';

const sources: Sources = { pour, answered, typed, sift, passages, listRows, listRowWith, transcript, sought, fits, cover, copied, saved, callDetail, tag, assay, plateAim, fieldLens, fieldBrush, fieldLandings, fieldProbe, atlasView, atlasLens, atlasProbe, atlasTime, atlasDial, atlasLaid, atlasNews, xray, files, related, swarm, signin, enter, leave, may, erasure, erase, projectAt, projectGoes, sayProject, lane, running };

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
