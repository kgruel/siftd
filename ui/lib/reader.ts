// The conversation reader's three sources: transcript, callDetail and tag.
// `makeReader` takes its dependencies so the tests can stub the network; the
// exports at the bottom wire it to lib/corpus. Nothing here reads the clock.
import type { Sources } from '../app.contract.d.ts';
import { getJson, postJson, findConversation, setTags, oreOf, type Conversation } from './corpus';
import { toTranscript, wantsCalls, COMMAND_KEYS, normKey, argv } from './transcript';
import { harnessMark, vendorOf } from './marks';

export interface Deps {
  getJson<T>(path: string): Promise<T>;
  postJson<T>(path: string, body: unknown): Promise<T>;
  findConversation(id: string): Promise<Conversation | undefined>;
  setTags(id: string, tags: string[]): void;
  oreOf(vendor: string): string;
}

/** Turns fetched with their tool inputs and results come in blocks of this many. */
export const BLOCK = 6;
const INPUT_LIMIT = 4000;
const OUTPUT_LIMIT = 6000;

interface Remembered { name: string; status: string; input: string; result: string; timestamp: string; completedAt: string }

const asText = (v: unknown): string => (typeof v === 'string' ? v : v == null ? '' : JSON.stringify(v));

function parse(text: string): unknown {
  try { return JSON.parse(text); } catch { return undefined; }
}

const isScalar = (v: unknown) => v === null || typeof v !== 'object';
const scalarText = (v: unknown) => (v === null ? 'null' : String(v));
const isEmpty = (v: unknown) => v !== null && typeof v === 'object' && Object.keys(v as object).length === 0;

/**
 * A value as `key: value` lines, the way it reads: strings as themselves with
 * their real newlines, a multi-line string or anything nested indented under its
 * key, a list of plain values on one line, a list of things as `- ` items.
 */
export function keyValueLines(value: unknown, pad = ''): string[] {
  const block = (s: string, at: string) => s.split('\n').map((l) => `${at}${l}`);
  if (isScalar(value)) return block(scalarText(value), pad);
  if (Array.isArray(value)) {
    return value.flatMap((item) => {
      const inner = isScalar(item) ? block(scalarText(item), `${pad}  `) : isEmpty(item) ? [`${pad}  ${Array.isArray(item) ? '[]' : '{}'}`] : keyValueLines(item, `${pad}  `);
      return inner.map((l, j) => (j === 0 ? `${pad}- ${l.slice(pad.length + 2)}` : l));
    });
  }
  return Object.entries(value as Record<string, unknown>).flatMap(([k, v]) => {
    if (isScalar(v)) {
      const s = scalarText(v);
      return s.includes('\n') ? [`${pad}${k}:`, ...block(s, `${pad}  `)] : [`${pad}${k}: ${s}`];
    }
    if (isEmpty(v)) return [`${pad}${k}: ${Array.isArray(v) ? '[]' : '{}'}`];
    if (Array.isArray(v) && v.every((x) => isScalar(x) && !scalarText(x).includes('\n'))) return [`${pad}${k}: ${v.map(scalarText).join(', ')}`];
    return [`${pad}${k}:`, ...keyValueLines(v, `${pad}  `)];
  });
}

/** A JSON text inside a string, parsed once: what it holds when that is a string or an object, else the string. */
function openOnce(s: string): unknown {
  if (!/^\s*["{[]/.test(s)) return s;
  const inner = parse(s);
  return inner !== null && (typeof inner === 'string' || typeof inner === 'object') ? inner : s;
}

/** What a call was given, as text: its command verbatim (with its real newlines), else `key: value` lines. */
export function inputText(input: string): string {
  let value = parse(input);
  if (typeof value === 'string') value = openOnce(value);
  let text = input;
  if (typeof value === 'string') text = value;
  else if (value !== null && typeof value === 'object') {
    const obj = value as Record<string, unknown>;
    const key = Array.isArray(value) ? undefined : COMMAND_KEYS.map((k) => Object.keys(obj).find((x) => normKey(x) === k && (typeof obj[x] === 'string' || isArgv(obj[x])))).find((k) => k !== undefined);
    text = key === undefined ? keyValueLines(value).join('\n') : typeof obj[key] === 'string' ? (obj[key] as string) : argv(obj[key] as string[]);
  }
  return text.slice(0, INPUT_LIMIT);
}

const isArgv = (v: unknown): v is string[] => Array.isArray(v) && v.length > 0 && v.every((x) => typeof x === 'string');

/** What a result is wrapped in: `{output}`, `{content}`, a `{type, text}` part, or a list of parts. */
function isWrapper(v: unknown): boolean {
  if (Array.isArray(v)) return v.length > 0 && v.every((p) => p !== null && typeof p === 'object' && !Array.isArray(p) && typeof (p as any).type === 'string');
  if (v === null || typeof v !== 'object') return false;
  const o = v as Record<string, unknown>;
  return 'output' in o || 'content' in o || (typeof o.text === 'string' && typeof o.type === 'string');
}

/**
 * The text a result holds: a string as itself (a JSON string or wrapper inside
 * it opened once), a part as its text (an image as `[image]`, a tool reference
 * by name), a list of parts and `{output, content}` as their texts joined by
 * real newlines. undefined when the value is none of these.
 */
function unwrap(v: unknown, open: boolean): string | undefined {
  if (typeof v === 'string') {
    if (!open) return v;
    const inner = openOnce(v);
    return typeof inner === 'string' ? inner : isWrapper(inner) ? (unwrap(inner, false) ?? v) : v;
  }
  if (Array.isArray(v)) {
    const texts = v.map((p) => unwrap(p, open) ?? (p === null || typeof p !== 'object' ? String(p) : keyValueLines(p).join('\n')));
    return texts.filter((t) => t !== '').join('\n');
  }
  if (v === null || typeof v !== 'object') return undefined;
  const p = v as Record<string, unknown>;
  if (typeof p.text === 'string') return unwrap(p.text, open);
  if (typeof p.type === 'string' && p.type.includes('image')) return '[image]';
  if (p.type === 'tool_reference' && typeof p.tool_name === 'string') return p.tool_name;
  const keys = ['output', 'content'].filter((k) => k in p);
  if (keys.length === 0) return undefined;
  return keys.map((k) => {
    const x = p[k];
    return x == null ? '' : unwrap(x, open) ?? (typeof x === 'object' ? keyValueLines(x).join('\n') : String(x));
  }).filter((t) => t !== '').join('\n');
}

/** What came back, as text: `output`, `content` and their parts unwrapped, never the JSON around them. */
export function outputText(result: string, attributes: any): string {
  const value = parse(result);
  if (value === undefined) return result;
  const text = unwrap(value, true);
  if (text !== undefined && text !== '') return text;
  const streams = [attributes?.stdout, attributes?.stderr].filter((s) => typeof s === 'string' && s !== '');
  if (streams.length > 0) return streams.join('\n');
  if (text !== undefined || value === null) return '';
  return typeof value === 'object' ? keyValueLines(value).join('\n') : result;
}

/** `340 ms`, `2.4 s`, `1 m 12 s`; '' when unknown. */
export function took(startedAt: string, completedAt: string): string {
  const ms = Date.parse(completedAt) - Date.parse(startedAt);
  if (!Number.isFinite(ms) || ms < 0) return '';
  if (ms < 1000) return `${Math.round(ms)} ms`;
  if (ms < 60_000) return `${(ms / 1000).toFixed(1)} s`;
  const s = Math.round(ms / 1000);
  return `${Math.floor(s / 60)} m ${s % 60} s`;
}

export function makeReader(deps: Deps) {
  const bases = new Map<string, Promise<any>>();
  const blocks = new Map<string, Promise<any[]>>();
  const calls = new Map<string, Remembered>();

  const base = (id: string): Promise<any> => {
    let p = bases.get(id);
    if (!p) {
      // `visible=metrics` adds `turn_metrics` (the X-Ray's log, lib/xray.ts reads it from here); a server from
      // before it ignores the word, and the payload is as it was.
      p = deps.getJson<{ conversation: any }>(`/api/v1/conversations/${encodeURIComponent(id)}?include_thinking=true&visible=metrics`).then((r) => r.conversation);
      bases.set(id, p);
      p.catch(() => { if (bases.get(id) === p) bases.delete(id); });
    }
    return p;
  };

  // The rich window: turns [start, start + 5] with every call uncollapsed and carrying its input and result.
  const block = (id: string, start: number, total: number): Promise<any[]> => {
    const key = `${id}:${start}`;
    let p = blocks.get(key);
    if (!p) {
      const end = Math.min(BLOCK - 1, total - 1 - start);
      p = deps.getJson<{ conversation: any }>(
        `/api/v1/conversations/${encodeURIComponent(id)}?include_thinking=true&include_tool_content=true&anchor=at_turn&anchor_value=${start}&window_start=0&window_end=${end}`,
      ).then((r) => {
        const turns: any[] = Array.isArray(r.conversation?.turns) ? r.conversation.turns : [];
        for (const turn of turns) for (const b of Array.isArray(turn?.narrative) ? turn.narrative : []) {
          if (b?.type === 'tool_call' && b.tool_call_id) {
            calls.set(String(b.tool_call_id), { name: String(b.name ?? 'tool'), status: String(b.status ?? ''), input: asText(b.input), result: asText(b.result), timestamp: '', completedAt: '' });
          }
        }
        return turns;
      });
      blocks.set(key, p);
      p.catch(() => { if (blocks.get(key) === p) blocks.delete(key); });
    }
    return p;
  };

  const transcript: Sources['transcript'] = async ([id, show, turnsShown, offset]) => {
    const conv = await base(id);
    const plain: any[] = Array.isArray(conv?.turns) ? conv.turns : [];
    const shown = Math.max(0, Math.min(plain.length, Math.floor(turnsShown)));
    let turns = plain;
    if (wantsCalls(show) && shown > 0) {
      turns = plain.slice();
      for (let start = 0; start < shown; start += BLOCK) {
        let rich: any[] = [];
        try { rich = await block(id, start, plain.length); } catch { /* keep the plain narrative for these turns */ }
        rich.forEach((turn, i) => { if (start + i < plain.length) turns[start + i] = turn; });
      }
    }
    let meta: Conversation | undefined;
    try { meta = await deps.findConversation(id); } catch { meta = undefined; }
    const model = String(conv?.model ?? 'unknown');
    const via = meta?.harness || 'unknown';
    const by = meta?.vendor || vendorOf(model);
    return toTranscript({ ...conv, turns }, {
      show, shown, offset, via, viaName: harnessMark(via).name, by, ore: meta?.ore ?? deps.oreOf(by),
    });
  };

  const callDetail: Sources['callDetail'] = async ([callId]) => {
    let r = calls.get(callId);
    let attributes: any = undefined;
    if (!r) {
      const e = await deps.getJson<any>(`/api/v1/events/${encodeURIComponent(callId)}`);
      const tc = e?.tool_call ?? {};
      attributes = tc.attributes;
      r = {
        name: String(tc.tool_name ?? 'tool'), status: String(tc.status ?? ''), input: asText(tc.input), result: asText(tc.result),
        timestamp: String(e?.timestamp ?? ''), completedAt: String(attributes?.completed_at ?? ''),
      };
    }
    const out = outputText(r.result, attributes);
    return {
      id: callId,
      name: r.name,
      status: r.status,
      input: inputText(r.input),
      output: out.slice(0, OUTPUT_LIMIT),
      took: took(r.timestamp, r.completedAt),
      cut: Math.max(0, out.length - OUTPUT_LIMIT),
    };
  };

  const tag: Sources['tag'] = async ([id, name, action]) => {
    const label = name.trim();
    if (label === '') return { ok: false, error: 'A label needs a name.' };
    try {
      const reply = await deps.postJson<any>('/api/v1/tag', { action, tags: [label], entity_type: 'conversation', entity_id: id });
      const results: any[] = Array.isArray(reply?.results) ? reply.results : [];
      if (results.length > 0 && results.every((x) => x?.status === 'not_found')) {
        return { ok: false, error: action === 'remove' ? 'That label is not on this conversation.' : 'That label could not be applied.' };
      }
      const cached = await bases.get(id)?.catch(() => undefined);
      const current: string[] = cached ? cached.tags : ((await deps.findConversation(id))?.tags ?? []);
      const next = action === 'remove' ? current.filter((t) => t !== label) : current.includes(label) ? current.slice() : [...current, label];
      if (cached) cached.tags = next;
      deps.setTags(id, next);
      return { ok: true, error: '' };
    } catch (e) {
      return { ok: false, error: e instanceof Error ? e.message : String(e) };
    }
  };

  return { transcript, callDetail, tag, base };
}

const reader = makeReader({ getJson, postJson, findConversation, setTags, oreOf });
export const transcript: Sources['transcript'] = reader.transcript;
export const callDetail: Sources['callDetail'] = reader.callDetail;
export const tag: Sources['tag'] = reader.tag;
/** A conversation's base fetch (every turn, thinking on, tools collapsed, `turn_metrics`), asked once and kept: the X-Ray reads it too. */
export const conversationBase: (id: string) => Promise<any> = reader.base;
