"""四合一订阅核心回归测试。"""
from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))


def _fresh_modules():
    for m in [m for m in list(sys.modules)
              if m in ("main", "pcc") or m.startswith("pcc.")]:
        del sys.modules[m]


class SubTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-sub-")
        os.environ["PCC_ROLE"] = "server"
        os.environ["PCC_ETC_DIR"] = os.path.join(self.tmp, "etc")
        os.environ["PCC_DATA_DIR"] = os.path.join(self.tmp, "data")
        _fresh_modules()
        from pcc.db import Database
        from pcc.subscriptions import SubscriptionManager
        self.db = Database(os.path.join(self.tmp, "pcc.db"))
        self.db.init()
        self.provider_calls = []

        def provider(kernel):
            self.provider_calls.append(kernel)
            return {"available": True, "format": "json", "content": f"content-{kernel}",
                    "bytes": 10, "generated_at": time.time(), "count": 1}

        self.provider = provider
        self.mgr = SubscriptionManager(self.db, provider)
        self.sub = self.mgr.create(label="test", kernels=["xray", "mihomo", "sing-box", "hysteria2"],
                                   max_syncs=0)
        self.token = self.sub["token"]
        self.sid = self.sub["id"]

    def tearDown(self):
        for k in ("PCC_ROLE", "PCC_ETC_DIR", "PCC_DATA_DIR"):
            os.environ.pop(k, None)
        _fresh_modules()

    def _count(self):
        row = self.db.q1("SELECT sync_count FROM subscriptions WHERE id=?", (self.sid,))
        return int(row["sync_count"])

    # 1. 完整同步
    def test_full_sync_increments_once(self):
        before = self._count()
        man = self.mgr.manifest(self.token)
        ticket = man["sync_ticket"]
        for k in ["xray", "mihomo", "sing-box", "hysteria2"]:
            self.mgr.fetch_channel(self.token, k, ticket=ticket)
        after = self._count()
        self.assertEqual(after - before, 1)

    # 2. 单通道同步
    def test_single_channel_sync_increments_once(self):
        before = self._count()
        man = self.mgr.manifest(self.token)
        ticket = man["sync_ticket"]
        self.mgr.fetch_channel(self.token, "xray", ticket=ticket)
        after = self._count()
        self.assertEqual(after - before, 1)

    # 3. 同一 ticket 重复拉取通道不计数
    def test_repeat_fetch_no_increment(self):
        man = self.mgr.manifest(self.token)
        ticket = man["sync_ticket"]
        self.mgr.fetch_channel(self.token, "xray", ticket=ticket)
        before = self._count()
        self.mgr.fetch_channel(self.token, "xray", ticket=ticket)
        self.mgr.fetch_channel(self.token, "mihomo", ticket=ticket)
        after = self._count()
        self.assertEqual(after, before)

    # 4. 缺 ticket -> 401
    def test_missing_ticket_401(self):
        from pcc.util import ApiError
        man = self.mgr.manifest(self.token)
        with self.assertRaises(ApiError) as ctx:
            self.mgr.fetch_channel(self.token, "xray", ticket=None)
        self.assertEqual(ctx.exception.status, 401)

    # 5. 别的订阅的 ticket -> 401/403
    def test_foreign_ticket_rejected(self):
        from pcc.util import ApiError
        other = self.mgr.create(label="other", kernels=["xray"], max_syncs=0)
        man2 = self.mgr.manifest(other["token"])
        with self.assertRaises(ApiError) as ctx:
            self.mgr.fetch_channel(self.token, "xray", ticket=man2["sync_ticket"])
        self.assertIn(ctx.exception.status, (401, 403))

    # 6. 失败请求不计数
    def test_failed_request_no_increment(self):
        before = self._count()
        from pcc.util import ApiError
        try:
            self.mgr.manifest("totally-invalid-token")
        except ApiError:
            pass
        after = self._count()
        self.assertEqual(after, before)

    # 7. max_syncs 耗尽 -> 429 且不再扣减
    def test_quota_exhausted(self):
        from pcc.util import ApiError
        sub = self.mgr.create(label="q", kernels=["xray"], max_syncs=1)
        tok = sub["token"]
        sid = sub["id"]
        self.mgr.manifest(tok)  # consume
        before = self.db.scalar("SELECT sync_count FROM subscriptions WHERE id=?", (sid,))
        with self.assertRaises(ApiError) as ctx:
            self.mgr.manifest(tok)
        self.assertEqual(ctx.exception.status, 429)
        after = self.db.scalar("SELECT sync_count FROM subscriptions WHERE id=?", (sid,))
        self.assertEqual(after, before)

    # 8. 过期 -> 410; 撤销 -> 410; 禁用 -> 403
    def test_state_and_ttl(self):
        from pcc.util import ApiError
        # expired
        sub = self.mgr.create(label="exp", kernels=["xray"], ttl_seconds=-10)
        tok = sub["token"]
        with self.assertRaises(ApiError) as ctx:
            self.mgr.manifest(tok)
        self.assertEqual(ctx.exception.status, 410)

        # revoked
        sub2 = self.mgr.create(label="rev", kernels=["xray"])
        self.mgr.revoke(sub2["id"])
        with self.assertRaises(ApiError) as ctx:
            self.mgr.manifest(sub2["token"])
        self.assertEqual(ctx.exception.status, 410)

        # disabled
        sub3 = self.mgr.create(label="dis", kernels=["xray"])
        self.mgr.disable(sub3["id"])
        with self.assertRaises(ApiError) as ctx:
            self.mgr.manifest(sub3["token"])
        self.assertEqual(ctx.exception.status, 403)

    # 9. 无效 token -> 404 且不泄露
    def test_invalid_token_404(self):
        from pcc.util import ApiError
        with self.assertRaises(ApiError) as ctx:
            self.mgr.manifest("nope-token")
        self.assertEqual(ctx.exception.status, 404)
        self.assertIsNone(self.mgr.resolve("nope-token"))

    # 10. Authorization header 优先于 ?ticket=
    def test_header_priority(self):
        from pcc.web import Request, Router, App
        router = Router()
        ctx = type("Ctx", (), {})()
        ctx.db = self.db
        ctx.subscriptions = self.mgr
        ctx.content_provider = self.provider
        from pcc.api_sub import register
        register(router, ctx)
        app = App(router, None)

        man = self.mgr.manifest(self.token)
        good_ticket = man["sync_ticket"]
        # header good, query bad -> success
        req = Request()
        req.method = "GET"
        req.path = f"/sub/{self.token}/xray"
        req.query = {"ticket": ["bad-query-ticket"]}
        req.headers = {"authorization": f"Bearer {good_ticket}",
                       "user-agent": "ua"}
        req.client_ip = "127.0.0.1"
        req.ctx = {}
        resp = app.handle(req)
        self.assertEqual(resp.status, 200)

        # only query bad -> fail
        req2 = Request()
        req2.method = "GET"
        req2.path = f"/sub/{self.token}/xray"
        req2.query = {"ticket": ["bad-query-ticket"]}
        req2.headers = {"user-agent": "ua"}
        req2.client_ip = "127.0.0.1"
        req2.ctx = {}
        from pcc.util import ApiError
        try:
            resp2 = app.handle(req2)
            self.assertIn(resp2.status, (401, 403))
        except ApiError as e:
            self.assertIn(e.status, (401, 403))

    # 11. token 不出现在 pull_log
    def test_token_not_in_pull_log(self):
        man = self.mgr.manifest(self.token)
        ticket = man["sync_ticket"]
        self.mgr.fetch_channel(self.token, "xray", ticket=ticket)
        rows = self.db.q("SELECT * FROM pull_log")
        for r in rows:
            d = dict(r)
            blob = str(d)
            self.assertNotIn(self.token, blob)
            self.assertNotIn(ticket, blob)


if __name__ == "__main__":
    unittest.main()
