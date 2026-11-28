// A motion and frame sampler. Two kinds of motion are measured:
//   DOM elements (--watch): their rects on every animation frame; one that moved in 4+
//     consecutive frames eased, in fewer it jumped.
//   The canvas field (--canvas): every animation frame's interval, Exact's frame callback
//     (`exact.wasm.exact_advance`: the runtime's clock, every due draw, the recorder and the
//     replay into the real context), whether a field canvas still asks for frames, its draws,
//     and when the list (--list) was redrawn after the input.
// Time zero is the last trusted input (stamped in the page).
//   bun ui/tools/sample.mjs --url http://127.0.0.1:8821/ --canvas --do 'type:field:sqlite' --do 'key:Enter'
//   bun ui/tools/sample.mjs --url … --pointer-cost [--scale 2]
// See ui/tools/README.md. Exit 0 unless the page failed to load or a selector never matched (2);
// with --pointer-cost --max-ms <n>, exit 1 when one move costs more than n ms.
import { existsSync, writeFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

// playwright-core comes from the Exact checkout: EXACT, else the sibling checkout beside the repository.
const exactDir = process.env.EXACT ?? resolve(fileURLToPath(new URL('.', import.meta.url)), '../../../exact');
const playwright = resolve(exactDir, 'node_modules/playwright-core/index.mjs');
if (!existsSync(playwright)) {
  console.error(`sample: no playwright-core at ${playwright}\n  set EXACT to an Exact checkout (with its node_modules installed), or put one at ${resolve(exactDir)}`);
  process.exit(2);
}
const { chromium } = await import(playwright);

const argv = process.argv.slice(2);
const opts = { do: [], count: [], watchMax: 12, ms: 1500, width: 1440, height: 900, scale: 1, list: '[data-testid="list"]' };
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
    case '--dark': opts.dark = true; break;
    case '--width': opts.width = Number(val()); break;
    case '--height': opts.height = Number(val()); break;
    case '--scale': opts.scale = Number(val()); break;
    case '--json': opts.json = val(); break;
    case '--count': opts.count.push(val()); break;
    case '--nodes': opts.nodes = true; break;
    case '--canvas': opts.canvas = true; break;
    case '--list': opts.list = val(); break;
    case '--settle': opts.settle = Number(val()); break;
    case '--pointer-cost': opts.pointer = true; break;
    case '--frames': opts.frames = Number(val()); break;
    case '--max-ms': opts.maxMs = Number(val()); break;
    default: console.error(`unknown argument ${a}`); process.exit(2);
  }
}
if (!opts.url) { console.error('sample: --url is required'); process.exit(2); }
if (opts.maxMs !== undefined && !(opts.maxMs > 0)) { console.error('sample: --max-ms takes a number of milliseconds'); process.exit(2); }
const fail = (msg) => { console.error(`sample: ${msg}`); process.exit(2); };
const sel = (id) => `[data-testid="${id}"]`;
const TIMEOUT = 15000;
const r1 = (x) => (Number.isFinite(x) ? Math.round(x * 10) / 10 : '–');
const q = (xs, p) => { if (!xs.length) return NaN; const s = [...xs].sort((a, b) => a - b); return s[Math.min(s.length - 1, Math.floor(p * (s.length - 1) + 0.5))]; };

const browser = await chromium.launch({ executablePath: process.env.CHROME ?? '/usr/bin/chromium', headless: true, args: ['--no-sandbox'] }).catch((e) => fail(`cannot launch chromium: ${e.message}`));
let exit = 0;
try {
  const ctx = await browser.newContext({ viewport: { width: opts.width, height: opts.height }, deviceScaleFactor: opts.scale, reducedMotion: opts.reduced ? 'reduce' : 'no-preference', colorScheme: opts.dark ? 'dark' : 'light' });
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
  if (opts.canvas || opts.pointer) {
    try { await page.waitForFunction(() => globalThis.exact?.wasm?.exact_advance && globalThis.exact?.canvas2dState?.().some((c) => c.surface.startsWith('field')), null, { timeout: 30000 }); }
    catch { fail(`no field canvas appeared${errors.length ? ` (page errors: ${errors[0]})` : ''}`); }
  }
  await page.waitForTimeout(opts.settle ?? 1500);

  if (opts.pointer) {
    const cost = await pointerCost(page, browser, opts);
    if (opts.maxMs !== undefined && cost > opts.maxMs) {
      console.log(`  over budget: one move costs ${cost.toFixed(2)} ms, more than --max-ms ${opts.maxMs}`);
      exit = 1;
    }
  } else {
    await sample(page, opts, errors);
  }
} finally {
  await browser.close();
}
process.exit(exit);

async function sample(page, opts, errors) {
  // The recorder: one sample per frame; watched elements are evenly spread through the match list.
  await page.evaluate(({ watch, max, canvas, list }) => {
    const rec = (window.__rec = { frames: [], keys: [], stop: false, inputs: [], adv: [], listAt: [] });
    // Capture phase, trusted events only: the page's own clock stamps the input, not the driver.
    for (const type of ['keydown', 'pointerdown', 'pointerup', 'click']) {
      addEventListener(type, (e) => { if (e.isTrusted) rec.inputs.push([type, performance.now()]); }, true);
    }
    if (canvas) {
      const x = globalThis.exact, f = x.wasm.exact_advance;
      x.wasm.exact_advance = (...a) => { const t0 = performance.now(); const r = f(...a); rec.adv.push([t0, performance.now() - t0]); return r; };
      const target = document.querySelector(list);
      if (target) new MutationObserver(() => rec.listAt.push(performance.now())).observe(target, { subtree: true, childList: true, characterData: true, attributes: true });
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
      if (canvas) {
        const st = globalThis.exact.canvas2dState().filter((c) => c.surface.startsWith('field'));
        row.anim = st.some((c) => c.animating) ? 1 : 0;
        row.draws = st.reduce((n, c) => n + c.draws, 0);
      }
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
  }, { watch: opts.watch ?? '', max: opts.watchMax, canvas: !!opts.canvas, list: opts.list });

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
        case 'mouse': { const [x, y] = arg.split(':').map(Number); started = await now(); await page.mouse.move(x, y); break; }
        case 'drag': {
          // drag:x0:y0:x1:y1:ms : a mouse drag, a move a frame.
          const [x0, y0, x1, y1, ms] = arg.split(':').map(Number);
          await page.mouse.move(x0, y0);
          started = await now();
          await page.mouse.down();
          const steps = Math.max(2, Math.round((ms || 600) / 16));
          for (let k = 1; k <= steps; k++) { await page.mouse.move(x0 + ((x1 - x0) * k) / steps, y0 + ((y1 - y0) * k) / steps); await page.waitForTimeout(16); }
          await page.mouse.up();
          break;
        }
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
  // A further second at rest: an idle field makes no draws and no frame callbacks.
  const idle = opts.canvas ? await page.evaluate(async () => {
    const st = () => globalThis.exact.canvas2dState().filter((c) => c.surface.startsWith('field')).reduce((n, c) => n + c.draws, 0);
    const d0 = st(), a0 = window.__rec.adv.length;
    await new Promise((r) => setTimeout(r, 1000));
    return { draws: st() - d0, callbacks: window.__rec.adv.length - a0 };
  }) : null;
  const data = await page.evaluate(() => { window.__rec.stop = true; return { frames: window.__rec.frames, keys: window.__rec.keys, inputs: window.__rec.inputs, adv: window.__rec.adv, listAt: window.__rec.listAt }; }).catch(() => null);
  if (!data) fail('page navigated away; cannot read the recording (a goto action must be the last action or wait before sampling)');

  // ---- analysis ----
  // Time zero: the last trusted input of the last action, by the page's clock; with no input
  // (wait, hover, goto) the action's start.
  const mine = data.inputs.filter(([, t]) => t >= started);
  const lastDown = [...mine].reverse().find(([k]) => k === 'keydown' || k === 'pointerdown');
  const zero = opts.do.at(-1)?.startsWith('drag') ? mine.find(([k]) => k === 'pointerdown') : lastDown ?? mine.at(-1);
  const lastAction = zero ? zero[1] : started;
  const zeroFrom = zero ? zero[0] : 'action start';
  const frames = data.frames;
  const dts = frames.slice(1).map((f, i) => f.t - frames[i].t).sort((a, b) => a - b);
  const qd = (p) => (dts.length ? dts[Math.min(dts.length - 1, Math.floor(p * dts.length))] : 0);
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
      } else if (++still > 1) run = 0;
    }
    const dx = distinct(xs), dy = distinct(ys);
    const verdict = best === 0 && travel <= 1 ? 'still' : (best >= 4 ? 'eased' : 'jumped');
    if (last !== null) lastMove = Math.max(lastMove, last);
    watched.push({ key: data.keys[k], distinctX: dx, distinctY: dy, distinctW: distinct(rows.map(([, v]) => v[2])), distinctH: distinct(rows.map(([, v]) => v[3])),
      distinctOpacity: new Set(rows.map(([, v]) => Math.round(v[4] * 100) / 100)).size, travel: r1(travel), firstMoveMs: first === null ? null : Math.round(first), lastMoveMs: last === null ? null : Math.round(last), run: best, verdict });
  }

  // The canvas: the motion window is from the input to the last frame a field canvas asked for.
  let canvas = null;
  if (opts.canvas) {
    const after = frames.filter((f) => f.t >= lastAction);
    let lastAnim = -1;
    after.forEach((f, i) => { if (f.anim) lastAnim = i; });
    const motion = after.slice(0, lastAnim + 2);
    const iv = motion.slice(1).map((f, i) => f.t - motion[i].t);
    const firstFrame = after[0] ? after[0].t - lastAction : NaN;
    const end = motion.length ? motion[motion.length - 1].t : lastAction;
    const adv = data.adv.filter(([t]) => t >= lastAction && t <= end + 1).map(([, d]) => d);
    const listAfter = data.listAt.filter((t) => t >= lastAction);
    canvas = {
      frames: iv.length,
      interval: { median: r1(q(iv, 0.5)), p95: r1(q(iv, 0.95)), max: r1(iv.length ? Math.max(...iv) : NaN) },
      over20: iv.filter((v) => v > 20).length, over34: iv.filter((v) => v > 34).length,
      over20Share: iv.length ? `${Math.round((100 * iv.filter((v) => v > 20).length) / iv.length)}%` : '–',
      over34Share: iv.length ? `${Math.round((100 * iv.filter((v) => v > 34).length) / iv.length)}%` : '–',
      callback: { median: r1(q(adv, 0.5)), p95: r1(q(adv, 0.95)), max: r1(adv.length ? Math.max(...adv) : NaN), n: adv.length },
      firstFrameMs: r1(firstFrame),
      settledMs: Math.round(end - lastAction),
      listRedrawMs: listAfter.length ? r1(listAfter[0] - lastAction) : null,
      listLastMs: listAfter.length ? r1(listAfter[listAfter.length - 1] - lastAction) : null,
      idleDraws: idle?.draws ?? null, idleCallbacks: idle?.callbacks ?? null,
    };
  }

  const counts = {};
  for (const c of opts.count) counts[c] = await page.locator(c).count();
  const nodes = opts.nodes ? await page.evaluate(() => document.querySelectorAll('*').length) : null;
  const summary = {
    url: opts.url, viewport: [opts.width, opts.height], scale: opts.scale, reducedMotion: !!opts.reduced, dark: !!opts.dark, actions: opts.do, watch: opts.watch ?? null,
    zeroFrom, longestFrame: (() => { let m = null; frames.slice(1).forEach((f, i) => { const d = f.t - frames[i].t; if (f.t >= lastAction && (!m || d > m.ms)) m = { ms: r1(d), atMs: Math.round(f.t - lastAction) }; }); return m; })(),
    firstMoveMs: (() => { const v = watched.map((w) => w.firstMoveMs).filter((x) => x !== null); return v.length ? Math.min(...v) : null; })(),
    frames: frames.length, interval: { median: r1(qd(0.5)), p95: r1(qd(0.95)), max: r1(dts[dts.length - 1] ?? 0) },
    over20ms: dts.filter((d) => d > 20).length, over34ms: dts.filter((d) => d > 34).length,
    canvas, watched, watchedCount: watched.length, settledAfterMs: Math.round(lastMove), counts, nodes, pageErrors: errors.slice(0, 5),
  };

  console.log(`sample ${opts.url}  ${opts.width}x${opts.height} x${opts.scale}${opts.reduced ? '  reduced-motion' : ''}${opts.dark ? '  dark' : ''}`);
  console.log(`actions: ${opts.do.join('  ') || '(none)'}`);
  if (canvas) {
    console.log(`field: ${canvas.frames} frames in motion, settled ${canvas.settledMs} ms after the ${zeroFrom}`);
    console.log(`  interval ms: median ${canvas.interval.median}  p95 ${canvas.interval.p95}  max ${canvas.interval.max}   >20ms: ${canvas.over20} (${canvas.over20Share})  >34ms: ${canvas.over34} (${canvas.over34Share})`);
    console.log(`  frame callback ms: median ${canvas.callback.median}  p95 ${canvas.callback.p95}  max ${canvas.callback.max}  (${canvas.callback.n} callbacks)`);
    console.log(`  first frame ${canvas.firstFrameMs} ms after the input; the list redrawn at ${canvas.listRedrawMs ?? '–'} ms (last change ${canvas.listLastMs ?? '–'} ms)`);
    console.log(`  idle, the next second: ${canvas.idleDraws} field draws, ${canvas.idleCallbacks} frame callbacks`);
  } else {
    console.log(`frames: ${summary.frames}   interval ms: median ${summary.interval.median}  p95 ${summary.interval.p95}  max ${summary.interval.max}   >20ms: ${summary.over20ms}  >34ms: ${summary.over34ms}`);
  }
  if (summary.longestFrame) console.log(`longest frame: ${summary.longestFrame.ms} ms, ending ${summary.longestFrame.atMs} ms after the input (time zero: ${zeroFrom})`);
  if (opts.watch) {
    const tally = {};
    for (const w of watched) tally[w.verdict] = (tally[w.verdict] ?? 0) + 1;
    console.log(`watched ${watched.length} of '${opts.watch}': ${Object.entries(tally).map(([k, v]) => `${v} ${k}`).join(', ') || 'none'}`);
    console.log('  key                       dx  dy  dw  dh  travel   first  last   verdict  run');
    for (const w of watched) console.log(`  ${String(w.key).slice(0, 24).padEnd(24)} ${String(w.distinctX).padStart(3)} ${String(w.distinctY).padStart(3)} ${String(w.distinctW).padStart(3)} ${String(w.distinctH).padStart(3)} ${String(w.travel).padStart(7)}  ${String(w.firstMoveMs ?? '-').padStart(5)} ${String(w.lastMoveMs ?? '-').padStart(5)}   ${w.verdict.padEnd(6)}  ${w.run}`);
    if (summary.firstMoveMs !== null) console.log(`first move: ${summary.firstMoveMs} ms after the input (the stall before motion starts)`);
    console.log(`settled after ${summary.settledAfterMs} ms`);
  }
  for (const [c, n] of Object.entries(counts)) console.log(`count ${c}: ${n}`);
  if (nodes !== null) console.log(`DOM nodes: ${nodes}`);
  if (errors.length) console.log(`page errors (${errors.length}): ${errors[0]}`);
  if (opts.json) writeFileSync(opts.json, JSON.stringify({ ...summary, raw: data }, null, 1));
}

// What one pointer move over the field costs the main thread, from a Chrome trace: every
// task in a window of one move a frame, less a control that sends the same events where
// nothing listens (the page's root element).
async function pointerCost(page, browser, opts) {
  const frames = opts.frames ?? 90;
  const box = await page.evaluate(() => {
    const t = document.querySelector('[data-testid="table"]').getBoundingClientRect();
    return { x: t.x, y: t.y, w: t.width };
  });
  // A sweep across the field band (table y 128..288), one point a frame.
  const pts = Array.from({ length: frames }, (_, i) => [box.x + 260 + ((i * 11) % Math.max(200, box.w - 320)), box.y + 140 + ((i * 7) % 140)]);
  async function window_(moving) {
    await browser.startTracing(page, { categories: ['devtools.timeline', 'disabled-by-default-devtools.timeline'] });
    await page.evaluate(async ({ pts, moving, frames }) => {
      for (let i = 0; i < frames; i++) {
        await new Promise((r) => requestAnimationFrame(r));
        if (!moving) continue;
        const [x, y] = pts[i % pts.length];
        const at = moving === 'control' ? document.documentElement : (document.elementFromPoint(x, y) ?? document.body);
        if (at !== globalThis.__prev) {
          globalThis.__prev?.dispatchEvent(new PointerEvent('pointerleave', { clientX: x, clientY: y, pointerId: 1, isPrimary: true, pointerType: 'mouse' }));
          at.dispatchEvent(new PointerEvent('pointerenter', { clientX: x, clientY: y, pointerId: 1, isPrimary: true, pointerType: 'mouse' }));
          globalThis.__prev = at;
        }
        at.dispatchEvent(new PointerEvent('pointermove', { clientX: x, clientY: y, bubbles: true, composed: true, pointerId: 1, isPrimary: true, pointerType: 'mouse', buttons: 0 }));
        at.dispatchEvent(new PointerEvent('pointerover', { clientX: x, clientY: y, bubbles: true, composed: true, pointerId: 1, isPrimary: true, pointerType: 'mouse' }));
      }
      await new Promise((r) => requestAnimationFrame(r));
      await new Promise((r) => requestAnimationFrame(r));
    }, { pts, moving, frames });
    const buf = await browser.stopTracing();
    const trace = JSON.parse(buf.toString());
    const ev = trace.traceEvents ?? trace;
    const main = ev.find((e) => e.name === 'thread_name' && e.args?.name === 'CrRendererMain' && ev.some((f) => f.pid === e.pid && f.name === 'FireAnimationFrame'));
    const on = ev.filter((e) => e.pid === main.pid && e.tid === main.tid && e.ph === 'X');
    const tasks = on.filter((e) => e.name === 'RunTask' || e.name === 'ThreadControllerImpl::RunTask');
    const sum = (name) => on.filter((e) => e.name === name).reduce((s, e) => s + e.dur, 0) / 1000;
    const busy = tasks.reduce((s, e) => s + e.dur, 0) / 1000;
    return { perFrame: busy / frames, longest: Math.max(...tasks.map((e) => e.dur / 1000)),
      script: (sum('FunctionCall') + sum('FireAnimationFrame') + sum('EventDispatch') + sum('RunMicrotasks')) / frames,
      style: sum('UpdateLayoutTree') / frames, layout: sum('Layout') / frames, paint: (sum('Paint') + sum('PrePaint') + sum('Layerize')) / frames };
  }
  const f2 = (v) => (Math.round(v * 100) / 100).toFixed(2);
  const idle = await window_(false);
  const control = await window_('control');
  const moving = await window_(true);
  const shown = await page.evaluate(() => !!document.querySelector('[data-testid="loupe-card"]'));
  console.log(`pointer over the field, x${opts.scale}: per frame idle ${f2(idle.perFrame)} ms, the driver's own events ${f2(control.perFrame)} ms, moving ${f2(moving.perFrame)} ms`);
  console.log(`  one move costs ${f2(moving.perFrame - control.perFrame)} ms of main thread (script ${f2(moving.script - control.script)}, style ${f2(moving.style - control.style)}, layout ${f2(moving.layout - control.layout)}, paint ${f2(moving.paint - control.paint)}); longest task ${f2(moving.longest)} ms; card shown at the end: ${shown}`);
  return moving.perFrame - control.perFrame;
}
