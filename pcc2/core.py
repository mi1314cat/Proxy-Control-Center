"""PCC v2 core: only management. Every capability calls the owning repo's
own non-interactive interface; PCC never edits kernel configs, never drives
menus over a PTY, and ships no vendored copies of other projects."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import urllib.request

VERSION = "2.3.0"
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
            "status": ["bash", "/opt/hy2-panel/kctl.sh", "status", "--json"],
            "capabilities": ["bash", "/opt/hy2-panel/kctl.sh", "capabilities", "--json"],
            "recommended": ["bash", "/opt/hy2-panel/kctl.sh", "server", "doctor", "--json"],
            "share_create": ["bash", "/opt/hy2-panel/kctl.sh", "share", "create", "--json"],
            "share_list": ["bash", "/opt/hy2-panel/kctl.sh", "share", "list", "--json"],
        },
        "notes": "单协议；UDP 不能进 Argo 隧道，set-endpoint 明确不支持",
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

WRITE_ACTIONS = {"recommended", "share_create", "import", "set_endpoint",
                 "attach", "ssh_unlock", "install", "scan", "use", "off"}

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
LEGACY_PATHS = {CATMI_ROOT + "/argo/kctl.sh": "/opt/argo/kctl.sh"}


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


def _redact_argv(argv):
    # Import/share URLs carry tokens in the path; never echo them back.
    return [re.sub(r"https?://\S+", "***", a) for a in argv]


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
    try:
        argv = _fill(PROJECTS[project]["actions"][action], params)
    except ValueError as e:
        return {"ok": False, "reason": str(e)}
    if dry_run:
        return {"ok": True, "dry_run": True, "argv": argv}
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


def four_in_one(kind, role="server", url="", dry_run=False):
    """四合一安装/分享/导入：逐个调四内核自己的接口，汇总不假成功。"""
    results = {}
    for k in KERNELS:
        if kind == "install":
            results[k] = install(k, role, dry_run)
        elif kind == "share":
            results[k] = run_action(k, "share_create", dry_run=dry_run)
        elif kind == "import":
            if "import" not in PROJECTS[k]["actions"]:
                results[k] = {"ok": False, "reason": "该内核无机器导入接口，如实标注"}
            elif not str(url).strip():
                results[k] = {"ok": False, "reason": "缺少导入链接 url（不能为空）"}
            else:
                results[k] = run_action(k, "import", {"url": url}, dry_run=dry_run)
        else:
            return {"ok": False, "reason": f"未知四合一类型 {kind}"}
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
