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

export interface Item {
  index: number;           // position in the turn's narrative: the stable part of a key
  part: number;            // its place inside a `tool_calls` summary (0 for any other block)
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

/** An item's place in its turn, for its key: `3`, or `3.1` for the second tool of a summary. */
const placeOf = (it: Item) => (it.part === 0 ? `${it.index}` : `${it.index}.${it.part}`);

export function itemsOf(narrative: any[]): Item[] {
  const items: Item[] = [];
  narrative.forEach((block, index) => {
    if (block?.type === 'text' && String(block.content ?? '').trim() !== '') {
      items.push({ index, part: 0, kind: 'said', name: '', family: '', body: unlinkLocal(String(block.content)), count: 0, failed: 0, callId: '' });
    } else if (block?.type === 'thinking' && String(block.content ?? '').trim() !== '') {
      items.push({ index, part: 0, kind: 'thought', name: '', family: '', body: String(block.content), count: 0, failed: 0, callId: '' });
    } else if (block?.type === 'tool_call') {
      const name = String(block.name ?? 'tool');
      const count = Math.max(1, Number(block.count ?? 1) || 1);
      items.push({
        index, part: 0, kind: 'call', name, family: familyOf(name), body: summarizeInput(block.input), count,
        failed: isFailure(block.status) ? count : 0,
        callId: count === 1 && block.tool_call_id ? String(block.tool_call_id) : '',
      });
    } else if (block?.type === 'tool_calls' && Array.isArray(block.tools)) {
      // The narrative walker's summary when tools are not shown (serialization/narrative.py `tool_summary`):
      // each run of calls between two texts as one block, a line a tool name in the order first seen, its
      // count, and a status that is the first call's unless one of them failed. The detail route does not
      // send it today (its `render_detail` walks with every layer shown, so the base fetch has a `tool_call`
      // block per run of one name and status, with no input), but a walker given the route's fidelity
      // would. It says a name failed, not how often: that counts as one failure, the least it can be.
      // No input and no id: a summary is weighed and counted, never opened.
      block.tools.forEach((tool: any, part: number) => {
        const name = String(tool?.name ?? 'tool');
        const count = Math.max(1, Number(tool?.count ?? 1) || 1);
        items.push({ index, part, kind: 'call', name, family: familyOf(name), body: '', count, failed: isFailure(tool?.status) ? 1 : 0, callId: '' });
      });
    }
  });
  return items;
}

// ---- The drill core -------------------------------------------------------------------------
// The whole conversation edge on, as a core sample: a bed a turn, top to bottom, as thick as the
// turn is heavy. Inside a bed its kinds lie in the order a turn runs: what was asked, then what was
// thought, the tools, and what was said (the rest of the bed). The view tells them apart by ink and
// hatch, never by a lab's ore.

/** What a tool call weighs in the core, in characters of text. */
export const CALL_CHARS = 40;
/** The most beds a core lays: past this, neighbouring turns share one, so the tray stays light. */
export const BEDS_MAX = 60;
/** The steps a depth label may take, in turns: every ten, unless that would crowd the scale. */
const DEPTH_STEPS = [10, 20, 50, 100, 200, 500, 1000, 2000, 5000, 10000];

/** No bed is thinner than this share of the average one, so a one-line turn still shows among heavy ones. */
export const BED_FLOOR = 0.4;

/** One bed of the core: a turn, or (in a long conversation) a run of neighbouring turns. */
export interface Bed {
  key: string;
  first: number;     // its first turn (0-based): a press goes there
  last: number;      // its last turn
  weight: number;    // its thickness, against the other beds
  top: number;       // where it starts down the core, and how much of it it is (0 to 1): the
  span: number;      //   beds lie exactly by weight, so the pyrite mark can be laid over one by these
  asked: number;     // shares of the bed, 0 to 1; what was said is the rest
  thought: number;
  tools: number;
  toolsOn: boolean;  // some call in it passes the layers that are on
  calls: number;
  failed: number;
  tick: string;      // the depth stamped at its top ("10", "20"), or ""
  label: string;     // what it is, in words
}

export interface Weights { asked: number; thought: number; tools: number; said: number; toolsOn: number; calls: number; failed: number }

export function weighTurn(prompt: string, items: Item[], show: Show): Weights {
  const w: Weights = { asked: prompt.trim() === '' ? 0 : prompt.length, thought: 0, tools: 0, said: 0, toolsOn: 0, calls: 0, failed: 0 };
  for (const it of items) {
    if (it.kind === 'said') w.said += it.body.length;
    else if (it.kind === 'thought') w.thought += it.body.length;
    else {
      w.tools += it.count * CALL_CHARS;
      w.calls += it.count;
      w.failed += it.failed;
      if (callPasses(show, it.family, it.failed > 0)) w.toolsOn += it.count;
    }
  }
  return w;
}

const share = (part: number, all: number) => (all > 0 ? Math.round((part / all) * 10000) / 10000 : 0);

function bedOf(w: Weights, first: number, last: number, tick: string, label: string): Bed {
  const all = w.asked + w.thought + w.tools + w.said;
  return {
    key: `bed-${first}`, first, last,
    // A bed stands as √ of what it holds, so a one-call turn still shows beside a 200-call one.
    weight: Math.max(1, Math.round(Math.sqrt(all / CALL_CHARS) * 100) / 100), top: 0, span: 1,
    asked: share(w.asked, all), thought: share(w.thought, all), tools: share(w.tools, all),
    toolsOn: w.toolsOn > 0, calls: w.calls, failed: w.failed, tick, label,
  };
}

const bedWords = (w: Weights) =>
  [w.calls > 0 ? plural(w.calls, 'tool call', 'tool calls') : '', w.failed > 0 ? `${w.failed} failed` : '', w.thought > 0 ? 'thought' : '']
    .filter(Boolean).join(', ');

/** How many turns share a bed, and every how many turns the depth is stamped, for a core of `n` turns. */
export function coreScale(n: number): { per: number; step: number } {
  const per = Math.max(1, Math.ceil(n / BEDS_MAX));
  // Labels at least eight beds apart, so two never print over each other, even across a phone's width.
  const step = DEPTH_STEPS.find((s) => s >= 8 * per && s >= 10) ?? DEPTH_STEPS[DEPTH_STEPS.length - 1]!;
  return { per, step };
}

/** The core's beds, over every turn of the conversation (not only those shown). */
export function coreOf(weights: Weights[], whens: string[]): Bed[] {
  const n = weights.length;
  const { per, step } = coreScale(n);
  const beds: Bed[] = [];
  for (let first = 0; first < n; first += per) {
    const last = Math.min(n, first + per) - 1;
    const sum: Weights = { asked: 0, thought: 0, tools: 0, said: 0, toolsOn: 0, calls: 0, failed: 0 };
    for (let i = first; i <= last; i += 1) for (const k of Object.keys(sum) as (keyof Weights)[]) sum[k] += weights[i]![k];
    // The depth at a bed's top is the turns above it: stamped where it crosses a step.
    const crossed = Math.floor(last / step) * step;
    const tick = crossed > 0 && crossed >= first && crossed <= last ? String(crossed) : '';
    const what = bedWords(sum);
    const name = first === last ? `Turn ${first + 1}${whens[first] ? `, ${whens[first]}` : ''}` : `Turns ${first + 1} to ${last + 1}`;
    beds.push(bedOf(sum, first, last, tick, what ? `${name}: ${what}` : name));
  }
  // Floored against the average bed, then laid end to end: each bed's place and share of the core.
  const floor = (BED_FLOOR * beds.reduce((s, b) => s + b.weight, 0)) / Math.max(1, beds.length);
  for (const b of beds) b.weight = Math.round(Math.max(b.weight, floor) * 100) / 100;
  const all = beds.reduce((s, b) => s + b.weight, 0);
  let at = 0;
  for (const b of beds) {
    b.top = Math.round((at / all) * 100000) / 100000;
    at += b.weight;
    b.span = Math.round((at / all) * 100000) / 100000 - b.top;
  }
  return beds;
}

/** A CSS gradient takes at most 64 colour stops, and a background at most four gradients. */
const ART_STOPS = 60;
/** What was asked is never thinner than this share of the whole core (about a pixel and a half). */
const ASKED_FLOOR = 0.0025;
const at3 = (x: number) => `${Math.round(Math.min(1, Math.max(0, x)) * 100000) / 1000}%`;

/**
 * The core at rest, painted: every bed's solid and flat bands as the stops of at most four hard-stop
 * gradients, each a list of `colour from% to%` stops for the view to wrap in `linear-gradient(<down or
 * along>, …)`. What was asked is ink; a kind the layers hold back is a flat `line` band; what passes,
 * and what was said, is left clear (a lit kind is laid over by the view in its hatch; said is the core's
 * own ruled ground). So the beds themselves are bare boxes, and sixty of them cost little to lay.
 */
export function coreArt(beds: Bed[], thoughtLit: boolean): string[] {
  const segs: [string, number, number][] = [];
  const push = (colour: string, from: number, to: number) => {
    if (to <= from) return;
    const last = segs[segs.length - 1];
    if (last && last[0] === colour && Math.abs(last[2] - from) < 1e-9) last[2] = to;
    else segs.push([colour, from, to]);
  };
  for (const b of beds) {
    const end = b.top + b.span;
    const asked = b.asked > 0 ? Math.min(end, b.top + Math.max(b.asked * b.span, ASKED_FLOOR)) : b.top;
    const thought = Math.min(end, asked + b.thought * b.span);
    const tools = Math.min(end, thought + b.tools * b.span);
    push('ink', b.top, asked);
    push(b.thought > 0 && !thoughtLit ? 'line' : 'transparent', asked, thought);
    push(b.tools > 0 && !b.toolsOn ? 'line' : 'transparent', thought, tools);
    push('transparent', tools, end);
  }
  const layers: string[] = [];
  for (let i = 0; i < segs.length && layers.length < 4; i += ART_STOPS) {
    const chunk = segs.slice(i, i + ART_STOPS);
    const stops = chunk.map(([c, a, z]) => `${c} ${at3(a)} ${at3(z)}`);
    if (chunk[0]![1] > 0) stops.unshift(`transparent 0% ${at3(chunk[0]![1])}`);
    if (chunk[chunk.length - 1]![2] < 1) stops.push(`transparent ${at3(chunk[chunk.length - 1]![2])} 100%`);
    if (chunk.some(([c]) => c !== 'transparent')) layers.push(stops.join(', '));
  }
  return layers;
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

  // The core is of every turn, whatever is shown; each shown turn carries its own bed as a plug.
  const prompts = all.map((t) => (typeof t?.prompt === 'string' ? t.prompt : ''));
  const whens = all.map((t) => { const at = Date.parse(String(t?.timestamp ?? '')) || 0; return at ? clock(at, h.offset) : ''; });
  const weights = allItems.map((items, i) => weighTurn(prompts[i]!, items, show));
  const beds = coreOf(weights, whens);

  const turns = all.slice(0, Math.max(0, h.shown)).map((turn, index) => {
    const items = allItems[index]!;
    const events: { key: string; kind: string; family: string; name: string; body: string; count: number; failed: number; callId: string }[] = [];
    let held: Item[] = [];
    const flush = () => {
      if (held.length === 0) return;
      const f = foldSummary(held);
      events.push({ key: `t${index}-${placeOf(held[0]!)}`, kind: 'fold', family: '', name: '', body: f.body, count: f.count, failed: f.failed, callId: '' });
      held = [];
    };
    for (const it of items) {
      const passes = it.kind === 'said' || (it.kind === 'thought' ? show.thought : callPasses(show, it.family, it.failed > 0));
      if (!passes) { held.push(it); continue; }
      flush();
      events.push({ key: `t${index}-${placeOf(it)}`, kind: it.kind, family: it.family, name: it.name, body: it.body, count: it.count, failed: it.failed, callId: it.callId });
    }
    flush();

    const w = weights[index]!;
    return {
      key: `turn-${index}`,
      n: String(index + 1).padStart(2, '0'),
      when: whens[index]!,
      prompt: typeof turn?.prompt === 'string' ? unlinkLocal(turn.prompt) : '',
      events,
      // Its own bed, cut from the core: the plug its heading carries.
      plug: bedOf(w, index, index, '', ''),
      calls: w.calls,
      failed: w.failed,
    };
  });

  const path = String(c?.workspace ?? '');
  // The title is the list's: the first prompt with the harness's wrapping taken off, by the one rule the Pan's rows
  // use (`cleanOpening`, ruling X25), whatever the wrapping begins with (a tag, a workflow's preamble, a caveat).
  // Where it takes nothing off, the prompt keeps its lines and the title is its first.
  const firstPrompt = all.map((t) => (typeof t?.prompt === 'string' ? t.prompt : '')).find((p) => p.trim() !== '');
  const opening = firstPrompt === undefined ? undefined : cleanOpening(firstPrompt);
  const cleaned = opening === firstPrompt?.replace(/\s+/g, ' ').trim() ? firstPrompt : opening;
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
    beds,
    perBed: coreScale(all.length).per,
    art: coreArt(beds, show.thought),
  };
}
