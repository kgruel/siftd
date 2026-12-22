// This machine's running sessions: the lane over the list, the ring on a live grain, the `is:live`
// mesh, and the reader's own copy of a session the archive has an older cut of, or none.
//
// Everything here follows from one answer, `GET /api/v1/live`, asked by the App every two seconds
// while the page is looked at. Asked again and told the same, it answers the same, so nothing is
// drawn; every duration in it is the server's, in whole minutes, for the same reason.
import type { Result, Sources } from '../app.contract.d.ts';
import { baseName, findConversation, getJson, Refusal, sifted, toConversation, type Conversation } from './corpus';
import { compact } from './format';
import { S } from './field/sim';
import { harnessMark } from './marks';
import { parseMesh, passes } from './mesh';
import { plainPassage } from './search';
import { harnessKey } from './table';

type Lane = Result<'lane'>;
type Line = Lane['lines'][number];
type Open = Lane['open'];

/** One session as the server says it is (`GET /api/v1/live`, src/siftd/surface/live.py). */
export interface Wire {
  id: string;
  title: string;
  harness: string;
  workspace: string | null;
  model: string | null;
  state: 'ended' | 'asked' | 'working' | 'quiet' | 'grew';
  /** Whole minutes it has been so. */
  minutes: number;
  since: string;
  started_at: string | null;
  rev: string;
  turns: number;
  tokens: number;
  running: number;
  said: string;
  parent_id?: string;
  branch?: string;
  agent_type?: string;
  agent_description?: string;
  tool?: { name: string; input: string };
}

export interface Deps {
  getJson<T>(path: string): Promise<T>;
  findConversation(id: string): Promise<Conversation | undefined>;
  sifted: typeof sifted;
}

/** A line shows this many of its agents as diamonds, then `+N`; the reader links this many. */
export const DIAMONDS = 8, LINKS = 12;
/** Polls an answer may be held back while grains fly. A field nobody is looking at stops mid-flight, so not for ever. */
const HOLDS = 2;

const NO_OPEN: Open = { id: '', rev: '', state: '', word: '', tool: '', note: '', since: '', agents: [], parent: '' };
const NOTHING: Lane = { off: false, known: false, lost: false, lines: [], turn: 0, working: 0, quiet: 0, grew: 0, marks: '', open: NO_OPEN };

/** Yours to answer first, then what runs, then what only grew or fell silent. */
const RANK: Record<Wire['state'], number> = { ended: 0, asked: 0, working: 1, grew: 2, quiet: 3 };
const FACE: Record<Wire['state'], string> = { ended: 'turn', asked: 'turn', working: 'working', grew: 'grew', quiet: 'quiet' };

export const span = (minutes: number): string => (minutes < 60 ? `${minutes}m` : `${Math.floor(minutes / 60)}h`);

/** The state in words, and how long it has been so where the word does not say it. */
export function wordOf(row: Pick<Wire, 'state' | 'minutes'>): { word: string; since: string } {
  switch (row.state) {
    case 'ended': case 'asked': return { word: 'your turn', since: row.minutes === 0 ? 'now' : `${span(row.minutes)} ago` };
    case 'working': return { word: 'working', since: row.minutes === 0 ? '' : `for ${span(row.minutes)}` };
    case 'quiet': return { word: `quiet ${span(row.minutes)}`, since: '' };
    case 'grew': return { word: row.minutes === 0 ? 'grew now' : `grew ${span(row.minutes)}`, since: '' };
  }
}

/** A tool by the last part of its name (`mcp__github__create_issue` is `create_issue`). */
const toolName = (name: string): string => name.split('__').pop() || name;
const nameOf = (row: Wire): string => row.title || baseName(row.workspace ?? '');
const agentName = (row: Wire): string => cut(row.agent_description || row.title || row.agent_type || 'sub-agent', 56);
const cut = (text: string, most: number): string => (text.length <= most ? text : `${text.slice(0, most - 1).trimEnd()}…`);

/** What it is in, else what it waits for, else the last thing it said. */
function doing(row: Wire, out: readonly Wire[]): { tool: string; note: string } {
  if (row.tool) return { tool: row.state === 'asked' ? 'asks' : toolName(row.tool.name), note: row.tool.input };
  const running = out.filter((a) => a.state === 'working' || a.state === 'asked');
  if (row.state !== 'ended' && running.length > 0) return { tool: 'waits for', note: running.map(agentName).join(' · ') };
  return { tool: '', note: plainPassage(row.said).replace(/(^|\s)#{1,6}\s+/g, '$1').replace(/\s+/g, ' ').trim() };
}

const agentFace = (row: Wire): string => (row.state === 'working' || row.state === 'asked' ? 'working' : row.state === 'quiet' ? 'quiet' : 'done');

function lineOf(row: Wire, out: readonly Wire[]): Line {
  const { word, since } = wordOf(row), { tool, note } = doing(row, out);
  const faces = ['working', 'quiet', 'done'].map((face) => ({ face, n: out.filter((a) => agentFace(a) === face).length }));
  const agents = faces.flatMap(({ face, n }) => new Array<string>(n).fill(face));
  const agentsSaid = agents.length === 0 ? '' : `${agents.length} sub-agent${agents.length === 1 ? '' : 's'}: ${faces.filter(({ n }) => n > 0).map(({ face, n }) => `${n} ${face}`).join(', ')}`;
  const workspace = baseName(row.workspace ?? ''), via = harnessKey(row.harness), viaName = harnessMark(row.harness).name;
  const title = nameOf(row);
  return {
    id: row.id, state: FACE[row.state], word, since, via, viaName, title, workspace, tool, note,
    child: row.parent_id !== undefined,
    agents: agents.slice(0, DIAMONDS), agentsMore: Math.max(0, agents.length - DIAMONDS), agentsSaid,
    turns: row.turns, tokens: compact(row.tokens),
    said: [`${word}${since === '' ? '' : `, ${since}`}`, title, `${viaName}, ${workspace}`, tool === '' ? '' : `${tool} ${note}`, agentsSaid].filter((x) => x !== '').join('. '),
  };
}

/** Each root on the board with every session below it that is on the board too, however deep. */
export function rootsOf(rows: readonly Wire[]): { row: Wire; out: Wire[] }[] {
  const byId = new Map(rows.map((r) => [r.id, r]));
  const roots = new Map<string, { row: Wire; out: Wire[] }>();
  const out: [string, Wire][] = [];
  for (const row of rows) {
    let top = row;
    for (const seen = new Set([row.id]); top.parent_id !== undefined && byId.has(top.parent_id) && !seen.has(top.parent_id); seen.add(top.id)) top = byId.get(top.parent_id)!;
    if (top === row) roots.set(row.id, { row, out: [] }); else out.push([top.id, row]);
  }
  for (const [top, row] of out) roots.get(top)?.out.push(row);
  return [...roots.values()];
}

/**
 * The lane's order. Free, it is by state and then the newest; while a hand is in it (`held`), every line
 * keeps its place, a new one goes to the foot, and one that left keeps its place too: nothing moves
 * under a pointer or the focus.
 */
export function orderOf(rows: readonly Pick<Wire, 'id' | 'state' | 'since'>[], before: readonly string[], held: boolean): string[] {
  const free = [...rows].sort((a, b) => RANK[a.state] - RANK[b.state] || (a.since < b.since ? 1 : a.since > b.since ? -1 : a.id < b.id ? -1 : 1)).map((r) => r.id);
  if (!held) return free;
  const kept = new Set(before);
  return [...before, ...free.filter((id) => !kept.has(id))];
}

/** A running session as a conversation, for a mesh to judge and the reader to name: the archive's own facts, brought up to date. */
export function conversationOf(row: Wire, known?: Conversation): Conversation {
  const now = toConversation({
    id: row.id, workspace: row.workspace ?? '', model: row.model ?? 'unknown', harness: row.harness, started_at: row.started_at, ended_at: row.since,
    prompts: row.turns, tokens: row.tokens, title: row.title, branch: row.branch, parent_id: row.parent_id,
    links: row.parent_id === undefined ? [] : [{ kind: 'subagent' }], agent_type: row.agent_type, agent_description: row.agent_description,
  });
  return known ? { ...known, title: now.title || known.title, turns: now.turns, tokens: now.tokens, branch: now.branch || known.branch } : now;
}

const CONVERSATION = /^\/api\/v1\/conversations\/([^/?]+)(\?.*)?$/;
const missing = (e: unknown): boolean => e instanceof Refusal && e.status === 404;

export function makeLive(deps: Deps) {
  /** null until the server has answered once; then what it last said. */
  let board: { rows: Wire[]; key: string } | null = null;
  let off = false, lost = false;
  let first: Promise<void> | null = null;
  /** Every session seen running since the page opened, as it last was: a reader's copy does not end when the lane drops it. */
  const seen = new Map<string, Wire>();
  /** The cut of a session's log the reader last asked for. */
  const asked = new Map<string, string>();
  const listeners: ((id: string) => void)[] = [];
  let last: { key: string; stack: string; lane: Lane } | null = null;
  let held = 0;

  async function look(): Promise<void> {
    try {
      const said = await deps.getJson<{ live?: boolean; sessions?: Wire[] }>('/api/v1/live');
      off = said?.live !== true;
      lost = false;
      const rows = off ? [] : said.sessions ?? [];
      board = { rows, key: JSON.stringify(rows) };
      for (const row of rows) {
        seen.set(row.id, row);
        const cut = asked.get(row.id);
        if (cut !== undefined && cut !== row.rev) { asked.delete(row.id); for (const tell of listeners) tell(row.id); }
      }
    } catch (e) {
      // A server that has no such route, or will not say, has no lane; one that is out of reach keeps its last answer, marked.
      if (e instanceof Refusal && e.status < 500) { off = true; board = { rows: [], key: '' }; } else lost = true;
    }
  }

  /** The sessions a stack lets through: a line stands for its agents too, so any of them lets it through. */
  async function letThrough(stack: string, offset: number, epoch: number, rows: readonly Wire[]): Promise<Set<string>> {
    if (stack === '') return new Set(rows.map((r) => r.id));
    const s = await deps.sifted(stack, '', epoch, offset);
    const parents = new Set(rows.map((r) => r.parent_id));
    const through = new Set<string>();
    for (const row of rows) {
      const c = conversationOf(row, await deps.findConversation(row.id));
      const words = `${row.title} ${row.said} ${row.workspace ?? ''}`.toLowerCase();
      const all = s.specs.every((spec, m) => {
        let found = s.found[m] ?? null;
        // What the archive cannot know of a session it has not read: whether it runs, whom it sent out, and its words.
        if (spec.kind === 'is' && spec.value === 'live') found = new Set([row.id]);
        else if (spec.kind === 'has' && spec.value === 'agents' && parents.has(row.id)) found = new Set([row.id]);
        else if (spec.kind === 'text' && found && spec.value.toLowerCase().split(/\s+/).every((w) => words.includes(w.replaceAll('"', '')))) found = new Set([row.id]);
        return passes(spec, c, epoch, offset, found);
      });
      if (all) through.add(row.id);
    }
    return through;
  }

  function openOf(id: string, rows: readonly Wire[]): Open {
    const row = rows.find((r) => r.id === id);
    if (id === '' || row === undefined) return NO_OPEN;
    const out = rows.filter((r) => r.parent_id === id);
    const agents = [...out].sort((a, b) => RANK[a.state] - RANK[b.state] || (a.id < b.id ? -1 : 1)).slice(0, LINKS)
      .map((a) => ({ id: a.id, state: agentFace(a), name: agentName(a), word: a.state === 'ended' ? 'done' : wordOf(a).word }));
    return { id, rev: row.rev, state: FACE[row.state], ...wordOf(row), ...doing(row, out), agents, parent: row.parent_id ?? '' };
  }

  const lane: Sources['lane'] = async ([stack, openId, offset, hand, epoch]) => {
    await (first = look());
    if (off) return last?.lane.off ? last.lane : (last = { key: 'off', stack, lane: { ...NOTHING, off: true, known: true } }).lane;
    if (board === null) return { ...NOTHING, lost };
    const key = JSON.stringify([stack, openId, hand, lost, board.key]);
    if (last?.key === key) return last.lane;
    // News in the middle of a flight would stall it; the next poll brings it. (A new sift is not news: it is asked for.)
    if (last?.stack === stack && openId === '' && S.awakeN > 0 && held < HOLDS) { held++; return last.lane; }
    held = 0;
    const { rows } = board;
    const through = await letThrough(stack, offset, epoch, rows);
    const groups = new Map(rootsOf(rows).filter(({ row, out }) => [row, ...out].some((r) => through.has(r.id))).map((g) => [g.row.id, g]));
    const before = last?.lane.lines ?? [];
    const lines = orderOf([...groups.values()].map((g) => g.row), before.map((l) => l.id), hand)
      .flatMap((id) => { const g = groups.get(id); return g ? [lineOf(g.row, g.out)] : before.filter((l) => l.id === id); });
    const count = (state: string) => lines.filter((l) => l.state === state).length;
    const answer: Lane = {
      off: false, known: true, lost, lines, turn: count('turn'), working: count('working'), quiet: count('quiet'), grew: count('grew'),
      marks: rows.map((r) => r.id).sort().join(' '), open: openOf(openId, rows),
    };
    last = { key, stack, lane: answer };
    return answer;
  };

  /** The ids of what runs now, for `is:live`; the first form answers at once, null before the server has. */
  const liveIdsNow = (): Set<string> | null => (board === null ? null : new Set(board.rows.map((r) => r.id)));
  const liveIds = async (): Promise<Set<string>> => {
    if (board === null) await (first ??= look());
    return liveIdsNow() ?? new Set();
  };

  /** A conversation the reader asks for: from its log while it runs (or ran since the page opened), else from the archive, else from its log after all. */
  async function getLively<T>(path: string): Promise<T> {
    const m = path.match(CONVERSATION);
    if (!m || off) return deps.getJson<T>(path);
    const id = decodeURIComponent(m[1]!);
    const fromLog = async (): Promise<T> => {
      const row = seen.get(id);
      if (row) asked.set(id, row.rev);
      const said = await deps.getJson<any>(`/api/v1/live/${m[1]}${m[2] ?? ''}`);
      const known = await deps.findConversation(id);
      // A log knows only the labels siftd derives; the ones a person put on it are the archive's.
      if (known && said?.conversation) said.conversation.tags = [...new Set([...(said.conversation.tags ?? []), ...known.tags])];
      return said as T;
    };
    if (seen.has(id)) {
      try { return await fromLog(); } catch (e) { if (!missing(e)) throw e; }
    }
    try { return await deps.getJson<T>(path); } catch (e) { if (!missing(e)) throw e; }
    return fromLog();
  }

  /** A conversation's facts from the archive, brought up to date by its row on the board; from the row alone when the archive has none. */
  async function findLively(id: string): Promise<Conversation | undefined> {
    const known = await deps.findConversation(id);
    if (known === undefined && !seen.has(id) && !off) await (first ??= look());
    const row = seen.get(id);
    return row ? conversationOf(row, known) : known;
  }

  /** What the lane calls a session seen running, or ''. */
  const liveTitle = (id: string): string => seen.get(id)?.title ?? '';

  /** Told the id of a session the reader has read, once its log has grown past that. */
  const onGrown = (tell: (id: string) => void): void => { listeners.push(tell); };

  return { lane, liveIds, liveIdsNow, liveTitle, getLively, findLively, onGrown };
}

export const { lane, liveIds, liveIdsNow, liveTitle, getLively, findLively, onGrown } = makeLive({ getJson, findConversation, sifted });
