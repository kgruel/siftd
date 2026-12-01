// The field's sources. The draw cannot tell the view anything (no channel
// back), so what the view shows of the field comes through these, answered
// synchronously from the same module state the draw reads:
//
//   fieldLens      the hovered grain's card (the same pick the draw rings)
//   fieldBrush     a drag's snapped span as the draft it writes, `on:A..B`
//   fieldLandings  when and where the heaviest grains of a flight will land, for the sound
//   fieldProbe     what the draw knows, as numbers a journey can `expect state`
import type { Result, Sources } from '../../app.contract.d.ts';
import { kinOf, loadCorpus, type Conversation } from '../corpus';
import { compact, dollars, longWhen } from '../format';
import { parseRange } from '../mesh';
import { harnessKey, harnessName } from '../table';
import { DRAFT, FIELD, HELD, JEWEL, targetsFor, type Targets } from './store';
import { H, J, KX, KY, S, TOSS, ZX, ZY, followed, transition, triggerOf } from './sim';
import { inBand, pick, shownAt } from './lens';
import { snapSpan, spanToken } from './clock';
import { fitsLoupe, seen } from './draw';
import { fitCard, placeCard, showCard, CARD, type FittedCard, type Placed } from './card';

type Lens = Result<'fieldLens'>;
const NONE: Lens = { id: '', x: 0, y: 0, title: '', workspace: '', via: '', viaName: '', by: '', ore: '', model: '', when: '', took: '', tokens: '', cost: '', cache: '', agents: '', errors: '', branch: '', kin: '', near: false, fresh: 0, spill: false, w: 0, h: 0, eh: CARD.eyebrow, cx: 0, cy: 0, lines: 1, lineage: false, cross: false, place: '', placeLines: 0 };
/** A press this close to a grain (in the loupe's space) opens it; farther, it brushes. */
export const ON_GRAIN = 6;

/** A duration in words: "40 s", "12 min", "2 h 5 min", "3 d". */
export function took(ms: number): string {
  if (!(ms > 0)) return '';
  const s = Math.round(ms / 1000);
  if (s < 60) return `${s} s`;
  const m = Math.round(s / 60);
  if (m < 60) return `${m} min`;
  const h = Math.floor(m / 60);
  if (h < 48) return m % 60 === 0 ? `${h} h` : `${h} h ${m % 60} min`;
  return `${Math.round(h / 24)} d`;
}

// The card's layout and placement live in card.ts (the loupe's draw reads the placement for its
// leader); they are re-exported here, where the card is answered.
export { CARD, EYEBROW_DROP, FACTS_DROP, META_DROP, fitCard, placeCard, type CardFacts } from './card';

/** The share of a conversation's input read from the cache, as the card says it (`96% cache`), or '' when unknown. */
export const cacheShare = (u: Conversation['usage']): string => (u && u.input > 0 ? `${Math.round((u.cacheRead / u.input) * 100)}% cache` : '');

// The corpus once loaded (it is loaded once and kept). The card is asked on every pointer
// move: answered at once rather than awaited, it lands in the move's own commit instead of a
// second one a microtask later, and Exact runs its whole-tree hooks after every commit
// (README, "Exact"). Only the first ask, before the corpus is known here, waits for it.
let known: readonly Conversation[] | null = null;
// Where the card stands for the grain it shows: where the loupe showed that grain when it was
// picked. The loupe moves the grain under the pointer; the card does not follow (it never slides).
// `fresh` counts the grains picked: the card stays mounted while the pointer goes from grain to
// grain (a remount cost more than the move), and fades in again when this changes.
let shown = { seq: -1, i: -1, x: 0, y: 0, fresh: 0 };
// The card's facts, size and place for the grain shown, fitted once a grain (not on every move).
let card: FittedCard & { place: Placed } = { facts: { title: '', via: '', model: '', workspace: '', when: '', took: '', tokens: '', cost: '', cache: '', agents: '', errors: '', branch: '' }, w: CARD.min, h: 0, lines: 1, lineage: false, place: { x: 0, y: 0, w: 0, h: 0, cornerX: 0, cornerY: 0 } };

export const fieldLens: Sources['fieldLens'] = (args) =>
  known ? lensOf(args, known) : loadCorpus().then((all) => { known = all; return lensOf(args, all); });

function lensOf([px, py, seq, offset, lx]: [number, number, number, number, number], all: readonly Conversation[]): Lens {
  const t = targetsFor(seq);
  if (!t || px < 0 || S.awakeN > 0) return NONE;
  const i = pick(t, px, py);
  if (i < 0) return NONE;
  const c = all[i];
  if (!c || c.id !== t.ids[i]) return NONE;
  const kids = kinOf(all).get(c.id)?.length ?? 0;
  const [x, y, r] = shownAt(t, i, px, py);
  if (shown.seq !== t.seq || shown.i !== i) {
    shown = { seq: t.seq, i, x: Math.round(x), y: Math.round(y), fresh: shown.fresh + 1 };
    const fitted = fitCard({
      title: c.opening !== '' ? c.opening.slice(0, 120) : c.agent !== '' ? `${c.agent} · ${c.name}` : c.name,
      via: c.harness === 'unknown' ? '' : harnessName(c.harness),
      model: c.model === 'unknown' ? '' : c.model,
      workspace: c.name,
      when: longWhen(c.at, offset),
      took: took(c.ended - c.at),
      tokens: `${compact(c.tokens)} tokens`,
      cost: c.cost === null ? '–' : dollars(c.cost),
      cache: cacheShare(c.usage),
      agents: kids > 0 ? `◆${kids} sub-agent${kids === 1 ? '' : 's'}` : c.kin === 'subagent' ? `sub-agent${c.agent !== '' ? `: ${c.agent}` : ''}` : '',
      errors: c.errors > 0 ? `${c.errors}† failed call${c.errors === 1 ? '' : 's'}` : '',
      branch: c.branch,
    });
    // Placed once a grain, beside where the loupe showed it then, inside the field's edges.
    const x0 = t.clock ? t.clock.x0 : 8, x1 = t.clock ? t.clock.x1 : t.width - 8;
    card = { ...fitted, place: placeCard(shown.x, shown.y, fitted.w, fitted.h, lx ?? 0, x0, x1) };
    showCard(t.seq, i, card.place);
  }
  const f = card.facts;
  return {
    id: c.id,
    x: shown.x,
    y: shown.y,
    title: f.title,
    workspace: f.workspace,
    via: harnessKey(c.harness),
    viaName: f.via,
    by: c.vendor,
    ore: c.ore,
    model: f.model,
    when: f.when,
    took: f.took,
    tokens: f.tokens,
    cost: f.cost,
    cache: f.cache,
    agents: f.agents,
    errors: f.errors,
    branch: f.branch,
    kin: c.kin,
    near: Math.hypot(x - px, y - py) <= Math.max(ON_GRAIN, r + 3),
    fresh: shown.fresh,
    spill: !fitsLoupe(t, i, lx ?? 0),
    w: card.w,
    h: card.h,
    eh: CARD.eyebrow,
    cx: card.place.x,
    cy: card.place.y,
    lines: card.lines,
    lineage: card.lineage,
    // Under the loupe, a grain of the pan drops its crosshair to the ruler (and on the plate to the cost scale).
    cross: inBand(t, px, py) && (t.mode === 'when' || t.mode === 'plate') && !(t.f[i]! & HELD),
    place: '',
    placeLines: 0,
  };
}

export const fieldBrush: Sources['fieldBrush'] = ([bx, px, seq]) => {
  const t = targetsFor(seq);
  if (!t || !t.clock || bx < 0 || px < 0) return { token: '', x0: 0, x1: 0, label: '', count: 0 };
  const span = snapSpan(t.clock, bx, px);
  const token = spanToken(t.clock, span);
  let count = 0;
  for (let i = 0; i < t.n; i++) {
    // What reaches the slot: the kept, and what the draft holds.
    if (t.f[i]! & HELD && !(t.f[i]! & DRAFT)) continue;
    const at = t.at[i]!;
    if (at >= span.a && at < span.b) count++;
  }
  const range = parseRange(token.slice(3));
  return { token, x0: Math.round(span.x0), x1: Math.round(span.x1), label: range?.name ?? token.slice(3), count };
};

// ---- Landings: the heaviest grains of a flight, predicted from the same model --------------

const SOUNDING = new Set(['commit', 'lift', 'turn', 'arrange']);
/** At most this many landings a flight (twelve voices a second), four to a frame. */
export const VOICES = 12, PER_FRAME = 4;

/** When grain i lands (ms from now), by the same transitions the draw steps it with (contact left out). */
function landingOf(t: Targets, i: number, fresh: boolean, factor: number): number {
  const m = t.mass[i]!;
  let dx = S.x[i]! - t.x[i]!, dy = S.y[i]! - t.y[i]!, vx = S.vx[i]!, vy = S.vy[i]! - (fresh ? (J * factor) / m : 0);
  const [a11, a12, a21, a22] = transition(KX, ZX, m), [b11, b12, b21, b22] = transition(KY, ZY, m);
  for (let k = 1; k < 240; k++) {
    const nx = a11 * dx + a12 * vx; vx = a21 * dx + a22 * vx; dx = nx;
    const ny = b11 * dy + b12 * vy; vy = b21 * dy + b22 * vy; dy = ny;
    if (Math.abs(dx) < 2 && Math.abs(dy) < 2 && Math.abs(vx) + Math.abs(vy) < 40) return k * H * 1000;
  }
  return 2000;
}

export const fieldLandings: Sources['fieldLandings'] = ([seq]) => {
  const t = targetsFor(seq);
  if (!t) return { seq, hits: [] };
  const already = S.seq === seq;
  const prev = already ? targetsFor(S.prevSeq) : followed();
  const trigger = already ? S.trigger : triggerOf(prev, t);
  if (!SOUNDING.has(trigger) || S.n === 0) return { seq, hits: [] };
  const factor = (TOSS[trigger] ?? 0) * (t.wide ? 1 : 0.3);
  const movers: number[] = [];
  const n = Math.min(t.n, S.n);
  for (let i = 0; i < n; i++) {
    const moves = already ? S.isAwake[i] === 1 : Math.abs(S.tx[i]! - t.x[i]!) > 0.5 || Math.abs(S.ty[i]! - t.y[i]!) > 0.5;
    if (moves) movers.push(i);
  }
  movers.sort((a, b) => t.mass[b]! - t.mass[a]! || a - b);
  const frames = new Map<number, number>();
  const hits: Result<'fieldLandings'>['hits'] = [];
  for (const i of movers.slice(0, VOICES * 2)) {
    if (hits.length >= VOICES) break;
    const dt = landingOf(t, i, !already, factor);
    const frame = Math.floor(dt / 16.7);
    if ((frames.get(frame) ?? 0) >= PER_FRAME) continue;
    frames.set(frame, (frames.get(frame) ?? 0) + 1);
    const m = t.mass[i]!;
    const held = (t.f[i]! & HELD) !== 0;
    hits.push({
      src: held ? 'assets/sounds/held.wav' : m < 1.8 ? 'assets/sounds/grain-a.wav' : m < 3 ? 'assets/sounds/grain-b.wav' : 'assets/sounds/grain-c.wav',
      dt: Math.round(dt),
      gain: Math.round(100 * 0.25 * (0.45 + 0.55 * Math.min(1, (m - 1) / 4))) / 100,
      group: '',
      rate: Math.round(100 * (held ? Math.max(0.8, 1.2 - 0.1 * (m - 1)) : Math.max(0.6, Math.min(1.8, 1.8 - 0.3 * (m - 1))))) / 100,
      pan: Math.round(100 * Math.max(-0.8, Math.min(0.8, (t.x[i]! / Math.max(1, t.width)) * 1.6 - 0.8))) / 100,
    });
  }
  hits.sort((a, b) => a.dt - b.dt);
  return { seq, hits };
};

/** The pan's jewels and each bay's mode, for a journey to assert without reading pixels. */
function strataOf(t: Targets | undefined): { horizon: boolean; jewels: number; bays: string } {
  if (!t) return { horizon: false, jewels: 0, bays: '' };
  let jewels = 0;
  if (t.horizon) for (let i = 0; i < t.n; i++) if ((t.f[i]! & (JEWEL | FIELD | HELD)) === (JEWEL | FIELD)) jewels++;
  return { horizon: t.horizon, jewels, bays: t.bays.map((b, k) => `${k}:${b.mode}:${b.held}`).join(',') };
}

/**
 * A style refused at run time, as the page's journal says it: a computed value a row does not take is unset
 * (`invalid clip-path value "inset(…)"; unset`), a binding that threw is unset (`… trapped …; unset`), a list
 * a corner does not take is unset (`unset border-radius: … is not a value it takes`). Nothing else shows it.
 */
export const REFUSED = /^invalid \S+ value .*; unset$|trapped .*; unset$|^unset \S+: .* is not a value it takes$/;

/** Each refusal in the page's runtime journal once, without its time: '' when none (or no journal, off the web). */
export function refusedStyles(journal: unknown): string {
  if (!Array.isArray(journal)) return '';
  const seen = new Set<string>();
  for (const l of journal) {
    const line = String(l).replace(/^t=\S+\s+/, '');
    if (REFUSED.test(line)) seen.add(line);
  }
  return [...seen].join(' | ');
}

export const fieldProbe: Sources['fieldProbe'] = ([_tick]) => ({
  refused: refusedStyles((globalThis as { exact?: { journal?: unknown } }).exact?.journal),
  ...strataOf(followed()),
  ghosts: seen.ghosts,
  morphs: seen.morphs,
  n: S.n,
  awake: S.awakeN,
  animating: S.awakeN > 0,
  retargets: S.retargets,
  seq: S.seq,
  trigger: S.trigger,
  wholes: seen.stillWhole,
  renders: seen.flyRenders,
  shed: seen.shed,
  hot: seen.hot,
  loupe: seen.loupe,
});
