"""Client 侧：保存四合一订阅、按通道拉取、调用原生导入并原子应用。

顺序（强制）：拉取 → 格式校验 → 调用原项目校验器 → 备份 → 原子替换 → 重启 → 失败回滚。
具体的内核差异与回滚由 ``client_apply.ClientApplier`` 负责；本模块只管
「订阅地址 / 网络拉取 / 结果落库 / 出口选择」。
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field

from . import egress
from .config import CONFIG

SETTINGS_KEY = "client.subscription"
KERNELS = ("xray", "mihomo", "sing-box", "hysteria2")

#: 客户端各内核的安装/配置位置（用于 ClientApplier）
CLIENT_PATHS: dict[str, dict] = {
    "xray": {"install_dir": "/root/catmi/xray", "config": "/root/catmi/xray/conf",
             "unit": "xrayls.service"},
    "mihomo": {"install_dir": "/root/catmi/mihomo-client",
               "config": "/root/catmi/mihomo-client/config.yaml",
               "unit": "mihomo-client.service"},
    "sing-box": {"install_dir": "/opt/sb-client", "config": "/opt/sb-client/conf",
                 "unit": "sb-client.service"},
    "hysteria2": {"install_dir": "/root/catmi/hy2_client",
                  "config": "/root/catmi/hy2_client/current.yaml",
                  "nodes_dir": "/root/catmi/hy2_client/nodes",
                  "unit": "hysteria-client.service"},
}


# --------------------------------------------------------------------------- 数据模型
@dataclass
class SubConfig:
    url: str = ""
    pin_sha256: str = ""        # 信任的证书指纹（TOFU，保存后按指纹校验）
    insecure: bool = False      # 明确放弃校验（用户显式确认，UI 会警告）
    via_proxy: str = "auto"     # auto=优先走本地代理端口；off=直连；require=只走代理
    token: str = ""
    label: str = ""
    saved_at: float | None = None
    last_sync: float | None = None
    last_result: str = ""
    last_kernels: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        masked = ""
        if self.url:
            head = self.url.rsplit("/", 1)[0]
            masked = head + "/" + (self.token[:6] + "…" if self.token else "")
        return {"configured": bool(self.url), "url_masked": masked,
                "pin_sha256": self.pin_sha256, "insecure": self.insecure,
                "via_proxy": self.via_proxy,
                "label": self.label, "saved_at": self.saved_at,
                "last_sync": self.last_sync, "last_result": self.last_result,
                "last_kernels": self.last_kernels}


# --------------------------------------------------------------------------- 持久化
def load(db) -> SubConfig:
    row = db.q1("SELECT value FROM settings WHERE key=?", (SETTINGS_KEY,))
    cfg = SubConfig()
    if row and row["value"]:
        try:
            d = json.loads(row["value"])
            cfg.url = d.get("url", "")
            cfg.token = d.get("token", "")
            cfg.label = d.get("label", "")
            cfg.saved_at = d.get("saved_at")
            cfg.last_sync = d.get("last_sync")
            cfg.last_result = d.get("last_result", "")
            cfg.last_kernels = d.get("last_kernels") or []
            cfg.pin_sha256 = d.get("pin_sha256", "") or ""
            cfg.insecure = bool(d.get("insecure") or False)
            cfg.via_proxy = d.get("via_proxy", "auto") or "auto"
        except ValueError:
            pass
    return cfg


def save(db, cfg: SubConfig) -> None:
    payload = json.dumps(cfg.__dict__, ensure_ascii=False)
    if db.q1("SELECT 1 FROM settings WHERE key=?", (SETTINGS_KEY,)):
        db.execute("UPDATE settings SET value=? WHERE key=?", (payload, SETTINGS_KEY))
    else:
        db.insert("settings", {"key": SETTINGS_KEY, "value": payload})


def parse_url(url: str) -> tuple[str, str]:
    """把主链接拆成 (base, token)。base 是 ``.../sub``，token 是最后一段。"""
    u = (url or "").strip()
    if not u:
        raise ValueError("订阅地址不能为空")
    if not u.startswith(("http://", "https://")):
        raise ValueError("订阅地址必须以 http:// 或 https:// 开头")
    parsed = urllib.parse.urlsplit(u)
    parts = [p for p in parsed.path.split("/") if p]
    if len(parts) < 2 or parts[-2] != "sub":
        raise ValueError("订阅地址格式应为 .../sub/<token>")
    token = parts[-1]
    base = urllib.parse.urlunsplit(
        (parsed.scheme, parsed.netloc, "/" + "/".join(parts[:-2] + ["sub"]), "", ""))
    return base.rstrip("/"), token


# --------------------------------------------------------------------------- 网络
class CertUntrusted(Exception):
    """服务端证书无法用系统 CA 校验（典型：自签、内网 IP）。"""

    def __init__(self, fingerprint: str, subject: str, url: str):
        self.fingerprint = fingerprint
        self.subject = subject
        self.url = url
        super().__init__(
            "服务端证书不受信任（通常是自签证书）。"
            f"证书指纹 SHA-256：{fingerprint}。"
            "确认这是你的服务器后，保存该指纹即可安全连接。")


class NetworkError(Exception):
    """网络层失败（超时 / 握手失败 / DNS），带可读原因。"""


def _ssl_ctx():
    import ssl
    return ssl.create_default_context()


def _peer_fingerprint(host: str, port: int, timeout: float,
                      attempts: int = 4,
                      proxy: tuple[str, int] | None = None) -> tuple[str, str]:
    last: Exception | None = None
    for i in range(max(1, attempts)):
        try:
            return _peer_fingerprint_once(host, port, timeout, proxy=proxy)
        except NetworkError as e:
            last = e
            if i + 1 < attempts:
                time.sleep(0.6 * (i + 1))
    assert last is not None
    raise NetworkError(f"{last}（已重试 {attempts} 次）")


def _peer_fingerprint_once(host: str, port: int, timeout: float,
                           proxy: tuple[str, int] | None = None) -> tuple[str, str]:
    """用不校验的方式抓一份证书，返回 (sha256 指纹, 主题)。仅用于展示与 TOFU 记录。"""
    import hashlib
    import ssl as _ssl
    ctx = _ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = _ssl.CERT_NONE
    try:
        if proxy:
            phost, pport = proxy
            raw = socket.create_connection((phost, pport), timeout=timeout)
            req = (f"CONNECT {host}:{port} HTTP/1.1\r\nHost: {host}:{port}\r\n\r\n").encode()
            raw.sendall(req)
            buf = b""
            while b"\r\n\r\n" not in buf:
                chunk = raw.recv(256)
                if not chunk:
                    raise OSError("代理在 CONNECT 阶段关闭了连接")
                buf += chunk
            if b" 200" not in buf.split(b"\r\n", 1)[0]:
                raise OSError(f"代理拒绝了 CONNECT：{buf.split(chr(13).encode())[0][:80]!r}")
        else:
            raw = socket.create_connection((host, port), timeout=timeout)
        with raw:
            with ctx.wrap_socket(raw, server_hostname=host) as ss:
                der = ss.getpeercert(binary_form=True) or b""
                subject = ""
                for rdn in (ss.getpeercert() or {}).get("subject", ()):
                    for k, v in rdn:
                        if k == "commonName":
                            subject = v
    except (OSError, _ssl.SSLError) as e:
        raise NetworkError(f"无法获取服务端证书：{e}")
    fp = hashlib.sha256(der).hexdigest() if der else ""
    if not fp:
        raise NetworkError("服务端没有返回证书")
    return fp, subject


def _request(url: str, *, headers: dict | None = None, timeout: float = 20.0,
             pin: str = "", insecure: bool = False,
             attempts: int = 4,
             proxy: tuple[str, int] | None = None) -> tuple[int, bytes, dict]:
    """带重试的请求。

    实测（CC → RN 公网）：TLS 握手成功率约 40%，与 TLS 版本无关，属链路抖动。
    因此这里对网络类失败做有限重试；证书问题**不重试**（重试也不会变好）。
    """
    last: Exception | None = None
    for i in range(max(1, attempts)):
        try:
            return _request_once(url, headers=headers, timeout=timeout,
                                 pin=pin, insecure=insecure, proxy=proxy)
        except CertUntrusted:
            raise
        except NetworkError as e:
            last = e
            if i + 1 < attempts:
                time.sleep(0.6 * (i + 1))
    assert last is not None
    raise NetworkError(f"{last}（已重试 {attempts} 次；该链路握手不稳定）")


def _request_once(url: str, *, headers: dict | None = None, timeout: float = 20.0,
                  pin: str = "", insecure: bool = False,
                  proxy: tuple[str, int] | None = None) -> tuple[int, bytes, dict]:
    """直接建立连接（不走 urllib），以便拿到对端证书做指纹校验。

    - 有 pin：不校验 CA，但**必须**匹配指纹（TOFU，能防中间人）
    - 无 pin 且 insecure：明确放弃校验（用户显式确认）
    - 无 pin 且不 insecure：走系统 CA 校验；失败时抛 CertUntrusted 并附指纹
    """
    import hashlib
    import hmac
    import http.client
    import ssl as _ssl

    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError("地址必须以 http:// 或 https:// 开头")
    host = parsed.hostname or ""
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    path = parsed.path or "/"
    if parsed.query:
        path += "?" + parsed.query
    hdrs = {"User-Agent": "pcc-client/0.2", **(headers or {})}

    ctx = None
    if parsed.scheme == "https":
        ctx = _ssl.create_default_context()
        if pin or insecure:
            ctx.check_hostname = False
            ctx.verify_mode = _ssl.CERT_NONE

    if proxy:
        phost, pport = proxy
        if parsed.scheme == "https":
            conn = http.client.HTTPSConnection(phost, pport, timeout=timeout, context=ctx)
            conn.set_tunnel(host, port)
        else:
            conn = http.client.HTTPConnection(phost, pport, timeout=timeout)
            path = url                                  # 明文走代理用绝对 URI
    elif parsed.scheme == "http":
        conn = http.client.HTTPConnection(host, port, timeout=timeout)
    else:
        conn = http.client.HTTPSConnection(host, port, timeout=timeout, context=ctx)

    try:
        conn.connect()
    except _ssl.SSLCertVerificationError:
        fp, subject = _peer_fingerprint(host, port, timeout)
        raise CertUntrusted(fp, subject, url)
    except _ssl.SSLError as e:
        raise NetworkError(f"TLS 握手失败：{e}")
    except (TimeoutError, socket.timeout):
        raise NetworkError(f"连接 {host}:{port} 超时（{timeout:.0f}s）")
    except OSError as e:
        raise NetworkError(f"无法连接 {host}:{port}：{e}")

    try:
        if parsed.scheme == "https" and conn.sock is not None:
            der = conn.sock.getpeercert(binary_form=True) or b""
            fp = hashlib.sha256(der).hexdigest() if der else ""
            if pin:
                if not hmac.compare_digest(fp, pin.lower().replace(":", "")):
                    raise CertUntrusted(fp, "", url)
        conn.request("GET", path, headers=hdrs)
        resp = conn.getresponse()
        body = resp.read()
        return int(resp.status), body, dict(resp.getheaders())
    except (TimeoutError, socket.timeout):
        raise NetworkError("服务器响应超时")
    except OSError as e:
        raise NetworkError(f"读取响应失败：{e}")
    finally:
        try:
            conn.close()
        except OSError:
            pass


def probe_cert_for(db, url: str, timeout: float = 25.0) -> dict:
    """带代理选择的探测入口。"""
    proxy = pick_local_proxy(db, load(db))
    return probe_cert(url, timeout=timeout, proxy=proxy)


def probe_cert(url: str, timeout: float = 25.0,
               proxy: tuple[str, int] | None = None) -> dict:
    """给 UI 用：探测服务端证书指纹（不改变任何信任状态）。"""
    parsed = urllib.parse.urlsplit(url)
    host = parsed.hostname or ""
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    fp, subject = _peer_fingerprint(host, port, timeout, proxy=proxy)
    return {"fingerprint": fp, "subject": subject, "host": host, "port": port}


def pick_local_proxy(db, cfg: "SubConfig | None" = None) -> tuple[str, int] | None:
    """选一个本地代理端口来拉订阅。

    为什么：客户端内核（mihomo / sing-box / xray）本身已经维持着到服务端的稳定连接，
    直连公网常因链路抖动导致 TLS 握手失败。走本机已跑起来的 HTTP 入站最稳。
    """
    mode = (cfg.via_proxy if cfg else "auto") or "auto"
    if mode == "off":
        return None
    st = egress.load_state(db)
    cand = st.candidate or {}
    if (st.choice != "direct" and (cand.get("scheme") or "") == "http"
            and cand.get("host") and cand.get("port")):
        return str(cand["host"]), int(cand["port"])
    try:
        usable, _excluded = egress.discover()
    except Exception:                        # noqa: BLE001
        return None
    https = [c for c in usable if (c.scheme or "") == "http"
             and c.host in ("127.0.0.1", "localhost", "::1")]
    if https:
        return https[0].host, int(https[0].port)
    return None


def _http_get(db, url: str, *, timeout: float = 20.0,
              headers: dict | None = None) -> tuple[int, bytes, dict]:
    """按订阅配置的信任策略拉取；未配置时走系统 CA。"""
    cfg = load(db)
    # 目标是本机地址时绝不走代理（否则会把本地请求绕进代理，既慢又可能不通）
    _host = (urllib.parse.urlsplit(url).hostname or "").lower()
    _is_local = _host in ("127.0.0.1", "localhost", "::1") or _host.startswith("127.")
    proxy = None if _is_local else pick_local_proxy(db, cfg)
    if proxy is None and (cfg.via_proxy or "auto") == "require":
        raise NetworkError("设置为「只走本地代理」，但没有发现可用的本地 HTTP 代理端口")
    try:
        return _request(url, headers=headers, timeout=max(timeout, 20.0),
                        pin=cfg.pin_sha256, insecure=cfg.insecure, proxy=proxy)
    except (CertUntrusted, NetworkError):
        raise
    except Exception:                        # noqa: BLE001
        # 兜底：走 egress opener（支持通过本地代理访问）
        opener, _st = egress.opener_for(db)  # 代理不可用会抛错，绝不静默直连
    req = urllib.request.Request(url, method="GET",
                                 headers={"User-Agent": "pcc-client/0.2", **(headers or {})})
    try:
        with opener.open(req, timeout=timeout) as r:
            return int(getattr(r, "status", 200)), r.read(), dict(r.headers)
    except urllib.error.HTTPError as e:
        return int(e.code), e.read() or b"", dict(e.headers or {})
    except urllib.error.URLError as e:
        raise NetworkError(f"拉取失败：{e.reason}")


def fetch_manifest(db, cfg: SubConfig) -> dict:
    if not cfg.url:
        raise ValueError("尚未保存订阅地址")
    code, body, _h = _http_get(db, cfg.url)
    if code == 404:
        raise ValueError("订阅不存在或已失效（404）")
    if code in (403, 410):
        raise ValueError(f"订阅不可用（HTTP {code}）：可能已禁用、撤销或过期")
    if code == 429:
        raise ValueError("订阅额度已用尽（429）")
    if code != 200:
        raise ValueError(f"拉取 manifest 失败：HTTP {code}")
    try:
        doc = json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise ValueError("manifest 不是合法 JSON")
    if "sync_ticket" not in doc:
        raise ValueError("manifest 缺少 sync_ticket")
    return doc


def fetch_channel(db, base: str, token: str, ticket: str, kernel: str) -> tuple[str, str]:
    url = f"{base}/{token}/{kernel}"
    # ticket 放 Authorization 头（用户要求，避免进查询参数被日志记录）
    code, body, headers = _http_get(db, url, headers={"Authorization": f"Bearer {ticket}"})
    if code == 401:
        raise ValueError("ticket 无效或已过期，请重新同步")
    if code == 403:
        raise ValueError("该通道不在本次订阅授权范围内")
    if code != 200:
        raise ValueError(f"拉取 {kernel} 失败：HTTP {code}")
    ctype = (headers.get("Content-Type") or "").split(";")[0].strip()
    try:
        return body.decode("utf-8"), ctype
    except UnicodeDecodeError:
        raise ValueError(f"{kernel} 内容不是 UTF-8 文本")


# --------------------------------------------------------------------------- 应用
class _Runner:
    """ClientApplier 需要的 CommandRunner（argv 数组，绝不拼 shell）。"""

    def run(self, argv: list[str], timeout: int = 60) -> tuple[int, str, str]:
        try:
            p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
            return p.returncode, p.stdout or "", p.stderr or ""
        except subprocess.TimeoutExpired:
            return 124, "", "timeout"
        except OSError as e:
            return 127, "", str(e)


def normalize_content(kernel: str, content: str) -> tuple[str, list[dict]]:
    """把服务端下发的通道内容规范成"可直接应用的原生文本"。

    实测问题：HY2 通道下发的是 JSON 信封
    ``{"format":"hy2-client-yaml","hysteria":"...","mihomo":"...","nodes":[{...}]}``，
    而应用层期望的是原生 YAML；直接丢进去会被静态校验判成"缺少 server"。
    这里解包成 hysteria 段（多节点时附带每个节点的段落）。
    """
    if kernel != "hysteria2":
        return content, []
    text = content.lstrip()
    if not text.startswith("{"):
        return content, []            # 已经是原生 YAML
    try:
        doc = json.loads(content)
    except ValueError:
        return content, []
    if not isinstance(doc, dict):
        return content, []
    nodes = doc.get("nodes") or []
    hy = doc.get("hysteria") or ""
    if not hy and nodes:
        hy = nodes[0].get("hysteria", "")
    return (hy or content), [n for n in nodes if isinstance(n, dict)]


def _applier(dry_run: bool = False):
    from .client_apply import ClientApplier
    return ClientApplier(_Runner(), CLIENT_PATHS,
                         backup_root="/var/lib/pcc-client/backups",
                         dry_run=dry_run, wait_seconds=2.0)


def sync(db, kernels: list[str], *, dry_run: bool = False) -> dict:
    """一次同步：manifest(扣 1 次额度) + 选中通道的内容拉取与应用。"""
    cfg = load(db)
    if not cfg.url:
        raise ValueError("尚未保存订阅地址")
    base, token = parse_url(cfg.url)
    wanted = [k for k in (kernels or list(KERNELS)) if k in KERNELS]
    if not wanted:
        raise ValueError("至少选择一个内核")

    started = time.time()
    manifest = fetch_manifest(db, cfg)          # 唯一扣额度的一次请求
    ticket = manifest.get("sync_ticket") or ""
    available = {k.get("id"): k for k in (manifest.get("kernels") or [])}

    results = []
    applier = None if dry_run else _applier(dry_run=False)
    for k in wanted:
        item = available.get(k) or {}
        if item and item.get("available") is False:
            results.append({"kernel": k, "ok": False, "stage": "unavailable",
                            "message": item.get("reason") or "服务端没有该通道内容"})
            continue
        try:
            content, ctype = fetch_channel(db, base, token, ticket, k)
        except ValueError as e:
            results.append({"kernel": k, "ok": False, "stage": "fetch", "message": str(e)})
            continue
        if dry_run:
            results.append({"kernel": k, "ok": True, "stage": "dry-run",
                            "message": f"将应用 {len(content)} 字节（{ctype or 'unknown'}）"})
            continue
        fmt = "yaml" if (ctype or "").endswith("yaml") or k in ("mihomo", "hysteria2") else "json"
        apply_text, nodes = normalize_content(k, content)
        if k == "hysteria2":
            results_extra = {"nodes": len(nodes)} if nodes else {}
        else:
            results_extra = {}
        r = applier.apply(k, apply_text, fmt=fmt)
        results.append({"kernel": k, "ok": r.ok, "stage": r.stage,
                        "message": r.message, "rolled_back": getattr(r, "rolled_back", False),
                        "validation": getattr(r, "validation", {})})

    cfg.last_sync = started
    cfg.last_kernels = wanted
    ok_n = sum(1 for r in results if r["ok"])
    cfg.last_result = f"{ok_n}/{len(results)} 成功"
    save(db, cfg)
    return {"ok": ok_n == len(results), "manifest": {
        "syncs_used": manifest.get("syncs_used"), "syncs_max": manifest.get("syncs_max"),
        "expires_at": manifest.get("expires_at"),
    }, "results": results, "duration": round(time.time() - started, 1)}
