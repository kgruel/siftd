/**
 * How both stand-ins search, as siftd does: a word whole or (starred) as a prefix, a phrase in quotes, every term
 * in one prompt or reply. They have no stemmer, so `migrations` does not find `migration` here.
 */

/** A thing said or done in a conversation, in reading order. */
export interface Place { event: string; turn: number; kind: 'prompt' | 'response' | 'thinking' | 'tool_call'; text: string }
export interface Term { words: string[]; prefix: boolean }

const WORD = /[\p{L}\p{N}]+/gu;

export function termsOf(query: string): Term[] {
  return [...query.matchAll(/"([^"]*)"(\*)?|(\S+)/g)]
    .map((m) => ({ words: (m[1] ?? m[3] ?? '').toLowerCase().match(WORD) ?? [], prefix: m[2] === '*' }))
    .filter((t) => t.words.length > 0);
}

/** Where the terms are in a text, `[start, end)` in order; null when one of them is nowhere in it. */
export function spansOf(text: string, terms: readonly Term[]): [number, number][] | null {
  const tokens = [...text.matchAll(WORD)].map((m) => ({ at: m.index, end: m.index + m[0].length, word: m[0].toLowerCase() }));
  const spans: [number, number][] = [];
  for (const { words, prefix } of terms) {
    const last = words.length - 1, before = spans.length;
    tokens.forEach((token, i) => {
      if (words.every((w, k) => (prefix && k === last ? tokens[i + k]?.word.startsWith(w) : tokens[i + k]?.word === w))) spans.push([token.at, tokens[i + last]!.end]);
    });
    if (spans.length === before) return null;
  }
  return spans.sort((a, b) => a[0] - b[0]);
}

/** Every place in a conversation that can hold a word, from the turns its detail route answers with everything asked for. */
export function placesOf(turns: readonly any[]): Place[] {
  return turns.flatMap((turn, t) => [
    ...(turn.prompt ? [{ event: String(turn.prompt_id), turn: t, kind: 'prompt' as const, text: String(turn.prompt) }] : []),
    ...(turn.narrative as any[]).map((b) => (b.type === 'tool_call'
      ? { event: String(b.tool_call_id), turn: t, kind: 'tool_call' as const, text: `${b.input}\n${b.result}` }
      : { event: String(b.event_id), turn: t, kind: b.type === 'thinking' ? 'thinking' as const : 'response' as const, text: String(b.content) })),
  ]);
}

/** The prompt or reply with the most of the words, the words marked in it. */
export function passageOf(places: readonly Place[], terms: readonly Term[]) {
  let best: { place: Place; spans: [number, number][] } | null = null;
  for (const place of places) {
    if (place.kind !== 'prompt' && place.kind !== 'response') continue;
    const spans = spansOf(place.text, terms);
    if (spans && spans.length > (best?.spans.length ?? 0)) best = { place, spans };
  }
  if (!best) return null;
  let text = '', at = 0;
  for (const [from, to] of best.spans) { if (from < at) continue; text += `${best.place.text.slice(at, from)}>>>${best.place.text.slice(from, to)}<<<`; at = to; }
  return { best_excerpt: text + best.place.text.slice(at), event_id: best.place.event, turn: best.place.turn };
}

/** The answer of `view=passages` and `view=hits` for the conversations `ids` names. */
export function lookInside(view: string, ids: readonly string[], q: string, places: (id: string) => Place[]) {
  const terms = termsOf(q), words = new Set<string>();
  const results = terms.length === 0 ? [] : view === 'passages'
    ? ids.flatMap((id) => { const p = passageOf(places(id), terms); return p ? [{ conversation_id: id, ...p }] : []; })
    : places(ids[0]!).flatMap((p, ordinal) => {
      const spans = spansOf(p.text, terms);
      spans?.forEach(([from, to]) => words.add(p.text.slice(from, to).toLowerCase()));
      return spans ? [{ conversation_id: ids[0], event_id: p.event, turn_index: p.turn, kind: p.kind, ordinal }] : [];
    });
  return { mode: 'fts', view, result_count: results.length, results, ...(view === 'hits' ? { words: [...words].sort() } : {}) };
}

const RESUMES: Record<string, string> = { claude_code: 'claude --resume', codex_cli: 'codex resume', antigravity_cli: 'agy --conversation', opencode: 'opencode --session', pi_agent: 'pi --session' };

/** `resume` as the detail route sends it: none for a sub-agent or a harness siftd does not know the command of. */
export const resumeOf = (c: { id: string; harness: string; workspace: string }, subagent: boolean) =>
  (subagent || !RESUMES[c.harness] ? {} : { resume: `cd ${c.workspace} && ${RESUMES[c.harness]} ${c.id}` });
