"""`POST /api/actions` 的角色能力集成测试（审核发现 E）。

已有 `test_role_guard.py` 只测了映射表与单个端点，**没有**跑完整的派发路径。
这里的差别很关键：dispatch 是"先查库/查 manifest，再判能力"的链路，
所以必须用真实 Router + App + 真实临时 DB + 真实 manifest 注册表，
否则测不出"闸门到底在查库前还是查库后"。

锁死的行为：
  1. client 实例派发 `core.install.server`（manifest 里 role=server）→ 403 role_denied。
  2. client 实例派发 `batch.deploy`（没有对应 manifest 动作，但属于 batch.* 能力族）
     → 仍然是 403 role_denied，**不是** 404（否则等于拿"动作存不存在"当拒绝理由）。
  3. 共享动作（`logs.view` / `logs.view.client`）不得因角色被拒。
  4. server 实例派发同一动作不被能力闸门拒。

注意（R-15）：**不要**用重载 pcc.* 模块的方式来隔离角色，那会让别的测试模块
持有另一份 pcc 对象；只改 CONFIG.role。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))
MANIFESTS = os.path.join(ROOT, "manifests")


def _set_role(value: str) -> str:
    from pcc.config import CONFIG
    old = CONFIG.role
    CONFIG.role = value
    return old


def _restore_role(old: str) -> None:
    from pcc.config import CONFIG
    CONFIG.role = old


class _Auth:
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


class _Ctx:
    """最小的真实 Ctx：db / hub / reg 都是真货，只有 pty 相关字段留空。

    `host_or_404` / `project_or_404` 必须写成实例方法（dispatch 里用
    `ctx.host_or_404(...)` 调用，写成闭包会被绑成方法而多传一个 self）。
    """

    def __init__(self, db, hub, reg):
        from pcc.db import to_dict
        from pcc.util import not_found
        self.db = db
        self.hub = hub
        self.reg = reg
        self.cfg = None
        self._to_dict = to_dict
        self._not_found = not_found

    def host_or_404(self, host_id: str):
        row = self.db.q1("SELECT * FROM hosts WHERE id=?", (host_id,))
        if row is None:
            raise self._not_found("unknown host")
        return self._to_dict(row)

    def project_or_404(self, project_id: str):
        proj = self.reg.project(project_id) if project_id else None
        if proj is None:
            raise self._not_found(f"unknown project '{project_id}'")
        return proj


class DispatchBase(unittest.TestCase):
    site = "client"

    def setUp(self):
        from pcc.actions import Registry
        from pcc.db import Database
        from pcc.hub import Hub
        self._old = _set_role(self.site)
        self.tmp = tempfile.mkdtemp(prefix="pcc-dispatch-")
        self.db = Database(os.path.join(self.tmp, "pcc.db"))
        self.db.init()
        self.db.insert("hosts", {
            "id": "local", "name": "local", "address": "127.0.0.1", "kind": "local",
            "transport": "local", "notes": "", "enabled": 1,
            "created_at": 1, "updated_at": 1,
        })
        self.reg = Registry(MANIFESTS)
        self.assertFalse(self.reg.errors, self.reg.errors)
        self.hub = Hub(self.db)
        self.app = self._app()

    def tearDown(self):
        _restore_role(self._old)

    def _app(self):
        from pcc import api_tasks
        from pcc.web import App, Router

        ctx = _Ctx(self.db, self.hub, self.reg)
        router = Router()
        api_tasks.register(router, ctx)
        app = App(router, None)
        app.auth = _Auth()
        return app

    def dispatch(self, action_id, project_id="sing-box", role=None,
                 confirm=None, params=None, host_id="local"):
        from pcc.util import ApiError
        from pcc.web import Request
        body = {"host_id": host_id, "project_id": project_id,
                "action_id": action_id, "params": params or {}}
        if role:
            body["role"] = role
        if confirm:
            body["confirm"] = confirm
        req = Request()
        req.method = "POST"
        req.path = "/api/actions"
        req.body = json.dumps(body).encode()
        req.ctx = {"user": {"username": "tester"}, "csrf": True}
        req.client_ip = "127.0.0.1"
        try:
            resp = self.app.handle(req)
        except ApiError as e:
            return {"status": e.status, "code": e.code, "message": e.message,
                    "detail": getattr(e, "detail", None)}
        payload = getattr(resp, "body", b"") or {}
        if isinstance(payload, dict):
            data = dict(payload)
        else:
            try:
                data = json.loads(payload.decode() or "{}")
            except (ValueError, AttributeError):
                data = {}
        return {"status": getattr(resp, "status", 200), **data}

    def assert_role_denied(self, out):
        self.assertEqual(out["status"], 403, out)
        self.assertEqual(out["code"], "role_denied", out)
        self.assertIn("capability", out.get("detail") or {}, out)

    def task_actions(self):
        return [dict(r)["action"] for r in self.db.q("SELECT action FROM tasks")]


class ClientDispatchDeniedTest(DispatchBase):
    site = "client"

    def test_core_install_server_is_denied_before_manifest_lookup(self):
        """显式声明 role=server → 第一道闸门（查库前）就拒。"""
        for aid in ("core.install.server",):
            self.assert_role_denied(self.dispatch(aid, role="server",
                                                  confirm=aid))
        self.assertEqual(self.task_actions(), [])

    def test_core_install_server_is_denied_by_manifest_role_gate(self):
        """不声明 role → 第一道按当前角色放行，第二道按 manifest 的 server 拒。"""
        out = self.dispatch("core.install.server", confirm="core.install.server")
        self.assert_role_denied(out)
        self.assertEqual(out["detail"]["capability"], "cores.server.control")
        self.assertEqual(self.task_actions(), [])

    def test_batch_deploy_is_denied_not_not_found(self):
        """batch.deploy 没有 manifest 动作；拒绝理由必须是能力，而不是 404。"""
        out = self.dispatch("batch.deploy", confirm="batch.deploy")
        self.assert_role_denied(out)
        self.assertEqual(out["detail"]["capability"], "batch.deploy")

    def test_unknown_action_in_restricted_family_is_denied(self):
        out = self.dispatch("batch.something_new")
        self.assert_role_denied(out)

    def test_node_delete_is_denied(self):
        out = self.dispatch("node.delete", project_id="xray", role="server")
        self.assert_role_denied(out)

    def test_shared_action_is_not_role_denied(self):
        """共享动作允许 4xx（找不到/参数不对），但绝不允许是 role_denied。"""
        for aid in ("logs.view", "logs.view.client"):
            out = self.dispatch(aid, role=None)
            self.assertNotEqual(out.get("code"), "role_denied", (aid, out))
            self.assertLess(out["status"], 500, (aid, out))
        self.assertIn("logs.view.client", self.task_actions())

    def test_host_or_action_missing_is_not_role_denied(self):
        """共享动作 + 不存在的 host：是 404，不是角色拒绝（证明闸门没扩大打击面）。"""
        out = self.dispatch("logs.view", host_id="nope")
        self.assertEqual(out["status"], 404, out)
        self.assertNotEqual(out.get("code"), "role_denied")

    def test_client_core_action_still_allowed(self):
        """client 自己的内核动作不能被误拒（R-1 的 B1 回归点）。"""
        out = self.dispatch("core.install.client", project_id="sing-box",
                            confirm="core.install.client")
        self.assertNotEqual(out.get("code"), "role_denied", out)


class ServerDispatchTest(DispatchBase):
    site = "server"

    def test_server_can_dispatch_server_action(self):
        out = self.dispatch("service.restart", confirm="service.restart")
        self.assertNotEqual(out.get("code"), "role_denied", out)
        self.assertTrue(out.get("ok"), out)
        self.assertIn("service.restart", self.task_actions())

    def test_server_install_is_not_role_denied(self):
        """core.install.server 是 pty 动作：server 侧可以过闸门，失败原因是别的。"""
        out = self.dispatch("core.install.server", confirm="core.install.server")
        self.assertNotEqual(out.get("code"), "role_denied", out)
        self.assertEqual(out["status"], 409, out)
        self.assertEqual(out["code"], "interactive_action_requires_pty", out)

    def test_server_cannot_dispatch_client_only_import(self):
        """server 实例派发 client 专属动作：仍按能力表拒绝（cores.client.control）。"""
        out = self.dispatch("core.install.client", confirm="core.install.client")
        self.assert_role_denied(out)

    def test_server_shared_action_ok(self):
        out = self.dispatch("logs.view")
        self.assertNotEqual(out.get("code"), "role_denied", out)
        self.assertIn("ok", out, out)


if __name__ == "__main__":
    unittest.main()
