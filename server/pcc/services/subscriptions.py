"""订阅共享服务：list / create（Server 角色）。

复用：

* ``SubscriptionManager``（token 哈希、额度、票据、状态机的唯一实现）
* ``api_sub_admin.resolve_public_base`` / ``_public`` / ``_kernels`` / ``_manager``
* ``sub_content.dump_status``（通道内容是否可用）

安全默认（CLI/服务层与 Web ``POST /api/subscriptions`` 对齐）：

* 新建默认 ``ttl_days=30``、``max_syncs=20``，显式 0/负数/空值一律拒绝；
* 永久/不限次必须显式 ``permanent=True`` **且** 调用方已确认
  （CLI ``--permanent`` + ``--yes`` 或 ``--confirm subscribe.permanent``；
  Web 需 ``permanent=true`` + ``confirm=subscribe.permanent``）；
* token/URL 只在创建回执里由调用方按需展示；列表只给 ``token_hint``。
"""
from __future__ import annotations

from . import errors
from .errors import ServiceError

DEFAULT_TTL_DAYS = 30
DEFAULT_MAX_SYNCS = 20


def _require_server(ctx):
    from .. import role
    if not role.is_server():
        raise ServiceError("PERMISSION_DENIED",
                           "四合一订阅只能在 Server 角色下管理", exit_code=6)


def _channels(raw) -> list[str]:
    from .. import api_sub_admin as sa
    if raw is None:
        return list(sa.CHANNELS[:4])          # xray/mihomo/sing-box/hysteria2
    if isinstance(raw, str):
        raw = [x.strip() for x in raw.split(",") if x.strip()]
    if not isinstance(raw, (list, tuple)) or not raw:
        raise ServiceError("INVALID_ARGUMENT", "至少选择一个订阅通道", exit_code=2)
    out: list[str] = []
    for item in raw:
        k = str(item or "").strip()
        if k == "all":
            for kk in sa.CHANNELS:
                if kk not in out:
                    out.append(kk)
            continue
        if k not in sa.CHANNELS:
            raise ServiceError("INVALID_ARGUMENT",
                               f"未知通道：{k!r}（可用：{' / '.join(sa.CHANNELS)}）",
                               exit_code=2)
        if k not in out:
            out.append(k)
    if not out:
        raise ServiceError("INVALID_ARGUMENT", "至少选择一个订阅通道", exit_code=2)
    return out


def _audit(ctx, actor: str, ip: str, action: str, target: str, detail: dict) -> None:
    try:
        ctx.db.audit(actor or "cli", action, target=target, ip=ip or "",
                     detail=detail)
    except Exception:  # noqa: BLE001
        pass


@errors.trap
def list_subscriptions(ctx) -> dict:
    from .. import api_sub_admin as sa
    from .. import sub_content
    from ..config import CONFIG
    _require_server(ctx)
    rows = ctx.db.q("SELECT * FROM subscriptions ORDER BY created_at DESC")
    stat_rows = ctx.db.q("SELECT * FROM subscription_kernel_stats")
    by_sub: dict[str, dict] = {}
    for s in stat_rows:
        by_sub.setdefault(s["subscription_id"], {})[s["kernel"]] = {
            "fetch_count": int(s["fetch_count"] or 0),
            "last_fetch_at": s["last_fetch_at"],
            "last_bytes": s["last_bytes"],
        }
    out = [sa._public(r, by_sub.get(r["id"], {}), CONFIG.mount_path)
           for r in rows]
    try:
        channels = sub_content.dump_status()
    except Exception as e:  # noqa: BLE001
        channels = {"error": errors.sanitize_text(f"{type(e).__name__}: {e}")}
    try:
        base = sa.resolve_public_base(ctx, CONFIG.mount_path)
    except Exception:  # noqa: BLE001
        base = ""
    return {"subscriptions": out, "channels": channels, "public_base": base,
            "count": len(out)}


@errors.trap
def create(ctx, *, label: str = "", channels=None, ttl_days=None,
           max_syncs=None, permanent: bool = False,
           confirmed: bool = False, base_url: str = "",
           actor: str = "cli", ip: str = "") -> dict:
    """创建订阅。永久/不限次必须显式 ``permanent`` + 已确认。"""
    from .. import api_sub_admin as sa
    from .. import role
    from ..config import CONFIG
    _require_server(ctx)
    kernels = _channels(channels)
    if permanent:
        if not confirmed:
            raise ServiceError(
                "CONFIRMATION_REQUIRED",
                "永久/不限次订阅会长期泄露节点凭据：需要 --permanent 并同时给 --yes "
                "或 --confirm subscribe.permanent",
                data={"confirm": "subscribe.permanent", "permanent": True,
                      "requires": ["--permanent", "--yes"]}, exit_code=2)
        if ttl_days not in (None, "", 0) or max_syncs not in (None, "", 0):
            raise ServiceError(
                "INVALID_ARGUMENT",
                "永久订阅不能再指定 --ttl-days / --max-syncs；如要有限期请去掉 --permanent",
                exit_code=2)
        ttl_seconds = None
        max_n = 0
    else:
        if ttl_days in (None, ""):
            ttl_days = DEFAULT_TTL_DAYS
        if max_syncs in (None, ""):
            max_syncs = DEFAULT_MAX_SYNCS
        if isinstance(ttl_days, bool) or isinstance(max_syncs, bool):
            raise ServiceError("INVALID_ARGUMENT",
                               "--ttl-days 必须是数字，--max-syncs 必须是整数",
                               exit_code=2)
        try:
            ttl_days_f = float(ttl_days)
            max_syncs_f = float(max_syncs)
        except (TypeError, ValueError):
            raise ServiceError("INVALID_ARGUMENT",
                               "--ttl-days 必须是数字，--max-syncs 必须是整数",
                               exit_code=2) from None
        if not max_syncs_f.is_integer():
            raise ServiceError("INVALID_ARGUMENT",
                               "--max-syncs 必须是正整数", exit_code=2)
        max_n = int(max_syncs_f)
        if ttl_days_f <= 0 or max_n <= 0:
            raise ServiceError(
                "INVALID_ARGUMENT",
                "订阅 TTL 与最大同步次数都必须 > 0；永久/不限次请显式 "
                "--permanent --yes",
                exit_code=2)
        ttl_seconds = ttl_days_f * 86400.0

    mgr = sa._manager(ctx)
    res = mgr.create(label=(label or "").strip()[:80], kernels=kernels,
                     ttl_seconds=ttl_seconds, max_syncs=max_n,
                     created_by=actor or "cli")
    token = str(res.get("token") or "")
    sub_id = res.get("id") or (res.get("subscription")
                               if isinstance(res.get("subscription"), str) else "")
    if not token or not sub_id:
        raise ServiceError("INTERNAL", "订阅管理器没有返回 token/id", exit_code=1)
    mount = CONFIG.mount_path
    base = (base_url or "").strip().rstrip("/")
    if base_url:
        if not base.startswith(("http://", "https://")):
            raise ServiceError("INVALID_ARGUMENT",
                               "--base-url 必须是 http(s):// 开头", exit_code=2)
    else:
        base = sa.resolve_public_base(ctx, mount)
    url = (f"{base}/sub/{token}" if base.startswith("http")
           else f"{mount}/sub/{token}")
    _audit(ctx, actor, ip, "subscription.create", str(sub_id),
           {"kernels": kernels, "ttl_seconds": ttl_seconds, "max_syncs": max_n,
            "permanent": bool(permanent), "ok": True})
    sub = {k: v for k, v in res.items() if k != "token"}
    return {"ok": True, "id": sub_id, "token": token, "url": url,
            "subscription": sub, "kernels": kernels,
            "ttl_seconds": ttl_seconds, "max_syncs": max_n,
            "permanent": bool(permanent), "idempotent": False,
            "masked_url": f"{mount}/sub/…" if mount else "/sub/…"}


def mask_token_result(data: dict) -> dict:
    """CLI 未显式 --show-link 时的回执脱敏（服务返回值保持可编程使用）。"""
    out = dict(data or {})
    token = str(out.pop("token", "") or "")
    url = str(out.pop("url", "") or "")
    out["token_hint"] = (token[-6:] if token else
                         str((out.get("subscription") or {}).get("token_hint") or ""))
    if url:
        out["url_masked"] = url.rsplit("/sub/", 1)[0] + "/sub/<redacted>" \
            if "/sub/" in url else "<redacted>"
    return out
