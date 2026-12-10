"""中继映射的增删与应用 + PCC 三步向导（用户："希望能在 Web 界面上直观使用"）。

这一组测试盯的是**接口契约与唯一路径**，不是实现细节：

  * 加/删映射的唯一写路径 = `kctl server relay mapping add|remove`（argv 逐字断言），
    应用 = `kctl server relay apply`，探测 = `kctl server relay probe`；PCC 不写文件、不碰 systemd。
  * 映射增删**不重启**（`applied:false` + `apply_hint`），只有 apply 会重启。
  * 幂等：同一条映射重复添加 → 内核回 `added:false` → 200，不是错误。
  * 冲突：本地端口被占 / 已指向别的远端 → 409，detail 里带 `conflict_with` / `port_check`。
  * apply 三态：200 已生效（带 generated 摘要）/ 409 已回滚（带 kernel_error + manual_command）
    / 500 回滚失败或第一次下发就失败；0 条映射时 apply=停止（200 + state=stopped）。
  * probe 三态：ok（TCP 真连）/ sent_only（UDP 只证明去程）/ unreachable（"不通"也是 200）。
  * 向导步骤状态机（`hy2.relay_wizard` 是纯函数，这里直接喂 payload 断言状态）。
  * 能力缺失（老 kctl）→ 409/503 + 原因；client 角色 → 403；参数错 → 400 且**零 kctl 写调用**。

数据全部来自**假 kctl.sh**（只按 argv 输出写死 JSON + 记录 argv），不碰本机任何文件。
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
ENV_DATA = "PCC_TEST_RELAY_DATA"
ENV_REC = "PCC_TEST_RELAY_REC"
WEB = os.path.join(ROOT, "web", "src")

# ------------------------------------------------------------------ 数据 fixture
NODES = {
    "count": 1,
    "nodes": [{
        "name": "rnhy2-1", "file": "/etc/hysteria/rnhy2-1.yaml",
        "listen": ":59860-59875", "sni": "node-a.example.org",
        "protocol": "hysteria2", "state": "active", "active": True,
        "enabled": "enabled", "unit": "hysteria-server@rnhy2-1.service",
        "cert": "/etc/hysteria/server.crt", "cert_mode": "link", "cert_source": "",
        "cert_stale": False,
        # 中继向导"从我的节点导入"要展示的摘要（只有存在性，没有口令）
        "obfs": {"type": "salamander", "enabled": True, "password_set": True},
        "auth": {"type": "password", "password_set": True},
        "ech": {"enabled": True, "key_path": "/etc/hysteria/ech-rnhy2-1.pem",
                "config_list": "AET+DQ...", "public_name": "www.microsoft.com",
                "parse_ok": True, "config_list_source": "pem:ECH CONFIGS",
                "dns_verified": None, "note": ""},
        "hop": {"enabled": True, "range": "59860-59875", "first_port": 59860,
                "range_length": 16},
        "firewall": {"first_port_open": True, "hop_range_open": True,
                     "backend": "ufw", "auto_rules": [], "available": True},
    }],
}

RELAY_LIST = {
    "install_dir": "/root/catmi/hy2",
    "relay": {"conf_file": "/root/catmi/hy2/relay.conf", "present": True,
              "count": 1, "pending_apply": True, "applied_count": 0, "pending_count": 1,
              "mappings": [{"index": 1, "line": 1, "proto": "tcp",
                            "listen": "127.0.0.1:18080", "local": "127.0.0.1:18080",
                            "remote": "127.0.0.1:22", "port": 18080,
                            "enabled": False, "raw": "tcp 127.0.0.1:18080 127.0.0.1:22"}]},
    "server": {"file": "/root/catmi/hy2/relay-server.conf", "present": True,
               "source": "relay-server.conf", "addr": "127.0.0.1:59860",
               "auth_set": True, "sni": "node-a.example.org", "node": "rnhy2-1"},
    "client_config": {"file": "/root/catmi/hy2/client-relay.yaml", "present": False,
                      "tcp_forwarding": 0, "udp_forwarding": 0, "has_socks5": False},
    "service": {"unit": "hysteria-relayclient.service",
                "unit_file": "/etc/systemd/system/hysteria-relayclient.service",
                "unit_file_present": False, "active": "inactive", "enabled": "not-found"},
    "ready": True,
}

MAPPING_LIST = {
    "conf_file": "/root/catmi/hy2/relay.conf", "present": True,
    "count": 1, "applied_count": 0, "pending_count": 1, "pending_apply": True,
    "mappings": [{"index": 1, "line": 1, "local": "127.0.0.1:18080",
                  "remote": "127.0.0.1:22", "proto": "tcp", "port": 18080,
                  "enabled": False}],
    "server": {"addr": "127.0.0.1:59860", "sni": "node-a.example.org",
               "auth_set": True, "source": "relay-server.conf"},
    "service": {"unit": "hysteria-relayclient.service",
                "unit_file": "/etc/systemd/system/hysteria-relayclient.service",
                "unit_file_present": False, "active": "inactive", "enabled": "not-found"},
}

ADD_OK = {
    "ok": True, "added": True, "index": 1, "count": 1,
    "mapping": {"index": 1, "line": 1, "proto": "tcp",
                "local": "127.0.0.1:18080", "remote": "127.0.0.1:22"},
    "conf_file": "/root/catmi/hy2/relay.conf", "backup": "",
    "message": "已添加映射 #1（tcp 127.0.0.1:18080 -> 127.0.0.1:22）",
}

ADD_DUP = {
    **ADD_OK, "added": False, "dup": True, "backup": "",
    "message": "这条映射已经存在（幂等：没有重复写入）",
}

ADD_CONFLICT = {
    "ok": False, "code": "CONFLICT", "state": "conflict",
    "conflict_with": {"index": 1, "line": 1, "proto": "tcp",
                      "local": "127.0.0.1:18080", "remote": "127.0.0.1:22"},
    "message": ("本地端口 18081 已经有一条 tcp 映射指向 127.0.0.1:22（#1）；"
                "同一个本地端口不允许同时指向两个远端。要么先删掉它，要么换一个本地端口。"),
}

REMOVE_OK = {
    "ok": True, "removed": True, "index": 1, "count": 0,
    "mapping": {"index": 1, "line": 1, "proto": "tcp",
                "local": "127.0.0.1:18080", "remote": "127.0.0.1:22"},
    "conf_file": "/root/catmi/hy2/relay.conf",
    "backup": "/tmp/hy2-relay-bak/relay.conf-20261206-040402-3581013",
    "message": "已删除映射 #1（tcp 127.0.0.1:18080 -> 127.0.0.1:22）",
}

APPLY_OK = {
    "ok": True, "code": "OK",
    "message": "中继客户端已重启并确认 active（hysteria-relayclient.service=active）",
    "applied": True, "restarted": True, "stopped": False,
    "final_state": "active", "rolled_back": False,
    "generated": {"tcp": 1, "udp": 0, "server": "127.0.0.1:59860-59875",
                  "hop": "59860-59875", "obfs": True, "ech": True, "socks5": True,
                  "bytes": 895, "sha256": "2d64eb607c3be62d",
                  "path": "/root/catmi/hy2/client-relay.yaml", "written": True},
    "service": {"unit": "hysteria-relayclient.service",
                "unit_file": "/etc/systemd/system/hysteria-relayclient.service",
                "active": "active", "enabled": "enabled"},
    "kernel_error": "", "log_tail": [], "backup": "",
    "failed_config_backup": "",
    "conf_file": "/root/catmi/hy2/client-relay.yaml",
}

APPLY_STOPPED = {
    **APPLY_OK,
    "message": "relay.conf 里没有映射: 已停止并 disable 中继客户端（hysteria-relayclient.service=inactive）",
    "applied": True, "restarted": False, "stopped": True,
    "final_state": "inactive",
    "generated": {},
    "service": {"unit": "hysteria-relayclient.service",
                "unit_file": "/etc/systemd/system/hysteria-relayclient.service",
                "active": "inactive", "enabled": "disabled"},
}

#: 已回滚：apply 失败 → 内核用写前备份盖回去并重启确认 active
APPLY_ROLLED_BACK = {
    **APPLY_OK, "ok": False, "code": "ROLLED_BACK",
    "message": ("apply 后 hysteria-relayclient.service 没稳定在 active（最终状态: activating）。"
                "内核原文: FATAL failed to run TCP forwarding {\"error\": \"invalid config: listen: "
                "listen tcp4 127.0.0.1:18081: bind: address already in use\"}；"
                "已用写前备份回滚并确认 active（备份: /tmp/hy2-relay-bak/client-relay.yaml-1）"),
    "applied": False, "restarted": True, "stopped": False,
    "final_state": "active", "rolled_back": True,
    "generated": {**APPLY_OK["generated"], "tcp": 2, "written": True},
    "backup": "/tmp/hy2-relay-bak/client-relay.yaml-20261206-040229-3579663",
    "failed_config_backup": "/tmp/hy2-relay-bak/client-relay-failed-1.yaml",
    "kernel_error": ("FATAL failed to run TCP forwarding {\"error\": \"invalid config: listen: "
                     "listen tcp4 127.0.0.1:18081: bind: address already in use\"}"),
    "log_tail": ["Started hysteria-relayclient.service", "FATAL failed to run TCP forwarding"],
}

APPLY_ROLLBACK_FAILED = {
    **APPLY_ROLLED_BACK, "code": "ROLLBACK_FAILED",
    "message": ("... 回滚到 /tmp/hy2-relay-bak/client-relay.yaml-1 后 hysteria-relayclient.service "
                "仍未 active（最后状态: failed）。手工恢复: cp /tmp/hy2-relay-bak/client-relay.yaml-1 "
                "/root/catmi/hy2/client-relay.yaml && systemctl restart hysteria-relayclient"),
    "final_state": "failed", "restarted": False,
}

APPLY_FIRST_FAILED = {
    **APPLY_ROLLED_BACK, "code": "APPLY_FAILED", "rolled_back": False,
    "message": ("apply 后 hysteria-relayclient.service 没稳定在 active（最终状态: failed）。"
                "内核原文: FATAL failed to initialize client；这是第一次下发（没有上一份 client-relay.yaml "
                "可回滚）, 已停掉中继客户端。"),
    "backup": "", "final_state": "inactive",
}

APPLY_VALIDATION = {
    "ok": False, "code": "VALIDATION_FAILED",
    "message": "没有中继映射, 请先添加 (relay.conf 不存在)",
    "applied": False, "restarted": False, "stopped": False,
    "final_state": "unknown", "rolled_back": False,
    "generated": {}, "service": {"unit": "hysteria-relayclient.service",
                                 "unit_file": "", "active": "unknown", "enabled": "unknown"},
    "kernel_error": "", "log_tail": [], "backup": "", "failed_config_backup": "",
    "conf_file": "/root/catmi/hy2/client-relay.yaml",
}

PROBE_OK = {
    "host": "127.0.0.1", "port": 22, "proto": "tcp", "reachable": True, "sent": True,
    "evidence": "tcp_connect_ok", "elapsed_ms": 4, "errno": None, "error": "", "note": "",
    "scope": "在本机发起的一次探测",
}

PROBE_SENT_ONLY = {
    "host": "127.0.0.1", "port": 18090, "proto": "udp", "reachable": None, "sent": True,
    "evidence": "udp_sent_only", "elapsed_ms": 1505, "errno": None, "error": "",
    "note": ("UDP 无连接: 这里只证明**去程包已从本机发出**, 不能证明对端在监听/放行"),
}

PROBE_UNREACHABLE = {
    "host": "127.0.0.1", "port": 12345, "proto": "tcp", "reachable": False, "sent": False,
    "evidence": "tcp_refused", "elapsed_ms": 2, "errno": 111,
    "error": "[Errno 111] Connection refused",
    "note": "收到 RST: 包能到对端主机, 但那个端口没人监听",
}

#: `kctl server node export --name rnhy2-1 --format hysteria` 的**真实形状**（脱敏）。
#: 这是「生成转发客户端配置」的隧道那一半：PCC 不拼它，原样拿内核给的。
NODE_EXPORT_YAML_MASKED = """# Hysteria 2 原生客户端配置 — 节点 rnhy2-1（kctl server node export 生成）
# 用法: 存成 client.yaml, 然后 `hysteria client -c client.yaml`
# 注意: auth 已脱敏（只显示前缀），要能直接跑请重新用 --reveal 导出
server: 198.51.100.10:59860-59875
auth: "GuTXue…"
tls:
  sni: node-a.example.com
  insecure: false
  ech: AET+DQBAMwAgACAkqTo7Fpj4IXF37fEkuQjS1Z
obfs:
  type: salamander
  salamander:
    password: "dea5df…"
transport:
  udp:
    hopInterval: 30s
socks5:
  listen: 127.0.0.1:1080
http:
  listen: 127.0.0.1:8080
"""

RELAY_TUNNEL_AUTH = "RealTunnelAuth998877"
RELAY_OBFS_SECRET = "RealObfsSecret665544"

NODE_EXPORT_HYSTERIA = {
    "name": "rnhy2-1", "file": "/etc/hysteria/rnhy2-1.yaml",
    "host": "198.51.100.10", "port": 59860, "port_spec": "59860-59875",
    "hop": {"enabled": True, "range": "59860-59875", "first_port": 59860,
            "last_port": 59875, "range_length": 16},
    "auth": {"auth_type": "password", "password_set": True,
             "password_masked": "GuTXue…", "reveal": False},
    "obfs": {"type": "salamander", "enabled": True, "password_set": True,
             "password_masked": "dea5df…"},
    "tls": {"sni": "node-a.example.com", "insecure": False, "cert_trusted": True,
            "cert_mode": "public-ca",
            "ech": {"enabled": True, "public_name": "www.microsoft.com",
                    "config_list": "AET+DQBAMwAgACAkqTo7Fpj4IXF37fEkuQjS1Z",
                    "gate": {"active": True, "clients": {}}}},
    "formats": {"hysteria": {
        "supported": True, "label": "hysteria 原生", "config": NODE_EXPORT_YAML_MASKED,
        "share_url": "hysteria2://GuTXue…@198.51.100.10:59860/",
        "lang": "yaml", "download_name": "rnhy2-1.hysteria.client.yaml",
        "ech": {"supported": True, "embedded": True, "field": "tls.ech"},
        "credentials_masked": True, "reason": ""}},
    "share_url": "hysteria2://GuTXue…@198.51.100.10:59860/",
    "masked": True, "warnings": [], "notes": [],
}

#: 同一份带 `--reveal`：配置里是**完整凭据**（管理员 + 审计才允许要这个）
NODE_EXPORT_HYSTERIA_REVEAL = json.loads(json.dumps(NODE_EXPORT_HYSTERIA))
NODE_EXPORT_HYSTERIA_REVEAL["formats"]["hysteria"]["config"] = (
    NODE_EXPORT_YAML_MASKED
    .replace('"GuTXue…"', f'"{RELAY_TUNNEL_AUTH}"')
    .replace('"dea5df…"', f'"{RELAY_OBFS_SECRET}"'))
NODE_EXPORT_HYSTERIA_REVEAL["auth"] = {
    **NODE_EXPORT_HYSTERIA_REVEAL["auth"], "reveal": True}
NODE_EXPORT_HYSTERIA_REVEAL["masked"] = False
NODE_EXPORT_HYSTERIA_REVEAL["formats"]["hysteria"]["credentials_masked"] = False

#: `kctl server ports free --count 1 --min 10000 --max 65000 --proto both`
PORTS_FREE_OK = {"range": "20000-20000", "start": 20000, "end": 20000, "count": 1,
                 "scanned_ms": 12, "skipped": [], "methods": ["ss"], "proto": "both"}

CAPS = {
    "schema": 1, "role": "server",
    "entrypoints": {"menu": "hy2-panel-b.sh"},
    "commands": {
        "server.nodes": {"supported": True},
        "server.relay.list": {"supported": True},
        "server.relay.probe": {"supported": True},
        "server.relay.mapping.list": {"supported": True},
        "server.relay.mapping.add": {"supported": True, "root_required": True,
                                     "idempotent": True},
        "server.relay.mapping.remove": {"supported": True, "root_required": True},
        "server.relay.apply": {"supported": True, "root_required": True,
                               "restarts_service": True},
        "server.shunt.show": {"supported": True},
        "server.firewall": {"supported": True},
    },
}

#: 老 kctl：没有中继写命令（PCC 必须置灰 + 给原因，而不是让人点了吃 409）
CAPS_OLD = {
    **CAPS,
    "commands": {k: v for k, v in CAPS["commands"].items()
                 if not k.startswith("server.relay.mapping.")
                 and k != "server.relay.apply"},
}

#: 生成转发客户端配置要用到的两条**只读**命令：导出节点配置 + 让内核挑空闲端口
CAPS_CLIENT_CONFIG = {
    **CAPS,
    "commands": {
        **CAPS["commands"],
        "server.node.export": {"supported": True, "readonly": True},
        "server.ports.free": {"supported": True, "readonly": True,
                             "defaults": {"min": 10000, "max": 65000, "proto": "both"}},
    },
}

#: 有中继写能力、但**没有** `server node export`（生成配置必须 409 并给原因）
CAPS_NO_EXPORT = {
    **CAPS,
    "commands": {k: v for k, v in CAPS["commands"].items()
                 if k != "server.node.export"},
}

_FAKE_KCTL = r"""#!/bin/bash
rec="${PCC_TEST_RELAY_REC:-}"
if [[ -n "$rec" ]]; then printf '%s\n' "$*" >> "$rec"; fi
d="${PCC_TEST_RELAY_DATA:-}"
args=""
for a in "$@"; do
  case "$a" in --json) ;; *) args="${args:+$args }$a" ;; esac
done
key="${args# }"
mode="$(cat "$d/mode" 2>/dev/null || echo ok)"
case "$key" in
  capabilities) cat "$d/caps.json" ;;
  "server nodes") cat "$d/nodes.json" ;;
  "server node export --name rnhy2-1 --format hysteria")
    cat "$d/node_export_hysteria.json" ;;
  "server node export --name rnhy2-1 --format hysteria --reveal")
    cat "$d/node_export_hysteria_reveal.json" ;;
  "server node export "*)
    printf '%s\n' '{"ok":false,"code":"INVALID_ARGUMENT","message":"unknown export","data":null,"meta":{"schema":1,"project":"hysteria2"}}'
    exit 2 ;;
  "server ports free --count 1 --min 10000 --max 65000 --proto both")
    cat "$d/ports_free.json" ;;
  "server relay list") cat "$d/relay.json" ;;
  "server relay server show") cat "$d/relay_server_show.json" ;;
  "server relay mapping list") cat "$d/mapping_list.json" ;;
  "server relay probe --host 127.0.0.1 --port 22 --proto tcp")
    cat "$d/probe_ok.json" ;;
  "server relay probe --host 127.0.0.1 --port 18090 --proto udp")
    cat "$d/probe_sent.json" ;;
  "server relay probe --host 127.0.0.1 --port 12345 --proto tcp")
    cat "$d/probe_unreach.json"; exit 1 ;;
  "server relay mapping add --local 127.0.0.1:18082 --remote 127.0.0.1:22 --proto tcp")
    cat "$d/add_dup.json" ;;
  "server relay mapping add --local 127.0.0.1:18081 --remote 127.0.0.1:22 --proto tcp")
    cat "$d/add_conflict.json"; exit 5 ;;
  "server relay mapping add "*)
    cat "$d/add_ok.json" ;;
  "server relay mapping remove --index 9")
    cat "$d/remove_notfound.json"; exit 4 ;;
  "server relay mapping remove "*)
    cat "$d/remove_ok.json" ;;
  "server relay mapping remove --index 9")
    cat "$d/remove_notfound.json"; exit 4 ;;
  "server relay apply")
    cat "$d/apply_${mode}.json"; case "$mode" in
      ok|stopped) exit 0 ;;
      validation) exit 2 ;;
      rolledback|rollbackfailed|firstfailed) exit 1 ;;
      *) exit 1 ;; esac ;;
  "server shunt show --name rnhy2-1") printf '%s\n' '{"ok":true,"code":"OK","data":{"name":"rnhy2-1","mode":"direct","acl":{"present":false,"count":0,"rules":[]},"outbounds":{"items":[],"count":0},"note":""},"meta":{"schema":1,"project":"hysteria2"}}' ;;
  "server firewall") printf '%s\n' '{"ok":true,"code":"OK","data":{"backend":"ufw","backends_active":["ufw"],"nodes":[]},"meta":{"schema":1,"project":"hysteria2"}}' ;;
  *)
    printf '%s\n' '{"ok":false,"code":"INVALID_ARGUMENT","message":"unknown","data":null,"meta":{"schema":1,"project":"hysteria2"}}'
    exit 2 ;;
esac
"""


def _doc(data: dict, ok: bool = True, code: str = "OK", message: str = "ok") -> dict:
    return {"ok": ok, "code": code, "message": message, "data": data,
            "meta": {"schema": 1, "project": "hysteria2"}}


def _read(*parts: str) -> str:
    with open(os.path.join(*parts), encoding="utf-8") as fh:
        return fh.read()


class _Base(unittest.TestCase):
    #: ok / stopped / validation / rolledback / rollbackfailed / firstfailed
    mode = "ok"
    caps = CAPS
    #: `server relay list` 的 payload（冲突测试要换一份"回退值"）
    relay_fixture = RELAY_LIST
    #: `server relay server show` 的 payload；None = 这台机器的 kctl 没这个能力
    server_show_fixture = None

    def setUp(self):
        from pcc import kernelcli
        from pcc.config import CONFIG
        self.tmp = tempfile.mkdtemp(prefix="pcc-relay-")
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
            "relay.json": _doc(self.relay_fixture),
            "mapping_list.json": _doc(MAPPING_LIST),
            "add_ok.json": _doc(ADD_OK),
            "add_dup.json": _doc(ADD_DUP),
            "add_conflict.json": _doc(ADD_CONFLICT, ok=False, code="CONFLICT",
                                      message=ADD_CONFLICT["message"]),
            "remove_ok.json": _doc(REMOVE_OK),
            "remove_notfound.json": _doc(
                {"ok": False, "code": "NOT_FOUND", "state": "not_found",
                 "message": "没有找到 序号 #9 对应的中继映射（relay.conf 里共 1 条）"},
                ok=False, code="NOT_FOUND",
                message="没有找到 序号 #9 对应的中继映射（relay.conf 里共 1 条）"),
            "apply_ok.json": _doc(APPLY_OK),
            "apply_stopped.json": _doc(APPLY_STOPPED),
            "apply_validation.json": _doc(APPLY_VALIDATION, ok=False, code="VALIDATION_FAILED",
                                          message=APPLY_VALIDATION["message"]),
            "apply_rolledback.json": _doc(APPLY_ROLLED_BACK, ok=False, code="ROLLED_BACK",
                                          message=APPLY_ROLLED_BACK["message"]),
            "apply_rollbackfailed.json": _doc(APPLY_ROLLBACK_FAILED, ok=False,
                                              code="ROLLBACK_FAILED",
                                              message=APPLY_ROLLBACK_FAILED["message"]),
            "apply_firstfailed.json": _doc(APPLY_FIRST_FAILED, ok=False, code="APPLY_FAILED",
                                           message=APPLY_FIRST_FAILED["message"]),
            "probe_ok.json": _doc(PROBE_OK),
            "probe_sent.json": _doc(PROBE_SENT_ONLY, message="UDP 探测包已发出 127.0.0.1:18090 (仅证明去程)"),
            "probe_unreach.json": _doc(PROBE_UNREACHABLE, ok=False, code="UNREACHABLE",
                                       message="TCP 127.0.0.1:12345 被拒绝 (端口没监听)"),
            "node_export_hysteria.json": _doc(NODE_EXPORT_HYSTERIA),
            "node_export_hysteria_reveal.json": _doc(NODE_EXPORT_HYSTERIA_REVEAL),
            "ports_free.json": _doc(PORTS_FREE_OK),
        }
        if self.server_show_fixture is not None:
            files["relay_server_show.json"] = _doc(self.server_show_fixture)
        for name, doc in files.items():
            with open(os.path.join(data, name), "w", encoding="utf-8") as fh:
                json.dump(doc, fh, ensure_ascii=False)
        os.environ[ENV_DATA] = data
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

    def calls(self) -> list[str]:
        if not os.path.exists(self.rec):
            return []
        with open(self.rec, encoding="utf-8") as fh:
            return [ln.rstrip("\n") for ln in fh if ln.strip()]

    def writes(self) -> list[str]:
        """只看中继**写**调用（`--json` 是 kernelcli 统一加的，去掉便于逐字断言）。"""
        out = []
        for c in self.calls():
            if not (c.startswith("server relay mapping") or c.startswith("server relay apply")):
                continue
            out.append(c.replace(" --json", "").strip())
        return out

    def call(self, body, path="/api/client/hysteria2/relay/mapping", method="POST",
             role="admin", record_audit=False):
        from pcc import api_hy2
        from pcc.util import ApiError
        from pcc.web import App, Request, Router

        who = role

        class _Auth:
            def authenticate_user(self, req):
                req.ctx["user"] = {"id": 1, "username": "t", "role": who}
                return req.ctx["user"]

            def check_csrf(self, req):
                return None

            def require_admin(self, req):
                if who != "admin":
                    raise ApiError(403, "forbidden", "需要管理员")
                return None

        class _DB:
            def audit(self, user, action, target="", ip="", detail=None):
                self.rows.append({"user": user, "action": action, "target": target,
                                  "ip": ip, "detail": detail or {}})

            def __init__(self):
                self.rows = []

        db = _DB() if record_audit else None
        if record_audit:
            self.audits = db.rows
        auth = _Auth()
        ctx = type("Ctx", (), {"db": db, "hub": None, "reg": None,
                               "cfg": None, "probes": {}, "auth": auth})()
        router = Router()
        api_hy2.register(router, ctx)
        app = App(router, None)
        app.auth = auth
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


# ============================================================== 1) 写命令的 argv 契约
class MappingWriteContractTest(_Base):
    """加/删映射的唯一路径是 kctl（argv 逐字），且**不重启**。"""

    def test_add_mapping_forwards_args_and_does_not_restart(self):
        status, body = self.call({"local": "18080", "remote": "127.0.0.1:22",
                                  "proto": "tcp"})
        self.assertEqual(status, 200)
        self.assertTrue(body["added"])
        self.assertFalse(body["applied"], "加映射不该重启中继客户端")
        self.assertIn("应用", body["apply_hint"])
        self.assertEqual(self.writes(),
                         ["server relay mapping add --local 127.0.0.1:18080 "
                          "--remote 127.0.0.1:22 --proto tcp"])

    def test_add_accepts_host_port_local_and_udp(self):
        status, _ = self.call({"local": "0.0.0.0:18080", "remote": "10.0.0.6:53",
                               "proto": "udp"})
        self.assertEqual(status, 200)
        self.assertEqual(self.writes(),
                         ["server relay mapping add --local 0.0.0.0:18080 "
                          "--remote 10.0.0.6:53 --proto udp"])

    def test_remove_by_index(self):
        status, body = self.call({"index": 1}, method="DELETE")
        self.assertEqual(status, 200)
        self.assertTrue(body["removed"])
        self.assertEqual(self.writes(), ["server relay mapping remove --index 1"])

    def test_remove_by_local_port(self):
        status, _ = self.call({"local": "18080"}, method="DELETE")
        self.assertEqual(status, 200)
        self.assertEqual(self.writes(), ["server relay mapping remove --local 18080"])

    def test_apply_is_the_only_call_that_restarts(self):
        status, body = self.call({}, path="/api/client/hysteria2/relay/apply")
        self.assertEqual(status, 200)
        self.assertEqual(body["state"], "applied")
        self.assertTrue(body["restarted"])
        self.assertEqual(body["final_state"], "active")
        self.assertEqual(self.writes(), ["server relay apply"])

    def test_apply_reports_generated_summary(self):
        status, body = self.call({}, path="/api/client/hysteria2/relay/apply")
        self.assertEqual(status, 200)
        gen = body["generated"]
        self.assertTrue(gen["written"])
        self.assertEqual(gen["tcp"], 1)
        self.assertTrue(gen["obfs"])          # obfs/ECH/跳跃 都被抄进客户端配置
        self.assertTrue(gen["ech"])
        self.assertEqual(gen["hop"], "59860-59875")
        self.assertEqual(gen["sha256"], "2d64eb607c3be62d")


# ============================================================== 2) 幂等 / 冲突 / 参数
class MappingStatesTest(_Base):
    """幂等 → 200；冲突 → 409 + conflict_with；参数错 → 400 且零写调用。"""

    def test_duplicate_mapping_is_idempotent_not_an_error(self):
        status, body = self.call({"local": "18082", "remote": "127.0.0.1:22"})
        self.assertEqual(status, 200)
        self.assertFalse(body["added"])
        self.assertTrue(body["dup"])
        self.assertIn("幂等", body["message"])

    def test_local_conflict_returns_409_with_the_existing_mapping(self):
        status, body = self.call({"local": "18081", "remote": "127.0.0.1:22"})
        self.assertEqual(status, 409)
        detail = body["detail"]
        self.assertEqual(detail["conflict_with"]["index"], 1)
        self.assertEqual(detail["conflict_with"]["remote"], "127.0.0.1:22")
        self.assertIn("18081", body["message"])

    def test_bad_local_port_is_400_and_calls_nothing(self):
        for local in ("0", "70000", "abc", "1.2.3.4"):
            status, body = self.call({"local": local, "remote": "127.0.0.1:80"})
            self.assertEqual(status, 400, local)
            self.assertIn("errors", body["detail"])
        self.assertEqual(self.calls(), [], "参数校验失败时一次 kctl 都不该调")

    def test_bad_remote_is_400_and_calls_nothing(self):
        for remote in ("", "127.0.0.1", "host:", "host:70000"):
            status, _ = self.call({"local": "18080", "remote": remote})
            self.assertEqual(status, 400, remote)
        self.assertEqual(self.calls(), [])

    def test_bad_proto_is_400_and_calls_nothing(self):
        status, body = self.call({"local": "18080", "remote": "127.0.0.1:80",
                                  "proto": "sctp"})
        self.assertEqual(status, 400)
        self.assertIn("tcp", body["message"])
        self.assertEqual(self.calls(), [])

    def test_remove_needs_exactly_one_of_index_or_local(self):
        status, _ = self.call({}, method="DELETE")
        self.assertEqual(status, 400)
        status, _ = self.call({"index": 1, "local": "18080"}, method="DELETE")
        self.assertEqual(status, 400)
        status, _ = self.call({"index": 0}, method="DELETE")
        self.assertEqual(status, 400)
        self.assertEqual(self.calls(), [])

    def test_remove_unknown_index_is_404(self):
        status, body = self.call({"index": 9}, method="DELETE")
        self.assertEqual(status, 404)
        self.assertIn("#9", body["message"])


# ============================================================== 3) apply 三态
class ApplyThreeStatesTest(_Base):
    """已生效 / 已回滚（带 kernel_error + 手工命令）/ 回滚失败 / 第一次就失败。"""

    def test_applied(self):
        status, body = self.call({}, path="/api/client/hysteria2/relay/apply")
        self.assertEqual(status, 200)
        self.assertEqual(body["code"], "OK")
        self.assertEqual(body["state"], "applied")
        self.assertEqual(body["state_label"], "已生效")
        self.assertEqual(body["service"]["active"], "active")

    def test_stopped_when_no_mappings(self):
        self.set_mode("stopped")
        status, body = self.call({}, path="/api/client/hysteria2/relay/apply")
        self.assertEqual(status, 200)
        self.assertEqual(body["state"], "stopped")
        self.assertTrue(body["stopped"])
        self.assertFalse(body["restarted"])
        self.assertEqual(body["final_state"], "inactive")

    def test_validation_failed_is_400(self):
        self.set_mode("validation")
        status, body = self.call({}, path="/api/client/hysteria2/relay/apply")
        self.assertEqual(status, 400)
        self.assertIn("relay.conf", body["message"])

    def test_rolled_back_is_409_with_kernel_error_and_manual_command(self):
        self.set_mode("rolledback")
        status, body = self.call({}, path="/api/client/hysteria2/relay/apply")
        self.assertEqual(status, 409)
        detail = body["detail"]
        self.assertEqual(detail["state"], "ROLLED_BACK")
        self.assertEqual(detail["state_label"], "已回滚")
        self.assertTrue(detail["rolled_back"])
        self.assertEqual(detail["final_state"], "active")     # 回滚后确实起来了
        self.assertIn("address already in use", detail["kernel_error"])
        self.assertIn("cp ", detail["manual_command"])
        self.assertIn("systemctl restart", detail["manual_command"])
        self.assertTrue(detail["backup"])
        self.assertTrue(detail["failed_config_backup"])
        self.assertIn("FATAL", body["message"])

    def test_rollback_failed_is_500(self):
        self.set_mode("rollbackfailed")
        status, body = self.call({}, path="/api/client/hysteria2/relay/apply")
        self.assertEqual(status, 500)
        detail = body["detail"]
        self.assertEqual(detail["state"], "ROLLBACK_FAILED")
        self.assertEqual(detail["state_label"], "回滚失败")
        self.assertTrue(detail["rolled_back"])
        self.assertEqual(detail["final_state"], "failed")
        self.assertIn("systemctl restart", detail["manual_command"])

    def test_first_apply_failure_is_500_without_rollback(self):
        self.set_mode("firstfailed")
        status, body = self.call({}, path="/api/client/hysteria2/relay/apply")
        self.assertEqual(status, 500)
        detail = body["detail"]
        self.assertEqual(detail["state"], "APPLY_FAILED")
        self.assertFalse(detail["rolled_back"])
        self.assertIn("FATAL", detail["kernel_error"])

    def test_apply_rejects_mapping_args(self):
        status, body = self.call({"local": "18080"},
                                 path="/api/client/hysteria2/relay/apply")
        self.assertEqual(status, 400)
        self.assertIn("映射请先在", body["message"])
        self.assertEqual(self.calls(), [])


# ============================================================== 4) probe 三态
class ProbeStatesTest(_Base):
    """TCP 真连上 = ok；UDP 只证明去程 = sent_only；不通 = unreachable（也是 200）。"""

    def test_tcp_reachable(self):
        status, body = self.call({"host": "127.0.0.1", "port": 22, "proto": "tcp"},
                                 path="/api/client/hysteria2/relay/probe")
        self.assertEqual(status, 200)
        self.assertEqual(body["state"], "ok")
        self.assertEqual(body["state_label"], "通")
        self.assertTrue(body["reachable"])
        self.assertEqual(body["evidence"], "tcp_connect_ok")

    def test_udp_sent_only_is_not_reported_as_reachable(self):
        status, body = self.call({"host": "127.0.0.1", "port": 18090, "proto": "udp"},
                                 path="/api/client/hysteria2/relay/probe")
        self.assertEqual(status, 200)
        self.assertEqual(body["state"], "sent_only")
        self.assertEqual(body["state_label"], "仅去程已发出")
        self.assertIsNone(body["reachable"])
        self.assertIn("不能当成通", body["state_what"])

    def test_unreachable_is_a_normal_result(self):
        status, body = self.call({"host": "127.0.0.1", "port": 12345, "proto": "tcp"},
                                 path="/api/client/hysteria2/relay/probe")
        self.assertEqual(status, 200, "探测跑完了、结论是不通 —— 不是接口错误")
        self.assertEqual(body["state"], "unreachable")
        self.assertEqual(body["state_label"], "不通")
        self.assertFalse(body["reachable"])
        self.assertEqual(body["evidence"], "tcp_refused")
        # 探测命令本身没失败，所以 argv 里只有这一条
        self.assertEqual(self.writes(), [])

    def test_probe_accepts_remote_string(self):
        status, body = self.call({"remote": "127.0.0.1:22", "proto": "tcp"},
                                 path="/api/client/hysteria2/relay/probe")
        self.assertEqual(status, 200)
        self.assertEqual(body["state"], "ok")

    def test_probe_bad_args_are_400_and_call_nothing(self):
        status, _ = self.call({"host": "127.0.0.1"}, path="/api/client/hysteria2/relay/probe")
        self.assertEqual(status, 400)
        status, _ = self.call({"host": "127.0.0.1", "port": 22, "proto": "sctp"},
                              path="/api/client/hysteria2/relay/probe")
        self.assertEqual(status, 400)
        self.assertEqual(self.calls(), [])


# ============================================================== 5) 向导状态机
class WizardStateMachineTest(unittest.TestCase):
    """三步向导的状态机（纯函数）：每步 done/warn/todo/blocked + current_step + can_apply。"""

    @staticmethod
    def _relay(mappings, addr="127.0.0.1:59860", auth=True, active="inactive",
               source="relay-server.conf"):
        return {
            "server": {"addr": addr, "auth_set": auth, "sni": "x.example.org",
                       "source": source},
            "mappings": [{"index": i + 1, "enabled": e} for i, e in enumerate(mappings)],
            "files": {"unit": {"active": active}},
        }

    def test_fresh_machine_starts_at_step_1(self):
        from pcc import hy2
        w = hy2.relay_wizard(self._relay([], addr="", auth=False, source=""),
                             {"available": True})
        self.assertEqual([s["status"] for s in w["steps"]],
                         ["blocked", "todo", "todo"])
        self.assertEqual(w["current_step"], 1)
        self.assertFalse(w["can_apply"])
        self.assertIn("relay-server.conf", w["steps"][0]["blocked_reason"])

    def test_mapping_not_applied_puts_you_on_step_3(self):
        from pcc import hy2
        w = hy2.relay_wizard(self._relay([False]), {"available": True})
        self.assertEqual([s["status"] for s in w["steps"]],
                         ["done", "done", "todo"])
        self.assertEqual(w["current_step"], 3)
        self.assertTrue(w["can_apply"])
        self.assertEqual(w["apply_blocked_reason"], "")

    def test_applied_and_active_means_completed(self):
        from pcc import hy2
        w = hy2.relay_wizard(self._relay([True], active="active"), {"available": True})
        self.assertEqual([s["status"] for s in w["steps"]], ["done", "done", "done"])
        self.assertEqual(w["current_step"], 4)
        self.assertTrue(w["completed"])

    def test_applied_but_service_down_is_a_warning(self):
        from pcc import hy2
        w = hy2.relay_wizard(self._relay([True], active="inactive"), {"available": True})
        self.assertEqual(w["steps"][2]["status"], "warn")
        self.assertEqual(w["current_step"], 3)

    def test_missing_server_blocks_apply_even_with_mappings(self):
        from pcc import hy2
        w = hy2.relay_wizard(self._relay([False], addr="", auth=False), {"available": True})
        self.assertFalse(w["can_apply"])
        self.assertIn("第 1 步", w["apply_blocked_reason"])

    def test_no_write_capability_marks_steps_blocked_with_reason(self):
        from pcc import hy2
        ops = {"available": False, "reason": "这台机器的 kctl.sh 太旧"}
        w = hy2.relay_wizard(self._relay([]), ops)
        self.assertFalse(w["writable"])
        self.assertFalse(w["can_apply"])
        self.assertIn("kctl.sh", w["apply_blocked_reason"])

    def test_topology_text_says_target_is_server_side(self):
        from pcc import hy2
        w = hy2.relay_wizard(self._relay([]), {"available": True})
        self.assertIn("你的电脑", w["topology"]["text"])
        self.assertIn("服务端视角", w["topology"]["note"])


# ============================================================== 6) overview 接线
class OverviewRelayTest(_Base):
    """overview 里要带 ops / wizard / 映射的 enabled，以及节点的 obfs+ECH 摘要。"""

    def test_relay_ops_and_wizard_are_in_overview(self):
        from pcc import hy2
        view = hy2.collect(role="server")
        relay = view["relay"]
        self.assertTrue(relay["ops"]["available"])
        self.assertTrue(relay["ops"]["ops"]["mapping_add"])
        self.assertTrue(relay["ops"]["ops"]["apply"])
        self.assertEqual(relay["wizard"]["steps"][0]["status"], "done")
        self.assertEqual(relay["wizard"]["current_step"], 3)
        self.assertEqual([p["id"] for p in relay["protos"]], ["tcp", "udp"])
        self.assertIn("ROLLED_BACK", relay["apply_states"])
        self.assertIn("sent_only", relay["probe_states"])

    def test_mapping_enabled_flags_are_normalized(self):
        from pcc import hy2
        relay = hy2.collect(role="server")["relay"]
        m = relay["mappings"][0]
        self.assertEqual(m["local"], "127.0.0.1:18080")
        self.assertFalse(m["enabled"])
        self.assertEqual(relay["pending_count"], 1)
        self.assertTrue(relay["pending_apply"])
        # raw 行不许透出（与既有安全口径一致）
        self.assertNotIn("raw", json.dumps(relay, ensure_ascii=False))

    def test_node_import_summary_has_no_secrets(self):
        from pcc import hy2
        node = hy2.collect(role="server")["nodes"][0]
        self.assertEqual(node["obfs"]["type"], "salamander")
        self.assertTrue(node["obfs"]["password_set"])
        self.assertIsInstance(node["obfs"], dict)
        self.assertTrue(node["auth_summary"]["password_set"])
        # 只报"有没有"，不报密码本身
        self.assertNotIn("password\":", json.dumps(node["auth_summary"], ensure_ascii=False))
        # 既有的"不许出现 auth 口令块"口径继续成立
        self.assertNotIn('"auth":', json.dumps(node, ensure_ascii=False))


class OverviewOldKctlTest(_Base):
    """老 kctl（没有中继写命令）：读还能读，写必须灰掉 + 说清升级什么。"""

    caps = CAPS_OLD

    def test_read_still_works_but_writes_are_unavailable(self):
        from pcc import hy2
        view = hy2.collect(role="server")
        relay = view["relay"]
        self.assertTrue(relay["available"])
        self.assertFalse(relay["ops"]["available"])
        self.assertIn("kctl.sh", relay["ops"]["reason"])
        self.assertTrue(any("server.relay.mapping.add" in x for x in relay["ops"]["reason"].split())
                        or "中继写命令" in relay["ops"]["reason"])
        self.assertFalse(relay["wizard"]["writable"])
        self.assertFalse(relay["wizard"]["can_apply"])

    def test_write_endpoint_returns_409_with_reason(self):
        status, body = self.call({"local": "18080", "remote": "127.0.0.1:22"})
        self.assertEqual(status, 409)
        self.assertIn("kctl", body["message"])
        self.assertEqual(self.writes(), [], "能力缺失时不许真的去写")


class ClientRoleTest(_Base):
    """client 角色：中继是**客户端方向**的能力，用 cores.client.edit（可以写）。"""

    def setUp(self):
        super().setUp()
        from pcc import kernelcli
        from pcc.config import CONFIG
        CONFIG.role = "client"
        kernelcli.invalidate()

    def test_client_role_uses_its_own_capability(self):
        from pcc import hy2
        self.assertEqual(hy2.relay_write_capability(), "cores.client.edit")
        status, body = self.call({"local": "18080", "remote": "127.0.0.1:22"})
        self.assertEqual(status, 200)
        self.assertEqual(self.writes(),
                         ["server relay mapping add --local 127.0.0.1:18080 "
                          "--remote 127.0.0.1:22 --proto tcp"])

    def test_client_role_can_read_and_probe(self):
        status, body = self.call(None, method="GET")
        self.assertEqual(status, 200)
        self.assertTrue(body["available"])
        status, body = self.call({"host": "127.0.0.1", "port": 22},
                                 path="/api/client/hysteria2/relay/probe")
        self.assertEqual(status, 200)
        self.assertEqual(body["state"], "ok")


class ServerRoleCapabilityTest(_Base):
    """server 角色用的是 nodes.manage（与节点/分流写同一个钥匙）。"""

    def test_server_role_capability_is_nodes_manage(self):
        from pcc import hy2
        self.assertEqual(hy2.relay_write_capability(), "nodes.manage")


# ============================================================== 7) 前端接线
class RelayWizardFrontendTest(unittest.TestCase):
    """三步向导的前端：拓扑图 / Help 来源 / 五个端点 / 能力缺失置灰 / 三态渲染。"""

    def setUp(self):
        self.src = _read(WEB, "components", "Hy2RelayWizard.tsx")

    def test_topology_and_the_server_side_hint_are_on_screen(self):
        self.assertIn("你的电脑", self.src)
        self.assertIn("HY2 隧道", self.src)
        self.assertIn("目标地址以", self.src)
        self.assertIn("服务端视角", self.src)

    def test_help_blocks_cite_the_kernel_doc(self):
        self.assertIn("<Help", self.src)
        # 来源是"FEATURES.zh.md + 章节号"，章节号由 RELAY_HELP 的 section 决定
        self.assertIn("FEATURES.zh.md", self.src)
        self.assertIn("source={`FEATURES.zh.md ${h.section}`}", self.src)
        self.assertIn("section: '§3.14'", self.src)
        self.assertIn("section: '§3.15'", self.src)
        # 字段级 Help 至少覆盖：本地端口、远端地址、协议、应用
        for key in ("localhost", "remote", "proto", "apply"):
            self.assertIn(f"relayHelp('{key}')", self.src)

    def test_all_five_endpoints_are_wired(self):
        self.assertIn("'/api/client/hysteria2/relay/mapping'", self.src)
        self.assertIn("'/api/client/hysteria2/relay/apply'", self.src)
        self.assertIn("'/api/client/hysteria2/relay/probe'", self.src)
        self.assertIn("api.del", self.src)
        self.assertIn("api.post", self.src)

    def test_apply_three_states_are_rendered(self):
        self.assertIn("state_label", self.src)
        self.assertIn("kernel_error", self.src)
        self.assertIn("rolled_back", self.src)
        self.assertIn("manual_command", self.src)
        self.assertIn("final_state", self.src)
        self.assertIn("generated", self.src)

    def test_ui_is_gated_by_backend_ops(self):
        self.assertIn("writable", self.src)
        self.assertIn("ops?.available", self.src)
        self.assertIn("apply_blocked_reason", self.src)
        self.assertIn("wizard", self.src)
        self.assertIn("steps", self.src)

    def test_udp_probe_is_labeled_honestly(self):
        self.assertIn("仅去程", self.src)
        self.assertIn("sent_only", self.src)
        self.assertIn("UDP", self.src)

    def test_mapping_table_has_add_and_delete(self):
        self.assertIn("添加一行", self.src)
        self.assertIn("删除", self.src)
        self.assertIn("自动挑一个空闲", self.src)
        self.assertIn("探测可达性", self.src)

    def test_relay_tab_mounts_the_wizard(self):
        workspace = _read(WEB, "components", "Hy2Workspace.tsx")
        self.assertIn("Hy2RelayWizard", workspace)
        self.assertIn("<Hy2RelayWizard", workspace)



# ================================================== 6) 中继服务端：只认 relay server show
#: 真机 rn 的 `relay list`：relay-server.conf 不存在时 server 块回退到本机 default 节点
#: （实测 auth_set=true、sni=news.ycombinator.com —— 全是"模板值"，不是用户配的）
RELAY_LIST_FALLBACK = json.loads(json.dumps(RELAY_LIST))
RELAY_LIST_FALLBACK["server"] = {
    "file": "/root/catmi/hy2/relay-server.conf", "present": False,
    "source": "local_default", "addr": "", "auth_set": True,
    "sni": "news.ycombinator.com",
}

#: 同一次采集的 `relay server show`：文件不存在、地址与认证都没设置（这才是真相）
SERVER_SHOW_ABSENT = {
    "ok": True, "conf_file": "/root/catmi/hy2/relay-server.conf", "present": False,
    "addr": "", "sni": "", "auth_set": False, "node": "",
    "fallback": {"used": True, "source": "/etc/hysteria/config.yaml"},
    "association": {}, "client_config": {"file": "/root/catmi/hy2/client-relay.yaml",
                                         "present": False},
    "service": {"unit": "hysteria-relayclient.service", "active": "inactive",
                "enabled": "disabled"},
    "ready": False, "note": "",
}

#: `relay server show` 说文件在，但 `relay list` 说不在/来源不同 —— 以 show 为准
SERVER_SHOW_PRESENT = {
    **SERVER_SHOW_ABSENT, "present": True, "addr": "127.0.0.1:59860",
    "sni": "node-a.example.org", "auth_set": True, "node": "rnhy2-1",
    "fallback": {"used": False, "source": ""}, "ready": True,
}

CAPS_SERVER_SHOW = {
    **CAPS,
    "commands": {
        **CAPS["commands"],
        "server.relay.server.show": {"supported": True, "readonly": True},
        "server.relay.server.set": {"supported": True, "root_required": True},
    },
}


class RelayListVsServerShowTest(_Base):
    """M4：`relay list` 的回退值不算真相，第 1 步一律以 `relay server show` 为准。"""

    caps = CAPS_SERVER_SHOW
    relay_fixture = RELAY_LIST_FALLBACK
    server_show_fixture = SERVER_SHOW_ABSENT

    def test_server_show_wins_and_conflict_is_noted(self):
        from pcc import hy2
        relay = hy2.collect(role="server")["relay"]
        self.assertEqual(relay["server_source"], "relay_server_show")
        self.assertFalse(relay["server"]["present"])
        self.assertEqual(relay["server"]["addr"], "")
        self.assertFalse(relay["server"]["auth_set"])
        # relay list 的回退值只留作对照
        self.assertTrue(relay["server_from_list"]["auth_set"])
        self.assertTrue(relay["server_conflict"], "两份来源不一致必须如实列出")
        self.assertTrue(any("以 show 为准" in x for x in relay["server_conflict"]))
        # 内核调用的顺序/次数：list 负责映射，show 负责服务端
        self.assertTrue(any(c.startswith("server relay server show") for c in self.calls()),
                        self.calls())

    def test_step1_is_blocked_not_a_fake_warning(self):
        from pcc import hy2
        w = hy2.collect(role="server")["relay"]["wizard"]
        step1 = w["steps"][0]
        self.assertEqual(step1["status"], "blocked")
        self.assertNotIn("有认证但地址没设置", step1["detail"])
        self.assertIn("relay-server.conf", step1["detail"])
        self.assertIn("表单", step1["blocked_reason"])
        self.assertFalse(w["can_apply"])
        self.assertIn("relay-server.conf", w["apply_blocked_reason"])

    def test_wizard_notes_explain_the_conflict(self):
        from pcc import hy2
        w = hy2.collect(role="server")["relay"]["wizard"]
        self.assertTrue(any("以 show 为准" in n for n in w["notes"]), w["notes"])


class RelayWizardServerTruthTest(unittest.TestCase):
    """纯函数：show 说 present=true 才算配过；present=false 一律 blocked。"""

    def test_present_true_with_addr_and_auth_is_done(self):
        from pcc import hy2
        w = hy2.relay_wizard({"server": {"present": True, "addr": "1.2.3.4:443",
                                         "auth_set": True, "sni": "x.example.org",
                                         "server_source": "relay_server_show"},
                              "mappings": [{"index": 1, "enabled": True}]},
                             {"available": True})
        self.assertEqual(w["steps"][0]["status"], "done")
        self.assertTrue(w["can_apply"])

    def test_present_false_blocks_even_with_fallback_values(self):
        from pcc import hy2
        w = hy2.relay_wizard({"server": {"present": False, "addr": "1.2.3.4:443",
                                         "auth_set": True, "source": "local_default"},
                              "mappings": [{"index": 1, "enabled": True}]},
                             {"available": True})
        self.assertEqual(w["steps"][0]["status"], "blocked")
        self.assertFalse(w["can_apply"])
        self.assertIn("回退值", w["steps"][0]["detail"])

    def test_old_kctl_without_show_falls_back_honestly(self):
        from pcc import hy2
        w = hy2.relay_wizard({"server": {"addr": "1.2.3.4:443", "auth_set": True,
                                         "source": "relay-server.conf"},
                              "mappings": []}, {"available": True})
        self.assertEqual(w["steps"][0]["status"], "done")
        self.assertEqual(w["server_present"], None)
        self.assertTrue(any("server relay server show" in n for n in w["notes"]))


class PendingApplyTruthTest(unittest.TestCase):
    """S4：`pending_apply` 不再是写死的 true。"""

    def test_kernel_value_is_passed_through(self):
        from pcc import hy2
        p = hy2.relay_server_payload({"conf_file": "/tmp/x/relay-server.conf", "present": True,
                                      "pending_apply": False}, {"ops": {}})
        self.assertFalse(p["pending_apply"])
        self.assertEqual(p["pending_apply_source"], "kernel")

    def test_kernel_silent_compares_file_timestamps(self):
        import time as _t
        from pcc import hy2
        d = tempfile.mkdtemp(prefix="pcc-pending-")
        server_conf = os.path.join(d, "relay-server.conf")
        client_conf = os.path.join(d, "client-relay.yaml")
        with open(server_conf, "w", encoding="utf-8") as fh:
            fh.write("addr=1.2.3.4:443\n")
        with open(client_conf, "w", encoding="utf-8") as fh:
            fh.write("server: 1.2.3.4:443\n")
        old = _t.time() - 100
        os.utime(server_conf, (old, old))
        p = hy2.relay_server_payload(
            {"conf_file": server_conf, "present": True,
             "client_config": {"file": client_conf, "present": True}}, {"ops": {}})
        self.assertFalse(p["pending_apply"], "配置比客户端 yaml 旧 = 已经应用过")
        self.assertEqual(p["pending_apply_source"], "source_not_newer")
        # 服务端配置改新了 → 需要重新应用
        new = _t.time() + 10
        os.utime(server_conf, (new, new))
        p2 = hy2.relay_server_payload(
            {"conf_file": server_conf, "present": True,
             "client_config": {"file": client_conf, "present": True}}, {"ops": {}})
        self.assertTrue(p2["pending_apply"])
        self.assertEqual(p2["pending_apply_source"], "source_newer")

    def test_missing_client_config_means_pending(self):
        from pcc import hy2
        p = hy2.relay_server_payload(
            {"conf_file": "/tmp/nope/relay-server.conf", "present": True,
             "client_config": {"file": "/tmp/nope/client-relay.yaml", "present": False}},
            {"ops": {}})
        self.assertTrue(p["pending_apply"])
        self.assertEqual(p["pending_apply_source"], "target_missing")


class RelayStep1CopyTest(unittest.TestCase):
    """P1-5：第 1 步的文案必须指回本页表单（不是内核菜单）。"""

    def test_blocked_reason_points_at_the_form(self):
        from pcc import hy2
        w = hy2.relay_wizard({"server": {"present": False, "addr": "", "auth_set": False}},
                             {"available": True})
        reason = w["steps"][0]["blocked_reason"]
        self.assertIn("编辑中继服务端", reason)
        self.assertIn("保存", reason)
        self.assertIn("2 → 9 → 5", reason)      # 控制台这条路仍然保留
        self.assertNotIn("没有 Web 端点", reason)

    def test_frontend_help_and_step3_point_at_the_form(self):
        src = _read(WEB, "components", "Hy2RelayWizard.tsx")
        self.assertNotIn("仍在内核菜单", src)
        self.assertNotIn("去内核菜单", src)
        self.assertIn("控制台面板 2 → 9 → 5", src)
        self.assertIn("回到第 1 步在表单里改并保存", src)

    def test_only_one_import_dropdown(self):
        """S2：第 1 步以前有两个同名「从我的节点导入」下拉，用户分不清哪个生效。"""
        src = _read(WEB, "components", "Hy2RelayWizard.tsx")
        self.assertEqual(src.count("<select"), src.count("</select>"))
        self.assertNotIn("（选一个本机节点看摘要）", src)
        # 帮助条目的 name/what + 表单标签 = 4 处；第二个同名下拉（连同它的说明）已删掉
        self.assertEqual(src.count("从我的节点导入"), 4)
        self.assertEqual(src.count("relayHelp('import')"), 2)


# ================================= 8) 生成「转发客户端配置」（纠正"多了一个节点"的认知）
class RelayTargetParseTest(unittest.TestCase):
    """URI 粘贴解析（纯函数）：hysteria2:// 与 socks5:// 各一条，外加失败路径。

    用户原话："或者我直接丢给你一个节点（把另一个服务器的节点信息放进去），你也可以帮我。"
    所以"粘贴节点链接"必须能自动解析出 `host:port`，解析不出来要**明确说为什么**。
    """

    def setUp(self):
        from pcc import hy2
        self.hy2 = hy2

    def test_hysteria2_uri_yields_host_and_port(self):
        v, err = self.hy2.parse_relay_target(
            "hysteria2://GuTXux@198.51.100.10:59860/?sni=node-a.example.org#rnhy2-1")
        self.assertEqual(err, [])
        self.assertEqual(v["target"], "198.51.100.10:59860")
        self.assertEqual(v["scheme"], "hysteria2")
        self.assertEqual((v["host"], v["port"]), ("198.51.100.10", 59860))
        self.assertEqual(v["parsed_from"], "uri")
        # 链接里的 auth / sni 用不到 —— 说清楚为什么，别让人以为还要填一遍
        self.assertIn("不解析对面的认证", v["note"])

    def test_hysteria2_uri_without_port_falls_back_to_mport(self):
        v, err = self.hy2.parse_relay_target(
            "hysteria2://GuTXux@1.2.3.4/?mport=59860-59875&sni=x.example.org")
        self.assertEqual(err, [])
        self.assertEqual(v["target"], "1.2.3.4:59860", "端口跳跃取区间第一个")

    def test_socks5_uri_with_userinfo(self):
        v, err = self.hy2.parse_relay_target("socks5://user:pass@10.0.0.6:1080")
        self.assertEqual(err, [])
        self.assertEqual(v["target"], "10.0.0.6:1080")
        self.assertEqual(v["scheme"], "socks5")

    def test_socks5_ipv6_is_bracketed(self):
        v, err = self.hy2.parse_relay_target("socks5h://[::1]:1080")
        self.assertEqual(err, [])
        self.assertEqual(v["target"], "[::1]:1080")
        self.assertEqual(v["host"], "::1")

    def test_bare_host_port_is_accepted(self):
        for raw, want in (("127.0.0.1:22", "127.0.0.1:22"),
                          ("10.0.0.6:80", "10.0.0.6:80"),
                          ("[2001:db8::1]:443", "[2001:db8::1]:443")):
            v, err = self.hy2.parse_relay_target(raw)
            self.assertEqual(err, [], raw)
            self.assertEqual(v["target"], want)
            self.assertEqual(v["scheme"], "")

    def test_web_uri_is_refused_not_silently_rewritten(self):
        v, err = self.hy2.parse_relay_target("https://example.com/path")
        self.assertEqual(v["target"], "")
        self.assertTrue(err)
        self.assertIn("只认", err[0])
        self.assertIn("https://", err[0])

    def test_uri_without_any_port_is_refused(self):
        _, err = self.hy2.parse_relay_target("hysteria2://abc@host")
        self.assertEqual(len(err), 1)
        self.assertIn("没有端口", err[0])

    def test_bad_ports_and_empty_input_are_refused(self):
        for raw in ("127.0.0.1", "host:70000", "", "host:"):
            _, err = self.hy2.parse_relay_target(raw)
            self.assertTrue(err, raw)
        self.assertIn("1-65535", self.hy2.parse_relay_target("host:70000")[1][0])


class RelayClientConfigApiTest(_Base):
    """`POST /relay/client-config`：生成一份**转发客户端配置**（只读，绝不 apply）。"""

    caps = CAPS_CLIENT_CONFIG

    def gen(self, **body):
        opts = {k: body.pop(k) for k in ("role", "record_audit") if k in body}
        return self.call(body, path="/api/client/hysteria2/relay/client-config", **opts)

    def test_generates_the_forwarding_config_and_never_applies(self):
        status, body = self.gen(node="rnhy2-1", target="127.0.0.1:22",
                                local_port=18080)
        self.assertEqual(status, 200, body)
        cfg = body["config"]
        # 隧道那一半 = 内核导出原样（PCC 不重写 server/auth/tls/obfs/hop）
        self.assertIn("server: 198.51.100.10:59860-59875", cfg)
        self.assertIn("hopInterval: 30s", cfg)
        self.assertIn("sni: node-a.example.com", cfg)
        # PCC 只追加 forwarding 段
        self.assertIn("tcpForwarding:", cfg)
        self.assertIn("  - listen: 127.0.0.1:18080", cfg)
        self.assertIn("    remote: 127.0.0.1:22", cfg)
        self.assertEqual(body["filename"], "client-relay.yaml")
        self.assertEqual(body["command"], "hysteria client -c client-relay.yaml")
        self.assertEqual(body["local_addr"], "127.0.0.1:18080")
        self.assertEqual(body["target"], "127.0.0.1:22")
        # 内容自证：字节数 + sha256 与实际文本一致（下载下来能核对）
        self.assertEqual(body["bytes"], len(cfg.encode("utf-8")))
        self.assertEqual(body["sha256"],
                         __import__("hashlib").sha256(cfg.encode("utf-8")).hexdigest())
        # "不是新增节点"必须写进 notes
        self.assertIn("不是给客户端 App 新增一个节点", "".join(body["notes"]))
        # 只读：唯一调用是 node export；没有 mapping add / 没有 relay apply
        self.assertEqual(self.writes(), [])
        self.assertTrue(any("server node export --name rnhy2-1 --format hysteria"
                            in c for c in self.calls()), self.calls())
        self.assertFalse(any("relay apply" in c for c in self.calls()))
        self.assertFalse(any("ports free" in c for c in self.calls()),
                         "给了端口就不该再去挑端口")

    def test_pasted_hysteria2_uri_is_parsed_into_the_remote(self):
        status, body = self.gen(node="rnhy2-1",
                                target="hysteria2://GuTXux@10.0.0.6:22/?sni=x.example.org")
        self.assertEqual(status, 200, body)
        self.assertEqual(body["target"], "10.0.0.6:22")
        self.assertEqual(body["target_host"], "10.0.0.6")
        self.assertEqual(body["target_port"], 22)
        self.assertIn("remote: 10.0.0.6:22", body["config"])

    def test_pasted_socks5_uri_is_parsed_into_the_remote(self):
        status, body = self.gen(node="rnhy2-1", target="socks5://u:p@10.0.0.6:1080")
        self.assertEqual(status, 200, body)
        self.assertIn("remote: 10.0.0.6:1080", body["config"])

    def test_bad_uri_is_400_and_calls_nothing(self):
        status, body = self.gen(node="rnhy2-1", target="https://example.com/x")
        self.assertEqual(status, 400)
        self.assertIn("只认", body["message"])
        self.assertEqual(self.calls(), [], "参数错时一次 kctl 都不该调")

    def test_missing_node_and_bad_port_are_400(self):
        for kwargs in ({"target": "127.0.0.1:22"},
                       {"node": "rnhy2-1", "target": "127.0.0.1:22", "local_port": "abc"},
                       {"node": "rnhy2-1", "target": "127.0.0.1:22", "proto": "sctp"}):
            status, _ = self.gen(**kwargs)
            self.assertEqual(status, 400, kwargs)
        self.assertEqual(self.calls(), [])

    def test_local_port_is_auto_picked_by_the_kernel(self):
        status, body = self.gen(node="rnhy2-1", target="127.0.0.1:22")
        self.assertEqual(status, 200, body)
        self.assertEqual(body["local_port"], 20000)
        self.assertEqual(body["local_addr"], "127.0.0.1:20000")
        self.assertEqual(body["local_port_source"], "kernel_ports_free")
        self.assertIn("ports free --count 1 --min 10000 --max 65000 --proto both",
                      " ".join(self.calls()))
        self.assertIn("listen: 127.0.0.1:20000", body["config"])
        self.assertTrue(any("这台机器" in w for w in body["warnings"]), body["warnings"])

    def test_udp_target_uses_udp_forwarding_with_timeout(self):
        status, body = self.gen(node="rnhy2-1", target="10.0.0.6:53", local_port=15353,
                                proto="udp")
        self.assertEqual(status, 200, body)
        self.assertIn("udpForwarding:", body["config"])
        self.assertIn("timeout: 20s", body["config"])
        self.assertNotIn("tcpForwarding:", body["config"])

    def test_default_is_masked_and_leaks_no_real_credentials(self):
        status, body = self.gen(node="rnhy2-1", target="127.0.0.1:22", local_port=18080)
        self.assertEqual(status, 200, body)
        self.assertTrue(body["masked"])
        self.assertFalse(body["contains_credentials"])
        text = json.dumps(body, ensure_ascii=False)
        self.assertNotIn(RELAY_TUNNEL_AUTH, text)
        self.assertNotIn(RELAY_OBFS_SECRET, text)
        self.assertTrue(any("脱敏前缀" in w for w in body["warnings"]), body["warnings"])

    def test_reveal_requires_admin(self):
        status, body = self.gen(node="rnhy2-1", target="127.0.0.1:22",
                                local_port=18080, reveal=True, role="user")
        self.assertEqual(status, 403, body)
        self.assertEqual(self.calls(), [], "非管理员要在**碰内核之前**就被挡住")
        self.assertEqual(self.writes(), [])

    def test_reveal_with_admin_asks_the_kernel_for_plaintext(self):
        status, body = self.gen(node="rnhy2-1", target="127.0.0.1:22",
                                local_port=18080, reveal=True, record_audit=True)
        self.assertEqual(status, 200, body)
        self.assertFalse(body["masked"])
        self.assertTrue(body["contains_credentials"])
        self.assertIn(RELAY_TUNNEL_AUTH, body["config"])
        self.assertIn("--reveal", self.calls()[-1])
        hits = [a for a in self.audits if a["action"] == "hysteria2.relay.client_config"]
        self.assertEqual(len(hits), 1, self.audits)
        self.assertEqual(hits[0]["target"], "hysteria2/relay/rnhy2-1")
        self.assertTrue(hits[0]["detail"]["reveal"])
        self.assertEqual(hits[0]["detail"]["local_port"], 18080)

    def test_generation_is_audited_even_when_masked(self):
        self.gen(node="rnhy2-1", target="127.0.0.1:22", local_port=18080,
                 record_audit=True)
        hits = [a for a in self.audits if a["action"] == "hysteria2.relay.client_config"]
        self.assertEqual(len(hits), 1, self.audits)
        self.assertFalse(hits[0]["detail"]["reveal"])
        self.assertEqual(hits[0]["detail"]["target"], "127.0.0.1:22")

    def test_old_kctl_without_export_is_409_with_reason(self):
        class _NoExport(RelayClientConfigApiTest):
            caps = CAPS_NO_EXPORT
        case = _NoExport("test_old_kctl_without_export_is_409_with_reason")
        case.setUp()
        try:
            status, body = case.gen(node="rnhy2-1", target="127.0.0.1:22")
            self.assertEqual(status, 409, body)
            self.assertIn("server node export", body["message"])
            self.assertFalse(any("server node export --name" in c for c in case.calls()))
        finally:
            case.tearDown()


class RelayWizardThreeQuestionsUiTest(unittest.TestCase):
    """前端契约（源码断言）：首屏只问三件事 + 结果说清"不是新增节点"。"""

    def setUp(self):
        self.src = _read(WEB, "components", "Hy2RelayWizard.tsx")
        self.lib = _read(WEB, "lib", "hy2RelayScenario.ts")
        self.doc = _read(ROOT, "docs", "14-relay-explained.md")

    def test_first_screen_asks_only_the_three_things(self):
        for label in ("① 用哪个节点连出去", "② 要访问的地址", "③ 本机端口"):
            self.assertIn(label, self.src, label)
        # 节点下拉的数据源 = kctl server nodes（只读），并带地址 + ECH/obfs 徽标
        self.assertIn("kctl server nodes", self.src)
        self.assertIn("nodeAddr(n)", self.src)
        self.assertIn("n.ech?.enabled", self.src)
        self.assertIn("n.obfs?.enabled", self.src)
        self.assertIn("<select", self.src)
        # 两个输入口：host:port 与"直接粘贴节点链接/URI"
        self.assertIn("粘贴一个节点链接", self.src)
        self.assertIn("hysteria2://", self.src)
        self.assertIn("socks5://", self.src)
        # 本机端口默认自动挑（只读探测），并且能改
        self.assertIn("/api/client/hysteria2/ports/free", self.src)
        self.assertIn("重新挑一个", self.src)

    def test_uri_parser_exists_in_the_pure_lib(self):
        for needle in ("export function parseRelayTarget", "hysteria2", "socks5",
                       "mport", "只认"):
            self.assertIn(needle, self.lib, needle)

    def test_generate_calls_the_readonly_preview_endpoint(self):
        self.assertIn("/api/client/hysteria2/relay/client-config", self.src)
        self.assertIn("reveal", self.src)
        # 生成是只读的：「生成」那段只打 client-config，绝不在这里调 apply
        begin = self.src.index("const generateClientConfig")
        gen = self.src[begin:self.src.index("}, [pickNode, targetAddr, localPort, push])", begin)]
        self.assertIn("/api/client/hysteria2/relay/client-config", gen)
        self.assertNotIn("relay/apply", gen)
        self.assertNotIn("api.del", gen)

    def test_result_states_what_it_generated_and_that_no_node_is_added(self):
        self.assertIn("client-relay.yaml", self.src)
        self.assertIn("在你电脑上运行它", self.src)
        self.assertIn("127.0.0.1:", self.src)
        # 任务要求的这句文案（必须逐字出现）
        self.assertIn("不是新增节点", self.src)
        self.assertIn("不是给客户端 App 新增一个节点", self.src)
        self.assertIn("独立的转发进程", self.src)
        # 下载用文件名 client-relay.yaml（2026-12：抓取/落盘收敛到全站唯一的
        # DownloadButton/useDownload，页面只传 filename，不再自己写 a.download）
        self.assertIn("<DownloadButton", self.src)
        self.assertIn("client-relay.yaml", self.src)
        self.assertIn("filename={client.filename || 'client-relay.yaml'}", self.src)

    def test_three_point_explainer_is_collapsed(self):
        self.assertIn("认识这三点", self.src)
        self.assertIn("生成什么", self.src)
        self.assertIn("要不要新增节点", self.src)
        self.assertIn("两套密码", self.src)
        # 默认折叠（原生 details，没有 open 属性）
        self.assertNotIn("<details open", self.src)

    def test_advanced_fold_holds_hop_udp_multimap_and_direct_apply(self):
        self.assertIn("高级", self.src)
        advanced = self.src[self.src.index("高级（默认折叠"):]
        self.assertIn("udp", advanced.lower())
        self.assertIn("映射表", advanced)
        self.assertIn("应用", advanced)
        self.assertIn("本机", advanced)

    def test_doc_explains_it_is_a_forwarding_process_not_a_new_node(self):
        self.assertIn("client-relay.yaml", self.doc)
        self.assertIn("不是给客户端 App 新增一个节点", self.doc)
        self.assertIn("转发客户端配置", self.doc)
        self.assertIn("hysteria2://", self.doc)
        self.assertIn("socks5://", self.doc)


if __name__ == "__main__":
    unittest.main()
