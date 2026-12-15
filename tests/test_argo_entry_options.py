"""`GET /api/argo/entry-options` —— Argo 工作区「新建公网入口」的清单（R6-C）。

用户原话（需求真源）：
    「他每个创建都会有这个 ARGO 的选项，但是有很多都不支持啊……要不你单独做一个区域，
      做 Argo 联动性的东西。就放在 Argo 的区域里面，我点击，然后选择内核。选择协议和
      传输方式。这里的传输方式和协议，我需要你在这里做区分，**只支持 Argo 的传输与协议
      才在这里显示**。」

所以这份测试盯的不是"字段齐不齐"，而是**它敢不敢乱给**：

  1. **形状**：`{ok, data:{kernel[], tunnels[], landing, notes[]}}`；
     `kernel[].protocols[].options[].params` 是能**原样**进
     `POST /api/nodes/create` 的 params。
  2. **只给能挂的**：reality / 裸 TCP / grpc / Hysteria2 一个都不许出现 ——
     它们本来就被 `argo_attach.judge()` 判掉（数据源上就不给，不是前端灰按钮）。
  3. **单一真源**：协议/传输清单来自 `argo_attach.WHITELIST`，档位来自内核自报的
     字段表；这里用**内核预置表**喂进去，断言"预置里 reality 的那几档没被列出来"。
  4. **params 真的能提交**：每个档位的 params 过一遍 `node_schema.validate()`
     必须 0 错（派生字段、未知键都不许混进去 —— 那是会被内核整单拒的）。
  5. **ENC 只在验过的内核上出现**（xray VLESS 预置 ⑤），并且带 ENC 的档位不许
     同时声称能配回落（内核里 fallbacks 与 decryption 硬互斥）。
  6. **隧道/伪装页说的是真状态**：域名/是否运行/路由数来自 argo，不猜。

全部打桩：假内核（`kctl server node schema`）+ 临时目录里的假 argo kctl。
不装 argo、不碰 /opt、不写任何真实状态。
"""
from __future__ import annotations

import copy
import json
import os
import shutil
import stat
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from pcc import api_argo, kernelcli, node_schema  # noqa: E402
from pcc.web import Router  # noqa: E402

#: Xray VLESS 的字段表（形状照契约：transport/security/enh/flow 是 derived，
#: 真源是预置；预置内容照内核 `conf/lib/preset.sh` 的现网档位）。
XRAY_VLESS = {
    "kernel": "xray", "proto": "vless", "protocol_label": "VLESS",
    "protocols": ["vless", "vmess", "trojan", "shadowsocks"],
    "presets": [
        {"id": "1", "label": "① 隐匿优先 · REALITY + Vision + 后量子",
         "params": {"transport": "raw", "security": "reality", "enh": "mlkem,mldsa65"}},
        {"id": "4", "label": "④ CDN 友好 · XHTTP + TLS",
         "params": {"transport": "xhttp", "security": "tls", "enh": "none"}},
        {"id": "5", "label": "⑤ CDN + ECH + 后量子",
         "params": {"transport": "xhttp", "security": "tls", "enh": "mlkem,ech"}},
        {"id": "6", "label": "⑥ REALITY + XHTTP 上下行分离",
         "params": {"transport": "xhttp", "security": "reality", "enh": "none"}},
        {"id": "7", "label": "⑦ WS + TLS", "params": {"transport": "ws",
                                                      "security": "tls", "enh": "none"}},
        {"id": "8", "label": "⑧ gRPC + TLS", "params": {"transport": "grpc",
                                                        "security": "tls", "enh": "none"}},
        {"id": "9", "label": "⑨ HTTPUpgrade + TLS",
         "params": {"transport": "httpupgrade", "security": "tls", "enh": "none"}},
        {"id": "10", "label": "⑩ 裸 TCP + TLS + Vision",
         "params": {"transport": "raw", "security": "tls", "enh": "vision"}},
    ],
    "fields": [
        {"name": "preset", "label": "预置档", "type": "enum",
         "values": ["1", "4", "5", "6", "7", "8", "9", "10"], "default": "1",
         "group": "preset"},
        {"name": "transport", "label": "传输", "type": "enum",
         "values": ["raw", "xhttp", "ws", "grpc", "httpupgrade"], "default": "raw",
         "group": "transport", "derived": True},
        {"name": "security", "label": "安全层", "type": "enum",
         "values": ["reality", "tls", "none"], "default": "reality",
         "group": "security", "derived": True},
        {"name": "enh", "label": "加密增强", "type": "text", "default": "",
         "group": "advanced", "derived": True},
        {"name": "port", "label": "监听端口", "type": "port", "default": None,
         "group": "basic"},
        {"name": "domain", "label": "域名 / SNI", "type": "domain", "default": "",
         "group": "security"},
        {"name": "tier", "label": "接入方式", "type": "enum", "default": "cdn",
         "group": "basic", "values": ["cdn", "nginx", "loopback"]},
    ],
    "meta": {"schema": 1},
}

#: Sing-box：没有预置，传输是普通字段；`cert` 就是安全层（默认 reality）。
SINGBOX_VLESS = {
    "kernel": "sing-box", "proto": "vless", "protocol_label": "VLESS",
    "presets": [],
    "fields": [
        {"name": "port", "label": "监听端口", "type": "port", "default": None,
         "group": "basic"},
        {"name": "cert", "label": "证书模式", "type": "enum", "default": "reality",
         "group": "security", "values": ["reality", "self", "real"]},
        {"name": "domain", "label": "域名 / 证书名", "type": "domain",
         "default": None, "group": "security"},
        {"name": "transport", "label": "传输", "type": "enum", "default": "tcp",
         "group": "transport", "values": ["tcp", "ws"]},
    ],
    "meta": {"schema": 1},
}

#: Mihomo：连传输开关都没有（档位由协议名固定），只有 port/enc/self_sign 之类。
MIHOMO_VLESS = {
    "kernel": "mihomo", "proto": "vless", "protocol_label": "VLESS",
    "presets": [],
    "fields": [
        {"name": "port", "label": "监听端口", "type": "port", "default": None,
         "group": "basic"},
        {"name": "enc", "label": "后量子会话加密 (ENC)", "type": "bool",
         "default": False, "group": "advanced", "advanced": True},
        {"name": "self_sign", "label": "使用自签证书", "type": "bool",
         "default": True, "group": "cert"},
    ],
    "meta": {"schema": 1},
}

SCHEMAS = {
    ("xray", "vless"): XRAY_VLESS,
    ("sing-box", "vless"): SINGBOX_VLESS,
    ("mihomo", "vless"): MIHOMO_VLESS,
}

CAPS_OK = {"commands": {
    "server.node.schema": {"supported": True},
    "server.node.create.params": {"supported": True},
}}

#: 假 argo kctl：只回单行 JSON 信封（一年前的形状，够 entry-options 用）。
FAKE_ARGO_KCTL = r'''#!/usr/bin/env bash
set -uo pipefail
emit(){ printf '%s\n' "$1"; }
case "${1:-}" in
  version)
    emit '{"ok":true,"code":"OK","message":"argo version","data":{"version":"0.2.0","schema":1,"unit":"argo-tunnel.service","supervisor":"systemd","cloudflared":{"installed":true,"version":"2026.12.0","path":"/usr/local/bin/cloudflared"}}}' ;;
  tunnels)
    emit '{"ok":true,"code":"OK","message":"tunnels","data":{"count":2,"default_name":"default","model":"one-tunnel-many-hostnames","tunnels":[{"name":"default","mode":"quick","domain":"tunnel.example.com","state":"running","running":true,"uptime_s":60,"reconnects":0,"stale":false,"origin":{"port":18080,"proto":"http","host":"127.0.0.1"},"hosts":[],"routes":3},{"name":"home","mode":"named","domain":null,"state":"stopped","running":false,"uptime_s":0,"reconnects":0,"stale":false,"origin":{"port":18080,"proto":"http","host":"127.0.0.1"},"hosts":[],"routes":0}]}}' ;;
  links) emit '{"ok":true,"code":"OK","message":"links","data":{"count":0,"links":[]}}' ;;
  journal) emit '{"ok":true,"code":"OK","message":"journal","data":{"events":[],"total":0,"keep":200}}' ;;
  capabilities) emit '{"ok":true,"code":"OK","message":"caps","data":{"commands":{"tunnel.attach":{"supported":true}},"supervisor":"systemd"}}' ;;
  *) emit '{"ok":false,"code":"INVALID_ARGUMENT","message":"unexpected"}'; exit 2 ;;
esac
'''

#: 让 `_FakeReq` 与既有测试同口径（handler 只用到 q/q_bool）。
class _FakeReq:
    def __init__(self, query: dict | None = None):
        self.query = {k: [v] for k, v in (query or {}).items()}

    def q(self, name, default=None):
        vals = self.query.get(name)
        return vals[0] if vals else default

    def q_int(self, name, default=0):
        try:
            return int(self.q(name, str(default)) or default)
        except Exception:
            return default

    def q_bool(self, name, default=False):
        v = (self.q(name) or '').lower()
        return default if not v else v in ('1', 'true', 'yes', 'on')


class EntryOptionsTests(unittest.TestCase):
    """真路由 + 假内核字段表 + 假 argo 安装树（临时目录，不碰宿主）。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pcc-r6-argo-entry-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        root = os.path.join(self.tmp, "argo")
        os.makedirs(root, exist_ok=True)
        kctl = os.path.join(root, "kctl.sh")
        with open(kctl, "w", encoding="utf-8") as fh:
            fh.write(FAKE_ARGO_KCTL)
        os.chmod(kctl, os.stat(kctl).st_mode | stat.S_IXUSR | stat.S_IRUSR)

        self._env = {k: os.environ.get(k) for k in ("ARGO_ROOT", "ARGO_PREFIX")}
        os.environ["ARGO_ROOT"] = root
        os.environ.pop("ARGO_PREFIX", None)

        def restore():
            for k, v in self._env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

        self.addCleanup(restore)

        # ---- 打桩内核：schema 走假字段表，其它调用一律不许发生 --------------
        self._call = kernelcli.call
        self._caps = kernelcli.capabilities
        self.schema_calls: list[tuple[str, ...]] = []
        kernelcli.capabilities = lambda project, *a, **k: copy.deepcopy(CAPS_OK)
        kernelcli.call = self._fake_kernel

        def restore_kernel():
            kernelcli.call = self._call
            kernelcli.capabilities = self._caps
            node_schema.invalidate()

        self.addCleanup(restore_kernel)
        node_schema.invalidate()
        api_argo.reset_cache()

    def _fake_kernel(self, project, *args, **kw):
        self.schema_calls.append((project, *[str(a) for a in args]))
        if "schema" not in args:
            raise AssertionError(f"entry-options 只该读字段表，不该调 {args}")
        proto = args[args.index("--proto") + 1] if "--proto" in args else ""
        doc = SCHEMAS.get((project, str(proto)))
        if doc is None:
            raise kernelcli.CliError(project, "UNSUPPORTED",
                                    f"{project} 没有 {proto} 的字段表")
        return {"ok": True, "code": "OK", "message": "ok", "data": copy.deepcopy(doc)}

    # ---- 入口 ----------------------------------------------------------
    def handler(self):
        router = Router()
        api_argo.register(router, ctx=None)
        return {r.pattern: r.handler for r in router.routes}["/api/argo/entry-options"]

    def doc(self, **query) -> dict:
        return self.handler()(_FakeReq(query))

    # ---- 工具 ----------------------------------------------------------
    @staticmethod
    def kernel(doc: dict, kid: str) -> dict | None:
        return next((k for k in doc["data"]["kernel"] if k["id"] == kid), None)

    @staticmethod
    def proto(doc: dict, kid: str, pid: str) -> dict | None:
        k = EntryOptionsTests.kernel(doc, kid)
        if not k:
            return None
        return next((p for p in k["protocols"] if p["id"] == pid), None)

    def all_options(self, doc: dict) -> list[dict]:
        out = []
        for k in doc["data"]["kernel"]:
            for p in k["protocols"]:
                for o in p["options"]:
                    out.append({"kernel": k["id"], "proto": p["id"], **o})
        return out

    # =============================================================== 1. 形状
    def test_shape_is_ok_data_kernel_tunnels_landing_notes(self):
        doc = self.doc()
        self.assertTrue(doc["ok"])
        self.assertEqual(set(doc["data"]), {"kernel", "tunnels", "landing", "notes"})
        self.assertIsInstance(doc["data"]["kernel"], list)
        self.assertIsInstance(doc["data"]["tunnels"], list)
        self.assertIsInstance(doc["data"]["landing"], dict)
        self.assertIsInstance(doc["data"]["notes"], list)
        self.assertTrue(doc["data"]["notes"], "约束说明不能是空的（人要能看懂为什么缺项）")

    def test_kernel_protocol_option_fields_are_all_present(self):
        doc = self.doc()
        k = self.kernel(doc, "xray")
        self.assertEqual(k["label"], "Xray")
        p = self.proto(doc, "xray", "vless")
        self.assertEqual(set(p), {"id", "label", "transports", "enc", "fallback",
                                  "options", "port", "domain", "tier"})
        self.assertEqual(p["transports"], ["ws", "httpupgrade", "xhttp"])
        self.assertTrue(p["port"])
        self.assertTrue(p["domain"])
        self.assertEqual(p["tier"], "cdn")
        for o in p["options"]:
            self.assertEqual(set(o), {"label", "transport", "security", "enc",
                                      "fallback", "params"})

    # =============================================================== 2. 只给能挂的
    def test_no_reality_no_raw_no_grpc_options(self):
        """reality / 裸 TCP / gRPC 在内核预置表里都有，但**一个都不许**进清单。"""
        doc = self.doc()
        for o in self.all_options(doc):
            self.assertNotEqual(o["security"], "reality",
                                f"{o['kernel']}/{o['proto']} 列出了 Reality 档：{o}")
            self.assertIn(o["transport"], ("ws", "xhttp", "httpupgrade"),
                          f"列出了过不了 CDN 的传输：{o}")
        # 预置 1（raw+reality）、6（xhttp+reality）、8（grpc）、10（raw+tls）都被判掉
        ids = {str(o["params"].get("preset")) for o in self.all_options(doc)
               if o["kernel"] == "xray"}
        self.assertEqual(ids, {"4", "5", "7", "9"})

    def test_hysteria2_never_appears(self):
        """Hysteria2 走 UDP：清单里连内核这一级都不该出现。"""
        doc = self.doc()
        self.assertNotIn("hysteria2", [k["id"] for k in doc["data"]["kernel"]])
        for k in doc["data"]["kernel"]:
            self.assertTrue(k["protocols"], f"{k['id']} 没有协议就不该列出来")

    def test_every_kernel_entry_has_at_least_one_option(self):
        doc = self.doc()
        for k in doc["data"]["kernel"]:
            for p in k["protocols"]:
                self.assertTrue(p["options"], f"{k['id']}/{p['id']} 列了协议却没有档位")
                self.assertTrue(p["transports"], f"{k['id']}/{p['id']} 没有传输")
                # transports 只能来自 options 里真有的传输（不是抄白名单）
                used = {str(o["transport"]) for o in p["options"]}
                self.assertEqual(set(p["transports"]), used)

    # =============================================================== 3. 单一真源
    def test_protocols_come_from_the_whitelist(self):
        from pcc import argo_attach
        doc = self.doc()
        for k in doc["data"]["kernel"]:
            allowed = set(argo_attach.WHITELIST[k["id"]]["protocols"])
            got = {p["id"] for p in k["protocols"]}
            self.assertLessEqual(got, allowed,
                                 f"{k['id']} 列出了白名单外的协议：{got - allowed}")

    def test_unreadable_schema_is_a_note_not_a_fake_combo(self):
        """内核读不到字段表 → 写进 notes，绝不给一个"猜的"档位。"""
        doc = self.doc()
        joined = "\n".join(doc["data"]["notes"])
        # xray 的 vmess/trojan 在打桩里没有字段表 → 只留说明
        self.assertIn("vmess", joined)
        for k in doc["data"]["kernel"]:
            for p in k["protocols"]:
                self.assertTrue(p["options"])

    # =============================================================== 4. params 可用
    def test_option_params_survive_node_schema_validate(self):
        """每个档位的 params 都能过 PCC 的提前拦截（派生字段/未知键都会被拒）。"""
        doc = self.doc()
        for o in self.all_options(doc):
            schema = SCHEMAS[(o["kernel"], o["proto"])]
            _clean, errors = node_schema.validate(schema, dict(o["params"]))
            self.assertEqual(errors, [], f"{o['kernel']}/{o['proto']} {o['params']} 不是合法提交")

    # =============================================================== 5. ENC
    def test_enc_only_on_xray_and_marked_eligible(self):
        doc = self.doc()
        p = self.proto(doc, "xray", "vless")
        self.assertTrue(p["enc"], "Xray VLESS 有 ENC 档（预置 ⑤），必须报出来")
        enc = [o for o in p["options"] if o["enc"]]
        self.assertEqual([str(o["params"].get("preset")) for o in enc], ["5"])
        # Mihomo 的字段表有布尔 enc → 同一传输要出现一条带 ENC 的档位
        m = self.proto(doc, "mihomo", "vless")
        self.assertTrue(m["enc"])
        self.assertTrue(any(o["enc"] and o["params"].get("enc") is True
                            for o in m["options"]))

    def test_enc_option_never_claims_fallback(self):
        """ENC 与回落内核级互斥：带 ENC 的档位不许同时说"能配回落"。"""
        doc = self.doc()
        for o in self.all_options(doc):
            if o["enc"]:
                self.assertFalse(o["fallback"], f"ENC 档位声称能配回落：{o}")
            else:
                self.assertTrue(o["fallback"])

    def test_enc_transport_is_xhttp_and_plain_transport_still_offered(self):
        doc = self.doc()
        p = self.proto(doc, "xray", "vless")
        for t in ("xhttp", "ws", "httpupgrade"):
            self.assertIn(t, p["transports"])
        for o in p["options"]:
            if o["enc"]:
                self.assertEqual(o["transport"], "xhttp")
                self.assertEqual(o["security"], "tls")

    # =============================================================== 6. 真状态
    def test_tunnels_and_landing_are_real_readings(self):
        doc = self.doc()
        rows = {t["name"]: t for t in doc["data"]["tunnels"]}
        self.assertEqual(rows["default"]["domain"], "tunnel.example.com")
        self.assertTrue(rows["default"]["running"])
        self.assertEqual(rows["default"]["routes"], 3)
        self.assertIsNone(rows["home"]["domain"], "没有域名就报 None，不许编")
        self.assertFalse(rows["home"]["running"])
        landing = doc["data"]["landing"]
        self.assertIn("running", landing)
        self.assertIsInstance(landing["port"], int)

    # =============================================================== 7. 缓存
    def test_cache_is_short_and_fresh_bypasses_it(self):
        first = self.doc()
        self.assertFalse(first["cached"])
        again = self.doc()
        self.assertTrue(again["cached"], "字段表不该每刷新一次就重读一遍")
        fresh = self.doc(fresh="1")
        self.assertFalse(fresh["cached"])
        self.assertLessEqual(api_argo.OPTIONS_TTL, 60.0)

    # =============================================================== 8. 权限
    def test_endpoint_is_admin_only(self):
        router = Router()
        api_argo.register(router, ctx=None)
        route = next(r for r in router.routes if r.pattern == "/api/argo/entry-options")
        self.assertEqual(route.auth, "admin",
                         "这一块的下一个动作是建入口（admin 写操作）")


if __name__ == "__main__":
    unittest.main()
