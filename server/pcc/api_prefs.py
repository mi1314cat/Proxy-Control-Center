"""站点与账户偏好接口：网页标题、品牌、外观主题、用户名/头像修改。"""
from __future__ import annotations

import os

from . import prefs, util
from .context import Ctx
from .util import ApiError, bad_request, conflict, forbidden
from .web import Request, Response


def register(router, ctx: Ctx) -> None:

    # 首屏把外观变量注入 index.html（CSP 不允许内联脚本，故走行内 <style>）
    router.html_inject = lambda html: prefs.inject_appearance_html(ctx.db, html)

    # ------------------------------------------------------------ 站点信息（公开）
    @router.get("/api/site", auth="public")
    def site(req: Request):
        """登录页也要显示品牌与主色，所以是 public；只返回展示用文案与色值。"""
        return prefs.site_info(ctx.db)

    # ------------------------------------------------------------ 品牌 Logo（公开）
    @router.get("/api/site/logo", auth="public")
    def site_logo(req: Request):
        """登录页在未登录状态就要显示 logo，所以是 public。

        只按 ``settings`` 里登记的文件名读白名单路径（``logo.png`` / ``logo.svg``），
        不拼接任何请求参数，避免路径穿越。
        """
        path = prefs.logo_file_path(ctx.db)
        if path is None:
            raise ApiError(404, "not_found", "no logo uploaded")
        with open(path, "rb") as fh:
            data = fh.read()
        st = os.stat(path)
        ctype = "image/png" if path.endswith(".png") else "image/svg+xml"
        headers = [
            ("Cache-Control", "no-cache"),
            ("ETag", f'"{int(st.st_mtime)}-{st.st_size}"'),
        ]
        if ctype == "image/svg+xml":
            # SVG 会被浏览器当文档渲染，锁死其可加载的资源（logo 用 <img> 引用）
            headers.append(("Content-Security-Policy",
                            "default-src 'none'; style-src 'unsafe-inline'"))
        return Response(status=200, body=data, content_type=ctype, headers=headers)

    # ------------------------------------------------------------ 站点设置（管理员）
    @router.get("/api/system/settings")
    def get_settings(req: Request):
        ctx.auth.require_admin(req)
        info = prefs.site_info(ctx.db)
        app = prefs.appearance_info(ctx.db, with_palettes=True)
        return {
            "site": info,
            "appearance": app,
            "palettes": app["palettes"],
            "mask_presets": app["mask_presets"],
            "modes": list(prefs.MODES),
            "avatars": list(prefs.AVATAR_PRESETS),
        }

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

    # ------------------------------------------------------------ 外观与品牌（管理员）
    def _audit(req: Request, action: str, detail: dict) -> None:
        ctx.db.audit(req.ctx["user"]["username"], action,
                     ip=req.client_ip, detail=util.redact(detail))

    @router.get("/api/system/appearance")
    def get_appearance(req: Request):
        ctx.auth.require_admin(req)
        return {"appearance": prefs.appearance_info(ctx.db, with_palettes=True),
                "modes": list(prefs.MODES)}

    @router.get("/api/prefs")
    def get_prefs(req: Request):
        """admin 读取"站点 + 外观"偏好的稳定入口（运维/验收脚本用）。

        与 ``/api/system/settings`` 同源同数据，只是键名更短；不改默认观感，
        也不替代公开的 ``/api/site``。
        """
        ctx.auth.require_admin(req)
        app = prefs.appearance_info(ctx.db, with_palettes=True)
        return {
            "site": prefs.site_info(ctx.db),
            "appearance": app,
            "modes": list(prefs.MODES),
            "palettes": app["palettes"],
            # 伪装预设清单：前端下拉直接渲染，不在前端再维护一份取值
            "mask_presets": app["mask_presets"],
        }

    @router.put("/api/system/appearance")
    def put_appearance(req: Request):
        """保存主题/品牌。变更即时生效由前端注入 CSS 变量完成，这里只落库。

        warning 非空表示「存下去了但可读性有问题」（对比度 2.0–4.5:1），
        前端要原样提示用户，不能吞掉。
        """
        ctx.auth.require_admin(req)
        ctx.auth.check_csrf(req)
        body = req.json()
        if not isinstance(body, dict):
            raise bad_request("body 必须是对象")
        for key in ("brand", "tagline", "mode", "primary", "primary_hex",
                    "mask_preset", "login_hint"):
            if key in body and body[key] is not None and not isinstance(body[key], str):
                raise bad_request(f"{key} 必须是字符串")
        for key in ("login_ambient", "login_mascot"):
            if key in body and not isinstance(body[key], bool):
                raise bad_request(f"{key} 必须是布尔值")
        result = prefs.save_appearance(
            ctx.db,
            primary=body.get("primary"),
            primary_hex=body.get("primary_hex"),
            mode=body.get("mode"),
            brand=body.get("brand"),
            tagline=body.get("tagline"),
            login_ambient=body.get("login_ambient"),
            mask_preset=body.get("mask_preset"),
            login_mascot=body.get("login_mascot"),
            login_hint=body.get("login_hint"),
        )
        app = result["appearance"]
        # 审计只记"选择项"（谁把哪一项改成什么），不记 logo 二进制、不记色值以外的细节
        _audit(req, "prefs.appearance.update", {
            "primary": app["primary"], "primary_hex": app["primary_hex"],
            "mode": app["mode"], "brand": app["brand"],
            "tagline": app["tagline"], "login_ambient": app["login_ambient"],
            "mask_preset": app["mask_preset"],
            "login_mascot": app["login_mascot"],
            "login_hint": app["login_hint"],
            "logo": app.get("logo"),
        })
        return {"ok": True, "appearance": app, "warning": result["warning"]}

    @router.post("/api/system/appearance/logo")
    def post_logo(req: Request):
        """上传 logo（PNG/SVG ≤200KB）。审计只记文件名/大小，不记二进制。"""
        ctx.auth.require_admin(req)
        ctx.auth.check_csrf(req)
        body = req.json()
        data = prefs.decode_logo_payload(body if isinstance(body, dict) else {})
        meta = prefs.save_logo(ctx.db, data)
        _audit(req, "prefs.appearance.update",
               {"logo": {"file": meta["file"], "size": meta["size"]}})
        return {"ok": True, "logo": meta,
                "appearance": prefs.appearance_info(ctx.db, with_palettes=True)}

    @router.delete("/api/system/appearance/logo")
    def delete_logo(req: Request):
        ctx.auth.require_admin(req)
        ctx.auth.check_csrf(req)
        prefs.clear_logo(ctx.db)
        _audit(req, "prefs.appearance.update", {"logo": None})
        return {"ok": True,
                "appearance": prefs.appearance_info(ctx.db, with_palettes=True)}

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
