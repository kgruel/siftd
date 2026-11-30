// The X-Ray's log: one row a turn of what the server measured (`turn_metrics`, on the Reader's own base
// fetch with `?visible=metrics`: lib/reader.ts `conversationBase`), so latching XRAY asks the server
// nothing more. A server from before the metrics sends none: the log then says `none` and its tracks `–`.
// A number nobody measured is -1 here and `–` on the page, never 0.
import type { Result, Sources } from '../app.contract.d.ts';
import { conversationBase } from './reader';

type XRayView = Result<'xray'>;
type TurnMetric = XRayView['rows'][number];

const NONE: XRayView = { status: 'none', costBasis: '', rows: [] };

const measured = (v: unknown): number => (typeof v === 'number' && Number.isFinite(v) && v >= 0 ? v : -1);
const count = (v: unknown): number => (typeof v === 'number' && Number.isFinite(v) && v >= 0 ? Math.trunc(v) : 0);

/** One row of `turn_metrics.rows`, field by field. */
export function metricOf(r: any): TurnMetric {
  const tags = r?.tool_tags !== null && typeof r?.tool_tags === 'object' && !Array.isArray(r.tool_tags) ? Object.entries(r.tool_tags as Record<string, unknown>) : [];
  return {
    turn: typeof r?.turn === 'number' ? Math.trunc(r.turn) : -1,
    at: Date.parse(String(r?.started_at ?? '')) || 0,
    duration: measured(r?.duration_ms),
    context: measured(r?.context_tokens),
    cost: measured(r?.cost),
    cumulative: measured(r?.cumulative_cost),
    responses: count(r?.responses),
    calls: count(r?.tool_calls),
    errors: count(r?.tool_errors),
    models: Array.isArray(r?.models) ? r.models.map(String) : [],
    tags: tags
      .filter(([, n]) => typeof n === 'number' && n > 0)
      .sort((a, b) => (b[1] as number) - (a[1] as number) || (a[0] < b[0] ? -1 : 1))
      .map(([name, n]) => ({ name, calls: n as number })),
  };
}

/** A conversation as the base fetch brought it: its log, or `none`. */
export function xrayOf(conv: any): XRayView {
  const m = conv?.turn_metrics;
  if (m === null || typeof m !== 'object' || !Array.isArray(m.rows)) return NONE;
  return { status: 'ready', costBasis: typeof m.cost_basis === 'string' ? m.cost_basis : '', rows: m.rows.map(metricOf) };
}

export const xray: Sources['xray'] = async ([id]) => {
  try { return xrayOf(await conversationBase(id)); } catch { return NONE; }
};
