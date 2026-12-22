// What things are called. One conversation, one name: whatever shows it, it goes by the title the server gave it in
// the listing. One project, one name: a worktree is shown, counted and kept as its project. The surfaces are
// enumerated, so a new one that names either belongs here.
import { afterEach, expect, test } from 'bun:test';
import type { Result } from '../app.contract.d.ts';
import { assayOf, detailOfAll } from '../lib/assay';
import { atlasLens } from '../lib/atlas/sources';
import { exemplarTitle } from '../lib/atlas/place';
import { latestAtlas, seedAtlas } from '../lib/atlas/data';
import { answerStack, configure, oreOf, seedCorpus, corpusNow, sifted, type Conversation, type Sifted } from '../lib/corpus';
import { learnRemotes } from '../lib/folders';
import { buildGrid } from '../lib/field/grid';
import { fieldLens } from '../lib/field/sources';
import { blankTargets, keepTargets, resetTargets } from '../lib/field/store';
import { swarmOf } from '../lib/lineage';
import { allRows, toRow } from '../lib/list';
import { makeLive, type Wire } from '../lib/live';
import { makeReader } from '../lib/reader';
import { parseMesh, passes } from '../lib/mesh';
import { relatedTitle } from '../lib/related';
import { hintsFor, sift } from '../lib/sift';
import { ATLAS_WIRE, conv } from './fixtures';

afterEach(() => { learnRemotes([]); seedCorpus(null); seedAtlas(null); resetTargets(); });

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
    findConversation: async (id) => known.find((c) => c.id === id), setTags: () => {}, oreOf, soughtIn: nowhere, passageIn: nowhere,
  });
  return async (id: string) => (await made.transcript([id, '', 0, 8, 0, '', '', '', 0], none, none, none)).title;
}

/** Everything that names a conversation. */
const SURFACES: Record<string, (c: Conversation) => string | Promise<string>> = {
  'its row in the list': (c) => toRow(c, AT, 0).opening || c.name,
  "the reader's head, from the listing": async (c) => {
    const reader = makeReader({ findConversation: async () => c } as never);
    return (await reader.cover([c.id, 0], none, none, none)).title;
  },
  "the reader's head, once its turns are here": (c) => readerOf(ALL)(c.id),
  'its card over the field': async (c) => {
    const t = blankTargets(ALL.length);
    t.ids = ALL.map(({ id }) => id);
    ALL.forEach((_, i) => { t.x[i] = 300 + 200 * i; t.y[i] = 150; t.r[i] = 4; });
    t.grid = buildGrid(t.x, t.y, t.r, ALL.length, 1440, 238, () => true);
    const i = ALL.indexOf(c);
    return (await fieldLens([t.x[i]!, t.y[i]!, keepTargets(t), 0, 0], none, none, none)).title;
  },
  'its card over the atlas': async (c) => {
    seedAtlas(ATLAS_WIRE);
    const t = blankTargets(ALL.length);
    t.ids = ALL.map(({ id }) => id);
    return (await atlasLens([-1, -1, 500, 500, 1, latestAtlas().seq, keepTargets(t), 0, 1000, 700, c.id] as never, none, none, none)).title;
  },
  "a place's exemplar on the atlas": (c) => exemplarTitle(c),
  'a related row (its workspace has its own column)': (c) => relatedTitle(c) || c.name,
  'the swarm it is in': (c) => { const { rootId, rootTitle, sidetracks } = swarmOf(c.id, ALL, [], AT, 0); return rootId === c.id ? rootTitle : sidetracks.find((s) => s.id === c.id)!.title; },
  'its line in the lane': async (c) => (await laneOf([c])).line.title,
};

/** The lane while these run and the first is open: its line there, and the reader's own word of it. */
async function laneOf(running: readonly Conversation[]) {
  const nothing = { all: ALL, specs: [], found: [] } as unknown as Sifted;
  const live = makeLive({
    getJson: async () => ({ live: true, sessions: running.map(wire) }) as never, findConversation: async (id) => ALL.find((c) => c.id === id),
    conversationNow: (id) => ALL.find((c) => c.id === id), sifted: async () => nothing,
  });
  const { open } = await live.lane([running[0]!.id, 0, AT, 'visible', ''], none, none, none);
  const { laneSeq } = live.drawLane('', '', nothing, 0, AT);
  return { open, line: (live.running([laneSeq, 3, 0, false], none, none, none) as Result<'running'>).lines[0]! };
}

test.each(CORPUS)('$is is called the same everywhere', async ({ c, called }) => {
  seedCorpus(ALL);
  const said: Record<string, string> = {};
  for (const [where, name] of Object.entries(SURFACES)) said[where] = await name(c);
  expect(said).toEqual(Object.fromEntries(Object.keys(SURFACES).map((where) => [where, called])));
});

test('beside the session that sent it, an agent goes by the task it was given; by its name when it was given none', async () => {
  const { open, line } = await laneOf(CORPUS.slice(0, 3).map(({ c }) => c));
  const waits = { tool: 'waits for', note: 'Survey the adapters · Explore' };
  expect(line).toMatchObject(waits);
  expect(open).toMatchObject(waits);
  expect(open.agents.map((a) => a.name)).toEqual(['Survey the adapters', 'Explore']);
});

test('a row under the session that sent it says the task first, then the title, and that once; the same in the list and the SWARM paper', async () => {
  const kid = (id: string, at: number, over: Partial<Conversation>) => conv({ id, parent: 'top', kin: 'subagent', agent: 'Explore', at: AT + at, ...over });
  const all = [conv({ id: 'top', at: AT, title: 'Audit the docs' }), kid('k1', 1, { agentNote: 'find:docs', title: 'You are one of a survey.' }), kid('k2', 2, { agentNote: 'critic', title: 'critic' }), kid('k3', 3, { title: 'Count the pages' }), kid('k4', 4, { title: '' })];
  const said = [['find:docs', 'You are one of a survey.'], ['critic', ''], ['', 'Count the pages'], ['', 'Explore']];
  expect(swarmOf('top', all, [], AT, 0).sidetracks.map((s) => [s.task, s.title])).toEqual(said);
  seedCorpus([...all].reverse());
  const { listSeq } = await sift(['', '', '', 'when', '', '', 1440, 900, 0, '', '', 0, 0, 0, AT] as never, none, none) as Result<'sift'>;
  expect(allRows(listSeq).map((r) => [r.task, r.opening])).toEqual([['', 'Audit the docs'], ...said]);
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
  ['/', '/', '', []],
  ['', 'unknown', '', []],
];
const REMOTES = FOLDERS.map(([path, , remote]) => ({ path, git_remote: remote || null }));
const placed = ([folder, project]: (typeof FOLDERS)[number], over: Partial<Conversation> = {}) => conv({ workspace: folder, name: project, ...over });
const keeps = (token: string, c: Conversation) => passes(parseMesh(token), c, 0, 0, null);

test.each(FOLDERS)('%s is found as %s, by its own name and by its remote', (folder, project, remote, found) => {
  learnRemotes(REMOTES);
  const c = placed([folder, project, remote, found]);
  for (const token of [`in:${project}`, ...found.map((f) => `in:${f}`)]) expect([token, keeps(token, c)]).toEqual([token, true]);
  // Not by the shelf it stands on, nor by who keeps the repository.
  expect(['in:worktrees', 'in:claude', 'in:github', 'in:elsewhere'].filter((token) => keeps(token, c))).toEqual([]);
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
  const name = path.split('/').pop() || path || 'unknown';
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
    const c = conv({ workspace: folder, name: roll(4) === 0 ? 'elsewhere' : segments[roll(segments.length)]! });
    const from = roll(segments.length), run = segments.slice(from, from + 1 + roll(3)).join('/').toLowerCase();
    for (const value of [run, `/${run}`, `${run}/`, run.slice(0, 3), segments.at(-1)!.toLowerCase()]) {
      if (!wasFound(value, folder)) continue;
      was++;
      if (!keeps(`in:${value}`, c)) expect([folder, c.name, value]).toBe('found');
    }
  }
  expect(was).toBeGreaterThan(5000);
});

test('an `in:` holds back by name at once, and by remote when siftd has said them; asked for once', async () => {
  const pile = placed(FOLDERS[10]!, { id: 'pile', at: AT }), lab = placed(FOLDERS[7]!, { id: 'lab', at: AT - 1 });
  learnRemotes([]);
  configure('http://siftd.test');
  seedCorpus([pile, lab]);
  const real = globalThis.fetch, asked: string[] = [];
  let up = false;
  globalThis.fetch = (async (input: Request | string) => {
    asked.push(new URL(input instanceof Request ? input.url : input, 'http://x').pathname);
    return up ? Response.json({ workspaces: REMOTES }) : new Response('', { status: 503 });
  }) as typeof fetch;
  try {
    const kept = async (stack: string) => (await sifted(stack, '', AT, 0)).kept.map((c) => c.id);
    expect(await kept('via:claude')).toEqual(['pile', 'lab']);
    expect(asked).toEqual([]);
    // It failed: what the names say stands, and the next `in:` asks again.
    expect([await kept('in:spike'), await kept('in:bpile')]).toEqual([['lab'], []]);
    up = true;
    expect(hintsFor('in:bp', corpusNow()!)).toEqual([]);
    const before = await answerStack('', '');
    expect(await kept('in:bpile')).toEqual(['pile']);
    expect(await answerStack('', '')).toBeGreaterThan(before);
    expect(hintsFor('in:bp', corpusNow()!)).toMatchObject([{ token: 'ws:bpile', count: 1 }]);
    const times = asked.length;
    expect([await kept('in:ada/bpile'), await kept('-in:bpile')]).toEqual([['pile'], ['lab']]);
    expect(asked).toHaveLength(times);
    // A newer list may have a folder these do not.
    seedCorpus([pile, lab]);
    expect([await kept('in:bpile'), asked.length]).toEqual([['pile'], times + 1]);
  } finally { globalThis.fetch = real; configure(''); }
});

const sieve = (over: { stack?: string; draft?: string; tray?: string; arrange?: string } = {}) =>
  sift([over.stack ?? '', over.draft ?? '', over.tray ?? '', over.arrange ?? 'when', '', '', 1440, 900, 0, '', '', 0, 0, 0, AT] as never, none, none) as Result<'sift'>;

test("a project's conversations are counted alike by its stratum, its floor, its suggestion and the mesh they stand", () => {
  const all = FOLDERS.flatMap(([folder, project], i) => Array.from({ length: 1 + (i % 3) }, (_, k) => conv({ id: `f${i}.${k}`, at: AT - i * 1000 - k, workspace: folder, name: project })));
  seedCorpus(all);
  const count = new Map<string, number>();
  for (const c of all) count.set(c.name, (count.get(c.name) ?? 0) + 1);
  const said = [...count].sort(([a], [b]) => (a < b ? -1 : 1)), sorted = (rows: [string, number][]) => rows.sort(([a], [b]) => (a < b ? -1 : 1));
  const strata = sieve({ arrange: 'ws' }), assay = assayOf(all, all, { stack: '', weigh: 'count', epoch: AT, offset: 0, width: 1440, stats: { counts: { workspaces: 99 } }, economy: null, tags: null } as never);
  expect(sorted(strata.bins.map((b) => [b.label, b.total]))).toEqual(said);
  expect(sorted(assay.floors.map((f) => [f.name, Number.parseInt(f.count, 10)]))).toEqual(said);
  // With nothing after it the prefix offers projects, never a worktree by its own name.
  expect(sorted(hintsFor('in:', all).map((h) => [h.value, h.count]))).toEqual(said);
  for (const [name, n] of said) expect([name, sieve({ stack: `ws:${name}` }).kept]).toEqual([name, n]);
  // How many projects: the pan's tally, the certificate and the archive's own line. Nobody knows where the last one ran.
  const projects = new Set(FOLDERS.filter(([folder]) => folder !== '').map(([, project]) => project)).size;
  expect(strata.tallyWorkspaces).toBe(projects);
  for (const part of [assay.certificate, assay.archive]) expect(part.find((f) => f.label === 'workspaces')!.value).toBe(String(projects));
});

test("a floor of several folders shows what siftd holds of them all", () => {
  const main = { git_remote: null, model_mix: [{ name: 'opus', conversations: 2, input_tokens: 5, output_tokens: 1, cost: 1.5 }, { name: 'local', conversations: 1, input_tokens: 1, output_tokens: 0, cost: null }], tags: [{ name: 'review', count: 2 }] };
  const tree = { git_remote: 'git@host:siftd', model_mix: [{ name: 'astra', conversations: 9, input_tokens: 90, output_tokens: 1, cost: 2 }, { name: 'opus', conversations: 3, input_tokens: 5, output_tokens: 1, cost: 0.5 }], tags: [{ name: 'review', count: 1 }, { name: 'kept', count: 5 }] };
  expect(detailOfAll([])).toBeNull();
  expect(detailOfAll([main])).toBe(main);
  expect(detailOfAll([main, tree])).toEqual({
    git_remote: 'git@host:siftd', tags: [{ name: 'kept', count: 5 }, { name: 'review', count: 3 }],
    model_mix: [{ name: 'astra', conversations: 9, input_tokens: 90, output_tokens: 1, cost: 2 }, { name: 'opus', conversations: 5, input_tokens: 10, output_tokens: 2, cost: 2 }, { name: 'local', conversations: 1, input_tokens: 1, output_tokens: 0, cost: null }],
  });
});

test('a worktree is still found by its own name, and a tray says which one it holds', () => {
  const all = [conv({ id: 'w1', at: AT, workspace: FOLDERS[4]![0], name: 'siftd' }), conv({ id: 'w2', at: AT - 1, workspace: FOLDERS[2]![0], name: 'siftd' }), conv({ id: 'w3', at: AT - 2, workspace: '/home/ada/code/siftd', name: 'siftd' })];
  seedCorpus(all);
  expect(hintsFor('in:ui-', all)).toMatchObject([{ token: 'ws:ui-flow', value: 'ui-flow', count: 1 }]);
  expect(hintsFor('in:sif', [...all, conv({ workspace: '/w/portal', name: 'portal' })])).toMatchObject([{ token: 'ws:siftd', count: 3 }]);
  expect(sieve({ stack: '-in:agent-a6e0', tray: '-in:agent-a6e0' }).tray.map((r) => r.why)).toEqual([FOLDERS[2]![0]]);
  expect(sieve({ stack: 'in:portal', tray: 'in:portal' }).tray.map((r) => r.why)).toEqual([FOLDERS[4]![0], FOLDERS[2]![0], 'siftd']);
});
