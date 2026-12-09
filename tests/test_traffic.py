"""流量/在线/延迟采集（mihomo 优先）。

关键不变量：
  * 读不到就 supported:false + 原因，绝不返回 0 冒充；
  * per-inbound 聚合按 metadata.inboundName 归户，拿不到就归 unknown；
  * 延迟目标只允许白名单（不接受任意 URL）。
"""
from __future__ import annotations

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc import traffic, util  # noqa: E402


class TrafficTests(unittest.TestCase):
    def setUp(self):
        self._get = traffic._get

    def tearDown(self):
        traffic._get = self._get

    def test_snapshot_aggregates_by_inbound(self):
        def fake_get(path, timeout=3.0):
            if path == "/version":
                return {"version": "v1.19.34"}
            if path == "/connections":
                return {"uploadTotal": 100, "downloadTotal": 900, "memory": 1024,
                        "connections": [
                            {"metadata": {"inboundName": "in-1", "host": "a.example.com",
                                          "destinationIP": "198.51.100.7",
                                          "destinationPort": 443},
                             "upload": 10, "download": 90, "rule": "MATCH", "chains": ["in-1"]},
                            {"metadata": {"inboundName": "in-1"}, "upload": 5, "download": 15},
                            {"metadata": {"inboundPort": 20000}, "upload": 1, "download": 2},
                            {"metadata": {}, "upload": 0, "download": 0},
                        ]}
            raise AssertionError(path)
        traffic._get = fake_get
        out = traffic.mihomo_snapshot()
        self.assertTrue(out["supported"])
        self.assertEqual(out["upload_total"], 100)
        self.assertEqual(out["active_connections"], 4)
        by = {b["inbound"]: b for b in out["by_inbound"]}
        self.assertEqual(by["in-1"]["connections"], 2)
        self.assertEqual(by["in-1"]["download"], 105)
        self.assertIn("port:20000", by)
        self.assertIn("unknown", by)
        self.assertEqual(len(out["connections"]), 4)

    def test_controller_down_is_reported_not_faked(self):
        def boom(path, timeout=3.0):
            raise OSError("connection refused")
        traffic._get = boom
        out = traffic.mihomo_snapshot()
        self.assertFalse(out["supported"])
        self.assertIn("读不到", out["reason"])
        self.assertNotIn("upload_total", out)

    def test_snapshot_marks_other_kernels_unsupported_with_reason(self):
        traffic._get = lambda path, timeout=3.0: (
            {"version": "x"} if path == "/version" else
            {"connections": [], "uploadTotal": 0, "downloadTotal": 0})
        out = traffic.snapshot()
        by = {k["kernel"]: k for k in out["kernels"]}
        self.assertTrue(by["mihomo"]["supported"])
        for k in ("xray", "hysteria2", "sing-box"):
            self.assertFalse(by[k]["supported"])
            self.assertTrue(by[k]["reason"])

    def test_delay_target_is_whitelisted(self):
        with self.assertRaises(util.ApiError):
            traffic.mihomo_delay("DIRECT", "http://evil.example.com")

    def test_delay_returns_ms(self):
        traffic._get = lambda path, timeout=3.0: {"delay": 64}
        out = traffic.mihomo_delay("DIRECT", "gstatic")
        self.assertTrue(out["ok"])
        self.assertEqual(out["delay_ms"], 64)

    def test_empty_connections_note_explains(self):
        traffic._get = lambda path, timeout=3.0: (
            {"version": "x"} if path == "/version" else
            {"connections": None, "uploadTotal": 5, "downloadTotal": 6})
        out = traffic.mihomo_snapshot()
        self.assertEqual(out["active_connections"], 0)
        self.assertEqual(out["by_inbound"], [])
        self.assertIn("空闲时会为空", out["note"])
