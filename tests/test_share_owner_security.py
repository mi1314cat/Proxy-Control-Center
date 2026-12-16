"""分享所有权 / 原子 rotate / live 失败口径 / HY2 类型 / 聚合去重 回归测试。

覆盖本轮 P0/P1：
  * owner 隔离: PCC 记录 owner=pcc; 旧内核记录无 owner 但带 tag/tags; 旧 PCC 无 tag;
  * 内核刷新/吊销只处理自己的记录 (对应内核 share.sh 的过滤判据, 这里锁 PCC 侧口径);
  * builtins regenerate 走服务端 rotate (不 GET content, 不造 ttl=0);
  * share.create 拒绝 ttl/max_uses <= 0, 且默认写 owner=pcc;
  * /api/shares/live 在服务不可达时 ok=false/service_ok=false (不再吞异常);
  * hysteria2 通道真实类型 JSON + format=hy2-client-json;
  * mihomo-all 聚合纳入 xray 的 `*.yaml` (xhttp) 并对同一内核重复节点去重.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc import api_share_live, builtins, node_shares, sub_content, subscriptions  # noqa: E402
from pcc import web  # noqa: E402


def _noop(*_a, **_k):
    return None


class _FakeDB:
    def __init__(self):
        self.audits = []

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


def _request(method: str, path: str, body=None, query=None):
    from pcc.web import Request
    req = Request()
    req.method = method
    req.path = path
    req.raw_path = path
    req.query = query or {}
    req.body = b"" if body is None else json.dumps(body).encode("utf-8")
    req.headers = {"content-type": "application/json"}
    req.ctx = {"user": {"username": "tester", "role": "admin"}, "csrf": True}
    req.client_ip = "127.0.0.1"
    return req


def _app(register, db):
    from pcc.web import App, Router
    router = Router()
    ctx = type("Ctx", (), {"db": db, "hub": None, "reg": None, "cfg": None, "probes": {}})
    register(router, ctx())
    app = App(router, None)
    app.auth = _Auth()
    return app


class ReadSharesOwnerTests(unittest.TestCase):
    TOKENS = {
        "xray": "a" * 32,
        "mihomo_new": "b" * 32,
        "mihomo_old": "c" * 32,
        "sing_box": "d" * 32,
    }

    def _records(self):
        return {
            "xray": [{"token": self.TOKENS["xray"], "type": "node", "enabled": True,
                      "meta": {"name": "share-name", "tags": ["nodeA"],
                               "payload_schema": 2}}],
            "mihomo": [
                {"token": self.TOKENS["mihomo_new"], "type": "node", "enabled": True,
                 "meta": {"owner": "pcc", "tag": "nodeB", "node": "nodeB",
                          "scope": "single-node"}},
                {"token": self.TOKENS["mihomo_old"], "type": "node", "enabled": True,
                 "meta": {"node": "nodeC", "format": "native"}},
            ],
            "sing-box": [{"token": self.TOKENS["sing_box"], "type": "node",
                          "enabled": True, "meta": {"tag": "all"}}],
            "hysteria2": [], "mihomo-all": [], "catmi": [],
        }

    def _fake_calls(self, records):
        def fake(method, path, body=None, timeout=20):
            if path == "/api/v1/health":
                return 200, {"status": "ok"}
            if path.startswith("/api/v1/shares?provider="):
                provider = path.rsplit("=", 1)[1]
                return 200, {"shares": records.get(provider, [])}
            raise AssertionError("unexpected " + path)
        return fake

    def _read(self, records, owner=None):
        with mock.patch.object(builtins, "_share_env",
                               return_value={"port": "9443", "token": "t"}), \
             mock.patch.object(builtins, "_share_call",
                               side_effect=self._fake_calls(records)), \
             mock.patch.object(builtins.os.path, "isfile", return_value=True):
            return builtins._read_shares(_noop, owner=owner)

    def test_owner_inference_new_and_legacy_records(self):
        rows = {r["share_id"]: r for r in self._read(self._records())}
        xr = rows[self.TOKENS["xray"]]
        self.assertEqual(xr["owner"], "xray")
        self.assertEqual(xr["node_id"], "nodeA")
        self.assertEqual(xr["protocol"], "xray")
        self.assertEqual(rows[self.TOKENS["mihomo_new"]]["owner"], "pcc")
        self.assertEqual(rows[self.TOKENS["mihomo_new"]]["node_id"], "nodeB")
        # 旧 PCC 记录: 没 owner 也没 tag -> 仍归 pcc
        self.assertEqual(rows[self.TOKENS["mihomo_old"]]["owner"], "pcc")
        self.assertEqual(rows[self.TOKENS["mihomo_old"]]["node_id"], "nodeC")
        self.assertEqual(rows[self.TOKENS["sing_box"]]["owner"], "sing-box")

    def test_owner_filter_returns_only_requested_owner(self):
        rows = self._read(self._records(), owner="pcc")
        self.assertEqual({r["share_id"] for r in rows},
                         {self.TOKENS["mihomo_new"], self.TOKENS["mihomo_old"]})
        self.assertTrue(all(r["owner"] == "pcc" for r in rows))
        self.assertEqual(self._read(self._records(), owner="xray")[0]["owner"], "xray")

    def test_missing_service_raises_instead_of_empty_success(self):
        with mock.patch.object(builtins, "_share_env",
                               return_value={"port": "9443", "token": ""}), \
             mock.patch.object(builtins.os.path, "isfile", return_value=True):
            with self.assertRaises(RuntimeError):
                builtins._read_shares(_noop)

    def test_health_failure_raises(self):
        with mock.patch.object(builtins, "_share_env",
                               return_value={"port": "9443", "token": "t"}), \
             mock.patch.object(builtins, "_share_call", return_value=(503, {})), \
             mock.patch.object(builtins.os.path, "isfile", return_value=True):
            with self.assertRaises(RuntimeError):
                builtins._read_shares(_noop)

    def test_single_provider_failure_raises(self):
        def fake(method, path, body=None, timeout=20):
            if path == "/api/v1/health":
                return 200, {"status": "ok"}
            if path == "/api/v1/shares?provider=mihomo":
                raise RuntimeError("provider boom")
            return 200, {"shares": []}
        with mock.patch.object(builtins, "_share_env",
                               return_value={"port": "9443", "token": "t"}), \
             mock.patch.object(builtins, "_share_call", side_effect=fake), \
             mock.patch.object(builtins.os.path, "isfile", return_value=True):
            with self.assertRaises(RuntimeError) as cm:
                builtins._read_shares(_noop)
        self.assertIn("mihomo", str(cm.exception))


class ShareCreateManageTests(unittest.TestCase):
    def test_share_create_rejects_permanent_or_unlimited(self):
        calls = []

        def fake(method, path, body=None, timeout=20):
            calls.append((method, path, body))
            return 201, {"token": "tok", "expires_at": 1}

        with mock.patch.object(builtins, "_share_call", side_effect=fake):
            for body in ({"ttl": 0, "max_uses": 1}, {"ttl": 24, "max_uses": 0},
                         {"ttl": -1, "max_uses": 1}):
                with self.subTest(body=body):
                    with self.assertRaises(RuntimeError):
                        builtins.BUILTINS["share.create"]({
                            "provider": "xray", "content": "vless://x@198.51.100.10:443#A",
                            "type": "node", "meta": {"node": "A"}, **body},
                            _noop, _noop)
        self.assertEqual(calls, [])

    def test_share_create_sets_owner_and_positive_ttl(self):
        calls = []

        def fake(method, path, body=None, timeout=20):
            calls.append(body)
            return 201, {"token": "tok"}

        with mock.patch.object(builtins, "_share_call", side_effect=fake):
            res = builtins.BUILTINS["share.create"]({
                "provider": "xray", "content": "vless://x@198.51.100.10:443#A",
                "type": "node", "ttl": 24, "max_uses": 3,
                "meta": {"node": "A", "tag": "A", "scope": "single-node"}},
                _noop, _noop)
        self.assertTrue(res["ok"])
        self.assertEqual(calls[0]["ttl"], 24 * 3600)
        self.assertEqual(calls[0]["max_uses"], 3)
        self.assertEqual(calls[0]["meta"]["owner"], "pcc")

    def test_regenerate_uses_atomic_rotate_and_never_reads_content(self):
        token = "a" * 32
        new_token = "e" * 32
        calls = []
        logs = []

        def fake(method, path, body=None, timeout=20):
            calls.append((method, path, body))
            if method == "POST" and path == f"/api/v1/shares/{token}/rotate?provider=xray":
                return 200, {"token": new_token, "expires_at": 1790000000,
                             "max_uses": 5, "used_count": 2}
            raise AssertionError("unexpected call: %s %s" % (method, path))

        with mock.patch.object(builtins, "_share_call", side_effect=fake):
            res = builtins.BUILTINS["share.manage"]({
                "op": "regenerate", "share_id": token, "provider": "xray"},
                lambda stream, line: logs.append(str(line)), _noop)
        self.assertTrue(res["ok"])
        self.assertEqual(res["new_token"], new_token)
        self.assertEqual(calls, [("POST", f"/api/v1/shares/{token}/rotate?provider=xray", None)])
        # 日志里不得出现完整 token
        self.assertNotIn(token, "".join(logs))
        self.assertNotIn(new_token, "".join(logs))


class LiveEndpointTests(unittest.TestCase):
    def setUp(self):
        from pcc.config import CONFIG
        self._old_role = CONFIG.role
        CONFIG.role = "server"
        self.addCleanup(lambda: setattr(CONFIG, "role", self._old_role))
        self.db = _FakeDB()

    def test_live_failure_is_not_fake_success(self):
        def boom(*_a, **_k):
            raise RuntimeError("share service down")

        with mock.patch.dict(builtins.BUILTINS, {"share.list": boom}), \
             mock.patch.object(api_share_live, "_share_port", return_value="9443"):
            app = _app(api_share_live.register, self.db)
            resp = app.handle(_request("GET", "/api/shares/live"))
        self.assertEqual(resp.status, 200)
        self.assertFalse(resp.body["ok"])
        self.assertFalse(resp.body["service_ok"])
        self.assertEqual(resp.body["shares"], [])
        self.assertIn("share service down", resp.body["error"])

    def test_live_success_exposes_owner(self):
        items = [
            {"share_id": "t1", "provider": "xray", "owner": "pcc", "type": "node",
             "url": "/share/t1", "state": "active", "meta": {"node": "A"}},
            {"share_id": "t2", "provider": "mihomo", "owner": "mihomo", "type": "node",
             "url": "/share/t2", "state": "active", "meta": {"tag": "B"}},
        ]
        with mock.patch.dict(builtins.BUILTINS,
                             {"share.list": lambda *_a, **_k: {"shares": items}}), \
             mock.patch.object(api_share_live, "_share_port", return_value="9443"):
            app = _app(api_share_live.register, self.db)
            resp = app.handle(_request("GET", "/api/shares/live",
                                       query={"provider": ["xray"]}))
        self.assertTrue(resp.body["ok"])
        self.assertEqual([s["owner"] for s in resp.body["shares"]], ["pcc"])

    def test_live_action_rejects_zero_ttl_and_zero_max_uses(self):
        from pcc.util import ApiError
        for body in ({"op": "set_max_uses", "token": "t1", "provider": "xray", "max_uses": 0},
                     {"op": "set_ttl", "token": "t1", "provider": "xray", "ttl_hours": 0},
                     {"op": "set_max_uses", "token": "t1", "provider": "xray", "max_uses": -1}):
            with self.subTest(body=body), \
                 mock.patch.object(builtins, "_share_call") as call:
                app = _app(api_share_live.register, self.db)
                with self.assertRaises(ApiError) as cm:
                    app.handle(_request("POST", "/api/shares/live/action", body=body))
                self.assertEqual(cm.exception.status, 400)
                self.assertFalse(call.called)


class FormatAndAggregateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-share-sec-")
        self._env = {}
        for key in ("PCC_CONTENT_XRAY_DIR", "PCC_CONTENT_MIHOMO_DIR",
                    "PCC_CONTENT_SING_BOX_DIR", "PCC_CONTENT_HYSTERIA2_NODES"):
            self._env[key] = os.environ.get(key)
            os.environ.pop(key, None)

    def tearDown(self):
        for key, val in self._env.items():
            if val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = val
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _write(self, rel: str, text: str):
        path = os.path.join(self.tmp, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return path

    def test_hy2_format_is_json_and_content_type_agrees(self):
        self._write("hy2/nodes/n1/client.yaml",
                    "proxies:\n  - name: HY2-1\n    type: hysteria2\n"
                    "    server: 198.51.100.10\n    port: 443\n    password: pw\n"
                    "server: 198.51.100.10:443\nauth: pw\n")
        os.environ["PCC_CONTENT_HYSTERIA2_NODES"] = os.path.join(self.tmp, "hy2", "nodes")
        res = sub_content.content_for("hysteria2")
        self.assertTrue(res["available"])
        self.assertEqual(res["format"], "hy2-client-json")
        doc = json.loads(res["content"])
        self.assertEqual(doc["format"], "hy2-client-json")
        self.assertEqual(subscriptions._content_type(res["format"]),
                         "application/json; charset=utf-8")
        self.assertEqual(node_shares._CHANNEL_TYPES["hysteria2"],
                         "application/json; charset=utf-8")

    def test_mihomo_all_includes_xray_xhttp_and_dedups_singbox_all(self):
        for sub in ("xray/out", "mihomo/out", "sb/out"):
            os.makedirs(os.path.join(self.tmp, sub), exist_ok=True)
        os.environ["PCC_CONTENT_XRAY_DIR"] = os.path.join(self.tmp, "xray")
        os.environ["PCC_CONTENT_MIHOMO_DIR"] = os.path.join(self.tmp, "mihomo")
        os.environ["PCC_CONTENT_SING_BOX_DIR"] = os.path.join(self.tmp, "sb")
        os.environ["PCC_CONTENT_HYSTERIA2_NODES"] = os.path.join(self.tmp, "hy2", "nodes")
        self._write("xray/out/vless-xhttp-01.yaml",
                    "proxies:\n  - name: XHTTP-01\n    type: vless\n"
                    "    server: 198.51.100.10\n    port: 443\n"
                    "    uuid: 11111111-1111-1111-1111-111111111111\n"
                    "    network: xhttp\n    tls: true\n"
                    "    servername: example.com\n")
        self._write("sb/out/sb_client-01.yaml",
                    "proxies:\n  - name: SB-01\n    type: vless\n"
                    "    server: 198.51.100.11\n    port: 443\n"
                    "    uuid: 22222222-2222-2222-2222-222222222222\n")
        self._write("sb/out/sb_client-all.yaml",
                    "proxies:\n  - name: SB-01\n    type: vless\n"
                    "    server: 198.51.100.11\n    port: 443\n"
                    "    uuid: 22222222-2222-2222-2222-222222222222\n"
                    "  - name: SB-02\n    type: vless\n"
                    "    server: 198.51.100.12\n    port: 443\n"
                    "    uuid: 33333333-3333-3333-3333-333333333333\n")
        res = sub_content.content_for("mihomo-all")
        self.assertTrue(res["available"], res.get("reason"))
        names = [s["name"] for s in res["node_sources"]]
        self.assertIn("XHTTP-01", names)
        self.assertIn("SB-01", names)
        self.assertIn("SB-02", names)
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(names.count("SB-01"), 1)
        self.assertFalse(any(s.get("name", "").startswith("SB-01 (")
                             for s in res["node_sources"]))
        self.assertEqual(sum(1 for s in res["node_sources"] if s["kernel"] == "xray"), 1)
        self.assertEqual(sum(1 for s in res["node_sources"] if s["kernel"] == "sing-box"), 2)


class AccessLogRedactionTests(unittest.TestCase):
    def test_sub_and_share_tokens_are_redacted(self):
        tok = "A" * 43
        self.assertEqual(web._log_safe_path(f"/sub/{tok}"), "/sub/<redacted>")
        self.assertEqual(web._log_safe_path(f"/sub/{tok}/mihomo"),
                         "/sub/<redacted>/mihomo")
        self.assertEqual(web._log_safe_path("/share/" + "b" * 32),
                         "/share/<redacted>")
        self.assertNotIn(tok, web._log_safe_path(f"/pcc/sub/{tok}"))


if __name__ == "__main__":
    unittest.main()
