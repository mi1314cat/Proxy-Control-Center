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
        # 装完会写 kctl 根**设置项**（rootprefs，进程内缓存 + 数据目录 JSON）。
        # 单元测试不落这种跨用例的全局状态：否则后续 kctlroot 的探测用例会
        # 读到上一个用例的临时根（source=settings），看起来像探测坏了。
        self._rootprefs = mock.patch("pcc.rootprefs.set", lambda *a, **k: {})
        self._rootprefs.start()
        # 服务收敛层要机器无关：没有 systemd 的机器上"判不了"→ 不影响安装结论。
        # （真正验证 enable/start/监听 的用例在 test_install_service_converge.py）
        self._nosystemd = mock.patch.object(ki, "has_systemd", lambda: False)
        self._nosystemd.start()
        # 单元测试不往本机真实安装根（/root/catmi/*）分发 kctl：
        # 分发行为由 test_kctldist 用临时目录单独覆盖。
        from pcc import kctldist
        self._kdist = mock.patch.object(kctldist, "dist_project",
                                       lambda *a, **kw: [])
        self._kdist.start()

    def tearDown(self):
        if getattr(self, "_kdist", None) is not None:
            self._kdist.stop()
        self._probes.stop()
        if getattr(self, "_nosystemd", None) is not None:
            self._nosystemd.stop()
        if getattr(self, "_rootprefs", None) is not None:
            self._rootprefs.stop()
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

    def test_distributes_kctl_and_restarts_after_restore(self):
        """安装完后补发 kctl；恢复过旧配置 → converge 必须带 restart=True。"""
        from pcc import kctldist, restore
        self._script("xray", "bin/xray_install.sh", "#!/bin/bash\necho ok\n")
        dist_calls = []

        def fake_dist(project, role, **kw):
            dist_calls.append((project, role))
            return [{"project": project, "role": role, "name": "kctl.sh",
                     "result": "created", "message": "ok"}]

        conv_kwargs = {}
        conv_result = {"judged": False, "ok": False, "enabled": None,
                       "running": None, "listening": None, "actions": [],
                       "detail": "", "suggestion": ""}

        def fake_conv(kernel, role, log=None, **kw):
            conv_kwargs.update(kw)
            return dict(conv_result)

        def fake_restore(*a, **kw):
            return {"found": True, "restored": [
                        "/root/catmi/xray/conf/n1.json"],
                    "skipped": [], "nodes": 1,
                    "out_files": 0, "flattened": [],
                    "reason": "", "dir": "/tmp/bak",
                    "archive": "/tmp/bak/a.tar.gz"}

        with mock.patch.object(kctldist, "dist_project", fake_dist), \
                mock.patch.object(restore, "restore_missing", fake_restore), \
                mock.patch.object(self.ki, "converge_service", fake_conv):
            run_id, _ = self.ki.start(self.ctx, ["xray"], "server", "tester")
            snap = self._wait(run_id)
        self.assertEqual(snap["state"], "succeeded", snap)
        self.assertEqual(dist_calls, [("xray", "server")])
        self.assertTrue(conv_kwargs.get("restart"), conv_kwargs)
        k = snap["kernels"][0]
        self.assertEqual(k["kctl_dist"][0]["result"], "created")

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


class KernelInstallSourceCacheTests(KernelInstallRunTests):
    """全新安装验收的**头号体验问题**（2026-12-11）：

    purge 之后 `/var/lib/proxy-control-center/projects/` 是空目录，点「一键安装」
    四核全部 `skipped/manual`，报错还让用户去点一个 UI 里**不存在**的按钮
    （"同步原项目源码" vs 实际只有 "更新项目脚本"）。

    正确行为：源码缓存缺失 → **自动**同步一次源码（等价 `core.update_project`）
    → 重新规划 → 继续安装；只有同步本身失败才报错，且必须说清"原因 + 手动入口"。
    这里用假同步（造出安装脚本 / 抛错），不连外网。
    """

    def _no_scripts(self):
        """清空源码缓存（模拟 purge 后的机器）。"""
        base = self.CONFIG.local_scripts_base
        for name in os.listdir(base) if os.path.isdir(base) else []:
            import shutil as _sh
            _sh.rmtree(os.path.join(base, name), ignore_errors=True)

    def test_missing_source_cache_syncs_then_installs(self):
        self._no_scripts()
        plan = self.ki.plan_one("xray", "server")
        self.assertEqual(plan["mode"], "manual")
        self.assertTrue(plan["source_missing"], "缺脚本必须标 source_missing")
        self.assertIn("同步内核源码", plan["reason"])
        calls = []

        def fake_sync(kernel, log):
            calls.append(kernel)
            log("stdout", f"$ git clone --depth 1 <repo> {self.CONFIG.local_scripts_base}/{kernel}")
            self._script(kernel, "bin/xray_install.sh",
                         "#!/bin/bash\necho synced-and-installed\n")
            return {"project_id": kernel, "commit": "abc1234"}

        with mock.patch.object(self.ki, "SOURCE_SYNC", fake_sync):
            run_id, _ = self.ki.start(self.ctx, ["xray"], "server", "tester")
            snap = self._wait(run_id)
        self.assertEqual(calls, ["xray"], "源码缺失时必须自动同步一次")
        self.assertEqual(snap["state"], "succeeded", snap)
        k = snap["kernels"][0]
        self.assertEqual(k["state"], "succeeded")
        self.assertTrue(k["source_synced"])
        log = self.ki.log_text(self.ctx, run_id, "xray")
        # 分步可见：缺什么 → 开始同步 → 同步结果 → 重新规划 → 真的装上了
        self.assertIn("源码缓存缺少安装脚本", log)
        self.assertIn("自动同步内核源码", log)
        self.assertIn("源码同步完成", log)
        self.assertIn("abc1234", log)
        self.assertIn("重新规划安装方式", log)
        self.assertIn("synced-and-installed", log)

    def test_sync_failure_reports_reason_and_manual_entry(self):
        self._no_scripts()

        def boom(kernel, log):
            raise RuntimeError("git clone failed (128) for https://example.invalid/x.git")

        with mock.patch.object(self.ki, "SOURCE_SYNC", boom):
            run_id, _ = self.ki.start(self.ctx, ["mihomo"], "server", "tester")
            snap = self._wait(run_id)
        k = snap["kernels"][0]
        self.assertEqual(k["state"], "manual", snap)
        self.assertIn("自动同步内核源码失败", k["message"])
        self.assertIn("git clone failed (128)", k["message"])
        # 手动入口必须指向界面上真实存在的那个按钮
        self.assertIn("同步内核源码", k["message"])
        log = self.ki.log_text(self.ctx, run_id, "mihomo")
        self.assertIn("自动同步内核源码失败", log)
        self.assertIn("手动入口", log)
        self.assertIn("同步内核源码", log)

    def test_singbox_install_stages_script_tree_into_root(self):
        """sing-box 装完必须有脚本树：否则 kctl 的 `_is_root()` 判"没装"。

        2026-12-11 现场：安装根 /root/catmi/sing-box 只有二进制，`kctl sing-box`
        回 `DEPENDENCY_MISSING 找不到安装目录`、能力表全 null。内核自己的
        install.sh 在 do_server() 里铺 src/conf + src/sing-box.sh，PCC 照同一份。
        """
        self._script("sing-box", "src/conf/core.sh",
                     "#!/bin/bash\n"
                     "mkdir -p \"$SB_ROOT\"/{conf,config,out}\n"
                     "echo installed > \"$SB_ROOT/sing-box\"\n")
        self._script("sing-box", "src/conf/vless.sh", "#!/bin/bash\n")
        self._script("sing-box", "src/sing-box.sh", "#!/bin/bash\n")
        root = os.path.join(self.tmp, "sb-root")
        with mock.patch.dict(self.ki.INSTALL_ROOTS,
                             {("sing-box", "server"): root}):
            run_id, _ = self.ki.start(self.ctx, ["sing-box"], "server", "tester")
            snap = self._wait(run_id)
        self.assertEqual(snap["state"], "succeeded", snap)
        self.assertTrue(os.path.isfile(os.path.join(root, "conf", "vless.sh")),
                        "脚本树没铺到安装根 → kctl 会判「找不到安装目录」")
        self.assertTrue(os.path.isfile(os.path.join(root, "sing-box.sh")))
        self.assertTrue(os.access(os.path.join(root, "sing-box.sh"), os.X_OK),
                        "补执行位：kctl 会直接 exec 它")
        log = self.ki.log_text(self.ctx, run_id, "sing-box")
        self.assertIn("脚本树已就绪", log)

    def test_hysteria2_install_creates_expected_root(self):
        """HY2 的安装根是 /root/catmi/hy2（kctl/面板共同默认），装完必须存在。"""
        root = os.path.join(self.tmp, "hy2-root")
        self.assertFalse(os.path.isdir(root))
        from pcc import kernel_install as ki
        fake = {"ok": True, "code": 0}

        def fake_exec(kernel, item):
            return fake

        with mock.patch.dict(ki.INSTALL_ROOTS,
                             {("hysteria2", "server"): root}):
            run = self.ki.InstallRun("task-test-hy2", ["hysteria2"], "server",
                                     "tester")
            run._ctx = self.ctx
            with mock.patch.object(run, "_exec_noninteractive", fake_exec), \
                    mock.patch.object(run, "_exec_pty", fake_exec):
                run._run_kernel("hysteria2")
        self.assertTrue(os.path.isdir(root),
                        "kctl 的 $INSTALL_DIR 命令会回「安装目录不存在」")
        log = "\n".join(run._lines.get("hysteria2") or [])
        self.assertIn("安装根", log)

    def test_sync_ok_but_script_still_missing_is_manual_with_reason(self):
        self._no_scripts()

        with mock.patch.object(self.ki, "SOURCE_SYNC",
                               lambda kernel, log: {"commit": "deadbee"}):
            run_id, _ = self.ki.start(self.ctx, ["xray"], "server", "tester")
            snap = self._wait(run_id)
        k = snap["kernels"][0]
        self.assertEqual(k["state"], "manual", snap)
        self.assertIn("源码缓存缺少非交互安装脚本", k["message"])
        log = self.ki.log_text(self.ctx, run_id, "xray")
        self.assertIn("源码同步完成", log)
        self.assertIn("只能手动", log)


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
        from pcc import kctldist
        self._kdist = mock.patch.object(kctldist, "dist_project",
                                       lambda *a, **kw: [])
        self._kdist.start()
        script = os.path.join(CONFIG.local_scripts_base, "xray", "bin", "xray_install.sh")
        os.makedirs(os.path.dirname(script), exist_ok=True)
        with open(script, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/bash\necho ok\n")

    def tearDown(self):
        if getattr(self, "_kdist", None) is not None:
            self._kdist.stop()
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
