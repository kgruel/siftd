// Writes the sieve's sound family to assets/sounds/*.wav, and measures it:
//   bun tools/gen-sounds.ts            write the WAVs and the README table
//   bun tools/gen-sounds.ts --check    re-measure the written files; exit 1 if a constraint breaks
// Dry and material: noise, filters and envelopes only. No sine pings, no tails, no pitch.
// Deterministic: a seeded PRNG per file, so every run writes the same bytes.
// Format: mono, 44.1 kHz, 16-bit PCM, 44-byte header (Exact accepts 8-96 kHz; its demo kits
// are 11/22 kHz, but the top octave is what makes sand sound like sand).
import { existsSync, readFileSync, statSync } from 'node:fs';

const SR = 44100;
const OUT = new URL('../assets/sounds/', import.meta.url);

// ---------- building blocks ----------

// mulberry32: a small seeded PRNG, uniform in [0, 1).
function mulberry32(seed: number): () => number {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

const ms = (t: number) => Math.round((t * SR) / 1000);
const noise = (rnd: () => number, n: number) => Float64Array.from({ length: n }, () => rnd() * 2 - 1);

// RBJ biquad (direct form I). Coefficients may be recomputed per sample for a sweep.
type Kind = 'lp' | 'hp' | 'bp';
function coeffs(kind: Kind, f: number, q: number) {
  const w = (2 * Math.PI * Math.min(f, SR * 0.45)) / SR;
  const c = Math.cos(w);
  const al = Math.sin(w) / (2 * q);
  let b0: number, b1: number, b2: number;
  if (kind === 'lp') { b0 = (1 - c) / 2; b1 = 1 - c; b2 = b0; }
  else if (kind === 'hp') { b0 = (1 + c) / 2; b1 = -(1 + c); b2 = b0; }
  else { b0 = al; b1 = 0; b2 = -al; } // bandpass, 0 dB peak
  const a0 = 1 + al;
  return { b0: b0 / a0, b1: b1 / a0, b2: b2 / a0, a1: (-2 * c) / a0, a2: (1 - al) / a0 };
}
function filter(x: Float64Array, kind: Kind, f: number | ((i: number) => number), q: number): Float64Array {
  const y = new Float64Array(x.length);
  let x1 = 0, x2 = 0, y1 = 0, y2 = 0;
  let k = typeof f === 'number' ? coeffs(kind, f, q) : null;
  for (let i = 0; i < x.length; i++) {
    if (typeof f === 'function') k = coeffs(kind, f(i), q);
    const c = k!;
    const v = c.b0 * x[i]! + c.b1 * x1 + c.b2 * x2 - c.a1 * y1 - c.a2 * y2;
    x2 = x1; x1 = x[i]!; y2 = y1; y1 = v; y[i] = v;
  }
  return y;
}

// Two cascaded low-passes: a 24 dB/oct skirt, so the top of the noise really goes.
const lp2 = (x: Float64Array, f: number) => filter(filter(x, 'lp', f, 0.7), 'lp', f, 0.7);

// Envelopes. `hit` is a click-free percussive contact: a raised-cosine attack of `att` ms,
// then exponential decay with time constant `tau` ms, starting at `at` ms.
function hit(n: number, at: number, att: number, tau: number): Float64Array {
  const e = new Float64Array(n);
  const s = ms(at), a = Math.max(1, ms(att));
  for (let i = s; i < n; i++) {
    const j = i - s;
    const rise = j < a ? 0.5 - 0.5 * Math.cos((Math.PI * j) / a) : 1;
    e[i] = rise * Math.exp(-(j / SR) * 1000 / tau);
  }
  return e;
}
const mul = (a: Float64Array, b: Float64Array) => a.map((v, i) => v * b[i]!);
function mix(n: number, ...parts: [Float64Array, number][]): Float64Array {
  const o = new Float64Array(n);
  for (const [p, g] of parts) for (let i = 0; i < n; i++) o[i]! += (p[i] ?? 0) * g;
  return o;
}

// Raised-cosine fade in and out over `a` / `b` ms, so the first and last samples are exactly 0.
function edges(x: Float64Array, a: number, b: number): Float64Array {
  const n = x.length, fa = ms(a), fb = ms(b);
  const y = Float64Array.from(x);
  for (let i = 0; i < fa; i++) y[i]! *= 0.5 - 0.5 * Math.cos((Math.PI * i) / fa);
  for (let i = 0; i < fb; i++) y[n - 1 - i]! *= 0.5 - 0.5 * Math.cos((Math.PI * i) / fb);
  y[0] = 0; y[n - 1] = 0;
  return y;
}
// Remove DC, re-apply the edges, scale to a peak in dBFS.
function finish(x: Float64Array, peakDb: number, fadeIn: number, fadeOut: number): Float64Array {
  let m = 0;
  for (const v of x) m += v;
  m /= x.length;
  const y = edges(x.map((v) => v - m), fadeIn, fadeOut);
  // edges() re-introduces a hair of DC; take it out once more, away from the ends.
  let m2 = 0;
  for (const v of y) m2 += v;
  m2 /= y.length;
  const z = edges(y.map((v) => v - m2), fadeIn, fadeOut);
  let pk = 0;
  for (const v of z) pk = Math.max(pk, Math.abs(v));
  const g = Math.pow(10, peakDb / 20) / pk;
  return z.map((v) => v * g);
}

// ---------- the family ----------
// Each recipe returns float samples already shaped, edged and scaled to its peak.

// One sand grain on thick paper: a high-passed noise transient (the grain) plus a very
// short low-passed noise thump (the paper giving). `bright` is the transient's band,
// `body` the thump's level (taste: more body = heavier, less glassy grain).
function grain(seed: number, len: number, bright: number, tau: number, bodyHz: number, body: number, bounce: number): Float64Array {
  const r = mulberry32(seed), n = ms(len);
  let tr = lp2(filter(noise(r, n), 'hp', bright * 0.5, 0.7), bright * 1.6);
  tr = mul(tr, hit(n, 0, 1.0, tau));
  // A micro-bounce: the grain skips once, quieter and a touch later.
  if (bounce > 0) tr = mix(n, [tr, 1], [mul(lp2(filter(noise(r, n), 'bp', bright * 1.1, 0.9), bright * 2), hit(n, 5.5, 0.4, tau * 0.8)), bounce]);
  const th = mul(filter(noise(r, n), 'lp', bodyHz, 0.8), hit(n, 0, 1.0, 4));
  return finish(mix(n, [tr, 1], [th, body]), -20, 1.0, 4);
}

// A grain stopped by a fine wire screen: duller than a grain, with a few narrow,
// quickly damped noise resonances for the faint metal (noise-excited, so no hummable pitch).
function held(): Float64Array {
  const r = mulberry32(404), n = ms(38);
  const base = mul(filter(noise(r, n), 'bp', 900, 1.1), hit(n, 0, 0.8, 6));
  const metal = mix(n,
    [mul(filter(noise(r, n), 'bp', 2350, 9), hit(n, 0, 0.8, 7)), 1.0], // taste: metal amount
    [mul(filter(noise(r, n), 'bp', 3900, 9), hit(n, 0, 0.8, 5)), 0.5]);
  const out = filter(mix(n, [base, 1], [metal, 0.5]), 'lp', 1800, 0.7);
  return finish(out, -17, 1.0, 6);
}

// A small wooden frame set down on a stone bench: soft low knock (wood body, noise-excited
// at two low resonances), a dull stone-contact bloom, slow 3 ms attack so there is no click.
function stand(): Float64Array {
  const r = mulberry32(2024), n = ms(80);
  const knock = mul(filter(noise(r, n), 'bp', 170, 2.5), hit(n, 0, 3, 16));
  const wood = mul(filter(noise(r, n), 'bp', 430, 2), hit(n, 0, 2.5, 9));
  const stone = mul(filter(noise(r, n), 'bp', 1300, 0.9), hit(n, 0, 2, 5));
  const soft = filter(filter(mix(n, [knock, 1], [wood, 0.55], [stone, 0.2]), 'lp', 1100, 0.7), 'lp', 1100, 0.7); // a stone bench is dull
  return finish(soft, -12.2, 3, 12);
}

// A mesh lifted out: grains sliding off. Noise through a band-pass sweeping up (taste:
// 800 -> 2200 Hz), grainy via a slow random amplitude, fading in over ~10 ms.
function lift(): Float64Array {
  const r = mulberry32(77), n = ms(120);
  const sweep = (i: number) => 800 * Math.pow(2.75, i / n);
  const x = lp2(filter(noise(r, n), 'bp', sweep, 1.3), 3000);
  const tex = filter(noise(r, n), 'lp', 220, 0.7).map((v) => 0.65 + 2.2 * v); // grain texture
  const env = new Float64Array(n);
  const fi = ms(10), fo = ms(45);
  for (let i = 0; i < n; i++) {
    const up = i < fi ? 0.5 - 0.5 * Math.cos((Math.PI * i) / fi) : 1;
    const down = i > n - fo ? 0.5 + 0.5 * Math.cos((Math.PI * (i - (n - fo))) / fo) : 1;
    env[i] = up * down * (0.6 + 0.4 * (i / n));
  }
  return finish(mul(mul(x, tex.map((v) => Math.max(0.1, v))), env), -15, 10, 15);
}

// A mesh turned over: two quick soft contacts 35 ms apart, the second a little lighter
// and higher (taste: spacing and the 0.75 ratio).
function turn(): Float64Array {
  const r = mulberry32(31), n = ms(85);
  const one = (at: number, hz: number, tau: number) => mul(filter(noise(r, n), 'bp', hz, 1.2), hit(n, at, 1.5, tau));
  return finish(mix(n, [one(0, 650, 7), 1], [one(35, 820, 7), 0.75]), -15, 1.5, 12);
}

// One sheet of heavy paper moved on a desk: broadband band-limited noise, soft 14 ms attack,
// with a slow flutter so it rustles rather than hisses.
function open(): Float64Array {
  const r = mulberry32(555), n = ms(110);
  const x = lp2(filter(noise(r, n), 'hp', 300, 0.7), 4500);
  const flutter = filter(noise(r, n), 'lp', 60, 0.7).map((v) => 0.7 + 2.5 * v);
  const env = new Float64Array(n);
  const fi = ms(14), fo = ms(55);
  for (let i = 0; i < n; i++) {
    const up = i < fi ? 0.5 - 0.5 * Math.cos((Math.PI * i) / fi) : 1;
    const down = i > n - fo ? 0.5 + 0.5 * Math.cos((Math.PI * (i - (n - fo))) / fo) : 1;
    env[i] = up * down;
  }
  return finish(mul(mul(x, flutter.map((v) => Math.max(0.15, v))), env), -15, 14, 30);
}

// The time brush: very soft continuous grain hiss, retriggered. A symmetric sine-squared
// window, so two copies overlapped by half sum to constant gain: they crossfade with themselves.
function brush(): Float64Array {
  const r = mulberry32(9), n = ms(70);
  const x = lp2(filter(noise(r, n), 'hp', 1200, 0.7), 5600);
  const tex = filter(noise(r, n), 'lp', 900, 0.7).map((v) => Math.max(0.2, 0.7 + 2 * v)); // sparse, grainy
  const w = new Float64Array(n);
  for (let i = 0; i < n; i++) w[i] = Math.pow(Math.sin((Math.PI * i) / (n - 1)), 2);
  const out = mul(mul(x, tex), w);
  // Normalise without touching the window's symmetry: edges already 0, DC removal is a scalar offset times w.
  let m = 0, ws = 0;
  for (let i = 0; i < n; i++) { m += out[i]!; ws += w[i]!; }
  const y = out.map((v, i) => v - (m / ws) * w[i]!);
  let pk = 0;
  for (const v of y) pk = Math.max(pk, Math.abs(v));
  return y.map((v) => (v * Math.pow(10, -22 / 20)) / pk);
}

type Recipe = { name: string; event: string; make: () => Float64Array };
const FAMILY: Recipe[] = [
  { name: 'grain-a', event: 'a grain lands in the pan (bright, thin)', make: () => grain(11, 16, 3700, 2.2, 600, 0.35, 0) },
  { name: 'grain-b', event: 'a grain lands in the pan (middle, one skip)', make: () => grain(12, 22, 2900, 3.0, 450, 0.5, 0.45) },
  { name: 'grain-c', event: 'a grain lands in the pan (dull, bodied)', make: () => grain(13, 28, 1950, 4.0, 300, 0.9, 0) },
  { name: 'held', event: 'a grain stopped by a mesh', make: held },
  { name: 'stand', event: 'a mesh is stood up', make: stand },
  { name: 'lift', event: 'a mesh is lifted out', make: lift },
  { name: 'turn', event: 'a mesh is turned over', make: turn },
  { name: 'open', event: 'a conversation is opened', make: open },
  { name: 'brush', event: 'the time brush is dragged', make: brush },
];

// ---------- WAV io ----------
function wavBytes(x: Float64Array): Uint8Array {
  const b = new Uint8Array(44 + x.length * 2);
  const v = new DataView(b.buffer);
  const tag = (o: number, s: string) => [...s].forEach((c, i) => (b[o + i] = c.charCodeAt(0)));
  tag(0, 'RIFF'); v.setUint32(4, 36 + x.length * 2, true); tag(8, 'WAVE');
  tag(12, 'fmt '); v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true);
  v.setUint32(24, SR, true); v.setUint32(28, SR * 2, true); v.setUint16(32, 2, true); v.setUint16(34, 16, true);
  tag(36, 'data'); v.setUint32(40, x.length * 2, true);
  x.forEach((s, i) => v.setInt16(44 + i * 2, Math.max(-32768, Math.min(32767, Math.round(s * 32767))), true));
  return b;
}
function readWav(path: URL): { x: Float64Array; sr: number; bytes: number; header: string } {
  const buf = readFileSync(path);
  const v = new DataView(buf.buffer, buf.byteOffset, buf.byteLength);
  const s = (o: number) => String.fromCharCode(buf[o]!, buf[o + 1]!, buf[o + 2]!, buf[o + 3]!);
  let header = '';
  if (s(0) !== 'RIFF' || s(8) !== 'WAVE' || s(12) !== 'fmt ' || s(36) !== 'data') header += 'not a plain 44-byte-header WAV; ';
  if (v.getUint16(20, true) !== 1 || v.getUint16(22, true) !== 1 || v.getUint16(34, true) !== 16) header += 'not mono 16-bit PCM; ';
  const n = v.getUint32(40, true) / 2;
  const x = new Float64Array(n);
  for (let i = 0; i < n; i++) x[i] = v.getInt16(44 + i * 2, true) / 32768;
  return { x, sr: v.getUint32(24, true), bytes: buf.length, header };
}

// ---------- measurement ----------
const db = (a: number) => 20 * Math.log10(Math.max(a, 1e-9));

// Radix-2 FFT magnitude spectrum of the zero-padded file.
function centroid(x: Float64Array): number {
  let N = 1;
  while (N < x.length * 2 || N < 4096) N <<= 1;
  const re = new Float64Array(N), im = new Float64Array(N);
  re.set(x);
  for (let i = 1, j = 0; i < N; i++) {
    let bit = N >> 1;
    for (; j & bit; bit >>= 1) j ^= bit;
    j ^= bit;
    if (i < j) { [re[i], re[j]] = [re[j]!, re[i]!]; }
  }
  for (let len = 2; len <= N; len <<= 1) {
    const ang = (-2 * Math.PI) / len;
    for (let i = 0; i < N; i += len) {
      for (let k = 0; k < len / 2; k++) {
        const wr = Math.cos(ang * k), wi = Math.sin(ang * k);
        const a = i + k, b = i + k + len / 2;
        const tr = re[b]! * wr - im[b]! * wi, ti = re[b]! * wi + im[b]! * wr;
        re[b] = re[a]! - tr; im[b] = im[a]! - ti; re[a]! += tr; im[a]! += ti;
      }
    }
  }
  let num = 0, den = 0;
  for (let k = 1; k < N / 2; k++) {
    const m = Math.hypot(re[k]!, im[k]!);
    num += ((k * SR) / N) * m; den += m;
  }
  return num / den;
}

// -20 dB decay: from the loudest 1 ms RMS window to the last window within 20 dB of it.
function decay20(x: Float64Array): number {
  const w = ms(1), env: number[] = [];
  for (let s = 0; s + w <= x.length; s += w >> 1) {
    let e = 0;
    for (let i = s; i < s + w; i++) e += x[i]! * x[i]!;
    env.push(Math.sqrt(e / w));
  }
  const top = Math.max(...env), at = env.indexOf(top);
  let last = at;
  env.forEach((e, i) => { if (i >= at && e >= top / 10) last = i; });
  return ((last - at) * (w >> 1) * 1000) / SR;
}

type Row = { name: string; event: string; ms: number; peak: number; rms: number; cent: number; d20: number; bytes: number; first: number; last: number; dc: number; sr: number; header: string; x: Float64Array };
function measure(r: Recipe): Row {
  const f = readWav(new URL(`${r.name}.wav`, OUT));
  let pk = 0, e = 0, m = 0;
  for (const v of f.x) { pk = Math.max(pk, Math.abs(v)); e += v * v; m += v; }
  return { name: r.name, event: r.event, ms: (f.x.length * 1000) / f.sr, peak: db(pk), rms: db(Math.sqrt(e / f.x.length)), cent: centroid(f.x), d20: decay20(f.x), bytes: f.bytes, first: f.x[0]!, last: f.x[f.x.length - 1]!, dc: m / f.x.length, sr: f.sr, header: f.header, x: f.x };
}

const LIMITS: Record<string, { len: [number, number]; peak: number }> = {
  'grain-a': { len: [14, 30], peak: -18 }, 'grain-b': { len: [14, 30], peak: -18 }, 'grain-c': { len: [14, 30], peak: -18 },
  held: { len: [25, 45], peak: -12 }, stand: { len: [60, 90], peak: -12 }, lift: { len: [90, 140], peak: -12 },
  turn: { len: [70, 100], peak: -12 }, open: { len: [80, 130], peak: -12 }, brush: { len: [60, 80], peak: -18 },
};

function check(rows: Row[]): string[] {
  const bad: string[] = [];
  const edgeMs = (x: Float64Array) => {
    // the file must rise from 0 over >= 1 ms: the first 1 ms stays below its own later peak
    const k = ms(1) - 1; let pk = 0;
    for (const v of x) pk = Math.max(pk, Math.abs(v));
    return Math.abs(x[k]!) < pk * 0.9 && Math.abs(x[x.length - 1 - k]!) < pk * 0.9;
  };
  for (const r of rows) {
    const L = LIMITS[r.name]!;
    if (r.header) bad.push(`${r.name}: ${r.header}`);
    if (r.sr !== 44100) bad.push(`${r.name}: sample rate ${r.sr}`);
    if (r.peak > L.peak) bad.push(`${r.name}: peak ${r.peak.toFixed(1)} dBFS above ${L.peak}`);
    if (r.first !== 0 || r.last !== 0) bad.push(`${r.name}: end samples ${r.first}, ${r.last} are not 0`);
    if (!edgeMs(r.x)) bad.push(`${r.name}: edge fade shorter than 1 ms`);
    if (Math.abs(r.dc) >= 0.001) bad.push(`${r.name}: DC ${r.dc}`);
    if (r.bytes >= 20 * 1024) bad.push(`${r.name}: ${r.bytes} bytes`);
    if (r.ms < L.len[0] || r.ms > L.len[1]) bad.push(`${r.name}: ${r.ms.toFixed(1)} ms outside ${L.len[0]}-${L.len[1]}`);
  }
  const by = (n: string) => rows.find((r) => r.name === n)!;
  // Paper, not glass: centroid ceilings (Hz), and stand is the loudest by RMS.
  for (const [n, hz] of [['held', 1700], ['open', 3500], ['lift', 3500]] as const) if (by(n).cent > hz) bad.push(`${n}: centroid ${by(n).cent.toFixed(0)} Hz above ${hz}`);
  if (by('brush').cent < 3700 || by('brush').cent > 4300) bad.push(`brush: centroid ${by('brush').cent.toFixed(0)} Hz outside 3700-4300`);
  for (const [n, hz] of [['grain-a', 4300], ['grain-b', 3300], ['grain-c', 2500]] as const) if (Math.abs(by(n).cent / hz - 1) > 0.1) bad.push(`${n}: centroid ${by(n).cent.toFixed(0)} Hz not within 10% of ${hz}`);
  for (const r of rows) if (r.name !== 'stand' && r.rms >= by('stand').rms) bad.push(`stand is not the loudest by RMS (${r.name} ${r.rms.toFixed(1)} dBFS)`);
  const g = ['grain-a', 'grain-b', 'grain-c'].map((n) => by(n).cent);
  const mean = g.reduce((a, b) => a + b, 0) / 3;
  if (by('held').cent > 0.7 * mean) bad.push(`held centroid ${by('held').cent.toFixed(0)} Hz is not 30% below the grain mean ${mean.toFixed(0)} Hz`);
  const s = [...g].sort((a, b) => a - b);
  if (s[1]! / s[0]! < 1.12 || s[2]! / s[1]! < 1.12) bad.push(`grain centroids ${g.map((v) => v.toFixed(0)).join(', ')} differ by less than 12%`);
  const b = by('brush').x, q = Math.floor(b.length / 4);
  let sym = true;
  const half = (a: number, z: number) => { let e = 0; for (let i = a; i < z; i++) e += b[i]! ** 2; return e; };
  if (Math.abs(db(Math.sqrt(half(0, 2 * q) / half(b.length - 2 * q, b.length)))) > 3) sym = false;
  if (!sym) bad.push('brush: fade in and out are not balanced (halves differ by > 3 dB)');
  return bad;
}

function table(rows: Row[]): string {
  const head = '| file | event | length ms | peak dBFS | RMS dBFS | centroid Hz | -20 dB decay ms |\n|---|---|---|---|---|---|---|';
  return head + '\n' + rows.map((r) => `| ${r.name}.wav | ${r.event} | ${r.ms.toFixed(1)} | ${r.peak.toFixed(1)} | ${r.rms.toFixed(1)} | ${r.cent.toFixed(0)} | ${r.d20.toFixed(1)} |`).join('\n');
}

// ---------- main ----------
const checking = process.argv.includes('--check');
if (!checking) {
  for (const r of FAMILY) await Bun.write(new URL(`${r.name}.wav`, OUT), wavBytes(r.make()));
}
if (FAMILY.some((r) => !existsSync(new URL(`${r.name}.wav`, OUT)))) { console.error('missing WAVs: run without --check first'); process.exit(1); }
const rows = FAMILY.map(measure);
const t = table(rows);
console.log(t);
if (!checking) {
  await Bun.write(new URL('README.md', OUT), `# ui/assets/sounds

${t}

Centroid is the magnitude-spectrum centroid of the whole file; the -20 dB decay is the time from the loudest 1 ms RMS window to the last one within 20 dB of it.

These nine one-shots are synthesised from seeded noise, filters and envelopes (no oscillators, no samples), mono 16-bit 44.1 kHz, quiet and edge-faded so they overlap cleanly. They are generated: regenerate with \`bun ui/tools/gen-sounds.ts\` (\`--check\` re-measures them); made here, no third-party samples, so no licence question.
`);
}
const bad = check(rows);
if (bad.length) { console.error('\nFAILED:\n' + bad.map((b) => '  ' + b).join('\n')); process.exit(1); }
console.log(`\nok: ${rows.length} files, all constraints hold`);
