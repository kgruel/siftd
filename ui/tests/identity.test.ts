import { describe as group, expect, test } from 'bun:test';
import { readFileSync, readdirSync } from 'node:fs';
import { join } from 'node:path';
import { contractBlock } from './fixtures';
import { DARK, KEPT_P3_DARK, LIGHT, QUIET, floorOf, mixed, oklchOf, oklchOfP3 } from '../lib/field/palette';
import { P3_DARK } from '../lib/plates/palette';
import { CHARS, MONO_EM, SANS_ADVANCE, SANS_UNITS, STAMP_ADVANCE, STAMP_PX, STAMP_TRACK, STAMP_UNITS, stampWidth } from '../lib/type';

const UI = join(import.meta.dir, '..');
const read = (p: string) => readFileSync(join(UI, p), 'utf8');

function tokens(): Record<string, [string, string]> {
  const out: Record<string, [string, string]> = {};
  for (const m of read('app.tamber').matchAll(/^\s*([\w.]+) = light-dark\((#[0-9a-f]{6}), (#[0-9a-f]{6})\)/gm)) out[m[1]!] = [m[2]!, m[3]!];
  return out;
}

const sRGBtoY = (hex: string) => {
  const [r, g, b] = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255) as [number, number, number];
  return 0.2126729 * r ** 2.4 + 0.7151522 * g ** 2.4 + 0.072175 * b ** 2.4;
};
export function apcaLc(text: string, background: string): number {
  const blkThrs = 0.022, blkClmp = 1.414, deltaYmin = 0.0005, loClip = 0.1;
  const clamp = (y: number) => (y > blkThrs ? y : y + (blkThrs - y) ** blkClmp);
  const t = clamp(sRGBtoY(text)), b = clamp(sRGBtoY(background));
  if (Math.abs(b - t) < deltaYmin) return 0;
  if (b > t) {
    const sapc = (b ** 0.56 - t ** 0.57) * 1.14;
    return sapc < loClip ? 0 : (sapc - 0.027) * 100;
  }
  const sapc = (b ** 0.65 - t ** 0.62) * 1.14;
  return sapc > -loClip ? 0 : (sapc + 0.027) * 100;
}

const oklab = (hex: string) => {
  const [L, C, H] = oklchOf(hex);
  return [L, C * Math.cos((H * Math.PI) / 180), C * Math.sin((H * Math.PI) / 180)] as const;
};
const distance = (a: string, b: string) => { const x = oklab(a), y = oklab(b); return Math.hypot(x[0] - y[0], x[1] - y[1], x[2] - y[2]); };

group('the tokens, proved', () => {
  const T = tokens();
  const SCHEMES = [['Day', 0], ['Night', 1]] as const;

  test('APCA\'s reference pairs come out as published (the implementation is APCA\'s)', () => {
    expect(apcaLc('#888888', '#ffffff')).toBeCloseTo(63.06, 1);
    expect(apcaLc('#ffffff', '#888888')).toBeCloseTo(-68.54, 1);
    expect(apcaLc('#000000', '#aaaaaa')).toBeCloseTo(58.15, 1);
  });

  test('body text: ink on page and raised, |Lc| >= 75', () => {
    for (const [, i] of SCHEMES) for (const g of ['page', 'raised']) expect([g, Math.abs(apcaLc(T.ink![i], T[g]![i])) >= 75]).toEqual([g, true]);
  });

  test('small labels and telemetry: ink.soft, ink.mute, kept.ink and moss on page, raised and the selected row\'s kept.wash, |Lc| >= 60', () => {
    for (const [scheme, i] of SCHEMES) {
      for (const t of ['ink.soft', 'ink.mute', 'kept.ink', 'moss']) {
        for (const g of ['page', 'raised', 'kept.wash']) expect([scheme, t, g, Math.abs(apcaLc(T[t]![i], T[g]![i])) >= 60]).toEqual([scheme, t, g, true]);
      }
    }
  });

  test('small text on the stage\'s own ground: ink.soft, ink.mute, kept.ink and moss on the floor as it reads (the Day concrete at its aggregate\'s mean, the bath by Night), |Lc| >= 60', () => {
    expect(LIGHT.page).toBe(T.page![0]);
    for (const [scheme, i] of SCHEMES) {
      const ground = floorOf(i === 1);
      for (const t of ['ink.soft', 'ink.mute', 'kept.ink', 'moss']) expect([scheme, t, Math.abs(apcaLc(T[t]![i], ground)) >= 60]).toEqual([scheme, t, true]);
    }
    expect(Math.abs(apcaLc(T['ink.mute']![0], floorOf(false)))).toBeGreaterThanOrEqual(60.5);
    const app = read('app.contract');
    expect(app.match(/text d\.label class=Meta font-size=9 color="ink\.soft"/g)?.length).toBe(2);
    expect(app).not.toMatch(/text d\.label class=Meta[^\n]*color="ink\.mute"/);
  });

  test('large display numerals: kept on page and raised, |Lc| >= 45', () => {
    for (const [scheme, i] of SCHEMES) for (const g of ['page', 'raised']) expect([scheme, g, Math.abs(apcaLc(T.kept![i], T[g]![i])) >= 45]).toEqual([scheme, g, true]);
  });

  test('a latched key\'s inverted stamp reads: page letters on ink, |Lc| >= 75', () => {
    for (const [, i] of SCHEMES) expect(Math.abs(apcaLc(T.page![i], T.ink![i]))).toBeGreaterThanOrEqual(75);
  });

  test('a latched key is key.on: ink and page by Day, the structural blue and chalk by Night, a small label\'s |Lc| >= 60', () => {
    expect(T['key.on']![0]).toBe(T.ink![0]);
    expect(T['key.on.ink']![0]).toBe(T.page![0]);
    expect(T['key.on']![1]).toBe(T['line.strong']![1]);
    expect(T['key.on.ink']![1]).toBe(T.ink![1]);
    for (const [scheme, i] of SCHEMES) expect([scheme, Math.abs(apcaLc(T['key.on.ink']![i], T['key.on']![i])) >= 60]).toEqual([scheme, true]);
  });

  test('moss is never mistaken for jade: OKLab distance >= 0.07 in both schemes', () => {
    for (const [scheme, i] of SCHEMES) expect([scheme, distance(T.moss![i], T['ore.jade']![i]) >= 0.07]).toEqual([scheme, true]);
  });

  test('the four ores are four minerals: pairwise OKLab distance >= 0.10 in both schemes', () => {
    const ores = ['ore.clay', 'ore.jade', 'ore.lapis', 'ore.slate'];
    for (const [scheme, i] of SCHEMES) {
      for (let a = 0; a < 4; a++) for (let b = a + 1; b < 4; b++) {
        expect([scheme, ores[a], ores[b], distance(T[ores[a]!]![i], T[ores[b]!]![i]) >= 0.1]).toEqual([scheme, ores[a], ores[b], true]);
      }
    }
  });

  test('the quiet mass is still four labs, and quieter than its peaks: a thinned ore lies >= 0.06 from every other, >= 0.15 from the floor and, as two ores must, >= 0.10 from the whole of itself', () => {
    const ores = ['ore.clay', 'ore.jade', 'ore.lapis', 'ore.slate'] as const;
    for (const [scheme, i] of SCHEMES) {
      const floor = floorOf(i === 1), thin = ores.map((o) => mixed(T[o]![i], floor, (i === 1 ? QUIET.dark : QUIET.light).pan));
      ores.forEach((o, a) => {
        expect([scheme, o, distance(thin[a]!, floor) >= 0.15, distance(thin[a]!, T[o]![i]) >= 0.1]).toEqual([scheme, o, true, true]);
        for (let b = a + 1; b < 4; b++) expect([scheme, o, ores[b], distance(thin[a]!, thin[b]!) >= 0.06]).toEqual([scheme, o, ores[b], true]);
      });
    }
  });

  test('what a filter holds back is quieter than what is kept', () => {
    for (const [scheme, Q] of [['Day', QUIET.light], ['Night', QUIET.dark]] as const) expect([scheme, Q.held < 0.6 * Q.pan]).toEqual([scheme, true]);
  });

  test('no ore doubles as chrome: each lies >= 0.05 from every ink', () => {
    for (const [scheme, i] of SCHEMES) {
      for (const o of ['ore.clay', 'ore.jade', 'ore.lapis', 'ore.slate']) {
        for (const k of ['ink', 'ink.soft', 'ink.mute', 'ink.faint']) expect([scheme, o, k, distance(T[o]![i], T[k]![i]) >= 0.05]).toEqual([scheme, o, k, true]);
      }
    }
  });

  test('Night\'s pyrite on a P3 canvas is luminous: past sRGB, at its own lightness and hue', () => {
    const [L, C, H] = oklchOf(T.kept![1]);
    for (const p3 of [KEPT_P3_DARK, P3_DARK.kept!]) {
      const [Lp, Cp, Hp] = oklchOfP3(p3);
      expect(Lp).toBeCloseTo(L, 2);
      expect(Math.abs(Hp - H)).toBeLessThan(2);
      expect(Cp).toBeGreaterThan(C * 1.1);
    }
    expect(P3_DARK.kept).toBe(KEPT_P3_DARK);
  });

  test('the cast colour is the ink by Day and a near-black plate edge by Night', () => {
    expect(T.shadow).toEqual([T.ink![0], '#040810']);
    expect(T['line.strong']![0]).toBe(T.ink![0]);
  });

  test('a lifted slab\'s offset is the sun\'s solid shadow by Day and a wireframe of blueprint line on the bath by Night', () => {
    for (const k of ['slab.fill', 'slab.edge']) expect([k, T[k]![0]]).toEqual([k, T.shadow![0]]);
    expect(T['slab.fill']![1]).toBe(T.page![1]);
    expect(T['slab.edge']![1]).toBe(T['line.strong']![1]);
    expect(Object.keys(T).filter((k) => k.startsWith('slab.')).sort()).toEqual(['slab.edge', 'slab.fill']);
    const lc = Math.abs(apcaLc(T['slab.edge']![1], T.page![1]));
    expect(lc >= 15 && lc <= 45).toBe(true);
  });

  test('a key\'s 2 px offset is the sun\'s shadow by Day and a solid deep cobalt edge by Night, between the bath and the key\'s own border', () => {
    expect(T['key.edge']![0]).toBe(T.shadow![0]);
    const [Lb] = oklchOf(T.page![1]), [Le, , He] = oklchOf(T['key.edge']![1]), [Ls, , Hs] = oklchOf(T['line.strong']![1]);
    expect(Le).toBeGreaterThan(Lb + 0.1);
    expect(Le).toBeLessThan(Ls - 0.1);
    expect(Math.abs(He - Hs)).toBeLessThan(4);
  });

  test('every lifted slab takes the one recipe, and no 4 px offset is written by hand', () => {
    const parts = read('parts.contract');
    const recipe = 'box-shadow="4px 4px 0 -1px var(--slab.fill), 4px 4px 0 0 var(--slab.edge)"';
    const styleNames = [...parts.matchAll(/^style (\w+)$/gm)].map((match) => match[1]!);
    const shared = styleNames.filter((name) => contractBlock(parts, new RegExp(`^style ${name}$`)).includes(recipe));
    expect(shared).toHaveLength(1);
    const slab = shared[0]!;
    expect(parts).toMatch(new RegExp(`class=${slab} [^\n]*border="1\\.5px solid var\\(--kept\\)"`));
    const app = read('app.contract');
    for (const id of ['tray', 'legend']) {
      const line = app.split('\n').find((l) => l.includes(`testId="${id}"`));
      expect(line).toContain(`class=${slab} `);
    }
    const slabs = new RegExp(`class=${slab}\\b`, 'g');
    expect(app.match(slabs)).toHaveLength(2);
    expect(parts.match(slabs)).toHaveLength(1);
    expect(parts).not.toContain('slab.edge.kept');
    for (const f of ['app.contract', 'parts.contract', 'reader.contract', 'xray.contract']) {
      expect([f, /4px 4px 0 var\(--shadow\)/.test(read(f))]).toEqual([f, false]);
    }
  });
});

function advances(file: string, chars: string): { upm: number; adv: number[] } {
  const buf = readFileSync(file), v = new DataView(buf.buffer, buf.byteOffset, buf.byteLength);
  const tables = new Map<string, number>();
  for (let i = 0, n = v.getUint16(4); i < n; i++) tables.set(buf.toString('latin1', 12 + 16 * i, 16 + 16 * i), v.getUint32(12 + 16 * i + 8));
  const upm = v.getUint16(tables.get('head')! + 18), metrics = v.getUint16(tables.get('hhea')! + 34), hmtx = tables.get('hmtx')!;
  const advance = (gid: number) => v.getUint16(hmtx + 4 * Math.min(gid, metrics - 1));
  const cmap = tables.get('cmap')!;
  let sub = -1;
  for (let i = 0, n = v.getUint16(cmap + 2); i < n; i++) {
    const at = cmap + 4 + 8 * i, platform = v.getUint16(at), encoding = v.getUint16(at + 2);
    if (platform === 3 && encoding === 1) sub = cmap + v.getUint32(at + 4);
  }
  expect(v.getUint16(sub)).toBe(4);
  const segs = v.getUint16(sub + 6) / 2, ends = sub + 14, starts = ends + 2 * segs + 2, deltas = starts + 2 * segs, offsets = deltas + 2 * segs;
  const glyph = (cp: number) => {
    for (let s = 0; s < segs; s++) {
      if (cp > v.getUint16(ends + 2 * s)) continue;
      const start = v.getUint16(starts + 2 * s);
      if (cp < start) return 0;
      const delta = v.getInt16(deltas + 2 * s), ro = v.getUint16(offsets + 2 * s);
      if (ro === 0) return (cp + delta) & 0xffff;
      const g = v.getUint16(offsets + 2 * s + ro + 2 * (cp - start));
      return g === 0 ? 0 : (g + delta) & 0xffff;
    }
    return 0;
  };
  return { upm, adv: [...chars].map((c) => { const g = glyph(c.codePointAt(0)!); return g === 0 ? 0 : advance(g); }) };
}

group('the four type roles', () => {
  const fonts = join(UI, 'assets', 'fonts');
  const app = read('app.contract');
  const declared = [...app.matchAll(/^\s+\d+(?: italic)? = "assets\/fonts\/([\w-]+\.ttf)"/gm)].map((m) => m[1]!);

  test('every face the app declares is bundled, and nothing is bundled that it does not declare', () => {
    const bundled = readdirSync(fonts).filter((f) => f.endsWith('.ttf')).sort();
    expect(bundled).toEqual([...new Set(declared)].sort());
    expect([...app.matchAll(/^font "([^"]+)"/gm)].map((m) => m[1]).sort()).toEqual(['Departure Mono', 'Martian Mono', 'Schibsted Grotesk', 'Syne']);
  });

  test('a tilde reads as a tilde: Syne\'s own `~` is a raised period, so its cut leaves U+007E out and the stack\'s next face draws it (R5-3)', () => {
    const ascii = [...Array(95)].map((_, i) => String.fromCharCode(32 + i)).filter((c) => c !== ' ' && c !== '~').join('');
    const syne = advances(join(fonts, 'Syne-Bold.ttf'), `~${ascii}`);
    expect(syne.adv[0]).toBe(0);
    expect(syne.adv.slice(1).filter((a) => a === 0).length).toBe(0);
    expect(advances(join(fonts, 'SchibstedGrotesk-Bold.ttf'), '~').adv[0]).toBeGreaterThan(0);
    const parts = read('parts.contract');
    expect(parts.slice(parts.indexOf('style Display'), parts.indexOf('style Display') + 200)).toContain('font-family="Syne, Schibsted Grotesk, sans-serif"');
  });

  test('each family carries its SIL Open Font License 1.1 beside it', () => {
    for (const family of ['Syne', 'SchibstedGrotesk', 'MartianMono', 'DepartureMono']) {
      const licence = readFileSync(join(fonts, `${family}-OFL.txt`), 'utf8');
      expect(licence).toContain('SIL OPEN FONT LICENSE Version 1.1');
      expect(licence).toContain('This Font Software is licensed under the SIL Open Font License, Version 1.1.');
    }
  });

  test('the retired faces are gone from every source', () => {
    const root = readdirSync(UI).filter((f) => /\.(contract|tamber|ts)$/.test(f) && !f.endsWith('.d.ts') && !f.endsWith('.test.contract'));
    const lib = readdirSync(join(UI, 'lib'), { recursive: true, encoding: 'utf8' })
      .filter((f) => f.endsWith('.ts')).map((f) => `lib/${f}`);
    const files = [...root, ...lib, 'README.md'];
    const retired = new RegExp(`${'News'}${'reader'}|${'Ioske'}${'ley'}`, 'i');
    for (const f of files) expect([f, retired.test(read(f))]).toEqual([f, false]);
  });

  test('the stamp classes set the face lib/type.ts counts: Departure Mono at STAMP_PX, tracked STAMP_TRACK, on a 12 px line, never resized', () => {
    const parts = read('parts.contract');
    for (const name of ['Stamp', 'Tag', 'Key']) {
      const style = parts.split(`\nstyle ${name}\n`)[1]!.split('\n\n')[0]!;
      expect([name, style.includes('font-family="Departure Mono, Martian Mono, monospace"')]).toEqual([name, true]);
      expect([name, style.includes(`font-size=${STAMP_PX}\n`), style.includes(`letter-spacing=${STAMP_TRACK}\n`), style.includes('line-height="12px"')]).toEqual([name, true, true, true]);
    }
    for (const f of ['app.contract', 'parts.contract', 'reader.contract', 'assay.contract']) expect([f, /class=(Stamp|Tag|Key)\b[^\n]*\bfont-size=(?!22 line-height="24px")/.test(read(f))]).toEqual([f, false]);
  });

  test('the metrics the data module lays text out by are the bundled cuts\' own advances', () => {
    for (const [weight, file] of [[400, 'SchibstedGrotesk-Regular.ttf'], [500, 'SchibstedGrotesk-Medium.ttf'], [600, 'SchibstedGrotesk-SemiBold.ttf']] as const) {
      const { upm, adv } = advances(join(fonts, file), CHARS);
      expect(upm).toBe(SANS_UNITS);
      expect(SANS_ADVANCE[weight]).toEqual(adv);
    }
    const stamp = advances(join(fonts, 'DepartureMono-Regular.ttf'), CHARS);
    expect(stamp.upm).toBe(STAMP_UNITS);
    expect(new Set(stamp.adv)).toEqual(new Set([STAMP_ADVANCE]));
    expect(STAMP_UNITS % STAMP_PX).toBe(0);
    expect(STAMP_ADVANCE % (STAMP_UNITS / STAMP_PX)).toBe(0);
    expect(stampWidth('LOUPE')).toBe(5 * 7);
    for (const file of ['MartianMono-Regular.ttf', 'MartianMono-Medium.ttf', 'MartianMono-SemiBold.ttf']) {
      const mono = advances(join(fonts, file), `${CHARS.slice(0, 95)}◆▾▴▸⑂`);
      expect(new Set(mono.adv.filter((a) => a > 0))).toEqual(new Set([MONO_EM * mono.upm]));
      expect(mono.adv.slice(-5).every((a) => a > 0)).toBe(true);
    }
  });
});

group('the mark', () => {
  test('the favicon is the adaptive pan, the manifest\'s first icon, so the page links it: the 16 px snap under 24 px, the master\'s three riffles at 24 and up', () => {
    const manifest = JSON.parse(read('app.json'));
    expect(manifest.icons[0]).toEqual({ src: 'assets/brand/favicon.svg', sizes: 'any', type: 'image/svg+xml' });
    const svg = read('assets/brand/favicon.svg');
    // One file, two drawings, switched by the width it is drawn at (Exact links one icon for every size).
    expect(svg).toContain('viewBox="0 0 64 64" width="16" height="16"');
    expect(svg).toContain('.master { display: none; }');
    expect(svg).toContain('@media (min-width: 24px) { .snap { display: none; } .master { display: inline; } }');
    const snap = svg.slice(svg.indexOf('<g class="snap" transform="scale(4)">'), svg.indexOf('<g class="master">'));
    for (const d of ['M14 8A6 6 0 1 1 8 2', 'M10.5 9A3.5 3.5 0 1 1 7 5.5']) expect(snap).toContain(`d="${d}"`);
    expect(snap).toContain('cx="7" cy="9" r="2"');
    const master = svg.slice(svg.indexOf('<g class="master">')), mark = read('assets/brand/siftd-mark.svg');
    for (const m of mark.matchAll(/<(path|circle) class="(?:arc|fleck)"[^>]*\/>/g)) expect(master).toContain(m[0]);
    expect(svg).toContain('@media (prefers-color-scheme: dark)');
    const T = tokens();
    for (const hex of [T.ink![0], T.ink![1], T.kept![0], T.kept![1]]) expect(svg).toContain(hex);
    expect(manifest.background_color).toBe(T.page![0]);
    expect(manifest.background_color_dark).toBe(T.page![1]);
  });

  test('the master and the header draw one geometry: three riffles and the fleck', () => {
    const master = read('assets/brand/siftd-mark.svg'), parts = read('parts.contract');
    for (const d of ['M54 32A24 24 0 1 1 32 8', 'M44 35A16 16 0 1 1 28 19', 'M34 38A8.5 8.5 0 1 1 25.5 29.5']) {
      expect(master).toContain(`d="${d}"`);
      expect(parts).toContain(`d="${d}"`);
    }
    expect(master).toContain('cx="24" cy="40" r="6.2"');
    expect(parts).toContain('circle cx=24 cy=40 r=6.2');
  });
});

group('the stamp is ASCII', () => {
  const SKIP: string[] = [];
  test('no `Stamp` text, in any contract, has a character the stamp face lacks', () => {
    const bad: string[] = [];
    for (const file of readdirSync(UI).filter((f) => f.endsWith('.contract') && !f.endsWith('.test.contract') && !SKIP.includes(f))) {
      const lines = read(file).split('\n').map((line) => line.trimStart().startsWith('//') ? '' : line);
      const indent = (l: string) => l.length - l.trimStart().length;
      lines.forEach((line, i) => {
        if (!/class=Stamp\b/.test(line)) return;
        const span = [i];
        for (let j = i + 1; j < lines.length && (lines[j]!.trim() === '' || indent(lines[j]!) > indent(line)); j++) span.push(j);
        for (const k of span) {
          for (const lit of lines[k]!.matchAll(/"([^"\n]*)"|`([^`\n]*)`/g)) {
            const text = (lit[1] ?? lit[2] ?? '').replace(/\$\{[^}]*\}/g, '');
            for (const c of text) if (!/^[\x20-\x7e]$/.test(c)) bad.push(`${file}:${k + 1} ${JSON.stringify(c)}`);
          }
        }
      });
    }
    expect(bad).toEqual([]);
  });
  test("the atlas's contours: ordinary lines Lc 25 or more against page, index lines Lc 55 or more", () => {
    const { CONTOUR } = require('../lib/atlas/draw') as typeof import('../lib/atlas/draw');
    const T = tokens();
    const lc = (k: string, scheme: number) => Math.abs(apcaLc(T[k]![scheme], T.page![scheme]));
    expect(lc(CONTOUR.day.tokens[1], 0)).toBeGreaterThanOrEqual(25);
    expect(lc(CONTOUR.day.tokens[0], 0)).toBeGreaterThanOrEqual(25);
    expect(lc(CONTOUR.day.tokens[4], 0)).toBeGreaterThanOrEqual(55);
    expect(lc(CONTOUR.day.tokens[5], 0)).toBeGreaterThanOrEqual(55);
    expect(lc(CONTOUR.night.tokens[3], 1)).toBeGreaterThanOrEqual(55);
    expect(CONTOUR.night.tokens[0]).toBe('ink.faint');
    expect(lc(CONTOUR.night.tokens[0], 1)).toBeGreaterThanOrEqual(15);
    // The ground lies under the kept: no contour is as loud as the ink.
    for (const K of [CONTOUR.day, CONTOUR.night]) expect(K.tokens as readonly string[]).not.toContain('ink');
  });

  test('a place\'s name reads over what is left of the contours under it, |Lc| >= 60, and they are still to be seen there', () => {
    const { CONTOUR, UNDER_NAME } = require('../lib/atlas/draw') as typeof import('../lib/atlas/draw');
    for (const [scheme, table, K, left] of [['Day', LIGHT, CONTOUR.day, UNDER_NAME.light], ['Night', DARK, CONTOUR.night, UNDER_NAME.dark]] as const) for (const token of K.tokens) {
      const under = mixed(table[token], table.page, left);
      expect([scheme, token, distance(under, table.page) >= 0.02]).toEqual([scheme, token, true]);
      expect([scheme, token, Math.abs(apcaLc(table['ink.soft'], under)) >= 60]).toEqual([scheme, token, true]);
    }
  });
});
