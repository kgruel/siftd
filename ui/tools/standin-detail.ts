// The conversation detail, the way the real server sends it, for the 20,000 stand-in (tools/standin.ts), plus the
// pieces both fakes share: `turnMetrics` (the `?visible=metrics` block) and `buildFiles` (`/conversations/:id/files`).
//
// What this answers, matching src/siftd/serialization/narrative.py and ui/target/wave2/direction.md ("The wire"):
//   * without `include_tool_content`, a response's run of calls of one name and status is one `tool_call` block
//     ({name, count, status, event_id}, `tool_call_id` only for one call, no input or result), as the route sends
//     it (api/conversations.py `_collapse_tool_details`; never a `tool_calls` summary at the HTTP route);
//     a thinking turn is a bare `{"type": "thinking"}` placeholder unless `include_thinking=true`;
//   * with it, each call is one `tool_call` block with `tool_call_id`, `event_id`, `input`, `result`
//     (and `tags` when `visible=metrics`);
//   * `anchor=at_turn&anchor_value=N&window_start=a&window_end=b` selects turns; per-turn `tokens`;
//   * `GET /api/v1/events/:id` opens one call; `POST /api/v1/tag` writes in memory;
//   * `turn_metrics` (inside `conversation`, as the real route sends it) covers every turn whatever the window.
// Everything is a pure function of the conversation's seed: the same flags give the same bytes.
import { gauss, hash32, mulberry32 } from './standin-atlas.ts';

type Rng = () => number;
const pick = <T,>(r: Rng, xs: readonly T[]): T => xs[Math.floor(r() * xs.length)]!;
function weighted<T>(r: Rng, items: readonly (readonly [T, number])[]): T {
  let total = 0;
  for (const [, w] of items) total += w;
  let x = r() * total;
  for (const [v, w] of items) if ((x -= w) < 0) return v;
  return items[items.length - 1]![0];
}
const logn = (r: Rng, median: number, sigma: number) => median * Math.exp(sigma * gauss(r));
const iso = (ms: number) => new Date(ms).toISOString();
const isoS = (ms: number) => new Date(Math.floor(ms / 1000) * 1000).toISOString().replace('.000Z', 'Z');

// ---- shell commands, tagged the way ingest tags them -------------------------------------------------------------
const CMDS: Record<string, readonly string[]> = {
  'shell:file': ['ls -la src', 'cat README.md', 'head -50 src/main.ts', 'wc -l src/*.ts', 'ls tests', 'tail -20 logs/dev.log', 'find . -name "*.sql" -maxdepth 3'],
  'shell:search': ['rg -n "retry" src', 'grep -rn "TODO" src', 'rg -n "def parse" src', 'rg -l "sqlite" .', 'grep -n "export" src/index.ts'],
  'shell:vcs': ['git status', 'git diff --stat', 'git log --oneline -5', 'git add -A', 'git commit -m "wip"', 'git diff HEAD~1', 'git stash list'],
  'shell:test': ['pytest -x -q tests', 'bun test', 'pytest tests/test_core.py -k parse', 'npm test', 'cargo test --quiet'],
  'shell:build': ['make build', 'tsc -p .', 'bun build src/index.ts', 'cargo build', 'npm run build'],
  'shell:package': ['uv sync', 'npm install', 'pip install -e .', 'bun install', 'uv lock'],
  '': ['echo done', 'sleep 1', 'pwd', 'true'],
};
const TAG_WEIGHTS: readonly (readonly [string, number])[] = [['shell:file', 40], ['shell:search', 26], ['shell:vcs', 12], ['shell:test', 8], ['shell:build', 4], ['shell:package', 3], ['', 7]];
const SHELL_TAGGED = new Set(['claude_code', 'pi_agent']); // codex and antigravity record no shell tags (backend recon section 5)

/** The shell category of a command, the way the stand-ins tag one (the real names: vcs, test, file, search, build, package). */
export function shellTagOf(command: string): string {
  if (/^git\b/.test(command)) return 'shell:vcs';
  if (/^(pytest|bun test|npm test|cargo test|go test)\b/.test(command)) return 'shell:test';
  if (/^(rg|grep|ag|ack)\b/.test(command)) return 'shell:search';
  if (/^(make|tsc|bun build|cargo build|npm run build)\b/.test(command)) return 'shell:build';
  if (/^(uv|npm install|pip|bun install|cargo add)\b/.test(command)) return 'shell:package';
  if (/^(ls|cat|head|tail|wc|find|sed|stat)\b/.test(command)) return 'shell:file';
  return '';
}

// ---- the metrics -------------------------------------------------------------------------------------------------

export interface TurnSkel { start: number; end: number; responses: number; calls: number; errors: number; tags: Record<string, number> }
export interface MetricsConv {
  seed: number; harness: string; tokens: number; cost: number | null;
  /** The model of each turn (null = unpriced); a turn changing model lists both through `models2`. */
  models: (string | null)[]; models2?: Record<number, string | null>;
  /** Billed by the session: every per-turn cost is null. */
  session: boolean;
  /** Turns where the context falls off a cliff (a compaction), and turns whose cost spikes. */
  cliffs: number[]; spikes: number[];
}
export interface MetricsRow {
  turn: number; started_at: string; ended_at: string | null; duration_ms: number | null; responses: number; input_tokens: number; output_tokens: number;
  cache_read_tokens: number; cache_creation_tokens: number; context_tokens: number | null; cost: number | null; cumulative_cost: number | null; cumulative_tokens: number;
  models: string[]; tool_calls: number; tool_errors: number; tool_tags: Record<string, number>;
}

/**
 * Per-turn measurements that add up: the turns' input and output tokens sum to the conversation's `tokens`; the
 * context climbs through each segment between cliffs and falls to a summary at each cliff; the costs of the priced
 * turns sum to the conversation's cost, with a spike where asked. A cost is null (never 0) where unpriced, and then
 * so is the cumulative cost; `cost_basis` is "session" when the session is billed, with every cost null.
 * A turn of no response (a prompt nobody answered) is what the real route sends: no end, no duration, no tokens,
 * models, context or cost, and the running cost carried across it.
 */
export function turnMetrics(c: MetricsConv, turns: TurnSkel[]): { cost_basis: 'responses' | 'session'; rows: MetricsRow[] } {
  const T = turns.length, r = mulberry32(c.seed ^ 0x6a09e667);
  const bounds = [0, ...[...new Set(c.cliffs)].filter((t) => t > 0 && t < T).sort((a, b) => a - b), T];
  const level: number[] = new Array(T).fill(0.2);
  for (let s = 0; s + 1 < bounds.length; s++) {
    const lo = s === 0 ? 0.1 : 0.1 + 0.05 * r(), hi = 0.8 + 0.2 * r(), len = bounds[s + 1]! - bounds[s]!;
    for (let i = bounds[s]!; i < bounds[s + 1]!; i++) {
      const p = (i - bounds[s]! + 1) / (s === 0 ? len : len + 4); // after a cliff the climb starts over from the summary
      level[i] = Math.max(0.03, lo + (hi - lo) * Math.pow(p, 0.85) * (1 + 0.05 * gauss(r)) + (r() < 0.08 ? 0.07 * r() : 0));
    }
  }
  if (T === 1) level[0] = 0.35;
  // Unitless response contexts, then one factor P so the input sums to 96% of the conversation's tokens.
  const sums = turns.map((t, i) => { let s = 0; for (let k = 1; k <= t.responses; k++) s += level[i]! * (0.88 + 0.12 * (k / t.responses)); return s; });
  const S = sums.reduce((a, b) => a + b, 0) || 1, P = (Math.max(1, c.tokens) * 0.96) / S;
  const w = turns.map((t) => t.responses * Math.exp(0.5 * gauss(r))), W = w.reduce((a, b) => a + b, 0) || 1;
  const rows: MetricsRow[] = [];
  let cumTok = 0, cumCost: number | null = 0, prevCtx = 0;
  const priced = !c.session && c.cost !== null;
  const cw = turns.map((_, i) => (sums[i]! * 0.3 + w[i]! * 0.7) * (c.spikes.includes(i) ? 6 + 6 * r() : 1)), CW = cw.reduce((a, b) => a + b, 0) || 1;
  let costLeft = priced ? Math.round(c.cost! * 1e6) / 1e6 : 0;
  for (let i = 0; i < T; i++) {
    const t = turns[i]!, last = i === T - 1;
    let input = Math.round(P * sums[i]!), output = Math.round((Math.max(1, c.tokens) * 0.04 * w[i]!) / W);
    if (last) { const rest = c.tokens - cumTok; input = Math.max(0, rest - output); }
    const ctx = Math.min(input, Math.round(P * level[i]!));
    const claude = c.harness === 'claude_code', hasCache = claude || c.harness === 'pi_agent';
    const cliff = c.cliffs.includes(i);
    const created = !hasCache ? 0 : cliff ? Math.min(input, ctx) : Math.min(input, Math.max(Math.round(ctx * 0.04), ctx - prevCtx) + Math.round((t.responses - 1) * 0.02 * ctx));
    const read = c.harness === 'antigravity_cli' ? 0 : Math.max(0, Math.round((input - created) * (claude ? 0.985 : 0.9)));
    if (t.responses === 0) {
      rows.push({
        turn: i, started_at: iso(t.start), ended_at: null, duration_ms: null, responses: 0, input_tokens: 0, output_tokens: 0, cache_read_tokens: 0,
        cache_creation_tokens: 0, context_tokens: null, cost: null, cumulative_cost: rows[i - 1]?.cumulative_cost ?? null, cumulative_tokens: cumTok,
        models: [], tool_calls: 0, tool_errors: 0, tool_tags: {},
      });
      continue;
    }
    cumTok += input + output; prevCtx = ctx;
    let cost: number | null = null;
    if (priced && c.models[i] !== null) { cost = last ? Math.max(0, Math.round(costLeft * 1e6) / 1e6) : Math.round(((c.cost! * cw[i]!) / CW) * 1e6) / 1e6; costLeft -= cost; }
    cumCost = cost === null || cumCost === null ? null : Math.round((cumCost + cost) * 1e6) / 1e6;
    const names = [c.models[i], ...(c.models2 && i in c.models2 ? [c.models2[i]] : [])].filter((m): m is string => !!m);
    rows.push({
      turn: i, started_at: iso(t.start), ended_at: iso(t.end), duration_ms: Math.max(0, Math.round(t.end - t.start)), responses: t.responses,
      input_tokens: input, output_tokens: output, cache_read_tokens: read, cache_creation_tokens: created, context_tokens: ctx,
      cost, cumulative_cost: cost === null ? null : cumCost, cumulative_tokens: cumTok, models: names, tool_calls: t.calls, tool_errors: t.errors, tool_tags: t.tags,
    });
  }
  return { cost_basis: c.session ? 'session' : 'responses', rows };
}

// ---- files -------------------------------------------------------------------------------------------------------

export interface FileTouch { path: string; op: 'r' | 'e' | 'w'; turn: number; at: number }

/** `/conversations/:id/files`: this conversation's touches by path, and the conversations sharing paths with it. */
export function buildFiles(id: string, harness: string, own: FileTouch[], others: Iterable<{ id: string; touches: FileTouch[] }>, recorded: boolean) {
  const by = new Map<string, { path: string; ops: { r: number; e: number; w: number }; turns: Set<number>; first: number; last: number }>();
  for (const f of own) {
    const e = by.get(f.path) ?? { path: f.path, ops: { r: 0, e: 0, w: 0 }, turns: new Set<number>(), first: f.at, last: f.at };
    e.ops[f.op]++; e.turns.add(f.turn); e.first = Math.min(e.first, f.at); e.last = Math.max(e.last, f.at);
    by.set(f.path, e);
  }
  const files = [...by.values()].sort((a, b) => a.first - b.first || (a.path < b.path ? -1 : 1)).map((e) => ({
    path: e.path, basename: e.path.split('/').pop()!, ops: e.ops, turns: [...e.turns].sort((a, b) => a - b), first_at: isoS(e.first), last_at: isoS(e.last),
  }));
  const shared: { id: string; files: number; paths: string[]; last_at: string }[] = [];
  for (const o of others) {
    if (o.id === id) continue;
    const mine = new Set<string>();
    let last = 0;
    for (const f of o.touches) if (by.has(f.path)) { mine.add(f.path); last = Math.max(last, f.at); }
    if (mine.size) shared.push({ id: o.id, files: mine.size, paths: [...mine].sort().slice(0, 5), last_at: isoS(last) });
  }
  shared.sort((a, b) => b.files - a.files || (a.last_at < b.last_at ? 1 : a.last_at > b.last_at ? -1 : a.id < b.id ? -1 : 1));
  return {
    id, files, shared: shared.slice(0, 50),
    coverage: recorded ? { harness, recorded: true } : { harness, recorded: false, note: `${harness} edits files through shell commands; no file tool calls are recorded` },
  };
}

// ---- the 20,000 stand-in's conversations ---------------------------------------------------------------------------

export interface DConv {
  seed: number; id: string; workspace: string; harness: string; model: string | null; started_at: string; prompts: number; tokens: number; cost: number | null;
  tags: string[]; opening: string; reply: string; dur: number;
}
export interface DCtx {
  now: number;
  openingFor: (r: Rng) => string;
  paragraph: (r: Rng) => string;
  /** Models of a harness, to change to part way. */
  poolOf: (harness: string) => readonly string[];
  kidsOf: (c: DConv) => number;
  byPrefix: (prefix19: string) => DConv | undefined;
  inWorkspace: (workspace: string) => DConv[];
  find: (id: string) => DConv | undefined;
}

type Item = { k: 'thinking'; g: number } | { k: 'call'; g: number; call: PCall } | { k: 'text'; g: number; final: boolean };
export interface PCall { ord: number; name: string; status: 'success' | 'error'; tag: string; cmd: string; file: string; op: 'r' | 'e' | 'w' | ''; at: number; dur: number; turn: number }
interface PTurn { start: number; end: number; items: Item[]; groups: number; calls: PCall[]; answered: boolean }
export interface Plan { turns: PTurn[]; metrics: { cost_basis: 'responses' | 'session'; rows: MetricsRow[] }; session: boolean; swarmTurn: number; failRun: [number, number] | null }

const CROCK = '0123456789ABCDEFGHJKMNPQRSTVWXYZ';
const b32 = (n: number, len: number) => { let s = ''; for (let i = 0; i < len; i++) { s = CROCK[n % 32] + s; n = Math.floor(n / 32); } return s; };
const un32 = (s: string) => { let n = 0; for (const ch of s) n = n * 32 + CROCK.indexOf(ch); return n; };
export const idOf = (c: DConv, kind: 'C' | 'R' | 'P' | 'B', ord: number) => c.id.slice(0, 19) + kind + b32(ord, 6);

const FILE_STEMS = ['routes', 'schema', 'main', 'index', 'config', 'parser', 'ingest', 'search', 'cache', 'client', 'server', 'store', 'models', 'utils', 'cli', 'api', 'auth', 'router', 'worker', 'session', 'export', 'format', 'render', 'pricing', 'migrate', 'tags', 'events', 'retry', 'watch', 'adapter'];
const FILE_DIRS = ['src', 'src/core', 'src/api', 'src/cli', 'src/storage', 'tests', 'lib', 'scripts', 'docs', ''];
const FILE_EXT = ['.py', '.ts', '.py', '.ts', '.md', '.toml', '.sql', '.css'];
const wsFilePool = new Map<string, string[]>();
function filesOfWorkspace(ws: string): string[] {
  let p = wsFilePool.get(ws);
  if (!p) {
    const r = mulberry32(hash32(ws) ^ 0x1234567);
    p = [];
    const n = 36 + Math.floor(r() * 30);
    for (let i = 0; i < n; i++) {
      const dir = pick(r, FILE_DIRS), ext = pick(r, FILE_EXT);
      const path = `${ws}/${dir ? dir + '/' : ''}${i % 4 === 3 ? 'test_' : ''}${pick(r, FILE_STEMS)}${ext}`;
      if (!p.includes(path)) p.push(path);
    }
    wsFilePool.set(ws, p);
  }
  return p;
}
const zipf = (r: Rng, n: number) => Math.min(n - 1, Math.floor(Math.pow(r(), 2.2) * n));

const planKept = new Map<string, Plan>();
const PLAN_KEEP = 48;

/** The deterministic plan of one conversation: its turns, calls, files, timings and metrics. */
export function planOf(c: DConv, ctx: DCtx): Plan {
  const kept = planKept.get(c.id);
  if (kept) return kept;
  const r = mulberry32(c.seed ^ 0x51ed270b);
  const T = Math.max(1, c.prompts);
  const codex = c.harness === 'codex_cli';
  const kids = ctx.kidsOf(c);
  const swarmTurn = kids >= 3 ? hash32(c.id + 'swarm') % T : -1;
  const wantFail = !codex && T >= 3 && hash32(c.id + 'fail') % 4 === 0;
  const failTurn = wantFail ? hash32(c.id + 'failturn') % T : -1;
  const startMs = Date.parse(c.started_at);
  const dur = Math.max(8000, Math.min(c.dur, ctx.now - startMs));

  // timings: durations with a heavy tail (most seconds, a few many minutes), the rest of the span is idle between turns
  const d = Array.from({ length: T }, () => (r() < 0.03 ? 8 * 60e3 + r() * 32 * 60e3 : logn(r, 28e3, 1.0)));
  const groupsOf = (i: number) => (i === swarmTurn ? 2 : Math.min(7, Math.round(logn(r, 1.6, 0.7))));
  const groups = Array.from({ length: T }, (_, i) => groupsOf(i));
  groups.forEach((g, i) => { d[i] = d[i]! * (0.6 + 0.12 * g); if (i === swarmTurn) d[i] = Math.max(d[i]!, 10 * 60e3 + r() * 25 * 60e3); });
  let D = d.reduce((a, b) => a + b, 0);
  const avail = dur * 0.92;
  if (D > avail) { const f = avail / D; for (let i = 0; i < T; i++) d[i] = d[i]! * f; D = avail; }
  const gw = Array.from({ length: T }, () => logn(r, 1, 1.1)), GW = gw.slice(1).reduce((a, b) => a + b, 0) || 1;
  const starts: number[] = [];
  let at = startMs;
  for (let i = 0; i < T; i++) { if (i > 0) at += ((dur - D) * gw[i]!) / GW; starts.push(at); at += d[i]!; }

  const turns: PTurn[] = [];
  const failLen = 3 + Math.floor(r() * 5);
  // One in five conversations of four turns or more has a prompt nobody answered (an interrupt, a compaction's
  // summary): the real logs have them, with no response, no end and no duration. Never the first or last turn.
  const unanswered = T >= 4 && hash32(c.id + 'unanswered') % 5 === 0 ? 1 + (hash32(c.id + 'u') % (T - 2)) : -1;
  for (let i = 0; i < T; i++) {
    if (i === unanswered && i !== swarmTurn && i !== failTurn) {
      turns.push({ start: starts[i]!, end: starts[i]!, items: [], groups: 0, calls: [], answered: false });
      continue;
    }
    const items: Item[] = [], calls: PCall[] = [];
    const G = groups[i]!;
    const tr = mulberry32(c.seed ^ Math.imul(i + 1, 0x9e3779b1));
    for (let g = 0; g < G; g++) {
      if ((g === 0 && tr() < 0.35) || tr() < 0.1) items.push({ k: 'thinking', g });
      let n = 1 + Math.floor(tr() * 3);
      if (i === swarmTurn) { const m = Math.min(40, kids), a = Math.ceil(m / 2); n = g === 0 ? a : m - a; }
      if (i === failTurn && g === 0) n = Math.max(n, failLen + 1);
      for (let k = 0; k < n; k++) {
        const ord = i * 256 + Math.min(255, calls.length);
        let name: string, tag = '', cmd = '', file = '', op: PCall['op'] = '';
        if (i === swarmTurn) name = 'task.spawn';
        else if (codex) name = 'shell.execute';
        else name = weighted(tr, [['shell.execute', 6], ['file.read', 3.2], ['file.edit', 2], ['search.grep', 1.4], ['search.glob', 0.6], ['file.write', 0.5], ['web.fetch', 0.25], ['task.plan', 0.25]] as const);
        if (name === 'shell.execute') {
          const t = i === failTurn && calls.length < failLen ? 'shell:test' : weighted(tr, TAG_WEIGHTS);
          cmd = pick(tr, CMDS[t]!);
          if (codex && tr() < 0.4) cmd = `sed -n '1,120p' ${pick(tr, filesOfWorkspace(c.workspace))}`;
          tag = SHELL_TAGGED.has(c.harness) ? shellTagOf(cmd) : '';
        } else if (name === 'file.read' || name === 'file.edit' || name === 'file.write') {
          file = filesOfWorkspace(c.workspace)[zipf(tr, filesOfWorkspace(c.workspace).length)]!;
          op = name === 'file.read' ? 'r' : name === 'file.edit' ? 'e' : 'w';
        }
        const failing = codex ? false : i === failTurn && calls.length < failLen ? true : tr() < 0.03;
        const callMs = name === 'shell.execute' && tag === 'shell:test' ? logn(tr, 6000, 0.9) : name === 'task.spawn' ? 800 : name === 'web.fetch' ? logn(tr, 1800, 0.6) : logn(tr, 250, 0.9);
        const call: PCall = { ord, name, status: failing ? 'error' : 'success', tag, cmd, file, op, at: starts[i]! + ((g + 0.5) / (G + 1)) * d[i]! + k * 40, dur: Math.round(callMs), turn: i };
        calls.push(call); items.push({ k: 'call', g, call });
      }
      if (tr() < 0.25) items.push({ k: 'text', g, final: false });
    }
    items.push({ k: 'text', g: G, final: true });
    turns.push({ start: starts[i]!, end: starts[i]! + d[i]!, items, groups: G, calls, answered: true });
  }

  // metrics: cliffs in the long, a change of model in some, a spike or two
  const longish = T >= 25;
  const cliffs: number[] = [];
  if (T >= 120) cliffs.push(Math.round(T * (0.3 + 0.1 * r())), Math.round(T * (0.65 + 0.1 * r())));
  else if (longish && r() < 0.5) cliffs.push(Math.round(T * (0.45 + 0.2 * r())));
  const spikes = T >= 4 ? [Math.floor(r() * T), ...(T >= 40 ? [Math.floor(r() * T)] : [])] : [];
  const pool = ctx.poolOf(c.harness).filter((m) => m !== c.model);
  const change = T >= 6 && c.model !== null && pool.length > 0 && hash32(c.id + 'model') % 7 === 0 ? Math.round(T * (0.4 + 0.3 * r())) : -1;
  const other = change >= 0 ? pick(r, pool) : null;
  const models = Array.from({ length: T }, (_, i) => (change >= 0 && i >= change ? other : c.model));
  const session = c.harness === 'opencode' || c.harness === 'copilot_cli';
  const metrics = turnMetrics(
    { seed: c.seed, harness: c.harness, tokens: c.tokens, cost: c.cost, models, models2: change >= 0 ? { [change]: c.model } : undefined, session, cliffs, spikes },
    turns.map((t) => {
      const tags: Record<string, number> = {};
      let errors = 0;
      for (const k of t.calls) { if (k.tag) tags[k.tag] = (tags[k.tag] ?? 0) + 1; if (k.status === 'error') errors++; }
      return { start: t.start, end: t.end, responses: t.answered ? t.groups + 1 : 0, calls: t.calls.length, errors, tags };
    }),
  );
  const plan: Plan = { turns, metrics, session, swarmTurn, failRun: failTurn >= 0 ? [failTurn, failLen] : null };
  if (planKept.size >= PLAN_KEEP) planKept.delete(planKept.keys().next().value!);
  planKept.set(c.id, plan);
  return plan;
}

/** A conversation's file touches, from its own calls. Not kept: the shared index asks for thousands. */
export function touchesOf(c: DConv, ctx: DCtx): FileTouch[] {
  const out: FileTouch[] = [];
  for (const t of planOf(c, ctx).turns) for (const k of t.calls) if (k.op) out.push({ path: k.file, op: k.op, turn: k.turn, at: k.at });
  return out;
}

// ---- the call's content (lazy: only the call asked for is written) --------------------------------------------------

const CODE_LINES = ['import os', 'def main():', '    rows = load(path)', '    return [r for r in rows if r.ok]', 'class Store:', '    def __init__(self, db):', '        self.db = db', 'export const run = () => {', '  const rows = db.query(sql).all();', '  return rows;', '};', '# TODO: handle the empty case', 'SELECT id, started_at FROM conversations ORDER BY started_at DESC;', '.pan { display: grid; }', ''];
function callBody(c: DConv, k: PCall) {
  const r = mulberry32(c.seed ^ Math.imul(k.ord + 7, 0x85ebca6b));
  const lines = (n: number) => Array.from({ length: n }, () => pick(r, CODE_LINES)).join('\n');
  let input: Record<string, unknown>, result: string;
  const pathKey = c.harness === 'pi_agent' ? 'path' : c.harness === 'antigravity_cli' ? 'Path' : 'file_path';
  switch (k.name) {
    case 'shell.execute':
      input = c.harness === 'codex_cli' ? { raw: `bash -lc '${k.cmd}'` } : { command: k.cmd, description: k.cmd.split(' ')[0] };
      result = k.status === 'error' ? (k.tag === 'shell:test' ? 'FAILED tests/test_core.py::test_parse - AssertionError\n1 failed, 14 passed in 2.31s' : 'error: command failed with exit code 1') : k.tag === 'shell:vcs' ? 'On branch main\nnothing to commit, working tree clean' : lines(2 + Math.floor(r() * 10));
      break;
    case 'file.read': input = { [pathKey]: k.file }; result = lines(8 + Math.floor(r() * 40)); break;
    case 'file.edit': input = { [pathKey]: k.file, old_string: pick(r, CODE_LINES), new_string: pick(r, CODE_LINES) }; result = k.status === 'error' ? 'old_string not found in file' : `edited ${k.file}`; break;
    case 'file.write': input = { [pathKey]: k.file, content: lines(6 + Math.floor(r() * 20)) }; result = `wrote ${k.file}`; break;
    case 'search.grep': input = { pattern: pick(r, ['retry', 'TODO', 'parse', 'sqlite']), path: 'src' }; result = `src/core.py:${10 + Math.floor(r() * 200)}: ${pick(r, CODE_LINES)}`; break;
    case 'search.glob': input = { pattern: '**/*.ts' }; result = 'src/index.ts\nsrc/main.ts'; break;
    case 'web.fetch': input = { url: 'https://example.org/docs' }; result = 'Example Domain'; break;
    case 'task.spawn': input = { description: `Survey part ${k.ord % 256}`, prompt: 'Read the module and report what it does.' }; result = 'spawned'; break;
    default: input = { items: ['read', 'change', 'test'] }; result = 'plan recorded';
  }
  if (k.status === 'error' && k.name !== 'shell.execute' && k.name !== 'file.edit') result = 'Error: tool call failed';
  return { input: JSON.stringify(input), result: JSON.stringify({ content: result }), stdout: k.name === 'shell.execute' ? result : undefined };
}

const THINK = ['The failing test points at the cache; look there before touching the parser.', 'Two options: keep the interface and move the state, or split the module. The first is smaller.', 'Check the migration order before running it.', 'The error is only on CI, so it is probably environment, not code.'];

// ---- the response ----------------------------------------------------------------------------------------------------

export interface DetailOpts { thinking: boolean; content: boolean; metrics: boolean; anchor: string | null; at: number; from: number; to: number }

export function parseDetail(q: URLSearchParams): DetailOpts {
  const visible = (q.get('visible') ?? '').split(',').map((s) => s.trim());
  return {
    thinking: q.get('include_thinking') === 'true', content: q.get('include_tool_content') === 'true', metrics: visible.includes('metrics'),
    anchor: q.get('anchor'), at: Number(q.get('anchor_value')), from: Number(q.get('window_start') ?? 0), to: Number(q.get('window_end') ?? 0),
  };
}

export function detailBody(c: DConv, q: URLSearchParams, ctx: DCtx): { status: number; body: unknown } {
  const o = parseDetail(q), plan = planOf(c, ctx), T = plan.turns.length;
  let range = [0, T - 1];
  if (o.anchor) {
    if (o.anchor !== 'at_turn') return { status: 400, body: { error: 'unsupported anchor in this stand-in' } };
    if (!Number.isInteger(o.at) || o.at < 0 || o.at >= T) return { status: 400, body: { error: `turn ${q.get('anchor_value')} out of range` } };
    range = [o.at + o.from, o.at + o.to];
  }
  const rows = plan.metrics.rows;
  const turns: unknown[] = [];
  for (let i = Math.max(0, range[0]!); i <= Math.min(T - 1, range[1]!); i++) turns.push(turnJson(c, plan, i, o, ctx));
  const input = rows.reduce((n, x) => n + x.input_tokens, 0), output = rows.reduce((n, x) => n + x.output_tokens, 0);
  const responses = rows.reduce((n, x) => n + x.responses, 0);
  return {
    status: 200,
    body: {
      conversation: {
        id: c.id, workspace: c.workspace, model: c.model, started_at: c.started_at, tags: c.tags,
        total_tokens: c.tokens, cost: c.cost, turns, token_coverage: { responses, with_input: responses, with_output: responses, with_tokens: responses },
        total_input_tokens: input, total_output_tokens: output,
        // Inside the conversation, where the real route puts it.
        ...(o.metrics ? { turn_metrics: plan.metrics } : {}),
      },
    },
  };
}

function turnJson(c: DConv, plan: Plan, i: number, o: DetailOpts, ctx: DCtx) {
  const t = plan.turns[i]!, row = plan.metrics.rows[i]!;
  const r = mulberry32(c.seed ^ Math.imul(i + 1, 0x7f4a7c15));
  const narrative: Record<string, unknown>[] = [];
  const resp = (g: number) => idOf(c, 'R', i * 256 + g);
  // The route's walk (api/conversations.py `_build_narrative`): a response's calls wait for its next text (or its
  // thinking, when thinking is asked for) or its end. Without tool content they flush as the real route sends them
  // (measured on a copy of an archive, ui/target/wave2/reports/foundation.md "Job 1"): a run of one name and one
  // status is one `tool_call` block with its count, its id only when it is one call, no input or result
  // (`_collapse_tool_details`); with `visible=metrics` the run carries the union of its calls' tags, sorted.
  let pendingThinking = false;
  let pendingTools: PCall[] = [];
  const flush = () => {
    if (pendingThinking && !o.thinking) { narrative.push({ type: 'thinking' }); pendingThinking = false; }
    if (pendingTools.length && !o.content) {
      for (let a = 0; a < pendingTools.length;) {
        let z = a;
        while (z + 1 < pendingTools.length && pendingTools[z + 1]!.name === pendingTools[a]!.name && pendingTools[z + 1]!.status === pendingTools[a]!.status) z++;
        const run = pendingTools.slice(a, z + 1), first = run[0]!;
        narrative.push({
          type: 'tool_call', name: first.name, count: run.length, status: first.status,
          ...(run.length === 1 ? { tool_call_id: idOf(c, 'C', first.ord) } : {}), event_id: resp(group),
          ...(o.metrics ? { tags: [...new Set(run.map((k) => k.tag).filter(Boolean))].sort() } : {}),
        });
        a = z + 1;
      }
      pendingTools = [];
    }
  };
  let nb = 0;
  let group = -1;
  for (const it of t.items) {
    // A new response: what the last one left waiting is flushed with it.
    if (it.g !== group) { flush(); group = it.g; }
    if (it.k === 'text') {
      flush();
      const text = it.final ? (i === 0 ? c.reply : ctx.paragraph(r)) : ctx.paragraph(r);
      narrative.push({ type: 'text', content: text, event_id: resp(it.g), block_id: idOf(c, 'B', i * 256 + nb++) });
    } else if (it.k === 'thinking') {
      if (o.thinking) { flush(); narrative.push({ type: 'thinking', content: pick(r, THINK), event_id: resp(it.g), block_id: idOf(c, 'B', i * 256 + nb++) }); } else pendingThinking = true;
    } else if (o.content) {
      flush();
      const body = callBody(c, it.call);
      narrative.push({
        type: 'tool_call', name: it.call.name, count: 1, status: it.call.status, input: body.input, result: body.result, tool_call_id: idOf(c, 'C', it.call.ord), event_id: resp(it.g),
        ...(o.metrics ? { tags: it.call.tag ? [it.call.tag] : [] } : {}),
      });
    } else pendingTools.push(it.call);
  }
  flush();
  const prompt = i === 0 ? c.opening || null : ctx.openingFor(r);
  return {
    timestamp: isoS(t.start), prompt, ...(prompt ? { prompt_id: idOf(c, 'P', i * 256) } : { preamble: true }),
    tokens: { input: row.input_tokens, output: row.output_tokens },
    response_ids: t.answered ? Array.from({ length: t.groups + 1 }, (_, g) => resp(g)) : [],
    tool_call_ids: t.calls.map((k) => idOf(c, 'C', k.ord)),
    narrative,
  };
}

/** `GET /api/v1/events/:id` for a call this stand-in wrote. */
export function eventBody(id: string, ctx: DCtx): { status: number; body: unknown } {
  const miss = { status: 404, body: { error: `event not found: ${id}` } };
  if (id.length !== 26 || id[19] !== 'C') return miss;
  const c = ctx.byPrefix(id.slice(0, 19));
  if (!c) return miss;
  const ord = un32(id.slice(20)), plan = planOf(c, ctx), turn = Math.floor(ord / 256);
  const k = plan.turns[turn]?.calls.find((x) => x.ord === ord);
  if (!k) return miss;
  const body = callBody(c, k);
  const g = plan.turns[turn]!.items.find((x) => x.k === 'call' && x.call === k)!.g;
  return {
    status: 200,
    body: {
      id, kind: 'tool_call', conversation_id: c.id, parent_id: idOf(c, 'R', turn * 256 + g), external_id: `toolu_${id}`, timestamp: iso(k.at), tags: k.tag ? [k.tag] : [],
      conversation: { id: c.id, started_at: c.started_at, workspace: c.workspace, model: c.model },
      tool_call: { tool_name: k.name, status: k.status, input: body.input, result: body.result, attributes: { completed_at: iso(k.at + k.dur), ...(body.stdout ? { stdout: body.stdout } : {}) } },
    },
  };
}

/** `/conversations/:id/files` for a conversation of the 20,000 stand-in, `shared` from the same workspace. */
export function filesBodyOf(c: DConv, ctx: DCtx) {
  const idx = sharedIndexOf(c.workspace, ctx);
  const own = touchesOf(c, ctx);
  const ids = new Set<string>();
  for (const p of new Set(own.map((f) => f.path))) for (const oid of idx.paths.get(p) ?? []) ids.add(oid);
  return buildFiles(c.id, c.harness, own, [...ids].map((id) => ({ id, touches: idx.touches.get(id)! })), c.harness !== 'codex_cli');
}
// path -> conversation ids, and conversation id -> its touches, per workspace; built on the first ask, then kept.
const wsIndex = new Map<string, { paths: Map<string, string[]>; touches: Map<string, FileTouch[]> }>();
function sharedIndexOf(ws: string, ctx: DCtx) {
  let ix = wsIndex.get(ws);
  if (!ix) {
    ix = { paths: new Map(), touches: new Map() };
    for (const o of ctx.inWorkspace(ws)) {
      if (o.harness === 'codex_cli') continue;
      const touches = touchesOf(o, ctx);
      if (!touches.length) continue;
      ix.touches.set(o.id, touches);
      for (const path of new Set(touches.map((f) => f.path))) (ix.paths.get(path) ?? ix.paths.set(path, []).get(path)!).push(o.id);
    }
    wsIndex.set(ws, ix);
  }
  return ix;
}

// ---- tags, in memory --------------------------------------------------------------------------------------------------

export function applyTagTo(body: any, find: (id: string) => { tags: string[] } | undefined): { status: number; body: unknown } {
  const bad = (error: string, status = 400) => ({ status, body: { error } });
  if (body === null || typeof body !== 'object' || Array.isArray(body)) return bad('request body must be a JSON object');
  if (body.action !== 'apply' && body.action !== 'remove') return bad(`unsupported action: ${body.action}`);
  if (!Array.isArray(body.tags) || body.tags.length === 0 || !body.tags.every((t: unknown) => typeof t === 'string' && t.trim() !== '')) return bad('tags must be a non-empty list of names');
  if (body.entity_type !== 'conversation') return bad(`unsupported entity_type: ${body.entity_type}`);
  if (typeof body.entity_id !== 'string' || body.entity_id === '') return bad('entity_id or last required');
  const c = find(body.entity_id);
  if (!c) return bad('no matching entities found', 404);
  const results = body.tags.map((tag: string) => {
    const has = c.tags.includes(tag);
    if (body.action === 'apply') { if (!has) c.tags.push(tag); return { tag, status: 'applied', count: 1 }; }
    if (has) c.tags = c.tags.filter((x) => x !== tag);
    return has ? { tag, status: 'removed', count: 1 } : { tag, status: 'not_found', count: 0 };
  });
  return { status: 200, body: { action: body.action, results } };
}
