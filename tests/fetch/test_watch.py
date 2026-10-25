"""Configured import watches identify archives by path and content, not repeated decoding."""

from __future__ import annotations

from types import SimpleNamespace

from siftd.api import fetch
from siftd.fetch.mirror import MirrorEntry


class _NullLock:
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None


def _provider(name, *, explode):
    return SimpleNamespace(
        NAME=name,
        KIND="snapshot",
        sniff=lambda path: path.suffix == ".zip",
        explode=explode,
    )


def test_watch_imports_each_archive_content_once_and_reimports_changes(tmp_path, monkeypatch):
    data_home = tmp_path / "data"
    imports_dir = tmp_path / "downloads"
    imports_dir.mkdir()
    archive = imports_dir / "export.zip"
    archive.write_bytes(b"archive version one")
    monkeypatch.setenv("XDG_DATA_HOME", str(data_home))

    exploded = []

    def explode(path):
        exploded.append(path.read_bytes())
        return [MirrorEntry("fixture", "conversation", "2026-10-24T15:00:00Z", "export", {})]

    provider = _provider("fixture", explode=explode)
    other = _provider("not_configured", explode=lambda _path: (_ for _ in ()).throw(AssertionError()))
    monkeypatch.setattr(fetch, "REGISTRY", {"fixture": provider, "not_configured": other})
    monkeypatch.setattr(
        fetch,
        "get_adapter_settings",
        lambda: {"fixture": {"imports": [str(imports_dir)]}},
    )
    monkeypatch.setattr(fetch, "AdapterLock", lambda _name: _NullLock())
    monkeypatch.setattr(fetch, "write_entry", lambda _entry, _kind: True)

    fetch.acquire(on_notice=lambda _message: None)
    fetch.acquire(on_notice=lambda _message: None)
    assert exploded == [b"archive version one"]

    archive.write_bytes(b"archive version two")
    fetch.acquire(on_notice=lambda _message: None)
    assert exploded == [b"archive version one", b"archive version two"]


def test_watch_import_failures_are_notices_and_do_not_mark_archive_done(tmp_path, monkeypatch):
    imports_dir = tmp_path / "downloads"
    imports_dir.mkdir()
    (imports_dir / "export.zip").write_bytes(b"broken archive")
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))

    attempts = []

    def explode(_path):
        attempts.append("explode")
        raise ValueError("synthetic malformed export")

    monkeypatch.setattr(fetch, "REGISTRY", {"fixture": _provider("fixture", explode=explode)})
    monkeypatch.setattr(
        fetch,
        "get_adapter_settings",
        lambda: {"fixture": {"imports": [str(imports_dir)]}},
    )
    monkeypatch.setattr(fetch, "AdapterLock", lambda _name: _NullLock())
    notices = []

    fetch.acquire(on_notice=notices.append)
    fetch.acquire(on_notice=notices.append)

    assert attempts == ["explode", "explode"]
    assert len(notices) == 2
    assert all("synthetic malformed export" in message for message in notices)


def test_disabled_adapter_watch_does_not_acquire_exports(tmp_path, monkeypatch):
    imports_dir = tmp_path / "downloads"
    imports_dir.mkdir()
    (imports_dir / "export.zip").write_bytes(b"synthetic archive")
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))

    attempts = []
    provider = _provider(
        "fixture",
        explode=lambda _path: attempts.append("explode") or [
            MirrorEntry("fixture", "conversation", "2026-10-24T15:00:00Z", "export", {})
        ],
    )
    monkeypatch.setattr(fetch, "REGISTRY", {"fixture": provider})
    monkeypatch.setattr(
        fetch,
        "get_adapter_settings",
        lambda: {"fixture": {"enabled": False, "imports": [str(imports_dir)]}},
    )
    monkeypatch.setattr(fetch, "AdapterLock", lambda _name: _NullLock())
    monkeypatch.setattr(fetch, "write_entry", lambda *_args: True)

    notices = []
    fetch.acquire(on_notice=notices.append)

    assert attempts == []
    assert notices == []
    assert not (tmp_path / "data/siftd/mirror").exists()


def test_pull_settings_are_inert_and_notices_do_not_expose_credentials(monkeypatch):
    monkeypatch.setattr(fetch, "REGISTRY", {"fixture": _provider("fixture", explode=lambda _path: [])})
    monkeypatch.setattr(
        fetch,
        "get_adapter_settings",
        lambda: {
            "fixture": {
                "pull": "browser:private-store",
                "pull_budget": 40,
                "pull_interval": 3600,
            }
        },
    )
    notices = []

    fetch.acquire(no_fetch=True, on_notice=notices.append)

    assert len(notices) == 1
    assert "inert" in notices[0]
    assert "no network requests were made" in notices[0]
    assert "pull_budget" in notices[0] and "pull_interval" in notices[0]
    assert "private-store" not in notices[0]


def test_explicit_file_import_receipt_is_scoped_to_file_content(tmp_path, monkeypatch):
    archive = tmp_path / "explicit.zip"
    archive.write_bytes(b"first")
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    exploded = []

    def explode(path):
        exploded.append(path.read_bytes())
        return [MirrorEntry("fixture", "conversation", "2026-10-24T15:00:00Z", "export", {})]

    monkeypatch.setattr(fetch, "REGISTRY", {"fixture": _provider("fixture", explode=explode)})
    monkeypatch.setattr(fetch, "AdapterLock", lambda _name: _NullLock())
    monkeypatch.setattr(fetch, "write_entry", lambda _entry, _kind: True)
    notices = []

    fetch.acquire(imports=[str(archive)], on_notice=notices.append)
    fetch.acquire(imports=[str(archive)], on_notice=notices.append)
    assert exploded == [b"first"]

    archive.write_bytes(b"second")
    fetch.acquire(imports=[str(archive)], on_notice=notices.append)
    assert exploded == [b"first", b"second"]
    assert notices == []
