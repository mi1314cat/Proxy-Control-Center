"""确认框只要 Y/N（任务 1）。

用户反馈原话："你让我确认，我一般就是 Y 跟 N，不要让我输特别多。像我这种防呆的
东西，要确认的就一个 Y/N 就好了，一般这东西就能防止错误。"

所以本文件锁住四件事：
1. **Y/N 矩阵**：y / Y / yes / YES 通过；n / N / no / 空回车 / 其它任意输入 → 否。
2. **非法输入重问，最多 3 次**，用完仍非法 → 当作"否"（安全侧默认）。
3. **公网二次确认**：不再要求输入 PUBLIC；y → 放行 0.0.0.0；n / 空 / 其它 →
   取消并回落到 127.0.0.1，且安装继续（不是 die）。
4. **长字符串确认已消失**：安装脚本里不再有 PUBLIC / DELETE-KERNELS 这类需要
   手打的确认字样（保留"必须输入具体值"的场景：端口、密码、路径、主机名）。

全部是脚本级测试：`source install.sh` 后单独调用函数，不真装、不需要 root。
"""

from __future__ import annotations

import os
import re
import shlex
import subprocess
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INSTALL_SH = os.path.join(ROOT, "install.sh")

INTERACTIVE = {"PCC_INTERACTIVE": "1", "PCC_NO_NET_PROBE": "1"}


def run_bash(snippet: str, stdin: str = "", env: dict | None = None,
             timeout: int = 30) -> subprocess.CompletedProcess:
    script = "set -uo pipefail\nsource %s\n%s" % (shlex.quote(INSTALL_SH), snippet)
    e = {**os.environ, "NO_COLOR": "1"}
    e.update(env or {})
    return subprocess.run(["bash", "-c", script], input=stdin,
                          capture_output=True, text=True, env=e, timeout=timeout)


RESULT = r'''printf '\nRESULT bind=%s scope=%s allow=%s\n' "$BIND" "$BIND_SCOPE" "$ALLOW_PUBLIC"'''

#: 直接问一次 confirm_yn，把 0/1 变成可断言的一行
ASK = r'''confirm_yn "确认继续？"; printf '\nRC=%s\n' "$?"'''


def _rc(proc: subprocess.CompletedProcess) -> str:
    for line in proc.stdout.splitlines():
        if line.startswith("RC="):
            return line[3:]
    raise AssertionError(f"没有 RC 行；stdout=\n{proc.stdout}\nstderr=\n{proc.stderr}")


def _result(proc: subprocess.CompletedProcess) -> dict:
    for line in proc.stdout.splitlines():
        if line.startswith("RESULT "):
            return dict(kv.split("=", 1) for kv in line[len("RESULT "):].split())
    raise AssertionError(f"没有 RESULT 行；stdout=\n{proc.stdout}\nstderr=\n{proc.stderr}")


def read_install() -> str:
    with open(INSTALL_SH, encoding="utf-8") as fh:
        return fh.read()


class TestConfirmMatrix(unittest.TestCase):
    """y/Y/yes/YES/Yes → 是；n/N/no/空/其它 → 否。"""

    YES = ("y", "Y", "yes", "YES", "Yes", "yEs", "  y  ")
    NO = ("n", "N", "no", "NO", "No", "", "   ", "x", "1", "2", "true", "nah")

    def test_yes_tokens(self):
        for token in self.YES:
            with self.subTest(token=token):
                p = run_bash(ASK, stdin=f"{token}\n")
                self.assertEqual(p.returncode, 0, p.stderr)
                self.assertEqual(_rc(p), "0", f"{token!r} 应当被当成「是」")

    def test_no_tokens(self):
        for token in self.NO:
            with self.subTest(token=token):
                p = run_bash(ASK, stdin=f"{token}\n")
                self.assertEqual(p.returncode, 0, p.stderr)
                self.assertEqual(_rc(p), "1", f"{token!r} 应当被当成「否」")

    def test_empty_line_is_no(self):
        """回车 = 取消（默认 N）。"""
        p = run_bash(ASK, stdin="\n")
        self.assertEqual(_rc(p), "1")
        self.assertIn("[y/N]", p.stdout)

    def test_prompt_shows_yn_default(self):
        p = run_bash(ASK, stdin="y\n")
        self.assertIn("确认继续？[y/N]:", p.stdout)

    def test_assume_yes_short_circuits(self):
        """--yes：一个字都不读，直接是。"""
        p = run_bash('parse_args --yes\n' + ASK, stdin="")
        self.assertEqual(_rc(p), "0")
        self.assertNotIn("[y/N]", p.stdout)

    def test_invalid_then_valid_reasks(self):
        p = run_bash(ASK, stdin="maybe\ny\n")
        self.assertEqual(_rc(p), "0")
        self.assertIn("请输入 y 或 n", p.stdout)
        # 重问：提示出现两次（第一次 + 重问一次）
        self.assertEqual(p.stdout.count("[y/N]"), 2)

    def test_invalid_three_times_gives_up_as_no(self):
        p = run_bash(ASK, stdin="a\nb\nc\n")
        self.assertEqual(_rc(p), "1", "3 次都非法必须按「否」处理")
        self.assertEqual(p.stdout.count("[y/N]"), 3)
        self.assertEqual(p.stdout.count("请输入 y 或 n"), 2)

    def test_eof_is_no(self):
        p = run_bash(ASK, stdin="")
        self.assertEqual(_rc(p), "1", "stdin 关了（非交互）必须按「否」处理")

    def test_legacy_confirm_alias_is_yn(self):
        p = run_bash(r'''confirm "确认继续？"; printf '\nRC=%s\n' "$?"''', stdin="y\n")
        self.assertEqual(_rc(p), "0")


class TestPublicConfirmation(unittest.TestCase):
    """公网监听二次确认：文案 + Y/N 分支 + 取消后回落回环且安装继续。"""

    def _bind(self, stdin: str) -> subprocess.CompletedProcess:
        return run_bash("resolve_bind\n" + RESULT, stdin=stdin, env=INTERACTIVE)

    def test_prompt_text_is_the_agreed_one(self):
        p = self._bind("3\nn\n")
        self.assertIn("⚠ 公网可达：0.0.0.0:8788 将对整个互联网开放（明文 HTTP）", p.stdout)
        self.assertIn("需要配置 TLS/反代 + 强密码", p.stdout)
        self.assertIn("确认继续？[y/N]:", p.stdout)

    def test_yes_keeps_public_bind(self):
        for token in ("y", "Y", "yes"):
            with self.subTest(token=token):
                p = self._bind(f"3\n{token}\n")
                r = _result(p)
                self.assertEqual(r["bind"], "0.0.0.0")
                self.assertEqual(r["scope"], "public")
                self.assertEqual(r["allow"], "1")

    def test_no_falls_back_to_loopback_and_install_continues(self):
        for token in ("n", "N", "no", ""):
            with self.subTest(token=token):
                p = self._bind(f"3\n{token}\n")
                self.assertEqual(p.returncode, 0, "取消不是失败：安装必须继续")
                r = _result(p)
                self.assertEqual(r["bind"], "127.0.0.1")
                self.assertEqual(r["scope"], "loopback")
                self.assertEqual(r["allow"], "0")
                self.assertIn("已取消公网监听", p.stdout)

    def test_other_input_cancels(self):
        """其它任意输入 = 否（不再有 PUBLIC 这个魔法词）。"""
        p = self._bind("3\nPUBLIC\n")
        self.assertEqual(p.returncode, 0, p.stderr)
        r = _result(p)
        self.assertEqual(r["bind"], "127.0.0.1")
        self.assertEqual(r["allow"], "0")
        self.assertIn("已取消公网监听", p.stdout)

    def test_explicit_bind_flag_asks_yn(self):
        """交互式 --bind 0.0.0.0：仍然要 Y/N 二次确认（不是静默放行）。"""
        p = run_bash("parse_args --bind 0.0.0.0\nresolve_bind\n" + RESULT,
                     stdin="y\n", env=INTERACTIVE)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(_result(p)["scope"], "public")
        self.assertIn("确认继续？[y/N]:", p.stdout)

    def test_allow_public_flag_skips_question(self):
        p = run_bash("parse_args --bind 0.0.0.0 --allow-public\nresolve_bind\n" + RESULT,
                     stdin="", env=INTERACTIVE)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(_result(p)["scope"], "public")
        self.assertNotIn("[y/N]", p.stdout)


class TestReinstallKeepsPort(unittest.TestCase):
    """重装不能把面板悄悄挪到下一个端口（用户的书签/反代/防火墙会全部失效）。"""

    PORT_SETUP = """
PORT=""; PORT_RANGE=""; DEFAULT_PORT=8788
ENVFILE=@ENVF@
UNIT=pcc-server.service
TEST_ACTIVE=@ACTIVE@
systemctl() { printf '%s\n' "$TEST_ACTIVE"; }
collect_listeners() { LISTEN_TCP=" "; LISTEN_UDP=" "; }
port_bindable() { printf 'OK'; }
"""

    def _run(self, env_port: str, active: str, extra: str = "") -> subprocess.CompletedProcess:
        import tempfile
        tmp = tempfile.mkdtemp(prefix="pcc-port-")
        envf = os.path.join(tmp, "server.env")
        with open(envf, "w", encoding="utf-8") as fh:
            fh.write(f"PCC_PORT={env_port}\n")
        setup = (self.PORT_SETUP.replace("@ENVF@", shlex.quote(envf))
                 .replace("@ACTIVE@", active))
        snippet = (setup + extra
                   + "\nresolve_port\nprintf '\\nRESULT port=%s\\n' \"$PORT\"")
        return run_bash(snippet)

    def test_reuses_port_held_by_our_own_unit(self):
        p = self._run("8788", "active")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("RESULT port=8788", p.stdout)
        self.assertIn("沿用当前端口 8788", p.stdout)

    def test_no_reuse_when_our_unit_is_down(self):
        """服务没跑（端口可能已被别人占）→ 仍走真实检测，不盲目复用。"""
        p = self._run("8788", "inactive")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("RESULT port=", p.stdout)
        self.assertNotIn("沿用当前端口", p.stdout)

    def test_explicit_port_wins(self):
        p = self._run("8788", "active", extra="PORT=9911\n")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("RESULT port=9911", p.stdout)


class TestLongStringConfirmationsAreGone(unittest.TestCase):
    """公共确认词从安装脚本里消失；"必须输入具体值"的场景保留。"""

    def test_no_public_magic_word_in_prompts(self):
        sh = read_install()
        self.assertNotIn('需要输入 PUBLIC', sh)
        self.assertNotIn('请输入 PUBLIC', sh)
        self.assertNotIn('!= "PUBLIC"', sh)
        self.assertNotIn('== "PUBLIC"', sh)

    def test_no_delete_kernels_magic_word(self):
        sh = read_install()
        # 允许在注释里提到历史做法，但不允许再作为提示/比较条件出现
        self.assertNotIn("输入 DELETE-KERNELS", sh)
        self.assertNotIn('== "DELETE-KERNELS"', sh)
        self.assertNotIn("PLEASE TYPE", sh)
        self.assertIn('confirm_yn "确认删除上面列出的内核？"', sh)

    def test_kernel_removal_uses_yn(self):
        body = read_install()
        start = body.index("remove_kernels() {")
        end = body.index("# ---------------------------------------------------------------- status/diag",
                         start)
        self.assertIn("confirm_yn", body[start:end])
        self.assertIn("已取消内核清理", body[start:end])

    def test_uninstall_confirmation_uses_yn(self):
        body = read_install()
        start = body.index("uninstall_role() {")
        end = body.index("# ---------------------------------------------------------------- 内核清理", start)
        self.assertIn('confirm "确认卸载', body[start:end])

    def test_specific_value_prompts_are_kept(self):
        """端口 / 密码 / IP 这些"必须输具体值"的提示不能被误删。"""
        sh = read_install()
        self.assertIn("请输入新端口（1-65535）", sh)
        self.assertIn("请输入要绑定的内网 IP", sh)
        self.assertIn("新密码:", sh)

    def test_no_numeric_12_confirm_left(self):
        """旧的 1/2 数字确认框必须彻底消失（改用 Y/N）。"""
        sh = read_install()
        self.assertNotIn("请选择 [1/2]", sh)
        self.assertNotIn("是    ${C_ACC}[2]${C_RESET} 否", sh)


if __name__ == "__main__":
    unittest.main()
