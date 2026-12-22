// The words a person reads are the approved ones (README, "Words"): a retired one is nowhere in what the pages say,
// contracts, TypeScript, the installed app's own card and the assay's saved card alike.
import { describe as group, expect, test } from 'bun:test';
import { everythingSaid, pages, saidIn, type Said } from './vocabulary';

/** Retired, each by what is said instead ('' for nothing at all). Exact: a word comes back only by leaving this list. */
const RETIRED: readonly [RegExp, string][] = [
  [/\bmesh(?:es)?\b/i, 'filter'],
  [/\bfloors?\b|\bworkspaces?\b/i, 'project'],
  [/\bservices?\b/i, 'harness'],
  [/\b(?:grains?|beads?)\b/i, 'conversation'],
  [/\b(?:hopper|bays?|slots?|trays?)\b/i, 'what it does: all, held back by, next filter'],
  [/\bbegun alike\b/i, 'batch'],
  [/\blanes?\b/i, 'running now'],
  [/\bcores?\b|\bdrill\b/i, 'turns'],
  [/\bclaims?\b/i, 'area'],
  [/\b(?:re|un)?survey(?:s|ed|or)?\b/i, 'map'],
  [/\bgazetteer\b/i, 'places'],
  [/\bpapers?\b/i, ''],
  [/\b(?:certificate|specimen|colophon|hallmark)s?\b/i, ''],
  [/\b(?:plate|section) (?:[ivxlc]+\b|\d|…)/i, ''],
  [/\bdividend\b|\bcaching kept\b/i, 'saved by caching'],
  [/\bpaid\b/i, 'at API prices'],
  [/\bbasis\b|\bweigh(?:s|ed|ing)?\b/i, 'count by'],
  [/\b(?:held|holds?|holding)\b(?! (?:back|nothing back|it\b|Shift))/i, 'held back'],
  [/\bbores?\b/i, 'conversation'],
  [/\bsidetracks?\b/i, 'sub-agent'],
  [/\bthreads?\b/i, 'conversation'],
  [/\bstrat(?:um|a)\b/i, 'column'],
  [/\bloupe\b/i, ''],
  [/\bgrew\b/i, 'active'],
  [/\bpour(?:s|ed|ing)?\b/i, 'loading'],
  [/\blift(?:s|ed|ing)?\b/i, 'remove'],
  [/\b(?:stand|turn)(?:s|ed|ing)? (?:(?:it|them|any|one) )?(?:up|over)\b/i, 'add; keep what it holds back'],
  [/(?<!-)\blabels?\b/i, 'tag'],
  [/\bctx\b/i, 'context'],
  [/\bdearest\b/i, 'costliest'],
];
const retiredIn = (text: string) => RETIRED.filter(([word]) => word.test(text)).map(([word]) => word.source);

/**
 * Strings that hold a retired word and are not read by anyone: a source's name for a place on the page, a wire's field,
 * a sound's file. And the assay's, whose own pass is open: it empties its part at the merge. This list only shrinks.
 */
const NAMES: Record<string, readonly string[]> = {
  'app.contract': [
    'assets/sounds/grain-a.wav',
    'assets/sounds/grain-b.wav',
    'assets/sounds/grain-c.wav',
    'assets/sounds/held.wav',
    'assets/sounds/lift.wav',
    'workspace:',
    'lane',
    'tray-title',
    'mesh-…-look',
    'papers-open',
    'papers-box',
    'label',
  ],
  'atlas.contract': ['grains'],
  'lib/field/card.ts': ['workspace'],
  'lib/field/ghosts.ts': ['bay…:…'],
  'lib/field/sim.ts': ['pour', 'lift'],
  'lib/field/sources.ts': [
    'lift',
    'assets/sounds/held.wav',
    'assets/sounds/grain-a.wav',
    'assets/sounds/grain-b.wav',
    'assets/sounds/grain-c.wav',
  ],
  'lib/corpus.ts': ['/api/v1/workspaces?n=100000'],
  'lib/live.ts': ['grew'],
  'lib/mesh.ts': [
    'workspace',
    'workspaces',
    'service',
    'label',
    'labels',
  ],
  'lib/sift.ts': ['workspace'],
  'lib/table.ts': [
    'bay:…',
    ' slot',
    'beads',
    'strata',
  ],
  'lib/transcript.ts': ['label'],
  'lib/xray.ts': ['held'],
  'modules/web/index.js': ['papers-box'],
  'reader.contract': ['paper-at-…', 'papers-box'],
};
const ASSAY: Record<string, readonly string[]> = {
  'app.contract': ['floors', 'floor-open-…', 'floors-head'],
  'assay.contract': [
    'floors',
    'floors-head',
    'Nothing in the pan to weigh.',
    'Lift a mesh, or turn one over to keep what it was holding.',
    'The certificate, number …',
    'the certificate',
    'Section VI: the floors',
    'section VI',
    'the floors',
    'workspace',
    'workspaces',
    'the specimen card',
    'workspace names',
    'Workspace names on the card',
    'The specimen card: …, ….',
    'Colophon: the whole archive',
    'colophon',
    'labels',
    'Label …: … conversations. Sift by it.',
    'certificate no. …',
    'Weigh the page by',
    'basis',
    'Weigh by conversations',
    'Weigh by tokens',
    'Weigh by cost',
    'Plate I as a table: tokens and dollars by kind',
    'Close the floor …',
    'Open the floor …',
    'weigh the whole page by this floor',
    'reading the floor',
    'Label …, …. Sift by it.',
  ],
  'lib/alluvial.ts': ['workspace', 'WORKSPACE', '… more floors'],
  'lib/assay.ts': [
    'workspaces',
    ' Go to the floors.',
    'last poured',
    'caching kept',
    'The dividend counts priced conversations only: their input at the input rate, less what caching cost.',
    '1-hour cache writes are priced at the 5-minute rate (1.25× input, not 2×): cost reads low, the dividend high.',
    'Caching kept',
    '…, … tokens. This siftd does not say how they were billed, so there is no dividend to weigh.',
    'more than it saved · paid ………',
    'of … at full price · paid ………',
    'Plate I. …: … above, … below, each kind of token joined to itself by a band. Tokens are of every conversation; dollars of the … priced ones.… Reasoning is stippled inside output where it is reported.',
    'Weighed by …',
    '… weighed',
    '…. Area is …; colour is the lab that holds two thirds of the day.…',
    '/api/v1/workspaces?n=100000',
    '/api/v1/workspaces/…',
  ],
  'lib/economy.ts': ['Nothing in the pan to weigh.', ' No price is known for any of it, so no dollars are weighed.', '. Caching kept '],
  'lib/plates/card.ts': [
    'siftd · assay certificate',
    'Caching kept',
    'more than it saved  ·  paid …',
    'of … at full price  ·  paid …',
    'floor …',
  ],
  'lib/plates/one.ts': [
    'the dividend, on the full-price scale',
    '– no known price for anything here: no dollars to weigh',
    'paid …',
    'caching kept …',
  ],
};

const found = (said: readonly Said[]) => said.filter((s) => retiredIn(s.text).length > 0);

test('no page says a retired word', () => {
  const files = pages();
  expect([files.length > 50, ...['app.contract', 'assay.contract', 'app.json', 'app.ts', 'lib/plates/card.ts', 'modules/web/list.js', 'tools/card.mjs'].map((f) => files.includes(f))]).not.toContain(false);
  const allowed = new Map<string, string>();
  for (const list of [NAMES, ASSAY]) for (const [file, texts] of Object.entries(list)) for (const text of texts) allowed.set(`${file}: ${text}`, text);
  const said = new Set(found(everythingSaid()).map((s) => `${s.file}: ${s.text}`));
  expect([...said].filter((s) => !allowed.has(s))).toEqual([]);
  // What is allowed is still there: an entry goes when its string does.
  expect([...allowed.keys()].filter((s) => !said.has(s))).toEqual([]);
});

group('a retired word is seen wherever one can be put', () => {
  const contract = (line: string) => saidIn('x.contract', `component X\n  view\n    ${line}\n`), script = (line: string) => saidIn('lib/x.ts', `export function x(n: number, mesh: string): string {\n  ${line}\n}\n`);
  const seen: Record<string, Said[]> = {
    'a text': contract('text "the hopper" class=Stamp'),
    'a label': contract('KeyButton(label="lift", tid="x")'),
    'an aria-label': contract('view aria-label=`${n} meshes. Remove one.` testId="x"'),
    'a title': contract('button press=go title="Turn the mesh over"'),
    'a placeholder': contract('input value=draft placeholder="in a workspace"'),
    'a branch of a choice': contract('text (n > 0 ? "kept" : "in the tray") class=Stamp'),
    'a string inside a template': contract('text `${n} ${n == 1 ? "grain" : "kept"}` class=Fact'),
    'a function of the contract': saidIn('x.contract', 'fn wellHint(): string = ["a word", "in a floor"].join(", ")\n'),
    'a message a source builds': script('return `held by ${n} of them`;'),
    'a noun in a table': saidIn('lib/x.ts', "export const NOUN: Record<string, string> = { ws: 'workspace', tag: 'tag' };\n"),
    'a word drawn on a canvas': script("ctx.fillText('SURVEYED', 0, n); return '';"),
    'a script the page loads': saidIn('modules/web/x.js', "el.setAttribute('aria-label', 'the gazetteer');\n"),
    "the installed app's own card": saidIn('app.json', '{ "description": "A certificate of your agents" }'),
  };
  for (const [place, said] of Object.entries(seen)) test(place, () => expect(found(said).length).toBe(1));

  test('and not where no one reads it: a comment, a test id, a comparison, a key', () => {
    expect(found([
      ...contract('text "kept" testId=`mesh-${n}` // the hopper'), ...contract('if kind == "claim"'), ...contract('KeyAim(glyph="lift", said="Remove it", tid="tray-shut")'),
      ...script("// a bay's grains\n  /* the survey */ if (mesh === 'lane') return found['claim'] ?? ''; switch (mesh) { case 'bay': return 'kept'; } return /^['\"]?core/.test(mesh) ? '' : 'kept';"),
    ])).toEqual([]);
  });

  test('every retired word is one: the approved ones pass', () => {
    for (const fine of ['filter', 'project', 'harness', 'conversation', 'batch', 'running now', 'turns', 'area', 'map', 'places', 'saved by caching', 'at API prices', 'count by', 'the pan', 'the assay', 'the atlas', 'held back by in:siftd', 'it holds back 2', 'What this filter holds back', 'swarm', 'your turn', 'plate', 'set aside', 'copy'])
      expect([fine, retiredIn(fine)]).toEqual([fine, []]);
  });
});
