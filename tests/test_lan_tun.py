"""「局域网入口」必须按 inbound 类型**分成三类**，其中 TUN 不是入口。

用户原话：

    "客户端 Sing-box 的局域网分发，它其实有两个链接，我记得还有一个，后面有一个
     TUN 的东西。"

实机核实（CC，只读，2026-12）：sing-box 客户端真正在听的是
``mixed 0.0.0.0:2080``（`conf/00-mixed.json`）+ ``clash_api 0.0.0.0:19090``
（`conf/01-clash.json`，控制口）；配置文件里**没有** ``type: tun`` 的 inbound。
用户记的那条 TUN 是 LAN 配置分发服务（``sb-client-sub.service``，0.0.0.0:9293）
的第二条链接 ``/sub/<token>/tun``：返回的配置里带 ``TUN_INBOUND``
（``type: tun`` / ``address: 172.19.0.1/30`` / ``auto_route: true`` /
``strict_route: true`` / ``mtu: 9000``）。

所以这里钉死四件事：

  1. **三分类**：mixed/socks/http → ``proxy``（局域网代理入口）；
     ``tun`` → ``tun``（虚拟网卡，没有端口）；redirect/tproxy/dns/dokodemo-door
     → ``control``（不是入口）。未知类型算 control（不猜）。
  2. **TUN 不给 URL**：``tun.entries[*].copyable`` 全为 False，``tun.copy_urls``
     恒为空，``lan_urls`` 里永远不会出现 TUN 的端口（它本来就没有端口）。
  3. **两个入口并存**：同一台机器代理口 + TUN 都要出现，且**分开**（前者给 URL，
     后者只给"它是什么/影响什么"）。
  4. **配置分发两条链接**：``/sub/<token>``（无入站）与 ``/sub/<token>/tun``
     （带 tun 入站）都要能从单元/token/脚本只读解析出来，TUN 那条不给复制。
"""
from __future__ import annotations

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

MIXED = {"inbounds": [{"type": "mixed", "tag": "mixed-in",
                       "listen": "0.0.0.0", "listen_port": 2080}]}
TUN = {"inbounds": [{"type": "tun", "tag": "tun-in",
                     "address": ["172.19.0.1/30"], "mtu": 9000,
                     "auto_route": True, "strict_route": True}]}
REDIRECT = {"inbounds": [{"type": "redirect", "tag": "redir-in",
                          "listen": "0.0.0.0", "listen_port": 12345}]}
DNS = {"inbounds": [{"type": "dns", "tag": "dns-in",
                     "listen": "0.0.0.0", "listen_port": 1053}]}

SUB_SERVER = '''
TUN_INBOUND = {
    "type": "tun",
    "tag": "tun-in",
    "address": ["172.19.0.1/30", "fdfe:dcba:9876::1/126"],
    "mtu": 9000,
    "auto_route": True,
    "strict_route": True,
}
'''
SUB_UNIT = (
    "[Service]\n"
    "ExecStart=/usr/bin/env python3 /opt/sb-client/share-state/sub_server.py "
    "--port 9293 --token-file /opt/sb-client/share-state/sub-token "
    "--config-dir /opt/sb-client/conf\n"
)


class _Base(unittest.TestCase):
    LAN_IP = "192.0.2.178"

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-lantun-")
        self._old = {k: os.environ.get(k) for k in ENV_KEYS}
        os.environ["PCC_LAN_IP"] = self.LAN_IP
        os.environ["PCC_UNIT_DIR"] = os.path.join(self.tmp, "systemd")
        os.makedirs(os.environ["PCC_UNIT_DIR"], exist_ok=True)
        self._patchers = [
            mock.patch.object(lan, "_has_binary", return_value=False),
            mock.patch.object(lan, "tcp_probe", return_value=True),
        ]
        for p in self._patchers:
            p.start()

    def tearDown(self):
        for p in reversed(self._patchers):
            p.stop()
        for k, v in self._old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    # ---- 造目录/文件
    def write(self, rel: str, content: str) -> str:
        path = os.path.join(self.tmp, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(content)
        return path

    def singbox(self, files: dict) -> str:
        d = os.path.join(self.tmp, "sb")
        for rel, content in files.items():
            self.write(os.path.join("sb", rel), content)
        os.makedirs(d, exist_ok=True)
        os.environ["PCC_KERNEL_SING_BOX_DIR"] = d
        os.environ["PCC_SINGBOX_CONF_DIR"] = os.path.join(d, "conf")
        return d

    def distribution(self, tun_variant: bool = True, port: int = 9293) -> None:
        """布一个 sb-client-sub.service + token + 分发脚本（CC 的实机形状）。"""
        unit = os.path.join(os.environ["PCC_UNIT_DIR"], "sb-client-sub.service")
        with open(unit, "w", encoding="utf-8") as fh:
            fh.write(SUB_UNIT.replace("9293", str(port)))
        self.write("sb/share-state/sub-token", "7b1e59807dbc26301f02dcdeaaebcd1d")
        self.write("sb/share-state/sub_server.py",
                   SUB_SERVER if tun_variant else
                   'SUB_PATH = "/sub/"\n')


# ---------------------------------------------------------------- 1) 三分类
class ClassifyTests(_Base):
    def test_proxy_types(self):
        for typ in ("mixed", "socks", "socks5", "http", "MIXED", " HTTP "):
            self.assertEqual(lan.classify_inbound(typ), "proxy", typ)

    def test_tun_is_its_own_kind(self):
        self.assertEqual(lan.classify_inbound("tun"), "tun")
        # sing-box 只写 "tun"；个别客户端写 "tun-in"，同样不是端口
        self.assertEqual(lan.classify_inbound("TUN-IN"), "tun")

    def test_redirect_tproxy_dns_are_control(self):
        for typ in ("redirect", "tproxy", "dns", "dokodemo-door", "metrics",
                    "api", "clash", "direct", "unknown-thing", ""):
            self.assertEqual(lan.classify_inbound(typ), "control", typ)


# ---------------------------------------------------------------- 2) TUN 不给 URL
class TunTests(_Base):
    def test_tun_only_has_no_lan_url_and_no_copy(self):
        """只有 TUN 的内核：lan_urls 必须为空，TUN 记录自带 copyable=False。"""
        self.singbox({"conf/00-tun.json": json.dumps(TUN)})
        e = lan.entry("sing-box")
        self.assertTrue(e["has_tun"])
        self.assertEqual(e["lan_urls"], [])
        self.assertEqual(e["loopback_urls"], [])
        self.assertFalse(e["lan_open"])
        self.assertEqual(e["tun"]["present"], True)
        self.assertEqual(e["tun"]["copy_urls"], [])
        self.assertEqual(e["tun"]["label"], "TUN 模式（透明代理，作用于本机路由）")
        for row in e["tun"]["entries"]:
            self.assertFalse(row["copyable"], row)
            self.assertEqual(row["copy_url"], "")
            self.assertEqual(row["kind"], "tun")
        self.assertTrue(e["tun"]["what"])
        self.assertTrue(e["tun"]["affects"])
        # 没有代理口时要明说"局域网设备拿不到可填地址"
        self.assertIn("只有 TUN", " ".join(e["notes"]))

    def test_tun_fields_carry_real_values(self):
        self.singbox({"conf/00-tun.json": json.dumps(TUN)})
        row = lan.entry("sing-box")["tun"]["entries"][0]
        self.assertEqual(row["tag"], "tun-in")
        self.assertEqual(row["address"], ["172.19.0.1/30"])
        self.assertEqual(row["auto_route"], True)
        self.assertEqual(row["strict_route"], True)
        self.assertEqual(row["mtu"], 9000)
        self.assertIn("00-tun.json", row["source"])

    def test_tun_never_lands_in_proxy_inbounds(self):
        self.singbox({"conf/00-tun.json": json.dumps(TUN)})
        e = lan.entry("sing-box")
        self.assertEqual(e["inbounds"], [])
        self.assertEqual(e["proxy_inbounds"], [])

    def test_mihomo_tun_section_is_tun_not_entry(self):
        self.write("mihomo/conf/config.yaml",
                   "mixed-port: 7890\nallow-lan: true\nbind-address: '*'\n"
                   "tun:\n  enable: true\n  stack: system\n  auto-route: true\n")
        os.environ["PCC_KERNEL_MIHOMO_DIR"] = os.path.join(self.tmp, "mihomo")
        e = lan.entry("mihomo")
        # 代理口照旧
        self.assertIn("socks5://192.0.2.178:7890", e["lan_urls"])
        # TUN 段是虚拟网卡：出现在 tun 里，不进 inbounds
        self.assertTrue(e["has_tun"])
        self.assertEqual([r["kind"] for r in e["tun"]["entries"]], ["tun"])
        self.assertIn("tun", e["tun"]["entries"][0]["source"])
        self.assertNotIn(0, [i["bind_port"] for i in e["inbounds"]])
        self.assertEqual(e["tun"]["copy_urls"], [])


# ---------------------------------------------------------------- 3) 控制口
class ControlTests(_Base):
    def test_redirect_and_dns_are_control_not_entry(self):
        self.singbox({
            "conf/00-redirect.json": json.dumps(REDIRECT),
            "conf/01-dns.json": json.dumps(DNS),
        })
        e = lan.entry("sing-box")
        self.assertEqual(e["inbounds"], [])
        self.assertEqual(e["lan_urls"], [])
        kinds = {c["type"] for c in e["control_entries"]}
        self.assertEqual(kinds, {"redirect", "dns"})
        for c in e["control_entries"]:
            self.assertFalse(c["copyable"])
            self.assertEqual(c["kind"], "control")
        self.assertEqual(e["entries_by_kind"]["control"], 2)
        self.assertIn("非代理口", " ".join(e["notes"]))

    def test_live_listener_on_control_port_is_still_excluded(self):
        """ss 上真在听也必须排除：redirect/dns 端口不是给局域网设备填的。"""
        self.singbox({"conf/00-redirect.json": json.dumps(REDIRECT)})
        with mock.patch.object(lan.readers, "listeners_for_kernel", return_value=[
            {"host": "0.0.0.0", "port": 12345, "process": "sing-box", "pid": 9,
             "wildcard": True, "local": "0.0.0.0:12345", "exe": "", "cmdline": "",
             "cgroup": "sb-client.service", "owner": "cgroup:sb-client.service"},
        ]):
            e = lan.entry("sing-box")
        self.assertEqual(e["lan_urls"], [])
        self.assertEqual([i["bind_port"] for i in e["inbounds"]], [])


# ---------------------------------------------------------------- 4) 两个入口并存
class BothTests(_Base):
    def test_proxy_and_tun_coexist_and_are_separate(self):
        self.singbox({
            "conf/00-mixed.json": json.dumps(MIXED),
            "conf/09-tun.json": json.dumps(TUN),
        })
        e = lan.entry("sing-box")
        self.assertTrue(e["lan_open"])
        self.assertTrue(e["has_tun"])
        self.assertEqual(e["lan_urls"], ["http://192.0.2.178:2080",
                                         "socks5://192.0.2.178:2080"])
        self.assertEqual([i["scheme"] for i in e["inbounds"]], ["mixed"])
        self.assertEqual(e["entries_by_kind"], {"proxy": 1, "tun": 1, "control": 0})
        # 两类互不污染：TUN 没有 URL，代理口不是虚拟网卡
        self.assertEqual(e["tun"]["copy_urls"], [])
        self.assertTrue(all(r["copyable"] is False for r in e["tun"]["entries"]))
        for row in e["inbounds"]:
            self.assertIn(row["scheme"], ("mixed", "socks5", "http"))
            self.assertNotIn("kind", row)  # 代理口不带 TUN 的 kind 字段
        for url in e["lan_urls"]:
            self.assertNotIn("tun", url)


# ---------------------------------------------------------------- 5) 配置分发两条链接
class DistributionTests(_Base):
    def test_two_links_are_both_reported(self):
        """CC 实机形状：/sub/<token> 与 /sub/<token>/tun 两条链接都要出现。"""
        self.singbox({"conf/00-mixed.json": json.dumps(MIXED)})
        self.distribution()
        e = lan.entry("sing-box")
        dists = e["lan_distributions"]
        self.assertEqual(len(dists), 1)
        d = dists[0]
        self.assertEqual(d["unit"], "sb-client-sub.service")
        self.assertEqual(d["port"], 9293)
        self.assertEqual(d["path"], "/sub/<token>")
        self.assertEqual(d["tun_path"], "/sub/<token>/tun")
        self.assertTrue(d["tun_variant"])
        self.assertEqual(d["tun_inbound"]["tag"], "tun-in")
        self.assertTrue(d["proxy_url_masked"].endswith("/sub/7b1e…cd1d"))
        self.assertTrue(d["tun_url_masked"].endswith("/sub/7b1e…cd1d/tun"))
        # 两条链接都不能当成"代理端口"
        self.assertNotIn("9293", " ".join(e["lan_urls"]))
        # TUN 变体进 tun 视图，且不给复制
        origins = [r["origin"] for r in e["tun"]["entries"]]
        self.assertIn("distribution", origins)
        for row in e["tun"]["entries"]:
            self.assertFalse(row["copyable"])
        self.assertEqual(e["tun"]["copy_urls"], [])

    def test_distribution_without_tun_variant(self):
        self.singbox({"conf/00-mixed.json": json.dumps(MIXED)})
        self.distribution(tun_variant=False)
        e = lan.entry("sing-box")
        self.assertEqual(len(e["lan_distributions"]), 1)
        self.assertFalse(e["lan_distributions"][0]["tun_variant"])
        self.assertIsNone(e["lan_distributions"][0]["tun_inbound"])
        self.assertFalse(e["has_tun"])

    def test_no_distribution_service_no_links(self):
        self.singbox({"conf/00-mixed.json": json.dumps(MIXED)})
        e = lan.entry("sing-box")
        self.assertEqual(e["lan_distributions"], [])

    def test_only_singbox_has_distribution(self):
        self.write("mihomo/conf/config.yaml",
                   "mixed-port: 7890\nallow-lan: true\n")
        os.environ["PCC_KERNEL_MIHOMO_DIR"] = os.path.join(self.tmp, "mihomo")
        self.assertEqual(lan.entry("mihomo")["lan_distributions"], [])

    def test_tun_template_is_parsed_not_executed(self):
        """分发脚本里的 TUN_INBOUND 用 ast 读字面量：读不到就不显示地址（不编）。"""
        self.assertIsNone(lan._sub_tun_inbound("import os\nTUN_INBOUND = os.environ\n"))
        self.assertIsNone(lan._sub_tun_inbound("def broken(:\n"))
        got = lan._sub_tun_inbound(SUB_SERVER)
        self.assertEqual(got["address"], ["172.19.0.1/30", "fdfe:dcba:9876::1/126"])


# ---------------------------------------------------------------- 6) 契约/只读
class ContractTests(_Base):
    def test_entry_exposes_the_three_kinds(self):
        self.singbox({"conf/00-mixed.json": json.dumps(MIXED)})
        e = lan.entry("sing-box")
        for key in ("proxy_inbounds", "tun", "has_tun", "control_entries",
                    "lan_distributions", "entries_by_kind"):
            self.assertIn(key, e, key)
        self.assertTrue(set(e["tun"]) >= {"present", "label", "what", "affects",
                                          "copy_urls", "entries", "note"})
        self.assertEqual(e["entries_by_kind"],
                         {"proxy": len(e["inbounds"]),
                          "tun": len(e["tun"]["entries"]),
                          "control": len(e["control_entries"])})

    def test_read_only(self):
        """解析这些新字段**不写**任何配置文件。"""
        import hashlib

        def sha(p):
            with open(p, "rb") as fh:
                return hashlib.sha256(fh.read()).hexdigest()

        self.singbox({"conf/00-mixed.json": json.dumps(MIXED),
                      "conf/09-tun.json": json.dumps(TUN)})
        self.distribution()
        paths = [os.path.join(os.environ["PCC_KERNEL_SING_BOX_DIR"], "conf", f)
                 for f in ("00-mixed.json", "09-tun.json")]
        paths.append(os.path.join(os.environ["PCC_KERNEL_SING_BOX_DIR"],
                                  "share-state", "sub_server.py"))
        before = {p: sha(p) for p in paths}
        lan.entry("sing-box")
        self.assertEqual({p: sha(p) for p in paths}, before)


# ---------------------------------------------------------------- 7) 页面结构
class LanUiStructureTests(unittest.TestCase):
    """局域网卡片必须**分两栏**画：代理入口（可复制）与 TUN（没有 URL）。"""

    @classmethod
    def setUpClass(cls):
        cls.src = open(os.path.join(ROOT, "web", "src", "pages", "Egress.tsx"),
                       encoding="utf-8").read()

    def test_two_sections_named(self):
        self.assertIn("局域网代理入口", self.src)
        self.assertIn("TUN / 透明代理", self.src)

    def test_tun_section_has_no_copy_button(self):
        """TUN 段落里不能有 CopyButton（它不是端口，复制出去也没地方填）。"""
        i = self.src.find("TUN / 透明代理")
        self.assertGreater(i, 0)
        seg = self.src[i:i + 2600]
        self.assertNotIn("<CopyButton", seg)

    def test_types_cover_tun(self):
        for needle in ("tun:", "lan_distributions", "control_entries"):
            self.assertIn(needle, self.src, needle)


if __name__ == "__main__":
    unittest.main()
