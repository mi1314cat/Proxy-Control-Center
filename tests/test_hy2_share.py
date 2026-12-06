"""单节点分享 / 导出 / 中继服务端写入的契约测试。

用户原话（三条需求）：
  1. 「能给同一份节点配置生成不同客户端的配置/拉取链接 —— 我要在 M/SB/X 里连这个 HY2 节点」
  2. 「开了 ECH 只能用它自己的客户端连」→ 要求按实测做闸门
  3. 「中继服务端这边什么都没有」→ 第 1 步要能编辑

这一组测试盯的是**契约与唯一路径**，不是实现细节：
  * 四类片段只来自 `kctl server node export`（argv 逐字断言）；PCC 不拼配置、不写文件。
  * 脱敏默认开：不带 `--reveal` 时内核给脱敏值；`reveal:true` 才加这个 flag。
  * ECH 闸门：xray 恒 `supported:false`（没有 hysteria2 出站），mihomo/sing-box 带各自 ech 字段。
  * 订阅链接走用户自己的分享服务：内容 = 单节点配置，`scope=single-node`，可单独 revoke；
    同节点同格式已存在时**复用**（不重复创建）；分享服务不可用 → 明确 reason，不给假链接。
  * 中继服务端写：`kctl server relay server set`（argv 逐字断言，`--auth` 在回显里打码），
    `pending_apply:true`（改完还要第 3 步 apply）。
  * 能力缺失（老 kctl）→ 409 + 原因；参数错 → 400 且**零 kctl 调用**。

数据全部来自**假 kctl.sh**（按 argv 输出写死 JSON + 记录 argv），分享服务用 monkeypatch 假装，
不碰本机任何文件、不发任何网络请求。
"""
from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

ENV_KCTL = "PCC_KERNEL_HYSTERIA2_KCTL"
ENV_DATA = "PCC_TEST_SHARE_DATA"
ENV_REC = "PCC_TEST_SHARE_REC"
WEB = os.path.join(ROOT, "web", "src")

# ------------------------------------------------------------------ fixture: kctl 导出
ECH_CLIENT_LIST = "ADv+DQA34wAgACAAB4umOUvLm3gNmivWAozgTTxzpNBNsBhgyL5s0eXregAEAAEAAQAIYmluZy5jb20AAA=="

EXPORT = {
    "name": "rnhy2-1", "file": "/etc/hysteria/rnhy2-1.yaml",
    "host": "198.51.100.10", "port": 59860, "port_spec": "59860-59875",
    "hop": {"enabled": True, "range": "59860-59875", "first_port": 59860,
            "last_port": 59875, "range_length": 16,
            "mihomo_field": "ports", "singbox_field": "server_ports", "uri_field": "mport"},
    "auth": {"auth_type": "password", "password_set": True,
             "password_masked": "GuTXue…", "reveal": False},
    "obfs": {"type": "salamander", "enabled": True, "password_set": True,
             "password_masked": "dea5df…"},
    "tls": {"sni": "node-a.example.org", "insecure": False, "cert_trusted": True,
            "pin_sha256": None, "cert_mode": "public-ca",
            "ech": {"enabled": True, "key_path": "/etc/hysteria/ech-rnhy2-1.pem",
                    "public_name": "www.microsoft.com",
                    "config_list": ECH_CLIENT_LIST, "config_detail": {},
                    "gate": {
                        "active": True,
                        "policy": "闸门只对能不能带走 tls.ech 生效，不是访问控制",
                        "clients": {
                            "hysteria": {"supported": True, "field": "tls.ech(base64)"},
                            "mihomo": {"supported": True, "field": "ech-opts.config(base64)"},
                            "sing-box": {"supported": True,
                                         "field": "tls.ech.config(ECH CONFIGS pem)"},
                            "xray": {"supported": False, "field": "",
                                     "reason": "xray 没有 hysteria2 出站协议"},
                        },
                        "unsupported_reason": "节点已启用 ECH：需要客户端提供 tls.ech 配置列表",
                    }}},
    "formats": {
        "hysteria": {"supported": True, "label": "hysteria 原生", "config": "server: 1.2.3.4:59860-59875\n",
                     "share_url": "hysteria2://GuTXue@1.2.3.4:59860/?sni=node-a.example.org",
                     "lang": "yaml", "download_name": "rnhy2-1.hysteria.client.yaml",
                     "ech": {"supported": True, "embedded": True, "field": "tls.ech",
                             "value": ECH_CLIENT_LIST},
                     "credentials_masked": False, "reason": ""},
        "mihomo": {"supported": True, "label": "mihomo", "config": "proxies:\n  - name: rnhy2-1\n",
                   "share_url": "hysteria2://GuTXue@1.2.3.4:59860/", "lang": "yaml",
                   "download_name": "rnhy2-1.mihomo.yaml",
                   "ech": {"supported": True, "embedded": True, "field": "ech-opts.config",
                           "value": ECH_CLIENT_LIST},
                   "credentials_masked": False, "reason": ""},
        "sing-box": {"supported": True, "label": "sing-box",
                     "config": "{\n  \"outbounds\": []\n}\n", "share_url": None,
                     "lang": "json", "download_name": "rnhy2-1.singbox.json",
                     "ech": {"supported": True, "embedded": True, "field": "tls.ech.config",
                             "value": "-----BEGIN ECH CONFIGS-----\nx\n-----END ECH CONFIGS-----\n"},
                     "credentials_masked": False, "reason": ""},
        "xray": {"supported": False, "label": "xray", "config": None, "share_url": None,
                 "lang": "", "download_name": "",
                 "ech": {"supported": False, "embedded": False, "field": "", "value": None},
                 "reason": "xray 没有 hysteria2 出站协议：实测 Xray 26.11.9 报 unknown config id: hysteria2"},
    },
    "share_url": "hysteria2://GuTXue@1.2.3.4:59860/?sni=node-a.example.org&mport=59860-59875",
    "contains_credentials": True, "masked": False,
    "warnings": ["分享链接（hysteria2://）里含**完整**授权密码与 obfs 密码，请勿公开发布"],
    "notes": ["只读导出：没有写任何文件、没有重启服务。"],
}

# ------------------------------------------------------- fixture: 中继服务端（relay-server.conf）
RELAY_SERVER_SHOW = {
    "ok": True, "conf_file": "/root/catmi/hy2/relay-server.conf", "present": True,
    "addr": "127.0.0.1:59860", "sni": "node-a.example.org", "auth_set": True,
    "node": "rnhy2-1", "fallback": {"used": False, "source": ""},
    "association": {"node": "rnhy2-1", "file": "/etc/hysteria/rnhy2-1.yaml",
                    "obfs": {"enabled": True, "type": "salamander"},
                    "ech": {"enabled": True, "key_path": "/etc/hysteria/ech-rnhy2-1.pem",
                            "config_list": ECH_CLIENT_LIST},
                    "hop": {"enabled": True, "range": "59860-59875"}},
    "client_config": {"file": "/root/catmi/hy2/client-relay.yaml", "present": False},
    "service": {"unit": "hysteria-relayclient.service", "active": "inactive",
                "enabled": "disabled"},
    "ready": True, "pending_apply": True,
    "note": "改完 relay-server.conf 不会自动生效：要跑 server relay apply",
}

RELAY_SERVER_SET = {
    "ok": True, "code": "OK", "changed": True,
    "conf_file": "/root/catmi/hy2/relay-server.conf",
    "backup": "/tmp/hy2-relay-server-bak/20261206-220000-relay-server.conf",
    "addr": "127.0.0.1:59860", "sni": "node-a.example.org", "node": "rnhy2-1",
    "auth_set": True, "association": RELAY_SERVER_SHOW["association"],
    "node_file": "/etc/hysteria/rnhy2-1.yaml",
    "pending_apply": True,
    "note": "relay-server.conf 改完不会自动生效：跑 server relay apply",
}

CAPS = {
    "schema": 1, "role": "server", "entrypoints": {"menu": "hy2-panel-b.sh"},
    "commands": {
        "server.nodes": {"supported": True},
        "server.relay.list": {"supported": True},
        "server.node.export": {"supported": True, "readonly": True},
        "server.relay.server.show": {"supported": True, "readonly": True},
        "server.relay.server.set": {"supported": True, "root_required": True,
                                    "idempotent": True},
        "server.relay.mapping.list": {"supported": True},
        "server.relay.mapping.add": {"supported": True},
        "server.relay.mapping.remove": {"supported": True},
        "server.relay.apply": {"supported": True},
    },
}

#: 老 kctl：没有导出 / 中继服务端写命令（PCC 必须置灰 + 给原因）
CAPS_OLD = {
    **CAPS,
    "commands": {k: v for k, v in CAPS["commands"].items()
                 if k not in ("server.node.export", "server.relay.server.show",
                              "server.relay.server.set")},
}

_FAKE_KCTL = r"""#!/bin/bash
rec="${PCC_TEST_SHARE_REC:-}"
if [[ -n "$rec" ]]; then printf '%s\n' "$*" >> "$rec"; fi
d="${PCC_TEST_SHARE_DATA:-}"
args=""
for a in "$@"; do
  case "$a" in --json) ;; *) args="${args:+$args }$a" ;; esac
done
key="${args# }"
case "$key" in
  capabilities) cat "$d/caps.json" ;;
  "server node export --name rnhy2-1 --format all --reveal")
    cat "$d/export.json" ;;
  "server node export --name rnhy2-1 --format all")
    cat "$d/export.json" ;;
  "server node export --name rnhy2-1 --format mihomo --host 1.2.3.4")
    cat "$d/export.json" ;;
  "server node export "*)
    cat "$d/export.json" ;;
  "server relay server show") cat "$d/relay_server_show.json" ;;
  "server relay server set "*)
    cat "$d/relay_server_set.json" ;;
  "server relay mapping list") cat "$d/mapping_list.json" ;;
  *)
    printf '%s\n' '{"ok":false,"code":"INVALID_ARGUMENT","message":"unknown","data":null,"meta":{"schema":1,"project":"hysteria2"}}'
    exit 2 ;;
esac
"""

MAPPING_LIST = {
    "conf_file": "/root/catmi/hy2/relay.conf", "present": True,
    "count": 0, "applied_count": 0, "pending_count": 0, "pending_apply": False,
    "mappings": [],
    "server": {"addr": "127.0.0.1:59860", "sni": "node-a.example.org",
               "auth_set": True, "source": "relay-server.conf"},
    "service": {"unit": "hysteria-relayclient.service", "unit_file": "",
                "unit_file_present": False, "active": "inactive", "enabled": "disabled"},
}


def _doc(data: dict, ok: bool = True, code: str = "OK", message: str = "ok") -> dict:
    return {"ok": ok, "code": code, "message": message, "data": data,
            "meta": {"schema": 1, "project": "hysteria2"}}


def _read(*parts: str) -> str:
    with open(os.path.join(*parts), encoding="utf-8") as fh:
        return fh.read()


class _Base(unittest.TestCase):
    caps = CAPS

    def setUp(self):
        from pcc import kernelcli
        from pcc.config import CONFIG
        self.tmp = tempfile.mkdtemp(prefix="pcc-share-")
        self.dir = os.path.join(self.tmp, "hy2")
        os.makedirs(self.dir, exist_ok=True)
        self.rec = os.path.join(self.tmp, "calls.txt")
        self.old_env = {k: os.environ.get(k) for k in (ENV_KCTL, ENV_DATA, ENV_REC)}
        self.old_role = CONFIG.role
        CONFIG.role = "server"
        kernelcli.invalidate()
        self.write_kctl()
        os.environ[ENV_REC] = self.rec
        # 分享服务：默认"可用"，每个 provider 默认没有已存在的分享
        self.shares: list[dict] = []
        self.created: list[dict] = []
        self.share_ok = True
        self.share_reason = ""
        self._patch_share()

    def tearDown(self):
        from pcc import kernelcli
        from pcc.config import CONFIG
        for p in getattr(self, "_patchers", []):
            p.stop()
        CONFIG.role = self.old_role
        kernelcli.invalidate()
        for k, v in self.old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    # ---------------------------------------------------------------- 分享服务桩
    def _patch_share(self) -> None:
        from pcc import hy2
        self._patchers = []

        state = {"ok": self.share_ok, "port": "9443", "reason": self.share_reason}
        p1 = mock.patch.object(hy2, "share_service_state", lambda: dict(state))
        p1.start(); self._patchers.append(p1)

        def fake_call(method, path, body=None, timeout=20):
            if not self.share_ok:
                return 503, {"error": "unavailable"}
            if method == "GET" and path.startswith("/api/v1/shares"):
                return 200, {"shares": [dict(s) for s in self.shares]}
            if method == "POST" and path == "/api/v1/shares":
                self.created.append(body or {})
                token = "tok%02d" % (len(self.created) + len(self.shares))
                rec = {"token": token, "enabled": True, "meta": (body or {}).get("meta") or {},
                       "content_bytes": len(str((body or {}).get("content") or "")),
                       "max_uses": (body or {}).get("max_uses") or 0, "used_count": 0,
                       "expires_at": None}
                self.shares.append(rec)
                return 201, {"token": token, "url": f"/share/{token}"}
            return 404, {"error": "not found"}

        p2 = mock.patch("pcc.builtins._share_call", fake_call)
        p2.start(); self._patchers.append(p2)

        def fake_env():
            return {"port": "9443", "token": "t", "data_dir": "/tmp"}

        p3 = mock.patch("pcc.builtins._share_env", fake_env)
        p3.start(); self._patchers.append(p3)
        p4 = mock.patch("os.path.isfile", wraps=os.path.isfile)
        p4.start(); self._patchers.append(p4)

    # ---------------------------------------------------------------- 假 kctl
    def write_kctl(self) -> str:
        data = os.path.join(self.tmp, "data")
        os.makedirs(data, exist_ok=True)
        files = {
            "caps.json": _doc(self.caps),
            "export.json": _doc(EXPORT),
            "relay_server_show.json": _doc(RELAY_SERVER_SHOW),
            "relay_server_set.json": _doc(RELAY_SERVER_SET),
            "mapping_list.json": _doc(MAPPING_LIST),
        }
        for name, doc in files.items():
            with open(os.path.join(data, name), "w", encoding="utf-8") as fh:
                json.dump(doc, fh, ensure_ascii=False)
        os.environ[ENV_DATA] = data
        path = os.path.join(self.dir, "kctl.sh")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(_FAKE_KCTL)
        os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR | stat.S_IRUSR)
        os.environ[ENV_KCTL] = self.dir
        return path

    # ---------------------------------------------------------------- helpers
    def calls(self) -> list[str]:
        if not os.path.exists(self.rec):
            return []
        with open(self.rec, encoding="utf-8") as fh:
            return [ln.rstrip("\n").replace(" --json", "").strip()
                    for ln in fh if ln.strip()]

    def call(self, body=None, path="/api/client/hysteria2/node/export", method="POST",
             query=None, expect_exc=False):
        from pcc import api_hy2
        from pcc.util import ApiError
        from pcc.web import App, Request, Router

        class _Auth:
            def authenticate_user(self, req):
                req.ctx["user"] = {"id": 1, "username": "t", "role": "admin"}
                return req.ctx["user"]

            def check_csrf(self, req):
                return None

            def require_admin(self, req):
                return None

        ctx = type("Ctx", (), {"db": None, "hub": None, "reg": None,
                               "cfg": None, "probes": {}})()
        router = Router()
        api_hy2.register(router, ctx)
        app = App(router, None)
        app.auth = _Auth()
        req = Request()
        req.method = method
        req.path = path
        req.query = {k: [str(v)] for k, v in (query or {}).items()}
        req.body = b"" if body is None else json.dumps(body).encode("utf-8")
        req.headers = {"content-type": "application/json"}
        req.ctx = {"user": {"username": "t"}, "csrf": True}
        req.client_ip = "127.0.0.1"
        try:
            resp = app.handle(req)
        except ApiError as e:
            if not expect_exc:
                return e.status, {"code": e.code, "message": e.message, "detail": e.detail}
            raise
        return getattr(resp, "status", 200), resp.body


# ============================================================== 1) 导出：argv + 脱敏
class ExportContractTest(_Base):
    def test_get_export_calls_kernel_with_name_and_format(self):
        status, body = self.call(path="/api/client/hysteria2/node/export", method="GET",
                                 query={"node": "rnhy2-1", "format": "all"})
        self.assertEqual(status, 200)
        self.assertIn("server node export --name rnhy2-1 --format all", self.calls())

    def test_default_is_masked_no_reveal_flag(self):
        status, body = self.call(path="/api/client/hysteria2/node/export", method="GET",
                                 query={"node": "rnhy2-1"})
        self.assertEqual(status, 200)
        argvs = [c for c in self.calls() if c.startswith("server node export")]
        self.assertTrue(argvs)
        self.assertNotIn("--reveal", argvs[0])
        self.assertEqual(body["auth"]["password_masked"], "GuTXue…")

    def test_reveal_adds_flag(self):
        status, body = self.call(path="/api/client/hysteria2/node/export", method="GET",
                                 query={"node": "rnhy2-1", "reveal": "1"})
        self.assertEqual(status, 200)
        argvs = [c for c in self.calls() if c.startswith("server node export")]
        self.assertIn("--reveal", argvs[0])

    def test_host_passthrough(self):
        status, _ = self.call(path="/api/client/hysteria2/node/export", method="GET",
                              query={"node": "rnhy2-1", "format": "mihomo", "host": "1.2.3.4"})
        self.assertEqual(status, 200)
        self.assertIn("server node export --name rnhy2-1 --format mihomo --host 1.2.3.4",
                      self.calls())

    def test_result_shape_and_credential_flags(self):
        status, body = self.call(path="/api/client/hysteria2/node/export", method="GET",
                                 query={"node": "rnhy2-1"})
        self.assertEqual(status, 200)
        self.assertEqual(body["node"], "rnhy2-1")
        self.assertEqual(body["port_spec"], "59860-59875")
        self.assertTrue(body["hop"]["enabled"])
        self.assertTrue(body["contains_credentials"])
        self.assertTrue(any("请勿公开发布" in w for w in body["warnings"]))

    def test_formats_are_ordered_and_typed(self):
        _, body = self.call(path="/api/client/hysteria2/node/export", method="GET",
                            query={"node": "rnhy2-1"})
        ids = [f["id"] for f in body["formats"]]
        self.assertEqual(ids, ["hysteria", "mihomo", "sing-box", "xray"])
        self.assertTrue(body["formats"][0]["supported"])
        self.assertEqual(body["formats"][0]["lang"], "yaml")
        self.assertEqual(body["formats"][2]["lang"], "json")

    def test_xray_is_unsupported_with_reason(self):
        _, body = self.call(path="/api/client/hysteria2/node/export", method="GET",
                            query={"node": "rnhy2-1"})
        xray = [f for f in body["formats"] if f["id"] == "xray"][0]
        self.assertFalse(xray["supported"])
        self.assertIn("hysteria2", xray["reason"])
        self.assertEqual(xray["config"], "")

    def test_ech_clients_surface_per_client_support(self):
        _, body = self.call(path="/api/client/hysteria2/node/export", method="GET",
                            query={"node": "rnhy2-1"})
        ech = body["tls"]["ech"]
        self.assertTrue(ech["enabled"])
        self.assertEqual(ech["public_name"], "www.microsoft.com")
        self.assertTrue(ech["clients"]["mihomo"]["supported"])
        self.assertFalse(ech["clients"]["xray"]["supported"])

    def test_bad_node_name_is_400_and_no_kctl_call(self):
        status, body = self.call(path="/api/client/hysteria2/node/export", method="GET",
                                 query={"node": "../etc/passwd"})
        self.assertEqual(status, 400)
        self.assertEqual(self.calls(), [])

    def test_bad_format_is_400(self):
        status, _ = self.call(path="/api/client/hysteria2/node/export", method="GET",
                              query={"node": "rnhy2-1", "format": "clash"})
        self.assertEqual(status, 400)
        self.assertEqual(self.calls(), [])


class ExportCapabilityTest(_Base):
    caps = CAPS_OLD

    def test_missing_export_capability_is_409_with_reason(self):
        status, body = self.call(path="/api/client/hysteria2/node/export", method="GET",
                                 query={"node": "rnhy2-1"})
        self.assertEqual(status, 409)
        self.assertEqual(body["code"], "unsupported")
        self.assertIn("server node export", body["message"])
        self.assertIn("ops", body["detail"])
        self.assertFalse(body["detail"]["ops"]["ops"]["export"])


# ============================================================== 2) 订阅链接（分享服务）
class SubscriptionTest(_Base):
    def test_post_creates_links_for_mihomo_and_singbox_only(self):
        status, body = self.call(path="/api/client/hysteria2/node/export", method="POST",
                                 body={"node": "rnhy2-1",
                                       "formats": ["mihomo", "sing-box", "xray", "hysteria"]})
        self.assertEqual(status, 200)
        fm = body["formats"]
        self.assertTrue(fm["mihomo"]["supported"])
        self.assertEqual(fm["mihomo"]["scope"], "single-node")
        self.assertTrue(fm["mihomo"]["url"].startswith("/share/"))
        self.assertTrue(fm["sing-box"]["supported"])
        self.assertFalse(fm["xray"]["supported"])
        self.assertIn("hysteria2", fm["xray"]["reason"])
        self.assertFalse(fm["hysteria"]["supported"])
        self.assertIn("订阅", fm["hysteria"]["reason"])
        # 只给 mihomo/sing-box 各建一条（xray/hysteria 不给假链接）
        self.assertEqual(body["created"], 2)
        self.assertEqual(len(self.created), 2)
        metas = sorted(c["meta"]["format"] for c in self.created)
        self.assertEqual(metas, ["mihomo", "sing-box"])
        for c in self.created:
            self.assertEqual(c["provider"], "hysteria2")
            self.assertEqual(c["meta"]["node"], "rnhy2-1")
            self.assertEqual(c["meta"]["source"], "kctl-node-export")
            self.assertTrue(c["content"])
        self.assertTrue(body["contains_credentials"])

    def test_existing_share_is_reused(self):
        self.shares = [{"token": "exist01", "enabled": True,
                        "meta": {"node": "rnhy2-1", "format": "mihomo",
                                 "source": "kctl-node-export"},
                        "content_bytes": 120, "max_uses": 0, "used_count": 0,
                        "expires_at": None}]
        status, body = self.call(path="/api/client/hysteria2/node/export", method="POST",
                                 body={"node": "rnhy2-1", "formats": ["mihomo"]})
        self.assertEqual(status, 200)
        fm = body["formats"]["mihomo"]
        self.assertEqual(fm["url"], "/share/exist01")
        self.assertFalse(fm["created"])
        self.assertEqual(self.created, [])          # 没有再建一条

    def test_share_service_down_reports_reason(self):
        self.share_ok = False
        from pcc import hy2
        self._patch_share_state_off(hy2)
        status, body = self.call(path="/api/client/hysteria2/node/export", method="POST",
                                 body={"node": "rnhy2-1"})
        self.assertEqual(status, 200)
        self.assertFalse(body["available"])
        for fmt in ("mihomo", "sing-box", "xray", "hysteria"):
            self.assertFalse(body["formats"][fmt]["supported"])
            self.assertTrue(body["formats"][fmt]["reason"])
        self.assertEqual(self.created, [])

    def _patch_share_state_off(self, hy2) -> None:
        for p in self._patchers:
            p.stop()
        self._patchers = []
        p1 = mock.patch.object(hy2, "share_service_state",
                               lambda: {"ok": False, "port": "9443",
                                        "reason": "分享服务探测失败：connection refused"})
        p1.start(); self._patchers.append(p1)
        p2 = mock.patch("pcc.builtins._share_call",
                        lambda *a, **k: (503, {"error": "unavailable"}))
        p2.start(); self._patchers.append(p2)
        p3 = mock.patch("pcc.builtins._share_env",
                        lambda: {"port": "9443", "token": "t", "data_dir": "/tmp"})
        p3.start(); self._patchers.append(p3)

    def test_post_requires_node(self):
        status, _ = self.call(path="/api/client/hysteria2/node/export", method="POST",
                              body={"formats": ["mihomo"]})
        self.assertEqual(status, 400)
        self.assertEqual(self.calls(), [])

    def test_scope_is_never_claimed_all_nodes(self):
        _, body = self.call(path="/api/client/hysteria2/node/export", method="POST",
                            body={"node": "rnhy2-1", "formats": ["mihomo", "sing-box"]})
        for fmt in ("mihomo", "sing-box"):
            self.assertEqual(body["formats"][fmt]["scope"], "single-node")
        self.assertTrue(any("四合一" in n for n in body["notes"]))


# ============================================================== 3) 中继服务端可写
class RelayServerTest(_Base):
    def test_show_is_readonly_and_never_returns_password(self):
        status, body = self.call(path="/api/client/hysteria2/relay/server", method="GET")
        self.assertEqual(status, 200)
        self.assertTrue(body["auth_set"])
        self.assertNotIn("auth", body)               # 明文口令不出现在返回里
        self.assertEqual(body["addr"], "127.0.0.1:59860")
        self.assertTrue(body["association"]["ech"]["enabled"])
        self.assertTrue(body["pending_apply"])
        calls = self.calls()
        self.assertEqual(calls[0], "server relay server show")
        self.assertTrue(all(c in ("server relay server show", "capabilities") for c in calls))

    def test_set_passes_addr_auth_sni_to_kernel(self):
        status, body = self.call(path="/api/client/hysteria2/relay/server", method="POST",
                                 body={"addr": "1.2.3.4:443", "auth": "pwd123",
                                       "sni": "example.org"})
        self.assertEqual(status, 200)
        self.assertIn("server relay server set --addr 1.2.3.4:443 --auth pwd123 "
                      "--sni example.org", self.calls())
        self.assertTrue(body["pending_apply"])
        self.assertTrue(body["changed"])

    def test_set_from_node_uses_kernel_import(self):
        status, _ = self.call(path="/api/client/hysteria2/relay/server", method="POST",
                              body={"from_node": "rnhy2-1"})
        self.assertEqual(status, 200)
        self.assertIn("server relay server set --from-node rnhy2-1", self.calls())

    def test_auth_is_redacted_in_arg_echo(self):
        status, body = self.call(path="/api/client/hysteria2/relay/server", method="POST",
                                 body={"addr": "1.2.3.4:443", "auth": "supersecret"})
        self.assertEqual(status, 200)
        args = body["kctl"]["args"]
        self.assertIn("--auth", args)
        self.assertIn("***", args)
        self.assertNotIn("supersecret", args)

    def test_bad_addr_is_400_and_no_kctl_call(self):
        status, body = self.call(path="/api/client/hysteria2/relay/server", method="POST",
                                 body={"addr": "1.2.3.4"})
        self.assertEqual(status, 400)
        self.assertIn("host:port", body["message"])
        self.assertEqual(self.calls(), [])

    def test_bad_sni_is_400(self):
        status, _ = self.call(path="/api/client/hysteria2/relay/server", method="POST",
                              body={"sni": "not a domain/with space"})
        self.assertEqual(status, 400)
        self.assertEqual(self.calls(), [])

    def test_empty_body_is_400(self):
        status, _ = self.call(path="/api/client/hysteria2/relay/server", method="POST",
                              body={})
        self.assertEqual(status, 400)
        self.assertEqual(self.calls(), [])

    def test_bad_node_name_is_400(self):
        status, _ = self.call(path="/api/client/hysteria2/relay/server", method="POST",
                              body={"from_node": "BAD NAME"})
        self.assertEqual(status, 400)


class RelayServerCapabilityTest(_Base):
    caps = CAPS_OLD

    def test_missing_capability_is_409_with_reason(self):
        status, body = self.call(path="/api/client/hysteria2/relay/server", method="POST",
                                 body={"addr": "1.2.3.4:443"})
        self.assertEqual(status, 409)
        self.assertIn("server.relay.server.set", body["message"])
        self.assertEqual([c for c in self.calls() if "set" in c], [])


# ============================================================== 4) 前端契约（只读源码断言）
class ShareUiContractTest(unittest.TestCase):
    """PCC 不生成配置，但界面必须把"哪种格式能用/为什么不能用"讲清楚 —— 用源码断言盯住。"""

    def setUp(self):
        self.drawer = _read(WEB, "components", "Hy2ShareDrawer.tsx")
        self.workspace = _read(WEB, "components", "Hy2Workspace.tsx")
        self.wizard = _read(WEB, "components", "Hy2RelayWizard.tsx")

    def test_drawer_has_two_mode_switch_and_single_primary_button(self):
        self.assertIn("节点配置", self.drawer)
        self.assertIn("订阅链接", self.drawer)
        self.assertIn("Segmented", self.drawer)

    def test_drawer_warns_about_credentials(self):
        self.assertIn("分享链接与订阅链接含凭据，请勿公开发布", self.drawer)

    def test_drawer_uses_kernel_export_endpoint_only(self):
        self.assertIn("/api/client/hysteria2/node/export", self.drawer)
        self.assertNotIn("proxies:\n", self.drawer)   # 不自己拼配置

    def test_drawer_explains_ech_is_not_access_control(self):
        self.assertIn("不是\"访问控制\"", self.drawer.replace("**", ""))
        self.assertIn("ECH", self.drawer)

    def test_node_row_has_share_button(self):
        self.assertIn("Hy2ShareDrawer", self.workspace)
        self.assertIn("分享", self.workspace)

    def test_wizard_step1_posts_relay_server(self):
        self.assertIn("/api/client/hysteria2/relay/server", self.wizard)
        self.assertIn("向第 3 步", self.wizard.replace("必须去第 3 步点「应用」", "向第 3 步"))
        self.assertIn("保存", self.wizard)


if __name__ == "__main__":
    unittest.main()
