"""QA D-1 回归：会话建了但 WS 从未连上，必须被回收而不是占着远端面板锁。"""
import os
import sys
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc.pty.manager import PtyManager  # noqa: E402


class AbandonedSessionTests(unittest.TestCase):
    def test_unconsumed_ticket_session_is_reaped(self):
        mgr = PtyManager(ticket_ttl=0.05)
        sid = mgr.create(actor="qa", host="local", project_id="demo",
                         action_id="node.create",
                         argv=["bash", "-c", "sleep 30"], env={})
        mgr.issue_ticket(sid, "qa")
        entry = mgr.get(sid, "qa")
        self.assertFalse(entry.get("ticket_consumed"))

        time.sleep(0.15)          # 票据过期，但 WS 一直没连
        killed = mgr.sweep()
        self.assertIn(sid, killed)
        hint = mgr.reconnect_hint(sid, "qa")
        self.assertFalse(hint.get("reconnectable"))
        self.assertEqual(hint.get("reason"), "abandoned")

    def test_consumed_ticket_session_is_not_reaped_as_abandoned(self):
        mgr = PtyManager(ticket_ttl=0.05)
        sid = mgr.create(actor="qa", host="local", project_id="demo",
                         action_id="node.create",
                         argv=["bash", "-c", "sleep 30"], env={})
        ticket = mgr.issue_ticket(sid, "qa")
        mgr.consume_ticket(sid, ticket, "qa")
        time.sleep(0.15)
        self.assertNotIn(sid, mgr.sweep())
        self.assertTrue(mgr.reconnect_hint(sid, "qa").get("reconnectable"))
        mgr.close(sid, "qa")


if __name__ == "__main__":
    unittest.main()
