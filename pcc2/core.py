"""PCC v2 core: only management. Every capability calls the owning repo's
own non-interactive interface; PCC never edits kernel configs, never drives
menus over a PTY, and ships no vendored copies of other projects."""
from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import tempfile
import urllib.request

VERSION = "2.8.4"
KERNELS = ("xray", "sing-box", "mihomo", "hysteria2")
# 统一布局：默认根 CATMI_ROOT=/root/catmi，各项目在 $CATMI_ROOT/<项目>；
# PCC 自身在 $CATMI_ROOT/pcc/{server,client}（角色分工、状态互不串）。
CATMI_ROOT = os.environ.get("CATMI_ROOT", "/root/catmi")

# Unified action -> argv of the owning project's real CLI (verified live).
# "{url}" / "{node}" placeholders are filled from panel input, argv only.
PROJECTS = {
    "xray": {
        "name": "X Core (Xray)", "repo": "mi1314cat/xray-panel", "kind": "kernel",
        "install_args": ["--role", "{role}", "--non-interactive"],
        "actions": {
            "status": ["xcore", "--json", "status"],
            # xcore has no capabilities command; version is its
            # machine-readable identity/capability probe.
            "capabilities": ["xcore", "--json", "version"],
            "recommended": ["xcore", "--json", "server", "batch", "add", "--all-public"],
            # 一键全协议 = exposure public,cdn 全档；两回落档同占 8443 互斥，
            # 不能原样传 --exposure（xcore 整批拒绝），run_action 展开为等价
            # --presets 清单并只保留 vless 回落档（见 XRAY_ALL_PRESETS）。
            "all_protocols": ["xcore", "--json", "server", "batch", "add",
                              "--exposure", "public,cdn"],
            "share_create": ["xcore", "--json", "server", "share", "create"],
            "share_list": ["xcore", "--json", "server", "share", "list"],
            # xcore subscription add 不收位置参数、URL 含令牌不走 argv：
            # run_action 把 url 写 0600 临时文件后传 --url-file。
            "import": ["xcore", "--json", "client", "subscription", "add",
                       "--url-file", "{url_file}"],
            "set_endpoint": ["xcore", "--json", "server", "node", "set-endpoint", "{node}"],
        },
    },
    "sing-box": {
        "name": "SB (sing-box)", "repo": "mi1314cat/sb-panel", "kind": "kernel",
        "install_args": ["{role}", "--noninteractive"],
        "actions": {
            # 新布局无根目录 kctl.sh：服务端机器接口是 conf/sbcli.py；
            # 客户端-only 时 status/capabilities 回退 client.sh（见
            # ACTION_ALTERNATIVES），installed 探测两边目录。
            "status": ["python3", CATMI_ROOT + "/sing-box/conf/sbcli.py", "--json", "status"],
            "capabilities": ["python3", CATMI_ROOT + "/sing-box/conf/sbcli.py", "--json", "capabilities"],
            "recommended": ["python3", CATMI_ROOT + "/sing-box/conf/sbcli.py", "--json", "batch", "add", "--recommended"],
            "all_protocols": ["python3", CATMI_ROOT + "/sing-box/conf/sbcli.py", "--json", "batch", "add", "--all", "--yes"],
            "share_create": ["python3", CATMI_ROOT + "/sing-box/conf/sbcli.py", "--json", "share", "create-all"],
            "share_list": ["python3", CATMI_ROOT + "/sing-box/conf/sbcli.py", "--json", "share", "list"],
            "import": ["sb-client", "add", "{url}"],
            "set_endpoint": ["python3", CATMI_ROOT + "/sing-box/conf/sbcli.py", "--json", "node", "set-endpoint", "{node}"],
        },
    },
    "mihomo": {
        "name": "Mihomo", "repo": "mi1314cat/mihomo-panel", "kind": "kernel",
        "install_args": ["{role}", "--noninteractive"],
        "actions": {
            # 新布局无根目录 kctl.sh：机器接口是 src/mihomo_cli.py，
            # 服务端/客户端各一份（mihomo 与 mihomo-client），互为回退。
            "status": ["python3", CATMI_ROOT + "/mihomo/src/mihomo_cli.py", "--json", "status"],
            "capabilities": ["python3", CATMI_ROOT + "/mihomo/src/mihomo_cli.py", "--json", "capabilities"],
            "recommended": ["python3", CATMI_ROOT + "/mihomo/src/mihomo_cli.py", "--json", "batch", "--recommended"],
            "all_protocols": ["python3", CATMI_ROOT + "/mihomo/src/mihomo_cli.py", "--json", "batch", "--all", "--yes"],
            "share_create": ["python3", CATMI_ROOT + "/mihomo/src/mihomo_cli.py", "--json", "share", "create"],
            "share_list": ["python3", CATMI_ROOT + "/mihomo/src/mihomo_cli.py", "--json", "share", "list"],
            # import 是客户端动作：指 mihomo-client 那份 CLI，url 走 --url
            # 非位置参数（服务端那份仅作客户端目录缺失时回退）。
            "import": ["python3", CATMI_ROOT + "/mihomo-client/src/mihomo_cli.py",
                       "--json", "client", "import", "--url", "{url}"],
            "set_endpoint": ["python3", CATMI_ROOT + "/mihomo/src/mihomo_cli.py", "--json", "node", "set-endpoint", "{node}"],
        },
    },
    "hysteria2": {
        "name": "HY2 (Hysteria2)", "repo": "mi1314cat/hysteria2-core", "kind": "kernel",
        # HY2 install.sh 真实参数只有 [server|client] [--skip-kernel]，
        # 无 --noninteractive：传 role 装完 exec 进交互菜单（EOF 退出
        # 130）；不传 role 且无 tty 时装完打印 usage 退出 0。故 PCC
        # 不传 role，run_argv stdin=DEVNULL 保证非交互。
        "install_args": [],
        "actions": {
            "status": ["bash", CATMI_ROOT + "/hy2/kctl.sh", "status", "--json"],
            "capabilities": ["bash", CATMI_ROOT + "/hy2/kctl.sh", "capabilities", "--json"],
            # 单协议：recommended 与 all_protocols 都是真建节点（salamander
            # 随机密码/BBR/masquerade 代理+自签，建后启动），参数由
            # _hy2_node_create 动态组装；此处 argv 只是入口声明。
            "recommended": ["bash", CATMI_ROOT + "/hy2/kctl.sh", "server", "node", "create"],
            "all_protocols": ["bash", CATMI_ROOT + "/hy2/kctl.sh", "server", "node", "create"],
            # share create 必须 --content-file：run_action 先 server node
            # export --reveal 生成内容文件再传（见 _hy2_share_create）。
            "share_create": ["bash", CATMI_ROOT + "/hy2/kctl.sh", "share", "create",
                             "--content-file", "{content_file}", "--json"],
            "share_list": ["bash", CATMI_ROOT + "/hy2/kctl.sh", "share", "list", "--json"],
        },
        "notes": "单协议；推荐/全协议=真建节点(salamander/BBR/masquerade自签)；"
                 "UDP 不能进 Argo 隧道，set-endpoint 明确不支持",
    },
    "share-service": {
        "name": "Share-Service 公共分享", "repo": "mi1314cat/Share-Service", "kind": "service",
        "install_args": [],
        "actions": {
            "status": ["bash", "/opt/proxy-share-service/panel.sh", "status", "--json"],
            "capabilities": ["bash", "/opt/proxy-share-service/panel.sh", "providers", "--json"],
            "share_list": ["bash", "/opt/proxy-share-service/panel.sh", "list", "--json"],
        },
    },
    "argo": {
        "name": "Argo 隧道", "repo": "mi1314cat/argo", "kind": "service",
        "install_args": ["--yes"],
        "actions": {
            "status": ["bash", CATMI_ROOT + "/argo/kctl.sh", "status", "--json"],
            "capabilities": ["bash", CATMI_ROOT + "/argo/kctl.sh", "capabilities", "--json"],
            "login_status": ["bash", CATMI_ROOT + "/argo/kctl.sh", "tunnel", "login", "--status", "--json"],
            "tunnels": ["bash", CATMI_ROOT + "/argo/kctl.sh", "tunnels", "list", "--json"],
            "attach": ["bash", CATMI_ROOT + "/argo/kctl.sh", "tunnel", "attach", "--node", "{node}", "--project", "{project}", "--json"],
            "start": ["bash", CATMI_ROOT + "/argo/kctl.sh", "tunnel", "start", "--json"],
            "sync": ["bash", CATMI_ROOT + "/argo/kctl.sh", "tunnel", "sync", "--json"],
            "health": ["bash", CATMI_ROOT + "/argo/kctl.sh", "health", "--json"],
        },
    },
    "catsafety": {
        "name": "catSafety 安全门", "repo": "mi1314cat/catSafety", "kind": "service",
        "install_args": [],
        "actions": {
            "status": ["catSafety", "json", "--v2"],
            "capabilities": ["catSafety", "backend", "status"],
            "ssh_status": ["catSafety", "ssh", "status"],
            "ssh_unlock": ["catSafety", "ssh", "unlock"],
        },
        "notes": "仅服务端；SSH 自动识别、误封自动解封",
    },
    "proxy-panel": {
        "name": "proxy-panel 出网代理切换", "repo": "", "kind": "client",
        "install_args": [],
        "actions": {
            "status": ["proxy-panel", "list"],
            "test": ["proxy-panel", "test"],
            "doctor": ["proxy-panel", "doctor"],
            "scan": ["proxy-panel", "scan"],
            "use": ["proxy-panel", "use", "{node}"],
            "off": ["proxy-panel", "off"],
            "env": ["pcc", "proxy", "env", "{node}"],
            "switch_status": ["pcc", "proxy", "status"],
            "switch_doctor": ["pcc", "proxy", "doctor"],
            "speedtest": ["pcc", "proxy", "speedtest", "{node}"],
        },
        "notes": "客户端本机工具：发现/实测走 proxy-panel；切换走 PCC 独立模块 "
                 "pcc2.proxy_switch（大小写变量/profile/systemd/apt/git 全覆盖，"
                 "其他项目可直接 import 调用）",
    },
}


# 角色分工（旧仓习惯：服务端/客户端是两个工作台，不混排）：
# 服务端=装内核/生成节点/分享/Argo/安全门；客户端=导入订阅/出网代理。
ROLE_PROJECTS = {
    "server": ("xray", "sing-box", "mihomo", "hysteria2",
               "share-service", "argo", "catsafety"),
    "client": ("xray", "sing-box", "mihomo", "hysteria2", "proxy-panel"),
}
ROLE_KERNEL_ACTIONS = {
    "server": ("status", "capabilities", "recommended", "all_protocols",
               "share_create", "share_list", "set_endpoint"),
    "client": ("status", "capabilities", "import"),
}


def role_projects(role=None):
    return ROLE_PROJECTS.get(role or "server", ROLE_PROJECTS["server"])


def role_actions(pid, role=None):
    acts = list(PROJECTS[pid]["actions"])
    if PROJECTS[pid]["kind"] == "kernel" and role in ROLE_KERNEL_ACTIONS:
        acts = [a for a in ROLE_KERNEL_ACTIONS[role] if a in acts]
    return acts + ["install"]

WRITE_ACTIONS = {"recommended", "all_protocols", "share_create", "import", "set_endpoint",
                 "attach", "ssh_unlock", "install", "scan", "use", "off", "start", "sync"}

# Xray 一键全协议：exposure=public,cdn 的全部档位（与 xcore preset list
# 对齐，2026-12-28 共 20 档）。vless/trojan 两回落档同占 8443 互斥，
# 原样 --exposure public,cdn 会被 xcore 整批拒绝，故展开为等价
# --presets 清单、只保留 vless 回落档，trojan 回落档明确剔除并在
# 结果里标注（需要 trojan 回落的用户在 xcore 菜单二选一）。
XRAY_ALL_EXPOSURE = "public,cdn"
XRAY_FALLBACK_KEPT = "vless-tls-fallback-8443"
XRAY_FALLBACK_DROPPED = "trojan-tls-fallback-8443"
XRAY_ALL_PRESETS = [
    "vless-reality-vision-pq", "vless-reality-vision",
    "vless-encryption-raw", "vless-xhttp-tls", "vless-xhttp-tls-ech-pq",
    "vless-xhttp-reality-stream-up", "vless-tls-vision",
    "vless-xhttp-reality", "vless-grpc-reality", "trojan-reality",
    "trojan-xhttp-tls", "trojan-tls", "vmess-xhttp-tls", "vmess-tls",
    "shadowsocks-reality", "shadowsocks-tls", "shadowsocks-2022",
    "hysteria2-tls", XRAY_FALLBACK_KEPT,
]
# batch 公共参数透传（k=v）：TLS 档需 domain/cert_file/key_file、
# Reality 档需 reality_target/server_names，缺了 xcore 预校验整批
# 失败并如实报，PCC 不编造域名/证书。
XRAY_BATCH_PARAMS = {
    "domain": "--domain", "cert_file": "--cert-file",
    "key_file": "--key-file", "reality_target": "--reality-target",
    "server_names": "--server-names", "public_host": "--public-host",
    "listen": "--listen", "sni": "--sni", "host": "--host",
}

# SB/mihomo batch 公共参数透传（four all / recommended 同口径）：
# k=v 键名统一（连字符/下划线等价，cert_file 与 cert 都认），各内核
# 只取自己 batch 真实支持的 flag。domain 与 cdn_domain 只给一个时
# 互为回退（CDN 档与 TLS 档同域名是常态，显式给的优先）；SB 无
# --cdn-domain，CDN 域名落到它的 --domain。reality_target 喂
# mihomo --dest（剥端口，dest 只收主机名）。
SB_BATCH_PARAMS = {
    "domain": "--domain", "cert": "--cert", "key": "--key",
    "server": "--server", "listen": "--listen",
    "port_start": "--port-start",
}
MIHOMO_BATCH_PARAMS = {
    "domain": "--domain", "cdn_domain": "--cdn-domain",
    "cert": "--cert", "key": "--key", "host": "--host",
    "dest": "--dest", "fp": "--fp", "ech": "--ech",
    "ech_query": "--ech-query", "cdn_port": "--cdn-port",
    "port_base": "--port-base",
}
_BATCH_BOOL = {"sing-box": {"self_signed": "--self-signed"},
               "mihomo": {"allow_blocked": "--allow-blocked"}}


def _norm_params(params):
    """k=v 键名归一：cdn-domain 与 cdn_domain 等价，值去空白。"""
    return {str(k).replace("-", "_"): str(v).strip()
            for k, v in (params or {}).items() if str(v).strip()}


def _batch_params(project, params):
    """把 four 公共参数翻译成该内核 batch 的 flag 列表。"""
    p = _norm_params(params)
    # 别名归一到各内核认的键
    p.setdefault("cert", p.get("cert_file", ""))
    p.setdefault("key", p.get("key_file", ""))
    p.setdefault("port_start", p.get("port_base", ""))
    p.setdefault("port_base", p.get("port_start", ""))
    if project == "sing-box":
        p.setdefault("domain", p.get("cdn_domain", ""))
        p.setdefault("server", p.get("public_host", ""))
        mapping = SB_BATCH_PARAMS
    else:  # mihomo
        p.setdefault("domain", p.get("cdn_domain", ""))
        p.setdefault("cdn_domain", p.get("domain", ""))
        p.setdefault("host", p.get("public_host") or p.get("server", ""))
        if not p.get("dest") and p.get("reality_target"):
            p["dest"] = p["reality_target"].split(":")[0]
        mapping = MIHOMO_BATCH_PARAMS
    argv = []
    for key, flag in mapping.items():
        if p.get(key):
            argv += [flag, p[key]]
    for key, flag in _BATCH_BOOL.get(project, {}).items():
        if p.get(key, "").lower() in ("1", "true", "yes", "on"):
            argv.append(flag)
    return argv


# Argo carries local HTTP/WS inbounds only; Reality/UDP cannot ride the tunnel.
ARGO_MATRIX = [
    {"kernel": "xray", "protocol": "VLESS + WS/XHTTP + ECH", "argo": True,
     "note": "推荐档；attach 自动改端点到隧道域名"},
    {"kernel": "xray", "protocol": "Reality / RAW 直连", "argo": False,
     "note": "直连协议，不进隧道"},
    {"kernel": "sing-box", "protocol": "VLESS/VMess/Trojan + WS", "argo": True,
     "note": "WS 入站可承载"},
    {"kernel": "sing-box", "protocol": "Hysteria2/TUIC (UDP)", "argo": False,
     "note": "UDP 不能进隧道"},
    {"kernel": "mihomo", "protocol": "VLESS/VMess + WS", "argo": True,
     "note": "WS 入站可承载"},
    {"kernel": "mihomo", "protocol": "Snell/Mieru/Sudoku 直连", "argo": False,
     "note": "直连协议，不进隧道"},
    {"kernel": "hysteria2", "protocol": "Hysteria2 (UDP/QUIC)", "argo": False,
     "note": "明确不支持，set-endpoint 返回 UNSUPPORTED"},
]

_SECRET_KEY = re.compile(r"(token|secret|password|passwd|account|zone|cert|"
                         r"credential|private|url|callback)", re.I)


def redact(obj):
    if isinstance(obj, dict):
        return {k: ("***" if _SECRET_KEY.search(k) and v else redact(v))
                for k, v in obj.items()}
    if isinstance(obj, list):
        return [redact(v) for v in obj]
    return obj


# 旧布局回退：项目还没迁移到 catmi 时，旧路径在位也算已安装、照常调用；
# 迁移后旧路径是软链，catmi 路径直接命中。
LEGACY_PATHS = {CATMI_ROOT + "/argo/kctl.sh": "/opt/argo/kctl.sh",
                CATMI_ROOT + "/hy2/kctl.sh": "/opt/hy2-panel/kctl.sh"}

# 新布局同项目双目录互为回退：mihomo 服务端/客户端各一份
# mihomo_cli.py，status/capabilities 谁在用谁，import 优先客户端份。
ALT_PATHS = {
    CATMI_ROOT + "/mihomo/src/mihomo_cli.py":
        [CATMI_ROOT + "/mihomo-client/src/mihomo_cli.py"],
    CATMI_ROOT + "/mihomo-client/src/mihomo_cli.py":
        [CATMI_ROOT + "/mihomo/src/mihomo_cli.py"],
}

# 主入口缺失时的整条替代 argv（解释器/参数形态不同，不能只换路径）：
# SB 客户端-only 机器没有 conf/sbcli.py，状态走 client.sh --json
# status；client.sh 无 capabilities，--version 作身份探针（如 xray）。
ACTION_ALTERNATIVES = {
    ("sing-box", "status"):
        ["bash", CATMI_ROOT + "/sing-box-client/client.sh", "--json", "status"],
    ("sing-box", "capabilities"):
        ["bash", CATMI_ROOT + "/sing-box-client/client.sh", "--version"],
    ("sing-box", "import"):
        ["bash", CATMI_ROOT + "/sing-box-client/client.sh", "add", "{url}"],
}

# installed 探测路径：服务端或客户端任一目录在位即已安装（新布局
# SB=sing-box/sing-box-client、mihomo=mihomo/mihomo-client）。
PROBE_PATHS = {
    "sing-box": [CATMI_ROOT + "/sing-box/conf/sbcli.py",
                 CATMI_ROOT + "/sing-box-client/client.sh"],
    "mihomo": [CATMI_ROOT + "/mihomo/src/mihomo_cli.py",
               CATMI_ROOT + "/mihomo-client/src/mihomo_cli.py"],
}


def _resolve_path(path: str) -> str:
    if os.path.exists(path):
        return path
    for alt in ALT_PATHS.get(path, []) + \
            ([LEGACY_PATHS[path]] if path in LEGACY_PATHS else []):
        if os.path.exists(alt):
            return alt
    return path


def _argv_head(argv):
    return argv[1] if len(argv) > 1 and argv[0] in ("bash", "python3") \
        else argv[0]


def _head_exists(argv) -> bool:
    head = _argv_head(argv)
    return os.path.exists(_resolve_path(head)) if head.startswith("/") \
        else bool(shutil.which(head))


def _action_argv(project: str, action: str):
    """动作的实际 argv：主入口不在、替代入口在时用替代（如 SB
    客户端-only 的 status 走 client.sh）。"""
    argv = PROJECTS[project]["actions"][action]
    if _head_exists(argv):
        return argv
    alt = ACTION_ALTERNATIVES.get((project, action))
    return alt if alt and _head_exists(alt) else argv


def installed(project: str) -> bool:
    probes = PROBE_PATHS.get(project)
    if probes:
        return any(os.path.exists(_resolve_path(p)) for p in probes)
    return _head_exists(PROJECTS[project]["actions"]["status"])


def missing_files(project: str) -> list:
    """Action entry files that do not exist (partial installs): status
    may work while share/import entries are gone -- say so, don't
    present a half-installed project as fully ready. 主入口或其
    替代/回退路径任一在位即不算缺失。"""
    out = []
    for action, argv in PROJECTS[project]["actions"].items():
        head = _argv_head(argv)
        if not head.startswith("/") or _head_exists(argv):
            continue
        alt = ACTION_ALTERNATIVES.get((project, action))
        if alt and _head_exists(alt):
            continue
        if head not in out:
            out.append(head)
    return out


def describe(role=None) -> dict:
    return {"ok": True, "version": VERSION, "role": role or "server",
            "projects": [
        {"id": pid, "name": PROJECTS[pid]["name"],
         "repo": PROJECTS[pid]["repo"], "kind": PROJECTS[pid]["kind"],
         "installed": installed(pid), "missing_files": missing_files(pid),
         "actions": role_actions(pid, role),
         "notes": PROJECTS[pid].get("notes", "")}
        for pid in role_projects(role)]}


def _fill(argv, params):
    out = []
    for a in argv:
        for k, v in params.items():
            if str(v).strip():
                a = a.replace("{" + k + "}", str(v))
        if "{" in a:
            raise ValueError(f"缺少参数: {a.strip('{}')}（不能为空）")
        out.append(a)
    return out


_SECRET_TEXT = re.compile(
    r"((?:token|password|passwd|secret|api[_-]?key)\s*[=:]\s*)\S+"
    r"|(Bearer\s+)\S+", re.I)


def _redact_text(text: str) -> str:
    return _SECRET_TEXT.sub(lambda m: (m.group(1) or m.group(2)) + "***",
                            text or "")


_SECRET_ARGV_FLAGS = {"--obfs", "--password", "--passwd", "--token",
                      "--secret", "--api-key", "--url"}


def _redact_argv(argv):
    # Import/share URLs carry tokens in the path; --obfs etc. carry a
    # password as the next argv item. Neither is ever echoed back.
    out, mask_next = [], False
    for a in argv:
        if mask_next:
            out.append("***")
            mask_next = False
            continue
        out.append(re.sub(r"https?://\S+", "***", a))
        mask_next = a in _SECRET_ARGV_FLAGS
    return out


def _run_argv_raw(argv, timeout=180):
    """内部执行：data 不脱敏（HY2 export 要拿 share_url 生成内容
    文件）。调用方绝不能把返回值原样回显，出口一律走 run_argv。"""
    if len(argv) > 1 and argv[1].startswith("/"):
        argv = [argv[0], _resolve_path(argv[1])] + list(argv[2:])
    if len(argv) > 1 and argv[1].startswith("/") and not os.path.exists(argv[1]):
        return {"ok": False, "installed": False, "argv": _redact_argv(argv),
                "reason": f"{argv[1]} 不存在，该项目未安装"}
    try:
        env = dict(os.environ)
        for k in ("NO_PROXY", "no_proxy"):
            cur = env.get(k, "")
            env[k] = (cur + ",127.0.0.1,localhost").strip(",")
        # mihomo 客户端份 CLI 做 status/capabilities 时，根/服务名
        # 指客户端目录，否则它默认查服务端根、报假状态。
        if len(argv) > 1 and "/mihomo-client/" in argv[1] and \
                any(a in argv for a in ("status", "capabilities")):
            env.setdefault("CLI_ROOT", CATMI_ROOT + "/mihomo-client")
            if "SRV_ROOT" not in env:
                env["SRV_ROOT"] = CATMI_ROOT + "/mihomo-client"
                env.setdefault("SRV_SERVICE", "mihomo-client")
        # stdin=DEVNULL：所有被调接口都是非交互的；继承 tty 会让
        # HY2 install.sh 之类在装完后进菜单/等选择，聚合假失败。
        proc = subprocess.run(argv, capture_output=True, text=True,
                              timeout=timeout, env=env,
                              stdin=subprocess.DEVNULL)
    except FileNotFoundError:
        return {"ok": False, "installed": False, "argv": _redact_argv(argv),
                "reason": f"{argv[0]} 不存在，该项目未安装"}
    except subprocess.TimeoutExpired:
        return {"ok": False, "argv": _redact_argv(argv),
                "reason": f"超时 {timeout}s"}
    out = (proc.stdout or "").strip()
    data = None
    if out:
        try:
            data = json.loads(out)
        except json.JSONDecodeError:
            pass
    return {"ok": proc.returncode == 0, "exit_code": proc.returncode,
            "argv": _redact_argv(argv), "data": data,
            "stdout": "" if data is not None else out[-4000:],
            "stderr": (proc.stderr or "").strip()[-2000:]}


def run_argv(argv, timeout=180):
    result = _run_argv_raw(argv, timeout)
    if result.get("data") is not None:
        result["data"] = redact(result["data"])
    result["stdout"] = _redact_text(result.get("stdout", ""))
    result["stderr"] = _redact_text(result.get("stderr", ""))
    return result


def _xray_all_protocols(params, dry_run=False):
    argv = ["xcore", "--json", "server", "batch", "add",
            "--presets", ",".join(XRAY_ALL_PRESETS)]
    for key, flag in XRAY_BATCH_PARAMS.items():
        if str(params.get(key, "")).strip():
            argv += [flag, str(params[key]).strip()]
    note = (f"exposure {XRAY_ALL_EXPOSURE} 共 {len(XRAY_ALL_PRESETS) + 1} 档，"
            f"本次建 {len(XRAY_ALL_PRESETS)} 档；回落两档同占 8443 互斥，"
            f"保留 {XRAY_FALLBACK_KEPT}、剔除 {XRAY_FALLBACK_DROPPED}（二选一）")
    if dry_run:
        return {"ok": True, "dry_run": True, "argv": _redact_argv(argv),
                "exposure": XRAY_ALL_EXPOSURE,
                "dropped_fallback": XRAY_FALLBACK_DROPPED, "note": note}
    result = run_argv(argv)
    result.update({"exposure": XRAY_ALL_EXPOSURE,
                   "dropped_fallback": XRAY_FALLBACK_DROPPED, "note": note})
    return result


def _free_udp_port():
    for _ in range(100):
        port = 20000 + secrets.randbelow(40000)
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.bind(("", port))
            return port
        except OSError:
            continue
    raise ValueError("找不到空闲 UDP 端口，请用 port= 显式指定")


def _hy2_node_create(params, action, dry_run=False):
    """HY2 单协议推荐建节点：salamander 随机密码 + BBR + masquerade
    代理 + 自签证书（--domain 即伪装域名、自签 CN/SAN），建后启动。
    name/port/domain/obfs 可用 k=v 覆盖，默认名区分 recommended/all、
    默认端口自动挑空闲 UDP 口；obfs 密码随机生成、绝不回显。"""
    name = str(params.get("name", "")).strip() or (
        "pcc-all" if action == "all_protocols" else "pcc-recommended")
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,23}", name):
        return {"ok": False, "reason": f"节点名非法: {name}（a-z0-9_-，1-24 位）"}
    domain = str(params.get("domain", "")).strip() or "bing.com"
    if not re.fullmatch(r"[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?", domain):
        return {"ok": False, "reason": f"masquerade 域名非法: {domain}"}
    try:
        port = int(params["port"]) if str(params.get("port", "")).strip() \
            else _free_udp_port()
    except (TypeError, ValueError) as e:
        return {"ok": False, "reason": str(e) if str(e) else "port 非法"}
    if not 1024 <= port <= 65535:
        return {"ok": False, "reason": f"port 应为 1024-65535: {port}"}
    obfs = str(params.get("obfs", "")).strip() or secrets.token_hex(16)
    kctl = CATMI_ROOT + "/hy2/kctl.sh"
    create = ["bash", kctl, "server", "node", "create",
              "--name", name, "--port", str(port), "--domain", domain,
              "--masq-type", "proxy", "--obfs-type", "salamander",
              "--obfs", obfs, "--congestion", "bbr",
              "--bbr-profile", "standard", "--json"]
    start = ["bash", kctl, "server", "node", "start",
             "--name", name, "--json"]
    note = ("单协议推荐参数：salamander 混淆（随机密码）+ BBR standard + "
            f"masquerade proxy {domain} + 自签证书；建后启动")
    if dry_run:
        return {"ok": True, "dry_run": True, "argv": _redact_argv(create),
                "steps": [_redact_argv(create), _redact_argv(start)],
                "name": name, "port": port, "domain": domain, "note": note}
    created = run_argv(create)
    if not created.get("ok"):
        return {"ok": False, "argv": _redact_argv(create), "name": name,
                "port": port, "domain": domain, "note": note,
                "create": created, "reason": "HY2 建节点失败，未启动"}
    started = run_argv(start)
    return {"ok": bool(started.get("ok")), "argv": _redact_argv(create),
            "name": name, "port": port, "domain": domain, "note": note,
            "create": created, "start": started,
            **({} if started.get("ok") else
               {"reason": "HY2 节点已建但启动失败"})}


def _temp_secret_file(content: str, suffix=".txt") -> str:
    fd, path = tempfile.mkstemp(prefix="pcc-", suffix=suffix)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(content)
    except BaseException:
        os.unlink(path)
        raise
    return path


def _xray_import(params, dry_run=False):
    """xcore client subscription add 只收 --url-file/--file（URL 含
    令牌不走 argv）：把导入链接写 0600 临时文件、用后即删。"""
    p = _norm_params(params)
    url = p.get("url", "")
    if not url:
        return {"ok": False, "reason": "缺少参数: url（不能为空）"}
    argv = ["xcore", "--json", "client", "subscription", "add",
            "--url-file", "<url-file>"]
    if p.get("name"):
        argv += ["--name", p["name"]]
    if dry_run:
        return {"ok": True, "dry_run": True, "argv": argv,
                "note": "url 写 0600 临时文件经 --url-file 传入，不走 argv"}
    path = _temp_secret_file(url + "\n")
    try:
        argv[argv.index("<url-file>")] = path
        return run_argv(argv)
    finally:
        os.unlink(path)


def _hy2_export_content(data):
    """从 kctl server node export 的 JSON 信封里取分享内容：
    优先 share_url（hysteria2:// URI），没有则 hysteria 原生配置。"""
    doc = data.get("data") if isinstance(data, dict) else None
    if not isinstance(doc, dict):
        doc = data if isinstance(data, dict) else {}
    if doc.get("share_url"):
        return doc["share_url"]
    formats = doc.get("formats") or {}
    for key in ("share_url", "hysteria"):
        fmt = formats.get(key) or {}
        if fmt.get("share_url"):
            return fmt["share_url"]
        if fmt.get("config"):
            return fmt["config"]
    return ""


def _hy2_share_create(params, dry_run=False):
    """HY2 share create 必须 --content-file：先 kctl server node
    export --format share-url --reveal 生成内容（0600 临时文件，
    用后即删）再传。name= 指定单节点；不给则 server nodes 列出
    全部节点逐个建分享、聚合不假成功。content_file= 可直传
    现成文件跳过 export。"""
    p = _norm_params(params)
    kctl = CATMI_ROOT + "/hy2/kctl.sh"
    share_tail = ["share", "create", "--content-file", "<content-file>",
                  "--json"]
    for key, flag in (("ttl", "--ttl"), ("max_uses", "--max-uses")):
        if p.get(key):
            share_tail += [flag, p[key]]
    name = p.get("name", "")
    if name and not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,23}", name):
        return {"ok": False, "reason": f"节点名非法: {name}（a-z0-9_-，1-24 位）"}
    if dry_run:
        steps = []
        if not p.get("content_file"):
            steps.append(["bash", kctl, "server", "node", "export",
                          "--name", name or "<全部节点逐个>",
                          "--format", "share-url", "--reveal", "--json"])
        steps.append(["bash", kctl] + share_tail)
        return {"ok": True, "dry_run": True, "argv": steps[-1],
                "steps": steps,
                "note": "先 export 生成内容文件再 share create "
                        "--content-file（0600 临时文件，用后即删）"}
    if p.get("content_file"):
        argv = ["bash", kctl, "share", "create", "--content-file",
                p["content_file"], "--json"] + share_tail[5:]
        return run_argv(argv)
    names = [name] if name else None
    if names is None:
        listed = _run_argv_raw(["bash", kctl, "server", "nodes", "--json"])
        doc = listed.get("data") or {}
        rows = (doc.get("data") or {}).get("nodes") \
            if isinstance(doc, dict) else None
        if rows is None and isinstance(doc, dict):
            rows = doc.get("nodes")
        names = [r["name"] for r in (rows or [])
                 if isinstance(r, dict) and r.get("name")]
        if not listed.get("ok") or not names:
            return {"ok": False, "argv": listed.get("argv"),
                    "reason": "HY2 无可分享节点（server nodes 为空或失败），"
                              "先建节点或用 name= 指定"}
    results = {}
    for node in names:
        export_argv = ["bash", kctl, "server", "node", "export",
                       "--name", node, "--format", "share-url",
                       "--reveal", "--json"]
        exported = _run_argv_raw(export_argv)
        content = _hy2_export_content(exported.get("data")) \
            if exported.get("ok") else ""
        if not content:
            results[node] = {
                "ok": False, "name": node,
                "export": {"ok": bool(exported.get("ok")),
                           "exit_code": exported.get("exit_code"),
                           "argv": exported.get("argv")},
                "reason": "HY2 export 未给出 share_url/配置，未建分享"}
            continue
        path = _temp_secret_file(content.rstrip("\n") + "\n")
        try:
            argv = ["bash", kctl, "share", "create", "--content-file",
                    path, "--json"] + share_tail[5:]
            shared = run_argv(argv)
        finally:
            os.unlink(path)
        results[node] = {"ok": bool(shared.get("ok")), "name": node,
                         "export": {"ok": True, "argv": _redact_argv(export_argv)},
                         "share": shared}
    ok = all(r["ok"] for r in results.values())
    last = results[names[-1]]
    return {"ok": ok, "argv": (last.get("share") or {}).get("argv")
            or ["bash", kctl] + share_tail,
            "results": results,
            **({} if ok else {"reason": "HY2 部分节点分享失败，见 results"})}


def run_action(project, action, params=None, dry_run=False):
    if project not in PROJECTS:
        return {"ok": False, "reason": f"未知项目 {project}"}
    params = params or {}
    if action == "install":
        return install(project, params.get("role", "server"), dry_run)
    if action not in PROJECTS[project]["actions"]:
        return {"ok": False, "reason": f"{project} 不支持动作 {action}"}
    if not dry_run and not installed(project) and not (
            project == "proxy-panel" and action in (
                "use", "off", "env", "switch_status", "switch_doctor",
                "speedtest")):
        return {"ok": False, "installed": False,
                "reason": f"未安装 {PROJECTS[project]['name']}，"
                          "请先点该卡片的「安装/更新」"}
    if project == "proxy-panel" and action in (
            "use", "off", "env", "switch_status", "switch_doctor",
            "speedtest"):
        return _proxy_switch_action(action, params, dry_run)
    if project == "xray" and action == "all_protocols":
        return _xray_all_protocols(params, dry_run)
    if project == "hysteria2" and action in ("recommended", "all_protocols"):
        return _hy2_node_create(params, action, dry_run)
    if project == "xray" and action == "import":
        return _xray_import(params, dry_run)
    if project == "hysteria2" and action == "share_create":
        return _hy2_share_create(params, dry_run)
    try:
        argv = _fill(_action_argv(project, action), params)
    except ValueError as e:
        return {"ok": False, "reason": str(e)}
    if project in ("sing-box", "mihomo") and action in (
            "recommended", "all_protocols"):
        # four all 公共参数透传：cdn-domain/domain/cert 等按各内核
        # batch 真实 flag 翻译后追加（无参数时 argv 不变）。
        argv += _batch_params(project, params)
    if action == "share_create":
        # ttl(秒)/max_uses 透传各内核真实 flag，不再是死字段：
        # xray/sb 收 --ttl-hours，mihomo 收 --ttl(秒)，HY2 已在
        # _hy2_share_create 处理。SB create-all 无节点选择，填了
        # nodes 如实拒绝，不静默全量分享。
        sp = _norm_params(params)
        if sp.get("nodes") and project == "sing-box":
            return {"ok": False, "reason": "sing-box share create-all "
                    "不支持只分享指定节点（全量）；请清空 nodes 或换内核"}
        ttl = sp.get("ttl"); uses = sp.get("max_uses")
        try:
            ttl_i = int(ttl) if ttl not in (None, "") else None
            uses_i = int(uses) if uses not in (None, "") else None
        except (TypeError, ValueError):
            return {"ok": False, "reason": "ttl/max_uses 必须是整数"}
        if (ttl_i is not None and ttl_i <= 0) or \
                (uses_i is not None and uses_i <= 0):
            return {"ok": False, "reason": "ttl/max_uses 必须为正数"}
        if ttl_i is not None:
            if project in ("xray", "sing-box"):
                argv += ["--ttl-hours", str(ttl_i / 3600)]
            elif project == "mihomo":
                argv += ["--ttl", str(ttl_i)]
        if uses_i is not None and project in ("xray", "sing-box", "mihomo"):
            argv += ["--max-uses", str(uses_i)]
        if sp.get("nodes"):
            sel = sp["nodes"]
            if project == "xray":
                argv += ["--nodes", sel]
            elif project == "mihomo":
                argv += ["--tag", sel]
    if project == "mihomo" and action == "import" and \
            _norm_params(params).get("name"):
        argv += ["--name", _norm_params(params)["name"]]
    if dry_run:
        return {"ok": True, "dry_run": True, "argv": _redact_argv(argv)}
    return run_argv(argv)


def install(project, role="server", dry_run=False):
    """Run the owning repo's own one-click installer, non-interactively."""
    p = PROJECTS[project]
    if not p.get("repo"):
        return {"ok": False, "installed": installed(project),
                "dry_run": bool(dry_run),
                "reason": f"{p['name']} 无独立仓库，PCC 不代装；"
                          "请用该工具自己的方式安装后在此管理"}
    url = f"https://raw.githubusercontent.com/{p['repo']}/main/install.sh"
    args = [a.replace("{role}", role) for a in p["install_args"]]
    if dry_run:
        result = {"ok": True, "dry_run": True,
                  "argv": ["bash", "<install.sh>", *args], "source": url}
        if project == "hysteria2":
            result["note"] = ("HY2 install.sh 无非交互 flag：不传 role 且 "
                              "stdin 非 tty 时装完退出 0，传 role 反进菜单；"
                              "PCC 以无 role + stdin=DEVNULL 调用")
        return result
    with tempfile.TemporaryDirectory() as td:
        path = os.path.join(td, "install.sh")
        # 先尊重代理、失败直连重试：失效的 http_proxy 不能让面板装不上。
        last_err = None
        for opener in (None, urllib.request.build_opener(
                urllib.request.ProxyHandler({}))):
            try:
                if opener is None:
                    urllib.request.urlretrieve(url, path)
                else:
                    with opener.open(url, timeout=60) as resp, \
                            open(path, "wb") as fh:
                        fh.write(resp.read())
                last_err = None
                break
            except Exception as e:  # noqa: BLE001
                last_err = e
        if last_err is not None:
            return {"ok": False,
                    "reason": f"下载 {p['repo']} install.sh 失败: {last_err}"}
        # 启动前校验：下载到的必须是脚本，不是错误页/截断文件。
        try:
            head = open(path, encoding="utf-8", errors="strict").read(4096)
        except (OSError, UnicodeDecodeError):
            head = ""
        if not head.startswith("#!") or "install" not in head.lower():
            return {"ok": False, "reason": f"{p['repo']} install.sh 内容校验失败，拒绝执行"}
        return run_argv(["bash", path, *args], timeout=900)


def four_in_one(kind, role="server", url="", dry_run=False, params=None):
    """四合一安装/分享/导入/一键全协议：逐个调四内核自己的接口，
    汇总不假成功。kind=all 即每内核 all_protocols（xray exposure
    public,cdn 等价档位、SB/mihomo batch --all --yes、HY2 单协议
    推荐建节点）；params 为 k=v 公共参数透传（如 xray 的
    domain/cert_file/key_file/reality_target/server_names、
    HY2 的 name/port/domain、mihomo 的 cdn_domain、SB 的
    server/cert），各内核只取自己认识的。"""
    if kind not in ("install", "share", "import", "all"):
        return {"ok": False, "reason": f"未知四合一类型 {kind}"}
    results = {}
    for k in KERNELS:
        if kind == "install":
            results[k] = install(k, role, dry_run)
        elif kind == "share":
            results[k] = run_action(k, "share_create", params or {},
                                    dry_run=dry_run)
        elif kind == "all":
            results[k] = run_action(k, "all_protocols", params or {},
                                    dry_run=dry_run)
        elif "import" not in PROJECTS[k]["actions"]:
            results[k] = {"ok": False, "reason": "该内核无机器导入接口，如实标注"}
        elif not str(url).strip():
            results[k] = {"ok": False, "reason": "缺少导入链接 url（不能为空）"}
        else:
            results[k] = run_action(k, "import",
                                    {**(params or {}), "url": url},
                                    dry_run=dry_run)
    ok = all(r.get("ok") for r in results.values())
    return {"ok": ok, "kind": kind, "role": role, "results": results}


ARGO_KERNELS = ("xray", "sing-box", "mihomo")
# ENC 判定：VLESS Encryption(ML-KEM) 与传输无关，WS/XHTTP 档可开且
# 分享产物携带 encryption 参数；但与 Xray fallbacks 互斥（回落档
# 必须关 ENC），且经 Cloudflare 隧道时外层已有 CF TLS+ECH，ENC 是
# 内层再加密（防 CF 侧可见明文 VLESS 头），推荐开、非必需。
ARGO_ENC_NOTE = ("ENC(VLESS Encryption/ML-KEM)可用于 ARGO 的 WS/XHTTP 节点，"
                 "分享自动携带；与 fallbacks 回落互斥，回落档不开 ENC；"
                 "隧道外层已有 CF TLS+ECH，ENC 为内层加密推荐开；三内核：xray/mihomo 支持 ML-KEM ENC，sing-box 只认 encryption=none 不开 ENC")


def argo_flow(kind="deploy", params=None, dry_run=False):
    """ARGO 全链路编排（只调各仓接口）：
    deploy: 起隧道(quick临时/named固定,origin=节点回环端口) -> attach
      改节点端点到隧道域名 -> 内核 share_create 生成客户端分享链接。
      landing=1 时另把 X 回落 landing 网页挂隧道根路径作前面挡页
      （独立于 Nginx，cloudflared ingress 路径分流）。
    sync: 域名变更同步——argo tunnel sync 回写已 attach 节点，再逐
      内核 share_create 刷新分享内容，客户端订阅链接不变、内容更新。
    keepalive: health 检查，隧道不健康则 restart（临时域名保活，
      域名变化后自动走 sync 链）。
    share: 只对已 attach 内核重新生成分享。
    params: kernel=xray|sing-box|mihomo,node,origin_port,mode=quick|named,
      hostname(named),landing_port,share=0/1,enc=说明透传。
    HY2/UDP 与 Reality 直连明确拒绝进隧道。"""
    p = _norm_params(params)
    kernel = p.get("kernel", "xray")
    if kind not in ("deploy", "sync", "keepalive", "share", "tunnels"):
        return {"ok": False, "reason": f"未知 argo 流程 {kind}"}
    if kernel not in ARGO_KERNELS:
        return {"ok": False, "enc_note": ARGO_ENC_NOTE,
                "reason": f"{kernel} 不能进 ARGO 隧道（UDP/Reality 直连），"
                          "只支持 xray/sing-box/mihomo 的 WS/XHTTP 节点"}
    argo = _resolve_path(CATMI_ROOT + "/argo/kctl.sh")
    steps = []
    name = p.get("name", "")
    if kind == "tunnels":
        steps = [["bash", argo, "tunnels", "list", "--json"],
                 ["bash", argo, "links", "list", "--json"]]
    elif kind == "keepalive":
        steps = [["bash", argo, "health", "--json"],
                 ["bash", argo, "tunnel", "sync", "--json"]]
    elif kind == "sync":
        steps = [["bash", argo, "tunnel", "sync"] + (["--name", name] if name else []) + ["--json"]]
    elif kind == "deploy":
        mode = p.get("mode", "quick")
        start = ["bash", argo, "tunnel", "start", "--tunnel", mode] + (["--name", name] if name else [])
        if p.get("origin_port"):
            start += ["--origin-port", p["origin_port"],
                      "--origin-proto", p.get("origin_proto", "http")]
        if mode == "named" and p.get("hostname"):
            start += ["--domain", p["hostname"]]
        start.append("--json")
        steps.append(start)
        if p.get("landing_port") and not p.get("hostname"):
            return {"ok": False, "reason": "landing挡页需named隧道+hostname做ingress分流；quick临时域名无ingress，请用named或去掉landing_port"}
        if p.get("landing_port") and not p.get("node_path"):
            return {"ok": False, "reason": "landing挡页需node_path=节点WS路径做path分流（/→landing，node_path→节点），否则同hostname路由互相覆盖"}
        if p.get("landing_port"):
            # 前面挡页：X landing 网页挂根路径，与 Nginx 无关；
            # 节点 WS 路径由 attach/origin 承载。
            steps.append(["bash", argo, "tunnel", "attach",
                          "--kind", "local-service",
                          "--service",
                          f"http://127.0.0.1:{p['landing_port']}",
                          "--host", p["hostname"],
                          "--path", "/"]
                         + (["--name", name] if name else [])
                         + ["--json"])
        nodes = [n.strip() for n in
                 (p.get("nodes") or p.get("node", "")).split(",")
                 if n.strip()]
        if not nodes:
            return {"ok": False, "reason": "deploy 需要 node=节点名 或 nodes=a,b,c（一隧道多节点同域名）"}
        for nd in nodes:  # 一隧道多节点：同域名逐个 attach
            steps.append(["bash", argo, "tunnel", "attach", "--node",
                          nd, "--project", kernel]
                         + (["--path", p["node_path"]] if p.get("node_path") else [])
                         + (["--name", name] if name else [])
                         + ["--json"])
        if mode == "named":
            # ingress 路由在 attach 时改写，cloudflared 需重启才加载新分流
            steps.append(["bash", argo, "tunnel", "restart"]
                         + (["--name", name] if name else []) + ["--json"])
    if kind in ("deploy", "sync", "share") and p.get("share", "1") != "0":
        share_step = ("share_create", kernel)
        steps.append(share_step)
    if dry_run:
        out = []
        for st in steps:
            if isinstance(st, tuple):
                out.append(run_action(st[1], st[0], p, dry_run=True))
            else:
                out.append({"argv": _redact_argv(st)})
        return {"ok": True, "dry_run": True, "kind": kind,
                "kernel": kernel, "steps": out,
                "enc_note": ARGO_ENC_NOTE,
                "share_note": "分享链接经 Share-Service 域名分发，"
                              "客户端导入订阅后域名变更靠 sync 刷新内容"}
    results = []
    for st in steps:
        if isinstance(st, tuple):
            r = run_action(st[1], st[0], p)
        else:
            r = run_argv(st, timeout=300)
            # keepalive: health 不健康才 restart，不无故重启换域名
            if kind == "keepalive" and st[2] == "health" and not r.get("ok"):
                results.append(r)
                r = run_argv(["bash", argo, "tunnel", "restart",
                              "--json"], timeout=300)
        results.append(r)
        if not r.get("ok"):
            return {"ok": False, "kind": kind, "kernel": kernel,
                    "steps": results, "enc_note": ARGO_ENC_NOTE,
                    "reason": "某步失败已停，后续未执行（不假成功）"}
    return {"ok": True, "kind": kind, "kernel": kernel,
            "steps": results, "enc_note": ARGO_ENC_NOTE}


def _proxy_switch_action(action, params, dry_run=False):
    """Switching is PCC's own module, not the external tool: only it can
    cover uppercase vars/systemd/apt/git so a switch fully takes."""
    from . import proxy_switch
    try:
        if action == "use":
            url = proxy_switch.normalize(params.get("node", ""))
            if dry_run:
                return {"ok": True, "dry_run": True, "proxy": url,
                        "argv": ["pcc", "proxy", "use", url]}
            force = str(params.get("force", "")).lower() in (
                "1", "true", "yes")
            return proxy_switch.switch(url, force=force)
        if action == "speedtest":
            if dry_run:
                return {"ok": True, "dry_run": True,
                        "proxy": proxy_switch.normalize(
                            params.get("node", ""))}
            return proxy_switch.speedtest(params.get("node", ""))
        if action == "off":
            return {"ok": True, "dry_run": True} if dry_run \
                else proxy_switch.off()
        if action == "env":
            node = params.get("node", "off")
            url = None if node == "off" else proxy_switch.normalize(node)
            return {"ok": True, "snippet": proxy_switch.shell_snippet(url)}
        if action == "switch_status":
            return proxy_switch.status()
        return proxy_switch.doctor()
    except ValueError as e:
        return {"ok": False, "reason": str(e)}
