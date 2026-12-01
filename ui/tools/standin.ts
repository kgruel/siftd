// A big stand-in for `siftd serve --ui <dist>`: the static files of a build plus
// the JSON API the UI reads, on one origin, over a deterministic synthetic archive.
//   bun ui/tools/standin.ts --n 20000 --dist ui/dist.next --port 8794 [--seed 7] [--no-index] [--empty 590] [--pending 40]
// --no-index: /api/v1/atlas answers status "no_index" (and /related too), so the empty sheet can be captured.
// --empty, --pending: the atlas leaves that many conversations unplaced, drawn by id: the empty have no exchange
// to embed (`index.conversations_empty`), the pending wait for `siftd embed`; /related answers `not_indexed` for both.
// No Math.random, no clock: "now" is fixed, so the same flags give the same bytes.
import { existsSync, statSync } from 'node:fs';
import { join, normalize, resolve, sep } from 'node:path';
import { atlasHandlers } from './standin-atlas.ts';
import { applyTagTo, detailBody, eventBody, filesBodyOf, planOf, type DConv, type DCtx } from './standin-detail.ts';

const args = process.argv.slice(2);
const flag = (name: string, fallback: string) => {
  const i = args.indexOf(`--${name}`);
  return i >= 0 && args[i + 1] !== undefined ? args[i + 1]! : fallback;
};
const N = Math.max(0, Math.floor(Number(flag('n', '20000'))));
const PORT = Number(flag('port', '8794'));
const SEED = Number(flag('seed', '7'));
const DIST = resolve(flag('dist', 'ui/dist'));
const NO_INDEX = args.includes('--no-index');
const HELD = { empty: Math.max(0, Math.floor(Number(flag('empty', '0')))), pending: Math.max(0, Math.floor(Number(flag('pending', '0')))) };
const NOW = Date.parse('2026-11-28T12:00:00Z');

// ---- PRNG ----------------------------------------------------------------
function mulberry32(seed: number) {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}
type Rng = () => number;
const gauss = (r: Rng) => Math.sqrt(-2 * Math.log(1 - r())) * Math.cos(2 * Math.PI * r());
const pick = <T,>(r: Rng, xs: readonly T[]): T => xs[Math.floor(r() * xs.length)]!;
function weighted<T>(r: Rng, items: readonly (readonly [T, number])[]): T {
  let total = 0;
  for (const [, w] of items) total += w;
  let x = r() * total;
  for (const [v, w] of items) if ((x -= w) < 0) return v;
  return items[items.length - 1]![0];
}

// ---- vocabulary ----------------------------------------------------------
const VERBS = ['Fix', 'Add', 'Refactor', 'Review', 'Debug', 'Write', 'Rename', 'Remove', 'Explain', 'Optimize', 'Move', 'Clean up', 'Investigate', 'Document', 'Port', 'Split', 'Simplify', 'Check', 'Update', 'Wire up'];
// Weights set how often a search word lands: sqlite, migration, refactor, test, deploy, css.
const OBJECTS: readonly (readonly [string, number])[] = [
  ['the sqlite schema', 6], ['the sqlite connection pool', 3], ['the database migration', 6], ['the migration runner', 3], ['the FTS5 index', 3],
  ['the test suite', 6], ['the flaky integration test', 4], ['unit tests for the parser', 4], ['the deploy script', 4], ['the deploy pipeline', 3],
  ['the CSS layout', 4], ['the css grid on the settings page', 2], ['the stylesheet', 2], ['the login form', 3], ['the auth middleware', 3],
  ['the CLI argument parser', 3], ['the config loader', 3], ['the adapter interface', 3], ['the ingest loop', 3], ['the retry logic', 3],
  ['the pagination helper', 2], ['the search ranking', 3], ['the embedding cache', 2], ['the websocket handler', 2], ['the build step', 3],
  ['the docker image', 2], ['the CI workflow', 3], ['the logging setup', 2], ['the error taxonomy', 2], ['the date formatting', 2],
  ['the cost report', 2], ['the pricing table', 2], ['the session export', 2], ['the markdown renderer', 2], ['the router', 3],
  ['the state machine', 2], ['the cache invalidation', 2], ['the type errors', 3], ['the memory leak', 2], ['the slow query', 3],
  ['the README', 2], ['the changelog', 1], ['the release script', 2], ['the lockfile', 1], ['the API client', 3],
  ['the serializer', 2], ['the dashboard chart', 2], ['the terminal output', 2], ['the keyboard shortcuts', 2], ['the file watcher', 2],
  ['the rate limiter', 2], ['the background worker', 2], ['the permissions check', 2], ['the telemetry opt-out', 1], ['the onboarding flow', 2],
  ['the mobile layout', 2], ['the font loading', 1], ['the image upload', 2], ['the backup job', 2], ['the schema validator', 2],
];
const TAILS = ['', '', '', ' before we merge it', ' so the build is green again', ' without changing behavior', ' and add a regression test', ' and keep the public API stable',
  ' as discussed in the last session', ' -- it fails on CI only', ' and explain the trade-offs', ' using the existing helpers', ' in small commits', ' and update the docs',
  ' since the old approach is too slow', ' and make it work on Windows too', ' with as little new code as possible', ' and tell me what you changed'];
const QUESTIONS = ['Why does {o} behave differently in production?', 'How should we structure {o}?', 'Is {o} safe to change right now?', 'What is the cleanest way to handle {o}?', 'Can you walk me through {o}?'];
const REPLY_OPEN = ['I looked at', 'I read through', 'I traced', 'I reworked', 'I checked', 'I rewrote', 'I profiled'];
const REPLY_MID = ['and found the cause in a stale cache entry.', 'and the change is small and local.', 'and added a test that fails without the fix.', 'and the old path is now removed.', 'and everything passes locally.', 'and noticed a second problem worth a follow-up.', 'but the behavior depends on ordering, so I kept it explicit.'];
const CODE = [
  '```sql\nCREATE INDEX idx_conv_started ON conversations(started_at);\n```', '```ts\nconst rows = db.query(sql).all(...params);\nreturn rows.map(toSummary);\n```',
  '```python\nfor path in sorted(root.glob("*.jsonl")):\n    ingest(path)\n```', '```css\n.pan { display: grid; grid-template-columns: 1fr auto; }\n```', '```sh\n./dev check && git commit -am "fix"\n```',
];
const LISTS = ['- read the existing implementation\n- add a failing test\n- make the minimal change\n- run the suite', '1. back up the database\n2. run the migration\n3. verify row counts\n4. drop the old table', '- keep the interface\n- move the state out\n- delete the dead branch'];
const TOOLS = ['shell.execute', 'file.read', 'file.edit', 'file.write', 'search.grep', 'search.glob', 'web.fetch', 'task.plan'];
const TAGS = ['review', 'keep', 'bug', 'idea', 'export', 'todo'];
const WS_NAMES = ['siftd', 'portal', 'archive', 'exact', 'lantern', 'harbor', 'quill', 'atlas', 'ember', 'tessera', 'orchard', 'beacon', 'cobalt', 'drift', 'fathom', 'gantry', 'hollow', 'ingot', 'juniper', 'kiln', 'loom', 'mosaic', 'nimbus', 'osprey', 'parcel', 'quarry', 'ripple', 'sextant', 'trellis', 'umbra', 'vellum', 'wicker', 'xylem', 'yarrow', 'zephyr', 'bench', 'dotfiles', 'notes', 'scratch', 'blog', 'ledger', 'relay', 'sparrow', 'tundra', 'vector', 'willow', 'anvil', 'bramble', 'cinder', 'dune'];

const MODELS: Record<string, readonly (readonly [string | null, number])[]> = {
  claude_code: [['claude-opus-5-5', 3], ['claude-sonnet-5-5', 5], ['claude-fable-5-2', 2], ['claude-haiku-5-5', 1]],
  codex_cli: [['gpt-6.2-astra', 5], ['gpt-6.1-sol', 3], ['gpt-6-luna', 2]],
  antigravity_cli: [['Gemini 4 Hydrogen (Medium)', 3], ['Gemini 4 Neon (High)', 2]],
  mixed: [['deepseek-flash', 4], ['claude-sonnet-5-5', 2], ['gpt-6.1-sol', 2], ['gemini-4-neon', 1]],
};
const HARNESS: readonly (readonly [string, number])[] = [['claude_code', 60], ['codex_cli', 25], ['antigravity_cli', 10], ['pi_agent', 3], ['opencode', 0.8], ['copilot_cli', 0.7], ['aider', 0.5]];
const RATE: Record<string, number> = { 'claude-opus-5-5': 6, 'claude-sonnet-5-5': 1.6, 'claude-fable-5-2': 9, 'claude-haiku-5-5': 0.4, 'gpt-6.2-astra': 3, 'gpt-6.1-sol': 1.5, 'gpt-6-luna': 0.5, 'deepseek-flash': 0.15 };

// ---- corpus --------------------------------------------------------------
interface Conv {
  seed: number; id: string; workspace: string; harness: string; model: string | null; started_at: string; prompts: number;
  tokens: number; cost: number | null; tags: string[]; opening: string; reply: string; hay: string;
  /** The conversation this one ran inside (a sub-agent), its type and task. */
  parent?: Conv; agent_type: string; agent_description: string;
  /** Wall-clock length in milliseconds, and the git branch ('' when none). */
  dur: number; branch: string;
}
const BRANCHES: readonly (readonly [string, number])[] = [['main', 40], ['feat/sieve', 8], ['feat/economy', 6], ['fix/search-ranking', 5], ['ui/sieve', 8], ['release/0.9', 3], ['chore/deps', 3], ['wave1/swarms', 4], ['spike/embeddings', 3], ['fix/flaky-tests', 4]];
const AGENT_TYPES: readonly (readonly [string, number])[] = [['workflow-subagent', 113], ['general-purpose', 89], ['Explore', 4], ['fork', 1]];
const SHELL_TAGS: readonly (readonly [string, number])[] = [['shell:file', 43], ['shell:search', 29], ['shell:vcs', 11], ['shell:test', 7], ['shell:python', 7], ['shell:shell', 2], ['shell:node', 1]];
const CROCKFORD = '0123456789ABCDEFGHJKMNPQRSTVWXYZ';
const ulid = (ms: number, r: Rng) => {
  let t = '', x = ms;
  for (let i = 0; i < 10; i++) { t = CROCKFORD[x % 32] + t; x = Math.floor(x / 32); }
  let tail = '';
  for (let i = 0; i < 16; i++) tail += CROCKFORD[Math.floor(r() * 32)];
  return t + tail;
};
const normalizeText = (s: string) => ` ${s.toLowerCase().split(/[^a-z0-9]+/).filter(Boolean).join(' ')} `;

function openingFor(r: Rng): string {
  const obj = weighted(r, OBJECTS);
  if (r() < 0.14) return pick(r, QUESTIONS).replace('{o}', obj);
  return `${pick(r, VERBS)} ${obj}${pick(r, TAILS)}.`;
}
const replyFor = (r: Rng, opening: string) => {
  const obj = weighted(r, OBJECTS);
  return `${pick(r, REPLY_OPEN)} ${opening ? obj : 'the repository'} ${pick(r, REPLY_MID)}`;
};

// Wall-clock length: long-tailed, median about 8 minutes, a few runs of days.
function durationOf(r: Rng): number {
  if (r() < 0.05) return Math.min(6.5 * 864e5, Math.exp(Math.log(8 * 36e5) + r() * Math.log(18)) );
  return Math.min(6.5 * 864e5, Math.max(8e3, Math.exp(Math.log(8 * 6e4) + 1.55 * gauss(r))));
}

/**
 * Durations and branches for every conversation, and the swarms: about half of
 * all rows are sub-agents grouped under about 7% of the others (sizes long-tailed,
 * 1 to 38). A sub-agent runs in its parent's workspace and service, and starts
 * while its parent runs.
 */
function buildLineage(out: Conv[], seed: number, times: number[]): void {
  const r = mulberry32(seed * 6151 + 29);
  for (const c of out) {
    const d = mulberry32(c.seed ^ 0x2545f491);
    c.dur = Math.round(durationOf(d));
    c.branch = c.harness === 'claude_code' ? weighted(d, BRANCHES) : c.harness === 'antigravity_cli' && d() < 0.1 ? weighted(d, BRANCHES) : '';
  }
  const n = out.length;
  const kids = Math.floor(n / 2), parents = Math.min(Math.max(0, n - kids), Math.max(kids > 0 ? 1 : 0, Math.round(0.07 * (n - kids))));
  if (kids === 0 || parents === 0) return;
  // A deterministic shuffle: the first `parents` are parents, the next `kids` their children.
  const order = Array.from({ length: n }, (_, i) => i);
  for (let i = n - 1; i > 0; i--) { const j = Math.floor(r() * (i + 1)); [order[i], order[j]] = [order[j]!, order[i]!]; }
  const sizes = Array.from({ length: parents }, () => Math.min(38, Math.max(1, Math.round(Math.exp(Math.log(10) + 1.0 * gauss(r))))));
  let total = sizes.reduce((a, b) => a + b, 0);
  for (let guard = 0; total !== kids && guard < 1e6; guard++) {
    const i = Math.floor(r() * parents);
    if (total < kids && sizes[i]! < 38) { sizes[i]!++; total++; }
    else if (total > kids && sizes[i]! > 1) { sizes[i]!--; total--; }
  }
  let k = parents;
  for (let p = 0; p < parents; p++) {
    const parent = out[order[p]!]!;
    parent.dur = Math.max(parent.dur, 20 * 6e4 + Math.round(r() * 3 * 36e5));
    const t0 = Date.parse(parent.started_at);
    for (let s = 0; s < sizes[p]! && k < n; s++, k++) {
      const child = out[order[k]!]!;
      child.parent = parent;
      child.harness = parent.harness;
      child.workspace = parent.workspace;
      child.branch = parent.branch;
      child.model = r() < 0.75 ? parent.model : weighted(r, parent.harness in MODELS ? MODELS[parent.harness]! : MODELS.mixed!);
      child.dur = Math.round(Math.min(parent.dur, child.dur));
      const at = Math.min(NOW - 6e4, t0 + Math.floor((0.02 + 0.9 * r()) * parent.dur / 1000) * 1000);
      child.started_at = new Date(at).toISOString().replace('.000Z', 'Z');
      times[order[k]!] = at;
      if (parent.harness === 'claude_code') {
        child.agent_type = weighted(r, AGENT_TYPES);
        child.agent_description = `${pick(r, VERBS)} ${weighted(r, OBJECTS)}`.slice(0, 40);
      } else if (r() < 0.45) { child.opening = ''; }
    }
  }
}

function buildCorpus(n: number, seed: number): Conv[] {
  const r = mulberry32(seed * 7919 + 13);
  // Timestamps: 18 months, weekday and daytime bias, bursts around ~40 centres.
  const start = Date.parse('2025-05-28T12:00:00Z');
  const span = NOW - start;
  const centres = Array.from({ length: 40 }, () => start + r() * span);
  const times: number[] = [];
  while (times.length < n) {
    let t = r() < 0.3 ? pick(r, centres) + gauss(r) * 36e5 * 36 : start + r() * span;
    const d = new Date(t);
    const dow = d.getUTCDay();
    if ((dow === 0 || dow === 6) && r() > 0.3) continue;
    const hour = r() < 0.12 ? r() * 24 : Math.min(23.9, Math.max(0, 14 + gauss(r) * 3.2));
    t = Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate()) + hour * 36e5;
    if (t < start || t > NOW - 6e4) continue;
    times.push(Math.floor(t / 1000) * 1000);
  }
  // Workspaces: Zipf-like long tail.
  const wsWeights = WS_NAMES.map((name, i) => [name, 1 / Math.pow(i + 1, 1.05)] as const);
  const out: Conv[] = [];
  for (let i = 0; i < n; i++) {
    const cs = Math.floor(r() * 2 ** 31);
    const c = mulberry32(cs);
    const harness = weighted(c, HARNESS);
    const pool = harness in MODELS ? MODELS[harness]! : MODELS.mixed!;
    const model = c() < 0.03 ? null : weighted(c, pool);
    const zp = gauss(c);
    const prompts = c() < 0.06 ? 0 : Math.min(60, Math.max(1, Math.round(Math.exp(Math.log(4) + 1.1 * zp))));
    const tokens = Math.round(Math.min(80e6, Math.max(2000, Math.exp(Math.log(6e5) + 1.4 * (0.5 * zp + 0.87 * gauss(c))))));
    const cost = c() < 0.09 ? null : Math.round(tokens / 1e6 * (RATE[model ?? ''] ?? 1) * (0.6 + c() * 0.8) * 100) / 100;
    const tags = c() < 0.06 ? [pick(c, TAGS)] : [];
    const opening = c() < 0.04 ? '' : openingFor(c);
    const reply = replyFor(c, opening);
    out.push({
      seed: cs, id: '', workspace: `/home/ada/code/${weighted(c, wsWeights)}`, harness, model, started_at: new Date(times[i]!).toISOString().replace('.000Z', 'Z'),
      prompts, tokens, cost, tags, opening, reply, hay: normalizeText(`${opening} ${reply}`),
      agent_type: '', agent_description: '', dur: 0, branch: '',
    });
  }
  buildLineage(out, seed, times);
  out.sort((a, b) => Date.parse(a.started_at) - Date.parse(b.started_at) || a.seed - b.seed);
  const ir = mulberry32(seed * 104729 + 7);
  let last = '';
  for (const c of out) {
    let id = ulid(Date.parse(c.started_at), ir);
    if (id <= last) id = last.slice(0, 25) + CROCKFORD[Math.min(31, CROCKFORD.indexOf(last[25]!) + 1)]!;
    c.id = last = id;
  }
  // One harness records no price at all: every antigravity conversation is unpriced.
  for (const c of out) if (c.harness === 'antigravity_cli') c.cost = null;
  // A few conversations are long (200 turns and more): the X-Ray needs a deep bore. Top-level claude_code ones.
  const lr = mulberry32(seed * 40503 + 11);
  const pool = out.filter((c) => !c.parent && c.harness === 'claude_code' && c.model !== null && Date.parse(c.started_at) < NOW - 3 * 864e5);
  const prompts = [420, 310, 260, 230, 210, 204];
  for (let k = 0; k < prompts.length && pool.length > 0; k++) {
    const c = pool.splice(Math.floor(lr() * pool.length), 1)[0]!;
    c.prompts = prompts[k]!;
    c.dur = Math.round(prompts[k]! * (2.5 + 2.5 * lr()) * 6e4);
    c.tokens = Math.round(30e6 + lr() * 50e6);
    c.cost = Math.round(c.tokens / 1e6 * (RATE[c.model ?? ''] ?? 1) * (0.6 + lr() * 0.8) * 100) / 100;
  }
  return out;
}

const t0 = performance.now();
const CORPUS = buildCorpus(N, SEED);
const BY_ID = new Map(CORPUS.map((c) => [c.id, c]));
const NEWEST_FIRST = [...CORPUS].reverse();

// ---- Wave 2: what the detail, atlas, related and files routes need to know of this archive ----------------
const KIDS = new Map<string, number>();
for (const c of CORPUS) if (c.parent) KIDS.set(c.parent.id, (KIDS.get(c.parent.id) ?? 0) + 1);
const BY_PREFIX = new Map<string, Conv>();
for (const c of CORPUS) BY_PREFIX.set(c.id.slice(0, 19), c);
const BY_WS = new Map<string, Conv[]>();
for (const c of CORPUS) (BY_WS.get(c.workspace) ?? BY_WS.set(c.workspace, []).get(c.workspace)!).push(c);
const dctx: DCtx = {
  now: NOW,
  openingFor: (r) => openingFor(r),
  paragraph: (r) => paragraph(r),
  poolOf: (h) => (h in MODELS ? MODELS[h]! : MODELS.mixed!).map(([m]) => m).filter((m): m is string => m !== null),
  kidsOf: (c) => KIDS.get(c.id) ?? 0,
  byPrefix: (p) => BY_PREFIX.get(p),
  inWorkspace: (w) => BY_WS.get(w) ?? [],
  find: (id) => BY_ID.get(id),
};
const asD = (c: Conv) => c as DConv;
const atlasConvs = CORPUS.map((c) => ({ id: c.id, workspace: c.workspace, harness: c.harness, title: c.opening, parent: c.parent?.id ?? null }));
const wave2 = atlasHandlers({ convs: () => atlasConvs, seed: SEED, noIndex: NO_INDEX, held: HELD, json: (b, st) => json(b, st) });

// ---- API ------------------------------------------------------------------
const json = (body: unknown, status = 200) => Response.json(body, { status, headers: { 'cache-control': 'no-store' } });

// Tool calls, failures and tags: seeded by the conversation, so the same bytes come every time.
// A failure is never recorded for Codex (api.md section 9): about 40% of the rest have at least one.
const tally = (counts: Record<string, number>) => Object.fromEntries(Object.entries(counts).sort((a, b) => b[1] - a[1]));
const factsCache = new WeakMap<Conv, { calls: Record<string, number>; errors: Record<string, number>; tags: Record<string, number>; failed: number }>();
function toolFacts(c: Conv) {
  let f = factsCache.get(c);
  if (!f) {
    const r = mulberry32(c.seed ^ 0x7f4a7c15);
    const calls: Record<string, number> = {}, errors: Record<string, number> = {}, tags: Record<string, number> = {};
    const total = Math.round(Math.max(0, Math.min(400, Math.exp(Math.log(Math.max(1, c.prompts) * 6) + 0.8 * gauss(r)))));
    for (let i = 0; i < total; i++) {
      const name = weighted(r, [['shell.execute', 6], ['file.read', 3], ['file.edit', 2], ['search.grep', 1.5], ['search.glob', 0.7], ['file.write', 0.6], ['web.fetch', 0.3], ['task.plan', 0.3]] as const);
      calls[name] = (calls[name] ?? 0) + 1;
      if (name === 'shell.execute') { const tag = weighted(r, SHELL_TAGS); tags[tag] = (tags[tag] ?? 0) + 1; }
    }
    let failed = 0;
    if (c.harness !== 'codex_cli' && total > 0 && r() < 0.4) {
      failed = 1 + Math.floor(-Math.log(1 - r()) * 1.6);
      for (let i = 0; i < failed; i++) { const name = pick(r, Object.keys(calls)); errors[name] = (errors[name] ?? 0) + 1; }
    }
    f = { calls: tally(calls), errors: tally(errors), tags: tally(tags), failed };
    factsCache.set(c, f);
  }
  return f;
}

// Token and dollar parts that add up to the row: 97% of input read from cache, claude_code split into the two
// write tiers, only codex recording reasoning, and no dollar part when the row has no price (api.md 2d).
function economyOf(c: Conv) {
  const r = mulberry32(c.seed ^ 0x3c6ef372);
  const output = Math.round(c.tokens * (0.02 + 0.04 * r()));
  const input = c.tokens - output;
  const read = Math.round(input * (0.955 + 0.03 * r()));
  const written = Math.round(input * (0.01 + 0.015 * r()));
  const t5 = Math.round(written * 0.58);
  const part = (share: number) => (c.cost === null ? null : Math.round(c.cost * share * 1e6) / 1e6);
  return {
    input_tokens: input, cache_read_tokens: read, cache_creation_tokens: written,
    cache_creation_5m_tokens: c.harness === 'claude_code' ? t5 : null, cache_creation_1h_tokens: c.harness === 'claude_code' ? written - t5 : null,
    output_tokens: output, reasoning_tokens: c.harness === 'codex_cli' ? Math.round(output * 0.3) : null,
    cost_uncached_input: part(0.06), cost_cache_read: part(0.52), cost_cache_write: part(0.18), cost_output: part(0.24), cache_dividend: part(11),
  };
}

function summary(c: Conv, visible: Set<string>) {
  const s: Record<string, unknown> = {
    id: c.id, workspace: c.workspace, model: c.model, started_at: c.started_at, prompts: c.prompts, responses: Math.max(1, c.prompts),
    tokens: c.tokens, cost: c.cost, tags: c.tags,
  };
  if (visible.has('harness')) s.harness = c.harness;
  if (visible.has('opening')) { if (c.opening) s.opening = c.opening; else s.preamble = true; }
  if (visible.has('lineage') && c.parent) {
    s.parent_id = c.parent.id;
    s.links = [{ kind: 'subagent', parent_id: c.parent.id }];
    if (c.agent_type) s.agent_type = c.agent_type;
    if (c.agent_description) s.agent_description = c.agent_description;
  }
  if (visible.has('timing')) {
    const f = toolFacts(c);
    s.ended_at = new Date(Math.min(NOW, Date.parse(c.started_at) + c.dur)).toISOString().replace('.000Z', 'Z');
    if (c.branch) s.branch = c.branch;
    s.error_count = f.failed;
    s.tool_calls = f.calls;
    s.tool_errors = f.errors;
    s.tool_tags = f.tags;
  }
  if (visible.has('economy')) Object.assign(s, economyOf(c));
  return s;
}

type Term = { text: string; prefix: boolean };
// Quoted terms: "word"* is a prefix, "phrase" is exact words. Bare words (no quotes) are prefixes.
function parseTerms(search: string): Term[] {
  const terms: Term[] = [];
  const re = /"([^"]*)"(\*)?|(\S+)/g;
  for (let m; (m = re.exec(search)); ) {
    const text = normalizeText(m[1] ?? m[3] ?? '').trim();
    if (text) terms.push({ text, prefix: m[1] === undefined || m[2] === '*' });
  }
  return terms;
}
const mentions = (c: Conv, terms: Term[]) => terms.every((t) => c.hay.includes(t.prefix ? ` ${t.text}` : ` ${t.text} `));
const cache = new Map<string, Conv[]>();
function matching(search: string): Conv[] {
  const terms = parseTerms(search);
  if (terms.length === 0) return NEWEST_FIRST;
  const key = JSON.stringify(terms);
  let hit = cache.get(key);
  if (!hit) {
    hit = NEWEST_FIRST.filter((c) => mentions(c, terms));
    if (cache.size > 200) cache.clear();
    cache.set(key, hit);
  }
  return hit;
}

function paragraph(r: Rng): string {
  const obj = weighted(r, OBJECTS);
  let t = `${pick(r, REPLY_OPEN)} ${obj} ${pick(r, REPLY_MID)}`;
  if (r() < 0.3) t += ` The **key change** is in \`${pick(r, ['schema.sql', 'main.ts', 'ingest.py', 'app.css', 'config.toml'])}\`.`;
  if (r() < 0.2) t += `\n\n${pick(r, LISTS)}`;
  if (r() < 0.25) t += `\n\n${pick(r, CODE)}`;
  return t;
}

// ---- The assay's three routes (ui/assay.contract; api.md §4, §6, §7) -------
// The whole archive's economy, the workspaces and one by id, the labels with their weeks.
let economyKept: unknown = null;
function archiveEconomy() {
  if (economyKept) return economyKept;
  const t = { input: 0, read: 0, written: 0, output: 0, w5: 0, w1: 0, reasoning: 0 };
  const d = { uncached: 0, read: 0, write: 0, output: 0, dividend: 0, total: 0 };
  let pricedIn = 0, pricedOut = 0, priced = 0;
  for (const c of CORPUS) {
    const e = economyOf(c);
    t.input += e.input_tokens; t.read += e.cache_read_tokens; t.written += e.cache_creation_tokens; t.output += e.output_tokens;
    t.w5 += e.cache_creation_5m_tokens ?? 0; t.w1 += e.cache_creation_1h_tokens ?? 0; t.reasoning += e.reasoning_tokens ?? 0;
    if (c.cost !== null) {
      priced++; pricedIn += e.input_tokens; pricedOut += e.output_tokens; d.total += c.cost;
      d.uncached += e.cost_uncached_input ?? 0; d.read += e.cost_cache_read ?? 0; d.write += e.cost_cache_write ?? 0; d.output += e.cost_output ?? 0; d.dividend += e.cache_dividend ?? 0;
    }
  }
  const r6 = (x: number) => Math.round(x * 1e6) / 1e6, pct = (a: number, b: number) => (b > 0 ? Math.round((a / b) * 10000) / 100 : 0);
  economyKept = {
    scope: { model: null, workspace_id: null }, conversations: CORPUS.length,
    tokens: { input: t.input, uncached_input: t.input - t.read - t.written, cache_read: t.read, cache_creation: t.written, output: t.output },
    cache: { hit_pct: pct(t.read, t.input), has_cache: t.read + t.written > 0 },
    detail_tokens: { reasoning: { tokens: t.reasoning, conversations: CORPUS.filter((c) => c.harness === 'codex_cli').length }, cache_creation_5m: { tokens: t.w5, conversations: CORPUS.filter((c) => c.harness === 'claude_code').length }, cache_creation_1h: { tokens: t.w1, conversations: CORPUS.filter((c) => c.harness === 'claude_code').length } },
    cost: priced > 0 ? { total: Math.round(d.total * 1e4) / 1e4, uncached_input: r6(d.uncached), cache_read: r6(d.read), cache_write: r6(d.write), output: r6(d.output), cache_dividend: r6(d.dividend), priced_input_tokens: pricedIn, priced_output_tokens: pricedOut, priced_token_pct: pct(pricedIn + pricedOut, t.input + t.output) } : { total: null, cache_dividend: null, priced_token_pct: 0 },
    cost_coverage: { total_with_tokens: CORPUS.length, with_positive_cost: priced, with_null_cost: CORPUS.length - priced, pct_covered: pct(priced, CORPUS.length) },
    by_model: [], tool_calls: { calls: 0, errors: 0, error_pct: 0, by_tool: [] }, tool_tags: [], distributions: { by_day: [], by_hour: [], by_dow: [] },
  };
  return economyKept;
}
const WORKSPACE_IDS = new Map([...new Set(CORPUS.map((c) => c.workspace))].sort().map((path, i) => [path, `01WS${String(i).padStart(22, '0')}`]));
function workspaceDetail(id: string): Response {
  const path = [...WORKSPACE_IDS].find(([, x]) => x === id)?.[0];
  if (!path) return json({ error: 'workspace not found' }, 404);
  const here = CORPUS.filter((c) => c.workspace === path);
  const mix = new Map<string, { name: string; conversations: number; input_tokens: number; output_tokens: number; cost: number | null }>();
  for (const c of here) {
    const e = economyOf(c), name = c.model ?? 'unknown';
    const m = mix.get(name) ?? { name, conversations: 0, input_tokens: 0, output_tokens: 0, cost: null };
    m.conversations++; m.input_tokens += e.input_tokens; m.output_tokens += e.output_tokens;
    if (c.cost !== null) m.cost = Math.round(((m.cost ?? 0) + c.cost) * 1e4) / 1e4;
    mix.set(name, m);
  }
  const models = [...mix.values()].sort((a, b) => b.input_tokens + b.output_tokens - a.input_tokens - a.output_tokens);
  const tagCount = new Map<string, number>();
  for (const c of here) for (const t of c.tags) tagCount.set(t, (tagCount.get(t) ?? 0) + 1);
  const priced = here.filter((c) => c.cost !== null);
  return json({
    id, path, git_remote: `git@example.org:ada/${path.split('/').pop()}.git`, sessions: here.length,
    input_tokens: models.reduce((n, m) => n + m.input_tokens, 0), output_tokens: models.reduce((n, m) => n + m.output_tokens, 0),
    cost: priced.length ? Math.round(priced.reduce((n, c) => n + c.cost!, 0) * 1e4) / 1e4 : null,
    model_mix: models, recent: [...here].reverse().slice(0, 10).map((c) => summary(c, new Set())), cadence: [],
    tags: [...tagCount].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0])).slice(0, 12).map(([name, count]) => ({ name, count })),
  });
}
function tagsWithActivity(visible: boolean): Response {
  const newest = Date.parse(NEWEST_FIRST[0]?.started_at ?? '2026-11-28T00:00:00Z');
  const names = [...new Set(CORPUS.flatMap((c) => c.tags))].sort();
  return json({ tags: names.map((name) => {
    const with_ = CORPUS.filter((c) => c.tags.includes(name));
    const weeks = Array.from({ length: 12 }, () => 0);
    for (const c of with_) { const back = Math.floor((newest - Date.parse(c.started_at)) / (7 * 86_400_000)); if (back < 12) weeks[11 - back]!++; }
    return {
      name, description: null, created_at: '2026-11-08T00:10:08.962793+00:00', conversation_count: with_.length,
      workspace_count: new Set(with_.map((c) => c.workspace)).size, tool_call_count: 0, exchange_count: 0, prompt_count: 0, response_count: 0, block_count: 0,
      pinned: false, auto: false, activity: visible ? (weeks.some((w) => w > 0) ? weeks : null) : null,
    };
  }) });
}

function api(url: URL): Response {
  const p = url.pathname, q = url.searchParams;
  if (p === '/api/v1/health') return json({ status: 'ok' });
  if (p === '/api/v1/conversations') {
    const n = Math.max(0, Math.floor(Number(q.get('n') ?? '20')) || 0);
    const visible = new Set((q.get('visible') ?? '').split(',').map((s) => s.trim()).filter(Boolean));
    return json({ conversations: matching(q.get('search') ?? '').slice(0, n === 0 ? undefined : n).map((c) => summary(c, visible)) });
  }
  const one = /^\/api\/v1\/conversations\/([^/]+)$/.exec(p);
  if (one) {
    const c = BY_ID.get(decodeURIComponent(one[1]!));
    if (!c) return json({ error: 'conversation not found' }, 404);
    const d = detailBody(asD(c), q, dctx);
    return json(d.body, d.status);
  }
  const rel = /^\/api\/v1\/conversations\/([^/]+)\/(related|files)$/.exec(p);
  if (rel) {
    const id = decodeURIComponent(rel[1]!);
    if (rel[2] === 'related') return wave2.related(id, q);
    const c = BY_ID.get(id);
    return c ? json(filesBodyOf(asD(c), dctx)) : json({ error: 'conversation not found' }, 404);
  }
  if (p === '/api/v1/atlas') return wave2.atlas();
  const ev = /^\/api\/v1\/events\/([^/]+)$/.exec(p);
  if (ev) { const d = eventBody(decodeURIComponent(ev[1]!), dctx); return json(d.body, d.status); }
  // mode=auto answers as a server with an embeddings index does ("hybrid": every conversation sharing a word,
  // scored by how many, with deterministic fake scores); mode=fts as one without.
  if (p === '/api/v1/search') {
    const text = q.get('q') ?? '';
    const n = Math.max(0, Math.floor(Number(q.get('n') ?? '10')) || 0);
    const mode = q.get('mode') === 'fts' ? 'fts' : 'hybrid';
    const terms = parseTerms(text).map((t) => ({ ...t, prefix: true }));
    const first = terms[0]?.text.split(' ')[0] ?? '';
    const scored = (terms.length
      ? mode === 'fts'
        ? matching(terms.map((t) => `"${t.text}"*`).join(' ')).map((c) => ({ c, k: terms.length }))
        : NEWEST_FIRST.map((c) => ({ c, k: terms.filter((t) => c.hay.includes(` ${t.text}`)).length })).filter((h) => h.k > 0)
      : [])
      .map((h) => ({ ...h, score: Math.round((0.2 + 0.1 * h.k + (h.c.seed % 7) / 100) * 100) / 100 }))
      .sort((a, b) => b.score - a.score || (a.c.id < b.c.id ? -1 : 1))
      .slice(0, n);
    const excerpt = (c: Conv) => (first ? c.reply.replace(new RegExp(`\\b(${first.replace(/[^a-z0-9]/g, '')}\\w*)`, 'i'), '>>>$1<<<') : c.reply);
    if (q.get('view') === 'conversations') {
      return json({ mode, view: 'conversations', result_count: scored.length, results: scored.map(({ c, score }) => ({
        conversation_id: c.id, max_score: score, mean_score: score, chunk_count: 1, started_at: c.started_at.slice(0, 10), workspace: c.workspace.split('/').pop(), best_excerpt: excerpt(c),
      })) });
    }
    return json({ mode, view: 'chunks', result_count: scored.length, results: scored.map(({ c, score }) => ({
      conversation_id: c.id, score, chunk_type: 'exchange', display_label: 'EXCHANGE', text: excerpt(c),
      conversation: { started_at: c.started_at.slice(0, 10), workspace: c.workspace.split('/').pop() },
      ...(mode === 'hybrid' ? { breakdown: { embedding_sim: score, recency_boost: 1, pre_mmr_score: score, mmr_penalty: 0, mmr_rank: 1, final_score: score, fts5_matched: true, fts5_mode: 'and', vector_rank: 1, keyword_rank: null, fused_score: null } } : {}),
    })) });
  }
  if (p === '/api/v1/stats/economy') return json(archiveEconomy());
  if (p === '/api/v1/workspaces') return json({ workspaces: [...WORKSPACE_IDS].map(([path, id]) => ({ id, path, git_remote: null, conversations: CORPUS.filter((c) => c.workspace === path).length, last_activity: null })) });
  const ws = /^\/api\/v1\/workspaces\/([^/]+)$/.exec(p);
  if (ws) return workspaceDetail(decodeURIComponent(ws[1]!));
  if (p === '/api/v1/tags') return tagsWithActivity((q.get('visible') ?? '').split(',').includes('activity'));
  return json({ error: 'not found' }, 404);
}

// ---- static ---------------------------------------------------------------
const TYPES: Record<string, string> = {
  html: 'text/html; charset=utf-8', js: 'text/javascript; charset=utf-8', mjs: 'text/javascript; charset=utf-8', css: 'text/css; charset=utf-8',
  json: 'application/json', wasm: 'application/wasm', ttf: 'font/ttf', otf: 'font/otf', woff: 'font/woff', woff2: 'font/woff2',
  svg: 'image/svg+xml', png: 'image/png', jpg: 'image/jpeg', ico: 'image/x-icon', txt: 'text/plain; charset=utf-8', map: 'application/json', plan: 'application/octet-stream',
};
// The CSP siftd/serve/app.py sends with `--ui` (wasm-unsafe-eval on; no OIDC issuer).
const CSP = "default-src 'self'; script-src 'self' 'unsafe-inline' 'wasm-unsafe-eval'; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; " +
  "font-src 'self' https://fonts.gstatic.com; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; object-src 'none'";

function serveStatic(pathname: string): Response {
  let rel = '';
  try { rel = decodeURIComponent(pathname); } catch { return new Response('bad path', { status: 400 }); }
  const file = normalize(join(DIST, rel));
  let target = file;
  if (!(file === DIST || file.startsWith(DIST + sep))) return new Response('forbidden', { status: 403 });
  if (!existsSync(target) || statSync(target).isDirectory()) target = join(DIST, 'index.html');
  const ext = target.split('.').pop()!.toLowerCase();
  const type = TYPES[ext] ?? 'application/octet-stream';
  const headers: Record<string, string> = { 'content-type': type, 'cache-control': 'no-store', 'x-content-type-options': 'nosniff' };
  if (ext === 'html') headers['content-security-policy'] = CSP;
  return new Response(Bun.file(target), { headers });
}

// The conversations worth capturing, found from the plans themselves and printed at startup.
function notable() {
  const out: Record<string, string> = {};
  const longest = [...CORPUS].sort((a, b) => b.prompts - a.prompts)[0];
  if (longest) out.longest = `${longest.id} (${longest.prompts} turns)`;
  const kids = [...KIDS].sort((a, b) => b[1] - a[1])[0];
  if (kids) out.swarm_parent = `${kids[0]} (${kids[1]} sub-agents)`;
  const session = CORPUS.find((c) => c.harness === 'opencode' || c.harness === 'copilot_cli');
  if (session) out.session_billed = session.id;
  const unpriced = CORPUS.find((c) => c.harness === 'antigravity_cli' && c.prompts >= 6 && !c.parent);
  if (unpriced) out.unpriced = unpriced.id;
  for (const c of [...CORPUS].filter((x) => x.prompts >= 6 && !x.parent).sort((a, b) => b.prompts - a.prompts).slice(0, 400)) {
    const plan = planOf(asD(c), dctx), rows = plan.metrics.rows;
    const ctxs = rows.map((r) => r.context_tokens).filter((v): v is number => v !== null);
    if (!out.compaction && ctxs.some((v, i) => i > 0 && v < ctxs[i - 1]! * 0.5)) out.compaction = c.id;
    if (!out.model_change && rows.some((r) => r.models.length > 1)) out.model_change = c.id;
    if (!out.failed_run && plan.failRun && c.harness === 'claude_code') out.failed_run = c.id;
    const open = rows.findIndex((r) => r.responses === 0);
    if (!out.unanswered && open >= 0) out.unanswered = `${c.id} (turn ${open}: a prompt with no response)`;
    if (out.compaction && out.model_change && out.failed_run && out.unanswered) break;
  }
  return out;
}

Bun.serve({
  hostname: '127.0.0.1', port: PORT,
  async fetch(req) {
    const url = new URL(req.url);
    if (url.pathname === '/api/v1/tag') {
      if (req.method !== 'POST') return json({ error: 'method not allowed' }, 405);
      const d = applyTagTo(await req.json().catch(() => undefined), (id) => BY_ID.get(id));
      return json(d.body, d.status);
    }
    if (url.pathname.startsWith('/api/')) return api(url);
    return serveStatic(url.pathname);
  },
});
if (!NO_INDEX && N > 0) { const t = performance.now(); wave2.atlas(); console.log(`atlas: survey built in ${Math.round(performance.now() - t)} ms`); }
console.log(`notable: ${JSON.stringify(notable())}`);
console.log(`standin: http://127.0.0.1:${PORT}/  n=${N}  dist=${DIST}  (corpus ${Math.round(performance.now() - t0)} ms)`);
