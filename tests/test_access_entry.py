"""访问入口 vs 监听地址（用户反馈追加）：入口必须是人能敲的地址。

用户原话："他的入口不是公网地址"。`0.0.0.0` 是监听地址（所有网卡），不是浏览器
地址。所以安装完成摘要 / 菜单「进入我的面板」/ `proxyctl status` 三处都必须：

    Web 入口 : http://203.0.113.9:8788（公网可达）     ← 给人用，必须具体
    监听地址 : 0.0.0.0:8788（所有网卡）  ⚠ 公网可达    ← 技术事实，可以通配

覆盖：
1. 通配绑定 → 探测到的公网 IP；探测失败 → 本机网卡地址 + "未能确定公网地址"。
2. 回环 → 127.0.0.1（仅本机）+ SSH 隧道命令。
3. 具体 IP（内网/公网）→ 直接用它。
4. 三处口径一致（打印摘要 / 面板报告 / status），且与 proxyctl 同款实现。
5. 入口行里**绝不出现 0.0.0.0**。

全部是脚本级测试：source install.sh / proxyctl 后单调用函数，不需要 root。
"""

from __future__ import annotations

import os
import re
import shlex
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INSTALL_SH = os.path.join(ROOT, "install.sh")
PROXYCTL = os.path.join(ROOT, "proxyctl")

ENV_BODY = """PCC_ROLE=%(role)s
PCC_BIND=%(bind)s
PCC_BIND_SCOPE=%(scope)s
PCC_PORT=%(port)s
PCC_BASE_PATH=
PCC_TLS_CERT=
"""


def run_sh(script: str, snippet: str, stdin: str = "", env: dict | None = None,
           timeout: int = 30) -> subprocess.CompletedProcess:
    code = "set -uo pipefail\nsource %s\n%s" % (shlex.quote(script), snippet)
    e = {**os.environ, "NO_COLOR": "1", "PCC_NO_NET_PROBE": "1"}
    e.update(env or {})
    return subprocess.run(["bash", "-c", code], input=stdin,
                          capture_output=True, text=True, env=e, timeout=timeout)


SETUP = '''
PORT=8788; BASE_PATH=""; ADMIN_USER=admin
DATA=/var/lib/proxy-control-center; UNIT=pcc-server.service
ENVFILE=/etc/proxy-control-center/server.env
ROLE_LABEL="服务端 Web（Server）"; WANT_TLS=off; TLS_CERT=""
'''


def entry_line(out: str) -> str:
    for line in out.splitlines():
        if "Web 入口" in line:
            return line.strip()
    raise AssertionError("没有 Web 入口 行：\n" + out)


def listen_line(out: str) -> str:
    for line in out.splitlines():
        if "监听地址" in line:
            return line.strip()
    raise AssertionError("没有 监听地址 行：\n" + out)


class TestSummaryEntry(unittest.TestCase):
    """安装完成摘要：入口按真实可访问地址，监听地址按实际绑定。"""

    def _summary(self, bind: str, allow_public: int = 0, env: dict | None = None,
                 extra: str = "") -> str:
        snippet = (SETUP + extra + f"\nALLOW_PUBLIC={allow_public}\n"
                   f"finalize_bind {shlex.quote(bind)}\nprint_summary\n")
        p = run_sh(INSTALL_SH, snippet, env=env)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertNotIn("\x1b[", p.stdout)
        return p.stdout

    def test_wildcard_uses_detected_public_ip(self):
        out = self._summary("0.0.0.0", allow_public=1,
                            env={"PCC_PUBLIC_IP": "203.0.113.9"})
        self.assertEqual(entry_line(out), "Web 入口 : http://203.0.113.9:8788（公网可达）")
        self.assertEqual(listen_line(out),
                         "监听地址 : 0.0.0.0:8788（所有网卡）  ⚠ 公网可达")
        self.assertNotIn("http://0.0.0.0:8788", out)

    def test_wildcard_without_probe_falls_back_to_nic(self):
        """探测不到公网 → 用本机网卡地址，并明说"未能确定公网地址"（绝不瞎编）。"""
        out = self._summary("0.0.0.0", allow_public=1,
                            extra='primary_lan_addr() { printf "10.11.12.13"; }\n')
        self.assertEqual(entry_line(out), "Web 入口 : http://10.11.12.13:8788（公网可达）")
        self.assertIn("未能确定公网地址，请用你实际的公网 IP 或域名访问", out)
        self.assertIn("监听地址 : 0.0.0.0:8788（所有网卡）", out)

    def test_wildcard_with_nothing_detected_prints_placeholder(self):
        out = self._summary("0.0.0.0", allow_public=1,
                            extra='primary_lan_addr() { true; }\n')
        self.assertEqual(entry_line(out),
                         "Web 入口 : http://<你的公网IP或域名>:8788（公网可达）")
        self.assertIn("未能确定公网地址", out)

    def test_loopback_stays_localhost_with_tunnel(self):
        out = self._summary("127.0.0.1")
        self.assertEqual(entry_line(out), "Web 入口 : http://127.0.0.1:8788（仅本机）")
        self.assertEqual(listen_line(out), "监听地址 : 127.0.0.1:8788（仅本机回环）")
        self.assertIn("ssh -N -L 8788:127.0.0.1:8788", out)

    def test_specific_lan_ip_is_used_verbatim(self):
        out = self._summary("10.11.12.13",
                            env={"PCC_PUBLIC_IP": "203.0.113.9"})
        self.assertEqual(entry_line(out),
                         "Web 入口 : http://10.11.12.13:8788（局域网可访问）")
        self.assertEqual(listen_line(out),
                         "监听地址 : 10.11.12.13:8788（局域网可访问）")

    def test_specific_public_ip_is_used_verbatim(self):
        out = self._summary("203.0.113.7", allow_public=1,
                            env={"PCC_PUBLIC_IP": "198.51.100.1"})
        self.assertEqual(entry_line(out), "Web 入口 : http://203.0.113.7:8788（公网可达）")
        self.assertEqual(listen_line(out),
                         "监听地址 : 203.0.113.7:8788（公网可达）  ⚠ 公网可达")

    def test_public_ip_wins_over_nic_probe(self):
        out = self._summary("0.0.0.0", allow_public=1,
                            env={"PCC_PUBLIC_IP": "203.0.113.9"},
                            extra='primary_lan_addr() { printf "10.9.9.9"; }\n')
        self.assertIn("http://203.0.113.9:8788", out)
        self.assertNotIn("10.9.9.9", out)

    def test_access_host_override_wins(self):
        out = self._summary("0.0.0.0", allow_public=1,
                            env={"PCC_ACCESS_HOST": "pcc.example.com"})
        self.assertEqual(entry_line(out),
                         "Web 入口 : http://pcc.example.com:8788（公网可达）")

    def test_entry_never_shows_wildcard(self):
        for bind, allow in (("0.0.0.0", 1), ("::", 1), ("127.0.0.1", 0), ("10.0.0.7", 0)):
            with self.subTest(bind=bind):
                out = self._summary(bind, allow_public=allow,
                                    env={"PCC_PUBLIC_IP": "203.0.113.9"})
                line = entry_line(out)
                self.assertNotIn("0.0.0.0", line)
                self.assertNotIn("://::", line)


class TestEntryHelpers(unittest.TestCase):
    """探测链：显式 > 公网探测 > 网卡地址；PCC_NO_NET_PROBE=1 时不出网。"""

    def test_public_ip_ipv4_validation(self):
        """显式 PCC_PUBLIC_IP 按用户说的算（只挡非法/回环）；探测值必须是真的 IPv4。"""
        p = run_sh(INSTALL_SH, r'''
for v in 203.0.113.9 "" "not-an-ip" "127.0.0.1" "10.0.0.5"; do
  PCC_PUBLIC_IP_PROBED=0
  printf '%s -> [%s]\n' "${v:-<empty>}" "$(PCC_PUBLIC_IP="$v" detect_public_ipv4)"
done''')
        self.assertEqual(p.returncode, 0, p.stderr)
        lines = [ln for ln in p.stdout.splitlines() if " -> " in ln]
        got = dict(ln.split(" -> ", 1) for ln in lines)
        self.assertEqual(got["203.0.113.9"], "[203.0.113.9]")
        self.assertEqual(got["<empty>"], "[]")
        self.assertEqual(got["not-an-ip"], "[]", "非法 IPv4 必须丢弃")
        self.assertEqual(got["127.0.0.1"], "[]", "回环地址不能当入口")
        # 显式覆盖按用户说的算（内网机器 + 端口映射是常见做法）
        self.assertEqual(got["10.0.0.5"], "[10.0.0.5]")

    def test_route_probe_private_address_is_dropped(self):
        """`ip route get` 拿到私有地址时不能当公网地址（NAT 内网机的 src 是 10.x）。"""
        stub = (
            'is_ipv4() { [[ "${1:-}" =~ ^([0-9]{1,3}\\.){3}[0-9]{1,3}$ ]]; }\n'
            'ip() { printf "1.1.1.1 via 10.0.0.1 dev eth0 src 10.0.0.5 uid 0\\n"; }\n'
            'curl() { return 1; }\n'
        )
        p = run_sh(INSTALL_SH, stub + 'PCC_NO_NET_PROBE=0\ndetect_public_ipv4')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(p.stdout.strip(), "", "私有 src 不能当作公网入口地址")

    def test_entry_host_for_loopback_returns_loopback(self):
        p = run_sh(INSTALL_SH, r'entry_host_for 127.0.0.1 loopback')
        self.assertEqual(p.stdout.strip(), "127.0.0.1")

    def test_listen_scope_desc(self):
        p = run_sh(INSTALL_SH, r'''
for pair in "0.0.0.0 public" ":: public" "127.0.0.1 loopback" "10.0.0.7 lan" "203.0.113.9 public"; do
  set -- $pair
  printf '%s=%s\n' "$1" "$(listen_scope_desc "$1" "$2")"
done''')
        got = dict(ln.split("=", 1) for ln in p.stdout.strip().splitlines())
        self.assertEqual(got["0.0.0.0"], "所有网卡")
        self.assertEqual(got["::"], "所有网卡")
        self.assertEqual(got["127.0.0.1"], "仅本机回环")
        self.assertEqual(got["10.0.0.7"], "局域网可访问")
        self.assertEqual(got["203.0.113.9"], "公网可达")

    def test_no_net_probe_switches(self):
        """PCC_NO_NET_PROBE=1 时不做联网/路由探测（离线与单测都靠它）。"""
        p = run_sh(INSTALL_SH, r'''
PCC_NO_NET_PROBE=1
detect_public_ipv4
printf 'done\n' ''', env={"PCC_NO_NET_PROBE": "1"})
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("done", p.stdout)


class TestThreePlacesAgree(unittest.TestCase):
    """安装摘要 / 「进入我的面板」必须逐字一致；status 走同一段实现。"""

    def _install_tree(self) -> str:
        root = tempfile.mkdtemp(prefix="pcc-entry-")
        etc = os.path.join(root, "etc/proxy-control-center")
        os.makedirs(etc, exist_ok=True)
        os.makedirs(os.path.join(root, "etc/systemd/system"), exist_ok=True)
        os.makedirs(os.path.join(root, "opt/proxy-control-center"), exist_ok=True)
        open(os.path.join(root, "etc/systemd/system/pcc-server.service"), "w").close()
        with open(os.path.join(etc, "server.env"), "w", encoding="utf-8") as fh:
            fh.write(ENV_BODY % {"role": "server", "bind": "0.0.0.0",
                                 "scope": "public", "port": 8788})
        with open(os.path.join(root, "opt/proxy-control-center/BUILD_INFO"), "w") as fh:
            fh.write("version=0.2.0\nrole=server\n")
        return root

    def test_summary_and_report_print_identical_entry(self):
        root = self._install_tree()
        common = {"PCC_DETECT_ROOT": root, "PCC_PUBLIC_IP": "203.0.113.9"}

        summary = run_sh(INSTALL_SH, SETUP + '''
ALLOW_PUBLIC=1
finalize_bind 0.0.0.0
print_summary
''', env=common)
        self.assertEqual(summary.returncode, 0, summary.stderr)

        report = run_sh(INSTALL_SH, 'panel_access_report server\n', env=common)
        self.assertEqual(report.returncode, 0, report.stderr)

        self.assertEqual(entry_line(summary.stdout), entry_line(report.stdout))
        self.assertEqual(listen_line(summary.stdout), listen_line(report.stdout))
        self.assertIn("http://203.0.113.9:8788", summary.stdout)

    def test_proxyctl_prints_same_entry(self):
        """proxyctl 有一份同款实现：同一份 env 必须打出同一行。"""
        root = self._install_tree()
        common = {"PCC_DETECT_ROOT": root, "PCC_PUBLIC_IP": "203.0.113.9"}

        report = run_sh(INSTALL_SH, 'panel_access_report server\n', env=common)
        ctl = run_sh(PROXYCTL, 'panel_access_report server\n', env=common)

        self.assertEqual(report.returncode, 0, report.stderr)
        self.assertEqual(ctl.returncode, 0, ctl.stderr)
        self.assertEqual(entry_line(report.stdout), entry_line(ctl.stdout))
        self.assertEqual(listen_line(report.stdout), listen_line(ctl.stdout))

    def test_status_uses_the_same_block(self):
        """status 是第三处输出：必须走 print_entry_block（不另写一套文案）。"""
        with open(INSTALL_SH, encoding="utf-8") as fh:
            sh = fh.read()
        start = sh.index("status_all() {")
        end = sh.index("diag_all() {", start)
        body = sh[start:end]
        self.assertIn("print_entry_block", body)
        self.assertNotIn("用 0.0.0.0", body)


class TestPanelUrlUsesEntry(unittest.TestCase):
    """panel_url / write_env 里的对外地址同样不能用 0.0.0.0。"""

    def test_panel_url_wildcard_uses_detected_ip(self):
        tmp = tempfile.mkdtemp(prefix="pcc-url-")
        envf = os.path.join(tmp, "server.env")
        with open(envf, "w", encoding="utf-8") as fh:
            fh.write(ENV_BODY % {"role": "server", "bind": "0.0.0.0",
                                 "scope": "public", "port": 8788})
        p = run_sh(INSTALL_SH, f'panel_url {shlex.quote(envf)}',
                   env={"PCC_PUBLIC_IP": "203.0.113.9"})
        self.assertEqual(p.stdout.strip(), "http://203.0.113.9:8788")

    def test_write_env_records_entry_not_wildcard(self):
        tmp = tempfile.mkdtemp(prefix="pcc-env-")
        envf = os.path.join(tmp, "server.env")
        snippet = (SETUP + f'\nENVFILE={shlex.quote(envf)}\nROLE=server\n'
                   'ETC=/etc/proxy-control-center\nDATA=/var/lib/proxy-control-center\n'
                   'ROOT=/opt/proxy-control-center\n'
                   f'BIND=0.0.0.0; BIND_SCOPE=public\nwrite_env\ncat "$ENVFILE"\n')
        p = run_sh(INSTALL_SH, snippet, env={"PCC_PUBLIC_IP": "203.0.113.9"})
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("PCC_PUBLIC_BASE_URL=http://203.0.113.9:8788", p.stdout)
        self.assertNotIn("PCC_PUBLIC_BASE_URL=http://0.0.0.0", p.stdout)
        self.assertIn("PCC_BIND=0.0.0.0", p.stdout, "监听地址本身仍然如实记录")


if __name__ == "__main__":
    unittest.main()
