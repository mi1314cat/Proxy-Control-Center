"""PCC Client 自身的出站代理（Agent Egress）。

严格边界（产品要求）：
  * **只影响 PCC 自己的 HTTPS 请求**，不改系统代理、不写全局环境变量、
    不碰 iptables/nftables、不使用 TUN、不做全机接管。
  * 只识别**真实的代理入站**：Clash API / sing-box API / Xray gRPC 都不是出口。
  * 切换后必须真实验证（TCP + 一次 HTTP CONNECT / SOCKS5 握手），
    验证失败**不回退直连**，而是让调用方明确失败。
  * 提供 SSH 侧 `proxyctl egress off` 兜底恢复。
  * **系统级**（整机）切换另有三道护栏，实现在 `pcc.system_egress`：先真连验证 →
    写文件 → 自检 → 失败自动回滚；只允许写 environment.d / profile.d，
    绝不碰 sshd / hosts / 路由 / DNS / 防火墙。见本文件 §"整机出口"。

实现为进程内 `urllib.request.build_opener(ProxyHandler(...))`，
因此不会污染任何子进程环境。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import socket
import ssl
import subprocess
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field

from . import readers
from . import system_egress as sys_egress
from .config import CONFIG

SETTINGS_KEY = "client.egress"
CHOICES = ("direct", "xray", "mihomo", "sing-box", "hysteria2")

#: 这些 role 的监听**不是**代理入站
_NON_EGRESS_ROLES = ("controller", "api", "grpc", "dns", "clash", "external-controller")


@dataclass
class Candidate:
    kernel: str
    host: str
    port: int
    scheme: str            # http | socks5
    source: str = ""
    note: str = ""

    def to_dict(self) -> dict:
        return {"kernel": self.kernel, "host": self.host, "port": self.port,
                "scheme": self.scheme, "source": self.source, "note": self.note,
                "url": f"{self.scheme}://{self.host}:{self.port}"}


@dataclass
class EgressState:
    choice: str = "direct"
    scope: str = "pcc"          # pcc = 只影响 PCC；system = 整机环境变量
    candidate: dict | None = None
    verified_at: float | None = None
    verified_ok: bool = False
    detail: str = ""
    #: 最近一次"应用动作"的结果（含 rolled_back / stage / snapshot 时间戳），
    #: 页面上的"回滚记录"就是它 + history 里 action=rollback 的条目。
    last_apply: dict | None = None
    history: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"choice": self.choice, "scope": self.scope, "candidate": self.candidate,
                "verified_at": self.verified_at, "verified_ok": self.verified_ok,
                "detail": self.detail, "last_apply": self.last_apply,
                "history": self.history[-12:]}


# --------------------------------------------------------------------------- 整机出口
# 说明：这里做的是「系统代理环境变量」，不是透明代理。
#  - 覆盖：systemd 新启动的服务（manager environment）、登录 shell（profile.d）、
#          PAM 会话（environment.d）
#  - 不覆盖：不读环境变量的程序、已有进程（需重启才生效）
#  - 不碰：iptables / TUN / 路由表 / sshd / /etc/hosts / DNS 解析器
#
# 真正的护栏实现搬到了 `pcc.system_egress`（真连验证 + 应用后自检 + 快照回滚 +
# 写入白名单）。这里保留旧名字，调用方（api_client / main.py / proxyctl）无需改签名。
SCOPES = ("pcc", "system")

#: 旧引用兼容（真实值随 PCC_ETC_DIR 动态解析，见 sys_egress.paths()）
ENV_DIR = "/etc/environment.d"
ENV_FILE = "/etc/environment.d/90-pcc-proxy.conf"
PROFILE_FILE = "/etc/profile.d/90-pcc-proxy.sh"


def _paths() -> dict:
    return sys_egress.paths()


def system_status() -> dict:
    """整机代理当前状态（以磁盘文件为准，不靠内存猜测）。"""
    return sys_egress.status()


def apply_system(proxy_url: str, **kw) -> dict:
    """把代理写进整机环境：**先真连验证 → 写文件 → 自检 → 失败自动回滚**。"""
    return sys_egress.apply(proxy_url, **kw)


def clear_system(**kw) -> dict:
    """移除整机代理（幂等；文件被写坏也删得掉）。"""
    return sys_egress.clear(**kw)


def restore_direct(*, online: bool = False, rescue_git: bool = False, **kw) -> dict:
    """救命通道：一键恢复直连（不依赖 Web、不依赖数据库）。

    ``rescue_git=True`` 时顺带检查 git 里配的代理：已失效就清掉（它不走环境变量，
    不处理的话 clone github 还是挂）。
    """
    return sys_egress.clear(verify_direct=online, rescue_git=rescue_git, **kw)


def doctor(*, online: bool = False) -> dict:
    return sys_egress.doctor(online=online)


# --------------------------------------------------------------------------- 配置目录
_DIRS = {
    "mihomo": ["/root/catmi/mihomo-client", "/root/catmi/mihomo", "/opt/mihomo"],
    "xray": ["/root/catmi/xray", "/opt/xray"],
    "sing-box": ["/opt/sb-client", "/root/catmi/sing-box", "/etc/sing-box"],
    "hysteria2": ["/root/catmi/hy2_client", "/etc/hysteria"],
}


def first_existing(paths: list[str]) -> str:
    """公开版：返回第一个存在（目录或文件）的路径。"""
    return _first_existing(paths)


def _first_existing(paths: list[str]) -> str:
    """返回第一个存在（目录或文件）的路径。"""
    for p in paths:
        if p and (os.path.isdir(p) or os.path.isfile(p)):
            return p
    return ""


def kernel_dir(kernel: str) -> str:
    """公开版：某个内核客户端的目录（找不到返回空串）。"""
    return _first_dir(kernel)


def read_text(path: str) -> str:
    """公开版：读文本（失败返回空串）。"""
    return _read(path)


def json_files(path: str) -> list[str]:
    """公开版：目录/文件统一成 json 文件列表。"""
    return _json_files(path)


def unit_config_path(units: list[str], flags: tuple[str, ...]) -> str:
    """公开版：从 systemd 单元/进程 cmdline 推导配置路径。"""
    return _unit_config_path(units, flags)


def _first_dir(kernel: str) -> str:
    override = os.environ.get(f"PCC_KERNEL_{kernel.upper().replace('-', '_')}_DIR", "")
    if override and os.path.isdir(override):
        return override
    for p in _DIRS.get(kernel, []):
        if os.path.isdir(p):
            return p
    return ""


def _unit_config_path(units: list[str], flags: tuple[str, ...]) -> str:
    """从 systemd 单元 ExecStart 推导配置路径（可能是目录，也可能是单个文件）。

    实测两种形态：
      * xray-client.service : ``xray run -config /opt/.../runtime/xray-client.json``  -> 文件
      * sb-client.service   : ``sing-box run -D /opt/sb-client/conf -C /opt/sb-client/conf`` -> 目录
    """
    import shutil
    import subprocess
    if not shutil.which("systemctl"):
        return ""
    for unit in units:
        try:
            out = subprocess.run(["systemctl", "cat", unit], capture_output=True,
                                 text=True, timeout=5)
        except (OSError, subprocess.SubprocessError):
            continue
        if out.returncode != 0:
            continue
        for line in (out.stdout or "").splitlines():
            if not line.startswith("ExecStart="):
                continue
            toks = line[len("ExecStart="):].split()
            for i, tok in enumerate(toks):
                for flag in flags:
                    cand = ""
                    if tok == flag and i + 1 < len(toks):
                        cand = toks[i + 1]
                    elif tok.startswith(flag + "="):
                        cand = tok.split("=", 1)[1]
                    if cand and (os.path.isdir(cand) or os.path.isfile(cand)):
                        return cand
    # ExecStart 可能只是一个包装脚本 -> 再看运行进程的 cmdline
    return _config_from_process(units, flags)


def _config_from_process(units: list[str], flags: tuple[str, ...]) -> str:
    """从服务的**运行进程 cmdline** 取配置路径。

    有些单元的 ExecStart 只是个包装脚本（实测 xray-client.service ->
    scripts/run-xray.sh），真正的 `-config` 在进程 cmdline 里。
    """
    import shutil
    import subprocess
    if not shutil.which("systemctl"):
        return ""
    for unit in units:
        try:
            out = subprocess.run(["systemctl", "show", "-p", "MainPID", "--value", unit],
                                 capture_output=True, text=True, timeout=5)
        except (OSError, subprocess.SubprocessError):
            continue
        pid = (out.stdout or "").strip()
        if not pid.isdigit() or pid == "0":
            continue
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as fh:
                toks = fh.read().split(b"\0")
        except OSError:
            continue
        args = [t.decode("utf-8", "replace") for t in toks if t]
        for i, tok in enumerate(args):
            for flag in flags:
                cand = ""
                if tok == flag and i + 1 < len(args):
                    cand = args[i + 1]
                elif tok.startswith(flag + "="):
                    cand = tok.split("=", 1)[1]
                if cand and (os.path.isdir(cand) or os.path.isfile(cand)):
                    return cand
    return ""


def _json_files(path: str) -> list[str]:
    """把"目录或文件"统一成 json 文件列表。"""
    if not path:
        return []
    if os.path.isfile(path):
        return [path]
    if os.path.isdir(path):
        return [os.path.join(path, f) for f in sorted(os.listdir(path))
                if f.endswith(".json")]
    return []


def _read(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""


# --------------------------------------------------------------------------- 候选发现
def _from_mihomo(d: str) -> list[Candidate]:
    out = []
    text = _read(os.path.join(d, "config.yaml")) or _read(os.path.join(d, "conf", "config.yaml"))
    if not text:
        return out
    for key, scheme in (("mixed-port", "http"), ("port", "http"), ("socks-port", "socks5")):
        m = re.search(rf"^{key}\s*:\s*(\d+)", text, re.MULTILINE)
        if m:
            port = int(m.group(1))
            if port:
                out.append(Candidate("mihomo", "127.0.0.1", port, scheme,
                                     source=f"config.yaml:{key}"))
    # Clash 控制口绝不能当出口
    for key in ("external-controller", "secret"):
        if re.search(rf"^{key}\s*:", text, re.MULTILINE):
            out.append(Candidate("mihomo", "127.0.0.1", 0, "controller",
                                 source=f"config.yaml:{key}",
                                 note="控制 API，不是代理入站"))
    return [c for c in out if c.port or c.scheme == "controller"]


def _from_singbox(d: str) -> list[Candidate]:
    """sing-box 可能是单文件，也可能是 **分片配置目录**（00-mixed.json 等）。

    实测：CC 上 /opt/sb-client/conf/ 下是多个片段，mixed 入站在 00-mixed.json 里，
    只看 config.json 会漏掉。
    """
    out = []
    conf_src = (os.environ.get("PCC_SINGBOX_CONF_DIR")
                or _unit_config_path(["sb-client.service", "sing-box.service"],
                                     ("-C", "-D", "-c", "--config", "-config"))
                or os.path.join(d, "conf"))
    files: list[str] = _json_files(conf_src)
    single = os.path.join(d, "config.json")
    if os.path.isfile(single) and single not in files:
        files.append(single)
    for path in files:
        text = _read(path)
        if not text:
            continue
        try:
            doc = json.loads(text)
        except ValueError:
            continue
        for ib in doc.get("inbounds") or []:
            t = str(ib.get("type") or "")
            port = ib.get("listen_port") or ib.get("port")
            if not port:
                continue
            src = f"{os.path.basename(path)}:inbound:{t}"
            if t == "mixed":
                out.append(Candidate("sing-box", "127.0.0.1", int(port), "http", source=src))
            elif t in ("socks", "socks5"):
                out.append(Candidate("sing-box", "127.0.0.1", int(port), "socks5", source=src))
            elif t == "http":
                out.append(Candidate("sing-box", "127.0.0.1", int(port), "http", source=src))
            elif t in ("clash_api", "api", "v2ray_api"):
                out.append(Candidate("sing-box", "127.0.0.1", int(port), "controller",
                                     source=src, note="控制 API，不是代理入站"))
    return out


def _from_xray(d: str) -> list[Candidate]:
    """Xray 客户端配置常在 -confdir 指定的目录，不一定在安装目录下。"""
    out = []
    conf_src = (os.environ.get("PCC_XRAY_CONF_DIR")
                or _unit_config_path(
                    ["xray-client.service", "xrayls.service", "xray.service",
                     "xray@.service"],
                    ("-confdir", "-config", "--config", "-c"))
                or _first_existing([os.path.join(d, "conf"),
                                    "/opt/xray-browser-dialer/runtime",
                                    "/opt/xray-browser-dialer/generated",
                                    "/opt/xray-browser-dialer/config"]))
    files: list[str] = _json_files(conf_src)
    for path in files:
        text = _read(path)
        if not text:
            continue
        try:
            doc = json.loads(text)
        except ValueError:
            continue
        for ib in doc.get("inbounds") or []:
            proto = str(ib.get("protocol") or "")
            port = ib.get("port")
            if not port:
                continue
            src = f"{os.path.basename(path)}:{proto}"
            if proto in ("socks", "socks5"):
                out.append(Candidate("xray", "127.0.0.1", int(port), "socks5", source=src))
            elif proto == "http":
                out.append(Candidate("xray", "127.0.0.1", int(port), "http", source=src))
            elif proto in ("dokodemo-door", "metrics"):
                out.append(Candidate("xray", "127.0.0.1", int(port), "api",
                                     source=src, note="管理/统计端口，不是代理入站"))
    return out


def _from_hysteria2(d: str) -> list[Candidate]:
    out = []
    for name in ("current.yaml", "config.yaml"):
        text = _read(os.path.join(d, name))
        if not text:
            continue
        m = re.search(r"^socks5\s*:\s*\n\s+listen\s*:\s*[\"']?([\d.:a-fA-F\[\]]+)", text, re.MULTILINE)
        if m:
            host, _, port = m.group(1).rpartition(":")
            out.append(Candidate("hysteria2", host or "127.0.0.1", int(port), "socks5",
                                 source=f"{name}:socks5.listen"))
        m = re.search(r"^http\s*:\s*\n\s+listen\s*:\s*[\"']?([\d.:a-fA-F\[\]]+)", text, re.MULTILINE)
        if m:
            host, _, port = m.group(1).rpartition(":")
            out.append(Candidate("hysteria2", host or "127.0.0.1", int(port), "http",
                                 source=f"{name}:http.listen"))
        break
    return out


_COLLECTORS = {
    "mihomo": _from_mihomo,
    "sing-box": _from_singbox,
    "xray": _from_xray,
    "hysteria2": _from_hysteria2,
}


def discover() -> tuple[list[Candidate], list[Candidate]]:
    """返回 (可用出口候选, 被排除的控制 API)。"""
    usable: list[Candidate] = []
    excluded: list[Candidate] = []
    seen: set[tuple] = set()
    for kernel, fn in _COLLECTORS.items():
        d = _first_dir(kernel)
        if not d:
            continue
        try:
            for c in fn(d):
                key = (c.scheme, c.host, c.port)
                if key in seen:
                    continue
                seen.add(key)
                if c.scheme in _NON_EGRESS_ROLES:
                    excluded.append(c)
                elif c.port:
                    usable.append(c)
        except Exception:  # noqa: BLE001  单个内核解析失败不影响其它
            continue
    # 只保留本地可达的
    return usable, excluded


# --------------------------------------------------------------------------- 验证
def _tcp_ok(host: str, port: int, timeout: float = 2.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


#: 校验目标：用户点名要"能上 GitHub"。两个都过才算可用。
#: （proxy-panel 的教训：不要拿 api.github.com 做健康检查，出口 IP 限流会 403。）
#: 保留旧名字给外部引用，真实值在 system_egress.DEFAULT_TARGETS。
VERIFY_TARGETS = sys_egress.DEFAULT_TARGETS


def verify(c: Candidate, *, test_url: str = "", timeout: float = 8.0,
           targets=None, attempts: int = 1) -> dict:
    """真实验证：**通过该代理请求 GitHub**，不是 TCP 通就算。

    返回 ``stage``（dns / tcp / proxy / tls / http）说明卡在哪一步；
    ``results[]`` 是逐目标明细，前端"真连测试"表格直接画这一份。
    """
    tgt = (test_url,) if test_url else tuple(targets or VERIFY_TARGETS)
    return sys_egress.probe_targets(c.host, c.port, c.scheme or "http",
                                    targets=tgt, timeout=timeout,
                                    attempts=attempts)


# --------------------------------------------------------------------------- 状态
def load_state(db) -> EgressState:
    row = db.q1("SELECT value FROM settings WHERE key=?", (SETTINGS_KEY,))
    st = EgressState()
    if row and row["value"]:
        try:
            d = json.loads(row["value"])
            st.choice = d.get("choice", "direct")
            st.scope = d.get("scope", "pcc") or "pcc"
            st.candidate = d.get("candidate")
            st.verified_at = d.get("verified_at")
            st.verified_ok = bool(d.get("verified_ok"))
            st.detail = d.get("detail", "")
            st.last_apply = d.get("last_apply")
            st.history = d.get("history") or []
        except ValueError:
            pass
    return st


def save_state(db, st: EgressState) -> None:
    payload = json.dumps({
        "choice": st.choice, "scope": st.scope, "candidate": st.candidate,
        "verified_at": st.verified_at, "verified_ok": st.verified_ok,
        "detail": st.detail, "last_apply": st.last_apply,
        "history": st.history[-12:],
    }, ensure_ascii=False)
    if db.q1("SELECT 1 FROM settings WHERE key=?", (SETTINGS_KEY,)):
        db.execute("UPDATE settings SET value=? WHERE key=?", (payload, SETTINGS_KEY))
    else:
        db.insert("settings", {"key": SETTINGS_KEY, "value": payload})


def _trim(st: EgressState, keep: int = 20) -> None:
    st.history = (st.history or [])[-keep:]


def _stopped_system_files() -> int:
    """有多少个"我们的"系统代理文件还在（用于"切回仅 PCC"时判断是否真的清过）。"""
    return sum(1 for p in (_paths()["env_file"], _paths()["profile_file"])
               if os.path.isfile(p))


def set_choice(db, choice: str, candidate: Candidate | None = None,
               scope: str | None = None, *, consent: bool = False,
               root: str | None = None, clients: dict | None = None) -> EgressState:
    """切换出口。**任何一步验证不过就不切换**（并说明卡在哪一步）。

    三步顺序（安全红线）：
      1. 解析候选 → **先真连验证**（通过它请求 github.com + raw.githubusercontent.com）；
         失败 → 抛 :class:`pcc.system_egress.EgressRefused`，状态原样不动。
      2. 仅 PCC 作用域：清掉可能残留的整机代理文件（防"上次写了一半"的漂移）。
      3. 整机作用域：要求 ``consent=True``（页面上的安全开关），然后带护栏写入：
         写入后自检失败 → 自动回滚，``last_apply.rolled_back = True``。
    """
    choice = (choice or "").strip().lower()
    if choice not in CHOICES:
        raise ValueError(f"未知出口: {choice}（可选 {', '.join(CHOICES)}）")
    st = load_state(db)
    if scope is not None:
        want = (scope or "pcc").strip().lower()
        if want not in SCOPES:
            raise ValueError(f"未知作用域: {scope}（可选 {', '.join(SCOPES)}）")
        want_scope = want
    else:
        want_scope = st.scope or "pcc"

    # ---- 直连：一键恢复（清系统文件，作用域归位）----
    if choice == "direct":
        info = sys_egress.clear(root=root, clients=clients)
        st.history.append({"ts": time.time(), "action": "direct",
                           "removed": info.get("removed") or [],
                           "errors": info.get("errors") or []})
        _trim(st)
        st.choice = "direct"
        st.candidate = None
        st.scope = "pcc"
        st.verified_ok = True
        st.verified_at = time.time()
        removed = info.get("removed") or []
        st.detail = "直连" + (f"（已删除 {len(removed)} 个系统代理文件）" if removed else "")
        st.last_apply = {"ts": time.time(), "action": "direct", "applied": True,
                         "rolled_back": False, "detail": st.detail}
        save_state(db, st)
        return st

    # ---- 整机作用域必须先拿到显式确认（确认之前不动任何状态）----
    if want_scope == "system" and not consent:
        raise ValueError("整机出网需要显式确认（consent=true）：它会写入系统代理文件，"
                         "影响本机之后新启动的、读取环境变量的所有程序")

    # ---- 解析候选 ----
    if candidate is None:
        usable, _ = discover()
        cands = [c for c in usable if c.kernel == choice]
        if not cands:
            st.verified_ok = False
            st.detail = f"{choice} 没有发现可用的 HTTP 入站"
            st.history.append({"ts": time.time(), "action": "refused", "to": choice,
                               "stage": "discover", "detail": st.detail})
            _trim(st)
            save_state(db, st)
            raise ValueError(st.detail)
        candidate = cands[0]

    # ---- 护栏 1：先真连验证（PCC 自身出口与整机出口共用同一套标准）----
    res = verify(candidate)
    if not res.get("ok"):
        st.history.append({"ts": time.time(), "action": "refused", "to": choice,
                           "stage": res.get("stage"),
                           "detail": res.get("detail")})
        _trim(st)
        save_state(db, st)
        raise sys_egress.EgressRefused(
            res.get("stage") or "http",
            f"{choice}（{candidate.host}:{candidate.port}）未通过真连验证：{res.get('detail')}",
            probe=res,
            extra={"applied": False, "rolled_back": False})

    st.history.append({"ts": time.time(), "action": "select", "from": st.choice,
                       "to": choice, "verified": True,
                       "latency_ms": res.get("latency_ms")})
    _trim(st)
    st.choice = choice
    st.candidate = candidate.to_dict()
    st.verified_ok = True
    st.verified_at = time.time()
    st.detail = res.get("detail") or ""

    if want_scope == "system":
        scheme = (candidate.scheme or "http").lower()
        if scheme != "http":
            # SOCKS5 不能当 http_proxy；宁可拒绝，也不要写出一份"看似开了其实全挂"的配置
            save_state(db, st)
            raise sys_egress.EgressRefused(
                "scheme",
                f"{choice} 的 {candidate.host}:{candidate.port} 是 {scheme.upper()} 入站，"
                "整机代理（http_proxy/https_proxy）只接受 HTTP/mixed 端口；"
                "SOCKS5 端口是给局域网设备用的，不写进系统环境",
                extra={"applied": False, "rolled_back": False})
        out = sys_egress.apply(f"http://{candidate.host}:{candidate.port}",
                               root=root, clients=clients, precheck=res)
        st.last_apply = {
            "ts": time.time(), "action": "system-on",
            "url": out.get("proxy") or f"http://{candidate.host}:{candidate.port}",
            "applied": bool(out.get("applied")),
            "rolled_back": bool(out.get("rolled_back")),
            "stage": out.get("stage"), "detail": out.get("detail"),
            "self_test": (out.get("self_test") or {}).get("detail"),
            "env_file": out.get("env_file"), "profile_file": out.get("profile_file"),
        }
        if out.get("applied"):
            st.scope = "system"
            st.detail = (f"{st.detail}；整机代理已写入并通过自检"
                         f"（{out.get('env_file')}）")
        else:
            st.scope = "pcc"
            st.detail = out.get("detail") or "整机代理写入后自检失败，已回滚"
            st.history.append({"ts": time.time(), "action": "rollback",
                               "stage": out.get("stage"),
                               "detail": st.detail})
            _trim(st)
    else:
        info = sys_egress.clear(root=root, clients=clients)
        removed = info.get("removed") or []
        st.scope = "pcc"
        st.detail = f"{st.detail}（仅 PCC 自身"
        if removed:
            st.detail += f"；顺带清掉了 {len(removed)} 个残留系统代理文件"
        st.detail += "）"
        st.last_apply = {"ts": time.time(), "action": "system-off",
                         "applied": True, "rolled_back": False,
                         "detail": "已确保系统代理关闭（仅 PCC 自身）"}
    save_state(db, st)
    return st


def _direct_opener():
    return urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=ssl.create_default_context()))


def opener_for(db):
    """按当前 Egress 设置构造 urllib opener。

    direct -> 默认 opener；代理 -> ProxyHandler。
    代理不可用时**抛错**，绝不静默直连。
    """
    st = load_state(db)
    if st.choice == "direct":
        return _direct_opener(), st
    cand = st.candidate or {}
    host, port = cand.get("host"), cand.get("port")
    if not host or not port:
        raise RuntimeError("Egress 未配置有效候选")
    proxy = f"http://{host}:{port}"
    if not _tcp_ok(host, int(port)):
        raise RuntimeError(f"Egress {st.choice} 不可用（{proxy} 无法连接）；"
                           "已按配置中止，不会回退直连")
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({"http": proxy, "https": proxy}),
        urllib.request.HTTPSHandler(context=ssl.create_default_context()))
    return opener, st


def status() -> dict:
    usable, excluded = discover()
    return {
        "choices": list(CHOICES),
        "candidates": [c.to_dict() for c in usable],
        "excluded": [c.to_dict() for c in excluded],
    }
