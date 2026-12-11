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
    # 粒度与另三个内核用同一套说法（mihomo 的 metadata.inboundName 能归到入口，
    # 所以是 per-inbound）；不然四行并排时只有它没有粒度标签，用户会以为"它不权威"。
    out: dict = {"kernel": "mihomo", "supported": True,
                 "granularity": "per-inbound",
                 "scope": "按入口可归因（能看到每个节点的量）",
                 "format": "mihomo-rest",
                 "disable_action": None,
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


#: 面向用户的短提示（面板一行显示）；技术细节放 detail，不挤在一行里
_XRAY_HINT = "没开 stats。到「内核工作区 → 高级」点一下就能开（kctl server stats enable）"
_HY2_HINT = "没开 trafficStats。开了也只有 `user` 一个聚合维度（内核限制）"
_SINGBOX_HINT = "没开 clash_api。开了也只有整机聚合，看不到单节点（这个构建没编译 v2ray_api）"


def _read_text(path: str, limit: int = 4096) -> str:
    """读一个本地文本文件（用来取内核写下的 stats secret）。读不到回空串。"""
    try:
        with open(path, "rb") as fh:  # noqa: PTH123 - 固定由内核 status 给出的绝对路径
            return fh.read(limit).decode("utf-8", "replace").strip()
    except OSError:
        return ""


def _http_json(url: str, headers: dict | None = None,
               timeout: float = 2.0, first_line: bool = False) -> dict:
    """读一个**回环**上的 JSON 端点。只在 127.0.0.1/localhost 上工作。

    `first_line=True` 用于流式端点（clash_api 的 /traffic 每秒一行）：只取第一行，
    不把连接挂住 —— 面板接口不能被内核的 SSE 拖死。
    """
    parsed = urllib.parse.urlparse(url or "")
    if parsed.scheme not in ("http", "https") or parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError(f"stats endpoint 必须是回环地址：{url!r}")
    req = urllib.request.Request(url, headers={"Accept": "application/json", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - 已被上面限定为回环
        raw = resp.readline() if first_line else resp.read(256 * 1024)
    return json.loads(raw.decode("utf-8", "replace") or "{}")


def _stats_status(project: str, call=None) -> dict | None:
    """问内核：你的 stats 开了吗、在哪读、什么粒度、要不要密钥。

    返回 `None` = 这个内核的 kctl 根本没有 `server stats`（老版本），调用方按"未接入"处理。
    """
    from . import kernelcli  # 局部导入：traffic 被 tools/ 和测试单独 import 时也不炸
    caller = call or kernelcli.call   # 注入口：测试传一个假调用器，不去改全局（避免测试互相污染）
    try:
        doc = caller(project, "server", "stats", "status", timeout=6.0)
    except kernelcli.CliError as e:
        # UNSUPPORTED/未实现/找不到 kctl = 这台机器上的这个内核还没有 stats 命令 —— 当成"没接"，
        # 但把内核/适配层的原话作为 detail 带上（用户排障要看得出是"没装"还是"版本老"）。
        return {"enabled": False, "no_command": True,
                "detail": str(e.message or e.code or "").strip()}
    except Exception as e:  # noqa: BLE001 - 探针不许把面板打挂
        return {"enabled": False, "no_command": True,
                "detail": f"kctl 调用失败（{type(e).__name__}: {e}）"}
    data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
    return data


def _xray_totals(endpoint: str) -> dict:
    """xray：`GET /debug/vars` 的 per-inbound 计数。

    **实测有兩種形状**（都认，别只按一种写）：
      A) 新版 metrics（RN 26.11.9 实测）嵌套：
         `{"stats": {"inbound": {"<tag>": {"uplink": N, "downlink": N}}, …}}`
         （有的版本多一层 `traffic`：`{"<tag>": {"traffic": {"uplink": …}}}`）
      B) 扁平 expvar / `xray api statsquery` 风格：
         `{"stats": {"inbound>>>tag>>>traffic>>>uplink": N, …}}`

    `api` 这个 tag 是 metrics 自己的入站，不是用户节点，剔掉。
    """
    doc = _http_json(endpoint.rstrip("/") + "/debug/vars", timeout=2.5)
    stats = doc.get("stats") if isinstance(doc.get("stats"), dict) else doc
    up = dn = 0
    per: dict[str, dict] = {}

    def _add(tag: str, u: int, d: int) -> None:
        if not tag or tag == "api":
            return
        slot = per.setdefault(tag, {"inbound": tag, "upload": 0, "download": 0})
        slot["upload"] += u
        slot["download"] += d

    inbound = (stats or {}).get("inbound")
    if isinstance(inbound, dict):
        for tag, val in inbound.items():
            if not isinstance(val, dict):
                continue
            body = val.get("traffic") if isinstance(val.get("traffic"), dict) else val
            u = int(body.get("uplink") or body.get("upload") or 0)
            d = int(body.get("downlink") or body.get("download") or 0)
            before_up, before_dn = up, dn
            up += u
            dn += d
            _add(str(tag), u, d)
            # 保持 up/dn 与 per 一致（_add 会跳过 api，所以这里单独回退 api 的量）
            if str(tag) == "api":
                up, dn = before_up, before_dn

    for key, val in (stats or {}).items():
        if key == "inbound":
            continue
        parts = str(key).split(">>>")
        if len(parts) != 4 or parts[0] != "inbound":
            continue
        tag, kind = parts[1], parts[3]
        try:
            num = int(val)
        except (TypeError, ValueError):
            continue
        if kind in ("uplink", "upload"):
            if tag != "api":
                up += num
            _add(tag, num, 0)
        elif kind in ("downlink", "download"):
            if tag != "api":
                dn += num
            _add(tag, 0, num)

    return {"upload_total": up, "download_total": dn,
            "by_inbound": sorted(per.values(), key=lambda x: -(x["upload"] + x["download"]))[:50]}


def _hy2_totals(endpoint: str, secret_file: str | None) -> dict:
    """hysteria2：`GET /traffic`（tx/rx）与 `/online`（客户端实例数）。

    tx = 服务端发出（对客户端是下行），rx = 服务端收到（上行）—— 这里按服务端视角命名，
    字段名仍用 upload/download 以便和别的内核并排显示，`scope` 里会标明口径。
    """
    secret = _read_text(secret_file) if secret_file else ""
    headers = {"Authorization": secret} if secret else {}
    traf = _http_json(endpoint.rstrip("/") + "/traffic", headers=headers, timeout=2.5)
    users = traf.get("user") if isinstance(traf.get("user"), dict) else {}
    tx = sum(int(v.get("tx") or 0) for v in users.values() if isinstance(v, dict))
    rx = sum(int(v.get("rx") or 0) for v in users.values() if isinstance(v, dict))
    online = 0
    try:
        on = _http_json(endpoint.rstrip("/") + "/online", headers=headers, timeout=2.0)
        online = sum(int(v or 0) for v in (on or {}).values() if isinstance(v, (int, float)))
    except Exception:  # noqa: BLE001 - /online 拿不到不影响流量
        pass
    return {"upload_total": rx, "download_total": tx,
            "active_connections": online, "by_user": users}


def _singbox_totals(endpoint: str) -> dict:
    """sing-box：累计算 `/connections`，瞬时速率算 `/traffic`。

    实测（RN 1.14.9）：`/traffic` 是**流式瞬时速率** `{"up":0,"down":0}`（每秒一行，
    **没有** upTotal/downTotal），累计只在 `/connections` 的 `uploadTotal/downloadTotal`。
    以前按 upTotal 解析会永远拿到 0 —— 这就是"开了也显示 0"的坑。
    """
    out: dict = {"upload_total": 0, "download_total": 0}
    try:
        doc = _http_json(endpoint.rstrip("/") + "/connections", timeout=2.5)
        out["upload_total"] = int(doc.get("uploadTotal") or 0)
        out["download_total"] = int(doc.get("downloadTotal") or 0)
        if doc.get("memory") is not None:
            out["memory_bytes"] = int(doc.get("memory") or 0)
        conns = doc.get("connections")
        if isinstance(conns, list):
            out["active_connections"] = len(conns)
    except Exception:  # noqa: BLE001 - 拿不到累计就退回瞬时，不抛
        pass
    try:
        rate = _http_json(endpoint.rstrip("/") + "/traffic", timeout=3.0, first_line=True)
        out["rate_up"] = int(rate.get("up") or 0)
        out["rate_down"] = int(rate.get("down") or 0)
    except Exception:  # noqa: BLE001 - 流式端点在空闲时可能不给行，不算失败
        pass
    return out


def stats_snapshot(project: str, hint: str, status: dict | None = None) -> dict:
    """通用：问内核 → 按它报的 format 读 → 如实标注粒度。任何一步失败都不抛。

    `status` 是为了**可测**留的注入口：传了就直接用（测试不必去改全局的
    `kernelcli.call`；那种打桩在整包一起跑时会被别的测试模块覆盖，属于测试互相污染）。
    生产调用不传，自己问内核。
    """
    scope_text = {"per-inbound": "按入口可归因（能看到每个节点的量）",
                  "aggregate": "整机聚合（看不到单节点，内核限制）"}
    st = status if status is not None else _stats_status(project)
    if st is None:
        return {"kernel": project, "supported": False, "reason": hint}
    if not st.get("enabled"):
        why = str(st.get("reason") or "").strip()
        detail = str(st.get("detail") or "").strip()
        # 内核自己给了 reason 就用它；只是"没有这个命令"时，用面向用户的 hint + 原文细节，
        # 免得面板上出现 "HY2 由 SSH 手工管理，PCC 仅只读" 这种与用量无关的适配层措辞。
        if st.get("no_command"):
            out_reason, out_detail = hint, detail
        else:
            out_reason, out_detail = (why or hint), ""
        row = {"kernel": project, "supported": False,
               "reason": out_reason, "detail": out_detail}
        if not st.get("no_command"):
            # 内核有这个命令、只是没开 → 面板上直接给一个"开启"按钮（不用进终端）
            row["can_enable"] = True
            row["enable_action"] = "core.stats.enable"
        return row
    endpoint = str(st.get("endpoint") or "").strip()
    # 回环白名单前移到这里（不依赖底层读函数），防止内核报一个公网地址把面板变成探测器
    parsed = urllib.parse.urlparse(endpoint or "")
    if parsed.scheme not in ("http", "https") or parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
        return {"kernel": project, "supported": False,
                "reason": f"内核报的 stats 端点不是回环地址（{endpoint or '空'}），拒绝读取"}
    granularity = str(st.get("granularity") or "aggregate")
    fmt = str(st.get("format") or "")
    out: dict = {"kernel": project, "supported": True, "granularity": granularity,
                 "scope": scope_text.get(granularity, granularity),
                 "format": fmt, "source": endpoint or None,
                 "disable_action": "core.stats.disable"}
    try:
        if fmt == "xray-debug-vars":
            out.update(_xray_totals(endpoint))
        elif fmt == "hy2-traffic":
            out.update(_hy2_totals(endpoint, st.get("secret_file")))
        elif fmt == "clash-api":
            out.update(_singbox_totals(endpoint))
        else:
            return {"kernel": project, "supported": False,
                    "reason": f"内核报的 format={fmt!r} 我还不认识（不猜字段）"}
    except Exception as e:  # noqa: BLE001 - 端点抖/超时都不许把面板打挂
        return {"kernel": project, "supported": False,
                "reason": f"内核说开了（{endpoint}），但读数失败（{type(e).__name__}: {e}）；"
                          "可能是 stats 端口没在听或内核刚重启"}
    out["note"] = ("累计值是内核自启动以来的总量，重启会归零"
                   if fmt != "hy2-traffic" else "tx/rx 是服务端视角；重启会归零")
    return out


def snapshot() -> dict:
    """四个内核的用量总览。

    口径（2026-12-12 起）：
      * **内核自己说自己能不能读** —— 通过 `kctl server stats status --json` 问它
        （`enabled/endpoint/granularity/format/secret_file/reason`）。PCC 不猜、不硬编码
        "未接入"，也不替内核做主。
      * 读得到就给数；读不到就 `supported:false` + **内核给的原因**（没有原因才用兜底话）。
      * `granularity` 必须原样透传并在 `scope` 里给人话（"整机聚合" / "按入口可归因"），
        免得用户把整机数字当成某个节点的数字。
    """
    return {
        "kernels": [
            mihomo_snapshot(include_connections=True),
            stats_snapshot("xray", _XRAY_HINT),
            stats_snapshot("hysteria2", _HY2_HINT),
            stats_snapshot("sing-box", _SINGBOX_HINT),
        ],
        "note": "读不到就返回 supported:false + 原因，不返回 0 冒充；"
                "granularity 由内核自报，整机数字不会被包装成单节点数字",
    }
