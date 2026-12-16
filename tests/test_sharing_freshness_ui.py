"""`/sharing` 首屏版本快照（P1：曾短暂显示 1.1.0，服务 health 实际 1.2.0）。

根因：SharedServiceBlock 的版本来自 `/api/cores`（数据库快照），而
`/api/shares/live` 才是实时的；`/sharing` 进入时只读快照，不像 `/cores`
会自动清点（`POST /api/hosts/{id}/scan`），于是升级后首屏复述旧版本。

修法：`/sharing` 首次进入按同一会话节流清点一次（与 `/cores` 共用
`pcc.cores.lastAutoScan`），清点完成后再读 `/api/cores`；手动刷新强制清点；
清点失败时如实提示仍显示上次清点结果（不伪造 1.2.0）。
"""
from __future__ import annotations

import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB = os.path.join(ROOT, "web", "src")


def _read(*parts: str) -> str:
    with open(os.path.join(WEB, *parts), encoding="utf-8") as fh:
        return fh.read()


class SharingFreshnessWiringTests(unittest.TestCase):
    def setUp(self):
        self.src = _read("pages", "Sharing.tsx")

    def test_first_load_scans_before_reading_cores_snapshot(self):
        self.assertIn("shouldAutoScan", self.src)
        self.assertIn("pcc.cores.lastAutoScan", self.src,
                      "必须与 /cores 共用同一会话节流键，避免两页往返重复探测")
        self.assertIn("/scan", self.src)
        scan_at = self.src.index("api.post(`/api/hosts/${encodeURIComponent(hostId)}/scan`)")
        cores_at = self.src.index("api.get<{ cores?: CoreState[] }>('/api/cores')")
        self.assertLess(scan_at, cores_at, "必须先清点快照，再读 /api/cores")
        self.assertIn("onCoresChanged", self.src, "其他页动作后应重拉快照")

    def test_manual_refresh_forces_rescan_and_failure_is_visible(self):
        self.assertIn("forceScan", self.src)
        self.assertIn("load({ forceScan: true })", self.src)
        self.assertIn("onRefresh", self.src)
        self.assertIn("scanError", self.src,
                      "清点失败不能假装版本已刷新，要显示仍为上次清点结果")
        self.assertIn("coresReady", self.src,
                      "快照读完前不要用空 cores 渲染“没检测到共享服务”")

    def test_cores_summary_refresh_reprobes_instead_of_rereading_db(self):
        cores = _read("pages", "Cores.tsx")
        self.assertIn("onRefresh={() => { void scan({ auto: true }) }}", cores)


if __name__ == "__main__":
    unittest.main()
