// The bore's papers: a conversation's nearest neighbours by meaning (`/api/v1/conversations/{id}/related`),
// ids and scores from the server and everything else from the corpus the sieve already holds. Asked once a
// conversation and kept; a server without the route (404) or one that fails answers `none`.
import type { Result, Sources } from '../app.contract.d.ts';
import { findConversation, getJson, type Conversation } from './corpus';
import { shortWhen } from './format';
import { isPreamble } from './opening';
import { harnessKey } from './table';
import { loadAtlas } from './atlas/data';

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

export const related: Sources['related'] = async ([id, offset, epoch]) => {
  // Where this bore lies on the sheet, for the ATLAS key (the atlas is loaded once a page; asked beside the neighbours).
  const sheet = loadAtlas().then((a) => { const k = a.index.get(id); return k === undefined ? [-1, -1] : [a.x[k]!, a.y[k]!]; }, () => [-1, -1]);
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
    // A neighbour the sieve does not hold (another owner's, say) is left out: there is no row to show.
    const c = await findConversation(r.id).catch(() => undefined);
    if (!c) continue;
    rows.push({ id: r.id, score: r.score, kin: r.kin, workspace: c.name, title: relatedTitle(c), when: shortWhen(c.at, epoch, offset), via: harnessKey(c.harness), by: c.vendor, ore: c.ore });
  }
  const [x, y] = await sheet;
  return { status: answer.status, related: rows, x: x!, y: y!, wsW: workspaceW(rows.map((r) => r.workspace)) };
};

/** A RELATED row's title (X23): what the person asked, unless the opening is a harness's preamble (lib/opening.ts, one
 *  list for the whole app); then the task its parent gave an agent; then nothing. Never the workspace, which stands in
 *  its own column beside it. */
export function relatedTitle(c: Pick<Conversation, 'opening' | 'agentNote' | 'name'>): string {
  // The list names a tag bare (`<teammate-message>`); the archive's carries attributes (`<teammate-message
  // teammate_id="team-lead" …>`), so a leading tag is read without them.
  const head = c.opening.trimStart().replace(/^<([a-z][\w-]*)\s[^>]*>/i, '<$1>');
  const said = c.opening !== '' && !isPreamble(head) ? c.opening : c.agentNote.trim();
  return said === c.name ? '' : said;
}

/** RELATED's workspace column (X13): as wide as the longest workspace shown, in Martian Mono 11 (parts.contract
 *  `monoW`: 0.65 em a letter, whole px) and a pixel for rounding, so none is cut; 0 with no rows. */
export function workspaceW(names: string[]): number {
  return names.reduce((w, s) => Math.max(w, Math.ceil(s.length * 0.65 * 11) + 1), 0);
}
