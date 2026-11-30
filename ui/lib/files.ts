// The bore's papers: the files a conversation touched (`/api/v1/conversations/{id}/files`), how, at which
// turns, and the other conversations that touched some of the same. Asked once a conversation and kept; a
// server without the route (404) or one that fails answers `none`, and a failure is asked again next time.
import type { Result, Sources } from '../app.contract.d.ts';
import { getJson } from './corpus';
import { conversationBase } from './reader';

type FilesView = Result<'files'>;

const NONE: FilesView = { status: 'none', files: [], shared: [], sharing: '', recorded: true, note: '' };

/** The most other conversations the wire lists (it caps `shared` here): at the cap the count is a floor, `50+`. */
export const SHARED_CAP = 50;

/**
 * Each file's name as a row says it: its basename, or, where another file in the paper has the same basename, the
 * nearest directory up its path where the two differ, then the basename (`docs/worker.sql`, `src/worker.sql`).
 */
export function labelsOf(paths: string[]): string[] {
  const parts = paths.map((p) => p.split('/').filter(Boolean));
  return parts.map((ps, i) => {
    const base = ps[ps.length - 1] ?? paths[i]!;
    const twins = parts.filter((qs, j) => j !== i && qs[qs.length - 1] === base);
    if (twins.length === 0) return base;
    for (let up = 2; up <= ps.length; up += 1) {
      const dir = ps[ps.length - up]!;
      if (twins.every((qs) => qs[qs.length - up] !== dir)) return `${dir}/${base}`;
    }
    return paths[i]!;
  });
}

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
  const raw = list(body?.files).filter((f) => String(f?.path ?? '') !== '');
  const labels = labelsOf(raw.map((f) => String(f.path)));
  const files = raw.map((f, i) => {
    const path = String(f?.path ?? '');
    const turns = list(f?.turns).filter((t) => typeof t === 'number' && Number.isFinite(t)).map((t) => Math.trunc(t));
    return {
      path,
      basename: typeof f?.basename === 'string' && f.basename !== '' ? f.basename : path.split('/').filter(Boolean).pop() ?? path,
      label: labels[i]!,
      reads: whole(f?.ops?.r),
      edits: whole(f?.ops?.e),
      writes: whole(f?.ops?.w),
      turns,
      others: shared.filter((s) => s.paths.includes(path)).length,
      strip: stripOf(turns, Math.max(total, 1 + Math.max(-1, ...turns))),
    };
  });
  const coverage = body?.coverage ?? {};
  const sharing = typeof body?.shared_status === 'string' ? body.shared_status : '';
  return { status: 'ready', files, shared, sharing, recorded: coverage.recorded !== false, note: typeof coverage.note === 'string' ? coverage.note : '' };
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
  try {
    const v = await p;
    // While the server is still building its index of who else touched what, ask again next time.
    if (v.sharing === 'building') asked.delete(id);
    return v;
  } catch (e) {
    if (!(e instanceof Error && / 404 /.test(e.message))) asked.delete(id);
    return NONE;
  }
};
