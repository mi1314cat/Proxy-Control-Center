"""四合一订阅内容源（sub_content）测试。

重点防回归：
  * HY2 必须拆出**原生段**（顶格 server/auth），不能把 Clash 的缩进字段混进去；
  * 多节点合并只能有一个顶层 proxies:（重复顶层键是非法 YAML）；
  * Xray 通道不能混入 hysteria2:// URI；
  * 缺产物时必须 available=False 且给出原因，不得返回空内容冒充成功。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc import sub_content  # noqa: E402

try:  # 把内核产物 yaml 编码成 URI 的那半条通道要 YAML 解析器（sub_content 里是软依赖）
    import yaml as _yaml  # noqa: F401
    _HAVE_YAML = True
except ImportError:  # pragma: no cover —— 由 tests/Dockerfile 保证有
    _HAVE_YAML = False


HY2_REAL = """# ============================================================
# HY2 节点 [node1] 客户端配置
# ============================================================

# ---------- mihomo / Clash.Meta 用这一段 ----------
proxies:
  - name: HY2-x
    server: 10.0.0.1
    port: 59860
    type: hysteria2
    sni: example.com
    password: SECRET_PW
    ports: 59860-59875
    hop-interval: 10
    obfs: salamander
    obfs-password: SECRET_OBFS
    alpn:
      - h3

# ---------- 官方 hysteria 内核客户端 ----------
server: 10.0.0.1:59860-59875
auth: SECRET_PW

tls:
  sni: example.com
  insecure: false
  ech: AET+AAAA

obfs:
  type: salamander
  salamander:
    password: SECRET_OBFS

transport:
  udp:
    hopInterval: 30s

socks5:
  listen: 127.0.0.1:10808

http:
  listen: 127.0.0.1:8080
"""


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-content-")
        self._env_backup = {}
        for key in ("PCC_CONTENT_XRAY_DIR", "PCC_CONTENT_MIHOMO_DIR",
                    "PCC_CONTENT_SING_BOX_DIR", "PCC_CONTENT_HYSTERIA2_NODES"):
            self._env_backup[key] = os.environ.pop(key, None)

    def tearDown(self):
        for key, val in self._env_backup.items():
            if val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = val

    def write(self, rel: str, content: str) -> str:
        path = os.path.join(self.tmp, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(content)
        return path


class XrayTests(Base):
    def test_excludes_hysteria2_uris(self):
        self.write("xray/out/all_share.txt",
                   "vless://u@1.2.3.4:443#a\n"
                   "hysteria2://pw@1.2.3.4:59860#hy\n"
                   "trojan://p@1.2.3.4:8443#b\n")
        os.environ["PCC_CONTENT_XRAY_DIR"] = os.path.join(self.tmp, "xray")
        res = sub_content.content_for("xray")
        self.assertTrue(res["available"])
        self.assertNotIn("hysteria2://", res["content"])
        self.assertEqual(res["count"], 2)
        self.assertEqual(res["format"], "xray-uri-list")

    def test_missing_artifacts_is_reported_not_faked(self):
        self.write("xray/out/readme.txt", "nothing here\n")
        os.environ["PCC_CONTENT_XRAY_DIR"] = os.path.join(self.tmp, "xray")
        res = sub_content.content_for("xray")
        self.assertFalse(res["available"])
        self.assertTrue(res["reason"])
        self.assertEqual(res["content"], "")


class Hy2Tests(Base):
    def _single(self):
        self.write("nodes/node1/client.yaml", HY2_REAL)
        os.environ["PCC_CONTENT_HYSTERIA2_NODES"] = os.path.join(self.tmp, "nodes")
        return json.loads(sub_content.content_for("hysteria2")["content"])

    def test_native_section_is_pure(self):
        doc = self._single()
        hy = doc["hysteria"]
        self.assertTrue(hy.lstrip().startswith("server:"))
        self.assertIn("auth:", hy)
        # Clash 专有字段绝不能出现在原生段
        self.assertNotIn("type: hysteria2", hy)
        self.assertNotIn("hop-interval", hy)
        self.assertNotIn("proxies:", hy)

    def test_mihomo_section_is_pure(self):
        doc = self._single()
        mi = doc["mihomo"]
        self.assertTrue(mi.startswith("proxies:"))
        self.assertIn("type: hysteria2", mi)
        self.assertIn("ports: 59860-59875", mi)
        # 原生段的顶格键不应混入 mihomo 段
        self.assertNotIn("\nauth:", mi)

    def test_native_fields_preserved(self):
        hy = self._single()["hysteria"]
        for key in ("tls:", "obfs:", "transport:", "socks5:", "http:", "hopInterval"):
            self.assertIn(key, hy, f"原生段丢失字段 {key}")

    def test_multi_node_has_single_proxies_key(self):
        self.write("nodes/a/client.yaml", HY2_REAL.replace("node1", "a"))
        self.write("nodes/b/client.yaml", HY2_REAL.replace("node1", "b")
                   .replace("HY2-x", "HY2-y"))
        os.environ["PCC_CONTENT_HYSTERIA2_NODES"] = os.path.join(self.tmp, "nodes")
        res = sub_content.content_for("hysteria2")
        self.assertTrue(res["available"])
        self.assertEqual(res["count"], 2)
        mi = json.loads(res["content"])["mihomo"]
        self.assertEqual(mi.count("\nproxies:") + (1 if mi.startswith("proxies:") else 0), 1)
        self.assertEqual(mi.count("- name:"), 2)

    def test_uri_only_is_rejected(self):
        # 只有 URI、没有完整客户端配置 -> 必须判为不可用
        self.write("nodes/node1/share.txt", "hysteria2://pw@1.2.3.4:59860#node1\n")
        os.environ["PCC_CONTENT_HYSTERIA2_NODES"] = os.path.join(self.tmp, "nodes")
        res = sub_content.content_for("hysteria2")
        self.assertFalse(res["available"])
        self.assertIn("client.yaml", res["reason"])

    def test_incomplete_native_rejected(self):
        # 有 server 但缺 auth -> 不是完整配置
        self.write("nodes/node1/client.yaml", "server: 1.2.3.4:59860\ntls:\n  sni: x\n")
        os.environ["PCC_CONTENT_HYSTERIA2_NODES"] = os.path.join(self.tmp, "nodes")
        res = sub_content.content_for("hysteria2")
        self.assertFalse(res["available"])


class SingboxTests(Base):
    def test_merged_outbounds(self):
        self.write("sb/out/sb_client-01.json",
                   json.dumps({"outbounds": [{"tag": "a", "type": "vless"}]}))
        self.write("sb/out/sb_client-02.json",
                   json.dumps({"outbounds": [{"tag": "b", "type": "hysteria2"}]}))
        os.environ["PCC_CONTENT_SING_BOX_DIR"] = os.path.join(self.tmp, "sb")
        res = sub_content.content_for("sing-box")
        self.assertTrue(res["available"])
        self.assertEqual(res["count"], 2)
        self.assertEqual(res["format"], "sing-box-outbounds-json")

    def test_prefers_all_json(self):
        self.write("sb/out/sb_client-all.json",
                   json.dumps({"outbounds": [{"tag": "x"}]}))
        os.environ["PCC_CONTENT_SING_BOX_DIR"] = os.path.join(self.tmp, "sb")
        res = sub_content.content_for("sing-box")
        self.assertTrue(res["available"])
        self.assertEqual(res["count"], 1)


class MihomoTests(Base):
    """真机踩坑回归：`*_subscribe.yaml` 是分享模板（name 为空 + 混 URI 行），
    直接当客户端配置会生成非法 YAML；必须用 `*_client-*.yaml`。"""

    def test_uses_client_fragment(self):
        self.write("mihomo/out/x_client-01.yaml",
                   "proxies:\n  - name: a\n    type: vmess\n  - name: b\n    type: ss\n")
        os.environ["PCC_CONTENT_MIHOMO_DIR"] = os.path.join(self.tmp, "mihomo")
        res = sub_content.content_for("mihomo")
        self.assertTrue(res["available"])
        self.assertTrue(res["content"].startswith("proxies:"))
        self.assertEqual(res["count"], 2)

    def test_skips_subscribe_template(self):
        """分享模板：name 为空 + 混 URI 行 → 必须跳过，否则 YAML 非法。"""
        self.write("mihomo/out/a_subscribe.yaml",
                   "proxies:\n  - name: \n    type: anytls\n"
                   "  anytls://uuid@1.2.3.4:443#X\n")
        os.environ["PCC_CONTENT_MIHOMO_DIR"] = os.path.join(self.tmp, "mihomo")
        res = sub_content.content_for("mihomo")
        self.assertFalse(res["available"], "订阅模板不应被当成客户端配置")

    def test_prefers_client_over_subscribe(self):
        self.write("mihomo/out/a_subscribe.yaml",
                   "proxies:\n  - name: \n    type: anytls\n  ss://x@1.2.3.4:1#Y\n")
        self.write("mihomo/out/a_client-01.yaml",
                   "proxies:\n  - name: good\n    type: vmess\n")
        os.environ["PCC_CONTENT_MIHOMO_DIR"] = os.path.join(self.tmp, "mihomo")
        res = sub_content.content_for("mihomo")
        self.assertTrue(res["available"])
        self.assertEqual(res["count"], 1)
        self.assertIn("good", res["content"])
        self.assertNotIn("ss://", res["content"], "URI 行不能混进 YAML")

    def test_dedupes_same_name(self):
        self.write("mihomo/out/a_client-01.yaml", "proxies:\n  - name: dup\n    type: vmess\n")
        self.write("mihomo/out/b_client-02.yaml", "proxies:\n  - name: dup\n    type: vmess\n")
        os.environ["PCC_CONTENT_MIHOMO_DIR"] = os.path.join(self.tmp, "mihomo")
        res = sub_content.content_for("mihomo")
        self.assertTrue(res["available"])
        self.assertEqual(res["count"], 1, "同名节点应去重")


class UnknownKernelTests(Base):
    def test_unknown_kernel(self):
        res = sub_content.content_for("nope")
        self.assertFalse(res["available"])


if __name__ == "__main__":
    unittest.main()


class XrayExportCoverageTests(Base):
    """xray 通道必须把「没有 share txt」的节点也导出（验收时 11 个只出 3 条）。

    2026-12-11 现场：`out/*share*.txt` 只有 vless/trojan/ss 三条；7 个 xhttp
    变体走原项目 `products.py`，只写 `out/<tag>.yaml`（mihomo 兼容产物）；
    `hysteria-01` 的分享链接是 hysteria2://（归 HY2 通道）。
    守的不变量：
      1. 有 share txt 的用 txt（真源优先）；
      2. 没有的从**内核自己写的 yaml 产物**编码成 URI（vless/trojan/ss/xhttp 都能出）；
      3. 出不了的进 `skipped` 且**带原因**，绝不静默少。
    """

    VLESS_YAML = """proxies:
  - name: vless-xhttp-01
    type: vless
    server: 198.51.100.10
    port: 36026
    uuid: 11111111-2222-3333-4444-555555555555
    udp: true
    encryption: none
    tls: true
    servername: example.com
    network: xhttp
    alpn:
      - h2
    xhttp-opts:
      path: /xh-01
      mode: auto
      host: example.com
"""

    def _dir(self) -> str:
        d = os.path.join(self.tmp, "xray")
        os.environ["PCC_CONTENT_XRAY_DIR"] = d
        return d

    def setUp(self):
        super().setUp()
        if not _HAVE_YAML:
            # 缺工具就是缺工具：yaml → URI 的编码路径压根走不了，说清楚而不是留一堆假红
            self.skipTest("缺 PyYAML：把内核 yaml 产物编码成 URI 需要 YAML 解析器（镜像应装 PyYAML）")

    def test_xhttp_node_without_share_txt_is_exported(self):
        self.write("xray/out/vless-xhttp-01.yaml", self.VLESS_YAML)
        self._dir()
        res = sub_content.content_for("xray")
        self.assertTrue(res["available"], res.get("reason"))
        self.assertEqual(res["count"], 1)
        uri = res["content"].strip()
        self.assertTrue(uri.startswith("vless://"), uri)
        self.assertIn("type=xhttp", uri)
        self.assertIn("mode=auto", uri)
        self.assertIn("path=%2Fxh-01", uri)
        self.assertIn("security=tls", uri)
        self.assertIn("36026", uri)

    def test_eleven_nodes_export_count_matches_and_skipped_has_reason(self):
        """11 个节点：3 个有 share txt、7 个只有 yaml、1 个是 hy2 → 导出 10 + skipped 1。"""
        self.write("xray/out/vless-share-01.txt",
                   "vless://u@198.51.100.10:36022?security=reality&type=tcp#REALITY-01\n")
        self.write("xray/out/trojan-share-01.txt",
                   "trojan://pw@198.51.100.10:36023?sni=example.com#TROJAN-01\n")
        self.write("xray/out/ss2022-share-01.txt",
                   "ss://YWVzLTI1Ni1nY206cHc@198.51.100.10:36024#SS2022-01\n")
        self.write("xray/out/hy2_share-01.txt",
                   "hysteria2://pw@198.51.100.10:36025?sni=example.com#hysteria-01\n")
        for i in range(1, 8):
            self.write(f"xray/out/vless-xhttp-{i:02d}.yaml",
                       self.VLESS_YAML.replace("vless-xhttp-01", f"vless-xhttp-{i:02d}")
                       .replace("36026", str(36025 + i))
                       .replace("/xh-01", f"/xh-{i:02d}"))
        self._dir()
        res = sub_content.content_for("xray")
        self.assertTrue(res["available"], res.get("reason"))
        # 3 条 txt + 7 条 yaml 编码 = 10 条；hysteria-01 不静默消失
        self.assertEqual(res["count"], 10)
        listed = [l for l in res["content"].splitlines() if l.strip()]
        self.assertEqual(len(listed), 10)
        self.assertEqual(res["skipped_count"], 1)
        self.assertIn("Hysteria2", res["skipped"][0]["reason"])
        self.assertEqual(res["total"], 11)
        # 四种协议形态都在
        self.assertTrue(any(l.startswith("vless://") for l in listed))
        self.assertTrue(any(l.startswith("trojan://") for l in listed))
        self.assertTrue(any(l.startswith("ss://") for l in listed))
        self.assertTrue(any("type=xhttp" in l for l in listed))

    def test_share_txt_wins_over_same_name_yaml(self):
        """同一节点既有 txt 又有 yaml：txt 是真源，不重复导出。"""
        self.write("xray/out/vless-share-01.txt",
                   "vless://u@198.51.100.10:36022?security=tls#vless-xhttp-01\n")
        self.write("xray/out/vless-xhttp-01.yaml", self.VLESS_YAML)
        self._dir()
        res = sub_content.content_for("xray")
        self.assertEqual(res["count"], 1)
        self.assertEqual(res.get("skipped_count", 0), 0)

    def test_unencodable_node_is_skipped_with_reason(self):
        """ss 带 TLS 层（mihomo 侧没有等价物）→ 不能凭空造 URI，必须给原因。"""
        self.write("xray/out/ss-tls-01.yaml", """proxies:
  - name: ss2022-01
    type: ss
    server: 198.51.100.10
    port: 36024
    cipher: 2022-blake3-aes-128-gcm
    password: cHcxMjM=
    tls: true
""")
        self._dir()
        res = sub_content.content_for("xray")
        # 唯一产物导不出来 → 整通道不可用，但原因必须说清楚（不是静默空）
        self.assertFalse(res["available"])
        self.assertIn("share", res["reason"])

    def test_manifest_exposes_skipped_and_client_import(self):
        """订阅 manifest 的通道元数据要带 skipped 原因与客户端导入能力。"""
        from pcc import subscriptions
        self.write("xray/out/vless-share-01.txt",
                   "vless://u@198.51.100.10:36022?security=tls#a\n")
        self.write("xray/out/hy2_share-01.txt",
                   "hysteria2://pw@198.51.100.10:36025#h\n")
        self._dir()
        old = os.environ.get("PCC_CONTENT_HYSTERIA2_NODES")
        os.environ["PCC_CONTENT_HYSTERIA2_NODES"] = os.path.join(self.tmp, "no-nodes")
        try:
            mgr = subscriptions.SubscriptionManager(
                _FakeDB(), content_provider=sub_content.content_for)
            created = mgr.create(label="t", kernels=["xray", "hysteria2"], max_syncs=5)
            import time
            manifest = mgr.manifest(created["token"])
        finally:
            if old is None:
                os.environ.pop("PCC_CONTENT_HYSTERIA2_NODES", None)
            else:
                os.environ["PCC_CONTENT_HYSTERIA2_NODES"] = old
        by = {k["id"]: k for k in manifest["kernels"]}
        self.assertEqual(by["xray"]["count"], 1)
        self.assertEqual(by["xray"]["skipped_count"], 1)
        self.assertIn("Hysteria2", by["xray"]["skipped"][0]["reason"])
        # HY2 通道：服务端有产物但客户端没有导入通道 → 订阅页要能直接标"仅服务端可用"
        self.assertTrue(by["hysteria2"]["client_import"]["server_only"])
        self.assertIn("仅服务端可用", by["hysteria2"]["client_import"]["hint"])
        self.assertFalse(by["xray"]["client_import"].get("server_only"))
        self.assertTrue(by["xray"]["client_import"]["supported"])


class _FakeDB:
    """最小 DB 桩：SubscriptionManager 只需要 insert/q1/execute 与几行查询。"""

    def __init__(self):
        self.rows: dict[str, list[dict]] = {}

    def insert(self, table, row):
        row = dict(row)
        self.rows.setdefault(table, []).append(row)
        return row.get("id", "")

    def q1(self, sql, args=()):
        flat = " ".join(sql.split())
        table = flat.split("FROM ")[1].split()[0]
        for row in self.rows.get(table, []):
            if "token_hash=?" in flat and row.get("token_hash") == args[0]:
                return dict(row)
            if " id=?" in flat and row.get("id") == args[0]:
                return dict(row)
            if "subscription_id=?" in flat and row.get("subscription_id") == args[0]:
                return dict(row)
        return None

    def execute(self, sql, args=()):
        flat = " ".join(sql.split())
        if "UPDATE subscriptions SET sync_count=sync_count+1" in flat:
            for row in self.rows.get("subscriptions", []):
                if row.get("id") == args[1]:
                    if (row.get("max_syncs") or 0) and (row.get("sync_count") or 0) >= row["max_syncs"]:
                        return 0
                    row["sync_count"] = int(row.get("sync_count") or 0) + 1
                    return 1
        if flat.startswith("UPDATE subscriptions SET token_hash"):
            for row in self.rows.get("subscriptions", []):
                if row.get("id") == args[-1]:
                    row["token_hash"] = args[0]
                    return 1
        if flat.startswith("UPDATE subscriptions SET state"):
            for row in self.rows.get("subscriptions", []):
                if row.get("id") == args[-1]:
                    row["state"] = args[0]
                    return 1
        return 0

    def query(self, sql, args=()):
        return []


class XrayDedupeCaseTests(unittest.TestCase):
    """同名节点（大小写/连字符不同）不能被导出两次。"""

    def setUp(self):
        import tempfile
        self.tmp = tempfile.mkdtemp(prefix="pcc-dedupe-")
        os.environ["PCC_CONTENT_XRAY_DIR"] = os.path.join(self.tmp, "xray")

    def tearDown(self):
        os.environ.pop("PCC_CONTENT_XRAY_DIR", None)

    def test_uppercase_share_name_matches_lowercase_yaml(self):
        d = os.path.join(self.tmp, "xray", "out")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "reality-share-01.txt"), "w", encoding="utf-8") as fh:
            fh.write("vless://u@198.51.100.10:36022?security=reality&pbk=k&sid=s"
                     "&type=tcp#REALITY-01\n")
        with open(os.path.join(d, "reality-01.yaml"), "w", encoding="utf-8") as fh:
            fh.write("""proxies:
  - name: reality-01
    type: vless
    server: 198.51.100.10
    port: 36022
    uuid: u
    tls: true
    servername: example.com
    network: tcp
    reality-opts:
      public-key: k
      short-id: s
""")
        res = sub_content.content_for("xray")
        self.assertEqual(res["count"], 1, res.get("content"))
        self.assertEqual(res.get("skipped_count", 0), 0)
