"""请求认证：只处理浏览器会话（已取消 Agent 的签名认证）。"""
from __future__ import annotations

import os
import threading
import time
from typing import TYPE_CHECKING

from . import pwrecovery, security, util
from .config import CONFIG
from .db import Database, to_dict
from .util import ApiError

if TYPE_CHECKING:
    from .web import Request

STATE_CHANGING = {"POST", "PUT", "PATCH", "DELETE"}
#: 未知用户名时用来"陪着算一次"的假口令。假哈希在 AuthManager 构造时算**一次**，
#: 之后每次未知用户登录都复用它：老实现每次现场 ``hash_password()``，等于
#: 任何未认证请求都能让服务端白算一次 scrypt（CPU 放大器）。
DUMMY_PASSWORD = "dummy-pass-1"


class AuthManager:
    def __init__(self, db: Database):
        self.db = db
        self.master = security.load_or_create_master_key(CONFIG.secret_path)
        self._fail_lock = threading.Lock()
        # 未知用户名的"陪跑哈希"：只算这一次（构造期），之后复用。
        # 老实现每次未知用户登录都现场 ``hash_password()`` —— 任何未认证请求
        # 都能让服务端白算一次 scrypt（CPU 放大器）。复用后仍有等时性，但没有
        # "每次请求一次哈希" 的成本。
        self._dummy_hash = security.hash_password(DUMMY_PASSWORD)

    # ------------------------------------------------------------------ users
    def user_count(self) -> int:
        return int(self.db.scalar("SELECT COUNT(*) FROM users", (), 0) or 0)

    def create_user(self, username: str, password: str, role: str = "admin",
                    must_change: bool = False) -> int:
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
            "must_change_password": 1 if must_change else 0,
        })
        return int(self.db.scalar("SELECT id FROM users WHERE username=?", (username,), 0))

    def create_first_admin(self, username: str, password: str,
                           role: str = "admin", must_change: bool = False) -> int:
        """原子地创建「第一个管理员」，只在用户表为空时成功。

        为什么不能用 create_user：`POST /api/setup` 是**公开**端点，旧实现是
        「先 count、再 insert」两步。并发（或同一秒内的两个请求）里两个请求都能
        看到 user_count()==0，于是各自插入一个管理员 —— 首次部署窗口内谁先抢到
        谁就拿到一个永久的 admin 账号（安全审计实测：4 个并发 setup 全部 200）。
        这里用 `BEGIN IMMEDIATE` 把「检查是否已有用户 + 插入」放进同一个写事务，
        SQLite 的写锁让并发请求串行化，后者必然看到已存在而 403。
        """
        ok, why = security.password_strength_ok(password)
        if not ok:
            raise util.bad_request(why)
        if not util.is_safe_name(username):
            raise util.bad_request("invalid username")
        with self.db.tx():
            if self.user_count() > 0:
                raise util.ApiError(403, "already_setup",
                                    "administrator already exists")
            self.db.insert("users", {
                "username": username, "password": security.hash_password(password),
                "role": role, "created_at": util.now(), "disabled": 0,
                "must_change_password": 1 if must_change else 0,
            })
        return int(self.db.scalar("SELECT id FROM users WHERE username=?", (username,), 0))

    def set_password(self, user_id: int, password: str,
                     *, clear_must_change: bool = True,
                     source: str = "web") -> None:
        """设置新密码。``source`` 只用于 root-only 恢复副本里标注"谁改的"。

        ``source`` 取值限定 install|cli|terminal|web（见 ``pwrecovery.SOURCES``）；
        这里不校验调用方身份，因为所有调用方都已经在"能设密码"的权限边界内。
        """
        ok, why = security.password_strength_ok(password)
        if not ok:
            raise util.bad_request(why)
        if clear_must_change:
            self.db.execute(
                "UPDATE users SET password=?, fail_count=0, locked_until=NULL, "
                "must_change_password=0 WHERE id=?",
                (security.hash_password(password), user_id))
            # 改密成功后销毁初始凭据文件（只在文件确属初始管理员时）
            self._destroy_initial_credential(user_id)
        else:
            self.db.execute(
                "UPDATE users SET password=?, fail_count=0, locked_until=NULL WHERE id=?",
                (security.hash_password(password), user_id))
        # 终端可查的 root-only 副本：只记**管理员**的最近一次密码。
        # 关掉 admin.password_recovery 时 record() 自己会跳过并清掉旧文件。
        self._remember_password(user_id, password, source)
        self.db.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))

    def _remember_password(self, user_id: int, password: str, source: str) -> None:
        """写 root-only 恢复副本（失败静默：便利性功能不能拖垮改密本身）。"""
        try:
            row = self.db.q1("SELECT username, role FROM users WHERE id=?", (user_id,))
            if row is not None and row["role"] == "admin":
                pwrecovery.record(self.db, row["username"], password, source)
        except Exception:  # noqa: BLE001
            pass


    def _destroy_initial_credential(self, user_id: int) -> None:
        """删除 ``initial-admin``：它只对"尚未改密的初始管理员"有意义。"""
        path = CONFIG.initial_admin_path
        try:
            row = self.db.q1("SELECT username FROM users WHERE id=?", (user_id,))
            if os.path.isfile(path):
                with open(path, "r", encoding="utf-8") as fh:
                    first = fh.readline().strip()
                # 只在文件对应的就是该用户时删除，避免误删别人的凭据记录
                if not first or first.endswith(f"={row['username']}" if row else "=__none__"):
                    os.remove(path)
                elif row is not None and first == f"username={row['username']}":
                    os.remove(path)
        except OSError:
            pass

    def must_change(self, user_id: int) -> bool:
        v = self.db.scalar("SELECT must_change_password FROM users WHERE id=?",
                           (user_id,), 0)
        return bool(int(v or 0))

    def kick_all(self, user_id: int) -> int:
        """撤销该用户的全部会话。返回受影响条数。"""
        return self.db.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))

    def session_count(self, user_id: int | None = None) -> int:
        if user_id is None:
            return int(self.db.scalar("SELECT COUNT(*) FROM sessions", (), 0) or 0)
        return int(self.db.scalar("SELECT COUNT(*) FROM sessions WHERE user_id=?",
                                  (user_id,), 0) or 0)

    # ------------------------------------------------------------------ login
    def _rate_key(self, username: str, ip: str) -> str:
        return f"{username.lower()}|{ip}"

    # ---- 按来源 IP 的失败计数（与按用户的 fail_count/locked_until 并行）------
    def ip_lock_remaining(self, ip: str) -> int:
        """该 IP 还要等多少秒才能再试（0 = 没锁）。

        为什么不只锁用户：撞库脚本换个用户名就能继续试（未知用户那条路径
        根本没有用户行可锁）。为什么 IP 阈值更高：一个出口 IP 后面可能是
        整间办公室，锁太紧会把无关的人一起关在门外。
        """
        if not ip:
            return 0
        row = self.db.q1("SELECT locked_until FROM login_failures WHERE ip=?", (ip,))
        if row is None or not row["locked_until"]:
            return 0
        remain = int(float(row["locked_until"]) - util.now())
        return remain if remain > 0 else 0

    def _ip_failure(self, ip: str, username: str) -> int:
        """记一次来自该 IP 的失败；触发阈值时落锁并写审计。返回锁定剩余秒数。"""
        if not ip:
            return 0
        now = util.now()
        row = self.db.q1("SELECT * FROM login_failures WHERE ip=?", (ip,))
        window = max(60, int(CONFIG.login_ip_window_secs))
        fails = 1
        first_ts = now
        lock_count = 0
        if row is not None:
            lock_count = int(row["lock_count"] or 0)
            first_ts = float(row["first_ts"] or now)
            last_ts = float(row["last_ts"] or 0)
            # 窗口外重新计数：否则一周前失败过几次的用户永远离阈值差一点
            if last_ts and now - last_ts > window:
                fails = 1
                first_ts = now
            else:
                fails = int(row["fails"] or 0) + 1
        locked_until = None
        if fails >= max(1, int(CONFIG.login_ip_max_failures)):
            locked_until = now + max(60, int(CONFIG.login_ip_lockout_secs))
            lock_count += 1
        if row is None:
            self.db.insert("login_failures", {
                "ip": ip, "fails": fails, "last_user": username,
                "first_ts": first_ts, "last_ts": now,
                "locked_until": locked_until, "lock_count": lock_count,
            })
        else:
            self.db.execute(
                "UPDATE login_failures SET fails=?, last_user=?, first_ts=?, last_ts=?, "
                "locked_until=?, lock_count=? WHERE ip=?",
                (fails, username, first_ts, now, locked_until, lock_count, ip))
        if locked_until:
            self.db.audit("system", "auth.login.ip_locked", target=ip, ip=ip,
                          result="failed",
                          detail={"fails": fails, "user": username,
                                  "lock_seconds": int(CONFIG.login_ip_lockout_secs),
                                  "locks_total": lock_count})
            return int(locked_until - now)
        return 0

    def _ip_success(self, ip: str) -> None:
        if not ip:
            return
        self.db.execute("DELETE FROM login_failures WHERE ip=?", (ip,))

    def login(self, username: str, password: str, ip: str, ua: str) -> dict:
        now = util.now()
        remain = self.ip_lock_remaining(ip)
        if remain:
            self.db.audit(f"user:{username}", "auth.login", ip=ip, result="failed",
                          detail={"reason": "ip locked", "retry_in": remain})
            raise ApiError(429, "ip_locked",
                           f"too many failed attempts from this address, retry in {remain}s")
        row = self.db.q1("SELECT * FROM users WHERE username=?", (username,))
        if row is None:
            # 固定假哈希：抗用户枚举的时间侧信道，但**不再每次现算 scrypt**
            security.verify_password(password or "x", self._dummy_hash)
            self._ip_failure(ip, username)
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
            ip_locked = self._ip_failure(ip, username)
            self.db.audit(f"user:{username}", "auth.login", ip=ip, result="failed",
                          detail={"fails": fails, "ip_locked": bool(ip_locked)})
            raise util.unauthorized("invalid credentials")
        self.db.execute("UPDATE users SET fail_count=0, locked_until=NULL, last_login=? WHERE id=?",
                        (now, row["id"]))
        # 登录成功 = 这个 IP 的凭据是好的，清空它的失败计数（避免正常用户被历史失败连累）
        self._ip_success(ip)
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

    @staticmethod
    def _session_ids(req: "Request") -> list[str]:
        """本次请求里所有可能是会话令牌的值（新名优先，旧名兼容）。

        为什么是**复数**：
          * 浏览器允许同名 Cookie 按 Path 并存（``/`` 与 ``/pcc/``），RFC 6265
            §5.4 把长 Path 排前面；只取一个值会在"新旧 Path 各一条"时挑错，
            表现为登录 200 → /api/me 401 → 停在登录页。
          * Cookie 名迁移（pcc_session → pcc_session_v2）后旧客户端还会带着旧名。
        顺序只影响"先用哪条去查库"，任何一条命中有效会话都算已登录。
        """
        names = [CONFIG.cookie_name, CONFIG.cookie_name_legacy]
        out: list[str] = []
        values = getattr(req, "cookie_values", None) or {}
        for name in names:
            for v in values.get(name, ()):
                if v and v not in out:
                    out.append(v)
        # 兼容只填了 req.cookies 的调用方（测试桩 / 旧代码路径）
        for name in names:
            v = (getattr(req, "cookies", None) or {}).get(name)
            if v and v not in out:
                out.append(v)
        return out

    def logout(self, req) -> None:
        for sid in self._session_ids(req):
            self.db.execute("DELETE FROM sessions WHERE id=?", (security.sha256_hex(sid),))

    # ------------------------------------------------------------------ request auth
    def _session_row(self, req: "Request"):
        for sid in self._session_ids(req):
            row = self._valid_session_row(sid)
            if row is not None:
                return row
        return None

    def _valid_session_row(self, sid: str):
        row = self.db.q1(
            "SELECT s.*, u.username, u.role, u.disabled, u.must_change_password "
            "FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.id=?",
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
        # 首次登录强制改密：由 App.handle 统一拦截（见 web.py）
        try:
            req.ctx["must_change_password"] = bool(int(row["must_change_password"] or 0))
        except (KeyError, TypeError, ValueError):
            req.ctx["must_change_password"] = False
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
