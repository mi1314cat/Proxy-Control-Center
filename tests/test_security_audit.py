"""安全审计回归测试（docs/24-security-audit.md 的 1:1 证据）。

覆盖本轮修复的六组问题：
  A. 首次部署 `/api/setup` 的并发竞争（旧实现 count→insert，4 个并发全成功）
  B. 匿名 `/api/bootstrap` 的信息泄露（版本/角色/能力/内核清单）
  C. 非管理员用户的越权（RBAC：订阅签发、主机写、动作派发、面板凭据…）
  D. 网页终端的部署角色边界（client 实例能开 server 专属菜单）
  E. 终端/会话生命周期（登出后 root PTY 仍在跑；别人的未完成动作可被 dismiss）
  F. 登录限速（单 IP 锁自己，而不是把管理员锁死）+ SSH 字段注入面

所有用例都用**真实 Router + App + 真实临时 DB**，不走 socket、不碰生产数据。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

PW = "Audit-Pass-2026!x"


def _env(name: str, value: str) -> str:
    old = os.environ.get(name)
    os.environ[name] = value
    return old


def _restore_env(name: str, old) -> None:
    if old is None:
        os.environ.pop(name, None)
    else:
        os.environ[name] = old


def _menu_manifest(tmp: str, script: str, role: str,
                   action_id: str = "panel.open", project_id: str = "demo") -> str:
    """在临时目录里造一份最小 manifest，pty 动作指向给定的演示脚本。"""
    mdir = os.path.join(tmp, "manifests")
    os.makedirs(os.path.join(mdir, "projects"), exist_ok=True)
    man = {
        "manifest_version": 1,
        "project": {
            "id": project_id, "kind": "kernel", "name": project_id,
            "repository": "https://example.invalid/demo", "summary": "audit",
            "roles": {"server": {"supported": True, "install_dir": tmp,
                                 "config_path": tmp, "service_name": "",
                                 "protocols": ["demo"]},
                      "client": {"supported": True, "install_dir": tmp,
                                 "config_path": tmp, "service_name": "",
                                 "protocols": ["demo"]}},
            "capabilities": {}, "version_detection": {},
            "protocols": {"server": ["demo"], "client": ["demo"]},
        },
        "actions": [{
            "id": action_id, "title": "demo", "role": role, "group": "nodes",
            "risk": "low", "confidence": "verified", "params": {},
            "exec": {"kind": "pty", "path": script, "args": [], "steps": [],
                     "env": {}, "initial_wait": 0.1},
        }],
    }
    with open(os.path.join(mdir, "projects", f"{project_id}.json"), "w",
              encoding="utf-8") as fh:
        json.dump(man, fh)
    return mdir


class AuditBase(unittest.TestCase):
    role = "server"

    def setUp(self):
        from pcc.config import CONFIG
        from pcc.context import Ctx
        from pcc.db import Database
        from pcc import auth, actions, api_auth, api_client, api_clients, api_configs
        from pcc import api_deploy, api_hosts, api_kernel_upgrade, api_panels, api_prefs
        from pcc import api_pty, api_pull, api_share_live, api_sub, api_sub_admin
        from pcc import api_system, api_tasks, hub, inventory, sub_content, web
        from pcc.pty.manager import PtyManager
        from pcc.subscriptions import SubscriptionManager

        self.tmp = tempfile.mkdtemp(prefix="pcc-sec-audit-")
        self._saved = {
            "role": CONFIG.role, "data_dir": CONFIG.data_dir,
            "etc_dir": CONFIG.etc_dir, "state_dir": CONFIG.state_dir,
            "session_idle_ttl": CONFIG.session_idle_ttl,
        }
        self._env_manifests = _env("PCC_MANIFESTS", self.manifests_dir())
        CONFIG.role = self.role
        CONFIG.data_dir = os.path.join(self.tmp, "data")
        CONFIG.etc_dir = os.path.join(self.tmp, "etc")
        CONFIG.state_dir = os.path.join(self.tmp, "state")
        CONFIG.ensure_dirs()
        db = Database(CONFIG.db_path)
        db.init()
        am = auth.AuthManager(db)
        hb = hub.Hub(db)
        reg = actions.init_registry()
        ctx = Ctx(db=db, auth=am, hub=hb, reg=reg, cfg=CONFIG,
                  pty=PtyManager(db=db, idle_seconds=60, max_seconds=120),
                  ws_routes=[], probes={},
                  content_provider=sub_content.content_for)
        ctx.subscriptions = SubscriptionManager(db, content_provider=sub_content.content_for)
        router = web.Router()
        for mod in (api_auth, api_hosts, api_tasks, api_system, api_pull,
                    api_clients, api_pty, inventory, api_sub, api_sub_admin,
                    api_deploy, api_client, api_panels, api_prefs, api_share_live,
                    api_configs, api_kernel_upgrade):
            mod.register(router, ctx)
        try:
            from pcc import selfhost
            selfhost.ensure(ctx)
        except Exception:      # noqa: BLE001 - 某些角色无本机行也不影响用例
            pass
        self.ctx, self.db = ctx, db
        self.app = web.App(router, am, ws_routes=ctx.ws_routes)

    def tearDown(self):
        from pcc.config import CONFIG
        try:
            for sid in list(self.ctx.pty._sessions):
                try:
                    self.ctx.pty.close(sid)
                except Exception:      # noqa: BLE001
                    pass
        finally:
            for key, val in self._saved.items():
                setattr(CONFIG, key, val)
            _restore_env("PCC_MANIFESTS", self._env_manifests)
            shutil.rmtree(self.tmp, ignore_errors=True)

    # ------------------------------------------------------------------ helpers
    def manifests_dir(self) -> str:
        return os.path.join(ROOT, "manifests")

    def request(self, method, path, body=None, cookie=None, csrf=None,
                ip="203.0.113.7", query=None):
        from pcc import util
        from pcc.web import Request, error_response
        req = Request()
        req.method = method
        req.path = path
        req.raw_path = path
        req.query = {k: [v] for k, v in (query or {}).items()}
        req.headers = {}
        req.client_ip = ip
        req.body = b""
        if body is not None:
            req.body = json.dumps(body).encode()
            req.headers["content-type"] = "application/json"
        if cookie:
            req.headers["cookie"] = f"pcc_session={cookie}"
            req.cookies["pcc_session"] = cookie
        if csrf:
            req.headers["x-csrf-token"] = csrf
        try:
            resp = self.app.handle(req)
        except util.ApiError as e:
            resp = error_response(e.status, e.code, e.message, e.detail)
        payload = resp.body
        if isinstance(payload, list):
            pass
        elif isinstance(payload, bytes):
            try:
                payload = json.loads(payload.decode())
            except Exception:          # noqa: BLE001
                payload = payload[:400]
        return resp.status, payload

    def make_user(self, username="admin", role="admin", must_change=False) -> None:
        self.ctx.auth.create_user(username, PW, role=role, must_change=must_change)

    def login(self, username="admin", ip="203.0.113.7"):
        # 每个用例独立的 IP，避免限速状态互相污染
        st, out = self.request("POST", "/api/auth/login",
                               {"username": username, "password": PW}, ip=ip)
        self.assertEqual(st, 200, out)
        return out, out["csrf"]

    def login_raw(self, username, password, ip):
        return self.request("POST", "/api/auth/login",
                            {"username": username, "password": password}, ip=ip)

    def cookie_of(self, username="admin", ip="203.0.113.7"):
        """走真实登录拿 cookie（request() 不返回响应头，这里从会话表反推不现实，
        所以直接用一个独立的本地登录实现取 Set-Cookie）。"""
        from pcc.web import Request, error_response
        req = Request()
        req.method = "POST"
        req.path = "/api/auth/login"
        req.raw_path = "/api/auth/login"
        req.query = {}
        req.headers = {"content-type": "application/json"}
        req.client_ip = ip
        req.body = json.dumps({"username": username, "password": PW}).encode()
        try:
            resp = self.app.handle(req)
        except Exception as e:  # noqa: BLE001
            raise AssertionError(f"login failed: {e}")
        cookie = ""
        for k, v in resp.headers:
            if k.lower() == "set-cookie":
                cookie = v.split(";")[0].split("=", 1)[1]
        body = resp.body
        csrf = body["csrf"] if isinstance(body, dict) else json.loads(body)["csrf"]
        self.assertTrue(cookie and csrf)
        return cookie, csrf


# --------------------------------------------------------------------------- A
class SetupRaceTest(AuditBase):
    """首次部署窗口：并发 setup 只能有一个成功（否则=账号接管）。"""

    def test_concurrent_setup_only_one_wins(self):
        results = []
        lock = threading.Lock()

        def attempt(name):
            st, out = self.request("POST", "/api/setup",
                                   {"username": name, "password": PW})
            with lock:
                results.append((name, st))

        threads = [threading.Thread(target=attempt, args=(f"u{i}",)) for i in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        ok = [n for n, st in results if st == 200]
        self.assertEqual(len(ok), 1, f"并发 setup 成功数必须恰好 1，实际 {results}")
        users = [dict(r) for r in self.db.q("SELECT username, role FROM users")]
        self.assertEqual(len(users), 1, f"只应有一个管理员，实际 {users}")
        self.assertEqual(users[0]["username"], ok[0])

    def test_setup_rejected_once_admin_exists(self):
        self.make_user()
        st, out = self.request("POST", "/api/setup",
                               {"username": "evil", "password": PW})
        self.assertEqual(st, 403)
        self.assertEqual(out["error"]["code"], "already_setup")


# --------------------------------------------------------------------------- B
class BootstrapInfoLeakTest(AuditBase):
    def test_bootstrap_is_minimal_for_anonymous(self):
        self.make_user()
        st, out = self.request("GET", "/api/bootstrap")
        self.assertEqual(st, 200)
        self.assertFalse(out["needs_setup"])
        # 未认证不应拿到角色 / 能力 / 项目清单 / manifest 错误
        for leaked in ("role", "capabilities", "projects", "manifest_errors"):
            self.assertNotIn(leaked, out, f"/api/bootstrap 匿名泄露了 {leaked}")
        self.assertIn("version", out)      # 登录页要显示版本，保留


# --------------------------------------------------------------------------- C
class ViewerRbacTest(AuditBase):
    """role != admin 的登录用户：所有"管理/破坏性"接口必须 403。"""

    def setUp(self):
        super().setUp()
        self.make_user("admin", "admin")
        self.make_user("viewer", "viewer")
        self.vcookie, self.vcsrf = self.cookie_of("viewer", ip="198.51.100.11")

    def test_viewer_cannot_write(self):
        cases = [
            ("POST", "/api/actions", {"host_id": "local", "project_id": "xray",
                                      "action_id": "node.delete",
                                      "confirm": "node.delete"}),
            ("POST", "/api/subscriptions", {"kernels": ["xray"]}),
            ("POST", "/api/hosts", {"name": "viewer-host"}),
            ("POST", "/api/pull-keys", {"kernels": ["xray"]}),
            ("GET", "/api/panels", None),
            ("GET", "/api/shares/live", None),
            ("GET", "/api/backups", None),
            ("GET", "/api/oplog/export", None),
            ("POST", "/api/tasks/nope/cancel", {}),
            ("POST", "/api/kernels/xray/service", {"op": "start"}),
            ("POST", "/api/pty/sessions", {"host_id": "local", "project_id": "xray",
                                          "action_id": "node.delete"}),
        ]
        for method, path, body in cases:
            st, out = self.request(method, path, body, cookie=self.vcookie,
                                   csrf=self.vcsrf, ip="198.51.100.11")
            self.assertIn(st, (401, 403), f"{method} {path} 对非管理员应拒绝，实际 {st} {out}")
        # 只读自身信息仍然可用（不能把普通用户一起锁死）
        st, _ = self.request("GET", "/api/me", cookie=self.vcookie, ip="198.51.100.11")
        self.assertEqual(st, 200)

    def test_missing_csrf_still_blocked_for_admin(self):
        self.acookie, self.acsrf = self.cookie_of("admin", ip="203.0.113.7")
        st, out = self.request("POST", "/api/actions",
                               {"host_id": "local", "project_id": "xray",
                                "action_id": "node.delete"}, cookie=self.acookie)
        self.assertEqual(st, 403)
        self.assertEqual(out["error"]["code"], "csrf")


# --------------------------------------------------------------------------- D
class PtyRoleBoundaryTest(AuditBase):
    role = "client"

    def manifests_dir(self) -> str:
        script = os.path.join(self.tmp, "demo-menu.sh")
        with open(script, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/bash\necho demo\nread -r x\nexit 0\n")
        os.chmod(script, 0o755)
        return _menu_manifest(self.tmp, script, role="server")

    def test_client_deployment_cannot_open_server_terminal(self):
        self.make_user()
        cookie, csrf = self.cookie_of()
        st, out = self.request("POST", "/api/pty/sessions",
                               {"host_id": "local", "project_id": "demo",
                                "action_id": "panel.open"},
                               cookie=cookie, csrf=csrf)
        self.assertEqual(st, 403, f"client 实例打开 server 角色终端应 403，实际 {st} {out}")
        self.assertEqual(out["error"]["code"], "role_mismatch")
        self.assertEqual(self.ctx.pty.list_for("admin"), [])

    def test_kernel_service_respects_deployment_role(self):
        self.make_user()
        cookie, csrf = self.cookie_of()
        st, out = self.request("POST", "/api/kernels/demo/service",
                               {"op": "start", "role": "server"},
                               cookie=cookie, csrf=csrf)
        self.assertEqual(st, 403, f"client 实例启停 server 单元应 403，实际 {st} {out}")
        self.assertEqual(out["error"]["code"], "role_denied")


class PtyRoleBoundaryServerTest(AuditBase):
    role = "server"

    def manifests_dir(self) -> str:
        script = os.path.join(self.tmp, "demo-menu.sh")
        with open(script, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/bash\necho demo\nread -r x\nexit 0\n")
        os.chmod(script, 0o755)
        mdir = _menu_manifest(self.tmp, script, role="server", project_id="demo")
        return _menu_manifest(self.tmp, script, role="client", project_id="democ")

    def test_server_deployment_cannot_open_client_terminal(self):
        self.make_user()
        cookie, csrf = self.cookie_of()
        st, out = self.request("POST", "/api/pty/sessions",
                               {"host_id": "local", "project_id": "democ",
                                "action_id": "panel.open"},
                               cookie=cookie, csrf=csrf)
        self.assertEqual(st, 403, f"server 实例打开 client 角色终端应 403，实际 {st} {out}")
        self.assertEqual(out["error"]["code"], "role_mismatch")

    def test_same_role_terminal_still_works(self):
        self.make_user()
        cookie, csrf = self.cookie_of()
        st, out = self.request("POST", "/api/pty/sessions",
                               {"host_id": "local", "project_id": "demo",
                                "action_id": "panel.open"},
                               cookie=cookie, csrf=csrf)
        self.assertEqual(st, 200, f"同角色终端不应被角色闸门拦住: {st} {out}")


# --------------------------------------------------------------------------- E
class TerminalLifecycleTest(AuditBase):
    role = "server"

    def manifests_dir(self) -> str:
        script = os.path.join(self.tmp, "demo-menu.sh")
        with open(script, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/bash\necho demo\nread -r x\nexit 0\n")
        os.chmod(script, 0o755)
        return _menu_manifest(self.tmp, script, role="server")

    def _open(self, cookie, csrf):
        st, out = self.request("POST", "/api/pty/sessions",
                               {"host_id": "local", "project_id": "demo",
                                "action_id": "panel.open"},
                               cookie=cookie, csrf=csrf)
        self.assertEqual(st, 200, out)
        return out["session_id"]

    def test_logout_kills_running_terminal(self):
        self.make_user()
        cookie, csrf = self.cookie_of()
        sid = self._open(cookie, csrf)
        self.assertTrue(self.ctx.pty.get(sid)["session"].exit_code is None)
        st, _ = self.request("POST", "/api/auth/logout", {}, cookie=cookie, csrf=csrf)
        self.assertEqual(st, 200)
        from pcc.pty.manager import PtyNotFound
        with self.assertRaises(PtyNotFound):
            self.ctx.pty.get(sid)
        # 终端的「已结束」记录仍然在（审计/重连提示用）
        self.assertEqual(self.ctx.pty.reconnect_hint(sid)["state"], "gone")

    def test_kick_all_kills_running_terminal(self):
        self.make_user()
        cookie, csrf = self.cookie_of()
        sid = self._open(cookie, csrf)
        st, _ = self.request("POST", "/api/me/kick-all", {}, cookie=cookie, csrf=csrf)
        self.assertEqual(st, 200)
        self.assertEqual(self.ctx.pty.list_for("admin"), [])

    def test_other_user_cannot_dismiss_my_run(self):
        self.make_user("admin", "admin")
        self.make_user("other", "admin")
        cookie, csrf = self.cookie_of("admin", ip="203.0.113.7")
        ocookie, ocsrf = self.cookie_of("other", ip="203.0.113.8")
        sid = self._open(cookie, csrf)
        from pcc import actionruns
        rid = actionruns.start(self.ctx, host_id="local", project_id="demo",
                               action_id="panel.open", role="server",
                               title="demo", session_id=sid, actor="admin")
        st, out = self.request("DELETE", f"/api/actions/unfinished/{rid}", None,
                               cookie=ocookie, csrf=ocsrf, ip="203.0.113.8")
        self.assertEqual(st, 404, f"别人的未完成动作不能被 dismiss，实际 {st} {out}")
        row = self.db.q1("SELECT state FROM action_runs WHERE id=?", (rid,))
        self.assertNotEqual(row["state"], "done")
        # 本人仍然可以清理
        st, _ = self.request("DELETE", f"/api/actions/unfinished/{rid}", None,
                             cookie=cookie, csrf=csrf)
        self.assertEqual(st, 200)


# --------------------------------------------------------------------------- F
class LoginThrottleTest(AuditBase):
    """登录限速：**单个 IP 先锁自己，管理员账号不被陌生 IP 锁死**。

    这是「限速被反向利用」这条高风险的回归门禁（docs/24 §B）：攻击者对着
    ``admin`` 连错若干次，如果先触发的是**账号**锁，真管理员就被一个陌生 IP
    关在门外 15 分钟。所以 IP 阈值必须**低于**账号阈值。

    历史：sec-audit 分支原本是进程内 LoginThrottle（阈值 6），合并进主线后
    改为 DB 版（``login_failures`` 表 + ``PCC_LOGIN_IP_*``）。这里**从 CONFIG
    取阈值**而不是硬编码 6，原因有二：
      1. 阈值是运维可配的（env），硬编码会让改过配置的环境误红；
      2. 硬编码 6 无法阻止「把 PCC_LOGIN_IP_MAX_FAILURES 改回 10」这种
         静默退化 —— 断言 IP<账号 才是真正的不变量。
    """

    def test_ip_lock_protects_admin_account(self):
        from pcc.config import CONFIG
        ip_max = int(CONFIG.login_ip_max_failures)
        acc_max = int(CONFIG.login_max_failures)
        # 不变量：IP 阈值必须低于账号阈值，否则单 IP 能在账号锁之前先把账号锁死。
        self.assertLess(
            ip_max, acc_max,
            "PCC_LOGIN_IP_MAX_FAILURES 必须 < PCC_LOGIN_MAX_FAILURES，"
            "否则陌生 IP 能把管理员账号锁死（docs/24 §B）")
        self.make_user()
        ip = "192.0.2.9"
        for _ in range(ip_max):
            st, _ = self.login_raw("admin", "wrong-password", ip=ip)
            self.assertEqual(st, 401)
        # 账号本身没被锁：失败次数还没到账号阈值，locked_until 为空。
        row = self.db.q1(
            "SELECT fail_count, locked_until FROM users WHERE username='admin'")
        self.assertFalse(row["locked_until"],
                         "账号不应被单个 IP 的失败锁死，锁应该落在 IP 上")
        self.assertLess(int(row["fail_count"] or 0), acc_max)
        # 同一个 IP 即使拿正确密码也被限速（锁的是来源地址）
        st, out = self.login_raw("admin", PW, ip=ip)
        self.assertEqual(st, 429, f"该 IP 应被限速，实际 {st} {out}")
        self.assertEqual(out["error"]["code"], "ip_locked")
        # 管理员换一个 IP 仍然能登录（账号没有被锁死）
        st, out = self.login_raw("admin", PW, ip="198.51.100.77")
        self.assertEqual(st, 200, f"管理员账号不应被陌生 IP 锁死: {st} {out}")
        # 审计里能看到「IP 被锁」这一事件
        n = self.db.scalar(
            "SELECT COUNT(*) FROM audit WHERE action='auth.login.ip_locked'", (), 0)
        self.assertGreaterEqual(int(n or 0), 1)
        # 锁状态落在 DB（login_failures）而不是进程内存：重启不清零。
        row = self.db.q1("SELECT locked_until, fails FROM login_failures WHERE ip=?", (ip,))
        self.assertIsNotNone(row, "IP 锁必须写进 login_failures 表（DB 版限速）")
        self.assertGreater(float(row["locked_until"] or 0), 0)


class SshFieldInjectionTest(AuditBase):
    def test_api_rejects_option_like_ssh_user(self):
        self.make_user()
        cookie, csrf = self.cookie_of()
        for bad in ("-oProxyCommand=bash -c id", "root@10.0.0.1", "a b"):
            st, out = self.request("POST", "/api/hosts",
                                   {"name": "h-x", "kind": "remote",
                                    "address": "10.0.0.1", "transport": "ssh",
                                    "ssh_user": bad},
                                   cookie=cookie, csrf=csrf)
            self.assertEqual(st, 400, f"ssh_user={bad!r} 应被拒绝，实际 {st} {out}")

    def test_transport_refuses_legacy_bad_row(self):
        from pcc import transport
        from pcc.exec.base import ExecError
        bad = {"id": "h1", "name": "h1", "address": "10.9.9.9", "kind": "remote",
               "transport": "ssh", "ssh_port": 22,
               "ssh_user": "-oProxyCommand=bash -c id"}
        with self.assertRaises(ExecError):
            transport.host_to_target(bad)
        bad2 = dict(bad, ssh_user="root", address="-oProxyCommand=x")
        with self.assertRaises(ExecError):
            transport.host_to_target(bad2)


if __name__ == "__main__":
    unittest.main()
