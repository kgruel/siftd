// This machine's running sessions: the lane over the list, the ring on a live grain, the `is:live`
// filter, the bar's key to what waits for the person, and the reader's own copy of a session the
// archive has an older cut of, or none.
//
// Everything here follows from one answer, `GET /api/v1/live`, asked by the App every two seconds
// while the page is looked at (and every 15 while it is not, for the count in its title). Asked again
// and told the same, it answers the same, so nothing is drawn; every duration in it is the server's,
// in whole minutes, for the same reason.
//
// Three sources, because the sift reads the board (`is:live`) and the lane reads the sift. `lane` is the
// board: what runs, what waits, the open conversation's state. `drawLane` is told by the sift that a
// list is being drawn, and says in the same answer how many lines the lane has for it, so the two
// change place together. `running` is that lane, for that list, and answers at once.
import type { Result, Sources } from '../app.contract.d.ts';
import { calledOf, conversationNow, findConversation, getJson, Refusal, sifted, splitStack, toConversation, type Conversation, type Sifted } from './corpus';
import { compact, plural } from './format';
import { S } from './field/sim';
import { harnessMark, vendorOf } from './marks';
import { parseFilter, passes, taggedAside } from './filter';
import { plainPassage } from './search';
import { harnessKey } from './table';

type Lane = Result<'lane'>;
type Running = Result<'running'>;
type Line = Running['lines'][number];
type Open = Lane['open'];

/** One session as the server says it is (`GET /api/v1/live`, src/siftd/surface/live.py). */
export interface Wire {
  id: string;
  title: string;
  harness: string;
  workspace: string | null;
  /** What its project is called; null when its log names no folder. */
  project: string | null;
  git_remote: string | null;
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
  /** A program asked (`claude -p`, `codex exec`): nobody is at it, so its turn's end is not a wait for the person. */
  headless?: boolean;
  parent_id?: string;
  branch?: string;
  agent_type?: string;
  agent_description?: string;
  tool?: { name: string; input: string };
}

export interface Deps {
  getJson<T>(path: string): Promise<T>;
  findConversation(id: string): Promise<Conversation | undefined>;
  conversationNow(id: string): Conversation | undefined;
  sifted: typeof sifted;
}
interface Said { live?: boolean; sessions?: Wire[] }

/** A line shows this many of its agents as diamonds, then `+N`; the reader links this many. */
export const DIAMONDS = 8, LINKS = 12;
/** Polls an answer may be held back while grains fly. A field nobody is looking at stops mid-flight, so not for ever. */
const HOLDS = 2;
/** The last few lists drawn: a draft's or a slower sift's answer may never be shown. */
const KEEP = 4;
/** The waits a person has opened are kept across visits, this many. */
const MET = 40;

const NO_OPEN: Open = { id: '', rev: '', state: '', word: '', tool: '', note: '', since: '', agents: [] };
const NO_NEXT: Lane['next'] = { id: '', title: '', turns: 0 };
const UNKNOWN: Lane = { off: false, known: false, lost: false, seq: 0, marks: '', spared: '', open: NO_OPEN, waiting: 0, next: NO_NEXT, met: '' };
const NOTHING: Running = { lines: [], turn: 0, working: 0, quiet: 0, grew: 0, done: 0, held: 0 };
/** The place of a line that left, kept until the list is drawn again: it has no state. */
const BLANK: Line = { id: '', state: '', word: '', since: '', via: '', viaName: '', title: '', workspace: '', tool: '', note: '', child: false, agents: [], agentsMore: 0, agentsSaid: '', model: '', by: '', turns: 0, tokens: '', said: '' };

type Face = 'turn' | 'working' | 'grew' | 'quiet' | 'done';
/** Yours to answer first, then what runs, then what only grew or fell silent, then what ended with nobody to answer it. */
const RANK: Record<Face, number> = { turn: 0, working: 1, grew: 2, quiet: 3, done: 4 };
type Stated = Pick<Wire, 'state' | 'headless' | 'parent_id'>;
/** A turn that ended is the person's only where a person is: an agent hands back to its sender, and a program's run to the program. */
export const faceOf = (row: Stated): Face =>
  (row.state === 'asked' ? 'turn' : row.state !== 'ended' ? row.state : row.headless || row.parent_id !== undefined ? 'done' : 'turn');

export const span = (minutes: number): string => (minutes < 60 ? `${minutes}m` : `${Math.floor(minutes / 60)}h`);

/** The state in words, and how long it has been so where the word does not say it. */
export function wordOf(row: Stated & Pick<Wire, 'minutes'>): { word: string; since: string } {
  switch (row.state) {
    case 'ended': case 'asked': return { word: faceOf(row) === 'done' ? 'done' : 'your turn', since: row.minutes === 0 ? 'now' : `${span(row.minutes)} ago` };
    case 'working': return { word: 'working', since: row.minutes === 0 ? '' : `for ${span(row.minutes)}` };
    case 'quiet': return { word: `quiet ${span(row.minutes)}`, since: '' };
    // All that is known of a harness that does not record the end of a turn: its log grew then.
    case 'grew': return { word: 'active', since: row.minutes === 0 ? 'now' : `${span(row.minutes)} ago` };
  }
}

/** A tool by the last part of its name (`mcp__github__create_issue` is `create_issue`). */
const toolName = (name: string): string => name.split('__').pop() || name;
const projectOf = (row: Wire): string => row.project ?? 'unknown';
const nameOf = (row: Wire): string => calledOf({ title: row.title, agent: row.agent_type ?? '', name: projectOf(row) });
/** An agent beside the session that sent it goes by the task it was given, which says more there than its title: often the first words of a long brief. */
const agentName = (row: Wire): string => cut((row.agent_description ?? '').replace(/\s+/g, ' ').trim() || nameOf(row), 56);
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
  const agentsSaid = agents.length === 0 ? '' : `${plural(agents.length, 'sub-agent')}: ${faces.filter(({ n }) => n > 0).map(({ face, n }) => `${n} ${face}`).join(', ')}`;
  const workspace = projectOf(row), via = harnessKey(row.harness), viaName = harnessMark(row.harness).name;
  const title = nameOf(row);
  return {
    id: row.id, state: faceOf(row), word, since, via, viaName, title, workspace, tool, note,
    child: row.parent_id !== undefined,
    agents: agents.slice(0, DIAMONDS), agentsMore: Math.max(0, agents.length - DIAMONDS), agentsSaid,
    model: row.model ?? 'unknown', by: vendorOf(row.model ?? 'unknown'), turns: row.turns, tokens: compact(row.tokens),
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

/** The lane's order: by state and then the newest. */
export const orderOf = (rows: readonly (Stated & Pick<Wire, 'id' | 'since'>)[]): string[] =>
  [...rows].sort((a, b) => RANK[faceOf(a)] - RANK[faceOf(b)] || (a.since < b.since ? 1 : a.since > b.since ? -1 : a.id < b.id ? -1 : 1)).map((r) => r.id);

/**
 * Which line stands at which place of a lane with room for `room` lines; '' is a line left blank. `now` is
 * what it has, in order; `before` its places as they were. One that left leaves its place blank, and one that
 * begins, or that had no room, takes a blank one; the order is kept among the places taken. While a hand is in
 * the lane (`held`), nothing in it moves or goes: one that left keeps its line, and the rest theirs.
 */
export function placesOf(now: readonly string[], before: readonly string[], room: number, held: boolean): string[] {
  const has = new Set(now), were = new Set(before);
  const places = before.slice(0, room).map((id) => (has.has(id) || held ? id : ''));
  const rest = [...before.slice(room).filter((id) => has.has(id) || held), ...now.filter((id) => !were.has(id))];
  for (let i = 0; i < places.length && rest.length > 0; i++) if (places[i] === '') places[i] = rest.shift()!;
  places.push(...rest);
  if (held) return places;
  let next = 0;
  return places.map((id) => (id === '' ? '' : now[next++]!));
}

/** A session that waits for the person: since when, whether it was seen to begin to, and whether it was opened since. */
export interface Wait { id: string; since: string; came: boolean; minutes: number; met: boolean }
/** One that waited before the page was opened counts while it has for less than this, in minutes. */
export const FRESH = 15;

/**
 * What waits after a look, from what waited before it and the rows as they were and are. A wait is known by
 * when it began, so a session that answered and ended its turn again between two looks waits anew. One that is
 * not on the board has not grown since it was: it waits still. siftd takes it off after a quarter of an hour, and
 * so may never say that it is that old: it is, once it is gone.
 */
export function waitsAfter(before: ReadonlyMap<string, Wait>, was: ReadonlyMap<string, Wire>, rows: readonly Wire[], met: ReadonlyMap<string, string>): Map<string, Wait> {
  const here = new Set(rows.map((row) => row.id));
  const out = new Map([...before].map(([id, w]) => [id, here.has(id) ? w : { ...w, minutes: Math.max(w.minutes, FRESH) }]));
  for (const row of rows) {
    if (faceOf(row) !== 'turn') { out.delete(row.id); continue; }
    const old = before.get(row.id), prior = was.get(row.id);
    if (old?.since === row.since) out.set(row.id, { ...old, minutes: row.minutes });
    else out.set(row.id, { id: row.id, since: row.since, minutes: row.minutes, came: old !== undefined || (prior !== undefined && faceOf(prior) !== 'turn'), met: met.get(row.id) === row.since });
  }
  return out;
}

/** The waits that were opened, as the App keeps them for the next visit: `id@since`, spaces between. */
const metOf = (waits: ReadonlyMap<string, Wait>): string =>
  [...waits.values()].filter((w) => w.met).sort((a, b) => (a.since < b.since ? 1 : -1)).slice(0, MET).map((w) => `${w.id}@${w.since}`).join(' ');

/** Those the bar counts, the one that has waited least first. */
export const counted = (waits: ReadonlyMap<string, Wait>, opened: number): Wait[] =>
  [...waits.values()].filter((w) => !w.met && (w.came || Date.parse(w.since) >= opened || w.minutes < FRESH))
    .sort((a, b) => (a.since < b.since ? 1 : a.since > b.since ? -1 : a.id < b.id ? -1 : 1));

/** With none of those, the one `g` opens: the rows that wait, the one that has waited least first, and round again after the open one. */
function standing(rows: readonly Wire[], openId: string): Wire | undefined {
  const waiting = orderOf(rows.filter((r) => faceOf(r) === 'turn')), id = waiting[(waiting.indexOf(openId) + 1) % waiting.length];
  return id === openId ? undefined : rows.find((r) => r.id === id);
}

/** A running session as a conversation, for a filter to judge and the reader to name: the archive's own facts, brought up to date. */
export function conversationOf(row: Wire, known?: Conversation): Conversation {
  const now = toConversation({
    id: row.id, workspace: row.workspace ?? '', project: row.project, git_remote: row.git_remote, model: row.model ?? 'unknown', harness: row.harness, started_at: row.started_at, ended_at: row.since,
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
  /** What waits for the person; and the waits opened before this page was, as the App keeps them (`metOf`). */
  let waits: Map<string, Wait> = new Map();
  let metBefore: Map<string, string> | null = null;
  /** The lists drawn last, newest last: whose sift each was, and the board it was judged on, with the sessions it lets through. */
  interface Drawing { seq: number; key: string; all: unknown; stack: string; lines: number; on: { key: string; rows: Wire[]; through: Set<string> } | null }
  const drawings: Drawing[] = [];
  let nextSeq = 1, shown = -1;
  let last: { key: string; args: string; page: string; lane: Lane } | null = null;
  let lastRunning: { key: string; seq: number; running: Running } | null = null;
  let heldFor = 0;

  /**
   * Asked before the view does, with the corpus: the first list is then drawn with the lane's room known. Only the
   * question goes early. Its answer is read by the first look, when the App has said what was opened before.
   */
  let early: Promise<Said> | null = null;
  const lookEarly = (): void => { early = deps.getJson<Said>('/api/v1/live'); early.catch(() => {}); };

  async function look(): Promise<void> {
    try {
      const asking = early ?? deps.getJson<Said>('/api/v1/live');
      early = null;
      const said = await asking;
      off = said?.live !== true;
      lost = false;
      const rows = off ? [] : said.sessions ?? [];
      waits = waitsAfter(waits, seen, rows, metBefore ?? new Map());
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

  /** The sessions a sift lets through: a line stands for its agents too, so any of them lets it through. */
  function letThrough(stack: string, s: Pick<Sifted, 'specs' | 'found'>, zone: string, epoch: number, rows: readonly Wire[]): Set<string> {
    const specs = s.specs.slice(0, splitStack(stack).length);
    if (specs.length === 0) return new Set(rows.map((r) => r.id));
    const parents = new Set(rows.map((r) => r.parent_id));
    const through = new Set<string>();
    for (const row of rows) {
      const c = conversationOf(row, deps.conversationNow(row.id));
      const words = `${row.title} ${row.said} ${row.workspace ?? ''}`.toLowerCase();
      const all = specs.every((spec, m) => {
        let found = s.found[m] ?? null;
        // What the archive cannot know of a session it has not read: whether it runs, whom it sent out, and its words.
        if (spec.kind === 'is' && spec.value === 'live') found = new Set([row.id]);
        else if (spec.kind === 'has' && spec.value === 'agents' && parents.has(row.id)) found = new Set([row.id]);
        else if (spec.kind === 'text' && found && spec.value.toLowerCase().split(/\s+/).every((w) => words.includes(w.replaceAll('"', '')))) found = new Set([row.id]);
        return passes(spec, c, epoch, zone, found);
      });
      if (all) through.add(row.id);
    }
    return through;
  }

  const groupsIn = ({ rows, through }: NonNullable<Drawing['on']>) => {
    const roots = rootsOf(rows), kept = roots.filter(({ row, out }) => [row, ...out].some((r) => through.has(r.id)));
    return { kept, held: roots.length - kept.length };
  };

  /**
   * The sift is drawing a list: how many lines the lane has for it (-1: the server has not said yet), and that
   * list's number, by which `running` answers for it. The same sift over the same archive, asked again because a
   * letter was typed or the window changed, is the same list: the lane's room is not settled again for that. So is
   * the list that stays while a filter waits for the server (`s` null): it is the last one drawn.
   */
  function drawLane(stack: string, order: string, s: Sifted | null, zone: string, epoch: number): { laneSeq: number; laneLines: number } {
    const key = `${stack}\n${order}`, before = drawings[drawings.length - 1];
    if (s === null) return { laneSeq: before?.seq ?? 0, laneLines: before?.lines ?? -1 };
    if (before?.key === key && before.all === s.all) return { laneSeq: before.seq, laneLines: before.lines };
    const now = board, on = now && { ...now, through: letThrough(stack, s, zone, epoch, now.rows) };
    const drawing: Drawing = { seq: nextSeq++, key, all: s.all, stack, lines: on ? groupsIn(on).kept.length : -1, on };
    drawings.push(drawing);
    if (drawings.length > KEEP) drawings.shift();
    return { laneSeq: drawing.seq, laneLines: drawing.lines };
  }

  /** Judge the lists that may be on the page by the board as it stands. */
  async function judge(zone: string, epoch: number): Promise<void> {
    const now = board;
    for (const d of new Set([drawings.find((x) => x.seq === shown), drawings[drawings.length - 1]])) {
      if (!d || !now || d.on?.key === now.key) continue;
      const s = splitStack(d.stack).length === 0 ? { specs: [], found: [] } : await deps.sifted(d.stack, '', epoch, zone);
      d.on = { ...now, through: letThrough(d.stack, s, zone, epoch, now.rows) };
    }
  }

  function openOf(id: string, rows: readonly Wire[]): Open {
    const row = rows.find((r) => r.id === id);
    if (id === '' || row === undefined) return NO_OPEN;
    const out = rows.filter((r) => r.parent_id === id);
    const agents = [...out].sort((a, b) => RANK[faceOf(a)] - RANK[faceOf(b)] || (a.id < b.id ? -1 : 1)).slice(0, LINKS)
      .map((a) => ({ id: a.id, state: agentFace(a), name: agentName(a), word: wordOf(a).word }));
    return { id, rev: row.rev, state: faceOf(row), ...wordOf(row), ...doing(row, out), agents };
  }

  /** The board as it stands, for the conversation that is open. */
  function answer([openId, , epoch, page]: Parameters<Sources['lane']>[0], args: string): Lane {
    if (board === null) return { ...UNKNOWN, lost };
    // What is open in front of the person is not waiting to be found.
    const open = page === 'hidden' ? undefined : waits.get(openId);
    if (open) open.met = true;
    const { rows } = board, spared = rows.filter((r) => { const c = deps.conversationNow(r.id); return c !== undefined && taggedAside(c); }).map((r) => r.id).sort().join(' ');
    const waiting = off ? [] : counted(waits, epoch), met = metOf(waits);
    const key = off ? 'off' : JSON.stringify([openId, lost, board.key, spared, waiting.map((w) => w.id), met]);
    if (last?.key !== key) {
      const next = waiting[0] ? seen.get(waiting[0].id) : standing(rows, openId);
      last = { key, args, page, lane: {
        off, known: true, lost, seq: (last?.lane.seq ?? 0) + 1, marks: rows.map((r) => r.id).sort().join(' '), spared, open: openOf(openId, rows),
        waiting: waiting.length, next: next ? { id: next.id, title: nameOf(next), turns: next.turns } : NO_NEXT, met,
      } };
    }
    last.args = args; last.page = page;
    return last.lane;
  }

  const lane: Sources['lane'] = (given) => {
    const [openId, zone, epoch, page, met] = given;
    metBefore ??= new Map(met.split(' ').filter((x) => x !== '').map((x) => x.split('@') as [string, string]));
    const args = JSON.stringify(given), again = last?.args === args;
    // Another conversation is no news: the board is as it was, and the answer lands with the question. The page come back to is.
    if (last && !again && !(last.page === 'hidden' && page !== 'hidden')) return answer(given, args);
    return (async () => {
      await (first = look());
      // News in the middle of a flight would stall it; the next poll brings it. A flight is on the pan, where nothing is open.
      if (again && last && !off && openId === '' && S.awakeN > 0 && heldFor < HOLDS) { heldFor++; return last.lane; }
      heldFor = 0;
      await judge(zone, epoch);
      return answer(given, args);
    })();
  };

  /** The lane of one list drawn: its lines at their places, for as many as it has room, and what the sift lets through and holds. */
  const running: Sources['running'] = ([seq, room, , hand]) => {
    shown = seq;
    const on = off ? null : drawings.find((d) => d.seq === seq)?.on;
    if (!on) return lastRunning?.key === '' ? lastRunning.running : (lastRunning = { key: '', seq, running: { ...NOTHING } }).running;
    const key = JSON.stringify([seq, room, hand, on.key]);
    if (lastRunning?.key === key) return lastRunning.running;
    const { kept, held } = groupsIn(on), groups = new Map(kept.map((g) => [g.row.id, g]));
    const before = lastRunning?.seq === seq ? lastRunning.running.lines : [];
    const lines = placesOf(orderOf(kept.map((g) => g.row)), before.map((l) => (l.state === '' ? '' : l.id)), room, hand)
      .map((id, i) => { const g = groups.get(id); return g ? lineOf(g.row, g.out) : before.find((l) => l.id === id) ?? { ...BLANK, id: `blank-${i}` }; });
    const count = (face: Face) => kept.filter((g) => faceOf(g.row) === face).length;
    lastRunning = { key, seq, running: { lines, turn: count('turn'), working: count('working'), quiet: count('quiet'), grew: count('grew'), done: count('done'), held } };
    return lastRunning.running;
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

  /** Told the id of a session the reader has read, once its log has grown past that. */
  const onGrown = (tell: (id: string) => void): void => { listeners.push(tell); };

  return { lane, lookEarly, drawLane, running, liveIds, liveIdsNow, getLively, findLively, onGrown };
}

export const { lane, lookEarly, drawLane, running, liveIds, liveIdsNow, getLively, findLively, onGrown } = makeLive({ getJson, findConversation, conversationNow, sifted });
