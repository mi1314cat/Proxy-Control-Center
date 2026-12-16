"""四核后台安装 API（问题 2）：计划 → 启动 → 轮询进度/日志。

前端不再为了装内核打开网页终端：点「一键安装」只调这里，服务端在后台跑
（非交互优先 / PTY 自动驱动兜底），页面轮询 `GET /api/install/runs/{id}`。

同一个模块也承载「一键建节点」（`/api/nodes/run*`）：两者是同一类体验
（填表 → 后台跑 → 只看"已完成"，**绝不跳终端 / 绝不跳 /console**），
所以共用一份 `_require_admin` 与错误口径。
"""
from __future__ import annotations

import secrets

from . import argo_attach, inventory, kernel_install as ki, kernelcli, node_client, node_run, \
    node_schema, role as role_mod
from .context import Ctx
from .util import ApiError, bad_request
from .web import Request


def _require_admin(req: Request) -> None:
    if req.ctx.get("user", {}).get("role") != "admin":
        raise ApiError(403, "admin_required", "需要管理员账户")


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
    from . import landing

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
        landing.register_node_proxy(
            db, project=project, node=str(res.get("node") or ""), path=path,
            port=info["port"], scheme=info.get("scheme") or "http",
            sni=info.get("sni") or "", host=attach_req.get("host") or "")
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
    return base


def _mask_params(doc: dict | None, params: dict | None) -> dict:
    """审计里的参数：密钥类字段只记"填没填"，不记值（真源同 node_schema）。"""
    return node_schema.mask_params(doc if isinstance(doc, dict) else {}, params)


def register(router, ctx: Ctx) -> None:

    @router.get("/api/install/plan")
    def plan(req: Request):
        """Dry-run：每个内核将走哪种方式（非交互 / PTY 自动驱动 / 只能手动）。"""
        _require_admin(req)
        role = (req.q("role") or role_mod.current()).strip()
        if role not in ki.ROLES:
            raise bad_request("role 只能是 server / client")
        kernels = [k for k in (req.q("kernels") or "").split(",") if k in ki.KERNELS] \
            or list(ki.KERNELS)
        items = [ki.plan_one(k, role) for k in kernels]
        return {
            "role": role,
            "kernels": items,
            "summary": {
                "noninteractive": sum(1 for i in items if i["mode"] == "exec"),
                "pty": sum(1 for i in items if i["mode"] == "pty"),
                "manual": sum(1 for i in items if i["mode"] == "manual"),
            },
        }

    @router.post("/api/install/run", auth="admin")
    def run(req: Request):
        _require_admin(req)
        body = req.json()
        role = (body.get("role") or role_mod.current()).strip()
        if role not in ki.ROLES:
            raise bad_request("role 只能是 server / client")
        if role != role_mod.current():
            raise ApiError(403, "role_mismatch",
                           f"本实例是 {role_mod.current()} 角色，不能安装 {role} 侧内核")
        kernels = [k for k in (body.get("kernels") or list(ki.KERNELS))
                   if k in ki.KERNELS]
        if not kernels:
            raise bad_request("至少选择一个内核")
        task_id, snap = ki.start(ctx, kernels, role,
                                 req.ctx["user"]["username"])
        return {"ok": True, "run_id": task_id, "run": snap}

    @router.get("/api/install/runs/{run_id}")
    def get_run(req: Request, run_id: str):
        _require_admin(req)
        return ki.snapshot(ctx, run_id)

    @router.get("/api/install/runs/{run_id}/log")
    def get_log(req: Request, run_id: str):
        """按内核取完整日志（前端「展开日志」）。`?kernel=xray` 可只看一个。"""
        _require_admin(req)
        kernel = (req.q("kernel") or "").strip()
        if kernel and kernel not in ki.KERNELS:
            raise bad_request("unknown kernel")
        snap = ki.snapshot(ctx, run_id)
        return {"run_id": run_id, "kernel": kernel,
                "state": snap.get("state"),
                "log": ki.log_text(ctx, run_id, kernel)}

    # ================================================================== 一键建节点
    # 表单默认值（每项都有默认值：不改也能直接点「一键创建」）
    @router.get("/api/nodes/run/defaults")
    def node_defaults(req: Request):
        _require_admin(req)
        return {"defaults": node_run.defaults(), "role": role_mod.current(),
                "kernels": list(node_run.KERNELS)}

    @router.post("/api/nodes/run", auth="admin")
    def node_run_start(req: Request):
        """后台逐核建一个默认节点。返回 run_id，前端轮询 `GET /api/nodes/run/{id}`。

        参数全部有默认值（见 `GET /api/nodes/run/defaults`）：
            kernels      默认四个全选
            prefix       默认 "pcc"
            port_mode    auto | fixed（fixed 时用 fixed_port）
            cert_mode    existing | self
            protocol     default（每核默认组合）| hysteria2（仅 HY2 接受）
            force        true = 强制覆盖重建：只传各内核自己文档化的开关
                         （sing-box `SB_BATCH_OVERWRITE=1`、mihomo `all.sh --force`）；
                         xray/HY2 没有覆盖开关 → 如实说明，不传假参数

        每核 `state`：`succeeded`（真的多出节点）/ `degraded`（0 新增：已存在的
        节点被幂等跳过，**不算成功**）/ `failed` / `skipped`。
        """
        _require_admin(req)
        if not role_mod.is_server():
            raise ApiError(403, "role_mismatch", "建节点只在 Server 角色下执行")
        body = req.json() or {}
        params = node_run.make_params(body)
        task_id, snap = node_run.start(ctx, params, req.ctx["user"]["username"])
        return {"ok": True, "run_id": task_id, "run": snap}

    # 预览（dry-run）：只算端口 / 节点名 / 协议 / 每核用的入口，不改任何状态。
    # 前端「预览」按钮用它 —— 先看清楚再点「一键创建」。
    @router.post("/api/nodes/run/plan", auth="admin")
    def node_run_plan(req: Request):
        """返回一份建节点计划（纯计算 + 只读探测）。**不做任何修改。**"""
        _require_admin(req)
        if not role_mod.is_server():
            raise ApiError(403, "role_mismatch", "建节点只在 Server 角色下执行")
        params = node_run.make_params(req.json() or {})
        return {"plan": node_run.plan(params)}

    # 注意：`/defaults` 必须注册在上面、`{run_id}` 在下面（Router 按注册顺序匹配）
    @router.get("/api/nodes/run/{run_id}")
    def node_run_snapshot(req: Request, run_id: str):
        _require_admin(req)
        return node_run.snapshot(ctx, run_id)

    @router.get("/api/nodes/run/{run_id}/log")
    def node_run_log(req: Request, run_id: str):
        _require_admin(req)
        kernel = (req.q("kernel") or "").strip()
        if kernel and kernel not in node_run.KERNELS:
            raise bad_request("unknown kernel")
        snap = node_run.snapshot(ctx, run_id)
        return {"run_id": run_id, "kernel": kernel, "state": snap.get("state"),
                "log": node_run.log_text(ctx, run_id, kernel)}

    # ============================================================ 自定义建节点
    # 预设照旧，这一组给"单独建一个特殊配置的节点"用：
    #   ① 字段表由内核自己报（PCC 不编字段、不给默认值）；
    #   ② 创建走 `kctl server node create --params`，内核仍是唯一权威。
    # 注意：不能叫 /api/nodes/schema —— 会被 /api/nodes/{node_id} 当成 node_id="schema"
    # 抢先匹配（RN 真机实测：返回 404 unknown node）。用独立前缀避开动态段。
    @router.get("/api/node-schema")
    def node_schema_get(req: Request):
        """内核自报的建节点字段表（只读；登录用户可读，不改任何状态）。"""
        project = (req.q("project") or "").strip()
        proto = (req.q("proto") or "").strip()
        refresh = (req.q("refresh") or "").lower() in ("1", "true", "yes")
        return node_schema.get(project, proto, refresh=refresh)

    @router.post("/api/node-schema/argo-eligibility")
    def node_schema_argo_eligibility(req: Request):
        """只读：当前协议 + 表单参数能不能挂到 Argo（不建节点、不调 Argo）。

        `NodeSchemaForm` 在协议 / 预置 / 传输 / 安全层 / ENC / 回落变化时调用，
        只按 eligible 决定是否显示「创建后挂到 Argo 隧道」。判据完全复用
        `argo_attach.expected()`（内核字段表 + 预置）与 `argo_attach.judge()`
        （唯一的 CDN 白名单），PCC 前端不复制任何白名单/默认值。
        """
        body = req.json({}) or {}
        if not isinstance(body, dict):
            raise bad_request("请求体必须是 JSON 对象")
        project = str(body.get("project") or "").strip()
        proto = str(body.get("proto") or "").strip()
        params = body.get("params")
        if params is None:
            params = {}
        if not isinstance(params, dict):
            raise bad_request("params 必须是 JSON 对象")
        doc = node_schema.get(project, proto)
        if not doc.get("supported"):
            reason = str(doc.get("reason") or "").strip() or (
                "内核没有给出这个协议的字段表，判断不了能不能挂 Argo")
            return {"eligible": False, "reason": reason,
                    "project": project, "protocol": proto,
                    "transport": "", "security": "", "enc": False,
                    "fallbacks": False, "schema_supported": False}
        try:
            expected = argo_attach.expected(doc, params)
            verdict = argo_attach.judge(project, proto, **expected)
        except Exception as e:  # noqa: BLE001 —— 只读检查失败也不让表单崩
            return {"eligible": False,
                    "reason": f"判断 Argo 资格时出错（{type(e).__name__}）：{e}",
                    "project": project, "protocol": proto,
                    "transport": "", "security": "", "enc": False,
                    "fallbacks": False, "schema_supported": True}
        verdict["schema_supported"] = True
        return verdict

    @router.post("/api/nodes/create", auth="admin")
    def node_create_with_params(req: Request):
        """按内核字段表建一个节点（admin；写审计；同主机同时只允许 1 个任务）。

        参数：project / proto / params（params 是内核 schema 里的字段名 → 值）。
        没给的值由内核用自己的默认值补，回执里的 `used_defaults` 告诉用户哪些是自动的。

        可选 `attach_argo: {tunnel?: str, host: str}`：**建完顺手挂 Argo**
        （只有勾了这一项才挂；「一键全协议」不带它）。协议不合格时这里直接
        400 `invalid_argument` + `data.eligible=false/reason`，**不建节点**；
        Argo 没装 / 没声明能力 / 内核回写失败时**创建照旧成功**，回执里
        `data.argo = {ok:false, host, reason}` 如实写原因。
        """
        _require_admin(req)
        if not role_mod.is_server():
            raise ApiError(403, "role_mismatch", "建节点只在 Server 角色下执行")
        body = req.json() or {}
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
        params = {k: v for k, v in params.items() if str(k) != "attach_argo"}
        attach_req = None
        if raw_attach is not None:
            try:
                attach_req = argo_attach.parse_request(raw_attach)
            except argo_attach.AttachError as e:
                raise ApiError(400, "invalid_argument", str(e),
                               {"field": e.field, "attach_argo": True}) from None
        actor = req.ctx["user"]["username"]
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
            secret = str(params.get("path") or "") if attach_req else ""
            ctx.db.audit(actor, "nodes.custom.create", target=target,
                         result=result, ip=req.client_ip,
                         detail=_scrub(detail, secret))

        # 先取字段表（有缓存）：同源校验 + 审计脱敏都用同一份，不再各写一套规则
        doc = node_schema.get(project, proto)

        def _audit_params(p: dict) -> dict:
            out = _mask_params(doc, p)
            # path 是客户端入口口令：attach_argo 这条路上审计里也不许留明文
            if attach_req and isinstance(out, dict) and "path" in out:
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
        _audit("ok", {"project": project, "proto": proto,
                      "params": _audit_params(params),
                      "node": res.get("node"), "port": res.get("port"),
                      "used_defaults": res.get("used_defaults"),
                      "attach_argo": attach_req or {},
                      "argo": res.get("argo") or {}})
        return res

