// The columns' names under WHERE, VIA and BY, where a name is longer than its column.
import { expect, test } from 'bun:test';
import { cutApart } from '../lib/table';

const SIFTD = ['siftd', 'siftd-rust', 'siftd-multi-tenancy', 'siftd-wt', 'siftd-docs', 'siftd-impl-worktree-identity', 'siftd-research-worktree-identity'];
const at = (names: readonly string[], room: number) => cutApart(names, names.map(() => room));

test('names that begin alike are cut so that no two read the same, at any room; each keeps to its own', () => {
  expect(at(SIFTD, 5)).toEqual(['siftd', '…rust', '…mult', '…wt', '…docs', '…impl', '…rese']);
  for (const names of [SIFTD, ['claude-opus-5', 'claude-opus-5-5', 'claude-opus-5-6'], ['arrival', 'arrival-break', 'portal', 'a/b/c-long-name', 'a/b/d-long-name']]) for (let room = 5; room <= 40; room++) {
    const said = at(names, room);
    expect([room, said, new Set(said).size, said.every((s) => s.length <= room)]).toEqual([room, said, names.length, true]);
    said.forEach((s, i) => { if (names[i]!.length <= room) expect(s).toBe(names[i]!); else expect([names[i], s.includes('…')]).toEqual([names[i], true]); });
  }
});

test('a name that begins as no other does keeps its beginning, one with room for both ends is cut in the middle, and one with room for neither goes', () => {
  expect(cutApart(['painted', 'gruel.network'], [4, 8])).toEqual(['pai…', 'gruel.n…']);
  expect(cutApart(['a-very-long-project-name'], [15])).toEqual(['a-very-…ct-name']);
  expect(cutApart(['painted', 'siftd'], [3, 3])).toEqual(['', '']);
});
