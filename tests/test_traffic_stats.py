"""用量读数：**问内核要数据**，而不是 PCC 里写死"未接入"。

钉死的五条（对应 `handoff/design-2026-12-12/R3-CONTRACT.md` §2）：
  1. 内核报 `enabled:false` → `supported:false` + **内核给的原因**（PCC 不编）；
  2. 内核没有 `server stats` 命令（老版本/没装）→ 用面向用户的短提示 + 技术细节放 `detail`；
  3. 内核报的 `format` 不认识 → 拒绝，**不许猜字段**；
  4. `granularity` 原样透传（整机聚合 vs 按入口），并给人话 `scope`；
  5. 端点必须是**回环**地址；读失败/超时都不许抛 500，只把这条降级成"读不到 + 原因"。
"""
from __future__ import annotations

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc import kernelcli, traffic  # noqa: E402


def _row(project, status, hint="兜底提示"):
    """喂一份"内核会给的 status"，直接调 stats_snapshot（不碰任何全局状态）。

    为什么不用 monkeypatch `kernelcli.call`：整包一起跑时别的测试模块也会替换它，
    互相覆盖会让用例时绿时红（2026-12-12 就是这样红了 7 条）。注入口更老实。
    """
    return traffic.stats_snapshot(project, hint, status=status)


class StatsStatusTests(unittest.TestCase):
    """`_stats_status` 自己那两条：假调用器直接注进去，不碰 `kernelcli.call` 全局。

    为什么不用 mock.patch：整包一起跑时别的测试模块也会替换 `kernelcli.call`，
    互相覆盖会让用例时绿时红（2026-12-12 就是这么红了 7 条又红 2 条）。
    """

    def test_missing_command_becomes_no_command_flag(self):
        def boom(*_a, **_kw):
            raise kernelcli.CliError("xray", "UNSUPPORTED", "没有 stats")
        st = traffic._stats_status("xray", call=boom)
        self.assertTrue(st.get("no_command"))
        self.assertIn("没有 stats", st.get("detail") or "")

    def test_kernel_reports_ok_passes_data_through(self):
        def ok(*_a, **_kw):
            return {"ok": True, "data": {"enabled": True,
                                         "endpoint": "http://127.0.0.1:19001"}}
        st = traffic._stats_status("xray", call=ok)
        self.assertTrue(st.get("enabled"))
        self.assertEqual(st.get("endpoint"), "http://127.0.0.1:19001")

    def test_kernel_raising_unknown_error_is_reported_not_raised(self):
        def oops(*_a, **_kw):
            raise RuntimeError("boom")
        st = traffic._stats_status("xray", call=oops)
        self.assertFalse(st.get("enabled"))
        self.assertIn("boom", st.get("detail") or "")


class StatsSnapshotTests(unittest.TestCase):
    def test_disabled_uses_kernel_reason(self):
        row = _row("xray", {"enabled": False, "reason": "stats 端口 19001 被占用"})
        self.assertFalse(row["supported"])
        self.assertEqual(row["reason"], "stats 端口 19001 被占用",
                         "内核给了原因就照用，不许被兜底话覆盖")

    def test_missing_command_uses_friendly_hint_and_keeps_detail(self):
        row = _row("xray", {"enabled": False, "no_command": True,
                            "detail": "xray 没有 server stats 子命令"},
                   hint="没开 stats，去工作区点一下")
        self.assertFalse(row["supported"])
        self.assertIn("没开 stats", row["reason"])
        self.assertIn("stats 子命令", row.get("detail") or "",
                      "技术细节要留着（排障用），但不能挤进那一行主文案")

    def test_unknown_format_is_rejected_not_guessed(self):
        row = _row("xray", {"enabled": True, "endpoint": "http://127.0.0.1:19001",
                            "format": "who-knows", "granularity": "aggregate"})
        self.assertFalse(row["supported"])
        self.assertIn("format", row["reason"])

    def test_granularity_passes_through_with_human_scope(self):
        orig = traffic._http_json
        self.addCleanup(setattr, traffic, "_http_json", orig)
        # 累计只在 /connections（/traffic 是瞬时速率，没有 total）
        traffic._http_json = lambda url, **kw: (
            {"uploadTotal": 11, "downloadTotal": 22, "connections": []}
            if url.endswith("/connections") else {"up": 1, "down": 2})
        row = _row("sing-box", {"enabled": True, "endpoint": "http://127.0.0.1:19003",
                                "format": "clash-api", "granularity": "aggregate"})
        self.assertTrue(row["supported"])
        self.assertEqual(row["granularity"], "aggregate")
        self.assertIn("整机聚合", row["scope"], "整机口径必须说出来，别让用户当成单节点")
        self.assertEqual((row["upload_total"], row["download_total"]), (11, 22))

    def test_per_inbound_scope_is_labelled(self):
        orig = traffic._http_json
        self.addCleanup(setattr, traffic, "_http_json", orig)
        traffic._http_json = lambda url, **kw: {"stats": {
            "inbound>>>vless-01>>>traffic>>>uplink": 5,
            "inbound>>>vless-01>>>traffic>>>downlink": 7}}
        row = _row("xray", {"enabled": True, "endpoint": "http://127.0.0.1:19001",
                            "format": "xray-debug-vars", "granularity": "per-inbound"})
        self.assertTrue(row["supported"])
        self.assertEqual(row["granularity"], "per-inbound")
        self.assertIn("按入口", row["scope"])
        self.assertEqual(row["download_total"], 7)

    def test_xray_nested_shape_from_real_kernel(self):
        """RN 26.11.9 实测形状：stats.inbound.<tag>.{uplink,downlink}（嵌套，不是扁平）。

        这条是补漏用的：第一版只按扁平 `inbound>>>tag>>>...` 解析，真机上永远拿到 0。
        """
        orig = traffic._http_json
        self.addCleanup(setattr, traffic, "_http_json", orig)
        traffic._http_json = lambda url, **kw: {"stats": {"inbound": {
            "REALITY-01": {"uplink": 123, "downlink": 456},
            "TROJAN-01": {"traffic": {"uplink": 1, "downlink": 2}},   # 多一层 traffic 的变体
            "api": {"uplink": 9, "downlink": 9},                      # metrics 自己的入站，要剔掉
        }, "outbound": {}, "user": {}}}
        out = traffic._xray_totals("http://127.0.0.1:19001")
        self.assertEqual(out["upload_total"], 124)
        self.assertEqual(out["download_total"], 458)
        self.assertEqual({x["inbound"] for x in out["by_inbound"]}, {"REALITY-01", "TROJAN-01"},
                         "api 不是用户节点，不许出现在按节点分布里")

    def test_xray_flat_shape_still_supported(self):
        orig = traffic._http_json
        self.addCleanup(setattr, traffic, "_http_json", orig)
        traffic._http_json = lambda url, **kw: {"stats": {
            "inbound>>>a>>>traffic>>>uplink": 100,
            "inbound>>>a>>>traffic>>>downlink": 200,
            "inbound>>>api>>>traffic>>>uplink": 999,
            "something>>>else": 7}}
        out = traffic._xray_totals("http://127.0.0.1:19001")
        self.assertEqual(out["upload_total"], 100)
        self.assertEqual(out["download_total"], 200)
        self.assertEqual([x["inbound"] for x in out["by_inbound"]], ["a"])

    def test_singbox_totals_come_from_connections_not_traffic(self):
        """sing-box 的 /traffic 只有瞬时速率（没有 upTotal）；累计必须从 /connections 拿。"""
        orig = traffic._http_json
        self.addCleanup(setattr, traffic, "_http_json", orig)
        def fake(url, **kw):
            if url.endswith("/connections"):
                return {"uploadTotal": 500, "downloadTotal": 900, "memory": 1024,
                        "connections": [{"id": "x"}, {"id": "y"}]}
            return {"up": 3, "down": 7}
        traffic._http_json = fake
        out = traffic._singbox_totals("http://127.0.0.1:19003")
        self.assertEqual(out["upload_total"], 500)
        self.assertEqual(out["download_total"], 900)
        self.assertEqual(out["active_connections"], 2)
        self.assertEqual((out["rate_up"], out["rate_down"]), (3, 7))

    def test_singbox_survives_empty_traffic_stream(self):
        """空闲时 /traffic 可能一行都不给 —— 不许因此把整条判成读不到。"""
        orig = traffic._http_json
        self.addCleanup(setattr, traffic, "_http_json", orig)
        def fake(url, **kw):
            if url.endswith("/connections"):
                return {"uploadTotal": 0, "downloadTotal": 0}
            raise TimeoutError("no line")
        traffic._http_json = fake
        out = traffic._singbox_totals("http://127.0.0.1:19003")
        self.assertEqual(out["upload_total"], 0)
        self.assertNotIn("rate_up", out)

    def test_read_failure_degrades_instead_of_raising(self):
        orig = traffic._http_json
        self.addCleanup(setattr, traffic, "_http_json", orig)

        def boom(url, **kw):
            raise TimeoutError("timed out")
        traffic._http_json = boom
        row = _row("xray", {"enabled": True, "endpoint": "http://127.0.0.1:19001",
                            "format": "xray-debug-vars"})
        self.assertFalse(row["supported"])
        self.assertIn("读数失败", row["reason"])
        self.assertIn("19001", row["reason"], "得告诉用户是哪个端口读不到")

    def test_non_loopback_endpoint_is_refused(self):
        orig = traffic._http_json
        self.addCleanup(setattr, traffic, "_http_json", orig)
        traffic._http_json = lambda url, **kw: {"up": 1}
        row = _row("xray", {"enabled": True, "endpoint": "http://198.51.100.10:19001",
                            "format": "xray-debug-vars"})
        self.assertFalse(row["supported"],
                         "非回环 stats 端点一律拒绝（不许把面板变成任意 URL 探测器）")

    def test_hy2_reads_secret_from_file_not_inline(self):
        orig = traffic._http_json
        self.addCleanup(setattr, traffic, "_http_json", orig)
        seen = {}

        def fake(url, headers=None, **kw):
            seen[url] = headers or {}
            if url.endswith("/traffic"):
                return {"user": {"user": {"tx": 30, "rx": 20}}}
            return {"user": 2}
        traffic._http_json = fake
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".secret", delete=False) as fh:
            fh.write("s3cr3t-value\n")
            path = fh.name
        self.addCleanup(os.unlink, path)
        row = _row("hysteria2", {"enabled": True, "endpoint": "http://127.0.0.1:19002",
                                 "format": "hy2-traffic", "granularity": "aggregate",
                                 "secret_file": path})
        self.assertTrue(row["supported"])
        self.assertEqual((row["download_total"], row["upload_total"]), (30, 20))
        self.assertEqual(row["active_connections"], 2)
        self.assertEqual(seen["http://127.0.0.1:19002/traffic"].get("Authorization"),
                         "s3cr3t-value", "secret 必须从 0600 文件读出来再当 Authorization 头")

    def test_secret_never_appears_in_payload(self):
        orig = traffic._http_json
        self.addCleanup(setattr, traffic, "_http_json", orig)
        traffic._http_json = lambda url, **kw: {"user": {"user": {"tx": 1, "rx": 1}}}
        row = _row("hysteria2", {"enabled": True, "endpoint": "http://127.0.0.1:19002",
                                 "format": "hy2-traffic", "granularity": "aggregate"})
        self.assertNotIn("secret", str(row).lower(),
                         "回给前端的行里不许出现 secret 字样/值")


class SnapshotShapeTests(unittest.TestCase):
    """整份快照的**形状**不变量：不论这台机器上有几个内核、读不读得到，都必须成立。

    故意不在这里打桩（打全局 patch 在整包一起跑时会被别的模块覆盖）——只断言
    "四个内核、顺序固定、读不到必须给原因"这些与运行环境无关的性质。
    """

    def test_snapshot_always_has_four_kernels_in_order(self):
        snap = traffic.snapshot()
        self.assertEqual([k["kernel"] for k in snap["kernels"]],
                         ["mihomo", "xray", "hysteria2", "sing-box"])
        self.assertIn("granularity", snap["note"])

    def test_snapshot_never_raises_when_kctl_missing(self):
        snap = traffic.snapshot()
        for row in snap["kernels"]:
            self.assertIn("supported", row)
            if not row["supported"]:
                self.assertTrue(row.get("reason"), f"{row['kernel']} 不给原因就是骗人")


if __name__ == "__main__":
    unittest.main()
