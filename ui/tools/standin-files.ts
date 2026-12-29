/**
 * How both stand-ins answer who touched a file, as siftd does: a name means the paths that end in it, in whole
 * segments and whatever the case; a trailing `/` a folder; `*` part of the last segment.
 */
import type { FileTouch } from './standin-detail.ts';

export interface Toucher { id: string; touches: FileTouch[] }

export function means(name: string, path: string): boolean {
  const said = name.toLowerCase().split('/').filter(Boolean), have = path.toLowerCase().split('/').filter(Boolean);
  if (name.endsWith('/')) return have.some((_, i) => i + said.length < have.length && said.every((s, k) => have[i + k] === s));
  const last = said.pop()!, base = have.pop()!;
  const star = new RegExp(`^${last.split('*').map((x) => x.replace(/[.+?^${}()|[\]\\]/g, '\\$&')).join('.*')}$`);
  return said.length <= have.length && said.every((s, k) => have[have.length - said.length + k] === s) && star.test(base);
}

/** The touches a query's `file` or `wrote` is about; all of them when it names neither. */
export function asked(q: URLSearchParams, touches: readonly FileTouch[]): FileTouch[] {
  const wrote = q.get('wrote'), name = wrote ?? q.get('file');
  if (!name) return [...touches];
  const changed = new Set(touches.filter((t) => t.op !== 'r').map((t) => t.path));
  return touches.filter((t) => means(name, t.path) && (wrote === null || changed.has(t.path)));
}

/** `touched`, as the list route says it of one conversation. */
export function touchedOf(touches: readonly FileTouch[]) {
  const paths = [...new Set(touches.map((t) => t.path))], n = (op: string) => touches.filter((t) => t.op === op).length;
  return { r: n('r'), e: n('e'), w: n('w'), files: paths.length, ...(paths.length === 1 ? { path: paths[0] } : {}) };
}

/** `view=files` and `view=wrote`: the names that hold what was typed, those that begin with it first and then the most touched, each with its conversations. */
export function namesLike(view: string, q: string, n: number, every: Iterable<Toucher>) {
  const parts = q.toLowerCase().split('/').filter(Boolean), last = q.endsWith('/') ? '' : parts.pop() ?? '';
  const by = new Map<string, { base: string; ids: Set<string> }>();
  for (const { id, touches } of every) for (const t of touches) {
    const base = t.path.split('/').pop()!, low = base.toLowerCase();
    if ((view === 'wrote' && t.op === 'r') || !low.includes(last) || !means([...parts, base].join('/'), t.path)) continue;
    const kept = by.get(low) ?? by.set(low, { base, ids: new Set() }).get(low)!;
    kept.ids.add(id);
    if (base < kept.base) kept.base = base;
  }
  const begins = (low: string) => Number(low.startsWith(last));
  const results = [...by].sort((a, b) => begins(b[0]) - begins(a[0]) || b[1].ids.size - a[1].ids.size || (a[0] < b[0] ? -1 : 1))
    .slice(0, n).map(([, { base, ids }]) => ({ name: [...parts, base].join('/'), ids: [...ids].sort() }));
  return { mode: 'fts', view, result_count: results.length, results };
}

/** The list route's part in it: the conversations `file`, `wrote` and `files_recorded` let through, and `fields=id,touched`; null when the query names none of them. */
export function filesFilter(q: URLSearchParams, touchesOf: (id: string) => readonly FileTouch[], recorded: (id: string) => boolean) {
  if (!q.get('file') && !q.get('wrote') && !q.has('files_recorded')) return null;
  const named = q.get('file') || q.get('wrote');
  return {
    keeps: (id: string) => (!named || asked(q, touchesOf(id)).length > 0) && (!q.has('files_recorded') || String(recorded(id)) === q.get('files_recorded')),
    row: (id: string) => ({ id, ...(named ? { touched: touchedOf(asked(q, touchesOf(id))) } : {}) }),
  };
}
