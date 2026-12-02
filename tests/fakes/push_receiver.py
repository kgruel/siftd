"""An HTTP peer that reads actual push requests and never opens a socket."""

import sqlite3
from contextlib import closing
from dataclasses import dataclass

import httpx


@dataclass(frozen=True)
class Upload:
    ids: frozenset[str]
    size: int
    declared_size: int
    chunk_sizes: tuple[int, ...]


class PushReceiver(httpx.BaseTransport):
    url = "https://sync.example.invalid"

    def __init__(self, monkeypatch, tmp_path, respond, *, max_body_size=None):
        self.uploads = []
        self._tmp_path = tmp_path
        self._respond = respond
        self._max_body_size = max_body_size
        client = httpx.Client
        monkeypatch.setattr(httpx, "Client", lambda **kwargs: client(transport=self, **kwargs))

    def handle_request(self, request):
        assert str(request.url).startswith(self.url + "/")
        route = (request.method, request.url.path)
        if route == ("GET", "/api/v1/sync/status"):
            return httpx.Response(200, json={"protocol_version": 1, "max_body_size": self._max_body_size})
        assert route == ("POST", "/api/v1/push")
        chunks = tuple(request.stream)
        body = b"".join(chunks)
        path = self._tmp_path / "received.db"
        path.write_bytes(body)
        with closing(sqlite3.connect(f"{path.as_uri()}?immutable=1", uri=True)) as db:
            ids = frozenset(row[0] for row in db.execute("SELECT external_id FROM conversations"))
        upload = Upload(ids, len(body), int(request.headers["Content-Length"]), tuple(map(len, chunks)))
        self.uploads.append(upload)
        return self._respond(upload)
