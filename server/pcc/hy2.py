"""Hysteria2 只读聚合：节点 / 中继 / 分流（PCC 2.1 · 需求 B）。

背景：HY2 解除只读后，Web 里能"点得动"了，但用户看不到任何**结构**——
有几个节点、每个节点在哪个端口、中继配了几条映射、分流规则有几条、默认出口
是谁。这些数据以前只在 SSH 菜单里出现。

数据来源**只有一条**：内核自己的 `kctl.sh` 只读命令（PCC Core CLI v1.0）：
  * `kctl server nodes --json`              → 节点（name/listen/sni/state/active/unit）
  * `kctl server relay list --json`         → 中继产物（relay.conf / relay-server.conf /
                                              client-relay.yaml / systemd 单元 + ready）
  * `kctl server shunt show --name N --json` → 该节点的 acl + outbounds 结构

三条硬边界（与 D-004 / D-006 修订一致）：
  * **只读**：本模块不写、不建、不重生成任何内核文件，也不提供写接口。
  * **不自己解析内核配置**：PCC 不读 `/etc/hysteria/*.yaml`、不解析 relay.conf 的
    语法、不推断 ACL。解析口径全部在内核侧（`kctl.sh`），否则会出现第二套真相。
  * **拿不到就说拿不到**：没有 kctl / kctl 版本旧 / 命令失败，一律
    `available=false` 或 `partial=true` + 明确的 `reason`，绝不用空列表假装"没有"。

安全：kctl 自己就只回 `auth_set`（密码是否存在）与 `has_username`/`has_password`，
本模块不做任何补充展开，也不把 relay 的 `raw` 行里的认证信息透出去。
"""
from __future__ import annotations

import re
import time

from . import kernelcli, role as role_mod

KERNEL = "hysteria2"

#: 节点名契约（与 kctl.sh 的 `^[a-z0-9][a-z0-9_-]{0,23}$` 同源）
NODE_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,23}$")

#: 需要"中继/分流只读命令"的 kctl 版本说明（写进 reason，便于用户判断要不要升级）
_KCTL_OLD = ("这台机器上的 kctl.sh 版本较旧，没有这个只读命令"
             "（需要含 `server relay list` / `server shunt show` 的 kctl，"
             "即 hysteria2-core ≥ 3d6f6a1）")

#: 这三种失败都归为"kctl 不支持/太旧"，而不是"环境坏了"
_UNSUPPORTED_CODES = ("UNSUPPORTED", "INVALID_ARGUMENT", "DEPENDENCY_MISSING")


def _str(v) -> str:
    return v.strip() if isinstance(v, str) else ("" if v is None else str(v))


def _int(v) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


def _empty_view(role: str | None) -> dict:
    return {
        "kernel": KERNEL,
        "role": role or "",
        "available": False,
        "state": "unknown",
        "reason": None,
        "kctl": kernelcli.find_kctl(KERNEL),
        "nodes": [],
        "counts": {"nodes": 0, "nodes_active": 0, "relay_mappings": 0},
        "relay": {
            "available": False, "reason": None, "ready": False,
            "count": 0, "mappings": [],
            "server": {"addr": "", "sni": "", "auth_set": False, "source": ""},
            "files": {
                "relay_conf": {"path": "", "present": False},
                "server_conf": {"path": "", "present": False},
                "client_config": {"path": "", "present": False,
                                  "tcp_forwarding": 0, "udp_forwarding": 0},
                "unit": {"path": "", "present": False,
                         "active": "", "enabled": ""},
            },
        },
        "shunt": {
            "available": False, "reason": None, "node": "",
            "mode": "", "acl_count": 0, "acl_syntax": "", "rules": [],
            "default_outbound": "", "outbounds": [], "note": "",
        },
        "partial": False,
        "partial_fields": [],
        "notes": [],
        "collected_at": int(time.time()),
    }


# =========================================================================== 节点
def _norm_node(raw: dict) -> tuple[dict | None, list[str]]:
    """把 kctl 的一条节点记录收敛成前端要的字段。

    缺字段**不报错也不编**：`listen`/`sni` 缺就留空，调用方把它们记进
    `partial_fields`，前端显示"—"。但连 `name` 都没有的记录无法指认，直接丢弃并记一条。
    """
    if not isinstance(raw, dict):
        return None, ["nodes[]: 不是对象"]
    name = _str(raw.get("name"))
    if not name:
        return None, ["nodes[].name: 缺失（这条记录无法指认，已跳过）"]
    missing = [k for k in ("listen", "sni", "state", "unit") if k not in raw]
    node = {
        "name": name,
        "file": _str(raw.get("file")),
        "listen": _str(raw.get("listen")),
        "sni": _str(raw.get("sni")),
        "state": _str(raw.get("state")) or "unknown",
        "active": bool(raw.get("active")),
        "unit": _str(raw.get("unit")),
        "protocol": _str(raw.get("protocol")) or "hysteria2",
    }
    return node, [f"nodes[{name}].{k}: 缺失" for k in missing]


# =========================================================================== 中继
def _norm_relay(data: dict) -> tuple[dict, list[str]]:
    relay = data.get("relay") if isinstance(data.get("relay"), dict) else {}
    server = data.get("server") if isinstance(data.get("server"), dict) else {}
    client = data.get("client_config") if isinstance(data.get("client_config"), dict) else {}
    service = data.get("service") if isinstance(data.get("service"), dict) else {}
    partial: list[str] = []

    mappings = []
    raw_maps = relay.get("mappings")
    if not isinstance(raw_maps, list):
        partial.append("relay.mappings: 缺失（不是列表）")
        raw_maps = []
    for m in raw_maps:
        if not isinstance(m, dict):
            partial.append("relay.mappings[]: 不是对象")
            continue
        item = {
            "index": _int(m.get("index")),
            "line": _int(m.get("line")),
            "proto": _str(m.get("proto")),
            "listen": _str(m.get("listen")),
            "remote": _str(m.get("remote")),
            "malformed": bool(m.get("malformed")),
        }
        if not item["listen"] or not item["remote"]:
            partial.append(f"relay.mappings[{item['index'] or '?'}]: listen/remote 缺失")
        mappings.append(item)

    out = {
        "available": True,
        "reason": None,
        "ready": bool(data.get("ready")),
        "count": _int(relay.get("count", len(mappings))),
        "mappings": mappings,
        "server": {
            "addr": _str(server.get("addr")),
            "sni": _str(server.get("sni")),
            "auth_set": bool(server.get("auth_set")),
            "source": _str(server.get("source")),
        },
        "files": {
            "relay_conf": {"path": _str(relay.get("conf_file")),
                           "present": bool(relay.get("present"))},
            "server_conf": {"path": _str(server.get("file")),
                            "present": bool(server.get("present"))},
            "client_config": {
                "path": _str(client.get("file")),
                "present": bool(client.get("present")),
                "tcp_forwarding": _int(client.get("tcp_forwarding")),
                "udp_forwarding": _int(client.get("udp_forwarding")),
            },
            "unit": {
                "path": _str(service.get("unit_file")),
                "present": bool(service.get("unit_file_present")),
                "active": _str(service.get("active")),
                "enabled": _str(service.get("enabled")),
            },
        },
    }
    # 四个产物一个都没有 = 这台机器没配过中继（不是错误，但要说清楚）
    if not any(out["files"][k]["present"] for k in out["files"]):
        out["reason"] = "这台机器上没有中继产物（relay.conf / relay-server.conf / client-relay.yaml / 单元都不存在）"
    return out, partial


# =========================================================================== 分流
def _norm_shunt(data: dict, node: str) -> tuple[dict, list[str]]:
    acl = data.get("acl") if isinstance(data.get("acl"), dict) else {}
    ob = data.get("outbounds") if isinstance(data.get("outbounds"), dict) else {}
    partial: list[str] = []
    if "mode" not in data:
        partial.append("shunt.mode: 缺失")

    rules: list[str] = []
    raw_rules = acl.get("rules")
    if isinstance(raw_rules, list):
        rules = [_str(r) for r in raw_rules]
    rule_objects = acl.get("rule_objects")
    if isinstance(rule_objects, list) and rule_objects:
        # 新语法 acl.rules[] 是 map：给前端一个可读的 "outbound(match)" 形态
        for o in rule_objects:
            if not isinstance(o, dict):
                continue
            ob_name = _str(o.get("outbound"))
            match = _str(o.get("match"))
            if ob_name or match:
                rules.append(f"{ob_name}({match})".strip())

    outbounds = []
    raw_ob = ob.get("items")
    if not isinstance(raw_ob, list):
        partial.append("shunt.outbounds.items: 缺失（不是列表）")
        raw_ob = []
    for it in raw_ob:
        if not isinstance(it, dict):
            partial.append("shunt.outbounds.items[]: 不是对象")
            continue
        outbounds.append({
            "name": _str(it.get("name")),
            "type": _str(it.get("type")),
            "addr": _str(it.get("addr")) or _str(it.get("url")),
            "has_username": bool(it.get("has_username")),
            "has_password": bool(it.get("has_password")),
        })

    out = {
        "available": True,
        "reason": None,
        "node": node,
        "file": _str(data.get("file")),
        "listen": _str(data.get("listen")),
        "mode": _str(data.get("mode")) or "direct",
        "acl_count": _int(acl.get("count")),
        "acl_syntax": _str(acl.get("syntax")),
        "acl_file": _str(acl.get("file")),
        "rules": rules,
        "default_outbound": _str(ob.get("default")),
        "outbounds": outbounds,
        "outbound_count": len(outbounds),
        "note": _str(data.get("note")),
    }
    if out["mode"] == "direct":
        out["reason"] = "这个节点没有 ACL / outbounds：所有流量直连，没有分流"
    return out, partial


# =========================================================================== 聚合
def collect(role: str | None = None, node: str | None = None) -> dict:
    """返回 HY2 的节点 / 中继 / 分流只读视图。**只读**：不改任何文件。"""
    if role is None:
        try:
            role = role_mod.current()
        except Exception:                       # noqa: BLE001 - 非法 PCC_ROLE 也如实返回
            role = ""
    view = _empty_view(role)
    notes: list[str] = view["notes"]

    if not view["kctl"]:
        view.update({
            "state": "kctl_missing",
            "reason": ("未找到 hysteria2 的 kctl.sh（可用 PCC_KERNEL_HYSTERIA2_KCTL "
                       "指定路径）；没有它就无法只读汇总节点/中继/分流，"
                       "PCC 不会自己去解析 /etc/hysteria"),
        })
        view["relay"]["reason"] = view["reason"]
        view["shunt"]["reason"] = view["reason"]
        return view

    partial_fields: list[str] = []
    got_any = False

    # ---- 节点
    try:
        data = kernelcli.data(KERNEL, "server", "nodes", timeout=30)
        got_any = True
        raw_nodes = data.get("nodes")
        if not isinstance(raw_nodes, list):
            partial_fields.append("nodes: 缺失（kctl 返回的数据里没有 nodes 列表）")
            raw_nodes = []
        for raw in raw_nodes:
            item, miss = _norm_node(raw)
            partial_fields.extend(miss)
            if item is not None:
                view["nodes"].append(item)
        if "count" not in data:
            partial_fields.append("nodes.count: 缺失")
    except kernelcli.CliError as e:
        view["state"] = "kctl_error"
        view["reason"] = _clearly(e, "节点列表")
        partial_fields.append(f"nodes: {e.code}")

    # ---- 中继
    try:
        data = kernelcli.data(KERNEL, "server", "relay", "list", timeout=30)
        got_any = True
        relay, miss = _norm_relay(data)
        view["relay"] = relay
        partial_fields.extend(miss)
    except kernelcli.CliError as e:
        view["relay"]["reason"] = _clearly(e, "中继列表")
        partial_fields.append(f"relay: {e.code}")

    # ---- 分流（只对服务端节点有意义）
    wanted = (node or "").strip()
    if not wanted:
        wanted = view["nodes"][0]["name"] if view["nodes"] else ""
    if role == role_mod.CLIENT:
        view["shunt"]["reason"] = ("分流只存在于服务端节点配置里（客户端 yaml 没有 "
                                   "acl/outbounds），在 client 角色下不展示")
    elif not wanted:
        view["shunt"]["reason"] = "还没有可选的节点，先在内核面板里建一个节点"
    elif not NODE_NAME_RE.match(wanted):
        view["shunt"]["node"] = wanted
        view["shunt"]["reason"] = f"节点名不合法（要求 {NODE_NAME_RE.pattern}）：{wanted!r}"
    else:
        try:
            data = kernelcli.data(KERNEL, "server", "shunt", "show",
                                  "--name", wanted, timeout=30)
            got_any = True
            shunt, miss = _norm_shunt(data, wanted)
            view["shunt"] = shunt
            partial_fields.extend(miss)
        except kernelcli.CliError as e:
            view["shunt"]["node"] = wanted
            view["shunt"]["reason"] = _clearly(e, f"节点 {wanted} 的分流")

    # ---- 统计 / 状态收敛
    view["counts"] = {
        "nodes": len(view["nodes"]),
        "nodes_active": sum(1 for n in view["nodes"] if n["active"]),
        "relay_mappings": len(view["relay"]["mappings"]),
    }
    view["partial"] = bool(partial_fields)
    view["partial_fields"] = partial_fields[:40]
    view["available"] = got_any
    if got_any:
        # 有命令成功就说明 kctl 能用；但只要有命令失败/字段缺失，状态就是 partial，
        # 顶层 reason 保留失败原因（不因为"别的命令成功了"就把失败抹掉）。
        view["state"] = "partial" if (partial_fields or view["reason"]) else "ok"
    else:
        view["state"] = "kctl_error"
        if not view["reason"]:
            view["reason"] = "kctl.sh 存在但三条只读命令都没返回数据"

    if role == role_mod.CLIENT:
        notes.append("当前是 client 角色：HY2 没有客户端订阅/导入，节点/中继数据仍来自本机 kctl；"
                     "分流只在服务端存在。")
    if view["partial"]:
        notes.append("有字段没读到（见 partial_fields），PCC 不做推断，缺的显示为 —。")
    return view


def _clearly(err: "kernelcli.CliError", what: str) -> str:
    """把 kctl 的失败翻成一句用户能懂的话（不自造成功）。"""
    if err.code in _UNSUPPORTED_CODES:
        return f"读不到{what}：{_KCTL_OLD}"
    if err.code == "NOT_FOUND":
        return f"读不到{what}：{err.message or '目标不存在'}"
    return f"读不到{what}：{err.code} {err.message}".strip()


def summarize(view: dict) -> str:
    """给日志/审计用的一句话摘要（不含任何凭据）。"""
    c = view.get("counts") or {}
    return (f"hy2 available={view.get('available')} state={view.get('state')} "
            f"nodes={c.get('nodes', 0)}({c.get('nodes_active', 0)} active) "
            f"relay={c.get('relay_mappings', 0)} "
            f"shunt={((view.get('shunt') or {}).get('mode') or '-')}")
