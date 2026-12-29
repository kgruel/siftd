import { afterEach, expect, test } from 'bun:test';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { emptyAtlas, latestAtlas, loadAtlas, pointsOf, seedAtlas, squareOf, toAtlas } from '../lib/atlas/data';
import { toSheet } from '../lib/atlas/view';
import { atlasLens, atlasProbe, placesOf, sayOf, sheetView } from '../lib/atlas/sources';
import { atlasSurfaces, drawAtlas } from '../lib/atlas';
import { blankTargets, HELD } from '../lib/field/store';
import { seedCorpus } from '../lib/corpus';
import { configure } from '../lib/http';
import { ATLAS_WIRE as WIRE, shapeFields } from './fixtures';

const SHAPES = shapeFields(readFileSync(join(import.meta.dir, '..', 'shapes.contract'), 'utf8'));

function exactly(value: unknown, type: string, where: string) {
  if (type.endsWith('[]')) {
    expect(Array.isArray(value), where).toBe(true);
    (value as unknown[]).forEach((v, i) => exactly(v, type.slice(0, -2), `${where}[${i}]`));
    return;
  }
  if (type === 'string') return expect(typeof value, where).toBe('string');
  if (type === 'number') { expect(typeof value, where).toBe('number'); return expect(Number.isFinite(value as number), where).toBe(true); }
  if (type === 'bool') return expect(typeof value, where).toBe('boolean');
  const fields = SHAPES.get(type);
  expect(fields, `shape ${type}`).toBeDefined();
  expect(Object.keys(value as object).sort(), where).toEqual(fields!.map((f) => f.name).sort());
  for (const f of fields!) exactly((value as Record<string, unknown>)[f.name], f.type, `${where}.${f.name}`);
}

afterEach(() => seedAtlas(null));

test('the wire is read into columns in sheet units: (v + 1) × 500, to a thousandth', () => {
  const a = toAtlas(WIRE, 7);
  expect([a.seq, a.status, a.n, a.survey, a.method, a.dims, a.neighboursKept, a.indexed, a.total, a.placedLater]).toEqual([7, 'ready', 6, '5f1c9a2e', 'knn-force', 384, 0.61, 6, 7, 1]);
  expect([...a.x].map((v) => Math.round(v))).toEqual([50, 100, 150, 750, 800, 1000]);
  expect([...a.y].map((v) => Math.round(v))).toEqual([250, 300, 200, 600, 650, 550]);
  expect([...a.cluster]).toEqual([0, 0, 0, 1, 1, 1]);
  expect([...a.nn.slice(0, 3)]).toEqual([1, 2, -1]);
  expect(a.index.get('b2')).toBe(4);
  expect(a.unplaced).toEqual(['z9']);
  expect(a.clusters.map((c) => [c.id, c.name, c.cx, c.cy, c.workspace?.name ?? ''])).toEqual([[0, 'siftd / sieve', 100, 300, 'siftd'], [1, 'core / assignment', 800, 650, '']]);
  expect(toSheet(-1)).toBe(0);
  expect(toSheet(1)).toBe(1000);
  expect(toSheet(0.41327)).toBe(706.635);
});

test('not ready, or malformed, is read as nothing on the sheet, never half a sheet', () => {
  const none = toAtlas({ status: 'no_index', hint: 'siftd rebuild', points: { ids: [], x: [], y: [], cluster: [], nn: [] }, clusters: [] }, 3);
  expect([none.status, none.hint, none.n, none.clusters.length]).toEqual(['no_index', 'siftd rebuild', 0, 0]);
  const short = toAtlas({ ...WIRE, points: { ...WIRE.points, x: [0] } }, 4);
  expect([short.status, short.n]).toEqual(['missing', 0]);
  expect(toAtlas(null, 5).status).toBe('missing');
});

test('the sheet says what to do when there is nothing on it, and nothing when there is', () => {
  expect(sayOf('ready', '')).toEqual({ said: '', run: '' });
  expect(sayOf('', '')).toEqual({ said: '', run: '' });
  // The server's hint is shown as it was sent, a command or a sentence; "run" is the UI's own, for no hint.
  expect(sayOf('no_index', 'siftd rebuild')).toEqual({ said: 'There is no map yet:', run: 'siftd rebuild' });
  expect(sayOf('no_index', "configure embed.backend and run 'siftd rebuild'")).toEqual({ said: 'There is no map yet:', run: "configure embed.backend and run 'siftd rebuild'" });
  expect(sayOf('needs_rebuild', 'siftd rebuild')).toEqual({ said: 'The index is out of date:', run: 'siftd rebuild' });
  expect(sayOf('missing', '')).toEqual({ said: 'There is no map yet: run', run: 'siftd rebuild' });
  expect(sayOf('needs_rebuild', '')).toEqual({ said: 'The index is out of date: run', run: 'siftd rebuild' });
  expect(sayOf('empty', ' ')).toEqual({ said: 'The index is empty: run', run: 'siftd rebuild' });
  expect(sayOf('building', '')).toEqual({ said: 'The map is being drawn; this page asks again every few seconds.', run: '' });
});

test('a place counts what the sift keeps there and what that cost, ranked by it; before the field answers, all of it', () => {
  const a = toAtlas(WIRE, 1);
  const t = blankTargets(5);
  (t as { ids: readonly string[] }).ids = ['b1', 'a1', 'a2', 'a3', 'x'];
  t.f.set([0, HELD, 0, HELD, 0]);
  t.cost.set([NaN, 3, 2.5, 1, 9]);
  expect([...pointsOf(a, t.ids)]).toEqual([3, 0, 1, 2, -1]);
  const places = placesOf(a, t);
  expect(places.map((p) => [p.id, p.kept, p.size, p.cost, p.square, p.token])).toEqual([
    [0, 1, 3, '$2.50', 'A2', 'atlas:c0@5f1c9a'],
    [1, 1, 3, '–', 'H9', 'atlas:c1@5f1c9a'],
  ]);
  expect(placesOf(a, undefined).map((p) => p.kept)).toEqual([3, 3]);
});

const viewOf = (a: ReturnType<typeof toAtlas>, claim = '') => sheetView(a, undefined, null, 1000, 700, -1, -1, 1, claim, '', '');

test('the view answers exactly its shape, ready or not, with a claim or without', async () => {
  seedCorpus([]);
  exactly(viewOf(toAtlas(WIRE, 1)), 'AtlasView', 'ready');
  exactly(viewOf(emptyAtlas('missing')), 'AtlasView', 'missing');
  exactly(viewOf(toAtlas(WIRE, 3), '0,0,0,1000,1000,1000'), 'AtlasView', 'claimed');
  const v = viewOf(toAtlas(WIRE, 2));
  expect([v.seq, v.status, v.points, v.unplaced, v.places.length, v.neighboursKept]).toEqual([2, 'ready', 6, 1, 2, 0.61]);
  expect(v.flat).toBe('OF THE 10 NEAREST, 61% STAY NEAR');
  exactly(await atlasLens([0, 0, 500, 500, 1, 2, 0, 'UTC', 1000, 700, ''] as never, undefined as never, undefined as never, undefined as never), 'Lens', 'lens');
  seedCorpus(null);
  exactly(atlasProbe([0] as never, undefined as never, undefined as never, undefined as never), 'AtlasProbe', 'probe');
});

test('the index grid lies on the fitted extent: its corners are A1 and J10, a square a tenth of it each way', () => {
  const e = { cx: 500, cy: 400, hx: 300, hy: 100 };
  expect([squareOf(200, 300, e), squareOf(799.9, 499.9, e), squareOf(261, 319, e), squareOf(10, 900, e)]).toEqual(['A1', 'J10', 'B1', 'A10']);
  expect(squareOf(500, 400, e)).toBe('F6');
});

test('the index grid cites a square, letters across and numbers down', () => {
  expect([squareOf(0, 0), squareOf(999, 999), squareOf(1000, 1000), squareOf(250, 30), squareOf(-5, 2000)]).toEqual(['A1', 'J10', 'J10', 'C1', 'A10']);
});

test('the atlas is loaded once; a seeded one answers without the network', async () => {
  const real = globalThis.fetch;
  let requests = 0;
  globalThis.fetch = (async () => {
    requests++;
    throw new Error('A seeded survey should not make an HTTP request');
  }) as typeof fetch;
  configure('http://atlas.test');
  try {
    seedAtlas(WIRE);
    const a = await loadAtlas();
    expect(a.status).toBe('ready');
    expect(await loadAtlas()).toEqual(a);
    expect(latestAtlas()).toEqual(a);
    expect(requests).toBe(0);
    expect(atlasProbe([1] as never, undefined as never, undefined as never, undefined as never)).toMatchObject({ seq: a.seq, status: 'ready', points: 6, places: 2 });
  } finally {
    globalThis.fetch = real;
    configure('');
  }
});

test('the third family of canvases: the sheet, its overlay, the dots of a moving span and the days; an unknown surface draws nothing', () => {
  expect(atlasSurfaces).toEqual({ atlasSheet: 12, atlasOver: 13, atlasDays: 15, atlasStrip: 11 });
  const cleared: number[][] = [];
  const ctx = {
    clearRect: (...rect: number[]) => { cleared.push(rect); },
  } as Parameters<typeof drawAtlas>[2];
  const frame = { width: 1000, height: 700 } as Parameters<typeof drawAtlas>[3];
  expect(drawAtlas('none', [], ctx, frame)).toBe(false);
  expect(cleared).toEqual([]);
  for (const surface of ['atlasSheet', 'atlasOver', 'atlasStrip']) {
    expect(drawAtlas(surface, [0], ctx, frame)).toBe(false);
    expect(cleared.splice(0)).toEqual([[0, 0, 1000, 700]]);
  }
});

test('a survey being drawn is not kept: the next ask fetches again, and a ready one is kept', async () => {
  seedAtlas(null);
  const answers = [
    { status: 'building', index: { conversations_indexed: null, conversations_total: null }, layout: null, points: { ids: [], x: [], y: [], cluster: [], nn: [] }, clusters: [] },
    WIRE,
  ];
  let asked = 0;
  const real = globalThis.fetch;
  globalThis.fetch = (async (request: Request) => {
    const answer = answers[asked++];
    if (request.method !== 'GET' || request.url !== 'http://atlas.test/api/v1/atlas' || !answer) {
      throw new Error(`Unexpected request ${request.method} ${request.url}`);
    }
    return Response.json(answer);
  }) as typeof fetch;
  configure('http://atlas.test');
  try {
    const first = await loadAtlas();
    expect([first.status, first.n, first.hint]).toEqual(['building', 0, '']);
    expect(sayOf(first.status, first.hint).run).toBe('');
    const second = await loadAtlas();
    expect([second.status, second.n, asked]).toEqual(['ready', 6, 2]);
    expect(second.seq).toBeGreaterThan(first.seq);
    expect(await loadAtlas()).toEqual(second);
    expect(asked).toBe(2);
  } finally {
    globalThis.fetch = real;
    configure('');
  }
});
