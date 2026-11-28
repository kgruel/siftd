// A screenshot of the built UI, after a few actions:
//   bun tools/shot.mjs --url http://127.0.0.1:8794/ --out /tmp/a.png [--width 1440 --height 900]
//     [--dark] [--reduced-motion] [--do 'type:field:sqlite'] [--do 'key:Enter'] [--do 'click:row-01C'] [--do 'wait:600']
//     [--scale 2] [--clip x,y,w,h]
// Actions are the sampler's: type:<testid>:<text>, key:<Key>, click:<testid>, clicksel:<css>, hover:<testid>, wait:<ms>, goto:<path>,
// and mouse:<x>:<y> (a pointer move to page px). `--scale` is the device scale; `--clip` crops the capture (CSS px).
import { homedir } from 'node:os';
const { chromium } = await import(`${process.env.EXACT ?? `${homedir()}/code/exact`}/node_modules/playwright-core/index.mjs`);

const args = process.argv.slice(2);
const one = (name, fallback) => { const i = args.indexOf(`--${name}`); return i < 0 ? fallback : args[i + 1]; };
const many = (name) => args.flatMap((a, i) => (a === `--${name}` ? [args[i + 1]] : []));
const url = one('url'), out = one('out');
if (!url || !out) { console.error('usage: shot.mjs --url <url> --out <png> [--do <action>]…'); process.exit(2); }

const browser = await chromium.launch({ executablePath: process.env.CHROME ?? '/usr/bin/chromium', headless: true });
const page = await browser.newPage({
  deviceScaleFactor: Number(one('scale', 1)),
  viewport: { width: Number(one('width', 1440)), height: Number(one('height', 900)) },
  colorScheme: args.includes('--dark') ? 'dark' : 'light',
  reducedMotion: args.includes('--reduced-motion') ? 'reduce' : 'no-preference',
});
const errors = [];
page.on('pageerror', (e) => errors.push(String(e)));
page.on('console', (m) => { if (m.type() === 'error') errors.push(m.text()); });
await page.goto(url, { waitUntil: 'networkidle' });
await page.waitForTimeout(Number(one('settle', 900)));
const by = (id) => page.locator(`[data-testid="${id}"]`).first();
for (const action of many('do')) {
  const [verb, a, ...rest] = action.split(':');
  const b = rest.join(':');
  if (verb === 'type') await by(a).pressSequentially(b, { delay: 20 });
  else if (verb === 'key') await page.keyboard.press(a);
  else if (verb === 'click') await by(a).click();
  else if (verb === 'clicksel') await page.locator([a, b].filter(Boolean).join(':')).first().click();
  else if (verb === 'hover') await by(a).hover();
  else if (verb === 'wait') await page.waitForTimeout(Number(a));
  else if (verb === 'mouse') await page.mouse.move(Number(a), Number(b));
  else if (verb === 'goto') await page.goto(new URL([a, b].filter(Boolean).join(':'), url).href, { waitUntil: 'networkidle' });
  else { console.error(`unknown action ${action}`); process.exit(2); }
}
await page.waitForTimeout(Number(one('after', 700)));
const clip = one('clip', '');
const [cx, cy, cw, ch] = clip === '' ? [] : clip.split(',').map(Number);
await page.screenshot({ path: out, ...(clip === '' ? {} : { clip: { x: cx, y: cy, width: cw, height: ch } }) });
if (errors.length) console.log(`page errors:\n  ${errors.slice(0, 8).join('\n  ')}`);
console.log(`wrote ${out}`);
await browser.close();
