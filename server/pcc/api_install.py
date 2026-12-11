"""四核后台安装 API（问题 2）：计划 → 启动 → 轮询进度/日志。

前端不再为了装内核打开网页终端：点「一键安装」只调这里，服务端在后台跑
（非交互优先 / PTY 自动驱动兜底），页面轮询 `GET /api/install/runs/{id}`。

同一个模块也承载「一键建节点」（`/api/nodes/run*`）：两者是同一类体验
（填表 → 后台跑 → 只看"已完成"，**绝不跳终端 / 绝不跳 /console**），
所以共用一份 `_require_admin` 与错误口径。
"""
from __future__ import annotations

from . import argo_attach, kernel_install as ki, kernelcli, node_run, node_schema, \
    role as role_mod
from .context import Ctx
from .util import ApiError, bad_request
from .web import Request


def _require_admin(req: Request) -> None:
    if req.ctx.get("user", {}).get("role") != "admin":
        raise ApiError(403, "admin_required", "需要管理员账户")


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

        def _audit(result: str, detail: dict) -> None:
            ctx.db.audit(actor, "nodes.custom.create", target=target,
                         result=result, ip=req.client_ip, detail=detail)

        # 先取字段表（有缓存）：同源校验 + 审计脱敏都用同一份，不再各写一套规则
        doc = node_schema.get(project, proto)
        # 挂 Argo 的**硬判据**：在真建节点之前判，不合格就整单拒（不留下半成品）。
        # 白名单只看"内核自己说的话"（预置 / 字段默认值 / 本次参数），不另存一份。
        attach_plan = None
        if attach_req:
            expect = argo_attach.expected(doc, params)
            verdict = argo_attach.judge(project, proto, **expect)
            if not verdict["eligible"]:
                _audit("ineligible", {"project": project, "proto": proto,
                                      "params": _mask_params(doc, params),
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
        try:
            with node_schema.exclusive(project=project, proto=proto, actor=actor):
                res = node_schema.create(project, proto, params, schema=doc)
        except node_schema.Unsupported as e:
            _audit("unsupported", {"project": project, "proto": proto,
                                   "params": _mask_params(doc, params),
                                   "reason": e.reason, "code": e.code})
            raise ApiError(409, "unsupported",
                           f"{project} 不能按字段表建节点：{e.reason}",
                           {"project": project, "proto": proto,
                            "reason": e.reason, "code": e.code}) from None
        except node_schema.ParamsError as e:
            _audit("error", {"project": project, "proto": proto,
                             "params": _mask_params(doc, params),
                             "errors": e.errors})
            raise ApiError(400, "invalid_argument", str(e),
                           {"errors": e.errors}) from None
        except kernelcli.CliError as e:
            status = node_schema.KCTL_STATUS.get(e.code, 500)
            _audit("error", {"project": project, "proto": proto,
                             "params": _mask_params(doc, params),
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
        _audit("ok", {"project": project, "proto": proto,
                      "params": _mask_params(doc, params),
                      "node": res.get("node"), "port": res.get("port"),
                      "used_defaults": res.get("used_defaults"),
                      "attach_argo": attach_req or {},
                      "argo": res.get("argo") or {}})
        return res

