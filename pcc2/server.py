"""PCC v2 Web panel + API + MCP. Stdlib only, same core as terminal panel."""
from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import math
import os
import secrets
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

from . import core, oplog

ROLE = os.environ.get("PCC_ROLE", "server")
CATMI_ROOT = os.environ.get("CATMI_ROOT", "/root/catmi")


def _default_state_dir() -> str:
    # 统一布局：$CATMI_ROOT/pcc/{server,client}/state（角色分工）。
    # 还没迁移的机器上若新状态不存在、旧 /var/lib 状态在位，先沿用旧的，
    # 保证新代码直跑不丢管理员登录；install.sh 迁移后 env 显式指向新根。
    new = os.path.join(CATMI_ROOT, "pcc", ROLE, "state")
    legacy = "/var/lib/proxy-control-center"
    if not os.path.exists(os.path.join(new, "pcc2.json")) \
            and os.path.exists(os.path.join(legacy, "pcc2.json")):
        return legacy
    return new


STATE_DIR = os.environ.get("PCC_STATE_DIR") or _default_state_dir()


def _env_port() -> int:
    default = 8788 if ROLE == "server" else 8789
    raw = (os.environ.get("PCC_PORT") or "").strip()
    if not raw:
        return default
    try:
        val = int(raw)
    except ValueError:
        val = 0
    if not 1 <= val <= 65535:
        print(f"warning: PCC_PORT={raw!r} 非法，回落 {default}", flush=True)
        return default
    return val


PORT = _env_port()
BIND = os.environ.get("PCC_BIND", "0.0.0.0")
_lock = threading.Lock()


def _state_path():
    return os.path.join(STATE_DIR, "pcc2.json")


def _normalize_state(state) -> dict:
    """旧/损坏状态自愈：非 dict、admin 缺字段、session 残缺都不能拖垮服务，
    未知字段原样保留（向前兼容）。admin 不完整时视为无 admin，由
    ensure_admin 走 v1 迁移或生成初始密码。"""
    if not isinstance(state, dict):
        return {}
    admin = state.get("admin")
    if not (isinstance(admin, dict) and admin.get("username")
            and isinstance(admin.get("password"), str) and admin["password"]):
        state.pop("admin", None)
    sessions = state.get("sessions")
    if not isinstance(sessions, dict):
        state["sessions"] = {}
    else:
        state["sessions"] = {
            k: v for k, v in sessions.items()
            if isinstance(v, dict) and isinstance(v.get("exp"), (int, float))}
    return state


def load_state() -> dict:
    try:
        with open(_state_path(), encoding="utf-8") as fh:
            return _normalize_state(json.load(fh))
    except json.JSONDecodeError:
        # 损坏文件先备份再回落空状态：绝不静默覆盖丢掉原管理员/令牌，
        # 备份留给人工恢复（.bak-corrupt 只留一份最新）。
        try:
            os.replace(_state_path(), _state_path() + ".bak-corrupt")
        except OSError:
            pass
        return {}
    except OSError:
        return {}


def save_state(state: dict) -> None:
    os.makedirs(STATE_DIR, exist_ok=True)
    tmp = _state_path() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(state, fh)
    os.chmod(tmp, 0o600)
    os.replace(tmp, _state_path())


def hash_password(pw: str) -> str:
    salt = secrets.token_bytes(16)
    # dklen=32 to match the v1 format (server/pcc/security.py) so migrated
    # and newly-created hashes are interchangeable.
    dk = hashlib.scrypt(pw.encode(), salt=salt, n=16384, r=8, p=1,
                        dklen=32, maxmem=64 * 1024 * 1024)
    b64 = lambda b: base64.urlsafe_b64encode(b).decode().rstrip("=")  # noqa: E731
    return f"scrypt$16384$8$1${b64(salt)}${b64(dk)}"


def verify_password(pw: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt, dk = stored.split("$")
        if scheme != "scrypt":
            return False
        pad = lambda s: base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))  # noqa: E731
        want = pad(dk)
        # dklen must follow the stored hash: v1 hashes are 32 bytes, while
        # hashlib.scrypt defaults to 64 -- omitting dklen made every
        # migrated v1 admin fail login with "wrong password".
        got = hashlib.scrypt(pw.encode(), salt=pad(salt), n=int(n), r=int(r),
                             p=int(p), dklen=len(want),
                             maxmem=64 * 1024 * 1024)
        return hmac.compare_digest(got, want)
    except Exception:  # noqa: BLE001
        return False


def migrate_old_admin(state: dict) -> bool:
    """Carry the v1 admin (scrypt hash in pcc.db) over so logins keep working."""
    db = os.path.join(STATE_DIR, "pcc.db")
    if not os.path.exists(db):
        return False
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        row = con.execute(
            "SELECT username,password,must_change_password FROM users "
            "WHERE role='admin' AND disabled=0 ORDER BY id LIMIT 1").fetchone()
        con.close()
    except sqlite3.Error:
        return False
    if not row:
        return False
    state["admin"] = {"username": row[0], "password": row[1],
                      "must_change": bool(row[2])}
    return True


def ensure_admin() -> str | None:
    """Returns generated initial password, or None if admin already exists."""
    with _lock:
        state = load_state()
        if state.get("admin"):
            return None
        if migrate_old_admin(state):
            save_state(state)
            return None
        pw = secrets.token_urlsafe(18)
        state["admin"] = {"username": "admin", "password": hash_password(pw),
                          "must_change": True}
        save_state(state)
        return pw


# Login rate limiting: in-memory sliding windows (restart clears them).
# per-IP+username 5 failures/5min and per-IP 20/15min return 429;
# per-username alone only adds delay, never a hard lock, so an attacker
# cannot lock the real admin out by spraying failures.
_login_failures: dict = {}
_login_lock = threading.Lock()
_LOGIN_PAIR_LIMIT, _LOGIN_PAIR_WINDOW = 5, 300
_LOGIN_IP_LIMIT, _LOGIN_IP_WINDOW = 20, 900
_LOGIN_MAX_KEYS = 4096


def _truthy_env(name: str) -> bool:
    return (os.environ.get(name) or "").strip().lower() in ("1", "true", "yes")


def _client_ip(handler) -> str:
    # Forwarded headers are only trusted behind an explicit opt-in:
    # the panel is also reachable directly, where XFF is forgeable.
    if _truthy_env("PCC_TRUST_PROXY"):
        xff = handler.headers.get("X-Forwarded-For", "")
        candidate = xff.rsplit(",", 1)[-1].strip() if xff else ""
        try:
            return str(ipaddress.ip_address(candidate))
        except ValueError:
            pass  # malformed header: fail closed to the socket address
    return handler.client_address[0]


def _cookie_secure(handler) -> bool:
    if _truthy_env("PCC_COOKIE_SECURE"):
        return True
    if _truthy_env("PCC_TRUST_PROXY"):
        proto = handler.headers.get("X-Forwarded-Proto", "")
        return proto.rsplit(",", 1)[-1].strip().lower() == "https"
    return False


def _session_cookie(handler, token: str) -> str:
    secure = "; Secure" if _cookie_secure(handler) else ""
    if token:
        return (f"pcc_session={token}; Max-Age=86400; HttpOnly; "
                f"Path=/; SameSite=Lax{secure}")
    # Clearing cookie mirrors the attributes it was set with.
    return f"pcc_session=; Max-Age=0; HttpOnly; Path=/; SameSite=Lax{secure}"


def _prune_login_failures(now: float) -> None:
    for key in list(_login_failures):
        kept = [t for t in _login_failures[key]
                if now - t < _LOGIN_IP_WINDOW]
        if kept:
            _login_failures[key] = kept
        else:
            del _login_failures[key]
    while len(_login_failures) > _LOGIN_MAX_KEYS:
        oldest = min(_login_failures, key=lambda k: _login_failures[k][-1])
        del _login_failures[oldest]


def _login_retry_after(ip: str, username: str, now=None) -> int:
    """Seconds to wait before another login attempt, 0 if allowed."""
    now = time.time() if now is None else now
    user = (username or "").strip().casefold()
    with _login_lock:
        _prune_login_failures(now)
        retry = 0
        pair = [t for t in _login_failures.get((ip, user), [])
                if now - t < _LOGIN_PAIR_WINDOW]
        if len(pair) >= _LOGIN_PAIR_LIMIT:
            retry = max(retry, math.ceil(pair[0] + _LOGIN_PAIR_WINDOW - now))
        by_ip = _login_failures.get((ip, ""), [])
        if len(by_ip) >= _LOGIN_IP_LIMIT:
            retry = max(retry, math.ceil(by_ip[0] + _LOGIN_IP_WINDOW - now))
        return retry


def _record_login_failure(ip: str, username: str, now=None) -> None:
    now = time.time() if now is None else now
    user = (username or "").strip().casefold()
    with _login_lock:
        _prune_login_failures(now)
        _login_failures.setdefault((ip, user), []).append(now)
        _login_failures.setdefault((ip, ""), []).append(now)
        _login_failures.setdefault(("", user), []).append(now)
        _prune_login_failures(now)


def _clear_login_failures(ip: str, username: str) -> None:
    user = (username or "").strip().casefold()
    with _login_lock:
        _login_failures.pop((ip, user), None)


def _session_user(handler):
    cookie = handler.headers.get("Cookie", "")
    token = ""
    for part in cookie.split(";"):
        if part.strip().startswith("pcc_session="):
            token = part.strip().split("=", 1)[1]
    if not token:
        return None
    digest = hashlib.sha256(token.encode()).hexdigest()
    state = load_state()
    sess = state.get("sessions", {}).get(digest)
    if not sess or sess.get("exp", 0) < time.time():
        return None
    return sess


MCP_TOOLS = [
    {"name": "pcc.projects", "description": "列出全部项目与安装状态（只读）",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "pcc.status", "description": "查某项目状态（只读）",
     "inputSchema": {"type": "object", "properties": {
         "project": {"type": "string"}}, "required": ["project"]}},
    {"name": "pcc.matrix", "description": "ARGO×内核协议矩阵（只读）",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "pcc.integration.status", "description": "MCP/电报接入状态（只读）",
     "inputSchema": {"type": "object", "properties": {}}},
]


def integrations_status() -> dict:
    state = load_state()
    return {"ok": True,
            "mcp": {"enabled": bool(state.get("mcp_enabled")),
                    "tools": [t["name"] for t in MCP_TOOLS],
                    "note": "只读工具，Bearer token，默认关闭"},
            "telegram": {"configured": bool(os.environ.get("PCC_TELEGRAM_TOKEN")),
                         "note": "预留对接 MTProxy-bot，token 只走环境变量不进 PCC"}}


class Handler(BaseHTTPRequestHandler):
    server_version = "PCC/2"
    protocol_version = "HTTP/1.1"

    def do_HEAD(self):
        path = urlparse(self.path).path
        if path == "/api/health":
            return self._send(200, b"")
        return self._send(404, b"")

    def log_message(self, fmt, *args):  # quiet, no secrets in logs
        pass

    def _send(self, code, body, ctype="application/json", extra=None):
        data = body if isinstance(body, bytes) else (
            json.dumps(body, ensure_ascii=False).encode()
            if ctype == "application/json" else body.encode())
        self.send_response(code)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _body(self):
        try:
            length = int(self.headers.get("Content-Length", 0))
        except ValueError:
            return {}
        if length < 0 or length > 1_000_000:
            return {}
        try:
            return json.loads(self.rfile.read(length) or b"{}")
        except (ValueError, json.JSONDecodeError):
            return {}

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/api/health":
            return self._send(200, {"ok": True, "version": core.VERSION,
                                    "role": ROLE, "port": PORT})
        if path == "/":
            page = "web.html" if _session_user(self) else "login.html"
            html = os.path.join(os.path.dirname(__file__), page)
            with open(html, encoding="utf-8") as fh:
                return self._send(200, fh.read(), "text/html")
        sess = _session_user(self)
        if not sess:
            return self._send(401, {"ok": False, "reason": "未登录"})
        if path == "/api/me":
            st = load_state()
            if not st.get("admin"):
                return self._send(401, {"ok": False, "reason": "未登录"})
            # 回带会话 csrf：cookie 24h 有效但 csrf 只存 sessionStorage，
            # 浏览器重启/新标签恢复会话时前端靠这里把 csrf 存回去，
            # 否则工作台能进、所有 POST 都 403 CSRF 校验失败。
            return self._send(200, {"ok": True, "role": ROLE, "version": core.VERSION,
                                    "username": st["admin"]["username"],
                                    "csrf": sess.get("csrf", ""),
                                    "must_change": st["admin"].get("must_change", False)})
        if path == "/api/projects":
            return self._send(200, core.describe(ROLE))
        if path == "/api/matrix":
            return self._send(200, {"ok": True, "matrix": core.ARGO_MATRIX})
        if path == "/api/integrations":
            return self._send(200, integrations_status())
        if path == "/api/logs":
            from urllib.parse import parse_qs
            n = (parse_qs(urlparse(self.path).query).get("n") or ["50"])[0]
            return self._send(200, {"ok": True,
                                    "logs": oplog.read(STATE_DIR, n)})
        return self._send(404, {"ok": False, "reason": "not found"})


    def do_POST(self):
        path = urlparse(self.path).path
        body = self._body()
        if path == "/mcp":
            return self._mcp(body)
        if path == "/api/login":
            return self._login(body)
        sess = _session_user(self)
        if not sess:
            return self._send(401, {"ok": False, "reason": "未登录"})
        # Logout exempt from CSRF: a pre-existing cookie session may
        # have no csrf in sessionStorage, and then logout 403s and
        # the session never clears. SameSite=Lax already keeps the
        # cookie off cross-site POSTs.
        if path != "/api/logout" and \
                self.headers.get("X-PCC-CSRF") != sess.get("csrf"):
            oplog.record(STATE_DIR, "web", f"POST {path}", False,
                         {"reason": "CSRF 校验失败"})
            return self._send(403, {"ok": False, "reason": "CSRF 校验失败"})
        # First-login initial password must be changed before any
        # write action; reads stay available so the UI can load.
        admin = load_state().get("admin") or {}
        if admin.get("must_change") and path not in (
                "/api/logout", "/api/password"):
            oplog.record(STATE_DIR, "web", f"POST {path}", False,
                         {"reason": "首次登录请先改密码"})
            return self._send(403, {"ok": False,
                                    "reason": "首次登录请先改密码"})
        if path == "/api/logout":
            # Invalidate server-side too: clearing the cookie alone
            # leaves a copied session token valid until expiry.
            with _lock:
                state = load_state()
                cookie = self.headers.get("Cookie", "")
                for part in cookie.split(";"):
                    if part.strip().startswith("pcc_session="):
                        tok = part.strip().split("=", 1)[1]
                        state.get("sessions", {}).pop(
                            hashlib.sha256(tok.encode()).hexdigest(), None)
                save_state(state)
            return self._send(200, {"ok": True},
                              extra={"Set-Cookie": _session_cookie(self, "")})
        if path == "/api/password":
            return self._password(body)
        if path == "/api/action":
            action = body.get("action", "")
            if action in core.WRITE_ACTIONS and not body.get("confirm"):
                return self._send(400, {"ok": False, "reason": "写操作需 confirm=true"})
            t0 = time.time()
            params = dict(body.get("params") or {})
            params.setdefault("role", ROLE)
            result = core.run_action(body.get("project", ""), action,
                                     params,
                                     dry_run=bool(body.get("dry_run")))
            oplog.record(STATE_DIR, "web",
                         f"action {body.get('project','')} {action}",
                         result.get("ok"),
                         {"dry_run": bool(body.get("dry_run")),
                          "params": body.get("params") or {},
                          "reason": result.get("reason", "")},
                         (time.time() - t0) * 1000)
            # 未安装是可预期状态不是网关故障：409+友好 JSON，
            # 不再 502（catSafety 未装点状态曾报 502）。
            status = 200 if result.get("ok") else \
                (409 if result.get("installed") is False else 502)
            return self._send(status, result)
        if path == "/api/four":
            if not body.get("dry_run") and not body.get("confirm"):
                return self._send(400, {"ok": False, "reason": "写操作需 confirm=true"})
            t0 = time.time()
            result = core.four_in_one(body.get("kind", ""), body.get("role", ROLE),
                                      body.get("url", ""),
                                      dry_run=bool(body.get("dry_run")),
                                      params=body.get("params") or {})
            oplog.record(STATE_DIR, "web", f"four {body.get('kind','')}",
                         result.get("ok"),
                         {"dry_run": bool(body.get("dry_run")),
                          "params": body.get("params") or {},
                          "reason": result.get("reason", "")},
                         (time.time() - t0) * 1000)
            return self._send(200 if result.get("ok") else 502, result)
        if path == "/api/argo":
            if not body.get("dry_run") and not body.get("confirm"):
                return self._send(400, {"ok": False, "reason": "写操作需 confirm=true"})
            t0 = time.time()
            result = core.argo_flow(body.get("kind", "deploy"),
                                    body.get("params") or {},
                                    dry_run=bool(body.get("dry_run")))
            oplog.record(STATE_DIR, "web", f"argo {body.get('kind','deploy')}",
                         result.get("ok"),
                         {"dry_run": bool(body.get("dry_run")),
                          "params": body.get("params") or {},
                          "reason": result.get("reason", "")},
                         (time.time() - t0) * 1000)
            return self._send(200 if result.get("ok") else 502, result)
        if path == "/api/mcp-toggle":
            with _lock:
                state = load_state()
                state["mcp_enabled"] = bool(body.get("enabled"))
                if state["mcp_enabled"] and not state.get("mcp_token"):
                    state["mcp_token"] = secrets.token_urlsafe(32)
                save_state(state)
            return self._send(200, {"ok": True, "enabled": state["mcp_enabled"],
                                    "token": state.get("mcp_token") if state["mcp_enabled"] else None})
        return self._send(404, {"ok": False, "reason": "not found"})

    def _login(self, body):
        state = load_state()
        admin = state.get("admin") or {}
        username = body.get("username", "")
        if not isinstance(username, str):
            username = ""
        ip = _client_ip(self)
        retry = _login_retry_after(ip, username)
        if retry:
            oplog.record(STATE_DIR, "web", "login", False,
                         {"username": username, "reason": "登录尝试过于频繁"})
            return self._send(429, {"ok": False,
                                    "reason": "登录尝试过于频繁，请稍后再试"},
                              extra={"Retry-After": str(retry)})
        if (username.strip() != admin.get("username")
                or not verify_password(body.get("password", ""), admin.get("password", ""))):
            _record_login_failure(ip, username)
            oplog.record(STATE_DIR, "web", "login", False,
                         {"username": username})
            time.sleep(0.5)
            return self._send(401, {"ok": False, "reason": "用户名或密码错误"})
        _clear_login_failures(ip, username)
        token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(24)
        with _lock:
            state = load_state()
            state.setdefault("sessions", {})[
                hashlib.sha256(token.encode()).hexdigest()] = {
                "user": admin["username"], "csrf": csrf, "exp": time.time() + 86400}
            save_state(state)
        oplog.record(STATE_DIR, "web", "login", True,
                     {"username": admin["username"],
                      "must_change": admin.get("must_change", False)})
        return self._send(200, {"ok": True, "csrf": csrf,
                                "must_change": admin.get("must_change", False)},
                          extra={"Set-Cookie": _session_cookie(self, token)})

    def _password(self, body):
        state = load_state()
        if not state.get("admin"):
            return self._send(401, {"ok": False, "reason": "未登录"})
        if not verify_password(body.get("old", ""), state["admin"]["password"]):
            return self._send(401, {"ok": False, "reason": "旧密码错误"})
        if len(body.get("new", "")) < 10:
            return self._send(400, {"ok": False, "reason": "新密码至少 10 位"})
        with _lock:
            state = load_state()
            state["admin"]["password"] = hash_password(body["new"])
            state["admin"]["must_change"] = False
            state["sessions"] = {}
            save_state(state)
        return self._send(200, {"ok": True})

    def _mcp(self, body):
        state = load_state()
        if not state.get("mcp_enabled"):
            return self._send(403, {"jsonrpc": "2.0", "id": body.get("id"),
                                    "error": {"code": -32000, "message": "MCP 未启用"}})
        auth = self.headers.get("Authorization", "")
        if not state.get("mcp_token") or not hmac.compare_digest(
                auth, "Bearer " + state["mcp_token"]):
            return self._send(401, {"jsonrpc": "2.0", "id": body.get("id"),
                                    "error": {"code": -32001, "message": "unauthorized"}})
        method, params = body.get("method"), body.get("params") or {}
        if method == "tools/list":
            result = {"tools": MCP_TOOLS}
        elif method == "tools/call":
            name, args = params.get("name"), params.get("arguments") or {}
            if name == "pcc.projects":
                data = core.describe()
            elif name == "pcc.status":
                data = core.run_action(args.get("project", ""), "status")
            elif name == "pcc.matrix":
                data = {"ok": True, "matrix": core.ARGO_MATRIX}
            elif name == "pcc.integration.status":
                data = integrations_status()
            else:
                return self._send(200, {"jsonrpc": "2.0", "id": body.get("id"),
                                        "error": {"code": -32601, "message": "unknown tool"}})
            result = {"content": [{"type": "text",
                                   "text": json.dumps(data, ensure_ascii=False)}]}
        else:
            return self._send(200, {"jsonrpc": "2.0", "id": body.get("id"),
                                    "error": {"code": -32601, "message": "unknown method"}})
        return self._send(200, {"jsonrpc": "2.0", "id": body.get("id"), "result": result})


def serve():
    ensure_admin()
    ThreadingHTTPServer((BIND, PORT), Handler).serve_forever()
