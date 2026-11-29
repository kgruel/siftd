// What keeps a pointer move and a flight inside the frame budget (MOTION.md, "Painting"):
// the loupe's own small canvas, the rule that moves it, and the stage canvases' true size.
import { describe as group, expect, test } from 'bun:test';
import { readFileSync } from 'node:fs';
import { LOUPE_W, LOUPE_ZONE, loupeLeft } from '../lib/field/draw';
import { LOUPE_R } from '../lib/field/lens';

const contract = readFileSync(new URL('../app.contract', import.meta.url), 'utf8');

group('the loupe has a canvas of its own, moved only when the pointer leaves its middle', () => {
  test('it stays put while the pointer is in its middle, then centres on the pointer in whole px', () => {
    expect(loupeLeft(100, 300, 1440)).toBe(100);
    expect(loupeLeft(100, 100 + LOUPE_ZONE, 1440)).toBe(100);
    expect(loupeLeft(100, 100 + LOUPE_W - LOUPE_ZONE, 1440)).toBe(100);
    expect(loupeLeft(100, 100 + LOUPE_W - LOUPE_ZONE + 0.5, 1440)).toBe(Math.floor(100 + LOUPE_W - LOUPE_ZONE + 0.5) - LOUPE_W / 2);
    expect(loupeLeft(100, 50.7, 1440)).toBe(0);
    expect(loupeLeft(0, 1430, 1440)).toBe(1440 - LOUPE_W);
  });

  test('the loupe, its reveal\'s soft ends and a ring always lie inside it', () => {
    let lx = 0;
    for (let x = 102; x < 1412; x += 7) {
      lx = loupeLeft(lx, x, 1440);
      expect(x - LOUPE_R - 18 - 6).toBeGreaterThanOrEqual(Math.min(lx, x - LOUPE_R - 24));
      if (lx > 0 && lx < 1440 - LOUPE_W) {
        expect(x - LOUPE_R - 18).toBeGreaterThanOrEqual(lx);
        expect(x + LOUPE_R + 18).toBeLessThanOrEqual(lx + LOUPE_W);
      }
    }
  });

  test('a sweep moves it seldom', () => {
    let lx = 0, moves = 0;
    for (let x = 200; x < 1400; x += 11) { const next = loupeLeft(lx, x, 1440); if (next !== lx) moves++; lx = next; }
    // Centred on the pointer, it moves again after half its middle: once in about eleven moves of 11 px.
    expect(moves).toBeLessThanOrEqual(Math.ceil((1400 - 200) / ((LOUPE_W - 2 * LOUPE_ZONE) / 2)) + 1);
  });

  test('the view moves it by the same rule, and it is as wide as the draw thinks', () => {
    expect(contract).toContain(`if x < loupeX + ${LOUPE_ZONE} or x > loupeX + ${LOUPE_W - LOUPE_ZONE}`);
    expect(contract).toContain(`loupeX = min(max(floor(x) - ${LOUPE_W / 2}, 0), max(0, geo.width - ${LOUPE_W}))`);
    expect(contract).toMatch(new RegExp(`fieldLoupe\\([^)]*\\)[^\\n]*\\n\\s+position="absolute" top=0 left=0 width=${LOUPE_W} height=geo.stageH min-height=0`));
  });
});

group('the stage canvases are the stage\'s height', () => {
  test('each sets min-height=0: Exact gives a box min-height: min-content, and a canvas\'s 2:1 ratio then made 1440 wide 720 tall', () => {
    for (const s of ['fieldStill', 'fieldFly', 'fieldLoupe']) {
      const at = contract.indexOf(`canvas surface=${s}(`);
      expect(at).toBeGreaterThan(0);
      const line = contract.slice(at, contract.indexOf('\n', contract.indexOf('\n', at) + 1));
      expect(line).toContain('height=geo.stageH min-height=0');
    }
  });

  test('the fly layer is handed the pointer only for a brush or a swarm that spills past the loupe', () => {
    expect(contract).toContain('canvas surface=fieldFly(sieve.fieldSeq, still, flyX, flyY,');
    expect(contract).toContain('derive flyX = down or lens.spill ? px : -1');
  });
});
