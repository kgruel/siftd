import { describe as group, expect, test } from 'bun:test';
import { readFileSync } from 'node:fs';
import {
  describe, harnessFor, inWorkspace, looksLikeFilter, markOf, monthKey, parseMesh, parseSpan, passes, periodKey, quarterKey, spanAt, splitDraft, vendorFor, weekKey, yearKey,
  type Sample,
} from '../lib/mesh';

const HOUR = 3_600_000;
const at = (iso: string) => Date.parse(iso);
const NOW = at('2026-11-28T12:00:00Z');

const sample = (over: Partial<Sample> = {}): Sample => ({
  id: 'c1', name: 'siftd', workspace: '/home/ada/code/siftd', model: 'claude-opus-5-5', vendor: 'anthropic',
  harness: 'claude_code', tags: ['review'], at: at('2026-11-20T10:00:00Z'), cost: 2, tokens: 1000, turns: 3, ...over,
});
const passesAt = (token: string, c: Sample, zone = 'UTC') => passes(parseMesh(token), c, NOW, zone, null);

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
    expect(parseMesh('on:2026-W53')).toMatchObject({ kind: 'on', key: '2026-W53' });
    expect(parseMesh('2025-W53')).toMatchObject({ kind: 'text' });
    expect(parseMesh('on:2028-02-29')).toMatchObject({ kind: 'on', key: '2028-02-29' });
  });

  test('turned over, and on its plate', () => {
    expect(parseMesh('-on:2026-11')).toMatchObject({ kind: 'on', negate: true });
    expect(describe(parseMesh('-2026-11'))).toEqual({ kind: 'not during', value: 'Nov 2026' });
    expect(describe(parseMesh('2026-W47'))).toEqual({ kind: 'during', value: 'week 47, 2026' });
  });

  test('days are the viewer\'s: the zone moves a late conversation to the next day', () => {
    const late = sample({ at: at('2026-11-20T23:30:00Z') });
    expect(passesAt('on:2026-11-20', late, 'UTC')).toBe(true);
    expect(passesAt('on:2026-11-20', late, 'Africa/Lagos')).toBe(false);
    expect(passesAt('on:2026-11-21', late, 'Africa/Lagos')).toBe(true);
    const early = sample({ at: at('2026-11-21T03:00:00Z') });
    expect(passesAt('2026-11-20', early, 'America/Panama')).toBe(true);
    expect(passesAt('-2026-11-20', early, 'America/Panama')).toBe(false);
    const halloween = sample({ at: at('2026-10-31T22:30:00Z') });
    expect(passesAt('2026-10', halloween, 'UTC')).toBe(true);
    expect(passesAt('2026-11', halloween, 'Africa/Maputo')).toBe(true);
    expect(passesAt('on:2026-Q4', halloween, 'Africa/Maputo')).toBe(true);
  });

  test('an ISO week crosses the year: 2 Jan 2027 is in week 53 of 2026', () => {
    const c = sample({ at: at('2027-01-02T12:00:00Z') });
    expect(passesAt('on:2026-W53', c)).toBe(true);
    expect(passesAt('2027-W01', c)).toBe(false);
    expect(passesAt('on:2027', c)).toBe(true);
    expect(passesAt('on:2026', c)).toBe(false);
    const monday = sample({ at: at('2026-12-28T03:00:00Z') });
    expect(passesAt('2026-W53', monday, 'UTC')).toBe(true);
    expect(passesAt('2026-W53', monday, 'America/Panama')).toBe(false);
    expect(passesAt('2026-W52', monday, 'America/Panama')).toBe(true);
    expect(weekKey(at('2024-12-30T12:00:00Z'), 'UTC')).toBe('2025-W01');
    expect(passesAt('on:2025-W01', sample({ at: at('2024-12-30T12:00:00Z') }))).toBe(true);
  });

  test('an unknown start date is in no span', () => {
    expect(passesAt('on:1970', sample({ at: 0 }))).toBe(false);
  });
});

group('calendar keys', () => {
  const t = at('2026-11-20T23:30:00Z');
  test('in a zone', () => {
    expect(weekKey(t, 'UTC')).toBe('2026-W47');
    expect(monthKey(t, 'UTC')).toBe('2026-11');
    expect(quarterKey(t, 'UTC')).toBe('2026-Q4');
    expect(yearKey(t, 'UTC')).toBe('2026');
    expect(periodKey('day', t, 'Africa/Lagos')).toBe('2026-11-21');
    expect(yearKey(at('2026-12-31T23:30:00Z'), 'Africa/Lagos')).toBe('2027');
    expect(quarterKey(at('2026-12-31T23:30:00Z'), 'Africa/Lagos')).toBe('2027-Q1');
    expect(monthKey(at('2026-03-01T02:00:00Z'), 'America/Panama')).toBe('2026-02');
  });

  test('a span written and the span of an instant agree', () => {
    for (const unit of ['day', 'week', 'month', 'quarter', 'year'] as const) {
      const span = spanAt(unit, t, 'Pacific/Pitcairn');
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
    expect(passesAt('by:thro', sample())).toBe(false);
    expect(passesAt('by:openai', sample({ vendor: 'openai' }))).toBe(true);
    expect(passesAt('by:open', sample({ vendor: 'openai' }))).toBe(true);
    expect(passesAt('by:google', sample({ vendor: 'google' }))).toBe(true);
    expect(passesAt('by:deep', sample({ vendor: 'deepseek' }))).toBe(true);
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
    expect(passes(parseMesh('sqlite'), sample(), NOW, 'UTC', new Set(['other']))).toBe(false);
    expect(passes(parseMesh('-sqlite'), sample(), NOW, 'UTC', new Set(['other']))).toBe(true);
    expect(passes(parseMesh('sqlite'), sample(), NOW, 'UTC', null)).toBe(true);
  });

  test('a mesh\'s mark is the harness or the lab it most likely means', () => {
    expect(harnessFor('pi')).toBe('pi_agent');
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
    expect(inWorkspace('siftd/', { name: 'siftd', workspace: '/home/ada/code/siftd' })).toBe(true);
    expect(inWorkspace('siftd/', { name: 'ui', workspace: '/home/ada/code/siftd/ui' })).toBe(true);
    expect(inWorkspace('siftd/', { name: 'siftd-old', workspace: '/home/ada/code/siftd-old' })).toBe(false);
    expect(inWorkspace('siftd/', { name: 'siftd', workspace: '/home/ada/code/siftd/' })).toBe(true);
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
    'sqlite in:siftd', 'migration -via:codex', 'error on:2026-11-20', 'slow $>5',
  ])('%s', (token) => {
    const spec = parseMesh(token);
    expect(spec).toMatchObject({ kind: 'text', odd: true });
  });

  test.each([
    'sqlite migration', 'http://localhost:8792', 'https://example.com/a:b', 'foo::bar', 'std::vector', 'key: value', 'a:b', 'note:', 'TODO: fix',
    '$5', '$HOME', '$PATH:/usr/bin', '<div>', '->', '-', '#', '# heading', '2026', '2026-Q4', '2026-3', '"in:siftd"', '"date:2026" migration', 'C:\\Users',
    'mode:dark', 'type: module', 'localhost:3000', '12:30',
  ])('%s is content, and typed it is one mesh', (token) => {
    expect(parseMesh(token)).toMatchObject({ kind: 'text', odd: false });
    expect(splitDraft(token)).toEqual([token.toLowerCase()]);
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
  expect(describe(parseMesh('#review'))).toEqual({ kind: 'tag', value: 'review' });
  expect(describe(parseMesh('via:claude_code'))).toEqual({ kind: 'via', value: 'claude_code' });
  expect(describe(parseMesh('-by:openai'))).toEqual({ kind: 'not by', value: 'openai' });
  expect(describe(parseMesh('model:fable'))).toEqual({ kind: 'model', value: 'fable' });
  expect(describe(parseMesh('sqlite'))).toEqual({ kind: 'mentions', value: 'sqlite' });
  expect(describe(parseMesh('on:2026-Q4'))).toEqual({ kind: 'during', value: 'Q4 2026' });
});


const kid = (over: Partial<Sample> = {}) => sample({ parent: 'p1', kin: 'subagent', agent: 'Explore', ...over });

group('is: and has:', () => {
  test.each([
    ['is:subagent', { kind: 'is', value: 'subagent', negate: false }],
    ['is:agent', { kind: 'is', value: 'subagent', negate: false }],
    ['is:root', { kind: 'is', value: 'root', negate: false }],
    ['-is:subagent', { kind: 'is', value: 'subagent', negate: true }],
    ['has:error', { kind: 'has', value: 'error', negate: false }],
    ['has:errors', { kind: 'has', value: 'error', negate: false }],
    ['has:agents', { kind: 'has', value: 'agents', negate: false }],
    ['-has:error', { kind: 'has', value: 'error', negate: true }],
  ])('%s parses', (token, spec) => expect(parseMesh(token)).toEqual(spec as never));

  test('a sub-agent and a root, and the opposite of each', () => {
    expect(passesAt('is:subagent', kid())).toBe(true);
    expect(passesAt('is:subagent', sample())).toBe(false);
    expect(passesAt('-is:subagent', sample())).toBe(true);
    expect(passesAt('is:root', sample())).toBe(true);
    expect(passesAt('is:root', kid())).toBe(false);
    expect(passesAt('is:subagent', sample({ parent: 'p', kin: 'fork' }))).toBe(false);
    expect(passesAt('is:root', sample({ parent: 'p', kin: 'fork' }))).toBe(false);
  });

  test('errors are a count; agents are the ids the corpus names', () => {
    expect(passesAt('has:error', sample({ errors: 2 }))).toBe(true);
    expect(passesAt('has:error', sample({ errors: 0 }))).toBe(false);
    expect(passesAt('has:error', sample())).toBe(false);
    expect(passesAt('-has:error', sample())).toBe(true);
    expect(passes(parseMesh('has:agents'), sample({ id: 'p1' }), NOW, 'UTC', new Set(['p1']))).toBe(true);
    expect(passes(parseMesh('has:agents'), sample({ id: 'c9' }), NOW, 'UTC', new Set(['p1']))).toBe(false);
    expect(passes(parseMesh('-has:agents'), sample({ id: 'c9' }), NOW, 'UTC', new Set(['p1']))).toBe(true);
  });

  test('a value that is none of ours reads as words and says so', () => {
    expect(parseMesh('is:banana')).toMatchObject({ kind: 'text', odd: true });
    expect(parseMesh('has:')).toMatchObject({ kind: 'text', odd: true });
    expect(parseMesh('has:luck')).toMatchObject({ kind: 'text', odd: true });
  });
});

group('tool:, failed:, shell:, branch:, agent:', () => {
  test.each([
    ['tool:Edit', { kind: 'tool', value: 'edit', negate: false }],
    ['failed:edit', { kind: 'failed', value: 'edit', negate: false }],
    ['shell:vcs', { kind: 'shell', value: 'vcs', negate: false }],
    ['shell:git', { kind: 'shell', value: 'vcs', negate: false }],
    ['shell:*', { kind: 'shell', value: '*', negate: false }],
    ['branch:Main', { kind: 'branch', value: 'main', negate: false }],
    ['agent:Explore', { kind: 'agent', value: 'explore', negate: false }],
    ['-tool:edit', { kind: 'tool', value: 'edit', negate: true }],
  ])('%s parses', (token, spec) => expect(parseMesh(token)).toEqual(spec as never));

  test('a tool whose name holds the text, in any case', () => {
    const c = sample({ tools: { 'file.edit': 3, 'shell.execute': 1 } });
    expect(passesAt('tool:edit', c)).toBe(true);
    expect(passesAt('tool:EDIT', c)).toBe(true);
    expect(passesAt('tool:file.', c)).toBe(true);
    expect(passesAt('tool:grep', c)).toBe(false);
    expect(passesAt('-tool:grep', c)).toBe(true);
    expect(passesAt('tool:edit', sample({ tools: { edit_file: 1 } }))).toBe(true);
    expect(passesAt('tool:edit', sample())).toBe(false);
  });

  test('a failed call of such a tool', () => {
    const c = sample({ errors: 1, tools: { 'file.edit': 3, 'shell.execute': 1 }, toolErrors: { 'shell.execute': 1 } });
    expect(passesAt('failed:shell', c)).toBe(true);
    expect(passesAt('failed:edit', c)).toBe(false);
    expect(passesAt('failed:*', c)).toBe(true);
    expect(passesAt('failed:*', sample())).toBe(false);
  });

  test('a shell tag by its kind; git is vcs; * is any shell tag', () => {
    const c = sample({ toolTags: { 'shell:vcs': 4, 'shell:test': 1, 'review': 1 } });
    expect(passesAt('shell:vcs', c)).toBe(true);
    expect(passesAt('shell:git', c)).toBe(true);
    expect(passesAt('shell:test', c)).toBe(true);
    expect(passesAt('shell:db', c)).toBe(false);
    expect(passesAt('shell:*', c)).toBe(true);
    expect(passesAt('shell:*', sample({ toolTags: { review: 1 } }))).toBe(false);
    expect(passesAt('shell:*', sample())).toBe(false);
  });

  test('a branch holding the text; an agent type, of a sub-agent only', () => {
    expect(passesAt('branch:main', sample({ branch: 'main' }))).toBe(true);
    expect(passesAt('branch:feat', sample({ branch: 'feat/sieve' }))).toBe(true);
    expect(passesAt('branch:feat', sample({ branch: 'main' }))).toBe(false);
    expect(passesAt('branch:main', sample())).toBe(false);
    expect(passesAt('agent:explore', kid())).toBe(true);
    expect(passesAt('agent:EXPL', kid())).toBe(true);
    expect(passesAt('agent:general', kid())).toBe(false);
    expect(passesAt('agent:explore', sample({ agent: 'Explore' }))).toBe(false);
  });

  test('without a value they are still being typed: words, odd', () => {
    for (const t of ['tool:', 'failed:', 'shell:', 'branch:', 'agent:']) expect(parseMesh(t)).toMatchObject({ kind: 'text', odd: true });
  });
});

group('on: spans of days and of minutes', () => {
  test('whole days, both ends inclusive, in the viewer\'s day', () => {
    const spec = parseMesh('on:2026-11-10..2026-11-17');
    expect(spec).toMatchObject({ kind: 'on', unit: 'day', key: '2026-11-10..2026-11-17', value: '10 Nov – 17 Nov 2026' });
    expect(passesAt('on:2026-11-10..2026-11-17', sample({ at: at('2026-11-10T00:00:00Z') }))).toBe(true);
    expect(passesAt('on:2026-11-10..2026-11-17', sample({ at: at('2026-11-17T23:59:00Z') }))).toBe(true);
    expect(passesAt('on:2026-11-10..2026-11-17', sample({ at: at('2026-11-18T00:00:00Z') }))).toBe(false);
    expect(passesAt('on:2026-11-10..2026-11-17', sample({ at: at('2026-11-09T23:59:00Z') }))).toBe(false);
    expect(passesAt('on:2026-11-10..2026-11-17', sample({ at: at('2026-11-17T23:30:00Z') }), 'Pacific/Guadalcanal')).toBe(false);
    expect(passesAt('-on:2026-11-10..2026-11-17', sample({ at: at('2026-11-20T10:00:00Z') }))).toBe(true);
  });

  test('a reversed span is put in order; one day is one day', () => {
    expect(parseMesh('on:2026-11-17..2026-11-10')).toMatchObject({ key: '2026-11-10..2026-11-17' });
    expect(parseMesh('on:2026-11-17..2026-11-17')).toMatchObject({ value: '17 Nov 2026' });
    expect(parseMesh('on:2026-12-30..2027-01-02')).toMatchObject({ value: '30 Dec 2026 – 2 Jan 2027' });
  });

  test('minutes, in full and in the short form', () => {
    const full = parseMesh('on:2026-11-27T13:45..2026-11-27T18:15');
    const short = parseMesh('on:2026-11-27T13:45..18:15');
    expect(short).toEqual(full);
    expect(full).toMatchObject({ kind: 'on', key: '2026-11-27T13:45..2026-11-27T18:15', value: '27 Nov 13:45 – 18:15' });
    const here = (hhmm: string) => passesAt('on:2026-11-27T13:45..18:15', sample({ at: at(`2026-11-27T${hhmm}:00Z`) }));
    expect(here('13:45')).toBe(true);
    expect(here('18:15')).toBe(true);
    expect(here('18:16')).toBe(false);
    expect(here('13:44')).toBe(false);
    expect(passesAt('on:2026-11-27T22:00..2026-11-28T03:00', sample({ at: at('2026-11-28T02:30:00Z') }))).toBe(true);
    expect(passesAt('on:2026-11-27T13:45..18:15', sample({ at: at('2026-11-27T13:00:00Z') }), 'Africa/Lagos')).toBe(true);
  });

  test.each(['on:2026-11-10..banana', 'on:2026-02-30..2026-03-02', 'on:2026-11-27T25:00..2026-11-27T26:00', 'on:2026-11-10..', 'on:..2026-11-10', 'on:2026-11-27..18:15'])(
    '%s does not parse: words, odd', (token) => expect(parseMesh(token)).toMatchObject({ kind: 'text', odd: true }),
  );
});

group('at: and dow:', () => {
  test('an hour, local; a range, both ends inclusive; it may wrap midnight', () => {
    expect(parseMesh('at:22')).toMatchObject({ kind: 'at', from: 22, to: 22, value: '22:00' });
    expect(parseMesh('at:22h')).toMatchObject({ kind: 'at', from: 22, to: 22 });
    expect(parseMesh('at:21-02')).toMatchObject({ kind: 'at', from: 21, to: 2, value: '21:00 – 02:59' });
    const hour = (h: number, m = 0) => at(`2026-11-20T${String(h).padStart(2, '0')}:${String(m).padStart(2, '0')}:00Z`);
    expect(passesAt('at:22', sample({ at: hour(22, 59) }))).toBe(true);
    expect(passesAt('at:22', sample({ at: hour(23) }))).toBe(false);
    for (const h of [21, 23, 0, 1, 2]) expect(passesAt('at:21-02', sample({ at: hour(h) }))).toBe(true);
    for (const h of [3, 12, 20]) expect(passesAt('at:21-02', sample({ at: hour(h) }))).toBe(false);
    expect(passesAt('at:9-17', sample({ at: hour(17, 30) }))).toBe(true);
    expect(passesAt('-at:9-17', sample({ at: hour(18) }))).toBe(true);
    expect(passesAt('at:9', sample({ at: hour(22) }), 'Pacific/Guadalcanal')).toBe(true);
    expect(passesAt('at:22', sample({ at: hour(22) }), 'Pacific/Guadalcanal')).toBe(false);
  });

  test('an hour past 23 does not parse', () => {
    expect(parseMesh('at:24')).toMatchObject({ kind: 'text', odd: true });
    expect(parseMesh('at:')).toMatchObject({ kind: 'text', odd: true });
  });

  test('a weekday, local; weekday and weekend', () => {
    const fri = sample({ at: at('2026-11-20T23:30:00Z') });
    expect(parseMesh('dow:mon')).toMatchObject({ kind: 'dow', days: [0], value: 'Monday' });
    expect(parseMesh('dow:weekend')).toMatchObject({ kind: 'dow', days: [5, 6], value: 'weekends' });
    expect(passesAt('dow:fri', fri)).toBe(true);
    expect(passesAt('dow:friday', fri)).toBe(true);
    expect(passesAt('dow:mon', fri)).toBe(false);
    expect(passesAt('dow:weekday', fri)).toBe(true);
    expect(passesAt('dow:weekend', fri)).toBe(false);
    expect(passesAt('-dow:weekend', fri)).toBe(true);
    expect(passesAt('dow:sat', fri, 'Africa/Lagos')).toBe(true);
    expect(passesAt('dow:weekend', fri, 'Africa/Lagos')).toBe(true);
    expect(parseMesh('dow:someday')).toMatchObject({ kind: 'text', odd: true });
  });
});

group('~ meaning', () => {
  test('parses its text; negates; a bare ~ is words that look like a filter', () => {
    expect(parseMesh('~migration plan')).toEqual({ kind: 'near', value: 'migration plan', negate: false });
    expect(parseMesh('~ migration plan')).toMatchObject({ kind: 'near', value: 'migration plan' });
    expect(parseMesh('-~migration')).toEqual({ kind: 'near', value: 'migration', negate: true });
    expect(parseMesh('~')).toMatchObject({ kind: 'text', odd: true });
    expect(parseMesh('so ~it goes')).toMatchObject({ kind: 'text', odd: false });
  });

  test('what the server returned passes; a draft, or a failed search, passes everything even turned over', () => {
    const found = new Set(['c1']);
    expect(passes(parseMesh('~x'), sample({ id: 'c1' }), NOW, 'UTC', found)).toBe(true);
    expect(passes(parseMesh('~x'), sample({ id: 'c2' }), NOW, 'UTC', found)).toBe(false);
    expect(passes(parseMesh('-~x'), sample({ id: 'c2' }), NOW, 'UTC', found)).toBe(true);
    expect(passes(parseMesh('~x'), sample({ id: 'c2' }), NOW, 'UTC', null)).toBe(true);
    expect(passes(parseMesh('-~x'), sample({ id: 'c2' }), NOW, 'UTC', null)).toBe(true);
  });
});

group('describe', () => {
  test('the new meshes read in words', () => {
    expect(describe(parseMesh('is:subagent'))).toEqual({ kind: 'is', value: 'subagent' });
    expect(describe(parseMesh('-has:error'))).toEqual({ kind: 'not has', value: 'error' });
    expect(describe(parseMesh('tool:edit'))).toEqual({ kind: 'used tool', value: 'edit' });
    expect(describe(parseMesh('~plan'))).toEqual({ kind: 'near', value: 'plan' });
    expect(describe(parseMesh('dow:mon'))).toEqual({ kind: 'on', value: 'Monday' });
  });
});

const read = (name: string) => readFileSync(new URL(`../${name}`, import.meta.url), 'utf8');
/** The rows of the README's table under this head, each cell its code spans. */
const tableOf = (head: string) => {
  const lines = read('README.md').split('\n'), from = lines.findIndex((l) => l.startsWith(head));
  return lines.slice(from + 2, lines.findIndex((l, i) => i > from && l === '')).map((l) => l.split(' | ').map((cell) => [...cell.matchAll(/`([^`]+)`/g)].map((m) => m[1]!)));
};
const readsAs = (tokens: readonly string[]) => tokens.map(parseMesh);

group('what is typed together', () => {
  test('the README\'s table: a draft stands what each of its parts stands typed by itself', () => {
    const rows = tableOf('| You write | It adds |');
    expect(rows.length).toBeGreaterThan(20);
    for (const [[draft], parts] of rows as [[string], string[]][]) {
      const alone = parts.map((part) => splitDraft(part));
      expect([draft, alone.map((tokens) => tokens.length)]).toEqual([draft, parts.map(() => 1)]);
      expect([draft, readsAs(splitDraft(draft))]).toEqual([draft, readsAs(alone.flat())]);
    }
  });

  test('every filter shown in the README and on the help card is one, typed and as the address keeps it', () => {
    const shown = tableOf('| You write | It keeps').slice(1).flatMap(([written]) => written!).filter((t) => !t.includes('…'));
    const card = [...read('app.contract').matchAll(/Wrote\(wide=wide, write="((?:[^"\\]|\\.)*)"/g)].map((m) => m[1]!.replace(/\\"/g, '"'));
    expect([shown.length, card.length].every((n) => n > 20)).toBe(true);
    for (const example of [...shown, ...card.slice(1).flatMap((t) => t.split('  '))]) {
      const words = example === 'in:siftd sqlite 7d' ? 1 : 0;
      expect([example, readsAs([example].flatMap(splitDraft)).filter((spec) => spec.kind === 'text').length]).toEqual([example, words]);
    }
  });

  // Pieces a person types or pastes, joined at random: the generator's seed is fixed, so a failure is the same each time.
  const PIECES = [
    'sqlite', 'lease', 'README', '12:30', 'fix(ui):', 'C:\\Users', 'https://a.b/c:d', '#123', '~/code', '~5', '-', '--', '&&', '-rf', 'tool::run', 'file:///tmp/a', 'on:banana', '2026', 'the:', '"', '"in:siftd x"', '-"a b"', 'a"b',
    'in:siftd', 'IN:Portal', '-in:bench', 'in:"my project"', '-tag:"to do"', '#review', 'via:codex', 'file:lib/corpus.ts', 'file:"my file.ts"', 'wrote:*.sql', 'shell:git', '$>5', '<$1', 'tokens:>1m', '7d', '-7d', '2026-11-20',
    'on:2026-11-10..2026-11-17', 'on:2026-11-10 .. 2026-11-17', 'at:21 - 02', 'is:root', 'has:errors', 'in:', '-in:', 'file:', 'on:', '#', '~', '~meaning', '$>', 'in: siftd',
  ];
  const drafts = (n: number) => {
    let seed = 7;
    const pick = (k: number) => (seed = (seed * 48271) % 2147483647) % k;
    return Array.from({ length: n }, () => Array.from({ length: 1 + pick(6) }, () => PIECES[pick(PIECES.length)]!).join(' '));
  };
  /** A token as a person would write it: a filter's value in quotes when it has a space. */
  const typed = (token: string) => token.replace(/^(-?(?:ws|via|by|model|tag|tool|failed|shell|branch|agent|file|wrote):)(.* .*)$/, '$1"$2"');

  test('what a draft says, written out again, says the same', () => {
    let several = 0;
    for (const draft of drafts(20_000)) {
      const tokens = splitDraft(draft);
      expect([draft, splitDraft(tokens.map(typed).join(' '))]).toEqual([draft, tokens]);
      if (tokens.length > 2) several++;
    }
    expect(several).toBeGreaterThan(5000);
  });

  test('nothing typed is lost: every word of a draft is in one of its meshes, in order', () => {
// A key may be written another way (`#`, `in:`), and so may two values.
    const other: Record<string, string> = { git: 'vcs', errors: 'error' };
    const letters = (text: string) => (text.toLowerCase().replace(/(?<![a-z])(?:in|ws|tag):/g, ' ').match(/[\p{L}\p{N}]+/gu) ?? []).map((w) => other[w] ?? w);
    for (const draft of drafts(5000)) expect([draft, letters(splitDraft(draft).join(' '))]).toEqual([draft, letters(draft)]);
  });
});
