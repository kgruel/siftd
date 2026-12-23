import { afterEach, describe, expect, test } from 'bun:test';
import { ATLAS_WIRE, conv } from './fixtures';
import { sieve } from './field-kit';
import { seedCorpus } from '../lib/corpus';
import { latestAtlas, seedAtlas } from '../lib/atlas/data';
import { targetsFor } from '../lib/field/store';
import { drawAtlas } from '../lib/atlas';
import { FRESH, resetTime } from '../lib/atlas/draw-time';
import { HELD_DAY } from '../lib/atlas/draw';
import { LIGHT, paint } from '../lib/field/palette';
import { saidOf } from '../lib/atlas/source-time';
import { toPxX, toPxY, viewOf } from '../lib/atlas/view';
import { EDGE, NO_DAYS, PLAY_MS, PLAY_STEP_MS, barsOf, before, countIn, dayAtX, daysIn, daysOf, daysToken, dragged, gripAt, headAt, headNow, keyed, laneOf, monthsOf, playFrom, pressed, slid, some, standingDays, xOfDay, type Days, type Lane } from '../lib/atlas/time';

afterEach(() => { seedAtlas(null); seedCorpus(null); resetTime(); });

const day = (text: string) => Date.parse(`${text}T00:00:00Z`) / 86_400_000;
const span = (from: string, to: string): Days => ({ from: day(from), to: day(to) });
/** A lane of conversations that began at these days (with their fraction). */
const lane = (first: string, last: string, at: number[] = []): Lane => ({ first: day(first), last: day(last), at: Float64Array.from(at), point: Int32Array.from(at, (_, i) => i), key: Int32Array.from(at, () => 0) });
const YEAR = lane('2025-11-09', '2026-11-29');
const W = 1000;

describe('the filter the strip writes', () => {
  test('a day, a whole month and any other days are each said as short as they can be, and read back the same', () => {
    for (const [days, token] of [[span('2026-10-04', '2026-10-04'), 'on:2026-10-04'], [span('2026-10-01', '2026-10-31'), 'on:2026-10'], [span('2026-02-01', '2026-02-28'), 'on:2026-02'], [span('2026-10-02', '2026-10-31'), 'on:2026-10-02..2026-10-31'], [span('2025-12-01', '2026-01-31'), 'on:2025-12-01..2026-01-31']] as const) {
      expect(daysToken(days)).toBe(token);
      expect(daysOf(token)).toEqual(days);
    }
    expect(daysToken(NO_DAYS)).toBe('');
  });

  test('a week, a quarter and a year are days too; minutes, a turned filter, 7d and any other filter are none', () => {
    expect(daysOf('on:2026-W47')).toEqual(span('2026-11-16', '2026-11-22'));
    expect(daysOf('on:2026-Q4')).toEqual(span('2026-10-01', '2026-12-31'));
    for (const other of ['-on:2026-10', 'on:2026-10-04T10:15..12:30', '7d', 'at:22', 'in:siftd', 'on:banana', '']) expect([other, some(daysOf(other))]).toEqual([other, false]);
  });

  test('of several spans that stand, the last is the strip’s, by its place in the stack', () => {
    expect(standingDays('in:siftd|on:2026-10|sqlite|on:2026-10-04')).toEqual({ ...span('2026-10-04', '2026-10-04'), at: 3, token: 'on:2026-10-04' });
    expect(standingDays('in:siftd|-on:2026-10').at).toBe(-1);
  });
});

describe('the hand on the strip', () => {
  test('the first day begins at one margin and the last ends at the other; a place is read as the day it is in', () => {
    expect([xOfDay(YEAR, W, YEAR.first), xOfDay(YEAR, W, YEAR.last + 1)]).toEqual([EDGE, W - EDGE]);
    for (const d of [YEAR.first, YEAR.first + 100, YEAR.last]) expect(dayAtX(YEAR, W, xOfDay(YEAR, W, d + 0.5))).toBe(d);
    expect([dayAtX(YEAR, W, -50), dayAtX(YEAR, W, W + 50)]).toEqual([YEAR.first, YEAR.last]);
  });

  test('a press takes an end, the span between them, or begins a new one', () => {
    const s = span('2026-06-01', '2026-06-30'), a = xOfDay(YEAR, W, s.from), z = xOfDay(YEAR, W, s.to + 1);
    expect([a - 20, a - 3, a + 1, (a + z) / 2, z - 1, z + 3, z + 20].map((x) => gripAt(YEAR, W, s, x))).toEqual(['new', 'from', 'from', 'slide', 'to', 'to', 'new']);
    expect(gripAt(YEAR, W, NO_DAYS, 300)).toBe('new');
    // A day is a few px wide: its middle still slides it.
    const one = span('2026-06-10', '2026-06-10');
    expect(gripAt(YEAR, W, one, (xOfDay(YEAR, W, one.from) + xOfDay(YEAR, W, one.to + 1)) / 2)).toBe('slide');
  });

  test('a span slides whole and stops at the ends; an end dragged past the other changes places with it', () => {
    const s = span('2026-06-01', '2026-06-30'), x = (d: string) => xOfDay(YEAR, W, day(d) + 0.5);
    expect(dragged(YEAR, W, 'slide', s, x('2026-06-10'), x('2026-07-10'))).toEqual(span('2026-07-01', '2026-07-30'));
    expect(dragged(YEAR, W, 'slide', s, x('2026-06-10'), W + 400)).toEqual({ from: YEAR.last - 29, to: YEAR.last });
    expect(dragged(YEAR, W, 'from', s, x('2026-06-01'), x('2026-07-04'))).toEqual(span('2026-06-30', '2026-07-04'));
    expect(dragged(YEAR, W, 'to', s, xOfDay(YEAR, W, s.to + 1), xOfDay(YEAR, W, day('2026-07-05')))).toEqual(span('2026-06-01', '2026-07-04'));
    expect(dragged(YEAR, W, 'new', NO_DAYS, x('2026-03-09'), x('2026-03-02'))).toEqual(span('2026-03-02', '2026-03-09'));
  });

  test('a press that drags nothing brings the span there, or keeps the month that is there', () => {
    const at = xOfDay(YEAR, W, day('2026-03-15') + 0.5), s = pressed(YEAR, W, span('2026-06-01', '2026-06-30'), at);
    expect([s.to - s.from, Math.abs((s.from + s.to) / 2 - day('2026-03-15')) <= 1]).toEqual([29, true]);
    expect(daysToken(pressed(YEAR, W, NO_DAYS, at))).toBe('on:2026-03');
  });

  test('keys move it a day, a month or to an end; with no span one begins at the last 30 days', () => {
    const s = span('2026-06-01', '2026-06-30');
    expect(['ArrowLeft', 'ArrowRight', 'PageUp', 'PageDown', 'Home', 'End'].map((k) => keyed(YEAR, s, k).from - s.from)).toEqual([-1, 1, 30, -30, YEAR.first - s.from, YEAR.last - s.to]);
    expect(keyed(YEAR, NO_DAYS, 'ArrowLeft')).toEqual({ from: YEAR.last - 29, to: YEAR.last });
    expect(slid(YEAR, { from: YEAR.first, to: YEAR.last }, 40)).toEqual({ from: YEAR.first, to: YEAR.last });
  });
});

describe('Play', () => {
  const NONE = { from: YEAR.first, to: YEAR.first - 1 };
  test('a span goes along at one pace to the last day, as long as it was, and arrives', () => {
    const s = span('2026-06-01', '2026-06-30'), long = YEAR.last + 1 - YEAR.first;
    expect(headAt(YEAR, 1, s, 5000, false, false)).toEqual({ from: s.from, end: s.to + 1, done: false });
    const half = headAt(YEAR, 1, s, 5000 + PLAY_MS / 8, false, false);
    expect([half.from, half.end, half.done]).toEqual([s.from + long / 8, s.to + 1 + long / 8, false]);
    const end = headAt(YEAR, 1, s, 5000 + PLAY_MS, false, false);
    expect([end.end, end.end - end.from, end.done]).toEqual([YEAR.last + 1, 30, true]);
    expect([headNow(1), headNow(2), headNow(0)]).toEqual([end, null, null]);
    expect(daysIn(end)).toEqual({ from: YEAR.last - 29, to: YEAR.last });
  });

  test('one that fills keeps its start, and its end goes to the last day', () => {
    const none = headAt(YEAR, 3, NONE, 100, true, false);
    expect([none.from, none.end]).toEqual([YEAR.first, YEAR.first]);
    expect(headAt(YEAR, 3, NONE, 100 + PLAY_MS / 2, true, false)).toEqual({ from: YEAR.first, end: YEAR.first + (YEAR.last + 1 - YEAR.first) / 2, done: false });
    expect(headAt(YEAR, 4, { from: YEAR.first, to: YEAR.first + 9 }, 0, true, false).end).toBe(YEAR.first + 10);
    expect(headAt(YEAR, 4, NONE, 2 * PLAY_MS, true, false)).toEqual({ from: YEAR.first, end: YEAR.last + 1, done: true });
  });

  test('it sets out from the span there is: from nothing with none or with all of them, from the first day again at the end', () => {
    expect([playFrom(YEAR, NO_DAYS), playFrom(YEAR, { from: YEAR.first, to: YEAR.last })]).toEqual([{ ...NONE, grows: true }, { ...NONE, grows: true }]);
    expect(playFrom(YEAR, { from: YEAR.last - 29, to: YEAR.last })).toEqual({ from: YEAR.first, to: YEAR.first + 29, grows: false });
    expect(playFrom(YEAR, span('2026-06-01', '2026-06-30'))).toEqual({ ...span('2026-06-01', '2026-06-30'), grows: false });
    expect(playFrom(YEAR, { from: YEAR.first, to: YEAR.first + 40 }).grows).toBe(true);
  });

  test('with reduced motion it goes a step at a time', () => {
    const at = (ms: number) => headAt(YEAR, 5, NONE, ms, true, true).end;
    expect([at(0), at(PLAY_STEP_MS - 1), at(PLAY_STEP_MS + 1) > at(0), at(PLAY_STEP_MS + 1) === at(2 * PLAY_STEP_MS - 1)]).toEqual([YEAR.first, YEAR.first, true, true]);
  });
});

describe('what the strip shows', () => {
  const ids = ['a1', 'a2', 'a3', 'b1', 'b2', 'b3', 'z9'], began = ['2026-10-02', '2026-10-20', '2026-11-03', '2026-10-05', '2026-11-20', '2026-09-28', '2026-11-28'];
  const corpus = () => ids.map((id, i) => conv({ id, at: Date.parse(`${began[i]}T03:00:00Z`), workspace: id.startsWith('a') ? '/home/ada/code/siftd' : '/home/ada/code/core', name: id.startsWith('a') ? 'siftd' : 'core', tags: id === 'b3' ? ['siftd:warmup'] : [] }));
  const laneFor = async (stack: string, draft: string, zone = 'UTC') => { seedCorpus(corpus()); seedAtlas(ATLAS_WIRE); const s = await sieve({ stack, draft }); const t = targetsFor(s.fieldSeq)!; return laneOf(latestAtlas(), t, zone, standingDays(stack).at); };

  test('all that the other filters keep, whatever span stands or is written; what is set aside is on no day', async () => {
    for (const [stack, draft] of [['', ''], ['on:2026-10', ''], ['', 'on:2026-10'], ['on:2026-11-28', '']] as const) {
      const l = await laneFor(stack, draft);
      expect([stack, draft, l.at.length, l.first, l.last]).toEqual([stack, draft, 6, day('2026-10-02'), day('2026-11-28')]);
      expect(countIn(l, span('2026-10-01', '2026-10-31'))).toBe(3);
    }
  });

  test('another filter thins it and moves neither end', async () => {
    const l = await laneFor('in:=siftd|on:2026-10', '');
    expect([l.at.length, l.first, l.last, countIn(l, span('2026-10-01', '2026-10-31'))]).toEqual([3, day('2026-10-02'), day('2026-11-28'), 2]);
  });

  test('a day is the viewer’s', async () => {
    const l = await laneFor('', '', 'America/Chicago');
    expect([l.first, countIn(l, span('2026-10-01', '2026-10-01'))]).toEqual([day('2026-10-01'), 1]);
  });

  test('its bars count every one of them once, by week over a year and by day over a month; its months are named where there is room', () => {
    const at = Array.from({ length: 500 }, (_, i) => YEAR.first + ((i * 7919) % 3850) / 10).sort((a, b) => a - b), year = lane('2025-11-09', '2026-11-29', at);
    const bars = barsOf(year, W);
    expect([bars.unit, bars.n.reduce((a, b) => a + b, 0), bars.x0[0], bars.x1.at(-1)]).toEqual(['week', 500, EDGE, W - EDGE]);
    for (let k = 1; k < bars.n.length; k++) expect(bars.x0[k]).toBe(bars.x1[k - 1]!);
    expect(barsOf(lane('2026-10-02', '2026-11-28'), W).unit).toBe('day');
    expect(barsOf(year, 220).unit).toBe('month');
    const wide = (s: string) => s.length * 6.5, names = monthsOf(year, W, wide);
    expect(names.map((m) => m.name)).toEqual(["Nov '25", 'Dec', "Jan '26", 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov']);
    const tight = monthsOf(year, 300, wide).filter((m) => m.name !== '');
    for (let k = 1; k < tight.length; k++) expect(tight[k]!.x).toBeGreaterThanOrEqual(tight[k - 1]!.x + 4 + wide(tight[k - 1]!.name));
    expect(before(year, year.last + 1)).toBe(500);
  });

  /** What a surface painted, with its colour: circles and rectangles, and its words. */
  const pen = () => {
    const spots: { x: number; y: number; w: number; h: number; ink: string }[] = [], words: { text: string; x: number }[] = [];
    let path: number[][] = [], clears = 0;
    const own: any = { fillStyle: '', strokeStyle: '', lineWidth: 1, font: '', textAlign: '', textBaseline: '', lineCap: '', lineJoin: '' };
    const calls: any = {
      beginPath: () => { path = []; }, arc: (x: number, y: number, r: number) => { path.push([x, y, 2 * r, 2 * r]); },
      fill: () => { for (const [x, y, w, h] of path) spots.push({ x: x!, y: y!, w: w!, h: h!, ink: own.fillStyle }); },
      fillRect: (x: number, y: number, w: number, h: number) => { spots.push({ x: x + w / 2, y: y + h / 2, w, h, ink: own.fillStyle }); },
      fillText: (text: string, x: number) => { words.push({ text, x }); }, clearRect: () => { clears++; }, measureText: (t: string) => ({ width: t.length * 7 }),
    };
    const ctx: any = new Proxy(own, { get: (o, k) => (k in o ? o[k] : calls[k] ?? (() => {})), set: (o, k, v) => { o[k] = v === 'currentColor' ? LIGHT.ink : v; return true; } });
    return { ctx, spots, words, get clears() { return clears; } };
  };
  const frame = (width: number, height: number, time = 0): any => ({ width, height, scale: 1, time, causes: ['frame'] });
  const page = async (stack: string, draft: string) => { const l = await laneFor(stack, draft), a = latestAtlas(), s = await sieve({ stack, draft }); return { l, a, seq: s.fieldSeq }; };
  const labInks = new Set(paint(false).fills);
  /** Which conversations have a dot in a lab's ink on a canvas of the map. */
  const lit = (a: ReturnType<typeof latestAtlas>, spots: { x: number; y: number; ink: string }[]) => {
    const v = viewOf(a.extent, 1000, 700, -1, -1, 1);
    return a.ids.filter((_, p) => spots.some((s) => labInks.has(s.ink) && Math.abs(s.x - toPxX(v, a.x[p]!)) <= 1.01 && Math.abs(s.y - toPxY(v, a.y[p]!)) <= 1.01)).sort();
  };
  const daysArgs = (seq: number, a: { seq: number }, moves: boolean, d: Days, play = 0, fills = false) => [a.seq, seq, -1, -1, 1, moves, d.from, d.to, play, fills, false, -1, 'UTC', -1, 0];

  test('while a span moves its own dots are on their canvas and the ground is grey; at rest that canvas is empty', async () => {
    const { a, seq } = await page('', ''), days = pen(), sheet = pen(), october = span('2026-10-01', '2026-10-31');
    drawAtlas('atlasDays', daysArgs(seq, a, true, october), days.ctx, frame(1000, 700));
    expect(lit(a, days.spots)).toEqual(['a1', 'a2', 'b1']);
    const ground = [a.seq, seq, -1, -1, 1, -1, -1, 1, 0, true, '', '', -1, -1];
    drawAtlas('atlasSheet', [...ground, true], sheet.ctx, frame(1000, 700));
    expect([lit(a, sheet.spots), sheet.spots.some((s) => s.ink === HELD_DAY)]).toEqual([[], true]);
    const rest = pen();
    drawAtlas('atlasSheet', [...ground, false], rest.ctx, frame(1000, 700));
    expect(lit(a, rest.spots)).toEqual(['a1', 'a2', 'a3', 'b1', 'b2']);
    const after = pen();
    expect(drawAtlas('atlasDays', daysArgs(seq, a, false, october), after.ctx, frame(1000, 700))).toBe(false);
    expect([after.spots.length, after.clears]).toEqual([0, 1]);
  });

  test('Play asks for a frame until it arrives; what has just come in stands out', async () => {
    const { a, seq, l } = await page('', ''), none = { from: l.first, to: l.first - 1 };
    const at = (time: number) => { const c = pen(); const wakes = drawAtlas('atlasDays', daysArgs(seq, a, true, none, 91, true), c.ctx, frame(1000, 700, time)); return { wakes, lit: lit(a, c.spots), spots: c.spots }; };
    expect(at(0)).toMatchObject({ wakes: true, lit: [] });
    const days = l.last + 1 - l.first, ms = (d: string) => ((day(d) - l.first) / days) * PLAY_MS;
    const mid = at(ms('2026-10-06'));
    expect([mid.wakes, mid.lit]).toEqual([true, ['a1', 'b1']]);
    // Drawn once as any dot is, and once more, larger, while it is new.
    const v = viewOf(a.extent, 1000, 700, -1, -1, 1), wide = (id: string, spots: typeof mid.spots) => { const p = a.index.get(id)!; return Math.max(...spots.filter((s) => labInks.has(s.ink) && Math.abs(s.x - toPxX(v, a.x[p]!)) < 1.1 && Math.abs(s.y - toPxY(v, a.y[p]!)) < 1.1).map((s) => s.w)); };
    const count = (id: string, spots: typeof mid.spots) => { const p = a.index.get(id)!; return spots.filter((s) => labInks.has(s.ink) && Math.abs(s.x - toPxX(v, a.x[p]!)) < 1.1 && Math.abs(s.y - toPxY(v, a.y[p]!)) < 1.1).length; };
    const later = at(ms('2026-10-06') + ((FRESH + 3) / days) * PLAY_MS);
    expect([count('b1', mid.spots), count('b1', later.spots), wide('b1', later.spots) > 0]).toEqual([2, 1, true]);
    expect(at(2 * PLAY_MS)).toMatchObject({ wakes: false, lit: ['a1', 'a2', 'a3', 'b1', 'b2'] });
  });

  test('the strip says its span and how many it has, over it; with none it says how to make one', async () => {
    const { a, seq } = await page('', 'on:2026-10'), october = span('2026-10-01', '2026-10-31'), c = pen();
    drawAtlas('atlasStrip', [a.seq, seq, false, october.from, october.to, 0, false, false, -1, 'UTC', 1000], c.ctx, frame(1000, 64));
    expect(c.words.map((w) => w.text)).toContain(`${saidOf(october)} · 3`);
    expect(c.spots.filter((s) => s.ink === LIGHT.kept).length).toBeGreaterThan(2);
    const none = pen();
    drawAtlas('atlasStrip', [a.seq, seq, false, 0, -1, 0, false, false, -1, 'UTC', 1000], none.ctx, frame(1000, 64));
    expect([none.words[0]!.text !== '' && none.words.some((w) => w.text.startsWith('Drag across')), none.spots.some((s) => s.ink === LIGHT.kept)]).toEqual([true, false]);
  });
});
