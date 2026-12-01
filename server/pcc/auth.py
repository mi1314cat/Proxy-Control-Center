"""Request authentication: browser sessions and signed agent requests."""
from __future__ import annotations

import secrets
import threading
import time
import urllib.parse
from typing import TYPE_CHECKING

from . import security, util
from .config import CONFIG
from .db import Database, to_dict
from .util import ApiError

if TYPE_CHECKING:
    from .web import Request

STATE_CHANGING = {"POST", "PUT", "PATCH", "DELETE"}


class AuthManager:
    def __init__(self, db: Database):
        self.db = db
        self.master = security.load_or_create_master_key(CONFIG.secret_path)
        self._nonce_lock = threading.Lock()
        self._nonces: dict[str, float] = {}
        self._fail_lock = threading.Lock()

    # ------------------------------------------------------------------ users
    def user_count(self) -> int:
        return int(self.db.scalar("SELECT COUNT(*) FROM users", (), 0) or 0)

    def create_user(self, username: str, password: str, role: str = "admin") -> int:
        ok, why = security.password_strength_ok(password)
        if not ok:
            raise util.bad_request(why)
        if not util.is_safe_name(username):
            raise util.bad_request("invalid username")
        existing = self.db.q1("SELECT id FROM users WHERE username=?", (username,))
        if existing:
            raise util.conflict("user already exists")
        self.db.insert("users", {
            "username": username, "password": security.hash_password(password),
            "role": role, "created_at": util.now(), "disabled": 0,
        })
        return int(self.db.scalar("SELECT id FROM users WHERE username=?", (username,), 0))

    def set_password(self, user_id: int, password: str) -> None:
        ok, why = security.password_strength_ok(password)
        if not ok:
            raise util.bad_request(why)
        self.db.execute("UPDATE users SET password=?, fail_count=0, locked_until=NULL WHERE id=?",
                        (security.hash_password(password), user_id))
        self.db.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))

    # ------------------------------------------------------------------ login
    def _rate_key(self, username: str, ip: str) -> str:
        return f"{username.lower()}|{ip}"

    def login(self, username: str, password: str, ip: str, ua: str) -> dict:
        now = util.now()
        row = self.db.q1("SELECT * FROM users WHERE username=?", (username,))
        if row is None:
            # constant-ish time to avoid user enumeration through timing
            security.verify_password(password or "x", security.hash_password("dummy-pass-1"))
            self.db.audit(f"user:{username}", "auth.login", ip=ip, result="failed",
                          detail={"reason": "unknown user"})
            raise util.unauthorized("invalid credentials")
        if row["disabled"]:
            raise util.forbidden("account disabled")
        if row["locked_until"] and row["locked_until"] > now:
            wait = int(row["locked_until"] - now)
            raise ApiError(429, "locked", f"too many failed attempts, retry in {wait}s")
        if not security.verify_password(password or "", row["password"]):
            fails = int(row["fail_count"] or 0) + 1
            locked = now + CONFIG.login_lockout_secs if fails >= CONFIG.login_max_failures else None
            self.db.execute("UPDATE users SET fail_count=?, locked_until=? WHERE id=?",
                            (fails, locked, row["id"]))
            self.db.audit(f"user:{username}", "auth.login", ip=ip, result="failed",
                          detail={"fails": fails})
            raise util.unauthorized("invalid credentials")
        self.db.execute("UPDATE users SET fail_count=0, locked_until=NULL, last_login=? WHERE id=?",
                        (now, row["id"]))
        return self._create_session(int(row["id"]), ip, ua)

    def _create_session(self, user_id: int, ip: str, ua: str) -> dict:
        sid = util.new_token(32)
        csrf = util.new_token(24)
        now = util.now()
        self.db.insert("sessions", {
            "id": security.sha256_hex(sid), "user_id": user_id, "csrf": csrf,
            "created_at": now, "last_seen": now,
            "expires_at": now + CONFIG.session_ttl, "ip": ip, "ua": (ua or "")[:300],
        })
        return {"session": sid, "csrf": csrf, "expires_at": now + CONFIG.session_ttl}

    def logout(self, req) -> None:
        sid = req.cookies.get(CONFIG.cookie_name)
        if sid:
            self.db.execute("DELETE FROM sessions WHERE id=?", (security.sha256_hex(sid),))

    # ------------------------------------------------------------------ request auth
    def _session_row(self, req: "Request"):
        sid = req.cookies.get(CONFIG.cookie_name)
        if not sid:
            return None
        row = self.db.q1(
            "SELECT s.*, u.username, u.role, u.disabled FROM sessions s "
            "JOIN users u ON u.id=s.user_id WHERE s.id=?",
            (security.sha256_hex(sid),))
        if row is None:
            return None
        now = util.now()
        if row["expires_at"] < now or row["disabled"]:
            self.db.execute("DELETE FROM sessions WHERE id=?", (row["id"],))
            return None
        if row["last_seen"] + CONFIG.session_idle_ttl < now:
            self.db.execute("DELETE FROM sessions WHERE id=?", (row["id"],))
            return None
        return row

    def try_authenticate_user(self, req) -> bool:
        row = self._session_row(req)
        if row is None:
            return False
        req.ctx["session"] = dict(row)
        req.ctx["user"] = {"id": row["user_id"], "username": row["username"],
                           "role": row["role"]}
        req.ctx["csrf"] = row["csrf"]
        # refresh at most once a minute to keep writes cheap
        if row["last_seen"] + 60 < util.now():
            self.db.execute("UPDATE sessions SET last_seen=? WHERE id=?", (util.now(), row["id"]))
        return True

    def authenticate_user(self, req) -> None:
        if not self.try_authenticate_user(req):
            raise util.unauthorized("authentication required")

    def require_admin(self, req) -> None:
        if req.ctx.get("user", {}).get("role") != "admin":
            raise util.forbidden("admin required")

    def check_csrf(self, req) -> None:
        if req.method not in STATE_CHANGING:
            return
        # agents authenticate by signature; browsers need the double-submit token
        if req.ctx.get("agent"):
            return
        sess = req.ctx.get("session")
        if not sess:
            raise util.unauthorized("authentication required")
        token = req.header("x-csrf-token") or req.header("x-xsrf-token")
        if not token:
            # allow form-encoded fallback for non-JS clients
            if (req.header("content-type") or "").startswith("application/x-www-form-urlencoded"):
                token = req.form().get("_csrf", "")
        if not token or not security.const_eq(token, sess["csrf"]):
            raise ApiError(403, "csrf", "missing or invalid CSRF token")

    # ------------------------------------------------------------------ agents
    def enroll_agent(self, token: str, host_id: str, version: str, platform: str,
                     capabilities: dict) -> dict:
        h = security.sha256_hex(token)
        row = self.db.q1("SELECT * FROM enroll_tokens WHERE token_hash=?", (h,))
        if row is None or row["revoked_at"]:
            raise util.unauthorized("invalid enrollment token")
        if row["expires_at"] and row["expires_at"] < util.now():
            raise util.unauthorized("enrollment token expired")
        # A token stays valid until it expires, so that a lost response on an
        # unreliable link can be retried. Re-use rotates the agent credentials
        # and revokes the previous ones, so only the newest secret works.
        if row["host_id"] != host_id:
            raise util.unauthorized("enrollment token is not valid for this host")
        secret = secrets.token_bytes(32)
        agent_id = util.new_id("agent", 10)
        now = util.now()
        wrapped = security.wrap_secret(self.master, f"agent:{agent_id}", secret)
        # revoke previous credentials FIRST so the new agent is not the one revoked
        self.db.execute(
            "UPDATE agents SET revoked_at=? WHERE host_id=? AND revoked_at IS NULL",
            (now, host_id))
        self.db.insert("agents", {
            "id": agent_id, "host_id": host_id, "secret_wrapped": wrapped,
            "version": version, "platform": platform,
            "capabilities": util.dumps(capabilities or {}), "created_at": now,
            "last_seen": now,
        })
        self.db.execute("UPDATE enroll_tokens SET used_at=COALESCE(used_at,?) WHERE id=?",
                        (now, row["id"]))
        self.db.audit(f"agent:{agent_id}", "agent.enroll", target=host_id)
        return {"agent_id": agent_id, "secret": security.b64e(secret),
                "host_id": host_id, "server_time": now}

    def _nonce_ok(self, nonce: str) -> bool:
        now = util.now()
        with self._nonce_lock:
            if len(self._nonces) > 20000:
                for k, ts in list(self._nonces.items()):
                    if ts < now - 600:
                        del self._nonces[k]
            if nonce in self._nonces:
                return False
            self._nonces[nonce] = now
        return True

    def authenticate_agent(self, req) -> None:
        agent_id = req.header("x-pcc-agent")
        ts_raw = req.header("x-pcc-ts")
        nonce = req.header("x-pcc-nonce")
        sig = req.header("x-pcc-sig")
        if not (agent_id and ts_raw and nonce and sig):
            raise util.unauthorized("missing agent signature headers")
        try:
            ts = int(ts_raw)
        except Exception:
            raise util.unauthorized("bad timestamp")
        if not security.ts_fresh(ts):
            raise ApiError(401, "stale", "clock skew too large; check host time")
        row = self.db.q1("SELECT a.*, h.name AS host_name FROM agents a "
                         "JOIN hosts h ON h.id=a.host_id WHERE a.id=?", (agent_id,))
        if row is None or row["revoked_at"]:
            raise util.unauthorized("unknown or revoked agent")
        secret = security.unwrap_secret(self.master, f"agent:{agent_id}", row["secret_wrapped"])
        if secret is None:
            raise util.unauthorized("agent credentials unusable")
        path = urllib.parse.urlsplit(req.raw_path).path
        if not security.agent_verify(secret, req.method, path, ts, nonce, req.body, sig):
            self.db.audit(f"agent:{agent_id}", "agent.auth", result="failed",
                          detail={"path": path})
            raise util.unauthorized("bad signature")
        if not self._nonce_ok(f"{agent_id}:{nonce}"):
            raise ApiError(401, "replay", "nonce reused")
        host = self.db.q1("SELECT * FROM hosts WHERE id=?", (row["host_id"],))
        if host is None:
            raise util.unauthorized("orphan agent")
        if not host["enabled"]:
            raise util.forbidden("host is disabled in the control center")
        req.ctx["agent"] = dict(row)
        req.ctx["host"] = dict(host)
        req.ctx["secret"] = secret
        # heartbeat bookkeeping (throttled)
        if not row["last_seen"] or row["last_seen"] + 20 < util.now():
            self.db.execute("UPDATE agents SET last_seen=?, last_ip=? WHERE id=?",
                            (util.now(), req.client_ip, agent_id))
            self.db.execute("UPDATE hosts SET updated_at=? WHERE id=?",
                            (util.now(), row["host_id"]))

    def revoke_agent(self, agent_id: str) -> None:
        self.db.execute("UPDATE agents SET revoked_at=? WHERE id=?", (util.now(), agent_id))

    def rotate_agent(self, agent_id: str) -> str:
        raw = secrets.token_bytes(32)
        wrapped = security.wrap_secret(self.master, f"agent:{agent_id}", raw)
        self.db.execute("UPDATE agents SET secret_wrapped=?, rotated_at=? WHERE id=?",
                        (wrapped, util.now(), agent_id))
        return security.b64e(raw)

    def issue_enroll_token(self, host_id: str, ttl: int = 3600, label: str = "") -> str:
        token = util.new_token(32)
        self.db.insert("enroll_tokens", {
            "id": util.new_id("enr", 8), "host_id": host_id,
            "token_hash": security.sha256_hex(token), "label": label,
            "created_at": util.now(), "expires_at": util.now() + ttl,
        })
        return token
