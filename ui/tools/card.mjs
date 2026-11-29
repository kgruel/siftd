// The struck certificate as a PNG at twice its size (2400 x 1350): this Exact revision cannot save a
// canvas from the page, so a headless Chromium opens the card's own address and photographs it. The
// card carries no conversation text; names only with --names. `--theme day|night` picks its ground
// (`paper` and `obsidian` are the old names); without it the card follows the scheme, Day.
//   bun ui/tools/card.mjs --url http://127.0.0.1:8791 [--m 'ws:siftd|7d'] [--theme day|night] [--names] --out card.png
//
// The card is drawn once, on a canvas, and a canvas draws with whatever face is loaded at that moment
// (the shell sets `font-display: optional`, and a face the page's text never uses is not loaded at
// all). So the faces are loaded first, then the card is drawn afresh: back to the assay and forward
// again, which mounts a new canvas.
import { homedir } from 'node:os';
const { chromium } = await import(`${process.env.EXACT ?? `${homedir()}/code/exact`}/node_modules/playwright-core/index.mjs`);

const args = process.argv.slice(2);
const one = (name, fallback) => { const i = args.indexOf(`--${name}`); return i < 0 ? fallback : args[i + 1]; };
const base = one('url'), out = one('out', 'card.png');
if (!base) { console.error('usage: card.mjs --url <siftd serve origin> [--m <stack>] [--theme day|night] [--names] [--out card.png]'); process.exit(2); }
const theme = { paper: 'day', obsidian: 'night' }[one('theme', 'day')] ?? one('theme', 'day');
const q = new URLSearchParams();
if (one('m')) q.set('m', one('m'));
q.set('theme', theme);
q.set('names', args.includes('--names') ? '1' : '0');

// Every face the certificate draws, in the weights and styles it draws them.
const FACES = ['700 132px Syne', 'italic 38px "Schibsted Grotesk"', '22px "Departure Mono"', '11px "Departure Mono"', '15px "Martian Mono"', '500 15px "Martian Mono"'];

const browser = await chromium.launch({ executablePath: process.env.CHROME ?? '/usr/bin/chromium', headless: true });
const page = await browser.newPage({ viewport: { width: 1300, height: 800 }, deviceScaleFactor: 2, colorScheme: theme === 'night' ? 'dark' : 'light' });
const card = page.locator('[data-testid="card"]');
await page.goto(new URL(`/assay/card?${q}`, base).href, { waitUntil: 'networkidle' });
await card.waitFor({ state: 'visible', timeout: 20_000 });
const loaded = await page.evaluate(async (faces) => {
  await Promise.all(faces.map((f) => document.fonts.load(f)));
  await document.fonts.ready;
  return faces.filter((f) => !document.fonts.check(f));
}, FACES);
if (loaded.length) { console.error(`these faces did not load: ${loaded.join(', ')}`); process.exit(1); }
// Draw it afresh, now that every face is loaded: back to the assay (which replaces the history
// entry) and forward to the card again by the router's own way, a pushed address.
const here = new URL(page.url());
await page.locator('[data-testid="card-back"]').click();
await page.locator('[data-testid="assay-page"]').waitFor({ state: 'visible', timeout: 20_000 });
await page.evaluate((u) => { history.pushState(null, '', u); dispatchEvent(new PopStateEvent('popstate', { state: null })); }, here.pathname + here.search);
await card.waitFor({ state: 'visible', timeout: 20_000 });
await page.waitForTimeout(500);
await card.screenshot({ path: out });
console.log(`wrote ${out} (2400 x 1350, ${theme})`);
await browser.close();
