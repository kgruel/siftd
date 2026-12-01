// The identity slice's stage: concrete under one sun by Day, a cyanotype in its bath by Night.
// The pure rules and what the draws ask the canvas for; how it looks is judged from captures
// (ui/target/identity/shots/stage/).
import { beforeEach, describe as group, expect, test } from 'bun:test';
import { readFileSync } from 'node:fs';
import { AGGREGATE, ALPHAS, CAST_ALPHA, DARK, LIGHT, ORES, PAPER, PAPER_ALPHA, floorOf, oklchOf, paint, withAlpha } from '../lib/field/palette';
import { BAR_TIES, DATUM, FIN_FOOT, FIN_HEAD, FIN_LIFT, FIN_W, LIFT_PX, LIFT_STEPS, READING, RETICLE, RULE, castOffset, finOpenings, groundOfReading, readingAt, resetDraw } from '../lib/field/draw';
import { STAMP_PX } from '../lib/plates/ink';
import { stampWidth } from '../lib/type';
import { CAPTION_PX, captionW } from '../lib/field/ghosts';
import { MARK_NAMED, MARK_YEAR, DIAMOND, FIELD, HELD, HOLLOW, JEWEL, MERGED, WEAVE, blankTargets, keepTargets, resetTargets, type Strata, type Targets } from '../lib/field/store';
import { NODES, resetSim, wires, wiresAwake } from '../lib/field/sim';
import { EDGE, LOUPE_R, PANE_CLEAR, magnification, pick, resetLens, reveal } from '../lib/field/lens';
import { drawField } from '../lib/field';
import { BEDDING, HELD_LINE, drawStrata } from '../lib/field/strata';
import { APEX_TICK, DASH_PERIOD, RAMP_PX, ARC_SEGS, ghostStrokes, ghostsOf, resetGhosts } from '../lib/field/ghosts';
import { CARD, CARD_REACH, CARD_TOP, cardFor, hideCard, placeCard, showCard } from '../lib/field/card';
import { readingOf } from '../lib/field/clock';
import { LOUPE_W } from '../lib/field/lens';
import { DAY, NOW, lay, world } from './pass2-kit';

beforeEach(() => { resetSim(); resetTargets(); resetLens(); resetDraw(); resetGhosts(); hideCard(); });

const contract = readFileSync(new URL('../app.contract', import.meta.url), 'utf8');
// The loupe's card is one component (parts.contract `LoupeCard`), shared by every sheet with a loupe.
const card = (() => { const parts = readFileSync(new URL('../parts.contract', import.meta.url), 'utf8'); return parts.slice(parts.indexOf('component LoupeCard')); })();

/** A canvas that records its calls (name, the style then, the args). */
function recorder(dark = false) {
  const calls: { k: string; style: string; stroke: string; width: number; a: unknown[]; op: string }[] = [];
  const o: Record<string, unknown> = { fillStyle: '', strokeStyle: '', lineWidth: 1, globalAlpha: 1, globalCompositeOperation: 'source-over', font: '', letterSpacing: '0px' };
  const ctx: any = new Proxy(o, {
    get(target, k) {
      if (k in target) return target[k as string];
      if (k === 'createLinearGradient' || k === 'createRadialGradient') return () => ({ addColorStop() {} });
      if (k === 'measureText') return (s: string) => ({ width: s.length * 7 });
      return (...a: unknown[]) => { calls.push({ k: String(k), style: String(target.fillStyle), stroke: String(target.strokeStyle), width: Number(target.lineWidth), a, op: String(target.globalCompositeOperation) }); };
    },
    set(target, k, v) { if (k === 'fillStyle' && v === 'currentColor') v = dark ? '#eaf0f6' : '#131f2e'; target[k as string] = v; return true; },
  });
  return { ctx, calls };
}
/** Two sRGB colours' distance in OKLab. */
const oklabDistance = (a: string, b: string) => {
  const ab = (h: string) => { const [L, C, H] = oklchOf(h); return [L, C * Math.cos((H * Math.PI) / 180), C * Math.sin((H * Math.PI) / 180)]; };
  const x = ab(a), y = ab(b);
  return Math.hypot(x[0]! - y[0]!, x[1]! - y[1]!, x[2]! - y[2]!);
};
const frame = (time: number, cause = 'mount') => ({ time, mounted: 0, cause, causes: [cause], width: 1440, height: 238, pixelWidth: 1440, pixelHeight: 238, scale: 1 }) as any;

/** Grains resting in a row at the floor: kept beads, or held by the first mesh. */
function row(n: number, flags: (i: number) => number): Targets {
  const t = blankTargets(n);
  for (let i = 0; i < n; i++) { t.x[i] = 400 + i * 14; t.y[i] = 208; t.r[i] = 4; t.a[i] = 1; t.mass[i] = 1; t.f[i] = flags(i); }
  t.ids = Array.from({ length: n }, (_, i) => `g${i}`);
  t.width = 1440; t.height = 900; t.fieldY = 74; t.fieldH = 140; t.stageH = 238; t.beads = true;
  keepTargets(t);
  return t;
}

group('the floor is formwork, surveyed from the pan\'s edge and the floor line', () => {
  test('a tie hole every 14 px and a fiducial cross every fifth crossing, origin at the floor line, riding in the pan\'s ground', () => {
    const ground = contract.indexOf('testId="pan-ground"'), formwork = contract.indexOf('testId="formwork"');
    expect(ground).toBeGreaterThan(0);
    // The formwork is the pan's ground's own child, so it rides with the pan's edge.
    expect(formwork).toBeGreaterThan(ground);
    expect(contract.slice(ground, formwork)).not.toContain('\n                  view ');
    expect(contract).toContain('pattern id="ties" x=0 y=geo.fieldH width=14 height=14 patternUnits="userSpaceOnUse"');
    // Fiducials at x = 70k from the pan's edge and the floor line up, 70 apart: tiles offset half a panel, the cross at their middle.
    expect(contract).toContain('pattern id="fiducials" x=-35 y=(geo.fieldH - 35) width=70 height=70 patternUnits="userSpaceOnUse"');
    expect(contract).toContain('rect x=32 y=35 width=7 height=1');
    expect(contract).toContain('rect x=35 y=32 width=1 height=7');
    // Quiet: 1 px dots at no more than 0.12 by Day and 0.10 by Night; the crosses about 0.18; no joint lines.
    expect(contract).toContain('rect x=7 y=7 width=1 height=1 fill=(dark ? "var(--ink)" : "var(--shadow)") fill-opacity=(dark ? 0.1 : 0.12)');
    expect(contract).not.toContain('pattern id="joints"');
    // In the field only: from its top to the floor line, nothing under the pan's head or shares.
    expect(contract).toMatch(/svg position="absolute" top=geo\.fieldY left=0 width=geo\.width height=geo\.fieldH pointer-events="none" aria-hidden=true testId="formwork"/);
  });

  test('registration marks hold the stage\'s corners in the crop margin, 4 px clear of any box: none in the top-left, where the hopper\'s key stands', () => {
    const marks = /path d=`(M[^`]*)`\n\s+fill="none" stroke=\(dark \? "var\(--ink\.soft\)" : "var\(--ink\.mute\)"\)/.exec(contract);
    expect(marks).not.toBeNull();
    const starts = marks![1]!.match(/M[^MHV]*/g)!;
    expect(starts.length).toBe(3);
    // No arm near the top-left corner (the risen hopper key's box starts at 5.5, 6).
    expect(starts).not.toContain('M4.5 12');
    expect(marks![1]).not.toMatch(/M4\.5 (4\.5|12)[VH]/);
  });

  test('by Day the aggregate tooth; by Night the bath is clean; the texture stays for the journeys', () => {
    expect(contract).toContain('testId="texture"');
    expect(contract).toMatch(/if not dark\n\s+rect x=0 y=0 width="100%" height="100%" filter="url\(#fibre\)"/);
  });
});

group('each screen is a weir fin whose openings are its weave', () => {
  const area = (weave: number, gap: number) => {
    let a = 0;
    finOpenings(weave, gap, 0, 200, (xa, ya, xb, yb, xc, yc, xd, yd) => {
      // The shoelace area of the quad.
      a += Math.abs((xa * yb - xb * ya) + (xb * yc - xc * yb) + (xc * yd - xd * yc) + (xd * ya - xa * yd)) / 2;
    });
    return a;
  };
  test('every opening lies within the fin, under its solid head and over its solid footing, and a coarse fin is more open than a fine one', () => {
    expect(FIN_HEAD).toBe(4);
    expect(FIN_FOOT).toBe(4 + FIN_LIFT);
    for (const weave of Object.values(WEAVE)) {
      for (const gap of [3, 6, 12]) {
        finOpenings(weave, gap, 0, 200, (...p) => {
          for (let q = 0; q < 8; q += 2) { expect(p[q]!).toBeGreaterThanOrEqual(0); expect(p[q]!).toBeLessThanOrEqual(FIN_W); expect(p[q + 1]!).toBeGreaterThanOrEqual(FIN_HEAD); expect(p[q + 1]!).toBeLessThanOrEqual(200 - FIN_FOOT); }
        });
      }
      if (weave === WEAVE.bar) continue; // one gate, whatever it holds
      expect(area(weave, 12)).toBeGreaterThan(area(weave, 3));
    }
  });

  test('a bar screen is tied across, closer the finer: two bar screens differ in rhythm, not only in slot width', () => {
    const rows = (gap: number) => { const tops = new Set<number>(); finOpenings(WEAVE.facet, gap, 0, 200, () => {}, (_x0, y0) => { tops.add(y0); }); return [...tops].sort((a, b) => a - b); };
    const coarse = rows(12), medium = rows(6), fine = rows(3);
    expect(coarse.length).toBeGreaterThanOrEqual(2);
    expect(medium.length).toBeGreaterThan(coarse.length);
    expect(fine.length).toBeGreaterThan(medium.length);
    expect(coarse[1]! - coarse[0]!).toBe(BAR_TIES * 12);
    expect(fine[1]! - fine[0]!).toBe(BAR_TIES * 3);
  });

  function screens(dark: boolean) {
    const t = row(4, () => FIELD);
    t.screens = [
      { key: 'a', x: 100, weave: WEAVE.time, spacing: 6, negate: false, draft: false, empty: false },
      { key: ' slot', x: 200, weave: WEAVE.words, spacing: 12, negate: false, draft: false, empty: true },
    ];
    keepTargets(t);
    const { ctx, calls } = recorder(dark);
    drawField('fieldStill', [t.seq, true], recorder(dark).ctx, frame(0));
    drawField('fieldFly', [t.seq, true, -1, -1, false, -1, '', '', -1, ''], ctx, frame(0));
    return { calls, P: paint(dark) };
  }
  test('by Day a built fin casts its slatted shadow (FIN_LIFT px down-right, beside it, broken where it is open, to the floor line); by Night nothing casts', () => {
    const day = screens(false), night = screens(true);
    const ink = (P: ReturnType<typeof paint>) => `rgba(${parseInt(P.t.shadow.slice(1, 3), 16)}, `;
    const runs = day.calls.filter((k) => k.k === 'fillRect' && k.style.startsWith(ink(day.P)));
    // A ladder of pitch 6: a run between each pair of openings, all in the band beside the fin, none under the floor.
    expect(runs.length).toBeGreaterThan(20);
    for (const r of runs) {
      expect(r.a[0] as number).toBeGreaterThanOrEqual(100 + FIN_W);
      expect((r.a[0] as number) + (r.a[2] as number)).toBeLessThanOrEqual(100 + FIN_W + FIN_LIFT + 1e-6);
      expect((r.a[1] as number) + (r.a[3] as number)).toBeLessThanOrEqual(74 + 140 + 1e-6);
      expect(r.a[1] as number).toBeGreaterThanOrEqual(FIN_LIFT);
    }
    // Broken: the runs leave gaps (light through the openings).
    const covered = runs.reduce((h, r) => h + (r.a[2] as number) * (r.a[3] as number), 0);
    expect(covered).toBeLessThan(0.8 * FIN_LIFT * (74 + 140 - FIN_LIFT));
    expect(covered).toBeGreaterThan(0.2 * FIN_LIFT * (74 + 140 - FIN_LIFT));
    // Closed ends: under the head and over the floor line the cast is solid across the band, so it meets the fin's foot.
    const shaded = (x: number, y: number) => runs.some((r) => x >= (r.a[0] as number) - 1e-6 && x <= (r.a[0] as number) + (r.a[2] as number) + 1e-6 && y >= (r.a[1] as number) - 1e-6 && y <= (r.a[1] as number) + (r.a[3] as number) + 1e-6);
    const floor = 74 + 140;
    for (let x = 100 + FIN_W + 0.25; x < 100 + FIN_W + FIN_LIFT; x += 0.5) {
      for (let y = FIN_LIFT + 0.25; y < FIN_LIFT + FIN_HEAD; y += 0.5) expect([x, y, shaded(x, y)]).toEqual([x, y, true]);
      for (let y = floor - FIN_HEAD + 0.25; y < floor; y += 0.5) expect([x, y, shaded(x, y)]).toEqual([x, y, true]);
    }
    expect(night.calls.filter((k) => k.k === 'fillRect' && k.style.startsWith(ink(night.P))).length).toBe(0);
    expect(FIN_LIFT).toBe(4);
  });
  test('a built fin stands on a footing with a datum under it; the empty slot (not yet built) has neither', () => {
    const day = screens(false);
    const feet = day.calls.filter((k) => k.k === 'fillRect' && k.a[2] === FIN_W + 2 * DATUM.foot && k.a[3] === DATUM.plate);
    expect(feet.length).toBe(1);
    expect(feet[0]!.a[0]).toBe(100 - DATUM.foot);
  });
  test('by Night the pan\'s gate is pyrite, and lit (added light)', () => {
    const night = screens(true);
    expect(night.calls.some((k) => k.k === 'stroke' && k.op === 'lighter' && k.stroke.startsWith('rgba(244, 190, 66'))).toBe(true);
  });
});

group('one sun on the grains', () => {
  test('a resting grain casts 1 px; in flight it is lifted, 1 px more a LIFT_PX still to go, to LIFT_STEPS more', () => {
    expect(castOffset(0)).toBe(1);
    expect(castOffset(LIFT_PX - 1)).toBe(1);
    expect(castOffset(LIFT_PX)).toBe(2);
    expect(castOffset(10_000)).toBe(1 + LIFT_STEPS);
    for (let d = 0; d < 400; d += 7) expect(castOffset(d + 7)).toBeGreaterThanOrEqual(castOffset(d));
  });

  function still(t: Targets, dark: boolean) {
    const { ctx, calls } = recorder(dark);
    drawField('fieldStill', [t.seq, true], ctx, frame(0));
    return calls;
  }
  test('by Day every kept bead casts in `shadow` at a low alpha, laid before any stone; held dust casts nothing', () => {
    const P = paint(false);
    expect(P.cast).toBe(`rgba(19, 31, 46, ${CAST_ALPHA})`);
    expect(CAST_ALPHA).toBeLessThan(0.5);
    const kept = still(row(6, (i) => FIELD | (i === 2 ? DIAMOND : 0) | (i === 4 ? HOLLOW : 0)), false);
    const casts = kept.filter((k) => (k.k === 'fill' && k.style === P.cast) || (k.k === 'stroke' && k.stroke === P.cast));
    // Filled beads and diamonds in one path, the hollow one stroked.
    expect(casts.length).toBe(2);
    const firstStone = kept.findIndex((k) => k.k === 'fill' && k.style !== P.cast);
    expect(kept.findIndex((k) => k.k === 'fill' && k.style === P.cast)).toBeLessThan(firstStone);
    // Offset down-right by 1 px: the shadow's arcs are centred at (x + 1, y + 1).
    const arcs = kept.filter((k) => k.k === 'arc').map((k) => [k.a[0], k.a[1]]);
    expect(arcs).toContainEqual([401, 209]);
    resetTargets(); resetDraw();
    const held = still(row(6, () => FIELD | HELD), false);
    expect(held.some((k) => (k.k === 'fill' && k.style === P.cast) || (k.k === 'stroke' && k.stroke === P.cast))).toBe(false);
  });
  test('by Night nothing casts', () => {
    expect(paint(true).cast).toBe('');
    const calls = still(row(6, () => FIELD), true);
    expect(calls.some((k) => k.style.startsWith('rgba(4, 8, 16') || k.stroke.startsWith('rgba(4, 8, 16'))).toBe(false);
  });

  test('held is a flat body, the lab in the line: by Night the paper (one tone for every lab) with a 1 px rim in its ore; by Day the ore itself', () => {
    // The paper is the chalk at PAPER_ALPHA over the bays' ground: lighter than the bath, of almost no chroma.
    expect(PAPER).toBe(`#${[1, 3, 5].map((k) => Math.round(0.16 * parseInt(DARK.ink.slice(k, k + 2), 16) + 0.84 * parseInt(DARK.sunk.slice(k, k + 2), 16)).toString(16).padStart(2, '0')).join('')}`);
    expect(PAPER_ALPHA).toBe(0.16);
    const [L, C] = oklchOf(PAPER);
    expect(L).toBeGreaterThan(oklchOf(DARK.sunk)[0] + 0.1);
    expect(C).toBeLessThan(0.03);
    const N = paint(true), D = paint(false);
    // One body for every lab; the rims and the hollow beads' strokes are the ores, which are what tell the labs apart.
    expect(new Set(N.held.fills.filter((_, k) => k % ALPHAS === ALPHAS - 1)).size).toBe(1);
    expect(N.held.fills[ALPHAS - 1]).toBe(withAlpha(PAPER, 1));
    expect(N.held.ore).toEqual(ORES.map((o) => DARK[o]));
    expect(N.held.rims).toEqual(N.fills);
    expect(N.held.rimW).toBe(1);
    for (let a = 0; a < ORES.length; a++) for (let b = a + 1; b < ORES.length; b++) expect(oklabDistance(N.held.ore[a]!, N.held.ore[b]!)).toBeGreaterThanOrEqual(0.1);
    // Day's held paint is the ores themselves (matte, but their own).
    expect(D.held.ore).toEqual(D.ore);
    expect(D.held.fills).toEqual(D.fills);
    expect(N.ore[0]).toBe(DARK['ore.clay']);
    // Nothing is shifted toward the bath's blue any more: the paper is the chalk itself, laid thin.
    expect(readFileSync(new URL('../lib/field/palette.ts', import.meta.url), 'utf8')).not.toMatch(/COOL_H|paleOf|PALE_DARK/);
  });

  test('by Night a held bead is drawn in the paper with a 1 px rim of its ore, and a kept one in its ore', () => {
    const held = still(row(3, () => FIELD | HELD), true), kept = (resetTargets(), resetDraw(), still(row(3, () => FIELD), true));
    const P = paint(true);
    expect(held.some((k) => k.k === 'fill' && k.style === P.held.fills[7])).toBe(true);
    expect(held.some((k) => k.k === 'fill' && k.style === P.fills[7])).toBe(false);
    expect(held.some((k) => k.k === 'stroke' && k.stroke === P.fills[7] && k.width === 1)).toBe(true);
    expect(kept.some((k) => k.k === 'fill' && k.style === P.fills[7])).toBe(true);
  });

  test('no stone carries a glint, in either scheme: the lit ore is the fill itself', () => {
    for (const dark of [false, true]) {
      resetTargets(); resetDraw();
      const calls = still(row(6, () => FIELD | JEWEL), dark);
      // A glint was a 1x1 fillRect in plaster white or chalk.
      expect(calls.filter((k) => k.k === 'fillRect' && k.a[2] === 1 && k.a[3] === 1).length).toBe(0);
    }
    expect('glint' in paint(true)).toBe(false);
  });

  test('only what is kept emits: a bay\'s crest jewels do not glow, the heaviest kept do', () => {
    const t = row(4, (i) => (i < 2 ? FIELD | JEWEL | HELD : FIELD));
    t.glow = Int32Array.from([0, 2]);
    keepTargets(t);
    const calls = still(t, true);
    // One halo (a radial fill, added light) for the kept stone; none for the held jewel.
    const halos = calls.filter((k) => k.k === 'arc' && k.op === 'lighter');
    expect(halos.length).toBe(1);
    expect(halos[0]!.a[0]).toBe(t.x[2]);
  });

  const body = (bay: number): Strata => {
    const n = 40, L = 2, tops = new Float32Array(L * n);
    for (let l = 0; l < L; l++) for (let k = 0; k < n; k++) tops[l * n + k] = (l + 1) * 14 * Math.sin((Math.PI * (k + 0.5)) / n);
    return { key: bay >= 0 ? 'bay:q' : 'pan', side: 0, base: 200, s0: 10, ds: 2, n, layers: L, ore: Uint8Array.from([0, 1]), tops, alpha: 1, bay, ground: bay >= 0 ? 1 : 0 };
  };
  test('the horizon (kept) casts its hard under-edge by Day, offset 1 px; a bay\'s sediment (held) does not, and has no sheen', () => {
    const draw = (bay: number, dark: boolean) => { const r = recorder(dark); drawStrata(r.ctx, paint(dark), body(bay), 1); return r.calls; };
    const P = paint(false);
    const pan = draw(-1, false), bay = draw(0, false);
    expect(pan.some((k) => k.k === 'fill' && k.style === P.cast)).toBe(true);
    expect(pan.some((k) => k.k === 'translate' && k.a[0] === 1 && k.a[1] === 1)).toBe(true);
    expect(bay.some((k) => k.k === 'fill' && k.style === P.cast)).toBe(false);
    // The sheen is the pan's 0.75 px lip; a bay's crest has none.
    expect(pan.filter((k) => k.k === 'stroke' && k.width === 0.75).length).toBeGreaterThan(0);
    expect(bay.filter((k) => k.k === 'stroke' && k.width === 0.75).length).toBe(0);
  });
  test('a bay\'s band is one flat fill in both schemes (its ore by Day, the paper by Night); the pan\'s horizon keeps its ramp', () => {
    const rgb = (h: string) => `rgb(${[1, 3, 5].map((k) => parseInt(h.slice(k, k + 2), 16)).join(', ')})`;
    const fills = (bay: number, dark: boolean) => { const r = recorder(dark); drawStrata(r.ctx, paint(dark), body(bay), 1); return r.calls.filter((k) => k.k === 'fill').map((k) => k.style); };
    // By Day each band is its lab's ore, flat: no gradient.
    expect(new Set(fills(0, false))).toEqual(new Set([rgb(LIGHT['ore.clay']), rgb(LIGHT['ore.jade'])]));
    // By Night every band is the paper, the same for every lab.
    expect(new Set(fills(0, true))).toEqual(new Set([rgb(PAPER)]));
    // The kept horizon keeps its ramp (a gradient a band).
    for (const dark of [false, true]) expect(fills(-1, dark).some((s) => s === '[object Object]')).toBe(true);
  });

  test('by Night a bay\'s lab is in its lines: each band\'s crest and contact 1 px in its ore, no light added, no chalk bedding over them', () => {
    const r = recorder(true);
    drawStrata(r.ctx, paint(true), body(0), 1);
    const ore = (o: string) => `rgba(${[1, 3, 5].map((k) => parseInt(DARK[o as 'ore.clay'].slice(k, k + 2), 16)).join(', ')}, `;
    const strokes = r.calls.filter((k) => k.k === 'stroke');
    // The crest in both bands' ores (each where its band is the top one), 1 px.
    for (const o of ['ore.clay', 'ore.jade']) expect(strokes.some((k) => k.stroke === `${ore(o)}${HELD_LINE.crest})` && k.width === HELD_LINE.width)).toBe(true);
    // The lower band's contact with the band above, its ore, clipped to its inside (twice as wide as it shows).
    expect(strokes.some((k) => k.stroke === `${ore('ore.clay')}${HELD_LINE.contact})` && k.width === 2 * HELD_LINE.width)).toBe(true);
    expect(strokes.some((k) => k.op === 'lighter')).toBe(false);
    expect(strokes.some((k) => k.width === BEDDING.width)).toBe(false);
  });

  test('by Night the horizon\'s crest is drawn again in chalk; a bay\'s crest adds no light', () => {
    const draw = (bay: number) => { const r = recorder(true); drawStrata(r.ctx, paint(true), body(bay), 1); return r.calls; };
    const pan = draw(-1), bay = draw(0);
    expect(pan.some((k) => k.k === 'stroke' && k.stroke.startsWith('rgba(234, 240, 246'))).toBe(true);
    expect(bay.some((k) => k.k === 'stroke' && k.op === 'lighter')).toBe(false);
    expect(pan.some((k) => k.k === 'stroke' && k.op === 'lighter')).toBe(true);
  });
});

group('drafted lines', () => {
  test('ghost arcs are dashed construction lines: past the ramp every piece is whole dash periods, so the dash runs on', () => {
    const items = world(300, { every: DAY / 4 });
    const band = items.map((_, i) => (i % 3 === 0 ? 0 : 1));
    const { t } = lay(items, { committed: 1, band, stack: 'm0' });
    const g = ghostsOf(t, 0);
    expect(g.n).toBeGreaterThan(20);
    const s = ghostStrokes(t, g, 4, false);
    let checked = 0;
    for (let q = 0; q < g.n; q++) {
      let total = 0;
      const lens: number[] = [];
      for (let k = 0; k < ARC_SEGS; k++) {
        const o = (q * ARC_SEGS + k) * 8, l = Math.hypot(s.seg[o + 6]! - s.seg[o]!, s.seg[o + 7]! - s.seg[o + 1]!);
        lens.push(l); total += l;
      }
      if (total < 3 * RAMP_PX || g.cut[q] !== Infinity) continue;
      // Pieces between the ramp and the last are a chord of whole periods (a chord is a little shorter than its arc).
      for (let k = 6; k < ARC_SEGS - 1; k++) {
        if (lens[k]! < 0.5) continue;
        const periods = lens[k]! / DASH_PERIOD;
        expect(Math.abs(periods - Math.round(periods)) < 0.35 || lens[k]! > 3 * DASH_PERIOD).toBe(true);
      }
      checked++;
    }
    expect(checked).toBeGreaterThan(5);
  });

  test('each arc that rises is ticked at its apex, its highest point, and only there', () => {
    const items = world(300, { every: DAY / 4 });
    const band = items.map((_, i) => (i % 3 === 0 ? 0 : 1));
    const { t } = lay(items, { committed: 1, band, stack: 'm0' });
    const g = ghostsOf(t, 0), s = ghostStrokes(t, g, 4, false);
    let ticks = 0;
    for (let q = 0; q < g.n; q++) {
      const ax = s.apex[q * 2]!, ay = s.apex[q * 2 + 1]!;
      if (Number.isNaN(ax)) continue;
      ticks++;
      const o = q * 8, a = g.arc;
      for (let u = 0; u <= 1; u += 1 / 32) {
        const v = 1 - u, y = v * v * v * a[o + 1]! + 3 * v * v * u * a[o + 3]! + 3 * v * u * u * a[o + 5]! + u * u * u * a[o + 7]!;
        expect(y).toBeGreaterThanOrEqual(ay - 0.6);
      }
      expect(ay).toBeLessThan(Math.min(a[o + 1]!, a[o + 7]!));
    }
    expect(ticks).toBeGreaterThan(g.n / 2);
    expect(APEX_TICK).toBeGreaterThanOrEqual(3);
  });

  test('the ruler is graduated from the same periods the names are placed on; a year begins with the longest', () => {
    // A clock across the turn of a year, by month.
    const items = world(400, { every: DAY });
    const { table, t } = lay(items);
    const k = t.clock!;
    expect(k.marks!.length).toBeGreaterThan(6);
    const named = table.bins.filter((b) => b.label !== '' && b.x > k.x0 + 0.5).map((b) => b.x);
    const markedNamed = Array.from(k.marks!).filter((_, j) => k.markKind![j] !== 0);
    for (const x of named) expect(markedNamed.some((m) => Math.abs(m - x) < 1e-3)).toBe(true);
    const years = Array.from(k.markKind!).filter((v) => v === MARK_YEAR).length;
    expect(years).toBeGreaterThanOrEqual(1);
    // The year's graduation is where a period of a new year starts.
    const j = Array.from(k.markKind!).indexOf(MARK_YEAR), bin = table.bins.find((b) => Math.abs(b.x - k.marks![j]!) < 1e-3);
    expect(bin!.token.slice(3, 7)).not.toBe(table.bins[table.bins.indexOf(bin!) - 1]!.token.slice(3, 7));
    expect(MARK_NAMED).toBe(1);
  });

  test('with nothing kept the ruler draws no dates: a plain floor line and its ticks', () => {
    // The view names no period on a time ruler while nothing is kept...
    expect(contract).toContain('for b in (sieve.kept > 0 or (arrange != "when" and arrange != "plate") ? sieve.bins : []) key=b.token');
    // ...and the canvas lays no named or year graduation, only the minor ticks.
    const items = world(200, { every: DAY });
    const graduations = (band: number) => {
      resetTargets(); resetDraw(); resetSim();
      const { t } = lay(items, { committed: 1, band: items.map(() => band), stack: 'm0' });
      const { ctx, calls } = recorder(false);
      drawField('fieldStill', [t.seq, true], ctx, frame(0));
      const P = paint(false);
      return { kept: t.kept, long: calls.filter((k) => k.k === 'stroke' && (k.stroke === P.t['ink.mute'] || k.stroke === P.t['ink.soft'])).length, minor: calls.filter((k) => k.k === 'stroke' && k.stroke === P.t['ink.faint']).length };
    };
    const none = graduations(0), all = graduations(1);
    expect(none.kept).toBe(0);
    expect(none.long).toBe(0);
    expect(none.minor).toBeGreaterThan(0);
    expect(all.kept).toBe(200);
    expect(all.long).toBeGreaterThan(0);
  });

  test('the plate\'s graticule lies on its decades: one dashed line at each decade\'s own y, the y its label stands on, and none at the unpriced gutter', () => {
    for (const n of [60, 300]) {
      resetTargets(); resetDraw(); resetSim();
      const items = world(n, { every: DAY, nullEvery: 7 });
      const { table, t } = lay(items, { arrange: 'plate' });
      const { ctx, calls } = recorder(false);
      drawField('fieldStill', [t.seq, true], ctx, frame(0));
      const at = calls.findIndex((c) => c.k === 'setLineDash' && JSON.stringify(c.a[0]) === '[2,4]');
      expect(at).toBeGreaterThanOrEqual(0);
      const end = calls.findIndex((c, j) => j > at && c.k === 'stroke');
      const lines = calls.slice(at, end).filter((c) => c.k === 'moveTo');
      const priced = table.decades.filter((d) => d.token !== '');
      expect(priced.length).toBeGreaterThanOrEqual(3);
      // The labels' own ys, a half pixel in so the 1 px line is crisp; the same numbers the plate's scale keeps.
      expect(lines.map((c) => c.a[1])).toEqual(priced.map((d) => d.y + 0.5));
      expect(t.plate!.decades).toEqual(priced.map((d) => d.y));
      const gutter = table.decades.find((d) => d.token === '')!;
      expect(lines.map((c) => c.a[1])).not.toContain(gutter.y + 0.5);
      // Across the clock, as before: the same dash, ink and weight.
      for (const c of lines) expect(c.a[0]).toBe(t.clock!.x0);
      expect(calls[end]!.stroke).toBe(paint(false).t.line);
      expect(calls[end]!.width).toBe(1);
      expect(calls.findIndex((c, j) => j > end && c.k === 'setLineDash')).toBe(end + 1);
    }
  });

  test('the wide list\'s `N more` is grouped above 9,999, as every count is (T10)', () => {
    expect(contract).not.toContain('text `${sieve.more} more`');
    expect(contract.match(/text `\$\{grouped\(sieve\.more\)\} more`/g)?.length).toBe(3);
  });

  test('the period names stand right of their graduation on the clock', () => {
    expect(contract).toContain('padding-left=(arrange == "when" or arrange == "plate" ? 4 : 0)');
  });
});

group('the loupe: its card, its reticle, its crosshair', () => {
  test('the card stands at the stage\'s top, inside the field\'s edges, beside the grain and never over it', () => {
    for (const lx of [0, 300, 900]) {
      for (let gx = lx + 30; gx < lx + LOUPE_W - 30; gx += 37) {
        for (const gy of [80, 120, 170, 210]) {
          const p = placeCard(gx, gy, CARD.max, 110, lx, 336, 1412);
          expect(p.y).toBe(CARD_TOP);
          expect(p.x).toBeGreaterThanOrEqual(336);
          expect(p.x + p.w).toBeLessThanOrEqual(1412);
          // The grain is clear of it: beside it, or below its foot.
          const beside = gx < p.x - CARD_REACH.min / 2 + 1 || gx > p.x + p.w + CARD_REACH.min / 2 - 1;
          const below = gy >= CARD_TOP + 110 + CARD_REACH.min / 2;
          if (gx > 336 + CARD.max + CARD_REACH.max && gx < 1412 - CARD.max - CARD_REACH.max) expect(beside || below).toBe(true);
          // Its corner is one of the card's, the nearest of them.
          expect([p.x, p.x + p.w]).toContain(p.cornerX);
          expect([CARD_TOP, CARD_TOP + 110]).toContain(p.cornerY);
          // Away from the field's ends, the leader's corner lies on the loupe's canvas.
          if (p.x > 336 && p.x + p.w < 1412) { expect(p.cornerX).toBeGreaterThanOrEqual(lx); expect(p.cornerX).toBeLessThanOrEqual(lx + LOUPE_W); }
        }
      }
    }
  });

  test('a grain well below the card\'s foot is reached by a 45° leader', () => {
    const p = placeCard(700, 200, 288, 100, 600, 336, 1412);
    expect(Math.abs(p.cornerX - 700)).toBe(200 - (CARD_TOP + 100));
    expect(p.cornerY).toBe(CARD_TOP + 100);
  });

  test('the crosshair\'s reading is the start to the minute in the viewer\'s calendar, stamped', () => {
    const k = { x0: 0, x1: 1000, y0: 0, y1: 100, t0: 0, t1: 1, offset: 60, minor: 60_000, days: false, ticks: new Float32Array(0) };
    expect(readingOf(k, Date.parse('2026-02-13T13:06:00Z'))).toBe('13 FEB 26 14:06');
    expect(readingOf(k, Date.parse('2025-12-31T23:30:00Z'))).toBe('1 JAN 26 00:30');
  });

  test('the loupe draws the reticle round the hovered grain, a leader to the card the source placed, and the crosshair\'s reading', () => {
    const { t } = lay(world(120, { every: DAY / 2 }));
    // A kept grain of the pan, the pointer on it.
    const i = Array.from({ length: t.n }, (_, k) => k).find((k) => (t.f[k]! & FIELD) !== 0 && t.x[k]! > 400)!;
    const gx = t.x[i]!, gy = t.y[i]!, lx = Math.max(0, Math.floor(gx) - LOUPE_W / 2);
    const { ctx, calls } = recorder(false);
    drawField('fieldStill', [t.seq, true], recorder(false).ctx, frame(0));
    showCard(t.seq, i, { x: gx + 60, y: CARD_TOP, w: 288, h: 100, cornerX: gx + 60, cornerY: CARD_TOP + 100 });
    drawField('fieldLoupe', [t.seq, true, gx, gy, lx, '', '', false], ctx, frame(0));
    expect(cardFor(t.seq, i)).not.toBeNull();
    const ring = calls.find((k) => k.k === 'arc' && k.a[2] === RETICLE.r);
    expect(ring).toBeDefined();
    expect(ring!.a[0] as number).toBeCloseTo(gx, 3);
    expect(ring!.a[1] as number).toBeCloseTo(gy, 3);
    expect(ring!.width).toBe(RETICLE.width);
    // The leader ends at the card's corner.
    expect(calls.some((k) => k.k === 'lineTo' && Math.abs((k.a[0] as number) - (gx + 60)) < 1e-3 && k.a[1] === CARD_TOP + 100)).toBe(true);
    // Four reticle ticks round the grain at RETICLE.r + RETICLE.gap.
    const a = RETICLE.r + RETICLE.gap;
    for (const [x, y] of [[gx, gy - a], [gx + a, gy], [gx, gy + a], [gx - a, gy]] as const) {
      expect(calls.some((k) => k.k === 'moveTo' && Math.abs((k.a[0] as number) - x) < 1e-3 && Math.abs((k.a[1] as number) - y) < 1e-3)).toBe(true);
    }
    // The crosshair's reading, stamped at the ruler: the grain's start to the minute.
    expect(calls.some((k) => k.k === 'fillText' && k.a[0] === readingOf(t.clock!, t.at[i]!))).toBe(true);
  });

  test('a card never stands without its ring: while the fins still bow after the grains land, the loupe rings the grain the card is of, and asks to draw again until they rest', () => {
    const { t } = lay(world(120, { every: DAY / 2 }));
    const i = Array.from({ length: t.n }, (_, k) => k).find((k) => (t.f[k]! & FIELD) !== 0 && t.x[k]! > 400)!;
    const gx = t.x[i]!, gy = t.y[i]!, lx = Math.max(0, Math.floor(gx) - LOUPE_W / 2);
    drawField('fieldStill', [t.seq, true], recorder(false).ctx, frame(0));
    // The grains have landed (none awake), and a fin still rides to its place: the card's source answers now.
    wires.set('bowing', { key: 'bowing', x: 0, v: 0, tx: 300, d: new Float32Array(NODES), dv: new Float32Array(NODES), screen: { key: 'bowing', x: 300, weave: WEAVE.time, spacing: 6, negate: false, draft: false, empty: false }, seen: -1 });
    expect(wiresAwake()).toBe(true);
    const { ctx, calls } = recorder(false);
    const again = drawField('fieldLoupe', [t.seq, false, gx, gy, lx, '', '', false], ctx, frame(16));
    expect(calls.some((k) => k.k === 'arc' && k.a[2] === RETICLE.r && Math.abs((k.a[0] as number) - gx) < 1e-3)).toBe(true);
    // Its glass opens once the fins rest: until then the loupe asks for frames.
    expect(again).toBe(true);
  });

  test('over the pan\'s band the loupe finds a grain of the pan, never one a bay holds', () => {
    const items = world(300, { every: DAY / 4 });
    const { t } = lay(items, { committed: 1, band: items.map((_, k) => (k % 3 === 0 ? 0 : 1)), stack: 'm0' });
    const k = t.clock!;
    // A bay's crest jewel within the loupe's reach of the field's left edge, as the old rule would have found.
    const jewels = Array.from({ length: t.n }, (_, q) => q).filter((q) => (t.f[q]! & (HELD | JEWEL)) === (HELD | JEWEL) && !(t.f[q]! & MERGED));
    expect(jewels.some((q) => k.x0 - t.x[q]! < LOUPE_R)).toBe(true);
    let found = 0;
    for (let x = k.x0 - 6; x < k.x0 + 60; x += 3) {
      for (let y = t.fieldY; y <= t.fieldY + t.fieldH; y += 4) {
        resetLens();
        const q = pick(t, x, y);
        if (q < 0) continue;
        found++;
        expect(t.f[q]! & FIELD).toBe(FIELD);
      }
    }
    expect(found).toBeGreaterThan(0);
  });

  test('the dense pan\'s pane is clamped to the pan\'s own span: near either end it never crosses the gate, and the pick reads the same pane', () => {
    const t = lay(world(6000, { every: DAY / 100 })).t, k = t.clock!, m = magnification(t);
    expect(t.horizon).toBe(true);
    for (const fx of [k.x0 - EDGE, k.x0, k.x0 + 20, k.x0 + LOUPE_R - 1, k.x1 - 20, k.x1 + EDGE]) {
      resetLens();
      const r = reveal(t, fx, m);
      expect(r.x0).toBeGreaterThanOrEqual(k.x0 - EDGE);
      expect(r.x1).toBeLessThanOrEqual(k.x1 + EDGE);
      for (let q = 0; q < r.n; q++) { expect(r.x[q]!).toBeGreaterThanOrEqual(r.x0); expect(r.x[q]!).toBeLessThanOrEqual(r.x1); }
    }
    // The pane is drawn on that span: its ground and its frame start at the clamped edge.
    const fx = k.x0 + 20;
    drawField('fieldStill', [t.seq, true], recorder(false).ctx, frame(0));
    const { ctx, calls } = recorder(false);
    drawField('fieldLoupe', [t.seq, true, fx, t.fieldY + t.fieldH - 10, 0, '', '', false], ctx, frame(0));
    const pane = calls.find((c) => c.k === 'fillRect' && c.style === paint(false).t.page);
    expect(pane).toBeDefined();
    expect(pane!.a[0]).toBe(k.x0 - EDGE);
  });

  test('the dense pane\'s edge never runs through the target ring: a ringed bead stands at least the ring\'s radius and 4 px (and the reach of its ticks) in from either edge', () => {
    expect(PANE_CLEAR).toBeGreaterThanOrEqual(RETICLE.r + 4);
    expect(PANE_CLEAR).toBeGreaterThan(RETICLE.r + RETICLE.gap + RETICLE.tick);
    const t = lay(world(6000, { every: DAY / 100 })).t, k = t.clock!, m = magnification(t);
    expect(t.horizon).toBe(true);
    let ringed = 0, edged = 0;
    // Across the band, the clamped ends (the gate, the far end) included, low and high.
    for (let px = k.x0 - EDGE; px <= k.x1 + EDGE; px += 7) {
      for (const py of [t.fieldY + t.fieldH - 4, t.fieldY + t.fieldH * 0.6]) {
        resetLens();
        const hot = pick(t, px, py), r = reveal(t, px, m);
        if (hot < 0) continue;
        let x = NaN;
        for (let q = 0; q < r.n; q++) if (r.i[q] === hot) x = r.x[q]!;
        expect(Number.isNaN(x)).toBe(false);
        expect([px, x - r.x0 >= RETICLE.r + 4, r.x1 - x >= RETICLE.r + 4]).toEqual([px, true, true]);
        ringed++;
        for (let q = 0; q < r.n; q++) if (r.x[q]! < r.x0 + PANE_CLEAR || r.x[q]! > r.x1 - PANE_CLEAR) { edged++; break; }
      }
    }
    // It rings beads everywhere, and the strips it leaves alone do hold beads (so the rule is exercised).
    expect(ringed).toBeGreaterThan(200);
    expect(edged).toBeGreaterThan(50);
  });

  test('the reading stands on the floor\'s own ground, 2 px clear all round, under the ruler\'s minor graduations; a name it touches is hidden whole', () => {
    expect(READING.clear).toBe(2);
    // The ground starts under the minor graduations, so they stay whole along the ruler.
    expect(READING.top - READING.clear).toBeGreaterThan(RULE.minor);
    const { t } = lay(world(120, { every: DAY / 2 }));
    const names = t.clock!.names!;
    expect(names.length).toBeGreaterThan(6);
    for (let i = 0; i < t.n; i++) {
      if (!((t.f[i]! & FIELD) !== 0)) continue;
      const lx = Math.max(0, Math.floor(t.x[i]!) - LOUPE_W / 2);
      const at = readingAt(t, i, lx), [k0, k1] = groundOfReading(t, i, lx);
      // At least the tag and its clearance; every name is either wholly under the ground or wholly clear of the tag's.
      expect(k0).toBeLessThanOrEqual(at.left - READING.clear);
      expect(k1).toBeGreaterThanOrEqual(at.left + at.w + READING.clear);
      for (let j = 0; j < names.length; j += 2) {
        const n0 = names[j]! + RULE.inset, n1 = n0 + names[j + 1]!;
        const touches = n1 > at.left - READING.clear && n0 < at.left + at.w + READING.clear;
        if (touches) { expect(k0).toBeLessThan(n0); expect(k1).toBeGreaterThan(n1); }
      }
      // The tag stays on the loupe's canvas.
      expect(at.left).toBeGreaterThanOrEqual(lx);
      expect(at.left + at.w).toBeLessThanOrEqual(lx + LOUPE_W);
    }
    // The canvas lays the ground, in the floor's tone, before the ring (so the ring and the hairline draw over it).
    const i = Array.from({ length: t.n }, (_, q) => q).find((q) => (t.f[q]! & FIELD) !== 0 && t.x[q]! > 400)!;
    const gx = t.x[i]!, gy = t.y[i]!, lx = Math.max(0, Math.floor(gx) - LOUPE_W / 2);
    const { ctx, calls } = recorder(false);
    drawField('fieldLoupe', [t.seq, true, gx, gy, lx, '', '', false], ctx, frame(0));
    const at = readingAt(t, i, lx), [k0, k1] = groundOfReading(t, i, lx);
    const ground = calls.findIndex((c) => c.k === 'fillRect' && c.style === floorOf(false) && c.a[0] === k0 && c.a[1] === at.top - 2 && c.a[2] === k1 - k0 && c.a[3] === at.h + 4);
    expect(ground).toBeGreaterThanOrEqual(0);
    expect(ground).toBeLessThan(calls.findIndex((c) => c.k === 'arc' && c.a[2] === RETICLE.r));
    // A pointer move restyles nothing in the view for it: the ruler's names are never hidden there.
    expect(contract).not.toMatch(/testId=`bin-\$\{b\.token\}`[^\n]*visibility|visibility[^\n]*\n[^\n]*testId=`bin-/);
  });

  test('the floor a canvas stands in for is the bath by Night and the concrete at its aggregate\'s mean by Day', () => {
    expect(floorOf(true)).toBe(DARK.page);
    expect(paint(false).floor).toBe(floorOf(false));
    // The aggregate is the contract's texture filter, exactly.
    const [r, g, b] = AGGREGATE.rgb;
    expect(contract).toContain(`values="0 0 0 0 ${r}  0 0 0 0 ${g}  0 0 0 0 ${b}  0 0 0 ${AGGREGATE.gain} ${AGGREGATE.bias}"`);
    expect(contract).toMatch(new RegExp(`filter="url\\(#fibre\\)" mix-blend-mode="multiply" opacity=${AGGREGATE.opacity}`));
    // A few levels under the plain concrete, never lighter, the same cool cast.
    const [L0] = oklchOf(LIGHT.page), [L1] = oklchOf(floorOf(false));
    expect(L0 - L1).toBeGreaterThan(0.01);
    expect(L0 - L1).toBeLessThan(0.03);
  });

  test('on the plate the cost reading stands on the floor\'s ground, 2 px clear, and the scale\'s label it lands on is hidden', () => {
    expect(contract).toContain('row padding=2 background-color=(dark ? "page" : "color-mix(in srgb, var(--page) 96%, var(--shadow))") flex="none"\n                            text lens.cost class=Stamp');
    expect(contract).toContain('derive costAt = lens.cross and arrange == "plate" ? lens.y : -1000');
    // Both the decades and the unpriced gutter give way, 17 px either side (the tag's 8 and its 2 of ground, the label's 7).
    expect(contract.match(/visibility=\(max\(d\.y - costAt, costAt - d\.y\) < 17 \? "hidden" : "visible"\)/g)?.length).toBe(2);
    // 4% of the Day shadow in page is the aggregate's mean within a level.
    const mix = [1, 3, 5].map((k) => Math.round(0.96 * parseInt(LIGHT.page.slice(k, k + 2), 16) + 0.04 * parseInt(LIGHT.shadow.slice(k, k + 2), 16)));
    const mean = [1, 3, 5].map((k) => parseInt(floorOf(false).slice(k, k + 2), 16));
    mix.forEach((v, k) => expect(Math.abs(v - mean[k]!)).toBeLessThanOrEqual(1));
  });

  test('the card is the brief\'s construction, its size and place counted, and on the plate the crosshair runs on to the scale', () => {
    expect(contract).toContain('LoupeCard(lens=lens, still=still, factPx=10)');
    expect(card).toContain('class=Slab background-color="raised" border="1.5px solid var(--kept)" border-radius=3 padding="12px 14px"');
    expect(card).toContain('width=lens.w height=lens.h box-sizing="border-box"');
    expect(card).toContain('translate=`${lens.cx}px ${lens.cy}px`');
    expect(card).toContain('text lens.cache color="moss"');
    expect(contract).toContain('testId="loupe-cross"');
    expect(CARD.padX).toBe(14); expect(CARD.padY).toBe(12); expect(CARD.border).toBe(1.5);
    // The loupe's canvas stands over the ruler's names, so the reading is stamped over them.
    expect(contract).toMatch(/canvas surface=fieldLoupe\([^)]*\)[^\n]*\n[^\n]*z-index=1/);
  });
});

group('a stamp on the stage takes the Stamp face\'s own size, so the face can change in one place', () => {
  test('the counts, the reading and the card\'s eyebrow are sized from STAMP_PX and stampWidth, never a number of their own', () => {
    expect(CAPTION_PX).toBe(STAMP_PX);
    expect(captionW('+237')).toBe(stampWidth('+237'));
    expect(READING.h).toBeGreaterThanOrEqual(STAMP_PX + 4);
    expect(CARD.eyebrow).toBe(STAMP_PX + 2);
    // The view's eyebrow row is spaced as the card counts it.
    expect(card).toContain(`row align-items="center" gap=${CARD.gapDot} height=lens.eh`);
    // Its `·` is a whole-pixel box, as the card counts it, so the stamps after it stay on the pixel grid.
    expect(Number.isInteger(CARD.dot)).toBe(true);
    expect(card.match(new RegExp(`text "·" class=Fact font-size=9 line-height="10px" color="kept.ink" flex="none" width=${CARD.dot} text-align="center"`, 'g'))?.length).toBe(2);
    // The reading's tracking is the face's, as its width is counted (stampWidth's default).
    expect(readFileSync(new URL('../lib/field/draw.ts', import.meta.url), 'utf8')).toContain('letterSpacing = `${STAMP_TRACK}px`');
    for (const f of ['draw.ts', 'ghosts.ts', 'card.ts']) {
      const src = readFileSync(new URL(`../lib/field/${f}`, import.meta.url), 'utf8');
      expect(src).not.toMatch(/['`](8|11)px \$\{STAMP\}|stampWidth\([^)]*, (8|11)\b|letterSpacing = '\d+px'/);
    }
  });
});

void NOW;
