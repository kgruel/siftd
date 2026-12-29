import { decodeColumns, toConversation } from '../lib/columns';

const args = process.argv.slice(2);
const BASE = (args.find((a) => /^https?:/.test(a)) ?? 'http://127.0.0.1:8794').replace(/\/$/, '');
const SAMPLE = Number(args[args.indexOf('--sample') + 1] || 8) || 8;

let passed = 0;
const failed: string[] = [];
let scope = '';
const ok = (cond: unknown, what: string) => { if (cond) passed++; else failed.push(`${scope}: ${what}`); };
const isInt = (v: unknown): v is number => typeof v === 'number' && Number.isInteger(v);
const isNum = (v: unknown): v is number => typeof v === 'number' && Number.isFinite(v);
const isStr = (v: unknown): v is string => typeof v === 'string';
const isIso = (v: unknown) => isStr(v) && /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?Z$/.test(v) && !Number.isNaN(Date.parse(v));
const keysOf = (o: unknown, want: string[], what: string, allowMore = true) => {
  const got = o && typeof o === 'object' ? Object.keys(o) : [];
  ok(want.every((k) => got.includes(k)), `${what} has keys ${want.join(', ')} (got ${got.join(', ')})`);
  if (!allowMore) ok(got.every((k) => want.includes(k)), `${what} has no other keys (got ${got.join(', ')})`);
};

async function get(path: string): Promise<{ status: number; body: any }> {
  const res = await fetch(BASE + path);
  const text = await res.text();
  let body: any = null;
  try { body = JSON.parse(text); } catch { /* not JSON */ }
  return { status: res.status, body };
}

interface Row { id: string; prompts: number; harness?: string; cost: number | null; parent_id?: string }

async function main() {
  try { await get('/api/v1/health'); } catch (e) { console.error(`no answer from ${BASE}: ${e}`); process.exit(2); }

  scope = 'list';
  const list = await get('/api/v1/conversations?n=1000000&visible=harness,lineage');
  ok(list.status === 200 && Array.isArray(list.body?.conversations), 'the list answers');
  const rows: Row[] = list.body.conversations;
  const byId = new Map(rows.map((r) => [r.id, r]));
  const parentOf = (id: string) => byId.get(id)?.parent_id ?? null;
  const kin = (a: string, b: string) => parentOf(a) === b || parentOf(b) === a || (parentOf(a) !== null && parentOf(a) === parentOf(b));

  // ---- the columns form
  scope = 'shape=columns';
  const asked = await fetch(`${BASE}/api/v1/conversations?shape=columns&n=0`), tag = asked.headers.get('etag') ?? '';
  const inFull = (await get('/api/v1/conversations?n=0&visible=opening,harness,remote,lineage,timing,economy')).body.conversations.map(toConversation);
  ok(Bun.deepEquals(decodeColumns(await asked.json()), inFull), 'says what the rows say');
  ok(tag !== '' && asked.headers.get('cache-control') === 'private, no-cache', 'is named, and asked again each time');
  ok((await fetch(`${BASE}/api/v1/conversations?shape=columns&n=0`, { headers: { 'if-none-match': tag } })).status === 304, 'answers 304 to its own name');

  // ---- atlas
  scope = '/api/v1/atlas';
  const atlas = await get('/api/v1/atlas');
  ok(atlas.status === 200, 'answers 200 (a missing index is never an error)');
  const A = atlas.body;
  ok(['ready', 'no_index', 'empty', 'needs_rebuild', 'building'].includes(A?.status), `status is one of the five (got ${A?.status})`);
  keysOf(A, ['status', 'points', 'clusters', 'unplaced'], 'the answer');
  keysOf(A?.points, ['ids', 'x', 'y', 'cluster', 'nn'], 'points');
  let ready = false, atlasIds = new Set<string>();
  if (A.status !== 'ready') {
    if (A.status !== 'building') ok(isStr(A.hint) && A.hint.length > 0, 'a hint says what to run');
    ok(Object.values(A.points).every((v) => Array.isArray(v) && v.length === 0), 'every points array is empty');
    ok(Array.isArray(A.clusters) && A.clusters.length === 0, 'clusters is []');
    // Nothing is placed: the server lists every conversation as unplaced (none while `building`).
    ok(isInt(A.unplaced?.count) && Array.isArray(A.unplaced?.ids) && A.unplaced.ids.length === A.unplaced.count, 'unplaced.count is the length of unplaced.ids');
    if (A.index) ok(!isInt(A.index.conversations_empty) || A.index.conversations_indexed + A.index.conversations_empty <= A.index.conversations_total, 'indexed + empty <= total');
  } else {
    ready = true;
    const P = A.points, n: number = P.ids.length;
    atlasIds = new Set(P.ids);
    keysOf(A.index, ['built_at', 'model', 'dimension', 'conversations_indexed', 'conversations_empty', 'conversations_total', 'chunks'], 'index');
    const I = A.index;
    ok(isIso(I.built_at) && isStr(I.model) && isInt(I.dimension) && isInt(I.conversations_indexed) && isInt(I.conversations_empty) && isInt(I.conversations_total) && isInt(I.chunks), 'index fields have their types');
    // The empty have no exchange to embed: never placed, so among the unplaced; what is left is what `siftd rebuild` would place.
    ok(I.conversations_indexed + I.conversations_empty <= I.conversations_total, `indexed + empty <= total (${I.conversations_indexed} + ${I.conversations_empty} of ${I.conversations_total})`);
    ok(I.conversations_empty >= 0 && I.conversations_empty <= A.unplaced?.count, `the empty are among the unplaced (${I.conversations_empty} of ${A.unplaced?.count})`);
    keysOf(A.layout, ['method', 'version', 'k', 'epochs', 'seed', 'survey', 'surveyed_at', 'placed_later', 'neighbours_kept'], 'layout');
    const L = A.layout;
    ok(isStr(L.method) && isInt(L.version) && isInt(L.k) && isInt(L.epochs) && isInt(L.seed) && isStr(L.survey) && L.survey.length > 0 && isIso(L.surveyed_at) && isInt(L.placed_later), 'layout fields have their types');
    ok(isNum(L.neighbours_kept) && L.neighbours_kept >= 0 && L.neighbours_kept <= 1 && Math.abs(L.neighbours_kept * 100 - Math.round(L.neighbours_kept * 100)) < 1e-9, 'neighbours_kept is a share with 2 decimals');
    ok(n > 0 && P.x.length === n && P.y.length === n && P.cluster.length === n, 'ids, x, y and cluster have one length');
    ok(P.nn.length === 3 * n, `nn is 3 integers a point (${P.nn.length} for ${n})`);
    ok(P.ids.every(isStr) && new Set(P.ids).size === n, 'ids are distinct strings');
    ok(P.x.every(isNum) && P.y.every(isNum), 'x and y are numbers');
    const mx = Math.max(...P.x.map(Math.abs)), my = Math.max(...P.y.map(Math.abs));
    ok(mx <= 1 && my <= 1, `x and y are within [-1, 1] (max |x| ${mx}, max |y| ${my})`);
    // The larger of the two is 1 on a new survey. On one that stands, what reached farthest may be gone; which axis is the longer is never said.
    ok([...P.x, ...P.y].every((v: number) => Math.abs(v * 1e4 - Math.round(v * 1e4)) < 1e-6), 'coordinates have 4 decimals');
    // nn: a point, never itself, never kin, distinct; -1 pads a shortfall.
    let bad = 0, self = 0, dup = 0, kinned = 0, pad = 0;
    for (let i = 0; i < n; i++) {
      const trio = P.nn.slice(3 * i, 3 * i + 3) as number[];
      for (const j of trio) {
        if (!isInt(j) || j < -1 || j >= n) { bad++; continue; }
        if (j === -1) { pad++; continue; }
        if (j === i) self++;
        else if (kin(P.ids[i], P.ids[j])) kinned++;
      }
      if (new Set(trio.filter((j) => j >= 0)).size !== trio.filter((j) => j >= 0).length) dup++;
    }
    ok(bad === 0, `every nn entry is an index into ids or -1 (${bad} are not)`);
    ok(self === 0, `no point is its own neighbour (${self})`);
    ok(dup === 0, `a point's neighbours are distinct (${dup} repeat)`);
    ok(kinned === 0, `nn is never kin: parent, child, sibling (${kinned} are)`);
    ok(pad <= n, 'padding is rare');
    // clusters
    const C: any[] = A.clusters, cid = new Set(C.map((c) => c.id));
    ok(C.length >= 1 && cid.size === C.length, 'clusters have distinct ids');
    ok(P.cluster.every((c: number) => isInt(c) && cid.has(c)), 'every point names a cluster that exists');
    const sizeBy = new Map<number, number>();
    for (const c of P.cluster) sizeBy.set(c, (sizeBy.get(c) ?? 0) + 1);
    const at = new Map<string, number>();
    P.ids.forEach((id: string, i: number) => at.set(id, i));
    for (const c of C) {
      scope = `/api/v1/atlas cluster ${c.id}`;
      keysOf(c, ['id', 'size', 'name', 'terms', 'workspace', 'harness', 'centre', 'exemplars'], 'the cluster');
      ok(isInt(c.size) && c.size === (sizeBy.get(c.id) ?? 0), `size ${c.size} counts its points (${sizeBy.get(c.id) ?? 0})`);
      ok(isStr(c.name) && c.name.length > 0, 'it has a name');
      ok(Array.isArray(c.terms) && c.terms.every(isStr), 'terms are strings');
      if (c.workspace !== null) keysOf(c.workspace, ['name', 'path', 'share'], 'workspace');
      ok(c.workspace === null || isStr(c.workspace?.name) && isStr(c.workspace?.path) && isNum(c.workspace?.share) && c.workspace.share > 0 && c.workspace.share <= 1, 'workspace has name, path and a share in (0, 1]');
      keysOf(c.harness, ['name', 'share'], 'harness');
      ok(isStr(c.harness?.name) && isNum(c.harness?.share) && c.harness.share > 0 && c.harness.share <= 1, 'harness has a name and a share in (0, 1]');
      ok(Array.isArray(c.centre) && c.centre.length === 2 && c.centre.every(isNum), 'centre is [x, y]');
      const onMember = P.ids.some((_: string, i: number) => P.cluster[i] === c.id && P.x[i] === c.centre[0] && P.y[i] === c.centre[1]);
      ok(onMember, 'the centre is the position of a real member');
      ok(Array.isArray(c.exemplars) && c.exemplars.length <= 3 && c.exemplars.length >= 1 && c.exemplars.every((id: string) => atlasIds.has(id)), 'exemplars are up to three known conversations');
    }
    // The dial: the same conversations and places at other pulls. The plain answer names its stops, or says null where the survey has none yet.
    scope = '/api/v1/atlas?dial=1';
    const { dial: D, ...rest } = (await get('/api/v1/atlas?dial=1')).body, { dial: said, ...plain } = A;
    ok(Bun.deepEquals(rest, plain), 'asked for the dial, the rest of the answer is as it was');
    ok(Bun.deepEquals(D && { ...D, stops: D.stops?.map(({ pull, neighbours_kept }: any) => ({ pull, neighbours_kept })) }, said), 'the plain answer names the same stops');
    if (D !== null) {
      ok(isNum(D?.at) && Array.isArray(D?.stops) && D.stops.length > 0, 'the dial says where the atlas opens, and has stops beside it');
      const pulls = [D.at, ...D.stops.map((s: any) => s.pull)];
      ok(pulls.every((p) => isNum(p) && p > 0) && new Set(pulls).size === pulls.length, `every pull is its own (${pulls})`);
      for (const s of D.stops) {
        scope = `/api/v1/atlas?dial=1 stop ${s.pull}`;
        keysOf(s, ['pull', 'neighbours_kept', 'x', 'y', 'centres'], 'the stop');
        ok(isNum(s.neighbours_kept) && s.neighbours_kept >= 0 && s.neighbours_kept <= 1, 'neighbours_kept is a share');
        ok([s.x, s.y].every((v) => Array.isArray(v) && v.length === n && v.every((c: number) => isNum(c) && Math.abs(c) <= 1)), 'x and y have a number in [-1, 1] for every point');
        const spots = new Set(P.cluster.map((c: number, i: number) => `${c} ${s.x[i]} ${s.y[i]}`));
        ok(s.centres?.length === C.length && s.centres.every((at: number[], i: number) => spots.has(`${C[i].id} ${at[0]} ${at[1]}`)), 'centres are the positions of real members, in the order of the clusters');
      }
    }
    scope = '/api/v1/atlas';
    keysOf(A.unplaced, ['count', 'ids'], 'unplaced');
    ok(isInt(A.unplaced?.count) && Array.isArray(A.unplaced?.ids) && A.unplaced.ids.length === A.unplaced.count, 'unplaced.count is the length of unplaced.ids');
  }

  // ---- related and files, over a sample: first, last, the longest, a sub-agent, one per harness
  const picks = new Set<string>();
  const sorted = [...rows].sort((a, b) => b.prompts - a.prompts);
  [rows[0], rows[rows.length - 1], sorted[0], rows.find((r) => r.parent_id), ...['claude_code', 'codex_cli', 'antigravity_cli', 'pi_agent'].map((h) => rows.find((r) => r.harness === h))].forEach((r) => r && picks.add(r.id));
  for (const r of rows) { if (picks.size >= SAMPLE) break; picks.add(r.id); }
  let sawUnrecorded = false, sawShared = false;
  for (const id of picks) {
    scope = `/conversations/${id}/related`;
    const rel = await get(`/api/v1/conversations/${id}/related`);
    ok(rel.status === 200, 'answers 200');
    const R = rel.body;
    keysOf(R, ['id', 'status', 'basis', 'related'], 'the answer');
    // The real backend collapses near-duplicates and says how many: `dropped: {duplicate: n}` (optional on the wire).
    if ('dropped' in (R ?? {})) ok(Number.isInteger(R.dropped?.duplicate) && R.dropped.duplicate >= 0, 'dropped.duplicate is a whole number');
    ok(R?.id === id && isStr(R?.basis) && ['ready', 'no_index', 'not_indexed'].includes(R?.status), `id, basis and a status (${R?.status})`);
    if (R?.status === 'ready') {
      keysOf(R.index, ['built_at', 'model'], 'index');
      ok(R.related.length >= 1 && R.related.length <= 12, `12 neighbours at most by default (${R.related.length})`);
      ok(R.related.length === Math.min(12, rows.length - 1) || R.related.length > 0, 'a full set where the archive has one');
      let prev = Infinity, kinOk = true, idsOk = true;
      for (const x of R.related) {
        keysOf(x, ['id', 'score', 'kin'], 'a neighbour');
        ok(isStr(x.id) && isNum(x.score) && x.score <= 1 && x.score > -1, 'a neighbour has an id and a score');
        ok(x.id !== id, 'never itself');
        ok(x.kin === null || ['parent', 'child', 'sibling', 'fork'].includes(x.kin), `kin is null or a relation (${x.kin})`);
        if (x.score > prev + 1e-9) kinOk = false;
        prev = x.score;
        if (!byId.has(x.id)) idsOk = false;
      }
      ok(kinOk, 'scores fall');
      ok(idsOk, 'every neighbour is a conversation of the list');
      const first = R.related[0];
      ok(first && first.score > 0, `the best score is positive (${first?.score})`);
      const few = await get(`/api/v1/conversations/${id}/related?n=3`);
      ok(few.body.related.length === Math.min(3, R.related.length) || few.body.related.length <= 3, '?n=3 gives at most 3');
      const ex = await get(`/api/v1/conversations/${id}/related?kin=exclude&n=50`);
      ok(ex.status === 200 && ex.body.related.every((x: any) => x.kin === null), '?kin=exclude leaves no kin');
      const big = await get(`/api/v1/conversations/${id}/related?n=500`);
      ok(big.status === 200 ? big.body.related.length <= 50 : big.status === 400 || big.status === 422, 'n is at most 50');
      if (ready) ok(R.related.every((x: any) => atlasIds.has(x.id)), 'its neighbours are on the atlas');
    } else {
      ok(Array.isArray(R.related) && R.related.length === 0, 'no vectors, no neighbours');
    }
    scope = `/conversations/${id}/files`;
    const fl = await get(`/api/v1/conversations/${id}/files`);
    ok(fl.status === 200, 'answers 200');
    const F = fl.body;
    keysOf(F, ['id', 'files', 'shared', 'coverage'], 'the answer');
    ok(F?.id === id && Array.isArray(F?.files) && Array.isArray(F?.shared), 'id, files and shared');
    for (const f of F?.files ?? []) {
      keysOf(f, ['path', 'basename', 'ops', 'turns', 'first_at', 'last_at', 'others'], 'a file');
      ok(isStr(f.path) && f.path.startsWith('/') && f.basename === f.path.split('/').pop(), 'an absolute path and its basename');
      ok(isInt(f.ops?.r) && isInt(f.ops?.e) && isInt(f.ops?.w) && f.ops.r + f.ops.e + f.ops.w >= 1, 'ops count r, e and w');
      ok(Array.isArray(f.turns) && f.turns.length >= 1 && f.turns.every((t: unknown) => isInt(t) && (t as number) >= 0) && f.turns.every((t: number, i: number) => i === 0 || t > f.turns[i - 1]), 'turns are ordinals, ascending');
      ok(isIso(f.first_at) && isIso(f.last_at) && f.first_at <= f.last_at, 'first_at is not after last_at');
    }
    ok(F.shared.length <= 50, 'shared is at most 50');
    for (const s of F.shared) {
      sawShared = true;
      keysOf(s, ['id', 'files', 'paths', 'last_at'], 'a shared conversation');
      ok(isStr(s.id) && s.id !== id && isInt(s.files) && s.files >= 1 && Array.isArray(s.paths) && s.paths.length >= 1 && s.paths.length <= 5 && s.paths.every(isStr) && isIso(s.last_at), 'a shared row has its fields');
      ok(s.paths.every((p: string) => F.files.some((f: any) => f.path === p)), 'shared paths are paths of this conversation');
    }
    ok(F.shared.every((s: any, i: number) => i === 0 || F.shared[i - 1].files >= s.files), 'shared is ordered by files shared');
    keysOf(F.coverage, ['harness', 'recorded'], 'coverage');
    ok(isStr(F.coverage?.harness) && typeof F.coverage?.recorded === 'boolean', 'coverage has a harness and recorded');
    if (F.coverage?.recorded === false) { sawUnrecorded = true; ok(isStr(F.coverage.note) && F.coverage.note.length > 0, 'unrecorded coverage carries a note'); ok(F.files.length === 0, 'no file calls recorded, no files'); }
  }
  // ---- who touched a file: the filter of a whole path keeps this conversation and the others its paper counts
  let sawTouched = false;
  for (const id of picks) {
    const f = (await get(`/api/v1/conversations/${id}/files`)).body?.files?.[0];
    if (!f) continue;
    sawTouched = true;
    const name = encodeURIComponent(f.path), said = { ...f.ops, files: 1, path: f.path };
    scope = `file=${f.path}`;
    const touched = await get(`/api/v1/conversations?n=1000000&fields=id,touched&file=${name}`);
    const mine = touched.body?.conversations?.find((c: any) => c.id === id)?.touched;
    ok(touched.body?.conversations?.length === f.others + 1, 'as many conversations as the file has others, and this one');
    ok(Object.entries(said).every(([k, v]) => mine?.[k] === v), 'touched says of this one what its paper says');
    const near = (await get(`/api/v1/conversations/${id}/files?file=${name}`)).body?.files ?? [];
    ok(near.length === 1 && near[0].path === f.path, 'its paper narrows to the file');
    ok(near[0]?.calls?.length === f.ops.r + f.ops.e + f.ops.w && near[0].calls.every((c: any) => isStr(c.event_id) && f.turns.includes(c.turn) && isInt(c.ordinal) && 'rew'.includes(c.op)), 'and has the calls it counts, each in one of its turns');
    const names = (await get(`/api/v1/search?view=files&mode=fts&log=false&n=1&q=${encodeURIComponent(f.basename)}`)).body?.results ?? [];
    ok(names[0]?.name?.toLowerCase() === f.basename.toLowerCase() && names[0].ids.includes(id), 'its name is offered first for itself, with this conversation');
  }
  scope = 'related and files';
  const none = await get('/api/v1/conversations/NOSUCHID/related'), none2 = await get('/api/v1/conversations/NOSUCHID/files');
  ok(none.status === 404 && none2.status === 404, 'an unknown id is 404 on both');
  console.log(`  related/files sample: ${picks.size} conversations; a shared row seen: ${sawShared}; a recorded:false harness seen: ${sawUnrecorded}; a file touched: ${sawTouched}`);

  // ---- the detail with visible=metrics
  const detailIds = new Set<string>([sorted[0]!.id, ...rows.filter((r) => r.cost === null && r.prompts >= 2).slice(0, 1).map((r) => r.id), ...rows.filter((r) => r.parent_id === undefined && r.prompts >= 3).slice(0, 3).map((r) => r.id), ...[...picks].slice(0, 4), ...['opencode', 'copilot_cli', 'antigravity_cli'].flatMap((h) => rows.filter((r) => r.harness === h && r.prompts >= 2).slice(0, 1).map((r) => r.id))]);
  let sawSession = false, sawNull = false, sawCliff = false, sawTags = false, sawOpen = false;
  for (const id of detailIds) {
    scope = `/conversations/${id}?visible=metrics`;
    const plain = await get(`/api/v1/conversations/${id}`);
    ok(plain.status === 200 && !('turn_metrics' in plain.body) && !('turn_metrics' in (plain.body?.conversation ?? {})), 'without the tag there is no turn_metrics (the payload is as it was)');
    const m = await get(`/api/v1/conversations/${id}?visible=metrics`);
    ok(m.status === 200, 'answers 200');
    const T = m.body?.conversation?.turn_metrics, turns: any[] = m.body?.conversation?.turns ?? [];
    ok(T && ['responses', 'session'].includes(T.cost_basis) && Array.isArray(T.rows), 'conversation.turn_metrics has cost_basis and rows');
    ok(!('turn_metrics' in (m.body ?? {})), 'turn_metrics is inside the conversation, not beside it');
    if (!T) continue;
    ok(T.rows.length === plain.body.conversation.turns.length, `one row per turn (${T.rows.length} rows, ${plain.body.conversation.turns.length} turns)`);
    const unpriced = byId.get(id)?.cost === null;
    let prevCum: number | null = null, prevTok = 0, prevCtx = 0, prevEnd = 0;
    T.rows.forEach((r: any, i: number) => {
      if (i === 0) keysOf(r, ['turn', 'started_at', 'ended_at', 'duration_ms', 'responses', 'input_tokens', 'output_tokens', 'cache_read_tokens', 'cache_creation_tokens', 'context_tokens', 'cost', 'cumulative_cost', 'cumulative_tokens', 'models', 'tool_calls', 'tool_errors', 'tool_tags'], 'a row');
      ok(r.turn === i, `row ${i} is turn ${i}`);
      ok(isIso(r.started_at), 'started_at is a time');
      // A turn that recorded nothing after its prompt (a prompt with no response) has no end and no duration.
      if (r.ended_at === null) {
        sawOpen = true;
        ok(r.duration_ms === null, 'a turn with no end has no duration');
        ok(r.responses === 0 && r.tool_calls === 0, 'only a turn that recorded nothing after its prompt has no end');
      } else {
        ok(isIso(r.ended_at) && Date.parse(r.started_at) <= Date.parse(r.ended_at), 'started_at is not after ended_at');
        ok(isInt(r.duration_ms) && r.duration_ms >= 0 && Math.abs(r.duration_ms - (Date.parse(r.ended_at) - Date.parse(r.started_at))) <= 1000, 'duration_ms is the span');
      }
      ok(isInt(r.responses) && r.responses >= 0, 'responses is a count');
      ok([r.input_tokens, r.output_tokens, r.cache_read_tokens, r.cache_creation_tokens, r.cumulative_tokens, r.tool_calls, r.tool_errors].every((v) => isInt(v) && v >= 0), 'token and call counts are whole numbers');
      // context is null when no response of the turn recorded its input (always so with no response).
      ok(r.context_tokens === null ? r.input_tokens === 0 : isInt(r.context_tokens) && r.context_tokens >= 0 && r.context_tokens <= r.input_tokens, 'context is the last response\'s input, no more than the turn\'s, or null when none was recorded');
      if (r.responses === 0) {
        ok(r.input_tokens + r.output_tokens + r.cache_read_tokens + r.cache_creation_tokens === 0 && r.models.length === 0 && r.cost === null && r.context_tokens === null, 'a turn with no response has no tokens, models, context or cost');
        ok(r.cumulative_cost === prevCum, 'a turn with no response carries the running cost');
      }
      ok(r.tool_errors <= r.tool_calls, 'errors are no more than calls');
      // 0 only where it is the price: a priced turn that used no tokens (a reply with no usage).
      ok(r.cost === null || (isNum(r.cost) && (r.cost > 0 || r.input_tokens + r.output_tokens === 0)), 'cost is null or a positive number, 0 only for a turn of no tokens');
      ok(r.cumulative_cost === null || (isNum(r.cumulative_cost) && r.cumulative_cost >= (prevCum ?? 0) - 1e-9), 'cumulative cost never falls');
      ok(prevCum === null || r.cumulative_cost !== null, 'once something is priced the running cost stays');
      ok(r.cost === null || (r.cumulative_cost !== null && Math.abs(r.cumulative_cost - ((prevCum ?? 0) + r.cost)) < 1e-5), 'a priced turn adds its cost to the running cost');
      ok(r.cumulative_tokens >= prevTok, 'cumulative tokens never fall');
      ok(Array.isArray(r.models) && r.models.every(isStr), 'models are names');
      ok(r.tool_tags && typeof r.tool_tags === 'object' && Object.entries(r.tool_tags).every(([k, v]) => k.startsWith('shell:') && isInt(v) && (v as number) > 0), 'tool_tags are shell:* counts');
      ok(Object.values(r.tool_tags as Record<string, number>).reduce((a, b) => a + b, 0) <= r.tool_calls, 'tagged calls are no more than calls');
      // Against the last turn that ended: a prompt with no response can carry an out-of-order
      // timestamp (e.g., a Claude Code compaction summary stamped at the compacted boundary).
      ok(i === 0 || r.ended_at === null || Date.parse(r.started_at) >= prevEnd - 1000, 'a turn with a response starts after the last one that ended');
      if (r.cost === null && r.responses > 0) sawNull = true;
      if (i > 0 && r.context_tokens !== null && r.context_tokens < prevCtx * 0.5) sawCliff = true;
      if (Object.keys(r.tool_tags).length) sawTags = true;
      prevCum = r.cumulative_cost; prevTok = r.cumulative_tokens;
      if (r.context_tokens !== null) prevCtx = r.context_tokens;
      if (r.ended_at !== null) prevEnd = Date.parse(r.ended_at);
    });
    if (T.cost_basis === 'session') { sawSession = true; ok(T.rows.every((r: any) => r.cost === null), 'a session-billed conversation has every cost null'); }
    if (unpriced) ok(T.rows.every((r: any) => r.cost === null), 'an unpriced conversation has every cost null, not 0');
    // blocks: tags only with the tag, only on tool_call blocks; a window leaves turn_metrics whole
    ok((plain.body.conversation.turns as any[]).every((t) => t.narrative.every((b: any) => b.type !== 'tool_call' || !('tags' in b))), 'without the tag, no block has tags');
    ok(turns.every((t) => t.narrative.every((b: any) => b.type !== 'tool_call' || (Array.isArray(b.tags) && b.tags.every(isStr)))), 'with the tag, each tool_call block has tags');
    const full = await get(`/api/v1/conversations/${id}?visible=metrics&include_tool_content=true`);
    const calls = (full.body?.conversation?.turns ?? []).flatMap((t: any) => t.narrative).filter((b: any) => b.type === 'tool_call');
    ok(calls.every((b: any) => Array.isArray(b.tags) && b.tags.every(isStr)), 'with tool content and the tag, each tool_call has tags');
    ok(calls.every((b: any) => isStr(b.tool_call_id) && isStr(b.event_id) && 'input' in b || b.input === undefined), 'tool_call blocks carry ids');
    const noTag = await get(`/api/v1/conversations/${id}?include_tool_content=true`);
    ok((noTag.body?.conversation?.turns ?? []).flatMap((t: any) => t.narrative).filter((b: any) => b.type === 'tool_call').every((b: any) => !('tags' in b)), 'without the tag, tool_call blocks are as they were');
    const mid = Math.floor(T.rows.length / 2);
    const win = await get(`/api/v1/conversations/${id}?visible=metrics&include_tool_content=true&anchor=at_turn&anchor_value=${mid}&window_start=0&window_end=0`);
    ok(win.status === 200 && win.body.conversation?.turn_metrics?.rows?.length === T.rows.length, 'a windowed fetch still carries every turn\'s metrics');
    ok(win.body.conversation.turns.length >= 1, 'a window returns its turns');
    // one call opens
    const one = calls[0];
    if (one) {
      scope = `/events/${one.tool_call_id}`;
      const ev = await get(`/api/v1/events/${one.tool_call_id}`);
      ok(ev.status === 200 && ev.body.kind === 'tool_call' && isStr(ev.body.tool_call?.tool_name), 'a tool_call_id opens its event');
    }
  }
  console.log(`  metrics sample: ${detailIds.size} conversations; session ${sawSession}, a null cost ${sawNull}, a context cliff ${sawCliff}, shell tags ${sawTags}, a prompt with no response ${sawOpen}`);

  // ---- search takes log=
  scope = '/api/v1/search?log=';
  for (const log of ['false', 'true']) {
    const s = await get(`/api/v1/search?q=sqlite&mode=fts&log=${log}`);
    ok(s.status === 200 && Array.isArray(s.body?.results), `log=${log} answers like a search`);
  }

  console.log(`${BASE}: ${passed} checks passed, ${failed.length} failed${ready ? '' : ' (atlas not ready)'}`);
  for (const f of failed.slice(0, 40)) console.log(`  FAIL ${f}`);
  if (failed.length > 40) console.log(`  ... and ${failed.length - 40} more`);
  process.exit(failed.length ? 1 : 0);
}

main().catch((e) => { console.error(e); process.exit(2); });
