"""`pcc node create --cdn argo`（共享服务 + CLI）的离线定向测试。

全部 mock：假内核 kctl、假 argo kctl（临时目录）、假 landing 读写；不连 RN/CC，
不启服务/端口，不装/删真实内核或节点。

覆盖：服务与路由（同一业务层）成功闭环、不合格拒绝、Argo 未装/无隧道、
attach 失败、landing 未就绪、fallback skip 降级、none/auto/nginx 语义、
回环参数（xray/sing-box/mihomo）、dry-run、CLI 参数解析与退出码。
"""
from __future__ import annotations

import copy
import json
import os
import stat
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERVER = os.path.join(ROOT, "server")
if SERVER not in sys.path:
    sys.path.insert(0, SERVER)

from pcc import argo_attach, kernelcli, node_schema, tunnel  # noqa: E402
from pcc.services import cdn as cdn_mod  # noqa: E402

XRAY_SCHEMA = {
    "supported": True,
    "kernel": "xray", "proto": "vless", "protocol_label": "VLESS",
    "protocols": ["vless", "vmess", "trojan", "shadowsocks"],
    "presets": [
        {"id": "1", "label": "① REALITY", "params": {
            "transport": "raw", "security": "reality", "enh": "mlkem,mldsa65"}},
        {"id": "4", "label": "④ XHTTP + TLS", "params": {
            "transport": "xhttp", "security": "tls", "enh": "none"}},
        {"id": "6", "label": "⑥ REALITY + XHTTP", "params": {
            "transport": "xhttp", "security": "reality", "enh": "none"}},
    ],
    "fields": [
        {"name": "preset", "label": "预置档", "type": "enum",
         "values": ["1", "4", "6"], "default": "4", "group": "preset"},
        {"name": "transport", "label": "传输", "type": "enum",
         "values": ["raw", "xhttp"], "default": "xhttp",
         "group": "transport", "derived": True},
        {"name": "security", "label": "安全层", "type": "enum",
         "values": ["reality", "tls"], "default": "tls",
         "group": "security", "derived": True},
        {"name": "enh", "label": "加密增强", "type": "text", "default": "none",
         "group": "advanced", "derived": True},
        {"name": "port", "label": "监听端口", "type": "port", "default": None},
        {"name": "path", "label": "路径", "type": "text", "default": ""},
        {"name": "tier", "label": "接入方式", "type": "enum", "default": "cdn",
         "values": ["cdn", "nginx", "loopback"]},
    ],
    "meta": {"schema": 1},
}

CREATED = {
    "kernel": "xray", "node": "x-vless01-cdn", "protocol": "vless",
    "port": 30001, "transport": "xhttp", "security": "tls",
    "used_defaults": ["port"], "effective": {
        "transport": "xhttp", "security": "tls", "enh": "none",
        "tier": "loopback"},
}

CAPS_OK = {"commands": {
    "server.node.schema": {"supported": True},
    "server.node.create.params": {"supported": True},
}}

FAKE_ARGO_KCTL = r'''#!/usr/bin/env bash
set -uo pipefail
[ -n "${FAKE_ARGO_LOG:-}" ] && printf '%s\n' "$*" >>"$FAKE_ARGO_LOG"
case "${1:-}" in
  capabilities)
    printf '%s\n' '{"ok":true,"code":"OK","message":"caps","data":{"commands":{"tunnel.attach":{"supported":true,"since":1}}}}'
    exit 0 ;;
  tunnels)
    if [[ -n "${FAKE_ARGO_TUNNELS_JSON:-}" ]]; then
      printf '%s\n' "$FAKE_ARGO_TUNNELS_JSON"
    else
      printf '%s\n' '{"ok":true,"data":{"tunnels":[]}}'
    fi
    exit 0 ;;
  tunnel)
    if [[ "${FAKE_ARGO_ATTACH:-ok}" == "fail" ]]; then
      printf '%s\n' '{"ok":true,"code":"OK","message":"attach","data":{"attached":false,"reason":"隧道回源不匹配（模拟）"}}'
      exit 0
    fi
    H="${FAKE_ARGO_ATTACH_HOST:-tunnel.example.com}"
    printf '{"ok":true,"code":"OK","message":"attached","data":{"attached":true,"node":"x-vless01-cdn","project":"xray","tunnel":"default","host":"%s","port":443}}\n' "$H"
    exit 0 ;;
  *)
    printf '%s\n' '{"ok":false,"code":"INVALID_ARGUMENT","message":"unexpected"}'
    exit 2 ;;
esac
'''

DEFAULT_TUNNELS = {"ok": True, "data": {"tunnels": [
    {"name": "default", "mode": "quick", "domain": "tunnel.example.com",
     "state": "running", "running": True, "stale": False,
     "origin": {"host": "127.0.0.1", "port": 18080, "proto": "http"}},
]}}


class _FakeDB:
    def __init__(self):
        self.calls: list[dict] = []

    def audit(self, actor, action, *, target="", result="", ip="", detail=None):
        self.calls.append({"actor": actor, "action": action, "target": target,
                           "result": result, "ip": ip, "detail": detail or {}})

    def q1(self, *a, **k):
        return None

    def q(self, *a, **k):
        return []


class _Auth:
    def authenticate_user(self, req):
        req.ctx["user"] = {"id": 1, "username": "tester", "role": "admin"}
        return req.ctx["user"]

    def check_csrf(self, req):
        return None

    def require_admin(self, req):
        return None


class LoopbackTests(unittest.TestCase):
    def test_xray_forces_tier_loopback_and_records_adjustment(self):
        out, info = cdn_mod.enforce_loopback("xray", XRAY_SCHEMA, {"preset": "4"})
        self.assertEqual(out["tier"], "loopback")
        self.assertTrue(info["ok"])
        self.assertIn("tier=loopback", info["fields"])
        self.assertTrue(any("tier" in a and "loopback" in a
                            for a in info["adjustments"]))

    def test_xray_schema_without_loopback_is_rejected(self):
        schema = copy.deepcopy(XRAY_SCHEMA)
        schema["fields"][-1]["values"] = ["cdn", "nginx"]
        from pcc.util import ApiError
        with self.assertRaises(ApiError) as cm:
            cdn_mod.enforce_loopback("xray", schema, {})
        self.assertEqual(cm.exception.status, 409)
        self.assertEqual(cm.exception.code, "argo_ineligible")

    def test_singbox_sets_cdn_nginx_and_listen_addr(self):
        schema = {
            "supported": True, "kernel": "sing-box", "proto": "vless",
            "fields": [
                {"name": "access_mode", "type": "enum",
                 "values": ["direct", "cdn", "cdn-nginx"], "default": "direct"},
                {"name": "listen_addr", "type": "text", "default": None},
            ]}
        out, info = cdn_mod.enforce_loopback("sing-box", schema, {})
        self.assertEqual(out["access_mode"], "cdn-nginx")
        self.assertEqual(out["listen_addr"], "127.0.0.1")
        self.assertTrue(info["ok"])

    def test_mihomo_sets_listen_addr(self):
        schema = {"supported": True, "kernel": "mihomo", "proto": "vless",
                  "fields": [{"name": "listen_addr", "type": "text",
                              "default": None}]}
        out, info = cdn_mod.enforce_loopback("mihomo", schema, {})
        self.assertEqual(out["listen_addr"], "127.0.0.1")
        self.assertTrue(info["ok"])

    def test_schema_without_loopback_fields_is_unknown_not_fake_true(self):
        schema = {"supported": True, "kernel": "mihomo", "proto": "vless",
                  "fields": [{"name": "port", "type": "port"}]}
        out, info = cdn_mod.enforce_loopback("mihomo", schema, {"port": 20001})
        self.assertEqual(out, {"port": 20001})
        self.assertIsNone(info["ok"])
        self.assertIn("沿用既有 attach 约束", info["source"])


class _Base(unittest.TestCase):
    def setUp(self):
        from pcc.config import CONFIG
        self.CONFIG = CONFIG
        self._role = CONFIG.role
        CONFIG.role = "server"
        self.tmp = tempfile.mkdtemp(prefix="pcc-cdn-")
        self.db = _FakeDB()
        self.calls = []
        self._cap = kernelcli.capabilities
        self._call = kernelcli.call
        kernelcli.capabilities = lambda project, *a, **k: copy.deepcopy(CAPS_OK)
        kernelcli.call = self._fake_kernel
        node_schema.invalidate()
        self._env = {k: os.environ.get(k) for k in
                     ("ARGO_ROOT", "FAKE_ARGO_LOG", "FAKE_ARGO_ATTACH",
                      "FAKE_ARGO_ATTACH_HOST", "FAKE_ARGO_TUNNELS_JSON")}
        for k in self._env:
            os.environ.pop(k, None)
        self.argo_root = os.path.join(self.tmp, "opt-argo")
        self.argo_log = os.path.join(self.tmp, "argo-calls.txt")
        os.environ["ARGO_ROOT"] = os.path.join(self.tmp, "no-argo")
        self.schema = copy.deepcopy(XRAY_SCHEMA)
        from pcc import landing
        self._patches = [
            mock.patch.object(landing, "node_proxy_info", side_effect=self._proxy_info),
            mock.patch.object(landing, "normalize_bind_path", side_effect=self._norm_path),
            mock.patch.object(landing, "register_node_proxy", side_effect=self._register),
            mock.patch.object(landing, "proxy_log_path", side_effect=lambda p: "/proxy/" + "a" * 16),
            mock.patch.object(landing, "status", side_effect=self._landing_status),
            mock.patch.object(landing, "tunnel_origin_port", side_effect=self._origin_port),
        ]
        for p in self._patches:
            p.start()
        self.registered = []
        self.landing_running = True
        self.origin_port = 18080

    def tearDown(self):
        for p in self._patches:
            p.stop()
        from pcc.config import CONFIG
        kernelcli.capabilities = self._cap
        kernelcli.call = self._call
        node_schema.invalidate()
        CONFIG.role = self._role
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    # ---- landing 桩 ----------------------------------------------------
    def _proxy_info(self, project, node, fallback=None):
        return {"path": "/opaque-path-123", "port": 30001, "scheme": "http",
                "sni": "", "source": "receipt", "tls_cert": "", "reason": ""}

    def _norm_path(self, path):
        return path if path and path != "/" else ""

    def _register(self, db, **kw):
        self.registered.append(kw)
        return {"ok": True}

    def _landing_status(self, db):
        return {"running": self.landing_running, "port": self.origin_port}

    def _origin_port(self, name="default"):
        return self.origin_port, ""

    # ---- 内核桩 --------------------------------------------------------
    def _fake_kernel(self, project, *args, **kw):
        self.calls.append((project, tuple(args), kw))
        if "schema" in args:
            return {"ok": True, "code": "OK", "message": "ok",
                    "data": copy.deepcopy(self.schema)}
        return {"ok": True, "code": "OK", "message": "created",
                "data": copy.deepcopy(CREATED)}

    def created_params(self) -> dict:
        for project, args, kw in self.calls:
            if "create" in args:
                i = args.index("--params")
                return json.loads(args[i + 1])
        return {}

    def kernel_created(self) -> bool:
        return any("create" in c[1] and "schema" not in c[1] for c in self.calls)

    def install_fake_argo(self, *, tunnels=None, attach="ok"):
        os.makedirs(self.argo_root, exist_ok=True)
        path = os.path.join(self.argo_root, "kctl.sh")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(FAKE_ARGO_KCTL)
        os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR | stat.S_IRUSR)
        os.environ["ARGO_ROOT"] = self.argo_root
        os.environ["FAKE_ARGO_LOG"] = self.argo_log
        os.environ["FAKE_ARGO_ATTACH"] = attach
        os.environ["FAKE_ARGO_TUNNELS_JSON"] = json.dumps(
            tunnels if tunnels is not None else DEFAULT_TUNNELS)

    def argo_calls(self) -> list[str]:
        if not os.path.exists(self.argo_log):
            return []
        with open(self.argo_log, encoding="utf-8") as fh:
            return [ln.rstrip("\n") for ln in fh if ln.strip()]

    def call(self, body):
        from pcc import api_install
        from pcc.util import ApiError
        from pcc.web import App, Request, Router
        ctx = type("Ctx", (), {"db": self.db, "hub": None, "reg": None,
                               "cfg": None, "probes": {}})()
        router = Router()
        api_install.register(router, ctx)
        app = App(router, None)
        app.auth = _Auth()
        req = Request()
        req.method = "POST"
        req.path = "/api/nodes/create"
        req.query = {}
        req.body = json.dumps(body).encode("utf-8")
        req.headers = {"content-type": "application/json"}
        req.ctx = {"user": {"username": "tester", "role": "admin"}, "csrf": True}
        req.client_ip = "127.0.0.1"
        try:
            resp = app.handle(req)
        except ApiError as e:
            return getattr(e, "status", 500), {
                "error": {"code": e.code, "message": e.message, "detail": e.detail}}
        return getattr(resp, "status", 200), resp.body


class CdnCreateTests(_Base):
    def test_argo_success_shared_service_closed_loop(self):
        self.install_fake_argo()
        status, body = self.call({
            "project": "xray", "proto": "vless",
            "params": {"preset": "4"},
            "cdn": {"mode": "argo", "host": "tunnel.example.com"}})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["node"], "x-vless01-cdn")
        self.assertTrue(self.kernel_created())
        self.assertEqual(self.created_params().get("tier"), "loopback")
        self.assertNotIn("cdn", self.created_params(), "cdn 不得作为内核参数提交")
        cdn = body["cdn"]
        self.assertEqual(cdn["requested"], "argo")
        self.assertEqual(cdn["mode"], "argo")
        self.assertTrue(cdn["applied"])
        self.assertFalse(cdn["degraded"])
        self.assertEqual(cdn["reason"], "")
        self.assertEqual(cdn["tunnel"]["name"], "default")
        self.assertEqual(cdn["tunnel"]["domain"], "tunnel.example.com")
        self.assertTrue(cdn["tunnel"]["running"])
        self.assertEqual(cdn["node"]["key"], "x-vless01-cdn")
        self.assertTrue(cdn["node"]["loopback"])
        self.assertTrue(cdn["landing"]["registered"])
        self.assertTrue(cdn["landing"]["ready"])
        self.assertTrue(cdn["attach"]["ok"])
        self.assertTrue(body["argo"]["ready"], "兼容旧 attach_argo 回执")
        attach_calls = [c for c in self.argo_calls() if c.startswith("tunnel attach")]
        self.assertEqual(len(attach_calls), 1, self.argo_calls())
        self.assertIn("--node x-vless01-cdn", attach_calls[0])
        self.assertIn("--project xray", attach_calls[0])
        self.assertEqual(len(self.registered), 1)
        self.assertEqual(self.registered[0]["port"], 30001)
        self.assertEqual(self.registered[0]["host"], "tunnel.example.com")

    def test_argo_ineligible_reality_rejected_409_before_any_create(self):
        self.install_fake_argo()
        status, body = self.call({
            "project": "xray", "proto": "vless",
            "params": {"preset": "6"},
            "cdn": {"mode": "argo", "host": "tunnel.example.com"}})
        self.assertEqual(status, 409, body)
        self.assertEqual(body["error"]["code"], "argo_ineligible")
        self.assertIn("Reality", body["error"]["detail"]["reason"])
        self.assertFalse(self.kernel_created())
        self.assertEqual(self.argo_calls(), [])
        self.assertTrue(any(c["result"] == "ineligible" for c in self.db.calls))

    def test_ineligible_rejected_even_with_fallback_skip(self):
        self.install_fake_argo()
        status, body = self.call({
            "project": "xray", "proto": "vless",
            "params": {"preset": "6"},
            "cdn": {"mode": "argo", "host": "tunnel.example.com",
                    "fallback": "skip"}})
        self.assertEqual(status, 409, body)
        self.assertEqual(body["error"]["code"], "argo_ineligible")
        self.assertFalse(self.kernel_created())

    def test_argo_missing_fail_rejects_before_create(self):
        status, body = self.call({
            "project": "xray", "proto": "vless",
            "params": {"preset": "4", "path": "/secret-entry-xyz"},
            "cdn": {"mode": "argo", "host": "tunnel.example.com"}})
        self.assertEqual(status, 409, body)
        self.assertEqual(body["error"]["code"], "cdn_unavailable")
        self.assertIn("Argo 未安装", body["error"]["message"])
        self.assertFalse(self.kernel_created())
        self.assertNotIn("secret-entry-xyz", json.dumps(
            [c["detail"] for c in self.db.calls], ensure_ascii=False),
            "path 是入口口令，拒绝时的审计也不得留明文")

    def test_argo_missing_fallback_skip_creates_loopback_node_degraded(self):
        status, body = self.call({
            "project": "xray", "proto": "vless",
            "params": {"preset": "4"},
            "cdn": {"mode": "argo", "host": "tunnel.example.com",
                    "fallback": "skip"}})
        self.assertEqual(status, 200, body)
        self.assertTrue(self.kernel_created())
        self.assertEqual(self.created_params().get("tier"), "loopback")
        cdn = body["cdn"]
        self.assertFalse(cdn["applied"])
        self.assertTrue(cdn["degraded"])
        self.assertEqual(cdn["mode"], "none")
        self.assertEqual(cdn["requested"], "argo")
        self.assertIn("skip", cdn["reason"])
        self.assertIn("Argo 未安装", cdn["reason"])
        self.assertFalse(cdn["attach"]["ok"])
        self.assertEqual(self.registered, [])

    def test_no_running_tunnel_fail_then_skip(self):
        self.install_fake_argo(tunnels={"ok": True, "data": {"tunnels": []}})
        status, body = self.call({
            "project": "xray", "proto": "vless",
            "params": {"preset": "4"},
            "cdn": {"mode": "argo", "host": "tunnel.example.com"}})
        self.assertEqual(status, 409, body)
        self.assertEqual(body["error"]["code"], "cdn_unavailable")
        self.assertIn("没有名为 default 的隧道", body["error"]["message"])
        self.assertFalse(self.kernel_created())
        status, body = self.call({
            "project": "xray", "proto": "vless",
            "params": {"preset": "4"},
            "cdn": {"mode": "argo", "host": "tunnel.example.com",
                    "fallback": "skip"}})
        self.assertEqual(status, 200, body)
        self.assertTrue(body["cdn"]["degraded"])
        self.assertFalse(body["cdn"]["applied"])
        self.assertTrue(self.kernel_created())

    def test_attach_failure_fail_mode_is_409_with_node_created_and_receipt(self):
        self.install_fake_argo(attach="fail")
        status, body = self.call({
            "project": "xray", "proto": "vless",
            "params": {"preset": "4"},
            "cdn": {"mode": "argo", "host": "tunnel.example.com"}})
        self.assertEqual(status, 409, body)
        self.assertEqual(body["error"]["code"], "cdn_not_applied")
        detail = body["error"]["detail"]
        self.assertTrue(detail["node_created"])
        self.assertEqual(detail["node"], "x-vless01-cdn")
        cdn = detail["cdn"]
        self.assertFalse(cdn["applied"])
        self.assertTrue(cdn["degraded"])
        self.assertFalse(cdn["attach"]["ok"])
        self.assertIn("模拟", cdn["reason"])
        self.assertFalse(cdn["landing"]["registered"])
        self.assertTrue(self.kernel_created())
        self.assertTrue(any(c["result"] == "cdn_not_applied"
                            for c in self.db.calls))

    def test_attach_failure_fallback_skip_returns_degraded_success(self):
        self.install_fake_argo(attach="fail")
        status, body = self.call({
            "project": "xray", "proto": "vless",
            "params": {"preset": "4"},
            "cdn": {"mode": "argo", "host": "tunnel.example.com",
                    "fallback": "skip"}})
        self.assertEqual(status, 200, body)
        cdn = body["cdn"]
        self.assertFalse(cdn["applied"])
        self.assertTrue(cdn["degraded"])
        self.assertEqual(cdn["mode"], "argo")
        self.assertFalse(cdn["attach"]["ok"])
        self.assertTrue(self.kernel_created())

    def test_attach_host_mismatch_is_not_applied(self):
        self.install_fake_argo()
        os.environ["FAKE_ARGO_ATTACH_HOST"] = "other.example.com"
        status, body = self.call({
            "project": "xray", "proto": "vless",
            "params": {"preset": "4"},
            "cdn": {"mode": "argo", "host": "tunnel.example.com",
                    "fallback": "skip"}})
        self.assertEqual(status, 200, body)
        self.assertFalse(body["cdn"]["applied"])
        self.assertTrue(body["cdn"]["degraded"])
        self.assertFalse(body["cdn"]["attach"]["ok"])
        self.assertIn("other.example.com", body["cdn"]["attach"]["reason"])

    def test_landing_not_ready_is_applied_false(self):
        self.install_fake_argo()
        self.landing_running = False
        status, body = self.call({
            "project": "xray", "proto": "vless",
            "params": {"preset": "4"},
            "cdn": {"mode": "argo", "host": "tunnel.example.com"}})
        self.assertEqual(status, 409, body)
        self.assertEqual(body["error"]["code"], "cdn_not_applied")
        cdn = body["error"]["detail"]["cdn"]
        self.assertFalse(cdn["applied"])
        self.assertTrue(cdn["attach"]["ok"])
        self.assertTrue(cdn["landing"]["registered"])
        self.assertFalse(cdn["landing"]["ready"])
        self.assertIn("landing", cdn["reason"])

    def test_cdn_none_is_direct_and_never_calls_argo(self):
        self.install_fake_argo()
        status, body = self.call({
            "project": "xray", "proto": "vless",
            "params": {"preset": "4"}, "cdn": "none"})
        self.assertEqual(status, 200, body)
        self.assertTrue(self.kernel_created())
        self.assertNotIn("tier", self.created_params(),
                         "none 不应擅自改用户监听档位")
        self.assertEqual(self.argo_calls(), [])
        cdn = body["cdn"]
        self.assertFalse(cdn["applied"])
        self.assertFalse(cdn["degraded"])
        self.assertEqual(cdn["requested"], "none")
        self.assertEqual(cdn["mode"], "none")
        self.assertIn("直连", cdn["reason"])

    def test_cdn_nginx_explicit_unsupported_with_hint(self):
        status, body = self.call({
            "project": "xray", "proto": "vless",
            "params": {"preset": "4"}, "cdn": {"mode": "nginx"}})
        self.assertEqual(status, 409, body)
        self.assertEqual(body["error"]["code"], "unsupported")
        self.assertIn("install-preset.sh --cdn nginx", body["error"]["message"])
        self.assertFalse(self.kernel_created())

    def test_cdn_auto_readonly_selects_running_tunnel_and_derives_host(self):
        self.install_fake_argo()
        status, body = self.call({
            "project": "xray", "proto": "vless",
            "params": {"preset": "4"}, "cdn": {"mode": "auto"}})
        self.assertEqual(status, 200, body)
        cdn = body["cdn"]
        self.assertEqual(cdn["mode"], "argo")
        self.assertEqual(cdn["tunnel"]["name"], "default")
        self.assertEqual(cdn["tunnel"]["domain"], "tunnel.example.com")
        self.assertTrue(cdn["applied"])
        calls = self.argo_calls()
        self.assertTrue(any(c.startswith("tunnels list") for c in calls))
        self.assertTrue(any(c.startswith("tunnel attach") for c in calls))
        for forbidden in ("login", "create", "start", "stop"):
            self.assertFalse(any(forbidden in c for c in calls),
                             f"auto 不得调用 {forbidden}: {calls}")

    def test_cdn_auto_not_ready_fail_rejects_or_skip_degrades_direct(self):
        status, body = self.call({
            "project": "xray", "proto": "vless",
            "params": {"preset": "4"}, "cdn": {"mode": "auto"}})
        self.assertEqual(status, 409, body)
        self.assertEqual(body["error"]["code"], "cdn_unavailable")
        self.assertFalse(self.kernel_created())
        status, body = self.call({
            "project": "xray", "proto": "vless",
            "params": {"preset": "4"},
            "cdn": {"mode": "auto", "fallback": "skip"}})
        self.assertEqual(status, 200, body)
        self.assertTrue(self.kernel_created())
        self.assertNotIn("tier", self.created_params(),
                         "auto 探测失败按直连创建，不假装备成回源")
        self.assertTrue(body["cdn"]["degraded"])
        self.assertEqual(body["cdn"]["mode"], "none")

    def test_create_tunnel_flag_is_explicitly_unsupported(self):
        self.install_fake_argo()
        status, body = self.call({
            "project": "xray", "proto": "vless",
            "params": {"preset": "4"},
            "cdn": {"mode": "argo", "host": "tunnel.example.com",
                    "create_tunnel": True}})
        self.assertEqual(status, 409, body)
        self.assertEqual(body["error"]["code"], "unsupported")
        self.assertIn("create-tunnel", body["error"]["message"])
        self.assertFalse(self.kernel_created())
        self.assertEqual(self.argo_calls(), [])

    def test_cdn_and_attach_argo_are_mutually_exclusive(self):
        self.install_fake_argo()
        status, body = self.call({
            "project": "xray", "proto": "vless",
            "params": {"preset": "4"},
            "attach_argo": {"host": "tunnel.example.com"},
            "cdn": {"mode": "argo", "host": "tunnel.example.com"}})
        self.assertEqual(status, 400, body)
        self.assertEqual(body["error"]["code"], "invalid_argument")
        self.assertFalse(self.kernel_created())

    def test_bad_cdn_mode_or_fallback_is_400(self):
        for bad in ({"mode": "bogus"}, {"mode": "argo", "fallback": "maybe"},
                    {"mode": "argo", "host": "http://bad.example.com"},
                    {"mode": "argo", "tunnel": "bad name!"}):
            status, body = self.call({
                "project": "xray", "proto": "vless",
                "params": {"preset": "4"}, "cdn": bad})
            self.assertEqual(status, 400, body)
            self.assertEqual(body["error"]["code"], "invalid_argument")
            self.assertFalse(self.kernel_created())

    def test_client_role_rejected(self):
        from pcc.config import CONFIG
        CONFIG.role = "client"
        self.install_fake_argo()
        status, body = self.call({
            "project": "xray", "proto": "vless",
            "params": {"preset": "4"},
            "cdn": {"mode": "argo", "host": "tunnel.example.com"}})
        self.assertEqual(status, 403, body)
        self.assertEqual(body["error"]["code"], "role_mismatch")
        self.assertFalse(self.kernel_created())


class CdnDryRunTests(_Base):
    def test_dry_run_cdn_argo_shows_plan_without_kernel_create(self):
        from pcc.services import nodes as nd
        self.install_fake_argo()
        ctx = type("Ctx", (), {"db": self.db})()
        with mock.patch.object(node_schema, "get", return_value=copy.deepcopy(XRAY_SCHEMA)), \
                mock.patch.object(node_schema, "create",
                                  side_effect=AssertionError("dry-run 不得建节点")):
            data = nd.create(ctx, "xray", "vless", {"preset": "4"},
                             cdn={"mode": "argo", "host": "tunnel.example.com"},
                             dry_run=True)
        self.assertTrue(data["dry_run"])
        self.assertFalse(data["cdn"]["applied"])
        self.assertEqual(data["cdn"]["mode"], "argo")
        self.assertEqual(data["cdn"]["would_attach"],
                         {"tunnel": "default", "host": "tunnel.example.com"})
        self.assertEqual(data["params"].get("tier"), "loopback")
        self.assertFalse(self.kernel_created())


class CliCdnTests(_Base):
    def _ns(self, argv):
        from pcc import cli
        return cli._build_parser().parse_args(argv)

    def test_cli_node_create_passes_cdn_options_to_shared_service(self):
        from pcc import cli
        ns = self._ns(["node", "create", "--kernel", "xray", "--proto", "vless",
                       "--param", "preset=4", "--cdn", "argo",
                       "--tunnel", "home", "--host", "t.example.com",
                       "--cdn-fallback", "skip"])
        g = {"dry_run": False, "json": True, "quiet": True}
        fake = {"ok": True, "node": "n1", "cdn": {"applied": True}}
        with mock.patch.object(cli, "_require_root"), \
                mock.patch.object(cli, "_ctx", return_value=object()), \
                mock.patch("pcc.services.nodes.create", return_value=fake) as call:
            data, code = cli._cmd_node_create(ns, g)
        self.assertEqual(code, 0)
        kwargs = call.call_args.kwargs
        self.assertEqual(kwargs["cdn"], {
            "mode": "argo", "fallback": "skip", "tunnel": "home",
            "host": "t.example.com"})
        self.assertIsNone(kwargs["attach_argo"])
        self.assertEqual(kwargs["actor"], "cli")

    def test_cli_cdn_none_rejects_host_or_tunnel(self):
        from pcc import cli
        from pcc.services.errors import ServiceError
        ns = self._ns(["node", "create", "--kernel", "xray", "--proto", "vless",
                       "--cdn", "none", "--host", "x.example.com"])
        with self.assertRaises(ServiceError) as cm:
            cli._cmd_node_create(ns, {"dry_run": False, "json": True, "quiet": True})
        self.assertEqual(cm.exception.exit_code, 2)
        self.assertEqual(cm.exception.code, "INVALID_ARGUMENT")

    def test_cli_cdn_fallback_without_cdn_is_exit_2(self):
        from pcc import cli
        from pcc.services.errors import ServiceError
        ns = self._ns(["node", "create", "--kernel", "xray", "--proto", "vless",
                       "--cdn-fallback", "skip"])
        with self.assertRaises(ServiceError) as cm:
            cli._cmd_node_create(ns, {"dry_run": False, "json": True, "quiet": True})
        self.assertEqual(cm.exception.exit_code, 2)


class CliCdnSubprocessTests(unittest.TestCase):
    """真实子进程 CLI：假内核 + 无 Argo 的 fallback skip；nginx 预检拒绝。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-cdn-cli-")
        self.env = os.environ.copy()
        self.env.update({
            "PCC_ROLE": "server",
            "PCC_DATA_DIR": os.path.join(self.tmp, "data"),
            "PCC_ETC_DIR": os.path.join(self.tmp, "etc"),
            "PCC_STATE_DIR": os.path.join(self.tmp, "data", "state"),
            "PCC_ROOT": ROOT,
            "PCC_WEB_DIST": os.path.join(self.tmp, "web", "dist"),
            "PCC_INSTALL_SH": "",
            "PCC_CLI_ALLOW_NONROOT": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
            "ARGO_ROOT": os.path.join(self.tmp, "no-argo"),
            "FAKE_KERNEL_SCHEMA": json.dumps(XRAY_SCHEMA),
            "FAKE_KERNEL_LOG": os.path.join(self.tmp, "kernel-calls.txt"),
        })
        for k in ("PCC_ENV_FILE", "PCC_LOCK_DIR", "PCC_MANIFESTS",
                  "PCC_CTL_ROLE", "PCC_KERNEL_XRAY_KCTL"):
            self.env.pop(k, None)
        self.kctl = os.path.join(self.tmp, "kctl.sh")
        with open(self.kctl, "w", encoding="utf-8") as fh:
            fh.write(
                "#!/usr/bin/env bash\n"
                "set -uo pipefail\n"
                "[[ -n \"${FAKE_KERNEL_LOG:-}\" ]] && printf '%s\\n' \"$*\" >>\"$FAKE_KERNEL_LOG\"\n"
                "case \"${1:-}\" in\n"
                "  capabilities) printf '%s\\n' '{\"ok\":true,\"code\":\"OK\",\"data\":{\"commands\":{\"server.node.schema\":{\"supported\":true},\"server.node.create.params\":{\"supported\":true}}}}'; exit 0 ;;\n"
                "  server)\n"
                "    if [[ \"${3:-}\" == schema ]]; then printf '{\"ok\":true,\"code\":\"OK\",\"data\":%s}\\n' \"$FAKE_KERNEL_SCHEMA\"; exit 0; fi\n"
                "    if [[ \"${3:-}\" == create ]]; then printf '%s\\n' '{\"ok\":true,\"code\":\"OK\",\"message\":\"created\",\"data\":{\"node\":\"x-vless01-cdn\",\"port\":30001,\"transport\":\"xhttp\",\"security\":\"tls\",\"effective\":{\"tier\":\"loopback\"}}}'; exit 0; fi ;;\n"
                "esac\n"
                "printf '%s\\n' '{\"ok\":false,\"code\":\"UNSUPPORTED\",\"message\":\"unexpected\"}'; exit 3\n")
        os.chmod(self.kctl, os.stat(self.kctl).st_mode | stat.S_IXUSR)
        self.env["PCC_KERNEL_XRAY_KCTL"] = self.kctl

    def run_cli(self, args):
        import subprocess
        return subprocess.run(
            [sys.executable, os.path.join(SERVER, "pcc", "cli.py")] + list(args),
            input="", capture_output=True, text=True,
            env=self.env, timeout=60)

    def _json(self, proc):
        lines = [l for l in proc.stdout.splitlines() if l.strip()]
        self.assertEqual(len(lines), 1, proc.stdout + proc.stderr)
        return json.loads(lines[0])

    def test_cli_cdn_argo_fallback_skip_with_fake_kernel(self):
        proc = self.run_cli(["--json", "node", "create", "--kernel", "xray",
                             "--proto", "vless", "--param", "preset=4",
                             "--cdn=argo", "--host=tunnel.example.com",
                             "--cdn-fallback=skip"])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        doc = self._json(proc)
        data = doc["data"]
        self.assertEqual(data["node"], "x-vless01-cdn")
        cdn = data["cdn"]
        self.assertEqual(cdn["requested"], "argo")
        self.assertEqual(cdn["mode"], "none")
        self.assertFalse(cdn["applied"])
        self.assertTrue(cdn["degraded"])
        self.assertIn("skip", cdn["reason"])
        self.assertTrue(data["client"].get("omitted"),
                        "默认回执只给 omitted，不带客户端凭据内容")
        self.assertNotIn("uuid", json.dumps(data["client"], ensure_ascii=False))
        with open(self.env["FAKE_KERNEL_LOG"], encoding="utf-8") as fh:
            log = fh.read()
        create_lines = [l for l in log.splitlines() if " create " in l]
        self.assertTrue(create_lines, log)
        self.assertIn('"tier": "loopback"', create_lines[-1])

    def test_cli_cdn_nginx_is_exit_3_without_kernel_call(self):
        proc = self.run_cli(["--json", "node", "create", "--kernel", "xray",
                             "--proto", "vless", "--cdn", "nginx"])
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        doc = self._json(proc)
        self.assertFalse(doc["ok"])
        self.assertEqual(doc["code"], "UNSUPPORTED")
        self.assertIn("install-preset.sh --cdn nginx", doc["message"])
        self.assertFalse(os.path.exists(self.env["FAKE_KERNEL_LOG"]),
                         "nginx 预检拒绝前不应调用内核")

    def test_cli_invalid_cdn_choice_is_exit_2(self):
        proc = self.run_cli(["--json", "node", "create", "--kernel", "xray",
                             "--proto", "vless", "--cdn", "bogus"])
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertEqual(self._json(proc)["code"], "INVALID_ARGUMENT")


if __name__ == "__main__":
    unittest.main()
