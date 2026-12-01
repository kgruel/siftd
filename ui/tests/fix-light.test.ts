// Pass two's fix round, lane B "light": rings that match the grain, one colour ramp a lab, the
// loupe's beads, the card that never clips its own text. The pure rules only; how they look is
// judged from captures.
import { describe as group, expect, test } from 'bun:test';
import { DIAMOND, FIELD, HOLLOW, JEWEL } from '../lib/field/store';
import { GAP_HOVER, GAP_KEPT, NOTCH_MIN, RING_CIRCLE, RING_DIAMOND, RING_SQUARE, notchAt, ringExtent, ringShape } from '../lib/field/draw';
import { ALPHAS, DARK, LIGHT, ORES, RAMPS, RAMPS_P3_DARK, oklchOf, oklchOfP3, paint, rampsOf } from '../lib/field/palette';
import { CREST_OWN, crestRuns } from '../lib/field/strata';
import type { Strata } from '../lib/field/store';
import { CARD, EYEBROW_DROP, FACTS_DROP, META_DROP, fitCard, type CardFacts } from '../lib/field/sources';
import { eyebrowWidth, figuresWidth, lineageWidth, metaWidth, roomOf, titleLines } from '../lib/field/card';
import { magnification, pick, resetLens, reveal, revealSlot, rowPitch, shownAt } from '../lib/field/lens';
import { DAY, lay, world } from './pass2-kit';

group('a failure is a notch cut into the bead\'s rim, not a fuse on top', () => {
  test('the cut crosses the rim at the upper right, square to it, and stays inside the bead\'s box', () => {
    for (const r of [NOTCH_MIN, 2.5, 3.5, 6]) {
      // A circle: from just outside its rim to 0.35 r (at least 1.1 px) inside, along the diagonal.
      const [x0, y0, x1, y1] = notchAt(10, 20, r, false);
      expect(Math.hypot(x0 - 10, y0 - 20)).toBeGreaterThan(r);
      expect(Math.hypot(x1 - 10, y1 - 20)).toBeCloseTo(r - Math.max(1.1, 0.35 * r), 6);
      expect(x0 - 10).toBeCloseTo(-(y0 - 20), 6);
      // Never above the bead's top or past its right side by more than the rim's own width.
      expect(y0).toBeGreaterThan(20 - r - 0.5);
      expect(x0).toBeLessThan(10 + r + 0.5);
      // A diamond: through the middle of its upper-right edge (x + y = 0.6 r·2 from the centre), toward the centre.
      const [dx0, dy0, dx1, dy1] = notchAt(0, 0, r, true);
      const mid = 0.6 * r;
      expect(dx0 - dy0).toBeGreaterThan(2 * mid);
      expect(dx1 - dy1).toBeLessThan(2 * mid);
      expect(dx0).toBeCloseTo(-dy0, 6);
    }
  });
});

group('the loupe over the dense horizon: beads on offset rows', () => {
  test('an odd row sits half a slot over, in the hollows of the row under it; an even row does not', () => {
    for (let k = 0; k < 4; k++) {
      expect(revealSlot(k, 0)).toBe(k + 0.5);
      expect(revealSlot(k, 2)).toBe(k + 0.5);
      expect(revealSlot(k, 1)).toBe(k + 1);
      expect(revealSlot(k, 3)).toBe(k + 1);
    }
  });

  test('rows nest: a bead clears the two it rests on by its pitch, and the one two rows down', () => {
    for (const q of [1.5, 3, 6, 12]) {
      for (const slot of [q, q * 1.2, q * 1.6, q * 2, q * 3]) {
        const rp = rowPitch(q, slot);
        expect(Math.hypot(slot / 2, rp)).toBeGreaterThanOrEqual(q - 1e-9);
        expect(2 * rp).toBeGreaterThanOrEqual(q - 1e-9);
        // Nested, never stacked square: tighter than a whole pitch whenever the slot allows it.
        if (slot < 2 * q) expect(rp).toBeLessThan(q);
      }
    }
  });

  const dense = () => lay(world(6000, { every: DAY / 100 })).t;

  test('no two revealed beads overlap, and they all stand inside the band', () => {
    const t = dense(), k = t.clock!, m = magnification(t);
    for (const fx of [k.x0 + 40, (k.x0 + k.x1) / 2, k.x1 - 60]) {
      resetLens();
      const r = reveal(t, fx, m);
      expect(r.n).toBeGreaterThan(20);
      let worst = Infinity;
      for (let a = 0; a < r.n; a++) {
        for (let b = a + 1; b < r.n; b++) {
          const d = Math.hypot(r.x[a]! - r.x[b]!, r.y[a]! - r.y[b]!) - r.r[a]! - r.r[b]!;
          if (d < worst) worst = d;
        }
        expect(r.y[a]! + r.r[a]!).toBeLessThanOrEqual(t.fieldY + t.fieldH + 1e-3);
        expect(r.y[a]! - r.r[a]!).toBeGreaterThanOrEqual(t.fieldY - 1e-3);
      }
      // A diamond is 1.2 r to its points, so allow its corners a little.
      expect(worst).toBeGreaterThanOrEqual(-0.25 * r.pitch);
    }
  });

  test('columns keep to absolute time: a pointer step slides every bead alike and reorders none', () => {
    const t = dense(), k = t.clock!, m = magnification(t), fx = (k.x0 + k.x1) / 2;
    resetLens();
    const a = reveal(t, fx, m);
    const at = new Map<number, [number, number]>();
    for (let q = 0; q < a.n; q++) at.set(a.i[q]!, [a.x[q]!, a.y[q]!]);
    resetLens();
    const b = reveal(t, fx + 1, m);
    expect(b.pitch).toBe(a.pitch);
    let both = 0;
    for (let q = 0; q < b.n; q++) {
      const was = at.get(b.i[q]!);
      if (!was) continue;
      both++;
      // The window magnifies about the pointer: moving it 1 px moves every bead by 1 - m, the same for all.
      expect(b.x[q]! - was[0]).toBeCloseTo(1 - m, 3);
      expect(b.y[q]!).toBeCloseTo(was[1], 5);
    }
    expect(both).toBeGreaterThan(a.n * 0.8);
  });

  test('the ring\'s bead is the pick\'s: the draw, the pick and the card read one layout', () => {
    const t = dense(), k = t.clock!, m = magnification(t);
    for (let px = k.x0 + 50; px < k.x1 - 50; px += 173) {
      resetLens();
      const py = t.fieldY + t.fieldH - 8, hot = pick(t, px, py);
      if (hot < 0) continue;
      const r = reveal(t, px, m), [x, y, rr] = shownAt(t, hot, px, py);
      let q = 0;
      while (q < r.n && r.i[q] !== hot) q++;
      expect(q).toBeLessThan(r.n);
      expect([x, y, rr]).toEqual([r.x[q]!, r.y[q]!, r.r[q]!]);
    }
  });
});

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

  test('on a P3 canvas dark mode\'s ramps are the same ores past sRGB: the token\'s lightness and hue, more chroma', () => {
    const dark = paint(true, true);
    ORES.forEach((o, c) => {
      const [L, C, H] = oklchOf(DARK[o]), r = RAMPS_P3_DARK[c]!;
      const [Lb, Cb, Hb] = oklchOfP3(r.base), [Lt, , Ht] = oklchOfP3(r.tint), [Ls, , Hs] = oklchOfP3(r.shade);
      expect(Lb).toBeCloseTo(L, 2);
      expect(hueGap(Hb, H)).toBeLessThan(c === 3 ? 6 : 2.5);
      expect(hueGap(Ht, H)).toBeLessThan(c === 3 ? 6 : 2.5);
      expect(hueGap(Hs, H)).toBeLessThan(c === 3 ? 6 : 2.5);
      expect(Cb).toBeGreaterThan(C * 1.1);
      expect(Lt).toBeGreaterThan(Lb + 0.05);
      expect(Ls).toBeLessThan(Lb - 0.05);
      // Beads, rims and strata draw from this one ramp there.
      expect(dark.ore[c]).toBe(r.base);
      expect(dark.fills[c * ALPHAS + ALPHAS - 1]).toBe(r.base);
      expect(rampsOf({ dark: true, p3: true })[c]).toBe(r);
    });
    // Light mode's ores sit inside sRGB: a P3 canvas draws them as they are.
    expect(paint(false, true).ore).toEqual(paint(false, false).ore);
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
    title: 'Draw the reading room for the portal.', via: 'Claude Code', model: 'claude-opus-5-5',
    workspace: 'siftd', when: 'FRI 13 NOV 2026, 14:32', took: '47 h 57 min',
    tokens: '77.7M tokens', cost: '$22.00', cache: '96% cache', agents: '◆3 sub-agents', errors: '8† failed calls', branch: 'main', ...over,
  });
  // Counted independently of card.ts: Martian Mono is one advance a letter (0.65 em) at 10 px.
  const mono = (s: string) => [...s].length * 6.5;
  const line = (parts: string[]) => { const p = parts.filter((s) => s !== ''); return p.reduce((w, s) => w + mono(s), 0) + 10 * Math.max(0, p.length - 1); };

  test('it takes the narrowest of its widths that holds every line whole and the title on one line, within its least and most', () => {
    const short = fitCard(facts({ title: 'Hi', via: '', workspace: 'a', took: '', agents: '', errors: '', branch: '' }));
    expect(short.w).toBe(CARD.min);
    const f = facts();
    const fit = fitCard(f);
    // Every fact fits, so none is dropped, and the card is wide enough for each of its lines.
    expect(fit.facts).toEqual(f);
    expect(CARD.widths as readonly number[]).toContain(fit.w);
    for (const w of [line([f.workspace, f.when, f.took]), line([f.tokens, f.cost, f.cache]), line([f.agents, f.errors, `⑂ ${f.branch}`]), eyebrowWidth(f)]) {
      expect(w).toBeLessThanOrEqual(roomOf(fit.w));
    }
    // A narrower width would not have held them (or the title on one line).
    const narrower = CARD.widths.filter((w) => w < fit.w);
    for (const w of narrower) expect([metaWidth(f), figuresWidth(f), lineageWidth(f), eyebrowWidth(f)].some((x) => x > roomOf(w)) || titleLines(f.title, roomOf(w)) > 1).toBe(true);
    expect(fit.w).toBeLessThanOrEqual(CARD.max);
    expect(CARD.max).toBeLessThanOrEqual(320);
  });

  test('past its most it drops whole facts in a set order, and never `when`, the model, the tokens or the cost', () => {
    const long = facts({ workspace: 'worktree-agent-a4af97f3ba1772690', via: 'Antigravity CLI', model: 'gemini-4-hydrogen-medium-preview', branch: 'claude/fix-the-card-that-clips-its-own-text-at-the-edge', errors: '12† failed calls', agents: '◆14 sub-agents' });
    const { facts: got, w } = fitCard(long);
    expect(w).toBe(CARD.max);
    const room = roomOf(w);
    expect(line([got.workspace, got.when, got.took])).toBeLessThanOrEqual(room);
    expect(line([got.tokens, got.cost, got.cache])).toBeLessThanOrEqual(room);
    expect(line([got.agents, got.errors, got.branch !== '' ? `⑂ ${got.branch}` : ''])).toBeLessThanOrEqual(room);
    expect(eyebrowWidth(got)).toBeLessThanOrEqual(room);
    expect([got.when, got.model, got.tokens, got.cost, got.cache]).toEqual([long.when, long.model, long.tokens, long.cost, long.cache]);
    // Dropped in order: the duration before the workspace; the branch before failures before sub-agents; the harness first of the eyebrow.
    for (const order of [META_DROP, FACTS_DROP, EYEBROW_DROP] as readonly (readonly (keyof CardFacts)[])[]) {
      const gone = order.map((k) => got[k] === '');
      for (let q = 1; q < gone.length; q++) if (gone[q]) expect(gone[q - 1]).toBe(true);
    }
    // A fact is kept whole or dropped whole.
    for (const k of Object.keys(long) as (keyof CardFacts)[]) expect([long[k], '']).toContain(got[k]);
    // And no more than needed: the branch went, the sub-agents stayed.
    expect(got.branch).toBe('');
    expect(got.agents).toBe(long.agents);
  });

  test('a long title takes a second line, never a third; its height is its lines\'', () => {
    const one = fitCard(facts({ agents: '', errors: '', branch: '' }));
    const two = fitCard(facts({ title: 'Walk me through the memory leak in the session exporter and what the fix would cost us to ship this week', agents: '', errors: '', branch: '' }));
    expect(one.lines).toBe(1);
    expect(two.lines).toBe(2);
    expect(two.w).toBe(CARD.max);
    expect(two.h - one.h).toBe(CARD.title);
    // The third telemetry row only when it has something to say.
    expect(one.lineage).toBe(false);
    expect(fitCard(facts()).lineage).toBe(true);
    expect(fitCard(facts()).h - one.h).toBe(CARD.row + CARD.gapRow);
  });

  test('the atlas\'s card is read, so its telemetry is 11 px, counted at 11, its rows and height unchanged (R5-5)', () => {
    const f = facts();
    // Each line counted at the 11 px advance (0.65 em: 7.15 px a letter).
    expect(metaWidth(f, 11)).toBeCloseTo([f.workspace, f.when, f.took].reduce((w, s) => w + [...s].length * 7.15, 0) + 2 * 10, 6);
    const at10 = fitCard(f), at11 = fitCard(f, 11);
    // Wider letters take a wider card (or drop a fact whole), never a taller one.
    expect(at11.w).toBeGreaterThanOrEqual(at10.w);
    expect(at11.h).toBe(at10.h);
    for (const [line, px] of [[metaWidth, 11], [figuresWidth, 11], [lineageWidth, 11]] as const) expect(line(at11.facts, px)).toBeLessThanOrEqual(roomOf(at11.w));
    // The view sets what is counted: the atlas's LoupeCard at 11, the pan's at 10.
    const read = (f: string) => require('node:fs').readFileSync(require('node:path').join(import.meta.dir, '..', f), 'utf8') as string;
    expect(read('parts.contract')).toContain('column gap=2 margin-top=5 flex="none" class=Meta font-size=factPx');
    expect(read('atlas.contract')).toContain('LoupeCard(lens=at, still=still, factPx=11)');
    expect(read('app.contract')).toContain('LoupeCard(lens=lens, still=still, factPx=10)');
    expect(read('lib/atlas/sources.ts')).toContain('}, ATLAS_FACT_PX);');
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
