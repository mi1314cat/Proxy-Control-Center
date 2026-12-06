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

import ipaddress
import json
import os
import re
import shutil
import socket

from . import egress, kernelcli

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
def _hysteria_inbounds(d: str) -> tuple[list[dict], list[str]]:
    out: list[dict] = []
    notes: list[str] = []
    files = _conf_files("hysteria2", d)
    if not files:
        return out, ["没有找到客户端配置（current.yaml / config.yaml）"]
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
    return out, notes


def _mihomo_inbounds(d: str) -> tuple[list[dict], list[str]]:
    out: list[dict] = []
    notes: list[str] = []
    files = _conf_files("mihomo", d)
    if not files:
        return out, ["没有找到 mihomo 配置（conf/config.yaml）"]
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
    return out, notes


def _json_inbounds(kernel: str, d: str) -> tuple[list[dict], list[str]]:
    out: list[dict] = []
    notes: list[str] = []
    files = _conf_files(kernel, d)
    if not files:
        return out, [f"没有找到 {kernel} 配置"]
    for path in files:
        text = egress.read_text(path)
        if not text:
            continue
        try:
            doc = json.loads(text)
        except ValueError:
            continue
        for ib in doc.get("inbounds") or []:
            if kernel == "sing-box":
                typ = str(ib.get("type") or "")
                scheme = SCHEME_OF_TYPE.get(typ)
                port = ib.get("listen_port") or ib.get("port")
            else:
                typ = str(ib.get("protocol") or "")
                scheme = SCHEME_OF_TYPE.get(typ)
                port = ib.get("port")
            if not scheme or not port:
                continue
            listen = ib.get("listen")
            host = str(listen) if listen not in (None, "") else "0.0.0.0"
            note = ""
            if listen in (None, ""):
                note = "没写 listen：内核默认监听全部网卡（0.0.0.0）"
            out.append(_inbound(scheme, host, int(port),
                                f"{os.path.basename(path)}:{typ}",
                                note=note))
    return out, notes


_COLLECT = {
    "hysteria2": _hysteria_inbounds,
    "mihomo": _mihomo_inbounds,
    "sing-box": lambda d: _json_inbounds("sing-box", d),
    "xray": lambda d: _json_inbounds("xray", d),
}


# --------------------------------------------------------------------------- 动作
def _hy2_action(installed: bool, inbounds: list[dict]) -> dict:
    port = next((i["bind_port"] for i in inbounds), HY2_DEFAULT_SOCKS_PORT)
    target = f"0.0.0.0:{port}"
    suggested = [
        f"bash /root/catmi/hy2/hy2-panel-b.sh client   # 2 客户端 → 3 代理设置 → SOCKS5 监听改成 {target}",
        "systemctl restart hysteria-client.service      # 改完配置要重启才生效",
        f"ss -lntp | grep {port}                        # 自检：应当是 0.0.0.0:{port}",
    ]
    if not installed:
        suggested.insert(0, "bash /root/catmi/hy2/hy2-panel-b.sh client   # 先在客户端面板装内核 / 导入节点")
    return {
        "available": False,
        "capability": "client.lan",
        "supported_by_kernel": False,
        "needs_kernel_support": True,
        "reason": ("HY2 的 kctl.sh 把 client * 全部标成 UNSUPPORTED"
                   "（原文：HY2 由 SSH 手工管理，PCC 仅只读），没有 client lan 能力；"
                   "而 /root/catmi/hy2_client/current.yaml 在内核"
                   "\"PCC 不得直改\"清单里，PCC 不会替你改它"),
        "suggested_commands": suggested,
        "manual_steps": [
            "1) SSH 到本机，跑内核的客户端面板（hy2-panel-b.sh client）",
            "2) 代理设置里把 socks5.listen 从 127.0.0.1:<port> 改成 0.0.0.0:<port>",
            "3) systemctl restart hysteria-client.service",
            "4) 回来点「刷新」，这里会显示局域网 URL",
        ],
        "kernel_side_todo": ("建议内核补一条非交互能力："
                             "kctl.sh client lan --listen 0.0.0.0:<port> --json "
                             "（PCC 已按 client.lan 这个键预留调用）"),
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


# --------------------------------------------------------------------------- 汇总
def entry(kernel: str) -> dict:
    """单个内核的局域网入口视图（**只读**，不发任何写操作）。"""
    kernel = kernel.strip().lower()
    d = egress.kernel_dir(kernel)
    unit = _unit_state(kernel)
    binary = _has_binary(kernel)
    installed = bool(d or unit["present"] or binary)
    inbounds, notes = (_COLLECT.get(kernel) or (lambda _d: ([], [])))(d) if d else ([], [])
    if not d:
        notes = ["没有找到该内核的客户端目录"] + notes

    ips = local_ips()
    lan_urls: list[str] = []
    loopback_urls: list[str] = []
    for ib in inbounds:
        schemes = ["http", "socks5"] if ib["scheme"] == "mixed" else [ib["scheme"]]
        for sch in schemes:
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

    lan_open = bool(lan_urls)
    if kernel == "hysteria2":
        action = _hy2_action(installed, inbounds)
    else:
        action = _generic_action(kernel, inbounds)
    if lan_open:
        action = dict(action, available=False, already_open=True,
                      needs_kernel_support=False, supported_by_kernel=True,
                      reason="已经监听局域网地址，不需要再开；如需收口请在网络层限制来源")

    return {
        "kernel": kernel,
        "label": LABEL.get(kernel, kernel),
        "installed": installed,
        "installed_evidence": {
            "dir": d, "unit": unit, "binary": binary,
        },
        "config": (_conf_files(kernel, d) or [""])[0] if d else "",
        "service": unit,
        "inbounds": inbounds,
        "lan_open": lan_open,
        "lan_urls": lan_urls,
        "lan_reachable": reachable,
        "loopback_urls": loopback_urls,
        "lan_ips": ips,
        "action": action,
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


def open_to_lan(kernel: str) -> dict:
    """「开放到局域网」：**只调内核能力**，绝不自己改内核配置。

    内核声明支持 ``client.lan`` 时才真的执行；否则如实返回"需要内核侧补能力"，
    并把建议命令原样交给用户。
    """
    kernel = (kernel or "").strip().lower()
    if kernel not in KERNELS:
        raise ValueError(f"未知内核：{kernel}（可选 {', '.join(KERNELS)}）")
    before = entry(kernel)
    if before.get("lan_open"):
        return {"ok": True, "already_open": True, "kernel": kernel,
                "lan_urls": before["lan_urls"],
                "note": "该内核已经监听局域网地址，无需再开"}
    caps = kernelcli.capabilities(kernel)
    cmd = ((caps or {}).get("commands") or {}).get("client.lan") or {}
    e = before
    if not cmd.get("supported"):
        return {
            "ok": False, "unsupported": True, "kernel": kernel,
            "capability": "client.lan",
            "needs_kernel_support": True,
            "reason": (e.get("action") or {}).get("reason") or "内核没有 client.lan 能力",
            "suggested_commands": (e.get("action") or {}).get("suggested_commands") or [],
            "kernel_side_todo": (e.get("action") or {}).get("kernel_side_todo") or "",
            "note": "PCC 没有写任何内核配置文件；这一步需要内核侧先提供能力",
        }
    try:
        doc = kernelcli.call(kernel, "client", "lan", "on", timeout=60)
    except kernelcli.CliError as exc:
        return {"ok": False, "unsupported": exc.code == "UNSUPPORTED",
                "kernel": kernel, "code": exc.code, "reason": exc.message}
    return {"ok": True, "kernel": kernel, "capability": "client.lan",
            "data": doc.get("data"), "after": entry(kernel)}
