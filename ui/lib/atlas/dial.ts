// The dial: one survey laid out at several pulls, how hard the conversations nearest one draw it against being kept
// apart from all the others. Low is one even land, high is tight knots. The wire has a few stops; between two of them
// everything stands on the way from the one to the other. No setting has other conversations, places or neighbours.
import { extentOf, toSheet } from './view';
import { sigmaOf } from './relief';
import type { AtlasData } from './data';

/** A setting the survey was laid out at, and the share of a neighbourhood that is still one there (0 to 1). */
export interface Stop { pull: number; kept: number }
/** Where everything is at a stop, in sheet units: the points, and where each place's name stands. */
export interface Laid { x: Float32Array; y: Float32Array; centres: [number, number][] }
export interface Dial {
  /** Every stop, the one the atlas opens at among them, by pull. */
  stops: Stop[];
  /** Which of them it opens at. */
  opens: number;
  /** Where everything is at each; null until somebody turns the dial. */
  laid: Laid[] | null;
}

const num = (v: unknown): number => (typeof v === 'number' && Number.isFinite(v) ? v : NaN);

/** The wire's `dial`, which names its stops (`?dial=1` lays them out too: `laidOf`). null for none, or a malformed one. */
export function dialOf(wire: any, kept: number): Dial | null {
  const at = num(wire?.at), stops: Stop[] = [{ pull: at, kept }];
  if (!Array.isArray(wire?.stops)) return null;
  for (const s of wire.stops) stops.push({ pull: num(s?.pull), kept: num(s?.neighbours_kept) });
  stops.sort((a, b) => a.pull - b.pull);
  if (stops.length < 2 || !(stops[0]!.pull > 0) || stops.some((s, i) => !Number.isFinite(s.kept) || !Number.isFinite(s.pull) || (i > 0 && s.pull === stops[i - 1]!.pull))) return null;
  return { stops, opens: stops.findIndex((s) => s.pull === at), laid: null };
}

/** Where everything is at each stop of `a`'s dial, by the answer to `?dial=1`; null when that is of another map. */
export function laidOf(a: AtlasData, body: any): Laid[] | null {
  const said: any[] = Array.isArray(body?.dial?.stops) ? body.dial.stops : [];
  if (!a.dial || body?.layout?.survey !== a.survey || body.points?.ids?.length !== a.n || body.points.ids.some((id: unknown, i: number) => id !== a.ids[i])) return null;
  const out: Laid[] = [];
  for (const [i, stop] of a.dial.stops.entries()) {
    if (i === a.dial.opens) { out.push({ x: a.x, y: a.y, centres: a.clusters.map((c) => [c.cx, c.cy]) }); continue; }
    const s = said.find((q) => q?.pull === stop.pull);
    if (s?.x?.length !== a.n || s?.y?.length !== a.n || s?.centres?.length !== a.clusters.length) return null;
    out.push({ x: Float32Array.from(s.x, toSheet), y: Float32Array.from(s.y, toSheet), centres: s.centres.map((c: number[]) => [toSheet(c[0]!), toSheet(c[1]!)]) });
  }
  return out;
}

/** How far round the dial a pull is, 0 to 1 to a thousandth: each doubling is as far as the next. */
export function turnOf(d: Dial, pull: number): number {
  const lo = Math.log(d.stops[0]!.pull), hi = Math.log(d.stops.at(-1)!.pull);
  return Math.round(Math.min(1, Math.max(0, (Math.log(pull) - lo) / (hi - lo))) * 1000) / 1000;
}
/** The pull at a turn, as an area's filter writes it (three figures); a stop's own where it stands on one. */
export function pullAt(d: Dial, turn: number): number {
  const on = d.stops.find((s) => Math.abs(turnOf(d, s.pull) - turn) < 0.0005);
  if (on) return on.pull;
  const lo = Math.log(d.stops[0]!.pull), hi = Math.log(d.stops.at(-1)!.pull);
  return Number(Math.exp(lo + (hi - lo) * Math.min(1, Math.max(0, turn))).toPrecision(3));
}

/** The two stops a pull is between, and how far from the first to the second. */
function between(d: Dial, pull: number): [number, number, number] {
  const last = d.stops.length - 1;
  if (pull <= d.stops[0]!.pull) return [0, 0, 0];
  if (pull >= d.stops[last]!.pull) return [last, last, 0];
  const j = d.stops.findIndex((s) => s.pull >= pull), a = Math.log(d.stops[j - 1]!.pull), b = Math.log(d.stops[j]!.pull);
  return d.stops[j]!.pull === pull ? [j, j, 0] : [j - 1, j, (Math.log(pull) - a) / (b - a)];
}

/** The share of a neighbourhood that is still one at a pull; `exact` on a stop, where it was measured. */
export function keptAt(d: Dial, pull: number): { kept: number; exact: boolean } {
  const [i, j, u] = between(d, pull), a = d.stops[i]!.kept, b = d.stops[j]!.kept;
  return { kept: a + (b - a) * u, exact: i === j };
}

/** Every point at a pull, into `x` and `y`. The dial is laid out. */
export function pointsAt(laid: Laid[], d: Dial, pull: number, x: Float32Array, y: Float32Array): void {
  const [i, j, u] = between(d, pull), a = laid[i]!, b = laid[j]!;
  for (let p = 0; p < x.length; p++) {
    x[p] = a.x[p]! + (b.x[p]! - a.x[p]!) * u;
    y[p] = a.y[p]! + (b.y[p]! - a.y[p]!) * u;
  }
}

/** The atlas at another setting, under a number of its own; null until the dial is laid out. */
export function turned(a: AtlasData, pull: number, seq: number): AtlasData | null {
  const d = a.dial;
  if (!d?.laid) return null;
  const x = new Float32Array(a.n), y = new Float32Array(a.n), [i, j, u] = between(d, pull), from = d.laid[i]!.centres, to = d.laid[j]!.centres;
  pointsAt(d.laid, d, pull, x, y);
  return {
    ...a, seq, pull, x, y, extent: extentOf(x, y, a.n, 3 * sigmaOf(a.n)), neighboursKept: keptAt(d, pull).kept,
    clusters: a.clusters.map((c, k) => ({ ...c, cx: from[k]![0] + (to[k]![0] - from[k]![0]) * u, cy: from[k]![1] + (to[k]![1] - from[k]![1]) * u })),
  };
}

/** The dial in words. A stop has a name; a setting between two is between them. */
const NAMES: Record<string, string> = { 0.4: 'dust', 1: 'continents', 2.2: 'islands', 8: 'knots' };
export const nameOf = (pull: number): string => NAMES[pull] ?? '';
export function settingSaid(d: Dial, pull: number): string {
  const [i, j] = between(d, pull), a = nameOf(d.stops[i]!.pull), b = nameOf(d.stops[j]!.pull);
  return i === j ? a || `pull ${pull}` : a && b ? `${a} to ${b}` : `pull ${pull}`;
}
