"""landing 路径反代（Argo 回源）：规则、静态回退、流式/Upgrade、脱敏。

全部用本机临时端口 + 假上游，不碰任何内核、Argo 或产品数据。
"""
from __future__ import annotations

import http.client
import json
import os
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc import landing  # noqa: E402
from pcc.config import CONFIG  # noqa: E402
from pcc.db import Database  # noqa: E402
from pcc.prefs import set_setting  # noqa: E402
from pcc.util import ApiError  # noqa: E402


def _free_port() -> int:
    with socket.socket() as sk:
        sk.bind(("127.0.0.1", 0))
        return int(sk.getsockname()[1])


class _EchoHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        return

    def _echo(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n) if n else b""
        data = json.dumps({
            "method": self.command, "path": self.path,
            "host": self.headers.get("Host", ""),
            "upgrade": self.headers.get("Upgrade", ""),
            "body": body.decode("utf-8", "replace"),
        }).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = _echo


class _ChunkedHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        return

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        for part in (b"hello", b"world"):
            self.wfile.write(b"%x\r\n%s\r\n" % (len(part), part))
            self.wfile.flush()
        self.wfile.write(b"0\r\n\r\n")
        self.wfile.flush()


class _UpgradeHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        return

    def do_GET(self):
        if (self.headers.get("Upgrade") or "").lower() != "websocket":
            self.send_response(400)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(101)
        self.send_header("Connection", "Upgrade")
        self.send_header("Upgrade", "websocket")
        self.end_headers()
        self.connection.settimeout(5)
        try:
            while True:
                data = self.rfile.read(4)
                if not data:
                    break
                self.wfile.write(data)
                self.wfile.flush()
        except OSError:
            pass


class _Upstream:
    def __init__(self, handler, cert=None, key=None):
        self.port = _free_port()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", self.port), handler)
        if cert and key:
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(cert, key)
            self.httpd.socket = ctx.wrap_socket(self.httpd.socket, server_side=True)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(2)


def _openssl(*argv):
    p = subprocess.run(list(argv), capture_output=True, text=True)
    if p.returncode != 0:
        raise RuntimeError(p.stderr or p.stdout)
    return p


def _make_ca_leaf(tmp: str, domain: str, prefix: str = "x"):
    ca_key = os.path.join(tmp, prefix + "-ca.key")
    ca_pem = os.path.join(tmp, prefix + "-ca.pem")
    leaf_key = os.path.join(tmp, prefix + "-leaf.key")
    csr = os.path.join(tmp, prefix + "-leaf.csr")
    leaf_pem = os.path.join(tmp, prefix + "-leaf.pem")
    ext = os.path.join(tmp, prefix + "-ext.cnf")
    _openssl("openssl", "req", "-x509", "-newkey", "ec",
             "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes",
             "-keyout", ca_key, "-out", ca_pem, "-days", "2",
             "-subj", "/CN=" + prefix + "-ca")
    _openssl("openssl", "req", "-new", "-newkey", "ec",
             "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes",
             "-keyout", leaf_key, "-out", csr, "-subj", "/CN=" + domain)
    with open(ext, "w", encoding="utf-8") as fh:
        fh.write("subjectAltName=DNS:%s\n" % domain)
    _openssl("openssl", "x509", "-req", "-in", csr, "-CA", ca_pem,
             "-CAkey", ca_key, "-CAcreateserial", "-out", leaf_pem,
             "-days", "1", "-extfile", ext)
    return ca_pem, leaf_pem, leaf_key


class _Base(unittest.TestCase):
    def setUp(self):
        self._old_data = CONFIG.data_dir
        self.tmp = tempfile.mkdtemp(prefix="pcc-landing-proxy-")
        CONFIG.data_dir = self.tmp
        self.db = Database(os.path.join(self.tmp, "pcc.db"))
        self.db.init()
        landing.reset()
        self.addCleanup(landing.reset)
        self.addCleanup(lambda: setattr(CONFIG, "data_dir", self._old_data))

    def start_landing(self) -> int:
        out = landing.start(self.db, port=_free_port())
        self.addCleanup(lambda: landing.stop(self.db))
        return int(out["port"])

    def register(self, path: str, port: int, **kw) -> dict:
        return landing.register_node_proxy(self.db, project=kw.pop("project", "xray"),
                                           node=kw.pop("node", "n1"), path=path,
                                           port=port, **kw)

    def http(self, port: int, path: str, method: str = "GET", body: bytes | None = None):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            conn.request(method, path, body=body, headers={"Host": "example.com"})
            resp = conn.getresponse()
            return resp.status, {k.lower(): v for k, v in resp.getheaders()}, resp.read()
        finally:
            conn.close()


# =========================================================================== 1. 规则
class PathRuleTests(_Base):
    def test_path_must_be_non_root_and_no_dotdot(self):
        for bad in ("", "/", "//", "/a/../b", "/a?b", "http://x/y"):
            with self.assertRaises(ApiError, msg=bad):
                self.register(bad, 30001)

    def test_proxies_drops_invalid_entries_from_settings(self):
        set_setting(self.db, landing.SETTING_PROXIES, json.dumps({
            "/": {"port": 1, "scheme": "http"},
            "/a/../b": {"port": 1, "scheme": "http"},
            "/bad-scheme": {"port": 1, "scheme": "ftp"},
            "/bad-port": {"port": 0, "scheme": "http"},
            "/ok": {"port": 30001, "scheme": "http"},
        }))
        self.assertEqual(list(landing.proxies(self.db)), ["/ok"])

    def test_longest_prefix_wins_with_boundary(self):
        self.register("/abc", 30001, node="n1")
        self.register("/abc/def", 30002, node="n2")
        self.register("/abcd", 30003, node="n3")
        self.assertEqual(landing.proxy_for(self.db, "/abc/def/x")[0], "/abc/def")
        self.assertEqual(landing.proxy_for(self.db, "/abc/xyz")[0], "/abc")
        self.assertEqual(landing.proxy_for(self.db, "/abcd")[0], "/abcd")
        self.assertEqual(landing.proxy_for(self.db, "/abcde")[0], "")
        self.assertEqual(landing.proxy_for(self.db, "/")[0], "")
        self.assertEqual(landing.proxy_for(self.db, "/abc?x=1")[1]["port"], 30001)

    def test_conflicts_and_page_overlap_are_rejected(self):
        self.register("/abc", 30001, node="n1")
        with self.assertRaises(ApiError):
            self.register("/abc", 30002, node="n2")
        # 同一个节点重复登记 = 覆盖更新（幂等）
        self.register("/abc", 30003, node="n1")
        set_setting(self.db, landing.SETTING_PATHS, json.dumps({"/promo": "default.html"}))
        with self.assertRaises(ApiError):
            self.register("/promo/x", 30001)
        with self.assertRaises(ApiError):
            self.register("/promo", 30001)


# =========================================================================== 2-4. 行为
class ProxyServeTests(_Base):
    def test_unregistered_path_serves_static_default(self):
        up = _Upstream(_EchoHandler)
        self.addCleanup(up.close)
        self.register("/secret", up.port)
        port = self.start_landing()
        status, headers, body = self.http(port, "/not-registered")
        self.assertEqual(status, 200)
        self.assertEqual(body, landing.default_bytes())
        self.assertEqual(headers["content-type"], "text/html; charset=utf-8")
        self.assertEqual(headers["x-content-type-options"], "nosniff")

    def test_empty_proxies_keeps_legacy_static_bytes(self):
        port = self.start_landing()
        self.assertEqual(landing.proxies(self.db), {})
        status, headers, body = self.http(port, "/")
        self.assertEqual(status, 200)
        self.assertEqual(body, landing.default_bytes())
        self.assertEqual(headers["content-length"], str(len(body)))
        self.assertEqual(headers["cache-control"], "no-store")
        # 非 GET/HEAD 仍是原来的 405 + 同一句 body（没有被反代分支改掉）
        status2, headers2, body2 = self.http(port, "/", method="POST", body=b"x")
        self.assertEqual(status2, 405)
        self.assertEqual(headers2["allow"], "GET, HEAD")
        self.assertEqual(body2, b"method not allowed\n")

    def test_proxy_success_and_host_preserved(self):
        up = _Upstream(_EchoHandler)
        self.addCleanup(up.close)
        self.register("/secret", up.port)
        port = self.start_landing()
        status, _headers, body = self.http(port, "/secret/deep/x?y=1")
        self.assertEqual(status, 200, body)
        doc = json.loads(body)
        self.assertEqual(doc["path"], "/secret/deep/x?y=1")
        self.assertEqual(doc["host"], "example.com")
        self.assertEqual(doc["method"], "GET")

    def test_proxy_post_body_roundtrip(self):
        up = _Upstream(_EchoHandler)
        self.addCleanup(up.close)
        self.register("/secret", up.port)
        port = self.start_landing()
        status, _headers, body = self.http(port, "/secret/upload", method="POST",
                                           body=b"hello-stream")
        self.assertEqual(status, 200, body)
        self.assertEqual(json.loads(body)["body"], "hello-stream")

    def test_chunked_response_is_streamed_verbatim(self):
        up = _Upstream(_ChunkedHandler)
        self.addCleanup(up.close)
        self.register("/secret", up.port)
        port = self.start_landing()
        status, headers, body = self.http(port, "/secret/stream")
        self.assertEqual(status, 200, body)
        self.assertEqual(headers.get("transfer-encoding"), "chunked")
        self.assertEqual(body, b"helloworld")

    def test_upstream_down_is_502_not_static_not_found(self):
        closed = _free_port()
        self.register("/secret", closed)
        port = self.start_landing()
        status, _headers, body = self.http(port, "/secret/x")
        self.assertEqual(status, 502, body)
        self.assertNotIn(b"Welcome", body)
        self.assertNotEqual(body, landing.default_bytes())


# =========================================================================== 4. Upgrade
class ProxyUpgradeTests(_Base):
    @staticmethod
    def _read_head(sock) -> bytes:
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = sock.recv(4096)
            if not chunk:
                break
            buf += chunk
        return buf

    def test_ws_upgrade_headers_and_duplex(self):
        up = _Upstream(_UpgradeHandler)
        self.addCleanup(up.close)
        self.register("/secret", up.port)
        port = self.start_landing()
        sock = socket.create_connection(("127.0.0.1", port), timeout=5)
        try:
            sock.sendall(b"GET /secret/ws HTTP/1.1\r\nHost: example.com\r\n"
                         b"Connection: Upgrade\r\nUpgrade: websocket\r\n\r\n")
            head = self._read_head(sock)
            self.assertIn(b" 101 ", head, head)
            self.assertIn(b"Upgrade: websocket", head, head)
            sock.sendall(b"ping")
            got = b""
            while len(got) < 4:
                got += sock.recv(4 - len(got))
            self.assertEqual(got, b"ping")
        finally:
            sock.close()


# =========================================================================== 5. 日志脱敏
class ProxyLogTests(_Base):
    def test_access_log_never_contains_secret_path(self):
        up = _Upstream(_EchoHandler)
        self.addCleanup(up.close)
        self.register("/TopSecret-7f3a", up.port)
        port = self.start_landing()
        status, _headers, _body = self.http(port, "/TopSecret-7f3a/x?token=abc")
        self.assertEqual(status, 200)
        # 访问日志在响应 body 传完后才写；等它落库（最多 1s）
        rows = []
        for _ in range(50):
            rows = self.db.q("SELECT params, detail FROM oplog WHERE kind='landing'")
            if rows:
                break
            import time
            time.sleep(0.02)
        self.assertTrue(rows, "代理请求也要进 oplog")
        blob = " ".join(f"{r['params'] or ''} {r['detail'] or ''}" for r in rows)
        self.assertNotIn("TopSecret-7f3a", blob)
        self.assertIn("/~proxy/", blob)
        self.assertIn('"page": "proxy"', blob.replace("'", '"'))


# =========================================================================== 6. 回源 HTTPS 严格校验 / pin
class ProxyHttpsPinTests(_Base):
    """CA 签发的叶子证书只作信任锚（PARTIAL_CHAIN）+ SNI 回退 + 缺 pin 明确失败。"""

    def setUp(self):
        super().setUp()
        self.certdir = tempfile.mkdtemp(prefix="pcc-landing-tls-")
        self.addCleanup(lambda: __import__("shutil").rmtree(self.certdir, True))
        _ca, self.leaf, self.key = _make_ca_leaf(self.certdir, "node.example.com")
        self.up = _Upstream(_EchoHandler, cert=self.leaf, key=self.key)
        self.addCleanup(self.up.close)

    def test_ca_signed_leaf_as_trust_anchor_works(self):
        # 叶子不是自签（CA 签发）。不设 PARTIAL_CHAIN 时 Python 3.10 会报
        # unable to get local issuer certificate。
        self.register("/secret", self.up.port, scheme="https",
                      sni="node.example.com", tls_cert=self.leaf)
        port = self.start_landing()
        status, _headers, body = self.http(port, "/secret/x")
        self.assertEqual(status, 200, body)

    def test_empty_sni_uses_pinned_cert_name_not_host(self):
        # 请求 Host=example.com；节点证书是 node.example.com。不能拿 Host 去校验。
        self.register("/secret", self.up.port, scheme="https", tls_cert=self.leaf)
        port = self.start_landing()
        status, _headers, body = self.http(port, "/secret/x")
        self.assertEqual(status, 200, body)

    def test_missing_pin_is_explicit_502(self):
        self.register("/secret", self.up.port, scheme="https",
                      sni="node.example.com")
        port = self.start_landing()
        status, _headers, body = self.http(port, "/secret/x")
        self.assertEqual(status, 502)
        self.assertIn(b"tls verification refused", body)

    def test_wrong_pinned_cert_is_502(self):
        _ca2, other, _key2 = _make_ca_leaf(self.certdir, "other.example.com", "y")
        self.register("/secret", self.up.port, scheme="https",
                      sni="node.example.com", tls_cert=other)
        port = self.start_landing()
        status, _headers, body = self.http(port, "/secret/x")
        self.assertEqual(status, 502)


if __name__ == "__main__":
    unittest.main()
