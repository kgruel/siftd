"""What makes the vectors for search by meaning, as ``[embed]`` in config.toml says: ``fastembed`` on this machine, or
a server that speaks OpenAI's ``POST /embeddings`` (``data/embed_presets.toml``), each an :class:`ftsvec.Embedder`.

:class:`Making` is how a run has the vectors made that its index lacks.
"""

from __future__ import annotations

import contextlib
import email.utils
import fcntl
import functools
import importlib.resources
import ipaddress
import itertools
import json
import os
import threading
import time
import tomllib
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import httpx
from ftsvec import Embedder, EmbedderUnavailable, Role, VectorStore
from ftsvec.keys import chunk_key

from siftd.config import SecretError, load_config, printed_by, referred
from siftd.keys import as_address, as_count
from siftd.paths import fastembed_cache_dir
from siftd.progress import Step, nobody

if TYPE_CHECKING:
    import numpy as np

DEFAULT_FASTEMBED_MODEL = "BAAI/bge-small-en-v1.5"

#: How a person sets up search by meaning, for whoever finds that it is not.
HOW_TO_SET_UP = (
    "`siftd config set embed.backend ollama` with embed.model, or a provider that is sent the texts (voyage, openai, "
    "gemini, jina, mistral) with embed.api_key, or `siftd install embed-local` and `siftd config set embed.backend "
    "fastembed`; then `siftd ingest`"
)

_EXTRA_MISSING_MSG = "embed.backend 'fastembed' requires the 'embed-local' extra; 'siftd install embed-local' adds it"


class EmbedderConfigError(ValueError):
    """Invalid or incomplete ``[embed]`` configuration."""


class EmbedderExtraMissingError(EmbedderConfigError):
    """Configured embedder backend requires optional ``[embed-local]`` dependencies."""


@dataclass(frozen=True)
class EmbedderSettings:
    """Normalized ``[embed]`` settings loaded from ``config.toml``."""

    backend: str = ""
    model: str = ""
    api_key: str = field(default="", repr=False)  # or where it is: env:NAME, file:PATH
    api_key_command: str = ""
    model_path: str = ""
    dimensions: int | None = None
    base_url: str = ""
    document_prefix: str = ""
    query_prefix: str = ""


def _silence_fastembed_logging() -> None:
    try:
        from loguru import logger as loguru_logger
    except Exception:
        return
    try:
        loguru_logger.disable("fastembed")
    except Exception:
        pass


def _import_text_embedding() -> Any:
    try:
        from fastembed import TextEmbedding
    except ImportError as exc:
        raise EmbedderExtraMissingError(_EXTRA_MISSING_MSG) from exc
    return TextEmbedding


class FastEmbedder:
    """Lazy ``fastembed`` ONNX adapter implementing :class:`ftsvec.Embedder`."""

    identity: str

    def __init__(
        self,
        model: str = DEFAULT_FASTEMBED_MODEL,
        *,
        cache_dir: Path | None = None,
        model_path: Path | None = None,
        allow_download: bool = False,
    ) -> None:
        self.model = model.strip() or DEFAULT_FASTEMBED_MODEL
        self.cache_dir = Path(cache_dir).expanduser() if cache_dir is not None else fastembed_cache_dir()
        #: Where the files of the model are already. It is no part of the identity: it is the same model.
        self.model_path = Path(model_path).expanduser() if model_path is not None else None
        self.allow_download = allow_download
        self.identity = f"fastembed:{self.model}"
        self._client: Any | None = None
        self._lock = threading.Lock()

    @classmethod
    def from_settings(cls, settings: EmbedderSettings, allow_download: bool = False) -> FastEmbedder:
        """Construct a :class:`FastEmbedder` after verifying ``fastembed`` can be imported."""
        _silence_fastembed_logging()
        _import_text_embedding()
        path = Path(settings.model_path) if settings.model_path else None
        return cls(model=settings.model or DEFAULT_FASTEMBED_MODEL, model_path=path, allow_download=allow_download)

    def _load(self) -> Any:
        if self._client is not None:
            return self._client
        _silence_fastembed_logging()
        text_embedding_cls = _import_text_embedding()
        with self._lock:
            if self._client is not None:
                return self._client
            if self.model_path is not None and not self.model_path.is_dir():
                raise EmbedderConfigError("embed.model_path is no folder that is there")
            there = {"specific_model_path": str(self.model_path)} if self.model_path is not None else {}
            try:
                if self.allow_download and not there:
                    self.cache_dir.mkdir(parents=True, exist_ok=True)
                client = text_embedding_cls(
                    model_name=self.model,
                    cache_dir=str(self.cache_dir),
                    local_files_only=not self.allow_download,
                    **there,
                )
            except (EmbedderUnavailable, EmbedderExtraMissingError):
                raise
            except Exception as exc:
                if there:
                    raise EmbedderUnavailable("embed.model_path has no files that fastembed can use") from exc
                if not self.allow_download:
                    raise EmbedderUnavailable(
                        "embedding model is unavailable; local weights may not be cached, run 'siftd rebuild'"
                    ) from exc
                raise EmbedderUnavailable("failed to load or download embedding model") from exc
            self._client = client
            return client

    def embed(self, texts: Sequence[str], role: Role = "document") -> np.ndarray:
        """Embed ``texts`` as a contiguous 2-D float32 array for ``role`` (``document`` or ``query``)."""
        if role not in ("document", "query"):
            raise ValueError(f"unsupported embed role: {role!r}; expected 'document' or 'query'")
        items = list(texts)
        if not items:
            import numpy as np

            return np.empty((0, 0), dtype=np.float32)

        client = self._load()
        import numpy as np

        raw_rows = list(client.query_embed(items) if role == "query" else client.passage_embed(items))
        if not raw_rows:
            return np.empty((0, 0), dtype=np.float32)
        rows = [np.asarray(row, dtype=np.float32) for row in raw_rows]
        return np.ascontiguousarray(np.stack(rows, axis=0), dtype=np.float32)


class TextRefused(EmbedderUnavailable):
    """Whoever makes the vectors takes other texts, and not this one, however short it is cut."""


class _Refused(Exception):
    """A request was turned down, for what is in it or for how siftd is set up."""

    def __init__(self, status: int) -> None:
        super().__init__(status)
        self.status = status


@dataclass(frozen=True)
class Preset:
    """What ``data/embed_presets.toml`` says of one that can make the vectors; its head says what each means."""

    base_url: str = ""
    model: str = ""
    dimensions: int | None = None
    dimensions_field: str = "dimensions"
    document: Mapping[str, str] = field(default_factory=dict)
    query: Mapping[str, str] = field(default_factory=dict)
    prefixes: bool = False
    batch: int = 64
    needs_key: bool = False


@functools.cache
def presets() -> Mapping[str, Preset]:
    """Everybody that can make the vectors by OpenAI's ``POST /embeddings``, by the name ``embed.backend`` has."""
    said = importlib.resources.files("siftd").joinpath("data/embed_presets.toml").read_text(encoding="utf-8")
    return {name: Preset(**table) for name, table in tomllib.loads(said).items()}


WAITS = (1.0, 4.0, 16.0)  #: seconds before each further try, where nobody says how many
_MOST_TO_WAIT = 60.0  # when somebody says it; the next run goes on, so none waits for long
_TIMEOUTS = {"document": httpx.Timeout(120.0, connect=10.0), "query": httpx.Timeout(30.0, connect=5.0)}
_REST = 30.0  # seconds in which nobody is asked again after all tries failed: each search would wait for as many
_NOT_NOW = frozenset({402, 408, 425, 429, 502, 503, 504, 529})
_SHORTEST = 64  # characters, to which a text that is refused is cut before it is given up
_A_NUMBER = 48  # bytes at most of one number in an answer, with what stands around it, also where each has a line
_LONGEST = 8192  # numbers in a vector, where nobody knows how many yet


def _nothing() -> None:
    """For whoever has nothing to look at before a request."""


class RemoteEmbedder:
    """Vectors from a server that speaks OpenAI's ``POST /embeddings``: a provider's, or one of one's own.

    Nothing it says quotes a text, the key, or what the server answered, which may quote either. What only waiting
    mends is an :class:`ftsvec.EmbedderUnavailable`, and what a person has to mend an :class:`EmbedderConfigError` that
    names the setting. The key is looked up when the first request is made, and anew after it was turned down.
    """

    def __init__(self, backend: str, preset: Preset, settings: EmbedderSettings) -> None:
        self._preset, self._settings = preset, settings
        self.address = _address(settings.base_url or preset.base_url, backend)
        host = urlsplit(self.address).hostname or ""
        #: Whether what is sent can be read on the way.
        self.in_clear = self.address.startswith("http://")
        if self.in_clear and (settings.api_key or settings.api_key_command) and not _is_near(host):
            raise EmbedderConfigError(
                f"embed.base_url goes to {host} over http://, where everybody on the way can read the key: write "
                "https:// there, or take embed.api_key out"
            )
        self.model = settings.model or preset.model
        if not self.model:
            raise EmbedderConfigError(f"embed.backend {backend!r} needs embed.model, the model that makes the vectors")
        if preset.needs_key and not (settings.api_key or settings.api_key_command):
            raise EmbedderConfigError(
                f"embed.backend {backend!r} needs embed.api_key: the key itself, env:NAME or file:PATH"
            )
        usual = preset.dimensions if self.model == preset.model else None
        self._dimensions = settings.dimensions or usual  # None until the first answer has shown it
        self._asks = {"model": self.model}  # what every request says, besides its role and its texts
        if self._dimensions != usual:
            self._asks[preset.dimensions_field] = self._dimensions
        self._prefix = {"document": "", "query": ""}
        if preset.prefixes:
            self._prefix = {"document": settings.document_prefix, "query": settings.query_prefix}
        self.batch = preset.batch
        # Whatever a request for documents says goes into it, and nothing else: that is what makes their vectors.
        asks = {**self._asks, **preset.document, "document_prefix": self._prefix["document"]}
        self.identity = f"{self.address} {json.dumps({k: v for k, v in asks.items() if v}, sort_keys=True)}"
        #: What siftd 0.17 noted down of who made its vectors. It has less in it than the identity.
        self.in_0_17 = f"remote:{backend}:{self.model}"
        self.name = f"{self.model} at {host}"
        #: Where the texts go, or None where that is this machine.
        self.sends_to = None if _is_this_machine(host) else host
        self._key: str | None = None
        self._rests_until, self._trouble = 0.0, ""

    @functools.cached_property
    def _client(self) -> httpx.Client:
        # On this machine nobody stands between, whatever proxy the environment names for the rest.
        return httpx.Client(trust_env=self.sends_to is not None)

    @classmethod
    def from_settings(cls, settings: EmbedderSettings, _allow_download: bool = False) -> RemoteEmbedder:
        return cls(settings.backend, presets()[settings.backend], settings)

    def embed(self, texts: Sequence[str], role: Role = "document") -> np.ndarray:
        """A row for each of ``texts``; :class:`TextRefused` where there is one that gets none."""
        import numpy as np

        if role not in ("document", "query"):
            raise ValueError(f"unsupported embed role: {role!r}; expected 'document' or 'query'")
        rows = [vectors for _, vectors in self.pieces(texts, role)] or [np.empty((0, 0), dtype=np.float32)]
        if sum(map(len, rows)) != len(texts):
            raise TextRefused(f"{self.name} takes no such text")
        return np.concatenate(rows)

    def pieces(
        self, texts: Sequence[str], role: Role = "document", look: Callable[[], None] = _nothing
    ) -> Iterator[tuple[list[str], np.ndarray]]:
        """``texts`` with their vectors, an answer at a time and in order, so that each can be kept as it comes in.
        ``look`` is called before each request that has any of them, also when it is made again, and may raise.

        A request that is refused is made again in halves, and a text that is refused by itself is cut in half, for
        none says beforehand how long a text its model takes. One that is in no piece gets no vector."""
        framed = [(text, self._prefix[role] + text) for text in texts]
        waiting = [list(part) for part in itertools.batched(framed, self.batch)][::-1]
        while waiting:
            part = waiting.pop()
            try:
                vectors = self._vectors([sent for _, sent in part], role, look)
            except _Refused as refused:
                self._require_a_word_is_taken(role, refused.status)
                text, sent = part[0]
                if (half := len(part) // 2) > 0:
                    waiting += [part[half:], part[:half]]
                elif len(sent) > _SHORTEST:
                    waiting.append([(text, sent[: len(sent) // 2])])
                continue
            whole = _usable(vectors)
            if not whole.all():
                self._require_a_word_is_taken(role, 200)
            if whole.any():
                yield [text for (text, _), ok in zip(part, whole, strict=True) if ok], vectors[whole]

    def _require_a_word_is_taken(self, role: Role, status: int) -> None:
        """Find out whose fault it is that a text got no vector: if a single word gets none either, it is not the
        text's, and no other text needs to be tried."""
        try:
            if _usable(self._vectors(["word"], role)).all():
                return
        except _Refused as refused:
            if refused.status < 500:
                raise self._set_up_wrong(refused.status) from None
            status = refused.status
        raise self._gives_up(f"has an error of its own (HTTP {status})" if status >= 500 else "gives empty vectors")

    def _set_up_wrong(self, status: int) -> EmbedderConfigError:
        settings = "embed.model, embed.base_url and embed.dimensions"
        pull = f"; `ollama pull {self.model}` gets a model" if self._settings.backend == "ollama" else ""
        return EmbedderConfigError(f"{self.name} refuses what siftd asks (HTTP {status}): see {settings}{pull}")

    def _gives_up(self, trouble: str) -> EmbedderUnavailable:
        self._rests_until, self._trouble = time.monotonic() + _REST, f"{self.name} {trouble}"
        return EmbedderUnavailable(self._trouble)

    def _vectors(self, sent: list[str], role: Role, look: Callable[[], None] = _nothing) -> np.ndarray:
        """The rows of one answer, each as it came, or _Refused."""
        import numpy as np

        said = {"document": self._preset.document, "query": self._preset.query}[role]
        body = json.dumps({**self._asks, **said, "input": sent}).encode()
        most = (1 << 16) + len(sent) * _A_NUMBER * (self._dimensions or _LONGEST)
        raw = self._answer(body, role, most, look)
        # A thing that is opened or parted off takes up to 200 times its bytes in memory. A row opens two and has its
        # numbers; the rest is for what else is said.
        opened, parted = raw.count(b"{") + raw.count(b"["), raw.count(b",")
        if opened > 64 + 8 * len(sent) or parted > _LONGEST + len(sent) * (8 + (self._dimensions or _LONGEST)):
            raise self._gives_up("answers with far more than the vectors it was asked for")
        try:
            rows = json.loads(raw)["data"]
            order = [nr if row.get("index") is None else row["index"] for nr, row in enumerate(rows)]
            rows = [row["embedding"] for _, row in sorted(zip(order, rows, strict=True), key=lambda pair: pair[0])]
            with np.errstate(over="ignore"):
                vectors = np.array(rows, dtype=np.float32)
        except (ValueError, TypeError, LookupError, AttributeError, OverflowError, RecursionError):
            raise self._gives_up("answers with what is no list of vectors") from None
        if len(rows) != len(sent) or sorted(order) != list(range(len(sent))):
            raise self._gives_up(f"answers with {len(rows)} vectors for {len(sent)} texts, or not one for each")
        if vectors.ndim != 2 or not vectors.shape[1]:
            raise self._gives_up("answers with what is no list of vectors")
        if self._dimensions not in (None, vectors.shape[1]):
            raise EmbedderConfigError(
                f"{self.name} gives vectors of {vectors.shape[1]} numbers and not of {self._dimensions}: "
                "see embed.dimensions"
            )
        self._dimensions = vectors.shape[1]
        return vectors

    def _answer(self, body: bytes, role: Role, most: int, look: Callable[[], None]) -> bytes:
        """What comes back for ``body``, tried again a little where another time may do. Raises _Refused where not."""
        if time.monotonic() < self._rests_until:
            raise EmbedderUnavailable(self._trouble)
        waits, longest = (WAITS, _MOST_TO_WAIT) if role == "document" else (WAITS[:1], WAITS[0])
        tripped = False
        for wait in (*waits, None):
            after = None
            try:
                status, after, raw = self._send(body, role, most, look)
            except httpx.TransportError as exc:
                trouble = f"does not answer ({type(exc).__name__})"  # and no more: its message may quote what was sent
            else:
                if status == 200:
                    return raw
                if status in (401, 403):
                    raise self._key_wrong(status)
                if status not in (*_NOT_NOW, 500) or (status == 500 and tripped):
                    raise _Refused(status)
                tripped = status == 500  # a second time, and it may be the text that it trips over
                trouble = f"{'wants to be paid, or asked less' if status in (402, 429) else 'fails'} (HTTP {status})"
            if wait is None or (after or 0) > longest:
                break
            time.sleep(wait if after is None else after)
        raise self._gives_up(trouble)

    def _key_wrong(self, status: int) -> EmbedderConfigError:
        self._key = None
        has_one = self._settings.api_key or self._settings.api_key_command
        why = "does not take the key: see embed.api_key" if has_one else "wants a key: set embed.api_key"
        return EmbedderConfigError(f"{self.name} {why} (HTTP {status})")

    def _send(self, body: bytes, role: Role, most: int, look: Callable[[], None]) -> tuple[int, float | None, bytes]:
        """One request: how it was answered, after how many seconds to come again, and the answer if it is one."""
        headers = {"Content-Type": "application/json", "Accept-Encoding": "identity"}
        if key := self._key_to_show():
            headers["Authorization"] = f"Bearer {key}"
        url, timeout = f"{self.address}/embeddings", _TIMEOUTS[role]
        look()  # as late as can be: a command that prints the key may have asked somebody first
        with self._client.stream("POST", url, content=body, headers=headers, timeout=timeout) as answer:
            if answer.status_code != 200:
                return answer.status_code, _seconds(answer.headers.get("Retry-After")), b""
            if answer.headers.get("Content-Encoding", "identity") != "identity":
                raise self._gives_up("answers packed, which siftd did not ask for")
            raw, until = bytearray(), time.monotonic() + 2 * (timeout.read or 0)
            for piece in answer.iter_bytes():
                raw += piece
                if len(raw) > most:  # nobody is trusted with this machine's memory
                    raise self._gives_up("answers with far more than the vectors it was asked for")
                if time.monotonic() > until:
                    raise self._gives_up("takes too long to answer")
            return 200, None, bytes(raw)

    def _key_to_show(self) -> str:
        if self._key is None:
            settings = self._settings
            try:
                if settings.api_key_command:
                    key = printed_by(settings.api_key_command, key="embed.api_key_command")
                else:
                    key = referred(settings.api_key, what="embed.api_key")
            except SecretError as exc:
                raise EmbedderConfigError(str(exc)) from None
            key = key.strip()
            if not key.isascii() or not key.isprintable() or " " in key:
                raise EmbedderConfigError("embed.api_key has a space, a line break or a sign in it that no key has")
            self._key = key
        return self._key


def _address(raw: str, backend: str) -> str:
    """``raw`` as siftd goes by it, so that one place has one name. No message has it: people put keys in addresses."""
    if not raw:
        raise EmbedderConfigError(f"embed.backend {backend!r} needs embed.base_url, the address up to /embeddings")
    try:
        parts = urlsplit(as_address(raw.strip()))
        port = f":{parts.port}" if parts.port not in (None, {"http": 80, "https": 443}[parts.scheme]) else ""
        httpx.URL(raw.strip())
    except (ValueError, httpx.InvalidURL):
        raise EmbedderConfigError("embed.base_url is no address, such as http://localhost:11434/v1") from None
    if parts.username or parts.password or parts.query or parts.fragment or any(map(str.isspace, raw.strip())):
        raise EmbedderConfigError(
            "embed.base_url is only an address up to /embeddings, with no name, key or question in it; the key goes "
            "into embed.api_key"
        )
    host = parts.hostname or ""
    return f"{parts.scheme}://{f'[{host}]' if ':' in host else host}{port}{parts.path.rstrip('/')}"


def _is_this_machine(host: str) -> bool:
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _is_near(host: str) -> bool:
    """Whether ``host``, as it is written, is this machine or one that nobody reaches over the internet. No name is
    looked up for that: whoever answers could say what suits them."""
    if _is_this_machine(host) or "." not in host.rstrip(".") and ":" not in host:
        return True
    if host.rstrip(".").endswith((".lan", ".local", ".home.arpa", ".internal")):
        return True
    try:
        return not ipaddress.ip_address(host).is_global  # Tailscale's too, which are nobody's private ones
    except ValueError:
        return False


def _seconds(said: str | None) -> float | None:
    """What a Retry-After asks for: a number of seconds, or a time."""
    if said is None:
        return None
    if said.strip().isdecimal():
        return float(said)
    with contextlib.suppress(ValueError, TypeError, OverflowError):
        return max(0.0, email.utils.parsedate_to_datetime(said).timestamp() - time.time())
    return None


def _usable(vectors: np.ndarray) -> np.ndarray:
    """Which rows have a direction: neither zero, nor with what is no number, nor too large for one."""
    import numpy as np

    with np.errstate(over="ignore", invalid="ignore"):
        norms = np.linalg.norm(vectors, axis=1)
    return np.isfinite(vectors).all(axis=1) & np.isfinite(norms) & (norms > 0)


EMBEDDER_BACKENDS: dict[str, Callable[[EmbedderSettings, bool], Embedder]] = {
    "fastembed": FastEmbedder.from_settings,
    **dict.fromkeys(presets(), RemoteEmbedder.from_settings),
}


def goes_to(embedder: Embedder | None, vectors_dir: Path) -> str | None:
    """What to say before texts are sent to somebody for the first time; None where nobody is sent any, or was sent
    some before, for then there are vectors in ``vectors_dir``."""
    return sent_to(embedder) if embedder and not VectorStore(vectors_dir, embedder).dir.exists() else None


def sent_to(embedder: Embedder | None, *, texts: bool = True) -> str | None:
    """What goes to whom, with the ``texts`` of conversations or only what is searched for; None where nothing does."""
    if not isinstance(embedder, RemoteEmbedder) or embedder.sends_to is None:
        return None
    what = (
        "the text of every conversation, now and as it comes in, and what is searched for"
        if texts
        else ("what is searched for")
    )
    clear = ", over http://, where everybody on the way can read it" if embedder.in_clear else ""
    off = "`siftd config set embed.backend off` ends that"
    return f"Search by meaning sends {what} to {embedder.sends_to}{clear}; {off}"


class ErasedMeanwhile(Exception):
    """Something was erased since the texts in hand were read, and it may be among them."""


class Making:
    """The vectors that one run has made for its index, and what came in between.

    Each answer is in the store before the next is asked for, so a run that is cut off has lost none but the one on its
    way. The first trouble ends the making, not the run: ``why`` says what it was, nothing is asked for after it, and
    the next run goes on from there. A text that is ``refused`` is remembered by its key, and not asked for again.
    How far it is goes by what it was told to :meth:`expect`.

    An archive takes hours, and meanwhile what was read is to be there to list and to search by words. So a run makes
    them for so many seconds at most before its index stands (``LONG``), and then for as many at a time as are between
    one time that it gives them to the index and the next (``PORTION``): :meth:`begin`. A few new texts take neither.
    While another run has a request on its way, a portion waits for its turn. Before the index stands nothing is made
    then, as somebody may wait who has only erased something: the texts are left to the other run, or to a portion.

    Once somebody was told that a text is erased, no request has it that begins after that, and the store has no vector
    of it. What is ``told`` to be erased says whether the texts in hand are as they were read (:meth:`read_anew`): it is
    looked at before each request, and again when the answer is stored, then with the index ``held``, as whoever does
    away with what was erased holds it (:func:`siftd.index.rebuild.forgets_what_was_erased`). So either that comes
    after, and finds the vector; or it came before, and the answer is dropped. After an erasure nothing more is made
    until the texts are read anew. Where nobody can say what was erased, any text may be, and that is trouble too."""

    LONG, PORTION = 60.0, 300.0

    def __init__(
        self,
        store: VectorStore,
        *,
        refused: Collection[bytes] = (),
        told: Callable[[], object] = str,
        held: Callable[[], contextlib.AbstractContextManager[None]] = contextlib.nullcontext,
        step: Step = nobody,
    ) -> None:
        self.store, self.made, self.taken = store, 0, 0
        self._step, self._expected = step, 0
        self._until, self._in_turn, self._asked, self._rests = float("inf"), True, False, False
        self._told, self._held = told, held
        self.why: str | None = None
        self.read_anew()
        #: How the last portion began: how many were made, what was told to be erased, and what the index had none of.
        self.stood: tuple[int, object, Sequence[int] | None] | None = None
        self.old_vectors_note: str | None = None
        self.looked_at_old = False  # which takes a while, and is done once
        self.refused, self.newly_refused = set(refused), 0

    def lacking(self, texts: Iterable[str]) -> list[str]:
        return [text for text in self.store.missing(texts) if chunk_key(text) not in self.refused]

    def expect(self, texts: Iterable[Iterable[str]]) -> None:
        """Count those of ``texts``, given some at a time, that the store lacks: they are to be made next. Fewer than
        were to be made anyway say nothing new."""
        self._expected = max(self._expected, self.made + sum(len(self.lacking(some)) for some in texts))

    def read_anew(self) -> None:
        """To be called before the texts are read, from where nothing is that was told to be erased by now."""
        self.as_of, self.erased = self._told_by_now(), False

    def _told_by_now(self) -> object:
        try:
            return self._told()
        except OSError as exc:
            self.why = f"what was erased cannot be read ({exc.filename}: {exc.strerror}), and may be among the texts"
            return None

    def begin(self, seconds: float, *, in_turn: bool = False) -> None:
        """Make vectors for so long from now on, and once at least, unless another run is at it: only ``in_turn`` does
        this one wait for that."""
        self._until, self._in_turn, self._asked = time.monotonic() + seconds, in_turn, False

    @contextlib.contextmanager
    def at_rest(self) -> Iterator[None]:
        """Make none for as long as this lasts: for who holds the index, which others would wait for."""
        self._rests = True
        try:
            yield
        finally:
            self._rests = False

    @property
    def over(self) -> bool:
        """Whether none is made any more now: the time is up, something was erased, or there was trouble."""
        if self._rests or self.erased or self.why is not None:
            return True
        return self._asked and time.monotonic() >= self._until

    def make(self, texts: Iterable[str]) -> None:
        """Have those of ``texts`` made that the store lacks, until it is :attr:`over`."""
        for some in itertools.batched(self.lacking(texts), getattr(self.store.embedder, "batch", 64)):
            if self.over:
                return
            self._step("making vectors", self.made, self._expected)
            with self._alone() as alone:
                if not alone:
                    return
                asked = self.lacking(some)  # another run may have had them made since
                self._asked |= bool(asked)
                got: set[str] = set()
                try:
                    for texts_got, vectors in self.in_pieces(asked):
                        self.keep(texts_got, vectors)
                        got.update(texts_got)
                except ErasedMeanwhile:
                    return
                except (EmbedderUnavailable, EmbedderConfigError) as exc:
                    self.why = str(exc)
                    return
            left_out = {chunk_key(text) for text in asked if text not in got}
            self.newly_refused += len(left_out)
            self.refused |= left_out

    def in_pieces(self, texts: Sequence[str]) -> Iterator[tuple[list[str], np.ndarray]]:
        """``texts`` with their vectors, some at a time. One that is in no piece was refused."""
        embedder = self.store.embedder
        if isinstance(embedder, RemoteEmbedder):
            yield from embedder.pieces(texts, look=self._look)
            return
        for part in itertools.batched(texts, 64):
            self._look()
            yield list(part), embedder.embed(part, "document")

    def _look(self) -> None:
        told = None if self.erased else self._told_by_now()
        if told is None or told != self.as_of:
            self.erased = True
            raise ErasedMeanwhile

    def add(self, texts: Sequence[str], vectors: np.ndarray) -> int:
        """Store ``vectors`` of ``texts``, unless something was erased since they were read. How many are new."""
        with self._held():
            self._look()
            return self.store.add(texts, vectors)

    def keep(self, texts: Sequence[str], vectors: np.ndarray) -> None:
        """Store what was made for ``texts``."""
        try:
            self.made += self.add(texts, vectors)
        except ValueError as exc:  # another length than the store's: the model behind the name is another one now
            raise EmbedderConfigError(f"the vectors do not go with those made before: {exc}") from None

    @contextlib.contextmanager
    def _alone(self) -> Iterator[bool]:
        """Two runs at once take turns, a request each, so that neither has made what the other had. Whether it is this
        one's turn."""
        self.store.dir.parent.mkdir(parents=True, exist_ok=True)
        held = os.open(self.store.dir.with_suffix(".lock"), os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
        alone = True
        try:
            try:
                fcntl.flock(held, fcntl.LOCK_EX if self._in_turn else fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                alone = False
            except OSError:  # a file system without locks
                pass
            yield alone
        finally:
            os.close(held)


def _read_optional_str(table: dict[str, Any], key: str) -> str:
    val = table.get(key)
    if val is None:
        return ""
    if not isinstance(val, str):
        raise EmbedderConfigError(f"invalid embed.{key} configuration: expected string, got {type(val).__name__}")
    return val


def _read_embedder_settings(config_path: Path | None = None) -> EmbedderSettings:
    try:
        doc = load_config(config_path)
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise EmbedderConfigError("invalid configuration file: could not parse TOML") from exc
    except OSError as exc:
        raise EmbedderConfigError("could not read configuration file") from exc

    raw_embed = doc.get("embed")
    if raw_embed is None:
        return EmbedderSettings()
    if not isinstance(raw_embed, dict):
        raise EmbedderConfigError("invalid [embed] configuration: expected a table")

    said = {
        key: _read_optional_str(raw_embed, key)
        for key in ("api_key", "api_key_command", "model", "model_path", "base_url", "document_prefix", "query_prefix")
    }
    dimensions = raw_embed.get("dimensions")
    try:
        count = None if dimensions in (None, "") else as_count(dimensions)
    except ValueError as exc:
        raise EmbedderConfigError(f"embed.dimensions: {exc}") from None
    return EmbedderSettings(
        backend=_read_optional_str(raw_embed, "backend").strip().lower(),
        dimensions=count,
        # A space at the end of a prefix is part of it.
        **{key: value if key.endswith("prefix") else value.strip() for key, value in said.items()},
    )


def _resolve_from_settings(settings: EmbedderSettings, *, allow_download: bool) -> Embedder | None:
    if settings.backend in ("", "off"):
        return None
    factory = EMBEDDER_BACKENDS.get(settings.backend)
    if factory is None:
        valid = ", ".join(sorted((*EMBEDDER_BACKENDS, "off")))
        raise EmbedderConfigError(f"unknown embed.backend {settings.backend!r}; expected one of: {valid}")
    return factory(settings, allow_download)


def _unconfigured_embedder_message(mode: str, *, disabled: bool = False) -> str:
    prefix = (
        f"mode {mode!r} is unavailable because embeddings are disabled (embed.backend = 'off')"
        if disabled
        else f"mode {mode!r} requires configured embeddings"
    )
    return f"{prefix}. Set it up with {HOW_TO_SET_UP}"


def _select_for_mode(
    mode: str,
    *,
    embedder: Embedder | None,
    backend: str,
    error: EmbedderConfigError | None,
) -> tuple[Embedder | None, str | None]:
    if mode == "auto":
        if error is not None:
            return None, str(error)
        return embedder, None
    if mode in ("semantic", "hybrid"):
        if error is not None:
            raise type(error)(str(error))
        if embedder is None:
            raise EmbedderConfigError(_unconfigured_embedder_message(mode, disabled=backend == "off"))
        return embedder, None
    return None, None


class SearchEmbedder:
    """Lazy, thread-safe holder for a query-time :class:`ftsvec.Embedder`.

    Resolves ``[embed]`` from ``config_path`` at most once on the first non-FTS search
    (with ``allow_download=False``) and memoizes either the resolved embedder or the
    configuration error. Long-lived processes (``siftd serve``, ``siftd mcp``) hold one
    instance and must restart to pick up ``[embed]`` changes.
    """

    def __init__(self, config_path: Path | None = None) -> None:
        self.config_path = config_path
        self._lock = threading.Lock()
        self._state: tuple[Embedder | None, str, EmbedderConfigError | None] | None = None

    def _resolve(self) -> tuple[Embedder | None, str, EmbedderConfigError | None]:
        state = self._state
        if state is not None:
            return state
        with self._lock:
            state = self._state
            if state is not None:
                return state
            embedder: Embedder | None = None
            backend = ""
            error: EmbedderConfigError | None = None
            try:
                settings = _read_embedder_settings(self.config_path)
                backend = settings.backend
                embedder = _resolve_from_settings(settings, allow_download=False)
            except EmbedderConfigError as exc:
                error = exc
            state = (embedder, backend, error)
            self._state = state
            return state

    def for_mode(self, mode: str) -> tuple[Embedder | None, str | None]:
        """Return ``(embedder, note)`` for ``mode`` or raise :class:`EmbedderConfigError`."""
        if mode not in ("auto", "semantic", "hybrid"):
            return None, None
        embedder, backend, error = self._resolve()
        return _select_for_mode(mode, embedder=embedder, backend=backend, error=error)


def resolve_embedder(config_path: Path | None = None, *, allow_download: bool = False) -> Embedder | None:
    """Resolve the configured :class:`ftsvec.Embedder`, or ``None`` when unset/disabled."""
    return _resolve_from_settings(_read_embedder_settings(config_path), allow_download=allow_download)


def resolve_search_embedder(mode: str, config_path: Path | None = None) -> tuple[Embedder | None, str | None]:
    """Resolve the query-time embedder for ``mode`` plus an optional degradation note.

    - ``"fts"`` returns ``(None, None)`` without reading configuration.
    - ``"auto"`` degrades :class:`EmbedderConfigError` to ``(None, note)`` so FTS keeps working.
    - ``"semantic"`` and ``"hybrid"`` require an available configured embedder and raise
      :class:`EmbedderConfigError` with actionable setup guidance otherwise.
    """
    return SearchEmbedder(config_path).for_mode(mode)


__all__ = [
    "DEFAULT_FASTEMBED_MODEL",
    "EMBEDDER_BACKENDS",
    "EmbedderConfigError",
    "EmbedderExtraMissingError",
    "EmbedderSettings",
    "ErasedMeanwhile",
    "FastEmbedder",
    "HOW_TO_SET_UP",
    "Making",
    "Preset",
    "RemoteEmbedder",
    "TextRefused",
    "WAITS",
    "goes_to",
    "presets",
    "SearchEmbedder",
    "resolve_embedder",
    "resolve_search_embedder",
    "sent_to",
]
