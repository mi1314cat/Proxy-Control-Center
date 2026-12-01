"""执行后端（本机 / SSH）的契约测试。

这些测试守护 Phase 2 的核心承诺：
  * 不需要任何常驻 Agent 就能执行原项目脚本
  * 绝不经过 shell 拼接
  * 未登记的主机、未白名单的程序一律拒绝
"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc.exec.base import ExecError, ExecResult, check_argv  # noqa: E402
from pcc.exec.local import LocalExecutor  # noqa: E402
from pcc.exec.ssh import (DEFAULT_PROGRAM_ALLOW, HostRegistry, SSHExecutor,  # noqa: E402
                          SSHTarget)


class ArgvValidationTests(unittest.TestCase):
    def test_rejects_empty(self):
        with self.assertRaises(ExecError):
            check_argv([])
        with self.assertRaises(ExecError):
            check_argv([""])

    def test_rejects_control_chars(self):
        for bad in ("a\nb", "a\rb", "a\x00b"):
            with self.assertRaises(ExecError):
                check_argv(["echo", bad])

    def test_rejects_non_string(self):
        with self.assertRaises(ExecError):
            check_argv(["echo", 123])

    def test_accepts_normal(self):
        self.assertEqual(check_argv(["bash", "/x.sh", "add"]),
                         ["bash", "/x.sh", "add"])


class LocalExecutorTests(unittest.TestCase):
    def test_runs_argv_without_shell(self):
        r = LocalExecutor().run(["printf", "%s", "hi"])
        self.assertTrue(r.ok)
        self.assertEqual(r.stdout, "hi")
        self.assertEqual(r.backend, "local")

    def test_shell_metacharacters_are_not_interpreted(self):
        # 如果是 shell 拼接，$HOME 会被展开；argv 直传则原样输出
        r = LocalExecutor().run(["printf", "%s", "$HOME; rm -rf /"])
        self.assertEqual(r.stdout, "$HOME; rm -rf /")

    def test_exit_code_propagates(self):
        r = LocalExecutor().run(["bash", "-c", "exit 7"])
        self.assertEqual(r.exit_code, 7)
        self.assertFalse(r.ok)

    def test_env_injection(self):
        r = LocalExecutor().run(["bash", "-c", 'printf "%s" "$PCC_X"'],
                                env={"PCC_X": "v1"})
        self.assertEqual(r.stdout, "v1")

    def test_stdin_data(self):
        r = LocalExecutor().run(["cat"], stdin_data="abc")
        self.assertEqual(r.stdout, "abc")

    def test_missing_program_raises(self):
        with self.assertRaises(ExecError):
            LocalExecutor().run(["pcc-definitely-not-a-program"])

    def test_timeout(self):
        r = LocalExecutor().run(["sleep", "5"], timeout=1)
        self.assertTrue(r.timed_out)
        self.assertEqual(r.exit_code, 124)

    def test_probe(self):
        self.assertTrue(LocalExecutor().probe()["available"])


class SSHSafetyTests(unittest.TestCase):
    def test_program_allowlist(self):
        ex = SSHExecutor(SSHTarget("h", "127.0.0.1"))
        with self.assertRaises(ExecError):
            ex._check_program("curl")      # 不在默认白名单
        ex._check_program("bash")          # 在白名单
        ex._check_program("/usr/bin/systemctl")

    def test_absolute_path_uses_basename(self):
        ex = SSHExecutor(SSHTarget("h", "1.2.3.4"))
        ex._check_program("/bin/bash")
        with self.assertRaises(ExecError):
            ex._check_program("/usr/bin/curl")

    def test_default_allow_covers_proxy_kernels(self):
        for p in ("systemctl", "journalctl", "bash", "xray", "mihomo",
                  "sing-box", "hysteria"):
            self.assertIn(p, DEFAULT_PROGRAM_ALLOW)


class HostRegistryTests(unittest.TestCase):
    def test_local_always_available(self):
        reg = HostRegistry()
        self.assertEqual(reg.executor_for(None).name, "local")
        self.assertEqual(reg.executor_for("local").name, "local")

    def test_unregistered_host_rejected(self):
        reg = HostRegistry()
        with self.assertRaises(ExecError):
            reg.executor_for("no-such-host")

    def test_registered_host_returns_ssh(self):
        reg = HostRegistry()
        reg.add(SSHTarget("rn", "203.0.113.9", "root", 2222))
        ex = reg.executor_for("rn")
        self.assertEqual(ex.name, "ssh")
        self.assertEqual(ex.target.port, 2222)

    def test_ssh_base_has_batchmode_and_timeout(self):
        ex = SSHExecutor(SSHTarget("h", "1.2.3.4", "root", 22), connect_timeout=7)
        base = ex._ssh_base()
        joined = " ".join(base)
        self.assertIn("BatchMode=yes", joined)
        self.assertIn("ConnectTimeout=7", joined)
        self.assertIn("-T", base)          # 非交互不分配 tty（PTY 走另一条路径）

    def test_ssh_command_is_argv_array(self):
        """远端命令必须是参数数组，不得出现 shlex 拼接后的单串。"""
        ex = SSHExecutor(SSHTarget("h", "1.2.3.4"))
        captured = {}

        class FakeLocal(LocalExecutor):
            def run(self, argv, **kw):
                captured["argv"] = argv
                return ExecResult(exit_code=0)

        import pcc.exec.ssh as sshmod
        orig = sshmod.SSHTarget
        try:
            # 打桩：替换 LocalExecutor 的引用
            import pcc.exec.local as localmod
            real = localmod.LocalExecutor
            localmod.LocalExecutor = FakeLocal
            ex.run(["bash", "/x/y.sh", "add"], env={"A": "b"})
        finally:
            import pcc.exec.local as localmod2
            localmod2.LocalExecutor = real
        argv = captured["argv"]
        self.assertIsInstance(argv, list)
        # 远端命令被 shlex.join 成**一条**参数（ssh 会按空格重组，必须自己转义）
        joined = argv[-1]
        self.assertIsInstance(joined, str)
        for token in ("env", "A=b", "bash", "/x/y.sh", "add"):
            self.assertIn(token, joined)
        self.assertEqual(argv[-2], "root@1.2.3.4")   # 目标不能带端口

    def test_remote_command_is_single_quoted_string(self):
        ex = SSHExecutor(SSHTarget("h", "1.2.3.4"))
        captured = {}

        class FakeLocal(LocalExecutor):
            def run(self, argv, **kw):
                captured["argv"] = argv
                return ExecResult(exit_code=0)

        import pcc.exec.local as localmod
        real = localmod.LocalExecutor
        localmod.LocalExecutor = FakeLocal
        try:
            ex.run(["bash", "-c", 'echo "x y"; ls'])
        finally:
            localmod.LocalExecutor = real
        joined = captured["argv"][-1]
        # 空格必须被引号包住，否则远端 shell 会把命令拆开
        self.assertIn("'echo", joined.replace('"x y"', "Q"))


if __name__ == "__main__":
    unittest.main()
