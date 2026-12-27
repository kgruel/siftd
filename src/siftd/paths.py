"""XDG Base Directory paths for rebuilt siftd.

Durable data (never destroyed by rebuilding the index):
- ``vault_dir()``       — ``~/.local/share/siftd/vault`` (rawcask chunks + device manifests)
- ``annotations_dir()`` — ``~/.local/share/siftd/annotations`` (per-device ``<device>.jsonl``)
- ``accounts_dir()``    — ``~/.local/share/siftd/accounts`` (on a server: a folder with both for each person)
- ``vectors_dir()``     — ``~/.local/share/siftd/vectors`` (ftsvec CAS VectorStore)
- ``legacy_db_path()``  — ``~/.local/share/siftd/siftd.db`` (the database of siftd 0.17, only read, until
  ``siftd db import`` has taken in what nothing else has)
- ``legacy_vectors_path()`` — ``~/.local/share/siftd/embeddings.db`` (that release's vectors, read-only)

Disposable derived index (safe to delete and rebuild at any time):
- ``index_db_path()``   — ``~/.local/share/siftd/index.db`` (SQLite catalog + ftsvec + platmap)

Each of these lies where the config file says, or else in the data directory. The functions take which config file that
is: the one a command was given (``--config``), or without one :func:`config_file`. What the one given does not say is
not looked up in the other.

``local_tz()`` is here because logs in local time (Aider's) must read the same in capture and in peek.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import tempfile
import tomllib
from datetime import datetime, tzinfo
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from siftd.ids import account_folder, account_of_folder

APP_NAME = "siftd"


def _xdg(env_var: str, default: str) -> Path:
    return Path(os.environ.get(env_var, default)).expanduser()


def data_dir() -> Path:
    """Return the data directory (``~/.local/share/siftd``)."""
    return _xdg("XDG_DATA_HOME", "~/.local/share") / APP_NAME


def config_dir() -> Path:
    """Return the config directory (``~/.config/siftd``)."""
    return _xdg("XDG_CONFIG_HOME", "~/.config") / APP_NAME


def cache_dir() -> Path:
    """Return the cache directory (``~/.cache/siftd``)."""
    return _xdg("XDG_CACHE_HOME", "~/.cache") / APP_NAME


def state_dir() -> Path:
    """Return the state directory (``~/.local/state/siftd``)."""
    return _xdg("XDG_STATE_HOME", "~/.local/state") / APP_NAME


def log_file() -> Path:
    """Return ``~/.local/state/siftd/siftd.log``, which says what siftd did (:mod:`siftd.surface.journal`)."""
    return state_dir() / "siftd.log"


def config_file() -> Path:
    """Return ``~/.config/siftd/config.toml``."""
    return config_dir() / "config.toml"


def pricing_override_file() -> Path:
    """Return ``~/.config/siftd/pricing.toml`` (optional user pricing override)."""
    return config_dir() / "pricing.toml"


def fastembed_cache_dir() -> Path:
    """Return fastembed model cache directory."""
    env = os.environ.get("FASTEMBED_CACHE_PATH")
    return Path(env).expanduser() if env else cache_dir() / "fastembed"


def credentials_dir() -> Path:
    """Return OAuth credentials directory (``~/.local/state/siftd/credentials``)."""
    return state_dir() / "credentials"


def credential_file(key: str) -> Path:
    """Where the sign-in to an issuer is stored: ``key`` is its URL, with the client's name where that says more."""
    return credentials_dir() / f"{hashlib.sha256(key.encode()).hexdigest()[:12]}.json"


def _config_path_override(config: Path | None, section: str, key: str) -> Path | None:
    """The path that the config file says. One that cannot be read raises: what it says instead of the default place
    may be where somebody's archive is."""
    cfg = config or config_file()
    if not cfg.exists():
        return None
    table = tomllib.loads(cfg.read_text(encoding="utf-8")).get(section)
    if isinstance(table, dict):
        val = table.get(key)
        if isinstance(val, str) and val.strip():
            return Path(val.strip()).expanduser()
    return None


def vault_dir(config: Path | None = None) -> Path:
    """Return the durable rawcask root (``~/.local/share/siftd/vault``)."""
    return _config_path_override(config, "vault", "path") or (data_dir() / "vault")


def annotations_dir(config: Path | None = None) -> Path:
    """Return the durable per-device annotations directory (``~/.local/share/siftd/annotations``)."""
    return _config_path_override(config, "annotations", "path") or (data_dir() / "annotations")


def accounts_dir(config: Path | None = None) -> Path:
    """Return the folder of accounts on a server that several people push to (``~/.local/share/siftd/accounts``).

    A personal machine has none.
    """
    return _config_path_override(config, "accounts", "path") or (data_dir() / "accounts")


def account_dirs(accounts: Path, account: str) -> tuple[Path, Path]:
    """The vault and the annotations of ``account`` under ``accounts``, whether or not they are there yet.
    ``ValueError`` for a name no folder can have (:func:`siftd.ids.account_folder`)."""
    folder = accounts / account_folder(account)
    return folder / "vault", folder / "annotations"


def is_there(path: Path) -> bool:
    """Whether there is anything at ``path``. Where nobody can look, that is not known, and an ``OSError``: for
    ``Path.exists`` and the like, and for a glob, nothing is there then."""
    try:
        path.stat()
    except (FileNotFoundError, NotADirectoryError):
        return False
    return True


def has_anything(folder: Path) -> bool:
    """Whether anything is in ``folder``. Raises ``OSError`` where nobody can look."""
    return is_there(folder) and any(folder.iterdir())


def list_accounts(accounts: Path) -> tuple[list[str], list[Path]]:
    """The accounts that have a folder under ``accounts``, and the folders there that are no account's. Raises
    ``OSError`` where they cannot be listed."""
    folders: list[Path] = []
    with contextlib.suppress(FileNotFoundError), os.scandir(accounts) as there:
        folders = sorted(accounts / entry.name for entry in there if entry.is_dir())
    named = {folder: account_of_folder(folder.name) for folder in folders}
    return sorted(a for a in named.values() if a is not None), [f for f, a in named.items() if a is None]


def vectors_dir(config: Path | None = None) -> Path:
    """Return the durable ftsvec VectorStore directory (``~/.local/share/siftd/vectors``)."""
    return _config_path_override(config, "vectors", "path") or (data_dir() / "vectors")


def index_db_path(config: Path | None = None) -> Path:
    """Return the disposable SQLite index path (``~/.local/share/siftd/index.db``)."""
    return _config_path_override(config, "index", "path") or (data_dir() / "index.db")


def survey_lock_path(db: Path) -> Path:
    """What a process holds while it surveys the atlas of the index ``db``, which the index itself is not held for."""
    return db.with_name(f"{db.name}.survey.lock")


def index_lock_path(db: Path) -> Path:
    """Return the lock file serializing index swaps and live annotation index updates."""
    return db.with_name(f"{db.name}.lock")


def legacy_db_path(config: Path | None = None) -> Path:
    """Return the read-only legacy v16 database path (``~/.local/share/siftd/siftd.db``)."""
    said = _config_path_override(config, "legacy", "path") or _config_path_override(config, "db", "path")
    return said or (data_dir() / "siftd.db")


def legacy_vectors_path(legacy_db: Path, config: Path | None = None) -> Path:
    """Return the ``embeddings.db`` that belongs to the old archive ``legacy_db``: the file beside it.

    For siftd's own archive (:func:`legacy_db_path`) the old release's rule comes first: ``[embed] db_path`` when it is
    set, and the data directory when ``siftd.db`` was moved away from it by ``[db] path``.
    """
    beside = legacy_db.with_name("embeddings.db")
    if legacy_db != legacy_db_path(config):
        return beside
    if configured := _config_path_override(config, "embed", "db_path"):
        return configured
    return beside if beside.is_file() else data_dir() / "embeddings.db"


def atomic_write_secure(
    path: Path,
    content: str | bytes,
    *,
    file_mode: int = 0o600,
    dir_mode: int = 0o700,
) -> None:
    """Atomically write ``content`` to ``path`` with restrictive permissions."""
    data = content.encode("utf-8") if isinstance(content, str) else content
    parent = path.parent
    parent.mkdir(parents=True, exist_ok=True)
    parent.chmod(dir_mode)
    fd, tmp = tempfile.mkstemp(dir=parent, suffix=".tmp")
    try:
        os.write(fd, data)
        os.fsync(fd)
        os.fchmod(fd, file_mode)
    finally:
        os.close(fd)
    try:
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def local_tz() -> tzinfo:
    """This machine's time zone by name, so that a wall time from another season keeps its own offset."""
    if tz_env := os.environ.get("TZ", "").strip().lstrip(":"):
        with contextlib.suppress(ZoneInfoNotFoundError, ValueError, KeyError):
            return ZoneInfo(tz_env)
    with contextlib.suppress(OSError, ZoneInfoNotFoundError, ValueError, KeyError):
        resolved = str(Path("/etc/localtime").resolve())
        if "/zoneinfo/" in resolved:
            return ZoneInfo(resolved.split("/zoneinfo/", 1)[1])
    local = datetime.now().astimezone().tzinfo
    assert local is not None
    return local
