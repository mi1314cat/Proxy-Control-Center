"""Phase 1 回归测试：角色、库迁移、强制改密、指标落库、端口可用性。

这些用例覆盖本次新增的关键不变量，避免"看起来实现了但实际没生效"。
"""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))


_ORIG_CONFIG: dict | None = None


def _snapshot_config() -> None:
    global _ORIG_CONFIG
    from pcc.config import CONFIG
    if _ORIG_CONFIG is None:
        _ORIG_CONFIG = {"role": CONFIG.role, "etc_dir": CONFIG.etc_dir,
                        "data_dir": CONFIG.data_dir, "state_dir": CONFIG.state_dir}


def _restore_config() -> None:
    if not _ORIG_CONFIG:
        return
    from pcc.config import CONFIG
    for k, v in _ORIG_CONFIG.items():
        setattr(CONFIG, k, v)


def _fresh_modules() -> None:
    """按环境变量重置 CONFIG。

    这里**故意不清空 sys.modules**：清空会让其它测试模块持有旧类引用，
    出现 "ActionSpec has no attribute raw" 这类跨测试污染（已实际踩到）。
    CONFIG 是单例，role/mount_path 等都是调用时读取，直接改字段即可。
    """
    from pcc.config import CONFIG
    _snapshot_config()
    CONFIG.role = os.environ.get("PCC_ROLE", "")
    CONFIG.etc_dir = os.environ.get("PCC_ETC_DIR", "/etc/proxy-control-center")
    CONFIG.data_dir = os.environ.get("PCC_DATA_DIR", "/var/lib/proxy-control-center")
    CONFIG.state_dir = os.path.join(CONFIG.data_dir, "state")


class RoleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-role-")
        _fresh_modules()

    def tearDown(self):
        for k in ("PCC_ROLE", "PCC_ETC_DIR", "PCC_DATA_DIR"):
            os.environ.pop(k, None)
        _restore_config()

    def _role(self, value):
        os.environ["PCC_ROLE"] = value
        os.environ["PCC_ETC_DIR"] = os.path.join(self.tmp, "etc")
        os.environ["PCC_DATA_DIR"] = os.path.join(self.tmp, "data")
        _fresh_modules()
        from pcc import role
        return role

    def test_empty_role_is_rejected(self):
        r = self._role("")
        with self.assertRaises(RuntimeError):
            r.current()

    def test_invalid_role_is_rejected(self):
        r = self._role("both")
        with self.assertRaises(RuntimeError):
            r.current()

    def test_server_and_client_capabilities_differ(self):
        s = self._role("server")
        self.assertEqual(s.current(), "server")
        self.assertIn("batch.deploy", s.capabilities())
        self.assertNotIn("egress.set", s.capabilities())

        _fresh_modules()
        c = self._role("client")
        self.assertEqual(c.current(), "client")
        self.assertIn("egress.set", c.capabilities())
        self.assertNotIn("batch.deploy", c.capabilities())

    def test_shared_capabilities_available_on_both(self):
        for value in ("server", "client"):
            _fresh_modules()
            r = self._role(value)
            caps = r.capabilities()
            for shared in ("auth.self", "pty.native", "resources.local"):
                self.assertIn(shared, caps, f"{value} missing {shared}")


class DatabaseMigrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-db-")
        os.environ["PCC_ROLE"] = "server"
        os.environ["PCC_ETC_DIR"] = os.path.join(self.tmp, "etc")
        os.environ["PCC_DATA_DIR"] = os.path.join(self.tmp, "data")
        _fresh_modules()
        from pcc.db import Database
        self.Database = Database
        self.path = os.path.join(self.tmp, "pcc.db")

    def tearDown(self):
        for k in ("PCC_ROLE", "PCC_ETC_DIR", "PCC_DATA_DIR"):
            os.environ.pop(k, None)
        _restore_config()

    def test_schema_version_is_two(self):
        db = self.Database(self.path)
        db.init()
        from pcc.db import SCHEMA_VERSION
        self.assertEqual(str(db.scalar("SELECT value FROM meta WHERE key='schema_version'")),
                         str(SCHEMA_VERSION))

    def test_v1_database_gains_must_change_column(self):
        # 造一个 v1 库：有 users 但缺 must_change_password
        con = sqlite3.connect(self.path)
        con.executescript(
            "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);"
            "INSERT INTO meta(key,value) VALUES('schema_version','1');"
            "CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT NOT NULL UNIQUE,"
            " password TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'admin',"
            " disabled INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL,"
            " last_login REAL, fail_count INTEGER NOT NULL DEFAULT 0, locked_until REAL);"
        )
        con.commit()
        con.close()

        db = self.Database(self.path)
        db.init()
        cols = {r[1] for r in db.conn().execute("PRAGMA table_info(users)")}
        self.assertIn("must_change_password", cols)
        from pcc.db import SCHEMA_VERSION
        self.assertEqual(str(db.scalar("SELECT value FROM meta WHERE key='schema_version'")),
                         str(SCHEMA_VERSION))

    def test_metric_is_actually_persisted(self):
        db = self.Database(self.path)
        db.init()
        db.record_metric("local", {"cpu": 12.5, "mem": 40.0, "disk": 55.0,
                                   "net_rx": 1000, "net_tx": 2000,
                                   "load1": 0.3, "uptime": 3600})
        self.assertEqual(int(db.scalar("SELECT COUNT(*) FROM metrics")), 1)
        row = db.latest_metric("local")
        self.assertAlmostEqual(float(row["cpu"]), 12.5)
        self.assertAlmostEqual(float(row["load1"]), 0.3)


class MustChangePasswordTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-auth-")
        os.environ["PCC_ROLE"] = "server"
        os.environ["PCC_ETC_DIR"] = os.path.join(self.tmp, "etc")
        os.environ["PCC_DATA_DIR"] = os.path.join(self.tmp, "data")
        _fresh_modules()
        from pcc.auth import AuthManager
        from pcc.config import CONFIG
        from pcc.db import Database
        CONFIG.ensure_dirs()
        self.CONFIG = CONFIG
        self.db = Database(CONFIG.db_path)
        self.db.init()
        self.auth = AuthManager(self.db)

    def tearDown(self):
        for k in ("PCC_ROLE", "PCC_ETC_DIR", "PCC_DATA_DIR"):
            os.environ.pop(k, None)
        _restore_config()

    def test_must_change_flag_roundtrip(self):
        uid = self.auth.create_user("admin", "Init-Pass-2026!x", must_change=True)
        self.assertTrue(self.auth.must_change(uid))

    def test_set_password_clears_flag_and_destroys_initial_file(self):
        uid = self.auth.create_user("admin", "Init-Pass-2026!x", must_change=True)
        path = self.CONFIG.initial_admin_path
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("username=admin\npassword=Init-Pass-2026!x\n")
        os.chmod(path, 0o600)

        self.auth.set_password(uid, "Next-Pass-2026!y")
        self.assertFalse(self.auth.must_change(uid))
        self.assertFalse(os.path.exists(path), "初始凭据文件必须在改密后销毁")

    def test_kick_all_revokes_sessions(self):
        uid = self.auth.create_user("admin", "Init-Pass-2026!x")
        self.auth.login("admin", "Init-Pass-2026!x", "127.0.0.1", "test")
        self.assertGreaterEqual(self.auth.session_count(uid), 1)
        n = self.auth.kick_all(uid)
        self.assertGreaterEqual(n, 1)
        self.assertEqual(self.auth.session_count(uid), 0)


class MountPathTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-mount-")
        os.environ["PCC_ROLE"] = "server"
        os.environ["PCC_ETC_DIR"] = os.path.join(self.tmp, "etc")
        os.environ["PCC_DATA_DIR"] = os.path.join(self.tmp, "data")
        _fresh_modules()

    def tearDown(self):
        for k in ("PCC_ROLE", "PCC_ETC_DIR", "PCC_DATA_DIR", "PCC_BASE_PATH"):
            os.environ.pop(k, None)
        _restore_config()

    def test_mount_path_normalisation(self):
        from pcc.config import CONFIG
        for raw, want in (("", ""), ("/", ""), ("pcc", "/pcc"),
                          ("/pcc", "/pcc"), ("/pcc/", "/pcc")):
            CONFIG.base_path = raw
            self.assertEqual(CONFIG.mount_path, want, raw)


class PortAvailabilityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-port-")
        os.environ["PCC_ROLE"] = "server"
        os.environ["PCC_ETC_DIR"] = os.path.join(self.tmp, "etc")
        os.environ["PCC_DATA_DIR"] = os.path.join(self.tmp, "data")
        _fresh_modules()

    def tearDown(self):
        for k in ("PCC_ROLE", "PCC_ETC_DIR", "PCC_DATA_DIR"):
            os.environ.pop(k, None)
        _restore_config()

    def test_bind_check_detects_occupied_port(self):
        import socket
        import main as M
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.1", 0))
        s.listen(1)
        port = s.getsockname()[1]
        try:
            self.assertFalse(M._port_available("0.0.0.0", port))
        finally:
            s.close()
        self.assertTrue(M._port_available("0.0.0.0", port))




class HostNormalizationTests(unittest.TestCase):
    """回归：历史遗留 host 行会让扫描结果挂在旧 id 上，导致「内核看不见」。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-host-")
        os.environ["PCC_ROLE"] = "server"
        os.environ["PCC_ETC_DIR"] = os.path.join(self.tmp, "etc")
        os.environ["PCC_DATA_DIR"] = os.path.join(self.tmp, "data")
        _fresh_modules()
        from pcc.config import CONFIG
        from pcc.db import Database
        CONFIG.ensure_dirs()
        self.db = Database(CONFIG.db_path)
        self.db.init()
        self.CONFIG = CONFIG

    def tearDown(self):
        for k in ("PCC_ROLE", "PCC_ETC_DIR", "PCC_DATA_DIR"):
            os.environ.pop(k, None)
        _restore_config()

    def _ctx(self):
        from pcc.context import Ctx
        return Ctx(db=self.db, auth=None, hub=None, reg=None, cfg=self.CONFIG,
                   pty=None, ws_routes=[], probes={})

    def _host(self, hid, kind="local"):
        self.db.insert("hosts", {
            "id": hid, "name": hid, "address": "127.0.0.1", "kind": kind,
            "enabled": 1, "created_at": 1.0, "updated_at": 1.0,
            "transport": "local",
        })

    def _core(self, hid, pid, role, installed=1):
        self.db.insert("cores", {
            "host_id": hid, "project_id": pid, "role": role,
            "installed": installed,
        })

    def test_legacy_host_rows_are_merged_into_local(self):
        from pcc.selfhost import LOCAL_HOST_ID, merge_legacy_hosts
        self._host(LOCAL_HOST_ID)
        self._host("host_legacy")
        self._core("host_legacy", "xray", "server")
        self._core("host_legacy", "mihomo", "server")

        ctx = self._ctx()
        merged = merge_legacy_hosts(ctx)

        self.assertEqual(merged, 1)
        rows = self.db.q("SELECT id FROM hosts")
        self.assertEqual([r["id"] for r in rows], [LOCAL_HOST_ID])
        cores = self.db.q("SELECT project_id FROM cores WHERE host_id=?", (LOCAL_HOST_ID,))
        self.assertEqual(len(cores), 2, "扫描结果必须改挂到 local，否则仪表盘看不见内核")

    def test_conflicting_core_is_not_duplicated(self):
        from pcc.selfhost import LOCAL_HOST_ID, merge_legacy_hosts
        self._host(LOCAL_HOST_ID)
        self._host("host_legacy")
        self._core(LOCAL_HOST_ID, "xray", "server")
        self._core("host_legacy", "xray", "server")   # 同一 (project, role) 冲突

        merge_legacy_hosts(self._ctx())
        n = self.db.scalar("SELECT COUNT(*) FROM cores WHERE project_id='xray' AND role='server'")
        self.assertEqual(int(n), 1, "迁移不能让 (project,role) 重复")

    def test_other_role_rows_are_pruned(self):
        from pcc.selfhost import LOCAL_HOST_ID, prune_other_role
        self._host(LOCAL_HOST_ID)
        self._core(LOCAL_HOST_ID, "xray", "server")
        self._core(LOCAL_HOST_ID, "xray", "client")   # 服务端机上不该有客户端行

        ctx = self._ctx()
        removed = prune_other_role(ctx)
        self.assertGreaterEqual(removed, 1)
        roles = [r["role"] for r in self.db.q("SELECT role FROM cores")]
        self.assertEqual(roles, ["server"], "Server 实例只能保留 server 角色的内核行")


if __name__ == "__main__":
    unittest.main()
