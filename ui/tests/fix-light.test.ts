// Pass two's fix round, lane B "light": rings that match the grain, one colour ramp a lab, the
// loupe's beads, the card that never clips its own text. The pure rules only; how they look is
// judged from captures.
import { describe as group, expect, test } from 'bun:test';
import { DIAMOND, FIELD, HOLLOW, JEWEL } from '../lib/field/store';
import { GAP_HOVER, GAP_KEPT, RING_CIRCLE, RING_DIAMOND, RING_SQUARE, ringExtent, ringShape } from '../lib/field/draw';

group('a ring matches the grain it marks', () => {
  test('a circle on a bead, a diamond on a diamond, a square only on a dense square', () => {
    expect(ringShape(FIELD, true)).toBe(RING_CIRCLE);
    expect(ringShape(FIELD | HOLLOW, true)).toBe(RING_CIRCLE);
    expect(ringShape(JEWEL | FIELD, true)).toBe(RING_CIRCLE);
    expect(ringShape(FIELD | DIAMOND, true)).toBe(RING_DIAMOND);
    expect(ringShape(FIELD | DIAMOND | HOLLOW, true)).toBe(RING_DIAMOND);
    expect(ringShape(FIELD, false)).toBe(RING_SQUARE);
    expect(ringShape(FIELD | DIAMOND, false)).toBe(RING_DIAMOND);
  });

  test('concentric, its inner edge the same gap clear of the grain whatever its size', () => {
    for (const gap of [GAP_HOVER, GAP_KEPT]) {
      for (const r of [1, 2.5, 3.5, 4.5, 6]) {
        // A circle: radius r, the stroke's inner edge at r + gap.
        expect(ringExtent(RING_CIRCLE, r, true, gap) - 0.5 - r).toBeCloseTo(gap, 6);
        // A diamond of half-diagonal 1.2 r (a bead) or 1.25 r (dense): its edges are at 45°, so the
        // perpendicular distance between the two diamonds' edges is the difference over √2.
        for (const [bead, k] of [[true, 1.2], [false, 1.25]] as const) {
          const d = Math.max(1, r * k), e = ringExtent(RING_DIAMOND, r, bead, gap);
          expect((e - d) / Math.SQRT2 - 0.5).toBeCloseTo(gap, 6);
        }
      }
      // A square's half-side, never under 1.5 so a 20,000-grain heap's speck still shows its ring.
      expect(ringExtent(RING_SQUARE, 3, false, gap)).toBeCloseTo(3 + gap + 0.5, 6);
      expect(ringExtent(RING_SQUARE, 0.6, false, gap)).toBeCloseTo(1.5 + gap + 0.5, 6);
    }
    // The kept ring stands a little further out than the hover's, so both read when they coincide.
    expect(GAP_KEPT).toBeGreaterThan(GAP_HOVER);
  });
});
