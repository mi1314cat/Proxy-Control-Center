"""Authentication + onboarding endpoints."""
from __future__ import annotations

from . import util, version
from .config import CONFIG
from .context import Ctx
from .util import ApiError, bad_request, unauthorized
from .web import Request, Response, json_response


def register(router, ctx: Ctx) -> None:

    @router.get("/api/health", auth="public")
    def health(req: Request):
        return {"ok": True, "version": version.VERSION, "server_time": util.now(),
                "protocol_version": version.PROTOCOL_VERSION}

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
        row = ctx.db.q1("SELECT id, role FROM users WHERE username=?", (username,))
        return _session_payload(ctx, req, sess, row["id"], username, row["role"])

    @router.post("/api/auth/logout", auth="user")
    def logout(req: Request):
        ctx.auth.logout(req)
        resp = json_response({"ok": True})
        resp.headers.append(("Set-Cookie", _clear_cookie()))
        return resp

    @router.get("/api/me")
    def me(req: Request):
        user = req.ctx["user"]
        return {
            "user": user,
            "csrf": req.ctx["csrf"],
            "session_expires_at": req.ctx["session"]["expires_at"],
            "version": version.build_info(),
            "needs_setup": ctx.auth.user_count() == 0,
            "demo_mode": CONFIG.demo_mode,
        }

    @router.post("/api/me/password")
    def change_password(req: Request):
        body = req.json()
        user = req.ctx["user"]
        row = ctx.db.q1("SELECT password FROM users WHERE id=?", (user["id"],))
        from . import security
        if not security.verify_password(body.get("current") or "", row["password"]):
            raise unauthorized("current password is incorrect")
        ctx.auth.set_password(user["id"], body.get("new") or "")
        ctx.db.audit(f"user:{user['username']}", "auth.password_change", ip=req.client_ip)
        return {"ok": True, "relogin_required": True}


def _session_payload(ctx: Ctx, req: Request, sess: dict, uid: int, username: str,
                     role: str) -> Response:
    resp = json_response({
        "ok": True,
        "user": {"id": uid, "username": username, "role": role},
        "csrf": sess["csrf"],
        "expires_at": sess["expires_at"],
    })
    cookie = (f"{CONFIG.cookie_name}={sess['session']}; Path=/; HttpOnly; "
              f"SameSite=Lax; Max-Age={int(CONFIG.session_ttl)}")
    if CONFIG.cookie_secure:
        cookie += "; Secure"
    resp.headers.append(("Set-Cookie", cookie))
    return resp


def _clear_cookie() -> str:
    return (f"{CONFIG.cookie_name}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0; "
            f"Expires=Thu, 01 Jan 1970 00:00:00 GMT")
