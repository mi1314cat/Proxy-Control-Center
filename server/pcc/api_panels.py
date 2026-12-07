"""原生 Web 面板探测。

每个内核自带的管理 UI（Clash 系 dashboards / xray browser-dialer 面板）本来就存在，
PCC 不接管它们，只负责**发现地址并给出直达入口**，避免用户再去翻配置文件。

探测顺序：配置文件 → systemd 单元环境 → 监听端口。探测不到就如实返回 supported=False。

安全（F1 / 情报报告 D7、同类 CVE-2025-56499）：
  * 本模块读到的是**内核的凭据**（mihomo/sing-box 的 ``secret``、xray 面板的
    ``PANEL_TOKEN``/``PANEL_PASSWORD``）。凭据回显必须比"已登录"更严：
    路由是 ``auth="admin"``。
  * 默认**不返回真值**：``secret``/``token``/``password`` 一律置空，只给
    ``has_secret`` / ``has_token`` / ``has_password`` 三个布尔位；只有显式
    ``?reveal=1`` 才回真值，且每次 reveal 都写一条审计（``panels.reveal``）。
  * 这样即使将来引入只读用户、"截图发群里"、前端把响应打进日志，也不会
    把内核的 external-controller secret 一起带出去。
"""
from __future__ import annotations

import json
import os
import re
import subprocess

from . import role
from .config import CONFIG
from .context import Ctx
from .util import ApiError
from .web import Request

KERNELS = ("xray", "mihomo", "sing-box")

#: 各内核客户端/服务端可能的配置位置（只读探测，不修改）
CONF_CANDIDATES = {
    "mihomo": [
        "/root/catmi/mihomo/conf/config.yaml",
        "/root/catmi/mihomo-client/conf/config.yaml",
        "/root/catmi/mihomo-client/config.yaml",
        "/etc/mihomo/config.yaml",
    ],
    "sing-box": [
        "/opt/sb-client/conf",
        "/root/catmi/sing-box/conf",
        "/etc/sing-box",
    ],
}


def _lan_ip() -> str:
    try:
        from . import readers
        ip4, _ = readers.addresses()
        return ip4
    except Exception:  # noqa: BLE001
        return ""


def _listening(port: int) -> bool:
    """检查端口是否在监听（只看本机监听表，不发请求）。"""
    for path in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            with open(path, encoding="utf-8") as fh:
                for line in fh.readlines()[1:]:
                    f = line.split()
                    if len(f) < 4:
                        continue
                    local = f[1]
                    if ":" not in local:
                        continue
                    try:
                        p = int(local.rsplit(":", 1)[1], 16)
                    except ValueError:
                        continue
                    if p == port and f[3] == "0A":     # 0A = LISTEN
                        return True
        except OSError:
            continue
    return False


def _mihomo_panel() -> dict:
    """遍历全部候选配置，选**真正在监听**的那个（可能同时存在服务端/客户端两份配置）。"""
    candidates: list[dict] = []
    for path in CONF_CANDIDATES["mihomo"]:
        if not os.path.isfile(path):
            continue
        ctrl = secret = ui = ""
        try:
            with open(path, encoding="utf-8") as fh:
                for line in fh:
                    s = line.strip()
                    if s.startswith("external-controller:"):
                        ctrl = s.split(":", 1)[1].strip().strip('"')
                    elif s.startswith("secret:"):
                        secret = s.split(":", 1)[1].strip().strip('"')
                    elif s.startswith("external-ui:"):
                        ui = s.split(":", 1)[1].strip().strip('"')
        except OSError:
            continue
        if not ctrl:
            continue
        _h, _, port_s = ctrl.rpartition(":")
        try:
            port = int(port_s)
        except ValueError:
            continue
        candidates.append({"path": path, "port": port, "secret": secret,
                           "ui": ui, "listening": _listening(port),
                           "wildcard": _h in ("0.0.0.0", "::", "")})

    if not candidates:
        return {"supported": False, "listening": False, "port": 0, "url": "",
                "secret": "", "reason": "没有找到启用 external-controller 的 mihomo 配置"}

    live = [c for c in candidates if c["listening"]]
    if not live:
        c = candidates[0]
        return {"supported": True, "listening": False, "port": c["port"], "url": "",
                "secret": "", "reason": f"外部控制端口 {c['port']} 未在监听（内核未启用 UI）"}
    # 有 UI 目录的优先；其次通配监听（可从局域网访问）的优先
    live.sort(key=lambda c: (bool(c["ui"]), c["wildcard"]), reverse=True)
    c = live[0]
    ip = _lan_ip() or "127.0.0.1"
    host = ip if c["wildcard"] else "127.0.0.1"
    base = f"http://{host}:{c['port']}"
    url = f"{base}/ui/" if c["ui"] else base
    return {"supported": True, "listening": True, "port": c["port"], "url": url,
            "secret": c["secret"], "source": c["path"], "reason": "",
            "credential_source": c["path"] + " (secret)"}


def _singbox_panel() -> dict:
    for path in CONF_CANDIDATES["sing-box"]:
        if os.path.isdir(path):
            files = sorted(f for f in os.listdir(path) if f.endswith(".json"))
            files = [os.path.join(path, f) for f in files]
        elif os.path.isfile(path):
            files = [path]
        else:
            continue
        for fp in files:
            try:
                doc = json.load(open(fp, encoding="utf-8"))
            except (OSError, ValueError):
                continue
            ca = (doc.get("experimental") or {}).get("clash_api")
            if not ca:
                continue
            listen = str(ca.get("external_controller") or "")
            secret = str(ca.get("secret") or "")
            ui = str(ca.get("external_ui") or "")
            if not listen:
                continue
            _h, _, port_s = listen.rpartition(":")
            try:
                port = int(port_s)
            except ValueError:
                continue
            if not _listening(port):
                return {"supported": True, "listening": False, "port": port,
                        "url": "", "secret": "",
                        "reason": f"clash_api 端口 {port} 未在监听"}
            ip = _lan_ip() or "127.0.0.1"
            base = f"http://{ip}:{port}"
            url = f"{base}/ui/" if ui else base
            return {"supported": True, "listening": True, "port": port,
                    "url": url, "secret": secret, "source": fp, "reason": "",
                    "credential_source": fp + " (secret)"}
    return {"supported": False, "listening": False, "port": 0, "url": "",
            "secret": "", "reason": "sing-box 配置里没有 experimental.clash_api"}


def _read_env_file(path: str) -> dict:
    out: dict[str, str] = {}
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, _, v = line.partition("=")
                out[k.strip()] = v.strip().strip('"').strip("'")
    except OSError:
        return {}
    return out


XRAY_PANEL_ENV = "/opt/xray-browser-dialer/config/panel.env"


def _xray_panel() -> dict:
    """xray 的 browser-dialer 面板。

    注意：**不能只看端口通不通**——18090 在服务端是分享服务占用的端口，
    曾经被误判成 xray 面板。必须同时满足：单元存在 + 单元 active。
    """
    port = 18090
    token = ""
    svc = "browser-dialer-panel.service"
    try:
        out = subprocess.run(["systemctl", "cat", svc], capture_output=True,
                             text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        out = None
    if not out or out.returncode != 0:
        return {"supported": False, "listening": False, "port": 0, "url": "",
                "secret": "", "reason": "本机没有 browser-dialer 面板单元（xray 未启用原生面板）"}
    m = re.search(r"PANEL_PORT[=\s\"']+(\d+)", out.stdout)
    if m:
        port = int(m.group(1))
    m = re.search(r"PANEL_TOKEN[=\s\"']+([A-Za-z0-9_-]+)", out.stdout)
    if m:
        token = m.group(1)
    # xray 面板是自研的，账号密码放在项目自己的 panel.env 里
    env = _read_env_file(XRAY_PANEL_ENV)
    if env.get("PANEL_PORT"):
        try:
            port = int(env["PANEL_PORT"])
        except ValueError:
            pass
    token = env.get("PANEL_TOKEN") or token
    user = env.get("PANEL_USER") or ""
    password = env.get("PANEL_PASSWORD") or ""
    host = env.get("PANEL_HOST") or ""
    try:
        act = subprocess.run(["systemctl", "is-active", svc], capture_output=True,
                             text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        act = "inactive"
    if act != "active":
        return {"supported": True, "listening": False, "port": port, "url": "",
                "secret": "", "reason": f"面板单元存在但未运行（{act}）"}
    if not _listening(port):
        return {"supported": True, "listening": False, "port": port, "url": "",
                "secret": "", "reason": f"面板端口 {port} 未在监听"}
    ip = _lan_ip() or "127.0.0.1"
    show_host = host if host not in ("", "0.0.0.0", "::", "127.0.0.1") else ip
    return {"supported": True, "listening": True, "port": port,
            "url": f"http://{show_host}:{port}/", "secret": token,
            "user": user, "password": password, "credential_source": XRAY_PANEL_ENV,
            "reason": ""}


def detect() -> dict:
    ip = _lan_ip()
    proj = {
        "xray": _xray_panel(),
        "mihomo": _mihomo_panel(),
        "sing-box": _singbox_panel(),
    }
    out = []
    for k in KERNELS:
        d = dict(proj.get(k) or {})
        d["kernel"] = k
        d.setdefault("supported", False)
        d.setdefault("listening", False)
        d.setdefault("url", "")
        d.setdefault("secret", "")
        d.setdefault("reason", "")
        d.setdefault("user", "")
        d.setdefault("password", "")
        d.setdefault("credential_source", "")
        out.append(d)
    return {"lan_ip": ip, "role": role.current(), "panels": out}


#: 面板响应里属于「拿出去就能登进去」的字段。默认脱敏，``?reveal=1`` 才回真值。
SENSITIVE_FIELDS = ("secret", "token", "password")


def redact_panel(panel: dict) -> dict:
    """凭据字段置空 + 补 ``has_*`` 布尔位（前端据此显示"已配置/未配置"）。"""
    out = dict(panel)
    for field in SENSITIVE_FIELDS:
        value = out.get(field)
        out[f"has_{field}"] = bool(str(value or "").strip())
        out[field] = ""
    return out


def _has_credential(panel: dict) -> bool:
    return any(str(panel.get(f) or "").strip() for f in SENSITIVE_FIELDS)


def register(router, ctx: Ctx) -> None:

    @router.get("/api/panels", auth="admin")
    def panels(req: Request):
        """本机各内核原生 Web 面板的地址（仅本机，不发外部请求）。

        默认**脱敏**：``secret``/``token``/``password`` 只回 ``has_*=True``。
        需要真值（例如前端要把 secret 填进 dashboard）必须显式 ``?reveal=1``，
        并且每次 reveal 都会落一条审计 —— 凭据回显属于"可追责"的操作。
        """
        host_id = (req.q("host_id") or "local").strip()
        host = ctx.host_or_404(host_id)
        if (host["transport"] or "local") != "local":
            raise ApiError(409, "remote_host_unsupported",
                           "原生面板地址只对 PCC 所在主机探测（远程主机不支持）")
        data = detect()
        data["host_id"] = host_id
        reveal = req.q_bool("reveal")
        data["reveal"] = bool(reveal)
        if not reveal:
            data["panels"] = [redact_panel(p) for p in data["panels"]]
            return data
        ctx.db.audit(req.ctx["user"]["username"], "panels.reveal", target=host_id,
                     ip=req.client_ip,
                     detail={"kernels": [p.get("kernel") for p in data["panels"]
                                         if _has_credential(p)]})
        return data
