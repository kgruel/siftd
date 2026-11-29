// The four type roles' metrics, so the data module can lay out text it cannot measure (it has no
// DOM and no canvas). Advances are the bundled static cuts' own (assets/fonts), per character, in
// font units; tests/identity.test.ts reads the font files and holds these equal. No kerning: a
// width here can run a few tenths of a pixel long or short, never a whole character.

/**
 * The four roles' stacks, for a canvas's `font` (the contracts name the same families). A face
 * falls back glyph by glyph: Martian Mono has no `Σ`, `√` or `≤`, so Schibsted Grotesk draws them.
 */
export const MONO = "'Martian Mono', 'Schibsted Grotesk', ui-monospace, monospace";
export const SANS = "'Schibsted Grotesk', system-ui, sans-serif";
export const DISPLAY = "Syne, 'Schibsted Grotesk', sans-serif";
export const STAMP = "'Departure Mono', 'Martian Mono', monospace";

/**
 * The stamp's size and tracking. Departure Mono is a bitmap face drawn for 11 px (one design pixel
 * a px: a capital is 8 px tall in a 7 px cell), so a stamp is 11 px, or 22 for a large one (twice:
 * never between, where it blurs); untracked, since the face keeps 2 px between its letters, so
 * every letter starts on a whole pixel. The `Stamp` class (parts.contract) sets the same.
 */
export const STAMP_PX = 11;
export const STAMP_TRACK = 0;

/** The characters the tables cover, in order: printable ASCII, then a few the app writes. */
export const CHARS = " !\"#$%&'()*+,-./0123456789:;<=>?@ABCDEFGHIJKLMNOPQRSTUVWXYZ[\\]^_`abcdefghijklmnopqrstuvwxyz{|}~·–—…×†Σ’";
/** Schibsted Grotesk (2048 units an em), by weight. */
export const SANS_UNITS = 2048;
export const SANS_ADVANCE: Record<400 | 500 | 600, readonly number[]> = {
  400: [520,492,723,1340,1155,1741,1404,408,632,632,907,1300,543,999,574,910,1252,703,1172,1179,1197,1188,1218,1087,1186,1216,574,549,1300,1300,1300,1084,1812,1434,1320,1440,1427,1199,1148,1470,1474,724,1098,1351,1117,1778,1492,1576,1259,1576,1296,1255,1318,1378,1389,1914,1336,1276,1219,635,910,635,1300,1024,1024,1129,1207,1129,1207,1174,698,1137,1162,496,557,1130,536,1787,1190,1222,1208,1208,822,1050,696,1190,1134,1662,1144,1122,1033,670,490,670,1300,574,1024,2048,1487,1300,1052,1218,543],
  500: [496,514,749,1376,1175,1775,1409,420,654,654,887,1300,558,985,587,929,1263,737,1186,1194,1221,1208,1230,1108,1205,1229,587,565,1300,1300,1300,1103,1833,1455,1339,1448,1449,1210,1161,1477,1493,764,1127,1388,1136,1815,1514,1575,1291,1575,1327,1275,1343,1403,1409,1955,1382,1296,1241,664,929,664,1300,1024,1024,1154,1228,1146,1228,1187,714,1150,1182,519,574,1161,556,1809,1210,1230,1229,1229,853,1068,718,1210,1162,1700,1171,1156,1054,688,509,688,1300,587,1024,2048,1542,1300,1066,1230,558],
  600: [465,543,782,1422,1200,1818,1416,436,682,682,861,1300,577,968,604,954,1278,780,1203,1213,1251,1233,1244,1134,1228,1245,604,584,1300,1300,1300,1128,1858,1482,1364,1458,1477,1224,1178,1486,1516,816,1164,1435,1159,1863,1541,1574,1331,1574,1367,1300,1375,1434,1434,2007,1441,1321,1268,700,954,700,1300,1024,1024,1185,1256,1169,1255,1203,734,1166,1207,549,596,1200,581,1838,1235,1240,1257,1256,893,1090,747,1235,1198,1748,1204,1199,1081,711,533,711,1300,604,1024,2048,1610,1300,1084,1245,577],
};
/** Departure Mono (550 units an em; one design pixel is 50): every character one advance, 350 units (7 px at 11 px). */
export const STAMP_UNITS = 550, STAMP_ADVANCE = 350;
/** Martian Mono, instanced at width 87.5: every character one advance. */
export const MONO_EM = 0.65;

const at = new Map<string, number>([...CHARS].map((c, i) => [c, i]));
/** A width in px for text in Schibsted Grotesk at `px`; a character outside the table counts as 0.6 em. */
export function sansWidth(s: string, px: number, weight: 400 | 500 | 600 = 400, tracking = 0): number {
  const t = SANS_ADVANCE[weight];
  let u = 0;
  for (const c of s) { const i = at.get(c); u += i === undefined || t[i] === 0 ? 0.6 * SANS_UNITS : t[i]!; }
  return (u / SANS_UNITS) * px + tracking * [...s].length;
}
/** A width in px for text in Martian Mono at `px`, tracked. */
export const monoWidth = (s: string, px: number, tracking = 0): number => [...s].length * (MONO_EM * px + tracking);
/**
 * A width in px for a stamp: Departure Mono capitals at `px` (11, or 22), tracked in whole px. A
 * character outside the table falls back to Martian Mono, so it counts as the wider of the two
 * advances and a stamp is never underestimated.
 */
export function stampWidth(s: string, px = STAMP_PX, tracking = STAMP_TRACK): number {
  let u = 0;
  for (const c of s.toUpperCase()) u += at.has(c) ? STAMP_ADVANCE : Math.max(STAMP_ADVANCE, MONO_EM * STAMP_UNITS);
  // Units times size, then divided: a whole width stays whole (7 px a letter at 11).
  return (u * px) / STAMP_UNITS + tracking * [...s].length;
}
