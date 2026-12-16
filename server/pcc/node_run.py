"""四核「一键建节点」：填一张**有默认值**的表 → 后台逐核建默认节点 → 只看"已完成"。

用户原话（PCC 2.1 · 2026-12-08）：

    「我想四个内核都生成节点，点一下说没有内核；而且我想知道这个点击会不会又跳终端。
      能不能像一键安装那样：填一张有默认值的表格 → 后台自动跑 → 只给我看'已完成'。」

所以这里做三件事，一件都不多做：

  1. **一张表单，每项都有默认值**（不改任何东西就能点「一键创建」）：
     内核多选 / 节点名前缀 / 端口（自动挑空闲·指定）/ 证书（用已有·自签）/ 协议（默认组合·指定）；
  2. **后台逐核执行**，每核独立状态机（失败**不阻塞**其它内核），日志进 task_logs，
     前端只轮询进度 —— **绝不 navigate、绝不跳 /console**（源码契约测试钉死）；
  3. **不自动启用、不自动放行端口**（沿用既有语义）：结果里给「启动 / 放行」按钮，
     由用户点了才动（见 `next_steps`）。

为什么不是"每核 kctl 建一个节点"：
  实测四个内核的 `kctl.sh capabilities --json`（RN 2026-12-08，证据
  `/tmp/nodes-install/C-kctl-caps-json.txt`）：
    * hysteria2  → `server.node.create` supported=true（一次一个节点，名字/端口/证书都能传）；
    * xray      → supported=false，reason「conf/mknode.sh 为纯交互菜单，需上游增加 argv」；
    * mihomo    → supported=false，reason「协议脚本为交互式，需上游参数化」；
    * sing-box  → supported=false，reason「协议模块为交互式菜单，需上游增加 add --json」。
  所以**只有 HY2 能"建一个节点"**；另外三个只能跑它们自己的原生全协议入口
  （xray `conf/batch.sh --auto`、mihomo `src/conf/all.sh --quick`、sing-box
  `conf/batch.sh batch`），一次生成该内核的**默认组合**。这一层必须如实说清：
  协议下拉里那三个内核只有「默认组合」，点单协议会被**明确拒绝并说明原因**
  （见 `resolve_protocol`），不假装支持。

  ★ 2026-12-11 全新安装验收的 P0（判据从"内核说没说支持"改成"组合长度"）：
    新版 kctl 把 xray/mihomo 的 `server.node.create` 也标成了 supported，
    于是 `_execute()` 优先走单节点 create —— 计划 5 个协议、实际只建 1 个
    （xray），mihomo 的 kctl 还去安装目录找只有源码缓存才有的
    `src/conf/all.sh`，直接 UNSUPPORTED。现在由 `choose_dispatch()` 按
    `len(COMBOS[kernel]["combo"])` 决定：>1 一律走 manifest 里声明的
    `node.batch_create.batch`；批量入口不存在就**如实报错并指名缺哪个文件**，
    绝不静默降级成单节点。

复用而不是重写：端口规划 / 证书注入 / argv 组装 / 校验 / HY2 payload 解析全部走
`batch.py` 里已经过测试的同一套实现（一键部署与一键建节点只有一份真源）。
"""
from __future__ import annotations

import json
import os
import queue
import re
import subprocess
import threading
import time
from typing import Callable

from . import (actions, batch, certs as certmod, hy2, kernelcli, ports as portplan,
               readers, role as role_mod, util)

KERNELS = batch.KERNELS
KERNEL_LABEL = readers.KERNEL_LABEL

#: 表单默认值（前端不改任何一格也能直接点「一键创建」）
DEFAULT_PREFIX = "pcc"
#: 自动挑端口时的起点（bounded scan；不着 30000 以下，避免撞系统/常用端口）
BASE_PORT_START = 30000
BASE_PORT_SPAN = 400
BASE_PORT_TRIES = 8

#: 每核的「默认组合」与**派发模式枚举**。
#:
#: `protocols` 是**这张卡能接受的派发模式**（左栏「预设」卡的下拉就渲染这几个）：
#:   * 三个内核只有 "default" —— 原生入口不接受协议参数，整组创建；
#:   * HY2 是单协议内核，除了 default 还接受显式 "hysteria2"。
#: 请求了白名单外的协议 → 该内核 `unsupported_protocol` 失败（其它内核照跑）。
#:
#: ⚠ 它**不是**"协议 id 清单"：`default` 在这里是"整组创建"这个模式的名字，不是协议。
#: 右栏「自定义：按字段建一个」要的是真协议 id（vless / trojan / …），那是
#: `node_protocols()`（同级三级回落）。两者**同名不同义**，不许互相顶替 ——
#: 2026-12-14 的 P0 正是右栏复用了这一份：`'default'` 被前端过滤掉 → 下拉清空 → 掉回手输。
COMBOS: dict[str, dict] = {
    "xray": {
        "protocols": ["default"],
        "combo": ["VLESS+REALITY", "VLESS+xhttp", "Trojan", "SS2022",
                  "Hysteria2(UDP)"],
        "entry": "conf/batch.sh --auto",
        "why": ("xray 的原生入口 `conf/batch.sh` 只接受端口区间（整组创建）；"
                "kctl 的一次 create 只建一个协议，代表不了这 5 个组合 → 走批量"),
    },
    "mihomo": {
        "protocols": ["default"],
        "combo": ["vmess", "trojan", "ss", "socks", "hysteria2(UDP)"],
        "entry": "src/conf/all.sh --quick",
        "why": ("mihomo 的原生入口 `all.sh --quick` 整组创建（安装目录没有时用"
                "源码缓存里那一份）；kctl 的 create 只建一个协议 → 走批量"),
    },
    "sing-box": {
        "protocols": ["default"],
        "combo": ["vless", "vmess", "trojan", "ss", "hysteria2(UDP)", "tuic(UDP)"],
        "entry": "conf/batch.sh batch",
        "why": ("sing-box 的原生入口 `conf/batch.sh batch` 整组创建；"
                "kctl 的 create 只建一个协议 → 走批量"),
    },
    "hysteria2": {
        "protocols": ["hysteria2", "default"],
        "combo": ["hysteria2"],
        "entry": "kctl.sh server node create",
        "why": "HY2 是单协议内核：一次建一个节点（kctl server node.create 支持）",
    },
}

#: 默认协议（表单不改就是它）
DEFAULT_PROTOCOL = "default"

#: 证书策略
CERT_MODES = ("existing", "self")

#: 单个内核建节点的超时（原生全协议入口可能跑几分钟）
DEFAULT_TIMEOUT = int(os.environ.get("PCC_NODE_TIMEOUT", "900"))

#: 单核「多久没有任何输出就认定它卡住了」（秒）。
#:
#: RN 实测（2026-12-08）：`mihomo/src/conf/all.sh --quick` 仍然会因为某个提问去读
#: stdin —— 而 PCC 把 stdin 开成 PIPE 又不关，它就**永远等在那里**（跑了 23 分钟
#: 没有任何输出）。所以两件事一起做：
#:   1. 没有应答脚本的内核一律 stdin=DEVNULL（读到 EOF 就走默认分支）；
#:   2. 再有"长时间零输出"就当卡死，杀掉并如实报错，不拖着整轮任务。
DEFAULT_IDLE = int(os.environ.get("PCC_NODE_IDLE", "180"))

#: sing-box `conf/batch.sh` 的交互问答（与 `batch._fill_command().stdin_data` 同源）
SINGBOX_ANSWERS = "2\n0\n"

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\r")


def _strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", str(text or ""))


# --------------------------------------------------- 「自定义建一个」的协议 id 清单
# 与 `COMBOS[k]["protocols"]`（左栏派发模式枚举）**不是一回事**，见那段注释。
#
# 三级回落，每一级都是既有真源，PCC 不另编第四份：
#   ① 内核 capabilities：`commands["server.node.create"].protocols`（**非空才用**）；
#      未安装 / 命令失败 / 超时都只是"这级没值"，回落下一级（绝不抛 500）；
#   ② `manifests/projects/<k>.json` 的 `node.create.machine.params.proto.values`
#      （随包发布、离线可用；面板「添加节点」用的就是这一份，这里读同一份）；
#   ③ `COMBOS[k]["protocols"]` 兜底（没有清单时至少还能跑默认组合，不炸老机器）。
#
# 为什么 ① 在 ② 之前：mihomo 的 capabilities 报的是**协议名**（vless / reality / tuic），
# manifest 报的是 gen 档位名（vless-ws / tuicv5 / anytls）。内核两者都收，但字段表
# （`kctl server node schema --proto`）只对协议名接通 —— 这张卡是"先读字段表再建"。
def _caps_node_protocols(kernel: str) -> list[str]:
    """① 内核自己声明的协议清单；未安装 / 不支持 / 命令失败一律返回空（不抛错）。"""
    try:
        spec = kernelcli.command_spec(kernel, "server.node.create")
    except Exception:  # noqa: BLE001 —— 内核不可用只是少一级回落
        return []
    protos = spec.get("protocols") if isinstance(spec, dict) else None
    return [str(p).strip() for p in (protos or []) if str(p).strip()]


def _manifest_node_protocols(kernel: str) -> list[str]:
    """② 动作清单里 `node.create.machine` 的 proto 枚举（读不到返回空）。"""
    try:
        act = actions.registry().action(kernel, "node.create.machine")
        spec = (act.params if act else {}).get("proto") or {}
    except Exception:  # noqa: BLE001 —— 清单读不到只是少一级回落
        return []
    values = spec.get("values") if isinstance(spec, dict) else None
    return [str(v).strip() for v in (values or []) if str(v).strip()]


def node_protocols(kernel: str) -> list[str]:
    """该内核**可建的协议 id 清单**（右栏「自定义」下拉；三级回落见上）。"""
    for pick in (_caps_node_protocols, _manifest_node_protocols):
        protos = pick(kernel)
        if protos:
            return protos
    return list((COMBOS.get(kernel) or {}).get("protocols") or [DEFAULT_PROTOCOL])


# --------------------------------------------------------------------------- 表单默认值
def _cert_option(c) -> dict:
    if not isinstance(c, dict):
        c = certmod.to_dict(c)
    """可用证书 → 下拉框的一项：域名 + 到期 + CA 是否可信 + SAN + 证书路径。

    `sans` 是**同一张证书覆盖的所有域名**：多 SAN 时前端让用户再选一个具体域名
    （SNI/CN 用哪一个由用户决定，不是 PCC 替他挑）。
    """
    sans = [str(x) for x in (c.get("sans") or []) if str(x).strip()]
    domain = str(c.get("domain") or (sans[0] if sans else ""))
    if domain and domain not in sans:
        sans = [domain] + sans
    return {
        "domain": domain,
        "sans": sans,
        "cn": c.get("cn") or "",
        "issuer": c.get("issuer") or "",
        "days_left": c.get("days_left"),
        "not_after": c.get("not_after") or "",
        "trusted_ca": bool(c.get("trusted_ca")),
        "self_signed": bool(c.get("self_signed")),
        "cert_path": c.get("cert_path") or "",
        "usable": True,
    }


def defaults() -> dict:
    """表单的默认值 + 每核的协议白名单（前端只渲染后端给的，不自己发明）。"""
    usable: list[dict] = []
    blocked: list[dict] = []
    try:
        usable = [_cert_option(c) for c in certmod.usable_certs()]
    except Exception:  # noqa: BLE001 —— 证书扫描失败不影响建节点（HY2 会自签）
        usable = []
    try:
        # 扫描到、但**PCC 搬不动**（属主/权限）的证书：前端标灰并给出原因，
        # 用户不用点了才失败，也解释了"本机有证书但列表里没有"。
        blocked = list(certmod.blocked_certs())
    except Exception:  # noqa: BLE001
        blocked = []
    certs = [_cert_option(c) for c in usable]
    return {
        "kernels": list(KERNELS),
        "prefix": DEFAULT_PREFIX,
        "port_mode": "auto",
        "fixed_port": None,
        "cert_mode": "existing" if certs else "self",
        "protocol": DEFAULT_PROTOCOL,
        "certs": certs,
        "certs_blocked": [{"domain": b.get("domain", ""), "cert_path": b.get("cert_path", ""),
                           "reason": b.get("reason", "")} for b in blocked],
        # 默认选中的域名：证书的主域名（多 SAN 时用户还可以在下面换一个）
        "cert_domain": certs[0]["domain"] if certs else "",
        "cert_cn": "",
        "kernels_meta": {
            k: {
                "label": KERNEL_LABEL.get(k, k),
                # 左栏「预设」卡的**派发模式**枚举（default = 整组创建）。别拿它当协议清单。
                "protocols": list(COMBOS[k]["protocols"]),
                # 右栏「自定义：按字段建一个」的真协议 id 清单（三级回落到内核能力/动作清单）。
                # 2026-12-14 P0：这两格曾被复用成一份，`'default'` 被前端过滤后选项清空 → 手输。
                "node_protocols": node_protocols(k),
                "combo": list(COMBOS[k]["combo"]),
                "entry": COMBOS[k]["entry"],
                "why_default_only": COMBOS[k]["why"],
            } for k in KERNELS
        },
        "port_modes": ["auto", "fixed"],
        "cert_modes": list(CERT_MODES),
        # 强制覆盖重建（默认关）：已铺过节点的机器上批量入口会幂等跳过整组
        "force": False,
        "force_support": {k: bool((FORCE_SPEC.get(k) or {}).get("supported"))
                          for k in KERNELS},
        "force_notes": {k: str((FORCE_SPEC.get(k) or {}).get("note")
                               or (FORCE_SPEC.get(k) or {}).get("why") or "")
                        for k in KERNELS},
        "note": ("默认值就是可直接跑的：4 个内核 / 前缀 pcc / 自动挑空闲端口 /"
                 + ("用已有证书" if usable else "自签")
                 + " / 每核默认组合。建完不自动启用、不自动放行端口。"),
    }


# --------------------------------------------------------------------------- 参数校验
def _as_bool(raw) -> bool:
    """宽松布尔：`true/1/"1"/"yes"/"on"` 都算真（表单与 curl 两种来源都会出现）。"""
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, (int, float)):
        return raw != 0
    return str(raw or "").strip().lower() in ("1", "true", "yes", "on", "y", "t")


def resolve_protocol(kernel: str, protocol: str) -> tuple[str, str]:
    """协议白名单：返回 (生效协议, 拒绝原因)。原因非空 = 这个内核不能这么建。"""
    proto = (protocol or DEFAULT_PROTOCOL).strip().lower() or DEFAULT_PROTOCOL
    allowed = COMBOS.get(kernel, {}).get("protocols") or [DEFAULT_PROTOCOL]
    if proto in allowed:
        return proto, ""
    return proto, (f"{KERNEL_LABEL.get(kernel, kernel)} 不支持协议 {proto!r}："
                   f"可选 {', '.join(allowed)}。{COMBOS.get(kernel, {}).get('why', '')}")


def clean_name(prefix: str, kernel: str, port: int | None = None) -> str:
    """节点名前缀 → 该内核的合法节点名（各内核命名契约不同，分别清洗）。

    * HY2：`^[a-z0-9][a-z0-9_-]{0,23}$`，且不能是 config/default/hysteria/server
      —— 内核会**直接拒绝**而不是静默改名（见 `batch._hy2_node_name`）。
    * 其它三个：节点名由内核脚本自己生成（`naming.py` 加旗帜 + 主机名），
      PCC 只把前缀通过环境变量传进去（xray X_SERVER_NAME / sing-box SB_SERVER_NAME，
      mihomo 不接受 —— 这一条在结果里如实说明，不假装生效）。
    """
    p = re.sub(r"[^A-Za-z0-9_-]", "-", (prefix or DEFAULT_PREFIX).strip())
    p = re.sub(r"-{2,}", "-", p).strip("-_").lower() or DEFAULT_PREFIX
    if kernel == "hysteria2":
        return batch._hy2_node_name(p[:20], port)
    return f"{p[:24]}-{kernel}"


def _fixed_port(raw) -> int | None:
    if raw in (None, "", 0):
        return None
    try:
        port = int(raw)
    except (TypeError, ValueError):
        raise util.bad_request("端口必须是数字")
    if not (1 <= port <= 65535):
        raise util.bad_request("端口必须在 1..65535")
    return port


def _hy2_free_port(preferred: int | None) -> tuple[int | None, str]:
    """HY2 自己的「挑空闲端口」：`kctl server ports free --count 1`（supported since 6）。

    用内核自己的实现（它同时探 TCP/UDP、避开别的节点 listen 段），
    失败/旧版就返回 (None, 原因)，由调用方退回 PCC 的端口规划。
    """
    det = batch.detect("hysteria2")
    kctl = det.get("script") or ""
    if not kctl:
        return None, "没有 kctl.sh，改由 PCC 端口规划挑"
    item = batch._kctl_command(kctl, "server.ports.free")
    if item.get("supported") is False:
        return None, "kctl 声明 server.ports.free 不支持，改由 PCC 端口规划挑"
    argv = ["bash", kctl, "server", "ports", "free", "--count", "1",
            "--proto", "both", "--json"]
    if preferred:
        argv += ["--min", str(max(1024, preferred - 20)),
                 "--max", str(min(65535, preferred + 20))]
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=30,
                           stdin=subprocess.DEVNULL, errors="replace")
        doc = batch._parse_kctl_json(p.stdout or "")
    except Exception as e:  # noqa: BLE001
        return None, f"kctl ports free 调用失败（{type(e).__name__}: {e}），改用 PCC 端口规划"
    data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
    if not doc.get("ok") or not data:
        return None, ("kctl ports free 没给出结果"
                      f"（{doc.get('code') or 'ERROR'}: {doc.get('message') or '无输出'}），"
                      "改用 PCC 端口规划")
    try:
        start = int(data.get("start") or 0)
    except (TypeError, ValueError):
        start = 0
    if start:
        return start, f"kctl server ports free 挑出 {start}"
    return None, "kctl ports free 结果不可解析，改用 PCC 端口规划"


# --------------------------------------------------------------------------- 计划
def make_params(body: dict | None = None) -> dict:
    """把请求体收敛成一份**结构化的建节点参数**（含每项默认值）。"""
    body = body or {}
    # 注意：`kernels` **缺省** = 四个全选；但显式传 [] 是"一个都不选"，
    # 必须拒绝（不能悄悄当成全选——用户会以为只建了某一核却建了四核）。
    raw = body.get("kernels", None)
    wanted = list(KERNELS) if raw is None else list(raw or [])
    kernels = [k for k in wanted if k in KERNELS]
    if not kernels:
        raise util.bad_request("至少选择一个内核")
    port_mode = (body.get("port_mode") or "auto").strip().lower()
    if port_mode not in ("auto", "fixed"):
        raise util.bad_request("port_mode 只能是 auto / fixed")
    cert_mode = (body.get("cert_mode") or "existing").strip().lower()
    if cert_mode not in CERT_MODES:
        raise util.bad_request("cert_mode 只能是 existing / self")
    return {
        "kernels": kernels,
        "prefix": (body.get("prefix") or DEFAULT_PREFIX).strip()[:32] or DEFAULT_PREFIX,
        "port_mode": port_mode,
        "fixed_port": _fixed_port(body.get("fixed_port")),
        "cert_mode": cert_mode,
        "protocol": (body.get("protocol") or DEFAULT_PROTOCOL).strip().lower(),
        # 用哪一张证书的哪个域名：`cert_domain` 既可以是证书主域名，也可以是它的
        # 某个 SAN（多 SAN 证书由用户决定对外用哪一个）。
        "cert_domain": (body.get("cert_domain") or "").strip(),
        # 自签时的域名/CN（目前只有 HY2 的自签接受外部域名，其它内核忽略）
        "cert_cn": (body.get("cert_cn") or "").strip()[:253],
        # 强制覆盖重建（RN 2026-12-11 最终验收 P1-2）：已铺过节点的机器上批量入口
        # 会**幂等跳过**整组，`new_nodes==0`。force 把各内核自己的覆盖开关传下去；
        # 内核没有覆盖开关时如实说明，不假装能重建。
        "force": _as_bool(body.get("force")),
    }


def _pick_cert(params: dict) -> dict | None:
    """证书：优先用**进程内已有**的可用证书；用户指名的就按名字找。

    匹配口径：先比证书主域名，再比 SAN 列表 —— 多 SAN 证书允许用户挑其中一个域名
    对外用（选中的域名写回 `cert_domain`，下游按它生成 SNI/节点域名）。
    """
    if params.get("cert_mode") != "existing":
        return None
    # 统一成 dict：`usable_certs()` 正常返回 CertInfo，但测试/未来实现可能给 dict，
    # 这里两种都吃（少一个隐式类型假设，就少一类"测试里过、现场挂"）。
    usable: list[dict] = []
    for c in certmod.usable_certs():
        usable.append(c if isinstance(c, dict) else certmod.to_dict(c))
    want = (params.get("cert_domain") or "").strip().lower()
    if want:
        for c in usable:
            if str(c.get("domain") or "").lower() == want:
                out = dict(c)
                out["cert_domain"] = c.get("domain") or ""
                return out
        for c in usable:
            sans = [str(x).lower() for x in (c.get("sans") or [])]
            if want in sans:
                out = dict(c)
                # 用用户挑的那个域名（不是证书主域名）
                out["cert_domain"] = params["cert_domain"].strip()
                out["domain"] = out["cert_domain"]
                return out
        return None
    if not usable:
        return None
    out = dict(usable[0])
    out["cert_domain"] = usable[0].get("domain") or ""
    return out


def _auto_base(kernels: list[str], need_cert: bool) -> tuple[int, list[str]]:
    """自动挑一段空闲端口：从 BASE_PORT_START 起有界扫描（PCC 端口规划自己的实现）。"""
    notes: list[str] = []
    for i in range(BASE_PORT_TRIES):
        base = BASE_PORT_START + i * BASE_PORT_SPAN
        try:
            p = batch.plan(base, kernels, None, span=BASE_PORT_SPAN)
        except Exception:  # noqa: BLE001
            continue
        if p.ok and p.allocations:
            notes.append(f"自动挑端口：基础端口 {base}（第 {i + 1} 次试算命中空闲区间）")
            return base, notes
    notes.append(f"自动挑端口失败（试了 {BASE_PORT_TRIES} 段），退回 {BASE_PORT_START}")
    return BASE_PORT_START, notes


#: 内核支持非交互 create、但调用方只给了 "default" 时，用一个**具体协议**兜底。
#: 为什么需要它：`kctl server node create` 只认协议 id（vless-ws / vless / …），
#: 传 "default" 会被内核按 INVALID_ARGUMENT 拒掉；而表单默认就是 default。
MACHINE_DEFAULT_PROTO = {
    "xray": "vless",
    "mihomo": "vless-ws",
    "sing-box": "vless",
}


def machine_create_args(kernel: str, protocol: str, port: int | None,
                        domain: str = "") -> list[str]:
    """内核声明支持 `server.node.create` 时，返回 kctl 的 argv；否则空列表。

    能力表由内核自己维护（`kctl.sh capabilities --json`）。PCC 不猜"这个内核能不能
    非交互建节点"：不支持就返回 []，调用方仍然走原来的入口/门控，并在日志里如实说明。

    ★ 这条**只用于单协议内核**。见 `choose_dispatch()`：即使内核声明 supported，
      只要它的默认组合不止一个协议，也不能走这里 —— 一次 create 只会建一个节点。
    """
    if kernel == "hysteria2":      # HY2 有自己的 create 路径，不用这条
        return []
    try:
        from . import kernelcli
        caps = kernelcli.capabilities(kernel)
    except Exception:             # noqa: BLE001 —— 读不到能力表就当不支持
        return []
    # 能力文档的真实形状是 {"commands": {"server.node.create": {...}}}
    # （与 serviceops._supports 同一口径）；早期也见过直接平铺的版本，两种都认。
    cmds = (caps.get("commands") or {}) if isinstance(caps, dict) else {}
    spec = cmds.get("server.node.create") or (
        caps.get("server.node.create") if isinstance(caps, dict) else None) or {}
    if not spec.get("supported"):
        return []
    # ★ 注意：这里**只**回 argv，不再在这里读文件系统做派发自检。
    #   函数契约是"内核声明支持就给出 argv"的**纯函数**（单测直接喂假能力表）；
    #   而 mihomo 的能力表会撒谎（create 编排 `src/conf/all.sh`，没 src/ 必 UNSUPPORTED）。
    #   那条"不建必败任务"的判定被放到 `plan()` 里（见 machine_gate_reason），
    #   这样既保住审计 P0-1 的目标，又不让纯函数随宿主机文件系统漂移。
    proto = (protocol or "").strip()
    if not proto or proto == "default":
        proto = MACHINE_DEFAULT_PROTO.get(kernel, "")
        if not proto:
            return []
    args = ["server", "node", "create", "--proto", proto]
    if port:
        args += ["--port", str(port)]
    if domain:
        args += ["--domain", domain]
    return args


#: 允许走「kctl 单节点 create」的内核 = 默认组合里**只有一个协议**的内核。
#:
#: 2026-12-11 全新安装验收（run=task_xajdjanz08dgw1）：xray 计划 5 个协议、
#: mihomo 计划 5 个，实际只出了 1 个 / 0 个 —— 因为新版 kctl 把
#: `server.node.create` 标成了 supported，而 `_execute()` 优先走 machine_call，
#: 于是"一键全协议"退化成了"建一个节点"，mihomo 的 kctl 还会去安装目录找
#: `src/conf/all.sh`（只有源码缓存里有）从而直接 UNSUPPORTED。
#: 判据改成**按组合长度**，而不是"kctl 说没说 supported"：
#:   * 组合只有 1 个协议（HY2）→ 单节点 create 是正确语义；
#:   * 组合有多个协议 → 必须走原生批量入口，一次把整组建出来。
SINGLE_NODE_KERNELS = ("hysteria2",)

#: manifest 里「非交互批量建节点」的动作 id（四核统一口径）。
BATCH_ACTION_ID = "node.batch_create.batch"


def batch_manifest_action(kernel: str) -> dict | None:
    """从**真实 manifest** 读该内核的批量非交互动作 → 归一化描述。

    返回值三态（区别很重要，别混成一种）：
      * ``{}``   —— manifest 读到了，但**没有** `node.batch_create.batch`：
        该内核不能整组批量建节点（hy2 只有交互式 pty 与单节点 create）；
      * ``None`` —— 根本读不到 manifest（安装根缺清单 / 自定义布局）：
        这时不能判"内核没有批量动作"，只能跳过这层声明检查；
      * dict     —— 动作存在（{id, kind, name, path, rel, args, env, candidates}）。

    "按其能力声明检查"就是这一层：动作在不在、指向哪个脚本，都由内核清单说，
    PCC 不自己编一套。
    """
    import json as _json
    from .config import CONFIG
    here = os.path.dirname(os.path.abspath(__file__))
    repo_root = os.path.dirname(os.path.dirname(here))
    cands = []
    env_dir = os.environ.get("PCC_MANIFESTS")
    if env_dir:
        cands.append(env_dir)
    cands.append(CONFIG.manifests_dir)
    cands.append(os.path.join(repo_root, "manifests"))
    doc = None
    for base in cands:
        path = os.path.join(base, "projects", f"{kernel}.json")
        try:
            with open(path, "r", encoding="utf-8") as fh:
                doc = _json.load(fh)
            break
        except (OSError, ValueError):
            continue
    if not isinstance(doc, dict):
        return None
    for act in doc.get("actions") or []:
        if not isinstance(act, dict) or act.get("id") != BATCH_ACTION_ID:
            continue
        ex = dict(act.get("exec") or {})
        raw_path = str(ex.get("path") or "")
        rel = ""
        for marker in ("{_scripts}/", "{_install_dir}/", "{_scripts_base}/"):
            if raw_path.startswith(marker):
                rel = raw_path[len(marker):]
                break
        return {"id": BATCH_ACTION_ID, "kind": ex.get("kind", ""),
                "name": ex.get("name", ""), "path": raw_path, "rel": rel,
                "args": list(ex.get("args") or []),
                "env": dict(ex.get("env") or {}),
                "candidates": list(ex.get("path_candidates") or [])}
    return {}


def choose_dispatch(kernel: str, combo_len: int, machine_supported: bool) -> tuple[str, str]:
    """选这次执行走哪条路 → (mode, reason)。mode ∈ {"machine", "batch"}。

    batch = 内核自己的**批量非交互入口**（xray `conf/batch.sh --auto`、
    mihomo `src/conf/all.sh --quick`、sing-box `conf/batch.sh batch`）。
    """
    if kernel in SINGLE_NODE_KERNELS:
        return "machine" if combo_len <= 1 else "batch", ""
    if machine_supported and combo_len <= 1:
        return "machine", ""
    if machine_supported:
        return "batch", (f"{kernel} 的默认组合有 {combo_len} 个协议："
                         "kctl 的 server node create 一次只建一个节点，"
                         "不能代表整组 —— 走原生批量入口")
    return "batch", ""


def machine_gate_reason(kernel: str, protocol: str = "") -> str:
    """走 kctl 单节点 create 之前的派发自检 → 不可用原因（"" = 可以用）。

    mihomo 的 `kctl capabilities` 把 `server.node.create` 写成无条件 supported，
    而它实际编排 `src/conf/all.sh --only <proto>`；没有 `src/` 的安装**一定**
    UNSUPPORTED（审计 P0-1）。这种"建了必然失败"的任务不该发出去 ——
    但判定必须发生在**计划阶段**（有上下文），不能塞进纯函数 `machine_create_args`。

    只在真的装了 kctl 时才自检：没 kctl 的机器上能力表本来就为空，
    重复判一次只会得到同一个结论，还会让单测跟着宿主机文件系统漂移。
    """
    try:
        from . import preflight
        if not preflight.has_kctl(kernel):
            return ""
        # create 没有节点名可判（name 只用于 remove 的按片段判据）；传协议当
        # name 会让 mihomo 的按协议脚本判据误伤，这里不传。
        verdict = preflight.check(kernel, "server.node.create", probe=False)
        if verdict.get("usable"):
            return ""
        return str(verdict.get("reason") or "派发前自检未通过")
    except Exception as e:        # noqa: BLE001 —— 自检异常不该阻断建节点
        return ""


#: 各内核**自己的**「覆盖重建」开关（force=true 时原样传下去）。
#:
#: 依据是内核对自身入口的文档化约定（`docs/audit/sing-box-core.md`「SB_BATCH_OVERWRITE=1
#: wipe existing protocol configs first」、`docs/audit/mihomo--core.md`「all.sh --force
#: removes same-protocol old nodes first，.rebuild-bak 暂存，校验失败回滚」）。
#: 没有这个开关的内核**明确标 False** —— 不传一个没人认识的变量去冒充"强制覆盖"。
FORCE_SPEC: dict[str, dict] = {
    "sing-box": {
        "supported": True,
        "env": {"SB_BATCH_OVERWRITE": "1"},
        "argv": [],
        "note": ("强制覆盖：SB_BATCH_OVERWRITE=1（batch.sh 先清掉同名协议配置再重建；"
                 "端口/凭据会重新生成，旧分享链接随之失效）"),
    },
    "mihomo": {
        "supported": True,
        "env": {},
        "argv": ["--force"],
        "note": ("强制覆盖：all.sh --force（先移除同协议旧节点再重建，"
                 "旧配置暂存在 .rebuild-bak，校验失败自动回滚）"),
    },
    "xray": {
        "supported": False,
        "env": {},
        "argv": [],
        "why": ("xray 的非交互入口 conf/batch.sh --auto 没有覆盖/重建开关"
                "（重建只在它的交互菜单第 3 项），PCC 不传没人认识的变量；"
                "要重建请先在节点列表删掉旧节点，或进原生菜单选 3) 重建"),
    },
    "hysteria2": {
        "supported": False,
        "env": {},
        "argv": [],
        "why": ("HY2 是单节点 create：同名节点已存在时内核会直接拒绝，"
                "没有覆盖开关；换一个前缀或端口即可新建"),
    },
}


def force_args(kernel: str, force: bool) -> tuple[dict, list[str], str]:
    """force → 该内核入口的 (env, argv 追加, 说明)。force=False 时三项都为空。

    纯函数（单测直接断言）：PCC 只传**内核自己文档化过的**开关，绝不发明参数。
    """
    spec = FORCE_SPEC.get(kernel) or {}
    if not force:
        return {}, [], ""
    if not spec.get("supported"):
        return {}, [], str(spec.get("why") or "该内核没有覆盖重建开关")
    return dict(spec.get("env") or {}), list(spec.get("argv") or []), str(
        spec.get("note") or "")


def plan(params: dict) -> dict:
    """生成每核的建节点计划（纯计算 + 只读探测，不改任何状态）。

    返回 {ok, base_port, cert, force, kernels:[{kernel,label,ok,reason,protocol,
          node_name,argv,env,combo,notes,next_steps_hint}], notes}
    """
    kernels = list(params["kernels"])
    cert = _pick_cert(params)
    notes: list[str] = []
    if params["cert_mode"] == "existing" and cert is None:
        notes.append("没有可用的已有证书 → 本次按「自签 / 跳过 TLS 类协议」处理"
                     "（HY2 用内核自签，sing-box 用 SB_BATCH_CERT=self，"
                     "xray/mihomo 的批量入口会跳过 TLS 类协议）")

    fixed = params.get("fixed_port")
    hy2_port, hy2_note = (None, "")
    if "hysteria2" in kernels:
        hy2_port, hy2_note = _hy2_free_port(fixed)
        if hy2_note:
            notes.append(f"HY2：{hy2_note}")

    if fixed:
        base = fixed
        notes.append(f"指定端口：基础端口 {base}（各内核仍按自己的协议位顺序占用）")
    elif hy2_port and len(kernels) == 1:
        base = hy2_port
        notes.append(f"用 Hysteria2 自己挑出的空闲端口 {base}")
    else:
        base, auto_notes = _auto_base(kernels, cert is not None)
        notes.extend(auto_notes)

    dp = batch.plan(base, kernels, cert, span=BASE_PORT_SPAN,
                    server_name=params["prefix"], cert_cn=params.get("cert_cn") or "")
    out = {"ok": False, "base_port": dp.base_port, "cert": cert, "notes": notes,
           "warnings": list(dp.warnings), "kernels": [],
           # 这次到底用哪个域名：已有证书 = 用户挑的域名（可能是某个 SAN）；
           # 自签 = 用户填的 CN（没填就是内核默认伪装域名）
           "cert_domain": ((cert or {}).get("cert_domain") or (cert or {}).get("domain")
                           or ""),
           "cert_cn": (params.get("cert_cn") or "") if params.get("cert_mode") == "self" else "",
           "cert_mode": params.get("cert_mode"),
           # 强制覆盖重建：快照里带上，前端/日志能看出这次是"重建"还是"新建"
           "force": bool(params.get("force"))}
    if not dp.ok:
        out["reason"] = dp.reason or "没有可执行的内核"
        early = []
        for k in kernels:
            kp = next((x for x in dp.kernels if x.kernel == k), None)
            gate = dict((kp.gate if kp else None) or {})
            item = {"kernel": k, "label": KERNEL_LABEL.get(k, k),
                    "ok": False, "available": False,
                    "reason": (kp.reason if kp else ""), "gate": gate,
                    "protocol": "", "node_name": "", "argv": [],
                    "combo": [], "notes": []}
            gcode = str(gate.get("code") or "")
            if gcode in ("no_entry", "kctl_missing"):
                item["code"] = "batch_entry_missing"
                item["missing"] = batch.missing_entry_files(k)
            elif gcode == "not_installed":
                item["code"] = "not_installed"
            early.append(item)
        out["kernels"] = early
        return out

    want_proto = params.get("protocol") or DEFAULT_PROTOCOL
    for kp in dp.kernels:
        proto, reject = resolve_protocol(kp.kernel, want_proto)
        knotes = list(kp.notes)
        if not kp.available:
            # 入口缺失 / 未安装：reason 由 batch.detect() 写成"缺哪个文件、找过哪两处"。
            # 给一个机器可读的 code，前端与测试不必解析自然语言。
            gate_code = str((kp.gate or {}).get("code") or "")
            code = ("batch_entry_missing" if gate_code in ("no_entry", "kctl_missing")
                    else ("not_installed" if gate_code == "not_installed" else ""))
            item = {
                "kernel": kp.kernel, "label": KERNEL_LABEL.get(kp.kernel, kp.kernel),
                "ok": False, "available": False, "reason": kp.reason,
                "gate": kp.gate or {}, "protocol": proto, "node_name": "",
                "argv": [], "combo": list(COMBOS[kp.kernel]["combo"]),
                "notes": knotes,
            }
            if code:
                item["code"] = code
            if code == "batch_entry_missing":
                item["missing"] = batch.missing_entry_files(kp.kernel)
            out["kernels"].append(item)
            continue
        if reject:
            out["kernels"].append({
                "kernel": kp.kernel, "label": KERNEL_LABEL.get(kp.kernel, kp.kernel),
                "ok": False, "available": True, "reason": reject,
                "code": "unsupported_protocol", "gate": kp.gate or {},
                "protocol": proto, "node_name": "", "argv": [],
                "combo": list(COMBOS[kp.kernel]["combo"]), "notes": knotes,
            })
            continue
        # HY2 用内核自己挑的端口（如果挑到了），其余用端口规划的结果
        if kp.kernel == "hysteria2" and hy2_port:
            kp.port_start = hy2_port
            kp.port_end = hy2_port
            kp.node_name = batch._hy2_node_name(params["prefix"][:20], hy2_port)
            batch._fill_hy2(kp, params["prefix"])
        name = kp.node_name if kp.kernel == "hysteria2" else clean_name(
            params["prefix"], kp.kernel, kp.port_start)
        # 自签模式：批量入口不接收外部证书
        if params["cert_mode"] == "self" and kp.kernel != "hysteria2":
            knotes.append("自签模式：该内核的批量入口不接收外部证书；"
                          "sing-box 会自己签（SB_BATCH_CERT=self），"
                          "xray/mihomo 会跳过 TLS 类协议")
        combo = list(COMBOS[kp.kernel]["combo"])
        machine_call = machine_create_args(
            kp.kernel, proto, kp.port_start, out.get("cert_domain") or "")
        mode, mode_reason = choose_dispatch(kp.kernel, len(combo), bool(machine_call))
        if mode_reason:
            knotes.append(mode_reason)
        if mode == "machine":
            if kp.argv:
                # HY2：create 的 argv 由 batch._fill_hy2 拼好（bash kctl.sh server node create …）
                argv = list(kp.argv)
                machine_call = []
                entry = " ".join(argv)
            else:
                argv = []
                machine_call = machine_call or []
                entry = "kctl.sh " + " ".join(machine_call)
            # 派发前自检：能力表说 supported、实际要用的文件却不在（mihomo 的
            # create 编排 src/conf/all.sh）→ 不建必败任务，把缺什么写清楚。
            gate_why = machine_gate_reason(kp.kernel, proto)
            if gate_why:
                out["kernels"].append({
                    "kernel": kp.kernel, "label": KERNEL_LABEL.get(kp.kernel, kp.kernel),
                    "ok": False, "available": False, "code": "machine_entry_unusable",
                    "reason": "非交互建节点入口不可用（派发前自检未通过）：" + gate_why,
                    "gate": kp.gate or {}, "protocol": proto, "node_name": "",
                    "argv": [], "combo": combo, "notes": knotes,
                })
                continue
        else:
            # 批量非交互入口：**必须**真的有脚本。没有就如实报错并指出缺哪个
            # 文件（不静默降级成"建一个节点"，也不假装整组建成了）。
            machine_call = []
            argv = list(kp.argv)
            act = batch_manifest_action(kp.kernel)
            if act == {}:
                out["kernels"].append({
                    "kernel": kp.kernel, "label": KERNEL_LABEL.get(kp.kernel, kp.kernel),
                    "ok": False, "available": False, "code": "batch_action_missing",
                    "reason": (f"{kp.kernel} 的 manifest 里没有「{BATCH_ACTION_ID}」"
                               "（非交互批量动作）：该内核不能整组建节点，"
                               "PCC 不会退化成单协议 create 冒充整组"),
                    "gate": kp.gate or {}, "protocol": proto, "node_name": "",
                    "argv": [], "combo": combo, "notes": knotes,
                })
                continue
            if not argv:
                miss = batch.missing_entry_files(kp.kernel)
                out["kernels"].append({
                    "kernel": kp.kernel, "label": KERNEL_LABEL.get(kp.kernel, kp.kernel),
                    "ok": False, "available": False, "code": "batch_entry_missing",
                    "reason": (f"批量建节点入口不存在：缺少 {' / '.join(miss['missing'])}"
                               f"（找过 {miss['install_dir'] or '(无安装目录)'} 与 "
                               f"{miss['source_cache']}）。{miss['hint']}"),
                    "missing": miss, "gate": kp.gate or {}, "protocol": proto,
                    "node_name": "", "argv": [], "combo": combo, "notes": knotes,
                })
                continue
            if act.get("rel") if isinstance(act, dict) else False:
                knotes.append(f"批量动作：{BATCH_ACTION_ID} → {act.get('rel')}")
            elif act is None:
                knotes.append("读不到内核 manifest：跳过批量动作声明检查"
                              "（入口脚本存在与否仍然照查）")
            entry = " ".join([os.path.basename(kp.script or "")] + argv[1:])
        # 强制覆盖（force）：只把该内核自己文档化的开关传下去（见 FORCE_SPEC）。
        fenv, fargv, fnote = force_args(kp.kernel, bool(params.get("force")))
        if fnote:
            knotes.append(fnote)
        env = dict(kp.env)
        env.update(fenv)
        argv = list(argv) + list(fargv)
        if fargv:
            entry = entry + " " + " ".join(fargv)
        out["kernels"].append({
            "kernel": kp.kernel, "label": KERNEL_LABEL.get(kp.kernel, kp.kernel),
            "ok": True, "available": True, "reason": "", "gate": kp.gate or {},
            "protocol": proto, "node_name": name,
            "port_start": kp.port_start, "port_end": kp.port_end,
            "dispatch": mode, "entry": entry, "combo": combo,
            "argv": argv, "env": env,
            "force": bool(params.get("force")),
            "force_supported": bool((FORCE_SPEC.get(kp.kernel) or {}).get("supported")),
            "machine_call": machine_call,
            "batch_script": "" if mode == "machine" else (kp.script or ""),
            # 与 `batch.execute()` 同一口径：cwd 是脚本所在目录（脚本自己用
            # XRAY_BASE / SRV_ROOT / SB_ROOT 定位安装目录，cwd 只是兜底）
            "cwd": os.path.dirname(kp.script or "") or kp.install_dir,
            "notes": knotes,
        })
    out["ok"] = any(k["ok"] for k in out["kernels"])
    return out


# --------------------------------------------------------------------------- 节点清点
def probe_nodes(kernel: str, role: str = "server") -> list[dict]:
    """只读清点某内核当前的节点（用 readers 的同一套探测，不另写解析）。"""
    probe = {
        "xray": lambda: readers.probe_xray_server(),
        "mihomo": lambda: readers.probe_mihomo(role),
        "sing-box": lambda: readers.probe_singbox(role),
        "hysteria2": lambda: readers.probe_hysteria2(role),
    }.get(kernel)
    if probe is None:
        return []
    try:
        rep = probe()
    except Exception:  # noqa: BLE001 —— 清点失败不能把"建成功"翻成失败
        return []
    out = []
    for n in rep.nodes or []:
        out.append({"name": str(n.get("name") or n.get("node_key") or ""),
                    "protocol": str(n.get("protocol") or ""),
                    "port": n.get("port"),
                    "transport": str(n.get("transport") or ""),
                    "security": str(n.get("security") or "")})
    return out


def _node_keys(nodes: list[dict]) -> set[str]:
    return {f"{n.get('name')}|{n.get('port')}|{n.get('protocol')}" for n in nodes}


# --------------------------------------------------------------------------- 运行
class NodeRun:
    """一次「一键建节点」的后台运行（状态机与 InstallRun 同构，便于前端复用体验）。"""

    def __init__(self, task_id: str, plan: dict, actor: str):
        self.id = task_id
        self.actor = actor
        self.plan = plan
        self._lock_handle = None
        self.started_at = util.now()
        self.ended_at: float | None = None
        self.state = "running"
        self.kernels: dict[str, dict] = {}
        self.lock = threading.RLock()
        self.cancel = threading.Event()
        self._ctx = None
        self._lines: dict[str, list[str]] = {}
        self._pending: list[dict] = []
        self._flush_lock = threading.Lock()
        for item in plan["kernels"]:
            self.kernels[item["kernel"]] = {
                **item, "state": "pending", "progress": 0, "message": "",
                "nodes": [], "new_nodes": [], "duration": 0.0, "exit_code": None,
                "stdout_tail": "", "log_lines": 0, "validation": {},
                # 已存在而被跳过的节点（0 新增时 message 与这里都要说清，P1-2）
                "skipped_nodes": [], "skipped_count": 0,
                "next_steps": [],
            }

    # ---- 日志
    def add_log(self, kernel: str, line: str, *, stream: str = "stdout") -> None:
        line = _strip_ansi(str(line).rstrip("\r\n"))
        if not line:
            return
        with self.lock:
            buf = self._lines.setdefault(kernel, [])
            buf.append(line)
            if len(buf) > 1500:
                del buf[: len(buf) - 1500]
            self.kernels[kernel]["log_lines"] = len(buf)
            self._pending.append({"stream": stream, "line": f"[{kernel}] {line}"})
        self.flush_logs()

    def flush_logs(self, force: bool = False) -> None:
        with self._flush_lock:
            if not self._pending:
                return
            entries = list(self._pending)
            self._pending.clear()
        ctx = self._ctx
        if ctx is None or ctx.hub is None:
            return
        try:
            ctx.hub.append_logs(self.id, entries)
        except Exception:  # noqa: BLE001 —— 日志失败不影响建节点
            pass

    def set_state(self, kernel: str, **fields) -> None:
        with self.lock:
            self.kernels[kernel].update(fields)
        self.persist()

    def summary(self) -> dict:
        ok = sum(1 for k in self.kernels.values() if k["state"] == "succeeded")
        failed = sum(1 for k in self.kernels.values() if k["state"] == "failed")
        skipped = sum(1 for k in self.kernels.values() if k["state"] == "skipped")
        degraded = sum(1 for k in self.kernels.values() if k["state"] == "degraded")
        total = len(self.kernels)
        if self.state == "running":
            text = f"正在为 {total} 个内核建节点（成功 {ok} / 失败 {failed}）"
        else:
            # ★ 只有真的新建了节点的内核才叫"成功"：`new_nodes==0` 的内核是**降级**
            #   （已存在被跳过），单独报，不并进成功数（RN 2026-12-11 P1-2）。
            text = f"{total} 个内核：{ok} 成功"
            if degraded:
                text += f" {degraded} 降级（0 新增）"
            if failed:
                text += f" {failed} 失败"
            if skipped:
                text += f" {skipped} 跳过"
        return {"ok": ok, "failed": failed, "skipped": skipped,
                "degraded": degraded, "total": total, "text": text}

    def snapshot(self) -> dict:
        with self.lock:
            ks = [dict(v) for v in self.kernels.values()]
        return {"run_id": self.id, "state": self.state, "actor": self.actor,
                "started_at": self.started_at, "ended_at": self.ended_at,
                "params": {k: v for k, v in self.plan.items() if k != "kernels"},
                "base_port": self.plan.get("base_port"),
                "notes": self.plan.get("notes") or [],
                "summary": self.summary(), "kernels": ks}

    def persist(self) -> None:
        ctx = getattr(self, "_ctx", None)
        if ctx is None:
            return
        data = self.snapshot()
        try:
            ctx.db.execute(
                "UPDATE tasks SET state=?, progress=?, result=?, error=?, ended_at=? "
                "WHERE id=?", (self.state, _progress_of(data), util.dumps(data),
                               self._error_text(), self.ended_at, self.id))
        except Exception:  # noqa: BLE001
            pass

    def _error_text(self) -> str:
        bad = [f"{k}: {v['message']}" for k, v in self.kernels.items()
               if v["state"] == "failed"]
        return "；".join(bad)[:2000]

    # ---- 执行
    def _release_lock(self) -> None:
        """释放跨进程写锁（幂等）；终态对外可见前先释放，避免误判仍在运行。"""
        handle = getattr(self, "_lock_handle", None)
        if handle is not None:
            self._lock_handle = None
            try:
                handle.release()
            except Exception:  # noqa: BLE001
                pass

    def run(self) -> None:
        try:
            for kernel in list(self.kernels):
                if self.cancel.is_set():
                    self.set_state(kernel, state="skipped", message="运行被取消")
                    continue
                self._run_kernel(kernel)
            self._release_lock()
            self.state = "succeeded"
            with self.lock:
                if any(v["state"] == "failed" for v in self.kernels.values()):
                    self.state = "failed"
                elif any(v["state"] == "degraded" for v in self.kernels.values()):
                    # 有内核 0 新增（已存在被跳过）：整轮**不算成功**（P1-2）
                    self.state = "degraded"
        except Exception as e:  # noqa: BLE001
            self._release_lock()
            self.state = "failed"
            for kernel in self.kernels:
                if self.kernels[kernel]["state"] in ("pending", "running"):
                    self.set_state(kernel, state="failed",
                                   message=f"建节点编排异常：{type(e).__name__}: {e}")
        finally:
            self.ended_at = util.now()
            self.persist()
            try:
                from . import inventory
                from .db import to_dict
                row = self._ctx.db.q1("SELECT * FROM hosts WHERE id='local'") \
                    if self._ctx else None
                if row is not None:
                    inventory.scan_host(self._ctx, to_dict(row))
            except Exception:  # noqa: BLE001 —— 清点失败不影响建节点结论
                pass
            self._release_lock()
            self.flush_logs(force=True)

    def _run_kernel(self, kernel: str) -> None:
        item = self.kernels[kernel]
        t0 = time.time()
        if not item.get("ok"):
            # 门控挡住 / 协议不支持：一行说清原因，**不影响**其它内核
            self.set_state(kernel, state="skipped", progress=100,
                           message=item.get("reason") or "该内核本次不建节点")
            self.add_log(kernel, f"跳过：{item.get('reason')}", stream="meta")
            return
        self.set_state(kernel, state="running", progress=10, message="准备建节点")
        before = probe_nodes(kernel)
        mode = "单节点" if item.get("dispatch") == "machine" else "批量非交互"
        self.add_log(kernel, f"方式（{mode}）：{item.get('entry')}（组合："
                             + "、".join(item.get("combo") or []) + "）", stream="meta")
        try:
            res = self._execute(kernel, item)
        except Exception as e:  # noqa: BLE001
            self.set_state(kernel, state="failed", progress=100,
                           message=f"建节点异常：{type(e).__name__}: {e}",
                           duration=round(time.time() - t0, 1))
            self.add_log(kernel, f"异常：{type(e).__name__}: {e}", stream="stderr")
            return
        item["exit_code"] = res.get("code")
        self.set_state(kernel, stdout_tail=(res.get("stdout") or "")[-2000:])
        if not res.get("ok"):
            self.set_state(kernel, state="failed", progress=100,
                           message=res.get("message") or "建节点失败",
                           duration=round(time.time() - t0, 1))
            self.add_log(kernel, f"失败：{res.get('message')}", stream="stderr")
            return
        # 校验（内核自己的校验器；HY2 按节点校验）
        self.set_state(kernel, progress=80, message="校验配置")
        val = {}
        try:
            val = batch._validate(kernel, batch._dir_for(kernel),
                                  node_name=item.get("node_name") or "")
        except Exception as e:  # noqa: BLE001
            val = {"cmd": "", "ok": None, "detail": f"校验器异常：{e}"}
        self.set_state(kernel, validation=val)
        if val.get("ok") is False:
            # 失败原因**不许为空**：RN 2026-12-08 现场"节点已生成但配置校验失败："
            # 后面什么都没有（校验器缺面板时 detail 是空串），用户无法判断要修什么。
            # 这里再兜一层：就算 batch 那边漏了，也要把命令与内核原文摆出来。
            reason = str(val.get("detail") or "").strip()
            cmd = str(val.get("cmd") or "").strip()
            node_name = str(item.get("node_name") or "").strip()
            where = f"节点 {node_name}" if node_name else "节点名未知"
            if not reason:
                reason = ("内核校验器没有给出原因" + (f"（命令：{cmd}）" if cmd else
                                                  "（且没有可用的校验命令）"))
            if cmd and cmd not in reason:
                reason = f"{reason}（命令：{cmd}）"
            # 校验对象必须一起打印：RN 现场就是"只报失败、不说是哪个节点"，
            # 用户拿不到任何可执行的信息。
            self.set_state(kernel, state="failed", progress=100,
                           message=f"节点已生成但配置校验失败（{where}）：" + reason[:300],
                           duration=round(time.time() - t0, 1))
            self.add_log(kernel, f"校验失败：{reason}", stream="stderr")
            return
        after = probe_nodes(kernel)
        new_keys = _node_keys(after) - _node_keys(before)
        new_nodes = [n for n in after
                     if f"{n.get('name')}|{n.get('port')}|{n.get('protocol')}" in new_keys]
        if not new_nodes:
            new_nodes = []
        self.set_state(kernel, nodes=after, new_nodes=new_nodes)
        steps = _next_steps(kernel, new_nodes or after, item)
        self.set_state(kernel, next_steps=steps)
        if new_nodes:
            names = "、".join(f"{n['name']}({n.get('port') or '?'} "
                              f"{n.get('protocol') or '?'})" for n in new_nodes[:8])
            msg = f"已创建 {len(new_nodes)} 个节点：{names}"
            if kernel == "hysteria2":
                # 内核的**非交互**建节点路径明确返回 `started:false`（不会自己启动），
                # 所以"建完就启动"必须由 PCC 补：调内核自己的 `node start`（它内部
                # `systemctl enable --now`），再回读实例状态——"发了命令"不等于"起来了"。
                started, start_err = [], []
                for n in new_nodes:
                    name = str(n.get("name") or "").strip()
                    if not name:
                        continue
                    try:
                        res = hy2.node_action({"action": "start", "node": name})
                    except Exception as e:                      # noqa: BLE001
                        start_err.append(f"{name}：{type(e).__name__}: {e}")
                        continue
                    # 成功的判据必须同时满足：内核说 OK **且** 亲眼看到 final_state=active。
                    # 只看 `state` 会漏掉 ROLLED_BACK（失败已回滚）与"命令成功但实例没起来"
                    # —— 审查员第二轮就是抓住了这个：状态码 OK 不等于在跑。
                    st = str(res.get("state") or "").upper()
                    final = str(res.get("final_state") or "").strip().lower()
                    if st != "OK" or final != "active":
                        why = res.get("kernel_error") or (
                            f"内核状态 {st or '未知'}、单元实际 {final or '未知'}")
                        start_err.append(f"{name}：{why}")
                    else:
                        started.append(name)
                inst = readers.hy2_node_instances()
                if inst:
                    running = [i for i in inst if i.get("active") == "active"]
                    enabled_n = [i for i in inst if i.get("enabled")]
                    self.set_state(kernel, instances=inst)
                    msg += (f"；已自动启动 {len(started)}/{len(new_nodes)} 个节点，"
                            f"实例运行 {len(running)}/{len(inst)}、开机自启 {len(enabled_n)}/{len(inst)}")
                else:
                    msg += f"；已自动启动 {len(started)}/{len(new_nodes)} 个节点"
                if start_err:
                    msg += "；启动失败：" + "；".join(start_err)[:200]
                    self.set_state(kernel, state="failed", progress=100,
                                   message=msg, duration=round(time.time() - t0, 1))
                    self.add_log(kernel, msg, stream="stderr")
                    return
        else:
            # 内核没有新增节点（整组已存在 = 幂等跳过）。
            #
            # RN 2026-12-11 最终验收 P1-2：这里原来记 `succeeded`，于是已铺过节点的
            # 机器上"一键建节点"显示"4 内核 4 成功"，实际 xray/sing-box 产出 0 ——
            # 用户会以为建成了。现在按**降级**如实记：不算成功、message 说清跳过了
            # 多少个已存在的节点、以及怎么才能真的重建。
            existing = [str(n.get("name") or "") for n in after if str(n.get("name") or "")]
            skipped_n = len(existing)
            force_on = bool(item.get("force"))
            force_ok = bool(item.get("force_supported"))
            if skipped_n:
                msg = (f"没有新增节点：已存在的 {skipped_n} 个节点被跳过"
                       f"（内核按幂等跳过整组，本次 0 新建）")
            else:
                msg = ("没有新增节点：内核入口执行完成但清点不到任何节点"
                       "（可能在等交互输入或写入被校验回滚，见日志）")
            if force_on and force_ok:
                msg += "；已要求强制覆盖，但内核仍没有产出新节点（见日志）"
            elif force_on and not force_ok:
                msg += "；本内核没有覆盖重建开关（force 未生效），见 notes"
            elif force_ok:
                msg += "；如需重建请用强制覆盖（force=true）"
            else:
                msg += "；本内核没有覆盖重建开关：如需重建请先在节点列表删掉旧节点"
            self.set_state(kernel, state="degraded", progress=100, message=msg,
                           skipped_nodes=existing[:50], skipped_count=skipped_n,
                           duration=round(time.time() - t0, 1))
            if existing:
                self.add_log(kernel, "已存在(跳过)：" + "、".join(existing[:20]), stream="meta")
            self.add_log(kernel, msg, stream="meta")
            return
        self.set_state(kernel, state="succeeded", progress=100, message=msg,
                       duration=round(time.time() - t0, 1))
        self.add_log(kernel, msg, stream="meta")

    def _execute_machine(self, kernel: str, call: list[str]) -> dict:
        """走内核的非交互入口：`kctl.sh <args> --json`。"""
        from . import kernelcli
        self.add_log(kernel, "$ kctl.sh " + " ".join(call), stream="meta")
        try:
            doc = kernelcli.call(kernel, *call, timeout=float(
                os.environ.get("PCC_NODE_TIMEOUT", DEFAULT_TIMEOUT)))
        except kernelcli.CliError as e:
            return {"ok": False, "message": f"内核拒绝：{e.code} {e.message}",
                    "stdout": str(getattr(e, "data", "") or "")}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "message": f"调用内核入口失败：{type(e).__name__}: {e}"}
        data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
        ok = bool(doc.get("ok"))
        msg = str(doc.get("message") or ("created" if ok else "创建失败"))
        if data.get("node"):
            msg += f"（{data.get('node')} {data.get('protocol') or ''} {data.get('port') or '?'}）"
        return {"ok": ok, "code": doc.get("code"), "message": msg,
                "stdout": util.dumps(doc)[:2000],
                "data": data}

    def _execute(self, kernel: str, item: dict) -> dict:
        """跑内核自己的入口（逐行流进日志；失败把内核原文带回来）。

        用**泵线程 + 队列**而不是 `iter(readline)`：主循环必须能在"没有任何输出"
        时定期醒来看超时（否则一个等 stdin 的内核会把整轮任务挂死，见
        `DEFAULT_IDLE` 的注释）。
        """
        call = list(item.get("machine_call") or [])
        if call:
            return self._execute_machine(kernel, call)
        script = str(item.get("batch_script") or "").strip()
        if script and not os.path.isfile(script):
            # 计划里选中的批量入口在执行前消失了（被同步覆盖/删除）：
            # 如实报错并指出缺哪个文件，**绝不**退化成"建一个节点"。
            return {"ok": False, "code": "batch_entry_missing",
                    "message": (f"批量建节点入口不存在：{script} 已不存在"
                                "（同步源码时被换掉/删掉了？重新点「同步内核源码」后再试）")}
        argv = list(item.get("argv") or [])
        if not argv:
            return {"ok": False, "message": "没有可执行的入口命令（探测结果为空）"}
        env = dict(os.environ)
        env.update({k: str(v) for k, v in (item.get("env") or {}).items()})
        env.setdefault("TERM", "dumb")
        cwd = item.get("cwd") or batch._dir_for(kernel) or "/"
        self.add_log(kernel, "$ " + " ".join(argv), stream="meta")
        timeout = int(os.environ.get("PCC_NODE_TIMEOUT", DEFAULT_TIMEOUT))
        idle = int(os.environ.get("PCC_NODE_IDLE", DEFAULT_IDLE))
        # 只有 sing-box 的 batch.sh 会问两个问题（与 `batch._fill_command` 同一口径）；
        # 其余内核一律 DEVNULL —— 让"读 stdin"立刻拿到 EOF，绝不挂住。
        stdin_data = SINGBOX_ANSWERS if kernel == "sing-box" else ""
        t0 = time.time()
        try:
            proc = subprocess.Popen(
                argv, cwd=cwd or None, env=env,
                stdin=subprocess.PIPE if stdin_data else subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, bufsize=1, start_new_session=True)
        except OSError as e:
            return {"ok": False, "message": f"无法启动内核入口：{e}"}
        if stdin_data and proc.stdin is not None:
            try:
                proc.stdin.write(stdin_data)
                proc.stdin.flush()
            except OSError:
                pass
        # 应答写完**立刻关掉** stdin：不然内核再读一次就永远等下去
        try:
            if proc.stdin is not None:
                proc.stdin.close()
        except Exception:  # noqa: BLE001
            pass

        q: "queue.Queue[str]" = queue.Queue()
        stdout: list[str] = []

        def _pump() -> None:
            try:
                assert proc.stdout is not None
                for line in iter(proc.stdout.readline, ""):
                    q.put(line)
            except Exception:  # noqa: BLE001 —— 读线程不能把异常抛给任务
                pass
            finally:
                q.put("")

        threading.Thread(target=_pump, name=f"pcc-nodes-{kernel}", daemon=True).start()
        last_output = time.time()
        code: int | None = None
        try:
            while True:
                try:
                    line = q.get(timeout=0.5)
                except queue.Empty:
                    line = None
                if line == "":
                    break
                if line is not None:
                    last_output = time.time()
                    self.add_log(kernel, line)
                    stdout.append(_strip_ansi(line))
                    pct = min(75, 15 + int((time.time() - t0) / max(timeout, 1) * 60))
                    with self.lock:
                        self.kernels[kernel]["progress"] = max(
                            self.kernels[kernel]["progress"], pct)
                now = time.time()
                if now - t0 > timeout:
                    _kill(proc)
                    return {"ok": False, "code": None, "stdout": "".join(stdout),
                            "message": f"建节点超时（>{timeout}s）"}
                if proc.poll() is not None and q.empty() and line is None:
                    break
                if now - last_output > idle:
                    _kill(proc)
                    return {"ok": False, "code": None, "stdout": "".join(stdout),
                            "message": (f"内核入口 {idle}s 没有任何输出（很可能在等交互输入）："
                                        + " ".join(argv))}
            code = proc.wait()
        finally:
            try:
                if proc.stdout is not None:
                    proc.stdout.close()
            except Exception:  # noqa: BLE001
                pass

        text = "".join(stdout)
        if code != 0:
            return {"ok": False, "code": code, "stdout": text,
                    "message": _failure_message(kernel, text, code)}
        if kernel == "hysteria2":
            doc = batch._parse_kctl_json(text)
            data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
            if not doc.get("ok") or not data.get("created"):
                return {"ok": False, "code": code, "stdout": text,
                        "message": (f"{doc.get('code') or 'NOT_CREATED'}: "
                                    f"{doc.get('message') or '内核没有回报 created:true'}")}
            self.set_state(kernel, node=batch._hy2_node_from_payload(data))
        return {"ok": True, "code": code, "stdout": text}


def _kill(proc: "subprocess.Popen") -> None:
    """杀掉内核入口（连带它的进程组：原生脚本会再 fork 子进程）。"""
    try:
        os.killpg(os.getpgid(proc.pid), 9)
    except Exception:  # noqa: BLE001
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass
    try:
        proc.wait(timeout=5)
    except Exception:  # noqa: BLE001
        pass


def _failure_message(kernel: str, text: str, code: int | None) -> str:
    """失败时优先搬内核自己的话（kctl 的 JSON / 脚本最后几行），不吞成"退出码 1"。"""
    doc = batch._parse_kctl_json(text)
    if doc.get("message"):
        return f"{doc.get('code') or 'ERROR'}: {doc.get('message')}"
    tail = [ln for ln in _strip_ansi(text).splitlines() if ln.strip()][-6:]
    return f"{KERNEL_LABEL.get(kernel, kernel)} 入口退出码 {code}" + (
        f"：{' '.join(tail)}"[:400] if tail else "")


def _next_steps(kernel: str, nodes: list[dict], item: dict) -> list[dict]:
    """结果里的「下一步」按钮（前端直接画，不拼命令）。

    **不自动启用、不自动放行端口**（既有语义）：启动与放行都要用户点。
    """
    steps: list[dict] = []
    first = nodes[0] if nodes else {}
    if kernel == "hysteria2" and first.get("name"):
        steps = batch._hy2_next_steps({
            "name": first.get("name"), "port": first.get("port")})
    else:
        steps.append({
            "id": f"{kernel}.service.start", "label": "启动内核服务",
            "hint": "POST /api/kernels/<kernel>/service（只 systemctl start，不改配置）",
            "method": "POST", "path": f"/api/kernels/{kernel}/service",
            "body": {"op": "start", "role": "server"},
        })
        # 放行端口：PCC 目前只有 HY2 的 `/api/client/hysteria2/firewall/allow`
        # （kctl server firewall allow）。其余三个内核**没有**这个接口 ——
        # 不编一个假按钮，只把该放行的端口写进 hint 让用户去宿主/云侧放行。
        port = first.get("port")
        if port:
            steps.append({
                "id": f"{kernel}.firewall.manual", "label": f"待放行端口 {port}",
                "hint": (f"宿主防火墙与云安全组要放行 {port}；PCC 里这个内核还没有"
                         "放行接口（HY2 才有 kctl server firewall allow）"),
                "manual": True,
            })
    return steps


def _progress_of(data: dict) -> int:
    ks = data.get("kernels") or []
    if not ks:
        return 0
    return int(sum(int(k.get("progress") or 0) for k in ks) / len(ks))


# --------------------------------------------------------------------------- 对外 API
_RUNS: dict[str, NodeRun] = {}
_LOCK = threading.RLock()
_ACTIVE = {"id": ""}


def start(ctx, params: dict, actor: str) -> tuple[str, dict]:
    """创建一次后台「一键建节点」任务并启动线程。返回 (task_id, 计划快照)。"""
    if not role_mod.is_server():
        raise util.ApiError(403, "role_mismatch", "建节点只在 Server 角色下执行")
    plan_doc = plan(params)
    if not any(k["ok"] for k in plan_doc["kernels"]):
        raise util.ApiError(409, "nothing_to_create",
                            plan_doc.get("reason")
                            or "没有任何可执行的内核（看每核的门控原因）")
    # 与自定义建节点 `node_schema.create` 共用同一把跨进程锁。
    from .services import locks
    lock_handle = locks.acquire("nodes.create",
                                what=f"node run ({','.join(params.get('kernels') or [])})")
    try:
        with _LOCK:
            active = _ACTIVE.get("id") or ""
            if active and active in _RUNS and _RUNS[active].state == "running":
                raise util.conflict("已经有一个建节点任务在跑，等它结束再试")
            task_id = util.new_id("task", 14)
            run = NodeRun(task_id, plan_doc, actor)
            run._ctx = ctx
            run._lock_handle = lock_handle
            local = ctx.db.q1("SELECT id FROM hosts WHERE id='local'")
            ctx.db.insert("tasks", {
                "id": task_id, "host_id": (local["id"] if local else "local"),
                "project_id": None, "role": "server", "action": "nodes.create",
                "title": f"一键建节点（{len(plan_doc['kernels'])} 个内核）",
                "params": util.dumps({k: v for k, v in params.items()}),
                "state": "running", "progress": 0, "created_by": actor,
                "created_at": util.now(), "started_at": util.now(),
            })
            _RUNS[task_id] = run
            _ACTIVE["id"] = task_id
    except Exception:
        lock_handle.release()
        raise
    ctx.db.audit(actor, "nodes.create.start", target="server",
                 detail={"task_id": task_id, "params": params,
                         "base_port": plan_doc.get("base_port"),
                         "cert": (plan_doc.get("cert") or {}).get("domain", "")})
    try:
        threading.Thread(target=run.run, name=f"pcc-nodes-{task_id[-6:]}",
                         daemon=True).start()
    except Exception:
        lock_handle.release()
        with _LOCK:
            if _ACTIVE.get("id") == task_id:
                _ACTIVE["id"] = ""
        raise
    return task_id, run.snapshot()


def snapshot(ctx, run_id: str) -> dict:
    run = _RUNS.get(run_id)
    if run is not None:
        return run.snapshot()
    row = ctx.db.q1("SELECT * FROM tasks WHERE id=? AND action='nodes.create'",
                    (run_id,))
    if row is None:
        raise util.not_found(f"unknown nodes run {run_id}")
    try:
        data = json.loads(row["result"] or "{}")
    except (TypeError, ValueError):
        data = {}
    if not data:
        data = {"run_id": run_id, "state": row["state"], "kernels": []}
    data["run_id"] = run_id
    data.setdefault("state", row["state"])
    data.setdefault("summary", {"ok": 0, "failed": 0, "skipped": 0, "total": 0,
                                "text": "任务已不在内存中（服务重启过）"})
    return data


def log_text(ctx, run_id: str, kernel: str = "") -> str:
    run = _RUNS.get(run_id)
    if run is not None:
        with run.lock:
            if kernel:
                return "\n".join(run._lines.get(kernel) or [])
            parts = []
            for k in run.kernels:
                parts.append(f"===== {k} =====")
                parts.extend(run._lines.get(k) or [])
            return "\n".join(parts)
    rows = ctx.db.q("SELECT line FROM task_logs WHERE task_id=? ORDER BY seq",
                    (run_id,))
    text = "\n".join(str(r["line"]) for r in rows)
    if kernel:
        text = "\n".join(ln for ln in text.splitlines()
                         if ln.startswith(f"[{kernel}]"))
    return text
