// A grain's drawn size on the sheet, shared by the draw and the pick (so a press lands where the grain is drawn).

/** Beads when about this many grains or fewer are in view (with a little hysteresis either side). */
export const BEADS = 1200;
/** A grain's half-size at zoom 1, by cost step: squares and beads (px). */
export const SQUARE_HALF = [0.8, 1.1, 1.6, 2.2] as const;
export const BEAD_R = [1.7, 2.2, 2.9, 3.8] as const;
/** How a grain grows with zoom: z to this power, at most GROW_MAX (it grows slower than the ground). */
export const GROW = 0.42, GROW_MAX = 3;
export const growOf = (z: number): number => Math.min(GROW_MAX, Math.pow(Math.max(1, z), GROW));
/** A held grain is this much of a kept one's size. */
export const HELD_SIZE = 0.62;
