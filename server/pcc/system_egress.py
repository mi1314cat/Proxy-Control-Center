"""系统级出网切换（整机代理）—— **三道护栏**。

产品背景（用户原话）：
    "我不希望 PCC 客户端这边使用了之后，我的 CC 服务器无法连接 GitHub 之类的。"

所以这里做的不是"把代理写进环境变量"这么简单，而是一个**带保险的开关**：

  1. **先验证再应用**：写文件之前，**通过候选代理**真实请求
     ``https://github.com/`` 与 ``https://raw.githubusercontent.com/git/git/master/README.md``，
     必须拿到 2xx/3xx；失败就拒绝切换，并说清卡在哪一步（DNS / TCP / PROXY / TLS / HTTP）。
     *"端口在监听"≠"代理能用"*（proxy-panel 的原话），TCP 连通不算验证。
  2. **应用后自检 + 自动回滚**：文件写完，**按写进文件里的变量**起一个子进程再请求同一组
     URL；失败立即用写前快照逐字节恢复，返回 ``rolled_back: true`` 与失败原因。
     绝不会出现"切完就断网、还得用户手动救"。
  3. **救命通道不得被破坏**：只允许写
     ``<etc>/environment.d/90-pcc-proxy.conf`` 与 ``<etc>/profile.d/90-pcc-proxy.sh``
     （外加可选的 git/npm 代理项）。**禁止**碰 sshd、/etc/hosts、默认路由、DNS 解析器、
     防火墙 —— 见 :data:`FORBIDDEN_WRITES`，所有写入都过 :func:`write_file` 的白名单校验。

两条踩过的坑，用测试钉死：
  * ``/etc/environment.d/*.conf`` 是 **systemd 环境文件格式，不能带 ``export``**；
    ``/etc/profile.d/*.sh`` 是 shell 脚本，**必须带 ``export``**。
  * ``environment.d`` 里写成 ``export https_proxy=...`` 时，systemd 会得到一个叫
    ``export https_proxy`` 的变量，真正的 ``https_proxy`` 不存在 —— 等于没设，或者更糟。
    自检就是按"文件里到底写了什么"去发起真实请求，所以这种错误**一定会被自检抓住并回滚**。

测试注入点：
  * ``PCC_ETC_DIR``：把 "/etc" 换成一个临时根（**测试与演练绝不写真 /etc**）。
  * ``apply(probe_fn=.../selftest_fn=...)``：把真实网络换成可控桩。
  * ``clients={"git": False, "npm": False}``：不碰任何用户级 git/npm 配置。
"""
from __future__ import annotations

import base64
import hashlib
import ipaddress
import os
import re
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import time
import urllib.parse

# --------------------------------------------------------------------------- 常量
#: 系统代理文件的基线名。只有这两个文件是"我们的"。
ENV_BASENAME = "90-pcc-proxy.conf"
PROFILE_BASENAME = "90-pcc-proxy.sh"

#: 允许写的目录（相对 etc 根）。除此之外一律拒绝。
ALLOWED_SUBDIRS = ("environment.d", "profile.d")

#: 明确禁止触碰的东西。**不是**"默认别写"，而是"写了就抛错"。
FORBIDDEN_WRITES = (
    "/etc/ssh", "/etc/ssh/sshd_config", "/etc/hosts", "/etc/hostname",
    "/etc/resolv.conf", "/etc/nsswitch.conf", "/etc/systemd/resolved.conf",
    "/etc/systemd/resolved.conf.d", "/etc/systemd/system", "/etc/systemd/network",
    "/etc/iptables", "/etc/nftables.conf", "/etc/ufw", "/etc/firewalld",
    "/etc/NetworkManager", "/etc/netplan", "/etc/sysctl.conf", "/etc/sysctl.d",
    "/etc/crontab", "/etc/cron.d", "/etc/passwd", "/etc/shadow", "/etc/sudoers",
    "/etc/sudoers.d", "/proc/sys/net", "/proc/sys/kernel",
)

#: 探测目标：用户点名要能上 GitHub。两个都必须 2xx/3xx。
#: （proxy-panel 的教训：不要用 api.github.com 做健康检查，出口 IP 限流会 403，
#:   看着像"代理坏了"，其实是通的。）
DEFAULT_TARGETS = (
    "https://github.com/",
    "https://raw.githubusercontent.com/git/git/master/README.md",
)

PROXY_ENV_KEYS = ("http_proxy", "https_proxy", "all_proxy",
                  "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY")
NO_PROXY_KEYS = ("no_proxy", "NO_PROXY")

#: 默认 no_proxy：内网与回环永远直连，避免把"本机/局域网访问"也转进代理。
#: 注意 192.168.0.0/16 是 RFC1918 私网段，不是文档占位段（192.0.2.0/24）；
#: 脱敏只替换"具体主机地址"，不能把这个网段一起换掉，否则内网直连规则失效。
NO_PROXY = ("localhost,127.0.0.1,::1,::ffff:127.0.0.1,"
            "10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,.local")

STAGES = ("scheme", "url", "dns", "tcp", "proxy", "tls", "http", "format",
          "selftest", "write")

_SOCKS5_ERRORS = {
    1: "general SOCKS server failure",
    2: "connection not allowed by ruleset",
    3: "network unreachable",
    4: "host unreachable",
    5: "connection refused",
    6: "TTL expired",
    7: "command not supported",
    8: "address type not supported",
}


# --------------------------------------------------------------------------- 异常
class EgressRefused(RuntimeError):
    """切换被拒绝（含"自检失败已回滚"）。``stage`` 是机器可读的失败阶段。"""

    def __init__(self, stage: str, detail: str, *, probe: dict | None = None,
                 extra: dict | None = None):
        self.stage = stage if stage in STAGES else "http"
        self.detail = detail
        self.probe = probe or {}
        self.extra = extra or {}
        super().__init__(f"[{self.stage}] {detail}")

    def to_dict(self) -> dict:
        out = {"ok": False, "refused": True, "stage": self.stage,
               "detail": self.detail, "probe": self.probe}
        out.update(self.extra)
        return out


class _StageError(Exception):
    def __init__(self, stage: str, detail: str):
        self.stage = stage if stage in STAGES else "http"
        self.detail = detail
        super().__init__(f"[{self.stage}] {detail}")


# --------------------------------------------------------------------------- 路径
def etc_root(root: str | None = None) -> str:
    """etc 根：默认 ``/etc``；``PCC_ETC_DIR`` 或显式参数可换成临时根（测试/演练）。"""
    if root is not None:
        return os.path.abspath(root) if root else ""
    env = (os.environ.get("PCC_ETC_DIR") or "").strip()
    if env:
        return os.path.abspath(env)
    return "/etc"


def paths(root: str | None = None) -> dict:
    base = etc_root(root) or "/etc"
    env_dir = os.path.join(base, "environment.d")
    prof_dir = os.path.join(base, "profile.d")
    return {
        "root": base,
        "env_dir": env_dir,
        "env_file": os.path.join(env_dir, ENV_BASENAME),
        "profile_dir": prof_dir,
        "profile_file": os.path.join(prof_dir, PROFILE_BASENAME),
    }


def _norm(path: str) -> str:
    return os.path.normpath(os.path.abspath(path))


def is_forbidden(path: str) -> bool:
    """是否落在禁止清单里（按路径前缀判断，防目录穿越）。"""
    p = _norm(path)
    for bad in FORBIDDEN_WRITES:
        b = _norm(bad)
        if p == b or p.startswith(b + os.sep):
            return True
    return False


def assert_writable(path: str, root: str | None = None) -> None:
    """写入白名单校验：只允许 ``<etc>/environment.d/`` 与 ``<etc>/profile.d/`` 下的文件。"""
    p = _norm(path)
    if is_forbidden(p):
        raise EgressRefused("scheme", f"拒绝写入受保护路径：{path}（sshd/hosts/路由/DNS/防火墙一律不动）")
    base = etc_root(root) or "/etc"
    allowed = tuple(_norm(os.path.join(base, d)) + os.sep for d in ALLOWED_SUBDIRS)
    if not any(p.startswith(a) for a in allowed):
        raise EgressRefused(
            "scheme",
            f"拒绝写入 {path}：系统代理只允许写 {base}/environment.d 与 {base}/profile.d",
        )


def write_file(path: str, data: bytes, mode: int = 0o644, root: str | None = None) -> None:
    """原子写 + 白名单校验。所有系统文件写入都必须走这里。"""
    assert_writable(path, root)
    parent = os.path.dirname(path)
    os.makedirs(parent, mode=0o755, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".pcc-egress-", dir=parent)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def remove_file(path: str, root: str | None = None) -> bool:
    """删除我们的文件（容忍文件被写坏/被换成目录）。删除不需要白名单——只删自己的。"""
    try:
        if os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path, ignore_errors=True)
            return True
        if os.path.lexists(path):
            os.unlink(path)
            return True
    except OSError:
        return False
    return False


# --------------------------------------------------------------------------- 文件内容
def build_env_text(proxy_url: str) -> str:
    """``/etc/environment.d/*.conf`` 的内容：**systemd 环境文件格式，不能带 export**。"""
    lines = ["# 由 Proxy-Control-Center 写入：整机代理",
             "# 关闭：proxyctl egress off    （删除本文件同样可关闭）",
             "# 注意：environment.d 是 systemd 环境文件（不是 shell 脚本），不要写变量导出前缀"]
    for k in PROXY_ENV_KEYS:
        lines.append(f"{k}={proxy_url}")
    for k in NO_PROXY_KEYS:
        lines.append(f'{k}="{NO_PROXY}"')
    return "\n".join(lines) + "\n"


def build_profile_text(proxy_url: str) -> str:
    """``/etc/profile.d/*.sh`` 的内容：**shell 脚本，必须带 export**。"""
    lines = ["# 由 Proxy-Control-Center 写入：整机代理",
             "# 关闭：proxyctl egress off    （删除本文件同样可关闭）"]
    for k in PROXY_ENV_KEYS:
        lines.append(f"export {k}={proxy_url}")
    for k in NO_PROXY_KEYS:
        lines.append(f'export {k}="{NO_PROXY}"')
    return "\n".join(lines) + "\n"


def parse_env_file(text: str) -> dict:
    """解析 environment.d 文本。**带 export 的直接报错**（这就是当年踩的坑）。"""
    out: dict[str, str] = {}
    for i, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            raise ValueError(
                f"第 {i} 行以 export 开头：environment.d 是 systemd 环境文件，不能带 export"
                "（只有 /etc/profile.d 才要 export）")
        if "=" not in line:
            raise ValueError(f"第 {i} 行不是 KEY=VALUE：{line[:60]}")
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1]
        if not k or " " in k:
            raise ValueError(f"第 {i} 行变量名不合法：{k!r}")
        out[k] = v
    return out


def check_env_text(text: str) -> tuple[bool, str]:
    """environment.d 文本自检：能解析、不含 export、必须有 https_proxy。"""
    try:
        env = parse_env_file(text)
    except ValueError as e:
        return False, str(e)
    if "export" in env or any(k.startswith("export ") for k in env):
        return False, "environment.d 里出现了 export 前缀"
    if not (env.get("https_proxy") or env.get("HTTPS_PROXY")):
        return False, "environment.d 里没有 https_proxy"
    for k in ("http_proxy", "https_proxy", "all_proxy"):
        v = env.get(k) or ""
        if v and not re.match(r"^https?://[^\s]+$", v):
            return False, f"{k} 不是 http(s):// 地址：{v}"
    return True, ""


def check_profile_text(text: str) -> tuple[bool, str]:
    """profile.d 文本自检：shell 语法能被 bash 解析 + 必须带 export。"""
    if "export https_proxy=" not in text:
        return False, "profile.d 里没有 export https_proxy="
    bash = shutil.which("bash")
    if bash:
        proc = subprocess.run([bash, "-n"], input=text, capture_output=True, text=True)
        if proc.returncode != 0:
            return False, f"profile.d 语法错误：{(proc.stderr or '').strip()[:120]}"
    return True, ""


# --------------------------------------------------------------------------- 真连探测
def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise _StageError("proxy", "代理在握手过程中关闭了连接")
        buf += chunk
    return buf


def _connect(host: str, port: int, timeout: float) -> socket.socket:
    try:
        infos = socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)
    except socket.gaierror as e:
        raise _StageError("dns", f"代理地址无法解析：{host}（{e}）")
    if not infos:
        raise _StageError("dns", f"代理地址无法解析：{host}")
    last: Exception | None = None
    for fam, typ, proto, _canon, addr in infos:
        sock = None
        try:
            sock = socket.socket(fam, typ, proto)
            sock.settimeout(timeout)
            sock.connect(addr)
            return sock
        except OSError as e:  # noqa: PERF203
            last = e
            if sock is not None:
                sock.close()
    raise _StageError("tcp", f"TCP 连不上 {host}:{port}（{last}）")


def _http_tunnel(sock: socket.socket, dst_host: str, dst_port: int) -> None:
    req = (f"CONNECT {dst_host}:{dst_port} HTTP/1.1\r\n"
           f"Host: {dst_host}:{dst_port}\r\n"
           "Proxy-Connection: keep-alive\r\n\r\n")
    sock.sendall(req.encode())
    buf = b""
    while b"\r\n\r\n" not in buf and len(buf) < 16384:
        chunk = sock.recv(1024)
        if not chunk:
            break
        buf += chunk
    line = buf.split(b"\r\n", 1)[0].decode("latin-1", "replace").strip()
    m = re.match(r"HTTP/\d\.\d (\d{3})", line)
    if not m:
        raise _StageError("proxy", f"代理没有按 HTTP 应答：{line[:60] or '（空响应）'}")
    code = int(m.group(1))
    if code == 407:
        raise _StageError("proxy", "代理要求认证（407），PCC 不保存代理口令")
    if not 200 <= code < 300:
        raise _StageError("proxy", f"代理拒绝 CONNECT：HTTP {code}")


def _socks5_tunnel(sock: socket.socket, dst_host: str, dst_port: int) -> None:
    sock.sendall(b"\x05\x01\x00")
    ver, method = _recv_exact(sock, 2)
    if ver != 5:
        raise _StageError("proxy", f"不是 SOCKS5 应答（ver={ver}）")
    if method != 0:
        raise _StageError("proxy", f"SOCKS5 要求认证（method={method}），PCC 不保存代理口令")
    name = dst_host.encode("idna") if dst_host.isascii() else dst_host.encode()
    sock.sendall(b"\x05\x01\x00\x03" + bytes([len(name)]) + name + struct.pack(">H", dst_port))
    head = _recv_exact(sock, 4)
    if head[0] != 5:
        raise _StageError("proxy", f"SOCKS5 应答版本异常（{head[0]}）")
    if head[1] != 0:
        why = _SOCKS5_ERRORS.get(head[1], "未知错误")
        raise _StageError("proxy", f"SOCKS5 CONNECT 失败（{head[1]}：{why}）")
    atyp = head[3]
    if atyp == 1:
        _recv_exact(sock, 4)
    elif atyp == 4:
        _recv_exact(sock, 16)
    elif atyp == 3:
        ln = _recv_exact(sock, 1)[0]
        _recv_exact(sock, ln)
    else:
        raise _StageError("proxy", f"SOCKS5 返回了未知地址类型（atyp={atyp}）")
    _recv_exact(sock, 2)


def probe_url(host: str, port: int, scheme: str, url: str,
              timeout: float = 8.0) -> dict:
    """通过 ``scheme://host:port`` 这个代理请求一个 URL，返回结构化结果。

    ``stage`` 就是用户要的"卡在哪一步"：dns / tcp / proxy / tls / http。
    """
    t0 = time.time()
    scheme = (scheme or "http").lower()
    if scheme not in ("http", "socks5", "socks5h", "socks"):
        return {"ok": False, "stage": "scheme", "detail": f"不支持的代理协议：{scheme}",
                "latency_ms": 0, "url": url, "target": url}
    scheme = "socks5" if scheme.startswith("socks") else "http"
    parsed = urllib.parse.urlsplit(url)
    dst_host = parsed.hostname or ""
    dst_port = parsed.port or (443 if parsed.scheme == "https" else 80)
    path = parsed.path or "/"
    if parsed.query:
        path += "?" + parsed.query
    sock = None
    try:
        sock = _connect(host, port, timeout)
        if scheme == "socks5":
            _socks5_tunnel(sock, dst_host, dst_port)
        else:
            _http_tunnel(sock, dst_host, dst_port)
        if parsed.scheme == "https":
            try:
                ctx = ssl.create_default_context()
                sock = ctx.wrap_socket(sock, server_hostname=dst_host)
            except ssl.SSLError as e:
                raise _StageError("tls", f"TLS 握手失败（{dst_host}）：{e}")
            except OSError as e:
                raise _StageError("tls", f"TLS 连接中断（{dst_host}）：{e}")
        host_hdr = dst_host if dst_port in (443, 80) else f"{dst_host}:{dst_port}"
        req = (f"GET {path} HTTP/1.1\r\nHost: {host_hdr}\r\n"
               "User-Agent: PCC-Egress-Probe/1.0\r\nAccept: */*\r\n"
               "Connection: close\r\n\r\n")
        sock.sendall(req.encode())
        buf = b""
        while b"\r\n\r\n" not in buf and len(buf) < 32768:
            chunk = sock.recv(2048)
            if not chunk:
                break
            buf += chunk
        line = buf.split(b"\r\n", 1)[0].decode("latin-1", "replace").strip()
        m = re.match(r"HTTP/\d\.\d (\d{3})", line)
        if not m:
            raise _StageError("http", f"没有拿到 HTTP 响应：{line[:60] or '（空响应）'}")
        code = int(m.group(1))
        ms = int((time.time() - t0) * 1000)
        if 200 <= code < 400:
            return {"ok": True, "stage": "http", "detail": f"HTTP {code}",
                    "code": code, "latency_ms": ms, "url": url, "target": url,
                    "scheme": scheme}
        return {"ok": False, "stage": "http", "detail": f"HTTP {code}（要求 2xx/3xx）",
                "code": code, "latency_ms": ms, "url": url, "target": url,
                "scheme": scheme}
    except _StageError as e:
        return {"ok": False, "stage": e.stage, "detail": e.detail,
                "latency_ms": int((time.time() - t0) * 1000),
                "url": url, "target": url, "scheme": scheme}
    except (OSError, ValueError) as e:
        return {"ok": False, "stage": "http", "detail": f"{type(e).__name__}: {e}",
                "latency_ms": int((time.time() - t0) * 1000),
                "url": url, "target": url, "scheme": scheme}
    finally:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass


def probe_targets(host: str, port: int, scheme: str = "http", *,
                  targets=None, timeout: float = 8.0, attempts: int = 1) -> dict:
    """对同一代理跑完整一组目标。**全部** 2xx/3xx 才算 ok（严格模式）。

    失败时 ``stage`` 取第一个失败目标的阶段，``results`` 里有逐目标明细，
    前端"真连测试"表格直接画这一份。
    """
    targets = tuple(targets or DEFAULT_TARGETS)
    results: list[dict] = []
    first_fail: dict | None = None
    total_ms = 0
    for target in targets:
        one = probe_url(host, port, scheme, target, timeout=timeout)
        for _ in range(max(1, attempts) - 1):
            if one["ok"]:
                break
            one = probe_url(host, port, scheme, target, timeout=timeout)
        results.append(one)
        total_ms += int(one.get("latency_ms") or 0)
        if not one["ok"] and first_fail is None:
            first_fail = one
    ok = all(r["ok"] for r in results)
    if ok:
        detail = "；".join(f"{r['target']} → HTTP {r.get('code')}（{r['latency_ms']}ms）"
                          for r in results)
    else:
        failed = first_fail or results[0]
        detail = f"卡在 {failed['stage'].upper()}：{failed['detail']}（{failed['target']}）"
    return {
        "ok": ok,
        "stage": (first_fail or results[0]).get("stage") if not ok else "http",
        "detail": detail,
        "latency_ms": total_ms,
        "scheme": "socks5" if (scheme or "").startswith("socks") else "http",
        "host": host,
        "port": int(port),
        "url": f"{'socks5' if (scheme or '').startswith('socks') else 'http'}://{host}:{port}",
        "passed": sum(1 for r in results if r["ok"]),
        "total": len(results),
        "results": results,
    }


def probe_direct(url: str = "https://github.com/", timeout: float = 6.0) -> dict:
    """不经过任何代理，直连测一次（判断"直连到底还通不通"）。"""
    t0 = time.time()
    parsed = urllib.parse.urlsplit(url)
    host = parsed.hostname or "github.com"
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        infos = socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)
    except socket.gaierror as e:
        return {"ok": False, "stage": "dns", "detail": f"DNS 解析失败：{e}",
                "latency_ms": int((time.time() - t0) * 1000)}
    sock = None
    try:
        fam, typ, proto, _c, addr = infos[0]
        sock = socket.socket(fam, typ, proto)
        sock.settimeout(timeout)
        sock.connect(addr)
        if parsed.scheme == "https":
            sock = ssl.create_default_context().wrap_socket(sock, server_hostname=host)
        path = parsed.path or "/"
        sock.sendall((f"GET {path} HTTP/1.1\r\nHost: {host}\r\n"
                      "User-Agent: PCC-Direct-Probe/1.0\r\nConnection: close\r\n\r\n").encode())
        buf = sock.recv(64)
        code = 0
        m = re.match(rb"HTTP/\d\.\d (\d{3})", buf)
        if m:
            code = int(m.group(1))
        ms = int((time.time() - t0) * 1000)
        return {"ok": 200 <= code < 400, "stage": "http", "code": code,
                "detail": f"直连 HTTP {code or '?'}", "latency_ms": ms}
    except ssl.SSLError as e:
        return {"ok": False, "stage": "tls", "detail": f"直连 TLS 失败：{e}",
                "latency_ms": int((time.time() - t0) * 1000)}
    except OSError as e:
        return {"ok": False, "stage": "tcp", "detail": f"直连失败：{e}",
                "latency_ms": int((time.time() - t0) * 1000)}
    finally:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass


# --------------------------------------------------------------------------- 快照 / 回滚
def _env_bool(key: str) -> bool:
    return (os.environ.get(key) or "").strip().lower() in ("1", "true", "yes", "on")


def default_clients() -> dict:
    """git/npm 代理项默认**不**改（opt-in）：改用户全局 git 配置本身就是风险。

    新 shell 已经通过 profile.d 拿到代理，git 也认 http(s)_proxy 环境变量，
    所以"写 git config"不是必需品。需要时用
    ``PCC_EGRESS_SYNC_GIT=1`` / ``PCC_EGRESS_SYNC_NPM=1`` 显式打开。
    """
    return {"git": _env_bool("PCC_EGRESS_SYNC_GIT"),
            "npm": _env_bool("PCC_EGRESS_SYNC_NPM")}


def _read_bytes(path: str) -> bytes:
    with open(path, "rb") as fh:
        return fh.read()


def snapshot(root: str | None = None, *, clients: dict | None = None) -> dict:
    """写前快照：把我们要动的文件原样记下来（逐字节）。"""
    clients = default_clients() if clients is None else dict(clients)
    p = paths(root)
    snap: dict = {"ts": time.time(), "root": p["root"], "files": {}, "clients": {}}
    for key in ("env_file", "profile_file"):
        path = p[key]
        item = {"path": path, "exists": os.path.isfile(path)}
        if item["exists"]:
            raw = _read_bytes(path)
            item.update({
                "b64": base64.b64encode(raw).decode("ascii"),
                "sha256": hashlib.sha256(raw).hexdigest(),
                "mode": os.stat(path).st_mode & 0o777,
                "size": len(raw),
            })
        snap["files"][key] = item
    want_git = bool((clients or {}).get("git"))
    if want_git and shutil.which("git"):
        snap["clients"]["git"] = {k: _git_get(k) for k in ("http.proxy", "https.proxy")}
    return snap


def _restore(snap: dict, root: str | None = None) -> dict:
    """按快照恢复（文件逐字节 + git 配置），并**验证**恢复结果。"""
    out: dict = {"restored": [], "deleted": [], "errors": [], "verified": True}
    for key in ("env_file", "profile_file"):
        item = (snap.get("files") or {}).get(key) or {}
        path = item.get("path") or paths(root)[key]
        try:
            if item.get("exists"):
                data = base64.b64decode(item.get("b64") or "")
                write_file(path, data, int(item.get("mode") or 0o644), root=root)
                out["restored"].append(path)
                if hashlib.sha256(_read_bytes(path)).hexdigest() != item.get("sha256"):
                    out["verified"] = False
            else:
                remove_file(path, root=root)
                out["deleted"].append(path)
                if os.path.lexists(path):
                    out["verified"] = False
        except (OSError, EgressRefused) as e:
            out["errors"].append(f"{path}: {e}")
            out["verified"] = False
    for key, val in ((snap.get("clients") or {}).get("git") or {}).items():
        _git_set(key, val or "", unset=not val)
    return out


# --------------------------------------------------------------------------- git / npm
def _git_get(key: str) -> str:
    if not shutil.which("git"):
        return ""
    try:
        p = subprocess.run(["git", "config", "--global", "--get", key],
                           capture_output=True, text=True, timeout=8)
        return (p.stdout or "").strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def _git_set(key: str, value: str, *, unset: bool = False) -> bool:
    if not shutil.which("git"):
        return False
    try:
        if unset:
            subprocess.run(["git", "config", "--global", "--unset-all", key],
                           capture_output=True, timeout=8)
        else:
            subprocess.run(["git", "config", "--global", key, value],
                           capture_output=True, timeout=8)
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def sync_git(url: str) -> dict:
    """git 的 http(s).proxy —— 只在允许的"必要的 git 代理变量"范围内。"""
    if not url:
        return {"http.proxy": _git_set("http.proxy", "", unset=True),
                "https.proxy": _git_set("https.proxy", "", unset=True)}
    return {"http.proxy": _git_set("http.proxy", url),
            "https.proxy": _git_set("https.proxy", url)}


def sync_npm(url: str) -> dict:
    npm = shutil.which("npm")
    if not npm:
        return {}
    out = {}
    for key in ("proxy", "https-proxy"):
        try:
            if url:
                subprocess.run([npm, "config", "set", key, url],
                               capture_output=True, timeout=10)
                out[key] = True
            else:
                subprocess.run([npm, "config", "delete", key],
                               capture_output=True, timeout=10)
                out[key] = True
        except (OSError, subprocess.SubprocessError):
            out[key] = False
    return out


# --------------------------------------------------------------------------- systemd 环境
def _systemctl(*args: str) -> bool:
    if not shutil.which("systemctl"):
        return False
    try:
        p = subprocess.run(["systemctl", *args], capture_output=True, timeout=10)
        return p.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def set_systemd_env(url: str) -> bool:
    """同步 systemd manager 环境（只对新启动的服务生效）。"""
    args = ["set-environment"]
    args += [f"{k}={url}" for k in PROXY_ENV_KEYS]
    args.append(f"no_proxy={NO_PROXY}")
    return _systemctl(*args)


def unset_systemd_env() -> bool:
    return _systemctl("unset-environment", *PROXY_ENV_KEYS, *NO_PROXY_KEYS)


def systemd_env_present() -> bool:
    if not shutil.which("systemctl"):
        return False
    try:
        p = subprocess.run(["systemctl", "show-environment"], capture_output=True,
                           text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return False
    return "https_proxy=" in (p.stdout or "")


# --------------------------------------------------------------------------- 状态 / 自检
def status(root: str | None = None) -> dict:
    """整机代理当前状态（以磁盘文件为准，不靠内存猜）。"""
    p = paths(root)
    env_text = ""
    if os.path.isfile(p["env_file"]):
        try:
            env_text = _read_bytes(p["env_file"]).decode("utf-8", "replace")
        except OSError:
            env_text = ""
    prof_text = ""
    if os.path.isfile(p["profile_file"]):
        try:
            prof_text = _read_bytes(p["profile_file"]).decode("utf-8", "replace")
        except OSError:
            prof_text = ""
    url = ""
    problems: list[str] = []
    env_ok = True
    if env_text:
        try:
            env = parse_env_file(env_text)
            url = env.get("https_proxy") or env.get("HTTPS_PROXY") or ""
        except ValueError as e:
            problems.append(str(e))
        env_ok, why = check_env_text(env_text)
        if not env_ok and why not in problems:
            problems.append(why)
    if prof_text:
        ok, why = check_profile_text(prof_text)
        if not ok:
            problems.append(why)
    if env_text and not os.path.isfile(p["profile_file"]):
        problems.append("environment.d 有文件但 profile.d 缺失（登录 shell 拿不到）")
    if prof_text and not env_text:
        problems.append("profile.d 有文件但 environment.d 缺失（服务拿不到）")
    # git 状态：只报告，不判断好坏（用户可能自己配了别的）
    git_proxy = _git_get("http.proxy") if shutil.which("git") else ""
    return {
        "enabled": bool(url) and env_ok,
        "url": url,
        "env_file": p["env_file"],
        "profile_file": p["profile_file"],
        "env_file_exists": os.path.isfile(p["env_file"]),
        "profile_file_exists": os.path.isfile(p["profile_file"]),
        "env_file_has_export": any(ln.strip().startswith("export ")
                                   for ln in env_text.splitlines()),
        "profile_ok": not prof_text or check_profile_text(prof_text)[0],
        "healthy": not problems,
        "problems": problems,
        "git_proxy": git_proxy,
        "systemd_env_present": systemd_env_present(),
        "root": p["root"],
    }


def _selftest_subprocess(env_map: dict, targets, timeout: float) -> dict:
    """**按文件里写出的环境变量**起一个子进程，再请求同一组 URL。

    这是护栏 2 的核心：测的是"文件到底写对了没有"，不是"内存里那个字符串对不对"。
    写成 `export https_proxy=...` 的 environment.d 在这里会因为没有真正的
    `https_proxy` 变量而失败 → 触发回滚。
    """
    script = (
        "import sys, urllib.request\n"
        "bad = []\n"
        "for u in sys.argv[1:]:\n"
        "    try:\n"
        "        r = urllib.request.urlopen(urllib.request.Request(\n"
        "            u, headers={'User-Agent': 'PCC-Selftest/1.0'}), timeout=8)\n"
        "        c = getattr(r, 'status', 200)\n"
        "        if not (200 <= int(c) < 400):\n"
        "            bad.append('%s HTTP %s' % (u, c))\n"
        "    except Exception as e:\n"
        "        bad.append('%s %s' % (u, type(e).__name__))\n"
        "print('OK' if not bad else 'FAIL ' + '; '.join(bad))\n"
    )
    child = {k: v for k, v in os.environ.items()
             if k.lower() not in {x.lower() for x in PROXY_ENV_KEYS + NO_PROXY_KEYS}}
    child.update({str(k): str(v) for k, v in env_map.items()})
    try:
        proc = subprocess.run([sys.executable, "-c", script, *targets],
                              env=child, capture_output=True, text=True,
                              timeout=timeout * max(1, len(targets)) + 10)
    except subprocess.TimeoutExpired:
        return {"ok": False, "stage": "selftest", "detail": "自检超时"}
    out = (proc.stdout or "").strip()
    if out.startswith("OK"):
        return {"ok": True, "stage": "selftest", "detail": "按写出的环境变量请求 GitHub 全部成功",
                "raw": out}
    detail = out[len("FAIL "):] if out.startswith("FAIL ") else (out or (proc.stderr or "").strip())
    return {"ok": False, "stage": "selftest",
            "detail": f"按写出的环境变量请求失败：{detail[:200]}", "raw": out}


def self_test(root: str | None = None, *, targets=None, timeout: float = 8.0,
              selftest_fn=None) -> dict:
    """应用后自检：重新解析**磁盘上的文件**，再用解析出的环境变量发起真实请求。"""
    p = paths(root)
    if not os.path.isfile(p["env_file"]):
        return {"ok": False, "stage": "format", "detail": "environment.d 文件不存在"}
    try:
        text = _read_bytes(p["env_file"]).decode("utf-8", "replace")
    except OSError as e:
        return {"ok": False, "stage": "format", "detail": f"environment.d 读不出：{e}"}
    ok, why = check_env_text(text)
    if not ok:
        return {"ok": False, "stage": "format", "detail": f"environment.d 内容不合法：{why}"}
    if not os.path.isfile(p["profile_file"]):
        return {"ok": False, "stage": "format", "detail": "profile.d 文件不存在"}
    prof_ok, prof_why = check_profile_text(
        _read_bytes(p["profile_file"]).decode("utf-8", "replace"))
    if not prof_ok:
        return {"ok": False, "stage": "format", "detail": f"profile.d 内容不合法：{prof_why}"}
    try:
        env = parse_env_file(text)
    except ValueError as e:
        return {"ok": False, "stage": "format", "detail": f"environment.d 解析失败：{e}"}
    tgt = tuple(targets or DEFAULT_TARGETS)
    if selftest_fn is None:
        res = _selftest_subprocess(env, tgt, timeout)
    else:
        res = selftest_fn(env, tgt)
    res.setdefault("stage", "selftest")
    res.setdefault("targets", list(targets or DEFAULT_TARGETS))
    return res


# --------------------------------------------------------------------------- 应用 / 关闭
def parse_proxy_url(url: str) -> tuple[str, str, int]:
    try:
        parsed = urllib.parse.urlsplit((url or "").strip())
    except ValueError as e:
        raise EgressRefused("url", f"代理地址非法：{e}")
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise EgressRefused(
            "scheme",
            "整机代理只接受 http:// 入站：http_proxy/https_proxy 的语义就是 HTTP 代理。"
            "SOCKS5 端口请改用该内核的 HTTP/mixed 入站（HY2 的 socks5 只用于局域网设备接入）")
    if not parsed.hostname or not parsed.port:
        raise EgressRefused("url", f"代理地址缺少主机或端口：{url}")
    return scheme, parsed.hostname, int(parsed.port)


def apply(proxy_url: str, *, root: str | None = None, targets=None,
          timeout: float = 8.0, probe_fn=None, selftest_fn=None,
          clients: dict | None = None, precheck: dict | None = None) -> dict:
    """带护栏地把代理写进整机环境。返回 ``applied`` / ``rolled_back`` / ``stage``。

    任何一步不过关：文件**回到写前状态**（逐字节），并如实报告卡在哪。
    """
    scheme, host, port = parse_proxy_url(proxy_url)
    url = f"{scheme}://{host}:{port}"
    clients = default_clients() if clients is None else dict(clients)
    p = paths(root)
    # ---- 护栏 1：先验证再应用 ----
    pre = precheck
    if pre is None:
        fn = probe_fn or probe_targets
        pre = fn(host, port, scheme, targets=targets, timeout=timeout)
    if not pre.get("ok"):
        raise EgressRefused(pre.get("stage") or "http",
                            pre.get("detail") or "代理验证未通过",
                            probe=pre,
                            extra={"applied": False, "rolled_back": False,
                                   "proxy": url})
    # ---- 快照 ----
    snap = snapshot(root, clients=clients)
    want_git = bool(clients.get("git"))
    want_npm = bool(clients.get("npm"))
    try:
        env_text = build_env_text(url)
        prof_text = build_profile_text(url)
        ok, why = check_env_text(env_text)
        if not ok:
            raise EgressRefused("format", f"environment.d 模板自检失败：{why}")
        ok, why = check_profile_text(prof_text)
        if not ok:
            raise EgressRefused("format", f"profile.d 模板自检失败：{why}")
        write_file(p["env_file"], env_text.encode(), 0o644, root=root)
        write_file(p["profile_file"], prof_text.encode(), 0o644, root=root)
    except OSError as e:
        rb = _restore(snap, root)
        raise EgressRefused("write", f"写系统代理文件失败：{e}",
                            extra={"applied": False, "rolled_back": True,
                                   "rollback": rb, "proxy": url})
    # ---- 护栏 2：写入后自检 ----
    check = self_test(root, targets=targets, timeout=timeout, selftest_fn=selftest_fn)
    if not check.get("ok"):
        rb = _restore(snap, root)
        unset_systemd_env()
        return {
            "applied": False, "rolled_back": True,
            "stage": check.get("stage") or "selftest",
            "detail": f"写入后自检失败，已自动回滚：{check.get('detail')}",
            "self_test": check, "rollback": rb, "snapshot": snap,
            "proxy": url, "env_file": p["env_file"],
            "profile_file": p["profile_file"],
        }
    # ---- 成功了才扩散副作用（systemd 环境 / git / npm）----
    sd = set_systemd_env(url)
    git_res = sync_git(url) if want_git else {}
    npm_res = sync_npm(url) if want_npm else {}
    return {
        "applied": True, "rolled_back": False, "stage": "ok",
        "detail": f"整机代理已写入并通过自检：{url}",
        "self_test": check, "snapshot": snap, "proxy": url,
        "env_file": p["env_file"], "profile_file": p["profile_file"],
        "systemd_env": sd, "git": git_res, "npm": npm_res,
    }


def rescue_client_proxies(*, timeout: float = 6.0) -> dict:
    """救命补充：git 里配的 ``http.proxy`` **不走环境变量**，它挂了 clone 照样失败。

    所以 `egress off` 顺手检查一次：
      * 没配 → 什么都不做；
      * 配了且**真的能上 GitHub** → 保留（可能用户自己有意配的）；
      * 配了但**已经不通/格式坏掉** → 清掉（这才叫"恢复直连"）。
    """
    out: dict = {"git": {"present": False}, "cleared": []}
    url = _git_get("http.proxy")
    if not url:
        return out
    out["git"] = {"present": True, "url": url, "reachable": False}
    reachable = False
    try:
        _scheme, host, port = parse_proxy_url(url)
        res = probe_targets(host, port, "http", timeout=timeout)
        reachable = bool(res.get("ok"))
        out["git"]["probe"] = res.get("detail")
    except (EgressRefused, ValueError) as e:
        out["git"]["probe"] = f"地址无法解析：{e}"
    out["git"]["reachable"] = reachable
    if not reachable:
        sync_git("")
        out["git"]["cleared"] = True
        out["cleared"].append("git:http.proxy")
    return out


def clear(*, root: str | None = None, clients: dict | None = None,
          verify_direct: bool = False, rescue_git: bool = False) -> dict:
    """一键恢复直连：删我们的两个文件 + 撤 systemd 环境 + 清 git/npm 代理。

    **即使文件被写坏（乱码 / 带 export / 权限异常）也必须成功** ——
    这里不做任何"内容校验"，只做删除，所以这是真正的救命通道。
    """
    clients = default_clients() if clients is None else dict(clients)
    p = paths(root)
    removed: list[str] = []
    errors: list[str] = []
    for key in ("env_file", "profile_file"):
        path = p[key]
        if os.path.lexists(path):
            if remove_file(path, root=root):
                removed.append(path)
            else:
                errors.append(f"删除失败：{path}")
    unset_systemd_env()
    if clients.get("git"):
        sync_git("")
    if clients.get("npm"):
        sync_npm("")
    out: dict = {"removed": removed, "errors": errors, "cleared": not errors,
                 **status(root)}
    if rescue_git:
        out["clients"] = rescue_client_proxies()
    if verify_direct:
        d = probe_direct()
        out["direct"] = d
        out["ok"] = d.get("ok", False)
    return out


def direct_reachable(timeout: float = 6.0) -> dict:
    return probe_direct(timeout=timeout)


# --------------------------------------------------------------------------- 体检
def doctor(*, root: str | None = None, online: bool = False) -> dict:
    """体检：文件 / 格式 / systemd / git / 直连（online 时才打网络）。"""
    p = paths(root)
    st = status(root)
    checks: list[dict] = []

    def add(cid: str, level: str, title: str, detail: str) -> None:
        checks.append({"id": cid, "level": level, "title": title, "detail": detail})

    if st["env_file_exists"]:
        add("env_file", "ok" if st["healthy"] else "bad", "environment.d 文件",
            p["env_file"])
    else:
        add("env_file", "warn", "environment.d 文件", "不存在（当前是直连）")
    if st["env_file_exists"] and st["env_file_has_export"]:
        add("env_export", "bad", "environment.d 带 export", "这是踩过的坑：systemd 不认 export")
    elif st["env_file_exists"]:
        add("env_export", "ok", "environment.d 无 export", "格式正确")
    if st["profile_file_exists"]:
        add("profile_file", "ok" if st["profile_ok"] else "bad", "profile.d 文件",
            p["profile_file"])
    else:
        add("profile_file", "warn", "profile.d 文件", "不存在（登录 shell 不生效）")
    for prob in st["problems"]:
        add("problem", "bad", "文件问题", prob)
    add("systemd_env", "warn" if st["systemd_env_present"] else "ok", "systemd 环境",
        "manager 环境里有代理变量" if st["systemd_env_present"] else "干净")
    add("git_proxy", "ok", "git 代理",
        st["git_proxy"] or "未配置（clone github 走直连）")
    add("forbidden", "ok", "受保护项未触碰",
        "sshd / /etc/hosts / 默认路由 / DNS 解析器 / 防火墙 一律不写")
    if online:
        d = probe_direct()
        add("direct_github", "ok" if d.get("ok") else "warn", "直连 github.com",
            d.get("detail") or "")
        if st["url"]:
            try:
                pr = probe_targets(*_split_proxy(st["url"]))
                add("proxy_github", "ok" if pr.get("ok") else "bad",
                    f"当前系统代理 {st['url']}", pr.get("detail") or "")
            except (EgressRefused, ValueError) as e:
                add("proxy_github", "bad", f"当前系统代理 {st['url']}",
                    f"地址无法解析：{e}")
    return {"checks": checks,
            "ok": not any(c["level"] == "bad" for c in checks),
            "system": st}


def _split_proxy(url: str) -> tuple[str, int, str]:
    scheme, host, port = parse_proxy_url(url)
    return host, port, scheme
