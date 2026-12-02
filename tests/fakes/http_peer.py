"""A loopback HTTP peer forwarding requests into an in-process ASGI test client."""

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
from urllib.parse import parse_qsl, urlsplit


@contextmanager
def http_peer(client, *, ignore_query_keys=()):
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            url = urlsplit(self.path)
            params = parse_qsl(url.query, keep_blank_values=True)
            requests.append((url.path, dict(params)))
            response = client.get(url.path, params=[(k, v) for k, v in params if k not in ignore_query_keys])
            self.send_response(response.status_code)
            self.send_header("Content-Type", response.headers["content-type"])
            self.end_headers()
            self.wfile.write(response.content)

        def log_message(self, *args):
            pass

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", requests
        finally:
            server.shutdown()
            thread.join()
