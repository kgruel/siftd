// Plate III, the days: the dot-matrix calendar as numbers. A calendar page up to
// 62 days, then one band per year of week columns. Area is weight; colour is the
// lab when one holds two thirds of the day. No clock: the time zone is a
// `utcOffset` in minutes, starts are epoch seconds.

export interface DayRecord {
  /** Epoch seconds. */
  start: number;
  weight: number;
  lab: string;
  /** Optional: false when the conversation has no known price. */
  priced?: boolean;
}

export type DaysForm = 'page' | 'bands';

export interface Dot {
  /** The ISO day, `2026-11-17`. */
  key: string;
  /** Local day number: days since 1970-01-01 of the viewer's calendar. */
  day: number;
  x: number;
  y: number;
  /** Area is proportional to weight; an empty day is a 1.5 px seed. */
  r: number;
  weight: number;
  /** Conversations that started that day. */
  count: number;
  /** The lab (mapped through the `ore` option) holding at least two thirds of the day's weight, else null. */
  ore: string | null;
  /** False only for a day with records, all of them known to be unpriced (the cost basis draws it hollow). */
  priced: boolean;
  /** Within the first to the last active day; bands draw the whole calendar year around it. */
  inSpan: boolean;
  /** `on:2026-11-17`. */
  mesh: string;
  /** 0 = Monday. */
  row: number;
  col: number;
  /** The day of the month, for the page's numerals. */
  dom: number;
}

export interface DayLabel {
  kind: 'weekday' | 'month' | 'week' | 'year';
  /** '' for a bare tick. */
  text: string;
  /** The mesh token that stands it up. */
  token: string;
  x: number;
  y: number;
}

export interface Band { year: number; y: number; cols: number }

export interface DaysFacts {
  activeDays: number;
  spanDays: number;
  longestRun: number;
  heaviest: { key: string; weight: number; label: string } | null;
}

export interface Days {
  form: DaysForm;
  width: number;
  height: number;
  pitch: number;
  /** The widest a dot may be drawn. */
  rMax: number;
  /** How far right of and below its cell's centre a dot sits (the page's numeral has the top left); 0 in bands. */
  nudge: number;
  /** First and last active local day numbers; null with no activity. */
  first: number | null;
  last: number | null;
  dots: Dot[];
  labels: DayLabel[];
  bands: Band[];
  facts: DaysFacts;
  /** "Active 21 of 22 days; longest run 14; heaviest 17 Nov". */
  sentence: string;
}

export interface DaysOptions {
  utcOffset: number;
  /** The width available. */
  width: number;
  /** Lab order (the first listed wins a tie for dominance, which two thirds already makes impossible). */
  labs?: readonly string[];
  /** Maps a lab to the ore token a dot wears; the lab itself when omitted. */
  ore?: (lab: string) => string;
}

const DAY = 86_400_000;
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
const INITIALS = ['M', 'T', 'W', 'T', 'F', 'S', 'S'];
const DOW_TOKENS = ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun'];

/** A span of this many local days or fewer is a calendar page. */
export const PAGE_DAYS = 62;
export const PAGE_PITCH = 44;
export const BAND_PITCH = 20;
export const SEED = 1.5;
/**
 * The page's numeral, the day of the month at a cell's top left: its left edge and
 * baseline in the cell, its size, and two digits' advance (the mono's 0.6 em).
 */
export const NUMERAL = { x: 2, baseline: 9, size: 8.5, width: 2 * 0.6 * 8.5 } as const;
/** On the page a dot sits this share of the pitch right of and below its cell's centre, away from the numeral. */
export const PAGE_NUDGE = 0.07;
/** The page's widest dot as a share of the pitch, and the least room it leaves the numeral (px). */
export const PAGE_R = 0.41, NUMERAL_CLEAR = 2;

const GUTTER = 36; // the page's left margin for week ticks
const HEAD = 24; // the page's weekday row
const YEAR_ROW = 36;
const MONTH_ROW = 18;
const TICK_ROW = 10;
const BAND_GAP = 20;

const two = (n: number) => String(n).padStart(2, '0');
export const dayNumber = (y: number, m: number, d: number) => Date.UTC(y, m, d) / DAY;
export function isoOf(day: number): string {
  const d = new Date(day * DAY);
  return `${d.getUTCFullYear()}-${two(d.getUTCMonth() + 1)}-${two(d.getUTCDate())}`;
}
/** 0 = Monday. */
export const weekday = (day: number) => (((day + 3) % 7) + 7) % 7;

/** The ISO week of the week whose Monday is `monday` (a local day number). */
export function isoWeek(monday: number): { year: number; week: number } {
  const thursday = monday + 3;
  const year = new Date(thursday * DAY).getUTCFullYear();
  const jan1 = dayNumber(year, 0, 1);
  return { year, week: Math.floor((thursday - jan1) / 7) + 1 };
}
const weekToken = (monday: number) => {
  const { year, week } = isoWeek(monday);
  return `on:${year}-W${two(week)}`;
};

interface Tally { weight: number; count: number; unpriced: number; labs: Map<string, number> }

export function daysOf(records: readonly DayRecord[], opts: DaysOptions): Days {
  const oreOf = opts.ore ?? ((lab: string) => lab);
  const tally = new Map<number, Tally>();
  let first = Infinity, last = -Infinity;
  for (const r of records) {
    const day = Math.floor((r.start * 1000 + opts.utcOffset * 60_000) / DAY);
    first = Math.min(first, day);
    last = Math.max(last, day);
    let t = tally.get(day);
    if (!t) { t = { weight: 0, count: 0, unpriced: 0, labs: new Map() }; tally.set(day, t); }
    t.count++;
    if (r.priced === false) t.unpriced++;
    if (r.weight > 0 && Number.isFinite(r.weight)) {
      t.weight += r.weight;
      t.labs.set(r.lab, (t.labs.get(r.lab) ?? 0) + r.weight);
    }
  }
  const any = tally.size > 0;
  const spanDays = any ? last - first + 1 : 0;
  const form: DaysForm = spanDays <= PAGE_DAYS ? 'page' : 'bands';
  const maxWeight = Math.max(0, ...[...tally.values()].map((t) => t.weight));

  const width = Math.max(0, opts.width);
  let pitch: number, rMax: number, nudge = 0;
  const labels: DayLabel[] = [];
  const bands: Band[] = [];
  const dots: Dot[] = [];
  let height = 0;

  const dotAt = (day: number, col: number, row: number, x: number, y: number): Dot => {
    const t = tally.get(day);
    const weight = t?.weight ?? 0;
    const r = weight > 0 && maxWeight > 0 ? Math.min(rMax, Math.max(2, rMax * Math.sqrt(weight / maxWeight))) : SEED;
    let ore: string | null = null;
    if (t && weight > 0) {
      for (const [lab, w] of t.labs) if (w * 3 >= weight * 2) ore = oreOf(lab);
    }
    const key = isoOf(day);
    return {
      key, day, x, y, r, weight, count: t?.count ?? 0, ore,
      priced: !(t && t.count > 0 && t.unpriced === t.count),
      inSpan: any && day >= first && day <= last,
      mesh: `on:${key}`, row, col, dom: new Date(day * DAY).getUTCDate(),
    };
  };

  if (form === 'page') {
    pitch = Math.max(1, Math.min(PAGE_PITCH, (width - GUTTER) / 7));
    // A day's numeral has its cell's top left; the dot sits a little right of and below the
    // centre, and is never wide enough to reach the numeral's nearest corner.
    nudge = pitch * PAGE_NUDGE;
    const c = pitch / 2 + nudge;
    rMax = Math.max(SEED, Math.min(pitch * PAGE_R, Math.hypot(c - NUMERAL.x - NUMERAL.width, c - NUMERAL.baseline) - NUMERAL_CLEAR));
    INITIALS.forEach((text, i) => labels.push({ kind: 'weekday', text, token: `dow:${DOW_TOKENS[i]}`, x: GUTTER + i * pitch + c, y: HEAD / 2 }));
    if (any) {
      const start = first - weekday(first);
      const rows = Math.floor((last - start) / 7) + 1;
      height = HEAD + rows * pitch;
      for (let row = 0; row < rows; row++) {
        const monday = start + row * 7;
        labels.push({ kind: 'week', text: `W${two(isoWeek(monday).week)}`, token: weekToken(monday), x: GUTTER / 2, y: HEAD + row * pitch + c });
      }
      for (let day = first; day <= last; day++) {
        const off = day - start;
        const col = weekday(day), row = Math.floor(off / 7);
        const d = new Date(day * DAY);
        const x = GUTTER + col * pitch + c, y = HEAD + row * pitch + c;
        dots.push(dotAt(day, col, row, x, y));
        if (d.getUTCDate() === 1 || day === first) {
          // The month's name sits at the row where it begins, right of the grid.
          const m = d.getUTCMonth();
          if (d.getUTCDate() === 1) {
            labels.push({ kind: 'month', text: MONTHS[m]!, token: `on:${d.getUTCFullYear()}-${two(m + 1)}`, x: GUTTER + 7 * pitch + 8, y });
          }
        }
      }
      // A page that never reaches a month's first still names the month it is in.
      if (!labels.some((l) => l.kind === 'month')) {
        const d = new Date(first * DAY);
        labels.push({ kind: 'month', text: MONTHS[d.getUTCMonth()]!, token: `on:${d.getUTCFullYear()}-${two(d.getUTCMonth() + 1)}`, x: GUTTER + 7 * pitch + 8, y: HEAD + c });
      }
    } else {
      height = HEAD;
    }
  } else {
    const years: number[] = [];
    for (let y = new Date(first * DAY).getUTCFullYear(); y <= new Date(last * DAY).getUTCFullYear(); y++) years.push(y);
    const mondayOf = (y: number) => { const j = dayNumber(y, 0, 1); return j - weekday(j); };
    const colsOf = (y: number) => Math.floor((dayNumber(y, 11, 31) - mondayOf(y)) / 7) + 1;
    const maxCols = Math.max(53, ...years.map(colsOf));
    pitch = Math.min(BAND_PITCH, width / maxCols);
    rMax = pitch * 0.45;
    const grid = 7 * pitch;
    const stride = YEAR_ROW + MONTH_ROW + grid + TICK_ROW + BAND_GAP;
    years.forEach((year, i) => {
      const top = i * stride;
      const monday0 = mondayOf(year);
      const cols = colsOf(year);
      bands.push({ year, y: top, cols });
      labels.push({ kind: 'year', text: String(year), token: `on:${year}`, x: 0, y: top + YEAR_ROW - 8 });
      const gridTop = top + YEAR_ROW + MONTH_ROW;
      for (let m = 0; m < 12; m++) {
        const d1 = dayNumber(year, m, 1);
        labels.push({
          kind: 'month', text: MONTHS[m]!, token: `on:${year}-${two(m + 1)}`,
          x: Math.floor((d1 - monday0) / 7) * pitch, y: top + YEAR_ROW + MONTH_ROW - 5,
        });
      }
      for (let c = 0; c < cols; c++) {
        labels.push({ kind: 'week', text: '', token: weekToken(monday0 + c * 7), x: c * pitch + pitch / 2, y: gridTop + grid + TICK_ROW / 2 });
      }
      const from = dayNumber(year, 0, 1), to = dayNumber(year, 11, 31);
      for (let day = from; day <= to; day++) {
        const col = Math.floor((day - monday0) / 7), row = weekday(day);
        dots.push(dotAt(day, col, row, col * pitch + pitch / 2, gridTop + row * pitch + pitch / 2));
      }
    });
    height = years.length * stride - BAND_GAP;
  }

  return { form, width, height, pitch, rMax, nudge, first: any ? first : null, last: any ? last : null, dots, labels, bands, ...factsOf(dots, any, spanDays) };
}

function factsOf(dots: readonly Dot[], any: boolean, spanDays: number): { facts: DaysFacts; sentence: string } {
  const inSpan = dots.filter((d) => d.inSpan);
  let activeDays = 0, run = 0, longestRun = 0;
  let heaviest: Dot | null = null;
  for (const d of inSpan) {
    if (d.count > 0) {
      activeDays++;
      run++;
      longestRun = Math.max(longestRun, run);
      if (!heaviest || d.weight > heaviest.weight) heaviest = d;
    } else run = 0;
  }
  const label = heaviest ? `${heaviest.dom} ${MONTHS[Number(heaviest.key.slice(5, 7)) - 1]}` : '';
  const facts: DaysFacts = {
    activeDays, spanDays, longestRun,
    heaviest: heaviest ? { key: heaviest.key, weight: heaviest.weight, label } : null,
  };
  const sentence = !any ? 'No days to read.'
    : `Active ${activeDays} of ${spanDays} days; longest run ${longestRun}${heaviest ? `; heaviest ${label}` : ''}`;
  return { facts, sentence };
}

// ---- Pointing ----------------------------------------------------------------------

/** The day whose cell holds the point (a cell is a pitch-wide square, its dot nudged inside it), or null. */
export function hitDays(days: Days, x: number, y: number): string | null {
  const half = days.pitch / 2;
  for (const d of days.dots) {
    if (d.inSpan && Math.abs(x - d.x + days.nudge) <= half && Math.abs(y - d.y + days.nudge) <= half) return d.key;
  }
  return null;
}

/** `on:2026-11-10..2026-11-17`, ordered; one day is just `on:2026-11-10`. */
export function rangeToken(dayA: string, dayB: string): string {
  const [lo, hi] = dayA <= dayB ? [dayA, dayB] : [dayB, dayA];
  return lo === hi ? `on:${lo}` : `on:${lo}..${hi}`;
}

/** What a dragged run holds, for the live caption: "8 days · 61 conversations". */
export function rangeFacts(dots: readonly Dot[], a: string, b: string): { from: string; to: string; days: number; weight: number; count: number } {
  const [from, to] = a <= b ? [a, b] : [b, a];
  let days = 0, weight = 0, count = 0;
  for (const d of dots) {
    if (!d.inSpan || d.key < from || d.key > to) continue;
    days++;
    weight += d.weight;
    count += d.count;
  }
  return { from, to, days, weight, count };
}

// ---- The morph ---------------------------------------------------------------------

/** Radii only: `b`'s layout, each dot's radius moved from `a`'s. `t` 0 is `a`, 1 is `b`. */
export function mixDays(a: Days, b: Days, t: number): Days {
  if (t <= 0) return a;
  if (t >= 1) return b;
  const was = new Map(a.dots.map((d) => [d.key, d.r]));
  const dots = b.dots.map((d) => {
    const r0 = was.get(d.key);
    return r0 === undefined ? d : { ...d, r: r0 + (d.r - r0) * t };
  });
  return { ...b, dots };
}
