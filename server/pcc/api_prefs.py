"""站点与账户偏好接口：网页标题自定义、用户名/头像修改。"""
from __future__ import annotations

from . import prefs, util
from .context import Ctx
from .util import ApiError, bad_request, conflict, forbidden
from .web import Request


def register(router, ctx: Ctx) -> None:

    # ------------------------------------------------------------ 站点信息（公开）
    @router.get("/api/site", auth="public")
    def site(req: Request):
        """登录页也要显示标题，所以是 public；只返回展示用文案。"""
        return prefs.site_info(ctx.db)

    # ------------------------------------------------------------ 站点设置（管理员）
    @router.get("/api/system/settings")
    def get_settings(req: Request):
        ctx.auth.require_admin(req)
        info = prefs.site_info(ctx.db)
        return {"site": info, "avatars": list(prefs.AVATAR_PRESETS)}

    @router.put("/api/system/settings")
    def put_settings(req: Request):
        ctx.auth.require_admin(req)
        ctx.auth.check_csrf(req)
        body = req.json()
        title = body.get("title")
        subtitle = body.get("subtitle")
        public_url = body.get("public_url")
        if title is not None and not isinstance(title, str):
            raise bad_request("title 必须是字符串")
        if subtitle is not None and not isinstance(subtitle, str):
            raise bad_request("subtitle 必须是字符串")
        if public_url is not None and not isinstance(public_url, str):
            raise bad_request("public_url 必须是字符串")
        info = prefs.save_site_info(ctx.db, title=title, subtitle=subtitle,
                                    public_url=public_url)
        ctx.db.audit(req.ctx["user"]["username"], "system.settings.update",
                     ip=req.client_ip, detail=info)
        return {"ok": True, "site": info}

    # ------------------------------------------------------------ 个人资料
    @router.get("/api/me/profile")
    def get_profile(req: Request):
        user = req.ctx["user"]
        return {
            "username": user["username"],
            "role": user["role"],
            "avatar": prefs.user_avatar(ctx.db, int(user["id"])),
            "avatars": list(prefs.AVATAR_PRESETS),
        }

    @router.patch("/api/me/profile")
    def patch_profile(req: Request):
        user = req.ctx["user"]
        uid = int(user["id"])
        body = req.json()
        changed = {}

        new_name = (body.get("username") or "").strip() if "username" in body else None
        if new_name is not None:
            if new_name == user["username"]:
                new_name = None
            else:
                if not prefs.valid_username(new_name):
                    raise bad_request("用户名只能包含字母、数字、_ . -，长度 2-32")
                if ctx.db.q1("SELECT 1 FROM users WHERE username=? AND id<>?",
                             (new_name, uid)):
                    raise conflict("用户名已被占用")
                ctx.db.execute("UPDATE users SET username=? WHERE id=?", (new_name, uid))
                changed["username"] = new_name

        if "avatar" in body:
            av = body.get("avatar") or {}
            if not isinstance(av, dict):
                raise bad_request("avatar 必须是对象 {preset, text}")
            preset = str(av.get("preset") or "accent")
            text = str(av.get("text") or "")
            if preset not in prefs.AVATAR_PRESETS:
                raise bad_request(f"未知头像配色: {preset}")
            if len(text) > 4:
                raise bad_request("头像文字最多 4 个字符")
            changed["avatar"] = prefs.set_user_avatar(ctx.db, uid, preset, text)

        if changed:
            ctx.db.audit(user["username"], "account.profile.update",
                         ip=req.client_ip, detail={"fields": list(changed)})
        return {
            "ok": True,
            "username": new_name or user["username"],
            "avatar": prefs.user_avatar(ctx.db, uid),
            "changed": list(changed),
        }

    @router.post("/api/me/avatar")
    def post_avatar(req: Request):
        """单独设置头像的便捷入口。"""
        user = req.ctx["user"]
        body = req.json()
        preset = str(body.get("preset") or "accent")
        if preset not in prefs.AVATAR_PRESETS:
            raise bad_request(f"未知头像配色: {preset}")
        text = str(body.get("text") or "")[:4]
        av = prefs.set_user_avatar(ctx.db, int(user["id"]), preset, text)
        return {"ok": True, "avatar": av}
