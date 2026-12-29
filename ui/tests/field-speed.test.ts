// What the field costs, by what it asks of the canvas and of the layout: counts, which a slow machine does not change.
import { beforeEach, expect, test } from 'bun:test';
import { layoutTable, type Item } from '../lib/table';
import { Stage, forget } from './field-canvas';
import { DAY, holding, input, lay, range, world } from './field-kit';

beforeEach(forget);
const items = (n: number) => world(n, { every: (400 * DAY) / n });

test('a dense pan is drawn at rest in as many operations at 40,000 as at 2,500: its layers, its jewels and its ruler', () => {
  const ops = (n: number) => { forget(); const s = new Stage({ reduced: true }); s.show(lay(items(n)).t); s.rest(); return [s.ops, s.still.steps]; };
  const [small, large] = [ops(2500), ops(40_000)];
  expect(large[0]!).toBeLessThan(1.5 * small[0]!);
  // The curves are finer the more there are, to a point every pixel and a half.
  expect(large[1]!).toBeLessThan(4 * small[1]!);
});

test('where every grain is drawn, or flies, the work grows with them and no faster', () => {
  const work = (n: number) => {
    forget();
    const list = items(n), s = new Stage();
    s.show(lay(list, { arrange: 'ws' }).t); s.rest();
    const still = s.still.ops + s.still.steps;
    s.show(lay(list, { arrange: 'via' }).t); s.frame();
    const from = s.fly.ops + s.fly.steps; s.frame();
    return [still, s.fly.ops + s.fly.steps - from];
  };
  const [small, large] = [work(5000), work(20_000)];
  expect(large[0]! / small[0]!).toBeLessThan(5);
  expect(large[1]! / small[1]!).toBeLessThan(5);
  expect(large[1]! / 20_000).toBeLessThan(3);
});

test('a layout reads each conversation some twenty times, however they are arranged; by when, it sorts them, and that is all it adds', () => {
  const reads = (n: number, arrange: string) => {
    let count = 0;
    const list = items(n).map((c) => new Proxy(c, { get: (o, k) => { count++; return o[k as keyof Item]; } })), band = list.map((_, i) => (i % 3 ? 1 : 0));
    layoutTable(input(list, { arrange, committed: 1, band, stack: 'q' }));
    return count / n;
  };
  for (const arrange of ['when', 'plate', 'ws', 'via', 'by']) expect([arrange, reads(20_000, arrange) < (arrange === 'when' ? 1.5 : 1.05) * reads(2500, arrange)]).toEqual([arrange, true]);
});

test('the pointer over a dense pan redraws the loupe, not the field, and costs in proportion to what is under it', () => {
  const cost = (n: number) => {
    forget();
    const s = new Stage(), { t } = holding(items(n), [Math.floor(n / 4)]);
    s.show(t); s.rest(); s.show(null, { px: 700, py: 180, lx: 460 }); s.rest();
    const [still, fly, loupe] = [s.still.ops, s.fly.ops, s.loupe.ops + s.loupe.steps];
    for (const px of range(0, 20)) { s.show(null, { px: 700 + 3 * px }); s.rest(); }
    expect([s.still.ops - still, s.fly.ops - fly < 200]).toEqual([0, true]);
    return s.loupe.ops + s.loupe.steps - loupe;
  };
  expect(cost(40_000)).toBeLessThan(6 * cost(2500));
});

test('a letter typed reads each conversation a few times, for what it catches, and ranks and heaps none of them again', () => {
  let count = 0;
  const list = items(20_000).map((c) => new Proxy(c, { get: (o, k) => { count++; return o[k as keyof Item]; } }));
  const reads = (arrange: string, draft: string, band: number[]) => { count = 0; layoutTable(input(list, { arrange, drafting: true, draft, band })); return count / list.length; };
  for (const arrange of ['when', 'plate', 'ws', 'via', 'by']) {
    reads(arrange, 'x', list.map(() => 1));
    for (const k of [3, 4, 5]) expect([arrange, k, reads(arrange, 'x'.repeat(k), list.map((_, i) => (i % k ? 1 : 0))) < (arrange === 'plate' ? 10 : 3)]).toEqual([arrange, k, true]);
  }
});
