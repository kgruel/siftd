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
