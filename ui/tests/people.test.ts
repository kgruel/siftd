import { afterEach, expect, test } from 'bun:test';
import { seedCorpus } from '../lib/corpus';
import { toRow } from '../lib/list';
import { namesFor, personSaid, whoSaid } from '../lib/people';
import { narrowRow } from '../lib/table';
import { conv } from './fixtures';

afterEach(() => seedCorpus(null));
const HASH = 'f3a9c1'.padEnd(64, '0'), NEAR = 'f3a9c1'.padEnd(64, '1'), UUID = '3f2504e0-4f89-41d3-9a0c-0305e82c3301';
const said = (...owners: string[]) => [...namesFor(owners).values()];

test('a person is called by the name their sign-in gives, an address by what stands before the @, and what no person would write by its first six', () => {
  expect(said('ada', 'Bob Lee', 'eve@example.com', HASH, UUID, '10842317')).toEqual(['ada', 'Bob Lee', 'eve', 'f3a9c1…', '3f2504…', '108423…']);
  // Words that only look a little like one stay whole.
  expect(said('decade', 'cafe', 'ada-lovelace', '42')).toEqual(['decade', 'cafe', 'ada-lovelace', '42']);
});

test('two people are never called the same: then both are said whole', () => {
  expect(said('ada@one.example', 'ada@two.example', 'eve@one.example')).toEqual(['ada@one.example', 'ada@two.example', 'eve']);
  expect(said('ada', 'ada@one.example')).toEqual(['ada', 'ada@one.example']);
  expect(said(HASH, NEAR)).toEqual([HASH, NEAR]);
});

test('a row says whose it is only where the archive is of more than one person', () => {
  const mine = conv({ owner: 'ada@example.com' }), other = conv({ owner: 'bob' }), nobodys = conv({ owner: '' });
  seedCorpus([mine, conv({ owner: 'ada@example.com' }), nobodys]);
  expect([mine, nobodys].map(whoSaid)).toEqual(['', '']);
  seedCorpus([mine, other, nobodys]);
  expect([mine, other, nobodys].map(whoSaid)).toEqual(['ada', 'bob', '']);
  expect(toRow(mine, 0, 'UTC')).toMatchObject({ who: 'ada', owner: 'ada@example.com' });
  expect(personSaid('ada@example.com')).toBe('ada');
  // Somebody the list has nothing of is still said: who keeps a copy, say.
  expect(personSaid('eve@example.com')).toBe('eve');
});

test('in a narrow window the name is counted among the facts a row wraps', () => {
  const c = conv({ owner: 'a person whose name is rather long', name: 'a project with a long name too' }), row = () => narrowRow(c, 330, false, 0, 'UTC');
  seedCorpus([c]); const alone = row();
  seedCorpus([c, conv({ owner: 'bob' })]);
  expect(row()).toBeGreaterThan(alone);
});
