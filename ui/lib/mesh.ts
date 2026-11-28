// A mesh is one test a conversation passes or is held by. Its written form is
// one token, the same in the address bar, the field and the stack:
//   sqlite migration     full text (quote a phrase)
//   ws:siftd  model:fable  tag:review  #review
//   7d  24h  2w          started within
//   $>5  $<1  tokens:>1m  turns:>10
// A leading "-" turns any of them over: it keeps what it would have held.
const HOUR = 3_600_000;
const SPAN: Record<string, number> = { h: HOUR, d: 24 * HOUR, w: 7 * 24 * HOUR, m: 30 * 24 * HOUR };
const SPAN_NAME: Record<string, string> = { h: 'hour', d: 'day', w: 'week', m: 'month' };
const SCALE: Record<string, number> = { '': 1, k: 1e3, m: 1e6, b: 1e9 };

export type MeshSpec = { negate: boolean } & (
  | { kind: 'text' | 'ws' | 'model' | 'tag'; value: string }
  | { kind: 'when'; value: string; amount: number }
  | { kind: 'cost' | 'tokens' | 'turns'; value: string; op: '<' | '>'; amount: number }
);

export function parseMesh(token: string): MeshSpec {
  const raw = token.trim();
  const negate = raw.length > 1 && raw.startsWith('-');
  const t = negate ? raw.slice(1).trim() : raw;
  let m: RegExpMatchArray | null;

  if ((m = t.match(/^(?:ws|workspace|in):(.+)$/i))) return { negate, kind: 'ws', value: m[1]!.trim().toLowerCase() };
  if ((m = t.match(/^(?:model|by):(.+)$/i))) return { negate, kind: 'model', value: m[1]!.trim().toLowerCase() };
  if ((m = t.match(/^(?:tag:|#)(.+)$/i))) return { negate, kind: 'tag', value: m[1]!.trim().toLowerCase() };
  if ((m = t.match(/^(?:(?:when|since|last):)?(\d+)([hdwm])$/i))) {
    const count = Number(m[1]), unit = m[2]!.toLowerCase();
    return { negate, kind: 'when', value: `${count} ${SPAN_NAME[unit]}${count === 1 ? '' : 's'}`, amount: count * SPAN[unit]! };
  }
  if ((m = t.match(/^(?:cost:|\$)([<>])\$?(\d+(?:\.\d+)?)$/i)) || (m = t.match(/^([<>])\$(\d+(?:\.\d+)?)$/))) {
    const op = m[1] as '<' | '>', amount = Number(m[2]);
    return { negate, kind: 'cost', op, amount, value: `${op === '>' ? 'over' : 'under'} $${amount}` };
  }
  if ((m = t.match(/^(tokens|turns):([<>])(\d+(?:\.\d+)?)([kmb]?)$/i))) {
    const kind = m[1]!.toLowerCase() as 'tokens' | 'turns', op = m[2] as '<' | '>';
    const amount = Number(m[3]) * SCALE[m[4]!.toLowerCase()]!;
    return { negate, kind, op, amount, value: `${op === '>' ? 'over' : 'under'} ${m[3]}${m[4]!.toUpperCase()}` };
  }
  return { negate, kind: 'text', value: t };
}

const NOUN: Record<MeshSpec['kind'], string> = {
  text: 'mentions', ws: 'workspace', model: 'model', tag: 'tag', when: 'within', cost: 'cost', tokens: 'tokens', turns: 'turns',
};

/** How a mesh reads on its nameplate. */
export function describe(spec: MeshSpec): { kind: string; value: string } {
  return { kind: spec.negate ? `not ${NOUN[spec.kind]}` : NOUN[spec.kind], value: spec.value };
}
