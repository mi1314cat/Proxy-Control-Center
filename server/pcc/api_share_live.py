"""分享（实时）接口：直接读写 Share-Service，不依赖 PCC 的本地镜像表。

为什么需要它：`/api/shares` 读的是 PCC 自己的 `shares` 表，而那张表历史上从未被写入
（Phase 0 审计结论）。真实分享数据在 Share-Service 里，只有 `share.list` / `share.manage`
这两个 builtin 能拿到。这个模块把它们暴露成结构化 JSON，供 UI 做"分享管理"。
"""
from __future__ import annotations

from . import builtins as bi, role
from .context import Ctx
from .util import ApiError, bad_request
from .web import Request

KERNELS = ("xray", "mihomo", "sing-box")


def _require_server(req: Request) -> None:
    if not role.is_server():
        raise ApiError(403, "role_mismatch", "分享只在 Server 角色下管理")


def _live(provider: str | None) -> list[dict]:
    res = bi.BUILTINS["share.list"]({}, lambda *a: None, lambda *a: None)
    items = res.get("shares") or []
    if provider:
        items = [s for s in items
                 if str(s.get("provider") or s.get("project_id") or "") == provider]
    return items


def _public(item: dict) -> dict:
    token = str(item.get("token") or item.get("share_id") or "")
    meta = item.get("meta") if isinstance(item.get("meta"), dict) else {}
    # `share.list` 的每一行历史上用 `project_id` 标注 provider（`share_id` 是 token），
    # 而本模块先前只读 `provider` / `token` → 整表 provider/token 都为空。
    # 两种口径都认，统一输出稳定的 provider/token/share_id。
    provider = str(item.get("provider") or item.get("project_id") or "")
    return {
        "share_id": token,
        "token_masked": (token[:6] + "…") if token else "",
        "token": token,
        "provider": provider,
        "project_id": provider,
        "owner": str(item.get("owner") or ""),
        "type": item.get("type") or "",
        "meta": meta,
        "node": str(meta.get("node") or meta.get("tag") or ""),
        "protocol": str(meta.get("kernel") or provider or ""),
        "format": str(meta.get("format") or ""),
        "url": item.get("url") or (f"/share/{token}" if token else ""),
        "state": item.get("state") or "",
        "created_at": item.get("created_at"),
        "expires_at": item.get("expires_at"),
        "max_uses": item.get("max_uses"),
        "used_count": item.get("used_count"),
        "content_bytes": item.get("content_bytes"),
    }


def _share_port() -> str:
    """Share-Service 实际监听端口（公开链接要拼在它上面，不是 PCC 的 origin）。"""
    try:
        env = bi._share_env()
        return str(env.get("port") or "")
    except Exception:  # noqa: BLE001 —— 读不到端口就空着，前端会明确提示
        return ""


def register(router, ctx: Ctx) -> None:

    @router.get("/api/shares/live", auth="admin")
    def live(req: Request):
        _require_server(req)
        provider = (req.q("provider") or "").strip() or None
        try:
            # 一次读取, 再按 provider 过滤 —— 原来第二次 _live(None) 在 try 外,
            # 而且 _read_shares 吞异常, 服务挂掉也会返回 ok=true.
            all_items = _live(None)
        except Exception as e:  # noqa: BLE001 —— 任何读取失败都必须如实报出来
            return {"ok": False, "error": str(e), "shares": [], "providers": [],
                    "service_ok": False, "share_port": _share_port()}
        items = all_items
        if provider:
            items = [s for s in all_items
                     if str(s.get("provider") or s.get("project_id") or "") == provider]
        return {
            "ok": True,
            "service_ok": True,
            "shares": [_public(i) for i in items],
            "providers": sorted({str(i.get("provider") or i.get("project_id") or "")
                                 for i in all_items}),
            "share_port": _share_port(),
        }

    @router.post("/api/shares/live/action", auth="admin")
    def act(req: Request):
        # 写操作先落到能力表（share.manage），再核对角色：
        # 此前只有 `role.is_server()` 的相等判断，没有走 role 的能力矩阵，
        # 于是"端点是否受管"和"能力表怎么定义"是两套口径（审核发现 B4）。
        # 顺序很重要：能力闸门在前，拒绝原因才与其他写端点一致（403 role_denied）。
        role.require_capability("share.manage")
        _require_server(req)
        body = req.json()
        op = (body.get("op") or "").strip()
        token = (body.get("token") or "").strip()
        provider = (body.get("provider") or "").strip()
        if not token:
            raise bad_request("token is required")

        # 改次数 / 改有效期：直接走 Share-Service 的 PUT（builtin 没有这两个 op）
        if op in ("set_max_uses", "set_ttl"):
            if not provider:
                raise bad_request("provider is required")
            patch: dict = {}
            if op == "set_max_uses":
                try:
                    max_uses = int(body.get("max_uses") or 0)
                except (TypeError, ValueError):
                    raise bad_request("max_uses 必须是整数")
                if max_uses <= 0:
                    raise bad_request(
                        "max_uses 必须 > 0（拒绝永久/不限次公开分享；撤销请用 revoke）")
                patch["max_uses"] = max_uses
            else:
                try:
                    hours = float(body.get("ttl_hours") or 0)
                except (TypeError, ValueError):
                    raise bad_request("ttl_hours 必须是数字")
                if hours <= 0:
                    raise bad_request(
                        "ttl_hours 必须 > 0（拒绝永久公开分享；撤销请用 revoke）")
                patch["ttl"] = int(hours * 3600)
            code, payload = bi._share_call(
                "PUT", f"/api/v1/shares/{token}?provider={provider}", patch)
            ok = code == 200
            ctx.db.audit(req.ctx["user"]["username"], f"share.{op}",
                         target=token[:8], ip=req.client_ip,
                         detail={"ok": ok, "provider": provider, **patch})
            return {"ok": ok, "status": code, "response": payload}

        if op not in ("disable", "enable", "revoke", "regenerate", "delete"):
            raise bad_request(f"不支持的操作: {op}")
        res = bi.BUILTINS["share.manage"](
            {"op": op, "share_id": token, "provider": provider},
            lambda *a: None, lambda *a: None)
        ctx.db.audit(req.ctx["user"]["username"], f"share.{op}",
                     target=token[:8], ip=req.client_ip, detail={"ok": res.get("ok")})
        return res
