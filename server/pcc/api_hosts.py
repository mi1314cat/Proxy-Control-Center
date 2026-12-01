"""Host management: registration, enrollment tokens, agent credentials, metrics."""
from __future__ import annotations

import secrets

from . import util
from .config import CONFIG
from .context import Ctx
from .db import to_dict
from .util import ApiError, bad_request, conflict, not_found
from .web import Request


def register(router, ctx: Ctx) -> None:

    # ------------------------------------------------------------------ helpers
    def host_public(row) -> dict:
        h = to_dict(row)
        hid = h["id"]
        agent = ctx.db.q1(
            "SELECT id, version, platform, last_seen, last_ip, revoked_at, created_at, rotated_at "
            "FROM agents WHERE host_id=? ORDER BY created_at DESC LIMIT 1", (hid,))
        # online 现在表示「执行器可达」，不再依赖 Agent 心跳：
        #   local 主机恒为在线；ssh 主机看最近一次成功扫描（5 分钟内算在线）
        tr = (h.get("transport") or "local").strip().lower()
        if tr == "local":
            online = True
        else:
            last = h.get("last_scan_at") or 0
            online = bool(last) and (util.now() - float(last) < 300)
        cores = ctx.db.q("SELECT project_id, role, installed, service_status, engine_version, "
                         "project_version, node_count FROM cores WHERE host_id=?", (hid,))
        m = ctx.db.q1("SELECT * FROM metrics WHERE host_id=? ORDER BY ts DESC LIMIT 1", (hid,))
        from . import transport as _tr
        h.update({
            "exec": _tr.describe(h),
            "online": online,
            "agent": to_dict(agent) if agent else None,
            "cores": [dict(c) for c in cores],
            "metrics": to_dict(m) if m else None,
            "pending_tasks": int(ctx.db.scalar(
                "SELECT COUNT(*) FROM tasks WHERE host_id=? AND state IN "
                "('queued','dispatched','running')", (hid,), 0) or 0),
        })
        return h

    # ------------------------------------------------------------------ CRUD
    @router.get("/api/hosts")
    def list_hosts(req: Request):
        rows = ctx.db.q("SELECT * FROM hosts ORDER BY name COLLATE NOCASE")
        return {"hosts": [host_public(r) for r in rows]}

    @router.post("/api/hosts")
    def create_host(req: Request):
        body = req.json()
        name = (body.get("name") or "").strip()
        if not util.is_safe_name(name):
            raise bad_request("host name must match [A-Za-z0-9._@-], max 63 chars")
        if ctx.db.q1("SELECT id FROM hosts WHERE name=?", (name,)):
            raise conflict(f"host '{name}' already exists")
        hid = util.new_id("host", 10)
        now = util.now()
        ctx.db.insert("hosts", {
            "id": hid, "name": name,
            "address": (body.get("address") or "").strip(),
            "kind": "local" if body.get("kind") == "local" else "remote",
            "notes": (body.get("notes") or "")[:2000],
            "enabled": 1, "created_at": now, "updated_at": now,
        })
        ctx.db.audit(req.ctx["user"]["username"], "host.create", target=hid,
                     ip=req.client_ip, detail={"name": name})
        row = ctx.db.q1("SELECT * FROM hosts WHERE id=?", (hid,))
        return host_public(row)

    @router.get("/api/hosts/{host_id}")
    def get_host(req: Request, host_id: str):
        row = ctx.db.q1("SELECT * FROM hosts WHERE id=?", (host_id,))
        if row is None:
            raise not_found("unknown host")
        h = host_public(row)
        h["tasks"] = [dict(t) for t in ctx.db.q(
            "SELECT id, action, title, state, progress, created_at, ended_at FROM tasks "
            "WHERE host_id=? ORDER BY created_at DESC LIMIT 20", (host_id,))]
        h["enroll_tokens"] = [
            {k: v for k, v in dict(t).items() if k != "token_hash"}
            for t in ctx.db.q("SELECT * FROM enroll_tokens WHERE host_id=? "
                              "ORDER BY created_at DESC LIMIT 10", (host_id,))]
        return h

    @router.patch("/api/hosts/{host_id}")
    def update_host(req: Request, host_id: str):
        ctx.host_or_404(host_id)
        body = req.json()
        upd = {}
        if "name" in body:
            name = (body.get("name") or "").strip()
            if not util.is_safe_name(name):
                raise bad_request("invalid host name")
            other = ctx.db.q1("SELECT id FROM hosts WHERE name=? AND id<>?", (name, host_id))
            if other:
                raise conflict("another host already uses that name")
            upd["name"] = name
        for field in ("address", "notes"):
            if field in body:
                upd[field] = str(body[field] or "")[:2000]
        # 执行方式：local（PCC 本机）或 ssh（远端零安装）
        if "transport" in body:
            tr = str(body["transport"] or "local").strip().lower()
            if tr not in ("local", "ssh"):
                raise bad_request("transport must be local or ssh")
            upd["transport"] = tr
        if "ssh_user" in body:
            upd["ssh_user"] = str(body["ssh_user"] or "root")[:64]
        if "ssh_port" in body:
            try:
                port = int(body["ssh_port"] or 22)
            except Exception:
                raise bad_request("ssh_port must be an integer")
            if not (1 <= port <= 65535):
                raise bad_request("ssh_port out of range")
            upd["ssh_port"] = port
        if "ssh_key" in body:
            key = str(body["ssh_key"] or "")
            if key and not key.startswith("/"):
                raise bad_request("ssh_key must be an absolute path")
            upd["ssh_key"] = key[:500]
        if "enabled" in body:
            upd["enabled"] = 1 if body["enabled"] else 0
        upd["updated_at"] = util.now()
        ctx.db.update("hosts", "id", host_id, upd)
        ctx.db.audit(req.ctx["user"]["username"], "host.update", target=host_id,
                     ip=req.client_ip, detail=upd)
        return host_public(ctx.db.q1("SELECT * FROM hosts WHERE id=?", (host_id,)))

    @router.delete("/api/hosts/{host_id}")
    def delete_host(req: Request, host_id: str):
        row = ctx.db.q1("SELECT * FROM hosts WHERE id=?", (host_id,))
        if row is None:
            raise not_found("unknown host")
        if row["kind"] == "local":
            raise ApiError(409, "local_host", "the local host record cannot be deleted")
        active = ctx.db.scalar(
            "SELECT COUNT(*) FROM tasks WHERE host_id=? AND state IN "
            "('queued','dispatched','running')", (host_id,), 0)
        if active:
            raise conflict("host has tasks in flight; wait for them to finish")
        ctx.db.execute("DELETE FROM hosts WHERE id=?", (host_id,))
        ctx.db.audit(req.ctx["user"]["username"], "host.delete", target=host_id,
                     ip=req.client_ip, detail={"name": row["name"]})
        return {"ok": True}

    # ------------------------------------------------------------------ enrollment
    @router.post("/api/hosts/{host_id}/enroll-token")
    def enroll_token(req: Request, host_id: str):
        ctx.host_or_404(host_id)
        body = req.json()
        ttl = int(body.get("ttl") or 3600)
        ttl = max(300, min(ttl, 7 * 86400))
        token = ctx.auth.issue_enroll_token(host_id, ttl=ttl,
                                           label=str(body.get("label") or "")[:200])
        ctx.db.audit(req.ctx["user"]["username"], "host.enroll_token", target=host_id,
                     ip=req.client_ip)
        base = CONFIG.public_base_url or ""
        cmd = (f"bash install.sh --mode agent --server {base or 'https://<server>'}"
               f" --token {token} --host-id {host_id}")
        return {
            "token": token, "host_id": host_id, "expires_in": ttl,
            "install_command": cmd,
            "manual_command": (f"pcc-agent enroll --server <server-url> "
                               f"--token {token} --host-id {host_id}"),
            "note": "The token is shown once and stored only as a hash.",
        }

    @router.delete("/api/hosts/{host_id}/enroll-tokens")
    def revoke_enroll_tokens(req: Request, host_id: str):
        ctx.host_or_404(host_id)
        n = ctx.db.execute("UPDATE enroll_tokens SET revoked_at=? WHERE host_id=? "
                           "AND used_at IS NULL AND revoked_at IS NULL", (util.now(), host_id))
        ctx.db.audit(req.ctx["user"]["username"], "host.revoke_enroll_tokens",
                     target=host_id, ip=req.client_ip, detail={"count": n})
        return {"ok": True, "revoked": n}

    @router.get("/api/hosts/{host_id}/agents")
    def list_agents(req: Request, host_id: str):
        ctx.host_or_404(host_id)
        rows = ctx.db.q("SELECT id, version, platform, last_seen, last_ip, revoked_at, "
                        "created_at, rotated_at FROM agents WHERE host_id=? "
                        "ORDER BY created_at DESC", (host_id,))
        out = []
        for r in rows:
            d = dict(r)
            d["online"] = (not d["revoked_at"] and d["last_seen"]
                           and util.now() - d["last_seen"] < CONFIG.agent_offline_after)
            out.append(d)
        return {"agents": out}

    @router.post("/api/hosts/{host_id}/agents/{agent_id}/revoke")
    def revoke_agent(req: Request, host_id: str, agent_id: str):
        ctx.host_or_404(host_id)
        row = ctx.db.q1("SELECT * FROM agents WHERE id=? AND host_id=?", (agent_id, host_id))
        if row is None:
            raise not_found("unknown agent")
        ctx.auth.revoke_agent(agent_id)
        ctx.db.audit(req.ctx["user"]["username"], "agent.revoke", target=agent_id,
                     ip=req.client_ip)
        return {"ok": True}

    @router.post("/api/hosts/{host_id}/agents/{agent_id}/rotate")
    def rotate_agent(req: Request, host_id: str, agent_id: str):
        ctx.host_or_404(host_id)
        row = ctx.db.q1("SELECT * FROM agents WHERE id=? AND host_id=?", (agent_id, host_id))
        if row is None:
            raise not_found("unknown agent")
        secret = ctx.auth.rotate_agent(agent_id)
        ctx.db.audit(req.ctx["user"]["username"], "agent.rotate", target=agent_id,
                     ip=req.client_ip)
        return {
            "ok": True, "agent_id": agent_id, "secret": secret,
            "hint": "Write this to /etc/proxy-control-center-agent/agent.secret on the host "
                    "(mode 0600), then restart pcc-agent. Shown once.",
        }

    @router.get("/api/hosts/{host_id}/certs")
    def certs(req: Request, host_id: str):
        ctx.host_or_404(host_id)
        rows = ctx.db.q("SELECT domain, cert_path, key_path, expires_at, source_dir "
                        "FROM certs WHERE host_id=? ORDER BY domain", (host_id,))
        return {"certs": [dict(r) for r in rows]}

    # ------------------------------------------------------------------ metrics
    @router.get("/api/hosts/{host_id}/metrics")
    def metrics(req: Request, host_id: str):
        ctx.host_or_404(host_id)
        hours = min(max(req.q_int("hours", 6), 1), 24 * 30)
        since = util.now() - hours * 3600
        rows = ctx.db.q(
            "SELECT ts, cpu, mem, disk, net_rx, net_tx, load1, uptime FROM metrics "
            "WHERE host_id=? AND ts>=? ORDER BY ts ASC", (host_id, since))
        max_points = 600
        step = max(1, len(rows) // max_points)
        return {"host_id": host_id, "hours": hours,
                "points": [dict(r) for r in rows[::step]],
                "latest": dict(rows[-1]) if rows else None}

    # ------------------------------------------------------------------ reachability
    @router.post("/api/hosts/{host_id}/check")
    def check_host(req: Request, host_id: str):
        """Queue a host-level diagnostic round-trip through the agent."""
        ctx.host_or_404(host_id)
        if not ctx.hub.agent_online(host_id):
            return {"ok": False, "online": False,
                    "message": "Agent is offline - showing last known state only."}
        tid = ctx.hub.create_task("system.ping", host_id, None, None, {},
                                  title="Connectivity check",
                                  created_by=req.ctx["user"]["username"])
        return {"ok": True, "online": True, "task_id": tid}
