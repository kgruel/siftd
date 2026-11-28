// The plates' colours, light (paper) and dark (obsidian), copied from app.tamber:
// a draw cannot read a token, only its canvas's `currentColor`. tests/plates.test.ts
// holds this table equal to app.tamber. Hue is the lab; ink and hatch are kinds;
// `kept` is the dividend or a selection. Nothing here is red for failure.

export interface Palette {
  dark: boolean;
  page: string;
  raised: string;
  sunk: string;
  ink: string;
  inkSoft: string;
  inkMute: string;
  inkFaint: string;
  line: string;
  lineSoft: string;
  kept: string;
  keptWash: string;
  /** By ore token: `ore.clay` and so on. */
  ores: Record<string, string>;
}

export const TOKENS = {
  page: ['#f3efe6', '#11100d'],
  raised: ['#fbf8f1', '#191712'],
  sunk: ['#e9e4d7', '#0b0a08'],
  ink: ['#1c1a16', '#e9e4d8'],
  'ink.soft': ['#4f4a40', '#bdb6a6'],
  'ink.mute': ['#686152', '#979080'],
  'ink.faint': ['#a39c8b', '#5e584c'],
  line: ['#d6cfbf', '#2c2922'],
  'line.soft': ['#e4decf', '#1f1d18'],
  kept: ['#8f5f10', '#e2ad4e'],
  'kept.wash': ['#efe1c1', '#2b2211'],
  'ore.clay': ['#b25a3e', '#dc8d70'],
  'ore.jade': ['#2f7d61', '#6fc3a0'],
  'ore.lapis': ['#3f63ad', '#8aa9ea'],
  'ore.slate': ['#7a7365', '#a39c8b'],
} as const satisfies Record<string, readonly [string, string]>;

/**
 * The dark ores in Display-P3, a little further from grey than sRGB can go: the
 * owner's "minerals under ultraviolet". Used only on a canvas whose bitmap is P3
 * (`color-space="display-p3"`); elsewhere the sRGB hex is drawn.
 */
export const P3_DARK: Record<string, string> = {
  'ore.clay': 'color(display-p3 0.858 0.550 0.403)',
  'ore.jade': 'color(display-p3 0.452 0.770 0.618)',
  'ore.lapis': 'color(display-p3 0.537 0.658 0.944)',
  'ore.slate': 'color(display-p3 0.634 0.613 0.552)',
  kept: 'color(display-p3 0.885 0.680 0.169)',
};

export const ORE_TOKENS = ['ore.clay', 'ore.jade', 'ore.lapis', 'ore.slate'] as const;

const cache = new Map<string, Palette>();

export function palette(dark: boolean, p3 = false): Palette {
  const key = `${dark}${p3}`;
  let p = cache.get(key);
  if (p) return p;
  const i = dark ? 1 : 0;
  const t = (k: keyof typeof TOKENS) => TOKENS[k][i];
  const wide = (k: string, fallback: string) => (dark && p3 && P3_DARK[k] ? P3_DARK[k]! : fallback);
  p = {
    dark,
    page: t('page'), raised: t('raised'), sunk: t('sunk'),
    ink: t('ink'), inkSoft: t('ink.soft'), inkMute: t('ink.mute'), inkFaint: t('ink.faint'),
    line: t('line'), lineSoft: t('line.soft'),
    kept: wide('kept', t('kept')), keptWash: t('kept.wash'),
    ores: Object.fromEntries(ORE_TOKENS.map((o) => [o, wide(o, t(o))])),
  };
  cache.set(key, p);
  return p;
}

/** An ore token's colour, or the soft ink for anything that is not an ore. */
export const oreColour = (p: Palette, ore: string | null | undefined) => (ore && p.ores[ore]) || p.inkSoft;

const hex = (h: string) => [parseInt(h.slice(1, 3), 16), parseInt(h.slice(3, 5), 16), parseInt(h.slice(5, 7), 16)] as const;

/** `#rrggbb` at an alpha, as `rgba()`. A P3 colour keeps its space and takes the alpha after a slash. */
export function alpha(colour: string, a: number): string {
  const x = Math.max(0, Math.min(1, a));
  if (colour.startsWith('color(')) return `${colour.slice(0, -1)} / ${x.toFixed(3)})`;
  const [r, g, b] = hex(colour);
  return `rgba(${r}, ${g}, ${b}, ${x.toFixed(3)})`;
}

/** Whether the canvas's resolved `currentColor` (its `color="ink"`) is the dark scheme's light ink. */
export function darkFromInk(serialised: string): boolean {
  let r = 0, g = 0, b = 0;
  const m = /^#([0-9a-f]{6})/i.exec(serialised);
  if (m) [r, g, b] = hex(`#${m[1]}`);
  else {
    const n = /rgba?\(\s*(\d+)[,\s]+(\d+)[,\s]+(\d+)/.exec(serialised);
    if (n) { r = +n[1]!; g = +n[2]!; b = +n[3]!; }
  }
  return 0.2126 * r + 0.7152 * g + 0.0722 * b > 128;
}
