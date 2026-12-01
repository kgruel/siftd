// A stand-in for `siftd serve`, for the tests only: `bun exact.mjs test web`
// starts it and the page (built with SIFTD_API naming it) asks it instead of
// its own origin. It imitates the routes the UI uses (list, detail with its
// windows, events, search, tags, stats) from a corpus small enough to count by
// hand. Nothing here ships: a real build has no SIFTD_API.
import { wave2 } from './server-wave2.ts';
const PORT = Number(process.env.PORT ?? new URL(process.env.SIFTD_API ?? 'http://127.0.0.1:8793').port);

interface Fixture {
  id: string; harness: string; workspace: string; model: string; started_at: string; prompts: number; tokens: number; cost: number | null; tags: string[]; opening: string; reply: string;
  // Lineage and timing, when the conversation has them: 01B ran inside 01A (same workspace).
  parent?: string; agent_type?: string; agent_description?: string; branch?: string;
}

const CORPUS: Fixture[] = [
  { id: '01A', harness: 'claude_code', workspace: '/home/ada/code/siftd', model: 'claude-fable-5-2', started_at: '2026-11-20T10:00:00Z', prompts: 3, tokens: 12_000_000, cost: 9.5, tags: ['review'], branch: 'main', opening: 'Review the sqlite migration before we merge it.', reply: 'The **sqlite** migration is safe to merge. I checked `schema.sql` and the backup path.' },
  { id: '01B', harness: 'codex_cli', workspace: '/home/ada/code/siftd', model: 'gpt-6.2-astra', started_at: '2026-11-19T09:00:00Z', prompts: 1, tokens: 800_000, cost: 0.4, tags: [], parent: '01A', agent_type: 'Explore', agent_description: 'Survey the adapters', opening: 'Rename the adapter interface.', reply: 'Renamed across four adapters.' },
  { id: '01C', harness: 'claude_code', workspace: '/home/ada/code/portal', model: 'claude-opus-5-5', started_at: '2026-11-18T09:00:00Z', prompts: 5, tokens: 30_000_000, cost: 22, tags: [], branch: 'feat/reading-room', opening: 'Draw the reading room for the portal.', reply: 'Here is the reading room, with a lamp.' },
  { id: '01D', harness: 'antigravity_cli', workspace: '/home/ada/code/portal', model: 'gemini-4-neon', started_at: '2026-11-17T09:00:00Z', prompts: 2, tokens: 400_000, cost: null, tags: [], opening: 'Does the sqlite cache survive a restart?', reply: 'Yes: the sqlite cache is on disk.' },
  { id: '01E', harness: 'codex_cli', workspace: '/home/ada/code/archive', model: 'gpt-6.2-astra', started_at: '2026-11-16T09:00:00Z', prompts: 0, tokens: 90_000, cost: 0.1, tags: [], opening: '', reply: 'Indexed nothing new.' },
];

// A journey that needs a big pan (a bay of 36 or more, a horizon of 1,201) asks for one: `request POST "/__fixture"
// {"n": 1300}`, then `reload`. The list then answers the five rows above and `n` more, deterministic, over 40 days;
// `{"n": 0}` puts it back. By default there are none, so the five-row behaviour is exactly as it was.
let EXTRA: Fixture[] = [];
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

// --- what happened in each conversation -------------------------------------

interface Call { id: string; name: string; status: string; input: object; result: object; stdout?: string }
interface Turn { prompt: string | null; thinking: string; calls: Call[]; text: string }

const TURNS: Record<string, number> = { '01A': 3, '01C': 2 };

function turnsOf(c: Fixture): Turn[] {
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
    else if (c.id === '01A' && t === 2) calls = [call(0, 'file.edit', { file_path: 'src/migrate.py', old_string: 'a', new_string: 'b' }, 'edited')];
    else if (c.id === '01C') calls = [
      call(0, 'file.read', { file_path: 'room.svg' }, '<svg/>'),
      call(1, 'file.read', { file_path: 'lamp.svg' }, '<svg/>'),
    ];
    return {
      prompt: t === 0 ? c.opening || null : `Follow-up question ${t + 1}.`,
      thinking: c.id === '01A' && t === 0 ? 'The migration touches the backup path; check it first.' : '',
      calls,
      text: t === 0 ? c.reply : `Follow-up ${t + 1} answered.`,
    };
  });
}

const stamp = (c: Fixture, t: number) => new Date(Date.parse(c.started_at) + t * 3_600_000).toISOString().replace('.000Z', 'Z');

// With tool content each call is its own `tool_call` block. Without it, as the real route sends it (measured on a
// copy of an archive): a run of calls of one name and one status is one `tool_call` block with its count, its id
// only when it is one call, and no input or result (api/conversations.py `_collapse_tool_details`; the route's
// `render_detail` serializes with every layer shown, so its walker never folds them into a `tool_calls` summary).
function narrativeOf(c: Fixture, turn: Turn, t: number, thinking: boolean, content: boolean) {
  const out: object[] = [];
  const block = (type: string, body: object) => out.push({ type, ...body, event_id: `${c.id}R${t}`, block_id: `${c.id}B${t}-${out.length}` });
  if (thinking && turn.thinking) block('thinking', { content: turn.thinking });
  if (content) {
    for (const k of turn.calls) block('tool_call', { name: k.name, count: 1, status: k.status, input: JSON.stringify(k.input), result: JSON.stringify(k.result), tool_call_id: k.id });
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
    prompt: turn.prompt,
    ...(turn.prompt ? { prompt_id: `${c.id}P${t}`, } : { preamble: true }),
    tokens: { input: Math.round(c.tokens * 0.9 / (TURNS[c.id] ?? 1)), output: Math.round(c.tokens * 0.1 / (TURNS[c.id] ?? 1)) },
    response_ids: [`${c.id}R${t}`],
    tool_call_ids: turn.calls.map((k) => k.id),
    narrative: narrativeOf(c, turn, t, thinking, content),
  };
}

// --- helpers ----------------------------------------------------------------

const CORS = {
  'access-control-allow-origin': '*',
  'access-control-allow-headers': 'content-type',
  'access-control-allow-methods': 'GET, POST, OPTIONS',
};
const send = (body: unknown, status = 200) => Response.json(body, { status, headers: CORS });
// The UI quotes each term and stars bare words ("sqlite"*): match them as prefixes of words.
const termsOf = (search: string) => [...search.matchAll(/"([^"]+)"/g)].map((m) => m[1]!.toLowerCase());
const mentions = (c: Fixture, terms: string[]) =>
  terms.every((term) => `${c.opening} ${c.reply}`.toLowerCase().split(/[^a-z0-9]+/).some((word) => word.startsWith(term)));
const find = (id: string) => CORPUS.find((x) => x.id === id) ?? (id.length >= 2 ? CORPUS.find((x) => x.id.startsWith(id)) : undefined);

// What each shell command is tagged as, the way ingest tags them.
const shellTag = (command: string) => (/^(git)\b/.test(command) ? 'shell:vcs' : /^pytest|^bun test/.test(command) ? 'shell:test' : /^sqlite3/.test(command) ? 'shell:db' : /^ls|^cat/.test(command) ? 'shell:file' : 'shell:shell');

// Tool calls, failures and tags, counted from the conversation's own turns (most calls first).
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

// Token and dollar parts that add up: a conversation priced null has no dollar part (api.md 2d).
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

const summary = (c: Fixture, visible: string[]) => {
  const tools = visible.includes('timing') ? toolFacts(c) : null;
  return {
    id: c.id, workspace: c.workspace, model: c.model, started_at: c.started_at, prompts: c.prompts, responses: 1,
    tokens: c.tokens, cost: c.cost, tags: c.tags,
    ...(visible.includes('opening') ? (c.opening ? { opening: c.opening } : { preamble: true }) : {}),
    ...(visible.includes('harness') ? { harness: c.harness } : {}),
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
    id: c.id, workspace: c.workspace, model: c.model, started_at: c.started_at, tags: c.tags,
    total_tokens: c.tokens, total_input_tokens: input, total_output_tokens: c.tokens - input, cost: c.cost,
    token_coverage: { responses: 1, with_input: 1, with_output: 1, with_tokens: 1 },
    turns: turns.map(({ t, turn }) => turnJson(c, turn, t, thinking, content)),
  } });
}

function event(id: string) {
  for (const c of CORPUS) {
    const turns = turnsOf(c);
    for (let t = 0; t < turns.length; t++) {
      const k = turns[t]!.calls.find((x) => x.id === id);
      if (!k) continue;
      const at = Date.parse(stamp(c, t));
      return send({
        id: k.id, kind: 'tool_call', conversation_id: c.id, parent_id: `${c.id}R${t}`, external_id: `toolu_${k.id}`, timestamp: new Date(at).toISOString(), tags: [],
        conversation: { id: c.id, started_at: c.started_at, workspace: c.workspace, model: c.model },
        tool_call: {
          tool_name: k.name, status: k.status, input: JSON.stringify(k.input), result: JSON.stringify(k.result),
          attributes: { completed_at: new Date(at + 340).toISOString(), ...(k.stdout ? { stdout: k.stdout } : {}) },
        },
      });
    }
  }
  return send({ error: `event not found: ${id}` }, 404);
}

function tags(visible: string[]) {
  const names = [...new Set(CORPUS.flatMap((c) => c.tags))].sort();
  return send({ tags: names.map((name) => ({
    name, description: null, created_at: '2026-11-08T00:10:08.962793+00:00',
    conversation_count: CORPUS.filter((c) => c.tags.includes(name)).length, workspace_count: 0, tool_call_count: 0,
    exchange_count: 0, prompt_count: 0, response_count: 0, block_count: 0, pinned: false, auto: false,
    activity: visible.includes('activity') ? Array.from({ length: 12 }, (_, i) => (i === 11 ? 1 : 0)) : null,
  })) });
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
    const has = c.tags.includes(tag);
    if (body.action === 'apply') { if (!has) c.tags.push(tag); return { tag, status: 'applied', count: 1 }; }
    if (has) c.tags = c.tags.filter((x) => x !== tag);
    return has ? { tag, status: 'removed', count: 1 } : { tag, status: 'not_found', count: 0 };
  });
  return send({ action: body.action, results });
}

function stats() {
  const tally = <T>(xs: T[], key: (x: T) => string) => { const m = new Map<string, number>(); for (const x of xs) m.set(key(x), (m.get(key(x)) ?? 0) + 1); return m; };
  const calls = CORPUS.flatMap((c) => turnsOf(c).flatMap((t) => t.calls));
  const starts = CORPUS.map((c) => c.started_at).sort();
  const ranked = (m: Map<string, number>) => [...m].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
  const workspaces = new Map<string, { n: number; last: string }>();
  for (const c of CORPUS) { const w = workspaces.get(c.workspace) ?? { n: 0, last: '' }; w.n++; if (c.started_at > w.last) w.last = c.started_at; workspaces.set(c.workspace, w); }
  const harnesses = ranked(tally(CORPUS, (c) => c.harness));
  const tools = ranked(tally(calls, (k) => k.name));
  return send({
    db_path: '/stand-in/siftd.db', db_size_bytes: 1_048_576,
    counts: {
      conversations: CORPUS.length, prompts: CORPUS.reduce((n, c) => n + c.prompts, 0), responses: CORPUS.length, tool_calls: calls.length,
      harnesses: harnesses.length, workspaces: workspaces.size, tools: tools.length, models: new Set(CORPUS.map((c) => c.model)).size, ingested_files: CORPUS.length,
    },
    harnesses: harnesses.map(([name]) => ({ name, source: 'stand-in', log_format: 'jsonl' })),
    harness_counts: harnesses.map(([name, conversation_count]) => ({ name, conversation_count })),
    top_workspaces: [...workspaces].sort((a, b) => b[1].n - a[1].n || a[0].localeCompare(b[0])).map(([path, w]) => ({ path, conversation_count: w.n, last_activity: w.last })),
    models: [...new Set(CORPUS.map((c) => c.model))].sort(),
    top_tools: tools.map(([name, usage_count]) => ({ name, usage_count })),
    top_tags: ranked(tally(CORPUS.flatMap((c) => c.tags), (t) => t)).map(([name, count]) => ({ name, count })),
    activity_window: [starts[0], starts[starts.length - 1]],
    last_ingest_at: '2026-11-28T07:40:06.768035+00:00',
  });
}

// The assay's routes (ui/assay.contract; api.md §4, §6): the whole archive's economy, the workspaces and one by id.
function archiveEconomy() {
  const es = CORPUS.map((c) => ({ c, e: economyOf(c) }));
  const sumOf = (f: (x: { c: Fixture; e: ReturnType<typeof economyOf> }) => number) => es.reduce((n, x) => n + f(x), 0);
  const input = sumOf((x) => x.e.input_tokens), read = sumOf((x) => x.e.cache_read_tokens), written = sumOf((x) => x.e.cache_creation_tokens), output = sumOf((x) => x.e.output_tokens);
  const priced = es.filter((x) => x.c.cost !== null);
  const total = priced.reduce((n, x) => n + x.c.cost!, 0);
  const pricedTokens = priced.reduce((n, x) => n + x.e.input_tokens + x.e.output_tokens, 0);
  return {
    scope: { model: null, workspace_id: null }, conversations: CORPUS.length,
    tokens: { input, uncached_input: input - read - written, cache_read: read, cache_creation: written, output },
    cache: { hit_pct: Math.round((read / input) * 10000) / 100, has_cache: true },
    detail_tokens: { reasoning: null, cache_creation_5m: null, cache_creation_1h: null },
    cost: { total: Math.round(total * 1e4) / 1e4, uncached_input: null, cache_read: null, cache_write: null, output: null, cache_dividend: Math.round(priced.reduce((n, x) => n + (x.e.cache_dividend ?? 0), 0) * 1e6) / 1e6, priced_input_tokens: 0, priced_output_tokens: 0, priced_token_pct: Math.round((pricedTokens / (input + output)) * 10000) / 100 },
    cost_coverage: { total_with_tokens: CORPUS.length, with_positive_cost: priced.length, with_null_cost: CORPUS.length - priced.length, pct_covered: Math.round((priced.length / CORPUS.length) * 10000) / 100 },
    by_model: [], tool_calls: { calls: 0, errors: 0, error_pct: 0, by_tool: [] }, tool_tags: [], distributions: { by_day: [], by_hour: [], by_dow: [] },
  };
}
const WORKSPACE_IDS = new Map([...new Set(CORPUS.map((c) => c.workspace))].sort().map((path, i) => [path, `01WS${String(i).padStart(22, '0')}`]));
function workspaceDetail(id: string) {
  const path = [...WORKSPACE_IDS].find(([, x]) => x === id)?.[0];
  if (!path) return send({ error: 'workspace not found' }, 404);
  const here = CORPUS.filter((c) => c.workspace === path);
  const models = [...new Set(here.map((c) => c.model))].map((name) => {
    const of = here.filter((c) => c.model === name), priced = of.filter((c) => c.cost !== null);
    return { name, conversations: of.length, input_tokens: of.reduce((n, c) => n + economyOf(c).input_tokens, 0), output_tokens: of.reduce((n, c) => n + economyOf(c).output_tokens, 0), cost: priced.length ? priced.reduce((n, c) => n + c.cost!, 0) : null };
  });
  return send({
    id, path, git_remote: null, sessions: here.length,
    input_tokens: models.reduce((n, m) => n + m.input_tokens, 0), output_tokens: models.reduce((n, m) => n + m.output_tokens, 0),
    cost: here.some((c) => c.cost !== null) ? here.reduce((n, c) => n + (c.cost ?? 0), 0) : null,
    model_mix: models, recent: here.map((c) => summary(c, [])), cadence: [],
    tags: [...new Set(here.flatMap((c) => c.tags))].sort().map((name) => ({ name, count: here.filter((c) => c.tags.includes(name)).length })),
  });
}

// Wave 2: the atlas, related, files and turn_metrics routes live in server-wave2.ts.
const W2 = wave2({ all: () => [...CORPUS, ...EXTRA], find: (id) => find(id) ?? EXTRA.find((x) => x.id === id), turnsOf, stamp, send });

Bun.serve({ hostname: '127.0.0.1', port: PORT, routes: {
  ...W2.routes,
  '/api/v1/health': () => send({ status: 'ok' }),
  '/api/v1/conversations': (req) => {
    const q = new URL(req.url).searchParams;
    const visible = (q.get('visible') ?? '').split(',').map((s) => s.trim());
    return send({ conversations: [...CORPUS, ...EXTRA].filter((c) => mentions(c, termsOf(q.get('search') ?? ''))).map((c) => summary(c, visible)) });
  },
  '/__fixture': async (req) => {
    if (req.method === 'OPTIONS') return new Response(null, { status: 204, headers: CORS });
    if (req.method !== 'POST') return send({ error: 'method not allowed' }, 405);
    const body: any = await req.json().catch(() => undefined);
    const n = Number(body?.n);
    if (!Number.isInteger(n) || n < 0 || n > 5000) return send({ error: 'n must be a whole number from 0 to 5000' }, 400);
    EXTRA = extras(n);
    return send({ extra: EXTRA.length });
  },
  // `{"on": true}` makes 01A a long log (30 turns, the ones after its third asked and answered with no calls), so a
  // journey can read deep in it; `{"on": false}` puts its three back.
  '/__long': async (req) => {
    if (req.method !== 'POST') return send({ error: 'method not allowed' }, 405);
    const body: any = await req.json().catch(() => undefined);
    if (typeof body?.on !== 'boolean') return send({ error: 'on must be true or false' }, 400);
    TURNS['01A'] = body.on ? 30 : 3;
    return send({ turns: TURNS['01A'] });
  },
  '/api/v1/conversations/:id': async (req) => {
    const c = find(req.params.id), q = new URL(req.url).searchParams;
    return c ? W2.withMetrics(c, q, detail(c, q)) : send({ error: 'conversation not found' }, 404);
  },
  '/api/v1/events/:id': (req) => event(req.params.id),
  '/api/v1/tags': (req) => tags((new URL(req.url).searchParams.get('visible') ?? '').split(',')),
  '/api/v1/tag': (req) => (req.method === 'OPTIONS' ? new Response(null, { status: 204, headers: CORS }) : req.method === 'POST' ? applyTag(req) : send({ error: 'method not allowed' }, 405)),
  '/api/v1/stats': () => stats(),
  '/api/v1/stats/economy': () => send(archiveEconomy()),
  '/api/v1/workspaces': () => send({ workspaces: [...WORKSPACE_IDS].map(([path, id]) => ({ id, path, git_remote: null, conversations: CORPUS.filter((c) => c.workspace === path).length, last_activity: null })) }),
  '/api/v1/workspaces/:id': (req) => workspaceDetail(req.params.id),
  // mode=auto answers as a server with an embeddings index does ("hybrid", every conversation sharing a word,
  // scored by how many); mode=fts as one without. Scores are fake and deterministic.
  '/api/v1/search': (req) => {
    const q = new URL(req.url).searchParams;
    const terms = (q.get('q') ?? '').toLowerCase().split(/\s+/).filter(Boolean);
    const mode = q.get('mode') === 'fts' ? 'fts' : 'hybrid';
    const words = (c: Fixture) => `${c.opening} ${c.reply}`.toLowerCase().split(/[^a-z0-9]+/);
    const overlap = (c: Fixture) => terms.filter((t) => words(c).some((w) => w.startsWith(t))).length;
    const hits = CORPUS.map((c) => ({ c, n: mode === 'fts' ? (mentions(c, terms) ? terms.length : 0) : overlap(c) }))
      .filter((h) => h.n > 0)
      .map((h) => ({ ...h, score: Math.round((0.2 + 0.1 * h.n + (h.c.id.charCodeAt(2) % 7) / 100) * 100) / 100 }))
      .sort((a, b) => b.score - a.score || a.c.id.localeCompare(b.c.id));
    const excerpt = (c: Fixture) => c.reply.replace(new RegExp(`\\b(${(terms[0] ?? '').replace(/[^a-z0-9]/g, '')}\\w*)`, 'i'), '>>>$1<<<');
    if (q.get('view') === 'conversations') {
      return send({ mode, view: 'conversations', result_count: hits.length, results: hits.map(({ c, score }) => ({
        conversation_id: c.id, max_score: score, mean_score: score, chunk_count: 1, started_at: c.started_at.slice(0, 10), workspace: c.workspace.split('/').pop(), best_excerpt: excerpt(c),
      })) });
    }
    return send({ mode, view: 'chunks', result_count: hits.length, results: hits.map(({ c, score }) => ({
      conversation_id: c.id, score, chunk_type: 'exchange', display_label: 'EXCHANGE', text: excerpt(c),
      conversation: { started_at: c.started_at.slice(0, 10), workspace: c.workspace.split('/').pop() },
      ...(mode === 'hybrid' ? { breakdown: { embedding_sim: score, recency_boost: 1, pre_mmr_score: score, mmr_penalty: 0, mmr_rank: 1, final_score: score, fts5_matched: true, fts5_mode: 'and', vector_rank: 1, keyword_rank: null, fused_score: null } } : {}),
    })) });
  },
} });
