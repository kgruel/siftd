// One conversation, one name: whatever shows it, it goes by the title the server gave it in the listing. The
// surfaces are enumerated, so a new one that names conversations belongs here.
import { afterEach, expect, test } from 'bun:test';
import { atlasLens } from '../lib/atlas/sources';
import { exemplarTitle } from '../lib/atlas/place';
import { latestAtlas, seedAtlas } from '../lib/atlas/data';
import { oreOf, seedCorpus, type Conversation, type Sifted } from '../lib/corpus';
import { buildGrid } from '../lib/field/grid';
import { fieldLens } from '../lib/field/sources';
import { blankTargets, keepTargets, resetTargets } from '../lib/field/store';
import { swarmOf } from '../lib/lineage';
import { toRow } from '../lib/list';
import { makeLive, type Wire } from '../lib/live';
import { makeReader } from '../lib/reader';
import { relatedTitle } from '../lib/related';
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
  rev: 'a.1', turns: 2, tokens: 1000, running: 0, said: '', ...(c.agent ? { agent_type: c.agent } : {}), ...(c.agentNote ? { agent_description: c.agentNote } : {}),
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
  'its line in the lane': async (c) => {
    const live = makeLive({
      getJson: async () => ({ live: true, sessions: [wire(c)] }) as never, findConversation: async () => c, conversationNow: () => c,
      sifted: async () => ({ all: ALL, specs: [], found: [] }) as unknown as Sifted,
    });
    await live.lane(['', 0, AT, 'visible', ''], none, none, none);
    const { laneSeq } = live.drawLane('', '', { all: ALL, specs: [], found: [] } as unknown as Sifted, 0, AT);
    return (live.running([laneSeq, 3, 0, false], none, none, none) as { lines: { title: string }[] }).lines[0]!.title;
  },
};

test.each(CORPUS)('$is is called the same everywhere', async ({ c, called }) => {
  seedCorpus(ALL);
  const said: Record<string, string> = {};
  for (const [where, name] of Object.entries(SURFACES)) said[where] = await name(c);
  expect(said).toEqual(Object.fromEntries(Object.keys(SURFACES).map((where) => [where, called])));
});

test('a conversation the listing has not heard of yet goes by the title of its own answer', async () => {
  expect(await readerOf([])('a1')).toBe('Harbor real-model trials');
  // The listing knows it, but was read before it had a title.
  expect(await readerOf([{ ...ALL[0]!, title: '' }])('a1')).toBe('Harbor real-model trials');
});
