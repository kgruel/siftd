// The atlas's sheet (lib/atlas): the view maths, the relief and its contours, the sun's side of a stretch,
// the names that print, a claim closed and its token round trip, and the map from the corpus to the sheet.
// The wire and the sources are tests/atlas.test.ts; the mesh is tests/atlas-mesh.test.ts.
import { expect, test } from 'bun:test';
import { COLLAR, between, clampCentre, ease, extentOf, fitScale, frameBox, toPxX, toPxY, toSheetX, toSheetY, viewOf, zoomAbout } from '../lib/atlas/view';
import { LIT, PLAIN, SHADE, cellFor, chaikin, contours, densityAt, densityGrid, facingOf, isIndex, levelsUpTo, reliefOf, sampleAt, simplify, zoomMaxOf } from '../lib/atlas/relief';
import { fitTitle, labelsAt, nameBlock, nameParts, trackOf, type PlaceIn } from '../lib/atlas/names';
import { claimOf, closeClaim, papersOf } from '../lib/atlas/claim';
import { CLAIM_MAX, claimToken, inPolygon, readAtlasToken } from '../lib/atlas/mesh';
import { corpusOf, costSteps, keeps, UNPRICED } from '../lib/atlas/sheet';
import { claimsIn, heldOf, CONTOUR, HELD_DAY, HELD_NIGHT } from '../lib/atlas/draw';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { oklchOf, PAPER, LIGHT } from '../lib/field/palette';
import { squareOf, toAtlas } from '../lib/atlas/data';
import { blankTargets, HELD } from '../lib/field/store';
import { stampWidth } from '../lib/type';
import { ATLAS_WIRE as WIRE } from './fixtures';

// canon() as app.contract writes it: a token lowercased, its spaces taken out.
const canon = (t: string) => t.trim().toLowerCase();

const E = { cx: 500, cy: 400, hx: 300, hy: 150 };

test('the fit: the survey inside the collar with one scale for both axes, the narrower side deciding', () => {
  // 1000 by 500 px less the collar: 964 / 600 across, 464 / 300 down; down decides.
  expect(fitScale(E, 1000, 500)).toBeCloseTo((500 - 2 * COLLAR) / 300, 9);
  const v = viewOf(E, 1000, 500, -1, -1, 1);
  expect([v.cx, v.cy]).toEqual([500, 400]);
  // The home centre is the middle of the box; a sheet point and its px go there and back.
  expect(toPxX(v, 500)).toBe(500);
  expect(toPxY(v, 400)).toBe(250);
  expect(toSheetX(v, toPxX(v, 612.5))).toBeCloseTo(612.5, 9);
  expect(toSheetY(v, toPxY(v, 333))).toBeCloseTo(333, 9);
  // The extent of points: their box, padded 5%, never thinner than 50 a side.
  const ex = extentOf(new Float32Array([100, 300]), new Float32Array([500, 500]), 2);
  expect([ex.cx, ex.cy, ex.hx, ex.hy]).toEqual([200, 500, 102, 50]);
  // Padded by the relief's reach (three bandwidths) so no first contour meets the neatline at the whole sheet.
  const padded = extentOf(new Float32Array([100, 300]), new Float32Array([500, 500]), 2, 30);
  expect([padded.hx, padded.hy]).toEqual([130 * 1.02, 50 * 1]);
});

test('zoom about a point keeps the sheet point under it, and the clamp keeps the map on the survey', () => {
  const v = viewOf(E, 1000, 500, -1, -1, 2);
  const px = 800, py = 120;
  const sx = toSheetX(v, px), sy = toSheetY(v, py);
  const k2 = v.k * 1.5;
  const [cx, cy] = zoomAbout(v, px, py, k2);
  const w = { ...v, cx, cy, k: k2 };
  expect(toSheetX(w, px)).toBeCloseTo(sx, 9);
  expect(toSheetY(w, py)).toBeCloseTo(sy, 9);
  // At zoom 1 the whole survey shows: any centre asked is its middle.
  expect(clampCentre(E, 1000, 500, 1, 900, 10)).toEqual([500, 400]);
  // Zoomed 4: the half view across is 964 / (2 k), and the centre stops that far inside the survey's edge.
  const k = fitScale(E, 1000, 500) * 4, hw = (1000 - 2 * COLLAR) / (2 * k);
  const [x] = clampCentre(E, 1000, 500, 4, 10_000, 400);
  expect(x).toBeCloseTo(500 + 300 - hw, 9);
  // The app.contract sums (`acx`, `atlasSet`) are these: spanX is 2 hx.
  const spanX = 2 * E.hx, ak0 = Math.min((1000 - 36) / spanX, (500 - 36) / (2 * E.hy));
  expect(ak0).toBeCloseTo(fitScale(E, 1000, 500), 9);
  // The wheel's sum: the new centre from the pointer, the zoom before and after.
  const z1 = 2, z2 = 3, ux = (px - 1000 / 2) / ak0;
  expect(v.cx + ux * (1 / z1 - 1 / z2)).toBeCloseTo(cx, 9);
});

test('a glide moves every point on a straight line at the curve’s pace; the curve runs 0 to 1 and eases out', () => {
  const a = viewOf(E, 1000, 500, 450, 380, 2), b = viewOf(E, 1000, 500, 620, 430, 5);
  for (const p of [0, 0.25, 0.5, 0.9, 1]) {
    const m = between(a, b, p);
    for (const [x, y] of [[300, 300], [700, 450], [512, 401]] as const) {
      expect(toPxX(m, x)).toBeCloseTo(toPxX(a, x) + (toPxX(b, x) - toPxX(a, x)) * p, 6);
      expect(toPxY(m, y)).toBeCloseTo(toPxY(a, y) + (toPxY(b, y) - toPxY(a, y)) * p, 6);
    }
  }
  expect(ease(0)).toBe(0);
  expect(ease(1)).toBe(1);
  expect(ease(0.5)).toBeGreaterThan(0.85);
  // Framing a place: a zoom between 2 and 16, centred on its box.
  const f = frameBox(E, 1000, 500, 480, 390, 520, 410);
  expect([f.x, f.y]).toEqual([500, 400]);
  expect(f.z).toBeGreaterThanOrEqual(2);
  expect(f.z).toBeLessThanOrEqual(16);
});

test('the density grid holds each grain whole, and reads in grains a cell', () => {
  const n = 400, x = new Float32Array(n), y = new Float32Array(n);
  for (let i = 0; i < n; i++) { x[i] = 500 + ((i * 37) % 21) - 10; y[i] = 500 + ((i * 53) % 21) - 10; }
  const g = densityGrid(x, y, n, 400, 400, 600, 600, 2, 5, 1);
  // Mass: the sum of grains a unit cell over the grid's area is the count.
  let sum = 0;
  for (const v of g.v) sum += v;
  expect(sum * g.s * g.s).toBeCloseTo(n, 0);
  // Densest at the middle, nothing far out; a cell four times the area reads four times the grains.
  expect(densityAt(g, 500, 500)).toBeGreaterThan(densityAt(g, 520, 500));
  expect(densityAt(g, 595, 595)).toBeLessThan(0.01);
  const g4 = densityGrid(x, y, n, 400, 400, 600, 600, 2, 5, 2);
  expect(densityAt(g4, 500, 500)).toBeCloseTo(4 * densityAt(g, 500, 500), 3);
  // The levels double from one up to the peak; every fifth is an index line; the cell aims the peak at about 2^6.5.
  expect(levelsUpTo(70)).toEqual([1, 2, 4, 8, 16, 32, 64]);
  expect([0, 1, 2, 3, 4, 9].map(isIndex)).toEqual([false, false, false, false, true, true]);
  const c = cellFor(0.5);
  expect(Math.abs(Math.log2(0.5 * c * c) - 6.5)).toBeLessThan(1.2);
});

test('marching squares on a known cone: one ring a level, unclosed (it ends where it began), of the right radius', () => {
  // A cone of height 10 at (50, 50): v = max(0, 10 - r / 4); the level 6 ring has radius 16.
  const nx = 101, ny = 101, v = new Float32Array(nx * ny);
  for (let j = 0; j < ny; j++) for (let i = 0; i < nx; i++) v[j * nx + i] = Math.max(0, 10 - Math.hypot(i - 50, j - 50) / 4);
  const g = { x0: 0, y0: 0, s: 1, nx, ny, v };
  const lines = contours(g, [2, 6], 0);
  expect(lines.start.length - 1).toBe(2);
  for (let q = 0; q < 2; q++) {
    const a = lines.start[q]!, b = lines.start[q + 1]! - 1;
    // A ring comes back to its first vertex by a line, never by closePath.
    expect(lines.xy[2 * a]).toBeCloseTo(lines.xy[2 * b]!, 6);
    expect(lines.xy[2 * a + 1]).toBeCloseTo(lines.xy[2 * b + 1]!, 6);
    const R = q === 0 ? 32 : 16;
    for (let i = a; i <= b; i++) expect(Math.abs(Math.hypot(lines.xy[2 * i]! - 50, lines.xy[2 * i + 1]! - 50) - R)).toBeLessThan(0.6);
  }
  // The inner ring holds no ring of a higher level: it is the summit's; the outer one is not.
  expect([...lines.top]).toEqual([0, 1]);
  // Simplifying keeps a ring's ends and drops what lies within the tolerance.
  const raw = [0, 0, 1, 0.01, 2, 0, 3, 0.01, 4, 0];
  expect(simplify(raw, 0.1)).toEqual([0, 0, 4, 0]);
  expect(simplify(raw, 0.001).length).toBe(raw.length);
});

test('the sun’s side of a stretch: lit facing the upper left, in shade facing away, plain across', () => {
  // The gradient points uphill; downhill toward the sun (upper left, y down) is lit.
  expect(facingOf(1, 1)).toBe(LIT); // uphill down-right: the slope falls to the upper left
  expect(facingOf(-1, -1)).toBe(SHADE);
  expect(facingOf(1, -1)).toBe(PLAIN);
  expect(facingOf(0, 0)).toBe(PLAIN);
  // On the cone, the upper-left stretch of a ring is lit and the lower-right in shade.
  const nx = 61, v = new Float32Array(nx * nx);
  for (let j = 0; j < nx; j++) for (let i = 0; i < nx; i++) v[j * nx + i] = Math.max(0, 10 - Math.hypot(i - 30, j - 30) / 3);
  const lines = contours({ x0: 0, y0: 0, s: 1, nx, ny: nx, v }, [5], 0);
  let ul = 0, ulLit = 0, lr = 0, lrShade = 0;
  for (let i = lines.start[0]!; i < lines.start[1]! - 1; i++) {
    const mx = (lines.xy[2 * i]! + lines.xy[2 * i + 2]!) / 2 - 30, my = (lines.xy[2 * i + 1]! + lines.xy[2 * i + 3]!) / 2 - 30;
    if (mx < -5 && my < -5) { ul++; if (lines.step[i] === LIT) ulLit++; }
    if (mx > 5 && my > 5) { lr++; if (lines.step[i] === SHADE) lrShade++; }
  }
  expect(ul).toBeGreaterThan(3);
  expect(ulLit).toBe(ul);
  expect(lrShade).toBe(lr);
});

test('a survey’s relief: rings round a place of many grains, none round a grain alone; its summit a real member, its box round its members', () => {
  // Forty grains round (300, 300), and one alone at (700, 700).
  const n = 41, x = new Float32Array(n), y = new Float32Array(n), cluster = new Int32Array(n);
  for (let i = 0; i < 40; i++) { x[i] = 300 + ((i * 7) % 31) - 15; y[i] = 300 + ((i * 13) % 31) - 15; cluster[i] = 0; }
  x[40] = 700; y[40] = 700; cluster[40] = 1;
  const r = reliefOf(1, x, y, n, cluster, { x0: 250, y0: 250, x1: 750, y1: 750 });
  expect(r.levels[0]).toBe(1);
  expect(r.lines.segments).toBeGreaterThan(0);
  let nearLone = 0;
  for (let i = 0; i < r.lines.xy.length; i += 2) if (Math.hypot(r.lines.xy[i]! - 700, r.lines.xy[i + 1]! - 700) < 80) nearLone++;
  expect(nearLone).toBe(0);
  expect(r.ground(300, 300)).toBe(true);
  const top = r.summits.get(0)!;
  expect([...x].some((v, i) => v === top.x && y[i] === top.y)).toBe(true);
  expect(r.boxes.get(1)).toEqual([700, 700, 700, 700]);
  // A grain alone never reaches the second level: the legend's cell is held under sqrt(4 pi) sigma.
  expect(r.cell).toBeLessThan(Math.sqrt(4 * Math.PI) * r.sigma);
});

test('a name stamps its workspace only when it begins with it; any other name is terms throughout, set with no stamp', () => {
  expect(nameParts('siftd / pan', 'siftd')).toEqual({ stamp: 'SIFTD', term: 'pan' });
  expect(nameParts('stream-archiver / youtube', 'stream-archiver')).toEqual({ stamp: 'STREAM-ARCHIVER', term: 'youtube' });
  // `lean / interop`: the workspace holds under 60% of the place, so both words are terms.
  expect(nameParts('lean / interop', 'core')).toEqual({ stamp: '', term: 'lean / interop' });
  expect(nameParts('lean / interop')).toEqual({ stamp: '', term: 'lean / interop' });
  expect(nameParts('a-very-long-workspace-name / x', 'a-very-long-workspace-name').stamp).toBe('A-VERY-LONG.');
  expect(nameParts('café / x', 'café').stamp).toBe('CAF');
  expect(trackOf(100, 100)).toBe(3);
  expect(trackOf(30, 100)).toBe(1);
  expect(trackOf(10, 100)).toBe(0);
  expect(trackOf(100, 100, 15)).toBe(1);
  // The block is counted as the view sets it: padding 2 by 4 inside a 1.5 px border, the stamp tracked on every letter.
  const b = nameBlock('SIFTD', 'pan', '93', 3);
  expect(b.w).toBe(Math.ceil(Math.max(stampWidth('SIFTD') + 15, 3 * 7.15 + 5 + 2 * 7.15)) + 11);
  expect(b.h).toBe(12 + 1 + 13 + 7);
  expect(nameBlock('', 'lean / interop', '61', 0).h).toBe(13 + 7);
  expect(nameBlock('SIFTD', 'pan', '93', 4, 22).h).toBe(24 + 1 + 13 + 7);
  expect(fitTitle('short')).toBe('short');
  expect(fitTitle('word '.repeat(80)).endsWith('…')).toBe(true);
});

test('a name never covers a grain: it stands clear of every grain by 6 px, of every name and the neatline, or does not print', () => {
  const v = viewOf(E, 1000, 500, -1, -1, 1);
  // Two islands of grains, a dense one and a small one, as drawn (px), and their places.
  const spots: { x: number; y: number; r: number }[] = [];
  for (let i = 0; i < 400; i++) spots.push({ x: 300 + (i % 20) * 6, y: 200 + Math.floor(i / 20) * 6, r: 1.5 });
  for (let i = 0; i < 9; i++) spots.push({ x: 700 + (i % 3) * 5, y: 300 + Math.floor(i / 3) * 5, r: 1.5 });
  const sheet = (px: number, py: number) => [toSheetX(v, px), toSheetY(v, py)] as const;
  const [ax, ay] = sheet(357, 257), [bx, by] = sheet(705, 305), [cx, cy] = sheet(330, 230);
  const box = (x0: number, y0: number, x1: number, y1: number): [number, number, number, number] => { const [a0, b0] = sheet(x0, y0), [a1, b1] = sheet(x1, y1); return [a0, b0, a1, b1]; };
  const places: PlaceIn[] = [
    { id: 0, name: 'siftd / argument', workspace: 'siftd', size: 300, x: ax, y: ay, box: box(300, 200, 414, 314), around: box(300, 200, 414, 314), island: 1, token: 't0', on: false, big: true },
    { id: 1, name: 'siftd / step', workspace: 'siftd', size: 100, x: cx, y: cy, box: box(300, 200, 360, 260), around: box(300, 200, 414, 314), island: 1, token: 't1', on: false, big: false },
    { id: 2, name: 'lean / interop', workspace: 'core', size: 9, x: bx, y: by, box: box(700, 300, 710, 310), around: box(700, 300, 710, 310), island: 2, token: 't2', on: false, big: false },
  ];
  const at = labelsAt(v, places, [], 1, spots);
  // Every island named; the small island's place is named though a larger place of the first island exists.
  expect(at.map((l) => l.place).sort()).toContain(2);
  expect(at.find((l) => l.place === 0)!.px).toBe(22);
  expect(at.find((l) => l.place === 2)!.text).toBe('');
  for (const l of at) {
    const x = Math.round(toPxX(v, l.x)) + l.dx, y = Math.round(toPxY(v, l.y)) + l.dy;
    for (const s of spots) {
      const dx = Math.max(x - s.x, 0, s.x - (x + l.w)), dy = Math.max(y - s.y, 0, s.y - (y + l.h));
      expect(Math.hypot(dx, dy)).toBeGreaterThanOrEqual(s.r + 6 - 2.5);
    }
    expect(x).toBeGreaterThanOrEqual(COLLAR);
    expect(y + l.h).toBeLessThanOrEqual(500 - COLLAR);
  }
});

test('a claim is closed and simplified to at most 24 vertices, and its token survives canon() and reads back', () => {
  const raw: number[] = [];
  for (let k = 0; k < 400; k++) { const t = (k / 400) * Math.PI * 2; raw.push(500 + 100 * Math.cos(t) + (k % 3) * 0.01, 400 + 60 * Math.sin(t)); }
  const poly = closeClaim(raw);
  expect(poly.length / 2).toBeLessThanOrEqual(CLAIM_MAX);
  expect(poly.length / 2).toBeGreaterThanOrEqual(6);
  const tok = claimToken(poly, '5F1C9A2E');
  expect(tok.length).toBeLessThanOrEqual(400);
  expect(tok.includes(' ') || tok.includes('|')).toBe(false);
  const back = readAtlasToken(canon(tok).slice(6))!;
  expect(back.survey).toBe('5f1c9a');
  expect(back.poly).toEqual(poly);
  expect(inPolygon(500, 400, back.poly)).toBe(true);
  expect(inPolygon(650, 400, back.poly)).toBe(false);
  expect(claimOf('1,2,3')).toEqual([]);
  expect(claimOf('')).toEqual([]);
  expect(closeClaim([1, 2])).toEqual([]);
  // A stroke drawn straight, corner to corner, stakes the box it spans.
  expect(closeClaim([100, 200, 150, 260, 200, 330, 250, 400])).toEqual([100, 200, 250, 200, 250, 400, 100, 400]);
  expect(closeClaim([100, 200, 300, 200])).toEqual([]);
  // The claims a stack and a draft hold, on this survey only: committed, then drafted; turned over said so.
  const ks = claimsIn(`in:siftd|-${tok.toLowerCase()}`, tok.toLowerCase(), '5f1c9a2e');
  expect(ks.map((k) => [k.draft, k.negate])).toEqual([[false, true], [true, false]]);
  expect(claimsIn(tok.toLowerCase(), '', 'deadbeef')).toEqual([]);
});

test('a claim’s papers: the grains inside, the kept of them, their cost; the corpus mapped onto the sheet once', () => {
  const a = toAtlas(WIRE, 21);
  // The corpus in its own order: b1, a1, a2, a3, x (not on the sheet); a1 held; b1 unpriced.
  const t = blankTargets(5);
  (t as { ids: readonly string[] }).ids = ['b1', 'a1', 'a2', 'a3', 'x'];
  t.f.set([0, HELD, 0, 0, 0]);
  t.cost.set([NaN, 3, 2.5, 1, 9]);
  const of = corpusOf(a, t);
  expect([...of]).toEqual([1, 2, 3, 0, -1, -1]);
  expect(corpusOf(a, t)).toBe(of);
  expect([0, 1, 2, 3].map((p) => keeps(t, of, p))).toEqual([false, true, true, true]);
  // Round cluster 0 (x 50 to 150, y 200 to 300).
  const papers = papersOf([20, 180, 180, 180, 180, 320, 20, 320], a, t, null, squareOf);
  expect([papers.count, papers.kept, papers.cost, papers.squares]).toEqual([3, 2, '$3.50', 'A2 to B4']);
  // Cost steps: four by the priced costs' 40th, 75th and 93rd percentiles; unpriced apart.
  const steps = costSteps(Float32Array.from([NaN, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10]));
  expect(steps[0]).toBe(UNPRICED);
  expect([...steps.slice(1)]).toEqual([0, 0, 0, 0, 1, 1, 1, 2, 2, 3]);
});

test('held is matte, by Day as by Night: one neutral for every lab, with no hue by Day (OKLab chroma under 0.02)', () => {
  expect(heldOf(false)).toBe(HELD_DAY);
  expect(heldOf(true)).toBe(HELD_NIGHT);
  expect(HELD_DAY).toBe(LIGHT.line);
  expect(oklchOf(HELD_DAY)[1]).toBeLessThan(0.02);
  // By Night the unexposed print: the paper (chalk over the bath), at half strength, the same for every lab.
  expect(HELD_NIGHT.startsWith('rgba(') || HELD_NIGHT.startsWith('#')).toBe(true);
  expect(oklchOf(PAPER)[1]).toBeLessThan(0.05);
});

test("the legend draws the contours with the sheet's own tokens and widths, Day and Night", () => {
  const src = readFileSync(join(import.meta.dir, '..', 'atlas.contract'), 'utf8');
  const block = src.slice(src.indexOf("---- The contours' samples"), src.indexOf("---- end the contours' samples"));
  const D = CONTOUR.day, N = CONTOUR.night;
  // Ordinary: Day's lit (with its highlight) and shade, Night's one chalk.
  expect(block).toContain(`stroke="var(--${D.highlight})" stroke-width=1`);
  expect(block).toContain(`stroke="var(--${D.tokens[0]})" stroke-width=${D.widths[0]}`);
  expect(block).toContain(`stroke=(dark ? "var(--${N.tokens[2]})" : "var(--${D.tokens[2]})") stroke-width=(dark ? ${N.widths[2]} : ${D.widths[2]})`);
  // Index: Day's lit and shade, Night's one.
  expect(block).toContain(`stroke=(dark ? "var(--${N.tokens[3]})" : "var(--${D.tokens[3]})") stroke-width=(dark ? ${N.widths[3]} : ${D.widths[3]})`);
  expect(block).toContain(`stroke=(dark ? "var(--${N.tokens[5]})" : "var(--${D.tokens[5]})") stroke-width=(dark ? ${N.widths[5]} : ${D.widths[5]})`);
  // Every contour is opaque and a whole line: no step is the floor's own colour or under 1 px.
  for (const K of [D, N]) for (const w of K.widths) expect(w).toBeGreaterThanOrEqual(1);
  expect(D.tokens.includes('raised' as never)).toBe(false);
  // An index line is heavier than the ordinary in each step.
  for (const K of [D, N]) for (let s = 0; s < 3; s++) expect(K.widths[s + 3]!).toBeGreaterThan(K.widths[s]!);
});

test('the ground is re-cut with zoom: sampled at the survey cell halved or doubled to 6 to 12 px on screen, on the one anchored grid; smoothed twice', () => {
  // A cell of 8 units: at 1.15 px a unit it is 9.2 px (kept); at 4 px a unit 32 px, halved twice to 8 px; at 0.4, doubled to 6.4 px.
  expect(sampleAt(8, 1.15)).toBe(8);
  expect(sampleAt(8, 4)).toBe(2);
  expect(sampleAt(8, 0.4)).toBe(16);
  for (const k of [0.3, 0.9, 1.7, 3.3, 9, 27]) { const s = sampleAt(8, k); expect(s * k).toBeGreaterThanOrEqual(6); expect(s * k).toBeLessThanOrEqual(12); expect(Math.abs(Math.log2(s / 8) % 1)).toBe(0); }
  // It changes only when the zoom crosses a doubling.
  expect(sampleAt(8, 2.0)).toBe(sampleAt(8, 2.9));
  // Chaikin: a ring stays a ring (it ends where it began), corners are cut, an open line keeps its ends.
  const square = [0, 0, 10, 0, 10, 10, 0, 10, 0, 0];
  const ring = chaikin(square, 2);
  expect(ring.length / 2).toBe(2 * 2 * 4 + 1);
  expect([ring[0], ring[1]]).toEqual([ring[ring.length - 2], ring[ring.length - 1]]);
  for (let i = 0; i < ring.length; i += 2) expect(Math.hypot(ring[i]! - 5, ring[i + 1]! - 5)).toBeLessThan(Math.hypot(5, 5));
  const open = chaikin([0, 0, 10, 0, 10, 10], 1);
  expect([open[0], open[1], open[open.length - 2], open[open.length - 1]]).toEqual([0, 0, 10, 10]);
  // The deepest zoom: the map's shorter side still spans six bandwidths.
  expect(zoomMaxOf(9, 1.15, 724)).toBeCloseTo(724 / (6 * 9 * 1.15), 9);
  expect(zoomMaxOf(9, 1.15, 50)).toBe(2);
});
