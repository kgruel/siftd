import { afterEach, expect, test } from 'bun:test';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import {
  assay, assayOf, billOf, certificateNumber, floorSheetOf, forgetStats, measures, plateAim, floors, spanText, type Stats,
} from '../lib/assay';
import { configure, seedCorpus, type Conversation } from '../lib/corpus';
import { plates } from '../lib/plates';
import { CROP } from '../lib/plates/frame';
import { dialGeometry } from '../lib/plates/time';
import { conv, shapeFields, usageOf } from './fixtures';

const OFFSET = 120; // UTC+2
const EPOCH = Date.UTC(2026, 10, 28, 12, 0);
const at = (m: number, d: number, h = 12, min = 0) => Date.UTC(2026, m - 1, d, h, min);
const SHAPES = shapeFields(readFileSync(join(import.meta.dir, '..', 'shapes.contract'), 'utf8'));

const gpt = { model: 'gpt-6.2-astra', vendor: 'openai', harness: 'codex_cli' };
const gem = { model: 'Gemini 4 Neon (High)', vendor: 'google', harness: 'antigravity_cli' };

const kept: Conversation[] = [
  conv({ at: at(11, 3, 9), tokens: 2_000_000, cost: 40, tags: ['review'], name: 'api', workspace: '/w/api', tools: { 'shell.execute': 40, 'file.edit': 10 }, toolErrors: { 'file.edit': 6 }, errors: 6, toolTags: { 'shell:vcs': 12, 'shell:test': 5 } }),
  conv({ at: at(11, 4, 11, 30), tokens: 900_000, cost: null, ...gem, usage: usageOf(900_000, null) }),
  conv({ at: at(11, 17, 11), tokens: 50_000_000, cost: 300, name: 'api', workspace: '/w/api', turns: 1000, tools: { 'shell.execute': 300, 'file.read': 100 }, toolErrors: { 'shell.execute': 3 }, errors: 3 }),
  conv({ at: at(11, 17, 12), tokens: 200_000_000, cost: 90, ...gpt, tools: { 'shell.execute': 500 } }),
  conv({ at: at(11, 18, 8), tokens: 20_000, cost: 0.2, ...gpt, name: 'web', workspace: '/w/web' }),
  conv({ at: at(11, 19, 22), tokens: 8_000_000, cost: 12, tags: ['fix'] }),
  conv({ at: at(11, 20, 10), tokens: 400_000, cost: 3, harness: 'aider' }),
  conv({ at: at(11, 27, 23), tokens: 1_500_000, cost: 6, ...gpt, name: 'web', workspace: '/w/web' }),
];
// Lineage: the first api conversation ran two sub-agents.
const children = [
  conv({ at: at(11, 3, 9, 10), parent: kept[0]!.id, kin: 'subagent', agent: 'Explore', name: 'api', workspace: '/w/api' }),
  conv({ at: at(11, 3, 9, 20), parent: kept[0]!.id, kin: 'subagent', agent: 'general-purpose', name: 'api', workspace: '/w/api' }),
];

const stats: Stats = {
  db_size_bytes: 688852992, last_ingest_at: '2026-11-28T07:40:06.768035+00:00',
  counts: { conversations: 472, prompts: 2870, responses: 36817, tool_calls: 39734, workspaces: 52, models: 28 },
};
const run = (weigh = 'tokens', stack = '', list = kept, width = 1440) =>
  assayOf(list, [...list, ...children], { stack, weigh, epoch: EPOCH, offset: OFFSET, width, stats, economy: null, tags: null });

afterEach(() => plates.clear());

/** Every key the shape names and no other, all the way down. */
function exactly(value: unknown, type: string, where: string) {
  if (type.endsWith('[]')) {
    expect(Array.isArray(value), where).toBe(true);
    (value as unknown[]).forEach((v, i) => exactly(v, type.slice(0, -2), `${where}[${i}]`));
    return;
  }
  if (type === 'string') return expect(typeof value, where).toBe('string');
  if (type === 'number') { expect(typeof value, where).toBe('number'); return expect(Number.isFinite(value as number), where).toBe(true); }
  if (type === 'bool') return expect(typeof value, where).toBe('boolean');
  const fields = SHAPES.get(type);
  expect(fields, `shape ${type}`).toBeDefined();
  expect(Object.keys(value as object).sort(), where).toEqual(fields!.map((f) => f.name).sort());
  for (const f of fields!) exactly((value as Record<string, unknown>)[f.name], f.type, `${where}.${f.name}`);
}

test('answers exactly its shape, all the way down, on every basis', () => {
  for (const weigh of ['count', 'tokens', 'cost']) exactly(run(weigh), 'Assay', `assay(${weigh})`);
  exactly(run('tokens', '', [], 1440), 'Assay', 'empty');
  exactly(run('cost', 'ws:api', kept.filter((c) => c.name === 'api'), 390), 'Assay', 'narrow');
});

test('the masthead: a certificate number from the stack, the span, when it was issued', () => {
  const a = run();
  expect(a.number).toMatch(/^[0-9A-F]{2}-[0-9A-F]{3}$/);
  expect(a.number).toBe(certificateNumber(''));
  expect(run('tokens', 'ws:api').number).not.toBe(a.number);
  expect(a.weighed).toBe('8 conversations weighed');
  expect(a.span).toBe('3 – 28 Nov 2026');
  expect(a.issued).toBe('issued 28 Nov, 14:00');
  expect(a.title).toBe('The assay of the pan');
  expect(run('tokens', 'ws:api', kept.filter((c) => c.name === 'api')).title).toBe('The assay of api');
  expect(spanText(20000, 20000)).toBe('4 Oct 2024');
  expect(spanText(20000, 20040)).toBe('4 Oct – 13 Nov 2024');
});

test('the hero sets the dividend as the card does, one line of figures, and the sentence for a screen reader', () => {
  const a = run();
  expect(a.heroLabel).toBe('Caching kept');
  expect(a.heroFigure).toMatch(/^\$[\d,]+/);
  // Worded and rounded as the card says it: `at full price`, the cache share to a tenth and `cached`.
  expect(a.heroLine).toMatch(/^of \$[\d,.]+ at full price · paid \$[\d,.]+ · \d+\.\d% cached$/);
  // The cache share is the line's own words, set apart to be inked in moss.
  expect(a.heroCache).toMatch(/^\d+\.\d% cached$/);
  expect(a.heroLine.endsWith(a.heroCache)).toBe(true);
  // The four stamped cells: real figures, the failures a mesh.
  expect(a.tiles.map((t) => t.label)).toEqual(['conversations', 'tokens', 'days worked', 'failed calls']);
  const cell = Object.fromEntries(a.tiles.map((t) => [t.label, t]));
  expect(cell.conversations!.value).toBe('8');
  expect(cell['days worked']!.value).toBe('6');
  expect(cell['failed calls']!.value).toBe('9†');
  expect(cell['failed calls']!.token).toBe('has:error');
  expect(cell.tokens!.value).toMatch(/^[\d.]+[KMB]?$/);
  expect(a.heroSaid).toContain('were served again from cache');
  expect(a.heroSaid).toContain('Caching kept');
  // Caching that cost more than it saved says so, with the numeral.
  const loss = run('tokens', '', [conv({ usage: { ...usageOf(1000, 1), dividend: -0.5 } })]);
  expect([loss.heroLabel, loss.heroFigure]).toEqual(['Caching cost', '$0.50']);
  expect(loss.heroLine).toStartWith('more than it saved · paid $1.00');
  expect(loss.heroSaid).toContain('Caching cost $0.50 more than it saved.');
  // Nothing priced: a dash, never $0.
  const none = run('tokens', '', [conv({ cost: null, usage: usageOf(1000, null) })]);
  expect([none.heroFigure, none.heroLine]).toEqual(['–', 'no price known in the pan']);
  expect(none.heroCache).toBe('');
  // No cache at all.
  const flat = run('tokens', '', [conv({ usage: { ...usageOf(1000, 2), cacheRead: 0, cacheWrite5m: 0, cacheWrite1h: 0 } })]);
  expect([flat.heroLabel, flat.heroFigure, flat.heroLine]).toEqual(['The pan cost', '$2.00', 'no cache in the pan']);
  // Dollars that cover under half the tokens say so.
  const thin = run('tokens', '', [conv({ tokens: 1000 }), conv({ tokens: 9000, cost: null, usage: usageOf(9000, null) })]);
  expect(thin.heroLine).toEndWith('· dollars cover 10% of tokens');
  // A server that sends no economy.
  const old = run('tokens', '', [conv({ usage: null })]);
  expect(old.heroFigure).toBe('–');
  expect(old.heroSaid).toContain('no dividend to weigh');
});

test('the certificate: checked figures, unknown cost as –, failures as a mesh', () => {
  const a = run();
  const fig = Object.fromEntries(a.certificate.map((f) => [f.label, f]));
  expect(fig.conversations!.value).toBe('8');
  // Local days (UTC+2): 3, 4, 17, 18, 20 (22:00Z on the 19th), 20, 28 (23:00Z on the 27th).
  expect(fig['days worked']!.value).toBe('6');
  expect(fig['failed calls']!.value).toBe('9 †');
  expect(fig['failed calls']!.token).toBe('has:error');
  expect(fig.unpriced!.value).toBe('1 conversation · –');
  const none = run('tokens', '', [conv({ cost: null, usage: usageOf(1000, null) })]);
  expect(Object.fromEntries(none.certificate.map((f) => [f.label, f.value])).cost).toBe('–');
  // Plate I's table: dollars are – where nothing is priced, never $0.
  expect(none.kinds.every((k) => k.dollars === '–')).toBe(true);
  expect(a.kinds.map((k) => k.key)).toEqual(['cacheRead', 'uncached', 'write5m', 'write1h', 'writeOther', 'output']);
  // The caveats are one numbered list; the figures they qualify carry their number.
  const n1h = a.footnotes.findIndex((n) => n.includes('5-minute rate')) + 1;
  expect(n1h).toBeGreaterThan(0);
  expect(fig.cost!.note).toBe(String(n1h));
  expect(fig['at full price']!.note).toBe(String(a.footnotes.findIndex((n) => n.startsWith('The dividend counts priced')) + 1));
  expect(fig['failed calls']!.note).toBe(String(a.footnotes.findIndex((n) => n.startsWith('Codex CLI')) + 1));
  expect(fig.conversations!.note).toBe('');
});

test('the bill splits a conversation by kind of token, of dollar, or by whether it is priced', () => {
  const c = kept[0]!;
  const tokens = billOf(c, 'tokens');
  expect(tokens.map((b) => b.key)).toEqual(['cacheRead', 'uncached', 'write5m', 'write1h', 'writeOther', 'output']);
  expect(tokens.reduce((n, b) => n + b.weight, 0)).toBe(c.usage!.input + c.usage!.output);
  const cost = billOf(c, 'cost');
  expect(cost.reduce((n, b) => n + b.weight, 0)).toBeCloseTo(40, 6);
  expect(billOf(kept[1]!, 'cost')).toEqual([]);
  expect(billOf(kept[1]!, 'tokens')).toEqual([{ key: 'unpriced', weight: 900_000 }]);
  expect(billOf(kept[1]!, 'count')).toEqual([{ key: 'unpriced', weight: 1 }]);
  expect(billOf(c, 'count')).toEqual([{ key: 'priced', weight: 1 }]);
});

test('the flow: five stages, each a list of meshes; the cost basis draws no unpriced weight', () => {
  const a = run('tokens');
  expect(a.stages.map((s) => s.stage)).toEqual(['harness', 'lab', 'model', 'workspace', 'bill']);
  const harness = a.stages[0]!.items;
  expect(harness[0]!.token).toMatch(/^via:/);
  expect(harness.every((i) => i.said.endsWith('Sift by it.') || i.said.includes('Sift by it.'))).toBe(true);
  expect(a.stages[1]!.items.map((i) => i.token)).toContain('by:openai');
  expect(a.stages[4]!.items.some((i) => i.key === 'bill:unpriced')).toBe(true);
  expect(a.flowCaption).toStartWith('Heaviest paths, by tokens:');
  const c = run('cost');
  expect(c.stages[4]!.items.some((i) => i.key === 'bill:unpriced')).toBe(false);
  expect(c.flowNote).toMatch(/^[\d.]+k unpriced not drawn$/);
  expect(run('count').flowNote).toBe('bill: priced or not');
  // A narrow window turns the flow: stages run down.
  const narrow = run('tokens', '', kept, 390);
  expect(narrow.vertical).toBe(true);
  expect(narrow.flowH).toBeGreaterThan(narrow.flowW);
});

test('the days: a calendar page, its labels as meshes, and a table by week', () => {
  const a = run();
  expect(a.daysForm).toBe('page');
  const tokens = a.daySpots.map((s) => s.token);
  expect(tokens).toContain('dow:mon');
  expect(tokens).toContain('on:2026-11');
  expect(tokens.some((t) => /^on:2026-W\d\d$/.test(t))).toBe(true);
  expect(a.weeks.length).toBeGreaterThan(0);
  expect(a.weeks[0]!.days[0]!.token).toMatch(/^on:2026-11-\d\d$/);
  expect(a.daysSentence).toContain('Area is tokens');
  expect(run('cost').daysSentence).toContain('hollow ring');
});

test('the hours: 24 buttons and 7, each a mesh; the figures say when work rises and sets', () => {
  const a = run('count');
  expect(a.hours.map((h) => h.token)).toEqual(Array.from({ length: 24 }, (_, h) => `at:${String(h).padStart(2, '0')}`));
  expect(a.weekdays.map((d) => d.token)).toEqual(['dow:mon', 'dow:tue', 'dow:wed', 'dow:thu', 'dow:fri', 'dow:sat', 'dow:sun']);
  expect(a.dialFacts.map((f) => f.label)).toEqual(['rises', 'sets', 'busiest', 'after 21:00', 'centre of work']);
  expect(a.dialSentence).toContain('Work begins around');
});

test('the tools: calls, failures as daggers, shell families; codex never fails, and it is said', () => {
  const a = run();
  expect(a.callsTotal).toBe('950');
  expect(a.failedTotal).toBe('9');
  const edit = a.tools.find((t) => t.name === 'file.edit')!;
  expect(edit.failed).toBe('6†');
  expect(edit.failToken).toBe('failed:file.edit');
  expect(edit.token).toBe('tool:file.edit');
  expect(a.tools.find((t) => t.name === 'file.read')!.failToken).toBe('');
  expect(a.shells.map((s) => s.token)).toEqual(['shell:vcs', 'shell:test']);
  expect(a.footnotes).toContain('Codex CLI records no failed tool calls.');
  expect(run('tokens', '', kept.filter((c) => c.harness !== 'codex_cli')).footnotes.some((n) => n.startsWith('Codex'))).toBe(false);
});

test('the floors: a gazetteer by the basis; a floor opened in place has its swarms', () => {
  const a = run('cost');
  expect(a.floors.map((f) => f.name)).toEqual(['api', 'siftd', 'web']);
  const api = a.floors[0]!;
  expect(api.token).toBe('ws:api');
  expect(api.n).toBe('01');
  expect(api.cost).toBe('$340.00');
  expect(api.fail).toBe('2.0%†');
  const sheet = floorSheetOf('api', '/w/api', kept, [...kept, ...children], { git_remote: 'git@example:api', tags: [{ name: 'review', count: 3 }] }, 'cost', OFFSET, 1190);
  exactly(sheet, 'FloorSheet', 'sheet');
  expect(sheet.sentence).toBe('2 conversations · $340.00 · kept $2,720 · 2 sub-agents in 1 swarm');
  expect(sheet.swarm).toBeGreaterThan(0);
  expect(sheet.labels[0]!.token).toBe('tag:review');
  expect(sheet.remote).toBe('git@example:api');
});

test('the pointer on a plate answers its mesh and caption from the kept geometry', () => {
  const a = run('tokens');
  const none = plateAim(['flow', -1, -1, -1, -1, false, '', a.seq], {} as any, {} as any) as any;
  expect(none.key).toBe('');
  const focused = plateAim(['flow', -1, -1, -1, -1, false, 'lab:openai', a.seq], {} as any, {} as any) as any;
  expect(focused.token).toBe('by:openai');
  expect(focused.caption).toMatch(/^Codex CLI → OpenAI → gpt-6\.2-astra: [\d.]+M, 3 conversations, \d+% of tokens\.$/);
  const hour = plateAim(['dial', -1, -1, -1, -1, false, 'h11', a.seq], {} as any, {} as any) as any;
  expect(hour.token).toBe('at:11');
  // A morph is the same sift on another basis.
  const b = run('cost');
  expect(plates.get(a.seq)!.sift).toBe(plates.get(b.seq)!.sift);
  expect(plates.get(a.seq)!.basis).not.toBe(plates.get(b.seq)!.basis);
});

test('the measures: a body and a margin at 1440, one column when narrow', () => {
  const m = measures(1440, '');
  expect(m.twoCols).toBe(true);
  // A slab's text has its figure's inset: body, gap and margin fill the figure's width exactly.
  expect(m.plateW).toBe(m.fullW - 2);
  expect(m.figW).toBe(m.plateW - 2 * CROP);
  expect(m.bodyW + m.marginW + 44).toBe(m.figW);
  const n = measures(390, '');
  expect(n.twoCols).toBe(false);
  expect(n.fullW).toBe(358);
  expect(n.bodyW).toBe(n.figW);
});

test('every plate canvas is its figure plus the crop margin, and the pointer is read on the figure', () => {
  const a = run('tokens');
  const m = measures(1440, '');
  expect(a.crop).toBe(CROP);
  expect([a.oneW, a.flowW]).toEqual([m.plateW, m.plateW]);
  expect(a.oneH).toBe(200 + 2 * CROP);
  const k = plates.get(a.seq)!.data;
  expect(k.one.width).toBe(m.figW);
  expect(a.dialSize).toBe(k.dialSize + 2 * CROP);
  expect(a.daysW).toBeGreaterThanOrEqual(k.days.width + 2 * CROP);
  expect(a.daysH).toBe(Math.max(40, Math.ceil(k.days.height)) + 2 * CROP);
  // A narrow window's dial fits its slab.
  const n = run('tokens', '', kept, 390);
  expect(plates.get(n.seq)!.data.dialSize).toBeLessThanOrEqual(measures(390, '').figW);
  // The rim's hour under the pointer, read through the crop margin: the same hour as on the figure.
  const g = dialGeometry(k.dialSize);
  const r = g.rimInner + g.rimMax / 2, ang = (11.5 / 24) * 2 * Math.PI - Math.PI / 2;
  const [fx, fy] = [g.cx + r * Math.cos(ang), g.cy + r * Math.sin(ang)];
  const on = plateAim(['dial', fx + CROP, fy + CROP, -1, -1, false, '', a.seq], {} as any, {} as any) as any;
  expect(on.token).toBe('at:11');
  // In the margin, nothing.
  expect((plateAim(['dial', 4, 4, -1, -1, false, '', a.seq], {} as any, {} as any) as any).key).toBe('');
});

test('the source sifts, fetches the archive once, and answers', async () => {
  const asked: string[] = [];
  const realFetch = globalThis.fetch;
  globalThis.fetch = (async (req: Request) => {
    const url = new URL(req.url);
    asked.push(url.pathname + url.search);
    const body = url.pathname === '/api/v1/stats' ? stats
      : url.pathname === '/api/v1/stats/economy' ? { conversations: 472, tokens: { input: 6_379_379_475, output: 1 }, cache: { hit_pct: 97.54 }, cost: { total: 2937.5656, cache_dividend: 32694.33, priced_token_pct: 90.91 } }
      : url.pathname === '/api/v1/tags' ? { tags: [{ name: 'review', conversation_count: 4, auto: false, activity: [0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 2, 4] }, { name: 'shell:vcs', conversation_count: 9, auto: true, activity: null }] }
      : url.pathname === '/api/v1/workspaces' ? { workspaces: [{ id: 'W1', path: '/w/api' }] }
      : url.pathname === '/api/v1/workspaces/W1' ? { git_remote: null, model_mix: [{ name: 'claude-opus-5-5', conversations: 2, cost: 340 }], tags: [] }
      : { conversations: [] };
    return new Response(JSON.stringify(body), { status: 200 });
  }) as any;
  try {
    configure('http://stand.in');
    forgetStats();
    seedCorpus([...kept, ...children]);
    const a = await assay(['', '', 'tokens', 1440, OFFSET, EPOCH], {} as any, {} as any);
    const b = await assay(['', '', 'cost', 1440, OFFSET, EPOCH], {} as any, {} as any);
    const archive = Object.fromEntries(a.archive.map((f) => [f.label, f.value]));
    expect([archive['input tokens'], archive['from cache'], archive.cost, archive['caching kept'], archive.priced]).toEqual(['6.4B', '97.5%', '$2,938', '$32,694', '90.9%']);
    expect(b.archive).toEqual(a.archive);
    expect(a.labels.map((l) => l.token)).toEqual(['tag:review']);
    expect(a.labels[0]!.weeks.at(-1)).toBe(1);
    expect(asked.filter((p) => p.startsWith('/api/v1/stats/economy'))).toHaveLength(1);
    expect(asked).toContain('/api/v1/tags?visible=activity');
    const sheets = await floors(['api', '', '', 'cost', 1440, OFFSET, EPOCH], {} as any, {} as any);
    expect(sheets.map((s) => s.name)).toEqual(['api']);
    expect(sheets[0]!.models[0]!.value).toBe('2 conv · $340.00');
    expect(asked).toContain('/api/v1/workspaces/W1');
  } finally {
    globalThis.fetch = realFetch;
    configure('');
    seedCorpus(null);
    forgetStats();
  }
});
