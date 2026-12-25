// What things are called. One conversation, one name: whatever shows it, it goes by the title the server gave it in
// the listing. One project, one name: a worktree is shown, counted and kept as its project. The surfaces are
// enumerated, so a new one that names either belongs here.
import { afterEach, expect, test } from 'bun:test';
import type { Result } from '../app.contract.d.ts';
import { assayOf } from '../lib/assay';
import { atlasLens } from '../lib/atlas/sources';
import { exemplarTitle } from '../lib/atlas/place';
import { latestAtlas, seedAtlas } from '../lib/atlas/data';
import { oreOf, seedCorpus, type Conversation, type Sifted } from '../lib/corpus';
import { buildGrid } from '../lib/field/grid';
import { fieldLens } from '../lib/field/sources';
import { blankTargets, keepTargets, resetTargets } from '../lib/field/store';
import { swarmOf } from '../lib/lineage';
import { allRows, toRow } from '../lib/list';
import { makeBoard, type Wire } from '../lib/board';
import { makeLive } from '../lib/live';
import { makeReader } from '../lib/reader';
import { inProject, parseFilter, passes } from '../lib/filter';
import { folderSaid } from '../lib/folders';
import { relatedTitle } from '../lib/related';
import { hintsFor, sift } from '../lib/sift';
import { ATLAS_WIRE, conv } from './fixtures';

afterEach(() => { seedCorpus(null); seedAtlas(null); resetTargets(); });

const none = undefined as never;
/** What a harness wrote before the person did: the first words of the log name nothing. */
const FIRST = '<command-name>/clear</command-name> <command-message>clear</command-message> <command-args></command-args>';
const AT = Date.UTC(2026, 10, 20);

const CORPUS: { is: string; c: Conversation; called: string }[] = [
  { is: 'a titled one', called: 'Harbor real-model trials', c: conv({ id: 'a1', at: AT, title: 'Harbor real-model trials' }) },
  { is: 'a sub-agent with a title and a task', called: 'Read every adapter first', c: conv({ id: 'a2', at: AT - 1, title: 'Read every adapter first', agentNote: 'Survey the adapters', agent: 'Explore', kin: 'subagent', parent: 'a1' }) },
  { is: 'a sub-agent with neither', called: 'Explore', c: conv({ id: 'a3', at: AT - 2, title: '', agent: 'Explore', kin: 'subagent', parent: 'a1' }) },
  { is: 'one nothing names', called: 'siftd', c: conv({ id: 'b1', at: AT - 3, title: '' }) },
];
const ALL = CORPUS.map(({ c }) => c);

const wire = (c: Conversation): Wire => ({
  id: c.id, title: c.title, harness: c.harness, workspace: c.workspace, project: c.name, model: c.model, state: 'working', minutes: 0, since: '2026-11-20T00:00:00Z', started_at: '2026-11-20T00:00:00Z',
  rev: 'a.1', turns: 2, tokens: 1000, running: 0, said: '', ...(c.agent ? { agent_type: c.agent } : {}), ...(c.agentNote ? { agent_description: c.agentNote } : {}), ...(c.parent ? { parent_id: c.parent } : {}),
});
const detail = (c: Conversation) => ({ id: c.id, title: c.title, workspace: c.workspace, project: c.name, model: c.model, turns: [{ timestamp: '2026-11-20T00:00:00Z', prompt: FIRST, narrative: [] }] });
const nowhere = async () => ({ moments: [], words: [], best: -1, all: true, near: false });

function readerOf(known: readonly Conversation[]) {
  const made = makeReader({
    getJson: async (path) => ({ conversation: detail(ALL.find((c) => path.includes(`/${c.id}?`))!) }) as never, postJson: async () => ({}) as never,
    findConversation: async (id) => known.find((c) => c.id === id), putTag: () => {}, tagsSince: () => () => undefined, oreOf, soughtIn: nowhere, passageIn: nowhere,
  });
  return async (id: string) => (await made.transcript([id, '', 0, 8, 'UTC', '', '', '', 0], none, none, none)).title;
}

/** The card of one of `all`, the pointer on its dot. */
async function cardOnPan(c: Conversation, all: readonly Conversation[]) {
  const t = blankTargets(all.length);
  t.ids = all.map(({ id }) => id);
  all.forEach((_, i) => { t.x[i] = 300 + 200 * i; t.y[i] = 150; t.r[i] = 4; });
  t.grid = buildGrid(t.x, t.y, t.r, all.length, 1440, 238, () => true);
  const i = all.indexOf(c);
  return await fieldLens([t.x[i]!, t.y[i]!, keepTargets(t), 'UTC', 0], none, none, none);
}
/** The same on the atlas, stepped to by the keys. Its map has six (`ATLAS_WIRE`). */
async function cardOnAtlas(c: Conversation, all: readonly Conversation[]) {
  seedAtlas(ATLAS_WIRE);
  const t = blankTargets(all.length);
  t.ids = all.map(({ id }) => id);
  return await atlasLens([-1, -1, 500, 500, 1, latestAtlas().seq, keepTargets(t), 'UTC', 1000, 700, c.id] as never, none, none, none);
}

/** Everything that names a conversation. */
const SURFACES: Record<string, (c: Conversation) => string | Promise<string>> = {
  'its row in the list': (c) => toRow(c, AT, 'UTC').opening || c.name,
  "the reader's head, from the listing": async (c) => {
    const reader = makeReader({ findConversation: async () => c } as never);
    return (await reader.cover([c.id, 'UTC'], none, none, none)).title;
  },
  "the reader's head, once its turns are here": (c) => readerOf(ALL)(c.id),
  'its card over the field': async (c) => (await cardOnPan(c, ALL)).title,
  'its card over the atlas': async (c) => (await cardOnAtlas(c, ALL)).title,
  "a place's exemplar on the atlas": (c) => exemplarTitle(c),
  'a related row (its workspace has its own column)': (c) => relatedTitle(c) || c.name,
  'the swarm it is in': (c) => { const { rootId, rootTitle, sidetracks } = swarmOf(c.id, ALL, [], AT, 'UTC'); return rootId === c.id ? rootTitle : sidetracks.find((s) => s.id === c.id)!.title; },
  'its line in the lane': async (c) => (await laneOf([c])).line.title,
};

/** The lane while these run and the first is open: its line there, and the reader's own word of it. */
async function laneOf(running: readonly Conversation[]) {
  const nothing = { all: ALL, specs: [], found: [] } as unknown as Sifted;
  const getJson = async () => ({ live: true, sessions: running.map(wire) }) as never;
  const live = makeLive({
    board: makeBoard(getJson), getJson, findConversation: async (id) => ALL.find((c) => c.id === id),
    conversationNow: (id) => ALL.find((c) => c.id === id), sifted: async () => nothing,
  });
  const { open } = await live.lane([running[0]!.id, 'UTC', AT, 'visible', ''], none, none, none);
  const { laneSeq } = live.drawLane('', '', nothing, 'UTC', AT);
  return { open, line: (live.running([laneSeq, 3, 0, false], none, none, none) as Result<'running'>).lines[0]! };
}

test.each(CORPUS)('$is is called the same everywhere', async ({ c, called }) => {
  seedCorpus(ALL);
  const said: Record<string, string> = {};
  for (const [where, name] of Object.entries(SURFACES)) said[where] = await name(c);
  expect(said).toEqual(Object.fromEntries(Object.keys(SURFACES).map((where) => [where, called])));
});

/** Families, a member a line: who its parent is, as what, and what a card says of it with nothing else on that line. */
const FAMILIES: [is: string, members: [id: string, parent: string, kin: Conversation['kin'], says: string][]][] = [
  ['one alone', [['a1', '', '', '']]],
  ['a fork is no agent', [['a1', '', '', ''], ['a2', 'a1', 'fork', '']]],
  ['one agent', [['a1', '', '', '◆1 sub-agent'], ['a2', 'a1', 'subagent', 'sub-agent: Explore']]],
  ['two agents and a fork', [['a1', '', '', '◆2 sub-agents'], ['a2', 'a1', 'subagent', 'sub-agent: Explore'], ['a3', 'a1', 'fork', ''], ['b1', 'a1', 'subagent', 'sub-agent: Explore']]],
  ['an agent that sent another', [['a1', '', '', '◆1 sub-agent'], ['a2', 'a1', 'subagent', '◆1 sub-agent'], ['a3', 'a2', 'subagent', 'sub-agent: Explore']]],
  ['a fork that sent one', [['a1', '', '', ''], ['a2', 'a1', 'fork', '◆1 sub-agent'], ['a3', 'a2', 'subagent', 'sub-agent: Explore']]],
  ['its sender is not in the archive', [['a1', 'gone', 'subagent', 'sub-agent: Explore']]],
];
test.each(FAMILIES)('whom it sent out itself, on both cards and by has:agents: %s', async (_, members) => {
  const all = members.map(([id, parent, kin], i) => conv({ id, parent, kin, at: AT - i, title: 'Tidy', agent: kin === 'subagent' ? 'Explore' : '' }));
  seedCorpus(all);
  const said = await Promise.all(all.map(async (c) => [c.id, (await cardOnPan(c, all)).agents, (await cardOnAtlas(c, all)).agents]));
  expect(said).toEqual(members.map(([id, , , says]) => [id, says, says]));
  expect(sieve({ stack: 'has:agents' }).kept).toBe(members.filter(([, , , says]) => says.startsWith('◆')).length);
});

test('beside the session that sent it, an agent goes by the task it was given; by its name when it was given none', async () => {
  const { open, line } = await laneOf(CORPUS.slice(0, 3).map(({ c }) => c));
  const waits = { tool: 'waits for', note: 'Survey the adapters · Explore' };
  expect(line).toMatchObject(waits);
  expect(open).toMatchObject(waits);
  expect(open.agents.map((a) => a.name)).toEqual(['Survey the adapters', 'Explore']);
});

test('a row under the session that sent it says the task first, then the title, and that once; the same in the list, newest first, and the SWARM paper', async () => {
  const kid = (id: string, at: number, over: Partial<Conversation>) => conv({ id, parent: 'top', kin: 'subagent', agent: 'Explore', at: AT + at, ...over });
  const all = [conv({ id: 'top', at: AT, title: 'Audit the docs' }), kid('k1', 1, { agentNote: 'find:docs', title: 'You are one of a survey.' }), kid('k2', 2, { agentNote: 'critic', title: 'critic' }), kid('k3', 3, { title: 'Count the pages' }), kid('k4', 4, { title: '' })];
  const said = [['find:docs', 'You are one of a survey.'], ['critic', ''], ['', 'Count the pages'], ['', 'Explore']];
  expect(swarmOf('top', all, [], AT, 'UTC').sidetracks.map((s) => [s.task, s.title])).toEqual(said);
  seedCorpus([...all].reverse());
  const { listSeq } = await sift(['', '', '', 'when', '', '', 1440, 900, 'UTC', '', '', 0, 0, 0, AT] as never, none, none) as Result<'sift'>;
  expect(allRows(listSeq).map((r) => [r.task, r.opening])).toEqual([['', 'Audit the docs'], ...said.reverse()]);
});

test('a conversation the listing has not heard of yet goes by the title of its own answer', async () => {
  expect(await readerOf([])('a1')).toBe('Harbor real-model trials');
  // The listing knows it, but was read before it had a title.
  expect(await readerOf([{ ...ALL[0]!, title: '' }])('a1')).toBe('Harbor real-model trials');
});

/** Folders as they are on a machine, what siftd calls the project of each, the git remote of some, and what `in:` finds it by besides. */
const FOLDERS: [folder: string, project: string, remote: string, found: string[]][] = [
  ['/home/ada/code/siftd', 'siftd', '', ['code/siftd', '/home/ada/code/siftd/']],
  ['/home/ada/code/siftd/', 'siftd', '', ['code/siftd/']],
  ['/home/ada/code/siftd/.claude/worktrees/agent-a6e0', 'siftd', '', ['agent-a6e0', 'worktrees/agent-a6e0', 'code/siftd/']],
  ['/home/ada/code/siftd/.claude/worktrees/agent-a6e0/docs', 'siftd', '', ['agent-a6e0', 'docs']],
  ['/home/ada/code/.worktrees/siftd/ui-flow', 'siftd', '', ['ui-flow', '.worktrees/siftd/ui-flow', 'code/siftd/']],
  ['/home/ada/code/.worktrees/siftd/ui-flow/.claude/worktrees/wf_1', 'siftd', '', ['ui-flow', 'wf_1']],
  ['/srv/.worktrees/portal/feature/lamp', 'portal', '', ['lamp', 'feature/lamp', 'srv/portal']],
  // A folder in a repository is that repository's, and still goes by its own name; so does one a tool made for it.
  ['/home/ada/code/lab/.worktrees/spike', 'lab', 'github.com/ada/lab', ['spike', 'ada/lab']],
  ['/home/ada/code/loops/meta/notes', 'loops', 'github.com/ada/loops', ['meta', 'notes', 'loops/meta']],
  ['/home/ada/.subtask/workspaces/-home-ada-code-siftd--7', 'siftd', 'github.com/ada/siftd', ['code-siftd--7', 'ada/siftd']],
  // Nothing but its remote says what it is elsewhere.
  ['/home/ada/code/pile', 'pile', 'git@github.com:ada/bpile.git', ['bpile', 'ada/bpile']],
  ['/', '/', '', ['/']],
  // Of no repository, so in no project: it is found by its folder all the same. So is one that somebody put in another.
  ['/home/ada/scratch', '', '', ['scratch', 'ada/scratch']],
  ['/', '', '', ['/']],
  ['/home/ada/code/bench/runs', 'siftd', '', ['runs', 'code/bench']],
  ['', '', '', []],
];
const keeps = (token: string, c: Conversation) => passes(parseFilter(token), c, 0, 'UTC', null);

test.each(FOLDERS)('%s is found as %s, by its own name and by its remote', (folder, project, remote, found) => {
  const c = conv({ workspace: folder, name: project, remote });
  for (const token of [inProject(project), ...(project === '' ? [] : [`in:${project}`]), ...found.map((f) => `in:${f}`)]) expect([token, keeps(token, c)]).toEqual([token, true]);
  // Not by the shelf it stands on, nor by who keeps the repository.
  expect(['in:worktrees', 'in:claude', 'in:github', 'in:elsewhere'].filter((token) => keeps(token, c))).toEqual([]);
});

test('a conversation in no project says its folder: whole, or whole names from its end', () => {
  const long = '/home/ada/code/bench/runs/2026-11-27/a-third-attempt/results';
  expect(['/tmp', '/home/ada/scratch', long, `/w/${'x'.repeat(50)}`, '/', ''].map(folderSaid)).toEqual(['/tmp', '/home/ada/scratch', '…/2026-11-27/a-third-attempt/results', `…/${'x'.repeat(50)}`, '/', '']);
});

test('a folder is found by the remote it has now, not by the one of an older list', () => {
  const at = (remote: string) => keeps('in:bpile', conv({ workspace: '/w/pile', name: 'pile', remote }));
  expect([at(''), at('github.com/ada/bpile'), at('')]).toEqual([false, true, false]);
});

/** `in:` as it was while the page named projects by itself. */
function wasFound(value: string, folder: string): boolean {
  const trees: string[] = [];
  let path = folder.replace(/(?<=.)\/+$/, '');
  for (let m: RegExpExecArray | null; ;) {
    if ((m = /^(.*\/[^/]+)\/\.claude\/worktrees\/(.+)$/.exec(path))) path = m[1]!;
    else if ((m = /^(.*)\/\.worktrees\/([^/]+)\/(.+)$/.exec(path))) path = `${m[1]}/${m[2]}`;
    else break;
    trees.unshift(m.at(-1)!);
  }
  const name = path.split('/').pop() || path;
  if (value === '/') return name === '/';
  if (!value.includes('/')) return [name, ...trees].some((n) => n.toLowerCase().includes(value));
  return [folder, path].some((p) => `/${p.toLowerCase().replace(/\/+$/, '')}/`.includes(value.startsWith('/') ? value : `/${value}`));
}

test('whatever siftd calls a project, `in:` finds what it found by the path alone', () => {
  let seed = 7, was = 0;
  const roll = (n: number) => { seed = (seed * 1103515245 + 12345) % 2147483648; return Math.floor((seed / 2147483648) * n); };
  const parts = ['home', 'ada', 'Code', 'siftd', 'lab', 'docs', 'loops', '.worktrees', '.claude/worktrees', 'a-1', 'src'];
  for (let k = 0; k < 4000; k++) {
    const folder = `/${Array.from({ length: 1 + roll(7) }, () => parts[roll(parts.length)]!).join('/')}${roll(9) === 0 ? '/' : ''}`, segments = folder.split('/').filter(Boolean);
    // What siftd may call it: a folder of its path, or a remote's name that is none of them.
    const c = conv({ workspace: folder, name: roll(4) === 0 ? ['elsewhere', ''][roll(2)]! : segments[roll(segments.length)]! });
    const from = roll(segments.length), run = segments.slice(from, from + 1 + roll(3)).join('/').toLowerCase();
    for (const value of [run, `/${run}`, `${run}/`, run.slice(0, 3), segments.at(-1)!.toLowerCase()]) {
      if (!wasFound(value, folder)) continue;
      was++;
      if (!keeps(`in:${value}`, c)) expect([folder, c.name, value]).toBe('found');
    }
  }
  expect(was).toBeGreaterThan(5000);
});

const sieve = (over: { stack?: string; draft?: string; tray?: string; arrange?: string } = {}) =>
  sift([over.stack ?? '', over.draft ?? '', over.tray ?? '', over.arrange ?? 'when', '', '', 1440, 900, 'UTC', '', '', 0, 0, 0, AT] as never, none, none) as Result<'sift'>;

test("a project's conversations are counted alike by its stratum, its line on the assay, its suggestion and the filter they stand", () => {
  const all = FOLDERS.flatMap(([folder, project, remote], i) => Array.from({ length: 1 + (i % 3) }, (_, k) => conv({ id: `f${i}.${k}`, at: AT - i * 1000 - k, workspace: folder, name: project, remote })));
  seedCorpus(all);
  const count = new Map<string, number>();
  for (const c of all) count.set(c.name || 'no project', (count.get(c.name || 'no project') ?? 0) + 1);
  const said = [...count].sort(([a], [b]) => (a < b ? -1 : 1)), sorted = (rows: [string, number][]) => rows.sort(([a], [b]) => (a < b ? -1 : 1));
  const strata = sieve({ arrange: 'ws' }), assay = assayOf(all, { stack: '', weigh: 'count', epoch: AT, zone: 'UTC', width: 1440 });
  expect(sorted(strata.bins.map((b) => [b.label, b.total]))).toEqual(said);
  expect(sorted(assay.projects.map((p) => [p.name, Number(p.count)]))).toEqual(said);
  // With nothing after it the prefix offers projects, never a worktree by its own name.
  const projects = said.filter(([name]) => name !== 'no project');
  expect(sorted(hintsFor('in:', all).map((h) => [h.value, h.count]))).toEqual(projects);
  for (const [name, n] of projects) expect([name, sieve({ stack: inProject(name) }).kept]).toEqual([name, n]);
  // Those in none stand together, and what keeps them is their stratum's and their line's own filter.
  const none = said.find(([name]) => name === 'no project')!, tokens = [strata.bins.find((b) => b.label === 'no project')!.token, assay.projects.find((p) => p.name === 'no project')!.token];
  expect(tokens).toEqual(['-has:project', '-has:project']);
  expect(sieve({ stack: '-has:project' }).kept).toBe(none[1]);
  expect([strata.tallyWorkspaces, assay.projectCount]).toEqual([projects.length, projects.length]);
});

test('a worktree is still found by its own name, and a tray says which one it holds', () => {
  const all = [conv({ id: 'w1', at: AT, workspace: FOLDERS[4]![0], name: 'siftd' }), conv({ id: 'w2', at: AT - 1, workspace: FOLDERS[2]![0], name: 'siftd' }), conv({ id: 'w3', at: AT - 2, workspace: '/home/ada/code/siftd', name: 'siftd' })];
  seedCorpus(all);
  expect(hintsFor('in:ui-', all)).toMatchObject([{ token: 'ws:ui-flow/', value: 'ui-flow/', count: 1 }]);
  expect(hintsFor('in:sif', [...all, conv({ workspace: '/w/portal', name: 'portal' })])).toMatchObject([{ token: 'ws:=siftd', count: 3 }]);
  expect(sieve({ stack: '-in:agent-a6e0', tray: '-in:agent-a6e0' }).tray.map((r) => r.why)).toEqual([FOLDERS[2]![0]]);
  expect(sieve({ stack: 'in:portal', tray: 'in:portal' }).tray.map((r) => r.why)).toEqual([FOLDERS[4]![0], FOLDERS[2]![0], 'siftd']);
});
