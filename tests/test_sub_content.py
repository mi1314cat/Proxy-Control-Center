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
