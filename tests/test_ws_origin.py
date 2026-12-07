"""F2（情报报告 D3）：WebSocket Origin 校验上移到框架层。

改前：`Origin` 只在 `api_pty.py` 的 PTY 路由里查，`web.py::_try_ws` 与
`ws.py::handshake` 都只看 cookie —— 任何**新** WS 路由默认裸奔（CSWSH）。

改后实现只有一份：`pcc.ws.check_origin()`；`web.App` 在分发 ws 路由前调用
（覆盖所有 WS 路由、且在消费一次性 ticket 之前），`ws.handshake()` 再查一次。

本文件钉住**判定规则**：同源放行、跨源拒绝、`Origin: null` 拒绝、
`PCC_ALLOWED_ORIGINS` 生效、反代头（X-Forwarded-Host / X-Real-Host）与
`PCC_PUBLIC_BASE_URL` 生效、无 Origin（非浏览器）放行。
框架层"403 + 不消费 ticket"的接线由 `tests/test_ws_origin_framework.py` 钉住。
"""
from __future__ import annotations

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc import ws as wsmod  # noqa: E402


def _cfg():
    """每次重新取 CONFIG（其它测试会清 sys.modules，别抱着旧对象改字段）。"""
    from pcc.config import CONFIG
    return CONFIG


class _ConfigOverride:
    """临时改 CONFIG 字段（public_base_url / allowed_origins）。"""

    def __init__(self, **kw):
        self.kw = kw
        self._old = {}

    def __enter__(self):
        conf = _cfg()
        for k, v in self.kw.items():
            self._old[k] = getattr(conf, k)
            setattr(conf, k, v)
        return conf

    def __exit__(self, *exc):
        conf = _cfg()
        for k, v in self._old.items():
            setattr(conf, k, v)
        return False


def _origin_allowed(origin: str, **headers) -> bool:
    hdrs = {"host": "cc.example.com"}
    hdrs.update({k.replace("_", "-"): v for k, v in headers.items()})
    if origin is not None:
        hdrs["origin"] = origin
    ok, _why = wsmod.check_origin(hdrs)
    return ok


class SameOriginTests(unittest.TestCase):
    def test_same_origin_is_allowed(self):
        self.assertTrue(_origin_allowed("https://cc.example.com",
                                        host="cc.example.com"))

    def test_host_with_port_matches_origin_host(self):
        """反代场景：浏览器看到 443，上游 Host 是 8788 —— 比主机名，不比端口。"""
        self.assertTrue(_origin_allowed("https://cc.example.com",
                                        host="127.0.0.1:8788",
                                        x_forwarded_host="cc.example.com"))
        self.assertTrue(_origin_allowed("http://cc.example.com:8788",
                                        host="cc.example.com:8788"))

    def test_forwarded_and_real_host_headers_are_considered(self):
        self.assertTrue(_origin_allowed("https://panel.example.net",
                                        host="127.0.0.1:8788",
                                        **{"x_real_host": "panel.example.net"}))
        # 逗号分隔的第一个值（多级反代）
        self.assertTrue(_origin_allowed("https://panel.example.net",
                                        x_forwarded_host="panel.example.net, proxy"))

    def test_public_base_url_is_considered(self):
        with _ConfigOverride(public_base_url="https://public.example.org/pcc/"):
            self.assertTrue(_origin_allowed("https://public.example.org",
                                            host="127.0.0.1:8788"))

    def test_loopback_origins_allowed(self):
        for origin in ("http://127.0.0.1:8788", "http://localhost:8788",
                       "http://[::1]:8788"):
            self.assertTrue(_origin_allowed(origin, host="127.0.0.1:8788"),
                            origin)

    def test_missing_origin_is_allowed_for_non_browser_clients(self):
        """无 Origin（curl / 自动化）放行：有意的可用性取舍（25 号文档 T4）。"""
        self.assertTrue(_origin_allowed(None))


class CrossOriginTests(unittest.TestCase):
    def test_foreign_origin_is_rejected(self):
        self.assertFalse(_origin_allowed("https://evil.example.net",
                                         host="cc.example.com"))
        self.assertFalse(_origin_allowed("http://cc.example.com.evil.net",
                                         host="cc.example.com"))

    def test_null_origin_is_rejected(self):
        """`Origin: null`（沙箱 iframe / file://）不代表同源，必须拒绝。"""
        self.assertFalse(_origin_allowed("null", host="cc.example.com"))
        self.assertFalse(_origin_allowed("NULL", host="cc.example.com"))

    def test_invalid_origin_is_rejected(self):
        for origin in ("not a url", "////", "http://", ""):
            ok, _why = wsmod.check_origin({"origin": origin, "host": "cc.example.com"})
            # 空串等于"没带 Origin" → 放行（非浏览器）；其余必须拒绝
            self.assertEqual(ok, origin == "", f"origin={origin!r}")

    def test_allowed_origins_env_is_appended(self):
        with _ConfigOverride(allowed_origins="https://other.example.com:9443,"
                                             "panel.example.net"):
            self.assertTrue(_origin_allowed("https://other.example.com",
                                            host="cc.example.com"))
            self.assertTrue(_origin_allowed("https://panel.example.net",
                                            host="cc.example.com"))
            self.assertFalse(_origin_allowed("https://nope.example.net",
                                             host="cc.example.com"))

    def test_allowed_origins_does_not_whitelist_null(self):
        with _ConfigOverride(allowed_origins="null"):
            self.assertFalse(_origin_allowed("null", host="cc.example.com"))


class _StubHandler:
    """最小 handler：只需要 `.headers`（handshake 在 101 之前抛出就不碰 socket）。"""

    def __init__(self, headers: dict):
        self.headers = headers
        self.sent = []

    def send_response(self, *a, **kw):
        self.sent.append(("status", a, kw))

    def send_header(self, k, v):
        self.sent.append((k, v))

    def end_headers(self):
        self.sent.append(("end",))


class HandshakeOriginTests(unittest.TestCase):
    def _headers(self, origin: str | None) -> dict:
        h = {"host": "cc.example.com", "upgrade": "websocket",
             "connection": "Upgrade", "sec-websocket-version": "13",
             "sec-websocket-key": "AAAAAAAAAAAAAAAAAAAAAA=="}
        if origin is not None:
            h["origin"] = origin
        return h

    def test_handshake_rejects_cross_origin_with_origin_denied(self):
        handler = _StubHandler(self._headers("https://evil.example.net"))
        with self.assertRaises(wsmod.OriginDenied):
            wsmod.handshake(handler)
        self.assertIsInstance(wsmod.OriginDenied("x"), wsmod.WSError)
        self.assertEqual(handler.sent, [], "拒绝时必须连 101 都不发")

    def test_handshake_rejects_null_origin(self):
        handler = _StubHandler(self._headers("null"))
        with self.assertRaises(wsmod.OriginDenied):
            wsmod.handshake(handler)

    def test_handshake_accepts_same_origin(self):
        handler = _StubHandler(self._headers("https://cc.example.com"))
        # 只需证明它走过了 Origin 这一关：桩 handler 只记录 header
        wsmod.handshake(handler)
        names = [x[0] for x in handler.sent if isinstance(x, tuple) and len(x) == 2]
        self.assertIn("Sec-WebSocket-Accept", names)

    def test_handshake_still_allows_non_browser_without_origin(self):
        handler = _StubHandler(self._headers(None))
        wsmod.handshake(handler)
        names = [x[0] for x in handler.sent if isinstance(x, tuple) and len(x) == 2]
        self.assertIn("Sec-WebSocket-Accept", names)


if __name__ == "__main__":
    unittest.main()
