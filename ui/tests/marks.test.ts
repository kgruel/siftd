import { expect, test } from 'bun:test';
import { readFileSync } from 'node:fs';
import { HARNESS_MARKS, VENDOR_MARKS, harnessMark, vendorMark, vendorOf } from '../lib/marks';

const HARNESSES = [
  'claude_code', 'codex_cli', 'antigravity_cli', 'pi_agent', 'vscode', 'copilot_cli',
  'gemini_cli', 'opencode', 'aider', 'chatgpt_web', 'claude_web', 'unknown',
];
const VENDORS = [
  'anthropic', 'openai', 'google', 'deepseek', 'xai', 'mistral', 'meta', 'qwen',
  'moonshot', 'zhipu', 'minimax', 'unknown',
];

test('every key has a mark', () => {
  for (const k of HARNESSES) expect(HARNESS_MARKS[k]?.d.length).toBeGreaterThan(20);
  for (const k of VENDORS) expect(VENDOR_MARKS[k]?.d.length).toBeGreaterThan(20);
  for (const m of [...Object.values(HARNESS_MARKS), ...Object.values(VENDOR_MARKS)]) {
    expect(m.name.length).toBeGreaterThan(0);
  }
});

test('path data is plain path commands starting with a move', () => {
  const ok = /^[Mm][MmLlHhVvCcSsQqTtAaZz0-9eE.,+\s-]*$/;
  for (const m of [...Object.values(HARNESS_MARKS), ...Object.values(VENDOR_MARKS)]) {
    expect(m.d).toMatch(ok);
  }
});

test('svg files carry exactly the module path data', () => {
  const dir = new URL('../assets/marks/', import.meta.url);
  const all: [string, { d: string; evenodd: boolean }][] = [
    ...Object.entries(HARNESS_MARKS), ...Object.entries(VENDOR_MARKS),
  ];
  for (const [key, m] of all) {
    const svg = readFileSync(new URL(`${key}.svg`, dir), 'utf8');
    expect(svg).toContain(` d="${m.d}"`);
    expect(svg.includes('fill-rule="evenodd"')).toBe(m.evenodd);
    expect(svg).toContain('fill="currentColor"');
    expect(svg).not.toMatch(/<(style|script|defs|g|text)\b|width=|height=|id=|class=/);
  }
});

test('vendorOf', () => {
  const cases: [string, string][] = [
    ['claude-opus-5-5', 'anthropic'], ['Claude Sonnet 5.5 (High)', 'anthropic'],
    ['gpt-6.2-astra', 'openai'], ['o4-mini', 'openai'], ['codex-mini-latest', 'openai'],
    ['Gemini 4 Hydrogen (Medium)', 'google'], ['gemini-4-neon', 'google'],
    ['deepseek-flash', 'deepseek'], ['grok-5', 'xai'],
    ['mistral-large', 'mistral'], ['codestral-latest', 'mistral'],
    ['llama-4-maverick', 'meta'], ['qwen3-coder', 'qwen'],
    ['kimi-k3', 'moonshot'], ['moonshot-v1', 'moonshot'],
    ['glm-5', 'zhipu'], ['minimax-m3', 'minimax'],
    ['', 'unknown'], ['unknown', 'unknown'], ['something-else', 'unknown'],
  ];
  for (const [model, vendor] of cases) expect([model, vendorOf(model)]).toEqual([model, vendor]);
});

test('fallbacks', () => {
  expect(harnessMark('nope')).toBe(HARNESS_MARKS.unknown!);
  expect(vendorMark('nope')).toBe(VENDOR_MARKS.unknown!);
  expect(harnessMark('constructor')).toBe(HARNESS_MARKS.unknown!);
  expect(harnessMark('claude_code').name).toBe('Claude Code');
  expect(vendorMark('openai').name).toBe('OpenAI');
});

test('no harness siftd has read is shown by its code name', () => {
  for (const h of HARNESSES) expect([h, HARNESS_MARKS[h]!.name.includes('_')]).toEqual([h, false]);
  expect(harnessMark('gemini_cli').name).toBe('Gemini CLI');
});
