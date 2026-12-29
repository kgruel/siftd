// The page module: what only the page can do. For a conversation, the three things below; for the list, `list.js`.
//
// 1. Mark the words a search found, inside rendered Markdown, code and links alike. `reader-flow` carries
//    `hatch="words"`: `data-words` is the words (JSON), `data-seek` names the match to go to (a new value goes
//    there; `turn-19` goes to that turn, `end-19` to the end, 19 being the last, and `fail-19` to the first failed call from
//    turn 19 on, unless one is on the screen), and what matched below it carries `data-moment`, `on` or, for the one you are at, `now`. The marks
//    are CSS highlights: they paint over the text and change no node, so a code block stays a code block, a link
//    stays a link, and nothing is laid out again. A conversation come back to is stood where it was left:
//    `data-place` is what was at the top of its room, how far below that it began, the same of its papers in
//    their box ("-" with none open), and a number for the return.
//    Once a scroll is over it says which turn is on the screen, through the one field marked `hatch="place"`, when
//    that is another than `data-at`: the turn at the reading line, a few lines under the top. It asks the browser then
//    and not before, so no frame of a scroll pays for it, and says nothing of a scroll of its own.
// 2. Write the clipboard and say whether it was written: a page served over plain HTTP on a LAN address has no
//    `navigator.clipboard`, and Exact's `copyText` is silent there.
// 3. Save a text as a file, under a name.
// It also says of a table in a reply what Contract has no word for: its rules meet, a row's cells stand level, and a
// cell's words are in line, so a row copied is one line with a tab between its cells. A link in the text is the text's
// colour, underlined. And of a dark or a gold key under the pointer, how its face moves (a `:hover` in Contract is a literal, and
// cannot turn on whether the key is latched).

import { places } from './list.js';
import { found } from './words.js';

/** Copied from `app.tamber` (a highlight cannot name a token); `tests/words.test.ts` holds them equal. */
export const INK = {
  'kept.wash': 'light-dark(#e8dfc5, #2a2715)',
  kept: 'light-dark(#ad7408, #f4be42)',
  'kept.ink': 'light-dark(#7d5402, #f4be42)',
  page: 'light-dark(#e3e5df, #0b1421)',
};
/**
 * What the pointer lays over a key that is latched, leads or waits for you. Exact's own is a tenth of the key's ink over
 * its face, which brings the two together: 4.2:1 on a latched key by Night. This one takes the face away from its ink.
 */
export const OVER = 'light-dark(rgb(227 229 223 / 0.12), rgb(7 14 24 / 0.3))';
const STYLE = `
::highlight(found) { background-color: ${INK['kept.wash']}; text-decoration: underline 2px ${INK.kept}; }
::highlight(found-now) { background-color: ${INK['kept.ink']}; color: ${INK.page}; }
#reader-flow table { border-collapse: collapse; }
#reader-flow td { vertical-align: top; }
#reader-flow th { vertical-align: bottom; }
#reader-flow :is(td, th) > * { display: inline-block; }
#reader-flow [data-moment] a { color: inherit; text-underline-offset: 2px; }
@media (any-hover: hover) { button:is([aria-pressed="true"], [data-lit="on"]):not(:disabled):hover { background-image: linear-gradient(${OVER} 0 0) !important; } }`;
/** More marks than this in the turns on the page say nothing more, and each is painted. */
const MOST = 3000;
/** How long a match is waited for, and how long after it is there its place is held while the text above it is still being laid out. */
const AWAIT = 8000, HOLD = 1200;
/** How far under the top the reading line is (a turn gone to stands 18 px under it); and how long a scroll is over before it counts as rest: a wheel ends one a notch. */
const LINE = 66, REST = 120;
const INLINE = new Set(['SPAN', 'A']);

/** The moment's text, a line break wherever two runs are not side by side, and where each text node starts in it. */
function textOf(moment) {
  const walk = document.createTreeWalker(moment, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT);
  const nodes = [], starts = [];
  let text = '';
  for (let n = walk.nextNode(); n; n = walk.nextNode()) {
    if (n.nodeType === Node.TEXT_NODE) { nodes.push(n); starts.push(text.length); text += n.data; }
    else if (!INLINE.has(n.tagName) || n.style.display === 'block') text += '\n';
  }
  return { text, nodes, starts };
}

function rangesIn(moment, words) {
  const { text, nodes, starts } = textOf(moment);
  let at = 0;
  const point = (offset, end) => {
    while (at + 1 < nodes.length && starts[at + 1] < offset + (end ? 0 : 1)) at += 1;
    return [nodes[at], Math.min(offset - starts[at], nodes[at].length)];
  };
  return found(text, words).map(([from, to]) => {
    const range = new Range();
    range.setStart(...point(from, false));
    range.setEnd(...point(to, true));
    return range;
  });
}

let reader = null;
/** The field that hears where a scroll came to rest. */
let seat = null;

function begin(root) {
  const state = { root, words: [], said: '', seek: '', turn: '', goal: '', asked: '', place: '', left: null, until: 0, due: 0, rest: null };
  const paint = () => {
    state.due = 0;
    if (typeof Highlight !== 'function') return;
    const every = [], now = [];
    if (state.words.length > 0) {
      for (const moment of root.querySelectorAll('[data-moment="on"], [data-moment="now"]')) {
        if (every.length + now.length >= MOST) break;
        (moment.dataset.moment === 'now' ? now : every).push(...rangesIn(moment, state.words));
      }
    }
    CSS.highlights.set('found', new Highlight(...every));
    CSS.highlights.set('found-now', new Highlight(...now));
    root.dataset.marks = String(every.length + now.length);
    if (state.until > performance.now() && !stand()) settle(now[0]);
  };
  // A call's output scrolls in a box of its own, and a wide table sideways in one: the match comes into that box before the page goes to it.
  const uncover = (range) => {
    for (let e = range.startContainer.parentElement; e && e !== root; e = e.parentElement) {
      if (e.scrollWidth > e.clientWidth + 1 && getComputedStyle(e).overflowX !== 'visible') {
        const box = e.getBoundingClientRect(), mark = range.getBoundingClientRect();
        if (mark.left < box.left || mark.right > box.right) e.scrollLeft += mark.left - box.left - e.clientWidth / 3;
      }
      if (e.scrollHeight <= e.clientHeight + 1 || getComputedStyle(e).overflowY === 'visible') continue;
      const box = e.getBoundingClientRect(), mark = range.getBoundingClientRect();
      if (mark.top < box.top || mark.bottom > box.bottom) e.scrollTop += mark.top - box.top - e.clientHeight / 3;
    }
  };
  // What was at the top when the conversation was left, back where it was. It is held as a match is, while the text over it is laid.
  const stand = () => {
    if (state.place === '') return false;
    const [id, off, sheet] = state.place.split(' '), at = document.getElementById(id), box = document.getElementById('papers-box');
    if (box && sheet !== '-') box.scrollTop += box.firstElementChild.getBoundingClientRect().top - box.getBoundingClientRect().top - Number(sheet);
    if (at && root.contains(at)) root.parentElement.scrollTop += at.getBoundingClientRect().top - root.parentElement.getBoundingClientRect().top - Number(off);
    return true;
  };
  // The failed call a key goes to: none when one is on the screen as they are let through, and then nothing moves.
  const failed = () => {
    const calls = [...root.querySelectorAll('[data-fail="on"]')], view = root.parentElement.getBoundingClientRect();
    if (calls.some((e) => { const box = e.getBoundingClientRect(); return box.top >= view.top && box.top + 26 <= view.bottom; })) { state.until = 0; return null; }
    return calls.find((e) => Number(e.closest('[id^="turn-"]')?.id.slice(5)) >= Number(state.turn.slice(5))) ?? null;
  };
  // The turn at the top of the reader; when its match lies further down than the window, the match a third down.
  const settle = (range) => {
    if (state.goal === 'end' || state.goal === 'fail') range = undefined;
    const moment = state.goal === 'end' ? document.getElementById(state.turn) : state.goal === 'fail' ? state.left?.dataset.fail === 'on' && state.left.isConnected ? state.left : failed() : state.turn ? document.getElementById(state.turn) : root.querySelector('[data-moment="now"]');
    const turn = moment?.closest('[id^="turn-"]');
    const scroller = root.parentElement;
    if (!turn || !scroller) return;
    if (moment !== state.left) { state.left = moment; state.until = Math.min(state.until, performance.now() + HOLD); }
    if (state.goal === 'end') { scroller.scrollTop = scroller.scrollHeight; return; }
    if (range) uncover(range);
    const view = scroller.getBoundingClientRect();
    const mark = (range ?? moment).getBoundingClientRect(), top = turn.getBoundingClientRect().top;
    const head = 18, foot = 56;
    const fits = mark.top - top + Math.min(mark.height, 40) < view.height - head - foot;
    scroller.scrollTop += fits ? top - view.top - head : mark.top - view.top - view.height / 3;
  };
  const ask = () => { state.due ||= requestAnimationFrame(paint); };
  const look = () => {
    state.rest?.();
    state.rest = null;
    const scroller = root.parentElement;
    const held = state.until - performance.now();
    // Where the end or a failed call was gone to, which turn that is is asked once its place is no longer held.
    if (held > 0 && state.goal) state.rest = exact.hatches.after(held + REST, look);
    if (!seat || !scroller || held > 0) return;
    const view = scroller.getBoundingClientRect(), line = view.top + (parseFloat(getComputedStyle(scroller).scrollPaddingTop) || 0) + LINE;
    const turns = [...root.children].filter((e) => /^turn-\d+$/.test(e.id));
    // The last of them that begins at or above `y`; -1 for none.
    const above = (y) => { let a = -1, z = turns.length - 1; while (a < z) { const m = (a + z + 1) >> 1; if (turns[m].getBoundingClientRect().top <= y) a = m; else z = m - 1; } return a; };
    if (turns.length === 0) return;
    let at = Math.max(0, above(line));
    if (at + 1 < turns.length && turns[at].getBoundingClientRect().bottom <= line) at += 1;
    // Where the text ends, a turn gone to can stand no higher than it does: in sight, it is still the one.
    const last = scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight - 2 ? Math.max(at, above(view.bottom)) : at;
    const turn = (k) => Number(turns[k].id.slice(5)), on = Number(seat.data.at);
    if (on < turn(at) || on > turn(last)) seat.input(String(turn(at)));
  };
  const wait = () => { state.rest?.(); state.rest = exact.hatches.after(REST, look); };
  const over = (e) => { if (e.target === root.parentElement) wait(); };
  const ended = 'onscrollend' in window ? 'scrollend' : 'scroll';
  window.addEventListener(ended, over, { capture: true, passive: true });
  // What scrolls, that the focus is in: a call's output, the side list, else the reader itself.
  const boxOf = (e) => { for (; e && e !== document.body; e = e.parentElement) if (e.scrollHeight > e.clientHeight + 1 && /auto|scroll/.test(getComputedStyle(e).overflowY)) return e; return null; };
  const let_go = (e) => {
    // End and Home go to the conversation's, and in a box of its own to that box's: then the App never hears of the key.
    if ((e.key === 'End' || e.key === 'Home') && ![null, root.parentElement].includes(boxOf(e.target))) e.stopImmediatePropagation();
    state.until = 0;
    // A key or a press goes on from where the scroll before it ended.
    if (state.rest && (e.type === 'keydown' || e.type === 'pointerdown')) look();
  };
  // Turns still being laid under a scroll are not its end.
  const watch = new MutationObserver(() => { ask(); if (state.rest) wait(); });
  watch.observe(root, { childList: true, subtree: true, characterData: true, attributes: true, attributeFilter: ['data-moment'] });
  const acts = ['wheel', 'pointerdown', 'keydown', 'touchstart'];
  for (const act of acts) window.addEventListener(act, let_go, { capture: true, passive: true });
  return {
    root,
    read(data) {
      if (data.words !== state.said) { state.said = data.words; state.words = JSON.parse(data.words || '[]'); }
      if (data.seek !== state.seek) {
        state.seek = data.seek;
        // The match left is still the one marked until the next one's turn is here.
        state.left = root.querySelector('[data-moment="now"]');
        // A key's has a number after it, so the same place can be gone to twice.
        const goal = data.seek.match(/^(turn|end|fail)-(\d+)(?: \d+)?$/);
        state.goal = goal && goal[1] !== 'turn' ? goal[1] : '';
        state.turn = goal ? `turn-${goal[2]}` : '';
        if (state.goal === 'fail') state.left = null;
        if (data.seek) state.until = performance.now() + AWAIT;
        state.place = '';
      }
      if (data.place !== state.asked) {
        state.asked = state.place = data.place;
        if (data.place) state.until = performance.now() + HOLD;
      }
      ask();
    },
    end() {
      watch.disconnect();
      cancelAnimationFrame(state.due);
      state.rest?.();
      window.removeEventListener(ended, over, { capture: true });
      for (const act of acts) window.removeEventListener(act, let_go, { capture: true });
      if (typeof Highlight === 'function') { CSS.highlights.delete('found'); CSS.highlights.delete('found-now'); }
    },
  };
}

export function element(e) {
  if (!document.getElementById('page-style')) document.head.append(Object.assign(document.createElement('style'), { id: 'page-style', textContent: STYLE }));
  if (e.hatch === 'places') places(e);
  if (e.hatch === 'place') seat = e;
  if (e.hatch !== 'words') return;
  if (reader?.root !== e.element) {
    reader?.end();
    reader = begin(e.element);
  }
  reader.read(e.data);
}

export function elementEnded(e) {
  if (seat?.element === e.element) seat = null;
  if (reader?.root !== e.element) return;
  reader.end();
  reader = null;
}

async function write(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch { /* no clipboard on this address, or it was refused: the older way */ }
  const had = document.activeElement;
  const area = Object.assign(document.createElement('textarea'), { value: text, readOnly: true });
  area.style.cssText = 'position:fixed;top:0;left:0;opacity:0';
  document.body.append(area);
  area.select();
  let done = false;
  try { done = document.execCommand('copy'); } catch { /* the view shows the text to copy by hand */ }
  area.remove();
  had?.focus?.({ preventScroll: true });
  return done;
}

function save({ name, text }) {
  const href = URL.createObjectURL(new Blob([text], { type: 'text/markdown;charset=utf-8' }));
  Object.assign(document.createElement('a'), { href, download: name }).click();
  // The browser reads it after the click returns.
  setTimeout(() => URL.revokeObjectURL(href), 60_000);
  return true;
}

export async function later(request) {
  if (request?.save) return { saved: save(request.save) };
  return { copied: typeof request?.copy === 'string' && await write(request.copy) };
}
