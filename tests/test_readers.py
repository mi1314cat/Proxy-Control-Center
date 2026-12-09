"""Reader/parser tests using synthetic fixtures.

These parsers decide what the UI reports, so they are tested against the exact
shapes the original projects write (sample taken from the live deployment).
"""
import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc import readers  # noqa: E402


class MihomoListenerParserTests(unittest.TestCase):
    SAMPLE = """\
mixed-port: 7890
listeners:
- name: 🇺🇸 M-AnyTLS01-TLS
  type: anytls
  listen: 0.0.0.0
  port: 29382
  users:
    u: p
- name: M-Hysteria201-TLS
  type: hysteria2
  port: 29380
  certificate: /x.crt
- name: M-VLESS01-REALITY
  type: vless
  port: 29369
  network: tcp
dns:
  enable: true
"""

    def test_extracts_all_listeners(self):
        items = readers._yaml_listeners(self.SAMPLE)
        self.assertEqual(len(items), 3)
        names = [i.get("name") for i in items]
        self.assertIn("M-Hysteria201-TLS", names)
        self.assertIn("M-VLESS01-REALITY", names)

    def test_stops_at_next_toplevel_key(self):
        items = readers._yaml_listeners(self.SAMPLE)
        self.assertNotIn("dns", [i.get("name") for i in items])

    def test_protocol_mapping(self):
        self.assertEqual(readers._mihomo_protocol_from_type("anytls")[0], "anytls")
        self.assertEqual(readers._mihomo_protocol_from_type("hysteria2")[0], "hysteria2")
        self.assertEqual(readers._mihomo_protocol_from_type("ss")[0], "shadowsocks")
        self.assertEqual(readers._mihomo_protocol_from_type("vless")[2], "reality")

    def test_empty_input(self):
        self.assertEqual(readers._yaml_listeners(""), [])


class HysteriaListenParserTests(unittest.TestCase):
    def _write(self, text):
        fd, path = tempfile.mkstemp()
        with os.fdopen(fd, "w") as fh:
            fh.write(text)
        self.addCleanup(os.unlink, path)
        return path

    def test_port_style(self):
        p = self._write("listen: :443\n")
        self.assertEqual(readers._hy2_listen(p), ("0.0.0.0", 443))

    def test_hostport_style(self):
        p = self._write("listen: 0.0.0.0:8443\n")
        self.assertEqual(readers._hy2_listen(p), ("0.0.0.0", 8443))

    def test_separate_port_key(self):
        p = self._write("listen: 0.0.0.0\nport: 1234\n")
        self.assertEqual(readers._hy2_listen(p), ("0.0.0.0", 1234))

    def test_ipv6_listen(self):
        p = self._write("listen: \"[::]:443\"\n")
        host, port = readers._hy2_listen(p)
        self.assertEqual(port, 443)


class EnvFileParserTests(unittest.TestCase):
    def test_quoted_values(self):
        fd, path = tempfile.mkstemp()
        with os.fdopen(fd, "w") as fh:
            fh.write('A="x y"\nB=plain\n# comment\nC=\'q\'\n')
        self.addCleanup(os.unlink, path)
        env = readers._env_file(path)
        self.assertEqual(env["A"], "x y")
        self.assertEqual(env["B"], "plain")
        self.assertEqual(env["C"], "q")
        self.assertNotIn("# comment", env)


class SystemdStateTests(unittest.TestCase):
    def test_missing_unit_is_safe(self):
        # must never raise, and must not be confused with a running service
        state = readers.systemd_state("pcc-definitely-not-a-unit.service")
        self.assertIn(state, ("inactive", "failed", "n/a", "unknown", ""))

    def test_empty_unit(self):
        self.assertEqual(readers.systemd_state(""), "")


class XrayFlowTests(unittest.TestCase):
    def test_extracts_flow(self):
        inbound = {"settings": {"clients": [{"id": "x", "flow": "xtls-rprx-vision"}]}}
        self.assertEqual(readers._xray_flow(inbound), "xtls-rprx-vision")

    def test_no_clients(self):
        self.assertEqual(readers._xray_flow({}), "")


class SystemInfoTests(unittest.TestCase):
    def test_metrics_are_numeric_when_present(self):
        m = readers.metrics()
        for key in ("cpu", "mem", "disk"):
            if key in m and m[key] is not None:
                self.assertIsInstance(m[key], float)
                self.assertGreaterEqual(m[key], 0.0)
                self.assertLessEqual(m[key], 100.0)

    def test_detect_all_is_exception_free(self):
        data = readers.detect_all()
        self.assertIn("cores", data)
        self.assertIn("nodes", data)
        self.assertIn("enumerated", data)
        self.assertEqual(len(data["enumerated"]), len(readers.PROBES))
        for c in data["cores"]:
            self.assertIn("project_id", c)
            self.assertIn(c["role"], ("server", "client"))


if __name__ == "__main__":
    unittest.main()


class MihomoPhantomNodeTests(unittest.TestCase):
    """2026-12-08 RN 事故回归：18 个 listener 被数成 52 个节点。

    真实原因有两条，两条都必须钉住：
      1. `_yaml_listeners` 把 listener 内部的**嵌套列表**（users / alpn / short-id）
         当成了新 item，一个 listener 被劈成两三个，多出来的孤儿 dict 没有
         name/type/port —— 后面被当成"节点"（RN 上 16 个幻影）。
      2. 统计时拿**文件名主干**去和**显示名**比，永远比不中，于是 config.d/ 里的
         同一批节点被再数一遍（RN 上 +18）。
    """

    CONFIG = """\
mixed-port: 0
listeners:
- name: 🇺🇸 M-VLESS01-REALITY
  type: vless
  listen: 0.0.0.0
  port: 20000
  network: tcp
  tls: true
  reality-config:
    dest: mensura.cdn-apple.com:443
    short-id:
      - 5f6ba8f535135078
  users:
    - uuid: 11111111-2222-3333-4444-555555555555
      flow: xtls-rprx-vision
- name: 🇺🇸 M-VLESS02-TLS-WS
  type: vless
  port: 20006
  network: ws
  ws-path: /wss-2fe1e6d8
  certificate: /var/lib/proxy-control-center/certs/node-b.example/cert.pem
  private-key: /var/lib/proxy-control-center/certs/node-b.example/key.pem
  alpn:
    - h2
    - http/1.1
  users:
    - uuid: aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee
- name: 🇺🇸 M-Trojan01-REALITY
  type: trojan
  port: 20003
  password: secret
  reality-config:
    dest: mensura.cdn-apple.com:443
    short-id:
      - 5f6ba8f535135078
proxy-groups: []
rules:
  - MATCH,DIRECT
"""

    #: 片段文件与 config.yaml 用**同一批名字**（RN 实测就是一模一样）
    #: 形态与 RN 现场的 config.d/*.yaml 一致：`listeners:` 顶格、项缩进两个空格
    FRAGMENTS = {
        "vless-01.yaml": """\
# 由 all.sh 一键生成
listeners:
  - name: 🇺🇸 M-VLESS01-REALITY
    type: vless
    listen: "0.0.0.0"
    port: 20000
    users:
      - uuid: 11111111-2222-3333-4444-555555555555
        flow: xtls-rprx-vision
""",
        "vless-02.yaml": """\
listeners:
  - name: 🇺🇸 M-VLESS02-TLS-WS
    type: vless
    port: 20006
""",
        "trojan-01.yaml": """\
listeners:
  - name: 🇺🇸 M-Trojan01-REALITY
    type: trojan
    port: 20003
""",
    }

    def _root(self):
        d = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
        os.makedirs(os.path.join(d, "conf", "config.d"), exist_ok=True)
        with open(os.path.join(d, "conf", "config.yaml"), "w", encoding="utf-8") as fh:
            fh.write(self.CONFIG)
        for name, body in self.FRAGMENTS.items():
            with open(os.path.join(d, "conf", "config.d", name), "w",
                      encoding="utf-8") as fh:
                fh.write(body)
        return d

    def test_security_and_transport_come_from_fields(self):
        """安全/传输不能只看 type：TLS-WS 的 vless 不是 reality，REALITY 的 trojan 不是 tls。"""
        items = {i.get("name"): i for i in readers._yaml_listeners(self.CONFIG)}
        vless_reality = items["🇺🇸 M-VLESS01-REALITY"]
        self.assertEqual(readers._mihomo_listener_meta(vless_reality)[2], "reality")
        vless_ws = items["🇺🇸 M-VLESS02-TLS-WS"]
        proto, transport, security = readers._mihomo_listener_meta(vless_ws)
        self.assertEqual((proto, transport, security), ("vless", "ws", "tls"))
        trojan = items["🇺🇸 M-Trojan01-REALITY"]
        self.assertEqual(readers._mihomo_listener_meta(trojan)[2], "reality")

    def test_fragment_shape_is_parsed(self):
        """片段文件是「listeners: + 缩进两项」的形态，必须解析出 1 个 listener。"""
        items = readers._yaml_listeners(self.FRAGMENTS["vless-01.yaml"])
        self.assertEqual(len(items), 1, items)
        self.assertEqual(items[0].get("name"), "🇺🇸 M-VLESS01-REALITY")
        self.assertEqual(items[0].get("port"), "20000")

    def test_nested_lists_do_not_split_a_listener(self):
        items = readers._yaml_listeners(self.CONFIG)
        self.assertEqual([i.get("name") for i in items],
                         ["🇺🇸 M-VLESS01-REALITY", "🇺🇸 M-VLESS02-TLS-WS",
                          "🇺🇸 M-Trojan01-REALITY"])
        # 嵌套 users / short-id / alpn 里的键不能被写进 listener 的字段
        for it in items:
            self.assertTrue(it.get("type"), it)
            self.assertTrue(it.get("port"), it)

    def test_no_phantom_listeners(self):
        items = readers._yaml_listeners(self.CONFIG)
        self.assertFalse([i for i in items if not i.get("name")])

    def _probe(self, d):
        """在假安装目录上跑真正的 probe_mihomo（只替换安装目录常量）。"""
        old = readers.MIHOMO_SERVER_DIRS
        readers.MIHOMO_SERVER_DIRS = [d]
        self.addCleanup(setattr, readers, "MIHOMO_SERVER_DIRS", old)
        return readers.probe_mihomo("server")

    def test_fragments_are_not_double_counted(self):
        """同一批名字出现在 config.yaml 与 config.d/ 时，只能算一次。"""
        rep = self._probe(self._root())
        self.assertEqual(len(rep.nodes), 3, [n.get("name") for n in rep.nodes])
        self.assertEqual(sorted(n.get("name") for n in rep.nodes),
                         ["🇺🇸 M-Trojan01-REALITY", "🇺🇸 M-VLESS01-REALITY",
                          "🇺🇸 M-VLESS02-TLS-WS"])

    def test_fragment_only_node_is_kept(self):
        """片段里**新**名字（config.yaml 没有的）仍要保留 —— 修 bug 不能把真节点丢掉。"""
        d = self._root()
        with open(os.path.join(d, "conf", "config.d", "anytls-01.yaml"), "w",
                  encoding="utf-8") as fh:
            fh.write("listeners:\n  - name: 🇺🇸 M-AnyTLS01-TLS\n"
                     "    type: anytls\n    port: 20013\n")
        rep = self._probe(d)
        names = [n.get("name") for n in rep.nodes]
        self.assertEqual(len(names), 4, names)
        self.assertIn("🇺🇸 M-AnyTLS01-TLS", names)

    def test_unparsable_fragment_is_not_a_node(self):
        d = self._root()
        with open(os.path.join(d, "conf", "config.d", "broken.yaml"), "w",
                  encoding="utf-8") as fh:
            fh.write("# 空片段：以前会伪造一个叫 broken 的节点\n")
        rep = self._probe(d)
        self.assertNotIn("broken", [n.get("name") for n in rep.nodes])
        self.assertEqual(len(rep.nodes), 3)


class Hy2InstanceDisplayTests(unittest.TestCase):
    """HY2 是"一个节点一个单元"：页面上的"开机自启"必须按节点实例算。

    现场 bug（RN）：`hysteria-server@rn-hy2` 已 enabled+active，主单元
    `hysteria-server.service` 是 disabled，页面却显示"开机自启：未启用"。
    """

    def setUp(self):
        self.r = readers

    def test_summary_counts_instances(self):
        rows = [
            {"name": "n1", "unit": "u1", "active": "active", "enabled": True},
            {"name": "n2", "unit": "u2", "active": "inactive", "enabled": False},
        ]
        text = self.r.hy2_instances_summary(rows)
        self.assertIn("节点实例 2 个", text)
        self.assertIn("运行 1 个", text)
        self.assertIn("开机自启 1 个", text)
        self.assertIn("主单元", text)

    def test_summary_without_instances_says_so(self):
        text = self.r.hy2_instances_summary([])
        self.assertIn("没有节点实例", text)

    def test_instances_parsed_from_systemctl(self):
        calls = []

        def fake_run(argv, timeout=5, **kw):
            calls.append(argv)
            if "list-units" in argv:
                # 真实 systemctl 输出带行首缩进，测试必须照抄这个形状
                return 0, ("  hysteria-server@n1.service loaded active running Hysteria2\n"
                           "  hysteria-server@n2.service loaded inactive dead Hysteria2\n")
            if "is-active" in argv:
                return 0, "active\n" if argv[-1].endswith("@n1.service") else "inactive\n"
            if "is-enabled" in argv:
                return 0, "enabled\n" if argv[-1].endswith("@n1.service") else "disabled\n"
            return 0, ""

        old_run = self.r.run
        self.r.run = fake_run
        try:
            rows = self.r.hy2_node_instances()
        finally:
            self.r.run = old_run
        self.assertEqual([x["name"] for x in rows], ["n1", "n2"])
        self.assertEqual(rows[0]["enabled"], True)
        self.assertEqual(rows[1]["active"], "inactive")

    def test_enabled_follows_instances_not_main_unit(self):
        """主单元 disabled + 实例 enabled ⇒ 展示应为"已启用"。"""
        old_run, old_state, old_enabled = self.r.run, self.r.systemd_state, self.r.systemd_enabled

        def fake_run(argv, timeout=5, **kw):
            if "list-units" in argv:
                return 0, "hysteria-server@n1.service loaded active running x\n"
            return 0, ""

        self.r.run = fake_run
        self.r.systemd_state = lambda unit: "active"
        self.r.systemd_enabled = lambda unit: True if "@" in unit else False
        try:
            rows = self.r.hy2_node_instances()
        finally:
            self.r.run, self.r.systemd_state, self.r.systemd_enabled = old_run, old_state, old_enabled
        self.assertTrue(any(r["enabled"] for r in rows))
