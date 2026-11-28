import { expect, test } from 'bun:test';
import { COLS, MAX_GRAINS, PITCH, PLATE, layoutTower, sizer, type Banded } from '../lib/tower';

const grain = (id: string, band: number): Banded => ({ id, band, size: 4, ore: 'ore.clay', label: id });

test('with no mesh everything rests in the pan, one row per COLS grains', () => {
  const all = Array.from({ length: COLS + 1 }, (_, i) => grain(`g${i}`, 0));
  const tower = layoutTower(all, 0);
  expect(tower.meshY).toEqual([]);
  expect(tower.height).toBe(2 * PITCH);
  expect(tower.grains.every((g) => g.kept)).toBe(true);
});

test('grains keep their order whatever pile they land in, so the fall can animate', () => {
  const before = layoutTower([grain('a', 0), grain('b', 0), grain('c', 0)], 0);
  const after = layoutTower([grain('a', 1), grain('b', 0), grain('c', 1)], 1);
  expect(before.grains.map((g) => g.id)).toEqual(['a', 'b', 'c']);
  expect(after.grains.map((g) => g.id)).toEqual(['a', 'b', 'c']);
});

test('a held pile rests on its mesh and what passes lands below the plate', () => {
  const tower = layoutTower([grain('held', 0), grain('kept', 1)], 1);
  const [held, kept] = tower.grains;
  expect(tower.meshY).toEqual([PITCH]);
  expect(held!.kept).toBe(false);
  expect(held!.y + held!.size).toBeLessThanOrEqual(tower.meshY[0]!);
  expect(kept!.kept).toBe(true);
  expect(kept!.y).toBeGreaterThanOrEqual(tower.meshY[0]! + PLATE);
  expect(tower.height).toBe(PITCH + PLATE + PITCH);
});

test('a mesh that holds nothing still gets a row, so plates never touch', () => {
  const tower = layoutTower([grain('kept', 2)], 2);
  expect(tower.meshY).toEqual([PITCH, PITCH + PLATE + PITCH]);
});

test('only the newest are drawn past the limit', () => {
  const all = Array.from({ length: MAX_GRAINS + 50 }, (_, i) => grain(`g${i}`, 0));
  expect(layoutTower(all, 0).grains).toHaveLength(MAX_GRAINS);
});

test('sizes follow the corpus: most grains small, the heaviest fifth large', () => {
  const tokens = Array.from({ length: 100 }, (_, i) => (i + 1) * 1000);
  const sizeOf = sizer(tokens);
  const sizes = tokens.map(sizeOf);
  expect(sizeOf(1000)).toBe(4);
  expect(sizeOf(100_000)).toBe(10);
  expect(sizes.filter((s) => s === 10).length).toBeLessThan(sizes.filter((s) => s === 4).length);
});
