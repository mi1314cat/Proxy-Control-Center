"""`POST /api/subscriptions` 的 TTL/次数口径（不静默永久/不限）。

和 CLI 服务层对齐：默认 30 天 / 20 次；0/负数 400；永久/不限次必须显式
`permanent=true` 且 `confirm=subscribe.permanent`。旧永久订阅照常可读/可解析。
"""
from __future__ import annotations

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))
sys.path.insert(0, os.path.join(ROOT, "tests"))

from test_security_audit import AuditBase  # noqa: E402


class SubscriptionCreateApiTests(AuditBase):
    def setUp(self):
        super().setUp()
        self.make_user()
        self.cookie, self.csrf = self.cookie_of("admin")

    def _post(self, body: dict):
        return self.request("POST", "/api/subscriptions", body,
                            cookie=self.cookie, csrf=self.csrf)

    def _rows(self):
        return [dict(r) for r in self.db.q("SELECT * FROM subscriptions")]

    def test_create_defaults_are_30_days_and_20_syncs(self):
        st, out = self._post({"label": "demo", "kernels": ["xray"]})
        self.assertEqual(st, 200, out)
        self.assertTrue(out.get("ok"))
        rows = self._rows()
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["max_syncs"], 20)
        self.assertIsNotNone(row["ttl_expires_at"])
        self.assertAlmostEqual(float(row["ttl_expires_at"]) - float(row["created_at"]),
                               30 * 86400, delta=2)

    def test_zero_and_negative_limits_are_rejected(self):
        for ttl_days, max_syncs in ((0, 20), (30, 0), (-1, 20), (30, -2),
                                    (30, 1.5), (30, True), (False, 20)):
            with self.subTest(ttl_days=ttl_days, max_syncs=max_syncs):
                body = {"label": "bad", "kernels": ["xray"]}
                if ttl_days is not None:
                    body["ttl_days"] = ttl_days
                body["max_syncs"] = max_syncs
                st, out = self._post(body)
                self.assertEqual(st, 400, out)
                self.assertEqual(out.get("error", {}).get("code"), "bad_request", out)
        self.assertEqual(self._rows(), [], "被拒绝的创建不得静默产生永久订阅")

    def test_permanent_requires_explicit_confirmation(self):
        st, out = self._post({"label": "forever", "kernels": ["xray"],
                              "permanent": True})
        self.assertEqual(st, 400, out)
        self.assertEqual(self._rows(), [])
        # permanent 不能混带有限期参数（避免"以为有限期其实永久"的歧义）
        st, out = self._post({"label": "forever", "kernels": ["xray"],
                              "permanent": True,
                              "confirm": "subscribe.permanent",
                              "ttl_days": 30})
        self.assertEqual(st, 400, out)
        self.assertEqual(self._rows(), [])
        st, out = self._post({"label": "forever", "kernels": ["xray"],
                              "permanent": True,
                              "confirm": "subscribe.permanent"})
        self.assertEqual(st, 200, out)
        rows = self._rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["max_syncs"], 0)
        self.assertIsNone(rows[0]["ttl_expires_at"])

    def test_existing_permanent_subscription_still_readable_and_resolvable(self):
        legacy = self.ctx.subscriptions.create(
            label="legacy-forever", kernels=["xray"], ttl_seconds=None, max_syncs=0)
        token = legacy["token"]
        st, out = self.request("GET", "/api/subscriptions",
                               cookie=self.cookie, csrf=self.csrf)
        self.assertEqual(st, 200, out)
        hit = next(s for s in out["subscriptions"] if s["label"] == "legacy-forever")
        self.assertIsNone(hit["expires_at"])
        self.assertEqual(hit["max_syncs"], 0)
        self.assertEqual(hit["state"], "active")
        resolved = self.ctx.subscriptions.resolve(token)
        self.assertIsNotNone(resolved)
        self.assertEqual(resolved["label"], "legacy-forever")
        self.assertEqual(resolved["max_syncs"], 0)


if __name__ == "__main__":
    unittest.main()
