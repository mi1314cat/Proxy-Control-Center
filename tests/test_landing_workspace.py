"""R4-C · 伪装页（landing）专属工作区 + 首页卡片 + 能力矩阵。

用户原话（本线的全部需求来源）：

    "装页服务/本地静态伪装页/单例服务只听 127.0.0.1……它应该也有一个，在首页
     应该也有一个显示……我希望它也有状态、端口，里面其实是有一些伪装网页的，
     我希望我可以切换网页，然后我可以上传文件，上传这网页文件……它其实是防止
     别人窥探……利用那个回退。"

这份测试钉四件事：

  1. **它有自己的位置**：`/services/landing` 路由在、侧边栏与「隧道（Argo）」同组、
     首页有一张卡；而「设置」页那一行仍然保留（不抢旧入口）；
  2. **工作区四块都在**：状态与端口 / 页面管理 / Host→页面规则 / 谁能用它；
  3. **不撒谎**：能力矩阵逐条带证据（xray fallbacks、hy2 缺 type:file、sing-box/mihomo
     无 fallback、Argo ingress）；`use-for-node` 的 409 原文透传，不吞成"成功"；
     Argo `origin_check` 错位时给两种修法，但都等用户点，不自动改；
  4. **backend 只加了只读**：新入口 `GET /api/landing/pages/{name}` 不改页面、不改规则，
     写路由集合与改动前完全一致。

前端是 .tsx（这里不能直接 import 组件），所以沿用本仓库既有的"扫源码钉结构"口径
（与 `test_argo_workspace_ui.py` 同一套）：断言具体接线，不断言"文件里有几个字"。
后端那一段是真跑的：临时 data_dir + 临时 DB + 随机端口，不碰真实系统。
"""
from __future__ import annotations

import base64
import json
import os
import socket
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))
WEB = os.path.join(ROOT, "web", "src")


def _read(*parts: str) -> str:
    with open(os.path.join(*parts), encoding="utf-8") as fh:
        return fh.read()


# ====================================================================== 前端源码
class WorkspaceRoutingTests(unittest.TestCase):
    """① 路由 / 侧边栏：伪装页不是内核，独立在 /services/* 下。"""

    def setUp(self):
        self.app = _read(WEB, "App.tsx")
        self.layout = _read(WEB, "components", "Layout.tsx")

    def test_landing_workspace_route_exists(self):
        self.assertIn("import('./pages/LandingWorkspace')", self.app)
        self.assertIn('<Route path="/services/landing" element={<LandingWorkspace />} />',
                      self.app)

    def test_route_comes_right_after_argo_and_before_kernel_wildcard(self):
        argo = self.app.index('path="/cores/argo"')
        landing = self.app.index('path="/services/landing"')
        kernel = self.app.index('path="/cores/:projectId"')
        self.assertLess(argo, landing, "/services/landing 必须放在 /cores/argo 之后")
        self.assertLess(landing, kernel, "静态段必须在 /cores/:projectId 之前")

    def test_sidebar_entry_is_in_the_argo_group(self):
        self.assertIn("{ to: '/services/landing', icon: Globe, text: '伪装页', end: true }",
                      self.layout)
        landing = self.layout.index("to: '/services/landing'")
        argo = self.layout.index("to: '/cores/argo'")
        # 目标 IA：伪装页与「隧道（Argo）」同属「公共服务」分组
        public = self.layout.index("{ label: '公共服务'")
        next_group = self.layout.index("{ label: '运维'")
        self.assertLess(public, argo)
        self.assertLess(public, landing)
        self.assertLess(argo, next_group)
        self.assertLess(landing, next_group)
        self.assertIn("'/services/landing': '伪装页'", self.layout)


class DashboardCardTests(unittest.TestCase):
    """② 首页卡：运行中 · 端口 · 页面数 · 累计请求 · 与 Argo 回源是否对齐。"""

    def setUp(self):
        self.page = _read(WEB, "pages", "Dashboard.tsx")

    def test_card_reads_the_real_landing_api(self):
        self.assertIn("/api/landing/status", self.page)
        self.assertIn("function LandingDashCard", self.page)

    def test_card_shows_the_five_facts(self):
        for word in ("端口", "页面数", "累计请求", "与 Argo 回源", "运行中"):
            self.assertIn(word, self.page, f"首页卡缺少「{word}」")

    def test_card_shows_origin_check_alignment(self):
        self.assertIn("/api/argo/overview", self.page)
        self.assertIn("origin_check", self.page)
        self.assertIn("与 Argo 对齐", self.page)
        self.assertIn("与 Argo 错位", self.page)

    def test_card_links_to_the_workspace(self):
        self.assertIn('<Link to="/services/landing"', self.page)

    def test_card_is_only_for_server_and_does_not_disturb_existing_blocks(self):
        self.assertIn("{isServer && <LandingDashCard />}", self.page)
        # 用户明确要求：不许动 TrafficCard 与隧道段的链接
        self.assertIn("function TrafficCard", self.page)
        self.assertIn("<TrafficCard />", self.page)
        self.assertIn("/api/traffic", self.page)
        self.assertIn('<Link to="/cores/argo" className="btn-ghost btn-sm">', self.page)


class WorkspaceStructureTests(unittest.TestCase):
    """③ 工作区四块 + 能力矩阵 + 409 原文 + origin_check 修法 + 上传/删除/切默认页。"""

    def setUp(self):
        self.page = _read(WEB, "pages", "LandingWorkspace.tsx")

    def test_four_blocks_in_the_fixed_order(self):
        titles = ["状态与端口", "与 Argo 回源端口", "页面管理", "Host → 页面规则",
                  "谁能用它（能力矩阵 + 一键挂载）"]
        idx = [self.page.index(t) for t in titles]
        self.assertEqual(idx, sorted(idx), f"工作区四块顺序被改了：{titles}")

    def test_status_and_port_fields_come_from_the_api(self):
        for key in ("port_source", "requests_total", "page_count", "last_error",
                    "occupied_by", "fallback_used", "requested"):
            self.assertIn(key, self.page, f"状态块缺少后端字段 {key}")

    def test_capability_matrix_has_four_kernels_and_argo(self):
        for key in ("'xray'", "'hysteria2'", "'sing-box'", "'mihomo'", "'argo'"):
            self.assertIn(key, self.page, f"能力矩阵缺 {key}")
        # 每条结论都带证据（不是空口号）
        self.assertIn("fallbacks", self.page)
        self.assertIn("masquerade", self.page)
        self.assertIn("type: file", self.page)
        self.assertIn("没有通用 fallback", self.page)
        self.assertIn("ingress", self.page)

    def test_use_for_node_409_is_passed_through_verbatim(self):
        self.assertIn("/api/landing/use-for-node", self.page)
        self.assertIn("已有节点需要重建", self.page)
        self.assertIn("409", self.page)
        self.assertIn("ApiError", self.page)
        # 原样摊开 status/code/message/detail（409 的 rebuild 参数不能被吞）
        for field in ("e.status", "e.code", "e.message", "e.detail"):
            self.assertIn(field, self.page)
        self.assertIn("fallback_dest", self.page)

    def test_origin_check_mismatch_gives_two_manual_fixes(self):
        self.assertIn("/api/argo/overview", self.page)
        self.assertIn("origin_check", self.page)
        self.assertIn("mismatch", self.page)
        self.assertIn("把伪装页换到", self.page)
        self.assertIn("把 Argo origin 指到", self.page)
        # 两个按钮都是真接口，但都要用户点（不是自动改）
        self.assertIn("/api/landing/port", self.page)
        self.assertIn("/api/landing/attach-tunnel", self.page)

    def test_upload_delete_and_switch_default_are_wired_to_real_apis(self):
        # 上传：FileReader → base64 → POST /api/landing/pages（多选、二进制也走 b64）
        self.assertIn("readAsDataURL", self.page)
        self.assertIn("content_b64", self.page)
        self.assertIn("multiple", self.page)
        self.assertIn("/api/landing/pages", self.page)
        # 抓取复用现成接口
        self.assertIn("/api/landing/pages/fetch", self.page)
        # 删除走 DELETE
        self.assertIn("api.del(", self.page)
        self.assertIn("/api/landing/pages/${encodeURIComponent(name)}", self.page)
        # 切换默认页 = 只读取字节 → 写成 index.html（语义不变、可回滚）
        self.assertIn("设为默认", self.page)
        self.assertIn("index.html", self.page)
        self.assertIn("恢复内置默认页", self.page)

    def test_all_buttons_call_real_endpoints_not_a_terminal(self):
        for ep in ("/api/landing/start", "/api/landing/stop", "/api/landing/port",
                   "/api/landing/pages", "/api/landing/pages/fetch",
                   "/api/landing/bind", "/api/landing/use-for-node",
                   "/api/landing/attach-tunnel"):
            self.assertIn(ep, self.page, f"按钮没有接到 {ep}")
        for bad in ("去终端", "去控制台点", "/console"):
            self.assertNotIn(bad, self.page, f"工作区不许把用户甩去终端：{bad}")

    def test_unreadable_status_does_not_crash_the_page(self):
        self.assertIn("状态读取失败", self.page)
        self.assertIn("重试", self.page)
        # 没读到状态时走一个说明块，而不是直接解引用 null 崩掉
        self.assertIn("!st ?", self.page)
        self.assertIn("LoadingState", self.page)

    def test_destruction_is_confirmed(self):
        self.assertIn("window.confirm", self.page)
        self.assertIn("会被覆盖", self.page)


# ====================================================================== 后端只读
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


class BackendReadOnlyTests(unittest.TestCase):
    """④ `GET /api/landing/pages/{name}` 与 default_effective：只读、无新写入语义。"""

    def setUp(self):
        from pcc.config import CONFIG
        from pcc.db import Database
        from pcc import landing

        self.landing = landing
        self.CONFIG = CONFIG
        self._old_data_dir = CONFIG.data_dir
        self._old_role = CONFIG.role
        self.tmp = tempfile.mkdtemp(prefix="pcc-landing-ws-")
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

    # ------------------------------------------------------------------ helpers
    def _ctx(self):
        return type("Ctx", (), {"db": self.db, "hub": None, "cfg": None,
                                "reg": None})()

    def _router(self):
        from pcc.web import Router
        router = Router()
        self.landing.register(router, self._ctx())
        return router

    def _call(self, method, path, body=None):
        from pcc.util import ApiError
        from pcc.web import App, Request
        app = App(self._router(), None)
        app.auth = _Auth()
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
        body = getattr(resp, "body", None)
        if isinstance(body, (dict, list)):
            return getattr(resp, "status", 200), body
        if isinstance(body, bytes):
            return getattr(resp, "status", 200), json.loads(body.decode("utf-8"))
        if isinstance(body, str):
            return getattr(resp, "status", 200), json.loads(body)
        return getattr(resp, "status", 200), {}

    def _page(self, name="index.html", content="<html>hello</html>", **kw):
        body = {"name": name, "content": content}
        body.update(kw)
        return self._call("POST", "/api/landing/pages", body)

    # ------------------------------------------------------------------ tests
    def test_page_content_is_readable_verbatim(self):
        payload = "<html><body>R4-C 只读出口 · ✓</body></html>"
        status, doc = self._page(content=payload)
        self.assertEqual(status, 200, doc)
        status, got = self._call("GET", "/api/landing/pages/index.html")
        self.assertEqual(status, 200, got)
        self.assertTrue(got["ok"])
        self.assertEqual(base64.b64decode(got["content_b64"]).decode("utf-8"), payload)
        self.assertEqual(got["content"], payload)
        self.assertEqual(got["mime"], "text/html; charset=utf-8")
        self.assertTrue(got["text"])
        self.assertEqual(got["bytes"], len(payload.encode("utf-8")))

    def test_missing_page_404_and_illegal_name_400(self):
        status, doc = self._call("GET", "/api/landing/pages/nope.html")
        self.assertEqual(status, 404, doc)
        status, doc = self._call("GET", "/api/landing/pages/bad.txt")
        self.assertEqual(status, 400, doc)

    def test_read_is_read_only(self):
        self._page(name="promo.html", content="<html>promo</html>",
                   hosts=["promo.example.com"])
        listing_before = self._call("GET", "/api/landing/pages")[1]
        path = os.path.join(self.tmp, "landing", "promo.html")
        mtime_before = os.stat(path).st_mtime_ns
        status, _ = self._call("GET", "/api/landing/pages/promo.html")
        self.assertEqual(status, 200)
        listing_after = self._call("GET", "/api/landing/pages")[1]
        self.assertEqual(listing_before["routes"], listing_after["routes"])
        self.assertEqual(listing_before["paths"], listing_after["paths"])
        self.assertEqual([p["page"] for p in listing_before["pages"]],
                         [p["page"] for p in listing_after["pages"]])
        self.assertEqual(json.dumps(listing_before["routes"]),
                         json.dumps(listing_after["routes"]))
        # 内容文件连 mtime 都没动（没有"顺手重写"）
        self.assertEqual(mtime_before, os.stat(path).st_mtime_ns)

    def test_effective_default_follows_index_html(self):
        status, doc = self._call("GET", "/api/landing/status")
        self.assertEqual(status, 200)
        self.assertEqual(doc["default_source"], "builtin")
        self.assertEqual(doc["default_effective"], self.landing.DEFAULT_TEMPLATE)
        self._page(name="promo.html", content="<html>promo</html>")
        status, doc = self._call("GET", "/api/landing/status")
        self.assertEqual(doc["default_source"], "builtin",
                         "只有 promo.html 时根路径仍是内置模板（这是既有语义）")
        self._page(name="index.html", content="<html>default now</html>")
        status, doc = self._call("GET", "/api/landing/status")
        self.assertEqual(doc["default_source"], "page")
        self.assertEqual(doc["default_effective"], "index.html")
        self._call("DELETE", "/api/landing/pages/index.html")
        status, doc = self._call("GET", "/api/landing/status")
        self.assertEqual(doc["default_source"], "builtin")

    def test_only_read_only_routes_were_added(self):
        router = self._router()
        landing_routes = [(r.method, r.pattern) for r in router.routes
                          if r.pattern.startswith("/api/landing")]
        gets = {p for m, p in landing_routes if m == "GET"}
        self.assertIn("/api/landing/pages/{name}", gets,
                      "工作区切换默认页/预览需要的只读出口缺失")
        writes = {(m, p) for m, p in landing_routes if m != "GET"}
        self.assertEqual(writes, {
            ("POST", "/api/landing/pages"),
            ("DELETE", "/api/landing/pages/{name}"),
            ("POST", "/api/landing/routes"),
            ("POST", "/api/landing/pages/fetch"),
            ("POST", "/api/landing/bind"),
            ("POST", "/api/landing/attach-tunnel"),
            ("POST", "/api/landing/start"),
            ("POST", "/api/landing/port"),
            ("POST", "/api/landing/stop"),
            ("POST", "/api/landing/use-for-node"),
        }, "本次只许加只读入口：写路由集合必须与改动前一致")


if __name__ == "__main__":
    unittest.main()
