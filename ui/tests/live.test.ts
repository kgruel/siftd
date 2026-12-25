import { describe, expect, test } from 'bun:test';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import type { Result } from '../app.contract.d.ts';
import type { Conversation, Sifted } from '../lib/corpus';
import { Refusal } from '../lib/http';
import { drawField } from '../lib/field';
import { resetDraw } from '../lib/field/draw';
import { S } from '../lib/field/sim';
import { blankTargets, keepTargets } from '../lib/field/store';
import { conversationOf, faceOf, makeLive, orderOf, placesOf, rootsOf, type Deps } from '../lib/live';
import { makeBoard, type Wire } from '../lib/board';
import { parseFilter, passes } from '../lib/filter';
import { makeReader } from '../lib/reader';
import { conv, shapeFields } from './fixtures';

type Running = Result<'running'>;

const NOW = Date.parse('2026-12-22T08:00:00Z');
const row = (over: Partial<Wire> & { id: string }): Wire => ({
  title: `Title ${over.id}`, harness: 'claude_code', workspace: '/w/siftd', project: 'siftd', model: 'claude-opus-5-6', state: 'working', minutes: 0,
  since: '2026-12-22T07:00:00Z', started_at: '2026-12-22T06:00:00Z', rev: 'a.1', turns: 2, tokens: 1000, running: 0, said: '', ...over,
});

/** A server whose answers are set by hand, and what it was asked. */
function server(corpus: Conversation[] = []) {
  const asked: string[] = [];
  const at = { sessions: [] as Wire[] | null, gone: false, all: corpus, archive: {} as Record<string, unknown>, logs: {} as Record<string, unknown> };
  const deps: Omit<Deps, 'board'> = {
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
    conversationNow: (id) => corpus.find((c) => c.id === id),
    // The corpus's own sift, over a corpus of none: what a filter asks for is what a stack's words say it finds.
    sifted: async (stack) => {
      const specs = stack.split('|').map(parseFilter);
      return { all: at.all, specs, found: specs.map((s) => (s.kind === 'text' ? new Set<string>() : null)) } as unknown as Sifted;
    },
  };
  const live = makeLive({ ...deps, board: makeBoard((path) => deps.getJson(path)) });
  const { sifted } = deps;
  /** The App's three questions: the sift draws a list, the board is asked (a poll asks the same again), and the lane is, for that list. */
  const now = { seq: 0, room: 3, openId: '', hand: false, page: 'visible', met: '' };
  const none = undefined as never;
  const draw = async (stack = '', order = '') => { const drawn = await live.drawLane(stack, order, await sifted(stack, '', NOW, 'UTC'), 'UTC', NOW); now.seq = drawn.laneSeq; return drawn.laneLines; };
  const board = (over: Partial<typeof now> = {}) => { Object.assign(now, over); return live.lane([now.openId, 'UTC', NOW, now.page, now.met], none, none, none); };
  const lane = (over: Partial<typeof now> = {}) => { Object.assign(now, over); return live.running([now.seq, now.room, 0, now.hand], none, none, none) as Running; };
  /** The list drawn for a stack, and its lane once the server has been asked. */
  const ask = async (stack = '', openId = '', hand = false) => { await draw(stack); await board({ openId }); await board(); return lane({ hand }); };
  return { at, asked, live, ask, draw, board, lane };
}

/** A seeded sequence, so a failing case is the same case again. (The low bits of one of these only alternate.) */
function dice(seed: number) {
  let s = seed;
  return (n: number) => { s = (s * 1103515245 + 12345) & 0x7fffffff; return (s >>> 12) % n; };
}
const RANK = { turn: 0, working: 1, grew: 2, quiet: 3, done: 4 };
const STATES = ['ended', 'asked', 'working', 'grew', 'quiet'] as const;
const some = (roll: (n: number) => number, n: number) => Array.from({ length: n }, (_, i) => row({ id: `s${i}`, state: STATES[roll(5)]!, headless: roll(4) === 0, since: `2026-12-22T07:${String(roll(60)).padStart(2, '0')}:00Z` }));

test('the order: yours first, then working, then what only grew, then quiet, then what nobody has to answer; the newest first in each', () => {
  for (let seed = 1; seed <= 200; seed++) {
    const roll = dice(seed), rows = some(roll, 1 + roll(9)), byId = new Map(rows.map((r) => [r.id, r]));
    const out = orderOf(rows).map((id) => byId.get(id)!);
    expect(out.length).toBe(rows.length);
    for (let i = 1; i < out.length; i++) {
      const a = out[i - 1]!, b = out[i]!, d = RANK[faceOf(a)] - RANK[faceOf(b)];
      expect([seed, d < 0 || (d === 0 && a.since >= b.since)]).toEqual([seed, true]);
    }
  }
});

test('whatever begins or ends, the lane keeps its room: each session has one line, no place is blank while another waits for one, and under a hand nothing moves', () => {
  let alone = 0;
  for (let seed = 1; seed <= 400; seed++) {
    const roll = dice(seed), room = roll(9);
    let places: string[] = [];
    for (let step = 0; step < 8; step++) {
      const held = roll(3) === 0, before = places;
      // Half the time some only leave; else any of nine run, in any order.
      const now = roll(2) === 0 ? before.filter((id) => id !== '' && roll(3) > 0) : Array.from({ length: 9 }, (_, i) => `s${i}`).filter(() => roll(2) === 0).sort(() => roll(3) - 1);
      places = placesOf(now, before, room, held);
      const where = [seed, step, room, held, before, now, places];
      const shown = places.filter((id) => id !== '');
      expect([new Set(shown).size, ...where]).toEqual([shown.length, ...where]);
      expect([now.every((id) => shown.includes(id)), ...where]).toEqual([true, ...where]);
      // A blank line is inside the room, and there only while every session has a line in it.
      if (places.slice(0, room).includes('')) expect([places.length <= room, ...where]).toEqual([true, ...where]);
      expect([places.slice(room).includes(''), ...where]).toEqual([false, ...where]);
      if (held) expect([before.slice(0, room).every((id, i) => id === '' || places[i] === id), ...where]).toEqual([true, ...where]);
      else expect([shown, ...where]).toEqual([now, ...where]);
      // One that left leaves its own line blank, not another's, unless one was waiting for it.
      const left = before.slice(0, room).flatMap((id, i) => (id !== '' && !now.includes(id) ? [i] : []));
      if (!held && now.every((id) => before.includes(id)) && before.length <= room) for (const i of left) { alone++; expect([places[i], ...where]).toEqual(['', ...where]); }
    }
  }
  expect(alone).toBeGreaterThan(50);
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
    await s.draw();
    const board = await s.board(), first = s.lane();
    expect(await s.board()).toBe(board);
    expect(s.lane()).toBe(first);
    s.at.sessions = [row({ id: 'a', state: 'ended', said: 'Done.\n\n**Well.**' })];
    const later = await s.board(), second = s.lane();
    expect(later).not.toBe(board);
    expect(second).not.toBe(first);
    const shapes = shapeFields(readFileSync(new URL('../shapes.contract', import.meta.url), 'utf8'));
    const names = (shape: string) => shapes.get(shape)!.map((f) => f.name).sort();
    for (const b of [board, later]) {
      expect(Object.keys(b).sort()).toEqual(names('Lane'));
      expect(Object.keys(b.open).sort()).toEqual(names('LiveOpen'));
      expect(Object.keys(b.next).sort()).toEqual(names('LiveNext'));
    }
    s.at.sessions = [];
    await s.board();
    for (const lane of [first, second, s.lane()]) {
      expect(Object.keys(lane).sort()).toEqual(names('Running'));
      for (const l of lane.lines) expect(Object.keys(l).sort()).toEqual(names('LiveLine'));
    }
    expect(second.lines[0]).toMatchObject({ word: 'your turn', tool: '', note: 'Done. Well.' });
  });

  test('a server that does not say is off for good; one out of reach keeps what was seen, and says so', async () => {
    const none = server();
    none.at.sessions = null;
    await none.draw();
    expect(await none.board()).toMatchObject({ off: true, known: true });
    expect(none.lane()).toMatchObject({ lines: [] });
    const s = server();
    s.at.sessions = [row({ id: 'a' })];
    await s.ask();
    s.at.gone = true;
    expect(await s.board()).toMatchObject({ off: false, lost: true });
    expect(s.lane()).toMatchObject({ lines: [{ id: 'a' }] });
  });

  test('an answer that lands in a flight waits for the next poll, and never for ever', async () => {
    const s = server(), awake = S.awakeN;
    s.at.sessions = [row({ id: 'a' })];
    await s.ask();
    const first = await s.board();
    try {
      S.awakeN = 40;
      s.at.sessions = [row({ id: 'a', state: 'quiet', minutes: 1 })];
      expect(await s.board()).toBe(first);
      expect(await s.board()).toBe(first);
      expect(await s.board()).not.toBe(first);
      expect(s.lane().lines[0]!.state).toBe('quiet');
    } finally { S.awakeN = awake; }
  });

  test('a sift lets a line through for the session or for any agent of it, by the archive\'s own filters', async () => {
    const s = server([conv({ id: 'a', tags: ['release'], workspace: '/w/siftd', name: 'siftd' })]);
    s.at.sessions = [row({ id: 'a' }), row({ id: 'k', parent_id: 'a', workspace: '/w/painted', project: 'painted', agent_type: 'Explore' }), row({ id: 'b', workspace: '/w/portal', project: 'portal', git_remote: 'github.com/ada/reading-room', harness: 'codex_cli', said: 'The lamp is lit.' })];
    const kept = async (stack: string) => (await s.ask(stack)).lines.map((l) => l.id).sort();
    expect(await kept('')).toEqual(['a', 'b']);
    expect(await kept('in:siftd')).toEqual(['a']);
    expect(await kept('in:painted')).toEqual(['a']);
    expect([await kept('in:ada/reading-room'), await kept('in:=portal'), await kept('in:=port')]).toEqual([['b'], ['b'], []]);
    expect(await kept('tag:release')).toEqual(['a']);
    expect(await kept('via:codex')).toEqual(['b']);
    expect(await kept('has:agents')).toEqual(['a']);
    expect(await kept('lamp lit')).toEqual(['b']);
    expect(await kept('is:live')).toEqual(['a', 'b']);
    expect(await kept('-is:live')).toEqual([]);
    expect(await kept('in:nowhere')).toEqual([]);
  });

  test('its room is settled with the list, by the same sift, and holds until the list is drawn again', async () => {
    const s = server();
    // The list may be there before the server has said anything of what runs.
    expect(await s.draw()).toBe(-1);
    s.at.sessions = [row({ id: 'a' }), row({ id: 'b', workspace: '/w/portal', project: 'portal' }), row({ id: 'k', parent_id: 'a' })];
    await s.board();
    expect(s.lane()).toMatchObject({ working: 2 });
    // Asked for another list, it answers with the board it has, at once: the lane changes in the list's own frame.
    expect(await s.draw('in:portal')).toBe(1);
    const asked = s.asked.length;
    expect(s.lane()).toMatchObject({ lines: [{ id: 'b' }], working: 1, held: 1 });
    expect(await s.draw('in:nowhere')).toBe(0);
    expect(s.lane()).toMatchObject({ lines: [], working: 0, held: 2 });
    expect(await s.draw()).toBe(2);
    expect(s.lane()).toMatchObject({ working: 2, held: 0 });
    expect(s.asked.length).toBe(asked);
    s.at.sessions.push(row({ id: 'c' }));
    await s.board();
    expect(s.lane()).toMatchObject({ working: 3 });
    // A letter typed, or the window's width, asks the same sift of the same archive again: no new list.
    expect(await s.draw()).toBe(2);
    expect(await s.draw('', 'best')).toBe(3);
    // Conversations poured in are a new archive, so a new list.
    s.at.sessions.push(row({ id: 'd' }));
    await s.board();
    expect(await s.draw('', 'best')).toBe(3);
    s.at.all = [];
    expect(await s.draw('', 'best')).toBe(4);
  });

  test('a turn that ended is yours only where you are: an agent hands back to its sender, and a program\'s run to the program', async () => {
    const s = server();
    s.at.sessions = [row({ id: 'a', state: 'ended' }), row({ id: 'h', state: 'ended', headless: true }), row({ id: 'k', state: 'ended', parent_id: 'elsewhere' }), row({ id: 'q', state: 'asked' })];
    expect(await s.ask()).toMatchObject({ turn: 2, done: 2 });
    expect(await s.board()).toMatchObject({ waiting: 2 });
    expect((await s.ask()).lines.map((l) => [l.id, l.word])).toEqual([['a', 'your turn'], ['q', 'your turn'], ['h', 'done'], ['k', 'done']]);
  });
});

test('what waits for you: counted from when it came to wait, the least first, until you open it or it goes on; one that waited before you came, for a quarter of an hour', async () => {
  const ago = (m: number) => new Date(NOW - m * 60_000).toISOString().replace('.000Z', 'Z');
  const waits = (id: string, m: number, minutes = Math.max(0, m)) => row({ id, state: 'ended', since: ago(m), minutes });
  const s = server();
  s.at.sessions = [waits('a', 5), waits('old', 180), row({ id: 'c' }), row({ id: 'sent', running: 1 })];
  await s.board();
  expect(await s.board()).toMatchObject({ waiting: 1, next: { id: 'a' } });
  // `c` ends its turn; `sent` ended its own long ago, but only now is nothing of its own running.
  s.at.sessions = [waits('a', 5, 6), waits('old', 180), waits('c', -1), waits('sent', 30)];
  expect(await s.board()).toMatchObject({ waiting: 3, next: { id: 'c' } });
  // Opened, each leaves the count with the question, and the next is the one that has waited least of the rest.
  expect(s.board({ openId: 'c' })).toMatchObject({ waiting: 2, next: { id: 'a' } });
  expect(s.board({ openId: 'a' })).toMatchObject({ waiting: 1, next: { id: 'sent' } });
  expect(s.board({ openId: '' })).toMatchObject({ waiting: 1 });
  // It went on and ended again, between two looks: it waits again, but not while it is open in front of you.
  s.at.sessions = [waits('a', 5, 7), waits('c', -9), waits('sent', 30, 31)];
  expect(await s.board()).toMatchObject({ waiting: 2, next: { id: 'c' } });
  s.board({ openId: 'c' });
  s.at.sessions = [waits('a', 5, 7), waits('c', -12), waits('sent', 30, 31)];
  expect(await s.board()).toMatchObject({ waiting: 1 });
  s.board({ page: 'hidden' });
  s.at.sessions = [waits('a', 5, 7), waits('c', -20), waits('sent', 30, 31)];
  expect(await s.board()).toMatchObject({ waiting: 2, next: { id: 'c' } });
  const met = (await s.board({ page: 'visible' })).met;
  expect(s.board({ openId: '' })).toMatchObject({ waiting: 1 });
  // One that left the board has said nothing since: it waits still. One that goes on does not.
  s.at.sessions = [waits('a', 5, 7), waits('c', -20)];
  expect(await s.board()).toMatchObject({ waiting: 1, next: { id: 'sent', title: 'Title sent' } });
  s.at.sessions = [waits('a', 5, 7), waits('c', -20), row({ id: 'sent' })];
  // With none left to count, `g` still has the rows that say your turn: the least first, round again past the open one, and never the open one.
  expect(await s.board()).toMatchObject({ waiting: 0, next: { id: 'c' } });
  expect(s.board({ openId: 'c' })).toMatchObject({ waiting: 0, next: { id: 'a' } });
  expect(s.board({ openId: 'a' })).toMatchObject({ waiting: 0, next: { id: 'c' } });
  s.board({ openId: 'c' });
  s.at.sessions = [waits('c', -20), row({ id: 'sent' })];
  expect(await s.board()).toMatchObject({ waiting: 0, next: { id: '' } });
  // The next visit knows what was opened on this one.
  const later = server();
  later.at.sessions = [waits('a', 5, 7), waits('c', -20), waits('b', 8)];
  expect(await later.board({ met })).toMatchObject({ waiting: 1, next: { id: 'b' } });
  // Before you came, a quarter of an hour is as long as it counts.
  later.at.sessions = [waits('b', 8, 15)];
  expect(await later.board()).toMatchObject({ waiting: 0, next: { id: 'b', title: 'Title b' } });
  // siftd drops it at a quarter of an hour, and so may never have said 15. What came to wait since you came stays.
  const last = server();
  last.at.sessions = [waits('b', 14), row({ id: 'c' })];
  await last.board();
  last.at.sessions = [waits('b', 14), waits('c', -1)];
  expect(await last.board()).toMatchObject({ waiting: 2 });
  last.at.sessions = [];
  expect(await last.board()).toMatchObject({ waiting: 1, next: { id: 'c' } });
});

describe('the reader of a running session', () => {
  const NOWHERE = { moments: [], words: [], best: -1, all: true, near: false };
  const turns = (n: number) => ({ id: 'a', workspace: '/w/siftd', project: 'siftd', model: 'm', started_at: '2026-12-22T06:00:00Z', tags: ['release', 'siftd:derivative'], project_tags: ['release'], turns: Array.from({ length: n }, (_, i) => ({ timestamp: '', prompt: `Prompt ${i}`, narrative: [] })) });
  const reading = (s: ReturnType<typeof server>) => {
    const reader = makeReader({ getJson: s.live.getLively, postJson: async () => { throw new Error('unused'); }, findConversation: s.live.findLively, putTag: () => {}, tagsSince: () => () => undefined, oreOf: (v) => `ore.${v}`, soughtIn: async () => NOWHERE, passageIn: async () => NOWHERE });
    s.live.onGrown(reader.forget);
    return (show = '') => reader.transcript(['a', show, 0, 1_000_000, 'UTC', '', '', '', NOW] as never, undefined as never, undefined as never, undefined as never) as Promise<{ total: number; tags: string[]; via: string }>;
  };
  const cost = (s: ReturnType<typeof server>) => s.asked.filter((p) => p !== '/api/v1/live').length;

  test('it is read from the log over the archive\'s older cut, and asked for again only once the log has grown', async () => {
    const s = server([conv({ id: 'a', tags: ['taken off since'], harness: 'codex_cli' })]), read = reading(s);
    s.at.sessions = [row({ id: 'a', rev: 'a.1' })];
    s.at.archive.a = turns(1);
    s.at.logs.a = turns(2);
    await s.ask('', 'a');
    expect(await read()).toMatchObject({ total: 2, via: 'codex_cli', tags: [{ name: 'siftd:derivative', said: 'searched siftd' }, { name: 'release', said: 'release', given: true, lead: 'from siftd' }] });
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
    const cover = (s: ReturnType<typeof server>) => makeReader({ getJson: s.live.getLively, postJson: async () => { throw new Error('unused'); }, findConversation: s.live.findLively, putTag: () => {}, tagsSince: () => () => undefined, oreOf: (v) => `ore.${v}`, soughtIn: async () => NOWHERE, passageIn: async () => NOWHERE })
      .cover(['a', 'UTC'] as never, undefined as never, undefined as never, undefined as never) as Promise<{ title: string; total: number; via: string; workspace: string }>;
    const cold = server();
    cold.at.sessions = [row({ id: 'a', title: 'Mend the login test', turns: 7 })];
    expect(await cover(cold)).toMatchObject({ title: 'Mend the login test', total: 7, via: 'claude_code', workspace: 'siftd' });
    // One the archive has an older cut of goes by the name the lane gives it, at the length it has now.
    const known = server([conv({ id: 'a', title: 'could you look at', turns: 2 })]);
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
  expect(parseFilter('-is:live')).toEqual({ kind: 'is', value: 'live', negate: true });
  const c = conversationOf(row({ id: 'a' }));
  for (const [token, ids, ok] of [['is:live', ['a'], true], ['is:live', ['b'], false], ['is:live', [], false], ['-is:live', ['a'], false], ['-is:live', [], true]] as const) {
    expect([token, ids, passes(parseFilter(token), c, NOW, 'UTC', new Set(ids))]).toEqual([token, ids, ok]);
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

test('a running row\'s project, model, turns, tokens, cost and nearness are the list\'s columns, and whose it is where the list says that: the same widths, under the same room, in the same order', () => {
  const read = (file: string) => readFileSync(join(import.meta.dir, '..', file), 'utf8');
  const columns = (src: string, from: RegExp, to: string) => {
    const at = src.search(from), lines = src.slice(at, src.indexOf(to, at)).split('\n');
    // The room each is asked under: the nearest `if` it is indented in.
    const asked: [number, number][] = [];
    return lines.flatMap((line): [number, string][] => {
      const indent = line.search(/\S/), room = line.match(/^\s*if .*\broom >= (\d)/)?.[1], width = line.match(/flex="0 0 ([\d.]+rem)"/)?.[1];
      while (asked.length > 0 && asked.at(-1)![0] >= indent) asked.pop();
      if (room !== undefined) asked.push([indent, Number(room)]);
      return width === undefined ? [] : [[asked.at(-1)?.[1] ?? -1, width]];
    });
  };
  const list = columns(read('parts.contract'), /if columns and room >= 0/, 'text "started"');
  // The list's head counts its room one further, to say "turns" over a bare figure (`columnRoom`, app.contract).
  expect(list).toEqual([[0, '5rem'], [0, '7rem'], [1, '10.5rem'], [3, '3rem'], [2, '3.25rem'], [0, '4rem'], [0, '3rem']]);
  expect(read('app.contract')).toContain('derive columnRoom = room == 2 ? 3 : room');
  const lane = columns(read('live.contract'), /if shared\n/, 'text l.since');
  expect(lane.map(([, width]) => width)).toEqual(list.map(([, width]) => width));
  expect(lane.map(([room]) => room)).toEqual([-1, -1, 1, 2, 2, 0, -1]);
});

test('the board is asked for once before the view does, and that answer is the first look\'s; whoever wants it before then waits for the same look', async () => {
  let asks = 0;
  const board = makeBoard(async () => ({ live: true, sessions: [row({ id: `s${++asks}` })] }));
  board.lookEarly();
  expect([asks, board.now()]).toEqual([1, null]);
  await Promise.all([board.looked(), board.looked()]);
  expect([asks, [...board.now()!.ids]]).toEqual([1, ['s1']]);
  await board.look(); await board.looked();
  expect([asks, [...board.now()!.ids], [...board.seen.keys()]]).toEqual([2, ['s2'], ['s1', 's2']]);
});

test('a siftd that has no board, or will not say, has nothing running; one that is out of reach leaves what it said last', async () => {
  let answer = async (): Promise<unknown> => ({ live: true, sessions: [row({ id: 'a' })] });
  const board = makeBoard(() => answer()), after = async (next: typeof answer) => { answer = next; await board.look(); return [board.off(), board.lost(), [...board.now()!.ids]]; };
  await board.look();
  const refuses = (status: number) => async () => { throw new Refusal('no', status); };
  expect(await after(refuses(503))).toEqual([false, true, ['a']]);
  expect(await after(async () => { throw new TypeError('offline'); })).toEqual([false, true, ['a']]);
  expect(await after(async () => ({ live: true, sessions: [row({ id: 'b' })] }))).toEqual([false, false, ['b']]);
  for (const status of [403, 404]) expect(await after(refuses(status))).toEqual([true, false, []]);
  expect(await after(async () => ({ live: false }))).toEqual([true, false, []]);
});
