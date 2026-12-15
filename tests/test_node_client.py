"""按节点取客户端配置：后端只从内核自己的产物里过滤，不手拼字段/密钥。

覆盖（任务要求的最小闭环）：

  1. xray：`content_for("xray")` 的 URI 列表按 `#tag` 过滤；`out/<tag>.yaml`
     只返回匹配的单条 proxy；
  2. sing-box：优先用 `out/sb_client-<tag>.json`；没有单节点文件时从聚合
     `sb_client-all.json` 里按 `tag` 过滤；
  3. mihomo：从 `content_for("mihomo")` 解析出 `name == node` 的单条 proxy；
  4. 找不到时 `ok:false` + 人话原因，且**不泄漏**别的节点名/内容；
  5. `POST /api/nodes/create` 的回执带 `client`；构建失败只写 `ok:false`，
     不影响创建结果；
  6. `GET /api/nodes/{id}/client-config`：admin 只读、行不存在 404。

全部用临时目录 + 假 DB/假路由，不依赖本机真实内核安装，也不启动服务。
"""
from __future__ import annotations

import contextlib
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc import node_client, node_schema  # noqa: E402

_ENV_KEYS = ("PCC_CONTENT_XRAY_DIR", "PCC_CONTENT_MIHOMO_DIR",
             "PCC_CONTENT_SING_BOX_DIR", "PCC_CONTENT_HYSTERIA2_DIR",
             "PCC_CONTENT_HYSTERIA2_NODES")


class _TempRoots(unittest.TestCase):
    """每个用例一个临时目录；清掉所有 PCC_CONTENT_*，不读宿主真实安装。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-node-client-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self._saved = {k: os.environ.get(k) for k in _ENV_KEYS}
        for key in _ENV_KEYS:
            os.environ.pop(key, None)
        self.addCleanup(self._restore_env)

    def _restore_env(self):
        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def _root(self, project: str, *parts: str) -> str:
        root = os.path.join(self.tmp, project, *parts)
        os.makedirs(os.path.join(root, "out"), exist_ok=True)
        return root

    def _write(self, path: str, text: str) -> str:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return path


# =========================================================================== 1. build
class XrayNodeConfigTests(_TempRoots):
    def setUp(self):
        super().setUp()
        self.root = self._root("xray")
        self._write(os.path.join(self.root, "out", "xray_share-1.txt"),
                    "vless://aaa@198.51.100.10:443?security=tls#ALPHA\n"
                    "vless://bbb@198.51.100.11:443?security=tls#BETA\n")
        self._write(os.path.join(self.root, "out", "ALPHA.yaml"),
                    "proxies:\n"
                    "  - name: ALPHA\n"
                    "    type: vless\n"
                    "    server: 198.51.100.10\n"
                    "    port: 443\n"
                    "    uuid: aaa\n"
                    "  - name: BETA\n"
                    "    type: vless\n"
                    "    server: 198.51.100.11\n"
                    "    port: 443\n"
                    "    uuid: bbb\n")
        os.environ["PCC_CONTENT_XRAY_DIR"] = self.root

    def test_uri_and_yaml_are_filtered_to_one_node(self):
        cfg = node_client.build("xray", "ALPHA")
        self.assertTrue(cfg["ok"], cfg)
        self.assertEqual(cfg["node"], "ALPHA")
        self.assertEqual(cfg["reason"], "")
        ids = [f["id"] for f in cfg["formats"]]
        self.assertEqual(ids, ["uri", "yaml"])
        self.assertEqual([f["role"] for f in cfg["formats"]], ["native", "mihomo"])
        uri = next(f for f in cfg["formats"] if f["id"] == "uri")
        self.assertIn("#ALPHA", uri["content"])
        self.assertNotIn("BETA", uri["content"])
        yml = next(f for f in cfg["formats"] if f["id"] == "yaml")
        self.assertIn("name: ALPHA", yml["content"])
        for leaked in ("BETA", "bbb", "198.51.100.11"):
            self.assertNotIn(leaked, yml["content"], "YAML 里混进了别的节点")
        self.assertFalse(cfg["truncated"])

    def test_alias_matches_when_node_key_is_a_fragment_filename(self):
        cfg = node_client.build("xray", "ALPHA.json", aliases=["ALPHA"])
        self.assertTrue(cfg["ok"], cfg)
        self.assertIn("#ALPHA", cfg["formats"][0]["content"])

    def test_missing_node_is_not_found_without_leaking_others(self):
        cfg = node_client.build("xray", "NOPE")
        self.assertFalse(cfg["ok"], cfg)
        self.assertEqual(cfg["formats"], [])
        self.assertTrue(cfg["reason"].strip())
        dumped = json.dumps(cfg, ensure_ascii=False)
        for leaked in ("ALPHA", "BETA", "198.51.100.10", "198.51.100.11"):
            self.assertNotIn(leaked, dumped)

    def test_oversized_format_is_marked_truncated(self):
        with mock.patch.object(node_client, "MAX_FORMAT_BYTES", 12):
            cfg = node_client.build("xray", "ALPHA")
        self.assertTrue(cfg["ok"], cfg)
        self.assertTrue(cfg["truncated"])
        uri = next(f for f in cfg["formats"] if f["id"] == "uri")
        self.assertTrue(uri["truncated"])
        self.assertLessEqual(len(uri["content"].encode("utf-8")), 12)


class SingBoxNodeConfigTests(_TempRoots):
    def setUp(self):
        super().setUp()
        self.root = self._root("sing-box")
        self._write(os.path.join(self.root, "out", "sb_client-all.json"), json.dumps({
            "outbounds": [
                {"type": "vless", "tag": "ALPHA", "server": "198.51.100.10",
                 "server_port": 443, "uuid": "aaa"},
                {"type": "vless", "tag": "BETA", "server": "198.51.100.11",
                 "server_port": 443, "uuid": "bbb"},
            ]
        }, ensure_ascii=False))
        os.environ["PCC_CONTENT_SING_BOX_DIR"] = self.root

    def test_aggregate_is_filtered_by_tag(self):
        cfg = node_client.build("sing-box", "ALPHA")
        self.assertTrue(cfg["ok"], cfg)
        js = next(f for f in cfg["formats"] if f["id"] == "json")
        self.assertEqual(js["role"], "native")
        parsed = json.loads(js["content"])
        self.assertEqual([o["tag"] for o in parsed["outbounds"]], ["ALPHA"])
        self.assertNotIn("BETA", js["content"])
        self.assertNotIn("198.51.100.11", js["content"])

    def test_single_node_file_is_used_when_present(self):
        direct = self._write(os.path.join(self.root, "out", "sb_client-ALPHA.json"),
                             json.dumps({"outbounds": [
                                 {"type": "vless", "tag": "ALPHA",
                                  "server": "198.51.100.10", "server_port": 443,
                                  "uuid": "aaa"}]}, ensure_ascii=False))
        cfg = node_client.build("sing-box", "ALPHA")
        self.assertTrue(cfg["ok"], cfg)
        js = next(f for f in cfg["formats"] if f["id"] == "json")
        self.assertEqual(js["source"], "sb_client-ALPHA.json")
        with open(direct, encoding="utf-8") as fh:
            self.assertEqual(js["content"], fh.read(), "单节点文件应原样使用")

    def test_missing_node_is_not_found_without_leaking_others(self):
        cfg = node_client.build("sing-box", "NOPE")
        self.assertFalse(cfg["ok"], cfg)
        self.assertEqual(cfg["formats"], [])
        dumped = json.dumps(cfg, ensure_ascii=False)
        for leaked in ("ALPHA", "BETA", "198.51.100.10", "198.51.100.11"):
            self.assertNotIn(leaked, dumped)


class MihomoNodeConfigTests(_TempRoots):
    def setUp(self):
        super().setUp()
        self.root = self._root("mihomo")
        self._write(os.path.join(self.root, "out", "vless_client-01.yaml"),
                    "proxies:\n"
                    "  - name: ALPHA\n"
                    "    type: vless\n"
                    "    server: 198.51.100.10\n"
                    "    port: 443\n"
                    "    uuid: aaa\n"
                    "  - name: BETA\n"
                    "    type: vless\n"
                    "    server: 198.51.100.11\n"
                    "    port: 443\n"
                    "    uuid: bbb\n")
        os.environ["PCC_CONTENT_MIHOMO_DIR"] = self.root

    def test_proxy_is_filtered_by_name(self):
        cfg = node_client.build("mihomo", "ALPHA")
        self.assertTrue(cfg["ok"], cfg)
        self.assertEqual(len(cfg["formats"]), 1)
        fmt = cfg["formats"][0]
        self.assertEqual(fmt["id"], "yaml")
        self.assertEqual(fmt["role"], "native", "Mihomo 的 YAML 就是本内核格式")
        self.assertIn("name: ALPHA", fmt["content"])
        for leaked in ("BETA", "bbb", "198.51.100.11"):
            self.assertNotIn(leaked, fmt["content"])

    def test_missing_node_is_not_found_without_leaking_others(self):
        cfg = node_client.build("mihomo", "NOPE")
        self.assertFalse(cfg["ok"], cfg)
        self.assertEqual(cfg["formats"], [])
        dumped = json.dumps(cfg, ensure_ascii=False)
        for leaked in ("ALPHA", "BETA", "198.51.100.10", "198.51.100.11"):
            self.assertNotIn(leaked, dumped)


class UnknownProjectTests(unittest.TestCase):
    def test_unknown_project_is_ok_false_not_raise(self):
        cfg = node_client.build("nginx", "ALPHA")
        self.assertFalse(cfg["ok"])
        self.assertEqual(cfg["formats"], [])
        self.assertIn("没有按节点提取客户端配置的产物", cfg["reason"])


# =========================================================================== 2. API
class _FakeDB:
    def __init__(self, node_row=None):
        self.node_row = node_row
        self.audits: list[dict] = []

    def q1(self, sql, args=()):
        if "FROM nodes WHERE id=?" in sql:
            return self.node_row
        return None

    def q(self, sql, args=()):
        return []

    def audit(self, actor, action, **kw):
        self.audits.append({"actor": actor, "action": action, **kw})


class _Auth:
    def authenticate_user(self, req):
        req.ctx["user"] = {"id": 1, "username": "tester", "role": "admin"}
        return req.ctx["user"]

    def check_csrf(self, req):
        return None

    def require_admin(self, req):
        return None


def _request(method: str, path: str, body=None):
    from pcc.web import Request
    req = Request()
    req.method = method
    req.path = path
    req.raw_path = path
    req.query = {}
    req.body = b"" if body is None else json.dumps(body).encode("utf-8")
    req.headers = {"content-type": "application/json"}
    req.ctx = {"user": {"username": "tester", "role": "admin"}, "csrf": True}
    req.client_ip = "127.0.0.1"
    return req


def _app(register, ctx):
    from pcc.web import App, Router
    router = Router()
    register(router, ctx)
    app = App(router, None)
    app.auth = _Auth()
    return app


def _ctx(db):
    return type("Ctx", (), {"db": db, "hub": None, "reg": None,
                            "cfg": None, "probes": {}})()


class CreateReceiptClientTests(unittest.TestCase):
    """`POST /api/nodes/create`：建成功回执里直接带 client（不看挂载结果）。"""

    def setUp(self):
        from pcc.config import CONFIG
        self.CONFIG = CONFIG
        self._role = CONFIG.role
        CONFIG.role = "server"
        self.addCleanup(lambda: setattr(self.CONFIG, "role", self._role))
        self.db = _FakeDB()
        self.client_cfg = {
            "ok": True, "project": "xray", "node": "ALPHA",
            "formats": [{"id": "uri", "label": "分享 URI", "language": "text",
                         "content": "vless://aaa@198.51.100.10:443#ALPHA\n",
                         "source": "share.txt", "truncated": False, "bytes": 40}],
            "reason": "", "truncated": False,
        }
        self._patches = [
            mock.patch.object(node_schema, "get", return_value={"fields": []}),
            mock.patch.object(node_schema, "create", return_value={
                "ok": True, "node": "ALPHA", "port": 443}),
            mock.patch.object(node_schema, "exclusive",
                              return_value=contextlib.nullcontext()),
            mock.patch.object(node_schema, "mask_params", return_value={}),
        ]
        for p in self._patches:
            p.start()
            self.addCleanup(p.stop)
        from pcc import inventory
        cap = mock.patch.object(inventory, "scan_host", return_value={"ok": True})
        cap.start()
        self.addCleanup(cap.stop)

    def _call(self):
        from pcc import api_install
        app = _app(api_install.register, _ctx(self.db))
        req = _request("POST", "/api/nodes/create",
                       {"project": "xray", "proto": "vless", "params": {}})
        return app.handle(req)

    def test_receipt_carries_client_config(self):
        with mock.patch.object(node_client, "build",
                               return_value=self.client_cfg) as build:
            resp = self._call()
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.body["client"], self.client_cfg)
        build.assert_called_once_with("xray", "ALPHA")

    def test_build_failure_does_not_fail_creation(self):
        with mock.patch.object(node_client, "build",
                               side_effect=RuntimeError("boom")):
            resp = self._call()
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.body["node"], "ALPHA")
        self.assertFalse(resp.body["client"]["ok"])
        self.assertIn("节点已创建", resp.body["client"]["reason"])
        # client 里有密钥真值：审计里不能出现它
        audited = json.dumps(self.db.audits, ensure_ascii=False)
        self.assertNotIn("vless://", audited)
        self.assertNotIn("client", audited)


class ClientConfigEndpointTests(unittest.TestCase):
    """`GET /api/nodes/{id}/client-config`：admin、404、按 name/node_key 找。"""

    def setUp(self):
        self.row = {
            "id": "n1", "host_id": "h1", "project_id": "xray", "role": "server",
            "node_key": "x-vless01.json", "name": "ALPHA",
            "protocol": "vless", "transport": "tls", "security": "tls",
            "address": "198.51.100.10", "port": 443, "status": "active",
            "config_state": "ok", "share_state": "ok", "source_config_ref": "",
            "extra": None, "created_at": 0, "updated_at": 0,
        }
        self.db = _FakeDB(self.row)
        self.cfg = {"ok": True, "project": "xray", "node": "ALPHA",
                    "formats": [], "reason": "", "truncated": False}

    def _get(self, node_id: str):
        from pcc import api_system
        app = _app(api_system.register, _ctx(self.db))
        return app.handle(_request("GET", f"/api/nodes/{node_id}/client-config"))

    def test_returns_client_config_for_the_row(self):
        with mock.patch.object(node_client, "build", return_value=self.cfg) as build:
            resp = self._get("n1")
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.body, self.cfg)
        build.assert_called_once_with(
            "xray", "ALPHA", aliases=["ALPHA", "x-vless01.json"])

    def test_unknown_node_is_404(self):
        from pcc.util import ApiError
        self.db.node_row = None
        with self.assertRaises(ApiError) as cm:
            self._get("nope")
        self.assertEqual(cm.exception.status, 404)


if __name__ == "__main__":
    unittest.main()
