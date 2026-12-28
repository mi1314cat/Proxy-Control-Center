"""MCP 只读工具的实现（阶段 1）。

原则（来自 `handoff/design-2026-12-09/mcp-security.md`）：
- **零业务复制**：只查询既有表 / 调既有只读函数，不写第二套业务逻辑；
- **字段白名单**：绝不回传路径、env、证书私钥、原始配置正文；
- **有上限**：limit ≤ 200，日志行数 ≤ 200；
- **不做通用派发**：没有"随便调一个路由"的工具。

写工具（node.create / core.service / node.delete…）在后续阶段注册，
必须带 confirm 与 fail-closed 审计。
"""

from __future__ import annotations

import json
import time

from . import readers, util

MAX_LIMIT = 200

#: 建节点计划缓存：plan_id -> {ts, params, confirm, token_id}
#: 为什么要有它：写工具必须"先看计划再执行"，plan_id 就是那张凭据；
#: 300 秒过期 + 绑定 token，避免拿着旧计划建出一个和预期不一样的节点（TOCTOU）。
PLANS: dict[str, dict] = {}
PLAN_TTL = 300.0

#: 节点对外只回这些字段（不要 extra / 原始配置引用）
NODE_FIELDS = ("id", "node_key", "name", "project_id", "role", "protocol",
               "transport", "security", "address", "port", "status")

#: 内核状态只回"人要看"的判定，不回安装目录/配置路径。
#: `domain` 只有隧道项目（argo）会填：它和四内核共用同一行模型，所以同构地出现在这里，
#: 不需要为"看一眼隧道域名"再调一次别的工具。
CORE_FIELDS = ("project_id", "role", "category", "category_label", "installed",
               "version", "service_status",
               "enabled", "config_valid", "node_count", "state_health",
               "health_reason", "status_note", "domain", "last_error")


def _limit(args, default=100) -> int:
    try:
        n = int(args.get("limit") or default)
    except Exception:  # noqa: BLE001
        n = default
    return max(1, min(n, MAX_LIMIT))


def _row(r, fields) -> dict:
    d = dict(r)
    return {k: d.get(k) for k in fields if k in d}


# ------------------------------------------------------------------ tools
def host_status(ctx, args, token_row) -> dict:
    info = readers.system_info()
    hosts = [dict(r) for r in ctx.db.q("SELECT id,name,role,bind,port,online "
                                      "FROM hosts ORDER BY name")]
    return {"system": info, "hosts": hosts[:MAX_LIMIT],
            "hosts_total": len(hosts)}


def core_status(ctx, args, token_row) -> dict:
    """内核状态。

    `refresh=true` 会**先做一次本机清点再回**（默认 false，读缓存）。
    为什么要有 refresh：缓存行可能是几分钟前的（例如内核刚起来但 DB 还是 inactive），
    Agent 拿旧数据下判断就会"看到与事实不符"。返回里始终带 `scanned_at/stale_seconds`，
    让调用方自己决定要不要刷新。
    """
    if args.get("refresh"):
        try:
            from . import inventory
            # 只刷新本机：历史远程主机记录只读保留，不能拿它的数据刷新成本机快照。
            host = ctx.db.q1(
                "SELECT * FROM hosts WHERE kind='local' "
                "AND (transport IS NULL OR transport='' OR transport='local') LIMIT 1")
            if host is not None:
                inventory.scan_host(ctx, dict(host))
        except Exception as e:  # noqa: BLE001 —— 刷新失败也要回已有数据，但要说清楚
            return {"cores": [], "total": 0, "refresh_error":
                    f"{type(e).__name__}: {e}"}
    where, params = [], []
    for field in ("project_id", "role"):
        v = (args.get(field) or "").strip()
        if v:
            where.append(f"{field}=?")
            params.append(v)
    sql = "SELECT * FROM cores"
    if where:
        sql += " WHERE " + " AND ".join(where)
    rows = [dict(r) for r in ctx.db.q(sql + " ORDER BY project_id, role", params)]
    from . import categories  # noqa: PLC0415 —— 与 /api/cores 同一份分类真源
    reg = getattr(ctx, "reg", None)
    for r in rows:
        cat = categories.of_project(reg, r.get("project_id"))
        r["category"] = cat
        r["category_label"] = categories.label(cat)
    out = {"cores": [_row(r, CORE_FIELDS) for r in rows], "total": len(rows),
           # 组件数 ≠ 内核数：内核只算 category=kernel（隧道与服务单独计）
           "kernels": sum(1 for r in rows if r.get("category") == categories.CATEGORY_KERNEL)}
    stamps = [r.get("last_check") for r in rows if r.get("last_check")]
    if stamps:
        out["scanned_at"] = max(stamps)
        out["stale_seconds"] = round(util.now() - max(stamps), 1)
    return out


def node_list(ctx, args, token_row) -> dict:
    where, params = [], []
    for field in ("project_id", "role", "protocol"):
        v = (args.get(field) or "").strip()
        if v:
            where.append(f"n.{field}=?")
            params.append(v)
    if (args.get("host_id") or "").strip():
        where.append("n.host_id=?")
        params.append(args["host_id"].strip())
    like = (args.get("q") or "").strip()
    if like:
        where.append("(n.name LIKE ? OR n.node_key LIKE ?)")
        params.extend([f"%{like}%", f"%{like}%"])
    sql = "SELECT n.*, h.name AS host_name FROM nodes n LEFT JOIN hosts h ON h.id=n.host_id"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY n.project_id, n.role, n.name LIMIT ?"
    params.append(_limit(args))
    rows = [dict(r) for r in ctx.db.q(sql, params)]
    out = []
    stamps = []
    for r in rows:
        d = _row(r, NODE_FIELDS)
        d["host_name"] = r.get("host_name")
        d["updated_at"] = r.get("updated_at")
        if r.get("updated_at"):
            stamps.append(r["updated_at"])
        out.append(d)
    res = {"nodes": out, "count": len(out)}
    if stamps:
        res["stale_seconds"] = round(util.now() - max(stamps), 1)
    return res


def node_get(ctx, args, token_row) -> dict:
    node_id = (args.get("node_id") or "").strip()
    if not node_id:
        raise util.bad_request("缺少 node_id")
    r = ctx.db.q1("SELECT n.*, h.name AS host_name FROM nodes n "
                  "LEFT JOIN hosts h ON h.id=n.host_id WHERE n.id=?", (node_id,))
    if r is None:
        raise util.ApiError(404, "not_found", "节点不存在")
    d = _row(r, NODE_FIELDS)
    d["host_name"] = dict(r).get("host_name")
    return d


def node_plan(ctx, args, token_row) -> dict:
    """只算不做的建节点计划，并签发一张 300 秒有效、绑定 token 的 plan_id。"""
    import secrets
    from . import node_run
    body = dict(args or {})
    params = node_run.make_params(body)
    plan = node_run.plan(params)
    items = []
    for it in (plan.get("kernels") or []):
        items.append({k: it.get(k) for k in
                      ("kernel", "node_name", "port_start", "port_end",
                       "protocol", "ok", "reason") if k in it})

    def _fingerprint() -> str:
        got = [it for it in items if it.get("node_name")]
        if not got:
            return ""
        return ",".join(f"{i['kernel']}:{i['node_name']}:{i.get('port_start')}"
                        for i in got)

    plan_id = "plan_" + secrets.token_hex(8)
    confirm = _fingerprint()
    PLANS[plan_id] = {"ts": time.time(), "params": params, "confirm": confirm,
                      "token_id": (token_row or {}).get("id")}
    return {"params": params, "base_port": plan.get("base_port"), "items": items,
            "plan_id": plan_id, "confirm": confirm, "expires_in": PLAN_TTL}


def node_create(ctx, args, token_row) -> dict:
    """按已签发的计划**真正建节点**（写操作，必须回显 confirm）。"""
    from . import node_run, role as role_mod
    if not role_mod.is_server():
        raise util.ApiError(403, "role_mismatch", "建节点只在 Server 实例上执行")
    plan_id = (args.get("plan_id") or "").strip()
    confirm = (args.get("confirm") or "").strip()
    entry = PLANS.get(plan_id)
    if not entry:
        raise util.bad_request("plan_id 不存在：请先调 pcc.node.plan")
    if (token_row or {}).get("id") != entry.get("token_id"):
        raise util.ApiError(403, "forbidden", "plan_id 不属于当前 token")
    if time.time() - float(entry.get("ts") or 0) > PLAN_TTL:
        PLANS.pop(plan_id, None)
        raise util.bad_request("plan_id 已过期：请重新调 pcc.node.plan")
    if not confirm or confirm != entry.get("confirm"):
        raise util.bad_request(
            "confirm 不匹配：请回显计划里的 confirm（形如 kernel:name:port,…）")
    params = dict(entry["params"])
    # 高危参数（指定端口）不在 rw 档：只有 admin 才能用 fixed_port
    if params.get("port_mode") == "fixed":
        from . import mcp as mcpmod
        if not mcpmod.has(token_row, mcpmod.SCOPE_ADMIN):
            raise util.ApiError(403, "forbidden", "指定固定端口需要 admin scope")
    task_id, plan_doc = node_run.start(ctx, params, f"mcp:{(token_row or {}).get('name')}")
    PLANS.pop(plan_id, None)          # 一次性凭据
    return {"task_id": task_id, "state": plan_doc.get("state"),
            "kernels": [k.get("kernel") for k in (plan_doc.get("kernels") or [])],
            "hint": "用 pcc.task.get 跟进任务；完成后用 pcc.core.status?refresh=true 复核"}


def node_schema_get(ctx, args, token_row) -> dict:
    """内核自报的建节点字段表（只读；内核没实现就如实 supported=false）。

    字段/枚举/默认值/联动条件全部来自内核的 `server node schema`；PCC 不编字段、
    不维护第二份默认值 —— 所以这里**原样透传**，不做任何"补全"。
    """
    from . import node_schema
    project = (args.get("project") or "").strip()
    proto = (args.get("proto") or "").strip()
    if not project or not proto:
        raise util.bad_request("需要 project 与 proto")
    refresh = bool(args.get("refresh"))
    return node_schema.get(project, proto, refresh=refresh)


def node_create_params(ctx, args, token_row) -> dict:
    """按内核对字段表**带参数**建一个节点（rw；必须回显 create:<project>:<proto>）。"""
    from . import kernelcli, node_schema, role as role_mod
    if not role_mod.is_server():
        raise util.ApiError(403, "role_mismatch", "建节点只在 Server 实例上执行")
    project = (args.get("project") or "").strip()
    proto = (args.get("proto") or "").strip()
    if not project or not proto:
        raise util.bad_request("需要 project 与 proto")
    params = args.get("params")
    if params is None:
        params = {}
    if isinstance(params, str):
        # Agent 直接给 JSON 文本也认；解析失败就是用户填错了，不当成空参数
        try:
            params = json.loads(params)
        except ValueError:
            raise util.bad_request("params 不是合法 JSON 文本") from None
    if not isinstance(params, dict):
        raise util.bad_request("params 必须是 JSON 对象（{字段: 值}）")
    confirm = (args.get("confirm") or "").strip()
    want = f"create:{project}:{proto}"
    if confirm != want:
        raise util.bad_request(f"confirm 不匹配：必须原样回显 {want}")
    doc = node_schema.get(project, proto)
    actor = f"mcp:{(token_row or {}).get('name') or ''}"
    try:
        with node_schema.exclusive(project=project, proto=proto, actor=actor):
            return node_schema.create(project, proto, params, schema=doc)
    except node_schema.Unsupported as e:
        raise util.ApiError(409, "unsupported",
                            f"{project} 不能按字段表建节点：{e.reason}",
                            {"project": project, "proto": proto,
                             "code": e.code}) from None
    except node_schema.ParamsError as e:
        raise util.ApiError(400, "invalid_argument", str(e),
                            {"errors": e.errors}) from None
    except kernelcli.CliError as e:
        status = node_schema.KCTL_STATUS.get(e.code, 500)
        raise util.ApiError(status, (e.code or "internal").lower(),
                            f"内核拒绝建节点（{e.code}）：{e.message}") from None


# ---------------------------------------------------------------- 隧道（Argo）
#: 为什么这四个工具要单独存在：Argo 是**隧道管理**项目，不是代理内核 —— 它没有节点、
#: 没有协议，`pcc.core.service` 那套 systemctl 口径也不适用（应停走 kctl，才能同时
#: 处理 nohup 守护、域名回写与订阅同步）。四个工具全部**按 argo 自己的能力表派发**：
#: `capabilities` 说 supported=false 就如实拒绝（409），绝不"看起来成功"。
def _tunnel_public(doc: dict) -> dict:
    """MCP 只回"人要看"的读数：**不**回 kctl / cloudflared / 订阅文件的绝对路径。

    与 `mcp_tools` 顶部的铁律一致（字段白名单、不回路径）；HTTP 接口
    `/api/tunnel/status` 是给本机界面用的，那边保留路径；MCP 给外部 Agent，去掉。
    """
    out = dict(doc or {})
    out.pop("kctl", None)
    cf = out.get("cloudflared")
    if isinstance(cf, dict):
        out["cloudflared"] = {"installed": bool(cf.get("installed")),
                              "version": cf.get("version")}
    sync = out.get("sync")
    if isinstance(sync, dict):
        out["sync"] = {k: sync.get(k) for k in
                       ("synced", "changed", "domain", "target", "updated_at")
                       if k in sync}
    sub = out.get("subscription")
    if isinstance(sub, dict):
        out["subscription"] = {"target": sub.get("target")}
    return out


def tunnel_status(ctx, args, token_row) -> dict:
    """隧道全景（只读）：装没装 / 在不在跑 / 域名 / 模式 / 重连 / 订阅同步 / 最近事件。"""
    from . import tunnel
    raw = args.get("journal")
    try:
        journal = 5 if raw in (None, "") else int(raw)
    except (TypeError, ValueError):
        raise util.bad_request("journal 必须是整数（0 = 不取事件；上限 50）")
    journal = max(0, min(journal, 50))
    return _tunnel_public(tunnel.status(journal=journal))


def tunnel_sync(ctx, args, token_row) -> dict:
    """把当前域名回写进订阅链路（rw；必须回显 `sync:argo`）。"""
    from . import tunnel
    confirm = (args.get("confirm") or "").strip()
    if confirm != "sync:argo":
        raise util.bad_request("confirm 不匹配：必须原样回显 sync:argo")
    try:
        res = tunnel.run("sync")
    except tunnel.TunnelError as e:
        raise util.ApiError(e.status, e.code, str(e), e.detail) from None
    data = res.get("data") if isinstance(res.get("data"), dict) else {}
    return {"ok": True, "project": "argo", "op": "sync",
            "domain": data.get("domain"), "changed": data.get("changed"),
            "target": data.get("target"),
            "previous_domain": data.get("previous_domain"),
            "updated_at": data.get("updated_at"), "message": res.get("message")}


def tunnel_start(ctx, args, token_row) -> dict:
    """启动隧道（rw；必须回显 `start:argo:<mode>`；token 只经环境变量给 kctl）。"""
    from . import tunnel
    mode = (args.get("mode") or "quick").strip().lower()
    if mode not in ("quick", "named"):
        raise util.bad_request("mode 只能是 quick / named")
    confirm = (args.get("confirm") or "").strip()
    want = f"start:argo:{mode}"
    if confirm != want:
        raise util.bad_request(f"confirm 不匹配：必须原样回显 {want}")
    try:
        res = tunnel.run("start", mode=mode, port=args.get("port"),
                         proto=args.get("proto"), timeout=args.get("timeout"),
                         domain=args.get("domain"), token=args.get("token"),
                         creds=args.get("creds"))
    except tunnel.TunnelError as e:
        raise util.ApiError(e.status, e.code, str(e), e.detail) from None
    data = res.get("data") if isinstance(res.get("data"), dict) else {}
    out = {"ok": True, "project": "argo", "op": "start", "mode": mode,
           "running": data.get("running"), "supervisor": data.get("supervisor"),
           "domain": data.get("domain"), "port": data.get("port"),
           "domain_changed": data.get("domain_changed"),
           "synced": data.get("synced"), "message": res.get("message")}
    if not out["domain"]:
        # 契约里的退出码 6 = 隧道在跑、域名还没出：如实说明，别让调用方以为拿到了域名
        out["hint"] = ("隧道已拉起但暂时没有域名（quick 隧道常见）；"
                       "用 pcc.tunnel.status 看 last_error / journal，"
                       "argo 的 health 定时器会继续重试")
    return out


def tunnel_stop(ctx, args, token_row) -> dict:
    """停止隧道（rw；幂等：没在跑也算成功）。停止后公网域名立刻失效。"""
    from . import tunnel
    try:
        res = tunnel.run("stop")
    except tunnel.TunnelError as e:
        raise util.ApiError(e.status, e.code, str(e), e.detail) from None
    data = res.get("data") if isinstance(res.get("data"), dict) else {}
    return {"ok": True, "project": "argo", "op": "stop",
            "running": data.get("running"), "unit_state": data.get("unit_state"),
            "previous_pid": data.get("previous_pid"),
            "message": res.get("message"),
            "hint": "恢复用 pcc.tunnel.start（quick 隧道重建后域名会变，记得再 sync）"}


def core_service(ctx, args, token_row) -> dict:
    """启停/重启某个内核（默认内核级；HY2 支持节点级）。"""
    from . import role as role_mod, serviceops
    project = (args.get("project") or "").strip()
    op = (args.get("op") or "").strip().lower()
    if project not in ("xray", "mihomo", "sing-box", "hysteria2"):
        raise util.bad_request("project 只能是 xray/mihomo/sing-box/hysteria2")
    if op not in ("start", "stop", "restart"):
        raise util.bad_request("op 只能是 start/stop/restart")
    role = (args.get("role") or "").strip() or role_mod.current()
    node = (args.get("node") or "").strip()
    res = serviceops.run(project, role, op, node=node)
    return {"ok": bool(res.get("ok")), "project": project, "role": role,
            "op": op, "node": node or None, "unit": res.get("unit"),
            "state": res.get("state"), "enabled": res.get("enabled"),
            "route": res.get("route"), "reason": res.get("reason"),
            "command": res.get("command"),
            "journal_tail": (res.get("journal_tail") or [])[-5:]}


def task_get(ctx, args, token_row) -> dict:
    task_id = (args.get("task_id") or "").strip()
    if not task_id:
        raise util.bad_request("缺少 task_id")
    r = ctx.db.q1("SELECT id,action,title,state,error,result,created_at,ended_at "
                  "FROM tasks WHERE id=?", (task_id,))
    if r is None:
        raise util.ApiError(404, "not_found", "任务不存在")
    d = dict(r)
    if d.get("result") and len(str(d["result"])) > 2000:
        d["result"] = str(d["result"])[:2000] + "…"
    return d


def audit_query(ctx, args, token_row) -> dict:
    """默认只回**自己这个 token** 的审计；all=true 需要 admin scope。"""
    limit = _limit(args, 50)
    want_all = bool(args.get("all"))
    actor = f"mcp:{(token_row or {}).get('name') or ''}"
    if want_all:
        from . import mcp as mcpmod
        if not mcpmod.has(token_row, mcpmod.SCOPE_ADMIN):
            raise util.ApiError(403, "forbidden", "查看全量审计需要 admin scope")
        rows = ctx.db.q("SELECT ts,actor,action,target,result FROM audit "
                        "ORDER BY id DESC LIMIT ?", (limit,))
    else:
        rows = ctx.db.q("SELECT ts,actor,action,target,result FROM audit "
                        "WHERE actor=? ORDER BY id DESC LIMIT ?", (actor, limit))
    return {"audit": [dict(r) for r in rows], "count": len(rows)}


def logs_tail(ctx, args, token_row) -> dict:
    from . import oplog
    kernel = (args.get("kernel") or "").strip()
    if kernel not in ("xray", "mihomo", "sing-box", "hysteria2"):
        raise util.bad_request("kernel 只能是 xray/mihomo/sing-box/hysteria2")
    lines = _limit(args, 100)
    try:
        out = oplog.kernel_log_tail(ctx.db, kernel, lines=lines)
    except Exception as e:  # noqa: BLE001
        raise util.ApiError(500, "internal", f"读日志失败：{type(e).__name__}: {e}") from None
    return out if isinstance(out, dict) else {"log": str(out)[:8000]}


# ---------------------------------------------------------------- 伪装页（landing）
#
# 为什么给 MCP 工具：用户的真实用法是"别的 Agent 帮我建节点 / 接隧道"，
# 它需要能确认"那个 127.0.0.1:18080 的伪装页到底在不在跑、有哪些页面、
# 哪个域名绑了哪一页"——这三个问题都能只读回答，只有 start 是写。
# 注意：这组工具**不碰** fallback 的 dest（那是建节点参数，写死在节点里），
# 也不碰 Reality 的 dest（那是外部真域名）。
def landing_status(ctx, args, token_row) -> dict:
    """伪装页服务状态（只读；单例，只监听 127.0.0.1）。"""
    from . import landing
    return landing.status(ctx.db)


def landing_pages(ctx, args, token_row) -> dict:
    """伪装页清单（只读）：页面/大小/绑定域名/内置模板，不含绝对路径。"""
    from . import landing
    return landing.list_pages(ctx.db)


def landing_start(ctx, args, token_row) -> dict:
    """启动伪装页静态服务（rw；幂等；必须回显 ``landing:start:<port>``）。"""
    from . import landing
    raw = args.get("port")
    if raw in (None, ""):
        port = int(landing.status(ctx.db).get("port") or landing.DEFAULT_PORT)
    else:
        try:
            port = int(raw)
        except (TypeError, ValueError):
            raise util.bad_request("port 必须是整数") from None
    want = f"landing:start:{port}"
    confirm = (args.get("confirm") or "").strip()
    if confirm != want:
        raise util.bad_request(f"confirm 不匹配：必须原样回显 {want}")
    out = landing.start(ctx.db, port=int(args["port"]) if args.get("port") not in
                        (None, "") else None)
    out["confirm"] = want
    out["note"] = ("单例服务：所有域名/节点共用这一条 127.0.0.1 端口；"
                   "节点要在**创建时**带 fallback_dest 才会回落到它")
    return out


def landing_port(ctx, args, token_row) -> dict:
    """改伪装页首选端口（rw；先探测占用再写；必须回显 ``landing:port:<port>``）。"""
    from . import landing
    raw = args.get("port")
    if raw in (None, ""):
        raise util.bad_request("port 不能为空")
    try:
        port = int(raw)
    except (TypeError, ValueError):
        raise util.bad_request("port 必须是整数") from None
    want = f"landing:port:{port}"
    confirm = (args.get("confirm") or "").strip()
    if confirm != want:
        raise util.bad_request(f"confirm 不匹配：必须原样回显 {want}")
    out = landing.set_port(ctx.db, port)
    out["confirm"] = want
    return out


# ---------------------------------------------------------------- 流量 / 延迟
def traffic_snapshot(ctx, args, token_row) -> dict:
    """四个内核的用量总览：mihomo 有真实数据，其余如实说明读不到的原因。"""
    from . import traffic
    kernel = (args.get("kernel") or "").strip()
    if kernel and kernel != "mihomo":
        return {"kernel": kernel, "supported": False,
                "reason": "只有 mihomo 现在能零改动读到；其余内核需先改配置，见 "
                          "handoff/design-2026-12-09/traffic-online-latency.md"}
    if kernel == "mihomo":
        return traffic.mihomo_snapshot()
    return traffic.snapshot()


def latency_probe(ctx, args, token_row) -> dict:
    """对 mihomo 某个 proxy 做一次延迟探测（目标固定白名单，不接受任意 URL）。"""
    from . import traffic
    proxy = (args.get("proxy") or "DIRECT").strip()
    target = (args.get("target") or "gstatic").strip()
    return traffic.mihomo_delay(proxy, target)


def proxy_list(ctx, args, token_row) -> dict:
    from . import traffic
    return {"kernel": "mihomo", "proxies": traffic.proxies()}


def subscription_sync(ctx, args, token_row) -> dict:
    """同步**已存在**的客户端订阅源（不允许通过本工具新增 URL）。"""
    from . import client_sub, role as role_mod
    if role_mod.current() != "client":
        raise util.ApiError(403, "role_mismatch", "订阅同步只在客户端实例上执行")
    kernels = [k for k in (args.get("kernels") or list(client_sub.KERNELS))
               if k in client_sub.KERNELS]
    if not kernels:
        raise util.bad_request("kernels 里没有合法内核")
    source_id = (args.get("source_id") or "").strip() or None
    dry = bool(args.get("dry_run"))
    try:
        out = client_sub.sync(ctx.db, kernels, dry_run=dry, source_id=source_id)
    except client_sub.CertUntrusted as e:
        raise util.ApiError(409, "untrusted_cert", str(e),
                            {"fingerprint": e.fingerprint, "subject": e.subject}) from None
    except client_sub.NetworkError as e:
        raise util.ApiError(502, "network", str(e)) from None
    return {"ok": True, "dry_run": dry, "kernels": kernels,
            "source_id": source_id, "result": out}


def node_delete(ctx, args, token_row) -> dict:
    """删节点（高危）。目前只有 hysteria2 有非交互删除入口，其余如实拒绝。"""
    from . import hy2, role as role_mod
    if not role_mod.is_server():
        raise util.ApiError(403, "role_mismatch", "删节点只在 Server 实例上执行")
    project = (args.get("project") or "").strip()
    name = (args.get("name") or "").strip().lower()
    confirm = (args.get("confirm") or "").strip()
    if not project or not name:
        raise util.bad_request("需要 project 与 name")
    if confirm != f"{project}:{name}":
        raise util.bad_request(f"confirm 不匹配：必须原样回显 {project}:{name}")
    if project == "hysteria2":
        values, errors = hy2.validate_node_delete({"node": name, "confirm": "DELETE"})
        if errors:
            raise util.bad_request("；".join(errors))
        res = hy2.node_delete(values)
    else:
        # 其余内核：只有它自己在能力表里声明了 `server.node.remove` 才动手，
        # 否则**如实拒绝**——不做"删了但没删掉"的假动作。
        from . import kernelcli
        try:
            caps = kernelcli.capabilities(project)
        except Exception:  # noqa: BLE001
            caps = {}
        cmds = (caps.get("commands") or {}) if isinstance(caps, dict) else {}
        spec = cmds.get("server.node.remove") or (
            caps.get("server.node.remove") if isinstance(caps, dict) else None) or {}
        if not spec.get("supported"):
            raise util.ApiError(
                409, "unsupported",
                f"{project} 目前没有非交互删除入口（只能用「原生菜单」终端），"
                "PCC 不提供假删除")
        try:
            doc = kernelcli.call(project, "server", "node", "remove",
                                 "--name", name, timeout=90)
        except kernelcli.CliError as e:
            raise util.ApiError(409, "kernel_refused",
                                f"内核拒绝删除：{e.code} {e.message}") from None
        res = dict(doc.get("data") or {})
        res.setdefault("ok", bool(doc.get("ok")))
    return {"ok": bool(res.get("ok")), "project": project, "node": name,
            "removed": res.get("removed"), "already_gone": res.get("already_gone"),
            "backup": res.get("backup"), "unit": res.get("unit"),
            "message": res.get("message")}


def core_install(ctx, args, token_row) -> dict:
    """安装/更新内核本体（高危：需 armed + 回显）。"""
    from . import kernel_install as ki, role as role_mod
    kernels = [k for k in (args.get("kernels") or list(ki.KERNELS)) if k in ki.KERNELS]
    if not kernels:
        raise util.bad_request("kernels 里没有合法内核")
    role = (args.get("role") or "").strip() or role_mod.current()
    if role not in ("server", "client"):
        raise util.bad_request("role 只能是 server/client")
    confirm = (args.get("confirm") or "").strip()
    want = f"install:{role}:{','.join(kernels)}"
    if confirm != want:
        raise util.bad_request(f"confirm 不匹配：必须原样回显 {want}")
    task_id, snap = ki.start(ctx, kernels, role,
                             f"mcp:{(token_row or {}).get('name')}")
    return {"task_id": task_id, "state": snap.get("state"),
            "kernels": kernels, "role": role,
            "hint": "用 pcc.task.get 跟进"}


def config_validate(ctx, args, token_row) -> dict:
    """校验某个内核的配置（走内核自己的 `kctl server config validate`）。"""
    from . import kernelcli
    project = (args.get("project") or "").strip()
    if project not in ("xray", "mihomo", "sing-box", "hysteria2"):
        raise util.bad_request("project 只能是 xray/mihomo/sing-box/hysteria2")
    try:
        caps = kernelcli.capabilities(project) or {}
    except Exception:  # noqa: BLE001
        caps = {}
    cmds = caps.get("commands") or {}
    spec = cmds.get("server.config.validate") or {}
    if not spec.get("supported"):
        raise util.ApiError(
            409, "unsupported",
            f"{project} 没有声明 server.config.validate"
            + (f"（{spec.get('reason')}）" if spec.get("reason") else "（只能用原生菜单）"))
    call_args = ["server", "config", "validate"]
    name = (args.get("name") or "").strip()
    if name:
        call_args += ["--name", name]
    try:
        doc = kernelcli.call(project, *call_args, timeout=120)
    except kernelcli.CliError as e:
        return {"ok": False, "kernel": project, "code": e.code,
                "message": e.message, "valid": False,
                "detail": (str(getattr(e, "data", "") or ""))[:600]}
    data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
    # 各内核的 data 字段名不完全一致（xray/mihomo/sing-box 用 valid/cmd，
    # HY2 用 ok/output）。**valid 取"内核算出来的结论"**，没有 valid 字段就用 ok。
    valid = bool(data["valid"]) if "valid" in data else bool(doc.get("ok"))
    return {"ok": bool(doc.get("ok")), "kernel": project, "valid": valid,
            "config": data.get("config"),
            "cmd": data.get("cmd"),
            "output_tail": str(data.get("output_tail") or data.get("output")
                               or data.get("log_tail") or "")[-600:],
            "failures": data.get("failures")}


def node_export(ctx, args, token_row) -> dict:
    """导出节点清单（**不含任何密钥**；内核不声明就如实拒绝）。"""
    from . import kernelcli, mcp as mcpmod
    project = (args.get("project") or "").strip()
    if project not in ("xray", "mihomo", "sing-box", "hysteria2"):
        raise util.bad_request("project 只能是 xray/mihomo/sing-box/hysteria2")
    if not mcpmod.has(token_row, mcpmod.SCOPE_RW):
        # 导出含"有哪些节点、什么端口"，属运维信息；ro 不放开，避免只读 token 被
        # 用来做端口扫描清单。
        raise util.ApiError(403, "forbidden", "导出节点清单需要 rw scope")
    try:
        caps = kernelcli.capabilities(project) or {}
    except Exception:  # noqa: BLE001
        caps = {}
    spec = ((caps.get("commands") or {}).get("server.node.export") or {})
    if not spec.get("supported"):
        raise util.ApiError(
            409, "unsupported",
            f"{project} 没有声明 server.node.export"
            + (f"（{spec.get('reason')}）" if spec.get("reason") else "（只能用原生菜单）"))
    if project == "hysteria2":
        # HY2 的导出产物是**分享链接**（里面就是凭据）。PCC 的 MCP 承诺"不含密钥"，
        # 所以这里直接拒绝，而不是把链接塞进对话/日志。
        raise util.ApiError(
            409, "unsupported",
            "hysteria2 的导出是分享链接（含凭据），MCP 不下发；请在内核面板里导出")
    call = ["server", "node", "export"]
    name = (args.get("name") or "").strip()
    if name:
        call += ["--name", name]
    try:
        doc = kernelcli.call(project, *call, timeout=120)
    except kernelcli.CliError as e:
        raise util.ApiError(409, "kernel_refused",
                            f"内核拒绝导出：{e.code} {e.message}") from None
    data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
    nodes = data.get("nodes") or []
    if not nodes and data:
        # 内核导出的不是"节点清单"格式（例如 HY2 导出的是分享链接，含凭据）：
        # **一律不下发**，如实说清楚，避免把密钥塞进对话/日志。
        return {"kernel": project, "secrets_included": False, "count": 0,
                "nodes": [],
                "note": f"{project} 的导出不是节点白名单格式（可能含凭据），PCC 未下发任何内容"}
    if data.get("secrets_included"):
        # 内核说了含密钥：不把它回给 Agent（避免把凭据塞进对话/日志）
        raise util.ApiError(500, "internal",
                            "内核返回了含密钥的导出，已拒绝下发给 Agent")
    return {"kernel": project, "secrets_included": False,
            "count": len(nodes), "nodes": nodes[:200]}


def upgrade_status(ctx, args, token_row) -> dict:
    """看某个内核的升级流水（只读；真源是内核的 upgrade-history.jsonl）。"""
    from . import kernel_upgrade as ku
    project = (args.get("project") or "").strip()
    if project not in ("xray", "mihomo", "sing-box", "hysteria2"):
        raise util.bad_request("project 只能是 xray/mihomo/sing-box/hysteria2")
    out = ku.history(project)
    return {"project": project, "supported": out.get("supported"),
            "current": out.get("current"), "last": out.get("last"),
            "reason": out.get("reason") or None,
            "history": out.get("history") or []}


def upgrade_start(ctx, args, token_row) -> dict:
    """升级内核（admin；失败会自动回退，结果里 cause=upgrade）。"""
    from . import kernel_upgrade as ku
    project = (args.get("project") or "").strip()
    if project not in ("xray", "mihomo", "sing-box", "hysteria2"):
        raise util.bad_request("project 只能是 xray/mihomo/sing-box/hysteria2")
    to = (args.get("to") or "").strip()
    confirm = (args.get("confirm") or "").strip()
    want = f"upgrade:{project}"
    if confirm != want:
        raise util.bad_request(f"confirm 不匹配：必须原样回显 {want}")
    info = ku.require_supported(project)
    out = ku.start(project, to=to, allow_downgrade=False, reinstall=False,
                   from_file="", sha256="",
                   actor=f"mcp:{(token_row or {}).get('name')}", ip="", db=ctx.db)
    return {"job_id": out.get("job_id"), "state": out.get("state"),
            "project": project, "supported": info.get("supported"),
            "hint": "用 pcc.upgrade.job 轮询；失败会自动回滚并在结果里标明由升级导致"}


def upgrade_job(ctx, args, token_row) -> dict:
    from . import kernel_upgrade as ku
    project = (args.get("project") or "").strip()
    job_id = (args.get("job_id") or "").strip()
    if not project or not job_id:
        raise util.bad_request("需要 project 与 job_id")
    return ku.job(project, job_id)


def subscription_add(ctx, args, token_row) -> dict:
    """新增一个客户端订阅源（**rw 不够，必须 admin**）。

    为什么收紧：新增 URL = 让 CC 去抓一个外部地址，是 SSRF 面。所以：
      * 只允许 http(s)；主机必须是公网地址；
      * 主机必须是公网可解析域名或公网 IP（拒绝回环/私网/链路本地/云元数据段）；
      * admin scope + 必须回显 `add:<host>`；
    同步/刷新仍走 `pcc.subscription.sync`（那条不碰 URL）。
    """
    import ipaddress
    import urllib.parse
    from . import client_sub, role as role_mod, mcp as mcpmod
    if role_mod.current() != "client":
        raise util.ApiError(403, "role_mismatch", "订阅源只在客户端实例上添加")
    if not mcpmod.has(token_row, mcpmod.SCOPE_ADMIN):
        raise util.ApiError(403, "forbidden", "新增订阅源需要 admin scope")
    url = (args.get("url") or "").strip()
    if not url:
        raise util.bad_request("缺少 url")
    parsed = urllib.parse.urlparse(url)
    # 允许 http：自建订阅多数是明文（RN 的 PCC 就是 http）。真正的 SSRF 防线不是协议，
    # 而是"主机必须是公网地址"（下面这段），所以这里只拦 scheme 非 http(s)。
    if parsed.scheme not in ("http", "https"):
        raise util.bad_request("订阅 URL 必须是 http(s)")
    host = (parsed.hostname or "").strip()
    if not host:
        raise util.bad_request("URL 里没有主机名")
    # 拒绝回环/私网/元数据段：这些地址只可能来自内部，不该让 CC 去抓
    try:
        ip = ipaddress.ip_address(host)
        if (ip.is_private or ip.is_loopback or ip.is_link_local
                or ip.is_reserved or str(ip).startswith("169.254.169.254")):
            raise util.bad_request(f"拒绝内网/保留地址: {host}")
    except ValueError:
        pass  # 域名形态，交给内核侧解析与抓取
    want = f"add:{host}"
    confirm = (args.get("confirm") or "").strip()
    if confirm != want:
        raise util.bad_request(f"confirm 不匹配：必须原样回显 {want}")
    try:
        base, token = client_sub.parse_url(url)
    except ValueError as e:
        raise util.bad_request(str(e)) from None
    src = client_sub.Source(
        id=client_sub._new_source_id(),
        label=(args.get("label") or "").strip()[:40],
        prefix=(args.get("prefix") or "").strip()[:24],
        url=f"{base}/{token}", token=token,
        via_proxy=(args.get("via_proxy") or "auto"))
    existing = client_sub.load_sources(ctx.db)
    existing.append(src)
    client_sub.save_sources(ctx.db, existing)
    return {"ok": True, "source_id": src.id, "label": src.label,
            "host": host, "hint": "用 pcc.subscription.sync 拉取；首次会做证书校验"}


# ---- 统一管理（只读，ro scope）：适配层/矩阵/四合一预览 ----
def unified_projects(ctx, args, token_row) -> dict:
    from . import adapter
    return adapter.describe_all()


def unified_argo_matrix(ctx, args, token_row) -> dict:
    from . import argo_matrix
    return argo_matrix.matrix()


def unified_four_in_one(ctx, args, token_row) -> dict:
    from . import four_in_one
    flow = (args.get("flow") or "full").strip()
    kernels = args.get("kernels") or None
    return four_in_one.plan(flow, kernels)


def integration_status(ctx, args, token_row) -> dict:
    from . import integrations
    return integrations.status((args.get("service") or "telegram").strip())
