"""端口放行 / 撤销放行（PCC 2.1 · 用户诉求"它没有自动去开放端口"）。

对应用户原话：
  "你做的这个启动放行我很喜欢，但是它没有自动去开放端口。有什么好的方法吗？"
  → 「节点」Tab 里 `first_port_open=false` 的行不再只是静态提示，而是「放行端口」按钮：
    影响预览 → `kctl server firewall allow` → 三态；撤销走 `deny`，只删 `pcc-auto-<port>`。

这里断言的都是**接口契约**（不是实现细节）：
  * allow/deny 的唯一路径是 `kctl server firewall allow|deny --port P --proto X`（argv 逐字断言）；
  * 三态：OK / PARTIAL_APPLY（部分后端成功，列出哪些成功哪些失败）/ APPLY_FAILED（内核原文）
    / NOT_VERIFIED（规则写了但复查没看到）；
  * backend=multiple 时逐后端报告，UI 能据此说"ufw 成功、nftables 失败"；
  * **云安全组在主机之外**这句话每次都在（响应 + 总览 + 影响预览里都不会漏）；
  * 幂等：重复 allow → changed:false；重复 deny → changed:false（skipped not_present）；
  * 能力缺失（老 kctl）→ 409 + 原因；client 角色 → 403；区间 → 400 且**零 kctl 写调用**。

数据全部来自**假 kctl.sh**（只按 argv 输出写死 JSON + 记录 argv），不碰本机防火墙。
"""
from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

ENV_KCTL = "PCC_KERNEL_HYSTERIA2_KCTL"
ENV_DATA = "PCC_TEST_FW_DATA"
ENV_REC = "PCC_TEST_FW_REC"

#: 两个节点：default 已放行、hop1 未放行（就是会有「放行端口」按钮的那一行）
NODES = {
    "count": 2,
    "nodes": [
        {"name": "default", "file": "/etc/hysteria/config.yaml", "listen": ":443",
         "sni": "bing.com", "protocol": "hysteria2", "state": "active", "active": True,
         "enabled": "enabled", "unit": "hysteria-server.service",
         "cert": "/etc/hysteria/server.crt", "cert_mode": "selfsigned",
         "cert_source": "", "cert_stale": None,
         "hop": {"enabled": False, "range": "", "first_port": 443, "range_length": 1},
         "firewall": {"first_port_open": True, "hop_range_open": True, "backend": "multiple",
                      "auto_rules": [], "available": True}},
        {"name": "hop1", "file": "/etc/hysteria/hop1.yaml", "listen": ":39871-39880",
         "sni": "bing.com", "protocol": "hysteria2", "state": "inactive", "active": False,
         "enabled": "disabled", "unit": "hysteria-server@hop1.service",
         "cert": "/etc/hysteria/server-hop1.crt", "cert_mode": "link",
         "cert_source": "/home/web/certs/hop1.crt", "cert_stale": False,
         "hop": {"enabled": True, "range": "39871-39880", "first_port": 39871,
                 "range_length": 10},
         # ⭐ 这一行会有「放行端口」按钮（first_port_open=false）
         "firewall": {"first_port_open": False, "hop_range_open": False,
                      "backend": "multiple",
                      "auto_rules": [{"backend": "ufw", "port": 39871, "proto": "udp",
                                      "v6": False, "raw": "39871/udp ALLOW Anywhere # pcc-auto-39871"},
                                     {"backend": "nftables", "port": 39871, "proto": "udp",
                                      "v6": False, "raw": "udp dport 39871 accept comment pcc-auto-39871"}],
                      "available": True}},
    ],
}

#: 只读探测（server firewall）：multiple = ufw active + nft 命中 ct state（真机就是这种）
FIREWALL_PROBE = {
    "backend": "multiple", "backends_active": ["ufw", "nftables"],
    "installed": {"ufw": True, "nftables": True, "iptables": True, "firewalld": False},
    "active": {"ufw": True, "nftables": True, "iptables": False},
    "units": {}, "signals": {"ufw": ["ufw status = Status: active"],
                             "nftables": ["nft list ruleset 命中 ct state"]},
    "ports_open": [], "ports_open_count": 12,
    "auto_rules": [{"backend": "ufw", "port": 39871, "proto": "udp", "v6": False,
                    "raw": "39871/udp ALLOW Anywhere # pcc-auto-39871"}],
    "auto_rules_count": 1,
    "pcc_auto_table_present": True,
    "marker_prefix": "pcc-auto-",
    "nodes": [{"name": "default", "listen": "443", "port": 443, "hop": False,
               "first_port_open": True, "hop_range_open": True, "missing_sample": []},
              {"name": "hop1", "listen": "39871-39880", "port": 39871, "hop": True,
               "first_port_open": False, "hop_range_open": False,
               "missing_sample": [39871, 39872]}],
    "hop_range_open": False,
    "notes": ["端口跳跃: 宿主侧只需放行区间首端口", "云安全组/NAT 网关在主机之外, 必须放行整段 UDP"],
}

CAPS = {
    "schema": 1, "role": "server",
    "entrypoints": {"menu": "hy2-panel-b.sh"},
    "commands": {
        "server.nodes": {"supported": True},
        "server.firewall": {"supported": True},
        "server.firewall.allow": {"supported": True, "root_required": True,
                                  "idempotent": True, "defaults": {"proto": "udp"}},
        "server.firewall.deny": {"supported": True, "root_required": True,
                                 "idempotent": True, "defaults": {"proto": "udp"}},
    },
}

RELAY = {
    "install_dir": "/root/catmi/hy2",
    "relay": {"conf_file": "/root/catmi/hy2/relay.conf", "present": False,
              "count": 0, "mappings": []},
    "server": {"file": "/root/catmi/hy2/relay-server.conf", "present": False,
               "source": "default", "addr": "", "auth_set": False, "sni": ""},
    "client_config": {"file": "/root/catmi/hy2/client-relay.yaml", "present": False,
                      "tcp_forwarding": 0, "udp_forwarding": 0, "has_socks5": False},
    "service": {"unit": "hysteria-relayclient.service", "unit_file": "",
                "unit_file_present": False, "active": "inactive", "enabled": "disabled"},
    "ready": False,
}

SHUNT = {
    "name": "default", "file": "/etc/hysteria/config.yaml", "listen": ":443",
    "mode": "direct", "shunted": False,
    "acl": {"present": False, "syntax": "inline", "count": 0, "rules": [],
            "file": "", "rules_file": ""},
    "outbounds": {"present": False, "count": 0, "default": "", "items": []},
    "note": "",
}

#: allow 成功（multiple：ufw + nft 各一条，都复查到）
ALLOW_OK = {
    "action": "allow", "port": 39871, "proto": "udp", "protos": ["udp"],
    "comment": "pcc-auto-39871", "marker": "pcc-auto-39871",
    "backend": "multiple", "backends_active": ["ufw", "nftables"],
    "applied": [{"backend": "ufw", "proto": "udp",
                 "rule": "ufw allow 39871/udp comment 'pcc-auto-39871'", "changed": True},
                {"backend": "nftables", "proto": "udp",
                 "rule": 'nft add rule inet pcc_auto input udp dport 39871 accept '
                         'comment "pcc-auto-39871"', "changed": True}],
    "skipped": [], "failed": [],
    "verified": {"by_backend": {"ufw": {"udp": {"present": True, "owned": True}},
                                "nftables": {"udp": {"present": True, "owned": True}}},
                 "port_open": True, "owned": True, "still_allowed_by_others": False,
                 "effective_backends": ["ufw"],
                 "nft_shadow": {"policy_drop_present": True, "dport_drop_rules": []}},
    "changed": True,
    "backup": "/tmp/pcc-fw-backup/20261206T091042Z-allow39871",
    "rollback_hint": "kctl.sh server firewall deny --port 39871 --proto udp",
    "notes": ["云安全组 / NAT 网关在主机之外：这次只改了本机防火墙"],
    "cloud_security_group": True,
    "scope": "只改本机防火墙",
}

#: allow 部分成功（ufw 成功、nftables 失败）
ALLOW_PARTIAL = {
    **ALLOW_OK,
    "applied": [ALLOW_OK["applied"][0]],
    "failed": [{"backend": "nftables", "proto": "udp",
                "error": "Error: Could not process rule: Operation not permitted"}],
    "verified": {"by_backend": {"ufw": {"udp": {"present": True, "owned": True}},
                                "nftables": {"udp": {"present": False, "owned": False}}},
                 "port_open": True, "owned": True, "still_allowed_by_others": False},
}

#: allow 全失败（内核原文在 failed[].error）
ALLOW_FAILED = {
    **ALLOW_OK, "applied": [], "skipped": [],
    "failed": [{"backend": "ufw", "proto": "udp",
                "error": "ERROR: problem running ufw-init\n"},
               {"backend": "nftables", "proto": "udp",
                "error": "Error: Could not process rule: Operation not permitted"}],
    "verified": {"by_backend": {}, "port_open": False, "owned": False},
    "changed": False, "backup": "",
}

#: allow 写了但复查没看到（nft 独立表被别的表 drop 盖住）
ALLOW_NOT_VERIFIED = {
    **ALLOW_OK, "applied": [ALLOW_OK["applied"][1]], "skipped": [],
    "verified": {"by_backend": {"nftables": {"udp": {"present": True, "owned": True}}},
                 "port_open": False, "owned": True,
                 "nft_shadow": {"policy_drop_present": True, "dport_drop_rules": []},
                 "nft_blocked": True, "effective_backends": []},
}

#: 幂等：重复 allow
ALLOW_IDEMPOTENT = {
    **ALLOW_OK, "applied": [], "changed": False,
    "skipped": [{"backend": "ufw", "proto": "udp", "changed": False,
                 "skipped": "already_present",
                 "rule": "39871/udp ALLOW Anywhere # pcc-auto-39871"},
                {"backend": "nftables", "proto": "udp", "changed": False,
                 "skipped": "already_present",
                 "rule": "udp dport 39871 accept comment pcc-auto-39871"}],
}

#: deny 成功（只删 pcc-auto 标记的两条）
DENY_OK = {
    **ALLOW_OK, "action": "deny",
    "applied": [{"backend": "ufw", "proto": "udp",
                 "rule": "ufw --force delete 320,160 (规则: 39871/udp ... # pcc-auto-39871)",
                 "changed": True},
                {"backend": "nftables", "proto": "udp",
                 "rule": "nft delete rule inet pcc_auto input handle 2", "changed": True}],
    "skipped": [], "failed": [],
    "verified": {"by_backend": {"ufw": {"udp": {"present": False, "owned": False}},
                                "nftables": {"udp": {"present": False, "owned": False}}},
                 "port_open": False, "owned": False, "still_allowed_by_others": False},
    "changed": True,
    "rollback_hint": "kctl.sh server firewall allow --port 39871 --proto udp",
    "notes": ["标记 pcc-auto-39871 是回收凭据"],
}

#: deny 幂等（本来就没有）
DENY_IDEMPOTENT = {
    **DENY_OK, "applied": [], "changed": False,
    "skipped": [{"backend": "ufw", "proto": "udp", "changed": False,
                 "skipped": "not_present"},
                {"backend": "nftables", "proto": "udp", "changed": False,
                 "skipped": "not_present"}],
}

#: deny 后端口还被"你自己手加的规则"开着（我们只删自己的）
DENY_OTHERS_STILL_OPEN = {
    **DENY_OK,
    "verified": {"by_backend": {"ufw": {"udp": {"present": True, "owned": False}},
                                "nftables": {"udp": {"present": False, "owned": False}}},
                 "port_open": False, "owned": False, "still_allowed_by_others": True},
}

_FAKE_KCTL = r"""#!/bin/bash
rec="${PCC_TEST_FW_REC:-}"
if [[ -n "$rec" ]]; then printf '%s\n' "$*" >> "$rec"; fi
d="${PCC_TEST_FW_DATA:-}"
args=""
for a in "$@"; do
  case "$a" in --json) ;; *) args="${args:+$args }$a" ;; esac
done
key="${args# }"
mode="$(cat "$d/mode" 2>/dev/null || echo ok)"
case "$key" in
  capabilities) cat "$d/caps.json" ;;
  "server nodes") cat "$d/nodes.json" ;;
  "server firewall") cat "$d/firewall.json" ;;
  "server relay list") cat "$d/relay.json" ;;
  "server shunt show --name default") cat "$d/shunt.json" ;;
  "server firewall allow --port 39871 --proto udp")
    cat "$d/allow_${mode}.json"; case "$mode" in
      failed) exit 1 ;; notverified|partial) exit 5 ;; *) exit 0 ;; esac ;;
  "server firewall allow --port 40000 --proto udp")
    cat "$d/allow_ok.json" ;;
  "server firewall deny --port 39871 --proto udp")
    cat "$d/deny_${mode}.json"; case "$mode" in
      failed) exit 1 ;; notverified|partial) exit 5 ;; *) exit 0 ;; esac ;;
  "server firewall allow --port 39872 --proto tcp")
    cat "$d/allow_nofw.json"; exit 7 ;;
  "server firewall allow --port 39873 --proto udp")
    cat "$d/allow_perm.json"; exit 6 ;;
  *)
    printf '%s\n' '{"ok":false,"code":"INVALID_ARGUMENT","message":"unknown","data":null,"meta":{"schema":1,"project":"hysteria2"}}'
    exit 2 ;;
esac
"""


def _doc(data: dict, ok: bool = True, code: str = "OK", message: str = "ok") -> dict:
    return {"ok": ok, "code": code, "message": message, "data": data,
            "meta": {"schema": 1, "project": "hysteria2"}}


class _Base(unittest.TestCase):
    #: ok / partial / failed / notverified / idempotent
    mode = "ok"
    caps = CAPS

    def setUp(self):
        from pcc import kernelcli
        from pcc.config import CONFIG
        self.tmp = tempfile.mkdtemp(prefix="pcc-fw-ops-")
        self.dir = os.path.join(self.tmp, "hy2")
        os.makedirs(self.dir, exist_ok=True)
        self.rec = os.path.join(self.tmp, "calls.txt")
        self.old_env = {k: os.environ.get(k) for k in (ENV_KCTL, ENV_DATA, ENV_REC)}
        self.old_role = CONFIG.role
        CONFIG.role = "server"
        kernelcli.invalidate()
        self.write_kctl()
        os.environ[ENV_REC] = self.rec

    def tearDown(self):
        from pcc import kernelcli
        from pcc.config import CONFIG
        CONFIG.role = self.old_role
        kernelcli.invalidate()
        for k, v in self.old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def write_kctl(self) -> str:
        data = os.path.join(self.tmp, "data")
        os.makedirs(data, exist_ok=True)
        files = {
            "caps.json": _doc(self.caps),
            "nodes.json": _doc(NODES),
            "firewall.json": _doc(FIREWALL_PROBE),
            "relay.json": _doc(RELAY),
            "shunt.json": _doc(SHUNT),
            "allow_ok.json": _doc(ALLOW_OK),
            "allow_idempotent.json": _doc(ALLOW_IDEMPOTENT),
            "allow_partial.json": _doc(ALLOW_PARTIAL, ok=False, code="PARTIAL_APPLY",
                                       message="部分后端成功：ufw 成功；nftables 失败（见 failed）"),
            "allow_failed.json": _doc(ALLOW_FAILED, ok=False, code="APPLY_FAILED",
                                      message="失败：nftables/ufw（内核原文见 failed）"),
            "allow_notverified.json": _doc(ALLOW_NOT_VERIFIED, ok=False, code="NOT_VERIFIED",
                                           message="规则写进了独立表 inet pcc_auto，但别的表里有 drop"),
            "allow_nofw.json": _doc({"backend": "none", "port": 39872, "proto": "tcp",
                                     "action": "allow"}, ok=False, code="NO_FIREWALL",
                                    message="没检测到生效的防火墙后端（ufw / nftables / iptables 都没有在跑）"),
            "allow_perm.json": _doc({"port": 39873, "proto": "udp", "action": "allow"},
                                    ok=False, code="PERMISSION", message="改防火墙要 root"),
            "deny_ok.json": _doc(DENY_OK),
            "deny_idempotent.json": _doc(DENY_IDEMPOTENT),
            "deny_partial.json": _doc({**DENY_OK, "applied": [DENY_OK["applied"][0]],
                                       "failed": [{"backend": "nftables", "proto": "udp",
                                                   "error": "nft: permission denied"}]},
                                      ok=False, code="PARTIAL_APPLY", message="部分后端成功"),
            "deny_failed.json": _doc({**DENY_OK, "applied": [],
                                      "failed": [{"backend": "ufw", "proto": "udp",
                                                  "error": "ERROR: problem running ufw-init"}]},
                                     ok=False, code="APPLY_FAILED", message="失败"),
            "deny_notverified.json": _doc({**DENY_OK, "verified": {
                **DENY_OK["verified"], "port_open": True, "owned": True}},
                ok=False, code="NOT_VERIFIED", message="pcc-auto 规则仍然存在"),
            "deny_others.json": _doc(DENY_OTHERS_STILL_OPEN),
        }
        for name, doc in files.items():
            with open(os.path.join(data, name), "w", encoding="utf-8") as fh:
                json.dump(doc, fh, ensure_ascii=False)
        os.environ[ENV_DATA] = data
        # mode 是**裸文本**（不是 JSON），假 kctl 直接 cat 它
        with open(os.path.join(data, "mode"), "w", encoding="utf-8") as fh:
            fh.write(self.mode)
        path = os.path.join(self.dir, "kctl.sh")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(_FAKE_KCTL)
        os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR | stat.S_IRUSR)
        os.environ[ENV_KCTL] = self.dir
        return path

    # ---------------------------------------------------------------- helpers
    def set_mode(self, mode: str) -> None:
        with open(os.path.join(self.tmp, "data", "mode"), "w", encoding="utf-8") as fh:
            fh.write(mode)

    @staticmethod
    def payload(body: dict) -> dict:
        """失败响应把三态现场放在 detail 里（与 node/action、shunt/apply 同一套）；
        成功的 200 直接就是 payload。测试两边都能读，不挑接口形状。"""
        return body if "state" in body else (body.get("detail") or {})

    def calls(self) -> list[str]:
        if not os.path.exists(self.rec):
            return []
        with open(self.rec, encoding="utf-8") as fh:
            return [ln.rstrip("\n") for ln in fh if ln.strip()]

    def writes(self) -> list[str]:
        """只看防火墙**写**调用（读命令不算）；`--json` 是 kernelcli 统一加的，这里去掉便于断言。"""
        out = []
        for c in self.calls():
            if not (c.startswith("server firewall allow") or c.startswith("server firewall deny")):
                continue
            out.append(c.replace(" --json", "").strip())
        return out

    def call(self, body, path="/api/client/hysteria2/firewall/allow", method="POST"):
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
        req.query = {}
        req.body = b"" if body is None else json.dumps(body).encode("utf-8")
        req.headers = {"content-type": "application/json"}
        req.ctx = {"user": {"username": "t"}, "csrf": True}
        req.client_ip = "127.0.0.1"
        try:
            resp = app.handle(req)
        except ApiError as e:
            return e.status, {"code": e.code, "message": e.message, "detail": e.detail}
        return getattr(resp, "status", 200), resp.body


# ===================================================================== 总览：能力 + 云安全组
class OverviewFirewallTest(_Base):
    """「节点」Tab 拿到的数据：能力亮灰 + 影响预览 + 云安全组提示。"""

    def test_per_node_firewall_block_comes_from_nodes(self):
        from pcc import hy2
        view = hy2.collect(role="server")
        by_name = {n["name"]: n for n in view["nodes"]}
        hop = by_name["hop1"]
        self.assertFalse(hop["first_port_open"])          # ← 这一行会显示「放行端口」
        self.assertEqual(hop["firewall"]["backend"], "multiple")
        self.assertEqual(len(hop["firewall"]["auto_rules"]), 2)
        self.assertEqual(hop["firewall"]["auto_rules"][0]["backend"], "ufw")
        self.assertEqual(len(by_name["default"]["firewall"]["auto_rules"]), 0)

    def test_ops_available_when_caps_supported(self):
        from pcc import hy2
        view = hy2.collect(role="server")
        ops = view["firewall"]["ops"]
        self.assertTrue(ops["available"])
        self.assertTrue(ops["ops"]["allow"]["supported"])
        self.assertTrue(ops["ops"]["deny"]["supported"])
        self.assertFalse(ops["ops"]["allow"]["restarts_service"])

    def test_cloud_security_group_stays_in_json_but_not_on_the_page(self):
        """产品决定（2026-12）：云厂商侧的策略**界面不展示**，但 JSON 里仍要能查。

        所以：`firewall.cloud_security_group` 保留（诊断 / API 消费）；
        顶层 `notes` 与 `firewall.notes` 里**不再**出现它（那两处是直接画到界面上的）。
        """
        from pcc import hy2
        view = hy2.collect(role="server")
        sg = view["firewall"]["cloud_security_group"]
        self.assertTrue(sg["required"])
        self.assertIn("云安全组", sg["text"])
        self.assertIn("云控制台", sg["text"])
        # 界面两处（notes / firewall.notes）都不许再带"主机之外"的提醒
        self.assertFalse(any("云安全组" in n for n in view["notes"]), view["notes"])
        self.assertFalse(any("整段" in n for n in view["firewall"]["notes"]),
                         view["firewall"]["notes"])

    def test_impact_templates_are_available_for_preview(self):
        from pcc import hy2
        view = hy2.collect(role="server")
        tpl = view["firewall"]["impact_templates"]
        self.assertIn("ufw", tpl)
        self.assertIn("nftables", tpl)
        self.assertIn("iptables", tpl)
        self.assertTrue(view["firewall"]["wont_touch"])
        self.assertTrue(any("别人的 nft 表" in x for x in view["firewall"]["wont_touch"]))
        # 三个后端各一句话区别（Help 用）
        self.assertTrue(view["firewall"]["backends"]["ufw"])
        self.assertTrue(view["firewall"]["backends"]["nftables"])
        self.assertTrue(view["firewall"]["backends"]["iptables"])

    def test_auto_rules_present_in_overview(self):
        from pcc import hy2
        view = hy2.collect(role="server")
        self.assertGreaterEqual(view["firewall"]["auto_rules_count"], 1)
        self.assertTrue(view["firewall"]["pcc_auto_table_present"])
        self.assertEqual(view["firewall"]["marker_prefix"], "pcc-auto-")


class OverviewOldKctlTest(_Base):
    """老 kctl（capabilities 里没有 allow/deny）：按钮必须灰掉 + 说清原因。"""

    caps = {**CAPS, "commands": {k: v for k, v in CAPS["commands"].items()
                                 if not k.startswith("server.firewall.")}}

    def test_ops_unavailable_with_reason(self):
        from pcc import hy2
        view = hy2.collect(role="server")
        ops = view["firewall"]["ops"]
        self.assertFalse(ops["available"])
        self.assertTrue(ops["reason"])
        self.assertIn("server.firewall.allow", ops["reason"])
        self.assertFalse(ops["ops"]["allow"]["supported"])
        self.assertTrue(ops["ops"]["allow"]["reason"])

    def test_allow_endpoint_degrades_without_capability(self):
        status, body = self.call({"node": "hop1"})
        self.assertEqual(status, 409, body)
        self.assertEqual(body["code"], "firewall_write_unavailable")
        self.assertIn("firewall.allow", body["message"])
        self.assertEqual(self.writes(), [])            # 一个写命令都没发


# ===================================================================== allow 三态
class AllowThreeStatesTest(_Base):
    def test_ok_lists_every_backend_and_verifies(self):
        status, body = self.call({"node": "hop1", "proto": "udp"})
        self.assertEqual(status, 200, body)
        self.assertTrue(self.payload(body)["ok"])
        self.assertEqual(self.payload(body)["state"], "OK")
        self.assertTrue(self.payload(body)["is_ok"])
        self.assertFalse(self.payload(body)["is_partial"])
        self.assertEqual(self.payload(body)["port"], 39871)
        self.assertEqual([a["backend"] for a in self.payload(body)["applied"]], ["ufw", "nftables"])
        self.assertTrue(self.payload(body)["verified"]["port_open"])
        self.assertTrue(self.payload(body)["changed"])
        self.assertTrue(self.payload(body)["backup"].startswith("/tmp/pcc-fw-backup/"))
        self.assertIn("deny --port 39871", self.payload(body)["rollback_hint"])
        self.assertEqual(self.writes(), ["server firewall allow --port 39871 --proto udp"])

    def test_partial_reports_success_and_failure_per_backend(self):
        self.set_mode("partial")
        status, body = self.call({"port": 39871, "proto": "udp"})
        self.assertEqual(status, 409, body)
        self.assertEqual(self.payload(body)["state"], "PARTIAL_APPLY")
        self.assertTrue(self.payload(body)["is_partial"])
        self.assertEqual([a["backend"] for a in self.payload(body)["applied"]], ["ufw"])
        self.assertEqual([f["backend"] for f in self.payload(body)["failed"]], ["nftables"])
        self.assertIn("Operation not permitted", self.payload(body)["kernel_error"])
        self.assertEqual(self.payload(body)["state_tone"], "warn")

    def test_all_backends_failed_keeps_kernel_text(self):
        self.set_mode("failed")
        status, body = self.call({"port": 39871, "proto": "udp"})
        self.assertEqual(status, 500, body)
        self.assertEqual(self.payload(body)["state"], "APPLY_FAILED")
        self.assertTrue(self.payload(body)["is_failed"])
        self.assertEqual(self.payload(body)["applied"], [])
        self.assertIn("ufw-init", self.payload(body)["kernel_error"])     # 内核原文，不是"失败了"

    def test_written_but_not_verified(self):
        self.set_mode("notverified")
        status, body = self.call({"port": 39871, "proto": "udp"})
        self.assertEqual(status, 409, body)
        self.assertEqual(self.payload(body)["state"], "NOT_VERIFIED")
        self.assertFalse(self.payload(body)["verified"]["port_open"])
        self.assertTrue(self.payload(body)["verified"]["nft_blocked"])

    def test_idempotent_second_allow(self):
        self.set_mode("idempotent")
        status, body = self.call({"port": 39871, "proto": "udp"})
        self.assertEqual(status, 200, body)
        self.assertTrue(self.payload(body)["ok"])
        self.assertFalse(self.payload(body)["changed"])
        self.assertEqual([s["skipped"] for s in self.payload(body)["skipped"]],
                         ["already_present", "already_present"])

    def test_cloud_security_group_always_in_response(self):
        status, body = self.call({"port": 39871, "proto": "udp"})
        self.assertEqual(status, 200, body)
        self.assertTrue(self.payload(body)["cloud_security_group"]["required"])
        self.assertIn("云控制台", self.payload(body)["cloud_security_group"]["text"])
        self.assertIn("整段", self.payload(body)["cloud_security_group"]["text"])   # 跳跃要整段

    def test_impact_preview_matches_executed_rules(self):
        status, body = self.call({"port": 39871, "proto": "udp"})
        self.assertEqual(status, 200, body)
        impact = self.payload(body)["impact"]
        self.assertEqual(impact["action"], "allow")
        self.assertEqual(impact["backends"], ["ufw", "nftables"])
        cmds = [w["command"] for w in impact["will_do"]]
        self.assertTrue(any("ufw allow 39871/udp" in c for c in cmds), cmds)
        self.assertTrue(any("inet pcc_auto" in c for c in cmds), cmds)
        self.assertTrue(impact["wont_touch"])
        self.assertIn("deny --port 39871", impact["rollback"])


class AllowParamTest(_Base):
    def test_range_is_rejected_with_zero_writes(self):
        status, body = self.call({"port": "39871-39880", "proto": "udp"})
        self.assertEqual(status, 400, body)
        self.assertIn("首端口", body["message"])
        self.assertEqual(self.writes(), [])

    def test_bad_proto_is_rejected(self):
        status, body = self.call({"port": 39871, "proto": "sctp"})
        self.assertEqual(status, 400, body)
        self.assertEqual(self.writes(), [])

    def test_node_resolves_first_port(self):
        """只给 node 不给 port：端口取该节点的首端口（39871）。"""
        status, body = self.call({"node": "hop1"})
        self.assertEqual(status, 200, body)
        self.assertEqual(self.payload(body)["port"], 39871)
        self.assertTrue(any("server firewall allow --port 39871 --proto udp" in c
                            for c in self.calls()), self.calls())

    def test_unknown_node_is_reported(self):
        status, body = self.call({"node": "nope1"})
        self.assertEqual(status, 404, body)          # 节点不存在 = NOT_FOUND，不是 500
        self.assertIn("节点不存在", body["message"])
        self.assertEqual(self.writes(), [])

    def test_no_firewall_returns_503(self):
        status, body = self.call({"port": 39872, "proto": "tcp"})
        self.assertEqual(status, 503, body)
        self.assertEqual(self.payload(body)["state"], "NO_FIREWALL")

    def test_permission_returns_403(self):
        status, body = self.call({"port": 39873, "proto": "udp"})
        self.assertEqual(status, 403, body)
        self.assertEqual(self.payload(body)["state"], "PERMISSION")


class RoleGateTest(_Base):
    def test_client_role_is_403_and_never_calls_kctl(self):
        from pcc.config import CONFIG
        CONFIG.role = "client"
        status, body = self.call({"port": 39871, "proto": "udp"})
        self.assertEqual(status, 403, body)
        self.assertEqual(self.calls(), [])


# ===================================================================== deny
class DenyTest(_Base):
    def test_deny_ok_only_touches_own_rules(self):
        status, body = self.call({"port": 39871, "proto": "udp"},
                                 path="/api/client/hysteria2/firewall/deny")
        self.assertEqual(status, 200, body)
        self.assertEqual(self.payload(body)["action"], "deny")
        self.assertEqual(self.payload(body)["state"], "OK")
        self.assertTrue(self.payload(body)["changed"])
        self.assertFalse(self.payload(body)["verified"]["port_open"])
        self.assertEqual(self.writes(), ["server firewall deny --port 39871 --proto udp"])
        # 预览里必须写明"撤销也只删自己的"
        impact = self.payload(body)["impact"]
        self.assertTrue(any("pcc-auto" in x for x in impact["wont_touch"]), impact["wont_touch"])
        self.assertTrue(any("delete" in w["command"] for w in impact["will_do"]))

    def test_deny_is_idempotent(self):
        self.set_mode("idempotent")
        status, body = self.call({"port": 39871, "proto": "udp"},
                                 path="/api/client/hysteria2/firewall/deny")
        self.assertEqual(status, 200, body)
        self.assertFalse(self.payload(body)["changed"])
        self.assertEqual([s["skipped"] for s in self.payload(body)["skipped"]],
                         ["not_present", "not_present"])

    def test_deny_partial(self):
        self.set_mode("partial")
        status, body = self.call({"port": 39871, "proto": "udp"},
                                 path="/api/client/hysteria2/firewall/deny")
        self.assertEqual(status, 409, body)
        self.assertTrue(self.payload(body)["is_partial"])
        self.assertEqual([f["backend"] for f in self.payload(body)["failed"]], ["nftables"])

    def test_deny_failed(self):
        self.set_mode("failed")
        status, body = self.call({"port": 39871, "proto": "udp"},
                                 path="/api/client/hysteria2/firewall/deny")
        self.assertEqual(status, 500, body)
        self.assertTrue(self.payload(body)["is_failed"])
        self.assertIn("ufw-init", self.payload(body)["kernel_error"])

    def test_deny_reports_port_still_open_by_user_rule(self):
        """deny 只删我们的：端口还被你手加的规则开着 → 如实说，不说成"端口已关"。"""
        self.set_mode("others")
        status, body = self.call({"port": 39871, "proto": "udp"},
                                 path="/api/client/hysteria2/firewall/deny")
        self.assertEqual(status, 200, body)
        self.assertTrue(self.payload(body)["still_allowed_by_others"])
        self.assertFalse(self.payload(body)["port_open"])


class PureHelpersTest(unittest.TestCase):
    """纯函数：影响预览 / 校验（不依赖 kctl，任何环境都能跑）。"""

    def test_impact_allow_multiple(self):
        from pcc import hy2
        impact = hy2.firewall_impact("multiple", ["ufw", "nftables"], 39871, "both")
        self.assertEqual(impact["protos"], ["udp", "tcp"])
        self.assertEqual(len(impact["will_do"]), 4)          # 2 后端 × 2 协议
        self.assertTrue(impact["cloud_security_group"]["required"])
        self.assertIn("PREROUTING", impact["why_single_port"])

    def test_impact_deny_mentions_delete(self):
        from pcc import hy2
        impact = hy2.firewall_impact("ufw", ["ufw"], 39871, "udp", "deny")
        self.assertTrue(any("delete" in w["command"] for w in impact["will_do"]))

    def test_validate_accepts_node_only(self):
        from pcc import hy2
        values, errors = hy2.validate_firewall_op({"node": "hop1"})
        self.assertEqual(errors, [])
        self.assertEqual(values["port"], 0)                  # 由节点解析
        self.assertEqual(values["proto"], "udp")

    def test_validate_rejects_range_and_bad_node(self):
        from pcc import hy2
        _, errors = hy2.validate_firewall_op({"port": "1:2"})
        self.assertTrue(errors)
        _, errors = hy2.validate_firewall_op({"node": "Bad Name"})
        self.assertTrue(errors)

    def test_states_table_covers_kernel_codes(self):
        from pcc import hy2
        for code in ("OK", "PARTIAL_APPLY", "NOT_VERIFIED", "APPLY_FAILED",
                     "NO_FIREWALL", "PERMISSION"):
            self.assertIn(code, hy2.FIREWALL_STATES)
            self.assertTrue(hy2.FIREWALL_STATES[code]["label"])


if __name__ == "__main__":
    unittest.main()


# ===================================================================== 前端接线
_WEB = os.path.join(ROOT, "web", "src", "components", "Hy2Workspace.tsx")


def _read_tsx() -> str:
    with open(_WEB, encoding="utf-8") as fh:
        return fh.read()


class FrontendWiringTest(unittest.TestCase):
    """前端必须**真的**接上：「未放行」那行有按钮、点开有影响预览、有云安全组警示。

    前端是 .tsx（跑不了直接 import），沿用本项目既有口径：钉住具体接线
    （组件名、接口路径、判定条件、关键文案），而不是"文件里有几个字"。
    """

    def setUp(self):
        self.src = _read_tsx()

    def test_allow_button_replaces_the_static_hint(self):
        # first_port_open === false 的那一行要出「放行端口」按钮（不再只是 ✗ 静态提示）
        self.assertIn("n.first_port_open === false ? (", self.src)
        self.assertIn("放行端口", self.src)
        self.assertIn("setFwTarget({ node: n, action: 'allow' })", self.src)

    def test_deny_button_exists_and_says_it_only_removes_our_rules(self):
        self.assertIn("setFwTarget({ node: n, action: 'deny' })", self.src)
        self.assertIn("撤销放行", self.src)
        self.assertIn("只删 pcc-auto", self.src)

    def test_dialog_posts_to_the_two_endpoints(self):
        self.assertIn("/api/client/hysteria2/firewall/${action}", self.src)
        self.assertIn("{ node: node.name, port: portNum || undefined, proto }", self.src)

    def test_impact_preview_covers_backend_rules_and_untouched(self):
        self.assertIn("会做什么（先看清楚再点）", self.src)
        self.assertIn("不会动什么", self.src)
        self.assertIn("impact_templates", self.src)          # 规则文本来自后端模板，不是前端另编
        self.assertIn("wont_touch", self.src)

    def test_cloud_security_group_is_not_shown_in_the_ui(self):
        """产品决定（2026-12）：云厂商侧策略**界面完全不显示**（不警告、不提示、不徽标）。

        防回归：整份 UI 源码里不许再出现"云安全组 / 安全组 / 整段放行 / 未整段"这些
        "主机之外"的可见文案；那条红条与 `cloud_security_group.text` 的渲染也一起删掉。
        """
        hits = [w for w in ("云安全组", "安全组", "整段放行", "未整段") if w in self.src]
        self.assertEqual(hits, [], f"UI 里还残留主机之外策略的文案：{hits}")
        self.assertNotIn("cloud_security_group.text", self.src)
        # 本机这一层仍然要讲清楚（只是不再是"改不到"的口吻）
        self.assertIn("这一步只改", self.src)

    def test_three_state_outcome_is_rendered(self):
        self.assertIn("部分后端成功", self.src)
        self.assertIn("内核原文：", self.src)
        self.assertIn("复查到规则", self.src)

    def test_capability_missing_greys_the_button_with_reason(self):
        self.assertIn("disabled={!fwOps.ok}", self.src)
        self.assertIn("fwOps.reason", self.src)

    def test_help_explains_the_three_backends(self):
        self.assertIn("ufw / nftables / iptables 的区别", self.src)
        self.assertIn("给人类看的 iptables 前端", self.src)
        self.assertIn("accept 不是终态", self.src)
        self.assertIn("默认不持久化", self.src)
        self.assertIn("FEATURES.zh.md §3.23", self.src)
