"""PTY 执行架构测试：真终端语义 + 路由护栏 + RFC6455 帧。

这里**不 mock forkpty、不 mock socket**：
  * PtySession 直接在本机开真终端（echo/ANSI/方向键/退格/^C/resize/退出码）；
  * PtyManager 用真会话验证并发上限、归属、票据、清扫与重连提示；
  * WSConn/read_frame 用 socketpair 收发真实字节，含跨读分片、ping/pong、close。

对应评审项：session.py 的 winsize/EIO/退出信号/fd 幂等、manager.py 的路由分类
与配额/票据/清扫、ws.py 的帧校验与 101 握手。
"""
import os
import re
import shutil
import socket
import struct
import sys
import tempfile
import threading
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc import actions  # noqa: E402
from pcc import ws as wsmod  # noqa: E402
from pcc.pty import manager as mgrmod  # noqa: E402
from pcc.pty.manager import (PtyCapExceeded, PtyDenied, PtyKindDenied,  # noqa: E402
                             PtyManager, PtyNotFound, PtyOwnerMismatch,
                             PtyPolicyError, PtySpawnError, PtyTicketError,
                             audit_routes, ensure_pty_action, ensure_runner_action,
                             is_interactive_kind, route_for)
from pcc.pty.session import PtyError, PtySession, _default_guard  # noqa: E402


def _pty(argv, **kwargs):
    """测试专用：显式关闭 PTY 程序白名单（``program_allow=False``）。

    这些用例验证的是**终端语义**（winsize / ^C / 退出码 / EIO / 信号处置），
    需要跑任意 shell 片段；生产路径永远不传 ``program_allow=False``。
    白名单规则本身由 ``tests/test_pty_whitelist.py`` 钉住。
    """
    kwargs.setdefault("program_allow", False)
    return PtySession(argv, **kwargs)


MANIFEST_DIR = os.path.join(ROOT, "manifests")


def _pump(sess):
    """后台线程跑阻塞的 pump()，返回 (buf, done, thread)。"""
    buf = bytearray()
    done = threading.Event()

    def reader():
        try:
            sess.pump(lambda b: buf.extend(b))
        finally:
            done.set()

    th = threading.Thread(target=reader, daemon=True)
    th.start()
    return buf, done, th


def _wait(predicate, timeout=5.0, interval=0.02):
    end = time.time() + timeout
    while time.time() < end:
        if predicate():
            return True
        time.sleep(interval)
    return False


# =========================================================================== 路由分类
class RouteClassificationTests(unittest.TestCase):
    def test_route_table(self):
        self.assertEqual(route_for({"kind": "pty"}), "pty")
        self.assertEqual(route_for({"kind": "script", "path": "/a.sh"}), "runner")
        self.assertEqual(route_for({"kind": "builtin", "name": "x"}), "runner")
        self.assertEqual(route_for({"kind": "argv", "program": "ls"}), "runner")
        # 携带菜单驱动标记的 script 必须是交互式：没有 TTY 的 runner 喂不了输入
        self.assertEqual(route_for({"kind": "script", "path": "/a.sh",
                                    "steps": ["1", "2"]}), "pty")
        self.assertEqual(route_for({"kind": "script", "path": "/a.sh",
                                    "interactive": True}), "pty")
        self.assertEqual(route_for({"kind": "script", "path": "/a.sh",
                                    "requires_tty": True}), "pty")

    def test_unknown_kind_is_rejected_not_guessed(self):
        with self.assertRaises(PtyPolicyError):
            route_for({"kind": "mystery"})
        with self.assertRaises(PtyPolicyError):
            route_for({})
        # 谓词形态对未知 kind 保守返回 True（runner 会因此拒绝执行）
        self.assertTrue(is_interactive_kind({"kind": "mystery"}))

    def test_ensure_helpers_are_opposites(self):
        pty_ex = {"kind": "pty", "path": "/x.sh"}
        runner_ex = {"kind": "script", "path": "/x.sh"}
        ensure_pty_action(pty_ex)
        ensure_runner_action(runner_ex)
        with self.assertRaises(PtyKindDenied):
            ensure_pty_action(runner_ex, where="demo")
        with self.assertRaises(PtyPolicyError):
            ensure_runner_action(pty_ex, where="demo")
        # 两者都继承 PtyDenied，api 层可用 e.status 精确映射
        self.assertEqual(PtyKindDenied.status, 403)
        self.assertEqual(PtyPolicyError.status, 409)

    def test_all_registered_pty_actions_are_menu_scripts(self):
        """所有交互式动作都必须指向原项目菜单脚本（不是任意命令）。"""
        reg = actions.Registry(MANIFEST_DIR)
        pty = [a for a in reg.all_actions() if route_for(a.exec) == "pty"]
        # 审计起点是 13 个；Lead 的分类整改把它们扩到 28 个（含 install/uninstall/
        # update_kernel 等菜单入口 + .batch 非交互变体）。这里只校验"每个 pty
        # 动作都是菜单脚本"这条不变量，不再绑定某个数字。
        self.assertGreaterEqual(len(pty), 13, [f"{a.project_id}/{a.id}" for a in pty])
        # 唯一允许"无 .sh 后缀"的菜单入口：Xray 客户端的 bin/xbd —— 上游发布的
        # 就是无扩展名的 bash 脚本（xbd_main 的 menu 分支 = 客户端面板）。
        # 它的路径必须在这里逐条登记，且必须显式声明解释器，这样终端侧的程序
        # 白名单（只放行解释器与 *.sh/*.bash，pcc/pty/session.py:_default_guard）
        # 一点都没有被放宽。
        extensionless_menu = {
            ("xray", "panel.open.client"): "{_install_dir}/bin/xbd",
        }
        for act in pty:
            ex = act.exec or {}
            self.assertEqual(ex.get("kind"), "pty", act.id)
            path = str(ex.get("path") or "")
            if not path.endswith((".sh", ".bash")):
                self.assertEqual(
                    extensionless_menu.get((act.project_id, act.id)), path,
                    f"{act.project_id}/{act.id}: 未登记的菜单脚本路径 {path}")
                self.assertIn(str(ex.get("interpreter") or ""), ("bash", "sh"),
                              f"{act.project_id}/{act.id}: 无扩展名入口必须声明解释器")
            self.assertIsInstance(ex.get("steps"), list, act.id)
        ids = {(a.project_id, a.id) for a in pty}
        for pair in (("xray", "core.install.server"),
                     ("xray", "node.create"),
                     ("mihomo", "node.delete"),
                     ("sing-box", "node.create"), ("sing-box", "core.install.server"),
                     ("hysteria2", "node.create"), ("hysteria2", "core.install.server")):
            self.assertIn(pair, ids, f"{pair} 必须是交互式菜单动作")
        # 2026-12-10：xray 的 pty `node.delete` **已下线**，不是"忘了登记"。
        # 真机（handoff/verify-2026-12-10/PANEL-AND-GATE.md §0/P0-1）conf/ 里
        # 只有 mknode.sh，没有 conf/node.sh；kctl 的 server.node.remove 也自报
        # supported=false。留着它 = 用户点了必然失败的死链。删节点只剩
        # node.delete.machine（能力闸门如实报"缺 conf/node.sh"）。
        self.assertNotIn(("xray", "node.delete"), ids,
                         "xray 没有 conf/node.sh，pty node.delete 不许再登记")
        # 2026-12-07：卸载已从 PTY 菜单改成 PCC 编排的 builtin（统一彻底删除 +
        # 自动备份 + 追加清理），所以 core.uninstall.* 必须**不在** pty 名单里。
        pty_ids = {(a.project_id, a.id) for a in pty}
        for pid in ("xray", "mihomo", "sing-box", "hysteria2"):
            for role in ("server", "client"):
                self.assertNotIn((pid, f"core.uninstall.{role}"), pty_ids,
                                 f"{pid}/core.uninstall.{role} 不该再走 PTY")

    def test_batch_variants_are_the_noninteractive_split(self):
        """菜单族同时提供 .batch 变体：它们必须走非交互执行器（无 TTY）。"""
        reg = actions.Registry(MANIFEST_DIR)
        batches = [a for a in reg.all_actions() if (a.id or "").endswith(".batch")]
        self.assertTrue(batches)
        for act in batches:
            self.assertEqual(route_for(act.exec), "runner",
                             f"{act.project_id}/{act.id}")
            self.assertFalse(is_interactive_kind(act.exec), act.id)
        # 每个菜单族动作要么是 pty，要么有同名 .batch 非交互替代
        all_ids = {(a.project_id, a.id) for a in reg.all_actions()}
        for act in reg.all_actions():
            kind = (act.exec or {}).get("kind")
            if route_for(act.exec) != "runner" or kind not in ("script", "argv"):
                continue
            # 脚本形态的菜单族动作必须有 .batch 非交互替代（builtin 不需要）
            if mgrmod.MENU_ACTION_RE.search(act.id or "") and \
                    not (act.id or "").endswith(".batch"):
                self.assertIn((act.project_id, act.id + ".batch"), all_ids,
                              f"{act.project_id}/{act.id} 缺少非交互 .batch 变体")

    def test_audit_routes_covers_registry_and_has_no_hard_findings(self):
        reg = actions.Registry(MANIFEST_DIR)
        report = audit_routes(reg)
        total = len(reg.all_actions())
        self.assertEqual(len(report["pty"]) + len(report["runner"]), total)
        self.assertEqual(report["suspects"], [],
                         "manifest 里仍有菜单族动作走非交互路径")
        self.assertIsInstance(report["notes"], list)

    def test_audit_routes_detects_misclassification(self):
        """诊断入口要能抓住"菜单动作登记成 script"和"未知 kind"。"""
        class _Act:
            def __init__(self, aid, ex):
                self.id, self.exec = aid, ex
        class _Proj:
            def __init__(self, pid, acts):
                self.id, self._acts = pid, acts
            def actions(self):
                return self._acts
        class _Reg:
            def projects(self):
                return [_Proj("demo", [
                    _Act("node.create", {"kind": "script", "path": "/x.sh"}),
                    _Act("node.create.batch", {"kind": "script", "path": "/x.sh"}),
                    _Act("mystery", {"kind": "mystery"}),
                ])]
        report = audit_routes(_Reg())
        hard = {(s["project_id"], s["action_id"]) for s in report["suspects"]}
        self.assertIn(("demo", "node.create"), hard)       # 菜单族走 runner
        self.assertNotIn(("demo", "node.create.batch"), hard)
        self.assertIn(("demo", "mystery"), hard)           # 未知 kind

    def test_every_pty_action_builds_a_launchable_argv(self):
        """pty 动作的 argv 都要过 PTY 白名单，且远端必须 ssh -tt。

        F4 之后白名单要求「解释器 + 白名单目录下**存在**的绝对脚本路径」，
        所以这里在临时目录里按 argv 实际指向的路径造出同名脚本，再把
        ``PCC_PTY_SCRIPT_ROOTS`` / ctx 指过去 —— 测的是"真实动作能被放行"，
        不是"白名单可以放宽"。
        """
        from pcc.config import CONFIG
        from pcc.transport import build_pty_launch
        reg = actions.Registry(MANIFEST_DIR)
        mgr = PtyManager()
        tmp = tempfile.mkdtemp(prefix="pcc-ptyroots-")
        scripts_base = os.path.join(tmp, "projects", "x")
        install_dir = os.path.join(tmp, "install")
        ctx = {"_scripts": scripts_base, "_install_dir": install_dir}
        old_roots = CONFIG.pty_script_roots
        CONFIG.pty_script_roots = tmp
        try:
            checked = 0
            for proj in reg.projects():
                for act in proj.actions():
                    if route_for(act.exec) != "pty":
                        continue
                    clean = {k: (v.get("default") if isinstance(v, dict) else "")
                             for k, v in act.params.items()}
                    try:
                        argv, _env = mgr.build_argv(act, clean, ctx=ctx)
                    except PtyDenied:
                        # 需要必填参数的动作（node.create 的 name 等）跳过 argv
                        # 构造，但路由与 exec 形态已经在上一条测试里覆盖
                        self.assertTrue(act.params)
                        continue
                    for item in argv:
                        if os.path.isabs(item) and item.startswith(tmp):
                            os.makedirs(os.path.dirname(item), exist_ok=True)
                            with open(item, "w", encoding="utf-8") as fh:
                                fh.write("#!/bin/bash\nexit 0\n")
                    _default_guard(argv, None)          # 白名单必须放行
                    checked += 1
                    local_argv, _, _ = build_pty_launch(
                        {"id": "h", "name": "l"}, argv, {}, None)
                    self.assertEqual(local_argv[0], argv[0])
                    remote_argv, remote_env, _ = build_pty_launch(
                        {"id": "h", "name": "rn", "address": "127.0.0.1",
                         "transport": "ssh", "ssh_user": "root"}, argv, {}, None)
                    self.assertEqual(remote_argv[0], "ssh")
                    self.assertIn("-tt", remote_argv)
                    self.assertNotIn("-T", remote_argv)
                    self.assertEqual(remote_env, {})
            self.assertGreater(checked, 0, "没有一条 pty 动作被真正校验")
        finally:
            CONFIG.pty_script_roots = old_roots
            shutil.rmtree(tmp, ignore_errors=True)


# =========================================================================== 真 PTY
class PtySessionArchTests(unittest.TestCase):
    def test_prompt_input_and_exit_code(self):
        sess = _pty(["/bin/bash", "-c",
                           'read -p "n? " x; echo got=$x; exit 7'])
        try:
            buf, done, _ = _pump(sess)
            self.assertTrue(_wait(lambda: b"n? " in buf))
            self.assertEqual(sess.write(b"42\n"), 3)
            self.assertTrue(done.wait(5))
            self.assertIn(b"got=42", bytes(buf))
            self.assertEqual(sess.exit_code, 7)
            self.assertIsNone(sess.exit_signal)
            self.assertEqual(sess.meta()["reason"], "exit")
        finally:
            sess.close()

    def test_ansi_passthrough_not_stripped(self):
        sess = _pty(["/bin/bash", "-c",
                           r'printf "\033[32mGREEN\033[0m\n"; stty -a | head -1'])
        try:
            buf, done, _ = _read_all(sess)
            self.assertTrue(done.wait(5))
            self.assertIn(b"\x1b[32mGREEN\x1b[0m", bytes(buf))
        finally:
            sess.close()

    def test_arrow_keys_and_backspace_are_real_line_editing(self):
        """方向键/退格必须由终端行编辑处理，而不是原样写进脚本输入。"""
        script = 'read -e x; printf "GOT[%s]\\n" "$x"'
        # 退格：abX + DEL 应该变成 ab
        sess = _pty(["/bin/bash", "-c", script])
        try:
            buf, done, _ = _pump(sess)
            self.assertTrue(_wait(lambda: not sess.running or b"" in buf))
            time.sleep(0.2)
            sess.write(b"abX\x7f\n")
            self.assertTrue(done.wait(5))
            self.assertIn(b"GOT[ab]", bytes(buf))
            # 终端回显里应当出现退格的擦除序列（\b \b），证明是 TTY 行编辑
            self.assertIn(b"\x08 \x08", bytes(buf))
        finally:
            sess.close()
        # 方向键：ac + ← + b 应该变成 abc
        sess = _pty(["/bin/bash", "-c", script])
        try:
            buf, done, _ = _pump(sess)
            time.sleep(0.3)
            sess.write(b"ac\x1b[Db\n")
            self.assertTrue(done.wait(5))
            self.assertIn(b"GOT[abc]", bytes(buf))
        finally:
            sess.close()

    def test_ctrl_c_becomes_sigint(self):
        sess = _pty(["/bin/bash", "-c",
                           'trap \'echo GOT_INT; exit 130\' INT; '
                           'echo ready; while :; do sleep 0.1; done'])
        try:
            buf, done, _ = _pump(sess)
            self.assertTrue(_wait(lambda: b"ready" in buf))
            sess.write(b"\x03")                 # 终端的 ^C
            self.assertTrue(done.wait(6))
            self.assertIn(b"GOT_INT", bytes(buf))
            self.assertEqual(sess.exit_code, 130)
            self.assertIsNone(sess.exit_signal)
        finally:
            sess.close()

    def test_terminating_signal_is_captured(self):
        sess = _pty(["/bin/bash", "-c", "echo up; exec sleep 30"])
        try:
            buf, done, _ = _pump(sess)
            self.assertTrue(_wait(lambda: b"up" in buf))
            sess.kill()                          # SIGTERM
            self.assertTrue(done.wait(5))
            self.assertEqual(sess.exit_signal, 15)
            self.assertEqual(sess.exit_code, 143)   # 128 + N
            self.assertEqual(sess.meta()["reason"], "signal")
        finally:
            sess.close()

    def test_resize_is_reported_by_stty_size(self):
        sess = _pty(["/bin/bash", "-c",
                           'for i in 1 2 3 4 5 6 7 8 9 10; do stty size; sleep 0.2; done'],
                          cols=100, rows=30)
        try:
            buf, done, _ = _pump(sess)
            self.assertTrue(_wait(lambda: b"30 100" in buf))
            sess.resize(132, 43)
            self.assertEqual(sess.flush_resize(1.0), (132, 43))
            self.assertTrue(_wait(lambda: b"43 132" in buf))
            self.assertTrue(done.wait(6))
            self.assertEqual(sess.resize_count, 1)
        finally:
            sess.close()

    def test_resize_storm_is_coalesced(self):
        """浏览器每像素一次 resize 不能变成 TIOCSWINSZ/SIGWINCH 风暴。"""
        sess = _pty(["/bin/bash", "-c", "sleep 2"])
        try:
            for i in range(200):
                sess.resize(60 + (i % 40), 20 + (i % 10))
            # 200 次请求最多落地成个位数 ioctl（50ms 合并窗口内只留最后一次）
            self.assertLessEqual(sess.resize_count, 8)
            sess.resize(123, 45)
            self.assertEqual(sess.flush_resize(1.0), (123, 45))
            before = sess.resize_count
            sess.resize(123, 45)                 # 同尺寸：完全幂等
            time.sleep(0.1)
            self.assertEqual(sess.resize_count, before)
        finally:
            sess.close()

    def test_idle_limit_kills_and_records_reason(self):
        sess = _pty(["/bin/bash", "-c", "sleep 30"],
                          idle_seconds=0.3, max_seconds=60)
        try:
            buf, done, _ = _pump(sess)
            self.assertTrue(done.wait(6))
            self.assertTrue(sess.exit_reason.startswith("limit:"),
                            sess.exit_reason)
            self.assertEqual(sess.exit_reason, "limit:idle")
            self.assertIsNotNone(sess.exit_code)
        finally:
            sess.close()

    def test_close_is_idempotent_and_leaves_no_zombie(self):
        sess = _pty(["/bin/bash", "-c", "sleep 30"])
        pid = sess.pid
        sess.close()
        master = sess.master
        self.assertEqual(master, -1)             # fd 已置 -1，不会误写复用号
        sess.close()                             # 二次 close 不得抛异常
        sess.close()
        self.assertEqual(sess.master, -1)
        self.assertFalse(sess.meta()["fd_open"])
        # 已回收：waitpid 应该报没有该子进程（僵尸会在这里被 waitpid 拿到）
        with self.assertRaises(ChildProcessError):
            os.waitpid(pid, os.WNOHANG)
        self.assertEqual(sess.write(b"x"), 0)    # 关闭后写入是 no-op

    def test_program_guard_rejects_non_interpreter_before_fork(self):
        for argv in (["/bin/rm", "-rf", "/tmp/never"],
                     ["systemctl", "restart", "x"],
                     ["/usr/bin/curl", "http://x"]):
            with self.assertRaises(PtyError, msg=argv):
                PtySession(argv)
        # F4：解释器**不能**再直接执行任意命令（-c 是任意命令开关）
        with self.assertRaises(PtyError):
            _default_guard(["/bin/bash", "-c", "true"], None)
        # 直接执行脚本仍然放行（内核菜单就是这么起的）
        _default_guard(["/opt/proj/uninstall.sh"], None)
        # 裸 ssh 不在默认白名单里：只有 transport（-tt）显式放行才允许
        with self.assertRaises(PtyError):
            _default_guard(["ssh", "-tt", "root@h", "bash"], None)
        _default_guard(["ssh", "-tt", "root@h", "bash"], {"ssh"})

    def test_exit_status_survives_alternate_pump_caller(self):
        """pump 结束后 exit_code 已就绪；wait_for_exit 幂等可再次确认。"""
        sess = _pty(["/bin/bash", "-c", "exit 5"])
        try:
            buf, done, _ = _pump(sess)
            self.assertTrue(done.wait(5))
            self.assertEqual(sess.exit_code, 5)
            self.assertTrue(sess.wait_for_exit(1.0))
            self.assertEqual(sess.meta()["exit_code"], 5)
            self.assertEqual(sess.meta()["resize_applied"], 0)
        finally:
            sess.close()


def _read_all(sess):
    buf = bytearray()
    done = threading.Event()

    def reader():
        try:
            sess.pump(lambda b: buf.extend(b))
        finally:
            done.set()

    th = threading.Thread(target=reader, daemon=True)
    th.start()
    return buf, done, th


# =========================================================================== 管理器
class PtyManagerArchTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.mgr = PtyManager(max_sessions=2, max_seconds=30, idle_seconds=10,
                              on_event=lambda ev, data: self.events.append((ev, data)))

    def _create(self, argv=None, **kw):
        """开一个测试会话。

        解释器 + ``-c`` 的用例显式传 ``program_allow=False``（测试专用旁路：
        生产白名单不允许 ``bash -c``）；其余 argv（例如 ``/bin/rm``）保持
        **默认白名单**，这样"白名单在前 fork 之前就拒绝"仍然会被这条路径测到
        （``test_spawn_failure_rolls_back_slot`` 依赖它变成 PtySpawnError）。
        """
        argv = argv or ["/bin/bash", "-c", "sleep 5"]
        if "program_allow" not in kw:
            base = os.path.basename(str(argv[0]))
            kw["program_allow"] = False if base in (
                "bash", "sh", "dash", "zsh", "ksh") else None
        return self.mgr.create(
            actor=kw.pop("actor", "admin"), host="local",
            project_id="demo", action_id="node.create",
            argv=argv, env={}, **kw)

    def test_cap_has_specific_error_type(self):
        ids = []
        try:
            ids.append(self._create())
            ids.append(self._create())
            with self.assertRaises(PtyCapExceeded) as cm:
                self._create()
            self.assertEqual(cm.exception.status, 429)
            self.assertIn("too many", str(cm.exception))
        finally:
            for sid in ids:
                self.mgr.close(sid, "admin")

    def test_concurrent_create_cannot_overshoot_cap(self):
        """并发 create 必须靠"先占位再 fork"守住上限，不能被清扫线程清掉占位。"""
        mgr = PtyManager(max_sessions=2, max_seconds=30, idle_seconds=10)
        ok, denied, other = [], [], []
        barrier = threading.Barrier(8)

        def worker(i):
            try:
                barrier.wait(5)
                ok.append(mgr.create(
                    actor="admin", host="local", project_id="demo",
                    action_id="node.create",
                    argv=["/bin/bash", "-c", "sleep 3"], env={}, program_allow=False))
            except PtyCapExceeded:
                denied.append(i)
            except Exception as e:  # noqa: BLE001
                other.append((type(e).__name__, str(e)))

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(15)
        try:
            self.assertEqual(other, [])
            self.assertEqual(len(ok), 2)
            self.assertEqual(len(denied), 6)
            self.assertEqual(len(mgr.list_for("admin")), 2)
            for sid in ok:
                self.assertGreater(mgr.get(sid, "admin")["session"].pid, 0)
        finally:
            for sid in ok:
                try:
                    mgr.close(sid, "admin")
                except PtyDenied:
                    pass

    def test_owner_binding_and_not_found(self):
        sid = self._create(actor="alice")
        try:
            with self.assertRaises(PtyOwnerMismatch):
                self.mgr.get(sid, "bob")
            self.assertEqual(self.mgr.list_for("bob"), [])
            with self.assertRaises(PtyOwnerMismatch):
                self.mgr.close(sid, "bob")
            with self.assertRaises(PtyNotFound):
                self.mgr.get("pty_missing", "alice")
        finally:
            self.mgr.close(sid, "alice")

    def test_create_enforces_route_when_exec_desc_given(self):
        with self.assertRaises(PtyKindDenied):
            self.mgr.create(actor="admin", host="local", project_id="xray",
                            action_id="service.start",
                            argv=["/bin/bash", "-c", "true"], env={}, program_allow=False,
                            exec_desc={"kind": "builtin", "name": "service_start"})
        # 被拒绝的会话不能占配额
        self.assertEqual(self.mgr.list_for("admin"), [])
        sid = self.mgr.create(actor="admin", host="local", project_id="xray",
                              action_id="node.delete",
                              argv=["/bin/bash", "-c", "true"], env={},
                              program_allow=False,
                              exec_desc={"kind": "pty", "steps": ["delete"]})
        self.mgr.close(sid, "admin")

    def test_ticket_is_one_shot_and_expires(self):
        sid = self._create()
        try:
            ticket = self.mgr.issue_ticket(sid, "admin")
            self.assertTrue(ticket)
            entry = self.mgr.consume_ticket(sid, ticket, "admin")
            self.assertEqual(entry["id"], sid)
            with self.assertRaises(PtyTicketError):
                self.mgr.consume_ticket(sid, ticket, "admin")   # 重放
            with self.assertRaises(PtyOwnerMismatch):
                self.mgr.consume_ticket(sid, "whatever", "bob")
            ticket2 = self.mgr.issue_ticket(sid, "admin", ttl=0.01)
            time.sleep(0.05)
            with self.assertRaises(PtyTicketError):
                self.mgr.consume_ticket(sid, ticket2, "admin")
            with self.assertRaises(PtyTicketError):
                self.mgr.consume_ticket(sid, "", "admin")
        finally:
            self.mgr.close(sid, "admin")

    def test_legacy_ticket_without_ttl_is_not_swept(self):
        """兼容旧 api_pty：直接写 entry["ticket"] 而不设过期时间时不能被清掉。"""
        sid = self._create()
        try:
            entry = self.mgr.get(sid, "admin")
            entry["ticket"] = "legacy-ticket"
            entry["ticket_expires_at"] = 0.0
            self.assertEqual(self.mgr.sweep(), [])
            self.assertEqual(self.mgr.get(sid, "admin")["ticket"], "legacy-ticket")
        finally:
            self.mgr.close(sid, "admin")

    def test_double_shutdown_keeps_single_history_entry(self):
        """sweep 与 close 同时到达时，收尾必须幂等（只留一条历史）。"""
        sid = self._create()
        entry = self.mgr.get(sid, "admin")
        first = self.mgr._shutdown(entry, reason="closed")
        second = self.mgr._shutdown(entry, reason="sweep")
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(self.mgr._ended_order.count(sid), 1)
        self.assertEqual(self.mgr.list_for("admin"), [])

    def test_reconnect_hint_running_then_gone(self):
        sid = self._create()
        hint = self.mgr.reconnect_hint(sid, "admin")
        self.assertTrue(hint["reconnectable"])
        self.assertTrue(hint["running"])
        self.assertEqual(hint["state"], "running")
        self.mgr.close(sid, "admin")
        gone = self.mgr.reconnect_hint(sid, "admin")
        self.assertFalse(gone["reconnectable"])
        self.assertEqual(gone["state"], "gone")
        self.assertIn("exit_code", gone)
        self.assertEqual(gone["reason"], "closed")

    def test_sweep_of_dead_session_and_history(self):
        sid = self.mgr.create(actor="admin", host="local", project_id="demo",
                              action_id="node.create",
                              argv=["/bin/bash", "-c", "exit 3"], env={}, program_allow=False)
        sess = self.mgr.get(sid, "admin")["session"]
        buf, done, _ = _pump(sess)
        self.assertTrue(done.wait(5))
        self.assertEqual(sess.exit_code, 3)
        # 宽限期内不抢收（收尾线程还要把最后输出写回浏览器）
        self.assertEqual(self.mgr.sweep(), [])
        time.sleep(mgrmod.SWEEP_GRACE + 0.2)
        killed = self.mgr.sweep()
        self.assertIn(sid, killed)
        self.assertEqual(self.mgr.list_for("admin"), [])
        hist = self.mgr.reconnect_hint(sid, "admin")
        self.assertEqual(hist["exit_code"], 3)
        self.assertEqual(hist["reason"], "exit")

    def test_audit_hook_fires_for_lifecycle(self):
        sid = self._create()
        self.mgr.close(sid, "admin")
        names = [e for e, _ in self.events]
        self.assertIn("session.create", names)
        self.assertIn("session.close", names)
        self.assertIn("pty.spawn", names)
        self.assertIn("pty.exit", names)
        data = dict(self.events)
        self.assertIn("session", data["session.create"])
        self.assertEqual(data["session.create"]["session"], sid)

    def test_spawn_failure_rolls_back_slot(self):
        with self.assertRaises(PtySpawnError) as cm:
            self._create(argv=["/bin/rm", "-rf", "/tmp/never"])
        self.assertEqual(cm.exception.status, 500)   # 服务端错误，不是 403
        self.assertEqual(self.mgr.list_for("admin"), [])
        sid = self._create()                    # 名额没有被占死
        self.mgr.close(sid, "admin")

    def test_resolve_action_uses_route_guard(self):
        reg = actions.Registry(MANIFEST_DIR)
        with self.assertRaises(PtyKindDenied):
            PtyManager.resolve_action(reg, "xray", "service.start", {})
        with self.assertRaises(PtyKindDenied):
            # 非交互批次变体绝不能开网页终端
            PtyManager.resolve_action(reg, "xray", "node.create.batch", {})
        act, _clean = PtyManager.resolve_action(
            reg, "hysteria2", "node.delete", {})
        self.assertEqual(act.exec["kind"], "pty")


# =========================================================================== RFC6455
def _client_frame(opcode, payload=b"", fin=True, mask=b"\x11\x22\x33\x44",
                  masked=True, rsv=0, force_len=None):
    """手工构造客户端帧（可以故意违反协议，用于负向测试）。"""
    b0 = (0x80 if fin else 0) | (rsv << 4) | opcode
    n = len(payload) if force_len is None else force_len
    out = bytearray([b0])
    flag = 0x80 if masked else 0
    if n < 126:
        out.append(flag | n)
    elif n < 65536:
        out.append(flag | 126)
        out += struct.pack("!H", n)
    else:
        out.append(flag | 127)
        out += struct.pack("!Q", n)
    if masked:
        out += mask
        out += bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    else:
        out += payload
    return bytes(out)


def _client_read_frame(sock):
    """读服务器发来的帧（服务器帧不掩码）。"""
    hdr = _recv_exact(sock, 2)
    op = hdr[0] & 0x0F
    ln = hdr[1] & 0x7F
    if ln == 126:
        ln = struct.unpack("!H", _recv_exact(sock, 2))[0]
    elif ln == 127:
        ln = struct.unpack("!Q", _recv_exact(sock, 8))[0]
    return op, _recv_exact(sock, ln)


def _recv_exact(sock, n):
    data = b""
    while len(data) < n:
        chunk = sock.recv(n - len(data))
        if not chunk:
            raise EOFError("closed")
        data += chunk
    return data


class _WSHarness:
    def __init__(self):
        self.client, self.server = socket.socketpair()
        self.client.settimeout(5)
        self.rfile = self.server.makefile("rb")
        self.conn = wsmod.WSConn(self.server, self.rfile)

    def send(self, data):
        self.client.sendall(data)

    def read_frame(self):
        return _client_read_frame(self.client)

    def close(self):
        for obj in (self.rfile, self.conn.sock, self.client):
            try:
                obj.close()
            except Exception:  # noqa: BLE001
                pass


class WsFrameTests(unittest.TestCase):
    def setUp(self):
        self.h = _WSHarness()

    def tearDown(self):
        self.h.close()

    def _read_frame_from_bytes(self, data):
        """走真实 read_frame：用 socketpair 把字节喂给它。"""
        r, w = socket.socketpair()
        try:
            w.sendall(data)
            w.close()
            return wsmod.read_frame(r.makefile("rb"))
        finally:
            r.close()

    def test_masked_frames_all_length_encodings_roundtrip(self):
        for n in (0, 5, 125, 126, 300, 65535, 65536, 70000):
            payload = bytes((i * 7) % 256 for i in range(n))
            fin, op, got = self._read_frame_from_bytes(
                _client_frame(wsmod.OP_BINARY, payload))
            self.assertTrue(fin)
            self.assertEqual(op, wsmod.OP_BINARY)
            self.assertEqual(got, payload, n)

    def test_partial_frame_across_reads(self):
        """帧被拆成多次 TCP 读也要正确拼出来（真实 socketpair）。"""
        payload = b"hello-partial-frame" * 100
        frame = _client_frame(wsmod.OP_TEXT, payload)

        def trickle():
            for i in range(0, len(frame), 7):
                self.h.send(frame[i:i + 7])
                time.sleep(0.002)

        th = threading.Thread(target=trickle, daemon=True)
        th.start()
        kind, got = self.h.conn.recv()
        th.join(2)
        self.assertEqual(kind, "text")
        self.assertEqual(got, payload)

    def test_fragmented_text_with_ping_between(self):
        self.h.send(_client_frame(wsmod.OP_TEXT, b"he", fin=False))
        self.h.send(_client_frame(wsmod.OP_PING, b"still-here"))
        self.h.send(_client_frame(wsmod.OP_CONT, b"llo", fin=False))
        self.h.send(_client_frame(wsmod.OP_CONT, b"!", fin=True))
        kind, payload = self.h.conn.recv()
        self.assertEqual((kind, payload), ("text", b"hello!"))
        op, pong = self.h.read_frame()          # 中间的 PING 已回 PONG
        self.assertEqual(op, wsmod.OP_PONG)
        self.assertEqual(pong, b"still-here")

    def test_server_send_binary_and_text(self):
        self.h.conn.send_binary(b"\x00\x01raw")
        self.h.conn.send_text("终端")
        op, data = self.h.read_frame()
        self.assertEqual((op, data), (wsmod.OP_BINARY, b"\x00\x01raw"))
        op, data = self.h.read_frame()
        self.assertEqual((op, data), (wsmod.OP_TEXT, "终端".encode()))

    def test_client_text_and_binary_roundtrip(self):
        self.h.send(_client_frame(wsmod.OP_TEXT, "输入".encode()))
        self.assertEqual(self.h.conn.recv(), ("text", "输入".encode()))
        self.h.send(_client_frame(wsmod.OP_BINARY, b"\x1b[32m\x00"))
        self.assertEqual(self.h.conn.recv(), ("binary", b"\x1b[32m\x00"))

    def test_invalid_utf8_text_frame_rejected(self):
        self.h.send(_client_frame(wsmod.OP_TEXT, b"\xff\xfe"))
        with self.assertRaises(wsmod.WSProtocolError):
            self.h.conn.recv()
        # 分片拼完再校验
        self.h.send(_client_frame(wsmod.OP_TEXT, b"ok", fin=False))
        self.h.send(_client_frame(wsmod.OP_CONT, b"\xff", fin=True))
        with self.assertRaises(wsmod.WSProtocolError):
            self.h.conn.recv()

    def test_close_frame_is_echoed_with_same_code(self):
        body = struct.pack("!H", 1001) + b"going away"
        self.h.send(_client_frame(wsmod.OP_CLOSE, body))
        kind, payload = self.h.conn.recv()
        self.assertEqual(kind, "close")
        self.assertEqual(payload, body)
        self.assertTrue(self.h.conn.closed)
        op, echoed = self.h.read_frame()
        self.assertEqual(op, wsmod.OP_CLOSE)
        self.assertEqual(struct.unpack("!H", echoed[:2])[0], 1001)

    def test_close_with_empty_payload(self):
        self.h.send(_client_frame(wsmod.OP_CLOSE, b""))
        self.assertEqual(self.h.conn.recv()[0], "close")
        op, echoed = self.h.read_frame()
        self.assertEqual(op, wsmod.OP_CLOSE)
        self.assertEqual(struct.unpack("!H", echoed[:2])[0], 1000)

    # ------------------------------------------------------------------ 负向
    def _expect_protocol_error(self, frame, needle=""):
        r, w = socket.socketpair()
        try:
            w.sendall(frame)
            w.close()
            with self.assertRaises(wsmod.WSProtocolError) as cm:
                wsmod.read_frame(r.makefile("rb"))
            if needle:
                self.assertIn(needle, str(cm.exception))
        finally:
            r.close()

    def test_unmasked_client_frame_rejected(self):
        self._expect_protocol_error(
            _client_frame(wsmod.OP_TEXT, b"x", masked=False), "not masked")

    def test_rsv_bits_rejected(self):
        self._expect_protocol_error(
            _client_frame(wsmod.OP_TEXT, b"x", rsv=4), "reserved")

    def test_unknown_opcode_rejected(self):
        self._expect_protocol_error(_client_frame(0x3, b""), "opcode")

    def test_oversize_frame_rejected_before_allocation(self):
        head = bytes([0x82, 0x80 | 127]) + struct.pack("!Q", 4 << 20) + b"AAAA"
        self._expect_protocol_error(head, "too large")

    def test_fragmented_control_frame_rejected(self):
        self._expect_protocol_error(
            _client_frame(wsmod.OP_PING, b"x", fin=False), "fragmented")

    def test_oversize_control_frame_rejected(self):
        self._expect_protocol_error(
            _client_frame(wsmod.OP_PING, b"x" * 200), "control frame")

    def test_control_frame_with_extended_length_rejected(self):
        # PING 用 126 扩展长度编码（长度值 1）也是违规（§5.5）
        mask = b"\x11\x22\x33\x44"
        frame = bytes([0x89, 0x80 | 126]) + struct.pack("!H", 1) + mask + \
            bytes([ord("x") ^ mask[0]])
        self._expect_protocol_error(frame, "7-bit length")

    def test_continuation_without_start_rejected(self):
        self.h.send(_client_frame(wsmod.OP_CONT, b"x"))
        with self.assertRaises(wsmod.WSProtocolError):
            self.h.conn.recv()

    def test_interleaved_data_frame_rejected(self):
        self.h.send(_client_frame(wsmod.OP_TEXT, b"a", fin=False))
        self.h.send(_client_frame(wsmod.OP_TEXT, b"b", fin=True))
        with self.assertRaises(wsmod.WSProtocolError):
            self.h.conn.recv()

    def test_single_byte_close_payload_rejected(self):
        self.h.send(_client_frame(wsmod.OP_CLOSE, b"\x03"))
        with self.assertRaises(wsmod.WSProtocolError):
            self.h.conn.recv()

    def test_invalid_close_code_rejected(self):
        self.h.send(_client_frame(wsmod.OP_CLOSE, struct.pack("!H", 1005)))
        with self.assertRaises(wsmod.WSProtocolError):
            self.h.conn.recv()

    def test_encode_frame_rejects_control_payload_over_125(self):
        with self.assertRaises(ValueError):
            wsmod.encode_frame(wsmod.OP_PING, b"x" * 126)
        with self.assertRaises(ValueError):
            wsmod.encode_frame(wsmod.OP_PING, b"x", fin=False)


class _FakeHandler:
    def __init__(self, headers):
        self.headers = headers
        self.status = None
        self.sent = []
        self.ended = False

    def send_response(self, code, message=None):
        self.status = (code, message)

    def send_header(self, key, value):
        self.sent.append((key.lower(), value))

    def end_headers(self):
        self.ended = True


class WsHandshakeTests(unittest.TestCase):
    KEY = "dGhlIHNhbXBsZSBub25jZQ=="
    ACCEPT = "s3pPLMBiTxaQ9kYGzzhZRbK+xOo="

    def _headers(self, **over):
        h = {"Upgrade": "websocket", "Connection": "Upgrade",
             "Sec-WebSocket-Version": "13", "Sec-WebSocket-Key": self.KEY}
        h.update(over)
        return h

    def test_101_handshake_headers(self):
        hd = _FakeHandler(self._headers())
        self.assertIsNone(wsmod.handshake(hd, "pcc.pty.v1"))
        self.assertEqual(hd.status, (101, "Switching Protocols"))
        self.assertTrue(hd.ended)
        sent = dict(hd.sent)
        self.assertEqual(sent["upgrade"], "websocket")
        self.assertEqual(sent["connection"], "Upgrade")
        self.assertEqual(sent["sec-websocket-accept"], self.ACCEPT)
        self.assertNotIn("sec-websocket-protocol", sent)   # 客户端没提议就不发
        self.assertNotIn("content-length", sent)
        self.assertNotIn("transfer-encoding", sent)

    def test_connection_header_token_list_accepted(self):
        hd = _FakeHandler(self._headers(Connection="keep-alive, Upgrade"))
        wsmod.handshake(hd)
        self.assertEqual(hd.status[0], 101)

    def test_subprotocol_negotiated_when_offered(self):
        hd = _FakeHandler(self._headers(**{"Sec-WebSocket-Protocol":
                                           "pcc.pty.v1, other"}))
        selected = wsmod.handshake(hd, "pcc.pty.v1")
        self.assertEqual(selected, "pcc.pty.v1")
        self.assertEqual(dict(hd.sent)["sec-websocket-protocol"], "pcc.pty.v1")

    def test_bad_handshakes_rejected(self):
        cases = [
            self._headers(Upgrade="h2c"),
            self._headers(Connection="keep-alive"),
            self._headers(**{"Sec-WebSocket-Version": "8"}),
            self._headers(**{"Sec-WebSocket-Key": ""}),
            self._headers(**{"Sec-WebSocket-Key": "c2hvcnQ="}),   # 5 字节
            self._headers(**{"Sec-WebSocket-Key": "!!!not base64!!!"}),
        ]
        for headers in cases:
            hd = _FakeHandler(headers)
            with self.assertRaises(wsmod.WSError, msg=headers):
                wsmod.handshake(hd)
            self.assertIsNone(hd.status, headers)
            self.assertFalse(hd.ended)


if __name__ == "__main__":
    unittest.main()
