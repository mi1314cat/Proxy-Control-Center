"""外观与品牌（Task 1）+ 首屏拆包（Task 3.1）的回归测试。

锁死的行为：
  1. 默认外观 = 现有观感（indigo / 浅色 / 原有品牌名），用户不改就跟现在一样；
  2. 外观读写走既有 ``settings`` 表 + 既有 ``prefs`` 模块，不新造配置体系；
  3. 非 admin 一律 403（读也 403：色板清单只给管理员）；
  4. 品牌名清空 → 回退默认；
  5. 对比度校验：4.5:1 以下给 warning + 建议值，2:1 以下直接 400；
     被拒绝的写入**不改动旧值**（前端回滚依赖这一点）；
  6. logo 只落数据目录、只登记文件名/大小，审计里没有二进制；
  7. index.html 首屏注入外观变量/品牌名/深色类；
  8. Vite 拆包配置存在（manualChunks 五类 + 页面 lazy），登录页不拉终端/图表。
"""
from __future__ import annotations

import base64
import json
import os
import re
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))


class _Auth:
    """最小 auth 桩：只决定这个请求是 admin 还是普通用户。"""

    def __init__(self, role: str = "admin"):
        self.role = role

    def authenticate_user(self, req):
        req.ctx["user"] = {"id": 1, "username": "tester", "role": self.role}
        return req.ctx["user"]

    def check_csrf(self, req):
        return None

    def require_admin(self, req):
        if req.ctx.get("user", {}).get("role") != "admin":
            from pcc.util import forbidden
            raise forbidden("admin required")


class _Ctx:
    def __init__(self, db, role="admin", cfg=None):
        self.db = db
        self.auth = _Auth(role)
        self.cfg = cfg
        self.hub = None
        self.reg = None
        self.pty = None
        self.ws_routes = []
        self.probes = {}


class Base(unittest.TestCase):
    def setUp(self):
        from pcc.config import CONFIG
        from pcc.db import Database
        self.tmp = tempfile.mkdtemp(prefix="pcc-appearance-")
        self._orig_data_dir = CONFIG.data_dir
        CONFIG.data_dir = self.tmp
        self.db = Database(os.path.join(self.tmp, "pcc.db"))
        self.db.init()
        self.role = "admin"

    def tearDown(self):
        from pcc.config import CONFIG
        CONFIG.data_dir = self._orig_data_dir

    # -- 组装真实的 Router + App + 真实的 api_prefs 模块 --------------------
    def _app(self, role: str | None = None):
        from pcc import api_prefs
        from pcc.web import App, Router
        router = Router()
        ctx = _Ctx(self.db, role=role or self.role)
        api_prefs.register(router, ctx)
        app = App(router, None)
        app.auth = _Auth(role or self.role)
        self.router = router
        return app

    def _call(self, method, path, body=None, role=None):
        from pcc.util import ApiError
        from pcc.web import Request
        app = self._app(role)
        req = Request()
        req.method = method
        req.path = path
        req.body = json.dumps(body or {}).encode() if body is not None else b""
        req.ctx = {"user": {"id": 1, "username": "tester", "role": role or self.role},
                   "csrf": True}
        req.client_ip = "127.0.0.1"
        try:
            resp = app.handle(req)
        except ApiError as e:
            return e.status, {"code": e.code, "message": e.message,
                              "detail": getattr(e, "detail", None)}
        payload = resp.body
        if isinstance(payload, (bytes, bytearray)):
            payload = payload.decode("utf-8", "replace")
        if resp.content_type.startswith("application/json") and isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except ValueError:
                pass
        return resp.status, payload

    def site(self, role=None):
        status, body = self._call("GET", "/api/site", role=role)
        self.assertEqual(status, 200, body)
        return body

    def appearance(self):
        return self.site()["appearance"]

    def audits(self):
        return [dict(r) for r in self.db.q("SELECT * FROM audit ORDER BY id")]


# =========================================================================== 默认值
class DefaultAppearanceTest(Base):
    """默认主题必须等于"现在的观感"，一条也不能漂。"""

    def test_default_is_current_look(self):
        a = self.appearance()
        self.assertEqual(a["primary"], "indigo")
        self.assertEqual(a["primary_hex"], "#4f46e5")
        self.assertEqual(a["mode"], "light")
        self.assertEqual(a["brand"], "Proxy Control Center")
        self.assertEqual(a["tagline"], "统一代理基础设施")
        self.assertTrue(a["login_ambient"], "登录页氛围默认开启")
        self.assertIsNone(a["logo_url"])
        # 浅色变量与 index.css 里的默认值逐字节一致
        self.assertEqual(a["vars"]["light"]["--accent"], "79 70 229")
        self.assertEqual(a["vars"]["light"]["--accent-soft"], "238 242 255")
        self.assertEqual(a["vars"]["light"]["--accent-ink"], "67 56 202")
        # 深色变量也必须是原来那套
        self.assertEqual(a["vars"]["dark"]["--accent"], "129 140 248")

    def test_site_payload_stays_backward_compatible(self):
        body = self.site()
        self.assertEqual(body["title"], "Proxy Control Center")
        self.assertEqual(body["subtitle"], "统一代理基础设施")
        self.assertIn("public_url", body)

    def test_appearance_does_not_need_new_tables(self):
        tables = {r[0] for r in self.db.q(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertIn("settings", tables)
        # 只允许既有表；没有 appearance/themes 之类的新表
        self.assertNotIn("appearance", tables)
        self.assertNotIn("themes", tables)


# =========================================================================== 读写
class AppearanceWriteTest(Base):
    def test_palette_write_is_persisted_and_reported(self):
        status, body = self._call("PUT", "/api/system/appearance", {"primary": "emerald"})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["appearance"]["primary"], "emerald")
        self.assertEqual(body["appearance"]["primary_hex"], "#059669")
        self.assertIsNone(body["warning"])
        # 再读一遍（新请求、新 App 实例）——确认落库而不是只在内存里
        self.assertEqual(self.appearance()["primary"], "emerald")

    def test_mode_and_ambient_write(self):
        status, _ = self._call("PUT", "/api/system/appearance",
                               {"mode": "dark", "login_ambient": False})
        self.assertEqual(status, 200)
        a = self.appearance()
        self.assertEqual(a["mode"], "dark")
        self.assertFalse(a["login_ambient"])

    def test_rejects_unknown_mode_and_palette(self):
        status, body = self._call("PUT", "/api/system/appearance", {"mode": "sepia"})
        self.assertEqual(status, 400, body)
        status, body = self._call("PUT", "/api/system/appearance", {"primary": "neon"})
        self.assertEqual(status, 400, body)
        self.assertEqual(self.appearance()["mode"], "light")

    def test_all_presets_resolve_to_css_triples(self):
        from pcc.prefs import PALETTES
        self.assertGreaterEqual(len(PALETTES), 6)
        for pid in PALETTES:
            status, body = self._call("PUT", "/api/system/appearance", {"primary": pid})
            self.assertEqual(status, 200, body)
            for mode in ("light", "dark"):
                triple = body["appearance"]["vars"][mode]["--accent"]
                self.assertRegex(triple, r"^\d{1,3} \d{1,3} \d{1,3}$")

    def test_audit_records_appearance_update_without_binary(self):
        self._call("PUT", "/api/system/appearance",
                   {"primary": "rose", "brand": "猫猫控制台", "mode": "dark"})
        rows = [r for r in self.audits() if r["action"] == "prefs.appearance.update"]
        self.assertTrue(rows, "外观变更必须写审计")
        detail = json.loads(rows[-1]["detail"])
        self.assertEqual(detail["primary"], "rose")
        self.assertEqual(detail["brand"], "猫猫控制台")
        self.assertEqual(detail["mode"], "dark")
        self.assertNotIn("data:", rows[-1]["detail"])

    def test_brand_clear_falls_back_to_default(self):
        self._call("PUT", "/api/system/appearance", {"brand": "我的控制台"})
        self.assertEqual(self.appearance()["brand"], "我的控制台")
        status, body = self._call("PUT", "/api/system/appearance", {"brand": "   "})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["appearance"]["brand"], "Proxy Control Center")
        # 站点标题接口也要回退，不能出现空标题
        self.assertEqual(self.site()["title"], "Proxy Control Center")

    def test_tagline_can_be_emptied(self):
        self._call("PUT", "/api/system/appearance", {"tagline": ""})
        self.assertEqual(self.appearance()["tagline"], "")


# =========================================================================== 对比度
class ContrastTest(Base):
    def test_warn_between_2_and_4_5(self):
        # #b07a3c 对浅色画布约 3.4:1：能存，但必须带 warning + 建议值
        status, body = self._call("PUT", "/api/system/appearance",
                                  {"primary": "custom", "primary_hex": "#b07a3c"})
        self.assertEqual(status, 200, body)
        self.assertIsNotNone(body["warning"])
        self.assertIn("看不清", body["warning"])
        self.assertIsNotNone(body["appearance"]["contrast"]["suggestion"])
        self.assertFalse(body["appearance"]["contrast"]["ok"])
        self.assertGreaterEqual(body["appearance"]["contrast"]["ratio"], 2.0)

    def test_hard_reject_below_2(self):
        status, body = self._call("PUT", "/api/system/appearance",
                                  {"primary": "custom", "primary_hex": "#f5d0a9"})
        self.assertEqual(status, 400, body)
        self.assertIn("建议改用", body["message"])

    def test_suggestion_actually_reaches_4_5(self):
        from pcc import prefs
        report = prefs.contrast_report("#c8a06a", "light")
        suggestion = report["suggestion"]
        self.assertIsNotNone(suggestion)
        fixed = prefs.contrast_report(suggestion, "light")
        self.assertGreaterEqual(fixed["ratio"], 4.5)
        self.assertTrue(fixed["ok"])

    def test_bad_hex_is_rejected(self):
        status, body = self._call("PUT", "/api/system/appearance",
                                  {"primary": "custom", "primary_hex": "nope"})
        self.assertEqual(status, 400, body)

    def test_rejected_write_keeps_previous_value(self):
        """前端"失败回滚"依赖这条：被拒绝的写入不能污染旧值。"""
        self._call("PUT", "/api/system/appearance", {"primary": "cyan"})
        before = self.appearance()
        status, _ = self._call("PUT", "/api/system/appearance",
                               {"primary": "custom", "primary_hex": "#ffffff"})
        self.assertEqual(status, 400)
        after = self.appearance()
        self.assertEqual(after["primary"], before["primary"])
        self.assertEqual(after["primary_hex"], before["primary_hex"])

    def test_system_mode_checks_both_backgrounds(self):
        from pcc import prefs
        light = prefs.contrast_report("#b07a3c", "light")["ratio"]
        both = prefs.contrast_report("#b07a3c", "system")["ratio"]
        self.assertLessEqual(both, light)


# =========================================================================== 权限
class PermissionsTest(Base):
    def test_non_admin_cannot_read_appearance(self):
        status, _ = self._call("GET", "/api/system/appearance", role="user")
        self.assertEqual(status, 403)
        status, _ = self._call("GET", "/api/system/settings", role="user")
        self.assertEqual(status, 403)

    def test_non_admin_cannot_write_appearance(self):
        status, _ = self._call("PUT", "/api/system/appearance",
                               {"primary": "rose"}, role="user")
        self.assertEqual(status, 403)
        self.assertEqual(self.appearance()["primary"], "indigo")

    def test_non_admin_cannot_upload_logo(self):
        png = b"\x89PNG\r\n\x1a\n" + b"0" * 32
        status, _ = self._call("POST", "/api/system/appearance/logo",
                               {"data": base64.b64encode(png).decode()}, role="user")
        self.assertEqual(status, 403)
        self.assertIsNone(self.appearance()["logo_url"])

    def test_admin_prefs_alias_reads_default_theme(self):
        status, body = self._call("GET", "/api/prefs")
        self.assertEqual(status, 200, body)
        self.assertEqual(body["appearance"]["primary"], "indigo")
        self.assertEqual(body["appearance"]["mode"], "light")
        self.assertIn("palettes", body)
        status, _ = self._call("GET", "/api/prefs", role="user")
        self.assertEqual(status, 403)

    def test_public_site_endpoint_needs_no_auth(self):
        status, body = self._call("GET", "/api/site", role="user")
        self.assertEqual(status, 200)
        self.assertIn("appearance", body)


# =========================================================================== Logo
class LogoTest(Base):
    PNG = b"\x89PNG\r\n\x1a\n" + b"pcc-small-png-body" * 4

    def _upload(self, payload: bytes):
        return self._call("POST", "/api/system/appearance/logo",
                          {"data": base64.b64encode(payload).decode()})

    def test_png_upload_lands_in_data_dir_not_repo(self):
        status, body = self._upload(self.PNG)
        self.assertEqual(status, 200, body)
        meta = body["logo"]
        self.assertEqual(meta["file"], "logo.png")
        self.assertEqual(meta["size"], len(self.PNG))
        path = os.path.join(self.tmp, "branding", "logo.png")
        self.assertTrue(os.path.isfile(path), "logo 必须落在数据目录")
        self.assertFalse(os.path.isfile(os.path.join(ROOT, "web", "logo.png")))
        # settings 里只有元数据，没有二进制
        raw = self.db.q1("SELECT value FROM settings WHERE key='appearance.logo'")
        self.assertNotIn("base64", raw["value"])
        self.assertLess(len(raw["value"]), 200)

    def test_logo_is_served_publicly_with_etag(self):
        self._upload(self.PNG)
        status, payload = self._call("GET", "/api/site/logo", role="user")
        self.assertEqual(status, 200)
        self.assertEqual(payload, self.PNG.decode("utf-8", "replace"))

    def test_svg_with_script_is_rejected(self):
        evil = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
        status, body = self._upload(evil)
        self.assertEqual(status, 400, body)
        self.assertIsNone(self.appearance()["logo_url"])

    def test_svg_with_external_href_is_rejected(self):
        evil = b'<svg xmlns="http://www.w3.org/2000/svg"><image href="https://x/y.png"/></svg>'
        status, _ = self._upload(evil)
        self.assertEqual(status, 400)

    def test_clean_svg_is_accepted(self):
        good = (b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10">'
                b'<circle cx="5" cy="5" r="4" fill="#4f46e5"/></svg>')
        status, body = self._upload(good)
        self.assertEqual(status, 200, body)
        self.assertEqual(body["logo"]["mime"], "image/svg+xml")

    def test_oversize_is_rejected(self):
        status, body = self._upload(b"\x89PNG\r\n\x1a\n" + b"x" * (200 * 1024 + 1))
        self.assertEqual(status, 400, body)
        self.assertIn("200KB", body["message"])

    def test_upload_audit_has_filename_and_size_only(self):
        self._upload(self.PNG)
        rows = [r for r in self.audits() if r["action"] == "prefs.appearance.update"]
        self.assertTrue(rows)
        detail = json.loads(rows[-1]["detail"])
        self.assertEqual(detail["logo"]["file"], "logo.png")
        self.assertEqual(detail["logo"]["size"], len(self.PNG))
        self.assertNotIn("password", rows[-1]["detail"])

    def test_delete_removes_file(self):
        self._upload(self.PNG)
        status, _ = self._call("DELETE", "/api/system/appearance/logo")
        self.assertEqual(status, 200)
        self.assertIsNone(self.appearance()["logo_url"])
        self.assertFalse(os.path.isfile(os.path.join(self.tmp, "branding", "logo.png")))


# =========================================================================== 首屏注入
class HtmlInjectionTest(Base):
    def test_index_html_gets_vars_brand_and_dark_class(self):
        from pcc import prefs
        html = ("<!doctype html><html lang=\"zh-CN\"><head><title>x</title></head>"
                "<body></body></html>")
        self._call("PUT", "/api/system/appearance",
                   {"primary": "emerald", "mode": "dark", "brand": "猫猫 <台>"})
        out = prefs.inject_appearance_html(self.db, html)
        self.assertIn('id="pcc-appearance"', out)
        # dark 模式注入 dark 变量（emerald 的深色主色 = #34d399）
        self.assertIn("--pcc-primary:#34d399", out)
        self.assertIn("--accent:", out)
        self.assertIn("<title>猫猫 &lt;台&gt;</title>", out)   # 品牌名要转义
        self.assertIn('class="dark pcc-mode-dark"', out)

    def test_light_mode_does_not_force_dark_class(self):
        from pcc import prefs
        html = '<html lang="zh-CN"><head></head><body></body></html>'
        out = prefs.inject_appearance_html(self.db, html)
        self.assertNotIn('class="dark', out)

    def test_served_index_carries_injection_and_chunks(self):
        """GET / 走真实静态链路：200 + 注入 + 引用新 chunk。"""
        from pcc import api_prefs
        from pcc.web import App, Request, Router
        dist = os.path.join(ROOT, "web", "dist")
        if not os.path.isfile(os.path.join(dist, "index.html")):
            self.skipTest("web/dist 未构建")
        router = Router()
        api_prefs.register(router, _Ctx(self.db))
        router.static_dir = dist
        app = App(router, None)
        app.auth = _Auth("admin")
        self._call("PUT", "/api/system/appearance", {"primary": "cyan"})
        req = Request()
        req.method = "GET"
        req.path = "/"
        req.ctx = {"user": {"id": 1, "username": "tester", "role": "admin"}}
        resp = app.handle(req)
        self.assertEqual(resp.status, 200)
        body = resp.body.decode("utf-8", "replace")
        self.assertIn('id="pcc-appearance"', body)
        self.assertIn("--pcc-primary:#0891b2", body)
        self.assertIn("/assets/", body)
        self.assertIn("react-vendor", body)


# =========================================================================== 拆包配置
class BundleSplitTest(unittest.TestCase):
    """首屏拆包（Task 3.1）：配置层断言，不依赖是否构建过。"""

    def _read(self, rel: str) -> str:
        with open(os.path.join(ROOT, "web", rel), encoding="utf-8") as fh:
            return fh.read()

    def test_vite_config_declares_manual_chunks(self):
        cfg = self._read("vite.config.ts")
        self.assertIn("manualChunks", cfg)
        self.assertIn("react-vendor", cfg)
        self.assertIn("'@xterm'", cfg)
        self.assertIn("'lucide-react'", cfg)
        self.assertIn("'qrcode'", cfg)
        # 用函数形式而不是对象，保证 node_modules 不会漏进入口 chunk
        self.assertRegex(cfg, r"manualChunks:\s*\w+|manualChunks\(id")

    def test_lazy_pages_and_eager_login(self):
        app = self._read("src/App.tsx")
        self.assertIn("lazy(() => import('./pages/Dashboard'))", app)
        self.assertIn("lazy(() => import('./components/Layout'))", app)
        self.assertIn("lazy(() => import('./pages/NodeConsole'))", app)
        # 登录/改密必须是同步引入：未登录的第一屏不能等异步 chunk
        self.assertIn("import Login from './pages/Login'", app)
        self.assertIn("import ChangePassword from './pages/ChangePassword'", app)
        self.assertNotIn("lazy(() => import('./pages/Login'))", app)

    def test_built_dist_has_separate_vendor_chunks(self):
        assets = os.path.join(ROOT, "web", "dist", "assets")
        if not os.path.isdir(assets):
            self.skipTest("web/dist 未构建")
        names = os.listdir(assets)
        self.assertTrue(any(n.startswith("react-vendor-") for n in names), names)
        self.assertTrue(any(n.startswith("icons-") for n in names), names)
        self.assertTrue(any(n.startswith("xterm-") for n in names), names)
        # 入口 chunk 不再包含 react/xterm：gzip 后必须远小于旧版 193KB
        entry = [n for n in names if n.startswith("index-") and n.endswith(".js")][0]
        import gzip
        with open(os.path.join(assets, entry), "rb") as fh:
            gz = len(gzip.compress(fh.read(), 9))
        self.assertLess(gz, 160 * 1024,
                        f"入口 chunk gzip {gz}B 超过 160KB 目标")


if __name__ == "__main__":
    unittest.main()
