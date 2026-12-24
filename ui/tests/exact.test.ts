// A line keeps exactly what it counts. Whatever on the page names one thing and counts it writes the filter that asks
// for that name to the letter (`exactly`, lib/filter.ts); what a person types is part of a name. The lines are
// enumerated: one that is new belongs here.
import { afterEach, expect, test } from 'bun:test';
import { assay } from '../lib/assay';
import { projectsAmong, seedCorpus, splitStack, type Conversation } from '../lib/corpus';
import { ASIDE_TAGS, asksAside, exactly, NAMING, parseFilter, passes, splitDraft, type Naming } from '../lib/filter';
import { hintsFor, sharesOf } from '../lib/sift';
import { conv } from './fixtures';
import { NOW, sieve } from './field-kit';

afterEach(() => { seedCorpus(null); });

/** Names that are part of one another, that differ in a capital alone, and that hold what a token, an address or a draft reads as its own. */
const NAMES = ['opus', 'opus-5', 'claude-opus-5', 'claude-opus-5-5', 'Opus', 'OPUS-5', 'a|b', 'a', 'b', 'a%7Cb', '100%', '%', '=a', '==', '=', 'in:a', '#a', '*', 'git', 'vcs', 'two words', ' two words', 'two words ', 'two\nlines', '"quoted"', "it's", '-a', 'code/siftd', '/', 'docs/', '日本', 'é', 'e\u0301', '\u2028'];

let seed = 1;
const roll = (n: number) => { seed = (seed * 1103515245 + 12345) % 2147483648; return Math.floor((seed / 2147483648) * n); };
const one = () => NAMES[roll(NAMES.length)]!;
const some = () => [...new Set(Array.from({ length: roll(4) }, one))];
const tally = () => Object.fromEntries(some().map((name) => [name, 1 + roll(3)]));
const listOf = (n: number): Conversation[] => Array.from({ length: n }, (_, i) => conv({
  id: `x${i}`, at: NOW - i * 60_000, name: one(), workspace: roll(8) === 0 ? '/home/ada/docs' : `/w/${roll(5)}/docs`, model: one(), vendor: roll(3) === 0 ? 'unknown' : one(), harness: one(), tags: some(),
  tools: tally(), toolErrors: tally(), toolTags: Object.fromEntries(some().map((name) => [`shell:${name}`, 1])), branch: roll(4) === 0 ? '' : one(),
  owner: roll(4) === 0 ? '' : one(),
  ...(roll(2) === 0 ? { kin: 'subagent' as const, agent: roll(4) === 0 ? '' : one() } : {}),
}));
const keptBy = (token: string, list: readonly Conversation[]) => { const spec = parseFilter(token); return list.filter((c) => passes(spec, c, NOW, 'UTC', null)).map((c) => c.id); };

/** What each kind of name is counted by, as a line that lists them would. */
const HELD: Record<Naming, (c: Conversation) => readonly string[]> = {
  ws: (c) => [c.name], via: (c) => [c.harness], by: (c) => [c.vendor], model: (c) => [c.model], tag: (c) => c.tags,
  tool: (c) => Object.keys(c.tools), failed: (c) => Object.keys(c.toolErrors), shell: (c) => Object.keys(c.toolTags).map((tag) => tag.slice(6)),
  branch: (c) => (c.branch === '' ? [] : [c.branch]), agent: (c) => (c.kin === 'subagent' && c.agent !== '' ? [c.agent] : []),
  who: (c) => (c.owner === '' ? [] : [c.owner]),
};

test('the filter of any name of any kind keeps exactly those that have it, also as it comes back from an address or a draft', () => {
  expect(Object.keys(HELD).sort()).toEqual([...new Set(Object.values(NAMING))].sort());
  for (let k = 0; k < 40; k++) {
    const list = listOf(30);
    for (const [kind, of] of Object.entries(HELD) as [Naming, (c: Conversation) => readonly string[]][]) for (const name of new Set(list.flatMap(of))) {
      const token = exactly(kind, name), counted = list.filter((c) => of(c).includes(name)).map((c) => c.id);
      const says = [kind, name];
      expect([...says, keptBy(token, list)]).toEqual([...says, counted]);
      expect([...says, keptBy(`-${token}`, list)]).toEqual([...says, list.filter((c) => !of(c).includes(name)).map((c) => c.id)]);
      // Among others in an address, and by the letters a person would write.
      expect([...says, splitStack(new URLSearchParams(`m=${encodeURIComponent(`7d|${token}|-is:live`)}`).get('m')!)]).toEqual([...says, ['7d', token, '-is:live']]);
      if (!name.includes('"') && !/[\n\u2028]/.test(name)) expect([...says, splitDraft(`7d ${kind}:="${token.slice(kind.length + 2)}" -is:live`)]).toEqual([...says, ['7d', token, '-is:live']]);
    }
  }
  expect(exactly('tag', '')).toBe('');
});

test('an address keeps what it kept as the archive grows: nothing of another name comes in', () => {
  const before = [conv({ id: 'a', name: 'siftd', model: 'claude-opus-5' })], after = [...before, conv({ id: 'b', name: 'siftd-rust', model: 'claude-opus-5-5' }), conv({ id: 'c', name: 'Siftd', model: 'Claude-Opus-5' })];
  for (const token of [exactly('ws', 'siftd'), exactly('model', 'claude-opus-5')]) expect([token, keptBy(token, before), keptBy(token, after)]).toEqual([token, ['a'], ['a']]);
  // What is typed is still part of a name.
  expect([keptBy('in:siftd', after), keptBy('model:opus', after), keptBy('in:=siftd', after)]).toEqual([['a', 'b', 'c'], ['a', 'b', 'c'], ['a']]);
});

/** Every line on the page that names something and counts it: its token, and how many it says. */
type Line = [token: string, count: number];
const LINES: Record<string, (list: Conversation[], stack: string) => Promise<Line[]>> = {
  "the pan's shares": async (_, stack) => { const s = await sieve({ stack }); return [...s.via, ...s.by].map((x) => [x.token, x.count]); },
  "the atlas's labs": async (list) => sharesOf(list, 'by', new Set()).map((x) => [x.token, x.count]),
  'the columns by where, via and by': async (_, stack) => (await Promise.all(['ws', 'via', 'by'].map((arrange) => sieve({ stack, arrange, width: 2560 })))).flatMap((s) => s.bins.map((b): Line => [b.token === '+new' ? '' : b.token, b.kept])),
  "the assay's names": async (_, stack) => {
    const a = await assay([stack, '', 'count', 1440, 0, NOW] as Parameters<typeof assay>[0]);
    return [...a.projects, ...a.models, ...a.harnesses, ...a.tags, ...a.labs].map((x): Line => [x.token, Number(x.count.replaceAll(',', ''))]);
  },
  'the suggestions': async (list) => Object.keys(NAMING).flatMap((p) => ['', 'a', 'o', 'do', 'opus-5'].flatMap((typed) => hintsFor(`${p}${p === '#' ? '' : ':'}${typed}`, list).map((h): Line => [h.token, h.count]))),
};

test.each(Object.entries(LINES))('%s keep, each, exactly what it counts', async (_, lines) => {
  let pressed = 0;
  for (let k = 0; k < 12; k++) for (const stack of ['', '-tag:=opus']) {
    const all = listOf(40), list = stack === '' ? all : all.filter((c) => !c.tags.includes('opus'));
    seedCorpus(all);
    for (const [token, count] of await lines(list, stack)) {
      if (token === '') continue;
      pressed++;
      expect([stack, token, keptBy(token, list).length]).toEqual([stack, token, count]);
    }
  }
  expect(pressed).toBeGreaterThan(60);
});

test('a tag asked for to the letter asks for those set aside only where it is one of theirs', () => {
  const asks = (tag: string) => asksAside(parseFilter(exactly('tag', tag)));
  expect(ASIDE_TAGS.map((tag) => [asks(tag), asks(tag.slice(6)), asks('siftd:')])).toEqual(ASIDE_TAGS.map(() => [true, false, false]));
});

test('a project and a folder of one name are two suggestions, and each keeps what it says', () => {
  const list = [conv({ id: 'a', name: 'docs', workspace: '/w/docs' }), conv({ id: 'b', name: 'siftd', workspace: '/w/siftd/docs' }), conv({ id: 'c', name: 'siftd', workspace: '/w/siftd/.claude/worktrees/docs' }), conv({ id: 'd', name: 'lab', workspace: '/w/lab' })];
  expect(hintsFor('in:doc', list).map((h) => [h.token, h.value, h.count])).toEqual([['ws:docs/', 'docs/', 3], ['ws:=docs', 'docs', 1]]);
  expect([keptBy('ws:docs/', list), keptBy('ws:=docs', list)]).toEqual([['a', 'b', 'c'], ['a']]);
  expect(projectsAmong(list)).toBe(3);
});

test('a plate reads as the name, and its tip says whether others like it answer', async () => {
  seedCorpus(listOf(3));
  const plate = async (stack: string) => (await sieve({ stack })).filters.filter((m) => !m.slot).map((m) => [m.kind, m.value, m.asks, m.mark]);
  expect(await plate('ws:=Obsidian|in:siftd|-model:=claude-opus-5|via:=codex_cli|by:=anthropic|tag:=a%7Cb|shell:vcs|7d')).toEqual([
    ['in', 'Obsidian', 'The project Obsidian, and no other', ''], ['in', 'siftd', 'Any project with siftd in its name', ''],
    ['not model', 'claude-opus-5', 'The model claude-opus-5, and no other', ''], ['via', 'Codex CLI', 'The harness Codex CLI, and no other', 'codex_cli'], ['by', 'Anthropic', 'The lab Anthropic, and no other', 'anthropic'],
    ['tag', 'a|b', 'The tag a|b, and no other', ''], ['shell', 'vcs', 'The kind of command vcs, and no other', ''], ['within', '7 days', '7d', ''],
  ]);
});

test('a whole name nobody has yet holds nothing back while it is typed, and all once it stands', async () => {
  seedCorpus([conv({ id: 'a', name: 'siftd' }), conv({ id: 'b', name: 'lab' })]);
  const kept = async (stack: string, draft: string) => (await sieve({ stack, draft })).kept;
  expect([await kept('', 'in:=si'), await kept('', 'in:=siftd'), await kept('in:=si', '')]).toEqual([2, 1, 0]);
  // With no name after it, it is as unfinished as `in:`.
  for (const begun of ['in:', 'in:=']) expect(parseFilter(begun)).toEqual({ negate: false, kind: 'text', value: begun, odd: true });
});
