"""Projects, dashboard, cores, nodes, shares, backups, diagnostics."""
from __future__ import annotations

from . import util
from .config import CONFIG
from .context import Ctx
from .db import to_dict
from .util import ApiError, bad_request, conflict, forbidden, not_found
from .web import Request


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
        hosts = ctx.db.q("SELECT * FROM hosts ORDER BY name COLLATE NOCASE")
        host_out = []
        alerts = []
        for h in hosts:
            hid = h["id"]
            online, _why = util.host_reachable(h)
            m = ctx.db.q1("SELECT * FROM metrics WHERE host_id=? ORDER BY ts DESC LIMIT 1", (hid,))
            cores = ctx.db.q("SELECT * FROM cores WHERE host_id=?", (hid,))
            host_out.append({
                "id": hid, "name": h["name"], "kind": h["kind"], "enabled": bool(h["enabled"]),
                "online": online, "os": h["os"], "arch": h["arch"],
                "address": h["address"], "ipv4": h["ipv4"], "ipv6": h["ipv6"],
                "metrics": to_dict(m) if m else None,
                "cores": [_core_public(c) for c in cores],
                "node_total": int(ctx.db.scalar(
                    "SELECT COUNT(*) FROM nodes WHERE host_id=?", (hid,), 0) or 0),
            })
            if not online:
                alerts.append({"level": "critical", "kind": "agent_offline", "host_id": hid,
                               "host": h["name"],
                               "message": f"Agent on {h['name']} is offline; "
                                          f"values shown are the last known state."})
            if m:
                if (m["disk"] or 0) >= 90:
                    alerts.append({"level": "critical", "kind": "disk", "host_id": hid,
                                   "host": h["name"], "message": f"Disk usage {m['disk']:.0f}%"})
                elif (m["disk"] or 0) >= 80:
                    alerts.append({"level": "warning", "kind": "disk", "host_id": hid,
                                   "host": h["name"], "message": f"Disk usage {m['disk']:.0f}%"})
                if (m["mem"] or 0) >= 92:
                    alerts.append({"level": "warning", "kind": "memory", "host_id": hid,
                                   "host": h["name"], "message": f"Memory usage {m['mem']:.0f}%"})
                if (m["cpu"] or 0) >= 95:
                    alerts.append({"level": "warning", "kind": "cpu", "host_id": hid,
                                   "host": h["name"], "message": f"CPU usage {m['cpu']:.0f}%"})
            for c in cores:
                if not c["installed"]:
                    continue
                st = (c["service_status"] or "").lower()
                if st and st not in ("active", "running", "enabled", "n/a", "-"):
                    alerts.append({
                        "level": "critical" if st in ("failed", "inactive", "dead") else "warning",
                        "kind": "service", "host_id": hid, "host": h["name"],
                        "project_id": c["project_id"], "role": c["role"],
                        "message": f"{c['project_id']} {c['role']} service is {st}",
                    })
                if c["config_valid"] == 0:
                    alerts.append({"level": "critical", "kind": "config", "host_id": hid,
                                   "host": h["name"], "project_id": c["project_id"],
                                   "role": c["role"],
                                   "message": f"{c['project_id']} {c['role']} config "
                                              f"failed validation"})
                if c["last_error"]:
                    alerts.append({"level": "warning", "kind": "adapter", "host_id": hid,
                                   "host": h["name"], "project_id": c["project_id"],
                                   "role": c["role"], "message": c["last_error"][:300]})

        # share service health is derived from the mirrored index + agent reports
        share_hosts = ctx.db.q("SELECT DISTINCT host_id FROM shares")
        share_summary = {
            "total": int(ctx.db.scalar("SELECT COUNT(*) FROM shares", (), 0) or 0),
            "active": int(ctx.db.scalar("SELECT COUNT(*) FROM shares WHERE state='active'",
                                        (), 0) or 0),
            "disabled": int(ctx.db.scalar("SELECT COUNT(*) FROM shares WHERE state<>'active'",
                                          (), 0) or 0),
            "hosts": len(share_hosts),
        }

        running = ctx.db.q(
            "SELECT t.*, h.name AS host_name FROM tasks t LEFT JOIN hosts h ON h.id=t.host_id "
            "WHERE t.state IN ('queued','dispatched','running') ORDER BY t.created_at DESC")
        recent = ctx.db.q(
            "SELECT t.*, h.name AS host_name FROM tasks t LEFT JOIN hosts h ON h.id=t.host_id "
            "WHERE t.state NOT IN ('queued','dispatched','running') "
            "ORDER BY t.ended_at DESC LIMIT 8")

        kernels = [p for p in ctx.reg.projects() if p.kind == "kernel"]
        services = [p for p in ctx.reg.projects() if p.kind == "service"]
        kernel_ids = tuple(p.id for p in kernels) or ("",)
        ph = ",".join("?" for _ in kernel_ids)
        totals = {
            "hosts": len(hosts),
            "hosts_online": sum(1 for h in host_out if h["online"]),
            "nodes": int(ctx.db.scalar("SELECT COUNT(*) FROM nodes", (), 0) or 0),
            "kernels": len(kernels),
            "services": len(services),
            "cores_installed": int(ctx.db.scalar(
                f"SELECT COUNT(*) FROM cores WHERE installed=1 AND project_id IN ({ph})",
                kernel_ids, 0) or 0),
            "cores_failed": int(ctx.db.scalar(
                f"SELECT COUNT(*) FROM cores WHERE installed=1 AND project_id IN ({ph}) "
                "AND service_status IN ('failed','inactive','dead')", kernel_ids, 0) or 0),
            "tasks_running": len(running),
            "projects": len(kernels),
        }
        return {
            "totals": totals,
            "hosts": host_out,
            "alerts": alerts,
            "shares": share_summary,
            "running_tasks": [to_dict(r) for r in running],
            "recent_tasks": [to_dict(r) for r in recent],
            "server_time": util.now(),
        }

    # ================================================================== cores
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
            d = _core_public(r)
            host = host_rows.get(r["host_id"])
            d["host_name"] = host["name"] if host else None
            d["online"] = util.host_reachable(host)[0] if host else False
            out.append(d)
        return {"cores": out}

    @router.get("/api/hosts/{host_id}/cores")
    def host_cores(req: Request, host_id: str):
        ctx.host_or_404(host_id)
        rows = ctx.db.q("SELECT * FROM cores WHERE host_id=? ORDER BY project_id, role",
                        (host_id,))
        return {"cores": [_core_public(r) for r in rows]}

    # ================================================================== nodes
    @router.get("/api/nodes")
    def list_nodes(req: Request):
        # 节点只属于四个代理内核，且面板只管服务端；
        # 分享服务不是内核、没有节点，绝不出现在这里。
        kernels = tuple(p.id for p in ctx.reg.projects() if p.kind == "kernel") or ("",)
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
        return {"nodes": [to_dict(r) for r in ctx.db.q(sql, args)]}

    @router.get("/api/nodes/{node_id}")
    def get_node(req: Request, node_id: str):
        row = ctx.db.q1("SELECT * FROM nodes WHERE id=?", (node_id,))
        if row is None:
            raise not_found("unknown node")
        d = to_dict(row)
        d["shares"] = [to_dict(s) for s in ctx.db.q(
            "SELECT * FROM shares WHERE host_id=? AND node_id=?",
            (d["host_id"], d["node_key"]))]
        d["capabilities"] = {
            "edit": False,  # real edits must go through the original project
            "delete": bool(_action_for(ctx, d["project_id"], d["role"], "node.delete")),
            "share": bool(_action_for(ctx, d["project_id"], d["role"], "share.create")),
        }
        return d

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

    @router.post("/api/nodes/{node_id}/delete")
    def delete_node(req: Request, node_id: str):
        row = ctx.db.q1("SELECT * FROM nodes WHERE id=?", (node_id,))
        if row is None:
            raise not_found("unknown node")
        body = req.json()
        return _dispatch_node_delete(ctx, req, [to_dict(row)], body.get("confirm"))

    @router.post("/api/nodes/bulk-delete")
    def bulk_delete_nodes(req: Request):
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

    @router.post("/api/shares/{share_id}/action")
    def share_action(req: Request, share_id: str):
        """Share mutations are delegated to the Share-Service adapter, never local DB edits."""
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
        _ok, _why = util.host_reachable(to_dict(_h) if _h else {})
        if not _ok:
            raise ApiError(409, "host_unreachable", _why)
        tid = ctx.hub.create_task(action.id, row["host_id"], "share-service", None,
                                  {"share_id": row["share_id"], "op": op},
                                  title=f"Share {op}",
                                  created_by=req.ctx["user"]["username"])
        return {"ok": True, "task_id": tid}

    # ================================================================== backups
    @router.get("/api/backups")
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
    @router.get("/api/system")
    def system(req: Request):
        import os
        import shutil
        du = shutil.disk_usage(CONFIG.data_dir)
        return {
            "server": {
                "version": __import__("pcc.version", fromlist=["build_info"]).build_info(),
                "bind": CONFIG.bind, "port": CONFIG.port,
                "public_base_url": CONFIG.public_base_url,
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


# --------------------------------------------------------------------------- helpers
def _core_public(row) -> dict:
    d = to_dict(row)
    d["installed"] = bool(d.get("installed"))
    d["config_valid"] = (None if d.get("config_valid") is None
                         else bool(d.get("config_valid")))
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


def _dispatch_node_delete(ctx: Ctx, req: Request, nodes: list[dict], confirm) -> dict:
    """Delete nodes by calling each project's own delete entrypoint."""
    grouped: dict[tuple, list[dict]] = {}
    for n in nodes:
        grouped.setdefault((n["host_id"], n["project_id"], n["role"]), []).append(n)

    task_ids = []
    skipped = []
    for (host_id, project_id, role), group in grouped.items():
        act = _action_for(ctx, project_id, role, "node.delete")
        if act is None:
            skipped.append({"project_id": project_id, "role": role,
                            "reason": "no machine-callable node delete entrypoint in manifest"})
            continue
        _host = ctx.db.q1("SELECT * FROM hosts WHERE id=?", (host_id,))
        _ok, _why = util.host_reachable(to_dict(_host) if _host else {})
        if not _ok:
            skipped.append({"project_id": project_id, "role": role,
                            "reason": _why})
            continue
        if act.requires_confirm and confirm != act.id:
            raise ApiError(428, "confirmation_required",
                           f"Deleting {len(group)} node(s) from {project_id} {role} is a "
                           f"{act.risk}-risk operation. Re-send with confirm='{act.id}'.",
                           {"count": len(group), "action_id": act.id})
        params = {"node_keys": [g["node_key"] for g in group]}
        tid = ctx.hub.create_task(act.id, host_id, project_id, role, params,
                                  title=f"Delete {len(group)} node(s) from {project_id} {role}",
                                  created_by=req.ctx["user"]["username"])
        task_ids.append(tid)
        ctx.db.audit(req.ctx["user"]["username"], f"node.delete:{project_id}:{role}",
                     target=host_id, ip=req.client_ip,
                     detail={"nodes": params["node_keys"], "task_id": tid})
    if not task_ids and skipped:
        raise ApiError(409, "not_supported",
                       "No project could accept this delete request.",
                       {"skipped": skipped})
    return {"ok": True, "task_ids": task_ids, "skipped": skipped,
            "count": len(nodes)}
