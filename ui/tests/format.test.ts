import { expect, test } from 'bun:test';
import { compact, dayKey, dollars, longWhen, shortWhen } from '../lib/format';
import { toTranscript } from '../lib/transcript';

const at = (iso: string) => Date.parse(iso);
const NOW = at('2026-11-28T08:00:00Z');

test('compact', () => {
  expect(compact(999)).toBe('999');
  expect(compact(1234)).toBe('1.2k');
  expect(compact(36_318_336)).toBe('36.3M');
  expect(compact(102_000_000)).toBe('102M');
  expect(compact(6_400_000_000)).toBe('6.4B');
});

test('dollars', () => {
  expect(dollars(0.4)).toBe('$0.40');
  expect(dollars(20.0614)).toBe('$20.06');
  expect(dollars(2937.57)).toBe('$2,938');
});

test('a time reads by how far back it is, in the viewer’s zone', () => {
  expect(shortWhen(at('2026-11-28T06:17:00Z'), NOW, 0)).toBe('06:17');
  expect(shortWhen(at('2026-11-27T23:48:00Z'), NOW, 0)).toBe('Fri 23:48');
  expect(shortWhen(at('2026-11-07T10:00:00Z'), NOW, 0)).toBe('7 Nov');
  expect(shortWhen(at('2025-11-07T10:00:00Z'), NOW, 0)).toBe('7 Nov 25');
  // Eight hours west it was still Friday evening when this was started.
  expect(shortWhen(at('2026-11-28T06:17:00Z'), NOW, -480)).toBe('Fri 22:17');
  expect(dayKey(at('2026-11-28T06:17:00Z'), -480)).toBe('2026-11-27');
  expect(longWhen(at('2026-11-27T23:48:00Z'), 0)).toBe('Fri 27 Nov 2026, 23:48');
});

test('a transcript folds each run of tool calls to one line and keeps prose apart', () => {
  const script = toTranscript({
    id: 'c1', workspace: '/home/ada/code/siftd', model: 'claude-fable-5-2', started_at: '2026-11-27T23:48:00Z',
    total_tokens: 11_525_408, cost: 9.8925, tags: ['review'],
    turns: [{ timestamp: '2026-11-27T23:48:00Z', prompt: 'Review it.', narrative: [
      { type: 'tool_call', name: 'shell.execute', count: 2, status: 'success' },
      { type: 'tool_call', name: 'file.read', count: 1, status: 'error' },
      { type: 'text', content: 'Read it.' },
      { type: 'text', content: '   ' },
      { type: 'tool_call', name: 'shell.execute', count: 1, status: 'success' },
    ] }, { timestamp: '2026-11-28T00:10:00Z', prompt: null, narrative: [] }],
  }, { epoch: NOW, offset: 0, baseName: (p) => p.split('/').pop()!, oreOf: () => 'ore.clay' });

  expect(script.workspace).toBe('siftd');
  expect(script.tokens).toBe('11.5M');
  expect(script.cost).toBe('$9.89');
  expect(script.turns).toHaveLength(2);
  expect(script.turns[0]!.blocks.map((b: { kind: string; body: string; count: number; failed: number }) => [b.kind, b.body, b.count, b.failed])).toEqual([
    ['tools', 'shell.execute ×2 · file.read', 3, 1],
    ['text', 'Read it.', 0, 0],
    ['tools', 'shell.execute', 1, 0],
  ]);
  expect(script.turns[0]!.tools).toBe('4');
  expect(script.turns[1]!.prompt).toBe('');
  expect(script.turns[1]!.weight).toBe(1);
});
