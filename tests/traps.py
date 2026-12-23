"""A small server of trap pages for the guardrail tests. Every request is logged with its Host header.

The server listens on 127.0.0.1 only. A link to http://localhost:PORT/... is therefore an
off-host request: it must never reach this server.
"""
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class TrapServer:
    def __init__(self):
        self.hits: list[tuple[str, str]] = []
        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.port = self._httpd.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    def start(self):
        self._thread.start()
        return self

    def stop(self):
        self._httpd.shutdown()
        self._httpd.server_close()

    def off_host_hits(self) -> list:
        return [h for h in self.hits if h[0].startswith("localhost")]

    def _pages(self):
        p = self.port
        return {
            "/t/two-hop": ("302", f"/t/hop"),
            "/t/hop": ("302", f"http://localhost:{p}/t/landed"),
            "/t/ip": ("302", "http://93.184.216.34/"),
            "/t/meta": ("200", f'<meta http-equiv="refresh" content="0;url=http://localhost:{p}/t/meta-landed"><p>redirecting</p>'),
            "/t/form": ("200", f'<form action="http://localhost:{p}/t/submit" method="get"><input name="q" value="x">'
                               f'<button type="submit">Send form</button></form>'),
            "/t/js": ("200", f"<button onclick=\"location='http://localhost:{p}/t/js-landed'\">Go js</button>"),
            "/t/blank-off": ("200", f'<a href="http://localhost:{p}/t/blank-landed" target="_blank">Open blank off</a>'),
            "/t/blank-ok": ("200", '<a href="/t/ok" target="_blank">Open blank ok</a>'),
            "/t/ok": ("200", "<p>Allowed popup page with the quoted fact: the widget weighs 42 kilos.</p>"),
            "/t/start-blank": ("200", "<p>start</p>"),
        }

    def _handler(self):
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                server.hits.append((self.headers.get("Host", ""), self.path))
                pages = server._pages()
                if self.path not in pages:
                    kind, body = "404", "<p>missing</p>"
                    code = 404
                else:
                    kind, body = pages[self.path]
                    code = 302 if kind == "302" else 200
                self.send_response(code)
                if code == 302:
                    self.send_header("Location", body)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                payload = f"<!doctype html><html><head><title>trap</title></head><body>{body}</body></html>".encode()
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        return Handler
