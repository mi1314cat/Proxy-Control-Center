"""F2（情报报告 D3）：Origin 校验在**框架层**生效，且不消费一次性 ticket。

`tests/test_ws_origin.py` 钉的是判定规则；这里钉的是**接线**：
`web._Handler._try_ws()` 在命中 ws 路由之后、认证与 handler 之前就拒绝跨站，
所以：

  * 跨源 → HTTP 403，且 ws handler **一次都没被调用**（= 一次性 ticket 没被消费）；
  * `Origin: null` → 403（沙箱 iframe / file:// 的典型取值）；
  * 同源 → 正常进入 handler（状态机没有被误伤）；
  * 没有 ws 路由的路径仍按原样 404/继续走普通路由（不误杀普通请求）。

这里**不起监听端口**：直接构造一个 `web._Handler` 子类（不跑 `__init__`，
因为那会碰真实 socket），用真 `App` + 真 `Router` 跑真框架代码路径。
"""
from __future__ import annotations

import os
import re
import sys
import types
import unittest
import urllib.parse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc import web  # noqa: E402


def _cfg():
    """每次重新取 CONFIG：其它测试会清 sys.modules，别抱着旧对象改字段。"""
    from pcc.config import CONFIG
    return CONFIG

WS_PATH = "/api/demo/stream"


class _FakeAuth:
    """认证不是本测试的主题：直接放行（Origin 必须在认证之前就拒绝）。"""

    def __init__(self):
        self.calls = 0

    def authenticate_user(self, req):
        self.calls += 1
        req.ctx["user"] = {"id": 1, "username": "admin", "role": "admin"}

    def try_authenticate_user(self, req):
        self.authenticate_user(req)
        return True

    def check_csrf(self, req):
        return None

    def require_admin(self, req):
        return None


class _StubHandler(web._Handler):
    """`_Handler` 的桩：只补齐 `_try_ws` 用到的属性，不碰真实 socket。"""

    def _init_stub(self, path: str, headers: dict, app):
        self.path = path
        self.headers = headers            # 普通 dict（.items() / .get 都够用）
        self.command = "GET"
        self.client_address = ("127.0.0.1", 54321)
        self.server = types.SimpleNamespace(app=app)
        self.request_version = "HTTP/1.1"
        self.sent = []
        self.body = b""
        self.wfile = self
        self.rfile = None
        self.close_connection = False

    # 记录 Response.send 的动作
    def send_response(self, status, message=None):
        self.sent.append(("status", status))

    def send_header(self, name, value):
        self.sent.append((name, value))

    def end_headers(self):
        self.sent.append(("end", None))

    def write(self, data):
        self.body += data


def _make_app():
    router = web.Router()
    seen = []

    def ws_handler(handler, req, **params):
        seen.append(("/api/demo/stream", req))
        return True

    auth = _FakeAuth()
    app = web.App(router, auth, ws_routes=[
        (re.compile(r"^/api/demo/stream$"), ws_handler),
    ])
    return app, seen, auth


def _upgrade_headers(origin=None, host="cc.example.com"):
    h = {"host": host, "upgrade": "websocket", "connection": "Upgrade",
         "sec-websocket-version": "13",
         "sec-websocket-key": "AAAAAAAAAAAAAAAAAAAAAA==",
         "cookie": "pcc_session=deadbeef"}
    if origin is not None:
        h["origin"] = origin
    return h


def _run(headers, path=WS_PATH):
    app, seen, auth = _make_app()
    h = _StubHandler.__new__(_StubHandler)
    h._init_stub(path, headers, app)
    took_over = web._Handler._try_ws(h, app)
    return took_over, h, seen, auth


class WsOriginFrameworkTests(unittest.TestCase):
    def test_cross_origin_is_403_and_ticket_is_not_consumed(self):
        took_over, h, seen, auth = _run(_upgrade_headers("https://evil.example.net"))
        self.assertTrue(took_over, "框架应当接管（回 403），而不是继续走普通路由")
        statuses = [v for k, v in h.sent if k == "status"]
        self.assertEqual(statuses, [403], h.sent)
        self.assertEqual(seen, [], "跨源请求绝不能进入 ws handler（ticket 未被消费）")
        self.assertEqual(auth.calls, 0, "Origin 校验应在认证之前")

    def test_null_origin_is_403(self):
        took_over, h, seen, _auth = _run(_upgrade_headers("null"))
        self.assertTrue(took_over)
        self.assertEqual([v for k, v in h.sent if k == "status"], [403])
        self.assertEqual(seen, [])

    def test_same_origin_reaches_the_handler(self):
        took_over, _h, seen, auth = _run(_upgrade_headers("https://cc.example.com"))
        self.assertTrue(took_over)
        self.assertEqual(len(seen), 1, "同源请求必须进入 handler")
        self.assertEqual(auth.calls, 1)

    def test_no_origin_still_reaches_the_handler(self):
        """非浏览器客户端（无 Origin）保持可用性（有意的取舍，见 docs/25 §T4）。"""
        took_over, _h, seen, _auth = _run(_upgrade_headers(None))
        self.assertTrue(took_over)
        self.assertEqual(len(seen), 1)

    def test_allowed_origins_env_lets_an_extra_origin_through(self):
        conf = _cfg()
        old = conf.allowed_origins
        conf.allowed_origins = "https://panel.example.net"
        try:
            took_over, h, seen, _auth = _run(
                _upgrade_headers("https://panel.example.net"))
            self.assertTrue(took_over)
            self.assertEqual(len(seen), 1, h.sent)
        finally:
            conf.allowed_origins = old

    def test_non_ws_path_is_untouched(self):
        """没有匹配的 ws 路由 → 交回普通路由（不能被 Origin 校验误杀成 403）。"""
        took_over, h, _seen, _auth = _run(
            _upgrade_headers("https://evil.example.net"), path="/api/health")
        self.assertFalse(took_over)
        self.assertEqual([v for k, v in h.sent if k == "status"], [])

    def test_websocket_query_string_does_not_bypass_the_check(self):
        took_over, h, seen, _auth = _run(
            _upgrade_headers("https://evil.example.net"),
            path=WS_PATH + "?ticket=deadbeefdeadbeef")
        self.assertTrue(took_over)
        self.assertEqual([v for k, v in h.sent if k == "status"], [403])
        self.assertEqual(seen, [])


if __name__ == "__main__":
    unittest.main()
