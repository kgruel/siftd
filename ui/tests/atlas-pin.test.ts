import { beforeAll, expect, test } from 'bun:test';
import { mkdtempSync, readFileSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { toAtlas } from '../lib/atlas/data';
import { placedNames, ringsOf, sheetView } from '../lib/atlas/sources';
import { zMaxOf } from '../lib/atlas/sheet';
import { fitScale, viewOf } from '../lib/atlas/view';
import { toConversation, type Conversation } from '../lib/corpus';
import { blankTargets, HELD, type Targets } from '../lib/field/store';
import { parseFilter, passes } from '../lib/filter';

const UI = join(import.meta.dir, '..');
const PIN = join(import.meta.dir, 'atlas-pin.json');
const W = 1056, H = 760, ZOOMS = [1, 1.39, 1.94, 3.0], HELD_PLACES = [0, 2, 16];
const NOW = Date.parse('2026-12-01T12:00:00Z');

async function standin(): Promise<{ wire: unknown; convs: unknown[] }> {
  const probe = Bun.serve({ hostname: '127.0.0.1', port: 0, fetch: () => new Response('') });
  const port = probe.port;
  probe.stop(true);
  const dist = mkdtempSync(join(tmpdir(), 'atlas-pin-'));
  const proc = Bun.spawn([process.execPath, join(UI, 'tools/standin.ts'), '--n', '20000', '--dist', dist, '--port', String(port)], { stdout: 'pipe', stderr: 'ignore' });
  try {
    const reader = proc.stdout.getReader(), dec = new TextDecoder();
    let said = '';
    while (!said.includes('standin: ')) {
      const { value, done } = await reader.read();
      if (done) throw new Error(`the stand-in stopped before it served: ${said}`);
      said += dec.decode(value);
    }
    void reader.cancel();
    const base = `http://127.0.0.1:${port}`;
    const wire = await (await fetch(`${base}/api/v1/atlas`)).json();
    const body = (await (await fetch(`${base}/api/v1/conversations?n=1000000&visible=opening,harness,lineage,timing,economy&omit=token_coverage`)).json()) as { conversations: unknown[] };
    return { wire, convs: body.conversations };
  } finally {
    proc.kill();
    await proc.exited;
  }
}

function targetsOf(convs: readonly Conversation[], keep: (c: Conversation) => boolean): Targets {
  const t = blankTargets(convs.length);
  (t as { ids: readonly string[] }).ids = convs.map((c) => c.id);
  convs.forEach((c, i) => { t.cost[i] = c.cost ?? NaN; if (!keep(c)) t.f[i]! |= HELD; });
  return t;
}

let got: Record<string, unknown> = {};

beforeAll(async () => {
  const { wire, convs } = await standin();
  const corpus = convs.map(toConversation).sort((p, q) => q.at - p.at);
  const a = toAtlas(wire, 9001);
  const all = targetsOf(corpus, () => true);
  const week = parseFilter('7d'), narrow = targetsOf(corpus, (c) => passes(week, c, NOW, 'UTC', null));
  const zMax = zMaxOf(a, W, H);
  const out: Record<string, unknown> = {};
  const look = (name: string, t: Targets | undefined, withCorpus: boolean, vx: number, vy: number, z: number, stack: string, attend = -1) => {
    const view = sheetView(a, t, withCorpus ? corpus : null, W, H, vx, vy, z, '', stack, '', attend, attend);
    const v = viewOf(a.extent, W, H, vx, vy, z, zMax), zz = v.k / fitScale(a.extent, W, H);
    const rec: Record<string, unknown> = {
      labels: view.labels.map((l) => `${l.key} ${l.dx},${l.dy} ${l.w}x${l.h} ${l.figure}${l.clearing ? ' clearing' : ''}${l.none ? ' none' : ''}`),
      exactly: Bun.hash(JSON.stringify(view.labels)).toString(16),
      hidden: view.hidden, hiddenKept: view.hiddenKept, inView: view.inView, inViewKept: view.inViewKept,
    };
    if (attend >= 0) {
      const r = ringsOf(a, v, attend, zz, placedNames(a.seq, view.names));
      rec.rings = { n: r.at.length / 2, h: r.h, under: r.under, at: Bun.hash(new Float64Array(r.at).buffer).toString(16) };
      rec.card = view.cards.find((c) => c.id === attend)?.under ?? '';
    }
    out[name] = rec;
  };
  const e = a.extent;
  for (const z of ZOOMS) {
    look(`${z} bare`, undefined, false, -1, -1, z, '');
    look(`${z} unsifted`, all, true, -1, -1, z, '');
    look(`${z} 7d`, narrow, true, -1, -1, z, '7d');
    for (const p of HELD_PLACES) {
      look(`${z} held ${p}`, all, true, -1, -1, z, '', p);
      look(`${z} 7d held ${p}`, narrow, true, -1, -1, z, '7d', p);
    }
    if (z > 1) {
      look(`${z} unsifted panned`, all, true, e.cx + 0.2 * e.hx, e.cy - 0.15 * e.hy, z, '');
      look(`${z} unsifted panned on`, all, true, e.cx + 0.3 * e.hx, e.cy - 0.1 * e.hy, z, '');
      look(`${z} 7d panned held 2`, narrow, true, e.cx + 0.3 * e.hx, e.cy - 0.1 * e.hy, z, '7d', 2);
    }
  }
  got = out;
  if (process.env.ATLAS_PIN_WRITE === '1') writeFileSync(PIN, `${JSON.stringify(got, null, 1)}\n`);
}, 60_000);

test('the stand-in sheet prints the pinned names, boxes, figures and rings at every pinned view', () => {
  const pin = JSON.parse(readFileSync(PIN, 'utf8')) as Record<string, unknown>;
  expect(Object.keys(got)).toEqual(Object.keys(pin));
  for (const k of Object.keys(pin)) expect({ [k]: got[k] }).toEqual({ [k]: pin[k] });
  expect((pin['1 unsifted'] as { labels: string[] }).labels.length).toBeGreaterThan(20);
  expect((pin['1 7d held 16'] as { rings: { n: number } }).rings.n).toBeGreaterThan(0);
});
