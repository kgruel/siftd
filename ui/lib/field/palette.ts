// The field's colours, light and dark. A draw cannot read a token (a canvas sees
// only its own `currentColor`), so the tokens the field paints with are copied
// here from app.tamber, and tests/field.test.ts holds the two equal.
//
// Grain colours are the lab's ore. Dark mode also carries a Display-P3 form of
// each ore ("minerals under ultraviolet"): the same hue pushed past sRGB. It is
// used only when the canvas's bitmap is P3 (see draw.ts); otherwise the sRGB
// hex is drawn.

/** The tokens the field draws with, in this order in LIGHT and DARK. */
export const TOKENS = [
  'ore.clay', 'ore.jade', 'ore.lapis', 'ore.slate',
  'ink', 'ink.soft', 'ink.mute', 'ink.faint', 'line', 'line.soft', 'kept', 'kept.wash', 'page', 'raised', 'sunk',
] as const;
export type Token = typeof TOKENS[number];

export const LIGHT: Record<Token, string> = {
  'ore.clay': '#b25a3e', 'ore.jade': '#2f7d61', 'ore.lapis': '#3f63ad', 'ore.slate': '#7a7365',
  ink: '#1c1a16', 'ink.soft': '#4f4a40', 'ink.mute': '#686152', 'ink.faint': '#a39c8b',
  line: '#d6cfbf', 'line.soft': '#e4decf', kept: '#8f5f10', 'kept.wash': '#efe1c1',
  page: '#f3efe6', raised: '#fbf8f1', sunk: '#e9e4d7',
};
export const DARK: Record<Token, string> = {
  'ore.clay': '#dc8d70', 'ore.jade': '#6fc3a0', 'ore.lapis': '#8aa9ea', 'ore.slate': '#a39c8b',
  ink: '#e9e4d8', 'ink.soft': '#bdb6a6', 'ink.mute': '#979080', 'ink.faint': '#5e584c',
  line: '#2c2922', 'line.soft': '#1f1d18', kept: '#e2ad4e', 'kept.wash': '#2b2211',
  page: '#11100d', raised: '#191712', sunk: '#0b0a08',
};

/** The ores in grain-colour order: a grain's colour index is its place here. */
export const ORES = ['ore.clay', 'ore.jade', 'ore.lapis', 'ore.slate'] as const;
export const COLOURS = ORES.length;
export const oreIndex = (ore: string): number => {
  const i = (ORES as readonly string[]).indexOf(ore);
  return i < 0 ? 3 : i;
};

/** Dark ores in Display-P3: each sRGB ore, its chroma pushed past the sRGB gamut, the hue kept. */
export const DARK_P3: readonly string[] = [
  'color(display-p3 0.92 0.53 0.40)',
  'color(display-p3 0.36 0.82 0.62)',
  'color(display-p3 0.50 0.65 0.98)',
  'color(display-p3 0.64 0.61 0.55)',
];

const hex = (h: string): [number, number, number] => [parseInt(h.slice(1, 3), 16), parseInt(h.slice(3, 5), 16), parseInt(h.slice(5, 7), 16)];
export const rgba = (h: string, a: number) => {
  const [r, g, b] = hex(h);
  return `rgba(${r}, ${g}, ${b}, ${Math.round(a * 1000) / 1000})`;
};

/** Alpha is drawn in this many steps, so a frame sets at most COLOURS * ALPHAS fill styles per shape. */
export const ALPHAS = 8;

export interface Paint {
  dark: boolean;
  p3: boolean;
  /** Per colour * ALPHAS + alpha step: the fill. */
  fills: string[];
  /** Per colour: the streak (35%), and the solid ore. */
  streak: string[];
  ore: string[];
  /** The tokens by name. */
  t: Record<Token, string>;
  /** Threads, combs, ruler: hairline inks. */
  thread: string;
  comb: string;
  combLit: string;
  wash: string;
  glint: string;
  /** A bead's thin darker rim in light mode. */
  rim: string;
  tick: string;
  /** Plate trails by colour and weight step (3 steps): `trail[c * 3 + w]`. */
  trail: string[];
}

const cache = new Map<string, Paint>();

/** Every style a draw needs for one scheme, built once. */
export function paint(dark: boolean, p3 = false): Paint {
  const key = `${dark}:${p3}`;
  const hit = cache.get(key);
  if (hit) return hit;
  const t = dark ? DARK : LIGHT;
  const fills: string[] = [], streak: string[] = [], ore: string[] = [], trail: string[] = [];
  ORES.forEach((o, c) => {
    const h = t[o];
    for (let s = 0; s < ALPHAS; s++) {
      const a = (s + 1) / ALPHAS;
      fills.push(dark && p3 ? DARK_P3[c]!.replace(')', ` / ${a.toFixed(3)})`) : rgba(h, a));
    }
    streak.push(rgba(h, 0.35));
    ore.push(dark && p3 ? DARK_P3[c]! : h);
    // Trails: alpha 0.3 + 0.6 * sqrt(share), in three steps.
    for (const a of [0.35, 0.6, 0.85]) trail.push(rgba(h, a));
  });
  const p: Paint = {
    dark, p3, fills, streak, ore, t, trail,
    thread: rgba(t['ink.faint'], dark ? 0.5 : 0.85),
    comb: rgba(t.line, 1),
    combLit: rgba(t['ink.soft'], 0.9),
    wash: rgba(t.kept, dark ? 0.16 : 0.12),
    glint: dark ? 'rgba(255, 246, 228, 0.55)' : 'rgba(255, 255, 255, 0.5)',
    rim: 'rgba(28, 26, 22, 0.28)',
    tick: rgba(t['ink.soft'], 1),
  };
  cache.set(key, p);
  return p;
}

/** Whether a resolved `currentColor` (the canvas's `color`, the ink token) is the dark scheme's: light ink. */
export function darkFromInk(serialised: string): boolean {
  const m = /^#([0-9a-f]{6})/i.exec(serialised);
  let r = 0, g = 0, b = 0;
  if (m) [r, g, b] = hex(`#${m[1]}`);
  else {
    const n = /rgba?\((\d+(?:\.\d+)?),\s*(\d+(?:\.\d+)?),\s*(\d+(?:\.\d+)?)/.exec(serialised);
    if (n) { r = +n[1]!; g = +n[2]!; b = +n[3]!; }
    else {
      const c = /color\(srgb ([\d.]+) ([\d.]+) ([\d.]+)/.exec(serialised);
      if (c) { r = +c[1]! * 255; g = +c[2]! * 255; b = +c[3]! * 255; }
    }
  }
  return 0.2126 * r + 0.7152 * g + 0.0722 * b > 128;
}
