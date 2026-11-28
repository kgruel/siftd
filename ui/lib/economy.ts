// The cache dividend and the token ledger: pure arithmetic over per-conversation
// usage. No clock, no DOM. The assay's headline sentence, Plate I's geometry and
// the "read as a table" twin all come from here, so a drawer places only what it
// is given. Unknown cost is null and is never summed as 0.
import { compact, dollars } from './format';

/** One conversation's usage. `input` is the true total: uncached + cache read + every cache write. */
export interface Usage {
  input: number;
  cacheRead: number;
  cacheWrite5m: number;
  cacheWrite1h: number;
  /** Cache writes whose tier was not recorded. */
  cacheWriteOther: number;
  output: number;
  /** Part of `output`; never added twice. */
  reasoning: number;
  /** Dollars; null = no known price. */
  cost: number | null;
  costUncached: number | null;
  costCacheRead: number | null;
  costCacheWrite: number | null;
  costOutput: number | null;
  /** Dollars caching saved (negative when it cost more); null when unpriced. */
  dividend: number | null;
}

export type KindKey = 'cacheRead' | 'uncached' | 'write5m' | 'write1h' | 'writeOther' | 'output';

/** The order the ledger lays its kinds in, left to right. */
export const KIND_ORDER: readonly KindKey[] = ['cacheRead', 'uncached', 'write5m', 'write1h', 'writeOther', 'output'];

export const KIND_LABELS: Record<KindKey, string> = {
  cacheRead: 'Cache read',
  uncached: 'Uncached',
  write5m: 'Cache write 5m',
  write1h: 'Cache write 1h',
  writeOther: 'Cache write, tier not recorded',
  output: 'Output',
};

/** How a drawer fills a segment; the drawer never chooses. Kinds are ink and hatch, never ore. */
export type Hatch = 'solid' | 'diagonal' | 'vertical' | 'cross' | 'horizontal' | 'mute' | 'stipple' | 'dashed' | 'kept';

export const KIND_HATCH: Record<KindKey, Hatch> = {
  cacheRead: 'diagonal',
  uncached: 'solid',
  write5m: 'vertical',
  write1h: 'cross',
  writeOther: 'horizontal',
  output: 'mute',
};

export interface Kind {
  key: KindKey;
  label: string;
  /** Over every conversation. */
  tokens: number;
  /** Over conversations with a known price only: the ones the dollars bar can speak for. */
  pricedTokens: number;
  /** Dollars paid for this kind over priced conversations; null when nothing is priced. */
  dollars: number | null;
  /** Share of all tokens. */
  tokenShare: number;
  /** Share of the paid dollars; null when `dollars` is. */
  dollarShare: number | null;
}

export interface Economy {
  conversations: number;
  input: number;
  uncached: number;
  cacheRead: number;
  write5m: number;
  write1h: number;
  writeOther: number;
  output: number;
  reasoning: number;
  /** input + output. */
  tokens: number;
  /** cacheRead / input; 0 with no input. */
  hitShare: number;
  pricedConversations: number;
  /** Tokens in conversations with a known price. */
  pricedTokens: number;
  pricedReasoning: number;
  /** pricedTokens / tokens; 0 with no tokens. */
  pricedShare: number;
  unpriced: { conversations: number; tokens: number };
  /** Over priced conversations only; null when none is priced. */
  paid: number | null;
  dividend: number | null;
  /** paid + dividend. */
  full: number | null;
  kinds: Kind[];
}

const sum = (xs: readonly number[]) => xs.reduce((n, x) => n + x, 0);

/** The sums. A conversation's uncached is max(0, input - cacheRead - writes). */
export function weigh(usages: readonly Usage[]): Economy {
  const k = {
    uncached: 0, cacheRead: 0, write5m: 0, write1h: 0, writeOther: 0, output: 0,
  };
  const priced = { uncached: 0, cacheRead: 0, write5m: 0, write1h: 0, writeOther: 0, output: 0 };
  const dol: Record<KindKey, number> = { cacheRead: 0, uncached: 0, write5m: 0, write1h: 0, writeOther: 0, output: 0 };
  let input = 0, reasoning = 0, pricedReasoning = 0;
  let pricedConversations = 0, unpricedConversations = 0, unpricedTokens = 0;
  let paid = 0, dividend = 0;

  for (const u of usages) {
    const writes = u.cacheWrite5m + u.cacheWrite1h + u.cacheWriteOther;
    const uncached = Math.max(0, u.input - u.cacheRead - writes);
    const parts: Record<KindKey, number> = {
      cacheRead: u.cacheRead, uncached, write5m: u.cacheWrite5m, write1h: u.cacheWrite1h,
      writeOther: u.cacheWriteOther, output: u.output,
    };
    input += u.input;
    reasoning += u.reasoning;
    for (const key of KIND_ORDER) k[key] += parts[key];
    if (u.cost === null) {
      unpricedConversations++;
      unpricedTokens += u.input + u.output;
      continue;
    }
    pricedConversations++;
    pricedReasoning += u.reasoning;
    for (const key of KIND_ORDER) priced[key] += parts[key];
    paid += u.cost;
    if (u.dividend !== null) dividend += u.dividend;
    // A component that is unknown inside a priced conversation is skipped, never read as 0.
    if (u.costUncached !== null) dol.uncached += u.costUncached;
    if (u.costCacheRead !== null) dol.cacheRead += u.costCacheRead;
    if (u.costOutput !== null) dol.output += u.costOutput;
    if (u.costCacheWrite !== null) {
      // One write price per conversation: split it across the tiers by their tokens.
      if (writes > 0) {
        dol.write5m += (u.costCacheWrite * u.cacheWrite5m) / writes;
        dol.write1h += (u.costCacheWrite * u.cacheWrite1h) / writes;
        dol.writeOther += (u.costCacheWrite * u.cacheWriteOther) / writes;
      } else {
        dol.writeOther += u.costCacheWrite;
      }
    }
  }

  const tokens = input + sum(usages.map((u) => u.output));
  const anyPriced = pricedConversations > 0;
  const dollarTotal = sum(KIND_ORDER.map((key) => dol[key]));
  const kinds: Kind[] = KIND_ORDER.map((key) => ({
    key,
    label: KIND_LABELS[key],
    tokens: k[key],
    pricedTokens: priced[key],
    dollars: anyPriced ? dol[key] : null,
    tokenShare: tokens > 0 ? k[key] / tokens : 0,
    dollarShare: anyPriced ? (dollarTotal > 0 ? dol[key] / dollarTotal : 0) : null,
  }));
  const pricedTokens = tokens - unpricedTokens;
  return {
    conversations: usages.length,
    input,
    uncached: k.uncached,
    cacheRead: k.cacheRead,
    write5m: k.write5m,
    write1h: k.write1h,
    writeOther: k.writeOther,
    output: k.output,
    reasoning,
    tokens,
    hitShare: input > 0 ? k.cacheRead / input : 0,
    pricedConversations,
    pricedTokens,
    pricedReasoning,
    pricedShare: tokens > 0 ? pricedTokens / tokens : 0,
    unpriced: { conversations: unpricedConversations, tokens: unpricedTokens },
    paid: anyPriced ? paid : null,
    dividend: anyPriced ? dividend : null,
    full: anyPriced ? paid + dividend : null,
    kinds,
  };
}

// ---- The headline ------------------------------------------------------------------

export interface Part {
  text: string;
  /** `figure` is a number to set in tabular figures; `kept` is the dividend, in the kept colour. */
  role: 'plain' | 'figure' | 'kept';
}

/** "6.31 billion", "36.3 million", "48,210". */
export function inWords(n: number): string {
  if (n >= 999_500_000) return `${(n / 1e9).toFixed(2)} billion`;
  if (n >= 1_000_000) {
    const m = n / 1e6;
    return `${m >= 100 ? Math.round(m) : m.toFixed(1)} million`;
  }
  return Math.round(n).toLocaleString('en-US');
}

/** 0.975 -> "97.5%", 0.98 -> "98%", 1 -> "100%". */
export function percent(share: number): string {
  const s = (share * 100).toFixed(1);
  return `${s.endsWith('.0') ? s.slice(0, -2) : s}%`;
}

const plain = (text: string): Part => ({ text, role: 'plain' });
const figure = (text: string): Part => ({ text, role: 'figure' });
const kept = (text: string): Part => ({ text, role: 'kept' });

/** The sentence over Plate I, as parts. Never a dollar for what is not priced. */
export function headline(e: Economy): Part[] {
  if (e.conversations === 0 || e.tokens <= 0) return [plain('Nothing in the pan to weigh.')];

  const parts: Part[] = [];
  const noCache = e.cacheRead === 0 && e.write5m + e.write1h + e.writeOther === 0;
  if (e.input <= 0) {
    parts.push(plain('No input tokens were recorded.'));
  } else if (noCache) {
    parts.push(plain('Of '), figure(inWords(e.input)), plain(' input tokens, none were served from cache.'));
  } else {
    parts.push(
      plain('Of '), figure(inWords(e.input)), plain(' input tokens, '), figure(percent(e.hitShare)),
      plain(' were served again from cache.'),
    );
  }

  if (e.paid === null || e.dividend === null || e.full === null) {
    parts.push(plain(' No price is known for any of it, so no dollars are weighed.'));
    return parts;
  }
  if (noCache) {
    parts.push(plain(' The pan cost '), figure(dollars(e.paid)), plain('.'));
  } else if (e.dividend < -0.005) {
    parts.push(
      plain(' At full price the pan would have cost '), figure(dollars(e.full)),
      plain('. It cost '), figure(dollars(e.paid)),
      plain('. Caching cost '), figure(dollars(-e.dividend)), plain(' more than it saved.'),
    );
  } else {
    parts.push(
      plain(' At full price the pan would have cost '), figure(dollars(e.full)),
      plain('. It cost '), figure(dollars(e.paid)),
      plain('. Caching kept '), kept(dollars(Math.max(0, e.dividend))), plain('.'),
    );
  }
  if (e.pricedShare < 0.5) {
    parts.push(plain(' Dollars cover only '), figure(`${Math.round(e.pricedShare * 100)}%`), plain(' of the tokens.'));
  }
  return parts;
}

// ---- The ledger --------------------------------------------------------------------

/**
 * Pixel lengths for non-negative values: the largest of `ceiling` is `tall`, any
 * non-zero value is at least `min`, and what the small ones were lent comes off the
 * largest (the same lending as the assay's `heights()`, which is not exported).
 */
export function lend(values: readonly number[], ceiling: number, tall: number, min = 2): number[] {
  const out = values.map((v) => (v > 0 && ceiling > 0 ? (v / ceiling) * tall : 0));
  let deficit = 0;
  for (let i = 0; i < out.length; i++) {
    if (values[i]! > 0 && out[i]! < min) { deficit += min - out[i]!; out[i] = min; }
  }
  if (deficit > 0) {
    let big = 0;
    for (let i = 1; i < out.length; i++) if (out[i]! > out[big]!) big = i;
    out[big] = Math.max(min, out[big]! - deficit);
  }
  return out;
}

export interface Segment { x: number; w: number }

export interface KindGeo {
  key: KindKey;
  label: string;
  hatch: Hatch;
  /** On the TOKENS bar (priced tokens). */
  tokens: Segment & { value: number };
  /** On the DOLLARS bar; `w` is 0 when nothing is priced. */
  dollars: Segment & { value: number | null };
  /** The band joining the two segments: x of its corners on the top and the bottom edge. */
  band: { t0: number; t1: number; b0: number; b1: number };
}

export interface Rule {
  /** False when nothing is priced: nothing to draw. */
  present: boolean;
  /** Pixels per dollar. */
  scale: number;
  /** Paid, split by kind. */
  paid: (Segment & { key: KindKey; hatch: Hatch })[];
  paidWidth: number;
  /** The remainder caching kept, hatched in `kept`. */
  kept: Segment & { hatch: Hatch };
  /** Caching cost more than it saved: this stretch of the paid part is the premium, ending at the tick. */
  over: Segment;
  negative: boolean;
  /** The dashed tick at the full price. */
  tick: number;
}

export interface Ledger {
  width: number;
  /** 6 when there are priced and unpriced tokens both, else 0. */
  gap: number;
  /** How far the priced part reaches on both bars (the dollar bar stops here). */
  pricedWidth: number;
  kinds: KindGeo[];
  /** Reasoning as a sub-range inside the output segment of the tokens bar. */
  reasoning: Segment & { hatch: Hatch; tokens: number };
  /** The unpriced tokens after the gap: on the tokens bar only, with no dollar width. */
  stub: Segment & { tokens: number; conversations: number; hatch: Hatch; label: string };
  rule: Rule;
}

const GAP = 6;
const MIN = 2;

/** Plate I's geometry for a bar of `width` px. */
export function ledger(e: Economy, width: number): Ledger {
  const W = Math.max(0, width);
  const unp = e.unpriced.tokens;
  const gap = unp > 0 && e.pricedTokens > 0 ? GAP : 0;
  const avail = Math.max(0, W - gap);
  const [pricedW = 0, stubW = 0] = lend([e.pricedTokens, unp], e.pricedTokens + unp, avail, MIN);

  const tokenW = lend(e.kinds.map((k) => k.pricedTokens), e.pricedTokens, pricedW, MIN);
  const dollarValues = e.kinds.map((k) => k.dollars ?? 0);
  const dollarW = lend(dollarValues, sum(dollarValues), pricedW, MIN);

  let tx = 0, dx = 0;
  const kinds: KindGeo[] = e.kinds.map((k, i) => {
    const geo: KindGeo = {
      key: k.key,
      label: k.label,
      hatch: KIND_HATCH[k.key],
      tokens: { x: tx, w: tokenW[i]!, value: k.pricedTokens },
      dollars: { x: dx, w: dollarW[i]!, value: k.dollars },
      band: { t0: tx, t1: tx + tokenW[i]!, b0: dx, b1: dx + dollarW[i]! },
    };
    tx += tokenW[i]!;
    dx += dollarW[i]!;
    return geo;
  });

  const out = kinds.find((g) => g.key === 'output')!;
  const outTokens = e.kinds.find((k) => k.key === 'output')!.pricedTokens;
  const rw = outTokens > 0 ? out.tokens.w * Math.min(1, e.pricedReasoning / outTokens) : 0;
  const reasoning = { x: out.tokens.x + out.tokens.w - rw, w: rw, hatch: 'stipple' as Hatch, tokens: e.pricedReasoning };

  const stub = {
    x: pricedW + gap, w: stubW, tokens: unp, conversations: e.unpriced.conversations,
    hatch: 'dashed' as Hatch, label: '–',
  };
  return { width: W, gap, pricedWidth: pricedW, kinds, reasoning, stub, rule: ruleOf(e, W) };
}

function ruleOf(e: Economy, W: number): Rule {
  const empty: Rule = {
    present: false, scale: 0, paid: [], paidWidth: 0,
    kept: { x: 0, w: 0, hatch: 'kept' }, over: { x: 0, w: 0 }, negative: false, tick: 0,
  };
  if (e.paid === null || e.dividend === null || e.full === null) return empty;
  const top = Math.max(e.paid, e.full);
  if (!(top > 0) || W <= 0) return empty;
  const scale = W / top;
  const paidW = e.paid * scale;
  const values = e.kinds.map((k) => k.dollars ?? 0);
  const total = sum(values);
  const widths = lend(total > 0 ? values.map((v) => (v * e.paid!) / total) : values, e.paid, paidW, MIN);
  let x = 0;
  const paid = e.kinds.map((k, i) => {
    const seg = { key: k.key, hatch: KIND_HATCH[k.key], x, w: widths[i]! };
    x += widths[i]!;
    return seg;
  });
  const negative = e.dividend < 0;
  return {
    present: true,
    scale,
    paid,
    paidWidth: paidW,
    kept: { x: paidW, w: negative ? 0 : e.dividend * scale, hatch: 'kept' },
    over: negative ? { x: e.full * scale, w: -e.dividend * scale } : { x: paidW, w: 0 },
    negative,
    tick: e.full * scale,
  };
}

// ---- The morph ---------------------------------------------------------------------

const keyed = (xs: unknown[]): xs is { key: string }[] =>
  xs.length > 0 && xs.every((x) => typeof x === 'object' && x !== null && 'key' in x);

function mix<T>(a: T, b: T, t: number): T {
  if (typeof a === 'number' && typeof b === 'number') return (a + (b - a) * t) as T;
  if (Array.isArray(a) && Array.isArray(b)) {
    if (keyed(a) && keyed(b)) {
      const byKey = new Map(a.map((x) => [x.key, x]));
      return b.map((y) => (byKey.has(y.key) ? mix(byKey.get(y.key), y, t) : y)) as T;
    }
    return a.map((x, i) => (i < b.length ? mix(x, b[i], t) : x)) as T;
  }
  if (a && b && typeof a === 'object' && typeof b === 'object') {
    const out: Record<string, unknown> = {};
    for (const key of Object.keys(b)) {
      const av = (a as Record<string, unknown>)[key];
      const bv = (b as Record<string, unknown>)[key];
      out[key] = av === undefined ? bv : mix(av, bv, t);
    }
    return out as T;
  }
  return t < 0.5 ? a : b;
}

/** Linear interpolation for the 460 ms morph; kinds are matched by key. `t` 0 is `a`, 1 is `b`. */
export function mixLedger(a: Ledger, b: Ledger, t: number): Ledger {
  if (t <= 0) return a;
  if (t >= 1) return b;
  return mix(a, b, t);
}

// ---- The table twin ----------------------------------------------------------------

export interface KindRow {
  key: KindKey;
  label: string;
  tokens: number;
  tokensText: string;
  share: number;
  shareText: string;
  dollars: number | null;
  /** "–" when there is no known price. */
  dollarsText: string;
}

/** The rows of "read as a table": every kind, tokens over all conversations, dollars over priced ones. */
export function tableOfKinds(e: Economy): KindRow[] {
  return e.kinds.map((k) => ({
    key: k.key,
    label: k.label,
    tokens: k.tokens,
    tokensText: compact(k.tokens),
    share: k.tokenShare,
    shareText: k.tokenShare > 0 && k.tokenShare < 0.0005 ? '<0.1%' : percent(k.tokenShare),
    dollars: k.dollars,
    dollarsText: k.dollars === null ? '–' : dollars(k.dollars),
  }));
}
