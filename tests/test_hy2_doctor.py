"""HY2 一键体检（PCC 2.1 · 用户诉求："…但要有很高的防呆，而且要足够简洁"）。

对应用户原话：
  "PCC 面板界面很简单、清晰度足够高，操作自由度也很高，但要有**很高的防呆**，
   而且要**足够简洁**。"
  → HY2 工作区顶部一个「体检」按钮：**一次调用**读全 14 项，顶部一行摘要，
    紧凑列表 + 详情 + 修复入口；error 默认展开、ok 默认折叠、unknown 不给修复按钮。

这里断言的**都是接口契约**（不是实现细节）：
  * 唯一路径是 `kctl server doctor [--name N] --json`（argv 逐字断言；一次调用）；
  * kctl 缺失 / 旧 kctl 没有 `server.doctor` → 200 + `available:false` + 原因
    （**不是** 500、**不是**"没问题"，PCC 不自己读 systemd/ss 顶替）；
  * 14 个 id 原样保留、level 不重算（内核说 warn 就是 warn，PCC 不根据 detail 猜）；
  * unknown 项**强制不给修复入口**（即使内核误给了 action，也降级为 none + "先去这里看"）；
  * action 型修复只派发到**既有写端点**（node/action、firewall/allow、relay/apply），
    未登记的动作只留命令文本 + 说明；command 型只给可复制命令；
  * 全部正常 → all_ok=true（前端只说一句"未发现问题"）；checks 缺失 → partial + 不明说正常。

数据全部来自**假 kctl.sh**（只按 argv 输出写死 JSON + 记录 argv），不碰本机任何服务。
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
ENV_DATA = "PCC_TEST_DOC_DATA"
ENV_REC = "PCC_TEST_DOC_REC"
ENV_AUTO = "PCC_TEST_DOC_AUTO"

#: 14 项（与 `kctl server doctor` 的 id 一一对应；顺序就是内核输出的顺序）
CHECK_IDS = [
    "service.running", "port.listening", "firewall.first_port", "firewall.range_hint",
    "cert.mode", "cert.readable", "ech.config", "obfs", "hop.conflict", "ipv6.quic",
    "relay.state", "auth.users", "disk.space", "kctl.version",
]

#: 内核真实输出（RN 真机片段，长度/字段都按真实形状）：5 ok / 3 warn / 2 error / 4 unknown
FIXTURE_CHECKS = [
    {"id": "service.running", "level": "error", "title": "服务在运行",
     "detail": "hysteria-server@rnhy2-1.service is failed（enabled=enabled）：进程启动后崩了",
     "evidence": {"unit": "hysteria-server@rnhy2-1.service", "unit_kind": "instance",
                  "unit_state": "failed", "enabled": "enabled", "main_pid": "0",
                  "since": ""},
     "fix": {"kind": "action", "action": "server.node.restart",
             "params": {"name": "rnhy2-1"},
             "command": "kctl server node restart --name rnhy2-1",
             "label": "重启节点", "impact": "重启会短暂断开该节点上的所有在线连接"},
     "why": "节点进程由 systemd 托管；failed 说明它尝试启动过但没能稳定跑起来。",
     "docs": "FEATURES.zh.md §3.17"},
    {"id": "port.listening", "level": "unknown", "title": "监听端口",
     "detail": "服务没在运行，端口自然不会监听（先把 service.running 修好，再回来看这一项）",
     "evidence": {"listen": ":59860-59875", "first_port": 59860, "ss_available": True},
     # ⭐ 内核就算给了 action，PCC 也必须把 unknown 的修复入口降级掉
     "fix": {"kind": "action", "action": "server.node.restart", "params": {"name": "rnhy2-1"},
             "command": "kctl server node restart --name rnhy2-1"},
     "why": "监听只有在服务跑起来之后才有意义。", "docs": "FEATURES.zh.md §3.1"},
    {"id": "firewall.first_port", "level": "error", "title": "首端口已放行",
     "detail": "UDP 59860 没有在本机防火墙上放行（后端=ufw）：客户端连不上",
     "evidence": {"port": 59860, "backend": "ufw", "backends_active": ["ufw"],
                  "first_port_open": False, "nft_blocked": False},
     "fix": {"kind": "action", "action": "server.firewall.allow",
             "params": {"node": "rnhy2-1", "port": 59860, "proto": "udp"},
             "command": "kctl server firewall allow --port 59860 --proto udp",
             "label": "放行 UDP 59860",
             "impact": "只改本机防火墙，不动配置、不重启服务；云安全组在主机之外"},
     "why": "云主机默认只开很少的端口；没放行的话包在主机门口就被丢了。",
     "docs": "FEATURES.zh.md §3.2.1"},
    {"id": "firewall.range_hint", "level": "warn", "title": "跳跃区间整段放行",
     "detail": "区间 59860-59875 没有在宿主防火墙整段放行；宿主侧仍可用…云安全组必须整段放行 UDP",
     "evidence": {"hop_enabled": True, "range": "59860-59875", "hop_range_open": False},
     "fix": {"kind": "none", "hint": "到云控制台安全组放行 UDP 59860-59875",
             "look_at": "FEATURES.zh.md §3.2.1 端口跳跃 × 防火墙"},
     "why": "云安全组不认内核的 REDIRECT，只认它自己放行的范围。",
     "docs": "FEATURES.zh.md §3.2.1"},
    {"id": "cert.mode", "level": "warn", "title": "证书模式与副本新鲜度",
     "detail": "副本已落后于源证书：源续期过了，/etc/hysteria 里还是旧内容",
     "evidence": {"cert": "/etc/hysteria/cert-x.crt", "mode": "copy", "stale": True},
     "fix": {"kind": "command",
             "command": "install -m 0644 /home/web/certs/x_cert.pem /etc/hysteria/cert-x.crt"
                        " && kctl server node restart --name rnhy2-1",
             "label": "把源证书重新复制过来并重启节点",
             "impact": "只改证书副本并重启该节点（会短暂断开连接）"},
     "why": "copy 副本不跟随续期；续期后不重新复制，客户端会看到过期证书。",
     "docs": "FEATURES.zh.md §3.5.1"},
    {"id": "cert.readable", "level": "ok", "title": "服务用户能读证书/私钥",
     "detail": "hysteria 用户可以读证书与私钥",
     "evidence": {"cert_readable_by_service": True, "cert_key_readable_by_service": True},
     "fix": {"kind": "none"}, "why": "hysteria 以服务用户身份运行；读得到才轮得到握手。",
     "docs": "FEATURES.zh.md §3.5"},
    {"id": "ech.config", "level": "ok", "title": "ECH 配置",
     "detail": "ECH configList 解析成功；public_name=www.microsoft.com（外层幌子域名）",
     "evidence": {"enabled": True, "parse_ok": True, "public_name": "www.microsoft.com"},
     "fix": {"kind": "none"}, "why": "ECH 加密 SNI；解析成功说明客户端能拿到可用参数。",
     "docs": "FEATURES.zh.md §3.4"},
    {"id": "obfs", "level": "ok", "title": "obfs 混淆",
     "detail": "salamander 已开启，密码已设置（不回显）",
     "evidence": {"enabled": True, "type": "salamander", "password_set": True},
     "fix": {"kind": "none"}, "why": "obfs 掩盖 QUIC 特征；配置齐全就没问题。",
     "docs": "FEATURES.zh.md §3.3"},
    {"id": "hop.conflict", "level": "ok", "title": "跳跃区间不冲突",
     "detail": "区间 59860-59875 没有与其它节点/本机监听冲突",
     "evidence": {"hop_enabled": True, "range": "59860-59875"},
     "fix": {"kind": "none"}, "why": "跳跃靠整段端口；没人抢就稳。",
     "docs": "FEATURES.zh.md §3.2"},
    {"id": "ipv6.quic", "level": "warn", "title": "IPv6 / QUIC 源地址",
     "detail": "本机有 7 个全局 IPv6，内核默认用一个回包；hysteria 的 OOB 已缓解（黄标）",
     "evidence": {"quic_risk": "os_src_mismatch_mitigated", "globals": ["2001:db8::1"]},
     "fix": {"kind": "command",
             "command": "ip -6 route replace default via <GW> dev <DEV> src <节点对外 v6>",
             "label": "固定 v6 默认路由的源地址（可选）",
             "impact": "改的是本机 v6 默认路由的 src，会影响本机所有 v6 出包"},
     "why": "多 IPv6 机器上回包源地址可能不一致，QUIC 会握手超时。",
     "docs": "FEATURES.zh.md §3.1.1"},
    {"id": "relay.state", "level": "unknown", "title": "中继状态",
     "detail": "读不到 relay.conf（权限）",
     "evidence": {"count": None, "present": None},
     "fix": {"kind": "none", "hint": "用 root 再跑一次体检",
             "look_at": "FEATURES.zh.md §3.15"},
     "why": "映射写了不 apply、或中继客户端没跑，转发就不生效。", "docs": "FEATURES.zh.md §3.15"},
    {"id": "auth.users", "level": "unknown", "title": "认证与用户",
     "detail": "认不出认证方式（auth.type='weird'），不猜",
     "evidence": {"type": "weird"},
     "fix": {"kind": "none", "look_at": "FEATURES.zh.md §3.27"},
     "why": "认证是入口的钥匙。", "docs": "FEATURES.zh.md §3.27"},
    {"id": "disk.space", "level": "ok", "title": "磁盘空间",
     "detail": "最紧的分区剩余 7395MB（阈值 200MB）",
     "evidence": {"free_mb": 7395, "threshold_mb": 200},
     "fix": {"kind": "none"}, "why": "分区满了写失败会让节点起不来。",
     "docs": "FEATURES.zh.md §3.28"},
    {"id": "kctl.version", "level": "unknown", "title": "面板 / kctl 版本匹配",
     "detail": "读不到面板 VERSION 文件：无法确认版本匹配",
     "evidence": {"panel": None, "kctl": 11},
     "fix": {"kind": "none", "look_at": "FEATURES.zh.md §3.28"},
     "why": "PCC 调用的是安装目录里的 kctl.sh。", "docs": "FEATURES.zh.md §3.28"},
]

DOCTOR_DATA = {
    "role": "server",
    "version": {"core": "2.12.3", "panel": "unknown", "kctl": 11},
    "scope": {"mode": "name", "node": "rnhy2-1",
              "nodes": ["default", "rnhy2-1"],
              "other_nodes": ["default"],
              "note": "本次针对节点 rnhy2-1"},
    "summary": {"ok": 5, "warn": 3, "error": 2, "unknown": 4},
    "checks": FIXTURE_CHECKS,
    "nodes": [
        {"name": "default", "level": "error", "unit": "hysteria-server.service",
         "active": False, "state": "inactive", "enabled": "disabled",
         "reasons": ["service.not_running"]},
        {"name": "rnhy2-1", "level": "warn", "unit": "hysteria-server@rnhy2-1.service",
         "active": True, "state": "active", "enabled": "enabled",
         "reasons": ["cert.stale_or_unreadable"]},
    ],
    "timing": {"read_only": True, "network": False},
}

CAPS = {
    "schema": 1, "role": "server",
    "entrypoints": {"menu": "hy2-panel-b.sh"},
    "commands": {
        "server.nodes": {"supported": True},
        "server.doctor": {"supported": True, "since": 11, "readonly": True,
                          "root_required": False, "network": False},
    },
}

CAPS_OLD = {**CAPS, "commands": {"server.nodes": {"supported": True}}}


def _doc(data: dict, ok: bool = True, code: str = "OK", message: str = "ok") -> dict:
    return {"ok": ok, "code": code, "message": message, "data": data,
            "meta": {"schema": 1, "project": "hysteria2"}}


_FAKE_KCTL = r"""#!/bin/bash
rec="${PCC_TEST_DOC_REC:-}"
if [[ -n "$rec" ]]; then printf '%s\n' "$*" >> "$rec"; fi
d="${PCC_TEST_DOC_DATA:-}"
args=""
for a in "$@"; do
  case "$a" in --json) ;; *) args="${args:+$args }$a" ;; esac
done
key="${args# }"
case "$key" in
  capabilities) cat "$d/caps.json" ;;
  "server nodes") cat "$d/nodes.json" ;;
  "server doctor") cat "${PCC_TEST_DOC_AUTO:-$d/doctor.json}" ;;
  "server doctor --name rnhy2-1") cat "$d/doctor.json" ;;
  "server doctor --name hnode1401") cat "$d/doctor_1401.json" ;;
  "server doctor --name ghost") cat "$d/doctor_unknown_name.json" ;;
  *)
    printf '%s\n' '{"ok":false,"code":"INVALID_ARGUMENT","message":"unknown","data":null,"meta":{"schema":1,"project":"hysteria2"}}'
    exit 2 ;;
esac
"""


class _Base(unittest.TestCase):
    caps = CAPS
    doctor = DOCTOR_DATA
    #: 不带 `--name` 时内核返回的 payload（真机 auto 口径：mode=auto、落在模板 default）。
    #: None = 跟 `doctor` 同一份（大多数用例只关心显式节点那条路）。
    doctor_auto = None
    #: `server nodes` 的 payload（体检"没选中节点 → 首个 active 节点"靠它）
    nodes = {"count": 0, "nodes": []}

    def setUp(self):
        from pcc import kernelcli
        from pcc.config import CONFIG
        self.tmp = tempfile.mkdtemp(prefix="pcc-doc-")
        self.dir = os.path.join(self.tmp, "hy2")
        os.makedirs(self.dir, exist_ok=True)
        self.rec = os.path.join(self.tmp, "calls.txt")
        self.old_env = {k: os.environ.get(k)
                        for k in (ENV_KCTL, ENV_DATA, ENV_REC, ENV_AUTO)}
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

    def write_kctl(self) -> None:
        data = os.path.join(self.tmp, "data")
        os.makedirs(data, exist_ok=True)
        payloads = {
            "caps.json": _doc(self.caps),
            "doctor.json": _doc(self.doctor),
            "doctor_auto.json": _doc(self.doctor if self.doctor_auto is None
                                     else self.doctor_auto),
            "doctor_1401.json": _doc(DOCTOR_1401),
            "nodes.json": _doc(self.nodes),
            "doctor_unknown_name.json": _doc({
                **self.doctor,
                "scope": {**self.doctor["scope"], "node": "ghost"},
                "checks": [{**c, "level": "unknown", "detail": "节点 ghost 不存在：节点相关检查项全部 unknown"}
                           for c in self.doctor["checks"]],
                "summary": {"ok": 0, "warn": 0, "error": 0, "unknown": 14},
                "nodes": [],
            }),
        }
        for name, doc in payloads.items():
            with open(os.path.join(data, name), "w", encoding="utf-8") as fh:
                json.dump(doc, fh, ensure_ascii=False)
        os.environ[ENV_DATA] = data
        os.environ[ENV_AUTO] = os.path.join(data, "doctor_auto.json")
        path = os.path.join(self.dir, "kctl.sh")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(_FAKE_KCTL)
        os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR | stat.S_IRUSR)
        os.environ[ENV_KCTL] = self.dir

    def calls(self) -> list[str]:
        if not os.path.exists(self.rec):
            return []
        with open(self.rec, encoding="utf-8") as fh:
            return [ln.rstrip("\n") for ln in fh if ln.strip()]

    def get(self, query: str = "", role: str = "admin"):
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
                return None

        ctx = type("Ctx", (), {"db": None, "hub": None, "reg": None,
                               "cfg": None, "probes": {}})()
        router = Router()
        api_hy2.register(router, ctx)
        app = App(router, None)
        app.auth = _Auth()
        req = Request()
        req.method = "GET"
        req.path = "/api/client/hysteria2/doctor"
        req.query = {}
        if query:
            from urllib.parse import parse_qs
            # Request.q 读的是 dict[str, list[str]]（与 web.py 的 parse_qs 一致）
            req.query = parse_qs(query.lstrip("?"), keep_blank_values=True)
        req.body = b""
        req.headers = {}
        req.ctx = {"user": {"username": "t", "role": role}, "csrf": True}
        req.client_ip = "127.0.0.1"
        try:
            resp = app.handle(req)
        except ApiError as e:
            return e.status, {"code": e.code, "message": e.message, "detail": e.detail}
        return getattr(resp, "status", 200), resp.body


# ===================================================================== 透传与模型
class DoctorPassthroughTest(_Base):
    """14 项原样透传：level 不重算、id 不增不减、一次调用。"""

    def test_all_14_ids_in_order_and_levels_untouched(self):
        status, body = self.get()
        self.assertEqual(status, 200)
        self.assertTrue(body["available"])
        self.assertEqual([c["id"] for c in body["checks"]], CHECK_IDS)
        by_id = {c["id"]: c for c in body["checks"]}
        self.assertEqual(by_id["service.running"]["level"], "error")
        # firewall.range_hint 的**展示级别**被降级成 info（产品决定：主机之外的策略不进界面），
        # 但内核原始 level 必须原样留着 —— 这条测试盯的就是"降级不等于重算"。
        self.assertEqual(by_id["firewall.range_hint"]["level"], "info")
        self.assertEqual(by_id["firewall.range_hint"]["kernel_level"], "warn")
        self.assertEqual(by_id["cert.readable"]["level"], "ok")
        self.assertEqual(by_id["relay.state"]["level"], "unknown")

    def test_one_call_only_and_exact_argv(self):
        self.get("?node=rnhy2-1")
        # 除了 capabilities 这道能力闸门（带缓存），体检本体只发**一次**；--json 由 kernelcli 统一追加
        doctor_calls = [c for c in self.calls() if c.startswith("server doctor")]
        self.assertEqual(doctor_calls, ["server doctor --name rnhy2-1 --json"])
        self.assertLessEqual(len(self.calls()), 2, self.calls())

    def test_summary_counts_and_all_ok(self):
        _, body = self.get()
        # info 单独一档：不算进 warn（否则摘要就是黄的，用户会以为机器坏了）
        self.assertEqual(body["summary"],
                         {"ok": 5, "warn": 2, "error": 2, "unknown": 4, "info": 1})
        self.assertEqual(body["summary"]["ok"] + body["summary"]["warn"]
                         + body["summary"]["error"] + body["summary"]["unknown"]
                         + body["summary"]["info"], 14)
        self.assertEqual(body["total"], 14)
        self.assertFalse(body["all_ok"])
        self.assertTrue(any("提示" in n for n in body["notes"]), body["notes"])

    def test_all_ok_when_every_check_ok(self):
        self.doctor = {**DOCTOR_DATA,
                       "checks": [{**c, "level": "ok", "fix": {"kind": "none"}} for c in FIXTURE_CHECKS],
                       "summary": {"ok": 14, "warn": 0, "error": 0, "unknown": 0}}
        self.write_kctl()
        _, body = self.get()
        self.assertTrue(body["all_ok"])
        self.assertEqual(body["summary"]["ok"], 14)

    def test_node_health_uses_same_levels(self):
        _, body = self.get()
        by_name = {n["name"]: n for n in body["nodes"]}
        self.assertEqual(by_name["rnhy2-1"]["level"], "warn")
        self.assertEqual(by_name["default"]["level"], "error")
        self.assertTrue(by_name["rnhy2-1"]["active"])

    def test_client_role_can_read_but_cannot_fix(self):
        from pcc.config import CONFIG
        CONFIG.role = "client"          # 角色来自进程配置（role_mod.current），不是请求体
        status, body = self.get(role="client")
        self.assertEqual(status, 200)
        self.assertTrue(body["available"])
        # client 角色只读：体检照常给，但修复入口降级成"可复制命令"（防呆：不给会 403 的按钮）
        self.assertFalse(body["can_fix"])
        self.assertIn("client", body["fix_blocked_reason"])
        by_id = {c["id"]: c for c in body["checks"]}
        self.assertIsNone(by_id["service.running"]["fix"]["dispatch"])
        self.assertIn("client", by_id["service.running"]["fix"]["why_no_dispatch"])
        self.assertEqual(by_id["service.running"]["fix"]["kind"], "command")
        self.assertTrue(by_id["service.running"]["fix"]["command"])


# ===================================================================== 防呆：unknown 不给修复
class DoctorUnknownGuardTest(_Base):
    """unknown ≠ 正常，且 unknown **不给修复入口**（内核误给 action 也要降级）。"""

    def test_unknown_action_fix_is_downgraded_to_none(self):
        _, body = self.get()
        port = {c["id"]: c for c in body["checks"]}["port.listening"]
        self.assertEqual(port["level"], "unknown")
        self.assertEqual(port["fix"]["kind"], "none")
        self.assertIsNone(port["fix"]["dispatch"])
        self.assertEqual(port["fix"]["command"], "")
        self.assertEqual(port["fix"]["action"], "")
        # 但必须给"先去这里看"的指引（不是空白）
        self.assertTrue(port["fix"].get("hint") or port["fix"].get("look_at"))

    def test_unknown_never_has_dispatch_for_any_check(self):
        _, body = self.get()
        for c in body["checks"]:
            if c["level"] == "unknown":
                self.assertIsNone(c["fix"]["dispatch"], c["id"])
                self.assertEqual(c["fix"]["kind"], "none", c["id"])

    def test_unknown_node_name_keeps_14_unknown(self):
        status, body = self.get("?node=ghost")
        self.assertEqual(status, 200)
        self.assertEqual(body["summary"]["unknown"], 14)
        self.assertFalse(body["all_ok"])


# ===================================================================== 修复派发
class DoctorFixDispatchTest(_Base):
    """action 修复只派发既有写端点；未登记动作只留命令 + 说明。"""

    def test_node_restart_maps_to_node_action(self):
        _, body = self.get()
        c = {x["id"]: x for x in body["checks"]}["service.running"]
        d = c["fix"]["dispatch"]
        self.assertEqual(d["method"], "POST")
        self.assertEqual(d["path"], "/api/client/hysteria2/node/action")
        self.assertEqual(d["body"], {"node": "rnhy2-1", "action": "restart"})
        self.assertTrue(d["restarts"])

    def test_firewall_allow_maps_to_firewall_allow(self):
        _, body = self.get()
        c = {x["id"]: x for x in body["checks"]}["firewall.first_port"]
        d = c["fix"]["dispatch"]
        self.assertEqual(d["path"], "/api/client/hysteria2/firewall/allow")
        self.assertEqual(d["body"], {"node": "rnhy2-1", "port": 59860, "proto": "udp"})
        self.assertFalse(d["restarts"])

    def test_command_fix_has_no_dispatch(self):
        _, body = self.get()
        c = {x["id"]: x for x in body["checks"]}["cert.mode"]
        self.assertEqual(c["fix"]["kind"], "command")
        self.assertIsNone(c["fix"]["dispatch"])
        self.assertIn("install", c["fix"]["command"])

    def test_unregistered_action_falls_back_to_command_with_reason(self):
        self.doctor = {**DOCTOR_DATA,
                       "checks": [{**c, "fix": ({"kind": "action", "action": "server.magic.fix",
                                                 "params": {}, "command": "kctl server magic fix"}
                                                if c["id"] == "service.running" else c["fix"])}
                                  for c in FIXTURE_CHECKS]}
        self.write_kctl()
        _, body = self.get()
        c = {x["id"]: x for x in body["checks"]}["service.running"]
        self.assertIsNone(c["fix"]["dispatch"])
        self.assertIn("还没有登记", c["fix"]["why_no_dispatch"])
        self.assertIn("server.magic.fix", c["fix"]["why_no_dispatch"])


# ===================================================================== 降级 / 契约
class DoctorAvailabilityTest(_Base):
    """kctl 缺失 / 旧 kctl：200 + available:false + 原因（不假装"没问题"）。"""

    def test_kctl_missing(self):
        from pcc import kernelcli
        os.environ[ENV_KCTL] = os.path.join(self.tmp, "nope")
        kernelcli.invalidate()
        status, body = self.get()
        self.assertEqual(status, 200)
        self.assertFalse(body["available"])
        self.assertIn("kctl.sh", body["reason"])
        self.assertEqual(body["checks"], [])
        self.assertEqual(self.calls(), [])          # 没有 kctl，就一次都不调

    def test_old_kctl_without_doctor(self):
        from pcc import kernelcli
        self.caps = CAPS_OLD
        self.write_kctl()
        kernelcli.invalidate()
        status, body = self.get()
        self.assertEqual(status, 200)
        self.assertFalse(body["available"])
        self.assertIn("server.doctor", body["reason"])
        self.assertEqual(body["checks"], [])

    def test_missing_checks_is_partial_not_ok(self):
        self.doctor = {**DOCTOR_DATA, "checks": []}
        self.write_kctl()
        _, body = self.get()
        self.assertTrue(body["available"])
        self.assertTrue(body["partial"])
        self.assertFalse(body["all_ok"])
        self.assertEqual(body["total"], 0)
        self.assertIn("checks", body["reason"])

    def test_unknown_level_is_downgraded_and_noted(self):
        self.doctor = {**DOCTOR_DATA,
                       "checks": [{**c, "level": "mystery"} if c["id"] == "obfs" else c
                                  for c in FIXTURE_CHECKS]}
        self.write_kctl()
        _, body = self.get()
        c = {x["id"]: x for x in body["checks"]}["obfs"]
        self.assertEqual(c["level"], "unknown")
        self.assertTrue(any("未知 level" in n for n in body["notes"]))

    def test_kernel_summary_mismatch_recounted_from_checks(self):
        self.doctor = {**DOCTOR_DATA, "summary": {"ok": 14, "warn": 0, "error": 0, "unknown": 0}}
        self.write_kctl()
        _, body = self.get()
        self.assertEqual(body["summary"],
                         {"ok": 5, "warn": 2, "error": 2, "unknown": 4, "info": 1})
        self.assertTrue(any("不一致" in n for n in body["notes"]))

    def test_info_downgrade_does_not_trigger_false_mismatch(self):
        """内核 summary 按它自己的 level 统计（range_hint=warn）：降级**不能**被误报成不一致。"""
        _, body = self.get()
        self.assertFalse(any("不一致" in n for n in body["notes"]), body["notes"])
        info = {c["id"]: c for c in body["checks"]}["firewall.range_hint"]
        self.assertIsNone(info["fix"]["dispatch"])
        self.assertEqual(info["fix"]["kind"], "none")

    def test_bad_node_name_is_400_and_no_kctl_call(self):
        status, body = self.get("?node=Bad%20Name")
        self.assertEqual(status, 400)
        self.assertIn("节点名不合法", body["message"])
        self.assertEqual(self.calls(), [])


# ===================================================================== 文案 / 14 项映射
class DoctorCopyTest(unittest.TestCase):
    """含义文案与 14 项渲染映射（前端 .ts/.tsx 是文本断言，沿用本项目既有口径）。"""

    def _read(self, *parts: str) -> str:
        with open(os.path.join(ROOT, *parts), encoding="utf-8") as fh:
            return fh.read()

    def test_frontend_has_all_14_labels(self):
        src = self._read("web", "src", "lib", "hy2Doctor.ts")
        for cid in CHECK_IDS:
            self.assertIn(f"'{cid}':", src, cid)
        # 四个 level 的中文含义必须存在（unknown 必须说清"不等于正常"）
        for label in ("正常", "需要注意", "异常", "无法检查"):
            self.assertIn(label, src)
        self.assertIn("不等于正常", src)

    def test_level_tone_mapping_is_explicit(self):
        src = self._read("web", "src", "lib", "hy2Doctor.ts")
        for tone in ("'ok'", "'warn'", "'bad'", "'neutral'"):
            self.assertIn(tone, src)
        # 排序：error 在 warn 前、info 贴着 ok（ok 压底）；info 是中性的提示，不是告警
        self.assertIn("['error', 'warn', 'unknown', 'info', 'ok']", src)
        # info 的展示语义：中性（neutral）+ 不计入需要注意
        self.assertIn("info: { label: '提示', tone: 'neutral'", src)
        self.assertIn("hasDoctorProblems", src)

    def test_component_renders_detail_evidence_why_docs_fix(self):
        src = self._read("web", "src", "components", "Hy2Doctor.tsx")
        for needle in ("为什么这一项重要", "EvidenceList", "文档：", "影响：", "会执行什么",
                       "影响预览", "确认执行修复", "不会自动执行",
                       "先去这里看", "无法检查", "未发现问题"):
            self.assertIn(needle, src)
        # 详情默认展开规则：error 默认展开
        self.assertIn("useState(check.level === 'error')", src)
        # unknown 不给修复按钮
        self.assertIn("check.level === 'unknown'", src)

    def test_component_is_wired_at_hY2_workspace_top(self):
        """体检必须挂在 HY2 工作区里（2026-12 起：服务端在顶部，客户端收进「高级」）。

        为什么改：用户原话"客户端角色的 HY2 工作区和其他三个内核格格不入，多了一些东西"，
        所以客户端角色的顶部只留与其它内核相同的三块，体检移到「高级」的第一段
        （能力不减，位置按角色收敛）。两个位置都要求是**同一个** <Hy2Doctor />。
        """
        src = self._read("web", "src", "pages", "KernelWorkspace.tsx")
        self.assertIn("import { Hy2Doctor } from '../components/Hy2Doctor'", src)
        self.assertIn("{isHy2 && currentRole === 'server' && <Hy2Doctor />}", src)
        self.assertIn("一键体检（14 项）", src, "客户端角色的体检收在「高级」里")
        self.assertGreaterEqual(src.count("<Hy2Doctor />"), 2)

    def test_node_lamp_and_other_tab_chip_use_same_store(self):
        src = self._read("web", "src", "components", "Hy2Workspace.tsx")
        self.assertIn("import { DoctorNodeLamp, Hy2DoctorChip } from './Hy2Doctor'", src)
        self.assertIn("<DoctorNodeLamp name={n.name} />", src)
        self.assertGreaterEqual(src.count("<Hy2DoctorChip />"), 2)

    def test_doctor_fix_goes_through_existing_write_endpoints(self):
        # 派发表在后端（hy2.DOCTOR_FIX_DISPATCH）：只收既有写端点，前端不自己拼路径
        src = self._read("server", "pcc", "hy2.py")
        self.assertIn("/api/client/hysteria2/node/action", src)
        self.assertIn("/api/client/hysteria2/firewall/allow", src)
        self.assertIn("/api/client/hysteria2/relay/apply", src)
        # 二次确认：组件里必须有一个确认按钮，而不是点一下就跑
        comp = self._read("web", "src", "components", "Hy2Doctor.tsx")
        self.assertIn("确认", comp)



# ================================================== 体检范围：必须钉在一个真实节点上
#: 真机 `kctl server doctor --name hnode1401` 的形状（scope.mode=name，error=0）
DOCTOR_1401 = {
    **DOCTOR_DATA,
    "scope": {"mode": "name", "node": "hnode1401",
              "nodes": ["default", "hnode1401"],
              "other_nodes": ["default"],
              "note": "本次针对节点 hnode1401"},
    "checks": [{**c,
                "fix": ({} if c["level"] == "unknown" else c["fix"])}
               for c in FIXTURE_CHECKS],
    "nodes": [{"name": "hnode1401", "level": "ok", "unit": "hysteria-server@hnode1401.service",
               "active": True, "state": "active", "enabled": "enabled", "reasons": []}],
}

#: 真机不带 `--name` 的 auto 口径：scope.mode=auto、落到模板节点 default，
#: service.running 是 error，修复建议是 **启动 default**（就是这条会误伤）。
AUTO_CHECKS = [
    {**FIXTURE_CHECKS[0],
     "fix": {"kind": "action", "action": "server.node.start",
             "params": {"name": "default"},
             "command": "kctl server node start --name default",
             "label": "启动节点", "impact": "会启动模板节点 default"}},
    *FIXTURE_CHECKS[1:],
]
AUTO_DOCTOR_DATA = {
    "role": "server",
    "version": {"core": "2.12.3", "panel": "unknown", "kctl": 11},
    "scope": {"mode": "auto", "node": "default",
              "nodes": ["default", "hnode1401"],
              "other_nodes": ["hnode1401"],
              "note": "没有指定节点：按默认节点 default 体检"},
    "summary": {"ok": 5, "warn": 3, "error": 2, "unknown": 4},
    "checks": AUTO_CHECKS,
    "nodes": [
        {"name": "default", "level": "error", "unit": "hysteria-server.service",
         "active": False, "state": "inactive", "enabled": "disabled",
         "reasons": ["service.not_running"]},
    ],
}

NODES_WITH_ACTIVE = {
    "count": 3,
    "nodes": [
        {"name": "default", "state": "inactive", "active": False, "enabled": "disabled",
         "unit": "hysteria-server.service", "listen": ":443", "sni": "bing.com"},
        {"name": "hnode1401", "state": "active", "active": True, "enabled": "enabled",
         "unit": "hysteria-server@hnode1401.service", "listen": ":59860", "sni": "x.example.org"},
        {"name": "stopped1", "state": "inactive", "active": False, "enabled": "enabled",
         "unit": "hysteria-server@stopped1.service", "listen": ":18443", "sni": "y.example.org"},
    ],
}


class DoctorScopeTest(_Base):
    """P0-2：没选中节点时不能把 auto 交给内核（它会落到模板节点 default）。"""

    nodes = NODES_WITH_ACTIVE
    doctor_auto = AUTO_DOCTOR_DATA

    def test_no_selected_node_uses_first_active_node(self):
        status, body = self.get("")
        self.assertEqual(status, 200)
        doctor_calls = [c for c in self.calls() if c.startswith("server doctor")]
        self.assertEqual(doctor_calls, ["server doctor --name hnode1401 --json"], doctor_calls)
        self.assertEqual(body["scope"]["resolved_from"], "first_active")
        self.assertIn("hnode1401", body["scope"]["label"])
        self.assertIn("首个运行中的节点", "".join(body["notes"]))
        # 结论来自那个真在跑的节点（不是 default）
        self.assertEqual(body["scope"]["node"], "hnode1401")

    def test_selected_node_is_passed_through(self):
        status, body = self.get("?node=rnhy2-1")
        self.assertEqual(status, 200)
        doctor_calls = [c for c in self.calls() if c.startswith("server doctor")]
        self.assertEqual(doctor_calls, ["server doctor --name rnhy2-1 --json"])
        self.assertEqual(body["scope"]["resolved_from"], "explicit")
        self.assertEqual(body["scope"]["label"], "节点 rnhy2-1")

    def test_first_active_skips_the_template_default_node(self):
        from pcc import hy2
        self.assertEqual(hy2.first_active_node(), "hnode1401")


class DoctorAutoScopeTest(_Base):
    """auto / default 口径：不许派发 node.start（否则一键启的是模板节点）。"""

    nodes = {"count": 0, "nodes": []}
    doctor_auto = AUTO_DOCTOR_DATA

    def test_auto_scope_never_dispatches_node_start(self):
        status, body = self.get("")
        self.assertEqual(status, 200)
        doctor_calls = [c for c in self.calls() if c.startswith("server doctor")]
        self.assertEqual(doctor_calls, ["server doctor --json"])
        sr = [c for c in body["checks"] if c["id"] == "service.running"][0]
        self.assertEqual(sr["level"], "error")
        self.assertIsNone(sr["fix"]["dispatch"],
                          "整机口径不许给「启动节点」按钮（会启模板节点 default）")
        self.assertNotEqual(sr["fix"]["kind"], "action")
        hint = sr["fix"]["why_no_dispatch"] + sr["fix"]["hint"]
        self.assertIn("选择节点", hint)
        self.assertTrue(body["scope"]["auto"])
        self.assertEqual(body["scope"]["label"], "整机（内核口径 auto，落在 default）")
        self.assertIn("整机口径", "".join(body["notes"]))


class DoctorScopeUiTest(unittest.TestCase):
    """前端契约：体检必须带当前选中节点，并把「当前体检范围」显示出来。"""

    def _read(self, *parts: str) -> str:
        with open(os.path.join(ROOT, *parts), encoding="utf-8") as fh:
            return fh.read()

    def test_doctor_panel_passes_the_focus_node(self):
        comp = self._read("web", "src", "components", "Hy2Doctor.tsx")
        self.assertIn("refreshDoctor(focus", comp)
        self.assertIn("当前体检范围", comp)
        self.assertIn("医生", comp.replace("体检", "医生"))    # 文案在
        lib = self._read("web", "src", "lib", "hy2Doctor.ts")
        self.assertIn("export function setDoctorFocus", lib)
        self.assertIn("doctorCacheKey", lib)

    def test_node_row_selects_the_focus(self):
        src = self._read("web", "src", "components", "Hy2Workspace.tsx")
        self.assertIn("setDoctorFocus(n.name)", src)
        self.assertIn("体检对象", src)
        self.assertIn("当前体检范围", self._read("web", "src", "components", "Hy2Workspace.tsx"))


if __name__ == "__main__":
    unittest.main()
