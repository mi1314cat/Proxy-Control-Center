"""MCP 接入页接线（R6-E：把"后端齐全、前端零实现"这一个洞补上）。

前端是 .tsx（跑不了 node 直接 import 组件），所以沿用本仓库既有的
"扫源码钉结构"口径（与 `test_argo_workspace_ui.py` / `test_console_nav.py` 同一套）：
断言具体接线，不断言"文件里有几个字"。

钉住的东西：
  1. 页面存在，路由 `/system/mcp` 真的挂在 App 里，且在通配路由之前；
  2. 「系统」导航里两个角色都有入口（MCP 不是服务端专属），且只对管理员显示；
  3. 三段结构都在：连接信息 / 令牌 / 调用日志，且都接真接口；
  4. 文案里有"只显示这一次"与 `YOUR_MCP_TOKEN` 占位；
  5. 空态、加载态、失败态都有；失败展示后端 message 原文（不是"操作失败"）；
  6. 武装按"高危工具时间窗"表述，有剩余时间与 CLI 命令原文，不写成永久开关；
  7. 如实说明"当前不支持有效期与 IP 白名单"，且没有假的过期时间输入框；
  8. 页面自身过文案门禁（`scripts/check_ui_copy.py` 的硬违规 = 0）。
"""
from __future__ import annotations

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
WEB = os.path.join(ROOT, "web", "src")


def _read(*parts: str) -> str:
    with open(os.path.join(*parts), encoding="utf-8") as fh:
        return fh.read()


class RoutingAndNavTests(unittest.TestCase):
    def setUp(self):
        self.app = _read(WEB, "App.tsx")
        self.layout = _read(WEB, "components", "Layout.tsx")

    def test_page_file_exists(self):
        path = os.path.join(WEB, "pages", "McpAccess.tsx")
        self.assertTrue(os.path.isfile(path), "缺少 web/src/pages/McpAccess.tsx")
        self.assertGreater(os.path.getsize(path), 4000, "页面不可能只有这么几行")

    def test_route_is_wired_under_system(self):
        self.assertIn("import('./pages/McpAccess')", self.app)
        self.assertIn('<Route path="/system/mcp" element={<McpAccess />} />', self.app)
        # 通配路由必须排在后面，否则 /system/mcp 会被抢走
        self.assertLess(self.app.index('path="/system/mcp"'),
                        self.app.index('path="*"'))

    def test_nav_entry_in_both_roles_system_group(self):
        self.assertEqual(self.layout.count("to: '/system/mcp'"), 2,
                         "服务端与客户端两条导航都要有 MCP 入口")
        self.assertIn("text: 'MCP 接入'", self.layout)
        self.assertIn("{ to: '/system/mcp', icon: Bot, text: 'MCP 接入', adminOnly: true }",
                      self.layout)
        # 系统分组：入口写在「系统」这个 label 之后（不是塞进分发/本机组）
        sys_label = self.layout.index("{ label: '系统'")
        self.assertGreater(self.layout.index("to: '/system/mcp'"), sys_label)
        self.assertIn("'/system/mcp': 'MCP 接入'", self.layout,
                      "页面标题映射要跟路由一致")

    def test_nav_entry_is_admin_only(self):
        # 后端是 auth="admin"：普通用户不该看到一个"点了才 403"的入口
        self.assertIn("adminOnly?: boolean", self.layout)
        self.assertIn("!it.adminOnly || isAdmin", self.layout)
        self.assertIn("me?.user?.role === 'admin'", self.layout)


class McpPageSourceTests(unittest.TestCase):
    def setUp(self):
        self.page = _read(WEB, "pages", "McpAccess.tsx")

    def test_three_sections_use_real_endpoints(self):
        self.assertIn("连接信息", self.page)
        self.assertIn("令牌", self.page)
        self.assertIn("调用日志", self.page)
        for path in ("/api/mcp/status", "/api/mcp-tokens", "/api/mcp/calls"):
            self.assertIn(path, self.page, f"页面没有接 {path}")

    def test_connection_example_is_pasteable_and_uses_placeholder(self):
        self.assertIn("YOUR_MCP_TOKEN", self.page)
        self.assertIn("mcpServers", self.page)
        self.assertIn("Authorization", self.page)
        self.assertIn("Bearer YOUR_MCP_TOKEN", self.page)
        # 示例里不许出现真实域名/IP：只用文档占位域
        for bad in ("192.168.", "203.0.113.9", "198.51.100.10"):
            self.assertNotIn(bad, self.page)

    def test_secret_is_shown_once_and_warns(self):
        self.assertIn("只显示这一次", self.page)
        self.assertIn("服务端只存哈希", self.page)
        self.assertIn("SecretModal", self.page)
        self.assertIn("复制令牌", self.page)

    def test_token_actions_cover_create_list_disable_rotate_revoke(self):
        self.assertIn("新建令牌", self.page)
        self.assertIn("`/api/mcp-tokens/${t.id}/disable`".replace("`", ""), self.page)
        self.assertIn("/rotate", self.page)
        self.assertIn("api.del(`/api/mcp-tokens/${t.id}`)", self.page)
        self.assertIn("吊销", self.page)
        self.assertIn("轮换", self.page)

    def test_arm_is_a_time_window_not_a_permanent_switch(self):
        self.assertIn("时间窗", self.page)
        self.assertIn("武装", self.page)
        self.assertIn("proxyctl mcp token arm --id <id> --minutes 15", self.page)
        self.assertIn("到点自动解除", self.page)
        self.assertIn("不是永久开关", self.page)
        self.assertIn("minutes: 15", self.page, "按钮必须固定 15 分钟")
        # 剩余时间要真的算出来（倒计时），而不是写死一句话
        self.assertIn("armed_until", self.page)
        self.assertIn("setInterval", self.page)
        self.assertIn("fmtLeft", self.page)

    def test_calls_table_has_empty_state_and_filters(self):
        self.assertIn("还没有任何调用", self.page)
        self.assertIn("ip_masked", self.page)
        self.assertIn("result", self.page)
        self.assertIn("offset", self.page)
        self.assertIn("加载更多", self.page)
        self.assertIn("30 天", self.page)

    def test_honest_about_missing_columns(self):
        self.assertIn("不支持有效期与 IP 白名单", self.page)
        # 没有有效期能力，就不许出现"选一个过期时间"的控件（注释里提到列名不算）
        self.assertNotIn('type="date"', self.page)
        self.assertNotIn('placeholder="有效期', self.page)
        self.assertNotIn('name="expires', self.page)

    def test_loading_empty_and_error_states(self):
        for marker in ("LoadingState", "BlankState", "ErrorNote"):
            self.assertIn(marker, self.page, f"缺少 {marker} 状态")
        # 失败必须是后端 message 原文：不吞成一句"操作失败"
        self.assertIn("errText", self.page)
        self.assertIn("e instanceof Error && e.message", self.page)
        self.assertNotIn("push('err', '失败')", self.page)

    def test_admin_tier_is_explained_apart_from_login_role(self):
        self.assertIn("与网页登录角色无关", self.page)
        self.assertIn("最高档", self.page)


class ApiTypesTests(unittest.TestCase):
    def setUp(self):
        self.api = _read(WEB, "lib", "api.ts")

    def test_types_exist_and_secret_is_response_only(self):
        for name in ("McpScope", "McpToken", "McpTokenSecret", "McpTool",
                     "McpStatus", "McpCall"):
            self.assertIn(f"export interface {name}" if name not in ("McpScope",)
                          else "export type McpScope", self.api,
                          f"api.ts 缺少 {name}")
        self.assertIn("secret: string", self.api)
        self.assertIn("ip_masked: string", self.api)
        self.assertIn("expiry_supported: boolean", self.api)

    def test_token_type_has_no_plaintext_field(self):
        start = self.api.index("export interface McpToken {")
        end = self.api.index("export interface McpTokenSecret")
        block = self.api[start:end]
        for forbidden in ("secret:", "token_hash", "token: string"):
            self.assertNotIn(forbidden, block,
                             f"列表类型不许带明文/哈希字段：{forbidden}")


class PageCopyGateTests(unittest.TestCase):
    """页面自己也要过文案门禁（硬违规必须 0）。"""

    def test_no_hard_copy_violations(self):
        import check_ui_copy
        path = os.path.join(WEB, "pages", "McpAccess.tsx")
        hits = check_ui_copy.scan_file(path)
        hard = [h for h in hits if h["kind"] in check_ui_copy.HARD_KINDS]
        self.assertEqual(hard, [], f"页面文案硬违规：{hard}")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
