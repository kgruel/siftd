// Which way the data module's files lean on each other, read from their imports: none leans on itself by way of others, so
// what a file needs is all below it, and it is whole when it is first read. An import of types alone is no import here: it
// is gone when the page runs. And one file asks siftd.
import { expect, test } from 'bun:test';
import { existsSync, readFileSync } from 'node:fs';
import { join } from 'node:path';

const UI = join(import.meta.dir, '..'), ts = new Bun.Transpiler({ loader: 'ts' });
const FILES = ['app.ts', ...new Bun.Glob('lib/**/*.ts').scanSync(UI)].filter((p) => !p.endsWith('.d.ts')).sort();
const sources = new Map(FILES.map((p) => [p, readFileSync(join(UI, p), 'utf8')]));

/** Each file and those it imports of the same files, also what it hands on (`export … from`) and what it asks for as it runs (`import()`). A path that leads nowhere is an error, not nothing. */
function importsOf(files: ReadonlyMap<string, string>): Map<string, string[]> {
  return new Map([...files].map(([from, source]) => [from, ts.scanImports(source).flatMap(({ path }) => {
    if (!path.startsWith('.')) return [];
    const to = join(from, '..', path), here = [to, `${to}.ts`, `${to}/index.ts`].find((p) => files.has(p));
    if (here === undefined && !existsSync(join(UI, to))) throw new Error(`${from} imports ${path}, which is not there`);
    return here === undefined ? [] : [here];
  })]));
}

/** The files that lead back to themselves, those of one ring together. */
function ringsIn(imports: ReadonlyMap<string, string[]>): string[][] {
  const reach = new Map([...imports.keys()].map((from) => { const seen = new Set<string>(imports.get(from)); for (const at of seen) for (const to of imports.get(at)!) seen.add(to); return [from, seen]; }));
  const rings = [...reach].filter(([from, seen]) => seen.has(from)).map(([from, seen]) => [...seen].filter((to) => reach.get(to)!.has(from)).sort().join(' '));
  return [...new Set(rings)].map((ring) => ring.split(' '));
}

/** The files whose code names one of the browser's ways out, by itself or as the page's (`app.ts` has a grant called `net.fetch`, which is neither). Comments and types are not code. */
const waysOut = (files: ReadonlyMap<string, string>): string[] =>
  [...files].filter(([, source]) => /(?<!\.)\b(?:fetch|XMLHttpRequest|EventSource|WebSocket|sendBeacon)\b|\b(?:globalThis|window|self|navigator)\.(?:fetch|XMLHttpRequest|EventSource|WebSocket|sendBeacon)\b/.test(ts.transformSync(source))).map(([path]) => path);

test('no file of the data module imports itself by way of others', () => {
  expect(FILES.length).toBeGreaterThan(60);
  expect(ringsIn(importsOf(sources))).toEqual([]);
});

test.each([
  ['the board that reads the sift', 'lib/board.ts', "import { sifted } from './corpus';", ['lib/board.ts', 'lib/corpus.ts']],
  ['a request that knows the list', 'lib/http.ts', "import { corpusNow } from './corpus';", ['lib/http.ts', 'lib/corpus.ts']],
  ['a name that is only handed on', 'lib/filter.ts', "export { corpusNow } from './corpus';", ['lib/filter.ts', 'lib/corpus.ts']],
  ['one that is asked for as it runs', 'lib/search.ts', "export const late = () => import('./corpus');", ['lib/search.ts', 'lib/corpus.ts']],
  ['the dial that reads its atlas', 'lib/atlas/dial.ts', "import { atlasAt } from './data'; atlasAt(0);", ['lib/atlas/dial.ts', 'lib/atlas/data.ts']],
] as const)('and one that did would be found: %s', (_, file, line, ring) => {
  const planted = new Map(sources).set(file, `${line}\n${sources.get(file)!}${line.includes('import {') ? `\nexport const used = [${/\{ (\w+) \}/.exec(line)![1]}];` : ''}`);
  const found = ringsIn(importsOf(planted));
  expect(found).toHaveLength(1);
  expect(found[0]).toEqual(expect.arrayContaining([...ring]));
});

test('an import of types is none, and one that leads nowhere is said', () => {
  const only = (line: string) => importsOf(new Map([['lib/a.ts', line], ['lib/b.ts', '']])).get('lib/a.ts');
  expect([only("import type { B } from './b'; let b: B;"), only("import { b } from './b'; b();")]).toEqual([[], ['lib/b.ts']]);
  expect(() => only("import { c } from './c'; c();")).toThrow('lib/a.ts imports ./c');
});

test('one file of the data module names a way out of the page, and a second would be found', () => {
  expect(waysOut(sources)).toEqual(['lib/http.ts']);
  expect(sources.get('lib/http.ts')!.match(/await fetch\(/g)).toHaveLength(2);
  expect(waysOut(new Map(sources).set('lib/files.ts', `${sources.get('lib/files.ts')!}\nexport const f = () => globalThis.fetch('/api/v1/files');`))).toEqual(['lib/files.ts', 'lib/http.ts']);
});
