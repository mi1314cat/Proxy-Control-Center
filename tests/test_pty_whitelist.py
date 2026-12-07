"""PTY 程序白名单（F4 / 情报报告 D2）：不许"解释器透传"绕过。

老实现只比 ``argv[0]`` 的 basename，而且白名单里塞了 ``env``/``python``/``bash``/``ssh``，
于是下面这些都算"合法"：

    ["env", "rm", "-rf", "/"]          <- env 只是块垫板
    ["bash", "-c", "任意命令"]          <- -c 就是任意命令开关
    ["bash", "/tmp/别人写的.sh"]        <- 只要以 .sh 结尾就放行

而 ``session.py`` 的注释当时声称"即使上层 API 出 bug，也不能把 ``rm`` 直接塞进 PTY"。
这就是"声明与实现的偏差"：不是可利用洞（argv 来自 manifest），但会误导后来的维护者，
也让任何上层 API bug 直接变成 root 命令执行。

现在的契约（本文件逐条钉住）：

  * ``env``/``python``/``xargs``/``timeout``/``sudo`` … 这类"一个参数就能执行任意
    命令"的包装器**一律拒绝**，即使调用方显式写进 ``program_allow``；
  * 解释器（bash/sh/dash/zsh/ksh）只允许执行 **白名单目录下存在**的绝对路径脚本；
    ``-c``/``-s``/选项一律不合格；
  * 直接执行 ``*.sh``/``*.bash`` 仍然放行（内核菜单就是这么起的）；
  * ``ssh`` 只在 transport 造出来的 ``ssh -tt …`` 形态下、由 manager 显式放行；
  * ``program_allow=False`` 是**测试专用**旁路，生产路径不传。

还要钉一个事实：**PTY 子进程以 root 运行**（forkpty 后不降权，内核操作需要）。
这个事实必须进审计 —— ``pty.spawn`` 事件里带 uid/euid/is_root。
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc.pty.session import (DEFAULT_PROGRAM_ALLOW, INTERPRETERS,  # noqa: E402
                             PTY_TRANSPORT_ALLOW, WRAPPER_DENY, PtyError,
                             PtySession, check_program, script_roots)


def _cfg():
    """**每次调用时**重新取 CONFIG。

    不能 `from pcc.config import CONFIG` 之后就抱着不放：`tests/test_base_path.py`
    会 `del sys.modules["pcc.*"]`（为了重读环境变量），之后全量 discover 里
    各测试模块手里的 CONFIG 就不再是同一个对象了 —— 抱着旧对象改字段，
    被测代码读到的却是新对象，表现为"单独跑绿、全量跑红"。
    """
    from pcc.config import CONFIG
    return CONFIG


class _RootsOverride:
    """把 ``PCC_PTY_SCRIPT_ROOTS`` 指到临时目录（绝不写 /root/catmi 等真机路径）。"""

    def __init__(self, root: str):
        self.root = root
        self._old = None

    def __enter__(self):
        self._old = _cfg().pty_script_roots
        _cfg().pty_script_roots = self.root
        return self.root

    def __exit__(self, *exc):
        _cfg().pty_script_roots = self._old
        return False


class PtyWhitelistTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-pty-allow-")
        # 复刻内核的真实布局：<root>/hy2/hy2-panel-b.sh
        self.script_dir = os.path.join(self.tmp, "hy2")
        os.makedirs(self.script_dir, exist_ok=True)
        self.panel_script = os.path.join(self.script_dir, "hy2-panel-b.sh")
        with open(self.panel_script, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/bash\nexit 0\n")
        # 白名单外的脚本（存在，但不在 roots 里）
        self.outside = os.path.join(tempfile.mkdtemp(prefix="pcc-outside-"), "evil.sh")
        with open(self.outside, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/bash\nexit 0\n")

    def test_wrapper_env_cannot_be_used_as_a_stepping_stone(self):
        """``["env", "rm", "-rf", "/"]``：老实现能过，现在必须被拒。"""
        with _RootsOverride(self.tmp):
            with self.assertRaises(PtyError):
                check_program(["env", "rm", "-rf", "/"])
            # 即使显式把 env 写进白名单也不行（WRAPPER_DENY 无例外）
            with self.assertRaises(PtyError):
                check_program(["env", "rm", "-rf", "/"], {"env"})

    def test_every_wrapper_in_deny_list_is_rejected(self):
        for name in sorted(WRAPPER_DENY):
            with self.assertRaises(PtyError, msg=name):
                check_program([name, "/bin/bash", "-c", "true"], {name})

    def test_interpreters_are_not_wrappers_in_the_default_allow(self):
        """env/python 必须已经不在默认白名单里（老的 DEFAULT_PROGRAM_ALLOW 有它们）。"""
        self.assertNotIn("env", DEFAULT_PROGRAM_ALLOW)
        self.assertNotIn("python", DEFAULT_PROGRAM_ALLOW)
        self.assertNotIn("python3", DEFAULT_PROGRAM_ALLOW)
        self.assertNotIn("ssh", DEFAULT_PROGRAM_ALLOW)
        self.assertTrue(INTERPRETERS.issubset(DEFAULT_PROGRAM_ALLOW))

    def test_bash_with_whitelisted_script_path_passes(self):
        """内核菜单的真实形态：bash <白名单目录>/hy2/hy2-panel-b.sh。"""
        with _RootsOverride(self.tmp):
            check_program(["bash", self.panel_script])
            check_program(["bash", self.panel_script, "server"])
            check_program(["/bin/bash", self.panel_script])
            check_program(["sh", self.panel_script])

    def test_plain_rm_is_rejected(self):
        with _RootsOverride(self.tmp):
            with self.assertRaises(PtyError):
                check_program(["rm", "-rf", "/"])
            with self.assertRaises(PtyError):
                check_program(["/bin/rm", "-rf", "/"])
            with self.assertRaises(PtyError):
                check_program(["systemctl", "restart", "xray"])

    def test_interpreter_with_non_whitelisted_path_is_rejected(self):
        with _RootsOverride(self.tmp):
            # -c 是"任意命令"开关，不是脚本路径
            for argv in (["bash", "-c", "rm -rf /"],
                         ["bash", "-s"],
                         ["bash"],
                         ["sh", "-lc", "id"]):
                with self.assertRaises(PtyError, msg=argv):
                    check_program(argv)
            # 相对路径不合格
            with self.assertRaises(PtyError):
                check_program(["bash", "hy2-panel-b.sh"])
            # 存在但在白名单目录之外
            with self.assertRaises(PtyError):
                check_program(["bash", self.outside])
            # 绝对路径但不存在（不能"先放行再让内核去找"）
            with self.assertRaises(PtyError):
                check_program(["bash", os.path.join(self.tmp, "not-there.sh")])
            # /etc/passwd 存在但不是我们白名单目录里的脚本
            with self.assertRaises(PtyError):
                check_program(["bash", "/etc/passwd"])

    def test_wrapper_outside_deny_list_but_unknown_is_rejected(self):
        """白名单之外的程序名一律拒绝（默认拒绝，不是默认允许）。"""
        with self.assertRaises(PtyError):
            check_program(["/usr/bin/curl", "http://example.invalid"])

    def test_direct_script_exec_still_allowed(self):
        # 内核脚本直接 exec（manifest path 就是脚本本身）
        check_program([self.panel_script])
        check_program(["/opt/proxy-control-center/some.bash", "server"])

    def test_ssh_default_rejected_transport_allowed(self):
        with self.assertRaises(PtyError):
            check_program(["ssh", "-tt", "root@192.0.2.10", "bash /x.sh"])
        # manager 给远端 PTY 显式放行 transport 包装
        check_program(["ssh", "-tt", "root@192.0.2.10", "bash /x.sh"],
                      PTY_TRANSPORT_ALLOW)
        # 没有 -tt 不是 transport 造出来的形态
        with self.assertRaises(PtyError):
            check_program(["ssh", "root@192.0.2.10", "bash /x.sh"],
                          PTY_TRANSPORT_ALLOW)

    def test_control_characters_rejected(self):
        for argv in (["bash", "/x.sh\nrm -rf /"], ["bash", "/x.sh\x00"],
                     ["bash", "/x.sh\r"]):
            with self.assertRaises(PtyError):
                check_program(argv)

    def test_program_allow_false_is_the_documented_test_escape(self):
        # 显式关闭（仅测试/特权限定场景）：能跑任意 shell 片段
        check_program(["bash", "-c", "true"], False)
        check_program(["/bin/rm", "-rf", "/tmp/never"], False)

    def test_script_roots_include_the_configured_project_dir(self):
        """PCC_LOCAL_SCRIPTS_BASE / PCC_ROOT 自动进 roots（否则自定义安装目录会被自己挡住）。"""
        conf = _cfg()
        old = conf.local_scripts_base
        try:
            conf.local_scripts_base = "/srv/kernels/projects"
            roots = script_roots()
            self.assertIn("/srv/kernels/projects", roots)
            self.assertIn(os.path.abspath(conf.install_root.rstrip("/") or "/"), roots)
        finally:
            conf.local_scripts_base = old


class PtySpawnAuditTests(unittest.TestCase):
    """forkpty 之后**不降权**：这个事实必须出现在审计行里，而不是只在文档里。"""

    @staticmethod
    def _spawn(argv, events):
        sess = PtySession(argv, program_allow=False,
                          on_audit=lambda ev, **kw: events.append((ev, kw)))
        try:
            sess.wait_for_exit(5.0)
        finally:
            sess.close()
        return sess

    def test_spawn_audit_records_root_identity(self):
        events = []
        self._spawn(["/bin/bash", "-c", "exit 0"], events)
        names = [ev for ev, _ in events]
        self.assertIn("pty.spawn", names)
        payload = dict(events)["pty.spawn"]
        for key in ("uid", "euid", "is_root", "argv", "pid"):
            self.assertIn(key, payload, f"pty.spawn 审计缺少 {key}")
        self.assertEqual(payload["uid"], os.getuid())
        self.assertEqual(payload["euid"], os.geteuid())
        self.assertEqual(payload["is_root"], os.geteuid() == 0)
        # 以 root 跑是"内核操作需要"的既定取舍，文档落点必须存在
        doc = os.path.join(ROOT, "docs", "26-security-hardening.md")
        self.assertTrue(os.path.isfile(doc), "缺少 PTY 以 root 运行的文档落点")
        with open(doc, encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn("PTY 以 root 运行", text)


if __name__ == "__main__":
    unittest.main()
