// What time draws on the atlas (time.ts): `atlasDays`, the dots of a span while it moves, on a canvas over the sheet so
// that the ground is not drawn again with them; and `atlasStrip`, the days under the map. At rest the sheet has the dots
// itself, as the sift keeps them, and `atlasDays` is empty.
import type { Frame } from '../../app.contract.d.ts';
import { group } from '../format';
import { ALPHAS, COLOURS, paint, type Paint } from '../field/palette';
import { targetsFor } from '../field/store';
import { mono, sans } from '../plates/ink';
import { monoWidth } from '../type';
import { atlasFor, type AtlasData } from './data';
import { KEYS, argsOnly, clearingsIn, drawGrains, gliding, schemeOf, shownView, whole, type C, type Lay } from './draw';
import { SQUARE_HALF, WHOLE_Z, growOf } from './draw-sizes';
import { zMaxOf } from './sheet';
import { saidOf } from './source-time';
import { barsOf, before, daysIn, headAt, laneOf, monthsOf, some, xOfDay, type Days, type Head, type Lane } from './time';
import { fitScale, mapRect, viewOf, type View } from './view';

/** While Play runs, what has just come in stands out for this many days, and what has just gone fades over the rest. */
export const FRESH = 7, FADE = 21;

const stretch = { order: new Int32Array(0), bounds: new Int32Array(KEYS + 1) };
/** The dots that began in `[from, end)`, in the order of their paint. */
export function layOf(lane: Lane, from: number, end: number): Lay {
  const lo = before(lane, from), hi = Math.max(lo, before(lane, end)), { bounds } = stretch;
  if (stretch.order.length < hi - lo) stretch.order = new Int32Array(Math.max(1024, 2 * (hi - lo)));
  bounds.fill(0);
  for (let q = lo; q < hi; q++) if (lane.point[q]! >= 0) bounds[lane.key[q]! + 1]!++;
  for (let k = 0; k < KEYS; k++) bounds[k + 1]! += bounds[k]!;
  const at = bounds.slice(0, KEYS);
  for (let q = lo; q < hi; q++) if (lane.point[q]! >= 0) stretch.order[at[lane.key[q]!]!++] = lane.point[q]!;
  return stretch;
}

/** The dots of a stretch once more, each `grown` px larger all round, at the alpha step its day has. */
function drawEdge(c: C, P: Paint, a: AtlasData, lane: Lane, v: View, z: number, scale: number, veils: readonly (readonly number[])[], from: number, end: number, grown: number, stepOf: (at: number) => number): void {
  const r = mapRect(v.w, v.h), snap = (q: number) => Math.round(q * scale) / scale;
  for (let q = before(lane, from), hi = before(lane, end); q < hi; q++) {
    const p = lane.point[q]!;
    if (p < 0) continue;
    const x = (a.x[p]! - v.cx) * v.k + v.w / 2, y = (a.y[p]! - v.cy) * v.k + v.h / 2;
    if (x < r.x0 || x > r.x1 || y < r.y0 || y > r.y1 || veils.some((b) => x >= b[0]! && x <= b[2]! && y >= b[1]! && y <= b[3]!)) continue;
    const key = lane.key[q]! - 5 * COLOURS, size = Math.min(3, Math.floor(key / COLOURS)), h = Math.min(SQUARE_HALF[size]! * growOf(z), z <= WHOLE_Z ? 1 : Infinity) + grown;
    c.fillStyle = P.fills[(key % COLOURS) * ALPHAS + stepOf(lane.at[q]!)]!;
    c.fillRect(snap(x - h), snap(y - h), 2 * h, 2 * h);
  }
}

const headOf = (lane: Lane, moves: boolean, span: Days, play: number, time: number, grows: boolean, still: boolean): Head =>
  (play > 0 ? headAt(lane, play, span, time, grows, still) : { from: span.from, end: span.to + 1, done: true });

const daysLast = { key: '', drawn: false };
export function drawDays(c: C, args: any[], frame: Frame): boolean {
  const [seq, fieldSeq, ax, ay, az, moves, from, to, play, grows, still, time, zone, names] = args as [number, number, number, number, number, boolean, number, number, number, boolean, boolean, number, string, number];
  const a = atlasFor(seq), t = targetsFor(fieldSeq);
  if (!moves || !a || a.status !== 'ready' || !t) {
    if (daysLast.drawn || whole(frame)) c.clearRect(0, 0, frame.width, frame.height);
    daysLast.drawn = false; daysLast.key = '';
    return false;
  }
  const lane = laneOf(a, t, zone, time), h = headOf(lane, moves, { from, to }, play, frame.time, grows, still);
  const v = shownView() ?? viewOf(a.extent, frame.width, frame.height, ax, ay, az, zMaxOf(a, frame.width, frame.height));
  const key = `${seq}|${fieldSeq}|${v.cx}|${v.cy}|${v.k}|${frame.width}|${frame.height}|${h.from}|${h.end}|${names}`, wakes = (play > 0 && !h.done) || gliding();
  if (argsOnly(frame) && key !== daysLast.key) return true;
  if (key === daysLast.key && !whole(frame)) return wakes;
  daysLast.key = key; daysLast.drawn = true;
  const P = paint(schemeOf(c), false), z = v.k / fitScale(a.extent, frame.width, frame.height), veils = clearingsIn(v, seq, z, names), r = mapRect(v.w, v.h);
  c.clearRect(0, 0, frame.width, frame.height);
  c.save();
  c.beginPath();
  c.rect(r.x0, r.y0, r.x1 - r.x0, r.y1 - r.y0);
  c.clip();
  const trails = play > 0 && !still;
  if (trails && !grows) drawEdge(c, P, a, lane, v, z, frame.scale, veils, h.from - FADE, h.from, 0, (at) => Math.max(0, Math.round((1 - (h.from - at) / FADE) * (ALPHAS - 3))));
  drawGrains(c, P, a, t, v, z, frame.scale, veils, layOf(lane, h.from, h.end));
  if (trails && !h.done) drawEdge(c, P, a, lane, v, z, frame.scale, veils, Math.max(h.from, h.end - FRESH), h.end, 0.9, () => ALPHAS - 1);
  c.restore();
  return wakes;
}


/** The strip, from its top (px): the span's words, the bars between their two lines, and the months. */
export const STRIP = { h: 64, words: 12, top: 18, floor: 46, months: 59 } as const;

const stripLast = { key: '' };
export function drawStrip(c: C, args: any[], frame: Frame): boolean {
  const [seq, fieldSeq, moves, from, to, play, grows, still, time, zone] = args as [number, number, boolean, number, number, number, boolean, boolean, number, string];
  const a = atlasFor(seq), t = targetsFor(fieldSeq), w = frame.width;
  const lane = a && a.status === 'ready' ? laneOf(a, t, zone, time) : null;
  if (!lane || lane.last < lane.first || w < 60) { c.clearRect(0, 0, w, frame.height); stripLast.key = ''; return false; }
  const span = { from, to }, h = headOf(lane, moves, span, play, frame.time, grows, still), on = play > 0 || some(span), wakes = play > 0 && !h.done;
  const key = `${seq}|${fieldSeq}|${time}|${zone}|${h.from}|${h.end}|${on}|${w}`;
  if (argsOnly(frame) && key !== stripLast.key) return true;
  if (key === stripLast.key && !whole(frame)) return wakes;
  stripLast.key = key;
  const P = paint(schemeOf(c), false), snap = (q: number) => Math.round(q * frame.scale) / frame.scale, { top, floor } = STRIP;
  c.clearRect(0, 0, w, frame.height);
  const hold = (x: number) => Math.min(xOfDay(lane, w, lane.last + 1), Math.max(xOfDay(lane, w, lane.first), x));
  const x0 = snap(hold(xOfDay(lane, w, h.from))), x1 = Math.max(x0 + 1, snap(hold(xOfDay(lane, w, h.end))));
  if (on) { c.fillStyle = P.t['kept.wash']; c.fillRect(x0, top - 3, x1 - x0, floor - top + 3); }
  const bars = barsOf(lane, w);
  const fill = (ink: string) => {
    c.fillStyle = ink;
    for (let k = 0; k < bars.n.length; k++) {
      if (bars.n[k] === 0) continue;
      const l = snap(bars.x0[k]!), long = Math.max(1, snap(bars.x1[k]!) - l - 1), high = Math.max(1, snap((bars.n[k]! / bars.most) * (floor - top)));
      c.fillRect(l, floor - high, long, high);
    }
  };
  fill(on ? P.t['ink.faint'] : P.t['ink.mute']);
  if (on) { c.save(); c.beginPath(); c.rect(x0, top - 3, x1 - x0, floor - top + 3); c.clip(); fill(P.t.kept); c.restore(); }
  c.fillStyle = P.t['ink.faint'];
  c.fillRect(xOfDay(lane, w, lane.first), floor, xOfDay(lane, w, lane.last + 1) - xOfDay(lane, w, lane.first), 1);
  c.textBaseline = 'alphabetic';
  c.textAlign = 'left';
  c.font = mono(10);
  for (const m of monthsOf(lane, w, (s) => monoWidth(s, 10))) {
    const x = snap(m.x);
    c.fillStyle = P.t['ink.faint'];
    c.fillRect(x, floor, 1, m.name === '' ? 3 : 6);
    if (m.name !== '') { c.fillStyle = P.t['ink.mute']; c.fillText(m.name, x + 4, STRIP.months); }
  }
  if (!on) {
    c.font = sans(12); c.fillStyle = P.t['ink.mute'];
    c.fillText('Drag across the days to keep a span of time.', xOfDay(lane, w, lane.first), STRIP.words);
    return wakes;
  }
  c.fillStyle = P.t.kept;
  for (const x of [x0, x1 - 2]) c.fillRect(x, top - 3, 2, floor - top + 3);
  const days = daysIn(h), empty = h.end <= h.from, n = empty ? 0 : before(lane, h.end) - before(lane, h.from), said = empty ? '' : `${saidOf(days)} · ${group(n)}`;
  const long = monoWidth(said, 11);
  c.font = mono(11); c.fillStyle = P.t['kept.ink'];
  c.fillText(said, snap(Math.max(xOfDay(lane, w, lane.first), Math.min(w - 10 - long, (x0 + x1 - long) / 2))), STRIP.words);
  return wakes;
}
export const resetTime = (): void => { daysLast.key = ''; daysLast.drawn = false; stripLast.key = ''; };
