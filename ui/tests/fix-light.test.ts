// Pass two's fix round, lane B "light": rings that match the grain, one colour ramp a lab, the
// loupe's beads, the card that never clips its own text. The pure rules only; how they look is
// judged from captures.
import { describe as group, expect, test } from 'bun:test';
import { DIAMOND, FIELD, HOLLOW, JEWEL } from '../lib/field/store';
import { GAP_HOVER, GAP_KEPT, RING_CIRCLE, RING_DIAMOND, RING_SQUARE, ringExtent, ringShape } from '../lib/field/draw';
import { ALPHAS, DARK, LIGHT, ORES, RAMPS, oklchOf, paint } from '../lib/field/palette';
import { CREST_OWN, crestRuns } from '../lib/field/strata';
import type { Strata } from '../lib/field/store';
import { CARD, FACTS_DROP, META_DROP, fitCard, type CardFacts } from '../lib/field/sources';

group('one colour ramp a lab', () => {
  const hueGap = (a: number, b: number) => Math.min(Math.abs(a - b), 360 - Math.abs(a - b));
  test('its base is the lab\'s ore token, so a bead is the colour of the list\'s mark', () => {
    ORES.forEach((o, c) => {
      expect(RAMPS.light[c]!.base).toBe(LIGHT[o]);
      expect(RAMPS.dark[c]!.base).toBe(DARK[o]);
    });
  });

  test('tint lighter, shade deeper, both the ore\'s own hue and chroma: nothing whitens toward cream or slides to another lab', () => {
    for (const scheme of ['light', 'dark'] as const) {
      RAMPS[scheme].forEach((r, c) => {
        const [Lb, Cb, Hb] = oklchOf(r.base), [Lt, Ct, Ht] = oklchOf(r.tint), [Ls, Cs, Hs] = oklchOf(r.shade);
        expect(Lt).toBeGreaterThan(Lb + 0.05);
        expect(Ls).toBeLessThan(Lb - 0.05);
        // The hue holds (slate is nearly grey, so its hue is loose).
        const tol = c === 3 ? 6 : 2.5;
        expect(hueGap(Ht, Hb)).toBeLessThan(tol);
        expect(hueGap(Hs, Hb)).toBeLessThan(tol);
        // Chroma never drops by more than a tenth: the tint is a lit ore, not a pastel.
        expect(Ct).toBeGreaterThan(Cb * 0.9);
        expect(Cs).toBeGreaterThan(Cb * 0.9);
      });
    }
  });

  test('four labs stay four colours at every step of the ramp', () => {
    for (const scheme of ['light', 'dark'] as const) {
      for (const step of ['shade', 'base', 'tint'] as const) {
        const hues = RAMPS[scheme].slice(0, 3).map((r) => oklchOf(r[step])[2]);
        for (let a = 0; a < 3; a++) for (let b = a + 1; b < 3; b++) expect(hueGap(hues[a]!, hues[b]!)).toBeGreaterThan(60);
      }
    }
  });

  test('a bead\'s rim is its ramp\'s: the shade on paper, the lit tint on obsidian', () => {
    const light = paint(false), dark = paint(true);
    ORES.forEach((_, c) => {
      const hex = (h: string) => `rgba(${parseInt(h.slice(1, 3), 16)}, ${parseInt(h.slice(3, 5), 16)}, ${parseInt(h.slice(5, 7), 16)}, 1)`;
      expect(light.rims[c * ALPHAS + ALPHAS - 1]).toBe(hex(RAMPS.light[c]!.shade));
      expect(dark.rims[c * ALPHAS + ALPHAS - 1]).toBe(hex(RAMPS.dark[c]!.tint));
      expect(light.tint[c]).toBe(RAMPS.light[c]!.tint);
      expect(dark.shade[c]).toBe(RAMPS.dark[c]!.shade);
    });
  });
});

group('the hover card never cuts its own text', () => {
  const facts = (over: Partial<CardFacts> = {}): CardFacts => ({
    title: 'Draw the reading room for the portal.', workspace: 'siftd', model: 'claude-opus-5-5', when: 'FRI 13 NOV 2026, 14:32', took: '47 h 57 min',
    tokens: '77.7M tokens', cost: '$22.00', agents: '◆3 sub-agents', errors: '8† failed calls', branch: 'main', ...over,
  });
  const plate = (s: string) => s.length * CARD.plate, fact = (s: string) => s.length * CARD.fact;
  const metaW = (f: CardFacts) => { const p = [f.workspace, f.model, f.when, f.took].filter((s) => s !== ''); return p.reduce((w, s) => w + plate(s) + (s === f.model ? CARD.model : 0), 0) + CARD.gapMeta * (p.length - 1); };
  const factsW = (f: CardFacts) => { const p = [f.tokens, f.cost, f.agents, f.errors, f.branch !== '' ? `⑂ ${f.branch}` : ''].filter((s) => s !== ''); return p.reduce((w, s) => w + fact(s), 0) + CARD.gapFacts * (p.length - 1); };

  test('it grows to its longest fact line, within its least and most', () => {
    const short = fitCard(facts({ title: 'Hi', workspace: 'a', model: '', took: '', agents: '', errors: '', branch: '' }));
    expect(short.w).toBe(CARD.min);
    const f = facts();
    const fit = fitCard(f);
    // Every fact fits, so none is dropped, and the card is wide enough for both lines.
    expect(fit.facts).toEqual(f);
    expect(fit.w).toBeGreaterThanOrEqual(Math.min(CARD.max, metaW(f) + CARD.pad));
    expect(fit.w).toBeGreaterThanOrEqual(Math.min(CARD.max, factsW(f) + CARD.pad));
    expect(fit.w).toBeLessThanOrEqual(CARD.max);
  });

  test('past its most it drops whole facts in a set order, and never `when`, the tokens or the cost', () => {
    const long = facts({ workspace: 'worktree-agent-a4af97f3ba1772690', model: 'gemini-4-hydrogen-medium-preview', branch: 'claude/fix-the-card-that-clips-its-own-text-at-the-edge', errors: '12† failed calls', agents: '◆14 sub-agents' });
    const { facts: got, w } = fitCard(long);
    expect(w).toBeLessThanOrEqual(CARD.max);
    expect(metaW(got)).toBeLessThanOrEqual(CARD.max - CARD.pad);
    expect(factsW(got)).toBeLessThanOrEqual(CARD.max - CARD.pad);
    expect([got.when, got.tokens, got.cost]).toEqual([long.when, long.tokens, long.cost]);
    // Dropped in order: took before the model before the workspace; the branch before errors before agents.
    const meta = META_DROP.map((k) => got[k] === '');
    for (let q = 1; q < meta.length; q++) if (meta[q]) expect(meta[q - 1]).toBe(true);
    const figs = FACTS_DROP.map((k) => got[k] === '');
    for (let q = 1; q < figs.length; q++) if (figs[q]) expect(figs[q - 1]).toBe(true);
    // A fact is kept whole or dropped whole.
    for (const k of Object.keys(long) as (keyof CardFacts)[]) expect([long[k], '']).toContain(got[k]);
    // And no more than needed: the branch went, the agents stayed.
    expect(got.branch).toBe('');
    expect(got.agents).toBe(long.agents);
  });
});

group('the crest takes its colour from the band under it', () => {
  const body = (layers: number[][]): Strata => {
    const n = layers[0]!.length, L = layers.length, tops = new Float32Array(L * n);
    // Cumulative extents, as a body holds them.
    for (let k = 0; k < n; k++) { let sum = 0; for (let l = 0; l < L; l++) { sum += layers[l]![k]!; tops[l * n + k] = sum; } }
    return { key: 't', side: 0, base: 100, s0: 0, ds: 10, n, layers: L, ore: Array.from({ length: L }, (_, l) => l), tops, alpha: 1, bay: -1, ground: 0 } as unknown as Strata;
  };
  test('each sample\'s stretch of crest belongs to the topmost band at least CREST_OWN thick; an empty floor to none', () => {
    // Samples 0..5: band 1 thick on 1..2, a film of band 1 on 3, nothing at all on 5.
    const s = body([[4, 4, 4, 4, 4, 0], [0, 3, 3, CREST_OWN / 2, 0, 0]]);
    const runs = crestRuns(s);
    // Band 0 owns 0, then 3..4 (band 1 is only a film on 3); band 1 owns 1..2. Each run reaches halfway to the next sample.
    expect(runs[0]).toEqual([-10, 5, 25, 45]);
    expect(runs[1]).toEqual([5, 25]);
  });
});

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
