import type { Result, Sources } from '../app.contract.d.ts';
import { findConversation, type Conversation } from './corpus';
import { getJson } from './http';
import { projectSaid } from './columns';
import { shortWhen } from './format';
import { harnessKey } from './table';
import { latestAtlas, loadAtlas } from './atlas/data';

type RelatedView = Result<'related'>;

const NONE: RelatedView = { status: 'none', related: [], x: -1, y: -1, wsW: 0 };
const list = (v: unknown): any[] => (Array.isArray(v) ? v : []);

export interface Neighbour { id: string; score: number; kin: string }

/** The route's answer: its status and its neighbours, best first. */
export function neighboursOf(body: any): { status: string; related: Neighbour[] } {
  return {
    status: typeof body?.status === 'string' ? body.status : 'ready',
    related: list(body?.related)
      .map((r) => ({ id: String(r?.id ?? ''), score: typeof r?.score === 'number' && Number.isFinite(r.score) ? r.score : 0, kin: typeof r?.kin === 'string' ? r.kin : '' }))
      .filter((r) => r.id !== ''),
  };
}

const asked = new Map<string, Promise<{ status: string; related: Neighbour[] }>>();

export const related: Sources['related'] = async ([id, zone, wide, epoch]) => {
  // Only a wide window has the atlas to go to.
  const sheet = !wide ? Promise.resolve([-1, -1]) : loadAtlas().then(() => { const a = latestAtlas(), k = a.index.get(id); return k === undefined ? [-1, -1] : [a.x[k]!, a.y[k]!]; }, () => [-1, -1]);
  let p = asked.get(id);
  if (!p) {
    p = getJson<any>(`/api/v1/conversations/${encodeURIComponent(id)}/related?n=12`).then(neighboursOf);
    asked.set(id, p);
  }
  let answer: { status: string; related: Neighbour[] };
  try { answer = await p; } catch (e) {
    if (!(e instanceof Error && / 404 /.test(e.message))) asked.delete(id);
    const [x, y] = await sheet;
    return { ...NONE, x: x!, y: y! };
  }
  const rows: RelatedView['related'] = [];
  for (const r of answer.related) {
    const c = await findConversation(r.id).catch(() => undefined);
    if (!c) continue;
    rows.push({ id: r.id, score: r.score, kin: r.kin, workspace: projectSaid(c.name), title: relatedTitle(c), when: shortWhen(c.at, epoch, zone), via: harnessKey(c.harness), by: c.vendor, ore: c.ore });
  }
  const [x, y] = await sheet;
  return { status: answer.status, related: rows, x: x!, y: y!, wsW: workspaceW(rows.map((r) => r.workspace)) };
};

/** What a RELATED row calls its conversation (X23): nothing when that is only its project, which stands in its own
 *  column beside it. */
export const relatedTitle = (c: Pick<Conversation, 'title' | 'agent' | 'name'>): string => ((c.title || c.agent) === c.name ? '' : c.title || c.agent);

/** RELATED's workspace column (X13): as wide as the longest workspace shown, in Martian Mono 11 (parts.contract
 *  `monoW`: 0.65 em a letter, whole px) and a pixel for rounding, so none is cut; 0 with no rows. */
export function workspaceW(names: string[]): number {
  return names.reduce((w, s) => Math.max(w, Math.ceil(s.length * 0.65 * 11) + 1), 0);
}
