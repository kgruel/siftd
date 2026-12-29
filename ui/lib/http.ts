// How the page asks siftd: one way out, on the page's own origin, with the sign-in's token on, and what a refusal is.
// It knows nothing of what is asked for.
import { bearerFor, mend, settled } from './auth';

let API = '';

export function configure(api: string): void {
  API = api;
}

const NO_INDEX: Readonly<Record<string, string>> = { making_index: 'making', index_not_made: 'unmade', newer_index: 'behind' };

/**
 * A refusal from siftd, with its status. A 401 that a refresh could not mend
 * carries `reason` `signin`, and a 403 `barred`: siftd knows who asks, and they
 * may not. An id that fits several conversations carries `several`, and which
 * they are. The view reads it as `failure(x).code`.
 */
export class Refusal extends Error {
  readonly status: number;
  readonly reason: string;
  /** The first of the conversations an id fits, and how many there are; null for any other refusal. */
  readonly several: { ids: string[]; total: number } | null;
  /** siftd's own name for why, and of how many it speaks; '' and 0 where it gives none. */
  readonly kind: string;
  readonly total: number;
  constructor(message: string, status: number, several: Refusal['several'] = null, kind = '', total = 0) {
    super(message);
    this.status = status;
    this.kind = kind;
    this.total = total;
    this.several = several;
    this.reason = status === 401 ? 'signin' : status === 403 ? 'barred' : several ? 'several' : NO_INDEX[kind] ?? '';
  }
}

/** `no-store` unless `init` says otherwise: only the list is worth a browser's keeping (`LIST`). */
function request(path: string, init: RequestInit = {}, bearer: string | null = null): Request {
  return new Request(`${API}${path}`, {
    cache: 'no-store',
    ...init,
    headers: bearer === null ? init.headers : { ...(init.headers as Record<string, string> | undefined), authorization: `Bearer ${bearer}` },
    mode: API === '' ? 'same-origin' : 'cors',
    credentials: API === '' ? 'same-origin' : 'omit',
    redirect: 'error',
  });
}

/**
 * Every request to siftd goes out here, and nothing else in the data module
 * names `fetch` (tests/imports.test.ts): after any sign-in callback's code
 * exchange, with the token on a same-origin `/api/v1/` path (`lib/auth.ts`),
 * and asked once more, never twice, when a 401 was mended.
 */
export async function send(path: string, init: RequestInit, timeout: number): Promise<Response> {
  await settled();
  const sent = bearerFor(API, path);
  const response = await fetch(request(path, init, sent), { exactTimeout: timeout });
  if (response.status !== 401 || !(await mend(sent))) return response;
  return await fetch(request(path, init, bearerFor(API, path)), { exactTimeout: timeout });
}

const where = (path: string) => path.split('?')[0];

/** What a refusal is, in siftd's own words where it said any. */
export const refused = (status: number, path: string, said = '', several: Refusal['several'] = null, kind = '', total = 0) =>
  new Refusal(status === 401 ? 'siftd asks you to sign in.' : said || `siftd answered ${status} for ${where(path)}`, status, several, kind, total);

async function severalIn(response: Response): Promise<Refusal['several']> {
  if (response.status !== 400) return null;
  const said: any = await response.json().catch(() => null);
  if (said?.kind !== 'ambiguous_prefix' || !Array.isArray(said.matched_ids) || said.matched_ids.length === 0) return null;
  return { ids: said.matched_ids.map(String), total: Math.max(said.matched_ids.length, Number(said.total) || 0) };
}

export async function getJson<T>(path: string, timeout = 30_000): Promise<T> {
  const response = await send(path, {}, timeout);
  if (!response.ok) throw refused(response.status, path, '', await severalIn(response));
  return await response.json() as T;
}

/** A file siftd makes: its text, under the name the answer gives it. */
export async function getFile(path: string): Promise<{ name: string; text: string }> {
  const response = await send(path, {}, 120_000);
  if (!response.ok) throw refused(response.status, path);
  const named = /filename\*=UTF-8''([^;]+)/i.exec(response.headers.get('content-disposition') ?? '');
  if (!named) throw new Refusal('This siftd is older than its page, and has no file to give.', response.status);
  return { name: decodeURIComponent(named[1]!), text: await response.text() };
}

/** A JSON POST. A refusal throws the server's own words when it sent any (`error`, or a 403's `detail`), with its `kind` and `total`. */
export async function postJson<T>(path: string, body: unknown, timeout = 30_000): Promise<T> {
  const response = await send(path, {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify(body),
  }, timeout);
  const text = await response.text();
  if (!response.ok) {
    let said = '', kind = '', total = 0;
    try {
      const reply = JSON.parse(text) as { error?: unknown; detail?: unknown; kind?: unknown; total?: unknown };
      const words = reply?.error ?? reply?.detail;
      if (typeof words === 'string') said = words;
      if (typeof reply?.kind === 'string') kind = reply.kind;
      total = Number(reply?.total) || 0;
    } catch { /* No words of siftd's. */ }
    throw refused(response.status, path, said, null, kind, total);
  }
  return (text.trim() === '' ? null : JSON.parse(text)) as T;
}
