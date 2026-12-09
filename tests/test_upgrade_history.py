"""升级安全网：历史/状态必须来自内核真源，且回滚结果要能被前端区分。

用户要的是："更新内核如果搞挂了，要自动回退、告诉我是升级导致的、有日志、Web 能看到。"
内核侧负责"回退 + 写日志"，PCC 侧负责"如实透传 + 让面板画出来"。
"""
from __future__ import annotations

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc import kernel_upgrade as ku, kernelcli  # noqa: E402


class UpgradeHistoryTests(unittest.TestCase):
    def setUp(self):
        self._caps, self._call, self._find = (
            kernelcli.capabilities, kernelcli.call, kernelcli.find_kctl)

    def tearDown(self):
        (kernelcli.capabilities, kernelcli.call, kernelcli.find_kctl) = (
            self._caps, self._call, self._find)

    def _supported(self, ok=True):
        kernelcli.find_kctl = lambda p: "/tmp/kctl.sh"
        kernelcli.capabilities = lambda p: {"commands": {
            "server.upgrade": {"supported": True}}}

    def test_history_passes_through_kernel_journal(self):
        self._supported()
        kernelcli.call = lambda project, *a, **kw: {
            "ok": True, "data": {
                "current": "26.11.9",
                "last": {"state": "rolled_back", "from": "26.11.9", "to": "26.12.1",
                         "cause": "unit degraded after restart"},
                "journal": "/root/catmi/xray/upgrade-history.jsonl",
                "history": [{"state": "rolled_back"}, {"state": "ok"}]}}
        out = ku.history("xray")
        self.assertTrue(out["supported"])
        self.assertEqual(out["current"], "26.11.9")
        self.assertEqual(out["last"]["state"], "rolled_back")
        self.assertIn("upgrade-history", out["journal"])
        self.assertEqual(len(out["history"]), 2)

    def test_unsupported_kernel_is_reported_not_faked(self):
        kernelcli.find_kctl = lambda p: "/tmp/kctl.sh"
        kernelcli.capabilities = lambda p: {"commands": {
            "server.upgrade": {"supported": False, "reason": "还没实现升级入口"}}}
        out = ku.history("sing-box")
        self.assertFalse(out["supported"])
        self.assertIn("升级入口", out["reason"])
        self.assertEqual(out["history"], [])

    def test_kernel_refusal_is_surfaced(self):
        self._supported()
        def boom(project, *a, **kw):
            raise kernelcli.CliError("xray", "UNSUPPORTED", "没有 --status")
        kernelcli.call = boom
        out = ku.history("xray")
        self.assertFalse(out["supported"])
        self.assertIn("UNSUPPORTED", out["reason"])

    def test_rolled_back_state_maps_to_rolled_back(self):
        """内核说 ROLLED_BACK，任务状态就必须是 rolled_back（前端据此画红色并提示）。"""
        self.assertEqual(ku._state_of("ROLLED_BACK"), "rolled_back")
        self.assertEqual(ku._state_of("ROLLBACK_FAILED"), "rollback_failed")
        self.assertEqual(ku._state_of("OK"), "succeeded")

    def test_result_keeps_cause_and_backup(self):
        doc = {"ok": False, "code": "ROLLED_BACK",
               "message": "已回滚到 26.11.9，本次故障由升级导致",
               "data": {"from": "26.11.9", "to": "26.12.1", "state": "rolled_back",
                        "backup": "/var/backups/x", "cause": "upgrade",
                        "verify": {"unit_active": False}}}
        res = ku._result(doc)
        self.assertEqual(res["kernel_state"], "ROLLED_BACK")
        self.assertEqual(res["data"]["cause"], "upgrade")
        self.assertEqual(res["data"]["backup"], "/var/backups/x")
        self.assertIn("由升级导致", res["message"])
