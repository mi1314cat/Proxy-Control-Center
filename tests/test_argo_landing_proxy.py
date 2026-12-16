"""建节点挂 Argo 后的 landing 登记（API 编排层）。

打桩：假内核字段表/create/nodes + 假 tunnel.attach + 假 landing 运行态；
不装 Argo、不起真实服务、不碰 /opt。
"""
from __future__ import annotations

import copy
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc import (argo_attach, kernelcli, landing, node_schema, tunnel)  # noqa: E402
from pcc.config import CONFIG  # noqa: E402
from pcc.db import Database  # noqa: E402

CAPS_OK = {"commands": {
    "server.node.schema": {"supported": True},
    "server.node.create.params": {"supported": True},
}}

XRAY_SCHEMA = {
    "kernel": "xray", "proto": "vless", "protocol_label": "VLESS",
    "presets": [
        {"id": "4", "label": "④ CDN 友好 · XHTTP + TLS",
         "params": {"transport": "xhttp", "security": "tls", "enh": "none"}},
    ],
    "fields": [
        {"name": "preset", "label": "预置档", "type": "enum",
         "values": ["4"], "default": "4", "group": "preset"},
        {"name": "transport", "label": "传输", "type": "enum",
         "values": ["xhttp"], "default": "xhttp", "group": "transport",
         "derived": True},
        {"name": "security", "label": "安全层", "type": "enum",
         "values": ["tls"], "default": "tls", "group": "security",
         "derived": True},
        {"name": "enh", "label": "加密增强", "type": "text",
         "default": "none", "group": "advanced", "derived": True},
        {"name": "path", "label": "路径", "type": "path", "default": "/",
         "group": "transport"},
        {"name": "port", "label": "监听端口", "type": "port",
         "default": None, "group": "basic"},
    ],
    "meta": {"schema_version": 1},
}


class _Auth:
    def authenticate_user(self, req):
        req.ctx["user"] = {"id": 1, "username": "tester", "role": "admin"}
        return req.ctx["user"]

    def require_admin(self, req):
        return None

    def check_csrf(self, req):
        return None


class ApiBase(unittest.TestCase):
    schema = XRAY_SCHEMA

    def setUp(self):
        self._old_data = CONFIG.data_dir
        self._old_role = CONFIG.role
        CONFIG.data_dir = tempfile.mkdtemp(prefix="pcc-argo-landing-")
        self.node_cert = os.path.join(CONFIG.data_dir, "node.example.com.crt")
        with open(self.node_cert, "w", encoding="utf-8") as fh:
            fh.write("test-pin\n")
        CONFIG.role = "server"
        self.db = Database(os.path.join(CONFIG.data_dir, "pcc.db"))
        self.db.init()
        landing.reset()
        self.addCleanup(landing.reset)
        self.addCleanup(lambda: setattr(CONFIG, "data_dir", self._old_data))
        self.addCleanup(lambda: setattr(CONFIG, "role", self._old_role))

        self.calls = []
        self.created_payload = {}
        self.node_entry = {}
        self.attach_ok = True
        self.attach_calls = []
        self._call = kernelcli.call
        self._caps = kernelcli.capabilities
        node_schema.invalidate()
        kernelcli.capabilities = lambda project, *a, **k: copy.deepcopy(CAPS_OK)
        kernelcli.call = self._fake_kernel

        def _attach(*, node, project, tunnel_name="", host="", timeout=None):
            self.attach_calls.append({"node": node, "project": project,
                                      "tunnel": tunnel_name, "host": host})
            return ({"ok": True, "host": "tunnel.example.com"} if self.attach_ok
                    else {"ok": False, "message": "argo refused"})

        p1 = mock.patch.object(tunnel, "attach", side_effect=_attach)
        p1.start()
        self.addCleanup(p1.stop)
        p2 = mock.patch.object(landing, "tunnel_origin_port",
                               return_value=(18080, ""))
        p2.start()
        self.addCleanup(p2.stop)
        # landing.status() 只需看到 running/port；不真的 bind 端口
        landing._srv = object()
        landing._port = 18080
        landing._port_meta = {"requested": 18080, "bound": 18080,
                              "fallback_used": False, "occupied_by": None,
                              "port_source": "settings"}

    def tearDown(self):
        kernelcli.call = self._call
        kernelcli.capabilities = self._caps
        node_schema.invalidate()

    def _fake_kernel(self, project, *args, **kw):
        self.calls.append(args)
        if "schema" in args:
            return {"ok": True, "code": "OK", "data": copy.deepcopy(self.schema)}
        if "nodes" in args:
            return {"ok": True, "code": "OK",
                    "data": {"node_count": 1, "nodes": [copy.deepcopy(self.node_entry)]}}
        if "create" in args:
            payload = {}
            if "--params" in args:
                payload = json.loads(args[list(args).index("--params") + 1])
            self.created_payload = dict(payload)
            self.node_entry = {
                "id": "x-vless01-cdn", "tag": "x-vless01-cdn", "port": 30001,
                "security": "tls", "path": str(payload.get("path") or ""),
                "sni": "node.example.com",
            }
            return {"ok": True, "code": "OK", "message": "created",
                    "data": {"node": "x-vless01-cdn", "protocol": "vless",
                             "port": 30001, "transport": "xhttp", "security": "tls",
                             "effective": {"transport": "xhttp", "security": "tls",
                                           "enh": "none",
                                           "cert": self.node_cert,
                                           "path": payload.get("path") or None}}}
        return {"ok": True, "code": "OK", "data": {}}

    def call(self, body):
        from pcc import api_install
        from pcc.util import ApiError
        from pcc.web import App, Request, Router

        ctx = type("Ctx", (), {"db": self.db, "hub": None, "reg": None,
                               "cfg": None, "probes": {}})()
        router = Router()
        api_install.register(router, ctx)
        app = App(router, None)
        app.auth = _Auth()
        req = Request()
        req.method = "POST"
        req.path = "/api/nodes/create"
        req.query = {}
        req.body = json.dumps(body).encode("utf-8")
        req.headers = {"content-type": "application/json"}
        req.ctx = {"user": {"username": "tester", "role": "admin"}, "csrf": True}
        req.client_ip = "127.0.0.1"
        try:
            resp = app.handle(req)
        except ApiError as e:
            return e.status, {"error": {"code": e.code, "message": e.message,
                                        "detail": e.detail}}
        return getattr(resp, "status", 200), resp.body

    def get_proxies(self):
        from pcc.web import App, Request, Router

        ctx = type("Ctx", (), {"db": self.db, "hub": None, "reg": None,
                               "cfg": None, "probes": {}})()
        router = Router()
        landing.register(router, ctx)
        app = App(router, None)
        app.auth = _Auth()
        req = Request()
        req.method = "GET"
        req.path = "/api/landing/proxies"
        req.query = {}
        req.body = b""
        req.headers = {}
        req.ctx = {"user": {"username": "tester", "role": "admin"}, "csrf": True}
        req.client_ip = "127.0.0.1"
        resp = app.handle(req)
        return getattr(resp, "status", 200), resp.body


class CreateWithArgoLandingTests(ApiBase):
    def test_auto_path_is_used_and_registered(self):
        status, body = self.call({
            "project": "xray", "proto": "vless", "params": {"preset": "4"},
            "attach_argo": {"host": "tunnel.example.com"},
        })
        self.assertEqual(status, 200, body)
        path = self.created_payload.get("path")
        self.assertTrue(path and path.startswith("/") and path != "/", path)
        self.assertTrue(body["argo"]["ok"])
        self.assertTrue(body["argo"]["ready"], body["argo"])
        self.assertTrue(body["argo"]["landing"]["registered"])
        self.assertEqual(body["argo"]["landing"]["source"], "nodes")
        table = landing.proxies(self.db)
        self.assertEqual(list(table), [path])
        self.assertEqual(table[path]["port"], 30001)
        self.assertEqual(table[path]["scheme"], "https")
        self.assertEqual(table[path]["sni"], "node.example.com")
        self.assertEqual(table[path]["node"], "x-vless01-cdn")

    def test_root_path_user_input_is_replaced(self):
        status, body = self.call({
            "project": "xray", "proto": "vless",
            "params": {"preset": "4", "path": "/"},
            "attach_argo": {"host": "tunnel.example.com"},
        })
        self.assertEqual(status, 200, body)
        self.assertNotEqual(self.created_payload.get("path"), "/")
        self.assertTrue(body["argo"]["ready"])

    def test_no_path_schema_does_not_register_and_says_why(self):
        self.schema = copy.deepcopy(XRAY_SCHEMA)
        self.schema["fields"] = [f for f in self.schema["fields"]
                                 if f["name"] != "path"]
        status, body = self.call({
            "project": "xray", "proto": "vless", "params": {"preset": "4"},
            "attach_argo": {"host": "tunnel.example.com"},
        })
        self.assertEqual(status, 200, body)
        self.assertTrue(body["argo"]["ok"], "节点照建、Argo 照挂")
        self.assertFalse(body["argo"]["ready"], "没有 path 就不能说就绪")
        self.assertFalse(body["argo"]["landing"]["registered"])
        self.assertIn("未登记", body["argo"]["landing"]["reason"])
        self.assertEqual(landing.proxies(self.db), {})

    def test_attach_failure_does_not_register(self):
        self.attach_ok = False
        status, body = self.call({
            "project": "xray", "proto": "vless", "params": {"preset": "4"},
            "attach_argo": {"host": "tunnel.example.com"},
        })
        self.assertEqual(status, 200, body)
        self.assertFalse(body["argo"]["ok"])
        self.assertFalse(body["argo"]["ready"])
        self.assertFalse(body["argo"]["landing"]["registered"])
        self.assertEqual(landing.proxies(self.db), {})

    def test_audit_redacts_generated_path(self):
        status, body = self.call({
            "project": "xray", "proto": "vless", "params": {"preset": "4"},
            "attach_argo": {"host": "tunnel.example.com"},
        })
        self.assertEqual(status, 200, body)
        rows = self.db.q("SELECT detail FROM audit WHERE action='nodes.custom.create'")
        blob = " ".join(str(r["detail"] or "") for r in rows)
        details = [json.loads(r["detail"]) for r in rows if r["detail"]]
        self.assertTrue(any((d.get("params") or {}).get("path") == "***"
                            for d in details))
        self.assertNotIn(self.created_payload["path"], blob)

    def test_get_proxies_route_is_read_only_listing(self):
        self.call({"project": "xray", "proto": "vless", "params": {"preset": "4"},
                   "attach_argo": {"host": "tunnel.example.com"}})
        status, body = self.get_proxies()
        self.assertEqual(status, 200, body)
        self.assertEqual(body["ok"], True)
        self.assertEqual(body["count"], 1)
        self.assertIn(self.created_payload["path"], body["proxies"])


if __name__ == "__main__":
    unittest.main()
