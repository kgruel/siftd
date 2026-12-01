// A grain's drawn size on the sheet, shared by the draw and the pick (so a press lands where the grain is drawn).

/** Beads when about this many grains or fewer are in view (with a little hysteresis either side). */
export const BEADS = 1200;
/** The hysteresis: the kept turn to beads at BEADS_ON or fewer in view, and back to squares past BEADS_OFF. */
export const BEADS_ON = BEADS * 0.9, BEADS_OFF = BEADS * 1.1;
/** A grain's half-size at zoom 1, by cost step: squares and beads (px). */
export const SQUARE_HALF = [0.8, 1.1, 1.6, 2.2] as const;
export const BEAD_R = [1.7, 2.2, 2.9, 3.8] as const;
/** How a grain grows with zoom: z to this power, at most GROW_MAX (it grows slower than the ground). */
export const GROW = 0.42, GROW_MAX = 3;
export const growOf = (z: number): number => Math.min(GROW_MAX, Math.pow(Math.max(1, z), GROW));
/** A held grain is this much of a kept one's size. */
export const HELD_SIZE = 0.62;
/** At the whole sheet (this zoom or less) a square is at most 1 px from its centre, so the ground shows between them. */
export const WHOLE_Z = 1.5;
/**
 * A name's clearing reaches this far past its box (px): the largest square drawn at a zoom, and a px. A grain whose
 * centre lies inside is not drawn at all, whatever the sift, so none is ever cut by the clearing's edge.
 */
export const veilOf = (z: number): number => (z <= WHOLE_Z ? 1 : SQUARE_HALF[3] * growOf(z)) + 1;
