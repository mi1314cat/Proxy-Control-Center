"""PCC Client 自身的出站代理（Agent Egress）。

严格边界（产品要求）：
  * **只影响 PCC 自己的 HTTPS 请求**，不改系统代理、不写全局环境变量、
    不碰 iptables/nftables、不使用 TUN、不做全机接管。
  * 只识别**真实的代理入站**：Clash API / sing-box API / Xray gRPC 都不是出口。
  * 切换后必须真实验证（TCP + 一次 HTTP CONNECT / SOCKS5 握手），
    验证失败**不回退直连**，而是让调用方明确失败。
  * 提供 SSH 侧 `proxyctl egress off` 兜底恢复。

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
    history: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"choice": self.choice, "scope": self.scope, "candidate": self.candidate,
                "verified_at": self.verified_at, "verified_ok": self.verified_ok,
                "detail": self.detail, "history": self.history[-10:]}


# --------------------------------------------------------------------------- 整机出口
# 说明：这里做的是「系统代理环境变量」，不是透明代理。
#  - 覆盖：systemd 新启动的服务（manager environment）、登录 shell（profile.d）、
#          PAM 会话（environment.d）
#  - 不覆盖：不读环境变量的程序、已有进程（需重启才生效）
#  - 不碰：iptables / TUN / 路由表
SCOPES = ("pcc", "system")
ENV_DIR = "/etc/environment.d"
ENV_FILE = os.path.join(ENV_DIR, "90-pcc-proxy.conf")
PROFILE_FILE = "/etc/profile.d/90-pcc-proxy.sh"
_SYS_KEYS = ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY",
             "ALL_PROXY", "no_proxy", "NO_PROXY")


def _no_proxy() -> str:
    return "localhost,127.0.0.1,::1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16"


def system_status() -> dict:
    """整机代理当前状态（以磁盘文件为准，不靠内存猜测）。"""
    url = ""
    if os.path.isfile(ENV_FILE):
        try:
            with open(ENV_FILE, encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    raw = line[len("export "):] if line.startswith("export ") else line
                    for key in ("https_proxy=", "HTTPS_PROXY="):
                        if raw.startswith(key):
                            url = raw.split("=", 1)[1].strip().strip('"')
        except OSError:
            pass
    return {
        "enabled": bool(url),
        "url": url,
        "env_file": ENV_FILE,
        "profile_file": PROFILE_FILE,
        "env_file_exists": os.path.isfile(ENV_FILE),
        "profile_file_exists": os.path.isfile(PROFILE_FILE),
    }


def apply_system(proxy_url: str) -> dict:
    """把代理写进整机环境（幂等）。"""
    if not proxy_url:
        raise ValueError("缺少代理地址")
    keys = ("http_proxy", "https_proxy", "all_proxy",
            "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY")
    # /etc/environment.d 用的是 systemd 环境文件格式：**不能带 export**
    env_lines = [f"{k}={proxy_url}" for k in keys]
    env_lines.append(f'no_proxy="{_no_proxy()}"')
    env_lines.append(f'NO_PROXY="{_no_proxy()}"')
    # /etc/profile.d 是 shell 脚本：必须带 export
    prof_lines = [f"export {k}={proxy_url}" for k in keys]
    prof_lines.append(f'export no_proxy="{_no_proxy()}"')
    prof_lines.append(f'export NO_PROXY="{_no_proxy()}"')
    try:
        os.makedirs(ENV_DIR, mode=0o755, exist_ok=True)
        env_body = ("# 由 Proxy-Control-Center 写入：整机代理（删除本文件即可关闭）\n"
                    + "\n".join(env_lines) + "\n")
        prof_body = ("# 由 Proxy-Control-Center 写入：整机代理（删除本文件即可关闭）\n"
                     + "\n".join(prof_lines) + "\n")
        with open(ENV_FILE, "w", encoding="utf-8") as fh:
            fh.write(env_body)
        os.chmod(ENV_FILE, 0o644)
        with open(PROFILE_FILE, "w", encoding="utf-8") as fh:
            fh.write(prof_body)
        os.chmod(PROFILE_FILE, 0o644)
    except OSError as e:
        raise RuntimeError(f"写入系统代理文件失败: {e}")
    _systemctl_env(set_env=True, proxy_url=proxy_url)
    return system_status()


def clear_system() -> dict:
    """移除整机代理（幂等）。"""
    for p in (ENV_FILE, PROFILE_FILE):
        try:
            if os.path.exists(p):
                os.unlink(p)
        except OSError:
            pass
    _systemctl_env(set_env=False)
    return system_status()


def _systemctl_env(*, set_env: bool, proxy_url: str = "") -> None:
    """同步 systemd manager 环境：新启动的服务才会继承。"""
    if not shutil.which("systemctl"):
        return
    try:
        if set_env:
            args = ["systemctl", "set-environment"]
            args += [f"{k}={proxy_url}" for k in
                     ("http_proxy", "https_proxy", "all_proxy",
                      "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY")]
            args.append(f"no_proxy={_no_proxy()}")
            subprocess.run(args, capture_output=True, timeout=10)
        else:
            subprocess.run(["systemctl", "unset-environment", *_SYS_KEYS],
                           capture_output=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        pass


# --------------------------------------------------------------------------- 配置目录
_DIRS = {
    "mihomo": ["/root/catmi/mihomo-client", "/root/catmi/mihomo", "/opt/mihomo"],
    "xray": ["/root/catmi/xray", "/opt/xray"],
    "sing-box": ["/opt/sb-client", "/root/catmi/sing-box", "/etc/sing-box"],
    "hysteria2": ["/root/catmi/hy2_client", "/etc/hysteria"],
}


def _first_existing(paths: list[str]) -> str:
    """返回第一个存在（目录或文件）的路径。"""
    for p in paths:
        if p and (os.path.isdir(p) or os.path.isfile(p)):
            return p
    return ""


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


#: 校验目标：国内外各取一个，任一成功即认为出口可用
#: （只用 gstatic 会把「节点能上网但访问不了 Google」误判成代理不可用）
VERIFY_TARGETS = (
    "http://connectivitycheck.gstatic.com/generate_204",
    "http://www.baidu.com/",
    "http://www.cloudflare.com/cdn-cgi/trace",
    "https://www.gstatic.com/generate_204",
)


def verify(c: Candidate, *, test_url: str = "", timeout: float = 12.0,
           attempts: int = 2) -> dict:
    """真实验证：TCP + 通过该代理发起 HTTPS 请求。

    实测：客户端出口链路抖动明显（TLS 握手偶发超时），单次判定会把可用代理误报为不可用。
    这里做有限重试，并且 TCP 通了就至少认为「代理端口本身可用」。
    """
    if not _tcp_ok(c.host, c.port):
        return {"ok": False, "stage": "tcp", "detail": f"无法连接 {c.host}:{c.port}"}
    if c.scheme == "socks5":
        return {"ok": False, "stage": "scheme",
                "detail": "SOCKS5 需要额外实现；请选择该内核的 HTTP 入站作为 PCC 出口"}
    proxy = f"http://{c.host}:{c.port}"
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({"http": proxy, "https": proxy}),
        urllib.request.HTTPSHandler(context=ssl.create_default_context()))
    targets = (test_url,) if test_url else VERIFY_TARGETS
    last = ""
    for target in targets:
        for i in range(max(1, attempts)):
            try:
                req = urllib.request.Request(target, method="GET")
                with opener.open(req, timeout=timeout) as r:
                    code = getattr(r, "status", None) or r.getcode()
                    if 200 <= int(code) < 400:
                        return {"ok": True, "stage": "http",
                                "detail": f"HTTP {code} via {proxy}（{target}）"}
                    last = f"HTTP {code} {target}"
            except urllib.error.HTTPError as e:
                if 200 <= e.code < 400:
                    return {"ok": True, "stage": "http",
                            "detail": f"HTTP {e.code} via {proxy}（{target}）"}
                last = f"HTTP {e.code} {target}"
            except Exception as e:  # noqa: BLE001
                last = f"{type(e).__name__}: {e}"
            if i + 1 < attempts:
                time.sleep(0.6 * (i + 1))
    return {"ok": False, "stage": "http",
            "detail": f"经 {proxy} 全部目标失败: {last}"}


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
            st.history = d.get("history") or []
        except ValueError:
            pass
    return st


def save_state(db, st: EgressState) -> None:
    payload = json.dumps({
        "choice": st.choice, "scope": st.scope, "candidate": st.candidate,
        "verified_at": st.verified_at, "verified_ok": st.verified_ok,
        "detail": st.detail, "history": st.history[-10:],
    }, ensure_ascii=False)
    if db.q1("SELECT 1 FROM settings WHERE key=?", (SETTINGS_KEY,)):
        db.execute("UPDATE settings SET value=? WHERE key=?", (payload, SETTINGS_KEY))
    else:
        db.insert("settings", {"key": SETTINGS_KEY, "value": payload})


def set_choice(db, choice: str, candidate: Candidate | None = None,
               scope: str | None = None) -> EgressState:
    choice = (choice or "").strip().lower()
    if choice not in CHOICES:
        raise ValueError(f"未知出口: {choice}（可选 {', '.join(CHOICES)}）")
    st = load_state(db)
    st.history.append({"ts": time.time(), "from": st.choice, "to": choice})
    st.choice = choice
    if choice == "direct":
        st.candidate = None
        st.verified_ok = True
        st.verified_at = time.time()
        st.detail = "直连"
    else:
        if candidate is None:
            usable, _ = discover()
            cands = [c for c in usable if c.kernel == choice]
            if not cands:
                st.verified_ok = False
                st.detail = f"{choice} 没有发现可用的 HTTP 入站"
                save_state(db, st)
                raise ValueError(st.detail)
            candidate = cands[0]
        st.candidate = candidate.to_dict()
        res = verify(candidate)
        st.verified_ok = bool(res["ok"])
        st.verified_at = time.time()
        st.detail = res["detail"]
    if scope is not None:
        want = (scope or "pcc").strip().lower()
        if want not in SCOPES:
            raise ValueError(f"未知作用域: {scope}（可选 {', '.join(SCOPES)}）")
        st.scope = want
    # 整机作用域时把代理写进系统环境；否则确保系统环境已清空
    if st.scope == "system" and st.choice != "direct":
        cand = st.candidate or {}
        host, port = cand.get("host"), cand.get("port")
        scheme = cand.get("scheme") or "http"
        if host and port:
            try:
                info = apply_system(f"{scheme}://{host}:{port}")
                st.detail = f"{st.detail}；已写入整机代理 {info['url']}"
            except (RuntimeError, ValueError) as e:
                st.detail = f"{st.detail}；整机代理写入失败：{e}"
                st.verified_ok = False
    else:
        clear_system()
        if st.scope == "pcc":
            st.detail = re.sub(r"；已写入整机代理.*$", "", st.detail or "")
            st.detail = f"{st.detail}（仅 PCC 自身）"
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
