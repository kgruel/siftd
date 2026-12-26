// The loupe's card: what it says, how wide and tall it is, and where it stands. The data module
// cannot measure text, so every length here is counted from the bundled faces' advances
// (lib/type.ts) and the card's own fixed line heights; the view sets exactly these (app.contract,
// the hover card), so the card is the size the leader on the loupe's canvas aims at.
import { LOUPE_W } from './lens';
import { MONO_EM, sansWidth, stampWidth } from '../type';
import { STAMP_PX } from '../plates/ink';
import { calledOf, type Conversation } from '../columns';
import { compact, dollars, longWhen, plural } from '../format';
import { harnessName } from '../table';

export const CARD = {
  widths: [256, 288, 320] as const,
  min: 256, max: 320,
  border: 1.5, padX: 14, padY: 12,
  eyebrow: STAMP_PX + 2, title: 18, row: 13, gapEyebrow: 6, gapTitle: 5, gapRow: 2,
  titlePx: 14, gapFacts: 10,
  dot: 6, gapDot: 5, mark: 14,
} as const;
/** The room inside the card for its lines. */
export const roomOf = (w: number) => w - 2 * CARD.padX - 2 * CARD.border;

/** The eyebrow's parts, dropped in this order when they do not fit (the model stays). */
export const EYEBROW_DROP = ['via'] as const;
/** The first telemetry row (where and when), dropped in this order (`when` always stays). */
export const META_DROP = ['took', 'workspace'] as const;
/** The third row (lineage, failures, branch), dropped in this order. The second (tokens, cost, cache) always fits. */
export const FACTS_DROP = ['branch', 'errors', 'agents'] as const;

export interface CardFacts {
  title: string; via: string; model: string;
  workspace: string; when: string; took: string;
  tokens: string; cost: string; cache: string;
  agents: string; errors: string; branch: string;
}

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

/** The share of its input read from the cache (`96% cached`), or '' when unknown. */
const cacheShare = (u: Conversation['usage']): string => (u && u.input > 0 ? `${Math.round((u.cacheRead / u.input) * 100)}% cached` : '');

/** What the card says of a conversation, over the pan and on the atlas. `agents`: how many it sent out itself (`agentsSent`, lib/corpus.ts); with none, what it is to the one that sent it. */
export const factsOf = (c: Conversation, agents: number, zone: string): CardFacts => ({
  title: calledOf(c).slice(0, 120),
  via: c.harness === 'unknown' ? '' : harnessName(c.harness),
  model: c.model === 'unknown' ? '' : c.model,
  workspace: c.name,
  when: longWhen(c.at, zone),
  took: took(c.ended - c.at),
  tokens: `${compact(c.tokens)} tokens`,
  cost: c.cost === null ? '–' : dollars(c.cost),
  cache: cacheShare(c.usage),
  agents: agents > 0 ? `◆${plural(agents, 'sub-agent')}` : c.kin === 'subagent' ? `sub-agent${c.agent !== '' ? `: ${c.agent}` : ''}` : '',
  errors: c.errors > 0 ? plural(c.errors, 'failed call') : '',
  branch: c.branch,
});

const join = (parts: number[], gap: number) => parts.reduce((s, w) => s + w, 0) + gap * Math.max(0, parts.length - 1);
/** The telemetry's size: 10 px on the pan's card; the atlas's card sets it at 11 (R5-5), the sheet's small text. */
export const FACT_PX = 10, ATLAS_FACT_PX = 11;
const mono = (px: number) => (s: string) => [...s].length * MONO_EM * px;
const dotted = () => CARD.dot + 2 * CARD.gapDot;
export const eyebrowWidth = (f: CardFacts) =>
  (f.via !== '' ? stampWidth(f.via) : 0) + (f.via !== '' && f.model !== '' ? dotted() : 0) + (f.model !== '' ? CARD.mark + stampWidth(f.model) : 0);
export const metaWidth = (f: CardFacts, px = FACT_PX) => join([f.workspace, f.when, f.took].filter((s) => s !== '').map(mono(px)), CARD.gapFacts);
export const figuresWidth = (f: CardFacts, px = FACT_PX) => join([f.tokens, f.cost, f.cache].filter((s) => s !== '').map(mono(px)), CARD.gapFacts);
export const lineageWidth = (f: CardFacts, px = FACT_PX) => join([f.agents, f.errors, f.branch !== '' ? `⑂ ${f.branch}` : ''].filter((s) => s !== '').map(mono(px)), CARD.gapFacts);

/** How many lines a title takes at `room` px, wrapping at spaces (at most `max`; a word wider than a line takes one of its own). */
export function titleLines(title: string, room: number, max = 2): number {
  const words = title.split(/\s+/).filter((w) => w !== '');
  if (words.length === 0) return 1;
  const space = sansWidth(' ', CARD.titlePx, 600);
  let lines = 1, at = 0;
  for (const w of words) {
    const ww = sansWidth(w, CARD.titlePx, 600);
    if (at > 0 && at + space + ww > room - 1) { lines++; at = ww; } else at += (at > 0 ? space : 0) + ww;
  }
  return Math.min(max, lines);
}

export interface FittedCard { facts: CardFacts; w: number; h: number; lines: number; lineage: boolean }

/**
 * Fit the card: the narrowest of its widths that holds the eyebrow and every fact line whole and the
 * title on one line; else the widest, where the eyebrow drops the harness, the first row drops the
 * duration and then the workspace, and the third drops the branch, then the failures, then the
 * lineage, until each fits on its one line. Nothing is ever cut inside a word or a number; the title
 * takes a second line, and only past that ends in an ellipsis. Its height follows from its lines. `px`: the
 * telemetry's size (its rows stay 13 px).
 */
export function fitCard(f: CardFacts, px = FACT_PX): FittedCard {
  const fits = (g: CardFacts, room: number) => eyebrowWidth(g) <= room && metaWidth(g, px) <= room && figuresWidth(g, px) <= room && lineageWidth(g, px) <= room;
  let w: number = CARD.max;
  for (const cw of CARD.widths) if (fits(f, roomOf(cw)) && titleLines(f.title, roomOf(cw)) === 1) { w = cw; break; }
  const room = roomOf(w), out = { ...f };
  for (const k of EYEBROW_DROP) { if (eyebrowWidth(out) <= room) break; out[k] = ''; }
  for (const k of META_DROP) { if (metaWidth(out, px) <= room) break; out[k] = ''; }
  for (const k of FACTS_DROP) { if (lineageWidth(out, px) <= room) break; out[k] = ''; }
  const lines = titleLines(out.title, room);
  const lineage = out.agents !== '' || out.errors !== '' || out.branch !== '';
  const rows = lineage ? 3 : 2;
  const h = 2 * CARD.border + 2 * CARD.padY + CARD.eyebrow + CARD.gapEyebrow + lines * CARD.title + CARD.gapTitle + rows * CARD.row + (rows - 1) * CARD.gapRow;
  return { facts: out, w, h, lines, lineage };
}


/** The card's top (table px): over the stage's head, as it always stood. */
export const CARD_TOP = 4;
/** It stands at least this far beside the grain (px from its centre to the card's edge), at most this far. */
export const CARD_REACH = { min: 30, max: 150 } as const;

export interface Placed { x: number; y: number; w: number; h: number; cornerX: number; cornerY: number }

/**
 * Where the card stands for a grain shown at (gx, gy): at the stage's top, beside the grain on the side
 * of the loupe's canvas (standing at lx) the grain is not on, so the leader from its ring to the card's
 * nearest corner always lies on that canvas; as far out as the grain is below the card's foot, so the
 * leader runs at 45°, as a draughtsman's does. Kept between x0 and x1 (the field's edges); flipped to
 * the other side if keeping it there would cover the grain.
 */
export function placeCard(gx: number, gy: number, w: number, h: number, lx: number, x0: number, x1: number): Placed {
  const foot = CARD_TOP + h;
  const reach = Math.max(CARD_REACH.min, Math.min(CARD_REACH.max, gy - foot));
  const at = (right: boolean) => Math.max(x0, Math.min(x1 - w, right ? gx + reach : gx - reach - w));
  const covers = (x: number) => gx > x - CARD_REACH.min / 2 && gx < x + w + CARD_REACH.min / 2 && gy < foot + CARD_REACH.min / 2;
  let right = gx < lx + LOUPE_W / 2, x = at(right);
  if (covers(x)) { right = !right; x = at(right); }
  const cx = Math.abs(gx - x) <= Math.abs(gx - (x + w)) ? x : x + w;
  const cy = Math.abs(gy - CARD_TOP) < Math.abs(gy - foot) ? CARD_TOP : foot;
  return { x: Math.round(x), y: CARD_TOP, w, h, cornerX: Math.round(cx), cornerY: cy };
}

// The source places the card when it answers; the loupe's canvas draws the leader to it. The draw
// cannot ask the view, so the placement is kept here, for the answer and grain it is of.

let shownCard: (Placed & { seq: number; i: number }) | null = null;
export function showCard(seq: number, i: number, p: Placed): void { shownCard = { ...p, seq, i }; }
export function hideCard(): void { shownCard = null; }
/** The card standing for grain i of answer seq, or null. */
export const cardFor = (seq: number, i: number) => (shownCard && shownCard.seq === seq && shownCard.i === i ? shownCard : null);
