"""Hysteria2 只读聚合的 HTTP 接口（PCC 2.1 · 需求 B）。

    GET /api/client/hysteria2/overview[?node=<节点名>]

路径里的 `client` 是为了与前端既有的 `/api/client/<内核>/<视图>` 习惯保持一致
（`/api/client/mihomo/structure`），**不代表只有 client 角色能调**：HY2 的节点 /
中继 / 分流数据在角色两边都来自本机同一批内核产物，且这份视图是纯只读聚合。

与 `api_client` 的区别（为什么单独开模块）：`api_client` 的每个端点都过
`_require_client`（CC 专属：订阅、出口、导入）。HY2 这份视图**服务端才是主要使用方**，
所以这里不做角色闸门，只做"本机可读"的用户认证（由 router 默认 auth 承担）。

不伪造：kctl 缺失 / 版本旧 / 命令失败，一律 `available=false` 或 `partial=true`
+ `reason`，绝不返回空列表假装"没有节点/没有中继"。
"""
from __future__ import annotations

from . import hy2, role as role_mod
from .context import Ctx
from .util import ApiError
from .web import Request


def register(router, ctx: Ctx) -> None:

    @router.get("/api/client/hysteria2/overview")
    def hysteria2_overview(req: Request):
        node = (req.q("node") or "").strip()
        if node and not hy2.NODE_NAME_RE.match(node):
            # 先在本机判一次，避免把可疑字符串递给子进程（kctl 自己也会拒）
            raise ApiError(400, "bad_request",
                           f"节点名不合法（要求 {hy2.NODE_NAME_RE.pattern}）：{node!r}")
        try:
            current = role_mod.current()
        except Exception:                      # noqa: BLE001 - 非法角色不该 500
            current = ""
        view = hy2.collect(role=current or None, node=node or None)
        view["requested_node"] = node
        return view
