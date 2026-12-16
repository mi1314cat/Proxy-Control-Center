"""Minimal, dependency-free HTTP framework: routing, JSON, SSE, static files.

Design goals: predictable behaviour, no third-party packages, safe defaults
(body size caps, path traversal refusal, per-request context for auth).
"""
from __future__ import annotations

import email.utils
import mimetypes
import os
import posixpath
import re
import socket
import socketserver
import ssl
import sys
import threading
import time
import urllib.parse
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Iterable

from . import util
from .util import ApiError

MAX_BODY = 8 * 1024 * 1024
MAX_AGENT_BODY = 4 * 1024 * 1024

_PARAM_RE = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}")


_TOKEN_PATH_RE = re.compile(r"(/(?:sub|share)/)([^/?#]+)")
_HEX_TOKEN_RE = re.compile(r"(?<![0-9a-fA-F])[0-9a-f]{32,}(?![0-9a-fA-F])")


def _log_safe_path(path: str) -> str:
    """访问日志里的路径脱敏。

    ``/sub/<token>`` 的 token 是订阅凭据（43 字符 urlsafe），``/share/<token>``
    同理；它们不应进入 stderr/journal。只保留路径结构（以及后面的 channel）。
    """
    text = _TOKEN_PATH_RE.sub(lambda m: m.group(1) + "<redacted>", str(path or ""))
    return _HEX_TOKEN_RE.sub("<redacted>", text)


def parse_cookies_into(req: "Request", header: str) -> None:
    """解析 Cookie 头：``cookies`` 保留最后一个（兼容旧调用），
    ``cookie_values`` 保留**全部**同名值并保持头部顺序。

    为什么要全部：同一个 host 下允许 ``pcc_session`` 同时存在于 ``/`` 与
    ``/pcc/``。浏览器按 RFC 6265 §5.4 把长 Path 排前面，服务端若只取最后一个
    （旧实现用 dict 覆盖）就会挑到那条失效的旧 Cookie —— 现象正是"密码正确、
    登录 200、随后 /api/me 401、页面停在登录页"，且换隐私窗口就好。
    """
    for part in (header or "").split(";"):
        if "=" not in part:
            continue
        k, _, v = part.partition("=")
        k, v = k.strip(), v.strip()
        if not k:
            continue
        req.cookies[k] = v
        req.cookie_values.setdefault(k, []).append(v)


class Request:
    __slots__ = ("method", "path", "raw_path", "query", "headers", "body", "client_ip",
                 "params", "ctx", "cookies", "cookie_values", "handler", "route", "peer",
                 "is_tls")

    def __init__(self):
        self.method = "GET"
        self.path = "/"
        self.raw_path = "/"
        self.query: dict[str, list[str]] = {}
        self.headers: dict[str, str] = {}
        self.body = b""
        self.client_ip = ""
        self.peer = ""
        self.is_tls = False
        self.params: dict[str, str] = {}
        self.ctx: dict[str, Any] = {}
        self.cookies: dict[str, str] = {}
        #: 同名 Cookie 的**全部**值（按请求头里的顺序）。浏览器允许同名、不同 Path
        #: 的 Cookie 并存，RFC 6265 §5.4 规定较具体的 Path 排在前面；只留最后一个
        #: 会让"新写的具体 Path + 旧的宽 Path"变成"旧值胜出"（实测会导致登录后 401）。
        self.cookie_values: dict[str, list[str]] = {}
        self.route = None
        self.handler = None

    # ------------------------------------------------------------------ helpers
    def header(self, name: str, default: str = "") -> str:
        return self.headers.get(name.lower(), default)

    def q(self, name: str, default: str | None = None) -> str | None:
        vals = self.query.get(name)
        return vals[0] if vals else default

    def q_int(self, name: str, default: int) -> int:
        try:
            return int(self.q(name, str(default)) or default)
        except Exception:
            return default

    def q_bool(self, name: str, default: bool = False) -> bool:
        v = (self.q(name) or "").lower()
        if not v:
            return default
        return v in ("1", "true", "yes", "on")

    def json(self, default=None):
        if not self.body:
            return default if default is not None else {}
        try:
            return util.loads(self.body)
        except Exception:
            raise util.bad_request("invalid JSON body")

    def form(self) -> dict[str, str]:
        try:
            text = self.body.decode("utf-8", "replace")
        except Exception:
            return {}
        out = {}
        for part in text.split("&"):
            if not part:
                continue
            k, _, v = part.partition("=")
            out[urllib.parse.unquote_plus(k)] = urllib.parse.unquote_plus(v)
        return out


@dataclass
class Response:
    status: int = 200
    body: Any = b""
    content_type: str = "application/json; charset=utf-8"
    headers: list[tuple[str, str]] = field(default_factory=list)
    stream: Iterable[bytes] | None = None
    _is_json: bool = False

    def send(self, handler: BaseHTTPRequestHandler) -> None:
        payload = self.body
        # only serialise real objects; a pre-encoded string must pass through
        if isinstance(payload, (dict, list)):
            payload = util.dumps(payload)
        if isinstance(payload, str):
            payload = payload.encode("utf-8")
        handler.send_response(self.status)
        ctype = self.content_type
        if isinstance(self.body, (dict, list)):
            ctype = "application/json; charset=utf-8"
        handler.send_header("Content-Type", ctype)
        handler.send_header("X-Content-Type-Options", "nosniff")
        handler.send_header("Referrer-Policy", "same-origin")
        handler.send_header("X-Frame-Options", "SAMEORIGIN")
        for k, v in self.headers:
            safe = sanitize_header(k, v)
            if safe is None:
                # 键不合法：整条头丢弃，绝不"修一修再发"（那才是注入面）
                sys.stderr.write(f"[pcc] dropped unsafe response header: {k!r}\n")
                continue
            handler.send_header(*safe)
        if self.stream is None:
            handler.send_header("Content-Length", str(len(payload)))
            handler.end_headers()
            if handler.command != "HEAD":
                handler.wfile.write(payload)
        else:
            handler.send_header("Cache-Control", "no-cache, no-transform")
            handler.send_header("Connection", "keep-alive")
            handler.end_headers()
            try:
                for chunk in self.stream:
                    if not chunk:
                        continue
                    handler.wfile.write(chunk)
                    handler.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                pass



#: RFC 9110 field-name 的合法字符（token）。响应头的第一道闸：键不合法就丢头。
_HEADER_NAME_RE = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")


def sanitize_header(name, value) -> tuple[str, str] | None:
    """响应头键/值的 CRLF 校验（F5 / 情报报告 D6）。

    * **键**不是合法 token（含空格、冒号、CR/LF…）→ 返回 ``None``，整条头丢弃；
    * **值**里的 ``\r`` / ``\n`` 一律剥离（裸 LF、CRLF、折叠续行都算），
      所以 ``X: a\r\nSet-Cookie: evil=1`` 只会变成一个头，而不是两个 ——
      这正是响应拆分攻击要的东西。

    返回 ``(name, value)``；``None`` 表示"这条头不能发"。
    """
    if not isinstance(name, str):
        name = str(name)
    if not _HEADER_NAME_RE.match(name or ""):
        return None
    if value is None:
        value = ""
    elif not isinstance(value, str):
        value = str(value)
    if "\r" in value or "\n" in value:
        value = value.replace("\r", "").replace("\n", "")
    return name, value


def header_is_safe(name, value) -> bool:
    """键合法且值不含 CR/LF（断言/诊断用；不改变内容）。"""
    got = sanitize_header(name, value)
    return got is not None and got == (name, value)

def json_response(data, status: int = 200, headers=None) -> Response:
    return Response(status=status, body=data, _is_json=True, headers=headers or [])


def error_response(status: int, code: str, message: str, detail=None) -> Response:
    return json_response({"error": {"code": code, "message": message,
                                    "detail": util.redact(detail) if detail else None}}, status)


class Route:
    __slots__ = ("method", "pattern", "regex", "handler", "auth", "name")

    def __init__(self, method: str, pattern: str, handler: Callable, auth: str, name: str):
        self.method = method
        self.pattern = pattern
        self.handler = handler
        self.auth = auth
        self.name = name
        parts = []
        for seg in pattern.strip("/").split("/"):
            m = _PARAM_RE.fullmatch(seg)
            if m:
                parts.append(f"(?P<{m.group(1)}>[^/]+)")
            else:
                parts.append(re.escape(seg))
        self.regex = re.compile("^/" + "/".join(parts) + "$")


class Router:
    def __init__(self):
        self.routes: list[Route] = []
        self.static_dir: str | None = None
        self.before: list[Callable[[Request], Any]] = []
        self.on_error: Callable | None = None
        #: ``html -> html``：给 index.html 做首屏注入（外观 CSS 变量、品牌名）。
        #: 由 api_prefs 注册；None 表示原样返回。
        self.html_inject: Callable[[str], str] | None = None
        self._lock = threading.Lock()

    def route(self, method: str, pattern: str, auth: str = "user"):
        def deco(fn: Callable):
            self.add(method, pattern, fn, auth)
            return fn
        return deco

    def add(self, method: str, pattern: str, handler: Callable, auth: str = "user") -> None:
        with self._lock:
            self.routes.append(Route(method.upper(), pattern, handler, auth,
                                     f"{method.upper()} {pattern}"))

    def get(self, pattern: str, auth: str = "user"):
        return self.route("GET", pattern, auth)

    def post(self, pattern: str, auth: str = "user"):
        return self.route("POST", pattern, auth)

    def put(self, pattern: str, auth: str = "user"):
        return self.route("PUT", pattern, auth)

    def patch(self, pattern: str, auth: str = "user"):
        return self.route("PATCH", pattern, auth)

    def delete(self, pattern: str, auth: str = "user"):
        return self.route("DELETE", pattern, auth)

    def match(self, method: str, path: str):
        allowed_other = None
        for r in self.routes:
            m = r.regex.match(path)
            if m:
                if r.method == method:
                    return r, m.groupdict()
                allowed_other = allowed_other or r.method
        if allowed_other:
            raise ApiError(405, "method_not_allowed", f"{method} not allowed on {path}")
        return None, None


# --------------------------------------------------------------------------- static
_MIME = {
    ".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8", ".svg": "image/svg+xml",
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".webp": "image/webp", ".ico": "image/x-icon", ".woff": "font/woff",
    ".woff2": "font/woff2", ".ttf": "font/ttf", ".map": "application/json",
    ".txt": "text/plain; charset=utf-8", ".webmanifest": "application/manifest+json",
}


def serve_static(root: str, path: str, method: str,
                 inject: Callable[[str], str] | None = None,
                 mount: str | None = None) -> Response:
    rel = urllib.parse.unquote(path).lstrip("/")
    if not rel:
        rel = "index.html"
    try:
        full = util.safe_join(root, rel)
    except ValueError:
        raise ApiError(404, "not_found", "not found")
    if os.path.isdir(full):
        full = util.safe_join(root, rel, "index.html")
    if not os.path.isfile(full):
        # 升级兼容：安装时把上一版 dist 的 assets 整体留在 dist/assets.old/
        # （只留 1 个旧版本，加上当前版共 2 版）。浏览器若还拿着旧 index.html，
        # 它引用的 Dashboard-<旧hash>.js 会在这里命中旧版本，200 返回而不是 404。
        # 命中不到就维持原来的 SPA fallback / 404 语义，绝不把不存在的资源
        # 伪装成 index.html（那会让 <script type=module> 拿到 HTML 报语法错）。
        if rel.startswith("assets/"):
            try:
                old = util.safe_join(root, "assets.old", rel[len("assets/"):])
            except ValueError:
                old = ""
            if old and os.path.isfile(old):
                return _file_response(old, rel, method, cache=True,
                                      inject=inject, mount=mount)
        # SPA fallback: unknown non-asset path renders the app shell
        if "." not in posixpath.basename(rel):
            idx = os.path.join(root, "index.html")
            if os.path.isfile(idx):
                return _file_response(idx, "index.html", method, cache=False,
                                      inject=inject, mount=mount)
        raise ApiError(404, "not_found", f"not found: {path}")
    cache = bool(re.search(r"/assets/[^/]+-[A-Za-z0-9_-]{8}\.", rel))
    return _file_response(full, rel, method, cache=cache, inject=inject, mount=mount)


def _file_response(full: str, rel: str, method: str, cache: bool,
                   inject: Callable[[str], str] | None = None,
                   mount: str | None = None) -> Response:
    ext = os.path.splitext(full)[1].lower()
    ctype = _MIME.get(ext) or mimetypes.guess_type(full)[0] or "application/octet-stream"
    st = os.stat(full)
    with open(full, "rb") as fh:
        data = fh.read()
    if rel.endswith(".html"):
        # 子路径挂载：把 <base href="/"> 改写成 /pcc/，让相对静态资源与 SPA
        # 深层路由都能正确解析。未挂载时保持原样。
        text = data.decode("utf-8", errors="replace")
        if mount is None:
            mount = _mount_path()
        if mount:
            text = text.replace('<base href="/"', f'<base href="{mount}/"')
        # 外观注入（admin 配置的主色/品牌名）：CSP 不允许内联脚本，
        # 所以在服务端把 CSS 变量与 <title> 写进首屏 HTML，避免闪色。
        if inject is not None:
            try:
                text = inject(text)
            except Exception:  # noqa: BLE001 - 外观注入失败不能让整页 500
                pass
        data = text.encode("utf-8")
    headers = [
        ("Cache-Control", "public, max-age=31536000, immutable" if cache else "no-cache"),
        ("Last-Modified", email.utils.formatdate(st.st_mtime, usegmt=True)),
        ("ETag", f'"{int(st.st_mtime)}-{st.st_size}"'),
    ]
    if rel.endswith((".html", ".webmanifest")):
        headers.append(("Content-Security-Policy",
                        "default-src 'self'; img-src 'self' data: blob:; "
                        "style-src 'self' 'unsafe-inline'; script-src 'self'; "
                        "connect-src 'self'"))
    return Response(status=200, body=data if method != "HEAD" else b"",
                    content_type=ctype, headers=headers)


# --------------------------------------------------------------------------- SSE
def sse_event(data: Any, event: str | None = None, id: str | None = None) -> bytes:
    out = ""
    if id:
        out += f"id: {id}\n"
    if event:
        out += f"event: {event}\n"
    text = data if isinstance(data, str) else util.dumps(data)
    for line in text.split("\n"):
        out += f"data: {line}\n"
    return (out + "\n").encode("utf-8")


# --------------------------------------------------------------------------- server
class _Handler(BaseHTTPRequestHandler):
    #: BaseHTTPRequestHandler 用它给连接设置超时；超时后走 handle_timeout → 关闭连接
    timeout = 30

    def handle_timeout(self):  # noqa: D401
        try:
            self.connection.close()
        except OSError:
            pass

    server_version = "PCC/1.0"
    sys_version = ""
    protocol_version = "HTTP/1.1"

    # silence default logging; we do our own
    def log_message(self, fmt, *args):
        pass

    def log_error(self, fmt, *args):
        pass

    # ---------------------------------------------------------------- dispatch
    def _client_ip(self) -> str:
        """真实来源 IP。

        Phase 0 审计发现：旧实现无条件信任 ``X-Forwarded-For``，任何客户端都能
        伪造它改写审计日志。现在只有同时满足以下条件才采信代理头：
          1. 配置里显式开启 ``PCC_TRUST_PROXY_HEADER``
          2. TCP 对端本身是可信代理（``PCC_TRUSTED_PROXIES``，默认仅回环）
        """
        peer = self.client_address[0] if self.client_address else ""
        try:
            from .config import CONFIG
            trusted = CONFIG.trust_proxy_header
            peers = {p.strip() for p in (CONFIG.trusted_proxies or "").split(",") if p.strip()}
        except Exception:  # noqa: BLE001
            trusted, peers = False, set()
        if trusted and peer in peers:
            for h in ("x-real-ip", "x-forwarded-for"):
                v = self.headers.get(h)
                if v:
                    return v.split(",")[0].strip()
        return peer

    def _read_body(self) -> bytes:
        te = (self.headers.get("transfer-encoding") or "").lower()
        if "chunked" in te:
            chunks = []
            total = 0
            while True:
                line = self.rfile.readline(65536).strip()
                if not line:
                    break
                try:
                    size = int(line.split(b";")[0], 16)
                except ValueError:
                    break
                if size == 0:
                    self.rfile.readline(65536)
                    break
                total += size
                if total > MAX_AGENT_BODY:
                    raise ApiError(413, "payload_too_large", "request body too large")
                chunks.append(self.rfile.read(size))
                self.rfile.readline(65536)
            return b"".join(chunks)
        try:
            length = int(self.headers.get("content-length") or 0)
        except ValueError:
            length = 0
        if length > MAX_AGENT_BODY:
            raise ApiError(413, "payload_too_large", "request body too large")
        if length <= 0:
            return b""
        return self.rfile.read(length)

    def _build_request(self) -> Request:
        req = Request()
        parsed = urllib.parse.urlsplit(self.path)
        req.raw_path = self.path
        req.path = urllib.parse.unquote(parsed.path) or "/"
        req.query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        req.method = self.command.upper()
        req.headers = {k.lower(): v for k, v in self.headers.items()}
        req.peer = self.client_address[0] if self.client_address else ""
        # 测试/嵌入式 handler 可能没有 connection；真实连接仍是 SSLSocket。
        req.is_tls = isinstance(getattr(self, "connection", None), ssl.SSLSocket)
        req.client_ip = self._client_ip()
        req.body = self._read_body()
        parse_cookies_into(req, self.headers.get("cookie") or "")
        return req

    def _run(self, method: str):
        app: "App" = self.server.app  # type: ignore[attr-defined]
        t0 = time.time()
        # WebSocket 升级：必须在普通路由之前处理（普通路由只能返回字节流）
        if (self.headers.get("Upgrade") or "").lower() == "websocket":
            if self._try_ws(app):
                return
        try:
            req = self._build_request()
        except ApiError as e:
            error_response(e.status, e.code, e.message).send(self)
            return
        except Exception as e:  # noqa: BLE001
            error_response(400, "bad_request", str(e)).send(self)
            return

        try:
            resp = app.handle(req)
        except ApiError as e:
            resp = error_response(e.status, e.code, e.message, e.detail)
        except BrokenPipeError:
            return
        except Exception as e:  # noqa: BLE001
            import traceback
            traceback.print_exc()
            resp = error_response(500, "internal_error", "internal server error",
                                  {"exception": type(e).__name__})
        if req is not None:
            apply_security_headers(resp, req)
        resp.send(self)
        dur = (time.time() - t0) * 1000
        if dur > 1500 or resp.status >= 500:
            safe_path = _log_safe_path(req.path)
            sys.stderr.write(f"[pcc] {method} {safe_path} -> {resp.status} {dur:.0f}ms\n")

    def _try_ws(self, app: "App") -> bool:
        """匹配 ws 路由 → Origin 校验 → 认证 → 交给 handler 接管 socket。

        **Origin 在框架层统一校验**（F2 / 情报报告 D3）：以前只有 PTY 路由自己
        查，`web.py::_try_ws` 与 `ws.py::handshake` 都只看 cookie —— 任何**新**
        WS 路由都会默认裸奔（CSWSH）。现在的位置是「路由命中之后、认证与
        handler 之前」：

          * 覆盖**全部** ws 路由（不是某一条的自查）；
          * 跨站请求在 handler 消费一次性 ticket **之前**就被拒绝，
            恶意 Origin 烧不掉合法 ticket。

        实现只有一份：``pcc.ws.check_origin()``。没有 Origin 的非浏览器客户端
        （curl／本机测试）仍放行 —— 有意的可用性取舍（见 docs/25 §T4）。
        """
        parsed = urllib.parse.urlsplit(self.path)
        headers = {k.lower(): v for k, v in self.headers.items()}
        req = Request()
        req.method = "GET"
        req.raw_path = self.path
        req.query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        req.headers = headers
        req.peer = self.client_address[0] if self.client_address else ""
        req.is_tls = isinstance(getattr(self, "connection", None), ssl.SSLSocket)
        req.client_ip = self._client_ip()
        req.body = b""
        # ws 路由同样要剥掉挂载前缀：反代不剥前缀（方式 A）时，升级请求到达
        # 这里仍是 /pcc/api/pty/sessions/.../ws。
        mount = request_mount(req)
        req.ctx["mount"] = mount
        path = strip_mount(urllib.parse.unquote(parsed.path) or "/", mount)
        req.path = path
        routes = getattr(app, "ws_routes", None) or []
        for rx, fn in routes:
            m = rx.match(path)
            if not m:
                continue
            from . import ws as wsmod
            ok, why = wsmod.check_origin(self.headers)
            if not ok:
                sys.stderr.write(f"[pcc] ws upgrade rejected: {why}\n")
                error_response(403, "bad_origin",
                               "websocket origin not allowed (same-origin required)"
                               ).send(self)
                return True
            req.params = m.groupdict()
            parse_cookies_into(req, self.headers.get("cookie") or "")
            try:
                app.auth.authenticate_user(req)
            except ApiError as e:
                error_response(e.status, e.code, e.message).send(self)
                return True
            try:
                fn(self, req, **(m.groupdict() or {}))
            except Exception:  # noqa: BLE001
                import traceback
                traceback.print_exc()
                try:
                    self.send_response(500)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                except Exception:
                    pass
            return True
        return False

    def do_GET(self):  # noqa: N802
        self._run("GET")

    def do_HEAD(self):  # noqa: N802
        self._run("HEAD")

    def do_POST(self):  # noqa: N802
        self._run("POST")

    def do_PUT(self):  # noqa: N802
        self._run("PUT")

    def do_PATCH(self):  # noqa: N802
        self._run("PATCH")

    def do_DELETE(self):  # noqa: N802
        self._run("DELETE")

    def do_OPTIONS(self):  # noqa: N802
        self.send_response(204)
        self.send_header("Allow", "GET, POST, PUT, PATCH, DELETE, OPTIONS")
        self.send_header("Content-Length", "0")
        self.end_headers()


# --------------------------------------------------------------------------- limits
#: 503 响应体：给出机器可读的 code 与人类可读的 message（不要回一个空 body）。
BUSY_BODY = b'{"error": {"code": "busy", "message": "server is at capacity, retry shortly"}}'


class ConcurrencyLimiter:
    """全局并发上限 + 每 IP 连接上限（F3 / 情报报告 D1：Slowloris 族）。

    为什么两层：
      * 全局上限（``BoundedSemaphore``）防"慢连接把工作线程吃干"；
      * 每 IP 上限防"单个来源开几百条连接占满全局额度"（一个人拖垮所有人）。

    只做计数、不做任何 I/O，超限方由调用方回 503 + ``Retry-After``。
    每 IP 计数用 **TCP 对端地址**，不采信 ``X-Forwarded-For`` ——
    限流阈值不能被一个可伪造的请求头绕过去。
    """

    def __init__(self, max_total: int = 64, max_per_ip: int = 16,
                 retry_after: int = 1):
        self.max_total = max(0, int(max_total))
        self.max_per_ip = max(0, int(max_per_ip))
        self.retry_after = max(1, int(retry_after))
        self._lock = threading.Lock()
        self._sem = (threading.BoundedSemaphore(self.max_total)
                     if self.max_total > 0 else None)
        self._per_ip: dict[str, int] = {}
        self._total = 0
        self.rejected_total = 0
        self.rejected_per_ip = 0

    def admit(self, ip: str) -> bool:
        """占一个名额；返回 False 表示超限（调用方应回 503）。"""
        ip = (ip or "").strip() or "-"
        with self._lock:
            if self.max_per_ip > 0 and self._per_ip.get(ip, 0) >= self.max_per_ip:
                self.rejected_per_ip += 1
                return False
            if self._sem is not None and not self._sem.acquire(blocking=False):
                self.rejected_total += 1
                return False
            self._per_ip[ip] = self._per_ip.get(ip, 0) + 1
            self._total += 1
            return True

    def release(self, ip: str) -> None:
        """归还名额；未 admit 就 release 是无害 no-op（绝不把信号量补多）。"""
        ip = (ip or "").strip() or "-"
        with self._lock:
            n = self._per_ip.get(ip, 0)
            if n <= 0:
                return
            if n == 1:
                self._per_ip.pop(ip, None)      # 归零就删键：字典不能无界增长
            else:
                self._per_ip[ip] = n - 1
            self._total -= 1
            if self._sem is not None:
                self._sem.release()

    def snapshot(self) -> dict:
        with self._lock:
            return {"in_flight": self._total, "max_total": self.max_total,
                    "max_per_ip": self.max_per_ip, "ips": len(self._per_ip),
                    "rejected_total": self.rejected_total,
                    "rejected_per_ip": self.rejected_per_ip}


_LIMITER: "ConcurrencyLimiter | None" = None
_LIMITER_LOCK = threading.Lock()


def limiter() -> "ConcurrencyLimiter":
    """进程级限流器（按 ``PCC_MAX_CONCURRENCY`` / ``PCC_MAX_CONN_PER_IP`` 构造）。"""
    global _LIMITER
    if _LIMITER is None:
        with _LIMITER_LOCK:
            if _LIMITER is None:
                try:
                    from .config import CONFIG
                    total = getattr(CONFIG, "max_concurrency", 64)
                    per_ip = getattr(CONFIG, "max_conn_per_ip", 16)
                    retry = getattr(CONFIG, "busy_retry_after", 1)
                except Exception:  # noqa: BLE001
                    total, per_ip, retry = 64, 16, 1
                _LIMITER = ConcurrencyLimiter(total, per_ip, retry)
    return _LIMITER


def use_limiter(new_limiter: "ConcurrencyLimiter | None") -> "ConcurrencyLimiter | None":
    """替换进程级限流器（配置变化/测试隔离用）；返回旧的。"""
    global _LIMITER
    with _LIMITER_LOCK:
        old, _LIMITER = _LIMITER, new_limiter
    return old


def reset_limiter() -> None:
    """回到"下一次调用时按当前 CONFIG 重建"的状态。"""
    use_limiter(None)


def busy_response(retry_after: int = 1) -> Response:
    """超限响应（503 + Retry-After）。不含任何请求相关信息。"""
    return json_response(
        {"error": {"code": "busy",
                   "message": "server is at capacity, retry shortly"}},
        status=503,
        headers=[("Retry-After", str(max(1, int(retry_after))))])


def send_busy(sock, retry_after: int = 1) -> None:
    """在裸 socket 上直接写 503（此刻连请求行都还没读，没有 handler 可用）。

    刻意手写字节而不是走 ``Response.send``：拒绝路径必须**零依赖、零解析**，
    否则 Slowloris 只要发半行请求就能让拒绝路径自己也阻塞。
    """
    head = ("HTTP/1.1 503 Service Unavailable\r\n"
            "Content-Type: application/json; charset=utf-8\r\n"
            f"Retry-After: {max(1, int(retry_after))}\r\n"
            "Connection: close\r\n"
            f"Content-Length: {len(BUSY_BODY)}\r\n\r\n")
    try:
        sock.sendall(head.encode("ascii") + BUSY_BODY)
    except OSError:
        pass

class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 128

    #: 单个连接的读写超时。防止半开连接长期占用工作线程。
    request_timeout = 30.0
    #: TLS 握手超时。必须远小于 request_timeout：
    #: 实测有客户端连上后不做握手就断开，若在 accept 循环里握手会把整个服务卡死。
    handshake_timeout = 10.0

    def __init__(self, addr, app: "App", tls: tuple[str, str] | None = None):
        self.app = app
        self.tls_ctx = None
        if tls:
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.minimum_version = ssl.TLSVersion.TLSv1_2
            ctx.load_cert_chain(tls[0], tls[1])
            self.tls_ctx = ctx
        super().__init__(addr, _Handler)

    def process_request_thread(self, request, client_address):
        """在**工作线程**里完成 TLS 握手，并受全局/每 IP 并发上限约束（F3）。

        历史问题：把监听 socket 直接 wrap 成 TLS 后，握手发生在 accept 循环中，
        只要有一个客户端连上不握手（或握手到一半断开），整个服务就会停止响应。
        改为每连接在工作线程里握手：坏连接只影响它自己那个线程。

        并发上限（F3 / 情报报告 D1）：超限时**直接**回 503 + Retry-After 并关
        连接 —— 不读请求、不做 TLS 握手、不进入认证。这条路径上没有任何
        scrypt，攻击者花一条 TCP 连接换不到一点 CPU。TLS 监听时无法在未握手
        的 socket 上说 HTTP，只能直接关闭（换成"挂住"更糟）。

        每 IP 计数用 TCP 对端地址；``X-Forwarded-For`` 是攻击者可写的，
        不能用来决定限流阈值。
        """
        ip = client_address[0] if client_address else ""
        lim = limiter()
        if not lim.admit(ip):
            try:
                request.settimeout(1.0)
            except OSError:
                pass
            if self.tls_ctx is None:
                send_busy(request, lim.retry_after)
            try:
                request.close()
            except OSError:
                pass
            return
        try:
            self._serve_connection(request, client_address)
        finally:
            lim.release(ip)

    def _serve_connection(self, request, client_address):
        """真正的连接处理（TLS 握手 + 交给 handler）。"""
        if self.tls_ctx is not None:
            try:
                request.settimeout(self.handshake_timeout)
                request = self.tls_ctx.wrap_socket(request, server_side=True)
            except (ssl.SSLError, OSError, TimeoutError):
                try:
                    request.close()
                except OSError:
                    pass
                return
        try:
            request.settimeout(self.request_timeout)
        except OSError:
            pass
        super().process_request_thread(request, client_address)

    def server_bind(self):
        try:
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        except OSError:
            pass
        super().server_bind()


#: 首次登录强制改密期间仍然允许的端点（否则用户无法自助改密）
_MUST_CHANGE_ALLOW = (
    "/api/me",
    "/api/me/password",
    "/api/auth/logout",
    "/api/auth/login",
    "/api/health",
    "/api/bootstrap",
    "/api/setup",
)


def _MUST_CHANGE_ALLOWED(path: str) -> bool:
    return any(path == p or path.startswith(p + "/") for p in _MUST_CHANGE_ALLOW)


# --------------------------------------------------------------------------- TLS / headers
def request_is_https(req: "Request | None") -> bool:
    """Whether the *browser-visible* request is HTTPS.

    Trust boundary: ``is_tls`` comes from the actual accepted connection (not
    a header).  ``X-Forwarded-Proto`` is honored only when
    ``PCC_TRUST_PROXY_HEADER=1`` and the TCP peer is in
    ``PCC_TRUSTED_PROXIES``.  An arbitrary public client cannot set this.
    """
    if req is None:
        return False
    if bool(getattr(req, "is_tls", False)):
        return True
    try:
        from .config import CONFIG
        trusted = bool(CONFIG.trust_proxy_header)
        peers = {p.strip() for p in (CONFIG.trusted_proxies or "").split(",")
                 if p.strip()}
    except Exception:  # noqa: BLE001
        return False
    if not trusted:
        return False
    peer = str(getattr(req, "peer", "") or "").strip()
    if not peer or peer not in peers:
        return False
    proto = (req.header("x-forwarded-proto") or "").split(",")[0].strip().lower()
    return proto == "https"


def security_headers_for(req: "Request | None") -> list[tuple[str, str]]:
    """Extra security headers applied to every HTTP response."""
    headers: list[tuple[str, str]] = [
        ("Permissions-Policy", "camera=(), microphone=(), geolocation=()"),
    ]
    if request_is_https(req):
        try:
            from .config import CONFIG
            max_age = int(CONFIG.hsts_max_age or 0)
            include = bool(CONFIG.hsts_include_subdomains)
        except Exception:  # noqa: BLE001
            max_age, include = 0, False
        if max_age > 0:
            value = f"max-age={max_age}"
            if include:
                value += "; includeSubDomains"
            headers.append(("Strict-Transport-Security", value))
    return headers


def apply_security_headers(resp: "Response", req: "Request | None") -> "Response":
    """Append security headers without overwriting handler-set ones."""
    existing = {str(k).lower() for k, _v in (resp.headers or [])}
    for name, value in security_headers_for(req):
        if name.lower() not in existing:
            resp.headers.append((name, value))
    return resp


def _mount_path() -> str:
    """配置里的子路径挂载前缀（'' 或 '/pcc'）。读取失败时按未挂载处理。"""
    try:
        from .config import CONFIG
        return CONFIG.mount_path
    except Exception:  # noqa: BLE001
        return ""


_XFP_RE = re.compile(r"^/[A-Za-z0-9._~-]+(?:/[A-Za-z0-9._~-]+)*$")


def normalize_mount(raw: str) -> str:
    """把用户/反代给的前缀规范化成 '' 或 '/a/b'；不像路径的一律当没配。"""
    p = (raw or "").strip()
    if not p or p == "/":
        return ""
    if not p.startswith("/"):
        p = "/" + p
    p = p.rstrip("/")
    if ".." in p.split("/") or not _XFP_RE.match(p):
        return ""
    return p


def request_mount(req: "Request" | None = None) -> str:
    """**本请求**的对外前缀（浏览器看到的那一段）。

    优先级：
      1. ``PCC_BASE_PATH``（显式配置，永远最可信）
      2. ``X-Forwarded-Prefix``（反代剥掉前缀后告诉应用"外面是什么"）

    为什么需要第 2 条：反代剥前缀时，上游看到的路径里已经没有那一段，应用
    光靠自己永远猜不出浏览器地址栏长什么样 —— 生成的 ``<base href>``、
    Cookie ``Path``、WebSocket 路径、订阅链接全会指错地方（实测：静态资源
    与 API 全 404）。这是"剥前缀 + 不设 base path"部署方式的唯一解法。
    只采信**可信代理**（默认仅回环）传来的头，避免公网客户端伪造前缀。
    """
    mount = _mount_path()
    if mount:
        return mount
    if req is None:
        return ""
    raw = (req.header("x-forwarded-prefix") or "").strip()
    if not raw:
        return ""
    peer = getattr(req, "peer", "") or ""
    try:
        from .config import CONFIG
        peers = {p.strip() for p in (CONFIG.trusted_proxies or "").split(",") if p.strip()}
    except Exception:  # noqa: BLE001
        peers = set()
    if peer not in peers:
        return ""
    return normalize_mount(raw)


def strip_mount(path: str, mount: str | None = None) -> str:
    """把请求路径里的挂载前缀去掉：``/pcc/api/health`` → ``/api/health``。

    HTTP 路由与 WebSocket 升级**必须走同一套**剥前缀逻辑：只给普通路由剥、
    忘了 ws 路由，就会出现"页面能开、网页终端 404"这种半残状态（历史缺口）。
    未挂载时原样返回；``/pcc`` 这种无尾斜杠的入口映射到 ``/``。
    反代已经剥过前缀时这里天然是空操作（路径不以 mount 开头）。
    """
    if mount is None:
        mount = _mount_path()
    if not mount:
        return path
    if path == mount:
        return "/"
    if path.startswith(mount + "/"):
        return path[len(mount):] or "/"
    return path


class App:
    """Owns the router plus the auth/CSRF hooks and error mapping."""

    def __init__(self, router: Router, auth, ws_routes=None):
        self.router = router
        self.auth = auth  # AuthManager
        self.ws_routes = ws_routes or []

    def handle(self, req: Request) -> Response:
        method = "GET" if req.method == "HEAD" else req.method

        # 子路径挂载：经 Nginx 反代到 https://host/pcc/ 时剥掉前缀再匹配路由。
        # 也兼容未剥前缀的直连 /api/ 调用（strip_mount 对无前缀路径原样返回）。
        mount = request_mount(req)
        req.ctx["mount"] = mount
        req.path = strip_mount(req.path, mount)

        route, params = self.router.match(method, req.path)
        if route is None:
            if self.router.static_dir and not req.path.startswith("/api/"):
                return apply_security_headers(
                    serve_static(self.router.static_dir, req.path, req.method,
                                 inject=getattr(self.router, "html_inject", None),
                                 mount=mount), req)
            raise ApiError(404, "not_found", f"no route for {req.path}")
        req.params = params or {}
        req.route = route
        req.handler = route.handler

        # ---- authentication / CSRF
        if route.auth == "user":
            self.auth.authenticate_user(req)
            self.auth.check_csrf(req)
        elif route.auth == "admin":
            self.auth.authenticate_user(req)
            self.auth.check_csrf(req)
            self.auth.require_admin(req)
        elif route.auth == "public":
            pass
        elif route.auth == "optional":
            self.auth.try_authenticate_user(req)

        # ---- 首次登录强制改密：除白名单外一律拒绝
        if req.ctx.get("must_change_password") and not _MUST_CHANGE_ALLOWED(req.path):
            raise ApiError(403, "must_change_password",
                           "the initial password must be changed before using this API")

        result = route.handler(req, **(params or {}))
        if isinstance(result, Response):
            return apply_security_headers(result, req)
        if result is None:
            return apply_security_headers(Response(status=204, body=b""), req)
        return apply_security_headers(json_response(result), req)


def serve(app: App, host: str, port: int, tls: tuple[str, str] | None = None,
          ready_cb=None) -> _Server:
    srv = _Server((host, port), app, tls)
    scheme = "https" if tls else "http"
    shown = "::" if host in ("0.0.0.0", "::", "") else host
    print(f"[pcc] listening on {scheme}://{shown}:{port}", flush=True)
    if ready_cb:
        ready_cb(srv)
    try:
        srv.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        print("[pcc] shutting down", flush=True)
    finally:
        srv.server_close()
    return srv
