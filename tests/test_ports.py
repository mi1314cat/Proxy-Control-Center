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
