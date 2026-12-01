"""客户端 Adapter 契约测试：并发刷新、失败隔离、状态区分。"""
import os
import sys
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc.clients.base import (CLIENT_IDS, STATUS_FAILED, STATUS_NOT_INSTALLED,  # noqa: E402
                              STATUS_OK, ClientRegistry, ClientSnapshot,
                              LanDistribution)


class FakeAdapter:
    def __init__(self, cid, snap=None, boom=None, sleep=0.0):
        self.client_id = cid
        self._snap = snap
        self._boom = boom
        self._sleep = sleep

    def probe(self):
        if self._sleep:
            time.sleep(self._sleep)
        if self._boom:
            raise self._boom
        if self._snap is not None:
            return self._snap
        return ClientSnapshot(client_id=self.client_id, status=STATUS_NOT_INSTALLED)


class RefreshTests(unittest.TestCase):
    def test_refresh_one_ok(self):
        reg = ClientRegistry()
        reg.register(FakeAdapter("xray", ClientSnapshot(
            client_id="xray", status=STATUS_OK, installed=True, node_count=10)))
        snap = reg.refresh_one("xray")
        self.assertEqual(snap.status, STATUS_OK)
        self.assertEqual(snap.node_count, 10)
        self.assertGreaterEqual(snap.duration_ms, 0)

    def test_unknown_adapter_reports_unsupported(self):
        reg = ClientRegistry()
        snap = reg.refresh_one("mihomo")
        self.assertEqual(snap.status, "unsupported")
        self.assertIn("not registered", snap.error)

    def test_one_failure_does_not_block_others(self):
        """核心要求：一个客户端炸了，其他三个照常返回。"""
        reg = ClientRegistry()
        reg.register(FakeAdapter("xray", ClientSnapshot("xray", STATUS_OK, node_count=3)))
        reg.register(FakeAdapter("mihomo", boom=RuntimeError("boom")))
        reg.register(FakeAdapter("sing-box", ClientSnapshot("sing-box", STATUS_OK,
                                                            node_count=5)))
        reg.register(FakeAdapter("hysteria2", ClientSnapshot("hysteria2",
                                                             STATUS_NOT_INSTALLED)))
        out = reg.refresh_all()
        c = out["clients"]
        self.assertEqual(c["xray"]["status"], STATUS_OK)
        self.assertEqual(c["mihomo"]["status"], STATUS_FAILED)
        self.assertIn("boom", c["mihomo"]["error"])
        self.assertEqual(c["sing-box"]["status"], STATUS_OK)
        self.assertEqual(c["hysteria2"]["status"], STATUS_NOT_INSTALLED)
        self.assertEqual(out["summary"]["ok"], 2)
        self.assertEqual(out["summary"]["failed"], 1)

    def test_refresh_all_is_concurrent(self):
        """四个各 sleep 0.4s，并发应显著快于串行 1.6s。"""
        reg = ClientRegistry()
        for cid in CLIENT_IDS:
            reg.register(FakeAdapter(cid, ClientSnapshot(cid, STATUS_OK), sleep=0.4))
        t0 = time.time()
        out = reg.refresh_all()
        dur = time.time() - t0
        self.assertEqual(out["summary"]["total"], 4)
        self.assertLess(dur, 1.2, f"concurrent refresh too slow: {dur:.2f}s")

    def test_ordering_is_stable(self):
        reg = ClientRegistry()
        for cid in reversed(CLIENT_IDS):
            reg.register(FakeAdapter(cid, ClientSnapshot(cid, STATUS_OK)))
        out = reg.refresh_all()
        self.assertEqual(list(out["clients"].keys()), list(CLIENT_IDS))

    def test_subset_refresh(self):
        reg = ClientRegistry()
        for cid in CLIENT_IDS:
            reg.register(FakeAdapter(cid, ClientSnapshot(cid, STATUS_OK)))
        out = reg.refresh_all(["xray", "sing-box"])
        self.assertEqual(sorted(out["clients"]), ["sing-box", "xray"])

    def test_empty_registry(self):
        out = ClientRegistry().refresh_all()
        self.assertEqual(out["summary"]["total"], 0)


class SnapshotShapeTests(unittest.TestCase):
    def test_lan_distribution_defaults_unsupported(self):
        snap = ClientSnapshot("hysteria2")
        d = snap.to_dict()
        self.assertFalse(d["lan"]["supported"])
        self.assertEqual(d["lan"]["service"], "")

    def test_lan_distribution_fields(self):
        lan = LanDistribution(supported=True, service="sb-client-sub.service",
                              status="active", bind="0.0.0.0", port=9293,
                              url="http://192.0.2.10:9293/sub/abc",
                              token_masked="abcd****wxyz")
        d = lan.to_dict()
        self.assertTrue(d["supported"])
        self.assertEqual(d["port"], 9293)
        self.assertIn("****", d["token_masked"])

    def test_snapshot_has_all_required_fields(self):
        d = ClientSnapshot("xray").to_dict()
        for key in ("installed", "project_version", "engine_version", "service_status",
                    "node_count", "subscription_count", "config_path", "inbounds",
                    "lan", "log_hint", "status",
                    # Phase 5：证据块 / 字段级错误 / 提示
                    "evidence", "field_errors", "notes", "node_source",
                    "config_mtime", "service_pid", "log_lines"):
            self.assertIn(key, d, key)

    def test_field_errors_are_reported_per_field(self):
        snap = ClientSnapshot("mihomo", status="ok", installed=True)
        snap.fail_field("project_version", "VERSION 文件不存在")
        snap.fail_field("engine_version", "二进制不可执行")
        d = snap.to_dict()
        self.assertEqual(set(d["field_errors"]),
                         {"project_version", "engine_version"})
        self.assertIn("project_version", d["last_error"])

    def test_summary_counts_unverified(self):
        from pcc.clients.base import summarize_clients
        a = ClientSnapshot("xray", status="ok")
        b = ClientSnapshot("mihomo", status="unverified")
        out = summarize_clients({"xray": a, "mihomo": b})
        self.assertEqual(out["unverified"], 1)
        self.assertEqual(out["ok"], 1)
        self.assertEqual(out["total"], 2)


if __name__ == "__main__":
    unittest.main()


class AdapterContractTests(unittest.TestCase):
    """四个 Adapter 对同一个坏执行器的契约：各自 failed，互不影响，且都留证据。

    更细的真实布局/脱敏/端口归属断言在 tests/test_clients_cc.py。
    """

    class Boom:
        name = "ssh"

        def run(self, argv, **kw):
            from pcc.exec.base import ExecError
            raise ExecError("ssh to root@192.0.2.10:22 failed (exit 255): "
                            "Connection refused")

    def _registry(self):
        from pcc.clients.others import (Hysteria2ClientAdapter, MihomoClientAdapter,
                                        SingBoxClientAdapter)
        from pcc.clients.xray import XrayClientAdapter
        reg = ClientRegistry()
        for cls in (XrayClientAdapter, MihomoClientAdapter, SingBoxClientAdapter,
                    Hysteria2ClientAdapter):
            reg.register(cls(self.Boom()))
        return reg

    def test_all_four_fail_independently_with_evidence(self):
        out = self._registry().refresh_all()
        self.assertEqual(out["summary"]["total"], 4)
        self.assertEqual(out["summary"]["failed"], 4)
        for cid, snap in out["clients"].items():
            self.assertEqual(snap["status"], "failed", cid)
            self.assertIn("Connection refused", snap["error"], cid)
            ev = snap["evidence"]
            self.assertTrue(ev.get("commands"), cid)      # 失败也有命令留痕
            self.assertEqual(ev["commands"][0]["exit"], -1, cid)

    def test_every_adapter_has_config_preview(self):
        reg = self._registry()
        for cid in ("xray", "mihomo", "sing-box", "hysteria2"):
            adapter = reg.get(cid)
            self.assertTrue(callable(getattr(adapter, "config_preview", None)), cid)

    def test_every_adapter_declares_candidate_dirs(self):
        reg = self._registry()
        for cid in ("xray", "mihomo", "sing-box", "hysteria2"):
            dirs = reg.get(cid).candidate_dirs
            self.assertGreaterEqual(len(dirs), 2, cid)
            for d in dirs:
                self.assertTrue(d.startswith("/"), (cid, d))



class TransportTests(unittest.TestCase):
    def test_local_when_transport_missing(self):
        from pcc import transport
        ex = transport.executor_for_host({"id": "h", "name": "n", "address": "127.0.0.1"})
        self.assertEqual(ex.name, "local")

    def test_ssh_target_from_row(self):
        from pcc import transport
        host = {"id": "h", "name": "cc", "address": "192.0.2.10",
                "transport": "ssh", "ssh_user": "root", "ssh_port": 2222,
                "ssh_key": "/root/.ssh/id_ed25519"}
        ex = transport.executor_for_host(host)
        self.assertEqual(ex.name, "ssh")
        self.assertEqual(ex.target.port, 2222)
        self.assertEqual(ex.target.destination(), "root@192.0.2.10")

    def test_ssh_without_address_raises(self):
        from pcc import transport
        from pcc.exec.base import ExecError
        with self.assertRaises(ExecError):
            transport.executor_for_host({"id": "h", "name": "x", "transport": "ssh"})

    def test_describe_masks_key(self):
        from pcc import transport
        d = transport.describe({"transport": "ssh", "address": "1.2.3.4",
                                "ssh_key": "/root/.ssh/id_ed25519"})
        self.assertEqual(d["transport"], "ssh")
        self.assertNotIn("id_ed25519", d["key"])
        self.assertIn("*", d["key"])


class PersistRoleTests(unittest.TestCase):
    """架构审计 §2：客户端数据必须显式写 role='client'，否则会串角色。"""

    def test_persist_writes_client_role(self):
        import tempfile
        from pcc.db import Database
        from pcc.api_clients import _persist
        import pcc.api_clients as ac
        db = Database(os.path.join(tempfile.mkdtemp(), "t.db")); db.init()

        class Ctx:
            pass
        ctx = Ctx(); ctx.db = db
        # cores.host_id 有外键，必须先有 hosts 行（FK 生效是好事）
        db.insert("hosts", {"id": "h1", "name": "cc", "kind": "remote",
                            "enabled": 1, "created_at": 1.0, "updated_at": 1.0})
        host = {"id": "h1", "name": "cc"}
        clients = {"xray": {"installed": True, "engine_version": "26.3.27",
                            "service_name": "xray-client.service",
                            "service_status": "active", "node_count": 3,
                            "inbounds": [{"proto": "tcp"}]}}
        _persist(ctx, host, clients)
        row = db.q1("SELECT role, project_id, installed FROM cores WHERE host_id='h1'")
        self.assertEqual(row["role"], "client")
        self.assertEqual(row["project_id"], "xray")
        self.assertEqual(row["installed"], 1)


class InventoryPersistTests(unittest.TestCase):
    """Phase 2 收尾：没有 Agent 也要能把探测结果落到 cores/nodes/certs。"""

    def _db(self):
        import tempfile
        from pcc.db import Database
        db = Database(os.path.join(tempfile.mkdtemp(), "t.db")); db.init()
        db.insert("hosts", {"id": "h1", "name": "rn", "kind": "remote",
                            "enabled": 1, "transport": "local",
                            "created_at": 1.0, "updated_at": 1.0})
        return db

    def test_persist_cores_and_nodes_with_explicit_role(self):
        from pcc import inventory
        db = self._db()

        class Ctx:
            pass
        ctx = Ctx(); ctx.db = db
        snap = {
            "cores": [
                {"project_id": "xray", "role": "server", "installed": True,
                 "engine_version": "Xray 26.3.27", "service_name": "xrayls.service",
                 "service_status": "active", "node_count": 2, "protocols": ["vless"]},
                {"project_id": "sing-box", "role": "client", "installed": True,
                 "engine_version": "1.14.2", "service_status": "active",
                 "node_count": 1, "protocols": ["anytls"]},
            ],
            "nodes": [
                {"project_id": "xray", "role": "server", "node_key": "reality-01",
                 "name": "reality-01", "protocol": "vless", "port": 443},
                {"project_id": "xray", "role": "server", "node_key": "trojan-01",
                 "name": "trojan-01", "protocol": "trojan", "port": 8443},
                {"project_id": "sing-box", "role": "client", "node_key": "sb-01",
                 "name": "sb-01", "protocol": "anytls"},
            ],
            "enumerated": [{"project_id": "xray", "role": "server"},
                           {"project_id": "sing-box", "role": "client"}],
            "certs": [{"domain": "example.com", "cert_path": "/x/c.crt",
                       "key_path": "/x/c.key", "expires_at": "2030", "dir": "/x"}],
        }
        out = inventory.persist_snapshot(ctx, {"id": "h1"}, snap)
        self.assertEqual(out["cores"], 2)
        self.assertEqual(out["nodes"], 3)
        self.assertEqual(out["certs"], 1)
        rows = db.q("SELECT project_id, role FROM cores ORDER BY project_id")
        self.assertEqual([(r["project_id"], r["role"]) for r in rows],
                         [("sing-box", "client"), ("xray", "server")])
        # node_count 必须与 nodes 表一致（探测结果和索引不能各说各话）
        for r in db.q("SELECT project_id, role, node_count FROM cores"):
            actual = db.scalar(
                "SELECT COUNT(*) FROM nodes WHERE host_id='h1' AND project_id=? "
                "AND role=?", (r["project_id"], r["role"]), 0)
            self.assertEqual(r["node_count"], actual, r["project_id"])

    def test_only_enumerated_scopes_are_pruned(self):
        """某项目探测失败（未枚举）时不能把它的历史节点删光。"""
        from pcc import inventory
        db = self._db()

        class Ctx:
            pass
        ctx = Ctx(); ctx.db = db
        base = {"nodes": [{"project_id": "xray", "role": "server",
                           "node_key": "keep-me", "name": "keep-me"},
                          {"project_id": "mihomo", "role": "server",
                           "node_key": "mihomo-01", "name": "mihomo-01"}],
                "enumerated": [{"project_id": "xray", "role": "server"},
                               {"project_id": "mihomo", "role": "server"}],
                "cores": [], "certs": []}
        inventory.persist_snapshot(ctx, {"id": "h1"}, base)
        self.assertEqual(db.scalar("SELECT COUNT(*) FROM nodes", (), 0), 2)
        # 第二轮只枚举 xray 且节点为空 → 只清 xray，mihomo 必须保留
        second = {"nodes": [], "enumerated": [{"project_id": "xray", "role": "server"}],
                  "cores": [], "certs": []}
        inventory.persist_snapshot(ctx, {"id": "h1"}, second)
        left = [r["node_key"] for r in db.q("SELECT node_key FROM nodes")]
        self.assertEqual(left, ["mihomo-01"])
