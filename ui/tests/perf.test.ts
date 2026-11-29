// What keeps a pointer move and a flight inside the frame budget (MOTION.md, "Painting"):
// the loupe's own small canvas, the rule that moves it, and the stage canvases' true size.
import { beforeEach, describe as group, expect, test } from 'bun:test';
import { readFileSync } from 'node:fs';
import { LOUPE_W, LOUPE_ZONE, SHED_AWAKE, loupeLeft, resetDraw, shedsByCount } from '../lib/field/draw';
import { LOUPE_R, resetLens } from '../lib/field/lens';
import { DIAMOND, FIELD, blankTargets, keepTargets, resetTargets, type Targets } from '../lib/field/store';
import { resetSim } from '../lib/field/sim';
import { drawField } from '../lib/field';

beforeEach(() => { resetSim(); resetTargets(); resetLens(); resetDraw(); });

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

/** n diamonds (sub-agents) resting in a row at y; a second answer moves the first `moved` of them. */
function diamonds(n: number, y: (i: number) => number, draft = ''): Targets {
  const t = blankTargets(n);
  for (let i = 0; i < n; i++) { t.x[i] = 100 + (i % 1200); t.y[i] = y(i); t.r[i] = 2; t.a[i] = 1; t.mass[i] = 1; t.f[i] = FIELD | DIAMOND; }
  t.ids = Array.from({ length: n }, (_, i) => `d${i}`);
  t.width = 1440; t.height = 900; t.fieldY = 74; t.fieldH = 140; t.stageH = 238; t.draft = draft;
  keepTargets(t);
  return t;
}
function recorder() {
  const calls: string[] = [];
  const ctx: any = new Proxy({ fillStyle: '#131f2e', strokeStyle: '', lineWidth: 1, globalAlpha: 1, globalCompositeOperation: 'source-over' }, {
    get(target, k) { if (k in target) return (target as any)[k]; return (...a: unknown[]) => { calls.push(String(k)); void a; }; },
    set(target, k, v) { if (k === 'fillStyle' && v === 'currentColor') v = '#131f2e'; (target as any)[k] = v; return true; },
  });
  return { ctx, calls };
}
const frame = (time: number, cause = 'args') => ({ time, mounted: 0, cause, causes: [cause], width: 1440, height: 238, pixelWidth: 1440, pixelHeight: 238, scale: 1 }) as any;
/** Fly `n` diamonds, `moved` of them tossed; the fly layer's calls in its second frame. */
function flight(n: number, moved: number) {
  const a = diamonds(n, () => 200);
  const fly = recorder();
  // The first answer lands at once (as under reduced motion), so the second is a flight, not the pour.
  drawField('fieldStill', [a.seq, true], recorder().ctx, frame(0, 'mount'));
  drawField('fieldFly', [a.seq, true, -1, -1, false, -1, '', '', -1, ''], fly.ctx, frame(0, 'mount'));
  const b = diamonds(n, (i) => (i < moved ? 120 : 200), 'x');
  drawField('fieldFly', [b.seq, false, -1, -1, false, -1, '', '', -1, ''], fly.ctx, frame(16));
  fly.calls.length = 0;
  drawField('fieldFly', [b.seq, false, -1, -1, false, -1, '', '', -1, ''], fly.ctx, frame(40, 'frame'));
  return fly.calls;
}

group('a big flight sheds by count, never a grain', () => {
  test('the threshold is about 2,000 awake grains, far above a normal count', () => {
    expect(SHED_AWAKE).toBe(2000);
    expect(shedsByCount(1200)).toBe(false);
    expect(shedsByCount(SHED_AWAKE)).toBe(false);
    expect(shedsByCount(SHED_AWAKE + 1)).toBe(true);
  });

  test('past it, flying diamonds are squares (one fillRect each) and no streak is stroked; every grain is drawn', () => {
    const calls = flight(3000, 2600);
    expect(calls.filter((c) => c === 'fillRect').length).toBeGreaterThanOrEqual(2600);
    expect(calls.filter((c) => c === 'moveTo').length).toBeLessThan(200);
    expect(calls).not.toContain('closePath');
  });

  test('under it, a flight keeps its diamonds and its streaks', () => {
    const calls = flight(1000, 600);
    expect(calls.filter((c) => c === 'moveTo').length).toBeGreaterThanOrEqual(600);
    expect(calls).toContain('stroke');
  });
});
