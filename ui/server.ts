import { liveRoutes } from './server-live.ts';
import { wave2 } from './server-wave2.ts';
import { EVERY_VISIBLE, answerColumns, placedIn, projectOf } from './tools/columns.ts';
import { filesFilter, namesLike } from './tools/standin-files.ts';
import { lookInside, passageOf, placesOf, resumeOf, termsOf } from './tools/standin-search.ts';
const PORT = Number(process.env.PORT ?? new URL(process.env.SIFTD_API ?? 'http://127.0.0.1:8793').port);

interface Fixture {
  id: string; harness: string; workspace: string; model: string; started_at: string; prompts: number; tokens: number; cost: number | null; tags: string[]; opening: string; reply: string; title?: string;
  /** Its first prompt as the log has it, when that is not its opening: a harness's own come first. */
  first?: string;
  parent?: string; agent_type?: string; agent_description?: string; branch?: string;
}

/** A command typed at the harness, and what it printed, as Claude Code logs them. */
const EFFORT = `<command-name>/effort</command-name>\n            <command-message>effort</command-message>\n            <command-args>med</command-args>\n<local-command-stdout>Set the effort to \u001b[1mmedium\u001b[22m\n${['Low', 'Medium', 'High', 'The wick is trimmed at each'].map((l, i) => `  ${i + 1}. ${l}`).join('\n')}</local-command-stdout>`;

const CORPUS: Fixture[] = [
  { id: '01A', harness: 'claude_code', workspace: '/home/ada/code/siftd', model: 'claude-fable-5-2', started_at: '2026-11-20T10:00:00Z', prompts: 3, tokens: 12_000_000, cost: 9.5, tags: ['review'], branch: 'main', opening: 'Review the sqlite migration before we merge it.', reply: 'The **sqlite** migration is safe to merge. I checked `schema.sql` and the backup path.' },
  { id: '01B', harness: 'codex_cli', workspace: '/home/ada/code/siftd', model: 'gpt-6.2-astra', started_at: '2026-11-19T09:00:00Z', prompts: 1, tokens: 800_000, cost: 0.4, tags: [], parent: '01A', agent_type: 'Explore', agent_description: 'Survey the adapters', opening: 'Rename the adapter interface.', reply: 'Renamed across four adapters.' },
  { id: '01C', harness: 'claude_code', workspace: '/home/ada/code/portal', model: 'claude-opus-5-5', started_at: '2026-11-18T09:00:00Z', prompts: 5, tokens: 30_000_000, cost: 22, tags: [], branch: 'feat/reading-room', opening: 'Draw the reading room for the portal.', first: EFFORT, reply: 'Here is the reading room, with a lamp.' },
  { id: '01D', harness: 'antigravity_cli', workspace: '/home/ada/code/portal', model: 'gemini-4-neon', started_at: '2026-11-17T09:00:00Z', prompts: 2, tokens: 400_000, cost: null, tags: [], opening: 'Does the sqlite cache survive a restart?', reply: 'Yes: the sqlite cache is on disk.' },
  { id: '01E', harness: 'codex_cli', workspace: '/home/ada/code/archive', model: 'gpt-6.2-astra', started_at: '2026-11-16T09:00:00Z', prompts: 0, tokens: 90_000, cost: 0.1, tags: [], opening: '', reply: 'Indexed nothing new.' },
];

/** 01A as a session of a bigger swarm (`/__kin`): two more agents of its own, one with failed calls; and what its last turn then does and says. */
const KIN: Fixture[] = [
  { id: 'K01', harness: 'claude_code', workspace: '/home/ada/code/siftd', model: 'claude-opus-5-5', started_at: '2026-11-20T10:05:00Z', prompts: 1, tokens: 2_000_000, cost: 3, tags: [], parent: '01A', agent_type: 'workflow-subagent', agent_description: 'find:docs', opening: 'You are one of a survey. Read every page of the docs and say what is stale.', reply: 'Two pages are stale.' },
  { id: 'K02', harness: 'claude_code', workspace: '/home/ada/code/siftd', model: 'claude-opus-5-5', started_at: '2026-11-20T12:10:00Z', prompts: 1, tokens: 1_000_000, cost: 5, tags: [], parent: '01A', agent_type: 'workflow-subagent', agent_description: 'critic', opening: 'You are one of a survey. Read what the others found and say what is wrong with it.', reply: 'One finding does not stand.\n\n| page | what is said of it |\n|---|---|\n| `guide.md` | stale |\n| index.md | **sound**, whatever K01 says |\n\nThe rest does.' },
];
/** Any number more of them, each begun a second after the last. */
const more = (n: number): Fixture[] => Array.from({ length: n }, (_, i) => ({ ...KIN[1]!, id: `K${100 + i}`, started_at: new Date(Date.parse(KIN[1]!.started_at) + 1000 * (i + 1)).toISOString(), agent_description: `verify:${i + 1}`, cost: 0.01 }));
let sent: Fixture[] = [];

let EXTRA: Fixture[] = [], none = false;
const MODELS: [string, string][] = [['claude_code', 'claude-opus-5-5'], ['claude_code', 'claude-opus-5-5'], ['codex_cli', 'gpt-6.2-astra'], ['antigravity_cli', 'gemini-4-neon'], ['codex_cli', 'gpt-6.2-astra']];
function extras(n: number): Fixture[] {
  const t0 = Date.parse('2026-11-27T00:00:00Z');
  return Array.from({ length: n }, (_, i) => {
    const [harness, model] = MODELS[i % 5]!;
    return {
      id: `X${String(i).padStart(5, '0')}`, harness, workspace: `/home/ada/code/${['siftd', 'portal', 'archive', 'lab'][i % 4]}`, model,
      started_at: new Date(t0 - ((i * 7919) % 960) * 3_600_000 - (i % 60) * 60_000).toISOString().replace('.000Z', 'Z'), prompts: 1 + (i % 4),
      tokens: 20_000 + ((i * 104729) % 9_000_000), cost: i % 9 === 4 ? null : Math.round((0.02 + ((i * 6007) % 100003) / 997) * 100) / 100, tags: [],
      opening: `Bulk conversation ${i}`, reply: 'Done.',
    };
  });
}
/** `n` conversations a machine launched one after another, five minutes apart, with the same words but for the last. */
const batch = (n: number): Fixture[] => Array.from({ length: n }, (_, i) => ({
  id: `R${String(i).padStart(2, '0')}`, harness: 'claude_code', workspace: '/home/ada/code/lab', model: 'claude-opus-5-5', started_at: new Date(Date.parse('2026-11-21T10:00:00Z') + i * 300_000).toISOString().replace('.000Z', 'Z'),
  prompts: 1, tokens: 40_000, cost: 0.2, tags: [], opening: `Read the assignment for this shard and answer it in JSON, one object a line: ${i}`, reply: 'Answered.',
}));

/** `n` conversations siftd tagged as noise (lib/filter.ts ASIDE_TAGS): a harness's warm-ups, and the last of three or more a prompt that got no reply. */
const noise = (n: number): Fixture[] => Array.from({ length: n }, (_, i) => ({
  id: `N${String(i).padStart(2, '0')}`, harness: 'claude_code', workspace: '/home/ada/code/siftd', model: 'claude-haiku-4-5', started_at: new Date(Date.parse('2026-11-24T10:00:00Z') + i * 3_600_000).toISOString().replace('.000Z', 'Z'),
  prompts: 1, tokens: 900, cost: 0.001, tags: [i > 1 && i === n - 1 ? 'siftd:unanswered' : 'siftd:warmup'], opening: i > 1 && i === n - 1 ? 'Reply with the single word: ok' : 'Warmup', reply: 'Ready to help with sqlite.',
}));

interface Call { id: string; name: string; status: string; input: object; result: object; stdout?: string; agent?: string }
interface Turn { prompt: string | null; injected?: string; thinking: string; calls: Call[]; text: string }

const TURNS: Record<string, number> = { '01A': 3, '01C': 2 };

/** 01D begun as Claude Code begins one after `/clear` (`/__quiet`): two turns nobody said anything in, then a prompt that was pasted, with a line typed after it. */
let quiet = false;
/** Whose each is, by its id's last letter, once the archive is two people's (`/__fixture`, `people`); 01E is nobody's. */
let people = false;
const ownerOf = (c: Fixture) => (!people || c.id.endsWith('E') ? {} : { owner: c.id.endsWith('C') || c.id.endsWith('D') ? 'bob' : 'ada' });
/**
 * What people said of projects (`/__fixture`, `projects`): 01D is in `lamp` though it ran in portal's folder, 01E ran in no
 * repository, 01B's project is a guess, and all of siftd is tagged `client`. A tag taken off one of them stays off it.
 */
let spokenFor = false;
const OFF = new Set<string>();
/** With them, 01C is a copy that only the server `work` has given. */
const cameOf = (c: Fixture): object => (spokenFor && c.id === '01C' ? { came_from: { server: 'work', device: 'laptop' } } : {});
/** Portal's git remote then, which is said to be nowhere else. */
const remoteOf = (c: Fixture): string | null => (spokenFor && c.workspace.endsWith('/portal') ? 'git@github.com:ada/portal.git' : null);
const ranIn = (c: Fixture) => ({ folder: c.workspace, repository: remoteOf(c) === null ? null : 'github.com/ada/portal' });
/** What was said of projects since (`POST /api/v1/projects/…`), of conversations by id, and of folders and repositories' addresses. `/__fixture` forgets it. */
const SAID = new Map<string, string>(), RULES = new Map<string, string>();
/** The project that this siftd is not to hear of (`/__fixture`, `unheard`): that something else is said is all it knows. */
let unheard = '';
const named = (project: string): string | null => (project === unheard ? null : project);
const senderOf = (c: Fixture): Fixture | undefined => CORPUS.find((x) => x.id === c.parent);
function saidOf(c: Fixture) {
  for (let one: Fixture | undefined = c; one; one = senderOf(one)) {
    if (SAID.has(one.id)) return { project: named(SAID.get(one.id)!), project_by: 'said', ...(one === c ? {} : { project_from: { conversation: one.id } }), project_tags: [] };
  }
  for (const [kind, top] of Object.entries(ranIn(c))) {
    for (let at = top ?? ''; at !== ''; at = at.slice(0, Math.max(0, at.lastIndexOf('/')))) {
      if (RULES.has(at)) return { project: named(RULES.get(at)!), project_by: 'place', project_from: { [kind]: at }, project_tags: [] };
    }
  }
  return null;
}
function placeOf(c: Fixture) {
  const said = saidOf(c);
  if (said) return said;
  if (!spokenFor) return placedIn(c.workspace);
  if (c.id === '01E') return { project: null, project_by: null, project_tags: [] };
  if (projectOf(c.workspace) !== 'siftd') return placedIn(c.workspace);
  return { ...placedIn(c.workspace), ...(c.id === '01B' ? { project_by: 'sender', project_from: { conversation: '01A' } } : {}), project_tags: OFF.has(`${c.id} client`) ? [] : ['client'] };
}
const tagsOn = (c: Fixture): string[] => [...new Set([...c.tags, ...placeOf(c).project_tags])].sort();
const silent = (turn: Partial<Turn>): Turn => ({ prompt: null, thinking: '', calls: [], text: '', ...turn });
function turnsOf(c: Fixture): Turn[] {
  if (!quiet || c.id !== '01D') return spokenOf(c);
  return [
    silent({ injected: 'local command caveat' }), silent({ prompt: '<command-name>/clear</command-name>\n<command-message>clear</command-message>\n<command-args></command-args>' }),
    ...spokenOf(c).map((turn) => ({ ...turn, prompt: `<pasted_content id="q1">\n${turn.prompt}\n</pasted_content id="q1">\n\nAnswer in a line.` })),
  ];
}

function spokenOf(c: Fixture): Turn[] {
  const n = TURNS[c.id] ?? 1;
  return Array.from({ length: n }, (_, t) => {
    const id = (k: number) => `${c.id}T${t}C${k}`;
    const call = (k: number, name: string, input: object, content: string, status = 'success'): Call =>
      ({ id: id(k), name, status, input, result: { content }, ...(name === 'shell.execute' ? { stdout: content } : {}) });
    let calls: Call[] = [];
    if (t === 0) calls = [
      call(0, 'shell.execute', { command: 'sqlite3 db .schema', description: 'Show the schema' }, 'CREATE TABLE conversations (...);'),
      call(1, 'shell.execute', { command: 'ls backups' }, 'a.db\nb.db'),
      call(2, 'file.read', { file_path: '/home/ada/code/siftd/schema.sql' }, 'CREATE TABLE ...'),
    ];
    else if (c.id === '01A' && t === 1) calls = [
      call(0, 'shell.execute', { command: 'pytest tests/test_migration.py' }, 'FAILED tests/test_migration.py::test_backup', 'error'),
      call(1, 'search.grep', { pattern: 'backup_path', path: 'src' }, 'src/migrate.py:12: backup_path'),
    ];
    else if (c.id === '01A' && t === 2) calls = [
      call(0, 'file.edit', { file_path: 'src/migrate.py', old_string: 'a', new_string: 'b' }, 'edited'),
      ...(sent.length > 0 ? [{ ...call(1, 'task.spawn', { description: 'critic' }, 'agentId: K02'), agent: 'K02' }, call(2, 'task.spawn', { description: 'Sweep the attic' }, 'Swept.')] : []),
    ];
    else if (c.id === '01C') calls = [
      call(0, 'file.read', { file_path: 'room.svg' }, '<svg/>'),
      call(1, 'file.read', { file_path: 'lamp.svg' }, '<svg/>'),
    ];
    if (c.id === 'K01') calls = calls.map((k, i) => (i < 2 ? { ...k, status: 'error' } : k));
    return {
      prompt: t === 0 ? c.first ?? (c.opening || null) : `Follow-up question ${t + 1}.`,
      thinking: c.id === '01A' && t === 0 ? 'The migration touches the backup path; check it first.' : '',
      calls,
      text: t === 0 ? c.reply : `Follow-up ${t + 1} answered.`,
    };
  });
}

const stamp = (c: Fixture, t: number) => new Date(Date.parse(c.started_at) + t * 3_600_000).toISOString().replace('.000Z', 'Z');

function narrativeOf(c: Fixture, turn: Turn, t: number, thinking: boolean, content: boolean) {
  const out: object[] = [];
  const block = (type: string, body: object) => out.push({ type, ...body, event_id: `${c.id}R${t}`, block_id: `${c.id}B${t}-${out.length}` });
  if (thinking && turn.thinking) block('thinking', { content: turn.thinking });
  if (content) {
    for (const k of turn.calls) block('tool_call', { name: k.name, count: 1, status: k.status, input: JSON.stringify(k.input), result: JSON.stringify(k.result), tool_call_id: k.id, ...(k.agent ? { agent_id: k.agent } : {}) });
  } else {
    for (let i = 0; i < turn.calls.length;) {
      let j = i;
      while (j + 1 < turn.calls.length && turn.calls[j + 1]!.name === turn.calls[i]!.name && turn.calls[j + 1]!.status === turn.calls[i]!.status) j++;
      const run = turn.calls.slice(i, j + 1);
      out.push({ type: 'tool_call', name: run[0]!.name, count: run.length, status: run[0]!.status, ...(run.length === 1 ? { tool_call_id: run[0]!.id } : {}), event_id: `${c.id}R${t}` });
      i = j + 1;
    }
  }
  block('text', { content: turn.text });
  return out;
}

function turnJson(c: Fixture, turn: Turn, t: number, thinking: boolean, content: boolean) {
  return {
    timestamp: stamp(c, t),
    prompt: turn.prompt, ...(turn.injected ? { injected: turn.injected } : {}),
    ...(turn.prompt ? { prompt_id: `${c.id}P${t}`, } : { preamble: true }),
    tokens: { input: Math.round(c.tokens * 0.9 / (TURNS[c.id] ?? 1)), output: Math.round(c.tokens * 0.1 / (TURNS[c.id] ?? 1)) },
    response_ids: [`${c.id}R${t}`],
    tool_call_ids: turn.calls.map((k) => k.id),
    narrative: narrativeOf(c, turn, t, thinking, content),
  };
}


const CORS = {
  'access-control-allow-origin': '*',
  'access-control-allow-headers': 'content-type',
  'access-control-allow-methods': 'GET, POST, OPTIONS',
  'access-control-expose-headers': 'content-disposition',
};
const send = (body: unknown, status = 200) => Response.json(body, { status, headers: CORS });
const places = (c: Fixture) => placesOf(turnsOf(c).map((turn, t) => turnJson(c, turn, t, true, true)));
/** All that an id fits: the one of that id, or of the id it has on its owner's machine (`own-01A`); else those it is the beginning of. */
function fitting(id: string): Fixture[] {
  const one = CORPUS.find((x) => x.id === id || `own-${x.id}` === id);
  return one ? [one] : id.length >= 2 ? CORPUS.filter((x) => x.id.startsWith(id)) : [];
}
const find = (id: string) => fitting(id)[0];

const shellTag = (command: string) => (/^(git)\b/.test(command) ? 'shell:vcs' : /^pytest|^bun test/.test(command) ? 'shell:test' : /^sqlite3/.test(command) ? 'shell:db' : /^ls|^cat/.test(command) ? 'shell:file' : 'shell:shell');

function toolFacts(c: Fixture) {
  const calls: Record<string, number> = {}, errors: Record<string, number> = {}, tags: Record<string, number> = {};
  for (const k of turnsOf(c).flatMap((t) => t.calls)) {
    calls[k.name] = (calls[k.name] ?? 0) + 1;
    if (k.status === 'error') errors[k.name] = (errors[k.name] ?? 0) + 1;
    if (k.name === 'shell.execute') { const tag = shellTag(String((k.input as any).command ?? '')); tags[tag] = (tags[tag] ?? 0) + 1; }
  }
  const ranked = (m: Record<string, number>) => Object.fromEntries(Object.entries(m).sort((a, b) => b[1] - a[1]));
  return { calls: ranked(calls), errors: ranked(errors), tags: ranked(tags) };
}

function economyOf(c: Fixture) {
  const input = Math.round(c.tokens * 0.9), read = Math.round(input * 0.9), written = Math.round(input * 0.05);
  const tiered = c.harness === 'claude_code';
  const part = (share: number) => (c.cost === null ? null : Math.round(c.cost * share * 1e6) / 1e6);
  return {
    input_tokens: input, cache_read_tokens: read, cache_creation_tokens: written,
    cache_creation_5m_tokens: tiered ? Math.round(written * 0.6) : null, cache_creation_1h_tokens: tiered ? written - Math.round(written * 0.6) : null,
    output_tokens: c.tokens - input, reasoning_tokens: c.harness === 'codex_cli' ? Math.round((c.tokens - input) * 0.25) : null,
    cost_uncached_input: part(0.1), cost_cache_read: part(0.2), cost_cache_write: part(0.2), cost_output: part(0.5), cache_dividend: part(3),
  };
}

const endedAt = (c: Fixture) => new Date(Date.parse(c.started_at) + (Math.max(1, c.prompts) * 40 + 7) * 60_000).toISOString().replace('.000Z', 'Z');

/** What its harness called it, else how it opens, else the task it was given. */
const titleOf = (c: Fixture) => c.title ?? (c.opening || c.agent_description || '');

const summary = (c: Fixture, visible: string[]) => {
  const tools = visible.includes('timing') ? toolFacts(c) : null;
  return {
    id: c.id, workspace: c.workspace, project: placeOf(c).project, ...ownerOf(c), model: c.model, started_at: c.started_at, prompts: c.prompts, responses: 1,
    tokens: c.tokens, cost: c.cost, tags: tagsOn(c),
    ...(visible.includes('opening') ? { ...(c.opening ? { opening: c.opening } : { preamble: true }), title: titleOf(c) } : {}),
    ...(visible.includes('harness') ? { harness: c.harness } : {}), ...(visible.includes('remote') ? { git_remote: remoteOf(c) } : {}),
    ...(visible.includes('lineage') && c.parent ? {
      parent_id: c.parent, links: [{ kind: 'subagent', parent_id: c.parent }],
      ...(c.agent_type ? { agent_type: c.agent_type } : {}), ...(c.agent_description ? { agent_description: c.agent_description } : {}),
    } : {}),
    ...(tools ? {
      ended_at: endedAt(c), ...(c.branch ? { branch: c.branch } : {}),
      error_count: Object.values(tools.errors).reduce((n, k) => n + k, 0), tool_calls: tools.calls, tool_errors: tools.errors, tool_tags: tools.tags,
    } : {}),
    ...(visible.includes('economy') ? economyOf(c) : {}),
  };
};

function detail(c: Fixture, q: URLSearchParams) {
  const thinking = q.get('include_thinking') === 'true';
  const content = q.get('include_tool_content') === 'true';
  let turns = turnsOf(c).map((turn, t) => ({ t, turn }));
  if (q.get('anchor')) {
    if (q.get('anchor') !== 'at_turn') return send({ error: 'unsupported anchor in this stand-in' }, 400);
    const at = Number(q.get('anchor_value'));
    if (!Number.isInteger(at) || at < 0 || at >= turns.length) return send({ error: `turn ${q.get('anchor_value')} out of range` }, 400);
    const from = at + Number(q.get('window_start') ?? 0), to = at + Number(q.get('window_end') ?? 0);
    turns = turns.filter(({ t }) => t >= from && t <= to);
  }
  const input = Math.round(c.tokens * 0.9);
  return send({ conversation: {
    id: c.id, title: titleOf(c), workspace: c.workspace, ...placeOf(c), ran_in: ranIn(c), ...cameOf(c), ...ownerOf(c), model: c.model, started_at: c.started_at, tags: tagsOn(c), ...resumeOf(c, c.parent !== undefined),
    total_tokens: c.tokens, total_input_tokens: input, total_output_tokens: c.tokens - input, cost: c.cost,
    token_coverage: { responses: 1, with_input: 1, with_output: 1, with_tokens: 1 },
    turns: turns.map(({ t, turn }) => turnJson(c, turn, t, thinking, content)),
  } });
}

/** A conversation as a file, named as siftd names it. */
const markdownOf = (c: Fixture) => new Response(`# ${titleOf(c)}\n`, { headers: {
  ...CORS, 'content-type': 'text/markdown; charset=utf-8', 'content-disposition': `attachment; filename*=UTF-8''${encodeURIComponent(`${c.started_at.slice(0, 10)} ${titleOf(c)}.md`)}`,
} });

function event(id: string) {
  for (const c of CORPUS) {
    const turns = turnsOf(c);
    for (let t = 0; t < turns.length; t++) {
      const k = turns[t]!.calls.find((x) => x.id === id);
      if (!k) continue;
      const at = Date.parse(stamp(c, t));
      return send({
        id: k.id, kind: 'tool_call', conversation_id: c.id, parent_id: `${c.id}R${t}`, external_id: `toolu_${k.id}`, timestamp: new Date(at).toISOString(), tags: [],
        conversation: { id: c.id, started_at: c.started_at, workspace: c.workspace, project: placeOf(c).project, model: c.model },
        tool_call: {
          tool_name: k.name, status: k.status, input: JSON.stringify(k.input), result: JSON.stringify(k.result),
          attributes: { completed_at: new Date(at + 340).toISOString(), ...(k.stdout ? { stdout: k.stdout } : {}) },
        },
      });
    }
  }
  return send({ error: `event not found: ${id}` }, 404);
}

async function applyTag(req: Request) {
  const body: any = await req.json().catch(() => undefined);
  if (body === null || typeof body !== 'object' || Array.isArray(body)) return send({ error: 'request body must be a JSON object' }, 400);
  if (body.action !== 'apply' && body.action !== 'remove') return send({ error: `unsupported action: ${body.action}` }, 400);
  if (!Array.isArray(body.tags) || body.tags.length === 0 || !body.tags.every((t: unknown) => typeof t === 'string' && t.trim() !== '')) return send({ error: 'tags must be a non-empty list of names' }, 400);
  if (body.entity_type !== 'conversation') return send({ error: `unsupported entity_type: ${body.entity_type}` }, 400);
  if (typeof body.entity_id !== 'string' || body.entity_id === '') return send({ error: 'entity_id or last required' }, 400);
  const c = find(body.entity_id);
  if (!c) return send({ error: 'no matching entities found' }, 404);
  const results = body.tags.map((tag: string) => {
    const has = tagsOn(c).includes(tag);
    if (body.action === 'apply') { OFF.delete(`${c.id} ${tag}`); if (!tagsOn(c).includes(tag)) c.tags.push(tag); return { tag, status: 'applied', count: 1 }; }
    if (has) { c.tags = c.tags.filter((x) => x !== tag); OFF.add(`${c.id} ${tag}`); }
    return has ? { tag, status: 'removed', count: 1 } : { tag, status: 'not_found', count: 0 };
  });
  return send({ action: body.action, results });
}

/**
 * Who asks (`/__erase`): nobody by name, as where nobody signs in, or ada, who may erase her `own`, or reads alone (`none`).
 * And what stands in the way of erasing: `old_database`, `shared_log`, `late` (the index does not follow), `slow`, `mute` (it cannot say so before), '' for nothing.
 */
const CALLER = { name: null as string | null, tag: true, erase: 'any', project: 'any', keptBy: [] as string[] }, NOTHING_GONE: Fixture[] = [];
let way = '', gone = NOTHING_GONE;
const sentBy = (id: string): Fixture[] => CORPUS.filter((c) => c.parent === id).flatMap((c) => [c, ...sentBy(c.id)]);

const inTheWay = () => (way === 'old_database' ? { error: 'it is only in the database of siftd 0.17', kind: way } : way === 'shared_log' ? { error: 'its harness keeps 40 other conversations in the same file', kind: way, total: 40 } : null);
/** What erasing it would meet. A siftd that cannot say (`mute`) has no such route. */
function erasureOf(id: string) {
  const c = find(id);
  if (!c || way === 'mute') return send({ error: 'conversation not found' }, 404);
  const agents = sentBy(c.id).length;
  return send({ agents, also_kept_by: CALLER.keptBy, refused: inTheWay() ?? (agents > 0 ? { error: `it sent ${agents} agents`, kind: 'has_agents', total: agents } : null) });
}

async function eraseOne(req: Request, id: string) {
  const body: any = await req.json().catch(() => undefined), c = find(id);
  if (body === null || typeof body !== 'object' || (body.agents !== undefined && typeof body.agents !== 'boolean')) return send({ error: 'the body is {"agents"?: true or false, "reason"?: text}' }, 400);
  if (!c) return send({ error: 'conversation not found' }, 404);
  if (CALLER.erase === 'none' || (CALLER.erase === 'own' && (ownerOf(c) as { owner?: string }).owner !== CALLER.name)) return send({ status_code: 403, detail: 'only its owner or an admin may erase a conversation' }, 403);
  const agents = sentBy(c.id);
  if (agents.length > 0 && body.agents === undefined) return send({ error: `it sent ${agents.length} agents`, kind: 'has_agents', total: agents.length }, 409);
  if (inTheWay()) return send(inTheWay(), 409);
  if (way === 'slow') await released();
  const erased = body.agents ? [c, ...agents] : [c];
  if (way !== 'late') {
    gone = [...gone, ...erased];
    for (const one of erased) CORPUS.splice(CORPUS.indexOf(one), 1);
  }
  return send({ erased: erased.map((one) => one.id), in_old_database: [], also_kept_by: CALLER.keptBy, indexed: way !== 'late', reason: body.reason ?? '' });
}

/** Says of conversations, or of a folder or a repository, which project they are in; or with null takes that back. */
async function sayProject(req: Request, of: string) {
  const body: any = await req.json().catch(() => undefined), project = body?.project, all = [...CORPUS, ...EXTRA];
  if (project !== null && (typeof project !== 'string' || project === '' || project !== project.trim())) return send({ error: 'project must be a name, or null to take back what was said' }, 400);
  if (CALLER.project === 'none') return send({ status_code: 403, detail: 'this caller may read and nothing else' }, 403);
  const before = all.map((c) => placeOf(c).project), say = (to: Map<string, string>, key: string) => { const was = to.get(key) ?? null; if (project === null) to.delete(key); else to.set(key, project); return was === project ? 0 : 1; };
  let changed = 0, told: Fixture[] = [];
  if (of === 'conversations') {
    told = (Array.isArray(body.conversations) ? body.conversations : []).map(find);
    if (told.length === 0 || told.some((c) => !c)) return send({ error: 'no conversation is called that, so nothing was said of any' }, 404);
    if (CALLER.project === 'own' && told.some((c) => (ownerOf(c) as { owner?: string }).owner !== CALLER.name)) return send({ status_code: 403, detail: 'only its owner may say which project a conversation is in' }, 403);
    if (way === 'slow') await released();
    for (const c of told) changed += say(SAID, c.id);
  } else {
    if ((typeof body.folder === 'string') === (typeof body.repository === 'string')) return send({ error: 'name a folder or a repository, one of them' }, 400);
    const place: string = body.folder ?? body.repository, was = RULES.get(place);
    changed = say(RULES, place);
    if (body.dry_run) {
      const mine = (c: Fixture) => CALLER.project !== 'own' || (ownerOf(c) as { owner?: string }).owner === CALLER.name, from = new Map<string | null, number>();
      all.forEach((c, i) => { if (mine(c) && placeOf(c).project !== before[i]) from.set(before[i]!, (from.get(before[i]!) ?? 0) + 1); });
      if (was === undefined) RULES.delete(place); else RULES.set(place, was);
      const ran = all.filter((c) => mine(c) && Object.values(ranIn(c)).some((at) => at === place || at?.startsWith(`${place}/`))).length;
      if (way === 'slow') await released();
      return send({ project, changed, moved: [...from.values()].reduce((a, b) => a + b, 0), from: [...from].map(([project, conversations]) => ({ project, conversations })), ran, dry_run: true });
    }
  }
  return send({ project, changed, moved: all.filter((c, i) => placeOf(c).project !== before[i]).length, conversations: told.map((c) => ({ id: c.id, ...placeOf(c) })), indexed: true });
}

const FAULTS = { list: '', search: '', file: '' };
const HELD: (() => void)[] = [];
const released = () => new Promise<void>((go) => { HELD.push(go); });

const W2 = wave2({ all: () => [...CORPUS, ...EXTRA], find: (id) => find(id) ?? EXTRA.find((x) => x.id === id), turnsOf, saidOf: (c) => saidOf(c as Fixture), stamp, send });

// An answer held back (`/__fault`) stays held: Bun drops one after 10 s by default, less than a journey takes on a busy machine.
Bun.serve({ hostname: '127.0.0.1', port: PORT, idleTimeout: 255, routes: {
  ...W2.routes,
  ...liveRoutes(send),
  '/api/v1/health': () => send({ status: 'ok' }),
  '/api/v1/conversations': async (req) => {
    const q = new URL(req.url).searchParams, terms = termsOf(q.get('search') ?? ''), all = none ? [] : [...CORPUS, ...EXTRA], one = (id: string) => all.find((c) => c.id === id)!;
    const fault = q.has('search') || q.has('file') || q.has('wrote') ? FAULTS.search : q.get('shape') === 'columns' ? FAULTS.list : '';
    if (fault === 'fail') return send({ error: 'the stand-in was told to fail' }, 500);
    if (fault === 'barred') return send({ status_code: 403, detail: 'the stand-in was told this caller may not read' }, 403);
    if (fault === 'making' || fault === 'unmade' || fault === 'behind') return send({ error: 'index database not found', kind: fault === 'making' ? 'making_index' : fault === 'unmade' ? 'index_not_made' : 'newer_index' }, 503);
    if (fault === 'hold') await released();
    // What a siftd from before the columns answers: it knows no `shape`, so it sends rows.
    if (fault === 'rows') return send({ conversations: CORPUS.map((c) => summary(c, [])) });
    const files = filesFilter(q, (id) => W2.touchesOf(one(id)), (id) => W2.recorded(one(id)));
    if (files) return send({ conversations: all.filter((c) => files.keeps(c.id)).map((c) => files.row(c.id)) });
    const found = all.filter((c) => terms.length === 0 || passageOf(places(c), terms));
    if (q.get('shape') !== 'columns') return send({ conversations: found.map((c) => summary(c, (q.get('visible') ?? '').split(',').map((s) => s.trim()))) });
    const rows = found.map((c) => summary(c, EVERY_VISIBLE));
    return answerColumns(req, Bun.hash(JSON.stringify(rows)).toString(36), () => rows, CORS);
  },
  // The list, or a search (by words, a meaning or a file): held back until told otherwise ("hold"), refused ("fail"), answered as an older siftd does ("rows", the list alone), refused to who may not read ("barred", the list alone) or for want of an index that is being made ("making") or could not be ("unmade"), or answered (""). A conversation as a file ("file"): refused, or answered.
  '/__fault': async (req) => {
    if (req.method !== 'POST') return send({ error: 'method not allowed' }, 405);
    const body: any = await req.json().catch(() => undefined);
    for (const of of ['list', 'search', 'file'] as const) if (body?.[of] !== undefined) FAULTS[of] = body[of];
    for (const go of HELD.splice(0)) go();
    return send(FAULTS);
  },
  '/__fixture': async (req) => {
    if (req.method === 'OPTIONS') return new Response(null, { status: 204, headers: CORS });
    if (req.method !== 'POST') return send({ error: 'method not allowed' }, 405);
    const body: any = await req.json().catch(() => undefined);
    const n = Number(body?.n);
    if (!Number.isInteger(n) || n < 0 || n > 5000) return send({ error: 'n must be a whole number from 0 to 5000' }, 400);
    EXTRA = [...extras(n), ...batch(Number(body?.run ?? 0)), ...noise(Number(body?.aside ?? 0))];
    people = body?.people === true;
    spokenFor = body?.projects === true;
    OFF.clear(); SAID.clear(); RULES.clear();
    if (spokenFor) SAID.set('01D', 'lamp');
    unheard = String(body?.unheard ?? '');
    none = body?.none === true;
    return send({ extra: EXTRA.length, people, projects: spokenFor, none });
  },
  '/__long': async (req) => {
    if (req.method !== 'POST') return send({ error: 'method not allowed' }, 405);
    const body: any = await req.json().catch(() => undefined);
    if (typeof body?.on !== 'boolean') return send({ error: 'on must be true or false' }, 400);
    TURNS['01A'] = body.on ? 30 : 3;
    return send({ turns: TURNS['01A'] });
  },
  '/__quiet': async (req) => {
    if (req.method !== 'POST') return send({ error: 'method not allowed' }, 405);
    const body: any = await req.json().catch(() => undefined);
    if (typeof body?.on !== 'boolean') return send({ error: 'on must be true or false' }, 400);
    quiet = body.on;
    return send({ quiet });
  },
  '/__erase': async (req) => {
    if (req.method !== 'POST') return send({ error: 'method not allowed' }, 405);
    const body: any = await req.json().catch(() => undefined);
    CALLER.name = body?.name ?? null;
    CALLER.erase = body?.erase ?? 'any';
    CALLER.tag = body?.tag !== false;
    CALLER.project = body?.project ?? CALLER.erase;
    CALLER.keptBy = body?.keptBy ?? [];
    way = body?.way ?? '';
    CORPUS.push(...gone);
    CORPUS.sort((a, b) => (a.id < b.id ? -1 : 1));
    gone = NOTHING_GONE;
    return send({ ...CALLER, way });
  },
  '/__kin': async (req) => {
    if (req.method !== 'POST') return send({ error: 'method not allowed' }, 405);
    const body: any = await req.json().catch(() => undefined);
    if (typeof body?.on !== 'boolean') return send({ error: 'on must be true or false' }, 400);
    if (sent.length > 0) CORPUS.splice(CORPUS.indexOf(sent[0]!), sent.length);
    sent = body.on ? [...KIN, ...more(Number(body.more ?? 0))] : [];
    CORPUS.push(...sent);
    return send({ sent: sent.length });
  },
  '/api/v1/conversations/:id': async (req) => {
    const some = fitting(req.params.id), c = some[0], q = new URL(req.url).searchParams;
    if (some.length > 1) return send({ error: `'${req.params.id}' matches ${some.length} conversations`, kind: 'ambiguous_prefix', matched_ids: some.slice(0, 5).map((x) => x.id), total: some.length }, 400);
    if (c && q.get('format') === 'md') return FAULTS.file === 'fail' ? send({ error: 'the stand-in was told to fail' }, 500) : markdownOf(c);
    return c ? W2.withMetrics(c, q, detail(c, q)) : send({ error: 'conversation not found' }, 404);
  },
  '/api/v1/me': () => send({ name: CALLER.name, may: { tag: CALLER.tag, erase: CALLER.erase, project: CALLER.project } }),
  '/api/v1/conversations/:id/erase': (req) => (req.method === 'OPTIONS' ? new Response(null, { status: 204, headers: CORS }) : req.method === 'POST' ? eraseOne(req, req.params.id) : req.method === 'GET' ? erasureOf(req.params.id) : send({ error: 'method not allowed' }, 405)),
  '/api/v1/events/:id': (req) => event(req.params.id),
  '/api/v1/tag': (req) => (req.method === 'OPTIONS' ? new Response(null, { status: 204, headers: CORS }) : req.method === 'POST' ? applyTag(req) : send({ error: 'method not allowed' }, 405)),
  '/api/v1/projects/:of': (req) => (req.method === 'OPTIONS' ? new Response(null, { status: 204, headers: CORS }) : req.method === 'POST' && ['conversations', 'places'].includes(req.params.of) ? sayProject(req, req.params.of) : send({ error: 'method not allowed' }, 405)),
  '/api/v1/workspaces': () => send({ workspaces: [...new Set(CORPUS.map((c) => c.workspace))].sort().map((path, i) => ({ id: `01WS${String(i).padStart(22, '0')}`, path, projects: [projectOf(path)].filter((name) => name !== null), git_remote: null, conversations: CORPUS.filter((c) => c.workspace === path).length, last_activity: null })) }),
  '/api/v1/search': (req) => {
    const q = new URL(req.url).searchParams;
    const view = q.get('view') ?? 'conversations', ids = q.get('ids');
    if ((ids !== null) !== (view === 'passages' || view === 'hits')) return send({ error: 'ids goes with view passages or hits, and each of them needs it' }, 400);
    if (ids !== null) return send(lookInside(view, ids.split(',').filter((id) => find(id)?.id === id), q.get('q') ?? '', (id) => places(find(id)!)));
    if (view === 'files' || view === 'wrote') return send(namesLike(view, q.get('q') ?? '', Number(q.get('n') ?? 20), [...CORPUS, ...EXTRA].map((c) => ({ id: c.id, touches: W2.touchesOf(c) }))));
    const terms = termsOf(q.get('q') ?? '').map((t) => ({ ...t, prefix: true }));
    const mode = q.get('mode') === 'fts' ? 'fts' : 'hybrid';
    const hits = CORPUS.map((c) => {
      const at = places(c), found = terms.flatMap((t) => passageOf(at, [t]) ?? []), whole = mode === 'fts' ? passageOf(at, terms) : found[0];
      return { c, n: whole ? found.length : 0, passage: whole };
    })
      .filter((h) => h.n > 0)
      .map((h) => ({ ...h, score: Math.round((0.2 + 0.1 * h.n + (h.c.id.charCodeAt(2) % 7) / 100) * 100) / 100 }))
      .sort((a, b) => b.score - a.score || a.c.id.localeCompare(b.c.id));
    if (q.get('view') === 'conversations') {
      return send({ mode, view: 'conversations', result_count: hits.length, results: hits.map(({ c, score, passage }) => ({
        conversation_id: c.id, max_score: score, mean_score: score, chunk_count: 1, started_at: c.started_at.slice(0, 10), workspace: c.workspace, project: placeOf(c).project, ...passage,
      })) });
    }
    return send({ mode, view: 'chunks', result_count: hits.length, results: hits.map(({ c, score, passage }) => ({
      conversation_id: c.id, score, chunk_type: 'exchange', display_label: 'EXCHANGE', text: passage!.best_excerpt,
      conversation: { started_at: c.started_at.slice(0, 10), workspace: c.workspace, project: placeOf(c).project },
      ...(mode === 'hybrid' ? { breakdown: { embedding_sim: score, recency_boost: 1, pre_mmr_score: score, mmr_penalty: 0, mmr_rank: 1, final_score: score, fts5_matched: true, fts5_mode: 'and', vector_rank: 1, keyword_rank: null, fused_score: null } } : {}),
    })) });
  },
} });
