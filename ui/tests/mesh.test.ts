import { describe as group, expect, test } from 'bun:test';
import {
  describe, harnessFor, inWorkspace, looksLikeFilter, markOf, monthKey, parseMesh, parseSpan, passes, periodKey, quarterKey, spanAt, vendorFor, weekKey, yearKey,
  type Sample,
} from '../lib/mesh';

const HOUR = 3_600_000;
const at = (iso: string) => Date.parse(iso);
const NOW = at('2026-11-28T12:00:00Z');

const sample = (over: Partial<Sample> = {}): Sample => ({
  id: 'c1', name: 'siftd', workspace: '/home/ada/code/siftd', model: 'claude-opus-5-5', vendor: 'anthropic',
  harness: 'claude_code', tags: ['review'], at: at('2026-11-20T10:00:00Z'), cost: 2, tokens: 1000, turns: 3, ...over,
});
const passesAt = (token: string, c: Sample, offset = 0) => passes(parseMesh(token), c, NOW, offset, null);

group('parseMesh', () => {
  test.each([
    ['sqlite migration', { kind: 'text', value: 'sqlite migration', negate: false, odd: false }],
    ['ws:siftd', { kind: 'ws', value: 'siftd', negate: false }],
    ['workspace:Portal', { kind: 'ws', value: 'portal', negate: false }],
    ['in:Portal', { kind: 'ws', value: 'portal', negate: false }],
    ['model:Fable', { kind: 'model', value: 'fable', negate: false }],
    ['tag:review', { kind: 'tag', value: 'review', negate: false }],
    ['#review', { kind: 'tag', value: 'review', negate: false }],
    ['via:Claude_Code', { kind: 'via', value: 'claude_code', negate: false }],
    ['harness:codex', { kind: 'via', value: 'codex', negate: false }],
    ['by:OpenAI', { kind: 'by', value: 'openai', negate: false }],
    ['-ws:bench', { kind: 'ws', value: 'bench', negate: true }],
    ['-via:aider', { kind: 'via', value: 'aider', negate: true }],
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

group('on: a span of the calendar', () => {
  test.each([
    ['on:2026', 'year', '2026', '2026'],
    ['on:2026-Q4', 'quarter', '2026-Q4', 'Q4 2026'],
    ['on:2026-q1', 'quarter', '2026-Q1', 'Q1 2026'],
    ['on:2026-11', 'month', '2026-11', 'Nov 2026'],
    ['on:2026-3', 'month', '2026-03', 'Mar 2026'],
    ['on:2026-W47', 'week', '2026-W47', 'week 47, 2026'],
    ['on:2026-w7', 'week', '2026-W07', 'week 7, 2026'],
    ['on:2026-11-20', 'day', '2026-11-20', '20 Nov 2026'],
    ['2026-11-20', 'day', '2026-11-20', '20 Nov 2026'],
    ['2026-11', 'month', '2026-11', 'Nov 2026'],
    ['2026-W47', 'week', '2026-W47', 'week 47, 2026'],
  ])('%s', (token, unit, key, value) => {
    expect(parseMesh(token)).toMatchObject({ kind: 'on', unit, key, value, negate: false });
  });

  test('only the unambiguous forms go bare; an impossible date is text', () => {
    expect(parseMesh('2026')).toMatchObject({ kind: 'text', value: '2026' });
    expect(parseMesh('2026-Q4')).toMatchObject({ kind: 'text' });
    expect(parseMesh('2026-3')).toMatchObject({ kind: 'text' });
    expect(parseMesh('on:2026-13')).toMatchObject({ kind: 'text' });
    expect(parseMesh('2026-02-30')).toMatchObject({ kind: 'text' });
    expect(parseMesh('on:2026-Q5')).toMatchObject({ kind: 'text' });
    // 2026 starts on a Thursday, so it has a week 53; 2025 does not.
    expect(parseMesh('on:2026-W53')).toMatchObject({ kind: 'on', key: '2026-W53' });
    expect(parseMesh('2025-W53')).toMatchObject({ kind: 'text' });
    expect(parseMesh('on:2028-02-29')).toMatchObject({ kind: 'on', key: '2028-02-29' });
  });

  test('turned over, and on its plate', () => {
    expect(parseMesh('-on:2026-11')).toMatchObject({ kind: 'on', negate: true });
    expect(describe(parseMesh('-2026-11'))).toEqual({ kind: 'not during', value: 'Nov 2026' });
    expect(describe(parseMesh('2026-W47'))).toEqual({ kind: 'during', value: 'week 47, 2026' });
  });

  test('days are the viewer\'s: the offset moves a late conversation to the next day', () => {
    const late = sample({ at: at('2026-11-20T23:30:00Z') });
    expect(passesAt('on:2026-11-20', late, 0)).toBe(true);
    expect(passesAt('on:2026-11-20', late, 60)).toBe(false);
    expect(passesAt('on:2026-11-21', late, 60)).toBe(true);
    const early = sample({ at: at('2026-11-21T03:00:00Z') });
    expect(passesAt('2026-11-20', early, -300)).toBe(true);
    expect(passesAt('-2026-11-20', early, -300)).toBe(false);
    // The last hour of October in UTC+2 is already November.
    const halloween = sample({ at: at('2026-10-31T22:30:00Z') });
    expect(passesAt('2026-10', halloween, 0)).toBe(true);
    expect(passesAt('2026-11', halloween, 120)).toBe(true);
    expect(passesAt('on:2026-Q4', halloween, 120)).toBe(true);
  });

  test('an ISO week crosses the year: 2 Jan 2027 is in week 53 of 2026', () => {
    const c = sample({ at: at('2027-01-02T12:00:00Z') });
    expect(passesAt('on:2026-W53', c)).toBe(true);
    expect(passesAt('2027-W01', c)).toBe(false);
    expect(passesAt('on:2027', c)).toBe(true);
    expect(passesAt('on:2026', c)).toBe(false);
    // Monday 28 Dec 03:00 UTC is still Sunday evening in UTC-5: week 52.
    const monday = sample({ at: at('2026-12-28T03:00:00Z') });
    expect(passesAt('2026-W53', monday, 0)).toBe(true);
    expect(passesAt('2026-W53', monday, -300)).toBe(false);
    expect(passesAt('2026-W52', monday, -300)).toBe(true);
    // And the other way: 30 Dec 2024 is in week 1 of 2025.
    expect(weekKey(at('2024-12-30T12:00:00Z'), 0)).toBe('2025-W01');
    expect(passesAt('on:2025-W01', sample({ at: at('2024-12-30T12:00:00Z') }))).toBe(true);
  });

  test('an unknown start date is in no span', () => {
    expect(passesAt('on:1970', sample({ at: 0 }))).toBe(false);
  });
});

group('calendar keys', () => {
  const t = at('2026-11-20T23:30:00Z');
  test('under an offset', () => {
    expect(weekKey(t, 0)).toBe('2026-W47');
    expect(monthKey(t, 0)).toBe('2026-11');
    expect(quarterKey(t, 0)).toBe('2026-Q4');
    expect(yearKey(t, 0)).toBe('2026');
    expect(periodKey('day', t, 60)).toBe('2026-11-21');
    expect(yearKey(at('2026-12-31T23:30:00Z'), 60)).toBe('2027');
    expect(quarterKey(at('2026-12-31T23:30:00Z'), 60)).toBe('2027-Q1');
    expect(monthKey(at('2026-03-01T02:00:00Z'), -300)).toBe('2026-02');
  });

  test('a span written and the span of an instant agree', () => {
    for (const unit of ['day', 'week', 'month', 'quarter', 'year'] as const) {
      const span = spanAt(unit, t, -480);
      expect(parseSpan(span.key)).toEqual(span);
      expect(span.start).toBeLessThanOrEqual(t - 480 * 60_000);
      expect(span.end).toBeGreaterThan(t - 480 * 60_000);
    }
  });

  test('a week starts on Monday', () => {
    const span = parseSpan('2026-W47')!;
    expect(new Date(span.start).toISOString()).toBe('2026-11-16T00:00:00.000Z');
    expect(span.end - span.start).toBe(7 * 24 * HOUR);
  });
});

group('via and by', () => {
  test('via: the harness includes the value', () => {
    expect(passesAt('via:claude', sample())).toBe(true);
    expect(passesAt('via:code', sample())).toBe(true);
    expect(passesAt('via:codex', sample())).toBe(false);
    expect(passesAt('-via:codex', sample())).toBe(true);
  });

  test('by: the vendor\'s key, or the start of its name', () => {
    expect(passesAt('by:anthropic', sample())).toBe(true);
    expect(passesAt('by:Anth', sample())).toBe(true);
    expect(passesAt('by:openai', sample({ vendor: 'openai' }))).toBe(true);
    expect(passesAt('by:open', sample({ vendor: 'openai' }))).toBe(true);
    expect(passesAt('by:google', sample({ vendor: 'google' }))).toBe(true);
    expect(passesAt('by:deep', sample({ vendor: 'deepseek' }))).toBe(true);
    // Not a model test any more: the model's name is not the lab's.
    expect(passesAt('by:claude', sample())).toBe(false);
    expect(passesAt('model:claude', sample())).toBe(true);
    expect(passesAt('model:opus-5', sample())).toBe(true);
  });

  test('the other facets', () => {
    expect(passesAt('in:sift', sample())).toBe(true);
    expect(passesAt('ws:code/siftd', sample())).toBe(true);
    expect(passesAt('#rev', sample())).toBe(true);
    expect(passesAt('7d', sample({ at: NOW - 6 * 24 * HOUR }))).toBe(true);
    expect(passesAt('7d', sample({ at: NOW - 8 * 24 * HOUR }))).toBe(false);
    expect(passesAt('$>1', sample())).toBe(true);
    expect(passes(parseMesh('sqlite'), sample(), NOW, 0, new Set(['other']))).toBe(false);
    expect(passes(parseMesh('-sqlite'), sample(), NOW, 0, new Set(['other']))).toBe(true);
    expect(passes(parseMesh('sqlite'), sample(), NOW, 0, null)).toBe(true);
  });

  test('a mesh\'s mark is the harness or the lab it most likely means', () => {
    expect(harnessFor('pi')).toBe('pi_agent'); // starts it, though copilot_cli has "pi" inside
    expect(harnessFor('copilot')).toBe('copilot_cli');
    expect(harnessFor('claude', new Map([['claude_web', 9], ['claude_code', 2]]))).toBe('claude_web');
    expect(harnessFor('claude_code', new Map([['claude_web', 9]]))).toBe('claude_code');
    expect(harnessFor('nothing')).toBe('unknown');
    expect(vendorFor('anth')).toBe('anthropic');
    expect(vendorFor('m', new Map([['minimax', 1], ['meta', 5]]))).toBe('meta');
    expect(vendorFor('claude')).toBe('unknown');
    expect(markOf(parseMesh('via:codex'))).toBe('codex_cli');
    expect(markOf(parseMesh('by:google'))).toBe('google');
    expect(markOf(parseMesh('ws:siftd'))).toBe('');
  });
});

group('in: the workspace\'s name, or its path at a segment', () => {
  const at = (name: string, workspace: string) => sample({ name, workspace });
  test('a word is found in the name, not in the path above it', () => {
    const c = at('siftd', '/home/ada/code/siftd');
    expect(passesAt('in:sift', c)).toBe(true);
    expect(passesAt('ws:IFT', c)).toBe(true);
    // Every workspace lives under ~/code or /home: neither is a name.
    expect(passesAt('in:code', c)).toBe(false);
    expect(passesAt('in:home', c)).toBe(false);
    expect(passesAt('in:ada', c)).toBe(false);
    expect(passesAt('-in:code', c)).toBe(true);
  });

  test('a value with a slash reads the path, starting at a segment', () => {
    const c = at('siftd', '/home/ada/code/siftd');
    expect(passesAt('ws:code/siftd', c)).toBe(true);
    expect(passesAt('in:code/sift', c)).toBe(true);
    expect(passesAt('in:/home/ada', c)).toBe(true);
    expect(passesAt('in:ode/siftd', c)).toBe(false);
    expect(passesAt('in:/ada', c)).toBe(true);
    expect(passesAt('in:/code/siftd/ui', c)).toBe(false);
  });

  test('a trailing slash ends the segment too', () => {
    expect(inWorkspace('siftd/', 'siftd', '/home/ada/code/siftd')).toBe(true);
    expect(inWorkspace('siftd/', 'ui', '/home/ada/code/siftd/ui')).toBe(true);
    expect(inWorkspace('siftd/', 'siftd-old', '/home/ada/code/siftd-old')).toBe(false);
    expect(inWorkspace('siftd/', 'siftd', '/home/ada/code/siftd/')).toBe(true);
  });
});

group('cost, tokens and turns: strict bounds; an unknown cost passes no cost test', () => {
  test('over is strictly over, under strictly under', () => {
    const c = sample({ cost: 5, tokens: 1_000_000, turns: 10 });
    expect(passesAt('$>5', c)).toBe(false);
    expect(passesAt('$>4.99', c)).toBe(true);
    expect(passesAt('$<5', c)).toBe(false);
    expect(passesAt('cost:<5.01', c)).toBe(true);
    expect(passesAt('>$5', c)).toBe(false);
    expect(passesAt('tokens:>1m', c)).toBe(false);
    expect(passesAt('tokens:>999k', c)).toBe(true);
    expect(passesAt('tokens:<1m', c)).toBe(false);
    expect(passesAt('turns:>10', c)).toBe(false);
    expect(passesAt('turns:>9', c)).toBe(true);
    expect(passesAt('turns:<10', c)).toBe(false);
    expect(passesAt('turns:<11', c)).toBe(true);
  });

  test('an unknown cost is neither over nor under; turned over, a cost mesh keeps it', () => {
    const unknown = sample({ cost: null });
    expect(passesAt('$<1', unknown)).toBe(false);
    expect(passesAt('$>0', unknown)).toBe(false);
    expect(passesAt('-$<1', unknown)).toBe(true);
    expect(passesAt('-$>5', unknown)).toBe(true);
    // A free one is known: it is under a dollar.
    expect(passesAt('$<1', sample({ cost: 0 }))).toBe(true);
  });
});

group('a filter that did not parse still searches its words, flagged odd', () => {
  test.each([
    'on:yesterday', 'on:2026-13', 'on:', '-on:friday', 'on:2026-Q5',
    'via:', 'in:', 'ws:', 'by:', 'model:', 'tag:', 'in:   ',
    'tokens:5m', 'tokens:>1x', 'turns:10', 'turns:>', 'cost:5', 'cost:>abc', 'since:yesterday', 'last:week',
    '$', '$>', '$<', '$>abc', '$<<5', '>5', '<10', '>=5', '>$abc', '-$>x',
    'date:2026-11-20', 'service:codex', 'lab:openai', 'label:review', 'labels:x', 'tags:review', 'project:siftd', 'repo:siftd', 'vendor:openai', 'Date:today', 'date: 2026',
    '2026-02-30', '2025-W53', '2026-00',
    // A filter typed inside a word search, outside any quote.
    'sqlite in:siftd', 'migration -via:codex', 'error on:2026-11-20', 'slow $>5',
  ])('%s', (token) => {
    const spec = parseMesh(token);
    expect(spec).toMatchObject({ kind: 'text', odd: true });
  });

  test.each([
    'sqlite migration', 'http://localhost:8792', 'https://example.com/a:b', 'foo::bar', 'std::vector', 'key: value', 'a:b', 'note:', 'TODO: fix',
    '$5', '$HOME', '$PATH:/usr/bin', '<div>', '->', '-', '#', '# heading', '2026', '2026-Q4', '2026-3', '"in:siftd"', '"date:2026" migration', 'C:\\Users',
    'mode:dark', 'type: module', 'localhost:3000', '12:30',
  ])('%s is content', (token) => {
    expect(parseMesh(token)).toMatchObject({ kind: 'text', odd: false });
  });

  test('what parses is never odd, and an odd mesh keeps its words and its turn', () => {
    for (const token of ['on:2026', 'in:siftd', '$>5', '7d', '#review', '2026-11-20']) expect(parseMesh(token).kind).not.toBe('text');
    expect(parseMesh('-date:2026')).toEqual({ kind: 'text', value: 'date:2026', negate: true, odd: true });
    expect(looksLikeFilter('a word or two')).toBe(false);
  });
});

test('nameplates', () => {
  expect(describe(parseMesh('ws:siftd'))).toEqual({ kind: 'in', value: 'siftd' });
  expect(describe(parseMesh('-in:siftd'))).toEqual({ kind: 'not in', value: 'siftd' });
  expect(describe(parseMesh('#review'))).toEqual({ kind: 'label', value: 'review' });
  expect(describe(parseMesh('via:claude_code'))).toEqual({ kind: 'via', value: 'claude_code' });
  expect(describe(parseMesh('-by:openai'))).toEqual({ kind: 'not by', value: 'openai' });
  expect(describe(parseMesh('model:fable'))).toEqual({ kind: 'model', value: 'fable' });
  expect(describe(parseMesh('sqlite'))).toEqual({ kind: 'mentions', value: 'sqlite' });
  expect(describe(parseMesh('on:2026-Q4'))).toEqual({ kind: 'during', value: 'Q4 2026' });
});
