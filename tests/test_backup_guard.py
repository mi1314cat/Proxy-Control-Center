"""`requires_backup` 的真快照（`pcc.backup`）的回归测试。

背景（D2）：清单把动作标成 `requires_backup: true`，但过去 PCC 什么都不做 ——
前端只有一句"请先自己备份"的提示。现在改成真的：
**派发前由 PCC 自己调用既有 `config.backup` builtin 打一次快照；快照失败就拒绝执行。**

锁死的行为：
  1. 快照成功：归档真的落到 PCC 的备份目录，metadata 与路径都被返回。
  2. 快照失败（项目未安装 / 没有可归档路径）：抛 `BackupFailed`，**不派发**。
  3. `POST /api/actions` 集成：`config.restore`（requires_backup=true）成功时
     任务被创建、任务日志里能看到"派发前自动快照"、响应里带 backup 路径。
  4. `POST /api/actions` 集成：快照失败 → 409 `backup_failed`，`tasks` 表**没有新行**。
  5. `POST /api/pty/sessions` 集成：交互式（卸载类）动作同样先快照，失败则不开终端。
  6. 没标 `requires_backup` 的动作不受影响（不做多余备份）。
  7. 远端主机的快照失败也不会被"静默放过"（拿不到执行通道 → 拒绝）。

不碰真实系统：`builtins._paths` 被指向临时目录，归档写到临时 PCC 数据目录，
SSH 分支用假执行器；没有任何用例会对真实 /etc 或生产主机动手。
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


class _FakeAction:
    """只带 backup.guard 需要的字段（避免为测试构造整个 Project）。"""

    def __init__(self, requires_backup=True, role="server", timeout=900, title="演示动作"):
        self.requires_backup = requires_backup
        self.role = role
        self.timeout = timeout
        self.title = title
        self.id = "demo.action"


class SnapshotBase(unittest.TestCase):
    """临时 install/config 目录 + 临时备份目录（PCC_DATA_DIR）。"""

    def setUp(self):
        from pcc import builtins
        self.tmp = tempfile.mkdtemp(prefix="pcc-bkguard-")
        self.install = os.path.join(self.tmp, "install")
        self.config = os.path.join(self.tmp, "conf")
        os.makedirs(os.path.join(self.config, "inner"), exist_ok=True)
        with open(os.path.join(self.config, "config.yaml"), "w", encoding="utf-8") as fh:
            fh.write("listen: :443\n")
        with open(os.path.join(self.config, "inner", "node.yaml"), "w",
                  encoding="utf-8") as fh:
            fh.write("listen: :8443\n")
        with open(os.path.join(self.install, "kctl.sh") if os.path.isdir(self.install)
                  else os.path.join(self.tmp, "placeholder"), "w") as fh:
            fh.write("#\n")
        self._env = {k: os.environ.get(k) for k in
                     ("PCC_DATA_DIR", "PCC_BACKUP_DIR", "PCC_AGENT_BACKUP_DIR")}
        for k in self._env:
            os.environ.pop(k, None)
        os.environ["PCC_DATA_DIR"] = os.path.join(self.tmp, "data")
        self._orig_paths = builtins._paths
        builtins._paths = self._paths
        self.backup_dir = os.path.join(self.tmp, "data", "backups")

    def tearDown(self):
        from pcc import builtins
        builtins._paths = self._orig_paths
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def _paths(self, project_id, role):
        return {"install_dir": self.install, "config_path": self.config,
                "service": "demo.service"}

    def archives(self):
        if not os.path.isdir(self.backup_dir):
            return []
        return sorted(f for f in os.listdir(self.backup_dir)
                      if f.endswith(".tar.gz"))


class SnapshotSuccessTest(SnapshotBase):
    def test_snapshot_writes_archive_and_metadata(self):
        from pcc import backup
        info = backup.snapshot("hysteria2", "server")
        self.assertTrue(os.path.isfile(info["path"]), info)
        self.assertGreater(info["size"], 0)
        self.assertIn(os.path.realpath(self.config),
                      [os.path.realpath(p) for p in info["paths"]])
        self.assertEqual(info["role"], "server")
        meta = info["path"].replace(".tar.gz", ".json")
        self.assertTrue(os.path.isfile(meta))
        with open(meta, encoding="utf-8") as fh:
            doc = json.load(fh)
        self.assertEqual(doc["project_id"], "hysteria2")
        self.assertEqual(len(self.archives()), 1)

    def test_guard_skips_actions_without_the_flag(self):
        from pcc import backup
        self.assertIsNone(backup.guard(action=_FakeAction(requires_backup=False),
                                       project_id="hysteria2", role="server",
                                       host={"transport": "local", "name": "local"}))
        self.assertEqual(self.archives(), [])

    def test_guard_normalises_any_role(self):
        from pcc import backup
        info = backup.guard(action=_FakeAction(role="any"), project_id="hysteria2",
                            role="client",
                            host={"transport": "local", "name": "local"})
        self.assertEqual(info["role"], "client")
        self.assertTrue(info["path"].endswith(".tar.gz"))

    def test_guard_uses_action_role_when_specific(self):
        from pcc import backup
        info = backup.guard(action=_FakeAction(role="server"), project_id="hysteria2",
                            role="client",
                            host={"transport": "local", "name": "local"})
        self.assertEqual(info["role"], "server")


class SnapshotFailureTest(SnapshotBase):
    def test_not_installed_fails_loudly(self):
        from pcc import backup
        from pcc import builtins
        builtins._paths = lambda pid, role: {}
        with self.assertRaises(backup.BackupFailed) as cm:
            backup.snapshot("hysteria2", "server")
        self.assertIn("快照失败", str(cm.exception))
        self.assertEqual(self.archives(), [])

    def test_unwritable_backup_dir_fails_loudly(self):
        from pcc import backup
        # 备份目录被一个普通文件占住：建目录失败 → 必须抛错而不是"假装成功"
        blocker = os.path.join(self.tmp, "blocked")
        with open(blocker, "w", encoding="utf-8") as fh:
            fh.write("x")
        os.environ["PCC_BACKUP_DIR"] = blocker
        with self.assertRaises(backup.BackupFailed):
            backup.snapshot("hysteria2", "server")

    def test_missing_project_id_is_refused(self):
        from pcc import backup
        with self.assertRaises(backup.BackupFailed):
            backup.snapshot("", "server")

    def test_ssh_without_channel_fails_closed(self):
        """远端主机拿不到执行通道 → 拒绝（绝不当成"备份过了"）。"""
        from pcc import backup, transport as transport_mod
        orig = transport_mod.executor_for_host

        def _boom(host):  # noqa: ANN001
            raise RuntimeError("no usable key for this host")

        transport_mod.executor_for_host = _boom
        try:
            with self.assertRaises(backup.BackupFailed) as cm:
                backup.guard(action=_FakeAction(), project_id="hysteria2",
                             role="server",
                             host={"transport": "ssh", "name": "rn",
                                   "address": "203.0.113.9"})
            self.assertIn("执行通道", str(cm.exception))
        finally:
            transport_mod.executor_for_host = orig


# =========================================================================== 派发集成
class _Auth:
    def authenticate_user(self, req):
        req.ctx["user"] = {"id": 1, "username": "tester", "role": "admin"}
        return req.ctx["user"]

    def require_admin(self, req):
        return None

    def check_csrf(self, req):
        return None


class _Ctx:
    def __init__(self, db, hub, reg, pty=None):
        from pcc.db import to_dict
        from pcc.util import not_found
        self.db = db
        self.hub = hub
        self.reg = reg
        self.pty = pty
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


class DispatchBase(SnapshotBase):
    site = "server"

    def setUp(self):
        super().setUp()
        from pcc.actions import Registry
        from pcc.db import Database
        from pcc.hub import Hub
        self._old_role = _set_role(self.site)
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
        _restore_role(self._old_role)
        super().tearDown()

    def task_rows(self):
        return [dict(r) for r in self.db.q("SELECT * FROM tasks")]

    def log_lines(self, task_id: str) -> str:
        rows = self.db.q("SELECT line FROM task_logs WHERE task_id=? ORDER BY seq",
                         (task_id,))
        return "\n".join(str(dict(r)["line"]) for r in rows)


class DispatchBackupTest(DispatchBase):
    """`POST /api/actions`：requires_backup=true 的动作必须先真快照。"""

    def _app(self):
        from pcc import api_tasks
        from pcc.web import App, Router
        ctx = _Ctx(self.db, self.hub, self.reg)
        router = Router()
        api_tasks.register(router, ctx)
        app = App(router, None)
        app.auth = _Auth()
        return app

    def dispatch(self, action_id, project_id="hysteria2", role=None,
                 confirm=None, params=None):
        from pcc.util import ApiError
        from pcc.web import Request
        body = {"host_id": "local", "project_id": project_id,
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
        app = self._app()
        try:
            resp = app.handle(req)
        except ApiError as e:
            return {"status": e.status, "code": e.code, "message": e.message,
                    "detail": getattr(e, "detail", None)}
        payload = getattr(resp, "body", b"") or {}
        data = payload if isinstance(payload, dict) else json.loads(
            payload.decode() or "{}")
        return {"status": getattr(resp, "status", 200), **data}

    def _archive_in_backup_dir(self) -> str:
        """config.restore 的 path 参数要指向 PCC 自己的归档目录（builtin 会校验）。"""
        os.makedirs(self.backup_dir, exist_ok=True)
        path = os.path.join(self.backup_dir, "hysteria2-server-old.tar.gz")
        with open(path, "wb") as fh:
            fh.write(b"\x1f\x8b\x08\x00fake")
        with open(path.replace(".tar.gz", ".json"), "w", encoding="utf-8") as fh:
            json.dump({"paths": [self.config]}, fh)
        return path

    def test_snapshot_happens_before_dispatch(self):
        path = self._archive_in_backup_dir()
        before = set(self.archives())
        out = self.dispatch("config.restore", role="server",
                            confirm="config.restore", params={"path": path})
        self.assertTrue(out.get("ok"), out)
        self.assertIn("backup", out, out)
        made = set(self.archives()) - before
        self.assertEqual(len(made), 1, f"应当新产生 1 份快照，实际 {made}")
        self.assertEqual(os.path.basename(made.pop())[:17], "hysteria2-server-")
        self.assertTrue(out["backup"]["path"].endswith(".tar.gz"))
        self.assertIn("派发前自动快照", self.log_lines(out["task_id"]))

    def test_backup_failure_blocks_dispatch(self):
        from pcc import builtins
        path = self._archive_in_backup_dir()
        builtins._paths = lambda pid, role: {}      # 未安装 → 快照必然失败
        out = self.dispatch("config.restore", role="server",
                            confirm="config.restore", params={"path": path})
        self.assertEqual(out["status"], 409, out)
        self.assertEqual(out["code"], "backup_failed", out)
        self.assertIn("已拒绝派发", out["message"])
        self.assertEqual(self.task_rows(), [], "快照失败时绝不能创建任务")

    def test_actions_without_the_flag_are_unaffected(self):
        out = self.dispatch("service.restart", role="server")
        self.assertTrue(out.get("ok"), out)
        self.assertIsNone(out.get("backup"), out)
        self.assertEqual(self.archives(), [])

    def test_audit_records_the_snapshot(self):
        path = self._archive_in_backup_dir()
        out = self.dispatch("config.restore", role="server",
                            confirm="config.restore", params={"path": path})
        rows = [dict(r) for r in self.db.q(
            "SELECT action, detail FROM audit WHERE action LIKE 'action.dispatch:%'")]
        self.assertTrue(rows, "派发必须留审计")
        detail = json.loads(rows[-1]["detail"])
        self.assertTrue(detail["pre_dispatch_backup"].endswith(".tar.gz"))

    def test_dry_run_does_not_snapshot(self):
        """dry_run 不执行任何东西，因此也不该产生一份新快照。

        `config.restore` 的 params 里没有 `dry_run`，所以这次派发会被参数校验拒掉；
        两种结果都可接受，**唯一不能接受**的是"顺手做了一次快照"。
        """
        path = self._archive_in_backup_dir()
        before = len(self.archives())
        out = self.dispatch("config.restore", role="server", confirm=None,
                            params={"path": path, "dry_run": True})
        self.assertEqual(len(self.archives()), before, f"dry_run 不该备份：{out}")
        self.assertEqual(self.task_rows(), [], out)


DEMO_MANIFEST = {
    "manifest_version": 1,
    "project": {
        "id": "demo", "kind": "kernel", "name": "Demo",
        "repository": "https://example.invalid/demo", "summary": "backup guard demo",
        "roles": {"server": {"supported": True, "install_dir": "/tmp",
                             "config_path": "/tmp", "service_name": "",
                             "protocols": ["demo"]},
                  "client": {"supported": False, "protocols": []}},
        "capabilities": {}, "version_detection": {},
        "protocols": {"server": ["demo"], "client": []},
    },
    "actions": [{
        "id": "core.uninstall.server", "title": "演示卸载（交互）", "role": "server",
        "group": "lifecycle", "risk": "critical", "requires_confirm": True,
        "requires_backup": True, "confidence": "experimental", "params": {},
        "exec": {"kind": "pty", "path": "{_scripts}/demo-uninstall.sh",
                 "args": [], "steps": [], "env": {}, "initial_wait": 0.2},
    }],
}


class PtyBackupTest(SnapshotBase):
    """`POST /api/pty/sessions`：交互式动作（卸载类）同样先快照，失败则不开终端。

    这里用一个**临时的 demo manifest**（脚本是 /tmp 下两行 bash），
    既不碰真实内核脚本，也不依赖本机装没装 hysteria2。
    """

    def setUp(self):
        super().setUp()
        from pcc.actions import Registry
        from pcc.db import Database
        from pcc.hub import Hub
        from pcc.pty.manager import PtyManager
        self._old_role = _set_role("server")

        # 目标机上的"内核脚本"：一行 echo 就退出，绝不进任何真实菜单
        self.scripts_base = os.path.join(self.tmp, "scripts")
        self.proj_dir = os.path.join(self.scripts_base, "demo")
        os.makedirs(self.proj_dir, exist_ok=True)
        script = os.path.join(self.proj_dir, "demo-uninstall.sh")
        with open(script, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/bash\necho demo-uninstall\nexit 0\n")
        os.chmod(script, 0o755)

        self.manifests = os.path.join(self.tmp, "manifests")
        os.makedirs(os.path.join(self.manifests, "projects"), exist_ok=True)
        with open(os.path.join(self.manifests, "projects", "demo.json"), "w",
                  encoding="utf-8") as fh:
            json.dump(DEMO_MANIFEST, fh, ensure_ascii=False)

        self.db = Database(os.path.join(self.tmp, "pcc.db"))
        self.db.init()
        self.db.insert("hosts", {
            "id": "local", "name": "local", "address": "127.0.0.1", "kind": "local",
            "transport": "local", "notes": "", "enabled": 1,
            "created_at": 1, "updated_at": 1, "scripts_base": self.scripts_base,
        })
        self.reg = Registry(self.manifests)
        self.assertFalse(self.reg.errors, self.reg.errors)
        self.hub = Hub(self.db)
        self.mgr = PtyManager(db=self.db)
        self.ctx = _Ctx(self.db, self.hub, self.reg, pty=self.mgr)

        from pcc import api_pty
        from pcc.web import App, Router
        router = Router()
        api_pty.register(router, self.ctx)
        self.app = App(router, None)
        self.app.auth = _Auth()

    def tearDown(self):
        for s in list(self.mgr.list_for("tester")):
            try:
                self.mgr.close(s["id"], "tester")
            except Exception:            # noqa: BLE001 - 收尾不能掩盖断言
                pass
        _restore_role(self._old_role)
        super().tearDown()

    def _call(self, action_id="core.uninstall.server", confirm=None):
        from pcc.util import ApiError
        from pcc.web import Request
        body = {"host_id": "local", "project_id": "demo", "action_id": action_id}
        if confirm:
            body["confirm"] = confirm
        req = Request()
        req.method = "POST"
        req.path = "/api/pty/sessions"
        req.body = json.dumps(body).encode()
        req.ctx = {"user": {"username": "tester"}, "csrf": True}
        req.client_ip = "127.0.0.1"
        try:
            resp = self.app.handle(req)
        except ApiError as e:
            return {"status": e.status, "code": e.code, "message": e.message}
        payload = getattr(resp, "body", b"") or {}
        data = payload if isinstance(payload, dict) else json.loads(
            payload.decode() or "{}")
        return {"status": getattr(resp, "status", 200), **data}

    def test_backup_failure_does_not_open_a_terminal(self):
        """快照失败 → 409 backup_failed，且**一个会话都没建**（菜单根本没起来）。"""
        from pcc import builtins
        builtins._paths = lambda pid, role: {}
        out = self._call(confirm="core.uninstall.server")
        self.assertEqual(out["status"], 409, out)
        self.assertEqual(out["code"], "backup_failed", out)
        self.assertIn("已拒绝打开终端", out["message"])
        self.assertEqual(self.mgr.list_for("tester"), [], "失败时不该有会话")
        self.assertEqual(self.archives(), [])

    def test_snapshot_happens_before_the_terminal_opens(self):
        out = self._call(confirm="core.uninstall.server")
        self.assertEqual(out["status"], 200, out)
        self.assertIsNotNone(out.get("backup"), out)
        self.assertTrue(out["backup"]["path"].endswith(".tar.gz"))
        self.assertEqual(len(self.archives()), 1)
        # 会话存在且审计里记下了这次快照
        sessions = self.mgr.list_for("tester")
        self.assertEqual(len(sessions), 1, sessions)
        rows = [dict(r) for r in self.db.q(
            "SELECT detail FROM audit WHERE action='pty.create'")]
        self.assertTrue(rows)
        self.assertTrue(json.loads(rows[-1]["detail"])["pre_dispatch_backup"]
                        .endswith(".tar.gz"))


if __name__ == "__main__":
    unittest.main()
