"""登录会话 Cookie 的回归测试（问题 1）。

守的是两条真实故障路径：

1. **同名 Cookie 多值**：浏览器允许 ``pcc_session`` 在 ``/`` 与 ``/pcc/`` 下并存
   并按 RFC 6265 §5.4 把长 Path 排前面。旧实现用 dict 收 Cookie（后写覆盖），
   等于只认最后一个 —— 旧 Path 的失效值可能覆盖新值，现象是：密码正确、
   登录接口 200、随后 ``/api/me`` 401、页面停在登录页，而隐私窗口正常。
   修法：``Request.cookie_values`` 保留全部同名值，``AuthManager`` 逐个试。

2. **Secure 旧 Cookie 无法被 http 覆盖**（真机 FireFox 161 复现，见证据目录
   /tmp/login-and-deploy/firefox-cookie-repro.json）：旧版本 https 部署写过
   ``pcc_session; Secure``，退回 http 后浏览器拒绝非安全来源覆盖它（"Leave
   Secure Cookies Alone"），登录响应 200 但 Cookie 没落地 → /api/me 401。
   服务端也删不掉它。修法：Cookie 改名 ``pcc_session_v2``（旧名继续被读取）。

这里**不起监听端口**：真 AuthManager + 真 DB + 真 App.handle，断言 HTTP 语义。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

PASSWORD = "Admin-Pass-2026!x"


class CookieParsingTests(unittest.TestCase):
    """纯解析：顺序、同名多值、空值/无等号垃圾。"""

    def test_same_name_keeps_all_values_in_header_order(self):
        from pcc.web import Request, parse_cookies_into
        req = Request()
        parse_cookies_into(req, "pcc_session_v2=first; a=1; pcc_session_v2=second; pcc_session=old")
        self.assertEqual(req.cookie_values["pcc_session_v2"], ["first", "second"])
        self.assertEqual(req.cookie_values["pcc_session"], ["old"])
        # 兼容字段仍取最后一个（旧调用方语义不变）
        self.assertEqual(req.cookies["pcc_session_v2"], "second")

    def test_malformed_parts_ignored(self):
        from pcc.web import Request, parse_cookies_into
        req = Request()
        parse_cookies_into(req, " ; =empty; good=1; also; =")
        self.assertEqual(req.cookie_values, {"good": ["1"]})


class SessionCookieRepairTests(unittest.TestCase):
    """真 DB + 真 AuthManager + 真 App/Router（进程内）。"""

    def setUp(self):
        from pcc.config import CONFIG
        self.CONFIG = CONFIG
        self.tmp = tempfile.mkdtemp(prefix="pcc-cookie-")
        self._saved = {k: getattr(CONFIG, k) for k in
                       ("role", "etc_dir", "data_dir", "state_dir", "cookie_name",
                        "cookie_name_legacy", "cookie_secure")}
        CONFIG.role = "server"
        CONFIG.etc_dir = os.path.join(self.tmp, "etc")
        CONFIG.data_dir = os.path.join(self.tmp, "data")
        CONFIG.state_dir = os.path.join(self.tmp, "data", "state")
        CONFIG.cookie_name = "pcc_session_v2"
        CONFIG.cookie_name_legacy = "pcc_session"
        CONFIG.cookie_secure = False
        CONFIG.ensure_dirs()

        from pcc import api_auth
        from pcc.auth import AuthManager
        from pcc.context import Ctx
        from pcc.db import Database
        from pcc.web import App, Router

        self.db = Database(CONFIG.db_path)
        self.db.init()
        now = 1
        self.db.insert("hosts", {
            "id": "local", "name": "local", "address": "127.0.0.1", "kind": "local",
            "transport": "local", "notes": "", "enabled": 1,
            "created_at": now, "updated_at": now,
        })
        self.auth = AuthManager(self.db)
        self.uid = self.auth.create_user("admin", PASSWORD, role="admin")
        self.ctx = Ctx(db=self.db, auth=self.auth, hub=None, reg=None, cfg=CONFIG)
        router = Router()
        api_auth.register(router, self.ctx)
        self.app = App(router, self.auth)

    def tearDown(self):
        for k, v in self._saved.items():
            setattr(self.CONFIG, k, v)

    # ------------------------------------------------------------------ helpers
    def _request(self, method: str, path: str, body=None, cookie_header: str = "",
                 csrf: str = ""):
        from pcc.web import Request, error_response, parse_cookies_into
        from pcc.util import ApiError
        req = Request()
        req.method = method
        req.path = path
        req.raw_path = path
        req.query = {}
        req.headers = {}
        req.client_ip = "127.0.0.1"
        req.body = b""
        if body is not None:
            req.body = json.dumps(body).encode()
            req.headers["content-type"] = "application/json"
        if cookie_header:
            req.headers["cookie"] = cookie_header
            parse_cookies_into(req, cookie_header)
        if csrf:
            req.headers["x-csrf-token"] = csrf
        try:
            return self.app.handle(req)
        except ApiError as e:
            return error_response(e.status, e.code, e.message, e.detail)

    @staticmethod
    def _set_cookies(resp) -> list[str]:
        return [v for k, v in resp.headers if k.lower() == "set-cookie"]

    def _login(self) -> tuple[str, str, list[str]]:
        resp = self._request("POST", "/api/auth/login",
                             {"username": "admin", "password": PASSWORD})
        self.assertEqual(resp.status, 200, resp.body)
        sid = None
        for c in self._set_cookies(resp):
            if c.startswith(self.CONFIG.cookie_name + "=") and "Max-Age=0" not in c:
                sid = c.split(";", 1)[0].split("=", 1)[1]
        self.assertTrue(sid, self._set_cookies(resp))
        return sid, resp.body["csrf"], self._set_cookies(resp)

    # ------------------------------------------------------------------ 1. 同名多值
    def test_duplicate_cookie_values_any_order_authenticates(self):
        sid, _csrf, _ = self._login()
        # 浏览器的真实顺序：具体 Path 在前、宽 Path 在后
        cases = [
            f"pcc_session_v2={sid}; pcc_session_v2=deadbeef",
            f"pcc_session_v2=deadbeef; pcc_session_v2={sid}",
            # 旧名（迁移前的会话）/ 新名混用
            f"pcc_session={sid}",
            f"pcc_session_v2=deadbeef; pcc_session={sid}",
            f"pcc_session=deadbeef; pcc_session_v2={sid}",
        ]
        for header in cases:
            with self.subTest(header=header):
                resp = self._request("GET", "/api/me", cookie_header=header)
                self.assertEqual(resp.status, 200, (header, resp.body))
                self.assertEqual(resp.body["user"]["username"], "admin")

    def test_all_invalid_values_still_401(self):
        for header in ("pcc_session_v2=deadbeef; pcc_session=deadbeef",
                       "pcc_session_v2=; pcc_session=",
                       ""):
            with self.subTest(header=header):
                resp = self._request("GET", "/api/me", cookie_header=header)
                self.assertEqual(resp.status, 401, (header, resp.body))

    def test_valid_value_among_three_wins(self):
        sid, _csrf, _ = self._login()
        header = f"pcc_session_v2=bad1; pcc_session_v2={sid}; pcc_session_v2=bad2"
        resp = self._request("GET", "/api/me", cookie_header=header)
        self.assertEqual(resp.status, 200, resp.body)

    # ------------------------------------------------------------------ 2. 写入/清理
    def test_login_sets_versioned_cookie_and_clears_legacy_paths(self):
        _sid, _csrf, cookies = self._login()
        joined = "\n".join(cookies)
        self.assertEqual(sum(1 for c in cookies
                             if c.startswith("pcc_session_v2=") and "Max-Age=0" not in c), 1)
        # 旧名字在两个 Path 上都被清掉；新名字在根 Path 上也被清（防止历史残留）
        self.assertIn("pcc_session=; Path=/;", joined)
        self.assertIn("pcc_session_v2=; Path=/;", joined)
        self.assertIn("Max-Age=0", joined)
        # 会话 Cookie 本身仍带 HttpOnly/SameSite
        sess = [c for c in cookies if c.startswith("pcc_session_v2=")
                and "Max-Age=0" not in c][0]
        self.assertIn("HttpOnly", sess)
        self.assertIn("SameSite=Lax", sess)

    def test_logout_clears_both_names(self):
        sid, csrf, _ = self._login()
        resp = self._request("POST", "/api/auth/logout",
                             cookie_header=f"pcc_session_v2={sid}", csrf=csrf)
        self.assertEqual(resp.status, 200, resp.body)
        clears = [c for c in self._set_cookies(resp) if "Max-Age=0" in c]
        names = {c.split("=", 1)[0] for c in clears}
        self.assertEqual(names, {"pcc_session", "pcc_session_v2"})
        # 会话真的被吊销
        again = self._request("GET", "/api/me", cookie_header=f"pcc_session_v2={sid}")
        self.assertEqual(again.status, 401)

    def test_login_with_duplicate_values_binds_new_session(self):
        """旧值 + 新登录：登录成功后新会话必须立刻可用（不依赖旧值是否有效）。"""
        sid, _csrf, _ = self._login()
        header = f"pcc_session_v2=stale-invalid; pcc_session_v2={sid}"
        resp = self._request("GET", "/api/me", cookie_header=header)
        self.assertEqual(resp.status, 200, resp.body)
        # 登录创建的就是这条 sid：数据库里能查到它的 csrf
        row = self.db.q1("SELECT user_id FROM sessions WHERE id=?",
                         (__import__("pcc.security", fromlist=["sha256_hex"])
                          .sha256_hex(sid),))
        self.assertIsNotNone(row)
        self.assertEqual(int(row["user_id"]), self.uid)


if __name__ == "__main__":
    unittest.main()
