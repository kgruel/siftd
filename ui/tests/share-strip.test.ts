// The shares under the field: how many services and labs are named on one line each, and the `+N` for the rest.
import { expect, test } from 'bun:test';
import { STRIP, fitShares } from '../lib/sift';
import { group } from '../lib/format';
import { monoWidth, sansWidth } from '../lib/type';

type Share = Parameters<typeof fitShares>[0][number];
const share = (name: string, count: number, token = `via:${name}`): Share => ({ token, mark: '', name, count, pct: '', ore: 'ink', on: false });
const FEW = { via: [share('Claude Code', 325), share('Codex CLI', 120), share('Antigravity', 60), share('Pi', 9), share('Aider', 4)], by: [share('Anthropic', 323), share('OpenAI', 130), share('Google', 52), share('Unknown', 13), share('DeepSeek', 3)], names: { via: 5, by: 5 } };
/** `other` stands for three names more. */
const MANY = { via: [share('Claude Code', 12_279), share('Codex CLI', 4846), share('Antigravity', 1902), share('Pi', 690), share('Gemini CLI', 210), share('other', 73, '')], by: [share('Anthropic', 12_120), share('OpenAI', 5036), share('Google', 1973), share('Unknown', 871)], names: { via: 8, by: 4 } };

/** A line's width as parts.contract sets it: a 20 px label, the bar, then each share's mark, name and count, 16 px apart. */
const line = (shares: Share[], shown: number, more: number, bar: number) => {
  const parts = shares.slice(0, shown).map((s) => (s.token === '' ? 0 : 13 + 6) + sansWidth(s.name, 12) + 6 + monoWidth(group(s.count), 11));
  if (more > 0) parts.push(sansWidth(`+${more}`, 12));
  return 20 + 12 + bar + 12 + parts.reduce((a, b) => a + b, 0) + 16 * Math.max(0, parts.length - 1);
};

test('both lines fit at every width, neither is favoured, each has a name before a long bar, no more would fit, and `+N` counts every name that is not shown', () => {
  for (const { via, by, names } of [FEW, MANY]) for (let room = 338; room <= 1900; room += 7) {
    const f = fitShares(via, by, room, names), says = [names.via, room], width = (kv: number, mv: number, kb: number, mb: number) => line(via, kv, mv, f.shareBar) + 28 + line(by, kb, mb, f.shareBar);
    const left = (shares: Share[], k: number, all: number) => (k >= shares.length ? 0 : all - shares.slice(0, k).filter((s) => s.token !== '').length);
    expect([...says, f.viaMore, f.byMore]).toEqual([...says, left(via, f.viaShown, names.via), left(by, f.byShown, names.by)]);
    expect([...says, width(f.viaShown, f.viaMore, f.byShown, f.byMore) <= room]).toEqual([...says, true]);
    const fits = (kv: number, kb: number) => width(kv, left(via, kv, names.via), kb, left(by, kb, names.by)) + 2 * STRIP.slack <= room;
    // One line runs ahead by two only where the other's next did not fit when it was level.
    const [kv, kb] = [f.viaShown, f.byShown];
    if (kv < via.length) expect([...says, fits(kv + 1, kb), kb > kv + 1 && fits(kv + 1, kv + 1)]).toEqual([...says, false, false]);
    if (kb < by.length) expect([...says, fits(kv, kb + 1), kv > kb + 1 && fits(kb + 1, kb + 1)]).toEqual([...says, false, false]);
    // The bars give way to a name of each line, and to nothing else; a line with no name has a bar as short as one goes.
    const whole = line(via, 1, left(via, 1, names.via), STRIP.bar) + 28 + line(by, 1, left(by, 1, names.by), STRIP.bar) + 2 * STRIP.slack <= room;
    expect([...says, f.shareBar === STRIP.bar]).toEqual([...says, whole]);
    expect([...says, Math.min(kv, kb) > 0 || f.shareBar === STRIP.barMin]).toEqual([...says, true]);
  }
  expect(fitShares(FEW.via, FEW.by, 1900, FEW.names)).toEqual({ viaShown: 5, viaMore: 0, byShown: 5, byMore: 0, shareBar: STRIP.bar });
});
