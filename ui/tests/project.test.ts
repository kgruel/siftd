import { expect, test } from 'bun:test';
import { makeProject, type Deps } from '../lib/project';
import { corpusNow, pourNews, renewCorpus, seedCorpus } from '../lib/corpus';
import { configure, Refusal } from '../lib/http';
import { encodeRows } from '../tools/columns';
import { conv, wireRow } from './fixtures';

// Newest first, as the list is. A row's remote is its folder's now: nothing here goes by it.
const ALL = [
  conv({ id: 'a', workspace: '/w/siftd', name: 'siftd', remote: 'git@github.com:ada/other.git' }), conv({ id: 'a1', workspace: '/w/siftd', name: 'siftd', parent: 'a', kin: 'subagent' }),
  conv({ id: 'a2', workspace: '/w/siftd', name: 'siftd', parent: 'a1', kin: 'subagent' }), conv({ id: 'f', workspace: '/w/siftd', name: 'siftd', parent: 'a', kin: 'fork' }),
  // The fork's own agent goes with the fork.
  conv({ id: 'f1', workspace: '', name: '', parent: 'f', kin: 'subagent' }),
  conv({ id: 'n', workspace: '/home/ada/.config', name: '' }), conv({ id: 'n2', workspace: '/home/ada/.config/nvim', name: 'nvim' }), conv({ id: 'n3', workspace: '/home/ada/.config/fish', name: 'dots' }),
  conv({ id: 'n4', workspace: '/home/ada/.configure', name: 'configure' }), conv({ id: 'b', workspace: '/home/ada/.config', name: 'home', owner: 'bob' }),
  conv({ id: 'last', workspace: '/w/siftd-tools', name: 'siftd-tools' }), conv({ id: 'mine', workspace: '/w/mysiftd', name: 'mysiftd' }),
];
const REPOSITORY = { project: 'siftd', project_by: 'repository', project_from: { folder: '/w/siftd' }, ran_in: { folder: '/w/siftd', repository: 'github.com/ada/siftd' } };

function setup(answers: Record<string, unknown> = {}, reply: unknown = { moved: 1 }) {
  const posts: [string, unknown][] = [], renewed: string[] = [];
  const deps: Deps = {
    postJson: async <T>(path: string, body: unknown) => { posts.push([path, body]); if (reply instanceof Error) throw reply; return reply as T; },
    all: () => ALL,
    read: async (id) => { const c = ALL.find((x) => x.id === id); return answers[id] ?? { project: c?.name || null, project_by: null, ran_in: { folder: c?.workspace || null, repository: null }, ...(c?.owner ? { owner: c.owner } : {}) }; },
    renew: async (id) => { renewed.push(id); },
  };
  const made = makeProject(deps), at = async (id: string, draft = '', signed = false) => made.projectAt([id, 1, draft, signed]);
  return {
    at, posts, renewed,
    goes: async (id: string) => { return made.projectGoes([id, 1, (await at(id)).place]); },
    // As the view does: of the place it shows.
    say: async (id: string, name: string, about = 'it') => made.sayProject([id, 1, name, about, (await at(id)).place]),
  };
}

test('where it is, by what that is known, and what goes with it', async () => {
  const { at } = setup({ a: REPOSITORY });
  expect(await at('a')).toMatchObject({ id: 'a', ask: 1, project: 'siftd', known: 'By the repository it ran in.', back: '', agents: 2, fresh: false });
  expect(await at('n')).toMatchObject({ project: '', known: 'In no project that siftd knows of.', agents: 0 });
});

test('the place is the repository it ran in itself, whatever its folder is of now; else its folder', async () => {
  const { at } = setup({ a: REPOSITORY, a1: { ...REPOSITORY, ran_in: { folder: '/w/siftd', repository: 'example.com' } }, a2: { project: null } });
  expect((await at('a')).place).toBe('github.com/ada/siftd');
  expect((await at('n')).place).toBe('/home/ada/.config');
  // A host alone is no repository's address: a rule for it would take all that is there.
  expect((await at('a1')).place).toBe('/w/siftd');
  expect([(await at('a2')).place, (await at('f1')).place]).toEqual(['', '']);
});

test('where nobody signs in nothing is said of the places of one that somebody is recorded for', async () => {
  const { at } = setup();
  expect([(await at('b', '', true)).place, (await at('b')).place]).toEqual(['/home/ada/.config', '']);
});

test('a rule is of the place it names, and is what one takes back; of an agent\'s that is said of its sender nothing is', async () => {
  const { at } = setup({
    a: { ...REPOSITORY, project: 'work', project_by: 'said', project_from: undefined }, a1: { project: 'work', project_by: 'said', project_from: { conversation: 'a' } },
    n2: { project: 'dots', project_by: 'place', project_from: { folder: '/home/ada/.config' }, ran_in: { folder: '/home/ada/.config/nvim', repository: 'git.test/me/nvim' } },
    n3: { ...REPOSITORY, project: 'work', project_by: 'place', project_from: { repository: 'github.com' } },
  });
  expect(await at('a')).toMatchObject({ back: 'it', place: 'github.com/ada/siftd' });
  expect(await at('a1')).toMatchObject({ back: '', known: 'Somebody said so of the conversation that sent it.' });
  expect(await at('n2')).toMatchObject({ back: 'place', place: '/home/ada/.config' });
  expect(await at('n3')).toMatchObject({ back: 'place', place: 'github.com' });
});

test('siftd says how many ran there and would go, asked of a project that nobody has, and nothing is said by that', async () => {
  const goes = async (id: string, from: [string | null, number][], ran: number, answers = {}) => {
    const reply = { ran, moved: from.reduce((n, [, m]) => n + m, 0), from: from.map(([project, conversations]) => ({ project, conversations })), dry_run: true };
    const page = setup(answers, reply), { ask, id: of, place, ...told } = await page.goes(id);
    expect([ask, of, page.renewed]).toEqual([1, id, []]);
    return [page.posts, told];
  };
  expect(await goes('a', [['siftd', 3], [null, 2], ['work', 1]], 6, { a: REPOSITORY })).toEqual([[['/api/v1/projects/places', { repository: 'github.com/ada/siftd', project: 'somewhere new', dry_run: true }]], { known: true, ran: 6, go: 6, away: 1, others: 'work' }]);
  expect((await goes('n', [['nvim', 4], ['dots', 3]], 9))[1]).toEqual({ known: true, ran: 9, go: 7, away: 7, others: '2 other projects' });
  expect((await goes('n', [[null, 1]], 1))[1]).toEqual({ known: true, ran: 1, go: 1, away: 0, others: '0 other projects' });
  // A project may have that very name: those of it would not move, and be missing from the count.
  ALL.push(conv({ id: 'odd', name: 'somewhere new' }));
  try { expect((await goes('n', [], 1))[0]).toMatchObject([['/api/v1/projects/places', { project: 'somewhere new yet' }]]); } finally { ALL.pop(); }
  // One that refuses, or does not answer, is not one that says there is none.
  expect(await setup({}, new Refusal('no', 403)).goes('n')).toMatchObject({ known: false, ran: 0, go: 0 });
});

test('one in a project that does not come here says so, and what was said is taken back or said anew as of any', async () => {
  const answers = { n: { project: null, project_by: 'said', ran_in: { folder: '/home/ada/.config', repository: null } }, n2: { project: null, project_by: 'place', project_from: { folder: '/home/ada' } }, a1: { project: null, project_by: 'said', project_from: { conversation: 'a' } } };
  const { at } = setup(answers);
  expect(await at('n')).toMatchObject({ project: '', back: 'it', place: '/home/ada/.config', known: 'It is in another project, one that does not come here. Somebody said so.' });
  expect(await at('n2')).toMatchObject({ project: '', back: 'place', place: '/home/ada', known: 'It is in another project, one that does not come here. By a rule for /home/ada.' });
  expect(await at('a1')).toMatchObject({ project: '', back: '' });
  // A word about the whole place leaves it where it is; and what was said of it itself may have been all that kept a rule from it.
  expect((await setup(answers, { moved: 2 }).say('n', 'dots', 'place')).said).toBe('2 conversations moved to dots. This one stays in another project, one that does not come here. What runs there later goes to dots too.');
  expect((await setup(answers, { moved: 3 }).say('n2', '')).said).toBe('Taken back. It is in another project now, one that does not come here, and 2 others moved with it.');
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
  expect((await say('f1', 'dots', 'place')).error).toBe('Nothing was said: siftd does not know where it ran.');
  expect(posts).toHaveLength(5);
});

test('what is so now is told, with how many moved and where this one is', async () => {
  const told = async (id: string, name: string, about: string, moved: number, now: string | null) => (await setup({ [id]: { project: now, ran_in: { folder: '/w/x', repository: null } } }, { moved }).say(id, name, about)).said;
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
