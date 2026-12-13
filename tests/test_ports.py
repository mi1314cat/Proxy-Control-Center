"""端口规划器测试（S2）。"""
import os
import socket
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc import ports  # noqa: E402


class PortsPlanTests(unittest.TestCase):
    def _needs(self):
        return [ports.KernelPortNeed("xray", ["reality", "trojan"]),
                ports.KernelPortNeed("hysteria2", ["hysteria2"])]

    def test_clean_allocation(self):
        p = ports.plan(20000, self._needs(), occupied=set(), span=100)
        self.assertTrue(p.ok, p.reason)
        alloc_ports = [a.port for a in p.allocations]
        self.assertEqual(len(alloc_ports), len(set(alloc_ports)))
        xray = [a.port for a in p.allocations if a.kernel == "xray"]
        self.assertEqual(xray, list(range(xray[0], xray[0] + len(xray))))
        # proto correctness
        by_slot = {a.slot: a.proto for a in p.allocations}
        self.assertEqual(by_slot["reality"], "tcp")
        self.assertEqual(by_slot["trojan"], "tcp")
        self.assertEqual(by_slot["hysteria2"], "udp")

    def test_skip_occupied(self):
        occupied = {20000, 20001, 20002, 20005}
        p = ports.plan(20000, self._needs(), occupied=occupied, span=100)
        self.assertTrue(p.ok, p.reason)
        for a in p.allocations:
            self.assertNotIn(a.port, occupied)
        self.assertEqual(len({a.port for a in p.allocations}),
                        len(p.allocations))

    def test_span_too_small(self):
        occupied = set(range(20000, 20040))
        p = ports.plan(20000, self._needs(), occupied=occupied, span=10)
        self.assertFalse(p.ok)

    def test_real_socket_occupied(self):
        port = 39876
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("0.0.0.0", port))
        sock.listen(5)
        try:
            self.assertFalse(ports.tcp_udp_free(port))
        finally:
            sock.close()

    def test_udp_vs_tcp_separate(self):
        """TCP 上的监听**不该**把同号 UDP 判成"被占用"（TCP/UDP 端口空间互不影响）。"""
        port = 39877
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("0.0.0.0", port))
        sock.listen(5)
        try:
            self.assertTrue(ports.udp_free(port))
            self.assertTrue(ports.tcp_udp_free(port, "udp"))
            self.assertFalse(ports.tcp_free(port))
        finally:
            sock.close()

    def test_tcp_listener_does_not_block_same_port_udp(self):
        """回归（2026-12-12 R5-T，**产品缺陷**，不是测试问题）。

        `ports.listening_ports()` 原来把 TCP/UDP 并进同一个集合，`_udp_free()` 拿并集判占用：
        任何一个同号 TCP 监听都会让 UDP 判成"被占用"。开发机上 `/proc/net/tcp` 解析出来是空集，
        所以这条在开发机是**假绿**；真实内核宿主（测试机容器）上必现。

        修法（server/pcc/ports.py）：`listening_ports(proto)` 按传输层分开取表，
        `_tcp_free` 只查 tcp、`_udp_free` 只查 udp。这条把口径钉住，防复发。
        """
        port = 39878
        tcp = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        tcp.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        tcp.bind(("0.0.0.0", port))
        tcp.listen(5)
        try:
            # 口径本身：TCP 在听的时候，它**不能**出现在 UDP 的表里
            # （宿主监听表不可读时两边都是空集，这时才谈不上"污染"，所以只在看见了才断言）
            tcp_seen = port in ports.listening_ports("tcp")
            udp_seen = port in ports.listening_ports("udp")
            if tcp_seen:
                self.assertFalse(udp_seen, "同号 TCP 在听，但 UDP 表里也出现了它")
            # 结论口径：TCP 被占，UDP 仍要判空闲
            self.assertFalse(ports.tcp_free(port))
            self.assertTrue(ports.udp_free(port), "TCP 在听把 UDP 误判成占用（2026-12-12 缺陷复发）")
            self.assertTrue(ports.tcp_udp_free(port, "udp"))
        finally:
            tcp.close()

    def test_explicit_proto_overrides_name_inference(self):
        """协议不能靠名字猜：显式声明 (name, proto) 必须优先。"""
        needs = [
            ports.KernelPortNeed("xray", ["reality", ("custom-slot", "udp")]),
            ports.KernelPortNeed("sing-box", ["hy2", "tuic"]),
        ]
        p = ports.plan(33100, needs, occupied=set())
        self.assertTrue(p.ok)
        by_slot = {(a.kernel, a.slot): a.proto for a in p.allocations}
        self.assertEqual(by_slot[("xray", "reality")], "tcp")
        self.assertEqual(by_slot[("xray", "custom-slot")], "udp")
        # hy2 / tuic 是 UDP 协议，不能因为名字不含 "hysteria" 就判成 tcp
        self.assertEqual(by_slot[("sing-box", "hy2")], "udp")
        self.assertEqual(by_slot[("sing-box", "tuic")], "udp")


if __name__ == "__main__":
    unittest.main()
