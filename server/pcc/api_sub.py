"""四合一订阅 HTTP 路由（public，token 授权）。"""
from __future__ import annotations

from . import util
from .util import not_found
from .web import Request, Response

KERNELS = ["xray", "mihomo", "sing-box", "hysteria2"]

#: 可下发的通道 = 四内核 + ``mihomo-all``（四核 mihomo 产物的聚合配置）。
CHANNELS = KERNELS + ["mihomo-all"]

_content_provider_global = None


def set_content_provider(provider) -> None:
    global _content_provider_global
    _content_provider_global = provider


def _default_provider(kernel: str) -> dict:
    return {"available": False, "reason": "no content provider configured",
            "content": "", "format": "", "bytes": 0,
            "generated_at": util.now(), "count": 0}


def _manager(ctx):
    for attr in ("subscriptions", "subs", "subscription_manager", "sub_manager",
                 "subscription_service", "subscription_store"):
        m = getattr(ctx, attr, None)
        if m is not None:
            return m
    cp = None
    for attr in ("content_provider", "subscription_content_provider",
                 "sub_content_provider", "content_provider_fn"):
        cp = getattr(ctx, attr, None)
        if cp is not None:
            break
    if cp is None:
        cp = _content_provider_global
    from .subscriptions import SubscriptionManager
    m = SubscriptionManager(ctx.db, cp or _default_provider)
    try:
        setattr(ctx, "subscriptions", m)
    except Exception:
        pass
    return m


def _ticket_from_request(req) -> str | None:
    auth = req.header("authorization", "") or ""
    if auth.lower().startswith("bearer "):
        t = auth[7:].strip()
        if t:
            return t
    return req.q("ticket")


def register(router, ctx) -> None:
    mgr = _manager(ctx)

    @router.get("/sub/{token}", auth="public")
    def manifest(req, token: str):
        ip = req.client_ip
        ua = (req.header("user-agent") or "")[:200]
        if req.method == "HEAD":
            mgr.validate_manifest(token)
            return Response(status=200, body=b"",
                            headers=[("Cache-Control", "no-store")])
        # 子路径挂载：清单里给客户端的内核通道地址也要带"对外前缀"，
        # 否则客户端拿到 /sub/<token>/<kernel> 会去宿主根取（404）。
        data = mgr.manifest(token, ip=ip, ua=ua, method=req.method,
                            prefix=req.ctx.get("mount", ""))
        return Response(status=200, body=data,
                        headers=[("Cache-Control", "no-store"),
                                 ("X-PCC-Ticket-Transport",
                                  "Authorization: Bearer <ticket>")])

    @router.get("/sub/{token}/{kernel}", auth="public")
    def channel(req, token: str, kernel: str):
        if kernel not in CHANNELS:
            raise not_found(f"unknown kernel '{kernel}'")
        ip = req.client_ip
        ua = (req.header("user-agent") or "")[:200]
        ticket = _ticket_from_request(req)
        if req.method == "HEAD":
            if ticket:
                mgr.fetch_channel(token, kernel, ticket=ticket, ip=ip, ua=ua, method="HEAD")
            else:
                mgr.validate_channel(token, kernel, ticket=ticket)
            return Response(status=200, body=b"",
                            headers=[("Cache-Control", "no-store")])
        data = mgr.fetch_channel(token, kernel, ticket=ticket, ip=ip, ua=ua, method=req.method)
        ct = data.get("content_type") or "text/plain; charset=utf-8"
        return Response(status=200, body=data.get("content", ""),
                        content_type=ct,
                        headers=[("Cache-Control", "no-store")])
