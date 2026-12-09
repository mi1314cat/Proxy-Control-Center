"""MCP 凭据台账（第一步：token 签发/校验/吊销）。

安全要点（每条都有用例）：
  * 明文只在创建时出现一次，库里只存 sha256；
  * scope 分档且隐含关系正确（rw 含 ro、admin 含 rw+ro）；
  * 未知 scope 直接拒绝，不静默忽略；
  * 吊销后立刻失效；禁用（disabled）的 token 也失效；
  * 校验成功才更新 last_used_at（记账失败不能反过来打断调用）。
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

import types  # noqa: E402

from pcc import db as dbmod, mcp, util  # noqa: E402


class McpTokenTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-mcp-")
        self.ctx = types.SimpleNamespace(db=dbmod.Database(os.path.join(self.tmp, "pcc.db")))
        self.ctx.db.init()

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_create_returns_plaintext_once_and_stores_only_hash(self):
        row, token = mcp.create(self.ctx, "agent-1", "ro")
        self.assertTrue(token.startswith(mcp.TOKEN_PREFIX))
        stored = self.ctx.db.q1("SELECT token_hash FROM mcp_tokens WHERE id=?", (row["id"],))
        self.assertEqual(stored["token_hash"], mcp._hash(token))
        self.assertNotIn(token, stored["token_hash"])
        got = mcp.verify(self.ctx, token)
        self.assertIsNotNone(got)
        self.assertEqual(got["name"], "agent-1")

    def test_scope_implication(self):
        row, _ = mcp.create(self.ctx, "a", "admin")
        self.assertTrue(mcp.has(row, "ro") and mcp.has(row, "rw") and mcp.has(row, "admin"))
        row2, _ = mcp.create(self.ctx, "b", "rw")
        self.assertTrue(mcp.has(row2, "ro"))
        self.assertFalse(mcp.has(row2, "admin"))
        row3, _ = mcp.create(self.ctx, "c", "ro")
        self.assertFalse(mcp.has(row3, "rw"))

    def test_unknown_scope_is_rejected(self):
        with self.assertRaises(util.ApiError):
            mcp.create(self.ctx, "bad", "root")

    def test_empty_name_rejected(self):
        with self.assertRaises(util.ApiError):
            mcp.create(self.ctx, "   ", "ro")

    def test_bad_token_returns_none(self):
        self.assertIsNone(mcp.verify(self.ctx, "nope"))
        self.assertIsNone(mcp.verify(self.ctx, mcp.TOKEN_PREFIX + "deadbeef"))

    def test_revoke_and_disable_take_effect_immediately(self):
        row, token = mcp.create(self.ctx, "tmp", "ro")
        self.assertIsNotNone(mcp.verify(self.ctx, token))
        self.assertTrue(mcp.revoke(self.ctx, row["id"]))
        self.assertIsNone(mcp.verify(self.ctx, token))

        row2, token2 = mcp.create(self.ctx, "tmp2", "ro")
        self.ctx.db.update("mcp_tokens", "id", row2["id"], {"disabled": 1})
        self.assertIsNone(mcp.verify(self.ctx, token2))

    def test_arm_sets_window_and_expires(self):
        row, _ = mcp.create(self.ctx, "danger", "admin")
        self.assertFalse(mcp.is_armed(row))
        out = mcp.arm(self.ctx, row["id"], 5)
        self.assertTrue(out["ok"])
        fresh = dict(self.ctx.db.q1("SELECT * FROM mcp_tokens WHERE id=?", (row["id"],)))
        self.assertTrue(mcp.is_armed(fresh))
        # 手动把窗口改到过去 → 立即失活
        self.ctx.db.update("mcp_tokens", "id", row["id"],
                           {"armed_until": time.time() - 1})
        gone = dict(self.ctx.db.q1("SELECT * FROM mcp_tokens WHERE id=?", (row["id"],)))
        self.assertFalse(mcp.is_armed(gone))

    def test_arm_rejects_unknown_token(self):
        with self.assertRaises(util.ApiError):
            mcp.arm(self.ctx, "mcp_nope", 5)

    def test_list_never_exposes_plaintext(self):
        mcp.create(self.ctx, "x", "ro")
        rows = mcp.list_tokens(self.ctx)
        self.assertEqual(len(rows), 1)
        self.assertNotIn("token_hash", rows[0])
        self.assertNotIn("token", rows[0])

    def test_verify_records_last_use(self):
        row, token = mcp.create(self.ctx, "usage", "ro")
        mcp.verify(self.ctx, token, ip="192.0.2.1")
        again = self.ctx.db.q1("SELECT last_used_at,last_ip FROM mcp_tokens WHERE id=?", (row["id"],))
        self.assertIsNotNone(again["last_used_at"])
        self.assertEqual(again["last_ip"], "192.0.2.1")
