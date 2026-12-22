// The page's own module: what Contract cannot write on a node (Exact's hatches, docs/reference.md
// "A node marked `hatch`"). One word, `places`.
//
// The list mounts about forty rows of twenty thousand (lib/list.ts), so a screen reader that counted
// what is mounted would say "3 of 40". ARIA's answer is `aria-posinset` and `aria-setsize` on each
// row, and Contract carries neither, so they are written here: the list's node says how many rows
// there are (`data-rows`) and which are laid (`data-laid`, whose change is what calls this), and
// each row its own place (`data-at`, from 0).
export const abi = 1;

export function element(e) {
  if (e.hatch !== 'places') return;
  for (const row of e.element.children) {
    if (row.dataset.at === undefined) continue;
    row.setAttribute('aria-posinset', String(Number(row.dataset.at) + 1));
    row.setAttribute('aria-setsize', e.data.rows);
  }
}
