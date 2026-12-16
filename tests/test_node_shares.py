"""单节点分享（`POST /api/nodes/{id}/shares`）与 `/api/shares/live` 字段口径。

覆盖本轮 P0：
  1. 默认 24h / 1 次；`ttl_hours`/`max_uses` 的 0/负数明确 400（不静默改写）；
  2. 每个请求格式各调一次 `share.create`，meta 含 node/project/format，
     内容来自 `node_client.build()` 的内核产物（不手拼、不拿别的格式顶替）；
  3. 找不到节点 404；没有对应格式就不生成（请求两种只生成有的那种）；
  4. `share.create` 失败如实 502，不假装成功；
  5. 审计里没有 token / URL / 内容（凭据红线）；
  6. `share.list` 的旧字段（share_id/project_id）能被 `/api/shares/live` 读成
     provider/token/share_id，provider 为空的历史记录不再静默消失。

全部用假 DB + 假 `share.create`，不依赖真实 RN、不启动服务。
"""
from __future__ import annotations

import json
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc import node_client, nodename  # noqa: E402


class _FakeDB:
    def __init__(self, row=None):
        self.row = row
        self.audits: list[dict] = []

    def q1(self, sql, args=()):
        if "FROM nodes WHERE id=?" in sql:
            return self.row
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


def _xray_formats():
    return [
        {"id": "uri", "label": "分享 URI", "language": "text",
         "content": "vless://aaa@198.51.100.10:443?security=tls#ALPHA\n",
         "source": "xray_share-1.txt", "truncated": False, "bytes": 44},
        {"id": "yaml", "label": "Mihomo 兼容 YAML", "language": "yaml",
         "content": "proxies:\n- name: ALPHA\n  type: vless\n",
         "source": "ALPHA.yaml", "truncated": False, "bytes": 36},
    ]


class _ShareServiceStub:
    def __init__(self, fail: bool = False):
        self.calls: list[dict] = []
        self.fail = fail

    def __call__(self, params, log_cb, progress_cb):
        self.calls.append(dict(params))
        if self.fail:
            raise RuntimeError("share service down (HTTP 503)")
        n = len(self.calls)
        return {"ok": True, "token": f"tok{n}", "url": f"/share/tok{n}",
                "provider": params.get("provider"),
                "response": {"expires_at": 1790000000 + n, "max_uses": params["max_uses"]}}


class NodeShareEndpointTests(unittest.TestCase):
    def setUp(self):
        from pcc.config import CONFIG
        self.CONFIG = CONFIG
        self._role = CONFIG.role
        CONFIG.role = "server"
        self.addCleanup(lambda: setattr(self.CONFIG, "role", self._role))
        self.row = {
            "id": "n1", "host_id": "h1", "project_id": "xray", "role": "server",
            "node_key": "ALPHA.json", "name": "ALPHA",
            "protocol": "vless", "transport": "tls", "security": "tls",
            "address": "198.51.100.10", "port": 443, "status": "active",
            "config_state": "ok", "share_state": "ok", "source_config_ref": "",
            "extra": None, "created_at": 0, "updated_at": 0,
        }
        self.db = _FakeDB(self.row)
        self.cfg = {"ok": True, "project": "xray", "node": "ALPHA",
                    "formats": _xray_formats(), "reason": "", "truncated": False}
        self.stub = _ShareServiceStub()
        self._patch = mock.patch.dict(
            __import__("pcc.builtins", fromlist=["BUILTINS"]).BUILTINS,
            {"share.create": self.stub})
        self._patch.start()
        self.addCleanup(self._patch.stop)

    def _post(self, node_id: str, body):
        from pcc import api_system
        app = _app(api_system.register, _ctx(self.db))
        with mock.patch.object(node_client, "build", return_value=self.cfg):
            return app.handle(_request("POST", f"/api/nodes/{node_id}/shares", body))

    def test_defaults_and_two_formats_call_share_create_with_metadata(self):
        resp = self._post("n1", {})
        self.assertEqual(resp.status, 200)
        body = resp.body
        self.assertTrue(body["ok"])
        self.assertEqual(body["node"], "ALPHA")
        self.assertEqual(body["project"], "xray")
        self.assertEqual(body["ttl_hours"], 24)
        self.assertEqual(body["max_uses"], 1)
        self.assertEqual([s["format"] for s in body["shares"]], ["native", "mihomo"])
        self.assertEqual(body["shares"][0]["label"], "本内核（Xray URI）")
        self.assertEqual(body["shares"][1]["label"], "Mihomo YAML")
        self.assertEqual(len(self.stub.calls), 2)
        native, mihomo = self.stub.calls
        self.assertEqual(native["provider"], "xray")
        self.assertEqual(native["type"], "node")
        self.assertEqual(native["ttl"], 24)
        self.assertEqual(native["max_uses"], 1)
        self.assertIn("#ALPHA", native["content"])
        self.assertEqual(native["content_type"], "text/plain; charset=utf-8")
        self.assertEqual(native["meta"], {"node": "ALPHA", "project": "xray",
                                          "format": "native", "kernel": "xray",
                                          "owner": "pcc", "tag": "ALPHA",
                                          "scope": "single-node"})
        self.assertEqual(mihomo["content_type"], "text/yaml; charset=utf-8")
        self.assertEqual(mihomo["meta"]["format"], "mihomo")
        self.assertIn("ALPHA", mihomo["content"])

    def test_ttl_or_max_uses_zero_is_400_and_never_calls_share_service(self):
        from pcc.util import ApiError
        for body in ({"ttl_hours": 0}, {"max_uses": 0},
                     {"ttl_hours": -1, "max_uses": 1}):
            with self.subTest(body=body):
                with self.assertRaises(ApiError) as cm:
                    self._post("n1", body)
                self.assertEqual(cm.exception.status, 400)
                self.assertIn("必须大于 0", str(cm.exception))
        self.assertEqual(self.stub.calls, [])

    def test_unknown_node_is_404(self):
        from pcc.util import ApiError
        self.db.row = None
        with self.assertRaises(ApiError) as cm:
            self._post("nope", {})
        self.assertEqual(cm.exception.status, 404)

    def test_requested_format_without_artifact_is_omitted_not_substituted(self):
        self.cfg = {"ok": True, "project": "xray", "node": "ALPHA",
                    "formats": [_xray_formats()[0]],  # 只有 native
                    "reason": "", "truncated": False}
        resp = self._post("n1", {"formats": ["native", "mihomo"]})
        self.assertEqual(resp.status, 200)
        self.assertEqual([s["format"] for s in resp.body["shares"]], ["native"])
        self.assertEqual(len(self.stub.calls), 1)

    def test_share_create_failure_is_reported_verbatim(self):
        from pcc.util import ApiError
        self.stub.fail = True
        with self.assertRaises(ApiError) as cm:
            self._post("n1", {})
        self.assertEqual(cm.exception.status, 502)
        self.assertIn("share service down", str(cm.exception))

    def test_audit_contains_no_token_url_or_content(self):
        resp = self._post("n1", {})
        self.assertEqual(resp.status, 200)
        dumped = json.dumps(self.db.audits, ensure_ascii=False)
        for leaked in ("tok1", "/share/tok", "vless://", "proxies:"):
            self.assertNotIn(leaked, dumped, "凭据/内容不能进审计")
        self.assertEqual(self.db.audits[0]["action"], "node.share_create")
        self.assertEqual(self.db.audits[0]["detail"]["formats"], ["native", "mihomo"])

    def test_client_role_is_denied(self):
        from pcc.util import ApiError
        self.CONFIG.role = "client"
        with mock.patch.object(node_client, "build") as build:
            with self.assertRaises(ApiError) as cm:
                self._post("n1", {})
        self.assertEqual(cm.exception.status, 403)
        self.assertFalse(build.called)
        self.assertEqual(self.stub.calls, [])


class ShareCreateBuiltinContractTests(unittest.TestCase):
    """`share.create` 把 Content-Type 透传给 Share-Service（既有契约）。"""

    def test_content_type_is_forwarded_when_given(self):
        from pcc import builtins
        captured = {}

        def fake_call(method, path, body=None, timeout=20):
            captured.update({"method": method, "path": path, "body": body})
            return 201, {"token": "tokZ", "expires_at": 1790000000}

        with mock.patch.object(builtins, "_share_env",
                               return_value={"port": "9443", "token": "t"}), \
             mock.patch.object(builtins, "_share_call", side_effect=fake_call):
            res = builtins.BUILTINS["share.create"]({
                "provider": "xray", "content": "vless://x@198.51.100.10:443#A",
                "content_type": "text/plain; charset=utf-8",
                "ttl": 24, "max_uses": 1,
                "meta": {"node": "A", "project": "xray", "format": "native"},
            }, lambda *a: None, lambda *a: None)
        self.assertTrue(res["ok"])
        self.assertEqual(captured["body"]["content_type"], "text/plain; charset=utf-8")
        self.assertEqual(captured["body"]["ttl"], 24 * 3600)
        self.assertEqual(captured["body"]["max_uses"], 1)
        self.assertEqual(captured["body"]["meta"]["format"], "native")


class LiveShareMappingTests(unittest.TestCase):
    """`share.list` 的旧字段 → `/api/shares/live` 的稳定字段。"""

    def test_read_shares_adds_provider_from_the_provider_loop(self):
        from pcc import builtins
        calls = []

        def fake_call(method, path, body=None, timeout=20):
            calls.append(path)
            if path == "/api/v1/health":
                return 200, {"ok": True}
            if path == "/api/v1/shares?provider=xray":
                return 200, {"shares": [{"token": "tokX", "type": "node",
                                         "enabled": True, "max_uses": 1,
                                         "used_count": 0, "meta": {"kernel": "xray"}}]}
            return 200, {"shares": []}

        with mock.patch.object(builtins, "_share_env",
                               return_value={"port": "9443", "token": "t"}), \
             mock.patch.object(builtins, "_share_call", side_effect=fake_call), \
             mock.patch.object(builtins.os.path, "isfile", return_value=True):
            rows = builtins._read_shares(lambda *a: None)
        by_token = {r["share_id"]: r for r in rows}
        self.assertEqual(by_token["tokX"]["provider"], "xray")
        self.assertEqual(by_token["tokX"]["project_id"], "xray")

    def test_public_accepts_legacy_share_id_project_id(self):
        from pcc import api_share_live
        row = api_share_live._public({
            "share_id": "tokY", "project_id": "mihomo", "type": "node",
            "url": "/share/tokY", "state": "active", "meta": {"tag": "N1"},
        })
        self.assertEqual(row["token"], "tokY")
        self.assertEqual(row["share_id"], "tokY")
        self.assertEqual(row["provider"], "mihomo")
        self.assertEqual(row["node"], "N1")
        self.assertIn("token_masked", row)

    def test_live_endpoint_filters_provider_and_returns_share_port(self):
        from pcc import api_share_live, builtins
        from pcc.config import CONFIG
        old = CONFIG.role
        CONFIG.role = "server"
        self.addCleanup(lambda: setattr(CONFIG, "role", old))
        items = [
            {"share_id": "tokA", "project_id": "xray", "type": "node",
             "url": "/share/tokA", "state": "active", "meta": {"node": "A"}},
            {"share_id": "tokB", "project_id": "mihomo", "type": "node",
             "url": "/share/tokB", "state": "active", "meta": {"node": "B"}},
        ]
        with mock.patch.dict(builtins.BUILTINS, {"share.list": lambda *a: {"shares": items}}), \
             mock.patch.object(api_share_live, "_share_port", return_value="9443"):
            app = _app(api_share_live.register, _ctx(_FakeDB()))
            req = _request("GET", "/api/shares/live")
            req.query = {"provider": ["xray"]}
            resp = app.handle(req)
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.body["share_port"], "9443")
        self.assertEqual([s["token"] for s in resp.body["shares"]], ["tokA"])
        self.assertEqual(resp.body["shares"][0]["provider"], "xray")
        self.assertEqual(resp.body["providers"], ["mihomo", "xray"])


if __name__ == "__main__":
    unittest.main()
