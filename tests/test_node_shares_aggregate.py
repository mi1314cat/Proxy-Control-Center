"""多节点 / 全部节点分享 + `mihomo-all` 通道分享的契约测试。

重点：
  * `POST /api/node-shares` 支持 `all:true` 与 `node_ids`，返回一条聚合分享
    （不是每个节点一条链接），scope / node_count 正确；
  * 内容来自 `sub_content` 的真实聚合产物：xray 的 URI 列表与 mihomo YAML 各自过滤，
    mihomo YAML 不会把别的内核节点塞进来；
  * TTL / 次数仍必须 > 0；审计不写 token / URL / 内容；
  * `POST /api/sub-content/shares` 发布 `mihomo-all`（Mihomo 总配置）并如实报告不可用。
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

from pcc import sub_content  # noqa: E402

try:
    import yaml as _yaml  # noqa: F401
    _HAVE_YAML = True
except ImportError:  # pragma: no cover
    _HAVE_YAML = False

ENV_KEYS = ("PCC_CONTENT_XRAY_DIR", "PCC_CONTENT_MIHOMO_DIR",
            "PCC_CONTENT_SING_BOX_DIR", "PCC_CONTENT_HYSTERIA2_NODES")

XRAY_SHARE = (
    "vless://11111111-1111-1111-1111-111111111111@198.51.100.10:443?encryption=none#n1\n"
    "vless://22222222-2222-2222-2222-222222222222@198.51.100.10:443?encryption=none#n2\n"
)
XRAY_YAML = """proxies:
  - name: n1
    type: vless
    server: 198.51.100.10
    port: 443
    uuid: 11111111-1111-1111-1111-111111111111
  - name: n2
    type: vless
    server: 198.51.100.10
    port: 443
    uuid: 22222222-2222-2222-2222-222222222222
"""
MIHOMO_YAML = """proxies:
  - name: mihomo-only
    type: trojan
    server: 198.51.100.10
    port: 8443
    password: example-password
"""


class _FakeDB:
    def __init__(self, rows):
        self.rows = rows
        self.audits: list[dict] = []

    def q(self, sql, args=()):
        if "FROM nodes" not in sql:
            return []
        if "id IN" in sql:
            ids = set(args[1:])
            return [r for r in self.rows
                    if r.get("project_id") == args[0] and r.get("id") in ids]
        return [r for r in self.rows if r.get("project_id") == args[0]]

    def q1(self, sql, args=()):
        return (self.q(sql, args) or [None])[0]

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


def _request(method, path, body=None):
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


class _ShareServiceStub:
    def __init__(self):
        self.calls: list[dict] = []

    def __call__(self, params, log_cb, progress_cb):
        self.calls.append(dict(params))
        n = len(self.calls)
        return {"ok": True, "token": f"tok{n}", "url": f"/share/tok{n}",
                "provider": params.get("provider"),
                "response": {"expires_at": 1790000000 + n,
                             "max_uses": params["max_uses"]}}


@unittest.skipUnless(_HAVE_YAML, "缺 PyYAML：mihomo 聚合分享测试需要 YAML 解析")
class AggregateShareApiTests(unittest.TestCase):
    def setUp(self):
        from pcc.config import CONFIG
        self.CONFIG = CONFIG
        self._role = CONFIG.role
        CONFIG.role = "server"
        self.addCleanup(lambda: setattr(self.CONFIG, "role", self._role))
        self.tmp = tempfile.mkdtemp(prefix="pcc-node-share-agg-")
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, True))
        self._env = {k: os.environ.pop(k, None) for k in ENV_KEYS}
        self.addCleanup(self._restore_env)
        sub_content._cache.clear()
        self.addCleanup(sub_content._cache.clear)

        dirs = {k: os.path.join(self.tmp, k) for k in
                ("xray", "mihomo", "sing-box", "hysteria2")}
        for d in dirs.values():
            os.makedirs(os.path.join(d, "out"), exist_ok=True)
        os.makedirs(os.path.join(dirs["hysteria2"], "nodes"), exist_ok=True)
        os.environ["PCC_CONTENT_XRAY_DIR"] = dirs["xray"]
        os.environ["PCC_CONTENT_MIHOMO_DIR"] = dirs["mihomo"]
        os.environ["PCC_CONTENT_SING_BOX_DIR"] = dirs["sing-box"]
        os.environ["PCC_CONTENT_HYSTERIA2_NODES"] = os.path.join(
            dirs["hysteria2"], "nodes")
        with open(os.path.join(dirs["xray"], "out", "xray_share.txt"),
                  "w", encoding="utf-8") as fh:
            fh.write(XRAY_SHARE)
        with open(os.path.join(dirs["xray"], "out", "xray-client-01.yaml"),
                  "w", encoding="utf-8") as fh:
            fh.write(XRAY_YAML)
        with open(os.path.join(dirs["mihomo"], "out", "m_client-01.yaml"),
                  "w", encoding="utf-8") as fh:
            fh.write(MIHOMO_YAML)

        self.rows = [
            {"id": "n1", "host_id": "h1", "project_id": "xray", "role": "server",
             "node_key": "n1.json", "name": "n1", "protocol": "vless",
             "transport": "xhttp", "security": "tls", "port": 443},
            {"id": "n2", "host_id": "h1", "project_id": "xray", "role": "server",
             "node_key": "n2.json", "name": "n2", "protocol": "vless",
             "transport": "ws", "security": "tls", "port": 443},
            {"id": "m1", "host_id": "h1", "project_id": "mihomo", "role": "server",
             "node_key": "mihomo-only", "name": "mihomo-only", "protocol": "trojan",
             "transport": "ws", "security": "tls", "port": 8443},
        ]
        self.db = _FakeDB(self.rows)
        self.stub = _ShareServiceStub()
        self._patch = mock.patch.dict(
            __import__("pcc.builtins", fromlist=["BUILTINS"]).BUILTINS,
            {"share.create": self.stub})
        self._patch.start()
        self.addCleanup(self._patch.stop)
        self._share_env_patch = mock.patch(
            "pcc.builtins._share_env", return_value={"port": "9443"})
        self._share_env_patch.start()
        self.addCleanup(self._share_env_patch.stop)

    def _restore_env(self):
        for key, val in self._env.items():
            if val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = val

    def _post(self, path, body):
        from pcc import api_system
        from pcc.util import ApiError
        from pcc.web import App, Router
        ctx = type("Ctx", (), {"db": self.db, "hub": None, "reg": None,
                               "cfg": None, "probes": {}})()
        router = Router()
        api_system.register(router, ctx)
        app = App(router, None)
        app.auth = _Auth()
        try:
            resp = app.handle(_request("POST", path, body))
        except ApiError as e:
            return e.status, {"error": {"code": e.code, "message": str(e),
                                        "detail": e.detail}}
        return getattr(resp, "status", 200), resp.body

    # ------------------------------------------------------------ aggregate
    def test_all_scope_builds_one_aggregate_per_format_from_real_products(self):
        status, body = self._post("/api/node-shares", {
            "project": "xray", "all": True,
            "formats": ["native", "mihomo"], "ttl_hours": 24, "max_uses": 1,
        })
        self.assertEqual(status, 200, body)
        self.assertEqual(body["scope"], "all")
        self.assertEqual(body["node_count"], 2)
        self.assertEqual(body["node"], "全部 2 个节点")
        self.assertEqual([s["format"] for s in body["shares"]],
                         ["native", "mihomo"])
        self.assertEqual([s["label"] for s in body["shares"]],
                         ["Xray URI 列表", "Mihomo YAML"])
        native, mihomo = self.stub.calls
        self.assertEqual(native["provider"], "xray")
        self.assertEqual(native["type"], "node")
        self.assertEqual(native["ttl"], 24)
        self.assertEqual(native["max_uses"], 1)
        self.assertEqual(native["content_type"], "text/plain; charset=utf-8")
        self.assertIn("#n1", native["content"])
        self.assertIn("#n2", native["content"])
        self.assertEqual(native["meta"]["scope"], "all-nodes")
        self.assertEqual(mihomo["content_type"], "text/yaml; charset=utf-8")
        self.assertIn("name: n1", mihomo["content"])
        self.assertIn("name: n2", mihomo["content"])
        self.assertNotIn("mihomo-only", mihomo["content"],
                         "xray 的 Mihomo 分享不能把 Mihomo 内核的节点带进来")
        # 审计只留元数据
        dumped = json.dumps(self.db.audits, ensure_ascii=False)
        for leaked in ("tok1", "/share/tok", "vless://", "mihomo-only"):
            self.assertNotIn(leaked, dumped)

    def test_node_ids_subset_filters_native_and_mihomo(self):
        status, body = self._post("/api/node-shares", {
            "project": "xray", "node_ids": ["n2"],
            "formats": ["native", "mihomo"],
        })
        self.assertEqual(status, 200, body)
        self.assertEqual(body["scope"], "node")
        self.assertEqual(body["node_count"], 1)
        self.assertEqual(body["node"], "已选 1 个节点")
        native, mihomo = self.stub.calls
        self.assertIn("#n2", native["content"])
        self.assertNotIn("#n1", native["content"])
        self.assertIn("name: n2", mihomo["content"])
        self.assertNotIn("name: n1", mihomo["content"])

    def test_ttl_zero_is_400_and_never_calls_share_service(self):
        status, body = self._post("/api/node-shares", {
            "project": "xray", "all": True, "ttl_hours": 0,
        })
        self.assertEqual(status, 400, body)
        self.assertIn("必须大于 0", body["error"]["message"])
        self.assertEqual(self.stub.calls, [])

    def test_unknown_node_id_is_400(self):
        status, body = self._post("/api/node-shares", {
            "project": "xray", "node_ids": ["nope"],
        })
        self.assertEqual(status, 400, body)
        self.assertIn("不存在或不属于", body["error"]["message"])
        self.assertEqual(self.stub.calls, [])

    # ------------------------------------------------------------ channel
    def test_mihomo_all_channel_share_uses_sub_content_and_chinese_label(self):
        status, body = self._post("/api/sub-content/shares", {
            "channel": "mihomo-all", "ttl_hours": 24, "max_uses": 1,
        })
        self.assertEqual(status, 200, body)
        self.assertEqual(body["label"], "Mihomo 总配置（四内核合集）")
        self.assertEqual(body["shares"][0]["format"], "mihomo-all")
        self.assertEqual(body["shares"][0]["label"], "Mihomo 总配置（四内核合集）")
        call = self.stub.calls[0]
        self.assertEqual(call["provider"], "mihomo-all")
        self.assertEqual(call["content_type"], "text/yaml; charset=utf-8")
        self.assertIn("# PCC mihomo 聚合订阅", call["content"])
        self.assertIn("name: n1", call["content"])
        self.assertIn("name: mihomo-only", call["content"])
        dumped = json.dumps(self.db.audits, ensure_ascii=False)
        for leaked in ("tok1", "/share/tok", "proxies:"):
            self.assertNotIn(leaked, dumped)
        self.assertEqual(self.db.audits[0]["action"], "content.share_create")

    def test_mihomo_all_is_registered_as_a_share_provider(self):
        from pcc import builtins
        self.assertIn("mihomo-all", builtins.SHARE_PROVIDERS)

    def test_unavailable_channel_is_409_and_does_not_create_a_fake_share(self):
        status, body = self._post("/api/sub-content/shares", {
            "channel": "sing-box", "ttl_hours": 24, "max_uses": 1,
        })
        self.assertEqual(status, 409, body)
        self.assertEqual(body["error"]["code"], "share_content_unavailable")
        self.assertTrue(body["error"]["message"])
        self.assertEqual(self.stub.calls, [])


if __name__ == "__main__":
    unittest.main()
