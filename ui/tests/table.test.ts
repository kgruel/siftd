import { describe as group, expect, test } from 'bun:test';
import {
  BAR, DENSE, FIELD_SCALE, GRAIN, HEAD, HOPPER, LABEL_CHAR, MAX_GRAINS, PAD, ROWS_MAX, SCREEN, WIDE, WS_NAMED,
  layoutTable, rowsToFit, sizer, unitWidth, type Item, type Table, type TableInput,
} from '../lib/table';

const DAY = 86_400_000;
const NOW = Date.parse('2026-11-28T12:00:00Z');
const HARNESSES = ['claude_code', 'codex_cli', 'antigravity_cli', 'pi_agent'];
const VENDORS = ['anthropic', 'openai', 'google'];

/** `n` conversations, newest first, one every `every` ms, over a few workspaces, harnesses and labs. */
function corpus(n: number, every = DAY / 3, workspaces = 5): Item[] {
  return Array.from({ length: n }, (_, i) => ({
    id: `c${String(i).padStart(5, '0')}`,
    at: NOW - i * every,
    name: `ws${i % workspaces}`,
    harness: HARNESSES[i % HARNESSES.length]!,
    vendor: VENDORS[i % VENDORS.length]!,
    tokens: (i % 10) * 1000,
    ore: 'ore.clay',
    opening: i % 7 === 0 ? '' : `opening ${i}`,
  }));
}

function input(items: Item[], over: Partial<TableInput> = {}): TableInput {
  return {
    width: 1440, height: 900, committed: 0, drafting: false, items, band: items.map(() => 0),
    openId: '', arrange: 'when', offset: 0, epoch: NOW, sizeOf: sizer(items.map((c) => c.tokens)), ...over,
  };
}

/** A stack's bands: every `k`th held, by each mesh in turn; the rest kept. */
function bands(items: Item[], meshes: number, k: number, shift = 0): number[] {
  return items.map((_, i) => ((i + shift) % k === 0 && meshes > 0 ? Math.floor((i + shift) / k) % meshes : meshes));
}

/** Conversations on days of November 2026, `counts[day]` on each, newest first. */
function days(counts: Record<number, number>): Item[] {
  const out: Item[] = [];
  for (const [day, n] of Object.entries(counts).sort((a, b) => Number(b[0]) - Number(a[0]))) {
    for (let k = 0; k < n; k++) {
      out.push({ id: `d${day}-${k}`, at: Date.UTC(2026, 10, Number(day), 20 - k), name: 'ws0', harness: 'claude_code', vendor: 'anthropic', tokens: 1000, ore: 'ore.clay', opening: 'x' });
    }
  }
  return out;
}

const keptOf = (t: Table, band: number[], meshes: number) => t.grains.filter((_, i) => band[i] === meshes);
const heldOf = (t: Table, band: number[], meshes: number) => t.grains.map((g, i) => ({ g, b: band[i]! })).filter((x) => x.b !== meshes);
/** Where the strata stand: everything but how much is kept, and the labels that follow it. */
const binPlace = (t: Table) => t.bins.map(({ token, x, w, mark, total }) => ({ token, x, w, mark, total }));
const sum = (t: Table, of: 'kept' | 'total') => t.bins.reduce((n, b) => n + b[of], 0);
/** fitLabels' gap after a name. */
const LABEL_GAP = 10;
const reach = (b: Table['bins'][number], text: string) => [b.x, b.x + text.length * LABEL_CHAR + LABEL_GAP] as const;

group('the horizontal', () => {
  test('units: one per committed mesh plus the slot, clamped', () => {
    expect(unitWidth(1440, 0)).toBe(116);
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
          expect(t.geo.panX).toBe(HOPPER + (committed + 1) * t.geo.unit);
          t.meshX.forEach((x, m) => expect(x).toBe(HOPPER + m * t.geo.unit));
        }
      }
    }
  });

  test('narrow: no grains and no positions, everything else filled', () => {
    const items = corpus(40);
    const t = layoutTable(input(items, { width: 600, committed: 2, band: bands(items, 2, 3) }));
    expect(t.geo.wide).toBe(false);
    expect(t.grains).toEqual([]);
    expect(t.meshX).toEqual([0, 0, 0]);
    expect(t.bins.length).toBeGreaterThan(0);
    expect(t.bins.every((b) => b.x === 0 && b.w === 0 && b.total > 0)).toBe(true);
    expect(t.geo.panX).toBe(0);
    expect(t.geo.panW).toBe(600);
    expect(t.geo.fieldH).toBeGreaterThan(0);
    expect(t.geo.listY).toBe(t.geo.fieldY + t.geo.fieldH + t.geo.axisH + 12);
  });
});

group('grains', () => {
  test('keep the corpus\'s order whatever pile they are in', () => {
    const items = corpus(300);
    const ids = items.map((c) => c.id);
    const layouts = [
      layoutTable(input(items)),
      layoutTable(input(items, { committed: 1, band: bands(items, 1, 2) })),
      layoutTable(input(items, { committed: 2, band: bands(items, 2, 3, 1) })),
      layoutTable(input(items, { committed: 2, drafting: true, band: bands(items, 3, 2) })),
      layoutTable(input(items, { committed: 2, band: bands(items, 2, 3), openId: items[4]!.id })),
      layoutTable(input(items, { arrange: 'via' })),
    ];
    for (const t of layouts) expect(t.grains.map((g) => g.id)).toEqual(ids);
  });

  test('only the newest MAX_GRAINS are drawn', () => {
    const items = corpus(MAX_GRAINS + 300, DAY / 20);
    const t = layoutTable(input(items));
    expect(t.grains).toHaveLength(MAX_GRAINS);
    expect(t.drawn).toBe(MAX_GRAINS);
    expect(t.grains.at(-1)!.id).toBe(items[MAX_GRAINS - 1]!.id);
  });

  test('lanes, delays and labels', () => {
    const items = corpus(50);
    const t = layoutTable(input(items));
    expect(t.grains.map((g) => g.lane).slice(0, 4)).toEqual([0, 1, 2, 0]);
    expect(t.grains[41]!.d).toBe((41 % 3) * 40 + (41 % 40) * 2);
    // The last grain sets off within 160 ms, so a pour of 440 ms ends inside 600.
    expect(Math.max(...layoutTable(input(corpus(300))).grains.map((g) => g.d))).toBe(2 * 40 + 39 * 2);
    expect(t.grains[1]!.label).toBe('ws1 · opening 1');
    expect(t.grains[0]!.label).toBe('ws0 · 12:00');
  });

  test('held grains are dust in their bay: inside its x-range, under the head, on the floor', () => {
    const items = corpus(600);
    for (const [committed, drafting] of [[1, false], [3, false], [3, true], [6, false]] as const) {
      const meshes = committed + (drafting ? 1 : 0);
      const band = bands(items, meshes, 2);
      const t = layoutTable(input(items, { committed, drafting, band }));
      const { unit } = t.geo;
      const tableH = 900 - BAR;
      const held = heldOf(t, band, meshes);
      expect(held.length).toBeGreaterThan(0);
      for (const { g, b } of held) {
        const left = HOPPER + b * unit;
        expect(g.x).toBeGreaterThanOrEqual(left);
        expect(g.x + GRAIN).toBeLessThanOrEqual(left + unit - SCREEN);
        expect(g.y).toBeGreaterThanOrEqual(HEAD);
        expect(g.y + GRAIN / 2).toBeLessThanOrEqual(tableH - 14);
        expect(g.o).toBe(0.4);
        expect([0.4, 0.3]).toContain(g.s);
      }
      if (drafting) {
        // What the draft holds rests in the slot's bay.
        const slot = held.filter((h) => h.b === committed);
        expect(slot.length).toBeGreaterThan(0);
        for (const { g } of slot) expect(g.x).toBeGreaterThanOrEqual(t.meshX[committed]!);
      }
    }
  });

  test('a pile too tall for its bay goes finer, then shares its top row', () => {
    const items = corpus(2000, DAY / 10);
    const band = items.map(() => 0);
    for (const height of [900, 400]) {
      const t = layoutTable(input(items, { committed: 1, band, height }));
      for (const g of t.grains) expect(g.y).toBeGreaterThanOrEqual(HEAD);
      expect(t.grains[0]!.s).toBe(0.3);
    }
    const small = layoutTable(input(items.slice(0, 20), { committed: 1, band: band.slice(0, 20) }));
    expect(small.grains[0]!.s).toBe(0.4);
    // From the screen side: the first held grain is the rightmost of the floor row.
    const right = Math.max(...small.grains.filter((g) => g.y === small.grains[0]!.y).map((g) => g.x));
    expect(small.grains[0]!.x).toBe(right);
  });
});

group('the field', () => {
  test('kept grains never share a cell, and sit in their bin, in the field', () => {
    for (const n of [40, 500, 1500, MAX_GRAINS]) {
      const items = corpus(n, DAY / 4);
      for (const arrange of ['when', 'ws', 'via', 'by']) {
        const band = bands(items, 2, 3);
        const t = layoutTable(input(items, { committed: 2, band, arrange }));
        const kept = keptOf(t, band, 2);
        const cells = new Set(kept.map((g) => `${g.x},${g.y}`));
        expect(cells.size).toBe(kept.length);
        for (const g of kept) {
          const cx = g.x + GRAIN / 2, cy = g.y + GRAIN / 2;
          expect(cy).toBeGreaterThan(t.geo.fieldY);
          expect(cy).toBeLessThan(t.geo.fieldY + t.geo.fieldH);
          expect(t.bins.some((b) => cx > b.x && cx < b.x + b.w)).toBe(true);
          expect(g.o).toBe(1);
        }
        expect(sum(t, 'kept')).toBe(kept.length);
        // The strata count what passes the committed meshes, among the drawn.
        expect(sum(t, 'total')).toBe(band.slice(0, MAX_GRAINS).filter((m) => m >= 2).length);
      }
    }
  });

  test('a draft never moves a stratum: the strata stand on what the committed meshes pass', () => {
    const items = corpus(800, DAY / 5);
    const stack = bands(items, 2, 4);
    // A draft holds some of what reaches it (band 2) and keeps the rest (band 3).
    const draft = (pick: (i: number) => boolean) => stack.map((m, i) => (m < 2 ? m : pick(i) ? 2 : 3));
    for (const arrange of ['when', 'ws', 'via', 'by']) {
      const a = layoutTable(input(items, { committed: 2, arrange, band: stack }));
      const b = layoutTable(input(items, { committed: 2, drafting: true, arrange, band: draft((i) => i % 3 === 0) }));
      const c = layoutTable(input(items, { committed: 2, drafting: true, arrange, band: draft((i) => i % 5 !== 1) }));
      expect(binPlace(b)).toEqual(binPlace(a));
      expect(binPlace(c)).toEqual(binPlace(a));
      expect(b.geo.fieldH).toBe(a.geo.fieldH);
      // With no draft all of a stratum is kept; a draft takes grains out of it.
      expect(a.bins.map((x) => x.kept)).toEqual(a.bins.map((x) => x.total));
      expect(sum(b, 'kept')).toBe(draft((i) => i % 3 === 0).filter((m) => m === 3).length);
      expect(b.bins.map((x) => x.kept)).not.toEqual(c.bins.map((x) => x.kept));
    }
  });

  test('a commit refits the field to what passes it; nothing passing, no strata', () => {
    // A hundred days: weeks for the whole archive.
    const items = corpus(300, DAY / 3);
    expect(layoutTable(input(items)).bins[0]!.token).toMatch(/^on:\d{4}-W\d{2}$/);
    // One mesh holds all but the last twenty days: the field is those days.
    const recent = items.map((c) => (c.at > NOW - 20 * DAY ? 1 : 0));
    const t = layoutTable(input(items, { committed: 1, band: recent }));
    expect(t.bins.every((b) => /^on:\d{4}-\d{2}-\d{2}$/.test(b.token))).toBe(true);
    expect(t.bins[0]!.token).toBe('on:2026-11-08');
    expect(t.bins.at(-1)!.token).toBe('on:2026-11-28');
    expect(sum(t, 'total')).toBe(recent.filter((m) => m === 1).length);
    expect(sum(t, 'kept')).toBe(sum(t, 'total'));
    // The grains go there.
    for (const g of keptOf(t, recent, 1)) expect(t.bins.some((b) => g.x + GRAIN / 2 > b.x && g.x + GRAIN / 2 < b.x + b.w)).toBe(true);

    // Workspaces, services and labs: only the ones in it.
    const two = items.map((c) => (c.name === 'ws1' || c.name === 'ws3' ? 1 : 0));
    expect(layoutTable(input(items, { committed: 1, arrange: 'ws', band: two })).bins.map((b) => b.token)).toEqual(['ws:ws1', 'ws:ws3']);
    const codex = items.map((c) => (c.harness === 'codex_cli' ? 1 : 0));
    expect(layoutTable(input(items, { committed: 1, arrange: 'via', band: codex })).bins.map((b) => b.token)).toEqual(['via:codex_cli']);

    for (const arrange of ['when', 'ws', 'via', 'by']) {
      const none = layoutTable(input(items, { committed: 1, arrange, band: items.map(() => 0) }));
      expect(none.bins).toEqual([]);
      expect(none.grains.every((g) => g.o === 0.4)).toBe(true);
      // A draft over nothing is nothing too.
      expect(layoutTable(input(items, { committed: 1, drafting: true, arrange, band: items.map(() => 0) })).bins).toEqual([]);
    }
  });

  test('typing a draft never recomputes the strata; a commit does', () => {
    let reads = 0;
    // Every opening is said, so only the strata read when a conversation began.
    const items: Item[] = corpus(300).map((c) => {
      const at = c.at;
      return { ...c, opening: 'x', get at() { reads++; return at; } };
    });
    const stack = bands(items, 1, 3);
    for (const arrange of ['when', 'ws']) {
      layoutTable(input(items, { committed: 1, arrange, band: stack }));
      reads = 0;
      for (const k of [2, 3, 7]) {
        layoutTable(input(items, { committed: 1, drafting: true, arrange, band: stack.map((m, i) => (m < 1 ? m : i % k === 0 ? 1 : 2)) }));
      }
      layoutTable(input(items, { committed: 1, arrange, band: stack }));
      expect(reads).toBe(0);
    }
    // The draft committed: a new base set, new strata.
    layoutTable(input(items, { committed: 2, band: stack.map((m, i) => (m < 1 ? m : i % 2 === 0 ? 1 : 2)) }));
    expect(reads).toBeGreaterThan(0);
  });

  test('pitch and size by how many are drawn', () => {
    const few = corpus(DENSE);
    const t = layoutTable(input(few));
    expect(t.pitch).toBe(12);
    expect(new Set(t.grains.map((g) => g.s))).toEqual(new Set(FIELD_SCALE[12]));
    const many = corpus(DENSE + 1);
    const u = layoutTable(input(many));
    expect(u.pitch).toBe(8);
    expect(new Set(u.grains.map((g) => g.s))).toEqual(new Set(FIELD_SCALE[8]));
  });

  test('rows: the fewest from 2 to 8 that fit side by side', () => {
    expect(rowsToFit([10, 10], 1, 100)).toBe(2);
    expect(rowsToFit([40, 40], 1, 21)).toBe(4); // 10 + 1 + 10
    expect(rowsToFit([5], 2, 1)).toBe(Infinity);
    const t = layoutTable(input(corpus(60)));
    expect(t.rows).toBeGreaterThanOrEqual(2);
    expect(t.rows).toBeLessThanOrEqual(ROWS_MAX);
    expect(t.geo.fieldH).toBe(t.rows * t.pitch);
  });

  test('when: periods oldest at the left, the finest that fits, empty ones skipped', () => {
    const items = corpus(30, DAY); // 30 days, one a day
    const t = layoutTable(input(items));
    expect(t.bins[0]!.token).toBe('on:2026-10-30');
    expect(t.bins.at(-1)!.token).toBe('on:2026-11-28');
    for (let i = 1; i < t.bins.length; i++) expect(t.bins[i]!.x).toBeGreaterThan(t.bins[i - 1]!.x);
    // A day goes by its number; the month is said once, day first, and a name that would run into it gives way.
    expect(t.bins.slice(0, 4).map((b) => b.label)).toEqual(['30', '', '1 Nov', '']);
    expect(t.bins.at(-1)!.label).toBe('28');
    expect(t.bins[0]!.title).toBe('30 Oct 2026 · 1 of 1 kept');

    // Two clumps a year apart: no bins for the empty months between.
    const gap = [...corpus(5, DAY), ...corpus(5, DAY).map((c, i) => ({ ...c, id: `old${i}`, at: c.at - 365 * DAY }))];
    const g = layoutTable(input(gap));
    expect(g.bins.length).toBe(10);

    // Two years of a conversation an hour cannot be days side by side: it coarsens.
    const long = corpus(MAX_GRAINS, 7 * 3_600_000);
    const c = layoutTable(input(long, { committed: 3, band: long.map(() => 3) }));
    expect(c.bins[0]!.token).not.toMatch(/^on:\d{4}-\d{2}-\d{2}$/);
    expect(c.bins.every((b) => b.token.startsWith('on:'))).toBe(true);
  });

  test('week bins are ISO weeks, labelled with the day they start on', () => {
    // 100 days, three a day: too many days for 101 columns, but 15 weeks fit in four rows.
    const items = corpus(300, DAY / 3);
    const t = layoutTable(input(items));
    expect(t.rows).toBe(4);
    expect(t.bins.map((b) => b.token)).toEqual(Array.from({ length: 15 }, (_, i) => `on:2026-W${String(34 + i).padStart(2, '0')}`));
    expect(t.bins[0]!.title).toBe('week 34, 2026 · 10 of 10 kept');
    // Mondays 17 Aug, 24 Aug, 31 Aug, 7 Sep … : the month on the first week that starts in it, and no name over another.
    const labels = t.bins.map((b) => b.label);
    expect(labels.slice(0, 5)).toEqual(['17 Aug', '', '31', '7 Sep', '14']);
    expect(labels.filter((l) => /[a-z]/i.test(l))).toEqual(['17 Aug', '7 Sep', '5 Oct', '2 Nov']);
    const named = t.bins.filter((b) => b.label !== '');
    for (let i = 1; i < named.length; i++) expect(named[i]!.x).toBeGreaterThanOrEqual(named[i - 1]!.x + named[i - 1]!.label.length * LABEL_CHAR);
  });

  test('day labels: the month once, then the most kept first', () => {
    // A busy 1st, then a quiet day just left of each busy one: each quiet day's
    // number would run into its neighbour's.
    const items = days({ 1: 6, 10: 1, 11: 6, 12: 1, 13: 6, 14: 1, 15: 6 });
    const t = layoutTable(input(items));
    expect(t.bins.map((b) => b.token.slice(-2))).toEqual(['01', '10', '11', '12', '13', '14', '15']);
    // Placed left to right, the quiet days would take every busy day's label.
    expect(t.bins.map((b) => b.label)).toEqual(['1 Nov', '', '11', '', '13', '', '15']);

    // A draft that holds all of the 1st and the 10th: the month goes to the first day
    // that keeps anything, an empty day wins nothing, and no stratum moves.
    const empty = (c: Item) => c.id.startsWith('d1-') || c.id.startsWith('d10-');
    const d = layoutTable(input(items, { drafting: true, band: items.map((c) => (empty(c) ? 0 : 1)) }));
    expect(binPlace(d)).toEqual(binPlace(t));
    expect(d.bins.map((b) => b.label)).toEqual(['1', '', '11 Nov', '', '13', '', '15']);
  });

  test('a stratum that keeps anything loses its label only to a month or to one that keeps as much', () => {
    // Forty days over two months, unevenly busy.
    const items: Item[] = [];
    for (let d = 0; d < 40; d++) {
      const n = [1, 6, 2, 1, 9, 3, 1][d % 7]!;
      for (let k = 0; k < n; k++) items.push({ ...corpus(1)[0]!, id: `u${d}-${k}`, at: NOW - d * DAY - k * 3_600_000 });
    }
    const sifts: Partial<TableInput>[] = [
      {},
      { drafting: true, band: items.map((_, i) => ((i * 7) % 5 === 0 ? 0 : 1)) },
      { drafting: true, band: items.map((_, i) => (i % 3 === 0 ? 1 : 0)) },
      { committed: 1, band: items.map((_, i) => (i % 4 === 0 ? 0 : 1)) },
      { committed: 1, drafting: true, band: items.map((_, i) => (i % 4 === 0 ? 0 : i % 9 < 4 ? 1 : 2)) },
    ];
    for (const over of sifts) {
      const t = layoutTable(input(items, over));
      expect(t.bins.every((b) => /^on:\d{4}-\d{2}-\d{2}$/.test(b.token))).toBe(true);
      const lettered = (s: string) => /[a-z]/i.test(s);
      // A month is said at most once, on its first day that keeps anything (or its first).
      const months = new Map<string, number[]>();
      t.bins.forEach((b, i) => months.set(b.token.slice(3, 10), [...(months.get(b.token.slice(3, 10)) ?? []), i]));
      for (const strata of months.values()) {
        const said = strata.filter((i) => lettered(t.bins[i]!.label));
        expect(said.length).toBeLessThanOrEqual(1);
        if (said.length === 1) expect(said[0]).toBe(strata.find((i) => t.bins[i]!.kept > 0) ?? strata[0]);
      }
      t.bins.forEach((b, i) => {
        if (b.label !== '' || b.kept === 0) return;
        const [a, z] = reach(b, String(Number(b.token.slice(-2))));
        const blocked = t.bins.some((o, j) => {
          if (o.label === '') return false;
          const [oa, oz] = reach(o, o.label);
          if (z <= oa || a >= oz) return false;
          return lettered(o.label) || o.kept > b.kept || (o.kept === b.kept && (o.total > b.total || (o.total === b.total && j > i)));
        });
        expect(blocked).toBe(true);
      });
    }
  });

  test('workspaces by size, the tail as one other', () => {
    const items = corpus(400, DAY / 4, 30);
    const t = layoutTable(input(items, { arrange: 'ws' }));
    expect(t.arrange).toBe('ws');
    const other = t.bins.at(-1)!;
    expect(other.token).toBe('');
    expect(t.bins.length).toBeLessThanOrEqual(WS_NAMED + 1);
    expect(t.bins.slice(0, -1).every((b) => b.token.startsWith('ws:'))).toBe(true);
    for (let i = 1; i < t.bins.length - 1; i++) expect(t.bins[i]!.total).toBeLessThanOrEqual(t.bins[i - 1]!.total);
    expect(t.bins.every((b) => b.w >= 2 * t.pitch)).toBe(true);
    // A name is cut to the room its stratum has, or left out.
    expect(t.bins.every((b) => b.label.length * LABEL_CHAR <= b.w + t.pitch)).toBe(true);
    expect(t.bins.some((b) => b.label !== '')).toBe(true);
  });

  test('a cut name takes the field\'s spare columns, until it fits or none are left', () => {
    const named = (items: Item[]) => items.map((c) => ({ ...c, name: `a-workspace-with-a-long-name-${c.name.slice(2)}` }));
    // Room enough: every name in full.
    const few = named(corpus(30, DAY, 3));
    const t = layoutTable(input(few, { arrange: 'ws' }));
    expect(t.bins.map((b) => b.label)).toEqual(t.bins.map((b) => b.token.slice(3)));
    for (let i = 1; i < t.bins.length; i++) expect(t.bins[i]!.x).toBe(t.bins[i - 1]!.x + t.bins[i - 1]!.w + t.pitch);
    expect(t.bins.at(-1)!.x + t.bins.at(-1)!.w).toBeLessThanOrEqual(1440 - PAD);
    // The grains still fill a stratum from its left column.
    t.grains.forEach((g, i) => {
      const b = t.bins.find((x) => x.token === `ws:${few[i]!.name}`)!;
      expect(g.x + GRAIN / 2).toBeGreaterThan(b.x);
      expect(g.x + GRAIN / 2).toBeLessThan(b.x + Math.ceil(b.total / t.rows) * t.pitch);
    });

    // Not room enough: the field is full, and the spare went round from the left to the names still cut.
    const many = named(corpus(400, DAY / 4, 30));
    const u = layoutTable(input(many, { arrange: 'ws' }));
    const fieldEnd = u.geo.panX + PAD + Math.floor((u.geo.panW - 2 * PAD) / u.pitch) * u.pitch;
    expect(u.bins.at(-1)!.x + u.bins.at(-1)!.w).toBe(fieldEnd);
    const extra = u.bins.map((b) => b.w / u.pitch - Math.max(2, Math.ceil(b.total / u.rows)));
    const cut = u.bins.map((b, i) => i).filter((i) => u.bins[i]!.label !== u.bins[i]!.token.slice(3) && u.bins[i]!.token !== '');
    expect(cut.length).toBeGreaterThan(0);
    expect(Math.max(...extra)).toBeGreaterThan(0);
    const given = cut.map((i) => extra[i]!);
    for (let k = 1; k < given.length; k++) expect(given[k]!).toBeLessThanOrEqual(given[k - 1]!);
    expect(Math.max(...given) - Math.min(...given)).toBeLessThanOrEqual(1);
    expect(u.bins.every((b) => b.label.length * LABEL_CHAR <= b.w + u.pitch)).toBe(true);
  });

  test('services and labs carry their marks', () => {
    const items = corpus(200);
    const via = layoutTable(input(items, { arrange: 'via' }));
    // Fifty each: ties go by key.
    const sorted = [...HARNESSES].sort();
    expect(via.bins.map((b) => b.token)).toEqual(sorted.map((h) => `via:${h}`));
    expect(via.bins.map((b) => b.mark)).toEqual(sorted);
    expect(via.bins[0]!.title).toBe('Antigravity · 50 of 50 kept');
    expect(via.bins[1]!.label).toBe('Claude Code');
    const by = layoutTable(input(items, { arrange: 'by' }));
    expect(by.bins.map((b) => b.token)).toEqual(['by:anthropic', 'by:google', 'by:openai'].sort((a, b) => {
      const count = (t: string) => items.filter((c) => `by:${c.vendor}` === t).length;
      return count(b) - count(a) || (a < b ? -1 : 1);
    }));
    expect(by.bins.every((b) => b.mark !== '')).toBe(true);
    expect(layoutTable(input(items, { arrange: 'sideways' })).arrange).toBe('when');
  });

  test('more grains than eight rows hold: the rows grow, cells stay single', () => {
    const items = corpus(MAX_GRAINS, DAY / 30);
    const band = items.map(() => 0);
    const t = layoutTable(input(items, { width: 1440, band }));
    expect(t.rows).toBeGreaterThan(ROWS_MAX);
    const cells = new Set(t.grains.map((g) => `${g.x},${g.y}`));
    expect(cells.size).toBe(MAX_GRAINS);
    for (const g of t.grains) expect(g.x + GRAIN / 2).toBeLessThan(1440 - PAD);
  });
});

group('reading', () => {
  test('kept grains make a spine beside the rail; the field folds away', () => {
    const items = corpus(120);
    const band = bands(items, 1, 3);
    const open = items[5]!.id; // 5 % 3 !== 0: kept
    const t = layoutTable(input(items, { committed: 1, band, openId: open }));
    expect(t.geo.assayH).toBe(0);
    expect(t.geo.fieldH).toBe(0);
    expect(t.geo.axisH).toBe(0);
    expect(t.geo.fieldY).toBe(HEAD);
    expect(t.geo.listY).toBe(HEAD);
    expect(t.geo.spineX).toBe(t.geo.panX + 9);
    const kept = keptOf(t, band, 1);
    for (const g of kept) {
      expect(g.x + GRAIN / 2).toBe(t.geo.panX + 14);
      expect(g.o).toBe(0.9);
      expect(g.s).toBe(g.id === open ? 1 : 0.4);
    }
    const ys = kept.map((g) => g.y + GRAIN / 2);
    expect(ys[0]).toBe(HEAD + 16);
    expect(ys.at(-1)).toBeCloseTo(900 - BAR - 24, 0);
    for (let i = 1; i < ys.length; i++) expect(ys[i]!).toBeGreaterThan(ys[i - 1]!);
    // Held grains stay in their bays.
    for (const { g } of heldOf(t, band, 1)) expect(g.x).toBeLessThan(t.geo.panX);
  });

  test('the rail\'s width is a quarter of the pan, clamped', () => {
    const items = corpus(10);
    expect(layoutTable(input(items, { width: 1000 })).geo.railW).toBe(240);
    expect(layoutTable(input(items, { width: 2560 })).geo.railW).toBe(320);
    const mid = layoutTable(input(items, { width: 1100 })).geo;
    expect(mid.railW).toBe(Math.round(mid.panW * 0.26));
    expect(mid.railW).toBeGreaterThan(240);
  });
});

test('the vertical, not reading', () => {
  const t = layoutTable(input(corpus(100)));
  expect(t.geo.height).toBe(900 - BAR);
  expect(t.geo.assayY).toBe(HEAD);
  expect(t.geo.assayH).toBe(56);
  expect(t.geo.fieldY).toBe(HEAD + 56 + 8);
  expect(t.geo.axisH).toBe(20);
  expect(t.geo.listY).toBe(t.geo.fieldY + t.geo.fieldH + 20 + 12);
});
