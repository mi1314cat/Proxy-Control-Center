"""四合一订阅的**管理**接口（Server 角色）。

公共下发接口在 ``api_sub.py``（``/sub/{token}``）；本模块只做登录用户的管理操作：
创建 / 列表 / 禁用 / 启用 / 撤销 / 删除 / 查看访问记录。

订阅内容一律来自 ``sub_content``（读取原项目产物），PCC 不生成任何代理配置。
"""
from __future__ import annotations

import json
import time

from . import role, sub_content, util
from .config import CONFIG
from .context import Ctx
from .subscriptions import SubscriptionManager
from .util import ApiError, bad_request, not_found
from .web import Request

KERNELS = ("xray", "mihomo", "sing-box", "hysteria2")

#: 可签发的通道 = 四内核 + ``mihomo-all``（聚合通道，需显式勾选）。
CHANNELS = KERNELS + ("mihomo-all",)

ROLE_HINT = "四合一订阅只能在 Server 角色下管理"


def _require_server() -> None:
    if not role.is_server():
        raise ApiError(403, "role_mismatch", ROLE_HINT)


def resolve_public_base(ctx: Ctx, mount: str | None = None) -> str:
    """订阅主链接的对外基础地址。

    优先级：站点设置 → server.env → 自动探测。
    **内网主机名（如 server-example）不可对外解析**，遇到这种值会自动换成公网 IP，
    避免生成 `https://server-example:18788/sub/...` 这种发出去就用不了的链接。
    """
    import re as _re

    from .config import CONFIG
    from . import prefs as _prefs

    # 本请求的对外前缀：显式 PCC_BASE_PATH 或反代传来的 X-Forwarded-Prefix
    effective = CONFIG.mount_path if mount is None else (mount or CONFIG.mount_path)

    def _usable(base: str) -> str:
        base = (base or "").strip().rstrip("/")
        if not base:
            return ""
        m = _re.match(r"^(https?)://([^/:]+)(?::(\d+))?(/.*)?$", base)
        if not m:
            return ""
        host = m.group(2)
        # 无点的主机名 = 内网短名，不能对外
        if "." not in host and ":" not in host:
            return ""
        return base

    def _with_mount(base: str) -> str:
        """子路径挂载时把挂载前缀补进对外地址。

        `PCC_BASE_PATH=/pcc` 时订阅真实下发地址是 `https://host/pcc/sub/<token>`；
        只写 `https://host` 会生成一个 404 链接（对外发出去才发现）。
        已经带前缀的地址原样返回，不重复拼（双重前缀就是全站 404 的经典坑）。
        """
        prefix = effective
        if not base or not prefix:
            return base
        m = _re.match(r"^(https?)://([^/]+)(/.*)?$", base)
        if not m:
            return base
        path = (m.group(3) or "").rstrip("/")
        if path == prefix or path.endswith(prefix):
            return base
        return f"{m.group(1)}://{m.group(2)}{path}{prefix}"

    configured = _prefs.get_setting(ctx.db, "site.public_url", "")
    for cand in (configured, CONFIG.public_base_url):
        ok = _usable(cand)
        if ok:
            return _with_mount(ok)

    # 自动探测：公网 IPv4 + 当前端口
    try:
        from . import readers
        ip4, _ip6 = readers.addresses()
    except Exception:  # noqa: BLE001
        ip4 = ""
    if ip4:
        scheme = "https" if CONFIG.is_https else "http"
        return _with_mount(f"{scheme}://{ip4}:{CONFIG.port}")
    return f"{effective}"


def _manager(ctx: Ctx) -> SubscriptionManager:
    mgr = getattr(ctx, "subscriptions", None)
    if mgr is None:
        mgr = SubscriptionManager(ctx.db, content_provider=sub_content.content_for)
        ctx.subscriptions = mgr
    return mgr


def _kernels(raw) -> list[str]:
    try:
        val = json.loads(raw) if isinstance(raw, str) else (raw or [])
    except ValueError:
        val = []
    return [k for k in val if k in CHANNELS]


def _public(row, stats: dict[str, dict] | None = None,
            mount: str | None = None) -> dict:
    stats = stats or {}
    if mount is None:
        mount = CONFIG.mount_path
    token_hint = row["token_hint"] or ""
    kernels = _kernels(row["kernels"])
    expires = row["ttl_expires_at"]
    now = time.time()
    if row["state"] != "active":
        state = row["state"]
    elif expires and now > float(expires):
        state = "expired"
    elif int(row["max_syncs"] or 0) and int(row["sync_count"] or 0) >= int(row["max_syncs"]):
        state = "quota_exhausted"
    else:
        state = "active"
    return {
        "id": row["id"],
        "label": row["label"] or "",
        "token_hint": token_hint,
        "masked_url": f"{mount}/sub/{token_hint}…" if token_hint else "",
        "state": state,
        "kernels": kernels,
        "expires_at": expires,
        "max_syncs": int(row["max_syncs"] or 0),
        "sync_count": int(row["sync_count"] or 0),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "revoked_at": row["revoked_at"],
        "note": row["note"] or "",
        "kernel_stats": stats,
    }


def register(router, ctx: Ctx) -> None:

    @router.get("/api/subscriptions")
    def list_subs(req: Request):
        _require_server()
        rows = ctx.db.q("SELECT * FROM subscriptions ORDER BY created_at DESC")
        stat_rows = ctx.db.q("SELECT * FROM subscription_kernel_stats")
        by_sub: dict[str, dict] = {}
        for s in stat_rows:
            by_sub.setdefault(s["subscription_id"], {})[s["kernel"]] = {
                "fetch_count": int(s["fetch_count"] or 0),
                "last_fetch_at": s["last_fetch_at"],
                "last_bytes": s["last_bytes"],
            }
        mount = req.ctx.get("mount", CONFIG.mount_path)
        out = [_public(r, by_sub.get(r["id"], {}), mount) for r in rows]
        # 顺带给出「当前有哪些通道真的有内容」，供创建时提示
        # public_base：当前解析出的对外地址。旧订阅创建时可能用了内网主机名，
        # UI 用它提示用户"链接前缀应为这个"，或新建订阅拿到正确链接。
        return {"subscriptions": out, "channels": sub_content.dump_status(),
                "public_base": resolve_public_base(
                    ctx, req.ctx.get("mount", CONFIG.mount_path))}

    @router.post("/api/subscriptions", auth="admin")
    def create_sub(req: Request):
        _require_server()
        body = req.json()
        label = (body.get("label") or "").strip()[:80]
        kernels = [k for k in (body.get("kernels") or list(KERNELS)) if k in CHANNELS]
        if not kernels:
            raise bad_request("至少选择一个通道")
        # 与 CLI / 服务层同一口径：默认 30 天 / 20 次；0/负数一律拒绝。
        # 永久/不限次必须显式 permanent=True 且带 confirm=subscribe.permanent，
        # 不再让缺省/0 静默变成永久（旧永久订阅照常读取与同步）。
        from .services.subscriptions import DEFAULT_MAX_SYNCS, DEFAULT_TTL_DAYS

        permanent = bool(body.get("permanent"))
        ttl_days = body.get("ttl_days")
        max_syncs = body.get("max_syncs")
        if permanent:
            if body.get("confirm") != "subscribe.permanent":
                raise bad_request(
                    "永久/不限次订阅需要显式确认：permanent=true 且 confirm=subscribe.permanent")
            if ttl_days not in (None, "", 0) or max_syncs not in (None, "", 0):
                raise bad_request("永久订阅不要再指定 ttl_days / max_syncs；有限期请去掉 permanent")
            ttl_seconds = None
            max_syncs = 0
        else:
            if ttl_days in (None, ""):
                ttl_days = DEFAULT_TTL_DAYS
            if max_syncs in (None, ""):
                max_syncs = DEFAULT_MAX_SYNCS
            if isinstance(ttl_days, bool) or isinstance(max_syncs, bool):
                raise bad_request("ttl_days / max_syncs 必须是数字")
            try:
                ttl_days = float(ttl_days)
            except (TypeError, ValueError):
                raise bad_request("ttl_days 必须是数字")
            try:
                max_syncs_n = float(max_syncs)
            except (TypeError, ValueError):
                raise bad_request("max_syncs 必须是整数")
            if not max_syncs_n.is_integer():
                raise bad_request("max_syncs 必须是正整数")
            max_syncs = int(max_syncs_n)
            if ttl_days <= 0 or max_syncs <= 0:
                raise bad_request(
                    "订阅 TTL 与最大同步次数都必须 > 0；永久/不限次请显式勾选并确认")
            ttl_seconds = ttl_days * 86400.0

        mgr = _manager(ctx)
        res = mgr.create(label=label, kernels=kernels, ttl_seconds=ttl_seconds,
                         max_syncs=max_syncs,
                         created_by=req.ctx.get("user", {}).get("username", "admin"))
        # SubscriptionManager.create() 返回扁平 dict：{"id","subscription","token",...}
        token = res.get("token") or ""
        sub_id = res.get("id") or (res.get("subscription")
                                   if isinstance(res.get("subscription"), str) else "")
        ctx.db.audit(f"user:{req.ctx.get('user', {}).get('username', '?')}",
                     "subscription.create", target=str(sub_id),
                     ip=req.client_ip, detail={"kernels": kernels,
                                               "ttl_seconds": ttl_seconds,
                                               "max_syncs": max_syncs,
                                               "permanent": permanent})
        # 明文 token 只在创建时返回一次
        mount = req.ctx.get("mount", CONFIG.mount_path)
        base = resolve_public_base(ctx, mount)
        url = f"{base}/sub/{token}" if base.startswith("http") else f"{mount}/sub/{token}"
        return {"ok": True, "id": sub_id, "token": token, "url": url,
                "subscription": {k: v for k, v in res.items() if k != "token"}}

    @router.post("/api/subscriptions/{sub_id}/action", auth="admin")
    def act(req: Request, sub_id: str):
        _require_server()
        body = req.json()
        action = (body.get("action") or "").strip()
        mgr = _manager(ctx)
        if mgr.get_by_id(sub_id) is None:
            raise not_found("subscription not found")
        if action == "disable":
            mgr.disable(sub_id)
        elif action == "enable":
            mgr.enable(sub_id)
        elif action == "revoke":
            mgr.revoke(sub_id)
        elif action == "rotate":
            # 重新生成 token：旧链接立即失效，返回新明文链接（只此一次）
            new = mgr.rotate(sub_id) if hasattr(mgr, "rotate") else None
            if not new:
                # 没有内置 rotate 时用「撤销 + 新建」等价实现
                row = mgr.get_by_id(sub_id)
                import json as _json
                kernels = _json.loads(row["kernels"]) if isinstance(row["kernels"], str) else (row["kernels"] or [])
                ctx.db.execute("DELETE FROM subscriptions WHERE id=?", (sub_id,))
                ctx.db.execute("DELETE FROM subscription_kernel_stats WHERE subscription_id=?", (sub_id,))
                ctx.db.execute("DELETE FROM subscription_tickets WHERE subscription_id=?", (sub_id,))
                new = mgr.create(label=row["label"] or "", kernels=kernels,
                                 ttl_seconds=int(row["ttl_seconds"] or 0) or None,
                                 max_syncs=int(row["max_syncs"] or 0) or None,
                                 created_by="rotate")
            mount = req.ctx.get("mount", CONFIG.mount_path)
            base = resolve_public_base(ctx, mount)
            url = (f"{base}/sub/{new['token']}" if base.startswith("http")
                   else f"{mount}/sub/{new['token']}")
            ctx.db.audit(f"user:{req.ctx.get('user', {}).get('username', '?')}",
                         "subscription.rotate", target=sub_id, ip=req.client_ip)
            return {"ok": True, "rotated": True, "id": new.get("id"),
                    "url": url, "token_hint": new.get("token_hint")}
        elif action == "delete":
            ctx.db.execute("DELETE FROM subscriptions WHERE id=?", (sub_id,))
            ctx.db.execute("DELETE FROM subscription_kernel_stats WHERE subscription_id=?",
                           (sub_id,))
            ctx.db.execute("DELETE FROM subscription_tickets WHERE subscription_id=?",
                           (sub_id,))
        else:
            raise bad_request(f"未知操作: {action}")
        ctx.db.audit(f"user:{req.ctx.get('user', {}).get('username', '?')}",
                     f"subscription.{action}", target=sub_id, ip=req.client_ip)
        return {"ok": True}

    @router.get("/api/subscriptions/{sub_id}/logs")
    def logs(req: Request, sub_id: str):
        _require_server()
        limit = min(int(req.q("limit") or 100), 500)
        rows = ctx.db.q(
            "SELECT id, ts, label, ip, ua, kernels, bytes, result, detail "
            "FROM pull_log WHERE key_id=? ORDER BY ts DESC LIMIT ?", (sub_id, limit))
        return {"logs": [dict(r) for r in rows],
                "kernel_stats": [dict(r) for r in ctx.db.q(
                    "SELECT * FROM subscription_kernel_stats WHERE subscription_id=?",
                    (sub_id,))]}
