"""HY2 **客户端角色**检测：三选二判定 + 兼容健康（只看得到服务端目录时仍报未安装）。

用户报告的现象（客户端角色）：`hysteria-client.service` active、客户端目录在、
`socks5 127.0.0.1:26542 / http 127.0.0.1:26543` 在监听，但 `GET /api/cores` 里
`hysteria2.installed = false` —— 于是「安装缺失」把它当缺的、工作区入口也不给。

根因（旧实现，`readers.py`）：
    d = _isdir(*HY2_CLIENT_DIRS); current = _exists(d/current.yaml)
    rep.installed = bool(current)          # ← 只看一个配置文件
    if not d: return rep                   # ← 目录不在就直接返回，连单元都不看

现在的口径：**目录 / systemd 单元 / 配置 三条事实满足两条即视为已安装**，并且把
`version`（内核版本）、`listen`（socks5/http 端口）、`unit`、`enabled` 一并读出来。

三条 fixture（真实布局照抄 CC 上的落点）：
  * 已装     → 目录 + current.yaml + unit 都在        → installed=True
  * 未装     → 什么都没有                              → installed=False
  * 只有服务端 → `/root/catmi/hy2` 在、客户端目录不在 → installed=False（不误判）

因为 `readers` 里的路径是**绝对路径**，测试用 monkeypatch 把它们指到临时目录，
systemd 的三个探测函数也一并替换（这台机器可能根本没有 systemd）。
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc import readers  # noqa: E402

#: 客户端 `current.yaml` 的真实形状（hysteria2 客户端配置：server/auth + socks5/http）
CURRENT_YAML = """\
server: hy.example.com:443
auth: hunter2
tls:
  sni: hy.example.com
socks5:
  listen: 127.0.0.1:26542
http:
  listen: 127.0.0.1:26543
tcpForwarding: []
udpForwarding: []
"""


class _Hy2ClientFixture(unittest.TestCase):
    """把 `readers` 的绝对路径 / systemd 探测替换成临时世界，用例结束原样还原。"""

    def setUp(self):
        tmp = tempfile.mkdtemp(prefix="pcc-hy2-client-")
        self.addCleanup(_rmtree, tmp)
        self.tmp = tmp
        self.client_dir = os.path.join(tmp, "hy2_client")
        self.server_dir = os.path.join(tmp, "hy2")
        os.makedirs(self.server_dir)

        self._saved = (
            readers.HY2_CLIENT_DIRS, readers.HY2_DIRS, readers.systemd_exists,
            readers.systemd_state, readers.systemd_enabled, readers._hy2_binary,
            readers.run,
        )
        self.addCleanup(self._restore)

        readers.HY2_CLIENT_DIRS = [self.client_dir]
        readers.HY2_DIRS = [self.server_dir]
        # 默认"没有单元、没有 systemd、没有二进制"；子类按需打开
        self.units: set[str] = set()
        self.states: dict[str, str] = {}
        self.enabled: dict[str, bool | None] = {}
        readers.systemd_exists = lambda unit: unit in self.units
        readers.systemd_state = lambda unit: self.states.get(unit, "inactive")
        readers.systemd_enabled = lambda unit: self.enabled.get(unit)
        readers._hy2_binary = lambda extra_dir="": ""
        readers.run = lambda argv, timeout=6: (127, "")

    def _restore(self):
        (readers.HY2_CLIENT_DIRS, readers.HY2_DIRS, readers.systemd_exists,
         readers.systemd_state, readers.systemd_enabled, readers._hy2_binary,
         readers.run) = self._saved

    # ---------------------------------------------------------------- helpers
    def make_client_dir(self, with_config=True):
        os.makedirs(self.client_dir, exist_ok=True)
        if with_config:
            with open(os.path.join(self.client_dir, "current.yaml"), "w",
                      encoding="utf-8") as fh:
                fh.write(CURRENT_YAML)
        os.makedirs(os.path.join(self.client_dir, "nodes"), exist_ok=True)
        return self.client_dir

    def add_unit(self, state="active", enabled=True):
        self.units.add(readers.HY2_CLIENT_UNIT)
        self.states[readers.HY2_CLIENT_UNIT] = state
        self.enabled[readers.HY2_CLIENT_UNIT] = enabled

    def probe(self):
        return readers.probe_hysteria2("client")


class Hy2ClientInstalledTests(_Hy2ClientFixture):
    """已装：目录 + current.yaml + hysteria-client.service 都在（CC 的真实现状）。"""

    def setUp(self):
        super().setUp()
        self.make_client_dir()
        self.add_unit(state="active", enabled=True)

    def test_installed_is_true(self):
        rep = self.probe()
        self.assertTrue(rep.installed,
                        "目录 + 配置 + 单元三条都成立，必须判定为已安装（用户报告的 bug）")

    def test_version_listen_unit_enabled_are_read(self):
        # hysteria 二进制回一个真实形状的版本行
        readers._hy2_binary = lambda extra_dir="": "/usr/local/bin/hysteria"
        readers.run = lambda argv, timeout=6: (0, "Version:\tv2.6.3\n")
        rep = self.probe()
        self.assertEqual(rep.engine_version, "v2.6.3")
        self.assertEqual(rep.unit, "hysteria-client.service")
        self.assertEqual(rep.service_name, "hysteria-client.service")
        self.assertEqual(rep.service_status, "active")
        self.assertIs(rep.enabled, True)
        # 局域网接入端口 —— 从 current.yaml 的 socks5/listen 与 http/listen 读出来
        self.assertEqual(rep.listen_ports.get("socks5"), "127.0.0.1:26542")
        self.assertEqual(rep.listen_ports.get("http"), "127.0.0.1:26543")
        self.assertEqual(rep.listen, "socks5=127.0.0.1:26542;http=127.0.0.1:26543")

    def test_to_dict_exposes_the_four_fields(self):
        readers._hy2_binary = lambda extra_dir="": "/usr/local/bin/hysteria"
        readers.run = lambda argv, timeout=6: (0, "Version:\tv2.6.3\n")
        d = self.probe().to_dict()
        self.assertTrue(d["installed"])
        self.assertEqual(d["engine_version"], "v2.6.3")
        self.assertEqual(d["unit"], "hysteria-client.service")
        self.assertIs(d["enabled"], True)
        self.assertEqual(d["listen"], "socks5=127.0.0.1:26542;http=127.0.0.1:26543")
        self.assertEqual(d["listen_ports"]["socks5"], "127.0.0.1:26542")

    def test_nodes_dir_entries_are_listed(self):
        with open(os.path.join(self.client_dir, "nodes", "hk.yaml"), "w",
                  encoding="utf-8") as fh:
            fh.write("server: a:1\n")
        rep = self.probe()
        keys = [n["node_key"] for n in rep.nodes]
        self.assertIn("hk", keys)
        self.assertIn("current", keys)

    def test_config_missing_but_dir_and_unit_is_still_installed(self):
        """三选二：目录 + 单元成立即可（配置坏了/还没导入节点不算"没装"）。"""
        os.unlink(os.path.join(self.client_dir, "current.yaml"))
        rep = self.probe()
        self.assertTrue(rep.installed)
        self.assertEqual(rep.listen, "")
        self.assertIn("没有找到 current.yaml", rep.note)

    def test_binary_inside_client_dir_is_preferred(self):
        """客户端目录自带的 hysteria 二进制也要认（CC 上是随目录一起下发的）。

        口径：`_hy2_binary(客户端目录)` 先看目录里的 `hysteria`，再退回
        `/usr/local/bin/hysteria` / PATH。这里用一个"只有这个绝对路径才回版本号"
        的假 `run`，从而证明探测**确实用了客户端目录里的那个二进制**。
        """
        bin_path = os.path.join(self.client_dir, "hysteria")
        with open(bin_path, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/sh\necho 'Version: v2.6.0'\n")
        os.chmod(bin_path, 0o755)
        readers._hy2_binary = _real_binary_lookup

        def fake_run(argv, timeout=6):
            if argv and argv[0] == bin_path and "version" in argv:
                return (0, "Version:\tv2.6.0\n")
            return (127, "")

        readers.run = fake_run
        self.assertEqual(readers._hy2_binary(self.client_dir), bin_path)
        rep = self.probe()
        self.assertEqual(rep.engine_version, "v2.6.0")


class Hy2ClientNotInstalledTests(_Hy2ClientFixture):
    """未装：目录、配置、单元都没有 → 必须是未安装（不能因为"探测不到"就报已装）。"""

    def test_not_installed(self):
        rep = self.probe()
        self.assertFalse(rep.installed)
        self.assertEqual(rep.listen, "")
        self.assertEqual(rep.unit, "")


class Hy2ServerOnlyCompatibilityTests(_Hy2ClientFixture):
    """兼容健康：服务端目录在、客户端目录不在 → 仍然显示未安装。

    这是最容易被"修过头"的地方：为了让客户端检测更宽松，很容易把
    `/root/catmi/hy2`（服务端）也当成客户端证据。这里钉住不行。
    """

    def test_server_dir_alone_does_not_mean_client_installed(self):
        self.assertTrue(os.path.isdir(self.server_dir))
        self.assertFalse(os.path.isdir(self.client_dir))
        rep = self.probe()
        self.assertFalse(rep.installed, "只有服务端目录时绝不能报客户端已安装")

    def test_server_dir_with_server_unit_still_not_client(self):
        self.units.add("hysteria-server.service")
        self.states["hysteria-server.service"] = "active"
        rep = self.probe()
        self.assertFalse(rep.installed)


class Hy2ClientListenParserTests(unittest.TestCase):
    """`_hy2_client_listen()`：只认顶层 `socks5:` / `http:` 块里的 `listen:`。"""

    def _parse(self, text):
        fd, path = tempfile.mkstemp()
        with os.fdopen(fd, "w") as fh:
            fh.write(text)
        self.addCleanup(os.unlink, path)
        return readers._hy2_client_listen(path)

    def test_two_blocks(self):
        compact, ports = self._parse(CURRENT_YAML)
        self.assertEqual(ports, {"socks5": "127.0.0.1:26542", "http": "127.0.0.1:26543"})
        self.assertEqual(compact, "socks5=127.0.0.1:26542;http=127.0.0.1:26543")

    def test_unrelated_listen_is_ignored(self):
        # `tls:` / `bandwidth:` 下面同名的 listen 不该被当成代理端口
        compact, ports = self._parse("tls:\n  listen: 0.0.0.0:9\nsocks5:\n  listen: 127.0.0.1:1080\n")
        self.assertEqual(ports, {"socks5": "127.0.0.1:1080"})

    def test_empty_file(self):
        self.assertEqual(self._parse(""), ("", {}))

    def test_comments_are_skipped(self):
        compact, ports = self._parse("# socks5:\n#   listen: 1.1.1.1:1\nhttp:\n  listen: :8080\n")
        self.assertEqual(ports, {"http": ":8080"})


class Hy2SystemdEnabledTests(unittest.TestCase):
    """`systemd_enabled()` 的三态：启用 / 未启用 / 判不了（不要压成 bool）。"""

    def _with_output(self, code, out):
        saved = readers.run
        readers.run = lambda argv, timeout=4: (code, out)
        self.addCleanup(setattr, readers, "run", saved)

    def test_enabled(self):
        self._with_output(0, "enabled\n")
        self.assertIs(readers.systemd_enabled("hysteria-client.service"), True)

    def test_enabled_runtime(self):
        self._with_output(0, "enabled-runtime\n")
        self.assertIs(readers.systemd_enabled("hysteria-client.service"), True)

    def test_disabled(self):
        self._with_output(1, "disabled\n")
        self.assertIs(readers.systemd_enabled("hysteria-client.service"), False)

    def test_not_found(self):
        self._with_output(1, "not-found\n")
        self.assertIs(readers.systemd_enabled("hysteria-client.service"), False)

    def test_no_systemd_is_none(self):
        self._with_output(1, "System has not been booted with systemd as init system (PID 1). "
                             "Can't operate.\nFailed to connect to bus: Host is down\n")
        self.assertIsNone(readers.systemd_enabled("hysteria-client.service"))

    def test_empty_unit_is_none(self):
        self.assertIsNone(readers.systemd_enabled(""))


class DetectAllEnabledTests(unittest.TestCase):
    """`detect_all()` 统一补「开机自启」：各 probe 只登记 unit 名。"""

    def test_enabled_is_filled_from_service_name(self):
        saved = (readers.PROBES, readers.systemd_exists, readers.systemd_state,
                 readers.systemd_enabled)
        self.addCleanup(lambda: (setattr(readers, "PROBES", saved[0]),
                                 setattr(readers, "systemd_exists", saved[1]),
                                 setattr(readers, "systemd_state", saved[2]),
                                 setattr(readers, "systemd_enabled", saved[3])))

        def fake_probe():
            rep = readers.CoreReport("xray", "client", installed=True,
                                     service_name="xray-client.service",
                                     service_status="active")
            return rep

        readers.PROBES = {("xray", "client"): fake_probe}
        readers.systemd_enabled = lambda unit: unit == "xray-client.service"
        data = readers.detect_all(only_role="client")
        row = data["cores"][0]
        self.assertIs(row["enabled"], True,
                      "detect_all 必须把 service_name 对应的 is-enabled 补进结果")
        self.assertEqual(row["unit"], "xray-client.service")


class ShortVersionTests(unittest.TestCase):
    """`short_version()`：卡片「内核版本」只显示版本号本体（与前端同口径）。"""

    CASES = {
        "v2.12.3": "v2.12.3",
        "1.19.34": "1.19.34",
        "1.14.7": "1.14.7",
        # CC 上 xray 的真实输出（长串里带版本号 + 提交哈希）
        "Xray 26.3.27 (Xray, Penetrates Everything.) d2758a0 (go1.26.1 linux/arm64)": "26.3.27",
        "Version:	v2.6.3": "v2.6.3",
        "": "",
        "not-a-version": "not-a-version",
    }

    def test_cases(self):
        for raw, want in self.CASES.items():
            self.assertEqual(readers.short_version(raw), want, f"输入 {raw!r}")

    def test_none_is_safe(self):
        self.assertEqual(readers.short_version(None), "")


def _real_binary_lookup(extra_dir=""):
    """测试里要验"客户端目录自带的二进制优先"，所以这里用真实实现。"""
    for cand in (os.path.join(extra_dir, "hysteria") if extra_dir else "",
                 "/usr/local/bin/hysteria", "/usr/bin/hysteria"):
        if cand and os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return ""


def _rmtree(path: str) -> None:
    import shutil
    shutil.rmtree(path, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
