"""单机边界回归：不合并远程主机、不把远程任务当本机执行、客户端接口不泄 token。

背景（治理审计 P1-6 / U-01）：
  * `api_hosts.py` 仍能创建 remote/ssh 主机，`selfhost.merge_legacy_hosts()`
    启动时把 remote 行的 cores/nodes/tasks 全改挂到 `local` 并删掉行；
  * queued 任务可能被 Runner 当成本机任务执行（远程主机操作不是本机操作）；
  * `/api/hosts/{id}/clients` 会带回局域网分发原始 token。

这里锁死最小安全语义：**本机 host 永远 local；远程记录只读保留；远程/SSH
上的 node/install/action 在 API 与 Runner 两层都被拒绝；本机任务仍可入队。**
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))
MANIFESTS = os.path.join(ROOT, "manifests")


def _set_role(value: str) -> str:
    from pcc.config import CONFIG
    old = CONFIG.role
    CONFIG.role = value
    return old


def _restore_role(old: str) -> None:
    from pcc.config import CONFIG
    CONFIG.role = old


class _Auth:
    def authenticate_user(self, req):
        req.ctx["user"] = {"id": 1, "username": "tester", "role": "admin"}
        return req.ctx["user"]

    def require_admin(self, req):
        user = req.ctx.get("user") or {}
        if user.get("role") != "admin":
            from pcc.util import ApiError
            raise ApiError(403, "forbidden", "admin required")

    def check_csrf(self, req):
        return None


def _make_db(tmp: str):
    from pcc.db import Database
    db = Database(os.path.join(tmp, "pcc.db"))
    db.init()
    return db


def _insert_host(db, hid: str, kind: str, address: str, transport: str | None = None,
                 name: str | None = None):
    db.insert("hosts", {
        "id": hid, "name": name or hid, "address": address, "kind": kind,
        "transport": transport if transport is not None else "local",
        "notes": "", "enabled": 1, "created_at": 1.0, "updated_at": 1.0,
    })


def _make_ctx(db, reg=None, hub=None):
    from pcc.config import CONFIG
    from pcc.context import Ctx
    return Ctx(db=db, auth=None, hub=hub, reg=reg, cfg=CONFIG, pty=None, probes={})


def _app(ctx, module):
    from pcc.web import App, Router
    router = Router()
    module.register(router, ctx)
    app = App(router, None)
    app.auth = _Auth()
    return app


def _call(app, method: str, path: str, body=None, query=None):
    from pcc.util import ApiError
    from pcc.web import Request
    req = Request()
    req.method = method
    req.path = path
    req.query = {k: [str(v)] for k, v in (query or {}).items()}
    req.body = json.dumps(body).encode() if body is not None else b""
    req.ctx = {"user": {"id": 1, "username": "tester", "role": "admin"},
               "csrf": True}
    req.client_ip = "127.0.0.1"
    try:
        resp = app.handle(req)
    except ApiError as e:
        return e.status, {"error": {"code": e.code, "message": e.message,
                                    "detail": getattr(e, "detail", None)}}
    payload = resp.body
    if isinstance(payload, (bytes, bytearray)):
        try:
            payload = json.loads(payload.decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError):
            payload = {}
    return getattr(resp, "status", 200), payload


def _err(payload) -> dict:
    return (payload or {}).get("error") or {}


class SelfhostMergeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-hosts-merge-")
        self.db = _make_db(self.tmp)
        self.ctx = _make_ctx(self.db)

    def _core(self, hid, pid="xray"):
        self.db.insert("cores", {
            "host_id": hid, "project_id": pid, "role": "server", "installed": 1,
        })

    def _node(self, hid, key, pid="xray"):
        self.db.insert("nodes", {
            "id": f"n-{hid}-{key}", "host_id": hid, "project_id": pid,
            "role": "server", "node_key": key, "name": key,
            "created_at": 1.0, "updated_at": 1.0,
        })

    def _task(self, hid, tid="t1"):
        self.db.insert("tasks", {
            "id": tid, "host_id": hid, "project_id": "xray", "role": "server",
            "action": "core.install.server", "state": "queued",
            "created_at": 1.0,
        })

    def test_remote_rows_and_their_data_are_never_merged_into_local(self):
        _insert_host(self.db, "local", "local", "127.0.0.1")
        _insert_host(self.db, "far", "remote", "203.0.113.7", "ssh")
        self._core("far", "xray")
        self._node("far", "node-1")
        self._task("far", "task-far")

        from pcc.selfhost import merge_legacy_hosts
        merged = merge_legacy_hosts(self.ctx)

        self.assertEqual(merged, 0, "remote 行不是本机重复行")
        row = self.db.q1("SELECT id, kind, transport FROM hosts WHERE id='far'")
        self.assertIsNotNone(row, "remote 主机记录必须保留")
        self.assertEqual(dict(row)["kind"], "remote")
        self.assertEqual(dict(row)["transport"], "ssh")
        self.assertEqual(dict(self.db.q1(
            "SELECT host_id FROM cores WHERE project_id='xray'"))["host_id"], "far")
        self.assertEqual(dict(self.db.q1(
            "SELECT host_id FROM nodes WHERE node_key='node-1'"))["host_id"], "far")
        self.assertEqual(dict(self.db.q1(
            "SELECT host_id FROM tasks WHERE id='task-far'"))["host_id"], "far")
        self.assertEqual(int(self.db.scalar(
            "SELECT COUNT(*) FROM cores WHERE host_id='local'", (), 0)), 0)

    def test_remote_kind_is_not_merged_even_if_transport_says_local(self):
        _insert_host(self.db, "local", "local", "127.0.0.1")
        _insert_host(self.db, "far2", "remote", "127.0.0.1", "local")
        self._core("far2", "mihomo")
        from pcc.selfhost import merge_legacy_hosts
        self.assertEqual(merge_legacy_hosts(self.ctx), 0)
        self.assertIsNotNone(self.db.q1("SELECT id FROM hosts WHERE id='far2'"))
        self.assertEqual(dict(self.db.q1(
            "SELECT host_id FROM cores WHERE project_id='mihomo'"))["host_id"], "far2")

    def test_only_explicit_local_duplicates_are_merged_and_idempotent(self):
        _insert_host(self.db, "local", "local", "127.0.0.1")
        _insert_host(self.db, "dup", "local", "127.0.0.1", "local")
        _insert_host(self.db, "far", "remote", "203.0.113.8", "ssh")
        self._core("dup", "xray")
        self._node("dup", "node-dup")
        self._task("dup", "task-dup")
        self._core("far", "mihomo")

        from pcc.selfhost import merge_legacy_hosts
        self.assertEqual(merge_legacy_hosts(self.ctx), 1)
        self.assertIsNone(self.db.q1("SELECT id FROM hosts WHERE id='dup'"))
        self.assertIsNotNone(self.db.q1("SELECT id FROM hosts WHERE id='far'"))
        self.assertEqual(dict(self.db.q1(
            "SELECT host_id FROM tasks WHERE id='task-dup'"))["host_id"], "local")
        self.assertEqual(dict(self.db.q1(
            "SELECT host_id FROM cores WHERE project_id='mihomo'"))["host_id"], "far")

        # 幂等：第二次启动不重复合并、也不动 remote 行
        self.assertEqual(merge_legacy_hosts(self.ctx), 0)
        self.assertIsNotNone(self.db.q1("SELECT id FROM hosts WHERE id='far'"))
        self.assertEqual(int(self.db.scalar(
            "SELECT COUNT(*) FROM cores WHERE host_id='local'", (), 0)), 1)

    def test_ensure_forces_local_row_to_be_local(self):
        _insert_host(self.db, "local", "remote", "203.0.113.9", "ssh")
        from unittest import mock
        from pcc import selfhost
        with mock.patch.object(selfhost.readers, "system_info",
                               return_value={"hostname": "box"}):
            hid = selfhost.ensure(self.ctx)
        self.assertEqual(hid, "local")
        row = dict(self.db.q1("SELECT kind, transport, address FROM hosts WHERE id='local'"))
        self.assertEqual(row["kind"], "local")
        self.assertEqual(row["transport"], "local")
        self.assertEqual(row["address"], "127.0.0.1")


class HostApiSafetyTests(unittest.TestCase):
    def setUp(self):
        self._old_role = _set_role("server")
        self.tmp = tempfile.mkdtemp(prefix="pcc-hosts-api-")
        self.db = _make_db(self.tmp)
        _insert_host(self.db, "local", "local", "127.0.0.1")
        _insert_host(self.db, "remote1", "remote", "203.0.113.20", "ssh")
        from pcc import api_hosts
        self.ctx = _make_ctx(self.db)
        self.app = _app(self.ctx, api_hosts)

    def tearDown(self):
        _restore_role(self._old_role)

    def test_remote_and_ssh_creation_is_rejected_without_inserting(self):
        cases = [
            {"name": "evil-remote", "kind": "remote", "address": "203.0.113.5"},
            {"name": "evil-ssh", "kind": "local", "transport": "ssh",
             "address": "127.0.0.1"},
            {"name": "evil-addr", "kind": "local", "address": "203.0.113.6"},
        ]
        for body in cases:
            st, payload = _call(self.app, "POST", "/api/hosts", body)
            self.assertEqual(st, 409, payload)
            self.assertEqual(_err(payload).get("code"), "remote_host_unsupported")
            self.assertIn("只管理本机", _err(payload).get("message", ""))
            self.assertIsNone(self.db.q1("SELECT id FROM hosts WHERE name=?",
                                         (body["name"],)))

    def test_plain_loopback_local_create_still_works_for_existing_clients(self):
        st, payload = _call(self.app, "POST", "/api/hosts",
                            {"name": "localbox", "address": "127.0.0.1"})
        self.assertEqual(st, 200, payload)
        row = dict(self.db.q1("SELECT kind, transport FROM hosts WHERE name='localbox'"))
        self.assertEqual(row, {"kind": "local", "transport": "local"})

    def test_local_record_cannot_be_patched_into_remote_or_ssh(self):
        for body in ({"transport": "ssh"}, {"address": "203.0.113.9"},
                     {"ssh_user": "root"}, {"kind": "remote"}):
            st, payload = _call(self.app, "PATCH", "/api/hosts/local", body)
            self.assertIn(st, (400, 409), payload)
        row = dict(self.db.q1(
            "SELECT kind, transport, address FROM hosts WHERE id='local'"))
        self.assertEqual(row, {"kind": "local", "transport": "local",
                               "address": "127.0.0.1"})
        # 普通元数据仍可改（保留已验收的本机管理行为）
        st, payload = _call(self.app, "PATCH", "/api/hosts/local",
                            {"notes": "本机备注"})
        self.assertEqual(st, 200, payload)

    def test_remote_record_is_readonly_but_can_be_deleted_for_cleanup(self):
        st, payload = _call(self.app, "PATCH", "/api/hosts/remote1",
                            {"notes": "x"})
        self.assertEqual(st, 409, payload)
        self.assertEqual(_err(payload).get("code"), "remote_host_readonly")
        st, payload = _call(self.app, "DELETE", "/api/hosts/remote1")
        self.assertEqual(st, 200, payload)
        self.assertIsNone(self.db.q1("SELECT id FROM hosts WHERE id='remote1'"))

    def test_remote_check_and_scan_are_rejected_before_any_executor(self):
        from unittest import mock
        from pcc import inventory, transport
        for module, path in (
            (__import__("pcc.api_hosts", fromlist=["x"]),
             "/api/hosts/remote1/check"),
            (inventory, "/api/hosts/remote1/scan"),
        ):
            app = _app(self.ctx, module)
            with mock.patch.object(transport, "executor_for_host",
                                   side_effect=AssertionError("不应触碰执行器")):
                st, payload = _call(app, "POST", path)
            self.assertEqual(st, 409, (path, payload))
            self.assertEqual(_err(payload).get("code"),
                             "remote_execution_unsupported")
            self.assertIn("历史远程", _err(payload).get("message", ""))


class DispatchAndRunnerSafetyTests(unittest.TestCase):
    def setUp(self):
        self._old_role = _set_role("server")
        self.tmp = tempfile.mkdtemp(prefix="pcc-hosts-run-")
        self.db = _make_db(self.tmp)
        _insert_host(self.db, "local", "local", "127.0.0.1")
        _insert_host(self.db, "remote1", "remote", "203.0.113.30", "ssh")
        from pcc.actions import Registry
        from pcc.hub import Hub
        self.reg = Registry(MANIFESTS)
        self.assertFalse(self.reg.errors, self.reg.errors)
        self.hub = Hub(self.db)
        self.ctx = _make_ctx(self.db, reg=self.reg, hub=self.hub)

    def tearDown(self):
        _restore_role(self._old_role)

    def test_remote_action_is_rejected_before_queueing(self):
        from pcc import api_tasks
        app = _app(self.ctx, api_tasks)
        st, payload = _call(app, "POST", "/api/actions", {
            "host_id": "remote1", "project_id": "sing-box",
            "action_id": "logs.view", "params": {}})
        self.assertEqual(st, 409, payload)
        self.assertEqual(_err(payload).get("code"), "remote_execution_unsupported")
        self.assertIn("历史远程", _err(payload).get("message", ""))
        self.assertEqual(int(self.db.scalar(
            "SELECT COUNT(*) FROM tasks", (), 0)), 0, "不得排入执行队列")

    def test_remote_pty_session_is_rejected(self):
        from pcc import api_pty
        app = _app(self.ctx, api_pty)
        st, payload = _call(app, "POST", "/api/pty/sessions", {
            "host_id": "remote1", "project_id": "xray",
            "action_id": "node.create"})
        self.assertEqual(st, 409, payload)
        self.assertEqual(_err(payload).get("code"), "remote_execution_unsupported")

    def test_local_action_still_queues(self):
        from pcc import api_tasks
        app = _app(self.ctx, api_tasks)
        st, payload = _call(app, "POST", "/api/actions", {
            "host_id": "local", "project_id": "sing-box",
            "action_id": "logs.view", "params": {}})
        self.assertEqual(st, 200, payload)
        row = self.db.q1("SELECT host_id, state FROM tasks WHERE id=?",
                         (payload.get("task_id"),))
        self.assertIsNotNone(row)
        self.assertEqual(dict(row)["host_id"], "local")
        self.assertEqual(dict(row)["state"], "queued")

    def test_runner_refuses_queued_remote_task_without_executing(self):
        from unittest import mock
        from pcc import runner, transport
        tid = self.hub.create_task("logs.view", "remote1", "sing-box", "server",
                                   {}, title="remote logs")
        r = runner.Runner(self.ctx)
        with mock.patch.object(transport, "executor_for_host",
                               side_effect=AssertionError("绝不执行远程任务")):
            r._run_one(tid)
        row = dict(self.db.q1("SELECT state, error FROM tasks WHERE id=?", (tid,)))
        self.assertEqual(row["state"], "failed")
        self.assertIn("历史远程", row["error"] or "")

    def test_remote_node_delete_is_rejected_without_task(self):
        from pcc import api_system
        self.db.insert("nodes", {
            "id": "node-far", "host_id": "remote1", "project_id": "sing-box",
            "role": "server", "node_key": "far-node", "name": "far-node",
            "created_at": 1.0, "updated_at": 1.0,
        })
        app = _app(self.ctx, api_system)
        st, payload = _call(app, "POST", "/api/nodes/node-far/delete", {})
        self.assertEqual(st, 409, payload)
        self.assertEqual(_err(payload).get("code"), "not_supported")
        self.assertIn("历史远程", _err(payload).get("message", ""))
        self.assertEqual(int(self.db.scalar(
            "SELECT COUNT(*) FROM tasks", (), 0)), 0)


class ClientsApiSafetyTests(unittest.TestCase):
    def setUp(self):
        self._old_role = _set_role("server")
        self.tmp = tempfile.mkdtemp(prefix="pcc-hosts-clients-")
        self.db = _make_db(self.tmp)
        _insert_host(self.db, "local", "local", "127.0.0.1")
        _insert_host(self.db, "remote1", "remote", "203.0.113.40", "ssh")
        self.ctx = _make_ctx(self.db)
        self.TOKEN = "LAN-RAW-TOKEN-9f8e7d6c5b4a"
        self.MASK = "LAN-****-5b4a"

    def tearDown(self):
        _restore_role(self._old_role)

    def _registry(self):
        from pcc.clients.base import (ClientRegistry, ClientSnapshot,
                                      LanDistribution)

        class Fake:
            def __init__(self, cid, snap=None, boom=None):
                self.client_id = cid
                self._snap = snap
                self._boom = boom

            def probe(self):
                if self._boom:
                    raise self._boom
                return self._snap

        def snap(cid, status="ok", installed=True):
            return ClientSnapshot(
                client_id=cid, status=status, installed=installed, node_count=2,
                project_version="1.2.3",
                lan=LanDistribution(
                    supported=True, service="xbd-share", status="active",
                    port=9293,
                    url=f"http://192.0.2.10:9293/sub/{self.TOKEN}",
                    url_masked=f"http://192.0.2.10:9293/sub/{self.MASK}",
                    token=self.TOKEN, token_masked=self.MASK))

        reg = ClientRegistry()
        reg.register(Fake("xray", snap("xray")))
        reg.register(Fake("mihomo", boom=RuntimeError("mihomo 探测失败")))
        reg.register(Fake("sing-box", snap("sing-box",
                                           status="not_installed",
                                           installed=False)))
        reg.register(Fake("hysteria2", snap("hysteria2")))
        return reg

    def _app(self, module):
        from pcc import api_clients
        ctx = self.ctx

        def fake_registry(_ctx, host, only=None):
            reg = self._registry()
            if only:
                keep = type(reg)()
                for cid in only:
                    adapter = reg.get(cid)
                    if adapter is not None:
                        keep.register(adapter)
                return keep
            return reg

        orig = api_clients._registry_for
        api_clients._registry_for = fake_registry
        self.addCleanup(setattr, api_clients, "_registry_for", orig)
        return _app(ctx, module)

    def test_clients_list_reads_real_status_isolates_failures_and_hides_token(self):
        app = self._app(__import__("pcc.api_clients", fromlist=["x"]))
        st, payload = _call(app, "GET", "/api/hosts/local/clients")
        self.assertEqual(st, 200, payload)
        clients = payload["clients"]
        self.assertEqual(list(clients), ["xray", "mihomo", "sing-box", "hysteria2"])
        self.assertEqual(clients["xray"]["status"], "ok")
        self.assertEqual(clients["mihomo"]["status"], "failed")
        self.assertIn("mihomo 探测失败", clients["mihomo"]["error"])
        self.assertEqual(clients["sing-box"]["status"], "not_installed")
        self.assertEqual(clients["hysteria2"]["status"], "ok")
        self.assertEqual(payload["summary"]["ok"], 2)
        self.assertEqual(payload["summary"]["failed"], 1)

        # 失败落库规则不变：显式 role=client，且各客户端各自一行
        rows = {r["project_id"]: dict(r) for r in self.db.q(
            "SELECT project_id, role, installed FROM cores WHERE host_id='local'")}
        self.assertEqual(rows["xray"]["role"], "client")
        self.assertEqual(rows["xray"]["installed"], 1)
        self.assertEqual(rows["mihomo"]["installed"], 0)

        # 绝不输出 LAN 原始 token：既不在 token 字段，也不藏在 url 里
        blob = json.dumps(payload, ensure_ascii=False)
        self.assertNotIn(self.TOKEN, blob)
        lan = clients["xray"]["lan"]
        self.assertNotIn("token", lan)
        self.assertEqual(lan["url"], lan["url_masked"])
        self.assertEqual(lan["token_masked"], self.MASK)

    def test_remote_clients_status_remains_readable_for_read_only_view(self):
        app = self._app(__import__("pcc.api_clients", fromlist=["x"]))
        st, payload = _call(app, "GET", "/api/hosts/remote1/clients")
        self.assertEqual(st, 200, payload)
        self.assertEqual(payload["host"]["id"], "remote1")
        self.assertEqual(payload["clients"]["xray"]["status"], "ok")
        self.assertNotIn(self.TOKEN, json.dumps(payload, ensure_ascii=False))

    def test_refresh_endpoints_also_hide_lan_token(self):
        app = self._app(__import__("pcc.api_clients", fromlist=["x"]))
        st, payload = _call(app, "POST", "/api/hosts/local/clients/refresh",
                            {"clients": ["xray", "mihomo"]})
        self.assertEqual(st, 200, payload)
        self.assertNotIn(self.TOKEN, json.dumps(payload, ensure_ascii=False))
        self.assertEqual(payload["clients"]["mihomo"]["status"], "failed")
        self.assertNotIn("token", payload["clients"]["xray"]["lan"])

        st, payload = _call(app, "POST",
                            "/api/hosts/local/clients/xray/refresh", {})
        self.assertEqual(st, 200, payload)
        self.assertNotIn(self.TOKEN, json.dumps(payload, ensure_ascii=False))
        self.assertNotIn("token", payload["clients"]["xray"]["lan"])


if __name__ == "__main__":
    unittest.main()
