"""四客户端统一 API（Phase 4 + Phase 5）。

  GET  /api/hosts/{host_id}/clients                             读取四个客户端（并发，失败隔离）
  POST /api/hosts/{host_id}/clients/refresh                     刷新（全部或指定子集），并落库
  POST /api/hosts/{host_id}/clients/{client_id}/refresh         只刷新一个客户端
  GET  /api/hosts/{host_id}/clients/{client_id}/config           只读配置预览/摘要（默认脱敏）
  GET  /api/hosts/{host_id}/lan                                 局域网分发总览

落库规则（架构审计 §2 的教训）：
  * 客户端数据**必须显式写 role='client'**，不能依赖默认值，
    否则会重演「把 client 状态显示成内核状态」的串角色问题。

凭据边界：
  * 本接口**绝不返回局域网分发的原始 token**：``clients`` 里的 ``lan`` 只带
    ``token_masked`` / ``url_masked``；需要复制可用的局域网完整地址时走专门的
    ``GET /api/hosts/{id}/lan``（管理员面）。
  * 客户端失败按各自 Adapter 隔离：一个探测炸了，其余三个仍返回真实状态。

配置预览的边界：
  * 默认脱敏（uuid / password / private key / token / auth / obfs password / PEM 私钥 …）；
  * 只有管理员显式带 `reveal=1` 才返回原文，并写审计；
  * 只读：不应用配置、不重启服务（那些是 action，不在这里）。
"""
from __future__ import annotations

from . import transport, util
from .clients.base import CLIENT_IDS, ClientRegistry, summarize_clients
from .clients.redact import redact_text, redaction_rules
from .context import Ctx
from .db import to_dict
from .util import ApiError, bad_request, not_found
from .web import Request

# 配置预览的原文上限（超过就截断，绝不整份返回）
CONFIG_PREVIEW_BYTES = 64 * 1024


def _host_or_404(ctx: Ctx, host_id: str) -> dict:
    row = ctx.db.q1("SELECT * FROM hosts WHERE id=?", (host_id,))
    if row is None:
        raise ApiError(404, "not_found", f"unknown host {host_id}")
    return to_dict(row)


def _client_or_404(client_id: str) -> str:
    if client_id not in CLIENT_IDS:
        raise not_found(f"unknown client {client_id!r}（可选：{', '.join(CLIENT_IDS)}）")
    return client_id


def _registry_for(ctx: Ctx, host: dict, only: list[str] | None = None) -> ClientRegistry:
    try:
        ex = transport.executor_for_host(host)
    except Exception as e:  # noqa: BLE001
        raise ApiError(400, "transport_invalid", str(e))
    reg = ClientRegistry()
    from .clients.others import (Hysteria2ClientAdapter, MihomoClientAdapter,
                                 SingBoxClientAdapter)
    from .clients.xray import XrayClientAdapter
    classes = {
        "xray": XrayClientAdapter,
        "mihomo": MihomoClientAdapter,
        "sing-box": SingBoxClientAdapter,
        "hysteria2": Hysteria2ClientAdapter,
    }
    for cid in CLIENT_IDS:
        if only and cid not in only:
            continue
        reg.register(classes[cid](ex))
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
                "last_error": (snap.get("error") or snap.get("last_error")
                               or _first_field_error(snap)) or None,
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


def _first_field_error(snap: dict) -> str:
    errs = snap.get("field_errors") or {}
    if not isinstance(errs, dict) or not errs:
        return ""
    k, v = next(iter(errs.items()))
    return f"{k}: {v}"[:2000]


def config_payload(bundle: dict, *, reveal: bool) -> dict:
    """把 adapter 返回的配置包加工成可返回给前端的结构（脱敏在这里统一做）。

    抽成独立函数便于单测：不碰数据库、不发 HTTP。
    """
    raw = bundle.get("text") or ""
    if reveal:
        preview, redactions, keys = raw, 0, []
    else:
        red = redact_text(raw)
        preview, redactions, keys = red["text"], red["count"], red["keys"]
    files = []
    raw_bytes = 0
    for f in bundle.get("files") or []:
        size = f.get("size")
        try:
            raw_bytes += int(size or 0)
        except Exception:
            pass
        files.append({
            "path": f.get("path") or "",
            "size": size,
            "readable": bool(f.get("readable")),
            "truncated": bool(f.get("truncated")),
        })
    return {
        "client_id": bundle.get("client_id") or "",
        "install_dir": bundle.get("install_dir") or "",
        "config_path": bundle.get("config_path") or "",
        "kind": bundle.get("kind") or "",
        "read_only": True,
        "revealed": bool(reveal),
        "raw_bytes": raw_bytes or len(raw.encode("utf-8", "ignore")),
        "preview_bytes": len(preview.encode("utf-8", "ignore")),
        "preview": preview,
        "truncated": bool(any(f["truncated"] for f in files)) or "…(截断)" in preview,
        "files": files,
        "summary": bundle.get("summary") or {},
        "redacted": not reveal,
        "redactions": redactions,
        "redacted_keys": keys,
        "redaction_rules": None if reveal else redaction_rules(),
        "notes": list(bundle.get("notes") or []),
        "checked_at": util.now(),
    }


def _client_public(snap: dict) -> dict:
    """客户端列表/刷新接口的公开形状：剔除 LAN 原始 token（含内嵌 token 的 url）。"""
    out = dict(snap or {})
    lan = dict(out.get("lan") or {})
    lan.pop("token", None)
    # `url` 原始值里带 `<…>/sub/<token>`；公开接口只保留脱敏地址。
    lan["url"] = lan.get("url_masked") or ""
    out["lan"] = lan
    return out


def register(router, ctx: Ctx) -> None:

    @router.get("/api/hosts/{host_id}/clients")
    def list_clients(req: Request, host_id: str):
        host = _host_or_404(ctx, host_id)
        reg = _registry_for(ctx, host)
        out = reg.refresh_all()
        _persist(ctx, host, out["clients"])
        out["clients"] = {cid: _client_public(snap)
                          for cid, snap in (out.get("clients") or {}).items()}
        out["host"] = {"id": host["id"], "name": host["name"],
                       "transport": transport.describe(host)}
        out["client_ids"] = list(CLIENT_IDS)
        return out

    @router.post("/api/hosts/{host_id}/clients/refresh", auth="admin")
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
        out["clients"] = {cid: _client_public(snap)
                          for cid, snap in (out.get("clients") or {}).items()}
        ctx.db.audit(req.ctx["user"]["username"], "clients.refresh", target=host_id,
                     ip=req.client_ip,
                     detail={"clients": list(out["clients"].keys()),
                             "summary": out["summary"]})
        return out

    @router.post("/api/hosts/{host_id}/clients/{client_id}/refresh", auth="admin")
    def refresh_single_client(req: Request, host_id: str, client_id: str):
        """单客户端刷新：只读这一个客户端，失败只影响它自己。"""
        host = _host_or_404(ctx, host_id)
        cid = _client_or_404(client_id)
        reg = _registry_for(ctx, host, only=[cid])
        snap = reg.refresh_one(cid)
        payload = snap.to_dict()
        _persist(ctx, host, {cid: payload})
        public = _client_public(payload)
        ctx.db.audit(req.ctx["user"]["username"], "clients.refresh_one",
                     target=host_id, ip=req.client_ip,
                     detail={"client": cid, "status": payload.get("status"),
                             "node_count": payload.get("node_count")})
        return {
            "host": {"id": host["id"], "name": host["name"],
                     "transport": transport.describe(host)},
            "clients": {cid: public},
            "summary": summarize_clients({cid: snap}),
        }

    @router.get("/api/hosts/{host_id}/clients/{client_id}/config")
    def client_config(req: Request, host_id: str, client_id: str):
        """只读配置预览/摘要；默认脱敏，管理员才可 reveal=1。

        这里**只读**：不 apply 配置、不重启服务、不落库。
        """
        host = _host_or_404(ctx, host_id)
        cid = _client_or_404(client_id)
        reveal = req.q_bool("reveal")
        if reveal:
            ctx.auth.require_admin(req)   # 非管理员直接 403
        reg = _registry_for(ctx, host, only=[cid])
        adapter = reg.get(cid)
        preview_fn = getattr(adapter, "config_preview", None)
        if preview_fn is None:      # pragma: no cover - 四个适配器都实现了
            raise ApiError(501, "unsupported", f"{cid} 不支持配置预览")
        bundle = preview_fn(max_bytes=CONFIG_PREVIEW_BYTES)
        payload = config_payload(bundle, reveal=reveal)
        payload["host"] = {"id": host["id"], "name": host["name"],
                           "transport": transport.describe(host)}
        payload["evidence"] = bundle.get("evidence") or {}
        payload["target_host"] = payload["evidence"].get("target_host") or ""
        if reveal:
            ctx.db.audit(req.ctx["user"]["username"], "clients.config.reveal",
                         target=host_id, ip=req.client_ip,
                         detail={"client": cid,
                                 "config_path": payload["config_path"],
                                 "raw_bytes": payload["raw_bytes"]})
        return payload

    @router.get("/api/hosts/{host_id}/lan")
    def lan_distribution(req: Request, host_id: str):
        """局域网分发总览（与公共分享服务完全分离的独立视图）。"""
        host = _host_or_404(ctx, host_id)
        reg = _registry_for(ctx, host)
        out = reg.refresh_all()
        # 拼「能直接用」的局域网地址：真实 IP + 真实 token。
        # 只有本机（或配置了局域网地址的主机）才给可用地址；远程主机标注出来，
        # 避免在 CC 上误把公网 VPS 的分发地址当成本地链接。
        lan_ip = (to_dict(host).get("ipv4") or "").strip()
        rows = []
        for cid, snap in out["clients"].items():
            lan = snap.get("lan") or {}
            path_tpl = lan.get("path") or ""
            tok_raw = lan.get("token") or ""
            usable_host = lan_ip or ((to_dict(host).get("address") or "").strip()
                                     if (host["transport"] or "local") != "ssh" else "")
            real_url = ""
            # 只有真的读到 token 才给「可复制」的地址；读不到就留空并让 notes 说清楚，
            # 绝不返回 `<token>` 这种复制了也用不了的占位串。
            if lan.get("port") and path_tpl and usable_host and tok_raw:
                real_url = f"http://{usable_host}:{lan['port']}" + \
                    path_tpl.replace("{token}", tok_raw)
            elif lan.get("port") and not tok_raw:
                msg = "没有读到分发令牌（原项目的 token 文件缺失），无法生成可用链接"
                lan["notes"] = (str(lan.get("notes") or "") + "；" + msg).strip("；")
            masked_url = lan.get("url_masked") or ""
            rows.append({
                "client_id": cid,
                "client_status": snap.get("status"),
                "installed": bool(snap.get("installed")),
                "supported": bool(lan.get("supported")),
                "service": lan.get("service") or "",
                "status": lan.get("status") or "",
                "bind": lan.get("bind") or "",
                "port": lan.get("port"),
                "pid": lan.get("pid"),
                "url": real_url,
                "url_masked": masked_url,
                "token_ready": bool(tok_raw),
                "remote": (host["transport"] or "local") == "ssh",
                "token_masked": lan.get("token_masked") or "",
                "token_path": lan.get("token_path") or "",
                "config_path": lan.get("config_path") or "",
                "refreshed_at": lan.get("refreshed_at"),
                "last_request": lan.get("last_request") or "",
                "log_hint": lan.get("log_hint") or "",
                "notes": lan.get("notes") or "",
            })
        ctx.db.audit(req.ctx["user"]["username"], "lan.list",
                     target=host["id"], ip=req.client_ip,
                     detail={"lan_ip": lan_ip,
                             "surfaces": [r["client_id"] for r in rows if r["url"]]})
        return {"host": {"id": host["id"], "name": host["name"],
                         "lan_ip": lan_ip,
                         "transport": host["transport"] or "local",
                         "remote": (host["transport"] or "local") == "ssh"},
                "lan": rows,
                "summary": {
                    "supported": sum(1 for r in rows if r["supported"]),
                    "active": sum(1 for r in rows if r["status"] == "active"),
                    "total": len(rows),
                    "not_installed": sum(1 for r in rows if not r["installed"]),
                },
                "note": "created_at/refreshed_at 均来自目标机文件的 mtime，不是 PCC 的估算值"}


__all__ = ["register", "config_payload", "CONFIG_PREVIEW_BYTES"]
