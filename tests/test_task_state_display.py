"""活动与日志：任务 state → 中文/色调必须与 `/api/tasks` 的真实值对齐。

RN 2026-12-09：`state=succeeded` 显示成「运行中」，页面顶部却写「成功 30 /
进行中 0」。根因是通用 `StatusPill` 把服务状态与任务状态混在一组判断里
（`active/running/enabled/succeeded` 都渲染成「运行中」）。

修复：任务状态单独一份映射（`TaskStateBadge`），活动与日志表格与任务抽屉共用。
本测试钉住 succeeded/failed/running/queued/cancelled 五个真实值，防止回退。
"""
from __future__ import annotations

import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RUNNER = os.path.join(ROOT, "web", "src", "components", "ActionRunner.tsx")
OPS = os.path.join(ROOT, "web", "src", "pages", "Operations.tsx")


def _read(path: str) -> str:
    with open(path, encoding="utf-8") as fh:
        return fh.read()


class TaskStateMappingTests(unittest.TestCase):
    def setUp(self):
        self.runner = _read(RUNNER)
        self.ops = _read(OPS)

    def _pair(self, state: str) -> tuple[str, str]:
        m = re.search(rf"{state}:\s*\{{\s*label:\s*'([^']+)',\s*tone:\s*'([^']+)'",
                      self.runner)
        self.assertIsNotNone(m, f"缺少 {state} 的任务状态映射")
        return m.group(1), m.group(2)

    def test_succeeded_is_success_and_green(self):
        self.assertEqual(self._pair("succeeded"), ("成功", "ok"))

    def test_failed_is_failure_and_red(self):
        self.assertEqual(self._pair("failed"), ("失败", "bad"))

    def test_running_and_pending_are_in_progress(self):
        for state in ("running", "pending"):
            self.assertEqual(self._pair(state), ("进行中", "info"))
        for state in ("queued", "dispatched"):
            self.assertEqual(self._pair(state)[0], "排队中" if state == "queued" else "已下发")

    def test_cancelled_is_cancelled(self):
        self.assertEqual(self._pair("cancelled"), ("已取消", "neutral"))
        self.assertEqual(self._pair("canceled"), ("已取消", "neutral"))

    def test_task_views_use_task_state_badge_not_service_status_pill(self):
        self.assertIn("<TaskStateBadge state={t.state} />", self.ops)
        self.assertNotIn("<StatusPill state={t.state}", self.ops)
        self.assertIn("<TaskStateBadge state={task.state} />", self.runner)
        self.assertNotIn("<StatusPill state={task.state}", self.runner)


if __name__ == "__main__":
    unittest.main()
