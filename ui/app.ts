// siftd's data module. It loads the corpus once, then answers every sift from
// memory: only a text mesh asks the server (which conversations match), and
// each answer is kept, so lifting and re-adding a mesh costs nothing.
import type { Answer, Result, Sources } from './app.contract.d.ts';
import { layoutTower, sizer, type Banded } from './lib/tower';
import { describe, parseMesh, type MeshSpec } from './lib/mesh';
import { compact, dayKey, dollars, shortWhen } from './lib/format';
import { toTranscript } from './lib/transcript';

// The page is served by `siftd serve`, wherever that listens, so the API is
// the page's own origin: any http(s) origin is admitted and every request is
// same-origin by construction. SIFTD_API is unset in a real build; the tests
// set it to the stand-in server (server.ts), which is another origin.
const API: string = import.meta.env.SIFTD_API ?? '';
export const grants = 'net.fetch http:\nnet.fetch https:';

type Sieve = Result<'sift'>;
type Row = Sieve['rows'][number];

interface Conversation {
  id: string;
  workspace: string;
  name: string;
  model: string;
  opening: string;
  ore: string;
  at: number;
  turns: number;
  tokens: number;
  cost: number | null;
  tags: string[];
}

async function getJson<T>(path: string): Promise<T> {
  const response = await fetch(new Request(`${API}${path}`, {
    mode: API === '' ? 'same-origin' : 'cors',
    credentials: API === '' ? 'same-origin' : 'omit',
    redirect: 'error',
    cache: 'no-store',
  }), { exactTimeout: 30_000 });
  if (!response.ok) throw new Error(`siftd answered ${response.status} for ${path.split('?')[0]}`);
  return await response.json() as T;
}

const baseName = (path: string) => path.replace(/\/+$/, '').split('/').pop() || path || 'unknown';

/** Which lab a model came from decides its grain's colour. */
function oreOf(model: string): string {
  const m = model.toLowerCase();
  if (m.startsWith('claude')) return 'ore.clay';
  if (m.startsWith('gpt') || m.startsWith('codex') || /^o\d/.test(m)) return 'ore.jade';
  if (m.startsWith('gemini')) return 'ore.lapis';
  return 'ore.slate';
}

let corpus: Promise<Conversation[]> | null = null;

function loadCorpus(): Promise<Conversation[]> {
  corpus ??= getJson<{ conversations: any[] }>('/api/v1/conversations?n=1000000&visible=opening').then(
    (body) => body.conversations
      .map((c): Conversation => ({
        id: String(c.id),
        workspace: String(c.workspace ?? ''),
        name: baseName(String(c.workspace ?? '')),
        model: String(c.model ?? 'unknown'),
        opening: String(c.opening ?? ''),
        ore: oreOf(String(c.model ?? '')),
        at: Date.parse(String(c.started_at ?? '')) || 0,
        // A turn per prompt, plus the one before the first prompt when there is one.
        turns: Number(c.prompts ?? 0) + (c.preamble === true ? 1 : 0),
        tokens: Number(c.tokens ?? 0),
        cost: typeof c.cost === 'number' ? c.cost : null,
        tags: Array.isArray(c.tags) ? c.tags.map(String) : [],
      }))
      .sort((a, b) => b.at - a.at),
    (error) => { corpus = null; throw error; },
  );
  return corpus;
}

// Text meshes: the set of conversation ids the server's full-text index
// matches. Each term is quoted so punctuation is searched for, not parsed.
const matches = new Map<string, Promise<Set<string>>>();

function ftsQuery(text: string): string {
  const terms = text.match(/"[^"]+"|\S+/g) ?? [];
  return terms
    .map((t) => ({ word: t.replaceAll('"', '').trim(), phrase: t.startsWith('"') }))
    .filter((t) => t.word !== '')
    // A bare word matches as a prefix, so a sift narrows as it is typed; a quoted phrase is exact.
    .map((t) => (t.phrase ? `"${t.word}"` : `"${t.word}"*`))
    .join(' ');
}

function matching(text: string): Promise<Set<string>> {
  const query = ftsQuery(text);
  let found = matches.get(query);
  if (!found) {
    found = getJson<{ conversations: { id: string }[] }>(
      `/api/v1/conversations?n=1000000&search=${encodeURIComponent(query)}`,
    ).then((body) => new Set(body.conversations.map((c) => String(c.id))));
    found.catch(() => matches.delete(query));
    matches.set(query, found);
  }
  return found;
}

type Quote = Result<'quotes'>[number];
const quoted = new Map<string, Promise<Quote[]>>();

/** The server marks a hit as >>>word<<<; keep a line's worth either side of the first. */
function toQuote(id: string, excerpt: string): Quote {
  const flat = excerpt.replace(/\s+/g, ' ').trim();
  const open = flat.indexOf('>>>'), close = flat.indexOf('<<<', open);
  if (open < 0 || close < 0) return { id, before: flat.slice(0, 160), hit: '', after: '' };
  const clean = (text: string) => text.replaceAll('>>>', '').replaceAll('<<<', '');
  const before = clean(flat.slice(0, open)), after = clean(flat.slice(close + 3));
  return { id, before: before.length > 18 ? `…${before.slice(-18)}` : before, hit: flat.slice(open + 3, close), after: after.slice(0, 140) };
}

function quoting(text: string): Promise<Quote[]> {
  let answer = quoted.get(text);
  if (!answer) {
    answer = getJson<{ results?: { conversation_id: string; best_excerpt?: string }[] }>(
      `/api/v1/search?q=${encodeURIComponent(text)}&view=conversations&mode=fts&n=200`,
    ).then((body) => (body.results ?? []).map((r) => toQuote(String(r.conversation_id), String(r.best_excerpt ?? ''))));
    answer.catch(() => quoted.delete(text));
    quoted.set(text, answer);
  }
  return answer;
}

function passes(spec: MeshSpec, c: Conversation, now: number, found: Set<string> | null): boolean {
  let ok: boolean;
  switch (spec.kind) {
    case 'text': ok = found === null || found.has(c.id); break;
    case 'ws': ok = c.name.toLowerCase().includes(spec.value) || c.workspace.toLowerCase().includes(spec.value); break;
    case 'model': ok = c.model.toLowerCase().includes(spec.value); break;
    case 'tag': ok = c.tags.some((t) => t.toLowerCase().includes(spec.value)); break;
    case 'when': ok = c.at >= now - spec.amount; break;
    case 'cost': ok = spec.op === '<' ? (c.cost ?? 0) < spec.amount : (c.cost ?? 0) >= spec.amount; break;
    case 'tokens': ok = spec.op === '<' ? c.tokens < spec.amount : c.tokens >= spec.amount; break;
    case 'turns': ok = spec.op === '<' ? c.turns < spec.amount : c.turns >= spec.amount; break;
  }
  return spec.negate ? !ok : ok;
}

/** Facets worth offering while a draft is typed: what it could mean, and how much each would keep. */
function hintsFor(draft: string, kept: Conversation[]): Sieve['hints'] {
  const needle = draft.trim().toLowerCase();
  if (needle.includes(':')) return [];
  const tally = (kind: string, valueOf: (c: Conversation) => string[]) => {
    const counts = new Map<string, number>();
    for (const c of kept) for (const v of valueOf(c)) counts.set(v, (counts.get(v) ?? 0) + 1);
    return [...counts]
      .filter(([value]) => needle === '' || value.toLowerCase().includes(needle))
      .sort((a, b) => b[1] - a[1])
      .slice(0, needle === '' ? 4 : 3)
      .map(([value, count]) => ({ token: `${kind}:${value}`, kind, value, count }));
  };
  const hints = [
    ...tally('ws', (c) => [c.name]),
    ...tally('model', (c) => [c.model]),
    ...tally('tag', (c) => c.tags),
  ];
  return hints.filter((h) => h.count < kept.length).slice(0, 8);
}

const sources: Sources = {
  sift: async ([stack, draft, inspect, limit, offset, epoch]): Promise<Sieve> => {
    const all = await loadCorpus();
    const committed = stack === '' ? [] : stack.split('|').filter((t) => t.trim() !== '');
    const tokens = draft.trim() === '' ? committed : [...committed, draft.trim()];
    const specs = tokens.map(parseMesh);

    // Ask for every text mesh at once; a failed search passes everything and says so.
    const found = await Promise.all(specs.map((spec) =>
      spec.kind === 'text' ? matching(spec.value).catch(() => null) : Promise.resolve(null)));
    const failed = specs.map((spec, i) => spec.kind === 'text' && found[i] === null);

    const band: number[] = new Array(all.length);
    const held: number[] = specs.map(() => 0);
    let keptCount = 0;
    for (let i = 0; i < all.length; i++) {
      let stop = specs.length;
      for (let m = 0; m < specs.length; m++) {
        if (!passes(specs[m]!, all[i]!, epoch, found[m] ?? null)) { stop = m; break; }
      }
      band[i] = stop;
      if (stop === specs.length) keptCount++; else held[stop]!++;
    }

    const sizeOf = sizer(all.map((c) => c.tokens));
    const banded: Banded[] = all.map((c, i) => ({
      id: c.id, band: band[i]!, size: sizeOf(c.tokens), ore: c.ore,
      label: c.opening === '' ? `${c.name} · ${shortWhen(c.at, epoch, offset)}` : `${c.name} · ${c.opening.slice(0, 64)}`,
    }));
    const tower = layoutTower(banded, specs.length);

    let arriving = all.length;
    const meshes: Sieve['meshes'] = specs.map((spec, m) => {
      const pass = arriving - held[m]!;
      const share = arriving === 0 ? 1 : pass / arriving;
      arriving = pass;
      return {
        key: tokens[m]!,
        n: m + 1,
        kind: describe(spec).kind,
        value: describe(spec).value,
        pass,
        held: held[m]!,
        y: tower.meshY[m]!,
        grade: share > 0.5 ? 'coarse' : share > 0.12 ? 'medium' : 'fine',
        draft: m >= committed.length,
        state: failed[m] ? 'error' : 'ok',
      };
    });

    const which = inspect >= 0 && inspect < specs.length ? inspect : specs.length;
    const listed = all.filter((_, i) => band[i] === which);
    const kept = which === specs.length ? listed : all.filter((_, i) => band[i] === specs.length);
    const rows: Row[] = listed.slice(0, limit).map((c) => ({
      id: c.id,
      workspace: c.name,
      opening: c.opening,
      when: shortWhen(c.at, epoch, offset),
      model: c.model,
      ore: c.ore,
      size: sizeOf(c.tokens),
      turns: `${c.turns} ${c.turns === 1 ? 'turn' : 'turns'}`,
      tokens: compact(c.tokens),
      cost: c.cost === null ? '' : dollars(c.cost),
      tags: c.tags,
    }));

    // The tally is the pan's: what the sift kept, however the list is turned.
    const days = new Map<string, number>();
    for (const c of kept) days.set(dayKey(c.at, offset), (days.get(dayKey(c.at, offset)) ?? 0) + c.tokens);
    const ordered = [...days].sort((a, b) => a[0].localeCompare(b[0])).slice(-42);
    const peak = Math.max(1, ...ordered.map(([, v]) => v));
    const cost = kept.reduce((sum, c) => sum + (c.cost ?? 0), 0);

    return {
      ready: true,
      total: all.length,
      kept: keptCount,
      drawn: tower.grains.length,
      towerHeight: tower.height,
      meshes,
      grains: tower.grains,
      rows,
      more: Math.max(0, listed.length - rows.length),
      listing: which === specs.length ? '' : tokens[which]!,
      tallyTokens: compact(kept.reduce((sum, c) => sum + c.tokens, 0)),
      tallyCost: dollars(cost),
      tallyWorkspaces: new Set(kept.map((c) => c.workspace)).size,
      span: kept.length === 0 ? '' : `${shortWhen(kept[kept.length - 1]!.at, epoch, offset)} – ${shortWhen(kept[0]!.at, epoch, offset)}`,
      bars: ordered.map(([key, value]) => ({ key, h: Math.max(2, Math.round((value / peak) * 28)), label: `${key} · ${compact(value)} tokens` })),
      // Offer facets of what reaches the draft, not of what it leaves: a half-typed word keeps nothing.
      hints: hintsFor(draft, all.filter((_, i) => band[i]! >= committed.length)),
    };
  },

  // Why each conversation matched: the passage around the hit, for the last text mesh in the stack.
  quotes: async ([stack, draft]) => {
    const tokens = [...(stack === '' ? [] : stack.split('|')), draft].filter((t) => t.trim() !== '');
    const last = tokens.map(parseMesh).filter((spec) => spec.kind === 'text' && !spec.negate).pop();
    return last ? quoting(last.value) : [];
  },

  transcript: async ([id, offset, epoch]) => {
    const body = await getJson<{ conversation: any }>(`/api/v1/conversations/${encodeURIComponent(id)}`);
    return toTranscript(body.conversation, { epoch, offset, baseName, oreOf });
  },
};

export const answer: Answer = (source, args, store, storage, native) =>
  sources[source](args, store, storage, native);
