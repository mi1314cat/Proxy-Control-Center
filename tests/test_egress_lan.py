"""HY2（以及其他内核）的「局域网接入」卡片契约。

要钉住的四件事：

  1. **读数只读**：`lan.entry()` 只读内核配置，不发任何写操作 —— 测试用文件哈希断言
     配置一个字节都没变（HY2 的 current.yaml 在内核"PCC 不得直改"清单里）。
  2. **口径按内核语义**：hysteria2 的 `socks5.listen`、mihomo 的 `allow-lan`+`bind-address`、
     sing-box/xray 的 `inbound.listen`；**省略 listen = 监听 0.0.0.0**（不是"仅本机"）。
  3. **LAN URL 是真的**：`socks5://<LAN IP>:<port>` 用局域网地址反连一次，通了才 `lan_reachable`。
  4. **缺能力就说缺**：内核没有 `client.lan` 时返回 `needs_kernel_support=true` + 建议命令，
     不假装成功，也不偷偷改 yaml。未来内核补上这个键时，PCC 会真的调它（测试验证调用参数）。
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc import lan  # noqa: E402

ENV_KEYS = ("PCC_LAN_IP", "PCC_UNIT_DIR", "PCC_SINGBOX_CONF_DIR",
            "PCC_XRAY_CONF_DIR", "PCC_KERNEL_HYSTERIA2_DIR", "PCC_KERNEL_MIHOMO_DIR",
            "PCC_KERNEL_SING_BOX_DIR", "PCC_KERNEL_XRAY_DIR")


def _sha(path: str) -> str:
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


class _Base(unittest.TestCase):
    LAN_IP = "192.0.2.178"

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-lan-")
        self._old = {k: os.environ.get(k) for k in ENV_KEYS}
        os.environ["PCC_LAN_IP"] = self.LAN_IP
        os.environ["PCC_UNIT_DIR"] = os.path.join(self.tmp, "systemd")
        os.makedirs(os.environ["PCC_UNIT_DIR"], exist_ok=True)
        self._patchers = [
            # 本机装了 xray 二进制会让"没装客户端"的断言失真，统一钉成"没有二进制"
            mock.patch.object(lan, "_has_binary", return_value=False),
            mock.patch.object(lan, "tcp_probe", side_effect=self._fake_probe),
        ]
        for p in self._patchers:
            p.start()

    def _fake_probe(self, host, port, timeout=1.5):
        return host == self.LAN_IP

    def tearDown(self):
        for p in reversed(self._patchers):
            p.stop()
        for k, v in self._old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    # ---- 造内核目录
    def kernel_dir(self, kernel: str, files: dict) -> str:
        key = f"PCC_KERNEL_{kernel.upper().replace('-', '_')}_DIR"
        d = os.path.join(self.tmp, kernel)
        for rel, content in files.items():
            path = os.path.join(d, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(content)
        os.makedirs(d, exist_ok=True)
        os.environ[key] = d
        return d


# ---------------------------------------------------------------- 1) LAN IP
class LocalIpTests(_Base):
    def test_env_override_wins(self):
        self.assertEqual(lan.local_ips(), [self.LAN_IP])

    def test_detected_ips_are_private_only(self):
        os.environ.pop("PCC_LAN_IP", None)
        ips = lan.local_ips()
        for ip in ips:
            self.assertTrue(lan._is_private(ip), ip)
        self.assertNotIn("127.0.0.1", ips)
        self.assertNotIn("0.0.0.0", ips)

    def test_public_ip_is_not_lan(self):
        self.assertFalse(lan._is_private("8.8.8.8"))
        self.assertFalse(lan._is_private("127.0.0.1"))


# ---------------------------------------------------------------- 2) HY2
HY2_LOOPBACK = "server: example.com:443\nsocks5:\n  listen: 127.0.0.1:26542\n"
HY2_WILDCARD = ("server: example.com:443\n"
                "socks5:\n  listen: 0.0.0.0:26542\n"
                "http:\n  listen: 0.0.0.0:26543\n")


class Hysteria2Tests(_Base):
    def test_loopback_only_is_reported_as_not_lan(self):
        d = self.kernel_dir("hysteria2", {"current.yaml": HY2_LOOPBACK})
        before = _sha(os.path.join(d, "current.yaml"))
        e = lan.entry("hysteria2")
        self.assertTrue(e["installed"])
        self.assertEqual(e["inbounds"][0]["scope"], "loopback")
        self.assertEqual(e["inbounds"][0]["bind_port"], 26542)
        self.assertFalse(e["lan_open"])
        self.assertEqual(e["lan_urls"], [])
        self.assertEqual(e["loopback_urls"], ["socks5://127.0.0.1:26542"])
        # 配置一个字节都没动
        self.assertEqual(_sha(os.path.join(d, "current.yaml")), before)

    def test_wildcard_gives_real_lan_urls(self):
        self.kernel_dir("hysteria2", {"current.yaml": HY2_WILDCARD})
        e = lan.entry("hysteria2")
        self.assertTrue(e["lan_open"])
        self.assertIn("socks5://192.0.2.178:26542", e["lan_urls"])
        self.assertIn("http://192.0.2.178:26543", e["lan_urls"])
        self.assertTrue(all(e["lan_reachable"].values()))
        self.assertTrue(e["action"]["already_open"])

    def test_unreachable_lan_url_is_marked(self):
        """端口写的是 0.0.0.0 但服务没起：URL 照给，但 reachable=false（不撒谎）。"""
        self.kernel_dir("hysteria2", {"current.yaml": HY2_WILDCARD})
        with mock.patch.object(lan, "tcp_probe", return_value=False):
            e = lan.entry("hysteria2")
        self.assertTrue(e["lan_open"])
        self.assertFalse(any(e["lan_reachable"].values()))

    def test_not_installed(self):
        # 本机可能有 /etc/hysteria 之类的开发残留，这里强制"任何目录都没找到"
        with mock.patch.object(lan.egress, "kernel_dir", return_value=""):
            e = lan.entry("hysteria2")
        self.assertFalse(e["installed"])
        self.assertTrue(e["notes"])
        self.assertIn("没有找到", " ".join(e["notes"]))

    def test_action_says_what_kernel_is_missing(self):
        """内核**没有** client.lan 时的口径：明说"不支持 + 请先更新 kctl"，并给手工兜底命令。

        PCC 2.1 起 HY2 真的能开（内核补了 client.lan），所以这里只剩"内核太旧"这一种缺能力，
        文案必须诚实（用户要的是"看得懂为什么不行 + 怎么修"，不是免责声明）。
        """
        self.kernel_dir("hysteria2", {"current.yaml": HY2_LOOPBACK})
        with mock.patch.object(lan.kernelcli, "capabilities", return_value=None):
            e = lan.entry("hysteria2")
        act = e["action"]
        self.assertFalse(act["supported_by_kernel"])
        self.assertTrue(act["needs_kernel_support"])
        self.assertEqual(act["capability"], "client.lan")
        self.assertIn("不支持", act["reason"])
        self.assertIn("更新 kctl", act["reason"])
        self.assertGreaterEqual(len(act["suggested_commands"]), 3)
        self.assertTrue(any("hy2-panel-b.sh client" in c for c in act["suggested_commands"]))
        self.assertTrue(any("hysteria-client.service" in c for c in act["suggested_commands"]))
        self.assertTrue(act["kernel_side_todo"])

    def test_action_is_available_when_kernel_declares_the_capability(self):
        """内核声明 client.lan 之后，action 必须变成"可执行"，命令里带本机局域网 IP。"""
        self.kernel_dir("hysteria2", {"current.yaml": HY2_LOOPBACK})
        caps = {"commands": {"client.lan": {"supported": True, "since": 14,
                                            "options": ["--listen", "--proto", "--allow-lan"]}}}
        with mock.patch.object(lan.kernelcli, "capabilities", return_value=caps):
            e = lan.entry("hysteria2")
        act = e["action"]
        self.assertTrue(act["available"])
        self.assertTrue(act["supported_by_kernel"])
        self.assertFalse(act["needs_kernel_support"])
        self.assertEqual(act["listen_target"], "192.0.2.178:26542")
        self.assertIn("client lan --listen 192.0.2.178:26542", act["kctl_command"])
        self.assertTrue(any("127.0.0.1:26542" in c for c in act["suggested_commands"]),
                        "必须给出怎么改回仅本机")

    def test_card_contract_keys(self):
        self.kernel_dir("hysteria2", {"current.yaml": HY2_WILDCARD})
        e = lan.entry("hysteria2")
        for key in ("kernel", "label", "installed", "installed_evidence", "config",
                    "service", "inbounds", "lan_open", "lan_urls", "lan_reachable",
                    "loopback_urls", "lan_ips", "action", "notes", "warning"):
            self.assertIn(key, e, key)
        self.assertIn("局域网设备", e["warning"])
        self.assertIn("公网", e["warning"])

    def test_http_only_hy2(self):
        self.kernel_dir("hysteria2", {"current.yaml": "http:\n  listen: 0.0.0.0:8443\n"})
        e = lan.entry("hysteria2")
        self.assertEqual([i["scheme"] for i in e["inbounds"]], ["http"])
        self.assertEqual(e["lan_urls"], ["http://192.0.2.178:8443"])

    def test_config_without_inbound_says_so(self):
        self.kernel_dir("hysteria2", {"current.yaml": "server: example.com:443\n"})
        e = lan.entry("hysteria2")
        self.assertIn("没有 socks5", " ".join(e["notes"]))
        self.assertFalse(e["lan_open"])


# ---------------------------------------------------------------- 3) 其他内核
class MihomoTests(_Base):
    def test_allow_lan_true_bind_wildcard(self):
        self.kernel_dir("mihomo", {"conf/config.yaml": (
            "mixed-port: 7890\nallow-lan: true\nbind-address: '*'\n")})
        e = lan.entry("mihomo")
        self.assertTrue(e["lan_open"])
        self.assertIn("http://192.0.2.178:7890", e["lan_urls"])
        self.assertIn("socks5://192.0.2.178:7890", e["lan_urls"])

    def test_allow_lan_false_is_loopback(self):
        self.kernel_dir("mihomo", {"conf/config.yaml": (
            "mixed-port: 7890\nallow-lan: false\nbind-address: '*'\n")})
        e = lan.entry("mihomo")
        self.assertEqual(e["inbounds"][0]["scope"], "loopback")
        self.assertFalse(e["lan_open"])

    def test_missing_allow_lan_defaults_to_loopback(self):
        self.kernel_dir("mihomo", {"conf/config.yaml": "mixed-port: 7890\n"})
        e = lan.entry("mihomo")
        self.assertEqual(e["inbounds"][0]["scope"], "loopback")
        self.assertIn("allow-lan", " ".join(e["notes"]))


class SingBoxTests(_Base):
    def test_wildcard_listen(self):
        d = self.kernel_dir("sing-box", {"conf/00-mixed.json": json.dumps(
            {"inbounds": [{"type": "mixed", "listen": "0.0.0.0", "listen_port": 2080}]})})
        os.environ["PCC_SINGBOX_CONF_DIR"] = os.path.join(d, "conf")
        e = lan.entry("sing-box")
        self.assertTrue(e["lan_open"])
        self.assertIn("socks5://192.0.2.178:2080", e["lan_urls"])

    def test_omitted_listen_means_all_interfaces(self):
        d = self.kernel_dir("sing-box", {"conf/00-mixed.json": json.dumps(
            {"inbounds": [{"type": "mixed", "listen_port": 2080}]})})
        os.environ["PCC_SINGBOX_CONF_DIR"] = os.path.join(d, "conf")
        e = lan.entry("sing-box")
        self.assertEqual(e["inbounds"][0]["scope"], "wildcard")
        self.assertIn("0.0.0.0", e["inbounds"][0]["note"])

    def test_loopback_listen(self):
        d = self.kernel_dir("sing-box", {"conf/00-mixed.json": json.dumps(
            {"inbounds": [{"type": "mixed", "listen": "127.0.0.1", "listen_port": 2080}]})})
        os.environ["PCC_SINGBOX_CONF_DIR"] = os.path.join(d, "conf")
        e = lan.entry("sing-box")
        self.assertFalse(e["lan_open"])


class XrayTests(_Base):
    def test_omitted_listen_is_wildcard_and_explicit_loopback_is_not(self):
        d = self.kernel_dir("xray", {"conf/in.json": json.dumps({"inbounds": [
            {"protocol": "socks", "port": 1080},
            {"protocol": "http", "listen": "127.0.0.1", "port": 10808},
        ]})})
        os.environ["PCC_XRAY_CONF_DIR"] = os.path.join(d, "conf")
        e = lan.entry("xray")
        scopes = {i["bind_port"]: i["scope"] for i in e["inbounds"]}
        self.assertEqual(scopes[1080], "wildcard")
        self.assertEqual(scopes[10808], "loopback")
        self.assertEqual(e["lan_urls"], ["socks5://192.0.2.178:1080"])


# ---------------------------------------------------------------- 4) 开放动作
class OpenToLanTests(_Base):
    def test_without_kernel_capability_refuses_honestly(self):
        d = self.kernel_dir("hysteria2", {"current.yaml": HY2_LOOPBACK})
        before = _sha(os.path.join(d, "current.yaml"))
        with mock.patch.object(lan.kernelcli, "capabilities", return_value=None), \
             mock.patch.object(lan.kernelcli, "call") as called:
            res = lan.open_to_lan("hysteria2")
        self.assertFalse(res["ok"])
        self.assertTrue(res["unsupported"])
        self.assertTrue(res["needs_kernel_support"])
        self.assertEqual(res["capability"], "client.lan")
        self.assertTrue(res["suggested_commands"])
        called.assert_not_called()
        # "开放"这个动作**没有**写内核配置
        self.assertEqual(_sha(os.path.join(d, "current.yaml")), before)

    def test_uninstalled_client_still_tells_you_what_to_run(self):
        with mock.patch.object(lan.kernelcli, "capabilities", return_value=None):
            res = lan.open_to_lan("hysteria2")
        self.assertTrue(res["needs_kernel_support"])
        self.assertTrue(any("hy2-panel-b.sh client" in c for c in res["suggested_commands"]))
        self.assertIn("不支持", res["reason"])
        self.assertIn("更新 kctl", res["reason"])

    def test_when_kernel_gains_capability_pcc_calls_it(self):
        """内核有 client.lan：PCC 真的调用它（**新契约**：--listen + --proto，不是旧占位 `on`）。"""
        self.kernel_dir("hysteria2", {"current.yaml": HY2_LOOPBACK})
        caps = {"commands": {"client.lan": {"supported": True, "options": ["--listen"]}}}
        payload = {"ok": True, "code": "OK", "message": "已写入并确认生效",
                   "listen": {"socks5": "192.0.2.178:26542",
                              "http": "192.0.2.178:26543"},
                   "lan_urls": ["http://192.0.2.178:26543",
                                "socks5://192.0.2.178:26542"],
                   "changed": True, "restarted": True}
        with mock.patch.object(lan.kernelcli, "capabilities", return_value=caps), \
             mock.patch.object(lan.kernelcli, "call",
                               return_value={"ok": True, "data": payload,
                                             "_duration_ms": 7}) as called:
            res = lan.open_to_lan("hysteria2")
        self.assertTrue(res["ok"])
        called.assert_called_once_with(
            "hysteria2", "client", "lan", "--listen", "192.0.2.178:26542",
            "--proto", "both", timeout=180.0)

    def test_already_open_short_circuits(self):
        """已经监听局域网地址 → 不发任何写命令（只可能为"显示能力"读一次 capabilities）。"""
        self.kernel_dir("hysteria2", {"current.yaml": HY2_WILDCARD})
        with mock.patch.object(lan.kernelcli, "call") as called:
            res = lan.open_to_lan("hysteria2")
        self.assertTrue(res["ok"])
        self.assertTrue(res["already_open"])
        called.assert_not_called()

    def test_unknown_kernel_rejected(self):
        with self.assertRaises(ValueError):
            lan.open_to_lan("v2ray")


# ---------------------------------------------------------------- 5) 汇总视图
class ViewTests(_Base):
    def test_view_covers_four_kernels(self):
        self.kernel_dir("hysteria2", {"current.yaml": HY2_LOOPBACK})
        v = lan.view()
        self.assertEqual(v["lan_ips"], [self.LAN_IP])
        self.assertEqual([e["kernel"] for e in v["entries"]], ["mihomo", "sing-box",
                                                               "xray", "hysteria2"])
        self.assertIsNotNone(v["hysteria2"])
        gaps = {g["kernel"]: g for g in v["kernel_side_gaps"]}
        self.assertEqual(set(gaps), {"mihomo", "sing-box", "xray", "hysteria2"})
        self.assertTrue(all(g["capability"] == "client.lan" for g in gaps.values()))


# ---------------------------------------------------------------- 6) 页面结构
class EgressPageStructureTests(unittest.TestCase):
    """页面必须把三块都放进来（用户明确要求"整合在代理出口页"）。"""

    @classmethod
    def setUpClass(cls):
        cls.src = open(os.path.join(ROOT, "web", "src", "pages", "Egress.tsx"),
                       encoding="utf-8").read()

    def test_three_sections_exist(self):
        for needle in ("系统出网", "局域网接入", "真连测试"):
            self.assertIn(needle, self.src, needle)

    def test_safety_switch_and_rescue_channel(self):
        for needle in ("consent", "proxyctl egress off", "回滚"):
            self.assertIn(needle, self.src, needle)

    def test_lan_url_and_public_warning(self):
        self.assertIn("socks5://", self.src)
        self.assertIn("公网不要暴露", self.src)

    def test_hy2_specific_guidance(self):
        """缺能力时必须能看见"内核侧补什么" + 建议命令（命令来自后端，页面负责渲染）。"""
        self.assertIn("内核侧补", self.src)
        self.assertIn("suggested_commands", self.src)
        self.assertIn("needs_kernel_support", self.src)
        self.assertIn("capability", self.src)


if __name__ == "__main__":
    unittest.main()
