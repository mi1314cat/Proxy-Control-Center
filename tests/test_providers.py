"""Mihomo Provider / 策略组结构化只读聚合（providers.collect）的回归测试。

覆盖（对应队列 3 的验收要求）：
  1. 正常两来源两组：provider 节点数、被哪些组引用、组内节点/成员数都正确。
  2. 组引用了不存在的 provider → 出现在 ``orphans.groups_with_missing_provider``。
  3. provider 存在但没有任何组引用 → 出现在 ``orphans.providers_not_used``。
  4. 目录缺失 / config.yaml 缺失 / YAML 损坏 → ``available=false`` 或
     ``partial=true`` 且有 ``reason``，不得伪造数据。
  5. ``groups[].selected`` 未知时为 ``null``，不编造值。
  6. 角色为 server 时 ``GET /api/client/mihomo/structure`` 拒绝（403
     ``role_mismatch``），与既有 ``api_client`` 口径一致。

数据全部来自伪造的 mihomo 客户端目录（``conf/config.yaml`` +
``conf/providers/*.yaml`` + ``subscriptions.json``），不依赖本机真实安装 ——
真实 CC 上的产物形态本机不存在（见交付说明的"未验证项"）。

角色切换沿用 ``tests/test_kernel_sources.py`` 的写法：直接改 ``CONFIG.role``
再恢复，**不重载 pcc.* 模块**（见 issues/resolved.md R-15）。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

ENV_KEY = "PCC_KERNEL_MIHOMO_DIR"


def _set_role(value: str) -> str:
    from pcc.config import CONFIG
    old = CONFIG.role
    CONFIG.role = value
    return old


def _restore_role(old: str) -> None:
    from pcc.config import CONFIG
    CONFIG.role = old


#: 一份"像 mihomo client.sh gen_config 产物"的 config.yaml。
#: 刻意用 PyYAML 默认的**无缩进序列**形态（`- item` 与 key 同缩进）落盘，
#: 因为真实内核产物就是这个形态，用"必须更深缩进"的心智模型会读错。
NORMAL_CONFIG = """\
# 由 client.sh 自动生成, 请勿手工编辑
# 节点来自 conf/providers/, 每个文件一个 provider

mixed-port: 7890
allow-lan: true
bind-address: '*'
mode: rule
external-controller: 127.0.0.1:9090
secret: abc123
profile:
  store-selected: true
  store-fake-ip: true
dns:
  enable: true
  ipv6: false
  listen: 127.0.0.1:1053
  fake-ip-filter:
  - '*.lan'
  - localhost
proxy-providers:
  srv1:
    type: http
    url: https://rn.example.com/sub/tok_secret
    path: ./providers/srv1.yaml
    interval: 600
    health-check:
      enable: true
      url: http://www.gstatic.com/generate_204
      interval: 300
      timeout: 5000
  srv2:
    type: file
    path: ./providers/srv2.yaml
    health-check:
      enable: true
      url: http://www.gstatic.com/generate_204
      interval: 300
      timeout: 5000
proxy-groups:
- name: RN主订阅
  type: select
  use:
  - srv1
- name: HKG
  type: select
  use:
  - srv2
- name: AUTO
  type: url-test
  use:
  - srv1
  - srv2
  url: http://www.gstatic.com/generate_204
  interval: 300
  tolerance: 50
- name: PROXY
  type: select
  proxies:
  - AUTO
  - RN主订阅
  - HKG
  - DIRECT
rules:
- MATCH,PROXY
"""

PROVIDER_SRV1 = """\
proxies:
- name: RN-vless01-TLS
  type: vless
  server: 198.51.100.10
  port: 443
  uuid: 11111111-2222-3333-4444-555555555555
  tls: true
  servername: a.example.com
- name: RN-trojan02-TLS
  type: trojan
  server: 198.51.100.10
  port: 8443
  password: s3cret
"""

PROVIDER_SRV2 = """\
proxies:
- name: HK-hy2
  type: hysteria2
  server: 203.0.113.7
  port: 443
  password: pw
- name: HK-ss
  type: ss
  server: 203.0.113.7
  port: 8388
  cipher: aes-128-gcm
- name: HK-tuic
  type: tuic
  server: 203.0.113.7
  port: 443
"""


class ProvidersBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-prov-")
        self.root = os.path.join(self.tmp, "mihomo-client")
        self.conf = os.path.join(self.root, "conf")
        self.providers_dir = os.path.join(self.conf, "providers")
        os.makedirs(self.providers_dir)
        self._old_role = _set_role("client")
        self._old_env = os.environ.get(ENV_KEY)
        os.environ[ENV_KEY] = self.root

    def tearDown(self):
        _restore_role(self._old_role)
        if self._old_env is None:
            os.environ.pop(ENV_KEY, None)
        else:
            os.environ[ENV_KEY] = self._old_env

    # ---------------------------------------------------------------- fixtures
    def config(self, text: str) -> str:
        path = os.path.join(self.conf, "config.yaml")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return path

    def provider(self, name: str, text: str) -> str:
        path = os.path.join(self.providers_dir, f"{name}.yaml")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return path

    def ledger(self, subs) -> None:
        with open(os.path.join(self.root, "subscriptions.json"), "w",
                  encoding="utf-8") as fh:
            json.dump({"subscriptions": subs}, fh, ensure_ascii=False)


class NormalStructureTest(ProvidersBase):
    """两来源（2 + 3 节点）、四个组：节点数与引用关系都要对。"""

    def setUp(self):
        super().setUp()
        self.config(NORMAL_CONFIG)
        self.provider("srv1", PROVIDER_SRV1)
        self.provider("srv2", PROVIDER_SRV2)
        self.ledger([
            {"prefix": "srv1", "name": "RN 主订阅", "kind": "http",
             "url": "https://rn.example.com/sub/tok_secret",
             "imported_at": "2026-12-01T10:00:00"},
            {"prefix": "srv2", "name": "HKG 自建", "kind": "local",
             "url": "/root/catmi/mihomo-client/out/share.txt"},
        ])

    def test_view_is_available(self):
        from pcc import providers
        view = providers.collect()
        self.assertTrue(view["available"], view)
        self.assertEqual(view["state"], "ok")
        self.assertEqual(view["source"], "conf/config.yaml")
        self.assertFalse(view["partial"], view.get("partial_fields"))
        self.assertIsNone(view["reason"])
        self.assertTrue(view["installed"])

    def test_providers_node_counts_and_references(self):
        from pcc import providers
        view = providers.collect()
        by_name = {p["name"]: p for p in view["providers"]}
        self.assertEqual(sorted(by_name), ["srv1", "srv2"])
        self.assertEqual(by_name["srv1"]["node_count"], 2)
        self.assertEqual(by_name["srv2"]["node_count"], 3)
        self.assertTrue(by_name["srv1"]["node_count_known"])
        self.assertEqual(by_name["srv1"]["type"], "http")
        self.assertEqual(by_name["srv2"]["type"], "file")
        self.assertEqual(by_name["srv1"]["path"], "./providers/srv1.yaml")
        self.assertTrue(by_name["srv1"]["file_present"])
        self.assertEqual(by_name["srv1"]["matched_by_group"], ["RN主订阅", "AUTO"])
        self.assertEqual(by_name["srv2"]["matched_by_group"], ["HKG", "AUTO"])
        # health-check 是内核产物里的真实配置，要显示出来
        self.assertTrue(by_name["srv1"]["health_check"]["enable"])
        self.assertEqual(by_name["srv1"]["health_check"]["interval"], 300)
        # subscriptions.json 只用于可读来源名
        self.assertEqual(by_name["srv1"]["source_name"], "RN 主订阅")
        self.assertEqual(by_name["srv2"]["source_name"], "HKG 自建")

    def test_groups_members(self):
        from pcc import providers
        view = providers.collect()
        by_name = {g["name"]: g for g in view["groups"]}
        self.assertEqual(sorted(by_name), ["AUTO", "HKG", "PROXY", "RN主订阅"])
        self.assertEqual(by_name["RN主订阅"]["node_count"], 2)
        self.assertEqual(by_name["HKG"]["node_count"], 3)
        self.assertEqual(by_name["AUTO"]["node_count"], 5)      # 两个来源合计
        self.assertEqual(by_name["AUTO"]["type"], "url-test")
        self.assertEqual(by_name["PROXY"]["node_count"], 0)     # 只放组，不放节点
        self.assertEqual(by_name["PROXY"]["member_count"], 4)   # AUTO + 两组 + DIRECT
        self.assertEqual(by_name["PROXY"]["resolved"]["groups"],
                         ["AUTO", "RN主订阅", "HKG"])
        self.assertEqual(by_name["PROXY"]["resolved"]["builtins"], ["DIRECT"])
        for g in view["groups"]:
            self.assertEqual(g["missing"],
                             {"providers": [], "proxies": [], "provider_files": []})

    def test_counts(self):
        from pcc import providers
        c = providers.collect()["counts"]
        self.assertEqual(c["providers"], 2)
        self.assertEqual(c["groups"], 4)
        self.assertEqual(c["node_total"], 5)
        self.assertEqual(c["provider_files"], 2)

    def test_no_missing_or_orphans(self):
        from pcc import providers
        view = providers.collect()
        self.assertEqual(view["orphans"]["providers_not_used"], [])
        self.assertEqual(view["orphans"]["groups_with_missing_provider"], [])
        self.assertEqual(view["orphans"]["provider_files_not_declared"], [])

    def test_selected_is_null_not_guessed(self):
        from pcc import providers
        view = providers.collect()
        for g in view["groups"]:
            self.assertIsNone(g["selected"], g["name"])
            self.assertFalse(g["selected_known"])
        self.assertFalse(view["extra"]["selected_available"])
        self.assertIn("内核 API", view["extra"]["selected_note"])

    def test_subscription_token_is_never_exposed(self):
        from pcc import providers
        blob = json.dumps(providers.collect(), ensure_ascii=False)
        self.assertNotIn("tok_secret", blob)          # provider url 里的 token
        self.assertIn("rn.example.com", blob)         # 主机名可以给
        self.assertNotIn("11111111-2222-3333-4444", blob)   # 节点凭据也没被带出来

    def test_does_not_modify_kernel_files(self):
        from pcc import providers

        def snapshot():
            out = {}
            for base in (self.root, self.conf, self.providers_dir):
                for name in sorted(os.listdir(base)):
                    p = os.path.join(base, name)
                    if os.path.isfile(p):
                        with open(p, "rb") as fh:
                            out[p] = fh.read()
            return out

        before = snapshot()
        providers.collect()
        providers.collect()
        self.assertEqual(before, snapshot())

    def test_summarize(self):
        from pcc import providers
        text = providers.summarize(providers.collect())
        self.assertIn("2 个 provider", text)
        self.assertIn("5 个节点", text)


class MissingReferenceTest(ProvidersBase):
    """组引用了不存在的东西 —— 这是真实排障价值，必须报出来。"""

    def setUp(self):
        super().setUp()
        self.config("""\
proxy-providers:
  srv1:
    type: file
    path: ./providers/srv1.yaml
proxy-groups:
- name: OK
  type: select
  use:
  - srv1
- name: BROKEN
  type: select
  use:
  - ghost
- name: DEADNODE
  type: select
  proxies:
  - DIRECT
  - NO-SUCH-NODE
""")
        self.provider("srv1", PROVIDER_SRV1)

    def test_group_missing_provider(self):
        from pcc import providers
        view = providers.collect()
        self.assertTrue(view["available"], view)
        by_name = {g["name"]: g for g in view["groups"]}
        self.assertEqual(by_name["BROKEN"]["missing"]["providers"], ["ghost"])
        # 不存在的 provider 不贡献节点
        self.assertEqual(by_name["BROKEN"]["node_count"], 0)
        # 正常的组不受影响
        self.assertEqual(by_name["OK"]["missing"]["providers"], [])
        self.assertEqual(by_name["OK"]["node_count"], 2)

    def test_group_missing_proxy_name(self):
        from pcc import providers
        view = providers.collect()
        by_name = {g["name"]: g for g in view["groups"]}
        self.assertEqual(by_name["DEADNODE"]["missing"]["proxies"], ["NO-SUCH-NODE"])
        self.assertEqual(by_name["DEADNODE"]["resolved"]["builtins"], ["DIRECT"])

    def test_orphans_aggregate(self):
        from pcc import providers
        view = providers.collect()
        agg = {m["group"]: m for m in view["orphans"]["groups_with_missing_provider"]}
        self.assertIn("BROKEN", agg)
        self.assertIn("DEADNODE", agg)
        self.assertNotIn("OK", agg)
        self.assertEqual(agg["BROKEN"]["missing_providers"], ["ghost"])
        self.assertEqual(agg["DEADNODE"]["missing_proxies"], ["NO-SUCH-NODE"])

    def test_declared_but_file_missing_is_reported(self):
        """声明了 provider 但文件不存在：内核会加载 0 个节点，必须能看见。"""
        from pcc import providers
        self.config("""\
proxy-providers:
  srv1:
    type: file
    path: ./providers/srv1.yaml
  gone:
    type: file
    path: ./providers/gone.yaml
proxy-groups:
- name: G
  type: select
  use:
  - gone
""")
        view = providers.collect()
        gone = {p["name"]: p for p in view["providers"]}["gone"]
        self.assertFalse(gone["file_present"])
        self.assertFalse(gone["node_count_known"])
        self.assertEqual(gone["node_format"], "missing")
        agg = {m["group"]: m for m in view["orphans"]["groups_with_missing_provider"]}
        self.assertEqual(agg["G"]["missing_provider_files"], ["gone"])

    def test_http_provider_without_local_file_is_not_an_error(self):
        """type: http 的 path 只是缓存，文件还没拉下来不算坏。"""
        from pcc import providers
        self.config("""\
proxy-providers:
  remote:
    type: http
    url: https://x.example.com/sub/token
    path: ./providers/remote.yaml
proxy-groups:
- name: R
  type: select
  use:
  - remote
""")
        view = providers.collect()
        p = view["providers"][0]
        self.assertFalse(p["file_present"])
        self.assertFalse(p["file_expected"])
        self.assertEqual(view["orphans"]["groups_with_missing_provider"], [])


class OrphanProviderTest(ProvidersBase):
    """provider 存在但没有任何组引用。"""

    def setUp(self):
        super().setUp()
        self.config("""\
proxy-providers:
  used:
    type: file
    path: ./providers/used.yaml
  unused:
    type: file
    path: ./providers/unused.yaml
proxy-groups:
- name: G
  type: select
  use:
  - used
""")
        self.provider("used", PROVIDER_SRV1)
        self.provider("unused", PROVIDER_SRV2)
        # 文件在、config.yaml 没声明（应用过配置后才会进 proxy-providers）
        self.provider("undeclared", "proxies:\n- name: Z\n  type: ss\n")

    def test_providers_not_used(self):
        from pcc import providers
        view = providers.collect()
        self.assertEqual(view["orphans"]["providers_not_used"], ["unused"])
        by_name = {p["name"]: p for p in view["providers"]}
        self.assertEqual(by_name["unused"]["matched_by_group"], [])
        self.assertEqual(by_name["unused"]["node_count"], 3)   # 节点是真的，只是没被组用
        self.assertEqual(by_name["used"]["matched_by_group"], ["G"])

    def test_provider_files_not_declared(self):
        from pcc import providers
        view = providers.collect()
        files = view["orphans"]["provider_files_not_declared"]
        self.assertEqual([f["name"] for f in files], ["undeclared"])
        self.assertEqual(files[0]["node_count"], 1)
        self.assertTrue(files[0]["node_count_known"])
        # 未声明的文件不进 providers 列表（结构以 config.yaml 为准）
        self.assertEqual(sorted(p["name"] for p in view["providers"]),
                         ["unused", "used"])

    def test_uri_list_provider_is_counted_as_uri_list(self):
        """一行行分享链接是内核支持的合法来源，不是解析失败。"""
        from pcc import providers
        self.provider("uris", "vless://uuid@198.51.100.1:443?security=tls#a\n"
                              "hysteria2://pw@198.51.100.2:443#b\n"
                              "\n# 注释行不算\n")
        self.config("""\
proxy-providers:
  uris:
    type: file
    path: ./providers/uris.yaml
proxy-groups:
- name: U
  type: select
  use:
  - uris
""")
        view = providers.collect()
        p = view["providers"][0]
        self.assertEqual(p["node_count"], 2)
        self.assertEqual(p["node_format"], "uri-list")
        self.assertFalse(view["partial"], view["partial_fields"])


class FailureStatesTest(ProvidersBase):
    """读不到 / 读坏了都必须如实报，不能伪造数据。"""

    def test_missing_client_dir(self):
        from pcc import providers
        os.environ[ENV_KEY] = os.path.join(self.tmp, "nope")
        view = providers.collect()
        self.assertFalse(view["available"])
        self.assertFalse(view["installed"])
        self.assertEqual(view["state"], "not_installed")
        self.assertTrue(view["reason"])
        self.assertEqual(view["providers"], [])
        self.assertEqual(view["groups"], [])

    def test_server_layout_is_rejected(self):
        from pcc import providers
        server = os.path.join(self.tmp, "mihomo-server")
        os.makedirs(os.path.join(server, "conf", "config.d"))
        os.environ[ENV_KEY] = server
        view = providers.collect()
        self.assertFalse(view["available"])
        self.assertEqual(view["state"], "not_installed")
        self.assertIn("客户端", view["reason"])

    def test_config_missing(self):
        from pcc import providers
        view = providers.collect()
        self.assertFalse(view["available"])
        self.assertTrue(view["installed"])            # 目录在
        self.assertEqual(view["state"], "config_missing")
        self.assertIn("config.yaml", view["reason"])
        self.assertEqual(view["providers"], [])

    def test_corrupt_config_is_not_faked_as_empty(self):
        from pcc import providers
        self.config("this is not: [ yaml\n\t- broken\n{{{{\n")
        view = providers.collect()
        self.assertFalse(view["available"])
        self.assertTrue(view["reason"])
        self.assertEqual(view["providers"], [])
        self.assertEqual(view["groups"], [])

    def test_tab_indented_config_is_partial_or_unavailable(self):
        from pcc import providers
        self.config("proxy-groups:\n\t- name: G\n   type: select\n")
        view = providers.collect()
        self.assertTrue(view["partial"] or not view["available"])
        self.assertTrue(view["reason"])

    def test_corrupt_provider_file_is_partial(self):
        from pcc import providers
        self.config("""\
proxy-providers:
  broken:
    type: file
    path: ./providers/broken.yaml
proxy-groups:
- name: G
  type: select
  use:
  - broken
""")
        self.provider("broken", "proxies: [ unclosed\n\t- x\n")
        view = providers.collect()
        self.assertTrue(view["available"])            # 结构本身可读
        self.assertTrue(view["partial"])
        self.assertTrue(view["reason"])
        self.assertTrue(view["partial_fields"])
        p = view["providers"][0]
        self.assertEqual(p["name"], "broken")
        self.assertFalse(p["node_count_known"])       # 不得编造节点数
        self.assertEqual(p["node_count"], 0)

    def test_unsupported_syntax_is_partial_with_field_names(self):
        from pcc import providers
        self.config("""\
proxy-providers:
  a:
    type: file
    path: ./providers/a.yaml
    private-key: |
      LINE1
      LINE2
proxy-groups:
- name: G
  type: select
  use: &refs
  - a
- name: H
  type: select
  use: *refs
""")
        self.provider("a", PROVIDER_SRV1)
        view = providers.collect()
        self.assertTrue(view["available"])
        self.assertTrue(view["partial"])
        fields = " ".join(view["partial_fields"])
        self.assertIn("private-key", fields)          # 块标量
        self.assertIn("锚点/别名", fields)             # &refs / *refs
        # 能读的部分照常给（不因为一处不支持就把整份丢掉）
        self.assertEqual({p["name"] for p in view["providers"]}, {"a"})
        self.assertEqual(view["providers"][0]["node_count"], 2)

    def test_empty_config_yaml(self):
        from pcc import providers
        self.config("")
        view = providers.collect()
        self.assertFalse(view["available"])
        self.assertTrue(view["reason"])

    def test_missing_ledger_does_not_break_structure(self):
        """subscriptions.json 只是可读来源名，缺了不影响结构。"""
        from pcc import providers
        self.config(NORMAL_CONFIG)
        self.provider("srv1", PROVIDER_SRV1)
        self.provider("srv2", PROVIDER_SRV2)
        view = providers.collect()
        self.assertTrue(view["available"])
        self.assertFalse(view["ledger"]["present"])
        self.assertEqual(view["ledger"]["error"], "missing")
        self.assertEqual(view["providers"][0]["source_name"], "")
        self.assertTrue(any("subscriptions.json" in n for n in view["extra"]["notes"]))

    def test_corrupt_ledger_is_reported(self):
        from pcc import providers
        self.config(NORMAL_CONFIG)
        self.provider("srv1", PROVIDER_SRV1)
        with open(os.path.join(self.root, "subscriptions.json"), "w",
                  encoding="utf-8") as fh:
            fh.write("{not json")
        view = providers.collect()
        self.assertTrue(view["available"])
        self.assertEqual(view["ledger"]["error"].split(":")[0], "invalid")
        self.assertTrue(any("subscriptions.json" in n for n in view["extra"]["notes"]))


class LargeProviderFileTest(ProvidersBase):
    """超过读取上限的文件不能"数一半就报数"，只能报未知。"""

    def test_truncated_provider_file_is_unknown(self):
        from pcc import providers
        self.config("""\
proxy-providers:
  big:
    type: file
    path: ./providers/big.yaml
proxy-groups:
- name: G
  type: select
  use:
  - big
""")
        self.provider("big", "proxies:\n" + "".join(
            f"- name: N{i}\n  type: ss\n" for i in range(200)))
        old = providers.MAX_FILE
        providers.MAX_FILE = 512
        try:
            view = providers.collect()
        finally:
            providers.MAX_FILE = old
        p = view["providers"][0]
        self.assertFalse(p["node_count_known"])
        self.assertEqual(p["node_count"], 0)
        self.assertEqual(p["node_format"], "too-large")
        self.assertTrue(view["partial"])
        self.assertTrue(any("读取上限" in f for f in view["partial_fields"]))


class RoleGateTest(ProvidersBase):
    def test_server_role_does_not_show_structure(self):
        from pcc import providers
        self.config(NORMAL_CONFIG)
        self.provider("srv1", PROVIDER_SRV1)
        _restore_role(self._old_role)
        self._old_role = _set_role("server")
        view = providers.collect()
        self.assertFalse(view["available"])
        self.assertEqual(view["state"], "role_not_client")
        self.assertEqual(view["providers"], [])
        self.assertIn("client", view["reason"])

    def test_client_role_shows_it(self):
        from pcc import providers
        self.config(NORMAL_CONFIG)
        self.provider("srv1", PROVIDER_SRV1)
        self.assertTrue(providers.collect()["available"])


class ExplicitRootTest(ProvidersBase):
    """显式传 root 时用传入目录，且布局判定与自动探测一致。"""

    def test_explicit_root(self):
        from pcc import providers
        self.config(NORMAL_CONFIG)
        self.provider("srv1", PROVIDER_SRV1)
        os.environ.pop(ENV_KEY, None)
        view = providers.collect(self.root)
        self.assertTrue(view["available"])
        self.assertEqual(view["root"], self.root)

    def test_explicit_root_missing(self):
        from pcc import providers
        view = providers.collect(os.path.join(self.tmp, "nope"))
        self.assertFalse(view["available"])
        self.assertEqual(view["state"], "not_installed")


class ApiTest(ProvidersBase):
    """GET /api/client/mihomo/structure：client 可用，server 403 role_mismatch。"""

    def _call(self):
        from pcc import api_client
        from pcc.web import App, Request, Router

        class _Auth:
            def authenticate_user(self, req):
                req.ctx["user"] = {"id": 1, "username": "t", "role": "admin"}
                return req.ctx["user"]

            def require_admin(self, req):
                user = req.ctx.get("user") or {}
                if user.get("role") != "admin":
                    from pcc.util import ApiError
                    raise ApiError(403, "forbidden", "admin required")

            def check_csrf(self, req):
                return None

        ctx = type("Ctx", (), {"db": None, "hub": None, "reg": None, "cfg": None})()
        router = Router()
        api_client.register(router, ctx)
        app = App(router, None)
        app.auth = _Auth()
        req = Request()
        req.method = "GET"
        req.path = "/api/client/mihomo/structure"
        req.body = b""
        req.ctx = {"user": {"username": "t"}, "csrf": True}
        req.client_ip = "127.0.0.1"
        from pcc.util import ApiError
        try:
            resp = app.handle(req)
        except ApiError as e:
            return e.status, {"code": e.code}
        return getattr(resp, "status", 200), resp.body

    def setUp(self):
        super().setUp()
        self.config(NORMAL_CONFIG)
        self.provider("srv1", PROVIDER_SRV1)
        self.provider("srv2", PROVIDER_SRV2)

    def test_client_role_gets_structure(self):
        status, body = self._call()
        self.assertEqual(status, 200)
        self.assertTrue(body["available"], body)
        self.assertEqual([p["name"] for p in body["providers"]], ["srv1", "srv2"])
        self.assertEqual([g["name"] for g in body["groups"]],
                         ["RN主订阅", "HKG", "AUTO", "PROXY"])
        self.assertEqual(body["counts"]["node_total"], 5)   # 2 + 3
        self.assertIsNone(body["groups"][0]["selected"])

    def test_server_role_is_refused(self):
        _restore_role(self._old_role)
        self._old_role = _set_role("server")
        status, body = self._call()
        self.assertEqual(status, 403, body)
        self.assertEqual(body["code"], "role_mismatch")


class MiniYamlTest(unittest.TestCase):
    """最小解析器自身的覆盖面（真实产物形态）。"""

    def _parse(self, text):
        from pcc.providers import _MiniYaml
        p = _MiniYaml(text)
        return p.parse(), p.unparsed

    def test_indentless_sequence(self):
        """PyYAML 默认输出：`- item` 与 key 同缩进。"""
        doc, bad = self._parse("key:\n- a\n- b\nother: 1\n")
        self.assertEqual(doc, {"key": ["a", "b"], "other": 1})
        self.assertEqual(bad, [])

    def test_sequence_of_mappings(self):
        doc, bad = self._parse(
            "groups:\n- name: A\n  type: select\n  use:\n  - p1\n  - p2\n"
            "- name: B\n  proxies:\n  - DIRECT\n")
        self.assertEqual(doc["groups"][0],
                         {"name": "A", "type": "select", "use": ["p1", "p2"]})
        self.assertEqual(doc["groups"][1], {"name": "B", "proxies": ["DIRECT"]})
        self.assertEqual(bad, [])

    def test_nested_sequences(self):
        """PyYAML 的嵌套列表形态 `- - a` 也要读对（内核产物里会出现）。"""
        doc, bad = self._parse("x:\n- - a\n  - b\n- []\n- - []\n")
        self.assertEqual(doc["x"], [["a", "b"], [], [[]]])
        self.assertEqual(bad, [])

    def test_flow_collections(self):
        doc, bad = self._parse(
            'a: [x, "y z"]\nb: {enable: true, interval: 300}\nc: {}\n')
        self.assertEqual(doc["a"], ["x", "y z"])
        self.assertEqual(doc["b"], {"enable": True, "interval": 300})
        self.assertEqual(doc["c"], {})
        self.assertEqual(bad, [])

    def test_scalars_and_comments(self):
        doc, bad = self._parse(
            "a: 'x y'\nb: \"q\\\"z\"\nc: null\nd: true\ne: 12\n"
            "url: https://example.com/p?x=1#frag   # 行内注释\n")
        self.assertEqual(doc["a"], "x y")
        self.assertEqual(doc["b"], 'q"z')
        self.assertIsNone(doc["c"])
        self.assertTrue(doc["d"])
        self.assertEqual(doc["e"], 12)
        self.assertEqual(doc["url"], "https://example.com/p?x=1#frag")

    def test_server_style_config_is_parseable(self):
        """服务端 config.yaml（listeners 块）也能读 —— 解析器不绑死客户端形态。"""
        doc, bad = self._parse(
            "listeners:\n- name: vless-01\n  type: vless\n  port: 443\n"
            "  users:\n  - username: u1\n    uuid: abc\nrules:\n- MATCH,DIRECT\n")
        self.assertEqual(doc["listeners"][0]["users"], [{"username": "u1", "uuid": "abc"}])
        self.assertEqual(doc["rules"], ["MATCH,DIRECT"])
        self.assertEqual(bad, [])

    def test_unsupported_forms_are_reported(self):
        doc, bad = self._parse(
            "a: |\n  text\nb: &anchor\n  k: v\nc: *anchor\nd: !tag x\n")
        self.assertTrue(bad)
        joined = " ".join(bad)
        self.assertIn("块标量", joined)
        self.assertIn("锚点/别名", joined)
        self.assertIn("标签", joined)


if __name__ == "__main__":
    unittest.main()
