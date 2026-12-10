"""Regression tests for cross-device erasure folding and legacy resurrection suppression.

Covers ``specs/multi_device_sync.spock`` (``erased_session_never_indexed``):
- Whole-source erasure on ANY device suppresses copies on every other device.
- Whole-source erasure in the vault blocks resurrection from ``legacy_db``.
- Partial-line erasure (and non-erased VaultErrors / un-erased empty sources)
  still index normally.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import harnesslog
import pytest
from harnesslog.decoders import HARNESSES, aider
from harnesslog.tree import ContentBlock, Conversation, Prompt, Response, Usage
from rawcask import Address, Generation, Vault, VaultError

from siftd.annotations import append_annotation
from siftd.capture import capture_source, erase_source
from siftd.capture.vault import DecodedEnvelope, HostFacts
from siftd.ids import canonical_sid, session_id, session_ref
from siftd.index.query import get_conversation_detail, list_conversations
from siftd.index.rebuild import rebuild_index
from siftd.index.schema import open_index_ro
from siftd.index.update import update_index
from siftd.legacy.reader import LegacySession, LegacyTag

FIXTURES = Path(__file__).parent / "fixtures"


def _make_legacy_conv(
    ext_id: str, *, harness: str = "claude_code", started_at: str = "2026-03-01T10:00:00Z"
) -> Conversation:
    return Conversation(
        harness=harness,
        external_id=ext_id,
        started_at=started_at,
        ended_at="2026-03-01T10:05:00Z",
        workspace_path="/work/alpha",
        prompts=[
            Prompt(
                timestamp=started_at,
                content=[ContentBlock("text", {"text": f"prompt for {ext_id}"})],
                responses=[
                    Response(
                        timestamp="2026-03-01T10:01:00Z",
                        model="claude-sonnet-4-5-20250929",
                        usage=Usage(input_tokens=100, output_tokens=50),
                        content=[ContentBlock("text", {"text": f"answer for {ext_id}"})],
                    ),
                ],
            ),
        ],
    )


def _live_cc_bundle(tmp_path: Path, stem: str) -> tuple[Any, harnesslog.Bundle]:
    cc = next(h for h in HARNESSES if h.name == "claude_code")
    raw = (FIXTURES / "claude_code_minimal.jsonl").read_text(encoding="utf-8").replace("test-session-1", stem)
    src_file = tmp_path / f"{stem}.jsonl"
    src_file.write_text(raw, encoding="utf-8")
    return cc, harnesslog.open_file(cc, src_file)


def _erased_lines_envelope(harness: Any, addr: Address, path: Path, *, through_byte: int = 120) -> DecodedEnvelope:
    bundle = harnesslog.Bundle(
        harness=harness,
        path=path,
        lines=(harnesslog.Line(1, 0, None), harnesslog.Line(2, 60, None)),
    )
    gen = Generation(
        address=addr,
        shape="lines",
        chunks=(),
        erased=((0, through_byte),),
        through_line=2,
        through_byte=through_byte,
        current=True,
        input_key="erased-k",
        path=None,
    )
    return DecodedEnvelope(bundle=bundle, generation=gen, host_facts=HostFacts(), erased_lines=(1, 2))


@pytest.mark.parametrize(("erased_dev", "live_dev"), [("laptop", "bench"), ("bench", "laptop")])
def test_cross_device_erasure_lines_source_both_orders(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    erased_dev: str,
    live_dev: str,
) -> None:
    """Erasing a lines source on either device suppresses the other device's copy regardless of sort order."""
    vault_dir = tmp_path / "vault"
    Vault(vault_dir, "homelab")
    index_path = tmp_path / "index.db"
    cc, live_bundle = _live_cc_bundle(tmp_path, "sess-erased")
    source_name = "claude_code/sess-erased"

    def _fake_list(_vault: Vault, harness: Any) -> list[Address]:
        if harness.name == "claude_code":
            return [Address(live_dev, source_name), Address(erased_dev, source_name)]
        return []

    def _fake_reconstruct(_vault: Vault, harness: Any, addr: Address, *, tail: bool = False) -> DecodedEnvelope:
        if addr.device == erased_dev:
            return _erased_lines_envelope(harness, addr, tmp_path / "sess-erased.jsonl")
        gen = Generation(
            address=addr,
            shape="lines",
            chunks=(),
            erased=(),
            through_line=4,
            through_byte=400,
            current=True,
            input_key="live-k",
            path=None,
        )
        return DecodedEnvelope(bundle=live_bundle, generation=gen, host_facts=HostFacts(), erased_lines=())

    monkeypatch.setattr("siftd.capture.vault.list_primary_sources", _fake_list)
    monkeypatch.setattr("siftd.capture.vault.reconstruct_bundle", _fake_reconstruct)

    res = rebuild_index(index_path=index_path, vault_dir=vault_dir)
    assert res.sessions_indexed == 0
    assert res.from_vault == 0
    assert list_conversations(index_path)["conversations"] == []


@pytest.mark.parametrize(("erased_dev", "live_dev"), [("laptop", "bench"), ("bench", "laptop")])
def test_cross_device_erasure_vault_error_and_non_erased_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    erased_dev: str,
    live_dev: str,
) -> None:
    """VaultError('erased') on any device suppresses other copies; VaultError('chunk-missing') does not."""
    vault_dir = tmp_path / "vault"
    Vault(vault_dir, "homelab")
    cc, live_bundle = _live_cc_bundle(tmp_path, "sess-blob")
    source_name = "claude_code/sess-blob"

    def _fake_list(_vault: Vault, harness: Any) -> list[Address]:
        if harness.name == "claude_code":
            return [Address(live_dev, source_name), Address(erased_dev, source_name)]
        return []

    error_code = "erased"

    def _fake_reconstruct(_vault: Vault, harness: Any, addr: Address, *, tail: bool = False) -> DecodedEnvelope:
        if addr.device == erased_dev:
            raise VaultError(error_code, str(addr))
        gen = Generation(
            address=addr,
            shape="blob",
            chunks=(),
            erased=(),
            through_line=0,
            through_byte=400,
            current=True,
            input_key="live-k",
            path=None,
        )
        return DecodedEnvelope(bundle=live_bundle, generation=gen, host_facts=HostFacts(), erased_lines=())

    monkeypatch.setattr("siftd.capture.vault.list_primary_sources", _fake_list)
    monkeypatch.setattr("siftd.capture.vault.reconstruct_bundle", _fake_reconstruct)

    idx_erased = tmp_path / "erased.db"
    res_erased = rebuild_index(index_path=idx_erased, vault_dir=vault_dir)
    assert res_erased.sessions_indexed == 0
    assert res_erased.from_vault == 0

    # Non-erased VaultError (e.g. incomplete sync) must NOT suppress a healthy peer copy.
    error_code = "chunk-missing"
    idx_missing = tmp_path / "missing.db"
    res_missing = rebuild_index(index_path=idx_missing, vault_dir=vault_dir)
    assert res_missing.sessions_indexed == 1
    assert res_missing.from_vault == 1


def test_vault_erasure_blocks_legacy_resurrection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Whole-erased vault sources (lines, percent-encoded, Aider, collision-disambiguated) never resurrect.

    The resurrection source is ``legacy_db``.
    """
    vault_dir = tmp_path / "vault"
    Vault(vault_dir, "laptop")
    ann_dir = tmp_path / "annotations"
    legacy_db = tmp_path / "legacy.db"
    legacy_db.write_bytes(b"placeholder")
    index_path = tmp_path / "index.db"

    erased_lines_ref = session_ref("claude_code", canonical_sid("claude_code", "claude_code::sess-erased-lines"))
    erased_enc_ref = session_ref("claude_code", canonical_sid("claude_code", "claude_code::sess:encoded"))
    erased_aider_ref = session_ref("aider", canonical_sid("aider", "aider::f8e74e127577::2025-07-15 14:32:01"))
    erased_disambig_ref = session_ref("claude_code", canonical_sid("claude_code", "claude_code::sess-disambig"))
    live_legacy_ref = session_ref("claude_code", canonical_sid("claude_code", "claude_code::sess-live-legacy"))

    # Add durable user annotation on an erased session to confirm it is not applied.
    append_annotation(ann_dir, "laptop", target=erased_lines_ref, tag="should-not-appear", state="present", by="alice")

    def _fake_list(_vault: Vault, harness: Any) -> list[Address]:
        if harness.name == "claude_code":
            return [
                Address("laptop", "claude_code/sess-erased-lines"),
                Address("laptop", "claude_code/sess%3Aencoded"),
                Address("laptop", "claude_code/sess-disambig-deadbeef1234"),
            ]
        if harness.name == "aider":
            return [Address("laptop", "aider/f8e74e127577%3A%3A2025-07-15%2014%3A32%3A01")]
        return []

    def _fake_reconstruct(_vault: Vault, harness: Any, addr: Address, *, tail: bool = False) -> DecodedEnvelope:
        if addr.source == "claude_code/sess-erased-lines":
            return _erased_lines_envelope(harness, addr, tmp_path / "sess-erased-lines.jsonl")
        if addr.source == "claude_code/sess-disambig-deadbeef1234":
            return _erased_lines_envelope(harness, addr, tmp_path / "sess-disambig.jsonl")
        raise VaultError("erased", str(addr))

    legacy_rows = [
        LegacySession(
            legacy_id="01ERASEDLINES0000000000000",
            harness="claude_code",
            harness_source="anthropic",
            conversation=_make_legacy_conv("claude_code::sess-erased-lines"),
            owners=("alice",),
            user_tags=(LegacyTag(name="legacy-tag", applied_at="2026-03-01T10:00:00Z"),),
        ),
        LegacySession(
            legacy_id="01ERASEDENC000000000000000",
            harness="claude_code",
            harness_source="anthropic",
            conversation=_make_legacy_conv("claude_code::sess:encoded"),
            owners=("alice",),
        ),
        LegacySession(
            legacy_id="01ERASEDAIDER0000000000000",
            harness="aider",
            harness_source="multi",
            conversation=_make_legacy_conv("aider::f8e74e127577::2025-07-15 14:32:01", harness="aider"),
            owners=("alice",),
        ),
        LegacySession(
            legacy_id="01ERASEDDISAMB000000000000",
            harness="claude_code",
            harness_source="anthropic",
            conversation=_make_legacy_conv("claude_code::sess-disambig"),
            owners=("alice",),
        ),
        LegacySession(
            legacy_id="01LIVELEGACY00000000000000",
            harness="claude_code",
            harness_source="anthropic",
            conversation=_make_legacy_conv("claude_code::sess-live-legacy"),
            owners=("alice",),
            user_tags=(LegacyTag(name="kept-tag", applied_at="2026-03-01T10:00:00Z"),),
        ),
    ]

    monkeypatch.setattr("siftd.capture.vault.list_primary_sources", _fake_list)
    monkeypatch.setattr("siftd.capture.vault.reconstruct_bundle", _fake_reconstruct)
    monkeypatch.setattr("siftd.legacy.reader.read_legacy_db", lambda _p: list(legacy_rows))

    res = rebuild_index(index_path=index_path, vault_dir=vault_dir, annotations_dir=ann_dir, legacy_db=legacy_db)
    assert res.sessions_indexed == 1
    assert res.from_vault == 0
    assert res.from_legacy == 1
    assert res.annotations_applied == 1  # only kept-tag on live legacy session

    items = list_conversations(index_path)["conversations"]
    assert [it["id"] for it in items] == [session_id(live_legacy_ref)]
    for erased_ref, leg_alias in (
        (erased_lines_ref, "01ERASEDLINES0000000000000"),
        (erased_enc_ref, "01ERASEDENC000000000000000"),
        (erased_aider_ref, "01ERASEDAIDER0000000000000"),
        (erased_disambig_ref, "01ERASEDDISAMB000000000000"),
    ):
        assert get_conversation_detail(index_path, session_id(erased_ref)) is None
        assert get_conversation_detail(index_path, leg_alias) is None


def test_partial_line_erasure_and_unerased_empty_file_still_index(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Partial-line erasure keeps the session indexed; un-erased empty files do not suppress peer copies."""
    vault_dir = tmp_path / "vault"
    Vault(vault_dir, "laptop")
    index_path = tmp_path / "index.db"
    cc, partial_bundle = _live_cc_bundle(tmp_path, "sess-partial")
    _, peer_bundle = _live_cc_bundle(tmp_path, "sess-empty-peer")

    def _fake_list(_vault: Vault, harness: Any) -> list[Address]:
        if harness.name == "claude_code":
            return [
                Address("laptop", "claude_code/sess-partial"),
                Address("laptop", "claude_code/sess-empty-peer"),
                Address("bench", "claude_code/sess-empty-peer"),
            ]
        return []

    def _fake_reconstruct(_vault: Vault, harness: Any, addr: Address, *, tail: bool = False) -> DecodedEnvelope:
        if addr.source == "claude_code/sess-partial":
            gen = Generation(
                address=addr,
                shape="lines",
                chunks=(),
                erased=((10, 40),),
                through_line=4,
                through_byte=500,
                current=True,
                input_key="part-k",
                path=None,
            )
            return DecodedEnvelope(bundle=partial_bundle, generation=gen, host_facts=HostFacts(), erased_lines=(2,))
        if addr.device == "laptop":
            # Un-erased empty file (0 bytes, no erased ranges, no erased lines)
            empty_bundle = harnesslog.Bundle(harness=harness, path=tmp_path / "sess-empty-peer.jsonl", lines=())
            gen = Generation(
                address=addr,
                shape="lines",
                chunks=(),
                erased=(),
                through_line=0,
                through_byte=0,
                current=True,
                input_key="empty-k",
                path=None,
            )
            return DecodedEnvelope(bundle=empty_bundle, generation=gen, host_facts=HostFacts(), erased_lines=())
        gen = Generation(
            address=addr,
            shape="lines",
            chunks=(),
            erased=(),
            through_line=4,
            through_byte=500,
            current=True,
            input_key="peer-k",
            path=None,
        )
        return DecodedEnvelope(bundle=peer_bundle, generation=gen, host_facts=HostFacts(), erased_lines=())

    monkeypatch.setattr("siftd.capture.vault.list_primary_sources", _fake_list)
    monkeypatch.setattr("siftd.capture.vault.reconstruct_bundle", _fake_reconstruct)

    res = rebuild_index(index_path=index_path, vault_dir=vault_dir)
    assert res.sessions_indexed == 2
    assert res.from_vault == 2

    conn = open_index_ro(index_path)
    try:
        rows = {str(r["sid"]): int(r["erased_lines"]) for r in conn.execute("SELECT sid, erased_lines FROM sessions")}
    finally:
        conn.close()
    assert rows == {"sess-partial": 1, "sess-empty-peer": 0}


def test_whole_erased_aider_source_without_facts_tz_succeeds(tmp_path: Path) -> None:
    """Whole-erased aider source (whose facts.json tz was also erased) does not crash rebuild or update."""
    vault_dir = tmp_path / "vault"
    index_path = tmp_path / "index.db"
    vault = Vault(vault_dir, "laptop")
    aider_src = tmp_path / ".aider.chat.history.md"
    aider_src.write_bytes((FIXTURES / ".aider.chat.history.md").read_bytes())

    cap = capture_source(vault, aider.HARNESS, aider_src, force=True)
    res0 = rebuild_index(index_path=index_path, vault_dir=vault_dir, build_atlas=False)
    assert res0.sessions_indexed > 0

    erase_source(vault, Address("laptop", cap.source), reason="test: erase aider", gc=True)
    with pytest.raises(VaultError):
        vault.read(Address("laptop", f"{cap.source}/facts.json"))

    res_inc = update_index(index_path=index_path, vault_dir=vault_dir, build_atlas=False)
    assert res_inc.sessions_indexed == 0
    assert res_inc.from_vault == 0
    assert list_conversations(index_path)["conversations"] == []

    res_full = rebuild_index(index_path=index_path, vault_dir=vault_dir, build_atlas=False)
    assert res_full.sessions_indexed == 0
    assert res_full.from_vault == 0
    assert list_conversations(index_path)["conversations"] == []
