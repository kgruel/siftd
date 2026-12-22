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
const folders = new Map<string, Folder & { project: string }>();

/** By path; a folder without one is not here. The list does not carry them (lib/corpus.ts `answerStack` asks). */
let remotes: ReadonlyMap<string, string> = new Map();
let learned = 0;
/** Counts what was learned of remotes: who has read folders before reads them again. */
export const remotesLearned = (): number => learned;
/** Take what siftd says of its folders. Whether any of it is new. */
export function learnRemotes(rows: readonly { path?: unknown; git_remote?: unknown }[]): boolean {
  const next = new Map<string, string>();
  for (const { path, git_remote: remote } of rows) if (typeof path === 'string' && typeof remote === 'string' && remote !== '') next.set(path, remote);
  if (next.size === remotes.size && [...next].every(([path, remote]) => remotes.get(path) === remote)) return false;
  remotes = next;
  folders.clear();
  learned++;
  return true;
}

const lastOf = (path: string): string => path.slice(path.lastIndexOf('/') + 1);

/** What the folder at `path` goes by, one of the project called `project`. */
export function folderOf(path: string, project: string): Folder {
  const known = folders.get(path);
  if (known?.project === project) return known;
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
  const remote = (remotes.get(path) ?? '').replace(/:/g, '/').replace(/(\.git)?\/*$/, '');
  const names = [...between.split('/'), ...trees, lastOf(remote)].filter((name) => name !== '' && name !== project);
  const folder = { project, names: [...new Set(names)], paths: [path, home, remote].filter((p) => p !== '').map((p) => `/${p.toLowerCase().replace(/^\/+|\/+$/g, '')}/`) };
  folders.set(path, folder);
  return folder;
}
