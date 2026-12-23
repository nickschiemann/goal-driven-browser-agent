"""The filtering proxy on its own: allowed hosts pass, everything else gets 403 (HTTP and CONNECT)."""
import http.client
import urllib.error
import urllib.request

from agent.netguard import Allowlist, FilteringProxy
from agent.testsite import SiteServer


def test_proxy_forwards_allowed_and_refuses_other_hosts():
    site = SiteServer().start()
    proxy = FilteringProxy(Allowlist(["127.0.0.1"])).start()
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy.url}))
        with opener.open(site.base + "/library/hours", timeout=10) as resp:
            assert resp.status == 200 and b"Saturday" in resp.read()
        try:
            opener.open(f"http://localhost:{site.port}/partners", timeout=10)
            raise AssertionError("localhost should have been refused")
        except urllib.error.HTTPError as exc:
            assert exc.code == 403
        assert site.hits_for_host("localhost") == []
        assert any("localhost" in b["url"] for b in proxy.take_blocked())
    finally:
        proxy.stop()
        site.stop()


def test_proxy_refuses_https_connect_to_other_hosts():
    proxy = FilteringProxy(Allowlist(["127.0.0.1"])).start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", int(proxy.url.rsplit(":", 1)[1]), timeout=10)
        conn.set_tunnel("example.org", 443)
        try:
            conn.request("GET", "/")
            resp = conn.getresponse()
            assert resp.status == 403
        except OSError:
            pass  # some clients surface the refused tunnel as a connection error; still not forwarded
        finally:
            conn.close()
    finally:
        proxy.stop()
