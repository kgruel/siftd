"""Snapshot mirror ordering is monotonic and preserves unchanged bytes."""

import json

from siftd.fetch.mirror import MirrorEntry, should_replace, write_snapshot


def entry(updated, origin="export", body="x"):
    return MirrorEntry("chatgpt_web", "fixture", updated, origin, {"body": body}, acquired_at="fixed")


def test_snapshot_newer_and_ranked_tie_replace(tmp_path):
    assert write_snapshot(entry("2"), tmp_path)
    assert write_snapshot(entry("3"), tmp_path)
    assert write_snapshot(entry("3", "api"), tmp_path)
    path = tmp_path / "chatgpt_web/fixture.json"
    old = path.read_bytes()
    assert not write_snapshot(entry("2", "api"), tmp_path)
    assert path.read_bytes() == old


def test_snapshot_properties_are_sensitive_to_reversed_comparisons():
    """These assertions are the mutation witnesses for > and tie-rank > comparisons."""
    older = entry("1").envelope()
    newer = entry("2").envelope()
    tied_export = entry("2", "export").envelope()
    tied_api = entry("2", "api").envelope()
    assert should_replace(newer, older)
    assert not should_replace(older, newer)
    assert should_replace(tied_api, tied_export)
    assert not should_replace(tied_export, tied_api)


def test_snapshot_identical_payload_does_not_churn_bytes(tmp_path):
    value = entry("2", "api")
    assert write_snapshot(value, tmp_path)
    path = tmp_path / "chatgpt_web/fixture.json"
    before = path.read_bytes()
    assert not write_snapshot(value, tmp_path)
    assert path.read_bytes() == before
    assert json.loads(before)["conversation"] == {"body": "x"}


def test_fetch_registry_names_existing_adapter_and_mirror_location():
    from siftd.adapters.registry import load_builtin_adapters
    from siftd.fetch import REGISTRY

    adapters = {plugin.name: plugin.module for plugin in load_builtin_adapters()}
    for name, module in REGISTRY.items():
        assert module.NAME == name
        assert name in adapters
        assert adapters[name].DEFAULT_LOCATIONS[0].endswith(f"mirror/{name}")


def test_import_sniff_accepts_export_shapes_only():
    from pathlib import Path

    from siftd.fetch.chatgpt_web import sniff

    assert sniff(Path("conversations.json"))
    assert sniff(Path("conversations-001.json"))
    assert not sniff(Path("other.json"))
