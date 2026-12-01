// The X-Ray's log: one bore's instruments run down the same hole as its drill core. Every track is laid from the
// core's own beds (lib/transcript.ts `coreOf`: the same weights, so a bed's band in the core is the same band here;
// a bed shared by several turns is cut into equal bands, one a turn), drawn in the px of the depth box the view
// reports, so a 1 px line lands on a pixel. What a track draws is what the server measured (`turn_metrics`, on
// the Reader's own base fetch with `?visible=metrics`: lib/reader.ts `conversationBase`), and the calls of each
// turn as the narrative has them. A number nobody measured is -1 in a row, `–` on the page, and draws nothing.
//
// Tracks, left to right: the tops' names; CALLS (the seven families in a fixed order, a column each, the eye
// learns them; a cell's upright hatch denser in three steps with the count; a failure notched at the edge as the
// core notches it); CTX and COST stepped on one track, told apart by line (context solid, on a standard scale, 0
// to 200K or 0 to 1M, that wraps when a turn leaves it; the running cost long-dashed, on the conversation's own 1-2-5 scale);
// TIME, each turn's duration as a bar on a log scale from 1 s to 1 h.
import type { Result, Sources } from '../app.contract.d.ts';
import { conversationBase } from './reader';
import { FAMILIES, coreOf, coreScale, itemsOf, parseShow, weighTurn, type Bed, type Item } from './transcript';
import { clock, compact } from './format';
import { loadCorpus, type Conversation } from './corpus';
import { SPAWNS, depthOf } from './lineage';

type XRayView = Result<'xray'>;
type TurnMetric = XRayView['rows'][number];
type Curve = XRayView['ctx'];
type Lanes = XRayView['lanes'];
type Top = XRayView['tops'][number];
type Read = XRayView['read'][number];
type Mark = Curve['marks'][number];

// ---- Geometry ---------------------------------------------------------------------------------------------
/** The log's frame, in px. `head` and `foot` are the tray's: its top to its core's inner top (border, padding, the
 *  stamped header on two lines, the gap, the core's border) and its core's inner foot to its bottom (the border, the
 *  gap, the XRAY key's foot of 24 px, the padding), so the depth box stands exactly beside the core (reader.contract
 *  `CoreTray`; measured 52 and 50 at every width). */
export const LOG = { head: 52, foot: 50, padL: 16, padR: 12, gap: 6, topsW: 70, cell: 11, notch: 7, timeW: 66, ctxMin: 72 } as const;
/** A top's name is at most this many stamped letters (the lane is sized for them, 7 px a letter), and never cut. */
export const TOP_CHARS = 10;
/** The families' columns in CALLS, in lib/transcript.ts `FAMILIES` order, by the codes their headers stamp. */
export const FAMILY_CODES = ['RN', 'RD', 'ED', 'SR', 'FE', 'DL', 'OT'] as const;
/** CALLS: seven columns and the failures' notch. */
export const CALLS_W = FAMILY_CODES.length * LOG.cell + LOG.notch;
/** Context's scales: one of two standard ones, the common window and the long one, so a curve means the same in
 *  every conversation on its scale (the header says which); a turn past it wraps. */
export const CTX_MAX = 200_000;
export const CTX_LONG = 1_000_000;
/** Duration's scale: log, 1 s to 1 h. */
export const TIME_LO = 1_000;
export const TIME_HI = 3_600_000;
/** The default depth box, before the view has reported its own. */
const DEFAULT_W = 348, DEFAULT_H = 600;

/** Where each track stands across a depth box `w` px wide. */
export function lanesOf(w: number): Lanes {
  const width = Math.max(w, LOG.topsW + CALLS_W + LOG.ctxMin + LOG.timeW + 3 * LOG.gap);
  const callsX = LOG.topsW + LOG.gap;
  const ctxX = callsX + CALLS_W + LOG.gap;
  const timeX = width - LOG.timeW;
  return { topsX: 0, topsW: LOG.topsW, callsX, callsW: CALLS_W, ctxX, ctxW: timeX - LOG.gap - ctxX, timeX, timeW: LOG.timeW };
}

/** Each turn's band down the log (shares, 0 to 1): its bed's, or an equal cut of a bed it shares. */
export function bandsOf(beds: Bed[], n: number): { top: number[]; span: number[] } {
  const top = new Array<number>(n).fill(0), span = new Array<number>(n).fill(0);
  for (const b of beds) {
    const k = b.last - b.first + 1;
    for (let t = b.first; t <= b.last && t < n; t += 1) {
      top[t] = b.top + ((t - b.first) / k) * b.span;
      span[t] = b.span / k;
    }
  }
  return { top, span };
}

const r1 = (v: number) => Math.round(v * 10) / 10;
/** A depth in px on the pixel's middle, so a 1 px horizontal rule is one row of pixels. */
const rowAt = (share: number, h: number) => Math.round(share * h) + 0.5;
/** An x in px on a pixel's middle, inside [0, w]. */
const colAt = (x: number, w: number) => Math.min(w - 0.5, Math.max(0.5, Math.floor(x + 1e-6) + 0.5));

// ---- What each turn did -------------------------------------------------------------------------------------
export interface TurnCalls { families: number[]; failed: number; spawned: number }

/** Each turn's calls by family (FAMILIES order) and its failures, as the narrative has them (the core counts the same). */
export function callsOf(items: Item[][]): TurnCalls[] {
  return items.map((list) => {
    const families = FAMILIES.map(() => 0);
    let failed = 0, spawned = 0;
    for (const it of list) if (it.kind === 'call') {
      families[FAMILIES.indexOf(it.family as (typeof FAMILIES)[number])] += it.count;
      failed += it.failed;
      if (SPAWNS.includes(it.name)) spawned += it.count;
    }
    return { families, failed, spawned };
  });
}

/** A cell's density step for `n` calls over `k` turns (a bed's): none; one a turn at most; up to four; more. */
export const stepOf = (n: number, k = 1): number => (n <= 0 ? 0 : n <= k ? 1 : n <= 4 * k ? 2 : 3);
/** The hatch's lines in a column, by step (px from the column's left): one; every third px (the core's own); every second. */
const HATCH: number[][] = [[], [5.5], [2.5, 5.5, 8.5], [1.5, 3.5, 5.5, 7.5, 9.5]];

/** A bed of CALLS: the core's bed, and its turns' calls by family and failures added up. */
export interface CallBed { top: number; span: number; first: number; k: number; families: number[]; failed: number }

export function callBedsOf(beds: Bed[], calls: TurnCalls[]): CallBed[] {
  return beds.map((b) => {
    const families = FAMILIES.map(() => 0);
    let failed = 0;
    for (let t = b.first; t <= b.last; t += 1) {
      const c = calls[t];
      if (!c) continue;
      c.families.forEach((n, f) => { families[f]! += n; });
      failed += c.failed;
    }
    return { top: b.top, span: b.span, first: b.first, k: b.last - b.first + 1, families, failed };
  });
}

/** CALLS, a cell a bed (as the core's): a path a density step, the columns' rules, and the notches (runs of beds with a failure). */
export function callsTrack(beds: CallBed[], h: number) {
  const paths = ['', '', ''];
  const notches: XRayView['notches'] = [];
  let runEnd = -2;
  beds.forEach((b, i) => {
    const y0 = Math.round(b.top * h), band = Math.round((b.top + b.span) * h) - y0;
    // A bed with room keeps a pixel of ground below it, so a column's cells read as beds.
    const y1 = y0 + Math.max(1, band - (band >= 6 ? 1 : 0));
    b.families.forEach((n, f) => {
      const s = stepOf(n, b.k);
      if (s === 0) return;
      for (const dx of HATCH[s]!) paths[s - 1] += `M${f * LOG.cell + dx} ${y0}V${y1}`;
    });
    if (b.failed > 0) {
      // A run of beds that failed is one notch, named by its first turn; never thinner than the core's (3 px).
      const last = notches[notches.length - 1];
      if (last && runEnd === i - 1) last.h = Math.max(3, y0 + band - last.y);
      else notches.push({ y: y0, h: Math.max(3, band), turn: b.first });
      runEnd = i;
    }
  });
  let rules = '';
  for (let f = 1; f < FAMILY_CODES.length; f += 1) rules += `M${f * LOG.cell + 0.5} 0V${h}`;
  rules += `M${FAMILY_CODES.length * LOG.cell + 0.5} 0V${h}`;
  return { calls: paths, callRules: rules, notches };
}

// ---- Curves ----------------------------------------------------------------------------------------------------
/** A value's place on a scale, in passes of it: 0.5 is half way across, 1.3 has wrapped once and come in again. */
export const linear = (v: number, max: number) => (max > 0 ? v / max : 0);
export const logScale = (ms: number) => (ms <= TIME_LO ? 0 : Math.log10(ms / TIME_LO) / Math.log10(TIME_HI / TIME_LO));

/**
 * A stepped curve down the depth: each turn a constant (a vertical stroke over its band), joined across the
 * turn's foot. Where a turn leaves the scale it wraps: it goes out at one edge and comes in at the other, and
 * that stretch is the `wrapped` path (dashed in the view), stamped `x2` (or x3…) where it comes in. A turn with
 * no measure (null) breaks the curve.
 */
export function steppedCurve(passes: (number | null)[], top: number[], span: number[], w: number, h: number): { solid: string; wrapped: string; marks: Mark[] } {
  let solid = '', wrapped = '';
  const marks: Mark[] = [];
  let prev: { x: number; pass: number } | null = null;
  const add = (pass: number, d: string) => { if (pass === 0) solid += d; else wrapped += d; };
  passes.forEach((p, t) => {
    if (p === null || !Number.isFinite(p) || p < 0) { prev = null; return; }
    // A value right at the scale's end stands at its edge; past it, it has wrapped.
    const pass = Math.min(9, Math.max(0, Math.ceil(p - 1e-9) - 1));
    const x = colAt((p - pass) * w, w);
    const y0 = rowAt(top[t]!, h), y1 = rowAt(top[t]! + span[t]!, h);
    if (prev === null) add(pass, `M${x} ${y0}`);
    else if (prev.pass === pass) add(pass, `H${x}`);
    else {
      const up = pass > prev.pass;
      add(prev.pass, `H${up ? w : 0}`);
      add(pass, `M${up ? 0 : w} ${y0}H${x}`);
    }
    if (pass > 0 && (prev === null || prev.pass !== pass)) marks.push({ x: 2, y: y0, label: `x${pass + 1}` });
    add(pass, `V${y1}`);
    prev = { x, pass };
  });
  // Two stamps never touch: a later one within a stamp's height of the last kept is dropped.
  const kept: Mark[] = [];
  for (const m of marks) if (kept.length === 0 || m.y - kept[kept.length - 1]!.y >= 14) kept.push(m);
  return { solid, wrapped, marks: kept };
}

/**
 * Bars from the left, one a turn (TIME): the filled bars, and their stepped edge as the curve. A log scale does not
 * wrap (a second pass of 1 s to 1 h would be 1 h to 150 days): a turn past the scale is a full bar with its
 * duration stamped at its right end (`labels[t]`, `14H`).
 */
export function barsTrack(passes: (number | null)[], top: number[], span: number[], w: number, h: number, labels: string[] = []): { fill: string; solid: string; wrapped: string; marks: Mark[] } {
  let fill = '';
  const wrapped = '';
  const marks: Mark[] = [];
  passes.forEach((p, t) => {
    if (p === null || !Number.isFinite(p) || p < 0) return;
    const y0 = Math.round(top[t]! * h), band = Math.round((top[t]! + span[t]!) * h) - y0;
    const y1 = y0 + Math.max(1, band - (band >= 6 ? 1 : 0));
    const x = Math.max(1, Math.round(Math.min(1, p) * w));
    fill += `M0 ${y0}H${x}V${y1}H0Z`;
    const label = labels[t] ?? '';
    if (p > 1 && label !== '' && (marks.length === 0 || y0 - marks[marks.length - 1]!.y >= 14)) marks.push({ x: w - 4 - label.length * 7, y: y0, label });
  });
  // The bars' stepped edge, the curve a driller reads (rate of penetration), over the first pass of the scale.
  const edge = steppedCurve(passes.map((p) => (p === null ? null : Math.min(p, 0.99999))), top, span, w, h).solid;
  return { fill, solid: edge, wrapped, marks };
}

/** The scale's divisions across a track: rules at each fraction (`heavy` ones apart). */
function divisionsOf(fractions: number[], w: number, h: number): string {
  return fractions.map((f) => `M${colAt(f * w, w)} 0V${h}`).join('');
}

/** The smallest of 1, 2, 5 × 10^k that is at least `v`. */
export function niceCeil(v: number): number {
  if (!(v > 0)) return 1;
  const k = Math.pow(10, Math.floor(Math.log10(v)));
  for (const m of [1, 2, 5, 10]) if (m * k >= v * 0.9999999) return m * k;
  return 10 * k;
}

/** Dollars as a scale's numeral: `$0.50`, `$4`, `$150`, `$1.2K`. */
export function money(v: number): string {
  if (v >= 1000) return `$${r1(v / 1000)}K`;
  if (v >= 10) return `$${Math.round(v)}`;
  if (v >= 1) return `$${r1(v)}`;
  return `$${v.toFixed(2)}`;
}

/** A duration as the readout and the tops say it: `0.4s`, `12s`, `4m 12s`, `1h 04m`. */
export function took(ms: number): string {
  if (!(ms >= 0)) return '–';
  if (ms < 1000) return `${(ms / 1000).toFixed(1)}s`;
  const s = Math.round(ms / 1000);
  if (s < 60) return `${s}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m ${String(s % 60).padStart(2, '0')}s`;
  return `${Math.floor(s / 3600)}h ${String(Math.floor((s % 3600) / 60)).padStart(2, '0')}m`;
}

/** Dollars in a top's name, four characters at most, so `SPIKE $123` fits the lane whole: `$4`, `$123`, `$12K`. */
export function shortMoney(v: number): string {
  if (v < 999.5) return `$${Math.round(v)}`;
  if (v < 999_500) return `$${Math.round(v / 1000)}K`;
  return `$${Math.round(v / 1e6)}M`;
}

/** A long duration in a top's name: `40S`, `12M`, `3H`, `2D`. */
export function shortTook(ms: number): string {
  const s = Math.round(ms / 1000);
  return s < 60 ? `${s}S` : s < 3600 ? `${Math.round(s / 60)}M` : s < 172_800 ? `${Math.round(s / 3600)}H` : `${Math.round(s / 86_400)}D`;
}

// ---- Sittings: where the record stops ---------------------------------------------------------------------------
// The depth is turns, so the clock is out of the picture: an hour away and a second's pause between turns lie the
// same. Where the person went away (the next turn began 45 minutes or more after the last one ended), the record
// has a gap in it, and a geologist draws a gap in the record as an unconformity: a wavy rule across every track,
// with how long the gap was. So a long session reads at a glance as the sittings it was really worked in.
export const AWAY_MS = 45 * 60_000;

export interface Gap { turn: number; ms: number }

/** A prompt nobody answered (no response, nothing recorded after it: a compaction's summary, a prompt left): it began,
 *  but it never ended, and its stamp may be later than the next turn's (the order is the recorded order). */
export const unanswered = (r: TurnMetric | undefined): boolean => r !== undefined && r.responses === 0 && r.duration < 0;

/** The gaps in the record: before each turn that began `AWAY_MS` or more after the last turn that ended. A prompt
 *  nobody answered is a start like any other: the person was there when it was stamped, so it ends a gap (X17), and
 *  it ends at its own stamp. Only one stamped later than the next answered turn's start (a stamp that runs backwards,
 *  01M8G6PN's turns 40 to 43) is passed over, so it neither opens a false gap nor closes one (X16). */
export function gapsOf(rows: (TurnMetric | undefined)[], starts: number[]): Gap[] {
  const ats = rows.map((r, t) => r?.at || starts[t] || 0);
  // The start of the next answered turn below each turn, from the foot up (none: Infinity).
  const nextAnswered: number[] = [];
  for (let t = rows.length - 1, next = Infinity; t >= 0; t -= 1) {
    nextAnswered[t] = next;
    if (ats[t]! > 0 && !unanswered(rows[t])) next = ats[t]!;
  }
  const out: Gap[] = [];
  let end = 0;
  rows.forEach((r, t) => {
    const at = ats[t]!;
    if (at <= 0 || (unanswered(r) && at > nextAnswered[t]!)) return;
    if (end > 0 && at - end >= AWAY_MS) out.push({ turn: t, ms: at - end });
    end = Math.max(end, at + Math.max(0, r?.duration ?? 0));
  });
  return out;
}

/** How long at work: the union of the turns' own spans (X20). A turn that runs on past the next one's start (an
 *  Antigravity turn closed late) is counted once, never twice; a turn with no stamp adds its own duration. */
export function workOf(rows: (TurnMetric | undefined)[], starts: number[]): number {
  const spans = rows.flatMap((r, t) => (r && r.duration >= 0 ? [[r.at || starts[t] || 0, r.duration] as const] : [])).sort((a, b) => a[0] - b[0]);
  let work = 0, reach = -Infinity;
  for (const [at, ms] of spans) {
    if (at <= 0) { work += ms; continue; }
    const from = Math.max(at, reach);
    if (at + ms > from) work += at + ms - from;
    reach = Math.max(reach, at + ms);
  }
  return work;
}

/** The log's foot: how many sittings, how long at work (`workOf`), and over how long: the span is said whenever it
 *  exceeds the work by a tenth or more, whatever the count of sittings. */
export function sittingsOf(rows: (TurnMetric | undefined)[], starts: number[], gaps: Gap[]): string {
  const ats = rows.map((r, t) => r?.at || starts[t] || 0).filter((a) => a > 0);
  if (ats.length === 0) return '';
  const n = gaps.length + 1;
  const measured = rows.filter((r) => r && r.duration >= 0);
  const work = workOf(rows, starts);
  const last = rows.reduce((m, r, t) => Math.max(m, (r?.at || starts[t] || 0) + Math.max(0, r?.duration ?? 0)), 0);
  const span = last - Math.min(...ats);
  const lower = (ms: number) => took(ms).replace(/ 00?[sm]$/, '');
  const showSpan = span > 0 && (measured.length > 0 ? span >= 1.1 * work : n > 1);
  return [`${n} ${n === 1 ? 'sitting' : 'sittings'}`, measured.length > 0 ? `${lower(work)} at work` : '', showSpan ? `over ${lower(span)}` : ''].filter(Boolean).join(' · ');
}

/** The unconformities: one quiet 1 px zigzag (2 px from crest to trough) across each track at each gap's depth (a
 *  path in the depth box's px). Drawn under the tracks, so it never knocks out a curve or a hatch. */
export function wavesOf(ys: number[], lanes: Lanes): string {
  const spans: [number, number][] = [[lanes.callsX, lanes.callsX + lanes.callsW], [lanes.ctxX, lanes.ctxX + lanes.ctxW], [lanes.timeX, lanes.timeX + lanes.timeW]];
  let d = '';
  for (const y of ys) for (const [a, b] of spans) {
    d += `M${a} ${y}`;
    for (let x = a + 3, k = 0; x <= b; x += 3, k += 1) d += `L${x} ${y + (k % 2 === 0 ? -1 : 1)}`;
  }
  return d;
}

/** A break is left out within this many px of another top's rule, so no rule is ever doubled. */
export const WAVE_CLEAR = 8;

/** Which gaps are drawn: each but those within `WAVE_CLEAR` px of a kept top's rule that is not the gap's own. */
export function drawnGaps(gaps: Gap[], tops: Top[], top: number[], h: number): { turn: number; ms: number; y: number }[] {
  return gaps
    .map((g) => ({ ...g, y: rowAt(top[g.turn] ?? 0, h) - 0.5 }))
    .filter((g) => !tops.some((t) => !(t.kind === 'away' && t.turn === g.turn) && Math.abs(t.y - g.y) < WAVE_CLEAR));
}

/** A model's short word for a top, seven letters at most (`TO ` and it fill the lane): `claude-opus-5-5` OPUS,
 *  `gpt-6.2-astra` GPT6.2. A word, so it is abbreviated, never cut mid-name in the lane. */
export function modelWord(m: string): string {
  const s = m.toLowerCase().replace(/^[a-z]+\//, '').replace(/^claude-/, '');
  const parts = s.split(/[-_ ]+/).filter(Boolean);
  let w = parts[0] ?? '';
  if (['gpt', 'gemini', 'o', 'qwen', 'glm', 'kimi', 'grok'].includes(w) && parts[1] && /^[0-9]/.test(parts[1])) w = `${w}${parts[1]}`;
  return w.toUpperCase().slice(0, TOP_CHARS - 3);
}

/** What a change of model is called in the lane: the new model's word, or, where the last model has the same word (a
 *  change within one family: claude-opus-4-6 to claude-opus-4-7), what tells the two apart: the new version (`4.7`),
 *  else the first word that differs (`MAX`). `TO OPUS` on an Opus log reads as a change of family (X22). */
export function changeWord(prev: string[], next: string): string {
  const word = modelWord(next);
  const same = prev.find((p) => modelWord(p) === word);
  if (same === undefined) return word;
  // Its parts, the provider and `claude-` off and a date stamp dropped (`-20251101`).
  const parts = (m: string) => m.toLowerCase().replace(/^[a-z]+\//, '').replace(/^claude-/, '').split(/[-_ ]+/).filter((p) => p !== '' && !/^\d{6,}$/.test(p));
  const version = (ps: string[]) => {
    const i = ps.findIndex((p) => /^\d/.test(p));
    let j = i;
    while (j >= 0 && j < ps.length && /^\d/.test(ps[j]!)) j += 1;
    return i < 0 ? '' : ps.slice(i, j).join('.');
  };
  const a = parts(same), b = parts(next);
  const v = version(b);
  if (v !== '' && v !== version(a)) return v.toUpperCase().slice(0, TOP_CHARS - 3);
  return (b.find((p, i) => p !== a[i] && !/^\d/.test(p)) ?? word).toUpperCase().slice(0, TOP_CHARS - 3);
}

// ---- Formation tops ---------------------------------------------------------------------------------------------
/** How much each kind of top weighs when two would touch: the heaviest wins. */
export const TOP_WEIGHT: Record<string, number> = { compacted: 6, model: 5, away: 4.5, swarm: 4, failed: 3, spike: 2, longest: 1 };
/** A swarm of this many agents or more weighs above a change of model and a gap, below a compaction. */
export const BIG_SWARM = 20;
const BIG_SWARM_WEIGHT = 5.5;
/** A top's name hangs below its rule on a 12 px line; two closer than this would touch. */
export const TOP_ROOM = 15;

export interface TopCandidate { kind: string; name: string; turn: number; weight: number }

const median = (xs: number[]) => { if (xs.length === 0) return 0; const s = [...xs].sort((a, b) => a - b); return s[Math.floor((s.length - 1) / 2)]!; };

/** Where the ground changes, every candidate, before culling. */
export function topsOf(rows: TurnMetric[], calls: TurnCalls[], costBasis: string, gaps: Gap[] = [], linked: Map<number, number> = new Map()): TopCandidate[] {
  const out: TopCandidate[] = [];
  // A compaction: context falls to under half of what it was, from 20K or more.
  let lastCtx = -1;
  rows.forEach((r, t) => {
    if (r.context < 0) return;
    if (lastCtx >= 20_000 && r.context < lastCtx * 0.5) out.push({ kind: 'compacted', name: 'COMPACTED', turn: t, weight: TOP_WEIGHT.compacted! + lastCtx / 1e8 });
    lastCtx = r.context;
  });
  // A change of model: a model this turn that the last turn with one did not use.
  let lastModels: string[] = [];
  rows.forEach((r, t) => {
    if (r.models.length === 0) return;
    const fresh = r.models.filter((m) => !lastModels.includes(m));
    if (lastModels.length > 0 && fresh.length > 0) out.push({ kind: 'model', name: `TO ${changeWord(lastModels, fresh[fresh.length - 1]!)}`, turn: t, weight: TOP_WEIGHT.model! });
    lastModels = r.models;
  });
  // A swarm sent out: three or more agents sent in one turn. Where the archive links sub-agents to the turn, they are
  // counted (so the top and the SWARM paper agree); else the turn's spawn calls (`SPAWNS`), and nothing else.
  // A swarm of `BIG_SWARM` or more is the biggest event on most logs: it outranks a gap and a change of model (X12).
  calls.forEach((c, t) => {
    const n = linked.get(t) ?? c.spawned;
    if (n >= 3) out.push({ kind: 'swarm', name: `SWARM ${n}`, turn: t, weight: (n >= BIG_SWARM ? BIG_SWARM_WEIGHT : TOP_WEIGHT.swarm!) + n / 1e5 });
  });
  // A run of failures: consecutive turns that each failed a call, three or more failures in all (the metrics' count
  // when there are metrics, the narrative's otherwise).
  const fails = calls.map((c, t) => Math.max(rows[t]?.errors ?? 0, c.failed));
  for (let t = 0; t < fails.length;) {
    if (fails[t]! <= 0) { t += 1; continue; }
    let z = t, n = 0;
    while (z < fails.length && fails[z]! > 0) { n += fails[z]!; z += 1; }
    if (n >= 3) out.push({ kind: 'failed', name: n < 1000 ? `FAILED ${n}` : `FAIL ${n}`, turn: t, weight: TOP_WEIGHT.failed! + n / 1000 });
    t = z;
  }
  // A cost spike: a turn that cost five times the median priced turn, and a dollar or more.
  if (costBasis !== 'session') {
    const priced = rows.filter((r) => r.cost >= 0).map((r) => r.cost);
    const mid = median(priced);
    rows.forEach((r, t) => {
      if (r.cost >= 1 && mid > 0 && r.cost >= 5 * mid) out.push({ kind: 'spike', name: `SPIKE ${shortMoney(r.cost)}`, turn: t, weight: TOP_WEIGHT.spike! + r.cost / 1e6 });
    });
  }
  // A gap in the record: the person went away and came back (an unconformity).
  for (const g of gaps) out.push({ kind: 'away', name: `AWAY ${shortTook(g.ms)}`, turn: g.turn, weight: TOP_WEIGHT.away! + g.ms / 1e12 });
  // The longest turn, when it stands out: a minute or more, and three times the median.
  const measured = rows.filter((r) => r.duration >= 0);
  if (measured.length >= 2) {
    const longest = measured.reduce((a, b) => (b.duration > a.duration ? b : a));
    const t = rows.indexOf(longest);
    if (longest.duration >= 60_000 && longest.duration >= 3 * median(measured.map((r) => r.duration))) {
      out.push({ kind: 'longest', name: `LONG ${shortTook(longest.duration)}`, turn: t, weight: TOP_WEIGHT.longest! });
    }
  }
  return out;
}

/** How many tops of a kind a log names at most (the heaviest of them), and in all: a log ruled every inch reads as no log. */
export const TOP_MOST: Record<string, number> = { compacted: 6, model: 4, away: 6, swarm: 3, failed: 3, spike: 2, longest: 1 };
export const TOPS_MAX = 10;

/** The tops that fit: heaviest first, each kept only if its name stays clear of every name kept; then by depth. */
export function cullTops(cands: TopCandidate[], top: number[], h: number): Top[] {
  const kept: Top[] = [];
  const byWeight = [...cands].sort((a, b) => b.weight - a.weight || a.turn - b.turn);
  for (const c of byWeight) {
    const y = rowAt(top[c.turn] ?? 0, h) - 0.5;
    if (kept.length >= TOPS_MAX || kept.filter((k) => k.kind === c.kind).length >= (TOP_MOST[c.kind] ?? 1)) continue;
    if (kept.some((k) => k.turn === c.turn || Math.abs(k.y - y) < TOP_ROOM)) continue;
    // Near the foot a name stands above its rule (the view's flip): it must not land on a name hanging below another.
    const label = nameTop(y, h);
    if (kept.some((k) => Math.abs(nameTop(k.y, h) - label) < 13)) continue;
    kept.push({ kind: c.kind, name: c.name, turn: c.turn, y });
  }
  return kept.sort((a, b) => a.turn - b.turn);
}

/** Where a top's 12 px name stands: hanging 2 px below its rule, or, too near the foot for that, 1 px above it
 *  (xray.contract draws it so). */
export const nameTop = (y: number, h: number) => (y + 2 > h - 14 ? y - 13 : y + 2);

// ---- The readout ---------------------------------------------------------------------------------------------------
const FAMILY_WORDS = ['ran', 'read', 'edited', 'searched', 'fetched', 'delegated', 'other'];

// The readout's lines wrap inside the log's box (ruling X9), so each family and its count is held whole (a no-break
// space) and a line breaks only before a family's dot, so a wrapped line never ends in a dangling `·`: the dot heads
// the next line (ruling X14).
const NB = ' ';
const SEP = ` ·${NB}`;

export function readOf(r: TurnMetric | undefined, c: TurnCalls | undefined, prevModels: string[], at: number, offset: number, costBasis: string): Read {
  const families = c ? c.families.map((n, f) => (n > 0 ? `${FAMILY_WORDS[f]}${NB}${n}` : '')).filter(Boolean).join(SEP) : '';
  const shell = (r?.tags ?? []).filter((g) => g.name.startsWith('shell:')).map((g) => `${g.name.slice(6)}${NB}${g.calls}`).join(SEP);
  const models = r?.models ?? [];
  // Where the model changed, both in full: the one it left, then the one it took (X22).
  const left = prevModels.filter((m) => !models.includes(m));
  return {
    clock: at > 0 ? clock(at, offset) : '–',
    took: r ? took(r.duration) : '–',
    // A missing figure keeps its unit, so each dash says which figure it is (`$–`, `– ctx`; X21).
    cost: costBasis === 'session' ? 'session' : r && r.cost >= 0 ? (r.cost >= 1000 ? money(r.cost) : `$${r.cost.toFixed(2)}`) : '$–',
    ctx: r && r.context >= 0 ? compact(r.context) : '–',
    calls: families === '' ? 'no calls' : families,
    failed: c && c.failed > 0 ? `${c.failed} failed` : '',
    shell,
    model: models.length > 0 && models.some((m) => !prevModels.includes(m)) ? (left.length > 0 ? `${left.join(', ')} to ${models.join(', ')}` : models.join(', ')) : '',
    top: '',
    said: '',
  };
}

// ---- The source ---------------------------------------------------------------------------------------------------
const NONE_CURVE: Curve = { name: '', unit: '', lo: '', hi: '', said: '', solid: '', fill: '', wrapped: '', divisions: '', heavy: '', marks: [] };
const NONE: XRayView = {
  status: 'none', costBasis: '', rows: [], w: 0, h: 0, lanes: lanesOf(DEFAULT_W), edge: [], mid: [], fine: '', heavyGrid: '', waves: '', sittings: '', stops: [],
  calls1: '', calls2: '', calls3: '', callRules: '', notches: [], ctx: NONE_CURVE, cost: NONE_CURVE, time: NONE_CURVE, tops: [], read: [],
};

const measured = (v: unknown): number => (typeof v === 'number' && Number.isFinite(v) && v >= 0 ? v : -1);
const count = (v: unknown): number => (typeof v === 'number' && Number.isFinite(v) && v >= 0 ? Math.trunc(v) : 0);

/** The harness's own response (Claude Code's `<synthetic>`: an API error, an interrupt): no model wrote it, so it is
 *  never a model, and the context it reports (0) is no reading. */
export const SYNTHETIC = '<synthetic>';

/** Who replied in a row: a model (`model`); only the harness (`none`: its context unmeasured, its curve held, the
 *  readout saying so); or a model whose turn the harness's response closed, its context the harness's 0 (`held`). */
export function replyOf(r: any): 'model' | 'none' | 'held' {
  const all: unknown[] = Array.isArray(r?.models) ? r.models : [];
  if (!all.includes(SYNTHETIC)) return 'model';
  if (all.every((m) => m === SYNTHETIC)) return 'none';
  return r?.context_tokens === 0 ? 'held' : 'model';
}

/** Under this a context is no reading (X19). About 950 older Claude Code logs recorded only the uncached tail of each
 *  turn (7 to 10 tokens), never the context; a model is never sent less than its own instructions. */
export const CTX_FLOOR = 1_000;

/** One row of `turn_metrics.rows`, field by field. A `<synthetic>` is no model, and its context no reading; nor is a
 *  context under `CTX_FLOOR`, so neither draws, reads in the readout, or starts or ends a top. */
export function metricOf(r: any): TurnMetric {
  const tags = r?.tool_tags !== null && typeof r?.tool_tags === 'object' && !Array.isArray(r.tool_tags) ? Object.entries(r.tool_tags as Record<string, unknown>) : [];
  const context = replyOf(r) === 'model' ? measured(r?.context_tokens) : -1;
  return {
    turn: typeof r?.turn === 'number' ? Math.trunc(r.turn) : -1,
    at: Date.parse(String(r?.started_at ?? '')) || 0,
    duration: measured(r?.duration_ms),
    context: context >= CTX_FLOOR ? context : -1,
    cost: measured(r?.cost),
    cumulative: measured(r?.cumulative_cost),
    responses: count(r?.responses),
    calls: count(r?.tool_calls),
    errors: count(r?.tool_errors),
    models: Array.isArray(r?.models) ? r.models.map(String).filter((m: string) => m !== SYNTHETIC) : [],
    tags: tags
      .filter(([, n]) => typeof n === 'number' && n > 0)
      .sort((a, b) => (b[1] as number) - (a[1] as number) || (a[0] < b[0] ? -1 : 1))
      .map(([name, n]) => ({ name, calls: n as number })),
  };
}

/** The depth grid: a fine rule every tenth of the core's depth step (at least every turn), a heavy one at each step. */
function gridOf(n: number, top: number[], lanes: Lanes, h: number): { fine: string; heavy: string } {
  const { step } = coreScale(n);
  const fineStep = Math.max(1, Math.round(step / 10));
  const spans: [number, number][] = [[lanes.callsX, lanes.callsX + lanes.callsW], [lanes.ctxX, lanes.ctxX + lanes.ctxW], [lanes.timeX, lanes.timeX + lanes.timeW]];
  let fine = '', heavy = '';
  for (let t = fineStep; t < n; t += fineStep) {
    const y = rowAt(top[t]!, h);
    const d = spans.map(([a, b]) => `M${a} ${y}H${b}`).join('');
    if (t % step === 0) heavy += d; else fine += d;
  }
  return { fine, heavy };
}

/** A conversation as the base fetch brought it, drawn for a depth box `w` by `h` px: its log, or `none` without metrics. */
export function xrayOf(conv: any, w = DEFAULT_W, h = DEFAULT_H, offset = 0, linked: Map<number, number> = new Map()): XRayView {
  const m = conv?.turn_metrics;
  const turns: any[] = Array.isArray(conv?.turns) ? conv.turns : [];
  const hasMetrics = m !== null && typeof m === 'object' && Array.isArray(m.rows);
  if (!hasMetrics && turns.length === 0) return NONE;
  const W = w > 0 ? w : DEFAULT_W, H = h > 0 ? h : DEFAULT_H;
  const costBasis = hasMetrics && typeof m.cost_basis === 'string' ? m.cost_basis : '';
  const rows: TurnMetric[] = hasMetrics ? m.rows.map(metricOf) : [];
  // Who replied in each row (`replyOf`): a turn the harness's response closed is not measured, its curve held.
  const replies = new Map<TurnMetric | undefined, 'model' | 'none' | 'held'>(rows.map((r, i) => [r, replyOf(m.rows[i])]));
  // The core's own beds, from the same weights (lib/transcript.ts `toTranscript`): a turn's band is its bed's.
  const items = turns.map((t) => itemsOf(Array.isArray(t?.narrative) ? t.narrative : []));
  const show = parseShow('');
  const beds = coreOf(items.map((it, i) => weighTurn(typeof turns[i]?.prompt === 'string' ? turns[i].prompt : '', it, show)), []);
  const n = Math.max(turns.length, rows.length);
  const { top, span } = bandsOf(beds, n);
  const byTurn = (t: number) => rows.find((r) => r.turn === t) ?? rows[t];
  const metric = Array.from({ length: n }, (_, t) => byTurn(t));
  const lanes = lanesOf(W);
  const calls = callsOf(items);
  while (calls.length < n) calls.push({ families: FAMILIES.map(() => 0), failed: 0, spawned: 0 });

  const said = !hasMetrics ? 'NOT MEASURED' : '';
  // CTX: what the model was sent at the turn's last response, on a fixed scale.
  const ctxMax = metric.some((r) => r && r.context > CTX_MAX) ? CTX_LONG : CTX_MAX;
  // Across a turn the harness closed (an API error, an interrupt) the curve holds its last reading, never dropping to 0.
  let lastPass: number | null = null;
  const ctxPasses = metric.map((r) => {
    if (r && r.context >= 0) return (lastPass = linear(r.context, ctxMax));
    return (replies.get(r) ?? 'model') !== 'model' ? lastPass : null;
  });
  const ctxLine = steppedCurve(ctxPasses, top, span, lanes.ctxW, H);
  // A log with no reading left says so where its scale would stand, as UNPRICED does (X19).
  const ctx: Curve = {
    name: 'CTX', unit: 'TOK', lo: '0', hi: compact(ctxMax).replace('.0', '').toUpperCase(), said: said || (ctxPasses.every((p) => p === null) ? 'NOT RECORDED' : ''),
    ...ctxLine, fill: '', divisions: divisionsOf([0.1, 0.2, 0.3, 0.4, 0.6, 0.7, 0.8, 0.9], lanes.ctxW, H), heavy: divisionsOf([0.5], lanes.ctxW, H),
  };
  // COST: the conversation's running cost, on its own 1-2-5 scale (so it never wraps).
  const unpriced = hasMetrics && costBasis !== 'session' && metric.every((r) => !r || r.cumulative < 0);
  // Every turn null, yet the conversation has a cost: the wire nulls a turn when any one of its responses is unpriced,
  // so some were priced. It is part priced, not unpriced.
  const partPriced = unpriced && typeof conv?.cost === 'number' && conv.cost > 0;
  const costMax = niceCeil(Math.max(0, ...metric.map((r) => (r ? r.cumulative : -1))));
  const costLine = costBasis === 'session' || unpriced || !hasMetrics ? { solid: '', wrapped: '', marks: [] } : steppedCurve(metric.map((r) => (r && r.cumulative >= 0 ? linear(r.cumulative, costMax) : null)), top, span, lanes.ctxW, H);
  const cost: Curve = {
    name: 'COST', unit: 'USD', lo: '$0', hi: money(costMax), said: said || (costBasis === 'session' ? 'SESSION' : partPriced ? 'PART PRICED' : unpriced ? 'UNPRICED' : ''),
    ...costLine, fill: '', divisions: '', heavy: '',
  };
  if (cost.said !== '') { cost.lo = ''; cost.hi = ''; }
  // TIME: each turn's duration, a bar on a log scale; one past the scale is a full bar stamped with its duration.
  const timeBars = barsTrack(metric.map((r) => (r && r.duration >= 0 ? logScale(r.duration) : null)), top, span, lanes.timeW, H,
    metric.map((r) => (r && r.duration >= 0 ? shortTook(r.duration) : '')));
  const time: Curve = {
    name: 'TIME', unit: 'LOG', lo: '1S', hi: '1H', said: said || (metric.every((r) => !r || r.duration < 0) ? 'NOT MEASURED' : ''),
    solid: timeBars.solid, wrapped: timeBars.wrapped, marks: timeBars.marks, fill: timeBars.fill,
    // The rules at 10 s, 1 m and 10 m; 1 m heavy.
    divisions: divisionsOf([logScale(10_000), logScale(600_000)], lanes.timeW, H), heavy: divisionsOf([logScale(60_000)], lanes.timeW, H),
  };

  const grid = gridOf(n, top, lanes, H);
  const track = callsTrack(callBedsOf(beds, calls), H);
  const starts = turns.map((t) => Date.parse(String(t?.timestamp ?? '')) || 0);
  const gaps = gapsOf(metric, starts);
  const cands = topsOf(metric.map((r, t) => r ?? metricOf({ turn: t })), calls, costBasis, gaps, linked);
  const tops = cullTops(cands, top, H);
  // The breaks drawn, and every place `[` and `]` stop: each top kept, and each break drawn whether or not its name was.
  const breaks = drawnGaps(gaps, tops, top, H);
  const waves = wavesOf(breaks.map((g) => g.y), lanes);
  const stops = [...new Set([...tops.map((t) => t.turn), ...breaks.map((g) => g.turn)])].sort((a, b) => a - b);
  const named = new Map<number, string>(breaks.map((g) => [g.turn, `AWAY ${shortTook(g.ms)}`]));
  // Where two kinds fall on one turn the lane prints the heavier; the readout names each, the lane's first (X12).
  const whole = (s: string) => s.replace(/ /g, NB);
  for (const t of tops) {
    const also = cands.filter((c) => c.turn === t.turn && c.kind !== t.kind).sort((a, b) => b.weight - a.weight).map((c) => c.name);
    named.set(t.turn, also.length === 0 ? t.name : [t.name, ...also].map(whole).join(SEP));
  }
  let prevModels: string[] = [];
  const read = Array.from({ length: n }, (_, t) => {
    const r = metric[t];
    const at = r?.at || Date.parse(String(turns[t]?.timestamp ?? '')) || 0;
    const out = readOf(r, calls[t], t === 0 ? (r?.models ?? []) : prevModels, at, offset, costBasis);
    out.top = named.get(t) ?? '';
    // Why a turn has nothing measured: only the harness answered (X10), or nothing did (X15).
    const said = replies.get(r) === 'none' ? 'no model reply' : unanswered(r) ? 'no response' : '';
    if (said !== '') {
      out.said = said;
      if (out.calls === 'no calls') out.calls = '';
    }
    if (r && r.models.length > 0) prevModels = r.models;
    return out;
  });
  return {
    status: hasMetrics ? 'ready' : 'none', costBasis, rows, w: W, h: H, lanes,
    edge: top.map((t0) => r1(t0 * H)),
    mid: top.map((t0, t) => Math.round((t0 + span[t]! / 2) * H)),
    fine: grid.fine, heavyGrid: grid.heavy, waves, sittings: sittingsOf(metric, starts, gaps), calls1: track.calls[0]!, calls2: track.calls[1]!, calls3: track.calls[2]!, callRules: track.callRules, notches: track.notches,
    ctx, cost, time, tops, read, stops,
  };
}

/** The sub-agents the archive links to this conversation, by the turn each was sent from (lib/lineage.ts `depthOf`). */
export async function linkedOf(id: string, conv: any): Promise<Map<number, number>> {
  const out = new Map<number, number>();
  let all: Conversation[] = [];
  try { all = await loadCorpus(); } catch { return out; }
  const starts = (Array.isArray(conv?.turns) ? conv.turns : []).map((t: any) => Date.parse(String(t?.timestamp ?? '')) || 0);
  for (const c of all) if (c.parent === id && c.kin !== '' && c.id !== id) {
    const t = depthOf(starts, c.at);
    out.set(t, (out.get(t) ?? 0) + 1);
  }
  return out;
}

export const xray: Sources['xray'] = async ([id, offset, w, h]) => {
  try {
    const conv = await conversationBase(id);
    return xrayOf(conv, w, h, offset, await linkedOf(id, conv));
  } catch { return NONE; }
};
