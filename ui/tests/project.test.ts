import { expect, test } from 'bun:test';
import { makeProject, type Deps } from '../lib/project';
import { addressOf } from '../lib/folders';
import { corpusNow, pourNews, renewCorpus, seedCorpus } from '../lib/corpus';
import { configure, Refusal } from '../lib/http';
import { encodeRows } from '../tools/columns';
import { conv, wireRow } from './fixtures';

const SIFTD = 'git@github.com:ada/siftd.git';
// Newest first, as the list is.
const ALL = [
  conv({ id: 'a', workspace: '/w/siftd', name: 'siftd', remote: SIFTD }), conv({ id: 'a1', workspace: '/w/siftd', name: 'siftd', remote: SIFTD, parent: 'a', kin: 'subagent' }),
  conv({ id: 'a2', workspace: '/w/siftd', name: 'siftd', remote: SIFTD, parent: 'a1', kin: 'subagent' }), conv({ id: 'f', workspace: '/w/siftd', name: 'siftd', remote: SIFTD, parent: 'a', kin: 'fork' }),
  // The fork's own agent goes with the fork.
  conv({ id: 'f1', workspace: '', name: '', parent: 'f', kin: 'subagent' }),
  conv({ id: 'tree', workspace: '/w/.worktrees/siftd/x', name: 'siftd', remote: 'https://github.com/ada/siftd' }),
  conv({ id: 'n', workspace: '/home/ada/.config', name: '' }), conv({ id: 'n2', workspace: '/home/ada/.config/nvim', name: 'nvim' }), conv({ id: 'n3', workspace: '/home/ada/.config/fish', name: 'dots' }),
  conv({ id: 'n4', workspace: '/home/ada/.configure', name: 'configure' }), conv({ id: 'b', workspace: '/home/ada/.config', name: 'home', owner: 'bob' }),
  conv({ id: 'none', workspace: '', name: '' }), conv({ id: 'last', workspace: '/w/siftd-tools', name: 'siftd-tools' }), conv({ id: 'mine', workspace: '/w/mysiftd', name: 'mysiftd' }),
];
const REPOSITORY = { project: 'siftd', project_by: 'repository', project_from: { folder: '/w/siftd' } };

function setup(answers: Record<string, unknown> = {}, reply: unknown = { moved: 1 }) {
  const posts: [string, unknown][] = [], renewed: string[] = [];
  const deps: Deps = {
    postJson: async <T>(path: string, body: unknown) => { posts.push([path, body]); if (reply instanceof Error) throw reply; return reply as T; },
    findConversation: async (id) => ALL.find((c) => c.id === id), all: () => ALL,
    read: async (id) => answers[id] ?? { project: ALL.find((c) => c.id === id)?.name || null, project_by: null },
    renew: async (id) => { renewed.push(id); },
  };
  const made = makeProject(deps);
  return { at: async (id: string, draft = '', signed = false) => made.projectAt([id, 1, draft, signed]), say: async (id: string, name: string, about = 'it') => made.sayProject([id, 1, name, about]), posts, renewed };
}

test('a git remote is one address, whichever way it is written, and a path is none', () => {
  for (const remote of ['git@github.com:ada/siftd.git', 'ssh://git@github.com:22/ada/siftd', 'https://token@GitHub.com/Ada/siftd/', 'github.com/ada/siftd', 'https://github.com/ada/siftd.git'])
    expect(addressOf(remote)).toBe('github.com/ada/siftd');
  for (const remote of ['', '/srv/siftd.git', '../siftd', '~/siftd', 'file:///srv/siftd']) expect(addressOf(remote)).toBe('');
});

test('where it is, by what that is known, and what goes with it', async () => {
  const { at } = setup({ a: REPOSITORY });
  expect(await at('a')).toMatchObject({ id: 'a', ask: 1, project: 'siftd', known: 'By the repository it ran in.', back: '', agents: 2, fresh: false });
  expect(await at('n')).toMatchObject({ project: '', known: 'In no project that siftd knows of.', agents: 0 });
});

test('the place is its repository, with every other checkout of it; else its folder with those below it, and none beside it', async () => {
  const { at } = setup({ a: REPOSITORY });
  expect(await at('a')).toMatchObject({ place: 'github.com/ada/siftd', ran: 5, away: 0 });
  expect(await at('n')).toMatchObject({ place: '/home/ada/.config', ran: 3, away: 2, others: '2 other projects' });
  expect(await at('n2')).toMatchObject({ place: '/home/ada/.config/nvim', ran: 1, away: 0 });
  expect(await at('none')).toMatchObject({ place: '', ran: 0 });
});

test('what somebody else ran there is no part of it, and where nobody signs in nothing is said of their places', async () => {
  const { at } = setup();
  expect(await at('b', '', true)).toMatchObject({ place: '/home/ada/.config', ran: 1, away: 0 });
  expect(await at('b')).toMatchObject({ place: '', ran: 0 });
});

test('a rule is of the place it names, and is what one takes back; of an agent\'s that is said of its sender nothing is', async () => {
  const { at } = setup({
    a: { project: 'work', project_by: 'said' }, a1: { project: 'work', project_by: 'said', project_from: { conversation: 'a' } },
    n2: { project: 'dots', project_by: 'place', project_from: { folder: '/home/ada/.config' } }, tree: { project: 'work', project_by: 'place', project_from: { repository: 'github.com/ada' } },
  });
  expect(await at('a')).toMatchObject({ back: 'it', away: 5, others: 'siftd' });
  expect(await at('a1')).toMatchObject({ back: '', known: 'Somebody said so of the conversation that sent it.' });
  expect(await at('n2')).toMatchObject({ back: 'place', place: '/home/ada/.config', ran: 3 });
  expect(await at('tree')).toMatchObject({ back: 'place', place: 'github.com/ada', ran: 5 });
});

test('it offers the projects last worked in, then those that begin as what is typed, then those that have it in them', async () => {
  const { at } = setup({ a: REPOSITORY });
  expect((await at('a')).names).toEqual(['nvim', 'dots', 'configure', 'home', 'siftd-tools']);
  expect((await at('n', 'sif')).names).toEqual(['siftd', 'siftd-tools', 'mysiftd']);
  expect(await at('n', ' Siftd ')).toMatchObject({ names: ['siftd', 'siftd-tools', 'mysiftd'], fresh: true });
  expect(await at('n', 'siftd')).toMatchObject({ names: ['siftd-tools', 'mysiftd'], fresh: false });
});

test('said of it, or of all that ran where it did; and everything read before is read again', async () => {
  const { say, posts, renewed } = setup({ a: REPOSITORY });
  await say('a', ' home '); await say('a', 'home', 'place'); await say('n', 'dots', 'place'); await say('n', '', 'place'); await say('n', '');
  expect(posts).toEqual([
    ['/api/v1/projects/conversations', { conversations: ['a'], project: 'home' }], ['/api/v1/projects/places', { repository: 'github.com/ada/siftd', project: 'home' }],
    ['/api/v1/projects/places', { folder: '/home/ada/.config', project: 'dots' }], ['/api/v1/projects/places', { folder: '/home/ada/.config', project: null }],
    ['/api/v1/projects/conversations', { conversations: ['n'], project: null }],
  ]);
  expect(renewed).toEqual(['a', 'a', 'n', 'n', 'n']);
  expect((await say('none', 'dots', 'place')).error).toBe('Nothing was said: siftd does not know where it ran.');
  expect(posts).toHaveLength(5);
});

test('what is so now is told, with how many moved and where this one is', async () => {
  const told = async (id: string, name: string, about: string, moved: number, now: string | null) => (await setup({ [id]: { project: now } }, { moved }).say(id, name, about)).said;
  expect(await told('a', 'home', 'it', 1, 'home')).toBe('It is in home now.');
  expect(await told('a', 'home', 'it', 3, 'home')).toBe('It is in home now, and 2 others moved with it.');
  expect(await told('a', 'siftd', 'it', 0, 'siftd')).toBe('It is in siftd, as you say.');
  expect(await told('n', 'dots', 'place', 1439, 'dots')).toBe('1,439 conversations moved to dots. What runs there later goes to dots too.');
  expect(await told('n', 'dots', 'place', 0, 'home')).toBe('None had to move. This one stays in home. What runs there later goes to dots too.');
  expect(await told('n', '', 'place', 4, null)).toBe('Taken back. It is in no project now, and 3 others moved with it.');
});

test('why nothing was said, in siftd\'s words where it has any', async () => {
  const told = async (e: Error) => { const { say, renewed } = setup({}, e), said = await say('a', 'x'); expect([said.said, renewed]).toEqual(['', []]); return said.error; };
  expect(await told(new Refusal("not a project's name: 'a b '", 400))).toBe("Nothing was said: not a project's name: 'a b '");
  expect(await told(new Refusal('only its owner may say it', 403))).toBe('Nothing was said. siftd refused it: only its owner may say it');
  expect(await told(new Refusal('gone', 404))).toBe('siftd no longer has it.');
  expect(await told(new Error('timed out'))).toBe('siftd has not answered, so it may have been said or not. Load the page again to see.');
});

test('the list is read anew after it, though one was on its way that says what held before', async () => {
  const real = globalThis.fetch; configure('http://siftd.test'); seedCorpus([conv({ id: 'a', name: 'old' })]);
  const held: (() => void)[] = []; let asks = 0;
  globalThis.fetch = (async () => { const n = ++asks; if (n === 1) await new Promise<void>((go) => { held.push(go); }); return new Response(encodeRows([wireRow({ project: n === 1 ? 'old' : 'new' })]), { headers: { etag: `"${n}"` } }); }) as unknown as typeof fetch;
  try {
    const news = pourNews();
    const again = renewCorpus(); while (held.length === 0) await Bun.sleep(1); held[0]!();
    await again; await news;
    expect([asks, corpusNow()!.map((c) => c.name)]).toEqual([2, ['new']]);
  } finally { globalThis.fetch = real; configure(''); seedCorpus(null); }
});
