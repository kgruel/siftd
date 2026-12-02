// The Reader's proofs (ui/README.md "Identity", "The Reader"): one slab and its only shadow; every key in it
// the boxed key, travelling and dropping its travel under reduced motion; no lab's ore as chrome and no
// red for failure; nothing a person reads under 11 px; the core, its plugs and the layer keys drawing one
// hatch alphabet; a step through the core touching no bed; the text never animated; and the pairs the
// Reader adds read (APCA). Read from reader.contract, app.tamber and the stamp face's counted advance.
import { describe as group, expect, test } from 'bun:test';
import { readFileSync, readdirSync } from 'node:fs';
import { join } from 'node:path';
import { contractBlock } from './fixtures';
import { MONO_EM, stampWidth, STAMP_PX } from '../lib/type';

const UI = join(import.meta.dir, '..');
const read = (p: string) => readFileSync(join(UI, p), 'utf8');
const reader = read('reader.contract');

/** A top-level declaration's whole block (component, style or fn), to the next one. */
function block(src: string, kind: string, name: string): string {
  const at = src.search(new RegExp(`\\n${kind} ${name}\\b`));
  if (at < 0) throw new Error(`no ${kind} ${name}`);
  const rest = src.slice(at + 1);
  const end = rest.slice(1).search(/\n(component|style|fn|keyframes|use) /);
  return end < 0 ? rest : rest.slice(0, end + 1);
}

/** app.tamber's tokens: name to [Day, Night]. */
function tokens(): Record<string, [string, string]> {
  const out: Record<string, [string, string]> = {};
  for (const m of read('app.tamber').matchAll(/^\s*([\w.]+) = light-dark\((#[0-9a-f]{6}), (#[0-9a-f]{6})\)/gm)) out[m[1]!] = [m[2]!, m[3]!];
  return out;
}

// APCA 0.0.98G-4g, as tests/identity.test.ts has it.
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

const OWN_KEYS = ['LayerKey', 'StepKey', 'ExportKey'];

group('the slab and its keys', () => {
  test('the conversation is one slab, lifted by the shared recipe, and that is the only offset in the Reader', () => {
    expect(reader.match(/class=Slab\b/g)).toHaveLength(1);
    expect(reader).toMatch(/column flex="1 1 0px"[^\n]*\n\s*class=Slab background-color="raised" border="1\.5px solid var\(--line\.strong\)" border-radius=3/);
    for (const m of reader.matchAll(/box-shadow=("[^"]*"|\([^\n]*\))/g)) {
      const s = m[1]!;
      // the rest: a key's travel down its own 2 px edge, the open call's pyrite rule, a bed's hover ring
      const ok = /^\(down[^)]*\? "0px 0px 0 var\(--key\.edge\)" : "2px 2px 0 var\(--key\.edge\)"\)$/.test(s)
        || s.includes('inset 3px 0 0 var(--kept)') || s === '"inset 0 0 0 1px kept"'
        // the core's tray, cut in by the sun's 2 px by Day (the well's recess; nothing at Night)
        || s === '"inset 2px 2px 0 light-dark(color-mix(in srgb, var(--shadow) 14%, transparent), transparent)"';
      expect([s, ok]).toEqual([s, true]);
    }
  });

  test('the Reader\'s own keys are the boxed key: the Key style, travel down the shadow from the pointer, dropped (never the state) under reduced motion', () => {
    for (const name of OWN_KEYS) {
      const b = block(reader, 'component', name);
      expect([name, /class=Key\b/.test(b)]).toEqual([name, true]);
      expect([name, b.includes('pointerdown=sink pointerup=rise hover=leave')]).toEqual([name, true]);
      expect([name, /translate=\(down[^)]*\? "2px 2px" : "0px 0px"\)/.test(b)]).toEqual([name, true]);
      expect([name, /box-shadow=\(down[^)]*\? "0px 0px 0 var\(--key\.edge\)" : "2px 2px 0 var\(--key\.edge\)"\)/.test(b)]).toEqual([name, true]);
      expect([name, b.includes('transition=(still ? "none" : "translate 70ms')]).toEqual([name, true]);
    }
    // A layer key and a step key with nothing to do sit flush: pressed in, out of reach.
    expect(block(reader, 'component', 'LayerKey')).toContain('translate=(down or on or off ? "2px 2px" : "0px 0px")');
    expect(block(reader, 'component', 'StepKey')).toContain('translate=(down or off ? "2px 2px" : "0px 0px")');
  });

  test('every pressable in the Reader is a key or a flat line of the log, never a flat stamp or a platform symbol', () => {
    expect(reader).not.toContain('image "symbol:');
    expect(reader).not.toMatch(/button [^\n]*class=Stamp/);
    expect(reader).not.toMatch(/link [^\n]*class=Stamp/);
    // The head's keys, the layer keys, the labels and export, by their testIds.
    for (const use of ['tid="reader-prev"', 'tid="reader-next"', 'tid="back"', 'tid="layer-words"', 'tid=`layer-${l.key}`', 'tid=`sift-${tag}`', 'tid=`unlabel-${tag}`', 'testId="export"'])
      expect([use, reader.includes(use)]).toEqual([use, true]);
    expect(reader).toMatch(/StepKey\(glyph="up"[^\n]*tid="reader-prev"/);
    expect(reader).toMatch(/KeyGlyph\(glyph="shut"[^\n]*tid="back"[^\n]*press=leave\)/);
    expect(reader).toMatch(/KeySwitch\(label=tag[^\n]*tid=`sift-\$\{tag\}`/);
  });

  test('no lab\'s ore is chrome in the Reader, and nothing is red for failure: a lab\'s colour comes from the data alone', () => {
    expect(reader).not.toMatch(/"ore\.(clay|jade|lapis|slate)"/);
    expect(reader).toContain('color=script.ore');
    const badges = [...reader.matchAll(/^\s*text (?:`\$\{[te]\.failed\} failed`|"failed") class=Stamp[^\n]*\bcolor="([^"]+)"/gm)];
    expect(badges.map((badge) => badge[1])).toEqual(['ink.soft', 'ink.soft', 'ink']);
  });

  test('nothing a person reads in the Reader is under 11 px', () => {
    for (const m of reader.matchAll(/font-size=(\d+(?:\.\d+)?)/g)) expect([m[0], Number(m[1]) >= 11]).toEqual([m[0], true]);
    // Meta is 10 px: every use of it in the Reader sets its own size.
    for (const line of reader.split('\n').filter((l) => /class=Meta\b/.test(l))) expect([line.trim(), /font-size=(1[1-9]|[2-9]\d)/.test(line)]).toEqual([line.trim(), true]);
    expect(STAMP_PX).toBeGreaterThanOrEqual(11);
  });

  test('a stamp after Martian Mono starts on a whole pixel: every run of it that sets a stamp\'s x is in a box of whole pixels', () => {
    // The box is the face's counted advance, rounded up: 0.65 em a letter (lib/type.ts MONO_EM).
    expect(reader).toContain('fn monoBox(s: string, px: number): number = ceil(s.length * 0.65 * px)');
    expect(MONO_EM).toBe(0.65);
    // A layer key's count, before the next key's stamp (in both groups).
    expect(reader.match(/view flex="none" width=monoBox\(grouped\(l\.count\), 11\)\n\s*text grouped\(l\.count\) class=Fact font-size=11 /g)).toHaveLength(2);
    expect(reader).not.toMatch(/\n\s*text l\.name\n\s*text grouped\(l\.count\)/);
    // The core's total, before `TURNS`.
    expect(reader).toMatch(/view flex="none" width=monoBox\(`\$\{total\}`, 12\)\n\s*text `\$\{total\}` class=Fact[^\n]*testId="core-total"\n\s*text \(total == 1 \? "turn" : "turns"\) class=Stamp/);
    // The facts line, before `EXPORT .MD`: every text in it is boxed.
    const head = block(reader, 'component', 'Reader');
    const facts = head.slice(head.indexOf('class=Fact font-size=12 color="ink.soft" opacity='), head.indexOf('ExportKey(href=exportHref'));
    const texts = facts.split('\n').filter((l) => /^\s*text /.test(l));
    expect(texts.length).toBe(7);
    for (const t of texts) {
      const lines = facts.split('\n'), at = lines.indexOf(t);
      expect([t.trim(), /^\s*view flex="none" width=monoBox\(/.test(lines[at - 1]!)]).toEqual([t.trim(), true]);
    }
    // A depth stamp along a narrow core is centred on its tick and rounded to a pixel, not translated by half its width.
    expect(reader).toContain('left=(wide ? "auto" : `round(nearest, calc(${b.top * 100}% - ${b.tick.length * 3.5}px), 1px)`)');
    expect(stampWidth('10') / 2).toBe(2 * 3.5);
  });

  test('no layer key stands alone on a row: what was done wraps with its last two keys together, and on a narrow window the failures close what is read', () => {
    const head = block(reader, 'component', 'Reader');
    expect(head).toContain('derive done = script.layers.filter(l => l.key != "thought" and (wide or l.key != "failed"))');
    expect(head).toContain('for l in script.layers.filter(l => l.key == "thought" or (not wide and l.key == "failed")) key=l.key');
    expect(head).toMatch(/for k, i in done key=k\.key\n\s*if i < max\(1, done\.length - 1\)\n\s*row gap=4 align-items="center" flex="none"\n\s*for l in done\.slice\(i, i == done\.length - 2 \? done\.length : i \+ 1\) key=l\.key/);
    // Each layer is drawn once whatever the width: the chunks cover the list, the last two in one.
    for (const n of [1, 2, 3, 8]) {
      const done = Array.from({ length: n }, (_, k) => k), seen: number[] = [];
      done.forEach((_, i) => { if (i < Math.max(1, n - 1)) seen.push(...done.slice(i, i === n - 2 ? n : i + 1)); });
      expect(seen).toEqual(done);
    }
  });
});

group('the core', () => {
  const fnBody = (name: string) => block(reader, 'fn', name);
  const styleImage = (name: string) => block(reader, 'style', name).match(/background-image="([^"]*)"/)?.[1] ?? '';
  // A hatch fn written out for one ink, as the core's literal classes must read.
  const hatch = (name: string, ink: string) => fnBody(name).match(/= `(.*)`/)![1]!.replaceAll('${ink}', ink);

  test('one hatch alphabet: the core\'s ground and lit kinds, the plugs and the layer keys\' swatches draw the same hatches', () => {
    expect(styleImage('CoreGround')).toBe(hatch('saidHatch', 'ink.faint'));
    expect(styleImage('ThoughtLit')).toBe(hatch('thoughtHatch', 'moss'));
    expect(styleImage('ToolsLit')).toBe(hatch('toolsHatch', 'ink.soft'));
    expect(styleImage('OverThought')).toBe(hatch('thoughtHatch', 'moss'));
    expect(styleImage('OverTools')).toBe(hatch('toolsHatch', 'ink.soft'));
    // The legend: each key's swatch is its kind's hatch in the same ink (its latched face aside).
    const swatch = fnBody('swatchOf');
    expect(swatch).toContain('saidHatch(on ? "key.on.ink" : "ink.faint")');
    expect(swatch).toContain('thoughtHatch(on ? "key.on.ink" : "moss")');
    expect(swatch).toContain('toolsHatch(on ? "key.on.ink" : "ink.soft")');
    expect(swatch).toContain('failHatch(on ? "key.on.ink" : "ink")');
    // Asked is solid ink; a held kind is a flat band; a failure is the cross-hatched notch.
    expect(block(reader, 'style', 'Asked')).toContain('background-color="ink"');
    for (const s of ['ThoughtHeld', 'ToolsHeld']) expect([s, block(reader, 'style', s).includes('background-image')]).toEqual([s, false]);
    expect(block(reader, 'component', 'CoreTray')).toContain('background-image=failHatch("ink")');
    // A plug is a cut of the same bed: the same classes.
    const plug = block(reader, 'component', 'Plug');
    for (const c of ['class=CoreGround', 'class=Asked ', 'ThoughtLit : ThoughtHeld', 'ToolsLit : ToolsHeld']) expect([c, plug.includes(c)]).toEqual([c, true]);
  });

  test('no kind is told apart by a lab\'s ore: the core\'s colours are ink, moss, line and pyrite', () => {
    const core = block(reader, 'component', 'CoreTray') + block(reader, 'component', 'Plug');
    const used = new Set([...core.matchAll(/(?:background-color|color)="([\w.]+)"/g)].map((m) => m[1]!));
    for (const c of used) expect([c, /^(ink|ink\.soft|ink\.faint|raised|sunk|line|line\.strong|kept|kept\.wash|moss)$/.test(c)]).toEqual([c, true]);
  });

  test('a step through the core touches no bed: nothing in a bed reads the turn you are on, and the line moves by a translate alone', () => {
    const tray = block(reader, 'component', 'CoreTray');
    const beds = contractBlock(tray, /^\s*for b in beds /);
    expect(beds.length).toBeGreaterThan(100);
    expect(beds).not.toContain('turnAt');
    expect(beds).not.toContain('hereTop');
    const line = tray.slice(tray.indexOf('if hereSpan > 0'));
    // (A class chosen by the window's width is not a step's: it is fixed while you read.)
    const computed = [...line.matchAll(/([\w-]+)=\(?(?:wide \?|`)/g)].map((m) => m[1]).filter((a) => a !== 'class');
    expect(computed).toEqual(['translate']);
    // The line's frame stands above the core, so no transform reaches past its foot (the page would scroll).
    expect(block(reader, 'style', 'HereV')).toContain('bottom="100%"');
    expect(block(reader, 'style', 'HereH')).toContain('right="100%"');
    // The beds and the line are in separate boxes: a moved sibling would restyle every bed through Exact's :has() rules.
    expect(tray.indexOf('testId="core"')).toBeLessThan(tray.indexOf('for b in beds key=b.key'));
    expect(tray.slice(tray.indexOf('testId="core"'), tray.indexOf('if hereSpan > 0'))).not.toContain('class=(wide ? HereV');
  });

  test('the bed you are on is washed through a window placed on it, never cut by a computed clip, and the ruled wash keeps the ground\'s phase', () => {
    const tray = block(reader, 'component', 'CoreTray');
    const wash = contractBlock(tray, /^\s*view .*testId="core-wash"/);
    expect(wash).not.toContain('clip-path');
    // The window: down an upright core by top and height, along one lying across by left and width.
    expect(wash).toContain('top=(wide ? pct(hereTop) : 0) height=(wide ? pct(hereSpan) : "100%") left=(wide ? 0 : pct(hereTop)) width=(wide ? "100%" : pct(hereSpan))');
    expect(wash).toMatch(/view position="absolute" overflow="hidden" testId="core-wash-bed"/);
    // Inside it the wash is the whole core, set back by the window's top, so its 4 px rules land on the ground's.
    expect(wash).toContain('top=(wide ? pct(-hereTop / hereSpan) : 0) height=(wide ? pct(1 / hereSpan) : "100%")');
    expect(wash).toContain('background-image="repeating-linear-gradient(0deg, ink.faint 0 1px, transparent 1px 4px)"');
    expect(block(reader, 'style', 'CoreGround')).toContain('background-image="repeating-linear-gradient(0deg, ink.faint 0 1px, transparent 1px 4px)"');
  });

  test('a bed is a plain box that takes a press, not a button, laid only when a pointer first comes to the core', () => {
    const tray = block(reader, 'component', 'CoreTray');
    expect(tray).toMatch(/view press=toTurn\(b\.first\) class=\(wide \? Bed : BedAcross\) /);
    expect(tray).not.toMatch(/button press=toTurn/);
    // The core opens painted (one element, the data module's stops), its beds unlaid; a pointer lays them.
    expect(tray).toContain('background-image=art.map(l => `linear-gradient(${wide ? "180deg" : "90deg"}, ${l})`).join(", ")');
    expect(tray).toMatch(/hover=arm\n[^\n]*testId="core"\n\s*if armedFor == id\n\s*for b in beds key=b\.key/);
    // Nothing else is laid a bed: a lit kind, a notch and a depth stamp are laid only where there is one.
    for (const f of ['beds.filter(x => x.thought > 0 and passes(show, "thought"))', 'beds.filter(x => x.tools > 0 and x.toolsOn)', 'beds.filter(x => x.failed > 0)', 'beds.filter(x => x.tick != "")'])
      expect([f, tray.includes(`for b in ${f} key=b.key`)]).toEqual([f, true]);
  });

  test('the turn readout counts on figure wheels a stamp\'s width apart: a step shows another figure and lays nothing out', () => {
    // The wheels are 7 px a figure: the stamp face's own counted advance.
    expect(stampWidth('0')).toBe(7);
    const head = block(reader, 'component', 'Reader');
    const readout = head.slice(head.indexOf('testId="reader-turn"') - 200, head.indexOf('text `of ${script.total}`'));
    expect(readout).toContain('view flex="none" position="relative" width=7 height=12');
    expect(readout).toContain('for f in [0, 1, 2, 3, 4, 5, 6, 7, 8, 9] key=f');
    // Only visibility follows the turn: no text, size or place does.
    expect(readout).toMatch(/text `\$\{f\}` class=Stamp[^\n]*position="absolute" top=0 left=0\n\s*visibility=\(turnAt/);
    expect(readout).toContain('aria-label=`turn ${turnAt + 1} of ${script.total}`');
  });
});

group('the text', () => {
  test('nothing in a turn is animated: only a new label arrives, and a key travels', () => {
    const head = block(reader, 'component', 'Reader');
    const turns = head.slice(head.indexOf('for t, j in script.turns.slice(from, to)'));
    expect(turns).not.toMatch(/\b(animation|transition)=/);
    const anims = [...head.matchAll(/\banimation=\(([^\n]*)\)/g)].map((m) => m[1]);
    expect(anims).toEqual(['still or tag != labelNew ? "none" : "labelIn 120ms cubic-bezier(0.23, 1, 0.32, 1) both"']);
  });

  test('asked and said are told apart without a card: asked heavier, under the core\'s solid ink rule; thought italic in moss; code and tool I/O telemetry on sunk', () => {
    const head = block(reader, 'component', 'Reader');
    expect(head).toMatch(/border-left="3px solid var\(--ink\)" max-width="35rem"\n[^\n]*\n\s*text t\.prompt markup="markdown" font-size=17 font-weight=500/);
    expect(head).toMatch(/text e\.body markup="markdown" font-size=16 line-height=1\.6/);
    expect(head).toMatch(/border-left="2px solid var\(--moss\)"[^\n]*\n\s*text "thought" class=Stamp color="moss"\n\s*text e\.body font-style="italic" font-size=15/);
    expect(head).toMatch(/text call\.input class=Fact[^\n]*\n\s*padding="8px 10px" background-color="sunk" border="1px solid var\(--line\)" border-radius=2/);
    expect(head).toMatch(/scroll max-height=320 padding="8px 10px" background-color="sunk" border="1px solid var\(--line\)" border-radius=2/);
  });
});

group('the pairs the Reader adds read', () => {
  test('stamps and figures on the core\'s tray, the log\'s lines and the label slot (sunk), and the open call (kept.wash)', () => {
    const t = tokens();
    for (const [text, ground, floor] of [['ink.soft', 'sunk', 60], ['ink', 'sunk', 75], ['ink', 'kept.wash', 75], ['moss', 'raised', 60], ['kept.ink', 'raised', 60]] as const) {
      for (const scheme of [0, 1] as const) {
        const lc = Math.abs(apcaLc(t[text]![scheme], t[ground]![scheme]));
        expect([text, ground, scheme, lc >= floor]).toEqual([text, ground, scheme, true]);
      }
    }
  });
});

// Exact unsets a computed style a row does not take and says so only in its journal: the core's wash was cut to its
// bed by a computed `clip-path: inset(…)`, which was refused, so every bed was washed and no test saw it. The field's
// probe now reads the journal (a journey expects it empty on every route), and no contract binds a clip but a path.
group('what Exact refuses is never shipped silently', () => {
  test('the probe names each refusal the runtime journals, once and without its time, and nothing else', async () => {
    const { refusedStyles } = await import('../lib/field/sources');
    expect(refusedStyles(undefined)).toBe('');
    expect(refusedStyles([])).toBe('');
    const journal = [
      't=120 invalid clip-path value "inset(0% 0 94.878% 0)"; unset',
      't=130 invalid clip-path value "inset(0% 0 94.878% 0)"; unset',
      't=140 site 296: clip-path trapped Trap(x { pc: 4 }); unset',
      't=150 unset padding-right: "-7px" is not a value it takes',
      't=160 canvas2d: a frame was late',
      't=170 request 4 (sift) answered',
    ];
    expect(refusedStyles(journal)).toBe([
      'invalid clip-path value "inset(0% 0 94.878% 0)"; unset',
      'site 296: clip-path trapped Trap(x { pc: 4 }); unset',
      'unset padding-right: "-7px" is not a value it takes',
    ].join(' | '));
  });

  test('no contract binds a clip but a path (Exact refuses a computed clip-path that is not `path()`, `url()` or `none`)', () => {
    for (const f of readdirSync(UI).filter((f) => f.endsWith('.contract') && !f.endsWith('.test.contract'))) {
      const bad = [...read(f).matchAll(/clip-path=(?!"path\(|"none"|"url\()[^\s]*/g)].map((m) => m[0]);
      expect([f, bad]).toEqual([f, []]);
    }
  });

  test('a journey reads the probe for refusals on the pan, a sift, a conversation\'s core (wide and narrow) and the assay', () => {
    const journeys = read('app.test.contract');
    expect(journeys.match(/expect state probed\.refused == ""/g)?.length).toBeGreaterThanOrEqual(2);
    expect(read('shapes.contract')).toMatch(/shape FieldProbe\n(?:  [^\n]*\n)*  refused: string\n/);
  });
});
