// A motion and frame sampler: record element rects on every animation frame while
// actions happen. Time zero is the last trusted input (stamped in the page); an element
// that moved in 4+ consecutive frames eased, in fewer it jumped.
//   bun ui/tools/sample.mjs --url http://127.0.0.1:8794/ --watch '<css>' --do 'type:field:sqlite' [--ms 1500]
// See ui/tools/README.md. Exit 0 unless the page failed to load or a selector never matched (2).
import { chromium } from '/home/kaygee/code/exact/node_modules/playwright-core/index.mjs';
import { homedir } from 'node:os';
import { writeFileSync } from 'node:fs';

const argv = process.argv.slice(2);
const opts = { do: [], count: [], watchMax: 12, ms: 1500, width: 1440, height: 900 };
for (let i = 0; i < argv.length; i++) {
  const a = argv[i];
  const val = () => argv[++i];
  switch (a) {
    case '--url': opts.url = val(); break;
    case '--watch': opts.watch = val(); break;
    case '--watch-max': opts.watchMax = Number(val()); break;
    case '--do': opts.do.push(val()); break;
    case '--ms': opts.ms = Number(val()); break;
    case '--reduced-motion': opts.reduced = true; break;
    case '--width': opts.width = Number(val()); break;
    case '--height': opts.height = Number(val()); break;
    case '--json': opts.json = val(); break;
    case '--count': opts.count.push(val()); break;
    case '--nodes': opts.nodes = true; break;
    default: console.error(`unknown argument ${a}`); process.exit(2);
  }
}
if (!opts.url) { console.error('sample: --url is required'); process.exit(2); }
const fail = (msg) => { console.error(`sample: ${msg}`); process.exit(2); };
const sel = (id) => `[data-testid="${id}"]`;
const TIMEOUT = 15000;

const browser = await chromium.launch({ executablePath: '/usr/bin/chromium', headless: true, args: ['--no-sandbox'] }).catch((e) => fail(`cannot launch chromium: ${e.message}`));
let exit = 0;
try {
  const ctx = await browser.newContext({ viewport: { width: opts.width, height: opts.height }, reducedMotion: opts.reduced ? 'reduce' : 'no-preference' });
  const page = await ctx.newPage();
  const errors = [];
  page.on('pageerror', (e) => errors.push(e.message));
  page.on('console', (m) => { if (m.type() === 'error') errors.push(m.text()); });
  try {
    const res = await page.goto(opts.url, { waitUntil: 'networkidle', timeout: 60000 });
    if (!res || res.status() >= 400) fail(`page failed to load (${res ? res.status() : 'no response'}): ${opts.url}`);
  } catch (e) { fail(`page failed to load: ${e.message}`); }
  if (opts.watch) {
    try { await page.waitForSelector(opts.watch, { timeout: TIMEOUT }); }
    catch { fail(`--watch selector never matched: ${opts.watch}${errors.length ? ` (page errors: ${errors[0]})` : ''}`); }
  }
  await page.waitForTimeout(300);

  // The recorder: one sample per frame; watched elements are evenly spread through the match list.
  await page.evaluate(({ watch, max }) => {
    const rec = (window.__rec = { frames: [], keys: [], stop: false, inputs: [] });
    // Capture phase, trusted events only: the page's own clock stamps the input, not the driver.
    for (const type of ['keydown', 'pointerdown', 'click']) {
      addEventListener(type, (e) => { if (e.isTrusted) rec.inputs.push([type, performance.now()]); }, true);
    }
    const els = () => {
      if (!watch) return [];
      const all = document.querySelectorAll(watch);
      const n = all.length, k = Math.min(max, n), out = [];
      for (let i = 0; i < k; i++) out.push(all[k === 1 ? 0 : Math.round((i * (n - 1)) / (k - 1))]);
      return out;
    };
    const keyOf = (el, i) => el.getAttribute('data-id') || el.getAttribute('data-testid') || el.id || `#${i}`;
    let chosen = null;
    const tick = (t) => {
      if (rec.stop) return;
      if (!chosen) chosen = els();
      const row = { t, e: [] };
      chosen.forEach((el, i) => {
        if (!rec.keys[i]) rec.keys[i] = keyOf(el, i);
        if (!el.isConnected) { row.e.push(null); return; }
        const r = el.getBoundingClientRect();
        row.e.push([r.x, r.y, r.width, r.height, Number(getComputedStyle(el).opacity)]);
      });
      rec.frames.push(row);
      requestAnimationFrame(tick);
    };
    requestAnimationFrame(tick);
  }, { watch: opts.watch ?? '', max: opts.watchMax });

  const now = () => page.evaluate(() => performance.now());
  let started = await now(); // before the last action: only inputs after it count for time zero
  for (const spec of opts.do) {
    const [verb, ...rest] = spec.split(':');
    const arg = rest.join(':');
    try {
      switch (verb) {
        case 'type': {
          const j = arg.indexOf(':');
          if (j < 0) fail(`bad action ${spec} (type:<testid>:<text>)`);
          const loc = page.locator(sel(arg.slice(0, j))).first();
          started = await now();
          await loc.click({ timeout: TIMEOUT });
          await page.keyboard.type(arg.slice(j + 1), { delay: 30 });
          break;
        }
        case 'key': started = await now(); await page.keyboard.press(arg); break;
        case 'click': started = await now(); await page.locator(sel(arg)).first().click({ timeout: TIMEOUT }); break;
        case 'clicksel': started = await now(); await page.locator(arg).first().click({ timeout: TIMEOUT }); break;
        case 'hover': started = await now(); await page.locator(sel(arg)).first().hover({ timeout: TIMEOUT }); break;
        case 'wait': await page.waitForTimeout(Number(arg)); started = await now(); break;
        case 'goto': started = await now(); await page.goto(new URL(arg, opts.url).href, { waitUntil: 'load', timeout: 60000 }); break;
        default: fail(`unknown action ${spec}`);
      }
    } catch (e) {
      if (e.name === 'TimeoutError') fail(`action ${spec} found no matching element`);
      throw e;
    }
  }
  await page.waitForTimeout(opts.ms);
  const data = await page.evaluate(() => { window.__rec.stop = true; return { frames: window.__rec.frames, keys: window.__rec.keys, inputs: window.__rec.inputs }; }).catch(() => null);
  if (!data) fail('page navigated away; cannot read the recording (a goto action must be the last action or wait before sampling)');

  // ---- analysis ----
  // Time zero: the last trusted input of the last action (a keydown for `type`, else a click
  // or pointerdown), by the page's clock; with no input (wait, hover, goto) the action's start.
  const mine = data.inputs.filter(([, t]) => t >= started);
  const lastAction = mine.length ? mine[mine.length - 1][1] : started;
  const zeroFrom = mine.length ? `${mine[mine.length - 1][0]}` : 'action start';
  const frames = data.frames;
  const dts = frames.slice(1).map((f, i) => f.t - frames[i].t).sort((a, b) => a - b);
  const q = (p) => (dts.length ? dts[Math.min(dts.length - 1, Math.floor(p * dts.length))] : 0);
  const r1 = (x) => Math.round(x * 10) / 10;
  const distinct = (vals) => new Set(vals.map((v) => Math.round(v * 2) / 2)).size; // half-pixel buckets
  const count = data.keys.length;
  const watched = [];
  let lastMove = 0;
  for (let k = 0; k < count; k++) {
    const rows = frames.map((f) => f.e[k]).map((v, i) => [frames[i].t, v]).filter(([, v]) => v);
    if (rows.length === 0) continue;
    const xs = rows.map(([, v]) => v[0]), ys = rows.map(([, v]) => v[1]);
    let travel = 0, first = null, last = null, run = 0, best = 0, still = 0;
    for (let i = 1; i < rows.length; i++) {
      const a = rows[i - 1][1], b = rows[i][1];
      const d = Math.hypot(b[0] - a[0], b[1] - a[1]);
      travel += d;
      if (d > 0.25 || Math.abs(b[2] - a[2]) > 0.25 || Math.abs(b[3] - a[3]) > 0.25 || Math.abs(b[4] - a[4]) > 0.004) {
        const t = rows[i][0] - lastAction;
        first ??= t; last = t;
        run++; still = 0; best = Math.max(best, run);
      } else if (++still > 1) run = 0; // one repeated frame does not break a run; two do
    }
    const dx = distinct(xs), dy = distinct(ys), pos = Math.max(dx, dy);
    const verdict = best === 0 && travel <= 1 ? 'still' : (best >= 4 ? 'eased' : 'jumped');
    if (last !== null) lastMove = Math.max(lastMove, last);
    watched.push({ key: data.keys[k], distinctX: dx, distinctY: dy, distinctW: distinct(rows.map(([, v]) => v[2])), distinctH: distinct(rows.map(([, v]) => v[3])),
      distinctOpacity: new Set(rows.map(([, v]) => Math.round(v[4] * 100) / 100)).size, travel: r1(travel), firstMoveMs: first === null ? null : Math.round(first), lastMoveMs: last === null ? null : Math.round(last), run: best, verdict });
  }
  const counts = {};
  for (const c of opts.count) counts[c] = await page.locator(c).count();
  const nodes = opts.nodes ? await page.evaluate(() => document.querySelectorAll('*').length) : null;
  const summary = {
    url: opts.url, viewport: [opts.width, opts.height], reducedMotion: !!opts.reduced, actions: opts.do, watch: opts.watch ?? null,
    zeroFrom, longestFrame: (() => { let m = null; frames.slice(1).forEach((f, i) => { const d = f.t - frames[i].t; if (!m || d > m.ms) m = { ms: r1(d), atMs: Math.round(f.t - lastAction) }; }); return m; })(),
    firstMoveMs: (() => { const v = watched.map((w) => w.firstMoveMs).filter((x) => x !== null); return v.length ? Math.min(...v) : null; })(),
    frames: frames.length, interval: { median: r1(q(0.5)), p95: r1(q(0.95)), max: r1(dts[dts.length - 1] ?? 0) },
    over20ms: dts.filter((d) => d > 20).length, over34ms: dts.filter((d) => d > 34).length,
    watched, watchedCount: watched.length, settledAfterMs: Math.round(lastMove), counts, nodes, pageErrors: errors.slice(0, 5),
  };

  console.log(`sample ${opts.url}  ${opts.width}x${opts.height}${opts.reduced ? '  reduced-motion' : ''}`);
  console.log(`actions: ${opts.do.join('  ') || '(none)'}`);
  console.log(`frames: ${summary.frames}   interval ms: median ${summary.interval.median}  p95 ${summary.interval.p95}  max ${summary.interval.max}   >20ms: ${summary.over20ms}  >34ms: ${summary.over34ms}`);
  if (summary.longestFrame) console.log(`longest frame: ${summary.longestFrame.ms} ms, ending ${summary.longestFrame.atMs} ms after the input (time zero: ${zeroFrom})`);
  if (opts.watch) {
    const tally = {};
    for (const w of watched) tally[w.verdict] = (tally[w.verdict] ?? 0) + 1;
    console.log(`watched ${watched.length} of '${opts.watch}': ${Object.entries(tally).map(([k, v]) => `${v} ${k}`).join(', ') || 'none'}`);
    console.log('  key                       dx  dy  dw  dh  travel   first  last   verdict  run');
    for (const w of watched) console.log(`  ${String(w.key).slice(0, 24).padEnd(24)} ${String(w.distinctX).padStart(3)} ${String(w.distinctY).padStart(3)} ${String(w.distinctW).padStart(3)} ${String(w.distinctH).padStart(3)} ${String(w.travel).padStart(7)}  ${String(w.firstMoveMs ?? '-').padStart(5)} ${String(w.lastMoveMs ?? '-').padStart(5)}   ${w.verdict.padEnd(6)}  ${w.run}`);
  }
  if (summary.firstMoveMs !== null) console.log(`first move: ${summary.firstMoveMs} ms after the input (the stall before motion starts)`);
  console.log(`settled after ${summary.settledAfterMs} ms`);
  for (const [c, n] of Object.entries(counts)) console.log(`count ${c}: ${n}`);
  if (nodes !== null) console.log(`DOM nodes: ${nodes}`);
  if (errors.length) console.log(`page errors (${errors.length}): ${errors[0]}`);
  if (opts.json) writeFileSync(opts.json, JSON.stringify({ ...summary, raw: data }, null, 1));
} finally {
  await browser.close();
}
process.exit(exit);
