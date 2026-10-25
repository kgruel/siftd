"""Snapshot mirror ordering is monotonic and preserves unchanged bytes."""
import json
from siftd.fetch.mirror import MirrorEntry, write_snapshot

def entry(updated, origin="export", body="x"):
    return MirrorEntry("chatgpt_web", "fixture", updated, origin, {"body": body}, acquired_at="fixed")

def test_snapshot_newer_and_ranked_tie_replace(tmp_path):
    assert write_snapshot(entry("2"), tmp_path)
    assert write_snapshot(entry("3"), tmp_path)
    assert write_snapshot(entry("3", "api"), tmp_path)
    p=tmp_path/"chatgpt_web/fixture.json"
    old=p.read_bytes()
    assert not write_snapshot(entry("2", "api"), tmp_path)
    assert p.read_bytes() == old

def test_export_sniff_and_split_name():
    from siftd.fetch.chatgpt_web import sniff
    from pathlib import Path
    assert sniff(Path("conversations.json"))
    assert sniff(Path("conversations-001.json"))
    assert not sniff(Path("other.json"))
