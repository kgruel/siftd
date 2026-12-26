// Set aside: what siftd tagged as noise is out of the list and the picture until it is asked for, and is always
// counted. It is the filter `-is:aside`, which stands unwritten (lib/filter.ts).
import { readFileSync } from 'node:fs';
import { afterEach, beforeEach, describe as group, expect, test } from 'bun:test';
import { seedCorpus, SET_ASIDE, sifted, toConversation, type Conversation } from '../lib/corpus';
import { configure } from '../lib/http';
import { allRows, toRow } from '../lib/list';
import { makeBoard } from '../lib/board';
import { makeLive } from '../lib/live';
import { ASIDE_SAID, ASIDE_TAGS, tagSaid, parseFilter, taggedAside } from '../lib/filter';
import { hintsFor } from '../lib/sift';
import { targetsFor } from '../lib/field/store';
import { conv } from './fixtures';
import { DAY, NOW, sieve } from './field-kit';

const WARM = 'siftd:warmup', GUESS = 'siftd:suggestion', UNANSWERED = 'siftd:unanswered';
/** Six: two to see, one of each kind set aside, and one that is only tagged by a person. */
const six = (): Conversation[] => [
  conv({ id: 'a', name: 'siftd', at: NOW - DAY }), conv({ id: 'w1', name: 'siftd', at: NOW - 2 * DAY, tags: [WARM] }),
  conv({ id: 'b', name: 'lab', at: NOW - 3 * DAY, tags: ['warmup-notes'] }), conv({ id: 'w2', name: 'lab', at: NOW - 4 * DAY, tags: ['review', GUESS] }),
  conv({ id: 'u', name: 'lab', at: NOW - 5 * DAY, tags: [UNANSWERED] }), conv({ id: 'c', name: 'lab', at: NOW - 40 * DAY }),
];
const ids = (cs: readonly Conversation[]) => cs.map((c) => c.id).join(' ');
const look = async (stack: string, draft = '') => { const s = await sieve({ stack, draft }); return { ...s, ids: allRows(s.listSeq).map((r) => r.id).join(' ') }; };

beforeEach(() => { configure('http://siftd.test'); seedCorpus(six()); });
afterEach(() => { seedCorpus(null); });

test('they are out of the list and the picture, and counted: all is what is kept, held back and set aside', async () => {
  const s = await look('');
  expect([s.ids, s.kept, s.total, s.aside, s.asideAll]).toEqual(['a b c', 3, 6, 3, 3]);
  const t = targetsFor(s.fieldSeq)!;
  expect([t.kept, [...t.a].filter((a) => a > 0).length]).toEqual([3, 3]);
  const sifting = await look('in:lab|7d');
  expect([sifting.ids, sifting.filters.filter((m) => !m.slot).map((m) => m.held), sifting.aside, sifting.asideAll]).toEqual(['b', [1, 1], 2, 3]);
  expect(sifting.total).toBe(sifting.kept + 2 + sifting.asideAll);
});

test('a filter that asks for them has them: is:aside those alone, and no others; a tag of theirs with whoever answers to it', async () => {
  for (const [stack, kept] of [['is:aside', 'w1 w2 u'], ['is:set aside', 'w1 w2 u'], ['in:lab|is:aside', 'w2 u'], [`tag:${WARM}`, 'w1'], [`tag:${GUESS}`, 'w2'], [`tag:${UNANSWERED}`, 'u'], ['#warmup', 'w1 b'], ['tag:siftd:', 'w1 w2 u']] as const) {
    const s = await look(stack);
    expect([stack, s.ids, s.aside, s.asideAll]).toEqual([stack, kept, 0, 3]);
  }
  // Not one that asks for the rest, nor for a tag that is not theirs.
  for (const [stack, kept, aside] of [['-is:aside', 'a b c', 0], [`-tag:${WARM}`, 'a b c', 2], ['tag:review', '', 1]] as const) {
    const s = await look(stack);
    expect([stack, s.ids, s.aside]).toEqual([stack, kept, aside]);
  }
});

test('what is written asks too, before it is added', async () => {
  const s = await look('', 'is:aside');
  expect([s.kept, s.aside]).toEqual([3, 0]);
  expect((await sifted('in:lab', 'is:aside', NOW, 'UTC')).kept.map((c) => c.id)).toEqual(['w2', 'u']);
});

test('one set aside is in no bay, whichever filter would have held it', async () => {
  const s = await sifted('in:lab', '', NOW, 'UTC');
  expect(s.all.map((c, i) => [c.id, s.band[i]])).toEqual([['a', 0], ['w1', SET_ASIDE], ['b', 1], ['w2', SET_ASIDE], ['u', SET_ASIDE], ['c', 1]]);
  expect(ids(s.aside)).toBe('w2 u');
  // Nor would it land in one, nor start a column, were the filter removed.
  for (const arrange of ['when', 'plate', 'ws']) {
    const drawn = await sieve({ stack: 'in:lab', arrange }), t = targetsFor(drawn.fieldSeq)!;
    expect([arrange, t.bays.map((b) => b.held), [...t.bay], [...t.route].map((r) => r >= 0)]).toEqual([arrange, [1], [0, -1, -1, -1, -1, -1], [false, false, false, false, false, false]]);
    expect(drawn.bins.find((b) => b.token === '+new')?.total ?? 1).toBe(1);
  }
});

test('a suggestion counts what a press would keep: none set aside, but for one that asks for them', () => {
  const all = six(), n = (draft: string) => Object.fromEntries(hintsFor(draft, all, undefined, 'UTC', (i) => !all[i]!.tags.some((t) => ASIDE_TAGS.includes(t)), (i) => all[i]!.tags.some((t) => ASIDE_TAGS.includes(t))).map((h) => [h.token, h.count]));
  expect(n('in:')).toEqual({ 'ws:=lab': 2, 'ws:=siftd': 1 });
  expect(n('is:')).toEqual({ 'is:aside': 3 });
  expect(n('tag:warm')).toEqual({ [`tag:=${WARM}`]: 1, 'tag:=warmup-notes': 1 });
  expect(n('tag:rev')).toEqual({});
});

group('in a swarm', () => {
  const child = (id: string, tags: string[], k: number) => conv({ id, parent: 'p', kin: 'subagent', tags, at: NOW - k * 1000 });
  test('one set aside is not kept, and the count of the whole swarm says there is one more', async () => {
    seedCorpus([child('k1', [], 1), child('k2', [WARM], 2), conv({ id: 'p', at: NOW - 3000 })]);
    const [head] = allRows((await sieve({ stack: '' })).listSeq);
    expect([head!.id, head!.swarm, head!.swarmOf, head!.said]).toEqual(['p', 1, 2, '1 of 2 sub-agents, unfolded']);
  });
  test('a parent set aside heads its kept ones, dim and uncounted, and says why', async () => {
    seedCorpus([child('k1', [], 1), conv({ id: 'p', at: NOW - 3000, tags: [UNANSWERED] })]);
    const s = await sieve({ stack: '' }), [head, kid] = allRows(s.listSeq);
    expect([s.kept, head!.ghost, head!.said, kid!.child]).toEqual([1, 'set aside', 'Set aside; 1 sub-agent kept', true]);
  });
});

test('one that is open says so, however it was come to; one that is kept, or only held back, does not', async () => {
  const at = async (openId: string, stack: string) => { const s = await sieve({ stack, open: openId }); return [s.openAt >= 0, s.openAside]; };
  expect([await at('w1', ''), await at('w1', 'is:aside'), await at('a', ''), await at('a', 'in:lab')]).toEqual([[false, true], [true, false], [true, false], [false, false]]);
});

test('a running one is never set aside: the board says which of them are tagged so, and that is a new question when it changes', async () => {
  const tagged = conv({ id: 'w1', tags: [WARM] }), known = new Map([['a', conv({ id: 'a' })], ['w1', conv({ id: 'w1' })]]), wire = (id: string) => ({ id, rev: '1', state: 'working', harness: 'claude_code', turns: 1, updated_at: new Date(NOW).toISOString() });
  let sessions = [wire('w1'), wire('a')];
  const getJson = async () => ({ live: true, sessions });
  const live = makeLive({ board: makeBoard(getJson), getJson, findConversation: async () => undefined, conversationNow: (id: string) => known.get(id), sifted } as never);
  const board = async () => (await live.lane(['', 'UTC', NOW, 'visible', ''], {} as never, {} as never)) as { marks: string; spared: string };
  expect(await board()).toMatchObject({ marks: 'a w1', spared: '' });
  // The archive has it now, and siftd tagged it: the board itself did not change.
  known.set('w1', tagged);
  expect(await board()).toMatchObject({ marks: 'a w1', spared: 'w1' });
  sessions = [wire('a')];
  expect(await board()).toMatchObject({ marks: 'a', spared: '' });
  // And the filter itself: one that runs passes it.
  const { passes } = await import('../lib/filter');
  expect([passes(parseFilter('-is:aside'), tagged, NOW, 'UTC', new Set(['w1'])), passes(parseFilter('-is:aside'), tagged, NOW, 'UTC', new Set())]).toEqual([true, false]);
});

test('they are the kinds of noise siftd tags, every one, and each is named to who asks what is set aside', () => {
  const rules = readFileSync(new URL('../../src/siftd/index/_rules.py', import.meta.url), 'utf8');
  const written = new Set([...rules.matchAll(/"(siftd:[a-z-]+)"/g)].map(([, tag]) => tag!));
  expect([...ASIDE_TAGS, 'siftd:derivative'].sort()).toEqual([...written].sort());
  // Each is said in words of its own, not by its code name cut short, which is what one without words falls back to.
  for (const tag of written) expect([tag, tagSaid(tag).includes('siftd:'), tagSaid(tag) === tag.slice(6)]).toEqual([tag, false, false]);
  expect(ASIDE_SAID.split(/, (?:and )?/)).toHaveLength(ASIDE_TAGS.length);
  const row = (tags: string[]) => toConversation({ id: 'x', workspace: '/w/a', model: 'm', harness: 'h', started_at: '2026-11-20T10:00:00Z', prompts: 1, tokens: 1, cost: null, tags });
  expect(ASIDE_TAGS.map((tag) => taggedAside(row(['review', tag])))).toEqual(ASIDE_TAGS.map(() => true));
});

test('a row says siftd\'s own tags in words and a person\'s as they are', () => {
  const row = (tags: string[]) => toRow(toConversation({ id: 'x', workspace: '/w/a', model: 'm', harness: 'h', started_at: '2026-11-20T10:00:00Z', prompts: 1, tokens: 1, cost: null, tags }), NOW, 'UTC');
  const said = ({ tags, own }: ReturnType<typeof row>) => [tags, own];
  expect(said(row(['review', 'siftd:derivative', 'keep']))).toEqual([['review', 'keep'], 'searched siftd']);
  expect(said(row([GUESS, 'siftd:derivative']))).toEqual([[], 'guess at your next prompt, searched siftd']);
  expect(said(row([]))).toEqual([[], '']);
});
