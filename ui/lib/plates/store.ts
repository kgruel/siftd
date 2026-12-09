
const RING = 12;

export interface Kept<T> {
  seq: number;
  /** What was sifted (stack and draft): an answer with the same sift and another basis morphs; any other snaps. */
  sift: string;
  basis: string;
  data: T;
}

export class Ring<T> {
  private readonly items: Kept<T>[] = [];
  private next = 1;

  put(sift: string, basis: string, data: T): number {
    const seq = this.next++;
    this.items.push({ seq, sift, basis, data });
    if (this.items.length > RING) this.items.shift();
    return seq;
  }

  get(seq: number): Kept<T> | undefined {
    for (let i = this.items.length - 1; i >= 0; i--) if (this.items[i]!.seq === seq) return this.items[i];
    return undefined;
  }

  clear(): void {
    this.items.length = 0;
  }
}

/** Whether a move from `was` to `now` is the morph (same sift, another basis) rather than a cut. */
export const morphs = (was: Kept<unknown> | undefined, now: Kept<unknown>): boolean =>
  was !== undefined && was.seq !== now.seq && was.sift === now.sift && was.basis !== now.basis;
