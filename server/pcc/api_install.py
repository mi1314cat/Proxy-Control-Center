"""四核后台安装 API（问题 2）：计划 → 启动 → 轮询进度/日志。

前端不再为了装内核打开网页终端：点「一键安装」只调这里，服务端在后台跑
（非交互优先 / PTY 自动驱动兜底），页面轮询 `GET /api/install/runs/{id}`。

同一个模块也承载「一键建节点」（`/api/nodes/run*`）：两者是同一类体验
（填表 → 后台跑 → 只看"已完成"，**绝不跳终端 / 绝不跳 /console**），
所以共用一份 `_require_admin` 与错误口径。
"""
from __future__ import annotations

import secrets

from . import argo_attach, inventory, kernel_install as ki, kernelcli, node_client, \
    node_run, node_schema, role as role_mod
from .services.nodes import create_node_with_params
from .context import Ctx
from .util import ApiError, bad_request
from .web import Request


def _require_admin(req: Request) -> None:
    if req.ctx.get("user", {}).get("role") != "admin":
        raise ApiError(403, "admin_required", "需要管理员账户")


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
        _require_admin(req)
        body = req.json() or {}
        return create_node_with_params(
            ctx, body, actor=req.ctx["user"]["username"], ip=req.client_ip)
