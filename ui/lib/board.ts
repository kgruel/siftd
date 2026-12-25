// What runs now, as siftd says it: one answer, `GET /api/v1/live`, that everything about running sessions follows from.
//
// It is all here and it is one thing: whoever wants to know what runs reads this board, and the App's poll of it is the
// only one (`lane`, lib/live.ts). It knows nothing of lists and filters, so the sift may read it (`is:live`, and a
// running session is never set aside) while the lane, which reads the sift, is drawn from the same answer.
import { getJson, Refusal } from './http';

/** One session as the server says it is (`GET /api/v1/live`, src/siftd/surface/live.py). */
export interface Wire {
  id: string;
  title: string;
  harness: string;
  workspace: string | null;
  /** What its project is called; null when it is in none. */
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

interface Said { live?: boolean; sessions?: Wire[] }
/** What runs: the sessions, a name for that answer, and their ids. */
export interface Answer { rows: Wire[]; key: string; ids: Set<string> }
const answerOf = (rows: Wire[], key: string): Answer => ({ rows, key, ids: new Set(rows.map((row) => row.id)) });

export interface Board {
  /** What it said last; null before it has said anything. */
  now(): Answer | null;
  /** It has no such board, or will not say. */
  off(): boolean;
  /** It is out of reach, and what it said last stands. */
  lost(): boolean;
  /** Every session seen running since the page opened, as it last was: a reader's copy does not end when the board drops it. */
  seen: ReadonlyMap<string, Wire>;
  look(): Promise<void>;
  /** Once it has been looked at: by whoever asked first. */
  looked(): Promise<void>;
  lookEarly(): void;
  /** Told what each look brought, while `seen` is still as it was before. */
  onLook(tell: (rows: readonly Wire[]) => void): void;
}

export function makeBoard(ask: (path: string) => Promise<unknown>): Board {
  let said: Answer | null = null;
  let off = false, lost = false;
  let first: Promise<void> | null = null;
  const seen = new Map<string, Wire>();
  const listeners: ((rows: readonly Wire[]) => void)[] = [];

  /**
   * Asked before the view does, with the corpus: the first list is then drawn with the lane's room known. Only the
   * question goes early. Its answer is read by the first look, when the App has said what was opened before.
   */
  let early: Promise<unknown> | null = null;
  const lookEarly = (): void => { early = ask('/api/v1/live'); early.catch(() => {}); };

  async function read(): Promise<void> {
    try {
      const asking = early ?? ask('/api/v1/live');
      early = null;
      const answer = await asking as Said | null;
      off = answer?.live !== true;
      lost = false;
      const rows = off ? [] : answer?.sessions ?? [];
      for (const tell of listeners) tell(rows);
      said = answerOf(rows, JSON.stringify(rows));
      for (const row of rows) seen.set(row.id, row);
    } catch (e) {
      // A server that has no such route, or will not say, has no lane; one that is out of reach keeps its last answer, marked.
      if (e instanceof Refusal && e.status < 500) { off = true; said = answerOf([], ''); } else lost = true;
    }
  }

  const look = (): Promise<void> => first = read();
  return { now: () => said, off: () => off, lost: () => lost, seen, look, looked: () => first ?? look(), lookEarly, onLook: (tell) => { listeners.push(tell); } };
}

/** The page's one board. */
export const board = makeBoard(getJson);

/** The ids of what runs now, for `is:live`; the first form answers at once, null before the server has. */
export const liveIdsNow = (): Set<string> | null => board.now()?.ids ?? null;
export const liveIds = async (): Promise<Set<string>> => {
  if (board.now() === null) await board.looked();
  return liveIdsNow() ?? new Set();
};
