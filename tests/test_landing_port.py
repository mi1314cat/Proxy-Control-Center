"""伪装页端口策略：**不写死 + 自动回避 + 占用可见 + 面板字段**。

用户原话：

    "我们的服务一定要有端口回避这个东西。在面板中，我也可以看到、观察到这些东西。
     这个端口一定不要，不要写死。"

这份测试钉住六件事：

  1. 首选端口空闲 → 原样用它，``fallback_used=false``；
  2. 首选端口被占 → 在 ``[port, port+9]`` 内自动 +1，``fallback_used=true``，
     ``occupied_by`` 带上占用者（能定位时）；
  3. 10 个端口全被占 → 退到系统临时端口，``port_source="ephemeral"``；
  4. 整段 + 临时端口都失败 → 才报 409，并说清"试过哪一段 + 临时端口"；
  5. ``POST /api/landing/port`` 拒绝非法 / 已被占用的端口，且先探测再写；
  6. 状态字段齐全，MCP ``pcc.landing.port`` 是 rw 且必须回显。

不碰真实系统：临时 data_dir + 临时 DB + 测试自己起的 127.0.0.1 监听 socket。
"""
from __future__ import annotations

import os
import socket
import unittest
from unittest import mock

from test_landing import LandingTestBase, _free_port

from pcc import ports


def _listen(port: int) -> socket.socket:
    # 不设 SO_REUSEADDR：本机内核对"双方都 reuse"的 bind 比较宽松，测试要严格。
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", port))
    s.listen(4)
    return s


def _listen_block(count: int) -> tuple[int, list[socket.socket]]:
    """**原子地**占住连续 count 个端口：一边 bind 一边持有，失败就整组重来。

    不能"先探测空闲、再逐个 bind"——2580 个测试跑下来，两次之间端口可能被
    别的后台线程抢走（这正是全量套件里偶发 Address already in use 的原因）。
    """
    for _ in range(300):
        base = _free_port()
        if base + count > 65535:
            continue
        socks: list[socket.socket] = []
        try:
            for i in range(count):
                socks.append(_listen(base + i))
            return base, socks
        except OSError:
            for s in socks:
                try:
                    s.close()
                except OSError:
                    pass
    raise unittest.SkipTest("找不到连续空闲端口块（环境端口太挤）")


def _close_all(socks: list[socket.socket]) -> None:
    for s in socks:
        try:
            s.close()
        except OSError:
            pass
    socks.clear()


class PickFreePortHelperTest(unittest.TestCase):
    """``ports.pick_free_port(preferred, span=10)`` 是通用小工具。"""

    def test_preferred_free_returns_itself(self):
        port = _free_port()
        got, occupied = ports.pick_free_port(port, span=10)
        self.assertEqual(got, port)
        self.assertIsNone(occupied)

    def test_preferred_busy_returns_next_and_owner(self):
        sock = None
        port = 0
        for _ in range(300):
            port = _free_port()
            if port + 1 > 65535 or not ports.is_port_free(port + 1,
                                                          host="127.0.0.1"):
                continue
            try:
                sock = _listen(port)
                break
            except OSError:
                continue
        if sock is None:
            self.skipTest("找不到可占用的端口")
        try:
            got, occupied = ports.pick_free_port(port, span=10)
            self.assertEqual(got, port + 1)
            # 受限沙箱里 /proc/net/tcp 与 ss 都可能不可用 → occupied 允许 None；
            # 真机上能定位时必须回真实的 pid。
            if occupied is not None:
                self.assertEqual(occupied["pid"], os.getpid())
        finally:
            sock.close()

    def test_all_busy_returns_zero_meaning_ephemeral(self):
        base, socks = _listen_block(10)
        try:
            got, _occupied = ports.pick_free_port(base, span=10)
            self.assertEqual(got, 0)
        finally:
            _close_all(socks)


class PreferredPortTest(LandingTestBase):
    """① 首选端口空闲：用它，不算回避。"""

    def test_preferred_port_is_used_verbatim(self):
        port = _free_port()
        self._page(name="index.html", content="PORT-OK")
        status, doc = self._start(port)
        self.assertEqual(status, 200, doc)
        self.assertTrue(doc["ok"])
        self.assertEqual(doc["requested"], port)
        self.assertEqual(doc["bound"], port)
        self.assertEqual(doc["port"], port)
        self.assertFalse(doc["fallback_used"])
        self.assertIsNone(doc["occupied_by"])
        self.assertEqual(doc["port_source"], "settings")
        self.assertNotIn("reason", doc)          # 没回避就不编理由

        # 服务真的在 bound 端口上答 HTTP
        code, body, _hdrs = self._http(port, "/")
        self.assertEqual(code, 200)
        self.assertIn(b"PORT-OK", body)

        _s, st = self._call("GET", "/api/landing/status")
        self.assertEqual(st["requested"], port)
        self.assertEqual(st["bound"], port)
        self.assertFalse(st["fallback_used"])
        self.assertEqual(st["port_source"], "settings")
        self.assertIsNone(st["occupied_by"])


class FallbackPortTest(LandingTestBase):
    """② 首选端口被占：自动 +1，并把占用者放到返回与状态里。"""

    def test_occupied_preferred_falls_back_and_exposes_owner(self):
        blocker = None
        port = 0
        for _ in range(300):
            port = _free_port()
            if port + 1 > 65535 or not ports.is_port_free(port + 1,
                                                          host="127.0.0.1"):
                continue
            try:
                blocker = _listen(port)
                break
            except OSError:
                continue
        if blocker is None:
            self.skipTest("找不到可占用的端口")
        injected = {"pid": os.getpid(), "comm": "port-blocker",
                    "cmdline": "test-blocker --listen 127.0.0.1:%d" % port}
        try:
            expected, _occ = ports.pick_free_port(port, span=10)
            if ports.port_owner(port) is None:
                # 沙箱没有 /proc/net/tcp、ss 也用不了 netlink：注入 owner 只验证
                # "探测结果 → 返回/状态" 这条传播链；回避本身仍是真的。
                with mock.patch.object(ports, "port_owner", return_value=injected):
                    status, doc = self._start(port)
            else:
                status, doc = self._start(port)

            self.assertEqual(status, 200, doc)
            self.assertEqual(doc["requested"], port)
            self.assertEqual(doc["bound"], expected)
            self.assertGreaterEqual(doc["bound"], port + 1)
            self.assertTrue(doc["fallback_used"])
            self.assertEqual(doc["port_source"], "fallback")
            self.assertIsNotNone(doc["occupied_by"])
            self.assertEqual(doc["occupied_by"]["pid"], os.getpid())
            self.assertIn("已自动回避", doc["reason"])

            _s, st = self._call("GET", "/api/landing/status")
            self.assertEqual(st["requested"], port)
            self.assertEqual(st["bound"], expected)
            self.assertTrue(st["fallback_used"])
            self.assertEqual(st["port_source"], "fallback")
            self.assertIsNotNone(st["occupied_by"])
            self.assertEqual(st["occupied_by"]["pid"], os.getpid())

            # 实际端口也真的能服务
            code, _body, _h = self._http(doc["bound"], "/")
            self.assertEqual(code, 200)
        finally:
            blocker.close()
            self.landing.reset()


class EphemeralPortTest(LandingTestBase):
    """③ 10 个端口全被占：退到系统临时端口。"""

    def test_all_ten_busy_falls_to_ephemeral(self):
        base, socks = _listen_block(10)
        try:
            status, doc = self._start(base)
            self.assertEqual(status, 200, doc)
            self.assertEqual(doc["requested"], base)
            self.assertTrue(doc["fallback_used"])
            self.assertEqual(doc["port_source"], "ephemeral")
            self.assertGreater(doc["bound"], 0)
            self.assertNotIn(doc["bound"], range(base, base + 10))
            self.assertIn("临时端口", doc.get("reason", ""))

            _s, st = self._call("GET", "/api/landing/status")
            self.assertEqual(st["port_source"], "ephemeral")
            self.assertEqual(st["bound"], doc["bound"])
            self.assertTrue(st["fallback_used"])

            code, _body, _h = self._http(doc["bound"], "/")
            self.assertEqual(code, 200)
        finally:
            _close_all(socks)
            self.landing.reset()


class HonestFailureTest(LandingTestBase):
    """④ 整段 + 临时端口都失败才报错，且说清试过什么。"""

    def test_only_after_all_attempts_fail(self):
        port = _free_port()
        boom = OSError(98, "Address already in use")

        def _always_busy(*_a, **_kw):
            raise boom

        with mock.patch.object(self.landing, "ThreadingHTTPServer",
                               side_effect=_always_busy):
            status, doc = self._start(port)

        self.assertEqual(status, 409, doc)
        self.assertEqual(doc["code"], "conflict")
        self.assertIn("临时端口", doc["message"])
        self.assertIn("%d-%d" % (port, port + 9), doc["message"])
        self.assertEqual(doc["detail"]["requested"], port)
        self.assertTrue(doc["detail"]["ephemeral"])
        # 没起监听，也没有"假装成功"的端口
        self.assertFalse(self.landing.status(self.db)["running"])


class SetPortApiTest(LandingTestBase):
    """⑤ ``POST /api/landing/port``：1024-65535、先探测再写。"""

    def test_rejects_invalid_port(self):
        for bad in (0, 80, 1023, 65536, 70000, "abc"):
            status, doc = self._call("POST", "/api/landing/port", {"port": bad})
            self.assertEqual(status, 400, (bad, doc))
            self.assertEqual(doc["code"], "bad_request")
        status, doc = self._call("POST", "/api/landing/port", {})
        self.assertEqual(status, 400, doc)

    def test_rejects_occupied_port_before_writing(self):
        blocked = _free_port()
        before = self.landing.configured_port(self.db)
        sock = _listen(blocked)
        try:
            status, doc = self._call("POST", "/api/landing/port",
                                     {"port": blocked})
            self.assertEqual(status, 409, doc)
            self.assertEqual(doc["code"], "conflict")
            self.assertEqual(doc["detail"]["reason"], "port_in_use")
            self.assertEqual(doc["detail"]["port"], blocked)
        finally:
            sock.close()
        # 被拒绝时设置没被改
        self.assertEqual(self.landing.configured_port(self.db), before)

    def test_accepts_free_port_and_persists(self):
        port = _free_port()
        status, doc = self._call("POST", "/api/landing/port", {"port": port})
        self.assertEqual(status, 200, doc)
        self.assertTrue(doc["ok"])
        self.assertTrue(doc["changed"])
        self.assertFalse(doc["running"])
        self.assertEqual(doc["requested"], port)
        self.assertEqual(doc["bound"], 0)
        self.assertEqual(doc["port_source"], "settings")
        self.assertEqual(self.landing.configured_port(self.db), port)

        _s, st = self._call("GET", "/api/landing/status")
        self.assertEqual(st["requested"], port)
        self.assertEqual(st["bound"], 0)
        self.assertFalse(st["fallback_used"])
        self.assertIsNone(st["occupied_by"])
        self.assertEqual(st["port_source"], "settings")

    def test_change_while_running_moves_listener(self):
        first = _free_port()
        second = _free_port()
        while second == first or not ports.is_port_free(second):
            second = _free_port()
        self._page(name="index.html", content="MOVED-PAGE")
        status, started = self._start(first)
        self.assertEqual(status, 200, started)
        try:
            status, doc = self._call("POST", "/api/landing/port",
                                     {"port": second})
            self.assertEqual(status, 200, doc)
            self.assertTrue(doc["running"])
            self.assertTrue(doc["changed"])
            self.assertEqual(doc["requested"], second)
            self.assertEqual(doc["bound"], second)
            self.assertEqual(doc["port_source"], "settings")

            code, body, _h = self._http(second, "/")
            self.assertEqual(code, 200)
            self.assertIn(b"MOVED-PAGE", body)
            # 旧端口已经不再监听
            with self.assertRaises(OSError):
                self._http(first, "/")
        finally:
            self.landing.reset()

    def test_setting_same_port_is_idempotent(self):
        port = _free_port()
        self._start(port)
        try:
            status, doc = self._call("POST", "/api/landing/port", {"port": port})
            self.assertEqual(status, 200, doc)
            self.assertFalse(doc["changed"])
            self.assertEqual(doc["bound"], port)
        finally:
            self.landing.reset()


class StatusFieldsTest(LandingTestBase):
    """⑥ 状态字段齐全（停着也要有，面板才能画）。"""

    def test_status_fields_while_stopped(self):
        self._page(name="index.html", content="X")
        _s, doc = self._call("GET", "/api/landing/status")
        for key in ("requested", "bound", "fallback_used", "occupied_by",
                    "port_source"):
            self.assertIn(key, doc)
        self.assertEqual(doc["requested"], self.landing.DEFAULT_PORT)
        self.assertEqual(doc["bound"], 0)
        self.assertFalse(doc["fallback_used"])
        self.assertIsNone(doc["occupied_by"])
        self.assertEqual(doc["port_source"], "settings")
        self.assertIn(doc["port_source"], ("settings", "fallback", "ephemeral"))


class McpPortToolTest(LandingTestBase):
    """MCP ``pcc.landing.port``：rw、server、必须回显 ``landing:port:<port>``。"""

    def test_registered_as_rw_with_echo(self):
        from pcc import api_mcp, mcp
        api_mcp._register_read_only_tools()
        spec = api_mcp.TOOLS["pcc.landing.port"]
        self.assertEqual(spec["scope"], mcp.SCOPE_RW)
        self.assertTrue(spec["confirm"])
        self.assertEqual(spec["roles"], ("server",))
        self.assertIn("port", spec["schema"]["required"])
        self.assertIn("confirm", spec["schema"]["required"])

    def test_requires_exact_confirm_and_updates_setting(self):
        from pcc import mcp_tools as T
        from pcc.util import ApiError
        port = _free_port()
        with self.assertRaises(ApiError) as cm:
            T.landing_port(self._ctx(), {"port": port,
                                         "confirm": "landing:port:1"}, {})
        self.assertEqual(cm.exception.status, 400)

        out = T.landing_port(self._ctx(), {
            "port": port, "confirm": "landing:port:%d" % port}, {})
        self.assertEqual(out["confirm"], "landing:port:%d" % port)
        self.assertEqual(out["requested"], port)
        self.assertEqual(self.landing.configured_port(self.db), port)


if __name__ == "__main__":
    unittest.main()
