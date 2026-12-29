// Under the pointer: which conversation it is on, what the loupe shows of it, and the card that names it.
import { beforeAll, beforeEach, describe as group, expect, test, setDefaultTimeout } from 'bun:test';
import { readFileSync } from 'node:fs';
import { DIAMOND, targetsFor, type Targets } from '../lib/field/store';
import { fieldLens } from '../lib/field/sources';
import { LOUPE_R, LOUPE_W, LOUPE_ZONE, PANE_CLEAR, REACH, inBand, magnification, pick, resetLens, reveal } from '../lib/field/lens';
import { GAP_HOVER, GAP_KEPT, RETICLE, RULE, loupeLeft } from '../lib/field/draw';
import { readingOf } from '../lib/field/clock';
import { ATLAS_FACT_PX, CARD, eyebrowWidth, figuresWidth, fitCard, lineageWidth, metaWidth, roomOf, titleLines, took, type CardFacts } from '../lib/field/card';
import { floorOf as floorInk } from '../lib/field/palette';
import { stampWidth } from '../lib/type';
import { seedCorpus } from '../lib/corpus';
import { conv } from './fixtures';
import { Stage, forget, shownAtPoint, stones } from './field-canvas';
import { DAY, HOUR, NOW, all, bursts, floorOf, isJewel, isKept, isMerged, itemOf, lay, noise, range, sieve, titled, world } from './field-kit';

/** The sub-agents of one conversation, k1401, weeks apart. */
const FAR = [102, 402, 702, 1002];
/** One corpus for the file: the source keeps the first it is given. 3,000 kept is a dense pan; two of three held leaves beads. */
const corpus = range(0, 3000).map((i) => conv({
  id: `k${i}`, ...titled(`Conversation ${i}`), vendor: ['anthropic', 'openai', 'google'][i % 3]!, name: `ws${i % 9}`, at: NOW - Math.round((i * DAY) / 25 / 60_000) * 60_000,
  tokens: 1000 + Math.floor(noise(i) ** 4 * 4e6), cost: i % 7 === 4 ? null : 0.02 + noise(i, 1) ** 6 * 400, errors: i % 17 ? 0 : 3,
  parent: FAR.includes(i) ? 'k1401' : i % 60 === 7 ? `k${i - 1}` : '', kin: FAR.includes(i) || i % 60 === 7 ? 'subagent' : '',
}));
beforeAll(() => { seedCorpus(corpus); });
beforeEach(forget);

const lensAt = (t: Targets, px: number, py: number, lx: number, still = false) => fieldLens([px, py, t.seq, 'UTC', lx, still], {} as never, {} as never);
/** The page's pointer: the loupe's canvas goes where the view puts it, the card is asked for, and the layers are drawn. */
async function point(s: Stage, t: Targets, px: number, py: number) {
  const lx = loupeLeft(at.lx, px, t.width), lens = await lensAt(t, px, py, lx, s.o.reduced);
  at.lx = lx;
  // A card stays where it was put for as long as its conversation is pointed at: `placed` says it is a new one.
  const placed = lens.id !== '' && lens.fresh !== at.card;
  if (lens.id !== '') at.card = lens.fresh;
  s.show(null, { px, py, lx, spill: lens.spill }); s.rest();
  const marks = s.loupe.marks, target = marks.find((m) => m.shape === 'circle' && m.r === RETICLE.r && m.how === 'stroke');
  return { lens, placed, lx, marks, target: target && { x: target.x + lx, y: target.y } };
}
const at = { lx: 0, card: -1 };
beforeEach(() => { at.lx = 0; });
/** Whether the ink of what stands at `o` lies over a point: a circle, or a diamond by its half-diagonal. */
const inkOver = (o: { x: number; y: number; r: number; diamond: boolean }, x: number, y: number) => (o.diamond ? Math.abs(o.x - x) + Math.abs(o.y - y) : Math.hypot(o.x - x, o.y - y)) <= o.r;
/** The dense pan's jewels, as drawn. */
const jewelsOf = (t: Targets) => all(t).filter((i) => isKept(t, i) && isJewel(t, i)).map((i) => { const diamond = (t.f[i]! & DIAMOND) !== 0; return { i, x: t.x[i]!, y: t.y[i]!, r: t.r[i]! * (diamond ? 1.2 : 1), diamond }; });
const settled = (t: Targets, o: ConstructorParameters<typeof Stage>[0] = {}) => { const s = new Stage(o); s.show(t); s.rest(); return s; };

/** The answers a pointer is moved over: the pan dense and in beads, by when and on the plate. */
const answers = async () => Promise.all(([['dense', {}], ['beads', { stack: '-by:google|-by:openai' }], ['plate', { stack: '-by:google|-by:openai', arrange: 'plate' }], ['by where', { stack: '-by:google|-by:openai', arrange: 'ws' }]] as const).map(async ([name, o]) => [name, targetsFor((await sieve(o)).fieldSeq)!] as const));

// They try thousands of places, which takes more than Bun's 5 s when others are at work on the machine.
setDefaultTimeout(30_000);

group('the grain under the pointer', () => {
  test('is the nearest the loupe shows, ringed where it is shown, and it is the one the card names', async () => {
    for (const reduced of [false, true]) for (const [what, t] of await answers()) {
      const name = `${what}${reduced ? ', reduced motion' : ''}`, s = settled(t, { reduced }), c = t.clock ?? { x0: 0, x1: 0 }, seen = { pan: 0, bay: 0 };
      for (let k = 0; k < 130; k++) {
        // Anywhere, and along the gate, where a bay's own stand as near as the pan's.
        const px = Math.round(k < 90 ? 66 + noise(k, 1) * (t.width - 76) : c.x0 - 6 + (k - 90)), py = Math.round(t.fieldY + 2 + noise(k, 2) * (t.fieldH - 4)), says = [name, px, py];
        pick(t, px, py > t.fieldY + 70 ? py - 60 : py + 60, reduced); // The pointer comes straight down or up to it.
        const { lens, placed, lx, target } = await point(s, t, px, py), over = inBand(t, px, py);
        if (lens.id === '') { expect([...says, target]).toEqual([...says, undefined]); continue; }
        const i = t.ids.indexOf(lens.id), away = Math.hypot(target!.x - px, target!.y - py);
        expect([...says, lens.title, isKept(t, i) || !over]).toEqual([...says, `Conversation ${i}`, true]);
        if (placed) expect([...says, Math.abs(target!.x - lens.x) <= 0.51, Math.abs(target!.y - lens.y) <= 0.51]).toEqual([...says, true, true]);
        // What the loupe shows, or at rest the grains within reach.
        const beads = (): { x: number; y: number }[] => {
          // The pane's beads and jewels, but for those near its edges and the beads a jewel lies over.
          const r = reveal(t, px), lo = Math.max(px - LOUPE_R, c.x0 - 6) + PANE_CLEAR, hi = Math.min(px + LOUPE_R, c.x1 + 6) - PANE_CLEAR, jewels = jewelsOf(t);
          return [...range(0, r.n).map((q) => ({ x: r.x[q]!, y: r.y[q]! })).filter((o) => o.x >= lo && o.x <= hi && !jewels.some((j) => inkOver({ ...j, r: j.r + 0.5 }, o.x, o.y))), ...jewels.filter((j) => j.x >= lo && j.x <= hi)];
        };
        const shown = !over || (reduced && what !== 'dense') ? all(t).filter((k) => !isMerged(t, k) && (isKept(t, k) || !over)).map((k) => ({ x: t.x[k]!, y: t.y[k]! })) : what === 'dense' ? beads() : stones(s.loupe).map((o) => ({ x: o.x + lx, y: o.y }));
        expect([...says, shown.filter((o) => Math.hypot(o.x - px, o.y - py) < away - 0.01).length]).toEqual([...says, 0]);
        if (over) seen.pan++; else { seen.bay++; expect(away).toBeLessThanOrEqual(REACH); }
      }
      expect([name, seen.pan > (what === 'by where' ? -1 : 25), seen.bay > (what === 'dense' ? -1 : 0)]).toEqual([name, true, true]);
    }
  });

  // The dearest 60 to 120 lie over the pane's beads, so they are what a person sees and points at there.
  test('is the jewel, with the pointer on a jewel of a dense pan: ringed as it stands, named, and what a press opens', async () => {
    const [, t] = (await answers())[0]!;
    for (const reduced of [false, true]) for (const j of jewelsOf(t)) {
      const s = settled(t, { reduced });
      // Dead on it, and just inside its edge on each side; each time from the beads beside it.
      for (const [dx, dy] of [[0, 0], [1, 0], [-1, 0], [0, 1], [0, -1]] as const) {
        const px = j.x + dx * (j.r - 0.1), py = j.y + dy * (j.r - 0.1), says = [t.ids[j.i], dx, dy];
        await point(s, t, px + 30, py);
        const { lens, target } = await point(s, t, px, py);
        expect([...says, lens.id, lens.near]).toEqual([...says, t.ids[j.i], true]);
        expect([...says, Math.hypot(target!.x - j.x, target!.y - j.y) < 0.01]).toEqual([...says, true]);
      }
    }
  });

  test('is what is drawn on top there, over a dense pan', async () => {
    const [, t] = (await answers())[0]!, s = settled(t), c = t.clock!, jewels = jewelsOf(t);
    const met = { jewel: 0, bead: 0 };
    for (let k = 0; k < 2000; k++) {
      // Half of them round a jewel, where beads and jewels lie together.
      const j = jewels[k % jewels.length]!, px = k % 2 ? j.x + 16 * (noise(k, 11) - 0.5) : c.x0 + 30 + noise(k, 11) * (c.x1 - c.x0 - 60), py = k % 2 ? j.y + 16 * (noise(k, 12) - 0.5) : floorOf(t) - 2 - noise(k, 12) * 60;
      resetLens();
      const { lens, target, lx } = await point(s, t, px, py), i = t.ids.indexOf(lens.id);
      // The last two are the reticle's own, its grain drawn again and the ring round it. On a rim the pointer may be on either.
      const drawn = stones(s.loupe).filter((o) => o.r < RETICLE.halo).slice(0, -2).map((o) => ({ x: o.x + lx, y: o.y, r: o.r, diamond: o.shape === 'diamond' }));
      if (drawn.some((o) => inkOver({ ...o, r: o.r + 0.8 }, px, py) && !inkOver({ ...o, r: o.r - 0.1 }, px, py))) continue;
      const top = drawn.findLast((o) => inkOver(o, px, py));
      if (!top) { expect([k, lens.id, !isJewel(t, i) && jewels.some((j) => inkOver(j, target!.x, target!.y))]).toEqual([k, lens.id, false]); continue; } // None that a jewel hides.
      expect([k, lens.id, Math.hypot(top.x - target!.x, top.y - target!.y) < 0.01]).toEqual([k, lens.id, true]);
      if (isJewel(t, i)) met.jewel++; else met.bead++;
    }
    expect([met.jewel > 100, met.bead > 100]).toEqual([true, true]);
  });

  test('holds a jewel until the pointer is clear of its ink, so a hand at its edge does not flicker', async () => {
    const [, t] = (await answers())[0]!;
    for (const j of jewelsOf(t)) {
      resetLens();
      const at = (over: number) => pick(t, j.x, j.y + j.r + over, false);
      expect([j.i, at(-0.1), jewelsOf(t).some((o) => o.i !== j.i && inkOver({ ...o, r: o.r + 0.5 }, j.x, j.y + j.r + 1)) ? j.i : at(1)]).toEqual([j.i, j.i, j.i]);
    }
  });

  test('keeps its ring until the pointer is 4 px off it, so the ring does not flicker between two', async () => {
    // Of 20,000 the pane's beads stand closer than that.
    for (const [name, t] of [...(await answers()).slice(0, 3), ['dense', lay(world(20_000, { every: DAY / 36 })).t] as const]) {
      const c = t.clock!, y = floorOf(t) - 30, jewels = jewelsOf(t);
      let last = -1, changes = 0;
      const shown = (i: number, x: number): number => { if (name === 'dense') { if (isJewel(t, i)) return Math.hypot(t.x[i]! - x, t.y[i]! - y); const r = reveal(t, x); for (let q = 0; q < r.n; q++) if (r.i[q] === i) return Math.hypot(r.x[q]! - x, r.y[q]! - y); return Infinity; } const u = (t.x[i]! - x) / LOUPE_R, d = magnification(t, false) - 1; return Math.hypot(Math.abs(u) >= 1 ? t.x[i]! - x : ((d + 1) * Math.abs(u)) / (d * Math.abs(u) + 1) * LOUPE_R, t.y[i]! - y); };
      for (let x = c.x0 + 100; x < c.x0 + 400; x += 0.25) {
        const i = pick(t, x, y, false);
        if (i !== last && last >= 0 && !jewels.some((j) => j.i === i && inkOver({ ...j, r: j.r + 0.8 }, x, y))) { changes++; expect([name, x, shown(last, x) > 4 - 1e-6]).toEqual([name, x, true]); }
        last = i;
      }
      expect(changes).toBeGreaterThan(10);
    }
  });

  test('lights the whole of its swarm, each where it is to be seen: under the loupe as it shows them, past it where they rest', async () => {
    const [, t] = (await answers())[2]!, s = settled(t), root = 1401;
    await point(s, t, t.x[root]! + 40, t.y[root]!); // The loupe is open before the pointer comes to it.
    const { lens, lx } = await point(s, t, t.x[root]!, t.y[root]!);
    expect([lens.id, lens.spill]).toEqual(['k1401', true]);
    const ends = (c: Stage['fly'], dx: number) => c.marks.flatMap((m) => (m.how === 'stroke' && m.points.length === 2 && m.x0 === m.x1 ? m.points.filter(([x, y]) => shownAtPoint(m, x, y)).map(([x, y]) => [x + dx, y] as const) : []));
    const lit = [...ends(s.fly, 0), ...ends(s.loupe, lx)], past = FAR.filter((i) => Math.abs(t.x[i]! - t.x[root]!) > LOUPE_R + 5);
    expect(past.length).toBeGreaterThan(1);
    expect(past.filter((i) => !lit.some(([x, y]) => Math.hypot(x - t.x[i]!, y - t.y[i]!) < 0.5))).toEqual([]);
  });

  test('is none while the field moves; and the ring is back with the card, though the screens still bow', async () => {
    const [, t] = (await answers())[1]!, i = all(t).find((k) => isKept(t, k) && t.x[k]! > 700)!, s = new Stage();
    const before = lay(corpus.map(itemOf)).t;
    s.show(before); s.rest();
    s.show(t, { px: t.x[i]!, py: t.y[i]!, lx: 400 });
    let rung = 0, flying = 0, side = 0.5;
    s.rest(() => {
      // The hand moves a little in each frame, as one does; the card is asked for as it moves.
      const px = t.x[i]! + (side = -side), card = (lensAt(t, px, t.y[i]!, 400) as { id: string }).id;
      s.show(null, { px });
      const ring = s.loupe.marks.some((m) => m.shape === 'circle' && m.r === RETICLE.r);
      expect(ring).toBe(card !== '');
      if (ring && s.asking) rung++; else if (!ring) flying++;
    });
    expect(flying).toBeGreaterThan(10);
    expect(rung).toBeGreaterThan(0);
  });
});

group('the loupe over a dense pan', () => {
    test('shows every kept conversation of its span once, as a jewel or a bead, its beads apart, and none a bay holds; moved a step it moves each a step and reorders none', async () => {
    for (const stack of ['', '-by:google']) {
      const t = targetsFor((await sieve({ stack })).fieldSeq)!, c = t.clock!, met = new Set<number>();
      let was: Map<number, number> | null = null;
      for (let fx = c.x0; fx <= c.x1; fx += LOUPE_R / magnification(t, false) / 2) {
        const r = reveal(t, fx), these = range(0, r.n);
        for (const q of these) {
          met.add(r.i[q]!);
          if (r.x[q]! < r.x0 - 1e-3 || r.x[q]! > r.x1 + 1e-3 || r.y[q]! - r.r[q]! < t.fieldY || r.y[q]! + r.r[q]! > floorOf(t) + 1e-3) throw new Error(`${stack} at ${fx}: ${r.i[q]} is out of the pane`);
        }
        expect(new Set(these.map((q) => r.i[q])).size).toBe(r.n);
        const order = [...these].sort((a, b) => r.x[a]! - r.x[b]!);
        for (let a = 0; a < order.length; a++) for (let b = a + 1; b < order.length && r.x[order[b]!]! - r.x[order[a]!]! < 14; b++) {
          const [p, q] = [order[a]!, order[b]!], d = Math.hypot(r.x[p]! - r.x[q]!, r.y[p]! - r.y[q]!);
          if (d < r.r[p]! + r.r[q]! - 0.01) throw new Error(`${stack} at ${fx}: ${r.i[p]} is over ${r.i[q]}`);
        }
        const now = new Map(these.map((q) => [r.i[q]!, r.x[q]!]));
        if (was) { const steps = [...now].filter(([i]) => was!.has(i)).map(([i, x]) => x - was!.get(i)!); expect(Math.max(...steps) - Math.min(...steps)).toBeLessThan(0.02); }
        was = now;
      }
      const jewels = new Set(jewelsOf(t).map((j) => j.i));
      expect(all(t).filter((i) => (isKept(t, i) && !jewels.has(i)) !== met.has(i))).toEqual([]);
      expect(jewels.size).toBe(60);
    }
  });

  test('rings the jewel of the open row, or of the row a hand is on, where it stands', async () => {
    const [, t] = (await answers())[0]!, s = settled(t);
    for (const j of jewelsOf(t).slice(0, 20)) for (const hand of [{ sel: t.ids[j.i]! }, { row: t.ids[j.i]! }]) {
      s.show(null, { sel: '', row: '', ...hand });
      const { lx } = await point(s, t, j.x + (j.x < 900 ? 45 : -45), floorOf(t) - 4), wide = t.r[j.i]! + ('sel' in hand ? GAP_KEPT : GAP_HOVER) + 0.5;
      const rings = stones(s.loupe).filter((o) => o.hollow && Math.abs(o.r - (j.diamond ? t.r[j.i]! * 1.2 + (wide - t.r[j.i]!) * Math.SQRT2 : wide)) < 0.01).map((o) => Math.hypot(o.x + lx - j.x, o.y - j.y) < 0.01);
      expect([t.ids[j.i], rings.includes(true)]).toEqual([t.ids[j.i], true]);
    }
  });

  test('is the same whatever order the corpus comes in', () => {
    const items = world(3000, { every: DAY / 25 }), shuffled = items.map((c, i) => [noise(i, 7), c] as const).sort((a, b) => a[0] - b[0]).map(([, c]) => c);
    const seen = (list: typeof items) => { forget(); const { t } = lay(list), r = reveal(t, 900); return range(0, r.n).map((q) => t.ids[r.i[q]!]!).sort(); };
    expect(seen(shuffled)).toEqual(seen(items));
  });

  test('is drawn as it is picked from, and its pane keeps to the pan\'s own span and round the ring', async () => {
    // The second is a few busy hours: between them the nearest to see stands at the pane's edge.
    for (const t of [(await answers())[0]![1], lay(bursts(3000, 4, 6 * HOUR)).t]) {
      const s = settled(t), c = t.clock!;
      const across = range(0, Math.ceil((c.x1 - c.x0) / 61)).map((k) => Math.ceil(c.x0) + 61 * k), ends = range(0, 12).flatMap((k) => [Math.ceil(c.x0) - 5 + 4 * k, Math.floor(c.x1) + 5 - 4 * k]);
      for (const px of [...across, ...ends]) {
        const { lx, target, marks } = await point(s, t, px, floorOf(t) - 8), r = reveal(t, px), xs = marks.filter((k) => k.how === 'fill' && (k.shape === 'box' || k.shape === 'square') && k.y1 - k.y0 >= t.fieldH).map((k) => [k.x0 + lx, k.x1 + lx]);
        const drawn = new Set(stones(s.loupe).map((o) => `${(o.x + lx).toFixed(1)},${o.y.toFixed(1)},${o.r.toFixed(1)}`));
        expect([px, range(0, r.n).filter((q) => !drawn.has(`${r.x[q]!.toFixed(1)},${r.y[q]!.toFixed(1)},${(r.r[q]! * (t.f[r.i[q]!]! & DIAMOND ? 1.2 : 1)).toFixed(1)}`)).length]).toEqual([px, 0]);
        expect(xs.length).toBeGreaterThan(0);
        for (const [x0, x1] of xs) { expect([px, x0! >= c.x0 - 6.01, x1! <= c.x1 + 6.01]).toEqual([px, true, true]); if (target) expect([px, target.x - x0! >= RETICLE.r + RETICLE.gap + RETICLE.tick, x1! - target.x >= RETICLE.r + RETICLE.gap + RETICLE.tick]).toEqual([px, true, true]); }
      }
    }
  });
});

group('the card', () => {
  test('stands within the field, clear of its grain, and a leader runs to its corner from the ring', async () => {
    let led = 0;
    for (const [name, t] of (await answers()).slice(0, 3)) {
      const s = settled(t), c = t.clock!;
      for (let k = 0; k < 60; k++) {
        const { lens, placed, target, marks, lx } = await point(s, t, Math.round(c.x0 + noise(k, 3) * (c.x1 - c.x0)), Math.round(t.fieldY + noise(k, 4) * t.fieldH));
        if (!target || !placed) continue;
        const says = [name, lens.id];
        expect([...says, lens.cx >= c.x0, lens.cx + lens.w <= c.x1, lens.cy >= 0]).toEqual([...says, true, true, true]);
        expect([...says, target.x > lens.cx - RETICLE.r && target.x < lens.cx + lens.w + RETICLE.r && target.y < lens.cy + lens.h + RETICLE.r]).toEqual([...says, false]);
        const corners = [lens.cx, lens.cx + lens.w].flatMap((x) => [lens.cy, lens.cy + lens.h].map((y) => [x, y] as const));
        // A failed grain's notch is a line too, and may lie at a corner.
        const ends = marks.filter((m) => m.how === 'stroke' && m.shape === 'line' && Math.hypot(m.points[0]![0] - m.points.at(-1)![0], m.points[0]![1] - m.points.at(-1)![1]) > 3).map((m) => m.points.at(-1)!).map(([x, y]) => corners.filter(([a, b]) => Math.hypot(x + lx - a, y - b) < 1)[0]).filter((p) => p !== undefined);
        const near = Math.min(...corners.map(([x, y]) => Math.hypot(x - target.x, y - target.y)));
        expect([...says, ends.length]).toEqual([...says, 1]);
        expect([...says, Math.hypot(ends[0]![0] - target.x, ends[0]![1] - target.y) - near < 1.5]).toEqual([...says, true]);
        led++;
      }
    }
    expect(led).toBeGreaterThan(100);
  });

  // The loupe does not magnify then: a card placed as if it did stands up to 37 px off its grain, and can lie over the ring.
  test('stands by its grain with reduced motion too', async () => {
    const [, t] = (await answers())[2]!, s = settled(t, { reduced: true }), c = t.clock!;
    let stood = 0;
    for (let k = 0; k < 40; k++) {
      const { lens, placed, target } = await point(s, t, Math.round(c.x0 + noise(k, 8) * (c.x1 - c.x0)), Math.round(t.fieldY + noise(k, 9) * t.fieldH));
      if (!target || !placed) continue;
      const i = t.ids.indexOf(lens.id);
      expect([lens.id, Math.abs(lens.x - target.x) < 1, Math.hypot(target.x - t.x[i]!, target.y - t.y[i]!) < 0.01]).toEqual([lens.id, true, true]);
      stood++;
    }
    expect(stood).toBeGreaterThan(20);
  });

  test('says what is known of the conversation, and `–` for a cost that is not', async () => {
    const [, t] = (await answers())[1]!, facts = async (i: number) => { resetLens(); return lensAt(t, t.x[i]!, t.y[i]!, 400); }, kept = all(t).filter((i) => isKept(t, i));
    const priced = kept.find((i) => corpus[i]!.cost !== null && corpus[i]!.kin === '')!, unpriced = kept.find((i) => corpus[i]!.cost === null)!, parent = kept.find((i) => corpus.some((c) => c.parent === corpus[i]!.id))!, failed = kept.find((i) => corpus[i]!.errors > 0)!;
    expect(await facts(priced)).toMatchObject({ id: `k${priced}`, near: true, workspace: corpus[priced]!.name, by: corpus[priced]!.vendor, took: '10 min', cross: true });
    expect([(await facts(unpriced)).cost, (await facts(priced)).cost.startsWith('$')]).toEqual(['–', true]);
    expect([(await facts(parent)).agents, (await facts(failed)).errors]).toEqual(['◆1 sub-agent', '3 failed calls']);
    expect([0, 40_000, 12 * 60_000, 2 * HOUR, 125 * 60_000, 3 * DAY].map(took)).toEqual(['', '40 s', '12 min', '2 h', '2 h 5 min', '3 d']);
  });

  const FACTS: CardFacts = { title: 'Draw the reading room for the portal.', via: 'Claude Code', model: 'claude-opus-5-5', workspace: 'siftd', when: 'FRI 13 NOV 2026, 14:32', took: '47 h 57 min', tokens: '77.7M tokens', cost: '$22.00', cache: '96% cache', agents: '◆3 sub-agents', errors: '8† failed calls', branch: 'main' };
  test('is the narrowest that holds every line whole; past the widest it drops whole facts, the least needed first, never when, model, tokens or cost', () => {
    const words = (k: number, n: number) => range(0, n).map((q) => 'abcdefghijklmnop'.slice(0, 2 + Math.floor(noise(k * 31 + q) * 9))).join(' ');
    const tight = (w: number, f: CardFacts, px: number) => [eyebrowWidth(f), metaWidth(f, px), figuresWidth(f, px), lineageWidth(f, px)].every((x) => x <= roomOf(w));
    const cards = range(0, 300).map((k): CardFacts => ({ ...FACTS, title: words(k, 1 + (k % 14)), workspace: words(k, 1 + (k % 3)).replaceAll(' ', '-'), via: k % 5 ? FACTS.via : 'Antigravity CLI', model: k % 4 ? FACTS.model : 'gemini-4-hydrogen-medium-preview', took: k % 3 ? FACTS.took : '', agents: k % 2 ? '' : FACTS.agents, errors: k % 3 ? '' : FACTS.errors, branch: k % 7 ? 'main' : words(k, 6).replaceAll(' ', '/') }));
    const small = [0, 1, 2, 3].map((k): CardFacts => ({ ...FACTS, title: 'Tidy', via: k % 2 ? 'Pi' : '', workspace: 'a'.repeat(1 + 3 * k), took: '', cache: '', agents: '', errors: '', branch: '' }));
    let dropped = 0;
    const widths = new Set<number>();
    for (const px of [10, ATLAS_FACT_PX]) for (const f of [FACTS, ...small, ...cards]) {
      const { facts, w, h, lines, lineage } = fitCard(f, px), gone = (Object.keys(f) as (keyof CardFacts)[]).filter((k) => facts[k] !== f[k]);
      expect([f.title, tight(w, facts, px), CARD.widths.includes(w as never)]).toEqual([f.title, true, true]);
      expect(CARD.widths.filter((x) => x < w && tight(x, f, px) && titleLines(f.title, roomOf(x)) === 1)).toEqual([]);
      widths.add(w);
      if (gone.length) { dropped++; expect(w).toBe(CARD.max); }
      for (const k of gone) expect(facts[k]).toBe('');
      expect(gone.filter((k) => !['via', 'took', 'workspace', 'branch', 'errors', 'agents'].includes(k))).toEqual([]);
      for (const [first, then] of [['took', 'workspace'], ['branch', 'errors'], ['errors', 'agents']] as const) if (gone.includes(then)) expect([f.title, facts[first]]).toEqual([f.title, '']);
      // The heights its lines are set at in parts.contract: 18 px a line of title, 13 a row and 2 between.
      expect([lines, h - 2 * (CARD.border + CARD.padY) - CARD.eyebrow - 6 - 5 - 18 * lines, lineage]).toEqual([titleLines(f.title, roomOf(w)), facts.agents + facts.errors + facts.branch !== '' ? 43 : 28, facts.agents + facts.errors + facts.branch !== '']);
    }
    expect(dropped).toBeGreaterThan(20);
    expect([...widths].sort()).toEqual([...CARD.widths]);
    expect(fitCard({ ...FACTS, title: words(3, 40) }).lines).toBe(2);
  });
});

group('the crosshair', () => {
  test('reads the hovered start at the ruler, on ground that hides whole every name it touches', async () => {
    for (const [name, t] of (await answers()).slice(0, 3)) for (const dark of [false, true]) {
      const s = settled(t, { dark }), c = t.clock!, names = Array.from(c.names!), under = floorOf(t) + RULE.minor;
      for (let k = 0; k < 25; k++) {
        const { lens, marks, lx } = await point(s, t, Math.round(c.x0 + noise(k, 5) * (c.x1 - c.x0)), floorOf(t) - 20);
        const text = marks.find((m) => m.how === 'text');
        if (!lens.cross) { expect(text).toBeUndefined(); continue; }
        const i = t.ids.indexOf(lens.id), says = [name, dark, lens.id];
        expect([...says, text!.text]).toEqual([...says, readingOf(c, t.at[i]!)]);
        const from = text!.x0 + lx - 4, to = text!.x0 + lx + stampWidth(text!.text) + 4, ground = marks.slice(0, marks.indexOf(text!)).findLast((m) => m.how === 'fill' && m.ink === floorInk(dark))!;
        expect([...says, ground.y0 > under, ground.x0 + lx <= from - 2, ground.x1 + lx >= Math.floor(to) + 2]).toEqual([...says, true, true, true]);
        for (let j = 0; j < names.length; j += 2) { const n0 = names[j]! + RULE.inset, n1 = n0 + names[j + 1]!; if (n1 > from - 2 && n0 < to + 2) expect([...says, j, ground.x0 + lx <= n0, ground.x1 + lx >= n1]).toEqual([...says, j, true, true]); }
      }
    }
  });
});

test('the loupe\'s canvas holds the loupe wherever the pointer goes, moves seldom, and stands where the view puts it', () => {
  const source = readFileSync(new URL('../app.contract', import.meta.url), 'utf8');
  for (const width of [900, 1440, 1920]) {
    let lx = 0, moves = 0;
    for (let k = 0; k < 2000; k++) {
      const px = Math.floor(width * Math.abs(Math.sin(k / 300))), next = loupeLeft(lx, px, width);
      if (next !== lx) moves++;
      lx = next;
      expect([px, lx <= Math.max(0, px - LOUPE_R - GAP_HOVER), lx + LOUPE_W >= Math.min(width, px + LOUPE_R + GAP_HOVER)]).toEqual([px, true, true]);
    }
    expect(moves).toBeLessThan(80);
  }
  expect(source).toContain(`if x < loupeX + ${LOUPE_ZONE} or x > loupeX + ${LOUPE_W - LOUPE_ZONE}\n      loupeX = min(max(floor(x) - ${LOUPE_W / 2}, 0), max(0, geo.width - ${LOUPE_W}))`);
});
