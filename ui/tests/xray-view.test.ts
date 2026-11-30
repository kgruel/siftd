// The X-Ray's view (xray.contract, and the Reader's lines that hold its papers), read as text: what the rulings of
// round r1 fixed in place, held here so a later edit cannot quietly undo it.
import { expect, test } from 'bun:test';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';

const xray = readFileSync(join(import.meta.dir, '..', 'xray.contract'), 'utf8');
const lineOf = (src: string, needle: string) => src.split('\n').find((l) => l.includes(needle)) ?? '';

test('the cursor never crosses the tops\' lane: it starts at CALLS\'s left border; in the lane its depth is a 6 px stub', () => {
  expect(lineOf(xray, 'testId="xray-cursor"')).toContain('left=(xray.lanes.callsX - 1) right=0 height=2 background-color="kept"');
  expect(lineOf(xray, 'testId="xray-cursor-stub"')).toContain('left=0 width=6 height=2 background-color="kept"');
});

const reader = readFileSync(join(import.meta.dir, '..', 'reader.contract'), 'utf8');

test('the papers\' keys are keys that open (aria-expanded, the pyrite latch), in one fixed place at the bank\'s right end after a rule', () => {
  const key = xray.slice(xray.indexOf('component PaperKey'), xray.indexOf('component PaperHead'));
  expect(key).toContain('aria-expanded=open');
  expect(key).not.toContain('aria-pressed');
  expect(key).toContain('border-color=(open ? "kept" : "line.strong") background-color=(open ? "kept.wash" : "raised")');
  const slot = reader.slice(reader.indexOf('testId="papers"') - 400, reader.indexOf('testId="papers"') + 600);
  expect(slot).toContain('row position="absolute" top=10 right=16 height=24');
  expect(slot).toContain('border-left="1px solid var(--line)"');
  expect(slot).toContain('PaperKey(name=`paper-${p}`');
  expect(slot).not.toContain('LayerKey(name=`paper-');
  // The bank keeps that room, so no layer key wraps into it; with the X-Ray off its padding is as it was.
  expect(reader).toContain('padding=(wide ? (xrayOpen ? `10px ${16 + paperSlot()}px 12px 24px` : "10px 16px 12px 24px") : "10px 12px 12px 16px")');
});

test('RELATED reads – when the server has no neighbours to give, and sits flush only when it is ready with none', () => {
  expect(reader).toContain('p == "related" ? (related.status != "ready" ? "–" : `${related.related.length}`)');
  expect(reader).toMatch(/fn paperOff[^\n]*\n[^\n]*paperCount\(p, files, related, swarm\) == "0"/);
});
