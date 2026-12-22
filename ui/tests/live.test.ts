import { describe, expect, test } from 'bun:test';
import { readFileSync } from 'node:fs';
import { Refusal, type Conversation, type Sifted } from '../lib/corpus';
import { drawField } from '../lib/field';
import { resetDraw } from '../lib/field/draw';
import { S } from '../lib/field/sim';
import { blankTargets, keepTargets } from '../lib/field/store';
import { conversationOf, makeLive, orderOf, rootsOf, type Wire } from '../lib/live';
import { parseMesh, passes } from '../lib/mesh';
import { makeReader } from '../lib/reader';
import { conv, shapeFields } from './fixtures';

const NOW = Date.parse('2026-12-22T08:00:00Z');
const row = (over: Partial<Wire> & { id: string }): Wire => ({
  title: `Title ${over.id}`, harness: 'claude_code', workspace: '/w/siftd', model: 'claude-opus-5-6', state: 'working', minutes: 0,
  since: '2026-12-22T07:00:00Z', started_at: '2026-12-22T06:00:00Z', rev: 'a.1', turns: 2, tokens: 1000, running: 0, said: '', ...over,
});

/** A server whose answers are set by hand, and what it was asked. */
function server(corpus: Conversation[] = []) {
  const asked: string[] = [];
  const at = { sessions: [] as Wire[] | null, gone: false, archive: {} as Record<string, unknown>, logs: {} as Record<string, unknown> };
  const live = makeLive({
    async getJson<T>(path: string): Promise<T> {
      asked.push(path);
      if (at.gone) throw new TypeError('Failed to fetch');
      if (path === '/api/v1/live') return (at.sessions === null ? { live: false } : { live: true, sessions: structuredClone(at.sessions) }) as T;
      const [, from, id] = path.match(/^\/api\/v1\/(live|conversations)\/(\w+)/) ?? [];
      const held = (from === 'live' ? at.logs : at.archive)[id!];
      if (held === undefined) throw new Refusal(`no ${id}`, 404);
      return { conversation: structuredClone(held) } as T;
    },
    findConversation: async (id) => corpus.find((c) => c.id === id),
    // The corpus's own sift, over a corpus of none: what a mesh asks for is what a stack's words say it finds.
    sifted: async (stack) => {
      const specs = stack.split('|').map(parseMesh);
      return { specs, found: specs.map((s) => (s.kind === 'text' ? new Set<string>() : null)) } as unknown as Sifted;
    },
  });
  const ask = (stack = '', openId = '', hand = false) => live.lane([stack, openId, 0, hand, NOW, 'visible'] as never, undefined as never, undefined as never, undefined as never) as Promise<Awaited<ReturnType<typeof live.lane>>>;
  return { at, asked, live, ask };
}

/** A seeded sequence, so a failing case is the same case again. */
function dice(seed: number) {
  let s = seed;
  return (n: number) => { s = (s * 1103515245 + 12345) & 0x7fffffff; return s % n; };
}
const STATES = ['ended', 'asked', 'working', 'grew', 'quiet'] as const;
const RANK = { ended: 0, asked: 0, working: 1, grew: 2, quiet: 3 };
const some = (roll: (n: number) => number, n: number) => Array.from({ length: n }, (_, i) => row({ id: `s${i}`, state: STATES[roll(5)]!, since: `2026-12-22T07:${String(roll(60)).padStart(2, '0')}:00Z` }));

describe('the order', () => {
  test('free: yours first, then working, then what only grew, then quiet, and the newest first in each', () => {
    for (let seed = 1; seed <= 200; seed++) {
      const roll = dice(seed), rows = some(roll, 1 + roll(9)), byId = new Map(rows.map((r) => [r.id, r]));
      const out = orderOf(rows, [], false).map((id) => byId.get(id)!);
      expect(out.length).toBe(rows.length);
      for (let i = 1; i < out.length; i++) {
        const a = out[i - 1]!, b = out[i]!;
        expect([seed, RANK[a.state] < RANK[b.state] || (RANK[a.state] === RANK[b.state] && a.since >= b.since)]).toEqual([seed, true]);
      }
    }
  });

  test('held: whatever begins, changes or ends, no line already there moves', () => {
    for (let seed = 1; seed <= 200; seed++) {
      const roll = dice(seed), before = orderOf(some(roll, roll(7)), [], false);
      const after = orderOf(some(roll, roll(9)).filter(() => roll(4) > 0), before, true);
      expect([seed, after.slice(0, before.length)]).toEqual([seed, before]);
      expect(new Set(after).size).toBe(after.length);
    }
  });
});

test('every session is on one line, its topmost sender\'s, whatever the links say', () => {
  for (let seed = 1; seed <= 200; seed++) {
    const roll = dice(seed), n = 1 + roll(10);
    // A sender comes earlier in the list, or is not on the board at all: no log can name one that names it back.
    const rows = Array.from({ length: n }, (_, i) => row({ id: `s${i}`, ...(roll(3) === 0 ? {} : { parent_id: roll(5) === 0 ? 'elsewhere' : i === 0 ? 'elsewhere' : `s${roll(i)}` }) }));
    const groups = rootsOf(rows);
    expect(groups.flatMap((g) => [g.row.id, ...g.out.map((r) => r.id)]).sort()).toEqual(rows.map((r) => r.id).sort());
    for (const g of groups) {
      expect(rows.some((r) => r.id === g.row.parent_id)).toBe(false);
      const line = new Set([g.row.id, ...g.out.map((r) => r.id)]);
      for (const r of g.out) expect(line.has(r.parent_id!)).toBe(true);
    }
  }
});

describe('the lane', () => {
  test('told the same, it answers the very same, so nothing is drawn; told otherwise, exactly its shape', async () => {
    const s = server();
    s.at.sessions = [row({ id: 'a', tool: { name: 'Bash', input: 'make' } }), row({ id: 'b', parent_id: 'a' })];
    const first = await s.ask();
    expect(await s.ask()).toBe(first);
    s.at.sessions = [row({ id: 'a', state: 'ended', said: 'Done.\n\n**Well.**' })];
    const second = await s.ask();
    expect(second).not.toBe(first);
    const shapes = shapeFields(readFileSync(new URL('../shapes.contract', import.meta.url), 'utf8'));
    const names = (shape: string) => shapes.get(shape)!.map((f) => f.name).sort();
    for (const lane of [first, second]) {
      expect(Object.keys(lane).sort()).toEqual(names('Lane'));
      expect(Object.keys(lane.open).sort()).toEqual(names('LiveOpen'));
      for (const l of lane.lines) expect(Object.keys(l).sort()).toEqual(names('LiveLine'));
    }
    expect(second.lines[0]).toMatchObject({ word: 'your turn', tool: '', note: 'Done. Well.' });
  });

  test('a server that does not say is off for good; one out of reach keeps what was seen, and says so', async () => {
    const none = server();
    none.at.sessions = null;
    expect(await none.ask()).toMatchObject({ off: true, lines: [] });
    const s = server();
    s.at.sessions = [row({ id: 'a' })];
    await s.ask();
    s.at.gone = true;
    expect(await s.ask()).toMatchObject({ off: false, lost: true, lines: [{ id: 'a' }] });
  });

  test('an answer that lands in a flight waits for the next poll, and never for ever', async () => {
    const s = server(), awake = S.awakeN;
    s.at.sessions = [row({ id: 'a' })];
    const first = await s.ask();
    try {
      S.awakeN = 40;
      s.at.sessions = [row({ id: 'a', state: 'quiet', minutes: 1 })];
      expect(await s.ask()).toBe(first);
      expect(await s.ask()).toBe(first);
      expect((await s.ask()).lines[0]!.state).toBe('quiet');
    } finally { S.awakeN = awake; }
  });

  test('a sift lets a line through for the session or for any agent of it, by the archive\'s own meshes', async () => {
    const s = server([conv({ id: 'a', tags: ['release'], workspace: '/w/siftd', name: 'siftd' })]);
    s.at.sessions = [row({ id: 'a' }), row({ id: 'k', parent_id: 'a', workspace: '/w/painted', agent_type: 'Explore' }), row({ id: 'b', workspace: '/w/portal', harness: 'codex_cli', said: 'The lamp is lit.' })];
    const kept = async (stack: string) => (await s.ask(stack)).lines.map((l) => l.id).sort();
    expect(await kept('')).toEqual(['a', 'b']);
    expect(await kept('in:siftd')).toEqual(['a']);
    expect(await kept('in:painted')).toEqual(['a']);
    expect(await kept('tag:release')).toEqual(['a']);
    expect(await kept('via:codex')).toEqual(['b']);
    expect(await kept('has:agents')).toEqual(['a']);
    expect(await kept('lamp lit')).toEqual(['b']);
    expect(await kept('is:live')).toEqual(['a', 'b']);
    expect(await kept('-is:live')).toEqual([]);
    expect(await kept('in:nowhere')).toEqual([]);
  });
});

describe('the reader of a running session', () => {
  const NOWHERE = { moments: [], words: [], best: -1, all: true, near: false };
  const turns = (n: number) => ({ id: 'a', workspace: '/w/siftd', model: 'm', started_at: '2026-12-22T06:00:00Z', tags: ['siftd:derivative'], turns: Array.from({ length: n }, (_, i) => ({ timestamp: '', prompt: `Prompt ${i}`, narrative: [] })) });
  const reading = (s: ReturnType<typeof server>) => {
    const reader = makeReader({ getJson: s.live.getLively, postJson: async () => { throw new Error('unused'); }, findConversation: s.live.findLively, setTags: () => {}, oreOf: (v) => `ore.${v}`, soughtIn: async () => NOWHERE, passageIn: async () => NOWHERE });
    s.live.onGrown(reader.forget);
    return (show = '') => reader.transcript(['a', show, 0, 1_000_000, 0, '', '', '', NOW] as never, undefined as never, undefined as never, undefined as never) as Promise<{ total: number; tags: string[]; via: string }>;
  };
  const cost = (s: ReturnType<typeof server>) => s.asked.filter((p) => p !== '/api/v1/live').length;

  test('it is read from the log over the archive\'s older cut, and asked for again only once the log has grown', async () => {
    const s = server([conv({ id: 'a', tags: ['release'], harness: 'codex_cli' })]), read = reading(s);
    s.at.sessions = [row({ id: 'a', rev: 'a.1' })];
    s.at.archive.a = turns(1);
    s.at.logs.a = turns(2);
    await s.ask('', 'a');
    expect(await read()).toMatchObject({ total: 2, via: 'codex_cli', tags: ['siftd:derivative', 'release'] });
    await s.ask('', 'a');
    await read();
    expect(cost(s)).toBe(1);
    s.at.logs.a = turns(3);
    s.at.sessions = [row({ id: 'a', rev: 'a.2' })];
    await s.ask('', 'a');
    expect(await read()).toMatchObject({ total: 3 });
    expect(cost(s)).toBe(2);
  });

  test('growth asks again for the block it grew in, never for the blocks whose turns are over', async () => {
    const s = server(), read = reading(s);
    s.at.sessions = [row({ id: 'a', rev: 'a.1' })];
    s.at.logs.a = turns(20);
    await s.ask('', 'a');
    await read('calls');
    s.asked.length = 0;
    s.at.sessions = [row({ id: 'a', rev: 'a.2' })];
    await s.ask('', 'a');
    await read('calls');
    expect(s.asked.map((p) => /anchor_value=(\d+)/.exec(p)?.[1]).filter((x) => x !== undefined)).toEqual(['18']);
  });

  test('its head is there before its turns: from the board when the listing does not know it, opened from the lane or by its address', async () => {
    const cover = (s: ReturnType<typeof server>) => makeReader({ getJson: s.live.getLively, postJson: async () => { throw new Error('unused'); }, findConversation: s.live.findLively, setTags: () => {}, oreOf: (v) => `ore.${v}`, soughtIn: async () => NOWHERE, passageIn: async () => NOWHERE })
      .cover(['a', 0] as never, undefined as never, undefined as never, undefined as never) as Promise<{ title: string; total: number; via: string; workspace: string }>;
    const cold = server();
    cold.at.sessions = [row({ id: 'a', title: 'Mend the login test', turns: 7 })];
    expect(await cover(cold)).toMatchObject({ title: 'Mend the login test', total: 7, via: 'claude_code', workspace: 'siftd' });
    // One the archive has an older cut of goes by the name the lane gives it, at the length it has now.
    const known = server([conv({ id: 'a', opening: 'could you look at', turns: 2 })]);
    known.at.sessions = [row({ id: 'a', title: 'Mend the login test', turns: 7 })];
    await known.ask('', 'a');
    expect(await cover(known)).toMatchObject({ title: 'Mend the login test', total: 7 });
    const ended = server();
    expect(cover(ended)).rejects.toThrow('not in the archive');
  });

  test('one the archive does not hold is read from its log by its address alone; one with no log, from the archive', async () => {
    const s = server(), read = reading(s);
    s.at.logs.a = turns(2);
    expect(await read()).toMatchObject({ total: 2 });
    const t = server();
    t.at.sessions = [row({ id: 'a' })];
    t.at.archive.a = turns(4);
    await t.ask('', 'a');
    expect(await reading(t)()).toMatchObject({ total: 4 });
  });
});

test('is:live keeps what runs now, by the ids the board names', () => {
  expect(parseMesh('-is:live')).toEqual({ kind: 'is', value: 'live', negate: true });
  const c = conversationOf(row({ id: 'a' }));
  for (const [token, ids, ok] of [['is:live', ['a'], true], ['is:live', ['b'], false], ['is:live', [], false], ['-is:live', ['a'], false], ['-is:live', [], true]] as const) {
    expect([token, ids, passes(parseMesh(token), c, NOW, 0, new Set(ids))]).toEqual([token, ids, ok]);
  }
});

test('in the field, each running grain wears a moss ring and no other does', () => {
  resetDraw();
  const t = blankTargets(3);
  t.ids = ['a', 'b', 'c'];
  t.x.set([100, 200, 300]); t.y.fill(100); t.r.fill(4); t.a.fill(1); t.f.fill(32);
  t.width = 1440; t.height = 900; t.fieldY = 74; t.fieldH = 140; t.stageH = 238; t.beads = true;
  keepTargets(t);
  const rings = (live: string) => {
    const at: number[] = [];
    let style = '', arcs: number[] = [];
    const ctx = new Proxy({}, {
      get: (_t, k) => (k === 'strokeStyle' ? style : k === 'arc' ? (x: number) => { arcs.push(x); } : k === 'beginPath' ? () => { arcs = []; } : k === 'stroke' ? () => { if (style === '#4a6718') at.push(...arcs); }
        : k === 'fillStyle' ? '#131f2e' : k === 'createImageData' ? undefined : k === 'measureText' ? () => ({ width: 10 }) : k === 'createRadialGradient' ? () => ({ addColorStop() {} }) : () => {}),
      set: (_t, k, v) => { if (k === 'strokeStyle') style = String(v); return true; },
    });
    drawField('fieldFly', [t.seq, true, -1, -1, false, -1, '', '', -1, '', false, live], ctx as never, { time: 0, width: 1440, height: 238, scale: 1, cause: 'mount', causes: ['mount'] } as never);
    return at.map(Math.round);
  };
  expect(rings('')).toEqual([]);
  expect(rings('c a zz')).toEqual([300, 100]);
});
