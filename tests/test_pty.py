"""PTY 子系统测试：真终端语义 + 动作白名单。

对应需求 §4.4：网页终端必须是真 PTY（winsize / Ctrl-C / 退出码），
且只能启动 manifest 登记过的 pty 动作。
"""
import os
import sys
import tempfile
import threading
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc import actions  # noqa: E402
from pcc.pty.manager import PtyDenied, PtyManager  # noqa: E402
from pcc.pty.session import PtySession  # noqa: E402


def _pty(argv, **kwargs):
    """测试专用：显式关闭 PTY 程序白名单（``program_allow=False``）。

    这些用例验证的是**终端语义**（winsize / Ctrl-C / 退出码 / EIO / 信号处置），
    需要跑任意 shell 片段；生产路径永远不传 ``program_allow=False``。
    白名单本身的规则由 ``tests/test_pty_whitelist.py`` 单独钉住。
    """
    kwargs.setdefault("program_allow", False)
    return PtySession(argv, **kwargs)


MANIFEST_DIR = os.path.join(ROOT, "manifests")


def _read_until(sess, needle: bytes, timeout=5.0):
    """后台线程跑阻塞的 pump()，主线程等目标字节出现。"""
    buf = bytearray()
    done = threading.Event()

    def reader():
        try:
            sess.pump(lambda b: buf.extend(b))
        finally:
            done.set()

    th = threading.Thread(target=reader, daemon=True)
    th.start()
    t0 = time.time()
    while needle not in buf and time.time() - t0 < timeout:
        if done.is_set():
            break
        time.sleep(0.02)
    return buf, done, th


class PtySessionTests(unittest.TestCase):
    def test_prompt_and_input(self):
        sess = _pty(["/bin/bash", "-c",
                           'printf "menu> "; read x; printf "GOT:[%s]\\n" "$x"'])
        try:
            buf, done, _ = _read_until(sess, b"menu>")
            self.assertIn(b"menu>", buf)
            self.assertEqual(sess.write(b"2\n"), 2)
            done.wait(5)
            self.assertIn(b"GOT:[2]", bytes(buf))
            self.assertEqual(sess.exit_code, 0)
        finally:
            sess.close()

    def test_exit_code_propagates(self):
        sess = _pty(["/bin/bash", "-c", "echo bye; exit 7"])
        try:
            buf, done, _ = _read_until(sess, b"bye")
            done.wait(5)
            self.assertEqual(sess.exit_code, 7)
        finally:
            sess.close()

    def test_ctrl_c_sends_sigint(self):
        """^C 必须真的变成 SIGINT（真终端语义，不是管道）。"""
        sess = _pty(["/bin/bash", "-c",
                           'trap \'echo GOT_SIGINT; exit 130\' INT; '
                           'echo ready; while :; do sleep 0.2; done'])
        try:
            buf, done, _ = _read_until(sess, b"ready")
            self.assertIn(b"ready", buf)
            sess.write(b"\x03")            # 终端的 ^C
            done.wait(6)
            text = bytes(buf)
            self.assertTrue(sess.exit_code == 130 or b"GOT_SIGINT" in text,
                            f"^C 未触发 SIGINT: exit={sess.exit_code} out={text[-120:]!r}")
        finally:
            sess.close()

    def test_resize_sets_winsize(self):
        sess = _pty(["/bin/bash", "-c",
                           'printf "size:%s\\n" "$(stty size 2>/dev/null)"; sleep 0.3'],
                          cols=100, rows=30)
        try:
            buf, done, _ = _read_until(sess, b"size:")
            sess.resize(132, 43)
            done.wait(5)
            self.assertEqual((sess.cols, sess.rows), (132, 43))
        finally:
            sess.close()

    def test_output_keeps_ansi(self):
        sess = _pty(["/bin/bash", "-c", r'printf "\033[32mGREEN\033[0m\n"'])
        try:
            buf, done, _ = _read_until(sess, b"GREEN")
            done.wait(5)
            self.assertIn(b"\x1b[32m", bytes(buf), "ANSI 被剥掉了")
        finally:
            sess.close()

    def test_empty_argv_rejected(self):
        with self.assertRaises(Exception):
            _pty([])


class SshPtyLaunchTests(unittest.TestCase):
    """审计发现：PTY 不能默认跑在控制中心；ssh 主机必须 forkpty 包 ssh -tt。"""

    def test_local_host_uses_argv_directly(self):
        from pcc.transport import build_pty_launch
        argv, env, cwd = build_pty_launch(
            {"id": "h", "name": "n"}, ["bash", "/x.sh"], {"A": "b"}, "/tmp")
        self.assertEqual(argv, ["bash", "/x.sh"])
        self.assertEqual(env, {"A": "b"})
        self.assertEqual(cwd, "/tmp")

    def test_ssh_host_wraps_with_tt(self):
        from pcc.transport import build_pty_launch
        host = {"id": "h", "name": "cc", "address": "192.0.2.10",
                "transport": "ssh", "ssh_user": "root", "ssh_port": 22,
                "ssh_key": "/root/.ssh/id_ed25519"}
        argv, env, cwd = build_pty_launch(host, ["bash", "/cache/x.sh"],
                                          {"A": "b"}, "/root/catmi")
        self.assertEqual(argv[0], "ssh")
        joined = " ".join(argv)
        self.assertIn("-tt", argv)                 # 必须分配远端 tty
        self.assertIn("root@192.0.2.10", joined)
        self.assertNotIn("-T", argv)
        # 远端命令是最后一条、且做了转义（含 cd 与 env）
        remote = argv[-1]
        self.assertIn("A=b", remote)
        self.assertIn("cd ", remote)
        self.assertIn("bash", remote)
        self.assertEqual(env, {})                  # 本地不继承 PCC_* 环境

    def test_pty_supported_reports_mode(self):
        from pcc.transport import pty_supported
        ok, why = pty_supported({"id": "h", "name": "n"})
        self.assertTrue(ok); self.assertIn("local", why)
        ok2, why2 = pty_supported({"id": "h2", "name": "cc", "address": "1.2.3.4",
                                   "transport": "ssh"})
        self.assertTrue(ok2); self.assertIn("ssh", why2)


class PtyManagerTests(unittest.TestCase):
    def setUp(self):
        self.reg = actions.Registry(MANIFEST_DIR)
        self.mgr = PtyManager(max_sessions=2, max_seconds=30, idle_seconds=10)

    def test_non_pty_action_denied(self):
        """网页终端不能拿来做任意命令 —— 只允许 manifest 里的 pty 动作。"""
        with self.assertRaises(PtyDenied):
            PtyManager.resolve_action(self.reg, "xray", "service.start", {})
        with self.assertRaises(PtyDenied):
            PtyManager.resolve_action(self.reg, "xray", "config.validate", {})

    def test_unknown_action_denied(self):
        with self.assertRaises(PtyDenied):
            PtyManager.resolve_action(self.reg, "xray", "rm.rf", {})

    def test_known_pty_action_resolves(self):
        # hysteria2 node.create 是登记过的 pty 动作
        act, params = PtyManager.resolve_action(
            self.reg, "hysteria2", "node.create", {"name": "t1"})
        self.assertEqual(act.exec.get("kind"), "pty")
        self.assertIn("name", params)

    def test_send_and_exit(self):
        sid = self.mgr.create(actor="admin", host="local", project_id="hysteria2",
                              action_id="node.create",
                              argv=["/bin/bash", "-c",
                                    'printf "q> "; read a; echo "A:$a"'], env={},
                              program_allow=False)
        sess = self.mgr.get(sid, "admin")["session"]
        buf, done, _ = _read_until(sess, b"q>")
        sess.write(b"1\n")
        done.wait(5)
        self.assertIn(b"A:1", bytes(buf))
        self.mgr.close(sid, "admin")
        self.assertEqual(self.mgr.list_for("admin"), [])

    def test_session_is_owner_bound(self):
        sid = self.mgr.create(actor="admin", host="local", project_id="hysteria2",
                              action_id="node.create",
                              argv=["/bin/bash", "-c", "sleep 0.5"], env={}, program_allow=False)
        try:
            with self.assertRaises(PtyDenied):
                self.mgr.get(sid, "other-user")
            self.assertEqual(len(self.mgr.list_for("other-user")), 0)
        finally:
            self.mgr.close(sid, "admin")

    def test_concurrency_cap(self):
        ids = []
        try:
            for _ in range(2):
                ids.append(self.mgr.create(
                    actor="admin", host="local", project_id="hysteria2",
                    action_id="node.create",
                    argv=["/bin/bash", "-c", "sleep 5"], env={}, program_allow=False))
            with self.assertRaises(PtyDenied):
                self.mgr.create(actor="admin", host="local", project_id="hysteria2",
                                action_id="node.create",
                                argv=["/bin/bash", "-c", "sleep 5"], env={}, program_allow=False)
        finally:
            for s in ids:
                self.mgr.close(s, "admin")

    def test_build_argv_from_action(self):
        act, params = PtyManager.resolve_action(
            self.reg, "hysteria2", "node.create", {"name": "x"})
        argv, env = self.mgr.build_argv(
            act, params, ctx={"_scripts": "/cache/hysteria2",
                              "_install_dir": "/root/catmi/hy2"})
        self.assertEqual(argv[0], "bash")
        self.assertEqual(argv[1], "/cache/hysteria2/hy2-panel-b.sh")

    def test_build_argv_requires_context(self):
        """缺占位符上下文必须**大声失败**，不能把字面量 {_scripts} 当路径执行。"""
        act, params = PtyManager.resolve_action(
            self.reg, "hysteria2", "node.create", {"name": "x"})
        with self.assertRaises(PtyDenied):
            self.mgr.build_argv(act, params)


if __name__ == "__main__":
    unittest.main()
