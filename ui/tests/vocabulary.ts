// What a person can read or hear, taken from the source: every string of the contracts and of the TypeScript behind
// them, but for the ones that plainly go nowhere near the page (a test id, a class, a comparison, a key).
import { Glob } from 'bun';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';

const UI = join(import.meta.dir, '..');
export interface Said { file: string; text: string }

/** Attributes no one reads. */
const UNSEEN = new Set(['testId', 'tid', 'id', 'key', 'class', 'glyph', 'surface', 'name', 'aria-controls', 'aria-labelledby', 'aria-describedby']);

interface Literal { text: string; before: string; after: string }

/**
 * The literals of some source, comments left out: a quoted string, and the still parts of a template with its moving
 * ones as `…`. What stands in `${…}` is source again, and is read the same way after what stands before the template.
 */
export function literalsOf(src: string, lang: 'contract' | 'ts'): Literal[] {
  const out: Literal[] = [];
  const read = (i: number, end: '' | '}', outer: string): number => {
    let code = outer, depth = 0;
    while (i < src.length) {
      const c = src[i]!, two = src.slice(i, i + 2);
      if (two === '//') { while (i < src.length && src[i] !== '\n') i++; continue; }
      if (two === '/*') { i = src.indexOf('*/', i) + 2; continue; }
      if (end === '}' && c === '}' && depth === 0) return i + 1;
      if (c === '{') depth++;
      if (c === '}') depth--;
      if (c === '"' || (c === "'" && lang === 'ts')) {
        let j = i + 1;
        while (src[j] !== c) j += src[j] === '\\' ? 2 : 1;
        out.push({ text: src.slice(i + 1, j), before: code, after: src.slice(j + 1, j + 12) });
        code += '""'; i = j + 1; continue;
      }
      if (c === '`') {
        const at = out.push({ text: '', before: code, after: '' }) - 1;
        let j = i + 1, text = '';
        while (src[j] !== '`') {
          if (src[j] === '\\') { text += src.slice(j, j + 2); j += 2; continue; }
          if (src[j] === '$' && src[j + 1] === '{') { text += '…'; j = read(j + 2, '}', `${code} \${ `); continue; }
          text += src[j++];
        }
        out[at] = { text, before: code, after: src.slice(j + 1, j + 12) };
        code += '""'; i = j + 1; continue;
      }
      if (lang === 'ts' && c === '/' && /(?:^|[=(,:[!&|?{};+\n]|=>|\breturn)\s*$/.test(code.slice(-12))) {
        let j = i + 1, set = false;
        while (src[j] !== '/' || set) { if (src[j] === '\\') j++; else if (src[j] === '[') set = true; else if (src[j] === ']') set = false; j++; }
        code += '//'; i = j + 1; continue;
      }
      // A contract's line is a statement; a script's is read to its last semicolon.
      code = c === '\n' && lang === 'contract' ? '' : c === ';' && lang === 'ts' ? '' : code + c;
      i++;
    }
    return i;
  };
  read(0, '', '');
  return out;
}

const compared = (l: Literal) => /[!=]==?\s*$/.test(l.before) || /^\s*[!=]==?/.test(l.after);
/** The attribute a contract's literal is given to: the last one named before it on its line. */
const attribute = (before: string) => [...before.matchAll(/(?<![\w!<>=-])([\w-]+)=(?!=)/g)].pop()?.[1] ?? '';

export function saidIn(file: string, src: string): Said[] {
  if (file.endsWith('.contract')) return literalsOf(src, 'contract').filter((l) => !compared(l) && !UNSEEN.has(attribute(l.before))).map((l) => ({ file, text: l.text }));
  const code = file.endsWith('.json') ? src : new Bun.Transpiler({ loader: file.endsWith('.ts') ? 'ts' : 'js' }).transformSync(src);
  return literalsOf(code, 'ts')
    .filter((l) => !compared(l) && !/\bcase\s*$|\b(?:from|import)\s*$|\bimport\(\s*$/.test(l.before) && !(/[\w)\]]\[\s*$/.test(l.before) && /^\s*\]/.test(l.after)) && !(/[{,]\s*$/.test(l.before) && /^\s*:/.test(l.after)))
    .map((l) => ({ file, text: l.text }));
}

/** Every file whose strings can reach a person. A stand-in, a tool and a test cannot, but for the assay's card. */
export const pages = (): string[] => ['*.contract', 'app.ts', 'app.json', 'lib/**/*.ts', 'modules/web/*.js', 'tools/card.mjs']
  .flatMap((g) => [...new Glob(g).scanSync(UI)]).filter((f) => !f.endsWith('.test.contract') && f !== 'shapes.contract').sort();

export const everythingSaid = (): Said[] => pages().flatMap((f) => saidIn(f, readFileSync(join(UI, f), 'utf8')));
