// A moment is read in the offset its zone had then: against what the runtime's own Intl says of each moment, over a
// year and more in zones that change their clock, by an hour or by half of one, and in one that does not.
import { afterEach, describe as group, expect, test } from 'bun:test';
import { readFileSync, readdirSync } from 'node:fs';
import { join } from 'node:path';
import { assayOf } from '../lib/assay';
import { seedCorpus, sifted, type Conversation } from '../lib/corpus';
import { readingOf, tOf, xOf } from '../lib/field/clock';
import { fieldBrush } from '../lib/field/sources';
import { clock, dayKey, longWhen } from '../lib/format';
import { dowOf, inHours, monthKey, parseFilter, parseRange, passes } from '../lib/filter';
import { readTwice, toLocal, toMoment } from '../lib/zone';
import { conv } from './fixtures';
import { DAY, HOUR, holding, itemOf, noise, range } from './field-kit';

const MIN = 60_000;
/** What Intl says the clock on the wall reads, `2026-07-21 00:50`. */
const walls = new Map<string, Intl.DateTimeFormat>();
const wall = (zone: string, ms: number): string => {
  if (!walls.has(zone)) walls.set(zone, new Intl.DateTimeFormat('sv-SE', { timeZone: zone, dateStyle: 'short', timeStyle: 'short' }));
  return walls.get(zone)!.format(ms);
};
const iso = (local: number) => new Date(local).toISOString().slice(0, 16).replace('T', ' ');
/** Chicago's two changes of 2026, Sydney's, Lord Howe's (by half an hour), Santiago's (at midnight), and a zone with none. */
const CHANGES: [string, number[]][] = [
  ['America/Chicago', [Date.UTC(2026, 2, 8, 8), Date.UTC(2026, 10, 1, 7)]],
  ['Australia/Sydney', [Date.UTC(2026, 3, 4, 16), Date.UTC(2026, 9, 3, 16)]],
  ['Australia/Lord_Howe', [Date.UTC(2026, 3, 4, 15), Date.UTC(2026, 9, 3, 15, 30)]],
  ['America/Santiago', [Date.UTC(2026, 3, 5, 3), Date.UTC(2026, 8, 6, 4)]],
  ['Asia/Kolkata', [Date.UTC(2026, 2, 8, 8), Date.UTC(2026, 10, 1, 7)]],
];
/** Every five minutes for two days round each change, and the year at odd times. */
const moments = (changes: readonly number[]) => [
  ...changes.flatMap((at) => range(-300, 300).map((k) => at + k * 5 * MIN)), ...changes.flatMap((at) => [at - 1, at, at + 1]),
  ...range(0, 2000).map((k) => Date.UTC(2025, 10, 1) + Math.floor(noise(k) * 420 * DAY)),
];

afterEach(() => { seedCorpus(null); });

group('a moment on the wall', () => {
  test('is what the zone\'s clock read then: the day, the hour, the weekday, the month', () => {
    for (const [zone, changes] of CHANGES) for (const ms of moments(changes)) {
      const said = wall(zone, ms), says = [zone, ms], hour = Number(said.slice(11, 13));
      expect([...says, iso(toLocal(zone, ms)), `${dayKey(ms, zone)} ${clock(ms, zone)}`, monthKey(ms, zone)]).toEqual([...says, said, said, said.slice(0, 7)]);
      expect([...says, dowOf(ms, zone), inHours(ms, zone, hour, hour)]).toEqual([...says, (new Date(`${said.slice(0, 10)}T00:00Z`).getUTCDay() + 6) % 7, true]);
    }
  });

  test('and back: the first moment that reads so, or the one the clock was put forward at', () => {
    for (const [zone, changes] of CHANGES) for (const ms of moments(changes)) {
      const local = toLocal(zone, ms), first = toMoment(zone, local), says = [zone, ms];
      expect([...says, toLocal(zone, first), first <= ms, first === ms || (readTwice(zone, ms) !== null)]).toEqual([...says, local, true, true]);
    }
    // 02:30 on 8 March was never read in Chicago; 01:30 on 1 November was read twice.
    expect(toMoment('America/Chicago', Date.UTC(2026, 2, 8, 2, 30))).toBe(Date.UTC(2026, 2, 8, 8));
    expect(readTwice('America/Chicago', Date.UTC(2026, 10, 1, 7, 30))).toEqual([Date.UTC(2026, 10, 1, 6), Date.UTC(2026, 10, 1, 8)]);
    // A midnight that was skipped (Santiago) is that day's first moment.
    expect(wall('America/Santiago', toMoment('America/Santiago', Date.UTC(2026, 8, 6)))).toBe('2026-09-06 01:00');
  });
});

/** Every 20 minutes of a year, less a few: more than fall in one offset. */
const year = (): Conversation[] => range(0, 6000).map((k) => conv({ id: `y${k}`, at: Date.UTC(2026, 11, 20, 3) - Math.floor(noise(k, 3) * 365 * DAY), cost: 1 })).sort((a, b) => b.at - a.at);

group('a sift', () => {
  test('by day, hour, weekday, span and minute keeps those whose clock said so', async () => {
    const all = year();
    for (const zone of ['America/Chicago', 'Australia/Sydney', 'Asia/Kolkata']) {
      const reads = (test: (said: string) => boolean) => all.filter((c) => test(wall(zone, c.at))).map((c) => c.id);
      const day = (said: string) => (new Date(`${said.slice(0, 10)}T00:00Z`).getUTCDay() + 6) % 7;
      for (const [token, test] of [
        ['on:2026-07-20', (s: string) => s.startsWith('2026-07-20')], ['on:2026-11-01', (s: string) => s.startsWith('2026-11-01')], ['on:2026-06', (s: string) => s.startsWith('2026-06')],
        ['at:22', (s: string) => s.slice(11, 13) === '22'], ['dow:mon', (s: string) => day(s) === 0],
        ['on:2026-07-01..2026-07-09', (s: string) => s >= '2026-07-01' && s < '2026-07-10'], ['on:2026-07-01T22:00..2026-07-02T01:59', (s: string) => s >= '2026-07-01 22:00' && s < '2026-07-02 02:00'],
      ] as const) {
        seedCorpus(all);
        expect([zone, token, (await sifted(token, '', Date.UTC(2026, 11, 22), zone)).kept.map((c) => c.id)]).toEqual([zone, token, reads(test)]);
      }
    }
  });

  test('and the assay counts the same days and hours', () => {
    // Four of eleven in the evening, in summer: a winter offset says ten, and puts two of them on the day before.
    const zone = 'America/Chicago', list = [Date.UTC(2026, 6, 21, 4), Date.UTC(2026, 6, 21, 5, 50), Date.UTC(2026, 6, 22, 4, 10), Date.UTC(2026, 6, 23, 4, 20)].map((at) => conv({ at, cost: 2 }));
    const a = assayOf(list, { stack: '', weigh: 'count', epoch: Date.UTC(2026, 11, 22), zone, width: 1440 });
    const fact = (label: string) => [...a.beside, ...a.whenFacts].find((f) => f.label.includes(label))?.value;
    expect([fact('busiest hour'), fact('days')]).toEqual(['23:00', '3']);
    expect(longWhen(list[1]!.at, zone)).toBe('Tue 21 Jul 2026, 00:50');
  });
});

test('a drag over a change of the clock writes a span that holds what it covers and counts what that keeps, at every zoom', async () => {
  for (const [zone, changes] of CHANGES) for (const at of changes) for (const span of [3 * HOUR, 8 * HOUR, DAY, 5 * DAY, 20 * DAY, 90 * DAY, 400 * DAY]) {
    const list = range(0, 300).map((i) => conv({ id: `b${i}`, at: at + span / 2 - Math.round((span * i) / 300 / MIN) * MIN })), { t } = holding(list.map(itemOf), [], { zone }), c = t.clock!;
    // The last of them ends at the change.
    for (let k = 0; k < 25; k++) {
      const a = c.x0 + (k === 24 ? 0 : noise(k, 1)) * (c.x1 - c.x0), b = c.x0 + (k === 24 ? (at - c.t0) / (c.t1 - c.t0) - 1e-4 : k < 12 ? noise(k, 2) : noise(k, 1) + 0.02) * (c.x1 - c.x0);
      const got = await fieldBrush([a, b, t.seq], {} as never, {} as never), says = [zone, at, span, got.token];
      const [lo, hi] = [tOf(c, Math.max(c.x0, Math.min(a, b))), tOf(c, Math.min(c.x1, Math.max(a, b)))], held = list.filter((r) => r.at >= lo && r.at < hi), spec = parseFilter(got.token);
      // Its first end is written first.
      expect([...says, iso(parseRange(got.token.slice(3))!.start).replace(' ', 'T').startsWith(got.token.slice(3).split('..')[0]!)]).toEqual([...says, true]);
      expect([...says, held.filter((r) => !passes(spec, r, 0, zone, null)).length, got.count]).toEqual([...says, 0, list.filter((r) => passes(spec, r, 0, zone, null)).length]);
      // What is drawn is what is written.
      const of = parseRange(got.token.slice(3))!;
      expect([...says, got.x0, got.x1]).toEqual([...says, Math.round(xOf(c, toMoment(zone, of.start))), Math.round(xOf(c, toMoment(zone, of.end)))]);
    }
    expect(readingOf(c, at).slice(-5)).toBe(wall(zone, at).slice(-5));
  }
});

test('no module takes one offset for every moment', () => {
  const files = readdirSync(join(import.meta.dir, '../lib'), { recursive: true }).map(String).filter((f) => f.endsWith('.ts')).map((f) => `lib/${f}`);
  const views = readdirSync(join(import.meta.dir, '..')).filter((f) => f.endsWith('.contract') && !f.endsWith('.test.contract'));
  for (const file of [...files, ...views]) expect([file, readFileSync(join(import.meta.dir, '..', file), 'utf8').match(/utcOffset|getTimezoneOffset|format(?:Date|Time)\(/g)]).toEqual([file, null]);
});
