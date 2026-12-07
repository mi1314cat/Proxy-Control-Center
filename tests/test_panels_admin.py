"""F1（情报报告 D7）：`/api/panels` 的凭据回显必须比"已登录"更严。

改前：`auth="user"` + 把 mihomo/sing-box 的 `external-controller secret`、
xray 面板的 `PANEL_TOKEN`/`PANEL_PASSWORD` 原样回给**任意已登录用户**，且不审计。
对应 mihomo CVE-2025-56499 那一类"低权用户拿 secret 去读任意文件"的形态。

改后：
  * `auth="admin"` —— 普通用户 403（由 `web.App` 的框架层拒绝，不是 handler 自查）；
  * 默认脱敏：`secret`/`token`/`password` 置空 + `has_*=True`；
  * 显式 `?reveal=1` 才给真值，且**每次 reveal 都写审计**。

这里**不起监听端口**：真 `AuthManager` + 真 DB + 真 session cookie + 真 `App.handle`，
断言的是 HTTP 层的状态码/响应体/审计行，而不是"函数返回了什么"。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

#: 假面板载荷：secret/token/password 都是"一眼能认出来"的值，
#: 这样"脱敏后响应里不该出现它"的断言是硬的。
FAKE_SECRET = "mihomo-secret-9f3a2b7c"
FAKE_TOKEN = "xray-panel-token-4d5e6f"
FAKE_PASSWORD = "Xray-Panel-Pass-7788"


def _fake_detect() -> dict:
    return {
        "lan_ip": "192.0.2.5",
        "role": "server",
        "panels": [
            {"kernel": "mihomo", "supported": True, "listening": True, "port": 9090,
             "url": "http://127.0.0.1:9090/ui/", "secret": FAKE_SECRET,
             "source": "/root/catmi/mihomo/conf/config.yaml", "reason": "",
             "user": "", "password": "",
             "credential_source": "/root/catmi/mihomo/conf/config.yaml (secret)"},
            {"kernel": "xray", "supported": True, "listening": True, "port": 18090,
             "url": "http://127.0.0.1:18090/", "secret": FAKE_TOKEN,
             "token": "", "user": "panel", "password": FAKE_PASSWORD,
             "credential_source": "/opt/xray-browser-dialer/config/panel.env",
             "reason": ""},
            {"kernel": "sing-box", "supported": False, "listening": False, "port": 0,
             "url": "", "secret": "", "reason": "没有 experimental.clash_api",
             "user": "", "password": "", "credential_source": ""},
        ],
    }


class PanelsAdminTests(unittest.TestCase):
    """真 DB + 真 AuthManager + 真 App/Router（进程内，不监听端口）。"""

    def setUp(self):
        from pcc.config import CONFIG
        self.CONFIG = CONFIG
        self.tmp = tempfile.mkdtemp(prefix="pcc-panels-")
        self._saved = {k: getattr(CONFIG, k) for k in
                       ("role", "etc_dir", "data_dir", "state_dir")}
        CONFIG.role = "server"
        CONFIG.etc_dir = os.path.join(self.tmp, "etc")
        CONFIG.data_dir = os.path.join(self.tmp, "data")
        CONFIG.state_dir = os.path.join(self.tmp, "data", "state")
        CONFIG.ensure_dirs()

        from pcc import api_panels
        from pcc.auth import AuthManager
        from pcc.context import Ctx
        from pcc.db import Database
        from pcc.web import App, Router

        self.api_panels = api_panels
        self.db = Database(CONFIG.db_path)
        self.db.init()
        now = 1
        self.db.insert("hosts", {
            "id": "local", "name": "local", "address": "127.0.0.1", "kind": "local",
            "transport": "local", "notes": "", "enabled": 1,
            "created_at": now, "updated_at": now,
        })
        self.auth = AuthManager(self.db)
        self.admin_id = self.auth.create_user("admin", "Admin-Pass-2026!x", role="admin")
        self.user_id = self.auth.create_user("viewer", "Viewer-Pass-2026!x", role="user")

        ctx = Ctx(db=self.db, auth=self.auth, hub=None, reg=None, cfg=CONFIG)
        router = Router()
        api_panels.register(router, ctx)
        self.app = App(router, self.auth)

        self._orig_detect = api_panels.detect
        api_panels.detect = _fake_detect

    def tearDown(self):
        self.api_panels.detect = self._orig_detect
        for k, v in self._saved.items():
            setattr(self.CONFIG, k, v)

    # ------------------------------------------------------------------ helpers
    def _session(self, username: str, password: str) -> str:
        out = self.auth.login(username, password, "127.0.0.1", "unittest")
        return out["session"]

    def _get(self, sid: str, path: str = "/api/panels"):
        import urllib.parse
        from pcc.web import Request
        parsed = urllib.parse.urlsplit(path)
        req = Request()
        req.method = "GET"
        req.path = parsed.path
        req.raw_path = path
        req.query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        req.client_ip = "127.0.0.1"
        req.cookies = {self.CONFIG.cookie_name: sid}
        return self.app.handle(req)

    def _status(self, sid: str, path: str = "/api/panels"):
        from pcc.util import ApiError
        try:
            resp = self._get(sid, path)
        except ApiError as e:
            return e.status, e.body if hasattr(e, "body") else None, e
        return resp.status, resp.body, None

    # ------------------------------------------------------------------ 断言
    def test_regular_user_gets_403_all_the_way_down(self):
        """普通用户 403：拒绝发生在框架层（auth="admin"），不是 handler 里自查。"""
        sid = self._session("viewer", "Viewer-Pass-2026!x")
        status, _body, err = self._status(sid)
        self.assertEqual(status, 403, f"普通用户必须 403，实际 {status}")
        self.assertEqual(getattr(err, "code", ""), "forbidden")

    def test_admin_defaults_to_redacted_panels(self):
        sid = self._session("admin", "Admin-Pass-2026!x")
        resp = self._get(sid)
        self.assertEqual(resp.status, 200)
        body = resp.body
        # 整个响应里不能出现真值（连"掩码后的片段"都不给）
        raw = json.dumps(body, ensure_ascii=False)
        for secret in (FAKE_SECRET, FAKE_TOKEN, FAKE_PASSWORD):
            self.assertNotIn(secret, raw, f"默认响应泄露了凭据: {secret}")
        self.assertFalse(body["reveal"])
        by_kernel = {p["kernel"]: p for p in body["panels"]}
        self.assertEqual(by_kernel["mihomo"]["secret"], "")
        self.assertTrue(by_kernel["mihomo"]["has_secret"])
        # xray 面板的 token 走 secret 字段（探测层就是这么填的）；password 单独
        self.assertEqual(by_kernel["xray"]["secret"], "")
        self.assertTrue(by_kernel["xray"]["has_secret"])
        self.assertEqual(by_kernel["xray"]["password"], "")
        self.assertTrue(by_kernel["xray"]["has_password"])
        # 没配 secret 的内核：has_secret=False，别把"空"说成"有"
        self.assertFalse(by_kernel["sing-box"]["has_secret"])
        # 地址信息仍然给（这是本接口存在的意义）
        self.assertIn(":9090", by_kernel["mihomo"]["url"])

    def test_reveal_returns_real_values_and_writes_audit(self):
        sid = self._session("admin", "Admin-Pass-2026!x")
        before = int(self.db.scalar(
            "SELECT COUNT(*) FROM audit WHERE action='panels.reveal'", (), 0) or 0)
        resp = self._get(sid, "/api/panels?reveal=1")
        self.assertEqual(resp.status, 200)
        body = resp.body
        self.assertTrue(body["reveal"])
        by_kernel = {p["kernel"]: p for p in body["panels"]}
        self.assertEqual(by_kernel["mihomo"]["secret"], FAKE_SECRET)
        self.assertEqual(by_kernel["xray"]["password"], FAKE_PASSWORD)
        after = int(self.db.scalar(
            "SELECT COUNT(*) FROM audit WHERE action='panels.reveal'", (), 0) or 0)
        self.assertEqual(after, before + 1, "reveal 必须写一条审计")
        row = self.db.q1("SELECT * FROM audit WHERE action='panels.reveal' "
                         "ORDER BY rowid DESC LIMIT 1")
        self.assertEqual(row["actor"], "admin")
        self.assertEqual(row["target"], "local")
        # 审计里只记"哪些内核有凭据"，**不能**把凭据本身抄进审计
        detail = row["detail"] or ""
        for secret in (FAKE_SECRET, FAKE_TOKEN, FAKE_PASSWORD):
            self.assertNotIn(secret, detail, "审计不能留凭据明文")
        self.assertIn("mihomo", detail)

    def test_reveal_is_admin_only(self):
        """reveal 不是"凭据提权开关"：普通用户带 reveal=1 照样 403。"""
        sid = self._session("viewer", "Viewer-Pass-2026!x")
        status, _body, _err = self._status(sid, "/api/panels?reveal=1")
        self.assertEqual(status, 403)

    def test_no_reveal_does_not_audit(self):
        """只读列表不需要审计噪音：审计只记"拿走了真值"的那次。"""
        sid = self._session("admin", "Admin-Pass-2026!x")
        before = int(self.db.scalar(
            "SELECT COUNT(*) FROM audit WHERE action='panels.reveal'", (), 0) or 0)
        for _ in range(3):
            self._get(sid)
        after = int(self.db.scalar(
            "SELECT COUNT(*) FROM audit WHERE action='panels.reveal'", (), 0) or 0)
        self.assertEqual(after, before)


class RedactPanelUnitTests(unittest.TestCase):
    """`redact_panel()` 自身：三个凭据字段一个都不能漏（含将来新增的 token）。"""

    def test_redacts_secret_token_password(self):
        from pcc.api_panels import redact_panel
        out = redact_panel({"kernel": "x", "secret": "s", "token": "t",
                            "password": "p", "user": "u", "url": "http://h/"})
        self.assertEqual(out["secret"], "")
        self.assertEqual(out["token"], "")
        self.assertEqual(out["password"], "")
        self.assertEqual((out["has_secret"], out["has_token"], out["has_password"]),
                         (True, True, True))
        # 非凭据字段原样保留
        self.assertEqual(out["user"], "u")
        self.assertEqual(out["url"], "http://h/")

    def test_blank_credentials_report_false(self):
        from pcc.api_panels import redact_panel
        out = redact_panel({"kernel": "y", "secret": "  ", "token": "",
                            "password": None})
        self.assertEqual((out["has_secret"], out["has_token"], out["has_password"]),
                         (False, False, False))


if __name__ == "__main__":
    unittest.main()
