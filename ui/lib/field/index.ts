// The grain field: the table's drawn layers and the sources that read them.
// `app.ts` hands every surface named here to `drawField`, and puts the
// sources beside its own.
import type { Ctx2D, Frame } from '../../app.contract.d.ts';
import { drawFly, drawLoupe, drawStill, drawStrip, seen } from './draw';

export { fieldBrush, fieldLandings, fieldLens, fieldProbe } from './sources';

/** Surface name to its number of arguments. */
export const fieldSurfaces: Record<string, number> = { fieldStill: 2, fieldFly: 11, fieldLoupe: 8, fieldStrip: 6 };

/** Draws one field surface; true asks for another frame. */
export function drawField(surface: string, args: any[], ctx: Ctx2D, frame: Frame): boolean {
  seen.draws++;
  if (surface === 'fieldStill') return drawStill(ctx, args, frame);
  if (surface === 'fieldFly') return drawFly(ctx, args, frame);
  if (surface === 'fieldLoupe') return drawLoupe(ctx, args, frame);
  if (surface === 'fieldStrip') return drawStrip(ctx, args, frame);
  return false;
}
