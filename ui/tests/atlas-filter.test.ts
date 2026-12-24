import { afterEach, expect, test } from 'bun:test';
import { parseFilter, passes, describe as plateWords, looksLikeFilter } from '../lib/filter';
import { seedCorpus, sifted } from '../lib/corpus';
import { plateOf, whyHeld } from '../lib/sift';
import { seedAtlas, latestAtlas } from '../lib/atlas/data';
import { askAtlas, claimToken, CLAIM_MAX, foundIn, inPolygon, placeToken, readAtlasToken } from '../lib/atlas/filter';
import { ATLAS_WIRE, conv } from './fixtures';
import { sieve } from './field-kit';

afterEach(() => { seedAtlas(null); seedCorpus(null); });

const EPOCH = Date.UTC(2026, 10, 29, 12);
const corpus = () => ['a1', 'a2', 'a3', 'b1', 'b2', 'b3', 'z9'].map((id) => conv({ id }));
const ids = (list: { id: string }[]) => list.map((c) => c.id).sort();

test('a place and a claim are one token each, read back as they were written; anything else is words, and odd', () => {
  expect(readAtlasToken('c7@5f1c9a')).toEqual({ survey: '5f1c9a', place: 7, poly: [], pull: 0 });
  expect(readAtlasToken('412.377,455.301,430.1,470,401.5,480@5F1C9A')).toEqual({ survey: '5f1c9a', place: -1, poly: [412.377, 455.301, 430.1, 470, 401.5, 480], pull: 0 });
  for (const bad of ['c7', 'c7@', 'c@5f1c9a', 'x7@5f1c9a', '1,2,3,4@5f1c9a', '1,2,3,4,5@5f1c9a', '1,2,3,a,5,6@5f1c9a', 'c7@zz12', '1,2,3,4,5,6@5f1c9a@1', '1,2,3,4,5,6@5f1c9a~', '1,2,3,4,5,6@5f1c9a~x', 'c7@5f1c9a~8']) {
    expect([bad, readAtlasToken(bad)]).toEqual([bad, null]);
  }
  expect(readAtlasToken(`${Array.from({ length: 2 * (CLAIM_MAX + 1) }, (_, i) => i).join(',')}@5f1c9a`)).toBeNull();
  const place = parseFilter('atlas:c7@5f1c9a');
  expect([place.kind, place.negate, plateWords(place)]).toEqual(['atlas', false, { kind: 'in', value: 'a place on the map' }]);
  const claim = parseFilter('-atlas:1,2,3,4,5,6@5f1c9a');
  expect([claim.kind, claim.negate, plateWords(claim)]).toEqual(['atlas', true, { kind: 'outside area', value: 'on the map' }]);
  const odd = parseFilter('atlas:banana');
  expect([odd.kind, odd.kind === 'text' && odd.odd]).toEqual(['text', true]);
  expect(looksLikeFilter('atlas:')).toBe(true);
});

test('the tokens survive the stack: lower case, no space, no `|`, a claim of 24 stakes about 400 characters', () => {
  expect(placeToken(7, '5f1c9a2e')).toBe('atlas:c7@5f1c9a');
  expect(claimToken([1.2346, 2.3451, 3.4562, 4.5678, 5.6789, 6.7891], '5f1c9a2e'))
    .toBe('atlas:1.235,2.345,3.456,4.568,5.679,6.789@5f1c9a');
  const poly = Array.from({ length: 2 * CLAIM_MAX }, (_, i) => 100.123 + i * 33.3337);
  const token = claimToken(poly, '5f1c9a2e');
  expect(token).toBe(token.toLowerCase());
  expect(/[\s|]/.test(token)).toBe(false);
  expect(token.length).toBeLessThanOrEqual(420);
  expect(readAtlasToken(token.slice('atlas:'.length))!.poly.length).toBe(2 * CLAIM_MAX);
  expect(readAtlasToken(claimToken([...poly, 1, 2], 'abcdef').slice(6))!.poly.length).toBe(2 * CLAIM_MAX);
});

test('point in polygon: inside and outside a square, a concave notch, and a self-crossing claim read even-odd', () => {
  const square = [0, 0, 10, 0, 10, 10, 0, 10];
  expect([inPolygon(5, 5, square), inPolygon(15, 5, square), inPolygon(-1, -1, square), inPolygon(5, 11, square)]).toEqual([true, false, false, false]);
  const notch = [0, 0, 10, 0, 10, 10, 5, 4, 0, 10];
  expect([inPolygon(5, 8, notch), inPolygon(5, 2, notch), inPolygon(1, 8, notch), inPolygon(9, 8, notch), inPolygon(2, 8, notch)]).toEqual([false, true, true, true, false]);
  const bow = [0, 0, 10, 10, 10, 0, 0, 10];
  expect([inPolygon(5, 2, bow), inPolygon(5, 8, bow), inPolygon(2, 5, bow), inPolygon(8, 5, bow)]).toEqual([false, false, true, true]);
});

test('found: a place is its members; a claim is what lies inside it on the sheet', () => {
  seedAtlas(ATLAS_WIRE);
  const a = latestAtlas();
  expect([...foundIn({ survey: '5f1c9a', place: 1, poly: [], pull: 0 }, a)].sort()).toEqual(['b1', 'b2', 'b3']);
  expect([...foundIn({ survey: '5f1c9a', place: -1, poly: [20, 220, 130, 220, 130, 330, 20, 330], pull: 0 }, a)].sort()).toEqual(['a1', 'a2']);
});

test('asked of the atlas: kept once a survey stands; another survey keeps nothing; no atlas at all fails and passes everything', async () => {
  seedAtlas(ATLAS_WIRE);
  expect([...(await askAtlas({ survey: '5f1c9a', place: 0, poly: [], pull: 0 })).found!].sort()).toEqual(['a1', 'a2', 'a3']);
  expect(await askAtlas({ survey: '0000aa', place: 0, poly: [], pull: 0 })).toEqual({ found: new Set(), failed: false, resurveyed: true });
  seedAtlas({ status: 'no_index', hint: 'siftd rebuild', points: { ids: [], x: [], y: [], cluster: [], nn: [] }, clusters: [] });
  expect(await askAtlas({ survey: '5f1c9a', place: 0, poly: [], pull: 0 })).toEqual({ found: null, failed: true, resurveyed: false });
});

test('end to end: a place stands as a filter, keeps its members, is named on its plate, and says why it holds the rest', async () => {
  seedCorpus(corpus());
  seedAtlas(ATLAS_WIRE);
  const s = await sifted('atlas:c0@5f1c9a', '', EPOCH, 'UTC');
  expect(ids(s.kept)).toEqual(['a1', 'a2', 'a3']);
  expect(s.held).toEqual([4]);
  expect(s.failed).toEqual([false]);
  expect(plateOf(s.specs[0]!)).toEqual({ kind: 'in', value: 'siftd / sieve' });
  const b1 = s.all.find((c) => c.id === 'b1')!, z9 = s.all.find((c) => c.id === 'z9')!;
  expect([whyHeld(s.specs[0]!, b1, 'UTC'), whyHeld(s.specs[0]!, z9, 'UTC')]).toEqual(['core / assignment', 'not on the map']);
  const over = await sifted('-atlas:c0@5f1c9a', '', EPOCH, 'UTC');
  expect(ids(over.kept)).toEqual(['b1', 'b2', 'b3', 'z9']);
  expect(plateOf(over.specs[0]!)).toEqual({ kind: 'not in', value: 'siftd / sieve' });
  const claim = await sifted('', 'atlas:700,500,1010,500,1010,700,700,700@5f1c9a', EPOCH, 'UTC');
  expect(ids(claim.kept)).toEqual(['b1', 'b2', 'b3']);
  expect(plateOf(claim.specs[0]!, { draft: true })).toEqual({ kind: 'area', value: 'G7 to J10' });
  // Nothing it is called by is its code.
  const tips = async (stack: string) => (await sieve({ stack })).filters[0]!.asks;
  expect([await tips('atlas:c0@5f1c9a'), await tips('atlas:c0@0000aa'), await tips('atlas:700,500,1010,500,1010,700,700,700@5f1c9a')]).toEqual(['The place siftd / sieve on the map', 'A place on an earlier map', 'The area G7 to J10 on the map']);
});

test('drawn on another survey: it keeps nothing, turned over or not, and its plate says the map was redrawn', async () => {
  seedCorpus(corpus());
  seedAtlas(ATLAS_WIRE);
  for (const token of ['atlas:c0@0000aa', '-atlas:c0@0000aa']) {
    const s = await sifted(token, '', EPOCH, 'UTC');
    expect([token, s.kept.length, s.held[0]]).toEqual([token, 0, 7]);
    expect(plateOf(s.specs[0]!)).toEqual({ kind: 'map redrawn', value: 'a place on an earlier map' });
    expect(whyHeld(s.specs[0]!, s.all[0]!, 'UTC')).toBe('an earlier map');
  }
  const spec = parseFilter('atlas:1,2,3,4,5,6@0000aa');
  if (spec.kind === 'atlas') spec.resurveyed = true;
  expect(passes(spec, conv({ id: 'a1' }), EPOCH, 'UTC', null)).toBe(false);
});

test('with no atlas behind it the filter says the ask failed and holds nothing back, as a failed word search does', async () => {
  seedCorpus(corpus());
  seedAtlas({ status: 'missing' });
  const s = await sifted('atlas:c0@5f1c9a', '', EPOCH, 'UTC');
  expect([s.kept.length, s.failed[0]]).toEqual([7, true]);
});
