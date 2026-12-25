// How `in:` finds a folder. What a project is called is the server's to say (`Conversation.name`); this is all else a
// folder goes by: its own name, the folders and worktrees between it and its project, and its git remote.

/** The two places worktrees are kept: in the project, and under `.worktrees` beside it, a folder a project. */
const INSIDE = /^(.*\/[^/]+)\/\.claude\/worktrees\/(.+)$/, BESIDE = /^(.*)\/\.worktrees\/([^/]+)\/(.+)$/;

export interface Folder {
  /** What it goes by besides its project's name, none twice; none for a project's own folder. */
  names: readonly string[];
  /** What a value with a `/` is read against, in small letters between slashes: the path, for a worktree the one it is of, the remote. */
  paths: readonly string[];
}
/** By path: one for each project and remote it was read with, since two people may each have a folder there. */
const folders = new Map<string, (Folder & { project: string; remote: string })[]>();

/** How long a folder may be where one is named among other facts. */
const NAMED = 36;
/** A folder as a fact of a conversation in no project: whole, or as much of its end as there is room for. */
export function folderSaid(path: string): string {
  if (path.length <= NAMED) return path;
  let end = lastOf(path);
  for (const part of path.split('/').slice(0, -1).reverse()) { if (`…/${part}/${end}`.length > NAMED) break; end = `${part}/${end}`; }
  return `…/${end}`;
}

/** What a git remote may be written as before its host: a scheme. A path has none, and neither has `git@host:me/x`. */
const SCHEME = /^([a-z][a-z0-9+.-]*):\/\//i, HOST = /^[a-z0-9](?:[a-z0-9._-]*[a-z0-9])?$/;
/**
 * A git remote in the one form siftd compares them in (`repository_address`, src/siftd/ids.py): `github.com/ada/siftd`,
 * whichever way it is written; '' for one that names no host, such as a path.
 */
export function addressOf(remote: string): string {
  const given = remote.trim(), scheme = SCHEME.exec(given)?.[1] ?? '', rest = scheme === '' ? given : given.slice(scheme.length + 3);
  if (scheme.toLowerCase() === 'file' || /^[./~]/.test(rest)) return '';
  const [first = '', ...after] = rest.split('/'), named = first.slice(first.lastIndexOf('@') + 1), colon = named.indexOf(':');
  // What follows the colon is a port after a scheme, and the first of the path without one.
  if (colon >= 0 && scheme === '') after.unshift(named.slice(colon + 1));
  const host = (colon < 0 ? named : named.slice(0, colon)).toLowerCase(), path = after.join('/').toLowerCase().split('/').filter((part) => part !== '');
  path.push(...path.splice(-1).map((last) => last.replace(/\.git$/, '')));
  return HOST.test(host) && !path.some((part) => part === '' || part === '.' || part === '..') ? [host, ...path].join('/') : '';
}

const lastOf = (path: string): string => path.slice(path.lastIndexOf('/') + 1);

/** What the folder at `workspace` goes by, one of the project called `project`, with its git remote ('': none). */
export function folderOf({ workspace: path, name: project, remote = '' }: { workspace: string; name: string; remote?: string }): Folder {
  const here = folders.get(path) ?? [], known = here.find((f) => f.project === project && f.remote === remote);
  if (known) return known;
  const trees: string[] = [];
  let home = path.replace(/(?<=.)\/+$/, '');
  for (let m: RegExpExecArray | null; ;) {
    if ((m = INSIDE.exec(home))) home = m[1]!;
    else if ((m = BESIDE.exec(home))) home = `${m[1]}/${m[2]}`;
    else break;
    trees.unshift(m.at(-1)!);
  }
  // Between the project and the folder; under a repository's own `.worktrees`, that one is no name.
  const at = `${home}/`.lastIndexOf(`/${project}/`), between = at < 0 ? lastOf(home) : home.slice(at + project.length + 2).replace(/^\.worktrees\//, '');
  const kept = remote.replace(/:/g, '/').replace(/(\.git)?\/*$/, '');
  const names = [...between.split('/'), ...trees, lastOf(kept)].filter((name) => name !== '' && name !== project);
  const folder = { project, remote, names: [...new Set(names)], paths: [path, home, kept].filter((p) => p !== '').map((p) => `/${p.toLowerCase().replace(/^\/+|\/+$/g, '')}/`) };
  folders.set(path, [...here, folder]);
  return folder;
}
