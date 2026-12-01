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

test('a RELATED row\'s workspace is never cut (X13): its column the longest shown, at most a third of the row, a longer one wrapping in its cell', async () => {
  const papers = xray.slice(xray.indexOf('component Papers'), xray.indexOf('// How a file was touched'));
  const ws = lineOf(papers, 'text r.workspace');
  expect(ws).toContain('width=related.wsW max-width="33%" overflow-wrap="anywhere"');
  // The column is computed once, in the source (a row never walks the list): the longest name, whole, at 0.65 em.
  const { workspaceW } = await import('../lib/related');
  expect(workspaceW([])).toBe(0);
  expect(workspaceW(['pile', 'charming-kalam-77afa8', 'data-atlas'])).toBe(Math.ceil(21 * 0.65 * 11) + 1);
  expect(ws).not.toContain('ellipsis');
  expect(ws).not.toContain('nowrap');
  // The row grows for a wrapped workspace rather than clip it.
  expect(lineOf(papers, 'testId=`related-${r.id}`') + lineOf(papers, 'link href=`/c/${r.id}${query}`')).toContain('min-height=30');
});

test('the readout\'s figures keep their units, and the row is dropped when all three are missing (X21)', () => {
  const room = xray.slice(xray.indexOf('testId="xray-readout-room"'), xray.indexOf('// The foot:'));
  const figures = room.slice(room.indexOf('if r.took != "–"'), room.indexOf('if r.said != ""'));
  // The condition is exactly lib/xray.ts readOf's three missing marks: `–`, `$–`, `–`.
  expect(figures.split('\n')[0]!.trim()).toBe('if r.took != "–" or r.cost != "$–" or r.ctx != "–"');
  expect(figures).toContain('testId="xray-readout-figures"');
  expect(figures).toContain('text `${r.ctx} ctx`');
});

test('FILES not recorded says so in the paper\'s head too (X18): no counts, no other conversations; the note follows', () => {
  const papers = xray.slice(xray.indexOf('component Papers'), xray.indexOf('// How a file was touched'));
  expect(lineOf(papers, 'PaperHead(name="files"')).toContain('facts=filesFacts(files.status, files.recorded, files.files.length, files.sharing, files.shared.length)');
  const fn = xray.slice(xray.indexOf('fn filesFacts('), xray.indexOf('// How a file was touched'));
  // Not recorded is decided before any count is written.
  expect(fn).toContain('not recorded ? "not recorded" : `${n} touched');
  expect(fn.indexOf('not recorded ?')).toBeLessThan(fn.indexOf('touched'));
  // The note stands right under the head.
  const files = papers.slice(papers.indexOf('testId="paper-files-open"'), papers.indexOf('for f in files.files'));
  expect(files.indexOf('PaperHead(name="files"')).toBeLessThan(files.indexOf('if not files.recorded'));
});

test('RELATED\'s titles (X23): a harness preamble gives way to the agent\'s task, then to nothing; never the workspace; a long one wraps, and past two lines ends with … (R5-7)', async () => {
  const { relatedTitle } = await import('../lib/related');
  const c = (opening: string, agentNote = '', name = 'sdk') => ({ opening, agentNote, name });
  // The Codex log's neighbours open with the harness's own words (lib/opening.ts PREAMBLES).
  expect(relatedTitle(c('<recommended_plugins> Here is a list of plugins that are available but not installed.'))).toBe('');
  expect(relatedTitle(c('<environment_context> <cwd>/Users/k/Code/loops</cwd>'))).toBe('');
  expect(relatedTitle(c('# AGENTS.md instructions for /Users/k/Code/idp-eval'))).toBe('');
  expect(relatedTitle(c('/clear'))).toBe('');
  expect(relatedTitle(c('/clear', 'Audit the wrapper scripts'))).toBe('Audit the wrapper scripts');
  // A preamble's tag with attributes, as the archive has it (01KXRDW7's neighbour).
  expect(relatedTitle(c('<teammate-message teammate_id="team-lead" summary="Clear cheap-win frictions"> You are clear', 'Clear cheap-win frictions'))).toBe('Clear cheap-win frictions');
  expect(relatedTitle(c('<teammate-message teammate_id="team-lead"> You are clear'))).toBe('');
  // 01KXRDW7's: no opening fell back to the workspace, cut beside the same name whole; now nothing, or the agent's task.
  const ws = '-Users-kaygee-.subtask-anchors-config-architecture--1';
  expect(relatedTitle(c('', '', ws))).toBe('');
  expect(relatedTitle(c('', 'Map the config anchors', ws))).toBe('Map the config anchors');
  expect(relatedTitle(c(ws, '', ws))).toBe('');
  // What the person asked stands.
  expect(relatedTitle(c('It has been a bit since I worked here, can we get reoriented?', 'x'))).toBe('It has been a bit since I worked here, can we get reoriented?');
  // In the view: two lines at most, and one that does not fit ends with `…` as the Reader's head does (R5-7, amending
  // X23: a silent cut read as a whole sentence); no nowrap, so one that fits is whole and the row grows.
  const papers = xray.slice(xray.indexOf('component Papers'), xray.indexOf('// How a file was touched'));
  const title = lineOf(papers, 'text r.title');
  expect(title).toContain('line-height="18px"');
  expect(title).toContain('line-clamp=2 overflow="hidden"');
  expect(title).not.toContain('max-height');
  expect(title).not.toContain('nowrap');
  expect(lineOf(reader, 'testId="reader-title"')).toContain('line-clamp=2 overflow="hidden"');
});

test('a change of conversation lays the transcript where the head says (X24): a sentinel a conversation, its first report goes to the head\'s turn', () => {
  const land = reader.slice(reader.indexOf('action land('), reader.indexOf('  view\n', reader.indexOf('action land(')));
  expect(land).toContain('if landed != script.id');
  expect(land).toContain('landed = script.id');
  expect(land).toContain('sheet = false');
  expect(land).toContain('scrollIntoView(turnAt == 0 ? "reader-flow" : `turn-${turnAt}`)');
  // The sentinel heads the flow, laid only until it has reported; the flow's scroll margin is the scroller's padding,
  // so turn 1 lands at scrollTop 0.
  const flow = reader.slice(reader.indexOf('id="reader-flow"'), reader.indexOf('// Its labels:'));
  expect(flow).toContain('scroll-margin-top=(wide ? 18 : 16)');
  expect(flow).toContain('if landed != script.id\n');
  expect(flow).toContain('view intersect=land height=0 margin-bottom=-36 aria-hidden=true testId="reader-landing"');
  expect(lineOf(reader, 'testId="reader-scroll"')).toContain('padding=(wide ? "18px 24px 96px 24px" : "16px 16px 72px")');
});

test('a paper opened out of sight is a sheet under the head (X11): over the transcript, opaque, its own scroll, at most 60%; the transcript never moves', () => {
  // A paper's key decides: the ruled section at the transcript's top while that is in view, else the sheet.
  expect(reader).toContain('press=paper(p))');
  expect(reader).toContain('sheet = frame("reader-flow").y < frame("reader-scroll").y + 17');
  expect(lineOf(reader, 'column gap=36 opacity=(loading ? 0.45 : 1)')).toContain('id="reader-flow"');
  // One box (the papers compiled once a Reader): above the transcript at its top, else a sheet laid over it, absolute
  // in the transcript's room under its rule, the slab's ground, a hairline at its foot, its own scroll that does not
  // hand the wheel on, never more than 60% of the window or of the room.
  expect(reader.match(/Papers\(papers=papers/g)?.length).toBe(1);
  const box = reader.slice(reader.indexOf('if wide and xrayOpen and papers != ""\n'), reader.indexOf('scroll id="reader-scroll"'));
  expect(box).toContain('scroll flex="none" position=(sheet ? "absolute" : "relative") top=(sheet ? 1 : 0) left=0 right=0 z-index=1 max-height="min(60vh, 60%)"');
  expect(box).toContain('background-color="raised" overscroll-behavior="contain"');
  expect(box).toContain('border-bottom=(sheet ? "1px solid var(--line.strong)" : "none")');
  expect(box).toContain('resize=sheetFit testId=(sheet ? "paper-sheet" : "papers-inline")');
  // A turn gone to while it is out lands below it; the transcript's own padding is untouched.
  expect(lineOf(reader, 'testId="reader-scroll"')).toContain('padding=(wide ? "18px 24px 96px 24px" : "16px 16px 72px") scroll-padding-top=(sheeted ? sheetH : 0)');
});
