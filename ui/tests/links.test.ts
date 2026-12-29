// An address someone kept opens the sift it always opened. What is written is an interface: the words on the page may
// change, and these may not. The table was made by the page before its words changed (commit a219721d).
import { afterEach, expect, test } from 'bun:test';
import { answerStack, seedCorpus, sifted, type Conversation } from '../lib/corpus';
import { configure } from '../lib/http';
import { conv } from './fixtures';

const NOW = Date.parse('2026-11-28T12:00:00Z'), at = (s: string) => Date.parse(`${s}Z`);
const archive = (): Conversation[] => [
  conv({ id: 'a', title: 'The parent', at: at('2026-11-27T13:50:00'), cost: 22, tokens: 30_000_000, turns: 14, tags: ['review'], branch: 'main', tools: { 'file.edit': 3, 'shell.execute': 2 }, toolTags: { 'shell:vcs': 2 } }),
  conv({ id: 'b', title: 'The agent', at: at('2026-11-27T13:55:00'), parent: 'a', kin: 'subagent', agent: 'Explore', cost: 0.4, tokens: 800_000, turns: 1, errors: 2, tools: { 'file.edit': 4 }, toolErrors: { 'file.edit': 2 } }),
  conv({ id: 'c', title: 'Another place', at: at('2026-11-20T22:10:00'), workspace: '/w/my project', name: 'my project', harness: 'codex_cli', vendor: 'openai', model: 'gpt-6.2-astra', cost: 6 }),
  conv({ id: 'd', title: 'A bench', at: at('2026-11-14T01:00:00'), workspace: '/w/bench', name: 'bench', harness: 'antigravity_cli', vendor: 'google', model: 'gemini-4-neon', cost: null, tokens: 400_000 }),
  conv({ id: 'e', title: 'Long ago', at: at('2026-10-05T09:00:00'), model: 'claude-fable-5-2', cost: 2, tokens: 90_000, turns: 11, tags: ['keep', 'review'] }),
];
const OLD: Record<string, string> = {
  'in:siftd': 'b a e',
  'ws:siftd': 'b a e',
  'workspace:siftd': 'b a e',
  '-in:bench': 'b a c e',
  'in:my project': 'c',
  'via:codex': 'c',
  'harness:codex_cli': 'c',
  'by:anthropic': 'b a e',
  'model:fable': 'e',
  '#review': 'a e',
  'tag:review': 'a e',
  '7d': 'b a',
  '24h': 'b a',
  '2w': 'b a c',
  'on:2026-11-20': 'c',
  'on:2026-W47': 'c',
  'on:2026-11': 'b a c d',
  'on:2026': 'b a c d e',
  'on:2026-11-10..2026-11-21': 'c d',
  'on:2026-11-27T13:45..13:52': 'a',
  'at:22': 'c',
  'at:21-02': 'c d',
  'dow:fri': 'b a c',
  'dow:weekend': 'd',
  'is:subagent': 'b',
  'is:agent': 'b',
  'is:root': 'a c d e',
  '-is:root': 'b',
  'has:error': 'b',
  'has:errors': 'b',
  'has:agents': 'a',
  '-has:agents': 'b c d e',
  'tool:edit': 'b a',
  'failed:edit': 'b',
  'shell:vcs': 'a',
  'shell:git': 'a',
  'shell:*': 'a',
  'branch:main': 'a',
  'agent:explore': 'b',
  '$>5': 'a c',
  '$<1': 'b',
  'cost:>5': 'a c',
  'tokens:>1m': 'a',
  'turns:>10': 'a e',
  'in:siftd|by:anthropic|$>1': 'a e',
  'in:siftd|-is:subagent|30d': 'a',
};
/** And what is asked of siftd for the filters it answers. */
const ASKED: Record<string, string> = {
  'sqlite': '/api/v1/conversations?n=1000000&fields=id&search="sqlite"',
  'sqlite migration': '/api/v1/conversations?n=1000000&fields=id&search="sqlite" "migration"',
  '"drop in place"': '/api/v1/conversations?n=1000000&fields=id&search="drop in place"',
  '-sqlite': '/api/v1/conversations?n=1000000&fields=id&search="sqlite"',
  '~a migration plan': '/api/v1/search?q=a migration plan&mode=auto&view=conversations&n=200',
  'file:corpus.ts': '/api/v1/conversations?n=1000000&fields=id,touched&file=corpus.ts /api/v1/conversations?n=1000000&fields=id&files_recorded=false',
  'file:lib/': '/api/v1/conversations?n=1000000&fields=id,touched&file=lib/ /api/v1/conversations?n=1000000&fields=id&files_recorded=false',
  'wrote:*.sql': '/api/v1/conversations?n=1000000&fields=id,touched&wrote=*.sql /api/v1/conversations?n=1000000&fields=id&files_recorded=false',
};

const realFetch = globalThis.fetch;
afterEach(() => { globalThis.fetch = realFetch; seedCorpus(null); });

test('every kind of filter an address could hold keeps what it kept', async () => {
  configure('http://siftd.test');
  const kept: Record<string, string> = {};
  for (const address of Object.keys(OLD)) {
    seedCorpus(archive());
    kept[address] = (await sifted(address, '', NOW, 'UTC')).kept.map((c) => c.id).join(' ');
  }
  expect(kept).toEqual(OLD);
});

test('and what siftd answers is asked as it was', async () => {
  configure('http://siftd.test');
  const asked: Record<string, string> = {};
  for (const address of Object.keys(ASKED)) {
    const urls: string[] = [];
    globalThis.fetch = (async (input: Request | string) => {
      const u = new URL(typeof input === 'string' ? input : input.url);
      urls.push(decodeURIComponent(u.pathname + u.search));
      return Response.json({ conversations: [{ id: 'a' }], results: [], sessions: [] });
    }) as typeof fetch;
    seedCorpus(archive());
    await answerStack(address, '', '');
    asked[address] = urls.join(' ');
  }
  expect(asked).toEqual(ASKED);
});
