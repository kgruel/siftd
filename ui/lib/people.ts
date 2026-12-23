import { corpusNow, type Conversation } from './corpus';

/**
 * What a person is called on the page. `owner` is what their sign-in gives siftd to know them by: a name, an address, a
 * number, or a long string that says nothing (`f3a9…`). That stays what a filter asks for and what a tip says.
 */

/** Drawn by a machine, not by a person: a hash, a UUID, a number, or longer than a name is and no address. */
const OPAQUE = /^(?:[0-9a-f]{16,}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}|\d{6,})$/i;
const opaque = (owner: string) => OPAQUE.test(owner) || (owner.length > 32 && !/[@\s]/.test(owner));

/** As short as it says who: an address without its domain, the first six letters of an opaque one. */
function short(owner: string): string {
  if (opaque(owner)) return `${owner.slice(0, 6)}…`;
  const at = owner.indexOf('@');
  return at > 0 ? owner.slice(0, at) : owner;
}

/** Each owner's name; two that would be called the same are both said whole. */
export function namesFor(owners: Iterable<string>): Map<string, string> {
  const all = [...new Set(owners)].filter((owner) => owner !== ''), many = new Map<string, number>();
  for (const owner of all) many.set(short(owner), (many.get(short(owner)) ?? 0) + 1);
  return new Map(all.map((owner) => [owner, many.get(short(owner)) === 1 ? short(owner) : owner]));
}

const perCorpus = new WeakMap<readonly Conversation[], Map<string, string>>();
function people(): Map<string, string> {
  const all = corpusNow() ?? [];
  let names = perCorpus.get(all);
  if (!names) perCorpus.set(all, names = namesFor(all.map((c) => c.owner)));
  return names;
}

/** A person, by the owner siftd has for them. */
export const personSaid = (owner: string): string => people().get(owner) ?? namesFor([owner]).get(owner) ?? '';

/** Whose a conversation is, where the archive is of more than one person; '' where there is nobody to tell apart. */
export const whoSaid = (c: Pick<Conversation, 'owner'>): string => (people().size > 1 ? personSaid(c.owner) : '');
