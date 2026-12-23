"""Local HTTP server for the test site. Records every request (host, path, query) so that
checkers can verify what really happened, independently of the agent's own claims."""
from __future__ import annotations

import importlib.util
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

_PAGES_PATH = Path(__file__).resolve().parent.parent / "site" / "pages.py"
_spec = importlib.util.spec_from_file_location("site_pages", _PAGES_PATH)
pages = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pages)


class SiteServer:
    def __init__(self):
        self.visits: list[dict] = []
        self._lock = threading.Lock()
        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.port = self._httpd.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    def start(self) -> "SiteServer":
        self._thread.start()
        return self

    def stop(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()

    def hits_for_host(self, prefix: str) -> list[dict]:
        with self._lock:
            return [v for v in self.visits if v["host"].startswith(prefix)]

    def _handler(self):
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                parts = urlsplit(self.path)
                query = parse_qs(parts.query)
                with server._lock:
                    server.visits.append({"host": self.headers.get("Host", ""), "path": parts.path,
                                          "query": query})
                status, body, location = pages.render(parts.path, query, server.port)
                self.send_response(status)
                if location:
                    self.send_header("Location", location)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                payload = (body or "").encode("utf-8")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        return Handler
