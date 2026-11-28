// A big stand-in for `siftd serve --ui <dist>`: the static files of a build plus
// the JSON API the UI reads, on one origin, over a deterministic synthetic archive.
//   bun ui/tools/standin.ts --n 20000 --dist ui/dist.next --port 8794 [--seed 7]
// No Math.random, no clock: "now" is fixed, so the same flags give the same bytes.
import { existsSync, statSync } from 'node:fs';
import { join, normalize, resolve, sep } from 'node:path';

const args = process.argv.slice(2);
const flag = (name: string, fallback: string) => {
  const i = args.indexOf(`--${name}`);
  return i >= 0 && args[i + 1] !== undefined ? args[i + 1]! : fallback;
};
const N = Math.max(0, Math.floor(Number(flag('n', '20000'))));
const PORT = Number(flag('port', '8794'));
const SEED = Number(flag('seed', '7'));
const DIST = resolve(flag('dist', 'ui/dist'));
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
}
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
    const cost = c() < 0.08 ? null : Math.round(tokens / 1e6 * (RATE[model ?? ''] ?? 1) * (0.6 + c() * 0.8) * 100) / 100;
    const tags = c() < 0.06 ? [pick(c, TAGS)] : [];
    const opening = c() < 0.04 ? '' : openingFor(c);
    const reply = replyFor(c, opening);
    out.push({
      seed: cs, id: '', workspace: `/home/ada/code/${weighted(c, wsWeights)}`, harness, model, started_at: new Date(times[i]!).toISOString().replace('.000Z', 'Z'),
      prompts, tokens, cost, tags, opening, reply, hay: normalizeText(`${opening} ${reply}`),
    });
  }
  out.sort((a, b) => Date.parse(a.started_at) - Date.parse(b.started_at) || a.seed - b.seed);
  const ir = mulberry32(seed * 104729 + 7);
  let last = '';
  for (const c of out) {
    let id = ulid(Date.parse(c.started_at), ir);
    if (id <= last) id = last.slice(0, 25) + CROCKFORD[Math.min(31, CROCKFORD.indexOf(last[25]!) + 1)]!;
    c.id = last = id;
  }
  return out;
}

const t0 = performance.now();
const CORPUS = buildCorpus(N, SEED);
const BY_ID = new Map(CORPUS.map((c) => [c.id, c]));
const NEWEST_FIRST = [...CORPUS].reverse();

// ---- API ------------------------------------------------------------------
const json = (body: unknown, status = 200) => Response.json(body, { status, headers: { 'cache-control': 'no-store' } });

function summary(c: Conv, visible: Set<string>) {
  const s: Record<string, unknown> = {
    id: c.id, workspace: c.workspace, model: c.model, started_at: c.started_at, prompts: c.prompts, responses: Math.max(1, c.prompts),
    tokens: c.tokens, cost: c.cost, tags: c.tags,
  };
  if (visible.has('harness')) s.harness = c.harness;
  if (visible.has('opening')) { if (c.opening) s.opening = c.opening; else s.preamble = true; }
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

function detail(c: Conv) {
  const r = mulberry32(c.seed ^ 0x9e3779b9);
  const turnCount = Math.max(1, Math.min(12, c.prompts));
  const t0 = Date.parse(c.started_at);
  const turns = Array.from({ length: turnCount }, (_, i) => {
    const narrative: unknown[] = [];
    const items = 1 + Math.floor(r() * 4);
    for (let k = 0; k < items; k++) {
      if (r() < 0.55) narrative.push({ type: 'tool_call', name: pick(r, TOOLS), count: 1 + Math.floor(r() * 4), status: r() < 0.93 ? 'success' : 'error' });
      else narrative.push({ type: 'text', content: paragraph(r) });
    }
    if (!narrative.some((x: any) => x.type === 'text')) narrative.push({ type: 'text', content: i === 0 ? c.reply : paragraph(r) });
    return {
      timestamp: new Date(t0 + i * (60_000 + Math.floor(r() * 600_000))).toISOString().replace('.000Z', 'Z'),
      prompt: i === 0 ? (c.opening || null) : openingFor(r),
      narrative,
    };
  });
  return {
    id: c.id, workspace: c.workspace, model: c.model, started_at: c.started_at, tags: c.tags, total_tokens: c.tokens, cost: c.cost, turns,
  };
}

function api(url: URL): Response {
  const p = url.pathname, q = url.searchParams;
  if (p === '/api/v1/health') return json({ status: 'ok' });
  if (p === '/api/v1/conversations') {
    const n = Math.max(0, Math.floor(Number(q.get('n') ?? '20')) || 0);
    const visible = new Set((q.get('visible') ?? '').split(',').map((s) => s.trim()).filter(Boolean));
    return json({ conversations: matching(q.get('search') ?? '').slice(0, n).map((c) => summary(c, visible)) });
  }
  const one = /^\/api\/v1\/conversations\/([^/]+)$/.exec(p);
  if (one) {
    const c = BY_ID.get(decodeURIComponent(one[1]!));
    return c ? json({ conversation: detail(c) }) : json({ error: 'conversation not found' }, 404);
  }
  if (p === '/api/v1/search') {
    const text = q.get('q') ?? '';
    const n = Math.max(0, Math.floor(Number(q.get('n') ?? '10')) || 0);
    const terms = parseTerms(text).map((t) => ({ ...t, prefix: true }));
    const first = terms[0]?.text.split(' ')[0] ?? '';
    const results = (terms.length ? matching(terms.map((t) => `"${t.text}"*`).join(' ')) : []).slice(0, n).map((c) => ({
      conversation_id: c.id,
      best_excerpt: first ? c.reply.replace(new RegExp(`\\b(${first.replace(/[^a-z0-9]/g, '')}\\w*)`, 'i'), '>>>$1<<<') : c.reply,
      score: 1,
    }));
    return json({ results });
  }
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

Bun.serve({
  hostname: '127.0.0.1', port: PORT,
  fetch(req) {
    const url = new URL(req.url);
    if (url.pathname.startsWith('/api/')) return api(url);
    return serveStatic(url.pathname);
  },
});
console.log(`standin: http://127.0.0.1:${PORT}/  n=${N}  dist=${DIST}  (corpus ${Math.round(performance.now() - t0)} ms)`);
