"""Argo 域名记忆 —— `settings` 表的 `argo.domain_memory`（不是内核默认值）。

覆盖：create 成功后按 `<account>:<zone>` 分桶写入；`root_domain` 只在非空时更新、
`last_hostname` 总是写；create 失败不更新；GET /api/argo/domain-memory 读当前 key；
overview 增加 login（从 capabilities 归一化）与 domain_memory（当前 key）。
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import types
import unittest
import urllib.parse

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
    supported = os.environ.get("FAKE_CAP_CREATE", "1") == "1"
    reason = os.environ.get("FAKE_CAP_CREATE_REASON", "")
    account = os.environ.get("FAKE_CAP_CREATE_ACCOUNT", "acct-1")
    zone = os.environ.get("FAKE_CAP_CREATE_ZONE", "example.com")
    create_cmd = {"supported": supported, "since": 3, "cert": cert,
                  "account": account, "zone": zone,
                  "requires": ["cloudflared", "cert.pem"]}
    if not supported:
        create_cmd["reason"] = reason or "尚未网页授权：cert.pem 不存在"
    login_state = os.environ.get("FAKE_CAP_LOGIN_STATE", "done")
    logged_in = os.environ.get("FAKE_CAP_LOGIN_LOGGED_IN", "1") == "1"
    ok({"supervisor": "systemd",
        "commands": {"tunnel.login": {"supported": True, "default_timeout": 300,
                                      "cert": cert, "logged_in": logged_in,
                                      "state": login_state,
                                      "nonblocking": True},
                     "tunnel.create": create_cmd,
                     "tunnel.start": {"supported": True}}})

if cmd == "version":
    ok({"name": "argo", "version": "0.2.0", "schema": 1,
        "unit": "argo-tunnel.service", "supervisor": "systemd",
        "cloudflared": {"installed": True, "path": "/opt/argo/bin/cloudflared",
                        "version": "cloudflared version 2026.12.0"}})

if cmd == "tunnels":
    ok({"count": 0, "default_name": "default",
        "model": "one-tunnel-many-hostnames", "tunnels": []})

if cmd == "links":
    ok({"count": 0, "links": [], "path": "/var/lib/argo/links.json"})

if cmd == "journal":
    ok({"tunnel": "default", "keep": 200, "total": 0, "count": 0,
        "events": []})

if cmd == "tunnel" and sub == "create":
    mode = os.environ.get("FAKE_CREATE", "ok")
    name = argval("--name")
    hostname = argval("--hostname")
    port = argval("--origin-port")
    account = os.environ.get("FAKE_CAP_CREATE_ACCOUNT", "acct-1")
    zone = os.environ.get("FAKE_CAP_CREATE_ZONE", "example.com")
    origin = {"port": int(port) if str(port).isdigit() else 0,
              "proto": "http", "host": "127.0.0.1"}
    if mode == "ok":
        ok({"created": True, "reused": False, "name": name,
            "tunnel_id": "tid-1", "hostname": hostname, "cert": cert,
            "creds": "/secret/creds.json", "token_fallback": False,
            "account": account, "zone": zone, "origin": origin,
            "route": True}, "named tunnel ready")
    if mode == "dns_failed":
        err("DNS_ROUTE_FAILED", "cloudflared tunnel route dns 失败",
            {"created": True, "reused": False, "tunnel_id": "tid-1",
             "hostname": hostname, "reason": "DNS_ROUTE_FAILED"}, 1)
    if mode == "not_logged_in":
        err("NOT_LOGGED_IN", "还没有 cert.pem，先跑 kctl.sh tunnel login",
            {"created": False, "reused": False, "reason": "NOT_LOGGED_IN"}, 2)
    err("INTERNAL", "unexpected create mode", {}, 1)

if cmd == "tunnel" and sub == "start":
    mode = os.environ.get("FAKE_START", "ok")
    name = argval("--name")
    port = argval("--origin-port")
    if mode == "failed":
        err("INTERNAL", "启动失败", {}, 1)
    ok({"mode": "named", "running": True, "supervisor": "systemd",
        "domain": "tunnel.example.com",
        "port": int(port) if str(port).isdigit() else 0,
        "origin": {"port": int(port) if str(port).isdigit() else 0,
                   "proto": "http", "host": "127.0.0.1"},
        "domain_changed": False, "synced": True,
        "name": name, "tunnel": name}, "tunnel started")

err("UNSUPPORTED", "unsupported command", {}, 3)
PY
'''

_ENV_KEYS = (
    "ARGO_ROOT", "ARGO_PREFIX", "FAKE_ARGV_LOG", "FAKE_CERT_PATH",
    "FAKE_CAP_CREATE", "FAKE_CAP_CREATE_REASON", "FAKE_CAP_CREATE_ACCOUNT",
    "FAKE_CAP_CREATE_ZONE", "FAKE_CAP_LOGIN_STATE",
    "FAKE_CAP_LOGIN_LOGGED_IN", "FAKE_CREATE", "FAKE_START",
)


class _Auth:
    def __init__(self, role: str = "admin"):
        self.role = role

    def authenticate_user(self, req):
        req.ctx["user"] = {"id": 1, "username": "tester", "role": self.role}
        return req.ctx["user"]

    def require_admin(self, req):
        if req.ctx.get("user", {}).get("role") != "admin":
            raise ApiError(403, "forbidden", "admin required")

    def check_csrf(self, req):
        return None


class MemoryFake(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-argo-memory-")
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

    def call(self, method: str, path: str, body=None, *, role="admin"):
        auth = _Auth(role=role)
        ctx = types.SimpleNamespace(db=self.db, auth=auth)
        router = Router()
        api_argo.register(router, ctx)
        app = App(router, auth)
        req = Request()
        req.method = method
        req.path = path.split("?", 1)[0]
        if "?" in path:
            req.query = urllib.parse.parse_qs(path.split("?", 1)[1])
        req.body = json.dumps(body).encode() if body is not None else b""
        req.ctx = {"user": {"id": 1, "username": "tester", "role": role},
                   "csrf": True}
        req.client_ip = "127.0.0.1"
        try:
            resp = app.handle(req)
        except ApiError as e:
            return e.status, {"error": {"code": e.code, "message": e.message,
                                        "detail": e.detail}}
        payload = resp.body
        if isinstance(payload, (bytes, bytearray)):
            payload = payload.decode("utf-8", "replace")
        if isinstance(payload, str):
            payload = json.loads(payload or "{}")
        return resp.status, payload

    def create(self, **kw):
        body = {"name": "tunnel-01", "hostname": "tunnel.example.com",
                "origin_port": 18080}
        body.update(kw)
        return self.call("POST", "/api/argo/named", body)

    def memory_map(self) -> dict:
        raw = self.db.get_setting("argo.domain_memory", {})
        return raw if isinstance(raw, dict) else {}

    def raw_setting(self) -> str:
        row = self.db.q1("SELECT value FROM settings WHERE key=?",
                         ("argo.domain_memory",))
        return row["value"] if row else ""


class MemoryWriteTests(MemoryFake):
    def test_create_success_writes_bucket_from_account_zone(self):
        self.set_env(FAKE_CREATE="ok",
                     FAKE_CAP_CREATE_ACCOUNT="acct-1",
                     FAKE_CAP_CREATE_ZONE="example.com")
        status, body = self.create(hostname="a.example.com",
                                   root_domain="example.com")
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        mapping = self.memory_map()
        self.assertIn("acct-1:example.com", mapping)
        bucket = mapping["acct-1:example.com"]
        self.assertEqual(bucket["root_domain"], "example.com")
        self.assertEqual(bucket["last_hostname"], "a.example.com")
        self.assertTrue(bucket["updated_at"])
        # 值确实是 settings 表里的 JSON map，不是第二张表
        self.assertIn("acct-1:example.com", json.loads(self.raw_setting()))

    def test_root_domain_only_updates_when_non_empty_and_last_hostname_always(self):
        self.set_env(FAKE_CREATE="ok")
        status, _ = self.create(hostname="a.example.com",
                                root_domain="example.com")
        self.assertEqual(status, 200)
        first = self.memory_map()["acct-1:example.com"]
        # 第二次不带 root_domain：root_domain 保留旧值，hostname 更新
        status, _ = self.create(hostname="b.example.com")
        self.assertEqual(status, 200)
        second = self.memory_map()["acct-1:example.com"]
        self.assertEqual(second["root_domain"], "example.com")
        self.assertEqual(second["last_hostname"], "b.example.com")
        self.assertTrue(second["updated_at"])
        self.assertGreaterEqual(second["updated_at"], first["updated_at"])
        # 第三次带空 root_domain 也一样不覆盖
        status, _ = self.create(hostname="c.example.com", root_domain="  ")
        self.assertEqual(status, 200)
        third = self.memory_map()["acct-1:example.com"]
        self.assertEqual(third["root_domain"], "example.com")
        self.assertEqual(third["last_hostname"], "c.example.com")

    def test_create_failure_does_not_update_memory(self):
        self.set_env(FAKE_CREATE="ok")
        status, _ = self.create(hostname="a.example.com",
                                root_domain="example.com")
        self.assertEqual(status, 200)
        before = self.memory_map()
        self.set_env(FAKE_CREATE="dns_failed")
        status, body = self.create(hostname="b.example.com")
        self.assertEqual(status, 409)
        self.assertEqual(body["error"]["code"], "dns_route_failed")
        self.assertEqual(self.memory_map(), before)

    def test_not_logged_in_does_not_create_memory(self):
        self.set_env(FAKE_CAP_CREATE="0",
                     FAKE_CAP_CREATE_REASON="尚未网页授权：cert.pem 不存在")
        status, body = self.create()
        self.assertEqual(status, 409)
        self.assertEqual(body["error"]["code"], "not_logged_in")
        self.assertEqual(self.memory_map(), {})

    def test_start_failure_partial_still_remembers_created_hostname(self):
        self.set_env(FAKE_CREATE="ok", FAKE_START="failed",
                     FAKE_CAP_CREATE_ACCOUNT="acct-1",
                     FAKE_CAP_CREATE_ZONE="example.com")
        status, body = self.create(hostname="d.example.com",
                                   root_domain="example.com")
        self.assertEqual(status, 200)
        self.assertTrue(body["partial"])
        bucket = self.memory_map()["acct-1:example.com"]
        self.assertEqual(bucket["last_hostname"], "d.example.com")
        self.assertEqual(bucket["root_domain"], "example.com")

    def test_buckets_are_separated_by_account_and_zone(self):
        self.set_env(FAKE_CREATE="ok",
                     FAKE_CAP_CREATE_ACCOUNT="acct-1",
                     FAKE_CAP_CREATE_ZONE="example.com")
        status, _ = self.create(hostname="a.example.com",
                                root_domain="example.com")
        self.assertEqual(status, 200)
        self.set_env(FAKE_CREATE="ok",
                     FAKE_CAP_CREATE_ACCOUNT="acct-2",
                     FAKE_CAP_CREATE_ZONE="other.com")
        status, _ = self.create(hostname="b.other.com",
                                root_domain="other.com")
        self.assertEqual(status, 200)
        mapping = self.memory_map()
        self.assertEqual(set(mapping), {"acct-1:example.com",
                                        "acct-2:other.com"})
        self.assertEqual(mapping["acct-1:example.com"]["last_hostname"],
                         "a.example.com")
        self.assertEqual(mapping["acct-2:other.com"]["last_hostname"],
                         "b.other.com")
        # 缺账号/zone 时落 default 桶
        self.set_env(FAKE_CREATE="ok",
                     FAKE_CAP_CREATE_ACCOUNT="", FAKE_CAP_CREATE_ZONE="")
        status, _ = self.create(hostname="c.example.com")
        self.assertEqual(status, 200)
        self.assertIn("default", self.memory_map())
        self.assertIsNone(self.memory_map()["default"]["root_domain"])

    def test_only_argo_domain_memory_setting_is_used(self):
        self.set_env(FAKE_CREATE="ok")
        status, _ = self.create()
        self.assertEqual(status, 200)
        rows = self.db.q("SELECT key FROM settings WHERE key LIKE 'argo.%'")
        self.assertEqual([dict(r)["key"] for r in rows],
                         ["argo.domain_memory"])


class MemoryReadTests(MemoryFake):
    def test_get_domain_memory_returns_current_key_bucket(self):
        self.set_env(FAKE_CREATE="ok",
                     FAKE_CAP_CREATE_ACCOUNT="acct-1",
                     FAKE_CAP_CREATE_ZONE="example.com")
        status, _ = self.create(hostname="a.example.com",
                                root_domain="example.com")
        self.assertEqual(status, 200)
        status, body = self.call("GET", "/api/argo/domain-memory")
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["key"], "acct-1:example.com")
        self.assertEqual(body["account"], "acct-1")
        self.assertEqual(body["zone"], "example.com")
        self.assertEqual(body["root_domain"], "example.com")
        self.assertEqual(body["last_hostname"], "a.example.com")
        self.assertEqual(body["source"], "pcc.settings")
        self.assertTrue(body["updated_at"])

    def test_get_domain_memory_can_read_another_bucket_by_query(self):
        self.set_env(FAKE_CREATE="ok",
                     FAKE_CAP_CREATE_ACCOUNT="acct-1",
                     FAKE_CAP_CREATE_ZONE="example.com")
        self.create(hostname="a.example.com", root_domain="example.com")
        self.set_env(FAKE_CREATE="ok",
                     FAKE_CAP_CREATE_ACCOUNT="acct-2",
                     FAKE_CAP_CREATE_ZONE="other.com")
        self.create(hostname="b.other.com", root_domain="other.com")
        status, body = self.call(
            "GET",
            "/api/argo/domain-memory?account=acct-1&zone=example.com")
        self.assertEqual(status, 200)
        self.assertEqual(body["key"], "acct-1:example.com")
        self.assertEqual(body["last_hostname"], "a.example.com")
        status, body = self.call(
            "GET",
            "/api/argo/domain-memory?account=acct-2&zone=other.com")
        self.assertEqual(body["last_hostname"], "b.other.com")

    def test_get_domain_memory_is_admin_only(self):
        status, body = self.call("GET", "/api/argo/domain-memory", role="user")
        self.assertEqual(status, 403)
        self.assertEqual(body["error"]["code"], "forbidden")

    def test_overview_includes_login_and_domain_memory(self):
        self.set_env(FAKE_CREATE="ok",
                     FAKE_CAP_CREATE_ACCOUNT="acct-1",
                     FAKE_CAP_CREATE_ZONE="example.com",
                     FAKE_CAP_LOGIN_STATE="done",
                     FAKE_CAP_LOGIN_LOGGED_IN="1")
        status, _ = self.create(hostname="a.example.com",
                                root_domain="example.com")
        self.assertEqual(status, 200)
        api_argo.reset_cache()
        status, body = self.call("GET", "/api/argo/overview")
        self.assertEqual(status, 200)
        # 旧字段保持
        for key in ("install", "tunnels", "links", "journal",
                    "capabilities", "origin_check"):
            self.assertIn(key, body, key)
        # login 从 capabilities 归一化（零额外 kctl：overview 只调一次 capabilities）
        login = body["login"]
        self.assertTrue(login["available"])
        self.assertEqual(login["state"], "done")
        self.assertIsNone(login["url"])
        self.assertTrue(login["cert"]["present"])
        self.assertEqual(login["code"], "OK")
        # domain_memory 当前 key
        mem = body["domain_memory"]
        self.assertEqual(mem["key"], "acct-1:example.com")
        self.assertEqual(mem["root_domain"], "example.com")
        self.assertEqual(mem["last_hostname"], "a.example.com")

    def test_overview_login_unsupported_capability_is_honest(self):
        self.set_env(FAKE_CREATE="ok")
        # 这个 fake 的 tunnel.login 始终 supported=true；用 capabilities 失败
        # 验证 overview.login 的 available=false + reason。
        os.remove(self.kctl)
        api_argo.reset_cache()
        doc = api_argo.overview(force=True, db=self.db)
        self.assertFalse(doc["login"]["available"])
        self.assertTrue(doc["login"]["reason"])
        self.assertIn("domain_memory", doc)
        self.assertEqual(doc["domain_memory"]["key"], "default")


if __name__ == "__main__":
    unittest.main()
