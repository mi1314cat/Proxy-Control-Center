"""节点合并列表 + 启停三态 + 建完提示 + 首端口放行标记（PCC 2.1 · 用户实测三件事）。

对应用户原话：
  1. "我尝试创建了一个，创建成功了，但它是停止的状态，为什么？"
     → 建节点故意不启动；接口必须如实回 `started:false` + 一句"未启动"，且**不自动启动**。
  2. "我发现节点里面没有，而是在『节点与中继』里面有这个东西，这两个到底有什么区别？"
     → 「节点」Tab 现在以 `kctl server nodes`（磁盘真相）为准，未启动的节点也必须出现。
  3. 期望"建完能直接启动，并且一目了然" → `POST .../node/action` 一键启动，
     三态呈现：OK（带 final_state）/ *_FAILED（带 kernel_error 原文）/ 已回滚。

数据全部来自**假 kctl.sh**（只按 argv 输出写死 JSON + 记录 argv），不依赖本机是否装了
hysteria2，也不执行任何内核脚本；HTTP 走真实路由（`api_hy2.register`）。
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
ENV_DATA = "PCC_TEST_NODE_DATA"
ENV_REC = "PCC_TEST_NODE_REC"

#: 三个节点，覆盖「运行中 / 已停止 / 未启用」三态 + 证书 copy|link
NODES_OK = {
    "count": 3,
    "nodes": [
        {"name": "default", "file": "/etc/hysteria/config.yaml", "listen": ":443",
         "sni": "bing.com", "protocol": "hysteria2", "state": "active", "active": True,
         "enabled": "enabled", "unit": "hysteria-server.service",
         "cert": "/etc/hysteria/server.crt", "cert_mode": "selfsigned",
         "cert_source": "", "cert_stale": None},
        {"name": "stopped1", "file": "/etc/hysteria/stopped1.yaml", "listen": ":18443",
         "sni": "example.org", "protocol": "hysteria2", "state": "inactive",
         "active": False, "enabled": "enabled", "unit": "hysteria-server@stopped1.service",
         "cert": "/etc/hysteria/server-stopped1.crt", "cert_mode": "copy",
         "cert_source": "/home/web/certs/a.crt", "cert_stale": True},
        # ⭐ 刚建完、从没启动过的节点：它必须出现在「节点」Tab 里（用户说"节点里面没有"）
        {"name": "fresh1", "file": "/etc/hysteria/fresh1.yaml", "listen": ":40000-40002",
         "sni": "bing.com", "protocol": "hysteria2", "state": "inactive",
         "active": False, "enabled": "disabled", "unit": "hysteria-server@fresh1.service",
         "cert": "/etc/hysteria/server-fresh1.crt", "cert_mode": "link",
         "cert_source": "/home/web/certs/fresh1.crt", "cert_stale": False,
         "hop": {"enabled": True, "range": "40000-40002", "first_port": 40000,
                 "range_length": 3}},
    ],
}

FIREWALL_OK = {
    "backend": "ufw", "active": True, "ports_open_count": 12,
    "ports_open": [], "notes": ["端口跳跃: 宿主侧只需放行区间首端口"],
    "nodes": [
        {"name": "default", "listen": "443", "port": 443, "hop": False,
         "first_port_open": True, "hop_range_open": True, "missing_sample": []},
        {"name": "stopped1", "listen": "18443", "port": 18443, "hop": False,
         "first_port_open": False, "hop_range_open": False, "missing_sample": []},
        {"name": "fresh1", "listen": "40000-40002", "port": 40000, "hop": True,
         "first_port_open": True, "hop_range_open": True, "missing_sample": []},
    ],
}

RELAY_OK = {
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

SHUNT_OK = {
    "name": "default", "file": "/etc/hysteria/config.yaml", "listen": ":443",
    "mode": "direct", "shunted": False,
    "acl": {"present": False, "syntax": "inline", "count": 0, "rules": [],
            "file": "", "rules_file": ""},
    "outbounds": {"present": False, "count": 0, "default": "", "items": []},
    "note": "",
}

CAPS_OK = {
    "schema": 1, "role": "server",
    "entrypoints": {"menu": "hy2-panel-b.sh"},
    "commands": {
        "server.nodes": {"supported": True},
        "server.node.create": {"supported": True,
                               "options": ["--name", "--port", "--domain"]},
        "server.node.delete": {"supported": True, "root_required": True},
        "server.node.start": {"supported": True, "root_required": True,
                              "restarts_service": True},
        "server.node.stop": {"supported": True, "root_required": True,
                             "restarts_service": True},
        "server.node.restart": {"supported": True, "root_required": True,
                                "restarts_service": True},
        "server.firewall": {"supported": True},
    },
}

#: 启停成功（内核 node_ctl_core 的 ok 路径）
STARTED_OK = {"ok": True, "code": "OK",
              "message": "节点 fresh1 已启动并确认 active (hysteria-server@fresh1.service=active)",
              "action": "start", "name": "fresh1",
              "unit": "hysteria-server@fresh1.service",
              "file": "/etc/hysteria/fresh1.yaml",
              "changed": True, "previous_state": "inactive", "final_state": "active",
              "enabled": "enabled", "kernel_error": "", "log_tail": []}

#: 启停失败（真机实测：端口被占，起来就死）
START_FAILED = {"ok": False, "code": "START_FAILED",
                "message": ("start 后 hysteria-server@pccbad.service 没稳定在 active "
                            "(最终状态: failed)。内核原文: FATAL failed to load server config "
                            '{"error": "invalid config: listen: listen udp :59860: bind: '
                            'address already in use"}'),
                "action": "start", "name": "pccbad",
                "unit": "hysteria-server@pccbad.service",
                "file": "/etc/hysteria/pccbad.yaml",
                "changed": False, "previous_state": "inactive", "final_state": "failed",
                "enabled": "disabled",
                "kernel_error": ('FATAL failed to load server config {"error": "invalid config: '
                                 'listen: listen udp :59860: bind: address already in use"}'),
                "log_tail": ["systemd[1]: Started hysteria-server@pccbad.service.",
                             "hysteria: FATAL failed to load server config"]}

#: 已回滚（共用状态机的第三态；节点启停目前不会发，但接口必须能如实呈现）
ROLLED_BACK = {"ok": False, "code": "ROLLED_BACK",
               "message": "操作失败; 已回滚到操作前状态并确认 active",
               "action": "start", "name": "fresh1",
               "unit": "hysteria-server@fresh1.service",
               "file": "/etc/hysteria/fresh1.yaml",
               "changed": True, "previous_state": "inactive", "final_state": "active",
               "enabled": "enabled", "kernel_error": "FATAL something",
               "log_tail": ["FATAL something"]}

CREATED_OK = {"ok": True, "created": True, "started": False, "name": "fresh2",
              "file": "/etc/hysteria/fresh2.yaml", "cert": "/etc/hysteria/server-fresh2.crt",
              "key": "/etc/hysteria/server-fresh2.key", "sni": "bing.com",
              "port": 40100, "obfs": False, "bandwidth": "",
              "unit": "hysteria-server@fresh2.service", "unit_template": True,
              "validated": True, "client_yaml": "/root/catmi/hy2/nodes/fresh2/client.yaml"}


def _purge(caps: dict) -> dict:
    """把某几条能力从 caps 里拿掉（模拟旧 kctl：缺 server.node.start）。"""
    out = json.loads(json.dumps(caps))
    for key in caps.get("__drop__", []):
        (out.get("commands") or {}).pop(key, None)
    out.pop("__drop__", None)
    return out


_FAKE_KCTL = """#!/bin/bash
rec="${PCC_TEST_NODE_REC:-}"
if [[ -n "$rec" ]]; then printf '%s\\n' "$*" >> "$rec"; fi
d="${PCC_TEST_NODE_DATA:-}"
args=""
for a in "$@"; do
  case "$a" in --json) ;; *) args="${args:+$args }$a" ;; esac
done
key="${args# }"
case "$key" in
  capabilities) cat "$d/caps.json" ;;
  "server nodes") cat "$d/nodes.json" ;;
  "server firewall") cat "$d/firewall.json"; exit "$(cat "$d/firewall.rc" 2>/dev/null || echo 0)" ;;
  "server relay list") cat "$d/relay.json" ;;
  "server shunt show --name default") cat "$d/shunt.json" ;;
  "server node start --name fresh1") cat "$d/action_ok.json" ;;
  "server node stop --name fresh1") cat "$d/stop_ok.json" ;;
  "server node restart --name stopped1") cat "$d/action_ok.json" ;;
  "server node start --name pccbad") cat "$d/action_failed.json"; exit 1 ;;
  "server node start --name rollme") cat "$d/action_rolled.json"; exit 1 ;;
  "server node delete --name stopped1") cat "$d/delete_ok.json" ;;
  "server node create --name fresh2 --port 40100 --domain bing.com") cat "$d/create_ok.json" ;;
  *)
    printf '%s\\n' '{"ok":false,"code":"INVALID_ARGUMENT","message":"unknown","data":null,"meta":{"schema":1,"project":"hysteria2"}}'
    exit 2 ;;
esac
"""


def _doc(data: dict, ok: bool = True, code: str = "OK", message: str = "ok") -> dict:
    return {"ok": ok, "code": code, "message": message, "data": data,
            "meta": {"schema": 1, "project": "hysteria2"}}


class _Base(unittest.TestCase):
    caps = CAPS_OK
    #: ok = 内核支持；missing = 老 kctl 没这条命令；broken = 命令失败（真的读不到）
    firewall_mode = "ok"
    #: `server nodes` 的 payload（有的用例要节点自带 firewall{}）
    nodes_fixture = NODES_OK

    def setUp(self):
        from pcc import kernelcli
        from pcc.config import CONFIG
        self.tmp = tempfile.mkdtemp(prefix="pcc-node-ops-")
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
        caps = self.caps
        if isinstance(caps, dict) and "__drop__" in caps:
            caps = _purge(caps)
        data = os.path.join(self.tmp, "data")
        os.makedirs(data, exist_ok=True)
        files = {
            "caps.json": _doc(caps),
            "nodes.json": _doc(self.nodes_fixture),
            "relay.json": _doc(RELAY_OK),
            "shunt.json": _doc(SHUNT_OK),
            "action_ok.json": _doc(STARTED_OK),
            "stop_ok.json": _doc({**STARTED_OK, "action": "stop", "name": "fresh1",
                                  "unit": "hysteria-server@fresh1.service",
                                  "final_state": "inactive",
                                  "previous_state": "active"}),
            "action_failed.json": _doc(START_FAILED, ok=False, code="START_FAILED",
                                       message=START_FAILED["message"]),
            "action_rolled.json": _doc(ROLLED_BACK, ok=False, code="ROLLED_BACK",
                                       message=ROLLED_BACK["message"]),
            "delete_ok.json": _doc({"ok": True, "removed": True, "name": "stopped1",
                                    "backup": "/tmp/hy2-node-del-bak/node-stopped1.tar.gz",
                                    "backup_dir": "/tmp/hy2-node-del-bak",
                                    "unit": "hysteria-server@stopped1.service",
                                    "removed_paths": ["/etc/hysteria/stopped1.yaml",
                                                      "/etc/hysteria/server-stopped1.crt"]}),
            "create_ok.json": _doc(CREATED_OK),
        }
        if self.firewall_mode == "ok":
            files["firewall.json"] = _doc(FIREWALL_OK)
            fw_rc = "0"
        elif self.firewall_mode == "missing":
            files["firewall.json"] = {"ok": False, "code": "UNSUPPORTED",
                                      "message": "旧 kctl 没有 server firewall",
                                      "data": None,
                                      "meta": {"schema": 1, "project": "hysteria2"}}
            fw_rc = "3"
        else:                                    # broken：命令存在但跑挂了
            files["firewall.json"] = {"ok": False, "code": "INTERNAL",
                                      "message": "ufw status 读取失败",
                                      "data": None,
                                      "meta": {"schema": 1, "project": "hysteria2"}}
            fw_rc = "1"
        for name, doc in files.items():
            with open(os.path.join(data, name), "w", encoding="utf-8") as fh:
                json.dump(doc, fh, ensure_ascii=False)
        with open(os.path.join(data, "firewall.rc"), "w", encoding="utf-8") as fh:
            fh.write(fw_rc)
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
            return [ln.rstrip("\n") for ln in fh if ln.strip()]

    def call(self, body, path="/api/client/hysteria2/node/action", method="POST"):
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


# ===================================================================== 列表合并
class NodesComeFromDiskTest(_Base):
    """「节点」Tab 的数据源 = `kctl server nodes`（磁盘真相），不是 PCC 的库。"""

    def test_never_started_node_is_listed(self):
        from pcc import hy2
        view = hy2.collect(role="server")
        names = [n["name"] for n in view["nodes"]]
        self.assertEqual(names, ["default", "stopped1", "fresh1"])
        fresh = next(n for n in view["nodes"] if n["name"] == "fresh1")
        self.assertFalse(fresh["active"])
        self.assertEqual(fresh["enabled"], "disabled")     # ← 「未启用」的依据
        self.assertEqual(fresh["cert_mode"], "link")
        self.assertEqual(fresh["hop"]["range"], "40000-40002")
        self.assertEqual(view["counts"]["nodes_never_started"], 1)

    def test_first_port_open_is_merged_from_firewall(self):
        from pcc import hy2
        view = hy2.collect(role="server")
        by_name = {n["name"]: n for n in view["nodes"]}
        self.assertTrue(by_name["default"]["first_port_open"])
        self.assertFalse(by_name["stopped1"]["first_port_open"])
        self.assertTrue(by_name["fresh1"]["first_port_open"])
        self.assertEqual(view["firewall"]["backend"], "ufw")
        self.assertTrue(view["firewall"]["available"])

    def test_cert_mode_is_exposed(self):
        from pcc import hy2
        view = hy2.collect(role="server")
        by_name = {n["name"]: n for n in view["nodes"]}
        self.assertEqual(by_name["stopped1"]["cert_mode"], "copy")
        self.assertEqual(by_name["stopped1"]["cert_source"], "/home/web/certs/a.crt")
        self.assertTrue(by_name["stopped1"]["cert_stale"])


class FirewallUnreadableTest(_Base):
    """防火墙读不到 ≠ 端口没放行：字段留 None（前端显示"—"），并给出原因。"""

    firewall_mode = "missing"

    def test_unknown_stays_unknown(self):
        from pcc import hy2
        view = hy2.collect(role="server")
        self.assertIsNone(view["nodes"][0]["first_port_open"])
        self.assertFalse(view["firewall"]["available"])
        self.assertTrue(view["firewall"]["reason"])
        # 老 kctl 没有这条命令 = "这台机器没这个能力"，不该把整页标成 partial
        # （否则真字段缺失反而被这条黄条淹掉）
        self.assertFalse(view["partial"])


class FirewallBrokenTest(_Base):
    """命令存在但跑挂了：这才是"数据丢了"，要进 partial_fields。"""

    firewall_mode = "broken"

    def test_hard_failure_is_reported_as_partial(self):
        from pcc import hy2
        view = hy2.collect(role="server")
        self.assertIsNone(view["nodes"][0]["first_port_open"])
        self.assertFalse(view["firewall"]["available"])
        self.assertTrue(view["partial"])
        self.assertTrue(any(x.startswith("firewall:") for x in view["partial_fields"]),
                        view["partial_fields"])


# ===================================================================== 启停三态
class NodeActionThreeStatesTest(_Base):
    """启动结果三态：成功（final_state）/ 失败（kernel_error 原文）/ 已回滚。"""

    def test_start_ok_returns_final_state(self):
        status, body = self.call({"node": "fresh1", "action": "start"})
        self.assertEqual(status, 200, body)
        self.assertTrue(body["ok"])
        self.assertEqual(body["state"], "OK")
        self.assertEqual(body["final_state"], "active")
        self.assertTrue(body["changed"])
        self.assertEqual(body["unit"], "hysteria-server@fresh1.service")
        self.assertEqual(body["command"], ["server", "node", "start", "--name", "fresh1"])
        self.assertIn("server node start --name fresh1", "\n".join(self.calls()))

    def test_start_failure_carries_kernel_error(self):
        status, body = self.call({"node": "pccbad", "action": "start"})
        self.assertEqual(status, 500, body)
        d = body["detail"]
        self.assertEqual(d["state"], "START_FAILED")
        self.assertEqual(d["final_state"], "failed")
        self.assertIn("bind: address already in use", d["kernel_error"])
        self.assertEqual(len(d["log_tail"]), 2)
        self.assertTrue(d["is_failed"])
        self.assertFalse(d["is_rolled_back"])
        # 内核原文必须同时出现在 message 里（用户先看提示，再看细节）
        self.assertIn("bind: address already in use", body["message"])

    def test_rolled_back_is_the_third_state(self):
        status, body = self.call({"node": "rollme", "action": "start"})
        self.assertEqual(status, 409, body)
        d = body["detail"]
        self.assertEqual(d["state"], "ROLLED_BACK")
        self.assertTrue(d["is_rolled_back"])
        self.assertFalse(d["is_failed"])
        self.assertEqual(d["state_label"], "已回滚")

    def test_stop_and_restart_use_the_same_contract(self):
        status, body = self.call({"node": "fresh1", "action": "stop"})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["final_state"], "inactive")
        self.assertEqual(body["action_label"], "停止")
        calls = "\n".join(self.calls())
        self.assertIn("server node stop --name fresh1", calls)

    def test_bad_input_never_calls_kctl(self):
        status, _ = self.call({"node": "../etc", "action": "start"})
        self.assertEqual(status, 400)
        self.assertEqual(self.calls(), [])
        status, _ = self.call({"node": "fresh1", "action": "explode"})
        self.assertEqual(status, 400)
        self.assertEqual(self.calls(), [])

    def test_client_role_is_forbidden(self):
        from pcc.config import CONFIG
        CONFIG.role = "client"
        status, _ = self.call({"node": "fresh1", "action": "start"})
        self.assertEqual(status, 403)
        self.assertEqual(self.calls(), [])


class NodeDeleteTest(_Base):
    """删除是破坏性操作：护栏 + 备份路径要回来。"""

    def test_delete_requires_confirm(self):
        status, _ = self.call({"node": "stopped1"}, path="/api/client/hysteria2/node/delete")
        self.assertEqual(status, 400)
        self.assertEqual(self.calls(), [])

    def test_delete_returns_backup(self):
        status, body = self.call({"node": "stopped1", "confirm": "DELETE"},
                                 path="/api/client/hysteria2/node/delete")
        self.assertEqual(status, 200, body)
        self.assertTrue(body["removed"])
        self.assertTrue(body["backup"].endswith(".tar.gz"))
        self.assertIn("/etc/hysteria/stopped1.yaml", body["removed_paths"])

    def test_default_node_is_not_deletable(self):
        status, _ = self.call({"node": "default", "confirm": "DELETE"},
                              path="/api/client/hysteria2/node/delete")
        self.assertEqual(status, 400)
        self.assertEqual(self.calls(), [])


# ===================================================================== 建完不自动启动
class CreateDoesNotStartTest(_Base):
    """建完**不自动启动**（先看再动）；接口要明确回 started:false 并提示怎么启动。"""

    def test_create_reports_not_started(self):
        status, body = self.call({"name": "fresh2", "port": 40100, "domain": "bing.com"},
                                 path="/api/client/hysteria2/node")
        self.assertEqual(status, 200, body)
        self.assertFalse(body["node"]["started"])
        self.assertTrue(any("没有启动" in n or "未启动" in n for n in body["notes"]),
                        body["notes"])
        calls = "\n".join(self.calls())
        self.assertIn("server node create", calls)
        self.assertNotIn("server node start", calls)     # ⭐ 绝不偷偷启动

    def test_capability_gate_explains_a_button_that_must_be_grey(self):
        from pcc import hy2
        ops = hy2.node_ops_availability()
        self.assertTrue(ops["available"])
        self.assertTrue(ops["actions"]["start"]["supported"])
        self.assertEqual(ops["supported_actions"], ["start", "stop", "restart"])


class MissingCapabilityTest(_Base):
    """旧 kctl 没有 server.node.start → 按钮置灰 + 说清原因（不假装能点）。"""

    caps = {**CAPS_OK, "__drop__": ["server.node.start"]}

    def test_start_is_reported_unsupported_with_reason(self):
        from pcc import hy2
        ops = hy2.node_ops_availability()
        self.assertFalse(ops["available"])
        self.assertFalse(ops["actions"]["start"]["supported"])
        self.assertTrue(ops["actions"]["start"]["reason"])
        self.assertIn("server.node.start", ops["actions"]["start"]["reason"])
        self.assertEqual(ops["supported_actions"], ["stop", "restart"])


# ===================================================================== 首端口真值
#: 真机 `server nodes` 每节点本来就带 firewall{first_port_open,hop_range_open}
NODES_WITH_FW = json.loads(json.dumps(NODES_OK))
for _n in NODES_WITH_FW["nodes"]:
    _n["firewall"] = {
        "first_port_open": _n["name"] != "stopped1",
        "hop_range_open": True if _n["name"] == "fresh1" else None,
        "backend": "ufw", "auto_rules": [],
    }


class NodeFirewallTruthTest(_Base):
    """S6：`server firewall` 读不到时，不能把节点自带的首端口真值丢掉。"""

    firewall_mode = "missing"
    nodes_fixture = NODES_WITH_FW

    def test_node_block_is_used_when_firewall_command_fails(self):
        from pcc import hy2
        view = hy2.collect(role="server")
        by_name = {n["name"]: n for n in view["nodes"]}
        self.assertTrue(by_name["default"]["first_port_open"])
        self.assertFalse(by_name["stopped1"]["first_port_open"])
        self.assertTrue(by_name["fresh1"]["hop_range_open"])
        # 命令确实失败了（这是"没读到"，不是"没放行"）；但没有因此丢掉节点里的值
        self.assertFalse(view["firewall"]["available"])
        self.assertFalse(view["partial"])


class CreateNotePointsToOneClickStartTest(_Base):
    """S1：建节点结果卡与后端 note 不能再互相打架（一个给按钮、一个叫去内核菜单）。"""

    def test_note_points_at_the_one_click_start(self):
        status, body = self.call({"name": "fresh2", "port": 40100, "domain": "bing.com"},
                                 path="/api/client/hysteria2/node")
        self.assertEqual(status, 200, body)
        notes = "".join(body["notes"])
        self.assertIn("立即启动", notes)
        self.assertNotIn("内核原生菜单", notes)
        self.assertNotIn("多节点管理", notes)
