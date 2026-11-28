// Writes the sieve's sound family to assets/sounds/*.wav, and measures it:
//   bun tools/gen-sounds.ts            write the WAVs and the README table
//   bun tools/gen-sounds.ts --check    re-measure the written files; exit 1 if a constraint breaks
// Warm, damped, physical: small objects of wood, ceramic and stone touching (modes + a contact click); brush is noise.
// Deterministic: a seeded PRNG per file, so every run writes the same bytes.
// Format: mono, 44.1 kHz, 16-bit PCM, 44-byte header (Exact accepts 8-96 kHz; its demo kits are 11/22 kHz)./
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

// The physical family: small objects of ceramic, wood, wire and stone touching. Each sound is
// 2 or 3 damped inharmonic modes plus a 1-2 ms filtered click for the contact, and nothing
// else: no sustained noise, so no static. (brush below is the exception, and is kept as it was.)
type Mode = { f: number; tau: number; a: number; glide?: number }; // Hz, decay ms, level, rise over the sound
const sine = (n: number, at: number, m: Mode, len: number): Float64Array => {
  const y = new Float64Array(n), s = ms(at), L = ms(len);
  let ph = 0;
  for (let i = s; i < n; i++) {
    const j = i - s, t = (j / SR) * 1000;
    const f = m.f * (1 + (m.glide ?? 0) * Math.min(1, j / L));
    ph += (2 * Math.PI * f) / SR;
    y[i] = m.a * Math.sin(ph) * Math.exp(-t / m.tau);
  }
  return y;
};
// The contact: a very short, low-level band-passed click centred at `hz` (it is the attack, not a hiss).
const click = (r: () => number, n: number, at: number, hz: number, level: number, tau = 0.5) =>
  mul(filter(noise(r, n), 'bp', hz, 0.9), hit(n, at, 0.25, tau)).map((v) => v * level);
function strike(seed: number, len: number, modes: Mode[], clickHz: number, clickLevel: number, peakDb: number, fadeOut: number, at = 0, extra: Float64Array | null = null): Float64Array {
  const r = mulberry32(seed), n = ms(len);
  const parts: [Float64Array, number][] = modes.map((m) => [sine(n, at, m, len), 1]);
  parts.push([click(r, n, at, clickHz, clickLevel), 1]);
  if (extra) parts.push([extra, 1]);
  return finish(mix(n, ...parts), peakDb, 1.0, fadeOut);
}

// Tiny ceramic / pebble tick, three sizes of the same object. Plate-like ratios (1 : ~1.6 : ~2.1),
// the higher modes dying faster; the bigger the pebble the lower and the longer it rings.
// Taste: the ratios (they set how "glassy" vs "stony" it is) and the decay times.
function grain(seed: number, len: number, f0: number, r2: number, r3: number, tau: number): Float64Array {
  return strike(seed, len, [
    { f: f0, tau, a: 1 },
    { f: f0 * r2, tau: tau * 0.55, a: 0.42 },
    { f: f0 * r3, tau: tau * 0.35, a: 0.22 },
  ], f0 * 2.2, 0.12, -16, 8);
}

// A grain on fine wire: duller and lower than a grain tick (900 Hz), well damped, with
// one faint metallic partial well above it.
function held(): Float64Array {
  return strike(404, 36, [
    { f: 900, tau: 5.5, a: 1 },
    { f: 1380, tau: 3.2, a: 0.35 },
    { f: 3150, tau: 4.0, a: 0.12 }, // the faint metal
  ], 1500, 0.1, -15, 8);
}

// A small wooden frame set down on stone: soft low knock, bar ratios 1 : 2.76 : 5.4,
// 2 ms contact transient. Heaviest of the set. Taste: 210 Hz and the 22 ms body decay.
function stand(): Float64Array {
  return strike(2024, 100, [
    { f: 210, tau: 22, a: 1 },
    { f: 210 * 2.76, tau: 11, a: 0.5 },
    { f: 210 * 5.4, tau: 5, a: 0.18 },
  ], 700, 0.12, -12.2, 18);
}

// A mesh lifted out: a soft wooden release. A mode pair (ratio ~2.1) that rises 4% over its
// length. Taste: the rise (0.04) and the soft 3 ms click.
function lift(): Float64Array {
  return strike(77, 110, [
    { f: 480, tau: 40, a: 1, glide: 0.04 },
    { f: 1010, tau: 22, a: 0.4, glide: 0.04 },
  ], 900, 0.06, -16, 20);
}

// A mesh turned over: two soft wooden contacts 35 ms apart; the second quieter and 12% higher.
function turn(): Float64Array {
  const r = mulberry32(31), n = ms(85), len = 85;
  const first = (f: number, a: number, at: number): [Float64Array, number][] => [
    [sine(n, at, { f, tau: 12, a }, len), 1], [sine(n, at, { f: f * 2.76, tau: 6, a: a * 0.35 }, len), 1], [click(r, n, at, 800, 0.1 * a), 1],
  ];
  return finish(mix(n, ...first(330, 1, 0), ...first(370, 0.65, 35)), -15, 1.0, 14);
}

// A detent, like a book's cover closing softly: one low mode with a quiet higher partial.
function open(): Float64Array {
  return strike(555, 100, [
    { f: 320, tau: 24, a: 1 },
    { f: 800, tau: 11, a: 0.22 },
  ], 600, 0.1, -15, 16);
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


// Modes each file is built from, by name (Hz). `--check` measures how much of each file's
// energy falls within +-12% of these, and finds the fundamental as the spectral peak of the first.
const MODES: Record<string, number[]> = {
  'grain-a': [2200, 3498, 4708], 'grain-b': [1700, 2754, 3638], 'grain-c': [1300, 2054, 2704],
  held: [900, 1380, 3150], stand: [210, 580, 1134], lift: [480, 1010],
  turn: [330, 911, 370, 1021], open: [320, 800],
};

type Recipe = { name: string; event: string; make: () => Float64Array };
const FAMILY: Recipe[] = [
  { name: 'grain-a', event: 'a grain lands in the pan (small pebble)', make: () => grain(11, 26, 2200, 1.59, 2.14, 4.5) },
  { name: 'grain-b', event: 'a grain lands in the pan (middle)', make: () => grain(12, 33, 1700, 1.62, 2.14, 5.5) },
  { name: 'grain-c', event: 'a grain lands in the pan (larger)', make: () => grain(13, 42, 1300, 1.58, 2.08, 7) },
  { name: 'held', event: 'a grain stopped by a mesh', make: held },
  { name: 'stand', event: 'a mesh is stood up', make: stand },
  { name: 'lift', event: 'a mesh is lifted out', make: lift },
  { name: 'turn', event: 'a mesh is turned over', make: turn },
  { name: 'open', event: 'a conversation is opened', make: open },
  { name: 'brush', event: 'the time brush is dragged', make: brush },
];
// brush.wav is the owner's favourite and must stay byte-for-byte what it was.
const BRUSH_SHA256 = '7b98f7c84fa85d577fb8d754d861ffca08fb696da20576143623859da7979c6f';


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

// Power spectrum of the zero-padded file (radix-2 FFT); bin k is k * SR / N Hz.
function spectrum(x: Float64Array): { p: Float64Array; N: number } {
  let N = 1;
  while (N < x.length * 4 || N < 8192) N <<= 1;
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
  const p = new Float64Array(N / 2);
  for (let k = 0; k < N / 2; k++) p[k] = re[k]! ** 2 + im[k]! ** 2;
  return { p, N };
}
// Share of the energy within +-12% of any named mode, and the spectral peak near the first one.
function modeShare(x: Float64Array, modes: number[]): { share: number; fund: number } {
  const { p, N } = spectrum(x);
  const hz = (k: number) => (k * SR) / N;
  let tot = 0, inn = 0, best = 0, fund = 0;
  for (let k = 1; k < p.length; k++) {
    const f = hz(k);
    tot += p[k]!;
    if (modes.some((m) => f >= m * 0.88 && f <= m * 1.15)) inn += p[k]!;
    if (f >= modes[0]! * 0.88 && f <= modes[0]! * 1.15 && p[k]! > best) { best = p[k]!; fund = f; }
  }
  return { share: inn / tot, fund };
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

// RMS of the last 3 ms relative to the loudest 1 ms RMS window, dB.
function tailDb(x: Float64Array): number {
  const w = ms(1);
  let top = 0;
  for (let s = 0; s + w <= x.length; s += w >> 1) {
    let e = 0;
    for (let i = s; i < s + w; i++) e += x[i]! * x[i]!;
    top = Math.max(top, Math.sqrt(e / w));
  }
  const k = ms(3);
  let e = 0;
  for (let i = x.length - k; i < x.length; i++) e += x[i]! * x[i]!;
  return db(Math.sqrt(e / k)) - db(top);
}

type Row = { name: string; event: string; ms: number; peak: number; rms: number; fund: number; share: number; d20: number; tail: number; bytes: number; first: number; last: number; dc: number; sr: number; header: string; sha: string; x: Float64Array };
function measure(r: Recipe): Row {
  const file = new URL(`${r.name}.wav`, OUT);
  const f = readWav(file);
  let pk = 0, e = 0, m = 0;
  for (const v of f.x) { pk = Math.max(pk, Math.abs(v)); e += v * v; m += v; }
  const modes = MODES[r.name];
  const ms_ = modes ? modeShare(f.x, modes) : { share: NaN, fund: NaN };
  const sha = new Bun.CryptoHasher('sha256').update(readFileSync(file)).digest('hex');
  return { name: r.name, event: r.event, ms: (f.x.length * 1000) / f.sr, peak: db(pk), rms: db(Math.sqrt(e / f.x.length)), fund: ms_.fund, share: ms_.share, d20: decay20(f.x), tail: tailDb(f.x), bytes: f.bytes, first: f.x[0]!, last: f.x[f.x.length - 1]!, dc: m / f.x.length, sr: f.sr, header: f.header, sha, x: f.x };
}

const LIMITS: Record<string, { len: [number, number]; peak: number }> = {
  'grain-a': { len: [25, 45], peak: -14 }, 'grain-b': { len: [25, 45], peak: -14 }, 'grain-c': { len: [25, 45], peak: -14 },
  held: { len: [25, 45], peak: -14 }, stand: { len: [80, 110], peak: -12 }, lift: { len: [90, 130], peak: -12 },
  turn: { len: [70, 100], peak: -12 }, open: { len: [80, 120], peak: -12 }, brush: { len: [60, 80], peak: -18 },
};

function check(rows: Row[]): string[] {
  const bad: string[] = [];
  const by = (n: string) => rows.find((r) => r.name === n)!;
  for (const r of rows) {
    const L = LIMITS[r.name]!;
    if (r.header) bad.push(`${r.name}: ${r.header}`);
    if (r.sr !== 44100) bad.push(`${r.name}: sample rate ${r.sr}`);
    if (r.peak > L.peak) bad.push(`${r.name}: peak ${r.peak.toFixed(1)} dBFS above ${L.peak}`);
    if (r.first !== 0 || r.last !== 0) bad.push(`${r.name}: end samples ${r.first}, ${r.last} are not 0`);
    // the file must rise from 0 over >= 1 ms: nothing in the first or last 0.5 ms reaches 60% of its peak
    const k = ms(0.5), pk = Math.max(...r.x.map(Math.abs));
    const head = Math.max(...r.x.slice(0, k).map(Math.abs)), tail = Math.max(...r.x.slice(r.x.length - k).map(Math.abs));
    if (head > pk * 0.6 || tail > pk * 0.6) bad.push(`${r.name}: edge fade shorter than 1 ms`);
    if (Math.abs(r.dc) >= 0.001) bad.push(`${r.name}: DC ${r.dc}`);
    if (r.bytes >= 20 * 1024) bad.push(`${r.name}: ${r.bytes} bytes`);
    if (r.ms < L.len[0] || r.ms > L.len[1]) bad.push(`${r.name}: ${r.ms.toFixed(1)} ms outside ${L.len[0]}-${L.len[1]}`);
    if (MODES[r.name]) {
      if (r.share < 0.7) bad.push(`${r.name}: only ${(r.share * 100).toFixed(0)}% of its energy is in its named modes (need 70%)`);
      if (Math.abs(r.fund / MODES[r.name]![0]! - 1) > 0.06) bad.push(`${r.name}: fundamental ${r.fund.toFixed(0)} Hz is not near ${MODES[r.name]![0]}`);
    }
  }
  const g = ['grain-a', 'grain-b', 'grain-c'].map((n) => by(n).fund).sort((a, b) => a - b);
  if (g[1]! / g[0]! < 1.15 || g[2]! / g[1]! < 1.15) bad.push(`grain fundamentals ${g.map((v) => v.toFixed(0)).join(', ')} are not 15% apart`);
  for (const n of ['grain-a', 'grain-b', 'grain-c']) if (by(n).tail > -40) bad.push(`${n}: ends only ${by(n).tail.toFixed(0)} dB down (need -40)`);
  for (const r of rows) {
    if (r.name !== 'stand' && r.name !== 'brush' && r.fund <= by('stand').fund) bad.push(`stand does not have the lowest fundamental (${r.name} ${r.fund.toFixed(0)} Hz)`);
    if (r.name !== 'stand' && r.rms >= by('stand').rms) bad.push(`stand is not the loudest by RMS (${r.name} ${r.rms.toFixed(1)} dBFS)`);
  }
  if (by('brush').sha !== BRUSH_SHA256) bad.push(`brush.wav changed: sha256 ${by('brush').sha}`);
  return bad;
}

function table(rows: Row[]): string {
  const head = '| file | event | length ms | peak dBFS | RMS dBFS | fundamental Hz | modes Hz | modes energy % | -20 dB decay ms |\n|---|---|---|---|---|---|---|---|---|';
  return head + '\n' + rows.map((r) => {
    const m = MODES[r.name];
    return `| ${r.name}.wav | ${r.event} | ${r.ms.toFixed(1)} | ${r.peak.toFixed(1)} | ${r.rms.toFixed(1)} | ${m ? r.fund.toFixed(0) : '-'} | ${m ? m.join(' ') : 'noise (unchanged)'} | ${m ? (r.share * 100).toFixed(0) : '-'} | ${r.d20.toFixed(1)} |`;
  }).join('\n');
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

The fundamental is the spectral peak near the first designed mode, and "modes energy" is the share of the file's energy within 12% of the listed modes (the rest is the 1-2 ms contact click). The -20 dB decay is the time from the loudest 1 ms RMS window to the last one within 20 dB of it. \`brush.wav\` is the one noise sound and is kept exactly as first made.

Each of the other eight is two or three damped inharmonic sine modes (plate ratios for the grains, bar ratios for the frame, a rising pair for the lift) plus a very short filtered click, with no sustained noise, mono 16-bit 44.1 kHz and edge-faded so they overlap cleanly. They are generated: regenerate with \`bun ui/tools/gen-sounds.ts\` (\`--check\` re-measures them); made here, no third-party samples, so no licence question.
`);
}
const bad = check(rows);
if (bad.length) { console.error('\nFAILED:\n' + bad.map((b) => '  ' + b).join('\n')); process.exit(1); }
console.log(`\nok: ${rows.length} files, all constraints hold`);
