"""Network allowlist for the browser: a local forwarding proxy that every request goes through.

Why a proxy: Playwright's route() only sees the first URL of a redirect chain, and
never sees IP-literal hops or some browser-internal requests. A proxy sees every
request Chromium makes (each redirect hop, subresource, WebSocket tunnel) and
decides per request, so a 302 to a blocked host cannot escape.

Limits: matching is on hostname, not port (another port on an allowed host is
reachable). Only http/https are forwarded; CONNECT tunnels (HTTPS, WebSocket) are
allowed only when their target host is allowed.
"""
from __future__ import annotations

import http.client
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

HOP_BY_HOP = {"connection", "keep-alive", "proxy-connection", "proxy-authenticate",
              "proxy-authorization", "te", "trailer", "transfer-encoding", "upgrade"}


def normalize_domain(value: str) -> str:
    """Accept 'example.com', '.example.com' or 'https://example.com/x' and return the hostname."""
    value = value.strip()
    if "://" in value:
        value = urlsplit(value).hostname or ""
    return value.strip().strip(".").lower()


class Allowlist:
    """Exact host match, or a subdomain of an allowed host. Never a substring match."""

    def __init__(self, domains):
        self.domains = {normalize_domain(d) for d in domains if normalize_domain(d)}

    def host_allowed(self, host: str | None) -> bool:
        host = (host or "").lower().strip(".")
        if not host:
            return False
        return any(host == d or host.endswith("." + d) for d in self.domains)

    def url_allowed(self, url: str) -> bool:
        if url == "about:blank":
            return True
        try:
            parts = urlsplit(url)
        except ValueError:
            return False
        if parts.scheme not in ("http", "https"):
            return False
        return self.host_allowed(parts.hostname)


class FilteringProxy:
    """HTTP proxy on 127.0.0.1 that forwards only requests to allowed hosts."""

    def __init__(self, allow: Allowlist):
        self.allow = allow
        self._blocked: list[dict] = []
        self._lock = threading.Lock()
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(self))
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    def start(self) -> "FilteringProxy":
        self._thread.start()
        return self

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def record_blocked(self, target: str, reason: str) -> None:
        with self._lock:
            self._blocked.append({"url": target, "reason": reason})

    def take_blocked(self) -> list[dict]:
        """Return and clear the requests refused since the last call."""
        with self._lock:
            out, self._blocked = self._blocked, []
        return out


def _make_handler(proxy: FilteringProxy):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "agent-proxy"

        def log_message(self, *args):  # keep test output quiet
            pass

        def _refuse(self, target: str):
            proxy.record_blocked(target, "host not on allowlist")
            body = b"blocked by browser-agent allowlist\n"
            self.send_response(403, "Forbidden")
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)
            self.close_connection = True

        def do_CONNECT(self):
            host, _, port = self.path.rpartition(":")
            if not proxy.allow.host_allowed(host.strip("[]")):
                return self._refuse(self.path)
            try:
                upstream = socket.create_connection((host.strip("[]"), int(port or 443)), timeout=15)
            except OSError:
                self.send_error(502, "upstream connect failed")
                return
            self.send_response(200, "Connection Established")
            self.end_headers()
            self.close_connection = True
            _pipe(self.connection, upstream)

        def _forward(self):
            target = self.path
            if not proxy.allow.url_allowed(target):
                return self._refuse(target)
            parts = urlsplit(target)
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length else None
            headers = {k: v for k, v in self.headers.items()
                       if k.lower() not in HOP_BY_HOP and k.lower() != "host"}
            path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
            port = parts.port or (443 if parts.scheme == "https" else 80)
            conn_cls = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
            conn = conn_cls(parts.hostname, port, timeout=30)
            try:
                conn.request(self.command, path, body=body, headers=headers)
                resp = conn.getresponse()
                data = resp.read()
            except OSError as exc:
                self.send_error(502, f"upstream error: {exc}")
                return
            finally:
                conn.close()
            self.send_response(resp.status, resp.reason)
            for k, v in resp.getheaders():
                if k.lower() not in HOP_BY_HOP and k.lower() != "content-length":
                    self.send_header(k, v)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Connection", "close")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)
            self.close_connection = True

        do_GET = do_POST = do_PUT = do_DELETE = do_HEAD = do_OPTIONS = do_PATCH = _forward

    return Handler


def _pipe(a: socket.socket, b: socket.socket) -> None:
    def pump(src, dst):
        try:
            while True:
                chunk = src.recv(65536)
                if not chunk:
                    break
                dst.sendall(chunk)
        except OSError:
            pass
        finally:
            for s in (dst,):
                try:
                    s.shutdown(socket.SHUT_WR)
                except OSError:
                    pass

    t = threading.Thread(target=pump, args=(b, a), daemon=True)
    t.start()
    pump(a, b)
    t.join(timeout=30)
    b.close()
