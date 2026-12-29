// The stand-in's running sessions (ui/server.ts): `GET /api/v1/live` and `/api/v1/live/:id` as siftd answers them.
// `POST /__live {"step": …}` puts them in a step of the script; at rest there are none, as from a server that does
// not read its machine's logs. `{"say": n}` makes the session L1 say n more things, and `{"notices": n}` puts n
// background tasks' notices, which nobody typed and nothing answered, before its last turn.
import { placedIn, projectOf } from './tools/columns.ts';

type Send = (body: unknown, status?: number) => Response;

interface Session {
  id: string; title: string; harness: string; workspace: string; model: string; state: string; minutes: number; since: string; started_at: string;
  rev: string; turns: number; tokens: number; open_calls: number; running: number; said: string;
  headless?: boolean; parent_id?: string; agent_type?: string; agent_description?: string; tool?: { name: string; input: string };
}

let step = 'off', said = 0, notices = 0;

const session = (over: Partial<Session> & { id: string }): Session => ({
  title: '', harness: 'claude_code', workspace: '/home/ada/code/siftd', model: 'claude-opus-5-6', state: 'working', minutes: 0, since: '2026-11-28T07:00:00Z',
  started_at: '2026-11-28T06:30:00Z', rev: `${step}.${said}.${notices}`, turns: 2, tokens: 1_200_000, open_calls: 0, running: 0, said: '', ...over,
});

const login = (over: Partial<Session> = {}) => session({ id: 'L1', title: 'Mend the flaky login test', ...over });
const agent = (over: Partial<Session> = {}) => session({ id: 'L2', title: 'Read every place the clock is read', parent_id: 'L1', agent_type: 'Explore', agent_description: 'Find the clocks', turns: 1, since: '2026-11-28T07:01:00Z', ...over });
const lamp = (over: Partial<Session> = {}) => session({ id: '01C', title: 'Draw the reading room', workspace: '/home/ada/code/portal', since: '2026-11-28T06:58:00Z', minutes: 3, turns: 5, tokens: 30_000_000, ...over });
const bash = { name: 'Bash', input: 'Run the login tests' };

const STEPS: Record<string, () => Session[] | null> = {
  off: () => null,
  none: () => [],
  working: () => [login({ tool: bash, open_calls: 1 })],
  agents: () => [login({ running: 1, minutes: 1 }), agent({ tool: { name: 'Grep', input: 'Date.now' } }), agent({ id: 'L3', agent_description: 'Read the docs', state: 'ended' })],
  quiet: () => [login({ state: 'quiet', minutes: 6, tool: bash, open_calls: 1 })],
  yours: () => [login({ state: 'ended', minutes: 2, since: '2026-11-28T07:20:00Z', said: 'It waits for the **clock** now.' })],
  asked: () => [login({ state: 'asked', tool: { name: 'AskUserQuestion', input: 'Freeze the clock, or wait?' }, open_calls: 1 })],
  // One the archive holds, long (`/__long`) and with words to find in it.
  long: () => [session({ id: '01A', title: 'Review the sqlite migration before we merge it.', turns: 30, rev: `long.${said}`, tool: bash, open_calls: 1 })],
  two: () => [login({ tool: bash, open_calls: 1 }), lamp({ tool: { name: 'Edit', input: 'room.svg' }, open_calls: 1 })],
  // The one that ran on now waits for you: free, it would come first.
  turned: () => [login({ tool: bash, open_calls: 1 }), lamp({ state: 'ended', minutes: 0, since: '2026-11-28T07:21:00Z', said: 'The lamp is lit.' })],
  // Both wait for you, L1 since later; with one more at work, and a program's run that ended.
  both: () => [
    login({ state: 'ended', minutes: 0, since: '2026-11-28T07:24:00Z', said: 'It waits for the clock now.' }), lamp({ state: 'ended', minutes: 3, since: '2026-11-28T07:21:00Z', said: 'The lamp is lit.' }),
    session({ id: 'L6', title: 'Name the ores', since: '2026-11-28T06:40:00Z', minutes: 22, tool: { name: 'run_command', input: 'make names' } }), session({ id: 'L7', title: 'Sort the mail', state: 'ended', headless: true, minutes: 1 }),
  ],
  many: () => [
    lamp({ state: 'ended', minutes: 4, said: 'The lamp is lit.' }), login({ tool: bash, open_calls: 1 }),
    session({ id: 'L4', title: 'Count the grains', harness: 'codex_cli', model: 'gpt-6.2-astra', workspace: '/home/ada/code/archive', state: 'quiet', minutes: 9, tool: { name: 'exec', input: 'cargo test' } }),
    session({ id: 'L5', title: 'Weigh the pan', harness: 'aider', workspace: '/home/ada/code/lab', state: 'grew', minutes: 1 }),
    session({ id: 'L6', title: 'Name the ores', harness: 'antigravity_cli', model: 'gemini-4-neon', state: 'working', since: '2026-11-28T06:40:00Z', minutes: 22, tool: { name: 'run_command', input: 'make names' } }),
  ],
};

/** L1 as its log stands: a first turn long enough to scroll, and a second it is still writing. */
function transcriptOf(s: Session, content: boolean) {
  const at = (m: number) => `2026-11-28T07:${String(m).padStart(2, '0')}:00Z`;
  const text = (t: number, k: number, body: string) => ({ type: 'text', content: body, event_id: `${s.id}R${t}.${k}` });
  const call = { type: 'tool_call', name: 'shell.execute', count: 1, status: 'pending', tool_call_id: `${s.id}C1`, event_id: `${s.id}R1.0`, ...(content ? { input: JSON.stringify({ command: 'bun test login' }) } : {}) };
  const turn = (t: number, prompt: string, narrative: object[]) => ({ timestamp: at(t), prompt, prompt_id: `${s.id}P${t}`, tokens: { input: 900_000, output: 9_000 }, response_ids: [`${s.id}R${t}.0`], tool_call_ids: t === 1 ? [`${s.id}C1`] : [], narrative });
  return { conversation: {
    id: s.id, title: s.title, resume: `cd ${s.workspace} && claude --resume ${s.id}`, workspace: s.workspace, ...placedIn(s.workspace), model: s.model, started_at: s.started_at, tags: [], total_tokens: s.tokens, total_input_tokens: s.tokens - 9_000, total_output_tokens: 9_000, cost: null,
    turns: [
      turn(0, 'The login test fails one run in five. Why?', Array.from({ length: 24 }, (_, k) => text(0, k, `It reads the clock in place ${k + 1}, and the two readings can fall in different seconds.`))),
      ...Array.from({ length: notices }, (_, k) => ({ timestamp: at(1), prompt: null, injected: `Background command "bun test login ${k + 1}" completed (exit code 0)`, prompt_id: `${s.id}N${k}`, tokens: { input: 0, output: 0 }, narrative: [] })),
      turn(1, 'Mend it.', [text(1, 0, 'I will freeze the clock.'), call, ...Array.from({ length: said }, (_, k) => text(1, k + 1, `Place ${k + 1} is mended.`))]),
    ],
  } };
}

export function liveRoutes(send: Send) {
  return {
    '/__live': async (req: Request) => {
      if (req.method !== 'POST') return send({ error: 'method not allowed' }, 405);
      const body: any = await req.json().catch(() => undefined);
      if (body?.step !== undefined && !Object.hasOwn(STEPS, body.step)) return send({ error: `step is one of ${Object.keys(STEPS).join(', ')}` }, 400);
      if (body?.step !== undefined) step = body.step;
      said = Number(body?.say ?? (step === 'off' ? 0 : said));
      notices = Number(body?.notices ?? (step === 'off' ? 0 : notices));
      return send({ step, say: said, notices });
    },
    '/api/v1/live': () => {
      const sessions = STEPS[step]!();
      return send(sessions === null ? { live: false } : { live: true, window_minutes: 15, sessions: sessions.map((s) => ({ ...s, project: projectOf(s.workspace) })) });
    },
    '/api/v1/live/:id': (req: Request & { params: { id: string } }) => {
      // A log is read whether or not it grew lately: siftd answers for any it has.
      const s = [...(STEPS[step]!() ?? []), login({ state: 'ended' })].find((x) => x.id === req.params.id);
      return s && s.id.startsWith('L') ? send(transcriptOf(s, new URL(req.url).searchParams.get('include_tool_content') === 'true')) : send({ error: 'no log of that session on this machine' }, 404);
    },
  };
}
