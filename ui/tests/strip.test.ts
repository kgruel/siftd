import { expect, test } from 'bun:test';
import { fitShares, moreWidth, shareWidth, STRIP } from '../lib/sift';
import { layoutTable, PAD } from '../lib/table';

// The assay strip shows only whole shares, then one `+N`: never a partial word or a sliced mark.
type Share = Parameters<typeof shareWidth>[0];
const share = (name: string, count: number, token = `via:${name.toLowerCase()}`): Share =>
  ({ token, mark: name.toLowerCase(), name, count, pct: '', ore: 'ink', on: false });
// The archive's make-up (Wave 1 captures), and a 20,000-conversation one with five services and `other`.
const realVia = [share('Claude Code', 325), share('Codex CLI', 120), share('Antigravity', 60), share('Pi', 9), share('Aider', 4)];
const realBy = [share('Anthropic', 323, 'by:anthropic'), share('OpenAI', 130, 'by:openai'), share('Google', 52, 'by:google'), share('Unknown', 13, 'by:unknown'), share('DeepSeek', 3, 'by:deepseek')];
const bigVia = [share('Claude Code', 12279), share('Codex CLI', 4846), share('Antigravity', 1902), share('Pi', 690), share('Gemini CLI', 210), share('other', 73, '')];
const bigBy = [share('Anthropic', 12120, 'by:anthropic'), share('OpenAI', 5036, 'by:openai'), share('Google', 1973, 'by:google'), share('Unknown', 871, 'by:unknown')];

/** What the strip draws for a fit, by ShareLine's own lengths: each line's width, and the two together. */
function drawn(via: Share[], by: Share[], f: ReturnType<typeof fitShares>) {
  const line = (shares: Share[], k: number, more: number) => {
    if (shares.length === 0) return 0;
    let w = STRIP.label + STRIP.gap + f.shareBar + STRIP.gap;
    for (let i = 0; i < k; i++) w += shareWidth(shares[i]!) + (i > 0 ? STRIP.buttonGap : 0);
    if (more > 0) w += (k > 0 ? STRIP.buttonGap : 0) + moreWidth(more);
    return w;
  };
  return line(via, f.viaShown, f.viaMore) + STRIP.lineGap + line(by, f.byShown, f.byMore);
}

test('everything fits on a wide pan, and nothing is folded', () => {
  const f = fitShares(realVia, realBy, 1900, { via: 5, by: 5 });
  expect(f).toEqual({ viaShown: 5, viaMore: 0, byShown: 5, byMore: 0, shareBar: 168 });
});

test('an exactly fitting share replaces the folded count', () => {
  const via = [share('A', 1)];
  const names = { via: 1, by: 0 };
  const stripAndBar = 20 + 2 * 12 + 168 + 6 + 28;
  const button = 13 + 6 + 12 * (1434 / 2048) + 6 + 7.15;
  const width = stripAndBar + button;
  expect(fitShares(via, [], width - 0.01, names)).toEqual({
    viaShown: 0, viaMore: 1, byShown: 0, byMore: 0, shareBar: 168,
  });
  expect(fitShares(via, [], width, names)).toEqual({
    viaShown: 1, viaMore: 0, byShown: 0, byMore: 0, shareBar: 168,
  });
});

test('the lines take turns, keep their largest, and say how many names are left', () => {
  const f = fitShares(realVia, realBy, 1100, { via: 5, by: 5 });
  expect(f.viaShown).toBeGreaterThan(0);
  expect(f.byShown).toBeGreaterThan(0);
  expect(Math.abs(f.viaShown - f.byShown)).toBeLessThanOrEqual(1);
  expect(f.viaMore).toBe(5 - f.viaShown);
  expect(f.byMore).toBe(5 - f.byShown);
  expect(drawn(realVia, realBy, f)).toBeLessThanOrEqual(1100);
});

test('`other` folds into the +N with the names it holds', () => {
  // Five named and `other` holding three more services: hiding the last two named leaves 2 + 3.
  const f = fitShares(bigVia, bigBy, 1000, { via: 8, by: 4 });
  expect(f.viaShown).toBeLessThan(bigVia.length);
  const namedShown = bigVia.slice(0, f.viaShown).filter((s) => s.token !== '').length;
  expect(f.viaMore).toBe(8 - namedShown);
});

test('a very narrow pan keeps both bars, narrower, and a +N for each', () => {
  const f = fitShares(realVia, realBy, 338, { via: 5, by: 5 });
  expect(f).toMatchObject({ viaShown: 0, byShown: 0, viaMore: 5, byMore: 5 });
  expect(f.shareBar).toBeLessThan(168);
  expect(f.shareBar).toBeGreaterThanOrEqual(STRIP.barMin);
  expect(drawn(realVia, realBy, f)).toBeLessThanOrEqual(338);
});

test('at every pan from a 900 px window with six meshes to 1920 px, what is drawn fits the strip', () => {
  for (const [via, by, names] of [[realVia, realBy, { via: 5, by: 5 }], [bigVia, bigBy, { via: 8, by: 4 }]] as const) {
    for (const width of [900, 1024, 1180, 1280, 1440, 1600, 1920]) {
      for (const committed of [0, 1, 3, 6]) {
        const geo = layoutTable({ width, height: 900, committed, drafting: false, openId: '', arrange: 'when', items: [], band: [], offset: 0, epoch: 0 }).geo;
        const room = geo.panW - 2 * PAD;
        const f = fitShares([...via], [...by], room, names);
        // Whole shares only, a +N for whatever is left, and the lot inside the pan's room.
        expect(drawn([...via], [...by], f)).toBeLessThanOrEqual(room);
        expect(f.viaMore > 0).toBe(f.viaShown < via.length);
        expect(f.byMore > 0).toBe(f.byShown < by.length);
      }
    }
  }
});
