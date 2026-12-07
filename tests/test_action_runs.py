"""进行中动作的持久登记：`action_runs`（「上次操作没做完，终端已断开」）。

用户现场（RN 2026-12-07）：

    卸载/安装这类动作走网页终端；删到一半终端断开，PCC 刷新后既不提示"上次没做完"，
    又只会把旧快照当现状（甚至看起来还在运行）。

PTY 会话只在内存里，浏览器一断/服务一重启就没有任何痕迹。所以这里钉住：

  1. `state_for_exit()` 的判定表：正常退出→done；非 0/被信号→failed；
     断开/关闭/浏览器走了→interrupted（**退出码 0 也不能算完成** —— RN 事故里
     第一段会话就是 exit 0，但它把单元留在了 failed）。
  2. `start()` / `finish()` / `open_runs()` 的 DB 行为：in_progress 落库、幂等收尾、
     "会话已经不在内存里"的行在读取时改判 interrupted（服务重启/清扫竞态兜底）。
  3. 路线：登记带开始时间、会话 id、动作、项目；`open_runs()` 附带内核当前
     `state_health`，页面横幅据此说清"现在是什么状态"。
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc import actionruns  # noqa: E402
from pcc.context import Ctx  # noqa: E402
from pcc.db import Database  # noqa: E402


class StateForExitTest(unittest.TestCase):
    """纯函数判定表。"""

    def test_normal_exit_is_done(self):
        self.assertEqual(actionruns.state_for_exit(
            running=False, exit_code=0, signal=None, reason="exit"), "done")

    def test_browser_disconnect_is_interrupted_even_with_exit_zero(self):
        # 关键回归：RN 事故里第一段会话 exit_code=0，动作却只做了一半。
        self.assertEqual(actionruns.state_for_exit(
            running=False, exit_code=0, signal=None, reason="eof"), "interrupted")
        self.assertEqual(actionruns.state_for_exit(
            running=False, exit_code=0, signal=None, reason="abandoned"), "interrupted")

    def test_still_running_when_page_asks_is_interrupted(self):
        self.assertEqual(actionruns.state_for_exit(
            running=True, exit_code=None, signal=None, reason=""), "interrupted")

    def test_nonzero_exit_is_failed(self):
        self.assertEqual(actionruns.state_for_exit(
            running=False, exit_code=23, signal=None, reason="exit"), "failed")

    def test_signal_kill_is_failed(self):
        self.assertEqual(actionruns.state_for_exit(
            running=False, exit_code=None, signal=15, reason="exit"), "failed")


class _FakePty:
    """只实现 open_runs() 用到的 list_for()。"""

    def __init__(self, sessions=None):
        self.sessions = sessions or []

    def list_for(self, actor):
        return list(self.sessions)


class ActionRunsDbTest(unittest.TestCase):
    def setUp(self):
        self.db = Database(os.path.join(tempfile.mkdtemp(prefix="pcc-runs-"), "t.db"))
        self.db.init()
        self.db.insert("hosts", {"id": "h1", "name": "rn", "kind": "remote",
                                 "enabled": 1, "created_at": 1.0, "updated_at": 1.0})
        self.ctx = Ctx(db=self.db, auth=None, hub=None, reg=None, cfg=None)
        self.ctx.pty = _FakePty()

    def _start(self, **kw):
        base = dict(host_id="h1", project_id="xray", action_id="core.uninstall.server",
                    role="server", title="卸载 Xray 服务端", session_id="pty_abc",
                    actor="admin")
        base.update(kw)
        return actionruns.start(self.ctx, **base)

    def test_start_records_time_session_and_in_progress(self):
        rid = self._start()
        row = self.db.q1("SELECT * FROM action_runs WHERE id=?", (rid,))
        self.assertEqual(row["state"], "in_progress")
        self.assertEqual(row["session_id"], "pty_abc")
        self.assertGreater(row["started_at"], 0)
        self.assertIsNone(row["ended_at"])

    def test_finish_is_idempotent(self):
        self._start()
        self.ctx.pty = _FakePty([])
        actionruns.finish(self.ctx, "pty_abc", state="done", reason="ok", exit_code=0)
        actionruns.finish(self.ctx, "pty_abc", state="failed", reason="late", exit_code=1)
        row = self.db.q1("SELECT * FROM action_runs WHERE session_id='pty_abc'")
        self.assertEqual(row["state"], "done")

    def test_open_runs_marks_dead_session_interrupted(self):
        # 会话已经不在内存里（浏览器关了/服务重启）：读取时改判，刷新后不再"进行中"。
        self._start()
        runs = actionruns.open_runs(self.ctx, host_id="h1", actor="admin")
        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0]["state"], "interrupted")
        self.assertIn("终端已断开", runs[0]["reason"])
        self.assertFalse(runs[0]["running"])

    def test_open_runs_keeps_live_running_session(self):
        self._start()
        self.ctx.pty = _FakePty([{"id": "pty_abc", "running": True}])
        runs = actionruns.open_runs(self.ctx, host_id="h1", actor="admin")
        self.assertEqual(runs[0]["state"], "in_progress")
        self.assertTrue(runs[0]["running"])

    def test_open_runs_carries_current_core_health(self):
        self._start()
        self.db.insert("cores", {
            "host_id": "h1", "project_id": "xray", "role": "server",
            "installed": 0, "state_health": "half_installed",
            "health_reason": "缺 ExecStart 指向的内核二进制",
            "service_name": "xrayls.service",
        })
        runs = actionruns.open_runs(self.ctx, host_id="h1", actor="admin")
        self.assertEqual(runs[0]["core"]["state_health"], "half_installed")
        self.assertIn("二进制", runs[0]["core"]["health_reason"])

    def test_done_runs_are_not_returned(self):
        self._start()
        actionruns.finish(self.ctx, "pty_abc", state="done", reason="", exit_code=0)
        self.assertEqual(actionruns.open_runs(self.ctx, host_id="h1", actor="admin"), [])

    def test_old_runs_are_not_returned(self):
        rid = self._start()
        self.db.execute("UPDATE action_runs SET started_at=? WHERE id=?",
                        (time.time() - actionruns.RECENT_WINDOW - 10, rid))
        self.assertEqual(actionruns.open_runs(self.ctx, host_id="h1", actor="admin"), [])

    def test_record_exit_marks_interrupted_on_disconnect(self):
        self._start()
        actionruns.record_exit(self.ctx, "pty_abc", running=False, exit_code=0,
                               signal=None, reason="abandoned")
        row = self.db.q1("SELECT * FROM action_runs WHERE session_id='pty_abc'")
        self.assertEqual(row["state"], "interrupted")
        self.assertIn("断开", row["reason"])

    def test_restart_heals_in_progress_rows(self):
        # 服务重启：内存里的会话没了，DB 里的 in_progress 必须改判，不能永远"进行中"。
        self._start()
        self.db.init()
        row = self.db.q1("SELECT * FROM action_runs WHERE session_id='pty_abc'")
        self.assertEqual(row["state"], "interrupted")
        self.assertIsNotNone(row["ended_at"])


if __name__ == "__main__":
    unittest.main()
