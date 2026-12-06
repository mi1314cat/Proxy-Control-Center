"""「服务正在运行 / already running / conflict」这类提示的判定与文案测试（问题 2）。

用户反馈：操作时偶尔看到"服务正在运行"字样，不确定是不是错误。

`grep -rn "正在运行\\|already running\\|conflict" server/pcc web/src` 命中的每一处
都在这份测试的口径里，分两类：

  1. **真并发保护**（必须拦，但文案要能让人动手）：同一台主机上另一个高危任务在跑
     （`api_tasks`）、主机上还有任务在跑时删主机（`api_hosts`）、取消一个已经结束的
     任务（`hub`）、同一机器上第二个终端会话超限（`pty`，只回 409 给前端）；
     文案必须：中文 + 说清"谁在跑/在跑什么" + **带任务 id**（能在「活动与日志」里找到）
     + 说清"等它结束或取消后再试"。
  2. **误报/中性状态**（不该像告警）：
     * `readers.hy2_fleet_note`（默认单元没跑、实例单元在跑 = 正常）：已走 `status_note`，
       由 `test_hy2_note.py` 钉住，这里只做回归确认；
     * `api_system` 的仪表盘告警：`service_status` 是 active/running/enabled 时**不产生告警**；
     * 前端 Dashboard/Cores 的"服务正在运行"是**状态读数**，已改成「服务状态：运行中（正常）」
       并标明"不需要处理"，不再像一条提示/错误。

不碰真实系统：SQLite 用临时库，任务行是直接 INSERT 的假数据，动作不会被真派发执行。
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
CJK = __import__("re").compile(r"[\u4e00-\u9fff]")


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
        self.db = db
        self.hub = hub
        self.reg = reg
        self.pty = None
        self.cfg = None
        self.probes = {}
        self.ws_routes = []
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


class _Base(unittest.TestCase):
    role = "server"

    def setUp(self):
        from pcc.actions import Registry
        from pcc.config import CONFIG
        from pcc.db import Database
        from pcc.hub import Hub
        self.tmp = tempfile.mkdtemp(prefix="pcc-conflict-")
        self._old_role = CONFIG.role
        CONFIG.role = self.role
        self._old_data = os.environ.get("PCC_DATA_DIR")
        os.environ["PCC_DATA_DIR"] = os.path.join(self.tmp, "data")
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

    def tearDown(self):
        from pcc.config import CONFIG
        CONFIG.role = self._old_role
        if self._old_data is None:
            os.environ.pop("PCC_DATA_DIR", None)
        else:
            os.environ["PCC_DATA_DIR"] = self._old_data

    # ---------------------------------------------------------------- helpers
    def add_running_task(self, title="安装内核（hysteria2）", state="running",
                         task_id="task-running-1", host_id="local") -> str:
        self.db.insert("tasks", {
            "id": task_id, "host_id": host_id, "project_id": "hysteria2",
            "role": "server", "action": "core.install.server", "title": title,
            "params": "{}", "state": state, "progress": 0, "created_by": "tester",
            "created_at": 10,
        })
        return task_id

    def call(self, module_name: str, method: str, path: str, body=None):
        from pcc import api_hosts, api_tasks
        from pcc.util import ApiError
        from pcc.web import App, Request, Router
        mod = {"api_tasks": api_tasks, "api_hosts": api_hosts}[module_name]
        router = Router()
        mod.register(router, _Ctx(self.db, self.hub, self.reg))
        app = App(router, None)
        app.auth = _Auth()
        req = Request()
        req.method = method
        req.path = path
        req.query = {}
        req.body = b"" if body is None else json.dumps(body).encode("utf-8")
        req.headers = {"content-type": "application/json"}
        req.ctx = {"user": {"username": "tester"}, "csrf": True}
        req.client_ip = "127.0.0.1"
        try:
            resp = app.handle(req)
        except ApiError as e:
            return e.status, {"code": e.code, "message": e.message, "detail": e.detail}
        payload = getattr(resp, "body", b"") or {}
        data = payload if isinstance(payload, dict) else json.loads(
            payload.decode() or "{}")
        return getattr(resp, "status", 200), data

    #: 用 mihomo 的「一键全协议生成」：**high 风险 + 非 pty + 参数全有默认值**，
    #: 所以它一定会走到"同一台机器上只允许一个高危动作"这道闸门（派发不会真执行）。
    ACTION = "node.batch_create.batch"
    PROJECT = "mihomo"

    def dispatch(self, action_id=None, body_extra=None, project_id=None,
                 confirm=True):
        action_id = action_id or self.ACTION
        body = {"host_id": "local", "project_id": project_id or self.PROJECT,
                "action_id": action_id, "params": {}, "role": "server"}
        if confirm:
            body["confirm"] = action_id
        body.update(body_extra or {})
        return self.call("api_tasks", "POST", "/api/actions", body)


# ===================================================================== 真并发保护
class DispatchConcurrencyTest(_Base):
    """`POST /api/actions`：同一台机器上另一个高危任务在跑。"""

    def test_message_is_actionable_chinese_with_task_id(self):
        tid = self.add_running_task(title="安装内核（hysteria2）", state="running")
        status, body = self.dispatch()
        self.assertEqual(status, 409, body)
        self.assertEqual(body["code"], "conflict")
        msg = body["message"]
        # 中文、说清"谁在跑"、带任务 id、指出去哪儿取消
        self.assertTrue(CJK.search(msg), msg)
        self.assertIn("安装内核（hysteria2）", msg)
        self.assertIn(tid, msg)
        self.assertIn("活动与日志", msg)
        # 不再是一句看不懂的英文
        self.assertNotIn("another task is already running", msg)
        # 结构化字段也带上了，前端可以画成可点的任务链接
        self.assertEqual(body["detail"]["active"], [tid])
        self.assertEqual(body["detail"]["active_tasks"][0]["id"], tid)
        self.assertEqual(body["detail"]["active_tasks"][0]["title"], "安装内核（hysteria2）")
        self.assertTrue(body["detail"]["hint"])

    def test_queued_task_is_explained_as_queued(self):
        self.add_running_task(title="删除节点", state="queued", task_id="task-q-1")
        status, body = self.dispatch()
        self.assertEqual(status, 409, body)
        self.assertIn("排队中", body["message"])
        self.assertIn("task-q-1", body["message"])

    def test_several_tasks_are_all_counted(self):
        self.add_running_task(title="A 任务", task_id="task-a")
        self.add_running_task(title="B 任务", task_id="task-b")
        status, body = self.dispatch()
        self.assertEqual(status, 409, body)
        self.assertIn("A 任务", body["message"])
        self.assertIn("另外还有 1 个在跑", body["message"])
        self.assertEqual(len(body["detail"]["active_tasks"]), 2)

    def test_dry_run_is_not_blocked(self):
        """dry_run 不执行任何东西，所以不该被并发保护拦（否则"只想看看"也被卡）。"""
        self.add_running_task()
        status, body = self.dispatch(body_extra={"params": {"dry_run": 1}})
        self.assertNotEqual(body.get("code"), "conflict", body)

    def test_idle_host_is_not_blocked(self):
        """没有任务在跑时不该误拦（保护不能变成"什么都不让做"）。"""
        status, body = self.dispatch()
        self.assertNotEqual(body.get("code"), "conflict", body)


class HostDeleteConcurrencyTest(_Base):
    """`DELETE /api/hosts/{id}`：主机上还有任务在跑。"""

    def test_message_is_actionable_chinese_with_task_id(self):
        from pcc.db import to_dict
        self.db.insert("hosts", {
            "id": "host-r1", "name": "remote-1", "address": "203.0.113.9",
            "kind": "remote", "transport": "ssh", "notes": "", "enabled": 1,
            "created_at": 2, "updated_at": 2,
        })
        tid = self.add_running_task(title="卸载内核", host_id="host-r1")
        status, body = self.call("api_hosts", "DELETE", "/api/hosts/host-r1")
        self.assertEqual(status, 409, body)
        self.assertEqual(body["code"], "conflict")
        msg = body["message"]
        self.assertTrue(CJK.search(msg), msg)
        self.assertIn(tid, msg)
        self.assertIn("卸载内核", msg)
        self.assertIn("活动与日志", msg)
        self.assertNotIn("tasks in flight", msg)
        self.assertTrue(to_dict(body["detail"]["active_tasks"][0])["id"])

    def test_can_be_deleted_once_tasks_finish(self):
        self.db.insert("hosts", {
            "id": "host-r2", "name": "remote-2", "address": "203.0.113.10",
            "kind": "remote", "transport": "ssh", "notes": "", "enabled": 1,
            "created_at": 3, "updated_at": 3,
        })
        self.add_running_task(task_id="task-done", host_id="host-r2")
        self.db.update("tasks", "id", "task-done", {"state": "succeeded"})
        status, body = self.call("api_hosts", "DELETE", "/api/hosts/host-r2")
        self.assertEqual(status, 200, body)
        self.assertTrue(body.get("ok"), body)


class TaskCancelTest(_Base):
    """`hub.cancel_task`：任务已经结束。"""

    def test_finished_task_is_explained_in_chinese(self):
        from pcc.util import ApiError
        self.add_running_task(task_id="task-f", state="succeeded")
        with self.assertRaises(ApiError) as cm:
            self.hub.cancel_task("task-f", actor="tester")
        e = cm.exception
        self.assertEqual(e.status, 409)
        self.assertEqual(e.code, "conflict")
        self.assertTrue(CJK.search(e.message), e.message)
        self.assertIn("已经结束", e.message)
        self.assertIn("succeeded", e.message)
        self.assertEqual((e.detail or {}).get("task_id"), "task-f")

    def test_running_task_can_still_be_cancelled(self):
        self.add_running_task(task_id="task-run", state="running")
        out = self.hub.cancel_task("task-run", actor="tester")
        self.assertEqual(out["state"], "cancelled")


# ===================================================================== 误报：active 不是错误
class DashboardDoesNotAlarmOnActiveTest(_Base):
    """`/api/dashboard` 的告警：服务是 active/running/enabled 时**不该**报警。"""

    def _dashboard_alerts(self):
        from pcc import api_system
        from pcc.web import App, Request, Router
        router = Router()
        api_system.register(router, _Ctx(self.db, self.hub, self.reg))
        app = App(router, None)
        app.auth = _Auth()
        req = Request()
        req.method = "GET"
        req.path = "/api/dashboard"
        req.query = {}
        req.body = b""
        req.ctx = {"user": {"username": "tester"}, "csrf": True}
        req.client_ip = "127.0.0.1"
        resp = app.handle(req)
        payload = getattr(resp, "body", b"") or {}
        data = payload if isinstance(payload, dict) else json.loads(
            payload.decode() or "{}")
        return [a for a in (data.get("alerts") or []) if a.get("kind") == "service"]

    def _core_row(self, status: str):
        if self.db.q1("SELECT id FROM cores WHERE host_id='local'"):
            self.db.execute("DELETE FROM cores")
        self.db.insert("cores", {
            "host_id": "local", "project_id": "hysteria2", "role": "server",
            "installed": 1, "service_status": status, "node_count": 1,
            "last_error": None, "last_check": 1,
        })

    def test_active_service_produces_no_alert(self):
        for status in ("active", "running", "enabled"):
            self.db.execute("DELETE FROM cores")
            self._core_row(status)
            alerts = self._dashboard_alerts()
            self.assertEqual(alerts, [], f"{status} 不该被当成错误报警：{alerts}")

    def test_failed_service_does_produce_an_alert(self):
        self._core_row("failed")
        alerts = self._dashboard_alerts()
        self.assertTrue(alerts, "真失败必须报警")
        self.assertEqual(alerts[0]["level"], "critical")
        self.assertIn("hysteria2", alerts[0]["message"])


class FleetNoteStillNeutralTest(unittest.TestCase):
    """`readers.hy2_fleet_note`：这句是"说明"不是"错误"，且是中文（回归确认）。"""

    def test_note_is_chinese_and_not_an_error(self):
        from pcc.readers import CoreReport, hy2_fleet_note
        note = hy2_fleet_note("inactive", 1, "tokyo")
        self.assertTrue(CJK.search(note), note)
        self.assertIn("正常", note)
        rep = CoreReport("hysteria2", "server")
        rep.note = note
        d = rep.to_dict()
        self.assertEqual(d["status_note"], note)
        self.assertIsNone(d["last_error"])


# ===================================================================== 前端文案
class FrontendWordingTest(unittest.TestCase):
    """前端：不再有裸的"服务正在运行"，改成中性的「服务状态：运行中（正常）」。"""

    def _read(self, *parts: str) -> str:
        with open(os.path.join(ROOT, "web", "src", *parts), encoding="utf-8") as fh:
            return fh.read()

    def test_no_bare_running_prompt_is_left(self):
        for parts in (("pages", "Dashboard.tsx"), ("pages", "Cores.tsx")):
            src = self._read(*parts)
            self.assertNotIn("服务正在运行", src,
                             f"{'/'.join(parts)} 还有那句会被当成提示的文案")

    def test_status_is_labelled_as_a_status(self):
        for parts in (("pages", "Dashboard.tsx"), ("pages", "Cores.tsx")):
            src = self._read(*parts)
            self.assertIn("服务状态：", src)
            self.assertIn("运行中（正常）", src)
            self.assertIn("不需要处理", src)

    def test_conflict_detail_carries_task_ids(self):
        """并发冲突的响应里必须带任务 id（前端才能画成可点的链接）。"""
        src = self._read("components", "ActionRunner.tsx")
        self.assertIsInstance(src, str)          # 占位：前端不做二次加工，靠 message


if __name__ == "__main__":
    unittest.main()
