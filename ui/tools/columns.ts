// The server's own column encoder, for what stands in for the server: ui/server.ts,
// tools/standin.ts and the unit tests. It is run, not copied: columns.py is standard
// library only, so any python3 (3.12 or later) runs it by path.
import { join } from 'node:path';

const ENCODER = join(import.meta.dir, '../../src/siftd/index/columns.py');

/** Rows, each as `/api/v1/conversations` answers them with every `visible` value on, as `shape=columns` answers them. */
export function encodeRows(rows: readonly unknown[]): string {
  const run = Bun.spawnSync([process.env.PYTHON ?? 'python3', ENCODER], { stdin: Buffer.from(JSON.stringify(rows)) });
  if (!run.success) throw new Error(`columns.py: ${run.stderr.toString().trim().split('\n').pop()}`);
  return run.stdout.toString();
}

/** Every `visible` value: what a columns answer holds. */
export const EVERY_VISIBLE = ['opening', 'harness', 'remote', 'lineage', 'timing', 'economy'];

/** What siftd calls the project of a stand-in's folder: each is a project's own. */
export const projectOf = (folder: string): string => folder.slice(folder.lastIndexOf('/') + 1);

const kept = new Map<string, Response>();

/** `shape=columns` as siftd answers it: encoded once per `version` of the rows, named by it, and a 304 to who has it. */
export function answerColumns(req: Request, version: string, rows: () => readonly unknown[], headers: Record<string, string> = {}): Response {
  const etag = `"${version}"`;
  const named = { ...headers, etag, 'cache-control': 'private, no-cache', 'access-control-expose-headers': 'etag' };
  if (req.headers.get('if-none-match')?.split(',').some((t) => t.trim().replace(/^W\//, '') === etag)) return new Response(null, { status: 304, headers: named });
  let answer = kept.get(version);
  if (!answer) {
    answer = new Response(Bun.gzipSync(Buffer.from(encodeRows(rows()))), { headers: { ...named, 'content-type': 'application/json', 'content-encoding': 'gzip' } });
    if (kept.size > 8) kept.clear();
    kept.set(version, answer);
  }
  return answer.clone() as Response;
}
