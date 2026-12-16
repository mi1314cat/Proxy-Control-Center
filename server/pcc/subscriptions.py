"""四合一订阅核心：计数、票据、通道内容分发。

设计要点（Phase 2.0）：
  * 额度单位 = 一次「同步」，不是一次 HTTP 请求；
  * ``GET /sub/{token}``（manifest）是唯一扣额度的地方；
  * ``GET /sub/{token}/{kernel}``（通道）不扣额度，只校验 ticket；
  * ticket 60s 有效、绑定本次允许的通道集合、同步内可复用；
  * 失败请求与 HEAD 不扣额度；
  * 额度扣减走单条 UPDATE + WHERE，rowcount=0 即拒绝（原子）。
"""
from __future__ import annotations

import hashlib
import hmac
import time
from typing import Any, Callable, Optional

from . import util
from .db import to_dict
from .util import ApiError, bad_request, not_found, forbidden, unauthorized

KERNELS = ["xray", "mihomo", "sing-box", "hysteria2"]

#: 可签发的通道 = 四内核 + ``mihomo-all``（把四核的 mihomo 兼容产物聚合成一份配置）。
#: **默认集合仍是四内核**（``kernels=None`` 时），聚合通道必须显式勾选 ——
#: 这样既有订阅的清单不会凭空多出一路。
AGG_KERNEL = "mihomo-all"
CHANNELS = KERNELS + [AGG_KERNEL]

ContentProvider = Callable[[str], dict]

#: 订阅用量字段（= ``Subscription-Userinfo`` 的键，规范口径）。
#: **键存在 = 有真值；键缺失 = 没有数据源**，下发方据此决定发不发这条头。
USAGE_FIELDS = ("upload", "download", "total", "expire")

#: usage 字段 → 若将来 ``subscriptions`` 表里出现同义的流量列，自动取用（现在没有）。
#: 之所以按列名探而不是直接写死：**不许**拿 ``last_bytes``（配置下载字节数）冒充流量。
USAGE_COLUMNS = {"upload": "upload_bytes", "download": "download_bytes",
                 "total": "total_bytes"}

UsageProvider = Callable[[dict], dict]

_TICKET_TTL = 60.0


def _now_default() -> float:
    return util.now()


def _sha256(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


class SubscriptionManager:
    """订阅管理器。``db`` 为 pcc.db.Database，``content_provider`` 为内核内容回调。"""

    def __init__(self, db, content_provider: Optional[ContentProvider] = None,
                 *, provider: Optional[ContentProvider] = None,
                 usage_provider: Optional[UsageProvider] = None,
                 ticket_ttl: float = _TICKET_TTL, now: Optional[Callable[[], float]] = None):
        self.db = db
        self.content_provider: ContentProvider = content_provider or provider or _default_provider
        #: 用量回调：``usage_provider(sub) -> {upload/download/total/expire, ...}``。
        #: 库里没有每订阅流量计数器时，这是唯一的接线点（Server 侧统计接进来）。
        self.usage_provider: Optional[UsageProvider] = usage_provider
        self.ticket_ttl = float(ticket_ttl)
        self._now = now or _now_default

    # ------------------------------------------------------------------ time
    def now(self) -> float:
        return float(self._now())

    # ------------------------------------------------------------------ create
    def create(self, label: str | None = None, kernels: Any = None,
               ttl_seconds: float | None = None, ttl_expires_at: float | None = None,
               max_syncs: int = 0, created_by: str | None = None,
               note: str | None = None, token: str | None = None,
               sub_id: str | None = None, **kw) -> dict:
        # 兼容各种别名
        if kernels is None:
            kernels = kw.pop("kernels_list", None) or kw.pop("channels", None)
        if ttl_expires_at is None:
            ttl_expires_at = kw.pop("expires_at", None) or kw.pop("ttl", None)
        if ttl_seconds is None:
            ttl_seconds = kw.pop("ttl_seconds", None) or kw.pop("ttl_sec", None)
        if max_syncs is None:
            max_syncs = kw.pop("max", 0)
        if token is None:
            token = kw.pop("secret", None)
        if label is None:
            label = kw.pop("name", None)

        if kernels is None:
            kernels = list(KERNELS)
        if not isinstance(kernels, (list, tuple)):
            kernels = [kernels]
        kernels = [k for k in kernels if k in CHANNELS]
        if not kernels:
            raise bad_request(f"kernels must contain at least one of {CHANNELS}")

        if token is None:
            token = util.new_token(32)
        if sub_id is None:
            sub_id = util.new_id("sub", 8)

        now = self.now()
        if ttl_expires_at is None and ttl_seconds is not None:
            ttl_expires_at = now + float(ttl_seconds)

        token_hash = _sha256(token)
        hint = token[-6:] if len(token) >= 6 else token

        self.db.insert("subscriptions", {
            "id": sub_id,
            "token_hash": token_hash,
            "token_hint": hint,
            "label": label,
            "state": "active",
            "kernels": util.dumps(kernels),
            "ttl_expires_at": ttl_expires_at,
            "max_syncs": int(max_syncs or 0),
            "sync_count": 0,
            "created_by": created_by,
            "created_at": now,
            "updated_at": now,
            "revoked_at": None,
            "note": note,
        })

        return {
            "id": sub_id,
            "subscription": sub_id,
            "token": token,
            "token_hint": hint,
            "label": label,
            "kernels": kernels,
            "ttl_expires_at": ttl_expires_at,
            "max_syncs": int(max_syncs or 0),
            "sync_count": 0,
            "syncs_used": 0,
            "syncs_max": int(max_syncs or 0),
            "created_at": now,
        }

    create_subscription = create

    # ------------------------------------------------------------------ resolve
    def resolve(self, token: str | None) -> dict | None:
        if not token:
            return None
        h = _sha256(token)
        row = self.db.q1("SELECT * FROM subscriptions WHERE token_hash=?", (h,))
        if row is None:
            return None
        # 常数时间比较
        if not hmac.compare_digest(str(row["token_hash"]), h):
            return None
        d = to_dict(row)
        if isinstance(d.get("kernels"), str):
            d["kernels"] = util.loads(d["kernels"], [])
        if d.get("kernels") is None:
            d["kernels"] = []
        return d

    get = resolve
    get_by_token = resolve

    def get_by_id(self, sub_id: str) -> dict | None:
        row = self.db.q1("SELECT * FROM subscriptions WHERE id=?", (sub_id,))
        if row is None:
            return None
        d = to_dict(row)
        if isinstance(d.get("kernels"), str):
            d["kernels"] = util.loads(d["kernels"], [])
        if d.get("kernels") is None:
            d["kernels"] = []
        return d

    # ------------------------------------------------------------------ state
    def set_state(self, sub_id: str, state: str) -> int:
        now = self.now()
        row = {"state": state, "updated_at": now}
        if state == "revoked":
            row["revoked_at"] = now
        return self.db.update("subscriptions", "id", sub_id, row)

    def rotate(self, sub_id: str) -> dict | None:
        """换发新 token：旧 token 立即失效，返回含明文 token 的新记录。"""
        import hashlib
        import json
        import secrets
        import time as _t

        row = self.get_by_id(sub_id)
        if row is None:
            return None
        token = secrets.token_urlsafe(32)
        hint = token[-6:]
        self.db.execute(
            "UPDATE subscriptions SET token_hash=?, token_hint=?, created_at=? WHERE id=?",
            (hashlib.sha256(token.encode()).hexdigest(), hint, _t.time(), sub_id))
        self.db.execute("DELETE FROM subscription_tickets WHERE subscription_id=?", (sub_id,))
        return {"id": sub_id, "token": token, "token_hint": hint,
                "kernels": json.loads(row["kernels"]) if isinstance(row["kernels"], str) else row["kernels"]}

    def disable(self, sub_id: str) -> int:
        return self.set_state(sub_id, "disabled")

    def revoke(self, sub_id: str) -> int:
        return self.set_state(sub_id, "revoked")

    def enable(self, sub_id: str) -> int:
        return self.set_state(sub_id, "active")

    def activate(self, sub_id: str) -> int:
        return self.set_state(sub_id, "active")

    # ------------------------------------------------------------------ access check
    def _access_check(self, sub: dict | None) -> None:
        if sub is None:
            raise ApiError(404, "invalid_token", "invalid subscription token")
        state = sub.get("state")
        if state == "disabled":
            raise ApiError(403, "disabled", "subscription disabled")
        if state == "revoked":
            raise ApiError(410, "revoked", "subscription revoked")
        if state not in ("active", None):
            raise ApiError(403, "forbidden", "subscription not active")
        ttl = sub.get("ttl_expires_at")
        if ttl is not None and self.now() > float(ttl):
            raise ApiError(410, "expired", "subscription expired")

    def validate_manifest(self, token: str, **kw) -> dict:
        sub = self.resolve(token)
        self._access_check(sub)
        return sub

    def validate_channel(self, token: str, kernel: str, ticket: str | None = None, **kw) -> dict:
        sub = self.resolve(token)
        self._access_check(sub)
        return sub

    # ------------------------------------------------------------------ usage
    def usage(self, sub: Any) -> dict:
        """订阅用量：返回 ``Subscription-Userinfo`` 那四个键里**真有值**的那些。

        绝不编数：取不到就**不带这个键**，下发方据此不发该字段（见
        ``api_sub._std_headers``）。客户端把 ``total=0`` 读成"流量用完了"、
        把 ``upload=0`` 读成"从没上传过"，假值比缺值更有害。

        数据来源按优先级：

        1. ``subscriptions.ttl_expires_at`` → ``expire``（真实有效期，秒）;
        2. 同一行的流量列 —— **现在库里没有**（``subscriptions`` 只有 ``sync_count``，
           ``subscription_kernel_stats`` 只有 ``fetch_count`` / ``last_bytes``，后者是
           **配置下载字节数、不是流量**）。将来迁移出 ``upload_bytes`` /
           ``download_bytes`` / ``total_bytes`` 时这里自动生效，不用改调用方；
        3. 注入的 ``usage_provider(sub)``（真实流量统计的接线点），覆盖前两者。
        """
        row = sub
        if isinstance(row, str):
            row = self.get_by_id(row)
        if not isinstance(row, dict):
            return {}

        out: dict[str, int] = {}
        exp = row.get("ttl_expires_at")
        if exp is not None:
            try:
                out["expire"] = int(float(exp))
            except (TypeError, ValueError):
                pass
        for field, col in USAGE_COLUMNS.items():
            val = row.get(col)
            if val is None:
                continue
            try:
                out[field] = int(val)
            except (TypeError, ValueError):
                continue

        provider = self.usage_provider
        if provider is not None:
            try:
                extra = provider(dict(row)) or {}
            except Exception:  # noqa: BLE001
                extra = {}
            if isinstance(extra, dict):
                for field in USAGE_FIELDS:
                    val = extra.get(field)
                    if val is None:
                        continue
                    try:
                        out[field] = int(val)
                    except (TypeError, ValueError):
                        continue

        return {k: out[k] for k in USAGE_FIELDS if k in out}

    # ------------------------------------------------------------------ logging
    def _log(self, ip, ua, sub_id, label, kernels, size, result, detail="") -> None:
        try:
            self.db.insert("pull_log", {
                "ts": self.now(),
                "key_id": sub_id,
                "label": label,
                "ip": ip,
                "ua": (str(ua)[:200] if ua is not None else None),
                "kernels": kernels,
                "bytes": int(size or 0),
                "result": result,
                "detail": detail[:500] if isinstance(detail, str) else util.dumps(detail),
            })
        except Exception:
            pass

    # ------------------------------------------------------------------ manifest
    def manifest(self, token: str, ip: Any = None, ua: Any = None,
                method: str = "GET", charge: bool | None = None, **kw) -> dict:
        if charge is None:
            charge = (str(method).upper() != "HEAD")
        # 对外前缀（'' 或 '/pcc'）：清单里每一路内核的地址都要带上它
        prefix = str(kw.get("prefix") or "").rstrip("/")

        sub = self.resolve(token)
        self._access_check(sub)
        sid = sub["id"]

        if not charge:
            # HEAD / 不扣额度路径：不签发 ticket、不调 provider
            return {
                "subscription": sid,
                "label": sub.get("label"),
                "syncs_used": sub.get("sync_count", 0),
                "syncs_max": sub.get("max_syncs", 0),
                "kernels": sub.get("kernels", []),
            }

        # 配额预检查
        if (sub.get("max_syncs") or 0) > 0 and (sub.get("sync_count") or 0) >= (sub.get("max_syncs") or 0):
            self._log(ip, ua, sid, sub.get("label"), ",".join(sub.get("kernels", [])), 0,
                      "rejected", "quota_exhausted")
            raise ApiError(429, "quota_exhausted", "subscription quota exhausted")

        now = self.now()
        # 原子扣减
        n = self.db.execute(
            "UPDATE subscriptions SET sync_count=sync_count+1, updated_at=? "
            "WHERE id=? AND state='active' AND (max_syncs=0 OR sync_count<max_syncs)",
            (now, sid),
        )
        if n == 0:
            fresh = self.get_by_id(sid)
            if fresh is not None and fresh.get("state") != "active":
                if fresh.get("state") == "disabled":
                    raise ApiError(403, "disabled", "subscription disabled")
                if fresh.get("state") == "revoked":
                    raise ApiError(410, "revoked", "subscription revoked")
            self._log(ip, ua, sid, sub.get("label"), ",".join(sub.get("kernels", [])), 0,
                      "rejected", "quota_exhausted")
            raise ApiError(429, "quota_exhausted", "subscription quota exhausted")

        fresh = self.get_by_id(sid)
        if fresh is None:
            raise ApiError(404, "invalid_token", "invalid subscription token")

        # 签发 ticket
        ticket_id = util.new_id("tk", 12)
        ticket_expires = self.now() + self.ticket_ttl
        self.db.insert("subscription_tickets", {
            "id": ticket_id,
            "subscription_id": sid,
            "issued_at": now,
            "expires_at": ticket_expires,
            "kernels": util.dumps(fresh.get("kernels", [])),
            "consumed": 0,
        })

        kernels_out = []
        total_bytes = 0
        for k in fresh.get("kernels", []):
            info = {
                "id": k,
                "available": False,
                "format": "",
                "url": f"{prefix}/sub/{token}/{k}",
                "bytes": 0,
                "generated_at": now,
                "count": 0,
            }
            try:
                res = self.content_provider(k)
                if isinstance(res, dict):
                    info["available"] = bool(res.get("available", True))
                    if "reason" in res:
                        info["reason"] = res.get("reason")
                    info["format"] = res.get("format", info["format"])
                    info["bytes"] = int(res.get("bytes", 0) or 0)
                    info["generated_at"] = res.get("generated_at", now)
                    info["count"] = int(res.get("count", 0) or 0)
                    # 导不出的节点**不许静默少**：把 skipped 原因随通道元数据一起给出去
                    # （2026-12-11 验收：xray 11 个节点只导出 3 条，客户端看不出少了什么）。
                    if int(res.get("skipped_count", 0) or 0) or res.get("skipped"):
                        info["skipped"] = res.get("skipped") or []
                        info["skipped_count"] = int(
                            res.get("skipped_count") or len(info["skipped"]))
                    if res.get("total") is not None:
                        info["total"] = int(res.get("total") or 0)
                    if res.get("client_import"):
                        info["client_import"] = res.get("client_import")
                    if "content" in res and not info["bytes"]:
                        try:
                            info["bytes"] = len(str(res.get("content", "")).encode("utf-8"))
                        except Exception:
                            pass
                else:
                    info["available"] = True
            except Exception as e:  # noqa: BLE001
                info["available"] = False
                info["reason"] = str(e)
                self._log(ip, ua, sid, fresh.get("label"), k, 0, "failed", str(e))
            kernels_out.append(info)
            total_bytes += int(info.get("bytes") or 0)

        self._log(ip, ua, sid, fresh.get("label"), ",".join(fresh.get("kernels", [])),
                  total_bytes, "ok", "")

        return {
            "subscription": sid,
            "label": fresh.get("label"),
            "issued_at": now,
            "expires_at": ticket_expires,
            "sync_ticket": ticket_id,
            "ticket_expires_at": ticket_expires,
            "syncs_used": fresh.get("sync_count", 0),
            "syncs_max": fresh.get("max_syncs", 0),
            "kernels": kernels_out,
        }

    # ------------------------------------------------------------------ fetch channel
    def fetch(self, token: str, kernel: str, ticket: str | None = None,
              ip: Any = None, ua: Any = None, method: str = "GET", **kw) -> dict:
        return self.fetch_channel(token, kernel, ticket=ticket, ip=ip, ua=ua, method=method, **kw)

    def fetch_channel(self, token: str, kernel: str, ticket: str | None = None,
                      ip: Any = None, ua: Any = None, method: str = "GET", **kw) -> dict:
        sub = self.resolve(token)
        self._access_check(sub)
        sid = sub["id"]
        now = self.now()

        if not ticket:
            self._log(ip, ua, sid, sub.get("label"), kernel, 0, "rejected", "ticket_missing")
            raise ApiError(401, "ticket_missing", "missing sync ticket")

        trow = self.db.q1("SELECT * FROM subscription_tickets WHERE id=?", (ticket,))
        if trow is None:
            self._log(ip, ua, sid, sub.get("label"), kernel, 0, "rejected", "ticket_invalid")
            raise ApiError(401, "ticket_invalid", "invalid sync ticket")
        ticket_obj = to_dict(trow)
        if not hmac.compare_digest(str(ticket_obj.get("id")), str(ticket)):
            self._log(ip, ua, sid, sub.get("label"), kernel, 0, "rejected", "ticket_invalid")
            raise ApiError(401, "ticket_invalid", "invalid sync ticket")
        if ticket_obj.get("subscription_id") != sid:
            self._log(ip, ua, sid, sub.get("label"), kernel, 0, "rejected", "ticket_invalid")
            raise ApiError(401, "ticket_invalid", "ticket does not belong to this subscription")
        if self.now() > float(ticket_obj.get("expires_at", 0)):
            self._log(ip, ua, sid, sub.get("label"), kernel, 0, "rejected", "ticket_expired")
            raise ApiError(401, "ticket_expired", "sync ticket expired")

        allowed = ticket_obj.get("kernels")
        if isinstance(allowed, str):
            allowed = util.loads(allowed, [])
        if allowed is None:
            allowed = []
        if kernel not in allowed:
            self._log(ip, ua, sid, sub.get("label"), kernel, 0, "rejected", "kernel_not_in_ticket")
            raise ApiError(403, "kernel_not_in_ticket", "kernel not included in this sync ticket")

        if kernel not in (sub.get("kernels") or []):
            self._log(ip, ua, sid, sub.get("label"), kernel, 0, "rejected", "kernel_not_allowed")
            raise ApiError(403, "kernel_not_allowed", "kernel not in subscription")

        if str(method).upper() == "HEAD":
            return {
                "kernel": kernel,
                "available": True,
                "content": "",
                "format": "",
                "bytes": 0,
                "content_type": "text/plain; charset=utf-8",
            }

        try:
            res = self.content_provider(kernel)
        except Exception as e:  # noqa: BLE001
            self._log(ip, ua, sid, sub.get("label"), kernel, 0, "failed", str(e))
            raise ApiError(503, "content_unavailable", str(e))

        res = res or {}
        if not bool(res.get("available", True)):
            reason = res.get("reason", "content unavailable")
            self._log(ip, ua, sid, sub.get("label"), kernel, 0, "failed", str(reason))
            raise ApiError(503, "content_unavailable", str(reason))

        content = res.get("content", "")
        fmt = res.get("format", "")
        if res.get("bytes") is not None:
            bcount = int(res.get("bytes") or 0)
        else:
            try:
                bcount = len(str(content).encode("utf-8"))
            except Exception:
                bcount = 0
        if not bcount:
            try:
                bcount = len(str(content).encode("utf-8"))
            except Exception:
                bcount = 0

        ct = _content_type(fmt)

        # 更新通道统计
        try:
            existing = self.db.q1(
                "SELECT fetch_count FROM subscription_kernel_stats "
                "WHERE subscription_id=? AND kernel=?", (sid, kernel))
            if existing is None:
                self.db.insert("subscription_kernel_stats", {
                    "subscription_id": sid,
                    "kernel": kernel,
                    "fetch_count": 1,
                    "last_fetch_at": self.now(),
                    "last_bytes": bcount,
                })
            else:
                self.db.execute(
                    "UPDATE subscription_kernel_stats SET fetch_count=fetch_count+1, "
                    "last_fetch_at=?, last_bytes=? WHERE subscription_id=? AND kernel=?",
                    (self.now(), bcount, sid, kernel),
                )
        except Exception:
            pass

        self._log(ip, ua, sid, sub.get("label"), kernel, bcount, "ok", "")

        return {
            "kernel": kernel,
            "available": True,
            "content": content,
            "format": fmt,
            "bytes": bcount,
            "content_type": ct,
            "generated_at": res.get("generated_at", self.now()),
            "count": int(res.get("count", 0) or 0),
            "skipped": res.get("skipped") or [],
            "skipped_count": int(res.get("skipped_count", 0) or 0),
        }

    # aliases
    pull = fetch
    pull_channel = fetch_channel
    get_content = fetch_channel
    channel = fetch_channel

    # ------------------------------------------------------------------ tickets
    def issue_ticket(self, sub_id: str, kernels: Any = None, ttl: float | None = None) -> dict:
        sub = self.get_by_id(sub_id)
        if sub is None:
            raise not_found("unknown subscription")
        if kernels is None:
            kernels = sub.get("kernels", [])
        now = self.now()
        tid = util.new_id("tk", 12)
        exp = now + (ttl if ttl is not None else self.ticket_ttl)
        self.db.insert("subscription_tickets", {
            "id": tid,
            "subscription_id": sub_id,
            "issued_at": now,
            "expires_at": exp,
            "kernels": util.dumps(kernels),
            "consumed": 0,
        })
        return {"id": tid, "ticket": tid, "subscription_id": sub_id,
                "issued_at": now, "expires_at": exp, "kernels": kernels}

    def get_ticket(self, ticket_id: str) -> dict | None:
        row = self.db.q1("SELECT * FROM subscription_tickets WHERE id=?", (ticket_id,))
        if row is None:
            return None
        d = to_dict(row)
        if isinstance(d.get("kernels"), str):
            d["kernels"] = util.loads(d["kernels"], [])
        return d


def _content_type(fmt: str | None) -> str:
    """通道 ``format`` → HTTP ``Content-Type``。

    这里必须覆盖 ``sub_content`` **真实返回的** format 名（不是我们临时另起的别名）：
    客户端和 UA 直连模式下发的都是同一种内容，类型不一致会让客户端按错的解析器处理
    （例：把 sing-box JSON 标成 ``text/plain``，有的客户端只当纯文本存下来）。
    """
    fmt = (fmt or "").lower().strip()
    mapping = {
        "json": "application/json; charset=utf-8",
        "yaml": "text/yaml; charset=utf-8",
        "yml": "text/yaml; charset=utf-8",
        "toml": "text/plain; charset=utf-8",
        "base64": "text/plain; charset=utf-8",
        "uri": "text/plain; charset=utf-8",
        "text": "text/plain; charset=utf-8",
        "plain": "text/plain; charset=utf-8",
        # ---- 四个内核 + 聚合通道的真实 format（口径见 sub_content 各 collector）----
        # xray 通道是分享链接列表（xbd import-file / v2ray 系订阅吃的就是它）
        "xray-uri-list": "text/plain; charset=utf-8",
        # mihomo 通道是 proxies 片段
        "mihomo-proxies-yaml": "text/yaml; charset=utf-8",
        # sing-box 通道是 {"outbounds": [...]}
        "sing-box-outbounds-json": "application/json; charset=utf-8",
        # hysteria2 通道是 JSON 信封（hysteria 原生段 + mihomo 段 + nodes）。
        # 旧 format 名 hy2-client-yaml 的正文其实一直是 JSON，保留别名并纠正类型。
        "hy2-client-json": "application/json; charset=utf-8",
        "hy2-client-yaml": "application/json; charset=utf-8",
        # 聚合通道：拉下来就是一份完整 mihomo 客户端配置，按 YAML 下发。
        "mihomo-config-yaml": "text/yaml; charset=utf-8",
    }
    return mapping.get(fmt, "text/plain; charset=utf-8")


def _default_provider(kernel: str) -> dict:
    return {
        "available": False,
        "reason": "no content provider configured",
        "content": "",
        "format": "",
        "bytes": 0,
        "generated_at": util.now(),
        "count": 0,
    }


# 兼容别名
SubscriptionService = SubscriptionManager
Subscriptions = SubscriptionManager
Manager = SubscriptionManager
SubscriptionStore = SubscriptionManager


def sha256_token(token: str) -> str:
    return _sha256(token)
