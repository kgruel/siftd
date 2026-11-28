// A stand-in for `siftd serve`, for the tests only: `bun exact.mjs test web`
// starts it and the page (built with SIFTD_API naming it) asks it instead of
// its own origin. It answers the three reads the UI makes, from a corpus small
// enough to count by hand. Nothing here ships: a real build has no SIFTD_API.
const PORT = Number(process.env.PORT ?? new URL(process.env.SIFTD_API ?? 'http://127.0.0.1:8793').port);

interface Fixture { id: string; workspace: string; model: string; started_at: string; prompts: number; tokens: number; cost: number | null; tags: string[]; opening: string; reply: string }

const CORPUS: Fixture[] = [
  { id: '01A', workspace: '/home/ada/code/siftd', model: 'claude-fable-5-2', started_at: '2026-11-20T10:00:00Z', prompts: 3, tokens: 12_000_000, cost: 9.5, tags: ['review'], opening: 'Review the sqlite migration before we merge it.', reply: 'The **sqlite** migration is safe to merge. I checked `schema.sql` and the backup path.' },
  { id: '01B', workspace: '/home/ada/code/siftd', model: 'gpt-6.2-astra', started_at: '2026-11-19T09:00:00Z', prompts: 1, tokens: 800_000, cost: 0.4, tags: [], opening: 'Rename the adapter interface.', reply: 'Renamed across four adapters.' },
  { id: '01C', workspace: '/home/ada/code/portal', model: 'claude-opus-5-5', started_at: '2026-11-18T09:00:00Z', prompts: 5, tokens: 30_000_000, cost: 22, tags: [], opening: 'Draw the reading room for the portal.', reply: 'Here is the reading room, with a lamp.' },
  { id: '01D', workspace: '/home/ada/code/portal', model: 'gemini-4-neon', started_at: '2026-11-17T09:00:00Z', prompts: 2, tokens: 400_000, cost: null, tags: [], opening: 'Does the sqlite cache survive a restart?', reply: 'Yes: the sqlite cache is on disk.' },
  { id: '01E', workspace: '/home/ada/code/archive', model: 'gpt-6.2-astra', started_at: '2026-11-16T09:00:00Z', prompts: 0, tokens: 90_000, cost: 0.1, tags: [], opening: '', reply: 'Indexed nothing new.' },
];

const CORS = { 'access-control-allow-origin': '*' };
const send = (body: unknown, status = 200) => Response.json(body, { status, headers: CORS });
// The UI quotes each term and stars bare words ("sqlite"*): match them as prefixes of words.
const termsOf = (search: string) => [...search.matchAll(/"([^"]+)"/g)].map((m) => m[1]!.toLowerCase());
const mentions = (c: Fixture, terms: string[]) =>
  terms.every((term) => `${c.opening} ${c.reply}`.toLowerCase().split(/[^a-z0-9]+/).some((word) => word.startsWith(term)));
const summary = (c: Fixture) => ({
  id: c.id, workspace: c.workspace, model: c.model, started_at: c.started_at, prompts: c.prompts, responses: 1,
  tokens: c.tokens, cost: c.cost, tags: c.tags, ...(c.opening ? { opening: c.opening } : { preamble: true }),
});

Bun.serve({ hostname: '127.0.0.1', port: PORT, routes: {
  '/api/v1/health': () => send({ status: 'ok' }),
  '/api/v1/conversations': (req) => {
    const search = new URL(req.url).searchParams.get('search') ?? '';
    return send({ conversations: CORPUS.filter((c) => mentions(c, termsOf(search))).map(summary) });
  },
  '/api/v1/conversations/:id': (req) => {
    const c = CORPUS.find((x) => x.id === req.params.id);
    if (!c) return send({ error: 'conversation not found' }, 404);
    return send({ conversation: {
      id: c.id, workspace: c.workspace, model: c.model, started_at: c.started_at, tags: c.tags, total_tokens: c.tokens, cost: c.cost,
      turns: [{ timestamp: c.started_at, prompt: c.opening || null, narrative: [
        { type: 'tool_call', name: 'shell.execute', count: 2, status: 'success' },
        { type: 'tool_call', name: 'file.read', count: 1, status: 'success' },
        { type: 'text', content: c.reply },
      ] }],
    } });
  },
  '/api/v1/search': (req) => {
    const q = (new URL(req.url).searchParams.get('q') ?? '').toLowerCase();
    const terms = q.split(/\s+/).filter(Boolean);
    return send({ results: CORPUS.filter((c) => mentions(c, terms)).map((c) => ({
      conversation_id: c.id,
      best_excerpt: c.reply.replace(new RegExp(`\\b(${terms[0] ?? ''}\\w*)`, 'i'), '>>>$1<<<'),
    })) });
  },
} });
