// The list as the view asks for it: the rows round a scroll, and what folds into one row.
import { afterAll, afterEach, beforeAll, describe as group, expect, test } from 'bun:test';
import type { Result, Sources } from '../app.contract.d.ts';
import { answerStack, seedCorpus, setTags, toConversation, type Conversation } from '../lib/corpus';
import { RUN, allRows, keepPassages, listRowWith, listRows } from '../lib/list';
import { sift } from '../lib/sift';
import { LIST_HEAD, ROW } from '../lib/table';
// @ts-expect-error the page module is plain JavaScript
import { element as hatch } from '../modules/web/index.js';

const NOW = Date.parse('2026-11-28T12:00:00Z'), MIN = 60_000;
const none = {} as never;
const one = (id: string, minutes: number, over: object = {}): Conversation => toConversation({
  id, workspace: '/w/siftd', project: 'siftd', model: 'claude-opus-5-5', harness: 'claude_code', started_at: new Date(NOW - 86_400_000 + minutes * MIN).toISOString(), prompts: 1, tokens: 1000, cost: 1, tags: [], opening: `Open ${id}`, title: `Open ${id}`, ...over,
});
const seed = (list: Conversation[]) => seedCorpus([...list].sort((a, b) => b.at - a.at));
const sieve = async (over: { stack?: string; openId?: string; began?: string; width?: number; folds?: string } = {}) =>
  (await answerStack(over.stack ?? '', ''), sift([over.stack ?? '', '', '', 'when', over.openId ?? '', over.began ?? '', over.width ?? 1440, 900, 'UTC', over.folds ?? '', '', 0, 0, 0, NOW], none, none)) as Result<'sift'>;
const near = (...a: Parameters<Sources['listRows']>[0]) => listRows(a, none, none) as Result<'listRows'>;

afterEach(() => seedCorpus(null));

group('the rows round a scroll', () => {
  // Three kinds of row over the same list: the pan's, the side list's, and the narrow window's, whose rows
  // are of many heights. `begun` far apart, so nothing folds and a row is a conversation.
  const kinds = [['the pan', {}, 1], ['the side list', { openId: 'c700' }, 1], ['a narrow window', { width: 700 }, 2]] as const;
  const corpus = () => seed(Array.from({ length: 1500 }, (_, i) => one(`c${i}`, -i * 40, { opening: 'word '.repeat((i * 7) % 60), tags: i % 5 === 0 ? ['a-long-label', 'another'] : [] })));

  for (const [name, over, floor] of kinds) {
    test(`${name}: at any scroll the rows laid cover the screen, end to end, and the list keeps its length`, async () => {
      corpus();
      const s = await sieve(over), port = s.geo.height - 300;
      const whole = near(s.listSeq, 0, 0, -1, -1), top = new Map<number, number>();
      expect(s.rows).toBe(1500);
      // Each row's top, read from where a window that starts with it says it starts.
      for (let i = 0; i < s.rows; i++) { const w = near(s.listSeq, 0, 0, -1, i); if (!top.has(w.from)) top.set(w.from, w.above); }
      const total = top.get(whole.to)! + whole.below;
      expect(total).toBeGreaterThanOrEqual(1500 * ROW.rail);
      for (let y = 0; y < total; y += s.step * 7) {
        const w = near(s.listSeq, 0, y, -1, -1);
        expect(w.rows.map((r) => r.at)).toEqual(Array.from({ length: w.to - w.from }, (_, k) => w.from + k));
        expect([y, w.above <= y]).toEqual([y, true]);
        expect([y, total - w.below >= Math.min(total, y + s.step + port)]).toEqual([y, true]);
        expect(w.rows.length).toBeLessThan(60 * floor);
      }
      expect(near(s.listSeq, 0, total, -1, -1).to).toBe(1500);
    });
  }

  test('a key reaches every row: asked for one that is not laid, the answer holds it with a screen either side', async () => {
    corpus();
    const s = await sieve();
    for (let i = 0; i < s.rows; i += 13) {
      const w = near(s.listSeq, 0, 0, -1, i), screen = Math.floor(400 / ROW.dense);
      expect([i, w.from <= Math.max(0, i - screen), w.to > Math.min(s.rows - 1, i + screen)]).toEqual([i, true, true]);
    }
  });

  test('the selected row is laid wherever the list is scrolled, once, and nothing moves for it', async () => {
    corpus();
    const s = await sieve();
    for (const [y, hold] of [[20_000, 3], [0, 1400], [3000, 82]] as const) {
      const bare = near(s.listSeq, 0, y, -1, -1), w = near(s.listSeq, 0, y, hold, -1);
      expect(w.rows.filter((r) => r.at === hold)).toHaveLength(1);
      const extra = (w.rows.length - bare.rows.length) * ROW.dense;
      expect(w.above + w.below + extra).toBe(bare.above + bare.below);
    }
  });

  test('passages come later and make their rows a line taller: the list grows by exactly those lines, each where its row is', async () => {
    const real = globalThis.fetch;
    globalThis.fetch = (async () => Response.json({ conversations: Array.from({ length: 1500 }, (_, i) => ({ id: `c${i}` })) })) as unknown as typeof fetch;
    try {
      corpus();
      const s = await sieve({ stack: 'word' });
      const before = near(s.listSeq, 0, 20_000, -1, -1);
      const edition = keepPassages('text word', ['c0', 'c10', `c${before.from + 2}`, 'c1499', 'gone'].map((id) => ({ id, before: 'a ', hit: 'word', after: '' })));
      const after = near(s.listSeq, edition, 20_000, -1, -1);
      expect(after.rows.find((r) => r.at === before.from + 2)?.hit).toBe('word');
      const at = (w: typeof after, i: number) => w.above + w.rows.filter((r) => r.at < i).reduce((h, r) => h + ROW.dense + (r.hit === '' ? 0 : ROW.passage), 0);
      expect(at(after, before.from + 3) - at(before, before.from + 3)).toBe(3 * ROW.passage);
      // A page of them above the screen moves it further than a screen: the rows that stood there are still answered.
      const seen = after.rows.map((r) => r.at), many = keepPassages('text word', Array.from({ length: 100 }, (_, i) => ({ id: `c${before.from - 100 + i}`, before: '', hit: 'word', after: '' })));
      const still = near(s.listSeq, many, 20_000, -1, -1).rows.map((r) => r.at);
      expect(seen.slice(8, 20).every((at) => still.includes(at))).toBe(true);
      // Passages for other words are not this list's.
      const other = near(s.listSeq, keepPassages('text else', [{ id: 'c1', before: '', hit: 'else', after: '' }]), 0, -1, -1);
      expect(other.rows.slice(0, 2).map((r) => r.hit)).toEqual(['word', '']);
    } finally { globalThis.fetch = real; }
  });
});

group('a run', () => {
  // Sixty characters alike, then each its own: a machine's template with a name filled in.
  const SAME = 'You classify the attachments of an archive and answer in JSON'.padEnd(RUN.alike, '.');
  const run = (n: number, every: number, over: object = {}, id = 'r', from = 0) => Array.from({ length: n }, (_, i) => one(`${id}${i}`, from + i * every, { opening: `${SAME} item ${i}`, ...over }));
  /** How the list folds: each thread's row, with how many it stands for. */
  const folded = async (list: Conversation[], over = {}) => { seed(list); const s = await sieve(over); return allRows(s.listSeq).filter((r) => !r.child).map((r) => (r.run ? `${r.id}×${r.swarm}` : r.id)); };

  test('three or more begun alike, each within thirty minutes of the one before, are one row', async () => {
    expect(await folded(run(2, 1))).toEqual(['r1', 'r0']);
    expect(await folded(run(3, 1))).toEqual(['r0×3']);
    expect(await folded(run(24, 30))).toEqual(['r0×24']);
    expect(await folded(run(3, 31))).toEqual(['r2', 'r1', 'r0']);
    // A gap ends one run and begins another; two on the far side of it are no run.
    expect(await folded([...run(4, 5), ...run(3, 5, {}, 'later', 60), ...run(2, 5, {}, 'last', 200)])).toEqual(['last1', 'last0', 'later0×3', 'r0×4']);
    // What was begun between them, by hand, stays its own row.
    expect(await folded([...run(3, 10), one('mine', 15)])).toEqual(['mine', 'r0×3']);
  });

  test('not another person\'s, another service, another project, words that part sooner, a sub-agent, or one that spawned some', async () => {
    const apart = async (over: object) => { const [a, b, c] = run(3, 1); return folded([a!, b!, { ...c!, ...over }]); };
    expect(await apart({})).toEqual(['r0×3']);
    expect(await apart({ harness: 'codex_cli' })).toHaveLength(3);
    expect(await apart({ workspace: '/w/other', name: 'other' })).toHaveLength(3);
    expect(await apart({ owner: 'bob' })).toHaveLength(3);
    // A machine gives each its own worktree of one project: they were launched together all the same.
    expect(await folded(run(3, 1).map((c, i) => ({ ...c, workspace: `/w/siftd/.claude/worktrees/wf_1-${i}` })))).toEqual(['r0×3']);
    expect(await apart({ stem: `${SAME.slice(0, RUN.alike - 1)}!` })).toHaveLength(3);
    expect(await apart({ stem: '' })).toHaveLength(3);
    const kid = { parent_id: 'r2', links: [{ kind: 'subagent', parent_id: 'r2' }] };
    expect(await folded([...run(3, 1), one('k', 5, kid)])).toEqual(['r2', 'r1', 'r0']);
  });

  test('it is a view of what is kept: a filter leaves the kept of it one row, however far apart, and two of it two rows', async () => {
    seed(run(12, 10));
    for (const id of ['r2', 'r6', 'r11']) setTags(id, ['x']);
    for (const id of ['r0', 'r11']) setTags(id, [...(id === 'r11' ? ['x'] : []), 'y']);
    const rows = async (stack: string) => allRows((await sieve({ stack })).listSeq).map((r) => [r.id, r.swarm, r.swarmOf, r.said]);
    expect(await rows('#x')).toEqual([['r2', 3, 12, '3 of a batch of 12 conversations, folded']]);
    expect(await rows('#y')).toEqual([['r11', 0, 0, ''], ['r0', 0, 0, '']]);
  });

  test('it folds as a swarm does, says its count and its sums, and stays folded when few are kept', async () => {
    seed([...run(4, 1), one('P', -500), one('K', -499, { parent_id: 'P', links: [{ kind: 'subagent', parent_id: 'P' }] })]);
    const s = await sieve(), rows = allRows(s.listSeq);
    expect([s.kept, s.gutter]).toEqual([6, true]);
    expect(rows.map((r) => [r.id, r.fold])).toEqual([['r0', 'closed'], ['P', 'open'], ['K', '']]);
    expect(rows[0]).toMatchObject({ swarm: 4, sum: true, tokens: '4.0k', cost: '$4.00', said: 'A batch of 4 conversations, folded' });
    const open = allRows((await sieve({ folds: '+r0' })).listSeq);
    expect(open.map((r) => [r.id, r.child, r.parentAt])).toEqual([['r0', false, -1], ['r1', true, 0], ['r2', true, 0], ['r3', true, 0], ['P', false, -1], ['K', true, 4]]);
    expect(open[1]).toMatchObject({ run: true, agent: '', said: '2 of 4 in this batch' });
  });
});

group('the reader\'s side list, and the way back', () => {
  test('it opens with the conversation the reading began with in the middle; its row in the pan is known, folded or not', async () => {
    const swarm = Array.from({ length: 5 }, (_, i) => one(`k${i}`, -4000 + i, { parent_id: 'c100', links: [{ kind: 'subagent', parent_id: 'c100' }] }));
    seed([...Array.from({ length: 400 }, (_, i) => one(`c${i}`, -i * 40)), ...swarm]);
    const s = await sieve({ openId: 'k3', began: 'k3' });
    expect(allRows(s.listSeq)[s.openRow]).toMatchObject({ id: 'k3', child: true });
    const mid = s.openTop + (s.geo.height - s.geo.ribbonH) / 2, row = (s.openRow + 0.5) * ROW.rail;
    expect(Math.abs(mid - row)).toBeLessThanOrEqual(1);
    // In the pan its swarm is folded, so the way back is to the swarm's own row.
    const pan = await sieve();
    expect(allRows(pan.listSeq)[s.panRow]!.id).toBe('c100');
    expect(s.panTop).toBe(s.panRow * ROW.dense);
    // Stepping on does not move the side list: it still stands where the reading began.
    expect((await sieve({ openId: 'c300', began: 'c20' })).openTop).toBe((await sieve({ openId: 'c20', began: 'c20' })).openTop);
  });

  test('a grain pressed in the field finds its row, or its folded thread\'s', async () => {
    seed([one('a', 0), one('P', -50), one('k', -49, { parent_id: 'P', links: [{ kind: 'subagent', parent_id: 'P' }] }), ...Array.from({ length: 20 }, (_, i) => one(`z${i}`, -100 - i * 40))]);
    const s = await sieve(), row = (id: string) => listRowWith([s.listSeq, id], none, none);
    expect([row('a'), row('P'), row('k'), row('z19'), row('nobody')]).toEqual([0, 1, 1, 21, -1]);
  });
});

/** The page's module over a list laid as the browser would lay it: each row at its top, in a box scrolled to `scrollTop`. */
group('the rows on the page', () => {
  // The module styles the page once, on its first hatch: a page that has its styles.
  const win = globalThis as { document?: unknown }, had = win.document;
  beforeAll(() => { win.document = { getElementById: () => ({}) }; });
  afterAll(() => { if (had === undefined) delete win.document; else win.document = had; });
  /** With `head`, the list's head: its height with its line, stuck to the top of the box or gone up with the rows. */
  const page = (scrollTop: number, head: 'sticky' | 'static' | '' = '') => {
    const names = { getBoundingClientRect: () => ({ bottom: 300 + LIST_HEAD + 1 - (head === 'static' ? box.scrollTop : 0) }) };
    const said = new Map<number, Record<string, string>>(), box = { scrollTop, style: {}, getBoundingClientRect: () => ({ top: 300 }), querySelector: (what: string) => (head !== '' && what === '[data-testid="list-names"]' ? names : null) };
    const element = { children: [] as object[], closest: () => box };
    let hovered = -1;
    const lay = (tops: Record<number, number>, over: { seq?: number; hand?: number } = {}) => {
      const at = Object.keys(tops).map(Number);
      element.children = at.map((i) => ({
        dataset: { at: String(i) }, matches: () => i === hovered,
        getAttribute: (k: string) => said.get(i)?.[k] ?? null, setAttribute: (k: string, v: string) => { said.set(i, { ...said.get(i), [k]: v }); },
        // A row is as tall as the way to the next: one that has its passage is a line taller itself.
        getBoundingClientRect: () => ({ top: 300 + tops[i]! - box.scrollTop, bottom: 300 + (tops[i + 1] ?? tops[i]! + 37) - box.scrollTop }),
      }));
      hatch({ hatch: 'places', element, data: { rows: '7822', hand: String(over.hand ?? -1), laid: [over.seq ?? 1, ...at.map((i) => tops[i])].join(' ') } });
    };
    return { box, said, lay, hover: (i: number) => { hovered = i; } };
  };
  const before = { 0: 0, 1: 37, 2: 74, 3: 111, 4: 148 }, after = { 0: 0, 1: 54, 2: 108, 3: 162, 4: 216 };
  const raf = globalThis.requestAnimationFrame;
  beforeAll(() => { globalThis.requestAnimationFrame = () => 0; });
  afterAll(() => { globalThis.requestAnimationFrame = raf; });

  test('a screen reader hears each mounted row\'s place in the whole list, not among the mounted', () => {
    const p = page(0);
    p.lay({ 4: 148, 1083: 40_071, 1084: 40_108 });
    expect([4, 1083, 1084].map((i) => [p.said.get(i)!['aria-posinset'], p.said.get(i)!['aria-setsize']])).toEqual([['5', '7822'], ['1084', '7822'], ['1085', '7822']]);
  });

  test('when passages make rows taller, the row under the hand stays where it is, even at the top of the list', () => {
    const grown = (scrollTop: number, set: (p: ReturnType<typeof page>) => number | void) => { const p = page(scrollTop); const hand = set(p) ?? -1; p.lay(before, { hand }); p.lay(after, { hand }); return p.box.scrollTop - scrollTop; };
    expect(grown(0, (p) => p.hover(3))).toBe(after[3] - before[3]);
    expect(grown(0, () => 2)).toBe(after[2] - before[2]);
    // Pointed at, before selected; with neither, the first in sight, which at the top is the first there is.
    expect(grown(0, (p) => { p.hover(3); return 1; })).toBe(after[3] - before[3]);
    expect(grown(50, () => {})).toBe(after[1] - before[1]);
    expect(grown(0, () => {})).toBe(0);
  });

  test('a row under the list\'s head is not in sight: the first below it is the one that stays', () => {
    // The rows begin under the head, so each stands 28 px lower than its own top.
    const below = (tops: Record<number, number>) => Object.fromEntries(Object.entries(tops).map(([i, y]) => [i, y + LIST_HEAD]));
    const moved = (scrollTop: number, head: 'sticky' | 'static') => { const p = page(scrollTop, head); p.lay(below(before)); p.lay(below(after)); return p.box.scrollTop - scrollTop; };
    // Scrolled by two rows and all but a px of the third, the head covers the third; its own passage does not put it in sight.
    expect(moved(74 + 36, 'sticky')).toBe(after[3] - before[3]);
    expect(moved(74, 'sticky')).toBe(after[2] - before[2]);
    expect(moved(55, 'sticky')).toBe(after[1] - before[1]);
    expect(moved(0, 'sticky')).toBe(0);
    // In a narrow window the head goes up with the rows and covers none.
    expect(moved(74 + 36, 'static')).toBe(after[2] - before[2]);
  });

  test('another list, or rows only scrolled in, moves nothing', () => {
    const p = page(0);
    p.hover(3);
    p.lay(before);
    p.lay(after, { seq: 2 });
    p.lay({ 3: 162, 4: 216, 5: 253 }, { seq: 2 });
    expect(p.box.scrollTop).toBe(0);
  });
});
