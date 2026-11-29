import { describe as group, expect, test } from 'bun:test';
import {
  BAR, FIELD_H, FOLD, HEAD, HOPPER, LABEL_CHAR, PAD, PILE_GAP, FLOOR_GAP, SCREEN, STRIP_H, WIDE, WS_NAMED, GUTTER, HELD_ALPHA, DRAFT_ALPHA,
  ASSAY_H, ASSAY_GAP, AXIS_H, LIST_GAP, RIBBON_H, SLOT_W, STAGE_FOOT, BEADS, BEAD_GAP, NORMAL, RESUMED_MS, TAIL, clipLabel, fitLabels, layoutTable, rowsToFit, unitWidth, type Item, type Table, type TableInput,
} from '../lib/table';
import { DIAMOND, DRAFT, FIELD, HELD, HOLLOW, JEWEL, MERGED, WEAVE, targetsFor } from '../lib/field/store';
import { BEAD_HELD_ALPHA, BAY_TOP, HORIZON_FILL } from '../lib/table';
import { crestAt, extentAt } from '../lib/field/strata';
import { parseMesh } from '../lib/mesh';

const DAY = 86_400_000;
const NOW = Date.parse('2026-11-28T12:00:00Z');
const HARNESSES = ['claude_code', 'codex_cli', 'antigravity_cli', 'pi_agent'];
const VENDORS = ['anthropic', 'openai', 'google'];
const ORES: Record<string, string> = { anthropic: 'ore.clay', openai: 'ore.jade', google: 'ore.lapis' };

/** `n` conversations, newest first, one every `every` ms, over a few workspaces, harnesses and labs. */
function corpus(n: number, every = DAY / 3, workspaces = 5): Item[] {
  return Array.from({ length: n }, (_, i) => {
    const vendor = VENDORS[i % VENDORS.length]!;
    return {
      id: `c${String(i).padStart(5, '0')}`,
      at: NOW - i * every,
      ended: NOW - i * every + (i % 4) * 3_600_000,
      name: `ws${i % workspaces}`,
      harness: HARNESSES[i % HARNESSES.length]!,
      vendor,
      tokens: (i % 10) * 1000,
      cost: i % 11 === 0 ? null : (i % 7) * 1.5,
      ore: ORES[vendor]!,
      parent: '',
      kin: '',
      errors: i % 13 === 0 ? 2 : 0,
    };
  });
}

function input(items: Item[], over: Partial<TableInput> = {}): TableInput {
  return {
    width: 1440, height: 900, committed: 0, drafting: false, items, band: items.map(() => 0),
    openId: '', arrange: 'when', offset: 0, epoch: NOW, ...over,
  };
}

/** A stack's bands: every `k`th held, by each mesh in turn; the rest kept. */
function bands(items: Item[], meshes: number, k: number, shift = 0): number[] {
  return items.map((_, i) => ((i + shift) % k === 0 && meshes > 0 ? Math.floor((i + shift) / k) % meshes : meshes));
}

const kept = (t: Table, band: number[], meshes: number) => band.map((b, i) => i).filter((i) => band[i] === meshes);
const held = (t: Table, band: number[], meshes: number) => band.map((b, i) => i).filter((i) => band[i] !== meshes);
const sum = (t: Table, of: 'kept' | 'total') => t.bins.reduce((n, b) => n + b[of], 0);
const binPlace = (t: Table) => t.bins.map(({ token, x, w, total }) => ({ token, x, w, total }));
const LABEL_GAP = 10;

group('the horizontal', () => {
  test('units: one per committed mesh plus the slot, clamped', () => {
    expect(unitWidth(1440, 0)).toBe(124);
    expect(unitWidth(1440, 4)).toBe(Math.floor((0.4 * 1440 - HOPPER) / 5));
    expect(unitWidth(900, 6)).toBe(72);
  });

  test('the pan runs to the right edge, at every width and stack', () => {
    const items = corpus(50);
    for (const width of [600, 899, 900, 1280, 1440, 2560]) {
      for (const committed of [0, 1, 3, 7]) {
        const t = layoutTable(input(items, { width, committed, band: bands(items, committed, 3) }));
        expect(t.geo.panX + t.geo.panW).toBe(width);
        expect(t.meshX).toHaveLength(committed + 1);
        if (width >= WIDE) {
          // Each standing mesh has a bay; with no draft the slot is a slim wire.
          expect(t.geo.slotW).toBe(SLOT_W);
          expect(t.geo.panX).toBe(HOPPER + committed * t.geo.unit + SLOT_W);
          t.meshX.forEach((x, m) => expect(x).toBe(HOPPER + m * t.geo.unit));
          // A draft opens the slot to a bay's width; the field gives up that room.
          const d = layoutTable(input(items, { width, committed, drafting: true, band: bands(items, committed + 1, 3) }));
          expect(d.geo.slotW).toBe(d.geo.unit);
          expect(d.geo.panX).toBe(HOPPER + (committed + 1) * d.geo.unit);
        }
      }
    }
  });
});

group('every grain', () => {
  test('is drawn: one target per conversation, in the corpus\'s order, at any size', () => {
    for (const n of [5, 2500, 20000]) {
      const items = corpus(n, DAY / 20);
      const t = layoutTable(input(items, { committed: 1, band: bands(items, 1, 3) }));
      expect(t.drawn).toBe(n);
      const g = targetsFor(t.seq)!;
      expect(g.n).toBe(n);
      expect(g.ids).toEqual(items.map((c) => c.id));
      // Every one somewhere on the table, visible.
      for (let i = 0; i < n; i++) {
        expect(g.x[i]!).toBeGreaterThan(0);
        expect(g.x[i]!).toBeLessThan(1440);
        expect(g.y[i]!).toBeGreaterThan(0);
        expect(g.y[i]!).toBeLessThan(900 - BAR);
        expect(g.a[i]!).toBeGreaterThan(0);
      }
    }
  });

  test('looks: size by tokens in four classes, a diamond for a sub-agent, hollow when unpriced', () => {
    const items = corpus(400).map((c, i) => ({ ...c, kin: i % 5 === 0 ? 'subagent' : '' }));
    const t = layoutTable(input(items));
    const g = targetsFor(t.seq)!;
    // A normal count: beads of 5, 7, 9 and 12 px.
    expect(g.beads).toBe(true);
    expect(new Set(Array.from(g.r).map((r) => r * 2))).toEqual(new Set(BEADS));
    const dense = targetsFor(layoutTable(input(corpus(NORMAL + 100, DAY / 12))).seq)!;
    expect(dense.beads).toBe(false);
    // Dense: the jewels are beads; every other grain keeps its square's size for its flight.
    expect(new Set(Array.from(dense.r).filter((_, i) => !(dense.f[i]! & JEWEL)).map((r) => r * 2))).toEqual(new Set([2, 3, 4, 6]));
    items.forEach((c, i) => {
      expect(Boolean(g.f[i]! & DIAMOND)).toBe(c.kin === 'subagent');
      expect(Boolean(g.f[i]! & HOLLOW)).toBe(c.cost === null);
    });
    // Past two thousand kept, a size smaller.
    const many = layoutTable(input(corpus(2500, DAY / 20)));
    const m = targetsFor(many.seq)!;
    expect(Math.max(...Array.from(m.r).filter((_, i) => !(m.f[i]! & JEWEL))) * 2).toBe(4);
  });

  test('held grains rest in their bay: inside its x-range, under its nameplate, on the floor, layered by lab', () => {
    const items = corpus(600);
    for (const [committed, drafting] of [[1, false], [3, false], [3, true], [6, false]] as const) {
      const meshes = committed + (drafting ? 1 : 0);
      const band = bands(items, meshes, 2);
      const t = layoutTable(input(items, { committed, drafting, band }));
      const g = targetsFor(t.seq)!;
      const { unit } = t.geo;
      const floor = t.geo.fieldY + t.geo.fieldH;
      const h = held(t, band, meshes);
      expect(h.length).toBeGreaterThan(0);
      for (const i of h) {
        const left = HOPPER + band[i]! * unit;
        expect(g.x[i]! - g.r[i]!).toBeGreaterThanOrEqual(left);
        expect(g.x[i]! + g.r[i]!).toBeLessThanOrEqual(left + unit - SCREEN);
        expect(g.y[i]! - g.r[i]!).toBeGreaterThanOrEqual(BAY_TOP);
        expect(g.y[i]!).toBeLessThanOrEqual(floor);
        expect(g.f[i]! & HELD).toBeTruthy();
        const byDraft = drafting && band[i] === committed;
        // Merged grains are dust in flight; a bead or a crest jewel is crisp.
        expect(g.a[i]).toBeCloseTo(byDraft ? DRAFT_ALPHA : g.f[i]! & MERGED ? HELD_ALPHA : BEAD_HELD_ALPHA, 5);
        expect(Boolean(g.f[i]! & DRAFT)).toBe(byDraft);
        expect(Boolean(g.f[i]! & MERGED) !== Boolean(g.f[i]! & JEWEL)).toBe(true);
      }
      // Layered by lab: a merged grain rests inside its own lab's layer of its bay's sediment.
      for (let b = 0; b < meshes; b++) {
        const body = g.strata.find((s) => s.bay === b)!;
        expect(body).toBeDefined();
        const rank = (i: number) => ({ 'ore.clay': 0, 'ore.jade': 1, 'ore.lapis': 2 } as Record<string, number>)[items[i]!.ore]!;
        for (const i of h.filter((i) => band[i] === b && g.f[i]! & MERGED)) {
          const up = body.base - g.y[i]!;
          expect(up).toBeGreaterThanOrEqual(extentAt(body, rank(i) - 1, g.x[i]!) - 1e-3);
          expect(up).toBeLessThanOrEqual(extentAt(body, rank(i), g.x[i]!) + 1e-3);
        }
      }
    }
  });
});

group('the heap', () => {
  test('dense: a true clock across; each grain in its time column, inside its lab\'s layer of the horizon', () => {
    const items = corpus(NORMAL + 300, DAY / 7);
    const t = layoutTable(input(items));
    const g = targetsFor(t.seq)!;
    const floor = t.geo.fieldY + t.geo.fieldH;
    expect(g.horizon).toBe(true);
    const body = g.strata.find((s) => s.key === 'pan')!;
    const merged = items.map((_, i) => i).filter((i) => g.f[i]! & MERGED);
    // Older is never to the right of newer.
    for (let k = 1; k < merged.length; k++) expect(g.x[merged[k]!]!).toBeLessThanOrEqual(g.x[merged[k - 1]!]! + 1e-3);
    const rank = (i: number) => ({ 'ore.clay': 0, 'ore.jade': 1, 'ore.lapis': 2 } as Record<string, number>)[items[i]!.ore]!;
    for (const i of merged) {
      const up = floor - g.y[i]!;
      expect(up).toBeGreaterThanOrEqual(extentAt(body, rank(i) - 1, g.x[i]!) - 0.05);
      expect(up).toBeLessThanOrEqual(extentAt(body, rank(i), g.x[i]!) + 0.05);
      expect(g.f[i]! & FIELD).toBeTruthy();
    }
    // The horizon leaves the top 30% of the band to its jewels.
    let crest = 0;
    for (let x = t.geo.panX; x < 1440; x++) crest = Math.max(crest, crestAt(body, x));
    expect(crest).toBeLessThanOrEqual(t.geo.fieldH * HORIZON_FILL + 1e-3);
    expect(crest).toBeGreaterThan(0);
  });

  test('a narrow strip\'s swarm is a strand, the parent lowest, its children above in spawn order, folded at eight', () => {
    const items = corpus(NORMAL - 100, DAY / 20);
    // c00010 spawned twelve children, started just after it.
    const parent = items[10]!;
    const swarm = Array.from({ length: 12 }, (_, k): Item => ({ ...parent, id: `kid${k}`, at: parent.at + (k + 1) * 60_000, parent: parent.id, kin: 'subagent' }));
    const all = [...items.slice(0, 10), ...swarm.reverse(), ...items.slice(10)];
    const t = layoutTable(input(all, { width: 700 }));
    const g = targetsFor(t.seq)!;
    const at = (id: string) => all.findIndex((c) => c.id === id);
    const p = at(parent.id);
    const kids = Array.from({ length: 12 }, (_, k) => at(`kid${k}`));
    expect(g.strandOf[p]).toBeGreaterThanOrEqual(0);
    const s = g.strandOf[p]!;
    const strand = Array.from(g.strand.slice(g.strandStart[s]!, g.strandStart[s + 1]!));
    expect(strand).toEqual([p, ...kids]);
    // Up the parent's column, then down the next.
    for (let k = 1; k < FOLD; k++) {
      expect(g.x[strand[k]!]).toBe(g.x[p]!);
      expect(g.y[strand[k]!]!).toBeLessThan(g.y[strand[k - 1]!]!);
    }
    expect(g.x[strand[FOLD]!]!).toBeCloseTo(g.x[p]! + t.pitch, 3);
    for (let k = FOLD + 1; k < strand.length; k++) expect(g.y[strand[k]!]!).toBeGreaterThan(g.y[strand[k - 1]!]!);
  });

  test('a draft never changes the strata or the band: they stand on what the committed meshes pass', () => {
    const items = corpus(800, DAY / 5);
    const stack = bands(items, 2, 4);
    const draft = (pick: (i: number) => boolean) => stack.map((m, i) => (m < 2 ? m : pick(i) ? 2 : 3));
    for (const arrange of ['when', 'plate', 'ws', 'via', 'by']) {
      const a = layoutTable(input(items, { committed: 2, arrange, band: stack }));
      const b = layoutTable(input(items, { committed: 2, drafting: true, arrange, band: draft((i) => i % 3 === 0) }));
      // The slot opens, so the field is narrower: the same strata, the same totals.
      const strata = (t: Table) => t.bins.map(({ token, total }) => ({ token, total }));
      expect(strata(b)).toEqual(strata(a));
      expect(b.geo.fieldH).toBe(a.geo.fieldH);
      expect(b.geo.listY).toBe(a.geo.listY);
      expect(sum(b, 'kept')).toBe(draft((i) => i % 3 === 0).filter((m) => m === 3).length);
    }
  });

  test('dense: typing a draft never recomputes the heap; a commit does', () => {
    let reads = 0;
    const items: Item[] = corpus(NORMAL * 2, DAY / 20).map((c) => {
      const at = c.at;
      return { ...c, get at() { reads++; return at; } };
    });
    const stack = bands(items, 1, 3);
    const base = stack.filter((m) => m >= 1).length;
    layoutTable(input(items, { committed: 1, band: stack }));
    reads = 0;
    const draft = stack.map((m, i) => (m < 1 ? m : i % 2 === 0 ? 1 : 2));
    layoutTable(input(items, { committed: 1, drafting: true, band: draft }));
    // The draft opened its bay (a new field width); its next keystroke reads each start time
    // twice (its clock and its ruler) and the heap's units not at all.
    reads = 0;
    layoutTable(input(items, { committed: 1, drafting: true, band: stack.map((m, i) => (m < 1 ? m : i % 3 === 0 ? 1 : 2)) }));
    expect(reads).toBe(2 * base);
    reads = 0;
    layoutTable(input(items, { committed: 2, band: draft }));
    expect(reads).toBeGreaterThan(2 * draft.filter((m) => m >= 2).length);
  });

  test('a normal count is beads in mounds: room between neighbours, inside the band, no spikes', () => {
    const items = corpus(521, DAY / 14);
    const t = layoutTable(input(items));
    const g = targetsFor(t.seq)!;
    expect(g.beads).toBe(true);
    const floor = t.geo.fieldY + t.geo.fieldH;
    const cells = new Set<string>();
    for (let i = 0; i < items.length; i++) {
      expect(g.y[i]!).toBeGreaterThan(t.geo.fieldY);
      expect(g.y[i]!).toBeLessThan(floor);
      cells.add(`${g.x[i]},${g.y[i]}`);
    }
    expect(cells.size).toBe(items.length);
    for (let i = 0; i < items.length; i++) expect(2 * g.r[i]! + BEAD_GAP).toBeLessThanOrEqual(t.pitch + 1e-6);
    const heights = new Map<number, number>();
    for (let i = 0; i < items.length; i++) heights.set(g.x[i]!, Math.max(heights.get(g.x[i]!) ?? 0, Math.round((floor - g.y[i]!) / t.pitch + 0.5)));
    const xs = [...heights.keys()].sort((a, b) => a - b);
    for (let k = 1; k < xs.length; k++) if (Math.abs(xs[k]! - xs[k - 1]! - t.pitch) < 0.01) expect(Math.abs(heights.get(xs[k]!)! - heights.get(xs[k - 1]!)!)).toBeLessThanOrEqual(3);
  });

  test('a normal count\'s swarm is a bunch: parent at its foot, children packed beside and above it', () => {
    const items = corpus(60, DAY / 2);
    const parent = items[10]!;
    const swarm = Array.from({ length: 12 }, (_, k): Item => ({ ...parent, id: `kid${k}`, at: parent.at + (k + 1) * 60_000, parent: parent.id, kin: 'subagent' }));
    const all = [...items.slice(0, 10), ...swarm.reverse(), ...items.slice(10)];
    const t = layoutTable(input(all));
    const g = targetsFor(t.seq)!;
    const p = all.findIndex((c) => c.id === parent.id);
    const s = g.strandOf[p]!;
    const strand = Array.from(g.strand.slice(g.strandStart[s]!, g.strandStart[s + 1]!));
    expect(strand[0]).toBe(p);
    expect(strand).toHaveLength(13);
    // At the foot: nothing of its swarm rests lower than it.
    expect(Math.max(...strand.map((i) => g.y[i]! + g.r[i]!))).toBeLessThanOrEqual(g.y[p]! + g.r[p]! + 1);
    // Packed: every child touches another bead of its swarm, and the bunch is not a ribbon.
    for (const i of strand.slice(1)) {
      const gap = Math.min(...strand.filter((o) => o !== i).map((o) => Math.hypot(g.x[i]! - g.x[o]!, g.y[i]! - g.y[o]!) - g.r[i]! - g.r[o]!));
      expect(gap).toBeLessThan(4);
    }
    expect(new Set(strand.map((i) => Math.round(g.x[i]!))).size).toBeGreaterThan(5);
  });

  test('the ruler: every period across the clock, the finest at least 16 px wide, its month said once', () => {
    const items = corpus(30, DAY);
    const t = layoutTable(input(items));
    expect(t.bins.every((b) => /^on:\d{4}-\d{2}-\d{2}$/.test(b.token))).toBe(true);
    expect(t.bins[0]!.token).toBe('on:2026-10-29');
    expect(t.bins.at(-1)!.token).toBe('on:2026-11-29');
    for (let i = 1; i < t.bins.length; i++) expect(t.bins[i]!.x).toBeGreaterThan(t.bins[i - 1]!.x);
    expect(t.bins.filter((b) => /[a-z]/i.test(b.label)).map((b) => b.label)).toEqual(['30 Oct', '1 Nov']);
    const named = t.bins.filter((b) => b.label !== '');
    for (let i = 1; i < named.length; i++) expect(named[i]!.x).toBeGreaterThanOrEqual(named[i - 1]!.x + named[i - 1]!.label.length * LABEL_CHAR);
    // A year: weeks.
    const year = layoutTable(input(corpus(2000, DAY / 5.5)));
    expect(year.bins.every((b) => /^on:\d{4}-W\d{2}$/.test(b.token))).toBe(true);
    expect(sum(year, 'total')).toBe(2000);
  });
});

group('the plate', () => {
  test('start time across, log cost up on a scale fixed per corpus, the unpriced in the gutter', () => {
    const items = corpus(300);
    const t = layoutTable(input(items, { arrange: 'plate' }));
    const g = targetsFor(t.seq)!;
    const floor = t.geo.fieldY + t.geo.fieldH;
    expect(t.arrange).toBe('plate');
    for (let i = 0; i < items.length; i++) {
      const c = items[i]!;
      if (c.cost === null) expect(g.y[i]!).toBe(floor - GUTTER / 2);
      else expect(g.y[i]!).toBeLessThan(floor - GUTTER);
    }
    const priced = items.map((c, i) => i).filter((i) => items[i]!.cost !== null && items[i]!.cost! > 0.01);
    for (const a of priced) for (const b of priced.slice(0, 20)) if (items[a]!.cost! > items[b]!.cost!) expect(g.y[a]!).toBeLessThan(g.y[b]!);
    // A $10 conversation sits at the same height whatever is kept.
    const narrowed = layoutTable(input(items, { arrange: 'plate', committed: 1, band: items.map((_, i) => (i % 2 ? 1 : 0)) }));
    const n = targetsFor(narrowed.seq)!;
    const ten = items.findIndex((c, i) => c.cost === 9 && i % 2 === 1);
    expect(n.y[ten]).toBe(g.y[ten]);
    // The decades are meshes; after them the unpriced gutter's `–` (A5), which has no token: it is not one.
    expect(t.decades.map((d) => d.token)).toEqual(['$>0.01', '$>0.1', '$>1', '$>10', '']);
    expect(t.decades.map((d) => d.label)).toEqual(['$.01', '$.1', '$1', '$10', '–']);
    expect(t.decades[4]!.y).toBeGreaterThan(t.decades[0]!.y);
  });

  test('trails run to the end time; a resumed session is a short tail; combs at rest only past a normal count', () => {
    const items = corpus(40, DAY / 2).map((c, i) => (i === 9 ? { ...c, ended: c.at + 3 * DAY } : c));
    const parent = items[5]!;
    const all = [...items.slice(0, 5), { ...parent, id: 'kid', at: parent.at + 600_000, parent: parent.id, kin: 'subagent' }, ...items.slice(5)];
    const t = layoutTable(input(all, { arrange: 'plate' }));
    const g = targetsFor(t.seq)!;
    for (let i = 0; i < all.length; i++) if (g.trail[i]! > 0) expect(g.trail[i]!).toBeGreaterThanOrEqual(g.x[i]! + 3);
    // Item 9 (now at 10) ran three days: resumed, so a short tail.
    expect(all[10]!.ended - all[10]!.at).toBeGreaterThan(RESUMED_MS);
    expect(g.trail[10]! - g.x[10]!).toBeCloseTo(TAIL, 3);
    expect(Array.from(g.tethers)).toEqual([]);
    const big = corpus(NORMAL + 40, DAY / 20);
    const p = big[5]!;
    const many = [...big.slice(0, 5), { ...p, id: 'kid', at: p.at + 60_000, parent: p.id, kin: 'subagent' }, ...big.slice(5)];
    expect(Array.from(targetsFor(layoutTable(input(many, { arrange: 'plate' })).seq)!.tethers)).toEqual([6, 5]);
  });
});

group('facets', () => {
  test('workspaces by size, the tail as one other, kept grains in their bin', () => {
    const items = corpus(400, DAY / 4, 30);
    const band = bands(items, 2, 3);
    const t = layoutTable(input(items, { arrange: 'ws', committed: 2, band }));
    const g = targetsFor(t.seq)!;
    // A10: the new-strata zone's label (FRESH_TOKEN) follows the compartments; `other` is the last of them.
    const comps = t.bins.filter((b) => b.token !== '+new');
    expect(comps.at(-1)!.token).toBe('');
    expect(comps.length).toBeLessThanOrEqual(WS_NAMED + 1);
    for (let i = 1; i < comps.length - 1; i++) expect(comps[i]!.total).toBeLessThanOrEqual(comps[i - 1]!.total);
    const cells = new Set(kept(t, band, 2).map((i) => `${g.x[i]},${g.y[i]}`));
    expect(cells.size).toBe(kept(t, band, 2).length);
    for (const i of kept(t, band, 2)) expect(t.bins.some((b) => g.x[i]! > b.x && g.x[i]! < b.x + b.w)).toBe(true);
    expect(t.bins.every((b) => b.label.length * LABEL_CHAR <= b.w + t.pitch)).toBe(true);
  });

  test('services and labs carry their marks', () => {
    const items = corpus(200);
    const via = layoutTable(input(items, { arrange: 'via' }));
    expect(via.bins.map((b) => b.token)).toEqual([...HARNESSES].sort().map((h) => `via:${h}`));
    expect(via.bins[1]!.label).toBe('Claude Code');
    expect(layoutTable(input(items, { arrange: 'sideways' })).arrange).toBe('when');
  });

  test('rows to fit', () => {
    expect(rowsToFit([10, 10], 1, 100)).toBe(1);
    expect(rowsToFit([40, 40], 1, 21)).toBe(4);
    expect(rowsToFit([5], 2, 1)).toBe(Infinity);
  });
});

group('screens and solids', () => {
  test('one screen per unit, keyed without its sign; the slot empty or the draft dashed; the weave names the test', () => {
    const items = corpus(100);
    const specs = ['in:ws1', '-sqlite', '$>5', '7d'].map(parseMesh);
    const t = layoutTable(input(items, { committed: 3, drafting: true, band: bands(items, 4, 3), specs, stack: 'in:ws1|-sqlite|$>5', draft: '7d' }));
    const g = targetsFor(t.seq)!;
    expect(g.screens.map((s) => s.key)).toEqual(['in:ws1', 'sqlite', '$>5', ' slot']);
    expect(g.screens.map((s) => s.weave)).toEqual([WEAVE.facet, WEAVE.words, WEAVE.plate, WEAVE.time]);
    expect(g.screens.map((s) => s.negate)).toEqual([false, true, false, false]);
    expect(g.screens.map((s) => s.draft)).toEqual([false, false, false, true]);
    g.screens.forEach((s, m) => expect(s.x).toBe(HOPPER + m * t.geo.unit + t.geo.unit - SCREEN));
    const idle = targetsFor(layoutTable(input(items, { committed: 0 })).seq)!;
    expect(idle.screens).toHaveLength(1);
    expect(idle.screens[0]!.empty).toBe(true);
  });

  test('the stage\'s floor is the wall; the list is below the stage and out of every flight', () => {
    const items = corpus(50);
    const t = layoutTable(input(items, { committed: 1, band: bands(items, 1, 2), tray: true }));
    const g = targetsFor(t.seq)!;
    const floor = t.geo.fieldY + t.geo.fieldH;
    expect(g.solids).toEqual([{ x0: 0, y0: floor, x1: 1440, y1: 900 - BAR + 400 }]);
    expect(t.geo.listY).toBeGreaterThan(floor);
    expect(g.stageH).toBe(t.geo.stageH);
    // No grain rests under a wall.
    for (let i = 0; i < items.length; i++) for (const s of g.solids) expect(g.y[i]! < s.y0 || g.x[i]! < s.x0).toBe(true);
  });
});

group('reading', () => {
  test('kept grains make a spine beside the rail; the field folds away', () => {
    const items = corpus(120);
    const band = bands(items, 1, 3);
    const open = items[5]!.id;
    const t = layoutTable(input(items, { committed: 1, band, openId: open }));
    const g = targetsFor(t.seq)!;
    expect(t.geo.fieldH).toBe(0);
    // Reading, the stage is a ribbon and the reader has the rest.
    expect(t.geo.listY).toBe(RIBBON_H);
    const k = kept(t, band, 1);
    for (const i of k) {
      expect(g.x[i]).toBe(t.geo.panX + 14);
      expect(g.r[i]).toBe(items[i]!.id === open ? 3 : 1);
    }
    expect(g.y[k[0]!]).toBe(HEAD + 16);
    for (let j = 1; j < k.length; j++) expect(g.y[k[j]!]!).toBeGreaterThan(g.y[k[j - 1]!]!);
    for (const i of held(t, band, 1)) expect(g.x[i]!).toBeLessThan(t.geo.panX);
  });
});

group('the narrow strip', () => {
  test('the strip is the field alone; held grains leave it toward their chips and fade', () => {
    const items = corpus(3000, DAY / 10);
    const band = bands(items, 2, 3);
    const t = layoutTable(input(items, { width: 390, height: 844, committed: 2, band }));
    const g = targetsFor(t.seq)!;
    expect(t.geo.wide).toBe(false);
    expect(t.geo.stripH).toBe(STRIP_H);
    expect(g.mode).toBe('strip');
    expect(g.screens).toEqual([]);
    for (let i = 0; i < items.length; i++) {
      if (band[i]! < 2) {
        // Up and to the left, out of the strip, transparent.
        expect(g.y[i]!).toBeLessThan(0);
        expect(g.a[i]).toBe(0);
        continue;
      }
      expect(g.x[i]!).toBeGreaterThanOrEqual(0);
      expect(g.x[i]!).toBeLessThanOrEqual(390 - 32);
      expect(g.y[i]!).toBeGreaterThanOrEqual(0);
      expect(g.y[i]!).toBeLessThanOrEqual(STRIP_H);
    }
});
});

test('the vertical: the field band is fixed, so a refit never moves the list', () => {
  for (const n of [3, 100, 20000]) {
    const t = layoutTable(input(corpus(n, DAY / 30)));
    expect(t.geo.height).toBe(900 - BAR);
    expect(t.geo.fieldY).toBe(HEAD + ASSAY_H + ASSAY_GAP);
    expect(t.geo.fieldH).toBe(FIELD_H);
    expect(t.geo.stageH).toBe(t.geo.fieldY + FIELD_H + AXIS_H + STAGE_FOOT);
    expect(t.geo.stageH).toBeLessThanOrEqual(260);
    expect(t.geo.listY).toBe(t.geo.stageH + LIST_GAP);
  }
});

test('fitLabels: a stratum that keeps anything loses its label only to a month or to one that keeps as much', () => {
  const bins = [
    { x: 0, w: 10, label: '1 Nov', mark: '', kept: 1, total: 1 },
    { x: 10, w: 10, label: '2', mark: '', kept: 5, total: 5 },
    { x: 60, w: 10, label: '3', mark: '', kept: 0, total: 0 },
  ];
  expect(fitLabels(bins, 'when', 10)).toEqual(['1 Nov', '', '3']);
  void LABEL_GAP;
});

test('no ruler label crosses the axis\'s edges: the last month is dropped, not clipped to "DE"', () => {
  expect(clipLabel(1395, 'Dec', 200, 1412)).toBe('');
  expect(clipLabel(1380, 'Dec', 200, 1412)).toBe('Dec');
  expect(clipLabel(190, 'Jun', 200, 1412)).toBe('');
  for (const n of [300, 2000, 20000]) {
    const t = layoutTable(input(corpus(n, DAY / 9)));
    for (const b of t.bins) if (b.label !== '') expect(b.x + b.label.length * LABEL_CHAR).toBeLessThanOrEqual(1440 - PAD + 2);
  }
});
