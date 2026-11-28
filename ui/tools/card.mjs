// The specimen card as a PNG at twice its size (2400 x 1350): this Exact revision cannot
// save a canvas from the page, so a headless Chromium opens the card's own address and
// photographs it. The card carries no conversation text; names only with --names.
//   bun ui/tools/card.mjs --url http://127.0.0.1:8791 [--m 'ws:siftd|7d'] [--theme paper|obsidian] [--names] --out card.png
import { homedir } from 'node:os';
const { chromium } = await import(`${process.env.EXACT ?? `${homedir()}/code/exact`}/node_modules/playwright-core/index.mjs`);

const args = process.argv.slice(2);
const one = (name, fallback) => { const i = args.indexOf(`--${name}`); return i < 0 ? fallback : args[i + 1]; };
const base = one('url'), out = one('out', 'card.png');
if (!base) { console.error('usage: card.mjs --url <siftd serve origin> [--m <stack>] [--theme paper|obsidian] [--names] [--out card.png]'); process.exit(2); }
const q = new URLSearchParams();
if (one('m')) q.set('m', one('m'));
q.set('theme', one('theme', 'paper'));
q.set('names', args.includes('--names') ? '1' : '0');

const browser = await chromium.launch({ executablePath: process.env.CHROME ?? '/usr/bin/chromium', headless: true });
const page = await browser.newPage({ viewport: { width: 1300, height: 800 }, deviceScaleFactor: 2, colorScheme: one('theme', 'paper') === 'obsidian' ? 'dark' : 'light' });
await page.goto(new URL(`/assay/card?${q}`, base).href, { waitUntil: 'networkidle' });
const card = page.locator('[data-testid="card"]');
await card.waitFor({ state: 'visible', timeout: 20_000 });
await page.evaluate(() => document.fonts.ready);
await page.waitForTimeout(600);
await card.screenshot({ path: out });
console.log(`wrote ${out} (2400 x 1350)`);
await browser.close();
