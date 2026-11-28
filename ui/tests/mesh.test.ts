import { describe as group, expect, test } from 'bun:test';
import { describe, parseMesh } from '../lib/mesh';

const HOUR = 3_600_000;

group('parseMesh', () => {
  test.each([
    ['sqlite migration', { kind: 'text', value: 'sqlite migration', negate: false }],
    ['ws:siftd', { kind: 'ws', value: 'siftd', negate: false }],
    ['workspace:Portal', { kind: 'ws', value: 'portal', negate: false }],
    ['model:Fable', { kind: 'model', value: 'fable', negate: false }],
    ['tag:review', { kind: 'tag', value: 'review', negate: false }],
    ['#review', { kind: 'tag', value: 'review', negate: false }],
    ['-ws:bench', { kind: 'ws', value: 'bench', negate: true }],
  ])('%s', (token, expected) => {
    expect(parseMesh(token)).toEqual(expected as never);
  });

  test('a span of time is an amount in milliseconds, worded for the plate', () => {
    expect(parseMesh('7d')).toMatchObject({ kind: 'when', amount: 7 * 24 * HOUR, value: '7 days' });
    expect(parseMesh('1h')).toMatchObject({ kind: 'when', amount: HOUR, value: '1 hour' });
    expect(parseMesh('since:2w')).toMatchObject({ kind: 'when', amount: 14 * 24 * HOUR });
  });

  test('cost, tokens and turns take a bound', () => {
    expect(parseMesh('$>5')).toMatchObject({ kind: 'cost', op: '>', amount: 5, value: 'over $5' });
    expect(parseMesh('<$0.5')).toMatchObject({ kind: 'cost', op: '<', amount: 0.5 });
    expect(parseMesh('tokens:>1.5m')).toMatchObject({ kind: 'tokens', op: '>', amount: 1_500_000 });
    expect(parseMesh('turns:<3')).toMatchObject({ kind: 'turns', op: '<', amount: 3 });
  });

  test('what is not a facet is text, punctuation and all', () => {
    expect(parseMesh('a:b')).toMatchObject({ kind: 'text', value: 'a:b' });
    expect(parseMesh('-')).toMatchObject({ kind: 'text', value: '-', negate: false });
    expect(parseMesh('$5')).toMatchObject({ kind: 'text', value: '$5' });
  });
});

test('a turned-over mesh says so on its plate', () => {
  expect(describe(parseMesh('ws:siftd'))).toEqual({ kind: 'workspace', value: 'siftd' });
  expect(describe(parseMesh('-ws:siftd'))).toEqual({ kind: 'not workspace', value: 'siftd' });
  expect(describe(parseMesh('sqlite'))).toEqual({ kind: 'mentions', value: 'sqlite' });
});
