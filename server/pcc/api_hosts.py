"""主机管理：注册、扫描、SSH 执行器配置、指标（不再有 Agent 凭据）。"""
from __future__ import annotations

import secrets

from . import role as role_mod
from . import util
from .config import CONFIG
from .context import Ctx
from .db import to_dict
from .util import ApiError, bad_request, conflict, not_found
from .web import Request

#: SSH 用户名只允许常规账号形态。**必须拒绝以 '-' 开头的值**：它会被直接
#: 拼进 ssh 的 argv（`ssh <user>@<host>`），`-oProxyCommand=...` 这类值会被
#: ssh 当成选项解析 —— 等于让「填一个 SSH 用户」变成在本机执行命令。
_SSH_USER_RE = __import__("re").compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]{0,31}$")
#: 主机地址：域名 / IPv4 / IPv6。不允许空白、@、以 '-' 开头（同样是 argv 注入面）。
_SSH_ADDR_RE = __import__("re").compile(r"^[A-Za-z0-9_]([A-Za-z0-9._:\[\]-]{0,252})$")


def check_ssh_user(value: str) -> str:
    """校验 SSH 用户名；空值按 root。"""
    v = (value or "").strip() or "root"
    if not _SSH_USER_RE.match(v):
        raise bad_request("ssh_user 只允许字母/数字/._-，且不能以 '-' 开头")
    return v


def check_host_address(value: str) -> str:
    """校验主机地址（可为空 = 本机）。"""
    v = (value or "").strip()
    if not v:
        return ""
    if not _SSH_ADDR_RE.match(v):
        raise bad_request("address 形态不合法（只允许域名 / IP / 带方括号的 IPv6）")
    return v


def check_ssh_key(value: str) -> str:
    v = (value or "").strip()
    if not v:
        return ""
    if not v.startswith("/"):
        raise bad_request("ssh_key must be an absolute path")
    if any(ch in v for ch in "\x00\r\n"):
        raise bad_request("ssh_key 含控制字符")
    return v[:500]


def register(router, ctx: Ctx) -> None:

    # ------------------------------------------------------------------ helpers
    def host_public(row) -> dict:
        h = to_dict(row)
        hid = h["id"]
        # online 现在表示「执行器可达」，不再依赖 Agent 心跳
        online, online_why = util.host_reachable(h)
        cores = ctx.db.q("SELECT project_id, role, installed, service_status, engine_version, "
                         "project_version, node_count, state_health, health_reason "
                         "FROM cores WHERE host_id=?", (hid,))
        m = ctx.db.q1("SELECT * FROM metrics WHERE host_id=? ORDER BY ts DESC LIMIT 1", (hid,))
        from . import transport as _tr
        h.update({
            "exec": _tr.describe(h),
            "online": online,
            "online_reason": online_why,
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

    @router.post("/api/hosts", auth="admin")
    def create_host(req: Request):
        # 主机增删改是服务端管理动作（role.py 的 hosts.manage）：
        # client 实例不得写主机台账（审核发现 B4：此前无闸门）。
        role_mod.require_capability("hosts.manage")
        body = req.json()
        name = (body.get("name") or "").strip()
        if not util.is_safe_name(name):
            raise bad_request("host name must match [A-Za-z0-9._@-], max 63 chars")
        if ctx.db.q1("SELECT id FROM hosts WHERE name=?", (name,)):
            raise conflict(f"host '{name}' already exists")
        hid = util.new_id("host", 10)
        now = util.now()
        kind = "local" if body.get("kind") == "local" else "remote"
        address = check_host_address(body.get("address"))
        # 关键：不能把远程主机默认成 local —— 那会让动作静默跑在 PCC 自己身上。
        # 本机 → local；远程 → 默认 ssh（用户可以随后在详情里改，但不会默默跑错机器）。
        transport = (body.get("transport") or "").strip().lower()
        loopback = address.lower() in ("127.0.0.1", "::1", "localhost", "")
        if transport not in ("local", "ssh"):
            transport = "local" if (kind == "local" or loopback) else "ssh"
        ctx.db.insert("hosts", {
            "id": hid, "name": name,
            "address": address,
            "kind": kind,
            "transport": transport,
            "ssh_user": (check_ssh_user(body.get("ssh_user"))
                         if transport == "ssh" else None),
            "ssh_port": body.get("ssh_port") or (22 if transport == "ssh" else None),
            "ssh_key": (body.get("ssh_key") or "").strip() or None,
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
        return h

    @router.patch("/api/hosts/{host_id}", auth="admin")
    def update_host(req: Request, host_id: str):
        role_mod.require_capability("hosts.manage")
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
                if field == "address":
                    upd[field] = check_host_address(str(body[field] or ""))
                else:
                    upd[field] = str(body[field] or "")[:2000]
        # 执行方式：local（PCC 本机）或 ssh（远端零安装）
        if "transport" in body:
            tr = str(body["transport"] or "local").strip().lower()
            if tr not in ("local", "ssh"):
                raise bad_request("transport must be local or ssh")
            upd["transport"] = tr
        if "ssh_user" in body:
            upd["ssh_user"] = check_ssh_user(str(body["ssh_user"] or "root"))
        if "ssh_port" in body:
            try:
                port = int(body["ssh_port"] or 22)
            except Exception:
                raise bad_request("ssh_port must be an integer")
            if not (1 <= port <= 65535):
                raise bad_request("ssh_port out of range")
            upd["ssh_port"] = port
        if "ssh_key" in body:
            upd["ssh_key"] = check_ssh_key(str(body["ssh_key"] or ""))
        if "enabled" in body:
            upd["enabled"] = 1 if body["enabled"] else 0
        upd["updated_at"] = util.now()
        ctx.db.update("hosts", "id", host_id, upd)
        ctx.db.audit(req.ctx["user"]["username"], "host.update", target=host_id,
                     ip=req.client_ip, detail=upd)
        return host_public(ctx.db.q1("SELECT * FROM hosts WHERE id=?", (host_id,)))

    @router.delete("/api/hosts/{host_id}", auth="admin")
    def delete_host(req: Request, host_id: str):
        role_mod.require_capability("hosts.manage")
        row = ctx.db.q1("SELECT * FROM hosts WHERE id=?", (host_id,))
        if row is None:
            raise not_found("unknown host")
        if row["kind"] == "local":
            raise ApiError(409, "local_host", "the local host record cannot be deleted")
        active = ctx.db.q(
            "SELECT id, title, state FROM tasks WHERE host_id=? AND state IN "
            "('queued','dispatched','running') ORDER BY created_at", (host_id,))
        if active:
            # 真并发保护：还有任务在这台机器上跑的时候删主机，会让任务永远停在"执行中"。
            # 文案里带任务 id，用户能在「活动与日志」里找到并取消。
            first = active[0]
            raise conflict(
                f"这台主机上还有 {len(active)} 个任务没结束（排队中/执行中），"
                f"现在删主机会让它们永远停在「执行中」。"
                f"第一个是「{first['title'] or first['id']}」（任务 id {first['id']}）："
                f"等它跑完，或到「活动与日志」里取消后再删。",
                {"active": [r["id"] for r in active],
                 "active_tasks": [{"id": r["id"], "title": r["title"],
                                   "state": r["state"]} for r in active],
                 "hint": "在「活动与日志」页按任务 id 找到任务并取消，然后再删主机"})
        ctx.db.execute("DELETE FROM hosts WHERE id=?", (host_id,))
        ctx.db.audit(req.ctx["user"]["username"], "host.delete", target=host_id,
                     ip=req.client_ip, detail={"name": row["name"]})
        return {"ok": True}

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
    @router.post("/api/hosts/{host_id}/check", auth="admin")
    def check_host(req: Request, host_id: str):
        """Queue a host-level diagnostic round-trip through the executor."""
        host = ctx.host_or_404(host_id)
        reachable, why = util.host_reachable(host)
        if not reachable:
            return {"ok": False, "online": False, "message": why}
        # ★ 不能走任务队列：system.ping 是**主机级**动作，不归属任何内核项目，
        #   而 runner 要求任务必须能解析出项目（`unknown project None` → 任务直接失败）。
        #   所以这里就地执行：一次 argv 往返 + 一次清点（清点失败不影响连通性结论）。
        import time as _t

        from . import inventory as _inventory
        from . import transport as _transport

        started = _t.time()
        detail = ""
        try:
            ex = _transport.executor_for_host(host)
            res = ex.run(["true"], timeout=20) if hasattr(ex, "run") else None
            rc = getattr(res, "exit_code", 0) if res is not None else 0
            if rc != 0:
                detail = (getattr(res, "stderr", "") or "")[:200]
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "online": False,
                    "message": f"executor unreachable: {e}"[:300]}
        latency_ms = int((_t.time() - started) * 1000)

        scan = {}
        try:
            scan = _inventory.scan_host(ctx, host)
        except Exception as e:  # noqa: BLE001
            scan = {"ok": False, "error": str(e)[:200]}

        ctx.db.audit(req.ctx["user"]["username"], "host.check", target=host_id,
                     ip=req.client_ip, detail={"latency_ms": latency_ms,
                                               "scan_ok": scan.get("ok")})
        return {"ok": True, "online": True, "latency_ms": latency_ms,
                "detail": detail, "scan": scan}
