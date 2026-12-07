"""「本机可达」与「公网可达」分层：界面只显示本机这一层（防回归）。

用户原话（2026-12，推翻了"把两层并列展示"的旧方案）：

> "云安全组这个作为服务器服务商上的策略，我们这个可以不显示。不然看起来不简洁。
>  而且有一个黄色的，看起来不舒服，让人感觉无法使用。"

所以这一组测试盯三件事：

  1. **界面里彻底没有"主机之外"的可见文案** —— 不是"藏起来"，是源码里不许再有
     `云安全组` / `安全组` / `整段放行` / `未整段` 这几个词（grep 式防回归，扫 web/src）。
  2. **节点行只有一档本机状态**：首端口 已放行 / 未放行 / —（已放行时**不产生 warn 级样式**，
     也不再并列"区间未整段"）。
  3. **体检里的 `firewall.range_hint` 从 warn 降级成 info**：中性、默认折叠、
     不计入「需要注意」、不给修复按钮；内核原始 level 留在 `kernel_level` 里。

数据全部来自合成 payload（`doctor_view` 是纯函数），不碰任何服务、不发网络请求。
"""
from __future__ import annotations

import os
import re
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB = os.path.join(ROOT, "web", "src")
sys.path.insert(0, os.path.join(ROOT, "server"))

#: 界面不许出现的词（都是"主机之外"的策略口径）
BANNED_VISIBLE = ("云安全组", "安全组", "整段放行", "未整段")


def _read(*parts: str) -> str:
    with open(os.path.join(*parts), encoding="utf-8") as fh:
        return fh.read()


def _walk_web() -> list[str]:
    out: list[str] = []
    for dirpath, dirnames, filenames in os.walk(WEB):
        dirnames[:] = [d for d in dirnames if d not in ("node_modules", "dist")]
        for fn in filenames:
            if fn.endswith((".tsx", ".ts")):
                out.append(os.path.join(dirpath, fn))
    return out


class NoExternalPolicyCopyTest(unittest.TestCase):
    """① 界面源码里不再有"云安全组 / 整段放行"这类可见文案。"""

    def test_no_cloud_or_range_wording_anywhere_in_ui(self):
        hits: list[str] = []
        for path in _walk_web():
            text = _read(path)
            for word in BANNED_VISIBLE:
                if word in text:
                    hits.append(f"{os.path.relpath(path, ROOT)}: {word}")
        self.assertEqual(hits, [], "界面里还残留主机之外策略的文案：" + "; ".join(hits))

    def test_workspace_does_not_render_the_cloud_block(self):
        src = _read(WEB, "components", "Hy2Workspace.tsx")
        # 后端仍会返回这个字段（API/诊断用），但前端**不画**
        self.assertNotIn("cloud_security_group.text", src)
        self.assertNotIn("cloudSecurityGroup", src)

    def test_backend_keeps_it_for_diagnostics(self):
        src = _read(ROOT, "server", "pcc", "hy2.py")
        # 诊断仍然可查：字段与原文都在，只是不进界面用的 notes
        self.assertIn('"cloud_security_group"', src)
        self.assertIn("CLOUD_SECURITY_GROUP_NOTE", src)
        self.assertIn("_is_external_firewall_note", src)
        self.assertIn('"diagnostic_notes"', src)


class NodeRowOnlyLocalStateTest(unittest.TestCase):
    """② 节点行只显示本机这一层；已放行时不产生 warn 级样式。"""

    def setUp(self):
        self.src = _read(WEB, "components", "Hy2Workspace.tsx")

    def _cell(self) -> str:
        """截出「首端口」那一格（从注释到 </td>），只在这段里断言。"""
        start = self.src.index("只讲**本机**这一层")
        end = self.src.index("</td>", start)
        return self.src[start:end]

    def test_first_port_cell_has_no_range_marker(self):
        cell = self._cell()
        self.assertNotIn("hop_range_open", cell)
        self.assertNotIn("未整段", cell)
        self.assertNotIn("text-warn", cell)

    def test_allowed_state_is_neutral_ok_badge(self):
        cell = self._cell()
        # 已放行 → 中性绿点 + "首端口 <端口> 已放行"；不给 warn/bad
        self.assertIn('tone="ok"', cell)
        self.assertIn("已放行", cell)
        self.assertNotIn('tone="warn"', cell)
        self.assertNotIn('tone="bad"', cell.split("first_port_open === false")[0])

    def test_hop_note_is_neutral_faint_not_warning(self):
        # 跳跃只剩一句中性说明（text-faint），不是黄条
        m = re.search(r"\{n\.hop\?\.enabled\s*\n\s*\? <div className=\{?([^}]*)\}?>", self.src)
        self.assertIsNotNone(m, "没找到跳跃的中性说明")
        self.assertIn("text-faint", m.group(1))
        self.assertNotIn("warn", m.group(1))

    def test_help_explains_nat_before_filter(self):
        # 「为什么宿主只需首端口」必须讲原理（nat 先于 filter/INPUT）
        self.assertIn("nat 先于 filter/INPUT", self.src)
        # 并且给出「—」的口径：没读到 ≠ 没放行
        self.assertIn("防火墙状态没读到", self.src)


class DoctorInfoDowngradeTest(unittest.TestCase):
    """③ 体检：range_hint 降级成 info（中性/折叠/不计数/不修复），内核原文保留。"""

    def _view(self, level: str = "warn", hop: bool = True,
              first_open=True, range_open=False):
        from pcc import hy2
        data = {
            "role": "server",
            "scope": {"mode": "name", "node": "hnode1401"},
            "version": {"core": "2.14.0", "panel": "2.1", "kctl": 15},
            "summary": {"ok": 0, "warn": 1, "error": 0, "unknown": 0},
            "checks": [{
                "id": "firewall.range_hint", "level": level,
                "title": "跳跃区间整段放行",
                "detail": "区间 10000-10009 没有在宿主防火墙整段放行；云安全组必须整段放行 UDP",
                "evidence": {"hop_enabled": hop, "range": "10000-10009",
                             "first_port_open": first_open, "hop_range_open": range_open,
                             "backend": "ufw",
                             "why_host_needs_first_only": "nat 先于 filter；但云安全组要放行整段"},
                "why": "跳跃区间靠整段可达；云安全组必须整段放行",
                "docs": "FEATURES.zh.md §3.2.1",
                "fix": {"kind": "action", "action": "server.firewall.allow",
                        "params": {"node": "hnode1401", "port": 10000, "proto": "udp"},
                        "command": "kctl server firewall allow --port 10000",
                        "label": "放行首端口"},
            }],
            "nodes": [{"name": "hnode1401", "level": "ok", "active": True}],
        }
        return hy2.doctor_view(data)

    def test_warn_becomes_info_and_warn_count_drops(self):
        view = self._view()
        c = view["checks"][0]
        self.assertEqual(c["level"], "info")
        self.assertEqual(c["kernel_level"], "warn")
        self.assertEqual(c["tone"], "neutral")
        self.assertEqual(view["summary"]["warn"], 0)
        self.assertEqual(view["summary"]["info"], 1)

    def test_detail_copy_has_no_cloud_wording(self):
        view = self._view()
        c = view["checks"][0]
        for word in BANNED_VISIBLE:
            self.assertNotIn(word, c["detail"], word)
            self.assertNotIn(word, c["why"], word)
            self.assertNotIn(word, str(c["evidence"]), word)
        # 原文留档（诊断用），但不在 detail 里
        self.assertIn("整段", c["kernel_detail"])
        self.assertIn("云安全组", c["kernel_why"])

    def test_title_is_rewritten_even_when_kernel_says_ok(self):
        # 单端口节点：内核给 ok，但 title 仍是"跳跃区间整段放行" → 界面会看到那四个字
        view = self._view(level="ok", hop=False, range_open=True)
        c = view["checks"][0]
        self.assertEqual(c["level"], "ok")             # 结论不重算
        self.assertNotIn("整段", c["title"])
        self.assertIn("宿主侧", c["title"])
        self.assertNotIn("整段", c["detail"])

    def test_info_gets_no_fix_entry(self):
        view = self._view()
        fix = view["checks"][0]["fix"]
        self.assertEqual(fix["kind"], "none")
        self.assertIsNone(fix["dispatch"])

    def test_info_does_not_make_a_healthy_machine_look_broken(self):
        # 单端口 / 区间已放行 → 内核 ok；这里验证 all_ok 在"ok + info"时成立
        view = self._view(level="warn", hop=False)
        self.assertEqual(view["summary"]["info"], 1)      # 只有 warn 才降级；ok→ok
        # 全部 ok + info → 视为通过（不让健康机器因为一条提示变成"有问题"）
        from pcc import hy2
        data = {"role": "server", "scope": {"mode": "name", "node": "n1"},
                "checks": [{"id": "service.running", "level": "ok"},
                           {"id": "firewall.range_hint", "level": "warn",
                            "evidence": {"hop_enabled": True, "first_port_open": True,
                                         "hop_range_open": False}}]}
        v = hy2.doctor_view(data)
        self.assertTrue(v["all_ok"], v["summary"])
        self.assertEqual(v["summary"]["warn"], 0)

    def test_info_note_explains_why(self):
        view = self._view()
        self.assertTrue(any("提示" in n and "kernel_level" in n for n in view["notes"]),
                        view["notes"])

    def test_frontend_level_table_has_info_as_neutral(self):
        src = _read(WEB, "lib", "hy2Doctor.ts")
        self.assertIn("info: { label: '提示', tone: 'neutral'", src)
        self.assertIn("['error', 'warn', 'unknown', 'info', 'ok']", src)
        self.assertIn("isDoctorAllHealthy", src)
        # 摘要文案不把 info 算进"需要注意"
        self.assertIn("if (summary.warn || summary.unknown) return 'warn'", src)


if __name__ == "__main__":       # pragma: no cover
    unittest.main()
