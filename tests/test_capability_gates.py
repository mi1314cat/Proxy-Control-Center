"""破坏性/管理端点的能力闸门覆盖（审核发现 B4）。

背景：R-1 独立审核发现 `POST/PATCH/DELETE /api/hosts*`、`/api/pull-keys*`、
`/api/shares/live/action` 这些会改状态（或驱动内核）的端点**没有**能力闸门。
`role.py` 的能力矩阵此前只被 UI 和少数 API 使用，client 实例可以直接写主机台账。

本测试锁死修复后的行为，并且刻意**用真实 Router + App + 真实临时 DB**：
闸门必须在查库/写库之前生效，所以断言"数据库没有被改"比断言状态码更有意义。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))


def _set_role(value: str) -> str:
    """直接改 CONFIG.role，不重载 pcc.* 模块（重载会污染其它测试，见 R-15）。"""
    from pcc.config import CONFIG
    old = CONFIG.role
    CONFIG.role = value
    return old


def _restore_role(old: str) -> None:
    from pcc.config import CONFIG
    CONFIG.role = old


class _Auth:
    """最小 auth 桩：只认证 + 放行 CSRF，不碰数据库。"""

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


class _Hub:
    def create_task(self, *a, **k):  # noqa: D401 - 测试桩
        raise AssertionError("gate 未拦住：动作已经进入任务派发")


class GateTestBase(unittest.TestCase):
    site = "client"

    def setUp(self):
        from pcc.db import Database
        self._old = _set_role(self.site)
        self.tmp = tempfile.mkdtemp(prefix="pcc-gate-")
        self.db = Database(os.path.join(self.tmp, "pcc.db"))
        self.db.init()
        self.db.insert("hosts", {
            "id": "h1", "name": "remote-1", "address": "10.0.0.9", "kind": "remote",
            "transport": "ssh", "ssh_user": "root", "ssh_port": 22, "ssh_key": None,
            "notes": "", "enabled": 1, "created_at": 1, "updated_at": 1,
        })

    def tearDown(self):
        _restore_role(self._old)

    # ---------------------------------------------------------------- helpers
    def _ctx(self):
        from pcc.db import to_dict
        from pcc.util import not_found

        db = self.db

        def host_or_404(self, host_id: str) -> dict:
            row = db.q1("SELECT * FROM hosts WHERE id=?", (host_id,))
            if row is None:
                raise not_found("unknown host")
            return to_dict(row)

        return type("Ctx", (), {"db": db, "hub": _Hub(), "reg": None,
                                "cfg": None, "host_or_404": host_or_404})()

    def _app(self, modname: str):
        import importlib
        from pcc.web import App, Router
        mod = importlib.import_module(f"pcc.{modname}")
        router = Router()
        mod.register(router, self._ctx())
        app = App(router, None)
        app.auth = _Auth()
        return app

    def _call(self, modname, method, path, body=None):
        """返回 (status, payload)；抛出的 ApiError 也折算成同样的形状。"""
        from pcc.util import ApiError
        from pcc.web import Request
        app = self._app(modname)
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
        return getattr(resp, "status", 200), {}

    def _host_names(self):
        return sorted(dict(r)["name"] for r in self.db.q("SELECT name FROM hosts"))


class ClientIsDeniedTest(GateTestBase):
    """client 实例：所有主机/密钥/分享写端点都必须是 403 role_denied。"""

    site = "client"

    def assert_denied(self, modname, method, path, body=None):
        status, payload = self._call(modname, method, path, body)
        self.assertEqual(status, 403, payload)
        self.assertEqual(payload.get("code"), "role_denied", payload)
        self.assertIn("capability", payload.get("detail") or {})
        return payload

    def test_create_host_is_denied_and_db_untouched(self):
        self.assert_denied("api_hosts", "POST", "/api/hosts",
                           {"name": "evil-host", "kind": "remote", "address": "1.2.3.4"})
        self.assertEqual(self._host_names(), ["remote-1"])

    def test_update_host_is_denied_and_db_untouched(self):
        self.assert_denied("api_hosts", "PATCH", "/api/hosts/h1", {"address": "9.9.9.9"})
        row = self.db.q1("SELECT address FROM hosts WHERE id='h1'")
        self.assertEqual(dict(row)["address"], "10.0.0.9")

    def test_delete_host_is_denied_and_db_untouched(self):
        self.assert_denied("api_hosts", "DELETE", "/api/hosts/h1")
        self.assertEqual(self._host_names(), ["remote-1"])

    def test_pull_key_create_is_denied(self):
        payload = self.assert_denied("api_pull", "POST", "/api/pull-keys",
                                     {"kernels": ["xray"]})
        self.assertEqual(payload["detail"]["capability"], "cores.server.control")

    def test_pull_key_revoke_is_denied(self):
        self.db.insert("pull_keys", {
            "id": "pk1", "key_hash": "h", "label": "l", "state": "ready",
            "host_id": "h1", "kernels": json.dumps(["xray"]),
            "created_by": "tester", "created_at": 1,
        })
        self.assert_denied("api_pull", "DELETE", "/api/pull-keys/pk1")
        row = self.db.q1("SELECT state FROM pull_keys WHERE id='pk1'")
        self.assertEqual(dict(row)["state"], "ready")     # 没被改成 revoked

    def test_share_live_action_is_denied(self):
        self.assert_denied("api_share_live", "POST", "/api/shares/live/action",
                           {"op": "revoke", "token": "tok", "provider": "xray"})

    def test_hosts_manage_capability_name_is_reported(self):
        payload = self.assert_denied("api_hosts", "POST", "/api/hosts", {"name": "x"})
        self.assertEqual(payload["detail"]["capability"], "hosts.manage")
        self.assertEqual(payload["detail"]["role"], "client")


class ServerIsAllowedTest(GateTestBase):
    """server 实例：同样的调用不得再被能力闸门拒（可以因业务原因失败）。"""

    site = "server"

    def test_host_crud_works(self):
        # 单机定位：能力闸门放行后，remote 创建/修改由业务层明确拒绝（409），
        # 不是 403 role_denied；删除历史记录用于清理，仍然允许。
        status, payload = self._call("api_hosts", "POST", "/api/hosts",
                                     {"name": "added-2", "kind": "remote",
                                      "address": "10.0.0.10"})
        self.assertEqual(status, 409, payload)
        self.assertEqual(payload.get("code"), "remote_host_unsupported")
        self.assertNotIn("added-2", self._host_names())
        status, payload = self._call("api_hosts", "PATCH", "/api/hosts/h1",
                                     {"address": "10.0.0.11"})
        self.assertEqual(status, 409, payload)
        self.assertEqual(payload.get("code"), "remote_host_readonly")
        status, payload = self._call("api_hosts", "POST", "/api/hosts",
                                     {"name": "local-2", "kind": "local",
                                      "address": "127.0.0.1"})
        self.assertEqual(status, 200, payload)
        self.assertIn("local-2", self._host_names())
        status, _ = self._call("api_hosts", "DELETE", "/api/hosts/h1")
        self.assertEqual(status, 200)
        self.assertNotIn("remote-1", self._host_names())

    def test_pull_key_reaches_business_validation(self):
        # 没有已安装的服务端内核 → 409 conflict，说明闸门已放行（不是 403）
        status, payload = self._call("api_pull", "POST", "/api/pull-keys",
                                     {"kernels": ["xray"]})
        self.assertEqual(status, 409, payload)
        self.assertNotEqual(payload.get("code"), "role_denied")

    def test_share_live_reaches_business_validation(self):
        # 缺 token → 400 bad_request，说明闸门已放行（不是 403 role_denied）
        status, payload = self._call("api_share_live", "POST", "/api/shares/live/action",
                                     {"op": "revoke"})
        self.assertEqual(status, 400, payload)
        self.assertNotEqual(payload.get("code"), "role_denied")


class RequireCapabilityHelperTest(unittest.TestCase):
    """role.require_capability 是唯一实现；api_system._require_capability 只是委派。"""

    def setUp(self):
        self._old = _set_role("client")

    def tearDown(self):
        _restore_role(self._old)

    def test_role_helper_raises_403(self):
        from pcc import role
        from pcc.util import ApiError
        with self.assertRaises(ApiError) as cm:
            role.require_capability("hosts.manage")
        self.assertEqual(cm.exception.status, 403)
        self.assertEqual(cm.exception.code, "role_denied")

    def test_api_system_helper_delegates(self):
        from pcc import api_system, role
        from pcc.util import ApiError
        with self.assertRaises(ApiError):
            api_system._require_capability("cores.server.control")
        role.require_capability("logs.read")          # 共享能力不抛

    def test_server_has_the_gated_capabilities(self):
        _restore_role(self._old)
        self._old = _set_role("server")
        from pcc import role
        for cap in ("hosts.manage", "cores.server.control", "share.manage"):
            role.require_capability(cap)              # 不抛

    def test_client_lacks_them(self):
        from pcc import role
        for cap in ("hosts.manage", "cores.server.control", "share.manage",
                    "nodes.manage", "batch.deploy"):
            self.assertFalse(role.allowed(cap), cap)


if __name__ == "__main__":
    unittest.main()
