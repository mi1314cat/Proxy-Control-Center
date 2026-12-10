"""「节点」页删除链路（用户视角走查 P0-1，RN 2026-12-10）。

用户点了「删除选中」→ 弹窗里是英文 `Re-send with confirm='node.delete'`，任务
根本派不出去（428）；把 confirm 改对之后仍然不通：`_dispatch_node_delete` 选的是
pty 版 `node.delete`，任务直接 failed「动作需要交互式终端…请用 POST /api/pty/sessions」。

这里把修好的**三条**行为钉死：

  1. **确认令牌是族 id**（`node.delete`），前端不再写死 `'DELETE'`；428 的文案
     是中文人话，不再把 API 原文透给用户。
  2. **优先选非交互动作**（同族里 `exec.kind != pty` 且内核能力满足，
     例如 `node.delete.machine`）——任务派给 `node.delete.machine`，
     参数是它自己的 schema（`name`，一次一个节点），不是 `node_keys`。
  3. **没有非交互入口 → 409 + 0 任务**：说清"该内核没有非交互删除入口
     （缺 conf/node.sh），请用原生菜单"，绝不建一个必然失败的任务。

前端部分用源码断言（同一份测试里），保证 `confirm` 值只有一处真源。
"""
from __future__ import annotations

import os
import sys
import tempfile
import types
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))
MANIFESTS = os.path.join(ROOT, "manifests")
WEB = os.path.join(ROOT, "web", "src")


def _web(*parts: str) -> str:
    with open(os.path.join(WEB, *parts), encoding="utf-8") as fh:
        return fh.read()


class _NodeDeleteBase(unittest.TestCase):
    """真实 DB + 真实 manifest 注册表；只把内核能力表换成桩。"""

    def setUp(self):
        from pcc import kernelcli
        from pcc.actions import Registry
        from pcc.config import CONFIG
        from pcc.db import Database
        from pcc.hub import Hub

        self._old_role = CONFIG.role
        CONFIG.role = "server"          # nodes.manage 只在 server 角色上有
        self._caps = kernelcli.capabilities
        self.tmp = tempfile.mkdtemp(prefix="pcc-nodedel-")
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
            ctx={"user": {"username": "tester"}}, client_ip="127.0.0.1")

    def tearDown(self):
        from pcc import kernelcli
        from pcc.config import CONFIG
        kernelcli.capabilities = self._caps
        CONFIG.role = self._old_role

    # ------------------------------------------------------------- 内核能力桩
    def caps_support_remove(self):
        from pcc import kernelcli
        kernelcli.capabilities = lambda k: {
            "commands": {"server.node.remove": {"supported": True}}}

    def caps_missing_entry(self):
        from pcc import kernelcli
        kernelcli.capabilities = lambda k: {
            "commands": {"server.node.remove": {
                "supported": False, "reason": "缺少 conf/node.sh（删除入口）"}}}

    # ------------------------------------------------------------------ 调用
    def _nodes(self, project_id: str, names: list[str] | None = None,
               role: str = "server") -> list[dict]:
        rows = []
        for i, name in enumerate(names or ["reality-04"]):
            rows.append({"id": f"node{i}", "host_id": "local",
                         "project_id": project_id, "role": role,
                         "node_key": name, "name": name})
        return rows

    def _dispatch(self, project_id: str, confirm="node.delete",
                  names: list[str] | None = None) -> dict:
        from pcc import api_system
        return api_system._dispatch_node_delete(
            self.ctx, self.req, self._nodes(project_id, names), confirm)

    def _tasks(self) -> list[dict]:
        from pcc.db import to_dict
        return [to_dict(r) for r in self.db.q("SELECT * FROM tasks ORDER BY created_at")]

    def _task_params(self) -> list[dict]:
        """任务的 params 列（`to_dict` 已经解成 dict）。"""
        return [t.get("params") or {} for t in self._tasks()]

    def _assert_409(self, project_id: str):
        from pcc.util import ApiError
        with self.assertRaises(ApiError) as caught:
            self._dispatch(project_id)
        err = caught.exception
        self.assertEqual(err.status, 409, err.message)
        self.assertEqual(self._tasks(), [], "没有非交互入口时不允许建任务")
        return err


class PreferNonInteractiveTests(_NodeDeleteBase):
    """有非交互入口的内核：优先它，且参数对得上它的 schema。"""

    def test_mihomo_picks_machine_not_pty(self):
        """mihomo 清单里 pty `node.delete` 与 `node.delete.machine` 并存。"""
        self.caps_support_remove()
        out = self._dispatch("mihomo", names=["reality-04"])
        self.assertTrue(out["ok"])
        self.assertEqual(len(out["task_ids"]), 1)
        tasks = self._tasks()
        self.assertEqual([t["action"] for t in tasks], ["node.delete.machine"])
        self.assertEqual(tasks[0]["state"], "queued")

    def test_singbox_picks_machine_not_pty(self):
        self.caps_support_remove()
        out = self._dispatch("sing-box")
        self.assertTrue(out["ok"])
        self.assertEqual([t["action"] for t in self._tasks()], ["node.delete.machine"])

    def test_xray_only_machine_is_used(self):
        """xray 没有 pty 版（已下线）：仍然要能把删除派发出去。"""
        self.caps_support_remove()
        out = self._dispatch("xray")
        self.assertTrue(out["ok"])
        self.assertEqual([t["action"] for t in self._tasks()], ["node.delete.machine"])

    def test_params_match_machine_schema(self):
        """`node.delete.machine` 的参数是 `name`（不是旧代码里的 `node_keys`）。

        这条是二次坑：只把 pty 换成 machine、参数不改的话，任务会在执行器里
        因为 `unknown parameters: node_keys` 再失败一次。
        """
        self.caps_support_remove()
        self._dispatch("mihomo", names=["reality-04"])
        self.assertEqual(self._task_params(), [{"name": "reality-04"}])

    def test_one_task_per_node(self):
        """非交互入口一次删一个：选两个节点 = 两个任务（各自独立成败）。"""
        self.caps_support_remove()
        out = self._dispatch("mihomo", names=["reality-04", "reality-05"])
        self.assertEqual(len(out["task_ids"]), 2)
        self.assertEqual([p["name"] for p in self._task_params()],
                         ["reality-04", "reality-05"])

    def test_task_title_is_chinese(self):
        self.caps_support_remove()
        self._dispatch("mihomo", names=["reality-04"])
        self.assertIn("删除节点", self._tasks()[0]["title"])

    def test_audit_records_the_dispatched_action(self):
        self.caps_support_remove()
        self._dispatch("mihomo")
        rows = self.db.q("SELECT * FROM audit")
        blob = " ".join(str(dict(r).get("detail") or "") for r in rows)
        self.assertIn("node.delete.machine", blob)


class NoMachineEntryTests(_NodeDeleteBase):
    """没有非交互入口：409 + 人话 + 0 任务（绝不建必然失败的任务）。"""

    def test_hysteria2_has_only_pty_menu(self):
        """hysteria2 清单里只有 pty `node.delete`。"""
        self.caps_support_remove()
        err = self._assert_409("hysteria2")
        self.assertIn("非交互删除入口", err.message)
        self.assertIn("原生菜单", err.message)
        self.assertEqual((err.detail or {}).get("skipped")[0]["code"], "no_machine_entry")

    def test_xray_without_conf_node_sh_is_409(self):
        """内核自己说缺 conf/node.sh → 不派发，409 说清缺什么、去哪删。"""
        self.caps_missing_entry()
        err = self._assert_409("xray")
        self.assertIn("缺 conf/node.sh", err.message)
        self.assertIn("请改用", err.message)

    def test_message_has_no_english_api_jargon(self):
        self.caps_missing_entry()
        err = self._assert_409("xray")
        for word in ("Re-send with confirm", "No project could accept",
                     "high-risk operation"):
            self.assertNotIn(word, err.message)


class ConfirmTokenTests(_NodeDeleteBase):
    """确认令牌：前端发 `node.delete`；后端认族 id 或具体动作 id。"""

    def test_wrong_confirm_is_428_in_chinese(self):
        from pcc.util import ApiError
        self.caps_support_remove()
        with self.assertRaises(ApiError) as caught:
            self._dispatch("mihomo", confirm="DELETE")
        err = caught.exception
        self.assertEqual(err.status, 428, err.message)
        self.assertEqual(err.code, "confirmation_required")
        self.assertIn("不可逆", err.message)
        self.assertIn("确认", err.message)
        # 不再把 API 原文透给用户
        for word in ("Re-send with confirm", "high-risk operation"):
            self.assertNotIn(word, err.message)
        self.assertEqual((err.detail or {}).get("confirm"), "node.delete")
        self.assertEqual(self._tasks(), [])

    def test_family_token_is_accepted_even_when_action_is_machine(self):
        """前端只发族令牌 `node.delete`，而真正派发的动作是 `node.delete.machine`。"""
        from pcc import api_system
        self.caps_support_remove()
        self.assertEqual(api_system.NODE_DELETE_CONFIRM, "node.delete")
        out = self._dispatch("mihomo", confirm=api_system.NODE_DELETE_CONFIRM)
        self.assertTrue(out["ok"])
        self.assertEqual([t["action"] for t in self._tasks()], ["node.delete.machine"])

    def test_action_id_is_also_accepted(self):
        """直打 API 的调用方发具体动作 id 也认（向后兼容，不逼人背族令牌）。"""
        self.caps_support_remove()
        out = self._dispatch("mihomo", confirm="node.delete.machine")
        self.assertTrue(out["ok"])

    def test_missing_confirm_is_428(self):
        from pcc.util import ApiError
        self.caps_support_remove()
        with self.assertRaises(ApiError) as caught:
            self._dispatch("mihomo", confirm=None)
        self.assertEqual(caught.exception.status, 428)


class FrontendContractTests(unittest.TestCase):
    """前端只认一处真源：`NODE_DELETE_CONFIRM`，且不再写死 'DELETE'。"""

    def test_token_is_exported_once(self):
        api_ts = _web("lib", "api.ts")
        self.assertIn("export const NODE_DELETE_CONFIRM = 'node.delete'", api_ts)

    def test_workspace_uses_the_token(self):
        page = _web("pages", "KernelWorkspace.tsx")
        self.assertIn("NODE_DELETE_CONFIRM", page)
        self.assertIn("confirm: NODE_DELETE_CONFIRM", page)
        self.assertNotIn("confirm: 'DELETE'", page)

    def test_page_does_not_leak_backend_english(self):
        page = _web("pages", "KernelWorkspace.tsx")
        self.assertNotIn("Re-send with confirm", page)
        # 428 必须翻成人话再给用户看
        self.assertIn("删除是不可逆操作", page)

    def test_page_reads_task_ids_not_task_id(self):
        """后端返回 `task_ids`（可能多条）；以前前端读 `task_id` 永远打不开任务。"""
        page = _web("pages", "KernelWorkspace.tsx")
        self.assertIn("r?.task_ids", page)


class DeleteCapabilityFlagTests(_NodeDeleteBase):
    """`GET /api/nodes/{id}` 的 `capabilities.delete` 必须与真实可删性一致。"""

    def _flag(self, project_id: str) -> dict:
        from pcc import api_system
        from pcc.db import to_dict
        self.db.insert("nodes", {
            "id": f"n-{project_id}", "host_id": "local", "project_id": project_id,
            "role": "server", "node_key": "n1", "name": "n1",
            "created_at": 1, "updated_at": 1,
        })
        row = self.db.q1("SELECT * FROM nodes WHERE project_id=?", (project_id,))
        node = to_dict(row)
        # 复用 get_node 里的同一份判定（不重写口径）
        act, why = api_system._pick_node_delete(self.ctx, project_id, "server")
        return {"delete": act is not None, "reason": why}

    def test_machine_kernels_report_deletable(self):
        self.caps_support_remove()
        for pid in ("xray", "mihomo", "sing-box"):
            self.assertTrue(self._flag(pid)["delete"], pid)

    def test_pty_only_kernel_is_not_deletable(self):
        self.caps_support_remove()
        self.assertFalse(self._flag("hysteria2")["delete"])

    def test_capability_missing_is_not_deletable(self):
        self.caps_missing_entry()
        self.assertFalse(self._flag("xray")["delete"])


if __name__ == "__main__":
    unittest.main()


class _Auth:
    """最小 admin 认证桩：`/api/nodes/bulk-delete` 声明的 `auth="admin"`。"""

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


class BulkDeleteRouteTests(_NodeDeleteBase):
    """走真实 Router：确认 `POST /api/nodes/bulk-delete` 的**契约面**也是对的。

    前端只发 `{ids, confirm:'node.delete'}`；这里从 HTTP 这一层再验一次
    428/409/成功三种返回，避免"单元函数对了、路由还是老样子"。
    """

    def setUp(self):
        super().setUp()
        from pcc import api_system
        from pcc.web import App, Router

        router = Router()
        api_system.register(router, self.ctx)
        self.app = App(router, None)
        self.app.auth = _Auth()
        for i, name in enumerate(("reality-04", "reality-05")):
            self.db.insert("nodes", {
                "id": f"n{i}", "host_id": "local", "project_id": "mihomo",
                "role": "server", "node_key": name, "name": name,
                "created_at": 1, "updated_at": 1,
            })

    def _post(self, body: dict) -> dict:
        import json as _json
        from pcc.util import ApiError
        from pcc.web import Request

        req = Request()
        req.method = "POST"
        req.path = "/api/nodes/bulk-delete"
        req.body = _json.dumps(body).encode()
        req.ctx = {"user": {"username": "tester", "role": "admin"}, "csrf": True}
        req.client_ip = "127.0.0.1"
        try:
            resp = self.app.handle(req)
        except ApiError as e:
            return {"status": e.status, "code": e.code, "message": e.message,
                    "detail": getattr(e, "detail", None)}
        payload = getattr(resp, "body", b"") or b""
        if isinstance(payload, bytes):
            data = _json.loads(payload.decode() or "{}")
        else:
            data = dict(payload)
        return {"status": getattr(resp, "status", 200), **data}

    def test_frontend_payload_works(self):
        self.caps_support_remove()
        out = self._post({"ids": ["n0", "n1"], "confirm": "node.delete"})
        self.assertEqual(out["status"], 200, out)
        self.assertEqual(len(out["task_ids"]), 2)
        self.assertEqual([t["action"] for t in self._tasks()],
                         ["node.delete.machine", "node.delete.machine"])

    def test_old_delETE_token_is_428(self):
        self.caps_support_remove()
        out = self._post({"ids": ["n0"], "confirm": "DELETE"})
        self.assertEqual(out["status"], 428, out)
        self.assertIn("不可逆", out["message"])
        self.assertEqual(self._tasks(), [])

    def test_no_machine_entry_is_409_with_zero_tasks(self):
        self.caps_missing_entry()
        out = self._post({"ids": ["n0"], "confirm": "node.delete"})
        self.assertEqual(out["status"], 409, out)
        self.assertIn("缺 conf/node.sh", out["message"])
        self.assertEqual(self._tasks(), [])
