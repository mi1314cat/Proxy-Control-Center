"""任务 2 + 3：菜单状态感知、全数字交互、真实访问方式文案。

全部是脚本级测试：要么真跑一次菜单（只到菜单、输入 0 退出），要么 source 后
单独调函数（子流程用 stub 替换，不会真的安装/更新/卸载）。

覆盖：
1. 未安装 / 已安装两种菜单的**完整文本**（编号、状态行、条目顺序）。
2. 「更新/卸载」不再问角色（stubbed，断言"没有哪个角色提示"）。
3. 数字选择校验（非法输入重问、超次数放弃）。
4. 状态行真实：版本 / 地址 / 运行中 / 内核个数都来自文件与 systemctl。
5. 「进入我的面板」三种绑定三套文案（仅回环 / 局域网 / 公网）。
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INSTALL_SH = os.path.join(ROOT, "install.sh")
PROXYCTL = os.path.join(ROOT, "proxyctl")

ENV_BODY = ("PCC_ROLE=%(role)s\n"
            "PCC_BIND=%(bind)s\n"
            "PCC_BIND_SCOPE=%(scope)s\n"
            "PCC_PORT=%(port)s\n"
            "PCC_BASE_PATH=\n"
            "PCC_TLS_CERT=\n")


def _read(path: str) -> str:
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def _norm_items(out: str) -> list[str]:
    """只挑出菜单行（状态行 + 编号项），去掉 banner/空行，便于整段比对。"""
    keep = []
    for line in out.splitlines():
        s = line.strip()
        if not s:
            continue
        if s.startswith("本机状态") or re.match(r"^\[\d+\]", s):
            keep.append(s)
    return keep


class Base(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="pcc-menu-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.bin = os.path.join(self.root, "fakebin")
        os.makedirs(self.bin, exist_ok=True)
        self.shim_systemctl("active")

    # ---- 造事实 ----
    def shim_systemctl(self, state: str) -> None:
        f = os.path.join(self.bin, "systemctl")
        with open(f, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/sh\nprintf '%s\\n' " + json.dumps(state) + "\n")
        os.chmod(f, 0o755)

    def installed(self, role="server", *, version="0.2.0", bind="127.0.0.1",
                  scope="loopback", port=8788, unit=True, kernels=None):
        etc = "proxy-control-center" if role == "server" else "proxy-control-center-client"
        base = "proxy-control-center" if role == "server" else "proxy-control-center-client"
        opt = os.path.join(self.root, "opt", base)
        os.makedirs(opt, exist_ok=True)
        with open(os.path.join(opt, "BUILD_INFO"), "w", encoding="utf-8") as fh:
            fh.write("version=%s\nrole=%s\n" % (version, role))
        edir = os.path.join(self.root, "etc", etc)
        os.makedirs(edir, exist_ok=True)
        with open(os.path.join(edir, ("server.env" if role == "server" else "client.env")),
                  "w", encoding="utf-8") as fh:
            fh.write(ENV_BODY % {"role": role, "bind": bind, "scope": scope, "port": port})
        if unit:
            udir = os.path.join(self.root, "etc/systemd/system")
            os.makedirs(udir, exist_ok=True)
            open(os.path.join(udir, "pcc-%s.service" % role), "w").close()
        # 内核登记表：install_dir 存在才算"已装"
        from_manifests = os.path.join(opt, "manifests", "projects")
        os.makedirs(from_manifests, exist_ok=True)
        for i, pid in enumerate(kernels or []):
            idir = os.path.join(self.root, "kernels", pid)
            os.makedirs(idir, exist_ok=True)
            self._manifest(from_manifests, pid, "K-" + pid, idir)
        # 再登记一个"没装"的内核，确认只数真实存在目录
        self._manifest(from_manifests, "absent", "Absent", os.path.join(self.root, "kernels", "absent"))

    def _manifest(self, d, pid, name, idir):
        data = {"manifest_version": 1,
                "project": {"id": pid, "name": name,
                            "roles": {"server": {"supported": True, "install_dir": idir},
                                      "client": {"supported": True, "install_dir": idir}}}}
        with open(os.path.join(d, pid + ".json"), "w", encoding="utf-8") as fh:
            json.dump(data, fh)

    def env(self, **extra):
        # PCC_NO_NET_PROBE=1：不联网探测公网 IP（测试不出网、输出可重复；
        # 需要"探测到公网 IP"的场景在用例里显式给 PCC_PUBLIC_IP）
        e = {**os.environ, "NO_COLOR": "1", "PCC_DETECT_ROOT": self.root,
             "PCC_NO_NET_PROBE": "1",
             "PATH": self.bin + os.pathsep + os.environ.get("PATH", "")}
        e.pop("PCC_CTL_ROLE", None)
        e.pop("PCC_ACCESS_HOST", None)
        e.update(extra)
        return e

    def run_menu(self, stdin="0\n", script=INSTALL_SH, snippet=None, timeout=60):
        if snippet is None:
            return subprocess.run(["bash", script], input=stdin, capture_output=True,
                                  text=True, env=self.env(), timeout=timeout)
        code = "set -uo pipefail\nsource %s\n%s" % (shlex.quote(script), snippet)
        return subprocess.run(["bash", "-c", code], input=stdin, capture_output=True,
                              text=True, env=self.env(), timeout=timeout)

    def run_fn(self, snippet, stdin="", script=INSTALL_SH, env=None):
        code = "set -uo pipefail\nsource %s\n%s" % (shlex.quote(script), snippet)
        return subprocess.run(["bash", "-c", code], input=stdin, capture_output=True,
                              text=True, env=self.env(**(env or {})), timeout=30)


class TestAbsentMenu(Base):
    """未安装：4 项 + 0 退出，第一项才是安装。"""

    def test_full_menu_text(self):
        p = self.run_menu()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(_norm_items(p.stdout), [
            "本机状态：未安装 PCC",
            "[1] 安装服务端（Server）—— 管理端",
            "[2] 安装客户端（Client）—— 被管理端",
            "[3] 系统诊断",
            "[4] 系统状态",
            "[0] 退出",
        ])

    def test_prompt_is_numeric_range(self):
        p = self.run_menu()
        self.assertIn("请选择 [0-4]:", p.stdout + p.stderr)

    def test_stale_config_hint(self):
        # 卸载保留数据后：BUILD_INFO 还在、单元没了 → 菜单要如实说"残留配置"
        self.installed("server", unit=False)
        p = self.run_menu()
        self.assertIn("未安装 PCC", p.stdout)
        self.assertIn("残留配置", p.stdout)
        self.assertIn("服务端（Server）", p.stdout)


class TestInstalledMenu(Base):
    """已安装：状态行在前，第一项就是「进入我的面板」。"""

    def test_full_menu_text(self):
        self.installed("server", kernels=["xray", "mihomo"])
        p = self.run_menu()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(_norm_items(p.stdout), [
            "本机状态：服务端（Server）· v0.2.0 · http://127.0.0.1:8788 · 运行中 · 内核 2 个",
            "[1] 进入我的面板",
            "[2] 更新 PCC",
            "[3] 管理内核（2 个已装）",
            "[4] 账户与密码",
            "[5] Web 端口管理",
            "[6] 运行日志",
            "[7] 系统诊断",
            "[8] 卸载",
            "[9] 角色设置（自动检测 → 服务端（Server））",
            "[0] 退出",
        ])
        self.assertIn("请选择 [0-9]:", p.stdout + p.stderr)

    def test_client_role_state_line(self):
        self.installed("client", bind="127.0.0.1", port=8789)
        p = self.run_menu()
        self.assertIn("本机状态：客户端（Client）· v0.2.0 · http://127.0.0.1:8789 · 运行中",
                      p.stdout)

    def test_zero_kernels_points_to_web(self):
        self.installed("server", kernels=[])
        p = self.run_menu()
        self.assertIn("内核 0 个", p.stdout)
        self.assertIn("管理内核（0 个已装 —— 去 Web 部署）", p.stdout)

    def test_stopped_unit_is_reported(self):
        self.installed("server")
        self.shim_systemctl("inactive")
        p = self.run_menu()
        self.assertIn("未运行", p.stdout)

    def test_invalid_choice_then_valid(self):
        self.installed("server")
        # 99 超范围 → 警告；再输 1 → 进入面板；回车返回；0 退出
        p = self.run_menu(stdin="99\n1\n\n0\n")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("无效选择：99", p.stdout)
        self.assertIn("Web 入口 : http://127.0.0.1:8788", p.stdout)


class TestNoRoleQuestionInSubflows(Base):
    """更新 / 卸载：直接使用检测值，标题行写明正在操作的角色。"""

    def test_update_uses_detected_role_without_asking(self):
        self.installed("server")
        p = self.run_menu(stdin="2\n\n0\n", snippet=(
            'update_role() { printf "STUB-UPDATE role=%s\\n" "$ROLE"; }\nmenu\n'))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("STUB-UPDATE role=server", p.stdout)
        for needle in ("更新哪个角色", "[server/client]", "1/2"):
            self.assertNotIn(needle, p.stdout)

    def test_uninstall_uses_detected_role_without_asking(self):
        self.installed("server")
        p = self.run_menu(stdin="8\n0\n", snippet=(
            'uninstall_role() { printf "STUB-UNINSTALL role=%s\\n" "$ROLE"; }\nmenu\n'))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("STUB-UNINSTALL role=server", p.stdout)
        self.assertNotIn("卸载哪个角色", p.stdout)

    def test_proxyctl_update_delegates_without_role(self):
        self.installed("server")
        p = self.run_menu(stdin="2\n\n0\n", script=PROXYCTL, snippet=(
            'run_installer() { printf "STUB-INSTALLER %s\\n" "$*"; }\nmenu\n'))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("STUB-INSTALLER --mode update", p.stdout)
        self.assertNotIn("--role", p.stdout)
        self.assertNotIn("哪个角色", p.stdout)

    def test_proxyctl_uninstall_choice_is_numeric(self):
        self.installed("server")
        p = self.run_menu(stdin="10\n1\n0\n", script=PROXYCTL, snippet=(
            'uninstall_self() { printf "STUB-UNINSTALL %s\\n" "${*:-keep-data}"; }\nmenu\n'))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("正在操作：服务端（Server）", p.stdout)
        self.assertIn("STUB-UNINSTALL", p.stdout)

    def test_port_submenu_offers_numbers(self):
        self.installed("server")
        p = self.run_menu(stdin="5\n1\n0\n", snippet=(
            'run_ctl() { printf "STUB-CTL %s\\n" "$*"; }\nmenu\n'))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("正在操作：服务端（Server）", p.stdout)
        self.assertIn("[2] 修改端口（手输新端口）", p.stdout)
        self.assertIn("STUB-CTL port show", p.stdout)


class TestNumericSelection(Base):
    """数字选择校验（read_choice）。"""

    def test_invalid_inputs_reprompt(self):
        p = self.run_fn('read_choice 2\nprintf "CHOICE=%s\\n" "$CHOICE"\n', stdin="abc\n9\n1\n")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(p.stdout.count("无效选择"), 2)
        self.assertIn("CHOICE=1", p.stdout)

    def test_gives_up_after_three_tries(self):
        p = self.run_fn('read_choice 2 || printf "GAVE-UP\\n"\n', stdin="a\nb\nc\n")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("GAVE-UP", p.stdout)
        self.assertEqual(p.stdout.count("无效选择"), 3)

    def test_zero_is_always_allowed(self):
        p = self.run_fn('read_choice 9\nprintf "CHOICE=%s\\n" "$CHOICE"\n', stdin="0\n")
        self.assertIn("CHOICE=0", p.stdout)

    def test_prompt_shows_max(self):
        p = self.run_fn('read_choice 7\n', stdin="0\n")
        self.assertIn("请选择 [0-7]:", p.stdout + p.stderr)


class TestConflictMenu(Base):
    """冲突：不猜，数字选一次后进入"已安装"菜单。"""

    def test_conflict_menu_text(self):
        self.installed("server")
        self.installed("client", unit=False)
        p = self.run_menu()
        self.assertIn("本机状态：检测到角色冲突", p.stdout)
        self.assertIn("证据", p.stdout)
        self.assertIn("[1] 按服务端（Server）继续", p.stdout)
        self.assertIn("[2] 按客户端（Client）继续", p.stdout)
        self.assertIn("请选择 [0-2]:", p.stdout + p.stderr)

    def test_conflict_choice_enters_installed_menu(self):
        self.installed("server")
        self.installed("client", unit=False)
        p = self.run_menu(stdin="2\n0\n")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("本次会话按 客户端（Client）", p.stdout)
        self.assertIn("[1] 进入我的面板", p.stdout)


class TestRoleSettingsMenu(Base):
    """显式覆盖：菜单里的「角色设置」。"""

    def test_switch_role_and_clear(self):
        self.installed("server")
        p = self.run_menu(stdin="9\n2\n0\n", snippet="menu\n")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("手动指定 → 客户端（Client）", p.stdout)
        self.assertIn("本机状态：客户端（Client）", p.stdout)

    def test_clear_override_returns_to_detection(self):
        self.installed("server")
        p = self.run_menu(stdin="0\n", snippet=(
            'set_role_override client >/dev/null\nclear_role_override\n'
            'printf "OVERRIDE=%s\\n" "${ROLE_OVERRIDE:-none}"\nmenu\n'))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("OVERRIDE=none", p.stdout)


ACCESS_RESULT = r'''panel_access_report "${1:-server}"'''


class TestAccessReport(Base):
    """任务 3：三种绑定三套真实可用的访问方式。"""

    def _report(self, role="server", **kw):
        self.installed(role, **kw)
        p = self.run_fn(ACCESS_RESULT + "\n", script=INSTALL_SH)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout

    def test_loopback_gives_ssh_tunnel_and_localhost(self):
        out = self._report(bind="127.0.0.1", scope="loopback")
        self.assertIn("http://127.0.0.1:8788", out)
        self.assertIn("ssh -N -L 8788:127.0.0.1:8788 root@", out)
        self.assertIn("仅本机", out)

    def test_lan_gives_lan_ip(self):
        out = self._report(bind="192.0.2.10", scope="lan")
        self.assertIn("http://192.0.2.10:8788", out)
        self.assertIn("局域网", out)
        self.assertNotIn("ssh -N -L", out)

    def test_public_gives_public_hint_and_tls_reminder(self):
        """通配绑定：入口必须是具体地址（0.0.0.0 只出现在"监听地址"行）。"""
        out = self._report(bind="0.0.0.0", scope="public")
        self.assertIn("监听地址 : 0.0.0.0:8788（所有网卡）", out)
        self.assertNotIn("http://0.0.0.0:8788", out)
        self.assertIn("（公网可达）", out)
        # 测试里关掉了联网探测 → 必须明说"未能确定公网地址"
        self.assertIn("未能确定公网地址", out)
        self.assertIn("公网", out)
        self.assertIn("TLS", out)
        self.assertIn("反代", out)

    def test_public_entry_uses_detected_ip(self):
        self.installed("server", bind="0.0.0.0", scope="public")
        p = self.run_fn(ACCESS_RESULT + "\n", script=INSTALL_SH,
                        env={"PCC_PUBLIC_IP": "203.0.113.9"})
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("Web 入口 : http://203.0.113.9:8788", p.stdout)

    def test_scope_from_env_wins(self):
        out = self._report(bind="192.0.2.10", scope="public")
        self.assertIn("公网地址", out)
        self.assertIn("http://192.0.2.10:8788", out)

    def test_access_host_override(self):
        out = self._report(bind="127.0.0.1", scope="loopback")
        p = self.run_fn(ACCESS_RESULT + "\n", script=INSTALL_SH,
                        env={"PCC_ACCESS_HOST": "pcc.example.com"})
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("root@pcc.example.com", p.stdout)

    def test_missing_env_file_is_reported(self):
        p = self.run_fn(ACCESS_RESULT + "\n", script=INSTALL_SH)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("配置缺失", p.stdout + p.stderr)

    def test_ssh_line_uses_actual_port(self):
        out = self._report(bind="127.0.0.1", scope="loopback", port=9911)
        self.assertIn("ssh -N -L 9911:127.0.0.1:9911 root@", out)

    def test_panel_report_from_menu_item_1(self):
        self.installed("server")
        p = self.run_menu(stdin="1\n\n0\n")
        self.assertIn("ssh -N -L 8788:127.0.0.1:8788 root@", p.stdout)
        self.assertIn("运行状态 : 运行中", p.stdout)


class TestProxyctlMenus(Base):
    """proxyctl 的菜单同样是状态感知 + 全数字。"""

    def test_absent_menu(self):
        p = self.run_menu(script=PROXYCTL)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(_norm_items(p.stdout), [
            "本机状态：未安装 PCC",
            "[1] 安装服务端（Server）—— 管理端",
            "[2] 安装客户端（Client）—— 被管理端",
            "[3] 系统诊断",
            "[4] 系统状态",
            "[0] 退出",
        ])

    def test_installed_menu(self):
        self.installed("server", kernels=["xray"])
        p = self.run_menu(script=PROXYCTL)
        self.assertEqual(p.returncode, 0, p.stderr)
        items = _norm_items(p.stdout)
        self.assertEqual(items[0],
                         "本机状态：服务端（Server）· v0.2.0 · http://127.0.0.1:8788 · 运行中 · 内核 1 个")
        self.assertEqual(items[1], "[1] 进入我的面板")
        self.assertIn("[11] 角色设置", items[-2])
        self.assertEqual(items[-1], "[0] 退出")
        self.assertIn("请选择 [0-11]:", p.stdout + p.stderr)

    def test_proxyctl_web_shows_access(self):
        self.installed("server")
        p = subprocess.run(["bash", PROXYCTL, "web"], capture_output=True, text=True,
                           timeout=30, env=self.env())
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("ssh -N -L 8788:127.0.0.1:8788 root@", p.stdout)


if __name__ == "__main__":
    unittest.main()
