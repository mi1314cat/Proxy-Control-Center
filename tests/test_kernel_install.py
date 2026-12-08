"""内核「后台一键安装」的测试（问题 2）。

守的是一条用户明确抱怨过的行为：
    「点一键安装的一瞬间直接跳到 Xray 的安装终端，安装失败，还进了 Xray 面板。」

测试覆盖：
  1. 逐内核**非交互命令选择**（有入口 → exec；非交互脚本缺失 → pty 兜底且标 fragile；
     两者都缺 → manual，绝不自动跳转）；
  2. PTY 自动驱动兜底（真 forkpty，喂菜单应答，不打开用户可见终端）；
  3. 每核独立状态机（失败不阻塞其它内核 + 汇总文案）；
  4. 安装日志写进任务日志（task_logs），失败项可展开；
  5. 后端接口：plan / run / snapshot / log。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

DOC = "kernel-install-test"


def _fake_report(kernel: str, role: str, installed=True, version="9.9.9",
                 health="ok"):
    from pcc.readers import CoreReport
    rep = CoreReport(kernel, role)
    rep.installed = installed
    rep.engine_version = version
    rep.state_health = health
    rep.last_error = "" if installed else "not found after install"
    return rep


class KernelInstallPlanTests(unittest.TestCase):
    """方式选择：纯函数，不执行任何东西。"""

    def setUp(self):
        from pcc.config import CONFIG
        self.CONFIG = CONFIG
        self.tmp = tempfile.mkdtemp(prefix="pcc-ki-plan-")
        self._saved = CONFIG.local_scripts_base
        CONFIG.local_scripts_base = self.tmp
        self._write = self._mk

    def tearDown(self):
        self.CONFIG.local_scripts_base = self._saved

    def _mk(self, kernel: str, rel: str, body: str = "#!/bin/bash\nexit 0\n"):
        path = os.path.join(self.tmp, kernel, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(body)
        return path

    def test_noninteractive_recipes_for_all_four_kernels(self):
        from pcc import kernel_install as ki
        self._mk("xray", "bin/xray_install.sh")
        self._mk("mihomo", "src/core_install.sh")
        self._mk("sing-box", "src/conf/core.sh")
        for kernel in ("xray", "mihomo", "sing-box"):
            p = ki.plan_one(kernel, "server")
            with self.subTest(kernel=kernel):
                self.assertEqual(p["mode"], "exec")
                self.assertFalse(p["fragile"])
                self.assertTrue(p["basis"], "必须给 file:line 依据")
                self.assertIn(kernel, p["script"])
        hy2 = ki.plan_one("hysteria2", "server")
        self.assertEqual(hy2["mode"], "exec")
        self.assertIn("get.hy2.sh", hy2["argv"][1])
        self.assertIn("hy2-panel-b.sh", hy2["basis"])

    def test_missing_noninteractive_script_falls_back_to_pty(self):
        from pcc import kernel_install as ki
        self._mk("xray", "install.sh")  # 只有交互式入口
        p = ki.plan_one("xray", "server")
        self.assertEqual(p["mode"], "pty")
        self.assertTrue(p["fragile"], "PTY 自动驱动必须显式标脆弱")
        self.assertTrue(p["steps"])
        self.assertIn("菜单", p["reason"])

    def test_nothing_available_is_manual(self):
        from pcc import kernel_install as ki
        p = ki.plan_one("mihomo", "server")
        self.assertEqual(p["mode"], "manual")
        self.assertEqual(p["argv"], [])
        self.assertTrue(p["reason"])

    def test_client_role_uses_client_installer(self):
        from pcc import kernel_install as ki
        self._mk("xray", "Client/RUN.sh")
        p = ki.plan_one("xray", "client")
        self.assertEqual(p["mode"], "exec")
        self.assertEqual(p["argv"][-1], "--yes")


class KernelInstallRunTests(unittest.TestCase):
    """真线程 + 真 DB + 真 task_logs；安装脚本是临时目录里的假脚本。"""

    def setUp(self):
        from pcc.config import CONFIG
        from pcc.context import Ctx
        from pcc.db import Database
        from pcc.hub import Hub
        self.CONFIG = CONFIG
        self.tmp = tempfile.mkdtemp(prefix="pcc-ki-run-")
        self._saved = {k: getattr(CONFIG, k) for k in
                       ("role", "data_dir", "etc_dir", "state_dir",
                        "local_scripts_base")}
        CONFIG.role = "server"
        CONFIG.data_dir = os.path.join(self.tmp, "data")
        CONFIG.etc_dir = os.path.join(self.tmp, "etc")
        CONFIG.state_dir = os.path.join(self.tmp, "data", "state")
        CONFIG.local_scripts_base = os.path.join(self.tmp, "projects")
        CONFIG.ensure_dirs()
        self.db = Database(CONFIG.db_path)
        self.db.init()
        now = 1
        self.db.insert("hosts", {"id": "local", "name": "local", "address": "127.0.0.1",
                                 "kind": "local", "transport": "local", "notes": "",
                                 "enabled": 1, "created_at": now, "updated_at": now})
        self.ctx = Ctx(db=self.db, auth=None, hub=Hub(self.db), reg=None, cfg=CONFIG)
        self._probes = mock.patch.dict(
            "pcc.kernel_install._PROBES",
            {f"{k}.server": (lambda kk=k: _fake_report(kk, "server"))
             for k in ("xray", "mihomo", "sing-box", "hysteria2")})
        self._probes.start()
        from pcc import kernel_install as ki
        self.ki = ki
        # 服务收敛层要机器无关：没有 systemd 的机器上"判不了"→ 不影响安装结论。
        # （真正验证 enable/start/监听 的用例在 test_install_service_converge.py）
        self._nosystemd = mock.patch.object(ki, "has_systemd", lambda: False)
        self._nosystemd.start()

    def tearDown(self):
        self._probes.stop()
        if getattr(self, "_nosystemd", None) is not None:
            self._nosystemd.stop()
        for k, v in self._saved.items():
            setattr(self.CONFIG, k, v)

    def _script(self, kernel: str, rel: str, body: str) -> None:
        path = os.path.join(self.CONFIG.local_scripts_base, kernel, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(body)
        os.chmod(path, 0o755)

    def _wait(self, run_id: str, timeout: float = 30.0) -> dict:
        end = time.time() + timeout
        while time.time() < end:
            snap = self.ki.snapshot(self.ctx, run_id)
            if snap.get("state") != "running":
                return snap
            time.sleep(0.1)
        self.fail(f"run {run_id} did not finish in {timeout}s")

    def test_success_reports_version_and_logs(self):
        self._script("xray", "bin/xray_install.sh",
                     "#!/bin/bash\necho 'installing xray'\necho done\n")
        run_id, snap = self.ki.start(self.ctx, ["xray"], "server", "tester")
        self.assertIn(snap["kernels"][0]["state"], ("pending", "running"))
        snap = self._wait(run_id)
        self.assertEqual(snap["state"], "succeeded", snap)
        k = snap["kernels"][0]
        self.assertEqual(k["state"], "succeeded")
        self.assertEqual(k["version"], "9.9.9")
        self.assertEqual(k["mode"], "exec")
        log = self.ki.log_text(self.ctx, run_id, "xray")
        self.assertIn("installing xray", log)
        # 日志真的落库了（刷新页面/服务重启后还能展开）
        rows = self.db.q("SELECT line FROM task_logs WHERE task_id=?", (run_id,))
        self.assertTrue(any("installing xray" in r["line"] for r in rows), rows)

    def test_failure_does_not_block_other_kernels_and_summary_is_human(self):
        self._script("xray", "bin/xray_install.sh",
                     "#!/bin/bash\necho boom >&2\nexit 3\n")
        self._script("mihomo", "src/core_install.sh",
                     "#!/bin/bash\necho mihomo ok\n")
        run_id, _ = self.ki.start(self.ctx, ["xray", "mihomo"], "server", "tester")
        snap = self._wait(run_id)
        states = {k["kernel"]: k["state"] for k in snap["kernels"]}
        self.assertEqual(states, {"xray": "failed", "mihomo": "succeeded"})
        self.assertEqual(snap["state"], "failed")
        self.assertIn("1 成功", snap["summary"]["text"])
        self.assertIn("1 失败", snap["summary"]["text"])
        xray = [k for k in snap["kernels"] if k["kernel"] == "xray"][0]
        self.assertIn("退出码 3", xray["message"])

    def test_probe_failure_marks_failed_even_if_exit_zero(self):
        self._script("mihomo", "src/core_install.sh", "#!/bin/bash\necho ok\n")
        with mock.patch.dict("pcc.kernel_install._PROBES",
                             {"mihomo.server": lambda: _fake_report(
                                 "mihomo", "server", installed=False)}):
            run_id, _ = self.ki.start(self.ctx, ["mihomo"], "server", "tester")
            snap = self._wait(run_id)
        k = snap["kernels"][0]
        self.assertEqual(k["state"], "failed")
        self.assertIn("未检测到完整安装", k["message"])

    def test_pty_autodrive_fallback_answers_menu(self):
        # 只有交互式入口：提示 → 等输入 → 打印成功
        self._script(
            "xray", "install.sh",
            "#!/bin/bash\n"
            "printf '请选择安装方式: '\n"
            "read ans\n"
            "echo \"got=$ans\"\n"
            "[ \"$ans\" = \"1\" ] || exit 7\n"
            "echo installed\n")
        # 把 PTY 兜底的 expect/send 改成上面的提示（模拟内核菜单）
        fb = dict(self.ki.PTY_FALLBACK[("xray", "server")])
        fb["steps"] = [(r"请选择安装方式", "1")]
        with mock.patch.dict(self.ki.PTY_FALLBACK, {("xray", "server"): fb}):
            run_id, snap = self.ki.start(self.ctx, ["xray"], "server", "tester")
            self.assertEqual(snap["kernels"][0]["mode"], "pty")
            self.assertTrue(snap["kernels"][0]["fragile"])
            snap = self._wait(run_id)
        self.assertEqual(snap["state"], "succeeded", snap)
        log = self.ki.log_text(self.ctx, run_id, "xray")
        self.assertIn("got=1", log)
        self.assertIn("自动应答", log)

    def test_pty_wrong_menu_marks_failed_with_reason(self):
        self._script("xray", "install.sh",
                     "#!/bin/bash\nprintf '请选择安装方式: '\nread ans\n"
                     "echo \"got=$ans\"\nexit 9\n")
        fb = dict(self.ki.PTY_FALLBACK[("xray", "server")])
        fb["steps"] = [(r"请选择安装方式", "1")]
        with mock.patch.dict(self.ki.PTY_FALLBACK, {("xray", "server"): fb}):
            run_id, _ = self.ki.start(self.ctx, ["xray"], "server", "tester")
            snap = self._wait(run_id)
        k = snap["kernels"][0]
        self.assertEqual(k["state"], "failed")
        self.assertIn("PTY", k["message"])
        self.assertIn("退出码 9", k["message"])

    def test_one_run_at_a_time(self):
        self._script("xray", "bin/xray_install.sh",
                     "#!/bin/bash\nsleep 1\necho ok\n")
        run_id, _ = self.ki.start(self.ctx, ["xray"], "server", "tester")
        with self.assertRaises(Exception):
            self.ki.start(self.ctx, ["xray"], "server", "tester")
        self._wait(run_id)

    def test_snapshot_survives_memory_reset(self):
        self._script("xray", "bin/xray_install.sh", "#!/bin/bash\necho ok\n")
        run_id, _ = self.ki.start(self.ctx, ["xray"], "server", "tester")
        self._wait(run_id)
        self.ki._RUNS.pop(run_id, None)
        snap = self.ki.snapshot(self.ctx, run_id)
        self.assertEqual(snap["run_id"], run_id)
        self.assertEqual(snap["state"], "succeeded")
        self.assertEqual(snap["kernels"][0]["state"], "succeeded")


class KernelInstallApiTests(unittest.TestCase):
    """接口层：plan / run / snapshot / log（真路由 + 真 session）。"""

    def setUp(self):
        from pcc.config import CONFIG
        self.CONFIG = CONFIG
        self.tmp = tempfile.mkdtemp(prefix="pcc-ki-api-")
        self._saved = {k: getattr(CONFIG, k) for k in
                       ("role", "data_dir", "etc_dir", "state_dir",
                        "local_scripts_base")}
        CONFIG.role = "server"
        CONFIG.data_dir = os.path.join(self.tmp, "data")
        CONFIG.etc_dir = os.path.join(self.tmp, "etc")
        CONFIG.state_dir = os.path.join(self.tmp, "data", "state")
        CONFIG.local_scripts_base = os.path.join(self.tmp, "projects")
        CONFIG.ensure_dirs()
        from pcc import api_install
        from pcc.auth import AuthManager
        from pcc.context import Ctx
        from pcc.db import Database
        from pcc.hub import Hub
        from pcc.web import App, Router
        self.db = Database(CONFIG.db_path)
        self.db.init()
        self.db.insert("hosts", {"id": "local", "name": "local", "address": "127.0.0.1",
                                 "kind": "local", "transport": "local", "notes": "",
                                 "enabled": 1, "created_at": 1, "updated_at": 1})
        self.auth = AuthManager(self.db)
        self.auth.create_user("admin", "Admin-Pass-2026!x", role="admin")
        self.ctx = Ctx(db=self.db, auth=self.auth, hub=Hub(self.db), reg=None, cfg=CONFIG)
        router = Router()
        api_install.register(router, self.ctx)
        self.app = App(router, self.auth)
        sess = self.auth.login("admin", "Admin-Pass-2026!x", "127.0.0.1", "test")
        self.sid, self.csrf = sess["session"], sess["csrf"]
        self._probes = mock.patch.dict(
            "pcc.kernel_install._PROBES",
            {f"{k}.server": (lambda kk=k: _fake_report(kk, "server"))
             for k in ("xray", "mihomo", "sing-box", "hysteria2")})
        self._probes.start()
        script = os.path.join(CONFIG.local_scripts_base, "xray", "bin", "xray_install.sh")
        os.makedirs(os.path.dirname(script), exist_ok=True)
        with open(script, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/bash\necho ok\n")

    def tearDown(self):
        self._probes.stop()
        if getattr(self, "_nosystemd", None) is not None:
            self._nosystemd.stop()
        for k, v in self._saved.items():
            setattr(self.CONFIG, k, v)

    def _get(self, path: str):
        import urllib.parse
        from pcc.web import Request, parse_cookies_into
        parsed = urllib.parse.urlsplit(path)
        req = Request()
        req.method = "GET"
        req.path = parsed.path
        req.raw_path = path
        req.query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        req.client_ip = "127.0.0.1"
        req.headers = {"cookie": f"pcc_session_v2={self.sid}"}
        parse_cookies_into(req, req.headers["cookie"])
        return self.app.handle(req)

    def _post(self, path: str, body: dict):
        from pcc.web import Request
        req = Request()
        req.method = "POST"
        req.path = path
        req.raw_path = path
        req.query = {}
        req.client_ip = "127.0.0.1"
        req.headers = {"cookie": f"pcc_session_v2={self.sid}",
                       "content-type": "application/json",
                       "x-csrf-token": self.csrf}
        from pcc.web import parse_cookies_into
        parse_cookies_into(req, req.headers["cookie"])
        req.body = json.dumps(body).encode()
        return self.app.handle(req)

    def test_plan_endpoint_lists_modes(self):
        body = self._get("/api/install/plan?kernels=xray,mihomo").body
        modes = {k["kernel"]: k["mode"] for k in body["kernels"]}
        self.assertEqual(modes["xray"], "exec")
        self.assertEqual(modes["mihomo"], "manual")
        self.assertEqual(body["summary"]["noninteractive"], 1)
        self.assertEqual(body["summary"]["manual"], 1)

    def test_run_and_poll(self):
        body = self._post("/api/install/run",
                          {"kernels": ["xray"], "role": "server"}).body
        self.assertTrue(body["ok"])
        run_id = body["run_id"]
        end = time.time() + 20
        while time.time() < end:
            snap = self._get(f"/api/install/runs/{run_id}").body
            if snap["state"] != "running":
                break
            time.sleep(0.1)
        self.assertEqual(snap["state"], "succeeded", snap)
        log = self._get(f"/api/install/runs/{run_id}/log?kernel=xray").body
        self.assertIn("ok", log["log"])

    def test_run_rejects_wrong_role(self):
        from pcc.util import ApiError
        with self.assertRaises(ApiError) as cm:
            self._post("/api/install/run",
                       {"kernels": ["xray"], "role": "client"})
        self.assertEqual(cm.exception.status, 403)


if __name__ == "__main__":
    unittest.main()
