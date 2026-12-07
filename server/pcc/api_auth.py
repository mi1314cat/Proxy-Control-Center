"""Authentication + onboarding endpoints."""
from __future__ import annotations

from . import role, util, version
from .config import CONFIG
from .context import Ctx
from .util import ApiError, bad_request, unauthorized
from .web import Request, Response, json_response


def _mount_of(req: Request | None = None) -> str:
    """本请求的对外前缀（显式 PCC_BASE_PATH 或反代传来的 X-Forwarded-Prefix）。"""
    try:
        from .web import request_mount
        return request_mount(req)
    except Exception:  # noqa: BLE001
        return CONFIG.mount_path


def _cookie_path(mount: str = "") -> str:
    """Cookie 作用路径必须跟着挂载子路径走，否则 /pcc/ 下浏览器不回传 Cookie。

    反代剥前缀（方式 B）时浏览器看到的仍是 https://host/secret-xyz/，所以
    Path 取"对外前缀"而不是"上游路径"；设 `/` 会把会话串到同一宿主的其它站点。
    """
    mount = mount or CONFIG.mount_path
    return mount + "/" if mount else "/"


def register(router, ctx: Ctx) -> None:

    @router.get("/api/health", auth="public")
    def health(req: Request):
        return {"ok": True, "version": version.VERSION, "server_time": util.now(),
                "protocol_version": version.PROTOCOL_VERSION,
                "role": CONFIG.role, "base_path": _mount_of(req)}

    @router.get("/api/bootstrap", auth="public")
    def bootstrap(req: Request):
        info = version.build_info()
        return {
            "needs_setup": ctx.auth.user_count() == 0,
            "version": info["version"],
            "codename": info["codename"],
            "server_time": util.now(),
            "manifest_errors": ctx.reg.errors,
            "projects": [p.id for p in ctx.reg.projects()],
            "role": CONFIG.role,
            "capabilities": role.capabilities(),
            "base_path": _mount_of(req),
        }

    @router.post("/api/setup", auth="public")
    def setup(req: Request):
        if ctx.auth.user_count() > 0:
            raise ApiError(403, "already_setup", "administrator already exists")
        body = req.json()
        username = (body.get("username") or "").strip()
        password = body.get("password") or ""
        if not username or not password:
            raise bad_request("username and password are required")
        uid = ctx.auth.create_user(username, password, role="admin")
        ctx.db.audit(f"user:{username}", "auth.setup", ip=req.client_ip)
        sess = ctx.auth.login(username, password, req.client_ip, req.header("user-agent"))
        return _session_payload(ctx, req, sess, uid, username, "admin")

    @router.post("/api/auth/login", auth="public")
    def login(req: Request):
        body = req.json()
        username = (body.get("username") or "").strip()
        password = body.get("password") or ""
        if not username or not password:
            raise bad_request("username and password are required")
        sess = ctx.auth.login(username, password, req.client_ip, req.header("user-agent"))
        row = ctx.db.q1(
            "SELECT id, role, must_change_password FROM users WHERE username=?", (username,))
        return _session_payload(ctx, req, sess, row["id"], username, row["role"],
                                bool(row["must_change_password"]))

    @router.post("/api/auth/logout", auth="user")
    def logout(req: Request):
        ctx.auth.logout(req)
        resp = json_response({"ok": True})
        resp.headers.append(("Set-Cookie", _clear_cookie(_mount_of(req))))
        return resp

    @router.get("/api/me")
    def me(req: Request):
        user = req.ctx["user"]
        try:
            from . import prefs as _prefs
            avatar = _prefs.user_avatar(ctx.db, int(user["id"]))
        except Exception:  # noqa: BLE001
            avatar = {"preset": "accent", "text": ""}
        return {
            "avatar": avatar,
            "user": user,
            "csrf": req.ctx["csrf"],
            "session_expires_at": req.ctx["session"]["expires_at"],
            "version": version.build_info(),
            "needs_setup": ctx.auth.user_count() == 0,
            "demo_mode": CONFIG.demo_mode,
            "role": CONFIG.role,
            "capabilities": role.capabilities(),
            "base_path": _mount_of(req),
            "must_change_password": bool(req.ctx.get("must_change_password")),
            "session_count": ctx.auth.session_count(user["id"]),
        }

    @router.post("/api/me/password")
    def change_password(req: Request):
        body = req.json()
        user = req.ctx["user"]
        row = ctx.db.q1("SELECT password FROM users WHERE id=?", (user["id"],))
        from . import security
        if not security.verify_password(body.get("current") or "", row["password"]):
            raise unauthorized("current password is incorrect")
        new = body.get("new") or ""
        if security.verify_password(new, row["password"]):
            raise bad_request("the new password must differ from the current one")
        was_initial = bool(req.ctx.get("must_change_password"))
        ctx.auth.set_password(user["id"], new)
        ctx.db.audit(f"user:{user['username']}", "auth.password_change", ip=req.client_ip,
                     detail={"initial_password_replaced": was_initial})
        # set_password 已删除全部会话（含当前这条），因此要求客户端重新登录
        resp = json_response({"ok": True, "relogin_required": True,
                              "initial_credential_destroyed": was_initial})
        resp.headers.append(("Set-Cookie", _clear_cookie(_mount_of(req))))
        return resp

    @router.post("/api/me/kick-all")
    def kick_all(req: Request):
        user = req.ctx["user"]
        n = ctx.auth.kick_all(user["id"])
        ctx.db.audit(f"user:{user['username']}", "auth.kick_all", ip=req.client_ip,
                     detail={"sessions": n})
        resp = json_response({"ok": True, "revoked": n})
        resp.headers.append(("Set-Cookie", _clear_cookie(_mount_of(req))))
        return resp


def _session_payload(ctx: Ctx, req: Request, sess: dict, uid: int, username: str,
                     role_: str, must_change: bool = False) -> Response:
    mount = _mount_of(req)
    resp = json_response({
        "ok": True,
        "user": {"id": uid, "username": username, "role": role_},
        "csrf": sess["csrf"],
        "expires_at": sess["expires_at"],
        "role": CONFIG.role,
        "capabilities": role.capabilities(),
        "base_path": mount,
        "must_change_password": bool(must_change),
    })
    cookie = (f"{CONFIG.cookie_name}={sess['session']}; Path={_cookie_path(mount)}; HttpOnly; "
              f"SameSite=Lax; Max-Age={int(CONFIG.session_ttl)}")
    if CONFIG.cookie_secure:
        cookie += "; Secure"
    resp.headers.append(("Set-Cookie", cookie))
    return resp


def _clear_cookie(mount: str = "") -> str:
    return (f"{CONFIG.cookie_name}=; Path={_cookie_path(mount)}; HttpOnly; SameSite=Lax; "
            f"Max-Age=0; Expires=Thu, 01 Jan 1970 00:00:00 GMT")
