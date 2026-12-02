import { expect, test } from 'bun:test';
import { headline, inWords, ledger, lend, mixLedger, percent, tableOfKinds, weigh, type Part, type Usage } from '../lib/economy';

const usage = (over: Partial<Usage> = {}): Usage => ({
  input: 0, cacheRead: 0, cacheWrite5m: 0, cacheWrite1h: 0, cacheWriteOther: 0, output: 0, reasoning: 0,
  cost: null, costUncached: null, costCacheRead: null, costCacheWrite: null, costOutput: null, dividend: null,
  ...over,
});
const text = (parts: Part[]) => parts.map((p) => p.text).join('');

// One priced conversation and one unpriced one.
const priced = usage({
  input: 1000, cacheRead: 800, cacheWrite5m: 100, cacheWrite1h: 50, output: 200, reasoning: 50,
  cost: 10, costUncached: 1, costCacheRead: 0.8, costCacheWrite: 3, costOutput: 5.2, dividend: 6,
});
const unpriced = usage({ input: 500, cacheRead: 400, cacheWriteOther: 20, output: 100, reasoning: 30 });
const mixed = weigh([priced, unpriced]);

test('weigh sums tokens, uncached and shares', () => {
  expect(mixed.input).toBe(1500);
  expect(mixed.output).toBe(300);
  expect(mixed.tokens).toBe(1800);
  expect(mixed.cacheRead).toBe(1200);
  expect(mixed.uncached).toBe(50 + 80); // 1000-800-150, 500-400-20
  expect(mixed.writeOther).toBe(20);
  expect(mixed.reasoning).toBe(80);
  expect(mixed.hitShare).toBeCloseTo(0.8);
  expect(mixed.kinds.map((k) => k.key)).toEqual(['cacheRead', 'uncached', 'write5m', 'write1h', 'writeOther', 'output']);
  expect(mixed.kinds.reduce((n, k) => n + k.tokens, 0)).toBe(mixed.tokens);
  expect(mixed.kinds.reduce((n, k) => n + k.tokenShare, 0)).toBeCloseTo(1);
});

test('uncached is never negative', () => {
  expect(weigh([usage({ input: 10, cacheRead: 30 })]).uncached).toBe(0);
});

test('a mixed set never prices the unpriced part', () => {
  expect(mixed.pricedConversations).toBe(1);
  expect(mixed.pricedTokens).toBe(1200);
  expect(mixed.pricedShare).toBeCloseTo(1200 / 1800);
  expect(mixed.unpriced).toEqual({ conversations: 1, tokens: 600 });
  expect(mixed.paid).toBe(10);
  expect(mixed.dividend).toBe(6);
  expect(mixed.full).toBe(16);
  // Dollars are the priced conversation's alone: cache read 0.8, none from the unpriced 400 tokens.
  const read = mixed.kinds.find((k) => k.key === 'cacheRead')!;
  expect(read.dollars).toBeCloseTo(0.8);
  expect(read.pricedTokens).toBe(800);
  expect(read.tokens).toBe(1200);
  expect(mixed.kinds.find((k) => k.key === 'writeOther')!.dollars).toBe(0);
  // The write price splits by tiers: 100 and 50 of 150.
  expect(mixed.kinds.find((k) => k.key === 'write5m')!.dollars).toBeCloseTo(2);
  expect(mixed.kinds.find((k) => k.key === 'write1h')!.dollars).toBeCloseTo(1);
});

test('nothing priced: every dollar is null, never 0', () => {
  const e = weigh([unpriced, unpriced]);
  expect(e.paid).toBeNull();
  expect(e.dividend).toBeNull();
  expect(e.full).toBeNull();
  expect(e.pricedShare).toBe(0);
  expect(e.kinds.every((k) => k.dollars === null && k.dollarShare === null)).toBe(true);
  expect(tableOfKinds(e).every((r) => r.dollarsText === '–')).toBe(true);
});

test('known dividends add up across priced conversations with a missing dividend', () => {
  const e = weigh([
    usage({ input: 10, cost: 2, dividend: 4 }),
    usage({ input: 10, cost: 1 }),
    usage({ input: 10, cost: 3, dividend: 1 }),
  ]);
  expect(e.paid).toBe(6);
  expect(e.dividend).toBe(5);
  expect(e.full).toBe(11);
});

test('tableOfKinds', () => {
  const rows = tableOfKinds(mixed);
  expect(rows).toHaveLength(6);
  expect(rows[0]).toMatchObject({ key: 'cacheRead', label: 'Cache read', tokens: 1200, tokensText: '1.2k', shareText: '66.7%', dollarsText: '$0.80' });
  expect(rows[5]!.key).toBe('output');
});

test('number words and percents', () => {
  expect(inWords(6_310_000_000)).toBe('6.31 billion');
  expect(inWords(36_318_336)).toBe('36.3 million');
  expect(inWords(412_000_000)).toBe('412 million');
  expect(inWords(48_210)).toBe('48,210');
  expect(inWords(999_600_000)).toBe('1.00 billion');
  expect(percent(0.975)).toBe('97.5%');
  expect(percent(0.98)).toBe('98%');
  expect(percent(1)).toBe('100%');
});

const headlines: [string, Usage[], string][] = [
  ['the canonical sentence', [usage({
    input: 6_310_000_000, cacheRead: 6_152_250_000, output: 88_400_000, cost: 2938, dividend: 24_410.4,
  })],
  'Of 6.31 billion input tokens, 97.5% were served again from cache. At full price the pan would have cost $27,348. It cost $2,938. Caching kept $24,410.'],
  ['nothing priced', [usage({ input: 6_310_000_000, cacheRead: 6_152_250_000, output: 88_400_000 })],
  'Of 6.31 billion input tokens, 97.5% were served again from cache. No price is known for any of it, so no dollars are weighed.'],
  ['no cache at all', [usage({ input: 1_200_000, output: 5000, cost: 12.5, dividend: 0 })],
  'Of 1.2 million input tokens, none were served from cache. The pan cost $12.50.'],
  ['under half priced', [
    usage({ input: 40, cacheRead: 30, output: 1, cost: 1, dividend: 0.5 }),
    usage({ input: 59 }),
  ],
  'Of 99 input tokens, 30.3% were served again from cache. At full price the pan would have cost $1.50. It cost $1.00. Caching kept $0.50. Dollars cover only 41% of the tokens.'],
  ['a negative dividend', [usage({ input: 1000, cacheRead: 100, cacheWrite5m: 800, cost: 10, dividend: -2 })],
  'Of 1,000 input tokens, 10% were served again from cache. At full price the pan would have cost $8.00. It cost $10.00. Caching cost $2.00 more than it saved.'],
  ['an empty pan', [], 'Nothing in the pan to weigh.'],
  ['no input recorded', [usage({ output: 50 })], 'No input tokens were recorded. No price is known for any of it, so no dollars are weighed.'],
];
test.each(headlines)('headline: %s', (_name, usages, expected) => {
  expect(text(headline(weigh(usages)))).toBe(expected);
});

test('headline roles: the dividend alone is kept', () => {
  const parts = headline(weigh([headlines[0]![1][0]!]));
  expect(parts.filter((p) => p.role === 'kept').map((p) => p.text)).toEqual(['$24,410']);
  expect(parts.filter((p) => p.role === 'figure').map((p) => p.text)).toEqual(['6.31 billion', '97.5%', '$27,348', '$2,938']);
  const negative = headline(weigh(headlines[4]![1] as Usage[]));
  expect(negative.some((p) => p.role === 'kept')).toBe(false);
});

test('lend gives small values the minimum, taken from the largest', () => {
  const out = lend([1000, 1, 0, 1], 1002, 502);
  expect(out[1]).toBe(2);
  expect(out[2]).toBe(0);
  expect(out.reduce((n, x) => n + x, 0)).toBeCloseTo(502);
});

const sumW = (xs: { w: number }[]) => xs.reduce((n, x) => n + x.w, 0);

test('ledger: both bars fill the width, gap and stub included', () => {
  const L = ledger(mixed, 600);
  expect(L.gap).toBe(6);
  expect(sumW(L.kinds.map((k) => k.tokens)) + L.gap + L.stub.w).toBeCloseTo(600);
  expect(sumW(L.kinds.map((k) => k.dollars))).toBeCloseTo(L.pricedWidth);
  expect(L.pricedWidth + L.gap).toBeCloseTo(L.stub.x);
  expect(L.stub).toMatchObject({ tokens: 600, conversations: 1, hatch: 'dashed', label: '–' });
  // Contiguous, in order.
  let x = 0;
  for (const k of L.kinds) { expect(k.tokens.x).toBeCloseTo(x); x += k.tokens.w; }
  x = 0;
  for (const k of L.kinds) { expect(k.dollars.x).toBeCloseTo(x); x += k.dollars.w; }
});

test('ledger: a band joins a kind to itself', () => {
  const L = ledger(mixed, 600);
  for (const k of L.kinds) {
    expect(k.band).toEqual({ t0: k.tokens.x, t1: k.tokens.x + k.tokens.w, b0: k.dollars.x, b1: k.dollars.x + k.dollars.w });
  }
  // Cache read is the widest on tokens and much narrower in dollars.
  const read = L.kinds[0]!;
  expect(read.tokens.w / L.pricedWidth).toBeCloseTo(800 / 1200);
  expect(read.dollars.w / L.pricedWidth).toBeCloseTo(0.8 / 10);
  expect(L.kinds.map((k) => k.hatch)).toEqual(['diagonal', 'solid', 'vertical', 'cross', 'horizontal', 'mute']);
});

test('ledger: reasoning sits inside output and is not added twice', () => {
  const L = ledger(mixed, 600);
  const out = L.kinds[5]!;
  expect(L.reasoning.w).toBeCloseTo(out.tokens.w * (50 / 200));
  expect(L.reasoning.x).toBeGreaterThanOrEqual(out.tokens.x);
  expect(L.reasoning.x + L.reasoning.w).toBeCloseTo(out.tokens.x + out.tokens.w);
});

test('ledger: a tiny kind is lent two pixels', () => {
  const e = weigh([usage({ input: 1_000_000, cacheRead: 999_990, cacheWrite1h: 5, output: 3, cost: 1, costCacheRead: 0.1, costCacheWrite: 0.0001, costOutput: 0.0001, costUncached: 0.0001, dividend: 1 })]);
  const L = ledger(e, 500);
  const w1h = L.kinds.find((k) => k.key === 'write1h')!;
  expect(w1h.tokens.w).toBe(2);
  expect(L.kinds.find((k) => k.key === 'write5m')!.tokens.w).toBe(0);
  expect(sumW(L.kinds.map((k) => k.tokens))).toBeCloseTo(500);
});

test('ledger: the dividend rule adds up', () => {
  const e = weigh([priced]);
  const R = ledger(e, 640).rule;
  expect(R.present).toBe(true);
  expect(R.negative).toBe(false);
  expect(sumW(R.paid)).toBeCloseTo(R.paidWidth);
  expect(R.paidWidth).toBeCloseTo(10 * R.scale);
  expect(R.kept.x).toBeCloseTo(R.paidWidth);
  expect(R.kept.w).toBeCloseTo(6 * R.scale);
  expect(R.paidWidth + R.kept.w).toBeCloseTo(640);
  expect(R.tick).toBeCloseTo(16 * R.scale);
  expect(R.tick).toBeCloseTo(640);
});

test('ledger: a negative dividend ends the tick inside the paid part', () => {
  const e = weigh([usage({ input: 1000, cacheRead: 100, cacheWrite5m: 800, cost: 10, costUncached: 1, costCacheRead: 1, costCacheWrite: 7, costOutput: 1, dividend: -2 })]);
  const R = ledger(e, 500).rule;
  expect(R.negative).toBe(true);
  expect(R.kept.w).toBe(0);
  expect(R.paidWidth).toBeCloseTo(500);
  expect(R.tick).toBeCloseTo(400);
  expect(R.over.x + R.over.w).toBeCloseTo(R.paidWidth);
});

test('ledger: nothing priced is all stub and no rule', () => {
  const L = ledger(weigh([unpriced]), 400);
  expect(L.gap).toBe(0);
  expect(L.stub.w).toBe(400);
  expect(L.pricedWidth).toBe(0);
  expect(L.kinds.every((k) => k.dollars.w === 0 && k.tokens.w === 0)).toBe(true);
  expect(L.rule.present).toBe(false);
});

test('ledger: nothing unpriced has no gap and no stub', () => {
  const L = ledger(weigh([priced]), 400);
  expect(L.gap).toBe(0);
  expect(L.stub.w).toBe(0);
  expect(sumW(L.kinds.map((k) => k.tokens))).toBeCloseTo(400);
});

test('mixLedger interpolates and ends where it is told', () => {
  const a = ledger(mixed, 600);
  const b = ledger(weigh([priced]), 600);
  expect(mixLedger(a, b, 0)).toEqual(a);
  expect(mixLedger(a, b, 1)).toEqual(b);
  expect(mixLedger(a, a, 0.3)).toEqual(a);
  const m = mixLedger(a, b, 0.5);
  expect(m.kinds.map((k) => k.key)).toEqual(a.kinds.map((k) => k.key));
  expect(m.kinds[0]!.tokens.w).toBeCloseTo((a.kinds[0]!.tokens.w + b.kinds[0]!.tokens.w) / 2);
  expect(m.stub.w).toBeCloseTo(a.stub.w / 2);
});
