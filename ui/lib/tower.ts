// The tower's geometry. Grains sit on a square grid, as wide as a mesh: each
// mesh's held grains rest in a pile on top of it, and what passes every mesh
// lands in the pan at the bottom. Positions are plain numbers the view
// springs between, so adding a mesh makes the pile fall.
export const COLS = 24;
export const PITCH = 12;
export const WIDTH = COLS * PITCH;
/** A mesh's nameplate, between the pile it holds and the one below. */
export const PLATE = 40;
/** Past this the tower draws the newest conversations only; counts stay exact. */
export const MAX_GRAINS = 1440;

export interface Banded { id: string; band: number; size: number; ore: string; label: string }
export interface Grain { id: string; x: number; y: number; size: number; ore: string; kept: boolean; lane: number; label: string }

/** A grain's side by where its conversation's tokens fall in the corpus: most are small, a fifth are large. */
export function sizer(tokens: number[]): (n: number) => number {
  const sorted = [...tokens].sort((a, b) => a - b);
  const at = (q: number) => sorted[Math.min(sorted.length - 1, Math.floor(sorted.length * q))] ?? 0;
  const medium = at(0.45), large = at(0.82);
  return (n) => (n >= large ? 10 : n >= medium ? 7 : 4);
}

export function layoutTower(all: Banded[], meshCount: number): { grains: Grain[]; meshY: number[]; height: number } {
  const drawn = all.slice(0, MAX_GRAINS);
  const piles: number[][] = Array.from({ length: meshCount + 1 }, () => []);
  drawn.forEach((c, index) => piles[c.band]!.push(index));

  // Grains keep the corpus's order whatever pile they are in: a row that
  // changes place in the list is re-inserted by the browser, which ends its
  // transition, and the fall is the point.
  const grains: Grain[] = new Array(drawn.length);
  const meshY: number[] = [];
  let top = 0;
  piles.forEach((pile, band) => {
    const rows = Math.max(1, Math.ceil(pile.length / COLS));
    pile.forEach((index, i) => {
      const c = drawn[index]!;
      const col = i % COLS, fromFloor = Math.floor(i / COLS);
      grains[index] = {
        id: c.id,
        x: col * PITCH + (PITCH - c.size) / 2,
        y: top + (rows - 1 - fromFloor) * PITCH + (PITCH - c.size) / 2,
        size: c.size,
        ore: c.ore,
        kept: band === meshCount,
        // Three speeds, fixed per conversation, so a pile lands as a scatter and not as a slab.
        lane: index % 3,
        label: c.label,
      };
    });
    top += rows * PITCH;
    if (band < meshCount) { meshY.push(top); top += PLATE; }
  });
  return { grains, meshY, height: top };
}
