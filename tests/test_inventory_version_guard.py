"""版本号"擦除保护"：一次探测失败不能把已知的内核版本清空。

RN 现场：进「内核管理」页时恰好触发清点，三张卡的「内核版本」从有值变成 `—`。
根因是 persist_snapshot 把本次探测的空值直接写库，覆盖了上一次读到的真版本。
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
import types
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc import db as dbmod, inventory, util  # noqa: E402


class VersionEraseGuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-inv-")
        self.db = dbmod.Database(os.path.join(self.tmp, "pcc.db"))
        self.db.init()
        self.ctx = types.SimpleNamespace(db=self.db)
        self.host = {"id": "local", "kind": "local"}
        self.db.insert("hosts", {"id": "local", "name": "本机", "kind": "local",
                                 "address": "127.0.0.1", "enabled": 1,
                                 "created_at": time.time(), "updated_at": time.time()})
        self.db.insert("cores", {"host_id": "local", "project_id": "xray",
                                 "role": "server", "installed": 1,
                                 "engine_version": "26.11.9",
                                 "project_version": "2.8.17",
                                 "last_check": time.time()})

    def _snap(self, engine, installed=True, project=None):
        return {"cores": [{"project_id": "xray", "role": "server",
                           "installed": installed, "engine_version": engine,
                           "project_version": project,
                           "service_name": "xrayls.service",
                           "service_status": "active"}],
                "nodes": [], "enumerated": [{"project_id": "xray", "role": "server"}]}

    def _version(self):
        row = self.db.q1("SELECT engine_version FROM cores WHERE project_id='xray'")
        return dict(row)["engine_version"]

    def test_empty_probe_keeps_last_known_version(self):
        inventory.persist_snapshot(self.ctx, self.host, self._snap(""))
        self.assertEqual(self._version(), "26.11.9")

    def test_real_probe_updates_version(self):
        inventory.persist_snapshot(self.ctx, self.host, self._snap("27.0.1"))
        self.assertEqual(self._version(), "27.0.1")

    def test_uninstalled_core_clears_version(self):
        """真的没装了，就该清空——保护只针对"装着但这次没读到"。"""
        inventory.persist_snapshot(self.ctx, self.host, self._snap("", installed=False))
        self.assertIsNone(self._version())
