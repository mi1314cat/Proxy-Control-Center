"""Projects, dashboard, cores, nodes, shares, backups, diagnostics."""
from __future__ import annotations

import os

from . import actions as actions_mod, builtins as bi, categories, activity, lan, node_client, node_shares, nodename, oplog, prefs as prefs_mod, readers, role as role_mod, selfhost, sub_content, util
from .config import CONFIG
from .context import Ctx
from .db import to_dict
from .util import ApiError, bad_request, conflict, forbidden, not_found
from .web import Request, Response


def _share_health_safe(ctx: Ctx) -> dict:
    """只读查询 Share-Service 健康状态；失败不抛错，只报不可用。

    注意：不再读取本地 `shares` 影子表 —— 那张表全库没有任何 INSERT，
    永远是 0 行（Phase 0 审计结论）。真实数字只能来自 Share-Service 自己的 API。
    """
    try:
        from . import builtins as _bi
        fn = _bi.BUILTINS.get("share.health")
        if fn is None:
            return {"ok": False, "reason": "share.health builtin unavailable"}
        res = fn({"project_id": "share-service"}, lambda *a, **k: None,
                 lambda *a, **k: None)
        return {"ok": True, "detail": res}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "reason": f"{type(e).__name__}: {e}"}


def _effective_public_url(db) -> tuple[str, str]:
    """对外地址的生效值 + 来源：settings（设置里填的）> env（启动环境变量）> auto。"""
    try:
        configured = (prefs_mod.site_info(db).get("public_url") or "").strip()
    except Exception:  # noqa: BLE001 —— 读设置失败不能把系统信息整体打挂
        configured = ""
    if configured:
        return configured, "settings"
    env_value = (CONFIG.public_base_url or "").strip()
    if env_value:
        return env_value, "env"
    return "", "auto"


# ------------------------------------------------------------------ node shares
_NODE_SHARE_FORMATS = ("native", "mihomo")


def _noop(*_a, **_k):
    return None


def _share_positive_int(body: dict, key: str, default: int, label: str) -> int:
    """读取正整数；0/负数明确拒绝（不静默改成默认值）。"""
    raw = body.get(key, default)
    if raw is None:
        raw = default
    if isinstance(raw, bool):
        raise bad_request(f"{label}必须是正整数")
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise bad_request(f"{label}必须是整数（收到 {raw!r}）") from None
    if isinstance(raw, float) and raw != value:
        raise bad_request(f"{label}必须是整数（收到 {raw!r}）")
    if value <= 0:
        raise bad_request(
            f"{label}必须大于 0：PCC 不提供永久 / 不限次分享"
            "（/share/<token> 无认证，永久链接等于永久泄露节点口令）")
    return value


def _node_share_artifact(project: str, artifacts: list[dict], fmt: str):
    """按稳定 role 选产物；mihomo 的 native YAML 本身就是 Mihomo 格式。"""
    role = "native" if (fmt == "mihomo" and project == "mihomo") else fmt
    for artifact in artifacts:
        if str(artifact.get("role") or "") == role:
            return artifact
    return None


def _node_share_label(project: str, fmt: str, artifact: dict) -> str:
    if fmt == "mihomo" or project == "mihomo":
        return "Mihomo YAML"
    return {"xray": "本内核（Xray URI）",
            "sing-box": "本内核（Sing-box JSON）",
            "hysteria2": "本内核（Hysteria2 YAML）"}.get(
                project, str(artifact.get("label") or "本内核格式"))


def _node_share_content_type(project: str, fmt: str, artifact: dict) -> str:
    """Share-Service 的既有 Content-Type 契约：uri 纯文本、json、其它 YAML。"""
    if fmt == "mihomo" or project in ("mihomo", "hysteria2"):
        return "text/yaml; charset=utf-8"
    if project == "xray" and artifact.get("id") == "uri":
        return "text/plain; charset=utf-8"
    if project == "sing-box" and artifact.get("id") == "json":
        return "application/json; charset=utf-8"
    return "text/plain; charset=utf-8"


def register(router, ctx: Ctx) -> None:

    # ================================================================== projects
    @router.get("/api/projects")
    def projects(req: Request):
        return {
            "projects": [p.to_public() for p in ctx.reg.projects()],
            "manifest_errors": ctx.reg.errors,
        }

    @router.get("/api/projects/{project_id}")
    def project(req: Request, project_id: str):
        return ctx.project_or_404(project_id).to_public()

    # ================================================================== dashboard
    @router.get("/api/dashboard")
    def dashboard(req: Request):
        """本机资源与状态仪表盘。

        Phase 0 审计发现：`metrics` 表从来没有 INSERT，仪表盘因此永远是空的。
        这里每次读取都真实采集一次并落库，保证「显示的就是真实数据」。
        """
        from . import role, selfhost
        hid = selfhost.ensure(ctx)
        snap = readers.metrics()
        ctx.db.record_metric(hid, snap)
        sysinfo = readers.system_info()

        # 网络速率：用最近两条采样求差值
        prev = ctx.db.q("SELECT net_rx, net_tx, ts FROM metrics WHERE host_id=? "
                        "ORDER BY ts DESC LIMIT 2", (hid,))
        rate_rx = rate_tx = None
        if len(prev) == 2:
            cur, old = prev[0], prev[1]
            dt = float(cur["ts"]) - float(old["ts"])
            if dt > 0 and cur["net_rx"] is not None and old["net_rx"] is not None:
                rate_rx = max(0.0, (float(cur["net_rx"]) - float(old["net_rx"])) / dt)
                rate_tx = max(0.0, (float(cur["net_tx"]) - float(old["net_tx"])) / dt)

        alerts: list[dict] = []
        cores_out = []
        for c in ctx.db.q("SELECT * FROM cores WHERE host_id=? ORDER BY project_id, role",
                          (hid,)):
            st = (c["service_status"] or "").lower()
            row_cat = categories.of_project(ctx.reg, c["project_id"])
            cores_out.append({
                "project_id": c["project_id"],
                "role": c["role"],
                # 组件分类（显式）：内核 / 共享服务 / 隧道。仪表盘按它分块统计，
                # 不再把隧道和服务一起算进"内核"。
                "category": row_cat,
                "category_label": categories.label(row_cat),
                "installed": bool(c["installed"]),
                # 隧道项目（argo）的当前域名；四内核为空。字段始终存在，
                # 前端不必为了 argo 再走一次额外的请求。
                "domain": c["domain"] or "",
                "service_status": c["service_status"] or "",
                "config_valid": None if c["config_valid"] is None else bool(c["config_valid"]),
                "project_version": c["project_version"] or "",
                "engine_version": c["engine_version"] or "",
                "node_count": int(c["node_count"] or 0),
                "last_check": c["last_check"],
                "error": c["last_error"] or "",
            })
            # 只给**内核**报"服务没在跑"：非内核项目（argo 隧道 / share-service）
            # 的"停着"是合法常态（argo 装完默认就是 intent=stopped，health 定时器
            # 也不会拉起它），把它们按 critical 报警会天天误报。它们的状态在
            # `/api/tunnel/status` 与各自的卡片里如实展示。
            proj = ctx.reg.project(c["project_id"])
            kernel_project = (categories.normalize(getattr(proj, "category", None),
                                                   getattr(proj, "kind", None))
                              == categories.CATEGORY_KERNEL)
            if (kernel_project and c["installed"] and st
                    and st not in ("active", "running", "enabled", "n/a", "-")):
                alerts.append({
                    "level": "critical" if st in ("failed", "inactive", "dead") else "warning",
                    "kind": "service", "project_id": c["project_id"], "role": c["role"],
                    "message": f"{c['project_id']} {c['role']} 服务状态 {st}",
                })
            if c["installed"] and c["config_valid"] == 0:
                alerts.append({"level": "critical", "kind": "config",
                               "project_id": c["project_id"], "role": c["role"],
                               "message": f"{c['project_id']} {c['role']} 配置校验失败"})

        if (snap.get("disk") or 0) >= 90:
            alerts.append({"level": "critical", "kind": "disk",
                           "message": f"磁盘使用率 {snap['disk']:.0f}%"})
        elif (snap.get("disk") or 0) >= 80:
            alerts.append({"level": "warning", "kind": "disk",
                           "message": f"磁盘使用率 {snap['disk']:.1f}%"})
        if (snap.get("mem") or 0) >= 95:
            alerts.append({"level": "critical", "kind": "memory",
                           "message": f"内存使用率 {snap['mem']:.0f}%"})
        if (snap.get("cpu") or 0) >= 95:
            alerts.append({"level": "warning", "kind": "cpu",
                           "message": f"CPU 使用率 {snap['cpu']:.0f}%"})

        recent_errors = [to_dict(r) for r in ctx.db.q(
            "SELECT * FROM tasks WHERE state='failed' "
            "ORDER BY COALESCE(ended_at, created_at) DESC LIMIT 5")]

        share = _share_health_safe(ctx) if role.is_server() else None

        return {
            "role": role.current(),
            "host": {
                "id": hid,
                "name": sysinfo.get("hostname") or "",
                "os": sysinfo.get("os") or "",
                "arch": sysinfo.get("arch") or "",
                "kernel": sysinfo.get("kernel") or "",
                "ipv4": sysinfo.get("ipv4") or "",
                "ipv6": sysinfo.get("ipv6") or "",
            },
            "resources": {
                "cpu": snap.get("cpu"), "cpu_count": snap.get("cpu_count"),
                "load1": snap.get("load1"), "load5": snap.get("load5"),
                "load15": snap.get("load15"),
                "mem": snap.get("mem"), "mem_used_mb": snap.get("mem_used_mb"),
                "mem_total_mb": snap.get("mem_total_mb"),
                "swap_used_mb": snap.get("swap_used_mb"),
                "swap_total_mb": snap.get("swap_total_mb"),
                "disk": snap.get("disk"), "disk_used_gb": snap.get("disk_used_gb"),
                "disk_total_gb": snap.get("disk_total_gb"),
                "disk_free_gb": snap.get("disk_free_gb"),
                "net_rx": snap.get("net_rx"), "net_tx": snap.get("net_tx"),
                "net_rx_rate": rate_rx, "net_tx_rate": rate_tx,
                "uptime": snap.get("uptime"),
            },
            "cores": cores_out,
            # 分开写：内核 N / 共享服务 M / 隧道 K（total 来自清单，installed/running
            # 来自本机快照）。前端统计卡直接读它，**不再自己合并成一个数**。
            "core_counts": categories.summarize(ctx.reg, cores_out, role.current()),
            "share_service": share,
            "alerts": alerts,
            "recent_errors": recent_errors,
            "collected_at": util.now(),
        }

    @router.get("/api/activity")
    def recent_activity(req: Request):
        """首页「最近活动」：任务 + 审计的时间线（只读聚合）。"""
        limit = req.q_int("limit", 20)
        items = activity.collect(ctx.db, limit)
        return {"items": items, "count": len(items)}

    # ================================================================== cores
    @router.get("/api/traffic", auth="user")
    def traffic_snapshot(req):
        """用量总览（当前只有 mihomo 能零改动读到；其余内核如实返回原因）。"""
        from . import traffic
        return traffic.snapshot()

    @router.get("/api/cores")
    def list_cores(req: Request):
        where, args = [], []
        if req.q("host_id"):
            where.append("host_id=?")
            args.append(req.q("host_id"))
        if req.q("project_id"):
            where.append("project_id=?")
            args.append(req.q("project_id"))
        if req.q("role"):
            where.append("role=?")
            args.append(req.q("role"))
        sql = "SELECT * FROM cores"
        if where:
            sql += " WHERE " + " AND ".join(where)
        rows = ctx.db.q(sql + " ORDER BY host_id, project_id, role", args)
        host_rows = {h["id"]: h for h in ctx.db.q("SELECT * FROM hosts")}
        out = []
        for r in rows:
            d = _core_public(r, ctx.reg)
            host = host_rows.get(r["host_id"])
            d["host_name"] = host["name"] if host else None
            d["online"] = util.host_reachable(host)[0] if host else False
            out.append(d)
        # 每条行都带 category/category_label；这里的 counts 只是**返回行**的分组计数
        # （带了 host_id 参数时就是该主机的 4/1/1）。要看"本机全部组件"用 /api/dashboard
        # 的 core_counts —— 它按清单算 total，没扫描时也不会变成 0。
        counts = {cat: 0 for cat in categories.CATEGORIES}
        for d in out:
            cat = str(d.get("category") or "")
            if cat in counts:
                counts[cat] += 1
        return {"cores": out, "counts": counts, "kernel_count": counts["kernel"]}

    @router.get("/api/hosts/{host_id}/cores")
    def host_cores(req: Request, host_id: str):
        ctx.host_or_404(host_id)
        rows = ctx.db.q("SELECT * FROM cores WHERE host_id=? ORDER BY project_id, role",
                        (host_id,))
        return {"cores": [_core_public(r, ctx.reg) for r in rows]}

    # ================================================================== nodes
    @router.get("/api/nodes")
    def list_nodes(req: Request):
        # 节点只属于四个代理内核，且面板只管服务端；
        # 分享服务不是内核、没有节点，绝不出现在这里。
        kernels = tuple(p.id for p in ctx.reg.projects()
                        if categories.normalize(getattr(p, "category", None),
                                                getattr(p, "kind", None))
                        == categories.CATEGORY_KERNEL) or ("",)
        where, args = [], []
        where.append("n.project_id IN (" + ",".join("?" for _ in kernels) + ")")
        args.extend(kernels)
        # role 只由下面这个循环统一处理一次；重复 append 会导致
        # WHERE 里两个占位符却只绑定一个参数 → sqlite3 ProgrammingError → HTTP 500
        for field in ("host_id", "project_id", "role", "protocol"):
            v = req.q(field)
            if v:
                where.append(f"n.{field}=?")
                args.append(v)
        if req.q("q"):
            where.append("(n.name LIKE ? OR n.node_key LIKE ? OR n.address LIKE ?)")
            like = f"%{req.q('q')}%"
            args.extend([like, like, like])
        sql = ("SELECT n.*, h.name AS host_name FROM nodes n "
               "LEFT JOIN hosts h ON h.id=n.host_id")
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY h.name, n.project_id, n.role, n.name LIMIT ?"
        args.append(min(req.q_int("limit", 500), 2000))
        rows = [to_dict(r) for r in ctx.db.q(sql, args)]
        # 每个节点带一份"这里删不删得掉"的判定（审计 ❌-2 / P0-3）：
        #   * delete_available —— 有可用的非交互入口（点删除会建任务）；
        #   * native_delete    —— 没有的话，原生菜单（需终端）动作 id + 按钮文案。
        # 按 (project, role) 缓存：同一页 45 个节点只算一次，不逐行跑 kctl。
        views: dict[tuple[str, str], dict] = {}
        for d in rows:
            key = (str(d.get("project_id") or ""), str(d.get("role") or ""))
            if key not in views:
                views[key] = node_delete_view(ctx, key[0], key[1])
            view = views[key]
            d["delete_available"] = bool(view.get("available"))
            d["delete_reason"] = "" if view.get("available") else str(view.get("reason") or "")
            d["native_delete"] = view.get("native")
        return {"nodes": rows}

    @router.get("/api/nodes/{node_id}")
    def get_node(req: Request, node_id: str):
        row = ctx.db.q1("SELECT * FROM nodes WHERE id=?", (node_id,))
        if row is None:
            raise not_found("unknown node")
        d = to_dict(row)
        d["shares"] = [to_dict(s) for s in ctx.db.q(
            "SELECT * FROM shares WHERE host_id=? AND node_id=?",
            (d["host_id"], d["node_key"]))]
        # `delete` 只说"这个节点现在真的能删"：有非交互入口且能力/文件自检通过。
        # 只有 pty 菜单的内核（如 hysteria2 / sing-box）如实报 False，并且给出
        # `native_delete` —— 前端据此把按钮换成「打开原生菜单删除（需终端）」，
        # 而不是让用户点一下再收到一个必然失败的任务（审计 ❌-2 / P0-3）。
        _view = node_delete_view(ctx, d["project_id"], d["role"],
                                 name=str(d.get("name") or d.get("node_key") or ""))
        d["capabilities"] = {
            "edit": False,  # real edits must go through the original project
            "delete": bool(_view.get("available")),
            "delete_reason": ("" if _view.get("available")
                              else str(_view.get("reason") or NODE_DELETE_NO_ENTRY)),
            "native_delete": _view.get("native"),
            "delete_backend": _view.get("backend") or "task",
            "delete_preflight": _view.get("preflight"),
            "share": bool(_action_for(ctx, d["project_id"], d["role"], "share.create")),
        }
        return d

    @router.get("/api/nodes/{node_id}/client-config", auth="admin")
    def get_node_client_config(req: Request, node_id: str):
        """这个节点**自己的**客户端配置（admin；只读）。

        用户不想为了拿配置再跳到统一订阅页：建节点的地方就应该能直接复制。
        内容由 `node_client.build()` 从内核自己的产物里按 name/tag 过滤出来，
        这里只负责把 DB 行翻译成内核认的名字（xray 的 node_key 是片段文件名）。
        节点不存在 → 404；产物里找不到/解析不了 → 200 + `ok:false + reason`
        （这是"暂时拿不到"，不是节点不存在，也不拿别的节点顶替）。
        """
        row = ctx.db.q1("SELECT * FROM nodes WHERE id=?", (node_id,))
        if row is None:
            raise not_found("unknown node")
        d = to_dict(row)
        name, _source = nodename.dispatch_name(d)
        return node_client.build(
            str(d.get("project_id") or ""),
            name or str(d.get("name") or d.get("node_key") or ""),
            aliases=[str(d.get("name") or ""), str(d.get("node_key") or "")])

    @router.post("/api/nodes/{node_id}/shares", auth="admin")
    def create_node_share(req: Request, node_id: str):
        """按「节点 + 时间 + 次数 + 两种格式」创建一个分享（admin / server）。

        内容永远来自 `node_client.build()` 的内核产物；本接口只挑产物、调既有
        Share-Service 的 `share.create`，不生成也不改写任何节点配置。
        `ttl_hours` / `max_uses` 必须 > 0（与 HY2 同一安全口径：`/share/<token>` 无认证，
        永久/不限等于永久泄露节点口令）；0 明确 400，不静默改成默认值。
        """
        _require_capability("share.manage")
        row = ctx.db.q1("SELECT * FROM nodes WHERE id=?", (node_id,))
        if row is None:
            raise not_found("unknown node")
        body = req.json({}) or {}
        if not isinstance(body, dict):
            raise bad_request("请求体必须是 JSON 对象")
        ttl_hours = _share_positive_int(body, "ttl_hours", 24, "有效期（ttl_hours）")
        max_uses = _share_positive_int(body, "max_uses", 1, "最大使用次数（max_uses）")
        raw_formats = body.get("formats")
        if raw_formats is None:
            formats = list(_NODE_SHARE_FORMATS)
        else:
            if not isinstance(raw_formats, list) or not raw_formats:
                raise bad_request("formats 至少选择一个格式（native / mihomo）")
            formats = []
            for raw in raw_formats:
                fmt = str(raw or "").strip()
                if fmt not in _NODE_SHARE_FORMATS:
                    raise bad_request("formats 只支持 native / mihomo")
                if fmt not in formats:
                    formats.append(fmt)

        d = to_dict(row)
        project = str(d.get("project_id") or "")
        name, _source = nodename.dispatch_name(d)
        aliases = [str(d.get("name") or ""), str(d.get("node_key") or "")]
        cfg = node_client.build(
            project, name or str(d.get("name") or d.get("node_key") or ""), aliases=aliases)
        if not cfg.get("ok"):
            raise ApiError(409, "client_config_unavailable",
                           str(cfg.get("reason") or "读不到这个节点的客户端产物"))
        artifacts = node_client.with_roles(project, cfg.get("formats") or [])

        plan = []
        seen: set[int] = set()
        for fmt in formats:
            artifact = _node_share_artifact(project, artifacts, fmt)
            if artifact is None or id(artifact) in seen:
                continue
            seen.add(id(artifact))
            plan.append((fmt, artifact, _node_share_label(project, fmt, artifact)))
        if not plan:
            raise ApiError(409, "share_format_unavailable",
                           "这个节点没有可发布的格式（请求 "
                           + " / ".join(formats) + "）；不会拿别的格式或别的节点顶替")

        node_name = str(d.get("name") or name or d.get("node_key") or "")
        shares: list[dict] = []
        for fmt, artifact, label in plan:
            meta = {"node": node_name, "project": project, "format": fmt,
                    "kernel": project, "owner": "pcc", "tag": node_name,
                    "scope": "single-node"}
            try:
                res = bi.BUILTINS["share.create"]({
                    "provider": project,
                    "type": "node",
                    "content": str(artifact.get("content") or ""),
                    "content_type": _node_share_content_type(project, fmt, artifact),
                    "ttl": ttl_hours,
                    "max_uses": max_uses,
                    "meta": meta,
                }, _noop, _noop)
            except Exception as e:  # noqa: BLE001 —— 如实报错，不假装成功
                raise ApiError(502, "share_create_failed",
                               f"分享服务创建「{label}」失败：{e}") from None
            token = str((res or {}).get("token") or "")
            url = str((res or {}).get("url") or "")
            if not token or not url:
                raise ApiError(502, "share_create_failed",
                               f"分享服务创建「{label}」后没有返回 token/链接")
            payload = (res or {}).get("response")
            payload = payload if isinstance(payload, dict) else {}
            item = {"format": fmt, "label": label, "url": url}
            if payload.get("expires_at") is not None:
                item["expires_at"] = payload.get("expires_at")
            if payload.get("max_uses") is not None:
                item["max_uses"] = payload.get("max_uses")
            shares.append(item)

        share_port = ""
        try:
            share_port = str(bi._share_env().get("port") or "")
        except Exception:  # noqa: BLE001 —— 端口读不到就空着，前端会明确提示
            share_port = ""
        # 凭据红线：审计只记元数据，token / URL / content 一个都不进。
        ctx.db.audit(req.ctx["user"]["username"], "node.share_create", target=node_id,
                     ip=req.client_ip,
                     detail={"project": project, "node": node_name,
                             "ttl_hours": ttl_hours, "max_uses": max_uses,
                             "formats": [s["format"] for s in shares], "ok": True})
        return {"ok": True, "node": node_name, "project": project,
                "ttl_hours": ttl_hours, "max_uses": max_uses, "shares": shares,
                "share_port": share_port}

    @router.post("/api/node-shares", auth="admin")
    def create_node_shares(req: Request):
        """多节点 / 全部节点分享：一条**聚合**链接（不是每个节点一条）。

        请求（`all:true` 或 `node_ids` 二选一）::

            {"project": "xray", "all": true,
             "formats": ["native", "mihomo"], "ttl_hours": 24, "max_uses": 1}

            {"project": "xray", "node_ids": ["n1", "n2"], ...}

        内容来自 `sub_content` 已经读到的内核产物（xray URI 列表 / mihomo YAML /
        sing-box outbounds JSON），本接口只按选择过滤后调既有 `share.create`。
        已发布的 `/api/nodes/{id}/shares` 单节点语义保持不变；这里只是新增聚合入口。
        TTL / 次数同样必须 > 0；审计不写 token / URL / 内容。
        """
        _require_capability("share.manage")
        body = req.json({}) or {}
        if not isinstance(body, dict):
            raise bad_request("请求体必须是 JSON 对象")
        project = str(body.get("project") or "").strip()
        if project not in node_shares.KERNELS:
            raise bad_request("project 只能是 " + " / ".join(node_shares.KERNELS))
        ttl_hours = _share_positive_int(body, "ttl_hours", 24, "有效期（ttl_hours）")
        max_uses = _share_positive_int(body, "max_uses", 1, "最大使用次数（max_uses）")
        raw_formats = body.get("formats")
        if raw_formats is None:
            formats = list(_NODE_SHARE_FORMATS)
        else:
            if not isinstance(raw_formats, list) or not raw_formats:
                raise bad_request("formats 至少选择一个格式（native / mihomo）")
            formats = []
            for raw in raw_formats:
                fmt = str(raw or "").strip()
                if fmt not in _NODE_SHARE_FORMATS:
                    raise bad_request("formats 只支持 native / mihomo")
                if fmt not in formats:
                    formats.append(fmt)

        all_scope = bool(body.get("all"))
        ids: list[str] = []
        if all_scope:
            rows = ctx.db.q(
                "SELECT * FROM nodes WHERE project_id=? AND role='server' "
                "ORDER BY created_at, id", (project,))
            if not rows:
                raise bad_request("当前内核没有节点，不能用「全部节点」分享")
            scope = "all"
        else:
            raw_ids = body.get("node_ids")
            if not isinstance(raw_ids, list) or not raw_ids:
                raise bad_request("请求必须带 all:true 或 node_ids（至少一个节点）")
            for raw in raw_ids:
                node_id = str(raw or "").strip()
                if node_id and node_id not in ids:
                    ids.append(node_id)
            if not ids:
                raise bad_request("node_ids 至少选一个节点")
            placeholders = ",".join("?" for _ in ids)
            rows = ctx.db.q(
                "SELECT * FROM nodes WHERE project_id=? AND role='server' "
                f"AND id IN ({placeholders})", (project, *ids))
            found = {str(to_dict(row).get("id")): to_dict(row) for row in rows}
            missing = [node_id for node_id in ids if node_id not in found]
            if missing:
                raise bad_request(
                    "节点不存在或不属于当前内核：" + "、".join(missing))
            rows = [found[node_id] for node_id in ids]
            scope = "node"

        nodes = [to_dict(row) for row in rows]
        try:
            artifacts = node_shares.build_aggregate(
                project, nodes, all_scope, formats)
        except node_shares.ContentUnavailable as e:
            raise ApiError(409, "share_content_unavailable", str(e)) from None

        label = (f"全部 {len(nodes)} 个节点" if scope == "all"
                 else f"已选 {len(nodes)} 个节点")
        shares: list[dict] = []
        for artifact in artifacts:
            fmt = str(artifact.get("format") or "")
            fmt_label = str(artifact.get("label") or fmt)
            meta = {"node": label, "project": project, "format": fmt,
                    "kernel": project, "owner": "pcc", "tag": label,
                    "scope": "all-nodes" if scope == "all" else "selected-nodes"}
            try:
                res = bi.BUILTINS["share.create"]({
                    "provider": project,
                    "type": "node",
                    "content": str(artifact.get("content") or ""),
                    "content_type": str(artifact.get("content_type") or ""),
                    "ttl": ttl_hours,
                    "max_uses": max_uses,
                    "meta": meta,
                }, _noop, _noop)
            except Exception as e:  # noqa: BLE001 —— 如实报错，不假装成功
                raise ApiError(502, "share_create_failed",
                               f"分享服务创建「{fmt_label}」失败：{e}") from None
            token = str((res or {}).get("token") or "")
            url = str((res or {}).get("url") or "")
            if not token or not url:
                raise ApiError(502, "share_create_failed",
                               f"分享服务创建「{fmt_label}」后没有返回 token/链接")
            payload = (res or {}).get("response")
            payload = payload if isinstance(payload, dict) else {}
            item = {"format": fmt, "label": fmt_label, "url": url}
            if payload.get("expires_at") is not None:
                item["expires_at"] = payload.get("expires_at")
            if payload.get("max_uses") is not None:
                item["max_uses"] = payload.get("max_uses")
            shares.append(item)

        share_port = ""
        try:
            share_port = str(bi._share_env().get("port") or "")
        except Exception:  # noqa: BLE001
            share_port = ""
        ctx.db.audit(req.ctx["user"]["username"], "node.share_create",
                     target=f"{project}/{'all' if all_scope else 'selected'}",
                     ip=req.client_ip,
                     detail={"project": project, "scope": scope,
                             "node_count": len(nodes), "ttl_hours": ttl_hours,
                             "max_uses": max_uses,
                             "formats": [s["format"] for s in shares], "ok": True})
        return {"ok": True, "project": project, "scope": scope, "node": label,
                "node_count": len(nodes), "ttl_hours": ttl_hours,
                "max_uses": max_uses, "shares": shares,
                "share_port": share_port}

    @router.post("/api/sub-content/shares", auth="admin")
    def create_content_share(req: Request):
        """把一个订阅通道（界面用 `mihomo-all`）的完整内容生成带 TTL/次数的分享。

        内容直接来自 `sub_content.content_for(channel)`；
        「Mihomo 总配置（四内核合集）」这条就是订阅里同一个 `mihomo-all` 通道。
        不可用 / 解析失败原样 409；审计不写 token / URL / 内容。
        """
        _require_capability("share.manage")
        body = req.json({}) or {}
        if not isinstance(body, dict):
            raise bad_request("请求体必须是 JSON 对象")
        channel = str(body.get("channel") or "").strip()
        if channel not in sub_content.CHANNELS:
            raise bad_request(
                "channel 只能是 " + " / ".join(sub_content.CHANNELS))
        ttl_hours = _share_positive_int(body, "ttl_hours", 24, "有效期（ttl_hours）")
        max_uses = _share_positive_int(body, "max_uses", 1, "最大使用次数（max_uses）")
        try:
            artifact = node_shares.build_channel(channel)
        except node_shares.ContentUnavailable as e:
            raise ApiError(409, "share_content_unavailable", str(e)) from None

        label = str(artifact.get("label") or channel)
        meta = {"node": label, "project": channel, "format": channel,
                "kernel": channel, "scope": "channel", "owner": "pcc",
                "tag": channel}
        try:
            res = bi.BUILTINS["share.create"]({
                "provider": channel,
                "type": "node",
                "content": str(artifact.get("content") or ""),
                "content_type": str(artifact.get("content_type") or ""),
                "ttl": ttl_hours,
                "max_uses": max_uses,
                "meta": meta,
            }, _noop, _noop)
        except Exception as e:  # noqa: BLE001
            raise ApiError(502, "share_create_failed",
                           f"分享服务创建「{label}」失败：{e}") from None
        token = str((res or {}).get("token") or "")
        url = str((res or {}).get("url") or "")
        if not token or not url:
            raise ApiError(502, "share_create_failed",
                           f"分享服务创建「{label}」后没有返回 token/链接")
        payload = (res or {}).get("response")
        payload = payload if isinstance(payload, dict) else {}
        item = {"format": channel, "label": label, "url": url}
        if payload.get("expires_at") is not None:
            item["expires_at"] = payload.get("expires_at")
        if payload.get("max_uses") is not None:
            item["max_uses"] = payload.get("max_uses")
        share_port = ""
        try:
            share_port = str(bi._share_env().get("port") or "")
        except Exception:  # noqa: BLE001
            share_port = ""
        ctx.db.audit(req.ctx["user"]["username"], "content.share_create",
                     target=channel, ip=req.client_ip,
                     detail={"channel": channel,
                             "content_format": artifact.get("content_format"),
                             "count": artifact.get("count"),
                             "ttl_hours": ttl_hours, "max_uses": max_uses,
                             "formats": [channel], "ok": True})
        return {"ok": True, "channel": channel, "label": label, "format": channel,
                "content_format": artifact.get("content_format"),
                "count": artifact.get("count"),
                "sources": artifact.get("sources") or [],
                "updated_at": artifact.get("updated_at"),
                "ttl_hours": ttl_hours, "max_uses": max_uses,
                "shares": [item], "share_port": share_port}

    @router.patch("/api/nodes/{node_id}")
    def patch_node(req: Request, node_id: str):
        """Only display metadata is editable here - never the real configuration."""
        row = ctx.db.q1("SELECT * FROM nodes WHERE id=?", (node_id,))
        if row is None:
            raise not_found("unknown node")
        body = req.json()
        upd = {}
        if "name" in body:
            name = str(body["name"] or "").strip()
            if not name or len(name) > 200:
                raise bad_request("invalid display name")
            upd["name"] = name
        if "extra" in body and isinstance(body["extra"], dict):
            base = util.loads(row["extra"], {}) or {}
            base.update(body["extra"])
            upd["extra"] = util.dumps(base)
        if not upd:
            raise bad_request("nothing to update")
        upd["updated_at"] = util.now()
        ctx.db.update("nodes", "id", node_id, upd)
        ctx.db.audit(req.ctx["user"]["username"], "node.patch_metadata", target=node_id,
                     ip=req.client_ip, detail=upd)
        return {"ok": True, "note": "Display metadata only; the real node configuration "
                                    "still belongs to the source project."}

    @router.post("/api/nodes/{node_id}/delete", auth="admin")
    def delete_node(req: Request, node_id: str):
        _require_capability("nodes.manage")
        row = ctx.db.q1("SELECT * FROM nodes WHERE id=?", (node_id,))
        if row is None:
            raise not_found("unknown node")
        body = req.json()
        return _dispatch_node_delete(ctx, req, [to_dict(row)], body.get("confirm"))

    @router.post("/api/nodes/bulk-delete", auth="admin")
    def bulk_delete_nodes(req: Request):
        _require_capability("nodes.manage")
        body = req.json()
        ids = body.get("ids") or []
        if not isinstance(ids, list) or not ids:
            raise bad_request("ids must be a non-empty list")
        if len(ids) > 200:
            raise bad_request("at most 200 nodes per batch")
        rows = []
        for nid in ids:
            r = ctx.db.q1("SELECT * FROM nodes WHERE id=?", (nid,))
            if r is None:
                raise not_found(f"unknown node {nid}")
            rows.append(to_dict(r))
        return _dispatch_node_delete(ctx, req, rows, body.get("confirm"))

    # ================================================================== shares
    @router.get("/api/shares")
    def list_shares(req: Request):
        where, args = [], []
        for field in ("host_id", "project_id", "node_id"):
            v = req.q(field)
            if v:
                where.append(f"s.{field}=?")
                args.append(v)
        if req.q("state"):
            where.append("s.state=?")
            args.append(req.q("state"))
        if req.q("q"):
            where.append("(s.url LIKE ? OR s.node_id LIKE ? OR s.share_id LIKE ?)")
            like = f"%{req.q('q')}%"
            args.extend([like, like, like])
        sql = ("SELECT s.*, h.name AS host_name FROM shares s "
               "LEFT JOIN hosts h ON h.id=s.host_id")
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY s.created_at DESC LIMIT ?"
        args.append(min(req.q_int("limit", 500), 2000))
        rows = ctx.db.q(sql, args)
        stats = {
            "total": int(ctx.db.scalar("SELECT COUNT(*) FROM shares", (), 0) or 0),
            "active": int(ctx.db.scalar("SELECT COUNT(*) FROM shares WHERE state='active'",
                                        (), 0) or 0),
            "disabled": int(ctx.db.scalar("SELECT COUNT(*) FROM shares WHERE state<>'active'",
                                          (), 0) or 0),
        }
        return {"shares": [to_dict(r) for r in rows], "stats": stats}

    @router.post("/api/shares/{share_id}/action", auth="admin")
    def share_action(req: Request, share_id: str):
        """Share mutations are delegated to the Share-Service adapter, never local DB edits."""
        _require_capability("share.manage")
        body = req.json()
        op = (body.get("op") or "").strip()
        if op not in ("disable", "enable", "revoke", "regenerate", "delete"):
            raise bad_request("unsupported share operation")
        row = ctx.db.q1("SELECT * FROM shares WHERE share_id=? OR id=?", (share_id, share_id))
        if row is None:
            raise not_found("unknown share")
        action = _action_for(ctx, "share-service", None, "share.manage")
        if action is None:
            raise forbidden("the share-service manifest does not expose share.manage")
        _h = ctx.db.q1("SELECT * FROM hosts WHERE id=?", (row["host_id"],))
        _host_exec = to_dict(_h) if _h else {}
        _allowed, _why = selfhost.execution_supported(_host_exec)
        if not _allowed:
            raise ApiError(409, "remote_execution_unsupported", _why,
                           {"supported": False, "host_id": row["host_id"]})
        _ok, _why = util.host_reachable(_host_exec)
        if not _ok:
            raise ApiError(409, "host_unreachable", _why)
        tid = ctx.hub.create_task(action.id, row["host_id"], "share-service", None,
                                  {"share_id": row["share_id"], "op": op},
                                  title=f"Share {op}",
                                  created_by=req.ctx["user"]["username"])
        return {"ok": True, "task_id": tid}

    # ================================================================== backups
    @router.get("/api/backups", auth="admin")
    def list_backups(req: Request):
        where, args = [], []
        if req.q("host_id"):
            where.append("host_id=?")
            args.append(req.q("host_id"))
        sql = "SELECT * FROM backups"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY created_at DESC LIMIT ?"
        args.append(min(req.q_int("limit", 200), 1000))
        return {"backups": [to_dict(r) for r in ctx.db.q(sql, args)]}

    # ================================================================== diag
    @router.get("/api/kernels/cli")
    def kernel_cli_status(req: Request):
        """四个内核统一 CLI（kctl.sh）的可用性与能力概览。

        UI 用它决定哪些按钮能真的用：有 CLI 走 CLI，没有则回退旧路径（manifest/PTY）。
        """
        from . import kernelcli
        refresh = (req.q("refresh") or "") in ("1", "true", "yes")
        return {"kernels": kernelcli.status_all(refresh=refresh),
                "schema_supported": kernelcli.SCHEMA_SUPPORTED}

    # ================================================================== kctl 根设置项
    @router.get("/api/kernels/roots", auth="admin")
    def kernel_roots(req: Request):
        """kctl 根路径的**显式设置项** + 本机实际发现结果（审计 P0-3）。

        每个内核一行：`setting`（设置项里的值，空=没设）、`root`/`source`/`valid`
        （`kctlroot` 现算的实际发现）。安装动作会把实际落点写进设置项，用户也可以
        在这里显式指定（改完立即生效，不用重启 PCC）。
        """
        from . import kernelcli, kctlroot, rootprefs
        try:
            stored = rootprefs.all()
        except Exception:  # noqa: BLE001
            stored = {}
        rows = []
        for pid in kernelcli.PROJECTS:
            info: dict = {}
            if pid in kctlroot.PROJECTS:
                try:
                    info = kctlroot.root_of(pid)
                except Exception:  # noqa: BLE001
                    info = {}
            rows.append({
                "project_id": pid,
                "kctl": kernelcli.find_kctl(pid),
                "setting": str(stored.get(pid) or ""),
                "root": str(info.get("root") or ""),
                "source": str(info.get("source") or ""),
                "valid": info.get("valid"),
            })
        return {"roots": rows, "settings_file": "kctl-roots.json"}

    @router.post("/api/kernels/roots", auth="admin")
    def set_kernel_root(req: Request):
        """写入/清除某个内核的 kctl 根（`{project_id, root}`；root 空串=清除）。

        只接受**绝对路径且真实存在的目录**：填错了只会让 kctl 更难找根。写入后清空
        能力/发现缓存，下一次调用立刻按新根走（不用重启）。
        """
        from . import kernelcli, kctlroot, rootprefs
        body = req.json({}) or {}
        pid = str(body.get("project_id") or "").strip()
        if pid not in kernelcli.PROJECTS:
            raise bad_request("project_id 必须是 " + "|".join(kernelcli.PROJECTS))
        raw = str(body.get("root") or "").strip()
        root = ""
        if raw:
            root = os.path.abspath(os.path.expanduser(raw))
            if not os.path.isdir(root):
                raise bad_request(f"根目录不存在：{root}（请填该内核的真实安装目录）")
        try:
            rootprefs.set(pid, root)
        except Exception as e:  # noqa: BLE001
            raise ApiError(500, "settings_write_failed",
                           f"写设置项失败：{type(e).__name__}: {e}")
        kernelcli.invalidate(pid)
        try:
            kctlroot.invalidate()
        except Exception:  # noqa: BLE001
            pass
        ctx.db.audit(req.ctx["user"]["username"], "kctl.root.set", target=pid,
                     ip=req.client_ip, detail={"root": root})
        return {"ok": True, "project_id": pid, "root": root,
                "kctl": kernelcli.find_kctl(pid),
                "note": ("已清除" if not root
                         else "已写入；kctl 调用会把它作为安装根注入")}

    # ================================================================== 简单操作（直连）
    @router.post("/api/kernels/{project_id}/service", auth="admin")
    def kernel_service(req: Request, project_id: str):
        """启动 / 停止 / 重启一个内核的服务单元——**直连执行，不开网页终端**。

        用户原话："我点击启动，感觉它直接调用了终端，这种简单操作就尽量给个提示就好，
        不要去终端。可以有个启动动画，但去终端是多此一举。"

        路由判定唯一入口在 `serviceops.decide_route()`：
          HY2 服务端 → `kctl server node start|stop|restart --name N`
          xray/mihomo/sing-box → `kctl service start|stop|restart`
          kctl 缺失/旧版 → PCC 执行器直调 `systemctl`（只启停单元，不改配置）

        返回三态：
          * 200 + `ok:true`            成功（带 unit / state / enabled / route / 耗时）
          * 500 `code=service_failed`  失败（detail 里带 `journal_tail` 原文，前端 toast
            的「查看日志」用它跳工作区日志 Tab）
          * 400 / 403                  参数不合法 / 非管理员（`auth="admin"` 框架把关）

        无论成败都写一条审计，并把 cores 快照刷成本次动作后的真实状态。
        """
        from . import serviceops
        from .util import bad_request

        body = req.json({}) or {}
        if not isinstance(body, dict):
            raise bad_request("body must be a JSON object")
        op = str(body.get("op") or "").strip()
        if op not in serviceops.OPS:
            raise bad_request(f"op 必须是 {'|'.join(serviceops.OPS)}")
        role = str(body.get("role") or "").strip() or "server"
        if role not in ("server", "client"):
            raise bad_request("role 必须是 server|client")
        # 部署角色边界（安全审计 B6）：此前这里只校验「登录用户是 admin」，
        # 不看本实例是 server 还是 client。实测 client 实例可以用 role="server"
        # 让 PCC 直接 `systemctl start xrayls.service`（返回 500 service_failed，
        # 说明命令确实已经下发）。启停服务必须按**本实例角色**落到能力表，
        # 且闸门要在查库之前生效（不泄露 project 是否存在）。
        role_mod.require_capability(
            "cores.client.control" if role == "client" else "cores.server.control")
        ctx.project_or_404(project_id)
        node = str(body.get("node") or "").strip()

        row = ctx.db.q1(
            "SELECT c.* FROM cores c JOIN hosts h ON h.id=c.host_id "
            "WHERE c.project_id=? AND c.role=? AND h.kind='local' "
            "AND (h.transport IS NULL OR h.transport='' OR h.transport='local') "
            "ORDER BY c.last_check DESC LIMIT 1",
            (project_id, role))
        unit = (to_dict(row).get("service_name") or "") if row is not None else ""
        if not node and "@" in unit:
            node = unit.split("@", 1)[1].rsplit(".", 1)[0]

        res = serviceops.run(project_id, role, op, node=node, unit=unit)
        serviceops.record(ctx, req, project_id, role, res)
        if not res["ok"]:
            raise ApiError(500, "service_failed",
                           res.get("message") or f"{project_id} {op} 失败",
                           res)
        return res

    @router.get("/api/system")
    def system(req: Request):
        import os
        import shutil
        du = shutil.disk_usage(CONFIG.data_dir)
        return {
            "server": {
                "version": __import__("pcc.version", fromlist=["build_info"]).build_info(),
                "bind": CONFIG.bind, "port": CONFIG.port,
                # 对外地址的**生效值**：设置页写的是 DB 里的 site.public_url，
                # 而 CONFIG.public_base_url 是启动时的环境变量。以前两个字段分别
                # 喂给「站点地址」卡（可编辑）和「控制中心」卡（只读 KV），
                # 于是同一个"对外地址"上下各显示一个、还经常不一样（用户反馈）。
                # 这里统一报生效值，并带上来源，UI 不再出现两个互相矛盾的数字。
                "public_base_url": _effective_public_url(ctx.db)[0],
                "public_url_source": _effective_public_url(ctx.db)[1],
                "data_dir": CONFIG.data_dir,
                "db_size": os.path.getsize(CONFIG.db_path) if os.path.exists(CONFIG.db_path) else 0,
                "disk_total": du.total, "disk_free": du.free,
                "uptime_hosts": int(ctx.db.scalar("SELECT COUNT(*) FROM hosts", (), 0) or 0),
                "manifests": [p.id for p in ctx.reg.projects()],
                "manifest_errors": ctx.reg.errors,
            },
            "counts": {
                "users": ctx.auth.user_count(),
                "hosts": int(ctx.db.scalar("SELECT COUNT(*) FROM hosts", (), 0) or 0),
                "nodes": int(ctx.db.scalar("SELECT COUNT(*) FROM nodes", (), 0) or 0),
                "shares": int(ctx.db.scalar("SELECT COUNT(*) FROM shares", (), 0) or 0),
                "tasks": int(ctx.db.scalar("SELECT COUNT(*) FROM tasks", (), 0) or 0),
            },
        }

    # ================================================================== 操作日志
    # 用户原话："在我们 PCC 面板做一个操作日志：我点了什么、它报了什么……
    # 你可以通过这个日志知道我做了什么。日志在面板上最好有个控制，以防存储爆满，
    # 比如 7 天一循环，我可以设置。"
    #
    # 读接口在返回前做一次**增量采集**（tasks/audit → oplog），所以"刚点完的动作"
    # 立刻能查到；采集时顺带按保留策略清理（有节流，不会每次请求都扫全表）。
    _RANGES = {"1h": 3600, "6h": 6 * 3600, "24h": 86400,
               "7d": 7 * 86400, "30d": 30 * 86400}

    def _since_from(req: Request):
        rng = (req.q("range") or "").strip().lower()
        if rng in _RANGES:
            return util.now() - _RANGES[rng]
        raw = req.q("since")
        if raw:
            try:
                return float(raw)
            except (TypeError, ValueError):
                raise bad_request("since 必须是 unix 时间戳（秒）")
        return None

    def _oplog_filters(req: Request) -> dict:
        return {
            # 来源：op（面板操作 = 任务 + 审计）/ install / update（install.sh 安装日志）
            # 实际落在 oplog.kind 上，映射集中在 oplog.SOURCE_KINDS，这里不再重复
            "source": (req.q("source") or "").strip(),
            "kernel": (req.q("kernel") or "").strip(),
            "action": (req.q("action") or "").strip(),
            "result": (req.q("result") or "").strip(),
            "actor": (req.q("actor") or "").strip(),
            "q": (req.q("q") or "").strip(),
            "since": _since_from(req),
            "until": None,
        }

    @router.get("/api/oplog")
    def oplog_list(req: Request):
        """操作日志查询：内核/动作/结果/时间筛选 + 用户名搜索 + 分页。"""
        oplog.start_worker(ctx.db)          # 懒启动后台清理线程（幂等）
        sync = oplog.sync_and_prune(ctx.db)
        payload = oplog.query(ctx.db, limit=req.q_int("limit", 100),
                              offset=req.q_int("offset", 0),
                              **_oplog_filters(req))
        payload["synced"] = sync
        payload["role"] = role_mod.current()
        return payload

    @router.get("/api/oplog/export", auth="admin")
    def oplog_export(req: Request):
        """导出近 N 条（CSV / JSON）。内容与页面同源，已脱敏。"""
        fmt = (req.q("format") or "csv").strip().lower()
        limit = req.q_int("limit", 2000)
        oplog.sync(ctx.db)
        bundle = oplog.export_text(ctx.db, fmt, limit=limit, **_oplog_filters(req))
        ctx.db.audit(req.ctx["user"]["username"], "oplog.export",
                     target=fmt, ip=req.client_ip,
                     detail={"format": fmt, "count": bundle.get("count"),
                             "limit": limit})
        return Response(
            status=200, body=bundle["text"], content_type=bundle["content_type"],
            headers=[
                ("Content-Disposition", f'attachment; filename="{bundle["filename"]}"'),
                ("Cache-Control", "no-store"),
            ])

    @router.get("/api/oplog/stats")
    def oplog_stats(req: Request):
        """当前占用 / 估算（设置页显示"占了多少、上限多少、还能装多少"）。"""
        return oplog.stats(ctx.db)

    @router.get("/api/oplog/settings")
    def oplog_get_settings(req: Request):
        return {"settings": oplog.settings(ctx.db), "stats": oplog.stats(ctx.db),
                "labels": {"retention": {0: "永久"}, "results": oplog.RESULT_LABEL}}

    @router.put("/api/oplog/settings")
    def oplog_put_settings(req: Request):
        """保留策略：保留天数 / 最大行数 / 错误日志单独保留更久（仅管理员）。"""
        ctx.auth.require_admin(req)
        ctx.auth.check_csrf(req)
        body = req.json()
        saved = oplog.save_settings(ctx.db, body or {})
        ctx.db.audit(req.ctx["user"]["username"], "oplog.settings.update",
                     ip=req.client_ip, detail=saved.get("saved"))
        return {"ok": True, **saved, "stats": oplog.stats(ctx.db)}

    @router.post("/api/oplog/prune")
    def oplog_prune(req: Request):
        """手动清理（先 dry_run 预览再真清；仅管理员）。"""
        ctx.auth.require_admin(req)
        ctx.auth.check_csrf(req)
        body = req.json() or {}
        dry = bool(body.get("dry_run", True))
        result = oplog.prune(ctx.db, dry_run=dry, force=True)
        if not dry:
            ctx.db.audit(req.ctx["user"]["username"], "oplog.prune",
                         ip=req.client_ip,
                         detail={k: result.get(k) for k in
                                 ("by_age", "by_error_age", "by_cap", "remaining")})
        result["stats"] = oplog.stats(ctx.db)
        return result

    # ================================================================== 安装日志（只读）
    # 用户问题："从我们安装开始就有那个日志吗？还是说我要进到 WEB 界面才会有？"
    # 这两条接口读的是 install.sh 写在 $DATA/logs/install-*.log 的文件本身
    # （装完的摘要同时已并进 oplog，可按 source=install|update 筛），所以
    # 即使 oplog 行被保留策略清掉、或服务是刚装的，历史安装日志仍然查得到。
    @router.get("/api/oplog/install-logs")
    def oplog_install_logs(req: Request):
        """历史安装/更新日志：文件列表 + 摘要（默认 50，上限 200）。"""
        payload = oplog.list_install_logs(
            limit=req.q_int("limit", oplog.INSTALL_LOG_LIST_DEFAULT))
        payload["role"] = role_mod.current()
        payload["labels"] = {
            "results": oplog.INSTALL_RESULT_LABEL,
            "modes": {"install": "安装", "update": "更新"},
        }
        return payload

    @router.get("/api/oplog/install-logs/{log_id}")
    def oplog_install_log_detail(req: Request, log_id: str):
        """某一份安装日志的原文（单次上限 1 MiB，超出标注截断；内容已脱敏）。"""
        payload = oplog.read_install_log(log_id)
        ctx.db.audit(req.ctx["user"]["username"], "oplog.install_log.read",
                     target=payload.get("name") or log_id, ip=req.client_ip,
                     detail={"bytes": payload.get("bytes"),
                             "truncated": payload.get("truncated")})
        return payload

    # ================================================================== 内核日志
    # 用户问题："我这几个内核它们都有日志吗？就是连接的日志。我们对这个日志有操作，
    # 比如清空等等。" → 先只读盘点（来源/大小/轮转/能否清空），再给读/下载/清空。
    # 清空是**危险动作**：admin 门控 + 后端强制二次确认 + 审计，一条都不能省。
    @router.get("/api/kernels/logs")
    def kernellogs_inventory(req: Request):
        """四内核 × 日志来源 / 大小 / 轮转 / 能否清空（只读盘点）。"""
        payload = oplog.kernel_log_view(ctx.db)
        payload["role"] = role_mod.current()
        payload["vacuum"] = oplog.vacuum_preview()
        return payload

    # 注意：/vacuum-preview 必须注册在 /{kernel} 之前，否则会被当成内核名匹配掉。
    @router.get("/api/kernels/logs/vacuum-preview")
    def kernellogs_vacuum_preview(req: Request):
        """journald 全局 vacuum 的只读预览（命令 + 影响面）。PCC 不执行。"""
        return oplog.vacuum_preview()

    @router.get("/api/kernels/logs/{kernel}")
    def kernellogs_tail(req: Request, kernel: str):
        """读某内核某来源的最近 N 行（默认 200，上限 2000）。"""
        return oplog.kernel_log_tail(ctx.db, kernel,
                                     source_id=(req.q("source") or "").strip(),
                                     lines=req.q_int("lines", 200))

    @router.get("/api/kernels/logs/{kernel}/download")
    def kernellogs_download(req: Request, kernel: str):
        """下载日志文本（单次上限 1 MiB，超了明确标注截断）。"""
        bundle = oplog.kernel_log_download(
            ctx.db, kernel, source_id=(req.q("source") or "").strip(),
            lines=req.q_int("lines", 2000))
        ctx.db.audit(req.ctx["user"]["username"], "kernellog.download",
                     target=f"{kernel}:{(bundle.get('source') or {}).get('id', '')}",
                     ip=req.client_ip,
                     detail={"bytes": bundle.get("bytes"),
                             "truncated": bundle.get("truncated")})
        return Response(
            status=200, body=bundle["text"], content_type=bundle["content_type"],
            headers=[
                ("Content-Disposition", f'attachment; filename="{bundle["filename"]}"'),
                ("Cache-Control", "no-store"),
            ])

    @router.post("/api/kernels/logs/{kernel}/clear")
    def kernellogs_clear(req: Request, kernel: str):
        """清空某内核的一条日志来源（危险；admin + 二次确认 + 审计）。

        文件日志：先备份再 truncate，只影响这个文件。
        journal 日志：**物理清空做不到**（journald 不能按单元 vacuum），
        只做视图级清空（记 cleared_at），响应里如实说明并给正确做法。
        """
        ctx.auth.require_admin(req)
        ctx.auth.check_csrf(req)
        body = req.json() or {}
        result = oplog.clear_log_source(
            ctx.db, kernel,
            source_id=(body.get("source") or "").strip(),
            actor=req.ctx["user"]["username"],
            confirm=str(body.get("confirm") or ""),
            dry_run=bool(body.get("dry_run", False)),
            backup=bool(body.get("backup", True)),
            ip=req.client_ip,
        )
        return result

    # ================================================================== 局域网入口
    @router.get("/api/kernels/lan")
    def kernels_lan(req: Request):
        """四内核的局域网接入入口（只读）。

        客户端页面用；服务端角色也能读（同一份代码，展示本机内核监听），
        但 `applicable=false` 说明这不是服务端该关心的东西。
        端口来源优先级：真实监听（ss）> 配置文件兜底 > 未安装。
        """
        view = lan.view()
        view["role"] = role_mod.current()
        view["applicable"] = role_mod.is_client()
        if not role_mod.is_client():
            # 服务端角色上这些端口是**对外协议服务口**（RN 实测 mihomo/xray 监听
            # 0.0.0.0:260xx/298xx…），把它们当成"给局域网设备填的代理地址"会误导人。
            # 如实说"这一屏不适用"，而不是列一堆莫名其妙的端口。
            view["entries"] = []
            view["note"] = (
                "局域网入口是**客户端**的事：它是给局域网里的手机/电视填的 socks/http 地址。"
                "服务端角色只负责对外协议端口，这里不显示（显示出来会被误当成代理地址）。")
        else:
            view["note"] = "端口优先来自真实监听（ss -lntp），配置文件只作兜底"
        return view


# --------------------------------------------------------------------------- helpers
def _require_capability(cap: str) -> None:
    """破坏性/角色专属操作的能力闸门（与 dispatch 用同一张表）。

    实现在 role.require_capability —— 多个 api 模块共用同一份闸门语义。
    """
    role_mod.require_capability(cap)


def _core_public(row, reg=None) -> dict:
    d = to_dict(row)
    # 组件分类：真源在清单（`project.category`），这里只转述。不传 reg 时按
    # categories.FALLBACK_BY_PROJECT 兜底（单测直接喂一行也能判对）。
    row_cat = categories.of_project(reg, d.get("project_id"))
    d["category"] = row_cat
    d["category_label"] = categories.label(row_cat)
    d["installed"] = bool(d.get("installed"))
    d["config_valid"] = (None if d.get("config_valid") is None
                         else bool(d.get("config_valid")))
    # 开机自启：三态（已启用 / 未启用 / 本机判不了），不要压成 bool 丢信息
    d["enabled"] = None if d.get("enabled") is None else bool(d.get("enabled"))
    # 「内核版本」的**显示口径**收在这里，别让每个前端各自拼：
    #   engine_version（内核二进制，如 `v2.12.3`）优先；没有才退回 project_version。
    # 两个原始字段都保留（原样），这样"项目版本 vs 内核版本"要分辨时还有据可查；
    # `version` 只取版本号本体（xray 的 `Xray 26.3.27 (…) d2758a0 …` → `26.3.27`），
    # 四个内核的口径因此一致。
    raw_version = d.get("engine_version") or d.get("project_version") or ""
    d["version"] = readers.short_version(raw_version) or None
    return d


def _action_for(ctx: Ctx, project_id: str | None, role: str | None, action_id: str):
    if not project_id:
        return None
    proj = ctx.reg.project(project_id)
    if proj is None:
        return None
    act = proj.action(action_id)
    if act is None:
        return None
    if role and act.role not in ("any", role):
        return None
    return act


#: 删节点族对外**稳定的确认令牌**。
#:
#: 前端只发这一个（不写死 'DELETE'）；后端按"同族"接受它或具体动作 id。
#: 这样非交互入口哪天从 `node.delete` 换成 `node.delete.machine`，前后端契约
#: 不用跟着改 —— 用户视角走查 P0：`confirm:'DELETE'` vs `confirm=='node.delete'`
#: 永远对不上，删除 100% 428。
NODE_DELETE_CONFIRM = "node.delete"

#: hysteria2 的**旁路删除**：清单里只有 pty `node.delete`（kctl 也没有
#: `server.node.remove`），但 hy2 自己的 `POST /api/client/hysteria2/node/delete`
#: （实现是 `hy2.node_delete` → `kctl server node delete --name N`）本来就是
#: 非交互入口。它不是清单动作，所以不进任务队列；审计用这个 action_id 单独记。
NODE_DELETE_HY2_ACTION = "node.delete.hy2"

#: hy2 旁路回执里的 backend 标记（与任务队列里的 kctl 入口区分）。
HY2_DELETE_BACKEND = "hy2-client-api"

#: 没有非交互删除入口时的**用户能看懂**的一句话。
#: 说清"哪里不行、去哪能做"，不出现 pty / exec.kind / kctl 这类内部词。
#:
#: 说明（2026-12-11 审计 P0-1/P0-3）：括号里保留"缺 conf/node.sh"是**历史口径的
#: 兼容**（xray 的 409 文案一直这么写，前端与测试都按它断言）；真实缺失由调用方
#: 追加的"自检："结论说清 —— mihomo 缺的是 `src/` 而不是 `conf/node.sh`，只信
#: 这一句会误判。按钮文案统一用 `NATIVE_DELETE_LABEL`（打开原生菜单删除（需终端））。
NODE_DELETE_NO_ENTRY = ("该内核没有非交互删除入口（缺 conf/node.sh），这里删不了："
                        "请改用「打开原生菜单删除（需终端）」在控制台里执行")

#: 不带括号的版本（给"原因已经足够具体"的调用方用，避免两句话互相打架）。
NODE_DELETE_NO_ENTRY_WITHOUT_NAME = ("该内核没有非交互删除入口，这里删不了："
                                     "请改用「打开原生菜单删除（需终端）」在控制台里执行")


def _node_delete_family(proj, role: str | None):
    """删节点族的候选动作，**非交互优先**。

    背景（用户视角走查 RN 2026-12-10）：`node.delete` 在 mihomo / sing-box 的
    清单里是 pty 菜单，`node.delete.machine` 才是能进任务队列的非交互入口。
    按 id 精确取 `node.delete` 会把任务派给一个必然失败的 pty 动作
    （failed：`动作需要交互式终端…`）。所以这里按
    "同族 → 非 pty → 精确 id / `.machine` 优先"排，pty 只当"不可用"的证据，
    **永远不返回给任务队列**。

    返回 `(非交互候选列表, 是否存在 pty 入口)`。
    """
    if proj is None:
        return [], False
    acts = [a for a in proj.actions()
            if a.id == NODE_DELETE_CONFIRM or a.id.startswith(NODE_DELETE_CONFIRM + ".")]
    if role:
        acts = [a for a in acts if a.role in ("any", role)]

    def _is_pty(a) -> bool:
        return str((getattr(a, "exec", {}) or {}).get("kind") or "") == "pty"

    has_pty = any(_is_pty(a) for a in acts)
    usable = [a for a in acts if not _is_pty(a)]

    def _rank(a) -> tuple[int, str]:
        if a.id == NODE_DELETE_CONFIRM:
            return (0, a.id)
        if a.id.endswith(".machine"):
            return (1, a.id)
        return (2, a.id)

    return sorted(usable, key=_rank), has_pty


def _pick_node_delete(ctx: Ctx, project_id: str | None, role: str | None):
    """挑一个**非交互且能力满足**的删节点动作；挑不到返回 `(None, 人话原因)`。

    能力仍然由内核自己的能力表回答（`server.node.remove`），PCC 不按内核名
    写死；缺入口时**不创建任务**（用户视角走查 P0：以前会建一个必然 failed 的任务）。
    """
    proj = ctx.reg.project(project_id) if project_id else None
    candidates, has_pty = _node_delete_family(proj, role)
    reasons: list[str] = []
    for act in candidates:
        cap = str(getattr(act, "requires_capability", "") or "").strip()
        ok, why = actions_mod.capability_gate(project_id or "", cap)
        if ok:
            return act, ""
        text = actions_mod.capability_reason_text(project_id or "", cap, why)
        if text not in reasons:
            reasons.append(text)
    if reasons:
        return None, "；".join(reasons)
    if has_pty:
        return None, "清单里只登记了交互式菜单入口，任务队列跑不了"
    return None, "清单里没有登记删节点动作"


def _native_delete_action(ctx: Ctx, project_id: str | None, role: str | None):
    """该内核在网页终端里**真的存在**的 pty 删节点动作（没有返回 None）。

    审计 ❌-2 的修法：sing-box 的 kctl 根本没有 `server node remove`，原生删除
    入口是菜单里的 `conf/vless.sh del`（本安装连 conf/ 都没有）。PCC 不再假装有
    非交互删除，而是把按钮改成「打开原生菜单删除（需终端）」—— 按清单里登记的
    pty 动作走控制台，不建必然失败的任务。
    """
    proj = ctx.reg.project(project_id) if project_id else None
    if proj is None:
        return None
    for act in proj.actions():
        if not str(act.id or "").startswith(NODE_DELETE_CONFIRM):
            continue
        if role and act.role not in ("any", role):
            continue
        if str((getattr(act, "exec", {}) or {}).get("kind") or "") == "pty":
            return act
    return None


#: 原生菜单删除按钮的文案（后端与前端共用这一句，避免两处漂移）
NATIVE_DELETE_LABEL = "打开原生菜单删除（需终端）"


def node_delete_view(ctx: Ctx, project_id: str | None, role: str | None,
                     name: str = "") -> dict:
    """**一个节点现在到底能不能在这里删** + 不能删时该去哪。

    三态（前端按它决定按钮，而不是按内核名猜）：

      * `available=True`  —— 有非交互入口且能力/文件自检通过，点删除会建任务；
      * `available=False` + `native` —— 没有非交互入口，但有原生菜单可删；
      * `available=False` + 无 `native` —— 两条路都没有，如实说原因。

    `name` 给定时额外做**按节点**的文件判据（mihomo 的删除脚本按协议不同）。
    """
    pid = str(project_id or "")
    native_act = _native_delete_action(ctx, pid, role)
    native = ({"action_id": native_act.id, "label": NATIVE_DELETE_LABEL,
               "title": native_act.title}
              if native_act is not None else None)
    out = {"available": False, "reason": "", "native": native,
           "backend": "task", "preflight": None}
    # hysteria2：清单里只有 pty，但它有自己的非交互旁路（kctl server node.delete）
    if pid == "hysteria2":
        ok, why = _hy2_delete_availability()
        if ok:
            return {**out, "available": True, "backend": HY2_DELETE_BACKEND}
        act, reason = _pick_node_delete(ctx, pid, role)
        if act is not None:
            return {**out, "available": True}
        out["reason"] = (NODE_DELETE_NO_ENTRY_WITHOUT_NAME
                         + (f"（{why or reason}）" if (why or reason) else ""))
        return out
    act, why = _pick_node_delete(ctx, pid, role)
    if act is None:
        out["reason"] = NODE_DELETE_NO_ENTRY_WITHOUT_NAME + (f"（{why}）" if why else "")
        return out
    # 派发前的真命令 / 文件自检：能力表说 supported ≠ 现在删得掉（审计 ❌-1）。
    verdict = {}
    try:
        from . import preflight
        if preflight.has_kctl(pid):
            verdict = preflight.check(pid, "server.node.remove", name=name, probe=False)
        else:
            verdict = {"usable": True, "reason": ""}   # 没有 kctl：能力闸门已经拦了
    except Exception as e:  # noqa: BLE001 —— 自检异常按不可用处理（宁可不派）
        verdict = {"usable": False, "reason": f"自检异常：{type(e).__name__}: {e}"}
    out["preflight"] = {"usable": bool(verdict.get("usable")),
                        "reason": str(verdict.get("reason") or ""),
                        "checked": verdict.get("checked") or []}
    if not verdict.get("usable"):
        out["reason"] = (NODE_DELETE_NO_ENTRY_WITHOUT_NAME
                         + (f"（{verdict.get('reason')}）"
                            if verdict.get("reason") else ""))
        return out
    out["available"] = True
    return out


def _hy2_delete_availability() -> tuple[bool, str]:
    """hysteria2 的旁路删除现在能不能用；不能就回一句人话原因。

    判据只有两条，都是"真实可用性"而不是猜：

      1. 这台机器上真的有 hy2 的 `kctl.sh`（`kernelcli.find_kctl`）；
      2. 那份 kctl 的能力表声明了 `server.node.delete`（hy2 旁路的唯一写路径
         就是它）。读不到能力表按"不可用"处理，绝不假装删掉。

    `server.node.remove`（清单里 pty 动作用的能力）**不是**这条旁路的判据：
    它正是 hy2 没有的那条 kctl 命令，拿它判会永远判死。
    """
    from . import hy2, kernelcli
    if not kernelcli.find_kctl(hy2.KERNEL):
        return False, ("这台机器上找不到 Hysteria2 的 kctl.sh"
                       "（内核未安装或装在非标准目录）")
    try:
        avail = hy2.node_ops_availability()
    except Exception as e:                       # noqa: BLE001 —— 读不到就如实说
        return False, f"读取 Hysteria2 能力表失败：{type(e).__name__}: {e}"
    item = (avail.get("actions") or {}).get("delete") or {}
    if not item.get("supported"):
        return False, str(item.get("reason") or "kctl.sh 没有声明 server.node.delete")
    return True, ""


def _dispatch_hy2_delete(ctx: Ctx, req: Request, host_id: str, role: str,
                         group: list[dict], confirm, user: str) -> dict:
    """hysteria2 的删除改走它自己的旁路端点（**同步**，不建任务）。

    为什么同步：hy2 的 `POST /api/client/hysteria2/node/delete` 本来就是一次
    HTTP 调用就出结果（内核先备份再删）。塞进任务队列反而要多一条清单里不存在
    的动作 id。护栏不因此减少：admin 由路由保证，这里再按角色能力闸一次，
    确认令牌仍然只认 `node.delete`（或本条旁路的 action_id），审计单独记
    `node.delete.hy2`。

    返回 `{available, reason, deleted, dispatched, skipped}`；
    `available=False` 时调用方仍要按"没有非交互入口"如实 409。
    """
    from . import hy2
    ok, why = _hy2_delete_availability()
    out: dict = {"available": ok, "reason": why, "deleted": 0,
                 "dispatched": [], "skipped": []}
    if not ok:
        return out
    # 旁路走的是 PCC 自己的端点：角色闸门与确认令牌一个都不能少。
    role_mod.require_capability("nodes.manage")
    if str(confirm or "") not in (NODE_DELETE_CONFIRM, NODE_DELETE_HY2_ACTION):
        raise ApiError(
            428, "confirmation_required",
            f"删除是不可逆操作：将从 hysteria2 {role} 删除 {len(group)} 个节点，"
            f"请再确认一次（confirm='{NODE_DELETE_CONFIRM}'）。",
            {"count": len(group), "action_id": NODE_DELETE_HY2_ACTION,
             "confirm": NODE_DELETE_CONFIRM})
    _host = ctx.db.q1("SELECT * FROM hosts WHERE id=?", (host_id,))
    _host_exec = to_dict(_host) if _host else {}
    _allowed, _why = selfhost.execution_supported(_host_exec)
    if not _allowed:
        out["skipped"].append({"project_id": hy2.KERNEL, "role": role,
                               "code": "remote_execution_unsupported",
                               "reason": _why})
        return out
    reachable, reach_why = util.host_reachable(_host_exec)
    if not reachable:
        out["skipped"].append({"project_id": hy2.KERNEL, "role": role,
                               "code": "host_unreachable",
                               "reason": reach_why})
        return out

    names: list[str] = []
    deleted: list[dict] = []
    for node in group:
        name, source = nodename.dispatch_name(node)
        if not name:
            out["skipped"].append({
                "project_id": hy2.KERNEL, "role": role, "node_id": node.get("id"),
                "code": "no_node_name",
                "reason": f"节点 {node.get('id')} 没有名字，hy2 删不了"})
            continue
        # 参数按 hy2 自己的契约校验（小写、NODE_NAME_RE、保留名 default），
        # 与 `POST /api/client/hysteria2/node/delete` 同一份实现，不另抄一套。
        values, errors = hy2.validate_node_delete({"node": name, "confirm": "DELETE"})
        if errors:
            out["skipped"].append({
                "project_id": hy2.KERNEL, "role": role, "node_id": node.get("id"),
                "name": name, "code": "hy2_invalid_node",
                "reason": "；".join(errors)})
            continue
        name = values["node"]
        try:
            result = hy2.node_delete(values)
        except Exception as e:                   # noqa: BLE001 —— 单节点失败不牵连其它
            out["skipped"].append({
                "project_id": hy2.KERNEL, "role": role, "node_id": node.get("id"),
                "name": name, "code": "hy2_delete_failed",
                "reason": f"hy2 旁路删除失败：{getattr(e, 'message', '') or e}"})
            continue
        names.append(name)
        out["deleted"] += 1
        # 回执字段按契约只放这四个；内核回执里的 removed/backup 进审计详情。
        out["dispatched"].append({
            "node_id": node.get("id"), "name": name, "source": source,
            "backend": HY2_DELETE_BACKEND})
        deleted.append({"name": name, "removed": bool(result.get("removed")),
                        "backup": str(result.get("backup") or "")})
    if names:
        ctx.db.audit(user, f"node.delete:{hy2.KERNEL}:{role}",
                     target=host_id, ip=req.client_ip,
                     detail={"nodes": names, "task_ids": [],
                             "action_id": NODE_DELETE_HY2_ACTION,
                             "backend": HY2_DELETE_BACKEND,
                             "deleted": deleted,
                             "dispatched": out["dispatched"]})
    return out


def _dispatch_node_delete(ctx: Ctx, req: Request, nodes: list[dict], confirm) -> dict:
    """Delete nodes by calling each project's own **non-interactive** entrypoint.

    两条硬规则（都是用户视角走查里踩出来的）：

      1. **永远不把 pty 动作塞进任务队列**：优先同族的非交互动作
         （`node.delete.machine`）；没有就 409 说清"去哪删"，不建必然失败的任务。
      2. `node.delete.machine` 一次只删一个（`--name <tag>`），所以按节点
         建任务；每个节点的成功/失败互不牵连，任务标题用中文。

    名字归一化（RN 2026-12-10，最终验证 B3，P0）：传下去的 `name` 必须是**内核认的
    tag**，不能是 xray 的片段文件名。口径收在 `nodename.dispatch_name`：
    `name`/`tag` 优先，其次 `node_key` 去扩展名，最后才是 `node_key` 原值。
    实际派发的名字同时写进任务日志与回执，出了问题一眼能看见。
    """
    grouped: dict[tuple, list[dict]] = {}
    for n in nodes:
        grouped.setdefault((n["host_id"], n["project_id"], n["role"]), []).append(n)

    user = req.ctx["user"]["username"]
    task_ids: list[str] = []
    skipped: list[dict] = []
    dispatched: list[dict] = []
    hy2_deleted = 0
    #: 走"无任务"分支（hy2 旁路，同步直连内核 API）却真的删成功的行。
    #: 这些行**不会**有任务终态来触发 `post_action`，必须在这里自己收尾，
    #: 否则 DB 留下幽灵行，用户要手动 scan 才能看到少一行（A4/C11 ❌-3）。
    synced: list[tuple[str, list[dict]]] = []
    for (host_id, project_id, role), group in grouped.items():
        _host_row = ctx.db.q1("SELECT * FROM hosts WHERE id=?", (host_id,))
        _host_exec = to_dict(_host_row) if _host_row else {}
        _allowed, _why = selfhost.execution_supported(_host_exec)
        if not _allowed:
            skipped.append({"project_id": project_id, "role": role,
                            "code": "remote_execution_unsupported",
                            "reason": _why})
            continue
        act, why = _pick_node_delete(ctx, project_id, role)
        if act is None and project_id == "hysteria2":
            # hy2 只有 pty 菜单，但它有自己的非交互旁路：改走那条。
            hy2_out = _dispatch_hy2_delete(ctx, req, host_id, role, group,
                                           confirm, user)
            if hy2_out["available"]:
                skipped.extend(hy2_out["skipped"])
                dispatched.extend(hy2_out["dispatched"])
                hy2_deleted += int(hy2_out["deleted"])
                if int(hy2_out["deleted"]):
                    synced.append((host_id, [
                        d for d in hy2_out["dispatched"] if d.get("node_id")]))
                continue
            # 旁路也不可用（未安装 / 旧 kctl 没有 server.node.delete）：
            # 仍然如实 409，并把旁路的原因一并说清。
            why = ((why + "；") if why else "") + "hy2 旁路不可用：" + hy2_out["reason"]
        if act is None:
            skipped.append({"project_id": project_id, "role": role,
                            "code": "no_machine_entry",
                            "reason": NODE_DELETE_NO_ENTRY + (f"（{why}）" if why else "")})
            continue
        _host = ctx.db.q1("SELECT * FROM hosts WHERE id=?", (host_id,))
        _ok, _why = util.host_reachable(to_dict(_host) if _host else {})
        if not _ok:
            skipped.append({"project_id": project_id, "role": role,
                            "reason": _why})
            continue
        # 高风险操作要显式确认：认**族令牌**或具体动作 id（前端只发前者）
        if act.requires_confirm and str(confirm or "") not in (NODE_DELETE_CONFIRM,
                                                               act.id):
            raise ApiError(
                428, "confirmation_required",
                f"删除是不可逆操作：将从 {project_id} {role} 删除 {len(group)} 个节点，"
                f"请再确认一次（confirm='{NODE_DELETE_CONFIRM}'）。",
                {"count": len(group), "action_id": act.id,
                 "confirm": NODE_DELETE_CONFIRM})
        names: list[str] = []
        # 派发前的"真命令自检"（审计 P0-1）：每个内核只跑一次 `kctl version --json`
        # + 重读能力表（不吃 30s 缓存），再对每个节点做**按节点**的文件判据。
        # 自检不过 → 不建任务（以前是"先派任务再失败"）。
        from . import preflight as _pf
        pf_base: dict = {}
        for node in group:
            # 内核只认 tag：xray 的 node_key 是片段文件名（`x-….json`），必须归一化。
            name, source = nodename.dispatch_name(node)
            if not name:
                skipped.append({"project_id": project_id, "role": role,
                                "reason": f"节点 {node.get('id')} 没有片段名，内核删不了"})
                continue
            if project_id not in pf_base:
                pf_base[project_id] = (
                    _pf.check(project_id, "server.node.remove", probe=True, refresh=True)
                    if _pf.has_kctl(project_id)
                    else {"usable": True, "reason": ""})   # 没有 kctl：能力闸门已拦
            verdict = pf_base[project_id]
            if verdict.get("usable") and _pf.has_kctl(project_id):
                verdict = _pf.check(project_id, "server.node.remove", name=name)
            if not verdict.get("usable"):
                skipped.append({
                    "project_id": project_id, "role": role,
                    "node_id": node.get("id"), "name": name,
                    "code": "preflight_failed",
                    "reason": (NODE_DELETE_NO_ENTRY + "；自检："
                               + str(verdict.get("reason") or "不可用")),
                    "checked": verdict.get("checked") or []})
                continue
            names.append(name)
            dispatched.append({"node_id": node.get("id"), "name": name,
                               "source": source,
                               "node_key": node.get("node_key")})
            # 非交互删节点动作的参数是 `name`（一次一个）
            tid = ctx.hub.create_task(
                act.id, host_id, project_id, role, {"name": name},
                title=f"删除节点 {name}（{project_id} {role}）",
                created_by=user)
            task_ids.append(tid)
            # 打印**实际派发**的名字：以后再遇到"传 tag 还是传文件名"一眼可辨。
            ctx.hub.append_logs(tid, [{
                "stream": "meta",
                "line": f"派发删除 name={name!r}（来源：{source}；"
                        f"node_key={str(node.get('node_key') or '')!r}）"}])
        if names:
            ctx.db.audit(user, f"node.delete:{project_id}:{role}",
                         target=host_id, ip=req.client_ip,
                         detail={"nodes": names, "task_ids": task_ids[-len(names):],
                                 "action_id": act.id, "dispatched": dispatched})
    # ---- 无任务分支的收尾（A4/C11 ❌-3）：任务式删除由 `post_action` 在终态后
    # 清幽灵行 + 自动清点；hy2 旁路是**同步**直连内核 API、不建任务，所以这里必须
    # 自己补一次同样的收尾 —— `inventory.scan_host` 会按本次真正枚举到的节点
    # 对齐 `nodes` 表（内核侧已删的行随之消失），并广播 `inventory` 事件让前端重拉。
    # 不做这一步，内核侧删了、DB 仍留着那一行，用户得手动 scan 才看到少一行。
    rescan_info: dict = {}
    for host_id, _rows in synced:
        _h = ctx.db.q1("SELECT * FROM hosts WHERE id=?", (host_id,))
        if _h is None:
            continue
        from .db import to_dict as _to_dict
        try:
            from . import post_action as _pa
            out = _pa.rescan(ctx, _to_dict(_h))
            rescan_info[host_id] = {"ok": bool(out.get("ok")),
                                    "counts": out.get("counts") or {},
                                    "reason": out.get("reason") or ""}
        except Exception as e:               # noqa: BLE001 —— 收尾失败不改删除结论
            rescan_info[host_id] = {"ok": False, "reason": f"{type(e).__name__}: {e}"}
    if not task_ids and not hy2_deleted and skipped:
        # 一条都派不出去：用 409 把"为什么"写清楚（前端据此显示人话，不建空任务）
        first = skipped[0]
        raise ApiError(409, "not_supported",
                       str(first.get("reason") or NODE_DELETE_NO_ENTRY),
                       {"skipped": skipped})
    return {"ok": True, "task_ids": task_ids, "skipped": skipped,
            "count": len(nodes), "dispatched": dispatched,
            # 无任务分支的收尾结果（任务式分支为空 —— 那边的收尾在任务终态跑）
            "rescan": rescan_info}
