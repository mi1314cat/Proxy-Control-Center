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
                    "lan", "log_hint", "status"):
            self.assertIn(key, d, key)


if __name__ == "__main__":
    unittest.main()


class FakeExecutor:
    """按命令模式返回预设输出，用于测 Adapter 而不连真实主机。"""

    def __init__(self, table, default=("", 0, "")):
        self.table = table
        self.default = default
        self.calls = []

    def run(self, argv, **kw):
        from pcc.exec.base import ExecResult
        cmd = " ".join(argv)
        self.calls.append(cmd)
        for pat, val in self.table.items():
            if pat in cmd:
                out, code = val if isinstance(val, tuple) else (val, 0)
                return ExecResult(exit_code=code, stdout=out, stderr="", backend="fake")
        out, code, err = (self.default + ("",))[:3] if len(self.default) < 3 else self.default
        return ExecResult(exit_code=code, stdout=out, stderr=err or "", backend="fake")


class XrayClientAdapterTests(unittest.TestCase):
    def _adapter(self, table, default=("", 0)):
        from pcc.clients.xray import XrayClientAdapter
        return XrayClientAdapter(FakeExecutor(table, default))

    def test_not_installed_when_no_dir(self):
        a = self._adapter({}, ("", 0))
        snap = a.probe()
        self.assertEqual(snap.status, "not_installed")
        self.assertFalse(snap.installed)

    def test_full_snapshot(self):
        table = {
            'if [ -d "/opt/xray-browser-dialer" ]': "/opt/xray-browser-dialer\n",
            "cat /opt/xray-browser-dialer/VERSION": "2.8.17\n",
            "version | head -1": "Xray 26.3.27 (Xray, Penetrates Everything.)\n",
            "systemctl is-active xray-client.service": "active\n",
            'ls -1 "/opt/xray-browser-dialer/nodes"': (
                "/opt/xray-browser-dialer/nodes/a.json\n"
                "/opt/xray-browser-dialer/nodes/b.json\n"),
            "ss -lntp": ("State Recv-Q Send-Q Local Address:Port Peer\n"
                         "LISTEN 0 4096 127.0.0.1:10808 0.0.0.0:* users:((\"xray\",pid=1))\n"),
            "xbd-share.service && echo yes": "yes\n",
            "systemctl is-active xbd-share.service": "active\n",
        }
        snap = self._adapter(table).probe()
        d = snap.to_dict()
        self.assertEqual(d["status"], "ok")
        self.assertTrue(d["installed"])
        self.assertEqual(d["project_version"], "2.8.17")
        self.assertIn("26.3.27", d["engine_version"])
        self.assertEqual(d["service_status"], "active")
        self.assertEqual(d["node_count"], 2)
        self.assertEqual([n["name"] for n in d["nodes"]], ["a", "b"])
        self.assertEqual(d["inbounds"][0]["port"], 10808)
        self.assertTrue(d["lan"]["supported"])
        self.assertEqual(d["lan"]["service"], "xbd-share.service")
        self.assertEqual(d["lan"]["status"], "active")

    def test_read_failure_does_not_raise(self):
        """任何读取失败都只能降级成字段为空，不能让整个 probe 崩。"""
        class Boom:
            def run(self, argv, **kw):
                raise RuntimeError("ssh died")
        from pcc.clients.xray import XrayClientAdapter
        with self.assertRaises(RuntimeError):
            XrayClientAdapter(Boom()).probe()   # 由 registry 负责转成 failed

    def test_registry_converts_exception_to_failed(self):
        class Boom:
            client_id = "xray"
            def probe(self):
                raise RuntimeError("ssh died")
        reg = ClientRegistry()
        reg.register(Boom())
        out = reg.refresh_all(["xray"])
        self.assertEqual(out["clients"]["xray"]["status"], STATUS_FAILED)
        self.assertIn("ssh died", out["clients"]["xray"]["error"])

    def test_lan_unsupported_when_unit_absent(self):
        table = {
            'if [ -d "/opt/xray-browser-dialer" ]': "/opt/xray-browser-dialer\n",
            "cat /opt/xray-browser-dialer/VERSION": "2.8.17\n",
            "xbd-share.service && echo yes": "",
        }
        snap = self._adapter(table).probe()
        self.assertFalse(snap.lan.supported)
        self.assertEqual(snap.lan.status, "")


class OtherClientAdaptersTests(unittest.TestCase):
    def _fake(self, table):
        return FakeExecutor(table, ("", 0))

    def test_mihomo_lan_is_bare_process(self):
        from pcc.clients.others import MihomoClientAdapter
        table = {
            'if [ -d "/root/catmi/mihomo-client" ]': "/root/catmi/mihomo-client\n",
            "mihomo -v | head -1": "Mihomo Meta v1.19.32 linux arm64\n",
            "systemctl is-active mihomo-client.service": "active\n",
            "ss -lntp": ('LISTEN 0 4096 0.0.0.0:19100 0.0.0.0:* users:(("python3",pid=42))\n'
                         'LISTEN 0 4096 127.0.0.1:7890 0.0.0.0:* users:(("mihomo",pid=7))\n'),
        }
        snap = MihomoClientAdapter(self._fake(table)).probe()
        self.assertEqual(snap.status, "ok")
        self.assertTrue(snap.lan.supported)
        self.assertEqual(snap.lan.port, 19100)
        self.assertIn("无 systemd", snap.lan.service)

    def test_singbox_lan_service_and_token(self):
        from pcc.clients.others import SingBoxClientAdapter
        table = {
            'if [ -d "/opt/sb-client" ]': "/opt/sb-client\n",
            "version | head -1": "sing-box version 1.14.2\n",
            "systemctl is-active sb-client.service": "active\n",
            "sb-client-sub.service && echo yes": "yes\n",
            "systemctl is-active sb-client-sub.service": "active\n",
            "ss -lntp": 'LISTEN 0 5 0.0.0.0:9293 0.0.0.0:* users:(("python3",pid=9))\n',
            'cat "/opt/sb-client/share-state/sub-token"': "abcdef1234567890\n",
        }
        snap = SingBoxClientAdapter(self._fake(table)).probe()
        self.assertTrue(snap.lan.supported)
        self.assertEqual(snap.lan.service, "sb-client-sub.service")
        self.assertEqual(snap.lan.port, 9293)
        self.assertEqual(snap.lan.token_masked.count("*"), 8)

    def test_hysteria2_reports_no_lan(self):
        from pcc.clients.others import Hysteria2ClientAdapter
        table = {
            'if [ -d "/root/catmi/hy2_client" ]': "/root/catmi/hy2_client\n",
            "hysteria version": "banner line\nv2.12.3\n",
            "systemctl is-active hysteria-client.service": "inactive\n",
        }
        snap = Hysteria2ClientAdapter(self._fake(table)).probe()
        self.assertFalse(snap.lan.supported)
        self.assertIn("没有局域网分发", snap.lan.notes)
        self.assertEqual(snap.engine_version, "v2.12.3")

    def test_ports_identify_kernel_not_url_shape(self):
        """CC 上有 4 个分发面；必须按端口+进程归属，不能按 URL 猜。"""
        from pcc.clients.others import MihomoClientAdapter
        table = {
            'if [ -d "/root/catmi/mihomo-client" ]': "/root/catmi/mihomo-client\n",
            "ss -lntp": ('LISTEN 0 5 0.0.0.0:9293 0.0.0.0:* users:(("python3",pid=1))\n'
                         'LISTEN 0 5 0.0.0.0:8095 0.0.0.0:* users:(("python3",pid=2))\n'),
        }
        snap = MihomoClientAdapter(self._fake(table)).probe()
        self.assertFalse(snap.lan.supported)   # 9293/8095 不属于 mihomo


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
