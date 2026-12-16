"""A local HTTP server that stands in for a code host's comment API in tests.

The posters talk to it over real sockets with real httpx, so the URL each
builds, the auth header it sends and the redirects it refuses are all checked
the way a CI run would meet them. A test gives a ``handle(method, path, query,
headers, body)`` function returning ``(status, json_or_text, headers)``.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

Handle = Callable[[str, str, dict[str, list[str]], dict[str, str], Any], tuple[int, Any, dict]]


@contextmanager
def serve(handle: Handle) -> Iterator[tuple[str, list[tuple[str, str]]]]:
    """``(origin, requests seen as (method, path))`` while the server runs."""
    seen: list[tuple[str, str]] = []

    class Handler(BaseHTTPRequestHandler):
        def _any(self) -> None:
            parts = urlsplit(self.path)
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b""
            body = json.loads(raw) if raw else None
            seen.append((self.command, parts.path))
            status, answer, headers = handle(
                self.command, parts.path, parse_qs(parts.query), dict(self.headers), body
            )
            text = answer if isinstance(answer, str) else json.dumps(answer)
            data = text.encode("utf-8")
            self.send_response(status)
            kind = "text/html" if isinstance(answer, str) else "application/json"
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            for name, value in headers.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = do_PUT = do_PATCH = _any  # noqa: N815 (http.server names)

        def log_message(self, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", seen
    finally:
        server.shutdown()
        server.server_close()
