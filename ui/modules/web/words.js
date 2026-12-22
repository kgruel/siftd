// Which stretches of a text are the words a search found. Pure: the page module maps them onto the DOM.
//
// siftd says the words as they are written there (`leases` for `lease*`), so nothing here stems or takes a
// prefix. A word is a run of letters and digits, as the index's tokenizer reads it; case and accents aside.

const WORD = /[\p{L}\p{N}\p{M}]+/gu;
const plain = (s) => s.normalize('NFKD').replace(/\p{M}+/gu, '').toLowerCase();

/** `[start, end)` of every word of `words` in `text`, in order; a phrase is its words with anything but a word between. */
export function found(text, words) {
  const by = new Map();
  for (const said of words) {
    const parts = (said.match(WORD) ?? []).map(plain);
    if (parts.length === 0) continue;
    const from = by.get(parts[0]);
    if (from) from.push(parts); else by.set(parts[0], [parts]);
  }
  if (by.size === 0) return [];
  const tokens = [...text.matchAll(WORD)].map((m) => ({ at: m.index, end: m.index + m[0].length, word: plain(m[0]) }));
  const out = [];
  for (let i = 0; i < tokens.length; i++) {
    let reach = 0;
    for (const parts of by.get(tokens[i].word) ?? []) {
      if (parts.length > reach && parts.every((p, k) => tokens[i + k]?.word === p)) reach = parts.length;
    }
    if (reach === 0) continue;
    out.push([tokens[i].at, tokens[i + reach - 1].end]);
    i += reach - 1;
  }
  return out;
}
