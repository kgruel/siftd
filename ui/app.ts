// siftd's data module: the wiring only. Each source lives in lib/ beside the
// pure functions it is made of. The corpus is loaded once and every sift is
// answered from memory; only a text mesh, a transcript and a write ask the server.
import type { Answer, Sources } from './app.contract.d.ts';
import { configure } from './lib/corpus';
import { sift, quotes } from './lib/sift';
import { transcript, callDetail, tag } from './lib/reader';
import { assay } from './lib/assay';

// The page is served by `siftd serve`, wherever that listens, so the API is
// the page's own origin: any http(s) origin is admitted and every request is
// same-origin by construction. SIFTD_API is unset in a real build; the tests
// set it to the stand-in server (server.ts), which is another origin.
const API: string = import.meta.env.SIFTD_API ?? '';
configure(API);
export const grants = 'net.fetch http:\nnet.fetch https:';

const sources: Sources = { sift, quotes, transcript, callDetail, tag, assay };

export const answer: Answer = (source, args, store, storage, native) =>
  sources[source](args, store, storage, native);
