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

test('the readout never leaves the log\'s box (X9): 8 px in from its left, on its right edge, wrapping, pulled back inside at the head and foot', () => {
  // Its room: the log's height, from the log's left plus 8 to its right edge, so the box is at most the log's width
  // less 8 and its left at least the log's left plus 8.
  expect(lineOf(xray, 'testId="xray-readout-room"')).toContain('column position="absolute" left=8 right=0 top=0 bottom=0 align-items="flex-end"');
  const box = lineOf(xray, 'testId="xray-readout"');
  expect(box).not.toContain('nowrap');
  const room = xray.slice(xray.indexOf('testId="xray-readout-room"'), xray.indexOf('// The foot:'));
  expect(room).toContain('column flex="none" max-width="100%" box-sizing="border-box"');
  // Beside the turn's depth, the spacer of its side gives way (shrinks) when the room there is short: never past the
  // log's head (above) or its foot (below).
  expect(room).toContain('view min-height=0 flex-shrink=1 flex-grow=(below ? 0 : 1) flex-basis=(below ? shownY + 10 : 0)');
  expect(room).toContain('view min-height=0 flex-shrink=1 flex-grow=(below ? 1 : 0) flex-basis=(below ? 0 : max(0, xray.h - shownY + 10))');
  expect(room).not.toContain('translate=');
  expect(room.match(/flex-wrap="wrap"/g)?.length).toBe(2);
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

test('seats and padding: the XRAY key sits in a foot of the tray, in its flow; every log header box holds its text 4 px in', () => {
  const tray = reader.slice(reader.indexOf('component CoreTray'), reader.indexOf('component Plug'));
  expect(tray).toContain('row flex="none" justify-content="center" testId="xray-latch"');
  expect(tray).not.toContain('bottom=-15');
  expect(xray).toContain('view flex="none" height=70 position="relative"');
  for (const l of xray.split('\n').filter((x) => x.includes('view class=HeadIn'))) expect(l).toMatch(/left=(0 right=0|4 right=4)/);
  expect(lineOf(xray, 'text "calls" class=Stamp')).toContain('left=4');
  expect(lineOf(xray, 'text c class=Stamp color="ink.mute"')).toContain('left=max(4, f * 11)');
});

test('a RELATED row\'s workspace is never cut (X13): its column the longest shown, at most a third of the row, a longer one wrapping in its cell', () => {
  const papers = xray.slice(xray.indexOf('component Papers'), xray.indexOf('// How a file was touched'));
  expect(papers).toContain('derive wsW = match sortBy(related.related, r => 0 - r.workspace.length).at(0) { case some(r) => monoW(r.workspace, 11) + 1, case none => 0 }');
  const ws = lineOf(papers, 'text r.workspace');
  expect(ws).toContain('width=wsW max-width="33%" overflow-wrap="anywhere"');
  expect(ws).not.toContain('ellipsis');
  expect(ws).not.toContain('nowrap');
  // The row grows for a wrapped workspace rather than clip it.
  expect(lineOf(papers, 'testId=`related-${r.id}`') + lineOf(papers, 'link href=`/c/${r.id}${query}`')).toContain('min-height=30');
});

test('a paper opened out of sight is a sheet under the head (X11): over the transcript, opaque, its own scroll, at most 60%; the transcript never moves', () => {
  // A paper's key decides: the ruled section at the transcript's top while that is in view, else the sheet.
  expect(reader).toContain('press=paper(p))');
  expect(reader).toContain('sheet = frame("reader-flow").y < frame("reader-scroll").y + 17');
  expect(lineOf(reader, 'column gap=36 opacity=(loading ? 0.45 : 1)')).toContain('id="reader-flow"');
  expect(reader).toContain('if wide and xrayOpen and papers != "" and not sheet');
  // The sheet: absolute in the transcript's room, under its rule, the slab's ground, a hairline at its foot, its own
  // scroll that does not hand the wheel on, never more than 60% of the window or of the room.
  const sheet = reader.slice(reader.indexOf('if sheeted'), reader.indexOf('testId="paper-sheet"') + 30);
  expect(sheet).toContain('scroll position="absolute" top=1 left=0 right=0 max-height="min(60vh, 60%)"');
  expect(sheet).toContain('background-color="raised" border-bottom="1px solid var(--line.strong)" overscroll-behavior="contain"');
  expect(sheet).toContain('resize=sheetFit');
  // A turn gone to while it is out lands below it; the transcript's own padding is untouched.
  expect(lineOf(reader, 'testId="reader-scroll"')).toContain('padding=(wide ? "18px 24px 96px 24px" : "16px 16px 72px") scroll-padding-top=(sheeted ? sheetH : 0)');
});
