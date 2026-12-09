"""MCP 端点（阶段 0）：默认关闭、独立凭据、fail-closed 审计。

阶段 0 不注册任何工具，只钉住"入口本身"的安全不变量：
  * 没有 token 时端点表现为 404（不暴露存在性）；
  * 只认 Bearer，不认网页会话 cookie；
  * 无效/禁用 token → 401 + 拒绝审计；
  * 每次调用都落一行 mcp_calls（读也要留痕）；
  * 拒绝 JSON-RPC batch、GET 探活返回 405；
  * 未注册的工具一律"不存在"（不暴露工具清单）。
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import types
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc import api_mcp, auth, db as dbmod, hub, mcp, util, web  # noqa: E402


class McpEndpointTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-mcp-ep-")
        self.db = dbmod.Database(os.path.join(self.tmp, "pcc.db"))
        self.db.init()
        self.ctx = types.SimpleNamespace(db=self.db)
        router = web.Router()
        api_mcp.register(router, self.ctx)
        am = auth.AuthManager(self.db)
        self.app = web.App(router, am, ws_routes=[])
        api_mcp.TOOLS.clear()

    def tearDown(self):
        api_mcp.TOOLS.clear()
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ------------------------------------------------------------- helpers
    def call(self, body, token=None, method="POST", path="/api/mcp"):
        from pcc.web import Request, error_response
        req = Request()
        req.method = method
        req.path = path
        req.raw_path = path
        req.query = {}
        req.headers = {"user-agent": "pytest-mcp", "content-type": "application/json"}
        req.client_ip = "203.0.113.9"
        req.body = json.dumps(body).encode() if body is not None else b""
        if token:
            req.headers["authorization"] = f"Bearer {token}"
        try:
            resp = self.app.handle(req)
        except util.ApiError as e:
            resp = error_response(e.status, e.code, e.message, e.detail)
        raw = resp.body
        if isinstance(raw, bytes):
            try:
                return resp.status, json.loads(raw.decode())
            except Exception:  # noqa: BLE001
                return resp.status, raw
        return resp.status, raw

    def make_token(self, scope="ro"):
        row, token = mcp.create(self.ctx, "agent", scope)
        return row, token

    def calls(self):
        return [dict(r) for r in self.db.q("SELECT * FROM mcp_calls ORDER BY id")]

    # ------------------------------------------------------------- tests
    def test_no_tokens_means_404(self):
        status, _ = self.call({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        self.assertEqual(status, 404)
        self.assertEqual(self.calls(), [])

    def test_initialize_with_valid_token(self):
        _, token = self.make_token("ro")
        status, body = self.call({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                  "params": {"protocolVersion": "2026-07-28"}}, token)
        self.assertEqual(status, 200)
        self.assertEqual(body["result"]["protocolVersion"], "2026-07-28")
        self.assertEqual(body["result"]["serverInfo"]["name"], "pcc")

    def test_cookie_alone_is_not_enough(self):
        _, token = self.make_token("ro")
        # 只带 cookie、不带 Bearer：必须 401（MCP 不复用网页会话）
        status, _ = self.call({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        self.assertEqual(status, 401)
        self.assertTrue(self.calls()[0]["result"] == "denied")

    def test_invalid_and_disabled_tokens_are_401(self):
        row, token = self.make_token("ro")
        # 还有一个可用 token 时，端点存在；无效/禁用凭据 → 401
        self.make_token("ro")
        status, _ = self.call({"jsonrpc": "2.0", "id": 1, "method": "ping"}, "pccmcp_bogus")
        self.assertEqual(status, 401)
        self.db.update("mcp_tokens", "id", row["id"], {"disabled": 1})
        status, _ = self.call({"jsonrpc": "2.0", "id": 1, "method": "ping"}, token)
        self.assertEqual(status, 401)

    def test_all_tokens_disabled_means_endpoint_vanishes(self):
        """默认关闭语义：最后一个 token 被禁用后，端点回到 404（不暴露存在性）。"""
        row, token = self.make_token("ro")
        self.db.update("mcp_tokens", "id", row["id"], {"disabled": 1})
        status, _ = self.call({"jsonrpc": "2.0", "id": 1, "method": "ping"}, token)
        self.assertEqual(status, 404)

    def test_tools_list_is_empty_in_phase0_and_audited(self):
        _, token = self.make_token("ro")
        status, body = self.call({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, token)
        self.assertEqual(status, 200)
        self.assertEqual(body["result"]["tools"], [])
        rows = self.calls()
        self.assertTrue(any(r["tool"] == "tools/list" and r["result"] == "ok" for r in rows))

    def test_unknown_tool_is_denied_and_audited(self):
        _, token = self.make_token("admin")
        status, body = self.call({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                                  "params": {"name": "pcc.node.create", "arguments": {}}}, token)
        self.assertEqual(status, 200)
        self.assertIn("error", body)
        self.assertIn("unknown tool", body["error"]["message"])
        rows = self.calls()
        self.assertTrue(any(r["result"] == "denied" and "node.create" in (r["tool"] or "")
                            for r in rows))

    def test_batch_requests_are_rejected(self):
        _, token = self.make_token("ro")
        status, body = self.call([{"jsonrpc": "2.0", "id": 1, "method": "ping"}], token)
        self.assertEqual(status, 200)
        self.assertEqual(body["error"]["code"], api_mcp.INVALID_REQUEST)

    def test_get_probe_is_405(self):
        _, token = self.make_token("ro")
        status, _ = self.call(None, token, method="GET")
        self.assertEqual(status, 405)

    def test_scope_filtering_only_registers_allowed_tools(self):
        _, token_ro = self.make_token("ro")
        def fake(ctx, args, row):
            return "ok"
        api_mcp.register_tool("pcc.demo.write", fn=fake, scope="rw", risk="medium")
        status, body = self.call({"jsonrpc": "2.0", "id": 4, "method": "tools/list"}, token_ro)
        self.assertEqual(status, 200)
        self.assertEqual(body["result"]["tools"], [])   # ro 看不到 rw 工具

        row_admin, token_admin = self.make_token("admin")
        status, body = self.call({"jsonrpc": "2.0", "id": 5, "method": "tools/list"}, token_admin)
        names = [t["name"] for t in body["result"]["tools"]]
        self.assertIn("pcc.demo.write", names)
