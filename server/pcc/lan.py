"""各内核「局域网接入入口」的视图 + 「开放到局域网」的诚实契约。

产品背景（用户原话）：
    其他内核在 CC 上都有 Web 面板 + 一个可供局域网设备接入的 SOCKS/HTTP 端口；
    HY2 只有一个协议、不需要 Web 面板，但**同样应该有供局域网设备使用的入口**，
    并且要在 PCC 客户端页面上能看见、能管理。

边界（硬约束，写在这里避免下一个人踩）：
  * PCC **不写**任何内核配置文件。HY2 的 ``/root/catmi/hy2_client/current.yaml``
    明确在内核的"PCC 不得直改的文件"清单里
    （``docs/engineering-knowledge/cores/hysteria2.md`` §"PCC 不得直改的文件"）。
  * "开放到局域网"只走**内核自己的能力**（``kctl.sh`` 的 ``client.lan`` 键）。
    内核没这个能力时，如实返回 ``needs_kernel_support=true`` + 建议命令，
    **不假装成功**，也不偷偷改 yaml。
  * 这是"给局域网设备用的入口"，**不是** PCC 自己的出网（那是 ``egress``）。

只读解析的四类内核配置（形状来自实机核对）：
  * hysteria2: ``current.yaml`` 里 ``socks5: {listen: }`` / ``http: {listen: }``
  * mihomo:    ``mixed-port`` / ``port`` / ``socks-port`` + ``allow-lan`` + ``bind-address``
  * sing-box:  ``inbounds[]`` 的 ``type=mixed|socks|http`` + ``listen`` / ``listen_port``
  * xray:      ``inbounds[]`` 的 ``protocol=socks|http`` + ``listen`` / ``port``

"没写 listen"不等于"只听本机"：sing-box / xray 的 inbound 省略 ``listen`` 时
默认监听 ``0.0.0.0``（全接口）。这一点必须按内核语义处理，否则会把"已经暴露在
局域网"误报成"仅本机"。
"""
from __future__ import annotations

import ast
import ipaddress
import json
import os
import re
import shutil
import socket

from . import egress, kernelcli, readers

KERNELS = ("mihomo", "sing-box", "xray", "hysteria2")
LABEL = {"mihomo": "Mihomo", "sing-box": "Sing-box", "xray": "Xray",
         "hysteria2": "Hysteria2"}

#: 客户端单元候选（只看"文件是否存在"，不去 start/stop 任何东西）
UNITS = {
    "mihomo": ("mihomo-client.service", "mihomo.service"),
    "sing-box": ("sb-client.service", "sing-box.service"),
    "xray": ("xray-client.service", "xrayls.service", "xray.service"),
    "hysteria2": ("hysteria-client.service",),
}

KERNEL_BIN = {"mihomo": "mihomo", "sing-box": "sing-box", "xray": "xray",
              "hysteria2": "hysteria"}

def _unit_dir() -> str:
    """systemd 单元目录（``PCC_UNIT_DIR`` 可覆盖，测试用临时目录）。"""
    return (os.environ.get("PCC_UNIT_DIR") or "").strip() or "/etc/systemd/system"


UNIT_DIR = "/etc/systemd/system"  # 兼容旧引用；真实取值走 _unit_dir()

#: HY2 局域网 SSRF 兜底端口提示（内核客户端默认给 socks5 一个高位端口）
HY2_DEFAULT_SOCKS_PORT = 26542

SCHEME_OF_TYPE = {
    "mixed": "mixed", "socks": "socks5", "socks5": "socks5", "http": "http",
}

# --------------------------------------------------------------------------- 入站三分类
# 用户问题（原话）：
#     "客户端 SB 内核的局域网分发，它其实有两个链接，我记得还有一个，
#      **后面有一个 TUN 的东西**。"
#
# 实机核实（CC，2026-12）：sing-box 客户端真正在听的只有 `mixed` 0.0.0.0:2080
# （`00-mixed.json`）和 clash_api 0.0.0.0:19090（`01-clash.json`，控制口）；
# 但 LAN 配置分发服务 `sb-client-sub.service`（0.0.0.0:9293）给了**两条链接**：
#   * `/sub/<token>`     → 出站 + DNS + 路由，**不带入站**（设备自己配 socks/http）
#   * `/sub/<token>/tun` → 同上 + `TUN_INBOUND`（`type: tun`, auto_route/strict_route）
# 也就是"后面那个 TUN"是一条**配置**，不是端口。所以一个 inbound 不能只按
# "listen 是不是 0.0.0.0"来判定"这是不是局域网入口"——必须先按类型分成三类。
PROXY_TYPES = ("mixed", "socks", "socks5", "http")
TUN_TYPES = ("tun", "tun-in")
#: 内核自己的透明代理接管方式 / 控制口：**不是**局域网设备能填的代理端口
CONTROL_TYPES = ("redirect", "tproxy", "dns", "dokodemo-door", "metrics",
                 "api", "clash", "direct")

TUN_LABEL = "TUN 模式（透明代理，作用于本机路由）"
TUN_WHAT = ("TUN 不是监听端口，是一块虚拟网卡：内核把整机流量从这块网卡抓走，"
            "按路由表全量送进代理（包括没配代理的 App）。")
TUN_AFFECTS = ("影响范围：**装上这份配置的那台设备**全局走代理（手机 = 系统 VPN，"
               "Windows = 虚拟网卡 + 路由表）；关掉内核/删掉配置就恢复正常路由。"
               "它对本机局域网里的**其它**设备没有作用。")
CONTROL_LABEL = "透明代理/控制口（redirect / tproxy / dns）"


def classify_inbound(typ: str) -> str:
    """内核 inbound 类型 → ``proxy`` / ``tun`` / ``control``。

    * ``proxy``：mixed / socks / http —— **局域网设备能填的代理端口**，
      也是唯一该给"可复制 URL"的一类；
    * ``tun``：虚拟网卡，**没有端口**。要显示成"TUN 模式（透明代理，作用于本机路由）"，
      **不能**当成"局域网入口"，更不能给 URL（填不进代理设置）；
    * ``control``：redirect / tproxy / dns / dokodemo-door / metrics / api ——
      内核自己的接管方式或控制口，同样不是 LAN 代理口。

    未知类型一律算 ``control``：宁可少列一个入口，也不把一个看不懂的端口
    当成"局域网设备填这个"推给用户。
    """
    t = (typ or "").strip().lower()
    if t in PROXY_TYPES:
        return "proxy"
    if t in TUN_TYPES:
        return "tun"
    return "control"


def _tun_entry(*, tag: str, source: str, inbound: dict | None = None,
               origin: str = "config", note: str = "") -> dict:
    """一条 TUN 记录（**没有端口、没有可复制 URL**，只有"它是什么/影响什么"）。"""
    inbound = inbound or {}
    address = inbound.get("address") or inbound.get("addresses") or []
    if isinstance(address, str):
        address = [address]
    return {
        "kind": "tun",
        "origin": origin,              # config | distribution
        "type": str(inbound.get("type") or "tun"),
        "tag": tag or str(inbound.get("tag") or ""),
        "label": TUN_LABEL,
        "what": TUN_WHAT,
        "affects": TUN_AFFECTS,
        "address": [str(a) for a in address if str(a).strip()],
        "auto_route": inbound.get("auto_route"),
        "strict_route": inbound.get("strict_route"),
        "stack": str(inbound.get("stack") or ""),
        "mtu": inbound.get("mtu"),
        "source": source,
        "copyable": False,
        "copy_url": "",
        "note": note or ("不是端口：这是虚拟网卡，代理设置里没有可以填它的地方"),
    }


# --------------------------------------------------------------------------- LAN IP
def _is_private(ip: str) -> bool:
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return bool(a.is_private and not a.is_loopback and not a.is_link_local
                and not a.is_multicast and not a.is_unspecified)


def local_ips() -> list[str]:
    """本机可供局域网访问的私有 IPv4（``PCC_LAN_IP`` 可覆盖，测试用）。"""
    override = (os.environ.get("PCC_LAN_IP") or "").strip()
    if override:
        return [override]
    found: list[str] = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            # 不真的发包：只让内核选出口网卡
            s.connect(("1.1.1.1", 80))
            found.append(s.getsockname()[0])
        finally:
            s.close()
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            found.append(info[4][0])
    except OSError:
        pass
    out: list[str] = []
    for ip in found:
        if _is_private(ip) and ip not in out:
            out.append(ip)
    return out


def tcp_probe(host: str, port: int, timeout: float = 1.5) -> bool:
    """从**本机**用局域网 IP 连一次，确认这个入口真的在那个网卡上应答。"""
    if not host or not port:
        return False
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except (OSError, ValueError):
        return False


# --------------------------------------------------------------------------- 小工具
def _scope_of(host: str, *, allow_lan: bool | None = None) -> str:
    """监听地址 → loopback / wildcard / lan / unknown。

    ``allow_lan=False``（mihomo 的 allow-lan）会把 wildcard 降级成 loopback：
    mihomo 里 bind-address '*' 但 allow-lan false 时，实际只监听回环。
    """
    h = (host or "").strip().strip("[]").replace("*", "0.0.0.0")
    if h in ("", "0.0.0.0", "::"):
        return "loopback" if allow_lan is False else "wildcard"
    if h in ("127.0.0.1", "localhost", "::1") or h.startswith("127."):
        return "loopback"
    try:
        if ipaddress.ip_address(h).is_loopback:
            return "loopback"
    except ValueError:
        pass
    if allow_lan is False:
        return "loopback"
    return "lan"


def _unit_state(kernel: str) -> dict:
    """单元存在/启用状态。**只看文件**，不调用 systemctl（不在本机起/停服务）。"""
    for unit in UNITS.get(kernel, ()):
        path = os.path.join(_unit_dir(), unit)
        if os.path.isfile(path):
            enabled = ""
            try:
                target = os.path.join(_unit_dir(), "multi-user.target.wants", unit)
                if os.path.islink(target):
                    enabled = "enabled"
                elif re.search(r"^WantedBy=.*multi-user\.target",
                               egress.read_text(path), re.MULTILINE):
                    enabled = "enabled"
            except OSError:
                enabled = ""
            return {"unit": unit, "present": True, "enabled": enabled or "unknown"}
    return {"unit": (UNITS.get(kernel) or [""])[0], "present": False, "enabled": "absent"}


def _has_binary(kernel: str) -> bool:
    name = KERNEL_BIN.get(kernel, kernel) or kernel
    return bool(shutil.which(name))


def _conf_files(kernel: str, d: str) -> list[str]:
    """内核配置的读入口径（**只读**）。"""
    if kernel == "hysteria2":
        return [p for p in (os.path.join(d, "current.yaml"),
                            os.path.join(d, "config.yaml")) if os.path.isfile(p)]
    if kernel == "mihomo":
        return [p for p in (os.path.join(d, "conf", "config.yaml"),
                            os.path.join(d, "config.yaml")) if os.path.isfile(p)]
    if kernel == "sing-box":
        # 先看 <dir>/conf（实机布局），没有再问 systemd 单元（避免每次都起子进程）
        src = (os.environ.get("PCC_SINGBOX_CONF_DIR")
               or _prefer_dir(os.path.join(d, "conf"))
               or egress.unit_config_path(["sb-client.service", "sing-box.service"],
                                          ("-C", "-D", "-c", "--config", "-config"))
               or os.path.join(d, "conf"))
        files = egress.json_files(src)
        single = os.path.join(d, "config.json")
        if os.path.isfile(single) and single not in files:
            files.append(single)
        return files
    if kernel == "xray":
        src = (os.environ.get("PCC_XRAY_CONF_DIR")
               or _prefer_dir(os.path.join(d, "conf"))
               or egress.unit_config_path(
                   ["xray-client.service", "xrayls.service", "xray.service", "xray@.service"],
                   ("-confdir", "-config", "--config", "-c"))
               # 实机：xray-client.service 的 ExecStart 是包装脚本，真正的 -config
               # 在 xbd 的 runtime 目录（CC 实测 /opt/xray-browser-dialer/runtime）
               or egress.first_existing([
                   "/opt/xray-browser-dialer/runtime",
                   "/opt/xray-browser-dialer/generated",
                   "/opt/xray-browser-dialer/config"])
               or os.path.join(d, "conf"))
        return egress.json_files(src)
    return []


def _prefer_dir(path: str) -> str:
    """该目录里确实有 json 配置才用（避免空 conf/ 把真正的配置路径挡掉）。"""
    return path if egress.json_files(path) else ""


def _yaml_listen(text: str, section: str) -> str:
    """从 hysteria2 的 yaml 里取 ``<section>:\\n  listen: H:P``（不引第三方库）。"""
    m = re.search(rf"^{re.escape(section)}\s*:\s*\n((?:[ \t]+.*\n?)*)", text, re.MULTILINE)
    if not m:
        return ""
    body = m.group(1)
    m2 = re.search(r"^[ \t]+listen\s*:\s*[\"']?([^\s\"'#]+)", body, re.MULTILINE)
    return m2.group(1) if m2 else ""


def _split_listen(value: str) -> tuple[str, int]:
    host, _, port = (value or "").rpartition(":")
    try:
        return host.strip("[]") or "0.0.0.0", int(port)
    except ValueError:
        return "", 0


def _inbound(scheme: str, host: str, port: int, source: str,
             allow_lan: bool | None = None, note: str = "") -> dict:
    scope = _scope_of(host, allow_lan=allow_lan)
    return {"scheme": scheme, "bind_host": host, "bind_port": int(port),
            "listen": f"{host}:{port}", "scope": scope, "source": source,
            "note": note}


# --------------------------------------------------------------------------- 解析
def _hysteria_inbounds(d: str) -> tuple[list[dict], list[str], dict]:
    """HY2 客户端没有 TUN/透明代理入站：它只有 socks5 / http 两个本地代理口。"""
    out: list[dict] = []
    notes: list[str] = []
    files = _conf_files("hysteria2", d)
    if not files:
        return out, ["没有找到客户端配置（current.yaml / config.yaml）"], _empty_extras()
    text = egress.read_text(files[0])
    seen = False
    for section, scheme in (("socks5", "socks5"), ("http", "http")):
        val = _yaml_listen(text, section)
        if not val:
            continue
        seen = True
        host, port = _split_listen(val)
        if not port:
            notes.append(f"{section}.listen 解析不出端口：{val!r}")
            continue
        out.append(_inbound(scheme, host or "0.0.0.0", port,
                            f"{os.path.basename(files[0])}:{section}.listen",
                            note=("内核写法是 0.0.0.0 → 局域网可接入"
                                  if _scope_of(host) != "loopback" else
                                  "内核写法是回环地址 → 只有本机能用")))
    if not seen:
        notes.append("配置里没有 socks5 / http 入站：HY2 客户端默认不开放任何本地代理端口")
    return out, notes, _empty_extras()


def _mihomo_inbounds(d: str) -> tuple[list[dict], list[str], dict]:
    out: list[dict] = []
    notes: list[str] = []
    extras = _empty_extras()
    files = _conf_files("mihomo", d)
    if not files:
        return out, ["没有找到 mihomo 配置（conf/config.yaml）"], extras
    text = egress.read_text(files[0])
    allow = re.search(r"^allow-lan\s*:\s*(true|false)", text, re.MULTILINE | re.IGNORECASE)
    # mihomo 的 allow-lan 默认 false（只听回环）。没写就按内核默认来，别把"仅本机"说成"已开放"。
    allow_lan = (allow.group(1).lower() == "true") if allow else False
    bind = re.search(r"^bind-address\s*:\s*[\"']?([^\"'\s#]+)", text, re.MULTILINE)
    bind_host = (bind.group(1) if bind else "0.0.0.0")
    for key, scheme in (("mixed-port", "mixed"), ("port", "http"),
                        ("socks-port", "socks5")):
        m = re.search(rf"^{key}\s*:\s*(\d+)", text, re.MULTILINE)
        if not m:
            continue
        port = int(m.group(1))
        if not port:
            continue
        note = ""
        if allow is None:
            note = "配置里没有 allow-lan（mihomo 默认 false → 仅本机）"
        elif allow_lan is False:
            note = "allow-lan: false → mihomo 只监听回环"
        out.append(_inbound(scheme, bind_host, port,
                            f"{os.path.basename(files[0])}:{key}",
                            allow_lan=allow_lan, note=note))
    if allow is None and out:
        notes.append("没写 allow-lan 就按内核默认（false）算：局域网连不上")
    # mihomo 的 TUN 不在 inbounds 里，是顶层 `tun:` 段（`enable: true` 才是真的开着）。
    # 它同样是虚拟网卡、同样没有端口 —— 归到 tun 一类，别当成"局域网入口"。
    tun = re.search(r"^tun\s*:\s*\n((?:[ \t]+.*\n?)*)", text, re.MULTILINE)
    if tun:
        body = tun.group(1)
        on = re.search(r"^[ \t]+enable\s*:\s*(true|false)", body,
                       re.MULTILINE | re.IGNORECASE)
        if on and on.group(1).lower() == "true":
            details: dict = {}
            for key in ("address", "auto-route", "strict-route", "stack", "mtu"):
                m2 = re.search(rf"^[ \t]+{key}\s*:\s*([^\n#]+)", body, re.MULTILINE)
                if m2:
                    details[key.replace("-", "_")] = m2.group(1).strip().strip("'\"")
            extras["tun"].append(_tun_entry(
                tag="tun", source=f"{os.path.basename(files[0])}:tun",
                inbound={"type": "tun", "tag": "tun",
                         "address": details.get("address") or [],
                         "auto_route": details.get("auto_route"),
                         "strict_route": details.get("strict_route"),
                         "stack": details.get("stack") or "",
                         "mtu": details.get("mtu")},
                note="mihomo 的 `tun.enable: true`：虚拟网卡接管本机流量，没有监听端口"))
    return out, notes, extras


def _json_inbounds(kernel: str, d: str) -> tuple[list[dict], list[str], dict]:
    """sing-box / xray 的 ``inbounds[]`` **按类型分成三类**（见 ``classify_inbound``）。

    以前这里只认 ``SCHEME_OF_TYPE`` 里的 mixed/socks/http，其余（``tun`` / ``redirect`` /
    ``tproxy`` / ``dns``）被**静默丢掉** —— 于是"sing-box 明明还有一条 TUN"在页面上
    根本不存在。现在：代理口进 ``out``，TUN 进 ``extras['tun']``（虚拟网卡，不给 URL），
    其余进 ``extras['control']``（透明代理/控制口，也不是给局域网设备填的）。
    """
    out: list[dict] = []
    notes: list[str] = []
    extras = _empty_extras()
    files = _conf_files(kernel, d)
    if not files:
        return out, [f"没有找到 {kernel} 配置"], extras
    for path in files:
        text = egress.read_text(path)
        if not text:
            continue
        try:
            doc = json.loads(text)
        except ValueError:
            continue
        base = os.path.basename(path)
        for ib in doc.get("inbounds") or []:
            if kernel == "sing-box":
                typ = str(ib.get("type") or "")
            else:
                typ = str(ib.get("protocol") or "")
            kind = classify_inbound(typ)
            src = f"{base}:{typ or '?'}"
            if kind == "tun":
                # TUN：虚拟网卡，**没有监听端口**。绝不参与 lan_urls。
                tag = str(ib.get("tag") or "")
                extras["tun"].append(_tun_entry(
                    tag=tag, source=src, inbound=dict(ib, type=typ or "tun")))
                continue
            if kind == "control":
                # redirect / tproxy / dns / dokodemo-door / metrics / api：
                # 内核自己的接管方式或控制口，不是局域网设备填的代理地址。
                port = ib.get("listen_port") or ib.get("port") or 0
                listen = ib.get("listen")
                host = str(listen) if listen not in (None, "") else "0.0.0.0"
                extras["control"].append({
                    "kind": "control", "type": typ or "?",
                    "tag": str(ib.get("tag") or ""),
                    "listen": (f"{host}:{port}" if port else ""),
                    "bind_port": int(port) if str(port).isdigit() else 0,
                    "source": src,
                    "label": CONTROL_LABEL,
                    "copyable": False,
                    "note": "不是代理端口：内核自己的透明代理/控制口，局域网设备不要填",
                })
                continue
            scheme = SCHEME_OF_TYPE.get(typ)
            port = (ib.get("listen_port") or ib.get("port")) if kernel == "sing-box" \
                else ib.get("port")
            if not scheme or not port:
                continue
            listen = ib.get("listen")
            host = str(listen) if listen not in (None, "") else "0.0.0.0"
            note = ""
            if listen in (None, ""):
                note = "没写 listen：内核默认监听全部网卡（0.0.0.0）"
            out.append(_inbound(scheme, host, int(port), src, note=note))
    return out, notes, extras


_COLLECT = {
    "hysteria2": _hysteria_inbounds,
    "mihomo": _mihomo_inbounds,
    "sing-box": lambda d: _json_inbounds("sing-box", d),
    "xray": lambda d: _json_inbounds("xray", d),
}


def _empty_extras() -> dict:
    """解析结果的"非代理"侧：``tun``（虚拟网卡）+ ``control``（控制口/透明代理口）。"""
    return {"tun": [], "control": []}


# --------------------------------------------------------------------------- 真实监听
# 用户问题（原话）："SB 和 M 做得不错，我能看见局域网设备连接的端口，但 HY2 和 X
# 看不见；X 我到它的专有面板上可以看见。**你是通过读它的客户端配置文件获取端口吗？**"
#
# 诚实回答：以前是 —— 而且因此错了两次（CC 实测证据见 docs/15-operation-log-...md）：
#   * xray：`xrayls.service`（catmi 的包装单元，此时并没在跑）的 `-confdir` 把配置
#     路径解析到 /root/catmi/xray/conf —— 那是个**空目录**，于是"没有找到 xray 配置"，
#     可真实的 `xray-client` 正监听 192.0.2.178:1080/10809。配置兜底害的。
#   * HY2：/root/catmi/hy2_client 不存在（客户端根本没装），但机器上有 hysteria
#     二进制 → 老逻辑判成"已安装"，页面既没端口也没说"没装"。
#
# 现在的优先级（三条，从上往下）：
#   1. **真实监听**（`ss -lntp`，归属于该内核的进程）—— 真相
#   2. 配置文件（`_COLLECT`）—— 兜底，并明确标注"配置里有、但当前没在听"
#   3. 都没有 → 如实显示"未安装" + 安装入口（只给入口，不执行安装）
#
# 归属判定在 `readers.proc_owner()`：cgroup 单元 > exe/cmdline 安装路径 > 进程名+单元存在。
# 没有 systemd 单元时**不认领**任何监听 —— 宁可说"按配置显示"，也不把别人的
# xray 实例算到这个内核头上。

#: 配置里出现这些类型时，对应端口是控制口/API/DNS，**不是**给局域网设备的代理入口
NON_PROXY_TYPES = ("dokodemo-door", "metrics", "direct", "dns", "clash", "api",
                   "tun", "redirect")


def _port_of(value) -> int:
    """``"0.0.0.0:19090"`` / ``":9090"`` → 端口整数（解析不出返回 0）。"""
    text = str(value or "").strip()
    if not text:
        return 0
    _, _, tail = text.rpartition(":")
    try:
        return int(tail)
    except ValueError:
        return 0


def _non_proxy_ports(kernel: str, d: str) -> set[int]:
    """配置声明的非代理端口（mihomo external-controller / xray api / sing-box dns…）。

    ss 会把这些也列成 LISTEN，如果不排除就会把控制口当成"局域网代理入口"给用户填。
    """
    ports: set[int] = set()
    files = _conf_files(kernel, d) if d else []
    if kernel in ("sing-box", "xray") and files:
        for path in files:
            try:
                doc = json.loads(egress.read_text(path) or "{}")
            except ValueError:
                continue
            for ib in doc.get("inbounds") or []:
                typ = str(ib.get("type") or ib.get("protocol") or "").lower()
                if typ in NON_PROXY_TYPES:
                    port = ib.get("listen_port") or ib.get("port")
                    if isinstance(port, int):
                        ports.add(port)
            if kernel == "sing-box":
                # CC 实测：clash_api.external_controller = 0.0.0.0:19090，
                # 它不是代理入站（是 Web 控制口），不能当"局域网代理入口"给用户填。
                for block in (doc.get("experimental") or {}, doc):
                    api = (block or {}).get("clash_api") or {}
                    port = _port_of(api.get("external_controller"))
                    if port:
                        ports.add(port)
                    v2 = (block or {}).get("v2ray_api") or {}
                    port = _port_of(v2.get("listen"))
                    if port:
                        ports.add(port)
    elif kernel == "mihomo" and files:
        text = egress.read_text(files[0])
        # external-controller / external-ui：形如 `0.0.0.0:9090` 或 `:9090`
        for key in ("external-controller", "external-ui"):
            for m in re.finditer(
                    rf"^{key}\s*:\s*[\"']?(?:[^\s\"':]*):(\d+)", text, re.MULTILINE):
                ports.add(int(m.group(1)))
        # dns 段的 listen（CC 实测 mihomo-client 会额外监听 *:1053，那是 DNS 不是代理）
        dns = re.search(r"^dns\s*:\s*\n((?:[ \t]+.*\n?)*)", text, re.MULTILINE)
        if dns:
            for m in re.finditer(r"listen\s*:\s*[\"']?[^\s\"':]*:(\d+)", dns.group(1)):
                ports.add(int(m.group(1)))
    return ports


def _inbound_from_listener(row: dict, scheme: str, *, config_source: str = "",
                           primary_unit: str = "") -> dict:
    host = "0.0.0.0" if row.get("wildcard") else (row.get("host") or "0.0.0.0")
    ib = _inbound(scheme, host, int(row["port"]),
                  f"ss:{row.get('process') or '?'}[{row.get('pid') or '?'}]",
                  note="这是**实测**监听（ss），不是配置推断")
    ib.update({"live": True, "port_source": "live", "pid": row.get("pid") or 0,
               "process": row.get("process") or "", "owner": row.get("owner") or ""})
    if config_source:
        ib["config_source"] = config_source
    owner = row.get("owner") or ""
    if owner.startswith("cgroup:") and primary_unit:
        unit_name = owner.split(":", 1)[1]
        if unit_name != primary_unit:
            ib["note"] += f"；来自另一个单元 {unit_name}（当前主单元 {primary_unit}）"
    return ib


def _live_inbounds(kernel: str, unit: dict, d: str,
                   config_inbounds: list[dict]) -> tuple[list[dict], dict]:
    """该内核**真实在听**的入口 + 一次侦测的元信息（给页面解释"数据从哪来"）。"""
    info = {
        "checked": False, "available": False, "why": "", "ports": [],
        "source": "config",
    }
    if not unit.get("present"):
        info["why"] = ("没有找到该内核的 systemd 单元，无法确认哪个进程属于它，"
                       "所以这里按配置文件显示")
        return [], info
    try:
        rows = readers.listeners_for_kernel(
            kernel, UNITS.get(kernel, ()), d, unit_present=True)
    except Exception as e:                  # noqa: BLE001
        info["why"] = f"读取真实监听失败（{type(e).__name__}），按配置显示"
        return [], info
    info["checked"] = True
    info["available"] = True
    if not rows:
        info["why"] = "进程当前没有监听任何 TCP 端口（或没有权限看进程归属）"
        return [], info
    # 主单元优先：本机常有"同一个内核的另一个实例"（CC 上就有 /tmp 里的 mihomo 实验实例、
    # 手工起的 xray）。页面要显示的是**PCC 在管的那个单元**的入口，否则全是噪音。
    primary = unit.get("unit") or ""
    if primary:
        in_primary = [r for r in rows if r.get("owner") == f"cgroup:{primary}"]
        if in_primary:
            ignored = [f"{r['host']}:{r['port']}({r.get('owner') or '?'})"
                       for r in rows if r not in in_primary]
            rows = in_primary
            if ignored:
                info["ignored"] = ignored
                info["why"] = (f"已只显示主单元 {primary} 的监听；"
                               f"另有 {len(ignored)} 个其它单元/手工进程在听："
                               + "、".join(ignored[:4])
                               + ("…" if len(ignored) > 4 else ""))
    scheme_of_port = {ib["bind_port"]: ib["scheme"] for ib in config_inbounds}
    source_of_port = {ib["bind_port"]: ib["source"] for ib in config_inbounds}
    skip = _non_proxy_ports(kernel, d)
    out: list[dict] = []
    for row in rows:
        port = int(row["port"])
        if port in skip:
            continue
        scheme = scheme_of_port.get(port, "unknown")
        ib = _inbound_from_listener(row, scheme,
                                    config_source=source_of_port.get(port, ""),
                                    primary_unit=unit.get("unit") or "")
        if scheme == "unknown":
            ib["note"] += "；配置里没有对应入站（可能不是代理口，请核对）"
        out.append(ib)
        info["ports"].append({"host": ib["bind_host"], "port": port,
                              "scheme": scheme, "pid": ib["pid"],
                              "process": ib["process"]})
    info["source"] = "live" if out else "config"
    return out, info


def _merge_inbounds(live: list[dict], config: list[dict], info: dict) -> list[dict]:
    """实测优先 + 配置兜底：同端口以实测为准，纯配置项标注"没在监听"。"""
    if not live:
        out = []
        for ib in config:
            item = dict(ib)
            item.setdefault("live", False)
            item.setdefault("port_source", "config")
            out.append(item)
        return out
    live_ports = {ib["bind_port"] for ib in live}
    merged = list(live)
    for ib in config:
        if ib["bind_port"] in live_ports:
            continue
        item = dict(ib)
        item["live"] = False
        item["port_source"] = "config"
        if info.get("checked"):
            item["note"] = (item.get("note") or "") + "；配置里有这个入站，但没有实测监听" \
                if item.get("note") else "配置里有这个入站，但当前进程没有在监听"
        merged.append(item)
    return merged


def _install_info(kernel: str, *, installed: bool, unit: dict, d: str,
                  has_config: bool, binary: bool) -> dict:
    """未安装时的**入口**（只给信息与入口，PCC 不执行安装）。"""
    entry = f"/cores/{kernel}"
    if installed:
        return {"needed": False, "entry": entry, "hint": "", "command": "",
                "note": ""}
    if kernel == "hysteria2":
        hint = ("HY2 客户端**未安装**：没有 /root/catmi/hy2_client 目录、"
                "也没有 hysteria-client.service 单元")
        command = "bash /root/catmi/hy2/hy2-panel-b.sh client   # 内核自带面板：装客户端 / 导入节点"
    elif not unit.get("present"):
        hint = f"{LABEL.get(kernel, kernel)} 客户端**未安装**：没有找到客户端目录，也没有 systemd 单元"
        command = f"# 在「{LABEL.get(kernel, kernel)}」工作区按内核自带脚本安装（PCC 只调用内核入口）"
    else:
        hint = f"{LABEL.get(kernel, kernel)} 客户端有单元但没有配置文件，无法确认监听"
        command = ""
    return {
        "needed": True,
        "entry": entry,
        "hint": hint,
        "command": command,
        "note": ("PCC 只提供安装入口和校验，不会替你执行安装命令"
                 + ("；本机有内核二进制，但客户端未安装 —— 二进制在不算装好" if binary else "")),
    }


# --------------------------------------------------------------------------- 动作
#: HY2 的「开放到局域网」现在**真的能开**（内核 >= 2.1.7 / kctl 有 client.lan）。
#: 能力的事实来源只有一个：`kctl.sh capabilities` 里的 `client.lan`。
#: 内核太旧（老 kctl 把 client * 全写 UNSUPPORTED）时，如实说"这台机器的内核不支持，
#: 请先更新 kctl"，并给可复制的更新入口 —— **不再**给一份"你自己去改 yaml"的手工步骤
#: 假装那是能力（那正是用户看到的黄色告警 + 日志里 client.lan.open 返回 ok 的来源）。
CLIENT_LAN_KEYS = ("client.lan", "client.lan.set")


def _client_lan_capability(kernel: str) -> dict:
    """读内核声明的 ``client.lan`` 能力（只读；capabilities 本身有 30s 缓存）。"""
    if kernel != "hysteria2":
        return {"supported": False, "checked": False, "reason": "",
                "command": "", "options": [], "since": 0}
    caps = kernelcli.capabilities(kernel) or {}
    cmds = (caps or {}).get("commands") or {}
    cmd = {}
    for key in CLIENT_LAN_KEYS:
        cand = cmds.get(key) or {}
        if cand.get("supported"):
            cmd = cand
            break
    supported = bool(cmd.get("supported"))
    return {
        "supported": supported,
        "checked": bool(caps),
        "since": int(cmd.get("since") or 0),
        "options": list(cmd.get("options") or []),
        "command": (("bash /root/catmi/hy2_client/kctl.sh client lan "
                     "--listen <本机局域网IP>:<端口> --proto both --json")
                    if supported else ""),
        "reason": "" if supported else (
            "这台机器的内核不支持 client.lan（kctl 版本过旧：老版把 client * 全写成 "
            "UNSUPPORTED，只能用面板手工改 current.yaml）" if caps else
            "这台机器的内核不支持 client.lan（读不到 kctl capabilities：kctl.sh 不存在或不可执行）——请先安装/更新 kctl"),
    }


def _hy2_action(installed: bool, inbounds: list[dict], cap: dict | None = None) -> dict:
    cap = cap or {}
    port = next((i["bind_port"] for i in inbounds), HY2_DEFAULT_SOCKS_PORT)
    ips = local_ips()
    host = ips[0] if ips else "127.0.0.1"
    target = f"{host}:{port}"
    kctl_cmd = (f"bash /root/catmi/hy2_client/kctl.sh client lan --listen {target} "
                f"--proto both --json")
    suggested = [
        kctl_cmd,
        f"bash /root/catmi/hy2_client/kctl.sh client lan show --json   "
        f"# 自检：listen / scope 应为 lan，单元应为 active",
        "bash /root/catmi/hy2_client/kctl.sh client lan --listen "
        f"127.0.0.1:{port} --proto both --json   # 改回仅本机",
    ]
    if not cap.get("supported"):
        # 内核确实没有这个能力：唯一诚实的答复是"这台机器的内核不支持，请先更新 kctl"，
        # 同时把"更新之前只能手工做"的那几条命令给全（用户要的是能用，不是免责声明）。
        checked = bool(cap.get("checked"))
        reason = ("这台机器的内核不支持 client.lan（kctl 版本过旧：老版把 client * 全写成 "
                  "UNSUPPORTED）——请先更新 kctl；更新前只能按下面第 1 条在面板里手工改")
        if not checked:
            reason = ("这台机器的内核不支持 client.lan（读不到 kctl capabilities：kctl.sh "
                      "不存在或不可执行）——请先安装/更新 kctl；更新前只能按下面第 1 条在面板里手工改")
        manual = [
            f"bash /root/catmi/hy2/hy2-panel-b.sh client   # 2 客户端 → 3 代理设置 → socks5 填 {target}",
            "systemctl restart hysteria-client.service     # 改完 current.yaml 必须重启才生效",
            f"ss -lntp | grep {port}                        # 自检：应是 {target}",
            kctl_cmd,
        ]
        return {
            "available": False,
            "capability": "client.lan",
            "supported_by_kernel": False,
            "needs_kernel_support": True,
            "reason": reason,
            "suggested_commands": manual,
            "manual_steps": [
                "1) 更新这台机器的内核 CLI（kctl.sh）到含 client.lan 的版本（内核仓库 pcc/2.1-min-fixes）",
                "2) 回来点「开放到局域网」，PCC 会调内核的 client lan 命令自动改+重启+复核+失败回滚",
            ],
            "kernel_side_todo": ("把 hy2 内核更新到 >= 2.1.7（含 client.lan / client.lan.show）："
                                 "内核仓库分支 pcc/2.1-min-fixes 的 kctl.sh + hy2-panel-b.sh；"
                                 "PCC 安装时 kctl 会被分发到 /root/catmi/hy2_client/，"
                                 "面板在 /root/catmi/hy2/ —— kctl 会自己找面板，不用手工放一起"),
            "kctl_command": kctl_cmd,
        }
    if not installed:
        suggested.insert(0, "bash /root/catmi/hy2/hy2-panel-b.sh client   "
                            "# 先在客户端面板装内核 / 导入节点")
    return {
        "available": True,
        "capability": "client.lan",
        "supported_by_kernel": True,
        "needs_kernel_support": False,
        "reason": "",
        "listen_target": target,
        "proto": "both",
        "kctl_command": kctl_cmd,
        "suggested_commands": suggested,
        "manual_steps": [],
        "kernel_side_todo": "",
        "note": ("PCC 只调内核能力：备份 → 写 → 校验 → 重启 hysteria-client → 轮询 is-active "
                 "→ ss 复核新地址；任一步失败内核会**自动回滚**并带原文返回"),
    }


def _generic_action(kernel: str, inbounds: list[dict]) -> dict:
    port = next((i["bind_port"] for i in inbounds), 0) or 0
    if kernel == "mihomo":
        cmds = [
            "sed -i 's/^allow-lan:.*/allow-lan: true/' <mihomo>/conf/config.yaml",
            "sed -i \"s/^bind-address:.*/bind-address: '*'/\" <mihomo>/conf/config.yaml",
            "systemctl restart mihomo-client",
        ]
        reason = "mihomo 的 LAN 由 allow-lan + bind-address 决定，kctl.sh 没有 client.lan 键"
    elif kernel == "sing-box":
        cmds = [f"# 把 <sb-conf>/ 里那个 mixed inbound 的 listen 改成 \"0.0.0.0\"（当前 {port or '?'}）",
                "systemctl restart sb-client"]
        reason = "sing-box 的 LAN 由 inbound.listen 决定，kctl.sh 没有 client.lan 键"
    else:
        cmds = [f"# 把 xray-client.json 里 inbound 的 listen 改成 0.0.0.0（当前 {port or '?'}）",
                "systemctl restart xray-client"]
        reason = "xray 的 LAN 由 inbound.listen 决定，kctl.sh 没有 client.lan 键"
    return {
        "available": False,
        "capability": "client.lan",
        "supported_by_kernel": False,
        "needs_kernel_support": True,
        "reason": reason,
        "suggested_commands": cmds,
        "manual_steps": [],
        "kernel_side_todo": "",
    }



# --------------------------------------------------------------------------- 配置分发（两条链接）
# CC 实测（只读，2026-12）：`sb-client-sub.service` 的 ExecStart 是
#   python3 /opt/sb-client/share-state/sub_server.py --port 9293 --token-file …/sub-token
# 它就是个 HTTP 服务，给局域网设备**分发 sing-box 配置**，而且有**两条**路径：
#   /sub/<token>       → 出站 + DNS + 路由，inbounds 为 null（代理口由设备自己配）
#   /sub/<token>/tun   → 同上 + tun 入站（虚拟网卡，auto_route/strict_route 打开）
# 用户记的"后面有一个 TUN 的东西"就是第二条。它不是端口、不是代理入口，
# 所以绝不能混进 lan_urls；但它**必须**出现在页面上（否则用户以为只剩一个）。
DIST_UNITS = ("sb-client-sub.service", "sing-box-sub.service", "sb-sub.service")
DIST_DEFAULT_PORT = 9293


def _unit_arg(text: str, flag: str) -> str:
    """从单元/命令行文本里取 ``--flag value``（也接受 ``--flag=value``）。"""
    m = re.search(rf"{re.escape(flag)}(?:\s*=\s*|\s+)(\"[^\"]*\"|'[^']*'|[^\s\"']+)",
                  text or "")
    return m.group(1).strip("\"'") if m else ""


def _mask_token(token: str) -> str:
    t = (token or "").strip()
    if not t:
        return ""
    return t if len(t) <= 8 else f"{t[:4]}…{t[-4:]}"


def _sub_tun_inbound(script: str) -> dict | None:
    """从分发脚本里读出 ``TUN_INBOUND`` 模板（``ast`` 解析一个字面量字典，不执行任何代码）。

    读不到就返回 ``None`` —— 宁可不显示地址/MTU，也不编一个。
    """
    try:
        tree = ast.parse(script)
    except (SyntaxError, ValueError):
        return None
    for node in tree.body:
        targets = []
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign):
            targets = [node.target]
        if not any(isinstance(t, ast.Name) and t.id == "TUN_INBOUND" for t in targets):
            continue
        value = getattr(node, "value", None)
        if value is None:
            return None
        try:
            data = ast.literal_eval(value)
        except (ValueError, SyntaxError):
            return None
        return data if isinstance(data, dict) else None
    return None


def _lan_distributions(kernel: str, d: str) -> list[dict]:
    """内核自带的「LAN 配置分发」链接（目前只有 sing-box 有）。

    **只读**：读单元文件的 ExecStart 参数 + token 文件 + 分发脚本里的 TUN 模板，
    不请求那条 URL（PCC 不替用户去拉配置）。``proxy_url``/``tun_url`` 都带 token，
    页面用 masked 版本显示；``tun_url`` 不是代理地址，**不给复制**。
    """
    if kernel != "sing-box":
        return []
    unit_name = ""
    unit_text = ""
    for name in DIST_UNITS:
        path = os.path.join(_unit_dir(), name)
        if os.path.isfile(path):
            unit_name = name
            unit_text = egress.read_text(path)
            break
    m = re.search(r"([^\s'\"]+\.py)", unit_text or "")
    script_path = m.group(1) if m else os.path.join(
        d or "", "share-state", "sub_server.py")
    if not (d and os.path.isfile(script_path)):
        alt = os.path.join(d or "", "share-state", "sub_server.py")
        script_path = alt if os.path.isfile(alt) else script_path
    script_text = egress.read_text(script_path) if os.path.isfile(script_path) else ""
    port_text = _unit_arg(unit_text, "--port") or _unit_arg(unit_text, "--listen")
    port = int(port_text) if port_text.isdigit() else 0
    if not port:
        mm = re.search(r"--port\D{0,3}(\d+)", script_text)
        port = int(mm.group(1)) if mm else 0
    if not port and (unit_name or script_text):
        port = DIST_DEFAULT_PORT
    token_file = _unit_arg(unit_text, "--token-file")
    if not (token_file and os.path.isfile(token_file)):
        # 单元里写的是绝对路径（CC: /opt/sb-client/share-state/sub-token）；
        # 目录被搬过/单元是模板时按内核目录兜底找一次。
        token_file = os.path.join(d or "", "share-state", "sub-token")
    token = ""
    if token_file and os.path.isfile(token_file):
        token = egress.read_text(token_file).strip()
    if not (unit_name or script_text):
        return []
    tun_template = _sub_tun_inbound(script_text) if script_text else None
    tun_variant = bool(tun_template) or ('"type": "tun"' in (script_text or ""))
    host = (local_ips() or ["127.0.0.1"])[0]
    tok = _mask_token(token) or "<token>"
    base = f"http://{host}:{port}/sub/{tok}" if port else ""
    listening = False
    if port:
        try:
            listening = tcp_probe("127.0.0.1", port, timeout=0.6)
        except (OSError, ValueError):
            listening = False
    dist = {
        "kernel": "sing-box",
        "kind": "subscription",
        "unit": unit_name,
        "present": bool(unit_name or script_text),
        "listening": listening,
        "port": port,
        "path": "/sub/<token>",
        "tun_path": "/sub/<token>/tun",
        "token_masked": _mask_token(token),
        "token_present": bool(token),
        "proxy_url_masked": base,
        "tun_url_masked": f"{base}/tun" if base else "",
        "tun_variant": tun_variant,
        "tun_inbound": tun_template or None,
        "script": script_path,
        "note": ("这是**配置链接**，不是代理端口：`/sub/<token>` 只给节点+DNS+路由"
                 "（入站由设备自己配），`/sub/<token>/tun` 才带 tun 入站 —— "
                 "后者给手机/Windows 用，会在那台设备上建虚拟网卡"),
        "tun_entry": None,
    }
    if tun_variant:
        dist["tun_entry"] = _tun_entry(
            tag=str((tun_template or {}).get("tag") or "tun-in"),
            source=f"{unit_name or 'sub_server.py'}:/sub/<token>/tun",
            inbound=dict(tun_template or {"type": "tun"}),
            origin="distribution",
            note=("这条不是端口：是配置分发里的 TUN 变体（导入后由那台设备自己建虚拟网卡），"
                  "所以**没有可复制的代理 URL**"))
        dist["tun_entry"]["url_masked"] = dist["tun_url_masked"]
    return [dist]


# --------------------------------------------------------------------------- 汇总
def entry(kernel: str) -> dict:
    """单个内核的局域网入口视图（**只读**，不发任何写操作）。

    端口来源优先级：真实监听（ss）> 配置文件兜底 > 未安装（如实说 + 给安装入口）。
    """
    kernel = kernel.strip().lower()
    d = egress.kernel_dir(kernel)
    unit = _unit_state(kernel)
    binary = _has_binary(kernel)
    config_files = _conf_files(kernel, d) if d else []
    collect = _COLLECT.get(kernel) or (lambda _d: ([], [], _empty_extras()))
    config_inbounds, notes, extras = collect(d) if d else ([], [], _empty_extras())
    if not d:
        notes = ["没有找到该内核的客户端目录"] + notes

    live, listener_check = _live_inbounds(kernel, unit, d, config_inbounds)
    inbounds = _merge_inbounds(live, config_inbounds, listener_check)
    has_config = bool(config_files)
    installed = bool(live) or has_config or unit["present"]
    if not installed:
        notes = ["未安装：这个内核的客户端在本机找不到目录/单元/监听"] + notes

    ips = local_ips()
    lan_urls: list[str] = []
    loopback_urls: list[str] = []
    for ib in inbounds:
        schemes = ["http", "socks5"] if ib["scheme"] == "mixed" else [ib["scheme"]]
        for sch in schemes:
            if sch == "unknown":
                continue
            loopback_urls.append(f"{sch}://127.0.0.1:{ib['bind_port']}")
            if ib["scope"] in ("wildcard", "lan"):
                hosts = [ib["bind_host"]] if ib["scope"] == "lan" else ips
                for host in hosts[:3]:
                    lan_urls.append(f"{sch}://{host}:{ib['bind_port']}")
    # URL 去重保序
    lan_urls = list(dict.fromkeys(lan_urls))
    loopback_urls = list(dict.fromkeys(loopback_urls))

    reachable = {}
    for url in lan_urls:
        try:
            rest = url.split("://", 1)[1]
            host, _, port = rest.rpartition(":")
            reachable[url] = tcp_probe(host, int(port))
        except (ValueError, IndexError):
            reachable[url] = False

    # ---- 三类分开：代理入口（有 URL）/ TUN（虚拟网卡，没有 URL）/ 控制口（不是入口）
    distributions = _lan_distributions(kernel, d)
    tun_entries = [dict(t) for t in (extras.get("tun") or [])]
    for dist in distributions:
        entry_tun = dist.get("tun_entry")
        if entry_tun:
            tun_entries.append(dict(entry_tun))
    control_entries = list(extras.get("control") or [])
    tun_view = {
        "present": bool(tun_entries),
        "label": TUN_LABEL,
        "what": TUN_WHAT,
        "affects": TUN_AFFECTS,
        # TUN 恒无"可复制 URL"：它是虚拟网卡，不是一个能填进代理设置里的地址。
        "copy_urls": [],
        "entries": tun_entries,
        "note": ("TUN/透明代理**不是**局域网入口：它只对装了这份配置的那台设备生效，"
                 "局域网里其它设备填不了它"),
    }
    if tun_entries and not lan_urls:
        notes = notes + ["本机这个内核只有 TUN（透明代理），没有代理端口："
                         "局域网设备拿不到可填的 socks5/http 地址"]
    if control_entries:
        notes = notes + [f"另有 {len(control_entries)} 个非代理口（"
                         + "、".join(sorted({str(c.get("type")) for c in control_entries}))
                         + "）已单独归类，没有当成局域网入口"]

    lan_open = bool(lan_urls)
    cap = _client_lan_capability(kernel)
    if kernel == "hysteria2":
        action = _hy2_action(installed, inbounds, cap)
    else:
        action = _generic_action(kernel, inbounds)
    if lan_open:
        action = dict(action, available=False, already_open=True,
                      needs_kernel_support=False, supported_by_kernel=True,
                      reason="已经监听局域网地址，不需要再开；如需收口请在网络层限制来源")

    port_source = "live" if live else ("config" if config_inbounds else "none")
    if port_source == "config" and listener_check.get("why"):
        notes = notes + [listener_check["why"]]

    return {
        "kernel": kernel,
        "label": LABEL.get(kernel, kernel),
        "installed": installed,
        "installed_evidence": {
            "dir": d, "unit": unit, "binary": binary,
            "config_files": config_files,
            "unit_present": bool(unit.get("present")),
            "live_ports": listener_check.get("ports") or [],
        },
        "config": config_files[0] if config_files else "",
        "service": unit,
        "inbounds": inbounds,
        # 三类入口的显式分栏（页面按这个画，不自己猜）：
        #   proxy_inbounds → 「局域网代理入口」（有可复制 URL）
        #   tun            → 「TUN / 透明代理」（虚拟网卡，没有 URL）
        #   control_entries→ 控制口/透明代理口（只作说明）
        "proxy_inbounds": inbounds,
        "tun": tun_view,
        "has_tun": bool(tun_entries),
        "control_entries": control_entries,
        "lan_distributions": distributions,
        "entries_by_kind": {"proxy": len(inbounds), "tun": len(tun_entries),
                            "control": len(control_entries)},
        "port_source": port_source,
        "listener_check": listener_check,
        "install": _install_info(kernel, installed=installed, unit=unit, d=d,
                                 has_config=has_config, binary=binary),
        "lan_open": lan_open,
        "lan_urls": lan_urls,
        "lan_reachable": reachable,
        "loopback_urls": loopback_urls,
        "lan_ips": ips,
        "action": action,
        "client_lan_capability": cap,
        "notes": notes,
        "warning": ("这些是给局域网设备填的入口，不是 PCC 自己的出网。"
                    "公网不要暴露：不要在路由器上把该端口映射到公网"),
    }


def all_entries() -> list[dict]:
    return [entry(k) for k in KERNELS]


def view() -> dict:
    """页面一次拿全：LAN IP + 四内核入口 + HY2 的"还缺什么"。"""
    entries = all_entries()
    hy2 = next((e for e in entries if e["kernel"] == "hysteria2"), None)
    return {
        "lan_ips": local_ips(),
        "entries": entries,
        "hysteria2": hy2,
        "kernel_side_gaps": [
            {"kernel": e["kernel"], "capability": "client.lan",
             "needs_kernel_support": bool((e.get("action") or {}).get("needs_kernel_support"))}
            for e in entries
        ],
    }


def open_to_lan(kernel: str, *, listen: str = "", proto: str = "both",
                allow_lan: bool | None = None, timeout: float = 180.0) -> dict:
    """「开放到局域网」：**只调内核能力**，绝不自己改内核配置。

    2026-12 起 HY2 的内核补齐了 ``client.lan``（`kctl.sh client lan --listen ...`：
    备份 → 校验 → 写 → validate → 重启 hysteria-client → 轮询 is-active 稳定 1.5s →
    ss 复核 → 失败自动回滚）。所以这里真的**执行**，而不是给一份手工命令。

    返回（前端只画，不再猜）：
      * 成功 ``{ok: true, listen:{socks5,http}, urls:[...], primary, message, data}``
        —— `urls[0]` 就是"局域网设备该填的那个"（前端显示成绿色 + 可复制）
      * 失败/回滚 ``{ok: false, code: ROLLED_BACK|ROLLBACK_FAILED|..., reason, kernel_error,
        rolled_back, rollback_verified, failed_step, backup, manual_commands}``
        —— `reason` 里带内核原文（前端显示成红色）
      * 内核没能力 ``{ok: false, unsupported: true, needs_kernel_support: true, reason,
        suggested_commands, kernel_side_todo}`` —— 文案明说"这台机器的内核不支持，请先更新 kctl"

    ``allow_lan``：只有监听 ``0.0.0.0`` 时才需要（内核的安全闸）。默认（不传）按 true
    处理，但只在 host 是 0.0.0.0 时才真的加参数 —— PCC 默认写**本机局域网 IP**，
    比通配地址更窄、更安全。
    """
    kernel = (kernel or "").strip().lower()
    if kernel not in KERNELS:
        raise ValueError(f"未知内核：{kernel}（可选 {', '.join(KERNELS)}）")
    before = entry(kernel)
    if before.get("lan_open"):
        return {"ok": True, "already_open": True, "kernel": kernel,
                "lan_urls": before["lan_urls"],
                "primary": (before["lan_urls"] or [""])[0],
                "listen": {ib["scheme"]: ib["listen"] for ib in before["inbounds"]
                           if ib.get("scope") in ("lan", "wildcard")},
                "message": "该内核已经监听局域网地址，无需再开",
                "note": "如需收口，把监听改回 127.0.0.1（内核命令见 action.suggested_commands）"}

    cap = before.get("client_lan_capability") or {}
    if not cap.get("supported"):
        # ★ 用户要求的口径：不再"只给命令"的黄色告警，而是明确告诉他要更新内核
        return {"ok": False, "unsupported": True, "kernel": kernel,
                "capability": "client.lan",
                "needs_kernel_support": True,
                "reason": (cap.get("reason")
                           or "这台机器的内核不支持，请先更新 kctl（内核没有 client.lan）"),
                "suggested_commands": (before.get("action") or {}).get("suggested_commands") or [],
                "kernel_side_todo": (before.get("action") or {}).get("kernel_side_todo") or "",
                "note": "PCC 没有写任何内核配置文件；这一步需要内核侧先提供 client.lan"}

    # ---- 目标监听：默认「本机局域网 IP + 现有 socks5 端口」----
    ips = local_ips()
    socks_port = next((ib["bind_port"] for ib in before["inbounds"]
                       if ib.get("scheme") in ("socks5", "mixed")), 0) or HY2_DEFAULT_SOCKS_PORT
    target = (listen or "").strip()
    if not target:
        if not ips:
            return {"ok": False, "kernel": kernel, "code": "NO_LAN_IP",
                    "reason": ("本机没有局域网 IPv4 地址（只有回环/没网卡）：先接通局域网，"
                               "或直接指定 --listen（0.0.0.0 需要 allow_lan=true）")}
        target = f"{ips[0]}:{socks_port}"
    host = target.rpartition(":")[0]
    wildcard = host in ("0.0.0.0", "*", "::")
    want_allow = True if allow_lan is None else bool(allow_lan)

    argv = ["client", "lan", "--listen", target, "--proto", proto]
    if wildcard and want_allow:
        argv.append("--allow-lan")

    try:
        doc = kernelcli.call(kernel, *argv, timeout=timeout)
    except kernelcli.CliError as exc:
        detail = exc.detail if isinstance(exc.detail, dict) else {}
        code = str(exc.code or "INTERNAL")
        kernel_error = str(detail.get("kernel_error") or "")
        reason = str(exc.message or "")
        if kernel_error and kernel_error not in reason:
            reason = f"{reason}｜内核原文：{kernel_error}" if reason else kernel_error
        return {
            "ok": False, "kernel": kernel, "capability": "client.lan",
            "code": code,
            "unsupported": code == "UNSUPPORTED",
            "needs_kernel_support": False,
            "reason": reason or f"内核拒绝了这次改动（{code}）",
            "kernel_error": kernel_error,
            "failed_step": str(detail.get("failed_step") or ""),
            "rolled_back": bool(detail.get("rolled_back")),
            "rollback_verified": bool(detail.get("rollback_verified")),
            "restarted": bool(detail.get("restarted")),
            "backup": str(detail.get("backup") or ""),
            "failed_config_backup": str(detail.get("failed_config_backup") or ""),
            "listen": detail.get("listen") or {},
            "warning": str(detail.get("warning") or ""),
            "manual_commands": [str(c) for c in (detail.get("manual_commands") or [])][:4],
            "target": target,
            "after": entry(kernel),
        }

    data = doc.get("data") or {}
    listen_map = data.get("listen") or {}
    urls = [u for u in (data.get("lan_urls") or []) if u]
    primary = next((u for u in urls if u.startswith("socks5://")), urls[0] if urls else "")
    return {
        "ok": True, "kernel": kernel, "capability": "client.lan", "code": "OK",
        "message": str(doc.get("message") or ""),
        "target": target,
        "proto": proto,
        "changed": bool(data.get("changed")),
        "restarted": bool(data.get("restarted")),
        "listen": listen_map,
        "urls": urls,
        "primary": primary,
        "lan_ips": ips,
        "warning": str(data.get("warning") or ""),
        "close_command": str(data.get("close_command") or ""),
        "data": data,
        "kctl": {"code": str(doc.get("code") or "OK"),
                 "message": str(doc.get("message") or ""),
                 "duration_ms": doc.get("_duration_ms")},
        "after": entry(kernel),
    }
