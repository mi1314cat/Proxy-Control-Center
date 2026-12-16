"""Client 侧：保存四合一订阅、按通道拉取、调用原生导入并原子应用。

顺序（强制）：拉取 → 格式校验 → 调用原项目校验器 → 备份 → 原子替换 → 重启 → 失败回滚。
具体的内核差异与回滚由 ``client_apply.ClientApplier`` 负责；本模块只管
「订阅地址 / 网络拉取 / 结果落库 / 出口选择」。
"""
from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
import time
import uuid
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field

from . import atrest, egress, kernelcli, role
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


# --------------------------------------------------------------------------- 多订阅
SOURCES_KEY = "client.subscriptions"


@dataclass
class Source:
    """一台服务端的订阅来源。多个来源各自独立，互不覆盖。"""
    id: str = ""
    label: str = ""
    prefix: str = ""          # 节点名前缀（写入片段时用于去重）
    url: str = ""
    token: str = ""
    pin_sha256: str = ""
    insecure: bool = False
    via_proxy: str = "auto"
    enabled: bool = True
    saved_at: float | None = None
    last_sync: float | None = None
    last_result: str = ""
    last_kernels: list[str] = field(default_factory=list)
    #: 内核里**真实登记**的 source id，按内核各存一份。
    #: 内核在"同名/同前缀已存在"时会另起一条带数字后缀的订阅（xbd 实测：
    #: `rv263` → `rv263-2` → `rv263-3`），节点记在**带后缀**的那条里；
    #: 删除/回收必须用这个 id，否则内核回 `removed:false`
    #: （reason="source not found (idempotent)"），节点回收不了
    #: （2026-12-11 验收 ④）。
    kernel_source_id: dict = field(default_factory=dict)
    #: 首次向该内核导入**之前**客户端有几个节点（基线，按内核各存一份）。
    #: 多次导入取最小值：回收后拿它判断"节点数有没有回落到导入前的基线"。
    kernel_baseline: dict = field(default_factory=dict)

    def cfg(self) -> "SubConfig":
        return SubConfig(url=self.url, token=self.token, pin_sha256=self.pin_sha256,
                         insecure=self.insecure, via_proxy=self.via_proxy,
                         label=self.label, saved_at=self.saved_at,
                         last_sync=self.last_sync, last_result=self.last_result,
                         last_kernels=list(self.last_kernels))

    def to_dict(self) -> dict:
        head = self.url.rsplit("/", 1)[0] if self.url else ""
        masked = (head + "/" + (self.token[:6] + "…")) if self.url else ""
        return {"id": self.id, "label": self.label, "prefix": self.prefix,
                "url_masked": masked, "configured": bool(self.url),
                "pin_sha256": self.pin_sha256, "insecure": self.insecure,
                "via_proxy": self.via_proxy, "enabled": self.enabled,
                "saved_at": self.saved_at, "last_sync": self.last_sync,
                "last_result": self.last_result, "last_kernels": self.last_kernels,
                "kernel_source_id": dict(self.kernel_source_id or {}),
                "kernel_baseline": dict(self.kernel_baseline or {})}


def _id_map(raw) -> dict:
    """把落库的 dict 字段读成 `{str: str}`（坏数据一律当空，绝不抛）。"""
    if not isinstance(raw, dict):
        return {}
    return {str(k): str(v) for k, v in raw.items() if str(v or "").strip()}


def _num_map(raw) -> dict:
    """把落库的计数字段读成 `{str: int}`（坏值丢掉）。"""
    if not isinstance(raw, dict):
        return {}
    out: dict[str, int] = {}
    for k, v in raw.items():
        try:
            out[str(k)] = int(v)
        except (TypeError, ValueError):
            continue
    return out


def _new_source_id() -> str:
    return "src_" + uuid.uuid4().hex[:8]


def _read_settings_json(db, key: str):
    """Read a settings JSON value, decrypting and migrating legacy plaintext."""
    row = db.q1("SELECT value FROM settings WHERE key=?", (key,))
    if not row or not row["value"]:
        return None
    raw = row["value"]
    try:
        obj, encrypted = atrest.decode_setting(key, raw)
    except Exception as e:  # noqa: BLE001
        # 不输出密文/密钥；损坏的数据按不可用处理，不覆盖原值。
        sys.stderr.write(
            f"[pcc] settings decode failed key={key}: {type(e).__name__}\n")
        if atrest._mode() == "required":
            raise
        return None
    if not encrypted:
        # 旧明文：读取成功后立刻迁成密文；加密不可用（auto 降级）时留在原地。
        try:
            migrated = atrest.encode_setting(key, obj)
            if atrest.is_encrypted(migrated):
                db.execute("UPDATE settings SET value=? WHERE key=?",
                           (migrated, key))
        except Exception:  # noqa: BLE001 - auto 模式迁移失败不破坏读取
            if atrest._mode() == "required":
                raise
    return obj


def _write_settings_json(db, key: str, obj) -> None:
    payload = atrest.encode_setting(key, obj)
    if db.q1("SELECT 1 FROM settings WHERE key=?", (key,)):
        db.execute("UPDATE settings SET value=? WHERE key=?", (payload, key))
    else:
        db.insert("settings", {"key": key, "value": payload})


def migrate_settings(db) -> None:
    """Eagerly encrypt legacy plaintext subscription settings at startup.

    Safe to call repeatedly; only touches the two subscription keys and never
    clears a value it cannot decrypt.
    """
    for key in (SETTINGS_KEY, SOURCES_KEY):
        try:
            _read_settings_json(db, key)
        except Exception:  # noqa: BLE001
            if atrest._mode() == "required":
                raise


def load_sources(db) -> list[Source]:
    """读多订阅；老版本的单条配置会自动迁移成第一个来源。"""
    doc = _read_settings_json(db, SOURCES_KEY)
    out: list[Source] = []
    if isinstance(doc, dict):
        try:
            for d in (doc.get("sources") or []):
                out.append(Source(
                    id=d.get("id") or _new_source_id(),
                    label=d.get("label", "") or "",
                    prefix=d.get("prefix", "") or "",
                    url=d.get("url", "") or "",
                    token=d.get("token", "") or "",
                    pin_sha256=d.get("pin_sha256", "") or "",
                    insecure=bool(d.get("insecure")),
                    via_proxy=d.get("via_proxy", "auto") or "auto",
                    enabled=bool(d.get("enabled", True)),
                    saved_at=d.get("saved_at"),
                    last_sync=d.get("last_sync"),
                    last_result=d.get("last_result", "") or "",
                    last_kernels=d.get("last_kernels") or [],
                    kernel_source_id=_id_map(d.get("kernel_source_id")),
                    kernel_baseline=_num_map(d.get("kernel_baseline")),
                ))
        except Exception:  # noqa: BLE001
            pass

    if not out:
        legacy = load(db)
        if legacy.url:
            out.append(Source(id=_new_source_id(), label=legacy.label or "默认来源",
                              url=legacy.url, token=legacy.token,
                              pin_sha256=legacy.pin_sha256,
                              insecure=legacy.insecure, via_proxy=legacy.via_proxy,
                              saved_at=legacy.saved_at, last_sync=legacy.last_sync,
                              last_result=legacy.last_result,
                              last_kernels=list(legacy.last_kernels)))
            save_sources(db, out)
    return out


def save_sources(db, sources: list[Source]) -> None:
    _write_settings_json(db, SOURCES_KEY,
                         {"sources": [s.__dict__ for s in sources]})


def get_source(db, source_id: str) -> Source | None:
    for s in load_sources(db):
        if s.id == source_id:
            return s
    return None


def upsert_source(db, source: Source) -> Source:
    items = load_sources(db)
    for i, s in enumerate(items):
        if s.id == source.id:
            items[i] = source
            break
    else:
        items.append(source)
    save_sources(db, items)
    return source


def remove_source(db, source_id: str) -> bool:
    items = load_sources(db)
    left = [s for s in items if s.id != source_id]
    if len(left) == len(items):
        return False
    save_sources(db, left)
    return True


# --------------------------------------------------------------------------- 持久化
def load(db) -> SubConfig:
    cfg = SubConfig()
    d = _read_settings_json(db, SETTINGS_KEY)
    if isinstance(d, dict):
        try:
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
        except Exception:  # noqa: BLE001
            pass
    return cfg


def save(db, cfg: SubConfig) -> None:
    _write_settings_json(db, SETTINGS_KEY, cfg.__dict__)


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


def pick_local_proxies(db, cfg: "SubConfig | None" = None) -> list[tuple[str, int]]:
    """按可用性排序的本地代理候选（去重）。

    实测：同一个订阅地址，经 mihomo 7890 可能要 40s，经 sing-box 2080 只要 0.5s。
    所以不要死磕一个——按顺序切换候选，任一成功就返回。
    """
    mode = (cfg.via_proxy if cfg else "auto") or "auto"
    if mode == "off":
        return []
    out: list[tuple[str, int]] = []
    st = egress.load_state(db)
    cand = st.candidate or {}
    if (st.choice != "direct" and (cand.get("scheme") or "") == "http"
            and cand.get("host") and cand.get("port")):
        out.append((str(cand["host"]), int(cand["port"])))
    try:
        usable, _ex = egress.discover()
    except Exception:                        # noqa: BLE001
        usable = []
    for c in usable:
        if (c.scheme or "") == "http" and c.host in ("127.0.0.1", "localhost", "::1"):
            pair = (c.host, int(c.port))
            if pair not in out:
                out.append(pair)
    return out


def _http_get(db, url: str, *, timeout: float = 20.0,
              headers: dict | None = None) -> tuple[int, bytes, dict]:
    """按订阅配置的信任策略拉取；未配置时走系统 CA。"""
    cfg = load(db)
    # 目标是本机地址时绝不走代理（否则会把本地请求绕进代理，既慢又可能不通）
    _host = (urllib.parse.urlsplit(url).hostname or "").lower()
    _is_local = _host in ("127.0.0.1", "localhost", "::1") or _host.startswith("127.")
    proxies = [] if _is_local else pick_local_proxies(db, cfg)
    if not proxies and not _is_local and (cfg.via_proxy or "auto") == "require":
        raise NetworkError("设置为「只走本地代理」，但没有发现可用的本地 HTTP 代理端口")
    last: Exception | None = None
    # 依次尝试每个候选代理，最后再试直连；避免因为某一个代理慢/坏而整体失败
    for proxy in proxies:
        try:
            return _request(url, headers=headers, timeout=max(timeout, 20.0),
                            pin=cfg.pin_sha256, insecure=cfg.insecure,
                            proxy=proxy, attempts=2)
        except CertUntrusted:
            raise
        except NetworkError as e:
            last = e
    try:
        return _request(url, headers=headers, timeout=max(timeout, 20.0),
                        pin=cfg.pin_sha256, insecure=cfg.insecure, proxy=None)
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
    ``{"format":"hy2-client-json","hysteria":"...","mihomo":"...","nodes":[{...}]}``，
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


# --------------------------------------------------------------------------- CLI 通道
def cli_import_supported(kernel: str) -> bool:
    """该内核是否**既**支持 client.import、**又**声明了来源隔离。

    ★ 真机教训（2026-12-04，CC）：sing-box 的 `client.sh add` 只在
      "外部格式走格式转换器"那条支路加前缀；当喂给它的是**原生 sing-box JSON**
      （正是我们通道的格式）时，tag 原样落地。结果：从第二个服务器导入的节点
      用了和第一个服务器相同的 tag，静默覆盖 + 新增，且 PCC 自己的片段与它并存
      导致 `duplicate outbound tag` —— 直接把客户端配置搞坏。

    所以：只有内核在 capabilities 里**显式声明** `isolated: true` 才允许走 CLI。
    没有这个声明就回退到"PCC 写独立片段 + tag 去重"（那条路已验证过）。
    """
    try:
        caps = kernelcli.capabilities(kernel) or {}
    except Exception:                        # noqa: BLE001
        return False
    cmd = ((caps.get("commands") or {}).get("client.import") or {})
    if not cmd.get("supported"):
        return False
    return bool(cmd.get("isolated") is True)


def _drop_pcc_fragment(prefix: str) -> None:
    """删掉 PCC 为某来源写过的片段文件（sing-box 用）。"""
    conf_dir = FRAGMENT_SUPPORT.get("sing-box", "")
    if not conf_dir or not prefix:
        return
    for name in (f"90-pcc-{prefix}.json",):
        p = os.path.join(conf_dir, name)
        try:
            if os.path.isfile(p):
                os.remove(p)
        except OSError:
            pass


def _serve_content_local(content: str, ctype: str = "application/json", *,
                         name: str = "sub", port: int = 0):
    """把已取到的内容用一次性回环 HTTP 服务供出去，返回 (url, stop())。

    为什么要这个：kctl.sh 由内核自己用 curl 拉 URL，**不认 PCC 的证书指纹**。
    服务端用自签证书时直连必然失败。PCC 已经用自己的信任链把内容取到了，
    这里就在 127.0.0.1 上开一个一次性服务，让 kctl 从本地拉——
    既绕开证书问题，也避免同一份订阅拉两次。

    name / port 只给「内核原生入口」用：
      * 原生入口按 URL 最后一段给 provider/分组命名 → name 必须是本来源的 prefix，
        否则多个来源会挤进同一个 `sub.yaml`；
      * port 固定可让 URL 在重复同步时保持稳定 → xray 的台账按 URL 去重，
        端口每次都变会堆出一串 `prefix-2/-3` 组。
    默认值保持旧的 `/sub` 行为，kctl 路径不受影响。
    """
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    body = content.encode("utf-8")
    path = "/sub" if (not name or name == "sub") else "/sub/" + name

    class _H(BaseHTTPRequestHandler):
        def log_message(self, *a):   # 静默
            return
        def do_GET(self):            # noqa: N802
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except OSError:
                pass

    srv = ThreadingHTTPServer(("127.0.0.1", int(port or 0)), _H)
    srv.daemon_threads = True
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    sport = srv.server_address[1]

    def stop():
        try:
            srv.shutdown()
        except Exception:            # noqa: BLE001
            pass
        try:
            t.join(timeout=1.0)
        except Exception:            # noqa: BLE001
            pass
        try:
            srv.server_close()
        except Exception:            # noqa: BLE001
            pass

    return f"http://127.0.0.1:{sport}{path}", stop


def _apply_via_cli(source: "Source", kernel: str, content: str = "",
                   ctype: str = "application/json", siblings=None) -> dict:
    """经内核自己的 kctl.sh 导入（**PCC 不再碰内核配置文件**）。

    导入前先对齐 source id（见 `_align_import_prefix`）：
      * 本来源以前登记过（含旧版本留下的 `prefix-2/-3`）→ 先清空再导入，
        内核才会把同一个不带后缀的前缀重新登记回来（id 稳定、不再增生）；
      * 前缀属于**别的** PCC 来源 → 改用 `pcc-<source.id>`，从根上避开撞名。
    导入后再回读 `client list`，把内核**实际**登记的 id 记到 source 上
    （`kernel_source_id`），删除/回收都改用它。
    """
    align = _align_import_prefix(kernel, source, siblings)
    prefix = align["prefix"]
    # 防御：走 CLI 前后都清掉 PCC 自己写过的同名片段，避免和内核产物并存
    _drop_pcc_fragment(prefix)
    reset = list(align.get("reset") or [])
    reset_error = ""
    for old_id in reset:
        try:
            kernelcli.call(kernel, "client", "remove", "--source-id", old_id, timeout=60)
        except kernelcli.CliError as e:
            reset_error = f"清理旧登记 {old_id} 失败：{e.code}: {e.message}"
    url = source.url
    stop = None
    if content:
        # 用自己的信任链已取到内容 → 用回环中继喂给内核 CLI（绕开自签证书 + 不重复拉取）
        try:
            url, stop = _serve_content_local(content, ctype)
        except OSError:
            url = source.url          # 起不来就退回直连
    try:
        d = kernelcli.call(kernel, "client", "import",
                           "--url", url,
                           "--source-id", prefix,
                           timeout=240)
        body = d.get("data") or {}
        before = body.get("node_count_before")
        after = body.get("node_count_after")
        if isinstance(before, int):
            _record_baseline(source, kernel, before)
        # 回读真实 source id（内核在撞名时会另起 prefix-2/-3，节点记在那条里）
        rb = _readback_source_id(kernel, prefix)
        actual = rb.get("source_id") or prefix
        _record_kernel_source_id(source, kernel, actual)
        detail = dict(body)
        detail.update({"kernel_source_id": actual, "source_id_readback": rb,
                       "prefix_used": prefix,
                       "prefix_aligned": bool(align.get("switched")),
                       "reset_before_import": reset, "reset_error": reset_error})
        message = (f"经 kctl.sh 导入（prefix={prefix}，"
                   f"节点 {before if before is not None else '?'}→"
                   f"{after if after is not None else '?'}）")
        if actual != prefix:
            message += f"；内核实际登记为 {actual}（已记下，删除/回收用它）"
        if align.get("switched"):
            message += f"；{align.get('reason') or '前缀已改用稳定值'}"
        if reset_error:
            message += f"；{reset_error}"
        out = {
            "ok": True, "stage": "done", "via": "cli",
            "message": message,
            "detail": detail,
        }
        # 内核报成功但节点数没增长：可能是"全部条目被跳过"，必须让调用方看见，
        # 否则表现就是"同步成功但没有任何节点"。
        try:
            if isinstance(before, int) and isinstance(after, int) and after < before:
                out["warning"] = (f"内核报告成功，但节点数**减少**了（{before}→{after}）；"
                                  "可能覆盖了同名节点，请检查内核日志")
                out["message"] += " · 节点数减少"
        except Exception:  # noqa: BLE001
            pass
        return out
    except kernelcli.CliError as e:
        message = f"{e.code}: {e.message}"
        if reset:
            # 诚实提示：为了让 id 稳定，导入前已经清掉了旧登记；导入失败就要重新同步
            message += (f"（注意：导入前已清掉本来源旧登记 {', '.join(reset)}，"
                        "本次没有导入成功，请重新同步以恢复节点）")
        return {"ok": False, "stage": "cli", "via": "cli",
                "message": message, "detail": e.detail}
    finally:
        if stop:
            stop()
        _drop_pcc_fragment(prefix)


# --------------------------------------------------------------------------- 内核原生入口
#: kctl.sh 不可用时，内核**本来就有的**非交互客户端入口（阶段一审计 C 类能力）：
#:   mihomo : bash <root>/src/client.sh sub <url>      → node_add 的非交互分支
#:   xray   : <root>/bin/xbd node sub <url> <组名>     → actions.sh cmd_node_subscription
#: 这是第三优先路径（kctl → sing-box 片段 → native-cli → 明确拒绝）。
NATIVE_CLI_KERNELS = ("mihomo", "xray")
NATIVE_CLI_TIMEOUT = 240

#: 只放**客户端**安装布局。服务端根（/root/catmi/mihomo、/root/catmi/xray）
#: 绝不进候选：mihomo 的 kctl 曾因 CLIENT_ROOT 回落 ROOT，把服务端 config.yaml
#: 全量重写（V-30）。PCC 这里宁可拒绝，也不猜路径。
_NATIVE_CLIENT_ROOTS: dict[str, tuple[str, ...]] = {
    "mihomo": ("/root/catmi/mihomo-client", "/opt/mihomo-client",
               "/etc/mihomo-client"),
    "xray": ("/opt/xray-browser-dialer", "/root/catmi/xray-client"),
}


def _native_env_key(kernel: str) -> str:
    return f"PCC_KERNEL_{kernel.upper().replace('-', '_')}_DIR"


#: manifest 里各内核「服务端 / 客户端」安装目录的口径（真源）。
#: 有 manifest 就以它为准；读不到才退回结构判据。
_MANIFEST_ROLE_DIRS: dict[str, dict[str, str]] = {
    "mihomo": {"server": "/root/catmi/mihomo", "client": "/root/catmi/mihomo-client"},
    "xray": {"server": "/root/catmi/xray", "client": "/opt/xray-browser-dialer"},
}


def _manifest_role_dirs(kernel: str) -> dict[str, str]:
    """读 manifest 里该内核两种角色的 install_dir → {server, client}。"""
    out = dict(_MANIFEST_ROLE_DIRS.get(kernel) or {})
    try:
        from .config import CONFIG
        here = os.path.dirname(os.path.abspath(__file__))
        bases = [b for b in (os.environ.get("PCC_MANIFESTS", ""),
                             CONFIG.manifests_dir,
                             os.path.join(os.path.dirname(os.path.dirname(here)),
                                          "manifests")) if b]
        import json as _json
        for base in bases:
            p = os.path.join(base, "projects", f"{kernel}.json")
            if not os.path.isfile(p):
                continue
            with open(p, encoding="utf-8") as fh:
                doc = _json.load(fh)
            roles = doc.get("roles") or doc.get("project", {}).get("roles") or {}
            for role_name in ("server", "client"):
                d = ((roles.get(role_name) or {}).get("install_dir") or "").strip()
                if d:
                    out[role_name] = d
            break
    except Exception:  # noqa: BLE001 —— 读不到 manifest 就只用内置口径
        pass
    return out


def _same_dir(a: str, b: str) -> bool:
    if not a or not b:
        return False
    try:
        return os.path.realpath(a) == os.path.realpath(b)
    except OSError:
        return False


def _mihomo_client_markers(root: str) -> list[str]:
    """mihomo **客户端**专属标记（服务端根不会有这些）。

    ★ 2026-12-11 验收根因：原来的服务端判据是「有 `conf/config.d`」——
      但 `core_install.sh:655` 对**两端**都建 `conf/config.d`，于是
      `/root/catmi/mihomo-client` 被判成"服务端布局"，客户端根白白被拒。
      现在改为看客户端专属物：
        * `conf/providers/`  —— 订阅 provider（客户端拉订阅才生成）；
        * `settings.env`     —— 客户端面板写的本地端口设置（src/client.sh:21）；
        * 只有 src/client.sh 而没有 src/server.sh。
    """
    hits: list[str] = []
    if os.path.isdir(os.path.join(root, "conf", "providers")):
        hits.append("conf/providers")
    if os.path.isfile(os.path.join(root, "settings.env")):
        hits.append("settings.env")
    cli = os.path.isfile(os.path.join(root, "src", "client.sh"))
    srv = os.path.isfile(os.path.join(root, "src", "server.sh"))
    if cli and not srv:
        hits.append("src/client.sh(唯一面板)")
    if str(os.path.basename(root.rstrip("/"))).endswith("-client"):
        hits.append("目录名 *-client")
    return hits


def _is_server_layout(kernel: str, root: str) -> bool:
    """该目录是否像**服务端**根（这正是 V-30 事故的形态）。

    判据顺序：manifest 声明的角色目录 → 客户端专属标记 → 服务端结构特征。
    客户端标记**优先**：服务端根不会有 `conf/providers` / `settings.env`。
    """
    dirs = _manifest_role_dirs(kernel)
    if _same_dir(root, dirs.get("client", "")) and not _same_dir(root, dirs.get("server", "")):
        return False
    if _same_dir(root, dirs.get("server", "")):
        return True
    if kernel == "mihomo":
        if _mihomo_client_markers(root):
            return False
        return (os.path.isfile(os.path.join(root, "src", "server.sh"))
                or os.path.isdir(os.path.join(root, "conf", "config.d"))
                or os.path.isdir(os.path.join(root, "listeners"))
                or os.path.isdir(os.path.join(root, "out", "share")))
    if kernel == "xray":
        return (os.path.isfile(os.path.join(root, "xrayls"))
                or os.path.isfile(os.path.join(root, "bin", "xray_install.sh")))
    return False


def _native_layout_ok(kernel: str, root: str) -> bool:
    """严格客户端布局判定：缺一不可，且服务端布局一律不认。"""
    if not root or not os.path.isdir(root):
        return False
    if _is_server_layout(kernel, root):
        return False
    if kernel == "mihomo":
        return (os.path.isfile(os.path.join(root, "src", "client.sh"))
                and os.path.isdir(os.path.join(root, "conf")))
    if kernel == "xray":
        xbd = os.path.join(root, "bin", "xbd")
        return (os.path.isfile(xbd) and os.access(xbd, os.X_OK)
                and (os.path.isdir(os.path.join(root, "runtime"))
                     or os.path.isdir(os.path.join(root, "nodes"))))
    return False


def _native_layout_gap(kernel: str, root: str) -> dict:
    """客户端根**认了**但入口还缺什么 → {recognized, missing}（给拒绝原因用）。

    只说"不是客户端布局"是不够的：验收现场用户拿到的是一句"只找到服务端布局"，
    而这台机器上那个目录其实就是客户端根。分清"根错了"和"根对了但缺文件"，
    用户才知道下一步该做什么。
    """
    if not root or not os.path.isdir(root):
        return {"recognized": False, "missing": []}
    if _is_server_layout(kernel, root):
        return {"recognized": False, "missing": []}
    if kernel == "mihomo":
        missing = []
        if not os.path.isfile(os.path.join(root, "src", "client.sh")):
            missing.append("src/client.sh")
        if not os.path.isdir(os.path.join(root, "conf")):
            missing.append("conf/")
        markers = _mihomo_client_markers(root)
        # 只有"确实是客户端根"（有客户端专属标记 / 入口齐）才说"缺文件"；
        # 一个空目录不能被说成"客户端根缺文件"，那会把用户指错方向。
        return {"recognized": bool(markers) or not missing, "missing": missing,
                "markers": markers}
    if kernel == "xray":
        missing = []
        xbd = os.path.join(root, "bin", "xbd")
        if not (os.path.isfile(xbd) and os.access(xbd, os.X_OK)):
            missing.append("bin/xbd(可执行)")
        if not (os.path.isdir(os.path.join(root, "runtime"))
                or os.path.isdir(os.path.join(root, "nodes"))):
            missing.append("runtime/ 或 nodes/")
        return {"recognized": True, "missing": missing}
    return {"recognized": False, "missing": []}


def _native_probe(kernel: str) -> tuple[str, str]:
    """找显式客户端根，返回 (root, 拒绝原因)。找不到或像服务端都返回空 root。"""
    if kernel not in NATIVE_CLI_KERNELS:
        return "", f"{kernel} 没有已验证的内核原生非交互导入入口"
    cands: list[str] = []
    env_root = os.environ.get(_native_env_key(kernel), "")
    if env_root:
        cands.append(env_root)
    cands.extend(_NATIVE_CLIENT_ROOTS.get(kernel, ()))
    seen: list[str] = []
    server_like: list[str] = []
    gaps: list[str] = []
    for raw in cands:
        root = os.path.abspath(os.path.expanduser(raw or ""))
        if not root or not os.path.isdir(root):
            continue
        if root not in seen:
            seen.append(root)
        if _native_layout_ok(kernel, root):
            return root, ""
        if _is_server_layout(kernel, root):
            server_like.append(root)
            continue
        gap = _native_layout_gap(kernel, root)
        if gap.get("recognized"):
            gaps.append(f"{root} 缺 {' / '.join(gap.get('missing') or []) or '入口文件'}")
    if gaps:
        return "", (f"客户端根已识别但入口缺文件：{'；'.join(gaps)}"
                    "（已按客户端根处理；不会回落到内核默认/服务端根）")
    if server_like:
        return "", (f"只找到服务端布局（{server_like[0]}），不是客户端根；"
                    "拒绝把服务端配置当客户端根执行（防 V-30 配置损坏）")
    if seen:
        return "", (f"目录存在但不是 {kernel} 客户端布局（缺少入口文件或 conf/runtime）："
                    + "、".join(seen))
    return "", (f"未找到 {kernel} 客户端安装目录（已查："
                + "、".join(cands) + "）")


def native_cli_status(kernel: str) -> dict:
    """native-cli 路径的前置状态（供 UI / 日志解释「为什么走 / 不走这条路」）。"""
    root, why = _native_probe(kernel)
    try:
        current = role.current()
        role_ok = current == role.CLIENT
    except Exception:                        # noqa: BLE001
        current = "unknown"
        role_ok = False
    if not role_ok:
        why = (f"当前角色是 {current}，不是 client；订阅消费只允许在客户端执行"
               + (f"（{why}）" if why else ""))
    usable = bool(root) and role_ok
    return {"kernel": kernel, "available": usable, "root": root,
            "role": current, "role_ok": role_ok,
            "reason": "" if usable else (why or "不可用")}


def native_cli_available(kernel: str) -> bool:
    """该内核的 native-cli 路径当前是否可用（布局 + 角色）。"""
    try:
        return bool(native_cli_status(kernel).get("available"))
    except Exception:                        # noqa: BLE001
        return False


def _tail(text: str, limit: int = 400) -> str:
    """错误输出尾部（≤400 字），给用户看真实原因，不做任何改写。"""
    out = (text or "").strip()
    return out[-limit:] if out else ""


def _file_sig(path: str):
    """文件签名 (size, mtime_ns, sha256)；用于判断内核是否真的落了盘。"""
    import hashlib
    try:
        st = os.stat(path)
        if not os.path.isfile(path):
            return None
        h = ""
        if st.st_size <= 4 * 1024 * 1024:
            with open(path, "rb") as fh:
                h = hashlib.sha256(fh.read()).hexdigest()
        return (st.st_size, st.st_mtime_ns, h)
    except OSError:
        return None


def _dir_snapshot(path: str) -> dict[str, tuple]:
    """目录快照（只读状态，不解析内核配置格式）。"""
    out: dict[str, tuple] = {}
    try:
        names = sorted(os.listdir(path))
    except OSError:
        return out
    for n in names:
        p = os.path.join(path, n)
        sig = _file_sig(p)
        if sig is not None:
            out[n] = sig
    return out


def _read_json_state(path: str):
    """只读内核台账 JSON（判断成功与否，不做修复/改写）。"""
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def _ledger_entries(doc) -> list[dict]:
    """兼容两家的台账结构：mihomo 是 subscriptions[]，xray 是 subs[]。"""
    if not isinstance(doc, dict):
        return []
    for key in ("subs", "subscriptions"):
        val = doc.get(key)
        if isinstance(val, list):
            return [x for x in val if isinstance(x, dict)]
    return []


# --------------------------------------------------------------- 内核 source id 对齐
#: 背景（2026-12-11 验收 ④，现场实测）：
#:   内核按**前缀**登记订阅，同前缀再次导入时会另起一条带数字后缀的条目
#:   （xbd：`rv263` → `rv263-2` → `rv263-3`；连 sync 两次得 `rvt9` + `rvt9-2`），
#:   节点记在**带后缀**的那条里。PCC 以前导入完就忘了这件事，回收时仍拿
#:   `--source-id rv263` 去删，内核答 `removed:false, nodes_deleted:0,
#:   reason="source not found (idempotent)"`，节点留在盘上 —— 而且回执还写
#:   `ok:true / reclaimed:0`（假成功）。
#: 修法：导入后回读 `client list` 把真实 id 落库（`Source.kernel_source_id`），
#:   导入前对齐（自己复用 / 撞别人就换稳定前缀），删除时用真实 id 并如实判定。


def _kernel_list_state(kernel: str) -> dict | None:
    """读内核 `client list`：真实 source id / prefix / 节点数（只读）。

    返回 None 表示"内核不给我看"（没有 kctl.sh、命令不支持、返回形状不对）——
    调用方必须退回旧办法（按 prefix 操作），**不能**把 None 当成"没有订阅"。
    """
    try:
        doc = kernelcli.call(kernel, "client", "list", timeout=60)
    except Exception:                      # noqa: BLE001 —— 回读失败只是少一层保护
        return None
    data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
    subs = data.get("subscriptions")
    if not isinstance(subs, list):
        return None
    items: list[dict] = []
    for s in subs:
        if not isinstance(s, dict):
            continue
        sid = str(s.get("source_id") or s.get("prefix") or s.get("id") or "").strip()
        pre = str(s.get("prefix") or "").strip()
        if not sid and not pre:
            continue
        item = dict(s)
        item["source_id"] = sid or pre
        item["prefix"] = pre or sid
        items.append(item)
    count = data.get("node_count")
    try:
        count = int(count)
    except (TypeError, ValueError):
        count = None
    return {"subscriptions": items, "node_count": count}


def _kernel_node_count(kernel: str) -> int | None:
    """内核客户端当前节点数（`client list` 的 node_count）；读不到返回 None。"""
    state = _kernel_list_state(kernel)
    return None if state is None else state.get("node_count")


def _nodes_declared_of(rec: dict) -> int:
    for key in ("nodes_declared", "nodes_found"):
        try:
            return int(rec.get(key) or 0)
        except (TypeError, ValueError):
            continue
    return 0


def _same_source_family(ident: str, prefix: str) -> bool:
    """`ident` 是否属于 `prefix` 的登记族（`prefix` 或 `prefix-2/-3/...`）。"""
    ident = str(ident or "").strip()
    prefix = str(prefix or "").strip()
    if not ident or not prefix:
        return False
    if ident == prefix:
        return True
    return bool(re.fullmatch(re.escape(prefix) + r"-\d+", ident))


def _family_index(ident: str, prefix: str) -> int:
    """族内序号：`prefix`=1、`prefix-2`=2 ……（不是同族返回 0）。"""
    ident = str(ident or "").strip()
    prefix = str(prefix or "").strip()
    if not prefix:
        return 0
    if ident == prefix:
        return 1
    m = re.fullmatch(re.escape(prefix) + r"-(\d+)", ident)
    return int(m.group(1)) if m else 0


def _recorded_source_id(source: "Source", kernel: str) -> str:
    """该来源在这个内核里落库的真实 source id（没记录返回空串）。"""
    ids = getattr(source, "kernel_source_id", None)
    if not isinstance(ids, dict):
        return ""
    return str(ids.get(kernel) or ids.get("*") or "").strip()


def _record_kernel_source_id(source: "Source", kernel: str, sid: str) -> None:
    """把回读到的真实 source id 记到该 PCC source 上（供后续删除/回收）。"""
    sid = str(sid or "").strip()
    if not sid:
        return
    if not isinstance(getattr(source, "kernel_source_id", None), dict):
        source.kernel_source_id = {}
    source.kernel_source_id[kernel] = sid


def _record_baseline(source: "Source", kernel: str, count) -> None:
    """记录"导入前客户端节点数"（多次导入取最小值 = 真实基线）。"""
    try:
        count = int(count)
    except (TypeError, ValueError):
        return
    if not isinstance(getattr(source, "kernel_baseline", None), dict):
        source.kernel_baseline = {}
    cur = source.kernel_baseline.get(kernel)
    source.kernel_baseline[kernel] = count if not isinstance(cur, int) else min(cur, count)


def _baseline_of(source: "Source", kernel: str) -> int | None:
    bl = getattr(source, "kernel_baseline", None)
    if not isinstance(bl, dict):
        return None
    try:
        return int(bl.get(kernel))
    except (TypeError, ValueError):
        return None


def _stable_prefix(source: "Source") -> str:
    """撞名时用的稳定前缀：`pcc-<source.id>`。

    只在**自己的前缀已被别的 PCC 来源在内核里登记**时启用（正常来源继续用
    自己的 prefix，节点名不变），换来的是"内核不会再另起 -2/-3"。
    """
    return _safe_token_text("pcc-" + (source.id or "source"))


def _claimed_source_ids(siblings, kernel: str, *, exclude_id: str = "") -> dict:
    """其它 PCC 来源在**这个内核**里已经登记的 source id → 所属 PCC source id。"""
    out: dict[str, str] = {}
    for s in (siblings or []):
        if s is None or getattr(s, "id", "") == exclude_id:
            continue
        sid = _recorded_source_id(s, kernel)
        if sid:
            out[sid] = s.id
    return out


def _align_import_prefix(kernel: str, source: "Source", siblings=None) -> dict:
    """导入前对齐：本来源复用同一个 id；前缀属于别人就换稳定前缀。

    返回 `{prefix, wanted_prefix, readback, switched, reset, existing, reason}`：
      * `prefix`   —— 本次真正交给内核的 group/source id；
      * `reset`    —— 导入前要先删掉的本来源旧登记（不清就会另起 `-2/-3`）；
      * `switched` —— 是否因为撞名改用了 `pcc-<source.id>`。

    只有回读到内核台账（`client list`）才判断"前缀归谁"；读不到就原样用
    `source.prefix` —— 宁可维持旧行为，也不猜、更不乱删别人的订阅。
    """
    wanted = (source.prefix or "").strip() or _safe_token(source)
    info = {"prefix": wanted, "wanted_prefix": wanted, "readback": False,
            "switched": False, "reset": [], "existing": [], "reason": ""}
    state = _kernel_list_state(kernel)
    if state is None:
        return info
    info["readback"] = True
    subs = state["subscriptions"]
    others = _claimed_source_ids(siblings, kernel, exclude_id=source.id)
    mine = _recorded_source_id(source, kernel)
    synced_before = bool(mine) or (kernel in (source.last_kernels or []))

    def family_of(prefix: str) -> list[dict]:
        return [s for s in subs
                if _same_source_family(s["source_id"], prefix)
                or _same_source_family(s.get("prefix") or "", prefix)]

    family = family_of(wanted)
    info["existing"] = [s["source_id"] for s in family]
    owned = [s for s in family
             if s["source_id"] == mine
             or (s["source_id"] not in others and synced_before)]
    # 前缀本身被别的 PCC 来源登记了（哪怕我们历史上也在这个族里）→ 必须换稳定前缀，
    # 否则再导入一次只会把内核的 `-2/-3` 越堆越长，而且节点仍记不清归谁。
    if (family and not owned) or wanted in others:
        stable = _stable_prefix(source)
        fam2 = family_of(stable)
        info.update({
            "prefix": stable, "switched": True,
            "existing": [s["source_id"] for s in fam2],
            "reset": [s["source_id"] for s in fam2 if s["source_id"] not in others],
            "reason": (f"前缀 {wanted} 已被别的 PCC 来源在内核里登记"
                       f"（{', '.join(sorted(s['source_id'] for s in family))}），"
                       f"本次改用稳定前缀 {stable}，避免内核另起 -2/-3 条目"),
        })
        return info
    info["reset"] = [s["source_id"] for s in owned]
    if info["reset"]:
        info["reason"] = ("导入前先清掉本来源的旧登记（"
                          + ", ".join(info["reset"])
                          + "）：内核按前缀登记，不清就会另起 -2/-3，回收时对不上号")
    return info


def _readback_source_id(kernel: str, prefix: str) -> dict:
    """导入后回读内核里**实际**登记的 source id（可能是 `prefix-2`）。"""
    out = {"ok": False, "prefix": prefix, "source_id": "", "candidates": [],
           "reason": ""}
    state = _kernel_list_state(kernel)
    if state is None:
        out["reason"] = ("内核不提供 `client list`，回读不到真实 source id"
                         "（沿用请求的 prefix）")
        return out
    fam = [s for s in state["subscriptions"]
           if _same_source_family(s["source_id"], prefix)
           or _same_source_family(s.get("prefix") or "", prefix)]
    if not fam:
        out["reason"] = f"内核 `client list` 里没有前缀 {prefix} 的登记"
        return out
    # 优先"真的挂着节点"的那条，其次取序号最大的（内核新加的条目总是后者）
    fam.sort(key=lambda s: (1 if _nodes_declared_of(s) > 0 else 0,
                            _family_index(s["source_id"], prefix)))
    best = fam[-1]
    out.update({"ok": True, "source_id": best["source_id"],
                "candidates": [s["source_id"] for s in fam],
                "nodes_declared": _nodes_declared_of(best)})
    return out


def _native_relay_ports(name: str) -> list[int]:
    """由 prefix 派生一组稳定端口：重复同步时 URL 不变，台账才会原地更新。"""
    import zlib
    base = 24000 + (zlib.crc32((name or "pcc").encode("utf-8")) % 12000)
    return [base + i for i in range(4)]


def _serve_native_relay(name: str, content: str, ctype: str):
    """优先用稳定端口；都占用才退回随机端口（URL 变了最多多一个组，绝不写错）。"""
    last: OSError | None = None
    for port in _native_relay_ports(name):
        try:
            return _serve_content_local(content, ctype, name=name, port=port)
        except OSError as e:
            last = e
    try:
        return _serve_content_local(content, ctype, name=name)
    except OSError as e:
        raise (last or e)


def _verify_mihomo_native(root: str, prefix: str, url: str,
                          before: dict[str, tuple]) -> tuple[bool, str, list[str], bool]:
    """mihomo 成功后复核：provider 文件真的出现/更新了吗（防内核「假成功」）。"""
    providers = os.path.join(root, "conf", "providers")
    after = _dir_snapshot(providers)
    changed = sorted(n for n, sig in after.items() if before.get(n) != sig)
    ledger = _read_json_state(os.path.join(root, "subscriptions.json"))
    rec = next((s for s in _ledger_entries(ledger)
                if (s.get("url") or "").strip() == url), None)
    pname = str((rec or {}).get("prefix") or prefix)
    pfile = f"{pname}.yaml"
    ok = pfile in after and pfile in changed
    return ok, pname, changed, bool(rec)


def _verify_xray_native(root: str, url: str, sig_before):
    """xray 成功后复核：runtime/subs.json 里本次来源的组真的新增/更新了吗。"""
    ledger_path = os.path.join(root, "runtime", "subs.json")
    sig_after = _file_sig(ledger_path)
    doc = _read_json_state(ledger_path)
    rec = next((s for s in _ledger_entries(doc)
                if (s.get("url") or "").strip() == url), None)
    nodes = rec.get("nodes") if isinstance(rec, dict) else None
    nodes = nodes if isinstance(nodes, list) else []
    updated = sig_after is not None and sig_after != sig_before
    return (bool(nodes) and updated), rec, nodes


def _native_env(extra: dict[str, str]) -> dict[str, str]:
    """给内核子进程的环境：显式根/前缀 + 本机地址直连（不走内核自己配的下载代理）。

    回环中继是 127.0.0.1 地址；内核的下载通道若被设为「走本机节点」，
    curl 会把 `--proxy` 也用到 127.0.0.1 上，可能被代理自身拒绝。
    这里只对 loopback 关闭代理，不影响直连源 URL 的原有行为。
    """
    env = dict(os.environ)
    env.update(extra)
    existing = env.get("no_proxy") or env.get("NO_PROXY") or ""
    if existing.strip() == "*":
        merged = "*"          # 保留用户「全部不走代理」的语义，不拆掉通配
    else:
        merged = ",".join(p for p in (existing, "127.0.0.1", "localhost") if p)
    env["no_proxy"] = merged
    env["NO_PROXY"] = merged
    return env


def _native_mihomo_import(root: str, prefix: str, url: str, url_source: str) -> dict:
    providers = os.path.join(root, "conf", "providers")
    before = _dir_snapshot(providers)
    argv = ["bash", os.path.join(root, "src", "client.sh"), "sub", url]
    env = _native_env({
        "CLIENT_ROOT": root,
        # client.sh 实际读 CLI_ROOT；两个都给，避免版本差异下回落到内核默认根。
        "CLI_ROOT": root,
        "M_NO_SRV_DIRS": "1",
        "CLIENT_SUB_NAME": prefix,
    })
    rc, out = _run(argv, timeout=NATIVE_CLI_TIMEOUT, env=env)
    tail = _tail(out)
    detail = {"root": root, "prefix": prefix, "url_source": url_source,
              "exit": rc, "output_tail": tail}
    if rc != 0:
        return {"ok": False, "stage": "native-cli", "via": "native-cli",
                "message": f"mihomo 原生入口失败（exit={rc}）：{tail or '无输出'}",
                "detail": detail}
    ok, pname, changed, in_ledger = _verify_mihomo_native(root, prefix, url, before)
    detail.update({"provider": pname, "changed": changed[:10],
                   "ledger": in_ledger})
    if not ok:
        return {"ok": False, "stage": "verify", "via": "native-cli",
                "message": (f"mihomo 原生入口返回 0，但 provider {pname}.yaml "
                            "没有出现/更新；已拒绝判为成功"),
                "detail": detail}
    return {"ok": True, "stage": "done", "via": "native-cli",
            "message": f"经 mihomo 原生入口导入（prefix={prefix}，provider={pname}.yaml）",
            "detail": detail}


def _native_xray_import(root: str, prefix: str, url: str, url_source: str) -> dict:
    xbd = os.path.join(root, "bin", "xbd")
    ledger_path = os.path.join(root, "runtime", "subs.json")
    sig_before = _file_sig(ledger_path)
    env = _native_env({"XBD_PREFIX": root, "CLIENT_SUB_NAME": prefix})
    argv = [xbd, "node", "sub", url, prefix]
    rc, out = _run(argv, timeout=NATIVE_CLI_TIMEOUT, env=env)
    tail = _tail(out)
    detail = {"root": root, "prefix": prefix, "url_source": url_source,
              "exit": rc, "output_tail": tail}
    if rc != 0:
        return {"ok": False, "stage": "native-cli", "via": "native-cli",
                "message": f"xray 原生入口导入失败（exit={rc}）：{tail or '无输出'}",
                "detail": detail}
    apply_argv = [xbd, "apply"]
    arc, aout = _run(apply_argv, timeout=NATIVE_CLI_TIMEOUT, env=env)
    atail = _tail(aout)
    detail.update({"apply_exit": arc, "apply_output_tail": atail})
    if arc != 0:
        return {"ok": False, "stage": "native-cli", "via": "native-cli",
                "message": (f"xray 已导入节点，但 xbd apply 失败（exit={arc}）："
                            f"{atail or '无输出'}"),
                "detail": detail}
    ok, rec, nodes = _verify_xray_native(root, url, sig_before)
    detail.update({"group": (rec or {}).get("prefix", ""),
                   "group_name": (rec or {}).get("name", ""),
                   "nodes": len(nodes)})
    if not ok:
        return {"ok": False, "stage": "verify", "via": "native-cli",
                "message": ("xray 原生入口返回 0，但 runtime/subs.json 里没有"
                            "本次来源对应的节点组（或节点为空）；已拒绝判为成功"),
                "detail": detail}
    return {"ok": True, "stage": "done", "via": "native-cli",
            "message": (f"经 xray 原生入口导入（prefix={prefix}，"
                        f"分组 {(rec or {}).get('prefix', '')}，{len(nodes)} 个节点）"),
            "detail": detail}


def _apply_via_native_cli(source: "Source", kernel: str, content: str = "",
                          ctype: str = "application/json", siblings=None) -> dict:
    """第三优先：直接调用内核自带的非交互客户端入口（不经过 kctl.sh）。

    严格预检（任一不满足就拒绝，绝不猜路径、绝不回落服务端根）：
      1. 必须是 Client 角色（订阅消费本来就只发生在客户端）；
      2. 客户端根必须真实存在且是客户端布局
         （mihomo: src/client.sh + conf；xray: bin/xbd 可执行 + runtime/nodes），
         只找到服务端布局时直接拒绝（V-30 教训）；
      3. prefix 由 PCC 显式指定：source.prefix → _safe_token(source)；
         撞到别的 PCC 来源时改用稳定前缀（同 `_align_import_prefix`）；
      4. 一律 argv 数组、subprocess 不走 shell、超时 240s；
      5. 不拼任何内核配置文件，只调内核入口；成功后必须在内核自己的
         provider / 台账里复核到本次结果，否则判失败（防「假成功」）；
      6. 复核到的**真实**分组名（内核可能加成 `prefix-2`）落库到
         `kernel_source_id`，语义与 kctl 通道一致。
    """
    status = native_cli_status(kernel)
    if not status.get("available"):
        return {"ok": False, "stage": "preflight", "via": "native-cli",
                "message": status.get("reason") or "native-cli 预检未通过",
                "detail": status}
    root = str(status.get("root") or "")
    align = _align_import_prefix(kernel, source, siblings)
    prefix = align["prefix"]

    url = source.url
    url_source = "direct"
    stop = None
    if content:
        # 内容已经用 PCC 的信任链取到了：走回环中继，避免重复拉取/自签证书问题。
        try:
            url, stop = _serve_native_relay(prefix, content, ctype)
            url_source = "relay"
        except OSError:
            url = source.url          # 中继起不来就退回直连
    try:
        if kernel == "mihomo":
            r = _native_mihomo_import(root, prefix, url, url_source)
        elif kernel == "xray":
            r = _native_xray_import(root, prefix, url, url_source)
        else:
            return {"ok": False, "stage": "unsupported", "via": "native-cli",
                    "message": f"{kernel} 没有已验证的内核原生非交互导入入口"}
        if isinstance(r, dict) and r.get("ok"):
            detail = r.get("detail") if isinstance(r.get("detail"), dict) else {}
            actual = str(detail.get("group") or detail.get("provider") or "").strip()
            if actual:
                _record_kernel_source_id(source, kernel, actual)
                if actual != prefix:
                    r["message"] = (f"{r.get('message') or ''}"
                                    f"；内核实际登记为 {actual}（已记下，删除/回收用它）")
        if align.get("switched") and isinstance(r, dict) and r.get("ok"):
            r["message"] = (f"{r.get('message') or ''}；{align.get('reason') or ''}")
        return r
    finally:
        if stop:
            stop()


def _manual_remove_hint(source: "Source", kernel: str, prefix: str) -> str:
    """"内核没删到"时可照做的人工指引（客户端面板 / 命令行 / 手动删节点）。"""
    sid = _recorded_source_id(source, kernel)
    extra = f"（PCC 记录的真实 id：{sid}）" if sid and sid != prefix else ""
    return ("在 " + kernel + " 客户端面板里删掉来源 " + prefix + extra + " 导入的订阅/节点；"
            "或先查真实 id：bash kctl.sh client list --json，"
            "再执行 bash kctl.sh client remove --source-id <真实 id>；"
            "也可以直接在节点列表里删掉这些节点后重启该内核")


def remove_via_cli(source: "Source", kernel: str, *, siblings=None) -> dict:
    """经 kctl.sh 按来源删除（供回收用）—— **如实回报，不把没删到当成功**。

    要删的 id 从 `Source.kernel_source_id`（导入后回读的真实 id，可能是
    `prefix-2`）开始；先用它/没有记录就用 prefix 删一次，如果内核说
    `removed:false`（或 0 个节点），再按内核台账把同族里属于本来源的旧条目
    （`prefix` / `prefix-2` / `prefix-3`）一并清掉 —— 这正是旧版本留下的现场。

    返回 `{ok, deleted, removed, reason, hint, source_ids, nodes_before,
    nodes_after, nodes_expected, nodes_delta, verified, tried}`：
      * `ok=false` 且 `reason` 有值 = **真的没删到**，调用方必须把回执也标成
        失败并给 `hint`（人工指引），绝不能再报 `ok:true reclaimed:0`。
    """
    prefix = (source.prefix or "").strip() or _safe_token(source)
    state = _kernel_list_state(kernel)
    before = state.get("node_count") if state else None
    others = _claimed_source_ids(siblings, kernel, exclude_id=source.id)

    def attempt(sid: str) -> dict:
        try:
            d = kernelcli.call(kernel, "client", "remove",
                               "--source-id", sid, timeout=180)
        except kernelcli.CliError as e:
            return {"id": sid, "error": True, "code": e.code, "message": e.message,
                    "detail": e.detail, "removed": None, "deleted": 0,
                    "missing": 0, "reason": f"{e.code}: {e.message}"}
        data = d.get("data") if isinstance(d.get("data"), dict) else {}
        try:
            deleted = int(data.get("nodes_deleted") or 0)
        except (TypeError, ValueError):
            deleted = 0
        try:
            missing = int(data.get("nodes_missing") or 0)
        except (TypeError, ValueError):
            missing = 0
        return {"id": sid, "error": False,
                "removed": data.get("removed"),
                "deleted": deleted, "missing": missing,
                "reason": str(data.get("reason") or ""),
                "detail": data}

    # ① 先用落库的真实 id；没有记录就先用请求时用的 prefix
    mined = _recorded_source_id(source, kernel)
    first = mined or prefix
    tried: list[dict] = [attempt(first)]
    if tried[0].get("error"):
        return {"ok": False, "stage": "cli", "via": "cli", "deleted": 0,
                "removed": None, "prefix": prefix, "source_ids": [first],
                "reason": tried[0]["reason"], "hint": _manual_remove_hint(source, kernel, prefix),
                "message": f"经 kctl.sh 删除来源 {first} 失败：{tried[0]['reason']}",
                "nodes_before": before, "nodes_after": None,
                "nodes_expected": None, "nodes_delta": None, "verified": None,
                "tried": tried, "detail": tried[0].get("detail")}
    # ② 没删到 / 只删到 0 个 → 按内核台账把同族里属于本来源的其它条目也删掉
    #    （旧版本留下的 prefix-2/-3 的节点就在这些条目里）
    if state is not None:
        done = {first}
        for rec in state["subscriptions"]:
            sid = rec["source_id"]
            if sid in done or sid in others:
                continue
            if not (_same_source_family(sid, prefix)
                    or _same_source_family(sid, _stable_prefix(source))):
                continue
            done.add(sid)
            tried.append(attempt(sid))
    removed_any = any(t.get("removed") is not False for t in tried)
    deleted_total = sum(int(t.get("deleted") or 0) for t in tried)
    missing_total = sum(int(t.get("missing") or 0) for t in tried)
    after = _kernel_node_count(kernel)
    # 本次删除"应当"留下的节点数 = 删之前 - 删掉的（这是校验用的硬指标）；
    # 导入前基线只作参考 —— 同一台机器上别的来源也会加减节点，拿基线硬判会误报。
    expected_op = (before - deleted_total) if isinstance(before, int) else None
    baseline = _baseline_of(source, kernel)
    delta = ((after - expected_op) if isinstance(after, int)
             and isinstance(expected_op, int) else None)
    baseline_delta = ((after - baseline) if isinstance(after, int)
                      and isinstance(baseline, int) else None)
    base = {"via": "cli", "prefix": prefix,
            "source_ids": [t["id"] for t in tried], "tried": tried,
            "deleted": deleted_total, "removed": removed_any,
            "nodes_before": before, "nodes_after": after,
            "nodes_expected": expected_op, "nodes_delta": delta,
            "expected_baseline": baseline,
            "baseline_delta": baseline_delta}
    if not removed_any:
        detail_reason = "; ".join(
            f"{t['id']}: {t.get('reason') or 'not removed'}"
            for t in tried if t.get("removed") is False) or "source not found (idempotent)"
        return {**base, "ok": False, "stage": "not_found",
                "reason": f"内核没有找到该来源的登记（{detail_reason}）",
                "hint": _manual_remove_hint(source, kernel, prefix),
                "verified": None,
                "message": f"内核没有删除来源 {', '.join(base['source_ids'])}：{detail_reason}",
                "detail": (tried[-1] or {}).get("detail")}
    if deleted_total <= 0:
        reason = ("内核回报 removed=true，但 nodes_deleted=0"
                  f"（{missing_total} 个节点已不存在）：没有回收任何节点")
        return {**base, "ok": False, "partial": True, "stage": "empty",
                "reason": reason,
                "hint": _manual_remove_hint(source, kernel, prefix),
                "verified": None,
                "message": f"来源登记已移除，但没有删到节点：{reason}",
                "detail": (tried[-1] or {}).get("detail")}
    verified = (delta == 0) if delta is not None else None
    out = {**base, "ok": True, "stage": "done", "verified": verified,
           "message": (f"经 kctl.sh 删除来源 {', '.join(base['source_ids'])}，"
                       f"回收 {deleted_total} 个节点"),
           "detail": (tried[-1] or {}).get("detail")}
    if verified is False:
        out["ok"] = False
        out["partial"] = True
        out["reason"] = (f"节点数没有回落到基线：删除后客户端有 {after} 个节点，"
                         f"按内核回报应剩 {expected_op} 个（差 {delta}）")
        out["hint"] = _manual_remove_hint(source, kernel, prefix)
    else:
        out["reason"] = ""
    return out


def _fragment_nodes(prefix: str) -> int:
    """数 `90-pcc-<prefix>.json` 里有多少 outbounds（删之前先数，用于回执）。"""
    conf_dir = FRAGMENT_SUPPORT.get("sing-box", "")
    name = f"90-pcc-{prefix}.json"
    if not conf_dir or not prefix:
        return 0
    try:
        with open(os.path.join(conf_dir, name), "r", encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, ValueError):
        return 0
    obs = doc.get("outbounds") if isinstance(doc, dict) else None
    return len(obs) if isinstance(obs, list) else 0


def reclaim_source(db, source: "Source") -> dict:
    """删订阅来源时**回收它导入的节点**（RN 2026-12-11 最终验收 ❌-3 / C11）。

    现场：CC 上删掉临时订阅源后，已导入的 xray 节点还在（4 → 11 没回落），
    用户只能对着"空来源列表 + 11 个不知道哪来的节点"发呆。
    第二现场（RV263 ④）：内核把重复前缀登记成 `rv263-2/-3`，节点记在后缀条目里，
    而回收拿未加后缀的 `rv263` 去删 → `removed:false`，回执却写
    `ok:true / reclaimed:0`（假成功）。

    口径（每条通道都走**内核自己的**入口，不猜文件布局、不手工拼配置）：

      1. `cli_import_supported(k)` → `kctl.sh client remove --source-id <真实 id>`：
         id 取自 `Source.kernel_source_id`（导入后回读所得，可能是 `prefix-2`）；
         内核按自己 `subs.json` 里该订阅的 `nodes[]` **精确删除**并回报
         `nodes_deleted`。`removed:false` / `nodes_deleted:0` **不算成功**。
      2. `k in FRAGMENT_SUPPORT`（sing-box）→ 先数 `90-pcc-<prefix>.json` 的
         outbounds，再删掉这个分片（PCC 自己写的，删它就是回收）。
      3. 内核原生 cli 导入（mihomo/xray 的 native 路径）**没有非交互回收入口**：
         如实写进 `manual`，不假装删了。

    返回 `{ok, count, prefix, kernels:{k:详单}, manual:[...], reason,
    nodes_before, nodes_after, expected_baseline, delta, verified}`；
    `count` 就是回执里给用户看的 `reclaimed:N`。台账刷新（列表里不含它们）
    由调用方按真实清点完成 —— 见 `api_client.delete_source`。
    """
    prefix = (source.prefix or "").strip() or _safe_token(source)
    out: dict = {"ok": True, "count": 0, "prefix": prefix, "kernels": {},
                 "manual": [], "reason": "",
                 "nodes_before": None, "nodes_after": None,
                 "expected_baseline": None, "delta": None, "verified": None}
    if not prefix:
        out["ok"] = False
        out["reason"] = "该来源没有前缀，无法按来源回收（不知道哪些节点是它导入的）"
        return out
    # 只回收"这次真的同步过"的内核；从没同步过就没什么可回收的（不误删别人的节点）
    kernels = [k for k in (source.last_kernels or []) if k in KERNELS]
    if not kernels:
        out["reason"] = "该来源没有同步记录（last_kernels 为空），没有可回收的节点"
        return out
    siblings = load_sources(db) if db is not None else []
    warned: list[str] = []
    for k in kernels:
        if cli_import_supported(k):
            r = remove_via_cli(source, k, siblings=siblings)
            out["kernels"][k] = r
            # 回收数按内核真实回报的 nodes_deleted 记（即便校验没通过，删掉的也该算）
            out["count"] += int(r.get("deleted") or 0)
            if not r.get("ok"):
                entry = {
                    "kernel": k, "prefix": prefix,
                    "why": f"内核没有按来源删掉节点：{r.get('reason') or r.get('message') or '未知原因'}",
                    "hint": r.get("hint") or _manual_remove_hint(source, k, prefix),
                    "source_ids": r.get("source_ids") or [],
                }
                out["kernels"][k]["why"] = entry["why"]
                out["manual"].append(entry)
                if r.get("verified") is False:
                    warned.append(r.get("reason") or f"{k}: 节点数未回落基线")
                if not out["reason"]:
                    out["reason"] = f"{k}: {r.get('reason') or r.get('message') or ''}"
            continue
        if k in FRAGMENT_SUPPORT:
            n = _fragment_nodes(prefix)
            _drop_pcc_fragment(prefix)
            out["kernels"][k] = {"ok": True, "stage": "done", "via": "fragment",
                                 "deleted": n,
                                 "message": f"已删 PCC 分片 90-pcc-{prefix}.json"}
            out["count"] += n
            continue
        entry = {
            "kernel": k, "prefix": prefix,
            "why": (f"{k} 的原生 cli 导入没有非交互回收入口"
                    "（内核只提供导入，没有按来源删除）"),
            "hint": (f"在该内核的客户端入口删除来源 {prefix} 导入的节点，"
                     "或直接在节点列表里删掉它们"),
        }
        out["kernels"][k] = {"ok": False, "stage": "manual", "via": "none",
                             "deleted": 0, "message": entry["why"]}
        out["manual"].append(entry)
        if not out["reason"]:
            out["reason"] = f"{k}: {entry['why']}"
    out["ok"] = not out["manual"]
    # ---- 回收后校验：客户端节点数有没有回落到导入前基线（RV263 ④ 的第 4 条）
    measured = [kr for kr in out["kernels"].values()
                if isinstance(kr, dict) and isinstance(kr.get("nodes_expected"), int)]
    if measured:
        befores = [kr.get("nodes_before") for kr in measured
                   if isinstance(kr.get("nodes_before"), int)]
        afters = [kr.get("nodes_after") for kr in measured
                  if isinstance(kr.get("nodes_after"), int)]
        out["nodes_before"] = sum(befores) if befores else None
        # "期望回到的基线"：优先用导入前记下的真实基线，没有就退回"删前 - 删掉"
        out["expected_baseline"] = sum(
            int(kr["expected_baseline"]) if isinstance(kr.get("expected_baseline"), int)
            else int(kr["nodes_expected"]) for kr in measured)
        if len(afters) == len(measured):
            out["nodes_after"] = sum(afters)
            out["delta"] = out["nodes_after"] - out["expected_baseline"]
        flags = [kr.get("verified") for kr in measured]
        out["verified"] = (False if any(f is False for f in flags)
                           else True if all(f is True for f in flags) else None)
        if out["verified"] is False and out["ok"]:
            out["ok"] = False
            warned.append(
                f"节点数没有回落基线：删除后客户端 {out['nodes_after']} 个，"
                f"期望 {out['expected_baseline']} 个"
                + (f"（差 {out['delta']}）" if out.get("delta") is not None else ""))
    if warned:
        out["warnings"] = warned
        if not out["reason"]:
            out["reason"] = "；".join(warned)
    return out


#: 只有这些内核的客户端能**原生合并**分片目录（实测确认）：
#:   sing-box: `-C <dir>` 合并 conf/*.json
#:   mihomo : conf/config.yaml 单文件，没有 merge.py，不认 config.d
#:   xray   : `-config runtime/xray-client.json` 单文件，节点由 xbd 生成
FRAGMENT_SUPPORT = {"sing-box": "/opt/sb-client/conf"}


def _singbox_existing_tags(conf_dir: str, exclude: str = "") -> set[str]:
    """收集现有片段里的 tag。

    exclude：**本次要覆盖的那个片段**。必须排除，否则每次同步都会把自己上一次
    写的 tag 当成"已占用"，导致后缀越加越长（命名漂移、永远不幂等）。
    """
    tags: set[str] = set()
    try:
        names = sorted(n for n in os.listdir(conf_dir) if n.endswith(".json"))
    except OSError:
        return tags
    for n in names:
        if exclude and n == exclude:
            continue
        try:
            doc = json.load(open(os.path.join(conf_dir, n), encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for key in ("outbounds", "inbounds"):
            for item in (doc.get(key) or []):
                if isinstance(item, dict) and item.get("tag"):
                    tags.add(str(item["tag"]))
    return tags


def _dedupe_singbox_outbounds(content: str, *, conf_dir: str, prefix: str,
                              exclude: str = "") -> tuple[str, list[str]]:
    """把来源 outbounds 的 tag 去重：与现有片段/同名来源冲突时加后缀。

    只改 tag，不动其它字段；也不改 route 规则（新 tag 未被引用，属安全增量）。
    """
    try:
        doc = json.loads(content)
    except ValueError:
        return content, []
    if not isinstance(doc, dict):
        return content, []
    out = doc.get("outbounds")
    if not isinstance(out, list):
        return content, []
    used = _singbox_existing_tags(conf_dir, exclude=exclude)
    renamed: list[str] = []
    suffix = ("-" + prefix) if prefix else ""
    for item in out:
        if not isinstance(item, dict):
            continue
        tag = str(item.get("tag") or "")
        if not tag:
            continue
        new_tag = tag
        if new_tag in used and suffix:
            new_tag = tag + suffix
        n = 2
        while new_tag in used:
            new_tag = f"{tag}{suffix}-{n}"
            n += 1
        if new_tag != tag:
            renamed.append(f"{tag} → {new_tag}")
            item["tag"] = new_tag
        used.add(new_tag)
    return json.dumps(doc, ensure_ascii=False, indent=2), renamed


def _apply_singbox_fragment(source: "Source", content: str) -> dict:
    """把该来源的 outbounds 写成独立片段文件并让 sing-box 校验。

    为什么要分片：sing-box 客户端用 `-C` 合并目录，多来源各写一个文件天然隔离，
    不会像整文件替换那样把别人的节点覆盖掉。
    """
    import shutil
    conf_dir = FRAGMENT_SUPPORT["sing-box"]
    if not os.path.isdir(conf_dir):
        return {"ok": False, "stage": "preflight",
                "message": f"找不到 sing-box 客户端配置目录 {conf_dir}"}
    fname = fragment_filename(source.prefix or source.label or source.id)
    text, renamed = _dedupe_singbox_outbounds(content, conf_dir=conf_dir,
                                              prefix=source.prefix or source.id,
                                              exclude=fname)
    target = os.path.join(conf_dir, fname)
    backup = ""
    try:
        if os.path.exists(target):
            backup = target + ".pcc-bak"
            shutil.copy2(target, backup)
        tmp = target + ".pcc-tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, target)
        code, out = _run(["bash", "-lc",
                          f"cd {conf_dir} && /opt/sb-client/core/sing-box check "
                          f"-D {conf_dir} -C {conf_dir}"], timeout=30)
        if code != 0:
            if backup and os.path.exists(backup):
                os.replace(backup, target)
            else:
                try:
                    os.remove(target)
                except OSError:
                    pass
            detail = (out or "").strip()[-400:] or "无输出"
            return {"ok": False, "stage": "validate",
                    "message": f"sing-box 校验失败，已回滚：{detail[:160]}",
                    "validation": {"cmd": "sing-box check", "ok": False,
                                   "detail": detail}}
        return {"ok": True, "stage": "done",
                "message": f"已写入片段 {fname}" + (f"；tag 去重 {len(renamed)} 项" if renamed else ""),
                "fragment": target, "renamed": renamed,
                "validation": {"cmd": "sing-box check", "ok": True, "detail": (out or "")[-200:]}}
    except OSError as e:
        return {"ok": False, "stage": "write", "message": f"写入片段失败: {e}"}


def _safe_token_text(raw: str) -> str:
    """把任意标签清洗成可做文件名的一段（唯一实现）。"""
    return re.sub(r"[^A-Za-z0-9_-]", "_", str(raw or ""))[:24] or "src"


def _safe_token(source: "Source") -> str:
    raw = (source.prefix or source.label or source.id or "src")
    return _safe_token_text(raw)


def fragment_filename(prefix: str) -> str:
    """PCC 给某个来源写的 sing-box 片段文件名（`90-pcc-<token>.json`）。

    只读视图（kernel_sources）要判断「PCC 片段是否存在」，必须和写入端用同一个
    命名规则；两处各算一次一定会漂。写入端 `_apply_singbox_fragment` 也走这里。
    """
    return f"90-pcc-{_safe_token_text(prefix)}.json"


def _run(argv: list[str], timeout: int = 30, env: dict | None = None):
    """argv 数组直接执行（不经 shell）。env 只用于给内核原生入口显式传根/前缀。"""
    import subprocess
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout,
                           env=env)
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except (OSError, subprocess.SubprocessError) as e:
        return 127, str(e)


def summarize_results(src_results: list[dict], *, dry_run: bool = False) -> str:
    """把一个来源各通道的结果汇总成一句**真实**的回执。

    规则：只有全部通道都成功才叫"已同步"；部分成功/全部失败必须如实写出来。
    历史实现无条件写"已同步"，是虚假成功反馈（见 issues/verified.md）。
    现在通道有三条成功路径（kctl / 片段 / native-cli），但**回执口径不变**：
    只有 ok=True 的通道才算成功，任何被拒绝或校验失败都计入其余。
    """
    total = len(src_results)
    ok_n = sum(1 for r in src_results if r.get("ok"))
    # 「仅服务端可用」是设计口径，不是故障：从"应该被导入"的分母里扣除，
    # 但必须**看得见**（否则用户以为悄悄少了一路）。
    by_design = [r for r in src_results if r.get("by_design")]
    attempted = total - len(by_design)
    tail = (f"；{'、'.join(sorted({str(r.get('kernel')) for r in by_design}))}"
            " 仅服务端可用（未导入）") if by_design else ""
    if total == 0:
        return "无可用通道（服务端没有该内核的内容）"
    if dry_run:
        return (f"预览（{ok_n}/{total} 个通道可应用，未写入{tail}）")
    if ok_n == total:
        return f"已同步（{ok_n}/{total}）"
    if attempted and ok_n == attempted:
        return f"已同步（{ok_n}/{attempted} 个可导入通道{tail or ''}）"
    if ok_n:
        return (f"部分成功（{ok_n}/{attempted or total}，其余被拒绝或失败{tail}）")
    first = next((r.get("message") for r in src_results if r.get("message")), "全部通道失败")
    if by_design and len(by_design) == total:
        return f"没有可导入的通道{tail}：{str(first)[:80]}"
    return f"失败：{str(first)[:80]}{tail}"


def sync(db, kernels: list[str], *, dry_run: bool = False,
         source_id: str | None = None) -> dict:
    """同步：可按来源单独同步，也可全部同步。

    每个来源各自拉 manifest（各自扣 1 次额度）+ 各自应用；不同来源互不覆盖。
    单个通道的导入优先级（自高到低）：
      1. kctl.sh（内核声明 client.import 且 isolated=true）
      2. PCC 写独立片段（只有 sing-box 支持分片合并）
      3. native-cli：内核自带的非交互入口（mihomo `client.sh sub` / xray `xbd node sub`）
      4. 明确拒绝（不手工拼配置、不写单文件覆盖）
    """
    wanted = [k for k in (kernels or list(KERNELS)) if k in KERNELS]
    if not wanted:
        raise ValueError("至少选择一个内核")

    all_sources = load_sources(db)
    targets = [s for s in all_sources if s.enabled and s.url]
    if source_id:
        one = get_source(db, source_id)
        if one is None:
            raise ValueError(f"未知订阅来源: {source_id}")
        targets = [one]
    if not targets:
        raise ValueError("尚未保存任何订阅地址")

    started = time.time()
    results: list[dict] = []
    manifests: list[dict] = []
    name_map: dict[str, dict[str, list[str]]] = {}   # kernel -> name -> [sources]

    for src in targets:
        cfg = src.cfg()
        src_results: list[dict] = []

        def _append(entry: dict) -> None:
            results.append(entry)
            src_results.append(entry)

        try:
            manifest = fetch_manifest(db, cfg)
        except CertUntrusted:
            raise
        except (NetworkError, ValueError) as e:
            entry = {"kernel": "-", "source": src.label or src.id, "ok": False,
                     "stage": "manifest", "message": str(e)}
            results.append(entry)
            src_results.append(entry)
            continue
        manifests.append({"source": src.label or src.id,
                          "syncs_used": manifest.get("syncs_used"),
                          "syncs_max": manifest.get("syncs_max")})
        base, token = parse_url(src.url)
        ticket = manifest.get("sync_ticket") or ""
        available = {k.get("id"): k for k in (manifest.get("kernels") or [])}

        for k in wanted:
            item = available.get(k) or {}
            base_row = {"kernel": k, "source": src.label or src.id}
            if item and item.get("available") is False:
                _append({**base_row, "ok": False, "stage": "unavailable",
                                "message": item.get("reason") or "服务端没有该通道内容"})
                continue
            # 服务端明确声明"该通道仅服务端可用"（hy2：内核没有订阅/导入概念）：
            # 根本不尝试导入，也不把它算成"坏了" —— 回执里单列，页面同步标注。
            # 旧版服务端不带这个字段，行为保持原样（照旧尝试并在失败时如实报错）。
            ci = item.get("client_import") if isinstance(item, dict) else None
            if isinstance(ci, dict) and ci.get("supported") is False:
                why = ci.get("hint") or ci.get("reason") or ""
                _append({**base_row, "ok": False, "stage": "server_only",
                         "by_design": True,
                         "message": f"该通道仅服务端可用（不是故障）：{why}".strip()})
                continue
            try:
                content, ctype = fetch_channel(db, base, token, ticket, k)
            except ValueError as e:
                _append({**base_row, "ok": False, "stage": "fetch", "message": str(e)})
                continue

            # 名称盘点（用于冲突检测）
            for nm in _names_in(k, content):
                name_map.setdefault(k, {}).setdefault(nm, []).append(src.label or src.id)

            if dry_run:
                _append({**base_row, "ok": True, "stage": "dry-run",
                                "message": f"将应用 {len(content)} 字节（{ctype or 'unknown'}）"})
                continue

            # ① 首选：内核自己的 kctl.sh（PCC 完全不碰它的配置文件）
            if cli_import_supported(k):
                r = _apply_via_cli(src, k, content, ctype or "application/json",
                                   siblings=all_sources)
                _append({**base_row, **r})
                continue

            # ② 回退：内核支持分片合并时由 PCC 写片段（sing-box）
            if k in FRAGMENT_SUPPORT:
                if k == "sing-box":
                    r = _apply_singbox_fragment(src, content)
                    _append({**base_row, **r})
                else:
                    _append({**base_row, "ok": False, "stage": "unsupported",
                             "message": f"{k} 的分片合并路径尚未实现，已拒绝"})
                continue

            # ③ 第三优先：内核自带的非交互客户端入口（mihomo / xray）。
            #    预检不通过时 _apply_via_native_cli 会返回明确的拒绝原因，
            #    这里绝不猜路径、也不试图手工拼配置。
            if k in NATIVE_CLI_KERNELS:
                r = _apply_via_native_cli(src, k, content, ctype or "application/json",
                                          siblings=all_sources)
                _append({**base_row, **r})
                continue

            # ④ 明确拒绝：三条路都不可用时如实返回
            _append({**base_row, "ok": False, "stage": "unsupported",
                     "message": (f"{k} 没有可用的导入通道：kctl.sh 不可用、"
                                 "不支持分片合并、也没有已验证的内核原生非交互入口；"
                                 "直接写单文件配置会覆盖现有节点/规则，已拒绝")})

        src.last_sync = started
        src.last_kernels = list(wanted)
        # ★ 真实回执：不能因为"跑过一遍"就写"已同步"。
        #   历史行为是无条件写"已同步"，导致 mihomo/xray 通道全被拒绝时
        #   来源列表仍显示成功（虚假成功反馈）。
        src.last_result = summarize_results(src_results, dry_run=dry_run)
        upsert_source(db, src)

    # 冲突汇总：同一内核下跨来源重名
    conflicts = []
    for k, names in name_map.items():
        for nm, owners in names.items():
            if len(set(owners)) > 1:
                conflicts.append({"kernel": k, "name": nm, "sources": sorted(set(owners))})

    # 兼容旧契约：manifest 仍是单个对象（首个来源），多来源额外给 manifests 列表
    if not manifests:
        first_err = next((r["message"] for r in results if r.get("stage") == "manifest"), "")
        raise ValueError(first_err or "所有订阅来源都拉取失败")
    ok_n = sum(1 for r in results if r.get("ok"))
    # 「仅服务端可用」的通道是设计口径：不算失败（用户没做错什么，也没有配置被拒绝）。
    bad = [r for r in results if not r.get("ok") and not r.get("by_design")]
    return {"ok": not bad and not conflicts,
            "ok_count": ok_n,
            "server_only_count": sum(1 for r in results if r.get("by_design")),
            "manifest": manifests[0],
            "manifests": manifests,
            "results": results,
            "conflicts": conflicts,
            "duration": round(time.time() - started, 1)}


def _names_in(kernel: str, content: str) -> list[str]:
    """从通道内容里提取节点名，用于跨来源冲突检测。"""
    names: list[str] = []
    try:
        if kernel == "sing-box":
            doc = json.loads(content)
            for o in (doc.get("outbounds") or []):
                if isinstance(o, dict) and o.get("tag"):
                    names.append(str(o["tag"]))
        elif kernel == "xray":
            for line in content.splitlines():
                line = line.strip()
                if "#" in line:
                    frag = line.rsplit("#", 1)[1].strip()
                    if frag:
                        names.append(frag)
        elif kernel == "mihomo":
            for line in content.splitlines():
                m = re.match(r"\s*-?\s*name:\s*[\"']?([^\"'\n]+)", line)
                if m:
                    names.append(m.group(1).strip())
    except (ValueError, AttributeError):
        pass
    return names
