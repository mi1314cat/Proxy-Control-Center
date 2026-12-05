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

import os
import re
import time

from . import kernelcli, role as role_mod

KERNEL = "hysteria2"

#: 节点名契约（与 kctl.sh 的 `^[a-z0-9][a-z0-9_-]{0,23}$` 同源）
NODE_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,23}$")

#: 伪装域名真值集：面板 `MASQ_DOMAINS=(...)`（hy2-panel-b.sh:150）逐字抄来。
MASQ_DOMAINS = ("bing.com", "cloudflare.com", "microsoft.com", "apple.com")

#: 域名字符集（hy2-panel-b.sh:1476 机器入口的校验，防换行/冒号注入 YAML）
DOMAIN_RE = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?$")

#: obfs 密码字符集（hy2-panel-b.sh:1483，原样写进 yaml 的 password 字段）
OBFS_RE = re.compile(r"^[A-Za-z0-9._~+/=-]{1,128}$")

#: 单个带宽字段：数字（可带小数）+ 可选单位；只写数字时内核按 mbps 补
#: （hy2-panel-b.sh:1536 `[[ "$bup" =~ ^[0-9.]+$ ]] && bup="${bup} mbps"`）
BANDWIDTH_FIELD_RE = re.compile(r"^[0-9]+(\.[0-9]+)?(\s?(bps|kbps|mbps|gbps))?$")

#: 面板 `sanitize_node_name`（hy2-panel-b.sh:1469 / 1081-1092）明确拒绝的名字。
#: kctl 的正则**不**拦这四个，所以 PCC 在发请求之前就拦住并说清楚。
RESERVED_NODE_NAMES = ("config", "default", "hysteria", "server")


#: =========================================================================== 建节点默认值
#: 建节点表单的默认值**只有这一份**：全部照抄内核面板 hy2-panel-b.sh 里
#: "直接回车会得到什么"，每一项标出 file:line；前端不写死这些数字，一律从
#: `/api/client/hysteria2/overview` 的 `create.defaults` 取。这样面板改了默认值，
#: PCC 只需要改这一处，不会出现两套默认值打架。
#:
#: 注意：这里只是**给表单的预填建议**，不是 PCC 实现的默认值语义 —— 真正决定
#: 配置长什么样的是 `kctl.sh server node create`（它自己不接受 --congestion /
#: 端口跳跃 / ECH，所以那几项在表单里只做展示，不冒充成"可填"）。
CREATE_DEFAULTS = {
    # hy2-panel-b.sh:1315  `printf "节点名称 (默认 hnode%s): " "$(date +%H%M)"`
    "name_template": "hnode{hhmm}",
    # hy2-panel-b.sh:204   `port=$((RANDOM % 10001 + 10000))`（面板随机端口区间）
    "port_min": 10000,
    "port_max": 20000,
    # hy2-panel-b.sh:540   `跳跃范围 (默认: 30000-31000, 起始端口将作为主监听端口)`
    "hop_range": "30000-31000",
    # hy2-panel-b.sh:558   `是否开启 salamander 流量混淆? (默认: 否, y/N)` → 默认不开
    "obfs": False,
    # hy2-panel-b.sh:587   `是否开启 ECH (加密 SNI)? (默认: 否, y/N)` → 默认不开
    "ech": False,
    # hy2-panel-b.sh:690-694  `设置服务端 bandwidth (up/down)? (默认: 否, y/N)` → 默认不写
    #   （45/150 是**客户端** bw.env 的默认值，不是服务端建节点的默认值）
    "bandwidth": "",
    # hy2-panel-b.sh:676   选项 1 = 默认/自动（有 bandwidth=Brutal，无=BBR）
    "congestion": "default",
    # hy2-panel-b.sh:683   BBR 调优风格默认 standard
    "bbr_profile": "standard",
    # hy2-panel-b.sh:150   伪装域名候选集（回车=从这四个里随机挑一个）
    "masq_domains": list(MASQ_DOMAINS),
}

#: 表单需要的前端同款校验规则（前端据此做"校验失败不发请求"，服务端再用同一套拒一次）
CREATE_CONSTRAINTS = {
    "name_re": NODE_NAME_RE.pattern,
    "name_max": 24,
    "reserved_names": list(RESERVED_NODE_NAMES),
    "port_min": 1,
    "port_max": 65535,
    "domain_re": DOMAIN_RE.pattern,
    "obfs_re": OBFS_RE.pattern,
    "bandwidth_field_re": BANDWIDTH_FIELD_RE.pattern,
    # kctl `server node create` 不接受这些参数（见 kctl.sh:30 与 FEATURES.zh.md §3.2/§3.4/§3.8）
    "unsupported_fields": ["port_hopping", "ech", "congestion"],
}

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
        # 建节点表单的可用性 + 默认值 + 校验规则（前端据此置灰按钮/预填表单，
        # 不在前端再抄一份 kctl 的契约与面板的默认值）。
        "create": {
            "available": False, "reason": "尚未查询 kctl 能力",
            "requires_root": True,
            "defaults": CREATE_DEFAULTS,
            "constraints": CREATE_CONSTRAINTS,
            "notes": [],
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


# =========================================================================== 建节点（写）
#: 写命令的 kctl 版本语义：出现这些 code 说明"这台机器的 kctl 没这条命令/太旧"，
#: 与"用户填错了"必须分开报，否则用户会去改一个根本没错的表单。
def create_availability() -> dict:
    """建节点能不能用（kctl 在不在 / 有没有 server node create），带明确原因。

    口径与只读那三条一致：**拿不到就说拿不到**。前端拿到 available=false 就把
    按钮置灰并显示 reason，而不是让人点了再报错。
    """
    out = {
        "available": False,
        "reason": "",
        "requires_root": True,
        "defaults": CREATE_DEFAULTS,
        "constraints": CREATE_CONSTRAINTS,
        # 下面两条是"点了之后会发生什么"的预告，直接显示在表单里
        "notes": [
            "创建后**不会自动启动**（kctl 明确 started:false）；要它跑起来请进内核原生菜单 "
            "「服务端 → 1 多节点管理 → 3 启停」里启动。",
            "kctl.sh 的写命令需要 root；PCC 以什么身份运行就要有对应权限，否则内核会回 PERMISSION_DENIED。",
        ],
    }
    kctl = kernelcli.find_kctl(KERNEL)
    out["kctl"] = kctl
    # 角色闸门先判：client 角色的机器上建节点没有意义（那边只有 /root/catmi/hy2_client），
    # 与其让人点完再吃一个 403，不如一开始就说清楚。
    try:
        current = role_mod.current()
    except Exception:                            # noqa: BLE001 - 非法 PCC_ROLE 不在本函数兜底
        current = ""
    if current == role_mod.CLIENT:
        out["reason"] = ("这台机器是 client 角色：建节点只在服务端（server）角色下有意义，"
                         "客户端节点请用「导入订阅 / 粘贴链接」")
        return out
    if not kctl:
        out["reason"] = ("未找到 hysteria2 的 kctl.sh（可用 PCC_KERNEL_HYSTERIA2_KCTL 指定路径）；"
                         "没有它 PCC 不会自己去写 /etc/hysteria，所以这台机器上没法在 Web 里建节点")
        return out
    caps = kernelcli.capabilities(KERNEL)
    if caps is None:
        out["reason"] = ("读不到 kctl.sh 的能力清单：要么这台机器的 kctl.sh 太旧（不认 `--json`），"
                         "要么它没有 `server node create` 子命令。为了不瞎写配置，这里先禁用建节点"
                         "（升级到带节点写能力的 kctl.sh 后刷新即可）")
        return out
    cmd = ((caps.get("commands") or {}).get("server.node.create") or {})
    if not cmd.get("supported"):
        out["reason"] = (cmd.get("reason")
                         or "这台机器上的 kctl.sh 没有 `server node create` 子命令"
                            "（它的 capabilities 里 server.node.create 不是 supported）；"
                            "升级内核侧的 kctl.sh 后刷新即可，PCC 不会绕开它自己写配置")
        return out
    out["available"] = True
    out["options"] = list(cmd.get("options") or [])
    return out


def _check_path(value: str, what: str, errors: list[str]) -> str:
    """证书/私钥路径的服务端校验：非空 → 绝对路径、无空白、本机确实存在。

    为什么由 PCC 先查一次：`kctl` 会把这些路径交给面板去 `cp`，路径写错时报错出现在
    很后面（而且要 root）。在这里先拦，能给出"哪个文件不存在"这种能动手改的提示。
    """
    p = _str(value)
    if not p:
        return ""
    if any(c.isspace() for c in p):
        errors.append(f"{what}路径不能含空白字符：{p!r}")
        return p
    if not p.startswith("/"):
        errors.append(f"{what}路径要写绝对路径（例如 /etc/hysteria/server.crt），收到 {p!r}")
        return p
    if not os.path.isfile(p):
        errors.append(f"{what}不存在或不是普通文件：{p}")
    return p


def validate_create(body: dict) -> tuple[dict, list[str]]:
    """校验建节点请求，返回 (归一化参数, 错误列表)。

    规则**全部**来自内核自己：`kctl.sh:912-` 的参数表 + `hy2-panel-b.sh:1465-1545`
    机器入口的逐项校验（名字正则/保留名、端口 1-65535、域名/obfs 字符集、
    --cert/--key 必须成对、--domain 与 --cert/--key 二选一、--bandwidth up:down）。
    不自己发明规则，也不自己生成 yaml。
    """
    body = body if isinstance(body, dict) else {}
    errors: list[str] = []

    name = _str(body.get("name"))
    if not name:
        errors.append("节点名不能为空（kctl 的 --name 是必填）")
    elif not NODE_NAME_RE.match(name):
        errors.append(f"节点名不合法：{name!r}（只允许小写字母/数字/下划线/短横线，"
                      f"1-24 位，首字符必须是字母或数字）")
    elif name in RESERVED_NODE_NAMES:
        errors.append(f"节点名不能用 {name!r}（面板保留名：{', '.join(RESERVED_NODE_NAMES)}）")

    raw_port = body.get("port")
    port = 0
    if raw_port in (None, ""):
        errors.append("端口必须填（kctl 的 --port 是必填，没有默认值）：1-65535")
    elif isinstance(raw_port, bool):
        errors.append(f"端口必须是 1-65535 的整数：{raw_port!r}")
    else:
        try:
            port = int(str(raw_port).strip())
        except (TypeError, ValueError):
            port = 0
            errors.append(f"端口必须是整数：{raw_port!r}")
        else:
            if not (1 <= port <= 65535):
                errors.append(f"端口超出范围 1-65535：{port}")
                port = 0

    domain = _str(body.get("domain"))
    cert = _str(body.get("cert"))
    key = _str(body.get("key"))
    if domain and (cert or key):
        errors.append("域名与证书路径二选一：填了 --cert/--key 就不要 --domain（kctl 会直接拒绝）")
    if bool(cert) != bool(key):
        errors.append("证书和私钥必须同时提供（只填一个 kctl 会回 INVALID_ARGUMENT）")
    if cert:
        cert = _check_path(cert, "证书文件", errors)
    if key:
        key = _check_path(key, "私钥文件", errors)
    if not cert and not key and not domain:
        errors.append("自签证书需要域名：填一个域名（用于自签 SNI），或改成填证书/私钥路径")
    if domain and not DOMAIN_RE.match(domain):
        errors.append(f"域名不合法：{domain!r}（只允许字母/数字/点/短横线，"
                      "且首尾必须是字母或数字，例如 bing.com）")

    obfs = _str(body.get("obfs"))
    if obfs and not OBFS_RE.match(obfs):
        errors.append("obfs 密码只能用 A-Z a-z 0-9 . _ ~ + / = - 这些字符，长度 1-128")

    bandwidth = _str(body.get("bandwidth"))
    bw_up = _str(body.get("bandwidth_up"))
    bw_down = _str(body.get("bandwidth_down"))
    if bw_up or bw_down:
        if not (bw_up and bw_down):
            errors.append("带宽要么不填，要么上下行都填（kctl 的 --bandwidth 是 up:down）")
        else:
            bandwidth = f"{bw_up}:{bw_down}"
    if bandwidth:
        parts = bandwidth.split(":")
        if len(parts) != 2 or not parts[0] or not parts[1]:
            errors.append(f"带宽格式应为 up:down（如 100mbps:200mbps），收到 {bandwidth!r}")
        else:
            for label, val in (("上行", parts[0]), ("下行", parts[1])):
                if not BANDWIDTH_FIELD_RE.match(val.strip().lower()):
                    errors.append(f"{label}带宽不合法：{val!r}（数字 + bps/kbps/mbps/gbps，"
                                  "或只写数字＝按 mbps）")
            bandwidth = ":".join(p.strip().lower() for p in parts)

    values = {
        "name": name, "port": port, "domain": domain,
        "cert": cert, "key": key, "obfs": obfs, "bandwidth": bandwidth,
    }
    return values, errors


def create_args(values: dict) -> list[str]:
    """把归一化参数翻成 kctl 的 argv（留空的字段**一个都不传**，让内核走默认）。

    只认 kctl `server node create` 真实支持的 7 个开关（kctl.sh:30、:912-）：多了就是
    PCC 在发明契约，少了就是吞掉用户填的值。
    """
    args = ["server", "node", "create",
            "--name", values["name"], "--port", str(values["port"])]
    if values.get("domain"):
        args += ["--domain", values["domain"]]
    if values.get("cert"):
        args += ["--cert", values["cert"], "--key", values["key"]]
    if values.get("obfs"):
        args += ["--obfs", values["obfs"]]
    if values.get("bandwidth"):
        args += ["--bandwidth", values["bandwidth"]]
    return args


def redact_args(args: list[str]) -> list[str]:
    """回显给前端的命令里把 obfs 口令打码（它是口令，不是路径）。"""
    out: list[str] = []
    hide = False
    for a in args:
        if hide:
            out.append("***")
            hide = False
            continue
        out.append(a)
        if a == "--obfs":
            hide = True
    return out


def create_node(values: dict) -> dict:
    """调用 `kctl server node create`（唯一写路径），把结果原样收敛回来。

    失败一律抛 `kernelcli.CliError`：调用方（api_hy2）据此把内核的原始 code/message
    映射成 HTTP 状态，**不吞掉内核的报错**（用户要知道是"已存在"还是"端口冲突"）。
    """
    args = create_args(values)
    doc = kernelcli.call(KERNEL, *args, timeout=180)
    data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
    return {
        "ok": True,
        "node": {
            "name": _str(data.get("name")) or values["name"],
            "file": _str(data.get("file")),
            "cert": _str(data.get("cert")),
            "key": _str(data.get("key")),
            "sni": _str(data.get("sni")),
            "port": _int(data.get("port")) or values["port"],
            "obfs": bool(data.get("obfs")),
            "bandwidth": _str(data.get("bandwidth")),
            "unit": _str(data.get("unit")),
            "unit_template": bool(data.get("unit_template")),
            "started": bool(data.get("started")),
            "client_yaml": _str(data.get("client_yaml")),
        },
        "kctl": {
            "code": _str(doc.get("code")) or "OK",
            "message": _str(doc.get("message")),
            "duration_ms": _int(doc.get("_duration_ms")),
        },
        # 回显"PCC 到底执行了什么"：便于用户/支持核对参数，obfs 口令打码
        "command": redact_args(args),
        "notes": ([] if data.get("started") else
                  ["节点已创建但**没有启动**（kctl 的 started:false）："
                   "要它跑起来请进内核原生菜单「服务端 → 1 多节点管理 → 3 启停」。"]),
    }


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
        view["create"] = create_availability()      # 这里必然 available=false + 原因
        return view

    partial_fields: list[str] = []
    got_any = False
    view["create"] = create_availability()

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
