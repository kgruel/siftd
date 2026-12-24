import { describe as group, expect, test } from 'bun:test';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { contractBlock, drawnWhen } from './fixtures';
import { group as groupCount } from '../lib/format';
import { NAMING } from '../lib/filter';
import { BAR, BAR_NARROW, LIST_HEAD, RAIL_MAX, RAIL_WIDE, railWidth } from '../lib/table';

const UI = join(import.meta.dir, '..');
const read = (p: string) => readFileSync(join(UI, p), 'utf8');
const app = read('app.contract'), parts = read('parts.contract');

function block(src: string, name: string): string {
  const at = src.indexOf(`\ncomponent ${name}\n`);
  if (at < 0) throw new Error(`no component ${name}`);
  const rest = src.slice(at + 1);
  const end = rest.slice(1).search(/\n(component|style|fn|keyframes|use|font|sound|routes) /);
  return end < 0 ? rest : rest.slice(0, end + 1);
}

function tokens(): Record<string, [string, string]> {
  const out: Record<string, [string, string]> = {};
  for (const m of read('app.tamber').matchAll(/^\s*([\w.]+) = light-dark\((#[0-9a-f]{6}), (#[0-9a-f]{6})\)/gm)) out[m[1]!] = [m[2]!, m[3]!];
  return out;
}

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
    expect(block(app, 'HopperKey')).toMatch(/width=hopperKeyW\(total\) height=\(tall \? 38 : 34\)/);
  });

  test('the well\'s placeholder is never cut mid-word (K2): whole examples from the left, as many as fit with 12 px of air', () => {
    expect(block(app, 'Well')).toContain('placeholder=wellHint(fieldW) resize=fieldFit');
    const fn = app.slice(app.indexOf('fn wellHint'), app.indexOf('component Well'));
    expect(fn).toContain('["a word", "in:project", "via:harness", "by:lab", "#tag", "7d", "$>5"].slice(0, n).join(", ")');
    expect(fn).toContain('.filter(h => w <= 0 or monoW(h, 14) + 12 <= w)');
    expect(fn).not.toContain('…');
    const EX = ['a word', 'in:project', 'via:harness', 'by:lab', '#tag', '7d', '$>5'];
    const hint = (w: number) => [7, 6, 5, 4, 3, 2, 1].map((n) => EX.slice(0, n).join(', ')).find((h) => Math.ceil(h.length * 0.65 * 14) + 12 <= w) ?? '';
    expect(hint(1200)).toBe(EX.join(', '));
    expect(hint(486)).toBe('a word, in:project, via:harness, by:lab, #tag, 7d');
  });

  test('the hopper\'s count fits its key at any count, and its column holds the key (K1): 21,094 and 1,000,000', async () => {
    const { hopperKeyW, hopperOf, HOPPER } = await import('../lib/table');
    expect(app).toContain('fn hopperKeyW(total: number): number = max(44, monoW(grouped(total), 12) + 9)');
    expect(block(app, 'FilterRibbon')).toContain('column flex="none" width=max(56, hopperKeyW(total) + 12)');
    expect(app).toContain('width=geo.hopper box-sizing="border-box" align-items="center"');
    const shown = (n: number) => n.toLocaleString('en-US');
    for (const n of [590, 9_999, 20_000, 21_094, 999_999, 1_000_000]) {
      const figure = shown(n).length * 0.65 * 12;
      expect([n, hopperKeyW(n) - 3 - figure >= 6]).toEqual([n, true]);
      expect([n, hopperOf(n) - hopperKeyW(n) >= 12]).toEqual([n, true]);
    }
    expect([hopperKeyW(590), hopperOf(590), hopperKeyW(9_999), hopperOf(9_999)]).toEqual([44, HOPPER, 48, 60]);
    expect([hopperKeyW(21_094), hopperOf(21_094), hopperKeyW(1_000_000), hopperOf(1_000_000)]).toEqual([56, 68, 80, 92]);
  });

  test('each pressable in the chrome is one of the keys, so none is a flat stamp or a rounded platform button', () => {
    expect(app).not.toContain('buttonStyle="bordered"');
    expect(app).not.toContain('image "symbol:');
    for (const tid of ['tid="arrange-when"', 'tid="arrange-plate"', 'tid="arrange-ws"', 'tid="arrange-via"', 'tid="arrange-by"', 'tid="face-pan"', 'tid="face-assay"',
      'tid=`filter-${m.n}-flip`', 'tid=`filter-${m.n}-lift`', 'tid=`filter-${m.n}-look`', 'tid=`hint-${h.token}`', 'tid="tray-flip"', 'tid="tray-shut"', 'tid="help"', 'tid="sound"', 'tid="legend-shut"', 'tid="retry"'])
      expect([tid, app.includes(tid)]).toEqual([tid, true]);
  });

  test('a turn-over key is latched while its filter is turned over, on the stage, the ribbon and the strip', () => {
    const uses = [...app.matchAll(/KeyGlyphSwitch\(glyph="turn"[^\n]*/g)].map((m) => m[0]);
    expect(uses.length).toBe(2);
    for (const u of uses) expect(u).toContain('on=m.key.startsWith("-")');
    expect(block(app, 'FilterRibbon')).toContain('FilterChip(');
    expect(app.match(/FilterChip\(m=m/g)?.length).toBe(2);
  });

  test('the hopper sits flush and out of the Tab order until there is a filter to lift', () => {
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
    expect(bar).toMatch(/if wide\n\s+KeyLink\(label="atlas", href=\(path\("atlas"\) \+ query\), tid="face-atlas", current=\(mapping or fromAtlas\)/);
    expect(app.match(/tid="face-pan"/g)?.length).toBe(1);
    expect(app.match(/tid="face-atlas"/g)?.length).toBe(1);
    expect(block(app, 'PanTally')).not.toContain('KeyLink');
    expect(block(app, 'PanHead')).not.toContain('KeyLink');
    const follow = app.slice(app.indexOf('  action follow(url: string)'), app.indexOf('  action openSelected'));
    expect(follow).toMatch(/if reading\n\s+findPlace\(\)/);
  });

  test('a caption beside keys is never in the keys\' stamp: the keys that arrange have none, and via, by, or and the bar\'s hint are telemetry', () => {
    expect(block(app, 'PanHead')).not.toContain('text "strata"');
    expect(block(app, 'PanHead')).toContain('role="group" aria-label="Arrange the conversations"');
    expect(block(app, 'ShareLine')).toContain('text label class=Meta');
    expect(block(app, 'Hints')).toContain('text "or" class=Meta');
    expect(block(app, 'TrayFront')).toContain('text "held back by" class=Stamp color="ink.soft"');
    expect(block(app, 'TrayFront')).toContain('text of class=Meta color="ink.soft"');
    expect(block(app, 'TrayFront')).not.toContain('kept.ink');
    const hint = contractBlock(block(app, 'Well'), /^\s*if says and /);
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
    expect(app).not.toMatch(/class=(Stamp|Tag)[^\n]*\bheight=\d/);
    expect(parts).not.toMatch(/class=(Stamp|Tag)[^\n]*\bheight=\d/);
    expect(app).toContain('column padding="4px 14px 0 5px" gap=4 align-items="stretch"');
  });

  test('no key fades under a press, and none that is dark under its words goes pale with them: each says its pressed face, and says it is lit', () => {
    const files = ['app.contract', 'parts.contract', 'live.contract', 'reader.contract', 'assay.contract', 'atlas.contract', 'xray.contract'];
    /** Every button with a box, and what stands under it. */
    const buttons = files.flatMap((file) => read(file).split('\n').flatMap((line, at, lines) => {
      if (!/^\s*button /.test(line)) return [];
      const depth = line.search(/\S/), end = lines.findIndex((l, i) => i > at && l.trim() !== '' && l.search(/\S/) <= depth);
      // Its own attributes and state parts: the lines after it, to its first child.
      const own = lines.slice(at, end < 0 ? undefined : end), child = own.findIndex((l, i) => i > 0 && l.search(/\S/) === depth + 2 && /^\s*(text|row|column|view|svg|if|for|children|[A-Z]\w*\()/.test(l));
      return [{ at: `${file}:${at + 1}`, said: own.slice(0, child < 0 ? undefined : child).join('\n') }];
    }));
    const boxed = buttons.filter(({ said }) => /class=Key|border=/.test(said));
    expect(boxed.length).toBeGreaterThan(30);
    for (const { at, said } of boxed) expect([at, /class=Key/.test(said) || /:active\n\s+background-color=/.test(said)]).toEqual([at, true]);
    const dark = boxed.filter(({ said }) => /background-color=\([^)]* \? "key\.on"/.test(said));
    expect(dark.length).toBeGreaterThanOrEqual(4);
    for (const { at, said } of dark) expect([at, /data-lit=/.test(said) || /aria-pressed=/.test(said)]).toEqual([at, true]);
    // A key whose face has its own ink on it (a count, a filter's name) stays dark while it is pressed.
    for (const [src, name] of [[parts, 'KeyOpen'], [read('reader.contract'), 'LayerKey'], [read('reader.contract'), 'LineKey']] as const) expect([name, /:active\n\s+background-color=\(\w+ \? "key\.on" : "sunk"\)\n\s+color=\(\w+ \? "key\.on\.ink" : "ink\.soft"\)/.test(block(src, name))]).toEqual([name, true]);
    expect(app).toMatch(/testId=`filter-\$\{m\.n\}-look`\n\s+:active\n\s+background-color=\(tray == m\.key \? "key\.on" : "sunk"\)/);
    expect(parts).toMatch(/style Key\n[\s\S]*?:active\n    background-color="sunk"\n    color="ink\.soft"/);
    expect(read('modules/web/index.js')).toContain('button:is([aria-pressed="true"], [data-lit="on"]):not(:disabled):hover { background-image: linear-gradient(${OVER} 0 0) !important; }');
  });

  test('the bar groups a count by thousands, as does the data formatter', () => {
    expect(parts).toContain('fn grouped(n: number): string = formatNumber(n, "decimal")');
    expect(parts).toContain('fn plural(n: number, one: string, many: string): string = `${grouped(n)} ');
    for (const at of ['`of ${grouped(sieve.total)}`', 'grouped(total) : "") class=Fact', 'text grouped(s.count) class=Fact', 'text less(m.held)']) expect(app).toContain(at);
    expect(app).not.toMatch(/text `\$\{(total|s\.count|m\.held|sieve\.kept)\}`/);
    expect([999, 1000, 9287, 21094, 1234567].map(groupCount)).toEqual(['999', '1,000', '9,287', '21,094', '1,234,567']);
  });

  test('the well\'s rim and its hint tell the same truth: both read `typing`, which the field\'s own focus and blur set', () => {
    const well = block(app, 'Well');
    expect(well).toContain('border=(typing ? "1.5px solid var(--kept.ink)" : "1.5px solid var(--line.strong)")');
    expect(well).toMatch(/if not typing\n\s+text "press"/);
    expect(well).toContain('focus=began blur=ended pointerdown=touch autofocus=(not reading)');
    expect(app).toMatch(/action began\n\s+typing = true/);
    expect(app).toMatch(/action ended\n\s+typing = false/);
  });

  test('a change of the sift is one more visit, which Back can undo; the place read and the order of the list only rewrite the one there is', () => {
    const action = (name: string) => app.slice(app.indexOf(`\n  action ${name}(`) + 1).split(/\n  (?:action|task|derive|\/\/) /)[0]!;
    expect(action('setStack')).toMatch(/nav = push\(nav, /);
    for (const name of ['setOrder', 'restAt', 'setCard']) expect([name, /nav = replace\(nav, /.test(action(name))]).toEqual([name, true]);
    // Nothing else pushes a sift: whatever changes the filters goes through it.
    expect(app.match(/nav = push\(/g)).toHaveLength(1);
  });

  test('a tip says what its press does, and where to find what is not here', () => {
    expect(read('live.contract')).toContain('text "–" class=Fact flex="0 0 4rem" text-align="right" title="Open it: its page says what it has cost so far"');
    const assay = read('assay.contract');
    for (const [token, both] of [['r.withToken', 'filter by the project and the model'], ['t.mostToken', 'filter by ${t.name} failing and the model']]) expect(assay.split('\n').find((line) => line.includes(`pick(${token})`))).toContain(both);
    // The help says what the keys do that do less than they are taken to.
    const legend = block(app, 'Legend');
    expect(legend).toContain('keys="end home", does="its end; its start"');
    expect(legend).toMatch(/keys="g", does="[^"]*In the filter box it is a letter"/);
    expect(legend).toMatch(/keys="esc", does="[^"]*No filter goes: the browser's Back undoes one"/);
  });

  test('an empty ribbon shows the slot\'s dashed wire and says there are no filters', () => {
    const r = block(app, 'FilterRibbon');
    expect(r).toContain('if filters.filter(x => not x.slot or x.key != "").length == 0');
    expect(r).toContain('border-left="1.5px dashed var(--ink.faint)"');
    expect(r).toContain('text "no filters" class=Stamp color="ink.soft"');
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

  test('a nameplate is a riveted plate, latched like any key while its tray is out; a draft\'s is dashed and has no rivets yet', () => {
    expect(block(parts, 'Rivets').match(/width=2 height=2/g)?.length).toBe(4);
    expect(app).toContain('Rivets(tone=(tray == m.key ? "key.on.ink" : "ink.faint"))');
    expect(app).toContain('background-color=(tray == m.key ? "key.on" : "raised")');
    expect(app).toContain('border="1.5px dashed var(--kept.ink)" border-radius=2 aria-label="Add a filter" testId=(m.slot ? "slot-plate" : `draft-${m.n}-plate`)');
    expect(block(app, 'TrayFront')).not.toContain('Rivets(');
  });

  test('the pairs the chrome adds read: stamps on a recess and on pyrite, the die\'s letters, and the open plate', () => {
    const T = tokens();
    for (const i of [0, 1]) {
      expect(Math.abs(apcaLc(T['ink.soft']![i], T.sunk![i]))).toBeGreaterThanOrEqual(60);
      expect(Math.abs(apcaLc(T['key.on.ink']![i], T['key.on']![i]))).toBeGreaterThanOrEqual(i === 0 ? 75 : 60);
      expect(Math.abs(apcaLc(T.page![i], T['kept.ink']![i]))).toBeGreaterThanOrEqual(60);
      expect(Math.abs(apcaLc(T['kept.ink']![i], T['kept.wash']![i]))).toBeGreaterThanOrEqual(60);
      expect(Math.abs(apcaLc(T.ink![i], T['kept.wash']![i]))).toBeGreaterThanOrEqual(75);
      expect(Math.abs(apcaLc(T.kept![i], T.page![i]))).toBeGreaterThanOrEqual(45);
    }
    expect(Math.abs(apcaLc(T['ink.mute']![0], T.sunk![0]))).toBeLessThan(60);
    const well = block(app, 'Well');
    expect(well).toContain('testId="field"');
    expect(well).not.toContain('"ink.mute"');
  });
});

test('what is laid as Markdown keeps its spaces, so code keeps its indentation; a table\'s cell alone does not', () => {
  const laid = read('reader.contract').split('\n').filter((line) => line.includes('markup="markdown"') && !line.includes(' c.text '));
  expect(laid.length).toBeGreaterThan(0);
  expect(laid.filter((line) => !line.includes('white-space="pre-wrap"'))).toEqual([]);
});

group('the list\'s edges', () => {
  test('"Nothing got through." is the empty pan beside Syne wherever the list is empty, one construction', () => {
    const nothing = [...app.matchAll(/testId="nothing"\n(?:[^\n]*\n){4}/g)].map((m) => m[0].replace(/^ +/gm, ''));
    expect(nothing.length).toBe(1);
    expect(app.match(/^\s+Nothing\(/gm)?.length).toBe(5);
    expect(nothing[0]).toContain('PanMark(size=32, state="empty")');
    expect(nothing[0]).toContain('text "Nothing got through." class=Display');
  });

  test('each column\'s name has the box its column has in a dense row, in the same order and with the same room', () => {
    /** The columns of a block, each as its box, its alignment and the conditions on `room` it stands under. */
    const columns = (src: string) => {
      const under: [number, string][] = [], out: string[] = [];
      for (const line of src.split('\n')) {
        const depth = line.search(/\S/), said = line.trim();
        if (said === '') continue;
        while (under.length > 0 && under.at(-1)![0] >= depth) under.pop();
        const when = said.match(/^(?:if|else if) .*?(room (?:>=|==) \d|shared$)/);
        if (when) under.push([depth, when[1]!]);
        const box = said.match(/flex="0 0 ([\d.]+rem)"/);
        if (box) out.push([box[1], /text-align="right"/.test(said) ? 'right' : 'left', ...under.map(([, w]) => w)].join(' '));
      }
      return out;
    };
    const row = block(parts, 'RowLine'), dense = row.slice(row.lastIndexOf('\n', row.indexOf('if wide and level == "rows" and room >= 0')), row.indexOf('text r.when class=Fact')).split('\n');
    // With no head over it (the assay's rows) a count of turns says so itself, in a wider box; and an unpriced cost has the priced one's.
    const alone = dense.findIndex((line) => line.includes('else if room == 2')), unpriced = dense.findIndex((line) => line.includes('if r.cost == ""'));
    const cells = columns(dense.filter((_, i) => ![alone, alone + 1, unpriced, unpriced + 1].includes(i)).join('\n'));
    const names = columns(block(parts, 'ListHead'));
    expect(names).toEqual([...cells, '5.25rem right']);
    expect(names).toHaveLength(8);
    // Whose it is comes first, and only where the archive is of more than one person.
    expect(names[0]).toBe('5rem left room >= 0 shared');
    expect([dense[unpriced + 1], dense[unpriced + 3]].map((line) => columns(line!))).toEqual([['4rem right'], ['4rem right']]);
    expect(row).toContain('flex=(level == "rail" ? "none" : wide ? "0 0 5.25rem" : "none")');
    expect(parts).toContain(`fn listHead(): number = ${LIST_HEAD}\n`);
  });

  test('a row says siftd\'s own word for it once at every size, and in the side list leaves what it is held back by to its tip', () => {
    const row = block(parts, 'RowLine'), r = { own: 'searched siftd', ghost: 'held back' };
    const drawn = (node: string, level: string, wide: boolean) => drawnWhen(row, node).filter((when) => when({ r, level, wide })).length;
    for (const level of ['rows', 'tall', 'slabs']) for (const wide of [true, false]) expect([level, wide, drawn('testId=`own-', level, wide), drawn('testId=`ghost-', level, wide)]).toEqual([level, wide, 1, 1]);
    for (const wide of [true, false]) expect([drawn('testId=`own-', 'rail', wide), drawn('testId=`ghost-', 'rail', wide)]).toEqual([0, 0]);
    expect(row).toContain('title=(level != "rail" ? "" : r.ghost != "" ? r.said : r.who)');
  });

  test('a row under the pointer is one colour: the row says so, its link has no ground of its own, and every list tells its rows', () => {
    expect(contractBlock(block(parts, 'RowLine'), /^\s*link id=/)).toMatch(/:hover\n\s+background-color="transparent"/);
    const lists = [app, read('assay.contract')].flatMap((src) => [...src.matchAll(/(?:RowLine|RowList)\([^\n]*?\bhot=((?:\([^)]*\))|[^,]+),/g)].map((m) => m[1]!));
    expect(lists).toHaveLength(6);
    for (const hot of lists) expect(hot).toMatch(/^(hot|\(hot == r\.id\))$/);
  });

  test('a scroll bar lies in the page\'s margin: what scrolls is as wide as the window makes it, so the columns end where the picture does', () => {
    const boxes = [...app.matchAll(/^( *)scroll ([^\n]*testId="list"[^\n]*)\n(?: *\/\/[^\n]*\n)* *([^\n]*)/gm)].map((m) => ({ box: m[2]!, child: m[3]! }));
    const side = boxes.filter(({ box }) => box.includes('scrollTop=railAt')), pan = boxes.filter((b) => !side.includes(b));
    expect([side.length, pan.length]).toEqual([1, 3]);
    for (const { box, child } of pan) {
      expect(child).toBe('view width=listW');
      expect(box).toMatch(/padding=(`0 0 64px |"0 0 48px 16px")/);
    }
    expect(app).toContain('derive pageW = max(0, geo.width - (wide ? 2 * geo.pad : 32))\n  derive listW = pageW - (wide and trayW > 0 ? trayW + 18 : 0)');
    // The running rows scroll too, once they are all shown: their box takes the margin in, and they keep the list's width.
    const lanes = [...app.matchAll(/LiveLane\([^\n]*wide=(true|false)[^\n]* w=(\w+), edge=([\w.]+),/g)].map((m) => m.slice(1));
    expect(lanes).toEqual([['true', 'pageW', 'geo.pad'], ['false', 'pageW', '16']]);
    const live = read('live.contract');
    expect(block(live, 'LiveLane')).toMatch(/scroll [^\n]*margin=`0 \$\{0 - edge\}px 10px 0`[^\n]*testId="running-rows"/);
    expect(block(live, 'LaneRow')).toMatch(/link href=href [^\n]*\bwidth=w\b/);
    expect(read('modules/web/index.js')).not.toContain('scrollbar-gutter');
  });

  test('on a very wide window the side list takes what a conversation leaves, and never from the page a conversation reads best at', () => {
    // Beside the side list: its rule, the turns, the slab's margins; 920 px is the slab's widest.
    const beside = 28 + 28 + 1 + 131 + 28;
    expect(block(read('reader.contract'), 'Reader')).toContain('max-width=(wide ? 920 : "none")');
    for (let w = 900; w <= 3000; w += 20) {
      expect([w, railWidth(w + 20) >= railWidth(w)]).toEqual([w, true]);
      if (railWidth(w) > RAIL_MAX) expect([w, w - railWidth(w) - beside >= 920]).toEqual([w, true]);
    }
    expect([railWidth(1024), railWidth(1440), railWidth(1600), railWidth(1920)]).toEqual([246, RAIL_MAX, RAIL_MAX, RAIL_WIDE]);
  });

  test('the list\'s head is a caption: of all it says only its keys are boxed, and none of its words is in their stamp', () => {
    const head = block(parts, 'ListHead');
    expect(head).not.toMatch(/class=(Stamp|Tag|Key)\b|appearance=|cursor=/);
    expect([...head.matchAll(/\bKey\w+\(/g)].map(([k]) => k)).toEqual(['KeySwitch(', 'KeySwitch(']);
    expect(block(app, 'PanHead')).not.toContain('tid="order-');
  });

  test('the pan\'s head takes only what it uses (the faces are the bar\'s)', () => {
    expect(block(app, 'PanHead')).not.toMatch(/panHref|assayHref/);
    expect(app).not.toMatch(/PanHead\([^\n]*Href=/);
  });
});

group('the help', () => {
  const help = app.slice(app.indexOf('\ncomponent Legend\n'), app.indexOf('\ncomponent HelpGroup\n'));
  test('says every kind of filter there is, once, and every key', () => {
    const written = [...help.matchAll(/write="((?:[^"\\]|\\.)*)"/g)].map((m) => m[1]!).join('  ');
    const kinds = new Map<string, string[]>();
    for (const [name, kind] of Object.entries(NAMING)) kinds.set(kind, [...(kinds.get(kind) ?? []), name]);
    for (const [kind, names] of [...kinds, ...['is', 'has', 'on', 'at', 'dow', 'file', 'wrote', 'tokens', 'turns'].map((k): [string, string[]] => [k, [k]])]) expect([kind, names.some((name) => written.includes(`${name}:`))]).toEqual([kind, true]);
    const keys = [...help.matchAll(/keys="([^"]+)"/g)].flatMap((m) => m[1]!.split(' '));
    for (const key of ['/', '?', 'esc', 'return', 'tab', 'backspace', 'up', 'down', 'left', 'right', 'pgup', 'pgdn', 'g', 'j', 'k', 'n', 'r', 'c', 'x', '[', ']', '+', '-', '0', 'shift', 'space']) expect([key, keys.includes(key)]).toEqual([key, true]);
  });

  test('has the keys beside what you can write on a wide window, not under it', () => {
    expect(help).toMatch(/\n      view display="flex" flex-direction=\(wide \? "row" : "column"\)[^\n]*\n        view [^\n]*testId="legend-write"/);
    expect(help).toMatch(/\n        column gap=18 flex=\(wide \? "0 0 \d+px" : "none"\)[^\n]*testId="legend-keys"/);
  });
});

group('gold', () => {
  test('is for what is kept and what waits: a caption, an open key and a key that is on have none', () => {
    for (const name of ['PanTally', 'PanHead', 'ListHead', 'ShareLine', 'TrayFront', 'Legend', 'HelpGroup', 'Nothing']) expect([name, /kept\.(ink|wash)|"kept"|--kept/.test(block(name === 'ListHead' ? parts : app, name))]).toEqual([name, false]);
    for (const name of ['KeyOpen', 'KeySwitch', 'KeyLink']) expect([name, /kept/.test(block(parts, name))]).toEqual([name, false]);
    expect(block(parts, 'LoupeCard')).not.toContain('color="kept.ink"');
  });

  test('is on the assay in the one figure that sums the kept, and in no caption or figure of the atlas\'s margin', () => {
    const gold = /"kept(\.ink|\.wash)?"|--kept/, wearing = (p: string) => read(p).split('\n').filter((l) => gold.test(l));
    expect(wearing('assay.contract').map((l) => /testId="([\w-]+)"/.exec(l)?.[1])).toEqual(['hero-figure']);
    const atlas = read('atlas.contract').split('\n');
    for (const said of ['text "the atlas"', 'text "the area"', 'testId="atlas-cost"', 'testId="atlas-off"', 'testId="atlas-waits"']) expect([said, atlas.some((l) => l.includes(said)), atlas.filter((l) => l.includes(said) && gold.test(l))]).toEqual([said, true, []]);
  });
});

group('the bar', () => {
  test('below 900 px the bar is two rows, so the well keeps its room: the mark, the faces, help and the count; then the well at full width', () => {
    const bar = contractBlock(app, /^\s*header appearance="none"/);
    const header = bar.split('\n', 1)[0];
    expect(header).toContain(`height=(wide ? ${BAR} : ${BAR_NARROW})`);
    expect(header).toContain('flex-direction=(wide ? "row" : "column")');
    const wells = [...bar.matchAll(/Well\(([^\n]*)\)/g)].map((m) => m[1]!);
    expect(wells.length).toBe(2);
    expect(wells[0]).toContain('wide=true');
    expect(wells[1]).toContain('wide=false');
    const second = bar.indexOf('if not wide\n          Well(');
    for (const tid of ['testId="wordmark"', 'tid="face-pan"', 'tid="face-assay"', 'tid="help"', 'testId="kept"']) expect([tid, bar.indexOf(tid) > 0 && bar.indexOf(tid) < second]).toEqual([tid, true]);
    expect(bar).toContain('text "siftd" class=Display font-size=(wide ? 21 : 19)');
    expect(block(app, 'Legend')).toContain(`top=(wide ? ${BAR + 6} : ${BAR_NARROW + 6})`);
  });

  test('the count keeps the room of the most it can be: Syne\'s tabular figures, kerning off, less 0.03 em tracking', () => {
    const font = readFileSync(join(UI, 'assets', 'fonts', 'Syne-Bold.ttf'));
    const tabular = figureAdvances(font, 'tnum');
    expect(new Set(tabular).size).toBe(1);
    const em = tabular[0]! - 0.03;
    const comma = figureAdvances(font, 'tnum', ',')[0]! - 0.03;
    const count = app.slice(app.indexOf('grouped(sieve.kept)) class=Display'), app.indexOf('testId="kept"'));
    expect(count).toContain(`font-feature-settings="'kern' 0"`);
    expect(count).toContain('font-variant-numeric="tabular-nums"');
    expect(count).toContain('letter-spacing="-0.03em"');
    expect(count).toContain('font-size=(wide ? 26 : 21)');
    expect(count).toContain(`min-width=(\`\${sieve.total}\`.length * (wide ? ${+(26 * em).toFixed(2)} : ${+(21 * em).toFixed(2)}) + (sieve.total > 999 ? floor((\`\${sieve.total}\`.length - 1) / 3) * (wide ? ${+(26 * comma).toFixed(2)} : ${+(21 * comma).toFixed(2)}) : 0))`);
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
    const stand = app.slice(app.indexOf('  action stand(tokens: string[])'), app.indexOf('  action strike(key: string)'));
    expect(stand.match(/strike\(tokens\.join\("\|"\)\)\n\s+setStack/g)?.length).toBe(1);
    expect(app).toMatch(/strike\(key\.startsWith\("-"\) \? key\.slice\(1\) : `-\$\{key\}`\)\n\s+setStack/);
    expect(app).not.toMatch(/task \w+ when struck/);
    const follow = app.slice(app.indexOf('  action follow(url: string)'), app.indexOf('  action openSelected'));
    expect(follow).toContain('struck = ""');
  });
});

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
