"""重装时必须告知管理员密码状态（任务 2，核心）。

用户反馈原话："我一开始选择了删除然后重新安装，但它没有告知我密码，导致我现在
还要去那边找密码。"

根因：`bootstrap_admin` 检测到"已有管理员"时只说一句"保留原密码不变"，既不打印
凭据也不告诉用户该怎么找回 —— 用户以为会打印新密码，结果什么都没有。

本文件锁住：
1. 已有管理员 → 安装输出**显式**写出「沿用原密码 + 重置命令 + 忘记密码怎么办」。
2. 额外给一个 Y/N：是否现在重设新密码；y → 重设并提示"所有会话已吊销"。
3. 非交互（--yes）→ **不问**，但仍然打印"沿用原密码 + 重置命令"（且绝不能
   因为 ASSUME_YES 就把密码悄悄重置掉）。
4. 首次安装 / --purge 之后重装 → 打印新密码 + 写入 initial-admin（0600）+
   明确写"首次登录强制修改"。
5. `admin status` / `show-initial` 能回答"我现在到底该用哪个密码"。
6. 选 y 重设后旧会话立刻失效（AuthManager.set_password 撤会话 + 毁初始凭据）。
"""

from __future__ import annotations

import os
import pty
import re
import select
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INSTALL_SH = os.path.join(ROOT, "install.sh")
MAIN_PY = os.path.join(ROOT, "server", "main.py")


def read_install() -> str:
    with open(INSTALL_SH, encoding="utf-8") as fh:
        return fh.read()


FAKE_PY = r'''#!/bin/bash
# 只拦 install.sh 对 "server/main.py ..." 的调用，其它（gen_password 的 heredoc）转真 python3
if [[ "${1:-}" != "server/main.py" ]]; then exec "__REAL_PY__" "$@"; fi
sub="${2:-}"
case "$sub" in
  admin)
    act="${3:-status}"
    case "$act" in
      count) printf '%s\n' "${PCC_TEST_USER_COUNT:-0}" ;;
      reset-password)
        prev=""
        for a in "$@"; do
          if [[ "$prev" == "--admin-pass" ]]; then printf '%s' "$a" > "${PCC_TEST_PW_FILE}"; fi
          prev="$a"
        done
        printf '[pcc] password updated for admin; all sessions revoked\n'
        ;;
      *) : ;;
    esac
    ;;
  init)
    printf "[pcc] created administrator 'admin' (password change required at first login)\n"
    ;;
esac
exit 0
'''

FAKE_SYSTEMCTL = r'''#!/bin/bash
printf 'active\n'
exit 0
'''

SETUP = '''
ROOT=%(root)s/opt/proxy-control-center
ETC=%(root)s/etc
DATA=%(root)s/data
UNIT=pcc-server.service
ENVFILE=%(root)s/etc/server.env
ADMIN_USER=admin
ADMIN_PASS=""
PORT=8788; BASE_PATH=""
BIND=127.0.0.1; BIND_SCOPE=loopback
WANT_TLS=off; TLS_CERT=""
ROLE_LABEL="服务端 Web（Server）"
mkdir -p "$ROOT/server" "$ETC" "$DATA"
'''


class Base(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="pcc-admin-")
        self.bin = os.path.join(self.root, "bin")
        os.makedirs(self.bin, exist_ok=True)
        real_py = shutil.which("python3") or "/usr/bin/python3"
        for name, body in (("python3", FAKE_PY.replace("__REAL_PY__", real_py)),
                           ("systemctl", FAKE_SYSTEMCTL)):
            path = os.path.join(self.bin, name)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(body)
            os.chmod(path, 0o755)
        self.pw_file = os.path.join(self.root, "captured-password")
        self.envfile = os.path.join(self.root, "etc", "server.env")

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def path_env(self):
        return self.bin + os.pathsep + os.environ.get("PATH", "")

    def run_boot(self, stdin: str = "", count: int = 0, args: str = "",
                 pre: str = "", timeout: int = 30) -> subprocess.CompletedProcess:
        snippet = (SETUP % {"root": self.root} + args + "\n" + pre + "\nbootstrap_admin\n"
                   + "printf '\\nSTATE kept=%s reset=%s gen=%s\\n' "
                     '"$ADMIN_PASSWORD_KEPT" "$ADMIN_PASSWORD_RESET" "${GENERATED_PASS:-}"')
        code = "set -uo pipefail\nsource %s\n%s" % (shlex.quote(INSTALL_SH), snippet)
        e = {**os.environ, "NO_COLOR": "1", "PATH": self.path_env(),
             "PCC_TEST_USER_COUNT": str(count), "PCC_TEST_PW_FILE": self.pw_file,
             "PCC_NO_NET_PROBE": "1"}
        return subprocess.run(["bash", "-c", code], input=stdin, capture_output=True,
                              text=True, env=e, timeout=timeout)

    def run_boot_pty(self, steps: list[str], count: int = 0) -> str:
        """在真正的 TTY 下跑（reset_admin_password 只有在 tty 上才让人输两次密码）。"""
        snippet = (SETUP % {"root": self.root} + "INTERACTIVE=1\nbootstrap_admin\n"
                   + "printf '\\nSTATE kept=%s reset=%s\\n' "
                     '"$ADMIN_PASSWORD_KEPT" "$ADMIN_PASSWORD_RESET"')
        code = "set -uo pipefail\nsource %s\n%s" % (shlex.quote(INSTALL_SH), snippet)
        e = {**os.environ, "NO_COLOR": "1", "PATH": self.path_env(),
             "PCC_TEST_USER_COUNT": str(count), "PCC_TEST_PW_FILE": self.pw_file}
        master, slave = pty.openpty()
        proc = subprocess.Popen(["bash", "-c", code], stdin=slave, stdout=slave,
                                stderr=slave, env=e, close_fds=True)
        os.close(slave)
        for step in steps:
            time.sleep(0.15)
            os.write(master, (step + "\n").encode())
        time.sleep(0.15)
        os.write(master, b"\x04")   # Ctrl-D：给 read 一个 EOF，否则没有输入时它会一直等
        out = b""
        deadline = time.time() + 30
        while time.time() < deadline:
            ready, _, _ = select.select([master], [], [], 0.3)
            if ready:
                try:
                    chunk = os.read(master, 65536)
                except OSError:
                    break
                if not chunk:
                    break
                out += chunk
            elif proc.poll() is not None:
                break
        proc.wait(timeout=10)
        os.close(master)
        return out.decode("utf-8", "replace")

    def captured_password(self) -> str:
        if not os.path.isfile(self.pw_file):
            return ""
        with open(self.pw_file, encoding="utf-8") as fh:
            return fh.read().strip()


class TestExistingAdminIsAnnounced(Base):
    """"已有管理员"这条路径必须把话说清楚（原来什么都没说）。"""

    def test_declining_prints_kept_password_and_reset_hint(self):
        p = self.run_boot(stdin="n\n", count=1, pre="INTERACTIVE=1")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("沿用原密码 —— 本次未改动", p.stdout)
        self.assertIn("sudo proxyctl admin reset-password", p.stdout)
        self.assertIn("如忘记密码   : 同上命令可重置（会立即吊销所有会话）", p.stdout)
        self.assertIn("STATE kept=1 reset=0", p.stdout)
        # 说清楚"当前该用哪个密码"
        self.assertIn("当前密码", p.stdout)
        # 没有任何新密码被打印
        self.assertNotIn("初始密码     :", p.stdout)
        self.assertNotIn("本次新建", p.stdout)

    def test_asks_exactly_one_yes_no_question(self):
        p = self.run_boot(stdin="n\n", count=1, pre="INTERACTIVE=1")
        self.assertIn("是否现在重设一个新密码？[y/N]:", p.stdout)
        self.assertEqual(p.stdout.count("[y/N]"), 1, "只问一次，不要连环追问")

    def test_yes_flag_does_not_ask_but_still_explains(self):
        """非交互（--yes）：不问，但必须打印"沿用原密码 + 重置命令"。"""
        p = self.run_boot(stdin="", count=1, args="parse_args --yes")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertNotIn("[y/N]", p.stdout)
        self.assertIn("非交互安装，不改动密码", p.stdout)
        self.assertIn("沿用原密码 —— 本次未改动", p.stdout)
        self.assertIn("sudo proxyctl admin reset-password", p.stdout)
        self.assertIn("STATE kept=1 reset=0", p.stdout)

    def test_yes_flag_never_silently_resets(self):
        """--yes 时即使 stdin 里塞了 y，也不能把密码换掉。"""
        p = self.run_boot(stdin="y\n", count=1, args="parse_args --yes")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("STATE kept=1 reset=0", p.stdout)
        self.assertEqual(self.captured_password(), "")

    def test_reset_flag_skips_the_question(self):
        """--reset-admin-password：直接走重设，不问。"""
        p = self.run_boot(stdin="", count=1, args="parse_args --reset-admin-password")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertNotIn("[y/N]", p.stdout)
        self.assertIn("STATE kept=0 reset=1", p.stdout)
        self.assertTrue(self.captured_password(), "必须真的调用 reset-password")
        self.assertIn("新密码已生效：所有会话已吊销", p.stdout)


class TestResetOnDemand(Base):
    """选 y → 现在重设新密码，并明确提示会话已吊销。"""

    def test_yes_generates_random_and_prints_once(self):
        p = self.run_boot(stdin="y\n", count=1, pre="INTERACTIVE=1")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("STATE kept=0 reset=1", p.stdout)
        self.assertIn("新密码已生效：所有会话已吊销", p.stdout)
        self.assertIn("只显示这一次", p.stdout)
        captured = self.captured_password()
        self.assertTrue(captured, "y 分支必须真的调用 reset-password")
        self.assertIn(captured, p.stdout, "新密码必须打印出来（用户要能看见）")
        self.assertIn("sudo proxyctl admin reset-password", p.stdout)

    def test_interactive_double_entry_is_used(self):
        """真 TTY：输入两次新密码，用用户给的那个（不生成随机的）。"""
        out = self.run_boot_pty(["y", "My-Strong-Pass-9", "My-Strong-Pass-9"], count=1)
        self.assertIn("新密码:", out)
        self.assertIn("再输一次:", out)
        self.assertIn("STATE kept=0 reset=1", out)
        self.assertEqual(self.captured_password(), "My-Strong-Pass-9")
        self.assertIn("所有会话已吊销", out)

    def test_interactive_mismatch_retries_then_gives_up(self):
        out = self.run_boot_pty(["y", "aaaa1111bbbb", "cccc2222dddd",
                                 "eeee3333ffff", "gggg4444hhhh"], count=1)
        self.assertIn("两次输入不一致", out)
        # 三次都没输对 → 不重设，回落到"沿用原密码"
        self.assertIn("已取消重设密码", out)
        self.assertIn("沿用原密码 —— 本次未改动", out)


class TestFreshInstallPrintsNewPassword(Base):
    """库里没有管理员（首次安装 / --purge 之后重装）→ 打印新密码。"""

    def test_random_password_printed_and_written_0600(self):
        p = self.run_boot(stdin="", count=0)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("本次新建", p.stdout)
        self.assertIn("首次登录强制修改", p.stdout)
        self.assertIn("凭据文件", p.stdout)
        self.assertIn("sudo proxyctl admin show-initial", p.stdout)

        file = os.path.join(self.root, "etc", "initial-admin")
        self.assertTrue(os.path.isfile(file), "必须写 initial-admin")
        self.assertEqual(os.stat(file).st_mode & 0o777, 0o600, "initial-admin 必须 0600")
        with open(file, encoding="utf-8") as fh:
            data = dict(ln.split("=", 1) for ln in fh.read().splitlines() if "=" in ln)
        self.assertEqual(data["must_change"], "1")
        self.assertIn(data["password"], p.stdout, "打印的密码必须是真正生效的那一个")

    def test_admin_pass_stdin_is_used_but_not_echoed(self):
        """密码由用户给的场景：不打印、不落盘，但必须告诉他"用哪个 + 忘了怎么重置"。"""
        p = self.run_boot(stdin="Given-Password-12\n", count=0,
                          args="parse_args --admin-pass-stdin")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("密码由你指定", p.stdout)
        self.assertIn("sudo proxyctl admin reset-password", p.stdout)
        self.assertNotIn("Given-Password-12", p.stdout, "用户给的密码不应该被回显")
        file = os.path.join(self.root, "etc", "initial-admin")
        self.assertFalse(os.path.isfile(file), "用户自己给的密码不需要再落一份盘")

    def test_purge_reinstall_is_a_fresh_install(self):
        """两条重装路径的输出必须能区分：
        - 数据保留（默认）→ 已有管理员 → 沿用原密码 + 重置命令
        - --purge（数据删了）→ 全新初始化 → 打印新密码
        """
        kept = self.run_boot(stdin="", count=1, args="parse_args --yes")
        fresh = self.run_boot(stdin="", count=0)
        self.assertIn("沿用原密码", kept.stdout)
        self.assertNotIn("本次新建", kept.stdout)
        self.assertIn("本次新建", fresh.stdout)
        self.assertIn("首次登录强制修改", fresh.stdout)
        self.assertNotIn("沿用原密码", fresh.stdout)


class TestSummaryShowsPasswordState(Base):
    """安装完成摘要里也要有密码状态（用户只看最后几行）。"""

    def _summary(self, pre: str) -> str:
        snippet = (SETUP % {"root": self.root} + pre + "\nprint_summary\n")
        code = "set -uo pipefail\nsource %s\n%s" % (shlex.quote(INSTALL_SH), snippet)
        e = {**os.environ, "NO_COLOR": "1", "PATH": self.path_env(),
             "PCC_NO_NET_PROBE": "1"}
        p = subprocess.run(["bash", "-c", code], capture_output=True, text=True, env=e,
                           timeout=30)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout

    def test_kept_state(self):
        out = self._summary("ADMIN_PASSWORD_KEPT=1")
        self.assertIn("密码状态 : 沿用原密码（本次安装未改动）", out)
        self.assertIn("重置密码 : sudo proxyctl admin reset-password", out)

    def test_generated_state(self):
        out = self._summary('GENERATED_PASS="Abc123xyz!"')
        self.assertIn("初始密码 : Abc123xyz!", out)
        self.assertIn("首次登录强制修改", out)
        self.assertIn("sudo proxyctl admin show-initial", out)

    def test_reset_state(self):
        out = self._summary("ADMIN_PASSWORD_RESET=1")
        self.assertIn("密码状态 : 已按你的选择重设新密码", out)
        self.assertIn("所有会话已吊销", out)


class TestSourceWiring(unittest.TestCase):
    """静态约束：bootstrap_admin 必须问、必须打印、不许多说。"""

    def test_bootstrap_admin_asks_and_prints(self):
        sh = read_install()
        start = sh.index("bootstrap_admin() {")
        end = sh.index("print_summary() {", start)
        body = sh[start:end]
        self.assertIn("是否现在重设一个新密码？", body)
        self.assertIn("print_admin_state_kept", body)
        self.assertIn("ADMIN_PASSWORD_KEPT=1", body)
        self.assertIn("首次登录强制修改", body)
        self.assertIn("0600", body)
        # 非交互分支必须先排除，绝不能被 ASSUME_YES 自动当成"是"
        self.assertIn('"${ASSUME_YES:-0}" != 1', body)

    def test_kept_state_text_mentions_reset_and_forgot(self):
        sh = read_install()
        start = sh.index("print_admin_state_kept() {")
        end = sh.index("reset_admin_password() {", start)
        body = sh[start:end]
        self.assertIn("沿用原密码", body)
        self.assertIn("reset-password", body)
        self.assertIn("吊销所有会话", body)


class TestAdminCliAnswersWhichPassword(unittest.TestCase):
    """`admin status` / `show-initial` 必须回答"我现在到底该用哪个密码"。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-admcli-")
        self.data = os.path.join(self.tmp, "data")
        self.etc = os.path.join(self.tmp, "etc")
        self.root = os.path.join(self.tmp, "root")
        for d in (self.data, self.etc, self.root):
            os.makedirs(d, exist_ok=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _run(self, *args: str) -> subprocess.CompletedProcess:
        e = {**os.environ, "PCC_ROLE": "server", "PCC_DATA_DIR": self.data,
             "PCC_ETC_DIR": self.etc, "PCC_ROOT": self.root,
             "PCC_ALLOW_PUBLIC_API": "0"}
        return subprocess.run([sys.executable, MAIN_PY, *args], capture_output=True,
                              text=True, env=e, timeout=60, cwd=ROOT)

    def _write_initial(self) -> None:
        with open(os.path.join(self.etc, "initial-admin"), "w", encoding="utf-8") as fh:
            fh.write("username=admin\npassword=Init-Pass-123\ncreated_at=2026-01-01T00:00:00Z\n"
                     "must_change=1\nurl=http://127.0.0.1:8788\n")
        os.chmod(os.path.join(self.etc, "initial-admin"), 0o600)

    def test_status_says_use_the_initial_password_when_present(self):
        self._write_initial()
        p = self._run("admin", "status")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("initial cred    : present at", p.stdout)
        self.assertIn("password to use : 初始密码", p.stdout)
        self.assertIn("admin show-initial", p.stdout)

    def test_status_says_initial_was_replaced_when_destroyed(self):
        p = self._run("admin", "status")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("initial cred    : destroyed", p.stdout)
        self.assertIn("password to use : 你最后一次设置的密码", p.stdout)
        self.assertIn("reset-password", p.stdout)

    def test_show_initial_destroyed_is_explicit(self):
        p = self._run("admin", "show-initial")
        self.assertEqual(p.returncode, 1)
        self.assertIn("初始密码已被修改", p.stdout)
        self.assertIn("initial-admin 已销毁", p.stdout)
        self.assertIn("reset-password", p.stdout)
        self.assertIn("会立即吊销所有会话", p.stdout)

    def test_show_initial_present_prints_it_once(self):
        self._write_initial()
        p = self._run("admin", "show-initial")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("Init-Pass-123", p.stdout)
        self.assertIn("首次登录强制修改", p.stdout)
        self.assertIn("改密后自动销毁", p.stdout)


class TestResetRevokesSessions(unittest.TestCase):
    """选 y 重设之后：旧密码失效、旧会话被吊销、初始凭据被销毁。"""

    def setUp(self):
        sys.path.insert(0, os.path.join(ROOT, "server"))
        from pcc import config
        from pcc.db import Database
        self.config = config
        self.tmp = tempfile.mkdtemp(prefix="pcc-reset-")
        self._saved = (config.CONFIG.etc_dir, config.CONFIG.data_dir,
                       config.CONFIG.install_root)
        config.CONFIG.etc_dir = self.tmp
        config.CONFIG.data_dir = self.tmp
        config.CONFIG.install_root = self.tmp
        self.db = Database(os.path.join(self.tmp, "pcc.db"))
        self.db.init()
        from pcc.auth import AuthManager
        self.auth = AuthManager(self.db)

    def tearDown(self):
        (self.config.CONFIG.etc_dir, self.config.CONFIG.data_dir,
         self.config.CONFIG.install_root) = self._saved
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_set_password_kills_sessions_and_burns_initial_file(self):
        old = "Old-Pass-1234"
        new = "New-Pass-5678"
        uid = self.auth.create_user("admin", old, role="admin", must_change=True)
        path = self.config.CONFIG.initial_admin_path
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(f"username=admin\npassword={old}\n")
        os.chmod(path, 0o600)

        self.auth.login("admin", old, "127.0.0.1", "t")
        self.assertEqual(self.auth.session_count(), 1)

        self.auth.set_password(uid, new)

        self.assertEqual(self.auth.session_count(), 0, "旧会话必须立刻失效")
        self.assertFalse(self.auth.must_change(uid), "重置过的密码不再强制改")
        self.assertFalse(os.path.exists(path), "改密后 initial-admin 必须销毁")

        with self.assertRaises(Exception):
            self.auth.login("admin", old, "127.0.0.1", "t")
        self.auth.login("admin", new, "127.0.0.1", "t")
        self.assertEqual(self.auth.session_count(), 1)


if __name__ == "__main__":
    unittest.main()
