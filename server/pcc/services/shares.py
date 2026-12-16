"""分享共享服务：list / create（单节点、聚合、通道）/ action / delete。

所有真实动作仍然走既有领域实现：

* ``builtins.BUILTINS["share.create" / "share.manage" / "share.list" / "share.health"]``
  （Share-Service HTTP 适配、owner 隔离、TTL/次数 > 0 的底层拒绝、
  原子 rotate、日志脱敏）；
* 单节点内容 = ``node_client.build`` + ``with_roles``；
* 聚合内容 = ``node_shares.build_aggregate`` / ``build_channel``；
* 格式选择/文案辅助复用 ``api_system`` 中已有函数，不另写一套格式规则。

安全默认：``ttl_hours``/``max_uses`` 缺省 24/1，显式 0/负数直接 2；列表默认
只回 ``token_hint``；完整 token/URL 只在创建回执里由调用方显式请求时保留。
审计只写元数据（不写 token/URL/内容），与 Web 分享接口的口径一致。
"""
from __future__ import annotations

from . import errors
from .errors import ServiceError

NODE_SHARE_FORMATS = ("native", "mihomo")
OWNER = "pcc"


def _noop(*_a, **_kw):
    return None


def _log_collect(logs: list):
    def log_cb(stream: str, line: str):
        logs.append(errors.sanitize_text(f"[{stream}] {line}"))
    return log_cb


def _pos_int(value, default: int, label: str) -> int:
    if value is None:
        return int(default)
    if isinstance(value, bool):
        raise ServiceError("INVALID_ARGUMENT", f"{label} 必须是正整数", exit_code=2)
    try:
        n = int(value)
    except (TypeError, ValueError):
        raise ServiceError("INVALID_ARGUMENT", f"{label} 必须是正整数",
                           exit_code=2) from None
    if n <= 0:
        raise ServiceError(
            "INVALID_ARGUMENT",
            f"{label} 必须 > 0（分享链接无认证；永久/不限次会永久泄露节点凭据，"
            "CLI 拒绝静默改成默认值）", exit_code=2)
    return n


def _formats(raw) -> list[str]:
    if raw is None:
        return list(NODE_SHARE_FORMATS)
    if isinstance(raw, str):
        raw = [x.strip() for x in raw.split(",") if x.strip()]
    if not isinstance(raw, (list, tuple)) or not raw:
        raise ServiceError("INVALID_ARGUMENT",
                           "formats 至少选择一个格式（native / mihomo）",
                           exit_code=2)
    out: list[str] = []
    for item in raw:
        fmt = str(item or "").strip()
        if fmt not in NODE_SHARE_FORMATS:
            raise ServiceError("INVALID_ARGUMENT",
                               "formats 只支持 native / mihomo", exit_code=2)
        if fmt not in out:
            out.append(fmt)
    return out


def _builtin(name: str, params: dict) -> dict:
    from .. import builtins as bi
    logs: list[str] = []
    fn = bi.BUILTINS.get(name)
    if fn is None:
        raise ServiceError("DEPENDENCY_MISSING",
                           f"missing builtin {name}", exit_code=7)
    try:
        out = fn(params, _log_collect(logs), _noop) or {}
    except ServiceError:
        raise
    except Exception as e:  # noqa: BLE001 —— Share-Service/网络/HTTP 都归为依赖不可用/内部错
        msg = errors.sanitize_text(f"{type(e).__name__}: {e}")
        low = str(e).lower()
        if "belongs to" in low:
            raise ServiceError("PERMISSION_DENIED", msg,
                               data={"builtin": name}, exit_code=6) from None
        if "could not determine the provider" in low:
            raise ServiceError("NOT_FOUND", msg,
                               data={"builtin": name}, exit_code=4) from None
        if any(s in low for s in (
                "share service", "share creation", "unreachable", "http", "not installed",
                "re-issue failed", "provider")):
            raise ServiceError("DEPENDENCY_MISSING", msg,
                               data={"builtin": name}, exit_code=7) from None
        raise ServiceError("INTERNAL", msg, data={"builtin": name},
                           exit_code=1) from None
    if isinstance(out, dict):
        out = dict(out)
        out.setdefault("logs", logs[-50:])
    return out


def _share_port() -> str:
    try:
        from .. import builtins as bi
        return str(bi._share_env().get("port") or "")
    except Exception:  # noqa: BLE001
        return ""


def _mask_record(rec: dict) -> dict:
    out = dict(rec or {})
    token = str(out.get("share_id") or out.get("token_id") or "")
    hint = (token[:8] + "..") if token else ""
    out.pop("share_id", None)
    out.pop("token_id", None)
    out.pop("url", None)
    out["token_hint"] = hint
    out["url_masked"] = f"/share/{hint}" if hint else ""
    if isinstance(out.get("meta"), dict):
        out["meta"] = out["meta"]
    return out


def mask_created_shares(shares: list) -> list:
    """CLI 未显式 --show-link 时的回执脱敏（服务层给脚本的原始值不动）。"""
    out = []
    for item in shares or []:
        if not isinstance(item, dict):
            out.append(item)
            continue
        d = dict(item)
        token = ""
        url = str(d.get("url") or "")
        if "/share/" in url:
            token = url.rsplit("/share/", 1)[1]
        token = token or str(d.get("token") or "")
        hint = (token[:8] + "..") if token else str(d.get("token_hint") or "")
        d.pop("token", None)
        d.pop("url", None)
        d["token_hint"] = hint
        if url:
            d["url_masked"] = "/share/" + hint if hint else "/share/<redacted>"
        out.append(d)
    return out


@errors.trap
def list_shares(ctx, *, provider: str | None = None,
                owner: str | None = OWNER,
                include_secrets: bool = False) -> dict:
    """列出分享；默认只看 PCC 创建的（owner=pcc），不返回完整 token。"""
    params = {}
    if owner:
        params["owner"] = str(owner)
    res = _builtin("share.list", params)
    shares = [dict(s) for s in (res.get("shares") or []) if isinstance(s, dict)]
    if provider:
        shares = [s for s in shares if str(s.get("provider") or "") == str(provider)]
    masked = shares if include_secrets else [_mask_record(s) for s in shares]
    return {"shares": masked, "count": len(masked), "owner": owner,
            "share_port": _share_port()}


def _node_by_id_or_name(ctx, *, node_id=None, name=None, project=None):
    from ..db import to_dict
    from .. import role as role_mod
    role_now = role_mod.current()
    if node_id:
        row = ctx.db.q1("SELECT * FROM nodes WHERE id=?", (str(node_id),))
        if row is None:
            raise ServiceError("NOT_FOUND", f"未知节点：{node_id}", exit_code=4)
        d = to_dict(row)
        if project and str(d.get("project_id")) != str(project):
            raise ServiceError("NOT_FOUND",
                               f"节点 {node_id} 不属于内核 {project}", exit_code=4)
        return d
    if not name:
        raise ServiceError("INVALID_ARGUMENT", "需要 --node 或 --node-id", exit_code=2)
    where, args = ["name=?", "role=?"], [str(name), role_now]
    if project:
        where.append("project_id=?")
        args.append(str(project))
    rows = ctx.db.q("SELECT * FROM nodes WHERE " + " AND ".join(where), args)
    if not rows:
        rows = ctx.db.q("SELECT * FROM nodes WHERE node_key=? AND role=?" +
                        (" AND project_id=?" if project else ""),
                        [str(name), role_now] + ([str(project)] if project else []))
    if not rows:
        raise ServiceError("NOT_FOUND", f"节点不存在：{name!r}", exit_code=4)
    if len(rows) > 1:
        raise ServiceError("CONFLICT",
                           f"名字 {name!r} 匹配到多个节点，请加 --kernel 或用 --node-id",
                           data={"matches": [r["id"] for r in rows]}, exit_code=5)
    return to_dict(rows[0])


def _audit(ctx, actor: str, ip: str, action: str, target: str, detail: dict) -> None:
    try:
        ctx.db.audit(actor or "cli", action, target=target, ip=ip or "",
                     detail=detail)
    except Exception:  # noqa: BLE001 —— 审计失败不假装业务失败
        pass


@errors.trap
def create_node(ctx, *, node_id: str | None = None, name: str | None = None,
                project: str | None = None, ttl_hours=24, max_uses=1,
                formats=None, actor: str = "cli", ip: str = "") -> dict:
    """单节点分享（内容来自内核产物；格式/次数/TTL 校验与 Web 同一口径）。"""
    from .. import api_system, node_client
    from .. import role as role_mod
    role_mod.require_capability("share.manage")
    node = _node_by_id_or_name(ctx, node_id=node_id, name=name, project=project)
    project = str(node.get("project_id") or "")
    if project not in ("xray", "mihomo", "sing-box", "hysteria2"):
        raise ServiceError("INVALID_ARGUMENT", f"未知内核：{project}", exit_code=2)
    ttl = _pos_int(ttl_hours, 24, "有效期（ttl_hours）")
    uses = _pos_int(max_uses, 1, "最大使用次数（max_uses）")
    fmts = _formats(formats)
    from .. import nodename
    name_disp, _source = nodename.dispatch_name(node)
    aliases = [str(node.get("name") or ""), str(node.get("node_key") or "")]
    cfg = node_client.build(project, name_disp or str(node.get("name")
                                                    or node.get("node_key") or ""),
                            aliases=aliases)
    if not cfg.get("ok"):
        raise ServiceError("DEPENDENCY_MISSING",
                           str(cfg.get("reason") or "读不到这个节点的客户端产物"),
                           data={"project": project}, exit_code=7)
    artifacts = node_client.with_roles(project, cfg.get("formats") or [])
    plan = []
    seen: set[int] = set()
    for fmt in fmts:
        artifact = api_system._node_share_artifact(project, artifacts, fmt)
        if artifact is None or id(artifact) in seen:
            continue
        seen.add(id(artifact))
        plan.append((fmt, artifact,
                     api_system._node_share_label(project, fmt, artifact)))
    if not plan:
        raise ServiceError(
            "DEPENDENCY_MISSING",
            "这个节点没有可发布的格式（请求 " + " / ".join(fmts)
            + "）；不会拿别的格式或别的节点顶替",
            data={"project": project, "formats": fmts}, exit_code=7)
    node_name = str(node.get("name") or name_disp or node.get("node_key") or "")
    shares: list[dict] = []
    for fmt, artifact, label in plan:
        meta = {"node": node_name, "project": project, "format": fmt,
                "kernel": project, "owner": OWNER, "tag": node_name,
                "scope": "single-node"}
        res = _builtin("share.create", {
            "provider": project, "type": "node",
            "content": str(artifact.get("content") or ""),
            "content_type": api_system._node_share_content_type(project, fmt, artifact),
            "ttl": ttl, "max_uses": uses, "meta": meta})
        token = str(res.get("token") or "")
        url = str(res.get("url") or "")
        if not token or not url:
            raise ServiceError("DEPENDENCY_MISSING",
                               f"分享服务创建「{label}」后没有返回 token/链接",
                               data={"project": project, "format": fmt},
                               exit_code=7)
        item = {"format": fmt, "label": label, "url": url}
        payload = res.get("response") if isinstance(res.get("response"), dict) else {}
        if payload.get("expires_at") is not None:
            item["expires_at"] = payload.get("expires_at")
        if payload.get("max_uses") is not None:
            item["max_uses"] = payload.get("max_uses")
        shares.append(item)
    _audit(ctx, actor, ip, "node.share_create", str(node.get("id") or ""),
           {"project": project, "node": node_name, "ttl_hours": ttl,
            "max_uses": uses, "formats": [s["format"] for s in shares], "ok": True})
    return {"ok": True, "node": node_name, "project": project,
            "ttl_hours": ttl, "max_uses": uses, "shares": shares,
            "share_port": _share_port(), "idempotent": False}


@errors.trap
def create_aggregate(ctx, *, project: str, all_scope: bool = False,
                     node_ids=None, ttl_hours=24, max_uses=1, formats=None,
                     actor: str = "cli", ip: str = "") -> dict:
    """多节点/全部节点聚合分享（复用 node_shares.build_aggregate）。"""
    from .. import api_system, node_shares, role as role_mod
    role_mod.require_capability("share.manage")
    p = str(project or "").strip()
    if p not in node_shares.KERNELS:
        raise ServiceError("INVALID_ARGUMENT",
                           "project 只能是 " + " / ".join(node_shares.KERNELS),
                           exit_code=2)
    ttl = _pos_int(ttl_hours, 24, "有效期（ttl_hours）")
    uses = _pos_int(max_uses, 1, "最大使用次数（max_uses）")
    fmts = _formats(formats)
    from ..db import to_dict
    if all_scope:
        rows = ctx.db.q("SELECT * FROM nodes WHERE project_id=? AND role='server' "
                        "ORDER BY created_at, id", (p,))
        if not rows:
            raise ServiceError("INVALID_ARGUMENT",
                               "当前内核没有节点，不能用「全部节点」分享", exit_code=2)
        nodes = [to_dict(r) for r in rows]
        scope = "all"
    else:
        ids = []
        for raw in (node_ids or []):
            nid = str(raw or "").strip()
            if nid and nid not in ids:
                ids.append(nid)
        if not ids:
            raise ServiceError("INVALID_ARGUMENT",
                               "请求必须带 all 或 node_ids（至少一个节点）", exit_code=2)
        ph = ",".join("?" for _ in ids)
        rows = ctx.db.q("SELECT * FROM nodes WHERE project_id=? AND role='server' "
                        f"AND id IN ({ph})", (p, *ids))
        found = {str(to_dict(r).get("id")): to_dict(r) for r in rows}
        missing = [nid for nid in ids if nid not in found]
        if missing:
            raise ServiceError("INVALID_ARGUMENT",
                               "节点不存在或不属于当前内核：" + "、".join(missing),
                               exit_code=2)
        nodes = [found[nid] for nid in ids]
        scope = "node"
    try:
        artifacts = node_shares.build_aggregate(p, nodes, all_scope, fmts)
    except node_shares.ContentUnavailable as e:
        raise ServiceError("DEPENDENCY_MISSING", str(e), exit_code=7) from None
    label = (f"全部 {len(nodes)} 个节点" if scope == "all"
             else f"已选 {len(nodes)} 个节点")
    shares: list[dict] = []
    for artifact in artifacts:
        fmt = str(artifact.get("format") or "")
        fmt_label = str(artifact.get("label") or fmt)
        meta = {"node": label, "project": p, "format": fmt, "kernel": p,
                "owner": OWNER, "tag": label,
                "scope": "all-nodes" if scope == "all" else "selected-nodes"}
        res = _builtin("share.create", {
            "provider": p, "type": "node",
            "content": str(artifact.get("content") or ""),
            "content_type": str(artifact.get("content_type") or ""),
            "ttl": ttl, "max_uses": uses, "meta": meta})
        token = str(res.get("token") or "")
        url = str(res.get("url") or "")
        if not token or not url:
            raise ServiceError("DEPENDENCY_MISSING",
                               f"分享服务创建「{fmt_label}」后没有返回 token/链接",
                               exit_code=7)
        item = {"format": fmt, "label": fmt_label, "url": url}
        payload = res.get("response") if isinstance(res.get("response"), dict) else {}
        if payload.get("expires_at") is not None:
            item["expires_at"] = payload.get("expires_at")
        if payload.get("max_uses") is not None:
            item["max_uses"] = payload.get("max_uses")
        shares.append(item)
    _audit(ctx, actor, ip, "node.share_create",
           f"{p}/{'all' if all_scope else 'selected'}",
           {"project": p, "scope": scope, "node_count": len(nodes),
            "ttl_hours": ttl, "max_uses": uses,
            "formats": [s["format"] for s in shares], "ok": True})
    return {"ok": True, "project": p, "scope": scope, "node": label,
            "node_count": len(nodes), "ttl_hours": ttl, "max_uses": uses,
            "shares": shares, "share_port": _share_port(), "idempotent": False}


@errors.trap
def create_channel(ctx, *, channel: str, ttl_hours=24, max_uses=1,
                   actor: str = "cli", ip: str = "") -> dict:
    """订阅通道内容分享（如 mihomo-all；复用 node_shares.build_channel）。"""
    from .. import api_system, node_shares, sub_content, role as role_mod
    role_mod.require_capability("share.manage")
    ch = str(channel or "").strip()
    if ch not in sub_content.CHANNELS:
        raise ServiceError("INVALID_ARGUMENT",
                           "channel 只能是 " + " / ".join(sub_content.CHANNELS),
                           exit_code=2)
    ttl = _pos_int(ttl_hours, 24, "有效期（ttl_hours）")
    uses = _pos_int(max_uses, 1, "最大使用次数（max_uses）")
    try:
        artifact = node_shares.build_channel(ch)
    except node_shares.ContentUnavailable as e:
        raise ServiceError("DEPENDENCY_MISSING", str(e), exit_code=7) from None
    label = str(artifact.get("label") or ch)
    meta = {"node": label, "project": ch, "format": ch, "kernel": ch,
            "scope": "channel", "owner": OWNER, "tag": ch}
    res = _builtin("share.create", {
        "provider": ch, "type": "node",
        "content": str(artifact.get("content") or ""),
        "content_type": str(artifact.get("content_type") or ""),
        "ttl": ttl, "max_uses": uses, "meta": meta})
    token = str(res.get("token") or "")
    url = str(res.get("url") or "")
    if not token or not url:
        raise ServiceError("DEPENDENCY_MISSING",
                           f"分享服务创建「{label}」后没有返回 token/链接",
                           exit_code=7)
    item = {"format": ch, "label": label, "url": url}
    payload = res.get("response") if isinstance(res.get("response"), dict) else {}
    if payload.get("expires_at") is not None:
        item["expires_at"] = payload.get("expires_at")
    if payload.get("max_uses") is not None:
        item["max_uses"] = payload.get("max_uses")
    _audit(ctx, actor, ip, "content.share_create", ch,
           {"channel": ch, "content_format": artifact.get("content_format"),
            "count": artifact.get("count"), "ttl_hours": ttl,
            "max_uses": uses, "formats": [ch], "ok": True})
    return {"ok": True, "channel": ch, "label": label, "format": ch,
            "content_format": artifact.get("content_format"),
            "count": artifact.get("count"),
            "sources": artifact.get("sources") or [],
            "updated_at": artifact.get("updated_at"),
            "ttl_hours": ttl, "max_uses": uses, "shares": [item],
            "share_port": _share_port(), "idempotent": False}


@errors.trap
def action(ctx, *, op: str, token: str, provider: str = "",
           owner: str | None = OWNER, actor: str = "cli", ip: str = "") -> dict:
    """分享操作（disable/enable/revoke/delete/regenerate），复用 share.manage。"""
    from .. import role as role_mod
    role_mod.require_capability("share.manage")
    op = str(op or "").strip().lower()
    if op not in ("disable", "enable", "revoke", "delete", "regenerate"):
        raise ServiceError("INVALID_ARGUMENT", f"不支持的分享操作：{op}",
                           exit_code=2)
    token = str(token or "").strip()
    if not token:
        raise ServiceError("INVALID_ARGUMENT", "需要分享 token（--token）", exit_code=2)
    params = {"op": op, "share_id": token}
    if provider:
        params["provider"] = str(provider)
    if owner:
        params["owner"] = str(owner)
    res = _builtin("share.manage", params)
    if op == "delete" and int(res.get("status") or 0) == 404:
        raise ServiceError("NOT_FOUND",
                           f"分享不存在（token {token[:8]}..）", exit_code=4)
    if not res.get("ok"):
        raise ServiceError("INTERNAL",
                           f"分享操作 {op} 未成功（HTTP {res.get('status')}）",
                           data={"op": op, "token_hint": token[:8] + "..",
                                 "status": res.get("status")}, exit_code=1)
    # 审计只写 token 前缀与 provider/op，不写完整 token/URL。
    _audit(ctx, actor, ip, f"share.{op}",
           f"{provider or 'share-service'}/{token[:8]}..",
           {"op": op, "provider": provider, "owner": owner, "ok": True})
    out = dict(res)
    out["op"] = op
    out["token_hint"] = token[:8] + ".."
    # 去掉可能回显的敏感字段；regenerate 的新链接由调用方按需决定是否展示。
    for key in ("share_id",):
        out.pop(key, None)
    return out


@errors.trap
def delete(ctx, *, token: str, provider: str = "", owner: str | None = OWNER,
           actor: str = "cli", ip: str = "") -> dict:
    return action(ctx, op="delete", token=token, provider=provider,
                  owner=owner, actor=actor, ip=ip)


@errors.trap
def health(ctx) -> dict:
    res = _builtin("share.health", {})
    return res
