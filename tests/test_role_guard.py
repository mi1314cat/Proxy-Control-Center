"""角色能力边界的回归测试。

背景（见 docs/engineering-knowledge/issues/verified.md）：
- 阶段一审计发现 role.py 的能力矩阵只被 UI 和少数 API 使用，
  `POST /api/actions` 与 `node.delete` / `share.manage` 等破坏性端点**没有**在
  服务端强制角色边界。client 实例可以直接派发 server 专属动作。
- 本测试锁死修复后的行为：映射表正确 + 拒绝时返回 403 role_denied。
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))


def _set_role(value: str) -> str:
    """直接改 CONFIG.role 而不是重载模块。

    重载 pcc.* 会让别的测试模块持有**另一份** pcc 对象，破坏 isinstance 与
    monkeypatch（实测会让 test_kernelcli / test_manifests 失败）。
    """
    from pcc.config import CONFIG
    old = CONFIG.role
    CONFIG.role = value
    return old


def _restore_role(old: str) -> None:
    from pcc.config import CONFIG
    CONFIG.role = old


class RoleModeTest(unittest.TestCase):
    """映射表：动作 → 所需能力。"""

    @classmethod
    def setUpClass(cls):
        from pcc import role
        cls.role = role
        cls._old = _set_role("server")

    @classmethod
    def tearDownClass(cls):
        _restore_role(cls._old)

    def test_server_only_actions(self):
        r = self.role
        self.assertEqual(r.capability_for_action("batch.deploy", "server"), "batch.deploy")
        self.assertEqual(r.capability_for_action("node.delete", "server"), "nodes.manage")
        self.assertEqual(r.capability_for_action("share.manage", "server"), "share.manage")
        self.assertEqual(r.capability_for_action("share.create", "server"), "share.manage")
        self.assertEqual(r.capability_for_action("nginx.integrate", "server"), "nginx.integrate")
        self.assertEqual(r.capability_for_action("certs.scan", "server"), "certs.scan")

    def test_role_aware_actions(self):
        r = self.role
        self.assertEqual(r.capability_for_action("core.install.server", "server"),
                         "cores.server.control")
        self.assertEqual(r.capability_for_action("core.install.client", "client"),
                         "cores.client.control")
        self.assertEqual(r.capability_for_action("service.restart.client", "client"),
                         "cores.client.control")
        self.assertEqual(r.capability_for_action("config.restore", "client"),
                         "cores.client.control")
        # role="any" 的动作按当前角色推导
        self.assertEqual(r.capability_for_action("config.validate", None),
                         "cores.server.control")

    def test_shared_actions_are_open(self):
        r = self.role
        for aid in ("logs.view", "system.ping", "system.diag", "panel.open",
                    "bundle.build", "logs.view.client"):
            self.assertIsNone(r.capability_for_action(aid, "server"), aid)

    def test_unknown_family_is_open(self):
        self.assertIsNone(self.role.capability_for_action("something.new", "server"))
        self.assertIsNone(self.role.capability_for_action("", "server"))


class ClientCannotDoServerWorkTest(unittest.TestCase):
    """client 角色实例：拒绝一切 server 专属能力。"""

    def setUp(self):
        self._old = _set_role("client")

    def tearDown(self):
        _restore_role(self._old)

    def test_capabilities(self):
        from pcc import role
        self.assertFalse(role.allowed("batch.deploy"))
        self.assertFalse(role.allowed("nodes.manage"))
        self.assertFalse(role.allowed("share.manage"))
        self.assertFalse(role.allowed("cores.server.control"))
        self.assertTrue(role.allowed("cores.client.control"))
        self.assertTrue(role.allowed("client.import"))
        self.assertTrue(role.allowed("logs.read"))          # SHARED
        self.assertTrue(role.allowed("pty.native"))         # SHARED

    def test_require_capability_raises_403(self):
        from pcc import api_system
        from pcc.util import ApiError
        with self.assertRaises(ApiError) as cm:
            api_system._require_capability("nodes.manage")
        self.assertEqual(cm.exception.status, 403)
        self.assertEqual(cm.exception.code, "role_denied")
        # 共享能力不抛
        api_system._require_capability("logs.read")

    def test_node_delete_endpoint_rejected_before_db_touch(self):
        """闸门必须在查库之前生效（ctx.db 故意为 None，一旦提前访问就会 TypeError）。"""
        from pcc.web import Request, Router, App
        from pcc.util import ApiError
        from pcc import api_system

        class _Auth:
            """最小 auth 桩：只做认证与 CSRF 放行，不碰数据库。"""
            def authenticate_user(self, req):
                req.ctx["user"] = {"id": 1, "username": "tester", "role": "admin"}
                return req.ctx["user"]

            def require_admin(self, req):
                user = req.ctx.get("user") or {}
                if user.get("role") != "admin":
                    from pcc.util import ApiError
                    raise ApiError(403, "forbidden", "admin required")

            def check_csrf(self, req):
                return None

        router = Router()
        ctx = type("Ctx", (), {"db": None})()
        api_system.register(router, ctx)
        app = App(router, None)
        app.auth = _Auth()

        req = Request()
        req.method = "POST"
        req.path = "/api/nodes/node_x/delete"
        req.body = b'{"confirm": "node.delete"}'
        req.ctx = {"user": {"username": "tester"}, "csrf": True}
        req.client_ip = "127.0.0.1"
        with self.assertRaises(ApiError) as cm:
            app.handle(req)
        self.assertEqual(cm.exception.status, 403)
        self.assertEqual(cm.exception.code, "role_denied")


class ServerCanDoServerWorkTest(unittest.TestCase):
    def setUp(self):
        self._old = _set_role("server")

    def tearDown(self):
        _restore_role(self._old)

    def test_capabilities(self):
        from pcc import role
        self.assertTrue(role.allowed("batch.deploy"))
        self.assertTrue(role.allowed("nodes.manage"))
        self.assertTrue(role.allowed("share.manage"))
        self.assertTrue(role.allowed("cores.server.control"))
        # server 不得做客户端专属工作
        self.assertFalse(role.allowed("client.import"))
        self.assertFalse(role.allowed("egress.set"))

    def test_require_capability_passes(self):
        from pcc import api_system
        api_system._require_capability("nodes.manage")
        api_system._require_capability("share.manage")


if __name__ == "__main__":
    unittest.main()


class RoleAnyDerivationTests(unittest.TestCase):
    """role="any" 的动作必须按当前角色推导（审核发现客户端被误拒）。"""

    def setUp(self):
        self._old = _set_role("client")

    def tearDown(self):
        _restore_role(self._old)

    def test_client_can_run_role_any_core_actions(self):
        from pcc import role
        for aid in ("core.update_project", "service.restart", "config.validate"):
            cap = role.capability_for_action(aid, "any")
            self.assertEqual(cap, "cores.client.control", aid)
            self.assertTrue(role.allowed(cap), aid)

    def test_client_still_cannot_run_server_node_delete(self):
        from pcc import role
        cap = role.capability_for_action("node.delete", "server")
        self.assertEqual(cap, "nodes.manage")
        self.assertFalse(role.allowed(cap))
