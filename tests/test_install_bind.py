"""监听地址选择（任务 3）：分支 / 二次确认 / 非交互闸门 / 输出文案。

全部是**脚本级**测试：`source install.sh` 后单独调用 `resolve_bind` /
`finalize_bind` / `print_summary`（install.sh 对 source 有保护，不会跑主流程，
也不会真的安装）。所以这里既覆盖交互三分支，也覆盖非交互拒绝路径，还不需要
root、不需要 systemd。
"""

from __future__ import annotations

import os
import shlex
import subprocess
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INSTALL_SH = os.path.join(ROOT, "install.sh")


def run_bash(snippet: str, stdin: str = "", env: dict | None = None,
             timeout: int = 30) -> subprocess.CompletedProcess:
    """source install.sh 后执行片段。stdin 直接作为子进程输入（不经过管道，
    这样 read 在同一个 shell 里，变量能留下来）。"""
    script = "set -uo pipefail\nsource %s\n%s" % (shlex.quote(INSTALL_SH), snippet)
    e = {**os.environ, "NO_COLOR": "1"}
    e.update(env or {})
    return subprocess.run(["bash", "-c", script], input=stdin,
                          capture_output=True, text=True, env=e, timeout=timeout)


#: 开头补一个换行：交互提示（printf，不带换行）和这行结果常常连在同一行
RESULT = r'''printf '\nRESULT bind=%s scope=%s allow=%s\n' "$BIND" "$BIND_SCOPE" "$ALLOW_PUBLIC"'''


def _read_install() -> str:
    with open(INSTALL_SH, encoding="utf-8") as fh:
        return fh.read()


def _result(proc: subprocess.CompletedProcess) -> dict:
    for line in proc.stdout.splitlines():
        if line.startswith("RESULT "):
            return dict(kv.split("=", 1) for kv in line[len("RESULT "):].split())
    raise AssertionError(f"没有 RESULT 行；stdout=\n{proc.stdout}\nstderr=\n{proc.stderr}")


class TestNonInteractiveGate(unittest.TestCase):
    """非交互：默认回环；PCC_BIND 可覆盖；通配地址没有显式开关 → 拒绝。"""

    def test_default_is_loopback(self):
        p = run_bash('parse_args --mode server --yes\nresolve_bind\n' + RESULT)
        self.assertEqual(p.returncode, 0, p.stderr)
        r = _result(p)
        self.assertEqual(r["bind"], "127.0.0.1")
        self.assertEqual(r["scope"], "loopback")
        self.assertIn("非交互安装：默认只监听回环", p.stdout)

    def test_pcc_bind_env_overrides(self):
        p = run_bash('parse_args --mode client --yes\nresolve_bind\n' + RESULT,
                     env={"PCC_BIND": "10.11.12.13"})
        self.assertEqual(p.returncode, 0, p.stderr)
        r = _result(p)
        self.assertEqual(r["bind"], "10.11.12.13")
        self.assertEqual(r["scope"], "lan")
        self.assertIn("局域网内其它设备", p.stdout)

    def test_pcc_bind_loopback_stays_loopback(self):
        p = run_bash('parse_args --mode server --yes\nresolve_bind\n' + RESULT,
                     env={"PCC_BIND": "127.0.0.1"})
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(_result(p)["scope"], "loopback")

    def test_pcc_bind_wildcard_without_flag_is_rejected(self):
        p = run_bash('parse_args --mode server --yes\nresolve_bind\n' + RESULT,
                     env={"PCC_BIND": "0.0.0.0"})
        self.assertNotEqual(p.returncode, 0, "PCC_BIND=0.0.0.0 没有 --allow-public 时必须拒绝")
        self.assertIn("拒绝安装", p.stderr)
        self.assertIn("--allow-public", p.stderr)
        self.assertIn("非交互安装默认只监听 127.0.0.1", p.stderr)
        self.assertIn("docs/03-operations.md", p.stderr)
        self.assertNotIn("RESULT ", p.stdout)

    def test_bind_flag_wildcard_without_flag_is_rejected(self):
        p = run_bash('parse_args --mode server --yes --bind 0.0.0.0\nresolve_bind\n' + RESULT)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("拒绝安装：--bind", p.stderr)

    def test_public_ip_without_flag_is_rejected(self):
        """绑公网 IP 和 0.0.0.0 一样是暴露：没有 --allow-public 也拒绝。"""
        p = run_bash('parse_args --mode server --yes\nresolve_bind\n' + RESULT,
                     env={"PCC_BIND": "203.0.113.7"})
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("拒绝安装", p.stderr)
        self.assertIn("203.0.113.7", p.stderr)

    def test_public_ip_with_allow_public_accepted(self):
        p = run_bash('parse_args --mode server --yes --allow-public\nresolve_bind\n' + RESULT,
                     env={"PCC_BIND": "203.0.113.7"})
        self.assertEqual(p.returncode, 0, p.stderr)
        r = _result(p)
        self.assertEqual(r["bind"], "203.0.113.7")
        self.assertEqual(r["scope"], "public")

    def test_ipv6_wildcard_is_rejected_too(self):
        p = run_bash('parse_args --mode server --yes\nresolve_bind\n' + RESULT,
                     env={"PCC_BIND": "::"})
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("拒绝安装", p.stderr)

    def test_wildcard_with_allow_public_is_accepted(self):
        p = run_bash('parse_args --mode server --yes --allow-public\nresolve_bind\n' + RESULT,
                     env={"PCC_BIND": "0.0.0.0"})
        self.assertEqual(p.returncode, 0, p.stderr)
        r = _result(p)
        self.assertEqual(r["bind"], "0.0.0.0")
        self.assertEqual(r["scope"], "public")
        self.assertEqual(r["allow"], "1")
        self.assertNotIn("拒绝安装", p.stderr)

    def test_allow_public_env_is_accepted(self):
        p = run_bash('parse_args --mode server --yes\nresolve_bind\n' + RESULT,
                     env={"PCC_BIND": "0.0.0.0", "PCC_ALLOW_PUBLIC": "1"})
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(_result(p)["scope"], "public")

    def test_bind_flag_overrides_env(self):
        p = run_bash('parse_args --mode server --yes --bind 127.0.0.1\nresolve_bind\n' + RESULT,
                     env={"PCC_BIND": "10.0.0.9"})
        self.assertEqual(p.returncode, 0, p.stderr)
        r = _result(p)
        self.assertEqual(r["bind"], "127.0.0.1")
        self.assertEqual(r["scope"], "loopback")

    def test_non_tty_without_yes_is_still_non_interactive(self):
        """stdin 不是 TTY（且没 --yes）→ 不问，直接回环。"""
        p = run_bash('parse_args --mode server\nresolve_bind\n' + RESULT, "3\n")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(_result(p)["scope"], "loopback")
        self.assertNotIn("这个 Web 面板要如何被访问？", p.stdout)

    def test_yes_makes_it_non_interactive(self):
        """--yes（且没有强制交互）→ 不询问；即使 stdin 里塞了 3 也不选公网。"""
        p = run_bash('parse_args --mode server --yes\nresolve_bind\n' + RESULT,
                     stdin="3\ny\n")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(_result(p)["scope"], "loopback")
        self.assertNotIn("这个 Web 面板要如何被访问？", p.stdout)


class TestInteractiveChoices(unittest.TestCase):
    """交互式：明确询问三分支；公网必须二次确认；局域网列出网卡。"""

    INTERACTIVE = {"PCC_INTERACTIVE": "1"}

    def test_prompt_lists_three_choices_with_default(self):
        p = run_bash("resolve_bind\n" + RESULT, stdin="1\n", env=self.INTERACTIVE)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("这个 Web 面板要如何被访问？", p.stdout)
        self.assertIn("1) 仅本机（127.0.0.1，最安全，需 SSH 隧道或 Nginx 反代）", p.stdout)
        self.assertIn("← 默认", p.stdout)
        self.assertIn("2) 局域网（绑定本机内网 IP，例如 192.168.x.x）", p.stdout)
        self.assertIn("3) 公网（0.0.0.0，任何人可访问）", p.stdout)

    def test_enter_uses_safe_default(self):
        p = run_bash("resolve_bind\n" + RESULT, stdin="\n", env=self.INTERACTIVE)
        self.assertEqual(p.returncode, 0, p.stderr)
        r = _result(p)
        self.assertEqual(r["bind"], "127.0.0.1")
        self.assertEqual(r["scope"], "loopback")

    def test_choice_1_loopback(self):
        p = run_bash("resolve_bind\n" + RESULT, stdin="1\n", env=self.INTERACTIVE)
        self.assertEqual(_result(p)["scope"], "loopback")

    def test_invalid_choice_falls_back_to_loopback(self):
        p = run_bash("resolve_bind\n" + RESULT, stdin="9\n", env=self.INTERACTIVE)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(_result(p)["scope"], "loopback")
        self.assertIn("无效选择", p.stdout)

    def test_choice_2_lists_nics_and_binds_selected(self):
        override = ('detect_lan_addrs() { printf "%s\\n" '
                    '"eth0 10.11.12.13" "ens3 10.0.0.7"; }\n')
        p = run_bash(override + "resolve_bind\n" + RESULT, stdin="2\n2\n", env=self.INTERACTIVE)
        self.assertEqual(p.returncode, 0, p.stderr)
        r = _result(p)
        self.assertEqual(r["bind"], "10.0.0.7")
        self.assertEqual(r["scope"], "lan")
        self.assertIn("检测到本机这些网卡地址", p.stdout)
        self.assertIn("eth0  10.11.12.13", p.stdout)
        self.assertIn("ens3  10.0.0.7", p.stdout)
        self.assertIn("局域网内其它设备", p.stdout)

    def test_choice_2_default_is_first_address(self):
        override = ('detect_lan_addrs() { printf "%s\\n" '
                    '"eth0 10.11.12.13" "ens3 10.0.0.7"; }\n')
        p = run_bash(override + "resolve_bind\n" + RESULT, stdin="2\n\n", env=self.INTERACTIVE)
        self.assertEqual(_result(p)["bind"], "10.11.12.13")

    def test_choice_2_manual_entry(self):
        override = ('detect_lan_addrs() { printf "%s\\n" '
                    '"eth0 10.11.12.13" "ens3 10.0.0.7"; }\n')
        p = run_bash(override + "resolve_bind\n" + RESULT,
                     stdin="2\n0\n172.20.5.5\n", env=self.INTERACTIVE)
        r = _result(p)
        self.assertEqual(r["bind"], "172.20.5.5")
        self.assertEqual(r["scope"], "lan")

    def test_choice_2_without_detected_nic_asks_manual(self):
        override = 'detect_lan_addrs() { true; }\n'
        p = run_bash(override + "resolve_bind\n" + RESULT,
                     stdin="2\n10.9.8.7\n", env=self.INTERACTIVE)
        self.assertEqual(p.returncode, 0, p.stderr)
        r = _result(p)
        self.assertEqual(r["bind"], "10.9.8.7")
        self.assertEqual(r["scope"], "lan")
        self.assertIn("没有检测到内网地址", p.stdout)

    def test_choice_3_needs_a_yes(self):
        """公网要二次确认：只要一个 y（不再要求输入 PUBLIC）。"""
        p = run_bash("resolve_bind\n" + RESULT, stdin="3\ny\n", env=self.INTERACTIVE)
        self.assertEqual(p.returncode, 0, p.stderr)
        r = _result(p)
        self.assertEqual(r["bind"], "0.0.0.0")
        self.assertEqual(r["scope"], "public")
        self.assertEqual(r["allow"], "1")
        # 危险提示的四条要点必须都在
        self.assertIn("公网", p.stdout)
        self.assertIn("TLS", p.stdout)
        self.assertIn("反代", p.stdout)
        self.assertIn("强密码", p.stdout)
        self.assertIn("暴露面风险", p.stdout)
        self.assertIn("docs/03-operations.md", p.stdout)
        self.assertIn("docs/02-architecture.md", p.stdout)
        # 二次确认文案：一句 Y/N，不再是长字符串
        self.assertIn("确认继续？[y/N]:", p.stdout)
        self.assertNotIn("请输入 PUBLIC", p.stdout)

    def test_choice_3_cancel_falls_back_loopback(self):
        p = run_bash("resolve_bind\n" + RESULT, stdin="3\nn\n", env=self.INTERACTIVE)
        self.assertEqual(p.returncode, 0, p.stderr)
        r = _result(p)
        self.assertEqual(r["bind"], "127.0.0.1")
        self.assertEqual(r["scope"], "loopback")
        self.assertEqual(r["allow"], "0")
        self.assertIn("已取消公网监听", p.stdout)

    def test_choice_3_other_input_is_not_accepted(self):
        """其它任意输入（含历史魔法词 PUBLIC）= 否。"""
        for token in ("public", "PUBLIC", "x", "1"):
            with self.subTest(token=token):
                p = run_bash("resolve_bind\n" + RESULT, stdin=f"3\n{token}\n",
                             env=self.INTERACTIVE)
                self.assertEqual(_result(p)["scope"], "loopback")

    def test_choice_3_empty_input_cancels(self):
        p = run_bash("resolve_bind\n" + RESULT, stdin="3\n\n", env=self.INTERACTIVE)
        self.assertEqual(_result(p)["scope"], "loopback")

    def test_explicit_bind_flag_public_asks_then_accepts(self):
        """交互式 + --bind 0.0.0.0：仍然要二次确认（不是静默放行）。"""
        p = run_bash("parse_args --bind 0.0.0.0\nresolve_bind\n" + RESULT,
                     stdin="y\n", env=self.INTERACTIVE)
        self.assertEqual(p.returncode, 0, p.stderr)
        r = _result(p)
        self.assertEqual(r["scope"], "public")
        self.assertIn("确认继续？[y/N]:", p.stdout)

    def test_explicit_bind_flag_public_cancel_keeps_loopback(self):
        p = run_bash("parse_args --bind 0.0.0.0\nresolve_bind\n" + RESULT,
                     stdin="n\n", env=self.INTERACTIVE)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(_result(p)["scope"], "loopback")

    def test_explicit_lan_ip_does_not_ask_for_confirmation(self):
        p = run_bash("parse_args --bind 10.11.12.13\nresolve_bind\n" + RESULT,
                     stdin="y\n", env=self.INTERACTIVE)
        self.assertEqual(p.returncode, 0, p.stderr)
        r = _result(p)
        self.assertEqual(r["bind"], "10.11.12.13")
        self.assertEqual(r["scope"], "lan")
        self.assertIn("局域网内其它设备", p.stdout)


class TestSummaryOutput(unittest.TestCase):
    """安装完成后的输出必须按实际绑定变化。"""

    SETUP = '''
PORT=8788; BASE_PATH=""; ADMIN_USER=admin
DATA=/var/lib/proxy-control-center; UNIT=pcc-server.service
ENVFILE=/etc/proxy-control-center/server.env
ROLE_LABEL="服务端 Web（Server）"; WANT_TLS=off; TLS_CERT=""
'''

    def _summary(self, bind: str, allow_public: int = 0) -> str:
        snippet = (self.SETUP + f"ALLOW_PUBLIC={allow_public}\n"
                   f"finalize_bind {shlex.quote(bind)}\nprint_summary\n")
        # 关掉联网探测：摘要测试不依赖这台机器有没有公网 IP
        p = run_bash(snippet, env={"PCC_NO_NET_PROBE": "1"})
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertNotIn("\x1b[", p.stdout)   # NO_COLOR=1，纯文本便于断言
        return p.stdout

    def test_loopback_entry_and_tunnel_hint(self):
        out = self._summary("127.0.0.1")
        self.assertIn("Web 入口 : http://127.0.0.1:8788（仅本机）", out)
        self.assertIn("ssh -N -L 8788:127.0.0.1:8788", out)
        self.assertIn("Nginx 反代或 SSH 隧道", out)

    def test_lan_entry_says_lan_reachable(self):
        out = self._summary("10.11.12.13")
        self.assertIn("Web 入口 : http://10.11.12.13:8788（局域网可访问）", out)
        self.assertIn("局域网内其它设备可直接访问", out)
        self.assertNotIn("（仅本机）", out)

    def test_public_entry_warns_loudly(self):
        out = self._summary("0.0.0.0", allow_public=1)
        # 入口给人的是具体地址；0.0.0.0 只出现在"监听地址"那一行
        self.assertIn("监听地址 : 0.0.0.0:8788（所有网卡）", out)
        self.assertNotIn("http://0.0.0.0:8788", out)
        self.assertIn("（公网可达）", out)
        self.assertIn("公网可达警告", out)
        self.assertIn("TLS", out)
        self.assertIn("强密码", out)
        self.assertIn("docs/03-operations.md", out)

    def test_specific_public_ip_entry_warns(self):
        out = self._summary("203.0.113.7", allow_public=1)
        # 绑具体 IP 时入口就是它；监听地址同样是它
        self.assertIn("Web 入口 : http://203.0.113.7:8788（公网可达）", out)
        self.assertIn("监听地址 : 203.0.113.7:8788（公网可达）", out)
        self.assertIn("公网可达警告", out)

    def test_entry_line_depends_on_bind(self):
        loop = self._summary("127.0.0.1")
        lan = self._summary("10.1.2.3")
        pub = self._summary("0.0.0.0", allow_public=1)
        self.assertNotEqual(loop.splitlines(), lan.splitlines())
        self.assertNotEqual(lan.splitlines(), pub.splitlines())
        self.assertIn("（仅本机）", loop)
        self.assertIn("（局域网可访问）", lan)
        self.assertIn("（公网可达）", pub)


class TestBindHelpers(unittest.TestCase):
    def test_scope_classification(self):
        p = run_bash(
            'for a in 127.0.0.1 ::1 localhost 0.0.0.0 :: 10.20.30.40 10.0.0.7 ""; do '
            'printf "%s=%s\\n" "${a:-<empty>}" "$(bind_scope_of "$a")"; done')
        self.assertEqual(p.returncode, 0, p.stderr)
        got = dict(line.split("=", 1) for line in p.stdout.strip().splitlines())
        self.assertEqual(got["127.0.0.1"], "loopback")
        self.assertEqual(got["::1"], "loopback")
        self.assertEqual(got["localhost"], "loopback")
        self.assertEqual(got["0.0.0.0"], "public")
        self.assertEqual(got["::"], "public")
        self.assertEqual(got["10.20.30.40"], "lan")
        self.assertEqual(got["10.0.0.7"], "lan")
        self.assertEqual(got["<empty>"], "unknown")

    def test_public_address_classification(self):
        p = run_bash(
            'for a in 172.16.5.5 172.31.255.1 172.32.5.5 169.254.1.1 '
            '203.0.113.9 198.51.100.4 fd12::1 fe80::1 panel.example.com; do '
            'printf "%s=%s\\n" "$a" "$(bind_scope_of "$a")"; done')
        self.assertEqual(p.returncode, 0, p.stderr)
        got = dict(line.split("=", 1) for line in p.stdout.strip().splitlines())
        self.assertEqual(got["172.16.5.5"], "lan")
        self.assertEqual(got["172.31.255.1"], "lan")
        self.assertEqual(got["172.32.5.5"], "public")
        self.assertEqual(got["169.254.1.1"], "lan")
        self.assertEqual(got["203.0.113.9"], "public")
        self.assertEqual(got["198.51.100.4"], "public")
        self.assertEqual(got["fd12::1"], "lan")
        self.assertEqual(got["fe80::1"], "lan")
        self.assertEqual(got["panel.example.com"], "public")


    def test_write_env_records_scope(self):
        self.assertIn("PCC_BIND_SCOPE=", _read_install())

    def test_install_info_records_scope(self):
        self.assertIn("bind_scope=", _read_install())


class TestInstallRoleWiring(unittest.TestCase):
    """resolve_bind 必须在写盘之前、且只在安装路径里调用一次。"""

    def _body(self, name: str, sh: str) -> str:
        start = sh.index(f"{name}() {{")
        end = sh.index("# ----------------------------------------------------------------", start)
        return sh[start:end]

    def test_install_role_resolves_bind_before_writes(self):
        sh = _read_install()
        body = self._body("install_role", sh)
        self.assertIn("resolve_bind", body)
        self.assertEqual(body.count("resolve_bind"), 1)
        self.assertLess(body.index("resolve_bind"), body.index("mkdir -p"),
                        "监听地址必须在创建任何目录之前确定（拒绝时不写盘）")
        self.assertLess(body.index("resolve_bind"), body.index("resolve_src"),
                        "监听地址必须在拉源码之前确定")

    def test_update_role_does_not_rebind(self):
        sh = _read_install()
        body = self._body("update_role", sh)
        self.assertNotIn("resolve_bind", body,
                         "更新不应改已有安装的监听地址")

    def test_install_role_prints_scope(self):
        sh = _read_install()
        body = self._body("install_role", sh)
        self.assertIn("bind_scope_label", body)


if __name__ == "__main__":
    unittest.main()
