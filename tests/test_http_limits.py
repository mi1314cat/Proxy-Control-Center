"""F3（情报报告 D1）：HTTP 并发上限 —— 超限 503 + Retry-After。

两层限额（`server/pcc/web.py`）：

  * 全局 `BoundedSemaphore`（`PCC_MAX_CONCURRENCY`，默认 64）：
    防"慢连接把工作线程吃干"（Slowloris 一族）；
  * 每 IP 连接上限（`PCC_MAX_CONN_PER_IP`，默认 16）：
    防"单个来源开几百条连接占满全局额度"。

超限路径的硬要求：**不读请求、不做 TLS、不过认证**（这条路径上不能有任何
scrypt）。拒绝响应是手写字节（`send_busy`），因为它发生在"连请求行都还没读"
的时刻，用不了 handler。

"不起监听端口"的验证方式：限额判定（`ConcurrencyLimiter`）+ 真实 socket 上的
503 字节（`socket.socketpair()`）。真正 accept 循环那一跳由集成环境验证
（见交付"未验证项"）。
"""
from __future__ import annotations

import socket
import sys
import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc import web  # noqa: E402


def _cfg():
    """每次重新取 CONFIG（其它测试会清 sys.modules，别抱着旧对象改字段）。"""
    from pcc.config import CONFIG
    return CONFIG


class ConcurrencyLimiterTests(unittest.TestCase):
    def test_global_cap_rejects_extra_connections(self):
        lim = web.ConcurrencyLimiter(max_total=2, max_per_ip=0)
        self.assertTrue(lim.admit("10.0.0.1"))
        self.assertTrue(lim.admit("10.0.0.2"))
        self.assertFalse(lim.admit("10.0.0.3"), "全局上限没生效")
        self.assertEqual(lim.snapshot()["in_flight"], 2)
        self.assertEqual(lim.rejected_total, 1)
        # 放掉一个之后立刻又能进
        lim.release("10.0.0.1")
        self.assertTrue(lim.admit("10.0.0.3"))
        lim.release("10.0.0.2")
        lim.release("10.0.0.3")
        self.assertEqual(lim.snapshot()["in_flight"], 0)

    def test_per_ip_cap_rejects_one_noisy_source(self):
        lim = web.ConcurrencyLimiter(max_total=100, max_per_ip=2)
        self.assertTrue(lim.admit("10.1.0.1"))
        self.assertTrue(lim.admit("10.1.0.1"))
        self.assertFalse(lim.admit("10.1.0.1"), "每 IP 上限没生效")
        # 别的来源不受影响（一个人不能拖垮所有人）
        self.assertTrue(lim.admit("10.1.0.2"))
        self.assertEqual(lim.snapshot()["rejected_per_ip"], 1)
        lim.release("10.1.0.1")
        self.assertTrue(lim.admit("10.1.0.1"))

    def test_release_without_admit_is_a_noop(self):
        """非对称 release 不能把信号量补多（BoundedSemaphore 会直接抛异常）。"""
        lim = web.ConcurrencyLimiter(max_total=1, max_per_ip=1)
        for _ in range(5):
            lim.release("10.2.0.9")           # 不该抛、也不该加名额
        self.assertEqual(lim.snapshot()["in_flight"], 0)
        self.assertTrue(lim.admit("10.2.0.9"))   # 名额还是 1 个
        self.assertFalse(lim.admit("10.2.0.9"))

    def test_ip_counter_does_not_grow_unboundedly(self):
        lim = web.ConcurrencyLimiter(max_total=1000, max_per_ip=1)
        for i in range(200):
            ip = f"10.3.0.{i}"
            self.assertTrue(lim.admit(ip))
            lim.release(ip)
        self.assertEqual(lim.snapshot()["ips"], 0, "计数归零的 IP 必须从字典里删掉")

    def test_zero_means_unlimited(self):
        lim = web.ConcurrencyLimiter(max_total=0, max_per_ip=0)
        for _ in range(50):
            self.assertTrue(lim.admit("10.4.0.1"))

    def test_env_overrides_are_read_through_config(self):
        """``PCC_MAX_CONCURRENCY`` / ``PCC_MAX_CONN_PER_IP`` 经 CONFIG 透到限流器。"""
        conf = _cfg()
        saved = (conf.max_concurrency, conf.max_conn_per_ip, conf.busy_retry_after)
        old = web.use_limiter(None)
        try:
            conf.max_concurrency = 3
            conf.max_conn_per_ip = 2
            conf.busy_retry_after = 7
            lim = web.limiter()
            self.assertEqual(lim.max_total, 3)
            self.assertEqual(lim.max_per_ip, 2)
            self.assertEqual(lim.retry_after, 7)
        finally:
            conf.max_concurrency, conf.max_conn_per_ip, conf.busy_retry_after = saved
            web.use_limiter(old)


class BusyResponseTests(unittest.TestCase):
    def test_busy_response_is_503_with_retry_after(self):
        resp = web.busy_response(3)
        self.assertEqual(resp.status, 503)
        self.assertIn(("Retry-After", "3"), resp.headers)
        self.assertEqual(resp.body["error"]["code"], "busy")

    def test_send_busy_writes_a_real_503_on_the_wire(self):
        a, b = socket.socketpair()
        try:
            web.send_busy(a, 2)
            a.close()
            data = b""
            while True:
                chunk = b.recv(4096)
                if not chunk:
                    break
                data += chunk
        finally:
            try:
                b.close()
            except OSError:
                pass
        head, _, body = data.partition(b"\r\n\r\n")
        lines = head.decode("latin-1").split("\r\n")
        self.assertTrue(lines[0].startswith("HTTP/1.1 503"), lines[0])
        self.assertIn("Retry-After: 2", lines)
        self.assertIn("Connection: close", lines)
        self.assertIn(b'"code": "busy"', body)
        self.assertIn(f"Content-Length: {len(web.BUSY_BODY)}".encode(), head)

    def test_send_busy_swallows_broken_socket(self):
        a, b = socket.socketpair()
        b.close()
        try:
            web.send_busy(a, 1)      # 不能抛：拒绝路径自身不能变成异常源
        finally:
            a.close()


class ServerWiringTests(unittest.TestCase):
    """`_Server` 必须真的走限流器，否则上层限额只是摆设。"""

    def test_process_request_thread_consults_the_limiter(self):
        import inspect
        src = inspect.getsource(web._Server.process_request_thread)
        self.assertIn("limiter()", src)
        self.assertIn("admit(", src)
        self.assertIn("send_busy(", src)
        self.assertIn("release(", src)
        # 拒绝路径必须在连接处理（含 TLS 握手）之前：否则"连上不握手"本身就能占住线程
        self.assertLess(src.index("admit("), src.index("_serve_connection("))
        self.assertIn("wrap_socket", inspect.getsource(web._Server._serve_connection))

    def test_modules_defaults(self):
        conf = _cfg()
        self.assertEqual(conf.max_concurrency, 64)
        self.assertEqual(conf.max_conn_per_ip, 16)


if __name__ == "__main__":
    unittest.main()
