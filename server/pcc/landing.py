"""内置静态伪装页（landing）：PCC 自带的**一个**极小静态服务。

为什么要有它（用户原话）：

    "你可以写几个网页服务作为伪装，这样可以吗？它能指向我服务器的网页文件吗？"
    "如果是 Nginx 的话就算了，我本来就有 Nginx。我在想他们能不能指向本地的静态网页文件。"
    "我不能开启多个这种小服务。如果我已经有这个小服务了，我其他的伪装都可以用这个小服务。"

所以这里刻意做成**单例**：
  * 一个进程里**只有一个**静态服务，固定只听 ``127.0.0.1:<port>``（默认 18080）；
  * 多个域名 / 多个节点 / 多条隧道共用它，靠 **Host 头** 或路径前缀选页面；
  * 不给 nginx 依赖：``install.sh`` 装完就有，不需要用户再维护一套反代。

与内核的边界（★ 三个 dest 不是一回事，见 ``docs/PCC-INTEGRATION.md`` §12）：

  ==========================  ======================================  ==================
  名字                        指向                                    谁提供
  ==========================  ======================================  ==================
  Reality ``dest``/SNI        外部真实 TLS 站点（**握手伪装目标**）   内核域名池
  fallback ``dest``           **本机端口**（本服务）                  PCC landing
  Argo ingress ``service``    本机端口或静态页                        Argo 配置
  ==========================  ======================================  ==================

  ★ fallback 的 dest 必须是本机（xray 侧 ``kctl.sh`` 已加硬闸，远端域名/公网 IP
    一律 INVALID_ARGUMENT(2)）。Reality 的 dest 反过来**必须**是外部真域名 ——
    拿本地静态页给 REALITY 做 target 只会让握手直接失败，两者不要混。

安全底线（都是"拒绝"而不是"打个警告"）：
  * 只监听回环，不绑 0.0.0.0（否则等于又开了一个公网服务）；
  * 页面文件只允许单层文件名 + 白名单后缀（``.html/.htm/.css/.js/.png/.jpg/.svg/.ico``），
    任何 ``..`` / 绝对路径 / 反斜杠 / 隐藏文件一律拒；
  * 单文件 ≤ 512 KiB，整个页面目录 ≤ 20 MiB；
  * 不提供上传可执行文件、不执行任何页面内容（纯静态读文件）；
  * 没有目录列表；未匹配到页面时返回**内置默认页**（不 404，避免"这里有个空壳"）；
  * 访问日志只写 ``oplog`` 表，**不落文件**、不写访问者 URL 查询串里的敏感值（过脱敏）。
"""
from __future__ import annotations

import base64
import gzip
import hashlib
import http.client
import ipaddress
import json
import os
import re
import socket
import ssl
import threading
import time
import urllib.parse
import uuid
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from . import oplog
from . import ports as portutil
from .config import CONFIG
from .context import Ctx
from .util import ApiError, bad_request, conflict, not_found, safe_join
from .web import Request

# --------------------------------------------------------------------------- 常量
BIND_HOST = "127.0.0.1"
DEFAULT_PORT = 18080
#: 首选端口被占时，在 ``[requested, requested+PORT_FALLBACK_SPAN-1]`` 里依次
#: 尝试；整段都被占才退到系统临时端口（bind port=0）。**不是写死端口**：
#: requested 永远来自设置项 ``landing.port``（或 API 参数）。
PORT_FALLBACK_SPAN = 10
#: 首选端口重试次数/间隔（systemd 重启时旧进程/TIME_WAIT 还没放；总等待 ≈ 10s）
PREFERRED_RETRIES = 20
PREFERRED_RETRY_DELAY = 0.5
MAX_FILE_BYTES = 512 * 1024
MAX_TOTAL_BYTES = 20 * 1024 * 1024

TEXT_EXT = (".html", ".htm", ".css", ".js", ".svg")
BIN_EXT = (".png", ".jpg", ".ico")
ALLOWED_EXT = TEXT_EXT + BIN_EXT

MIME = {
    ".html": "text/html; charset=utf-8",
    ".htm": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
}

#: 页面名（单层文件名）。首字符必须是字母数字，禁止点开头（隐藏文件）。
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
#: Host 名（请求头用）：只收主机名形态，**不允许**通配符。
_HOST_RE = re.compile(r"^[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?$")
#: 规则表的键：允许多一个 ``*.`` 前缀（``*.example.com`` 匹配所有子域）。
_ROUTE_HOST_RE = re.compile(r"^(\*\.)?[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?$")

SETTING_PORT = "landing.port"
SETTING_ROUTES = "landing.routes"          # Host → 页面
SETTING_PATHS = "landing.paths"            # 路径前缀 → 页面
SETTING_PROXIES = "landing.proxies"        # 路径前缀 → 节点上游（Argo 回源用）
SETTING_AUTOSTART = "landing.autostart"

#: 路径反代的安全值（写进 ``docs/29-argo-entry.md``；改动请同步文档）
PROXY_METHODS = ("GET", "HEAD", "POST", "OPTIONS")
PROXY_SCHEMES = ("http", "https")
PROXY_CONNECT_TIMEOUT = 10.0       # 连 127.0.0.1:<节点端口> 的上限（秒）
PROXY_IDLE_TIMEOUT = 3600.0        # 建连后空闲/长连接上限，避免 _Handler.timeout=15 掐断 ws/xhttp
PROXY_MAX_BODY = 8 * 1024 * 1024   # 请求体上限（字节）；chunked 边转边数
PROXY_MAX_CONNS = 64               # 同时最多多少条代理连接；满了 503，静态页不受影响
PROXY_MAX_HEAD = 64 * 1024         # 请求/响应头上限，防头轰炸

#: 从 URL 抓网页（"资源库"的入口）：只允许 https 公网地址。
FETCH_TIMEOUT = 10.0
FETCH_MAX_REDIRECTS = 3

DEFAULT_TEMPLATE = "default.html"
#: 内置模板（来自用户自己的两份伪装页 1.HTML / 2.HTML，已去掉外部请求）。
TEMPLATE_NAMES = ("blog", "game", "default")


# --------------------------------------------------------------------------- 状态
_lock = threading.RLock()
_srv: ThreadingHTTPServer | None = None
_thread: threading.Thread | None = None
_port = 0
_db: Any = None

#: 最近一次 start 的端口事实（Web 卡片 / MCP 要能区分"你设的"和"实际听到的"）。
#:   requested     : 这次想用的端口（来自设置或 API 入参）
#:   bound         : 实际 bind 成功的端口（服务器 socket 的 server_address[1]）
#:   fallback_used : 本次不是首选即命中（等价 port_source != "settings"）
#:   occupied_by   : 首选端口的占用者（能定位时才有）
#:   port_source   : settings（首选即命中）| fallback（+1..+9）| ephemeral（系统临时端口）
#: 注意：start 成功后会按用户要求把**实际端口**写回 ``landing.port``，所以下次
#: 启动的 requested 就是这次实际用上的端口（粘住在能用的端口上）；但本次运行
#: 期间 status 仍回放"这次原本想要哪个"，面板才说得出"18080 被占、已回避"。
_port_meta: dict[str, Any] = {"requested": 0, "bound": 0, "fallback_used": False,
                              "occupied_by": None, "port_source": "settings"}

#: 运行期统计（给 Web 卡片用；进程重启归零，历史在 oplog 里）
_stats: dict[str, Any] = {"requests_total": 0, "last_request_at": 0.0,
                          "last_error": ""}

#: sha256 缓存：path -> (mtime_ns, size, hexdigest)，避免每次 status 都重算
_hash_cache: dict[str, tuple[int, int, str]] = {}

#: 路径绑定：只能单层、字母数字与 ``-_.~/``，必须 ``/`` 开头。
_PATH_RE = re.compile(r"^/[A-Za-z0-9._~/-]{0,63}$")
#: 路径反代并发闸门（静态页不受它影响）。
_proxy_slots = threading.BoundedSemaphore(PROXY_MAX_CONNS)


# --------------------------------------------------------------------------- 路径与校验
def landing_dir() -> str:
    return os.path.join(CONFIG.data_dir, "landing")


def templates_dir() -> str:
    return os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "landing_templates")


def _ensure_dir() -> str:
    d = landing_dir()
    os.makedirs(d, exist_ok=True)
    return d


def normalize_host(raw: str) -> str:
    """把 ``Host`` 头 / 用户输入收敛成裸主机名（小写、去端口、去尾点）。"""
    host = (raw or "").strip().lower()
    if not host:
        return ""
    if host.startswith("["):                       # [::1]:18080
        host = host[1:].split("]", 1)[0]
    elif host.count(":") == 1:                     # example.com:8443
        host = host.rsplit(":", 1)[0]
    host = host.rstrip(".")
    return host if _HOST_RE.match(host) else ""


_TLS_NAME_CACHE: dict = {}


def _tls_cert_default_name(cert_path: str) -> str:
    """给回源 TLS 选一个可校验的主机名：取被钉证书里具体的 SAN（或 CN）。

    不取请求 Host（Argo 下 Host 是公网域名，与节点证书无关）。通配符 SAN
    不能直接当 server_hostname；没有具体 SAN 时退回 CN；都取不到返回空，
    由调用方明确失败（通常需要在 landing.proxies 里登记 ``sni``）。
    """
    try:
        st = os.stat(cert_path)
        key = (os.path.abspath(cert_path), st.st_mtime_ns, st.st_size)
        hit = _TLS_NAME_CACHE.get(key)
        if hit is not None:
            return hit
    except OSError:
        return ""
    from . import cert_preflight
    fields = cert_preflight._parse_fields(cert_path) or {}
    picked = ""
    for s in fields.get("sans") or []:
        s = str(s).strip().lower()
        if s and "*" not in s and (cert_preflight.valid_hostname(s)
                                   or cert_preflight._is_ip(s)):
            picked = s
            break
    if not picked:
        for s in fields.get("ip_sans") or []:
            if cert_preflight._is_ip(s):
                picked = s
                break
    if not picked:
        cn = str(fields.get("cn") or "").strip().lower()
        if cn and "*" not in cn and (cert_preflight.valid_hostname(cn)
                                     or cert_preflight._is_ip(cn)):
            picked = cn
    _TLS_NAME_CACHE[key] = picked
    return picked


def normalize_route_host(raw: str) -> str:
    """规则表用的 host：与请求 Host 同规则，但允许多一个 ``*.`` 前缀。"""
    host = (raw or "").strip().lower()
    if host.startswith("*."):
        tail = normalize_host(host[2:])
        return f"*.{tail}" if tail else ""
    return normalize_host(host)


def valid_page_name(name: str) -> bool:
    """单层文件名 + 白名单后缀。任何路径成分都在这里被挡住。"""
    name = (name or "").strip()
    if not name or len(name) > 64:
        return False
    if "/" in name or "\\" in name or "\x00" in name or ".." in name:
        return False
    if name.startswith("."):
        return False
    if not _NAME_RE.match(name):
        return False
    return os.path.splitext(name)[1].lower() in ALLOWED_EXT


def _page_path(name: str) -> str:
    """安全解析页面路径：名字不合法就 400，绝不拼出目录外的路径。"""
    if not valid_page_name(name):
        raise bad_request(
            f"页面名不合法: {name!r}（只收单层文件名，后缀限 "
            f"{'/'.join(ALLOWED_EXT)}；不允许路径、'..'、隐藏文件）")
    try:
        return safe_join(_ensure_dir(), name)
    except ValueError:
        raise bad_request(f"页面名不合法: {name!r}（越出页面目录）") from None


def page_exists(name: str) -> bool:
    try:
        return os.path.isfile(_page_path(name))
    except ApiError:
        return False


def file_meta(path: str) -> dict:
    """页面的 bytes / sha256 / mtime（带缓存；页面本身 ≤512KiB，成本可控）。"""
    try:
        st = os.stat(path)
    except OSError:
        return {"bytes": 0, "size": 0, "sha256": "", "mtime": 0}
    key = os.path.abspath(path)
    with _lock:
        hit = _hash_cache.get(key)
        if hit and hit[0] == st.st_mtime_ns and hit[1] == st.st_size:
            digest = hit[2]
        else:
            digest = ""
    if not digest:
        h = hashlib.sha256()
        try:
            with open(path, "rb") as fh:
                for chunk in iter(lambda: fh.read(65536), b""):
                    h.update(chunk)
            digest = h.hexdigest()
        except OSError:
            digest = ""
        else:
            with _lock:
                _hash_cache[key] = (st.st_mtime_ns, st.st_size, digest)
    return {"bytes": int(st.st_size), "size": int(st.st_size),
            "sha256": digest, "mtime": int(st.st_mtime)}


def _flat_pages() -> list[dict]:
    d = landing_dir()
    if not os.path.isdir(d):
        return []
    out = []
    for entry in os.scandir(d):
        if not entry.is_file(follow_symlinks=False):
            continue
        if not valid_page_name(entry.name):
            continue
        meta = file_meta(entry.path)
        meta["page"] = entry.name
        out.append(meta)
    out.sort(key=lambda p: p["page"])
    return out


def _host_dirs() -> list[dict]:
    """``landing/<host>/`` 约定：不需要调 API，直接把文件丢进去也能按域名分流。"""
    d = landing_dir()
    if not os.path.isdir(d):
        return []
    out = []
    for entry in os.scandir(d):
        if not entry.is_dir(follow_symlinks=False):
            continue
        host = normalize_host(entry.name)
        if not host:
            continue
        files, total = [], 0
        for f in os.scandir(entry.path):
            if not f.is_file(follow_symlinks=False) or not valid_page_name(f.name):
                continue
            try:
                size = f.stat().st_size
            except OSError:
                continue
            meta = file_meta(f.path)
            total += int(meta["bytes"])
            meta["page"] = f.name
            files.append(meta)
        out.append({"host": host, "files": files, "bytes": total,
                    "index": any(f["page"] in ("index.html", "index.htm")
                                 for f in files)})
    out.sort(key=lambda h: h["host"])
    return out


def total_bytes() -> int:
    d = landing_dir()
    if not os.path.isdir(d):
        return 0
    total = 0
    for root, _dirs, names in os.walk(d):
        for n in names:
            try:
                total += os.path.getsize(os.path.join(root, n))
            except OSError:
                continue
    return total


def _read_setting(key: str, default: str = "", db=None) -> str:
    from .prefs import get_setting
    handle = db if db is not None else _db
    if handle is None:
        return default
    try:
        return get_setting(handle, key, default)
    except Exception:                             # noqa: BLE001
        return default


def _write_setting(key: str, value: str) -> None:
    from .prefs import set_setting
    if _db is not None:
        set_setting(_db, key, value)


def configured_port(db=None) -> int:
    raw = _read_setting(SETTING_PORT, str(DEFAULT_PORT), db=db)
    try:
        p = int(raw)
    except (TypeError, ValueError):
        p = DEFAULT_PORT
    return p if 1 <= p <= 65535 else DEFAULT_PORT


def routes(db) -> dict[str, str]:
    raw = ""
    try:
        from .prefs import get_setting
        raw = get_setting(db, SETTING_ROUTES, "") if db is not None else ""
    except Exception:                             # noqa: BLE001
        raw = ""
    try:
        doc = json.loads(raw) if raw else {}
    except ValueError:
        doc = {}
    if not isinstance(doc, dict):
        doc = {}
    clean = {}
    for k, v in doc.items():
        host = normalize_route_host(str(k))
        if host and isinstance(v, str) and valid_page_name(v):
            clean[host] = v
    return clean


def _save_routes(db, table: dict[str, str]) -> None:
    from .prefs import set_setting
    set_setting(db, SETTING_ROUTES,
                json.dumps(table, ensure_ascii=False, sort_keys=True))


def normalize_bind_path(raw: str) -> str:
    """路径绑定的键：``/promo``（前缀，含子路径）。根 ``/`` 不收（用 Host 或 index.html）。"""
    p = "/" + (raw or "").strip().strip("/")
    if p == "/":
        return ""
    if "//" in p or ".." in p or "\\" in p or "?" in p or "#" in p:
        return ""
    return p if _PATH_RE.match(p) else ""


def paths(db) -> dict[str, str]:
    raw = ""
    try:
        from .prefs import get_setting
        raw = get_setting(db, SETTING_PATHS, "") if db is not None else ""
    except Exception:                             # noqa: BLE001
        raw = ""
    try:
        doc = json.loads(raw) if raw else {}
    except ValueError:
        doc = {}
    clean = {}
    if isinstance(doc, dict):
        for k, v in doc.items():
            p = normalize_bind_path(str(k))
            if p and isinstance(v, str) and valid_page_name(v):
                clean[p] = v
    return clean


def _save_paths(db, table: dict[str, str]) -> None:
    from .prefs import set_setting
    set_setting(db, SETTING_PATHS,
                json.dumps(table, ensure_ascii=False, sort_keys=True))


def path_for(table: dict[str, str], req_path: str) -> str:
    """最长前缀匹配：``/promo`` 命中 ``/promo``、``/promo/`` 与 ``/promo/xxx``。"""
    p = (req_path or "/").rstrip("/") or "/"
    best = ""
    for prefix in table:
        q = prefix.rstrip("/")
        if p == q or p.startswith(q + "/"):
            if len(q) > len(best):
                best = q
    return table.get(best, "") if best else ""


# --------------------------------------------------------------------------- 路径反代
#: Argo 回源 = landing；只有**已登记的非根 path 前缀**才反代到节点，其余路径仍走
#: 上面的静态页逻辑。path 就是客户端入口口令：不按 Host 选路、不进 oplog 明文。
def proxy_log_path(prefix: str) -> str:
    """登记/冲突/访问日志里给 secret path 的脱敏标签（只留哈希，不留明文）。"""
    return "/~proxy/" + hashlib.sha256((prefix or "").encode("utf-8")).hexdigest()[:16]


def proxies(db) -> dict[str, dict]:
    """读 ``landing.proxies``：键是归一化后的非根 path 前缀，值是本机节点端口。"""
    raw = _read_setting(SETTING_PROXIES, "", db=db)
    try:
        doc = json.loads(raw) if raw else {}
    except ValueError:
        doc = {}
    if not isinstance(doc, dict):
        doc = {}
    clean: dict[str, dict] = {}
    for k, v in doc.items():
        p = normalize_bind_path(str(k))
        if not p or not isinstance(v, dict):
            continue
        try:
            port = int(v.get("port") or 0)
        except (TypeError, ValueError):
            continue
        scheme = str(v.get("scheme") or "http").lower()
        if scheme not in PROXY_SCHEMES or not (1 <= port <= 65535):
            continue
        clean[p] = {
            "project": str(v.get("project") or ""),
            "node": str(v.get("node") or ""),
            "host": str(v.get("host") or ""),
            "port": port,
            "scheme": scheme,
            "sni": str(v.get("sni") or ""),
            # 上游节点证书（用于 pin 信任锚）；空 = 不关闭校验，握手时按系统 CA
            # + SNI 校验，失败明确 502（不再有 CERT_NONE 兜底）。
            "tls_cert": str(v.get("tls_cert") or ""),
        }
    return clean


def _save_proxies(db, table: dict[str, dict]) -> None:
    from .prefs import set_setting
    set_setting(db, SETTING_PROXIES,
                json.dumps(table, ensure_ascii=False, sort_keys=True))


def proxy_for(db, req_path: str) -> tuple[str, dict | None]:
    """按 URL 的 path（不含 query）做最长前缀匹配；必须有路径边界。

    返回 ``(匹配到的前缀, 上游配置)``；没命中返回 ``("", None)``。
    """
    try:
        p = urllib.parse.urlsplit(req_path or "/").path or "/"
    except ValueError:
        p = req_path or "/"
    table = proxies(db)
    best = ""
    for prefix in table:
        q = prefix.rstrip("/")
        if p == q or p.startswith(q + "/"):
            if len(q) > len(best):
                best = q
    return (best, table.get(best)) if best else ("", None)


def _path_overlaps(a: str, b: str) -> bool:
    a, b = a.rstrip("/"), b.rstrip("/")
    return bool(a and b) and (a == b or a.startswith(b + "/")
                              or b.startswith(a + "/"))


def register_node_proxy(db, *, project: str, node: str, path: str, port,
                        scheme: str = "http", sni: str = "",
                        host: str = "", tls_cert: str = "") -> dict:
    """把节点的非根 path 登记到 ``landing.proxies``（唯一写入者）。

    硬拒（抛 ApiError，**不静默**）：path 为空 / 是 ``/`` / 含 ``..``；
    端口或 scheme 不合法；与已登记代理或 ``landing.paths`` 页面前缀重叠。
    错误文案只带脱敏标签，不把 secret path 写进任何日志。
    """
    p = normalize_bind_path(path)
    if not p:
        raise bad_request("节点 path 为空或是根路径 /，不能登记 landing 反代"
                          "（根路径必须留给静态伪装页）")
    try:
        port = int(port)
    except (TypeError, ValueError):
        raise bad_request("节点端口必须是整数") from None
    if not (1 <= port <= 65535):
        raise bad_request(f"节点端口必须在 1-65535: {port}")
    scheme = str(scheme or "http").lower()
    if scheme not in PROXY_SCHEMES:
        raise bad_request(f"上游 scheme 只能是 http / https: {scheme!r}")
    project = str(project or "").strip()
    node = str(node or "").strip()
    if not project or not node:
        raise bad_request("project / node 不能为空")
    label = proxy_log_path(p)
    table = proxies(db)
    for key, old in table.items():
        same = key == p and old.get("project") == project and old.get("node") == node
        if key == p and not same:
            raise conflict(
                f"路径 {label} 已登记给 {old.get('project')}:{old.get('node')}，"
                f"一条 path 只能属于一个节点",
                {"reason": "proxy_path_conflict", "path": label})
    for page_path in paths(db):
        if _path_overlaps(p, page_path):
            raise conflict(
                f"路径 {label} 与 landing 页面前缀 {page_path} 重叠 —— "
                f"页面与反代不能互相包含",
                {"reason": "page_path_conflict", "path": label,
                 "page_path": page_path})
    table[p] = {
        "project": project,
        "node": node,
        "host": str(host or "").strip().lower(),
        "port": port,
        "scheme": scheme,
        "sni": str(sni or "").strip(),
        "tls_cert": str(tls_cert or "").strip(),
    }
    _save_proxies(db, table)
    return {"ok": True, "path": p, "project": project, "node": node,
            "port": port, "scheme": scheme, "sni": table[p]["sni"],
            "tls_cert": table[p]["tls_cert"]}


def bind(db, *, page: str, host: str = "", path: str = "") -> dict:
    """把一个页面绑到 Host 或路径前缀上（同一键重复绑 = 换页，旧值回 ``replaced``）。

    ``page`` 留空 = 解绑。一个服务、多页面：换页不需要重启服务。
    """
    page = (page or "").strip()
    host = (host or "").strip()
    path = (path or "").strip()
    if bool(host) == bool(path):
        raise bad_request("host 与 path 必须且只能给一个（二选一）")
    if page:
        if not valid_page_name(page):
            raise bad_request(f"页面名不合法: {page!r}（只收单层文件名）")
        if not page_exists(page):
            raise not_found(f"页面不存在: {page}")

    if host:
        h = normalize_route_host(host)
        if not h or not _ROUTE_HOST_RE.match(h):
            raise bad_request(f"host 不合法: {host!r}（只要主机名，可带 *. 前缀）")
        table = routes(db)
        replaced = table.get(h, "")
        if page:
            table[h] = page
        else:
            table.pop(h, None)
        _save_routes(db, table)
        return {"ok": True, "page": page, "host": h, "path": "",
                "replaced": replaced, "bindings": {"hosts": table,
                                                   "paths": paths(db)}}

    p = normalize_bind_path(path)
    if not p:
        raise bad_request(f"path 不合法: {path!r}（必须 / 开头；只收字母数字与 -_.~/）")
    table = paths(db)
    replaced = table.get(p, "")
    if page:
        table[p] = page
    else:
        table.pop(p, None)
    _save_paths(db, table)
    return {"ok": True, "page": page, "host": "", "path": p,
            "replaced": replaced, "bindings": {"hosts": routes(db),
                                               "paths": table}}


def bindings(db) -> dict:
    """所有绑定（Host 与路径前缀）+ 每个页面被谁绑着。"""
    host_map, path_map = routes(db), paths(db)
    hosts_of: dict[str, list[str]] = {}
    paths_of: dict[str, list[str]] = {}
    for h, page in host_map.items():
        hosts_of.setdefault(page, []).append(h)
    for p, page in path_map.items():
        paths_of.setdefault(page, []).append(p)
    pages = []
    for meta in _flat_pages():
        name = meta["page"]
        pages.append({"page": name, "bytes": meta["bytes"],
                      "sha256": meta["sha256"],
                      "hosts": sorted(hosts_of.get(name, [])),
                      "paths": sorted(paths_of.get(name, []))})
    return {"ok": True, "hosts": host_map, "paths": path_map,
            "pages": pages}


def route_for(table: dict[str, str], host: str) -> str:
    if not host:
        return ""
    if host in table:
        return table[host]
    for key, page in table.items():
        if key.startswith("*.") and host.endswith(key[1:]):
            return page
    return ""


# --------------------------------------------------------------------------- 页面 CRUD
def list_pages(db) -> dict:
    flat = _flat_pages()
    table = routes(db)
    path_map = paths(db)
    hosts_of: dict[str, list[str]] = {}
    paths_of: dict[str, list[str]] = {}
    for host, page in table.items():
        hosts_of.setdefault(page, []).append(host)
    for prefix, page in path_map.items():
        paths_of.setdefault(page, []).append(prefix)
    for p in flat:
        p["hosts"] = sorted(hosts_of.get(p["page"], []))
        p["paths"] = sorted(paths_of.get(p["page"], []))
    # 「默认页」是**只读派生值**，不是新设置项：
    #   `_resolve()` 对没有 Host 规则的请求先看扁平 `index.html`，没有才回内置模板。
    #   工作区要把这件事说出来（用户要求"里面其实有一些伪装网页，我可以切换网页"），
    #   但**不新增可写状态**：切换默认由前端读某一页的字节、再用现有的
    #   `POST /api/landing/pages` 写成 index.html（语义不变、可回滚）。
    index_present = page_exists("index.html")
    return {
        "ok": True,
        "pages": flat,
        "host_dirs": _host_dirs(),
        "routes": table,
        "paths": path_map,
        "templates": list(TEMPLATE_NAMES),
        "default_page": DEFAULT_TEMPLATE,
        "default_effective": "index.html" if index_present else DEFAULT_TEMPLATE,
        "default_source": "page" if index_present else "builtin",
        "total_bytes": total_bytes(),
        "max_file_bytes": MAX_FILE_BYTES,
        "max_total_bytes": MAX_TOTAL_BYTES,
        "allowed_ext": list(ALLOWED_EXT),
        "dir": "landing",          # 只回相对名，不回绝对路径
    }


def _template_bytes(name: str) -> bytes:
    stem = (name or "").strip()
    if stem.endswith(tuple(ALLOWED_EXT)):
        stem = os.path.splitext(stem)[0]
    if stem not in TEMPLATE_NAMES:
        raise bad_request(
            f"未知模板: {name!r}（可用: {', '.join(TEMPLATE_NAMES)}）")
    path = os.path.join(templates_dir(), f"{stem}.html")
    if not os.path.isfile(path):
        raise ApiError(500, "template_missing",
                       f"内置模板缺失: {os.path.basename(path)}（安装不完整？）")
    with open(path, "rb") as fh:
        return fh.read()


DEFAULT_PAGE_HTML = b"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Welcome</title>
<style>body{margin:0;font-family:system-ui,-apple-system,"Segoe UI",sans-serif;
background:#f7f8fa;color:#243044;display:flex;min-height:100vh;align-items:center;
justify-content:center}main{max-width:34rem;padding:2rem}h1{font-size:1.4rem;
margin:0 0 .75rem}p{line-height:1.7;margin:.4rem 0;color:#4a5568}
footer{margin-top:2rem;font-size:.8rem;color:#8a94a6}</style></head>
<body><main><h1>Welcome</h1>
<p>This site is being set up. Please check back later.</p>
<footer>&copy; 2026</footer></main></body></html>
"""


def default_bytes() -> bytes:
    path = os.path.join(templates_dir(), DEFAULT_TEMPLATE)
    try:
        if os.path.isfile(path):
            with open(path, "rb") as fh:
                data = fh.read(MAX_FILE_BYTES + 1)
            if 0 < len(data) <= MAX_FILE_BYTES:
                return data
    except OSError:
        pass
    return DEFAULT_PAGE_HTML


def _write_page_bytes(name: str, payload: bytes) -> dict:
    """把字节原子写进 ``landing/<name>``（大小/配额在这里一次性把关）。"""
    path = _page_path(name)
    exists = os.path.isfile(path)
    if not payload:
        raise bad_request("页面内容不能为空")
    if len(payload) > MAX_FILE_BYTES:
        raise ApiError(413, "too_large",
                       f"单文件不能超过 {MAX_FILE_BYTES // 1024} KiB"
                       f"（现在 {len(payload)} 字节）",
                       {"limit": MAX_FILE_BYTES, "size": len(payload),
                        "field": "content"})
    old = 0
    if exists:
        try:
            old = os.path.getsize(path)
        except OSError:
            old = 0
    used = total_bytes()
    if used - old + len(payload) > MAX_TOTAL_BYTES:
        raise ApiError(413, "quota_exceeded",
                       f"页面总量不能超过 {MAX_TOTAL_BYTES // (1024 * 1024)} MiB",
                       {"limit": MAX_TOTAL_BYTES, "size": used})
    # 原子写：先写同目录临时文件再 rename，绝不留下半截页面给公网看
    tmp = path + ".tmp-%s" % uuid.uuid4().hex[:8]
    try:
        with open(tmp, "wb") as fh:
            fh.write(payload)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass
    return {"page": name, "created": not exists, "bytes": len(payload),
            "sha256": hashlib.sha256(payload).hexdigest()}


def create_page(db, *, name: str, content: str | None = None,
                content_b64: str | None = None, template: str | None = None,
                hosts: list[str] | None = None) -> dict:
    """新建/覆盖一个页面。``hosts`` 给了就同时更新 Host→页面 的规则表。

    覆盖语义：``name`` 已存在且既没给 content/template 时，只更新规则表。
    """
    path = _page_path(name)
    exists = os.path.isfile(path)
    payload: bytes | None = None
    if content is not None or content_b64 is not None:
        if content is not None:
            if not isinstance(content, str):
                raise bad_request("content 必须是字符串")
            payload = content.encode("utf-8")
        else:
            try:
                payload = base64.b64decode(str(content_b64), validate=True)
            except Exception:                     # noqa: BLE001
                raise bad_request("content_b64 不是合法 base64") from None
    elif template:
        payload = _template_bytes(template)
    elif not exists:
        raise bad_request("新建页面必须给 content / content_b64 / template 之一")

    written = None
    if payload is not None:
        ext = os.path.splitext(name)[1].lower()
        if ext in BIN_EXT:
            if content is not None:
                raise bad_request(f"{ext} 是二进制类型，请用 content_b64 上传")
        elif content_b64 is not None:
            try:
                payload = payload.decode("utf-8").encode("utf-8")
            except UnicodeDecodeError:
                raise bad_request(f"{ext} 是文本类型，content_b64 解出来不是 UTF-8") from None
        written = _write_page_bytes(name, payload)

    applied = sorted(_apply_hosts(db, hosts or [], name))
    meta = file_meta(path)
    return {"ok": True, "page": name, "created": not exists,
            "size": meta["bytes"], "bytes": meta["bytes"],
            "sha256": meta["sha256"], "hosts": applied}


def _apply_hosts(db, hosts: list[str], page: str) -> list[str]:
    table = routes(db)
    applied = []
    for raw in hosts:
        host = normalize_route_host(str(raw))
        if not host or not _ROUTE_HOST_RE.match(host):
            raise bad_request(f"host 不合法: {raw!r}（只要主机名，可带 *. 前缀）")
        if not page_exists(page):
            raise not_found(f"页面不存在: {page}")
        table[host] = page
        applied.append(host)
    if applied:
        _save_routes(db, table)
    return applied


def delete_page(db, name: str) -> dict:
    path = _page_path(name)
    table = routes(db)
    removed_hosts = sorted(h for h, p in table.items() if p == name)
    for host in removed_hosts:
        table.pop(host, None)
    if removed_hosts:
        _save_routes(db, table)
    pt = paths(db)
    removed_paths = sorted(p for p, page in pt.items() if page == name)
    for prefix in removed_paths:
        pt.pop(prefix, None)
    if removed_paths:
        _save_paths(db, pt)
    existed = os.path.isfile(path)
    if existed:
        try:
            os.remove(path)
        except OSError as e:
            raise ApiError(500, "delete_failed", f"删除失败: {e}") from None
    return {"ok": True, "page": name, "deleted": existed,
            "routes_removed": removed_hosts,
            "paths_removed": removed_paths}


def read_page(db, name: str) -> dict:
    """**只读**：把一个页面的原始字节读出来（面板预览 / "设为默认"复制内容用）。

    为什么需要它：landing 没有"默认页"这个可写开关（``_resolve`` 对无 Host 规则的
    请求先看扁平 ``index.html``，没有才回内置模板）。工作区里"切换默认页"的做法是
    **读这一页的字节 → 用现有 ``POST /api/landing/pages`` 写成 index.html**，
    这样不新增可写状态、语义完全不变；但前端拿不到字节就做不到，所以补这一个只读入口。

    只读保证：不写盘、不动规则表、不审计（审计只记写操作）。
    """
    path = _page_path(name)
    if not os.path.isfile(path):
        raise not_found(f"页面不存在: {name}")
    try:
        with open(path, "rb") as fh:
            payload = fh.read(MAX_FILE_BYTES + 1)
    except OSError as e:
        raise ApiError(500, "read_failed", f"读取页面失败: {e}") from None
    meta = file_meta(path)
    ext = os.path.splitext(name)[1].lower()
    doc = {"ok": True, "page": name, "bytes": len(payload),
           "sha256": meta["sha256"], "mtime": meta["mtime"],
           "mime": MIME.get(ext, "application/octet-stream"),
           "text": ext in TEXT_EXT,
           "content_b64": base64.b64encode(payload).decode("ascii")}
    if ext in TEXT_EXT:
        try:
            doc["content"] = payload.decode("utf-8")
        except UnicodeDecodeError:
            doc["content"] = ""
    return doc


def set_route(db, host: str, page: str | None) -> dict:
    host = normalize_route_host(host)
    if not host:
        raise bad_request(f"host 不合法: {host!r}")
    table = routes(db)
    if page:
        if not valid_page_name(page):
            raise bad_request(f"页面名不合法: {page!r}（只收单层文件名）")
        if not page_exists(page):
            raise not_found(f"页面不存在: {page}")
        table[host] = page
    else:
        table.pop(host, None)
    _save_routes(db, table)
    return {"ok": True, "host": host, "page": page or "", "routes": table}


# --------------------------------------------------------------------------- 从 URL 添加页面
#
# 面板上的用法："输入一个网页地址 → 点一下就变成伪装页"。
# 这是一条**服务端主动出网**的路径，所以按 SSRF 来防：
#   * 只允许 https（http/file/data/ftp 全拒）；
#   * 每一跳都重新解析 DNS，**所有**解析结果都必须是公网地址
#     （回环/私网/链路本地/保留段/CGNAT 一律 400 blocked_address）；
#   * 连接的是**已校验的那个 IP**（证书仍按域名校验），因此不会出现
#     "校验时解析到公网、连接时被 DNS 重绑定到 127.0.0.1" 的时间差；
#   * 最多 3 次重定向、总超时 10s、响应体 ≤512KiB（含 gzip 解压后）。
class _PinnedHTTPSConnection(http.client.HTTPConnection):
    """连到已校验的 IP，但 SNI/证书校验仍用域名。"""

    def __init__(self, host: str, ip: str, port: int = 443,
                 timeout: float = FETCH_TIMEOUT):
        super().__init__(host, port, timeout=timeout)
        self._ip = ip
        self._ctx = ssl.create_default_context()

    def connect(self) -> None:                    # noqa: D401
        sock = socket.create_connection((self._ip, self.port), self.timeout)
        self.sock = self._ctx.wrap_socket(sock, server_hostname=self.host)


def _public_ip_for(host: str) -> str:
    """解析域名并校验：**每一个**结果都必须是公网地址（防 SSRF / DNS 重绑定）。"""
    try:
        infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except socket.gaierror as e:
        raise ApiError(502, "dns_failed",
                       f"域名解析失败: {host}（{e.strerror or e}）") from None
    addrs = []
    for info in infos:
        try:
            addrs.append(ipaddress.ip_address(str(info[4][0]).split("%", 1)[0]))
        except ValueError:
            continue
    if not addrs:
        raise ApiError(502, "dns_failed", f"域名 {host} 没有解析到任何地址")
    for addr in addrs:
        if not addr.is_global:
            raise ApiError(400, "blocked_address",
                           f"拒绝访问非公网地址 {addr}（只允许 https 公网网页，防 SSRF）",
                           {"host": host, "address": str(addr)})
    return str(addrs[0])


def _validate_fetch_url(url: str):
    raw = (url or "").strip()
    if not raw:
        raise bad_request("url 不能为空")
    try:
        u = urllib.parse.urlsplit(raw)
    except ValueError as e:
        raise bad_request(f"URL 不合法: {e}") from None
    if u.scheme.lower() != "https":
        raise bad_request("只允许 https 公网地址（http / file / data / ftp 一律拒绝）")
    if not u.hostname:
        raise bad_request("URL 里没有主机名")
    if u.username or u.password:
        raise bad_request("URL 里不要带用户名或密码")
    try:
        port = u.port or 443
    except ValueError:
        raise bad_request("URL 里的端口不合法") from None
    if not (1 <= port <= 65535):
        raise bad_request(f"端口不合法: {port}")
    return u, port, _public_ip_for(u.hostname)


def _http_get_checked(url: str):
    """一次 GET（不跟重定向）。返回 (status, headers, body)。"""
    u, port, ip = _validate_fetch_url(url)
    conn = _PinnedHTTPSConnection(u.hostname, ip, port)
    target = u.path or "/"
    if u.query:
        target += "?" + u.query
    try:
        conn.request("GET", target, headers={
            "Host": u.hostname,
            "User-Agent": "Mozilla/5.0 (compatible; PCC-landing/1.0)",
            "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.1",
            "Accept-Encoding": "identity",
        })
        resp = conn.getresponse()
        headers = {k.lower(): v for k, v in resp.getheaders()}
        body = resp.read(MAX_FILE_BYTES + 1)
        return resp.status, headers, body
    except TimeoutError:
        raise ApiError(504, "fetch_timeout",
                       f"下载超时（{int(FETCH_TIMEOUT)}s）: {url}") from None
    except ssl.SSLError as e:
        raise ApiError(502, "tls_failed",
                       f"TLS 握手失败: {url}（{e}）") from None
    except OSError as e:
        raise ApiError(502, "fetch_failed",
                       f"连不上目标站点: {url}（{e}）") from None
    finally:
        try:
            conn.close()
        except Exception:                     # noqa: BLE001
            pass


def _decode_fetch_body(headers: dict, body: bytes, url: str) -> bytes:
    """解压（带解压上限，防 zip bomb）并做单文件大小检查。"""
    enc = (headers.get("content-encoding") or "").strip().lower()
    if enc in ("gzip", "x-gzip"):
        d = zlib.decompressobj(16 + zlib.MAX_WBITS)
    elif enc == "deflate":
        d = zlib.decompressobj()
    else:
        d = None
    if d is not None:
        try:
            body = d.decompress(body, MAX_FILE_BYTES + 1)
        except zlib.error as e:
            raise ApiError(502, "bad_encoding",
                           f"响应体的 {enc} 解压失败: {url}（{e}）") from None
    if len(body) > MAX_FILE_BYTES:
        raise ApiError(413, "too_large",
                       f"网页超过 {MAX_FILE_BYTES // 1024} KiB 上限，已放弃: {url}",
                       {"limit": MAX_FILE_BYTES, "size": len(body)})
    if not body:
        raise ApiError(502, "empty_body", f"目标返回了空响应: {url}")
    return body


def _fetch_page_name(name: str, url: str) -> str:
    """显式 ``name`` 或从 URL 派生（派生值会被清洗成合法单层文件名）。"""
    if name:
        n = (name or "").strip()
        if n != os.path.basename(n):
            raise bad_request(f"name 不合法: {name!r}（只收单层文件名）")
        if valid_page_name(n):
            return n
        if "." not in n and valid_page_name(n + ".html"):
            return n + ".html"
        raise bad_request(
            f"name 不合法: {name!r}（只收字母数字与 . _ -，后缀限 "
            f"{'/'.join(ALLOWED_EXT)}）")
    u = urllib.parse.urlsplit(url)
    base = os.path.basename((u.path or "").rstrip("/")) or (u.hostname or "")
    base = re.sub(r"[^A-Za-z0-9._-]", "-", base).strip("-.")[:48] or "page"
    if not base.lower().endswith((".html", ".htm")):
        base += ".html"
    return base


def fetch_page(db, *, url: str, name: str = "") -> dict:
    """下载一个 https 网页存成伪装页。失败一律说清原因，不假装成功。"""
    raw = (url or "").strip()
    if not raw:
        raise bad_request("url 不能为空")
    if not raw.lower().startswith("https://"):
        raise bad_request("只允许 https 公网地址（http / file / data / ftp 一律拒绝）")
    current = raw
    status = 0
    headers: dict = {}
    body = b""
    for _hop in range(FETCH_MAX_REDIRECTS + 1):
        status, headers, body = _http_get_checked(current)
        if status in (301, 302, 303, 307, 308):
            loc = (headers.get("location") or "").strip()
            if not loc:
                raise ApiError(502, "http_error",
                               f"目标返回 {status} 却没有 Location 头: {current}")
            current = urllib.parse.urljoin(current, loc)
            if not current.lower().startswith("https://"):
                raise bad_request("重定向到了非 https 地址，拒绝（防降级/SSRF）")
            continue
        break
    else:
        raise ApiError(400, "too_many_redirects",
                       f"重定向超过 {FETCH_MAX_REDIRECTS} 次，已放弃: {raw}")

    if status >= 400:
        raise ApiError(502, "http_error", f"目标返回 HTTP {status}: {current}")
    if not (200 <= status < 300):
        raise ApiError(502, "http_error", f"目标返回了意外的状态码 {status}: {current}")

    body = _decode_fetch_body(headers, body, current)
    ctype = (headers.get("content-type") or "").split(";")[0].strip().lower()
    if ctype and ctype not in ("text/html", "application/xhtml+xml"):
        raise ApiError(400, "not_html",
                       f"下载到的不是 HTML（Content-Type: {ctype}）: {current}")
    if not ctype:
        head = body[:4096].lower()
        if (b"<html" not in head and b"<!doctype html" not in head
                and b"<head" not in head):
            raise ApiError(400, "not_html",
                           f"目标返回的内容看起来不是 HTML（没有 <html> / "
                           f"<!DOCTYPE html>）: {current}")

    page = _fetch_page_name(name, current)
    written = _write_page_bytes(page, body)
    return {"ok": True, "page": page, "bytes": written["bytes"],
            "sha256": written["sha256"], "created": written["created"],
            "url": current, "content_type": ctype or "text/html",
            "fetched_at": time.time()}


# --------------------------------------------------------------------------- HTTP 服务
class _ProxyFail(Exception):
    """反代在**尚未开始回包**前的失败（带 HTTP 状态码，交给调用方如实回 502/504/…）。"""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = int(status)
        self.message = str(message)


def _proxy_read_head(sock) -> tuple[bytes, bytes]:
    """从上游读一个完整响应头块，返回 (含空行的头, 头后面已收到的字节)。"""
    buf = b""
    while b"\r\n\r\n" not in buf:
        chunk = sock.recv(65536)
        if not chunk:
            raise _ProxyFail(502, "upstream closed before response")
        buf += chunk
        if len(buf) > PROXY_MAX_HEAD:
            raise _ProxyFail(502, "upstream response headers too large")
    head, rest = buf.split(b"\r\n\r\n", 1)
    return head + b"\r\n\r\n", rest


def _proxy_status_of(head: bytes) -> int:
    try:
        parts = head.split(b"\r\n", 1)[0].split(b" ", 2)
        return int(parts[1])
    except (IndexError, ValueError):
        raise _ProxyFail(502, "upstream response has no status") from None


def _proxy_framing(head: bytes) -> tuple[str, int]:
    """响应体框架：优先 chunked，其次 Content-Length，否则读到 EOF。"""
    length = None
    chunked = False
    for line in head.split(b"\r\n")[1:]:
        if b":" not in line:
            continue
        name, value = line.split(b":", 1)
        name, value = name.strip().lower(), value.strip()
        if name == b"transfer-encoding" and b"chunked" in value.lower():
            chunked = True
        elif name == b"content-length":
            try:
                length = int(value)
            except ValueError:
                pass
    if chunked:
        return "chunked", 0
    if length is not None:
        return "length", length
    return "eof", 0


def _proxy_force_close(head: bytes) -> bytes:
    """非 Upgrade 响应：去逐跳 Connection/Keep-Alive，并且强制关连接。"""
    out = []
    for line in head.split(b"\r\n"):
        if not line:
            continue
        name = line.split(b":", 1)[0].strip().lower()
        if name in (b"connection", b"keep-alive"):
            continue
        out.append(line)
    out.append(b"Connection: close")
    return b"\r\n".join(out) + b"\r\n\r\n"


class _Handler(BaseHTTPRequestHandler):
    """静态伪装页处理器；只有 ``landing.proxies`` 命中的非根 path 才反代。"""

    server_version = "nginx"
    sys_version = ""
    protocol_version = "HTTP/1.1"
    timeout = 15
    db = None

    # 默认实现会把每条请求打到 stderr；访问日志统一进 oplog，不落文件。
    def log_message(self, fmt, *args):        # noqa: D401
        return

    def log_error(self, fmt, *args):          # noqa: D401
        return

    # ---- 方法面 ---------------------------------------------------------
    def do_GET(self):                          # noqa: N802
        self._dispatch(head=False)

    def do_HEAD(self):                         # noqa: N802
        self._dispatch(head=True)

    def do_POST(self):                         # noqa: N802
        self._dispatch()

    do_PUT = do_PATCH = do_DELETE = do_OPTIONS = do_POST  # noqa: N815

    def _not_allowed(self, allow: str = "GET, HEAD", prefix: str | None = None):
        body = b"method not allowed\n"
        self.send_response(405)
        self.send_header("Allow", allow)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            pass
        _log_access(self.db, method=self.command,
                    path=proxy_log_path(prefix) if prefix else self.path,
                    host=self.headers.get("Host", ""),
                    status=405, size=len(body),
                    page="proxy" if prefix else "",
                    ip=self.client_address[0] if self.client_address else "")

    # ---- 分流：命中已登记 path → 反代；否则原静态页逻辑完全不动 --------
    def _dispatch(self, head: bool = False):
        _bump_request()
        self._response_started = False
        try:
            prefix, route = proxy_for(self.db, self.path)
            if route:
                if self.command in PROXY_METHODS:
                    self._proxy(prefix, route)
                else:
                    self._not_allowed(", ".join(PROXY_METHODS), prefix=prefix)
                return
            if self.command in ("GET", "HEAD"):
                self._serve_inner(head)
            else:
                self._not_allowed()
        except (BrokenPipeError, ConnectionResetError):
            return                                  # 探测者提前断开，不算错误
        except Exception as e:                      # noqa: BLE001
            _note_error(f"{type(e).__name__}: {e}")
            if self._response_started:
                self.close_connection = True
                return
            try:
                self.send_response(500)
                body = b"internal error\n"
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if not head:
                    self.wfile.write(body)
            except OSError:
                pass

    # ---- 流式反代（只连 127.0.0.1:<登记端口>；不缓存、不落盘） -----------
    def _proxy(self, prefix: str, route: dict):
        if not _proxy_slots.acquire(blocking=False):
            self._proxy_fail(503, "proxy busy (max connections reached)", prefix)
            return
        up = None
        try:
            # _Handler.timeout=15 是静态页定的；代理连接单独放宽，ws/xhttp 才能活
            self.connection.settimeout(PROXY_IDLE_TIMEOUT)
            try:
                raw = socket.create_connection((BIND_HOST, int(route["port"])),
                                               timeout=PROXY_CONNECT_TIMEOUT)
            except socket.timeout:
                self._proxy_fail(504, "upstream connect timeout", prefix)
                return
            except OSError:
                self._proxy_fail(502, "upstream connect failed", prefix)
                return
            up = raw
            if route.get("scheme") == "https":
                # 上游 TLS 必须真校验：绝不 CERT_NONE / check_hostname=False。
                # 节点若是自签，登记时把它的证书路径写进 landing.proxies[*].tls_cert
                # 作为信任锚（pin）；没有 pin 就明确 502，而不是静默不验证。
                tls_cert = str(route.get("tls_cert") or "").strip()
                if not tls_cert:
                    try:
                        raw.close()
                    except OSError:
                        pass
                    self._proxy_fail(
                        502, "upstream tls verification refused: no pinned certificate", prefix)
                    return
                if not os.path.isfile(tls_cert):
                    try:
                        raw.close()
                    except OSError:
                        pass
                    self._proxy_fail(
                        502, "upstream tls verification failed: pinned certificate missing", prefix)
                    return
                try:
                    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
                    ctx.verify_mode = ssl.CERT_REQUIRED
                    ctx.check_hostname = True
                    # 节点证书可能由 CA 签发（LE / Cloudflare Origin CA）而这里只把
                    # 这一张叶子作为信任锚：默认链校验会报 unable to get local issuer。
                    # PARTIAL_CHAIN 让"信任锚本身即可终止链"，同时仍真校验
                    # 有效期/签名/主机名（不是关闭校验）。
                    partial = getattr(ssl, "VERIFY_X509_PARTIAL_CHAIN", 0)
                    if partial:
                        ctx.verify_flags |= partial
                    ctx.load_verify_locations(cafile=tls_cert)
                    # SNI/主机名校验：优先登记值；没有登记值就用被钉证书自己的
                    # 具体 SAN/CN。**不用请求 Host** 去给节点证书做校验 —— 经
                    # Argo 进来时 Host 是公网域名，通常与节点证书无关。
                    sni = str(route.get("sni") or "").strip()
                    if not sni:
                        try:
                            sni = _tls_cert_default_name(tls_cert)
                        except Exception:          # noqa: BLE001
                            sni = ""
                    if not sni:
                        raise ssl.SSLError("no server name for upstream certificate")
                    up = ctx.wrap_socket(raw, server_hostname=sni)
                except (ssl.SSLError, OSError):
                    try:
                        raw.close()
                    except OSError:
                        pass
                    self._proxy_fail(502, "upstream tls failed", prefix)
                    return
            up.settimeout(PROXY_IDLE_TIMEOUT)
            try:
                head, _is_upgrade = self._proxy_request_head()
                up.sendall(head)
                if (self.headers.get("Expect") or "").strip().lower() == "100-continue":
                    self.wfile.write(b"HTTP/1.1 100 Continue\r\n\r\n")
                    self.wfile.flush()
                self._proxy_send_body(up)
                status, size = self._proxy_relay_response(up)
            except _ProxyFail as e:
                self._proxy_fail(e.status, e.message, prefix)
                return
            except (OSError, ssl.SSLError):
                self._proxy_fail(502, "upstream io failed", prefix)
                return
        finally:
            if up is not None:
                try:
                    up.close()
                except OSError:
                    pass
            _proxy_slots.release()
        _log_access(self.db, method=self.command, path=proxy_log_path(prefix),
                    host=self.headers.get("Host", ""), status=status,
                    size=size, page="proxy",
                    ip=self.client_address[0] if self.client_address else "")

    def _proxy_request_head(self) -> tuple[bytes, bool]:
        te = (self.headers.get("Transfer-Encoding") or "").strip().lower()
        cls = self.headers.get_all("Content-Length") or []
        if te and cls:
            raise _ProxyFail(400, "Content-Length and Transfer-Encoding together")
        if te and te != "chunked":
            raise _ProxyFail(400, "unsupported Transfer-Encoding")
        if len(cls) > 1 and len({v.strip() for v in cls}) > 1:
            raise _ProxyFail(400, "conflicting Content-Length")
        upgrade = (self.headers.get("Upgrade") or "").strip()
        conn = {t.strip().lower()
                for t in (self.headers.get("Connection") or "").split(",")}
        is_up = bool(upgrade) and "upgrade" in conn
        drop = {"connection", "proxy-connection", "keep-alive",
                "proxy-authorization", "proxy-authenticate", "te", "trailer",
                "expect"}
        lines = [self.requestline]
        for k, v in self.headers.items():
            if k.lower() in drop:
                continue
            lines.append(f"{k}: {v}")
        lines.append("Connection: Upgrade" if is_up else "Connection: close")
        return ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1", "replace"), is_up

    def _proxy_send_body(self, up) -> None:
        te = (self.headers.get("Transfer-Encoding") or "").strip().lower()
        if te == "chunked":
            self._proxy_relay_chunked(up)
            return
        cls = self.headers.get_all("Content-Length") or []
        if not cls:
            return
        try:
            n = int(cls[0])
        except (TypeError, ValueError):
            raise _ProxyFail(400, "invalid Content-Length") from None
        if n < 0:
            raise _ProxyFail(400, "invalid Content-Length")
        if n > PROXY_MAX_BODY:
            raise _ProxyFail(413, "request body too large")
        remaining = n
        while remaining:
            chunk = self.rfile.read(min(65536, remaining))
            if not chunk:
                raise _ProxyFail(400, "client body ended early")
            up.sendall(chunk)
            remaining -= len(chunk)

    def _proxy_relay_chunked(self, up) -> None:
        total = 0
        while True:
            line = self.rfile.readline(65537)
            if not line or len(line) > PROXY_MAX_HEAD:
                raise _ProxyFail(400, "bad chunked request")
            up.sendall(line)
            try:
                size = int(line.split(b";", 1)[0].strip(), 16)
            except ValueError:
                raise _ProxyFail(400, "bad chunk size") from None
            if size == 0:
                while True:
                    end = self.rfile.readline(65537)
                    if not end:
                        raise _ProxyFail(400, "bad chunk trailer")
                    up.sendall(end)
                    if end in (b"\r\n", b"\n"):
                        return
            total += size
            if total > PROXY_MAX_BODY:
                raise _ProxyFail(413, "request body too large")
            remaining = size
            while remaining:
                chunk = self.rfile.read(min(65536, remaining))
                if not chunk:
                    raise _ProxyFail(400, "client body ended early")
                up.sendall(chunk)
                remaining -= len(chunk)
            crlf = self.rfile.read(2)
            if crlf != b"\r\n":
                raise _ProxyFail(400, "bad chunk terminator")
            up.sendall(crlf)

    def _proxy_relay_response(self, up) -> tuple[int, int]:
        size = 0
        while True:
            head, rest = _proxy_read_head(up)
            status = _proxy_status_of(head)
            if 100 <= status < 200 and status != 101:
                self._response_started = True
                self.wfile.write(head + rest)
                self.wfile.flush()
                size += len(head) + len(rest)
                continue
            break
        if status == 101:
            self._response_started = True
            self.close_connection = True
            self.wfile.write(head + rest)
            self.wfile.flush()
            size += len(head) + len(rest)
            self._proxy_relay_duplex(up)
            return status, size
        out = _proxy_force_close(head)
        self._response_started = True
        self.close_connection = True
        self.wfile.write(out)
        if rest:
            self.wfile.write(rest)
        self.wfile.flush()
        size += len(out) + len(rest)
        if self.command == "HEAD" or status in (204, 304):
            return status, size
        kind, declared = _proxy_framing(head)
        if kind == "length":
            # 已转发 rest，只补到 Content-Length 为止；上游 keep-alive 也不会拖住线程
            remaining = max(0, declared - len(rest))
            try:
                while remaining > 0:
                    chunk = up.recv(min(65536, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    self.wfile.flush()
                    size += len(chunk)
                    remaining -= len(chunk)
            except (OSError, ssl.SSLError):
                pass
            return status, size
        try:
            while True:
                chunk = up.recv(65536)
                if not chunk:
                    break
                self.wfile.write(chunk)
                self.wfile.flush()
                size += len(chunk)
        except (OSError, ssl.SSLError):
            pass
        return status, size

    def _proxy_relay_duplex(self, up) -> None:
        def c2u():
            try:
                while True:
                    data = self.rfile.read1(65536)
                    if not data:
                        break
                    up.sendall(data)
            except OSError:
                pass
            finally:
                try:
                    up.shutdown(socket.SHUT_WR)
                except OSError:
                    pass

        def u2c():
            try:
                while True:
                    data = up.recv(65536)
                    if not data:
                        break
                    self.wfile.write(data)
                    self.wfile.flush()
            except OSError:
                pass
            finally:
                try:
                    self.connection.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

        t1 = threading.Thread(target=c2u, daemon=True, name="pcc-proxy-c2u")
        t2 = threading.Thread(target=u2c, daemon=True, name="pcc-proxy-u2c")
        t1.start()
        t2.start()
        t1.join()
        t2.join()

    def _proxy_fail(self, status: int, message: str, prefix: str) -> None:
        self._response_started = True
        self.close_connection = True
        body = (str(message) + "\n").encode("utf-8")
        try:
            self.send_response(int(status))
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
                self.wfile.flush()
        except OSError:
            pass
        _note_error(f"proxy {int(status)}: {message}")
        _log_access(self.db, method=self.command, path=proxy_log_path(prefix),
                    host=self.headers.get("Host", ""), status=int(status),
                    size=len(body), page="proxy",
                    ip=self.client_address[0] if self.client_address else "")

    def _serve_inner(self, head: bool):
        host = normalize_host(self.headers.get("Host", ""))
        path = urllib.parse.urlsplit(self.path).path
        try:
            rel = urllib.parse.unquote(path)
        except Exception:                     # noqa: BLE001
            rel = path
        target, page, status = _resolve(host, rel)
        if target is None:
            body = default_bytes()
            ctype = MIME[".html"]
            page = DEFAULT_TEMPLATE
        else:
            try:
                with open(target, "rb") as fh:
                    body = fh.read(MAX_FILE_BYTES + 1)
            except OSError:
                body = default_bytes()
                ctype = MIME[".html"]
                page, status = DEFAULT_TEMPLATE, 200
            else:
                if len(body) > MAX_FILE_BYTES:     # 手工丢进去的超大文件也不给
                    body = default_bytes()
                    ctype = MIME[".html"]
                    page, status = DEFAULT_TEMPLATE, 200
                else:
                    ctype = MIME.get(os.path.splitext(target)[1].lower(),
                                     "application/octet-stream")
        html = ctype.startswith("text/html")
        _log_access(self.db, method=self.command, path=self.path, host=host,
                    status=status, size=len(body), page=page,
                    ip=self.client_address[0] if self.client_address else "")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store" if html else "public, max-age=300")
        self.end_headers()
        if not head:
            try:
                self.wfile.write(body)
            except OSError:
                pass


def _resolve(host: str, rel: str) -> tuple[str | None, str, int]:
    """把 (Host, path) 解析成一个真实文件。返回 (path|None, page 标签, 状态码)。

    解析顺序（★ 没有目录列表，也不会把 ``/`` 变成索引页）：
      1. ``landing/<host>/<file>`` —— 手工丢文件的约定，Host 精确匹配；
      2. 扁平页面 ``landing/<file>`` —— 直接路径（``/blog.html``）；
      3. 规则表 Host→页面（含 ``*.`` 通配）；
      4. 扁平 ``index.html``；
      5. 内置默认页（**不 404**，避免让人一眼看出这是空壳）。
    """
    p = (rel or "/").lstrip("/")
    if not p:
        p = "index.html"
    # 0) 路径前缀绑定（最显式）：/promo → 某个页面，含 /promo/xxx
    req_path = "/" + (rel or "").lstrip("/")
    bound = path_for(paths(_db), req_path)
    if bound and page_exists(bound):
        bp = _page_path(bound)
        if _small_enough(bp):
            return bp, bound, 200
    if "/" in p or "\\" in p or ".." in p or "\x00" in p:
        return None, DEFAULT_TEMPLATE, 200          # 穿越/嵌套 → 默认页
    d = landing_dir()
    if host and valid_page_name(p):
        try:
            safe = safe_join(os.path.join(d, host), p)
        except ValueError:
            safe = ""
        if (safe and os.path.isfile(safe) and not os.path.islink(safe)
                and _small_enough(safe)):
            return safe, "%s/%s" % (host, p), 200
    # 根路径（/ 或 /index.html）先看 Host→页面 规则：规则的意义就是"这个域名
    # 用这一页"，被一个通用 index.html 抢在前面它就永远不生效。
    if p in ("index.html", "index.htm"):
        page = route_for(routes(_db), host)
        if page and page_exists(page):
            path = _page_path(page)
            if _small_enough(path):
                return path, page, 200
    if valid_page_name(p):
        try:
            safe_flat = safe_join(d, p)
        except ValueError:
            safe_flat = ""
        if (safe_flat and os.path.isfile(safe_flat)
                and not os.path.islink(safe_flat) and _small_enough(safe_flat)):
            return safe_flat, p, 200
    page = route_for(routes(_db), host)
    if page and page_exists(page):
        path = _page_path(page)
        if _small_enough(path):
            return path, page, 200
    index = os.path.join(d, "index.html")
    if (os.path.isfile(index) and not os.path.islink(index)
            and _small_enough(index)):
        return index, "index.html", 200
    return None, DEFAULT_TEMPLATE, 200


def _small_enough(path: str) -> bool:
    try:
        return os.path.getsize(path) <= MAX_FILE_BYTES
    except OSError:
        return False


def _bump_request() -> None:
    """每处理一个请求就记一次（给状态卡片；不落库，历史在 oplog）。"""
    with _lock:
        _stats["requests_total"] = int(_stats.get("requests_total") or 0) + 1
        _stats["last_request_at"] = time.time()


def _note_error(text: str) -> None:
    with _lock:
        _stats["last_error"] = str(text or "")[:300]


def _log_access(db, *, method: str, path: str, host: str,
                status: int, size: int, page: str, ip: str = "") -> None:
    """访问日志进 ``oplog``（不落文件），失败绝不影响回包。"""
    if db is None:
        return
    try:
        detail = {"method": method, "host": host, "status": int(status),
                  "bytes": int(size), "page": page}
        db.insert("oplog", {
            "ts": time.time(),
            "kind": "landing",
            "ref": "landing:%s" % uuid.uuid4().hex,
            "actor": "-",
            "action": "landing.access",
            "result": "ok" if status < 400 else "failed",
            "params": oplog.sanitize_text(
                json.dumps({"method": method, "host": host,
                            "path": path.split("?", 1)[0]},
                           ensure_ascii=False), 400),
            "detail": json.dumps(detail, ensure_ascii=False),
            "ip": ip or "",
        })
    except Exception:                          # noqa: BLE001
        pass


# --------------------------------------------------------------------------- 启停
def _owner_label(occupied) -> str:
    if not isinstance(occupied, dict) or not occupied:
        return ""
    comm = str(occupied.get("comm") or "").strip() or "未知进程"
    pid = occupied.get("pid")
    return f"{comm}(pid {pid})" if pid else comm


def _attempt_range(want: int) -> tuple[int, int]:
    return int(want), min(65535, int(want) + PORT_FALLBACK_SPAN - 1)


def _fallback_reason(want: int, bound: int, source: str, occupied) -> str:
    who = _owner_label(occupied)
    low, high = _attempt_range(want)
    if source == "ephemeral":
        head = f"{want} 被 {who} 占用" if who else f"{want} 被占用"
        return f"{head}，{low}-{high} 也没有空位，已退到系统临时端口 {bound}"
    why = f"被 {who} 占用" if who else "被占用"
    return f"{want} {why}，已自动回避到 {bound}"


def _bind_with_avoidance(want: int, wait_s: float | None = None):
    """按 ``[want, want+9]`` 依次 bind；整段被占才退到系统临时端口 0。

    返回 ``(srv|None, bound, source, occupied_by, last_err)``。``source`` 取值
    与 status 的 ``port_source`` 一致：settings / fallback / ephemeral。
    ``last_err`` 只在临时端口也失败时非 None。
    """
    occupied = None
    # ① 先**死等首选端口**（最多 PREFERRED_RETRIES × PREFERRED_RETRY_DELAY ≈ 3s）。
    #
    # 为什么（2026-12-12 真机事故）：systemd 重启 pcc-server 时，旧进程的 landing
    # 线程还没释放 socket，新进程一 bind 就失败 → 立刻回退到 18081。
    # 而 Argo 的回源端口写死是 18080，于是**每次升级后公网域名都 502**，
    # 面板上却一切"正常"。等几百毫秒就能拿到，不该急着换端口。
    # 等待时长：默认 PREFERRED_RETRIES×间隔；后台自动拉起可以要更久（见 start(wait_s=)）
    _rounds = PREFERRED_RETRIES
    if wait_s is not None:
        _rounds = max(1, int(float(wait_s) / max(PREFERRED_RETRY_DELAY, 0.01)))
    last_err = None
    for _try in range(_rounds):
        # 用项目自己的占用探测（ports.pick_free_port）判断，而不是直接 bind：
        # 直接 bind 在 SO_REUSEADDR 下可能出现"看起来绑上了、其实和别人的监听重叠"
        # 的假象（既有的 test_landing 用例就是这样抓出来的）。
        probe, _owner = portutil.pick_free_port(int(want), span=1, host=BIND_HOST)
        if probe == int(want):
            try:
                srv = ThreadingHTTPServer((BIND_HOST, int(want)), _Handler)
                return srv, int(want), "settings", None, None
            except OSError as e:               # 探测与 bind 之间被抢：等下一轮
                last_err = e
        time.sleep(PREFERRED_RETRY_DELAY)

    # ② 首选端口确实拿不到，才走原来的"往后找一个 + 临时端口"回避逻辑
    candidate, owner = portutil.pick_free_port(
        want, span=PORT_FALLBACK_SPAN, host=BIND_HOST)
    if owner is not None:
        occupied = owner
    while candidate:
        try:
            srv = ThreadingHTTPServer((BIND_HOST, candidate), _Handler)
        except OSError:                        # 探测后又被抢：继续往后找
            nxt = int(candidate) + 1
            remaining = (int(want) + PORT_FALLBACK_SPAN) - nxt
            if remaining <= 0:
                break
            candidate, owner = portutil.pick_free_port(
                nxt, span=remaining, host=BIND_HOST)
            if occupied is None and owner is not None:
                occupied = owner
            continue
        bound = int(srv.server_address[1])
        return (srv, bound, "settings" if bound == int(want) else "fallback",
                occupied, None)
    try:
        srv = ThreadingHTTPServer((BIND_HOST, 0), _Handler)
    except OSError as e:
        return None, 0, "ephemeral", occupied, e
    return srv, int(srv.server_address[1]), "ephemeral", occupied, None


def status(db) -> dict:
    with _lock:
        running = _srv is not None
        requested = (int(_port_meta.get("requested") or 0) if running
                     else (configured_port(db) if db is not None
                           else DEFAULT_PORT))
        bound = int(_port) if running else 0
        fallback_used = bool(_port_meta.get("fallback_used")) if running else False
        occupied_by = _port_meta.get("occupied_by") if running else None
        port_source = (str(_port_meta.get("port_source") or "settings")
                       if running else "settings")
        port = bound if running else requested
        requests_total = int(_stats.get("requests_total") or 0)
        last_request_at = float(_stats.get("last_request_at") or 0.0)
        last_error = str(_stats.get("last_error") or "")
    doc = list_pages(db)
    doc.update({
        "running": running,
        "bind": "%s:%d" % (BIND_HOST, port),
        "host": BIND_HOST,
        "port": port,
        # ---- 端口回避（面板/MCP 要能分辨"你设的"与"实际听到的"） ----
        "requested": requested,
        "bound": bound,
        "fallback_used": fallback_used,
        "occupied_by": occupied_by,
        "port_source": port_source,
        "page_count": len(doc.get("pages") or []),
        # Web 卡片要的字段：请求总数 / 最后一次访问 / 最后一次错误
        "requests_total": requests_total,
        "last_request_at": last_request_at,
        "last_error": last_error,
        "autostart": _read_setting(SETTING_AUTOSTART, "0", db=db) == "1",
        "default_page": DEFAULT_TEMPLATE,
        "templates": list(TEMPLATE_NAMES),
        "paths": doc.get("paths") or {},
    })
    if not running:
        # 未启动也要说清为什么：没开过 / 或者自动拉起失败
        doc["reason"] = ("静态服务未启动（POST /api/landing/start 或面板上点启动）"
                         if not doc.get("autostart")
                         else "配置了自动拉起但当前没在跑（看 last_error）")
    return doc


def start(db, port: int | None = None, wait_s: float | None = None) -> dict:
    """启动静态服务（幂等）。端口**不写死**：``port`` → 设置项 → 默认值。

    首选端口被占时自动在 ``[port, port+9]`` 内回避，仍全被占就退到系统临时
    端口；只有"整段 + 临时端口都 bind 失败"才报错（并说清试过哪些）。
    """
    global _srv, _thread, _port, _db, _port_meta
    with _lock:
        if _srv is not None:
            if port and int(port) != _port:
                _stop_locked()
            else:
                meta = dict(_port_meta)
                meta.update({"ok": True, "running": True, "started": False,
                             "already_running": True, "port": _port,
                             "bind": "%s:%d" % (BIND_HOST, _port)})
                return meta
        want = int(port) if port else configured_port(db)
        if not (1 <= want <= 65535):
            raise bad_request(f"端口必须在 1-65535: {want}")
        _db = db
        _Handler.db = db
        srv, bound, source, occupied, err = _bind_with_avoidance(want, wait_s=wait_s)
        if srv is None:
            low, high = _attempt_range(want)
            raise conflict(
                f"无法监听 {BIND_HOST}:{want} —— 已尝试 {low}-{high} + 临时端口，"
                f"仍失败（{getattr(err, 'strerror', None) or err}）",
                {"bind": "%s:%d" % (BIND_HOST, want), "reason": "bind_failed",
                 "requested": want, "attempted": [low, high], "ephemeral": True,
                 "occupied_by": occupied}) from None
        srv.daemon_threads = True
        th = threading.Thread(target=srv.serve_forever, name="pcc-landing",
                              daemon=True)
        th.start()
        _srv, _thread = srv, th
        _port = int(bound)
        fallback_used = source != "settings"
        _port_meta = {"requested": int(want), "bound": int(bound),
                      "fallback_used": fallback_used,
                      "occupied_by": occupied if fallback_used else None,
                      "port_source": source}
        # 端口回写**只在没有回退时**做。
        # 为什么改（2026-12-12 真机事故）：以前"成功后把实际端口写回设置"，本意是
        # "下次粘在能用的口上"；但 landing 的回源口是 Argo 的 ORIGIN_PORT（默认 18080），
        # 一旦因为**一次临时占用**回退到 18081 并把设置改成 18081，就永久错位 ——
        # Argo 还指向 18080，于是公网域名 502，而面板上一切显示"正常"。
        # 现在：回退不落盘（只在 idle/status 里报告 fallback_used），首选端口保持稳定。
        if not fallback_used:
            _write_setting(SETTING_PORT, str(_port))
        _write_setting(SETTING_AUTOSTART, "1")
        out = {"ok": True, "running": True, "started": True,
               "already_running": False, "port": _port,
               "bind": "%s:%d" % (BIND_HOST, _port),
               "requested": int(want), "bound": int(bound),
               "fallback_used": fallback_used,
               "occupied_by": _port_meta["occupied_by"],
               "port_source": source,
               "pages": len(_flat_pages())}
        if fallback_used:
            out["reason"] = _fallback_reason(int(want), int(bound), source,
                                             occupied)
        return out


def ensure_started(db) -> dict:
    st = status(db)
    if st.get("running"):
        st["already_running"] = True
        return st
    out = start(db)
    out["pages"] = len(_flat_pages())
    return out


def attach_tunnel(db, *, host: str, tunnel_name: str = "") -> dict:
    """把 landing 的**根路径**挂到 Argo 的一条 ingress 上（`kctl.sh route add`）。

    为什么要有它：文档一直写 ``ingress: / → http://127.0.0.1:18080``，但 Argo
    侧从来没人去生成这条入口，结果 landing 只能本机访问。这个函数是 PCC 侧
    唯一一次"把 landing 的端口告诉 Argo"的动作，参数就是域名 + 端口：

      * landing 没在跑 → 409，说清先启动（端口以**实际绑定的那个**为准，
        因为 landing 遇占用会自动 +1..+9，硬编码 18080 会绑到一个空端口）；
      * argo 没装 / 没声明 `tunnel.route` → 409 + argo 自己的原因，不假装成功；
      * 同 host+path 重复绑 = argo 覆盖写（幂等），旧 origin 回 ``replaced``。

    PCC 不写 ingress 文件、不碰 cloudflared：写盘与渲染都在 argo 的
    `route add` 里（与 `tunnel.run()` / `tunnel.attach()` 同一套能力门控）。
    """
    from . import tunnel as tunnel_mod
    st = status(db)
    if not st.get("running"):
        raise conflict(
            "伪装页静态服务没在跑：先在面板上启动 landing"
            "（或 POST /api/landing/start），再挂隧道入口",
            {"reason": "landing_not_running", "running": False,
             "bind": st.get("bind")})
    h = normalize_host(host)
    if not h:
        raise bad_request(
            f"host 必须是合法域名（收到 {host!r}；不要带协议/端口/路径）",
            {"field": "host"})
    name = str(tunnel_name or "").strip() or "default"
    # 用 landing **实际**监听的端口：它可能不是 18080（被占时已自动回避）。
    port = int(st.get("port") or DEFAULT_PORT)
    try:
        res = tunnel_mod.route_add(host=h, port=port, tunnel_name=name, path="/")
    except tunnel_mod.Invalid as e:
        raise bad_request(f"隧道入口参数不合法：{e}", e.detail) from None
    except tunnel_mod.TunnelError as e:
        raise ApiError(e.status, e.code,
                       f"Argo 没有接受这次入口绑定：{e}", e.detail) from None
    return {
        "ok": True,
        "host": h,
        "origin": f"{BIND_HOST}:{port}",
        "tunnel": str(res.get("tunnel") or name),
        "port": port,
        "path": "/",
        # argo 的 route add 对同 host+path 是覆盖写（幂等）；旧 origin 由
        # tunnel.route_add 先 route list 拿到，拿不到就是空串（不编造）。
        "replaced": str(res.get("replaced") or ""),
        "argo": {"code": res.get("code"), "message": res.get("message"),
                 "argv": res.get("argv")},
    }


def _stop_locked() -> None:
    global _srv, _thread, _port, _port_meta
    srv, th = _srv, _thread
    _srv, _thread, _port = None, None, 0
    _port_meta = {"requested": 0, "bound": 0, "fallback_used": False,
                  "occupied_by": None, "port_source": "settings"}
    if srv is not None:
        try:
            srv.shutdown()
        except Exception:                      # noqa: BLE001
            pass
        try:
            srv.server_close()
        except Exception:                      # noqa: BLE001
            pass
    if th is not None and th.is_alive():
        th.join(timeout=2.0)


def stop(db=None) -> dict:
    """停止静态服务（幂等：没在跑也算成功）。显式停止会关掉 autostart。"""
    global _db
    with _lock:
        was = _srv is not None
        _stop_locked()
        db = db if db is not None else _db
        _db = db
        if db is not None:
            _write_setting(SETTING_AUTOSTART, "0")
        return {"ok": True, "running": False, "stopped": was,
                "bind": None, "port": configured_port(db) if db is not None else 0,
                "requested": configured_port(db) if db is not None else 0,
                "bound": 0, "fallback_used": False, "occupied_by": None,
                "port_source": "settings"}


def set_port(db, port) -> dict:
    """改 ``landing.port``（面板「换端口」/ MCP ``pcc.landing.port``）。

    规则（用户硬要求"端口绝不写死"）：
      * 1024-65535（低于 1024 需要 root，自找麻烦）；
      * **先探测再写**：已被任何进程监听就 409，并回占用者（能定位时）；
      * 服务在跑 → 直接切过去（先停后起，仍走同一套端口回避）；没跑 → 只记设置。
    """
    global _db
    try:
        want = int(port)
    except (TypeError, ValueError):
        raise bad_request("port 必须是整数") from None
    if not (1024 <= want <= 65535):
        raise bad_request(f"端口必须在 1024-65535: {want}")
    with _lock:
        running = _srv is not None
        current = int(_port) if running else 0
        if running and want == current:
            return {"ok": True, "changed": False, "running": True,
                    "requested": want, "bound": current,
                    "fallback_used": False, "occupied_by": None,
                    "port_source": "settings",
                    "bind": "%s:%d" % (BIND_HOST, current),
                    "reason": "服务已经在这个端口上，设置未变"}
        occupied = portutil.port_owner(want)
        if not portutil.is_port_free(want, host=BIND_HOST):
            who = _owner_label(occupied) or "其他进程"
            raise conflict(
                f"端口 {want} 已被 {who} 占用，不能设为伪装页端口",
                {"port": want, "reason": "port_in_use",
                 "occupied_by": occupied})
        _db = db
        if running:
            old = current
            try:
                out = start(db, port=want)
            except ApiError:
                # 切端口失败就尽量回到旧端口，绝不留下"服务没了"的假成功
                try:
                    start(db, port=old)
                except ApiError:
                    pass
                raise
            out["changed"] = True
            out["requested"] = want
            return out
        _write_setting(SETTING_PORT, str(want))
        return {"ok": True, "changed": True, "running": False,
                "requested": want, "bound": 0, "fallback_used": False,
                "occupied_by": None, "port_source": "settings",
                "bind": "%s:%d" % (BIND_HOST, want),
                "reason": "服务未启动：已记为下次启动的首选端口"}


def boot(db) -> dict:
    """PCC 进程启动时调用：只有上次是"开着的"才拉起（默认不碰）。"""
    with _lock:
        if _srv is not None:
            return {"ok": True, "running": True, "started": False,
                    "already_running": True, "port": _port}
        if db is None or _read_setting_db(db, SETTING_AUTOSTART, "0") != "1":
            return {"ok": True, "running": False, "started": False,
                    "reason": "autostart 未开启"}
        if not _flat_pages() and not _host_dirs():
            return {"ok": True, "running": False, "started": False,
                    "reason": "没有页面（先建一个再自动拉起）"}
        try:
            return start(db)
        except ApiError as e:
            return {"ok": False, "running": False, "started": False,
                    "reason": e.message}


def _read_setting_db(db, key: str, default: str = "") -> str:
    try:
        from .prefs import get_setting
        return get_setting(db, key, default)
    except Exception:                             # noqa: BLE001
        return default


def reset() -> None:
    """测试用：无条件回到"没在跑"的状态（不写设置、清零进程内统计）。"""
    global _db
    with _lock:
        _stop_locked()
        _db = None
        _stats.update({"requests_total": 0, "last_request_at": 0.0,
                       "last_error": ""})
        _hash_cache.clear()


# --------------------------------------------------------------------------- 内核联动
def _kernel_node_names(project: str) -> tuple[bool, list[str], str]:
    """读内核节点表。返回 (是否读到了, 名字列表, 读不到的原因)。"""
    try:
        from . import kernelcli
        doc = kernelcli.call(project, "server", "nodes", timeout=30)
    except Exception as e:                        # noqa: BLE001
        return False, [], f"{type(e).__name__}: {e}"
    data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
    names = []
    for n in (data.get("nodes") or []):
        if not isinstance(n, dict):
            continue
        for key in ("id", "tag", "name", "node_key"):
            v = n.get(key)
            if isinstance(v, str) and v:
                names.append(v)
    return True, sorted(set(names)), ""


def _node_matches(entry: dict, node: str) -> bool:
    for key in ("id", "tag", "name", "node_key", "source", "file"):
        if str(entry.get(key) or "") == str(node or ""):
            return True
    return False


def _first_text(*values) -> str:
    for value in values:
        if value is not None and str(value).strip() != "":
            return str(value).strip()
    return ""


def _reader_node_extra(project: str, node: str) -> dict:
    """本机节点配置里的 path/sni/cert_files（mihomo/sb 的 kctl nodes 字段较薄）。

    只读；失败返回空（不抛）。xray 也支持，用于 kctl 是降级视图时补读。
    """
    try:
        from . import readers
    except Exception:                             # noqa: BLE001
        return {}
    fn = {"xray": getattr(readers, "probe_xray_server", None),
          "mihomo": getattr(readers, "probe_mihomo", None),
          "sing-box": getattr(readers, "probe_singbox", None)}.get(project)
    if fn is None:
        return {}
    try:
        rep = fn() if project == "xray" else fn("server")
    except Exception:                             # noqa: BLE001
        return {}
    for n in (getattr(rep, "nodes", None) or []):
        if isinstance(n, dict) and _node_matches(n, node):
            extra = n.get("extra") if isinstance(n.get("extra"), dict) else {}
            out = dict(extra)
            if n.get("security") and not out.get("security"):
                out["security"] = n.get("security")
            if n.get("port") and not out.get("port"):
                out["port"] = n.get("port")
            return out
    return {}


def node_proxy_info(project: str, node: str, fallback: dict | None = None) -> dict:
    """读回节点的真实 ``path/port/security/sni``（``server nodes`` 优先，创建回执兜底）。

    返回 ``{"path","port","scheme","sni","source","reason"}``；读不到 path/port 时
    ``reason`` 说明原因（调用方必须据此拒绝登记，不能猜默认值）。
    """
    fb = fallback if isinstance(fallback, dict) else {}
    eff = fb.get("effective") if isinstance(fb.get("effective"), dict) else {}
    entry: dict = {}
    reason = ""
    degraded = False
    try:
        from . import kernelcli
        doc = kernelcli.call(project, "server", "nodes", timeout=30)
    except Exception as e:                        # noqa: BLE001
        doc, reason = None, f"读取节点表失败（{type(e).__name__}: {e}）"
    if isinstance(doc, dict) and doc.get("ok"):
        data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
        if data.get("degraded"):
            reason = "节点表是降级视图（不含 path/sni），不能凭它登记"
            degraded = True
        else:
            for n in (data.get("nodes") or []):
                if isinstance(n, dict) and _node_matches(n, node):
                    entry = n
                    break
            if not entry:
                reason = reason or "节点表里没有这个节点"
    elif isinstance(doc, dict):
        reason = reason or str(doc.get("message") or doc.get("code") or "读取节点表失败")

    # 降级/cert 字段不足时，从本机节点配置补读（mihomo / sing-box 的 kctl
    # nodes 原本没有 path/security/sni，xray 降级视图也没有 cert_files）。
    _have_path = _first_text(entry.get("path"), eff.get("path"), fb.get("path"))
    _have_sec = _first_text(entry.get("security"), fb.get("security"),
                            eff.get("security"))
    _have_cert = _first_text(
        eff.get("cert_file"), eff.get("certificate_path"), eff.get("cert_path"),
        entry.get("cert_files")[0] if isinstance(entry.get("cert_files"), list) else "")
    rextra = ({} if (_have_path and _have_sec and _have_cert)
              else _reader_node_extra(project, node))
    cfiles = entry.get("cert_files") if isinstance(entry.get("cert_files"), list) else []
    rcfiles = rextra.get("cert_files") if isinstance(rextra.get("cert_files"), list) else []
    tls_cert = _first_text(
        cfiles[0] if cfiles else "", rcfiles[0] if rcfiles else "",
        eff.get("cert_file"), eff.get("certificate_path"), eff.get("cert_path"),
        eff.get("cert") if str(eff.get("cert") or "").startswith("/") else "")

    path = _first_text(entry.get("path"), rextra.get("path"),
                       eff.get("path"), fb.get("path"))
    port_raw = _first_text(entry.get("port"), rextra.get("port"),
                           fb.get("port"), eff.get("port"))
    try:
        port = int(port_raw) if port_raw else 0
    except (TypeError, ValueError):
        port = 0
    security = _first_text(entry.get("security"), rextra.get("security"),
                           fb.get("security"),
                           eff.get("security")).lower()
    sni = _first_text(entry.get("sni"), rextra.get("sni"), fb.get("sni"),
                      eff.get("sni"))
    if not sni and tls_cert and os.path.isfile(tls_cert):
        sni = _tls_cert_default_name(tls_cert)
    source = ("nodes" if entry else
              ("config" if (rextra and (path or port or tls_cert)) else
               ("receipt" if (path or port) else "")))
    if not path:
        reason = reason or "节点 path 为空"
    if not port:
        reason = reason or "读不到节点端口"
    if degraded and path and port:
        reason = ""            # 已从本机配置补读成功；降级本身不再阻塞登记
    return {"path": path, "port": port,
            "scheme": "https" if security in ("tls", "self", "real") else "http",
            "security": security, "sni": sni, "source": source,
            "tls_cert": tls_cert, "degraded": degraded, "reason": reason}


def tunnel_origin_port(tunnel_name: str = "default") -> tuple[int | None, str]:
    """只读 Argo 当前隧道的回源端口（``tunnels list``）；读不到就如实说读不到。"""
    try:
        from . import readers
        doc = readers.argo_json(["tunnels", "list"], timeout=15)
    except Exception as e:                        # noqa: BLE001
        return None, f"读不到 Argo 隧道（{type(e).__name__}: {e}）"
    if not isinstance(doc, dict) or not doc.get("ok"):
        return None, "Argo 隧道列表读取失败"
    data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
    tunnels = data.get("tunnels") if isinstance(data.get("tunnels"), list) else []
    pick = next((t for t in tunnels if isinstance(t, dict)
                 and str(t.get("name") or "") == str(tunnel_name or "default")), None)
    if pick is None:
        pick = next((t for t in tunnels if isinstance(t, dict)), None)
    if not pick:
        return None, "Argo 没有隧道"
    origin = pick.get("origin") if isinstance(pick.get("origin"), dict) else {}
    try:
        return int(origin.get("port")), ""
    except (TypeError, ValueError):
        return None, "隧道的 origin 没有回源端口"


def use_for_node(db, *, project: str = "xray", node: str, page: str = "",
                 hosts: list[str] | None = None) -> dict:
    """把一个节点的回落目标指到本机静态服务（**只保证服务与规则，绝不假成功**）。

    xray 的 ``fallbacks`` 只能**建节点时**写进片段（``conf/lib/node_build.py``
    按 ``fallback_port`` 生成）；节点已经存在时改不了。所以这里：
      ① 确保静态服务在跑（单例，多节点共用）；
      ② 有 page/hosts 就登记 Host→页面规则；
      ③ 节点已存在 → 抛 409 ``recreate_required``（人话：删掉重建）；
      ④ 节点不存在 → 回建节点时要带的 ``fallback_dest``（不是"已经改好了"）。
    """
    project = (project or "xray").strip().lower()
    if project != "xray":
        raise bad_request(
            f"回落 (fallbacks) 目前只有 xray 的实现支持（内核只对 VLESS/Trojan "
            f"实现），{project} 上写它不会生效")
    node = (node or "").strip()
    if not node:
        raise bad_request("node 不能为空（节点 tag / 名称）")
    if "/" in node or "\\" in node or ".." in node:
        raise bad_request(f"node 不合法: {node!r}")

    st = ensure_started(db)
    effective_page = ""
    if page:
        if not valid_page_name(page):
            raise bad_request(f"页面名不合法: {page!r}（只收单层文件名）")
        if not page_exists(page):
            raise not_found(f"页面不存在: {page}")
        effective_page = page
        if hosts:
            _apply_hosts(db, hosts, page)
    port = int(st.get("port") or 0)

    ok, names, why = _kernel_node_names(project)
    base = {"ok": False, "applied": False, "project": project, "node": node,
            "port": port, "bind": "%s:%d" % (BIND_HOST, port),
            "page": effective_page, "hosts": sorted(hosts or []),
            "fallback_dest": str(port)}
    if not ok:
        base.update({"node_exists": None, "needs_recreate": True,
                     "code": "node_table_unreadable",
                     "message": f"静态服务已在 {BIND_HOST}:{port} 跑着，但读不到 xray "
                                f"的节点表（{why}），无法确认这个节点是否存在；"
                                f"回落只能在建节点时写入，不能事后补。"})
        return base
    if node in names:
        base.update({
            "node_exists": True, "needs_recreate": True,
            "code": "recreate_required",
            "message": "xray 的回落 (fallbacks) 只能在**建节点时**写进片段 —— "
                       "这个节点已经存在，事后改不了。要让它回落到本机静态页，"
                       "必须用 fallback_dest 重建这个节点（本接口不假装改成功）。",
            "rebuild": {"params": {"fallback_dest": str(port)},
                        "note": "重建时把这个键交给内核即可（kctl server node create --params）"},
        })
        return base
    base.update({
        "ok": True, "node_exists": False, "needs_recreate": False,
        "message": "节点还不存在：建它的时候把 fallback_dest 带上，回落才会写进片段。",
        "create": {"params": {"fallback_dest": str(port)},
                   "example": "kctl.sh server node create --params "
                              "'{\"proto\":\"vless\",\"port\":30443,\"preset\":4,"
                              "\"tier\":\"cdn\",\"fallback_dest\":\"%d\"}'" % port},
    })
    return base


# --------------------------------------------------------------------------- API
def _require_server() -> None:
    from . import role
    if not role.is_server():
        raise ApiError(403, "role_denied",
                       "伪装页只装在服务端实例上（client 实例没有入口层）",
                       {"capability": "cores.server.control", "role": role.current()})


def _require_write() -> None:
    from . import role
    role.require_capability("cores.server.control")


def register(router, ctx: Ctx) -> None:
    """``/api/landing/*``：一个服务、多页面、多域名，全部可查可停。"""
    global _db
    if _db is None:
        _db = ctx.db

    @router.get("/api/landing/status", auth="admin")
    def landing_status(req: Request):
        _require_server()
        return status(ctx.db)

    @router.get("/api/landing/pages", auth="admin")
    def landing_pages(req: Request):
        _require_server()
        return list_pages(ctx.db)

    @router.get("/api/landing/pages/{name}", auth="admin")
    def landing_page_read(req: Request, name: str):
        """只读：取一个页面的字节（预览 / 工作区"切换默认页"复制内容）。

        不动任何既有语义：写操作仍然只有 POST/DELETE 那几条。
        """
        _require_server()
        return read_page(ctx.db, name)

    @router.post("/api/landing/pages", auth="admin")
    def landing_page_create(req: Request):
        _require_write()
        _require_server()
        body = req.json()
        op = str(body.get("op") or "create").strip().lower()
        name = str(body.get("name") or "").strip()
        if op == "delete":
            if not name:
                raise bad_request("name 不能为空")
            out = delete_page(ctx.db, name)
        elif op in ("create", "save", "update"):
            out = create_page(
                ctx.db, name=name,
                content=body.get("content") if "content" in body else None,
                content_b64=(body.get("content_b64")
                             if "content_b64" in body else None),
                template=(body.get("template") or None),
                hosts=body.get("hosts") or ([body["host"]]
                                            if body.get("host") else None))
        else:
            raise bad_request(f"不支持的 op: {op}（可用 create / delete）")
        ctx.db.audit(req.ctx["user"]["username"], f"landing.page.{op}",
                     target=name, ip=req.client_ip, detail=out)
        return out

    @router.delete("/api/landing/pages/{name}", auth="admin")
    def landing_page_delete(req: Request, name: str):
        _require_write()
        _require_server()
        out = delete_page(ctx.db, name)
        ctx.db.audit(req.ctx["user"]["username"], "landing.page.delete",
                     target=name, ip=req.client_ip, detail=out)
        return out

    @router.post("/api/landing/routes", auth="admin")
    def landing_route_set(req: Request):
        _require_write()
        _require_server()
        body = req.json()
        host = str(body.get("host") or "").strip()
        page = str(body.get("page") or "").strip() or None
        out = set_route(ctx.db, host, page)
        ctx.db.audit(req.ctx["user"]["username"], "landing.route.set",
                     target=host, ip=req.client_ip, detail=out)
        return out

    @router.post("/api/landing/pages/fetch", auth="admin")
    def landing_page_fetch(req: Request):
        """从 https 公网 URL 抓一个网页存成伪装页（SSRF 防在 landing._validate_fetch_url）。"""
        _require_write()
        _require_server()
        body = req.json()
        out = fetch_page(ctx.db, url=str(body.get("url") or ""),
                         name=str(body.get("name") or ""))
        ctx.db.audit(req.ctx["user"]["username"], "landing.page.fetch",
                     target=out.get("page") or "", ip=req.client_ip,
                     detail={"url": out.get("url"), "bytes": out.get("bytes"),
                             "sha256": out.get("sha256")})
        return out

    @router.get("/api/landing/bindings", auth="admin")
    def landing_bindings(req: Request):
        _require_server()
        return bindings(ctx.db)

    @router.get("/api/landing/proxies", auth="admin")
    def landing_proxies(req: Request):
        """只读：Argo 回源用的 path → 节点端口表。**path 即口令**，仅 admin 可见。"""
        _require_server()
        table = proxies(ctx.db)
        return {"ok": True, "count": len(table),
                "proxies": table,
                "note": "path 是客户端入口口令：不要写进日志/工单；清空 landing.proxies 即全量回退"}

    @router.post("/api/landing/bind", auth="admin")
    def landing_bind(req: Request):
        """页面切域名/路径：同一键重复绑 = 换页（旧值回 replaced）。"""
        _require_write()
        _require_server()
        body = req.json()
        out = bind(ctx.db, page=str(body.get("page") or ""),
                   host=str(body.get("host") or ""),
                   path=str(body.get("path") or ""))
        ctx.db.audit(req.ctx["user"]["username"], "landing.bind",
                     target=out.get("host") or out.get("path") or "",
                     ip=req.client_ip,
                     detail={"page": out.get("page"),
                             "replaced": out.get("replaced")})
        return out

    @router.post("/api/landing/attach-tunnel", auth="admin")
    def landing_attach_tunnel(req: Request):
        """landing → Argo ingress：把根路径绑到 landing 端口（幂等；重复绑回 replaced）。"""
        _require_write()
        _require_server()
        body = req.json()
        out = attach_tunnel(ctx.db, host=str(body.get("host") or ""),
                            tunnel_name=str(body.get("tunnel") or ""))
        ctx.db.audit(req.ctx["user"]["username"], "landing.attach_tunnel",
                     target=out.get("host") or "", ip=req.client_ip,
                     detail={"origin": out.get("origin"),
                             "tunnel": out.get("tunnel"),
                             "replaced": out.get("replaced")})
        return out

    @router.post("/api/landing/start", auth="admin")
    def landing_start(req: Request):
        _require_write()
        _require_server()
        body = req.json()
        port = body.get("port")
        if port in (None, ""):
            port = None
        else:
            try:
                port = int(port)
            except (TypeError, ValueError):
                raise bad_request("port 必须是整数") from None
        out = start(ctx.db, port=port)
        ctx.db.audit(req.ctx["user"]["username"], "landing.start",
                     target=out.get("bind") or "", ip=req.client_ip,
                     detail={"requested": out.get("requested"),
                             "bound": out.get("bound"),
                             "fallback_used": out.get("fallback_used"),
                             "port_source": out.get("port_source"),
                             "already_running": out.get("already_running")})
        return out

    @router.post("/api/landing/port", auth="admin")
    def landing_port_set(req: Request):
        """「换端口」：先探测（被占就 409），再写设置；在跑就当场切过去。"""
        _require_write()
        _require_server()
        body = req.json()
        raw = body.get("port")
        if raw in (None, ""):
            raise bad_request("port 不能为空")
        try:
            port = int(raw)
        except (TypeError, ValueError):
            raise bad_request("port 必须是整数") from None
        out = set_port(ctx.db, port)
        ctx.db.audit(req.ctx["user"]["username"], "landing.port.set",
                     target="landing:port:%d" % port, ip=req.client_ip,
                     detail={"requested": out.get("requested"),
                             "bound": out.get("bound"),
                             "changed": out.get("changed"),
                             "port_source": out.get("port_source")})
        return out

    @router.post("/api/landing/stop", auth="admin")
    def landing_stop(req: Request):
        _require_write()
        _require_server()
        out = stop(ctx.db)
        ctx.db.audit(req.ctx["user"]["username"], "landing.stop",
                     ip=req.client_ip, detail={"stopped": out.get("stopped")})
        return out

    @router.post("/api/landing/use-for-node", auth="admin")
    def landing_use_for_node(req: Request):
        _require_write()
        _require_server()
        body = req.json()
        project = str(body.get("project") or "xray").strip().lower()
        node = str(body.get("node") or "").strip()
        page = str(body.get("page") or "").strip()
        hosts = body.get("hosts")
        if not hosts and body.get("domain"):
            hosts = [body["domain"]]
        if not isinstance(hosts, list):
            hosts = None
        out = use_for_node(ctx.db, project=project, node=node, page=page,
                           hosts=hosts)
        if not out.get("ok") and out.get("needs_recreate"):
            # 已存在 / 读不到节点表：如实 409，不假装改成功
            raise ApiError(409, out.get("code") or "recreate_required",
                           out.get("message") or "需要重建节点",
                           {k: v for k, v in out.items()
                            if k not in ("message", "ok")})
        ctx.db.audit(req.ctx["user"]["username"], "landing.use_for_node",
                     target=node, ip=req.client_ip, detail=out)
        return out
