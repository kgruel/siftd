// The bore's papers: the files a conversation touched (`/api/v1/conversations/{id}/files`), how, at which
// turns, and the other conversations that touched some of the same. Asked once a conversation and kept; a
// server without the route (404) or one that fails answers `none`, and a failure is asked again next time.
import type { Result, Sources } from '../app.contract.d.ts';
import { getJson } from './corpus';

type FilesView = Result<'files'>;

const NONE: FilesView = { status: 'none', files: [], shared: [], recorded: true, note: '' };
const whole = (v: unknown): number => (typeof v === 'number' && Number.isFinite(v) && v >= 0 ? Math.trunc(v) : 0);
const list = (v: unknown): any[] => (Array.isArray(v) ? v : []);

/** The route's answer, field by field. `others` counts the shared conversations that name the path (the wire lists at most five paths each). */
export function filesOf(body: any): FilesView {
  const shared = list(body?.shared).map((s) => ({
    id: String(s?.id ?? ''),
    files: whole(s?.files),
    paths: list(s?.paths).map(String),
    last: typeof s?.last_at === 'string' ? s.last_at : '',
  })).filter((s) => s.id !== '');
  const files = list(body?.files).map((f) => {
    const path = String(f?.path ?? '');
    return {
      path,
      basename: typeof f?.basename === 'string' && f.basename !== '' ? f.basename : path.split('/').filter(Boolean).pop() ?? path,
      reads: whole(f?.ops?.r),
      edits: whole(f?.ops?.e),
      writes: whole(f?.ops?.w),
      turns: list(f?.turns).filter((t) => typeof t === 'number' && Number.isFinite(t)).map((t) => Math.trunc(t)),
      others: shared.filter((s) => s.paths.includes(path)).length,
    };
  }).filter((f) => f.path !== '');
  const coverage = body?.coverage ?? {};
  return { status: 'ready', files, shared, recorded: coverage.recorded !== false, note: typeof coverage.note === 'string' ? coverage.note : '' };
}

const asked = new Map<string, Promise<FilesView>>();

export const files: Sources['files'] = async ([id]) => {
  let p = asked.get(id);
  if (!p) {
    p = getJson<any>(`/api/v1/conversations/${encodeURIComponent(id)}/files`).then(filesOf);
    asked.set(id, p);
  }
  try { return await p; } catch (e) {
    if (!(e instanceof Error && / 404 /.test(e.message))) asked.delete(id);
    return NONE;
  }
};
