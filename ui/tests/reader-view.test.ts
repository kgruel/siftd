import { describe as group, expect, test } from 'bun:test';
import { readFileSync, readdirSync } from 'node:fs';
import { join } from 'node:path';
import { contractBlock } from './fixtures';
import { MONO_EM, stampWidth, STAMP_PX } from '../lib/type';

const UI = join(import.meta.dir, '..');
const read = (p: string) => readFileSync(join(UI, p), 'utf8');
const reader = read('reader.contract');

function block(src: string, kind: string, name: string): string {
  const at = src.search(new RegExp(`\\n${kind} ${name}\\b`));
  if (at < 0) throw new Error(`no ${kind} ${name}`);
  const rest = src.slice(at + 1);
  const end = rest.slice(1).search(/\n(component|style|fn|keyframes|use) /);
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

const OWN_KEYS = ['LayerKey', 'StepKey', 'LineKey'];

group('the slab and its keys', () => {
  test('the conversation is one slab, lifted by the shared recipe, and that is the only offset in the Reader', () => {
    expect(reader.match(/class=Slab\b/g)).toHaveLength(1);
    expect(reader).toMatch(/column flex="1 1 0px"[^\n]*\n\s*class=Slab background-color="raised" border="1\.5px solid var\(--line\.strong\)" border-radius=3/);
    for (const m of reader.matchAll(/box-shadow=("[^"]*"|\([^\n]*\))/g)) {
      const s = m[1]!;
      const ok = /^\(down[^)]*\? "0px 0px 0 var\(--key\.edge\)" : "2px 2px 0 var\(--key\.edge\)"\)$/.test(s)
        || s.includes('inset 3px 0 0 var(--kept)') || s === '"inset 0 0 0 1px kept"'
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
    expect(block(reader, 'component', 'LayerKey')).toContain('translate=(down or on ? "2px 2px" : "0px 0px")');
    expect(block(reader, 'component', 'StepKey')).toContain('translate=(down or off ? "2px 2px" : "0px 0px")');
  });

  test('every pressable in the Reader is a key or a flat line of the log, never a flat stamp or a platform symbol', () => {
    expect(reader).not.toContain('image "symbol:');
    expect(reader).not.toMatch(/button [^\n]*class=Stamp/);
    expect(reader).not.toMatch(/link [^\n]*class=Stamp/);
    for (const use of ['tid="reader-prev"', 'tid="reader-next"', 'tid="back"', 'tid="layer-words"', 'tid=`layer-${l.key}`', 'tid=`sift-${tag.name}`', 'tid=`unlabel-${tag.name}`', 'tid="export"'])
      expect([use, reader.includes(use)]).toEqual([use, true]);
    expect(reader).toMatch(/StepKey\(glyph="up"[^\n]*tid="reader-prev"/);
    expect(reader).toMatch(/KeyGlyph\(glyph="shut"[^\n]*tid="back"[^\n]*press=leave\)/);
    expect(reader).toMatch(/KeySwitch\(label=tag\.said[^\n]*tid=`sift-\$\{tag\.name\}`/);
  });

  test('no lab\'s ore is chrome in the Reader, and nothing is red for failure: a lab\'s colour comes from the data alone', () => {
    expect(reader).not.toMatch(/"ore\.(clay|jade|lapis|slate)"/);
    expect(reader).toContain('color=head.ore');
    const badges = [...reader.matchAll(/^\s*text (?:`\$\{grouped\([te]\.failed\)\} failed`|"failed") class=Stamp[^\n]*\bcolor="([^"]+)"/gm)];
    expect(badges.map((badge) => badge[1])).toEqual(['ink.soft', 'ink.soft', 'ink']);
  });

  test('nothing a person reads in the Reader is under 11 px', () => {
    for (const m of reader.matchAll(/font-size=(\d+(?:\.\d+)?)/g)) expect([m[0], Number(m[1]) >= 11]).toEqual([m[0], true]);
    for (const line of reader.split('\n').filter((l) => /class=Meta\b/.test(l))) expect([line.trim(), /font-size=(1[1-9]|[2-9]\d)/.test(line)]).toEqual([line.trim(), true]);
    expect(STAMP_PX).toBeGreaterThanOrEqual(11);
  });

  test('a stamp after Martian Mono starts on a whole pixel: every run of it that sets a stamp\'s x is in a box of whole pixels', () => {
    expect(reader).toContain('fn monoBox(s: string, px: number): number = ceil(s.length * 0.65 * px)');
    expect(MONO_EM).toBe(0.65);
    expect(reader.match(/view flex="none" width=monoBox\(grouped\(l\.count\), 11\)\n\s*text grouped\(l\.count\) class=Fact font-size=11 /g)).toHaveLength(1);
    expect(reader).not.toMatch(/\n\s*text l\.name\n\s*text grouped\(l\.count\)/);
    expect(reader).toMatch(/view flex="none" width=monoBox\(grouped\(total\), 12\)\n\s*text grouped\(total\) class=Fact[^\n]*testId="core-total"\n\s*text \(total == 1 \? "turn" : "turns"\) class=Stamp/);
    const head = block(reader, 'component', 'Reader');
    // A turn's time stands before a stamp when its prompt was pasted.
    expect(head).toMatch(/view flex="none" width=monoBox\(t\.when, 11\) aria-hidden=true\n\s*text t\.when class=Meta font-size=11[^\n]*\n\s*if opensPasted\(t\.pieces\)\n\s*text "pasted" class=Stamp/);
    // The head's facts are one run of Martian Mono, with no stamp in it to be set soft.
    const facts = contractBlock(head, /^\s*view .*testId="reader-facts"/);
    expect(facts.length).toBeGreaterThan(500);
    expect(facts).not.toMatch(/class=Stamp|Key\(/);
    // Each brings its dot, and the box cuts the one that would begin a line: the row starts one dot's width before it.
    expect(facts).toMatch(/^\s*view overflow="hidden"[^\n]*\n\s*row [^\n]*margin=\(wide \? `0 0 0 \$\{0 - factDot\(\)\}px` : "0"\)/);
    expect(facts.match(/HeadFact\(dotted=wide\)/g)).toHaveLength(8);
    expect(head).toMatch(/text tag\.lead class=Meta font-size=11 [^\n]*width=monoBox\(tag\.lead, 11\)/);
    expect(facts).not.toContain('"·"');
    expect(block(reader, 'component', 'HeadFact')).toContain('text "·" color="ink.mute" flex="none" width=factDot()');
    expect(reader).toContain('left=(wide ? "auto" : `round(nearest, calc(${b.top * 100}% - ${b.tick.length * 3.5}px), 1px)`)');
    expect(stampWidth('10') / 2).toBe(2 * 3.5);
  });

  test('a key with nothing to show is not drawn, and what is on is never out of sight: a kind that passes keeps the second row open', () => {
    const head = block(reader, 'component', 'Reader');
    expect(head).toContain('for l in script.layers.filter(l => not oneKind(l.key) and l.count > 0) key=l.key');
    expect(head).toContain('derive kinds = script.layers.filter(l => oneKind(l.key) and l.count > 0)');
    expect(head).toContain('derive kindOn = kinds.filter(l => l.on).length > 0');
    expect(head).toContain('derive moreOn = xrayOpen or kindOn or (not wide and shown != "")');
    expect(head).toMatch(/if moreOn or \(more and [^\n]*\n\s*row [^\n]*testId="head-more"/);
    // Every layer is in one of the two rows.
    expect(block(reader, 'fn', 'oneKind').trim()).toBe('fn oneKind(key: string): bool = key != "thought" and key != "calls" and key != "failed"');
    expect(block(reader, 'component', 'LayerKey')).not.toContain('disabled');
  });

  test('one key leads: RESUME, and in the ink; it stays raised, so it is not read as a key that is on', () => {
    expect([...reader.matchAll(/LineKey\(label="([^"]+)"[^\n]*lead=(true|false)/g)].filter((m) => m[2] === 'true').map((m) => m[1])).toEqual(['resume']);
    const key = block(reader, 'component', 'LineKey');
    expect(key).toContain('background-color=(lead ? "key.on" : "raised") color=(lead ? "key.on.ink" : "ink.soft")');
    expect(key).toContain('translate=(down ? "2px 2px" : "0px 0px")');
  });

  test('pyrite in the Reader is the turn you are at in the column, a word that was found, the open call and the tag field in use: no caption, no turn\'s number, no place in the pan', () => {
    const inked = reader.split('\n').filter((line) => /"kept\.ink"/.test(line)).map((line) => line.match(/testId=["`]([\w-]+)/)?.[1] ?? line.trim().slice(0, 40));
    expect(inked).toEqual(['match-said', 'fold-match-']);
    expect(reader).toContain('color=(turnAt == start + j ? "ink" : "ink.soft") white-space="nowrap" role="heading"');
  });
});

group('the core', () => {
  const fnBody = (name: string) => block(reader, 'fn', name);
  const styleImage = (name: string) => block(reader, 'style', name).match(/background-image="([^"]*)"/)?.[1] ?? '';
  const hatch = (name: string, ink: string) => fnBody(name).match(/= `(.*)`/)![1]!.replaceAll('${ink}', ink);

  test('one hatch alphabet: the core\'s ground and lit kinds, the plugs and the layer keys\' swatches draw the same hatches', () => {
    expect(styleImage('CoreGround')).toBe(hatch('saidHatch', 'ink.faint'));
    expect(styleImage('ThoughtLit')).toBe(hatch('thoughtHatch', 'moss'));
    expect(styleImage('ToolsLit')).toBe(hatch('toolsHatch', 'ink.soft'));
    expect(styleImage('OverThought')).toBe(hatch('thoughtHatch', 'moss'));
    expect(styleImage('OverTools')).toBe(hatch('toolsHatch', 'ink.soft'));
    const swatch = fnBody('swatchOf');
    expect(reader).toContain('border-top="2px solid var(--ink)" background-image=saidHatch("ink.faint") aria-hidden=true\n');
    expect(swatch).toContain('thoughtHatch(on ? "key.on.ink" : "moss")');
    expect(swatch).toContain('toolsHatch(on ? "key.on.ink" : "ink.soft")');
    expect(swatch).toContain('failHatch(on ? "key.on.ink" : "ink")');
    expect(block(reader, 'style', 'Asked')).toContain('background-color="ink"');
    for (const s of ['ThoughtHeld', 'ToolsHeld']) expect([s, block(reader, 'style', s).includes('background-image')]).toEqual([s, false]);
    expect(block(reader, 'component', 'CoreTray')).toContain('background-image=failHatch("ink")');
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
    const computed = [...line.matchAll(/([\w-]+)=\(?(?:wide \?|`)/g)].map((m) => m[1]).filter((a) => a !== 'class');
    expect(computed).toEqual(['translate']);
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
    expect(wash).toContain('top=(wide ? pct(hereTop) : 0) height=(wide ? pct(hereSpan) : "100%") left=(wide ? 0 : pct(hereTop)) width=(wide ? "100%" : pct(hereSpan))');
    expect(wash).toMatch(/view position="absolute" overflow="hidden" testId="core-wash-bed"/);
    expect(wash).toContain('top=(wide ? pct(-hereTop / hereSpan) : 0) height=(wide ? pct(1 / hereSpan) : "100%")');
    expect(wash).toContain('background-image="repeating-linear-gradient(0deg, ink.faint 0 1px, transparent 1px 4px)"');
    expect(block(reader, 'style', 'CoreGround')).toContain('background-image="repeating-linear-gradient(0deg, ink.faint 0 1px, transparent 1px 4px)"');
  });

  test('a bed is a plain box that takes a press, not a button, laid only when a pointer first comes to the core', () => {
    const tray = block(reader, 'component', 'CoreTray');
    expect(tray).toMatch(/view press=toTurn\(b\.first\) class=\(wide \? Bed : BedAcross\) /);
    expect(tray).not.toMatch(/button press=toTurn/);
    expect(tray).toContain('background-image=art.map(l => `linear-gradient(${wide ? "180deg" : "90deg"}, ${l})`).join(", ")');
    expect(tray).toMatch(/hover=arm\n[^\n]*testId="core"\n\s*if armedFor == id\n\s*for b in beds key=b\.key/);
    for (const f of ['beds.filter(x => x.thought > 0 and passes(show, "thought"))', 'beds.filter(x => x.tools > 0 and x.toolsOn)', 'beds.filter(x => x.failed > 0)', 'beds.filter(x => x.tick != "")'])
      expect([f, tray.includes(`for b in ${f} key=b.key`)]).toEqual([f, true]);
  });

  test('the column of turns says which one you are at, since the head does not', () => {
    const tray = block(reader, 'component', 'CoreTray');
    expect(tray).toContain('aria-label=(total == 0 ? "Turns" : `${grouped(total)} ${total == 1 ? "turn" : "turns"}. You are at turn ${grouped(turnAt + 1)}`) testId="core"');
    expect(block(reader, 'component', 'Reader')).not.toContain('"turn" class=Stamp');
  });
});

group('the text', () => {
  test('a turn gone to is the one the page module then finds at its reading line, however short it is', () => {
    const line = Number(read('modules/web/index.js').match(/const LINE = (\d+)/)![1]);
    const turn = reader.split('\n').find((l) => l.includes('column id=`turn-${start + j}`'))!;
    const [margin, least] = ['scroll-margin-top', 'min-height'].map((a) => Number(turn.match(new RegExp(`${a}=(\\d+)`))![1]));
    expect(margin! + least!).toBeGreaterThan(line);
  });

  test('nothing in a turn is animated: only a new label arrives, a wait worth saying is said, and a key travels', () => {
    const head = block(reader, 'component', 'Reader');
    const turns = head.slice(head.indexOf('for t, j in script.turns.slice(start, to)'));
    expect(turns).not.toMatch(/\b(animation|transition)=/);
    const anims = [...head.matchAll(/\banimation=\(([^\n]*)\)/g)].map((m) => m[1]);
    expect(anims).toEqual(['still or tag.name != labelNew ? "none" : "labelIn 120ms cubic-bezier(0.23, 1, 0.32, 1) both"', 'still ? "none" : "comeLate 300ms linear both"']);
  });

  test('asked and said are told apart without a card: asked heavier, under the core\'s solid ink rule; thought italic in moss; code and tool I/O telemetry on sunk', () => {
    const head = block(reader, 'component', 'Reader');
    expect(head).toMatch(/border-left="3px solid var\(--ink\)" max-width="35rem"\n[^\n]*\n\s*if t\.pieces\.length == 0\n\s*text t\.prompt markup="markdown" white-space="pre-wrap" data-moment=t\.moment font-size=17 font-weight=500/);
    // What was pasted has a caption, and is no louder than a reply: it is not what the person said.
    expect(head).toMatch(/text "pasted" class=Stamp color="ink\.soft"\n\s*text p\.text markup="markdown" white-space="pre-wrap" data-moment=p\.moment font-size=16 line-height/);
    expect(head).toMatch(/text e\.body markup="markdown" white-space="pre-wrap" data-moment=e\.moment font-size=16 line-height=1\.6/);
    expect(head).toMatch(/border-left="2px solid var\(--moss\)"[^\n]*\n\s*text "thought" class=Stamp color="moss"\n\s*text e\.body data-moment=e\.moment font-style="italic" font-size=15/);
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
