"""hysteria2 批量删除改走它自己的旁路端点（RN 2026-12-10，任务 R1）。

背景：`POST /api/nodes/bulk-delete` 对 hy2 一直如实 409 —— 清单里只有 pty 版
`node.delete`，而 kctl 也没有 `server.node.remove`，任务队列根本派不出去。
但 hy2 自己有一个**非交互**端点：
`POST /api/client/hysteria2/node/delete {node, confirm:"DELETE"}`
（实现是 `hy2.node_delete` → `kctl server node delete --name N`，内核先备份再删）。

所以 `_dispatch_node_delete` 对 hysteria2 改成：没有非交互 kctl 入口时，直接
走这条旁路（同步执行、不建任务），但护栏一个都不能少：

  1. 可用时派发到旁路，回执 `backend == "hy2-client-api"`，审计 action_id
     记 `node.delete.hy2`；
  2. 旁路不可用（未装 kctl / 旧 kctl 没有 server.node.delete）→ 仍然如实
     409 + 0 任务，并把旁路的原因拼进说明；
  3. 门控不变：confirm 错 → 428；非 admin → 403；参数按 hy2 自己的契约校验。

这里不碰真实 hy2 / kctl：`kernelcli.find_kctl` / `kernelcli.capabilities` 与
`hy2.node_delete` 全部用桩，只验证**派发链路**。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))
MANIFESTS = os.path.join(ROOT, "manifests")


class _Auth:
    """最小认证桩；`admin=False` 时回 403（模拟非管理员登录）。"""

    def __init__(self, admin: bool = True):
        self.admin = admin

    def authenticate_user(self, req):
        req.ctx["user"] = {"id": 1, "username": "tester",
                           "role": "admin" if self.admin else "user"}
        return req.ctx["user"]

    def require_admin(self, req):
        if not self.admin:
            from pcc.util import ApiError
            raise ApiError(403, "forbidden", "admin required")

    def check_csrf(self, req):
        return None


class Hy2DeleteBase(unittest.TestCase):
    """真实 manifest 注册表 + 真实 DB；只把 kctl 与旁路实现换成桩。"""

    def setUp(self):
        from pcc import kernelcli
        from pcc.actions import Registry
        from pcc.config import CONFIG
        from pcc.db import Database
        from pcc.hub import Hub

        self._old_role = CONFIG.role
        CONFIG.role = "server"          # nodes.manage 只在 server 角色上
        self._find_kctl = kernelcli.find_kctl
        self._caps = kernelcli.capabilities

        self.tmp = tempfile.mkdtemp(prefix="pcc-hy2-del-")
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
        self.ctx = types.SimpleNamespace(db=self.db, hub=self.hub, reg=self.reg,
                                         cfg=None)
        self.req = types.SimpleNamespace(
            ctx={"user": {"username": "tester", "role": "admin"}},
            client_ip="127.0.0.1")
        self.calls = []

    def tearDown(self):
        from pcc import kernelcli
        from pcc.config import CONFIG
        kernelcli.find_kctl = self._find_kctl
        kernelcli.capabilities = self._caps
        CONFIG.role = self._old_role

    # ------------------------------------------------------------- 内核能力桩
    def kctl_present(self, delete_supported: bool = True):
        """装好 kctl；能力表只回答 `server.node.delete`（hy2 旁路的唯一写路径）。"""
        from pcc import kernelcli
        kernelcli.find_kctl = lambda project: "/usr/local/bin/kctl.sh"
        kernelcli.capabilities = lambda project: {
            "commands": {
                "server.node.delete": {
                    "supported": bool(delete_supported),
                    **({} if delete_supported else {
                        "reason": "旧版 kctl.sh 没有 server.node.delete"}),
                },
                "server.node.remove": {"supported": False,
                                       "reason": "hy2 没有这条 kctl 命令"},
            }
        }

    def kctl_missing(self):
        from pcc import kernelcli
        kernelcli.find_kctl = lambda project: ""
        kernelcli.capabilities = lambda project: None

    # ------------------------------------------------------------------ 旁路桩
    def patch_bypass(self, *, removed: bool = True, error: Exception | None = None):
        """把 `hy2.node_delete` 换成记录调用的桩（被测代码调的就是它）。"""
        from pcc import hy2

        def _fake(values):
            self.calls.append(dict(values))
            if error is not None:
                raise error
            return {"ok": True, "node": values["node"], "removed": removed,
                    "already_gone": not removed,
                    "backup": "/tmp/hy2-node-del-bak",
                    "removed_paths": [], "unit": "hysteria-server@" + values["node"],
                    "message": "节点已删除"}

        patcher = mock.patch.object(hy2, "node_delete", side_effect=_fake)
        patcher.start()
        self.addCleanup(patcher.stop)

    # ------------------------------------------------------------------ 调用
    def _nodes(self, names: list[str] | None = None,
               role: str = "server") -> list[dict]:
        out = []
        for i, name in enumerate(names or ["hy-node1"]):
            out.append({"id": f"node{i}", "host_id": "local",
                        "project_id": "hysteria2", "role": role,
                        "node_key": name, "name": name})
        return out

    def _dispatch(self, confirm="node.delete",
                  names: list[str] | None = None) -> dict:
        from pcc import api_system
        return api_system._dispatch_node_delete(
            self.ctx, self.req, self._nodes(names), confirm)

    def _tasks(self) -> list[dict]:
        from pcc.db import to_dict
        return [to_dict(r) for r in self.db.q("SELECT * FROM tasks")]

    def _audit_blob(self) -> str:
        rows = self.db.q("SELECT * FROM audit")
        return " ".join(str(dict(r).get("detail") or "") for r in rows)

    def _assert_409(self):
        from pcc.util import ApiError
        with self.assertRaises(ApiError) as caught:
            self._dispatch()
        err = caught.exception
        self.assertEqual(err.status, 409, err.message)
        self.assertEqual(self._tasks(), [], "旁路不可用时不允许建任务")
        return err


class BypassAvailableTests(Hy2DeleteBase):
    """① hy2 可用：派发到旁路（同步、不建任务），回执带 backend 标记。"""

    def test_dispatches_to_the_hy2_bypass(self):
        self.kctl_present()
        self.patch_bypass()
        out = self._dispatch(names=["hy-node1"])
        self.assertTrue(out["ok"])
        self.assertEqual(out["task_ids"], [], "旁路是同步调用，不建任务")
        self.assertEqual([c["node"] for c in self.calls], ["hy-node1"])
        self.assertEqual(self._tasks(), [])
        self.assertEqual(len(out["dispatched"]), 1)
        item = out["dispatched"][0]
        self.assertEqual(item["name"], "hy-node1")
        self.assertEqual(item["backend"], "hy2-client-api")
        self.assertEqual(item["node_id"], "node0")
        self.assertIn("source", item)

    def test_audit_uses_the_hy2_action_id(self):
        self.kctl_present()
        self.patch_bypass()
        self._dispatch()
        blob = self._audit_blob()
        self.assertIn("node.delete.hy2", blob)
        self.assertIn("hy2-client-api", blob)

    def test_each_node_is_one_bypass_call(self):
        """旁路一次删一个（--name N）：两个节点 = 两次调用，互不牵连。"""
        self.kctl_present()
        self.patch_bypass()
        out = self._dispatch(names=["hy-node1", "hy-node2"])
        self.assertEqual([c["node"] for c in self.calls], ["hy-node1", "hy-node2"])
        self.assertEqual([d["name"] for d in out["dispatched"]],
                         ["hy-node1", "hy-node2"])

    def test_one_failure_does_not_block_the_next(self):
        """第二个节点失败：第一个照删，失败项进 skipped，不建任务。"""
        from pcc.kernelcli import CliError
        self.kctl_present()
        calls = {"n": 0}

        def _fake(values):
            calls["n"] += 1
            self.calls.append(dict(values))
            if calls["n"] == 2:
                raise CliError("hysteria2", "INTERNAL", "unit 还在跑")
            return {"ok": True, "node": values["node"], "removed": True,
                    "backup": "", "removed_paths": [], "unit": ""}

        with mock.patch("pcc.hy2.node_delete", side_effect=_fake):
            out = self._dispatch(names=["hy-node1", "hy-node2"])
        self.assertEqual(out["task_ids"], [])
        self.assertEqual([d["name"] for d in out["dispatched"]], ["hy-node1"])
        self.assertEqual(out["skipped"][0]["name"], "hy-node2")
        self.assertIn("hy2 旁路删除失败", out["skipped"][0]["reason"])

    def test_name_follows_hy2_contract(self):
        """参数按 hy2 自己的契约走：`node` + `confirm:"DELETE"`，名字小写。"""
        self.kctl_present()
        self.patch_bypass()
        self._dispatch(names=["HY-Node1"])
        self.assertEqual(self.calls[0]["node"], "hy-node1")
        self.assertEqual(self.calls[0]["confirm"], "DELETE")

    def test_default_reserved_name_is_skipped_not_sent(self):
        """`default` 是整机默认节点，hy2 的契约拒绝它；不回旁路硬删。"""
        self.kctl_present()
        self.patch_bypass()
        from pcc.util import ApiError
        with self.assertRaises(ApiError) as caught:
            self._dispatch(names=["default"])
        self.assertEqual(caught.exception.status, 409)
        self.assertEqual(self.calls, [], "保留名不允许发到 hy2 旁路")
        self.assertEqual(self._tasks(), [])


class BypassUnavailableTests(Hy2DeleteBase):
    """② 旁路不可用：仍然如实 409 + 0 任务。"""

    def test_no_kctl_is_409_with_zero_tasks(self):
        self.kctl_missing()
        self.patch_bypass()
        err = self._assert_409()
        self.assertIn("非交互删除入口", err.message)
        self.assertIn("旁路", err.message)
        self.assertIn("找不到 Hysteria2 的 kctl.sh", err.message)
        self.assertEqual(self.calls, [], "不可用时一次旁路都不许调")
        self.assertEqual((err.detail or {}).get("skipped")[0]["code"],
                         "no_machine_entry")

    def test_old_kctl_without_server_node_delete_is_409(self):
        self.kctl_present(delete_supported=False)
        self.patch_bypass()
        err = self._assert_409()
        self.assertIn("server.node.delete", err.message)
        self.assertEqual(self.calls, [])
        self.assertEqual(self._tasks(), [])


class GateTests(Hy2DeleteBase):
    """③ 门控：confirm 错 428；非 admin 403（走真实路由的 auth 声明）。"""

    def test_wrong_confirm_is_428_and_never_calls_bypass(self):
        from pcc.util import ApiError
        self.kctl_present()
        self.patch_bypass()
        with self.assertRaises(ApiError) as caught:
            self._dispatch(confirm="DELETE")
        err = caught.exception
        self.assertEqual(err.status, 428, err.message)
        self.assertEqual(err.code, "confirmation_required")
        self.assertIn("不可逆", err.message)
        self.assertEqual(self.calls, [], "confirm 不对时一次旁路都不许调")
        self.assertEqual(self._tasks(), [])

    def test_missing_confirm_is_428(self):
        from pcc.util import ApiError
        self.kctl_present()
        self.patch_bypass()
        with self.assertRaises(ApiError) as caught:
            self._dispatch(confirm=None)
        self.assertEqual(caught.exception.status, 428)

    def test_non_admin_is_403_at_the_route(self):
        """路由声明 `auth="admin"`：非管理员在进 handler 之前就被挡掉。"""
        from pcc import api_system
        from pcc.web import App, Router

        self.kctl_present()
        self.patch_bypass()
        self.db.insert("nodes", {
            "id": "n0", "host_id": "local", "project_id": "hysteria2",
            "role": "server", "node_key": "hy-node1", "name": "hy-node1",
            "created_at": 1, "updated_at": 1,
        })
        router = Router()
        api_system.register(router, self.ctx)
        app = App(router, None)
        app.auth = _Auth(admin=False)

        from pcc.util import ApiError
        from pcc.web import Request
        req = Request()
        req.method = "POST"
        req.path = "/api/nodes/bulk-delete"
        req.body = json.dumps({"ids": ["n0"], "confirm": "node.delete"}).encode()
        req.ctx = {"user": {"username": "tester"}, "csrf": True}
        req.client_ip = "127.0.0.1"
        with self.assertRaises(ApiError) as caught:
            app.handle(req)
        self.assertEqual(caught.exception.status, 403)
        self.assertEqual(self.calls, [], "403 之后绝不能再碰旁路")
        self.assertEqual(self._tasks(), [])


if __name__ == "__main__":
    unittest.main()
