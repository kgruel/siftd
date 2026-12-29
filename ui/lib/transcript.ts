import { compact, dollars, group, longWhen, clock, plural } from './format';
import { spokenIn, type Spoken } from './opening';
import { tagSaid } from './filter';
import { folderSaid } from './folders';
import { momentKey, type Moment, type Sought } from './search';
import { partsOf, type Part } from './prose';
import { found } from '../modules/web/words.js';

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

/** A call that came back with an error: what siftd counts as one (`error_count`), so the head, the core and the field say the same. */
export const isFailure = (status: unknown): boolean => status === 'error';
/** A call nothing has come back from: it runs still, or nothing ever will. */
export const isOpen = (status: unknown): boolean => status === 'pending';

const oneLine = (s: string) => s.replace(/\s+/g, ' ').trim();
const cutLine = (s: string) => {
  const line = oneLine(s);
  return line.length > CUT_LINE ? `${line.slice(0, CUT_LINE - 1)}…` : line;
};

/** A key as the harnesses spell it in any case: `CommandLine`, `file_path`, `TaskId`. */
export const normKey = (k: string) => k.toLowerCase().replace(/[_\-\s]/g, '');

/** Keys whose string is what was run, shown verbatim when a call is opened. */
export const COMMAND_KEYS = ['command', 'commandline', 'cmd', 'raw', 'code', 'script', 'patch'];
const CODE_KEYS = new Set(['raw', 'code']);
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
const NOISE_CALLS = new Set(['load', 'store', 'eval', 'require', 'import', 'text', 'print', 'image', 'String', 'Number', 'Error']);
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
    if (/\btools\.[\w$]+\s*\(/.test(text)) continue;
    const prev = before(start);
    const key = prev.match(/([A-Za-z_$][\w$]*)\s*:\s*$/)?.[1];
    const top = stack[stack.length - 1];
    if (key !== undefined && top?.ch === '{') { if (CODE_ARG_KEYS.has(normKey(key))) kept.push(oneLine(text)); }
    else if (!top || top.ch === '{') { if (/[^=!<>]=\s*$/.test(prev)) assigned.push(oneLine(text)); }
    else if (top.ch === '[') { if (!top.index) kept.push(oneLine(text)); }
    else if (!KEYWORDS.has(top.callee) && !NOISE_CALLS.has(top.callee) && !(top.callee.includes('.') && !top.callee.startsWith('tools.'))) kept.push(oneLine(text));
  }
  const found = [...new Set([...kept, ...assigned].filter(Boolean))];
  if (found.length > 0) return found.join(' · ');
  const tools = [...code.matchAll(/\btools\.([\w$]+)\s*\(\s*(\{[^}]*\})?/g)].map((m) => {
    const session = m[2]?.match(/\bsession_id\s*:\s*(\d+)/)?.[1];
    return session ? `${m[1]} session ${session}` : m[1]!;
  });
  if (tools.length > 0) return [...new Set(tools)].join(' · ');
  return code.split('\n').map((l) => l.trim()).find(Boolean) ?? '';
}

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


export interface Item {
  /** Its place in the turn, each call counted: one name for a thing, whether the turn came with its calls or a run of them as one line. */
  at: number;
  kind: 'said' | 'thought' | 'call';
  name: string;
  family: string;
  body: string;
  count: number;
  failed: number;
  /** Of its calls, those with no answer. */
  open: number;
  callId: string;
  /** The event it is of: a reply's, or a single call's own. '' for a run of calls. */
  event: string;
}

/** The text of a fold: `12 tool calls · shell.execute ×5 · file.read ×4 · 2 thoughts`. */
export function foldSummary(items: Item[]): { body: string; count: number; failed: number; open: number } {
  const byName = new Map<string, number>();
  let calls = 0, thoughts = 0, failed = 0, open = 0;
  for (const it of items) {
    if (it.kind === 'call') {
      calls += it.count;
      failed += it.failed;
      open += it.open;
      byName.set(it.name, (byName.get(it.name) ?? 0) + it.count);
    } else if (it.kind === 'thought') thoughts += 1;
  }
  const ranked = [...byName].sort((a, b) => b[1] - a[1]);
  const parts: string[] = [];
  if (calls > 0) parts.push(plural(calls, 'tool call', 'tool calls'));
  for (const [name, n] of ranked.slice(0, 4)) parts.push(n > 1 ? `${name} ×${group(n)}` : name);
  if (ranked.length > 4) parts.push(`+${ranked.length - 4} more`);
  if (thoughts > 0) parts.push(plural(thoughts, 'thought', 'thoughts'));
  return { body: parts.join(' · '), count: calls + thoughts, failed, open };
}

export interface Show { thought: boolean; calls: boolean; failed: boolean; families: Set<string>; /** The folded lines opened by themselves, each by its first thing's key (`t3-5`). */ lines: Set<string> }

export function parseShow(show: string): Show {
  const keys = new Set(show.split(',').map((k) => k.trim()).filter(Boolean));
  return { thought: keys.has('thought'), calls: keys.has('calls'), failed: keys.has('failed'), families: new Set(FAMILIES.filter((f) => keys.has(f))), lines: new Set([...keys].filter((k) => LINE.test(k))) };
}

const LINE = /^t(\d+)-\d+$/;
/** The turns that have a line opened in them. */
export const turnsOpened = (show: string): number[] => [...parseShow(show).lines].map((k) => Number(k.match(LINE)![1]));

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
  /** Where the sift's words are in it (`lib/search.ts`), and which of them it is at: an index of `sought.moments`, -1 for none. */
  sought?: Sought;
  at?: number;
  zone: string;
  /** What the conversation is called (`calledOf`): it is not made from its turns. */
  title: string;
  via: string;
  viaName: string;
  by: string;
  ore: string;
}

/**
 * A reply often links to a file on the machine it ran on. Followed in a
 * browser, that is an address the app does not have. Such a link is shown as
 * its text, in code; a web link stays a link.
 */
export function unlinkLocal(markdown: string): string {
  return markdown.replace(/\[([^\]\n]+)\]\((?!https?:|mailto:|tel:|#)[^)\s]*\)/g, (_, label: string) => (label.includes('`') ? label : `\`${label}\``));
}

export function itemsOf(narrative: any[]): Item[] {
  const items: Item[] = [];
  let at = 0;
  for (const block of narrative) {
    const here = at;
    if (block?.type === 'text' && String(block.content ?? '').trim() !== '') {
      items.push({ at: here, kind: 'said', name: '', family: '', body: unlinkLocal(String(block.content)), count: 0, failed: 0, open: 0, callId: '', event: String(block.event_id ?? '') });
    } else if (block?.type === 'thinking' && String(block.content ?? '').trim() !== '') {
      items.push({ at: here, kind: 'thought', name: '', family: '', body: String(block.content), count: 0, failed: 0, open: 0, callId: '', event: String(block.event_id ?? '') });
    } else if (block?.type === 'tool_call') {
      const name = String(block.name ?? 'tool');
      const count = Math.max(1, Number(block.count ?? 1) || 1);
      at += count - 1;
      items.push({
        at: here, kind: 'call', name, family: familyOf(name), body: summarizeInput(block.input), count,
        failed: isFailure(block.status) ? count : 0, open: isOpen(block.status) ? count : 0,
        callId: count === 1 && block.tool_call_id ? String(block.tool_call_id) : '',
        event: count === 1 && block.tool_call_id ? String(block.tool_call_id) : '',
      });
    } else if (block?.type === 'tool_calls' && Array.isArray(block.tools)) {
      for (const tool of block.tools) {
        const name = String(tool?.name ?? 'tool');
        const count = Math.max(1, Number(tool?.count ?? 1) || 1);
        items.push({ at, kind: 'call', name, family: familyOf(name), body: '', count, failed: isFailure(tool?.status) ? 1 : 0, open: isOpen(tool?.status) ? 1 : 0, callId: '', event: '' });
        at += count;
      }
      continue;
    }
    at += 1;
  }
  return items;
}


/** What a tool call weighs in the core, in characters of text. */
export const CALL_CHARS = 40;
/** The most beds a core lays: past this, neighbouring turns share one, so the tray stays light. */
export const BEDS_MAX = 60;
const DEPTH_STEPS = [10, 20, 50, 100, 200, 500, 1000, 2000, 5000, 10000];

/** No bed is thinner than this share of the average one, so a one-line turn still shows among heavy ones. */
export const BED_FLOOR = 0.4;

/** One bed of the core: a turn, or (in a long conversation) a run of neighbouring turns. */
export interface Bed {
  key: string;
  first: number;
  last: number;
  weight: number;
  top: number;
  span: number;
  asked: number;
  thought: number;
  tools: number;
  toolsOn: boolean;
  calls: number;
  failed: number;
  tick: string;
  label: string;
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
    weight: Math.max(1, Math.round(Math.sqrt(all / CALL_CHARS) * 100) / 100), top: 0, span: 1,
    asked: share(w.asked, all), thought: share(w.thought, all), tools: share(w.tools, all),
    toolsOn: w.toolsOn > 0, calls: w.calls, failed: w.failed, tick, label,
  };
}

const bedWords = (w: Weights) =>
  [w.calls > 0 ? plural(w.calls, 'tool call', 'tool calls') : '', w.failed > 0 ? `${group(w.failed)} failed` : '', w.thought > 0 ? 'thought' : '']
    .filter(Boolean).join(', ');

/** How many turns share a bed, and every how many turns the depth is stamped, for a core of `n` turns. */
export function coreScale(n: number): { per: number; step: number } {
  const per = Math.max(1, Math.ceil(n / BEDS_MAX));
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
    const crossed = Math.floor(last / step) * step;
    const tick = crossed > 0 && crossed >= first && crossed <= last ? String(crossed) : '';
    const what = bedWords(sum);
    const name = first === last ? `Turn ${first}${whens[first] ? `, ${whens[first]}` : ''}` : `Turns ${first} to ${last}`;
    beds.push(bedOf(sum, first, last, tick, what ? `${name}: ${what}` : name));
  }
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

/**
 * What the head says of the matches: `match 3 of 7`, `7 matches` when it stands at none of them, `match` while
 * only the row's own passage is known, `nearest passage` for a meaning's; '' when there are none.
 */
export function matchSaid({ moments, all, near }: Sought, at: number): string {
  if (moments.length === 0) return '';
  if (near && moments.every((m) => m.kind === 'passage')) return 'nearest passage';
  if (!all) return 'match';
  return at < 0 ? plural(moments.length, 'match', 'matches') : `match ${group(at + 1)} of ${group(moments.length)}`;
}

/** How thick a match's tick is, as a share of the core. */
const TICK = 0.004;

/**
 * The ticks beside the core, painted as the core is (`coreArt`): one at the middle of every bed that holds a
 * match, however many there are, in one element.
 */
export function tickArt(beds: readonly Bed[], moments: readonly Moment[]): string[] {
  const turns = new Set(moments.map((m) => m.turn));
  const ticks: [number, number][] = [];
  for (const b of beds) {
    let hit = false;
    for (let t = b.first; t <= b.last && !hit; t++) hit = turns.has(t);
    if (hit) { const from = Math.min(1 - TICK, Math.max(0, b.top + (b.span - TICK) / 2)); ticks.push([from, from + TICK]); }
  }
  const layers: string[] = [], each = ART_STOPS / 2;
  for (let i = 0; i < ticks.length; i += each) {
    const stops: string[] = [];
    let at = 0;
    for (const [from, to] of ticks.slice(i, i + each)) {
      stops.push(`transparent ${at3(at)} ${at3(from)}`, `kept ${at3(from)} ${at3(to)}`);
      at = to;
    }
    stops.push(`transparent ${at3(at)} 100%`);
    layers.push(stops.join(', '));
  }
  return layers;
}

/** What a person pasted into a prompt, as Claude Code wraps it: the wrapper ends with the name it began with. */
const PASTED = /<pasted_content([^>]*)>([\s\S]*?)<\/pasted_content\1>/g;
/** Stand for a wrapper's two ends while the harness's own tags come off, so neither is read as the other's. */
const OPENS = '\uE000', ENDS = '\uE001';

/** A turn's prompt, told apart (`spokenIn`), and what was typed cut where something was pasted. */
export interface Asked extends Spoken { parts: { text: string; pasted: boolean }[] }
export function askedIn(turn: any): Asked {
  const prompt = typeof turn?.prompt === 'string' ? turn.prompt : '';
  const { typed, harness } = spokenIn(prompt.replace(PASTED, (_: string, _name: string, inside: string) => `${OPENS}${inside}${ENDS}`));
  const parts = typed.split(ENDS).flatMap((run) => {
    const [own, pasted = ''] = run.split(OPENS);
    return [{ text: own!, pasted: false }, { text: pasted, pasted: true }];
  });
  // One piece is as it was written; round a paste the blank lines go.
  if (parts.length === 2) return { typed, harness, parts: typed === '' ? [] : [parts[0]!] };
  const kept = parts.map((part) => ({ ...part, text: part.text.replace(/^(?:[ \t]*\n)+|\s+$/g, '') })).filter((part) => part.text !== '');
  return { typed: kept.map((part) => part.text).join('\n\n'), harness, parts: kept };
}

/** A command to the harness and nothing after it: nobody said anything to anyone. */
const COMMAND = /^\/[\w:-]+$/;
/**
 * How many turns at the start nobody said anything in: a harness's note, a bare command, and no answer. The last turn
 * is never one of them, so there is always a turn they come before.
 */
export function quietIn(asked: readonly Asked[], items: readonly (readonly Item[])[]): number {
  const spoke = items.findIndex((all, i) => all.length > 0 || (asked[i]!.typed !== '' && !COMMAND.test(asked[i]!.typed.trim())));
  return Math.max(0, spoke);
}

/** What a harness said that is longer than this is laid folded. */
const TOLD = { lines: 3, chars: CUT_LINE } as const;

interface Told { key: string; line: string; body: string; more: string; moment: string }
/** What a harness said, as the reader lays it: its first line, or a notice's own summary, for when it is folded; `more` is how much there is, '' when it is shown whole. */
function toldOf(body: string, key: string, moment: string): Told {
  const lines = body.split('\n').length, summary = body.match(/<summary>([\s\S]*?)<\/summary>/i)?.[1] ?? '';
  const more = lines > TOLD.lines ? `${lines} lines` : body.length > TOLD.chars ? `${compact(body.length)} characters` : '';
  return { key, line: cutLine(summary.trim() || body.trim().split('\n')[0]!) || 'no output', body, more, moment };
}

/** The tags on a conversation, those that come with its project last, the first of these with what it says before them. */
function wornBy(c: any): { name: string; said: string; given: boolean; lead: string }[] {
  const of = (list: unknown): string[] => (Array.isArray(list) ? list.map(String) : []);
  const given = of(c?.project_tags), tags = of(c?.tags), its = tags.filter((name) => given.includes(name));
  return [...tags.filter((name) => !given.includes(name)), ...its].map((name) => ({
    name, said: tagSaid(name), given: given.includes(name), lead: name === its[0] ? `from ${String(c?.project ?? '') || 'its project'}` : '',
  }));
}

/** That server and whose it says the copy is (`came_from`), as `siftd show` says it. */
function cameOf(c: any): string {
  const { server, device } = c?.came_from ?? {};
  return server ? `from ${server}, which says it is ${device}’s` : '';
}

/** Somebody has said which project it is in. Where that has no name here, this siftd gets some projects only, and is not to hear of that one. */
const isSaid = (c: any): boolean => c?.project_by === 'said' || c?.project_by === 'place';
/** Where a conversation is, as part of a sentence; `now` where that is new. */
export const placeSaid = (c: any, now = ''): string =>
  c?.project ? `in ${c.project}${now}` : isSaid(c) ? `in another project${now}, one that does not come here` : `in no project${now}`;

/** By what its project is known (`project_by`, src/siftd/index/projects.py), in words, and whether that is a guess. */
export function knownBy(c: any): { known: string; guess: boolean } {
  if (!c?.project && !isSaid(c)) return { known: 'In no project that siftd knows of.', guess: false };
  // The name goes before this, where there is one to say.
  const from = c.project_from ?? {}, where = c.project ? '' : `It is ${placeSaid(c)}. `;
  switch (c.project_by) {
    case 'said': return { known: `${where}Somebody said so${from.conversation ? ' of the conversation that sent it' : ''}.`, guess: false };
    case 'place': return { known: `${where}By a rule for ${from.folder ?? from.repository ?? 'its folder'}.`, guess: false };
    case 'repository': return { known: 'By the repository it ran in.', guess: false };
    case 'sender': return { known: 'A guess: the conversation that sent it is in it.', guess: true };
    case 'files': return { known: 'A guess: most of the files it touched are in it.', guess: true };
    case 'folder': return { known: 'A guess, by the folder it ran in.', guess: true };
    default: return { known: 'A guess: nothing here says so for certain.', guess: true };
  }
}

/**
 * The matches that are on the page. siftd reads a prompt as the log has it, tags and all, so a word can match in the
 * name of a tag (`stdout`), or in a command's message, and be nowhere in what the reader shows.
 */
export function inSight(sought: Sought, turns: readonly any[]): Sought {
  if (sought.words.length === 0) return sought;
  const hidden = (m: Moment): boolean => {
    const turn = m.kind === 'asked' || m.kind === 'passage' ? turns[m.turn] : undefined;
    if (!turn || String(turn.prompt_id ?? '') !== m.event) return false;
    const { typed, harness } = askedIn(turn);
    return typed !== turn.prompt && ![typed, ...harness].some((text) => found(text, sought.words).length > 0);
  };
  const moments = sought.moments.filter((m) => !hidden(m));
  if (moments.length === sought.moments.length) return sought;
  const best = moments.indexOf(sought.moments[sought.best]!);
  return { ...sought, moments, best: best >= 0 || moments.length === 0 ? best : 0 };
}

export function toTranscript(c: any, h: Helpers) {
  const show = parseShow(h.show);
  const sought: Sought = h.sought ?? { moments: [], words: [], best: -1, all: true, near: false };
  const now = sought.moments[h.at ?? -1];
  const matched = new Map(sought.moments.map((m) => [momentKey(m), m]));
  const momentOf = (event: string, kind: Moment['kind']): Moment | undefined =>
    (event === '' ? undefined : matched.get(`${event} ${kind}`) ?? (kind === 'asked' || kind === 'said' ? matched.get(`${event} passage`) : undefined));
  const lit = (m: Moment | undefined) => (m === undefined ? '' : m === now ? 'now' : 'on');
  const all: any[] = Array.isArray(c?.turns) ? c.turns : [];
  const allItems = all.map((t) => itemsOf(Array.isArray(t?.narrative) ? t.narrative : []));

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

  const asked = all.map(askedIn);
  const noted = (i: number): string[] => {
    const { typed, harness } = asked[i]!, injected = all[i]?.injected;
    if (typeof injected === 'string' && injected !== '') return [injected];
    return harness.some((text) => text !== '') || typed !== '' ? harness.filter((text) => text !== '') : harness.slice(0, 1);
  };
  const quiet = quietIn(asked, allItems);
  const inQuiet = asked.slice(0, quiet).flatMap(({ typed }, i) => (typed !== '' ? [typed.trim()] : noted(i).slice(0, 1).map((text) => toldOf(text, '', '').line)));
  const whens = all.map((t) => { const at = Date.parse(String(t?.timestamp ?? '')) || 0; return at ? clock(at, h.zone) : ''; });
  const weights = allItems.map((items, i) => weighTurn(asked[i]!.typed, items, show));
  const beds = coreOf(weights, whens);
  if (sought.moments.length > 0) {
    for (const b of beds) {
      const n = sought.moments.filter((m) => m.turn >= b.first && m.turn <= b.last).length;
      if (n > 0) b.label += `${b.label.includes(':') ? ', ' : ': '}${plural(n, 'match', 'matches')}`;
    }
  }

  const turns = all.slice(0, Math.max(0, h.shown)).map((turn, index) => {
    const items = allItems[index]!;
    const events: { key: string; kind: string; family: string; name: string; body: string; parts: Part[]; count: number; failed: number; open: number; callId: string; moment: string; matches: number; match: string; laid: boolean }[] = [];
    // What the layers hold back is one line, with a match cut out of it. A line opened by itself has what it holds laid
    // under it, from its first thing to the end of its run.
    let held: Item[] = [], laid = false;
    const lay = (it: Item, under = '') => events.push({ key: `${under}t${index}-${it.at}`, kind: it.kind, family: it.family, name: it.name, body: it.body, parts: it.kind === 'said' ? partsOf(it.body) : [], count: it.count, failed: it.failed, open: it.open, callId: it.callId, moment: lit(momentOf(it.event, it.kind)), matches: 0, match: '', laid: false });
    const flush = () => {
      if (held.length === 0) return;
      const f = foldSummary(held);
      const within = held.flatMap((it) => momentOf(it.event, it.kind) ?? []);
      events.push({ key: `t${index}-${held[0]!.at}`, kind: 'fold', family: '', name: '', body: f.body, parts: [], count: f.count, failed: f.failed, open: f.open, callId: '', moment: '', matches: within.length, match: within[0] ? momentKey(within[0]) : '', laid });
      if (laid) for (const it of held) lay(it, 'in-');
      held = [];
      laid = false;
    };
    for (const it of items) {
      const moment = momentOf(it.event, it.kind);
      const passes = it.kind === 'said' || (it.kind === 'thought' ? show.thought : callPasses(show, it.family, it.failed > 0)) || (moment !== undefined && moment === now && !laid);
      if (!passes) {
        if (!laid && show.lines.has(`t${index}-${it.at}`)) { flush(); laid = true; }
        held.push(it);
        continue;
      }
      flush();
      lay(it);
    }
    flush();

    // The prompt as a match: the words are marked in the part they are in.
    const { typed, parts } = asked[index]!, hit = lit(momentOf(String(turn?.prompt_id ?? ''), 'asked'));
    const holds = (text: string) => hit !== '' && sought.words.length > 0 && found(text, sought.words).length > 0;
    const said = noted(index);
    const marked = holds(typed) || said.some(holds);
    const typedLit = holds(typed) || (!marked && typed !== '') ? hit : '';
    const apart = parts.some((part) => holds(part.text));
    const told = said.map((text, k) => toldOf(text, `turn-${index}-told-${k}`, holds(text) || (!marked && typed === '' && k === 0) ? hit : ''));

    const w = weights[index]!;
    return {
      key: `turn-${index}`,
      n: group(index).padStart(2, '0'),
      when: whens[index]!,
      prompt: unlinkLocal(typed),
      pieces: parts.some((part) => part.pasted) ? parts.map((part, k) => ({ key: `turn-${index}-asked-${k}`, text: unlinkLocal(part.text), pasted: part.pasted, moment: (apart ? holds(part.text) : k === 0) ? typedLit : '' })) : [],
      told,
      moment: typedLit,
      events,
      plug: bedOf(w, index, index, '', ''),
      calls: w.calls,
      failed: w.failed,
    };
  });

  const path = String(c?.workspace ?? '');
  return {
    id: String(c?.id ?? ''),
    title: h.title,
    workspace: String(c?.project ?? ''),
    path,
    folder: c?.project ? '' : folderSaid(path),
    model: String(c?.model ?? 'unknown'),
    via: h.via,
    viaName: h.viaName,
    by: h.by,
    ore: h.ore,
    started: longWhen(Date.parse(String(c?.started_at ?? '')) || 0, h.zone),
    tokens: compact(Number(c?.total_tokens ?? 0)),
    cost: typeof c?.cost === 'number' ? dollars(c.cost) : '',
    ...knownBy(c),
    came: cameOf(c),
    tags: wornBy(c),
    turns,
    quiet,
    quietSaid: cutLine([...new Set(inQuiet)].join(' · ')),
    layers,
    fails: allItems.flatMap((items, i) => (items.some((it) => it.kind === 'call' && it.failed > 0) ? [i] : [])),
    total: all.length,
    beds,
    perBed: coreScale(all.length).per,
    art: coreArt(beds, show.thought),
    resume: typeof c?.resume === 'string' ? c.resume : '',
    matches: sought.moments.map((m) => ({ key: momentKey(m), turn: m.turn, call: m.kind === 'call' ? m.event : '' })),
    matchAt: now ? h.at! : -1,
    matchSaid: matchSaid(sought, now ? h.at! : -1),
    matchWords: sought.words.length === 0 ? '' : JSON.stringify(sought.words),
    ticks: tickArt(beds, sought.moments),
    unanswered: turns.flatMap((t) => t.events.filter((e) => e.open > 0 && e.callId !== '').map((e) => e.callId)),
  };
}
