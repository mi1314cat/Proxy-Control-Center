"""PCC 共享 services 层（CLI/Web 同一 facade）的定向测试。

全部本地、无服务/无网络/无真实内核操作：
* 只读上下文不建目录、不写库（SQLite mode=ro）；
* 跨进程写锁（两个 OS 进程）确实互斥；
* kernel install 默认禁 PTY / 冲突码映射 / 锁释放；
* node schema/create/delete 复用既有实现并显式 actor/ip；
* share list 脱敏 + 安全默认；subscribe 默认 TTL/次数 + 永久需显式确认；
* status/verify 只读聚合。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERVER = os.path.join(ROOT, "server")
if SERVER not in sys.path:
    sys.path.insert(0, SERVER)


class _Base(unittest.TestCase):
    def setUp(self):
        from pcc.config import CONFIG
        self.CONFIG = CONFIG
        self.tmp = tempfile.mkdtemp(prefix="pcc-svc-")
        keys = ("role", "data_dir", "etc_dir", "state_dir", "install_root",
                "local_scripts_base")
        self._saved = {k: getattr(CONFIG, k) for k in keys}
        CONFIG.role = "server"
        CONFIG.data_dir = os.path.join(self.tmp, "data")
        CONFIG.etc_dir = os.path.join(self.tmp, "etc")
        CONFIG.state_dir = os.path.join(self.tmp, "data", "state")
        CONFIG.install_root = os.path.join(self.tmp, "root")
        CONFIG.local_scripts_base = os.path.join(self.tmp, "projects")
        os.makedirs(os.path.join(CONFIG.install_root, "manifests"), exist_ok=True)
        self._env_saved = {}
        for key in ("PCC_LOCK_DIR", "PCC_DATA_DIR", "PCC_ETC_DIR",
                    "PCC_STATE_DIR", "PCC_ROOT", "PCC_ROLE", "PCC_ENV_FILE"):
            self._env_saved[key] = os.environ.get(key)
        # 让低层（如 node_schema/真实模块）在同一临时目录上跑
        os.environ["PCC_DATA_DIR"] = CONFIG.data_dir
        os.environ["PCC_ETC_DIR"] = CONFIG.etc_dir
        os.environ["PCC_STATE_DIR"] = CONFIG.state_dir
        os.environ["PCC_ROOT"] = CONFIG.install_root
        os.environ["PCC_ROLE"] = "server"
        os.environ.pop("PCC_ENV_FILE", None)

    def tearDown(self):
        from pcc.config import CONFIG
        for k, v in self._saved.items():
            setattr(CONFIG, k, v)
        for k, v in self._env_saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def make_db(self):
        from pcc.db import Database
        os.makedirs(self.CONFIG.data_dir, exist_ok=True)
        db = Database(self.CONFIG.db_path)
        db.init()
        now = 1.0
        db.insert("hosts", {
            "id": "local", "name": "local", "address": "127.0.0.1",
            "kind": "local", "transport": "local", "notes": "", "enabled": 1,
            "created_at": now, "updated_at": now,
        })
        return db

    def read_ctx(self):
        from pcc.services.context import open_ctx
        return open_ctx(read_only=True, quiet=True, announce=False)


class ReadOnlyContextTests(_Base):
    def test_read_only_existing_db_cannot_write(self):
        self.make_db()
        ctx = self.read_ctx()
        self.assertTrue(ctx.db.read_only)
        self.assertTrue(ctx.db.q("SELECT COUNT(*) FROM hosts"))  # 可读
        with self.assertRaises(RuntimeError):
            ctx.db.execute("DELETE FROM hosts")

    def test_read_only_missing_db_does_not_create_directories(self):
        from pcc.services.context import open_ctx
        # data_dir 不存在，read_only 不应 mkdir，也不应落 pcc.db
        self.assertFalse(os.path.exists(self.CONFIG.data_dir))
        ctx = open_ctx(read_only=True, quiet=True, announce=False)
        self.assertFalse(os.path.exists(self.CONFIG.data_dir))
        self.assertFalse(os.path.exists(os.path.join(self.CONFIG.data_dir, "pcc.db")))
        self.assertTrue(ctx.db.read_only)

    def test_write_context_initializes_db_and_host(self):
        from pcc.services.context import open_ctx
        ctx = open_ctx(read_only=False, quiet=True, announce=False, with_pty=False)
        self.assertTrue(os.path.isfile(self.CONFIG.db_path))
        self.assertIsNotNone(ctx.db.q1("SELECT id FROM hosts WHERE id='local'"))


class CrossProcessLockTests(_Base):
    def test_two_os_processes_conflict_on_same_write_lock(self):
        lockdir = os.path.join(self.tmp, "locks")
        old = os.environ.get("PCC_LOCK_DIR")
        os.environ["PCC_LOCK_DIR"] = lockdir
        code = (
            "import sys,time\n"
            f"sys.path.insert(0, {SERVER!r})\n"
            "from pcc.services import locks\n"
            "h = locks.acquire('nodes.create', what='child-test')\n"
            "print('LOCKED', flush=True)\n"
            "time.sleep(1.2)\n"
            "h.release()\n"
        )
        env = dict(os.environ)
        env["PCC_LOCK_DIR"] = lockdir
        proc = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, env=env)
        try:
            line = proc.stdout.readline().strip()
            self.assertEqual(line, "LOCKED")
            from pcc import util
            from pcc.services import locks
            with self.assertRaises(util.ApiError) as cm:
                locks.acquire("nodes.create", what="parent-test")
            self.assertEqual(cm.exception.status, 409)
            self.assertEqual((cm.exception.detail or {}).get("scope"), "cross-process")
        finally:
            proc.wait(timeout=10)
            if proc.stdout:
                proc.stdout.close()
            if proc.stderr:
                proc.stderr.close()
            if old is None:
                os.environ.pop("PCC_LOCK_DIR", None)
            else:
                os.environ["PCC_LOCK_DIR"] = old

    def test_in_process_conflict_and_release(self):
        lockdir = os.path.join(self.tmp, "locks")
        old = os.environ.get("PCC_LOCK_DIR")
        os.environ["PCC_LOCK_DIR"] = lockdir
        try:
            from pcc import util
            from pcc.services import locks
            h = locks.acquire("shares.test", what="t1")
            with self.assertRaises(util.ApiError):
                locks.acquire("shares.test", what="t2")
            h.release()
            h2 = locks.acquire("shares.test", what="t3")
            h2.release()
        finally:
            if old is None:
                os.environ.pop("PCC_LOCK_DIR", None)
            else:
                os.environ["PCC_LOCK_DIR"] = old


class KernelServiceTests(_Base):
    def setUp(self):
        super().setUp()
        self.make_db()
        self.ctx = self.read_ctx()

    def test_install_default_forbids_pty_and_maps_exit_3(self):
        from pcc import kernel_install as ki
        from pcc.services import kernels as kn
        from pcc.services.errors import ServiceError
        plan = {"kernel": "xray", "role": "server", "mode": "pty",
                "source_missing": False, "reason": "只有交互入口"}
        with mock.patch.object(ki, "plan_one", return_value=plan):
            with self.assertRaises(ServiceError) as cm:
                kn.install(self.ctx, "xray", role="server", allow_pty=False)
        self.assertEqual(cm.exception.code, "UNSUPPORTED")
        self.assertEqual(cm.exception.exit_code, 3)
        self.assertIn("needs_pty", cm.exception.data)

    def test_install_allow_pty_dry_run(self):
        from pcc import kernel_install as ki
        from pcc.services import kernels as kn
        plan = {"kernel": "xray", "role": "server", "mode": "pty",
                "source_missing": False}
        with mock.patch.object(ki, "plan_one", return_value=plan):
            with mock.patch.object(ki, "start", side_effect=AssertionError("no start")):
                data = kn.install(self.ctx, "xray", role="server",
                                  allow_pty=True, dry_run=True)
        self.assertTrue(data["dry_run"])
        self.assertEqual(data["would_install"], ["xray"])

    def test_install_all_expands_four_kernels_and_dry_run_plans(self):
        from pcc import kernel_install as ki
        from pcc.services import kernels as kn
        with mock.patch.object(ki, "plan_one", side_effect=lambda k, r: {
                "kernel": k, "role": r, "mode": "exec", "source_missing": False}) as plan, \
                mock.patch.object(ki, "start", side_effect=AssertionError("no start")):
            data = kn.install(self.ctx, "all", role="server", dry_run=True)
        self.assertEqual(data["would_install"], list(kn.KERNELS))
        self.assertEqual([p["kernel"] for p in data["kernels"]], list(kn.KERNELS))
        self.assertEqual(plan.call_count, 4)
        self.assertTrue(all(c.args[1] == "server" for c in plan.call_args_list))
        self.assertEqual([c.args[0] for c in plan.call_args_list], list(kn.KERNELS))

    def test_install_all_starts_one_task_with_all_four_and_role(self):
        from pcc import kernel_install as ki
        from pcc.services import kernels as kn
        snap = {"state": "succeeded",
                "kernels": [{"kernel": k, "state": "succeeded", "mode": "exec"}
                            for k in kn.KERNELS]}
        with mock.patch.object(ki, "plan_one", side_effect=lambda k, r: {
                "kernel": k, "role": r, "mode": "exec", "source_missing": False}), \
                mock.patch.object(ki, "start", return_value=("task_all", snap)) as start, \
                mock.patch.object(ki, "snapshot", return_value=snap):
            data = kn.install(self.ctx, "all", role="server", timeout=1,
                              poll=0.001)
        self.assertTrue(data["ok"])
        self.assertEqual(data["kernels"], list(kn.KERNELS))
        self.assertEqual(start.call_count, 1, "all 只建一个任务、只占一把锁")
        self.assertEqual(start.call_args.args[1], list(kn.KERNELS))
        self.assertEqual(start.call_args.args[2], "server")
        self.assertFalse(start.call_args.kwargs["allow_pty"])

    def test_install_all_lock_conflict_maps_to_exit_5(self):
        from pcc import kernel_install as ki
        from pcc import util
        from pcc.services import kernels as kn
        from pcc.services.errors import ServiceError
        with mock.patch.object(ki, "plan_one", side_effect=lambda k, r: {
                "kernel": k, "role": r, "mode": "exec", "source_missing": False}), \
                mock.patch.object(ki, "start",
                                  side_effect=util.conflict("写锁被占用：kernels.install",
                                                            {"lock": "kernels.install"})):
            with self.assertRaises(ServiceError) as cm:
                kn.install(self.ctx, "all", role="server")
        self.assertEqual(cm.exception.code, "CONFLICT")
        self.assertEqual(cm.exception.exit_code, 5)

    def test_install_all_role_mismatch_is_exit_6(self):
        from pcc.services import kernels as kn
        from pcc.services.errors import ServiceError
        with self.assertRaises(ServiceError) as cm:
            kn.install(self.ctx, "all", role="client", dry_run=True)
        self.assertEqual(cm.exception.exit_code, 6)

    def test_install_passes_allow_pty_and_waits_snapshot(self):
        from pcc import kernel_install as ki
        from pcc.services import kernels as kn
        plan = {"kernel": "xray", "role": "server", "mode": "exec",
                "source_missing": False}
        snap = {"state": "succeeded",
                "kernels": [{"kernel": "xray", "state": "succeeded", "mode": "exec"}]}
        with mock.patch.object(ki, "plan_one", return_value=plan), \
                mock.patch.object(ki, "start", return_value=("task_x", snap)) as start, \
                mock.patch.object(ki, "snapshot", return_value=snap):
            data = kn.install(self.ctx, "xray", role="server", timeout=1,
                              poll=0.001)
        self.assertTrue(data["ok"])
        self.assertEqual(data["run_id"], "task_x")
        self.assertFalse(start.call_args.kwargs["allow_pty"])

    def test_role_mismatch_is_permission_denied(self):
        from pcc.services import kernels as kn
        from pcc.services.errors import ServiceError
        with self.assertRaises(ServiceError) as cm:
            kn.install(self.ctx, "xray", role="client", dry_run=True)
        self.assertEqual(cm.exception.exit_code, 6)

    def test_uninstall_requires_confirmation_and_supports_dry_run(self):
        from pcc.services import kernels as kn
        from pcc.services.errors import ServiceError
        with mock.patch("pcc.uninstall.run", side_effect=AssertionError("no run")):
            with self.assertRaises(ServiceError) as cm:
                kn.uninstall(self.ctx, "xray", role="server")
            self.assertEqual(cm.exception.code, "CONFIRMATION_REQUIRED")
            self.assertEqual(cm.exception.exit_code, 2)
            data = kn.uninstall(self.ctx, "xray", role="server", yes=True,
                                dry_run=True)
            self.assertTrue(data["dry_run"])

    def test_kernel_list_and_status_reuse_probes(self):
        from pcc import kernel_install as ki
        from pcc import readers
        from pcc.services import kernels as kn
        rep = readers.CoreReport("xray", "server")
        rep.installed = True
        rep.engine_version = "9.9.9"
        with mock.patch.dict(readers.PROBES, {("xray", "server"): lambda: rep},
                             clear=False):
            with mock.patch.object(ki, "plan_one",
                                   return_value={"kernel": "xray", "mode": "exec"}):
                data = kn.status(self.ctx, "xray")
        self.assertEqual(data["probe"]["installed"], True)
        self.assertEqual(data["plan"]["mode"], "exec")
        self.assertEqual(data["kernel"], "xray")


class NodeServiceTests(_Base):
    def setUp(self):
        super().setUp()
        self.db = self.make_db()
        now = 1.0
        self.db.insert("nodes", {
            "id": "node_1", "host_id": "local", "project_id": "xray",
            "role": "server", "node_key": "x-1", "name": "pcc-xray01",
            "protocol": "vless", "transport": "ws", "security": "tls",
            "address": "127.0.0.1", "port": 30001, "status": "active",
            "config_state": "ok", "share_state": "", "source_config_ref": "",
            "extra": "{}", "created_at": now, "updated_at": now,
        })
        self.ctx = self.read_ctx()

    def test_list_nodes_read_only_and_counts(self):
        from pcc.services import nodes as nd
        data = nd.list_nodes(self.ctx, project="xray")
        self.assertEqual(data["count"], 1)
        self.assertEqual(data["counts"]["xray"], 1)
        self.assertEqual(data["nodes"][0]["name"], "pcc-xray01")
        self.assertNotIn("extra", data["nodes"][0])

    def test_schema_without_proto_returns_protocols_not_fields(self):
        from pcc.services import nodes as nd
        with mock.patch("pcc.node_run.node_protocols", return_value=["vless", "trojan"]):
            data = nd.schema(self.ctx, "xray", None)
        self.assertEqual(data["protocols"], ["vless", "trojan"])
        self.assertEqual(data["fields"], [])
        self.assertEqual(data["code"], "PROTO_REQUIRED")

    def test_create_dry_run_validates_without_kernel_call(self):
        from pcc.services import nodes as nd
        doc = {"supported": True, "project": "xray", "proto": "vless",
               "fields": [{"name": "sni", "type": "text", "required": True}],
               "presets": [], "meta": {}}
        with mock.patch("pcc.node_schema.get", return_value=doc), \
                mock.patch("pcc.node_schema.create",
                           side_effect=AssertionError("must not create")):
            data = nd.create(self.ctx, "xray", "vless", {"sni": "a.example.com"},
                             actor="tester", ip="127.0.0.1", dry_run=True)
        self.assertTrue(data["dry_run"])
        self.assertEqual(data["submitted"], ["sni"])

    def test_create_uses_shared_web_function_with_explicit_actor(self):
        from pcc.services import nodes as nd
        with mock.patch("pcc.services.nodes.create_node_with_params",
                        return_value={"ok": True, "node": "n1"}) as call:
            data = nd.create(self.ctx, "xray", "vless",
                             {"sni": "a.example.com"}, actor="tester",
                             ip="127.0.0.1", attach_argo={"host": "t.example.com"})
        self.assertEqual(data["node"], "n1")
        kwargs = call.call_args.kwargs
        body = call.call_args.args[1]
        self.assertEqual(kwargs["actor"], "tester")
        self.assertEqual(kwargs["ip"], "127.0.0.1")
        self.assertEqual(body["attach_argo"], {"host": "t.example.com"})

    def test_delete_requires_confirmation_then_reuses_existing_dispatch(self):
        from pcc.services import nodes as nd
        from pcc.services.errors import ServiceError
        with mock.patch("pcc.api_system._dispatch_node_delete",
                        return_value={"ok": True, "task_ids": ["task_1"]}) as disp:
            with self.assertRaises(ServiceError) as cm:
                nd.delete(self.ctx, node_id="node_1", actor="tester",
                          ip="127.0.0.1")
            self.assertEqual(cm.exception.code, "CONFIRMATION_REQUIRED")
            self.assertEqual(disp.call_count, 0)
            out = nd.delete(self.ctx, node_id="node_1", actor="tester",
                            ip="127.0.0.1", yes=True)
        self.assertTrue(out["ok"])
        self.assertEqual(disp.call_count, 1)
        req = disp.call_args.args[1]
        self.assertEqual(req.ctx["user"]["username"], "tester")
        self.assertEqual(req.client_ip, "127.0.0.1")

    def test_delete_missing_node_is_not_found(self):
        from pcc.services import nodes as nd
        from pcc.services.errors import ServiceError
        with self.assertRaises(ServiceError) as cm:
            nd.delete(self.ctx, node_id="nope", actor="tester")
        self.assertEqual(cm.exception.exit_code, 4)


class ShareServiceTests(_Base):
    def setUp(self):
        super().setUp()
        self.make_db()
        self.ctx = self.read_ctx()

    def test_list_masks_tokens_by_default(self):
        from pcc.services import shares as sh
        raw = {"shares": [
            {"share_id": "0123456789abcdef0123456789abcdef", "provider": "xray",
             "url": "/share/0123456789abcdef0123456789abcdef", "owner": "pcc",
             "meta": {"node": "n1"}, "state": "active"},
        ]}
        with mock.patch.object(sh, "_builtin", return_value=raw):
            masked = sh.list_shares(self.ctx)
            raw_out = sh.list_shares(self.ctx, include_secrets=True)
        rec = masked["shares"][0]
        self.assertNotIn("share_id", rec)
        self.assertNotIn("url", rec)
        self.assertEqual(rec["token_hint"], "01234567..")
        self.assertIn("share_id", raw_out["shares"][0])

    def test_list_only_pcc_owner_by_default(self):
        from pcc.services import shares as sh
        with mock.patch.object(sh, "_builtin", return_value={"shares": []}) as b:
            sh.list_shares(self.ctx)
        self.assertEqual(b.call_args.args[1]["owner"], "pcc")

    def test_create_rejects_zero_ttl_or_uses(self):
        from pcc.services import shares as sh
        from pcc.services.errors import ServiceError
        for ttl, uses in ((0, 1), (24, 0), (-1, 1), (24, -3)):
            with self.subTest(ttl=ttl, uses=uses):
                with self.assertRaises(ServiceError) as cm:
                    sh.create_channel(self.ctx, channel="mihomo-all",
                                      ttl_hours=ttl, max_uses=uses)
                self.assertEqual(cm.exception.exit_code, 2)
        with self.assertRaises(ServiceError):
            sh._pos_int("abc", 24, "ttl")


class SubscriptionServiceTests(_Base):
    def setUp(self):
        super().setUp()
        self.make_db()
        self.ctx = self.read_ctx()
        self.calls = []

        class _Mgr:
            def create(inner, **kw):
                self.calls.append(kw)
                return {"id": "sub_x", "token": "t" * 40, "token_hint": "t" * 6,
                        "label": kw.get("label"), "kernels": kw.get("kernels"),
                        "ttl_expires_at": 1, "max_syncs": kw.get("max_syncs"),
                        "sync_count": 0, "created_at": 1}
        self.mgr = _Mgr()

    def test_defaults_are_30_days_and_20_syncs(self):
        from pcc.services import subscriptions as sb
        with mock.patch("pcc.api_sub_admin._manager", return_value=self.mgr):
            data = sb.create(self.ctx, label="home", base_url="http://example.com",
                             actor="tester")
        self.assertEqual(self.calls[0]["ttl_seconds"], 30 * 86400)
        self.assertEqual(self.calls[0]["max_syncs"], 20)
        self.assertEqual(data["max_syncs"], 20)
        self.assertFalse(data["permanent"])

    def test_zero_values_are_rejected_unless_permanent(self):
        from pcc.services import subscriptions as sb
        from pcc.services.errors import ServiceError
        with mock.patch("pcc.api_sub_admin._manager", return_value=self.mgr):
            for kw in ({"ttl_days": 0}, {"max_syncs": 0},
                       {"ttl_days": -1}, {"max_syncs": -2},
                       {"max_syncs": 1.5}, {"max_syncs": True},
                       {"ttl_days": False}):
                with self.subTest(kw=kw):
                    with self.assertRaises(ServiceError) as cm:
                        sb.create(self.ctx, base_url="http://example.com", **kw)
                    self.assertEqual(cm.exception.exit_code, 2)
        self.assertEqual(self.calls, [])

    def test_permanent_requires_explicit_confirmation(self):
        from pcc.services import subscriptions as sb
        from pcc.services.errors import ServiceError
        with mock.patch("pcc.api_sub_admin._manager", return_value=self.mgr):
            with self.assertRaises(ServiceError) as cm:
                sb.create(self.ctx, permanent=True,
                          base_url="http://example.com")
            self.assertEqual(cm.exception.code, "CONFIRMATION_REQUIRED")
            self.assertEqual(self.calls, [])
            data = sb.create(self.ctx, permanent=True, confirmed=True,
                             base_url="http://example.com")
        self.assertTrue(data["permanent"])
        self.assertIsNone(self.calls[0]["ttl_seconds"])
        self.assertEqual(self.calls[0]["max_syncs"], 0)


class VerifyStatusTests(_Base):
    def setUp(self):
        super().setUp()
        self.make_db()
        self.ctx = self.read_ctx()

    def test_status_reports_headless_and_role(self):
        from pcc.services import verify as vf
        with mock.patch.object(vf, "_probe_cores", return_value=[]):
            data = vf.status(self.ctx)
        self.assertEqual(data["role"], "server")
        self.assertTrue(data["web"]["headless"])
        self.assertTrue(data["db"]["read_only"])

    def test_verify_pcc_scope_read_only(self):
        from pcc.services import verify as vf
        with mock.patch("pcc.readers.systemd_state", return_value="active"):
            data = vf.verify(self.ctx, scope="pcc")
        self.assertTrue(data["ok"], data)
        ids = {c["id"] for c in data["checks"]}
        self.assertIn("pcc.db", ids)
        self.assertIn("pcc.web_dist", ids)
        self.assertTrue(any("headless" in str(c.get("evidence")) for c in data["checks"]))

    def test_verify_rejects_unknown_scope(self):
        from pcc.services import verify as vf
        from pcc.services.errors import ServiceError
        with self.assertRaises(ServiceError) as cm:
            vf.verify(self.ctx, scope="nope")
        self.assertEqual(cm.exception.exit_code, 2)


if __name__ == "__main__":
    unittest.main()
