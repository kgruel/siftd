// The one promise of the columns form: it says what the row form says. The rows
// are generated, encoded by the server's own encoder (src/siftd/index/columns.py,
// run by path) and read back here; `toConversation` of the same rows is the answer.
import { expect, test } from 'bun:test';
import { join } from 'node:path';
import { decodeColumns, toConversation, type Columns } from '../lib/columns';

function mulberry32(seed: number) {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

const LETTERS = 'abcdefghijklmnopqrstuvwxyz234567';
const MODELS = ['claude-opus-5-5', 'claude-fable-5-2', 'gpt-6.2-astra', 'gemini-4-neon', 'kimi-k2', null];
const RATES: Record<string, number[]> = { 'claude-opus-5-5': [4, 0.2, 5, 20], 'claude-fable-5-2': [8, 0.2, 10, 40], 'gpt-6.2-astra': [8, 0.4, 0, 40], 'gemini-4-neon': [1.25, 0.31, 0, 10] };
const TOOLS = ['shell.execute', 'file.read', 'file.edit', 'search.grep', 'mcp__a "b"\\c', '編集'];

/** A list of rows as siftd answers them with every `visible` value on: nulls, gaps and odd cases included. */
function rowsOf(seed: number): object[] {
  const r = mulberry32(seed), int = (n: number) => Math.floor(r() * n), one = <T,>(xs: readonly T[]): T => xs[int(xs.length)]!, odds = (p: number) => r() < p;
  const wire = odds(0.8), n = int(40);
  const ids = Array.from({ length: n }, (_, i) => (wire ? `s_${Array.from({ length: 24 }, () => one([...LETTERS])).join('')}` : `X${i}`));
  const titles = ['', 'Review the migration', 'Naïve "quotes" — and\ttabs', ...Array.from({ length: 4 }, () => `Task ${int(9)}`)];
  // Around the length at which an opening is told from another, some in characters of two units.
  const openings = [59, 60, 61, 90].flatMap((long) => [`${int(9)} say what moved `.repeat(9).slice(0, long), '🧭'.repeat(long >> 1) + 'x'.repeat(long % 2), `${'x'.repeat(long - 31)}${'🧭'.repeat(20)}`]);
  let at = Date.UTC(2026, 10, 20) + int(1e9);
  // Every few corpora breaks a sum that holds in all others, which the columns must then say outright.
  const oddTokens = odds(0.2), oddErrors = odds(0.2);
  return ids.map((id) => {
    at -= int(3) * int(5_000_000);
    const stamp = (ms: number) => { const iso = new Date(ms).toISOString(); return one([iso, iso.replace(/\.\d+Z$/, 'Z'), iso.replace('Z', `${int(1000)}Z`.padStart(4, '0'))]); };
    const tally = (names: readonly string[], most: number) => Object.fromEntries(names.filter(() => odds(0.4)).map((name) => [name, 1 + int(most)]));
    const model = one(MODELS), read = odds(0.3) ? 0 : int(5_000_000), t5 = odds(0.5) ? int(90_000) : null, t1 = odds(0.2) ? int(9_000) : null;
    const written = (t5 ?? 0) + (t1 ?? 0) + (odds(0.3) ? int(5_000) : 0), apart = odds(0.1), input = apart ? int(1000) : read + written + int(50_000), output = int(80_000);
    const rate = model === null ? undefined : RATES[model], six = (x: number) => Math.round(x * 1e6) / 1e6;
    // Some priced as listed, some not (another provider, or two models in one conversation), some not priced.
    const drift = odds(0.2) ? r() * 3 : 1, priced = rate !== undefined && odds(0.9);
    const [uncached, fromCache, toCache, said] = [Math.max(0, input - read - written), read, written, output].map((t, k) => (priced ? six((t * rate![k]! * drift) / 1e6) : null));
    const cost = priced ? six(uncached! + fromCache! + toCache! + said! + one([0, 0, 1e-6, -1e-6])) : null;
    const failed = tally(TOOLS, 4), failures = Object.values(failed).reduce((a, b) => a + b, 0);
    // Most go by their opening, some by a name they were given.
    const opening = one(['', ...openings]), title = odds(0.6) ? opening : one([...titles, ...openings]);
    const parent = odds(0.5) ? one([one(ids), one(ids), 's_notintheanswerxxxxxxxxxx']) : null;
    // Its project is the server's to say, for it alone: two that ran in one folder may be in two, and any in none.
    const workspace = one(['/home/ada/code/siftd', '/home/ada/code/siftd/.claude/worktrees/agent-1', '/home/ada/.subtask/workspaces/-home-ada-code-siftd--7', '/home/ada/code/portal/', '/', '', null]);
    const project = one(workspace === '/home/ada/code/portal/' ? ['portal', 'reading-room'] : ['siftd', 'siftd', null]);
    // Of two people who have a folder of one path, each has their own remote there; some rows are nobody's.
    const owner = one(['ada@example.org', 'Bob B', null]), bobs = owner === 'Bob B' && workspace === '/home/ada/code/siftd';
    const remote = bobs ? { git_remote: 'git.example/bob/fork' } : workspace === '/home/ada/code/siftd' ? { git_remote: 'git.example/ada/siftd' } : {};
    const kinds = parent === null ? [] : one([['subagent'], ['fork'], ['resume'], ['branch'], ['subagent', 'fork'], ['other']]);
    return {
      id, workspace, project, ...remote, ...(owner === null ? {} : { owner }), model, started_at: stamp(at), prompts: int(9), responses: int(9), tokens: input + output + (oddTokens ? int(2) : 0),
      cost, tags: odds(0.8) ? [] : ['review', 'keep "it"'].slice(int(2)), title, ...(odds(0.9) ? { opening } : {}),
      ...(odds(0.3) ? { preamble: true } : {}), ...(odds(0.9) ? { harness: one(['claude_code', 'codex_cli']) } : {}),
      ...(parent === null ? {} : { parent_id: parent }), ...(kinds.length === 0 ? {} : { links: kinds.map((kind) => ({ kind, parent_id: parent })) }),
      ...(odds(0.4) ? { agent_type: one(['Explore', '']) } : {}), ...(odds(0.4) ? { agent_description: one(['Survey the adapters', 'Check the CLI']) } : {}),
      ...(odds(0.9) ? { ended_at: stamp(at + int(9_000_000)) } : {}), ...(odds(0.6) ? { branch: one(['main', 'feat/x']) } : {}),
      error_count: failures + (oddErrors ? int(2) : 0), tool_calls: tally(TOOLS, 300), tool_errors: failed, tool_tags: tally(['shell:vcs', 'shell:test'], 20),
      input_tokens: input, cache_read_tokens: read, cache_creation_tokens: written, cache_creation_5m_tokens: t5, cache_creation_1h_tokens: t1,
      output_tokens: output, reasoning_tokens: odds(0.5) ? int(output + 1) : null,
      cost_uncached_input: uncached, cost_cache_read: fromCache, cost_cache_write: toCache, cost_output: said,
      cache_dividend: priced ? six(((read + written) * rate![0]!) / 1e6 - fromCache! - toCache!) : null,
    };
  });
}

/** Each list encoded by columns.py, in one run of it. */
function encodeEach(lists: readonly object[][]): Columns[] {
  const run = Bun.spawnSync(['python3', '-c', 'import json, sys; from columns import encode_columns; json.dump([encode_columns(rows) for rows in json.load(sys.stdin)], sys.stdout)'], {
    stdin: Buffer.from(JSON.stringify(lists)), env: { ...process.env, PYTHONPATH: join(import.meta.dir, '../../src/siftd/index'), PYTHONDONTWRITEBYTECODE: '1' },
  });
  if (!run.success) throw new Error(run.stderr.toString());
  return JSON.parse(run.stdout.toString());
}

test('columns say what the rows say, over generated lists', () => {
  const lists = Array.from({ length: 300 }, (_, seed) => rowsOf(seed));
  const encoded = encodeEach(lists);
  lists.forEach((rows, seed) => expect({ seed, all: decodeColumns(encoded[seed]!) }).toEqual({ seed, all: rows.map(toConversation) }));

  // The odd cases were there to be got wrong.
  const all = encoded.flatMap((c, k) => (lists[k]!.length > 0 ? [c] : []));
  expect(lists.flat().some((row) => toConversation(row).workspace.endsWith('--7') && toConversation(row).name === 'siftd')).toBe(true);
  expect(all.some((c) => c.workspace[0].some((path, i) => c.workspace[0].indexOf(path) < i && c.remote.length === c.workspace[0].length))).toBe(true);
  const apart = lists.map((rows) => rows.map(toConversation)).filter((list) => list.some((a) => list.some((b) => a.workspace !== '' && a.workspace === b.workspace && a.owner === b.owner && a.name !== b.name)));
  expect(apart.some((list) => list.some((c) => c.name === '' && c.workspace !== ''))).toBe(true);
  expect(all.some((c) => c.owner.includes(null)) && all.some((c) => c.owner.includes('Bob B'))).toBe(true);
  expect(all.some((c) => c.tokens !== null) && all.some((c) => c.tokens === null)).toBe(true);
  expect(all.some((c) => c.errors !== null) && all.some((c) => c.errors === null)).toBe(true);
  expect(all.some((c) => typeof c.id === 'string') && all.some((c) => Array.isArray(c.id))).toBe(true);
  expect(all.some((c) => c.parent.some((p) => typeof p === 'number')) && all.some((c) => c.parent.some((p) => typeof p === 'string'))).toBe(true);
  expect(all.some((c) => c.stem[0].includes(null)) && all.some((c) => c.stem[0].includes('')) && all.some((c) => c.stem[0].some((stem) => stem))).toBe(true);
  expect(all.some((c) => c.paid.some((part) => part.some((over) => over !== null && Math.abs(over) > 1000)))).toBe(true);
});

test('an answer in another version of the form is refused, not misread', () => {
  const [one] = encodeEach([rowsOf(1)]);
  const reasonOf = (answer: unknown) => { try { decodeColumns(answer as never); return ''; } catch (e) { return (e as { reason?: string }).reason; } };
  expect([one, { ...one!, v: 6 }, { conversations: [] }, null, [], 'not here'].map(reasonOf)).toEqual(['', 'newer', 'older', 'older', 'older', 'older']);
});
