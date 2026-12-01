"""Agent-facing protocol: enrollment, long-poll dispatch, task lifecycle, inventory.

Agents are *pull* clients: they only ever open outbound connections to the
control center, so no managed host needs an inbound management port.
"""
from __future__ import annotations

from . import util
from .config import CONFIG
from .context import Ctx
from .db import to_dict
from .security import sha256_hex
from .util import ApiError, bad_request, not_found, unauthorized
from .web import Request


def register(router, ctx: Ctx) -> None:

    # ------------------------------------------------------------------ enroll
    @router.post("/api/agent/enroll", auth="public")
    def enroll(req: Request):
        body = req.json()
        token = (body.get("token") or "").strip()
        if not token:
            raise bad_request("enrollment token required")
        host_id = body.get("host_id") or ""
        row = ctx.db.q1("SELECT * FROM enroll_tokens WHERE token_hash=?", (sha256_hex(token),))
        if row is None or row["used_at"] or row["revoked_at"]:
            ctx.db.audit("agent", "agent.enroll", result="failed",
                         detail={"reason": "invalid token", "ip": req.client_ip})
            raise unauthorized("invalid or already used enrollment token")
        if row["expires_at"] and row["expires_at"] < util.now():
            raise unauthorized("enrollment token expired")

        # A token may be bound to a pre-created host, or unbound ("auto-register")
        bound = row["host_id"]
        if bound:
            target = ctx.db.q1("SELECT * FROM hosts WHERE id=?", (bound,))
            if target is None:
                raise unauthorized("enrollment token points at a missing host")
            host_id = bound
        else:
            host_id = host_id.strip()
            if host_id:
                target = ctx.db.q1("SELECT * FROM hosts WHERE id=?", (host_id,))
                if target is None:
                    raise not_found("unknown host id")
            else:
                name = util.slug(body.get("hostname") or "agent")
                base, i = name, 2
                while ctx.db.q1("SELECT id FROM hosts WHERE name=?", (name,)):
                    name = f"{base}-{i}"
                    i += 1
                now = util.now()
                host_id = util.new_id("host", 10)
                ctx.db.insert("hosts", {
                    "id": host_id, "name": name, "kind": "remote", "enabled": 1,
                    "address": (body.get("address") or req.client_ip or "")[:200],
                    "created_at": now, "updated_at": now,
                })

        caps = body.get("capabilities") or {}
        out = ctx.auth.enroll_agent(token, host_id, str(body.get("version") or "")[:40],
                                    str(body.get("platform") or "")[:120], caps)
        ctx.db.execute("UPDATE agents SET last_ip=? WHERE id=?",
                       (req.client_ip, out["agent_id"]))
        return {
            "ok": True,
            "agent_id": out["agent_id"],
            "secret": out["secret"],
            "host_id": host_id,
            "server_time": out["server_time"],
            "poll_interval": 1,
            "protocol_version": 1,
        }

    # ------------------------------------------------------------------ poll
    @router.post("/api/agent/poll", auth="agent")
    def poll(req: Request):
        host = req.ctx["host"]
        wait = min(int((req.json() or {}).get("wait") or CONFIG.agent_poll_timeout), 60)
        task = ctx.hub.next_task_for(host["id"], wait=wait)
        if task is None:
            return {"task": None, "server_time": util.now()}
        # never leak another host's data; params are validated at dispatch time
        return {
            "task": {
                "id": task["id"], "action": task["action"],
                "project_id": task["project_id"], "role": task["role"],
                "params": util.loads(task["params"], {}),
                "created_at": task["created_at"],
            },
            "server_time": util.now(),
        }

    # ------------------------------------------------------------------ lifecycle
    @router.post("/api/agent/task/{task_id}/start", auth="agent")
    def task_start(req: Request, task_id: str):
        out = ctx.hub.agent_started(task_id, req.ctx["host"]["id"])
        return {"ok": True, "task": {"id": out["id"], "state": out["state"]}}

    @router.post("/api/agent/task/{task_id}/log", auth="agent")
    def task_log(req: Request, task_id: str):
        body = req.json()
        entries = body.get("entries") or []
        if not isinstance(entries, list):
            raise bad_request("entries must be a list")
        seq = ctx.hub.append_logs(task_id, entries)
        return {"ok": True, "seq": seq}

    @router.post("/api/agent/task/{task_id}/progress", auth="agent")
    def task_progress(req: Request, task_id: str):
        body = req.json()
        ctx.hub.set_progress(task_id, int(body.get("progress") or 0),
                             str(body.get("note") or "")[:500])
        return {"ok": True}

    @router.post("/api/agent/task/{task_id}/finish", auth="agent")
    def task_finish(req: Request, task_id: str):
        body = req.json()
        state = body.get("state") or "failed"
        if state not in ("succeeded", "failed", "cancelled", "timeout"):
            raise bad_request("invalid terminal state")
        out = ctx.hub.finish_task(task_id, state,
                                  exit_code=body.get("exit_code"),
                                  error=str(body.get("error") or ""),
                                  result=body.get("result"))
        return {"ok": True, "task": {"id": out["id"], "state": out["state"]}}

    # ------------------------------------------------------------------ inventory
    @router.post("/api/agent/inventory", auth="agent")
    def inventory(req: Request):
        host = req.ctx["host"]
        body = req.json()
        hid = host["id"]
        now = util.now()

        system = body.get("system") or {}
        upd = {"updated_at": now}
        for src, dst in (("os", "os"), ("arch", "arch"), ("ipv4", "ipv4"), ("ipv6", "ipv6")):
            if system.get(src):
                upd[dst] = str(system[src])[:200]
        if body.get("address") and not host.get("address"):
            upd["address"] = str(body["address"])[:200]
        ctx.db.update("hosts", "id", hid, upd)

        agent_row = req.ctx["agent"]
        ctx.db.update("agents", "id", agent_row["id"], {
            "last_seen": now, "last_ip": req.client_ip,
            "version": str(body.get("agent_version") or agent_row["version"] or "")[:40],
            "platform": str(system.get("platform") or agent_row["platform"] or "")[:120],
            "capabilities": util.dumps(body.get("capabilities") or {}),
        })

        # ---- cores
        cores_in = body.get("cores") or []
        for c in cores_in:
            pid = str(c.get("project_id") or "")
            role = str(c.get("role") or "")
            if not pid or role not in ("server", "client"):
                continue
            existing = ctx.db.q1("SELECT id FROM cores WHERE host_id=? AND project_id=? AND role=?",
                                 (hid, pid, role))
            row = {
                "host_id": hid, "project_id": pid, "role": role,
                "installed": 1 if c.get("installed") else 0,
                "project_version": str(c.get("project_version") or "")[:80] or None,
                "engine_version": str(c.get("engine_version") or "")[:120] or None,
                "service_name": str(c.get("service_name") or "")[:120] or None,
                "service_status": str(c.get("service_status") or "")[:40] or None,
                "install_dir": str(c.get("install_dir") or "")[:500] or None,
                "config_path": str(c.get("config_path") or "")[:500] or None,
                "node_count": int(c.get("node_count") or 0),
                "config_valid": (None if c.get("config_valid") is None
                                 else (1 if c.get("config_valid") else 0)),
                "protocols": util.dumps(c.get("protocols") or []),
                "last_check": now,
                "last_error": str(c.get("last_error") or "")[:2000] or None,
            }
            if existing:
                ctx.db.update("cores", "id", existing["id"], row)
            else:
                ctx.db.insert("cores", row)

        # ---- nodes: replace only for the scopes the agent actually enumerated
        enumerated = body.get("enumerated") or []
        nodes_in = body.get("nodes") or []
        touched = set()
        for scope in enumerated:
            pid, role = str(scope.get("project_id") or ""), str(scope.get("role") or "")
            if pid and role in ("server", "client"):
                touched.add((pid, role))
        if touched:
            for pid, role in touched:
                keep = []
                for n in nodes_in:
                    if str(n.get("project_id")) != pid or str(n.get("role")) != role:
                        continue
                    key = str(n.get("node_key") or n.get("name") or "")
                    if not key:
                        continue
                    keep.append(key)
                    _upsert_node(ctx, hid, pid, role, key, n, now)
                if keep:
                    placeholders = ",".join("?" for _ in keep)
                    ctx.db.execute(
                        f"DELETE FROM nodes WHERE host_id=? AND project_id=? AND role=? "
                        f"AND node_key NOT IN ({placeholders})",
                        [hid, pid, role, *keep])
                else:
                    ctx.db.execute(
                        "DELETE FROM nodes WHERE host_id=? AND project_id=? AND role=?",
                        (hid, pid, role))
            # keep cores.node_count in sync with what we just stored
            for pid, role in touched:
                cnt = ctx.db.scalar(
                    "SELECT COUNT(*) FROM nodes WHERE host_id=? AND project_id=? AND role=?",
                    (hid, pid, role), 0)
                ctx.db.execute(
                    "UPDATE cores SET node_count=? WHERE host_id=? AND project_id=? AND role=?",
                    (cnt, hid, pid, role))

        # ---- share service snapshot (index only; the service stays authoritative)
        if "shares" in body:
            _reconcile_shares(ctx, hid, body.get("shares") or [], now)

        # ---- 证书索引（只读扫描结果；证书本身仍归原项目）
        if "certs" in body:
            ctx.db.execute("DELETE FROM certs WHERE host_id=?", (hid,))
            for c in (body.get("certs") or [])[:500]:
                dom = str(c.get("domain") or "")[:200]
                if not dom:
                    continue
                ctx.db.insert("certs", {
                    "host_id": hid, "domain": dom,
                    "cert_path": str(c.get("cert_path") or "")[:500] or None,
                    "key_path": str(c.get("key_path") or "")[:500] or None,
                    "expires_at": str(c.get("expires_at") or "")[:60] or None,
                    "source_dir": str(c.get("dir") or "")[:300] or None,
                    "seen_at": now,
                })

        # ---- metrics
        if system.get("metrics"):
            m = system["metrics"]
            ctx.db.insert("metrics", {
                "host_id": hid, "ts": now,
                "cpu": _f(m.get("cpu")), "mem": _f(m.get("mem")), "disk": _f(m.get("disk")),
                "net_rx": _f(m.get("net_rx")), "net_tx": _f(m.get("net_tx")),
                "load1": _f(m.get("load1")), "uptime": _f(m.get("uptime")),
            })

        ctx.db.audit(f"agent:{agent_row['id']}", "agent.inventory", target=hid,
                     detail={"cores": len(cores_in), "nodes": len(nodes_in),
                             "scopes": len(touched)})
        return {"ok": True, "host_id": hid, "server_time": now,
                "offline_after": CONFIG.agent_offline_after}

    # ------------------------------------------------------------------ secrets
    @router.post("/api/agent/rotate", auth="agent")
    def rotate_self(req: Request):
        agent_id = req.ctx["agent"]["id"]
        secret = ctx.auth.rotate_agent(agent_id)
        ctx.db.audit(f"agent:{agent_id}", "agent.self_rotate", target=req.ctx["host"]["id"])
        return {"ok": True, "agent_id": agent_id, "secret": secret}


# --------------------------------------------------------------------------- helpers
def _f(v):
    try:
        return float(v)
    except Exception:
        return None


def _upsert_node(ctx: Ctx, host_id: str, project_id: str, role: str, key: str,
                 n: dict, now: float) -> None:
    row = ctx.db.q1(
        "SELECT id FROM nodes WHERE host_id=? AND project_id=? AND role=? AND node_key=?",
        (host_id, project_id, role, key))
    # keep operator-edited display name if the source does not change
    data = {
        "name": str(n.get("name") or key)[:200],
        "protocol": str(n.get("protocol") or "")[:60] or None,
        "transport": str(n.get("transport") or "")[:60] or None,
        "security": str(n.get("security") or "")[:60] or None,
        "address": str(n.get("address") or "")[:200] or None,
        "port": int(n["port"]) if str(n.get("port") or "").isdigit() else None,
        "status": str(n.get("status") or "")[:40] or None,
        "config_state": str(n.get("config_state") or "")[:40] or None,
        "share_state": str(n.get("share_state") or "")[:40] or None,
        "source_config_ref": str(n.get("source_config_ref") or "")[:500] or None,
        "extra": util.dumps(n.get("extra") or {}),
        "updated_at": now,
    }
    if row:
        ctx.db.update("nodes", "id", row["id"], data)
    else:
        data.update({"id": util.new_id("node", 12), "host_id": host_id,
                     "project_id": project_id, "role": role, "node_key": key,
                     "created_at": now})
        ctx.db.insert("nodes", data)


def _reconcile_shares(ctx: Ctx, host_id: str, shares: list, now: float) -> None:
    """Mirror the share service's list into our index. Never write back to it."""
    seen = []
    for s in shares[:5000]:
        sid = str(s.get("share_id") or s.get("id") or "")
        if not sid:
            continue
        seen.append(sid)
        existing = ctx.db.q1("SELECT id FROM shares WHERE host_id=? AND share_id=?",
                             (host_id, sid))
        data = {
            "host_id": host_id,
            "share_id": sid,
            "project_id": str(s.get("project_id") or "")[:60] or None,
            "role": str(s.get("role") or "")[:20] or None,
            "node_id": str(s.get("node_id") or "")[:120] or None,
            "protocol": str(s.get("protocol") or "")[:60] or None,
            "token_id": str(s.get("token_id") or "")[:120] or None,
            "url": str(s.get("url") or "")[:2000] or None,
            "sub_url": str(s.get("sub_url") or "")[:2000] or None,
            "state": str(s.get("state") or "active")[:20],
            "max_uses": s.get("max_uses"),
            "used_count": s.get("used_count"),
            "expires_at": s.get("expires_at"),
            "updated_at": now,
            "raw": util.dumps(util.redact(s)),
        }
        if existing:
            ctx.db.update("shares", "id", existing["id"], data)
        else:
            data.update({"id": util.new_id("shr", 10), "created_at": now})
            ctx.db.insert("shares", data)
    if seen:
        ph = ",".join("?" for _ in seen)
        ctx.db.execute(f"DELETE FROM shares WHERE host_id=? AND share_id NOT IN ({ph})",
                       [host_id, *seen])
