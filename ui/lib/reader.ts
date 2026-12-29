import type { Sources } from '../app.contract.d.ts';
import { calledOf, putTag, oreOf, rowSince, tagsWith, toConversation, type Conversation } from './corpus';
import { getFile, postJson, Refusal } from './http';
import { inSight, toTranscript, turnsOpened, wantsCalls, COMMAND_KEYS, normKey, argv } from './transcript';
import { barredBy } from './auth';
import { personSaid, whoSaid } from './people';
import { harnessMark, vendorOf } from './marks';
import { findLively, getLively, onGrown } from './live';
import { momentKey, passageIn, soughtIn, type Sought } from './search';
import { fileToken } from './touched';
import { folderSaid } from './folders';
import { compact, dollars, longWhen } from './format';

export interface Deps {
  getJson<T>(path: string): Promise<T>;
  getFile(path: string): Promise<{ name: string; text: string }>;
  postJson<T>(path: string, body: unknown): Promise<T>;
  findConversation(id: string): Promise<Conversation | undefined>;
  /** After siftd has put a tag on or taken it off: the list has it from now on. */
  putTag(id: string, tag: string, on: boolean): void;
  /** Asked for as siftd is asked for a conversation: its row, once a list that came later is shown. */
  rowSince(): (id: string) => Conversation | undefined;
  oreOf(vendor: string): string;
  /** Where the sift's words are in a conversation: everywhere, and (sooner) the passage its row shows. */
  soughtIn(id: string, stack: string): Promise<Sought>;
  passageIn(id: string, stack: string): Promise<Sought>;
}

/** Turns fetched with their tool inputs and results come in blocks of this many. */
export const BLOCK = 6;
const INPUT_LIMIT = 4000;
const OUTPUT_LIMIT = 6000;
/** Turns laid past the one a conversation opens at. */
export const LAID_PAST = 5;

/** At most `limit` characters of a text, around the first of `words` when it lies past them; what is left out before and after. */
export function windowOn(text: string, words: readonly string[], limit: number): { text: string; skipped: number; cut: number } {
  let from = 0;
  if (text.length > limit && words.length > 0) {
    const lower = text.toLowerCase();
    const at = Math.min(...words.map((w) => lower.indexOf(w.split(' ')[0]!)).filter((i) => i >= 0));
    if (Number.isFinite(at) && at > limit - 200) from = text.lastIndexOf('\n', at - Math.floor(limit / 4)) + 1 || at - Math.floor(limit / 4);
  }
  return { text: text.slice(from, from + limit), skipped: from, cut: Math.max(0, text.length - from - limit) };
}

interface Remembered { name: string; status: string; input: string; result: string; timestamp: string; completedAt: string; agent: string }

const asText = (v: unknown): string => (typeof v === 'string' ? v : v == null ? '' : JSON.stringify(v));

function parse(text: string): unknown {
  try { return JSON.parse(text); } catch { return undefined; }
}

const isScalar = (v: unknown) => v === null || typeof v !== 'object';
const scalarText = (v: unknown) => (v === null ? 'null' : String(v));
const isEmpty = (v: unknown) => v !== null && typeof v === 'object' && Object.keys(v as object).length === 0;

/** An edit reads from what was there to what is: a log may have its keys the other way round (`new_string`, `old_string`). */
function oldFirst(entries: [string, unknown][]): [string, unknown][] {
  const at = (key: string) => entries.findIndex(([k]) => k === key);
  for (const [was, is] of [['old_string', 'new_string'], ['old_str', 'new_str'], ['oldText', 'newText'], ['oldString', 'newString']] as const) {
    const a = at(was), b = at(is);
    if (b >= 0 && a > b) [entries[a], entries[b]] = [entries[b]!, entries[a]!];
  }
  return entries;
}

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
  return oldFirst(Object.entries(value as Record<string, unknown>)).flatMap(([k, v]) => {
    if (isScalar(v)) {
      const s = scalarText(v);
      return s.includes('\n') ? [`${pad}${k}:`, ...block(s, `${pad}  `)] : [`${pad}${k}: ${s}`];
    }
    if (isEmpty(v)) return [`${pad}${k}: ${Array.isArray(v) ? '[]' : '{}'}`];
    if (Array.isArray(v) && v.every((x) => isScalar(x) && !scalarText(x).includes('\n'))) return [`${pad}${k}: ${v.map(scalarText).join(', ')}`];
    return [`${pad}${k}:`, ...keyValueLines(v, `${pad}  `)];
  });
}

function openOnce(s: string): unknown {
  if (!/^\s*["{[]/.test(s)) return s;
  const inner = parse(s);
  return inner !== null && (typeof inner === 'string' || typeof inner === 'object') ? inner : s;
}

/** What a call was given, as text, whole: its command verbatim (with its real newlines), else `key: value` lines. */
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
  return text;
}

const isArgv = (v: unknown): v is string[] => Array.isArray(v) && v.length > 0 && v.every((x) => typeof x === 'string');

function isWrapper(v: unknown): boolean {
  if (Array.isArray(v)) return v.length > 0 && v.every((p) => p !== null && typeof p === 'object' && !Array.isArray(p) && typeof (p as any).type === 'string');
  if (v === null || typeof v !== 'object') return false;
  const o = v as Record<string, unknown>;
  return 'output' in o || 'content' in o || (typeof o.text === 'string' && typeof o.type === 'string');
}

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

/** The filter of the file a call was given; '' for a call on none, and for a path that is not plainly one (`../x`). siftd records the paths of these tools alone. */
export function fileOf(name: string, input: string): string {
  if (!/^(?:file\.(?:read|edit|write)|(?:read|edit|write)_file)$/.test(name)) return '';
  const given = parse(input) as Record<string, unknown> | null | undefined;
  const path = ['file_path', 'path', 'Path'].map((k) => given?.[k]).find((v): v is string => typeof v === 'string' && v.trim() !== '');
  const plain = (path ?? '').trim().replace(/^(?:\.\/)+/, '').replace(/\/+$/, '');
  return plain.split('/').some((part) => part === '..' || part === '.') ? '' : fileToken(plain);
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
  /**
   * A conversation as siftd answers it, `said` once it has, and what the list has heard of it since. Until it has come
   * nobody knows whose another name is, so `overtaken` holds each that was erased, grew or was written to meanwhile.
   */
  interface Read { answer: Promise<any>; said?: any; since: (id: string) => Conversation | undefined; overtaken: Set<string> }
  const bases = new Map<string, Read>();
  const blocks = new Map<string, Promise<any[]>>();
  const calls = new Map<string, Remembered>();

  /** A later list has other tags on it, or has it in another project: somebody else changed it, and which of its tags come with a project only siftd can say. */
  const outdated = ({ said, since }: Read): boolean => {
    const row = said ? since(String(said.id ?? '')) : undefined;
    if (!row) return false;
    const tags = new Set<string>(said.tags ?? []);
    return row.name !== String(said.project ?? '') || row.tags.length !== tags.size || row.tags.some((t) => !tags.has(t));
  };

  /** `before` is what it takes the place of: that stays where siftd does not answer. */
  const ask = (id: string, before?: Read): Read => {
    const asked = deps.getJson<{ conversation: any }>(`/api/v1/conversations/${encodeURIComponent(id)}?include_thinking=true&visible=metrics`);
    const mine: Read = { since: deps.rowSince(), overtaken: new Set(), answer: asked.then(({ conversation }) => {
      mine.said = conversation;
      // Asked by another of its names, it is known by its own from here on, which the address is about to say. One that
      // was forgotten on its way is known by none.
      const own = String(conversation?.id ?? '');
      if (own !== '' && !bases.has(own) && bases.get(id) === mine) bases.set(own, mine);
      return conversation;
    }, (e) => {
      if (bases.get(id) === mine) { if (before) bases.set(id, before); else bases.delete(id); }
      if (before) return before.answer;
      throw e;
    }) };
    bases.set(id, mine);
    return mine;
  };

  /**
   * What siftd says of a conversation: asked for once, however many want it, and again when it is outdated. That is looked
   * at when it has come, for a list may have come while it was on its way. By whichever name it was asked for, what goes by
   * its own is what counts: this page's writes are in that one, and another may have asked for it anew. One that was
   * overtaken is asked for by its own, so that happens to it once.
   */
  const base = async (id: string): Promise<any> => {
    for (let read = bases.get(id) ?? ask(id); ;) {
      const said = await read.answer;
      // siftd did not answer, and this is what was read before.
      if (!read.said) return said;
      const own = String(read.said.id ?? ''), now = bases.get(own);
      if (now && now !== read) read = now;
      else if (read.overtaken.has(own)) read = ask(own);
      else if (outdated(read)) read = ask(own, read);
      else return said;
    }
  };
  const ownOf = (id: string): string => String(bases.get(id)?.said?.id ?? id);
  const overtake = (own: string): void => { for (const read of bases.values()) if (!read.said) read.overtaken.add(own); };
  /** By every name it goes by. */
  const forgetBase = (own: string): void => { overtake(own); for (const name of [...bases.keys()]) if (name === own || ownOf(name) === own) bases.delete(name); };

  const block = (id: string, start: number, total: number): Promise<any[]> => {
    const key = `${id}:${start}`;
    let p = blocks.get(key);
    if (!p) {
      const end = Math.min(BLOCK - 1, total - 1 - start);
      p = deps.getJson<{ conversation: any }>(
        `/api/v1/conversations/${encodeURIComponent(id)}?include_thinking=true&include_tool_content=true&anchor=at_turn&anchor_value=${start}&window_start=0&window_end=${end}`,
      ).then((r) => {
        const turns: any[] = Array.isArray(r.conversation?.turns) ? r.conversation.turns : [];
        // One that was forgotten on its way answers whoever waits for it, and nothing of it is kept.
        if (blocks.get(key) !== p) return turns;
        for (const turn of turns) for (const b of Array.isArray(turn?.narrative) ? turn.narrative : []) {
          if (b?.type === 'tool_call' && b.tool_call_id) {
            calls.set(String(b.tool_call_id), { name: String(b.name ?? 'tool'), status: String(b.status ?? ''), input: asText(b.input), result: asText(b.result), timestamp: '', completedAt: '', agent: asText(b.agent_id) });
          }
        }
        return turns;
      });
      blocks.set(key, p);
      p.catch(() => { if (blocks.get(key) === p) blocks.delete(key); });
    }
    return p;
  };

  /**
   * A conversation as the reader lays it: turns up to `turnsShown`, those from `from` (-1: from where it opens) with
   * their calls when a layer wants them. A sift opens it at the passage its row shows, as soon as that is known; everywhere else its words
   * are may come later (`looked`, which the `sought` source answers, is '' until then), and never moves the page.
   * `at` is the match to be at: a match's key, '' for where it opens, '-' for none. Its turn is always laid.
   */
  const transcript: Sources['transcript'] = async ([id, show, from, turnsShown, zone, stack, at, looked]) => {
    const everywhere = deps.soughtIn(id, stack), first = looked === '' ? deps.passageIn(id, stack) : everywhere;
    const conv = await base(id);
    const plain: any[] = Array.isArray(conv?.turns) ? conv.turns : [];
    const sought = inSight(await Promise.race([everywhere, first]), plain);
    const now = at === '-' ? -1 : at === '' ? sought.best : sought.moments.findIndex((m) => momentKey(m) === at);
    const landing = sought.moments[now]?.turn ?? -1;
    const shown = Math.max(0, Math.min(plain.length, Math.max(Math.floor(turnsShown), landing < 0 ? 0 : landing + LAID_PAST)));
    // An address, or a running one's foot, can name a turn past the last: that is the last.
    const laid = from < 0 ? Math.max(0, landing - 1) : Math.min(from, Math.max(0, shown - 3));
    // A fold is told of the matches in it by its calls' ids, which only a turn fetched with its calls has.
    const wanted = new Set<number>();
    if (wantsCalls(show)) for (let t = laid; t < shown; t++) wanted.add(t - (t % BLOCK));
    for (const t of turnsOpened(show)) if (t >= laid && t < shown) wanted.add(t - (t % BLOCK));
    for (const [i, m] of sought.moments.entries()) {
      if (m.kind === 'call' && m.turn < plain.length && (i === now || (looked !== '' && m.turn >= laid && m.turn < shown))) wanted.add(m.turn - (m.turn % BLOCK));
    }
    let turns = plain;
    if (wanted.size > 0) {
      turns = plain.slice();
      await Promise.all([...wanted].map(async (start) => {
        const rich = await block(String(conv?.id ?? id), start, plain.length).catch(() => []);
        rich.forEach((turn, i) => { if (start + i < plain.length) turns[start + i] = turn; });
      }));
    }
    let meta: Conversation | undefined;
    try { meta = await deps.findConversation(id); } catch { meta = undefined; }
    const model = String(conv?.model ?? 'unknown');
    const via = meta?.harness || 'unknown';
    const by = meta?.vendor || vendorOf(model);
    // The row that was pressed and the head it opens under say one thing: the listing's title, and the answer's own
    // where the listing has none yet.
    const known = meta ?? toConversation(conv), title = calledOf({ ...known, title: known.title || String(conv?.title ?? '') });
    const laidOut = toTranscript({ ...conv, turns }, {
      show, shown, sought, at: now, zone, title, via, viaName: harnessMark(via).name, by, ore: meta?.ore ?? deps.oreOf(by),
    });
    return { asked: id, ...laidOut };
  };

  /** The conversations an id fits when it is not one's alone: the beginning of several, or a session that two people have. */
  const fits: Sources['fits'] = async ([id, zone]) => {
    const several = await base(id).then(() => null, (e) => (e instanceof Refusal ? e.several : null));
    const list = await Promise.all((several?.ids ?? []).map(async (one) => {
      const c = await deps.findConversation(one);
      return { id: one, title: c ? calledOf(c) : one, workspace: c?.name ?? '', who: c ? personSaid(c.owner) : '', when: c ? longWhen(c.at, zone) : '' };
    }));
    return { total: several?.total ?? 0, list };
  };

  /** Answers when everywhere the sift's words are in a conversation is known: a name for that answer. */
  const sought: Sources['sought'] = async ([id, stack]) => {
    const all = await deps.soughtIn(id, stack);
    return { key: `${id} ${stack} ${all.moments.length}` };
  };

  /** What the archive's listing already knows of a conversation: its head, before its turns have come. */
  const cover: Sources['cover'] = async ([id, zone]) => {
    const c = await deps.findConversation(id);
    if (!c) throw new Error('not in the archive');
    const sender = c.kin === 'subagent' && c.parent !== '' ? await deps.findConversation(c.parent) : undefined;
    return {
      id: c.id, title: calledOf(c), who: whoSaid(c), owner: c.owner, workspace: c.name, path: c.workspace, folder: c.name === '' ? folderSaid(c.workspace) : '', model: c.model,
      via: c.harness, viaName: harnessMark(c.harness).name, by: c.vendor, ore: c.ore,
      started: longWhen(c.at, zone), tokens: compact(c.tokens), cost: c.cost === null ? '' : dollars(c.cost), total: c.turns,
      parent: sender?.id ?? '',
    };
  };

  /** Writes a line to the clipboard through the page module, and says whether it was: a page on a plain HTTP address may not. */
  const copied: Sources['copied'] = async ([line], _store, _storage, native) => {
    const reply = native?.available ? await native.later({ copy: line }).catch(() => null) as { copied?: unknown } | null : null;
    return reply?.copied === true ? { line, said: 'copied', label: 'What was copied' } : { line, said: 'copy this', label: 'Select and copy this' };
  };

  /**
   * Saves a conversation as the Markdown `siftd export` writes. It is asked for as everything else is, so it carries
   * the sign-in, which a link to it could not; the page module then hands the browser the file.
   */
  const saved: Sources['saved'] = async ([id], _store, _storage, native) => {
    const lost = (why: string) => ({ line: why, said: 'not saved', label: 'Why it was not saved' });
    try {
      const file = await deps.getFile(`/api/v1/conversations/${encodeURIComponent(id)}?format=md`);
      const reply = native?.available ? await native.later({ save: file }).catch(() => null) as { saved?: unknown } | null : null;
      return reply?.saved === true ? { line: file.name, said: 'saved', label: 'The file it was saved as' } : lost('This browser did not take the file.');
    } catch (e) {
      return lost(e instanceof Refusal ? e.message : 'siftd did not answer.');
    }
  };

  const callDetail: Sources['callDetail'] = async ([callId, found]) => {
    let r = calls.get(callId);
    let attributes: any = undefined;
    if (!r) {
      const e = await deps.getJson<any>(`/api/v1/events/${encodeURIComponent(callId)}`);
      const tc = e?.tool_call ?? {};
      attributes = tc.attributes;
      r = {
        name: String(tc.tool_name ?? 'tool'), status: String(tc.status ?? ''), input: asText(tc.input), result: asText(tc.result),
        timestamp: String(e?.timestamp ?? ''), completedAt: String(attributes?.completed_at ?? ''), agent: '',
      };
    }
    const words: string[] = found === '' ? [] : JSON.parse(found);
    const out = windowOn(outputText(r.result, attributes), words, OUTPUT_LIMIT);
    return {
      id: callId,
      name: r.name,
      status: r.status,
      input: windowOn(inputText(r.input), words, INPUT_LIMIT).text,
      output: out.text,
      took: took(r.timestamp, r.completedAt),
      skipped: out.skipped,
      cut: out.cut,
      file: fileOf(r.name, r.input),
      agent: r.agent === '' ? '' : (await deps.findConversation(r.agent))?.id ?? '',
    };
  };

  const tag: Sources['tag'] = async ([id, name, action]) => {
    const label = name.trim();
    if (label === '') return { ok: false, error: 'A tag needs a name.' };
    try {
      const reply = await deps.postJson<any>('/api/v1/tag', { action, tags: [label], entity_type: 'conversation', entity_id: id });
      const results: any[] = Array.isArray(reply?.results) ? reply.results : [];
      if (results.length > 0 && results.every((x) => x?.status === 'not_found')) {
        return { ok: false, error: action === 'remove' ? 'That tag is not on this conversation.' : 'That tag could not be put on.' };
      }
      const on = action !== 'remove';
      const own = ownOf(id);
      deps.putTag(own, label, on);
      overtake(own);
      // What was read of it, or is on its way, was asked for before: it takes this change and no other.
      void bases.get(own)?.answer.then((conv) => { if (conv) conv.tags = tagsWith(conv.tags ?? [], label, on); }, () => {});
      return { ok: true, error: '' };
    } catch (e) {
      if (e instanceof Refusal && e.status === 403) return { ok: false, error: barredBy('This sign-in does not permit tagging.', e.message) };
      return { ok: false, error: e instanceof Error ? e.message : String(e) };
    }
  };

  /** Its log has grown: ask again for all of it but the blocks whose turns are over. */
  const forget = (id: string): void => {
    void bases.get(id)?.answer.then((conv) => {
      const open = Math.max(0, (Array.isArray(conv?.turns) ? conv.turns.length : 0) - 1);
      for (const key of blocks.keys()) if (key.startsWith(`${id}:`) && Number(key.slice(id.length + 1)) + BLOCK > open) blocks.delete(key);
    }, () => {});
    forgetBase(id);
    for (const [callId, call] of calls) if (call.status === 'pending') calls.delete(callId);
  };

  /** They are erased: nothing that was read of them stays here. Whose a call was is not known, so all of those go. */
  const drop = (ids: readonly string[]): void => {
    for (const id of ids) {
      forgetBase(id);
      for (const key of blocks.keys()) if (key.startsWith(`${id}:`)) blocks.delete(key);
    }
    calls.clear();
  };

  /** Something was said that others may go by as well: what was read of any is asked for again, of this one at once. */
  const renew = async (id: string): Promise<void> => { bases.clear(); await base(id); };

  return { transcript, sought, fits, cover, copied, saved, callDetail, tag, base, forget, renew, drop };
}

const reader = makeReader({ getJson: getLively, getFile, postJson, findConversation: findLively, putTag, rowSince, oreOf, soughtIn, passageIn });
onGrown(reader.forget);
export const dropReader: (ids: readonly string[]) => void = reader.drop;
export const renewReader: (id: string) => Promise<void> = reader.renew;
export const transcript: Sources['transcript'] = reader.transcript;
export const sought: Sources['sought'] = reader.sought;
export const fits: Sources['fits'] = reader.fits;
export const cover: Sources['cover'] = reader.cover;
export const copied: Sources['copied'] = reader.copied;
export const saved: Sources['saved'] = reader.saved;
export const callDetail: Sources['callDetail'] = reader.callDetail;
export const tag: Sources['tag'] = reader.tag;
/** A conversation's base fetch (every turn, thinking on, tools collapsed, `turn_metrics`), asked once and kept: the X-Ray reads it too. */
export const conversationBase: (id: string) => Promise<any> = reader.base;
