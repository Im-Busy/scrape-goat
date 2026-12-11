"""Public-readable local pages; tests never depend on an external target."""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

HTML = b"""<!doctype html><html><head><title>Fixture</title>
<meta name="description" content="Local test page"></head>
<body><main>scrape-goat fixture<a href="/next">Next</a></main>
<script>document.body.dataset.rendered = 'yes';</script></body></html>"""


class FixtureHandler(BaseHTTPRequestHandler):
    """Serve deterministic success, denial, error, cookie and timeout paths."""

    def do_GET(self) -> None:
        status, body = 200, HTML
        if self.path == "/robots.txt":
            body = b"User-agent: *\nDisallow: /private\nCrawl-delay: 0.1\n"
        elif self.path == "/slow":
            time.sleep(3)
        elif self.path == "/missing":
            status = 404
        elif self.path == "/limited":
            status = 429
        elif self.path == "/challenge":
            body = b"<html><title>Just a moment...</title></html>"
        elif self.path == "/empty":
            body = b""
        elif self.path == "/echo-cookie":
            body = f"<html>{self.headers.get('Cookie', 'none')}</html>".encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Set-Cookie", "fixture=yes; Path=/; HttpOnly")
        self.send_header("Retry-After", "7")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass  # The slow-route client deliberately times out.

    def log_message(self, *_args: object) -> None:
        pass


@pytest.fixture(scope="session")
def local_site() -> Iterator[str]:
    # Ephemeral test socket, not a registered service or persistent port.
    server = ThreadingHTTPServer(("127.0.0.1", 0), FixtureHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
