"""Hysteria2 聚合：节点 / 中继 / 分流（只读聚合）+ 出站与分流（写命令透传）。

PCC 2.1 · 需求 B；「出站可操作」见文件后半段「分流写操作」一节。


背景：HY2 解除只读后，Web 里能"点得动"了，但用户看不到任何**结构**——
有几个节点、每个节点在哪个端口、中继配了几条映射、分流规则有几条、默认出口
是谁。这些数据以前只在 SSH 菜单里出现。

数据来源**只有一条**：内核自己的 `kctl.sh` 只读命令（PCC Core CLI v1.0）：
  * `kctl server nodes --json`              → 节点（name/listen/sni/state/active/unit）
  * `kctl server relay list --json`         → 中继产物（relay.conf / relay-server.conf /
                                              client-relay.yaml / systemd 单元 + ready）
  * `kctl server shunt show --name N --json` → 该节点的 acl + outbounds 结构

写能力（PCC 2.1 追加）**只透传**内核已经具备的写命令，PCC 仍然一个字节都不写：
  * `kctl server shunt outbound add --name N --tag T --type socks5|http --addr H --port P` +
    可选 `--user/--pass`
  * `kctl server shunt rule add --name N --match domain|keyword|ip|regexp --value V --outbound OB`
  * `kctl server shunt rule delete --name N (--index I | --value EXPR)`
  * `kctl server shunt apply --name N [--backup BAK]`

中继映射的增删与应用（PCC 2.1 追加 · 「中继与分流」Tab 的三步向导）：
  * `kctl server relay mapping add --local <端口|host:port> --remote <host:port> [--proto]`
  * `kctl server relay mapping remove (--index I | --local P)`
  * `kctl server relay apply`（**唯一会重启中继客户端**的一步；失败自动回滚）
  * `kctl server relay probe --host H --port P [--proto]`（只读探测，UDP 只证明去程）

四条硬边界（与 D-004 / D-006 修订一致）：
  * **不写内核文件**：本模块不 `open(..., "w")` 任何 `/etc/hysteria/*`、不生成 yaml、
    不重启服务。写/备份/校验/预检/回滚全在内核那一份实现里（`shunt_*_core`）。
  * **不自己解析内核配置**：PCC 不读 `/etc/hysteria/*.yaml`、不解析 relay.conf 的
    语法、不推断 ACL。解析口径全部在内核侧（`kctl.sh`），否则会出现第二套真相。
  * **拿不到就说拿不到**：没有 kctl / kctl 版本旧 / 命令失败，一律
    `available=false` 或 `partial=true` + 明确的 `reason`，绝不用空列表假装"没有"。
  * **写与应用分开**：写命令回 `applied:false`（"已写入，尚未生效"），apply 是单独一步，
    用户能"先看再应用"；apply 失败的三态（已回滚 / 回滚失败）原样透出。

安全：kctl 自己就只回 `auth_set`（密码是否存在）与 `has_username`/`has_password`，
本模块不做任何补充展开，也不把 relay 的 `raw` 行里的认证信息透出去；新写入口
的口令只回 `has_pass`，argv 回显里 `--pass` 打码。
"""
from __future__ import annotations

import hashlib
import os
import re
import time
import urllib.parse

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

#: 一条 ACL 规则的写法 `出口(匹配器)`：面板写入前的校验就是这条正则
#: （`hy2-panel-b.sh:3123`：`re.fullmatch(r"[A-Za-z0-9_-]+\([^)]*\)", rule)`）。
ACL_RULE_RE = re.compile(r"^([A-Za-z0-9_-]+)\s*\(([^)]*)\)$")

#: 匹配器里"裸 IP"的判定（`10.0.0.0/8`、`1.2.3.4`）；IPv6 靠冒号粗判，够用就好
_IPV4_RE = re.compile(r"^\d{1,3}(\.\d{1,3}){3}(\/\d{1,2})?$")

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
    # ⭐ 端口跳跃"填个数"（kctl --hop-count）：默认 10 个端口，由内核在 10000 以上
    #    只读挑连续空闲区间。这是 PCC 表单的主输入（用户原话："我填个数，比如 10，
    #    它能帮我随机找这 10 个连续空档的端口，最好是五位数以上"）。
    "hop_count": 10,
    "hop_count_min": 1,
    "hop_count_max": 100,
    # 自动挑端口/区间时的扫描窗口默认（`kctl server ports free` 的默认也是它）：
    #   min=10000 → "五位数以上"；max=65000 → 不碰 65535 边界
    "free_port_min": 10000,
    "free_port_max": 65000,
    # ⭐ ECH 默认模式（PCC 表单默认值）：own = 由内核 `hysteria ech --public-name <幌子>`
    #    现生成密钥对。实测 v2.12.3 的 `hysteria ech` 唯一必填是 --public-name（幌子域名），
    #    不需要先有 pem → "默认 own + 预填幌子域名"是能直接用的默认值，不是坑。
    #    老 kctl 没有 --ech-mode/--ech-public-name 时前端退回"不可设置 + 原因"。
    "ech_mode": "own",
    # hy2-panel-b.sh:558   `是否开启 salamander 流量混淆? (默认: 否, y/N)` → 默认不开
    "obfs": False,
    # hy2-panel-b.sh:587   `是否开启 ECH (加密 SNI)? (默认: 否, y/N)` → 面板侧默认不开
    #   （PCC 把表单默认升级成"own"，见上面的 ech_mode；这里保留面板真值，
    #    旧 kctl 的"不可设置"文案仍然照它说"面板默认关闭"）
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
    # 这些字段**不是所有 kctl 都支持**：这里只是"旧 kctl 的基线"（它确实一个都不认，
    # 见 kctl.sh:31-34 的旧用法行与 FEATURES.zh.md §3.2/§3.4/§3.8）。
    # 运行期真值由 `create_availability()` 按 capabilities 过滤：新 kctl 声明了
    # `--hop / --ech / --congestion / --bbr-profile` 时，对应项从这里被移除。
    "unsupported_fields": ["port_hopping", "ech", "congestion", "bbr_profile"],
}

#: 建节点表单里四个「内核可选能力」的声明式规格。
#:
#: 问题 1 的根因：这四项以前是**写死在表单里的静态文案**（"不可设置"），
#: 而内核侧 `kctl.sh server node create` 早就支持 `--hop / --ech / --ech-domain /
#: --congestion / --bbr-profile`（kctl.sh:31-34、:190-191）了。
#: 现在判定口径**只看 kctl 自己的 capabilities**：
#:   * `commands["server.node.create"]["options"]` 里出现某个 flag → 该字段可设置；
#:   * 不出现 → 这台机器的 kctl 是旧版，表单保持"不可设置 + 说明原因"（不假设都升级了）。
#: 默认值与约束同样从 capabilities 读：`defaults` 是结构化的（kctl.sh:192-195），
#: 枚举/区间/版本闸门目前只写在 `note` 文字里（kctl.sh:196-203），所以这里解析它；
#: 解析不到才退回 `_FLAG_FALLBACK`（兜底值逐条标了 kctl.sh 出处，不是自己发明）。
CREATE_OPTION_SPECS = {
    "--hop": {
        "field": "hop",
        "label": "端口跳跃区间",
        "unsupported_key": "port_hopping",
        "kctl_ref": "kctl.sh:1332-1344",
        # "填个数自动挑"用的开关与只读探测命令（老 kctl 没有 → 表单只留手工区间）
        "count_flag": "--hop-count",
        "free_command": "server.ports.free",
    },
    "--ech": {
        "field": "ech",
        "label": "ECH（加密 SNI）",
        "unsupported_key": "ech",
        "kctl_ref": "kctl.sh:1349-1357",
        # 三模式（off|own|public）：`--ech-mode` + 幌子域名 `--ech-public-name`
        "mode_flag": "--ech-mode",
        "public_name_flag": "--ech-public-name",
        "modes": ["off", "own", "public"],
    },
    "--congestion": {
        "field": "congestion",
        "label": "拥塞控制（congestion.type）",
        "unsupported_key": "congestion",
        "kctl_ref": "kctl.sh:1360-1372",
    },
    "--bbr-profile": {
        "field": "bbr_profile",
        "label": "BBR profile（bbrProfile）",
        "unsupported_key": "bbr_profile",
        "kctl_ref": "kctl.sh:1364-1370",
    },
}

#: capabilities 里没有结构化描述时的兜底（**逐条抄自 kctl.sh**，不是我发明的规则）：
#:   * `--hop` 范围/跨度：kctl.sh:1337-1340；
#:   * `--congestion` / `--bbr-profile` / `--ech` 枚举：kctl.sh:32-34 的用法行；
#:   * ECH 版本闸门 ≥2.12.3：kctl.sh:198 的 note（面板侧 `ech_version_ok`）。
_FLAG_FALLBACK = {
    "--hop": {"min": 1024, "max": 65535, "span_max": 10000},
    "--ech": {"values": ["on", "off"], "min_engine_version": "2.12.3"},
    "--congestion": {"values": ["bbr", "reno"]},
    "--bbr-profile": {"values": ["standard", "aggressive", "conservative"]},
}

#: 旧 kctl 上这些字段的人话原因（说明"为什么不能填、要怎么办"）
_OLD_KCTL_FIELD = ("这台机器上的 kctl.sh 没有 `server node create {flag}`"
                   "（它的 capabilities.options 里没有这个开关）；"
                   "要在这里填这一项，请把内核侧的 kctl.sh 升级到支持 {flag} 的版本后刷新")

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


# =========================================================================== 可选能力（capabilities → 表单）
def _create_cmd(caps: dict | None) -> dict:
    """capabilities 里 `server.node.create` 那一段（拿不到就是空 dict）。"""
    cmds = (caps or {}).get("commands") or {}
    cmd = cmds.get("server.node.create") or {}
    return cmd if isinstance(cmd, dict) else {}


def _declared_flags(cmd: dict) -> set[str]:
    """kctl 自己声明的开关集合（`options` 里的 `--hop` 这种）。

    只在 `supported:true` 时才有意义；这里不管 supported，调用方先判。
    """
    raw = cmd.get("options") or []
    return {_str(x) for x in raw if _str(x).startswith("--")}


def _enum_from_note(note: str, flag: str) -> list[str]:
    """从 capabilities 的 note 文字里解析枚举：`--congestion bbr|reno` → [bbr, reno]。

    capabilities 目前只把枚举写在 note 里（没有结构化字段），所以只能解析；
    解析不出来就返回 []，调用方退回 `_FLAG_FALLBACK`。
    """
    m = re.search(re.escape(flag) + r"\s+([a-z][a-z0-9]*(?:\|[a-z][a-z0-9]*)+)", note)
    return m.group(1).split("|") if m else []


def _hop_limits_from_note(note: str) -> dict:
    """从 note 里解析 `--hop` 的区间约束：`1024≤起≤止≤65535 且跨度≤10000`。

    解析不到的部分留空，由 `_FLAG_FALLBACK` 补（两处同源：kctl.sh:1337-1340）。
    """
    out: dict = {}
    m = re.search(r"(\d+)\s*≤\s*起\s*≤\s*止\s*≤\s*(\d+)", note)
    if m:
        out["min"], out["max"] = int(m.group(1)), int(m.group(2))
    m = re.search(r"跨度\s*≤\s*(\d+)", note)
    if m:
        out["span_max"] = int(m.group(1))
    return out


def _ech_gate_from_note(note: str) -> str:
    """ECH 的内核版本闸门（面板 `ech_version_ok`：≥2.12.3），解析不到返回兜底值。"""
    m = re.search(r"≥\s*(\d+\.\d+\.\d+)", note)
    return m.group(1) if m else _FLAG_FALLBACK["--ech"]["min_engine_version"]


#: 某个**子开关**缺失时的人话（同一个字段可能有多半：例如 --hop 有、--hop-count 没有）
_OLD_KCTL_SPECIFIC = ("这台机器上的 kctl 没有 `server node create {flag}`"
                      "（capabilities.options 里没有它）；要用这个能力请先把内核侧 "
                      "kctl.sh 升级到带 {flag} 的版本后刷新")
_OLD_KCTL_SPECIFIC_NO_CMD = ("这台机器上的 kctl 没有只读命令 `{cmd}`"
                             "（capabilities.commands 里没声明 supported）；"
                             "自动挑选要靠它探测空闲端口，请先把内核侧 kctl.sh 升级后刷新")


def ports_free_availability(caps: dict | None = None) -> dict:
    """只读探测命令 `kctl server ports free` 在这台机器上能不能用（前端据此置灰按钮）。

    **不假装支持**：老 kctl 的 capabilities 里没有 `server.ports.free` → supported=false
    + reason；前端把「自动挑选」按钮置灰并显示这句话，而不是点下去吃 `UNSUPPORTED`。
    """
    caps = caps if isinstance(caps, dict) else (kernelcli.capabilities(KERNEL) or {})
    cmds = caps.get("commands") if isinstance(caps.get("commands"), dict) else {}
    cmd = cmds.get("server.ports.free") if isinstance(cmds.get("server.ports.free"), dict) else {}
    supported = bool(cmd.get("supported"))
    defaults = cmd.get("defaults") if isinstance(cmd.get("defaults"), dict) else {}
    return {
        "supported": supported,
        "command": "server.ports.free",
        "kctl_command": "kctl.sh server ports free --count N --min M [--max X] [--proto P]",
        "min": _int(defaults.get("min")) or CREATE_DEFAULTS["free_port_min"],
        "max": _int(defaults.get("max")) or CREATE_DEFAULTS["free_port_max"],
        "proto": _str(defaults.get("proto")) or "both",
        "count_min": CREATE_DEFAULTS["hop_count_min"],
        "count_max": CREATE_DEFAULTS["hop_count_max"],
        "root_required": bool(cmd.get("root_required")),
        "reason": "" if supported else _OLD_KCTL_SPECIFIC_NO_CMD.format(cmd="server ports free"),
    }


def has_ports_free(caps: dict | None) -> bool:
    return bool(ports_free_availability(caps).get("supported"))


def create_option_fields(cmd: dict | None = None, reason: str = "",
                         caps: dict | None = None) -> dict:
    """四个可选字段的完整形状（**唯一**给前端的地方）。

    返回 `{field: {...}}`，每个字段都带 `supported`：
      * True  → 前端画控件，默认值/约束从这里取（不自己写死）；
      * False → 前端保持"不可设置"，并把 `reason` 原样显示出来。

    `cmd` 为空/不支持时全部 False，`reason` 用调用方给的那一句
    （例如"读不到 kctl 能力清单"）；单字段的原因始终写清是哪个开关缺了。

    字段内部还可能带**子能力**（老 kctl 只有一半开关时，粒度要到开关级）：
      * `hop.count`   —— 「填个数自动挑区间」需要 `--hop-count` **且** `server ports free`；
      * `ech.default_mode` / `modes` / `public_name_flag` —— 三模式需要 `--ech-mode`
        **且** `--ech-public-name`。
    """
    cmd = cmd if isinstance(cmd, dict) else {}
    note = _str(cmd.get("note"))
    caps_defaults = cmd.get("defaults") if isinstance(cmd.get("defaults"), dict) else {}
    flags = _declared_flags(cmd) if cmd.get("supported") else set()

    fields: dict = {}
    for flag, spec in CREATE_OPTION_SPECS.items():
        field = spec["field"]
        supported = flag in flags
        item = {
            "field": field,
            "flag": flag,
            "label": spec["label"],
            "supported": supported,
            "unsupported_key": spec["unsupported_key"],
            "source": f"capabilities.server.node.create.options[{flag}]",
            # 这条规则在内核里的出处（支持/排障时能直接翻到）
            "kctl_ref": spec["kctl_ref"],
            "reason": "" if supported else (
                reason and f"{reason}（更不能填 {flag}：这台机器的 kctl 没声明它）"
                or _OLD_KCTL_FIELD.format(flag=flag)),
            "default": "",
            "default_on": False,
            "values": [],
            "constraints": {},
        }
        if field == "hop":
            limits = dict(_FLAG_FALLBACK["--hop"])
            limits.update(_hop_limits_from_note(note))
            item["default"] = _str(caps_defaults.get("hop")) or "未开启（单端口）"
            item["default_on"] = False
            item["constraints"] = {
                **limits,
                # 起点即主监听端口：kctl.sh:1341-1344（不一致 → INVALID_ARGUMENT/exit 2）
                "start_equals_port": True,
                # 面板建议区间（hy2-panel-b.sh:540 的默认），仅用于预填
                "range_hint": CREATE_DEFAULTS["hop_range"],
            }
            # 「填个数自动挑」：只有 kctl 声明了 --hop-count **且** 有只读探测命令
            # `server ports free` 才可用；否则前端把按钮置灰并显示原因（不假装能填）。
            count_flag = "--hop-count"
            has_count = count_flag in flags
            free_ok = has_ports_free(caps)
            count_reason = ""
            if not has_count:
                count_reason = _OLD_KCTL_SPECIFIC.format(flag=count_flag)
            elif not free_ok:
                count_reason = _OLD_KCTL_SPECIFIC_NO_CMD.format(cmd="server ports free")
            item["count"] = {
                "supported": bool(has_count and free_ok),
                "flag": count_flag,
                "min": CREATE_DEFAULTS["hop_count_min"],
                "max": CREATE_DEFAULTS["hop_count_max"],
                "default": CREATE_DEFAULTS["hop_count"],
                "reason": count_reason,
                "free_command": "server.ports.free",
                "free_min": CREATE_DEFAULTS["free_port_min"],
                "free_max": CREATE_DEFAULTS["free_port_max"],
                "source": "capabilities.server.node.create.options[--hop-count] + capabilities.server.ports.free",
            }
        elif field == "ech":
            values = _enum_from_note(note, flag) or _FLAG_FALLBACK["--ech"]["values"]
            item["default"] = _str(caps_defaults.get("ech")) or "off"
            item["default_on"] = item["default"] == "on"
            item["values"] = values
            item["constraints"] = {
                "values": values,
                "domain_flag": "--ech-domain",
                "domain_re": DOMAIN_RE.pattern,
                # 版本闸门在面板侧用真内核版本判（kctl.sh:198），PCC 只如实展示
                "min_engine_version": _ech_gate_from_note(note),
            }
            # 三模式：--ech-mode off|own|public + --ech-public-name <幌子>
            mode_flag = "--ech-mode"
            pn_flag = "--ech-public-name"
            has_mode = mode_flag in flags
            has_pn = pn_flag in flags
            modes = (list(CREATE_OPTION_SPECS[flag]["modes"]) if has_mode
                     else (["off", "on"] if flag in flags else []))
            item["mode_flag"] = mode_flag
            item["mode_supported"] = bool(has_mode)
            item["public_name_flag"] = pn_flag
            item["public_name_supported"] = bool(has_pn)
            item["modes"] = modes
            # PCC 表单默认：能 own 就 own（内核现生成密钥 + 幌子域名预填），
            # 否则退回内核默认（off）并把 reason 说清（旧 kctl 的降级路径）。
            want_own = bool(has_mode and has_pn)
            item["default_mode"] = (CREATE_DEFAULTS["ech_mode"] if want_own else "off")
            # 幌子域名默认 = 当前伪装域名（前端用 form.domain 覆盖；这里给兜底）
            item["default_public_name"] = (CREATE_DEFAULTS["masq_domains"][0]
                                           if want_own else "")
            item["mode_note"] = (
                "own = 内核现生成密钥对（`hysteria ech --public-name <幌子域名>`；"
                "实测 v2.12.3 唯一必填就是幌子域名，不需要先有 pem）；"
                "建完把 pem 里的 ECH CONFIGS 作为 configList 给客户端（PCC 会显示并可一键复制）。"
                "不开 ECH 也能连；开了自有 ECH 也不改变 SNI 用途——内层 SNI 仍是真实证书域名、"
                "仍决定证书校验，只是对中间设备不可见。"
                if want_own else
                "这台机器的 kctl 没有 `--ech-mode`/`--ech-public-name`，只能 on|off；"
                "升级内核侧 kctl.sh 后才能选 own/public")
            if not has_mode:
                item["mode_reason"] = _OLD_KCTL_SPECIFIC.format(flag=mode_flag)
            elif not has_pn:
                item["mode_reason"] = _OLD_KCTL_SPECIFIC.format(flag=pn_flag)
            else:
                item["mode_reason"] = ""
        elif field == "congestion":
            values = _enum_from_note(note, flag) or _FLAG_FALLBACK["--congestion"]["values"]
            item["default"] = _str(caps_defaults.get("congestion")) or "未设置（内核默认/自动）"
            item["values"] = values
            item["constraints"] = {"values": values, "profile_flag": "--bbr-profile"}
        elif field == "bbr_profile":
            values = (_enum_from_note(note, flag)
                      or _FLAG_FALLBACK["--bbr-profile"]["values"])
            item["default"] = (_str(caps_defaults.get("bbr_profile"))
                               or "未设置（内核按 standard）")
            item["values"] = values
            # 内核只认 bbr + profile：reno 带 profile → exit 2（kctl.sh:1364-1369）
            item["constraints"] = {"values": values,
                                   "requires": {"congestion": ["bbr"]}}
        fields[field] = item
    return fields


def constraints_for(fields: dict) -> dict:
    """把静态基线 `CREATE_CONSTRAINTS` 按 capabilities 过滤成运行期真值。

    `unsupported_fields` 是前端唯一用来画"不可设置"标记的东西：新 kctl 支持哪个，
    就把它从名单里去掉（旧 kctl 保持原样，不能因为 PCC 升级就假装能填）。
    """
    out = dict(CREATE_CONSTRAINTS)
    out["unsupported_fields"] = [
        key for key in CREATE_CONSTRAINTS["unsupported_fields"]
        if not any(f.get("supported") and f.get("unsupported_key") == key
                   for f in fields.values())
    ]
    return out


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
            "applied_count": 0, "pending_count": 0, "pending_apply": False,
            "server": {"addr": "", "sni": "", "auth_set": False, "source": "", "node": ""},
            "files": {
                "relay_conf": {"path": "", "present": False},
                "server_conf": {"path": "", "present": False},
                "client_config": {"path": "", "present": False,
                                  "tcp_forwarding": 0, "udp_forwarding": 0},
                "unit": {"path": "", "present": False,
                         "active": "", "enabled": ""},
            },
            # 映射增删/下发的写能力（真源 = kctl capabilities；缺就灰按钮 + 原因）
            # + 三步向导的状态机 + 协议/状态字典（前端只画，不在前端再猜一遍）
            "ops": _relay_ops_unknown(),
            "wizard": relay_wizard(None, _relay_ops_unknown()),
            "protos": [{"id": p, "note": RELAY_PROTO_NOTES[p]} for p in RELAY_PROTOS],
            "apply_states": {k: dict(v) for k, v in RELAY_APPLY_STATES.items()},
            "probe_states": {k: dict(v) for k, v in RELAY_PROBE_STATES.items()},
        },
        "shunt": {
            "available": False, "reason": None, "node": "",
            "mode": "", "acl_count": 0, "acl_syntax": "", "rules": [],
            "default_outbound": "", "outbounds": [], "note": "",
        },
        # 「出站与分流」Tab 的展示模型（纯函数 shunt_display 的产物）：
        # 出站清单 + "条件 → 出口"的规则 + 默认出口 + 协议能力清单。
        "egress": shunt_display(None),
        # 建节点表单的可用性 + 默认值 + 校验规则（前端据此置灰按钮/预填表单，
        # 不在前端再抄一份 kctl 的契约与面板的默认值）。
        "create": {
            "available": False, "reason": "尚未查询 kctl 能力",
            "requires_root": True,
            "defaults": CREATE_DEFAULTS,
            # 未查到能力时四个可选字段一律"不可设置"（真值由 create_availability 覆盖）
            "fields": create_option_fields(None),
            "constraints": constraints_for(create_option_fields(None)),
            "notes": [],
        },
        # 防火墙只读探测（"首端口放行了吗"）+ 放行/撤销的写能力与影响预览模板
        "firewall": {
            "available": False, "reason": "尚未探测", "backend": "",
            "backends_active": [], "active": None, "notes": [], "ports_open_count": 0,
            "auto_rules": [], "auto_rules_count": 0, "pcc_auto_table_present": False,
            # 写能力（真源 = kctl capabilities；缺就灰按钮 + 原因）
            "ops": firewall_ops_availability(),
            "cloud_security_group": {
                "required": True, "text": CLOUD_SECURITY_GROUP_NOTE,
                "how": ("去云厂商控制台 → 该实例的「安全组/防火墙」→ 入站规则 → "
                        "放行 UDP <端口>（跳跃区间要整段）；这一步 PCC 做不了，也没有 API 授权。"),
            },
            "backends": dict(FIREWALL_BACKEND_ONELINERS),
            "impact_templates": {b: tpl for b, tpl in FIREWALL_WILL_DO.items()},
            "wont_touch": list(FIREWALL_WONT_TOUCH),
        },
        # 节点启停/删除的写能力（真源 = kctl capabilities，缺能力就灰按钮 + 原因）
        "node_ops": node_ops_availability(),
        "partial": False,
        "partial_fields": [],
        "notes": [],
        "collected_at": int(time.time()),
    }


# =========================================================================== 节点
def _norm_node_firewall(raw) -> dict:
    """kctl `server nodes` 的每节点 `firewall{first_port_open,hop_range_open,backend,auto_rules[]}`。

    没这个块（老 kctl）→ `available=false`，所有判定留 None：PCC 不猜，前端显示 —。
    `auto_rules` 是**带 pcc-auto-<port> 标记**的规则本身（deny 的回收凭据），原样搬运。
    """
    if not isinstance(raw, dict):
        return {"available": False, "first_port_open": None, "hop_range_open": None,
                "backend": "", "auto_rules": [], "auto_rule_count": 0}
    rules = []
    for r in (raw.get("auto_rules") or []):
        if not isinstance(r, dict):
            continue
        rules.append({
            "backend": _str(r.get("backend")),
            "port": _int(r.get("port")),
            "proto": _str(r.get("proto")),
            "v6": bool(r.get("v6")),
            "raw": _str(r.get("raw")),
        })
    fpop = raw.get("first_port_open")
    hrop = raw.get("hop_range_open")
    return {
        "available": bool(raw.get("available", True)),
        "first_port_open": (None if fpop is None else bool(fpop)),
        "hop_range_open": (None if hrop is None else bool(hrop)),
        "backend": _str(raw.get("backend")),
        "auto_rules": rules,
        "auto_rule_count": len(rules),
    }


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
    hop = raw.get("hop") if isinstance(raw.get("hop"), dict) else {}
    # 每节点的防火墙块（真源 = kctl）：新版 `server nodes` 本来就带
    # firewall{first_port_open,hop_range_open,backend,auto_rules[]}（同一次探测亲眼看的值），
    # 先拿它预填；`server firewall` 只在节点没带时补（见 collect 的防火墙段）——
    # 不要把手里已有的真值丢掉，只剩另一条命令可依赖。
    nfw = _norm_node_firewall(raw.get("firewall"))
    node = {
        "name": name,
        "file": _str(raw.get("file")),
        "listen": _str(raw.get("listen")),
        "sni": _str(raw.get("sni")),
        "state": _str(raw.get("state")) or "unknown",
        "active": bool(raw.get("active")),
        "unit": _str(raw.get("unit")),
        "protocol": _str(raw.get("protocol")) or "hysteria2",
        # enabled: 「停着」的两种区别（PCC 的状态徽标靠它）——
        #   inactive + enabled  = 已停止（曾经起来过，跟着机器自启）
        #   inactive + disabled = 未启用（建完从没启动过，开机也不会起来）
        # 老 kctl 没有这个字段 → "unknown"，前端按"未启用"显示但标注来源缺失。
        "enabled": _str(raw.get("enabled")) or "unknown",
        # 证书模式：copy（副本，不跟续期）/ link（直引，跟续期）/ selfsigned / in-place
        "cert": _str(raw.get("cert")),
        "cert_mode": _str(raw.get("cert_mode")),
        "cert_source": _str(raw.get("cert_source")),
        "cert_stale": raw.get("cert_stale"),
        # 防火墙：新版 kctl 的 `server nodes` 每节点自带 firewall{...} → 上面已按它预填；
        # 老 kctl 没有 → 留 None，由 `server firewall` 的探测结果补上（见 collect 的 firewall 段）。
        # None = 没读到（PCC 不猜），True/False = 内核的判定
        "first_port_open": nfw.get("first_port_open"),
        "hop_range_open": nfw.get("hop_range_open"),
        # 每节点的防火墙块（真源 = kctl）：backend/auto_rules[] 决定「放行端口/撤销放行」按钮
        "firewall": nfw,
        # obfs / auth_summary 摘要：只报"有没有设"（kctl 只给这些，不回显口令）；
        # 中继向导「从我的节点导入」用它们展示摘要
        "obfs": {
            "type": _str((raw.get("obfs") or {}).get("type")) if isinstance(raw.get("obfs"), dict) else "",
            "enabled": bool((raw.get("obfs") or {}).get("enabled")) if isinstance(raw.get("obfs"), dict) else False,
            "password_set": bool((raw.get("obfs") or {}).get("password_set")) if isinstance(raw.get("obfs"), dict) else False,
        },
        # 注意键名不是 "auth"：既有安全测试禁止 overview 里出现 `"auth":`（怕带出口令），
        # 这里只放"类型 + 有没有设"，叫 auth_summary 更不容易被误读
        "auth_summary": {
            "type": (_str((raw.get("auth") or {}).get("type")) or "password")
            if isinstance(raw.get("auth"), dict) else "password",
            "password_set": bool((raw.get("auth") or {}).get("password_set"))
            if isinstance(raw.get("auth"), dict) else False,
        },
        # ECH 摘要（configList 不在这里展开：那是客户端要的东西，节点表不需要）
        "ech": {
            "enabled": bool((raw.get("ech") or {}).get("enabled")) if isinstance(raw.get("ech"), dict) else False,
            "public_name": _str((raw.get("ech") or {}).get("public_name")) if isinstance(raw.get("ech"), dict) else "",
            "parse_ok": (raw.get("ech") or {}).get("parse_ok") if isinstance(raw.get("ech"), dict) else None,
        },
        # 端口跳跃（kctl server nodes 的 hop{}）：enabled/range/first_port/range_length。
        # PCC 用它做"端口/区间冲突"校验，也用来在节点表里显示跳跃区间。
        "hop": {
            "enabled": bool(hop.get("enabled")),
            "range": _str(hop.get("range")),
            "first_port": _int(hop.get("first_port")),
            "range_length": _int(hop.get("range_length")),
        },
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
            # listen 是新旧字段的分界：新版 kctl 也叫 local（同值），老 kctl 只有 listen
            "listen": _str(m.get("listen")) or _str(m.get("local")),
            "local": _str(m.get("local")) or _str(m.get("listen")),
            "remote": _str(m.get("remote")),
            "port": _int(m.get("port")),
            "malformed": bool(m.get("malformed")),
            # enabled = 这条映射已写进 client-relay.yaml（真正生效还需单元 active）
            "enabled": bool(m.get("enabled")),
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
        # 与映射表同一套计数（老 kctl 没有就跟 mappings 现算，不编）
        "applied_count": _int(relay.get("applied_count",
                                        sum(1 for m in mappings if m["enabled"]))),
        "pending_count": _int(relay.get("pending_count",
                                        sum(1 for m in mappings if not m["enabled"]))),
        "pending_apply": bool(relay.get("pending_apply",
                                        any(not m["enabled"] for m in mappings))),
        "server": {
            "addr": _str(server.get("addr")),
            "sni": _str(server.get("sni")),
            "auth_set": bool(server.get("auth_set")),
            "source": _str(server.get("source")),
            "node": _str(server.get("node")),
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


# =========================================================================== 中继映射 + 下发（写）
# 用户原话："希望能在 Web 界面上直观使用" —— 但**写文件/重启服务永远在内核那一份实现里**：
#   加/删映射 → `kctl server relay mapping add|remove`（内核校验 + 备份 relay.conf + 原子写）
#   应用     → `kctl server relay apply`（内核渲染配置 + 写单元 + 重启 + 轮询 active + 失败回滚）
# PCC 只做三件事：① 参数先在本机挡一遍（填错了零 kctl 调用）② 能力闸门（kctl 太旧就灰按钮）
# ③ 把内核的结构化结果（含 kernel_error / rolled_back / backup）原样交给前端。
#: 中继映射的两种协议（内核只认这两个）
RELAY_PROTOS = ("tcp", "udp")
RELAY_PROTO_NOTES = {
    "tcp": "目标服务走 TCP（网页 / 面板 / 数据库 / SSH 都是）",
    "udp": "目标服务走 UDP（DNS / NTP / 游戏 / QUIC）；UDP 探测只能证明去程包已发出",
}

#: apply 的状态 → 人话 + 颜色（前端只画，不再自己猜）
RELAY_APPLY_STATES = {
    "OK": {"label": "已生效", "tone": "ok",
           "what": "配置已写好、单元已重启、轮询 is-active 确认 active"},
    "VALIDATION_FAILED": {"label": "配置不完整", "tone": "warn",
                          "what": "渲染不了客户端配置（没有映射 / 中继服务端信息不齐）"},
    "BACKUP_FAILED": {"label": "备份失败，已拒绝写入", "tone": "bad",
                      "what": "写前备份失败，一个字节都没改、服务没重启"},
    "APPLY_FAILED": {"label": "下发失败", "tone": "bad",
                     "what": "第一次下发就起不来，没有上一份配置可回滚"},
    "STOP_FAILED": {"label": "停止失败", "tone": "bad",
                    "what": "0 条映射时应停止中继客户端，但没停下来"},
    "ROLLED_BACK": {"label": "已回滚", "tone": "warn",
                    "what": "下发失败，已用写前备份回滚并确认 active（环境是好的）"},
    "ROLLBACK_FAILED": {"label": "回滚失败", "tone": "bad",
                        "what": "回滚后仍未 active，需要照 message 里的手工命令处理"},
    "MISSING_DEPENDENCY": {"label": "缺依赖", "tone": "bad",
                           "what": "本机没有 systemd 或 kctl 太旧，配置一个字节都没动"},
    "INTERNAL": {"label": "失败", "tone": "bad",
                 "what": "看 kernel_error / log_tail"},
}

#: probe 三态（内核只给 evidence，PCC 负责把"没报错 ≠ 通"讲清楚）
RELAY_PROBE_STATES = {
    "ok": {"label": "通", "tone": "ok", "what": "TCP 三次握手成功，对端在该端口监听且本机可达"},
    "sent_only": {"label": "仅去程已发出", "tone": "warn",
                  "what": "UDP 无连接：包确实发出去了，但对端不监听也不会回包 —— 不能当成通"},
    "unreachable": {"label": "不通", "tone": "bad",
                    "what": "超时 / 被拒 / 解析失败 / 收到 ICMP port unreachable"},
    "error": {"label": "探测失败", "tone": "bad", "what": "探测命令本身失败（参数/权限/缺依赖）"},
}

#: 能力清单里这四条决定"能不能在 Web 里改映射/应用"
_RELAY_OPS_KEYS = {
    "mapping_list": "server.relay.mapping.list",
    "mapping_add": "server.relay.mapping.add",
    "mapping_remove": "server.relay.mapping.remove",
    "apply": "server.relay.apply",
}

#: 本地监听 / 远端地址的解析（端口或 host:port；IPv6 用 [::1]:443）
RELAY_ADDR_RE = re.compile(r"^\[?([A-Za-z0-9._:-]+)\]?:(\d{1,5})$")
RELAY_PORT_RE = re.compile(r"^\d{1,5}$")


def relay_write_capability() -> str:
    """中继写命令要的能力名：中继是**客户端方向**的能力，两种角色各用各的写权限。

    server 角色 = `nodes.manage`（与节点/分流写命令同一把钥匙）；
    client 角色 = `cores.client.edit`（客户端机上改自己的客户端配置/单元）。
    """
    try:
        current = role_mod.current()
    except Exception:                            # noqa: BLE001
        current = ""
    return "cores.client.edit" if current == role_mod.CLIENT else "nodes.manage"


def _relay_ops_unknown(reason: str = "尚未查询 kctl 能力") -> dict:
    return {
        "available": False,
        "reason": reason,
        "requires_root": True,
        "kctl": "",
        "capability": relay_write_capability(),
        "ops": {k: False for k in _RELAY_OPS_KEYS},
        "protos": [{"id": p, "note": RELAY_PROTO_NOTES[p]} for p in RELAY_PROTOS],
        "apply_states": {k: dict(v) for k, v in RELAY_APPLY_STATES.items()},
        "probe_states": {k: dict(v) for k, v in RELAY_PROBE_STATES.items()},
        "notes": [],
    }


def relay_write_availability(caps: dict | None = None) -> dict:
    """能不能在 Web 里改映射/下发，以及**为什么不能**（缺能力就置灰 + 给原因）。

    与 `shunt_write_availability` / `create_availability` 同一口径：拿不到就说拿不到。
    判定顺序：kctl 在不在 → capabilities 里这四条是不是 supported。
    角色闸门在 API 层（`require_capability`），这里只报告属性，不抛异常。
    """
    out = _relay_ops_unknown("")
    out["kctl"] = kernelcli.find_kctl(KERNEL)
    out["notes"] = [
        "加/删映射**只改 relay.conf，不重启**：点「添加/删除」之后必须再点「应用」才生效。",
        "内核会在写 relay.conf / client-relay.yaml / 单元之前先备份到 /tmp/hy2-relay-bak，"
        "备份失败就拒绝写（不会留半截配置）。",
        "「应用」会重启 hysteria-relayclient（断几秒中继流量）；重启后必须轮询到 active 才算成功，"
        "失败自动用写前备份回滚，并把内核 FATAL 原文（kernel_error）带回来。",
        "relay.conf 0 条映射时，「应用」的终态是**已停止**（停掉并 disable 中继客户端），这不是错误。",
        "中继服务端（relay-server.conf：连哪台 HY2、认证、SNI）现在可以在向导第 1 步直接改："
        "`kctl server relay server set`（备份 + 原子写 + 幂等），改完仍要第 3 步「应用」才生效。",
    ]
    if not out["kctl"]:
        out["reason"] = ("未找到 hysteria2 的 kctl.sh（可用 PCC_KERNEL_HYSTERIA2_KCTL 指定路径）；"
                         "没有它 PCC 不会绕开内核自己去写 relay.conf / 重启中继单元，"
                         "所以这台机器上没法在 Web 里改中继")
        return out
    if caps is None:
        caps = kernelcli.capabilities(KERNEL)
    if caps is None:
        out["reason"] = ("读不到 kctl.sh 的能力清单：要么这台机器的 kctl.sh 太旧（不认 `--json`），"
                         "要么它还没有中继写命令。为了不瞎写配置，这里先禁用（升级到带 "
                         "`server relay mapping add|remove` + `server relay apply` 的 kctl.sh 后刷新即可）")
        return out
    cmds = caps.get("commands") or {}
    missing: list[str] = []
    for key, cap_key in _RELAY_OPS_KEYS.items():
        supported = bool((cmds.get(cap_key) or {}).get("supported"))
        out["ops"][key] = supported
        if not supported:
            missing.append(cap_key)
    if missing:
        first = cmds.get(missing[0]) or {}
        out["reason"] = (
            first.get("reason")
            or f"这台机器上的 kctl.sh 缺少中继写命令：{' / '.join(missing)}"
               "（capabilities 里不是 supported）；升级内核侧的 kctl.sh 后刷新即可，"
               "PCC 不会绕开它自己写配置/重启服务")
        return out
    out["available"] = True
    return out


# ---------------------------------------------------------------- 参数校验（零 kctl 调用）
def _relay_local(raw) -> tuple[str, int, str]:
    """`8080` / `127.0.0.1:8080` / `[::1]:8080` → (host, port, 错误)。"""
    s = _str(raw).strip()
    if not s:
        return "", 0, "缺少「本地端口」：填一个本机想监听的端口（如 8080）"
    if RELAY_PORT_RE.match(s):
        port = int(s)
        if not (1 <= port <= 65535):
            return "", 0, f"本地端口要在 1-65535 之间，收到 {s!r}"
        return "127.0.0.1", port, ""
    m = RELAY_ADDR_RE.match(s)
    if not m:
        return "", 0, (f"「本地端口」格式不对：{s!r}。可以只填端口（8080），"
                       "也可以填 host:port（127.0.0.1:8080 / 0.0.0.0:8080）")
    host, port = m.group(1), int(m.group(2))
    if not (1 <= port <= 65535):
        return "", 0, f"本地端口要在 1-65535 之间，收到 {port}"
    return host, port, ""


def _relay_remote(raw_host=None, raw_port=None, raw=None) -> tuple[str, int, str]:
    """`host:port`（或 host + port 两个字段）→ (host, port, 错误)。"""
    host = _str(raw_host).strip()
    port_raw = _str(raw_port).strip()
    if host and port_raw:
        if not RELAY_PORT_RE.match(port_raw):
            return "", 0, f"远端端口要是数字，收到 {port_raw!r}"
        port = int(port_raw)
        if not (1 <= port <= 65535):
            return "", 0, f"远端端口要在 1-65535 之间，收到 {port}"
        if ":" in host and not RELAY_ADDR_RE.match(f"{host}:{port}"):
            return "", 0, f"远端地址非法：{host!r}"
        return host, port, ""
    s = _str(raw).strip()
    if not s:
        return "", 0, ("缺少「远端地址」：填**从服务端视角看**的可达目标，"
                       "例如 127.0.0.1:22（服务端自己）或 10.0.0.6:80（服务端内网）")
    m = RELAY_ADDR_RE.match(s)
    if not m:
        return "", 0, (f"「远端地址」必须是 host:port（从**服务端**看的地址）：{s!r}。"
                       "最容易错的是把本机地址当成远端 —— 127.0.0.1 指服务端自己")
    host, port = m.group(1), int(m.group(2))
    if not (1 <= port <= 65535):
        return "", 0, f"远端端口要在 1-65535 之间，收到 {port}"
    return host, port, ""


def validate_relay_mapping_add(body: dict) -> tuple[dict, list[str]]:
    """加映射的参数校验（与 kctl `--local/--remote/--proto` 同规则，先在本机挡）。"""
    values = {"local": "", "remote": "", "proto": "tcp", "host": "", "port": 0}
    errors: list[str] = []
    host, port, err = _relay_local(body.get("local") if body.get("local") is not None
                                   else body.get("listen"))
    if err:
        errors.append(err)
    else:
        local = f"[{host}]:{port}" if ":" in host and not host.startswith("[") else f"{host}:{port}"
        values.update({"local": local, "host": host, "port": port})
    rhost, rport, rerr = _relay_remote(body.get("remote_host"), body.get("remote_port"),
                                       body.get("remote"))
    if rerr:
        errors.append(rerr)
    else:
        values["remote"] = f"[{rhost}]:{rport}" if ":" in rhost and not rhost.startswith("[") \
            else f"{rhost}:{rport}"
    proto = (_str(body.get("proto")) or "tcp").strip().lower()
    if proto not in RELAY_PROTOS:
        errors.append(f"协议只支持 tcp / udp（收到 {proto!r}）；目标服务走 TCP 就选 tcp")
    else:
        values["proto"] = proto
    return values, errors


def validate_relay_mapping_remove(body: dict) -> tuple[dict, list[str]]:
    """删映射：`--index N` 与 `--local P` 二选一（同时给等于没删清哪条）。"""
    values = {"index": 0, "local": ""}
    errors: list[str] = []
    raw_index = body.get("index")
    raw_local = body.get("local")
    has_index = raw_index not in (None, "")
    has_local = raw_local not in (None, "")
    if has_index == has_local:
        errors.append("要么按编号删（index），要么按本地端口删（local），二选一")
        return values, errors
    if has_index:
        try:
            index = int(str(raw_index).strip())
        except (TypeError, ValueError):
            errors.append(f"编号要是整数，收到 {raw_index!r}")
            return values, errors
        if index < 1:
            errors.append(f"编号从 1 开始，收到 {index}")
            return values, errors
        values["index"] = index
        return values, errors
    host, port, err = _relay_local(raw_local)
    if err:
        errors.append(err.replace("本地端口", "本地端口").replace("缺少「", "缺少「"))
        return values, errors
    values["local"] = f"{host}:{port}"
    values["port"] = port
    return values, errors


def validate_relay_apply(body: dict) -> tuple[dict, list[str]]:
    """apply 没有必填参数（配置来自 relay.conf / relay-server.conf）；只挡未知字段。"""
    values = {"note": ""}
    errors: list[str] = []
    for key in ("local", "remote", "index"):
        if body.get(key) not in (None, ""):
            errors.append(f"「应用」不接受 {key}：映射请先在「映射表」里加/删，再点应用")
    return values, errors


def validate_relay_probe(body: dict) -> tuple[dict, list[str]]:
    """探测远端可达性：host+port（或 remote=host:port）+ proto。"""
    values = {"host": "", "port": 0, "proto": "tcp", "remote": ""}
    errors: list[str] = []
    host, port, err = _relay_remote(body.get("host"), body.get("port"), body.get("remote"))
    if err:
        errors.append(err.replace("「远端地址」", "「探测目标」"))
    else:
        values.update({"host": host, "port": port,
                       "remote": f"{host}:{port}"})
    proto = (_str(body.get("proto")) or "tcp").strip().lower()
    if proto not in RELAY_PROTOS:
        errors.append(f"探测协议只支持 tcp / udp（收到 {proto!r}）")
    else:
        values["proto"] = proto
    return values, errors


# ---------------------------------------------------------------- 正常化（内核 payload → 前端模型）
def _relay_mapping_item(raw) -> dict:
    if not isinstance(raw, dict):
        return {}
    return {
        "index": _int(raw.get("index")),
        "line": _int(raw.get("line")),
        "local": _str(raw.get("local")) or _str(raw.get("listen")),
        "remote": _str(raw.get("remote")),
        "proto": _str(raw.get("proto")),
        "port": _int(raw.get("port")),
        "enabled": bool(raw.get("enabled")),
        "malformed": bool(raw.get("malformed")),
    }


def relay_mapping_view(data: dict) -> dict:
    """`kctl server relay mapping list` 的 data → 前端「映射表」用的模型。"""
    data = data if isinstance(data, dict) else {}
    mappings = [_relay_mapping_item(m) for m in (data.get("mappings") or [])]
    mappings = [m for m in mappings if m]
    srv = data.get("server") if isinstance(data.get("server"), dict) else {}
    svc = data.get("service") if isinstance(data.get("service"), dict) else {}
    out = {
        "available": True,
        "reason": None,
        "conf_file": _str(data.get("conf_file")),
        "present": bool(data.get("present")),
        "count": _int(data.get("count")) or len(mappings),
        "applied_count": _int(data.get("applied_count")),
        "pending_count": _int(data.get("pending_count")),
        "pending_apply": bool(data.get("pending_apply")),
        "mappings": mappings,
        "server": {
            "addr": _str(srv.get("addr")),
            "sni": _str(srv.get("sni")),
            "auth_set": bool(srv.get("auth_set")),
            "source": _str(srv.get("source")),
        },
        "service": {
            "unit": _str(svc.get("unit")),
            "unit_file": _str(svc.get("unit_file")),
            "unit_file_present": bool(svc.get("unit_file_present")),
            "active": _str(svc.get("active")) or "unknown",
            "enabled": _str(svc.get("enabled")) or "unknown",
        },
    }
    return out


def _relay_add_payload(data: dict, values: dict, args: list[str]) -> dict:
    data = data if isinstance(data, dict) else {}
    mapping = _relay_mapping_item(data.get("mapping"))
    added = bool(data.get("added"))
    out = {
        "ok": True,
        "added": added,
        "dup": bool(data.get("dup")) or not added,
        "index": _int(data.get("index")) or mapping.get("index", 0),
        "count": _int(data.get("count")),
        "mapping": mapping,
        "local": _str(data.get("local")) or values.get("local", ""),
        "remote": _str(data.get("remote")) or values.get("remote", ""),
        "proto": _str(data.get("proto")) or values.get("proto", "tcp"),
        "conf_file": _str(data.get("conf_file")),
        "backup": _str(data.get("backup")),
        "message": _str(data.get("message")) or ("已添加映射" if added else "这条映射已经存在（幂等）"),
        "applied": False,
        "apply_hint": ("还没生效：点「应用」后中继客户端才会按新映射重启"
                       if added else "无变化（没有重复写入）；如未生效点「应用」即可"),
        "command": ["server", "relay", "mapping", "add"] + args,
    }
    return out


def _relay_remove_payload(data: dict, values: dict, args: list[str]) -> dict:
    data = data if isinstance(data, dict) else {}
    mapping = _relay_mapping_item(data.get("mapping"))
    out = {
        "ok": True,
        "removed": bool(data.get("removed", True)),
        "index": _int(data.get("index")) or mapping.get("index", 0),
        "count": _int(data.get("count")),
        "mapping": mapping,
        "conf_file": _str(data.get("conf_file")),
        "backup": _str(data.get("backup")),
        "message": _str(data.get("message")) or "已删除映射",
        "applied": False,
        "apply_hint": "还没生效：点「应用」后中继客户端才会重启（删完最后一条时 apply 会停掉它）",
        "command": ["server", "relay", "mapping", "remove"] + args,
    }
    return out


def _relay_apply_payload(data: dict, args: list[str]) -> dict:
    """apply 的结果 → 三态模型（成功 / 已回滚 / 失败），字段名与内核一致。"""
    data = data if isinstance(data, dict) else {}
    code = _str(data.get("code")) or "INTERNAL"
    label = RELAY_APPLY_STATES.get(code) or {"label": code, "tone": "bad", "what": ""}
    gen_raw = data.get("generated") if isinstance(data.get("generated"), dict) else {}
    generated = {
        "written": bool(gen_raw.get("written")),
        "path": _str(gen_raw.get("path")),
        "tcp": _int(gen_raw.get("tcp")),
        "udp": _int(gen_raw.get("udp")),
        "server": _str(gen_raw.get("server")),
        "hop": _str(gen_raw.get("hop")),
        "obfs": bool(gen_raw.get("obfs")),
        "ech": bool(gen_raw.get("ech")),
        "socks5": bool(gen_raw.get("socks5")),
        "bytes": _int(gen_raw.get("bytes")),
        "sha256": _str(gen_raw.get("sha256")),
    }
    svc_raw = data.get("service") if isinstance(data.get("service"), dict) else {}
    service = {
        "unit": _str(svc_raw.get("unit")),
        "unit_file": _str(svc_raw.get("unit_file")),
        "active": _str(svc_raw.get("active")) or "unknown",
        "enabled": _str(svc_raw.get("enabled")) or "unknown",
    }
    backup = _str(data.get("backup"))
    conf_file = _str(data.get("conf_file"))
    manual = (f"cp {backup} {conf_file} && systemctl restart {service['unit']}"
              if (backup and conf_file and service["unit"]) else "")
    applied = bool(data.get("applied"))
    restarted = bool(data.get("restarted"))
    rolled_back = bool(data.get("rolled_back"))
    ok = bool(data.get("ok"))
    state = ("applied" if ok and applied and restarted
             else "stopped" if ok and bool(data.get("stopped"))
             else "rolled_back" if rolled_back
             else "failed")
    return {
        "ok": ok,
        "code": code,
        "state": state,
        "state_label": label["label"],
        "state_tone": label["tone"],
        "state_what": label["what"],
        "message": _str(data.get("message")),
        "applied": applied,
        "restarted": restarted,
        "stopped": bool(data.get("stopped")),
        "rolled_back": rolled_back,
        "final_state": _str(data.get("final_state")) or "unknown",
        "generated": generated,
        "service": service,
        "conf_file": conf_file,
        "backup": backup,
        "failed_config_backup": _str(data.get("failed_config_backup")),
        "kernel_error": _str(data.get("kernel_error")),
        "log_tail": [str(x) for x in (data.get("log_tail") or [])][-20:],
        "manual_command": manual,
        "command": ["server", "relay", "apply"] + args,
    }


def _relay_probe_payload(data: dict, values: dict, code: str) -> dict:
    data = data if isinstance(data, dict) else {}
    reachable = data.get("reachable")
    evidence = _str(data.get("evidence"))
    if evidence == "udp_sent_only" or (reachable is None and evidence.startswith("udp")):
        state = "sent_only"
    elif reachable is True:
        state = "ok"
    elif reachable is False:
        state = "unreachable"
    else:
        state = "error" if code not in ("OK", "") else "sent_only"
    label = RELAY_PROBE_STATES.get(state) or RELAY_PROBE_STATES["error"]
    return {
        "ok": True,                     # 请求本身跑成功了（"不通"也是一种结果）
        "state": state,
        "state_label": label["label"],
        "state_tone": label["tone"],
        "state_what": label["what"],
        "reachable": reachable,
        "sent": bool(data.get("sent")),
        "evidence": evidence,
        "elapsed_ms": _int(data.get("elapsed_ms")),
        "host": _str(data.get("host")) or values.get("host", ""),
        "port": _int(data.get("port")) or values.get("port", 0),
        "proto": _str(data.get("proto")) or values.get("proto", "tcp"),
        "note": _str(data.get("note")),
        "error": _str(data.get("error")),
        "kernel_code": code,
        "command": ["server", "relay", "probe", "--host", values.get("host", ""),
                    "--port", str(values.get("port", "")), "--proto", values.get("proto", "tcp")],
    }


def _merge_relay_server_truth(relay: dict, partial_fields: list[str] | None = None) -> dict:
    """用 `server relay server show` 的输出去覆盖 `relay list` 的 server 块（唯一真相）。

    为什么必须这样：`relay-server.conf` 不存在时，`relay list` 会回退到本机 default 节点，
    给出 `addr/auth_set/sni`（真机实测：`auth_set:true` 但机器上根本没有这个文件）。
    把回退值当"用户配置"会得到自相矛盾的结论（"有认证但地址没设置"）。

    规则：
      * `server relay server show` 能跑 → **文件是否存在、addr/auth_set/sni 全以 show 为准**；
      * `relay list` 只继续负责映射与单元状态（保留在 `server_from_list` 里备查）；
      * 两者不一致 → 以 show 为准，并把差异写进 `server_conflict`（向导 notes 会显示）；
      * 老 kctl 没有 show → 如实退回 relay list 的口径，并标注来源，不假装是 show 的值。
    """
    relay = relay if isinstance(relay, dict) else {}
    server = relay.get("server") if isinstance(relay.get("server"), dict) else {}
    relay["server_from_list"] = dict(server)
    relay["server_source"] = "relay_list"
    relay.setdefault("server_conflict", [])
    relay.setdefault("server_notes", [])
    ops = relay_server_availability()
    if not (ops.get("ops") or {}).get("show"):
        relay["server_notes"].append(
            "这台机器的 kctl 没有 `server relay server show`：第 1 步只能退回 "
            "`relay list` 的口径（可能含本机 default 节点的回退值），升级内核后以 show 为准。")
        return relay
    try:
        data = kernelcli.data(KERNEL, "server", "relay", "server", "show", timeout=30)
    except kernelcli.CliError as e:
        relay["server_notes"].append(
            f"读不到 relay-server.conf（{e.code}）：第 1 步暂时退回 relay list 的口径，"
            "不排除含 default 节点的回退值。")
        if partial_fields is not None and e.code not in ("UNSUPPORTED", "INVALID_ARGUMENT"):
            partial_fields.append(f"relay.server: {e.code}")
        return relay
    show = relay_server_payload(data, ops)
    truth = {
        "present": show["present"],
        "addr": show["addr"],
        "sni": show["sni"],
        "auth_set": show["auth_set"],
        "node": show["node"],
        "source": "relay-server.conf" if show["present"] else "local_default",
        "conf_file": show["conf_file"],
        "fallback": show["fallback"],
        "ready": show["ready"],
        "pending_apply": show["pending_apply"],
        "pending_apply_source": show.get("pending_apply_source", ""),
        "server_source": "relay_server_show",
    }
    conflicts: list[str] = []
    for key, label in (("addr", "地址"), ("auth_set", "认证是否已设置"),
                       ("sni", "SNI"), ("source", "来源")):
        if key in server and server.get(key) != truth.get(key):
            conflicts.append(
                f"{label}：relay list 说 {server.get(key)!r}，"
                f"relay server show 说 {truth.get(key)!r}（以 show 为准）")
    relay["server"] = {**server, **truth}
    relay["server_source"] = "relay_server_show"
    relay["server_conflict"] = conflicts
    return relay


def relay_wizard(relay: dict | None, ops: dict | None = None) -> dict:
    """「三步向导」的状态机（纯函数，测试直接喂不同 payload 断言步骤状态）。

    步骤：1 中继服务端 → 2 映射表 → 3 应用。
    状态：done（该步完成）/ warn（能继续但有隐患）/ todo（还没做）/ blocked（缺前置条件）。
    `current_step` = 第一个没完成的步骤（1-3；4 = 三步都完成）。
    """
    relay = relay if isinstance(relay, dict) else {}
    ops = ops if isinstance(ops, dict) else {}
    srv = relay.get("server") if isinstance(relay.get("server"), dict) else {}
    mappings = relay.get("mappings") if isinstance(relay.get("mappings"), list) else []
    files = relay.get("files") if isinstance(relay.get("files"), dict) else {}
    unit = files.get("unit") if isinstance(files.get("unit"), dict) else {}
    active = _str(unit.get("active")) or "unknown"
    addr = _str(srv.get("addr"))
    auth_set = bool(srv.get("auth_set"))
    source = _str(srv.get("source"))
    # relay-server.conf 到底在不在：**只认 `relay server show` 的 present**
    # （`relay list` 的 server 块在文件不存在时会回退到本机 default 节点，那不是用户配的）。
    # None = 这台机器的 kctl 没有 show（老版本）→ 只能退回 relay list 的口径，并如实说明。
    present = srv.get("present") if isinstance(srv.get("present"), bool) else None
    server_source = _str(srv.get("server_source"))
    source_text = {"relay-server.conf": "来自 relay-server.conf",
                   "local_default": "没有 relay-server.conf，回退到本机 default 节点"}.get(
                       source, source or "来源未知")
    if present is False:
        source_text = "还没有 relay-server.conf（下面是对照值，不是你配的）"
    elif present is True and server_source == "relay_server_show":
        source_text = "来自 relay-server.conf（relay server show）"
    writable = bool(ops.get("available"))
    write_reason = _str(ops.get("reason"))

    # ---- 第 1 步：中继服务端（可直接在本页表单里改；写 = POST relay/server）
    if present is False:
        # 文件不存在 = 没配过。**不能**把 relay list 的 fallback 值当"已配好"：
        # 那会让用户以为"只差地址"，实际 apply 会因配置不完整被内核拒绝。
        step1 = {"id": "server", "index": 1, "label": "中继服务端", "status": "blocked",
                 "detail": "还没有 relay-server.conf：现在展示的地址/认证是回退值，不是你配的",
                 "blocked_reason": (
                     "在下面的「编辑中继服务端」表单里填地址 + 认证 + SNI（或选一个"
                     "「从我的节点导入」让内核自己抄），点「保存」写进 relay-server.conf，"
                     "再回第 3 步点「应用」生效。"
                     "也可以继续在终端面板 `2 → 9 → 5` 里操作。")}
    elif addr and auth_set:
        step1 = {"id": "server", "index": 1, "label": "中继服务端", "status": "done",
                 "detail": f"当前生效：{addr}（{source_text}）",
                 "blocked_reason": ""}
    elif addr or auth_set:
        step1 = {"id": "server", "index": 1, "label": "中继服务端", "status": "warn",
                 "detail": ("有地址但认证没设置" if addr else "有认证但地址没设置")
                 + f"（{source_text}）：apply 会因配置不完整被拒绝",
                 "blocked_reason": ""}
    else:
        step1 = {"id": "server", "index": 1, "label": "中继服务端", "status": "blocked",
                 "detail": "还没有「连哪台 HY2、用什么认证」",
                 "blocked_reason": (
                     "在下面的「编辑中继服务端」表单里填地址 + 认证 + SNI（或选一个"
                     "「从我的节点导入」让内核自己抄），点「保存」写进 relay-server.conf 后"
                     "回到本页；再回第 3 步点「应用」生效。"
                     "也可以继续在终端面板 `2 → 9 → 5` 里操作。")}

    # ---- 第 2 步：映射表
    if not mappings:
        step2 = {"id": "mapping", "index": 2, "label": "映射表", "status": "todo",
                 "detail": "还没有映射：至少加一条「本地端口 → 服务端视角的远端地址」",
                 "blocked_reason": "" if writable else write_reason}
    else:
        pending = [m for m in mappings if isinstance(m, dict) and not m.get("enabled")]
        step2 = {"id": "mapping", "index": 2, "label": "映射表",
                 "status": "done",
                 "detail": (f"{len(mappings)} 条映射"
                            + (f"，其中 {len(pending)} 条还没应用" if pending else "，都已写入配置")),
                 "blocked_reason": ""}

    # ---- 第 3 步：应用
    applied_all = bool(mappings) and all(
        isinstance(m, dict) and m.get("enabled") for m in mappings)
    if not mappings:
        step3 = {"id": "apply", "index": 3, "label": "应用", "status": "todo",
                 "detail": "没有映射可应用；0 条映射时点「应用」= 停止中继客户端",
                 "blocked_reason": "" if writable else write_reason}
    elif not applied_all:
        step3 = {"id": "apply", "index": 3, "label": "应用", "status": "todo",
                 "detail": "有映射还没写进 client-relay.yaml：点「应用」才会生效",
                 "blocked_reason": "" if writable else write_reason}
    elif active == "active":
        step3 = {"id": "apply", "index": 3, "label": "应用", "status": "done",
                 "detail": f"已生效：中继客户端 active，{len(mappings)} 条映射在跑",
                 "blocked_reason": ""}
    else:
        step3 = {"id": "apply", "index": 3, "label": "应用", "status": "warn",
                 "detail": (f"配置已写入，但中继客户端现在是 {active}"
                            "（删空映射后 apply 会停掉它；否则请点「应用」并看 kernel_error）"),
                 "blocked_reason": ""}

    steps = [step1, step2, step3]
    current = next((s["index"] for s in steps if s["status"] != "done"), 4)
    # 能 apply 的前提：写能力 + 有映射 + **relay-server.conf 真的有可用值**。
    # present=false 时哪怕 relay list 的 fallback 看着"有地址有认证"，也不许放行：
    # 那台机器上压根没这个文件，apply 必被内核拒。
    server_ready = (present is not False) and bool(addr) and auth_set
    can_apply = writable and bool(mappings) and server_ready
    if not writable:
        apply_block = write_reason
    elif present is False:
        apply_block = ("第 1 步还没完成：这台机器没有 relay-server.conf（relay list 里的值是"
                       "回退值）；先在表单里保存一次再应用")
    elif not addr or not auth_set:
        apply_block = "第 1 步还没完成：中继服务端信息不齐，apply 会被内核拒绝"
    elif not mappings:
        apply_block = "没有映射：先在第 2 段加一条（0 条映射时应用=停止中继客户端）"
    else:
        apply_block = ""
    # 两份来源打架时：以 show 为准，并把差异如实记下来（不装作没看见）。
    notes = [str(x) for x in (relay.get("server_conflict") or [])][:6]
    if present is None:
        notes.append("这台机器的 kctl 没有 `server relay server show`：第 1 步只能退回 "
                     "`relay list` 的口径（可能含 default 节点的回退值），升级内核后以 show 为准。")
    return {
        "steps": steps,
        "current_step": current,
        "completed": current == 4,
        "can_apply": can_apply,
        "apply_blocked_reason": apply_block,
        "writable": writable,
        "write_reason": write_reason,
        "server_source": server_source or ("relay_list" if present is None else "relay_server_show"),
        "server_present": present,
        "server_conflict": [str(x) for x in (relay.get("server_conflict") or [])],
        "notes": notes,
        "topology": {
            "text": "你的电脑 ──(HY2 隧道)──> <服务端> ──> <目标地址>",
            "note": ("远端地址以**服务端视角**填写：127.0.0.1:22 是服务端自己的 22 端口，"
                     "10.0.0.6:80 是服务端内网里的机器。本地端口才是你自己电脑上要监听的那个。"),
        },
    }


def relay_mapping_list() -> dict:
    """读映射明细（`kctl server relay mapping list`，只读）。"""
    data = kernelcli.data(KERNEL, "server", "relay", "mapping", "list", timeout=30)
    return relay_mapping_view(data)


def relay_mapping_add(values: dict) -> dict:
    """加一条映射（**唯一写路径** = kctl；内核对引擎校验 + 备份 + 原子写 relay.conf）。"""
    local = _str(values.get("local"))
    remote = _str(values.get("remote"))
    proto = _str(values.get("proto")) or "tcp"
    args = ["--local", local, "--remote", remote, "--proto", proto]
    doc = kernelcli.call(KERNEL, "server", "relay", "mapping", "add", *args, timeout=60)
    data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
    payload = _relay_add_payload(data, values, args)
    payload["kctl"] = {"code": _str(doc.get("code")) or "OK",
                       "message": _str(doc.get("message")),
                       "duration_ms": _int(doc.get("_duration_ms"))}
    return payload


def relay_mapping_remove(values: dict) -> dict:
    """删一条映射（按编号或本地端口）。"""
    if values.get("index"):
        args = ["--index", str(values["index"])]
    else:
        local = _str(values.get("local"))
        port = local.rsplit(":", 1)[-1] if ":" in local else local
        args = ["--local", port]
    doc = kernelcli.call(KERNEL, "server", "relay", "mapping", "remove", *args, timeout=60)
    data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
    payload = _relay_remove_payload(data, values, args)
    payload["kctl"] = {"code": _str(doc.get("code")) or "OK",
                       "message": _str(doc.get("message")),
                       "duration_ms": _int(doc.get("_duration_ms"))}
    return payload


def relay_apply(values: dict) -> dict:
    """应用（唯一会重启中继客户端的路径）：生成配置 → 写单元 → 重启 → 轮询 active → 失败回滚。"""
    args: list[str] = []
    doc = kernelcli.call(KERNEL, "server", "relay", "apply", *args, timeout=180)
    data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
    payload = _relay_apply_payload(data, args)
    payload["kctl"] = {"code": _str(doc.get("code")) or "OK",
                       "message": _str(doc.get("message")),
                       "duration_ms": _int(doc.get("_duration_ms"))}
    return payload


def relay_probe(values: dict) -> dict:
    """探测「从服务端看」的目标可达性（只读：只发探测包/建连接）。

    "不通"不是异常：内核回 `UNREACHABLE`/exit 1，这里翻译成 `state=unreachable` 的**正常结果**
    （探测确实跑完了，结论是不通）。参数错/缺依赖才会抛 CliError。
    """
    host = _str(values.get("host"))
    port = int(_int(values.get("port")))
    proto = _str(values.get("proto")) or "tcp"
    args = ["--host", host, "--port", str(port), "--proto", proto]
    try:
        doc = kernelcli.call(KERNEL, "server", "relay", "probe", *args, timeout=30)
    except kernelcli.CliError as e:              # noqa: PERF203 - 只有 UNREACHABLE 是真结论
        if e.code == "UNREACHABLE":
            data = e.detail if isinstance(e.detail, dict) else {}
            payload = _relay_probe_payload(data, values, e.code)
            payload["message"] = e.message
            return payload
        raise
    data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
    payload = _relay_probe_payload(data, values, _str(doc.get("code")) or "OK")
    payload["message"] = _str(doc.get("message"))
    return payload


# =============================================== 中继客户端配置（给"你的电脑"跑的那份）
# 用户原话（决定了这一节的全部形状）：
#   "我在我的感觉中，就是选一个节点，然后再选择一个 IP 和端口；或者我直接丢给你一个节点……
#    它是不是会生成一个新的客户端配置？我是不是还要有，就相当于多了一个新的节点？"
#
# **要纠正的认知**：中继不是"给客户端 App 新增一个节点"，而是生成一份**转发客户端配置**
# （`client-relay.yaml`）：在你电脑上跑一个独立的转发进程，它在本机开一个端口，把流量
# 经 HY2 隧道送到"服务端视角"的目标地址。用户多的不是"一个节点"，而是"一个本地端口"。
#
# 这份文件怎么来（唯一口径，PCC 不自己拼整份配置）：
#   * 隧道那一半（server / auth / tls.sni / tls.ech / obfs / transport.udp.hopInterval）
#     **原样**来自 `kctl server node export --format hysteria`（内核唯一实现）；
#   * PCC 只**追加**一段 `tcpForwarding` / `udpForwarding`（就是用户填的「本机端口 → 目标」）；
#   * 全程**只读**：不写任何文件、不重启任何服务、绝不调用 `server relay apply`。
RELAY_CLIENT_FILENAME = "client-relay.yaml"
RELAY_CLIENT_RUN_CMD = "hysteria client -c client-relay.yaml"
#: 能直接粘贴的节点链接协议（其余 scheme 一律明确拒绝，绝不猜）
RELAY_TARGET_URI_SCHEMES = ("hysteria2", "hy2", "socks5", "socks5h", "socks")


def _empty_relay_target() -> dict:
    return {"target": "", "host": "", "port": 0, "scheme": "", "parsed_from": "",
            "note": ""}


def _split_host_port(authority: str) -> tuple[str, int, str]:
    """把 `host:port`（支持 `[::1]:443`）拆开；返回 (host, port, 错误原因)。"""
    raw = _str(authority).strip()
    if not raw:
        return "", 0, "链接里没有主机名"
    host, port_raw = "", ""
    if raw.startswith("["):
        end = raw.find("]")
        if end < 0:
            return "", 0, "IPv6 地址少了右方括号（形如 `[::1]:443`）"
        host = raw[1:end]
        rest = raw[end + 1:]
        if rest.startswith(":"):
            port_raw = rest[1:]
        elif rest:
            return "", 0, "IPv6 地址后面要是 `:端口`（形如 `[::1]:443`）"
    else:
        if ":" in raw:
            host, port_raw = raw.rsplit(":", 1)
        else:
            host = raw
    host = host.strip()
    port_raw = port_raw.strip()
    if not host:
        return "", 0, "地址里没有主机名（要 `host:port`）"
    if not re.match(r"^[A-Za-z0-9._:\-]+$", host):
        return "", 0, "主机名/地址里只能有字母、数字、点、短横线、冒号（不要带 http:// 或路径）"
    if not port_raw:
        # host 仍然返回：hysteria2 链接可能把端口写在 `mport=` 里（见 parse_relay_target）
        return host, 0, "地址里没有端口号（要 `host:port`，例如 127.0.0.1:22）"
    if not port_raw.isdigit():
        return "", 0, f"端口必须是数字（收到 {port_raw!r}）"
    port = int(port_raw)
    if port < 1 or port > 65535:
        return "", 0, f"端口要 1-65535（收到 {port}）"
    return host, port, ""


def parse_relay_target(raw) -> tuple[dict, list[str]]:
    """把用户粘贴的东西解析成「中继目标」= `host:port`（**服务端视角**）。

    接受两种写法：
      * 直接写 `host:port`（`127.0.0.1:22` / `10.0.0.6:80` / `[::1]:443`）；
      * 直接粘贴一个**节点链接**：`hysteria2://auth@host:port/?...` 或
        `socks5://user:pass@host:port`，自动取出 `host:port`。

    链接里的 auth / SNI / obfs / path / query 全部**忽略**——中继只把字节流搬到这个端口，
    不解析对面的认证。解析失败一律给出**具体原因**（不猜、不静默换成别的地址）。
    """
    out = _empty_relay_target()
    text = _str(raw).strip()
    if not text:
        return out, ["先填一个要访问的地址：`host:port`（例如 127.0.0.1:22），"
                     "或直接粘贴一个节点链接（hysteria2://… / socks5://…）"]

    m = re.match(r"^([A-Za-z][A-Za-z0-9+.\-]*)://", text)
    if m:
        scheme = m.group(1).lower()
        if scheme not in RELAY_TARGET_URI_SCHEMES:
            return out, [f"只认 `hysteria2://` 或 `socks5://` 链接（收到 `{scheme}://`）："
                         "这里要的是中继**要访问的目标地址**，不是网页地址"]
        rest = text[m.end():]
        cut = len(rest)
        for ch in ("/", "?", "#"):
            i = rest.find(ch)
            if i >= 0:
                cut = min(cut, i)
        authority = rest[:cut]
        query = ""
        qm = re.search(r"[?&][^#]*", rest)
        if qm:
            query = qm.group(0)
        if "@" in authority:
            authority = authority.rsplit("@", 1)[1]
        host, port, why = _split_host_port(authority)
        if not port and scheme in ("hysteria2", "hy2"):
            # 端口跳跃链接常把端口写在 `mport=59860-59875` 里（取区间第一个）
            mm = re.search(r"[?&]mport=(\d{1,5})", query)
            if mm:
                port = int(mm.group(1))
                if host:
                    why = ""
        if why:
            if "没有端口" in why:
                return out, ["这个链接里没有端口号（应该是 `hysteria2://…@主机:端口`）："
                             "没有端口就没法确定要转发到哪"]
            return out, [why]
        target = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
        return {"target": target, "host": host, "port": port, "scheme": scheme,
                "parsed_from": "uri",
                "note": (f"已从 `{scheme}://` 链接里解析出目标 `{target}`——"
                         "链接自带的 auth / SNI / obfs 用不到：中继只把字节流搬到这个端口，"
                         "不解析对面的认证。")}, []

    host, port, why = _split_host_port(text)
    if why:
        return out, [f"地址要写成 `host:port`（例如 127.0.0.1:22），不要带 http:// 或路径：{why}"]
    target = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
    return {"target": target, "host": host, "port": port, "scheme": "",
            "parsed_from": "host:port", "note": ""}, []


def validate_relay_client_config(body: dict) -> tuple[dict, list[str]]:
    """「生成转发客户端配置」的参数校验（零 kctl 调用：填错了一次都不调）。"""
    errors: list[str] = []
    node = _str(body.get("node") or body.get("name"))
    if not node:
        errors.append("先选一个节点（「用哪个节点连出去」下拉）")
    elif not NODE_NAME_RE.match(node):
        errors.append(f"节点名不合法（要求 {NODE_NAME_RE.pattern}）：{node!r}")
    target, target_errors = parse_relay_target(
        body.get("target") or body.get("remote") or body.get("uri"))
    errors.extend(target_errors)
    proto = _str(body.get("proto")) or "tcp"
    if proto not in RELAY_PROTOS:
        errors.append(f"协议只支持 tcp / udp（收到 {proto!r}）")
    local_raw = body.get("local_port")
    local_port = 0                       # 0 = 让内核挑一个当前空闲端口
    if local_raw not in (None, "", 0, "0"):
        try:
            local_port = int(local_raw)
        except (TypeError, ValueError):
            local_port = -1
        if local_port < 1 or local_port > 65535:
            errors.append(f"「本机端口」要 1-65535 的整数（收到 {local_raw!r}）")
    return {**target, "node": node, "proto": proto, "local_port": local_port,
            "reveal": bool(body.get("reveal"))}, errors


def render_relay_forwarding(proto: str, local_addr: str, remote: str) -> str:
    """追加到 `client-relay.yaml` 末尾的 forwarding 段（PCC 只写这一段）。

    形状与内核 `relay_render_client_config` 一致（`tcpForwarding[].listen/remote`；
    `udpForwarding` 多一个 `timeout`，内核模板写 20s）。
    """
    proto = proto if proto in RELAY_PROTOS else "tcp"
    head = ("# ---- 中继转发（PCC 追加；隧道那一半原样来自 "
            "`kctl server node export`） ----\n"
            f"# 在你电脑上访问 {local_addr} 就等于访问 {remote}"
            "（目标地址以**服务器**视角填写）\n")
    if proto == "udp":
        return (head + "udpForwarding:\n"
                f"  - listen: {local_addr}\n    remote: {remote}\n    timeout: 20s\n")
    return head + "tcpForwarding:\n" + f"  - listen: {local_addr}\n    remote: {remote}\n"


def relay_client_config(values: dict) -> dict:
    """生成「在你电脑上跑」的转发客户端配置（**只读**：不写盘、不重启、不 apply）。

    1. `kctl server node export --name N --format hysteria [--reveal]` → 隧道那一半；
    2. 没给本机端口 → `kctl server ports free` 让内核挑一个（只读探测，不是 bind）；
    3. PCC 只在末尾追加 forwarding 段，返回文本 + 字节数 + sha256。
    """
    node = _str(values.get("node"))
    proto = _str(values.get("proto")) or "tcp"
    target = _str(values.get("target"))
    # 直接调用 / 老调用方也要挡住：目标统一走同一个解析器（`hysteria2://…` 会先变成 host:port）
    parsed, perr = parse_relay_target(target)
    if perr:
        raise kernelcli.CliError(KERNEL, "INVALID_ARGUMENT", "；".join(perr))
    target = parsed["target"]
    reveal = bool(values.get("reveal"))
    local_port = _int(values.get("local_port"))
    ops = export_availability()
    if not ops["ops"]["export"]:
        raise kernelcli.CliError(KERNEL, "UNSUPPORTED",
                                 ops["reason"] or "这台机器的 kctl 不支持 `server node export`")
    port_source = "input"
    if not local_port:
        free = find_free_ports(1, None, None, "both")
        local_port = _int(free.get("start"))
        port_source = "kernel_ports_free"
        if not local_port:
            raise kernelcli.CliError(KERNEL, "CONFLICT",
                                     "内核没给出空闲端口：请自己填一个 10000 以上的本机端口")
    local_addr = f"127.0.0.1:{local_port}"

    args = ["--name", node, "--format", "hysteria"]
    if reveal:
        args.append("--reveal")
    doc = kernelcli.call(KERNEL, "server", "node", "export", *args, timeout=60)
    data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
    fmts = data.get("formats") if isinstance(data.get("formats"), dict) else {}
    hy = fmts.get("hysteria") if isinstance(fmts.get("hysteria"), dict) else {}
    base = _str(hy.get("config"))
    if not base:
        raise kernelcli.CliError(
            KERNEL, "INVALID_ARGUMENT",
            "内核没有返回 hysteria 格式的客户端配置（kctl 版本旧？）")
    masked = bool(data.get("masked"))
    scrubbed: list[str] = []
    if masked:
        # 内核可能只在 config 里脱敏、却把真口令留在 share_url 里（已知坑）：
        # 这里只取 config，所以再兜底把真口令从 config 里抹掉。
        secrets: list[str] = []
        secrets.extend(_share_url_secrets(_str(data.get("share_url"))))
        for f in fmts.values():
            if isinstance(f, dict):
                secrets.extend(_share_url_secrets(_str(f.get("share_url"))))
        secrets = list(dict.fromkeys(secrets))
        base, hits = _scrub_secrets(base, secrets)
        if hits:
            scrubbed.append("hysteria")

    config = base.rstrip("\n") + "\n\n" + render_relay_forwarding(
        proto, local_addr, target)

    tls = data.get("tls") if isinstance(data.get("tls"), dict) else {}
    ech = tls.get("ech") if isinstance(tls.get("ech"), dict) else {}
    obfs = data.get("obfs") if isinstance(data.get("obfs"), dict) else {}
    hop = data.get("hop") if isinstance(data.get("hop"), dict) else {}
    server_host = _str(data.get("host"))
    port_spec = _str(data.get("port_spec")) or str(_int(data.get("port")))
    tunnel = {
        "server": f"{server_host}:{port_spec}" if server_host else "",
        "sni": _str(tls.get("sni")),
        "obfs": _str(obfs.get("type")) if obfs.get("enabled") else "",
        "ech": bool(ech.get("enabled")),
        "hop": _str(hop.get("range")) if hop.get("enabled") else "",
    }

    warnings: list[str] = []
    notes: list[str] = [
        "隧道那一半（server / auth / tls / obfs / ECH / 端口跳跃）**原样**来自 "
        "`kctl server node export --format hysteria`；PCC 只追加了末尾这一段 forwarding。",
        f"在你电脑上运行 `{RELAY_CLIENT_RUN_CMD}`，然后访问 `{local_addr}` 就等于访问 "
        f"`{target}`（目标地址是**服务器视角**的）。",
        "**不是给客户端 App 新增一个节点**，它是一个独立的转发进程：客户端里不会多出节点，"
        "多的只是这一个本地端口。",
        "目标自己的认证（目标端口本身也是 HY2/socks 时才有）不在这里填：中继只搬字节流，"
        "由你连本地端口时用的应用自己提供。",
    ]
    if masked:
        warnings.append(
            "这份配置里的 auth / obfs 口令是**脱敏前缀**（`***` 或 `前缀…`），不能直接跑；"
            "勾选「包含完整凭据」（管理员，会写审计）后重新生成。")
    if reveal:
        notes.append("本次带了 `--reveal`：配置里是**完整凭据**（等同密码），别外发。")
    if port_source == "kernel_ports_free":
        warnings.append(
            f"本机端口 {local_port} 是让内核只读探测出来的**这台机器**当前空闲端口；"
            "如果这份配置要在**别的电脑**上跑，请自己确认那个端口在那台电脑上空闲。")
    if proto == "udp":
        warnings.append("UDP 转发（udpForwarding）需要目标侧配合，成功率取决于链路；"
                        "内核模板按 timeout: 20s 回收会话。")
    if hop.get("enabled"):
        warnings.append(f"端口跳跃区间 {tunnel['hop']} 已随节点原样写进配置"
                        "（`transport.udp.hopInterval`）。")
    warnings.append(
        "内核导出的配置里还自带 `socks5: 127.0.0.1:1080` 与 `http: 127.0.0.1:8080` "
        "两个本地监听（原样保留）；这两个端口在你电脑上被占时 hysteria 会启动失败——"
        "删掉那两段即可，不影响 forwarding。")

    return {
        "ok": True,
        "node": node,
        "target": target,
        "target_host": _str(values.get("host")),
        "target_port": _int(values.get("port")),
        "proto": proto,
        "local_port": local_port,
        "local_addr": local_addr,
        "local_port_source": port_source,
        "config": config,
        "filename": RELAY_CLIENT_FILENAME,
        "command": RELAY_CLIENT_RUN_CMD,
        "bytes": len(config.encode("utf-8")),
        "sha256": hashlib.sha256(config.encode("utf-8")).hexdigest(),
        "contains_credentials": not masked,
        "masked": masked,
        "credentials_scrubbed_in": scrubbed,
        "tunnel": tunnel,
        "warnings": warnings,
        "notes": notes,
        "kctl": {"args": args, "code": "OK"},
    }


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


# =========================================================================== 出站协议能力（调研结论的唯一代码真源）
#: 用户问的是"这个内核支持什么协议出口"。答案**不是猜的**，是把内核自己的实现
#: 逐行核对出来的（证据随每一行标注，测试也按这份清单钉住）：
#:
#:   * `hy2-panel-b.sh:2999-3000` 注释原文："出站类型: direct / socks5 / http
#:     (官方协议; 无 HY2-native 出站, 想链 HY2 时用 socks5 接下游 HY2 client)"
#:   * `hy2-panel-b.sh:3010-3011` 菜单只有两项写入口：「2. 添加 socks5 出站」「3. 添加 http 出站」
#:   * `hy2-panel-b.sh:3054 shunt_add_outbound "$nf" socks5|http`：函数体只处理这两类，
#:     socks5 写 `socks5: {addr, username?, password?}`，http 写 `http: {url}`
#:     （注释 `3065` 的 http 示例：`http://user:pass@1.2.3.4:8080`）
#:   * `docs/FEATURES.zh.md` §3.16 原文："内核支持三种：`direct`（直连）、`socks5`、`http`
#:     （`https` 也行，但不支持 UDP）"，并明确"本项目**没有 HY2 原生出站**"
#:
#: 所以 `direct` 是内置出口（不需要写一条 outbounds 也生效），面板能**新增**的只有
#: socks5 / http 两种；**没有** vmess / vless / trojan / shadowsocks / hysteria2 等出站。
SHUNT_OUTBOUND_TYPES = ("direct", "socks5", "http")
#: 面板 `shunt_add_outbound` 能新增的两类（也是 Web 里唯一可能做得成的两类）
SHUNT_WRITABLE_TYPES = ("socks5", "http")
#: 内核**不支持**的出站类型（列出来是为了让界面能直说"没有"，而不是让用户去试）
SHUNT_UNSUPPORTED_TYPES = (
    "vmess", "vless", "trojan", "shadowsocks", "ss", "ssr", "hysteria", "hysteria2",
    "hy2", "tuic", "wireguard", "snell", "mieru", "anytls", "juicity",
)

#: 出站类型 → 中文说明（前端直接显示，不在前端再写一份）
OUTBOUND_TYPE_LABEL = {
    "direct": "直连（内置出口，不写也生效）",
    "socks5": "SOCKS5 代理（可带用户名/密码，支持 TCP+UDP）",
    "http": "HTTP 代理（URL 里写账号密码，**不支持 UDP**）",
}

#: 【历史记录 · 已被内核侧的写命令取代】这段是 PCC 2.1 第一期「只读」时留下的判断与
#: 内核缺口清单。内核后来补齐了四条非交互写命令（`kctl.sh` 的
#: `_kctl_cmd_shunt_outbound_add / _kctl_cmd_shunt_rule_add / _kctl_cmd_shunt_rule_delete /
#: _kctl_cmd_shunt_apply`，真机实测通过），所以 Web 现在**有**写入口了。
#:
#: ⚠️ 运行期判断"能不能写"一律看 `shunt_write_availability()` /
#: `shunt_display()["ops"]`，**不要**读这里的 `available`——它刻意保持 False，
#: 是"当时为什么只读"的存档，不是当前状态：
#:   * 测试把这段钉成"内核缺什么、我们如实说了"的凭据（`tests/test_hy2_egress.py`）；
#:   * 旧前端（≤ 2.1.0）仍会读 `egress.write`，删掉会让它白屏。
EGRESS_WRITE = {
    "available": False,
    "historical": True,
    "superseded_by": "ops",
    "reason": (
        "面板加出站/规则是**纯交互**流程：`hy2-panel-b.sh:3054 shunt_add_outbound` 逐项 "
        "`read -r`（名称 → 地址/URL → 账号 → 密码），没有 argv 入口；kctl 侧只有 "
        "`server shunt show` 这一条只读命令（`kctl.sh:1072-1077`，写操作回 "
        "INVALID_ARGUMENT），PCC 又不自己改 `/etc/hysteria/*.yaml`。"
        "所以第一期只做只读展示，不在 Web 里造一条会写内核配置的通路。"
        "（历史记录：以上缺口已由内核侧补齐，现在的写入口见 `ops`。）"
    ),
    "blocked_by": [
        "kctl 没有写命令（只有 `server shunt show`）",
        "面板写入口是逐项 read，无法非交互调用",
        "写完成必须重启该节点（`shunt_apply`，`hy2-panel-b.sh:3159-3168`），且分流编辑**没有**自动备份",
    ],
    "kernel_requirement": (
        "内核侧补一条非交互写命令即可：`kctl server shunt add-outbound|add-rule|del-rule "
        "--name N … --json`（自带 ACL 语法校验 + apply/回滚），PCC 就能把上面这张表做成表单。"
    ),
}

#: =========================================================================== 分流写操作
#: 内核侧**已经具备**写能力（真机实测通过），PCC 只做**透传**，一个字节都不自己写：
#:   kctl server shunt outbound add --name N --tag T --type socks5|http --addr H --port P
#:                                  [--user U] [--pass P]
#:   kctl server shunt rule add     --name N --match domain|keyword|ip|regexp \
#:                                  --value EXPR --outbound TAG|direct|reject
#:   kctl server shunt rule delete  --name N (--index I | --value EXPR)
#:   kctl server shunt apply        --name N [--backup BAK]
#: 三条硬边界（与只读那三条配套，缺一不可）：
#:   1. **不写 yaml**：写/备份/静态校验/内核预检/重启/回滚全部在内核那一份实现里
#:      （`hy2-panel-b.sh` 的 `shunt_*_core`，kctl 与原生菜单同一个实现）。
#:   2. **写与应用分开**：写命令回 `applied:false`，前端必须提示"已写入，尚未生效"，
#:      再单独调 `apply`。用户要能"先看再应用"。
#:   3. **口令只回 has_pass**：argv 回显里 `--pass` 打码，`data` 里只透传 `has_pass`。
#:
#: 出站名（tag）字符集是**真机事故**换来的硬约束：hysteria 的 ACL 解析器只认 Go 的 `\w`
#: = `[0-9A-Za-z_]`，名字里带 `-` `.` `@` `:` 空格 `/` `+` 或中文 → 内核 FATAL
#: `invalid config: ... invalid syntax`，节点直接起不来。所以：
#:   * 内核（面板 `shunt_tag_check` + kctl `_kctl_shunt_tag_msg`）是第一道闸；
#:   * PCC 后端 `validate_outbound` 用**逐字相同**的规则再拦一次（**零 kctl 调用**）；
#:   * PCC 前端 `web/src/lib/hy2ShuntForm.ts` 用同一条正则做**实时**校验并给人话解释。
OUTBOUND_TAG_RE = re.compile(r"^[0-9A-Za-z_]{1,32}$")
OUTBOUND_TAG_MAX = 32
#: 错误文案里要原样出现的那句人话（前端/后端/测试共用同一份措辞）
OUTBOUND_TAG_DESC = "字母 A-Z a-z、数字 0-9、下划线 _"
OUTBOUND_TAG_WHY = ("hysteria 的 ACL 解析器只认字母数字下划线（Go 的 \\w）："
                    "连字符 -、点 .、@、冒号 :、空格、斜杠 /、加号 +、中文都会被内核"
                    "拒成 `invalid syntax`，节点会直接起不来")
#: 内核内建出口名：**不能**作为新出站名，但规则里可以直接引用（kctl 的 allow_builtin=1）
OUTBOUND_BUILTIN = ("direct", "reject", "default")
RULE_OUTBOUND_BUILTIN = ("direct", "reject")

#: `kctl server shunt rule add --match` 只认这四种（面板菜单支持更多，kctl 的契约是这四种；
#: 见 `kctl.sh` `_kctl_cmd_shunt_rule_add` 的 case 分支）
RULE_MATCH_TYPES = ("domain", "keyword", "ip", "regexp")
#: 每种匹配器 → 一句说明 + 例子（前端下拉直接显示这一份，不另写）
RULE_MATCH_LABEL = {
    "domain": {
        "label": "domain（域名后缀）",
        "what": "按域名后缀匹配，子域也算命中",
        "example": "gpt.com → 命中 gpt.com 与 api.gpt.com",
    },
    "keyword": {
        "label": "keyword（关键词包含）",
        "what": "域名/地址里包含这段字面文本就命中",
        "example": "openai → 命中 api.openai.com、openai.org",
    },
    "ip": {
        "label": "ip（IP / 网段）",
        "what": "按目标 IP 或 CIDR 网段匹配（不做域名解析）",
        "example": "10.0.0.0/8 或 1.2.3.4",
    },
    "regexp": {
        "label": "regexp（正则）",
        "what": "写 Go 正则，最灵活也最容易写错（内核加载时才报错）",
        "example": "^ads\\.(x|y)$",
    },
}

#: apply 的**五态**（内核 `shunt_apply_core` 的状态机，`hy2-panel-b.sh:3727-3736`）。
#: 前端按这张表渲染：成功 / 已回滚 / 回滚失败，其余两态归"没生效"。
SHUNT_APPLY_STATES = {
    "OK": {"tone": "ok", "label": "已生效",
           "what": "重启了该节点并轮询确认 active"},
    "VALIDATION_FAILED": {"tone": "bad", "label": "静态校验没过",
                          "what": "配置没通过面板的静态校验，**没有重启**（生产文件未改）"},
    "PREFLIGHT_FAILED": {"tone": "bad", "label": "内核预检没过",
                         "what": "内核拿候选副本真解析一遍就失败了；生产文件未改、未重启"},
    "RESTART_FAILED": {"tone": "bad", "label": "重启失败且无备份可回滚",
                       "what": "重启后没看到 active，也没有可回滚的备份 → 要人工修"},
    "ROLLED_BACK": {"tone": "warn", "label": "已回滚",
                    "what": "新配置起不来，已用写前备份回滚并确认 active（线上恢复旧配置）"},
    "ROLLBACK_FAILED": {"tone": "bad", "label": "回滚失败",
                        "what": "回滚后节点仍未 active → 按给出的手工命令处理"},
}

#: 写操作的能力开关（真源 = kctl 的 capabilities，不是我们猜的）
_SHUNT_OPS_KEYS = {
    "outbound_add": "server.shunt.outbound.add",
    "rule_add": "server.shunt.rule.add",
    "rule_delete": "server.shunt.rule.delete",
    "apply": "server.shunt.apply",
}

#: 给前端的表单约束（前端不写死这些字符串：正则、字符集说明、匹配器清单都从这里取）
SHUNT_OPS_CONSTRAINTS = {
    "node_re": NODE_NAME_RE.pattern,
    "tag_re": OUTBOUND_TAG_RE.pattern,
    "tag_max": OUTBOUND_TAG_MAX,
    "tag_desc": OUTBOUND_TAG_DESC,
    "tag_why": OUTBOUND_TAG_WHY,
    "tag_builtin_taken": list(OUTBOUND_BUILTIN),
    "rule_builtin_outbounds": list(RULE_OUTBOUND_BUILTIN),
    "types": list(SHUNT_WRITABLE_TYPES),
    "type_labels": {k: OUTBOUND_TYPE_LABEL[k] for k in SHUNT_WRITABLE_TYPES},
    "match_types": list(RULE_MATCH_TYPES),
    "match_labels": {k: dict(v) for k, v in RULE_MATCH_LABEL.items()},
    "port_min": 1,
    "port_max": 65535,
}


#: =========================================================================== 节点启停 / 删除
#: 用户实测反馈的原话：
#:   1. "我尝试创建了一个，创建成功了，但它是停止的状态，为什么？"
#:      → 建节点**故意不启动**（先看再动：端口/证书有问题时能先看配置，而不是一建就炸），
#:        所以刚建完一定是「未启用」；要它跑起来必须显式启动。
#:   2. "节点里面没有，而是在『节点与中继』里面有这个东西" → 本模块的节点列表就是磁盘真相，
#:        现在「节点」Tab 直接渲染它（不再两处各一张表）。
#: 写入口只有一条：`kctl server node start|stop|restart|delete`，PCC 不碰 systemd、不写 yaml。
NODE_ACTIONS = ("start", "stop", "restart")
NODE_ACTION_LABELS = {"start": "启动", "stop": "停止", "restart": "重启", "delete": "删除"}

#: 内核启停状态机的 code → 三态展示（与 shunt apply 的 `SHUNT_APPLY_STATES` 同一套口吻）。
#: 前两态是内核现在真的会回的；`ROLLED_BACK`/`ROLLBACK_FAILED` 是**共用状态机**里
#: 回滚分支的码（节点启停不改配置、没有可回滚的东西，所以目前不会出现，但一旦内核
#: 加了"失败自动回滚"就必须能被如实呈现，不能默认按"失败"糊过去）。
NODE_ACTION_STATES = {
    "OK": {"tone": "ok", "label": "已生效", "rollback": False,
           "what": "内核已执行并确认到目标状态（final_state 是它亲眼看到的）"},
    "START_FAILED": {"tone": "bad", "label": "启动失败", "rollback": False,
                     "what": "启动后没稳定在 active；内核原文（kernel_error）就是根因"},
    "RESTART_FAILED": {"tone": "bad", "label": "重启失败", "rollback": False,
                       "what": "重启后没稳定在 active；看 kernel_error / log_tail"},
    "STOP_FAILED": {"tone": "bad", "label": "停止失败", "rollback": False,
                    "what": "停止后仍是 active；多半有别的进程/单元在抢"},
    "ROLLED_BACK": {"tone": "warn", "label": "已回滚", "rollback": True,
                    "what": "操作失败后内核已回滚到操作前状态并确认可用"},
    "ROLLBACK_FAILED": {"tone": "bad", "label": "回滚失败", "rollback": True,
                        "what": "回滚后仍未恢复可用 → 按 message 里的手工命令处理"},
}

def node_ops_availability() -> dict:
    """启停/重启/删除能不能在 Web 里点，以及为什么不能。

    真源是 kctl 的 `capabilities`（`server.node.start|stop|restart|delete`），
    **不是**我们猜"应该支持"。老 kctl 没有这几条命令 → supported=false + reason，
    前端把按钮置灰并显示原因（用户明确要求：缺能力时按钮灰掉 + 说清为什么）。
    """
    caps = kernelcli.capabilities(KERNEL) or {}
    cmds = caps.get("commands") or {}
    out: dict[str, dict] = {}
    for action, label in (("start", "启动"), ("stop", "停止"),
                          ("restart", "重启"), ("delete", "删除")):
        key = f"server.node.{action}"
        cmd = cmds.get(key) if isinstance(cmds, dict) else None
        item = cmd if isinstance(cmd, dict) else {}
        ok = bool(item.get("supported"))
        reason = ""
        if not ok:
            reason = _str(item.get("reason")) or (
                f"这台机器上的 kctl.sh 没有 `{key}`（内核版本旧，升级 hysteria2-core 后才有）")
        out[action] = {
            "supported": ok, "key": key, "label": label,
            "root_required": bool(item.get("root_required", True)),
            "restarts_service": action in ("start", "stop", "restart"),
            "reason": reason,
            "note": _str(item.get("note")),
        }
    supported_actions = [a for a in NODE_ACTIONS if out[a]["supported"]]
    all_ok = len(supported_actions) == len(NODE_ACTIONS)
    return {
        "available": all_ok,
        "reason": "" if all_ok else (
            "这台机器上的 kctl.sh 缺少启停能力："
            + "；".join(f"{out[a]['label']}：{out[a]['reason']}" for a in NODE_ACTIONS if not out[a]["supported"])),
        "actions": out,
        "supported_actions": supported_actions,
        "states": {k: dict(v) for k, v in NODE_ACTION_STATES.items()},
        "kctl": kernelcli.find_kctl(KERNEL),
        "notes": [
            "启停是 systemd 操作（kctl 转交面板 node_ctl_core）：success 判据是轮询 is-active，"
            "不是 systemctl 的返回码 —— 进程起来就死也能被抓住。",
            "停止会立刻断掉该节点上的所有在线连接；删除会同时删掉配置/证书/ECH 密钥"
            "（先备份到 /tmp/hy2-node-del-bak）。",
        ],
    }


def validate_node_action(body: dict) -> tuple[dict, list[str]]:
    """启停请求的参数校验（不通过就**不调 kctl**）。"""
    errors: list[str] = []
    action = _str(body.get("action")).strip().lower()
    node = _str(body.get("node")).strip().lower()
    if action not in NODE_ACTIONS:
        errors.append(f"action 只能是 {'/'.join(NODE_ACTIONS)}（收到 {action or '空'}）")
    if not node:
        errors.append("缺少 node（节点名）")
    elif not NODE_NAME_RE.match(node):
        errors.append(f"节点名不合法（要求 {NODE_NAME_RE.pattern}）：{node!r}")
    return {"action": action, "node": node}, errors


def _node_action_payload(data: dict, action: str, node: str) -> dict:
    """把内核启停 payload 收敛成前端要的结构（**只搬运，不改写**）。"""
    code = _str(data.get("code")) or ("OK" if data.get("ok") else "INTERNAL")
    state = NODE_ACTION_STATES.get(code) or (
        NODE_ACTION_STATES["OK"] if data.get("ok") else
        {"tone": "bad", "label": "失败", "rollback": False, "what": "内核返回了未知 code"})
    log_tail = data.get("log_tail") if isinstance(data.get("log_tail"), list) else []
    return {
        "ok": bool(data.get("ok")),
        "action": action or _str(data.get("action")),
        "action_label": NODE_ACTION_LABELS.get(action, action),
        "state": code,
        "state_label": state["label"],
        "state_tone": state["tone"],
        "rollback": bool(state["rollback"]),
        "state_what": state["what"],
        "node": node or _str(data.get("name")),
        "unit": _str(data.get("unit")),
        "file": _str(data.get("file")),
        "changed": bool(data.get("changed")),
        "previous_state": _str(data.get("previous_state")),
        "final_state": _str(data.get("final_state")),
        "enabled": _str(data.get("enabled")),
        "kernel_error": _str(data.get("kernel_error")),
        "message": _str(data.get("message")),
        "log_tail": [str(x) for x in log_tail][-20:],
        # 三态判定给前端直接用，省得它在那边再猜一遍
        "is_ok": bool(data.get("ok")),
        "is_rolled_back": code in ("ROLLED_BACK", "ROLLBACK_FAILED"),
        "is_failed": (not bool(data.get("ok"))) and code not in ("ROLLED_BACK", "ROLLBACK_FAILED"),
    }


def node_action(values: dict) -> dict:
    """调 `kctl server node start|stop|restart --name N`（唯一写路径）。

    成功/失败都返回同一结构（失败由 api 层翻成 HTTP 状态 + 原样透出 kernel_error），
    这样前端"三态"只用一套字段。
    """
    action = values["action"]
    node = values["node"]
    doc = kernelcli.call(KERNEL, "server", "node", action, "--name", node, timeout=90)
    data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
    payload = _node_action_payload(data, action, node)
    payload["kctl"] = {"code": _str(doc.get("code")) or "OK",
                       "message": _str(doc.get("message")),
                       "duration_ms": _int(doc.get("_duration_ms"))}
    payload["command"] = ["server", "node", action, "--name", node]
    return payload


def validate_node_delete(body: dict) -> tuple[dict, list[str]]:
    """删节点的参数校验（`confirm: "DELETE"` 是护栏，缺了不发请求）。"""
    errors: list[str] = []
    node = _str(body.get("node")).strip().lower()
    confirm = _str(body.get("confirm")).strip()
    if not node:
        errors.append("缺少 node（节点名）")
    elif not NODE_NAME_RE.match(node):
        errors.append(f"节点名不合法（要求 {NODE_NAME_RE.pattern}）：{node!r}")
    elif node == "default":
        errors.append("default 节点不通过 PCC 删除（它是整机默认节点，走内核卸载流程）")
    if confirm != "DELETE":
        errors.append('删除是不可逆操作，必须带 confirm="DELETE"')
    return {"node": node, "confirm": confirm}, errors


def node_delete(values: dict) -> dict:
    """调 `kctl server node delete --name N`（幂等；内核先备份再删）。"""
    node = values["node"]
    doc = kernelcli.call(KERNEL, "server", "node", "delete", "--name", node, timeout=90)
    data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
    removed = bool(data.get("removed"))
    backup = _str(data.get("backup"))
    return {
        "ok": True,
        "node": node,
        "removed": removed,
        "already_gone": not removed,
        "backup": backup,
        "backup_dir": _str(data.get("backup_dir")) or "/tmp/hy2-node-del-bak",
        "removed_paths": [str(x) for x in (data.get("removed_paths") or [])],
        "unit": _str(data.get("unit")),
        "message": ("节点已删除（配置/证书/ECH 密钥已备份）" if removed
                    else "节点本来就不存在（幂等，没做任何改动）"),
        "kctl": {"code": _str(doc.get("code")) or "OK",
                 "message": _str(doc.get("message")),
                 "duration_ms": _int(doc.get("_duration_ms"))},
        "command": ["server", "node", "delete", "--name", node],
    }


#: =========================================================================== 端口放行 / 撤销放行
#: 用户原话："你做的这个启动放行我很喜欢，但是它没有自动去开放端口。有什么好的方法吗？"
#: 所以「节点」Tab 里 `first_port_open=false` 的那一行不再是静态提示，而是「放行端口」按钮：
#:   点开 → 影响预览（会调哪个后端/加什么规则/不会动什么/云安全组改不到）→ 执行 → 三态
#:   撤销 = `server firewall deny`，只删 `pcc-auto-<port>` 标记的规则。
#: 三条硬边界（与建节点/启停同一套）：
#:   * 唯一写路径是 `kctl server firewall allow|deny`，PCC 不碰 ufw/nft/iptables 命令；
#:   * 能力缺失（老 kctl / client 角色）→ 按钮置灰 + 原因，不假装能点；
#:   * 内核原文（applied/skipped/failed/notes）原样透出，不换成一句"失败了"。
FIREWALL_ACTIONS = ("allow", "deny")
FIREWALL_ACTION_LABELS = {"allow": "放行端口", "deny": "撤销放行"}

#: 内核会回的 code → 三态展示（前端只画，不再猜）
FIREWALL_STATES = {
    "OK": {"tone": "ok", "label": "已生效", "partial": False,
           "what": "内核已写规则并复查到（ufw status / nft list / iptables -S 再看了一遍）"},
    "PARTIAL_APPLY": {"tone": "warn", "label": "部分后端成功", "partial": True,
                      "what": "有的后端写进去了、有的失败：applied 是成功的，failed 是失败的（内核原文）"},
    "NOT_VERIFIED": {"tone": "warn", "label": "复查未通过", "partial": True,
                     "what": "命令返回成功，但复查看不到规则 —— 按内核 message 处理（如 nft 独立表被别的表 drop 盖住）"},
    "APPLY_FAILED": {"tone": "bad", "label": "失败", "partial": False,
                     "what": "所有后端都失败；failed[].error 是内核原文"},
    "NO_FIREWALL": {"tone": "warn", "label": "没有主机防火墙", "partial": False,
                    "what": "没检测到 ufw/nftables/iptables：本机可能本来就不拦，或拦截在云安全组那一层"},
    "PERMISSION": {"tone": "bad", "label": "需要 root", "partial": False,
                   "what": "改防火墙要 root；用 root 跑 PCC 服务（或 sudo）"},
    "INVALID_ARGUMENT": {"tone": "bad", "label": "参数被拒", "partial": False,
                         "what": "参数不对（比如传了端口区间 —— 宿主侧只需首端口）"},
}

#: ⚠️ 这条必须在每一次「放行端口」里都出现（云安全组在主机之外，PCC/kctl 都改不到）
CLOUD_SECURITY_GROUP_NOTE = (
    "云安全组 / NAT 网关在主机之外：PCC 与 kctl 都改不到。这里只放行**本机**防火墙；"
    "云控制台（安全组 / 防火墙策略）必须你自己放行 —— 端口跳跃要放行**整段 UDP**，"
    "宿主侧只需首端口（内核 PREROUTING 就把其它端口 REDIRECT 到首端口）")

#: 内核 `server firewall` 的 notes 里属于「云厂商侧策略 / 公网可达性」的那几条。
#: 界面**不展示**（2026-12 产品决定：那是服务器服务商的控制台策略，不属于本机可用性；
#: 反复提醒只会让人觉得"有一个黄色的，看起来不舒服"）。原文保留在
#: `firewall.diagnostic_notes` 里，诊断/JSON 照旧可查。
_EXTERNAL_FIREWALL_NOTE_KEYS = ("云安全组", "NAT 网关", "整段")


def _is_external_firewall_note(text: str) -> bool:
    """这条 note 是不是「主机之外」的提醒（云厂商策略 / 公网可达性）。"""
    return any(k in (text or "") for k in _EXTERNAL_FIREWALL_NOTE_KEYS)


def _clean_firewall_note(text: str) -> str:
    """过滤掉主机之外的提醒 → 返回 ""（界面不画），否则原样返回。"""
    return "" if _is_external_firewall_note(text) else (text or "")

#: 三个后端一句话区别（写进 Help；也用于预览里的"会调哪个后端"）
FIREWALL_BACKEND_ONELINERS = {
    "ufw": "ufw：给人类看的 iptables 前端，规则落在 iptables 上；`ufw allow <端口>/<协议> comment ...` 一行搞定，重启后仍然有效。",
    "nftables": "nftables：内核新一代规则引擎，表/链各自独立；PCC 只往**自己的独立表** inet pcc_auto 里加，不碰别人的表链。",
    "iptables": "iptables：老牌规则引擎，`-I INPUT` 插一条 ACCEPT；默认**不持久化**，重启后要重新放行。",
    "multiple": "multiple：ufw 与 nftables 同时被判为生效（常见于 ufw 的 inet filter 命中 'ct state' 的假阳性）；PCC 会在每个生效后端各写一次并逐后端报告。",
    "none": "none：没检测到生效的防火墙后端 —— 端口本来可能就不拦，或者拦截发生在云安全组那一层。",
}

#: 「会做什么」的规则模板（占位符由 firewall_impact 填成真值；**与内核命令逐字对应**）
FIREWALL_WILL_DO = {
    "ufw": "ufw allow {port}/{proto} comment 'pcc-auto-{port} [--comment]'",
    "nftables": ("nft add rule inet pcc_auto input {proto} dport {port} accept "
                 "comment \"pcc-auto-{port}\"（只动独立表 inet pcc_auto）"),
    "iptables": ("iptables -I INPUT 1 -p {proto} --dport {port} "
                 "-m comment --comment 'pcc-auto-{port}' -j ACCEPT"),
}

#: 「绝不会动」的清单（预览里必须原样列出 —— 用户才敢点）
FIREWALL_WONT_TOUCH = [
    "别人的 nft 表/链（ufw 的 ip filter、hysteria 内核自建的 hysteria_* 表、你自己建的表）",
    "iptables 里不是 pcc-auto 标记的规则（包括你手加的 ACCEPT/DROP）",
    "你手加的 ufw 规则（带 catSafety-auto 等别的自动化注释的也不动）",
    "节点配置 / 证书 / 服务：不重启、不改 /etc/hysteria 一个字节",
]


def _fmt_rule(tpl: str, port: int, proto: str) -> str:
    """把模板里的 {port}/{proto} 换成真值（只换这两个，别的一律不动）。"""
    return tpl.replace("{port}", str(_int(port))).replace("{proto}", proto or "udp")


def firewall_ops_availability() -> dict:
    """能不能在 Web 里点「放行端口 / 撤销放行」，以及为什么不能。

    真源是 kctl 的 `capabilities`（`server.firewall.allow|deny`），**不是**我们猜。
    老 kctl 没有这两条命令 → supported=false + reason，前端把按钮置灰并显示原因。
    """
    caps = kernelcli.capabilities(KERNEL) or {}
    cmds = caps.get("commands") or {}
    ops: dict[str, dict] = {}
    for action in FIREWALL_ACTIONS:
        key = f"server.firewall.{action}"
        item = cmds.get(key) if isinstance(cmds, dict) else None
        item = item if isinstance(item, dict) else {}
        ok = bool(item.get("supported"))
        reason = ""
        if not ok:
            reason = _str(item.get("reason")) or (
                f"这台机器上的 kctl.sh 没有 `{key}`（内核版本旧，升级 hysteria2-core 后才有）")
        ops[action] = {
            "supported": ok, "key": key,
            "label": FIREWALL_ACTION_LABELS[action],
            "root_required": bool(item.get("root_required", True)),
            "idempotent": bool(item.get("idempotent", True)),
            "restarts_service": bool(item.get("restarts_service", False)),
            "default_proto": _str((item.get("defaults") or {}).get("proto")) or "udp",
            "reason": reason,
            "note": _str(item.get("note")),
        }
    supported = [a for a in FIREWALL_ACTIONS if ops[a]["supported"]]
    all_ok = len(supported) == len(FIREWALL_ACTIONS)
    return {
        "available": all_ok,
        "reason": "" if all_ok else (
            "这台机器上的 kctl.sh 缺少端口放行能力："
            + "；".join(f"{ops[a]['label']}：{ops[a]['reason']}"
                        for a in FIREWALL_ACTIONS if not ops[a]["supported"])),
        "ops": ops,
        "supported_actions": supported,
        "states": {k: dict(v) for k, v in FIREWALL_STATES.items()},
        "backends": dict(FIREWALL_BACKEND_ONELINERS),
        "cloud_security_group": {
            "required": True,
            "text": CLOUD_SECURITY_GROUP_NOTE,
            "how": ("去云厂商控制台 → 该实例的「安全组/防火墙」→ 入站规则 → "
                    "放行 UDP <端口>（跳跃区间要整段）；这一步 PCC 做不了，也没有 API 授权。"),
        },
        "kctl": kernelcli.find_kctl(KERNEL),
        "notes": [
            "唯一写路径是 `kctl server firewall allow|deny --port P`：PCC 不调 ufw/nft/iptables，"
            "也不改 /etc/hysteria。",
            "放行前内核会把 nft ruleset / ufw status / iptables-save 快照到 "
            "/tmp/pcc-fw-backup/<UTC>-<动作><端口>/，撤错了能照着 meta.json 恢复。",
            "只放行单个端口：端口跳跃的宿主侧只需首端口，云安全组才要整段。",
            CLOUD_SECURITY_GROUP_NOTE,
        ],
    }


def firewall_impact(backend: str, backends_active: list[str], port: int, proto: str,
                    action: str = "allow") -> dict:
    """影响预览（纯函数）：会调哪个后端 / 加什么规则 / **不会**动什么。

    前端在弹窗里原样渲染这一块；allow 与 deny 是同一套模板的两面。
    预览里的规则文本与内核真执行的命令一一对应（不是 PCC 另编一套说法）。
    """
    backends = [b for b in (backends_active or []) if b in FIREWALL_WILL_DO]
    if not backends and backend in FIREWALL_WILL_DO:
        backends = [backend]
    protos = ["udp", "tcp"] if proto == "both" else [proto or "udp"]
    will_do = []
    if action == "allow":
        for b in backends:
            for p in protos:
                will_do.append({"backend": b, "proto": p,
                                "command": _fmt_rule(FIREWALL_WILL_DO[b], port, p)})
    else:
        for b in backends:
            for p in protos:
                will_do.append({"backend": b, "proto": p,
                                "command": _fmt_rule(FIREWALL_DENY_DO[b], port, p)})
    return {
        "action": action,
        "action_label": FIREWALL_ACTION_LABELS.get(action, action),
        "port": _int(port),
        "proto": proto or "udp",
        "protos": protos,
        "backend": backend or "",
        "backends": backends,
        "backend_notes": [FIREWALL_BACKEND_ONELINERS.get(b, "") for b in backends],
        "will_do": will_do,
        "wont_touch": list(FIREWALL_WONT_TOUCH),
        "cloud_security_group": {
            "required": True,
            "text": CLOUD_SECURITY_GROUP_NOTE,
        },
        "rollback": ("kctl.sh server firewall deny --port %d --proto %s"
                     % (_int(port), proto or "udp") if action == "allow" else
                     "kctl.sh server firewall allow --port %d --proto %s"
                     % (_int(port), proto or "udp")),
        "why_single_port": ("宿主侧只需放行跳跃区间的首端口：内核在 PREROUTING(dstnat) 就把其它端口 "
                            "REDIRECT 到首端口，且 nat 早于 filter/INPUT。传区间会被内核拒绝（exit 2）。"),
    }


#: deny 的实际动作（预览用；与内核实现逐字对应）
FIREWALL_DENY_DO = {
    "ufw": "ufw --force delete <带 pcc-auto-{port} 注释的那几条（v4+v6 都删）>",
    "nftables": "nft delete rule inet pcc_auto input handle <带 pcc-auto-{port} 注释的规则>",
    "iptables": ("iptables -D INPUT -p {proto} --dport {port} "
                 "-m comment --comment 'pcc-auto-{port}' -j ACCEPT"),
}


def validate_firewall_op(body: dict) -> tuple[dict, list[str]]:
    """放行/撤销的参数校验（不通过就**一次 kctl 都不调**）。

    body：{node? , port?, proto?} —— node 与 port 至少给一个；给了 node 而没给 port
    时由内核数据（该节点首端口）补齐（见 firewall_resolve_port）。
    """
    errors: list[str] = []
    action = _str(body.get("action")).strip().lower() or "allow"
    if action not in FIREWALL_ACTIONS:
        errors.append(f"action 只能是 {'/'.join(FIREWALL_ACTIONS)}（收到 {action or '空'}）")
    node = _str(body.get("node")).strip().lower()
    if node and not NODE_NAME_RE.match(node):
        errors.append(f"节点名不合法（要求 {NODE_NAME_RE.pattern}）：{node!r}")
    proto = _str(body.get("proto")).strip().lower() or "udp"
    if proto not in ("udp", "tcp", "both"):
        errors.append(f"proto 只能是 udp/tcp/both（收到 {proto or '空'}）")
    raw_port = body.get("port")
    port = 0
    if raw_port not in (None, ""):
        text = _str(raw_port)
        if isinstance(raw_port, str) and ("-" in text or ":" in text):
            errors.append(
                f"只接受单个端口（收到 {text!r}）：宿主侧只需放行跳跃区间的**首端口**"
                "（内核 PREROUTING 就把其它端口 REDIRECT 到首端口），传首端口即可；"
                "云安全组要整段，但那要在云控制台开")
        else:
            try:
                port = int(str(raw_port).strip())
            except (TypeError, ValueError):
                errors.append(f"port 必须是整数（收到 {raw_port!r}）")
            else:
                if not 1 <= port <= 65535:
                    errors.append(f"port 越界（1-65535）：{port}")
    if not node and not port and not errors:
        errors.append("缺少 node 或 port（至少给一个：节点名用来取它的首端口）")
    return {"action": action, "node": node, "port": port, "proto": proto}, errors


def firewall_resolve_port(values: dict) -> tuple[int, str]:
    """确定要放行的端口：显式 port 优先；否则查该节点的首端口。→ (port, error)"""
    if _int(values.get("port")):
        return _int(values["port"]), ""
    node = _str(values.get("node"))
    if not node:
        return 0, "缺少 node 或 port"
    try:
        data = kernelcli.data(KERNEL, "server", "nodes", timeout=30)
    except kernelcli.CliError as e:
        return 0, f"读不到节点 {node} 的端口：{e.code} {e.message}".strip()
    for raw in (data.get("nodes") or []):
        if not isinstance(raw, dict) or _str(raw.get("name")) != node:
            continue
        fw = raw.get("firewall") if isinstance(raw.get("firewall"), dict) else {}
        hop = raw.get("hop") if isinstance(raw.get("hop"), dict) else {}
        port = _int(fw.get("first_port")) or _int(hop.get("first_port"))
        if not port:
            m = re.search(r":(\d+)(?:-(\d+))?$", _str(raw.get("listen")))
            port = int(m.group(1)) if m else 0
        if not port:
            return 0, f"节点 {node} 的 listen 里没有端口（listen={_str(raw.get('listen')) or '空'}）"
        return port, ""
    return 0, f"节点不存在：{node}"


def _firewall_payload(data: dict, action: str, node: str, port: int, proto: str,
                      code: str = "") -> dict:
    """把内核 allow/deny 的 data 收敛成前端三态要的字段（**只搬运，不改写**）。

    `code` 是**外层信封**的 code（`server firewall allow` 的 ok:false 时 data 里也可能没有 code）；
    内核的 `data` 本身从来不带 `ok` 字段，所以这里不能靠 `data["ok"]` 判断成败。
    """
    code = _str(code) or _str(data.get("code")) or "OK"
    state = FIREWALL_STATES.get(code) or {
        "tone": "ok" if code == "OK" else "bad",
        "label": "已生效" if code == "OK" else "失败",
        "partial": False,
        "what": "内核返回了未知 code" if code != "OK" else "",
    }
    applied = data.get("applied") if isinstance(data.get("applied"), list) else []
    skipped = data.get("skipped") if isinstance(data.get("skipped"), list) else []
    failed = data.get("failed") if isinstance(data.get("failed"), list) else []
    verified = data.get("verified") if isinstance(data.get("verified"), dict) else {}
    backends = [str(x) for x in (data.get("backends_active") or [])]
    backend = _str(data.get("backend"))
    # 失败时把内核原文拼成一句（三态里"失败（内核原文）"那一格）
    kernel_error = ""
    if failed:
        kernel_error = "；".join(
            f"{_str(f.get('backend'))}: {_str(f.get('error'))}" for f in failed if isinstance(f, dict))
    ok = code == "OK"
    return {
        "ok": ok,
        "action": action,
        "action_label": FIREWALL_ACTION_LABELS.get(action, action),
        "state": code,
        "state_label": state["label"],
        "state_tone": state["tone"],
        "partial": bool(state.get("partial")) or (bool(applied) and bool(failed)),
        "state_what": state["what"],
        "node": node,
        "port": _int(port) or _int(data.get("port")),
        "proto": proto or _str(data.get("proto")),
        "protos": [str(x) for x in (data.get("protos") or [])],
        "marker": _str(data.get("marker")),
        "backend": backend,
        "backends_active": backends,
        "applied": applied,
        "skipped": skipped,
        "failed": failed,
        "verified": verified,
        "port_open": verified.get("port_open"),
        "owned": verified.get("owned"),
        "still_allowed_by_others": verified.get("still_allowed_by_others"),
        "changed": bool(data.get("changed")),
        "backup": _str(data.get("backup")),
        "rollback_hint": _str(data.get("rollback_hint")),
        "cloud_security_group": {"required": True, "text": CLOUD_SECURITY_GROUP_NOTE},
        "notes": [str(x) for x in (data.get("notes") or [])][:12],
        "scope": _str(data.get("scope")),
        "kernel_error": kernel_error or (_str(data.get("message")) if not ok else ""),
        "message": _str(data.get("message")),
        # 三态判定给前端直接用（省得它在那边再猜一遍）
        "is_ok": ok and code == "OK",
        "is_partial": code == "PARTIAL_APPLY" or (bool(applied) and bool(failed)),
        "is_failed": (not ok) and code != "PARTIAL_APPLY",
    }


def firewall_apply(values: dict) -> dict:
    """调 `kctl server firewall allow|deny --port P --proto ...`（唯一写路径）。"""
    action = _str(values.get("action")) or "allow"
    node = _str(values.get("node"))
    proto = _str(values.get("proto")) or "udp"
    port, err = firewall_resolve_port(values)
    if err or not port:
        return {
            "ok": False, "action": action,
            "action_label": FIREWALL_ACTION_LABELS.get(action, action),
            "state": "INVALID_ARGUMENT", "state_label": "参数被拒", "state_tone": "bad",
            "partial": False, "state_what": err or "拿不到端口",
            "node": node, "port": 0, "proto": proto, "protos": [],
            "applied": [], "skipped": [], "failed": [], "verified": {},
            "changed": False, "backup": "", "rollback_hint": "",
            "cloud_security_group": {"required": True, "text": CLOUD_SECURITY_GROUP_NOTE},
            "notes": [], "kernel_error": err, "message": err,
            "is_ok": False, "is_partial": False, "is_failed": True,
            "command": ["server", "firewall", action],
        }
    args = ["--port", str(port), "--proto", proto]
    doc = kernelcli.call(KERNEL, "server", "firewall", action, *args, timeout=90)
    data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
    payload = _firewall_payload(data, action, node, port, proto,
                                _str(doc.get("code")) or "OK")
    # 人话那一句在内核的**外层信封**（data 里没有 message）；失败时 data.message 已经用上了
    if not payload["message"]:
        payload["message"] = _str(doc.get("message"))
    payload["kctl"] = {"code": _str(doc.get("code")) or "OK",
                       "message": _str(doc.get("message")),
                       "duration_ms": _int(doc.get("_duration_ms"))}
    payload["command"] = ["server", "firewall", action] + args
    payload["impact"] = firewall_impact(payload.get("backend") or "",
                                        payload.get("backends_active") or [],
                                        payload["port"], proto, action)
    return payload


def _ops_unknown(reason: str = "尚未查询 kctl 能力") -> dict:
    """`ops` 块的空态（纯函数，`shunt_display` 用它兜底；collect 里会被真值覆盖）。"""
    return {
        "available": False,
        "reason": reason,
        "requires_root": True,
        "kctl": "",
        "ops": {k: False for k in _SHUNT_OPS_KEYS},
        "constraints": SHUNT_OPS_CONSTRAINTS,
        "notes": [],
        "apply_states": {k: dict(v) for k, v in SHUNT_APPLY_STATES.items()},
    }


def shunt_write_availability() -> dict:
    """能不能在 Web 里加出站 / 加规则 / 删规则 / 应用，以及为什么不能。

    与 `create_availability()` 同一口径：**拿不到就说拿不到**。判定顺序是
    角色 → kctl 在不在 → capabilities 里这四条命令是不是 supported。前端据此
    置灰按钮并显示 reason，而不是让人点了再吃一个 403/503。
    """
    out = _ops_unknown("")
    out["kctl"] = kernelcli.find_kctl(KERNEL)
    out["notes"] = [
        "写命令**只改该节点的 yaml，不重启**：点「写」之后必须再点「应用」，"
        "该节点才会重启生效（断几秒）。这是刻意分开的两步，方便你先核对再加。",
        "每次写之前内核会先备份到 /tmp/hy2-shunt-bak（备份失败就拒绝写入，不会留半截配置）。",
        "应用（apply）会先做静态校验 + 内核预检，都过了才重启；重启后轮询确认 active，"
        "失败会自动用写前备份回滚，并把内核原文（kernel_error）带回来。",
    ]
    try:
        current = role_mod.current()
    except Exception:                            # noqa: BLE001 - 非法 PCC_ROLE 不在本函数兜底
        current = ""
    if current == role_mod.CLIENT:
        out["reason"] = ("这台机器是 client 角色：出站/分流只存在于服务端节点的配置里，"
                         "客户端没有 nodes.manage 权限。要配分流请到服务端那台机器上操作。")
        return out
    if not out["kctl"]:
        out["reason"] = ("未找到 hysteria2 的 kctl.sh（可用 PCC_KERNEL_HYSTERIA2_KCTL 指定路径）；"
                         "没有它 PCC 不会绕开内核自己去写 /etc/hysteria，所以这台机器上没法在 Web 里改分流")
        return out
    caps = kernelcli.capabilities(KERNEL)
    if caps is None:
        out["reason"] = ("读不到 kctl.sh 的能力清单：要么这台机器的 kctl.sh 太旧（不认 `--json`），"
                         "要么它还没有分流写命令。为了不瞎写配置，这里先禁用（升级到带 "
                         "`server shunt outbound add / rule add / rule delete / apply` 的 kctl.sh 后刷新即可）")
        return out
    cmds = caps.get("commands") or {}
    missing: list[str] = []
    for key, cap_key in _SHUNT_OPS_KEYS.items():
        supported = bool((cmds.get(cap_key) or {}).get("supported"))
        out["ops"][key] = supported
        if not supported:
            missing.append(cap_key)
    if missing:
        first = cmds.get(missing[0]) or {}
        out["reason"] = (
            first.get("reason")
            or f"这台机器上的 kctl.sh 缺少分流写命令：{' / '.join(missing)}"
               "（capabilities 里不是 supported）；升级内核侧的 kctl.sh 后刷新即可，"
               "PCC 不会绕开它自己写配置")
        return out
    out["available"] = True
    return out


def tag_error(tag: str, what: str = "出站名", *, allow_builtin: bool = False) -> str:
    """出站名（tag）校验 → 空串表示合法，否则返回**给人看**的完整原因。

    规则逐条对齐内核两道闸（`hy2-panel-b.sh` 的 `shunt_tag_check` 与 kctl 的
    `_kctl_shunt_tag_msg`）：非空 → 字符集 → 长度 → 内建名。PCC 侧先判的好处是
    **一次 kctl 都不用调**就能把话说清楚，而且不依赖本机有没有 root。
    """
    t = _str(tag)
    if not t:
        return f"{what}不能为空（{OUTBOUND_TAG_DESC}，1-{OUTBOUND_TAG_MAX} 位）"
    bad = "".join(dict.fromkeys(ch for ch in t if not (ch.isascii() and (ch.isalnum() or ch == "_"))))
    if bad:
        return (f"{what}含非法字符 {bad!r}：{t!r}。{OUTBOUND_TAG_WHY}。"
                f"只允许 {OUTBOUND_TAG_DESC}（1-{OUTBOUND_TAG_MAX} 位），"
                f"例如 pccs5 / pcc_s5_01")
    if len(t) > OUTBOUND_TAG_MAX:
        return (f"{what}过长：{len(t)} 位（最多 {OUTBOUND_TAG_MAX} 位）。"
                f"只允许 {OUTBOUND_TAG_DESC}")
    if not allow_builtin and t.lower() in OUTBOUND_BUILTIN:
        return (f"{what} {t!r} 是内核内建名（{' / '.join(OUTBOUND_BUILTIN)}），"
                f"不能作为新的出站名；请换一个（只允许 {OUTBOUND_TAG_DESC}）")
    return ""


#: 规则文本 `TAG(matcher:...)` 的前缀 TAG（与 kctl `_kctl_shunt_rule_tag_prefix` 同一判定）
_RULE_TAG_PREFIX_RE = re.compile(
    r"^([^()\s]+)\((domain|suffix|keyword|ip|regexp|geoip|geosite|all):|^([^()\s]+)\(all\)$")


def rule_tag_prefix(value: str) -> str:
    """规则文本的出口名前缀（`socks01(suffix:gpt.com)` → `socks01`）；不是该形态返回空。"""
    v = _str(value)
    m = _RULE_TAG_PREFIX_RE.match(v)
    if not m:
        return ""
    return m.group(1) or m.group(3) or ""


def _port_value(raw) -> tuple[int, str]:
    """端口归一化 → (port, 错误)。与 kctl 的 `--port` 语义一致：1-65535 的整数。"""
    if raw in (None, ""):
        return 0, "端口必须填（kctl 的 --port 是必填，没有默认值）：1-65535"
    if isinstance(raw, bool):
        return 0, f"端口必须是 1-65535 的整数：{raw!r}"
    try:
        port = int(str(raw).strip())
    except (TypeError, ValueError):
        return 0, f"端口必须是整数：{raw!r}"
    if not (1 <= port <= 65535):
        return 0, f"端口超出范围 1-65535：{port}"
    return port, ""


def _node_value(body: dict, errors: list[str]) -> str:
    node = _str(body.get("node") or body.get("name"))
    if not node:
        errors.append("节点名不能为空（要改哪个节点的分流）")
    elif not NODE_NAME_RE.match(node):
        errors.append(f"节点名不合法：{node!r}（要求 {NODE_NAME_RE.pattern}，"
                      "例如 default / hnode1234）")
    return node


def validate_outbound(body: dict) -> tuple[dict, list[str]]:
    """校验「加出站」请求，返回 (归一化参数, 错误列表)。

    规则全部来自内核：`kctl.sh` 的 `_kctl_cmd_shunt_outbound_add` 参数表 +
    `hy2-panel-b.sh` 的 `shunt_outbound_add_core`（tag 字符集、type ∈ socks5|http、
    addr 不许带 `://`/空白、port 1-65535）。
    """
    body = body if isinstance(body, dict) else {}
    errors: list[str] = []
    node = _node_value(body, errors)

    tag = _str(body.get("tag") or body.get("name_tag"))
    tag_err = tag_error(tag, "出站名", allow_builtin=False)
    if tag_err:
        errors.append(tag_err)

    typ = _str(body.get("type")).lower()
    if not typ:
        errors.append(f"出站类型必须填（{' / '.join(SHUNT_WRITABLE_TYPES)}）")
    elif typ not in SHUNT_WRITABLE_TYPES:
        extra = ("；这个内核没有 VMess / VLESS / Trojan / Shadowsocks / Hysteria2 出站"
                 if typ in SHUNT_UNSUPPORTED_TYPES else "")
        errors.append(f"出站类型只支持 {' / '.join(SHUNT_WRITABLE_TYPES)}，收到 {typ!r}{extra}")

    addr = _str(body.get("addr") or body.get("host"))
    if not addr:
        errors.append("代理地址（addr）必须填：socks5/http 的主机名或 IP")
    elif "://" in addr:
        errors.append(f"addr 只写主机名/IP，不要带协议前缀（kctl 会直接拒）：{addr!r}"
                      "——http 的完整 URL 由内核按 addr/port/user/pass 自己拼")
    elif any(c.isspace() for c in addr):
        errors.append(f"addr 不能含空白字符：{addr!r}")

    port, port_err = _port_value(body.get("port"))
    if port_err:
        errors.append(port_err)

    user = _str(body.get("user"))
    # 口令**不做 strip**（首尾空格可能是口令的一部分），但要挡掉会破坏 argv/注入的字符
    raw_pass = body.get("pass")
    pwd = "" if raw_pass is None else str(raw_pass)
    for label, val in (("用户名", user), ("密码", pwd)):
        if any(c in val for c in "\n\r\0"):
            errors.append(f"{label}不能含换行或 NUL 字符")

    values = {"node": node, "tag": tag, "type": typ, "addr": addr,
              "port": port, "user": user, "pass": pwd}
    return values, errors


def outbound_args(values: dict) -> list[str]:
    """归一化参数 → kctl argv（**逐字**对齐 `kctl.sh` 的 --name/--tag/--type/--addr/--port/
    --user/--pass；留空的 user/pass 一个都不传，让内核走默认）。"""
    args = ["server", "shunt", "outbound", "add",
            "--name", values["node"], "--tag", values["tag"],
            "--type", values["type"], "--addr", values["addr"],
            "--port", str(values["port"])]
    if values.get("user"):
        args += ["--user", values["user"]]
    if values.get("pass"):
        args += ["--pass", values["pass"]]
    return args


def validate_rule(body: dict) -> tuple[dict, list[str]]:
    """校验「加规则」请求（`kctl server shunt rule add` 的契约）。"""
    body = body if isinstance(body, dict) else {}
    errors: list[str] = []
    node = _node_value(body, errors)

    match = _str(body.get("match")).lower()
    if not match:
        errors.append(f"匹配方式（match）必须填：{' / '.join(RULE_MATCH_TYPES)}")
    elif match not in RULE_MATCH_TYPES:
        errors.append(f"match 只支持 {' / '.join(RULE_MATCH_TYPES)}，收到 {match!r}"
                      "（面板菜单还支持 suffix/geoip 等，但 kctl 的写命令只开放这四种）")

    value = _str(body.get("value"))
    if not value:
        errors.append("匹配值（value）必须填，例如 gpt.com")
    elif any(c in value for c in "\n\r"):
        errors.append(f"value 不能含换行：{value!r}")

    ob = _str(body.get("outbound"))
    ob_err = tag_error(ob, "规则里的出站名", allow_builtin=True)
    if ob_err:
        errors.append(ob_err)

    values = {"node": node, "match": match, "value": value, "outbound": ob}
    return values, errors


def rule_args(values: dict) -> list[str]:
    return ["server", "shunt", "rule", "add",
            "--name", values["node"], "--match", values["match"],
            "--value", values["value"], "--outbound", values["outbound"]]


def validate_rule_delete(body: dict) -> tuple[dict, list[str]]:
    """校验「删规则」请求：`--index` 与 `--value` **必须且只能给一个**（kctl 的硬契约）。"""
    body = body if isinstance(body, dict) else {}
    errors: list[str] = []
    node = _node_value(body, errors)

    raw_index = body.get("index")
    index = ""
    if raw_index not in (None, ""):
        text = str(raw_index).strip()
        if not re.match(r"^[0-9]{1,6}$", text) or int(text) < 1:
            errors.append(f"规则编号（index）必须是 ≥1 的整数（从 1 开始，见规则表第一列）：{raw_index!r}")
        else:
            index = str(int(text))
    value = _str(body.get("value"))
    if value and any(c in value for c in "\n\r"):
        errors.append(f"规则文本（value）不能含换行：{value!r}")
    if bool(index) == bool(value):
        errors.append("规则编号（index）与规则文本（value）必须且只能给一个")
    if value:
        vtag = rule_tag_prefix(value)
        if vtag:
            tag_err = tag_error(vtag, "规则里的出站名", allow_builtin=True)
            if tag_err:
                errors.append(tag_err + "；如需删除历史遗留的非法出站名规则，"
                                        "请改用编号删除（见规则表第一列）")
    values = {"node": node, "index": index, "value": value}
    return values, errors


def rule_delete_args(values: dict) -> list[str]:
    args = ["server", "shunt", "rule", "delete", "--name", values["node"]]
    if values.get("index"):
        args += ["--index", str(values["index"])]
    else:
        args += ["--value", values["value"]]
    return args


def validate_apply(body: dict) -> tuple[dict, list[str]]:
    """校验「应用」请求：只有节点名（可选回滚备份，但 PCC 不引导用户手填，默认让内核取最新）。"""
    body = body if isinstance(body, dict) else {}
    errors: list[str] = []
    node = _node_value(body, errors)
    backup = _str(body.get("backup"))
    if backup and (not backup.startswith("/") or any(c.isspace() for c in backup)):
        errors.append(f"备份路径必须是绝对路径且不含空白：{backup!r}")
    return {"node": node, "backup": backup}, errors


def apply_args(values: dict) -> list[str]:
    args = ["server", "shunt", "apply", "--name", values["node"]]
    if values.get("backup"):
        args += ["--backup", values["backup"]]
    return args


def _write_notes(file: str = "", verb: str = "已写入") -> list[str]:
    where = f"（{file}）" if file else ""
    return [
        f"{verb}{where}，**尚未生效**：必须再点一次「应用」，这个节点才会重启加载新配置"
        "（重启会断几秒）。",
        "想撤销？内核在写入前已备份到 /tmp/hy2-shunt-bak；不改就直接「应用」也行，"
        "因为它只是把当前 yaml 重启一遍。",
    ]


def _kctl_doc_info(doc: dict, args: list[str]) -> dict:
    return {
        "kctl": {
            "code": _str(doc.get("code")) or "OK",
            "message": _str(doc.get("message")),
            "duration_ms": _int(doc.get("_duration_ms")),
        },
        # 回显"PCC 到底执行了什么"：便于核对参数；口令一律打码
        "command": redact_args(args, ("--pass", "--obfs")),
    }


def add_outbound(values: dict) -> dict:
    """`kctl server shunt outbound add` —— 唯一的写出站路径。

    失败一律抛 `kernelcli.CliError`（调用方把内核 code 映射成 HTTP，不吞错）。
    """
    args = outbound_args(values)
    doc = kernelcli.call(KERNEL, *args, timeout=120)
    data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
    file = _str(data.get("file"))
    return {
        "ok": True,
        "action": "outbound_add",
        "applied": bool(data.get("applied")),
        "node": _str(data.get("name")) or values["node"],
        "tag": _str(data.get("tag")) or values["tag"],
        "type": _str(data.get("type")) or values["type"],
        "addr": _str(data.get("addr")) or values["addr"],
        "port": _int(data.get("port")) or values["port"],
        # 只回"有没有凭据"，永远不回显明文（内核也是这么做的）
        "has_user": bool(data.get("has_user") or values.get("user")),
        "has_pass": bool(data.get("has_pass") or values.get("pass")),
        "file": file,
        "backup": _str(data.get("backup")),
        "notes": _write_notes(file),
        **_kctl_doc_info(doc, args),
    }


def add_rule(values: dict) -> dict:
    """`kctl server shunt rule add`（幂等：同一条规则重复加 → added:false + exit 0）。"""
    args = rule_args(values)
    doc = kernelcli.call(KERNEL, *args, timeout=120)
    data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
    file = _str(data.get("file"))
    added = bool(data.get("added", True))
    notes = list(_write_notes(file))
    if not added:
        notes = [f"这条规则本来就在：{_str(data.get('rule')) or values['value']}"
                 "（内核按幂等处理，没有重复写入，也没有备份）。"]
    return {
        "ok": True,
        "action": "rule_add",
        "applied": bool(data.get("applied")),
        "added": added,
        "duplicate": bool(data.get("duplicate", not added)),
        "node": _str(data.get("name")) or values["node"],
        "rule": _str(data.get("rule")),
        "match": _str(data.get("match")) or values["match"],
        "value": _str(data.get("value")) or values["value"],
        "outbound": _str(data.get("outbound")) or values["outbound"],
        "index": _int(data.get("index")),
        "file": file,
        "backup": _str(data.get("backup")),
        "notes": notes,
        **_kctl_doc_info(doc, args),
    }


def delete_rule(values: dict) -> dict:
    """`kctl server shunt rule delete`（--index 或 --value 二选一）。"""
    args = rule_delete_args(values)
    doc = kernelcli.call(KERNEL, *args, timeout=120)
    data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
    file = _str(data.get("file"))
    return {
        "ok": True,
        "action": "rule_delete",
        "applied": bool(data.get("applied")),
        "removed": bool(data.get("removed", True)),
        "node": _str(data.get("name")) or values["node"],
        "rule": _str(data.get("rule")),
        "index": _int(data.get("index")) or _int(values.get("index")),
        "remaining": _int(data.get("remaining")),
        "file": file,
        "backup": _str(data.get("backup")),
        "notes": _write_notes(file, "已删除"),
        **_kctl_doc_info(doc, args),
    }


def _apply_payload(data: dict, values: dict, args: list[str]) -> dict:
    """把内核 apply 的 payload 收敛成前端三态展示要的字段（成功/失败共用一份）。"""
    # 五态之一（OK / ROLLED_BACK / ROLLBACK_FAILED / VALIDATION_FAILED / PREFLIGHT_FAILED /
    # RESTART_FAILED）；字段缺失时按 ok 兜底，绝不编一个"成功"
    state = _str(data.get("code")) or ("OK" if data.get("ok") else "INTERNAL")
    unit = _str(data.get("unit")) or f"hysteria-server@{values['node']}.service"
    file = _str(data.get("file"))
    rollback_backup = _str(data.get("rollback_backup"))
    manual = ""
    if rollback_backup and file:
        manual = f"cp {rollback_backup} {file} && systemctl restart {unit}"
    errs = data.get("errors") if isinstance(data.get("errors"), list) else []
    tail = data.get("log_tail") if isinstance(data.get("log_tail"), list) else []
    return {
        "ok": bool(data.get("ok")) and state == "OK",
        "action": "apply",
        "node": _str(data.get("name")) or values["node"],
        "state": state,
        "state_label": (SHUNT_APPLY_STATES.get(state) or {}).get("label", state),
        "file": file,
        "unit": unit,
        "validated": bool(data.get("validated")),
        "preflight": _str(data.get("preflight")),
        "preflight_detail": _str(data.get("preflight_detail")),
        "restarted": bool(data.get("restarted")),
        "rolled_back": bool(data.get("rolled_back")),
        "rollback_verified": bool(data.get("rollback_verified")),
        "rollback_backup": rollback_backup,
        "failed_config_backup": _str(data.get("failed_config_backup")),
        "backup": rollback_backup,
        "unit_state": _str(data.get("unit_state")),
        "final_state": _str(data.get("final_state")),
        # 内核原文（FATAL 那一行）：前端原样显示，不换写成"失败了"
        "kernel_error": _str(data.get("kernel_error")),
        "errors": [str(x) for x in errs][:20],
        "log_tail": [str(x) for x in tail][-20:],
        # 回滚失败时给用户能直接粘的命令
        "manual_command": manual,
        "message": _str(data.get("message")),
        "command": redact_args(args, ("--pass", "--obfs")),
    }


def apply_shunt(values: dict) -> dict:
    """`kctl server shunt apply` —— **单独一步**：静态校验 → 内核预检 → 重启 → 确认 active。

    成功返回 `applied:True` + 三态字段；失败**抛 CliError**（内核 code 是五态之一，
    data 里带 kernel_error / rollback_backup / manual_command），由 API 层原样透出。
    """
    args = apply_args(values)
    doc = kernelcli.call(KERNEL, *args, timeout=180)
    data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
    out = _apply_payload(data, values, args)
    out["applied"] = out["ok"]
    out["kctl"] = {
        "code": _str(doc.get("code")) or "OK",
        "message": _str(doc.get("message")),
        "duration_ms": _int(doc.get("_duration_ms")),
    }
    out["notes"] = [
        f"已生效：{out['unit']} 已重启并确认 active"
        + (f"（内核预检：{out['preflight']}）" if out["preflight"] else ""),
    ]
    return out


def classify_matcher(matcher: str) -> tuple[str, str]:
    """ACL 匹配器 → (类别, 中文标签)。

    类别只取固定几个（`domain` / `ip` / `all` / `special` / `other`），前端据此
    决定"这一条是域名还是 IP"。**不猜语法**：认不出来的归 `other` 并原样显示。
    """
    m = _str(matcher).lower()
    if not m:
        return "other", "未写匹配器"
    if m in ("all", "*", "**"):
        return "all", "全部流量"
    if m.startswith(("hijack:", "sniff:")):
        return "special", "特殊动作"
    if m.startswith(("geoip:", "geosite:")):
        return ("ip", "GeoIP 数据库") if m.startswith("geoip:") else ("domain", "GeoSite 域名集")
    if m.startswith(("ip:", "cidr:", "srcip:", "dstip:")):
        return "ip", "IP / 网段"
    if m.startswith(("suffix:", "prefix:", "keyword:", "regexp:", "regex:", "domain:", "full:")):
        return "domain", "域名"
    if m.startswith(("port:", "network:")):
        return "other", "端口 / 协议"
    # 裸值：能当 IP 认就当 IP，带点当域名，其余按其它
    head = m.split("/", 1)[0]
    if _IPV4_RE.match(head) or ":" in head:
        return "ip", "IP / 网段"
    if "." in m:
        return "domain", "域名"
    return "other", "其它匹配器"


def parse_rule(raw: str, index: int = 0) -> dict:
    """把一条 ACL 规则拆成"条件 → 出口"。

    内核的规则写法是 `出口(匹配器)`（`hy2-panel-b.sh:3123` 的校验正则
    `[A-Za-z0-9_-]+\\([^)]*\\)`），例如 `socks01(suffix:gpt.com)`、`reject(geoip:cn)`。
    拆不动的**不编**：`malformed=True`、出口留空，原样把 `raw` 显示出来。
    """
    text = _str(raw)
    m = ACL_RULE_RE.match(text)
    if not m:
        return {
            "index": index, "raw": text, "outbound": "", "match": "",
            "kind": "other", "kind_label": "格式看不懂", "malformed": True,
        }
    outbound, matcher = m.group(1), m.group(2).strip()
    kind, label = classify_matcher(matcher)
    return {
        "index": index, "raw": text, "outbound": outbound, "match": matcher,
        "kind": kind, "kind_label": label, "malformed": False,
    }


def shunt_display(shunt: dict | None, ops: dict | None = None) -> dict:
    """把 `kctl server shunt show --json` 的原始结构收敛成"看得见"的展示模型。

    这一层是**纯函数**（不碰 kctl、不碰文件），前端只负责画：
      * `outbounds[]`：名称 / 类型 / 地址 / 有没有账号密码 / 是不是默认出口 / 类型是否被内核支持；
      * `rules[]`：条件（域名或 IP）→ 出口，外加"这个出口在不在出站清单里"；
      * `default_outbound`：内核语义是 **outbounds 第一项**（`kctl.sh:838-839`），
        一条规则都不命中时走它 —— 不是"默认直连"；
      * `ops`：**写能力**（加出站 / 加规则 / 删规则 / 应用）。真值由调用方（collect）注入，
        这里只负责兜底成"尚未查询"，保持本函数可被单测直接调用。

    没有任何出站/规则时给明确空态文案（`empty=True` + `empty_reason`），
    而不是一张空表格；读不到时 `available=False` + `unavailable_reason`，不假装没有。
    """
    s = shunt if isinstance(shunt, dict) else {}
    raw_ob = s.get("outbounds") if isinstance(s.get("outbounds"), list) else []
    raw_rules = s.get("rules") if isinstance(s.get("rules"), list) else []

    outbounds: list[dict] = []
    for i, o in enumerate(raw_ob):
        if not isinstance(o, dict):
            continue
        typ = _str(o.get("type")).lower()
        has_user = bool(o.get("has_username"))
        has_pass = bool(o.get("has_password"))
        outbounds.append({
            "name": _str(o.get("name")),
            "type": typ,
            "type_label": OUTBOUND_TYPE_LABEL.get(typ, typ or "未写类型"),
            "addr": _str(o.get("addr")) or _str(o.get("url")),
            "has_username": has_user,
            "has_password": has_pass,
            # 只报"有没有凭据"，永远不回显明文（kctl 自己也是这么做的）
            "has_credentials": bool(has_user or has_pass),
            "is_default": i == 0,
            "supported": typ in SHUNT_OUTBOUND_TYPES,
            "supported_note": ("" if typ in SHUNT_OUTBOUND_TYPES
                               else f"内核没有 {typ or '这种'} 出站：只支持 "
                                    f"{' / '.join(SHUNT_WRITABLE_TYPES)}"),
        })
    names = [o["name"] for o in outbounds if o["name"]]

    rules = [parse_rule(r, i + 1) for i, r in enumerate(raw_rules)]
    for r in rules:
        # 出口名写错是内核**校验不出来**的问题（重启时才炸），所以这里如实标"清单里没有"
        r["outbound_in_list"] = (r["outbound"] in names) if r["outbound"] else None
        # `reject` / `direct` 是内置出口，不需要在 outbounds 里登记
        r["outbound_builtin"] = r["outbound"] in ("direct", "reject")

    default_outbound = _str(s.get("default_outbound")) or (names[0] if names else "")
    empty = not outbounds and not rules
    available = bool(s.get("available"))

    out = {
        "available": available,
        "node": _str(s.get("node")),
        "mode": _str(s.get("mode")) or ("direct" if available else ""),
        "default_outbound": default_outbound,
        # 内核语义：默认出口 = outbounds 第一项；没有出站时等于直连
        "default_kind": ("outbound" if default_outbound else "direct"),
        "outbounds": outbounds,
        "rules": rules,
        "counts": {"outbounds": len(outbounds), "rules": len(rules)},
        "empty": empty if available else False,
        "empty_reason": "",
        "unavailable_reason": "" if available else (_str(s.get("reason"))
                                                   or "读不到这个节点的出站与分流"),
        "note": _str(s.get("note")),
        # 协议能力（调研结论，界面直接显示这份清单）
        "supported_types": list(SHUNT_OUTBOUND_TYPES),
        "writable_types": list(SHUNT_WRITABLE_TYPES),
        "unsupported_types": list(SHUNT_UNSUPPORTED_TYPES),
        "capability_note": (
            "这个内核的出站只有两种代理协议：socks5 与 http（加上内置的 direct 直连）；"
            "没有 VMess / VLESS / Trojan / Shadowsocks / Hysteria2 出站——"
            "想「链下一跳」只能在下游机器上开一个 socks5（比如另跑一个 hysteria 客户端）再指过去。"
        ),
        # 现在的写入口（加出站 / 加规则 / 删规则 / 应用）——真值由 collect 注入
        "ops": ops if isinstance(ops, dict) else _ops_unknown(),
        # ⚠️ 历史字段（第一期只读时的说明），运行期请读 `ops`；保留是为了旧前端不白屏
        "write": EGRESS_WRITE,
    }
    if empty:
        out["empty_reason"] = ("这个节点还没有任何出站与 ACL 规则：所有流量都走 direct 直连，"
                              "没有分流。想出站只能加 socks5 / http 两种代理。")
    return out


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
        # 四个可选字段（端口跳跃 / ECH / 拥塞控制 / BBR profile）：先按"旧 kctl"
        # 填，等 capabilities 读到后按它覆盖（见函数末尾）。
        "fields": {},
        "constraints": constraints_for({}),
        # `kctl server ports free`（只读探测）在这台机器上能不能用：
        # 「自动挑选」按钮 / 「自动挑一个空闲端口」按钮都看它，老 kctl 显示置灰 + reason
        "ports_free": ports_free_availability(None),
        # 下面两条是"点了之后会发生什么"的预告，直接显示在表单里
        "notes": [
            "创建后**不会自动启动**（kctl 明确 started:false）：先让你核对端口/证书/ECH，"
            "再在「节点」Tab 点「启动」（或创建结果卡上的「立即启动」）。",
            "kctl.sh 的写命令需要 root；PCC 以什么身份运行就要有对应权限，否则内核会回 PERMISSION_DENIED。",
        ],
    }

    def _set_fields(cmd: dict | None, why: str = "", caps: dict | None = None) -> None:
        """把 capabilities 里这一段翻成字段/约束（唯一出口，防止前后两套口径）。"""
        fields = create_option_fields(cmd, reason=why, caps=caps)
        out["fields"] = fields
        out["constraints"] = constraints_for(fields)
        out["ports_free"] = ports_free_availability(caps)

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
        _set_fields(None, "client 角色下不建节点，这些选项也用不上")
        return out
    if not kctl:
        out["reason"] = ("未找到 hysteria2 的 kctl.sh（可用 PCC_KERNEL_HYSTERIA2_KCTL 指定路径）；"
                         "没有它 PCC 不会自己去写 /etc/hysteria，所以这台机器上没法在 Web 里建节点")
        _set_fields(None, "没有 kctl.sh，读不到它支持哪些建节点选项")
        return out
    caps = kernelcli.capabilities(KERNEL)
    if caps is None:
        out["reason"] = ("读不到 kctl.sh 的能力清单：要么这台机器的 kctl.sh 太旧（不认 `--json`），"
                         "要么它没有 `server node create` 子命令。为了不瞎写配置，这里先禁用建节点"
                         "（升级到带节点写能力的 kctl.sh 后刷新即可）")
        _set_fields(None, "读不到 kctl 的能力清单")
        return out
    cmd = _create_cmd(caps)
    if not cmd.get("supported"):
        out["reason"] = (cmd.get("reason")
                         or "这台机器上的 kctl.sh 没有 `server node create` 子命令"
                            "（它的 capabilities 里 server.node.create 不是 supported）；"
                            "升级内核侧的 kctl.sh 后刷新即可，PCC 不会绕开它自己写配置")
        _set_fields(None, "这台机器的 kctl 没有 `server node create`")
        return out
    out["available"] = True
    out["options"] = list(cmd.get("options") or [])
    # 内核自己声明的默认值（kctl.sh:192-195）；老 kctl 没有这一段就是 {}
    out["caps_defaults"] = dict(cmd.get("defaults") or {})
    _set_fields(cmd, caps=caps)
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
    opts = _validate_create_options(body, port, errors)
    # ECH own/public 的幌子域名：用户没填就补一个能直接用的默认值 ——
    #   自签时用伪装域名（form.domain），否则用面板的伪装域名候选第一个（如 bing.com）。
    #   这不是"编一个值"：`hysteria ech --public-name` 必填，且外层幌子只是给中间设备看的
    #   明文 SNI，任何可解析域名都行；写死一个空值反而会让 own 模式建不出来。
    if opts.get("ech_mode") in ("own", "public") and not opts.get("ech_public_name"):
        opts["ech_public_name"] = domain or CREATE_DEFAULTS["masq_domains"][0]
    values.update(opts)
    return values, errors


def _validate_create_options(body: dict, port: int, errors: list[str]) -> dict:
    """四个可选字段的校验（端口跳跃 / ECH / 拥塞控制 / BBR profile）。

    **纯函数、零 kctl 调用**：规则逐条抄自 kctl 的参数校验，所以"填错了"在
    PCC 这里就被拦住、错误信息是中文人话（内核报的是同样的规则，但消息偏机器）。
      * `--hop`：kctl.sh:1333-1345（格式/`1024≤起≤止≤65535`/跨度≤10000/起点=端口）；
      * `--ech on|off` + `--ech-domain`：kctl.sh:1349-1357；
      * `--congestion bbr|reno` + `--bbr-profile`（仅 bbr）：kctl.sh:1360-1372。
    """
    out = {"hop": "", "hop_start": 0, "hop_end": 0, "hop_count": 0,
           "ech": "", "ech_mode": "", "ech_public_name": "", "ech_domain": "",
           "congestion": "", "bbr_profile": ""}

    # ---- 端口跳跃：三种入参形式（hop 字符串 / hop_start+hop_end）都收，统一成 "起-止"
    raw_hop = _str(body.get("hop")).strip()
    hop_start_raw = body.get("hop_start")
    hop_end_raw = body.get("hop_end")
    if not raw_hop and (hop_start_raw not in (None, "") or hop_end_raw not in (None, "")):
        raw_hop = f"{_str(hop_start_raw).strip()}-{_str(hop_end_raw).strip()}"
    if raw_hop:
        m = re.match(r"^(\d+)\s*[-:：]\s*(\d+)$", raw_hop)
        if not m:
            errors.append(f"端口跳跃区间要写成「起点-终点」（例如 30000-31000），收到 {raw_hop!r}")
        else:
            hop_start, hop_end = int(m.group(1)), int(m.group(2))
            limits = _FLAG_FALLBACK["--hop"]
            if hop_start < limits["min"]:
                errors.append(f"端口跳跃起点要 ≥{limits['min']}（低于它的低位端口是系统保留/需要特权，"
                              f"内核会 exit 2）：{hop_start}")
            if hop_start > hop_end:
                errors.append(f"端口跳跃区间起点大于终点：{hop_start}-{hop_end}"
                              "（起点才是主监听端口）")
            if hop_end > limits["max"]:
                errors.append(f"端口跳跃结束端口要 ≤{limits['max']}：{hop_end}")
            if hop_end - hop_start > limits["span_max"]:
                errors.append(f"端口跳跃跨度最多 {limits['span_max']} 个端口，现在是 "
                              f"{hop_end - hop_start} 个（整段都要在安全组/防火墙放行，太大撑不住）")
            if port and hop_start != port:
                errors.append(
                    f"端口跳跃的起点必须等于监听端口：内核规定跳跃时主监听端口恒为区间起点。"
                    f"现在端口是 {port}、跳跃起点是 {hop_start} —— 把区间起点改成 {port}，"
                    f"或把端口改成 {hop_start}（否则内核会 exit 2 拒绝创建）")
            out.update({"hop": f"{hop_start}-{hop_end}",
                        "hop_start": hop_start, "hop_end": hop_end})

    # ---- 端口跳跃「填个数」（kctl --hop-count N，1-100）：与手工区间互斥 ----
    #   提交时**优先传 --hop-count**（用户只填个数，内核自己挑空闲区间）；
    #   手工高级区间的用户才传 --hop —— 两者同时给内核会 exit 2，这里先拦。
    raw_count = body.get("hop_count")
    hop_count = 0
    if raw_count not in (None, ""):
        if isinstance(raw_count, bool):
            errors.append("端口跳跃个数要是数字（例如 10），不是 true/false")
        else:
            try:
                hop_count = int(str(raw_count).strip())
            except (TypeError, ValueError):
                hop_count = -1
            if hop_count < 1 or hop_count > 100:
                errors.append(f"端口跳跃个数要是 1-100 的整数（内核 --hop-count 的上限就是 100），"
                              f"收到 {raw_count!r}")
                hop_count = 0
            elif raw_hop:
                errors.append("端口跳跃只能选一种填法，二选一：填「要几个端口」（自动挑，--hop-count）"
                              "或「手工指定区间」（--hop）；同时给内核会 exit 2 拒绝")
                hop_count = 0
    out["hop_count"] = hop_count

    # ---- ECH：三模式 off|own|public（+ 旧 on|off 兼容）+ 外层幌子域名/发布域名
    #   off   = 不写 ech 块（不开也能连）
    #   own   = 内核 `hysteria ech --public-name <幌子域名>` 现生成密钥对（实测必填幌子域名，
    #           不需要先有 pem）；建完把 pem 里的 ECH CONFIGS 当 configList 给客户端
    #   public= 自有密钥 + 校验发布域名 HTTPS 记录里的 ech= 就是本节点这把
    raw_ech = body.get("ech")
    ech = ""
    if isinstance(raw_ech, bool):
        ech = "on" if raw_ech else "off"
    elif raw_ech not in (None, ""):
        ech = _str(raw_ech).strip().lower()
        if ech not in ("on", "off"):
            errors.append(f"ECH 只能是开或关（kctl 的 --ech on|off），收到 {raw_ech!r}")
            ech = ""
    raw_mode = body.get("ech_mode")
    ech_mode = "" if raw_mode in (None, "") else _str(raw_mode).strip().lower()
    if ech_mode and ech_mode not in ("off", "own", "public"):
        errors.append(f"ECH 模式只允许 off / own / public，收到 {raw_mode!r}")
        ech_mode = ""
    if ech_mode == "off" and ech == "on":
        errors.append("ECH 模式选了 off，却又要求开启：二选一（要开就选 own 或 public）")
        ech_mode = ""
    if ech_mode in ("own", "public"):
        ech = "on"          # 三模式里除 off 外都等于开启，交给 create_args 决定发哪个开关
    ech_domain = _str(body.get("ech_domain")).strip()
    if ech_domain:
        if ech != "on":
            errors.append("填了 ECH 外层域名就要把 ECH 打开（kctl 的 --ech-domain 只与开启一起用）")
        elif not DOMAIN_RE.match(ech_domain):
            errors.append(f"ECH 外层域名不合法：{ech_domain!r}（只允许字母/数字/点/短横线，"
                          "首尾必须是字母或数字，例如 cloudflare.com）")
    if ech_mode == "public" and not ech_domain:
        errors.append("ECH 的 public 模式必须填「发布域名」（就是你要连的那个域名，"
                      "它的 HTTPS/SVCB 记录里要有本节点的 ech=），否则内核无法校验")
    ech_public_name = _str(body.get("ech_public_name")).strip().lower()
    if ech_public_name:
        if ech != "on":
            errors.append("填了 ECH 幌子域名就要开启 ECH（own/public）")
        elif not DOMAIN_RE.match(ech_public_name):
            errors.append(f"ECH 幌子域名不合法：{ech_public_name!r}（外层 public-name，"
                          "只允许字母/数字/点/短横线，首尾必须是字母或数字，例如 bing.com）")
    out.update({"ech": ech, "ech_mode": ech_mode,
                "ech_public_name": ech_public_name, "ech_domain": ech_domain})

    # ---- 拥塞控制 + BBR profile（profile 只能配 bbr，配 reno 内核 exit 2）
    congestion = _str(body.get("congestion")).strip().lower()
    if congestion and congestion not in _FLAG_FALLBACK["--congestion"]["values"]:
        errors.append(f"拥塞控制只允许 {' / '.join(_FLAG_FALLBACK['--congestion']['values'])}"
                      f"（留空＝不设置，走内核默认），收到 {congestion!r}")
        congestion = ""
    profile = _str(body.get("bbr_profile")).strip().lower()
    profiles = _FLAG_FALLBACK["--bbr-profile"]["values"]
    if profile and profile not in profiles:
        errors.append(f"BBR profile 只允许 {' / '.join(profiles)}，收到 {profile!r}")
        profile = ""
    if profile and congestion != "bbr":
        errors.append("BBR profile 只能和拥塞控制 bbr 一起用（内核只认 bbr+profile；"
                      f"现在拥塞控制是{'未设置' if not congestion else congestion}，"
                      "reno 带 profile 会被内核 exit 2 拒绝）")
        profile = ""
    out.update({"congestion": congestion, "bbr_profile": profile})
    return out


def unsupported_requested(values: dict, avail: dict) -> list[dict]:
    """用户填了、但这台机器的 kctl 不认的选项（旧 kctl 的降级路径）。

    为什么单独一步：`validate_create` 必须零 kctl 调用（填错要立刻 400），
    所以"这台机器的 kctl 到底认不认这个开关"只能在 `create_availability()`
    之后判。判出来就**明说并拒绝**（409），绝不把用户填的值悄悄丢掉 ——
    否则用户以为开了端口跳跃，实际建出来是单端口。
    """
    fields = (avail or {}).get("fields") or {}
    out: list[dict] = []

    def _add(field: str, flag: str, reason: str = "") -> None:
        info = fields.get(field) or {}
        out.append({"field": field, "flag": flag,
                    "label": info.get("label") or field,
                    "reason": reason or info.get("reason")
                    or _OLD_KCTL_FIELD.format(flag=flag)})

    # 端口跳跃：手工区间要 --hop；填个数要 --hop-count（且要只读探测命令才能自动挑）
    if values.get("hop") and not (fields.get("hop") or {}).get("supported"):
        _add("hop", "--hop")
    if values.get("hop_count"):
        count = (fields.get("hop") or {}).get("count") or {}
        if not count.get("supported"):
            _add("hop", "--hop-count", count.get("reason") or "")
    # ECH：own/public 要 --ech-mode（+幌子域名要 --ech-public-name）；旧 on|off 只要 --ech
    ech_req = bool(values.get("ech") == "on" or values.get("ech_domain"))
    if ech_req:
        info = fields.get("ech") or {}
        mode = values.get("ech_mode") or ""
        if mode in ("own", "public"):
            if not info.get("mode_supported"):
                _add("ech", "--ech-mode", info.get("mode_reason") or "")
            elif values.get("ech_public_name") and not info.get("public_name_supported"):
                _add("ech", "--ech-public-name", info.get("mode_reason") or "")
        elif not info.get("supported"):
            _add("ech", "--ech")
    for field, flag in (("congestion", "--congestion"), ("bbr_profile", "--bbr-profile")):
        if values.get(field) and not (fields.get(field) or {}).get("supported"):
            _add(field, flag)
    return out


def create_args(values: dict, supported: set[str] | None = None) -> list[str]:
    """把归一化参数翻成 kctl 的 argv（留空的字段**一个都不传**，让内核走默认）。

    只认 kctl `server node create` 真实支持的开关（kctl.sh 的用法行）；
    多了就是 PCC 在发明契约，少了就是吞掉用户填的值。
    顺序与内核用法行一致。

    两条优先级规则（用户明确要求）：
      * **端口跳跃优先 `--hop-count`**：用户填了"要几个端口"就传 `--hop-count N`
        （内核自动挑连续空闲区间），只有"高级：手工指定区间"才传 `--hop 起-止`。
        二者互斥，validate 阶段已经拦过，这里再保证只出现一个。
      * ECH：这台 kctl 认 `--ech-mode` 且用户选了 own/public → 传
        `--ech-mode own|public [--ech-public-name 幌子]`；否则退回旧契约
        `--ech on|off`（旧 kctl 上行为与升级前完全一样）。
    `supported=None` 表示"按新契约发"（测试/直调用途），生产一律传 capabilities.options。
    """
    flags = set(supported or ())
    assume_new = supported is None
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
    if values.get("hop_count"):
        args += ["--hop-count", str(values["hop_count"])]
    elif values.get("hop"):
        args += ["--hop", values["hop"]]
    mode = _str(values.get("ech_mode"))
    if mode in ("own", "public") and (assume_new or "--ech-mode" in flags):
        args += ["--ech-mode", mode]
        if values.get("ech_public_name"):
            args += ["--ech-public-name", values["ech_public_name"]]
    elif mode == "off" and (assume_new or "--ech-mode" in flags):
        args += ["--ech-mode", "off"]
    elif values.get("ech") == "on":
        args += ["--ech", "on"]
    if values.get("ech_domain"):
        args += ["--ech-domain", values["ech_domain"]]
    if values.get("congestion"):
        args += ["--congestion", values["congestion"]]
    if values.get("bbr_profile"):
        args += ["--bbr-profile", values["bbr_profile"]]
    return args


def redact_args(args: list[str], secret_flags: tuple[str, ...] = ("--obfs",)) -> list[str]:
    """回显给前端的命令里把**口令**打码（它们是口令，不是路径）。

    `secret_flags` 默认只挡 obfs（建节点）；分流写出站时传 `("--pass", "--obfs")`
    —— 口令绝不出现在 `command` 数组里（它会被前端画到界面上，也可能进日志）。
    """
    out: list[str] = []
    hide = False
    for a in args:
        if hide:
            out.append("***")
            hide = False
            continue
        out.append(a)
        if a in secret_flags:
            hide = True
    return out


# =========================================================================== 端口自动挑选
def _range_of(raw: dict) -> tuple[int, int, str]:
    """一条 `server nodes` 记录 → 它占用的端口区间 (start, end, why)。

    优先用 kctl 新给的 `hop{enabled,range,first_port,range_length}`；老 kctl 没有
    `hop` 就从 `listen` 自己解析（`:30000-30009` / `[::]:32112` / `0.0.0.0:443`）。
    区间是**整段占用**：内核的 nft REDIRECT 会把整段收走，不只是首端口。
    """
    raw = raw if isinstance(raw, dict) else {}
    hop = raw.get("hop") if isinstance(raw.get("hop"), dict) else {}
    name = _str(raw.get("name")) or "?"
    if hop:
        try:
            first = _int(hop.get("first_port"))
            length = _int(hop.get("range_length")) or 1
            if hop.get("enabled") and _str(hop.get("range")):
                m = re.match(r"^(\d+)-(\d+)$", _str(hop.get("range")))
                if m:
                    return int(m.group(1)), int(m.group(2)), name
            if first:
                return first, first + max(length, 1) - 1, name
        except Exception:                        # noqa: BLE001 - 字段坏了就退回 listen
            pass
    m = re.search(r":(\d+)(?:-(\d+))?$", _str(raw.get("listen")))
    if not m:
        return 0, 0, name
    first = int(m.group(1))
    return first, (int(m.group(2)) if m.group(2) else first), name


def _server_node_ranges() -> list[dict]:
    """本机所有节点已占用的端口区间（只读 `server nodes`；读不到返回空 + 不假装）。"""
    try:
        data = kernelcli.data(KERNEL, "server", "nodes", timeout=30)
    except kernelcli.CliError:
        return []
    out: list[dict] = []
    for raw in (data.get("nodes") or []):
        start, end, name = _range_of(raw)
        if start and end:
            out.append({"node": name, "start": start, "end": end,
                        "range": f"{start}-{end}"})
    return out


def _overlaps(start: int, end: int, ranges: list[dict]) -> dict | None:
    for r in ranges:
        if start <= r["end"] and end >= r["start"]:
            return r
    return None


def find_free_ports(count: int, min_port: int | None = None,
                    max_port: int | None = None, proto: str = "both") -> dict:
    """调 `kctl server ports free` 找连续空闲端口（PCC 不自己探测，只消费内核结果）。

    * 内核没有这条命令（老 kctl）→ 抛 `UNSUPPORTED`（前端按钮本来就置灰，这是兜底）；
    * 内核回 CONFLICT（找不到连续窗口）→ 原样透传（带 skipped / suggestion）；
    * **再避开本机已有节点占用的区间**：`server ports free` 只看正在监听的端口，
      已停止节点的 yaml 区间不在它的 bind 探测里，所以这里用 `server nodes` 的
      `hop{}` 做二次过滤，撞上就把 `--min` 抬到该区间之后重试（最多 6 次）。
    """
    if not (1 <= _int(count) <= 100):
        raise kernelcli.CliError(KERNEL, "INVALID_ARGUMENT",
                                 f"要几个端口要是 1-100 的整数，收到 {count!r}")
    avail = ports_free_availability()
    if not avail["supported"]:
        raise kernelcli.CliError(KERNEL, "UNSUPPORTED", avail["reason"])
    proto = _str(proto) or avail.get("proto") or "both"
    if proto not in ("udp", "tcp", "both"):
        raise kernelcli.CliError(KERNEL, "INVALID_ARGUMENT",
                                 "探测协议只允许 udp / tcp / both")
    lo = _int(min_port) or avail["min"]
    hi = _int(max_port) or avail["max"]
    if lo < 1024 or hi > 65535 or lo > hi:
        raise kernelcli.CliError(KERNEL, "INVALID_ARGUMENT",
                                 f"端口窗口非法：{lo}-{hi}（要求 1024 ≤ min ≤ max ≤ 65535）")
    avoid = _server_node_ranges()
    avoided: list[dict] = []
    data: dict = {}
    for attempt in range(1, 7):
        doc = kernelcli.call(KERNEL, "server", "ports", "free",
                             "--count", str(int(count)), "--min", str(lo),
                             "--max", str(hi), "--proto", proto, timeout=60)
        data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
        try:
            start = int(data.get("start"))
            end = int(data.get("end"))
        except (TypeError, ValueError):
            raise kernelcli.CliError(KERNEL, "INTERNAL",
                                     "kctl server ports free 返回里没有 start/end")
        clash = _overlaps(start, end, avoid)
        if clash is None:
            data = dict(data)
            data["avoided_node_ranges"] = avoided
            data["attempts"] = attempt
            data["requested"] = {"count": int(count), "min": lo, "max": hi, "proto": proto}
            return data
        avoided.append(clash)
        lo = clash["end"] + 1
        if lo + int(count) - 1 > hi:
            raise kernelcli.CliError(
                KERNEL, "CONFLICT",
                f"内核能挑到的空闲区间都落在已有节点的端口上（如 {clash['node']} "
                f"的 {clash['range']}）；换个扫描窗口或先改/删那个节点", data)
    raise kernelcli.CliError(KERNEL, "CONFLICT",
                             "连续撞上已有节点占用的端口区间，换个扫描窗口再试", data)


def check_port(port: int, hop_start: int | None = None,
               hop_end: int | None = None) -> dict:
    """校验"我想用的端口能不能用"（端口字段的「自动挑一个」旁边的实时校验）。

    三类冲突，全部给**人话原因 + 建议值**（用户原话："我自己手动填写端口，
    它也会有各种问题"）：
      1. 本机已有节点的监听/跳跃区间（整段都算占用，含**已停止**节点的 yaml）；
      2. 当前机器上真被别的程序占着的端口（`kctl server ports free --count 1` 探测）；
      3. 端口与跳跃区间不联动（起点必须等于端口，内核硬要求）。
    """
    p = _int(port)
    reasons: list[dict] = []
    suggestion = None
    ranges = _server_node_ranges()
    if p < 1 or p > 65535:
        reasons.append({"kind": "range",
                        "message": f"端口要在 1-65535 之间（收到 {port!r}）"})
    else:
        if p < 1024:
            reasons.append({"kind": "privileged",
                            "message": f"端口 {p} < 1024 是系统保留端口，内核/服务用户一般绑不上，"
                                       "建议用 10000 以上"})
        clash = _overlaps(p, p, ranges)
        if clash:
            reasons.append({"kind": "node_range",
                            "node": clash["node"], "range": clash["range"],
                            "message": f"端口 {p} 落在节点 {clash['node']} 的监听/跳跃区间 "
                                       f"{clash['range']} 内：内核会把整段端口收走，换个区间外的端口"})
        # 真占用探测：从 p 起找第一个空闲端口；等于 p 就是空闲
        avail = ports_free_availability()
        if avail["supported"]:
            try:
                doc = kernelcli.call(KERNEL, "server", "ports", "free",
                                     "--count", "1", "--min", str(max(p, 1024)),
                                     "--max", "65535", "--proto", "both", timeout=60)
                data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
                got = _int(data.get("start"))
                if got and got != p:
                    why = ""
                    for sk in (data.get("skipped") or []):
                        for b in (sk.get("blocked") or []):
                            if _int(b.get("port")) == p:
                                why = _str(b.get("why"))
                    suggestion = got
                    reasons.append({
                        "kind": "occupied",
                        "message": f"端口 {p} 当前不可用：{why or '已被别的程序监听/绑定'}"
                                   f"；最近的空闲端口是 {got}"})
            except kernelcli.CliError as e:
                if e.code == "CONFLICT":
                    reasons.append({"kind": "occupied",
                                    "message": f"端口 {p} 当前不可用：{e.message or '被占用'}"})
                # 其它错误（超时/依赖）不臆断端口好坏，跳过这条
        # 跳跃区间联动：起点必须等于端口
        if hop_start not in (None, "", 0) or hop_end not in (None, "", 0):
            try:
                hs, he = int(hop_start or 0), int(hop_end or 0)
            except (TypeError, ValueError):
                hs = he = -1
            if hs < 1024 or he > 65535 or hs > he:
                reasons.append({"kind": "hop_range",
                                "message": f"跳跃区间 {hop_start}-{hop_end} 不合法"
                                           "（1024 ≤ 起点 ≤ 终点 ≤ 65535）"})
            elif hs != p:
                reasons.append({"kind": "hop_start",
                                "message": f"跳跃起点（{hs}）必须等于监听端口（{p}）："
                                           "内核规定跳跃时主监听端口恒为区间起点，不一致会 exit 2 拒绝"})
            elif he - hs > 10000:
                reasons.append({"kind": "hop_span",
                                "message": f"跳跃跨度 {he - hs} 个端口超过 10000 上限"})
            else:
                clash = _overlaps(hs, he, ranges)
                if clash:
                    reasons.append({"kind": "node_range",
                                    "node": clash["node"], "range": clash["range"],
                                    "message": f"跳跃区间 {hs}-{he} 与节点 {clash['node']} 的 "
                                               f"{clash['range']} 重叠"})
    return {
        "port": p,
        "ok": not reasons,
        "free": not any(r["kind"] == "occupied" for r in reasons),
        "reasons": reasons,
        "suggestion": suggestion,
        "checked_against": [f"{r['node']} {r['range']}" for r in ranges],
        "ports_free_supported": bool(ports_free_availability()["supported"]),
    }


def create_node(values: dict) -> dict:
    """调用 `kctl server node create`（唯一写路径），把结果原样收敛回来。

    失败一律抛 `kernelcli.CliError`：调用方（api_hy2）据此把内核的原始 code/message
    映射成 HTTP 状态，**不吞掉内核的报错**（用户要知道是"已存在"还是"端口冲突"）。
    """
    flags = None
    try:
        from . import kernelcli as _kc
        caps = _kc.capabilities(KERNEL) or {}
        cmd = ((caps.get("commands") or {}).get("server.node.create") or {})
        raw = cmd.get("options") if isinstance(cmd.get("options"), list) else None
        if raw is not None:
            flags = {_str(x) for x in raw if _str(x).startswith("--")}
    except Exception:                            # noqa: BLE001 - 能力清单读不到就按新契约发
        flags = None
    args = create_args(values, flags)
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
            # 四个可选能力：内核的面板 payload 里通常不回这几项（它只回
            # created/name/file/cert/key/sni/port/obfs/bandwidth/unit/...），
            # 所以这里优先用内核回的，回不了就回显"PCC 实际请求的值"，
            # 绝不用一个漂亮的默认值糊弄（用户要能核对到底生效了什么）。
            "hop": _str(data.get("hop")) or values.get("hop", ""),
            # 填个数自动挑到的区间（内核回的是 hop=区间；hop_count 是用户填的个数）
            "hop_count": _int(values.get("hop_count")),
            "hop_pick": (data.get("hop_pick")
                         if isinstance(data.get("hop_pick"), dict) else None),
            "ech": _str(data.get("ech")) or values.get("ech", ""),
            "ech_mode": (_str(data.get("ech_mode")) or values.get("ech_mode", "")),
            "ech_public_name": (_str(data.get("ech_public_name"))
                                or values.get("ech_public_name", "")),
            # ⭐ 客户端要的 configList（base64，来自 pem 的 ECH CONFIGS 块）：
            #    内核 create payload 直接带回来，前端"一键复制"用它，不需要再查一次。
            "ech_config_list": _str(data.get("ech_config_list")),
            "ech_dns_verified": data.get("ech_dns_verified"),
            "ech_domain": (_str(data.get("ech_domain")) or values.get("ech_domain", "")),
            "congestion": (_str(data.get("congestion"))
                           or values.get("congestion", "")),
            "bbr_profile": (_str(data.get("bbr_profile"))
                            or values.get("bbr_profile", "")),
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
                   "点上面的「立即启动」即可（等价 `kctl server node start --name <节点>`）；"
                   "启动失败会原样显示内核 FATAL 原文。"]),
    }


# =========================================================================== 聚合
def collect(role: str | None = None, node: str | None = None) -> dict:
    """返回 HY2 的节点 / 中继 / 分流只读视图 + 写能力（`ops`）。

    **不写任何文件**：写能力只查 kctl 的 capabilities（"能不能写"），真写发生在
    `api_hy2` 的四个写端点里，而且仍然是透传给 kctl。
    """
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
        view["relay"]["ops"] = relay_write_availability()
        view["relay"]["wizard"] = relay_wizard(view["relay"], view["relay"]["ops"])
        view["shunt"]["reason"] = view["reason"]
        # 出站/分流的展示模型跟着说同一个原因（不是"没有出站"，是"读不到"）
        view["egress"]["unavailable_reason"] = view["reason"]
        view["egress"]["ops"] = shunt_write_availability()   # 必然 available=false + 原因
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
    # 中继服务端的**真相**只认 `server relay server show`：relay list 的 server 块在
    # relay-server.conf 不存在时会回退到本机 default 节点（那是模板值，不是用户配的）。
    # relay list 继续负责映射与单元状态；两者冲突以 show 为准，并把差异写进 notes。
    _merge_relay_server_truth(view["relay"], partial_fields)
    # 中继的写能力 + 三步向导状态：**同一份** kctl capabilities 真值（缺能力就置灰 + 原因）
    view["relay"]["ops"] = relay_write_availability()
    view["relay"]["wizard"] = relay_wizard(view["relay"], view["relay"]["ops"])
    view["relay"]["protos"] = [{"id": p, "note": RELAY_PROTO_NOTES[p]} for p in RELAY_PROTOS]
    view["relay"]["apply_states"] = {k: dict(v) for k, v in RELAY_APPLY_STATES.items()}
    view["relay"]["probe_states"] = {k: dict(v) for k, v in RELAY_PROBE_STATES.items()}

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

    # ---- 防火墙：只为了回答"这个节点的首端口放行了吗"
    #      （端口跳跃时宿主侧只需首端口，云安全组要整段 —— 内核的 notes 会讲）
    try:
        fw = kernelcli.data(KERNEL, "server", "firewall", timeout=30)
        got_any = True
        by_node: dict[str, dict] = {}
        for raw in (fw.get("nodes") or []):
            if isinstance(raw, dict) and _str(raw.get("name")):
                by_node[_str(raw["name"])] = raw
        # 每节点的判定：新版 kctl 在 `server nodes` 里已经给了 firewall{}（同一次探测），
        # 老 kctl 没有 → 用这条命令的结果补上。**只在缺的时候补**，不覆盖节点自带的值
        # （两处万一不一致，以 kctl `server nodes` 的为准，因为它是那一条命令亲眼读的）。
        for n in view["nodes"]:
            hit = by_node.get(n["name"])
            nfw = n.get("firewall") if isinstance(n.get("firewall"), dict) else {}
            if isinstance(hit, dict):
                if n.get("first_port_open") is None:
                    n["first_port_open"] = bool(hit.get("first_port_open"))
                hr = hit.get("hop_range_open")
                if n.get("hop_range_open") is None:
                    n["hop_range_open"] = (None if hr is None else bool(hr))
                # 节点自带块里没有 auto_rules（老 kctl）→ 用探测结果里按区间算出来的
                if not nfw.get("auto_rules") and hit.get("auto_rules"):
                    nfw["auto_rules"] = [
                        {"backend": _str(r.get("backend")), "port": _int(r.get("port")),
                         "proto": _str(r.get("proto")), "v6": bool(r.get("v6")),
                         "raw": _str(r.get("raw"))}
                        for r in (hit.get("auto_rules") or []) if isinstance(r, dict)]
                    nfw["auto_rule_count"] = len(nfw["auto_rules"])
            if isinstance(nfw, dict) and nfw:
                if not nfw.get("backend"):
                    nfw["backend"] = _str(fw.get("backend"))
                n["firewall"] = nfw
        auto_rules = [{
            "backend": _str(r.get("backend")), "port": _int(r.get("port")),
            "proto": _str(r.get("proto")), "v6": bool(r.get("v6")), "raw": _str(r.get("raw")),
        } for r in (fw.get("auto_rules") or []) if isinstance(r, dict)]
        view["firewall"] = {
            "available": True,
            "reason": "",
            "backend": _str(fw.get("backend")),
            "backends_active": [str(x) for x in (fw.get("backends_active") or [])],
            "active": fw.get("active"),
            # 内核的 notes 里有两条是**云厂商侧**的提醒（"云安全组要整段放行" /
            # "NAT 网关在主机之外"）。那是服务器服务商的控制台策略，不属于本机可用性：
            # 产品决定界面不展示（用户原话"这个可以不显示，不然看起来不简洁"）。
            # 原文挪进 diagnostic_notes —— JSON 里仍可查，界面不画。
            "notes": [n for n in (_clean_firewall_note(str(x))
                                  for x in (fw.get("notes") or [])) if n][:10],
            "diagnostic_notes": [str(x) for x in (fw.get("notes") or [])
                                 if _is_external_firewall_note(str(x))][:10],
            "ports_open_count": _int(fw.get("ports_open_count")),
            # pcc-auto 标记的规则（allow 加的；deny 只删这些）+ 独立表是否在
            "auto_rules": auto_rules,
            "auto_rules_count": len(auto_rules),
            "pcc_auto_table_present": bool(fw.get("pcc_auto_table_present")),
            "marker_prefix": _str(fw.get("marker_prefix")) or "pcc-auto-",
        }
    except kernelcli.CliError as e:
        # 读不到防火墙 ≠ 端口没放行：把 None 留着，前端显示"—（没读到）"。
        # 老 kctl 没有这条命令（UNSUPPORTED / INVALID_ARGUMENT）属于"这台机器没这个能力"，
        # 不算 partial —— 否则每个老部署一进页面就顶一条黄条，真正的字段缺失反而看不见。
        view["firewall"]["available"] = False
        view["firewall"]["reason"] = _clearly(e, "防火墙状态")
        if e.code not in ("UNSUPPORTED", "INVALID_ARGUMENT"):
            partial_fields.append(f"firewall: {e.code}")

    # 放行/撤销的写能力 + 影响预览模板：与只读探测分开（"能读"不等于"能写"）。
    # 这是纯函数 + capabilities 查询，读不到防火墙探测时也要给前端（按钮要能灰得有道 理）。
    fw_ops = firewall_ops_availability()
    view["firewall"]["ops"] = fw_ops
    view["firewall"]["impact_templates"] = {b: tpl for b, tpl in FIREWALL_WILL_DO.items()}
    view["firewall"]["deny_templates"] = {b: tpl for b, tpl in FIREWALL_DENY_DO.items()}
    view["firewall"]["wont_touch"] = list(FIREWALL_WONT_TOUCH)
    view["firewall"]["backends"] = dict(FIREWALL_BACKEND_ONELINERS)
    view["firewall"]["cloud_security_group"] = {
        "required": True, "text": CLOUD_SECURITY_GROUP_NOTE,
        "how": ("去云厂商控制台 → 该实例的「安全组/防火墙」→ 入站规则 → "
                "放行 UDP <端口>（跳跃区间要整段）；这一步 PCC 做不了，也没有 API 授权。"),
    }

    # ---- 统计 / 状态收敛
    view["counts"] = {
        "nodes": len(view["nodes"]),
        "nodes_active": sum(1 for n in view["nodes"] if n["active"]),
        "nodes_never_started": sum(1 for n in view["nodes"]
                                   if not n["active"] and n["enabled"] not in ("enabled", "enabled-runtime")),
        "relay_mappings": len(view["relay"]["mappings"]),
    }
    view["node_ops"] = node_ops_availability()
    # 「出站与分流」的展示模型：由上面读到的 shunt 原始结构**纯函数**收敛而来，
    # 不额外调 kctl、不做第二次解析（前端只画，不在前端再算一遍"条件 → 出口"）。
    # 写能力（加出站/加规则/删规则/应用）单独查一次 kctl capabilities：它决定前端
    # 的按钮是亮着还是灰着 + 灰着的原因。与只读数据分开，是因为"能读"不等于"能写"
    # （老 kctl 只有 show）。
    view["egress"] = shunt_display(view["shunt"], shunt_write_availability())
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
    # 「云安全组 / NAT 网关」这类**主机之外**的策略不再进顶层 notes（界面不展示）：
    # 它仍然保留在 view["firewall"]["cloud_security_group"] 里供诊断/API 消费。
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

# ================================================================ 单节点导出 / 分享
# 用户需求（原话要点）：「单节点分享（仅 HY2 协议）：能给同一份节点配置生成不同客户端的配置/
# 拉取链接 —— 我要在 M（mihomo）、SB（sing-box）、X（xray）里连这个 HY2 节点。界面上多几个按钮，
# 点一下出拉取链接或客户端配置」。
#
# 两条硬边界照旧：
#   * **PCC 不生成任何代理配置**：四类片段全部来自内核 `kctl server node export`（唯一实现）；
#     PCC 只做参数校验、脱敏策略透传、把结果排成卡片要的形状。
#   * **拿不到就说拿不到**：kctl 缺这条命令 → `available:false` + reason（前端置灰）。
#
# 订阅链接走**用户自己的分享服务**（proxy-share-service，9443）：`share.create` 把 kctl 导出的
# 单节点内容发布成 `/share/<token>`，可单独 revoke（复用既有 share.manage），scope 恒为
# single-node（内容就是这一个节点，不是四合一）。

#: 导出格式（与 kctl 的 `--format` 同源）
EXPORT_FORMATS = ("hysteria", "mihomo", "sing-box", "xray", "share-url")
#: 卡片顺序（all 由前端按这个顺序展示）
EXPORT_FORMAT_ORDER = ("hysteria", "mihomo", "sing-box", "xray")
#: 订阅链接支持的内核格式（hysteria 原生只认配置文件/链接；xray 核心没有订阅/URL 拉取机制）
SUBSCRIPTION_FORMATS = ("mihomo", "sing-box", "xray", "hysteria")
SUBSCRIPTION_UNSUPPORTED = {
    "hysteria": ("hysteria 原生客户端没有订阅/URL 拉取机制（它只认配置文件或 hysteria2:// 链接），"
                 "所以这一栏不给订阅链接——请用上面的「节点配置」或分享链接"),
    "xray": ("xray 核心本身没有订阅/URL 拉取机制（订阅是 v2rayN / v2rayA 这类客户端的活），"
             "所以这一栏不给订阅链接——请用上面的「节点配置」，那是**整份**配置，"
             "存成 json 直接 `xray run -c` 就能跑"),
}
#: 订阅内容的媒体类型（分享服务按它回 Content-Type）
_SUB_CONTENT_TYPES = {
    "mihomo": "text/yaml; charset=utf-8",
    "sing-box": "application/json; charset=utf-8",
    "share-url": "text/plain; charset=utf-8",
}
#: 分享服务里用来认领"这条分享是不是这个节点的这一种格式"的 meta 标记
SHARE_SOURCE = "kctl-node-export"
#: 订阅范围：single（就这一个节点）/ all（全部节点）。**内容都来自内核逐节点导出**，
#: PCC 在 all 里只做「拼接」（写一个顶层 proxies: / 合并 outbounds），不重新生成配置。
SUBSCRIPTION_SCOPES = ("single", "all")
#: all 范围下**能聚合**的格式：mihomo 的 proxies 列表与 sing-box 的 outbounds 都是天然可拼的；
#: hysteria 原生没有订阅机制、xray 是整份客户端配置（拼起来没有意义）→ 如实不给。
ALL_NODE_SUBSCRIPTION_FORMATS = ("mihomo", "sing-box")
#: all 范围在分享服务 meta 里的"节点"标记（single 时就是节点名）
ALL_NODES_SHARE_NODE = "all-nodes"
#: all 范围下不能聚合的格式的说明
ALL_NODES_UNSUPPORTED = {
    "hysteria": ("全节点订阅只有 mihomo / sing-box 能聚合：hysteria 原生客户端没有订阅机制，"
                 "它只认单个配置文件或 hysteria2:// 链接"),
    "xray": ("全节点订阅只有 mihomo / sing-box 能聚合：xray 的导出是**整份**客户端配置，"
             "把多份配置拼在一起没有意义（订阅是 v2rayN/v2rayA 那类客户端的活）"),
}


def _merge_node_configs(fmt: str, parts: list[tuple[str, str]]) -> tuple[str, str]:
    """把多个节点、同一种格式的内核导出**拼接**成一份；返回 (content, 错误原因)。

    只在 all 范围用，且**只做拼接**（PCC 不生成任何代理配置）：
      * mihomo：每份都是 `proxies:` 开头 + 缩进条目 → 丢头行、保留条目，最后只写一个顶层
        `proxies:`（两个顶层 `proxies:` 会让 YAML 变成非法/后者覆盖前者）；
      * sing-box：每份是 `{"outbounds": [...]}` → 合并数组（tag 必须唯一，否则客户端会歧义）。
    任何一份形状不对 → 报错（宁可 400/unsupported，也不输出一份"看起来像"的假配置）。
    """
    import json  # 局部导入：single 范围不需要它（这个模块其它地方也没用到 json）
    if not parts:
        return "", "没有任何节点的导出可用"
    if fmt == "mihomo":
        entries: list[str] = []
        for name, cfg in parts:
            lines = (cfg or "").splitlines()
            if not lines or not lines[0].strip().startswith("proxies:"):
                return "", (f"节点 {name} 的 mihomo 片段不是以 `proxies:` 开头"
                            "（内核输出形状变了？PCC 不自己拼配置）")
            body = "\n".join(lines[1:]).rstrip()
            if body.strip():
                entries.append(body)
        if not entries:
            return "", "所有节点的 mihomo 片段都是空的"
        return "proxies:\n" + "\n".join(entries) + "\n", ""
    if fmt == "sing-box":
        merged: list = []
        tags: set[str] = set()
        for name, cfg in parts:
            try:
                doc = json.loads(cfg or "")
            except Exception:                    # noqa: BLE001 - 内核给的不是 JSON
                return "", f"节点 {name} 的 sing-box 片段不是合法 JSON"
            obs = doc.get("outbounds") if isinstance(doc, dict) else None
            if not isinstance(obs, list):
                return "", f"节点 {name} 的 sing-box 片段里没有 outbounds 数组"
            for ob in obs:
                tag = _str((ob or {}).get("tag")) if isinstance(ob, dict) else ""
                if tag and tag in tags:
                    return "", (f"两个节点的 sing-box outbound tag 都是 {tag}："
                                "tag 必须唯一，否则客户端无法区分（请先给节点改名）")
                if tag:
                    tags.add(tag)
                merged.append(ob)
        if not merged:
            return "", "所有节点的 sing-box 片段都是空的"
        return json.dumps({"outbounds": merged}, ensure_ascii=False, indent=2) + "\n", ""
    return "", f"{fmt} 不支持全节点聚合"


def export_capability() -> str:
    """导出/分享需要的角色能力：服务端角色 = `nodes.manage`（能看节点就能看它的导出）；客户端只读。"""
    try:
        current = role_mod.current()
    except Exception:                            # noqa: BLE001
        current = ""
    return "cores.client.edit" if current == role_mod.CLIENT else "nodes.manage"


def _export_ops_unknown(reason: str = "尚未查询 kctl 能力") -> dict:
    return {
        "available": False,
        "reason": reason,
        "kctl": "",
        "capability": export_capability(),
        "ops": {"export": False, "subscription": False},
        "formats": [{"id": f, "label": EXPORT_FORMAT_LABELS[f]} for f in EXPORT_FORMAT_ORDER],
        "notes": [],
    }


EXPORT_FORMAT_LABELS = {
    "hysteria": "hysteria 原生（官方客户端，支持 ECH 与端口跳跃）",
    "mihomo": "mihomo / Clash.Meta（proxies 片段）",
    "sing-box": "sing-box（outbounds 片段）",
    "xray": "xray（≥26.x，协议名 hysteria：整份客户端配置）",
    "share-url": "分享链接（hysteria2:// URI）",
}


def export_availability(caps: dict | None = None) -> dict:
    """导出能力：真源 = kctl capabilities 的 `server.node.export`。

    订阅链接额外依赖分享服务（PCC 只经它的管理 API，不自己托管 /share/）。
    """
    out = _export_ops_unknown("")
    out["kctl"] = kernelcli.find_kctl(KERNEL)
    out["notes"] = [
        "四类片段都由内核 `kctl server node export` 生成（PCC 不自己拼配置）。",
        "凭据：默认脱敏（四份配置里的口令只留前缀）；点「显示完整凭据」才会带 `--reveal` "
        "再问一次内核 —— 这一步是管理员操作，会写审计（谁在什么时候看了哪个节点的凭据）。",
        "脱敏模式连 `hysteria2://` 分享链接里的口令也一起换成前缀：复制后要替换真实口令，"
        "或者点「显示完整凭据」拿完整链接。",
        "分享链接 / 订阅链接含凭据（等价密码），页面上要按「请勿公开」处理。",
    ]
    if not out["kctl"]:
        out["reason"] = ("未找到 hysteria2 的 kctl.sh（可用 PCC_KERNEL_HYSTERIA2_KCTL 指定路径）；"
                         "没有它 PCC 不会自己拼客户端配置")
        return out
    if caps is None:
        caps = kernelcli.capabilities(KERNEL)
    if caps is None:
        out["reason"] = ("读不到 kctl 能力清单：这台机器的 kctl.sh 可能太旧（不认 --json）。"
                         "升级到带 `server node export` 的版本后刷新即可")
        return out
    cmds = caps.get("commands") or {}
    out["ops"]["export"] = bool((cmds.get("server.node.export") or {}).get("supported"))
    # 订阅链接：导出能力 + 分享服务可用 两者都要
    share_state = share_service_state()
    out["share_service"] = share_state
    out["ops"]["subscription"] = out["ops"]["export"] and share_state["ok"]
    if not out["ops"]["export"]:
        cmd = cmds.get("server.node.export") or {}
        out["reason"] = (cmd.get("reason")
                         or "这台机器上的 kctl.sh 没有 `server node export`（capabilities 里不是 "
                            "supported）；升级内核侧 kctl.sh 后刷新即可")
        return out
    out["available"] = True
    if not share_state["ok"]:
        out["notes"].append("订阅链接暂时不能生成：" + share_state["reason"])
    return out


def share_service_state() -> dict:
    """分享服务（proxy-share-service）可用性 —— 只读探测，绝不假装可用。"""
    try:
        from . import builtins as bi
    except Exception as e:                       # noqa: BLE001
        return {"ok": False, "reason": f"读不到分享服务帮助模块：{e}", "port": ""}
    try:
        env = bi._share_env()
    except Exception as e:                       # noqa: BLE001
        return {"ok": False, "reason": f"读不到分享服务配置：{e}", "port": ""}
    if not os.path.isfile("/etc/proxy-share-service/env"):
        return {"ok": False, "port": env.get("port", ""),
                "reason": "这台机器没装 proxy-share-service（/etc/proxy-share-service/env 不存在），"
                          "所以没有可发布的订阅链接"}
    try:
        code, payload = bi._share_call("GET", "/api/v1/health", timeout=6)
    except Exception as e:                       # noqa: BLE001
        return {"ok": False, "port": env.get("port", ""),
                "reason": f"分享服务探测失败：{e}"}
    if code != 200:
        return {"ok": False, "port": env.get("port", ""),
                "reason": f"分享服务 health 返回 HTTP {code}"}
    return {"ok": True, "port": env.get("port", ""), "reason": "",
            "health": payload if isinstance(payload, dict) else {}}


def validate_node_export(body: dict) -> tuple[dict, list[str]]:
    """导出参数校验（零 kctl 调用）。"""
    errors: list[str] = []
    node = _str(body.get("node") or body.get("name"))
    if not node:
        errors.append("缺少节点名")
    elif not NODE_NAME_RE.match(node):
        errors.append("节点名非法（只允许小写字母/数字/下划线/短横线，1-24 位）")
    fmt = _str(body.get("format")) or "all"
    if fmt != "all" and fmt not in EXPORT_FORMATS:
        errors.append(f"format 只支持 {'/'.join(EXPORT_FORMATS)}/all（收到 {fmt}）")
    host = _str(body.get("host"))
    if host and not re.match(r"^[A-Za-z0-9._:\[\]-]+$", host):
        errors.append("host 只能是纯 IP/域名（不含 scheme 与空格）")
    reveal = bool(body.get("reveal"))
    return {"node": node, "format": fmt, "host": host, "reveal": reveal}, errors


#: 订阅链接的分发上限（默认值必须由用户**显式选**，不存在"不过期 + 无限次"）
SUBSCRIPTION_TTL_PRESETS = [
    {"id": "1h", "label": "1 小时", "ttl_hours": 1},
    {"id": "24h", "label": "24 小时", "ttl_hours": 24},
    {"id": "7d", "label": "7 天", "ttl_hours": 168},
]
SUBSCRIPTION_MAX_USES_PRESETS = [
    {"id": "10", "label": "10 次", "max_uses": 10},
    {"id": "100", "label": "100 次", "max_uses": 100},
]
SUBSCRIPTION_TTL_MAX_HOURS = 720          # 30 天：再长就不是"临时分享"了
SUBSCRIPTION_MAX_USES_LIMIT = 100000


def validate_subscription(body: dict) -> tuple[dict, list[str]]:
    """订阅链接参数校验（零 kctl 调用）：`ttl_hours` / `max_uses` **必填且不能为 0**。

    为什么不允许 0：`/share/<token>` 是**无认证**的，ttl=0 + max_uses=0 等于点一下
    就发布一条永不过期、无限次可取的节点口令。所以 PCC 不再提供"永久/无限"选项，
    后端对 0（或缺失）直接 400 并说明原因。
    """
    errors: list[str] = []
    node = _str(body.get("node") or body.get("name"))
    if not node:
        errors.append("缺少节点名")
    elif not NODE_NAME_RE.match(node):
        errors.append("节点名非法（只允许小写字母/数字/下划线/短横线，1-24 位）")
    ttl_raw = body.get("ttl_hours")
    max_raw = body.get("max_uses")
    try:
        ttl = int(ttl_raw)
    except (TypeError, ValueError):
        ttl = 0
    try:
        uses = int(max_raw)
    except (TypeError, ValueError):
        uses = 0
    if ttl <= 0:
        errors.append(
            "ttl_hours 必须 > 0（不支持「不过期」的订阅链接：/share/<token> 无认证，"
            "永久链接等于永久泄露节点口令；请选 1h / 24h / 7d 之一）")
    elif ttl > SUBSCRIPTION_TTL_MAX_HOURS:
        errors.append(f"ttl_hours 不能超过 {SUBSCRIPTION_TTL_MAX_HOURS}（30 天）")
    if uses <= 0:
        errors.append(
            "max_uses 必须 > 0（不支持「无限次」的订阅链接：每个拉取都是一次口令分发；"
            "请选 10 / 100 次之一）")
    elif uses > SUBSCRIPTION_MAX_USES_LIMIT:
        errors.append(f"max_uses 不能超过 {SUBSCRIPTION_MAX_USES_LIMIT}")
    scope = _str(body.get("scope")) or "single"
    if scope not in SUBSCRIPTION_SCOPES:
        errors.append(f"scope 只支持 {'/'.join(SUBSCRIPTION_SCOPES)}（收到 {scope}）")
    return {"node": node, "ttl_hours": ttl, "max_uses": uses, "scope": scope}, errors


def node_export(values: dict, *, caps: dict | None = None) -> dict:
    """一份节点配置 → 四类客户端片段 + 分享链接（**只透传 kctl**，只读）。"""
    node = _str(values.get("node"))
    fmt = _str(values.get("format")) or "all"
    args = ["--name", node, "--format", fmt]
    host = _str(values.get("host"))
    if host:
        args += ["--host", host]
    reveal = bool(values.get("reveal"))
    if reveal:
        args.append("--reveal")
    doc = kernelcli.call(KERNEL, "server", "node", "export", *args, timeout=60)
    data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
    return export_view(data, values, args, export_availability(caps))


#: 脱敏模式下替换口令的值（保留"这里本来有个口令"的形状，但不泄露内容）
MASK_VALUE = "***"

#: URL 里可能带口令的 query 参数（HY2 的 hysteria2:// URI 里是 obfs-password）
_URL_SECRET_KEYS = ("obfs-password", "obfs_password", "auth", "password")


def _share_url_secrets(url: str) -> list[str]:
    """从 `hysteria2://` URI 里取出**真实口令**（脱敏前调用；返回原始与 URL 解码两种形态）。

    这是"脱敏必须真的脱敏"的最后一道保险：有些内核对 `formats[].config` 做了脱敏、
    却把完整口令留在 `share_url` 里。PCC 先把 URL 里的口令取出来，再把它们从整份响应
    （四份配置 + 链接 + warnings/notes）里抹掉 —— 用户看到的响应体不含真实口令。
    """
    if not url:
        return []
    found: list[str] = []
    m = re.match(r"^[a-zA-Z0-9+.\-]+://([^@/]+)@", url)
    if m:
        found.append(m.group(1))
        dec = urllib.parse.unquote(m.group(1))
        if dec and dec != m.group(1):
            found.append(dec)
    for key in _URL_SECRET_KEYS:
        mm = re.search(rf"[?&]{re.escape(key)}=([^&#]*)", url)
        if not mm:
            continue
        found.append(mm.group(1))
        dec = urllib.parse.unquote(mm.group(1))
        if dec and dec != mm.group(1):
            found.append(dec)
    return [s for s in dict.fromkeys(found) if s]


def mask_share_url(url: str, auth_masked: str = "", obfs_masked: str = "") -> str:
    """把 `hysteria2://` 里的 userinfo 与口令类 query 参数换成脱敏前缀。"""
    if not url:
        return ""
    out = re.sub(r"^([a-zA-Z0-9+.\-]+://)[^@/]+@",
                 lambda m: m.group(1) + (auth_masked or MASK_VALUE) + "@", url)
    for key in _URL_SECRET_KEYS:
        val = obfs_masked if key.startswith("obfs") else auth_masked
        out = re.sub(rf"([?&]{re.escape(key)}=)[^&#]*",
                     lambda m: m.group(1) + (val or MASK_VALUE), out)
    return out


def _scrub_secrets(text: str, secrets: list[str]) -> tuple[str, int]:
    """把真实口令从任意文本里抹掉（太短的串不动，避免把正常配置打成筛子）。"""
    hits = 0
    for s in secrets:
        if len(s) < 4 or s not in text:
            continue
        text = text.replace(s, MASK_VALUE)
        hits += 1
    return text, hits


def export_view(data: dict, values: dict, args: list[str], ops: dict) -> dict:
    """把 kctl 的 data 排成卡片要的形状；字段缺失就留空 + 记 note，绝不编。"""
    notes: list[str] = []
    raw_formats = data.get("formats") if isinstance(data.get("formats"), dict) else {}
    formats: list[dict] = []
    for key in EXPORT_FORMAT_ORDER:
        item = raw_formats.get(key) if isinstance(raw_formats.get(key), dict) else None
        if item is None:
            formats.append({
                "id": key, "label": EXPORT_FORMAT_LABELS[key],
                "supported": False, "reason": "内核这次没有返回这个格式（kctl 版本旧？）",
                "config": "", "share_url": "", "lang": "", "download_name": "",
                "ech": {}, "credentials_masked": False,
            })
            continue
        formats.append({
            "id": key,
            "label": item.get("label") or EXPORT_FORMAT_LABELS[key],
            "supported": bool(item.get("supported")),
            "reason": _str(item.get("reason")),
            "config": _str(item.get("config")),
            "share_url": _str(item.get("share_url")),
            "lang": _str(item.get("lang")),
            "download_name": _str(item.get("download_name")),
            "ech": item.get("ech") if isinstance(item.get("ech"), dict) else {},
            "credentials_masked": bool(item.get("credentials_masked")),
            "note": _str(item.get("note")),
        })
    share = raw_formats.get("share_url") if isinstance(raw_formats.get("share_url"), dict) else {}
    tls = data.get("tls") if isinstance(data.get("tls"), dict) else {}
    ech = tls.get("ech") if isinstance(tls.get("ech"), dict) else {}
    gate = ech.get("gate") if isinstance(ech.get("gate"), dict) else {}
    hop = data.get("hop") if isinstance(data.get("hop"), dict) else {}
    auth = data.get("auth") if isinstance(data.get("auth"), dict) else {}
    obfs = data.get("obfs") if isinstance(data.get("obfs"), dict) else {}
    if not formats:
        notes.append("内核没有返回任何格式")
    # ---- 脱敏：`masked=true` 时**必须**连 share_url 一起脱敏（内核可能只在 config 里脱敏）
    masked = bool(data.get("masked"))
    raw_share_url = _str(data.get("share_url"))
    auth_masked = _str(auth.get("password_masked"))
    obfs_masked = _str(obfs.get("password_masked"))
    secrets: list[str] = []
    if masked:
        for u in [raw_share_url] + [_str(f.get("share_url")) for f in formats]:
            secrets.extend(_share_url_secrets(u))
        secrets = list(dict.fromkeys(secrets))
    share_url = mask_share_url(raw_share_url, auth_masked, obfs_masked) if masked else raw_share_url
    scrubbed: list[str] = []
    if masked:
        for f in formats:
            f["share_url"] = mask_share_url(_str(f.get("share_url")), auth_masked, obfs_masked)
            cfg, hits = _scrub_secrets(_str(f.get("config")), secrets)
            if hits:
                # 内核漏脱敏的兜底：把真口令从配置里抹掉，并如实标记"这份的凭据已脱敏"
                f["config"] = cfg
                f["credentials_masked"] = True
                scrubbed.append(f["id"])
        notes.append(
            "脱敏模式：四份配置里的口令与 `hysteria2://` 分享链接里的授权密码/obfs 口令"
            "都已换成前缀（`***` 或 `前缀…`）——复制链接后要替换真实口令；"
            "要能直接用的完整内容请点「显示完整凭据」（管理员，会写审计）。")
    # 每种客户端能不能携带 tls.ech（真源 = 内核实测结论）
    clients = gate.get("clients") if isinstance(gate.get("clients"), dict) else {}
    ech_clients = {k: {"supported": bool((v or {}).get("supported")),
                       "field": _str((v or {}).get("field")),
                       "reason": _str((v or {}).get("reason"))}
                   for k, v in clients.items()} if clients else {}
    return {
        "node": _str(data.get("name")) or _str(values.get("node")),
        "file": _str(data.get("file")),
        "host": _str(data.get("host")),
        "port": _int(data.get("port")),
        "port_spec": _str(data.get("port_spec")),
        "hop": {
            "enabled": bool(hop.get("enabled")),
            "range": _str(hop.get("range")),
            "first_port": _int(hop.get("first_port")),
            "range_length": _int(hop.get("range_length")),
        },
        "auth": {"auth_type": _str(auth.get("auth_type")) or "password",
                 "password_set": bool(auth.get("password_set")),
                 "password_masked": _str(auth.get("password_masked")),
                 "revealed": bool(auth.get("reveal"))},
        "obfs": {"type": _str(obfs.get("type")) or "none",
                 "enabled": bool(obfs.get("enabled")),
                 "password_set": bool(obfs.get("password_set")),
                 "password_masked": _str(obfs.get("password_masked"))},
        "tls": {
            "sni": _str(tls.get("sni")),
            "insecure": bool(tls.get("insecure")),
            "pin_sha256": _str(tls.get("pin_sha256")),
            "cert_mode": _str(tls.get("cert_mode")),
            "cert_trusted": bool(tls.get("cert_trusted")),
            "ech": {
                "enabled": bool(ech.get("enabled")),
                "public_name": _str(ech.get("public_name")),
                "gate_active": bool(gate.get("active")),
                "policy": _str(gate.get("policy")),
                "clients": ech_clients,
                "unsupported_reason": _str(gate.get("unsupported_reason")),
            },
        },
        "formats": formats,
        "share_url": share_url,
        # 这条 URL 现在还带不带**真实**口令（true = 复制即可用；false = 已脱敏，要替换）
        "share_url_contains_credentials": bool(share_url) and not masked,
        "share_url_masked": bool(masked and share_url != raw_share_url),
        # 内核漏脱敏、被 PCC 兜底抹掉的格式（空数组 = 内核自己脱敏到位）
        "credentials_scrubbed_in": scrubbed,
        "share_url_note": _str(share.get("reason")),
        "contains_credentials": True,
        "masked": masked,
        "warnings": [_scrub_secrets(w, secrets)[0]
                     for w in (data.get("warnings") or []) if isinstance(w, str)],
        "notes": ([_scrub_secrets(n, secrets)[0]
                   for n in (data.get("notes") or []) if isinstance(n, str)] + notes),
        "ops": {"export": bool((ops.get("ops") or {}).get("export")),
                "subscription": bool((ops.get("ops") or {}).get("subscription")),
                "reason": _str(ops.get("reason")),
                "share_service": ops.get("share_service") or {}},
        "kctl": {"args": args, "code": "OK"},
    }


# ---------------------------------------------------------------- 订阅链接（分享服务）
def _share_list_hysteria2() -> tuple[list[dict], str]:
    """列出分享服务里 provider=hysteria2 的分享；返回 (shares, 错误原因)。"""
    try:
        from . import builtins as bi
    except Exception as e:                       # noqa: BLE001
        return [], f"读不到分享服务帮助模块：{e}"
    try:
        code, payload = bi._share_call("GET", "/api/v1/shares?provider=hysteria2", timeout=15)
    except Exception as e:                       # noqa: BLE001
        return [], f"分享服务不可用：{e}"
    if code != 200:
        return [], f"分享服务列取失败（HTTP {code}）"
    shares = payload.get("shares") if isinstance(payload, dict) else None
    return (shares if isinstance(shares, list) else []), ""


def _share_find(shares: list[dict], node: str, fmt: str,
                scope: str = "single-node") -> dict | None:
    """在同 provider 的分享里找"同节点 + 同格式 + 同范围"的那一条（幂等复用）。

    `scope` 也参与匹配：全节点订阅的 meta node 是 `all-nodes`，而节点名**也允许**
    叫 `all-nodes` —— 只按 node 匹配会把两者认成同一条，复用出错误的内容。
    """
    for s in shares:
        meta = s.get("meta") if isinstance(s.get("meta"), dict) else {}
        if (_str(meta.get("node")) == node and _str(meta.get("format")) == fmt
                and _str(meta.get("source")) == SHARE_SOURCE
                and (_str(meta.get("scope")) or "single-node") == scope
                and s.get("enabled", True)):
            return s
    return None


def _share_create(node: str, fmt: str, content: str, *, ttl_hours: int,
                  max_uses: int, scope: str = "single-node") -> tuple[dict | None, str]:
    # 最后一道闸：0/0 = 永久 + 无限次公开链接，PCC 任何路径都不发这种请求
    if int(ttl_hours or 0) <= 0 or int(max_uses or 0) <= 0:
        return None, ("拒绝创建「永久 + 无限次」的分享（ttl 与 max_uses 必须 > 0）："
                      "分享链接无认证，永久链接等于永久泄露节点口令")
    try:
        from . import builtins as bi
    except Exception as e:                       # noqa: BLE001
        return None, f"读不到分享服务帮助模块：{e}"
    body = {
        "provider": "hysteria2",
        "type": "node",
        "content": content,
        "content_encoding": "utf-8",
        "content_type": _SUB_CONTENT_TYPES.get(fmt, "text/plain; charset=utf-8"),
        "meta": {"kernel": KERNEL, "node": node, "format": fmt, "source": SHARE_SOURCE,
                 "scope": scope, "owner": "pcc", "tag": node},
        "ttl": int(ttl_hours) * 3600,
        "max_uses": int(max_uses),
    }
    try:
        code, payload = bi._share_call("POST", "/api/v1/shares", body, timeout=20)
    except Exception as e:                       # noqa: BLE001
        return None, f"分享服务不可用：{e}"
    if code not in (200, 201):
        return None, f"分享服务创建失败（HTTP {code}）：{payload}"
    return (payload if isinstance(payload, dict) else {}), ""


def _all_nodes_subscriptions(*, node: str, formats: list[str], ttl_hours: int,
                             max_uses: int, state: dict, caps: dict | None,
                             host: str = "") -> dict:
    """**全节点**订阅：逐节点 `server node export` → 只拼接 → 发布到分享服务。

    为什么这里是"拼接"而不是"生成"：mihomo 的导出是 `proxies:` + 条目、sing-box 的导出是
    `{"outbounds":[...]}` —— 拼起来用的仍然是**内核给的片段**（PCC 只负责让顶层只有一个
    `proxies:` / 合并 outbounds 数组）。hysteria / xray 如实不给（见 ALL_NODES_UNSUPPORTED）。
    """
    out_formats: dict[str, dict] = {}
    notes: list[str] = []
    created = 0
    try:
        data = kernelcli.data(KERNEL, "server", "nodes", timeout=30)
    except kernelcli.CliError as e:
        reason = _clearly(e, "节点列表")
        for fmt in formats:
            out_formats[fmt] = {"supported": False, "url": "", "scope": "all-nodes",
                                "reason": reason}
        return {"node": node, "scope": "all-nodes", "available": False, "reason": reason,
                "share_service": state, "formats": out_formats, "notes": notes,
                "ttl_hours": ttl_hours, "max_uses": max_uses, "contains_credentials": True}
    names = [_str(n.get("name")) for n in (data.get("nodes") or [])
             if isinstance(n, dict) and _str(n.get("name"))]
    if not names:
        reason = "这台机器上还没有节点，全节点订阅没有内容可发布"
        for fmt in formats:
            out_formats[fmt] = {"supported": False, "url": "", "scope": "all-nodes",
                                "reason": reason}
        return {"node": node, "scope": "all-nodes", "available": False, "reason": reason,
                "share_service": state, "formats": out_formats, "notes": notes,
                "ttl_hours": ttl_hours, "max_uses": max_uses, "contains_credentials": True}

    shares, list_err = _share_list_hysteria2()
    if list_err:
        notes.append(list_err)
    for fmt in formats:
        if fmt not in ALL_NODE_SUBSCRIPTION_FORMATS:
            out_formats[fmt] = {"supported": False, "url": "", "scope": "all-nodes",
                                "reason": ALL_NODES_UNSUPPORTED.get(
                                    fmt, f"{fmt} 不支持全节点聚合")}
            continue
        parts: list[tuple[str, str]] = []
        skipped: list[str] = []
        for name in names:
            try:
                exp = node_export({"node": name, "format": fmt, "reveal": True,
                                   **({"host": host} if host else {})}, caps=caps)
            except kernelcli.CliError as e:
                skipped.append(f"{name}（{e.code}）")
                continue
            item = next((f for f in (exp.get("formats") or []) if f.get("id") == fmt), {})
            if not item.get("supported") or not item.get("config"):
                skipped.append(name)
                continue
            parts.append((name, item["config"]))
        content, err = _merge_node_configs(fmt, parts)
        if err:
            out_formats[fmt] = {"supported": False, "url": "", "scope": "all-nodes",
                                "reason": err}
            continue
        existing = _share_find(shares, ALL_NODES_SHARE_NODE, fmt, scope="all-nodes")
        if existing:
            token = _str(existing.get("token"))
            out_formats[fmt] = {
                "supported": bool(token), "url": f"/share/{token}" if token else "",
                "token": token, "scope": "all-nodes", "created": False,
                "content_bytes": _int(existing.get("content_bytes")),
                "expires_at": existing.get("expires_at"),
                "max_uses": existing.get("max_uses"),
                "used_count": existing.get("used_count"),
                "nodes": len(parts), "skipped_nodes": skipped,
                "reason": "" if token else "分享服务返回的 token 为空",
                "revoke_hint": "用分享服务既有的撤销接口单独撤销这一条",
            }
            continue
        payload, create_err = _share_create(ALL_NODES_SHARE_NODE, fmt, content,
                                            ttl_hours=ttl_hours, max_uses=max_uses,
                                            scope="all-nodes")
        if create_err or not payload:
            out_formats[fmt] = {"supported": False, "url": "", "scope": "all-nodes",
                                "reason": create_err or "分享服务没有返回 token"}
            continue
        token = _str(payload.get("token"))
        created += 1
        out_formats[fmt] = {
            "supported": bool(token), "url": f"/share/{token}" if token else "",
            "token": token, "scope": "all-nodes", "created": True,
            "expires_at": payload.get("expires_at"),
            "max_uses": _int(payload.get("max_uses")) or max_uses, "used_count": 0,
            "nodes": len(parts), "skipped_nodes": skipped,
            "reason": "" if token else "分享服务没有返回 token",
            "revoke_hint": "用分享服务既有的撤销接口单独撤销这一条",
        }

    notes.append("全节点订阅只聚合 **mihomo / sing-box**：内容来自内核逐节点的 "
                 "`server node export`，PCC 只做拼接（顶层只有一个 `proxies:` / 合并 "
                 "`outbounds` 数组），不生成任何代理配置。")
    bad = [f for f in out_formats.values() if not f.get("supported") and f.get("reason")]
    if bad:
        notes.append("有格式没生成：" + "；".join(sorted({_str(x.get("reason")) for x in bad}))[:400])
    notes.append("节点增删后，全节点订阅的内容**不会自动更新**：撤销那一条再重新生成一次。")
    notes.append("分享服务地址：PCC 不托管 /share/，链接要拼在你分享服务的地址上"
                 f"（端口 {state.get('port') or '9443'}）。")
    notes.append(f"这条链接的有效期 {ttl_hours} 小时、最多领取 {max_uses} 次"
                 "（PCC 不提供「不过期 + 无限次」）。")
    return {"node": node, "scope": "all-nodes",
            "nodes": names, "available": any(v.get("supported") for v in out_formats.values()),
            "reason": "", "share_service": state, "formats": out_formats,
            "created": created, "notes": notes,
            "ttl_hours": ttl_hours, "max_uses": max_uses, "contains_credentials": True}


def node_subscriptions(values: dict, *, caps: dict | None = None) -> dict:
    """给节点生成**订阅/拉取链接**（每种内核一份）。

    * `scope=single`（默认）：内容 = 该节点，`scope=single-node`；
    * `scope=all`：内容 = 全部节点（只聚合 mihomo / sing-box），`scope=all-nodes`。

    复用用户自己的分享服务：能单独 revoke（用既有 `share.manage` / `/api/shares/live/action`）。
    幂等：同节点/全节点同格式已经发布过 → 直接返回原链接（不重复创建）。

    **不允许"永久 + 无限次"**：`ttl_hours` / `max_uses` 必须 > 0（`/share/<token>` 无认证，
    0/0 等于发布一条永不过期、无限次可取的口令副本）。缺省/为 0 → ValueError（API 层转 400）。
    """
    sub, sub_errors = validate_subscription(values)
    if sub_errors:
        # 这里是唯一的发布路径：宁可 400，也不要静默改成"永久公开"。
        raise ValueError("；".join(sub_errors))
    node = _str(values.get("node"))
    want = values.get("formats")
    formats = [f for f in (want if isinstance(want, list) else SUBSCRIPTION_FORMATS)
               if _str(f) in SUBSCRIPTION_FORMATS]
    if not formats:
        formats = list(SUBSCRIPTION_FORMATS)
    ttl_hours = sub["ttl_hours"]
    max_uses = sub["max_uses"]
    scope = sub.get("scope") or "single"

    ops = export_availability(caps)
    state = share_service_state()
    out_formats: dict[str, dict] = {}
    notes: list[str] = []
    created = 0

    if not state["ok"]:
        for fmt in formats:
            out_formats[fmt] = {"supported": False, "url": "", "reason": state["reason"],
                                "scope": "single-node" if scope == "single" else "all-nodes"}
        return {"node": node, "scope": "single" if scope == "single" else "all-nodes",
                "available": False, "reason": state["reason"],
                "share_service": state, "formats": out_formats, "notes": notes}

    if scope == "all":
        return _all_nodes_subscriptions(
            node=node, formats=formats, ttl_hours=ttl_hours, max_uses=max_uses,
            state=state, caps=caps, host=_str(values.get("host")))

    # 先导出一次（内容源；只调一次内核，四种格式都从这里取）
    exp = node_export({"node": node, "format": "all", "reveal": True,
                       **({"host": _str(values.get("host"))}
                          if _str(values.get("host")) else {})}, caps=caps)
    by_id = {f["id"]: f for f in exp.get("formats") or []}
    shares, list_err = _share_list_hysteria2()
    if list_err:
        notes.append(list_err)

    for fmt in formats:
        if fmt in SUBSCRIPTION_UNSUPPORTED:
            out_formats[fmt] = {"supported": False, "url": "", "scope": "single-node",
                                "reason": SUBSCRIPTION_UNSUPPORTED[fmt]}
            continue
        item = by_id.get(fmt) or {}
        if not item.get("supported") or not item.get("config"):
            out_formats[fmt] = {"supported": False, "url": "", "scope": "single-node",
                                "reason": item.get("reason") or "内核没有给出这一种格式的配置，"
                                                                "所以没有可发布的内容"}
            continue
        existing = _share_find(shares, node, fmt)
        if existing:
            token = _str(existing.get("token"))
            out_formats[fmt] = {
                "supported": bool(token), "url": f"/share/{token}" if token else "",
                "token": token, "scope": "single-node", "created": False,
                "content_bytes": _int(existing.get("content_bytes")),
                "expires_at": existing.get("expires_at"),
                "max_uses": existing.get("max_uses"),
                "used_count": existing.get("used_count"),
                "reason": "" if token else "分享服务返回的 token 为空",
                "revoke_hint": "用分享服务既有的撤销接口（PCC「分享」页 / share.manage revoke）单独撤销这一条",
            }
            continue
        created_payload, create_err = _share_create(node, fmt, item["config"],
                                                   ttl_hours=ttl_hours, max_uses=max_uses)
        if create_err or not created_payload:
            out_formats[fmt] = {"supported": False, "url": "", "scope": "single-node",
                                "reason": create_err or "分享服务没有返回 token"}
            continue
        token = _str(created_payload.get("token"))
        created += 1
        out_formats[fmt] = {
            "supported": bool(token), "url": f"/share/{token}" if token else "",
            "token": token, "scope": "single-node", "created": True,
            "expires_at": created_payload.get("expires_at"),
            "max_uses": _int(created_payload.get("max_uses")) or max_uses, "used_count": 0,
            "reason": "" if token else "分享服务没有返回 token",
            "revoke_hint": "用分享服务既有的撤销接口单独撤销这一条",
        }

    notes.append("订阅链接里的内容**只含这一个节点**（scope=single-node）："
                 "mihomo 当 proxy-provider 用、sing-box 取其中的 outbounds。")
    notes.append("PCC 的四合一订阅 `/sub/<token>/<内核>` 不含 hysteria2-core 建的 HY2 节点"
                 "（xray 通道显式丢弃 hysteria2://，mihomo/sing-box 通道只读各自项目的产物），"
                 "所以单节点分享必须走这里，别把两种链接混用。")
    notes.append("分享服务地址：PCC 不托管 /share/，链接要拼在你分享服务的地址上"
                 f"（端口 {state.get('port') or '9443'}）。")
    notes.append(f"这条链接的有效期 {ttl_hours} 小时、最多领取 {max_uses} 次"
                 "（PCC 不提供「不过期 + 无限次」：`/share/<token>` 无认证，"
                 "永久链接等于永久泄露节点口令）。")
    return {"node": node, "scope": "single-node",
            "available": any(v.get("supported") for v in out_formats.values()),
            "reason": "", "share_service": state, "formats": out_formats,
            "created": created, "notes": notes,
            "ttl_hours": ttl_hours, "max_uses": max_uses,
            "contains_credentials": True}


# ---------------------------------------------------------------- 中继服务端（relay-server.conf）
RELAY_SERVER_OPS_KEYS = {
    "show": "server.relay.server.show",
    "set": "server.relay.server.set",
}


def _relay_server_ops_unknown(reason: str = "尚未查询 kctl 能力") -> dict:
    return {
        "available": False, "reason": reason, "kctl": "",
        "capability": relay_write_capability(),
        "ops": {k: False for k in RELAY_SERVER_OPS_KEYS},
        "notes": [],
    }


def relay_server_availability(caps: dict | None = None) -> dict:
    """中继服务端（relay-server.conf）能不能在 Web 里改，以及为什么不能。

    这是「向导第 1 步一片空白」的根因修复点：以前内核只有 relay 的只读命令，
    没有任何命令能写 relay-server.conf，所以 PCC 第 1 步只能显示空白。
    """
    out = _relay_server_ops_unknown("")
    out["kctl"] = kernelcli.find_kctl(KERNEL)
    out["notes"] = [
        "写的是 $INSTALL_DIR/relay-server.conf（面板 relay_server_info 直接 source 的同一个文件）。",
        "内核写前会备份到 /tmp/hy2-relay-server-bak，备份失败就拒绝写；写入是原子替换 + 幂等。",
        "改完**不会自动生效**：还要点第 3 步「应用」（kctl server relay apply）重新生成 "
        "client-relay.yaml 并重启中继客户端。",
    ]
    if not out["kctl"]:
        out["reason"] = ("未找到 hysteria2 的 kctl.sh；没有它 PCC 不会自己写 relay-server.conf")
        return out
    if caps is None:
        caps = kernelcli.capabilities(KERNEL)
    if caps is None:
        out["reason"] = ("读不到 kctl 能力清单（kctl.sh 可能太旧）；升级到带 "
                         "`server relay server set|show` 的版本后刷新即可")
        return out
    cmds = caps.get("commands") or {}
    missing: list[str] = []
    for key, cap_key in RELAY_SERVER_OPS_KEYS.items():
        supported = bool((cmds.get(cap_key) or {}).get("supported"))
        out["ops"][key] = supported
        if not supported:
            missing.append(cap_key)
    if missing:
        first = cmds.get(missing[0]) or {}
        out["reason"] = (first.get("reason")
                         or f"这台机器上的 kctl.sh 缺少：{' / '.join(missing)}；"
                            "升级内核侧 kctl.sh 后第 1 步才能编辑")
        return out
    out["available"] = True
    return out


def relay_server_view() -> dict:
    """只读展示 relay-server.conf（认证只回 auth_set，内核不回明文）。"""
    data = kernelcli.data(KERNEL, "server", "relay", "server", "show", timeout=30)
    return relay_server_payload(data, relay_server_availability())


def relay_pending_apply(data: dict, client_cfg: dict | None = None) -> tuple[bool, str]:
    """relay-server.conf / relay.conf 改了但还没 apply?（不写死 true，也不自己猜）

    优先级：内核在 show/set 的 data 里给 `pending_apply` → 直接透传（真机上它有真值）；
    没给 → 比时间戳：`relay-server.conf` / `relay.conf` 比 `client-relay.yaml` 新，或者
    client-relay.yaml / 单元根本还不存在 → True（保守：宁可让用户多点一次「应用」，
    也不能把"可能没生效"说成"已生效"）。比较不了（路径缺/读不到）→ True + 原因。
    """
    raw = data.get("pending_apply") if isinstance(data, dict) else None
    if isinstance(raw, bool):
        return raw, "kernel"
    data = data if isinstance(data, dict) else {}
    client_cfg = client_cfg if isinstance(client_cfg, dict) else {}
    inner = data.get("client_config") if isinstance(data.get("client_config"), dict) else {}
    target = _str(client_cfg.get("file")) or _str(inner.get("file"))
    sources = [p for p in (_str(data.get("conf_file")), _str(data.get("relay_conf_file"))) if p]
    if not target or not sources:
        return True, "no_paths"
    try:
        if not os.path.isfile(target):
            return True, "target_missing"
        target_m = os.path.getmtime(target)
        for src in sources:
            if os.path.isfile(src) and os.path.getmtime(src) > target_m:
                return True, "source_newer"
        return False, "source_not_newer"
    except OSError:
        return True, "unreadable"


def relay_server_payload(data: dict, ops: dict) -> dict:
    assoc = data.get("association") if isinstance(data.get("association"), dict) else {}
    svc = data.get("service") if isinstance(data.get("service"), dict) else {}
    fb = data.get("fallback") if isinstance(data.get("fallback"), dict) else {}
    client_cfg = data.get("client_config") if isinstance(data.get("client_config"), dict) else {}
    pending_apply, pending_source = relay_pending_apply(data, client_cfg)
    return {
        "conf_file": _str(data.get("conf_file")),
        "present": bool(data.get("present")),
        "addr": _str(data.get("addr")),
        "sni": _str(data.get("sni")),
        "auth_set": bool(data.get("auth_set")),
        "node": _str(data.get("node")),
        "fallback": {"used": bool(fb.get("used")), "source": _str(fb.get("source"))},
        "association": {
            "node": _str(assoc.get("node")),
            "file": _str(assoc.get("file")),
            "obfs": assoc.get("obfs") if isinstance(assoc.get("obfs"), dict) else {},
            "ech": assoc.get("ech") if isinstance(assoc.get("ech"), dict) else {},
            "hop": assoc.get("hop") if isinstance(assoc.get("hop"), dict) else {},
        },
        "client_config": client_cfg,
        "service": {"unit": _str(svc.get("unit")),
                    "active": _str(svc.get("active")) or "unknown",
                    "enabled": _str(svc.get("enabled")) or "unknown"},
        "ready": bool(data.get("ready")),
        # 真值：内核给了就透传，没给就按文件时间戳算（不再写死 True）
        "pending_apply": pending_apply,
        "pending_apply_source": pending_source,
        "note": _str(data.get("note")),
        "ops": ops,
    }


def validate_relay_server_set(body: dict) -> tuple[dict, list[str]]:
    """校验中继服务端写入参数（零 kctl 调用）。"""
    errors: list[str] = []
    addr = _str(body.get("addr"))
    auth = _str(body.get("auth"))
    sni = _str(body.get("sni"))
    node = _str(body.get("from_node") or body.get("node"))
    if not (addr or auth or sni or node):
        errors.append("至少填地址 / 认证 / SNI 之一，或选一个「从我的节点导入」")
    if addr:
        m = RELAY_ADDR_RE.match(addr)
        if not m:
            errors.append("地址必须是 host:port（例 1.2.3.4:443；IPv6 写 [::1]:443）")
        else:
            port = int(m.group(2))
            if not (1 <= port <= 65535):
                errors.append("地址里的端口超出 1-65535")
    if sni and not DOMAIN_RE.match(sni):
        errors.append("SNI 只能是域名（字母/数字/点/短横线）")
    if node and not NODE_NAME_RE.match(node):
        errors.append("节点名非法")
    return {"addr": addr, "auth": auth, "sni": sni, "from_node": node}, errors


def relay_server_set(values: dict) -> dict:
    """写 relay-server.conf（**唯一写路径** = kctl `server relay server set`）。"""
    args: list[str] = []
    if _str(values.get("addr")):
        args += ["--addr", _str(values.get("addr"))]
    if _str(values.get("auth")):
        args += ["--auth", _str(values.get("auth"))]
    if _str(values.get("sni")):
        args += ["--sni", _str(values.get("sni"))]
    if _str(values.get("from_node")):
        args += ["--from-node", _str(values.get("from_node"))]
    doc = kernelcli.call(KERNEL, "server", "relay", "server", "set", *args, timeout=60)
    data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
    payload = relay_server_payload(data, relay_server_availability())
    payload["changed"] = bool(data.get("changed"))
    payload["backup"] = _str(data.get("backup"))
    payload["message"] = _str(doc.get("message")) or _str(data.get("message"))
    payload["kctl"] = {"args": _redact_args(args), "code": _str(doc.get("code")) or "OK",
                       "duration_ms": _int(doc.get("_duration_ms"))}
    return payload


def _redact_args(args: list[str]) -> list[str]:
    """argv 回显里给 `--auth` 打码（口令不进日志/审计里）。"""
    out: list[str] = []
    hide = False
    for a in args:
        if hide:
            out.append("***")
            hide = False
            continue
        out.append(a)
        if a in ("--auth", "--pass", "--password"):
            hide = True
    return out


# ============================================================================
# 一键体检（PCC 2.1 追加）：`kctl server doctor` 的透传 + 展示模型
#
# 用户原话："PCC 面板界面很简单、清晰度足够高，操作自由度也很高，但要有很高的防呆，
# 而且要足够简洁。"
# → HY2 工作区顶部一个「体检」按钮：**一次调用**拿全 14 项，用户第一眼看到一行摘要，
#   展开才是证据与修复入口。
#
# 这里的三条硬边界（与全项目一致）：
#   * **不重新实现检查**：所有检查项、level 判定、修复建议都来自 `kctl server doctor`；
#     PCC 只做展示模型（level→颜色/文案、fix→派发目标），不自己读 systemd/ss/证书；
#   * **unknown 不等于正常**：unknown 一律照实显示「无法检查 + 原因」，且**不给修复按钮**
#     （即使内核误给了 action，这里也强制降级为 none —— 防呆的第二道闸）；
#   * **绝不自动修**：fix 只是"可以怎么修"；真正的执行由用户在确认弹窗里点，走既有写端点。
# ============================================================================

#: 体检的 level → 展示语义（前端只认这几个；文案集中在这里，避免两处口径不一致）。
#: `info` 是 **PCC 的展示级别**（内核不会给）：产品决定「主机之外」的提示（云厂商侧策略、
#: 公网可达性）降级成中性提示 —— 不计入「需要注意」、不计入黄标、默认折叠。
#: 内核原始 level 仍保留在每项的 `kernel_level` 里（JSON 可查）。
DOCTOR_LEVELS: dict[str, dict] = {
    "ok": {"label": "正常", "tone": "ok", "order": 3,
           "what": "这一项没问题"},
    "warn": {"label": "需要注意", "tone": "warn", "order": 1,
             "what": "还能用，但有隐患或更省事的做法（黄标不是坏）"},
    "error": {"label": "异常", "tone": "bad", "order": 0,
              "what": "这一项坏了，会直接影响连接（先修这个）"},
    "unknown": {"label": "无法检查", "tone": "neutral", "order": 2,
                "what": "读不到状态，**不等于正常**；原因写在每一项里"},
    "info": {"label": "提示", "tone": "neutral", "order": 4,
             "what": "只是提示，不影响本机可用性（不计入「需要注意」）"},
}

#: 被 PCC 降级成 `info` 的检查项。为什么是它们：内核的 level 讲的是"整条公网链路是否
#: 万无一失"，而这些项里唯一的问题源是**服务器服务商侧的策略**（云安全组/NAT 网关），
#: 既不是 PCC 能改的，也不是本机可用性问题 —— 界面上反复提醒只会制造"黄色告警"。
#: 结论不重算：`kernel_level` 原样保留，只是**展示级别**变成 info（中性、默认折叠）。
DOCTOR_INFO_DOWNGRADED = {"firewall.range_hint"}

#: 「宿主侧只看首端口」的一句解释（内核原话里的"云安全组要整段"不进界面）。
DOCTOR_HOST_ONLY_WHY = (
    "端口跳跃的 REDIRECT 由内核在 nat/PREROUTING 里做：nat 先于 filter/INPUT，"
    "所以宿主防火墙只需放行区间首端口；其余端口是否放行属于主机之外的网络策略，"
    "不影响本机可用性，PCC 不作判断")


def _doctor_info_copy(check: dict) -> dict:
    """把被降级项的文案改成「宿主侧只看首端口」口径（只改展示，不改结论）。

    为什么必须改文案：内核原话围绕"云安全组必须整段放行"展开 —— 那是主机之外的策略，
    产品决定界面不展示（用户原话"这个可以不显示，不然看起来不简洁"）。
    原文保留在 `kernel_detail` / `kernel_why` 里，JSON 仍可诊断。
    """
    ev = check.get("evidence") or {}
    hop = bool(ev.get("hop_enabled"))
    if not hop:
        detail = f"单端口节点（{_str(ev.get('first_port')) or '—'}），不涉及区间"
    elif ev.get("first_port_open") is None:
        detail = "首端口放行还没读到（见「首端口放行」），区间判定没有意义"
    elif ev.get("hop_range_open") is None:
        detail = "宿主侧只需首端口；区间放行情况不影响本机可用性，PCC 不作判定"
    elif ev.get("hop_range_open"):
        detail = f"区间已放行（后端 {_str(ev.get('backend')) or '—'}）；宿主侧本来只需首端口"
    else:
        detail = "宿主侧只需首端口（内核对其它端口做 REDIRECT），不影响本机可用性"
    out = dict(check)
    out["title"] = "跳跃区间（宿主侧只看首端口）"
    out["detail"] = detail
    out["why"] = DOCTOR_HOST_ONLY_WHY
    # evidence 里的"为什么宿主只需首端口"也是内核围绕云安全组写的那句 → 换成宿主口径
    if isinstance(ev, dict):
        ev2 = dict(ev)
        if "why_host_needs_first_only" in ev2:
            ev2["why_host_needs_first_only"] = DOCTOR_HOST_ONLY_WHY
        out["evidence"] = ev2
    return out

#: 后端「修复入口」的派发表：内核给的 action → PCC 既有的写端点。
#: 故意只收**已经存在**的动作（节点启停 / 防火墙放行 / 中继应用），
#: 新动作没登记就只显示命令、不给按钮 —— 不临时发明一个写路径。
DOCTOR_FIX_DISPATCH: dict[str, dict] = {
    "server.node.start": {
        "method": "POST", "path": "/api/client/hysteria2/node/action", "action": "start",
        "body": {"node": "params.name", "action": "action"},
        "label": "启动节点", "restarts": False,
    },
    "server.node.restart": {
        "method": "POST", "path": "/api/client/hysteria2/node/action", "action": "restart",
        "body": {"node": "params.name", "action": "action"},
        "label": "重启节点", "restarts": True,
    },
    "server.node.stop": {
        "method": "POST", "path": "/api/client/hysteria2/node/action", "action": "stop",
        "body": {"node": "params.name", "action": "action"},
        "label": "停止节点", "restarts": True,
    },
    "server.firewall.allow": {
        "method": "POST", "path": "/api/client/hysteria2/firewall/allow",
        "body": {"node": "params.node", "port": "params.port", "proto": "params.proto"},
        "label": "放行端口", "restarts": False,
    },
    "server.firewall.deny": {
        "method": "POST", "path": "/api/client/hysteria2/firewall/deny",
        "body": {"node": "params.node", "port": "params.port", "proto": "params.proto"},
        "label": "撤销放行", "restarts": False,
    },
    "server.relay.apply": {
        "method": "POST", "path": "/api/client/hysteria2/relay/apply",
        "body": {}, "label": "应用中继映射", "restarts": True,
    },
}

#: 体检接口的通用说明（每次响应都带：这是只读的、unknown 不等于正常、不会自动修）。
DOCTOR_NOTES = [
    "体检是**只读**的：一次调用读全 14 项，不写配置、不启停服务、不做网络请求。",
    "unknown（无法检查）不等于正常：非 root、旧 kctl、缺工具时读不到，原因写在每一项里。",
    "「修复」不会自动执行：点按钮 → 看影响预览 → 二次确认后才走既有写端点；能直达命令的只给可复制命令。",
]


def _doctor_level(raw: str) -> str:
    """内核 level → PCC 的四个 level（认不出的一律 unknown，不猜成 ok）。"""
    v = _str(raw).strip().lower()
    return v if v in DOCTOR_LEVELS else "unknown"


def _doctor_fix(raw, level: str, node: str = "", can_fix: bool = True) -> dict:
    """归一化 fix：action|command|none + 派发目标（dispatch）。

    * level=unknown 时**强制** kind=none（防呆：状态都没读到，不许给修复按钮）；
    * level=info（被降级的提示项）同样强制 none：它不影响本机可用性，不该出现"修复"按钮；
    * action 必须在 `DOCTOR_FIX_DISPATCH` 里登记过才给 dispatch，否则只保留命令文本；
    * 所有字段补齐（前端不用再判断 undefined）。
    """
    fix = raw if isinstance(raw, dict) else {}
    kind = _str(fix.get("kind")).strip().lower()
    if kind not in ("action", "command", "none"):
        kind = "none"
    out = {
        "kind": kind,
        "action": _str(fix.get("action")),
        "params": fix.get("params") if isinstance(fix.get("params"), dict) else {},
        "command": _str(fix.get("command")),
        "label": _str(fix.get("label")) or ("修复" if kind != "none" else ""),
        "impact": _str(fix.get("impact")),
        "hint": _str(fix.get("hint")),
        "look_at": _str(fix.get("look_at")),
        "dispatch": None,
        "why_no_dispatch": "",
    }
    if level in ("unknown", "info"):
        # 第二道闸：unknown 不给修复入口，只给"先去这里看"；info（降级提示）同理 ——
        # 它不影响本机可用性，给"修复"按钮只会把人引到主机之外的策略上去。
        if out["kind"] != "none":
            out["hint"] = out["hint"] or (
                "状态读不到，先别动；按上面 detail 里的原因把状态读出来"
                if level == "unknown" else
                "这一项只是提示（不影响本机可用性），不需要修复")
            out["kind"] = "none"
        out["action"] = ""
        out["command"] = ""
        out["params"] = {}
        return out
    if out["kind"] == "action" and out["action"]:
        spec = DOCTOR_FIX_DISPATCH.get(out["action"]) if can_fix else None
        if not spec:
            if not can_fix:
                out["why_no_dispatch"] = (
                    "当前是 client 角色：体检是只读的，不能在 Web 里执行修复；"
                    "命令可以复制，到有权限的机器上执行")
            else:
                out["why_no_dispatch"] = (
                    f"内核建议的动作 `{out['action']}` 还没有登记到 PCC 的派发表："
                    "PCC 不临时发明写路径，请按左边的命令手工执行")
            out["kind"] = "command" if out["command"] else "none"
        else:
            body: dict = {}
            for key, ref in (spec.get("body") or {}).items():
                if ref == "action":
                    body[key] = spec.get("action") or ""
                elif ref.startswith("params."):
                    val = out["params"].get(ref.split(".", 1)[1])
                    if val not in (None, ""):
                        body[key] = val
                elif ref:
                    body[key] = ref
            out["dispatch"] = {
                "method": spec.get("method"), "path": spec.get("path"),
                "body": body, "label": spec.get("label") or out["label"],
                "restarts": bool(spec.get("restarts")),
            }
            if not out["label"]:
                out["label"] = out["dispatch"]["label"]
            if not out["impact"]:
                out["impact"] = ("会重启该节点的服务，短暂断开在线连接"
                                 if spec.get("restarts") else
                                 "只改本机防火墙/配置，不重启服务" if not spec.get("restarts") else "")
    elif out["kind"] == "command":
        if not out["command"]:
            out["kind"] = "none"
    if out["kind"] == "none" and not (out["hint"] or out["look_at"]):
        out["hint"] = "这一项没有可自动执行的修复：按 detail 里的说明手工处理"
    return out


def _doctor_scope_guard(fix: dict, auto_scope: bool) -> dict:
    """整机口径（auto / 模板 default）下，**禁止**派发 `server.node.start`。

    真机教训：`kctl server doctor`（不带 `--name`）的 auto 口径优先落到模板节点 `default`，
    而 `default` 通常 inactive → 报 error=1 + 建议"启动 default 节点"。用户按下去启的是
    模板节点，不是他那个坏节点。所以整机口径下不给这个按钮，改成"先选节点"。
    """
    if not auto_scope or _str(fix.get("action")) != "server.node.start":
        return fix
    fix = dict(fix)
    fix["dispatch"] = None
    fix["why_no_dispatch"] = (
        "这次体检是**整机口径**（内核 auto 落到模板节点 default）：不知道你要操作哪个节点，"
        "所以不给「启动节点」按钮。先选择节点（「节点」Tab 里点节点名）再体检，"
        "或直接点那一行的「启动」。")
    if fix.get("kind") == "action":
        fix["kind"] = "command" if fix.get("command") else "none"
    if not fix.get("hint"):
        fix["hint"] = "先选一个节点（或直接点节点行上的「启动」），再回来体检"
    return fix


def doctor_view(data: dict, *, availability: dict | None = None,
                duration_ms: int | None = None, node: str = "",
                can_fix: bool = True) -> dict:
    """把 `kctl server doctor` 的 data 收敛成前端要的模型（**只搬运 level，不重算**）。"""
    data = data if isinstance(data, dict) else {}
    avail = availability or {}
    raw_checks = data.get("checks")
    scope = data.get("scope") if isinstance(data.get("scope"), dict) else {}
    scope_mode = _str(scope.get("mode"))
    scope_node_raw = _str(scope.get("node"))
    # 整机口径：内核没按名字跑（auto），或明确落在模板节点 default
    auto_scope = scope_mode in ("auto", "default") or scope_node_raw == "default"
    checks: list[dict] = []
    ignored: list[str] = []
    #: 内核原始 level 的计数（降级前的口径）。为什么要单独记：内核的 summary 是按**它自己**
    #: 的 level 统计的；PCC 把个别项降级成 info 之后，若拿降级后的计数去比，每次都会误报
    #: "内核 summary 与 checks 不一致"。
    kernel_levels = {k: 0 for k in ("ok", "warn", "error", "unknown")}
    if isinstance(raw_checks, list):
        for raw in raw_checks:
            if not isinstance(raw, dict):
                continue
            cid = _str(raw.get("id"))
            if not cid:
                ignored.append("(没有 id 的检查项)")
                continue
            level = _doctor_level(raw.get("level"))
            if _str(raw.get("level")).strip().lower() not in DOCTOR_LEVELS:
                ignored.append(f"{cid}: 内核给了未知 level {raw.get('level')!r} → 按 unknown 显示")
            if level in kernel_levels:
                kernel_levels[level] += 1
            checks.append({
                "id": cid,
                "level": level,
                "kernel_level": level,
                "level_label": DOCTOR_LEVELS[level]["label"],
                "tone": DOCTOR_LEVELS[level]["tone"],
                "title": _str(raw.get("title")) or cid,
                "detail": _str(raw.get("detail")) or "（内核没有给出说明）",
                "kernel_detail": _str(raw.get("detail")),
                "evidence": raw.get("evidence") if isinstance(raw.get("evidence"), dict) else {},
                "why": _str(raw.get("why")),
                "kernel_why": _str(raw.get("why")),
                "docs": _str(raw.get("docs")) or "FEATURES.zh.md §3.28",
                "fix": _doctor_fix(raw.get("fix"), level, _str(raw.get("node")) or scope_node_raw,
                                   can_fix),
                "node": _str(raw.get("node")) or scope_node_raw,
            })
            # 文案改写：**只要**是这几项就改成宿主口径（内核原话围绕"云厂商安全组要整段"
            # 展开，界面不展示那层策略）。ok 的情况也要改标题 —— 否则面板里仍会出现
            # "跳跃区间整段放行"这个标题（grep 防回归只扫 web/src，扫不到内核文案）。
            if cid in DOCTOR_INFO_DOWNGRADED:
                checks[-1] = _doctor_info_copy(checks[-1])
            # 展示级别降级（**结论不重算**：kernel_level 原样保留）。
            if cid in DOCTOR_INFO_DOWNGRADED and level == "warn":
                checks[-1]["level"] = "info"
                checks[-1]["level_label"] = DOCTOR_LEVELS["info"]["label"]
                checks[-1]["tone"] = DOCTOR_LEVELS["info"]["tone"]
                # info 项一律不给修复入口（强制 none，不走派发表）
                checks[-1]["fix"] = _doctor_fix({}, "info")
            # 整机口径闸门：只拦"节点级动作"，与 info 无关
            checks[-1]["fix"] = _doctor_scope_guard(checks[-1]["fix"], auto_scope)

    # 计数：**以 checks 的真实 level 为准**（内核的 summary 若与 checks 不一致，以 checks 为准，
    # 并把差异记进 notes —— 两处口径不一致时不能装作没看见）。info 单独一档，不计入 warn。
    summary = {k: 0 for k in ("ok", "warn", "error", "unknown", "info")}
    for c in checks:
        summary[c["level"]] = summary.get(c["level"], 0) + 1
    kernel_summary = data.get("summary") if isinstance(data.get("summary"), dict) else {}
    summary_mismatch = bool(kernel_summary) and any(
        _int(kernel_summary.get(k)) != kernel_levels[k] for k in kernel_levels)

    nodes: list[dict] = []
    for raw in (data.get("nodes") or []):
        if not isinstance(raw, dict) or not _str(raw.get("name")):
            continue
        nodes.append({
            "name": _str(raw.get("name")),
            "level": _doctor_level(raw.get("level")),
            "unit": _str(raw.get("unit")),
            "active": bool(raw.get("active")),
            "state": _str(raw.get("state")),
            "enabled": _str(raw.get("enabled")),
            "reasons": [str(x) for x in (raw.get("reasons") or [])][:10],
        })

    partial = not isinstance(raw_checks, list) or not checks
    reason = "" if not partial else (
        "kctl 返回的体检数据里没有 checks 列表（命令版本不匹配？）：PCC 不自己补检查项，"
        "所以这次什么也不能断言")
    version = data.get("version") if isinstance(data.get("version"), dict) else {}
    # 体检范围文案（UI 直接显示「当前体检范围：<这里>」，让"打哪个节点"一眼可见）
    if scope_mode == "name" and scope_node_raw:
        scope_label = f"节点 {scope_node_raw}"
    elif scope_node_raw:
        scope_label = f"整机（内核口径 {scope_mode or 'auto'}，落在 {scope_node_raw}）"
    else:
        scope_label = "整机（未指定节点）"
    notes = list(DOCTOR_NOTES)
    if partial:
        notes.append(reason)
    if auto_scope:
        notes.append(
            f"这次体检是**整机口径**（{scope_label}）：节点级「启动」不派发；"
            "要针对某个节点体检，先在「节点」Tab 选中它。")
    if summary_mismatch:
        notes.append("内核 summary 与 checks 的计数不一致：页面按 checks 重新统计（如实呈现每项 level）")
    if summary["info"]:
        notes.append("有 %d 项被标成「提示」（中性、不计入「需要注意」）：它们讲的是主机之外的"
                     "网络策略或公网可达性，不影响本机可用性；内核原始 level 仍保留在每项的 "
                     "kernel_level 里" % summary["info"])
    if ignored:
        notes.append("有检查项没被采纳：" + "；".join(ignored[:5]))
    if avail.get("reason") and not avail.get("available"):
        notes.append(avail["reason"])

    return {
        "available": True,
        "partial": partial,
        "reason": reason,
        "role": _str(data.get("role")) or "server",
        "node": node or scope_node_raw,
        "scope": {
            "mode": scope_mode,
            "node": scope_node_raw,
            "nodes": [str(x) for x in (scope.get("nodes") or [])],
            "other_nodes": [str(x) for x in (scope.get("other_nodes") or [])],
            "note": _str(scope.get("note")),
            # 显眼的一行："当前体检范围：<节点名|整机>"
            "label": scope_label,
            "auto": bool(auto_scope),
            "auto_downgraded": bool(auto_scope),
        },
        "version": {
            "core": _str(version.get("core")) or "unknown",
            "panel": _str(version.get("panel")) or "unknown",
            "kctl": _int(version.get("kctl")),
        },
        "summary": summary,
        "total": len(checks),
        # 全部正常 → 前端只显示一句"未发现问题"（不弹一堆绿条）；这里给出结论供前端直接用。
        # info 不计入"需要注意"，但也不该让健康机器显示成"有问题" → 与 ok 一起算通过。
        "all_ok": bool(checks) and (summary["ok"] + summary["info"]) == len(checks),
        "can_fix": bool(can_fix),
        "fix_blocked_reason": ("" if can_fix else
                               "当前是 client 角色：体检只读，修复按钮不可用（命令仍可复制）"),
        "checks": checks,
        "nodes": nodes,
        "levels": {k: dict(v) for k, v in DOCTOR_LEVELS.items()},
        "fix_actions": {k: {"label": v.get("label"), "path": v.get("path"),
                            "method": v.get("method"), "restarts": bool(v.get("restarts"))}
                        for k, v in DOCTOR_FIX_DISPATCH.items()},
        "notes": notes,
        "kctl": _str(avail.get("kctl")) or kernelcli.find_kctl(KERNEL),
        "duration_ms": duration_ms if duration_ms is not None else _int(data.get("duration_ms")),
    }


def doctor_availability() -> dict:
    """体检能不能做（kctl 不在 / 旧 kctl 没有 server.doctor → available:false + 原因）。"""
    kctl = kernelcli.find_kctl(KERNEL)
    if not kctl:
        return {
            "available": False, "kctl": "",
            "reason": ("未找到 hysteria2 的 kctl.sh（可用 PCC_KERNEL_HYSTERIA2_KCTL 指定）；"
                       "没有它就无法做体检 —— PCC 不会自己去读 systemd / ss / /etc/hysteria"),
            "readonly": True, "network": False, "root_required": False,
        }
    caps = kernelcli.capabilities(KERNEL) or {}
    cmd = ((caps.get("commands") or {}).get("server.doctor")) if isinstance(
        caps.get("commands"), dict) else None
    item = cmd if isinstance(cmd, dict) else {}
    if not item.get("supported"):
        old_reason = _str(item.get("reason")) or (
            "这台机器上的 kctl.sh 没有 `server.doctor`"
            "（内核版本旧：升级 hysteria2-core 后重跑 install.sh）")
        return {
            "available": False, "kctl": kctl,
            "reason": f"这台机器上没法做体检：{old_reason}",
            "readonly": True, "network": False, "root_required": False,
        }
    return {
        "available": True, "kctl": kctl,
        "reason": "",
        "readonly": bool(item.get("readonly", True)),
        "root_required": bool(item.get("root_required", False)),
        "network": False,
        "since": _int(item.get("since")),
        "note": _str(item.get("note")),
    }


def first_active_node() -> str:
    """本机第一个 `active` 的节点名（体检"没选中节点"时的落点；读不到返回 ""）。

    为什么要它：内核 `server doctor` 不带 `--name` 时走 auto 口径，会**优先落到模板
    节点 default**（真机：default 通常 inactive → 健康机器也报 error=1）。所以 PCC 在
    用户没选中节点时显式指定"首个运行中的节点"，把体检钉在一个真实存在的节点上。
    """
    try:
        data = kernelcli.data(KERNEL, "server", "nodes", timeout=30)
    except kernelcli.CliError:
        return ""
    nodes = data.get("nodes") if isinstance(data.get("nodes"), list) else []
    for raw in nodes:
        if isinstance(raw, dict) and bool(raw.get("active")) and _str(raw.get("name")):
            return _str(raw["name"])
    return ""


def doctor(node: str | None = None, *, can_fix: bool | None = None) -> dict:
    """跑一次体检：**唯一路径**是 `kctl server doctor [--name N]`。

    kctl 缺失 / 旧版本 → 200 + `available:false` + 原因（不是 500：这台机器就是没这个能力）；
    真正执行失败（内核回了非结构化错误）→ 由 api 层按 CliError 映射成 4xx/5xx。

    `node` 为空时**不直接把 auto 交给内核**（那会落到模板节点 default）：先找"首个
    active 节点"显式 `--name`；一个 active 节点都没有才退回 auto，并在 scope 里标明
    整机口径（此时 `server.node.start` 的派发会被 `_doctor_scope_guard` 挡掉）。
    """
    if can_fix is None:
        try:
            can_fix = role_mod.current() != role_mod.CLIENT
        except Exception:                       # noqa: BLE001 - 非法 PCC_ROLE 也如实处理
            can_fix = False
    avail = doctor_availability()
    if not avail.get("available"):
        return {
            **avail, "partial": True, "role": "server",
            "can_fix": bool(can_fix),
            "fix_blocked_reason": ("" if can_fix else "当前是 client 角色：体检只读"),
            "node": node or "", "scope": {"mode": "name" if node else "auto", "node": node or "",
                                          "nodes": [], "other_nodes": [], "note": avail.get("reason") or "",
                                          "label": (f"节点 {node}" if node else "整机（未指定节点）"),
                                          "auto": not node, "auto_downgraded": not node},
            "version": {"core": "unknown", "panel": "unknown", "kctl": 0},
            "summary": {"ok": 0, "warn": 0, "error": 0, "unknown": 0},
            "total": 0, "all_ok": False, "checks": [], "nodes": [],
            "levels": {k: dict(v) for k, v in DOCTOR_LEVELS.items()},
            "fix_actions": {}, "notes": list(DOCTOR_NOTES) + [avail.get("reason") or ""],
            "duration_ms": 0,
        }
    resolved_from = "explicit" if node else ""
    auto_node = ""
    if not node:
        auto_node = first_active_node()
        if auto_node:
            node = auto_node
            resolved_from = "first_active"
    args = ["server", "doctor"]
    if node:
        args += ["--name", node]
    doc = kernelcli.call(KERNEL, *args, timeout=30)
    view = doctor_view(doc.get("data") or {}, availability=avail,
                       duration_ms=_int(doc.get("_duration_ms")), node=node or "",
                       can_fix=bool(can_fix))
    view["scope"]["resolved_from"] = resolved_from
    view["scope"]["requested_node"] = auto_node if resolved_from == "first_active" else (node or "")
    if resolved_from == "first_active":
        view["scope"]["label"] = f"节点 {node}（未选中节点，自动取首个运行中的节点）"
        view["notes"].append(
            f"没有选中节点：本次自动按**首个运行中的节点 {node}** 体检"
            "（内核 auto 口径默认会落到模板节点 default，那会误报）；"
            "想换节点就在「节点」Tab 选中它。")
    return view
