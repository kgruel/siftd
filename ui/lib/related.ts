// The bore's papers: a conversation's nearest neighbours by meaning (`/api/v1/conversations/{id}/related`),
// ids and scores from the server and everything else from the corpus the sieve already holds. Asked once a
// conversation and kept; a server without the route (404) or one that fails answers `none`.
import type { Result, Sources } from '../app.contract.d.ts';
import { findConversation, getJson } from './corpus';
import { shortWhen } from './format';
import { harnessKey } from './table';

type RelatedView = Result<'related'>;

const NONE: RelatedView = { status: 'none', related: [] };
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

export const related: Sources['related'] = async ([id, offset, epoch]) => {
  let p = asked.get(id);
  if (!p) {
    p = getJson<any>(`/api/v1/conversations/${encodeURIComponent(id)}/related?n=12`).then(neighboursOf);
    asked.set(id, p);
  }
  let answer: { status: string; related: Neighbour[] };
  try { answer = await p; } catch (e) {
    if (!(e instanceof Error && / 404 /.test(e.message))) asked.delete(id);
    return NONE;
  }
  const rows: RelatedView['related'] = [];
  for (const r of answer.related) {
    // A neighbour the sieve does not hold (another owner's, say) is left out: there is no row to show.
    const c = await findConversation(r.id).catch(() => undefined);
    if (!c) continue;
    rows.push({ id: r.id, score: r.score, kin: r.kin, title: c.opening !== '' ? c.opening : c.name, when: shortWhen(c.at, epoch, offset), via: harnessKey(c.harness), by: c.vendor, ore: c.ore });
  }
  return { status: answer.status, related: rows };
};
