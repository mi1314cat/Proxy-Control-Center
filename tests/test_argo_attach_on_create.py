"""创建节点时「顺便挂 Argo」：协议资格（硬判据）+ 回执 + 真实调用形状。

用户口径（原话要点）：
    「Argo 不需要加到一键全协议里面，只有我想要的时候才要……它里面不是创建节点吗？
      你放到那个里面去就好了。」
    「对于用户来说应该是无感的——不要加什么已弃用的东西，后端已经更新到最新 Argo。」
    「走 Argo/CDN 必须是能过 HTTP 的传输（ws / xhttp / grpc / httpupgrade）；
      直连用的 Reality、UDP 的 hysteria2/tuic 不能挂 Argo。」
    「我们的 ARGO 最好在里面有自己的加密，就是 ENC。」

R6 更正（推翻上一版的一条结论）：**ENC 能挂 Argo**。ENC 是 VLESS 的**内层**
（ML-KEM）加密，与"外层 TLS 由谁终结"无关；内核预置表里本来就有
`xhttp + tls + ECH + mlkem` 这一 CDN 档（R6 D 线在 RN 真机验过：建得出来、
`decryption` 真落地、整树 `config validate` 通过）。**但 ENC 与回落（fallbacks）
在内核里硬互斥**（`"fallbacks" can not be used together with "decryption"`），
所以「ENC + 回落」仍然不合格，理由用这条互斥。

这里钉住四件事：

  1. **白名单**：`argo_attach.judge()` 对每类内核各有一条合格 / 不合格
     （Xray / Mihomo / Sing-box / Hysteria2，外加 Reality、裸 TCP、grpc、UDP、
     ENC 与 ENC+回落）；
     不合格必须给出人能看懂的原因，且**不许出现"已弃用"字样**（用户明确不要）。
  2. **硬判据**：`POST /api/nodes/create` 带 `attach_argo` 但组合不合格 →
     400 `invalid_argument` + `detail.data.eligible=false` / `reason`，
     并且**根本没调内核建节点**（不留半成品）。
  3. **不假成功**：合格但 Argo 没装 → 节点照建成功，
     回执 `data.argo={ok:false, host, reason}` 写明原因；创建不失败、不回滚。
  4. **真调用形状**：`kctl.sh tunnel attach --node <n> --project <k> [--name <t>] --json`；
     `--host` **不**进 argv（argo 的 kernel-node attach 用自己当前域名），
     域名以 argo 回执为准、与填写的不一致时如实说"没挂好"。

全部打桩：假内核 kctl（schema/create）、假 argo kctl（capabilities/attach）。
不装 argo、不起 cloudflared、不碰 /opt、不写任何真实状态。
"""
from __future__ import annotations

import copy
import json
import os
import stat
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc import argo_attach, kernelcli, node_schema, tunnel  # noqa: E402

#: Xray 的字段表（形状照契约：transport/security/enh/flow 是 derived，真源是预置）
XRAY_SCHEMA = {
    "kernel": "xray", "proto": "vless", "protocol_label": "VLESS",
    "protocols": ["vless", "vmess", "trojan", "shadowsocks"],
    "presets": [
        {"id": "1", "label": "① 隐匿优先 · REALITY + Vision",
         "params": {"transport": "raw", "security": "reality", "enh": "mlkem,mldsa65"}},
        {"id": "4", "label": "④ CDN 友好 · XHTTP + TLS",
         "params": {"transport": "xhttp", "security": "tls", "enh": "none"}},
        # ⑤ 是内核预置表里真有的 CDN 档：XHTTP + TLS + ECH + ML-KEM-768（= ENC）
        {"id": "5", "label": "⑤ CDN + ECH + 后量子",
         "params": {"transport": "xhttp", "security": "tls", "enh": "mlkem,ech"}},
        {"id": "6", "label": "⑥ REALITY + XHTTP 上下行分离",
         "params": {"transport": "xhttp", "security": "reality", "enh": "none"}},
    ],
    "fields": [
        {"name": "preset", "label": "预置档", "type": "enum",
         "values": ["1", "4", "5", "6"], "default": "4", "group": "preset"},
        {"name": "transport", "label": "传输", "type": "enum",
         "values": ["raw", "xhttp"], "default": "xhttp",
         "group": "transport", "derived": True},
        {"name": "security", "label": "安全层", "type": "enum",
         "values": ["reality", "tls"], "default": "tls",
         "group": "security", "derived": True},
        {"name": "enh", "label": "加密增强", "type": "text",
         "default": "none", "group": "advanced", "derived": True},
        {"name": "port", "label": "监听端口", "type": "port", "default": None,
         "group": "basic"},
        # 回落：与 ENC（decryption）内核级互斥，两样一起填 create 直接拒
        {"name": "fallbacks", "label": "回落 (fallbacks)", "type": "json",
         "default": None, "group": "advanced", "advanced": True},
        {"name": "uuid", "label": "UUID", "type": "secret", "default": None,
         "group": "auth", "secret": True},
    ],
    "meta": {"schema_version": 1},
}

#: 内核建节点成功后的回执（transport/security 是"真实生效的那一份"）
CREATED = {
    "kernel": "xray", "node": "x-vless01-cdn", "protocol": "vless",
    "port": 30001, "transport": "xhttp", "security": "tls", "flow": None,
    "used_defaults": ["port", "uuid"],
    "effective": {"transport": "xhttp", "security": "tls", "enh": "none"},
}

CAPS_OK = {"commands": {
    "server.node.schema": {"supported": True},
    "server.node.create.params": {"supported": True},
}}

#: 假 argo kctl：capabilities 声明 tunnel.attach；attach 回一个真实形状的回执。
#: `FAKE_ARGO_HOST` 决定它"当前域名"（用来测"填的 host 与回执不一致"）。
FAKE_ARGO_KCTL = r'''#!/usr/bin/env bash
set -uo pipefail
[ -n "${FAKE_ARGO_LOG:-}" ] && printf '%s\n' "$*" >>"$FAKE_ARGO_LOG"
HOST="${FAKE_ARGO_HOST:-tunnel.example.com}"
case "${1:-}" in
  capabilities)
    printf '%s\n' '{"ok":true,"code":"OK","message":"argo capabilities","data":{"supervisor":"systemd","unit_installed":true,"cloudflared":{"installed":true,"path":"/usr/local/bin/cloudflared","version":"2026.1.0"},"commands":{"tunnel.attach":{"supported":true,"since":1,"projects":["xray","mihomo","sing-box"],"excluded":["hysteria2"],"kinds":["kernel-node","local-service"]},"tunnel.start":{"supported":true,"since":1},"status":{"supported":true,"since":1}}},"meta":{"schema":1,"project":"argo"}}'
    exit 0 ;;
  tunnel)
    printf '{"ok":true,"code":"OK","message":"node attached","data":{"attached":true,"kind":"kernel-node","node":"x-vless01-cdn","project":"xray","ref":"xray:x-vless01-cdn","tunnel":"default","host":"%s","server":"%s","sni":"%s","port":443,"synced":true},"meta":{"schema":1,"project":"argo"}}\n' "$HOST" "$HOST" "$HOST"
    exit 0 ;;
  *)
    printf '%s\n' '{"ok":false,"code":"INVALID_ARGUMENT","message":"unexpected"}'
    exit 2 ;;
esac
'''


# =========================================================================== 1. 白名单
class JudgeWhitelistTests(unittest.TestCase):
    """协议资格（纯函数）：每类内核各一条合格 / 不合格，外加 Reality / 裸 TCP / UDP / ENC 互斥等硬约束。"""

    def assertEligible(self, project, proto, **kw):
        verdict = argo_attach.judge(project, proto, **kw)
        self.assertTrue(verdict["eligible"], f"{project}/{proto} {kw} 应该合格：{verdict}")
        self.assertEqual(verdict["reason"], "")
        return verdict

    def assertRejected(self, project, proto, **kw):
        verdict = argo_attach.judge(project, proto, **kw)
        self.assertFalse(verdict["eligible"], f"{project}/{proto} {kw} 应该不合格")
        self.assertTrue(verdict["reason"].strip(), "不合格必须给出原因")
        for banned in ("弃用", "deprecated"):
            self.assertNotIn(banned, verdict["reason"],
                             "用户可见文案里不许出现'已弃用'口径")
        return verdict

    # ---- xray（ws / httpupgrade / xhttp + tls|none；Reality、裸 TCP、SS 不合格）
    def test_xray_ws_tls_ok(self):
        self.assertEligible("xray", "vless", transport="ws", security="tls")

    def test_xray_vmess_httpupgrade_ok(self):
        self.assertEligible("xray", "vmess", transport="httpupgrade", security="tls")

    def test_xray_trojan_xhttp_ok(self):
        self.assertEligible("xray", "trojan", transport="xhttp", security="tls")

    def test_xray_ws_without_tls_still_http(self):
        # CDN 下 TLS 由 Cloudflare 提供：节点自己是 ws 就行
        self.assertEligible("xray", "vless", transport="ws", security="none")

    def test_xray_reality_rejected(self):
        verdict = self.assertRejected("xray", "vless", transport="xhttp", security="reality")
        self.assertIn("Reality", verdict["reason"])

    def test_xray_bare_tcp_rejected(self):
        verdict = self.assertRejected("xray", "vless", transport="raw", security="tls")
        self.assertIn("裸 TCP", verdict["reason"])

    def test_xray_grpc_rejected(self):
        self.assertRejected("xray", "vless", transport="grpc", security="tls")

    def test_xray_shadowsocks_rejected(self):
        self.assertRejected("xray", "shadowsocks", transport="tcp", security="tls")

    def test_xray_unknown_transport_rejected(self):
        self.assertRejected("xray", "vless", transport="", security="tls")

    # ---- mihomo（vless/trojan + ws；reality / snell / mieru 不合格）
    def test_mihomo_trojan_ws_ok(self):
        self.assertEligible("mihomo", "trojan", transport="ws", security="tls")

    def test_mihomo_cdn_proto_id_ok(self):
        # mihomo 的 CDN 档协议 id 形如 cdn-v-ws：传输可以只写在 id 里
        verdict = argo_attach.judge("mihomo", "cdn-v-ws", transport="ws", security="tls")
        self.assertTrue(verdict["eligible"], verdict)
        self.assertEqual(verdict["protocol"], "vless")

    def test_mihomo_reality_rejected(self):
        verdict = self.assertRejected("mihomo", "vless", transport="ws", security="reality")
        self.assertIn("Reality", verdict["reason"])

    def test_mihomo_snell_rejected(self):
        self.assertRejected("mihomo", "snell", transport="ws", security="tls")

    def test_mihomo_mieru_rejected(self):
        self.assertRejected("mihomo", "mieru", transport="ws", security="tls")

    # ---- sing-box（vless/vmess/trojan + ws；UDP 系不合格）
    def test_singbox_vless_ws_ok(self):
        self.assertEligible("sing-box", "vless", transport="ws", security="tls")

    def test_singbox_vmess_ws_ok(self):
        self.assertEligible("sing-box", "vmess", transport="ws", security="none")

    def test_singbox_tuic_rejected(self):
        self.assertRejected("sing-box", "tuic", transport="ws", security="tls")

    def test_singbox_hysteria2_rejected(self):
        self.assertRejected("sing-box", "hysteria2", transport="ws", security="tls")

    def test_singbox_tcp_rejected(self):
        self.assertRejected("sing-box", "vless", transport="tcp", security="tls")

    # ---- hysteria2：全部不合格（UDP/QUIC 过不了 CDN）
    def test_hysteria2_always_rejected(self):
        for transport, security in (("hysteria", "tls"), ("ws", "tls"), ("", "")):
            verdict = self.assertRejected("hysteria2", "hysteria2",
                                          transport=transport, security=security)
            self.assertIn("UDP", verdict["reason"])

    # ---- ENC（ML-KEM 会话加密）：能挂；只有"ENC + 回落"才不合格 -----------
    def test_enc_with_xhttp_is_eligible(self):
        """内核预置 ⑤（xhttp + tls + ECH + ML-KEM）是合法的 CDN 档，必须放行。"""
        verdict = self.assertEligible("xray", "vless", transport="xhttp",
                                      security="tls", enh="mlkem,ech")
        self.assertTrue(verdict["enc"], "回执里要能看出这个组合带 ENC")
        self.assertFalse(verdict["fallbacks"])

    def test_enc_with_ws_is_eligible(self):
        """ENC 是协议内层加密：换传输不影响它能不能挂。"""
        self.assertEligible("xray", "vless", transport="ws", security="tls",
                            enh="mlkem")

    def test_decryption_param_is_eligible(self):
        verdict = self.assertEligible("xray", "vless", transport="ws",
                                      security="tls",
                                      decryption="mlkem768x25519plus.native.600s")
        self.assertTrue(verdict["enc"])

    def test_enc_proto_id_is_read_as_vless(self):
        """`vlessenc` / `vless-enc` 是 vless 的档位写法，不是另一个协议。"""
        verdict = self.assertEligible("xray", "vlessenc", transport="xhttp",
                                      security="tls")
        self.assertEqual(verdict["protocol"], "vless")
        self.assertTrue(verdict["enc"])
        self.assertEligible("xray", "vless-enc", transport="ws", security="tls",
                            enh="mlkem")

    def test_enc_with_fallbacks_rejected(self):
        """内核原文：`"fallbacks" can not be used together with "decryption"`。"""
        verdict = self.assertRejected("xray", "vless", transport="xhttp",
                                      security="tls", enh="mlkem,ech",
                                      fallbacks='[{"dest":18080,"xver":0}]')
        self.assertIn("互斥", verdict["reason"])
        self.assertIn("回落", verdict["reason"])
        # 老的单条回落写法（fallback_dest）语义相同，一样要判掉
        self.assertRejected("xray", "vless", transport="ws", security="tls",
                            enh="mlkem", fallbacks="18080")

    def test_plain_preset_allows_fallbacks(self):
        """不带 ENC 的档位照旧可以配回落 —— 互斥只约束 ENC 那一侧。"""
        verdict = self.assertEligible("xray", "vless", transport="xhttp",
                                      security="tls", enh="none",
                                      fallbacks='[{"dest":18080,"xver":0}]')
        self.assertFalse(verdict["enc"])
        self.assertTrue(verdict["fallbacks"])

    def test_empty_fallback_receipt_is_not_configured(self):
        """创建回执里的空 fallbacks 统计对象/0 不能被当成"配了回落"。"""
        res = {
            "protocol": "vless", "transport": "xhttp", "security": "tls",
            "enh": "mlkem,ech", "decryption": "mlkem768x25519plus.native.600s.x",
            "fallbacks": {"source": None, "requested": 0, "applied": 0,
                          "entries": [], "dropped": None},
            "effective": {"fallbacks": 0, "enh": "mlkem,ech"},
            "fallback": {"dest": "", "name": "", "alpn": "", "path": "",
                         "xver": 0, "applied": False},
        }
        self.assertEqual(argo_attach._find_fallbacks(res, {"preset": "5"}), "")
        self.assertTrue(argo_attach.judge(
            "xray", "vless", transport="xhttp", security="tls",
            enh="mlkem,ech", decryption="mlkem768x25519plus.native.600s.x")["eligible"])
        res["fallbacks"]["entries"] = [{"dest": 18080, "xver": 0}]
        self.assertTrue(argo_attach._find_fallbacks(res, {"preset": "5"}))
        res["fallbacks"]["entries"] = []
        res["fallbacks"]["requested"] = 1
        self.assertTrue(argo_attach._find_fallbacks(res, {"preset": "5"}))

    def test_unknown_project_rejected(self):
        self.assertRejected("nginx", "vless", transport="ws", security="tls")

    def test_transport_can_be_embedded_in_proto_id(self):
        self.assertEligible("xray", "vless-ws", security="tls")


# =========================================================================== 2. 预置推导
class ExpectedFromSchemaTests(unittest.TestCase):
    """`expected()` 只读内核自己说的话：显式参数 > 选中的预置 > 字段默认值。"""

    def test_preset_params_win_over_field_defaults(self):
        exp = argo_attach.expected(XRAY_SCHEMA, {"preset": "1"})
        self.assertEqual(exp["transport"], "raw")
        self.assertEqual(exp["security"], "reality")
        self.assertEqual(exp["enh"], "mlkem,mldsa65")
        self.assertFalse(argo_attach.judge("xray", "vless", **exp)["eligible"])

    def test_cdn_preset_is_eligible(self):
        exp = argo_attach.expected(XRAY_SCHEMA, {"preset": "4"})
        self.assertEqual(exp["transport"], "xhttp")
        self.assertEqual(exp["security"], "tls")
        self.assertTrue(argo_attach.judge("xray", "vless", **exp)["eligible"])

    def test_field_default_is_used_when_no_preset_given(self):
        exp = argo_attach.expected(XRAY_SCHEMA, {})
        self.assertEqual(exp["transport"], "xhttp")
        self.assertEqual(exp["security"], "tls")

    def test_singbox_cert_reality_is_reality(self):
        schema = {
            "kernel": "sing-box", "proto": "vless",
            "presets": [], "fields": [
                {"name": "transport", "type": "enum",
                 "values": ["tcp", "ws"], "default": "tcp"},
                {"name": "cert", "type": "enum",
                 "values": ["reality", "self", "real"], "default": "reality"},
            ],
        }
        exp = argo_attach.expected(schema, {"transport": "ws", "cert": "reality"})
        self.assertEqual(exp["security"], "reality")
        self.assertFalse(argo_attach.judge("sing-box", "vless", **exp)["eligible"])
        exp2 = argo_attach.expected(schema, {"transport": "ws", "cert": "real"})
        self.assertTrue(argo_attach.judge("sing-box", "vless", **exp2)["eligible"])

    def test_preset_without_enh_does_not_inherit_the_default_preset_enc(self):
        """预置没写第 6 列（enh）≠ 带 ENC：派生字段的 default 属于**默认预置那一档**。

        2026-12-14 真机字段表实测：xray 预置 ⑦（ws + tls，没有 enh 列）被算成
        `enh=mlkem,mldsa65`（那是默认预置 ① 的值），于是 UI 会给 ws 档亮出 ENC 开关。
        """
        schema = {
            "kernel": "xray", "proto": "vless",
            "presets": [
                {"id": "1", "params": {"transport": "raw", "security": "reality",
                                       "enh": "mlkem,mldsa65"}},
                {"id": "7", "params": {"transport": "ws", "security": "tls"}},
            ],
            "fields": [
                {"name": "preset", "type": "enum", "values": ["1", "7"],
                 "default": "1", "group": "preset"},
                {"name": "transport", "type": "enum", "default": "raw",
                 "values": ["raw", "ws"], "derived": True},
                {"name": "security", "type": "enum", "default": "reality",
                 "values": ["reality", "tls"], "derived": True},
                {"name": "enh", "type": "text", "default": "mlkem,mldsa65",
                 "derived": True},
            ],
        }
        exp = argo_attach.expected(schema, {"preset": "7"})
        self.assertEqual(exp["transport"], "ws")
        self.assertEqual(exp["security"], "tls")
        self.assertEqual(exp["enh"], "", "没写 enh 的预置不许继承默认预置的 ENC")
        self.assertFalse(argo_attach.judge("xray", "vless", **exp)["enc"])

    def test_explicit_transport_wins(self):
        schema = dict(XRAY_SCHEMA)
        exp = argo_attach.expected(schema, {"transport": "raw"})
        self.assertEqual(exp["transport"], "raw")

    def test_mihomo_enc_bool_maps_to_enh(self):
        schema = {"kernel": "mihomo", "proto": "vless", "presets": [],
                  "fields": [{"name": "port", "type": "port"},
                             {"name": "enc", "type": "bool", "default": False}]}
        exp = argo_attach.expected(schema, {"enc": True})
        self.assertEqual(exp["enh"], "mlkem")
        exp["transport"] = "ws"
        v = argo_attach.judge("mihomo", "vless", **exp)
        self.assertTrue(v["eligible"])
        self.assertTrue(v["enc"])
        self.assertFalse(argo_attach.expected(schema, {})["enh"])


# =========================================================================== 3. 请求字段
class ParseRequestTests(unittest.TestCase):
    def test_default_tunnel_and_host(self):
        req = argo_attach.parse_request({"host": "tunnel.example.com"})
        self.assertEqual(req, {"tunnel": "default", "host": "tunnel.example.com"})

    def test_tunnel_name_kept(self):
        req = argo_attach.parse_request({"tunnel": "home", "host": "t.example.com"})
        self.assertEqual(req["tunnel"], "home")

    def test_host_required(self):
        with self.assertRaises(argo_attach.AttachError) as cm:
            argo_attach.parse_request({"tunnel": "default"})
        self.assertEqual(cm.exception.field, "host")
        self.assertEqual(cm.exception.code, "invalid_argument")

    def test_host_must_be_hostname(self):
        for bad in ("http://tunnel.example.com", "tunnel.example.com:443", "a b"):
            with self.assertRaises(argo_attach.AttachError, msg=bad):
                argo_attach.parse_request({"host": bad})

    def test_tunnel_name_rules(self):
        with self.assertRaises(argo_attach.AttachError) as cm:
            argo_attach.parse_request({"tunnel": "bad name!", "host": "t.example.com"})
        self.assertEqual(cm.exception.field, "tunnel")

    def test_not_a_dict(self):
        with self.assertRaises(argo_attach.AttachError):
            argo_attach.parse_request("attach please")


# =========================================================================== 4. 路由层
class _FakeDB:
    def __init__(self):
        self.calls: list[dict] = []

    def audit(self, actor, action, *, target="", result="", ip="", detail=None):
        self.calls.append({"actor": actor, "action": action, "target": target,
                           "result": result, "ip": ip, "detail": detail or {}})


class _Auth:
    def authenticate_user(self, req):
        req.ctx["user"] = {"id": 1, "username": "tester", "role": "admin"}
        return req.ctx["user"]

    def check_csrf(self, req):
        return None

    def require_admin(self, req):
        return None


class ApiBase(unittest.TestCase):
    """真实路由 + 假内核 + 假 argo（临时目录，不碰宿主）。"""

    schema = XRAY_SCHEMA

    def setUp(self):
        from pcc.config import CONFIG
        self.CONFIG = CONFIG
        self._role = CONFIG.role
        CONFIG.role = "server"
        self.tmp = tempfile.mkdtemp(prefix="pcc-argo-oncreate-")
        self.addCleanup(lambda: None)
        self.calls = []
        self._call = kernelcli.call
        self._caps = kernelcli.capabilities
        node_schema.invalidate()
        kernelcli.capabilities = lambda project, *a, **k: copy.deepcopy(CAPS_OK)
        kernelcli.call = self._fake_kernel
        self.db = _FakeDB()
        self._env = {k: os.environ.get(k) for k in
                     ("ARGO_ROOT", "FAKE_ARGO_LOG", "FAKE_ARGO_HOST")}
        for k in self._env:
            os.environ.pop(k, None)
        # 默认：这台机器没装 Argo（真实判据 = <root>/kctl.sh 不存在）
        os.environ["ARGO_ROOT"] = os.path.join(self.tmp, "nope")

    def tearDown(self):
        from pcc.config import CONFIG
        from pcc import role as role_mod
        kernelcli.call = self._call
        kernelcli.capabilities = self._caps
        node_schema.invalidate()
        CONFIG.role = self._role
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    # ---- 打桩 ----------------------------------------------------------
    def _fake_kernel(self, project, *args, **kw):
        self.calls.append((project, tuple(args), kw))
        if "schema" in args:
            return {"ok": True, "code": "OK", "message": "ok",
                    "data": copy.deepcopy(self.schema)}
        return {"ok": True, "code": "OK", "message": "created",
                "data": copy.deepcopy(CREATED)}

    def kernel_created(self) -> bool:
        return any("create" in c[1] and "schema" not in c[1] for c in self.calls)

    def install_fake_argo(self, host="tunnel.example.com") -> str:
        root = os.path.join(self.tmp, "opt-argo")
        os.makedirs(root, exist_ok=True)
        self.log = os.path.join(self.tmp, "argo-calls.txt")
        os.environ["ARGO_ROOT"] = root
        os.environ["FAKE_ARGO_LOG"] = self.log
        os.environ["FAKE_ARGO_HOST"] = host
        path = os.path.join(root, "kctl.sh")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(FAKE_ARGO_KCTL)
        os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR | stat.S_IRUSR)
        return path

    def argo_calls(self) -> list[str]:
        path = getattr(self, "log", "")
        if not path or not os.path.exists(path):
            return []
        with open(path, encoding="utf-8") as fh:
            return [ln.rstrip("\n") for ln in fh if ln.strip()]

    # ---- 打路由 --------------------------------------------------------
    def call(self, body, method="POST", path="/api/nodes/create"):
        from pcc import api_install
        from pcc.util import ApiError
        from pcc.web import App, Request

        ctx = type("Ctx", (), {"db": self.db, "hub": None, "reg": None,
                               "cfg": None, "probes": {}})()
        router = __import__("pcc.web", fromlist=["Router"]).Router()
        api_install.register(router, ctx)
        app = App(router, None)
        app.auth = _Auth()
        req = Request()
        req.method = method
        req.path = path
        req.query = {}
        req.body = b"" if body is None else json.dumps(body).encode("utf-8")
        req.headers = {"content-type": "application/json"}
        req.ctx = {"user": {"username": "tester", "role": "admin"}, "csrf": True}
        req.client_ip = "127.0.0.1"
        try:
            resp = app.handle(req)
        except ApiError as e:
            return e.status, {"error": {"code": e.code, "message": e.message,
                                        "detail": e.detail}}
        return getattr(resp, "status", 200), resp.body


class ArgoEligibilityEndpointTests(ApiBase):
    """`POST /api/node-schema/argo-eligibility`：只读资格检查，复用同一份 judge/expected。"""

    def test_cdn_preset_is_eligible_even_when_argo_is_not_installed(self):
        # 单纯资格与 Argo 是否安装无关：没装 Argo 也应返回 eligible=true，
        # 由表单再决定是否显示/灰掉开关。
        status, body = self.call(
            {"project": "xray", "proto": "vless", "params": {"preset": "4"}},
            path="/api/node-schema/argo-eligibility")
        self.assertEqual(status, 200, body)
        self.assertTrue(body["eligible"], body)
        self.assertEqual(body["reason"], "")
        self.assertEqual(body["transport"], "xhttp")
        self.assertEqual(body["security"], "tls")
        self.assertFalse(self.kernel_created(), "只读检查不能建节点")

    def test_reality_preset_is_ineligible_with_human_reason(self):
        status, body = self.call(
            {"project": "xray", "proto": "vless", "params": {"preset": "6"}},
            path="/api/node-schema/argo-eligibility")
        self.assertEqual(status, 200, body)
        self.assertFalse(body["eligible"])
        self.assertIn("Reality", body["reason"])
        self.assertFalse(self.kernel_created())

    def test_bare_tcp_preset_is_ineligible(self):
        status, body = self.call(
            {"project": "xray", "proto": "vless", "params": {"preset": "1"}},
            path="/api/node-schema/argo-eligibility")
        self.assertEqual(status, 200, body)
        self.assertFalse(body["eligible"])
        self.assertIn("裸 TCP", body["reason"])
        self.assertFalse(self.kernel_created())

    def test_unsupported_schema_is_not_eligible(self):
        self.schema = {"kernel": "xray", "proto": "vless",
                       "protocols": ["vless"], "fields": [], "presets": []}
        node_schema.invalidate()
        status, body = self.call(
            {"project": "xray", "proto": "vless", "params": {}},
            path="/api/node-schema/argo-eligibility")
        self.assertEqual(status, 200, body)
        self.assertFalse(body["eligible"])
        self.assertTrue(body["reason"])
        self.assertFalse(body["schema_supported"])


class TunnelAttachActionGateTests(unittest.TestCase):
    """`tunnel.attach.node` 的写入口也必须按真实节点判 CDN 资格。"""

    class _DB:
        def __init__(self, rows):
            self.rows = rows

        def q(self, sql, args=()):
            if "FROM nodes" not in sql:
                return []
            return [r for r in self.rows
                    if r.get("project_id") == args[1] and r.get("role") == "server"]

    def _gate(self, rows, node="n1", project="xray"):
        from pcc import api_tasks
        ctx = type("Ctx", (), {"db": self._DB(rows)})()
        api_tasks._gate_tunnel_attach_node(
            ctx, "h1", "argo",
            {"node": node, "project": project, "name": "default"})

    def test_reality_node_is_rejected_with_clear_error(self):
        from pcc.util import ApiError
        rows = [{"project_id": "xray", "role": "server", "node_key": "n1.json",
                 "name": "n1", "protocol": "vless", "transport": "xhttp",
                 "security": "reality"}]
        with self.assertRaises(ApiError) as cm:
            self._gate(rows)
        self.assertEqual(cm.exception.status, 409)
        self.assertEqual(cm.exception.code, "argo_ineligible")
        self.assertIn("Reality", str(cm.exception))

    def test_cdn_node_is_allowed(self):
        rows = [{"project_id": "xray", "role": "server", "node_key": "n1.json",
                 "name": "n1", "protocol": "vless", "transport": "xhttp",
                 "security": "tls"}]
        self._gate(rows)  # 不抛就是合格

    def test_node_missing_from_ledger_is_left_to_argo(self):
        self._gate([], node="not-in-db")


class CreateWithArgoTests(ApiBase):
    # ---- 合格 + 真调用：argv 与回执都要对 ---------------------------------
    def test_attach_is_called_with_documented_argv(self):
        self.install_fake_argo()
        status, body = self.call({
            "project": "xray", "proto": "vless",
            "params": {"preset": "4"},
            "attach_argo": {"host": "tunnel.example.com"},
        })
        self.assertEqual(status, 200, body)
        self.assertEqual(body["node"], "x-vless01-cdn")
        self.assertTrue(self.kernel_created(), "节点必须先建出来")
        self.assertEqual({k: body["argo"].get(k) for k in ("ok", "host")},
                         {"ok": True, "host": "tunnel.example.com"})
        self.assertIn("ready", body["argo"], "新增 landing 登记后，回执要带 argo.ready")
        attach_lines = [c for c in self.argo_calls() if c.startswith("tunnel attach")]
        self.assertEqual(len(attach_lines), 1, self.argo_calls())
        argv = attach_lines[0]
        self.assertIn("--node x-vless01-cdn", argv)
        self.assertIn("--project xray", argv)
        self.assertTrue(argv.endswith("--json"), argv)
        # host 只用于核对：argo 的 kernel-node attach 不接受调用方指定主机名
        self.assertNotIn("--host", argv)

    def test_tunnel_name_goes_to_argv(self):
        self.install_fake_argo()
        status, body = self.call({
            "project": "xray", "proto": "vless", "params": {"preset": "4"},
            "attach_argo": {"tunnel": "home", "host": "tunnel.example.com"},
        })
        self.assertEqual(status, 200, body)
        argv = [c for c in self.argo_calls() if c.startswith("tunnel attach")][0]
        self.assertIn("--name home", argv)

    def test_default_tunnel_adds_no_name_flag(self):
        self.install_fake_argo()
        self.call({"project": "xray", "proto": "vless", "params": {"preset": "4"},
                   "attach_argo": {"tunnel": "default", "host": "tunnel.example.com"}})
        argv = [c for c in self.argo_calls() if c.startswith("tunnel attach")][0]
        self.assertNotIn("--name", argv)

    # ---- 不勾就不挂：一键全协议那条路完全不受影响 -------------------------
    def test_no_attach_no_argo_call(self):
        self.install_fake_argo()
        status, body = self.call({"project": "xray", "proto": "vless",
                                  "params": {"preset": "4"}})
        self.assertEqual(status, 200, body)
        self.assertNotIn("argo", body, "没勾就不该有 argo 回执")
        self.assertEqual(self.argo_calls(), [], "没勾就一次 Argo 都不该调")

    # ---- Argo 没装：创建成功 + 如实写原因 ----------------------------------
    def test_argo_missing_still_creates_node(self):
        os.environ["ARGO_ROOT"] = os.path.join(self.tmp, "definitely-missing")
        status, body = self.call({
            "project": "xray", "proto": "vless", "params": {"preset": "4"},
            "attach_argo": {"host": "tunnel.example.com"},
        })
        self.assertEqual(status, 200, body)
        self.assertEqual(body["node"], "x-vless01-cdn", "创建本身不能失败")
        self.assertTrue(self.kernel_created())
        argo = body["argo"]
        self.assertFalse(argo["ok"])
        self.assertEqual(argo["host"], "tunnel.example.com")
        self.assertIn("Argo 未安装", argo["reason"])
        # 回执字段齐全：ok / host / reason
        self.assertTrue({"ok", "host", "reason"} <= set(argo))

    # ---- 不合格：400 + eligible=false + 根本没建 --------------------------
    def test_ineligible_rejected_before_create(self):
        status, body = self.call({
            "project": "xray", "proto": "vless",
            "params": {"preset": "6"},   # XHTTP + REALITY
            "attach_argo": {"host": "tunnel.example.com"},
        })
        self.assertEqual(status, 400, body)
        err = body["error"]
        self.assertEqual(err["code"], "invalid_argument")
        self.assertFalse(err["detail"]["eligible"])
        self.assertTrue(err["detail"]["reason"])
        self.assertFalse(err["detail"]["data"]["eligible"])
        self.assertIn("Reality", err["detail"]["reason"])
        self.assertFalse(self.kernel_created(), "不合格必须一单都不建（不留半成品）")
        self.assertEqual(self.argo_calls(), [])
        # 审计里能看出"因为资格被拒"
        self.assertTrue(any(c["result"] == "ineligible" for c in self.db.calls))

    def test_ineligible_bare_tcp_rejected(self):
        status, body = self.call({
            "project": "xray", "proto": "vless", "params": {"preset": "1"},
            "attach_argo": {"host": "tunnel.example.com"},
        })
        self.assertEqual(status, 400, body)
        self.assertFalse(body["error"]["detail"]["eligible"])
        self.assertFalse(self.kernel_created())

    def test_bad_attach_request_is_400(self):
        status, body = self.call({"project": "xray", "proto": "vless",
                                  "params": {"preset": "4"},
                                  "attach_argo": {"tunnel": "default"}})
        self.assertEqual(status, 400, body)
        self.assertEqual(body["error"]["code"], "invalid_argument")
        self.assertEqual(body["error"]["detail"]["field"], "host")
        self.assertFalse(self.kernel_created())

    # ---- ENC：预置 ⑤（XHTTP + TLS + ECH + ML-KEM）能挂；同时带回落 → 整单拒 ----
    def test_enc_preset_can_attach(self):
        """ENC 不是"直连特性"：内核预置 ⑤ 就是 CDN 档，挂上去合法。"""
        self.install_fake_argo()
        status, body = self.call({
            "project": "xray", "proto": "vless", "params": {"preset": "5"},
            "attach_argo": {"host": "tunnel.example.com"},
        })
        self.assertEqual(status, 200, body)
        self.assertTrue(self.kernel_created())
        self.assertEqual({k: body["argo"].get(k) for k in ("ok", "host")},
                         {"ok": True, "host": "tunnel.example.com"})
        self.assertIn("ready", body["argo"], "新增 landing 登记后，回执要带 argo.ready")

    def test_enc_with_fallbacks_rejected_before_create(self):
        """ENC 与回落互斥：判据在**建之前**，不留半成品。"""
        self.install_fake_argo()
        status, body = self.call({
            "project": "xray", "proto": "vless",
            "params": {"preset": "5", "fallbacks": [{"dest": 18080, "xver": 0}]},
            "attach_argo": {"host": "tunnel.example.com"},
        })
        self.assertEqual(status, 400, body)
        reason = body["error"]["detail"]["reason"]
        self.assertIn("互斥", reason)
        self.assertIn("回落", reason)
        self.assertFalse(self.kernel_created(), "互斥组合必须一单都不建")
        self.assertEqual(self.argo_calls(), [])

    # ---- 兼容：attach_argo 混在 params 里也认（不在内核字段表里） ----------
    def test_attach_inside_params_is_accepted(self):
        self.install_fake_argo()
        status, body = self.call({
            "project": "xray", "proto": "vless",
            "params": {"preset": "4", "attach_argo": {"host": "tunnel.example.com"}},
        })
        self.assertEqual(status, 200, body)
        self.assertTrue(body["argo"]["ok"])
        self.assertEqual(len([c for c in self.argo_calls()
                              if c.startswith("tunnel attach")]), 1)

    # ---- 域名对不上：不报"挂好了" ----------------------------------------
    def test_host_mismatch_is_reported(self):
        self.install_fake_argo(host="other.example.com")
        status, body = self.call({
            "project": "xray", "proto": "vless", "params": {"preset": "4"},
            "attach_argo": {"host": "tunnel.example.com"},
        })
        self.assertEqual(status, 200, body)
        argo = body["argo"]
        self.assertFalse(argo["ok"], "节点指的是别的域名，不能说挂好了")
        self.assertEqual(argo["host"], "other.example.com")
        self.assertIn("other.example.com", argo["reason"])

    # ---- 审计：挂了什么、结果如何 ----------------------------------------
    def test_audit_records_attach_outcome(self):
        self.install_fake_argo()
        self.call({"project": "xray", "proto": "vless", "params": {"preset": "4"},
                   "attach_argo": {"host": "tunnel.example.com"}})
        ok = [c for c in self.db.calls if c["result"] == "ok"]
        self.assertEqual(len(ok), 1)
        self.assertTrue(ok[0]["detail"]["argo"]["ok"])


# =========================================================================== 5. tunnel.attach
class TunnelAttachBindingTests(ApiBase):
    """`tunnel.attach()` 自己也要走能力闸门（不假成功）。"""

    def test_refuses_when_not_installed(self):
        with self.assertRaises(tunnel.Unsupported) as cm:
            tunnel.attach(node="n1", project="xray")
        self.assertEqual(cm.exception.code, "not_installed")
        self.assertIn("Argo 未安装", str(cm.exception))

    def test_attaches_with_fake_argo(self):
        self.install_fake_argo()
        res = tunnel.attach(node="n1", project="xray", tunnel_name="home")
        self.assertTrue(res["ok"])
        self.assertEqual(res["host"], "tunnel.example.com")
        argv = [c for c in self.argo_calls() if c.startswith("tunnel attach")][0]
        self.assertIn("--node n1 --project xray", argv)
        self.assertIn("--name home", argv)

    def test_empty_node_is_rejected_before_argo(self):
        self.install_fake_argo()
        with self.assertRaises(tunnel.Invalid):
            tunnel.attach(node="", project="xray")
        self.assertEqual(self.argo_calls(), [])


if __name__ == "__main__":
    unittest.main()
