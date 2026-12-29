import type { Result, Sources } from '../../app.contract.d.ts';
import { group, plural } from '../format';
import { targetsFor } from '../field/store';
import { parseFilter } from '../filter';
import { latestAtlas } from './data';
import { NO_DAYS, countIn, daysIn, daysOf, daysToken, dragged, gripAt, headNow, keyed, laneOf, playFrom, pressed, some, standingDays, type Days } from './time';

const NOTHING: Result<'atlasTime'> = { ready: false, first: 0, last: -1, from: 0, to: -1, token: '', said: '', count: 0, standing: '', time: -1, whole: false, grip: 'new', tap: '', done: false, playFrom: 0, playTo: -1, fills: true };

/** A span in words, as its filter's plate has it (`1 Oct – 14 Oct 2026`). */
export const saidOf = (d: Days): string => { const spec = parseFilter(daysToken(d)); return some(d) && spec.kind === 'on' ? spec.value : ''; };

/**
 * `hand` says what moves the span from `from`..`to`: 'hand' (a drag, from `x0` to `x`), 'play', a key's name, or '' for
 * nothing: then the span is the one in the draft, else the one that stands.
 */
export const atlasTime: Sources['atlasTime'] = ([seq, fieldSeq, stack, draft, w, hand, x0, x, from, to, play, , zone]) => {
  const a = latestAtlas(), t = targetsFor(fieldSeq);
  if (a.seq !== seq || a.status !== 'ready' || !t) return NOTHING;
  const stands = standingDays(stack), lane = laneOf(a, t, zone, stands.at);
  if (lane.last < lane.first) return NOTHING;
  const given: Days = { from, to }, head = hand === 'play' ? headNow(play) : null, written = daysOf(draft);
  const span = hand === '' ? (some(written) ? written : stands.at >= 0 ? { from: stands.from, to: stands.to } : NO_DAYS)
    : hand === 'play' ? (head ? daysIn(head) : given)
    : hand === 'hand' ? dragged(lane, w, gripAt(lane, w, given, x0), given, x0, x)
    : keyed(lane, given, hand);
  const n = countIn(lane, span), is = some(span), sets = playFrom(lane, span);
  return {
    ready: true, first: lane.first, last: lane.last, from: is ? span.from : 0, to: is ? span.to : -1,
    token: daysToken(span), said: is ? `${saidOf(span)}, ${plural(n, 'conversation', 'conversations')}` : `no span: all ${group(lane.at.length)}`, count: n,
    standing: hand === '' && !some(written) ? stands.token : '', time: stands.at,
    whole: is && span.from <= lane.first && span.to >= lane.last,
    // In the hand it is still what the press took.
    grip: hand === 'hand' ? gripAt(lane, w, given, x0) : x >= 0 ? gripAt(lane, w, span, x) : 'new', tap: x >= 0 ? daysToken(pressed(lane, w, span, x)) : '',
    done: head !== null && head.done, playFrom: sets.from, playTo: sets.to, fills: sets.grows,
  };
};
