"""四核后台安装 API（问题 2）：计划 → 启动 → 轮询进度/日志。

前端不再为了装内核打开网页终端：点「一键安装」只调这里，服务端在后台跑
（非交互优先 / PTY 自动驱动兜底），页面轮询 `GET /api/install/runs/{id}`。
"""
from __future__ import annotations

from . import kernel_install as ki, role as role_mod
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
