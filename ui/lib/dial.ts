// Plate IV, the hours: a 24-hour dial as numbers. Seven weekday rings (Monday
// innermost), a rim bar per hour stacked by lab, and the hours the day starts and
// ends. No clock: time zone is a `utcOffset` in minutes, starts are epoch seconds.

export interface DialRecord {
  /** Epoch seconds. */
  start: number;
  weight: number;
  lab: string;
}

const HOUR = 3_600_000;
const DAY = 86_400_000;
/** A day of work runs from 04:00 to 04:00, so work past midnight belongs to the evening before. */
export const DAY_STARTS_AT = 4;

const WEEKDAY_TOKENS = ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun'];
const WEEKDAY_NAMES = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'];

const two = (n: number) => String(n).padStart(2, '0');

/** 9.6667 -> "09:40"; 23.999 -> "00:00". */
export function hhmm(hour: number): string {
  let minutes = Math.round((((hour % 24) + 24) % 24) * 60);
  if (minutes >= 1440) minutes -= 1440;
  return `${two(Math.floor(minutes / 60))}:${two(minutes % 60)}`;
}

/** Shade levels 0..4 by rank among the filled values: the same rule as the assay's rhythm chart. */
export function heatLevels(values: readonly number[]): number[] {
  const filled = values.filter((v) => v > 0).sort((a, b) => a - b);
  return values.map((v) => {
    if (v <= 0) return 0;
    let upto = 0;
    while (upto < filled.length && filled[upto]! <= v) upto++;
    return Math.min(4, Math.max(1, Math.ceil((4 * upto) / filled.length)));
  });
}

export interface DialCell {
  /** 0 = Monday. */
  day: number;
  hour: number;
  weight: number;
  level: number;
}

export interface RimBar {
  hour: number;
  weight: number;
  /** Length as a fraction of the tallest hour (the tallest is 1). */
  length: number;
  /** The stack by lab, in lab order; from and to are fractions of the tallest hour. */
  stack: { lab: string; weight: number; from: number; to: number }[];
}

export interface Hand { hour: number; label: string }

export interface Dial {
  /** 168 cells, Monday first, hour within day: index = day * 24 + hour. */
  cells: DialCell[];
  rim: RimBar[];
  total: number;
  /** Median first start of an active day (a day runs 04:00 to 04:00); null with no activity. */
  rises: Hand | null;
  /** Median last start of an active day. */
  sets: Hand | null;
  activeDays: number;
  /** The hour with the most weight (earliest on a tie); null with no weight. */
  busiest: number | null;
  /** Share of weight started at or after 21:00 or before 04:00. */
  nightShare: number;
  /** Circular mean of the start hour, weighted; null with no weight or no direction. */
  centre: Hand | null;
  facts: {
    activeDays: number;
    rises: string;
    sets: string;
    busiest: string;
    nightShare: number;
    centre: string;
  };
  /** One sentence for a reader without the chart. */
  sentence: string;
}

function median(xs: number[]): number {
  const s = [...xs].sort((a, b) => a - b);
  const n = s.length;
  return n % 2 ? s[(n - 1) / 2]! : (s[n / 2 - 1]! + s[n / 2]!) / 2;
}

/** `labs` is the order of the stack; labs not named in it follow, in order of first appearance. */
export function dialOf(records: readonly DialRecord[], utcOffset: number, labs: readonly string[] = []): Dial {
  const grid = new Array<number>(168).fill(0);
  const hourLab = Array.from({ length: 24 }, () => new Map<string, number>());
  const seen: string[] = [...labs];
  const firsts = new Map<number, number>(); // active day -> earliest ms since its 04:00
  const lasts = new Map<number, number>();
  let total = 0, night = 0, sx = 0, sy = 0;

  for (const r of records) {
    const ms = r.start * 1000 + utcOffset * 60_000;
    const day = Math.floor(ms / DAY);
    const dow = (((day + 3) % 7) + 7) % 7;
    const into = ms - day * DAY;
    const hour = Math.floor(into / HOUR);
    const w = r.weight > 0 && Number.isFinite(r.weight) ? r.weight : 0;
    grid[dow * 24 + hour]! += w;
    if (w > 0) {
      const m = hourLab[hour]!;
      m.set(r.lab, (m.get(r.lab) ?? 0) + w);
      if (!seen.includes(r.lab)) seen.push(r.lab);
      total += w;
      if (hour >= 21 || hour < DAY_STARTS_AT) night += w;
      const theta = (2 * Math.PI * into) / DAY;
      sx += w * Math.cos(theta);
      sy += w * Math.sin(theta);
    }
    const shifted = ms - DAY_STARTS_AT * HOUR;
    const d = Math.floor(shifted / DAY);
    const at = shifted - d * DAY;
    if (!firsts.has(d) || at < firsts.get(d)!) firsts.set(d, at);
    if (!lasts.has(d) || at > lasts.get(d)!) lasts.set(d, at);
  }

  const levels = heatLevels(grid);
  const cells = grid.map((weight, i) => ({ day: Math.floor(i / 24), hour: i % 24, weight, level: levels[i]! }));

  const totals = hourLab.map((m) => [...m.values()].reduce((n, x) => n + x, 0));
  const tallest = Math.max(0, ...totals);
  const rim: RimBar[] = totals.map((weight, hour) => {
    let from = 0;
    const stack = seen.filter((lab) => hourLab[hour]!.has(lab)).map((lab) => {
      const w = hourLab[hour]!.get(lab)!;
      const len = tallest > 0 ? w / tallest : 0;
      const part = { lab, weight: w, from, to: from + len };
      from += len;
      return part;
    });
    return { hour, weight, length: tallest > 0 ? weight / tallest : 0, stack };
  });

  const hand = (shiftedMs: number): Hand => {
    const hour = (DAY_STARTS_AT + shiftedMs / HOUR) % 24;
    return { hour, label: hhmm(hour) };
  };
  const activeDays = firsts.size;
  const rises = activeDays > 0 ? hand(median([...firsts.values()])) : null;
  const sets = activeDays > 0 ? hand(median([...lasts.values()])) : null;

  let busiest: number | null = null;
  for (let h = 0; h < 24; h++) if (totals[h]! > 0 && (busiest === null || totals[h]! > totals[busiest]!)) busiest = h;

  let centre: Hand | null = null;
  if (total > 0 && Math.hypot(sx, sy) > 1e-9 * total) {
    const angle = Math.atan2(sy, sx);
    const hour = ((angle / (2 * Math.PI)) * 24 + 24) % 24;
    centre = { hour, label: hhmm(hour) };
  }

  const nightShare = total > 0 ? night / total : 0;
  const facts = {
    activeDays,
    rises: rises?.label ?? '',
    sets: sets?.label ?? '',
    busiest: busiest === null ? '' : `${two(busiest)}:00`,
    nightShare,
    centre: centre?.label ?? '',
  };
  const sentence = activeDays === 0 || total <= 0
    ? 'No hours to read.'
    : `Work begins around ${facts.rises} and ends around ${facts.sets}; busiest at ${facts.busiest}; ${Math.round(nightShare * 100)}% started after 21:00 or before 04:00.`;
  return { cells, rim, total, rises, sets, activeDays, busiest, nightShare, centre, facts, sentence };
}

/** Weekday name for a ring, Monday 0. */
export const weekdayName = (d: number) => WEEKDAY_NAMES[d] ?? '';

// ---- Geometry: midnight at the top, clockwise, 15 degrees an hour --------------------

/** Radians per hour. */
export const HOUR_ANGLE = Math.PI / 12;

export interface Arc {
  /** Radians clockwise from twelve o'clock. For a canvas arc subtract `Math.PI / 2`. */
  a0: number;
  a1: number;
  r0: number;
  r1: number;
}

/** The cell of weekday ring `dayIndex` (Monday 0, innermost) at `hour`. */
export function cellArc(dayIndex: number, hour: number, r0: number, ringWidth: number, gap: number): Arc {
  const inner = r0 + dayIndex * (ringWidth + gap);
  return { a0: hour * HOUR_ANGLE, a1: (hour + 1) * HOUR_ANGLE, r0: inner, r1: inner + ringWidth };
}

/** The rim bar of `hour`, `length` px long from `rInner`. */
export function rimBar(hour: number, rInner: number, length: number): Arc {
  return { a0: hour * HOUR_ANGLE, a1: (hour + 1) * HOUR_ANGLE, r0: rInner, r1: rInner + length };
}

export interface DialGeometry {
  cx: number;
  cy: number;
  /** Inner radius of the Monday ring. */
  r0: number;
  ringWidth: number;
  gap: number;
  /** The rim's inner radius and its longest bar. */
  rimInner: number;
  rimMax: number;
}

export type DialHit = { kind: 'cell'; day: number; hour: number } | { kind: 'rim'; hour: number } | null;

export function hitDial(x: number, y: number, g: DialGeometry): DialHit {
  const dx = x - g.cx, dy = y - g.cy;
  const r = Math.hypot(dx, dy);
  let angle = Math.atan2(dx, -dy); // clockwise from the top
  if (angle < 0) angle += 2 * Math.PI;
  const hour = Math.min(23, Math.floor(angle / HOUR_ANGLE));
  if (r >= g.rimInner && r <= g.rimInner + g.rimMax) return { kind: 'rim', hour };
  for (let d = 0; d < 7; d++) {
    const inner = g.r0 + d * (g.ringWidth + g.gap);
    if (r >= inner && r <= inner + g.ringWidth) return { kind: 'cell', day: d, hour };
  }
  return null;
}

// ---- The morph ---------------------------------------------------------------------

/**
 * Between two dials of the same records under another weight: the rim's stacks and
 * the cells' shades move; the hands, facts and sentence are `b`'s (they say what is
 * true now). Cells carry a fractional `level` while they move.
 */
export function mixDial(a: Dial, b: Dial, t: number): Dial {
  if (t <= 0) return a;
  if (t >= 1) return b;
  const lerp = (x: number, y: number) => x + (y - x) * t;
  const cells = b.cells.map((c, i) => ({ ...c, level: lerp(a.cells[i]?.level ?? 0, c.level), weight: lerp(a.cells[i]?.weight ?? 0, c.weight) }));
  const rim = b.rim.map((bar, h) => {
    const was = a.rim[h];
    const before = new Map((was?.stack ?? []).map((s) => [s.lab, s]));
    const labs = [...new Set([...(was?.stack ?? []).map((s) => s.lab), ...bar.stack.map((s) => s.lab)])];
    const after = new Map(bar.stack.map((s) => [s.lab, s]));
    let from = 0;
    const stack = labs.map((lab) => {
      const len = lerp((before.get(lab)?.to ?? 0) - (before.get(lab)?.from ?? 0), (after.get(lab)?.to ?? 0) - (after.get(lab)?.from ?? 0));
      const part = { lab, weight: lerp(before.get(lab)?.weight ?? 0, after.get(lab)?.weight ?? 0), from, to: from + len };
      from += len;
      return part;
    });
    return { hour: h, weight: lerp(was?.weight ?? 0, bar.weight), length: lerp(was?.length ?? 0, bar.length), stack };
  });
  return { ...b, cells, rim };
}

// ---- Mesh tokens -------------------------------------------------------------------

const hourText = (h: number) => two((((Math.floor(h) % 24) + 24) % 24));

/** `at:22`. */
export const hourToken = (h: number) => `at:${hourText(h)}`;
/** `at:21-02`: from `a` round the dial to `b`, wrapping midnight when `b` is before `a`. */
export const hourRangeToken = (a: number, b: number) => `at:${hourText(a)}-${hourText(b)}`;
/** `dow:mon` for Monday 0 .. Sunday 6. */
export const dayToken = (d: number) => `dow:${WEEKDAY_TOKENS[((d % 7) + 7) % 7]}`;
