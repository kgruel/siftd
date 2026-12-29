import { afterEach, beforeEach, expect, test } from 'bun:test';
import { atlasAt, atlasFor, atlasMayBeOld, dialIsLaid, latestAtlas, layDial, loadAtlas, seedAtlas, toAtlas } from '../lib/atlas/data';
import { atlasDial, atlasLaid, atlasNews, sheetView } from '../lib/atlas/sources';
import { drawAtlas } from '../lib/atlas';
import { claimsIn } from '../lib/atlas/draw';
import { dialOf, keptAt, pullAt, settingSaid, turnOf } from '../lib/atlas/dial';
import { askAtlas, atlasAsks, claimToken, foundIn, readAtlasToken } from '../lib/atlas/filter';
import { pourNews, seedCorpus, sifted } from '../lib/corpus';
import { configure } from '../lib/http';
import { encodeRows } from '../tools/columns';
import { ATLAS_WIRE, conv, wireRow } from './fixtures';

// Six conversations in two places: at a pull of 8 each stands on where its place's name does; at 0.4 they lie further out.
const spot = { x: [-0.8, -0.8, -0.8, 0.6, 0.6, 0.6], y: [-0.4, -0.4, -0.4, 0.3, 0.3, 0.3] }, centres = [[-0.8, -0.4], [0.6, 0.3]];
const wide = { x: [-1, -0.8, -0.6, 0.4, 0.6, 1], y: [-0.6, -0.4, -0.8, 0.1, 0.3, -0.1] };
const STOPS = [{ pull: 0.4, neighbours_kept: 0.31 }, { pull: 8, neighbours_kept: 0.47 }];
const WIRE = { ...ATLAS_WIRE, dial: { at: 2.2, stops: STOPS } };
const LAID = { ...ATLAS_WIRE, dial: { at: 2.2, stops: [{ ...STOPS[0], ...wide, centres }, { ...STOPS[1], ...spot, centres }] } };
const none = undefined as never;

const real = globalThis.fetch;
let asked: string[] = [], answer: unknown = LAID;
beforeEach(() => {
  asked = []; answer = LAID;
  globalThis.fetch = (async (r: Request) => { asked.push(new URL(r.url).pathname + new URL(r.url).search); return answer === null ? new Response('no', { status: 500 }) : Response.json(answer); }) as typeof fetch;
  configure('http://atlas.test');
  seedAtlas(WIRE);
});
afterEach(() => { globalThis.fetch = real; configure(''); seedAtlas(null); seedCorpus(null); });

test('a dial names its stops, the one the map opens at among them; none, or one that does not add up, is no dial', () => {
  const d = latestAtlas().dial!;
  expect([d.stops.map((s) => s.pull), d.stops[d.opens], d.laid]).toEqual([[0.4, 2.2, 8], { pull: 2.2, kept: 0.61 }, null]);
  expect(toAtlas(ATLAS_WIRE, 1)).toMatchObject({ dial: null, pull: 0 });
  for (const bad of [null, {}, { at: 2.2, stops: [] }, { at: 0, stops: STOPS }, { at: 0.4, stops: STOPS }, { at: 2.2, stops: [{ pull: 8 }] }, { at: 'x', stops: STOPS }]) expect(dialOf(bad, 0.6)).toBeNull();
});

test('each doubling of the pull is as far round as the next; a stop is itself, and a turn comes back from its pull', () => {
  const d = latestAtlas().dial!;
  expect([turnOf(d, 0.4), turnOf(d, 0.8) - turnOf(d, 0.4), turnOf(d, 8)].map((v) => Math.round(v * 1000) / 1000)).toEqual([0, 0.231, 1]);
  expect(turnOf(d, 4) - turnOf(d, 2)).toBeCloseTo(0.231, 2);
  expect(d.stops.map((s) => pullAt(d, turnOf(d, s.pull)))).toEqual([0.4, 2.2, 8]);
  for (let turn = 0; turn <= 1; turn += 0.01) { const pull = pullAt(d, turn); expect(Math.abs(turnOf(d, pull) - turn)).toBeLessThan(0.003); expect(Number(String(pull))).toBe(pull); }
  expect([keptAt(d, 2.2), keptAt(d, 8)]).toEqual([{ kept: 0.61, exact: true }, { kept: 0.47, exact: true }]);
  expect(keptAt(d, 4).exact).toBe(false);
  expect(['dust', 'dust to islands', 'islands', 'islands to knots', 'knots']).toEqual([0.4, 1, 2.2, 4, 8].map((p) => settingSaid(d, p)));
});

test('the first turn asks for where everything is, once; between two stops it is on the way from one to the other', async () => {
  expect([atlasAt(8), atlasAt(0), atlasAt(2.2)]).toEqual([null, latestAtlas(), latestAtlas()]);
  expect(await Promise.all([layDial(), layDial()])).toEqual([true, true]);
  expect([asked, dialIsLaid(), await atlasLaid([''] as never, none, none, none)]).toEqual([['/api/v1/atlas?dial=1'], true, { asked: true, laid: true }]);
  const opens = latestAtlas(), knots = atlasAt(8)!, mid = atlasAt(4.2)!;
  expect([[...knots.x].slice(0, 3), knots.neighboursKept, knots.pull]).toEqual([[100, 100, 100], 0.47, 8]);
  expect(new Set([opens.seq, knots.seq, mid.seq]).size).toBe(3);
  for (let p = 0; p < 6; p++) expect((mid.x[p]! - opens.x[p]!) * (knots.x[p]! - mid.x[p]!)).toBeGreaterThanOrEqual(0);
  // The same conversations, places and neighbours: what was made of those holds at every setting.
  expect([mid.index === opens.index, mid.cluster === opens.cluster, mid.nn === opens.nn, atlasAt(4.2) === mid, atlasFor(mid.seq) === mid]).toEqual([true, true, true, true, true]);
});

test('a map drawn again since the page asked, or with somebody new on it, takes the place of the old with its dial', async () => {
  const old = latestAtlas();
  answer = { ...LAID, layout: { ...LAID.layout, survey: 'deadbeef' } };
  expect([await layDial(), latestAtlas().survey, atlasAt(8)!.pull, atlasFor(old.seq)]).toEqual([true, 'deadbeef', 8, undefined]);
  seedAtlas(WIRE);
  const { points } = LAID, more = (v: number[]) => [...v, 0.1], six = LAID.dial.stops;
  answer = { ...LAID, points: { ...points, ids: [...points.ids, 'z9'], x: more(points.x), y: more(points.y), cluster: [...points.cluster, 1], nn: [...points.nn, -1, -1, -1] }, dial: { at: 2.2, stops: six.map((s) => ({ ...s, x: more(s.x!), y: more(s.y!) })) } };
  expect([await layDial(), latestAtlas().survey, latestAtlas().n, atlasAt(8)!.n]).toEqual([true, '5f1c9a2e', 7, 7]);
  // One that has no dial any more: then the page has none either.
  seedAtlas(WIRE); answer = { ...LAID, dial: null };
  expect([await layDial(), latestAtlas().dial]).toEqual([false, null]);
});

test('an answer that failed is asked for again', async () => {
  answer = null;
  expect(await layDial()).toBe(false);
  answer = LAID;
  expect(await layDial()).toBe(true);
  seedAtlas(ATLAS_WIRE); asked = [];
  expect([await layDial(), asked]).toEqual([false, []]);
});

test('an area goes by the map it was drawn on: it keeps who was inside it there, wherever the dial is now, and is drawn there alone', async () => {
  seedCorpus(['a1', 'a2', 'a3', 'b1', 'b2', 'b3'].map((id) => conv({ id })));
  const round = [80, 280, 120, 280, 120, 320, 80, 320], here = claimToken(round, '5f1c9a2e'), knots = claimToken(round, '5f1c9a2e', 8);
  expect([here.endsWith('@5f1c9a'), knots.endsWith('@5f1c9a~8'), readAtlasToken(knots.slice(6))!.pull]).toEqual([true, true, 8]);
  const kept = async (token: string) => (await sifted(token, '', 0, 'UTC')).kept.map((c) => c.id).sort();
  expect([await kept(here), asked]).toEqual([['a2'], []]);
  expect([await kept(knots), asked]).toEqual([['a1', 'a2', 'a3'], ['/api/v1/atlas?dial=1']]);
  expect(claimsIn(`${here}|${knots}`, '', '5f1c9a2e').length).toBe(1);
  expect(claimsIn(`${here}|${knots}`, '', '5f1c9a2e', 8).length).toBe(1);
  expect(atlasAsks(readAtlasToken(knots.slice(6))!, false, latestAtlas())).toMatch(/^The area .* on the map, drawn with the dial at knots$/);
  // A place is the same one at every setting.
  expect([0, 0.4, 8].map((pull) => [...foundIn({ survey: '5f1c9a', place: 1, poly: [], pull: 0 }, atlasAt(pull)!)].sort())).toEqual(Array(3).fill(['b1', 'b2', 'b3']));
  // One that cannot be asked for keeps everything and says so, as any filter does.
  seedAtlas(WIRE); answer = null;
  expect(await askAtlas(readAtlasToken(knots.slice(6))!)).toEqual({ found: null, failed: true, resurveyed: false });
});

test('the view says where the dial is and what that costs; between two stops the figure is about', async () => {
  const view = (turn: number) => sheetView(latestAtlas(), undefined, null, 0, 0, -1, -1, 1, '', '', '', -1, -1, 'UTC', turn).dial;
  const said = (turn: number) => atlasDial([latestAtlas().seq, turn] as never, none, none, none) as { said: string; kept: string };
  expect(view(-1)).toEqual({ on: true, opens: 0.569, at: 0.569, marks: [{ at: 0, name: 'dust' }, { at: 0.569, name: 'islands' }, { at: 1, name: 'knots' }] });
  expect(view(0.8).at).toBe(0.569);  // Not laid out: the map is still the one it opened as.
  expect([said(-1), said(0.8)]).toMatchObject([{ said: 'islands', kept: 'of the 10 nearest, 61% stay near' }, { said: 'islands to knots', kept: 'of the 10 nearest, about 54% stay near' }]);
  seedAtlas(ATLAS_WIRE);
  expect([view(-1).on, said(-1).said]).toEqual([false, '']);
});

test('while it turns the grains are on their way and nothing else is drawn; there, the ground and the names come back', async () => {
  await layDial();
  const a = latestAtlas(), draw = (dial: number, time: number, seq = a.seq, at = 0.569) => {
    const seen = { dots: 0, lines: 0 }, ctx: any = new Proxy({ font: '' } as any, { get: (o, k) => (k in o ? o[k] : k === 'fillRect' || k === 'arc' ? () => { seen.dots++; } : k === 'lineTo' ? () => { seen.lines++; } : () => {}), set: (o, k, v) => { o[k] = v === 'currentColor' ? '#131f2e' : v; return true; } });
    return { wakes: drawAtlas('atlasSheet', [seq, 0, -1, -1, 1, -1, -1, 1, 0, false, '', '', -1, -1, false, dial, at], ctx, { width: 1000, height: 700, scale: 1, time, causes: ['frame'] } as any), ...seen };
  };
  const rest = draw(0.569, 0);
  expect([rest.wakes, rest.dots > 0]).toEqual([false, true]);
  const begun = draw(1, 1000), way = draw(1, 1100), there = draw(1, 1400);
  expect([begun.wakes, way.wakes, there.wakes]).toEqual([true, true, false]);
  expect([way.dots > 0, way.lines < rest.lines]).toEqual([true, true]);
  const knots = atlasAt(8)!, settled = draw(1, 1500, knots.seq, 1);
  expect([settled.wakes, settled.lines > way.lines]).toEqual([false, true]);
});

test('a map that may be old is asked for again: another takes its place with its dial, and the same, or none, leaves all as it is', async () => {
  const news = async () => { asked = []; return [(await atlasNews([0] as never, none, none, none)).came - before, asked] as const; };
  const before = (await atlasNews([0] as never, none, none, none)).came, first = latestAtlas(), name = () => latestAtlas().clusters[0]!.name;
  expect(await news()).toEqual([0, []]);
  // The same is kept as it is; one that differs in nothing but how many are not on it is another.
  atlasMayBeOld(); answer = WIRE;
  expect([await news(), await news(), latestAtlas() === first]).toEqual([[0, ['/api/v1/atlas']], [0, []], true]);
  atlasMayBeOld(); answer = { ...WIRE, index: { ...WIRE.index, conversations_total: 99 } };
  expect([await news(), latestAtlas().total, latestAtlas().seq > first.seq, atlasFor(first.seq)]).toEqual([[1, ['/api/v1/atlas']], 99, true, undefined]);
  // Its places have other names: the survey is the one it was, so a filter by a place stands.
  atlasMayBeOld(); answer = { ...WIRE, clusters: WIRE.clusters.map((c, i) => (i === 0 ? { ...c, name: 'renamed / words' } : c)) };
  const [a, b] = [atlasNews([0] as never, none, none, none), atlasNews([0] as never, none, none, none)]; asked = [];
  expect([(await a).came - before, (await b).came - before, asked, name(), latestAtlas().survey]).toEqual([2, 2, ['/api/v1/atlas'], 'renamed / words', first.survey]);
  // Nothing but where one stands is another map as well.
  atlasMayBeOld(); answer = { ...answer as typeof WIRE, points: { ...WIRE.points, x: WIRE.points.x.map((v, i) => (i === 0 ? v / 2 : v)) } };
  expect(await news()).toEqual([3, ['/api/v1/atlas']]);
  // One that fails, or is no map at all, is asked for again the next time.
  atlasMayBeOld();
  for (const bad of [null, '<html>']) { answer = bad; expect([await news(), name()]).toEqual([[3, ['/api/v1/atlas']], 'renamed / words']); }
  // Where the dial was turned, the other comes with where everything is at its stops, and the setting is still there.
  answer = LAID; expect(await news()).toEqual([4, ['/api/v1/atlas']]);
  await layDial(); expect(atlasAt(8)).not.toBeNull();
  atlasMayBeOld(); answer = { ...LAID, clusters: LAID.clusters.map((c, i) => (i === 0 ? { ...c, name: 'turned / words' } : c)) };
  expect([await news(), name(), dialIsLaid(), atlasAt(8)!.clusters[0]!.name]).toEqual([[5, ['/api/v1/atlas?dial=1']], 'turned / words', true, 'turned / words']);
  // One siftd is making for the first time is asked for until it is there, as when the page opens.
  atlasMayBeOld(); answer = { status: 'building', points: {}, clusters: [] };
  expect([await news(), latestAtlas().status]).toEqual([[6, ['/api/v1/atlas?dial=1']], 'building']);
  answer = WIRE; asked = [];
  expect([(await loadAtlas()).status, asked]).toEqual(['ready', ['/api/v1/atlas']]);
});

test('the index can change while the map is on its way, and then it is asked for once more', async () => {
  const gate = Promise.withResolvers<void>(), at = globalThis.fetch;
  globalThis.fetch = (async (r: Request) => { await gate.promise; return await at(r); }) as typeof fetch;
  atlasMayBeOld(); answer = WIRE;
  const first = atlasNews([0] as never, none, none, none);
  await Bun.sleep(0); atlasMayBeOld(); gate.resolve(); await first;
  await atlasNews([0] as never, none, none, none);
  expect(asked).toEqual(['/api/v1/atlas', '/api/v1/atlas']);
  await atlasNews([0] as never, none, none, none);
  expect(asked.length).toBe(2);
});

test('a turn of the dial that brings another map while one is asked for is not undone by that', async () => {
  const gate = Promise.withResolvers<void>(), at = globalThis.fetch, turned = { ...LAID, layout: { ...LAID.layout, survey: 'deadbeef' } };
  globalThis.fetch = (async (r: Request) => { if (r.url.endsWith('dial=1')) return Response.json(turned); await gate.promise; return await at(r); }) as typeof fetch;
  atlasMayBeOld(); answer = { ...WIRE, layout: { ...WIRE.layout, survey: '0ldbeef0' } };
  const late = atlasNews([0] as never, none, none, none);
  expect(await layDial()).toBe(true); gate.resolve(); await late;
  expect([latestAtlas().survey, dialIsLaid()]).toEqual(['deadbeef', true]);
});

test('the list of a later index is what says that the map may be old, and the first list says nothing of it', async () => {
  let version = 1;
  const list = () => new Response(encodeRows([wireRow({ project: `v${version}` })]), { headers: { etag: `"${version}"` } });
  globalThis.fetch = (async (r: Request) => { const { pathname } = new URL(r.url); if (pathname !== '/api/v1/atlas') return list(); asked.push(pathname); return Response.json(WIRE); }) as typeof fetch;
  const news = async () => { const { newest } = await pourNews(); asked = []; await atlasNews([newest] as never, none, none, none); return asked; };
  expect([await news(), await news()]).toEqual([[], []]);
  version++;
  expect([await news(), await news()]).toEqual([['/api/v1/atlas'], []]);
});
