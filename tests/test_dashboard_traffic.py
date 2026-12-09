"""仪表盘"用量"卡：必须有真实数据源，且读不到时如实说明。

这条测试钉住两件事：
1. 页面确实读 `/api/traffic`（不是写死数字）；
2. 不支持的内核显示"未接入：原因"，而不是显示 0（不做假功能）。
"""
from __future__ import annotations

import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PAGE = os.path.join(ROOT, "web", "src", "pages", "Dashboard.tsx")


class DashboardTrafficTests(unittest.TestCase):
    def setUp(self):
        with open(PAGE, encoding="utf-8") as fh:
            self.src = fh.read()

    def test_reads_traffic_api(self):
        self.assertIn("/api/traffic", self.src)

    def test_unsupported_kernels_explain_reason(self):
        self.assertIn("未接入", self.src)
        self.assertIn("r.reason", self.src)

    def test_shows_bytes_and_active_connections(self):
        for key in ("upload_total", "download_total", "memory_bytes",
                    "active_connections"):
            self.assertIn(key, self.src)
