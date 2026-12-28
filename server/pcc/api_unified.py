"""统一管理接口：适配层清单 / ARGO 矩阵 / 四合一编排预览。

只读 + dry-run 预览；真执行走既有 actions 任务体系（确认/审计一套）。
"""
from __future__ import annotations

from . import adapter, argo_matrix, four_in_one
from .context import Ctx
from .web import Request


def register(router, ctx: Ctx) -> None:

    @router.get("/api/unified/projects")
    def projects(req: Request):
        return adapter.describe_all()

    @router.get("/api/unified/argo-matrix")
    def matrix(req: Request):
        return argo_matrix.matrix()

    @router.get("/api/unified/four-in-one")
    def four(req: Request):
        flow = req.q("flow", "full")
        kernels = [k for k in req.q("kernels", "").split(",") if k] or None
        return four_in_one.plan(flow, kernels)
