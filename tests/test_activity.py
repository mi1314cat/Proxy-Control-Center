"""首页「最近活动」聚合（activity.collect）的回归测试。"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))


class ActivityTests(unittest.TestCase):
    def setUp(self):
        from pcc.db import Database
        self.tmp = tempfile.mkdtemp(prefix="pcc-activity-")
        self.db = Database(os.path.join(self.tmp, "pcc.db"))
        self.db.init()

    def _task(self, tid, state, ts, title="重启服务", project="xray"):
        self.db.insert("tasks", {
            "id": tid, "action": "service.restart", "title": title,
            "host_id": "local", "project_id": project, "role": "server",
            "state": state, "created_at": ts, "ended_at": ts + 1,
            "created_by": "admin", "error": "boom" if state == "failed" else "",
        })

    def _audit(self, action, ts, target="local", detail=None):
        self.db.insert("audit", {
            "ts": ts, "actor": "admin", "action": action, "target": target,
            "ip": "127.0.0.1", "result": "ok",
            "detail": json.dumps(detail) if detail else "",
        })

    def test_merges_and_sorts_desc(self):
        from pcc import activity
        self._task("t1", "succeeded", 100)
        self._audit("config.read", 200)
        self._task("t2", "failed", 300)
        items = activity.collect(self.db, 10)
        self.assertEqual([i["ts"] for i in items], [301, 200, 101])

    def test_tone_mapping(self):
        from pcc import activity
        self._task("t1", "failed", 10)
        self._task("t2", "succeeded", 20)
        self._audit("node.delete", 30)
        by_id = {i["id"]: i for i in activity.collect(self.db, 10)}
        self.assertEqual(by_id["task:t1"]["tone"], "err")
        self.assertEqual(by_id["task:t2"]["tone"], "ok")
        self.assertEqual(by_id["audit:1"]["tone"], "warn")   # 破坏性动作

    def test_empty_db_returns_empty(self):
        from pcc import activity
        self.assertEqual(activity.collect(self.db, 10), [])

    def test_limit_is_clamped(self):
        from pcc import activity
        for i in range(5):
            self._task(f"t{i}", "succeeded", i)
        self.assertEqual(len(activity.collect(self.db, 3)), 3)
        self.assertLessEqual(len(activity.collect(self.db, 999)), 5)
        self.assertEqual(len(activity.collect(self.db, 0)), 1)

    def test_audit_detail_is_not_dumped_raw(self):
        from pcc import activity
        self._audit("config.read", 10, detail={"path": "/etc/xray/conf/01.json",
                                              "role": "server", "redacted": True})
        item = activity.collect(self.db, 5)[0]
        self.assertIn("path=", item["detail"])
        self.assertNotIn("{", item["detail"])

    def test_missing_tables_do_not_raise(self):
        from pcc import activity
        class _Broken:
            def q(self, *a, **k):
                raise RuntimeError("no such table")
        self.assertEqual(activity.collect(_Broken(), 5), [])


if __name__ == "__main__":
    unittest.main()
