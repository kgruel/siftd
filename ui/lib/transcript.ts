// A conversation as its own sieve. Its grains are the things that happened:
// what was asked, what was said, what was thought, each tool call. Prompts and
// replies always pass; the rest passes only when its layer is on, and a run of
// what is held back is folded to one line. Pure: no fetch, no clock.
import { compact, dollars, longWhen, clock } from './format';
import { cleanOpening } from './opening';

export const FAMILIES = ['ran', 'read', 'edited', 'searched', 'fetched', 'delegated', 'other'] as const;
export type Family = (typeof FAMILIES)[number];

const CUT_LINE = 160;

/** Which family a tool belongs to, by its canonical name. */
export function familyOf(name: string): Family {
  if (name.startsWith('shell.') || name === 'code.execute') return 'ran';
  if (name === 'file.read' || name === 'file.glob' || name === 'read_file') return 'read';
  if (['file.write', 'file.edit', 'notebook.edit', 'document.write', 'edit_file', 'write_file'].includes(name)) return 'edited';
  if (name === 'search.web' || name.startsWith('web.')) return 'fetched';
  if (name === 'search.grep' || name === 'tool.search' || name.startsWith('search.')) return 'searched';
  if (name.startsWith('task.') || ['workflow.run', 'skill.invoke', 'send_message', 'manage_task'].includes(name)) return 'delegated';
  return 'other';
}

export const isFailure = (status: unknown): boolean => status != null && status !== 'success';

const oneLine = (s: string) => s.replace(/\s+/g, ' ').trim();
const cutLine = (s: string) => {
  const line = oneLine(s);
  return line.length > CUT_LINE ? `${line.slice(0, CUT_LINE - 1)}…` : line;
};

/** A key as the harnesses spell it in any case: `CommandLine`, `file_path`, `TaskId`. */
export const normKey = (k: string) => k.toLowerCase().replace(/[_\-\s]/g, '');

/** Keys whose string is what was run, shown verbatim when a call is opened. */
export const COMMAND_KEYS = ['command', 'commandline', 'cmd', 'raw', 'code', 'script', 'patch'];
// Keys that hold code in a harness's code mode (Codex `raw`, Pi `codemode`):
// JavaScript that calls the real tools, so the line names what those were given.
const CODE_KEYS = new Set(['raw', 'code']);
// What a call line leads with, in order of preference.
const PRIMARY = [
  ...COMMAND_KEYS, 'scriptpath', 'pattern', 'query', 'q', 'searchquery', 'url', 'uri', 'filepath', 'path', 'paths', 'file',
  'notebookpath', 'skill', 'title', 'subject', 'summary', 'verdict', 'description', 'prompt', 'message', 'text', 'plan',
  'reason', 'question', 'questions', 'steps', 'todos', 'items', 'content', 'taskid', 'name',
];
const TARGET_KEYS = ['to', 'recipient', 'target', 'taskname'];
const SAID_KEYS = new Set(['summary', 'prompt', 'message', 'text', 'content']);
const ITEM_KEYS = ['question', 'title', 'text', 'label', 'content', 'item', 'summary', 'description', 'name'];

const hasWords = (s: string) => /[A-Za-z0-9\u00C0-\uFFFF]/.test(s);

/** A patch (`*** Begin Patch` … `*** Update File: a.ts`) as the files it touches. */
export function patchSummary(text: string): string | undefined {
  if (!text.includes('*** Begin Patch')) return undefined;
  const files = [...text.matchAll(/^\*\*\* (?:Add|Update|Delete) File: (.+)$/gm)].map((m) => m[1]!.trim());
  return files.length > 0 ? `patch ${[...new Set(files)].join(', ')}` : 'patch';
}

/** `["bash", "-lc", "ls"]` is the command `ls`. */
export function argv(parts: string[]): string {
  return /(^|\/)(ba|z|da|fi)?sh$/.test(parts[0] ?? '') && /^-\w*c$/.test(parts[1] ?? '') ? parts.slice(2).join(' ') : parts.join(' ');
}

const JS_ESCAPES: Record<string, string> = { n: '\n', t: '\t', r: '\r', b: '', f: '', v: '', '0': '' };
const KEYWORDS = new Set(['if', 'while', 'switch', 'catch', 'return', 'typeof', 'case']);
// Calls whose string arguments are never what was run: code mode's own plumbing and output.
const NOISE_CALLS = new Set(['load', 'store', 'eval', 'require', 'import', 'text', 'print', 'image', 'String', 'Number', 'Error']);
// Object keys inside code whose string is what a tool was given.
const CODE_ARG_KEYS = new Set(['cmd', 'command', 'chars', 'path', 'paths', 'file', 'filepath', 'patch', 'input', 'query', 'q', 'url', 'refid', 'pattern', 'location']);

/**
 * The commands, paths and patches a piece of code-mode JavaScript hands its tools:
 * `tools.exec_command({cmd:"ls"})`, `c("rg x")` through an alias, an array of
 * paths mapped over `tools.read`, a patch to `tools.apply_patch`. A small scan of
 * its string literals and what each sits in; anything else falls back to the
 * names of the tools it calls, then to its first line.
 */
export function codeSummary(code: string): string {
  const stack: { ch: string; callee: string; index: boolean }[] = [];
  const kept: string[] = [];
  const assigned: string[] = [];
  let i = 0;
  const before = (at: number) => code.slice(Math.max(0, at - 80), at);
  while (i < code.length) {
    const ch = code[i]!;
    if (ch === '/' && code[i + 1] === '/') { const nl = code.indexOf('\n', i); i = nl < 0 ? code.length : nl; continue; }
    if (ch === '/' && code[i + 1] === '*') { const end = code.indexOf('*/', i + 2); i = end < 0 ? code.length : end + 2; continue; }
    if (ch === '/' && /(^|[(,=:[!&|?{};+\-*%<>~^]|\breturn)\s*$/.test(before(i))) {
      // A regular expression: its quotes are not strings.
      let j = i + 1, inClass = false;
      for (; j < code.length && code[j] !== '\n'; j += 1) {
        if (code[j] === '\\') { j += 1; continue; }
        if (code[j] === '[') inClass = true;
        else if (code[j] === ']') inClass = false;
        else if (code[j] === '/' && !inClass) break;
      }
      i = j + 1; continue;
    }
    if (ch === '('|| ch === '[' || ch === '{') {
      const prev = before(i);
      const callee = ch === '(' ? (/\)\s*$/.test(prev) ? ')' : (prev.match(/([A-Za-z_$][\w$]*(?:\s*\.\s*[A-Za-z_$][\w$]*)*)\s*$/)?.[1] ?? '').replace(/\s+/g, '')) : '';
      stack.push({ ch, callee, index: ch === '[' && /[\w$)\]]\s*$/.test(prev) && !/\b(of|in|return|await|yield|case|else|do|typeof|void)\s*$/.test(prev) });
      i += 1; continue;
    }
    if (ch === ')' || ch === ']' || ch === '}') { stack.pop(); i += 1; continue; }
    if (ch !== '"' && ch !== "'" && ch !== '`') { i += 1; continue; }

    // A string literal: read it, decoding escapes; a template keeps its `${…}` as written.
    const start = i;
    let text = '';
    i += 1;
    while (i < code.length && code[i] !== ch) {
      const c = code[i]!;
      if (c === '\\' && i + 1 < code.length) {
        const e = code[i + 1]!;
        const hex = e === 'u' ? code.slice(i + 2).match(/^(?:\{([0-9a-fA-F]+)\}|([0-9a-fA-F]{4}))/) : e === 'x' ? code.slice(i + 2).match(/^()([0-9a-fA-F]{2})/) : null;
        if (hex) { text += String.fromCodePoint(parseInt(hex[1] || hex[2]!, 16)); i += 2 + hex[0].length; continue; }
        text += JS_ESCAPES[e] ?? (e === '\n' ? '' : e);
        i += 2; continue;
      }
      if (ch === '`' && c === '$' && code[i + 1] === '{') {
        let depth = 0, j = i + 1;
        for (; j < code.length; j += 1) { if (code[j] === '{') depth += 1; else if (code[j] === '}' && --depth === 0) break; }
        text += code.slice(i, j + 1); i = j + 1; continue;
      }
      text += c; i += 1;
    }
    i += 1;

    if (!hasWords(text)) continue;
    const patch = patchSummary(text);
    if (patch) { kept.push(patch); continue; }
    if (/\btools\.[\w$]+\s*\(/.test(text)) continue; // code kept in a string to run later
    const prev = before(start);
    const key = prev.match(/([A-Za-z_$][\w$]*)\s*:\s*$/)?.[1];
    const top = stack[stack.length - 1];
    if (key !== undefined && top?.ch === '{') { if (CODE_ARG_KEYS.has(normKey(key))) kept.push(oneLine(text)); }
    // `const dir = "…"` is kept, but after what the tools were handed directly.
    else if (!top || top.ch === '{') { if (/[^=!<>]=\s*$/.test(prev)) assigned.push(oneLine(text)); }
    else if (top.ch === '[') { if (!top.index) kept.push(oneLine(text)); }
    else if (!KEYWORDS.has(top.callee) && !NOISE_CALLS.has(top.callee) && !(top.callee.includes('.') && !top.callee.startsWith('tools.'))) kept.push(oneLine(text));
  }
  const found = [...new Set([...kept, ...assigned].filter(Boolean))];
  if (found.length > 0) return found.join(' · ');
  // Nothing handed over in words (a poll of a running session, say): the tools it calls.
  const tools = [...code.matchAll(/\btools\.([\w$]+)\s*\(\s*(\{[^}]*\})?/g)].map((m) => {
    const session = m[2]?.match(/\bsession_id\s*:\s*(\d+)/)?.[1];
    return session ? `${m[1]} session ${session}` : m[1]!;
  });
  if (tools.length > 0) return [...new Set(tools)].join(' · ');
  return code.split('\n').map((l) => l.trim()).find(Boolean) ?? '';
}

/** What a script declares itself to be (`name: "…"` or `description: "…"`), else its first line. */
function scriptSummary(script: string): string {
  const m = script.match(/\b(?:description|name|title)\s*:\s*(["'`])((?:\\.|(?!\1)[^\\])*)\1/);
  return m ? m[2]! : script.split('\n').map((l) => l.trim()).find(Boolean) ?? '';
}

function itemText(item: unknown): string {
  if (typeof item === 'string') return item;
  if (item === null || typeof item !== 'object') return '';
  const entries = Object.entries(item as Record<string, unknown>).map(([k, v]) => [normKey(k), v] as const);
  for (const key of ITEM_KEYS) {
    const v = entries.find(([k]) => k === key)?.[1];
    if (typeof v === 'string' && hasWords(v)) return v;
  }
  return '';
}

/** One value as a line: a string as itself, an argv as a command, a list of things by its first. */
function valueText(key: string, v: unknown): string {
  if (typeof v === 'string') return CODE_KEYS.has(key) ? codeSummary(v) : patchSummary(v) ?? (key === 'script' ? scriptSummary(v) : v);
  if (typeof v === 'number' || typeof v === 'boolean') return String(v);
  if (!Array.isArray(v)) return '';
  if (v.every((x) => typeof x === 'string' || typeof x === 'number')) return argv(v.map(String));
  const first = itemText(v.find((x) => itemText(x) !== ''));
  return first && v.length > 1 ? `${first} +${v.length - 1} more` : first;
}

function objectSummary(obj: Record<string, unknown>): string {
  const fields = new Map<string, unknown>();
  for (const [k, v] of Object.entries(obj)) if (!fields.has(normKey(k))) fields.set(normKey(k), v);
  const str = (k: string) => { const v = fields.get(k); return typeof v === 'string' && hasWords(v) ? v : ''; };

  // An MCP call is its server and tool, then what the tool was given.
  if (str('servername') && str('toolname')) {
    const args = fields.get('arguments');
    const rest = args && typeof args === 'object' && !Array.isArray(args) ? objectSummary(args as Record<string, unknown>) : '';
    return `${str('servername')}.${str('toolname')}${rest ? ` ${rest}` : ''}`;
  }
  const action = str('action');
  if (action) fields.delete('action');
  const lead = (s: string) => (action ? `${action} ${s}`.trim() : s);

  for (const key of PRIMARY) {
    if (!fields.has(key)) continue;
    let text = valueText(key, fields.get(key));
    if (!hasWords(text)) continue;
    if (key === 'pattern' && str('path')) text = `${text} in ${str('path')}`;
    const target = SAID_KEYS.has(key) ? TARGET_KEYS.map(str).find(Boolean) : undefined;
    return lead(target ? `${target}: ${text}` : text);
  }
  // Nothing it is known by: its plain fields, `key: value`, else the names of what it holds.
  const plain = [...Object.entries(obj)].filter(([k]) => fields.has(normKey(k))).map(([k, v]) => [k, valueText(normKey(k), v)] as const).filter(([, t]) => hasWords(t));
  if (plain.length > 0) return lead(plain.map(([k, t]) => `${k}: ${t}`).join(' · '));
  const keys = Object.keys(obj).filter((k) => fields.has(normKey(k)));
  return lead(keys.join(', '));
}

/** One line of what a call was given: its command, path, pattern, query, the patch's files… */
export function summarizeInput(input: unknown): string {
  if (input == null || input === '') return '';
  let value: unknown = input;
  if (typeof input === 'string') {
    try { value = JSON.parse(input); } catch { return cutLine(patchSummary(input) ?? input); }
  }
  if (typeof value === 'string') return cutLine(patchSummary(value) ?? value);
  if (Array.isArray(value)) return cutLine(valueText('', value));
  if (value === null || typeof value !== 'object') return cutLine(String(value));
  return cutLine(objectSummary(value as Record<string, unknown>));
}

const plural = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;

interface Item {
  index: number;           // position in the turn's narrative: the stable part of a key
  kind: 'said' | 'thought' | 'call';
  name: string;
  family: string;
  body: string;
  count: number;           // a call's collapsed count
  failed: number;
  callId: string;
}

/** The text of a fold: `12 tool calls · shell.execute ×5 · file.read ×4 · 2 thoughts`. */
export function foldSummary(items: Item[]): { body: string; count: number; failed: number } {
  const byName = new Map<string, number>();
  let calls = 0, thoughts = 0, failed = 0;
  for (const it of items) {
    if (it.kind === 'call') {
      calls += it.count;
      failed += it.failed;
      byName.set(it.name, (byName.get(it.name) ?? 0) + it.count);
    } else if (it.kind === 'thought') thoughts += 1;
  }
  const ranked = [...byName].sort((a, b) => b[1] - a[1]); // stable: ties keep first-seen order
  const parts: string[] = [];
  if (calls > 0) parts.push(plural(calls, 'tool call', 'tool calls'));
  for (const [name, n] of ranked.slice(0, 4)) parts.push(n > 1 ? `${name} ×${n}` : name);
  if (ranked.length > 4) parts.push(`+${ranked.length - 4} more`);
  if (thoughts > 0) parts.push(plural(thoughts, 'thought', 'thoughts'));
  return { body: parts.join(' · '), count: calls + thoughts, failed };
}

export interface Show { thought: boolean; calls: boolean; failed: boolean; families: Set<string> }

export function parseShow(show: string): Show {
  const keys = new Set(show.split(',').map((k) => k.trim()).filter(Boolean));
  return { thought: keys.has('thought'), calls: keys.has('calls'), failed: keys.has('failed'), families: new Set(FAMILIES.filter((f) => keys.has(f))) };
}

/** Whether a call (of this family, failed or not) passes the layers that are on. */
export function callPasses(s: Show, family: string, failed: boolean): boolean {
  const anyCall = s.calls || s.families.size > 0;
  if (s.failed) return failed && (!anyCall || s.calls || s.families.has(family));
  return s.calls || s.families.has(family);
}

/** The anyCall layers are on: tool calls need their inputs. */
export function wantsCalls(show: string): boolean {
  const s = parseShow(show);
  return s.calls || s.failed || s.families.size > 0;
}

export interface Helpers {
  show: string;
  /** how many turns to include; the rest only count in `total` */
  shown: number;
  offset: number;
  via: string;
  viaName: string;
  by: string;
  ore: string;
}

const baseName = (path: string) => path.split('/').filter(Boolean).pop() ?? path;

/**
 * A reply often links to a file on the machine it ran on. Followed in a
 * browser, that is an address the app does not have. Such a link is shown as
 * its text, in code; a web link stays a link.
 */
export function unlinkLocal(markdown: string): string {
  return markdown.replace(/\[([^\]\n]+)\]\((?!https?:|mailto:|tel:|#)[^)\s]*\)/g, (_, label: string) => (label.includes('`') ? label : `\`${label}\``));
}

function itemsOf(narrative: any[]): Item[] {
  const items: Item[] = [];
  narrative.forEach((block, index) => {
    if (block?.type === 'text' && String(block.content ?? '').trim() !== '') {
      items.push({ index, kind: 'said', name: '', family: '', body: unlinkLocal(String(block.content)), count: 0, failed: 0, callId: '' });
    } else if (block?.type === 'thinking' && String(block.content ?? '').trim() !== '') {
      items.push({ index, kind: 'thought', name: '', family: '', body: String(block.content), count: 0, failed: 0, callId: '' });
    } else if (block?.type === 'tool_call') {
      const name = String(block.name ?? 'tool');
      const count = Math.max(1, Number(block.count ?? 1) || 1);
      items.push({
        index, kind: 'call', name, family: familyOf(name), body: summarizeInput(block.input), count,
        failed: isFailure(block.status) ? count : 0,
        callId: count === 1 && block.tool_call_id ? String(block.tool_call_id) : '',
      });
    }
  });
  return items;
}

/** The core is 34px with a 2px rule under each turn: strata stack in what is left. */
export const CORE_PX = 32;
const FLOOR_PX = 2;

/**
 * A turn's strata heights from its counts (calls per family, then thoughts): the
 * turn stands 4·√(all of them) px, never more than CORE_PX; each part takes its
 * share of that, a part present takes at least FLOOR_PX, and the integers sum to
 * the turn's height exactly.
 */
export function strataHeights(counts: number[]): number[] {
  const k = counts.length;
  if (k === 0) return [];
  const all = counts.reduce((s, n) => s + n, 0);
  const total = Math.min(CORE_PX, Math.max(FLOOR_PX * k, Math.round(4 * Math.sqrt(all))));
  // Proportional shares; a share under the floor is pinned to it and the rest re-split.
  const pinned = counts.map(() => false);
  let shares: number[] = [];
  for (;;) {
    const free = total - FLOOR_PX * pinned.filter(Boolean).length;
    const weight = counts.reduce((s, n, j) => (pinned[j] ? s : s + n), 0);
    shares = counts.map((n, j) => (pinned[j] ? FLOOR_PX : weight > 0 ? (free * n) / weight : FLOOR_PX));
    const under = shares.map((s, j) => !pinned[j] && s < FLOOR_PX);
    if (!under.some(Boolean)) break;
    under.forEach((u, j) => { if (u) pinned[j] = true; });
  }
  // Whole pixels by largest remainder (ties to the earlier part), summing to `total`.
  const h = shares.map(Math.floor);
  let left = total - h.reduce((s, x) => s + x, 0);
  const order = shares.map((s, j) => [s - Math.floor(s), j] as const).sort((a, b) => b[0] - a[0] || a[1] - b[1]);
  for (const [, j] of order) { if (left <= 0) break; h[j]! += 1; left -= 1; }
  return h;
}

export function toTranscript(c: any, h: Helpers) {
  const show = parseShow(h.show);
  const all: any[] = Array.isArray(c?.turns) ? c.turns : [];
  const allItems = all.map((t) => itemsOf(Array.isArray(t?.narrative) ? t.narrative : []));

  // Layer counts are over the whole conversation, whatever is shown.
  const counts: Record<string, number> = { thought: 0, calls: 0, failed: 0 };
  for (const f of FAMILIES) counts[f] = 0;
  for (const items of allItems) for (const it of items) {
    if (it.kind === 'thought') counts.thought! += 1;
    if (it.kind === 'call') {
      counts.calls! += it.count;
      counts[it.family]! += it.count;
      counts.failed! += it.failed;
    }
  }
  const layer = (key: string, name: string, on: boolean) => ({ key, name, count: counts[key]!, on });
  const layers = [
    layer('thought', 'thought', show.thought),
    layer('calls', 'tools', show.calls),
    ...FAMILIES.filter((f) => counts[f]! > 0).map((f) => layer(f, f, show.families.has(f))),
    layer('failed', 'failed', show.failed),
  ];

  const turns = all.slice(0, Math.max(0, h.shown)).map((turn, index) => {
    const items = allItems[index]!;
    const events: { key: string; kind: string; family: string; name: string; body: string; count: number; failed: number; callId: string }[] = [];
    let held: Item[] = [];
    const flush = () => {
      if (held.length === 0) return;
      const f = foldSummary(held);
      events.push({ key: `t${index}-${held[0]!.index}`, kind: 'fold', family: '', name: '', body: f.body, count: f.count, failed: f.failed, callId: '' });
      held = [];
    };
    for (const it of items) {
      const passes = it.kind === 'said' || (it.kind === 'thought' ? show.thought : callPasses(show, it.family, it.failed > 0));
      if (!passes) { held.push(it); continue; }
      flush();
      events.push({ key: `t${index}-${it.index}`, kind: it.kind, family: it.family, name: it.name, body: it.body, count: it.count, failed: it.failed, callId: it.callId });
    }
    flush();

    // Strata: what the turn is made of, a small stacked bar for the core.
    const per = new Map<string, { n: number; failed: number }>();
    let calls = 0, failed = 0, thoughts = 0, weightChars = 0;
    for (const it of items) {
      if (it.kind === 'call') {
        const e = per.get(it.family) ?? { n: 0, failed: 0 };
        e.n += it.count; e.failed += it.failed;
        per.set(it.family, e);
        calls += it.count; failed += it.failed;
        weightChars += it.count * 40;
      } else {
        weightChars += it.body.length;
        if (it.kind === 'thought') thoughts += 1;
      }
    }
    const strata: { family: string; h: number; on: boolean }[] = FAMILIES.filter((f) => per.has(f)).map((f) => ({
      family: f,
      h: per.get(f)!.n,
      on: show.calls || show.families.has(f) || (show.failed && per.get(f)!.failed > 0),
    }));
    if (thoughts > 0) strata.push({ family: 'thought', h: thoughts, on: show.thought });
    strataHeights(strata.map((s) => s.h)).forEach((h, j) => { strata[j]!.h = h; });

    const at = Date.parse(String(turn?.timestamp ?? '')) || 0;
    return {
      key: `turn-${index}`,
      n: String(index + 1).padStart(2, '0'),
      when: at ? clock(at, h.offset) : '',
      prompt: typeof turn?.prompt === 'string' ? unlinkLocal(turn.prompt) : '',
      events,
      strata,
      weight: Math.max(1, Math.round(Math.sqrt(weightChars / 40))),
      calls,
      failed,
    };
  });

  const path = String(c?.workspace ?? '');
  // The title is the list's: the first prompt with the harness's wrapping taken off.
  const firstPrompt = all.map((t) => (typeof t?.prompt === 'string' ? t.prompt : '')).find((p) => p.trim() !== '');
  const cleaned = firstPrompt?.trimStart().startsWith('<') ? cleanOpening(firstPrompt) : firstPrompt;
  const firstLine = cleaned?.split('\n').map((l: string) => l.trim()).find(Boolean) ?? '';
  const title = firstLine ? (firstLine.length > 140 ? `${firstLine.slice(0, 139)}…` : firstLine) : baseName(path);
  return {
    id: String(c?.id ?? ''),
    title,
    workspace: baseName(path),
    path,
    model: String(c?.model ?? 'unknown'),
    via: h.via,
    viaName: h.viaName,
    by: h.by,
    ore: h.ore,
    started: longWhen(Date.parse(String(c?.started_at ?? '')) || 0, h.offset),
    tokens: compact(Number(c?.total_tokens ?? 0)),
    cost: typeof c?.cost === 'number' ? dollars(c.cost) : '',
    tags: Array.isArray(c?.tags) ? c.tags.map(String) : [],
    turns,
    layers,
    total: all.length,
  };
}
