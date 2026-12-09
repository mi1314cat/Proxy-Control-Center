"""MCP 只读工具（阶段 1）：字段白名单 / 上限 / 权限裁剪。

安全设计要点：
  * 节点/内核只回白名单字段，不回安装路径、配置原文、证书私钥；
  * limit 有硬上限（<=200）；
  * 审计查询默认只看自己这个 token，全量要 admin scope；
  * 工具对 scope 的可见性由注册表裁剪（ro token 看不到写工具）。
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
import types
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc import api_mcp, auth, db as dbmod, mcp, mcp_tools, util, web  # noqa: E402


class McpToolsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-mcp-tools-")
        self.db = dbmod.Database(os.path.join(self.tmp, "pcc.db"))
        self.db.init()
        self.ctx = types.SimpleNamespace(db=self.db)
        now = time.time()
        self.db.insert("hosts", {"id": "local", "name": "本机", "kind": "local",
                                 "address": "127.0.0.1", "enabled": 1,
                                 "created_at": now, "updated_at": now})
        self.db.insert("cores", {"host_id": "local", "project_id": "hysteria2",
                                 "role": "server", "installed": 1, "service_name":
                                 "hysteria-server@n1.service", "service_status": "active",
                                 "install_dir": "/secret/path/should/not/leak",
                                 "config_path": "/secret/conf.yaml",
                                 "engine_version": "v2.14.0", "enabled": 1,
                                 "node_count": 1, "state_health": "ok",
                                 "last_check": now})
        self.db.insert("nodes", {"id": "n1", "host_id": "local", "project_id": "hysteria2",
                                 "role": "server", "node_key": "hysteria2/n1",
                                 "name": "n1", "protocol": "hysteria2",
                                 "transport": "quic", "security": "tls",
                                 "address": "192.0.2.10", "port": 10000,
                                 "status": "running", "extra": json.dumps({"secret": "x"}),
                                 "created_at": now, "updated_at": now})
        self.db.insert("tasks", {"id": "t1", "action": "nodes.create", "title": "建节点",
                                 "state": "succeeded", "result": "x" * 5000,
                                 "created_at": now})
        self.db.insert("audit", {"ts": now, "actor": "mcp:agent", "action": "mcp.tool",
                                 "target": "node:hysteria2/n1", "result": "ok"})
        self.ro, self.ro_token = mcp.create(self.ctx, "agent", "ro")
        self.admin, self.admin_token = mcp.create(self.ctx, "boss", "admin")

    def tearDown(self):
        api_mcp.TOOLS.clear()
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ------------------------------------------------------------ helpers
    def call(self, fn, args=None):
        return fn(self.ctx, args or {}, self.ro)

    # ------------------------------------------------------------ tests
    def test_registry_scopes(self):
        api_mcp._register_read_only_tools()
        ro = {n for n, s in api_mcp.TOOLS.items() if s["scope"] == mcp.SCOPE_RO}
        rw = {n for n, s in api_mcp.TOOLS.items() if s["scope"] == mcp.SCOPE_RW}
        self.assertIn("pcc.core.status", ro)
        self.assertIn("pcc.node.list", ro)
        self.assertIn("pcc.node.create", rw)
        self.assertIn("pcc.core.service", rw)
        # 高危写工具必须标 confirm
        self.assertTrue(api_mcp.TOOLS["pcc.node.create"]["confirm"])

    def test_node_create_requires_plan_and_echoed_confirm(self):
        from pcc import node_run, role as role_mod
        api_mcp._register_read_only_tools()
        old_plan = node_run.plan
        old_start = node_run.start
        old_is_server = role_mod.is_server
        started = {}
        node_run.plan = lambda params: {"base_port": 10000, "kernels": [
            {"kernel": "hysteria2", "node_name": "vfy-hy2", "port_start": 10000,
             "port_end": 10000, "protocol": "hysteria2", "ok": True}]}
        def fake_start(ctx, params, actor):
            started["actor"] = actor
            started["params"] = params
            return "task_x", {"state": "running", "kernels": [{"kernel": "hysteria2"}]}
        node_run.start = fake_start
        role_mod.is_server = lambda: True
        try:
            plan = mcp_tools.node_plan(self.ctx, {"kernels": ["hysteria2"]}, self.ro)
            self.assertEqual(plan["confirm"], "hysteria2:vfy-hy2:10000")
            # 少了 confirm / 回显错 → 拒绝
            with self.assertRaises(util.ApiError):
                mcp_tools.node_create(self.ctx, {"plan_id": plan["plan_id"]}, self.ro)
            with self.assertRaises(util.ApiError):
                mcp_tools.node_create(self.ctx, {"plan_id": plan["plan_id"],
                                                 "confirm": "wrong"}, self.ro)
            ok = mcp_tools.node_create(self.ctx, {"plan_id": plan["plan_id"],
                                                  "confirm": plan["confirm"]}, self.ro)
            self.assertEqual(ok["task_id"], "task_x")
            self.assertEqual(started["actor"], "mcp:agent")
            # 一次性凭据：再用同一个 plan_id 必须失败
            with self.assertRaises(util.ApiError):
                mcp_tools.node_create(self.ctx, {"plan_id": plan["plan_id"],
                                                 "confirm": plan["confirm"]}, self.ro)
        finally:
            node_run.plan, node_run.start = old_plan, old_start
            role_mod.is_server = old_is_server

    def test_plan_belongs_to_token(self):
        from pcc import node_run, role as role_mod
        old_plan, old_is_server = node_run.plan, role_mod.is_server
        node_run.plan = lambda params: {"base_port": 10000, "kernels": [
            {"kernel": "hysteria2", "node_name": "n1", "port_start": 10000,
             "ok": True}]}
        role_mod.is_server = lambda: True
        try:
            plan = mcp_tools.node_plan(self.ctx, {"kernels": ["hysteria2"]}, self.ro)
            with self.assertRaises(util.ApiError):
                mcp_tools.node_create(self.ctx, {"plan_id": plan["plan_id"],
                                                 "confirm": plan["confirm"]}, self.admin)
        finally:
            node_run.plan, role_mod.is_server = old_plan, old_is_server

    def test_node_list_whitelists_fields(self):
        out = mcp_tools.node_list(self.ctx, {}, self.ro)
        node = out["nodes"][0]
        self.assertEqual(node["name"], "n1")
        self.assertNotIn("extra", node)
        self.assertNotIn("config", node)
        # 地址/端口是节点标识，允许；安装路径不允许出现在任何字段里
        blob = json.dumps(out, ensure_ascii=False)
        self.assertNotIn("/secret", blob)

    def test_core_status_hides_paths(self):
        out = mcp_tools.core_status(self.ctx, {}, self.ro)
        blob = json.dumps(out, ensure_ascii=False)
        self.assertNotIn("/secret/path", blob)
        self.assertNotIn("install_dir", blob)
        self.assertEqual(out["cores"][0]["service_status"], "active")

    def test_core_status_reports_freshness(self):
        out = mcp_tools.core_status(self.ctx, {}, self.ro)
        self.assertIn("scanned_at", out)
        self.assertIn("stale_seconds", out)

    def test_core_status_refresh_calls_scan(self):
        """refresh=true 必须真的触发一次清点，而不是假装刷新。"""
        from pcc import inventory
        calls = []
        old = getattr(inventory, "scan_host", None)
        inventory.scan_host = lambda ctx, host, timeout=180: calls.append(host.get("id")) or {}
        try:
            mcp_tools.core_status(self.ctx, {"refresh": True}, self.ro)
        finally:
            if old is not None:
                inventory.scan_host = old
        self.assertEqual(calls, ["local"])

    def test_limit_is_capped(self):
        for i in range(250):
            self.db.insert("nodes", {"id": f"x{i}", "host_id": "local",
                                     "project_id": "xray", "role": "server",
                                     "node_key": f"xray/x{i}", "name": f"x{i}",
                                     "created_at": time.time(), "updated_at": time.time()})
        out = mcp_tools.node_list(self.ctx, {"limit": 9999}, self.ro)
        self.assertLessEqual(out["count"], 200)

    def test_audit_defaults_to_own_records(self):
        out = mcp_tools.audit_query(self.ctx, {}, self.ro)
        self.assertTrue(all(r["actor"] == "mcp:agent" for r in out["audit"]))

    def test_audit_all_requires_admin(self):
        with self.assertRaises(util.ApiError):
            mcp_tools.audit_query(self.ctx, {"all": True}, self.ro)
        out = mcp_tools.audit_query(self.ctx, {"all": True}, self.admin)
        self.assertEqual(out["count"], 1)

    def test_task_get_truncates_result(self):
        out = mcp_tools.task_get(self.ctx, {"task_id": "t1"}, self.ro)
        self.assertLessEqual(len(out["result"]), 2001)

    def test_unknown_node_raises_404(self):
        with self.assertRaises(util.ApiError):
            mcp_tools.node_get(self.ctx, {"node_id": "nope"}, self.ro)

    def test_role_filtering_hides_server_only_tools_on_client(self):
        """client 角色下 tools/list 不应出现只在服务端的能力。"""
        from pcc import role as role_mod
        api_mcp._register_read_only_tools()
        old = role_mod.current
        role_mod.current = lambda: "client"
        try:
            names = {t["name"] for t in api_mcp._tools_for(self.admin)}
        finally:
            role_mod.current = old
        self.assertNotIn("pcc.node.create", names)
        self.assertIn("pcc.core.status", names)

    def test_admin_tool_requires_armed_window(self):
        """高危工具必须由人先 arm；未 arm 时拒绝，arm 后放行。"""
        api_mcp._BUCKETS.clear()
        api_mcp.register_tool("pcc.demo.danger", fn=lambda ctx, a, t: {"ok": True},
                              scope=mcp.SCOPE_ADMIN, risk="critical")
        router = web.Router()
        api_mcp.register(router, self.ctx)
        app = web.App(router, auth.AuthManager(self.db), ws_routes=[])

        def rpc(token):
            from pcc.web import Request, error_response
            req = Request()
            req.method = "POST"
            req.path = req.raw_path = "/api/mcp"
            req.query = {}
            req.headers = {"authorization": f"Bearer {token}",
                           "content-type": "application/json"}
            req.client_ip = "203.0.113.5"
            req.body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                   "params": {"name": "pcc.demo.danger",
                                              "arguments": {}}}).encode()
            try:
                resp = app.handle(req)
            except util.ApiError as e:
                resp = error_response(e.status, e.code, e.message, e.detail)
            body = resp.body
            return json.loads(body.decode()) if isinstance(body, bytes) else body

        first = rpc(self.admin_token)
        self.assertIn("error", first)
        self.assertIn("arm", first["error"]["message"])

        mcp.arm(self.ctx, self.admin["id"], 5)
        second = rpc(self.admin_token)
        self.assertIn("result", second)

    def test_node_delete_requires_confirm_echo_and_reports_unsupported(self):
        from pcc import kernelcli, role as role_mod
        old, old_caps = role_mod.is_server, kernelcli.capabilities
        role_mod.is_server = lambda: True
        kernelcli.capabilities = lambda k: {
            "server.node.remove": {"supported": False, "reason": "交互式"}}
        try:
            with self.assertRaises(util.ApiError):
                mcp_tools.node_delete(self.ctx, {"project": "hysteria2",
                                                 "name": "n1", "confirm": "wrong"}, self.admin)
            # 内核没声明可删：如实拒绝（不提供假删除）
            with self.assertRaises(util.ApiError) as cm:
                mcp_tools.node_delete(self.ctx, {"project": "xray", "name": "n1",
                                                 "confirm": "xray:n1"}, self.admin)
            self.assertIn("非交互删除", str(cm.exception))
        finally:
            role_mod.is_server, kernelcli.capabilities = old, old_caps

    def test_node_delete_uses_kernel_capability_when_supported(self):
        """内核声明 server.node.remove 时，走 kctl 而不是只认 HY2。"""
        from pcc import kernelcli, role as role_mod
        old, old_caps, old_call = role_mod.is_server, kernelcli.capabilities, kernelcli.call
        role_mod.is_server = lambda: True
        kernelcli.capabilities = lambda k: {"server.node.remove": {"supported": True}}
        called = {}
        def fake_call(project, *args, **kw):
            called["args"] = [project, *args]
            return {"ok": True, "data": {"removed": True, "node": "n1"}}
        kernelcli.call = fake_call
        try:
            out = mcp_tools.node_delete(self.ctx, {"project": "mihomo", "name": "n1",
                                                   "confirm": "mihomo:n1"}, self.admin)
            self.assertTrue(out["ok"])
            self.assertEqual(called["args"][:5],
                             ["mihomo", "server", "node", "remove", "--name"])
        finally:
            role_mod.is_server = old
            kernelcli.capabilities, kernelcli.call = old_caps, old_call

    def test_core_install_requires_echo_and_armed(self):
        from pcc import kernel_install as ki, role as role_mod
        api_mcp._register_read_only_tools()
        old_start, old_role = ki.start, role_mod.current
        called = {}
        ki.start = lambda ctx, kernels, role, actor: (
            called.setdefault("actor", actor), ("task_i", {"state": "running"}))[1]
        role_mod.current = lambda: "server"
        try:
            with self.assertRaises(util.ApiError):
                mcp_tools.core_install(self.ctx, {"kernels": ["xray"],
                                                  "confirm": "wrong"}, self.admin)
            out = mcp_tools.core_install(
                self.ctx, {"kernels": ["xray"], "role": "server",
                           "confirm": "install:server:xray"}, self.admin)
            self.assertEqual(out["task_id"], "task_i")
            self.assertEqual(called["actor"], "mcp:boss")
        finally:
            ki.start, role_mod.current = old_start, old_role

    def test_write_rate_limit_kicks_in(self):
        """rw 工具默认 10 次/分钟：第 11 次必须被限流（且不是 500）。"""
        api_mcp._BUCKETS.clear()
        api_mcp.register_tool("pcc.demo.write2", fn=lambda ctx, a, t: {"ok": True},
                              scope=mcp.SCOPE_RW, risk="medium")
        router = web.Router()
        api_mcp.register(router, self.ctx)
        app = web.App(router, auth.AuthManager(self.db), ws_routes=[])
        _, rw_token = mcp.create(self.ctx, "writer", "rw")

        def rpc(token, name):
            from pcc.web import Request, error_response
            req = Request()
            req.method = "POST"
            req.path = req.raw_path = "/api/mcp"
            req.query = {}
            req.headers = {"authorization": f"Bearer {token}",
                           "content-type": "application/json"}
            req.client_ip = "203.0.113.5"
            req.body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                   "params": {"name": name, "arguments": {}}}).encode()
            try:
                resp = app.handle(req)
            except util.ApiError as e:
                resp = error_response(e.status, e.code, e.message, e.detail)
            body = resp.body
            return json.loads(body.decode()) if isinstance(body, bytes) else body

        results = [rpc(rw_token, "pcc.demo.write2") for _ in range(11)]
        self.assertTrue(all("result" in r for r in results[:10]), results[:2])
        self.assertIn("error", results[10])
        self.assertIn("速率", results[10]["error"]["message"])
        api_mcp._BUCKETS.clear()

    def test_endpoint_lists_tools_for_ro_token_only(self):
        router = web.Router()
        api_mcp.register(router, self.ctx)
        app = web.App(router, auth.AuthManager(self.db), ws_routes=[])

        def rpc(token, method, params=None):
            from pcc.web import Request, error_response
            req = Request()
            req.method = "POST"
            req.path = req.raw_path = "/api/mcp"
            req.query = {}
            req.headers = {"authorization": f"Bearer {token}",
                           "content-type": "application/json"}
            req.client_ip = "203.0.113.5"
            req.body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method,
                                   "params": params or {}}).encode()
            try:
                resp = app.handle(req)
            except util.ApiError as e:
                resp = error_response(e.status, e.code, e.message, e.detail)
            body = resp.body
            return json.loads(body.decode()) if isinstance(body, bytes) else body

        body = rpc(self.ro_token, "tools/list")
        names = [t["name"] for t in body["result"]["tools"]]
        self.assertIn("pcc.node.list", names)

        # 调一个只读工具：内容以 text 返回，且确实用了白名单
        body = rpc(self.ro_token, "tools/call",
                   {"name": "pcc.core.status", "arguments": {}})
        text = body["result"]["content"][0]["text"]
        self.assertIn("hysteria2", text)
        self.assertNotIn("/secret", text)


class ConfigToolsTests(unittest.TestCase):
    """config.validate / node.export 的处理口径。

    两条铁律：
      1. 内核没声明就**如实拒绝**，不假装支持；
      2. 导出**不许带密钥**——内核若说含密钥，PCC 直接拒绝下发。
    """

    def setUp(self):
        from pcc import db as dbmod, mcp as mcpmod
        import tempfile, shutil, types
        self.tmp = tempfile.mkdtemp(prefix="pcc-cfg-")
        self.db = dbmod.Database(os.path.join(self.tmp, "pcc.db")); self.db.init()
        self.ctx = types.SimpleNamespace(db=self.db)
        self.rw, _ = mcpmod.create(self.ctx, "ops", "rw")
        self.ro, _ = mcpmod.create(self.ctx, "viewer", "ro")
        self._shutil = shutil

    def tearDown(self):
        self._shutil.rmtree(self.tmp, ignore_errors=True)

    def test_validate_refuses_when_kernel_lacks_capability(self):
        from pcc import kernelcli, mcp_tools
        old = kernelcli.capabilities
        kernelcli.capabilities = lambda k: {"commands": {}}
        try:
            with self.assertRaises(util.ApiError) as cm:
                mcp_tools.config_validate(self.ctx, {"project": "mihomo"}, self.ro)
            self.assertIn("server.config.validate", str(cm.exception))
        finally:
            kernelcli.capabilities = old

    def test_validate_passes_through_kernel_result(self):
        from pcc import kernelcli, mcp_tools
        old_c, old_call = kernelcli.capabilities, kernelcli.call
        kernelcli.capabilities = lambda k: {"commands": {
            "server.config.validate": {"supported": True}}}
        kernelcli.call = lambda project, *a, **kw: {
            "ok": True, "data": {"valid": True, "config": "/x/conf",
                                 "cmd": "xray run -test", "output_tail": "Configuration OK."}}
        try:
            out = mcp_tools.config_validate(self.ctx, {"project": "xray"}, self.ro)
            self.assertTrue(out["valid"])
            self.assertIn("OK", out["output_tail"])
        finally:
            kernelcli.capabilities, kernelcli.call = old_c, old_call

    def test_export_requires_rw_scope(self):
        from pcc import kernelcli, mcp_tools
        old = kernelcli.capabilities
        kernelcli.capabilities = lambda k: {"commands": {
            "server.node.export": {"supported": True}}}
        try:
            with self.assertRaises(util.ApiError) as cm:
                mcp_tools.node_export(self.ctx, {"project": "mihomo"}, self.ro)
            self.assertIn("rw", str(cm.exception))
        finally:
            kernelcli.capabilities = old

    def test_hy2_export_is_refused(self):
        """HY2 导出的是分享链接（含凭据），MCP 一律不下发。"""
        from pcc import kernelcli, mcp_tools
        old = kernelcli.capabilities
        kernelcli.capabilities = lambda k: {"commands": {
            "server.node.export": {"supported": True}}}
        try:
            with self.assertRaises(util.ApiError) as cm:
                mcp_tools.node_export(self.ctx, {"project": "hysteria2"}, self.rw)
            self.assertIn("凭据", str(cm.exception))
        finally:
            kernelcli.capabilities = old

    def test_validate_maps_ok_to_valid_when_kernel_has_no_valid_field(self):
        from pcc import kernelcli, mcp_tools
        old_c, old_call = kernelcli.capabilities, kernelcli.call
        kernelcli.capabilities = lambda k: {"commands": {
            "server.config.validate": {"supported": True}}}
        kernelcli.call = lambda project, *a, **kw: {
            "ok": True, "data": {"output": "all good"}}
        try:
            out = mcp_tools.config_validate(self.ctx, {"project": "hysteria2"}, self.ro)
            self.assertTrue(out["valid"])
            self.assertIn("all good", out["output_tail"])
        finally:
            kernelcli.capabilities, kernelcli.call = old_c, old_call

    def test_export_without_node_list_is_not_forwarded(self):
        """内核导出的是分享链接（含凭据）时，一律不下发。"""
        from pcc import kernelcli, mcp_tools
        old_c, old_call = kernelcli.capabilities, kernelcli.call
        kernelcli.capabilities = lambda k: {"commands": {
            "server.node.export": {"supported": True}}}
        kernelcli.call = lambda project, *a, **kw: {
            "ok": True, "data": {"links": ["hysteria2://secret@host:443"]}}
        try:
            out = mcp_tools.node_export(self.ctx, {"project": "mihomo"}, self.rw)
            self.assertEqual(out["count"], 0)
            self.assertEqual(out["nodes"], [])
            self.assertIn("未下发", out["note"])
        finally:
            kernelcli.capabilities, kernelcli.call = old_c, old_call

    def test_validate_passes_name_when_given(self):
        from pcc import kernelcli, mcp_tools
        old_c, old_call = kernelcli.capabilities, kernelcli.call
        kernelcli.capabilities = lambda k: {"commands": {
            "server.config.validate": {"supported": True}}}
        got = {}
        def fake_call(project, *a, **kw):
            got["args"] = list(a)
            return {"ok": True, "data": {"valid": True}}
        kernelcli.call = fake_call
        try:
            mcp_tools.config_validate(self.ctx, {"project": "hysteria2", "name": "n1"}, self.ro)
            self.assertIn("--name", got["args"])
            self.assertIn("n1", got["args"])
        finally:
            kernelcli.capabilities, kernelcli.call = old_c, old_call

    def test_export_rejects_payload_with_secrets(self):
        from pcc import kernelcli, mcp_tools
        old_c, old_call = kernelcli.capabilities, kernelcli.call
        kernelcli.capabilities = lambda k: {"commands": {
            "server.node.export": {"supported": True}}}
        kernelcli.call = lambda project, *a, **kw: {
            "ok": True, "data": {"secrets_included": True, "nodes": [{"uuid": "x"}]}}
        try:
            with self.assertRaises(util.ApiError):
                mcp_tools.node_export(self.ctx, {"project": "mihomo"}, self.rw)
        finally:
            kernelcli.capabilities, kernelcli.call = old_c, old_call

    def test_export_returns_nodes_without_secrets(self):
        from pcc import kernelcli, mcp_tools
        old_c, old_call = kernelcli.capabilities, kernelcli.call
        kernelcli.capabilities = lambda k: {"commands": {
            "server.node.export": {"supported": True}}}
        kernelcli.call = lambda project, *a, **kw: {
            "ok": True, "data": {"secrets_included": False,
                                 "nodes": [{"name": "vless-01", "port": 443}]}}
        try:
            out = mcp_tools.node_export(self.ctx, {"project": "mihomo"}, self.rw)
            self.assertEqual(out["count"], 1)
            self.assertFalse(out["secrets_included"])
        finally:
            kernelcli.capabilities, kernelcli.call = old_c, old_call


class SubscriptionAddTests(unittest.TestCase):
    """MCP 新增订阅源：admin + 回显 + SSRF 防线（只 https、拒内网）。"""

    def setUp(self):
        from pcc import db as dbmod, mcp as mcpmod, role as role_mod
        import tempfile, types
        self.tmp = tempfile.mkdtemp(prefix="pcc-sub-")
        self.db = dbmod.Database(os.path.join(self.tmp, "pcc.db")); self.db.init()
        self.ctx = types.SimpleNamespace(db=self.db)
        self.admin, _ = mcpmod.create(self.ctx, "boss", "admin")
        self.rw, _ = mcpmod.create(self.ctx, "ops", "rw")
        self._role = role_mod.current
        role_mod.current = lambda: "client"

    def tearDown(self):
        from pcc import role as role_mod
        import shutil
        role_mod.current = self._role
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_requires_admin(self):
        from pcc import mcp_tools
        with self.assertRaises(util.ApiError) as cm:
            mcp_tools.subscription_add(self.ctx, {"url": "https://a.example.com/s/x",
                                                  "confirm": "add:a.example.com"}, self.rw)
        self.assertIn("admin", str(cm.exception))

    def test_requires_confirm_echo(self):
        from pcc import mcp_tools
        with self.assertRaises(util.ApiError):
            mcp_tools.subscription_add(self.ctx, {"url": "https://a.example.com/s/x",
                                                  "confirm": "wrong"}, self.admin)

    def test_rejects_private_and_plain_http(self):
        from pcc import mcp_tools
        for u, why in (("http://a.example.com/s/x", "https"),
                       ("https://10.0.0.5/s/x", "内网"),
                       ("https://127.0.0.1/s/x", "内网"),
                       ("https://169.254.169.254/latest", "内网")):
            with self.assertRaises(util.ApiError) as cm:
                mcp_tools.subscription_add(self.ctx, {"url": u, "confirm": "x"}, self.admin)
            self.assertIn(why, str(cm.exception))

    def test_rejects_server_role(self):
        from pcc import mcp_tools, role as role_mod
        role_mod.current = lambda: "server"
        with self.assertRaises(util.ApiError) as cm:
            mcp_tools.subscription_add(self.ctx, {"url": "https://a.example.com/s/x",
                                                  "confirm": "add:a.example.com"}, self.admin)
        self.assertIn("客户端", str(cm.exception))
