import { atlasHandlers, type AtlasConv } from './tools/standin-atlas.ts';
import { buildFiles, shellTagOf, turnMetrics, type FileTouch, type TurnSkel } from './tools/standin-detail.ts';

interface Fx { id: string; harness: string; workspace: string; model: string; started_at: string; prompts: number; tokens: number; cost: number | null; opening: string; parent?: string }
interface Call { id: string; name: string; status: string; input: object }
interface Turn { calls: Call[] }
export interface Host {
  all: () => Fx[];
  find: (id: string) => Fx | undefined;
  /** The project somebody said it is in, by which its place on the map is called. */
  saidOf: (c: Fx) => { project: string } | null;
  turnsOf: (c: Fx) => Turn[];
  stamp: (c: Fx, t: number) => string;
  send: (body: unknown, status?: number) => Response;
}

const SESSION = new Set(['01E']);
const FILE_TOOLS: Record<string, 'r' | 'e' | 'w'> = { 'file.read': 'r', 'file.edit': 'e', 'file.write': 'w' };

export function wave2(host: Host) {
  const index = { on: true };
  const handlers = atlasHandlers({
    convs: () => host.all().map((c): AtlasConv => ({ id: c.id, workspace: c.workspace, harness: c.harness, title: c.opening, parent: c.parent ?? null, project: host.saidOf(c)?.project })),
    seed: 7,
    get noIndex() { return !index.on; },
    json: (b, s) => host.send(b, s),
  });

  const tagsOf = (c: Fx, k: Call) => (c.harness === 'claude_code' && k.name === 'shell.execute' ? [shellTagOf(String((k.input as { command?: string }).command ?? ''))].filter(Boolean) : []);

  function skeleton(c: Fx): TurnSkel[] {
    return host.turnsOf(c).map((turn, t) => {
      const start = Date.parse(host.stamp(c, t));
      const tags: Record<string, number> = {};
      let errors = 0;
      for (const k of turn.calls) {
        for (const tag of tagsOf(c, k)) tags[tag] = (tags[tag] ?? 0) + 1;
        if (k.status !== 'success') errors++;
      }
      const long = c.id === '01A' && t === 1;
      const swarm = c.id === '01A' && t === 0;
      return { start, end: start + (long ? 14 * 60e3 : 18e3 + 7e3 * turn.calls.length + (swarm ? 11 * 60e3 : 0)), responses: 1 + Math.ceil(turn.calls.length / 2), calls: turn.calls.length + (swarm ? 9 : 0), errors, tags };
    });
  }

  function metricsOf(c: Fx) {
    const T = host.turnsOf(c).length, last = T - 1;
    const change = c.id === '01A' ? last : -1;
    return turnMetrics({
      seed: c.id.split('').reduce((n, ch) => (n * 31 + ch.charCodeAt(0)) >>> 0, 7), harness: c.harness, tokens: c.tokens, cost: c.cost,
      models: Array.from({ length: T }, (_, i) => (change >= 0 && i >= change ? 'claude-opus-5-5' : c.model)),
      models2: change >= 0 ? { [change]: c.model } : undefined,
      session: SESSION.has(c.id), cliffs: c.id === '01C' ? [1] : [], spikes: T >= 3 ? [1] : c.id === '01C' ? [0] : [],
    }, skeleton(c));
  }

  function touchesOf(c: Fx): FileTouch[] {
    if (c.harness === 'codex_cli') return [];
    const out: FileTouch[] = [];
    host.turnsOf(c).forEach((turn, t) => turn.calls.forEach((k, j) => {
      const op = FILE_TOOLS[k.name];
      const raw = (k.input as { file_path?: string }).file_path;
      if (!op || !raw) return;
      const path = raw.startsWith(c.workspace) ? raw : raw.startsWith('/') ? `${c.workspace}/${raw.split('/').pop()}` : `${c.workspace}/${raw}`;
      out.push({ path, op, turn: t, at: Date.parse(host.stamp(c, t)) + 1000 * (j + 1), event: k.id });
    }));
    return out;
  }

  const shellCallsOf = (c: Fx) => host.turnsOf(c).reduce((n, turn) => n + turn.calls.filter((call) => call.name === 'shell.execute').length, 0);

  return {
    touchesOf,
    /** Whether a conversation's files are known: it named one, or did nothing through the shell. */
    recorded: (c: Fx) => touchesOf(c).length > 0 || shellCallsOf(c) === 0,
    routes: {
      '/api/v1/atlas': (req: Request) => handlers.atlas(new URL(req.url).searchParams.get('dial') === '1'),
      '/api/v1/conversations/:id/related': (req: Request & { params: { id: string } }) => handlers.related(req.params.id, new URL(req.url).searchParams),
      '/api/v1/conversations/:id/files': (req: Request & { params: { id: string } }) => {
        const c = host.find(req.params.id);
        if (!c) return host.send({ error: 'conversation not found' }, 404);
        const others = host.all().filter((o) => o.workspace === c.workspace && o.id !== c.id).map((o) => ({ id: o.id, touches: touchesOf(o) }));
        const own = touchesOf(c);
        return host.send(buildFiles(c.id, c.harness, own, others, own.length === 0 ? shellCallsOf(c) : 0, new URL(req.url).searchParams));
      },
      '/__index': async (req: Request) => {
        if (req.method !== 'POST') return host.send({ error: 'method not allowed' }, 405);
        const body: { on?: unknown } | undefined = await req.json().catch(() => undefined);
        if (typeof body?.on !== 'boolean') return host.send({ error: 'on must be true or false' }, 400);
        index.on = body.on;
        return host.send({ on: index.on });
      },
    },
    async withMetrics(c: Fx, q: URLSearchParams, res: Response): Promise<Response> {
      if (!res.ok || !(q.get('visible') ?? '').split(',').map((s) => s.trim()).includes('metrics')) return res;
      const body: any = await res.json();
      const all = host.turnsOf(c);
      const calls = new Map(all.flatMap((t) => t.calls).map((k) => [k.id, k] as const));
      const byStamp = new Map(all.map((_, t) => [host.stamp(c, t), t] as const));
      for (const turn of body.conversation?.turns ?? []) for (const b of turn.narrative ?? []) {
        if (b.type !== 'tool_call') continue;
        if (b.tool_call_id) b.tags = tagsOf(c, calls.get(b.tool_call_id) ?? { id: '', name: b.name, status: '', input: {} });
        else {
          const run = (all[byStamp.get(turn.timestamp) ?? -1]?.calls ?? []).filter((k) => k.name === b.name && k.status === b.status);
          b.tags = [...new Set(run.flatMap((k) => tagsOf(c, k)))].sort();
        }
      }
      if (body.conversation) body.conversation.turn_metrics = metricsOf(c);
      return host.send(body);
    },
  };
}
