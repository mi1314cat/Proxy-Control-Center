"""终端可查「最近一次设置的管理员密码」（root-only 副本）—— 回归测试。

用户原话："我无法查看账户密码。就算改了密码，我也可以查看。我已经到终端了，
这里理论上是不需要保密的。"

设计（docs/28-terminal-password-recovery.md）：
1. ``<data_dir>/admin.recovery``（0600、属主 root）保存最近一次设置的密码；
   安装 / CLI reset-password / 终端菜单改密 / Web 改密都覆盖写。
2. 终端可查：``proxyctl admin password show``（仅 root）。
3. 可关闭：``admin.password_recovery`` 默认开，关掉即删除文件。
4. **绝不下发 HTTP**：遍历 ``/api/auth/*``、``/api/settings``、``/api/system/*``
   的响应体，断言不含明文。

本文件用真实 ``Router + App + 临时 DB``（不走 socket、不碰生产数据），
Linux-only 的真实进程用例在非 root 环境下跳过。
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MAIN_PY = os.path.join(ROOT, "server", "main.py")
PROXYCTL = os.path.join(ROOT, "proxyctl")
sys.path.insert(0, os.path.join(ROOT, "server"))

#: 测试口令（仓库里不许出现真实密码）
PW = "Test-Pass-123"
PW2 = "Test-Pass-456"

IS_ROOT = os.geteuid() == 0


def _json_body(resp) -> str:
    """把任何响应体转成可搜索的文本（bytes / dict / list / str 都盖住）。"""
    body = getattr(resp, "body", resp)
    if isinstance(body, bytes):
        return body.decode("utf-8", "replace")
    if isinstance(body, (dict, list)):
        return json.dumps(body, ensure_ascii=False, default=str)
    return str(body)


class Base(unittest.TestCase):
    """真实 Router + App + 临时 DB；CONFIG 目录整体重定向到 tmp。"""

    def setUp(self):
        from pcc.config import CONFIG
        from pcc.context import Ctx
        from pcc.db import Database
        from pcc.pty.manager import PtyManager
        from pcc.subscriptions import SubscriptionManager
        from pcc import actions, auth, hub, sub_content, web, api_auth, api_prefs, api_system

        self.web = web
        self.tmp = tempfile.mkdtemp(prefix="pcc-pwrec-")
        self._saved = {
            "role": CONFIG.role, "data_dir": CONFIG.data_dir,
            "etc_dir": CONFIG.etc_dir, "state_dir": CONFIG.state_dir,
            "install_root": CONFIG.install_root,
        }
        CONFIG.role = "server"
        CONFIG.data_dir = os.path.join(self.tmp, "data")
        CONFIG.etc_dir = os.path.join(self.tmp, "etc")
        CONFIG.state_dir = os.path.join(self.tmp, "state")
        CONFIG.install_root = os.path.join(self.tmp, "root")
        CONFIG.ensure_dirs()
        db = Database(CONFIG.db_path)
        db.init()
        self.db = db
        self.am = auth.AuthManager(db)
        ctx = Ctx(db=db, auth=self.am, hub=hub.Hub(db), reg=actions.init_registry(),
                  cfg=CONFIG,
                  pty=PtyManager(db=db, idle_seconds=60, max_seconds=120),
                  ws_routes=[], probes={},
                  content_provider=sub_content.content_for)
        ctx.subscriptions = SubscriptionManager(db, content_provider=sub_content.content_for)
        self.ctx = ctx
        router = web.Router()
        for mod in (api_auth, api_system, api_prefs):
            mod.register(router, ctx)
        self.router = router
        self.app = web.App(router, self.am, ws_routes=ctx.ws_routes)
        self._cookie = None
        self._csrf = None

    def tearDown(self):
        from pcc.config import CONFIG
        try:
            for sid in list(self.ctx.pty._sessions):
                try:
                    self.ctx.pty.close(sid)
                except Exception:  # noqa: BLE001
                    pass
        finally:
            for key, val in self._saved.items():
                setattr(CONFIG, key, val)
            shutil.rmtree(self.tmp, ignore_errors=True)

    # ------------------------------------------------------------------ helpers
    def recovery_path(self) -> str:
        from pcc import pwrecovery
        return pwrecovery.path()

    def read_recovery(self) -> dict:
        with open(self.recovery_path(), encoding="utf-8") as fh:
            return json.load(fh)

    def make_admin(self, username: str = "admin", password: str = PW) -> int:
        return self.am.create_user(username, password, role="admin", must_change=True)

    def request(self, method: str, path: str, body=None, cookie=None, csrf=None,
                ip: str = "198.51.100.9"):
        from pcc import util
        from pcc.web import Request, error_response
        req = Request()
        req.method = method
        req.path = path
        req.raw_path = path
        req.query = {}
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
        except util.ApiError as e:  # 路由层直接抛的业务错误也当作一种响应
            resp = error_response(e.status, e.code, e.message, e.detail)
        return resp

    def login(self, username: str = "admin", password: str = PW):
        """真实登录，拿 cookie + csrf（App 的响应头里有 Set-Cookie）。"""
        resp = self.request("POST", "/api/auth/login",
                            {"username": username, "password": password})
        body = resp.body if isinstance(resp.body, dict) else json.loads(resp.body)
        self.assertEqual(resp.status, 200, body)
        cookie = ""
        for k, v in resp.headers:
            if k.lower() == "set-cookie" and v.startswith("pcc_session_v2="):
                cookie = v.split(";")[0].split("=", 1)[1]
        self.assertTrue(cookie, "登录响应必须带会话 Cookie")
        self._cookie, self._csrf = cookie, body["csrf"]
        return self._cookie, self._csrf


# --------------------------------------------------------------------------- ① 写入
class TestRecoveryWrittenOnEveryPasswordSet(Base):
    """安装 / CLI / 终端 / Web 设置新密码后：文件在、内容对、0600、属主 root。"""

    def test_web_change_overwrites_with_source_web(self):
        uid = self.make_admin()
        cookie, csrf = self.login()
        resp = self.request("POST", "/api/me/password",
                            {"current": PW, "new": PW2}, cookie=cookie, csrf=csrf)
        self.assertEqual(resp.status, 200, _json_body(resp))
        data = self.read_recovery()
        self.assertEqual(data["password"], PW2, "Web 改密后副本必须跟到最新")
        self.assertEqual(data["source"], "web")
        self.assertEqual(os.stat(self.recovery_path()).st_mode & 0o777, 0o600)
        # 旧密码确实失效（副本里的就是真正生效的那一个）
        st = self.request("POST", "/api/auth/login",
                          {"username": "admin", "password": PW})
        self.assertEqual(st.status, 401)

    def test_terminal_source_is_recorded(self):
        uid = self.make_admin()
        self.am.set_password(uid, PW2, source="terminal")
        data = self.read_recovery()
        self.assertEqual(data["source"], "terminal")
        self.assertEqual(data["password"], PW2)

    def test_non_admin_password_change_does_not_clobber_admin_copy(self):
        self.make_admin()
        from pcc import pwrecovery
        pwrecovery.record(self.db, "admin", PW, "cli")
        viewer = self.am.create_user("viewer", PW, role="viewer")
        self.am.set_password(viewer, PW2, source="web")
        data = self.read_recovery()
        self.assertEqual(data["username"], "admin")
        self.assertEqual(data["password"], PW, "非管理员改密不能覆盖管理员副本")


# --------------------------------------------------------------------------- ① 写入（CLI 真实进程）
class TestRecoveryWrittenByCli(unittest.TestCase):
    """安装/重置由真实的 `server/main.py` 进程完成（父进程不先占 DB，避免锁冲突）。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-pwrec-cli-")
        self.data = os.path.join(self.tmp, "data")
        self.etc = os.path.join(self.tmp, "etc")
        self.state = os.path.join(self.tmp, "state")
        self.root = os.path.join(self.tmp, "root")
        for d in (self.data, self.etc, self.state, self.root):
            os.makedirs(d, exist_ok=True)
        self.path = os.path.join(self.data, "admin.recovery")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _run(self, *args: str) -> subprocess.CompletedProcess:
        env = {**os.environ, "PCC_ROLE": "server",
               "PCC_DATA_DIR": self.data, "PCC_ETC_DIR": self.etc,
               "PCC_STATE_DIR": self.state, "PCC_ROOT": self.root,
               "PCC_ALLOW_PUBLIC_API": "0", "NO_COLOR": "1"}
        return subprocess.run([sys.executable, MAIN_PY, *args], capture_output=True,
                              text=True, env=env, timeout=120, cwd=ROOT)

    def _read(self) -> dict:
        with open(self.path, encoding="utf-8") as fh:
            return json.load(fh)

    @unittest.skipUnless(IS_ROOT, "root-only：安装以 root 运行（属主断言需要）")
    def test_install_writes_file_with_source_install(self):
        p = self._run("init", "--admin-user", "admin", "--admin-pass", PW,
                      "--must-change")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertTrue(os.path.isfile(self.path), "安装初始化必须写 root-only 副本")
        data = self._read()
        self.assertEqual(data["username"], "admin")
        self.assertEqual(data["password"], PW)
        self.assertEqual(data["source"], "install")
        self.assertIsInstance(data["updated_at"], (int, float))
        st = os.stat(self.path)
        self.assertEqual(st.st_mode & 0o777, 0o600, "admin.recovery 必须 0600")
        self.assertEqual(st.st_uid, 0, "admin.recovery 属主必须是 root")
        self.assertFalse(os.path.exists(self.path + ".tmp"), "不留临时文件")

    @unittest.skipUnless(IS_ROOT, "root-only：admin reset-password 要求 euid==0")
    def test_cli_reset_overwrites_with_source_cli(self):
        self.assertEqual(self._run("init", "--admin-user", "admin",
                                   "--admin-pass", PW).returncode, 0)
        p = self._run("admin", "reset-password", "--admin-user", "admin",
                      "--admin-pass", PW2)
        self.assertEqual(p.returncode, 0, p.stderr)
        data = self._read()
        self.assertEqual(data["password"], PW2)
        self.assertEqual(data["source"], "cli")
        self.assertIn("终端可查", p.stdout)


# --------------------------------------------------------------------------- ② 非 root
class TestNonRootIsRefused(Base):
    """非 root 调 `proxyctl admin password show` → 拒绝，且在 build() 之前。"""

    def _ns(self, sub="show"):
        return argparse.Namespace(action="password", sub=sub, admin_user=None,
                                  admin_pass=None, source="cli")

    def test_show_refused_for_non_root_before_touching_db(self):
        import main
        err, out = io.StringIO(), io.StringIO()
        boom = AssertionError("非 root 时绝不允许 build()/读库")
        with mock.patch.object(main, "build", side_effect=boom):
            with mock.patch("os.geteuid", return_value=1001):
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    code = main.cmd_admin_password(self._ns("show"))
        self.assertEqual(code, 1)
        self.assertIn("must run as root", err.getvalue())
        self.assertNotIn(PW, out.getvalue() + err.getvalue())

    def test_every_password_subcommand_is_root_only(self):
        import main
        for sub in ("show", "forget", "enable", "status"):
            with mock.patch("os.geteuid", return_value=1001):
                with contextlib.redirect_stdout(io.StringIO()), \
                        contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(main.cmd_admin_password(self._ns(sub)), 1, sub)

    def test_shell_wrapper_requires_root_before_dispatch(self):
        with open(PROXYCTL, encoding="utf-8") as fh:
            tool = fh.read()
        start = tool.index("admin_cmd() {")
        end = tool.index("\n}\n", start)
        body = tool[start:end]
        self.assertIn("need_root", body, "admin_cmd 必须先检查 root")
        self.assertIn("password)", body, "password 子命令必须走同一个 root 检查")
        self.assertLess(body.index("need_root"), body.index("password)"))
        self.assertIn("admin password show", tool)


# --------------------------------------------------------------------------- ③ 关闭
class TestDisableDeletesFile(Base):
    """关掉 admin.password_recovery → 文件被删、show 报"未开启或已删除"。"""

    def _fake_ctx(self):
        return types.SimpleNamespace(db=self.db, auth=self.am)

    def _show(self, sub="show"):
        import main
        ns = argparse.Namespace(action="password", sub=sub,
                                admin_user=None, admin_pass=None, source="cli")
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(main, "build", return_value=self._fake_ctx()):
            with mock.patch("os.geteuid", return_value=0):
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    return main.cmd_admin_password(ns), out.getvalue(), err.getvalue()

    def test_forget_removes_file_and_reports_disabled(self):
        from pcc import pwrecovery
        uid = self.make_admin()
        self.am.set_password(uid, PW, source="web")
        self.assertTrue(os.path.isfile(self.recovery_path()))
        code, out, _ = self._show("forget")
        self.assertEqual(code, 0, out)
        self.assertFalse(os.path.isfile(self.recovery_path()), "关闭后必须删除文件")
        self.assertFalse(pwrecovery.enabled(self.db))
        code, out, _ = self._show("show")
        self.assertEqual(code, 1)
        self.assertIn("已关闭", out)
        self.assertNotIn(PW, out)

    def test_disabled_means_no_new_file_even_after_password_change(self):
        from pcc import pwrecovery
        uid = self.make_admin()
        pwrecovery.set_enabled(self.db, False)
        self.am.set_password(uid, PW2, source="web")
        self.assertFalse(os.path.isfile(self.recovery_path()),
                         "关掉之后写点不能再落盘")

    def test_enable_brings_it_back(self):
        from pcc import pwrecovery
        uid = self.make_admin()
        pwrecovery.set_enabled(self.db, False)
        code, out, _ = self._show("enable")
        self.assertEqual(code, 0, out)
        self.assertTrue(pwrecovery.enabled(self.db))
        self.am.set_password(uid, PW2, source="web")
        self.assertEqual(self.read_recovery()["password"], PW2)


# --------------------------------------------------------------------------- ④ HTTP
class TestNoHttpLeak(Base):
    """遍历 /api/auth/*、/api/settings、/api/system/* 的响应，断言无密码明文。

    这是"绝不下发到 Web/API/MCP"的可执行约束：只要哪个接口把
    ``admin.recovery`` 的内容（或它的路径）带出去，这里就会红。
    """

    PREFIXES = ("/api/auth", "/api/system", "/api/me", "/api/prefs", "/api/site",
                "/api/health", "/api/bootstrap", "/api/settings")

    def _routes(self):
        for r in self.router.routes:
            if r.pattern.startswith(self.PREFIXES):
                yield r

    def _ensure_login(self):
        if not self._cookie:
            self.login()
        return self._cookie, self._csrf

    def _assert_clean(self, label: str, text: str):
        for needle in (PW, PW2):
            self.assertNotIn(needle, text, f"{label} 的响应里出现明文密码")
        self.assertNotIn("admin.recovery", text, f"{label} 的响应里出现凭据文件路径")
        # 恢复副本的字段组合不允许以任何形式出现
        self.assertNotRegex(text, r'"password"\s*:\s*"[^"]{6,}"',
                            f"{label} 的响应里出现 password 明文值")

    def test_all_auth_and_system_responses_are_clean(self):
        from pcc import pwrecovery
        self.make_admin()
        cookie, csrf = self.login()
        # 先用 Web 改密，让副本里存的是"最近一次"的 PW2 —— 断言不能空转
        resp = self.request("POST", "/api/me/password",
                            {"current": PW, "new": PW2}, cookie=cookie, csrf=csrf)
        self.assertEqual(resp.status, 200, _json_body(resp))
        self.assertEqual(self.read_recovery()["password"], PW2)
        cookie, csrf = self.login(password=PW2)

        checked = 0
        for route in self._routes():
            path = re.sub(r"\{[^}]+\}", "1", route.pattern)
            cookie, csrf = self._ensure_login()
            body = {} if route.method != "GET" else None
            resp = self.request(route.method, path, body, cookie=cookie, csrf=csrf)
            text = _json_body(resp)
            self._assert_clean(f"{route.method} {path}", text)
            if route.method == "POST" and resp.status == 401:
                # logout / kick-all 会吊销会话：重新登录后重试一次
                self.login(password=PW2)
                cookie, csrf = self._cookie, self._csrf
                resp = self.request(route.method, path, body, cookie=cookie, csrf=csrf)
                self._assert_clean(f"{route.method} {path} (retry)", _json_body(resp))
            checked += 1
        self.assertGreaterEqual(checked, 10, f"只遍历到 {checked} 个路由，覆盖不足")

        # 明确点名用户要求的三类路径（/api/settings 本身不存在 → 404 也必须干净）
        for method, path, payload in (
            ("GET", "/api/settings", None),
            ("GET", "/api/auth/sessions", None),
            ("POST", "/api/auth/login", {"username": "admin", "password": "wrong"}),
            ("GET", "/api/system", None),
            ("GET", "/api/system/settings", None),
        ):
            cookie, csrf = self._ensure_login()
            resp = self.request(method, path, payload, cookie=cookie, csrf=csrf)
            self._assert_clean(f"{method} {path}", _json_body(resp))

    def test_anonymous_responses_are_clean_too(self):
        uid = self.make_admin()
        self.am.set_password(uid, PW2, source="web")
        for path in ("/api/health", "/api/bootstrap", "/api/settings",
                     "/api/auth/unknown", "/api/system"):
            resp = self.request("GET", path)
            self._assert_clean("anonymous " + path, _json_body(resp))


# --------------------------------------------------------------------------- ⑤ 菜单
class TestTerminalMenuShowsPassword(unittest.TestCase):
    """终端菜单函数直跑（喂输入）：[2] 看到密码行，[5] 关闭并删除。

    独立临时树 + 自己起的 DB 进程：父测试进程不持有同一个 sqlite 连接，
    否则 WAL 锁会让子进程的 build() 一直重试。
    """

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-pwrec-menu-")
        self.data = os.path.join(self.tmp, "data")
        self.etc = os.path.join(self.tmp, "etc")
        self.state = os.path.join(self.tmp, "state")
        self.root = os.path.join(self.tmp, "root")
        for d in (self.data, self.etc, self.state, self.root):
            os.makedirs(d, exist_ok=True)
        self.recovery = os.path.join(self.data, "admin.recovery")
        # 与 pwrecovery.record() 落盘完全同形：0600 JSON 一行
        with open(self.recovery, "w", encoding="utf-8") as fh:
            json.dump({"username": "admin", "password": PW2,
                       "source": "terminal", "updated_at": 1765000000.0}, fh)
        os.chmod(self.recovery, 0o600)
        self.envfile = os.path.join(self.etc, "server.env")
        with open(self.envfile, "w", encoding="utf-8") as fh:
            fh.write("PCC_ROLE=server\n")
            fh.write(f"PCC_DATA_DIR={self.data}\n")
            fh.write(f"PCC_ETC_DIR={self.etc}\n")
            fh.write(f"PCC_STATE_DIR={self.state}\n")
            fh.write(f"PCC_ROOT={self.root}\n")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _run_menu(self, keys: str) -> str:
        script = """
set +e
source %(tool)s
# role_paths 在测试里指向临时树（生产是 /opt + /var/lib）
role_paths() {
  ROLE="${1:-server}"
  ROOT="%(root)s"; ETC="%(etc)s"; DATA="%(data)s"
  UNIT="pcc-server.service"; ENVFILE="%(envfile)s"
  LABEL="测试"; DEFAULT_PORT=8788
}
menu_admin server
""" % {"tool": PROXYCTL, "root": ROOT, "etc": self.etc,
           "data": self.data, "envfile": self.envfile}
        p = subprocess.run(["bash", "-c", script], input=keys, capture_output=True,
                           text=True, timeout=120, cwd=ROOT,
                           env={**os.environ, "NO_COLOR": "1"})
        return p.stdout + p.stderr

    @unittest.skipUnless(IS_ROOT, "root-only：菜单里的 password show 要求 euid==0")
    def test_menu_item_two_prints_username_password_source_and_time(self):
        # 直接进 menu_admin：2 = 查看，回车 = pause_return，0 = 退出
        out = self._run_menu("2\n\n0\n")
        self.assertIn(PW2, out, "终端菜单 [2] 必须显示密码")
        self.assertIn("用户名", out)
        self.assertIn("最近设置", out)
        self.assertIn("来源", out)
        self.assertIn("终端菜单", out)
        self.assertIn("仅 root 可见，Web 端永不显示", out)
        self.assertIn("600", out)

    @unittest.skipUnless(IS_ROOT, "root-only")
    def test_menu_item_five_deletes_and_then_show_is_empty(self):
        out = self._run_menu("5\n\n2\n\n0\n")
        self.assertIn("已关闭管理员密码恢复", out)
        self.assertFalse(os.path.isfile(self.recovery), "菜单 [5] 必须删掉文件")
        self.assertNotIn(PW2, out, "删除后 [2] 不能再打印密码")
        self.assertIn("已关闭", out)


if __name__ == "__main__":
    unittest.main()
