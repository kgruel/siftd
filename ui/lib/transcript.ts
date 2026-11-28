// A conversation as its own sieve. Its grains are the things that happened:
// what was asked, what was said, what was thought, each tool call. Prompts and
// replies always pass; the rest passes only when its layer is on, and a run of
// what is held back is folded to one line. Pure: no fetch, no clock.
import { compact, dollars, longWhen, clock } from './format';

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

/** One line of what a call was given: its command, path, pattern, query... */
export function summarizeInput(input: unknown): string {
  if (input == null || input === '') return '';
  let value: unknown = input;
  if (typeof input === 'string') {
    try { value = JSON.parse(input); } catch { return oneLine(input).slice(0, CUT_LINE); }
  }
  if (value === null || typeof value !== 'object' || Array.isArray(value)) return oneLine(String(typeof input === 'string' ? input : JSON.stringify(value))).slice(0, CUT_LINE);
  const obj = value as Record<string, unknown>;
  for (const key of ['command', 'file_path', 'path', 'pattern', 'query', 'url', 'description', 'prompt']) {
    const v = obj[key];
    const text = typeof v === 'string' ? v : Array.isArray(v) ? v.map(String).join(' ') : typeof v === 'number' ? String(v) : '';
    if (oneLine(text) === '') continue;
    const line = oneLine(text);
    return line.length > CUT_LINE ? `${line.slice(0, CUT_LINE - 1)}…` : line;
  }
  return '';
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

function itemsOf(narrative: any[]): Item[] {
  const items: Item[] = [];
  narrative.forEach((block, index) => {
    if (block?.type === 'text' && String(block.content ?? '').trim() !== '') {
      items.push({ index, kind: 'said', name: '', family: '', body: String(block.content), count: 0, failed: 0, callId: '' });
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
    const height = (n: number) => Math.max(2, Math.min(28, Math.round(4 * Math.sqrt(n))));
    const strata: { family: string; h: number; on: boolean }[] = FAMILIES.filter((f) => per.has(f)).map((f) => ({
      family: f,
      h: height(per.get(f)!.n),
      on: show.calls || show.families.has(f) || (show.failed && per.get(f)!.failed > 0),
    }));
    if (thoughts > 0) strata.push({ family: 'thought', h: height(thoughts), on: show.thought });

    const at = Date.parse(String(turn?.timestamp ?? '')) || 0;
    return {
      key: `turn-${index}`,
      n: String(index + 1).padStart(2, '0'),
      when: at ? clock(at, h.offset) : '',
      prompt: typeof turn?.prompt === 'string' ? turn.prompt : '',
      events,
      strata,
      weight: Math.max(1, Math.round(Math.sqrt(weightChars / 40))),
      calls,
      failed,
    };
  });

  const path = String(c?.workspace ?? '');
  const firstPrompt = all.map((t) => (typeof t?.prompt === 'string' ? t.prompt : '')).find((p) => p.trim() !== '');
  const firstLine = firstPrompt?.split('\n').map((l: string) => l.trim()).find(Boolean) ?? '';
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
