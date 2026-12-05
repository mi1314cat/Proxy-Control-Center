"""Hysteria2 的 HTTP 接口（PCC 2.1 · 需求 B / 建节点）。

    GET  /api/client/hysteria2/overview[?node=<节点名>]
         → 节点 / 中继 / 分流只读聚合 + 建节点表单所需的 `create` 块
           （available / reason / defaults / constraints）
    GET  /api/client/hysteria2/node/certificates
         → 本机可用于"真证书"的证书候选（来自 certs.scan，只读）
    POST /api/client/hysteria2/node
         → 建节点。**唯一写路径**是 `kctl server node create`（非交互），
           PCC 不生成 yaml、不碰 /etc/hysteria。

路径里的 `client` 是为了与前端既有的 `/api/client/<内核>/<视图>` 习惯保持一致
（`/api/client/mihomo/structure`），**不代表只有 client 角色能调**：HY2 的节点 /
中继 / 分流数据在角色两边都来自本机同一批内核产物。建节点那条 **要**过角色闸门
（`nodes.manage`，只有 server 角色有）。

不伪造：kctl 缺失 / 版本旧 / 命令失败，一律 `available=false` 或 `partial=true`
+ `reason`，绝不返回空列表假装"没有节点/没有中继"；建节点的失败一律把内核的
原始 code + message 透出来，不换成一句"失败了"。
"""
from __future__ import annotations

import time

from . import hy2, role as role_mod
from .context import Ctx
from .util import ApiError
from .web import Request

#: kctl 退出码/语义码 → HTTP 状态（与 kernelcli 的 _EXIT_CODE 一一对应）。
#: 为什么这么映射：用户看到的状态码要能区分"我填错了(400)""内核说已存在(409)"
#: "这台机器没法做(503)""要 root(403)"，而不是一律 500。
KCTL_STATUS = {
    "INVALID_ARGUMENT": 400,
    "VALIDATION_FAILED": 400,
    "UNSUPPORTED": 409,
    "NOT_FOUND": 404,
    "CONFLICT": 409,
    "PERMISSION_DENIED": 403,
    "DEPENDENCY_MISSING": 503,
    "TIMEOUT": 504,
    "INTERNAL": 500,
}


def _register_create(router, ctx: Ctx) -> None:

    @router.get("/api/client/hysteria2/node/certificates")
    def hysteria2_node_certificates(req: Request):
        """本机已有证书候选（给"用真证书"下拉用）。只读，不写任何文件。"""
        from . import certs as certs_mod
        try:
            found = certs_mod.usable_certs()
        except Exception as e:                   # noqa: BLE001 - 扫描失败不该 500
            return {"candidates": [], "reason": f"证书扫描失败：{type(e).__name__}: {e}",
                    "scanned_at": int(time.time())}
        items = [{
            "domain": c.domain,
            "cert_path": c.cert_path,
            "key_path": c.key_path,
            "days_left": c.days_left,
            "trusted_ca": bool(c.trusted_ca),
            "self_signed": bool(c.self_signed),
            "source_dir": c.source_dir,
        } for c in found]
        return {"candidates": items, "reason": "" if items else
                "本机没扫到「可信且带私钥」的证书；建节点请用域名走自签",
                "scanned_at": int(time.time())}

    @router.post("/api/client/hysteria2/node", auth="admin")
    def hysteria2_node_create(req: Request):
        # 建节点是**服务端**的活：client 角色没有 nodes.manage，直接 403 说清楚，
        # 而不是让 kctl 在客户端机器上回一句 systemd/路径错误。
        role_mod.require_capability("nodes.manage")
        body = req.json({})
        values, errors = hy2.validate_create(body if isinstance(body, dict) else {})
        if errors:
            # 校验失败**不调 kctl**：这是"用户填错了"，不是"内核拒绝了"。
            raise ApiError(400, "bad_request", "；".join(errors),
                           {"errors": errors, "values": {
                               k: values.get(k) for k in ("name", "port", "domain")}})

        avail = hy2.create_availability()
        if not avail["available"]:
            raise ApiError(503 if not avail.get("kctl") else 409,
                           "create_unavailable", avail["reason"],
                           {"kctl": avail.get("kctl") or ""})

        try:
            result = hy2.create_node(values)
        except Exception as e:                   # noqa: BLE001 - 统一收敛成结构化错误
            from . import kernelcli
            if isinstance(e, kernelcli.CliError):
                status = KCTL_STATUS.get(e.code, 500)
                detail = {"kctl_code": e.code, "kctl_message": e.message}
                data = e.detail if isinstance(e.detail, dict) else {}
                errs = data.get("errors") if isinstance(data.get("errors"), list) else []
                if errs:
                    detail["errors"] = [str(x) for x in errs][:20]
                msg = f"内核拒绝建节点（{e.code}）：{e.message or '没有给出原因'}"
                if errs:
                    msg += "｜" + "；".join(str(x) for x in errs[:5])
                raise ApiError(status, e.code.lower(), msg, detail) from None
            raise ApiError(500, "internal", f"建节点失败：{type(e).__name__}: {e}") from None

        db = getattr(ctx, "db", None)
        if db is not None:
            db.audit(req.ctx["user"]["username"], "hysteria2.node.create",
                     target=f"hysteria2/{values['name']}",
                     ip=req.client_ip,
                     detail={"port": values["port"], "domain": values["domain"],
                             "cert": values["cert"], "obfs": bool(values["obfs"]),
                             "bandwidth": values["bandwidth"],
                             "command": result["command"]})
        # 建完立刻刷新能力缓存之外的东西没有；但节点列表会在前端下一次 overview 里更新
        return result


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

    _register_create(router, ctx)
