"""四合一订阅 HTTP 路由（public，token 授权）。

一个端点、两种形态 —— **按 UA 决定下发什么**（借鉴 Hiddify 的单端点思路，
只是思路：它的面板是 CC BY-NC-SA 4.0，代码与文案一律不搬）：

  * ``GET /sub/{token}`` 且 UA 能识别出代理客户端（clash / mihomo / sing-box /
    v2ray / xray / shadowrocket / hiddify / nekoray / nekobox …）
    → **直接**返回该客户端能导入的那份配置（YAML / JSON / URI 列表）。
    真实客户端就是这么用的：一个 URL 拉完即用，不会先读清单再按 ticket 逐个通道取。
  * UA 识别不出来（浏览器、curl、空 UA、监控脚本）→ 仍然返回清单 manifest JSON，
    与改造前逐字节一致（向后兼容：既有调用方、MCP、文档、测试都不受影响）。

鉴权口径两条路径都不变：清单与直连都要过 token/状态/额度校验；``/sub/{token}/{kernel}``
通道照旧要 ticket（``Authorization: Bearer`` 或 ``?ticket=``），HEAD 一律只校验不扣额度。

行为矩阵（UA × 路径 × 返回内容 × Content-Type × 额外头）是验收依据，
见 ``docs/30-subscription-endpoints.md``。
"""
from __future__ import annotations

import base64

from . import util
from .util import ApiError, not_found
from .web import Request, Response

KERNELS = ["xray", "mihomo", "sing-box", "hysteria2"]

#: 可下发的通道 = 四内核 + ``mihomo-all``（四核 mihomo 产物的聚合配置）。
CHANNELS = KERNELS + ["mihomo-all"]

# --------------------------------------------------------------------------- 标准订阅头
#: 客户端多久回来同步一次（小时），下发头 ``Profile-Update-Interval``。
#: PCC 现阶段**没有**这个可配置项（设置里没有"订阅刷新间隔"），所以给规范默认值 12
#: （半天一次：产物变了最少半天内生效，又不至于把 /sub 打成轮询接口）。
UPDATE_INTERVAL_HOURS = 12

#: ``Support-Url``：客户端"求助 / 支持"按钮打开的地址 = PCC 自己的仓库。
#: 唯一真源是 ``install.sh`` 的 ``REPO_SLUG="mi1314cat/Proxy-Control-Center"``
#: （``REPO_URL="https://github.com/${REPO_SLUG}"``），Python 侧没有第二份，这里照抄同一值。
SUPPORT_URL = "https://github.com/mi1314cat/Proxy-Control-Center"

#: ``Subscription-Userinfo`` 的键顺序（规范口径，客户端按 key 解析、不依赖顺序）。
USERINFO_FIELDS = ("upload", "download", "total", "expire")

# --------------------------------------------------------------------------- UA → 通道
#: UA 关键词 → 该客户端**能直接导入**的通道（按优先级排列）。
#:
#: * 匹配方式是**小写子串**，不是精确 UA：各家 UA 五花八门
#:   （``ClashMetaForAndroid/2.11.5.Meta``、``mihomo/1.19.0``、
#:   ``SFA/1.11.0 (sing-box 1.11.0)``、``v2rayNG/1.9.16``、``Shadowrocket/2.2.29``…），
#:   精确匹配必然漏一大片。
#: * **首个命中的行生效**，行序 = 优先级，所以更"专有"的关键词必须排在前面。
#: * 想加新客户端：只改这张表（**不许**在下面写 if/else 散落分支）。
#:
#: 通道选择的依据（每个都是"这个客户端真的能吃这个格式"，不是猜的）：
#:   * clash 系（Clash / Clash.Meta / mihomo / Stash / Surfboard / FlClash /
#:     Clash Verge Rev …）吃 mihomo 配置：优先 ``mihomo-all`` —— 它是一份**完整**
#:     配置（proxies + proxy-groups + rules，导入即能选节点）；订阅里没有聚合通道
#:     时退 ``mihomo``（只有 ``proxies:`` 段，出口规则要客户端自己写）。
#:   * sing-box 系（sing-box / SFA / SFI / SFM / SFV 是官方各平台 App 的 UA 前缀、
#:     NekoBox）吃 sing-box outbounds JSON；NekoBox 的内核就是 sing-box。
#:   * v2ray / xray 系（v2rayN / v2rayNG / NekoRay / Shadowrocket / xray）吃**分享链接
#:     列表**：这几个客户端的"订阅"本质就是 URI 列表（base64 或明文）。
#:     NekoRay 属 xray 系（与 NekoBox 不是一回事），所以走 ``xray``。
#:   * Hiddify 的内核是 sing-box 分支（Hiddify-core），原生吃 sing-box 配置；
#:     它同时支持"v2ray 订阅链接"，所以 URI 列表排在最后兜底。
UA_CHANNEL_TABLE: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    # UA 关键词（全小写子串）                                 可下发的通道（按优先级）
    (("hiddify",),                                        ("sing-box", "mihomo-all", "mihomo", "xray")),
    (("clash", "mihomo", "stash", "surfboard", "flclash"), ("mihomo-all", "mihomo")),
    (("sing-box", "singbox", "sfa/", "sfi/", "sfm/", "sfv/", "nekobox"), ("sing-box",)),
    (("v2ray", "xray", "nekoray", "shadowrocket"),          ("xray",)),
)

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
    # 流量统计的接线点：库里目前没有每订阅的流量计数器，接上之前"没有这个头"，
    # 绝不用配置字节数冒充流量（见 subscriptions.SubscriptionManager.usage）。
    up = None
    for attr in ("subscription_usage", "usage_provider", "sub_usage_provider"):
        up = getattr(ctx, attr, None)
        if up is not None:
            break
    from .subscriptions import SubscriptionManager
    m = SubscriptionManager(ctx.db, cp or _default_provider, usage_provider=up)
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


# --------------------------------------------------------------------------- 标准头构造
def _profile_title(label: str) -> str:
    """``Profile-Title`` 的值：非 ASCII（或含控制字符）→ ``base64:`` + UTF-8 的 base64。

    Clash / mihomo / sing-box 客户端都按 ``base64:`` 前缀判断要不要解码；纯可见
    ASCII 的名字原样给，客户端显示更直观。控制字符也必须走 base64：它们是 ASCII，
    但直接塞进响应头就是响应拆分/显示错乱。
    """
    raw = str(label or "")
    needs_b64 = any(ord(c) < 0x20 or ord(c) == 0x7F or ord(c) > 0x7E for c in raw)
    if not needs_b64:
        return raw
    return "base64:" + base64.b64encode(raw.encode("utf-8")).decode("ascii")


def _userinfo(usage: dict) -> str:
    """``Subscription-Userinfo`` 的值：只拼**真有值**的键（没有的键不写，更不填 0）。"""
    parts = [f"{k}={int(usage[k])}" for k in USERINFO_FIELDS if k in usage]
    return "; ".join(parts)


def _panel_base(ctx, req) -> str:
    """``Profile-Web-Page-Url`` 的值：面板的对外地址（绝对 http(s) URL）。

    与「订阅管理页显示的订阅链接」同一个解析器（``api_sub_admin.resolve_public_base``）：
    站点设置 → ``PCC_PUBLIC_BASE_URL`` → 自动探测，并且**自动带上挂载前缀**。
    解析不出绝对地址（只有 ``/pcc`` 这种相对值）就不发这个头 —— 发出去也用不了。
    """
    try:
        mount = (req.ctx or {}).get("mount", "") or ""
    except Exception:  # noqa: BLE001
        mount = ""
    try:
        from .api_sub_admin import resolve_public_base
        base = (resolve_public_base(ctx, mount) or "").strip().rstrip("/")
    except Exception:  # noqa: BLE001
        return ""
    if not base.lower().startswith(("http://", "https://")):
        return ""
    return base


def _std_headers(ctx, req, mgr, sub) -> list[tuple[str, str]]:
    """五个标准订阅头（Hiddify ``add_headers()`` 同款语义）。

    **取不到就不发那条头**：假值比没有更糟 —— 客户端会把 ``total=0`` 当成"没流量了"，
    把 ``upload=0`` 当成"从没用过"。数值一律来自真实数据源，见
    ``SubscriptionManager.usage()``。
    """
    headers: list[tuple[str, str]] = []

    usage = {}
    try:
        usage = mgr.usage(sub or {}) or {}
    except Exception:  # noqa: BLE001
        usage = {}
    if usage:
        headers.append(("Subscription-Userinfo", _userinfo(usage)))

    title = (sub or {}).get("label")
    if title:
        headers.append(("Profile-Title", _profile_title(str(title))))

    headers.append(("Profile-Update-Interval", str(int(UPDATE_INTERVAL_HOURS))))

    page = _panel_base(ctx, req)
    if page:
        headers.append(("Profile-Web-Page-Url", page))

    if SUPPORT_URL:
        headers.append(("Support-Url", SUPPORT_URL))

    return headers


def _ua_channels(ua: str, sub_kernels) -> list[str]:
    """按 UA 表挑出该客户端能用的通道（保序，且必须在本次订阅的通道集合里）。

    认出了客户端但本次订阅没有它能吃的通道 → 返回空列表，调用方退回清单 JSON
    （**不能**把不认识的格式硬塞给客户端，那比 manifest 更难排查）。
    """
    text = (ua or "").strip().lower()
    if not text:
        return []
    have = [str(k) for k in (sub_kernels or [])]
    for tokens, channels in UA_CHANNEL_TABLE:
        if not any(tok in text for tok in tokens):
            continue
        return [c for c in channels if c in have]
    return []


def _direct_response(mgr, token: str, kernels: list[str], manifest: dict,
                     ip, ua) -> tuple[str, dict] | None:
    """把本次签发的那张 ticket 直接用在第一条可用通道上。

    返回 ``(kernel, fetch_result)``；所有候选通道此刻都不可用则返回 ``None``
    （调用方退回清单 JSON）。只吞 503（产物缺失），鉴权/状态类错误照旧抛出。
    """
    ticket = manifest.get("sync_ticket")
    for kernel in kernels:
        try:
            res = mgr.fetch_channel(token, kernel, ticket=ticket, ip=ip, ua=ua)
        except ApiError as e:
            if e.status == 503:
                continue
            raise
        return kernel, res
    return None


def register(router, ctx) -> None:
    mgr = _manager(ctx)

    @router.get("/sub/{token}", auth="public")
    def manifest(req, token: str):
        ip = req.client_ip
        ua = (req.header("user-agent") or "")[:200]
        sub = mgr.validate_manifest(token)
        std = _std_headers(ctx, req, mgr, sub)
        if req.method == "HEAD":
            return Response(status=200, body=b"",
                            headers=[("Cache-Control", "no-store")] + std)
        # 子路径挂载：清单里给客户端的内核通道地址也要带"对外前缀"，
        # 否则客户端拿到 /sub/<token>/<kernel> 会去宿主根取（404）。
        data = mgr.manifest(token, ip=ip, ua=ua, method=req.method,
                            prefix=req.ctx.get("mount", ""))
        # UA 能识别 → 单端点直连：清单已经扣过额度、签好 ticket，直接兑现成内容。
        wanted = _ua_channels(ua, (sub or {}).get("kernels") or [])
        hit = _direct_response(mgr, token, wanted, data, ip=ip, ua=ua) if wanted else None
        if hit is not None:
            kernel, res = hit
            return Response(status=200, body=res.get("content", ""),
                            content_type=res.get("content_type")
                            or "text/plain; charset=utf-8",
                            headers=[("Cache-Control", "no-store"),
                                     ("X-PCC-Channel", kernel)] + std)
        return Response(status=200, body=data,
                        headers=[("Cache-Control", "no-store"),
                                 ("X-PCC-Ticket-Transport",
                                  "Authorization: Bearer <ticket>")] + std)

    @router.get("/sub/{token}/{kernel}", auth="public")
    def channel(req, token: str, kernel: str):
        if kernel not in CHANNELS:
            raise not_found(f"unknown kernel '{kernel}'")
        ip = req.client_ip
        ua = (req.header("user-agent") or "")[:200]
        ticket = _ticket_from_request(req)
        sub = mgr.resolve(token)
        if req.method == "HEAD":
            if ticket:
                mgr.fetch_channel(token, kernel, ticket=ticket, ip=ip, ua=ua, method="HEAD")
            else:
                mgr.validate_channel(token, kernel, ticket=ticket)
            std = _std_headers(ctx, req, mgr, sub)
            return Response(status=200, body=b"",
                            headers=[("Cache-Control", "no-store")] + std)
        data = mgr.fetch_channel(token, kernel, ticket=ticket, ip=ip, ua=ua, method=req.method)
        ct = data.get("content_type") or "text/plain; charset=utf-8"
        std = _std_headers(ctx, req, mgr, sub)
        return Response(status=200, body=data.get("content", ""),
                        content_type=ct,
                        headers=[("Cache-Control", "no-store")] + std)
