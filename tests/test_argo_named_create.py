"""`POST /api/argo/named` —— cert 方式 create + start 命名隧道。

覆盖：create+start 成功、create 成功 start 失败 → 200 partial、无 cert →
409 not_logged_in（且不调用 create）、DNS 失败 → 409 dns_route_failed、
origin_port 缺失/非法 → 400（后端不写 8080 默认）、CSRF/非 admin、
响应不含 cert/creds 内容。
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
cert = os.environ.get("FAKE_CERT_PATH", "/secret/argo/cert.pem")

def emit(doc, rc=0):
    print(json.dumps(doc, ensure_ascii=False))
    sys.exit(rc)

def ok(data, message="OK", code="OK"):
    emit({"ok": True, "code": code, "message": message, "data": data,
          "meta": {"schema": 1, "project": "argo"}}, 0)

def err(code, message, data=None, rc=1):
    emit({"ok": False, "code": code, "message": message, "data": data or {},
          "meta": {"schema": 1, "project": "argo"}}, rc)

def argval(flag, default=""):
    if flag in args:
        idx = args.index(flag)
        if idx + 1 < len(args):
            return args[idx + 1]
    return default

cmd = args[0] if args else ""
sub = args[1] if len(args) > 1 else ""
if cmd == "capabilities":
    if os.environ.get("FAKE_CAP_FAIL") == "1":
        sys.stderr.write("fake kctl: caps boom\n")
        sys.exit(1)
    supported = os.environ.get("FAKE_CAP_CREATE", "1") == "1"
    reason = os.environ.get("FAKE_CAP_CREATE_REASON", "")
    account = os.environ.get("FAKE_CAP_CREATE_ACCOUNT", "acct-1")
    zone = os.environ.get("FAKE_CAP_CREATE_ZONE", "example.com")
    create_cmd = {"supported": supported, "since": 3, "requires": ["cloudflared", "cert.pem"],
                  "cert": cert, "account": account, "zone": zone,
                  "idempotent": True, "routes_dns": True, "name": True,
                  "hostname": True}
    if not supported:
        create_cmd["reason"] = reason or "cloudflared 未安装（跑 install.sh）"
    ok({"supervisor": "systemd",
        "commands": {"tunnel.create": create_cmd,
                     "tunnel.start": {"supported": True},
                     "tunnel.login": {"supported": True,
                                      "default_timeout": 300,
                                      "state": "done", "logged_in": True}}})

if cmd == "tunnel" and sub == "create":
    mode = os.environ.get("FAKE_CREATE", "ok")
    name = argval("--name")
    hostname = argval("--hostname")
    port = argval("--origin-port")
    origin = {"port": int(port) if str(port).isdigit() else 0,
              "proto": "http", "host": "127.0.0.1"}
    if mode == "ok":
        ok({"created": True, "reused": False, "name": name,
            "tunnel_id": "tid-1", "hostname": hostname, "cert": cert,
            "creds": "/secret/creds.json", "token_fallback": False,
            "account": "acct-1", "zone": "example.com", "origin": origin,
            "route": True}, "named tunnel ready")
    if mode == "reused":
        ok({"created": False, "reused": True, "name": name,
            "tunnel_id": "tid-1", "hostname": hostname, "cert": cert,
            "creds": "/secret/creds.json", "token_fallback": False,
            "account": "acct-1", "zone": "example.com", "origin": origin,
            "route": True}, "named tunnel ready")
    if mode == "not_logged_in":
        err("NOT_LOGGED_IN", "还没有 cert.pem，先跑 kctl.sh tunnel login",
            {"created": False, "reused": False, "reason": "NOT_LOGGED_IN",
             "cert": cert,
             "message": "还没有 cert.pem，先跑 kctl.sh tunnel login"}, 2)
    if mode == "cert_invalid":
        err("CERT_INVALID", "cert.pem 不是有效的 Cloudflare 账号证书",
            {"created": False, "reused": False, "reason": "CERT_INVALID",
             "cert": cert,
             "message": "cert.pem 不是有效的 Cloudflare 账号证书"}, 2)
    if mode == "dns_failed":
        err("DNS_ROUTE_FAILED",
            "cloudflared tunnel route dns 失败（退出码 1；域名可能已被其它记录占用，可用 --overwrite-dns）",
            {"created": True, "reused": False, "tunnel_id": "tid-1",
             "hostname": hostname, "reason": "DNS_ROUTE_FAILED",
             "message": "cloudflared tunnel route dns 失败（退出码 1）"}, 1)
    if mode == "unsupported":
        err("UNSUPPORTED", "cloudflared 未安装",
            {"created": False, "reused": False, "reason": "UNSUPPORTED"}, 3)
    if mode == "lock":
        err("UNSUPPORTED", "另一个操作正在进行（锁占用）", {"lock": True}, 3)
    if mode == "invalid":
        err("INVALID_ARGUMENT", "参数错误", {"field": "hostname"}, 2)
    if mode == "failed":
        err("CREATE_FAILED", "cloudflared tunnel create 失败（退出码 1）",
            {"created": False, "reused": False, "reason": "CREATE_FAILED"}, 1)
    err("INTERNAL", "unexpected create mode", {}, 1)

if cmd == "tunnel" and sub == "start":
    mode = os.environ.get("FAKE_START", "ok")
    name = argval("--name")
    port = argval("--origin-port")
    if mode == "ok":
        ok({"mode": "named", "running": True, "supervisor": "systemd",
            "domain": "tunnel.example.com",
            "port": int(port) if str(port).isdigit() else 0,
            "origin": {"port": int(port) if str(port).isdigit() else 0,
                       "proto": "http", "host": "127.0.0.1"},
            "domain_changed": False, "synced": True,
            "name": name, "tunnel": name}, "tunnel started")
    if mode == "failed":
        err("INTERNAL", "启动失败", {}, 1)
    if mode == "unsupported":
        err("UNSUPPORTED", "未安装 cloudflared 或 systemd 单元未落地", {}, 3)
    if mode == "invalid":
        err("INVALID_ARGUMENT", "参数错误", {}, 2)
    err("INTERNAL", "unexpected start mode", {}, 1)

err("UNSUPPORTED", "unsupported command", {}, 3)
PY
'''

_ENV_KEYS = (
    "ARGO_ROOT", "ARGO_PREFIX", "FAKE_ARGV_LOG", "FAKE_CERT_PATH",
    "FAKE_CAP_FAIL", "FAKE_CAP_CREATE", "FAKE_CAP_CREATE_REASON",
    "FAKE_CAP_CREATE_ACCOUNT", "FAKE_CAP_CREATE_ZONE",
    "FAKE_CREATE", "FAKE_START",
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


class NamedFake(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-argo-named-")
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

    def call(self, body=None, *, role="admin", csrf_ok=True):
        auth = _Auth(role=role, csrf_ok=csrf_ok)
        ctx = types.SimpleNamespace(db=self.db, auth=auth)
        router = Router()
        api_argo.register(router, ctx)
        app = App(router, auth)
        req = Request()
        req.method = "POST"
        req.path = "/api/argo/named"
        req.body = json.dumps(body or {}).encode()
        req.ctx = {"user": {"id": 1, "username": "tester", "role": role},
                   "csrf": True}
        req.client_ip = "127.0.0.1"
        try:
            resp = app.handle(req)
        except ApiError as e:
            err = {"code": e.code, "message": e.message, "detail": e.detail}
            return e.status, {"error": err}, auth
        payload = resp.body
        if isinstance(payload, (bytes, bytearray)):
            payload = payload.decode("utf-8", "replace")
        if isinstance(payload, str):
            payload = json.loads(payload or "{}")
        return resp.status, payload, auth

    def audit_rows(self) -> list[dict]:
        rows = self.db.q("SELECT actor,action,result,detail FROM audit "
                         "WHERE action=? ORDER BY id", ("argo.named.create",))
        return [dict(r) for r in rows]

    @staticmethod
    def good_body(**kw):
        body = {"name": "tunnel-01", "hostname": "tunnel.example.com",
                "origin_port": 18080}
        body.update(kw)
        return body


class NamedCreateTests(NamedFake):
    def test_create_and_start_success(self):
        log = self.argv_log()
        self.set_env(FAKE_CREATE="ok", FAKE_START="ok")
        status, body, _auth = self.call(self.good_body())
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertTrue(body["created"])
        self.assertFalse(body["reused"])
        self.assertTrue(body["started"])
        self.assertFalse(body["partial"])
        self.assertEqual(body["tunnel"], {
            "name": "tunnel-01",
            "hostname": "tunnel.example.com",
            "tunnel_id": "tid-1",
            "origin": {"port": 18080, "proto": "http", "host": "127.0.0.1"},
        })
        self.assertEqual(body["message"], "")
        self.assertEqual(body["warnings"], [])
        calls = self.calls(log)
        self.assertIn(
            "tunnel create --name tunnel-01 --hostname tunnel.example.com "
            "--origin-port 18080 --json", calls)
        self.assertIn(
            "tunnel start --tunnel named --name tunnel-01 "
            "--origin-port 18080 --json", calls)
        # create 在 start 之前
        self.assertLess(calls.index(
            "tunnel create --name tunnel-01 --hostname tunnel.example.com "
            "--origin-port 18080 --json"), calls.index(
            "tunnel start --tunnel named --name tunnel-01 "
            "--origin-port 18080 --json"))
        # 响应只带隧道元数据：不带 cert/creds 路径或正文
        self.assertNotIn("/secret/", json.dumps(body))
        self.assertNotIn("BEGIN", json.dumps(body))

    def test_create_ok_start_fail_is_200_partial(self):
        log = self.argv_log()
        self.set_env(FAKE_CREATE="ok", FAKE_START="failed")
        status, body, _auth = self.call(self.good_body())
        self.assertEqual(status, 200, "create 成功就不能报成 create 失败")
        self.assertTrue(body["ok"])
        self.assertTrue(body["created"])
        self.assertFalse(body["started"])
        self.assertTrue(body["partial"])
        self.assertEqual(body["tunnel"]["name"], "tunnel-01")
        self.assertEqual(body["tunnel"]["tunnel_id"], "tid-1")
        self.assertEqual(body["warnings"][0]["code"], "INTERNAL")
        self.assertIn("启动失败", body["message"])
        calls = self.calls(log)
        self.assertTrue(any(c.startswith("tunnel create ") for c in calls))
        self.assertTrue(any(c.startswith("tunnel start ") for c in calls))

    def test_start_false_only_creates(self):
        log = self.argv_log()
        self.set_env(FAKE_CREATE="ok", FAKE_START="failed")
        status, body, _auth = self.call(self.good_body(start=False))
        self.assertEqual(status, 200)
        self.assertTrue(body["created"])
        self.assertFalse(body["started"])
        self.assertFalse(body["partial"])
        self.assertEqual(body["warnings"], [])
        calls = self.calls(log)
        self.assertFalse([c for c in calls if c.startswith("tunnel start ")])
        self.assertTrue(any(c.startswith("tunnel create ") for c in calls))

    def test_overwrite_dns_is_forwarded(self):
        log = self.argv_log()
        self.set_env(FAKE_CREATE="ok")
        status, body, _auth = self.call(self.good_body(overwrite_dns=True))
        self.assertEqual(status, 200)
        self.assertTrue(body["created"])
        self.assertIn(
            "tunnel create --name tunnel-01 --hostname tunnel.example.com "
            "--origin-port 18080 --overwrite-dns --json", self.calls(log))

    def test_reused_tunnel_is_reported(self):
        log = self.argv_log()
        self.set_env(FAKE_CREATE="reused")
        status, body, _auth = self.call(self.good_body())
        self.assertEqual(status, 200)
        self.assertFalse(body["created"])
        self.assertTrue(body["reused"])
        self.assertTrue(body["started"])
        self.assertEqual(body["tunnel"]["tunnel_id"], "tid-1")

    def test_no_cert_is_409_not_logged_in_and_create_is_not_called(self):
        log = self.argv_log()
        self.set_env(
            FAKE_CAP_CREATE="0",
            FAKE_CAP_CREATE_REASON="尚未网页授权：/secret/argo/cert.pem 不存在或无效（先 kctl.sh tunnel login）")
        status, body, _auth = self.call(self.good_body())
        self.assertEqual(status, 409)
        self.assertEqual(body["error"]["code"], "not_logged_in")
        calls = self.calls(log)
        self.assertTrue(any(c.startswith("capabilities") for c in calls))
        self.assertFalse([c for c in calls if c.startswith("tunnel create ")])
        self.assertFalse([c for c in calls if c.startswith("tunnel start ")])

    def test_capability_unsupported_is_409_unsupported(self):
        log = self.argv_log()
        self.set_env(FAKE_CAP_CREATE="0",
                     FAKE_CAP_CREATE_REASON="cloudflared 未安装（跑 install.sh）")
        status, body, _auth = self.call(self.good_body())
        self.assertEqual(status, 409)
        self.assertEqual(body["error"]["code"], "unsupported")
        self.assertIn("cloudflared", body["error"]["detail"]["reason"])
        self.assertFalse([c for c in self.calls(log)
                          if c.startswith("tunnel create ")])

    def test_dns_failure_is_409_dns_route_failed(self):
        self.set_env(FAKE_CREATE="dns_failed")
        status, body, _auth = self.call(self.good_body())
        self.assertEqual(status, 409)
        self.assertEqual(body["error"]["code"], "dns_route_failed")
        detail = body["error"]["detail"]
        self.assertEqual(detail["reason"], "DNS_ROUTE_FAILED")
        self.assertIn("overwrite_dns", detail["overwrite_dns_hint"])

    def test_create_not_logged_in_from_kctl_maps_to_409(self):
        self.set_env(FAKE_CREATE="not_logged_in")
        status, body, _auth = self.call(self.good_body())
        self.assertEqual(status, 409)
        self.assertEqual(body["error"]["code"], "not_logged_in")

    def test_create_invalid_from_kctl_is_400(self):
        self.set_env(FAKE_CREATE="invalid")
        status, body, _auth = self.call(self.good_body())
        self.assertEqual(status, 400)
        self.assertEqual(body["error"]["code"], "invalid_argument")
        self.assertEqual(body["error"]["detail"]["field"], "hostname")

    def test_lock_busy_is_409_busy(self):
        self.set_env(FAKE_CREATE="lock")
        status, body, _auth = self.call(self.good_body())
        self.assertEqual(status, 409)
        self.assertEqual(body["error"]["code"], "busy")

    def test_create_unsupported_from_kctl_is_409(self):
        self.set_env(FAKE_CREATE="unsupported")
        status, body, _auth = self.call(self.good_body())
        self.assertEqual(status, 409)
        self.assertEqual(body["error"]["code"], "unsupported")

    def test_other_create_failure_is_502_argo_failed(self):
        self.set_env(FAKE_CREATE="failed")
        status, body, _auth = self.call(self.good_body())
        self.assertEqual(status, 502)
        self.assertEqual(body["error"]["code"], "argo_failed")
        self.assertIn("cloudflared tunnel create 失败（退出码 1）",
                      body["error"]["message"])

    def test_origin_port_missing_is_400_and_no_kctl_call(self):
        log = self.argv_log()
        status, body, _auth = self.call(
            {"name": "tunnel-01", "hostname": "tunnel.example.com"})
        self.assertEqual(status, 400)
        self.assertEqual(body["error"]["code"], "invalid_argument")
        self.assertEqual(body["error"]["detail"]["field"], "origin_port")
        self.assertEqual(self.calls(log), [], "后端不许偷偷补 8080 默认值")

    def test_origin_port_invalid_values_are_400(self):
        for value in (0, -1, 70000, "abc", True, 1.5):
            log = self.argv_log()
            status, body, _auth = self.call(self.good_body(origin_port=value))
            self.assertEqual(status, 400, value)
            self.assertEqual(body["error"]["code"], "invalid_argument", value)
            self.assertEqual(self.calls(log), [], value)

    def test_missing_or_invalid_name_hostname_is_400(self):
        cases = (
            {"hostname": "tunnel.example.com", "origin_port": 18080},
            {"name": "", "hostname": "tunnel.example.com", "origin_port": 18080},
            {"name": "tunnel-01", "origin_port": 18080},
            {"name": "tunnel-01", "hostname": "not a domain",
             "origin_port": 18080},
            {"name": "tunnel-01", "hostname": "localhost",
             "origin_port": 18080},
        )
        for body in cases:
            log = self.argv_log()
            status, payload, _auth = self.call(body)
            self.assertEqual(status, 400, body)
            self.assertEqual(payload["error"]["code"], "invalid_argument", body)
            self.assertEqual(self.calls(log), [], body)

    def test_bad_flag_types_are_400(self):
        for kw in ({"overwrite_dns": "yes"}, {"start": "no"},
                   {"root_domain": 123}):
            log = self.argv_log()
            status, body, _auth = self.call(self.good_body(**kw))
            self.assertEqual(status, 400, kw)
            self.assertEqual(body["error"]["code"], "invalid_argument", kw)
            self.assertEqual(self.calls(log), [], kw)

    def test_named_requires_admin(self):
        log = self.argv_log()
        status, body, _auth = self.call(self.good_body(), role="user")
        self.assertEqual(status, 403)
        self.assertEqual(body["error"]["code"], "forbidden")
        self.assertEqual(self.calls(log), [])

    def test_named_requires_csrf(self):
        log = self.argv_log()
        status, body, auth = self.call(self.good_body(), csrf_ok=False)
        self.assertEqual(status, 403)
        self.assertEqual(body["error"]["code"], "csrf")
        self.assertEqual(self.calls(log), [])
        self.assertGreaterEqual(auth.csrf_calls, 1)

    def test_audit_records_result_without_cert_or_token(self):
        self.set_env(FAKE_CREATE="ok")
        status, _body, _auth = self.call(self.good_body())
        self.assertEqual(status, 200)
        rows = self.audit_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["actor"], "tester")
        self.assertEqual(rows[0]["result"], "ok")
        blob = json.dumps(rows[0])
        self.assertNotIn("/secret/", blob)
        self.assertNotIn("BEGIN", blob)
        self.assertNotIn("cert.pem", blob)


if __name__ == "__main__":
    unittest.main()
