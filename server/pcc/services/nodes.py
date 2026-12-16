"""节点共享服务：list / schema / create / delete。

复用现有实现，不复制业务规则：

* list / schema：直接查 ``nodes`` 表（与 ``/api/nodes`` 相同的过滤口径）和
  ``node_schema.get``（内核自报字段表）；
* create：编排实现从 ``api_install`` 原样搬到这里（``create_node_with_params``），
  Web ``POST /api/nodes/create`` 与 CLI 共用这一份；底层仍调
  ``node_schema.create`` / ``argo_attach`` / ``node_client`` / ``inventory``；
* delete：复用 ``api_system._dispatch_node_delete``（节点删除/清理幽灵行/审计
  的唯一实现）。该函数仍位于 API 模块，本服务只提供 request-free 入口
  （显式 actor/ip），用最小身份载体转交；彻底搬出 API 模块列为 P2。
"""
from __future__ import annotations

import os
import secrets

from .. import argo_attach, inventory, kernelcli, node_client, node_schema, \
    role as role_mod
from ..context import Ctx
from ..util import ApiError, bad_request
from . import errors
from . import cdn as cdn_mod
from .errors import ServiceError

KERNELS = ("xray", "mihomo", "sing-box", "hysteria2")


def _attach_path(doc: dict, params: dict) -> dict:
    """挂 Argo 的节点必须有非根 path：字段表支持时自动补一个随机口令。

    path 是客户端入口口令（会出现在分享链接里），这里只负责"没填就补"；
    补出来的值**不写审计**（审计里脱敏成 ***）。字段表没有 path 就不猜，
    由创建后读回的真实值决定能不能登记。
    """
    field = node_schema.field_index(doc).get("path")
    if not field or field.get("derived"):
        return params
    current = params.get("path")
    if current not in (None, "") and str(current).strip() not in ("", "/"):
        return params
    if not node_schema.is_visible(field, node_schema.effective_values(doc, params)):
        return params
    out = dict(params)
    out["path"] = "/" + secrets.token_hex(12)
    return out


def _register_landing(db, project: str, res: dict, attach_req: dict) -> dict:
    """Argo 挂上之后，把节点真实 path/port 登记进 ``landing.proxies``，并给出 ready。

    任何一步不成立都写进 ``reason``（不静默）：path 为空/根路径、端口读不到、
    landing 没在跑、Argo 回源端口与 landing 不一致。节点已经建好是既有事实。
    """
    from .. import landing

    argo = res.get("argo") if isinstance(res.get("argo"), dict) else {}
    base = {"ok": False, "registered": False, "source": "",
            "path_sha256": "", "reason": ""}
    if not argo.get("ok"):
        base["reason"] = "Argo 没挂上，未登记 landing 反代"
        return base
    info = landing.node_proxy_info(project, str(res.get("node") or ""), fallback=res)
    base["source"] = info.get("source") or ""
    path = info.get("path") or ""
    if not landing.normalize_bind_path(path):
        base["reason"] = ("未登记：" + (info.get("reason")
                                    or "节点 path 为空或是根路径 /（/ 归 landing 静态页）"))
        return base
    if not info.get("port"):
        base["reason"] = "未登记：" + (info.get("reason") or "读不到节点端口")
        return base
    try:
        eff = res.get("effective") if isinstance(res.get("effective"), dict) else {}
        tls_cert = (info.get("tls_cert")
                    or eff.get("cert_file") or eff.get("certificate_path")
                    or eff.get("cert_path") or "")
        if not tls_cert:
            c = eff.get("cert")
            if isinstance(c, str) and c.startswith("/") and "auto" not in c:
                tls_cert = c
        if tls_cert and not os.path.isfile(str(tls_cert)):
            # 路径存在不代表证书真的可读；不把缺失文件当成 pin（否则会假 ready）。
            tls_cert = ""
        landing.register_node_proxy(
            db, project=project, node=str(res.get("node") or ""), path=path,
            port=info["port"], scheme=info.get("scheme") or "http",
            sni=info.get("sni") or "", host=attach_req.get("host") or "",
            tls_cert=str(tls_cert or ""))
        base["tls_pinned"] = bool(tls_cert)
    except ApiError as e:
        base["reason"] = "未登记：" + e.message
        return base
    base["registered"] = True
    base["path_sha256"] = landing.proxy_log_path(path).rsplit("/", 1)[-1]
    st = landing.status(db)
    origin_port, origin_why = landing.tunnel_origin_port(
        attach_req.get("tunnel") or "default")
    base["landing_port"] = st.get("port")
    base["argo_origin_port"] = origin_port
    if not st.get("running"):
        base["reason"] = "已登记，但 landing 没在运行（公网会 502）"
        return base
    if origin_port is None:
        base["reason"] = "已登记，但" + (origin_why or "读不到 Argo 回源端口")
        return base
    if int(origin_port) != int(st.get("port") or 0):
        base["reason"] = (f"已登记，但 Argo 回源端口 {origin_port} 与 landing 端口 "
                          f"{st.get('port')} 不一致（公网会 502）")
        return base
    base["ok"] = True
    if (info.get("scheme") == "https" and not base.get("tls_pinned")):
        # 不再用 CERT_NONE 兜底：没有节点证书路径就无法做 pin，请求会明确 502。
        base["ok"] = False
        base["reason"] = ("已登记，但节点走 HTTPS 且没有证书 pin（证书路径不可得）；"
                          "landing 不会关闭 TLS 校验，回源会 502。请用 "
                          "landing.proxies 的 tls_cert 指定节点证书")
    return base


def _mask_params(doc: dict | None, params: dict | None) -> dict:
    """审计里的参数：密钥类字段只记"填没填"，不记值（真源同 node_schema）。"""
    return node_schema.mask_params(doc if isinstance(doc, dict) else {}, params)


def create_node_with_params(ctx: Ctx, body, *, actor: str = "cli",
                            ip: str = "") -> dict:
    """按内核字段表建一个节点（request-free 共享实现）。

    Web 的 ``POST /api/nodes/create`` 与 CLI ``pcc node create`` 共用这一份
    编排：schema 校验、同一时间只允许一个节点创建任务、可选挂 Argo、审计
    （不写 token/密钥）、创建后刷新节点台账、回读该节点客户端配置。
    ``body`` 与 HTTP JSON 同形：``{project, proto, params, attach_argo?}``。
    """
    if not role_mod.is_server():
        raise ApiError(403, "role_mismatch", "建节点只在 Server 角色下执行")
    if not isinstance(body, dict):
        raise bad_request("请求体必须是 JSON 对象")
    project = (body.get("project") or "").strip()
    proto = (body.get("proto") or "").strip()
    params = body.get("params")
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise bad_request("params 必须是 JSON 对象（{字段: 值}）")
    # `attach_argo` 允许放顶层，也允许混在 params 里（老前端/脚本两种写法都认）：
    # 它是 PCC 自己的开关，不是内核字段 —— 必须从 params 里摘掉，
    # 否则 node_schema.validate 会把它当"未知参数"拒掉。
    raw_attach = body.get("attach_argo")
    if raw_attach is None and "attach_argo" in params:
        raw_attach = params.get("attach_argo")
    # `cdn` 同样是 PCC 自己的请求字段（Web/CLI 共用），不是内核字段。
    raw_cdn = body.get("cdn")
    if raw_cdn is None and "cdn" in params:
        raw_cdn = params.get("cdn")
    params = {k: v for k, v in params.items()
              if str(k) not in ("attach_argo", "cdn")}
    cdn_req = None
    if raw_cdn is not None:
        cdn_req = cdn_mod.parse_request(raw_cdn)
        cdn_mod.preflight_mode(cdn_req)
        if raw_attach is not None:
            raise ApiError(400, "invalid_argument",
                           "cdn 与 attach_argo 只能二选一（--cdn 已包含挂 Argo 编排）",
                           {"cdn": cdn_req, "attach_argo": True})
    attach_req = None
    if raw_attach is not None:
        try:
            attach_req = argo_attach.parse_request(raw_attach)
        except argo_attach.AttachError as e:
            raise ApiError(400, "invalid_argument", str(e),
                           {"field": e.field, "attach_argo": True}) from None
    target = f"{project}/{proto}"

    def _scrub(value, secret: str):
        if not secret or secret == "/":
            return value
        if isinstance(value, str):
            return value.replace(secret, "***")
        if isinstance(value, list):
            return [_scrub(v, secret) for v in value]
        if isinstance(value, dict):
            return {k: _scrub(v, secret) for k, v in value.items()}
        return value

    def _audit(result: str, detail: dict) -> None:
        secret = str(params.get("path") or "") if (attach_req or cdn_req) else ""
        ctx.db.audit(actor, "nodes.custom.create", target=target,
                     result=result, ip=ip,
                     detail=_scrub(detail, secret))

    # 先取字段表（有缓存）：同源校验 + 审计脱敏都用同一份，不再各写一套规则
    doc = node_schema.get(project, proto)

    def _audit_params(p: dict) -> dict:
        out = _mask_params(doc, p)
        # path 是客户端入口口令：attach_argo 这条路上审计里也不许留明文
        if ((attach_req or cdn_req) and isinstance(out, dict)
                and "path" in out):
            out["path"] = "***"
        return out
    # 挂 Argo 的**硬判据**：在真建节点之前判，不合格就整单拒（不留下半成品）。
    # 白名单只看"内核自己说的话"（预置 / 字段默认值 / 本次参数），不另存一份。
    attach_plan = None
    if attach_req:
        expect = argo_attach.expected(doc, params)
        verdict = argo_attach.judge(project, proto, **expect)
        if not verdict["eligible"]:
            _audit("ineligible", {"project": project, "proto": proto,
                                  "params": _audit_params(params),
                                  "attach_argo": attach_req,
                                  "eligible": False,
                                  "reason": verdict["reason"]})
            raise ApiError(
                400, "invalid_argument",
                f"这个组合不能挂 Argo：{verdict['reason']}",
                {"eligible": False, "reason": verdict["reason"],
                 "project": project, "proto": proto,
                 "transport": verdict["transport"],
                 "security": verdict["security"],
                "data": {"eligible": False, "reason": verdict["reason"]}}) from None
        attach_plan = (expect, verdict)
    # `--cdn`：模式拒绝/auto 探测/回环参数/Argo 资格都在建节点之前判完；
    # 不合格或未就绪且没有 fallback skip 时整单拒绝（不留“假装挂上”的节点）。
    cdn_plan = None
    if cdn_req is not None:
        try:
            params, cdn_plan = cdn_mod.prepare(doc, project, proto, params,
                                               cdn_req)
        except ApiError as e:
            _audit("ineligible" if e.code == "argo_ineligible" else "rejected",
                   {"project": project, "proto": proto,
                    "params": _audit_params(params),
                    "cdn": cdn_req, "reason": e.message})
            raise
        if cdn_plan.get("mode") == "argo":
            attach_req = cdn_plan["attach_req"]
            attach_plan = (cdn_plan["expected"], cdn_plan["verdict"])
    if attach_req and attach_plan:
        # 挂 Argo 的节点必须有非根 path：schema 支持就自动补随机值（进了 params
        # 才会同时落到节点配置、分享链接与订阅里），不支持就留给创建后读回判定。
        params = _attach_path(doc, params)
    try:
        with node_schema.exclusive(project=project, proto=proto, actor=actor):
            res = node_schema.create(project, proto, params, schema=doc)
    except node_schema.Unsupported as e:
        _audit("unsupported", {"project": project, "proto": proto,
                               "params": _audit_params(params),
                               "reason": e.reason, "code": e.code})
        raise ApiError(409, "unsupported",
                       f"{project} 不能按字段表建节点：{e.reason}",
                       {"project": project, "proto": proto,
                        "reason": e.reason, "code": e.code}) from None
    except node_schema.ParamsError as e:
        _audit("error", {"project": project, "proto": proto,
                         "params": _audit_params(params),
                         "errors": e.errors})
        raise ApiError(400, "invalid_argument", str(e),
                       {"errors": e.errors}) from None
    except kernelcli.CliError as e:
        status = node_schema.KCTL_STATUS.get(e.code, 500)
        _audit("error", {"project": project, "proto": proto,
                         "params": _audit_params(params),
                         "code": e.code, "message": e.message})
        raise ApiError(status, (e.code or "internal").lower(),
                       f"内核拒绝建节点（{e.code}）：{e.message or '没有给出原因'}",
                       {"kctl_code": e.code,
                        "kctl_message": e.message}) from None
    # 节点已经建好：这一步只做"附加动作"，失败只写进回执，不回滚、不报错。
    if attach_req and attach_plan:
        res["argo"] = argo_attach.attach_result(
            res, project=project, proto=proto,
            tunnel_name=attach_req["tunnel"], host=attach_req["host"],
            expected_values=attach_plan[0], params=params)
        # 挂上之后才登记 landing 反代：读回真实 path/port，失败写进回执。
        try:
            res["argo"]["landing"] = _register_landing(ctx.db, project, res,
                                                       attach_req)
        except Exception as e:              # noqa: BLE001 —— 附加动作不反噬建节点
            res["argo"]["landing"] = {
                "ok": False, "registered": False, "reason":
                f"登记 landing 反代时出错（{type(e).__name__}）；节点已创建"}
        res["argo"]["ready"] = bool(res["argo"].get("ok")
                                    and res["argo"]["landing"].get("ok"))
    if cdn_req is not None:
        res["cdn"] = cdn_mod.receipt(cdn_plan or {}, res,
                                     project=project, proto=proto)
    # 节点已写进内核，但 DB 台账是快照：立刻重扫本机，否则刚建的节点
    # 在「节点」列表里看不到（用户会以为没建成；RN 2026-12-15 复现）。
    try:
        host = (ctx.db.q1("SELECT * FROM hosts WHERE kind='local' LIMIT 1")
                or ctx.db.q1("SELECT * FROM hosts LIMIT 1"))
        if host is not None:
            res["rescan"] = inventory.scan_host(ctx, dict(host)) or {}
        else:
            res["rescan"] = {"ok": False, "reason": "找不到本机 host 行，未能刷新节点台账"}
    except Exception as e:  # noqa: BLE001 —— 刷新失败不回滚已建好的节点
        res["rescan"] = {"ok": False,
                         "reason": f"{type(e).__name__}: {e}"}
    # 「在哪里建的，就在哪里拿配置」：回执直接带上这个节点自己的客户端配置。
    # 构建失败只写 `ok:false + reason`，不影响创建结果；client 里含密钥真值，
    # **绝不写进审计**（审计只记 node/port 这些元数据）。
    try:
        created_node = str(res.get("node") or "").strip()
        res["client"] = (node_client.build(project, created_node)
                         if created_node else
                         {"ok": False,
                          "reason": "内核回执里没有节点名，取不到这个节点的客户端配置"})
    except Exception as e:  # noqa: BLE001 —— 附加展示不反噬建节点
        res["client"] = {"ok": False,
                         "reason": f"读取客户端配置时出错（{type(e).__name__}）；节点已创建"}
    # CDN 请求（非 fallback skip）：节点已建但 CDN 未生效 → 明确失败（非 0/409），
    # 回执里保留 applied=false 与真实原因；不把“节点在”说成“CDN 挂好了”。
    if (cdn_req is not None and cdn_plan is not None
            and cdn_plan.get("mode") == "argo"
            and not res["cdn"]["applied"]
            and cdn_plan.get("fallback") != "skip"):
        _audit("cdn_not_applied",
               {"project": project, "proto": proto,
                "params": _audit_params(params), "cdn": cdn_req,
                "node": res.get("node"), "port": res.get("port"),
                "cdn_receipt": res["cdn"]})
        raise ApiError(
            409, "cdn_not_applied",
            f"节点已创建，但 CDN 未生效：{res['cdn'].get('reason') or '未知原因'}",
            {"node_created": True, "node": res.get("node"),
             "port": res.get("port"), "cdn": res["cdn"]})
    _audit("ok", {"project": project, "proto": proto,
                  "params": _audit_params(params),
                  "node": res.get("node"), "port": res.get("port"),
                  "used_defaults": res.get("used_defaults"),
                  "attach_argo": attach_req or {},
                  "argo": res.get("argo") or {},
                  "cdn": res.get("cdn") or {}})
    return res


def _validate_kernel(project: str) -> str:
    p = str(project or "").strip()
    if p not in KERNELS:
        raise ServiceError("INVALID_ARGUMENT",
                           f"未知内核：{project!r}（可用：{' / '.join(KERNELS)}）",
                           exit_code=2)
    return p


@errors.trap
def list_nodes(ctx, *, project: str | None = None,
               role: str | None = None) -> dict:
    """当前角色/内核的节点台账（只读）。"""
    cur = role_mod.current()
    role_filter = (role or cur).strip()
    if role_filter != cur:
        raise ServiceError("PERMISSION_DENIED",
                           f"本实例角色是 {cur}，不能查询 {role_filter} 侧节点",
                           exit_code=6)
    where = ["n.role=?", "n.project_id IN (" + ",".join("?" for _ in KERNELS) + ")"]
    args: list = [role_filter, *KERNELS]
    if project:
        p = _validate_kernel(project)
        where.append("n.project_id=?")
        args.append(p)
    sql = ("SELECT n.*, h.name AS host_name FROM nodes n "
           "LEFT JOIN hosts h ON h.id=n.host_id WHERE " + " AND ".join(where)
           + " ORDER BY n.project_id, n.name, n.node_key LIMIT 2000")
    rows = []
    from ..db import to_dict
    for r in ctx.db.q(sql, args):
        d = to_dict(r)
        # 节点表存的是索引，不该带出内核配置内容/凭据；保留展示字段。
        rows.append({k: d.get(k) for k in (
            "id", "host_id", "host_name", "project_id", "role", "node_key",
            "name", "protocol", "transport", "security", "address", "port",
            "status", "config_state", "share_state", "created_at", "updated_at")})
    counts: dict[str, int] = {}
    for row in rows:
        counts[row["project_id"]] = counts.get(row["project_id"], 0) + 1
    return {"role": cur, "nodes": rows, "count": len(rows), "counts": counts}


@errors.trap
def schema(ctx, project: str, proto: str | None = None, *,
           refresh: bool = False) -> dict:
    """内核自报字段表（只读；缺 proto 时给可用协议列表，不猜字段）。"""
    p = _validate_kernel(project)
    proto = str(proto or "").strip()
    if not proto:
        from .. import node_run
        protocols = []
        try:
            protocols = list(node_run.node_protocols(p) or [])
        except Exception as e:  # noqa: BLE001
            raise ServiceError("DEPENDENCY_MISSING",
                               f"读取 {p} 可用协议失败：{type(e).__name__}: {e}",
                               data={"project": p}, exit_code=7) from None
        return {"supported": False, "project": p, "proto": "",
                "protocols": protocols, "fields": [], "presets": [],
                "reason": "未指定 --proto；请从 protocols 中选择一个协议",
                "code": "PROTO_REQUIRED"}
    doc = node_schema.get(p, proto, refresh=bool(refresh))
    doc = dict(doc or {})
    if not doc.get("supported"):
        # 字段表不可用是"内核没给能力"，CLI 映射 3；若原因只是暂时读不到也保留 reason。
        doc["_codex"] = "UNSUPPORTED"
    return doc


@errors.trap
def create(ctx, project: str, proto: str, params: dict | None = None, *,
           actor: str = "cli", ip: str = "", attach_argo=None,
           cdn=None, dry_run: bool = False) -> dict:
    """自定义建节点：Web 与 CLI 共用 ``create_node_with_params``。"""
    p = _validate_kernel(project)
    proto = str(proto or "").strip()
    if not proto:
        raise ServiceError("INVALID_ARGUMENT", "缺少 --proto", exit_code=2)
    params = dict(params or {})
    cdn_req = None
    if cdn is not None:
        if not role_mod.is_server():
            raise ServiceError("PERMISSION_DENIED",
                               "CDN 节点创建只在 Server 角色下执行", exit_code=6)
        cdn_req = cdn_mod.parse_request(cdn)
        cdn_mod.preflight_mode(cdn_req)
    if dry_run:
        doc = node_schema.get(p, proto)
        if not doc.get("supported"):
            raise ServiceError(
                "UNSUPPORTED",
                f"{p}/{proto} 不支持按字段表创建：{doc.get('reason') or '内核未提供 schema'}",
                data={"project": p, "proto": proto, "schema": doc}, exit_code=3)
        cdn_preview = None
        if cdn_req is not None:
            params, cplan = cdn_mod.prepare(doc, p, proto, params, cdn_req)
            cdn_preview = {
                "requested": cplan.get("requested"),
                "mode": cplan.get("mode"),
                "fallback": cplan.get("fallback"),
                "applied": False,
                "degraded": bool(cplan.get("degraded")),
                "reason": str(cplan.get("reason") or ""),
                "loopback": cplan.get("loopback"),
                "would_attach": cplan.get("attach_req"),
            }
        try:
            clean, errs = node_schema.validate(doc, params)
        except Exception as e:  # noqa: BLE001
            raise errors.from_exception(e) from None
        if errs:
            raise ServiceError("INVALID_ARGUMENT", "参数校验未通过",
                               data={"project": p, "proto": proto,
                                     "errors": errs, "schema": doc}, exit_code=2)
        out = {"ok": True, "dry_run": True, "project": p, "proto": proto,
               "params": node_schema.mask_params(doc, clean),
               "submitted": sorted(clean), "schema_supported": True,
               "would_call": "kctl server node create --proto <p> --params <json>",
               "note": "dry-run 未调用内核、未写节点/审计"}
        if cdn_preview is not None:
            out["cdn"] = cdn_preview
        return out
    body = {"project": p, "proto": proto, "params": params}
    if attach_argo is not None:
        body["attach_argo"] = attach_argo
    if cdn is not None:
        body["cdn"] = cdn
    return create_node_with_params(ctx, body, actor=actor, ip=ip)


def _find_node(ctx, *, node_id: str | None, project: str | None,
               name: str | None, role: str):
    row = None
    if node_id:
        row = ctx.db.q1("SELECT * FROM nodes WHERE id=?", (str(node_id),))
        if row is None:
            raise ServiceError("NOT_FOUND", f"未知节点：{node_id}", exit_code=4)
        if project and str(row["project_id"]) != project:
            raise ServiceError("NOT_FOUND",
                               f"节点 {node_id} 不属于内核 {project}", exit_code=4)
        if role and str(row["role"]) != role:
            raise ServiceError("NOT_FOUND",
                               f"节点 {node_id} 不属于当前角色 {role}", exit_code=4)
        from ..db import to_dict
        return to_dict(row)
    if not name:
        raise ServiceError("INVALID_ARGUMENT", "需要 --id 或 --name", exit_code=2)
    where = ["n.name=?", "n.role=?"]
    args: list = [str(name), role]
    if project:
        where.append("n.project_id=?")
        args.append(project)
    rows = [r for r in ctx.db.q(
        "SELECT n.* FROM nodes n WHERE " + " AND ".join(where), args)]
    if not rows:
        # node_key 兜底（xray 的 node_key 是片段文件名，UI 也可能按它引用）
        where2 = ["n.node_key=?", "n.role=?"]
        args2: list = [str(name), role]
        if project:
            where2.append("n.project_id=?")
            args2.append(project)
        rows = [r for r in ctx.db.q(
            "SELECT n.* FROM nodes n WHERE " + " AND ".join(where2), args2)]
    if not rows:
        return None
    if len(rows) > 1:
        raise ServiceError(
            "CONFLICT",
            f"名字 {name!r} 匹配到 {len(rows)} 个节点；请改用 --id 或加 --kernel",
            data={"matches": [r["id"] for r in rows]}, exit_code=5)
    from ..db import to_dict
    return to_dict(rows[0])


@errors.trap
def delete(ctx, *, node_id: str | None = None, project: str | None = None,
           name: str | None = None, role: str | None = None,
           actor: str = "cli", ip: str = "", confirm: str | None = None,
           yes: bool = False, if_exists: bool = False,
           dry_run: bool = False) -> dict:
    """删除节点：确认令牌 + 复用 ``api_system._dispatch_node_delete``。

    不创建任务也绝不吞错误：非交互入口不存在时由原实现抛 409（映射 3）。
    """
    from .. import api_system
    cur = role_mod.current()
    if not role_mod.is_server() and not (node_id or name):
        raise ServiceError("PERMISSION_DENIED", "节点删除只在 Server 角色下执行",
                           exit_code=6)
    role_mod.require_capability("nodes.manage")
    p = _validate_kernel(project) if project else None
    node = _find_node(ctx, node_id=node_id, project=p, name=name, role=cur)
    if node is None:
        if if_exists:
            return {"ok": True, "deleted": 0, "exists": False,
                    "skipped": [{"reason": f"节点 {name!r} 不存在（--if-exists）"}]}
        raise ServiceError("NOT_FOUND", f"节点不存在：{name!r}", exit_code=4)
    if dry_run:
        view = api_system.node_delete_view(ctx, node.get("project_id"),
                                           node.get("role"),
                                           name=str(node.get("name") or ""))
        return {"ok": True, "dry_run": True, "node": {
            "id": node.get("id"), "name": node.get("name"),
            "project": node.get("project_id"), "role": node.get("role")},
            "delete_available": bool(view.get("available")),
            "delete_reason": str(view.get("reason") or ""),
            "native_delete": view.get("native"),
            "note": "dry-run 未删除任何节点/未建任务"}
    if not (yes or str(confirm or "") == "node.delete"):
        raise ServiceError(
            "CONFIRMATION_REQUIRED",
            f"删除节点 {node.get('name') or node.get('id')} 不可逆：请加 --yes 或 --confirm node.delete",
            data={"node_id": node.get("id"), "confirm": "node.delete"},
            exit_code=2)

    # 复用现有删除编排（唯一实现）。它需要的东西很窄：user 名与 client IP。
    class _ActorReq:
        def __init__(self, actor: str, ip: str):
            self.ctx = {"user": {"username": actor}}
            self.client_ip = ip
    try:
        res = api_system._dispatch_node_delete(
            ctx, _ActorReq(actor, ip), [node], confirm or ("node.delete" if yes else ""))
    except Exception as e:  # noqa: BLE001
        raise errors.from_exception(e) from None
    return res
