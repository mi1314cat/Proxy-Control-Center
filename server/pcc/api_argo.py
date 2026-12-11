"""Argo 工作区接口 —— `/api/argo/*`（只读为主；写操作仍走 `/api/actions`）。

为什么不是又一个 `/api/tunnel/*`：`/api/tunnel/status` 回答的是**一条**隧道的全景
（域名/同步/last_error），而工作区要的是**一次把整页要的东西取齐**：

    install（装没装 · 版本 · cloudflared · 单元与单元状态 · 自愈 timer）
    tunnels[]（`kctl tunnels list --json` 原样）
    links[]（`kctl links list --json` 原样）
    journal[]（`kctl journal --limit 20 --json` 原样）
    capabilities（`kctl capabilities --json` 的 commands 段）

三条铁律（与 argo `docs/PCC-INTEGRATION.md` 同口径）：

1. **只转述，不推导**：所有读数都来自 `kctl.sh <cmd> --json` 的 `data`；PCC 不读
   `/var/lib/argo`、不猜域名、不替 argo 算 state。唯一的例外是单元状态
   （`unit_state`）——它本来就是 systemd 的事实，由 `readers.systemd_state` 读，
   响应里用 `unit_state_source` 明写来源。
2. **不 500、不撒谎**：kctl 缺失 / 跑不起来 / 没声明某能力 → 对应那一块
   `available:false` + 一句人话 `reason`；该块的数据返回**空值**，绝不拿旧值冒充
   （缓存只在 `CACHE_TTL` 秒内复用，且每次返回都带 `cached` 标记）。
3. **缓存 ≤ 5s**：页面刷新要能立刻看到真状态，所以这里只做 3 秒的去抖缓存，
   挡的是"一次刷新打出五六发 kctl"这种自伤，不是"让读数字变旧"。
"""
from __future__ import annotations

import os
import time

from . import readers
from .context import Ctx
from .web import Request

#: 去抖缓存（秒）。契约要求"不许缓存 > 5s"，这里取 3s。
CACHE_TTL = 3.0

#: journal 默认条数（契约：最近 20 条）。
JOURNAL_LIMIT = 20

#: 自愈定时器单元（argo install.sh 落的那个；读不到就如实说读不到）。
HEALTH_TIMER_UNIT = "argo-health.timer"

#: 隧道名上限（argo `limits.tunnel_name_max`）。
NAME_MAX = 32

#: `_cache`：单进程、单机（PCC 只管理本机 argo），所以不需要按 host 分桶。
_cache: dict = {"ts": 0.0, "doc": None}


# --------------------------------------------------------------------------- 小工具
def _doc(args: list[str], timeout: float) -> dict:
    """跑一次 kctl 并返回信封（不抛错；失败也带 message/code 回来）。"""
    return readers.argo_json(args, timeout=timeout)


def _reason(doc: dict, fallback: str) -> str:
    """把一次失败的 kctl 调用翻成一句人话。**不编造**成"未知错误"。"""
    msg = str(doc.get("message") or "").strip()
    code = str(doc.get("code") or "").strip()
    rc = doc.get("_rc")
    if doc.get("ok"):
        return ""
    if not os.path.isfile(readers.argo_kctl_path()):
        return (f"这台机器没有 Argo（{readers.argo_kctl_path()} 不存在）；"
                f"先跑 argo 的 install.sh 再回来看")
    if code == "TIMEOUT":
        return f"argo 的 kctl 超时（{msg or '没有响应'}）"
    if msg and code and code not in ("OK",):
        return f"argo 返回 {code}：{msg}"
    if msg:
        return msg
    if rc is not None:
        return f"argo 的 kctl 失败（退出码 {rc}）"
    return fallback


def _empty_block(reason: str, **extra) -> dict:
    out = {"available": False, "reason": reason}
    out.update(extra)
    return out


def _tunnel_name_ok(name: str) -> bool:
    """只做形状检查（拒绝空串/超长/空白）；**合法性最终由 argo 判**。"""
    return bool(name) and len(name) <= NAME_MAX and not any(c.isspace() for c in name)


# --------------------------------------------------------------------------- 三个块
def _collect_install(ver: dict, kctl_path: str) -> dict:
    """① 安装与版本。`installed` 的唯一判据 = kctl.sh 在（与 probe_argo 同源）。"""
    installed = os.path.isfile(kctl_path)
    unit = readers.ARGO_DEFAULT_UNIT
    block: dict = {
        "available": False, "installed": installed, "kctl": kctl_path,
        "version": None, "schema": None, "supervisor": None,
        "cloudflared": {"installed": False, "version": None, "path": None},
        "unit": unit, "unit_state": None, "unit_state_source": "systemd",
        "unit_installed": None,
        "health_timer": {"unit": HEALTH_TIMER_UNIT, "state": None,
                         "enabled": None, "readable": False},
        "reason": "",
    }
    if not installed:
        block["reason"] = (f"这台机器没有 Argo（{kctl_path} 不存在）："
                           f"先安装，装完这一块会显示 cloudflared 与单元状态")
        return block
    if not ver.get("ok"):
        block["reason"] = _reason(ver, "argo version 读取失败")
        return block
    vdata = ver.get("data") if isinstance(ver.get("data"), dict) else {}
    unit_name = str(vdata.get("unit") or "").strip()
    if unit_name:
        unit = unit_name
    cf = vdata.get("cloudflared") if isinstance(vdata.get("cloudflared"), dict) else {}
    block.update({
        "available": True,
        "version": vdata.get("version") or None,
        "schema": vdata.get("schema"),
        "supervisor": vdata.get("supervisor") or None,
        "unit": unit,
        "cloudflared": {
            "installed": bool(cf.get("installed")),
            "version": cf.get("version") or None,
            "path": cf.get("path") or None,
        },
        "reason": "",
    })
    # 单元状态：systemd 的**原始**事实（argo 自己的 status 里也有 unit_state，但那是
    # 隧道作用域；这里要的是"这台机器上这个单元现在怎么样"）。
    #
    # 必须用 `systemd_state_raw`：`systemd_state` 会把 activating 折成 active，
    # 而 `Restart=always` 的单元在崩溃重启循环里报的正是 `activating (auto-restart)`
    # —— 折叠后页面写"运行中"，实际在反复失败（2026-12-12 实测：reconnects 持续上涨）。
    try:
        block["unit_state"] = readers.systemd_state_raw(unit) or None
        block["unit_substate"] = readers.systemd_substate(unit) or None
    except Exception:  # noqa: BLE001 —— 判不了就留 None，不编一个状态
        block["unit_state"] = None
        block["unit_substate"] = None
    # 给 UI 一句人话：单元在重启循环里时，别让用户以为"运行中"
    if block.get("unit_state") == "activating":
        block["unit_state_note"] = ("单元正在启动/自动重启（Restart=always 的失败重试也会显示成这个），"
                                    "配合「重连次数持续上涨」判断是不是在崩溃循环")
    elif block.get("unit_state") == "failed":
        block["unit_state_note"] = "单元已失败（failed）：需要看日志定位，点「日志」"
    elif block.get("unit_state") == "active" and block.get("unit_substate") == "auto-restart":
        block["unit_state_note"] = "单元在自动重启循环里"
    else:
        block["unit_state_note"] = ""
    try:
        tstate = readers.systemd_state_raw(HEALTH_TIMER_UNIT) or None
        block["health_timer"] = {
            "unit": HEALTH_TIMER_UNIT, "state": tstate,
            "enabled": readers.systemd_enabled(HEALTH_TIMER_UNIT),
            "readable": bool(tstate),
        }
    except Exception:  # noqa: BLE001
        pass
    return block


def _origin_check(tunnels: list) -> dict:
    """Argo 的回源端口 vs 本机 landing（伪装页）实际监听的端口。

    为什么要有这一块（2026-12-12 真机事故）：landing 的回源口就是 Argo 的 ORIGIN_PORT
    （默认 127.0.0.1:18080）。两者一旦错位，公网域名会**一直 502**，而 argo 的
    `tunnels`/`status` 全部显示正常 —— 用户只能看到"域名打不开"。这一块把错位**说出来**。
    """
    from . import landing as landing_mod
    origin_port = None
    for t in tunnels or []:
        origin = t.get("origin") or {}
        if origin.get("port"):
            origin_port = int(origin["port"])
            break
    out: dict = {"origin_port": origin_port, "listening": False,
                 "landing_running": False, "landing_port": None,
                 "mismatch": False, "note": ""}
    if origin_port is None:
        out["note"] = "隧道没有报回源端口"
        return out
    try:
        st = landing_mod.status(None)
        out["landing_running"] = bool(st.get("running"))
        out["landing_port"] = st.get("port")
    except Exception:  # noqa: BLE001 - 读不到 landing 就只报"不知道"
        pass
    try:
        import socket
        with socket.socket() as sk:
            sk.settimeout(0.4)
            out["listening"] = sk.connect_ex(("127.0.0.1", origin_port)) == 0
    except OSError:
        out["listening"] = False
    if not out["listening"]:
        if out["landing_running"] and out["landing_port"] not in (None, origin_port):
            out["mismatch"] = True
            out["note"] = (f"伪装页在 {out['landing_port']} 上跑，而 Argo 回源指向 "
                           f"{origin_port} —— 所以公网域名会 502。把伪装页换到 {origin_port}，"
                           f"或把 Argo 的 origin 指到 {out['landing_port']}")
        else:
            out["note"] = (f"Argo 回源端口 {origin_port} 上没有服务在听 → 公网域名会 502；"
                           f"先在「设置 → 伪装页」把它启动起来")
    elif out["mismatch"]:
        out["note"] = "回源端口与伪装页端口不一致"
    return out


def _collect_tunnels(doc: dict) -> tuple[list, dict]:
    """② 隧道列表：`kctl tunnels list --json` 的 `data.tunnels` **原样**返回。"""
    if not doc.get("ok"):
        return [], _empty_block(_reason(doc, "argo tunnels list 读取失败"),
                                count=0, model=None, default_name=None)
    data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
    items = data.get("tunnels") if isinstance(data.get("tunnels"), list) else []
    return items, {
        "available": True, "reason": "", "count": len(items),
        "model": data.get("model"), "default_name": data.get("default_name"),
        "source": "kctl tunnels list --json",
    }


def _collect_links(doc: dict) -> tuple[list, dict]:
    """③ 挂载关系：`kctl links list --json` 的 `data.links` 原样返回。"""
    if not doc.get("ok"):
        return [], _empty_block(_reason(doc, "argo links list 读取失败"),
                                count=0, path=None)
    data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
    items = data.get("links") if isinstance(data.get("links"), list) else []
    return items, {
        "available": True, "reason": "", "count": len(items),
        "path": data.get("path"), "source": "kctl links list --json",
    }


def _collect_journal(doc: dict, limit: int) -> tuple[list, dict]:
    """④ 最近事件：`kctl journal --limit N --json` 的 `data.events` 原样返回。"""
    if not doc.get("ok"):
        return [], _empty_block(_reason(doc, "argo journal 读取失败"),
                                count=0, total=None, tunnel=None)
    data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
    events = data.get("events") if isinstance(data.get("events"), list) else []
    return events[-limit:], {
        "available": True, "reason": "", "count": len(events[-limit:]),
        "total": data.get("total"), "keep": data.get("keep"),
        "tunnel": data.get("tunnel"), "limit": limit,
        "source": f"kctl journal --limit {limit} --json",
    }


def _collect_capabilities(doc: dict) -> dict:
    """⑤ 能力表：原样转述。读不到就 `available:false` + reason（前端据此禁用按钮）。"""
    if not doc.get("ok"):
        return _empty_block(_reason(doc, "argo capabilities 读取失败"),
                            commands={}, supervisor=None, notes=[])
    data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
    return {
        "available": True, "reason": "",
        "commands": data.get("commands") if isinstance(data.get("commands"), dict) else {},
        "supervisor": data.get("supervisor") or None,
        "unit_installed": data.get("unit_installed"),
        "limits": data.get("limits") if isinstance(data.get("limits"), dict) else {},
        "notes": data.get("notes") if isinstance(data.get("notes"), list) else [],
        "source": "kctl capabilities --json",
    }


# --------------------------------------------------------------------------- overview
def overview(*, force: bool = False) -> dict:
    """整页数据（一次取齐；每块自带 `available`/`reason`）。

    单块失败**不影响**其它块：kctl 只在某条子命令上坏掉时（例如老版本没有
    `tunnels` 子命令），安装块与能力表仍然如实返回。
    """
    now = time.monotonic()
    if (not force) and _cache["doc"] is not None and (now - _cache["ts"]) < CACHE_TTL:
        cached = dict(_cache["doc"])
        cached["cached"] = True
        cached["cache_age"] = round(now - _cache["ts"], 3)
        return cached

    kctl_path = readers.argo_kctl_path()
    installed = os.path.isfile(kctl_path)
    ver = _doc(["version"], 8) if installed else {"ok": False, "code": "NOT_INSTALLED",
                                                 "message": f"{kctl_path} 不存在", "_rc": 127}
    tunnels_doc = _doc(["tunnels", "list"], 15) if installed else {"ok": False, "code": "NOT_INSTALLED",
                                                                  "message": f"{kctl_path} 不存在"}
    links_doc = _doc(["links", "list"], 15) if installed else {"ok": False, "code": "NOT_INSTALLED",
                                                              "message": f"{kctl_path} 不存在"}
    journal_doc = _doc(["journal", "--limit", str(JOURNAL_LIMIT)], 15) if installed else {
        "ok": False, "code": "NOT_INSTALLED", "message": f"{kctl_path} 不存在"}
    caps_doc = _doc(["capabilities"], 15) if installed else {"ok": False, "code": "NOT_INSTALLED",
                                                             "message": f"{kctl_path} 不存在"}

    install = _collect_install(ver, kctl_path)
    tunnels, tunnels_meta = _collect_tunnels(tunnels_doc)
    links, links_meta = _collect_links(links_doc)
    journal, journal_meta = _collect_journal(journal_doc, JOURNAL_LIMIT)
    capabilities = _collect_capabilities(caps_doc)

    doc = {
        "ok": True,
        "project": "argo",
        "kctl": kctl_path,
        "installed": installed,
        "install": install,
        "tunnels": tunnels,
        "tunnels_meta": tunnels_meta,
        "origin_check": _origin_check(tunnels),
        "links": links,
        "links_meta": links_meta,
        "journal": journal,
        "journal_meta": journal_meta,
        "capabilities": capabilities,
        "ts": time.time(),
        "cached": False,
        "cache_ttl": CACHE_TTL,
        # 「写操作走哪里」：页面上的按钮全部调 /api/actions（manifest 动作），
        # 这里只是把入口写清楚，不是让用户去控制台点菜单。
        "dispatch": {
            "manifest": "manifests/projects/argo.json",
            "endpoint": "POST /api/actions",
            "note": "页面上的按钮都在网页里执行；panel.open（原生面板）只是高级里的逃生门",
        },
    }
    _cache["ts"] = time.monotonic()
    _cache["doc"] = doc
    return doc


def reset_cache() -> None:
    """清掉去抖缓存（测试与"刚执行完动作"后的强制刷新用）。"""
    _cache["ts"] = 0.0
    _cache["doc"] = None


# --------------------------------------------------------------------------- routes
def routes(name: str) -> dict:
    """`kctl route list --name <t>`：原样透传 `routes[]`。"""
    tunnel_name = str(name or "").strip() or "default"
    if not _tunnel_name_ok(tunnel_name):
        return {
            "available": False, "tunnel": tunnel_name, "count": 0, "routes": [],
            "reason": f"隧道名不合法（1-{NAME_MAX} 个非空白字符）",
            "source": "kctl route list",
        }
    doc = _doc(["route", "list", "--name", tunnel_name], 15)
    if not doc.get("ok"):
        return {
            "available": False, "tunnel": tunnel_name, "count": 0, "routes": [],
            "reason": _reason(doc, "argo route list 读取失败"),
            "source": "kctl route list",
        }
    data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
    rows = data.get("routes") if isinstance(data.get("routes"), list) else []
    return {
        "available": True, "reason": "", "tunnel": str(data.get("tunnel") or tunnel_name),
        "count": int(data.get("count") or len(rows)), "routes": rows,
        "config": data.get("config"), "ingress_managed": data.get("ingress_managed"),
        "source": f"kctl route list --name {tunnel_name}",
    }


# --------------------------------------------------------------------------- health
def health(name: str = "") -> dict:
    """`kctl health [--name <t> | --all]`：原样透传每条隧道的探测结果。"""
    tunnel_name = str(name or "").strip()
    if tunnel_name and not _tunnel_name_ok(tunnel_name):
        return {"available": False, "count": 0, "tunnels": [],
                "reason": f"隧道名不合法（1-{NAME_MAX} 个非空白字符）"}
    args = ["health", "--name", tunnel_name] if tunnel_name else ["health", "--all"]
    doc = _doc(args, 90)
    if not doc.get("ok"):
        return {"available": False, "count": 0, "tunnels": [],
                "reason": _reason(doc, "argo health 读取失败"),
                "source": " ".join(["kctl", *args])}
    data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
    rows = data.get("tunnels") if isinstance(data.get("tunnels"), list) else []
    return {
        "available": True, "reason": "", "all": data.get("all"),
        "count": int(data.get("count") or len(rows)), "tunnels": rows,
        "source": " ".join(["kctl", *args]),
    }


# --------------------------------------------------------------------------- 路由注册
def register(router, ctx: Ctx) -> None:

    @router.get("/api/argo/overview")
    def argo_overview(req: Request):
        """Argo 工作区整页数据（只读）。未安装/单块失败都**不 500**。"""
        return overview(force=req.q_bool("fresh", False))

    @router.get("/api/argo/routes")
    def argo_routes(req: Request):
        """某条隧道的 ingress 路由（`--name` 缺省 = default）。"""
        return routes(str(req.q("name") or "default"))

    @router.get("/api/argo/health")
    def argo_health(req: Request):
        """自愈检查（`health --all`，或 `?name=<t>` 只查一条）。"""
        return health(str(req.q("name") or ""))
