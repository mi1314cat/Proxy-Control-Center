"""流量 / 在线 / 延迟采集（阶段 4）。

背景：PCC 之前**没有任何真实用量数据**——面板上的 "online" 只是"主机可达"。
四个内核里，只有 mihomo 现在就能零改动读到（本地 external-controller REST）：

    GET /version      内核版本
    GET /connections  {downloadTotal, uploadTotal, connections[], memory}
    GET /proxies      代理清单
    GET /proxies/{n}/delay?url=…&timeout=…   节点延迟（ms）

另外三个内核要改配置才能读到（xray: api+stats；hysteria2: trafficStats；
sing-box: 这版内核没编译 v2ray_api，只能整机聚合），见
`handoff/design-2026-12-09/traffic-online-latency.md`。

原则：**读不到就说读不到**，不编数据。`snapshot()` 对不支持的核返回
`supported:false + reason`，而不是 0。
"""

from __future__ import annotations

import json
import urllib.parse
import urllib.request

from . import util

#: mihomo 的本地控制器（默认只监听回环；secret 为空是 RN 现状）
MIHOMO_CONTROLLER = "http://127.0.0.1:9090"
TIMEOUT = 3.0

#: 延迟探测只允许这些目标（安全设计：不接受任意 URL，避免被当探测跳板）
DELAY_TARGETS = {
    "gstatic": "http://www.gstatic.com/generate_204",
    "github": "https://github.com/robots.txt",
}


def _get(path: str, timeout: float = TIMEOUT) -> dict:
    url = MIHOMO_CONTROLLER.rstrip("/") + path
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - 固定本机地址
        raw = resp.read(256 * 1024)
    return json.loads(raw.decode("utf-8", "replace") or "{}")


def _inbound_of(conn: dict) -> str:
    """从一条连接里取"它属于哪个入口/listener"。

    mihomo 在 `metadata.inboundName` 里给入口名（有时是 inboundPort）；
    拿不到就归到 `unknown`，不猜。
    """
    meta = (conn or {}).get("metadata") or {}
    name = str(meta.get("inboundName") or "").strip()
    if name:
        return name
    port = meta.get("inboundPort")
    if port:
        return f"port:{port}"
    return "unknown"


def mihomo_snapshot(include_connections: bool = True) -> dict:
    """mihomo 的实时快照：总量、内存、按入口聚合、以及活跃连接数。"""
    out: dict = {"kernel": "mihomo", "supported": True,
                 "source": "external-controller(127.0.0.1:9090)"}
    try:
        ver = _get("/version")
        out["version"] = ver.get("version") or None
    except Exception as e:  # noqa: BLE001
        return {"kernel": "mihomo", "supported": False,
                "reason": f"读不到 mihomo 控制器（{type(e).__name__}: {e}）；"
                          "确认 external-controller 在 127.0.0.1:9090 且未设 secret"}
    try:
        conns = _get("/connections")
    except Exception as e:  # noqa: BLE001
        return {"kernel": "mihomo", "supported": False,
                "reason": f"/connections 读取失败（{type(e).__name__}: {e}）"}

    items = conns.get("connections") or []
    per: dict[str, dict] = {}
    for c in items:
        key = _inbound_of(c)
        slot = per.setdefault(key, {"inbound": key, "connections": 0,
                                    "upload": 0, "download": 0})
        slot["connections"] += 1
        slot["upload"] += int(c.get("upload") or 0)
        slot["download"] += int(c.get("download") or 0)
    out.update({
        "upload_total": int(conns.get("uploadTotal") or 0),
        "download_total": int(conns.get("downloadTotal") or 0),
        "memory_bytes": int(conns.get("memory") or 0),
        "active_connections": len(items),
        "by_inbound": sorted(per.values(), key=lambda x: -(x["upload"] + x["download"])),
        "note": "总量来自内核自启动以来的累计；by_inbound 只统计**当前活跃**连接，"
                "空闲时会为空（不是 0 流量）",
    })
    if include_connections:
        out["connections"] = [
            {"inbound": _inbound_of(c),
             "host": ((c.get("metadata") or {}).get("host") or "")[:120],
             "dest": ((c.get("metadata") or {}).get("destinationIP") or "")[:64],
             "port": ((c.get("metadata") or {}).get("destinationPort") or None),
             "rule": (c.get("rule") or "")[:60],
             "chains": (c.get("chains") or [])[:4],
             "upload": int(c.get("upload") or 0),
             "download": int(c.get("download") or 0)}
            for c in items[:50]
        ]
    return out


def mihomo_delay(proxy: str, target: str = "gstatic") -> dict:
    """对 mihomo 的一个 proxy 做一次延迟探测（毫秒）。"""
    name = (proxy or "").strip()
    if not name:
        raise util.bad_request("缺少 proxy 名称")
    url = DELAY_TARGETS.get((target or "gstatic").strip().lower())
    if not url:
        raise util.bad_request(f"target 只能是 {', '.join(DELAY_TARGETS)}")
    q = urllib.parse.urlencode({"url": url, "timeout": 5000})
    try:
        data = _get(f"/proxies/{urllib.parse.quote(name, safe='')}/delay?{q}", timeout=8)
    except Exception as e:  # noqa: BLE001
        return {"kernel": "mihomo", "proxy": name, "ok": False,
                "error": f"{type(e).__name__}: {e}"}
    delay = data.get("delay")
    return {"kernel": "mihomo", "proxy": name, "ok": delay is not None,
            "delay_ms": delay, "target": url}


def proxies() -> list[dict]:
    """mihomo 的 proxy 清单（只回名字/类型/是否可用）。"""
    data = _get("/proxies")
    out = []
    for name, p in (data.get("proxies") or {}).items():
        out.append({"name": name, "type": p.get("type"),
                    "now": p.get("now"), "alive": p.get("alive")})
    return sorted(out, key=lambda x: str(x.get("name")))


def snapshot() -> dict:
    """四个内核的用量总览：mihomo 有数据，其余三个如实说明为什么读不到。"""
    return {
        "kernels": [
            mihomo_snapshot(include_connections=True),
            {"kernel": "xray", "supported": False,
             "reason": "xray 未开 api/stats（需追加 api+stats 配置并重启一次）；"
                       "开了之后可读 GET /debug/vars 的 inbound 三层计数"},
            {"kernel": "hysteria2", "supported": False,
             "reason": "hysteria2 未配 trafficStats（需在 yaml 加 trafficStats:listen/secret 并重启）；"
                       "配好后 /traffic 与 /online 可读，但 client id 恒为 user（只有聚合）"},
            {"kernel": "sing-box", "supported": False,
             "reason": "该构建未编译 with_v2ray_api，拿不到分入口计数；"
                       "clash_api 只能给整机聚合（且需先改配置生成器，否则被 kctl 冲掉）"},
        ],
        "note": "读不到就返回 supported:false + 原因，不返回 0 冒充",
    }
