import type { Sources } from '../app.contract.d.ts';

/**
 * Sign-in, as the data module sees it. The flow itself (OIDC with PKCE, the
 * callback, refresh, the tokens in sessionStorage) is siftd's `/static/oidc.js`,
 * loaded by this app's head (`app.json`). Exact
 * hides the page's `location` and `sessionStorage` from a data module, so that
 * script owns them, and this module reads only its one page global,
 * `siftdAuth`: the token for a request, a name to show, and the acts.
 *
 * Without it (the journeys' stand-in serves no `/static/`) there is no token
 * and no sign-in, and every request goes out exactly as it did before.
 */
export interface PageAuth {
  token(): string | null;
  who(): string;
  config(): Promise<{ enabled?: unknown }>;
  /** The code exchange of a callback this page loaded with; null on any other load. */
  callback(): Promise<boolean> | null;
  /** One silent refresh, shared by every caller while it runs; false without a refresh token. */
  refresh(): Promise<boolean>;
  /** Off to the IdP, to come back to this address (`here`); rejects when it cannot start. */
  signIn(here?: boolean): Promise<void>;
  /** Forget the tokens and load the page again. */
  signOut(): void;
}

let stand: PageAuth | null | undefined;

/** For tests: answer from this instead of the page (undefined goes back to the page). */
export function useAuth(auth: PageAuth | null | undefined): void {
  stand = auth;
}

function page(): PageAuth | null {
  if (stand !== undefined) return stand;
  const found = (globalThis as { siftdAuth?: PageAuth }).siftdAuth;
  return found && typeof found.token === 'function' ? found : null;
}

/**
 * The bearer a request carries: the token, only for a same-origin `/api/v1/`
 * path (`api` is '' in a real build, so every request is the page's own
 * origin). Never for another origin, never in a URL.
 */
export function bearerFor(api: string, path: string): string | null {
  if (api !== '' || !path.startsWith('/api/v1/')) return null;
  return page()?.token() ?? null;
}

/** Why somebody who asked may not: `may`, of the sign-in, where there is one; else what siftd said, which then speaks of the page or its address. */
export const barredBy = (may: string, said: string): string => (page()?.token() ? may : `siftd refused it: ${said}`);

const exchanged = new WeakSet<Promise<boolean>>();

/** Wait out a callback's code exchange, so the first request carries its token. */
export async function settled(): Promise<void> {
  const exchange = page()?.callback() ?? null;
  if (exchange === null) return;
  await exchange.catch(() => false);
  exchanged.add(exchange);
}

/**
 * After a 401 to a request that carried `sent`: whether asking once more could
 * succeed. A token another request has renewed meanwhile is tried as it is;
 * otherwise one silent refresh. The caller asks once more at most.
 */
export async function mend(sent: string | null): Promise<boolean> {
  const auth = page();
  if (!auth) return false;
  const now = auth.token();
  if (now !== null && now !== sent) return true;
  if (sent === null) return false;
  return auth.refresh();
}

/**
 * `signin(asked, ready)`: whether this page can sign in (`/auth/config` is
 * asked only once a request was refused: `asked`), whether a callback's code
 * exchange is still running, and who holds the token. `ready` is there to ask
 * again once siftd has answered, with a list or a refusal: any exchange is over then.
 */
export const signin: Sources['signin'] = async ([asked]) => {
  const auth = page();
  if (!auth) return { can: false, signing: false, on: false, who: '' };
  const exchange = auth.callback();
  const signing = exchange !== null && !exchanged.has(exchange);
  let can = false;
  if (asked) {
    try { can = (await auth.config()).enabled === true; } catch { can = false; }
  }
  const on = auth.token() !== null;
  return { can, signing, on, who: on ? auth.who() : '' };
};

/** Off to the IdP. It only answers when it could not go. */
export const enter: Sources['enter'] = async () => {
  const auth = page();
  if (!auth) return { ok: false, error: 'This page cannot sign in.' };
  try {
    await auth.signIn(true);
    return { ok: true, error: '' };
  } catch (e) {
    return { ok: false, error: `Could not start sign-in: ${e instanceof Error ? e.message : String(e)}.` };
  }
};

/** Sign out: the page forgets the tokens and loads again. */
export const leave: Sources['leave'] = async () => {
  page()?.signOut();
  return { ok: true, error: '' };
};
