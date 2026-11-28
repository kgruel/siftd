// A conversation as the reader shows it: each turn is what was asked, then the
// reply as prose with its runs of tool calls folded to one line apiece.
import { compact, dollars, longWhen, clock } from './format';

interface Helpers { epoch: number; offset: number; baseName: (path: string) => string; oreOf: (model: string) => string }

function foldTools(run: { name: string; count: number; failed: boolean }[]): { body: string; count: number; failed: number } {
  const byName = new Map<string, number>();
  let count = 0, failed = 0;
  for (const call of run) {
    byName.set(call.name, (byName.get(call.name) ?? 0) + call.count);
    count += call.count;
    if (call.failed) failed += call.count;
  }
  const body = [...byName].map(([name, n]) => (n > 1 ? `${name} ×${n}` : name)).join(' · ');
  return { body, count, failed };
}

export function toTranscript(c: any, h: Helpers) {
  const turns = (Array.isArray(c?.turns) ? c.turns : []).map((turn: any, index: number) => {
    const blocks: { key: string; kind: string; body: string; count: number; failed: number }[] = [];
    let run: { name: string; count: number; failed: boolean }[] = [];
    let tools = 0;
    const flush = () => {
      if (run.length === 0) return;
      const folded = foldTools(run);
      blocks.push({ key: `t${index}-${blocks.length}`, kind: 'tools', ...folded });
      tools += folded.count;
      run = [];
    };
    for (const item of Array.isArray(turn.narrative) ? turn.narrative : []) {
      if (item?.type === 'tool_call') {
        run.push({ name: String(item.name ?? 'tool'), count: Number(item.count ?? 1), failed: item.status != null && item.status !== 'success' });
      } else if (item?.type === 'text' && String(item.content ?? '').trim() !== '') {
        flush();
        blocks.push({ key: `t${index}-${blocks.length}`, kind: 'text', body: String(item.content), count: 0, failed: 0 });
      }
    }
    flush();
    const at = Date.parse(String(turn.timestamp ?? '')) || 0;
    return {
      key: `turn-${index}`,
      n: String(index + 1).padStart(2, '0'),
      when: at ? clock(at, h.offset) : '',
      prompt: typeof turn.prompt === 'string' ? turn.prompt : '',
      blocks,
      tools: `${tools}`,
      // How much of the core this turn takes: its reply's length, gently compressed.
      weight: Math.max(1, Math.round(Math.sqrt(blocks.reduce((n, b) => n + (b.kind === 'tools' ? b.count * 40 : b.body.length), 0) / 40))),
    };
  });
  const model = String(c?.model ?? 'unknown');
  return {
    id: String(c?.id ?? ''),
    workspace: h.baseName(String(c?.workspace ?? '')),
    path: String(c?.workspace ?? ''),
    model,
    ore: h.oreOf(model),
    started: longWhen(Date.parse(String(c?.started_at ?? '')) || 0, h.offset),
    tokens: compact(Number(c?.total_tokens ?? 0)),
    cost: typeof c?.cost === 'number' ? dollars(c.cost) : '',
    tags: Array.isArray(c?.tags) ? c.tags.map(String) : [],
    turns,
  };
}
