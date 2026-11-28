import { expect, test } from 'bun:test';
import { familyOf, summarizeInput, toTranscript, strataHeights, unlinkLocal, CORE_PX } from '../lib/transcript';

const call = (name: string, extra: object = {}) => ({ type: 'tool_call', name, count: 1, status: 'success', ...extra });
const conv = (turns: object[], extra: object = {}) => ({
  id: 'c1', workspace: '/home/ada/code/siftd', model: 'claude-fable-5-2', started_at: '2026-11-27T23:48:00Z',
  total_tokens: 11_525_408, cost: 9.8925, tags: ['review'], turns, ...extra,
});
const base = { shown: 99, offset: 0, via: 'claude_code', viaName: 'Claude Code', by: 'anthropic', ore: 'ore.clay' };
const run = (c: any, show = '') => toTranscript(c, { ...base, show });

const TURN = {
  timestamp: '2026-11-27T23:48:00Z', prompt: 'Review it.\nPlease.',
  narrative: [
    { type: 'thinking', content: 'hmm' },
    call('shell.execute', { count: 2 }),
    call('file.read', { status: 'error' }),
    { type: 'text', content: 'Read it.' },
    { type: 'text', content: '   ' },
    call('search.grep'),
    call('file.edit'),
  ],
};

test('tools fall into families by name', () => {
  const fam = (n: string) => familyOf(n);
  expect(['shell.execute', 'shell.wait', 'code.execute'].map(fam)).toEqual(['ran', 'ran', 'ran']);
  expect(['file.read', 'file.glob', 'read_file'].map(fam)).toEqual(['read', 'read', 'read']);
  expect(['file.write', 'file.edit', 'notebook.edit', 'document.write', 'edit_file', 'write_file'].map(fam).every((f) => f === 'edited')).toBe(true);
  expect(['search.grep', 'tool.search', 'search.code'].map(fam)).toEqual(['searched', 'searched', 'searched']);
  expect(['search.web', 'web.fetch'].map(fam)).toEqual(['fetched', 'fetched']);
  expect(['task.spawn', 'workflow.run', 'skill.invoke', 'send_message', 'manage_task'].map(fam).every((f) => f === 'delegated')).toBe(true);
  expect(['ui.ask', 'call_mcp_tool', 'mcp__x__y', 'unheard'].map(fam).every((f) => f === 'other')).toBe(true);
});

test('layers count the whole conversation and leave out empty families', () => {
  const t = run(conv([TURN]), 'ran,thought');
  expect(t.layers).toEqual([
    { key: 'thought', name: 'thought', count: 1, on: true },
    { key: 'calls', name: 'tools', count: 5, on: false },
    { key: 'ran', name: 'ran', count: 2, on: true },
    { key: 'read', name: 'read', count: 1, on: false },
    { key: 'edited', name: 'edited', count: 1, on: false },
    { key: 'searched', name: 'searched', count: 1, on: false },
    { key: 'failed', name: 'failed', count: 1, on: false },
  ]);
  const empty = run(conv([{ timestamp: '', prompt: 'x', narrative: [] }]));
  expect(empty.layers.map((l) => [l.key, l.count])).toEqual([['thought', 0], ['calls', 0], ['failed', 0]]);
});

const shape = (t: ReturnType<typeof run>, n = 0) => t.turns[n]!.events.map((e) => [e.key, e.kind, e.count, e.failed, e.body]);

test('with nothing on, prose passes and every run held back is one fold', () => {
  expect(shape(run(conv([TURN])))).toEqual([
    ['t0-0', 'fold', 4, 1, '3 tool calls · shell.execute ×2 · file.read · 1 thought'],
    ['t0-3', 'said', 0, 0, 'Read it.'],
    ['t0-5', 'fold', 2, 0, '2 tool calls · search.grep · file.edit'],
  ]);
});

test('thought passes alone, and a family passes only its own calls', () => {
  expect(shape(run(conv([TURN]), 'thought')).map((e) => e[1])).toEqual(['thought', 'fold', 'said', 'fold']);
  const ran = run(conv([TURN]), 'ran');
  expect(shape(ran)).toEqual([
    ['t0-0', 'fold', 1, 0, '1 thought'],
    ['t0-1', 'call', 2, 0, ''],
    ['t0-2', 'fold', 1, 1, '1 tool call · file.read'],
    ['t0-3', 'said', 0, 0, 'Read it.'],
    ['t0-5', 'fold', 2, 0, '2 tool calls · search.grep · file.edit'],
  ]);
  expect(ran.turns[0]!.events[1]).toEqual({ key: 't0-1', kind: 'call', family: 'ran', name: 'shell.execute', body: '', count: 2, failed: 0, callId: '' });
});

test('calls passes every call; failed passes only failures', () => {
  expect(shape(run(conv([TURN]), 'calls')).map((e) => e[1])).toEqual(['fold', 'call', 'call', 'said', 'call', 'call']);
  const failed = run(conv([TURN]), 'failed');
  expect(shape(failed).map((e) => e[1])).toEqual(['fold', 'call', 'said', 'fold']);
  expect(failed.turns[0]!.events[1]).toMatchObject({ name: 'file.read', failed: 1, family: 'read' });
  // failed together with a family: only that family's failures
  const both = run(conv([TURN]), 'failed,ran');
  expect(shape(both).map((e) => e[1])).toEqual(['fold', 'said', 'fold']);
  const readFailed = run(conv([TURN]), 'failed,read');
  expect(shape(readFailed).map((e) => e[1])).toEqual(['fold', 'call', 'said', 'fold']);
});

test('a call carries its input summary and id when known', () => {
  const rich = conv([{ timestamp: '', prompt: 'p', narrative: [
    call('shell.execute', { input: JSON.stringify({ command: 'ls   -la\n/tmp', description: 'list' }), tool_call_id: 'K1' }),
    call('file.read', { input: JSON.stringify({ file_path: '/a/b.ts' }), tool_call_id: 'K2' }),
  ] }]);
  const events = run(rich, 'calls').turns[0]!.events;
  expect(events.map((e) => [e.body, e.callId])).toEqual([['ls -la /tmp', 'K1'], ['/a/b.ts', 'K2']]);
});

test('input summaries', () => {
  expect(summarizeInput(JSON.stringify({ description: 'd', pattern: 'p' }))).toBe('p');
  expect(summarizeInput(JSON.stringify({ query: 'q', url: 'u' }))).toBe('q');
  expect(summarizeInput(JSON.stringify({ other: 1 }))).toBe('other: 1');
  expect(summarizeInput(JSON.stringify({}))).toBe('');
  expect(summarizeInput(undefined)).toBe('');
  expect(summarizeInput('not json at all')).toBe('not json at all');
  expect(summarizeInput('x'.repeat(300))).toHaveLength(160);
  const long = summarizeInput(JSON.stringify({ command: 'y'.repeat(300) }));
  expect(long).toHaveLength(160);
  expect(long.endsWith('…')).toBe(true);
});

// Synthetic payloads in the shapes each harness writes (see lib/transcript.ts).
const raw = (code: string) => summarizeInput(JSON.stringify({ raw: code }));

test('codex code mode: the line names what its tools were handed', () => {
  // an alias loaded from the store, a length argument after the command
  expect(raw('const c=eval(load("cmd"));text((await c("git status --short",900)).output)\n')).toBe('git status --short');
  expect(raw('text(await eval(load("run"))(`sed -n \'1,40p\' src/a.py`))')).toBe("sed -n '1,40p' src/a.py");
  // tools.exec_command: cmd is kept, workdir and limits are not
  expect(raw('text(await tools.exec_command({cmd:"rg -n foo src",workdir:"/w/x",max_output_tokens:300}))')).toBe('rg -n foo src');
  // parallel commands, a template with real newlines, an escaped quote
  expect(raw('for(const r of await Promise.allSettled([tools.exec_command({cmd:"ls -a"}),tools.exec_command({cmd:`cat a.txt\nwc -l b`}),tools.exec_command({cmd:"rg \\"x y\\" ."})]))text(r)'))
    .toBe('ls -a · cat a.txt wc -l b · rg "x y" .');
  // an array of commands mapped over the tool
  expect(raw("text((await Promise.all(['git log -1','git diff --stat'].map(cmd=>tools.exec_command({cmd})))).map(x=>x.output).join('\\n'))"))
    .toBe('git log -1 · git diff --stat');
  // a patch is the files it touches
  expect(raw('text(await tools.apply_patch("*** Begin Patch\\n*** Update File: src/a.ts\\n@@\\n-x\\n+y\\n*** Add File: src/b.ts\\n+z\\n*** End Patch\\n"))'))
    .toBe('patch src/a.ts, src/b.ts');
  // a poll hands over nothing in words: the tool and its session
  expect(raw('text(await tools.write_stdin({session_id:4812,chars:"",yield_time_ms:30000}))')).toBe('write_stdin session 4812');
  expect(raw('text(await tools.write_stdin({session_id:7,chars:"y\\n"}))')).toBe('y');
  expect(raw('await tools.view_image({path:"/tmp/shot.png"})')).toBe('/tmp/shot.png');
});

test('codex code mode: plumbing, output handling and regexes are not commands', () => {
  // output filtering: method-call arguments and text() labels are left out
  expect(raw('const r=await c("pytest -q");text("== tests");text(r.output.split("\\n").filter(l=>l.includes("FAILED")).join("\\n"))')).toBe('pytest -q');
  // an alias defined as code in the store is not a command
  expect(raw('store("c",`(cmd,n=750)=>tools.exec_command({cmd,max_output_tokens:n})`);const c=eval(load("c"));text((await c("make test")).output)')).toBe('make test');
  // a variable holding a path comes after what was handed over directly
  expect(raw('const d="/w/proj";text((await tools.exec_command({cmd:"ls",workdir:d})).output)')).toBe('ls · /w/proj');
  // a quote inside a regex does not open a string; index access is not a command
  expect(raw('const r=await c("grep -n x f");text(r["output"].replace(/"/g,"\'"))')).toBe('grep -n x f');
  // a "tools." inside a command is just a word
  expect(raw('text(await tools.exec_command({cmd:`tail -5 /tmp/alert-tools.log`}))')).toBe('tail -5 /tmp/alert-tools.log');
  // nothing in words, no tools: its first line
  expect(raw('\n  text(JSON.stringify(load("x")))\n')).toBe('text(JSON.stringify(load("x")))');
});

test('pi code mode reads the same way', () => {
  const code = 'for (const path of ["a.ts","b.ts"]) text({path,content:await tools.read({path})});\ntext(await tools.bash({command:"git status"}))';
  expect(summarizeInput(JSON.stringify({ code }))).toBe('a.ts · b.ts · git status');
  expect(summarizeInput(JSON.stringify({ path: 'p.md', edits: [{ oldText: 'a', newText: 'b' }] }))).toBe('p.md');
  expect(summarizeInput(JSON.stringify({ command: 'ls', timeout: 10 }))).toBe('ls');
});

test('antigravity keys in any case, mcp calls, actions, steps and messages', () => {
  const s = (o: object) => summarizeInput(JSON.stringify(o));
  expect(s({ CommandLine: 'ls -la', WaitMsBeforeAsync: 500, toolSummary: 'list' })).toBe('ls -la');
  expect(s({ Path: '/a/b.md', StartLine: 1, EndLine: 9 })).toBe('/a/b.md');
  expect(s({ Path: '/a/c.md', Target: 'x', Replacement: 'y' })).toBe('/a/c.md');
  expect(s({ ServerName: 'archive', ToolName: 'get_item', Arguments: { item_id: 7, platform: 'hn' } })).toBe('archive.get_item item_id: 7 · platform: hn');
  expect(s({ ServerName: 'archive', ToolName: 'stats', Arguments: {} })).toBe('archive.stats');
  expect(s({ Action: 'status', TaskId: 't-1' })).toBe('status t-1');
  expect(s({ action: 'add', name: 'scout', brief: { long: true } })).toBe('add scout');
  expect(s({ steps: [{ status: 'done', title: 'Plan it' }, { status: 'todo', title: 'Build' }] })).toBe('Plan it +1 more');
  expect(s({ questions: [{ question: 'Which one?', options: ['a', 'b'] }] })).toBe('Which one?');
  expect(s({ Message: 'hi there', Recipient: 'r-1' })).toBe('r-1: hi there');
  expect(s({ Prompt: 'wake up', DurationSeconds: 60 })).toBe('wake up');
});

test('claude and codex agent tools say who and what', () => {
  const s = (o: object) => summarizeInput(JSON.stringify(o));
  expect(s({ pattern: 'TODO', path: 'src', glob: '*.ts', output_mode: 'content' })).toBe('TODO in src');
  expect(s({ to: 'worker-1', summary: 'status', message: 'the long message', type: 'message' })).toBe('worker-1: status');
  expect(s({ message: 'go on', target: '/root' })).toBe('/root: go on');
  expect(s({ message: 'review it', task_name: 'review' })).toBe('review: review it');
  expect(s({ skill: 'release' })).toBe('release');
  expect(s({ url: 'https://x.test/a', prompt: 'read it' })).toBe('https://x.test/a');
  expect(s({ description: 'spawn', prompt: 'long', subagent_type: 'x' })).toBe('spawn');
  expect(s({ task_id: 'b12' })).toBe('b12');
  expect(s({ duration_ms: 30000 })).toBe('duration_ms: 30000');
  expect(s({ cell_id: 3, yield_time_ms: 500 })).toBe('cell_id: 3 · yield_time_ms: 500');
  expect(s({ findings: [{ severity: 1 }] })).toBe('findings');
  expect(s({ script: 'export const meta = {\n  name: "nightly",\n}\nawait run()' })).toBe('nightly');
  // an argv is its command, a shell wrapper dropped
  expect(s({ command: ['bash', '-lc', 'ls -la'] })).toBe('ls -la');
  expect(s({ command: ['git', 'status'] })).toBe('git status');
  // a bare patch (not JSON) is the files it touches
  expect(summarizeInput('*** Begin Patch\n*** Delete File: old.txt\n*** End Patch')).toBe('patch old.txt');
});

test('folds name at most four tools, most used first, then count the rest', () => {
  const names = ['a.one', 'b.two', 'c.three', 'd.four', 'e.five', 'f.six'];
  const narrative = [...names.map((n, i) => call(n, { count: i === 3 ? 5 : 1 })), { type: 'thinking', content: 'x' }, { type: 'thinking', content: 'y' }];
  const [fold] = run(conv([{ timestamp: '', prompt: 'p', narrative }])).turns[0]!.events;
  expect(fold!.body).toBe('10 tool calls · d.four ×5 · a.one · b.two · c.three · +2 more · 2 thoughts');
  expect(fold!.count).toBe(12);
});

test('strata: one per family present plus thought, in order, sharing the turn height', () => {
  const t = run(conv([TURN]), 'ran,thought').turns[0]!;
  // six things in five parts: 4·√6 ≈ 10 px, which the five floors take
  expect(t.strata).toEqual([
    { family: 'ran', h: 2, on: true },
    { family: 'read', h: 2, on: false },
    { family: 'edited', h: 2, on: false },
    { family: 'searched', h: 2, on: false },
    { family: 'thought', h: 2, on: true },
  ]);
  expect(t.calls).toBe(5);
  expect(t.failed).toBe(1);
  const one = (n: number) => run(conv([{ timestamp: '', prompt: 'p', narrative: [call('shell.execute', { count: n })] }])).turns[0]!.strata;
  expect(one(1)).toEqual([{ family: 'ran', h: 4, on: false }]);
  expect(one(16)[0]!.h).toBe(16);
  expect(one(400)[0]!.h).toBe(CORE_PX);
  expect(run(conv([TURN]), 'calls').turns[0]!.strata.every((s) => s.family === 'thought' || s.on)).toBe(true);
});

test('strata never overflow the core: a 109-call turn fits in 32 px by share', () => {
  // the judges' turn stacked 25 + 21 + 26 = 72 px over a 34 px core
  const narrative = [call('shell.execute', { count: 39 }), call('file.read', { count: 28 }), call('file.edit', { count: 42 })];
  const strata = run(conv([{ timestamp: '', prompt: 'p', narrative }])).turns[0]!.strata;
  expect(strata.map((s) => [s.family, s.h])).toEqual([['ran', 12], ['read', 8], ['edited', 12]]);
  expect(strataHeights([100, 1])).toEqual([30, 2]); // the floor holds, the rest shrinks to make room
  expect(strataHeights([])).toEqual([]);
});

test('strata heights: within the core, floored, in proportion, growing with the turn', () => {
  let seed = 7;
  const rand = (n: number) => { seed = (seed * 48271) % 2147483647; return 1 + (seed % n); };
  for (let trial = 0; trial < 2000; trial += 1) {
    const counts = Array.from({ length: rand(8) }, () => rand(trial % 3 === 0 ? 3 : 120));
    const h = strataHeights(counts);
    const sum = h.reduce((s, x) => s + x, 0);
    const all = counts.reduce((s, x) => s + x, 0);
    expect(sum).toBe(Math.min(CORE_PX, Math.max(2 * counts.length, Math.round(4 * Math.sqrt(all)))));
    expect(sum).toBeLessThanOrEqual(CORE_PX);
    expect(h.every((x) => Number.isInteger(x) && x >= 2)).toBe(true);
    for (let a = 0; a < counts.length; a += 1) for (let b = 0; b < counts.length; b += 1) {
      if (counts[a]! > counts[b]!) expect(h[a]!).toBeGreaterThanOrEqual(h[b]!);
    }
  }
  // the turn stands taller as it holds more, until the core is full
  const totals = [1, 2, 4, 9, 16, 25, 36, 49, 64, 100].map((n) => strataHeights([n]).reduce((s, x) => s + x, 0));
  expect(totals).toEqual([4, 6, 8, 12, 16, 20, 24, 28, 32, 32]);
});

test('title, headers and turn fields', () => {
  const t = run(conv([TURN, { timestamp: '2026-11-28T00:10:00Z', prompt: null, narrative: [] }]));
  expect(t.title).toBe('Review it.');
  expect(t.workspace).toBe('siftd');
  expect(t.path).toBe('/home/ada/code/siftd');
  expect(t.started).toBe('Fri 27 Nov 2026, 23:48');
  expect(t.tokens).toBe('11.5M');
  expect(t.cost).toBe('$9.89');
  expect(t.total).toBe(2);
  expect(t.via).toBe('claude_code');
  expect(t.turns.map((x) => [x.key, x.n, x.when, x.prompt])).toEqual([['turn-0', '01', '23:48', 'Review it.\nPlease.'], ['turn-1', '02', '00:10', '']]);
  expect(t.turns[1]!.weight).toBe(1);
  expect(run(conv([{ timestamp: '', prompt: null, narrative: [] }])).title).toBe('siftd');
  expect(run(conv([{ timestamp: '', prompt: 'z'.repeat(200), narrative: [] }])).title).toHaveLength(140);
  expect(toTranscript(conv([TURN, TURN]), { ...base, show: '', shown: 1 }).turns).toHaveLength(1);
  expect(toTranscript(conv([TURN, TURN]), { ...base, show: '', shown: 1 }).total).toBe(2);
});

test('a link to a file on the machine is shown as code; a web link stays a link', () => {
  expect(unlinkLocal('See [schema.sql](/home/ada/code/siftd/schema.sql) and [the docs](https://example.org/a).'))
    .toBe('See `schema.sql` and [the docs](https://example.org/a).');
  expect(unlinkLocal('[`a.ts`](src/a.ts:12) [top](#top)')).toBe('`a.ts` [top](#top)');
});
