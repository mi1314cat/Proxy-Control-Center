"""`GET/POST /api/argo/login` —— Cloudflare 网页授权状态与启动。

用临时 argo 安装树里的假 kctl（bash 包装 python，只回单行 JSON 信封）：
  * 状态映射：none / waiting / done / failed / expired；
  * `NO_LOGIN(rc=4)` 不是 HTTP 错误 → state=none；
  * kctl 缺失 → 200 `{available:false,reason}`；
  * 能力不支持 / LOCK_BUSY → 409；其余失败 → 502；
  * 响应只挑白名单字段，绝不带证书正文 / apiToken / 私钥；
  * 写请求 admin + CSRF；审计只记操作者/结果，不记登录 URL。
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import types
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc import api_argo  # noqa: E402
from pcc.db import Database  # noqa: E402
from pcc.util import ApiError  # noqa: E402
from pcc.web import App, Request, Router  # noqa: E402

FAKE_KCTL = r'''#!/usr/bin/env bash
set -uo pipefail
exec python3 - "$@" <<'PY'
import json, os, sys
argv = sys.argv[1:]
log = os.environ.get("FAKE_ARGV_LOG", "")
if log:
    with open(log, "a", encoding="utf-8") as fh:
        fh.write(" ".join(argv) + "\n")
args = [a for a in argv if a != "--json"]
cert = os.environ.get("FAKE_CERT_PATH", "/nonexistent/cert.pem")

def emit(doc, rc=0):
    print(json.dumps(doc, ensure_ascii=False))
    sys.exit(rc)

def ok(data, message="OK", code="OK"):
    emit({"ok": True, "code": code, "message": message, "data": data,
          "meta": {"schema": 1, "project": "argo"}}, 0)

def err(code, message, data=None, rc=1):
    emit({"ok": False, "code": code, "message": message, "data": data or {},
          "meta": {"schema": 1, "project": "argo"}}, rc)

cmd = args[0] if args else ""
sub = args[1] if len(args) > 1 else ""
if cmd == "capabilities":
    if os.environ.get("FAKE_CAP_FAIL") == "1":
        sys.stderr.write("fake kctl: caps boom\n")
        sys.exit(1)
    supported = os.environ.get("FAKE_CAP_LOGIN", "1") == "1"
    reason = os.environ.get("FAKE_CAP_LOGIN_REASON", "")
    timeout = int(os.environ.get("FAKE_CAP_LOGIN_TIMEOUT", "300") or "300")
    state = os.environ.get("FAKE_CAP_LOGIN_STATE", "none")
    login_cmd = {"supported": supported, "since": 3, "default_timeout": timeout,
                 "cert": cert, "state_file": "/var/lib/argo/login.json",
                 "logged_in": False, "state": state, "nonblocking": True,
                 "requires": ["cloudflared"]}
    if not supported:
        login_cmd["reason"] = reason or "cloudflared 未安装（跑 install.sh）"
    ok({"supervisor": "systemd",
        "commands": {"tunnel.login": login_cmd,
                     "tunnel.create": {"supported": True,
                                       "account": "acct-1",
                                       "zone": "example.com"}}})

if cmd == "tunnel" and sub == "login":
    if "--status" in args:
        mode = os.environ.get("FAKE_LOGIN_STATUS", "none")
        if mode == "none":
            err("NO_LOGIN", "还没有 login 记录",
                {"state": "none", "url": None, "cert": cert, "account": None,
                 "zone": None, "reason": None, "message": "还没有 login 记录",
                 "expires_in": 0, "timeout_s": 0, "validated": False}, 4)
        if mode == "waiting":
            ok({"state": "waiting",
                "url": "https://dash.cloudflare.com/argotunnel?token=login-url-one-time",
                "cert": cert, "account": None, "zone": None, "reason": None,
                "message": "等待浏览器授权", "expires_in": 287, "timeout_s": 300,
                "validated": False, "cert_content": "BEGIN-CERT-SECRET",
                "apiToken": "api-token-SECRET",
                "private_key": "PRIVATE-KEY-SECRET"}, "等待浏览器授权")
        if mode == "done":
            ok({"state": "done",
                "url": "https://dash.cloudflare.com/argotunnel?token=stale-token-SECRET",
                "cert": cert, "account": "acct-1", "zone": "example.com",
                "reason": "", "message": "Cloudflare 网页授权完成",
                "expires_in": 0, "timeout_s": 300, "validated": True,
                "cert_content": "BEGIN-CERT-SECRET",
                "apiToken": "api-token-SECRET"}, "Cloudflare 已授权")
        if mode == "expired":
            err("LOGIN_TIMEOUT", "授权超时：未完成浏览器登录，未写入 cert.pem",
                {"state": "expired",
                 "url": "https://dash.cloudflare.com/argotunnel?token=stale-token-SECRET",
                 "cert": cert, "account": None, "zone": None,
                 "reason": "LOGIN_TIMEOUT", "message": "授权超时",
                 "expires_in": 0, "timeout_s": 300, "validated": False}, 6)
        if mode == "failed":
            err("LOGIN_FAILED", "cloudflared tunnel login 退出码 1",
                {"state": "failed", "url": None, "cert": cert, "account": None,
                 "zone": None, "reason": "CLOUDFLARED_FAILED",
                 "message": "cloudflared tunnel login 退出码 1",
                 "expires_in": 0, "timeout_s": 300, "validated": False}, 1)
        if mode == "unsupported":
            err("UNSUPPORTED", "cloudflared 未安装（跑 install.sh --yes）",
                {"state": "failed", "url": None, "cert": cert, "account": None,
                 "zone": None, "reason": "UNSUPPORTED",
                 "message": "cloudflared 未安装", "expires_in": 0,
                 "timeout_s": 300, "validated": False}, 3)
        err("INTERNAL", "unexpected status mode", {}, 1)

    mode = os.environ.get("FAKE_LOGIN_START", "ok")
    if mode == "ok":
        ok({"state": "waiting",
            "url": "https://dash.cloudflare.com/argotunnel?token=login-url-one-time",
            "cert": cert, "account": None, "zone": None, "reason": None,
            "message": "等待浏览器授权", "expires_in": 287, "timeout_s": 300,
            "validated": False}, "等待浏览器授权")
    if mode == "busy":
        err("LOCK_BUSY", "另一个 login 操作正在进行",
            {"state": "waiting", "url": None, "cert": cert, "account": None,
             "zone": None, "reason": None, "message": "另一个 login 操作正在进行",
             "expires_in": 0, "timeout_s": 300, "validated": False}, 3)
    if mode == "unsupported":
        err("UNSUPPORTED", "cloudflared 未安装（跑 install.sh --yes）",
            {"state": "failed", "cert": cert, "reason": "UNSUPPORTED",
             "message": "cloudflared 未安装", "timeout_s": 300,
             "validated": False}, 3)
    if mode == "failed":
        err("LOGIN_FAILED", "cloudflared tunnel login 退出码 1",
            {"state": "failed", "cert": cert, "reason": "CLOUDFLARED_FAILED",
             "message": "cloudflared tunnel login 退出码 1",
             "timeout_s": 300, "validated": False}, 1)
    if mode == "invalid":
        err("INVALID_ARGUMENT", "--timeout 必须是正整数", {"value": "x"}, 2)
    err("INTERNAL", "unexpected start mode", {}, 1)

err("UNSUPPORTED", "unsupported command", {}, 3)
PY
'''

_ENV_KEYS = (
    "ARGO_ROOT", "ARGO_PREFIX", "FAKE_ARGV_LOG", "FAKE_CERT_PATH",
    "FAKE_CAP_FAIL", "FAKE_CAP_LOGIN", "FAKE_CAP_LOGIN_REASON",
    "FAKE_CAP_LOGIN_TIMEOUT", "FAKE_CAP_LOGIN_STATE",
    "FAKE_LOGIN_STATUS", "FAKE_LOGIN_START",
)


class _Auth:
    def __init__(self, role: str = "admin", csrf_ok: bool = True):
        self.role = role
        self.csrf_ok = csrf_ok
        self.csrf_calls = 0

    def authenticate_user(self, req):
        req.ctx["user"] = {"id": 1, "username": "tester", "role": self.role}
        return req.ctx["user"]

    def require_admin(self, req):
        if req.ctx.get("user", {}).get("role") != "admin":
            raise ApiError(403, "forbidden", "admin required")

    def check_csrf(self, req):
        self.csrf_calls += 1
        if not self.csrf_ok:
            raise ApiError(403, "csrf", "missing or invalid CSRF token")


class LoginFake(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-argo-login-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = os.path.join(self.tmp, "argo")
        os.makedirs(self.root)
        self.kctl = os.path.join(self.root, "kctl.sh")
        with open(self.kctl, "w", encoding="utf-8") as fh:
            fh.write(FAKE_KCTL)
        os.chmod(self.kctl, 0o755)
        self.cert = os.path.join(self.tmp, "cert.pem")
        self._env = {k: os.environ.get(k) for k in _ENV_KEYS}
        self.addCleanup(self._restore_env)
        for key in _ENV_KEYS:
            os.environ.pop(key, None)
        os.environ["ARGO_ROOT"] = self.root
        os.environ["FAKE_CERT_PATH"] = self.cert
        self.db = Database(os.path.join(self.tmp, "pcc.db"))
        self.db.init()
        api_argo.reset_cache()

    def _restore_env(self):
        for key, value in self._env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def set_env(self, **kw):
        for key, value in kw.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = str(value)
        api_argo.reset_cache()

    def argv_log(self) -> str:
        path = os.path.join(self.tmp, "argv.log")
        if os.path.exists(path):
            os.remove(path)
        os.environ["FAKE_ARGV_LOG"] = path
        return path

    def calls(self, path: str) -> list[str]:
        if not os.path.exists(path):
            return []
        with open(path, encoding="utf-8") as fh:
            return [line.strip() for line in fh if line.strip()]

    def call(self, method: str, path: str, body=None, *, role="admin",
             csrf_ok=True):
        auth = _Auth(role=role, csrf_ok=csrf_ok)
        ctx = types.SimpleNamespace(db=self.db, auth=auth)
        router = Router()
        api_argo.register(router, ctx)
        app = App(router, auth)
        req = Request()
        req.method = method
        req.path = path
        req.body = json.dumps(body).encode() if body is not None else b""
        req.ctx = {"user": {"id": 1, "username": "tester", "role": role},
                   "csrf": True}
        req.client_ip = "127.0.0.1"
        try:
            resp = app.handle(req)
        except ApiError as e:
            err = {"code": e.code, "message": e.message, "detail": e.detail}
            return e.status, {"error": err}, {}, auth
        payload = resp.body
        if isinstance(payload, (bytes, bytearray)):
            payload = payload.decode("utf-8", "replace")
        if isinstance(payload, str):
            payload = json.loads(payload or "{}")
        return resp.status, payload, dict(resp.headers), auth

    def audit_rows(self, action="argo.login.start") -> list[dict]:
        rows = self.db.q("SELECT actor,action,result,detail FROM audit "
                         "WHERE action=? ORDER BY id", (action,))
        return [dict(r) for r in rows]


class LoginStatusTests(LoginFake):
    def test_waiting_maps_with_url_and_no_store(self):
        self.set_env(FAKE_LOGIN_STATUS="waiting")
        status, body, headers, _ = self.call("GET", "/api/argo/login")
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertTrue(body["available"])
        self.assertEqual(body["state"], "waiting")
        self.assertIn("login-url-one-time", body["url"])
        self.assertEqual(body["expires_in"], 287)
        self.assertEqual(body["timeout_s"], 300)
        self.assertEqual(body["cert"]["path"], self.cert)
        self.assertFalse(body["cert"]["present"])
        self.assertFalse(body["cert"]["validated"])
        self.assertIsNone(body["account"])
        self.assertIsNone(body["zone"])
        self.assertEqual(body["code"], "OK")
        self.assertEqual(headers.get("Cache-Control"), "no-store")

    def test_response_never_contains_cert_body_or_secrets(self):
        self.set_env(FAKE_LOGIN_STATUS="waiting")
        _status, body, _headers, _ = self.call("GET", "/api/argo/login")
        blob = json.dumps(body)
        for marker in ("BEGIN-CERT-SECRET", "api-token-SECRET",
                       "PRIVATE-KEY-SECRET", "BEGIN CERTIFICATE",
                       "BEGIN PRIVATE KEY"):
            self.assertNotIn(marker, blob)

    def test_done_drops_stale_url_and_reports_validated_cert(self):
        self.set_env(FAKE_LOGIN_STATUS="done")
        status, body, _headers, _ = self.call("GET", "/api/argo/login")
        self.assertEqual(status, 200)
        self.assertEqual(body["state"], "done")
        self.assertIsNone(body["url"], "非 waiting 不许回上次的授权链接")
        self.assertIsNone(body["expires_in"])
        self.assertTrue(body["cert"]["present"])
        self.assertTrue(body["cert"]["validated"])
        self.assertEqual(body["account"], "acct-1")
        self.assertEqual(body["zone"], "example.com")
        self.assertNotIn("stale-token-SECRET", json.dumps(body))

    def test_no_login_rc4_is_state_none_not_an_http_error(self):
        self.set_env(FAKE_LOGIN_STATUS="none")
        status, body, _headers, _ = self.call("GET", "/api/argo/login")
        self.assertEqual(status, 200)
        self.assertTrue(body["available"])
        self.assertEqual(body["state"], "none")
        self.assertEqual(body["code"], "NO_LOGIN")
        self.assertIsNone(body["url"])

    def test_expired_is_state_expired(self):
        self.set_env(FAKE_LOGIN_STATUS="expired")
        status, body, _headers, _ = self.call("GET", "/api/argo/login")
        self.assertEqual(status, 200)
        self.assertEqual(body["state"], "expired")
        self.assertEqual(body["code"], "LOGIN_TIMEOUT")
        self.assertIsNone(body["url"])
        self.assertTrue(body["available"])

    def test_failed_is_state_failed(self):
        self.set_env(FAKE_LOGIN_STATUS="failed")
        status, body, _headers, _ = self.call("GET", "/api/argo/login")
        self.assertEqual(status, 200)
        self.assertEqual(body["state"], "failed")
        self.assertEqual(body["code"], "LOGIN_FAILED")
        self.assertTrue(body["available"])

    def test_kctl_requested_failed_state_is_still_a_readable_status(self):
        self.set_env(FAKE_LOGIN_STATUS="unsupported")
        status, body, _headers, _ = self.call("GET", "/api/argo/login")
        self.assertEqual(status, 200)
        self.assertEqual(body["state"], "failed")
        self.assertEqual(body["code"], "UNSUPPORTED")

    def test_missing_kctl_is_200_available_false(self):
        os.remove(self.kctl)
        api_argo.reset_cache()
        status, body, _headers, _ = self.call("GET", "/api/argo/login")
        self.assertEqual(status, 200)
        self.assertFalse(body["available"])
        self.assertTrue(body["reason"])
        self.assertIn("没有 Argo", body["reason"])
        self.assertEqual(body["state"], "none")

    def test_get_login_requires_admin(self):
        status, body, _headers, _ = self.call("GET", "/api/argo/login",
                                              role="user")
        self.assertEqual(status, 403)
        self.assertEqual(body["error"]["code"], "forbidden")


class LoginStartTests(LoginFake):
    def test_start_returns_waiting_url_and_uses_capability_default_timeout(self):
        log = self.argv_log()
        self.set_env(FAKE_CAP_LOGIN_TIMEOUT="123", FAKE_LOGIN_START="ok")
        status, body, headers, _ = self.call(
            "POST", "/api/argo/login", {"force": True})
        self.assertEqual(status, 200)
        self.assertEqual(body["state"], "waiting")
        self.assertIn("login-url-one-time", body["url"])
        self.assertEqual(headers.get("Cache-Control"), "no-store")
        calls = self.calls(log)
        self.assertIn("capabilities --json", calls)
        self.assertIn("tunnel login --force --timeout 123 --json", calls)

    def test_explicit_timeout_is_forwarded(self):
        log = self.argv_log()
        self.set_env(FAKE_LOGIN_START="ok")
        status, body, _headers, _ = self.call(
            "POST", "/api/argo/login", {"timeout": 45})
        self.assertEqual(status, 200)
        self.assertEqual(body["state"], "waiting")
        self.assertIn("tunnel login --timeout 45 --json", self.calls(log))

    def test_invalid_arguments_are_400(self):
        log = self.argv_log()
        for payload in ({"force": "yes"}, {"force": 1},
                        {"timeout": 0}, {"timeout": -1},
                        {"timeout": "abc"}, {"timeout": True},
                        {"timeout": 1.5}):
            log_handle = self.argv_log()
            status, body, _headers, _ = self.call(
                "POST", "/api/argo/login", payload)
            self.assertEqual(status, 400, payload)
            self.assertEqual(body["error"]["code"], "invalid_argument", payload)
            self.assertEqual(self.calls(log_handle), [], payload)
        # 未产生任何 kctl 调用（参数校验先于 capabilities）
        self.assertEqual(self.calls(log), [])

    def test_lock_busy_is_409_busy(self):
        self.set_env(FAKE_LOGIN_START="busy")
        status, body, _headers, _ = self.call("POST", "/api/argo/login", {})
        self.assertEqual(status, 409)
        self.assertEqual(body["error"]["code"], "busy")
        self.assertEqual(body["error"]["detail"]["reason"], "LOCK_BUSY")

    def test_capability_unsupported_is_409_and_does_not_start(self):
        log = self.argv_log()
        self.set_env(FAKE_CAP_LOGIN="0",
                     FAKE_CAP_LOGIN_REASON="cloudflared 未安装（跑 install.sh）")
        status, body, _headers, _ = self.call("POST", "/api/argo/login", {})
        self.assertEqual(status, 409)
        self.assertEqual(body["error"]["code"], "unsupported")
        self.assertIn("cloudflared", body["error"]["detail"]["reason"])
        calls = self.calls(log)
        self.assertTrue(any(c.startswith("capabilities") for c in calls))
        self.assertFalse([c for c in calls if c.startswith("tunnel login")])

    def test_kctl_unsupported_is_409_unsupported(self):
        self.set_env(FAKE_LOGIN_START="unsupported")
        status, body, _headers, _ = self.call("POST", "/api/argo/login", {})
        self.assertEqual(status, 409)
        self.assertEqual(body["error"]["code"], "unsupported")
        self.assertIn("cloudflared", body["error"]["message"])

    def test_other_failures_are_502_argo_failed_with_original_message(self):
        self.set_env(FAKE_LOGIN_START="failed")
        status, body, _headers, _ = self.call("POST", "/api/argo/login", {})
        self.assertEqual(status, 502)
        self.assertEqual(body["error"]["code"], "argo_failed")
        self.assertIn("cloudflared tunnel login 退出码 1",
                      body["error"]["message"])

    def test_invalid_argument_from_kctl_is_400(self):
        self.set_env(FAKE_LOGIN_START="invalid")
        status, body, _headers, _ = self.call("POST", "/api/argo/login", {})
        self.assertEqual(status, 400)
        self.assertEqual(body["error"]["code"], "invalid_argument")

    def test_post_login_requires_admin(self):
        log = self.argv_log()
        status, body, _headers, _ = self.call(
            "POST", "/api/argo/login", {}, role="user")
        self.assertEqual(status, 403)
        self.assertEqual(body["error"]["code"], "forbidden")
        self.assertEqual(self.calls(log), [])

    def test_post_login_requires_csrf(self):
        log = self.argv_log()
        status, body, _headers, auth = self.call(
            "POST", "/api/argo/login", {}, csrf_ok=False)
        self.assertEqual(status, 403)
        self.assertEqual(body["error"]["code"], "csrf")
        self.assertEqual(self.calls(log), [])
        self.assertGreaterEqual(auth.csrf_calls, 1)

    def test_audit_records_actor_and_result_but_not_url(self):
        self.set_env(FAKE_LOGIN_START="ok")
        status, _body, _headers, _ = self.call(
            "POST", "/api/argo/login", {"force": False})
        self.assertEqual(status, 200)
        rows = self.audit_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["actor"], "tester")
        self.assertEqual(rows[0]["result"], "ok")
        blob = json.dumps(rows[0])
        self.assertNotIn("https://dash.cloudflare.com", blob)
        self.assertNotIn("login-url-one-time", blob)
        self.assertNotIn("BEGIN", blob)

    def test_failed_start_is_audited_without_url(self):
        self.set_env(FAKE_LOGIN_START="busy")
        status, _body, _headers, _ = self.call("POST", "/api/argo/login", {})
        self.assertEqual(status, 409)
        rows = self.audit_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["result"], "failed")
        self.assertNotIn("https://dash.cloudflare.com", json.dumps(rows[0]))


if __name__ == "__main__":
    unittest.main()
