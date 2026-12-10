"""内置静态伪装页（landing）的回归测试。

用户要求（原话）：

    "你可以写几个网页服务作为伪装，这样可以吗？它能指向我服务器的网页文件吗？"
    "如果是 Nginx 的话就算了，我本来就有 Nginx。我在想他们能不能指向本地的静态网页文件。"
    "我不能开启多个这种小服务。如果我已经有这个小服务了，我其他的伪装都可以用这个小服务。"

这份测试钉住五件事：

  1. **单例**：一个进程只有一个静态服务，多次 start 幂等（already_running=true），
     多个页面/多个域名共用同一个 127.0.0.1 端口；
  2. **安全**：目录穿越 / 非法后缀 / 隐藏文件 / 超大单文件 / 总量超限一律拒绝；
     只监听回环；没有目录列表；未匹配回内置默认页（不 404 露馅）；
  3. **Host 选页**：同一服务、多域名 → 多页面（规则表 + ``landing/<host>/`` 约定）；
  4. **不假成功**：``landing/use-for-node`` 在节点已存在时如实回 409
     （xray 的 fallback 只能在建节点时写进片段）；
  5. **可观测**：访问日志只进 oplog（不落文件）；MCP 工具按 scope 注册、
     start 必须回显 ``landing:start:<port>``。

不碰真实系统：临时 data_dir + 临时 DB + 随机高端口 + 假 xray kctl。
"""
from __future__ import annotations

import http.client
import json
import os
import socket
import stat
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class _Auth:
    """最小 auth 桩：认证 + 放行 CSRF，不碰数据库。"""

    def authenticate_user(self, req):
        req.ctx["user"] = {"id": 1, "username": "tester", "role": "admin"}
        return req.ctx["user"]

    def require_admin(self, req):
        from pcc.util import ApiError
        if (req.ctx.get("user") or {}).get("role") != "admin":
            raise ApiError(403, "forbidden", "admin required")

    def check_csrf(self, req):
        return None


class LandingTestBase(unittest.TestCase):
    def setUp(self):
        from pcc.config import CONFIG
        from pcc.db import Database
        from pcc import landing

        self.landing = landing
        self.CONFIG = CONFIG
        self._old_data_dir = CONFIG.data_dir
        self._old_role = CONFIG.role
        self._old_kctl = os.environ.get("PCC_KERNEL_XRAY_KCTL")
        os.environ.pop("PCC_KERNEL_XRAY_KCTL", None)
        self.tmp = tempfile.mkdtemp(prefix="pcc-landing-")
        CONFIG.data_dir = self.tmp
        CONFIG.role = "server"
        self.db = Database(os.path.join(self.tmp, "pcc.db"))
        self.db.init()
        landing.reset()

    def tearDown(self):
        from pcc.config import CONFIG
        self.landing.reset()
        CONFIG.data_dir = self._old_data_dir
        CONFIG.role = self._old_role
        if self._old_kctl is None:
            os.environ.pop("PCC_KERNEL_XRAY_KCTL", None)
        else:
            os.environ["PCC_KERNEL_XRAY_KCTL"] = self._old_kctl

    # ------------------------------------------------------------------ helpers
    def _ctx(self):
        return type("Ctx", (), {"db": self.db, "hub": None, "cfg": None,
                                "reg": None})()

    def _app(self):
        from pcc.web import App, Router
        router = Router()
        self.landing.register(router, self._ctx())
        app = App(router, None)
        app.auth = _Auth()
        return app

    def _call(self, method, path, body=None):
        """返回 (status, payload)；ApiError 折算成同样的形状。"""
        from pcc.util import ApiError
        from pcc.web import Request
        app = self._app()
        req = Request()
        req.method = method
        req.path = path
        req.body = json.dumps(body or {}).encode()
        req.ctx = {"user": {"username": "tester"}, "csrf": True}
        req.client_ip = "127.0.0.1"
        try:
            resp = app.handle(req)
        except ApiError as e:
            return e.status, {"code": e.code, "message": e.message,
                              "detail": getattr(e, "detail", None)}
        status = getattr(resp, "status", 200)
        body = getattr(resp, "body", None)
        if isinstance(body, (dict, list)):
            return status, body
        if isinstance(body, bytes):
            try:
                return status, json.loads(body.decode("utf-8"))
            except Exception:                       # noqa: BLE001
                return status, {}
        if isinstance(body, str):
            try:
                return status, json.loads(body)
            except Exception:                       # noqa: BLE001
                return status, {}
        return status, {}

    def _page(self, name="index.html", html="<html><body>hello</body></html>",
              **kw):
        body = {"name": name, "content": html}
        body.update(kw)
        return self._call("POST", "/api/landing/pages", body)

    def _http(self, port, path="/", host=None, method="GET"):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        headers = {"Host": host} if host else {}
        conn.request(method, path, headers=headers)
        resp = conn.getresponse()
        body = resp.read()
        hdrs = {k.lower(): v for k, v in resp.getheaders()}
        status = resp.status
        conn.close()
        return status, body, hdrs

    def _start(self, port=None):
        body = {} if port is None else {"port": port}
        return self._call("POST", "/api/landing/start", body)


class PageCrudTest(LandingTestBase):
    """页面 CRUD + Host 规则表。"""

    def test_create_list_route_delete(self):
        status, doc = self._page(html="<html>LANDING-OK</html>",
                                 hosts=["example.com"])
        self.assertEqual(status, 200, doc)
        self.assertTrue(doc["created"])
        self.assertEqual(doc["hosts"], ["example.com"])

        status, listing = self._call("GET", "/api/landing/pages")
        self.assertEqual(status, 200)
        names = [p["page"] for p in listing["pages"]]
        self.assertIn("index.html", names)
        page = [p for p in listing["pages"] if p["page"] == "index.html"][0]
        self.assertEqual(page["hosts"], ["example.com"])
        # 只回相对页名，绝不回数据目录的绝对路径
        self.assertNotIn(self.tmp, json.dumps(listing))

        status, out = self._call("POST", "/api/landing/pages",
                                 {"op": "delete", "name": "index.html"})
        self.assertEqual(status, 200, out)
        self.assertTrue(out["deleted"])
        self.assertEqual(out["routes_removed"], ["example.com"])

    def test_update_existing_page_content(self):
        self._page(html="v1")
        status, doc = self._page(html="v2")
        self.assertEqual(status, 200)
        self.assertFalse(doc["created"])
        path = os.path.join(self.tmp, "landing", "index.html")
        with open(path, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "v2")

    def test_delete_missing_page_is_idempotent(self):
        status, doc = self._call("POST", "/api/landing/pages",
                                 {"op": "delete", "name": "nope.html"})
        self.assertEqual(status, 200, doc)
        self.assertFalse(doc["deleted"])

    def test_template_copy(self):
        status, doc = self._call("POST", "/api/landing/pages",
                                 {"name": "blog.html", "template": "blog"})
        self.assertEqual(status, 200, doc)
        path = os.path.join(self.tmp, "landing", "blog.html")
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        self.assertGreater(len(text), 1000)
        self.assertNotIn("http://", text)
        self.assertNotIn("https://", text)
        status, doc = self._call("POST", "/api/landing/pages",
                                 {"name": "x.html", "template": "../etc/passwd"})
        self.assertEqual(status, 400, doc)


class PageSecurityTest(LandingTestBase):
    """拒绝：目录穿越 / 非法后缀 / 隐藏文件 / 超大单文件 / 总量超限。"""

    def assert_bad(self, name, content="x", expect=(400,), **kw):
        status, doc = self._call("POST", "/api/landing/pages",
                                 dict({"name": name, "content": content}, **kw))
        self.assertIn(status, expect, doc)
        return doc

    def test_traversal_names_rejected(self):
        for name in ("../etc/passwd", "..%2fetc", "a/../../b.html",
                     "sub/dir.html", "\\evil.html", ".hidden.html",
                     "file\0.html"):
            self.assert_bad(name)

    def test_bad_extension_rejected(self):
        for name in ("shell.sh", "x.php", "x.exe", "x.json", "x.jpeg"):
            doc = self.assert_bad(name)
            self.assertEqual(doc["code"], "bad_request")

    def test_allowed_extensions(self):
        for name in ("a.html", "b.htm", "c.css", "d.js", "e.svg", "f.htm"):
            status, doc = self._page(name=name)
            self.assertEqual(status, 200, (name, doc))
        # .ico 是二进制：必须走 content_b64，不许把乱码塞进字符串
        status, doc = self._call("POST", "/api/landing/pages", {
            "name": "f.ico",
            "content_b64": "AAABAAEAEBAAAAEAIABoBAAAFgAAACgAAAAQAAAAIAAAAAEAIAAAAAAAAAQA"})
        self.assertEqual(status, 200, doc)

    def test_single_file_too_large(self):
        big = "x" * (self.landing.MAX_FILE_BYTES + 1)
        doc = self.assert_bad("big.html", content=big, expect=(413,))
        self.assertEqual(doc["code"], "too_large")
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "landing", "big.html")))

    def test_total_quota(self):
        old = self.landing.MAX_TOTAL_BYTES
        self.landing.MAX_TOTAL_BYTES = 200
        try:
            status, _ = self._call("POST", "/api/landing/pages",
                                   {"name": "a.html", "content": "x" * 150})
            self.assertEqual(status, 200)
            doc = self.assert_bad("b.html", content="y" * 150, expect=(413,))
            self.assertEqual(doc["code"], "quota_exceeded")
        finally:
            self.landing.MAX_TOTAL_BYTES = old

    def test_binary_requires_base64(self):
        status, doc = self._call("POST", "/api/landing/pages",
                                 {"name": "p.png", "content": "not-bytes"})
        self.assertEqual(status, 400, doc)
        import base64
        status, doc = self._call("POST", "/api/landing/pages", {
            "name": "p.png",
            "content_b64": base64.b64encode(b"\x89PNG\r\n\x1a\n").decode()})
        self.assertEqual(status, 200, doc)

    def test_client_role_denied(self):
        self.CONFIG.role = "client"
        status, doc = self._page()
        self.assertEqual(status, 403, doc)
        self.assertEqual(doc["code"], "role_denied")


class ServiceLifecycleTest(LandingTestBase):
    """单例服务：启停幂等、只监听回环、Host 选页、默认页、无目录列表、访问日志。"""

    def test_start_is_idempotent_and_singleton(self):
        port = _free_port()
        self._page(name="a.html", content="A-PAGE")
        status, first = self._start(port)
        self.assertEqual(status, 200, first)
        self.assertTrue(first["started"])
        self.assertFalse(first["already_running"])
        self.assertEqual(first["port"], port)
        self.assertEqual(first["bind"], "127.0.0.1:%d" % port)

        status, second = self._start(port)
        self.assertEqual(status, 200, second)
        self.assertFalse(second["started"])
        self.assertTrue(second["already_running"])
        self.assertEqual(second["port"], port)

        status, st = self._call("GET", "/api/landing/status")
        self.assertTrue(st["running"])
        self.assertEqual(st["bind"], "127.0.0.1:%d" % port)
        self.assertGreaterEqual(st["page_count"], 1)

        status, out = self._call("POST", "/api/landing/stop")
        self.assertEqual(status, 200)
        self.assertTrue(out["stopped"])
        status, out = self._call("POST", "/api/landing/stop")
        self.assertFalse(out["stopped"])          # 幂等
        status, st = self._call("GET", "/api/landing/status")
        self.assertFalse(st["running"])

    def test_serves_page_by_path_and_host(self):
        port = _free_port()
        self._page(name="index.html", content="<html>ROOT-PAGE</html>")
        self._page(name="landing.html", content="<html>HOST-PAGE</html>",
                   hosts=["example.com"])
        self._page(name="app.css", content="body{color:red}")
        self._start(port)

        status, body, hdrs = self._http(port, "/index.html")
        self.assertEqual(status, 200)
        self.assertIn(b"ROOT-PAGE", body)
        self.assertEqual(hdrs["content-type"], "text/html; charset=utf-8")
        self.assertNotIn("python", hdrs.get("server", "").lower())

        # Host 头选页：同一个服务、同一个端口
        status, body, _ = self._http(port, "/", host="example.com")
        self.assertEqual(status, 200)
        self.assertIn(b"HOST-PAGE", body)

        # 未匹配的域名 → 通用 index.html（同一个服务兜底，不是 404）
        status, body, _ = self._http(port, "/", host="unknown.example")
        self.assertEqual(status, 200)
        self.assertIn(b"ROOT-PAGE", body)

        # 静态资源类型
        status, body, hdrs = self._http(port, "/app.css")
        self.assertEqual(status, 200)
        self.assertEqual(hdrs["content-type"], "text/css; charset=utf-8")
        self.assertIn(b"color:red", body)

        # HEAD 不带 body
        status, body, hdrs = self._http(port, "/index.html", method="HEAD")
        self.assertEqual(status, 200)
        self.assertEqual(body, b"")
        self.assertGreater(int(hdrs.get("content-length", "0")), 0)

        # 非 GET/HEAD → 405
        status, body, _ = self._http(port, "/", method="POST")
        self.assertEqual(status, 405)

    def test_host_directory_convention(self):
        port = _free_port()
        d = os.path.join(self.tmp, "landing", "docs.example.com")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "index.html"), "w", encoding="utf-8") as fh:
            fh.write("<html>HOSTDIR-PAGE</html>")
        self._start(port)
        status, body, _ = self._http(port, "/", host="docs.example.com")
        self.assertEqual(status, 200)
        self.assertIn(b"HOSTDIR-PAGE", body)

    def test_no_directory_listing_and_no_traversal(self):
        port = _free_port()
        self._page(name="secret-a.html", content="AAA")
        self._page(name="secret-b.html", content="BBB")
        self._start(port)

        # "/" 没有 index.html → 默认页，绝不列出目录里的文件名
        status, body, _ = self._http(port, "/")
        self.assertEqual(status, 200)
        self.assertNotIn(b"secret-a.html", body)
        self.assertNotIn(b"secret-b.html", body)
        self.assertIn(b"Welcome", body)

        # 编码过的穿越：不许读到 /etc/passwd
        status, body, _ = self._http(port, "/%2e%2e/%2e%2e/etc/passwd")
        self.assertEqual(status, 200)
        self.assertNotIn(b"root:", body)
        self.assertIn(b"Welcome", body)

        # 未匹配路径也是默认页（不 404 暴露空壳）
        status, body, _ = self._http(port, "/does-not-exist")
        self.assertEqual(status, 200)
        self.assertIn(b"Welcome", body)

    def test_access_log_goes_to_oplog_not_file(self):
        port = _free_port()
        self._page()
        self._start(port)
        for _ in range(3):
            self._http(port, "/index.html", host="example.com")
        rows = self.db.q("SELECT * FROM oplog WHERE kind='landing'")
        self.assertEqual(len(rows), 3)
        row = dict(rows[0])
        self.assertEqual(row["action"], "landing.access")
        self.assertIn("example.com", row["params"])
        self.assertNotIn(self.tmp, json.dumps(dict(rows[0])))

    def test_occupied_port_is_avoided_not_fatal(self):
        """首选端口被占不再直接 409：自动在 +1..+9 内回避并如实说明。

        （"整段 + 临时端口都失败才报错"由 ``test_landing_port.py`` 覆盖。）
        """
        port = _free_port()
        blocker = socket.socket()
        blocker.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        blocker.bind(("127.0.0.1", port))
        blocker.listen(1)
        try:
            status, doc = self._start(port)
            self.assertEqual(status, 200, doc)
            self.assertTrue(doc["fallback_used"])
            self.assertEqual(doc["requested"], port)
            self.assertNotEqual(doc["bound"], port)
            self.assertEqual(doc["port_source"], "fallback")
            self.assertIn("已自动回避", doc.get("reason", ""))
        finally:
            blocker.close()
            self.landing.reset()


class UseForNodeTest(LandingTestBase):
    """``use-for-node``：节点已存在 → 409 需要重建；不存在 → 只给建节点参数。"""

    def setUp(self):
        super().setUp()
        self.port = _free_port()
        self.landing._db = self.db
        from pcc.prefs import set_setting
        set_setting(self.db, self.landing.SETTING_PORT, str(self.port))
        self._page(name="index.html", content="<html>DECOY</html>")
        kctl = os.path.join(self.tmp, "fake-kctl.sh")
        with open(kctl, "w", encoding="utf-8") as fh:
            fh.write("""#!/usr/bin/env bash
printf '%s\\n' '{"ok":true,"code":"OK","message":"nodes","data":{"node_count":1,"nodes":[{"id":"x-vless-1","tag":"x-vless-1","protocol":"vless"}]},"meta":{"schema":1,"project":"xray"}}'
exit 0
""")
        os.chmod(kctl, 0o755)
        os.environ["PCC_KERNEL_XRAY_KCTL"] = kctl

    def test_existing_node_asks_for_rebuild_not_fake_success(self):
        status, doc = self._call("POST", "/api/landing/use-for-node",
                                 {"project": "xray", "node": "x-vless-1",
                                  "page": "index.html"})
        self.assertEqual(status, 409, doc)
        self.assertEqual(doc["code"], "recreate_required")
        detail = doc["detail"]
        self.assertTrue(detail["needs_recreate"])
        self.assertFalse(detail["applied"])
        self.assertTrue(detail["node_exists"])
        self.assertEqual(detail["port"], self.port)
        self.assertIn("重建", doc["message"])
        # 静态服务确实被确保在跑（这一步是真做了的）
        st = self.landing.status(self.db)
        self.assertTrue(st["running"])
        self.assertEqual(st["port"], self.port)

    def test_missing_node_returns_create_hint(self):
        status, doc = self._call("POST", "/api/landing/use-for-node",
                                 {"project": "xray", "node": "x-new",
                                  "page": "index.html",
                                  "hosts": ["example.com"]})
        self.assertEqual(status, 200, doc)
        self.assertTrue(doc["ok"])
        self.assertFalse(doc["needs_recreate"])
        self.assertFalse(doc["applied"])
        self.assertEqual(doc["create"]["params"]["fallback_dest"], str(self.port))
        table = self.landing.routes(self.db)
        self.assertEqual(table.get("example.com"), "index.html")

    def test_unknown_project_rejected(self):
        status, doc = self._call("POST", "/api/landing/use-for-node",
                                 {"project": "mihomo", "node": "x"})
        self.assertEqual(status, 400, doc)
        self.assertIn("xray", doc["message"])

    def test_unknown_page_rejected(self):
        status, doc = self._call("POST", "/api/landing/use-for-node",
                                 {"project": "xray", "node": "x-new",
                                  "page": "../etc/passwd"})
        self.assertEqual(status, 400, doc)


class FetchPageTest(LandingTestBase):
    """从 URL 添加网页：只允许 https 公网地址；失败说清原因。"""

    def setUp(self):
        super().setUp()
        self._orig_get = self.landing._http_get_checked

    def tearDown(self):
        self.landing._http_get_checked = self._orig_get
        super().tearDown()

    def _fake(self, responses):
        seq = list(responses)

        def get(url):
            item = seq.pop(0) if len(seq) > 1 else seq[0]
            if isinstance(item, Exception):
                raise item
            return item
        self.landing._http_get_checked = get

    def _fetch(self, url, name=None):
        body = {"url": url}
        if name is not None:
            body["name"] = name
        return self._call("POST", "/api/landing/pages/fetch", body)

    def test_rejects_non_https(self):
        for url in ("http://example.com/", "file:///etc/passwd",
                    "data:text/html,<html></html>", "ftp://example.com/a"):
            status, doc = self._fetch(url, "x.html")
            self.assertEqual(status, 400, (url, doc))
            self.assertIn("https", doc["message"])

    def test_rejects_private_and_loopback(self):
        for url in ("https://127.0.0.1/", "https://127.1.2.3/",
                    "https://10.0.0.1/", "https://192.0.2.20/",
                    "https://[::1]/", "https://169.254.169.254/latest/meta-data/"):
            status, doc = self._fetch(url, "x.html")
            self.assertEqual(status, 400, (url, doc))
            self.assertEqual(doc["code"], "blocked_address", (url, doc))

    def test_success_writes_page_and_returns_hash(self):
        self._fake([(200, {"content-type": "text/html; charset=utf-8"},
                     b"<html><body>FETCHED-PAGE</body></html>")])
        status, doc = self._fetch("https://example.com/", "promo.html")
        self.assertEqual(status, 200, doc)
        self.assertEqual(doc["page"], "promo.html")
        self.assertEqual(doc["bytes"], 38)
        self.assertEqual(len(doc["sha256"]), 64)
        path = os.path.join(self.tmp, "landing", "promo.html")
        with open(path, "rb") as fh:
            self.assertIn(b"FETCHED-PAGE", fh.read())

    def test_default_name_derived_and_sanitized(self):
        self._fake([(200, {"content-type": "text/html"}, b"<html>ok</html>")])
        status, doc = self._fetch("https://example.com/landing/demo")
        self.assertEqual(status, 200, doc)
        self.assertEqual(doc["page"], "demo.html")
        status, doc = self._fetch("https://example.com/a/My%20Page", "My Page")
        self.assertEqual(status, 400, doc)       # 显式 name 非法就拒，不自作聪明

    def test_redirects_followed_with_https_only(self):
        self._fake([
            (302, {"location": "https://cdn.example.org/final.html"}, b""),
            (200, {"content-type": "text/html"}, b"<html>REDIRECTED</html>"),
        ])
        status, doc = self._fetch("https://example.com/start", "r.html")
        self.assertEqual(status, 200, doc)
        self.assertEqual(doc["url"], "https://cdn.example.org/final.html")

        # 重定向到 http → 400，不跟随
        self._fake([(302, {"location": "http://example.com/down"}, b"")])
        status, doc = self._fetch("https://example.com/start", "r2.html")
        self.assertEqual(status, 400, doc)
        self.assertIn("https", doc["message"])

    def test_too_many_redirects(self):
        self._fake([(302, {"location": "https://example.com/loop"}, b"")])
        status, doc = self._fetch("https://example.com/start", "r3.html")
        self.assertEqual(status, 400, doc)
        self.assertEqual(doc["code"], "too_many_redirects")

    def test_not_html_rejected(self):
        self._fake([(200, {"content-type": "image/png"}, b"\x89PNG\r\n")])
        status, doc = self._fetch("https://example.com/logo.png", "x.html")
        self.assertEqual(status, 400, doc)
        self.assertEqual(doc["code"], "not_html")
        self.assertIn("image/png", doc["message"])

        self._fake([(200, {}, b"not a web page at all")])
        status, doc = self._fetch("https://example.com/x", "y.html")
        self.assertEqual(status, 400, doc)
        self.assertEqual(doc["code"], "not_html")

    def test_http_error_and_oversize(self):
        self._fake([(404, {"content-type": "text/html"}, b"<html>nope</html>")])
        status, doc = self._fetch("https://example.com/missing", "m.html")
        self.assertEqual(status, 502, doc)
        self.assertIn("404", doc["message"])

        big = b"<html>" + b"x" * (self.landing.MAX_FILE_BYTES + 1)
        self._fake([(200, {"content-type": "text/html"}, big)])
        status, doc = self._fetch("https://example.com/big", "big.html")
        self.assertEqual(status, 413, doc)
        self.assertEqual(doc["code"], "too_large")


class BindTest(LandingTestBase):
    """一个服务按 Host / 路径前缀选页面；换页不重启服务。"""

    def setUp(self):
        super().setUp()
        self._page(name="a.html", content="<html>PAGE-A</html>")
        self._page(name="b.html", content="<html>PAGE-B</html>")

    def _bind(self, **kw):
        return self._call("POST", "/api/landing/bind", kw)

    def test_host_bind_and_rebind_returns_replaced(self):
        status, doc = self._bind(page="a.html", host="example.com")
        self.assertEqual(status, 200, doc)
        self.assertEqual(doc["replaced"], "")
        status, doc = self._bind(page="b.html", host="example.com")
        self.assertEqual(status, 200, doc)
        self.assertEqual(doc["replaced"], "a.html")
        status, doc = self._call("GET", "/api/landing/bindings")
        self.assertEqual(status, 200)
        self.assertEqual(doc["hosts"]["example.com"], "b.html")
        page = [p for p in doc["pages"] if p["page"] == "b.html"][0]
        self.assertEqual(page["hosts"], ["example.com"])
        self.assertEqual(len(page["sha256"]), 64)

    def test_path_bind_and_unbind(self):
        status, doc = self._bind(page="a.html", path="/promo")
        self.assertEqual(status, 200, doc)
        self.assertEqual(doc["path"], "/promo")
        status, doc = self._bind(page="a.html", path="promo/")
        self.assertEqual(status, 200, doc)
        self.assertEqual(doc["replaced"], "a.html")
        status, doc = self._bind(page="", path="/promo")
        self.assertEqual(status, 200, doc)
        self.assertEqual(doc["replaced"], "a.html")
        self.assertEqual(self.landing.paths(self.db), {})

    def test_bind_validation(self):
        status, doc = self._bind(page="a.html")
        self.assertEqual(status, 400, doc)              # host/path 都没给
        status, doc = self._bind(page="a.html", host="example.com", path="/p")
        self.assertEqual(status, 400, doc)              # 只能给一个
        status, doc = self._bind(page="a.html", path="promo")
        self.assertEqual(status, 200, doc)              # 自动补前导 /
        self.assertEqual(doc["path"], "/promo")
        self._bind(page="", path="/promo")
        status, doc = self._bind(page="a.html", path="/../etc")
        self.assertEqual(status, 400, doc)
        status, doc = self._bind(page="missing.html", host="example.com")
        self.assertEqual(status, 404, doc)
        status, doc = self._bind(page="../x.html", host="example.com")
        self.assertEqual(status, 400, doc)

    def test_serving_uses_path_prefix_then_host(self):
        self._bind(page="a.html", path="/promo")
        self._bind(page="b.html", host="example.com")
        port = _free_port()
        self._start(port)
        status, body, _ = self._http(port, "/promo")
        self.assertEqual(status, 200)
        self.assertIn(b"PAGE-A", body)
        status, body, _ = self._http(port, "/promo/deep/link")
        self.assertEqual(status, 200)
        self.assertIn(b"PAGE-A", body)
        status, body, _ = self._http(port, "/", host="example.com")
        self.assertEqual(status, 200)
        self.assertIn(b"PAGE-B", body)
        # 未绑定的路径 → 默认页（仍不 404）
        status, body, _ = self._http(port, "/other")
        self.assertEqual(status, 200)
        self.assertIn(b"Welcome", body)


class StatusCardTest(LandingTestBase):
    """Web 卡片要的字段：bind / pages(hosts,paths) / 请求计数 / 最后错误。"""

    def test_status_fields_while_stopped(self):
        self._page(name="index.html", content="<html>X</html>")
        status, doc = self._call("GET", "/api/landing/status")
        self.assertEqual(status, 200, doc)
        self.assertFalse(doc["running"])
        self.assertEqual(doc["bind"], "127.0.0.1:%d" % self.landing.DEFAULT_PORT)
        self.assertIn("reason", doc)
        page = doc["pages"][0]
        for field in ("page", "bytes", "sha256", "hosts", "paths"):
            self.assertIn(field, page)
        self.assertGreater(page["bytes"], 0)
        self.assertEqual(len(page["sha256"]), 64)
        self.assertEqual(doc["requests_total"], 0)
        self.assertEqual(doc["last_request_at"], 0.0)
        self.assertEqual(doc["last_error"], "")

    def test_status_counts_requests(self):
        port = _free_port()
        self._page()
        self._start(port)
        self._http(port, "/")
        self._http(port, "/?x=1")
        status, doc = self._call("GET", "/api/landing/status")
        self.assertGreaterEqual(doc["requests_total"], 2)
        self.assertGreater(doc["last_request_at"], 0)
        self.assertEqual(doc["last_error"], "")


class McpToolsTest(LandingTestBase):
    """MCP：status/pages 只读、start 只写且必须回显。"""

    def test_tools_registered_with_right_scopes(self):
        from pcc import api_mcp, mcp
        api_mcp._register_read_only_tools()
        for name in ("pcc.landing.status", "pcc.landing.pages"):
            spec = api_mcp.TOOLS[name]
            self.assertEqual(spec["scope"], mcp.SCOPE_RO)
            self.assertEqual(spec["roles"], ("server",))
        spec = api_mcp.TOOLS["pcc.landing.start"]
        self.assertEqual(spec["scope"], mcp.SCOPE_RW)
        self.assertTrue(spec["confirm"])

    def test_status_and_pages_are_read_only(self):
        from pcc import mcp_tools as T
        self._page(name="index.html", content="X")
        ctx = self._ctx()
        st = T.landing_status(ctx, {}, {})
        self.assertFalse(st["running"])
        pages = T.landing_pages(ctx, {}, {})
        self.assertIn("index.html", [p["page"] for p in pages["pages"]])
        self.assertIn("blog", pages["templates"])

    def test_start_requires_echo_and_is_idempotent(self):
        from pcc import mcp_tools as T
        from pcc.util import ApiError
        from pcc.prefs import set_setting
        port = _free_port()
        set_setting(self.db, self.landing.SETTING_PORT, str(port))
        ctx = self._ctx()
        with self.assertRaises(ApiError) as cm:
            T.landing_start(ctx, {"confirm": "landing:start:1"}, {})
        self.assertEqual(cm.exception.status, 400)

        out = T.landing_start(ctx, {"confirm": "landing:start:%d" % port}, {})
        self.assertEqual(out["port"], port)
        self.assertTrue(out["running"])
        again = T.landing_start(ctx, {"confirm": "landing:start:%d" % port}, {})
        self.assertTrue(again["already_running"])


if __name__ == "__main__":
    unittest.main()
