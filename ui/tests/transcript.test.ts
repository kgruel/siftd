import { expect, test } from 'bun:test';
import { momentKey, type Moment, type Sought } from '../lib/search';
import { askedIn, familyOf, inSight, itemsOf, summarizeInput, toTranscript, unlinkLocal, coreScale, coreArt, BEDS_MAX } from '../lib/transcript';
import { callsOf } from '../lib/xray';

const call = (name: string, extra: object = {}) => ({ type: 'tool_call', name, count: 1, status: 'success', ...extra });
const conv = (turns: object[], extra: object = {}) => ({
  id: 'c1', workspace: '/home/ada/code/siftd', project: 'siftd', model: 'claude-fable-5-2', started_at: '2026-11-27T23:48:00Z',
  total_tokens: 11_525_408, cost: 9.8925, tags: ['review'], turns, ...extra,
});
const base = { shown: 99, zone: 'UTC', title: 'What the listing calls it', via: 'claude_code', viaName: 'Claude Code', by: 'anthropic', ore: 'ore.clay' };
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
  const hidden = toTranscript(conv([turnOf('Visible.', []), TURN]), { ...base, show: 'ran,thought', shown: 1 });
  expect(hidden.turns.map((turn) => turn.prompt)).toEqual(['Visible.']);
  // The key that lets the failed calls through goes to the first of them, in a turn that may not be laid yet.
  expect([hidden.fails, t.fails]).toEqual([[1], [0]]);
  expect(hidden.layers).toEqual(t.layers);

  const empty = run(conv([{ timestamp: '', prompt: 'x', narrative: [] }]));
  expect(empty.layers.map((l) => [l.key, l.count])).toEqual([['thought', 0], ['calls', 0], ['failed', 0]]);
});

const shape = (t: ReturnType<typeof run>, n = 0) => t.turns[n]!.events.map((e) => [e.key, e.kind, e.count, e.failed, e.body]);

test('with nothing on, prose passes and every run held back is one fold', () => {
  expect(shape(run(conv([TURN])))).toEqual([
    ['t0-0', 'fold', 4, 1, '3 tool calls · shell.execute ×2 · file.read · 1 thought'],
    ['t0-4', 'said', 0, 0, 'Read it.'],
    ['t0-6', 'fold', 2, 0, '2 tool calls · search.grep · file.edit'],
  ]);
});

test('thought passes alone, and a family passes only its own calls', () => {
  expect(shape(run(conv([TURN]), 'thought')).map((e) => e[1])).toEqual(['thought', 'fold', 'said', 'fold']);
  const ran = run(conv([TURN]), 'ran');
  expect(shape(ran)).toEqual([
    ['t0-0', 'fold', 1, 0, '1 thought'],
    ['t0-1', 'call', 2, 0, ''],
    ['t0-3', 'fold', 1, 1, '1 tool call · file.read'],
    ['t0-4', 'said', 0, 0, 'Read it.'],
    ['t0-6', 'fold', 2, 0, '2 tool calls · search.grep · file.edit'],
  ]);
  expect(ran.turns[0]!.events[1]).toEqual({ key: 't0-1', kind: 'call', family: 'ran', name: 'shell.execute', body: '', parts: [], count: 2, failed: 0, open: 0, callId: '', moment: '', matches: 0, match: '', laid: false });
});

test('calls passes every call; failed passes only failures', () => {
  expect(shape(run(conv([TURN]), 'calls')).map((e) => e[1])).toEqual(['fold', 'call', 'call', 'said', 'call', 'call']);
  const failed = run(conv([TURN]), 'failed');
  expect(shape(failed).map((e) => e[1])).toEqual(['fold', 'call', 'said', 'fold']);
  expect(failed.turns[0]!.events[1]).toMatchObject({ name: 'file.read', failed: 1, family: 'read' });
  const both = run(conv([TURN]), 'failed,ran');
  expect(shape(both).map((e) => e[1])).toEqual(['fold', 'said', 'fold']);
  const readFailed = run(conv([TURN]), 'failed,read');
  expect(shape(readFailed).map((e) => e[1])).toEqual(['fold', 'call', 'said', 'fold']);
});

const SUMMARY = {
  timestamp: TURN.timestamp, prompt: TURN.prompt,
  narrative: [
    { type: 'thinking', content: 'hmm' },
    { type: 'tool_calls', tools: [{ name: 'shell.execute', count: 2, status: 'success' }, { name: 'file.read', count: 1, status: 'error' }] },
    { type: 'text', content: 'Read it.' },
    { type: 'text', content: '   ' },
    { type: 'tool_calls', tools: [{ name: 'search.grep', count: 1 }, { name: 'file.edit', count: 1, status: 'success' }] },
  ],
};

test('a tool_calls summary counts as the calls it stands for: the layers, the folds and the core', () => {
  const rich = run(conv([TURN]), 'ran,thought'), sum = run(conv([SUMMARY]), 'ran,thought');
  expect(sum.layers).toEqual(rich.layers);
  expect(sum.beds).toEqual(rich.beds);
  expect(sum.art).toEqual(rich.art);
  expect(sum.turns[0]!.plug).toEqual(rich.turns[0]!.plug);
  expect([sum.turns[0]!.calls, sum.turns[0]!.failed]).toEqual([5, 1]);
  expect(shape(run(conv([SUMMARY])))).toEqual([
    ['t0-0', 'fold', 4, 1, '3 tool calls · shell.execute ×2 · file.read · 1 thought'],
    ['t0-4', 'said', 0, 0, 'Read it.'],
    ['t0-6', 'fold', 2, 0, '2 tool calls · search.grep · file.edit'],
  ]);
  const lit = run(conv([SUMMARY]), 'calls').turns[0]!.events;
  expect(lit.filter((e) => e.kind === 'call').map((e) => [e.key, e.family, e.name, e.body, e.count, e.failed, e.callId])).toEqual([
    ['t0-1', 'ran', 'shell.execute', '', 2, 0, ''],
    ['t0-3', 'read', 'file.read', '', 1, 1, ''],
    ['t0-6', 'searched', 'search.grep', '', 1, 0, ''],
    ['t0-7', 'edited', 'file.edit', '', 1, 0, ''],
  ]);
  for (const l of ['ran', 'read', 'searched', 'edited', 'calls']) expect(run(conv([SUMMARY])).layers.find((x) => x.key === l)!.count).toBeGreaterThan(0);
});

test('the detail route\'s base: a run of one name and status is one call line, its id only when it is one call', () => {
  const t = run(conv([turnOf('p', [
    { type: 'tool_call', name: 'shell.execute', count: 3, status: 'success', event_id: 'R1' },
    { type: 'tool_call', name: 'shell.execute', count: 1, status: 'error', tool_call_id: 'K4', event_id: 'R1' },
    { type: 'tool_call', name: 'file.read', count: 1, status: 'success', tool_call_id: 'K5', event_id: 'R1' },
  ])]), 'calls');
  expect(t.turns[0]!.events.map((e) => [e.key, e.family, e.body, e.count, e.failed, e.callId])).toEqual([
    ['t0-0', 'ran', '', 3, 0, ''],
    ['t0-3', 'ran', '', 1, 1, 'K4'],
    ['t0-4', 'read', '', 1, 0, 'K5'],
  ]);
  expect(t.layers.map((l) => [l.key, l.count])).toEqual([['thought', 0], ['calls', 5], ['ran', 4], ['read', 1], ['failed', 1]]);
});

// siftd's `error_count` is the calls that came back with an error, and the field's notch is that count. A call that never came back,
// or that a person stopped, is neither.
test('only an error is a failure: a call nothing came back from is said as that, and counted nowhere as failed', () => {
  const turns = [turnOf('Go.', [
    call('shell.execute', { status: 'error', tool_call_id: 'K1' }),
    call('shell.execute', { status: 'pending', tool_call_id: 'K2' }),
    call('file.read', { status: 'cancelled', tool_call_id: 'K3' }),
    call('file.read', { status: undefined, tool_call_id: 'K4' }),
  ]), turnOf('Again.', [call('task.spawn', { status: 'pending', count: 3 })])];
  const held = run(conv(turns)), told = held.turns.map((t) => t.events.map((e) => [e.kind, e.failed, e.open]));
  expect(told).toEqual([[['fold', 1, 1]], [['fold', 0, 3]]]);
  expect(held.layers.find((l) => l.key === 'failed')!.count).toBe(1);
  expect(held.beds.map((b) => b.failed)).toEqual([1, 0]);
  expect(held.beds[1]!.label).toBe('Turn 1, 23:48: 3 tool calls');
  expect(held.turns.map((t) => t.failed)).toEqual([1, 0]);
  expect(callsOf(turns.map((t) => itemsOf(t.narrative))).map((c) => c.failed)).toEqual([1, 0]);

  const failures = run(conv(turns), 'failed').turns[0]!.events;
  expect(failures.map((e) => [e.kind, e.callId])).toEqual([['call', 'K1'], ['fold', '']]);
  const open = run(conv(turns), 'calls');
  expect(open.turns[0]!.events.map((e) => [e.callId, e.failed, e.open])).toEqual([['K1', 1, 0], ['K2', 0, 1], ['K3', 0, 0], ['K4', 0, 0]]);
  expect(open.unanswered).toEqual(['K2']);
});

// A turn comes as a run of calls to a line, and once a line in it is opened with every call apart: a line keeps its name through both,
// so the one that was pressed is the one that opens.
test('a folded line opens itself, and only itself: what it holds is laid under it, and every other line stays as it was', () => {
  const apart = [TURN, turnOf('And then?', [
    call('shell.execute', { event_id: 'R1', tool_call_id: 'K1' }), call('shell.execute', { event_id: 'R1', tool_call_id: 'K2' }), call('file.read', { event_id: 'R1', tool_call_id: 'K3' }),
    { type: 'text', content: 'Half way.' }, { type: 'thinking', content: 'hm' }, call('file.edit', { tool_call_id: 'K4' }), { type: 'text', content: 'Done.' }, call('task.spawn', { tool_call_id: 'K5' }),
  ])];
  const inRuns = [TURN, { ...apart[1]!, narrative: [call('shell.execute', { count: 2 }), ...(apart[1] as typeof TURN).narrative.slice(2)] }];
  const folds = (t: ReturnType<typeof run>) => t.turns.flatMap((turn) => turn.events.filter((e) => e.kind === 'fold'));
  const closed = folds(run(conv(inRuns)));
  expect(closed.map((e) => [e.key, e.laid])).toEqual([['t0-0', false], ['t0-6', false], ['t1-0', false], ['t1-4', false], ['t1-7', false]]);
  for (const line of closed) {
    const open = run(conv(apart), line.key), events = open.turns.flatMap((turn) => turn.events), at = events.findIndex((e) => e.key === line.key);
    expect(folds(open)).toEqual(closed.map((e) => (e.key === line.key ? { ...e, laid: true } : e)));
    const under = events.filter((e) => e.key.startsWith('in-'));
    expect(under.reduce((n, e) => n + Math.max(1, e.count), 0)).toBe(line.count);
    expect(events.slice(at + 1, at + 1 + under.length)).toEqual(under);
    expect(new Set(events.map((e) => e.key)).size).toBe(events.length);
    expect(open.layers.every((l) => !l.on)).toBe(true);
  }
  // Going to a match cuts a closed line in two, and leaves an open one whole.
  const sought: Sought = { moments: [{ event: 'K2', turn: 1, kind: 'call', ordinal: 1 }], words: [], best: 0, all: true, near: false };
  const kinds = (show: string) => toTranscript(conv(apart), { ...base, show, sought, at: 0 }).turns[1]!.events.slice(0, 4).map((e) => [e.kind, e.laid, e.moment]);
  expect(kinds('')).toEqual([['fold', false, ''], ['call', false, 'now'], ['fold', false, ''], ['said', false, '']]);
  expect(kinds('t1-0')).toEqual([['fold', true, ''], ['call', false, ''], ['call', false, 'now'], ['call', false, '']]);
});

test('a summary says a name failed, not how often: it counts as one failure, the least it can be', () => {
  const t = run(conv([turnOf('p', [{ type: 'tool_calls', tools: [{ name: 'shell.execute', count: 3, status: 'error' }, { name: 'file.read', count: 2, status: 'success' }] }])]));
  expect(t.layers.find((l) => l.key === 'failed')!.count).toBe(1);
  expect(t.layers.find((l) => l.key === 'calls')!.count).toBe(5);
  expect([t.beds[0]!.calls, t.beds[0]!.failed]).toEqual([5, 1]);
  const empty = run(conv([turnOf('p', [{ type: 'tool_calls', tools: [] }, { type: 'tool_calls' }])]));
  expect(empty.layers.find((l) => l.key === 'calls')!.count).toBe(0);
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

const raw = (code: string) => summarizeInput(JSON.stringify({ raw: code }));

test('codex code mode: the line names what its tools were handed', () => {
  expect(raw('const c=eval(load("cmd"));text((await c("git status --short",900)).output)\n')).toBe('git status --short');
  expect(raw('text(await eval(load("run"))(`sed -n \'1,40p\' src/a.py`))')).toBe("sed -n '1,40p' src/a.py");
  expect(raw('text(await tools.exec_command({cmd:"rg -n foo src",workdir:"/w/x",max_output_tokens:300}))')).toBe('rg -n foo src');
  expect(raw('for(const r of await Promise.allSettled([tools.exec_command({cmd:"ls -a"}),tools.exec_command({cmd:`cat a.txt\nwc -l b`}),tools.exec_command({cmd:"rg \\"x y\\" ."})]))text(r)'))
    .toBe('ls -a · cat a.txt wc -l b · rg "x y" .');
  expect(raw("text((await Promise.all(['git log -1','git diff --stat'].map(cmd=>tools.exec_command({cmd})))).map(x=>x.output).join('\\n'))"))
    .toBe('git log -1 · git diff --stat');
  expect(raw('text(await tools.apply_patch("*** Begin Patch\\n*** Update File: src/a.ts\\n@@\\n-x\\n+y\\n*** Add File: src/b.ts\\n+z\\n*** End Patch\\n"))'))
    .toBe('patch src/a.ts, src/b.ts');
  expect(raw('text(await tools.write_stdin({session_id:4812,chars:"",yield_time_ms:30000}))')).toBe('write_stdin session 4812');
  expect(raw('text(await tools.write_stdin({session_id:7,chars:"y\\n"}))')).toBe('y');
  expect(raw('await tools.view_image({path:"/tmp/shot.png"})')).toBe('/tmp/shot.png');
});

test('codex code mode: plumbing, output handling and regexes are not commands', () => {
  expect(raw('const r=await c("pytest -q");text("== tests");text(r.output.split("\\n").filter(l=>l.includes("FAILED")).join("\\n"))')).toBe('pytest -q');
  expect(raw('store("c",`(cmd,n=750)=>tools.exec_command({cmd,max_output_tokens:n})`);const c=eval(load("c"));text((await c("make test")).output)')).toBe('make test');
  expect(raw('const d="/w/proj";text((await tools.exec_command({cmd:"ls",workdir:d})).output)')).toBe('ls · /w/proj');
  expect(raw('const r=await c("grep -n x f");text(r["output"].replace(/"/g,"\'"))')).toBe('grep -n x f');
  expect(raw('text(await tools.exec_command({cmd:`tail -5 /tmp/alert-tools.log`}))')).toBe('tail -5 /tmp/alert-tools.log');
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
  expect(s({ command: ['bash', '-lc', 'ls -la'] })).toBe('ls -la');
  expect(s({ command: ['git', 'status'] })).toBe('git status');
  expect(summarizeInput('*** Begin Patch\n*** Delete File: old.txt\n*** End Patch')).toBe('patch old.txt');
});

test('folds name at most four tools, most used first, then count the rest', () => {
  const names = ['a.one', 'b.two', 'c.three', 'd.four', 'e.five', 'f.six'];
  const narrative = [...names.map((n, i) => call(n, { count: i === 3 ? 5 : 1 })), { type: 'thinking', content: 'x' }, { type: 'thinking', content: 'y' }];
  const [fold] = run(conv([{ timestamp: '', prompt: 'p', narrative }])).turns[0]!.events;
  expect(fold!.body).toBe('10 tool calls · d.four ×5 · a.one · b.two · c.three · +2 more · 2 thoughts');
  expect(fold!.count).toBe(12);
});

const turnOf = (prompt: string, narrative: object[]) => ({ timestamp: '2026-11-27T23:48:00Z', prompt, narrative });

test('the core is every turn of the conversation, a bed each, whatever is shown', () => {
  const t = toTranscript(conv([TURN, TURN, TURN]), { ...base, show: '', shown: 1 });
  expect(t.turns).toHaveLength(1);
  expect(t.beds.map((b) => [b.key, b.first, b.last])).toEqual([['bed-0', 0, 0], ['bed-1', 1, 1], ['bed-2', 2, 2]]);
  expect(t.perBed).toBe(1);
  expect(run(conv([])).beds).toEqual([]);
});

test('a bed holds its kinds as shares in the order a turn runs: asked, thought, tools; said is the rest', () => {
  const [b] = run(conv([TURN])).beds;
  const all = 18 + 3 + 5 * 40 + 8;
  expect(b!.asked).toBeCloseTo(18 / all, 4);
  expect(b!.thought).toBeCloseTo(3 / all, 4);
  expect(b!.tools).toBeCloseTo((5 * 40) / all, 4);
  expect(1 - b!.asked - b!.thought - b!.tools).toBeCloseTo(8 / all, 3);
  expect([b!.calls, b!.failed]).toEqual([5, 1]);
  expect(b!.weight).toBeCloseTo(Math.sqrt(all / 40), 2);
  expect(b!.label).toBe('Turn 0, 23:48: 5 tool calls, 1 failed, thought');
  const words = run(conv([turnOf('', [{ type: 'text', content: 'Only words.' }])])).beds[0]!;
  expect([words.asked, words.thought, words.tools, words.calls]).toEqual([0, 0, 0, 0]);
  expect(words.label).toBe('Turn 0, 23:48');
});

test('a bed\'s tools are lit when some call in it passes the layers that are on', () => {
  const lit = (show: string) => run(conv([TURN]), show).beds[0]!.toolsOn;
  expect(lit('')).toBe(false);
  expect(lit('thought')).toBe(false);
  expect(lit('calls')).toBe(true);
  expect(lit('ran')).toBe(true);
  expect(lit('fetched')).toBe(false);
  expect(lit('failed')).toBe(true);
  expect(lit('failed,edited')).toBe(false);
});

test('a bed stands as the root of what it holds: never under 1, taller as it holds more', () => {
  const bed = (n: number) => run(conv([turnOf('p', [call('shell.execute', { count: n })])])).beds[0]!.weight;
  const ws = [1, 4, 16, 64, 256].map(bed);
  for (let i = 1; i < ws.length; i += 1) expect(ws[i]!).toBeGreaterThan(ws[i - 1]!);
  expect(ws[4]! / ws[2]!).toBeCloseTo(4, 0);  // sixteen times the calls, four times the thickness
  expect(run(conv([turnOf('', [])])).beds[0]!.weight).toBe(1);
});

test('a long core stays light: past BEDS_MAX turns neighbours share a bed, every turn in exactly one, in order', () => {
  const many = (n: number) => run(conv(Array.from({ length: n }, (_, i) => turnOf(`p${i}`, [call('file.read', { count: 1 + (i % 5) }), { type: 'text', content: 'ok' }]))));
  for (const n of [1, 9, 60, 61, 300, 1234]) {
    const t = many(n);
    const per = Math.ceil(n / 60);
    expect(t.perBed).toBe(per);
    expect(t.beds.length).toBe(Math.ceil(n / per));
    expect(t.beds[0]!.first).toBe(0);
    expect(t.beds.at(-1)!.last).toBe(n - 1);
    t.beds.forEach((b, j) => {
      if (j > 0) expect(b.first).toBe(t.beds[j - 1]!.last + 1);
      expect(b.last - b.first + 1).toBeLessThanOrEqual(per);
    });
    expect(t.beds.reduce((s, b) => s + b.calls, 0)).toBe(Array.from({ length: n }, (_, i) => 1 + (i % 5)).reduce((s, x) => s + x, 0));
  }
  expect(many(97).beds[0]!.label).toBe('Turns 0 to 1: 3 tool calls');
});

test('the depth is stamped every ten turns, or at a wider step when beds are shared, never two labels within eight beds', () => {
  const ticks = (n: number) => run(conv(Array.from({ length: n }, () => turnOf('p', [{ type: 'text', content: 'ok' }])))).beds;
  expect(ticks(60).filter((b) => b.tick !== '').map((b) => [b.first, b.tick])).toEqual([[10, '10'], [20, '20'], [30, '30'], [40, '40'], [50, '50']]);
  expect(ticks(10).every((b) => b.tick === '')).toBe(true);
  expect(coreScale(60)).toEqual({ per: 1, step: 10 });
  expect(coreScale(97)).toEqual({ per: 2, step: 20 });
  expect(coreScale(240)).toEqual({ per: 4, step: 50 });
  expect(coreScale(500)).toEqual({ per: 9, step: 100 });
  for (const n of [97, 300, 1234, 20000]) {
    const beds = ticks(n);
    const { step } = coreScale(n);
    const at = beds.flatMap((b, j) => (b.tick === '' ? [] : [j]));
    expect(at.length).toBe(Math.floor((n - 1) / step));
    for (let k = 1; k < at.length; k += 1) expect(at[k]! - at[k - 1]!).toBeGreaterThanOrEqual(8);
    for (const j of at) {
      const d = Number(beds[j]!.tick);
      expect(d % step).toBe(0);
      expect(d >= beds[j]!.first && d <= beds[j]!.last).toBe(true);
    }
  }
});

test('the beds lie end to end by weight, so the pyrite mark can be laid over one by its place', () => {
  const turns = Array.from({ length: 12 }, (_, i) => turnOf('p', [call('shell.execute', { count: i === 5 ? 400 : 1 })]));
  const beds = run(conv(turns)).beds;
  expect(beds[0]!.top).toBe(0);
  for (let j = 1; j < beds.length; j += 1) expect(beds[j]!.top).toBeCloseTo(beds[j - 1]!.top + beds[j - 1]!.span, 4);
  expect(beds.at(-1)!.top + beds.at(-1)!.span).toBeCloseTo(1, 4);
  const all = beds.reduce((s, b) => s + b.weight, 0);
  for (const b of beds) expect(b.span).toBeCloseTo(b.weight / all, 3);
  const raw = turns.map((_, i) => Math.max(1, Math.sqrt((1 + (i === 5 ? 400 : 1) * 40) / 40)));
  const mean = raw.reduce((s, x) => s + x, 0) / raw.length;
  expect(beds[0]!.weight).toBeCloseTo(Math.max(raw[0]!, 0.4 * mean), 1);
  expect(beds[0]!.weight).toBeGreaterThan(raw[0]!);
  expect(beds[5]!.weight).toBeCloseTo(raw[5]!, 1);
});

const stopsOf = (art: string[]) => art.map((layer) => layer.split(', ').map((st) => {
  const [colour, a, z] = st.split(' ');
  return { colour: colour!, from: parseFloat(a!) / 100, to: parseFloat(z!) / 100 };
}));
const colourAt = (art: string[], y: number) => {
  for (const layer of stopsOf(art)) for (const s of layer) if (y >= s.from && y < s.to && s.colour !== 'transparent') return s.colour;
  return 'transparent';
};

test('the core at rest is painted: at most four gradients of at most 64 stops, each running 0 to 100% in order', () => {
  const many = (n: number, show = '') => run(conv(Array.from({ length: n }, (_, i) => turnOf(`prompt ${i}`, [
    ...(i % 3 === 0 ? [{ type: 'thinking', content: 'hmm, let me see' }] : []), call('file.read', { count: 1 + (i % 4) }), { type: 'text', content: 'done '.repeat(i % 7) },
  ]))), show);
  for (const n of [1, 7, BEDS_MAX, BEDS_MAX + 1, 300, 2000]) for (const show of ['', 'calls', 'thought', 'calls,thought']) {
    const t = many(n, show);
    expect(t.art.length).toBeGreaterThan(0);
    expect(t.art.length).toBeLessThanOrEqual(4);
    for (const layer of stopsOf(t.art)) {
      expect(layer.length).toBeLessThanOrEqual(64);
      expect(layer[0]!.from).toBe(0);
      expect(layer.at(-1)!.to).toBeCloseTo(1, 5);
      for (let k = 1; k < layer.length; k += 1) expect(layer[k]!.from).toBeCloseTo(layer[k - 1]!.to, 5);
    }
  }
});

test('the painting: asked is ink at each bed\'s head; a held kind is flat line; what passes and what was said are clear', () => {
  const two = (show: string) => run(conv([TURN, turnOf('Next.', [{ type: 'text', content: 'x'.repeat(400) }])]), show);
  const t = two('');
  const [a, b] = t.beds;
  const mid = (from: number, to: number) => (from + to) / 2;
  const asked0 = a!.top + Math.max(a!.asked * a!.span, 0.0025);
  const thought0 = asked0 + a!.thought * a!.span, tools0 = thought0 + a!.tools * a!.span;
  expect(colourAt(t.art, mid(a!.top, asked0))).toBe('ink');
  expect(colourAt(t.art, mid(thought0, tools0))).toBe('line');
  expect(colourAt(t.art, mid(tools0, a!.top + a!.span))).toBe('transparent');
  expect(colourAt(t.art, b!.top + 0.0005)).toBe('ink');
  expect(colourAt(t.art, b!.top + b!.span * 0.9)).toBe('transparent');
  const lit = two('calls,thought');
  expect(colourAt(lit.art, mid(thought0, tools0))).toBe('transparent');
  expect(stopsOf(lit.art).flat().some((s) => s.colour === 'line')).toBe(false);
  expect(coreArt(t.beds, false)).toEqual(t.art);
});

test('each shown turn carries a plug cut from its own bed', () => {
  const t = run(conv([TURN, turnOf('Next.', [{ type: 'text', content: 'Done.' }])]), 'calls');
  t.turns.forEach((turn, i) => {
    const { tick: _t, label: _l, top: _p, span: _s, ...bed } = t.beds[i]!;
    const { tick, label, top, span, ...plug } = turn.plug;
    expect(plug).toEqual(bed);
    expect([tick, label, top, span]).toEqual(['', '', 0, 1]);
  });
  expect([t.turns[0]!.calls, t.turns[0]!.failed]).toEqual([5, 1]);
});

test('headers and turn fields', () => {
  const t = run(conv([TURN, { timestamp: '2026-11-28T00:10:00Z', prompt: null, narrative: [] }]));
  expect(t.title).toBe('What the listing calls it');
  expect(t.workspace).toBe('siftd');
  expect(t.path).toBe('/home/ada/code/siftd');
  expect(t.started).toBe('Fri 27 Nov 2026, 23:48');
  expect(t.tokens).toBe('11.5M');
  expect(t.cost).toBe('$9.89');
  expect(t.total).toBe(2);
  expect(t.via).toBe('claude_code');
  expect(t.turns.map((x) => [x.key, x.n, x.when, x.prompt])).toEqual([['turn-0', '00', '23:48', 'Review it.\nPlease.'], ['turn-1', '01', '00:10', '']]);
  expect(t.turns[1]!.plug.weight).toBe(1);
  expect(t.beds[1]!.weight).toBe(1);
  expect(toTranscript(conv([TURN, TURN]), { ...base, show: '', shown: 1 }).turns).toHaveLength(1);
  expect(toTranscript(conv([TURN, TURN]), { ...base, show: '', shown: 1 }).total).toBe(2);
});

test('a link to a file on the machine is shown as code; a web link stays a link', () => {
  expect(unlinkLocal('See [schema.sql](/home/ada/code/siftd/schema.sql) and [the docs](https://example.org/a).'))
    .toBe('See `schema.sql` and [the docs](https://example.org/a).');
  expect(unlinkLocal('[`a.ts`](src/a.ts:12) [top](#top)')).toBe('`a.ts` [top](#top)');
});

test('what the harness said is apart from the prompt, folded when long, and weighs nothing as asked', () => {
  const out = (inside: string) => `<local-command-stdout>${inside}</local-command-stdout>`;
  const turn = (prompt: string | null, extra: object = {}) => ({ timestamp: '', prompt, narrative: [], ...extra });
  const t = run(conv([
    turn(`<command-name>/effort</command-name><command-args>med</command-args>${out('Set to medium')}`),
    turn(out('one\ntwo\nthree\nfour')), turn(out('')), turn(out('x'.repeat(161))),
    turn('<task-notification><task-id>b1</task-id>\n<status>done</status>\n<summary>The build\nis done</summary>\n</task-notification>'),
    turn(null, { injected: 'system reminder' }), turn(null),
  ]));
  expect(t.turns.map((x) => [x.prompt, ...x.told.map((p) => [p.line.slice(0, 20), p.more])])).toEqual([
    ['/effort med', ['Set to medium', '']], ['', ['one', '4 lines']], ['', ['no output', '']], ['', ['x'.repeat(20), '161 characters']],
    ['', ['The build is done', '4 lines']], ['', ['system reminder', '']], [''],
  ]);
  expect(t.turns[1]!.told[0]!.body).toBe('one\ntwo\nthree\nfour');
  expect(t.turns.map((x) => x.plug.asked)).toEqual([1, 0, 0, 0, 0, 0, 0]);
});

test('a match lands on the words that are shown: in the command, in what it printed, or on nothing', () => {
  const turns = ['<command-name>/effort</command-name><command-args>med</command-args><local-command-stdout>Set to medium</local-command-stdout>', 'Is stdout empty?', '<local-command-stdout>all quiet</local-command-stdout>']
    .map((prompt, i) => ({ timestamp: '', prompt, prompt_id: `P${i}`, narrative: [] }));
  const at = (words: string[], ...on: number[]): Sought => {
    const moments = on.map((turn): Moment => ({ event: `P${turn}`, turn, kind: 'asked', ordinal: turn }));
    return inSight({ moments, words, best: 0, all: true, near: false }, turns);
  };
  const lit = (sought: Sought) => toTranscript(conv(turns), { ...base, show: '', sought, at: sought.best }).turns.map((x) => [x.moment, ...x.told.map((p) => p.moment)]);
  expect(lit(at(['med'], 0))).toEqual([['now', ''], [''], ['', '']]);
  expect(lit(at(['medium'], 0))).toEqual([['', 'now'], [''], ['', '']]);
  // siftd found it in the tags' names too; there it is nowhere on the page, and the first that is shown is the one to be at.
  expect(at(['stdout'], 0, 1, 2).moments.map(momentKey)).toEqual(['P1 asked']);
  expect(lit(at(['stdout'], 0, 1, 2))).toEqual([['', ''], ['now'], ['', '']]);
  expect(at(['local'], 0, 2)).toMatchObject({ moments: [], best: -1 });
  // Near a meaning there are no words: the passage is where it is, whoever said it.
  expect(lit(at([], 2))).toEqual([['', ''], [''], ['', 'now']]);
});

// ---- What was pasted into a prompt, and the turns nobody said anything in ---------------------------------------

const paste = (id: string, text: string) => `<pasted_content id="${id}">\n${text}\n</pasted_content id="${id}">`;

test('what was pasted is told from what was typed, and its wrapper is on no page', () => {
  const pieces = (prompt: string) => askedIn({ prompt }).parts.map((p) => [p.pasted ? 'pasted' : 'typed', p.text]);
  expect(pieces(`\n\n${paste('05d6', 'A plan.\n\n  Step one.')}`)).toEqual([['pasted', 'A plan.\n\n  Step one.']]);
  expect(pieces(`Look at this:\n\n${paste('a1', 'one')}\n\nand this\n${paste('b2', 'two')}\nWhat do you think?`))
    .toEqual([['typed', 'Look at this:'], ['pasted', 'one'], ['typed', 'and this'], ['pasted', 'two'], ['typed', 'What do you think?']]);
  // A paste that holds another's wrapper ends at its own; one that never ends is the person's words, as they are.
  expect(pieces(paste('out', `before ${paste('in', 'x')} after`))).toEqual([['pasted', `before ${paste('in', 'x')} after`]]);
  expect(pieces('What is <pasted_content id="x"> for?')).toEqual([['typed', 'What is <pasted_content id="x"> for?']]);
  // The harness's own block before it still comes off, and one inside it does not.
  expect(askedIn({ prompt: `<system-reminder>Be kind.</system-reminder>\n${paste('c3', '<system-reminder>quoted</system-reminder>')}` }))
    .toMatchObject({ harness: ['Be kind.'], parts: [{ text: '<system-reminder>quoted</system-reminder>', pasted: true }] });
  // With nothing pasted a prompt is as it was, to the space.
  expect(askedIn({ prompt: '  Two\n lines. \n' })).toEqual({ typed: '  Two\n lines. \n', harness: [], parts: [{ text: '  Two\n lines. \n', pasted: false }] });
});

test('a prompt comes in pieces only where some of it was pasted, and a word is marked in the piece it is in', () => {
  const sought = (words: string[]): Sought => ({ moments: [{ kind: 'asked', turn: 0, event: 'p0', ordinal: 0 }], words, best: 0, all: true, near: false });
  const turns = [{ timestamp: TURN.timestamp, prompt_id: 'p0', prompt: `Read this.\n${paste('a1', 'The [wick](notes.md) is trimmed.')}`, narrative: [] }, TURN];
  const lay = (words: string[]) => toTranscript(conv(turns), { ...base, show: '', sought: sought(words), at: 0 }).turns;
  expect(lay(['wick'])[0]!.pieces).toEqual([
    { key: 'turn-0-asked-0', text: 'Read this.', pasted: false, moment: '' }, { key: 'turn-0-asked-1', text: 'The `wick` is trimmed.', pasted: true, moment: 'now' }]);
  expect(lay(['read'])[0]!.pieces.map((p) => p.moment)).toEqual(['now', '']);
  expect(lay(['read'])[1]!.pieces).toEqual([]);
  // The wrapper's name is not on the page, so it is no match.
  expect(inSight(sought(['pasted_content']), turns).moments).toEqual([]);
  expect(inSight(sought(['wick']), turns).moments).toHaveLength(1);
});

test('the turns at the start nobody said anything in are counted, and never one that somebody did', () => {
  const at = { timestamp: TURN.timestamp, narrative: [] as object[] };
  const caveat = { ...at, prompt: null, injected: 'local command caveat' };
  const bare = (name: string, args = '') => ({ ...at, prompt: `<command-name>/${name}</command-name>\n<command-message>${name}</command-message>\n<command-args>${args}</command-args>` });
  const quiet = (...turns: object[]) => { const t = run(conv(turns)); return [t.quiet, t.quietSaid]; };
  expect(quiet(caveat, bare('clear'), TURN)).toEqual([2, 'local command caveat · /clear']);
  expect(quiet(caveat, caveat, TURN)).toEqual([2, 'local command caveat']);
  expect(quiet(TURN, caveat, TURN)).toEqual([0, '']);
  // Words after a command are words; so is a command something answered, and a prompt nothing did.
  expect(quiet(bare('goal', 'finish it'), TURN)).toEqual([0, '']);
  expect(quiet({ ...bare('review'), narrative: [{ type: 'text', content: 'Reviewed.' }] }, TURN)).toEqual([0, '']);
  expect(quiet({ ...at, prompt: 'Are you there?' }, TURN)).toEqual([0, '']);
  // With nobody ever speaking there is nothing they come before: all are laid.
  expect(quiet(caveat, bare('clear'))).toEqual([0, '']);
  // They are folded, not gone: every turn is there under its own number, and counted.
  const t = run(conv([caveat, bare('clear'), TURN]));
  expect([t.total, t.beds.length, ...t.turns.map((x) => x.n)]).toEqual([3, 3, '00', '01', '02']);
});

test('siftd\'s own tags are called what they mean; what a filter writes is the tag itself; those of its project come last, and say whose they are', () => {
  const worn = run(conv([TURN], { tags: ['siftd:derivative', 'siftd:unanswered', 'review'] })).tags;
  const its = { given: false, lead: '' };
  expect(worn).toEqual([{ name: 'siftd:derivative', said: 'searched siftd', ...its }, { name: 'siftd:unanswered', said: 'prompt no model answered', ...its }, { name: 'review', said: 'review', ...its }]);
  const given = run(conv([TURN], { tags: ['a', 'mine', 'z'], project_tags: ['z', 'a', 'taken off here'] })).tags;
  expect(given.map((t) => [t.name, t.given, t.lead])).toEqual([['mine', false, ''], ['a', true, 'from siftd'], ['z', true, '']]);
});

test('by what its project is known, in words, and whether it is a guess', () => {
  const known = (over: object) => { const { workspace, known, guess } = run(conv([TURN], over)); return [workspace, known, guess]; };
  expect([
    { project_by: 'repository', project_from: { folder: '/home/ada/code/siftd' } }, { project_by: 'said' }, { project_by: 'said', project_from: { conversation: 's_1' } },
    { project_by: 'place', project_from: { folder: '/home/ada/code' } }, { project_by: 'place', project_from: { repository: 'github.com/ada' } },
    { project_by: 'files' }, { project_by: 'sender', project_from: { conversation: 's_1' } }, { project_by: 'folder' }, { project_by: 'elsewhere' }, { project_by: 'something new' }, { project: null, project_by: null }, { project: null, project_by: 'elsewhere' },
    // Said, and of a project that this siftd is not to hear of: that is not none.
    { project: null, project_by: 'said' }, { project: null, project_by: 'said', project_from: { conversation: 's_1' } }, { project: null, project_by: 'place', project_from: { repository: 'github.com/ada' } },
  ].map(known)).toEqual([
    ['siftd', 'By the repository it ran in.', false], ['siftd', 'Somebody said so.', false], ['siftd', 'Somebody said so of the conversation that sent it.', false],
    ['siftd', 'By a rule for /home/ada/code.', false], ['siftd', 'By a rule for github.com/ada.', false],
    ['siftd', 'A guess: most of the files it touched are in it.', true], ['siftd', 'A guess: the conversation that sent it is in it.', true], ['siftd', 'A guess, by the folder it ran in.', true], ['siftd', 'A guess: nothing here says so for certain.', true], ['siftd', 'A guess: nothing here says so for certain.', true],
    ['', 'In no project that siftd knows of.', false], ['', 'In no project that siftd knows of.', false],
    ['', 'It is in another project, one that does not come here. Somebody said so.', false], ['', 'It is in another project, one that does not come here. Somebody said so of the conversation that sent it.', false],
    ['', 'It is in another project, one that does not come here. By a rule for github.com/ada.', false],
  ]);
});

test('a copy that nobody but a server for some projects vouches for says so, in the words of `siftd show`', () => {
  expect(run(conv([TURN], { came_from: { server: 'work', device: 'laptop' } })).came).toBe('from work, which says it is laptop’s');
  expect(run(conv([TURN])).came).toBe('');
});
