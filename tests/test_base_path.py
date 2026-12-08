"""子路径挂载（`PCC_BASE_PATH=/pcc`）的端到端测试。

这套测试守的是"PCC 放到宿主站点的子路径后面"这条真实部署路径。历史缺口
（本次修复）：HTTP 路由剥了前缀，**WebSocket 升级没剥** —— 反代不剥前缀时
页面能开、网页终端 404；另一个缺口是 ws 路径/订阅链接没带前缀。

覆盖：
  1. HTTP API 挂在 /pcc/api/... 下（未带前缀的直连仍兼容）
  2. 静态资源：index.html 的 <base href> 被改写成 /pcc/，assets 在 /pcc/ 下 200
  3. SPA 深链（/pcc/cores）刷新走 index.html 回退
  4. WebSocket 升级跟随前缀，且反代改写 Host 时 Origin 校验不误杀
  5. Cookie 的 Path=/pcc/
  6. 订阅对外地址带前缀（且不重复拼）
  7. 按 IP 的登录失败限速 + 审计
"""
from __future__ import annotations

import base64
import json
import os
import socket
import struct
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

BASE = "/pcc"

DEMO_SCRIPT = r"""#!/bin/bash
echo "demo ready"
read x || true
echo "got $x"
"""

DEMO_MANIFEST = {
    "manifest_version": 1,
    "project": {
        "id": "demo", "kind": "kernel", "name": "Demo",
        "repository": "https://example.invalid/demo", "summary": "base path demo",
        "roles": {"server": {"supported": True, "install_dir": "/tmp",
                             "config_path": "/tmp", "service_name": "",
                             "protocols": ["demo"]},
                  "client": {"supported": False, "protocols": []}},
        "capabilities": {}, "version_detection": {},
        "protocols": {"server": ["demo"], "client": []},
    },
    "actions": [{
        "id": "node.create", "title": "Demo menu", "role": "server",
        "group": "nodes", "risk": "low", "confidence": "verified", "params": {},
        "exec": {"kind": "pty", "path": "", "args": [], "steps": [], "env": {},
                 "initial_wait": 0.5},
    }],
}


#: 进入本模块前 sys.modules 里的 main / pcc.* 快照。
#: 全量 discover 时**其它测试模块在 import 阶段就已经拿到了这些模块对象**，
#: 我们在 setUpClass 里删掉重导入后如果不还原，那些模块手里的旧对象与新对象
#: 会指向两份不同的 CONFIG（数据目录不同）—— 后面的测试就会莫名其妙地读写
#: 到别人的临时库（实测：kernel_upgrade / egress_system / manifests 等模块
#: 会因此失败）。所以 teardown 必须把快照原样放回去。
_SAVED_MODULES: dict[str, object] = {}


def _pcc_module_names():
    return [m for m in list(sys.modules)
            if m in ("main", "pcc") or m.startswith("pcc.")]


def _reset_modules() -> None:
    """清掉 main / pcc.* 的模块缓存，让下一次 import 重新读环境变量。

    必须连 ``pcc`` 包本身一起删：只删 ``pcc.xxx`` 时，``pcc`` 包对象还留在
    sys.modules 里、且它身上的 ``role``/``config`` 属性指向**旧模块**，
    于是 ``from pcc import role`` 拿到的是上一个测试留下的角色（PCC_ROLE=''）。
    这个坑很隐蔽：单独跑本文件是绿的，全量 discover 才炸。
    """
    for mod in _pcc_module_names():
        del sys.modules[mod]


def _snapshot_modules() -> None:
    _SAVED_MODULES.clear()
    for name in _pcc_module_names():
        _SAVED_MODULES[name] = sys.modules[name]


def _restore_modules() -> None:
    """把快照放回 sys.modules（先删掉本模块新建的同名模块）。"""
    for name in _pcc_module_names():
        del sys.modules[name]
    sys.modules.update(_SAVED_MODULES)
    _SAVED_MODULES.clear()


class _MiniWSClient:
    """最小 RFC6455 客户端（客户端帧必须 mask），可自定义额外请求头。"""

    def __init__(self, port, path, cookie, extra_headers=None):
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=15)
        lines = [f"Host: 127.0.0.1:{port}", "Upgrade: websocket",
                 "Connection: Upgrade", f"Sec-WebSocket-Key: {key}",
                 "Sec-WebSocket-Version: 13"]
        if cookie:
            lines.append(f"Cookie: {cookie}")
        for k, v in (extra_headers or {}).items():
            lines.append(f"{k}: {v}")
        req = f"GET {path} HTTP/1.1\r\n" + "\r\n".join(lines) + "\r\n\r\n"
        self.sock.sendall(req.encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                break
            buf += chunk
        self.head = buf.split(b"\r\n\r\n")[0].decode("latin-1", "replace")
        self.status = int(self.head.split(" ")[1]) if self.head else 0

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


class MountedServerTests(unittest.TestCase):
    """真起一个 in-process HTTP 服务器（仅回环 + 高位端口），带 PCC_BASE_PATH=/pcc。"""

    @classmethod
    def setUpClass(cls):
        d = tempfile.mkdtemp(prefix="pcc-basepath-")
        cls.tmp = d
        script = os.path.join(d, "demo_menu.sh")
        with open(script, "w", encoding="utf-8") as fh:
            fh.write(DEMO_SCRIPT)
        os.chmod(script, 0o755)
        mandir = os.path.join(d, "manifests")
        os.makedirs(os.path.join(mandir, "projects"))
        man = json.loads(json.dumps(DEMO_MANIFEST))
        for a in man["actions"]:
            a["exec"]["path"] = script
        with open(os.path.join(mandir, "projects", "demo.json"), "w",
                  encoding="utf-8") as fh:
            json.dump(man, fh)

        cls._env_backup = dict(os.environ)
        os.environ.update(PCC_DATA_DIR=d, PCC_ETC_DIR=os.path.join(d, "etc"),
                          PCC_ROOT=ROOT, PCC_MANIFESTS=mandir,
                          PCC_ROLE="server", PCC_BASE_PATH=BASE,
                          PCC_TLS_CERT="", PCC_TLS_KEY="",
                          PCC_TRUST_PROXY_HEADER="1",
                          PCC_LOGIN_IP_MAX_FAILURES="3",
                          PCC_LOGIN_IP_LOCKOUT="120")
        _snapshot_modules()
        _reset_modules()
        import main as M  # noqa: E402
        cls.M = M
        cls.ctx = M.build()
        if cls.ctx.auth.user_count() == 0:
            cls.ctx.auth.create_user("admin", "Verify-2026!x")
        app = M.build_app(cls.ctx)
        from pcc.web import _Server  # noqa: E402
        # 端口 0 = 让内核挑一个空闲端口：固定端口在全量 discover（多进程/并发跑）
        # 时会被抢占，表现是 setUpClass 里 RemoteDisconnected，极难排查。
        cls.srv = _Server(("127.0.0.1", 0), app)
        cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        time.sleep(0.4)
        st, body, ck = cls._post(f"{BASE}/api/auth/login",
                                 {"username": "admin", "password": "Verify-2026!x"})
        assert st == 200, (st, body)
        cls.csrf = body["csrf"]
        # 登录响应先发「清理旧名/旧 Path」的 Set-Cookie，再发会话；按名字取会话那条。
        sess = next(c for c in ck if c.startswith("pcc_session_v2=")
                    and "Max-Age=0" not in c)
        cls.cookie = sess.split(";")[0]
        st, host, _ = cls._post(f"{BASE}/api/hosts",
                                {"name": "localbox", "address": "127.0.0.1"},
                                cls.cookie, cls.csrf)
        assert st == 200, (st, host)
        cls.host_id = host["id"]

    _ENV_KEYS = ("PCC_DATA_DIR", "PCC_ETC_DIR", "PCC_ROOT", "PCC_MANIFESTS",
                 "PCC_ROLE", "PCC_BASE_PATH", "PCC_TLS_CERT", "PCC_TLS_KEY",
                 "PCC_TRUST_PROXY_HEADER", "PCC_LOGIN_IP_MAX_FAILURES",
                 "PCC_LOGIN_IP_LOCKOUT")

    # ------------------------------------------------------------------ helpers
    @classmethod
    def _post(cls, path, body=None, cookie=None, csrf=None, headers=None):
        req = urllib.request.Request(
            f"http://127.0.0.1:{cls.port}{path}", method="POST",
            data=(json.dumps(body).encode() if body is not None else None))
        req.add_header("Content-Type", "application/json")
        if cookie:
            req.add_header("Cookie", cookie)
        if csrf:
            req.add_header("X-CSRF-Token", csrf)
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status, json.loads(r.read() or b"{}"), \
                    (r.headers.get_all("Set-Cookie") or [])
        except urllib.error.HTTPError as e:
            try:
                payload = json.loads(e.read() or b"{}")
            except Exception:  # noqa: BLE001
                payload = {}
            return e.code, payload, []

    @classmethod
    def _get(cls, path, cookie=None, headers=None):
        req = urllib.request.Request(f"http://127.0.0.1:{cls.port}{path}")
        if cookie:
            req.add_header("Cookie", cookie)
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status, r.read(), dict(r.headers)
        except urllib.error.HTTPError as e:
            return e.code, e.read(), dict(e.headers)

    # ------------------------------------------------------------- ① HTTP 路由
    def test_api_under_base_path(self):
        st, raw, _ = self._get(f"{BASE}/api/health")
        self.assertEqual(st, 200)
        body = json.loads(raw)
        self.assertEqual(body["base_path"], BASE)

    def test_api_without_prefix_still_works_for_direct_access(self):
        """反代剥前缀（方式 B）时上游收到的就是 /api/...，不能因此 404。"""
        st, raw, _ = self._get("/api/health")
        self.assertEqual(st, 200)
        self.assertNotIn("no route", raw.decode("utf-8", "replace"))

    def test_no_hardcoded_api_path_outside_mount(self):
        """挂在 /pcc 下时，/pcc/api/... 必须可路由，而未挂载的 /api/... 是兼容路径。"""
        st, body, _ = self._post(f"{BASE}/api/auth/login",
                                 {"username": "admin", "password": "wrong-pass-x"})
        self.assertEqual(st, 401, body)
        self.assertEqual(body["error"]["code"], "unauthorized")

    # ------------------------------------------------------------ ② 静态资源
    def test_index_html_rewrites_base_href(self):
        st, raw, headers = self._get(f"{BASE}/")
        self.assertEqual(st, 200)
        self.assertEqual(headers.get("Content-Type", ""), "text/html; charset=utf-8")
        html = raw.decode("utf-8")
        self.assertIn('<base href="/pcc/"', html)
        self.assertIn("./assets/", html, "vite base='./' 必须保持相对引用")

    def test_asset_served_under_base_path(self):
        assets_dir = os.path.join(ROOT, "web", "dist", "assets")
        names = sorted(n for n in os.listdir(assets_dir) if n.endswith(".js"))
        self.assertTrue(names, "web/dist/assets 为空，先 npm run build")
        st, raw, headers = self._get(f"{BASE}/assets/{names[0]}")
        self.assertEqual(st, 200)
        self.assertEqual(len(raw), os.path.getsize(os.path.join(assets_dir, names[0])))
        self.assertIn("javascript", headers.get("Content-Type", ""))

    def test_asset_urls_resolve_under_mount_via_base_href(self):
        """按浏览器的方式解析 index.html 里的相对引用：base=/pcc/ + ./assets/x.js。

        这条守的是"静态资源不会 404"：vite `base: './'` + 服务端改写
        `<base href>`，两者缺一不可（绝对 `/assets/...` 在子路径下必 404）。
        """
        import posixpath
        import re as _re
        st, raw, _h = self._get(f"{BASE}/")
        html = raw.decode("utf-8")
        self.assertEqual(st, 200)
        refs = _re.findall(r'(?:src|href)="(\./assets/[^"]+)"', html)
        self.assertTrue(refs, "index.html 必须用 ./assets/ 相对引用")
        for ref in refs:
            resolved = posixpath.normpath(f"{BASE}/{ref}")
            st2, body, _h2 = self._get(resolved)
            self.assertEqual(st2, 200, f"{ref} → {resolved} 应该是 200")
            self.assertTrue(body)

    # --------------------------------------------------------------- ③ SPA
    def test_deep_link_refresh_served_by_spa_fallback(self):
        st, raw, headers = self._get(f"{BASE}/cores")
        self.assertEqual(st, 200)
        self.assertIn("text/html", headers.get("Content-Type", ""))
        self.assertIn('<base href="/pcc/"', raw.decode("utf-8"))

    def test_deep_link_refresh_core_workspace(self):
        st, raw, _ = self._get(f"{BASE}/cores/hysteria2")
        self.assertEqual(st, 200)
        self.assertIn('<div id="root">', raw.decode("utf-8"))

    def test_unknown_asset_under_mount_is_404_not_html(self):
        """带扩展名的深链不回落 index.html，否则会返回 HTML 让浏览器报 MIME 错。"""
        st, _raw, _h = self._get(f"{BASE}/assets/nope-deadbeef.js")
        self.assertEqual(st, 404)

    # --------------------------------------------------- ④ WebSocket / 终端
    def test_pty_ws_path_carries_base_path(self):
        st, sess, _ = self._post(f"{BASE}/api/pty/sessions",
                                 {"host_id": self.host_id, "project_id": "demo",
                                  "action_id": "node.create"}, self.cookie, self.csrf)
        self.assertEqual(st, 200, sess)
        self.assertTrue(sess["ws"].startswith(f"{BASE}/api/pty/sessions/"), sess["ws"])
        sid = sess["session_id"]
        ws = _MiniWSClient(self.port, sess["ws"], self.cookie)
        try:
            self.assertTrue(ws.head.startswith("HTTP/1.1 101"), ws.head)
        finally:
            ws.close()
            self._del(f"{BASE}/api/pty/sessions/{sid}")

    def test_pty_ws_path_without_base_path_still_accepted(self):
        """方式 B（反代剥前缀）下，ws 路径也可能不带前缀；两种都要能连。"""
        st, sess, _ = self._post(f"{BASE}/api/pty/sessions",
                                 {"host_id": self.host_id, "project_id": "demo",
                                  "action_id": "node.create"}, self.cookie, self.csrf)
        self.assertEqual(st, 200, sess)
        tail = sess["ws"][len(BASE):]
        ws = _MiniWSClient(self.port, tail, self.cookie)
        try:
            self.assertTrue(ws.head.startswith("HTTP/1.1 101"), ws.head)
        finally:
            ws.close()
            self._del(f"{BASE}/api/pty/sessions/{sess['session_id']}")

    def test_pty_ws_origin_accepts_forwarded_host(self):
        """反代把 Host 改写成上游地址时，Origin 是宿主域名 —— 不能误判 403。"""
        st, sess, _ = self._post(f"{BASE}/api/pty/sessions",
                                 {"host_id": self.host_id, "project_id": "demo",
                                  "action_id": "node.create"}, self.cookie, self.csrf)
        self.assertEqual(st, 200, sess)
        ws = _MiniWSClient(self.port, sess["ws"], self.cookie,
                           {"Origin": "https://cc.example.com",
                            "Host": "127.0.0.1", "X-Forwarded-Host": "cc.example.com"})
        try:
            # 这里 Host 由客户端写死，服务器按 X-Forwarded-Host 采信
            self.assertTrue(ws.head.startswith("HTTP/1.1 101"),
                            f"origin 被误杀：{ws.head}")
        finally:
            ws.close()
            self._del(f"{BASE}/api/pty/sessions/{sess['session_id']}")

    def test_pty_ws_foreign_origin_rejected(self):
        st, sess, _ = self._post(f"{BASE}/api/pty/sessions",
                                 {"host_id": self.host_id, "project_id": "demo",
                                  "action_id": "node.create"}, self.cookie, self.csrf)
        self.assertEqual(st, 200, sess)
        ws = _MiniWSClient(self.port, sess["ws"], self.cookie,
                           {"Origin": "https://evil.example.net"})
        try:
            self.assertTrue(ws.head.startswith("HTTP/1.1 403"), ws.head)
        finally:
            ws.close()
            self._del(f"{BASE}/api/pty/sessions/{sess['session_id']}")

    def test_ws_upgrade_without_upgrade_header_reports_404_not_hang(self):
        """反代漏配 Upgrade 时，请求退化成普通 GET：必须给出明确 404，不能挂住。"""
        st, sess, _ = self._post(f"{BASE}/api/pty/sessions",
                                 {"host_id": self.host_id, "project_id": "demo",
                                  "action_id": "node.create"}, self.cookie, self.csrf)
        self.assertEqual(st, 200, sess)
        st, raw, _ = self._get(sess["ws"], cookie=self.cookie)
        self.assertEqual(st, 404)
        self.assertIn("no route", raw.decode("utf-8", "replace"))
        self._del(f"{BASE}/api/pty/sessions/{sess['session_id']}")

    # ---------------------------------------------------------------- ⑤ Cookie
    def test_session_cookie_path_is_base_path(self):
        st, _body, ck = self._post(f"{BASE}/api/auth/login",
                                   {"username": "admin", "password": "Verify-2026!x"})
        self.assertEqual(st, 200)
        self.assertTrue(ck, "登录必须下发 Set-Cookie")
        # 登录响应现在会先发若干条「清理旧名/旧 Path」的 Set-Cookie，再发会话；
        # 所以断言会话那条（按 Cookie 名找），不能假设它是第一条。
        sess = [c for c in ck if c.startswith("pcc_session_v2=")
                and "Max-Age=0" not in c]
        self.assertTrue(sess, ck)
        self.assertIn("Path=/pcc/", sess[0], sess[0])
        self.assertIn("HttpOnly", sess[0])
        self.assertIn("SameSite=Lax", sess[0])

    # ------------------------------------------------------------ ⑦ IP 限速
    def test_ip_rate_limit_locks_after_threshold_and_audits(self):
        from pcc.config import CONFIG
        self.assertEqual(int(CONFIG.login_ip_max_failures), 3)
        ip = "203.0.113.9"
        for _ in range(3):
            with self.assertRaises(Exception):
                self.ctx.auth.login("admin", "definitely-wrong", ip, "test")
        # 第 4 次：直接被 IP 锁拒绝（即使用正确密码也不行 —— 锁的是来源 IP）
        with self.assertRaises(Exception) as cm:
            self.ctx.auth.login("admin", "Verify-2026!x", ip, "test")
        err = cm.exception
        self.assertEqual(getattr(err, "status", None), 429)
        self.assertEqual(getattr(err, "code", None), "ip_locked")
        self.assertGreater(self.ctx.auth.ip_lock_remaining(ip), 0)
        row = self.ctx.db.q1(
            "SELECT COUNT(*) AS n FROM audit WHERE action='auth.login.ip_locked' "
            "AND ip=? AND result='failed'", (ip,))
        self.assertGreaterEqual(int(row["n"]), 1, "锁定必须写审计")

    def test_unknown_users_are_counted_per_ip_too(self):
        """未知用户名没有 users 行可锁 —— 只能靠 IP 计数拦住撞库。"""
        ip = "198.51.100.7"
        for i in range(3):
            with self.assertRaises(Exception):
                self.ctx.auth.login(f"ghost{i}", "whatever", ip, "test")
        with self.assertRaises(Exception) as cm:
            self.ctx.auth.login("ghost-final", "whatever", ip, "test")
        self.assertEqual(getattr(cm.exception, "code", None), "ip_locked")

    def test_successful_login_clears_ip_counter(self):
        ip = "198.51.100.20"
        for _ in range(2):
            with self.assertRaises(Exception):
                self.ctx.auth.login("admin", "nope-nope", ip, "test")
        self.ctx.auth.login("admin", "Verify-2026!x", ip, "test")
        self.assertEqual(self.ctx.auth.ip_lock_remaining(ip), 0)
        row = self.ctx.db.q1("SELECT COUNT(*) AS n FROM login_failures WHERE ip=?", (ip,))
        self.assertEqual(int(row["n"]), 0)

    @classmethod
    def _del(cls, path):
        req = urllib.request.Request(f"http://127.0.0.1:{cls.port}{path}",
                                     method="DELETE")
        req.add_header("Cookie", cls.cookie)
        req.add_header("X-CSRF-Token", cls.csrf)
        try:
            urllib.request.urlopen(req, timeout=10).read()
        except Exception:  # noqa: BLE001
            pass


def tearDownModule():
    """本模块跑完后把环境变量与模块缓存还原，别把临时数据目录留给后面的测试。

    必须放在模块级：模块内的用例共享同一个 App/答案实例（同一个 CONFIG 对象），
    类级 teardown 会提前把 pcc 模块删掉，后面的类就拿到另一个 CONFIG —— 那才是
    "单独跑绿、全量跑红"的经典来源。
    """
    try:
        MountedServerTests.srv.shutdown()
    except Exception:  # noqa: BLE001
        pass
    backup = getattr(MountedServerTests, "_env_backup", {})
    for k in MountedServerTests._ENV_KEYS:
        if backup.get(k) is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = backup[k]
    _restore_modules()


class XFPPrefixTests(unittest.TestCase):
    """方式 B：反代**剥前缀** + 传 ``X-Forwarded-Prefix``，PCC 不设 PCC_BASE_PATH。

    没有这个头时应用永远不知道浏览器看到的前缀，生成的 <base href>、Cookie
    Path、WebSocket 路径都会指到宿主根 → 静态资源/API 全 404（已实测）。
    """

    @classmethod
    def setUpClass(cls):
        # 用**运行中实例**持有的 CONFIG 对象（不是重新 import 出来的新副本）
        cls.CONFIG = MountedServerTests.M.CONFIG
        cls.MS = MountedServerTests
        cls.port = MountedServerTests.port

    def setUp(self):
        self._saved = self.CONFIG.base_path
        self.CONFIG.base_path = ""          # 模拟"没有 PCC_BASE_PATH"

    def tearDown(self):
        self.CONFIG.base_path = self._saved

    def test_base_href_uses_forwarded_prefix(self):
        st, raw, _h = self.MS._get("/", headers={"X-Forwarded-Prefix": "/secret-xyz"})
        self.assertEqual(st, 200)
        self.assertIn('<base href="/secret-xyz/"', raw.decode("utf-8"))

    def test_without_header_root_is_still_root(self):
        st, raw, _h = self.MS._get("/")
        self.assertEqual(st, 200)
        self.assertIn('<base href="/"', raw.decode("utf-8"))

    def test_cookie_path_follows_forwarded_prefix(self):
        st, _body, ck = self.MS._post(
            "/api/auth/login",
            {"username": "admin", "password": "Verify-2026!x"},
            headers={"X-Forwarded-Prefix": "/secret-xyz"})
        self.assertEqual(st, 200)
        sess = [c for c in ck if c.startswith("pcc_session_v2=") and "Max-Age=0" not in c]
        self.assertTrue(sess, ck)
        self.assertIn("Path=/secret-xyz/", sess[0])

    def test_ws_path_carries_forwarded_prefix(self):
        st, body, ck = self.MS._post(
            "/api/auth/login",
            {"username": "admin", "password": "Verify-2026!x"},
            headers={"X-Forwarded-Prefix": "/secret-xyz"})
        self.assertEqual(st, 200)
        sess = next(c for c in ck if c.startswith("pcc_session_v2=")
                    and "Max-Age=0" not in c)
        cookie = sess.split(";")[0]
        st, sess, _ = self.MS._post(
            "/api/pty/sessions",
            {"host_id": self.MS.host_id, "project_id": "demo",
             "action_id": "node.create"},
            cookie, body["csrf"], headers={"X-Forwarded-Prefix": "/secret-xyz"})
        self.assertEqual(st, 200, sess)
        self.assertTrue(sess["ws"].startswith("/secret-xyz/api/pty/sessions/"),
                        sess["ws"])
        self.MS._del(f"/api/pty/sessions/{sess['session_id']}")

    def test_bad_prefix_value_is_ignored(self):
        for bad in ("../../etc", "http://evil/x", "/a/../b", "pcc//x"):
            st, raw, _h = self.MS._get("/", headers={"X-Forwarded-Prefix": bad})
            self.assertEqual(st, 200)
            self.assertIn('<base href="/"', raw.decode("utf-8"), bad)

    def test_spoofed_prefix_from_untrusted_peer_is_ignored(self):
        from pcc.web import request_mount

        class _Req:
            peer = "203.0.113.77"

            def header(self, name, default=""):
                return {"x-forwarded-prefix": "/evil"}.get(name.lower(), default)

        self.assertEqual(request_mount(_Req()), "")


class SubscriptionBaseUrlTests(unittest.TestCase):
    """订阅对外地址必须落在挂载前缀后面（否则发出去的链接 404）。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-suburl-")
        from pcc.db import Database
        from pcc.config import CONFIG
        self.CONFIG = CONFIG
        self.db = Database(os.path.join(self.tmp, "pcc.db"))
        self.db.init()
        self._base = CONFIG.base_path
        self._pub = CONFIG.public_base_url

        class _Ctx:
            pass

        self.ctx = _Ctx()
        self.ctx.db = self.db
        self.ctx.subscriptions = None

    def tearDown(self):
        self.CONFIG.base_path = self._base
        self.CONFIG.public_base_url = self._pub

    def test_auto_detect_keeps_mount_path(self):
        from pcc import api_sub_admin
        self.CONFIG.base_path = "/pcc"
        self.CONFIG.public_base_url = ""
        base = api_sub_admin.resolve_public_base(self.ctx)
        if base.startswith("http"):
            self.assertTrue(base.endswith("/pcc"), base)
        else:
            self.assertEqual(base, "/pcc")

    def test_public_base_url_gains_mount_once(self):
        from pcc import api_sub_admin
        self.CONFIG.base_path = "/pcc"
        self.CONFIG.public_base_url = "https://cc.example.com"
        self.assertEqual(api_sub_admin.resolve_public_base(self.ctx),
                         "https://cc.example.com/pcc")

    def test_public_base_url_not_double_prefixed(self):
        from pcc import api_sub_admin
        self.CONFIG.base_path = "/pcc"
        self.CONFIG.public_base_url = "https://cc.example.com/pcc"
        self.assertEqual(api_sub_admin.resolve_public_base(self.ctx),
                         "https://cc.example.com/pcc")

    def test_no_mount_keeps_plain_base(self):
        from pcc import api_sub_admin
        self.CONFIG.base_path = ""
        self.CONFIG.public_base_url = "https://cc.example.com"
        self.assertEqual(api_sub_admin.resolve_public_base(self.ctx),
                         "https://cc.example.com")


class SubscriptionManifestPrefixTests(unittest.TestCase):
    """订阅清单里"每一路内核"的通道地址也要带前缀（客户端会照着它去取）。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-submanifest-")
        from pcc.db import Database
        from pcc.subscriptions import SubscriptionManager
        self.db = Database(os.path.join(self.tmp, "pcc.db"))
        self.db.init()

        def _provider(kernel):
            return {"available": True, "content": "x", "format": "plain",
                    "bytes": 1, "generated_at": 0, "count": 0}

        self.mgr = SubscriptionManager(self.db, content_provider=_provider)
        res = self.mgr.create(label="t", kernels=["xray"], ttl_seconds=None,
                              max_syncs=0, created_by="test")
        self.token = res["token"]

    def test_kernel_urls_carry_prefix(self):
        data = self.mgr.manifest(self.token, ip="127.0.0.1", ua="t",
                                 method="GET", prefix="/pcc")
        urls = [k["url"] for k in data["kernels"]]
        self.assertTrue(urls)
        for u in urls:
            self.assertTrue(u.startswith("/pcc/sub/"), u)

    def test_no_prefix_keeps_old_shape(self):
        data = self.mgr.manifest(self.token, ip="127.0.0.1", ua="t", method="GET")
        for k in data["kernels"]:
            self.assertTrue(k["url"].startswith("/sub/"), k["url"])


class OriginHelperTests(unittest.TestCase):
    """Origin 白名单的纯函数测试（反代后面最常见的 403 现场）。"""

    def setUp(self):
        from pcc.config import CONFIG
        self.CONFIG = CONFIG
        self._pub = CONFIG.public_base_url

    def tearDown(self):
        self.CONFIG.public_base_url = self._pub

    @staticmethod
    def _req(headers: dict):
        class _R:
            def header(self, name, default=""):
                return headers.get(name.lower(), default)
        return _R()

    def test_forwarded_host_is_accepted(self):
        from pcc.api_pty import _origin_allowed
        req = self._req({"host": "127.0.0.1:8788",
                         "x-forwarded-host": "cc.example.com"})
        self.assertTrue(_origin_allowed("https://cc.example.com", req))

    def test_public_base_url_is_accepted(self):
        from pcc.api_pty import _origin_allowed
        self.CONFIG.public_base_url = "https://cc.example.com"
        req = self._req({"host": "127.0.0.1:8788"})
        self.assertTrue(_origin_allowed("https://cc.example.com", req))

    def test_foreign_origin_rejected(self):
        from pcc.api_pty import _origin_allowed
        req = self._req({"host": "cc.example.com"})
        self.assertFalse(_origin_allowed("https://evil.example.net", req))

    def test_loopback_origin_allowed(self):
        from pcc.api_pty import _origin_allowed
        req = self._req({"host": "127.0.0.1:8788"})
        self.assertTrue(_origin_allowed("http://localhost:5173", req))


if __name__ == "__main__":
    unittest.main()
