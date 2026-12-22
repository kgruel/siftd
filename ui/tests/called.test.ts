// What things are called. One conversation, one name: whatever shows it, it goes by the title the server gave it in
// the listing. One project, one name: a worktree is shown, counted and kept as its project. The surfaces are
// enumerated, so a new one that names either belongs here.
import { afterEach, expect, test } from 'bun:test';
import type { Result } from '../app.contract.d.ts';
import { assayOf, detailOfAll } from '../lib/assay';
import { atlasLens } from '../lib/atlas/sources';
import { exemplarTitle } from '../lib/atlas/place';
import { latestAtlas, seedAtlas, toAtlas } from '../lib/atlas/data';
import { baseName, oreOf, projectOf, seedCorpus, type Conversation, type Sifted } from '../lib/corpus';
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
  id: c.id, title: c.title, harness: c.harness, workspace: c.workspace, model: c.model, state: 'working', minutes: 0, since: '2026-11-20T00:00:00Z', started_at: '2026-11-20T00:00:00Z',
  rev: 'a.1', turns: 2, tokens: 1000, running: 0, said: '', ...(c.agent ? { agent_type: c.agent } : {}), ...(c.agentNote ? { agent_description: c.agentNote } : {}), ...(c.parent ? { parent_id: c.parent } : {}),
});
const detail = (c: Conversation) => ({ id: c.id, title: c.title, workspace: c.workspace, model: c.model, turns: [{ timestamp: '2026-11-20T00:00:00Z', prompt: FIRST, narrative: [] }] });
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

/** Folders as they are on a machine, what each is called, its project's folder, and what `in:` finds it by besides. */
const FOLDERS: [folder: string, name: string, project: string, found: string[]][] = [
  ['/home/ada/code/siftd', 'siftd', '/home/ada/code/siftd', []],
  ['/home/ada/code/siftd/', 'siftd', '/home/ada/code/siftd', []],
  ['/home/ada/code/siftd/.claude/worktrees/agent-a6e0', 'siftd', '/home/ada/code/siftd', ['agent-a6e0', 'worktrees/agent-a6e0']],
  ['/home/ada/code/siftd/.claude/worktrees/agent-a6e0/docs', 'siftd', '/home/ada/code/siftd', ['agent-a6e0']],
  ['/home/ada/code/.worktrees/siftd/ui-flow', 'siftd', '/home/ada/code/siftd', ['ui-flow', '.worktrees/siftd/ui-flow']],
  ['/home/ada/code/.worktrees/siftd/ui-flow/.claude/worktrees/wf_1', 'siftd', '/home/ada/code/siftd', ['ui-flow', 'wf_1']],
  ['/srv/.worktrees/portal/feature/lamp', 'portal', '/srv/portal', ['lamp', 'feature/lamp']],
  // Not one of the two places: a folder in a project's own `.worktrees` keeps its name.
  ['/home/ada/code/lab/.worktrees/spike', 'spike', '/home/ada/code/lab/.worktrees/spike', []],
  ['/home/ada/code/.worktrees/siftd', 'siftd', '/home/ada/code/.worktrees/siftd', []],
  ['/', '/', '/', []],
  ['', 'unknown', '', []],
];

test.each(FOLDERS)('%s is called %s', (folder, name, project, found) => {
  expect([baseName(folder), projectOf(folder).path]).toEqual([name, project]);
  const c = conv({ workspace: folder, name: baseName(folder) }), kept = (token: string) => passes(parseMesh(token), c, 0, 0, null);
  const slashed = project.split('/').length > 2 ? [`in:${project.slice(1)}`, `in:${project}/`] : [];
  for (const token of [`in:${name}`, ...slashed, ...found.map((f) => `in:${f}`)]) expect([token, kept(token)]).toEqual([token, true]);
  expect([kept('in:worktrees'), kept('in:code'), kept('in:claude')]).toEqual([false, false, false]);
});

const sieve = (over: { stack?: string; draft?: string; tray?: string; arrange?: string } = {}) =>
  sift([over.stack ?? '', over.draft ?? '', over.tray ?? '', over.arrange ?? 'when', '', '', 1440, 900, 0, '', '', 0, 0, 0, AT] as never, none, none) as Result<'sift'>;

test("a project's conversations are counted alike by its stratum, its floor, its suggestion and the mesh they stand", () => {
  const all = FOLDERS.flatMap(([folder], i) => Array.from({ length: 1 + (i % 3) }, (_, k) => conv({ id: `f${i}.${k}`, at: AT - i * 1000 - k, workspace: folder, name: baseName(folder) })));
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
  const projects = new Set(FOLDERS.map(([, , project]) => project).filter((p) => p !== '')).size;
  expect(strata.tallyWorkspaces).toBe(projects);
  for (const part of [assay.certificate, assay.archive]) expect(part.find((f) => f.label === 'workspaces')!.value).toBe(String(projects));
});

test("a floor of several folders shows what siftd holds of them all; a place most of whose folder is a worktree is its project's", () => {
  const main = { git_remote: null, model_mix: [{ name: 'opus', conversations: 2, input_tokens: 5, output_tokens: 1, cost: 1.5 }, { name: 'local', conversations: 1, input_tokens: 1, output_tokens: 0, cost: null }], tags: [{ name: 'review', count: 2 }] };
  const tree = { git_remote: 'git@host:siftd', model_mix: [{ name: 'astra', conversations: 9, input_tokens: 90, output_tokens: 1, cost: 2 }, { name: 'opus', conversations: 3, input_tokens: 5, output_tokens: 1, cost: 0.5 }], tags: [{ name: 'review', count: 1 }, { name: 'kept', count: 5 }] };
  expect(detailOfAll([])).toBeNull();
  expect(detailOfAll([main])).toBe(main);
  expect(detailOfAll([main, tree])).toEqual({
    git_remote: 'git@host:siftd', tags: [{ name: 'kept', count: 5 }, { name: 'review', count: 3 }],
    model_mix: [{ name: 'astra', conversations: 9, input_tokens: 90, output_tokens: 1, cost: 2 }, { name: 'opus', conversations: 5, input_tokens: 10, output_tokens: 2, cost: 2 }, { name: 'local', conversations: 1, input_tokens: 1, output_tokens: 0, cost: null }],
  });
  const wire = structuredClone(ATLAS_WIRE) as { clusters: { name: string; workspace: { name: string; path: string } }[] };
  Object.assign(wire.clusters[0]!, { name: 'agent-a6 / mend the lock', workspace: { name: 'agent-a6', path: '/home/ada/code/siftd/.claude/worktrees/agent-a6', share: 0.7 } });
  expect(toAtlas(wire, 1).clusters[0]).toMatchObject({ name: 'siftd / mend the lock', workspace: { name: 'siftd' } });
});

test('a worktree is still found by its own name, and a tray says which one it holds', () => {
  const all = [conv({ id: 'w1', at: AT, workspace: FOLDERS[4]![0], name: 'siftd' }), conv({ id: 'w2', at: AT - 1, workspace: FOLDERS[2]![0], name: 'siftd' }), conv({ id: 'w3', at: AT - 2, workspace: '/home/ada/code/siftd', name: 'siftd' })];
  seedCorpus(all);
  expect(hintsFor('in:ui-', all)).toMatchObject([{ token: 'ws:ui-flow', value: 'ui-flow', count: 1 }]);
  expect(hintsFor('in:sif', [...all, conv({ workspace: '/w/portal', name: 'portal' })])).toMatchObject([{ token: 'ws:siftd', count: 3 }]);
  expect(sieve({ stack: '-in:agent-a6e0', tray: '-in:agent-a6e0' }).tray.map((r) => r.why)).toEqual([FOLDERS[2]![0]]);
  expect(sieve({ stack: 'in:portal', tray: 'in:portal' }).tray.map((r) => r.why)).toEqual([FOLDERS[4]![0], FOLDERS[2]![0], 'siftd']);
});
