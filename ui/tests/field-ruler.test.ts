// The field's clock: what its ruler says, what a drag on it writes, and what the crosshair reads.
import { describe as group, expect, test } from 'bun:test';
import { LABEL_CHAR, PAD } from '../lib/table';
import { MARK_YEAR } from '../lib/field/store';
import { floorUnit, readingOf, tOf } from '../lib/field/clock';
import { fieldBrush } from '../lib/field/sources';
import { parseFilter, parseRange, passes } from '../lib/filter';
import { toMoment } from '../lib/zone';
import { conv } from './fixtures';
import { DAY, HOUR, NOW, all, holding, isKept, itemOf, lay, noise, range } from './field-kit';

const MIN = 60_000;
/** The same conversations as the grammar reads them and as the table does, over `span`, newest first. */
const over = (span: number, n = 400) => {
  const list = range(0, n).map((i) => conv({ id: `r${i}`, at: NOW - Math.round((span * i) / n / MIN) * MIN }));
  return { list, items: list.map(itemOf) };
};
const SPANS: [string, number][] = [['three hours', 3 * HOUR], ['a day', DAY], ['ten days', 10 * DAY], ['two months', 60 * DAY], ['ten months', 290 * DAY], ['eighteen months', 548 * DAY], ['six years', 2200 * DAY]];
const WIDTHS = [1440, 900, 390], ZONES = ['UTC', 'Pacific/Pago_Pago', 'Asia/Kolkata', 'America/Chicago'];

group('the ruler', () => {
  test('is divided whole into the calendar\'s own periods, the viewer\'s: each says its span and holds what the filter it writes would keep', () => {
    for (const [name, span] of SPANS) for (const width of WIDTHS) for (const zone of ZONES) {
      const { list, items } = over(span), { table, t } = holding(items, [90], { width, zone }), says = [name, width, zone];
      expect([...says, table.bins.reduce((s, b) => s + b.total, 0), table.bins.reduce((s, b) => s + b.kept, 0)]).toEqual([...says, 310, 310]);
      let edge = NaN;
      for (const b of table.bins) {
        const spec = parseFilter(b.token) as ReturnType<typeof parseFilter> & { start: number; end: number };
        expect([...says, b.token, b.total]).toEqual([...says, b.token, all(t).filter((i) => isKept(t, i) && passes(spec, list[i]!, NOW, zone, null)).length]);
        if (!Number.isNaN(edge)) expect(spec.start).toBe(edge);
        edge = spec.end;
      }
      if (width > 390) expect([...says, table.bins.slice(1, -1).every((b) => b.w >= 16 || table.bins.length < 9)]).toEqual([...says, true]);
    }
  });

  test('never runs one name into the next or off its end, and names each year once where the clock crosses one, else none', () => {
    for (const [name, span] of SPANS) for (const width of WIDTHS) for (const arrange of ['when', 'plate']) {
      const { table, t } = lay(over(span).items, { width, arrange }), named = table.bins.filter((b) => b.label !== ''), says = [name, width, arrange];
      if (table.geo.wide) {
        named.slice(1).forEach((b, k) => expect([...says, b.label, b.x >= named[k]!.x + named[k]!.label.length * LABEL_CHAR]).toEqual([...says, b.label, true]));
        for (const b of named) expect([...says, b.label, b.x + b.label.length * LABEL_CHAR <= width - PAD + 2]).toEqual([...says, b.label, true]);
        // Every name has its graduation, and the crosshair is told where each name stands.
        expect(named.filter((b) => b.x > t.clock!.x0 + 0.5 && !Array.from(t.clock!.marks!).some((x) => Math.abs(x - b.x) < 1e-3))).toEqual([]);
        expect(Array.from(t.clock!.names!)).toEqual(named.flatMap((b) => [Math.fround(b.x), Math.fround(b.label.length * LABEL_CHAR)]));
      }
      const years = named.map((b) => /'(\d\d)$/.exec(b.label)?.[1] ?? /^20(\d\d)$/.exec(b.label)?.[1]).filter((y) => y !== undefined);
      expect([...says, new Set(years).size]).toEqual([...says, years.length]);
      const crosses = new Date(t.clock!.t0).getUTCFullYear() < 2026;
      expect([...says, years.includes('26')]).toEqual([...says, crosses]);
      if (table.geo.wide && crosses) expect([...says, Array.from(t.clock!.markKind!).includes(MARK_YEAR)]).toEqual([...says, true]);
    }
  });

  test('a compartment\'s name keeps to its compartment', () => {
    const items = over(60 * DAY, 900).items.map((c, i) => ({ ...c, name: `a workspace with a long name ${Math.floor(20 * noise(i) ** 2)}` }));
    for (const arrange of ['ws', 'via', 'by']) for (const width of [1440, 900]) {
      const { table } = lay(items, { arrange, width });
      expect(table.bins.filter((b) => b.label.length * LABEL_CHAR > b.w + table.pitch)).toEqual([]);
      expect(table.bins.some((b) => b.label !== '')).toBe(true);
    }
  });

  test('is ticked at whole units of what a drag snaps to, all of them on the clock', () => {
    for (const [, span] of SPANS) for (const zone of ZONES) {
      const c = lay(over(span).items, { zone }).t.clock!, ticks = Array.from(c.ticks);
      expect(ticks.length).toBeGreaterThan(5);
      expect(ticks.filter((x) => x < c.x0 - 1e-3 || x > c.x1 + 1e-3)).toEqual([]);
      const slack = (0.01 * (c.t1 - c.t0)) / (c.x1 - c.x0);
      expect(ticks.filter((x) => { const t = tOf(c, x); return t + slack - floorUnit(c, t + slack) > 2 * slack; })).toEqual([]);
    }
  });
});

group('a drag on the field', () => {
  test('writes a span that holds all it covers, to the next whole unit either way, whichever way it was drawn; and counts what that filter would keep', async () => {
    for (const [name, span] of SPANS) for (const zone of ZONES) {
      const { list, items } = over(span), { t } = holding(items, [90], { zone }), c = t.clock!;
      for (let k = 0; k < 12; k++) {
        const a = c.x0 + noise(k, 1) * (c.x1 - c.x0), b = c.x0 + noise(k, 2) * (c.x1 - c.x0), lo = Math.min(a, b), hi = Math.max(a, b);
        const got = await fieldBrush([a, b, t.seq], {} as never, {} as never), of = parseRange(got.token.slice(3))!, says = [name, zone, got.token];
        const start = toMoment(zone, of.start), end = toMoment(zone, of.end);
        expect([...says, start <= tOf(c, lo), end >= tOf(c, hi)]).toEqual([...says, true, true]);
        // Month-long units are 31 days at most, a day is an hour longer where the clock is put back, and a unit is never wider than the drag needs.
        const unit = (c.minor === 30 * DAY ? 31 * DAY : c.minor) + (zone === 'America/Chicago' ? HOUR : 0);
        expect([...says, tOf(c, lo) - start <= unit, end - tOf(c, hi) <= unit]).toEqual([...says, true, true]);
        expect(await fieldBrush([b, a, t.seq], {} as never, {} as never)).toEqual(got);
        expect([...says, got.count]).toEqual([...says, all(t).filter((i) => isKept(t, i) && passes(parseFilter(got.token), list[i]!, NOW, zone, null)).length]);
        if (c.minor === 7 * DAY) expect(new Date(of.start).getUTCDay()).toBe(1);
        // A unit is wide enough to aim at.
        expect(((c.x1 - c.x0) * unit) / (c.t1 - c.t0)).toBeGreaterThanOrEqual(6);
      }
    }
    expect((await fieldBrush([-1, 40, 1], {} as never, {} as never)).token).toBe('');
  });

  test('over an empty picture writes nothing: no filter kept anything, or nothing kept has a date', async () => {
    const drag = async (t: { clock?: { x0: number; x1: number } | null; seq: number }) => fieldBrush([t.clock!.x0 + 100, t.clock!.x0 + 400, t.seq], {} as never, {} as never);
    const { items } = over(10 * DAY, 90), none = { token: '', x0: 0, x1: 0, label: '', count: 0 };
    for (const width of [1440, 390]) {
      expect([width, await drag(holding(items, [90], { width }).t), await drag(holding(items.map((c) => ({ ...c, at: 0 })), [], { width }).t)]).toEqual([width, none, none]);
      // What is being written may keep nothing of a picture that is there.
      expect([width, (await drag(holding(items, [90], { width, drafting: true }).t)).token.slice(0, 5)]).toEqual([width, 'on:20']);
    }
  });
});

test('the crosshair reads a conversation\'s start to the minute, in the viewer\'s calendar', () => {
  const c = { ...lay(over(DAY).items).t.clock!, zone: 'Africa/Lagos' };
  expect([readingOf(c, Date.parse('2026-02-13T13:06:00Z')), readingOf(c, Date.parse('2025-12-31T23:30:00Z'))]).toEqual(['13 FEB 26 14:06', '1 JAN 26 00:30']);
});
