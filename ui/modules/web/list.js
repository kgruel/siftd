// The list's rows on the page (`hatch="places"`, RowList in parts.contract): two things Contract cannot say.
//
// 1. Where a mounted row stands in the whole list. About forty rows of twenty thousand are mounted, so a
//    screen reader that counted them would say "3 of 40". `data-rows` is how many rows there are, and each
//    row's `data-at` its own place, from 0.
// 2. Which row stays still when others grow. A row's passage arrives after the row is drawn and makes it a
//    line taller, so the rows below it would move under the hand. The row under the hand stays where it is
//    instead, and what grew above it goes up: the row pointed at, else the one selected (`data-hand`), else
//    the first in sight. `data-laid` is the list's number and then how far down the list each row stands,
//    counted (lib/list.ts), so nothing is measured until something has moved. The list's head lies over the
//    top of the box, so a row under it is not in sight.

/** Per list on the page: its number and where its rows stood when it was last laid. */
const lists = new WeakMap();

export function places(e) {
  const list = e.element, rows = [...list.children].filter((row) => row.dataset.at !== undefined);
  const [seq, ...tops] = e.data.laid.split(' ');
  const was = lists.get(list), now = { seq, laid: e.data.laid, tops: new Map(rows.map((row, i) => [row.dataset.at, Number(tops[i])])) };
  lists.set(list, now);
  for (const row of rows) {
    say(row, 'aria-posinset', String(Number(row.dataset.at) + 1));
    say(row, 'aria-setsize', e.data.rows);
  }
  if (was === undefined || was.seq !== seq || was.laid === now.laid) return;
  const grew = (row) => now.tops.get(row.dataset.at) - (was.tops.get(row.dataset.at) ?? NaN);
  if (!rows.some((row) => Math.abs(grew(row)) > 0.01)) return;

  const box = list.closest('#list');
  if (!box) return;
  // The browser holds the first row in sight by itself (Chrome and Firefox); not in this one layout, or a row
  // would be held twice.
  box.style.overflowAnchor = 'none';
  requestAnimationFrame(() => { box.style.overflowAnchor = ''; });
  const head = box.querySelector('[data-testid="list-names"]');
  const edge = Math.max(box.getBoundingClientRect().top, head ? head.getBoundingClientRect().bottom - 1 : 0);
  // How much taller a row is itself: the next one moved by that much more than it did.
  const taller = (row) => { const next = rows[rows.indexOf(row) + 1]; return next === undefined ? 0 : grew(next) - grew(row) || 0; };
  // Whether it was in sight before any of them grew.
  const inSight = (row) => row.getBoundingClientRect().bottom - grew(row) - taller(row) > edge + 1;
  const held = rows.find((row) => row.matches(':hover')) ?? rows.find((row) => row.dataset.at === e.data.hand && inSight(row)) ?? rows.find((row) => !Number.isNaN(grew(row)) && inSight(row));
  if (held && !Number.isNaN(grew(held))) box.scrollTop += grew(held);
}

const say = (row, name, value) => { if (row.getAttribute(name) !== value) row.setAttribute(name, value); };
