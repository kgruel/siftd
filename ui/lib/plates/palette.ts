// The plates' colours, Day (concrete) and Night (the cyanotype bath), copied from app.tamber:
// a draw cannot read a token, only its canvas's `currentColor`. tests/plates.test.ts
// holds this table equal to app.tamber. Hue is the lab; ink and hatch are kinds;
// `kept` is the dividend or a selection. Nothing here is red for failure.
import { p3Pushed } from '../field/palette';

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
  /** Structural borders: a slab's edge, a boxed key's. */
  lineStrong: string;
  kept: string;
  /** Pyrite safe for small text on page and raised. */
  keptInk: string;
  keptWash: string;
  /** The living accent: text and hairlines only, never a data fill. */
  moss: string;
  /** The one cast colour: a lifted slab's hard offset (Night: a plate edge). */
  shadow: string;
  /** By ore token: `ore.clay` and so on. */
  ores: Record<string, string>;
}

export const TOKENS = {
  page: ['#e3e5df', '#0b1421'],
  raised: ['#f2f3ee', '#121f31'],
  sunk: ['#d8dbd3', '#070e18'],
  ink: ['#131f2e', '#eaf0f6'],
  'ink.soft': ['#3d4b5c', '#becde1'],
  'ink.mute': ['#586573', '#a8bbd3'],
  'ink.faint': ['#8b949e', '#415978'],
  line: ['#bdc3ba', '#213552'],
  'line.soft': ['#cdd2ca', '#17273e'],
  'line.strong': ['#131f2e', '#406291'],
  kept: ['#ad7408', '#f4be42'],
  'kept.ink': ['#7d5402', '#f4be42'],
  'kept.wash': ['#e8dfc5', '#2a2715'],
  moss: ['#4a6718', '#9edcae'],
  shadow: ['#131f2e', '#040810'],
  'ore.clay': ['#bc533b', '#e6836b'],
  'ore.jade': ['#1d716b', '#54c6bd'],
  'ore.lapis': ['#2658a8', '#61a2ea'],
  'ore.slate': ['#6f7e8d', '#77889b'],
} as const satisfies Record<string, readonly [string, string]>;

/**
 * Night's ores and pyrite in Display-P3: each token's OKLCH lightness and hue, its chroma
 * pushed past sRGB (lib/field/palette.ts `p3Pushed`, the field's own rule), so a plate's
 * lab and the field's grain are one colour. Used only on a canvas whose bitmap is P3
 * (`color-space="display-p3"`); elsewhere the sRGB hex is drawn.
 */
export const P3_DARK: Record<string, string> = Object.fromEntries(
  (['ore.clay', 'ore.jade', 'ore.lapis', 'ore.slate', 'kept'] as const).map((k) => [k, p3Pushed(TOKENS[k][1])]),
);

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
    line: t('line'), lineSoft: t('line.soft'), lineStrong: t('line.strong'),
    kept: wide('kept', t('kept')), keptInk: t('kept.ink'), keptWash: t('kept.wash'),
    moss: t('moss'), shadow: t('shadow'),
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
