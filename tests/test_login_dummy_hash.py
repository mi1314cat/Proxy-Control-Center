"""F3（情报报告 D1）—— 只保留「未知用户名复用固定假哈希」。

范围说明（与主线的分工）：
  * **按 IP 的登录失败限速**由主线（`4378` 那一批，DB 版 `login_failures`）负责，
    本分支不再自造令牌桶 —— 两套限速器并存只会互相打架、也很难解释"到底谁锁的"。
  * 本文件只钉一条主线还没覆盖的事实：**未知用户名路径不再每次现算假哈希**。
    老实现 ``security.verify_password(password, security.hash_password("dummy-pass-1"))``
    每来一次未知用户登录就现场跑一次 scrypt，等于任何未认证请求都能让服务端
    白算一次哈希（CPU 放大器）。现在假哈希在 `AuthManager.__init__` 算**一次**，
    之后复用：抗用户枚举的等时性保留，成本从"每请求一次"变成"每次进程启动一次"。

测试用调用计数证明"没有多算"，而不是靠读代码。
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))


def _status(exc) -> int:
    return int(getattr(exc, "status", 0) or 0)


class DummyHashReuseTests(unittest.TestCase):
    def setUp(self):
        from pcc.config import CONFIG
        self.CONFIG = CONFIG
        self.tmp = tempfile.mkdtemp(prefix="pcc-dummyhash-")
        self._saved = {k: getattr(CONFIG, k) for k in
                       ("role", "etc_dir", "data_dir", "state_dir")}
        CONFIG.role = "server"
        CONFIG.etc_dir = os.path.join(self.tmp, "etc")
        CONFIG.data_dir = os.path.join(self.tmp, "data")
        CONFIG.state_dir = os.path.join(self.tmp, "data", "state")
        CONFIG.ensure_dirs()

        from pcc.auth import AuthManager
        from pcc.db import Database
        self.db = Database(CONFIG.db_path)
        self.db.init()
        self.auth = AuthManager(self.db)

    def tearDown(self):
        for k, v in self._saved.items():
            setattr(self.CONFIG, k, v)

    def test_unknown_user_reuses_the_same_dummy_hash(self):
        from unittest import mock
        from pcc import auth as authmod
        seen = []
        real_verify = authmod.security.verify_password

        def spy(password, stored):
            seen.append(stored)
            return real_verify(password, stored)

        hashes = []
        real_hash = authmod.security.hash_password

        def hash_spy(password, **kw):
            hashes.append(password)
            return real_hash(password, **kw)

        with mock.patch.object(authmod.security, "verify_password", spy), \
                mock.patch.object(authmod.security, "hash_password", hash_spy):
            for name in ("ghost-a", "ghost-b", "ghost-c"):
                with self.assertRaises(Exception) as cm:
                    self.auth.login(name, "whatever", "192.0.2.99", "unittest")
                self.assertEqual(_status(cm.exception), 401)

        self.assertEqual(len(seen), 3, "未知用户必须照样算一次验证（抗枚举）")
        self.assertEqual(len(set(seen)), 1,
                         f"假哈希必须复用，实际出现 {len(set(seen))} 种")
        self.assertEqual(seen[0], self.auth._dummy_hash)
        self.assertEqual(hashes, [], "登录路径不能每次现算 hash_password")

    def test_dummy_hash_is_computed_once_in_constructor(self):
        from pcc import security
        from pcc.auth import DUMMY_PASSWORD
        self.assertTrue(self.auth._dummy_hash.startswith("scrypt$"))
        self.assertTrue(security.verify_password(DUMMY_PASSWORD, self.auth._dummy_hash))

    def test_dummy_hash_is_not_a_user_hash(self):
        """假哈希不能被当成某个真实用户的密码哈希（不落库、不可登录）。"""
        uid = self.auth.create_user("real-user", "Real-Pass-2026!x", role="admin")
        row = self.db.q1("SELECT password FROM users WHERE id=?", (uid,))
        self.assertNotEqual(row["password"], self.auth._dummy_hash)
        with self.assertRaises(Exception):
            self.auth.login("real-user", "dummy-pass-1", "192.0.2.100", "unittest")


if __name__ == "__main__":
    unittest.main()
