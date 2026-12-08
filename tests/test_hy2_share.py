"""单节点分享 / 导出 / 中继服务端写入的契约测试。

用户原话（三条需求）：
  1. 「能给同一份节点配置生成不同客户端的配置/拉取链接 —— 我要在 M/SB/X 里连这个 HY2 节点」
  2. 「开了 ECH 只能用它自己的客户端连」→ 要求按实测做闸门
  3. 「中继服务端这边什么都没有」→ 第 1 步要能编辑

这一组测试盯的是**契约与唯一路径**，不是实现细节：
  * 四类片段只来自 `kctl server node export`（argv 逐字断言）；PCC 不拼配置、不写文件。
  * 脱敏默认开：不带 `--reveal` 时内核给脱敏值；`reveal:true` 才加这个 flag。
  * ECH 闸门：四家都能带各自的 ech 字段（hysteria `tls.ech` / mihomo `ech-opts.config` /
    sing-box `tls.ech.config`(PEM) / xray `tlsSettings.echConfigList`）——**xray 也支持**。
  * xray 导出：协议名是 `hysteria`（不是 hysteria2），带宽/端口跳跃/混淆都在 finalmask 里，
    形状由内核决定，PCC 只透传（本文件断言"透传后仍是这个形状"，防某天被谁在 PCC 里手改成假配置）。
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

# 内核 `kctl server node export --format xray` 的真实输出（凭据脱敏后）。
# 这里刻意写成**字面量**而不是"由测试拼一份"：断言的是"内核给什么就透传什么"。
XRAY_CONFIG = json.dumps({
    "log": {"loglevel": "warning"},
    "inbounds": [
        {"tag": "socks-in", "listen": "127.0.0.1", "port": 1080, "protocol": "socks",
         "settings": {"udp": True}},
        {"tag": "http-in", "listen": "127.0.0.1", "port": 8080, "protocol": "http"},
    ],
    "outbounds": [
        {"tag": "hy2-rnhy2-1", "protocol": "hysteria",
         "settings": {"version": 2, "address": "198.51.100.10", "port": 59860},
         "streamSettings": {
             "network": "hysteria", "method": "hysteria", "security": "tls",
             "tlsSettings": {"serverName": "node-a.example.org", "alpn": ["h3"],
                             "echConfigList": ECH_CLIENT_LIST},
             "hysteriaSettings": {"version": 2, "auth": "GuTXue…"},
             "finalmask": {
                 "quicParams": {"brutalUp": "50mbps", "brutalDown": "200mbps",
                                "udpHop": {"ports": "59860-59875", "interval": 30}},
                 "udp": [{"type": "salamander", "settings": {"password": "dea5df…"}}],
             },
         }},
        {"tag": "direct", "protocol": "freedom"},
    ],
}, ensure_ascii=False, indent=2) + "\n"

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
                            "xray": {"supported": True,
                                     "field": "tlsSettings.echConfigList(base64)"},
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
        "xray": {"supported": True, "label": "xray（≥26.x；协议名是 hysteria）",
                 "config": XRAY_CONFIG, "share_url": None,
                 "lang": "json", "download_name": "rnhy2-1.xray.json",
                 "ech": {"supported": True, "embedded": True,
                         "field": "tlsSettings.echConfigList", "value": ECH_CLIENT_LIST},
                 "credentials_masked": False, "reason": "",
                 "note": "给的是整份客户端配置：outbounds[0] 就是本节点"},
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
    cat "$d/export_reveal.json" ;;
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
    #: 导出 fixture（脱敏相关的测试换一份"内核漏脱敏"的 payload）
    export_fixture = EXPORT
    #: `--reveal` 时内核返回的 payload（真实内核这时 masked=false，口令是明文）
    export_reveal_fixture = EXPORT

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

        # 审计桩：`db.audit(...)` 的调用逐条记下来（reveal 必须留痕；订阅发布也要留痕）
        audits: list[dict] = []

        class _Db:
            def audit(self, actor, action, target="", result="ok", ip="", detail=None):
                audits.append({"actor": actor, "action": action, "target": target,
                               "result": result, "ip": ip, "detail": detail or {}})

        self.db = _Db()
        self.audits = audits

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
            "export.json": _doc(self.export_fixture),
            "export_reveal.json": _doc(self.export_reveal_fixture),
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
             query=None, expect_exc=False, role="admin"):
        from pcc import api_hy2
        from pcc.util import ApiError
        from pcc.web import App, Request, Router

        class _Auth:
            def authenticate_user(self, req):
                req.ctx["user"] = {"id": 1, "username": "t", "role": role}
                return req.ctx["user"]

            def check_csrf(self, req):
                return None

            def require_admin(self, req):
                # 与 pcc.auth.AuthManager.require_admin 同语义：非 admin → 403
                if (req.ctx.get("user") or {}).get("role") != "admin":
                    raise ApiError(403, "forbidden", "admin required")

        auth = _Auth()
        ctx = type("Ctx", (), {"db": self.db, "auth": auth, "hub": None, "reg": None,
                               "cfg": None, "probes": {}})()
        router = Router()
        api_hy2.register(router, ctx)
        app = App(router, None)
        app.auth = auth
        req = Request()
        req.method = method
        req.path = path
        req.query = {k: [str(v)] for k, v in (query or {}).items()}
        req.body = b"" if body is None else json.dumps(body).encode("utf-8")
        req.headers = {"content-type": "application/json"}
        req.ctx = {"user": {"username": "t", "role": role}, "csrf": True}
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

    def test_xray_export_is_full_hysteria_config(self):
        """xray 卡必须给**整份**配置，且协议名是 hysteria（不是 hysteria2）。

        HTTP 侧只能断言"透传的形状"；"这份配置真能连"由内核仓 docs/XRAY-HY2-EXPORT.md 的
        CC 真机证据（204 + 出口 IP）负责 —— PCC 不生成配置，也不假装验证过连通性。
        """
        _, body = self.call(path="/api/client/hysteria2/node/export", method="GET",
                            query={"node": "rnhy2-1"})
        xray = [f for f in body["formats"] if f["id"] == "xray"][0]
        self.assertTrue(xray["supported"])
        self.assertEqual(xray["lang"], "json")
        self.assertTrue(xray["download_name"].endswith(".xray.json"))
        cfg = json.loads(xray["config"])
        ob = cfg["outbounds"][0]
        self.assertEqual(ob["protocol"], "hysteria")          # 不是 hysteria2
        self.assertEqual(ob["settings"]["version"], 2)
        self.assertEqual(ob["settings"]["port"], 59860)       # 跳跃区间用首端口
        ss = ob["streamSettings"]
        self.assertEqual(ss["network"], "hysteria")
        self.assertEqual(ss["method"], "hysteria")
        self.assertEqual(ss["security"], "tls")
        self.assertEqual(ss["tlsSettings"]["serverName"], "node-a.example.org")
        self.assertEqual(ss["tlsSettings"]["alpn"], ["h3"])
        # auth 只认 hysteriaSettings.auth（放 settings.auth 会 auth failed）
        self.assertEqual(ss["hysteriaSettings"]["auth"], "GuTXue…")
        self.assertNotIn("auth", ob["settings"])

    def test_xray_hop_and_bandwidth_live_in_finalmask(self):
        """端口跳跃/带宽/混淆都在 finalmask 里（不在 hysteriaSettings）。

        这三个字段是内核实测出来的位置：写错位置不报错、静默失效 —— 所以这里钉死形状。
        """
        _, body = self.call(path="/api/client/hysteria2/node/export", method="GET",
                            query={"node": "rnhy2-1"})
        cfg = json.loads([f for f in body["formats"] if f["id"] == "xray"][0]["config"])
        ss = cfg["outbounds"][0]["streamSettings"]
        self.assertNotIn("up", ss["hysteriaSettings"])
        self.assertNotIn("udphop", ss["hysteriaSettings"])
        fm = ss["finalmask"]
        qp = fm["quicParams"]
        self.assertEqual(qp["udpHop"]["ports"], "59860-59875")
        # interval 是数字秒且必填：漏写时 -test 仍 OK，但客户端一拨号就 panic
        self.assertIsInstance(qp["udpHop"]["interval"], int)
        self.assertGreaterEqual(qp["udpHop"]["interval"], 5)
        # 带宽是带单位的字符串（裸数字会被内核整份拒收）
        self.assertRegex(qp["brutalUp"], r"^[0-9.]+mbps$")
        self.assertRegex(qp["brutalDown"], r"^[0-9.]+mbps$")
        # 节点开了 salamander 就必须带，否则握手失败
        self.assertEqual(fm["udp"][0]["type"], "salamander")
        self.assertTrue(fm["udp"][0]["settings"]["password"])

    def test_xray_ech_field_is_ech_config_list(self):
        """xray 的 ECH 字段是 tlsSettings.echConfigList（std base64），不是 tls.ech。"""
        _, body = self.call(path="/api/client/hysteria2/node/export", method="GET",
                            query={"node": "rnhy2-1"})
        xray = [f for f in body["formats"] if f["id"] == "xray"][0]
        self.assertTrue(xray["ech"]["supported"])
        self.assertEqual(xray["ech"]["field"], "tlsSettings.echConfigList")
        cfg = json.loads(xray["config"])
        self.assertEqual(cfg["outbounds"][0]["streamSettings"]["tlsSettings"]["echConfigList"],
                         ECH_CLIENT_LIST)

    def test_ech_clients_surface_per_client_support(self):
        _, body = self.call(path="/api/client/hysteria2/node/export", method="GET",
                            query={"node": "rnhy2-1"})
        ech = body["tls"]["ech"]
        self.assertTrue(ech["enabled"])
        self.assertEqual(ech["public_name"], "www.microsoft.com")
        self.assertTrue(ech["clients"]["mihomo"]["supported"])
        # xray 也能带 ECH（tlsSettings.echConfigList）——旧结论"xray 不支持"已作废
        self.assertTrue(ech["clients"]["xray"]["supported"])
        self.assertIn("echConfigList", ech["clients"]["xray"]["field"])
        for client in ("hysteria", "mihomo", "sing-box", "xray"):
            self.assertTrue(ech["clients"][client]["supported"], client)
            self.assertTrue(ech["clients"][client]["field"], client)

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
                                 body={"node": "rnhy2-1", "ttl_hours": 24, "max_uses": 10,
                                       "formats": ["mihomo", "sing-box", "xray", "hysteria"]})
        self.assertEqual(status, 200)
        fm = body["formats"]
        self.assertTrue(fm["mihomo"]["supported"])
        self.assertEqual(fm["mihomo"]["scope"], "single-node")
        self.assertTrue(fm["mihomo"]["url"].startswith("/share/"))
        self.assertTrue(fm["sing-box"]["supported"])
        self.assertFalse(fm["xray"]["supported"])
        # 理由是"xray 核心没有订阅/URL 拉取机制"，不是"不支持 HY2"（后者已作废）
        self.assertIn("订阅", fm["xray"]["reason"])
        self.assertNotIn("hysteria2", fm["xray"]["reason"])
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
                                 body={"node": "rnhy2-1", "ttl_hours": 24, "max_uses": 10,
                                       "formats": ["mihomo"]})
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
                                 body={"node": "rnhy2-1", "ttl_hours": 24, "max_uses": 10})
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
                            body={"node": "rnhy2-1", "ttl_hours": 24, "max_uses": 10,
                              "formats": ["mihomo", "sing-box"]})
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

    def test_drawer_is_a_two_step_flow_now(self):
        """2026-12 简化：旧版「节点配置 / 订阅链接」二段切换 → 改成两步流程。

        第一步只问「分享给谁 + 范围」，第二步同时给订阅链接与配置片段；
        旧的 Segmented 切换被移除（两样东西不再互斥）。
        """
        self.assertIn("第 1 步 / 2", self.drawer)
        self.assertIn("第 2 步 / 2", self.drawer)
        self.assertIn("节点配置", self.drawer)
        self.assertIn("订阅链接", self.drawer)
        self.assertIn("分享给谁", self.drawer)
        self.assertIn("高级选项", self.drawer)
        self.assertNotIn("function Segmented(", self.drawer)

    def test_drawer_warns_about_credentials(self):
        self.assertIn("分享链接与订阅链接含凭据，请勿公开发布", self.drawer)

    def test_drawer_uses_kernel_export_endpoint_only(self):
        self.assertIn("/api/client/hysteria2/node/export", self.drawer)
        self.assertNotIn("proxies:\n", self.drawer)   # 不自己拼配置

    def test_drawer_explains_ech_is_not_access_control(self):
        self.assertIn("不是\"访问控制\"", self.drawer.replace("**", ""))
        self.assertIn("ECH", self.drawer)

    def test_xray_card_is_not_greyed(self):
        """xray 卡不许再置灰：徽标写版本要求，且不再有"恒不可用/不支持"的说法。"""
        self.assertIn("xray ≥26.x（协议名 hysteria）", self.drawer)
        self.assertNotIn("不支持 HY2", self.drawer)
        self.assertNotIn("恒不可用", self.drawer)
        # 「节点配置」模式对四张卡都开放（置灰只由 supported 决定，xray 现在 supported=true）
        self.assertIn("const supported = !!f?.supported", self.drawer)

    def test_drawer_explains_xray_has_no_subscription_mechanism(self):
        """xray 卡不给订阅链接的理由必须是"核心没有订阅机制"，不是"不支持 HY2"。"""
        self.assertIn("xray 核心本身没有订阅", self.drawer)
        self.assertNotIn("xray 没有 hysteria2", self.drawer)

    def test_docs_and_ui_have_no_stale_xray_claim(self):
        """全局扫一遍：UI/文档/后端里不许再留"xray 没有 hysteria2 出站"这类错误说法。"""
        stale = ("没有 hysteria2 出站", "不支持 hysteria2", "恒 supported:false",
                 "xray（不支持", "unknown config id")
        roots = [os.path.join(ROOT, "web", "src"), os.path.join(ROOT, "docs"),
                 os.path.join(ROOT, "server", "pcc")]
        hits = []
        for root in roots:
            for dirpath, dirnames, filenames in os.walk(root):
                dirnames[:] = [d for d in dirnames if d not in ("node_modules", "dist")]
                for fn in filenames:
                    if not fn.endswith((".tsx", ".ts", ".md", ".py")):
                        continue
                    path = os.path.join(dirpath, fn)
                    try:
                        text = _read(path)
                    except OSError:
                        continue
                    for bad in stale:
                        if bad in text:
                            hits.append(f"{os.path.relpath(path, ROOT)}: {bad}")
        self.assertEqual(hits, [], "残留的错误说法：" + "; ".join(hits))

    def test_node_row_has_share_button(self):
        self.assertIn("Hy2ShareDrawer", self.workspace)
        self.assertIn("分享", self.workspace)

    def test_wizard_step1_posts_relay_server(self):
        self.assertIn("/api/client/hysteria2/relay/server", self.wizard)
        self.assertIn("向第 3 步", self.wizard.replace("必须去第 3 步点「应用」", "向第 3 步"))
        self.assertIn("保存", self.wizard)



# ============================================== 5) 凭据：默认脱敏 / reveal 要 admin + 审计
#: 一份"内核漏脱敏"的导出：masked=true，但 config 与 share_url 里还留着真口令。
#: PCC 必须在**同一次响应**里把它们全部抹掉（M6 / P1-6 的回归）。
REAL_AUTH_SECRET = "RealAuthSecret998877"
REAL_OBFS_SECRET = "RealObfsSecret665544"
EXPORT_MASKED = json.loads(json.dumps(EXPORT))
EXPORT_MASKED["auth"] = {**EXPORT_MASKED["auth"], "password_masked": "RealAu…",
                         "reveal": False}
EXPORT_MASKED["obfs"] = {**EXPORT_MASKED["obfs"], "password_masked": "RealOb…"}
EXPORT_MASKED["formats"]["hysteria"] = {
    **EXPORT_MASKED["formats"]["hysteria"],
    "config": "auth: " + REAL_AUTH_SECRET + "\ntls:\n  sni: x.example.org\n",
    "share_url": ("hysteria2://" + REAL_AUTH_SECRET + "@1.2.3.4:59860/"
                  "?sni=x.example.org&obfs-password=" + REAL_OBFS_SECRET),
}
EXPORT_MASKED["formats"]["mihomo"] = {
    **EXPORT_MASKED["formats"]["mihomo"],
    "share_url": "hysteria2://" + REAL_AUTH_SECRET + "@1.2.3.4:59860/",
}
EXPORT_MASKED["share_url"] = (
    "hysteria2://" + REAL_AUTH_SECRET + "@1.2.3.4:59860/"
    "?sni=x.example.org&obfs-password=" + REAL_OBFS_SECRET
    + "&mport=59860-59875")
EXPORT_MASKED["masked"] = True


class ExportRevealAuthTest(_Base):
    """`reveal=1` = 节点口令明文：必须 admin + 写审计；默认脱敏对普通登录开放。"""

    def test_reveal_without_admin_is_403_and_calls_no_kernel(self):
        status, body = self.call(path="/api/client/hysteria2/node/export", method="GET",
                                 query={"node": "rnhy2-1", "reveal": "1"}, role="user")
        self.assertEqual(status, 403)
        self.assertEqual(self.calls(), [], "非管理员要在**碰内核之前**就被挡住")

    def test_reveal_with_admin_is_200_and_writes_audit(self):
        status, body = self.call(path="/api/client/hysteria2/node/export", method="GET",
                                 query={"node": "rnhy2-1", "reveal": "1"}, role="admin")
        self.assertEqual(status, 200)
        self.assertEqual(body["node"], "rnhy2-1")
        self.assertIn("server node export --name rnhy2-1 --format all --reveal",
                      self.calls()[-1])
        hits = [a for a in self.audits if a["action"] == "auth.node_export_reveal"]
        self.assertEqual(len(hits), 1, self.audits)
        self.assertEqual(hits[0]["target"], "hysteria2/node/rnhy2-1")
        self.assertEqual(hits[0]["detail"]["project"], "hysteria2")
        self.assertEqual(hits[0]["detail"]["node"], "rnhy2-1")
        self.assertEqual(hits[0]["detail"]["format"], "all")

    def test_masked_export_is_available_to_normal_user_and_not_audited(self):
        status, body = self.call(path="/api/client/hysteria2/node/export", method="GET",
                                 query={"node": "rnhy2-1"}, role="user")
        self.assertEqual(status, 200)
        self.assertFalse(body["auth"]["revealed"])
        self.assertFalse([a for a in self.audits if "reveal" in a["action"]])


class SubscriptionLifetimeTest(_Base):
    """订阅发布**不允许 0/0**（永久 + 无限次）—— 后端 400 且零内核/分享调用。"""

    def _sub(self, body):
        return self.call(path="/api/client/hysteria2/node/export", method="POST", body=body)

    def test_zero_ttl_is_400_with_reason(self):
        status, body = self._sub({"node": "rnhy2-1", "ttl_hours": 0, "max_uses": 10})
        self.assertEqual(status, 400)
        self.assertIn("ttl_hours", body["message"])
        self.assertIn("不过期", body["message"])
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.created, [])

    def test_zero_max_uses_is_400_with_reason(self):
        status, body = self._sub({"node": "rnhy2-1", "ttl_hours": 24, "max_uses": 0})
        self.assertEqual(status, 400)
        self.assertIn("max_uses", body["message"])
        self.assertIn("无限次", body["message"])
        self.assertEqual(self.created, [])

    def test_missing_both_is_400_and_offers_presets(self):
        status, body = self._sub({"node": "rnhy2-1"})
        self.assertEqual(status, 400)
        self.assertEqual(self.calls(), [])
        self.assertIn("ttl_presets", body["detail"])
        self.assertIn("max_uses_presets", body["detail"])
        ids = [p["ttl_hours"] for p in body["detail"]["ttl_presets"]]
        self.assertEqual(ids, [1, 24, 168])
        self.assertEqual([p["max_uses"] for p in body["detail"]["max_uses_presets"]],
                         [10, 100])

    def test_valid_values_reach_the_share_service(self):
        status, body = self._sub({"node": "rnhy2-1", "ttl_hours": 24, "max_uses": 10})
        self.assertEqual(status, 200)
        self.assertEqual(body["ttl_hours"], 24)
        self.assertEqual(body["max_uses"], 10)
        self.assertTrue(self.created)
        for c in self.created:
            self.assertEqual(c["ttl"], 24 * 3600)
            self.assertEqual(c["max_uses"], 10)

    def test_pure_function_refuses_zero_too(self):
        """就算有人绕过 HTTP 层直接调 `node_subscriptions`，也不许发出永久链接。"""
        from pcc import hy2
        with self.assertRaises(ValueError):
            hy2.node_subscriptions({"node": "rnhy2-1", "ttl_hours": 0, "max_uses": 0})
        self.assertEqual(self.created, [])


class MaskedPayloadTest(_Base):
    """M6：`masked=true` 时响应体全文不许出现真实口令（含 share_url 与四份配置）。"""

    export_fixture = EXPORT_MASKED
    export_reveal_fixture = {**EXPORT, "masked": False}

    def test_response_never_contains_the_real_credentials(self):
        status, body = self.call(path="/api/client/hysteria2/node/export", method="GET",
                                 query={"node": "rnhy2-1"})
        self.assertEqual(status, 200)
        text = json.dumps(body, ensure_ascii=False)
        self.assertNotIn(REAL_AUTH_SECRET, text)
        self.assertNotIn(REAL_OBFS_SECRET, text)
        self.assertTrue(body["masked"])
        self.assertTrue(body["share_url_masked"])
        self.assertFalse(body["share_url_contains_credentials"])
        # URL 里的口令换成了内核给的脱敏前缀
        self.assertIn("RealAu…", body["share_url"])
        self.assertIn("RealOb…", body["share_url"])
        # 四份配置里也不许有真口令；内核漏掉的那份被 PCC 兜底抹掉并如实标记
        for f in body["formats"]:
            self.assertNotIn(REAL_AUTH_SECRET, f["config"], f["id"])
            self.assertNotIn(REAL_OBFS_SECRET, f["config"], f["id"])
            self.assertNotIn(REAL_AUTH_SECRET, f["share_url"], f["id"])
        self.assertIn("hysteria", body["credentials_scrubbed_in"])
        hy = [f for f in body["formats"] if f["id"] == "hysteria"][0]
        self.assertIn("***", hy["config"])
        self.assertTrue(hy["credentials_masked"])

    def test_masked_semantics_are_written_into_notes(self):
        _, body = self.call(path="/api/client/hysteria2/node/export", method="GET",
                            query={"node": "rnhy2-1"})
        notes = "".join(body["notes"])
        self.assertIn("脱敏", notes)
        self.assertIn("替换真实口令", notes)
        # 旧口径"默认脱敏（只看得到前缀）"不再单独成立 —— 必须说明链接也脱敏了
        caps = hy2_export_notes(self)
        self.assertTrue(any("链接" in n and "脱敏" in n for n in caps), caps)

    def test_revealed_export_keeps_url_usable(self):
        """reveal=1（管理员）时不允许再脱敏：URL 必须能直接用。"""
        status, body = self.call(path="/api/client/hysteria2/node/export", method="GET",
                                 query={"node": "rnhy2-1", "reveal": "1"}, role="admin")
        self.assertEqual(status, 200)
        self.assertFalse(body["share_url_masked"])
        self.assertTrue(body["share_url_contains_credentials"])


def hy2_export_notes(_case) -> list[str]:
    from pcc import hy2
    with mock.patch.object(hy2, "share_service_state",
                           lambda: {"ok": True, "port": "9443", "reason": ""}):
        return list(hy2.export_availability()["notes"])


class ShareUiContractTest2(unittest.TestCase):
    """前端契约（源码断言）：默认脱敏 / reveal 审计 / 订阅必须选有效期与次数。"""

    def setUp(self):
        self.drawer = _read(WEB, "components", "Hy2ShareDrawer.tsx")

    def test_reveal_defaults_to_false(self):
        self.assertIn("useState(false)", self.drawer)
        self.assertNotIn("useState(true)", self.drawer)
        # 首帧必须显式 load(false)：不许把 reveal 的初始值带进第一次请求
        self.assertIn("void load(false)", self.drawer)
        self.assertIn("if (withReveal) q.set('reveal', '1')", self.drawer)
        # reveal 不许出现在依赖数组里（旧 bug：初始 true → 首帧就 --reveal）
        self.assertNotIn("void load(reveal)\n  }, [open, node, load])", self.drawer)

    def test_reveal_toggle_says_it_is_audited_and_admin_only(self):
        self.assertIn("会记录审计", self.drawer)
        self.assertIn("403", self.drawer)
        self.assertIn("管理员", self.drawer)

    def test_subscription_requires_ttl_and_max_uses_presets(self):
        self.assertIn("TTL_PRESETS", self.drawer)
        self.assertIn("USES_PRESETS", self.drawer)
        for label in ("1 小时", "24 小时", "7 天", "10 次", "100 次"):
            self.assertIn(label, self.drawer, label)
        self.assertIn("ttl_hours: ttl.ttl_hours", self.drawer)
        self.assertIn("max_uses: uses.max_uses", self.drawer)
        # 以前 UI 会显示"不过期"；现在不允许永久链接
        self.assertNotIn(">不过期<", self.drawer)
        self.assertIn("PCC 不提供「不过期 / 无限次」", self.drawer)

    def test_masked_share_url_is_labelled_honestly(self):
        self.assertIn("shareUrlMasked", self.drawer)
        self.assertIn("复制后需替换真实凭据", self.drawer)
        self.assertIn("share_url_masked", self.drawer)


class NoStaleRelayMenuCopyTest(unittest.TestCase):
    """P1-5 防回归：全仓不许再教用户"回内核菜单改中继服务端"。"""

    BAD = (
        "2 客户端 → 9 中继管理 → 5",
        "9 中继管理 → 5 配置中继服务端",
        "去内核菜单",
        "仍在内核菜单",
        "本版没有 Web 端点",
        "本版仍要在内核菜单",
        "服务端 → 1 多节点管理 → 3 启停",
    )

    def test_no_old_menu_instructions_anywhere(self):
        roots = [os.path.join(ROOT, "web", "src"), os.path.join(ROOT, "server", "pcc")]
        hits = []
        for root in roots:
            for dirpath, dirnames, filenames in os.walk(root):
                dirnames[:] = [d for d in dirnames if d not in ("node_modules", "dist")]
                for fn in filenames:
                    if not fn.endswith((".tsx", ".ts", ".py")):
                        continue
                    path = os.path.join(dirpath, fn)
                    text = _read(path)
                    for bad in self.BAD:
                        if bad in text:
                            hits.append(f"{os.path.relpath(path, ROOT)}: {bad}")
        self.assertEqual(hits, [], "残留的旧文案：" + "; ".join(hits))

    def test_kernel_menu_shortcut_is_still_offered(self):
        """仍然保留一句"也可在终端面板 2 → 9 → 5 操作"（不是把终端路拆了）。"""
        hy2 = _read(ROOT, "server", "pcc", "hy2.py")
        self.assertIn("2 → 9 → 5", hy2)
        wizard = _read(WEB, "components", "Hy2RelayWizard.tsx")
        self.assertIn("2 → 9 → 5", wizard)
        self.assertIn("在下面的「编辑中继服务端」表单", hy2)


# ================================ 6) 分享抽屉：首屏只有两个选择 + 一个按钮
class ShareDrawerNoTypingTest(unittest.TestCase):
    """用户原话（第 2 次）："还是要让我输入什么 X 什么 ID，还要选择什么东西，看起来有点怪怪的"。

    所以这一组盯的是**控件**，不是文案：
      * 首屏（不含「高级选项」折叠）**一个输入框都没有**，只有两个选择 + 一个按钮；
      * 抽屉里**没有任何要手输节点名 / ID 的文本框**（节点只能是下拉，且默认选中当前节点）；
      * 结果区只给三样：订阅链接（可复制）/ 配置片段（可复制可下载）/ 一句"含凭据别外发"。
    """

    def setUp(self):
        self.src = _read(WEB, "components", "Hy2ShareDrawer.tsx")

    def _first_screen(self) -> str:
        """第 1 步里、**去掉「高级选项」折叠之后**的那段源码（= 用户看到的首屏）。"""
        begin = self.src.index('data-screen="share-first"')
        end = self.src.index("第 2 步：结果")
        region = self.src[begin:end]
        out, depth = [], 0
        i = 0
        while i < len(region):
            if region.startswith("<details", i):
                depth += 1
                close = region.find("</details>", i)
                if close < 0:
                    break
                i = close + len("</details>")
                if depth:
                    depth -= 1
                continue
            out.append(region[i])
            i += 1
        return "".join(out)

    def test_first_screen_has_no_input_at_all(self):
        first = self._first_screen()
        for tag in ("<input", "<select", "<textarea"):
            self.assertNotIn(tag, first, tag)
        # 「高级选项」确实被排除掉了（它还在源码里，只是默认折叠）
        self.assertIn("高级选项", self.src)
        self.assertIn("<details", self.src)

    def test_first_screen_has_exactly_two_choices_and_one_button(self):
        first = self._first_screen()
        self.assertEqual(first.count("data-choice="), 2, first[:400])
        self.assertEqual(first.count("btn-primary"), 1, "首屏只该有一个主按钮（生成）")
        self.assertIn("① 分享给谁", first)
        self.assertIn("② 范围", first)

    def test_there_is_no_hand_typed_node_id_or_name(self):
        """整个抽屉里唯一的 input 是 reveal 的 checkbox：没有任何自由文本框。"""
        self.assertEqual(self.src.count("<input"), self.src.count('type="checkbox"'))
        for bad in ("节点 ID", "节点ID", "请输入节点", "输入节点名", "节点名称（手填）"):
            self.assertNotIn(bad, self.src, bad)

    def test_node_is_a_dropdown_defaulting_to_the_current_node(self):
        self.assertIn("<select", self.src)
        self.assertIn("value={effNode}", self.src)
        self.assertIn("setNodeName(node)", self.src)        # 当前节点自动选中
        self.assertIn("const effNode = nodeName || node", self.src)
        self.assertIn("/api/client/hysteria2/overview", self.src)   # 下拉数据源 = kctl server nodes
        # 节点只能在下拉里选：标签写明"下拉选择"（不再给人一个要背名字 / ID 的输入框）
        self.assertIn("节点（下拉选择）", self.src)
        self.assertIn('disabled={!nodeOpts.length}', self.src)   # 没读到节点列表时整个下拉禁用

    def test_result_area_has_the_three_things_and_no_inputs(self):
        begin = self.src.index('data-screen="share-result"')
        result = self.src[begin:]
        self.assertIn("订阅链接", result)
        self.assertIn("配置片段", result)
        self.assertIn("这串包含凭据，别外发", result)
        # 结果区不放输入控件（只放复制/下载/打开这类按钮）
        self.assertNotIn("<input", result)
        self.assertNotIn("<select", result)
        self.assertNotIn("<textarea", result)

    def test_advanced_options_hold_reveal_ttl_uses_and_are_collapsed(self):
        adv = self.src[self.src.index("高级选项（不填也能用）"):]
        self.assertIn("显示完整凭据", adv)
        self.assertIn("有效期", adv)
        self.assertIn("最多领取", adv)
        self.assertIn("对外地址", adv)          # 只作为"自动"的说明，不再是输入框
        self.assertNotIn("<details open", self.src)


if __name__ == "__main__":
    unittest.main()
