"""MCP 凭据管理与调用日志接口（设计文档 §2.5 + 本轮补的两个只读接口）。

这份测试盯的是**网页会话那一侧**，不是 MCP 协议端点（后者在
`test_mcp_endpoint.py`）。锁死的行为：

1. `POST/GET /api/mcp-tokens`、`POST .../{id}/rotate`、`DELETE .../{id}`、
   `POST .../{id}/arm` 的路径就是设计文档 §2.5 那张表，**不另起路径**；
2. 明文只在创建/轮换那一次出现：列表响应里**永远**没有 secret 与 token_hash；
3. 非 admin 一律 403（由框架的 `auth="admin"` 拒绝，不是 handler 自查）；
4. 禁用 / 吊销立即生效（下一个请求就 401 / 列表里消失）；
5. 武装只是时间窗：`armed_until > now` 才算，钳在 1..60 分钟，ro/rw 档拒绝武装；
6. `GET /api/mcp/calls` 的 limit/offset 与 tool/result 过滤、IP 脱敏；
7. `GET /api/mcp/status` 的端点地址跟随 base_path，工具清单来自 `TOOLS` 注册表；
8. **没有可用 token 时 `GET /api/mcp` 也必须 404**（不能靠 405 暴露端点存在）。

不起监听端口：真 DB + 真 Router/App + 真 JSON 响应，桩只用在会话认证
（`_Auth` 只决定这次请求是 admin 还是普通用户，与 `test_appearance.py` 同口径）。
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
import unittest
import urllib.parse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc import api_mcp, mcp, util  # noqa: E402


class _Auth:
    """最小 auth 桩：role 决定这一请求是不是 admin；CSRF 在测试里不拦。"""

    def __init__(self, role: str = "admin"):
        self.role = role

    def authenticate_user(self, req):
        req.ctx["user"] = {"id": 1, "username": "tester", "role": self.role}
        return req.ctx["user"]

    def check_csrf(self, req):
        return None

    def require_admin(self, req):
        if req.ctx.get("user", {}).get("role") != "admin":
            raise util.forbidden("admin required")


class _Ctx:
    def __init__(self, db):
        self.db = db
        self.auth = None
        self.cfg = None
        self.hub = None
        self.reg = None
        self.pty = None
        self.ws_routes = []


class McpAdminApiTests(unittest.TestCase):
    def setUp(self):
        from pcc.config import CONFIG
        from pcc.db import Database
        from pcc.web import App, Router

        self.CONFIG = CONFIG
        self._saved = {k: getattr(CONFIG, k) for k in ("role", "base_path")}
        CONFIG.role = "server"
        CONFIG.base_path = ""
        self.tmp = tempfile.mkdtemp(prefix="pcc-mcp-admin-")
        self.db = Database(os.path.join(self.tmp, "pcc.db"))
        self.db.init()
        self.ctx = _Ctx(self.db)
        self.router = Router()
        api_mcp.register(self.router, self.ctx)
        self.app = App(self.router, _Auth("admin"))

    def tearDown(self):
        for k, v in self._saved.items():
            setattr(self.CONFIG, k, v)
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ------------------------------------------------------------------ helpers
    def call(self, method: str, path: str, body=None, role: str = "admin"):
        """走真 Router + 真 App；返回 (status, 响应体 dict)。"""
        from pcc.web import Request
        self.app.auth = _Auth(role)
        parsed = urllib.parse.urlsplit(path)
        req = Request()
        req.method = method
        req.path = parsed.path
        req.raw_path = path
        req.query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        req.headers = {"host": "example.com", "user-agent": "pcc-unittest"}
        req.client_ip = "198.51.100.10"
        req.body = json.dumps(body).encode() if body is not None else b""
        try:
            resp = self.app.handle(req)
        except util.ApiError as e:
            return e.status, {"error": {"code": e.code, "message": e.message,
                                        "detail": getattr(e, "detail", None)}}
        return resp.status, resp.body

    def create(self, name="agent-1", scope="ro", **kw):
        status, body = self.call("POST", "/api/mcp-tokens",
                                 {"name": name, "scope": scope, **kw})
        self.assertEqual(status, 200, body)
        return body

    def listed(self, role="admin"):
        status, body = self.call("GET", "/api/mcp-tokens", role=role)
        self.assertEqual(status, 200, body)
        return body

    def insert_call(self, ts, tool, result, ip="203.0.113.42", **kw):
        row = {"ts": ts, "call_id": "call_%s" % tool, "token_id": kw.get("token_id"),
               "token_name": kw.get("token_name", "agent-1"), "tool": tool,
               "scope_used": kw.get("scope_used", "ro"), "target": "",
               "result": result, "error_code": kw.get("error_code", ""),
               "duration_ms": kw.get("duration_ms", 3),
               "args_hash": "", "args_json": "{}", "jsonrpc_id": "1",
               "ua": "unittest", "ip": ip, "req_bytes": 10, "resp_bytes": 20}
        self.db.insert("mcp_calls", row)

    def audit_count(self, action: str) -> int:
        return int(self.db.scalar(
            "SELECT COUNT(*) FROM audit WHERE action=?", (action,), 0) or 0)

    # ------------------------------------------------------------- 列表 / 创建
    def test_empty_ledger_says_zero(self):
        body = self.listed()
        self.assertEqual(body["tokens"], [])
        self.assertEqual(body["total"], 0)
        self.assertEqual(body["enabled"], 0)

    def test_create_returns_secret_once_and_never_lists_it(self):
        created = self.create(name="ops-agent", scope="rw")
        secret = created["secret"]
        self.assertTrue(secret.startswith(mcp.TOKEN_PREFIX))
        self.assertEqual(created["prefix"], secret[:len(mcp.TOKEN_PREFIX) + 6])
        self.assertEqual(created["scopes"], ["rw"])
        self.assertIn("只显示这一次", created["warning"])

        # 库里只有哈希，明文不落盘
        stored = self.db.q1("SELECT token_hash FROM mcp_tokens WHERE id=?",
                            (created["id"],))
        self.assertEqual(stored["token_hash"], mcp._hash(secret))
        self.assertNotIn(secret, stored["token_hash"])

        body = self.listed()
        raw = json.dumps(body, ensure_ascii=False)
        self.assertNotIn(secret, raw, "列表响应泄露了 token 明文")
        self.assertNotIn("token_hash", raw)
        token = body["tokens"][0]
        self.assertEqual(token["name"], "ops-agent")
        self.assertEqual(token["prefix"], created["prefix"])
        self.assertEqual(token["scopes"], ["rw"])
        self.assertFalse(token["disabled"])
        self.assertFalse(token["expiry_supported"],
                         "表里没有 expires_at 列，不许假装支持有效期")

        # 审计有记录，且审计里不含明文
        self.assertEqual(self.audit_count("mcp.token.create"), 1)
        detail = self.db.q1("SELECT detail FROM audit WHERE action='mcp.token.create'")
        self.assertNotIn(secret, detail["detail"] or "")

    def test_create_rejects_unknown_scope(self):
        status, body = self.call("POST", "/api/mcp-tokens",
                                 {"name": "bad", "scope": "root"})
        self.assertEqual(status, 400, body)
        self.assertIn("scope", body["error"]["message"])

    def test_create_requires_a_name(self):
        status, body = self.call("POST", "/api/mcp-tokens", {"scope": "ro"})
        self.assertEqual(status, 400, body)
        self.assertIn("名字", body["error"]["message"])

    def test_admin_scope_is_just_the_top_mcp_tier(self):
        created = self.create(name="breakglass", scope="admin")
        self.assertEqual(created["scopes"], ["admin"])
        row = self.listed()["tokens"][0]
        self.assertTrue(row["admin_scope"])

    # ------------------------------------------------------------------ 权限
    def test_non_admin_is_rejected_by_the_framework(self):
        sid_created = self.create(name="keep", scope="ro")
        for method, path, body in (
                ("GET", "/api/mcp-tokens", None),
                ("POST", "/api/mcp-tokens", {"name": "x", "scope": "ro"}),
                ("POST", f"/api/mcp-tokens/{sid_created['id']}/rotate", {}),
                ("POST", f"/api/mcp-tokens/{sid_created['id']}/disable", {}),
                ("POST", f"/api/mcp-tokens/{sid_created['id']}/arm", {"minutes": 15}),
                ("DELETE", f"/api/mcp-tokens/{sid_created['id']}", None),
                ("GET", "/api/mcp/status", None),
                ("GET", "/api/mcp/calls", None)):
            status, resp = self.call(method, path, body, role="user")
            self.assertEqual(status, 403, f"{method} {path} 应 403，实际 {status} {resp}")
            self.assertEqual(resp["error"]["code"], "forbidden")
        # 被拒的请求没有真动台账
        self.assertEqual(self.listed()["total"], 1)

    # --------------------------------------------------------- 禁用 / 吊销
    def test_disable_then_enable_controls_endpoint_existence(self):
        token = self.create(name="t1", scope="ro")
        status, body = self.call("POST", f"/api/mcp-tokens/{token['id']}/disable",
                                 {"disabled": True})
        self.assertEqual(status, 200, body)
        self.assertTrue(body["disabled"])
        self.assertEqual(body["enabled"], 0, "没有可用 token 时可用数为 0")

        status, body = self.call("GET", "/api/mcp/status")
        self.assertEqual(status, 200)
        self.assertFalse(body["enabled"])
        # **GET 也必须 404**：否则 405 就暴露了"这里有 MCP"
        status, _ = self.call("GET", "/api/mcp")
        self.assertEqual(status, 404)
        status, _ = self.call("POST", "/api/mcp", {"jsonrpc": "2.0", "id": 1})
        self.assertEqual(status, 404)

        # 启用回来：端点恢复（GET 405 / POST 认 Bearer）
        status, body = self.call("POST", f"/api/mcp-tokens/{token['id']}/disable",
                                 {"disabled": False})
        self.assertEqual(status, 200, body)
        self.assertFalse(body["disabled"])
        status, _ = self.call("GET", "/api/mcp")
        self.assertEqual(status, 405)
        self.assertEqual(self.audit_count("mcp.token.disable"), 1)
        self.assertEqual(self.audit_count("mcp.token.enable"), 1)

    def test_revoke_deletes_row_and_kills_the_secret_immediately(self):
        token = self.create(name="gone", scope="ro")
        self.assertIsNotNone(mcp.verify(self.ctx, token["secret"]))
        status, body = self.call("DELETE", f"/api/mcp-tokens/{token['id']}")
        self.assertEqual(status, 200, body)
        self.assertTrue(body["revoked"])
        self.assertIsNone(mcp.verify(self.ctx, token["secret"]),
                          "吊销后旧 token 必须立刻失效")
        self.assertEqual(self.listed()["total"], 0)
        # 再吊销一次：行已经没了 → 404（不是 200）
        status, body = self.call("DELETE", f"/api/mcp-tokens/{token['id']}")
        self.assertEqual(status, 404, body)
        self.assertEqual(self.audit_count("mcp.token.revoke"), 1)

    def test_disable_and_rotate_on_missing_token_are_404(self):
        for method, path in (
                ("POST", "/api/mcp-tokens/mcp_nope/rotate"),
                ("POST", "/api/mcp-tokens/mcp_nope/disable"),
                ("POST", "/api/mcp-tokens/mcp_nope/arm"),
                ("DELETE", "/api/mcp-tokens/mcp_nope")):
            status, body = self.call(method, path, {"minutes": 15})
            self.assertEqual(status, 404, f"{method} {path} → {status} {body}")

    # ------------------------------------------------------------- 轮换
    def test_rotate_keeps_id_and_invalidates_old_secret(self):
        old = self.create(name="rot", scope="rw")
        status, body = self.call("POST", f"/api/mcp-tokens/{old['id']}/rotate", {})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["id"], old["id"], "轮换必须同 id")
        self.assertNotEqual(body["secret"], old["secret"])
        self.assertIsNone(mcp.verify(self.ctx, old["secret"]))
        got = mcp.verify(self.ctx, body["secret"])
        self.assertIsNotNone(got)
        self.assertEqual(got["name"], "rot")
        self.assertEqual(self.audit_count("mcp.token.rotate"), 1)

    # ------------------------------------------------------------- 武装
    def test_arm_opens_a_time_window_and_is_bounded(self):
        token = self.create(name="danger", scope="admin")
        self.assertFalse(mcp.is_armed({"armed_until": None}))
        status, body = self.call("POST", f"/api/mcp-tokens/{token['id']}/arm",
                                 {"minutes": 15})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["minutes"], 15)
        self.assertGreater(body["armed_remaining_s"], 0)
        row = dict(self.db.q1("SELECT * FROM mcp_tokens WHERE id=?", (token['id'],)))
        self.assertTrue(mcp.is_armed(row))
        self.assertEqual(self.audit_count("mcp.token.arm"), 1)

        # 状态接口能看到"已武装 + 剩多久"
        status, st = self.call("GET", "/api/mcp/status")
        self.assertEqual(st["tokens"]["armed"], 1)
        self.assertEqual(st["armed"][0]["id"], token["id"])
        self.assertGreater(st["armed"][0]["armed_remaining_s"], 0)
        self.assertLessEqual(st["armed"][0]["armed_remaining_s"], 15 * 60)

        # 上限 60 分钟：传 999 被收敛，而不是开一个一天的时间窗
        status, body = self.call("POST", f"/api/mcp-tokens/{token['id']}/arm",
                                 {"minutes": 999})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["minutes"], 60)
        self.assertLessEqual(body["armed_remaining_s"], 60 * 60)

    def test_arm_rejects_non_admin_scope_and_disabled_token(self):
        ro = self.create(name="ro-only", scope="ro")
        status, body = self.call("POST", f"/api/mcp-tokens/{ro['id']}/arm", {})
        self.assertEqual(status, 403, body)
        self.assertEqual(body["error"]["code"], "scope_denied")

        danger = self.create(name="danger", scope="admin")
        self.call("POST", f"/api/mcp-tokens/{danger['id']}/disable",
                  {"disabled": True})
        status, body = self.call("POST", f"/api/mcp-tokens/{danger['id']}/arm", {})
        self.assertEqual(status, 409, body)
        self.assertEqual(body["error"]["code"], "token_disabled")

    # ------------------------------------------------------------- 调用日志
    def test_ip_masking_shapes(self):
        """脱敏是服务端行为：IPv4 只留两段、IPv6 只留三组，原文不出现在结果里。"""
        cases = {
            "203.0.113.42": "203.0.*.*",
            "": "",
            "2001:db8:12:34:56::1": "2001:db8:12:*",
            "::1": "::*",
            "::ffff:203.0.113.9": "203.0.*.*",
        }
        for raw, want in cases.items():
            got = api_mcp._mask_ip(raw)
            self.assertEqual(got, want, f"{raw!r} → {got!r}")
            if raw:
                self.assertNotIn(raw, got)

    def test_calls_pagination_filters_and_ip_masking(self):
        now = time.time()
        for i, (tool, result) in enumerate((
                ("tools/list", "ok"), ("pcc.node.list", "ok"),
                ("pcc.node.delete", "denied"), ("pcc.node.delete", "error"))):
            self.insert_call(now + i, tool, result,
                             ip="203.0.113.%d" % (40 + i),
                             error_code="not_armed" if result == "denied" else "")
        status, body = self.call("GET", "/api/mcp/calls?limit=2&offset=0")
        self.assertEqual(status, 200, body)
        self.assertEqual(body["total"], 4)
        self.assertEqual(len(body["calls"]), 2)
        # 时间倒序：最新两条是 denied / error
        self.assertEqual([c["result"] for c in body["calls"]], ["error", "denied"])
        raw = json.dumps(body, ensure_ascii=False)
        self.assertNotIn("203.0.113", raw, "调用日志必须脱敏来源 IP")
        self.assertEqual(body["calls"][0]["ip_masked"], "203.0.*.*")

        status, body = self.call("GET", "/api/mcp/calls?offset=2&limit=2")
        self.assertEqual(status, 200)
        self.assertEqual(len(body["calls"]), 2)

        status, body = self.call("GET", "/api/mcp/calls?tool=pcc.node.delete")
        self.assertEqual(status, 200)
        self.assertEqual(body["total"], 2)
        self.assertTrue(all(c["tool"] == "pcc.node.delete" for c in body["calls"]))

        status, body = self.call("GET", "/api/mcp/calls?result=denied")
        self.assertEqual(status, 200)
        self.assertEqual(body["total"], 1)
        self.assertEqual(body["calls"][0]["error_code"], "not_armed")

    def test_calls_limit_is_capped_and_bad_values_are_400(self):
        status, body = self.call("GET", "/api/mcp/calls?limit=99999")
        self.assertEqual(status, 200)
        self.assertEqual(body["limit"], api_mcp.CALLS_MAX_LIMIT)
        status, body = self.call("GET", "/api/mcp/calls?limit=abc")
        self.assertEqual(status, 400, body)
        status, body = self.call("GET", "/api/mcp/calls?offset=-5")
        self.assertEqual(status, 200)
        self.assertEqual(body["offset"], 0)

    def test_calls_empty_ledger(self):
        status, body = self.call("GET", "/api/mcp/calls")
        self.assertEqual(status, 200)
        self.assertEqual(body["calls"], [])
        self.assertEqual(body["total"], 0)

    # --------------------------------------------------------------- 状态
    def test_status_tools_come_from_the_registry(self):
        self.create(name="t", scope="ro")
        status, st = self.call("GET", "/api/mcp/status")
        self.assertEqual(status, 200, st)
        self.assertTrue(st["endpoint"]["path"].endswith("/api/mcp"))
        self.assertEqual(st["endpoint"]["method"], "POST")
        self.assertTrue(st["enabled"])
        self.assertEqual(st["tokens"]["total"], 1)
        by_name = {t["name"]: t for t in st["tools"]}
        self.assertIn("pcc.host.status", by_name)
        self.assertEqual(by_name["pcc.host.status"]["scope"], "ro")
        self.assertEqual(by_name["pcc.core.upgrade"]["scope"], "admin")
        self.assertEqual(by_name["pcc.core.upgrade"]["risk"], "critical")
        self.assertTrue(by_name["pcc.core.upgrade"]["confirm"])
        self.assertTrue(by_name["pcc.core.upgrade"]["description"],
                        "描述必须来自注册表，不能空着")
        # client 专属工具在 server 实例上标记为不可用（不是从清单里删掉）
        self.assertFalse(by_name["pcc.subscription.add"]["available_here"])
        # 注册表里的每一档都必须能在这张清单里对上
        self.assertEqual({t["scope"] for t in st["tools"]} - set(mcp.SCOPES), set())
        self.assertEqual(st["arm"]["max_minutes"], 60)
        self.assertIn("proxyctl mcp token arm", st["arm"]["command"])

    def test_status_endpoint_follows_base_path(self):
        self.create(name="t", scope="ro")
        self.CONFIG.base_path = "/pcc"
        try:
            status, st = self.call("GET", "/pcc/api/mcp/status")
            self.assertEqual(status, 200, st)
            self.assertEqual(st["base_path"], "/pcc")
            self.assertEqual(st["endpoint"]["path"], "/pcc/api/mcp")
            self.assertTrue(st["endpoint"]["url"].endswith("/pcc/api/mcp"),
                            f"绝对地址应带挂载前缀: {st['endpoint']['url']}")
        finally:
            self.CONFIG.base_path = ""


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
