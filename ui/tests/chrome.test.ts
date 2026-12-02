// The chrome's proofs (ui/README.md "Identity", "The chrome"): every pressable thing in the bar,
// the stage's head, the bays, the tray and the ribbon is a boxed key that travels and drops its
// travel under reduced motion; the chrome never wears a lab's ore and keeps no rounded platform
// controls or system symbols; the pixel glyphs sit on the stamp face's grid; the pairs the chrome adds
// read (APCA); and the bar's count keeps the room of the most it can be. Read from the contracts,
// app.tamber and the font files.
import { describe as group, expect, test } from 'bun:test';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { contractBlock } from './fixtures';
import { group as groupCount } from '../lib/format';
import { BAR, BAR_NARROW } from '../lib/table';

const UI = join(import.meta.dir, '..');
const read = (p: string) => readFileSync(join(UI, p), 'utf8');
const app = read('app.contract'), parts = read('parts.contract');

/** A component's whole block, from its `component` line to the next top-level declaration. */
function block(src: string, name: string): string {
  const at = src.indexOf(`\ncomponent ${name}\n`);
  if (at < 0) throw new Error(`no component ${name}`);
  const rest = src.slice(at + 1);
  const end = rest.slice(1).search(/\n(component|style|fn|keyframes|use|font|sound|routes) /);
  return end < 0 ? rest : rest.slice(0, end + 1);
}

/** app.tamber's tokens: name to [Day, Night]. */
function tokens(): Record<string, [string, string]> {
  const out: Record<string, [string, string]> = {};
  for (const m of read('app.tamber').matchAll(/^\s*([\w.]+) = light-dark\((#[0-9a-f]{6}), (#[0-9a-f]{6})\)/gm)) out[m[1]!] = [m[2]!, m[3]!];
  return out;
}

// APCA 0.0.98G-4g, as tests/identity.test.ts has it (that file's tests would run twice if it were imported).
const sRGBtoY = (hex: string) => {
  const [r, g, b] = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255) as [number, number, number];
  return 0.2126729 * r ** 2.4 + 0.7151522 * g ** 2.4 + 0.072175 * b ** 2.4;
};
function apcaLc(text: string, background: string): number {
  const clamp = (y: number) => (y > 0.022 ? y : y + (0.022 - y) ** 1.414);
  const t = clamp(sRGBtoY(text)), b = clamp(sRGBtoY(background));
  if (Math.abs(b - t) < 0.0005) return 0;
  if (b > t) { const s = (b ** 0.56 - t ** 0.57) * 1.14; return s < 0.1 ? 0 : (s - 0.027) * 100; }
  const s = (b ** 0.65 - t ** 0.62) * 1.14;
  return s > -0.1 ? 0 : (s + 0.027) * 100;
}

const KEYS = ['KeyButton', 'KeySwitch', 'KeyPick', 'KeyOpen', 'KeyLink'];
// Keys whose press starts a heavy redraw keep no pointer state (a pointer edge that sets state delayed the lift's
// list redraw by about 10 ms at 20,000): their press is `:active`'s scale, and only a latch moves them.
const HEAVY = ['KeyGlyph', 'KeyGlyphSwitch', 'KeyAim', 'HopperKey'];

group('the boxed keys', () => {
  test('every key is the Key style, travels down its shadow from the pointer, and drops the travel (never the state) under reduced motion', () => {
    for (const name of KEYS) {
      const b = block(name === 'HopperKey' ? app : parts, name);
      expect([name, /class=Key\b/.test(b)]).toEqual([name, true]);
      expect([name, b.includes('pointerdown=sink pointerup=rise hover=leave')]).toEqual([name, true]);
      expect([name, /translate=\(down[^)]*\? "2px 2px" : "0px 0px"\)/.test(b)]).toEqual([name, true]);
      expect([name, /box-shadow=\(down[^)]*\? "0px 0px 0 var\(--key\.edge\)" : "2px 2px 0 var\(--key\.edge\)"\)/.test(b)]).toEqual([name, true]);
      expect([name, b.includes('transition=(still ? "none" : "translate 70ms')]).toEqual([name, true]);
    }
  });

  test('a heavy-path key is the KeyHeavy box, presses with the host\'s :active scale, and holds no pointer state', () => {
    for (const name of HEAVY) {
      const b = block(name === 'HopperKey' ? app : parts, name);
      expect([name, /class=KeyHeavy\b/.test(b)]).toEqual([name, true]);
      expect([name, b.includes('pointerdown=') || b.includes('state down')]).toEqual([name, false]);
    }
    expect(parts).toMatch(/style KeyHeavy[\s\S]*?:active\n    -exact-press-scale=0\.92/);
    for (const name of ['KeyGlyphSwitch']) expect(block(parts, name)).toContain('translate=(on ? "2px 2px" : "0px 0px")');
  });

  test('a key is at least 24 by 24, and a key that is only a glyph is exactly 24 square', () => {
    const style = parts.slice(parts.indexOf('style Key\n'), parts.indexOf('\n\n', parts.indexOf('style Key\n')));
    expect(style).toContain('height=24');
    expect(style).toContain('min-width=24');
    for (const name of ['KeyGlyph', 'KeyGlyphSwitch', 'KeyAim']) expect([name, block(parts, name).includes('width=24 padding=0')]).toEqual([name, true]);
    // The hopper's key is taller (a stamp over its count) and as wide as its count needs (K1): `21,094` is six figures
    // of 7.8 px in Martian Mono 12, wider than the 44 px it had.
    expect(block(app, 'HopperKey')).toMatch(/width=hopperKeyW\(total\) height=\(tall \? 38 : 34\)/);
  });

  test('the well\'s placeholder is never cut mid-word (K2): whole examples from the left, as many as fit with 12 px of air', () => {
    expect(block(app, 'Well')).toContain('placeholder=wellHint(fieldW) resize=fieldFit');
    const fn = app.slice(app.indexOf('fn wellHint'), app.indexOf('component Well'));
    expect(fn).toContain('["a word", "in:name", "via:service", "by:lab", "#label", "7d", "$>5"].slice(0, n).join(", ")');
    expect(fn).toContain('.filter(h => w <= 0 or monoW(h, 14) + 12 <= w)');
    expect(fn).not.toContain('…');
    // The rule, at the field's widths measured at 1440 and 1280 (Martian Mono 14: 9.1 px a letter).
    const EX = ['a word', 'in:name', 'via:service', 'by:lab', '#label', '7d', '$>5'];
    const hint = (w: number) => [7, 6, 5, 4, 3, 2, 1].map((n) => EX.slice(0, n).join(', ')).find((h) => Math.ceil(h.length * 0.65 * 14) + 12 <= w) ?? '';
    expect(hint(1200)).toBe(EX.join(', '));
    expect(hint(486)).toBe('a word, in:name, via:service, by:lab, #label, 7d');
  });

  test('the hopper\'s count fits its key at any count, and its column holds the key (K1): 21,094 and 1,000,000', async () => {
    const { hopperKeyW, hopperOf, HOPPER } = await import('../lib/table');
    // The contract's rule and the table's are one rule.
    expect(app).toContain('fn hopperKeyW(total: number): number = max(44, monoW(grouped(total), 12) + 9)');
    expect(block(app, 'MeshRibbon')).toContain('column flex="none" width=max(56, hopperKeyW(total) + 12)');
    expect(app).toContain('width=geo.hopper box-sizing="border-box" align-items="center"');
    // The figure as the key shows it (parts.contract `grouped`), 0.65 em a figure at 12 px, inside two 1.5 px borders.
    const shown = (n: number) => (n < 10_000 || n >= 1_000_000 ? `${n}` : n.toLocaleString('en-US'));
    for (const n of [590, 9_999, 20_000, 21_094, 999_999, 1_000_000]) {
      const figure = shown(n).length * 0.65 * 12;
      expect([n, hopperKeyW(n) - 3 - figure >= 6]).toEqual([n, true]);
      // The column holds the key and its 2 px shadow with room at both sides.
      expect([n, hopperOf(n) - hopperKeyW(n) >= 12]).toEqual([n, true]);
    }
    // Under 10,000 nothing moves: the key 44 and the hopper 56, as before.
    expect([hopperKeyW(590), hopperOf(590), hopperKeyW(9_999), hopperOf(9_999)]).toEqual([44, HOPPER, 44, HOPPER]);
    expect([hopperKeyW(21_094), hopperOf(21_094), hopperKeyW(1_000_000), hopperOf(1_000_000)]).toEqual([56, 68, 64, 76]);
  });

  test('each pressable in the chrome is one of the keys, so none is a flat stamp or a rounded platform button', () => {
    expect(app).not.toContain('buttonStyle="bordered"');
    expect(app).not.toContain('image "symbol:');
    // The arrangement, the faces, the bays' turn and lift, the hints, the tray, the ribbon and the help, by their testIds.
    for (const tid of ['tid="arrange-when"', 'tid="arrange-plate"', 'tid="arrange-ws"', 'tid="arrange-via"', 'tid="arrange-by"', 'tid="face-pan"', 'tid="face-assay"',
      'tid=`mesh-${m.n}-flip`', 'tid=`mesh-${m.n}-lift`', 'tid=`mesh-${m.n}-look`', 'tid=`hint-${h.token}`', 'tid="tray-flip"', 'tid="tray-shut"', 'tid="help"', 'tid="sound"', 'tid="legend-shut"', 'tid="retry"'])
      expect([tid, app.includes(tid)]).toEqual([tid, true]);
  });

  test('a turn-over key is latched while its mesh is turned over, on the stage, the ribbon and the strip', () => {
    const uses = [...app.matchAll(/KeyGlyphSwitch\(glyph="turn"[^\n]*/g)].map((m) => m[0]);
    expect(uses.length).toBe(2);
    for (const u of uses) expect(u).toContain('on=m.key.startsWith("-")');
    expect(block(app, 'MeshRibbon')).toContain('MeshChip(');
    expect(app.match(/MeshChip\(m=m/g)?.length).toBe(2);
  });

  test('the hopper sits flush and out of the Tab order until there is a mesh to lift', () => {
    const b = block(app, 'HopperKey');
    expect(b).toContain('disabled=(not live)');
    expect(b).toContain('translate=(not live ? "2px 2px" : "0px 0px")');
    expect(app.match(/HopperKey\([^\n]*live=\(stack != ""\)/g)?.length).toBe(2);
  });
});

group('the director\'s rulings', () => {
  test('the pan, the assay and (wide) the atlas are latched faces in the bar, beside the wordmark, on every route; the stage\'s head has none', () => {
    const bar = contractBlock(app, /^\s*header appearance="none"/);
    expect(bar).toContain('KeyLink(label="pan", href=(path("home") + query), tid="face-pan", current=(not weighing and not carding and not lost and not mapping and not fromAtlas)');
    expect(bar).toContain('KeyLink(label="assay", href=(path("assay") + query), tid="face-assay", current=(weighing or carding)');
    // The atlas is wide only, and latched in a conversation opened from it.
    expect(bar).toMatch(/if wide\n\s+KeyLink\(label="atlas", href=\(path\("atlas"\) \+ query\), tid="face-atlas", current=\(mapping or fromAtlas\)/);
    // Once, in the bar (which every route draws), and nowhere else.
    expect(app.match(/tid="face-pan"/g)?.length).toBe(1);
    expect(app.match(/tid="face-atlas"/g)?.length).toBe(1);
    expect(block(app, 'PanTally')).not.toContain('KeyLink');
    expect(block(app, 'PanHead')).not.toContain('KeyLink');
    // From a conversation the pan is Escape's way back: the row that was open is selected.
    const follow = app.slice(app.indexOf('  action follow(url: string)'), app.indexOf('  action openSelected'));
    expect(follow).toMatch(/if reading\n\s+sel = sieve\.openAt/);
  });

  test('a caption beside keys is never in the keys\' stamp: the strata bank has none, and via, by, or and the bar\'s hint are telemetry', () => {
    expect(block(app, 'PanHead')).not.toContain('text "strata"');
    expect(block(app, 'PanHead')).toContain('role="group" aria-label="Arrange the field" title="Strata: arrange the field"');
    expect(block(app, 'ShareLine')).toContain('text label class=Meta');
    expect(block(app, 'Hints')).toContain('text "or" class=Meta');
    expect(block(app, 'TrayFront')).toContain('text "held by" class=Stamp color="ink.soft"');
    expect(block(app, 'TrayFront')).toContain('text of class=Meta color="ink.soft"');
    expect(block(app, 'TrayFront')).not.toContain('kept.ink');
    const hint = contractBlock(block(app, 'Well'), /^\s*if wide and /);
    expect(hint).toContain('KeyName(');
    expect(hint).not.toContain('class=Stamp');
  });

  test('a latched key wears key.on, never a chalk-white slab at Night', () => {
    const style = parts.slice(parts.indexOf('style Key\n'), parts.indexOf('\n\n', parts.indexOf('style Key\n')));
    expect(style).toContain('background-color="key.on"');
    expect(style).toContain('color="key.on.ink"');
    expect(block(parts, 'KeyLink')).toContain('background-color=(current ? "key.on" : "raised") color=(current ? "key.on.ink" : "ink.soft")');
  });

  test('nothing a person reads to act depends on the stamp\'s size: keys are 24 high, a stamp face sits in padding, never a fixed line', () => {
    // A key's face grows with its stamp inside a 24 px box (the hopper's 34 to 38); a nameplate is sized by padding.
    expect(app).not.toMatch(/class=(Stamp|Tag)[^\n]*\bheight=\d/);
    expect(parts).not.toMatch(/class=(Stamp|Tag)[^\n]*\bheight=\d/);
    // The plate and its keys end above BAY_TOP with room for a 12 px stamp line.
    expect(app).toContain('column padding="4px 14px 0 5px" gap=4 align-items="stretch"');
  });

  test('the bar groups five- and six-digit counts, as does the data formatter', () => {
    expect(parts).toContain('fn grouped(n: number): string = n < 10000 ? `${n}` : n < 1000000 ? `${floor(n / 1000)},${n % 1000 < 10 ? "00" : n % 1000 < 100 ? "0" : ""}${n % 1000}` : `${n}`');
    expect(parts).toContain('fn plural(n: number, one: string, many: string): string = `${grouped(n)} ');
    for (const at of ['text `of ${grouped(sieve.total)}`', 'text grouped(total) class=Fact', 'text grouped(s.count) class=Fact', 'text grouped(m.held)']) expect(app).toContain(at);
    expect(app).not.toMatch(/text `\$\{(total|s\.count|m\.held|sieve\.kept)\}`/);
    expect([9999, 10000, 21094, 999999].map(groupCount)).toEqual(['9999', '10,000', '21,094', '999,999']);
  });

  test('the well\'s rim and its hint tell the same truth: both read `typing`, which the field\'s own focus and blur set', () => {
    const well = block(app, 'Well');
    expect(well).toContain('border=(typing ? "1.5px solid var(--kept.ink)" : "1.5px solid var(--line.strong)")');
    expect(well).toMatch(/if not typing\n\s+text "press"/);
    expect(well).toContain('focus=began blur=ended autofocus=(not reading)');
    expect(app).toMatch(/action began\n\s+typing = true/);
    expect(app).toMatch(/action ended\n\s+typing = false/);
  });

  test('an empty ribbon shows the slot\'s dashed wire and says no mesh is standing', () => {
    const r = block(app, 'MeshRibbon');
    expect(r).toContain('if meshes.filter(x => not x.slot or x.key != "").length == 0');
    expect(r).toContain('border-left="1.5px dashed var(--ink.faint)"');
    expect(r).toContain('text "no mesh standing" class=Stamp color="ink.soft"');
  });
});

group('the chrome\'s material', () => {
  test('no ore is chrome: a lab\'s colour comes from the data (r.ore, s.ore, lens.ore), never a literal in the chrome', () => {
    for (const [name, src] of [['app.contract', app], ['parts.contract', parts]] as const) expect([name, /"ore\.(clay|jade|lapis|slate)"/.test(src)]).toEqual([name, false]);
  });

  test('the glyphs are whole pixels on the stamp face\'s grid: an 8 by 8 box (a capital\'s height), integers only, one design pixel a CSS pixel', () => {
    const g = block(parts, 'Glyph');
    expect(g).toContain('svg width=8 height=8 viewBox="0 0 8 8"');
    for (const m of g.matchAll(/rect x=(\S+) y=(\S+) width=(\S+) height=(\S+)/g)) for (const v of m.slice(1)) expect(Number.isInteger(Number(v))).toBe(true);
    for (const m of g.matchAll(/path d="([^"]+)"/g)) {
      expect(m[1]).toMatch(/^[MhvHVz0-9 ]+$/);
      for (const n of m[1]!.match(/\d+(\.\d+)?/g)!) expect(Number.isInteger(Number(n))).toBe(true);
    }
  });

  test('a nameplate is a riveted plate, pyrite while its tray is out; a draft\'s is dashed and has no rivets yet; the tray\'s front is under a pyrite rule', () => {
    expect(block(parts, 'Rivets').match(/width=2 height=2/g)?.length).toBe(4);
    expect(app).toContain('Rivets(tone=(tray == m.key ? "kept" : "ink.faint"))');
    expect(app).toContain('border="1.5px dashed var(--kept.ink)" border-radius=2 aria-label="Add a mesh" testId="slot-plate"');
    // Not boxed (a box beside keys reads as one more key): a 3 px pyrite rule says it is the open one.
    expect(block(app, 'TrayFront')).toContain('box-shadow="inset 3px 0 0 var(--kept)"');
    expect(block(app, 'TrayFront')).not.toContain('Rivets(');
  });

  test('the pairs the chrome adds read: stamps on a recess and on pyrite, the die\'s letters, and the open plate', () => {
    const T = tokens();
    for (const i of [0, 1]) {
      // A stamp a person must read on `sunk` (the well's hints, the flush hopper) is ink.soft (direction.md rulings).
      expect(Math.abs(apcaLc(T['ink.soft']![i], T.sunk![i]))).toBeGreaterThanOrEqual(60);
      // The die: key.on.ink letters on key.on at rest (page on ink by Day, chalk on the structural blue by
      // Night), page letters on kept.ink while a draft is live.
      expect(Math.abs(apcaLc(T['key.on.ink']![i], T['key.on']![i]))).toBeGreaterThanOrEqual(i === 0 ? 75 : 60);
      expect(Math.abs(apcaLc(T.page![i], T['kept.ink']![i]))).toBeGreaterThanOrEqual(60);
      // The open plate and the picked hint: kept.ink stamps and ink values on kept.wash.
      expect(Math.abs(apcaLc(T['kept.ink']![i], T['kept.wash']![i]))).toBeGreaterThanOrEqual(60);
      expect(Math.abs(apcaLc(T.ink![i], T['kept.wash']![i]))).toBeGreaterThanOrEqual(75);
      // The bar's count: kept, a large numeral, on page.
      expect(Math.abs(apcaLc(T.kept![i], T.page![i]))).toBeGreaterThanOrEqual(45);
    }
    // A stamp on sunk in the chrome is never ink.mute (Lc 58 by Day).
    expect(Math.abs(apcaLc(T['ink.mute']![0], T.sunk![0]))).toBeLessThan(60);
    const well = block(app, 'Well');
    expect(well).toContain('testId="field"');
    expect(well).not.toContain('"ink.mute"');
  });
});

group('the list\'s edges', () => {
  test('"N more" is read to act, so it is ink.soft wherever the list ends (wide, the rail, a phone)', () => {
    const more = [...app.matchAll(/button press=more[^\n]*testId="more"/g)].map((m) => m[0]);
    expect(more.length).toBe(3);
    for (const m of more) expect(m).toContain('class=Stamp color="ink.soft"');
  });

  test('"Nothing got through." is the empty pan beside Syne wherever the list is empty, one construction', () => {
    const nothing = [...app.matchAll(/testId="nothing"\n(?:[^\n]*\n){4}/g)].map((m) => m[0].replace(/^ +/gm, ''));
    expect(nothing.length).toBe(3);
    expect(new Set(nothing).size).toBe(1);
    expect(nothing[0]).toContain('PanMark(size=32, state="empty")');
    expect(nothing[0]).toContain('text "Nothing got through." class=Display');
  });

  test('the pan\'s head takes only what it uses (the faces are the bar\'s)', () => {
    expect(block(app, 'PanHead')).not.toMatch(/panHref|assayHref/);
    expect(app).not.toMatch(/PanHead\([^\n]*Href=/);
  });
});

group('the bar', () => {
  test('below 900 px the bar is two rows, so the well keeps its room: the mark, the faces, help and the count; then the well at full width', () => {
    const bar = contractBlock(app, /^\s*header appearance="none"/);
    // Its heights are the ones lib/table.ts lays the table under.
    const header = bar.split('\n', 1)[0];
    expect(header).toContain(`height=(wide ? ${BAR} : ${BAR_NARROW})`);
    expect(header).toContain('flex-direction=(wide ? "row" : "column")');
    // One well, written once (a component), in the row on a wide window and as the second row on a narrow one.
    const wells = [...bar.matchAll(/Well\(([^\n]*)\)/g)].map((m) => m[1]!);
    expect(wells.length).toBe(2);
    expect(wells[0]).toContain('wide=true');
    expect(wells[1]).toContain('wide=false');
    // The wordmark, the faces, help and the count stand in the first row on every window.
    const second = bar.indexOf('if not wide\n          Well(');
    for (const tid of ['testId="wordmark"', 'tid="face-pan"', 'tid="face-assay"', 'tid="help"', 'testId="kept"']) expect([tid, bar.indexOf(tid) > 0 && bar.indexOf(tid) < second]).toEqual([tid, true]);
    expect(bar).toContain('text "siftd" class=Display font-size=(wide ? 21 : 19)');
    // The help card opens under the bar, whichever it is.
    expect(block(app, 'Legend')).toContain(`top=(wide ? ${BAR + 6} : ${BAR_NARROW + 6})`);
  });

  test('the count keeps the room of the most it can be: Syne\'s tabular figures, kerning off, less 0.03 em tracking', () => {
    // Syne's own figures are proportional (a 1 is 0.39 em, a 0 0.738) and some pairs kern; its `tnum` figures
    // share one advance, read here from its GSUB and hmtx, so the room is digits x (advance - 0.03 em).
    const font = readFileSync(join(UI, 'assets', 'fonts', 'Syne-Bold.ttf'));
    const tabular = figureAdvances(font, 'tnum');
    expect(new Set(tabular).size).toBe(1);
    const em = tabular[0]! - 0.03;
    // Above 9,999 the figure is grouped: each comma (kerning off, tracked) adds its own advance.
    const comma = figureAdvances(font, 'tnum', ',')[0]! - 0.03;
    const count = app.slice(app.indexOf('text grouped(sieve.kept) class=Display'), app.indexOf('testId="kept"'));
    expect(count).toContain(`font-feature-settings="'kern' 0"`);
    expect(count).toContain('font-variant-numeric="tabular-nums"');
    expect(count).toContain('letter-spacing="-0.03em"');
    expect(count).toContain('font-size=(wide ? 26 : 21)');
    expect(count).toContain(`min-width=(\`\${sieve.total}\`.length * (wide ? ${+(26 * em).toFixed(2)} : ${+(21 * em).toFixed(2)}) + (sieve.total > 9999 ? floor((\`\${sieve.total}\`.length - 1) / 3) * (wide ? ${+(26 * comma).toFixed(2)} : ${+(21 * comma).toFixed(2)}) : 0))`);
  });

  test('the die is a latched key\'s ground at rest (never chalk-white at Night) and pyrite while a draft is live; a strike drives it 1 px and restarts on the next', () => {
    expect(app).toContain('background-color=(draft != "" ? "kept.ink" : "key.on") color=(draft != "" ? "page" : "key.on.ink") testId="die"');
    const T = tokens();
    expect(T['key.on']![0]).toBe(T.ink![0]);
    expect(T['key.on.ink']![0]).toBe(T.page![0]);
    expect(T['key.on']![1]).not.toBe(T.ink![1]);
    expect(app).toContain('animation=(still or strikes == 0 ? "none" : `${strikes % 2 == 0 ? "strike" : "strikeAgain"} 170ms');
    for (const k of ['strike', 'strikeAgain']) expect(app).toMatch(new RegExp(`keyframes ${k}\\n  35% translate="1px 1px" background-color="kept"`));
    for (const k of ['cool', 'coolAgain']) expect(app).toMatch(new RegExp(`keyframes ${k}\\n  from border-color="kept" background-color="kept.wash"`));
    // Standing and turning over strike; nothing waits for it (the stack is set in the same action).
    const stand = app.slice(app.indexOf('  action stand(written: string)'), app.indexOf('  action strike(key: string)'));
    expect(stand.match(/strike\(token\)\n\s+setStack/g)?.length).toBe(2);
    expect(app).toMatch(/strike\(key\.startsWith\("-"\) \? key\.slice\(1\) : `-\$\{key\}`\)\n\s+setStack/);
    // No timer ends a strike: a state change in the middle of a flight splits the field's step (and the
    // journeys' clock jump past MAX_DT) and the grains land late. The cooling is CSS alone; `struck` is let
    // go only when the bays unmount, so a plate mounted again does not cool twice.
    expect(app).not.toMatch(/task \w+ when struck/);
    const follow = app.slice(app.indexOf('  action follow(url: string)'), app.indexOf('  action openSelected'));
    expect(follow).toContain('struck = ""');
  });
});

/**
 * The advances of the figures 0 to 9, in em, from a TrueType font's cmap (format 4) and hmtx; with
 * `feature`, after that feature's single substitutions in GSUB (`tnum`: the tabular figures).
 */
function figureAdvances(buf: Buffer, feature = '', chars = '0123456789'): number[] {
  const v = new DataView(buf.buffer, buf.byteOffset, buf.byteLength);
  const u16 = (at: number) => v.getUint16(at);
  const tables = new Map<string, number>();
  for (let i = 0, n = u16(4); i < n; i++) tables.set(buf.toString('latin1', 12 + 16 * i, 16 + 16 * i), v.getUint32(12 + 16 * i + 8));
  const head = tables.get('head')!, hhea = tables.get('hhea')!, hmtx = tables.get('hmtx')!, cmap = tables.get('cmap')!;
  const upm = u16(head + 18), metrics = u16(hhea + 34);
  let sub = -1;
  for (let i = 0, n = u16(cmap + 2); i < n && sub < 0; i++) { const at = cmap + v.getUint32(cmap + 4 + 8 * i + 4); if (u16(at) === 4) sub = at; }
  const segs = u16(sub + 6) / 2, ends = sub + 14, starts = ends + 2 * segs + 2, deltas = starts + 2 * segs, offsets = deltas + 2 * segs;
  const glyph = (cp: number) => {
    for (let s = 0; s < segs; s++) {
      if (u16(ends + 2 * s) < cp) continue;
      const start = u16(starts + 2 * s), delta = v.getInt16(deltas + 2 * s), ro = u16(offsets + 2 * s);
      if (cp < start) return 0;
      if (ro === 0) return (cp + delta) & 0xffff;
      const g = u16(offsets + 2 * s + ro + 2 * (cp - start));
      return g === 0 ? 0 : (g + delta) & 0xffff;
    }
    return 0;
  };
  // GSUB: the feature's lookups, each a single substitution (type 1) over a coverage table.
  const substitute = (g: number) => {
    const gsub = tables.get('GSUB');
    if (feature === '' || gsub === undefined) return g;
    const features = gsub + u16(gsub + 6), lookups = gsub + u16(gsub + 8);
    for (let f = 0, nf = u16(features); f < nf; f++) {
      if (buf.toString('latin1', features + 2 + 6 * f, features + 6 + 6 * f) !== feature) continue;
      const table = features + u16(features + 6 + 6 * f);
      for (let l = 0, nl = u16(table + 2); l < nl; l++) {
        const lookup = lookups + u16(lookups + 2 + 2 * u16(table + 4 + 2 * l));
        if (u16(lookup) !== 1) continue;
        for (let s = 0, ns = u16(lookup + 4); s < ns; s++) {
          const st = lookup + u16(lookup + 6 + 2 * s), cov = st + u16(st + 2);
          let index = -1;
          if (u16(cov) === 1) { for (let i = 0, n = u16(cov + 2); i < n; i++) if (u16(cov + 4 + 2 * i) === g) index = i; }
          else for (let r = 0, n = u16(cov + 2); r < n; r++) { const at = cov + 4 + 6 * r; if (g >= u16(at) && g <= u16(at + 2)) index = u16(at + 4) + g - u16(at); }
          if (index < 0) continue;
          return u16(st) === 1 ? (g + v.getInt16(st + 4)) & 0xffff : u16(st + 6 + 2 * index);
        }
      }
    }
    return g;
  };
  return [...chars].map((c) => { const g = substitute(glyph(c.codePointAt(0)!)); return u16(hmtx + 4 * Math.min(g, metrics - 1)) / upm; });
}
