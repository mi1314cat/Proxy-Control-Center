"""四客户端统一 API（Phase 4）。

  GET  /api/hosts/{host_id}/clients              读取四个客户端（并发，失败隔离）
  POST /api/hosts/{host_id}/clients/refresh      刷新（全部或指定子集），并落库
    
落库规则（架构审计 §2 的教训）：
  * 客户端数据**必须显式写 role='client'**，不能依赖默认值，
    否则会重演「把 client 状态显示成内核状态」的串角色问题。
"""
from __future__ import annotations

from . import transport, util
from .clients.base import CLIENT_IDS, ClientRegistry
from .context import Ctx
from .db import to_dict
from .util import ApiError, bad_request
from .web import Request


def _host_or_404(ctx: Ctx, host_id: str) -> dict:
    row = ctx.db.q1("SELECT * FROM hosts WHERE id=?", (host_id,))
    if row is None:
        raise ApiError(404, "not_found", f"unknown host {host_id}")
    return to_dict(row)


def _registry_for(ctx: Ctx, host: dict) -> ClientRegistry:
    try:
        ex = transport.executor_for_host(host)
    except Exception as e:  # noqa: BLE001
        raise ApiError(400, "transport_invalid", str(e))
    reg = ClientRegistry()
    from .clients.others import (Hysteria2ClientAdapter, MihomoClientAdapter,
                                 SingBoxClientAdapter)
    from .clients.xray import XrayClientAdapter
    for cls in (XrayClientAdapter, MihomoClientAdapter, SingBoxClientAdapter,
                Hysteria2ClientAdapter):
        reg.register(cls(ex))
    return reg


def _persist(ctx: Ctx, host: dict, clients: dict) -> None:
    """把客户端快照写入 cores/nodes 索引，**显式 role='client'**。"""
    hid = host["id"]
    now = util.now()
    for cid, snap in clients.items():
        if not snap.get("installed"):
            # 未安装也要有一条记录，否则 UI 无法区分「没装」与「没读过」
            row = {
                "host_id": hid, "project_id": cid, "role": "client",
                "installed": 0, "last_check": now,
                "last_error": snap.get("error") or None,
                "service_status": snap.get("service_status") or None,
                "service_name": snap.get("service_name") or None,
            }
        else:
            row = {
                "host_id": hid, "project_id": cid, "role": "client",
                "installed": 1,
                "project_version": (snap.get("project_version") or "")[:80] or None,
                "engine_version": (snap.get("engine_version") or "")[:120] or None,
                "service_name": (snap.get("service_name") or "")[:120] or None,
                "service_status": (snap.get("service_status") or "")[:40] or None,
                "install_dir": (snap.get("install_dir") or "")[:500] or None,
                "config_path": (snap.get("config_path") or "")[:500] or None,
                "node_count": int(snap.get("node_count") or 0),
                "protocols": util.dumps(sorted({
                    str(i.get("proto") or "") for i in (snap.get("inbounds") or [])
                } - {""})),
                "last_check": now,
                "last_error": (snap.get("last_error") or "")[:2000] or None,
            }
        existing = ctx.db.q1(
            "SELECT id FROM cores WHERE host_id=? AND project_id=? AND role='client'",
            (hid, cid))
        if existing:
            ctx.db.update("cores", "id", existing["id"], row)
        else:
            ctx.db.insert("cores", row)


def register(router, ctx: Ctx) -> None:

    @router.get("/api/hosts/{host_id}/clients")
    def list_clients(req: Request, host_id: str):
        host = _host_or_404(ctx, host_id)
        reg = _registry_for(ctx, host)
        out = reg.refresh_all()
        _persist(ctx, host, out["clients"])
        out["host"] = {"id": host["id"], "name": host["name"],
                       "transport": transport.describe(host)}
        out["client_ids"] = list(CLIENT_IDS)
        return out

    @router.post("/api/hosts/{host_id}/clients/refresh")
    def refresh_clients(req: Request, host_id: str):
        host = _host_or_404(ctx, host_id)
        body = req.json()
        only = body.get("clients") or []
        if only:
            if not isinstance(only, list):
                raise bad_request("clients must be a list")
            bad = [c for c in only if c not in CLIENT_IDS]
            if bad:
                raise bad_request(f"unknown clients: {bad}")
        reg = _registry_for(ctx, host)
        out = reg.refresh_all(only or None)
        _persist(ctx, host, out["clients"])
        ctx.db.audit(req.ctx["user"]["username"], "clients.refresh", target=host_id,
                     ip=req.client_ip,
                     detail={"clients": list(out["clients"].keys()),
                             "summary": out["summary"]})
        return out

    @router.get("/api/hosts/{host_id}/lan")
    def lan_distribution(req: Request, host_id: str):
        """局域网分发总览（与公共分享服务完全分离的独立视图）。"""
        host = _host_or_404(ctx, host_id)
        reg = _registry_for(ctx, host)
        out = reg.refresh_all()
        rows = []
        for cid, snap in out["clients"].items():
            lan = snap.get("lan") or {}
            rows.append({
                "client_id": cid,
                "client_status": snap.get("status"),
                "supported": bool(lan.get("supported")),
                "service": lan.get("service") or "",
                "status": lan.get("status") or "",
                "bind": lan.get("bind") or "",
                "port": lan.get("port"),
                "url": lan.get("url") or "",
                "token_masked": lan.get("token_masked") or "",
                "token_path": lan.get("token_path") or "",
                "config_path": lan.get("config_path") or "",
                "refreshed_at": lan.get("refreshed_at"),
                "last_request": lan.get("last_request") or "",
                "log_hint": lan.get("log_hint") or "",
                "notes": lan.get("notes") or "",
            })
        return {"host": {"id": host["id"], "name": host["name"]},
                "lan": rows,
                "summary": {
                    "supported": sum(1 for r in rows if r["supported"]),
                    "active": sum(1 for r in rows if r["status"] == "active"),
                    "total": len(rows),
                }}
