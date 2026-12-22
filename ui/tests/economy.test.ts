import { expect, test } from 'bun:test';
import { ledger, lend, weigh, type Usage } from '../lib/economy';

const usage = (over: Partial<Usage> = {}): Usage => ({
  input: 0, cacheRead: 0, cacheWrite5m: 0, cacheWrite1h: 0, cacheWriteOther: 0, output: 0, reasoning: 0,
  cost: null, costUncached: null, costCacheRead: null, costCacheWrite: null, costOutput: null, dividend: null,
  ...over,
});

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
  expect(mixed.uncached).toBe(50 + 80);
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
  const read = mixed.kinds.find((k) => k.key === 'cacheRead')!;
  expect(read.dollars).toBeCloseTo(0.8);
  expect(read.pricedTokens).toBe(800);
  expect(read.tokens).toBe(1200);
  expect(mixed.kinds.find((k) => k.key === 'writeOther')!.dollars).toBe(0);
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
