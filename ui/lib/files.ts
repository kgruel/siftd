// The bore's papers: the files a conversation touched (`/api/v1/conversations/{id}/files`), how, at which
// turns, and the other conversations that touched some of the same. Asked once a conversation and kept; a
// server without the route (404) or one that fails answers `none`, and a failure is asked again next time.
import type { Result, Sources } from '../app.contract.d.ts';
import { getJson } from './corpus';
import { conversationBase } from './reader';

type FilesView = Result<'files'>;

const NONE: FilesView = { status: 'none', files: [], shared: [], recorded: true, note: '' };

/** A file's depth strip in a 160 by 24 drawing: a tick at each turn that touched it, depth running right over `total` turns. */
export function stripOf(turns: number[], total: number): string {
  return turns.map((t) => `M${Math.floor(((t + 0.5) / Math.max(1, total)) * 159) + 0.5} 6V18`).join('');
}
const whole = (v: unknown): number => (typeof v === 'number' && Number.isFinite(v) && v >= 0 ? Math.trunc(v) : 0);
const list = (v: unknown): any[] => (Array.isArray(v) ? v : []);

/** The route's answer, field by field. `others` counts the shared conversations that name the path (the wire lists at most five paths each). */
export function filesOf(body: any, total = 0): FilesView {
  const shared = list(body?.shared).map((s) => ({
    id: String(s?.id ?? ''),
    files: whole(s?.files),
    paths: list(s?.paths).map(String),
    last: typeof s?.last_at === 'string' ? s.last_at : '',
  })).filter((s) => s.id !== '');
  const files = list(body?.files).map((f) => {
    const path = String(f?.path ?? '');
    const turns = list(f?.turns).filter((t) => typeof t === 'number' && Number.isFinite(t)).map((t) => Math.trunc(t));
    return {
      path,
      basename: typeof f?.basename === 'string' && f.basename !== '' ? f.basename : path.split('/').filter(Boolean).pop() ?? path,
      reads: whole(f?.ops?.r),
      edits: whole(f?.ops?.e),
      writes: whole(f?.ops?.w),
      turns,
      others: shared.filter((s) => s.paths.includes(path)).length,
      strip: stripOf(turns, Math.max(total, 1 + Math.max(-1, ...turns))),
    };
  }).filter((f) => f.path !== '');
  const coverage = body?.coverage ?? {};
  return { status: 'ready', files, shared, recorded: coverage.recorded !== false, note: typeof coverage.note === 'string' ? coverage.note : '' };
}

const asked = new Map<string, Promise<FilesView>>();

export const files: Sources['files'] = async ([id]) => {
  let p = asked.get(id);
  if (!p) {
    // The strip's depth is the conversation's turns (the Reader's own base fetch, already asked).
    const total = conversationBase(id).then((c) => (Array.isArray(c?.turns) ? c.turns.length : 0), () => 0);
    p = Promise.all([getJson<any>(`/api/v1/conversations/${encodeURIComponent(id)}/files`), total]).then(([body, n]) => filesOf(body, n));
    asked.set(id, p);
  }
  try { return await p; } catch (e) {
    if (!(e instanceof Error && / 404 /.test(e.message))) asked.delete(id);
    return NONE;
  }
};
