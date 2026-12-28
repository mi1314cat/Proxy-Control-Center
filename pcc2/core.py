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

VERSION = "2.4.0"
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
            "import": ["xcore", "--json", "client", "subscription", "add", "{url}"],
            "set_endpoint": ["xcore", "--json", "server", "node", "set-endpoint", "{node}"],
        },
    },
    "sing-box": {
        "name": "SB (sing-box)", "repo": "mi1314cat/sb-panel", "kind": "kernel",
        "install_args": ["{role}", "--noninteractive"],
        "actions": {
            "status": ["bash", CATMI_ROOT + "/sing-box/kctl.sh", "status", "--json"],
            "capabilities": ["bash", CATMI_ROOT + "/sing-box/kctl.sh", "capabilities", "--json"],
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
            "status": ["bash", CATMI_ROOT + "/mihomo/kctl.sh", "status", "--json"],
            "capabilities": ["bash", CATMI_ROOT + "/mihomo/kctl.sh", "capabilities", "--json"],
            "recommended": ["python3", CATMI_ROOT + "/mihomo/src/mihomo_cli.py", "--json", "batch", "--recommended"],
            "all_protocols": ["python3", CATMI_ROOT + "/mihomo/src/mihomo_cli.py", "--json", "batch", "--all", "--yes"],
            "share_create": ["python3", CATMI_ROOT + "/mihomo/src/mihomo_cli.py", "--json", "share", "create"],
            "share_list": ["python3", CATMI_ROOT + "/mihomo/src/mihomo_cli.py", "--json", "share", "list"],
            "import": ["python3", CATMI_ROOT + "/mihomo/src/mihomo_cli.py", "--json", "client", "import", "{url}"],
            "set_endpoint": ["python3", CATMI_ROOT + "/mihomo/src/mihomo_cli.py", "--json", "node", "set-endpoint", "{node}"],
        },
    },
    "hysteria2": {
        "name": "HY2 (Hysteria2)", "repo": "mi1314cat/hysteria2-core", "kind": "kernel",
        "install_args": ["{role}"],
        "actions": {
            "status": ["bash", CATMI_ROOT + "/hy2/kctl.sh", "status", "--json"],
            "capabilities": ["bash", CATMI_ROOT + "/hy2/kctl.sh", "capabilities", "--json"],
            # 单协议：recommended 与 all_protocols 都是真建节点（salamander
            # 随机密码/BBR/masquerade 代理+自签，建后启动），参数由
            # _hy2_node_create 动态组装；此处 argv 只是入口声明。
            "recommended": ["bash", CATMI_ROOT + "/hy2/kctl.sh", "server", "node", "create"],
            "all_protocols": ["bash", CATMI_ROOT + "/hy2/kctl.sh", "server", "node", "create"],
            "share_create": ["bash", CATMI_ROOT + "/hy2/kctl.sh", "share", "create", "--json"],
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

WRITE_ACTIONS = {"recommended", "all_protocols", "share_create", "import", "set_endpoint",
                 "attach", "ssh_unlock", "install", "scan", "use", "off"}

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


def _resolve_path(path: str) -> str:
    if os.path.exists(path):
        return path
    legacy = LEGACY_PATHS.get(path)
    return legacy if legacy and os.path.exists(legacy) else path


def installed(project: str) -> bool:
    argv = PROJECTS[project]["actions"]["status"]
    head = argv[1] if argv[0] in ("bash", "python3") else argv[0]
    return os.path.exists(_resolve_path(head)) if head.startswith("/") else bool(shutil.which(head))


def missing_files(project: str) -> list:
    """Action entry files that do not exist (partial installs): status
    may work while share/import entries are gone -- say so, don't
    present a half-installed project as fully ready."""
    out = []
    for argv in PROJECTS[project]["actions"].values():
        head = argv[1] if argv[0] in ("bash", "python3") else argv[0]
        if head.startswith("/") and not os.path.exists(_resolve_path(head)) \
                and head not in out:
            out.append(head)
    return out


def describe() -> dict:
    return {"ok": True, "version": VERSION, "projects": [
        {"id": pid, "name": p["name"], "repo": p["repo"], "kind": p["kind"],
         "installed": installed(pid), "missing_files": missing_files(pid),
         "actions": sorted(p["actions"]) + ["install"],
         "notes": p.get("notes", "")}
        for pid, p in PROJECTS.items()]}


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
                      "--secret", "--api-key"}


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


def run_argv(argv, timeout=180):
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
        proc = subprocess.run(argv, capture_output=True, text=True,
                              timeout=timeout, env=env)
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
            "argv": _redact_argv(argv),
            "data": redact(data) if data is not None else None,
            "stdout": "" if data is not None else _redact_text(out[-4000:]),
            "stderr": _redact_text((proc.stderr or "").strip()[-2000:])}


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


def run_action(project, action, params=None, dry_run=False):
    if project not in PROJECTS:
        return {"ok": False, "reason": f"未知项目 {project}"}
    params = params or {}
    if action == "install":
        return install(project, params.get("role", "server"), dry_run)
    if action not in PROJECTS[project]["actions"]:
        return {"ok": False, "reason": f"{project} 不支持动作 {action}"}
    if project == "proxy-panel" and action in (
            "use", "off", "env", "switch_status", "switch_doctor",
            "speedtest"):
        return _proxy_switch_action(action, params, dry_run)
    if project == "xray" and action == "all_protocols":
        return _xray_all_protocols(params, dry_run)
    if project == "hysteria2" and action in ("recommended", "all_protocols"):
        return _hy2_node_create(params, action, dry_run)
    try:
        argv = _fill(PROJECTS[project]["actions"][action], params)
    except ValueError as e:
        return {"ok": False, "reason": str(e)}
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
        return {"ok": True, "dry_run": True, "argv": ["bash", "<install.sh>", *args],
                "source": url}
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
    HY2 的 name/port/domain），各内核只取自己认识的。"""
    if kind not in ("install", "share", "import", "all"):
        return {"ok": False, "reason": f"未知四合一类型 {kind}"}
    results = {}
    for k in KERNELS:
        if kind == "install":
            results[k] = install(k, role, dry_run)
        elif kind == "share":
            results[k] = run_action(k, "share_create", dry_run=dry_run)
        elif kind == "all":
            results[k] = run_action(k, "all_protocols", params or {},
                                    dry_run=dry_run)
        elif "import" not in PROJECTS[k]["actions"]:
            results[k] = {"ok": False, "reason": "该内核无机器导入接口，如实标注"}
        elif not str(url).strip():
            results[k] = {"ok": False, "reason": "缺少导入链接 url（不能为空）"}
        else:
            results[k] = run_action(k, "import", {"url": url}, dry_run=dry_run)
    ok = all(r.get("ok") for r in results.values())
    return {"ok": ok, "kind": kind, "role": role, "results": results}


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
