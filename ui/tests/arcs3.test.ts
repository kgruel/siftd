// The ghost arcs' third pass (the rulings R1 to R9): WHERE piles at the compartment's own pitch, the
// new-strata zone kept clear of OTHER, single parabolas fanned by rank under the ceiling, short hops
// visible, a downstream bay's talus along its crest, light in the dark, counts by their landings and
// grouped, and the bays' strata as sediment. Written from the rulings.
import { beforeEach, describe as group, expect, test } from 'bun:test';
import { FIELD, HELD, MERGED, resetTargets, type Strata, type Targets } from '../lib/field/store';
import { ARC_FLOOR, ARC_LEVELS, ARC_SEGS, CAPTION_PX, PILE_AIR, minRise, RAMP_PX, captionW, countText, ghostStrokes, ghostsOf, readoutBox, resetGhosts, type Ghosts } from '../lib/field/ghosts';
import { BEDDING, CONTOUR, skyAt } from '../lib/field/strata';
import { drawStrata } from '../lib/field/strata';
import { paint } from '../lib/field/palette';
import { drawField } from '../lib/field';
import { resetDraw, traceOpen } from '../lib/field/draw';
import { resetSim } from '../lib/field/sim';
import { resetLens } from '../lib/field/lens';
import { PAD, freshGap } from '../lib/table';
import { DAY, lay, range, world } from './pass2-kit';

beforeEach(() => { resetGhosts(); resetSim(); resetTargets(); resetLens(); resetDraw(); });

/** Arc q's point at u. */
const at = (g: Ghosts, q: number, u: number): [number, number] => {
  const a = g.arc, o = q * 8, v = 1 - u;
  const f = (k: number) => v * v * v * a[o + k]! + 3 * v * v * u * a[o + k + 2]! + 3 * v * u * u * a[o + k + 4]! + u * u * u * a[o + k + 6]!;
  return [f(0), f(1)];
};
/** Arc q's apex: its highest point. */
const apexOf = (g: Ghosts, q: number): [number, number] => {
  let best: [number, number] = [0, Infinity];
  for (let s = 0; s <= 600; s++) { const p = at(g, q, s / 600); if (p[1] < best[1]) best = p; }
  return best;
};
/** Where an arc is bound, as the fan groups it. */
const placeOf = (t: Targets, g: Ghosts, q: number) => {
  if (g.to[q]! >= 0) return `bay${g.to[q]}`;
  const k = t.clock!, x = g.bx[q]!;
  if (x < k.x0) return 'early';
  if (x > k.x1) return 'late';
  if (t.mode !== 'when' && t.mode !== 'plate') return `box${t.facet[g.i[q]!]}`;
  return `pan${Math.floor(x / 48)}`;
};

/** A bay holding the oldest `b` and the newest `a`; the rest pass. */
const split = (a: number, b: number, arrange = 'when', n = 2400) => {
  const items = world(n, { every: DAY / 20 });
  const band = items.map((_, i) => (i < a || i >= n - b ? 0 : 1));
  return lay(items, { committed: 1, band, route: items.map(() => 1), stack: 'q', arrange }).t;
};
/** Three bays (a mound of 600, 20 beads, a mound of 200) then the pan; bay 0 sends to each. */
const three = (arrange = 'when') => {
  const items = world(3000, { every: DAY / 25 });
  const band = items.map((_, i) => (i % 5 === 0 ? 0 : i < 400 && i % 5 === 1 ? 1 : i < 1000 && i % 5 === 2 ? 2 : 3));
  const route = items.map((_, i) => (i % 5 === 0 ? [1, 2, 3, 3][(i / 5) % 4]! : 3));
  return lay(items, { committed: 3, band, route, stack: 'a|b|c', arrange }).t;
};
/** WHERE over 16 workspaces, the bay holding some of workspaces the pan has none of. */
const where = (width = 1440, n = 1000, arrange = 'ws') => {
  const items = world(n, { ws: (i) => (i % 9 === 0 && i % 2 === 0 ? `fresh${i % 3}` : `ws${i % 16}`) });
  const band = items.map((_, i) => (i % 9 === 0 && i % 2 === 0 ? 0 : i % 7 === 0 ? 0 : 1));
  return lay(items, { width, committed: 1, band, route: items.map(() => 1), stack: 'q', arrange }).t;
};

group('R3: one smooth curve each, a single apex, no flat run, no shared ceiling', () => {
  const states: [string, () => Targets][] = [
    ['earlier (a short fan to the gutter)', () => split(0, 600)],
    ['later (a far bundle to the right gutter)', () => split(500, 0)],
    ['in the window', () => { const items = world(1000, { every: DAY / 20 }); return lay(items, { committed: 1, band: items.map((_, i) => (i % 5 === 0 ? 0 : 1)), route: items.map(() => 1), stack: 'q' }).t; }],
    ['three bays, WHEN', () => three()],
    ['three bays, PLATE', () => three('plate')],
    ['WHERE', () => where()],
  ];
  for (const [label, make] of states) {
    test(`${label}: every arc is one parabola (a quadratic), with one apex and no run along it`, () => {
      const t = make(), g = ghostsOf(t, 0);
      expect(g.n).toBeGreaterThan(10);
      for (let q = 0; q < g.n; q++) {
        const a = g.arc, o = q * 8;
        // A quadratic raised to a cubic: both inner controls point at one control point.
        const qx1 = a[o]! + 1.5 * (a[o + 2]! - a[o]!), qy1 = a[o + 1]! + 1.5 * (a[o + 3]! - a[o + 1]!);
        const qx2 = a[o + 6]! + 1.5 * (a[o + 4]! - a[o + 6]!), qy2 = a[o + 7]! + 1.5 * (a[o + 5]! - a[o + 7]!);
        expect(Math.hypot(qx1 - qx2, qy1 - qy2)).toBeLessThan(0.01);
        // Its control point above both ends: it rises to one apex and falls from it.
        expect(qy1).toBeLessThan(Math.min(a[o + 1]!, a[o + 7]!));
        let turns = 0, last = 0;
        const span = Math.abs(a[o + 6]! - a[o]!);
        for (let s = 1; s <= 200; s++) {
          const y0 = at(g, q, (s - 1) / 200)[1], y1 = at(g, q, s / 200)[1];
          const d = Math.sign(y1 - y0);
          if (d !== 0 && last !== 0 && d !== last) turns++;
          if (d !== 0) last = d;
        }
        expect(turns).toBeLessThanOrEqual(1);
        // No flat run: a quadratic's height is a quadratic in x along its axis, so its curvature never
        // fades to a run; and it rises over its higher end at least as a hop of its length does.
        expect(g.rise[q]!).toBeGreaterThanOrEqual(minRise(span) - 1e-3);
      }
    });
  }

  test('no two arcs bound for one place share an apex within half a px; a bundle to one place is a spread of rays', () => {
    // (Among arcs to beads of their own: those sharing a capped pile's bead are one bundle into it. And an
    // apex within 6 px of its launch is the aperture they all leave by, kept: a hop that dives at once.)
    for (const make of [() => split(0, 600), () => split(500, 0), () => where(), () => three()]) {
      resetGhosts();
      const t = make(), g = ghostsOf(t, 0);
      const groups = new Map<string, number[]>();
      for (let q = 0; q < g.n; q++) { if (!g.own[q]) continue; const k = placeOf(t, g, q); groups.set(k, [...(groups.get(k) ?? []), q]); }
      for (const [k, all] of groups) {
        const qs = all.filter((q) => { const [x, y] = apexOf(g, q); return Math.hypot(x - g.arc[q * 8]!, y - g.arc[q * 8 + 1]!) > 6; });
        const apexes = qs.map((q) => apexOf(g, q));
        for (let p = 0; p < qs.length; p++) for (let r = p + 1; r < qs.length; r++) {
          expect([k, Math.hypot(apexes[p]![0] - apexes[r]![0], apexes[p]![1] - apexes[r]![1]) >= 0.5]).toEqual([k, true]);
        }
        // A bundle of a dozen or more spreads its apexes over several px, not one rope.
        if (qs.length >= 12) {
          const ys = apexes.map((p) => p[1]);
          expect([k, Math.max(...ys) - Math.min(...ys) > 4]).toEqual([k, true]);
        }
      }
    }
  });

  test('the far bundle sits in a band under the ceiling, never on it; farther arcs sit higher', () => {
    const t = split(500, 0), g = ghostsOf(t, 0), ceil = t.fieldY + 1;
    const late = range(0, g.n).filter((q) => placeOf(t, g, q) === 'late');
    expect(late.length).toBeGreaterThan(30);
    const ys = late.map((q) => apexOf(g, q)[1]);
    // Under the ceiling, and spread down from it: not a cable along it.
    for (const y of ys) expect(y).toBeGreaterThanOrEqual(ceil - 0.01);
    expect(ys.filter((y) => y < ceil + 1).length).toBeLessThan(late.length / 10);
    expect(Math.max(...ys) - Math.min(...ys)).toBeGreaterThan(12);
    // In the window, the farther an arc sails the higher it rises (rank correlation over the whole sample).
    resetGhosts();
    const items = world(1000, { every: DAY / 20 });
    const w = lay(items, { committed: 1, band: items.map((_, i) => (i % 5 === 0 ? 0 : 1)), route: items.map(() => 1), stack: 'q' }).t, h = ghostsOf(w, 0);
    const rows = range(0, h.n).map((q) => ({ d: Math.abs(h.arc[q * 8 + 6]! - h.arc[q * 8]!), lift: Math.min(h.arc[q * 8 + 1]!, h.arc[q * 8 + 7]!) - apexOf(h, q)[1] }));
    const rank = (xs: number[]) => { const o = xs.map((v, i) => [v, i] as const).sort((a, b) => a[0] - b[0]); const r = new Array(xs.length); o.forEach(([, i], k) => { r[i] = k; }); return r as number[]; };
    const rd = rank(rows.map((r) => r.d)), rl = rank(rows.map((r) => r.lift)), n = rows.length;
    const rho = 1 - (6 * rd.reduce((s, v, i) => s + (v - rl[i]!) ** 2, 0)) / (n * (n * n - 1));
    expect(rho).toBeGreaterThan(0.5);
  });
});

group('R4: a short hop is as visible as a long sail', () => {
  test('an arc\'s ink is full within RAMP_PX of where it leaves, and never under the floor while drawn', () => {
    const t = split(0, 600), g = ghostsOf(t, 0), s = ghostStrokes(t, g);
    const lv = new Int16Array(g.n * ARC_SEGS);
    for (let b = 0; b + 1 < s.arcStart.length; b++) for (let j = s.arcStart[b]!; j < s.arcStart[b + 1]!; j++) lv[s.arcAt[j]!] = (b % ARC_LEVELS) + 1;
    let drawn = 0;
    for (let q = 0; q < g.n; q++) {
      if (g.w[q] === 0) continue;
      drawn++;
      // Every piece past RAMP_PX of length is at the arc's full ink, at least the floor.
      let len = 0;
      for (let k = 0; k < ARC_SEGS; k++) {
        const o = (q * ARC_SEGS + k) * 8, piece = Math.hypot(s.seg[o + 6]! - s.seg[o]!, s.seg[o + 7]! - s.seg[o + 1]!);
        if (len >= RAMP_PX - 1e-3) expect(lv[q * ARC_SEGS + k]!).toBeGreaterThanOrEqual(Math.round(ARC_FLOOR * ARC_LEVELS));
        len += piece;
      }
    }
    // The short fan to the gutter is drawn, not thinned to nothing.
    expect(drawn).toBeGreaterThanOrEqual(8);
  });
});

group('R1: WHERE ghosts pile at the compartment\'s own pitch, continuing its column upward', () => {
  for (const [width, n] of [[1440, 1000], [1440, 3000], [900, 1000]] as const) {
    test(`${width} px, ${n} conversations: each pile's beads are the compartment's next packing slots, distinct, capped under the field's top with its own +N`, () => {
      const t = where(width, n), g = ghostsOf(t, 0), p = t.pitch, py = t.beads ? 0.9 * p : p, floor = t.fieldY + t.fieldH;
      expect(t.rows).toBeGreaterThan(0);
      const piles = new Map<number, number[]>();
      for (let q = 0; q < g.n; q++) { if (g.own[q]) piles.set(t.facet[g.i[q]!]!, [...(piles.get(t.facet[g.i[q]!]!) ?? []), q]); }
      expect(piles.size).toBeGreaterThan(3);
      for (const [box, qs] of piles) {
        const x0 = box >= 0 ? t.boxes[box * 2]! : t.freshX, cols = box >= 0 ? Math.round(t.boxes[box * 2 + 1]! / p) : Math.round(t.freshW / p);
        const fill = box >= 0 ? t.boxFill[box]! : 0, slots = new Set<number>();
        // (A compartment with no slot left under the air holds one bead on its top, the rest on it: capped.)
        if (qs.length === 1 && g.labels.some((l) => l.to === (box >= 0 ? -10 - box : -4)) && Math.abs((floor - p / 2 - g.by[qs[0]!]!) / py % 1) > 1e-3) {
          expect(g.by[qs[0]!]!).toBeLessThanOrEqual(skyAt(t.sky!, g.bx[qs[0]!]!, floor));
          continue;
        }
        for (const q of qs) {
          // On a row of the packing, in one of its columns, at its pitch (beads in offset rows).
          const row = Math.round((floor - p / 2 - g.by[q]!) / py);
          expect(Math.abs(floor - p / 2 - row * py - g.by[q]!)).toBeLessThan(1e-3);
          const off = t.beads ? (row % 2 === 0 ? -p / 4 : p / 4) : 0, col = Math.round((g.bx[q]! - x0 - p / 2 - off) / p);
          expect(Math.abs(x0 + col * p + p / 2 + off - g.bx[q]!)).toBeLessThan(1e-3);
          expect(col).toBeGreaterThanOrEqual(0);
          expect(col).toBeLessThan(cols);
          // After every kept one of the compartment (it continues the column), never on another ghost.
          const k = col * t.rows + row;
          expect(k).toBeGreaterThanOrEqual(fill);
          expect(slots.has(k)).toBe(false);
          slots.add(k);
          // A bead the size it would be there, under the air kept below the field's top.
          expect(g.br[q]!).toBeLessThanOrEqual(p / 2);
          expect(g.by[q]! - g.br[q]!).toBeGreaterThanOrEqual(t.fieldY + PILE_AIR - 1e-3);
        }
      }
      // A pile with more drawn than it holds is capped: the rest share its top beads, and it says how many it would take.
      for (let q = 0; q < g.n; q++) {
        if (g.own[q]) continue;
        const box = t.facet[g.i[q]!]!, to = box >= 0 ? -10 - box : -4;
        const label = g.labels.find((l) => l.to === to)!;
        expect(label).toBeDefined();
        const total = range(0, t.n).filter((i) => t.bay[i] === 0 && t.f[i]! & HELD && t.route[i] === -1 && (box >= 0 ? t.facet[i] === box : t.facet[i] === -1)).length;
        expect(label.text).toBe(`+${countText(total)}`);
        // Over the pile (at the field's top when the compartment had no slot left at all).
        expect(label.y).toBeLessThanOrEqual(Math.max(t.fieldY + CAPTION_PX + 1, g.by[q]! - g.br[q]!) + 0.01);
      }
    });
  }
});

group('on the compartments every pile says its own count, and the counts make the catch', () => {
  for (const arrange of ['ws', 'via', 'by']) {
    test(`${arrange}: a +N over every pile, capped or not, its true count; no pan total; piles, bays and captions sum to what the bay holds`, () => {
      for (const make of [() => where(1440, 1000, arrange), () => where(1440, 3000, arrange), () => { const t = three(arrange); return t; }]) {
        resetGhosts();
        const t = make(), g = ghostsOf(t, 0);
        const held = range(0, t.n).filter((i) => t.bay[i] === 0 && t.f[i]! & HELD);
        // Every destination in the pan that drew any ghost has its pile's label, with the whole count.
        const boxes = new Set(range(0, g.n).filter((q) => g.to[q] === -1).map((q) => t.facet[g.i[q]!]!));
        for (const box of boxes) {
          const to = box >= 0 ? -10 - box : -4, labels = g.labels.filter((l) => l.to === to);
          expect(labels.length).toBe(1);
          const total = held.filter((i) => t.route[i] === -1 && (box >= 0 ? t.facet[i] === box : t.facet[i] === -1)).length;
          expect(labels[0]!.text).toBe(`+${countText(total)}`);
        }
        // No floating total for the pan.
        expect(g.labels.filter((l) => l.to === -1).length).toBe(0);
        // The piles, the bays downstream and the edges' captions sum to the bay's catch.
        const sum = g.labels.reduce((s, l) => s + Number(l.text.replace(/^\+/, '').split(' ')[0]!.replace(/,/g, '')), 0);
        expect(sum).toBe(held.length);
      }
    });
  }
});

group('dense compartments: an arc that cannot clear the columns is only its rise', () => {
  test('no drawn piece of any arc lies in a column (nor in the gaps beyond one it cannot clear); a cut arc fades out before it', () => {
    for (const [width, n] of [[1440, 3000], [1440, 1000], [900, 3000]] as const) {
      resetGhosts();
      const t = where(width, n), g = ghostsOf(t, 0), s = ghostStrokes(t, g), sky = t.sky!, floor = t.fieldY + t.fieldH;
      const lv = new Int16Array(g.n * ARC_SEGS);
      for (let b = 0; b + 1 < s.arcStart.length; b++) for (let j = s.arcStart[b]!; j < s.arcStart[b + 1]!; j++) lv[s.arcAt[j]!] = (b % ARC_LEVELS) + 1;
      const bez = (o: number, d: number, u: number) => { const v = 1 - u; return v * v * v * s.seg[o + d]! + 3 * v * v * u * s.seg[o + d + 2]! + 3 * v * u * u * s.seg[o + d + 4]! + u * u * u * s.seg[o + d + 6]!; };
      let cut = 0;
      for (let q = 0; q < g.n; q++) {
        if (g.cut[q]! < Infinity) cut++;
        for (let k = 0; k < ARC_SEGS; k++) {
          if (lv[q * ARC_SEGS + k] === 0) continue;
          const o = (q * ARC_SEGS + k) * 8;
          for (let m = 0; m <= 8; m++) {
            const x = bez(o, 0, m / 8), y = bez(o, 1, m / 8), top = skyAt(sky, x, Infinity);
            if (Math.abs(x - g.arc[q * 8 + 6]!) < g.br[q]! + 2.5 || top >= floor - 0.5) continue;
            expect([width, n, q, y <= top + 0.5]).toEqual([width, n, q, true]);
          }
        }
        // A cut one fades: its last drawn piece fainter than its strongest.
        if (g.cut[q]! < Infinity && g.w[q]! > 0) {
          const drawn = range(0, ARC_SEGS).map((k) => lv[q * ARC_SEGS + k]!).filter((v) => v > 0);
          if (drawn.length > 2) expect(drawn[drawn.length - 1]!).toBeLessThan(Math.max(...drawn));
        }
      }
      if (n === 3000) expect(cut).toBeGreaterThan(10);
    }
  });
});

group('R2: the new-strata zone is kept at layout time, never over OTHER', () => {
  for (const [width, n, arrange] of [[1440, 1000, 'ws'], [1440, 3000, 'ws'], [900, 1000, 'ws'], [900, 3000, 'ws']] as const) {
    test(`${width} px, ${n} conversations: right of the last compartment by its gap, inside the field, its label whole; arcs into it pass over OTHER`, () => {
      const t = where(width, n, arrange), g = ghostsOf(t, 0);
      const last = t.boxes.length / 2 - 1, end = t.boxes[last * 2]! + t.boxes[last * 2 + 1]!;
      expect(t.freshW).toBeGreaterThan(0);
      expect(t.freshX).toBeGreaterThanOrEqual(end + freshGap(t.pitch) - 1e-3);
      expect(t.freshX + t.freshW).toBeLessThanOrEqual(t.width - PAD + 1e-3);
      // Its beads inside it (their centres: a bead row is offset a quarter pitch, as the kept ones are), clear of OTHER's.
      const fresh = range(0, g.n).filter((q) => t.facet[g.i[q]!] === -1);
      expect(fresh.length).toBeGreaterThan(5);
      for (const q of fresh) { expect(g.bx[q]!).toBeGreaterThanOrEqual(t.freshX); expect(g.bx[q]!).toBeLessThanOrEqual(t.freshX + t.freshW); expect(g.bx[q]! - g.br[q]!).toBeGreaterThan(end); }
      // Over the last compartment (OTHER when there is one) no arc into the zone is drawn across its
      // grains: it flies above them, or (where no parabola under the ceiling can clear it) passes behind
      // the column, hidden by the draw's clip, which shows only what is above the kept grains.
      const poly: [number, number][] = [];
      const rec: any = { moveTo: (x: number, y: number) => poly.push([x, y]), lineTo: (x: number, y: number) => poly.push([x, y]) };
      traceOpen(rec, t);
      const shown = (x: number, y: number) => {
        let inside = false;
        for (let a = 0, b = poly.length - 1; a < poly.length; b = a++) {
          const [xa, ya] = poly[a]!, [xb, yb] = poly[b]!;
          if ((ya > y) !== (yb > y) && x < ((xb - xa) * (y - ya)) / (yb - ya) + xa) inside = !inside;
        }
        return inside;
      };
      const x0 = t.boxes[last * 2]!;
      let crossings = 0;
      for (const q of fresh) for (let s = 1; s < 200; s++) {
        const [x, y] = at(g, q, s / 200);
        if (x <= x0 || x >= end) continue;
        const grain = range(0, t.n).some((i) => t.f[i]! & FIELD && !(t.f[i]! & HELD) && t.facet[i] === last && Math.abs(t.x[i]! - x) < t.r[i]! && Math.abs(t.y[i]! - y) < t.r[i]!);
        if (grain) { crossings++; expect(shown(x, y)).toBe(false); }
      }
      void crossings;
    });
  }
  test('with nothing that would open one, no room is kept', () => {
    const items = world(1000, { ws: (i) => `ws${i % 16}` });
    const t = lay(items, { committed: 1, band: items.map((_, i) => (i % 7 === 0 ? 0 : 1)), route: items.map(() => 1), stack: 'q', arrange: 'ws' }).t;
    expect(t.freshW).toBe(0);
  });
});

group('R5: a bay downstream takes its ghosts as a talus along its crest', () => {
  for (const arrange of ['when', 'plate']) {
    test(`${arrange}: beads in their labs' colours, spread along the crest (not one ring at its corner), on it, clear of the readout`, () => {
      const t = three(arrange), g = ghostsOf(t, 0);
      for (const m of [1, 2]) {
        const b = t.bays[m]!, box = readoutBox(t, m)!;
        const mine = range(0, g.n).filter((q) => g.to[q] === m && g.own[q]);
        expect(mine.length).toBeGreaterThanOrEqual(3);
        const xs = mine.map((q) => g.bx[q]!), ys = mine.map((q) => g.by[q]!);
        // Spread: several places along it, not one.
        expect(new Set(mine.map((q) => `${Math.round(g.bx[q]! * 2)},${Math.round(g.by[q]! * 2)}`)).size).toBe(mine.length);
        if (arrange === 'when') expect(Math.max(...xs) - Math.min(...xs)).toBeGreaterThan(5);
        else expect(Math.max(...ys) - Math.min(...ys)).toBeGreaterThan(5);
        for (const q of mine) {
          expect(g.bx[q]!).toBeGreaterThanOrEqual(b.x0 - 1);
          expect(g.bx[q]!).toBeLessThanOrEqual(b.x1 + 1);
          // Never under the readout's text.
          const r = g.br[q]!, inBox = g.bx[q]! + r > box.x0 && g.bx[q]! - r < box.x1 && g.by[q]! + r > box.y0 && g.by[q]! - r < box.y1;
          expect(inBox).toBe(false);
          // On the crest (resting on it or on the talus under it), never sunk in the pile.
          if (!b.drift) expect(g.by[q]! + r).toBeLessThanOrEqual(skyAt(b.sky, g.bx[q]!, b.floor) + 0.01);
        }
      }
    });
  }
});

group('R6: light in the dark', () => {
  test('on obsidian the arcs and rings are each lab\'s lit tint, added (`lighter`); on paper its ore, laid over', () => {
    for (const dark of [false, true]) {
      resetDraw(); resetGhosts();
      const strokes: { style: string; op: string }[] = [];
      const rings: { x: number; y: number; style: string; op: string }[] = [];
      const state: Record<string, unknown> = { fillStyle: '', strokeStyle: '', lineWidth: 1, globalAlpha: 1, globalCompositeOperation: 'source-over', lineCap: 'butt', lineJoin: 'miter', shadowBlur: 0, shadowColor: '' };
      const ctx: any = new Proxy(state, {
        get(o, k) {
          if (k in o) return o[k as string];
          if (k === 'createImageData' || k === 'measureText') return undefined;
          const stroke = () => ({ style: String(o.strokeStyle), op: String(o.globalCompositeOperation) });
          if (k === 'stroke') return () => { strokes.push(stroke()); };
          if (k === 'arc') return (x: number, y: number) => { rings.push({ x, y, ...stroke() }); };
          if (['beginPath', 'bezierCurveTo', 'clearRect', 'clip', 'fill', 'fillRect', 'fillText', 'lineTo',
            'moveTo', 'restore', 'save', 'setLineDash'].includes(String(k))) return () => {};
          throw new Error(`Unexpected canvas method: ${String(k)}`);
        },
        set(o, k, v) { if (k === 'fillStyle' && v === 'currentColor') v = dark ? '#eaf0f6' : '#131f2e'; (o as any)[k] = v; return true; },
      });
      const frame = (time: number, cause = 'args') => ({ time, mounted: 0, cause, causes: [cause], width: 1440, height: 848, pixelWidth: 1440, pixelHeight: 848, scale: 1 }) as any;
      const t = split(0, 600);
      drawField('fieldFly', [t.seq, true, -1, -1, false, -1, '', '', -1, ''], ctx, frame(0, 'mount'));
      strokes.length = 0;
      rings.length = 0;
      drawField('fieldFly', [t.seq, true, -1, -1, false, -1, '', '', 0, ''], ctx, frame(16));
      const P = paint(dark), tints = P.tint.map((h) => h.toLowerCase()), ores = P.ore.map((h) => h.toLowerCase());
      const rgbOf = (h: string) => `${parseInt(h.slice(1, 3), 16)}, ${parseInt(h.slice(3, 5), 16)}, ${parseInt(h.slice(5, 7), 16)}`;
      const ghostly = strokes.filter((s) => (dark ? tints : ores).some((h) => s.style.includes(rgbOf(h))));
      expect(ghostly.length).toBeGreaterThan(4);
      for (const s of ghostly) expect(s.op).toBe(dark ? 'lighter' : 'source-over');
      const inks = dark ? tints : ores;
      const g = ghostsOf(t, 0);
      const expectedRings = range(0, g.n).filter((q) => g.own[q]).map((q) =>
        `${g.bx[q]},${g.by[q]}:${rgbOf(inks[t.c[g.i[q]!]!]!)}`);
      expect(new Set(expectedRings.map((ring) => ring.split(':')[1])).size).toBeGreaterThan(1);
      const actualRings = rings.map(({ x, y, style, op }) => {
        expect(op).toBe(dark ? 'lighter' : 'source-over');
        return `${x},${y}:${style.match(/^rgba\((\d+, \d+, \d+),/)?.[1]}`;
      });
      expect(actualRings.sort()).toEqual(expectedRings.sort());
      // In the dark nothing ghostly is drawn in the ore (the brown smoke).
      if (dark) expect(strokes.filter((s) => ores.some((h) => s.style.includes(rgbOf(h))) && s.op === 'lighter').length).toBe(0);
    }
  });
});

group('R8: counts by their landings, captions clear, numbers grouped', () => {
  test('past 9,999 a count is grouped by thousands', () => {
    expect(countText(9999)).toBe('9999');
    expect(countText(11935)).toBe('11,935');
    expect(countText(19691)).toBe('19,691');
    expect(countText(1234567)).toBe('1,234,567');
  });

  test('an edge\'s caption stands inset from the slot\'s line, its halo clear of it, and over the highest grain under it', () => {
    for (const [a, b] of [[0, 600], [500, 0]] as const) {
      resetGhosts();
      const t = split(a, b), g = ghostsOf(t, 0), k = t.clock!;
      const cap = g.labels.find((l) => / (EARLIER|LATER)$/.test(l.text))!;
      const w = captionW(cap.text), left = cap.align === 'left' ? cap.x : cap.x - w;
      // Its halo (2 px round the text) 4 px in from the slot's line (the window's edge on the right).
      if (cap.align === 'left') expect(left - 2).toBeGreaterThanOrEqual(k.x0 - PAD + 4 - 1e-3);
      else expect(left + w + 2).toBeLessThanOrEqual(k.x1 + PAD - 4 + 1e-3);
      for (let i = 0; i < t.n; i++) {
        if (!(t.f[i]! & FIELD) || t.f[i]! & (HELD | MERGED)) continue;
        const hit = t.x[i]! + t.r[i]! > left - 2 && t.x[i]! - t.r[i]! < left + w + 2 && t.y[i]! + t.r[i]! > cap.y - CAPTION_PX - 1 && t.y[i]! - t.r[i]! < cap.y + 3;
        expect(hit).toBe(false);
      }
    }
  });

  test('the later talus slopes and fades as the earlier one does: tallest at the clock\'s edge, fainter outward', () => {
    for (const [a, b, side] of [[0, 600, -1], [500, 0, 1]] as const) {
      resetGhosts();
      const t = split(a, b), g = ghostsOf(t, 0), k = t.clock!;
      const out = range(0, g.n).filter((q) => (side < 0 ? g.bx[q]! < k.x0 : g.bx[q]! > k.x1));
      const byCol = new Map<number, number[]>();
      for (const q of out) { const c = Math.round(Math.abs(g.bx[q]! - (side < 0 ? k.x0 : k.x1)) * 2); byCol.set(c, [...(byCol.get(c) ?? []), q]); }
      const cols = [...byCol.entries()].sort((p, q) => p[0] - q[0]);
      const tops = cols.map(([, qs]) => Math.min(...qs.map((q) => g.by[q]!)));
      expect(tops[0]!).toBeLessThan(tops[tops.length - 1]! - 8);
      const fade = cols.map(([, qs]) => qs.reduce((s, q) => s + g.a[q]!, 0) / qs.length);
      expect(fade[0]!).toBeGreaterThan(fade[fade.length - 1]! + 0.2);
    }
  });
});

group('R9: a bay\'s strata are sediment', () => {
  test('a bay\'s body draws a bedding line along each contact and a contour in each band; the pan\'s horizon does not', () => {
    const ops: string[] = [];
    const ctx: any = new Proxy({ fillStyle: '', strokeStyle: '', lineWidth: 1, globalAlpha: 1, globalCompositeOperation: 'source-over' } as Record<string, unknown>, {
      get(o, k) { if (k in o) return (o as any)[k]; if (k === 'createLinearGradient') return () => ({ addColorStop() {} }); return (...a: unknown[]) => { ops.push(`${String(k)}:${String(o.lineWidth)}`); void a; }; },
      set(o, k, v) { (o as any)[k] = v; return true; },
    });
    const n = 40, L = 3, tops = new Float32Array(L * n);
    for (let l = 0; l < L; l++) for (let k = 0; k < n; k++) tops[l * n + k] = (l + 1) * 12 * Math.sin((Math.PI * (k + 0.5)) / n);
    const body = (bay: number): Strata => ({ key: bay >= 0 ? 'bay:q' : 'pan', side: 0, base: 200, s0: 10, ds: 2, n, layers: L, ore: Uint8Array.from([0, 1, 2]), tops, alpha: 1, bay, ground: bay >= 0 ? 1 : 0 });
    const count = (bay: number) => { ops.length = 0; drawStrata(ctx, paint(false), body(bay), 1); return { bedding: ops.filter((s) => s === `stroke:${BEDDING.width}`).length, contour: ops.filter((s) => s === `stroke:${CONTOUR.width}`).length }; };
    const bay = count(0), pan = count(-1);
    expect(bay.bedding).toBe(L - 1);
    expect(bay.contour).toBe(L);
    expect(pan.bedding + pan.contour).toBe(0);
  });
});
