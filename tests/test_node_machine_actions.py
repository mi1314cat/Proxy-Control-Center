"""无终端建/删节点（manifest 动作 + builtin 实现）。

用户的核心诉求："别什么都甩给我一个终端"。内核已经把非交互入口做出来了，
这里把它接成 manifest 动作，交互菜单作为逃生门保留。
"""
from __future__ import annotations

import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc import actions, builtins, kernelcli  # noqa: E402


class MachineActionManifestTests(unittest.TestCase):
    def setUp(self):
        self._old = os.environ.get("PCC_MANIFESTS")
        os.environ["PCC_MANIFESTS"] = os.path.join(ROOT, "manifests")

    def tearDown(self):
        if self._old is None:
            os.environ.pop("PCC_MANIFESTS", None)
        else:
            os.environ["PCC_MANIFESTS"] = self._old

    def test_three_kernels_expose_machine_actions(self):
        reg = actions.init_registry()
        reg.reload() if hasattr(reg, "reload") else None
        for kid in ("mihomo", "xray", "sing-box"):
            proj = reg.project(kid)
            self.assertIsNotNone(proj, kid)
            for aid in ("node.create.machine", "node.delete.machine"):
                act = proj.action(aid)
                self.assertIsNotNone(act, f"{kid}/{aid} 缺失")
                self.assertEqual((act.exec or {}).get("kind"), "builtin")
                self.assertIn((act.exec or {}).get("name"), builtins.BUILTINS)

    def test_interactive_actions_are_still_there(self):
        """逃生门保留：交互式 node.create 仍然在（不删用户的既有路径）。"""
        os.environ["PCC_MANIFESTS"] = os.path.join(ROOT, "manifests")
        reg = actions.init_registry()
        for kid in ("mihomo", "xray", "sing-box"):
            act = reg.project(kid).action("node.create")
            self.assertIsNotNone(act, f"{kid} 的交互式 node.create 不该被删")
            self.assertEqual((act.exec or {}).get("kind"), "pty")


class MachineBuiltinTests(unittest.TestCase):
    def setUp(self):
        self._call = kernelcli.call
        self._caps = kernelcli.capabilities

    def tearDown(self):
        kernelcli.call, kernelcli.capabilities = self._call, self._caps

    def _run(self, name, params):
        logs = []
        return builtins.BUILTINS[name](params, lambda s, l: logs.append((s, l)),
                                       lambda p: None), logs

    def test_create_builds_expected_argv(self):
        got = {}
        def fake(project, *args, **kw):
            got["args"] = [project, *args]
            return {"ok": True, "data": {"node": "vless-01", "port": 30001}}
        kernelcli.call = fake
        out, logs = self._run("node.create.machine",
                              {"project_id": "mihomo", "proto": "vless-ws",
                               "port": "30001", "domain": "a.example.com"})
        self.assertEqual(got["args"],
                         ["mihomo", "server", "node", "create", "--proto", "vless-ws",
                          "--port", "30001", "--domain", "a.example.com"])
        self.assertEqual(out["exit_code"], 0)

    def test_create_rejects_bad_port(self):
        with self.assertRaises(RuntimeError):
            self._run("node.create.machine", {"project_id": "mihomo",
                                              "proto": "vless-ws", "port": "80"})

    def test_create_surfaces_kernel_failure(self):
        kernelcli.call = lambda project, *a, **kw: {"ok": False, "message": "端口被占用"}
        with self.assertRaises(RuntimeError) as cm:
            self._run("node.create.machine", {"project_id": "mihomo", "proto": "vless-ws"})
        self.assertIn("端口被占用", str(cm.exception))

    def test_delete_refuses_when_kernel_lacks_capability(self):
        kernelcli.capabilities = lambda k: {"commands": {
            "server.node.remove": {"supported": False, "reason": "缺 node.sh"}}}
        with self.assertRaises(RuntimeError) as cm:
            self._run("node.delete.machine", {"project_id": "xray", "name": "n1"})
        self.assertIn("server.node.remove", str(cm.exception))
        self.assertIn("node.sh", str(cm.exception))

    def test_delete_runs_when_supported(self):
        kernelcli.capabilities = lambda k: {"commands": {
            "server.node.remove": {"supported": True}}}
        got = {}
        def fake(project, *a, **kw):
            got["args"] = [project, *a]
            return {"ok": True, "data": {"removed": True}}
        kernelcli.call = fake
        out, _ = self._run("node.delete.machine", {"project_id": "mihomo", "name": "vless-01"})
        self.assertEqual(got["args"][:5], ["mihomo", "server", "node", "remove", "--name"])


# --------------------------------------------------------------------- 能力门控
class DeleteCapabilityDeclarationTests(unittest.TestCase):
    """删除动作必须声明 `requires_capability`，且状态透出给 Web。

    RN 2026-12-09：xray / sing-box 的「删除节点（无终端）」必失败，但四个内核的
    清单都暴露了 node.delete.machine。修复分两层：
      1. 清单声明依赖 `server.node.remove`；
      2. API action 输出带上 supported / unsupported_reason（真值来自内核）。
    """

    DELETE_ACTIONS = {
        "xray": "node.delete.machine",
        "mihomo": "node.delete.machine",
        "sing-box": "node.delete.machine",
        "hysteria2": "node.delete",
    }

    def setUp(self):
        self._caps = kernelcli.capabilities
        self.reg = actions.Registry(os.path.join(ROOT, "manifests"))
        self.assertEqual(self.reg.errors, [])

    def tearDown(self):
        kernelcli.capabilities = self._caps

    def test_every_delete_action_declares_server_node_remove(self):
        for pid, aid in self.DELETE_ACTIONS.items():
            act = self.reg.project(pid).action(aid)
            self.assertIsNotNone(act, f"{pid}/{aid} 缺失")
            self.assertEqual(act.requires_capability, "server.node.remove",
                             f"{pid}/{aid} 未声明 requires_capability")

    def test_action_spec_reads_the_field(self):
        from pcc import spec as ex
        act = self.reg.project("xray").action("node.delete.machine")
        sp = ex.ActionSpec("xray", act.raw)
        self.assertEqual(sp.requires_capability, "server.node.remove")

    def test_public_output_exposes_missing_capability(self):
        kernelcli.capabilities = lambda p, **kw: {"commands": {
            "server.node.remove": {"supported": False,
                                   "reason": "缺少 conf/node.sh（删除入口）"}}}
        pub = self.reg.project("xray").action("node.delete.machine").to_public()
        self.assertEqual(pub["requires_capability"], "server.node.remove")
        self.assertIs(pub["supported"], False)
        self.assertIn("server.node.remove", pub["unsupported_reason"])
        self.assertIn("node.sh", pub["unsupported_reason"])

    def test_public_output_exposes_satisfied_capability(self):
        kernelcli.capabilities = lambda p, **kw: {"commands": {
            "server.node.remove": {"supported": True}}}
        pub = self.reg.project("mihomo").action("node.delete.machine").to_public()
        self.assertEqual(pub["requires_capability"], "server.node.remove")
        self.assertIs(pub["supported"], True)
        self.assertEqual(pub["unsupported_reason"], "")


# --------------------------------------------------------------- dispatch gate
class _Auth:
    def authenticate_user(self, req):
        req.ctx["user"] = {"id": 1, "username": "tester", "role": "admin"}
        return req.ctx["user"]

    def require_admin(self, req):
        return None

    def check_csrf(self, req):
        return None


class _Ctx:
    def __init__(self, db, hub, reg):
        from pcc.db import to_dict
        from pcc.util import not_found
        self.db, self.hub, self.reg = db, hub, reg
        self.cfg = None
        self.pty = None
        self.probes = {}
        self._to_dict = to_dict
        self._not_found = not_found

    def host_or_404(self, host_id):
        row = self.db.q1("SELECT * FROM hosts WHERE id=?", (host_id,))
        if row is None:
            raise self._not_found("unknown host")
        return self._to_dict(row)

    def project_or_404(self, project_id):
        proj = self.reg.project(project_id) if project_id else None
        if proj is None:
            raise self._not_found(f"unknown project '{project_id}'")
        return proj


class DeleteDispatchCapabilityGateTests(unittest.TestCase):
    """`POST /api/actions`：能力不满足 → 409 capability_missing 且**不建任务**。

    真实 Router + App + 临时 DB；只把 kernelcli 的能力读替换成桩，不碰真内核。
    """

    MISSING = {"commands": {"server.node.remove": {
        "supported": False, "reason": "缺少 conf/node.sh（删除入口）"}}}
    PRESENT = {"commands": {"server.node.remove": {"supported": True}}}

    def setUp(self):
        import tempfile
        from pcc.config import CONFIG
        from pcc.db import Database
        from pcc.hub import Hub
        self._old_caps = kernelcli.capabilities
        self._old_role = CONFIG.role
        CONFIG.role = "server"
        self.tmp = tempfile.mkdtemp(prefix="pcc-capgate-")
        self.db = Database(os.path.join(self.tmp, "pcc.db"))
        self.db.init()
        self.db.insert("hosts", {
            "id": "local", "name": "local", "address": "127.0.0.1", "kind": "local",
            "transport": "local", "notes": "", "enabled": 1,
            "created_at": 1, "updated_at": 1,
        })
        self.reg = actions.Registry(os.path.join(ROOT, "manifests"))
        self.hub = Hub(self.db)

    def tearDown(self):
        from pcc.config import CONFIG
        kernelcli.capabilities = self._old_caps
        CONFIG.role = self._old_role

    def _dispatch(self, project_id="xray", action_id="node.delete.machine",
                  name="x-vless01"):
        from pcc import api_tasks
        from pcc.util import ApiError
        from pcc.web import App, Request, Router
        router = Router()
        api_tasks.register(router, _Ctx(self.db, self.hub, self.reg))
        app = App(router, None)
        app.auth = _Auth()
        req = Request()
        req.method = "POST"
        req.path = "/api/actions"
        req.body = json.dumps({
            "host_id": "local", "project_id": project_id,
            "action_id": action_id, "params": {"name": name},
            "role": "server", "confirm": action_id,
        }).encode()
        req.headers = {"content-type": "application/json"}
        req.ctx = {"user": {"username": "tester"}, "csrf": True}
        req.client_ip = "127.0.0.1"
        try:
            resp = app.handle(req)
        except ApiError as e:
            return e.status, {"code": e.code, "message": e.message,
                              "detail": getattr(e, "detail", None)}
        payload = getattr(resp, "body", b"") or {}
        data = payload if isinstance(payload, dict) else json.loads(
            payload.decode() or "{}")
        return getattr(resp, "status", 200), data

    def _tasks(self):
        return [dict(r) for r in self.db.q("SELECT * FROM tasks")]

    def test_missing_capability_returns_409_and_creates_no_task(self):
        kernelcli.capabilities = lambda p, **kw: self.MISSING
        for pid in ("xray", "sing-box"):
            status, body = self._dispatch(project_id=pid)
            self.assertEqual(status, 409, body)
            self.assertEqual(body.get("code"), "capability_missing", body)
            msg = body.get("message") or ""
            self.assertIn("该内核没有非交互删除入口（缺 conf/node.sh）", msg)
            self.assertIn("server.node.remove", msg)
            self.assertEqual((body.get("detail") or {}).get("capability"),
                             "server.node.remove")
            self.assertEqual((body.get("detail") or {}).get("project_id"), pid)
        self.assertEqual(self._tasks(), [], "能力不满足时不应该产生失败任务")

    def test_satisfied_capability_dispatches_normally(self):
        kernelcli.capabilities = lambda p, **kw: self.PRESENT
        status, body = self._dispatch(project_id="mihomo")
        self.assertEqual(status, 200, body)
        self.assertTrue(body.get("ok"), body)
        self.assertTrue(body.get("task_id"), body)
        rows = self._tasks()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["action"], "node.delete.machine")
        self.assertEqual(rows[0]["project_id"], "mihomo")
        self.assertEqual(rows[0]["state"], "queued")
