// The field's colours, Day (concrete) and Night (the cyanotype bath). A draw cannot read a token (a canvas sees
// only its own `currentColor`), so the tokens the field paints with are copied
// here from app.tamber, and tests/field.test.ts holds the two equal.
//
// Grain colours are the lab's ore, one ramp a lab (RAMPS). Dark mode also carries
// a Display-P3 form of each ramp ("minerals under ultraviolet"): the same
// lightness and hue, its chroma pushed past sRGB (RAMPS_P3_DARK), and the kept pyrite likewise
// (KEPT_P3_DARK). It is drawn
// only when the canvas's bitmap is P3 (draw.ts asks the canvas); otherwise the
// sRGB ramp is drawn.

/** The tokens the field draws with, in this order in LIGHT and DARK. */
export const TOKENS = [
  'ore.clay', 'ore.jade', 'ore.lapis', 'ore.slate',
  'ink', 'ink.soft', 'ink.mute', 'ink.faint', 'line', 'line.soft', 'line.strong', 'kept', 'kept.ink', 'kept.wash', 'moss', 'shadow',
  'page', 'raised', 'sunk',
] as const;
export type Token = typeof TOKENS[number];

export const LIGHT: Record<Token, string> = {
  'ore.clay': '#bc533b', 'ore.jade': '#1d716b', 'ore.lapis': '#2658a8', 'ore.slate': '#6f7e8d',
  ink: '#131f2e', 'ink.soft': '#3d4b5c', 'ink.mute': '#586573', 'ink.faint': '#8b949e',
  line: '#bdc3ba', 'line.soft': '#cdd2ca', 'line.strong': '#131f2e', kept: '#ad7408', 'kept.ink': '#7d5402', 'kept.wash': '#e8dfc5',
  moss: '#4a6718', shadow: '#131f2e',
  page: '#e3e5df', raised: '#f2f3ee', sunk: '#d8dbd3',
};
export const DARK: Record<Token, string> = {
  'ore.clay': '#e6836b', 'ore.jade': '#54c6bd', 'ore.lapis': '#61a2ea', 'ore.slate': '#77889b',
  ink: '#eaf0f6', 'ink.soft': '#becde1', 'ink.mute': '#a8bbd3', 'ink.faint': '#415978',
  line: '#213552', 'line.soft': '#17273e', 'line.strong': '#406291', kept: '#f4be42', 'kept.ink': '#f4be42', 'kept.wash': '#2a2715',
  moss: '#9edcae', shadow: '#040810',
  page: '#0b1421', raised: '#121f31', sunk: '#070e18',
};

/** The ores in grain-colour order: a grain's colour index is its place here. */
export const ORES = ['ore.clay', 'ore.jade', 'ore.lapis', 'ore.slate'] as const;
export const COLOURS = ORES.length;
export const oreIndex = (ore: string): number => {
  const i = (ORES as readonly string[]).indexOf(ore);
  return i < 0 ? 3 : i;
};

const hex = (h: string): [number, number, number] => [parseInt(h.slice(1, 3), 16), parseInt(h.slice(3, 5), 16), parseInt(h.slice(5, 7), 16)];

// ---- One colour ramp a lab ----------------------------------------------------------------------
// Hue is the lab, everywhere: a bead, a stratum and a crest jewel of one lab are drawn from one
// ramp, its ore token as the base (the list's lab mark is the same colour), a lighter tint (a
// stratum's top, dark mode's lit rims and crest) and a deeper shade (a stratum's base, light mode's
// rims and crest). The tint and the shade move the ore's lightness in OKLCH and keep its hue and
// chroma (chroma only gives way where sRGB runs out), so no step of a ramp whitens toward cream or
// slides toward another lab. Dark mode's light is added beneath a stone (draw.ts), never on it.

const lin = (u: number) => (u <= 0.04045 ? u / 12.92 : ((u + 0.055) / 1.055) ** 2.4);
const gam = (u: number) => (u <= 0.0031308 ? 12.92 * u : 1.055 * u ** (1 / 2.4) - 0.055);

/** An sRGB hex as OKLCH: [L 0..1, C, H degrees]. */
export function oklchOf(h: string): [number, number, number] {
  const [r, g, b] = hex(h).map((v) => lin(v / 255)) as [number, number, number];
  const l = Math.cbrt(0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b);
  const m = Math.cbrt(0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b);
  const s = Math.cbrt(0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b);
  const L = 0.2104542553 * l + 0.793617785 * m - 0.0040720468 * s;
  const A = 1.9779984951 * l - 2.428592205 * m + 0.4505937099 * s;
  const B = 0.0259040371 * l + 0.7827717662 * m - 0.808675766 * s;
  const H = (Math.atan2(B, A) * 180) / Math.PI;
  return [L, Math.hypot(A, B), H < 0 ? H + 360 : H];
}

/** OKLCH to linear sRGB (unclamped). */
function linearOf(L: number, C: number, H: number): [number, number, number] {
  const A = C * Math.cos((H * Math.PI) / 180), B = C * Math.sin((H * Math.PI) / 180);
  const l = (L + 0.3963377774 * A + 0.2158037573 * B) ** 3;
  const m = (L - 0.1055613458 * A - 0.0638541728 * B) ** 3;
  const s = (L - 0.0894841775 * A - 1.291485548 * B) ** 3;
  return [
    4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s,
    -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s,
    -0.0041960863 * l - 0.7034186147 * m + 1.707614701 * s,
  ];
}
const inGamut = (v: readonly number[]) => v.every((x) => x >= -1e-4 && x <= 1 + 1e-4);

/** OKLCH as an sRGB hex: the hue and lightness kept, the chroma reduced only as far as sRGB needs. */
export function hexOfOklch(L: number, C: number, H: number): string {
  let c = C;
  if (!inGamut(linearOf(L, c, H))) {
    let lo = 0, hi = C;
    for (let k = 0; k < 24; k++) { const mid = (lo + hi) / 2; if (inGamut(linearOf(L, mid, H))) lo = mid; else hi = mid; }
    c = lo;
  }
  return `#${linearOf(L, c, H).map((x) => Math.round(gam(Math.min(1, Math.max(0, x))) * 255).toString(16).padStart(2, '0')).join('')}`;
}

/** How far a ramp's tint and shade move from its ore in OKLCH lightness (and the chroma they keep). */
export const RAMP_STEP = {
  light: { tint: 0.075, tintC: 0.95, shade: -0.06, shadeC: 1 },
  dark: { tint: 0.075, tintC: 1.04, shade: -0.2, shadeC: 1 },
} as const;
/**
 * Where a band of sediment reaches its ore, from its top contact (0, the tint) to its base (1, the
 * shade). On obsidian the bed lies mostly in shadow, so its stones and its lit crest read against
 * it; on paper it sits nearer the middle of its ramp.
 */
export const BAND_BASE_AT = { light: 0.4, dark: 0.14 } as const;
export interface Ramp { shade: string; base: string; tint: string }
/** A lab's ramp in one scheme, from its ore token. */
export function rampOf(base: string, dark: boolean): Ramp {
  const [L, C, H] = oklchOf(base), k = dark ? RAMP_STEP.dark : RAMP_STEP.light;
  return { shade: hexOfOklch(L + k.shade, C * k.shadeC, H), base, tint: hexOfOklch(L + k.tint, C * k.tintC, H) };
}
/** Every lab's ramp, in grain-colour order, light and dark. */
export const RAMPS = {
  light: ORES.map((o) => rampOf(LIGHT[o], false)),
  dark: ORES.map((o) => rampOf(DARK[o], true)),
};

// ---- Display-P3: dark mode's ores past sRGB, on a canvas whose bitmap is P3 -----------------------
// The field's canvases declare `color-space="display-p3"` (app.contract). On obsidian each ramp is
// then drawn with its chroma pushed by P3_CHROMA, as far as P3 allows: the same lightness and the
// same hue as the token (so still the list's lab), more saturated than sRGB can hold, "minerals
// under ultraviolet". Light mode's ores sit inside sRGB and are drawn as they are.

/** How much more chroma dark mode's ores carry on a P3 canvas. */
export const P3_CHROMA = 1.2;
const P3_FROM_SRGB = [[0.8224621, 0.177538, 0], [0.0331941, 0.9668058, 0], [0.0170827, 0.0723974, 0.9105199]] as const;
const toP3 = (v: readonly number[]) => P3_FROM_SRGB.map((row) => row[0] * v[0]! + row[1] * v[1]! + row[2] * v[2]!);
const p3String = (v: readonly number[], a = 1) => `color(display-p3 ${v.map((x) => (Math.round(x * 10000) / 10000).toString()).join(' ')}${a < 1 ? ` / ${Math.round(a * 1000) / 1000}` : ''})`;
/** OKLCH as a Display-P3 colour's gamma-encoded channels, the chroma reduced only as far as P3 needs. */
export function p3OfOklch(L: number, C: number, H: number): [number, number, number] {
  const at = (c: number) => toP3(linearOf(L, c, H));
  let c = C;
  if (!inGamut(at(c))) {
    let lo = 0, hi = C;
    for (let k = 0; k < 24; k++) { const mid = (lo + hi) / 2; if (inGamut(at(mid))) lo = mid; else hi = mid; }
    c = lo;
  }
  return at(c).map((x) => gam(Math.min(1, Math.max(0, x)))) as [number, number, number];
}
/** An sRGB hex in Display-P3's channels (the same colour). */
export const p3OfHex = (h: string): [number, number, number] => toP3(hex(h).map((v) => lin(v / 255))).map((x) => gam(Math.min(1, Math.max(0, x)))) as [number, number, number];
/** A ramp colour (an sRGB hex or a `color(display-p3 …)`) at alpha a. */
export function withAlpha(colour: string, a: number): string {
  if (colour.startsWith('#')) return rgba(colour, a);
  return colour.replace(/( \/ [\d.]+)?\)$/, a < 1 ? ` / ${Math.round(a * 1000) / 1000})` : ')');
}
/** A ramp colour's channels in the space it is written in (sRGB for a hex, P3 for a `color(display-p3 …)`), 0..1. */
export function channelsOf(colour: string): [number, number, number] {
  if (colour.startsWith('#')) return hex(colour).map((v) => v / 255) as [number, number, number];
  return colour.replace(/^color\(display-p3 /, '').replace(/( \/ [\d.]+)?\)$/, '').split(' ').slice(0, 3).map(Number) as [number, number, number];
}
const SRGB_FROM_P3 = [[1.2249401, -0.2249404, 0], [-0.0420569, 1.0420571, 0], [-0.0196376, -0.0786361, 1.0982735]] as const;
/** A `color(display-p3 …)` as OKLCH (for the tests: its hue and lightness against the token's). */
export function oklchOfP3(colour: string): [number, number, number] {
  const v = channelsOf(colour).map(lin), s = SRGB_FROM_P3.map((row) => row[0] * v[0]! + row[1] * v[1]! + row[2] * v[2]!);
  const l = Math.cbrt(0.4122214708 * s[0]! + 0.5363325363 * s[1]! + 0.0514459929 * s[2]!);
  const m = Math.cbrt(0.2119034982 * s[0]! + 0.6806995451 * s[1]! + 0.1073969566 * s[2]!);
  const q = Math.cbrt(0.0883024619 * s[0]! + 0.2817188376 * s[1]! + 0.6299787005 * s[2]!);
  const L = 0.2104542553 * l + 0.793617785 * m - 0.0040720468 * q;
  const A = 1.9779984951 * l - 2.428592205 * m + 0.4505937099 * q;
  const B = 0.0259040371 * l + 0.7827717662 * m - 0.808675766 * q;
  const H = (Math.atan2(B, A) * 180) / Math.PI;
  return [L, Math.hypot(A, B), H < 0 ? H + 360 : H];
}
/** Dark mode's ramps on a P3 canvas: each token's ramp with its chroma pushed past sRGB, its lightness and hue kept. */
export const RAMPS_P3_DARK: Ramp[] = ORES.map((o) => {
  const [L, C, H] = oklchOf(DARK[o]), k = RAMP_STEP.dark, x = P3_CHROMA;
  return { shade: p3String(p3OfOklch(L + k.shade, C * k.shadeC * x, H)), base: p3String(p3OfOklch(L, C * x, H)), tint: p3String(p3OfOklch(L + k.tint, C * k.tintC * x, H)) };
});
/** Night's pyrite on a P3 canvas: the token's lightness and hue, its chroma pushed past sRGB ("luminous"). */
export const KEPT_P3_DARK = (() => { const [L, C, H] = oklchOf(DARK.kept); return p3String(p3OfOklch(L, C * P3_CHROMA, H)); })();
/** An sRGB token pushed past sRGB on a P3 canvas, as the ores and the pyrite are: its lightness and hue kept. */
export const p3Pushed = (h: string): string => { const [L, C, H] = oklchOf(h); return p3String(p3OfOklch(L, C * P3_CHROMA, H)); };
/** The ramps a paint draws with: dark mode's P3 ramps on a P3 canvas, else the sRGB ones. */
export const rampsOf = (P: { dark: boolean; p3: boolean }): Ramp[] => (P.dark ? (P.p3 ? RAMPS_P3_DARK : RAMPS.dark) : RAMPS.light);
export const rgba = (h: string, a: number) => {
  const [r, g, b] = hex(h);
  return `rgba(${r}, ${g}, ${b}, ${Math.round(a * 1000) / 1000})`;
};

/** Alpha is drawn in this many steps, so a frame sets at most COLOURS * ALPHAS fill styles per shape. */
export const ALPHAS = 8;

// ---- Night: what is held is an unexposed silhouette --------------------------------------------
// On a cyanotype what blocked the light stays pale. By Night a grain a mesh holds back, its bay's
// sediment and that sediment's crest jewels are such silhouettes: cool, pale, of low chroma, each
// keeping only a whisper of its lab's hue, so the kept, drawn in their full ores, are what is lit.
// By Day the held keep their ores (matte: no glint, no cast shadow).

/**
 * The held silhouettes' lightness (a bead and its rim; a band's tint, base and shade), the whisper of
 * their lab's hue they keep (OKLab chroma) and the bath's cool cast laid over it (chroma at COOL_H).
 */
export const HELD_PALE = { bead: 0.64, rim: 0.74, tint: 0.52, base: 0.45, shade: 0.35, chroma: 0.016, cool: 0.024 } as const;
const COOL_H = 250;
/** One lab's silhouette ramp, from its Night ore's hue: pale, cool, its lab only whispered. */
export function paleOf(ore: string): Ramp & { bead: string; rim: string } {
  const [, , H] = oklchOf(ore), r = Math.PI / 180;
  const A = HELD_PALE.chroma * Math.cos(H * r) + HELD_PALE.cool * Math.cos(COOL_H * r);
  const B = HELD_PALE.chroma * Math.sin(H * r) + HELD_PALE.cool * Math.sin(COOL_H * r);
  const c = Math.hypot(A, B), h = ((Math.atan2(B, A) / r) + 360) % 360;
  return {
    shade: hexOfOklch(HELD_PALE.shade, c, h), base: hexOfOklch(HELD_PALE.base, c, h), tint: hexOfOklch(HELD_PALE.tint, c, h),
    bead: hexOfOklch(HELD_PALE.bead, c, h), rim: hexOfOklch(HELD_PALE.rim, c, h),
  };
}
/** Every lab's silhouette by Night, in grain-colour order. */
export const PALE_DARK = ORES.map((o) => paleOf(DARK[o]));

/** By Day a kept grain stands 1 px proud of the floor: its hard shadow, down-right, in `shadow` at this alpha. */
export const CAST_ALPHA = 0.3;

export interface Paint {
  dark: boolean;
  p3: boolean;
  /** Per colour * ALPHAS + alpha step: the fill. */
  fills: string[];
  /** Per colour: the streak (35%), and the solid ore. */
  streak: string[];
  ore: string[];
  /** Per colour: the ramp's tint and shade (one ramp a lab: see RAMPS). */
  tint: string[];
  shade: string[];
  /** Per colour * ALPHAS + alpha step: a bead's rim, its ramp's shade on paper and its lit tint on obsidian. */
  rims: string[];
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
  /** What a mesh holds, drawn as `fills`, `rims` and `ore` are: their ores by Day, pale silhouettes by Night. */
  held: { fills: string[]; rims: string[]; ore: string[] };
  /** A bay's sediment's ramps: the labs' by Day, the silhouettes' by Night. */
  heldRamps: Ramp[];
  /** By Day, a kept grain's 1 px cast shadow (Night casts nothing: ''). */
  cast: string;
  /** The stage's floor as it reads: the bath by Night; by Day the concrete at its aggregate's mean (`floorOf`). */
  floor: string;
}

/**
 * The aggregate the stage's concrete is cast with by Day (app.contract, the `texture` SVG's `fibre`): a slate
 * fibre whose alpha is the turbulence's x `gain` + `bias`, multiplied in at `opacity`. tests/stage.test.ts holds
 * these to the contract's filter.
 */
export const AGGREGATE = { rgb: [0.07, 0.12, 0.18], gain: 1.25, bias: -0.1, opacity: 0.075 } as const;

/**
 * The floor's colour where a canvas must stand in for it (the crosshair's reading's ground): the bath by Night;
 * by Day the concrete at its aggregate's mean (fractal noise averages one half), so the patch is not a lighter
 * flat square on the cast concrete.
 */
export function floorOf(dark: boolean): string {
  if (dark) return DARK.page;
  const a = AGGREGATE.opacity * (AGGREGATE.gain * 0.5 + AGGREGATE.bias);
  return `#${hex(LIGHT.page).map((v, i) => Math.round(v * (1 - a * (1 - AGGREGATE.rgb[i]!))).toString(16).padStart(2, '0')).join('')}`;
}

const cache = new Map<string, Paint>();

/** Every style a draw needs for one scheme, built once. */
export function paint(dark: boolean, p3 = false): Paint {
  const key = `${dark}:${p3}`;
  const hit = cache.get(key);
  if (hit) return hit;
  const t = dark ? DARK : LIGHT;
  const fills: string[] = [], streak: string[] = [], ore: string[] = [], trail: string[] = [], rims: string[] = [];
  const ramps = rampsOf({ dark, p3 });
  ORES.forEach((_, c) => {
    // The ore is its ramp's base: the token, or on a P3 canvas in the dark the token pushed past sRGB.
    const h = ramps[c]!.base, rim = dark ? ramps[c]!.tint : ramps[c]!.shade;
    for (let s = 0; s < ALPHAS; s++) {
      const a = (s + 1) / ALPHAS;
      fills.push(withAlpha(h, a));
      rims.push(withAlpha(rim, a));
    }
    streak.push(withAlpha(h, 0.35));
    ore.push(h);
    // Trails: alpha 0.3 + 0.6 * sqrt(share), in three steps.
    for (const a of [0.35, 0.6, 0.85]) trail.push(withAlpha(h, a));
  });
  const p: Paint = {
    dark, p3, fills, streak, ore, t, trail, rims,
    tint: ramps.map((r) => r.tint), shade: ramps.map((r) => r.shade),
    thread: rgba(t['ink.faint'], dark ? 0.5 : 0.85),
    comb: rgba(t.line, 1),
    combLit: rgba(t['ink.soft'], 0.9),
    wash: rgba(t.kept, dark ? 0.16 : 0.12),
    // A bead's catch-light: plaster white under the sun, blueprint chalk in the bath.
    glint: dark ? 'rgba(234, 240, 246, 0.55)' : 'rgba(255, 255, 255, 0.5)',
    rim: rgba(LIGHT.ink, 0.28),
    tick: rgba(t['ink.soft'], 1),
    held: dark
      ? {
        fills: PALE_DARK.flatMap((p) => Array.from({ length: ALPHAS }, (_, s) => withAlpha(p.bead, (s + 1) / ALPHAS))),
        rims: PALE_DARK.flatMap((p) => Array.from({ length: ALPHAS }, (_, s) => withAlpha(p.rim, (s + 1) / ALPHAS))),
        ore: PALE_DARK.map((p) => p.bead),
      }
      : { fills, rims, ore },
    heldRamps: dark ? PALE_DARK.map(({ shade, base, tint }) => ({ shade, base, tint })) : ramps,
    cast: dark ? '' : rgba(t.shadow, CAST_ALPHA),
    floor: floorOf(dark),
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
