"""The embeddings index's vectors are decoded in one place: the loader, and the sidecar that mirrors it.

Every reader of a vector goes through the loaded matrix in `storage/embeddings.py`
(`_EmbeddingCache`, which maps the sidecar or streams the blobs once): search
scores it, and the atlas and related conversations average it
(`conversation_vectors`). The sidecar's writer is the other decoder, because
it is the thing that turns the blobs into the file the loader maps.

Until 0.15.0 met the web UI's line, the atlas had its own reader that streamed
and decoded the blobs out of SQLite a second way. Two decoders of one matrix
drift: the sidecar, the tombstones, the witness and the normalisation are each
defined at the loader, and a second reader silently has none of them. So the
population of `np.frombuffer` calls under `src/siftd/` is stated here in full,
by function and count. A new decoder is a conversation, not an addition.

It matches the call by name (`frombuffer`, in either spelling), so it cannot
see a decode written some other way (`struct.unpack`, `array.array`). Acceptable:
a matrix is decoded with numpy everywhere in this codebase, and the one
`struct.unpack` (`storage/embeddings.py::_decode_embedding`) yields a Python list
for a single vector, not a matrix.
"""

from architecture.support import call_to, sites_by_function

# (module, function) -> calls. Permanent: these ARE the decoders.
DECODERS = {
    ("storage/embeddings.py", "_load_locked"): {"frombuffer": 1},  # the streamed load
    ("storage/embeddings.py", "_decode_embedding_numpy"): {"frombuffer": 1},
    ("storage/vector_sidecar.py", "_write_vectors"): {"frombuffer": 1},  # the sidecar's rewrite
    ("storage/vector_sidecar.py", "_vectors_in_rowid_order"): {"frombuffer": 1},  # its append/patch
}


def test_the_vectors_are_decoded_only_by_the_loader_and_the_sidecar():
    found = sites_by_function(call_to(("frombuffer",)))
    assert found == DECODERS, (
        "A new decoder of the embeddings blobs. Read the vectors through the loaded matrix "
        "(storage.embeddings.conversation_vectors, or the snapshot search uses) instead."
    )
