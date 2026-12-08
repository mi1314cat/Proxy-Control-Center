"""四核一键全协议部署接口（Server 角色，管理员）。

流程固定为：查看可用性 → 生成计划（dry-run，不改任何状态）→ 用户确认 → 顺序执行 → 汇总。
"""
from __future__ import annotations

from . import batch, certs as certmod, role, util
from .context import Ctx
from .util import ApiError, bad_request
from .web import Request

KERNELS = ("xray", "mihomo", "sing-box", "hysteria2")

#: 执行必须带这个确认串，避免误触发
CONFIRM_TOKEN = "DEPLOY"


def _require_admin_user(req: Request) -> None:
    """只要管理员（**不看实例角色**）：只读接口用它。

    `/api/deploy/status` 是只读的，必须允许客户端实例也能读 —— 否则客户端上
    用户只会看到一个 403，而看不到"本实例是客户端角色，一键部署只能在服务端执行"
    这句真正的原因（用户要求：不能探测时按钮上要写具体原因）。
    """
    if req.ctx.get("user", {}).get("role") != "admin":
        raise ApiError(403, "admin_required", "需要管理员账户")


def _require_admin(req: Request) -> None:
    """写操作要管理员 + 服务端角色（客户端实例不允许真部署）。"""
    if not role.is_server():
        raise ApiError(403, "role_mismatch", "一键部署只能在 Server 角色下执行")
    _require_admin_user(req)


def _pick_cert(domain: str) -> dict | None:
    if not domain:
        return None
    for c in certmod.usable_certs():
        if c.domain == domain:
            return certmod.to_dict(c)
    raise bad_request(f"证书不可用或不存在: {domain}")


def _int(body: dict, key: str, default: int) -> int:
    try:
        return int(body.get(key, default))
    except (TypeError, ValueError):
        raise bad_request(f"{key} 必须是整数")


def register(router, ctx: Ctx) -> None:

    @router.get("/api/deploy/status")
    def status(req: Request):
        # 只读：客户端实例也允许读，好让 UI 说明"为什么这里点不了"
        _require_admin_user(req)
        kernels = []
        for k in KERNELS:
            det = batch.detect(k)
            kernels.append({
                "kernel": k,
                "available": det["available"],
                "state": det.get("state", ""),
                "reason": det["reason"],
                "script": det["script"],
                "install_dir": det["install_dir"],
                "source": det.get("source", "local"),
                "notes": det.get("notes") or [],
                # 门控：前端据此决定"能点 / 能点但带警告 / 不能点 + 写具体原因"。
                # 用户报告"其他三个是灰色的，点不了，无法探测" —— 灰按钮必须自解释。
                "gate": det.get("gate") or {},
            })
        # 角色不是 server 时，一键部署 / 建节点都不该被点（原因要能显示出来，
        # 而不是让用户对着一个灰按钮猜）。
        role_gate = None
        if not role.is_server():
            role_gate = {"code": "role", "label": "客户端角色不支持",
                         "severity": "block", "clickable": False,
                         "reason": f"本实例角色是 {role.current()}：一键部署只在 Server 上执行",
                         "fix": "到服务端实例上操作"}
        certs = [certmod.to_dict(c) for c in certmod.usable_certs()]
        hosts = ctx.db.q("SELECT id, last_scan_at FROM hosts WHERE id='local'")
        return {
            "role": role.current(),
            "role_gate": role_gate,
            "kernels": kernels,
            "certs": certs,
            "last_scan_at": hosts[0]["last_scan_at"] if hosts else None,
            "confirm_token": CONFIRM_TOKEN,
        }

    @router.post("/api/deploy/plan")
    def make_plan(req: Request):
        _require_admin(req)
        body = req.json()
        base_port = _int(body, "base_port", 31000)
        kernels = [k for k in (body.get("kernels") or list(KERNELS)) if k in KERNELS]
        cert = _pick_cert((body.get("cert_domain") or "").strip())
        server_name = (body.get("server_name") or "").strip()[:32]
        plan = batch.plan(base_port, kernels, cert, span=_int(body, "span", 400),
                          server_name=server_name)
        return {"plan": plan.to_dict()}

    @router.post("/api/deploy/run")
    def run(req: Request):
        _require_admin(req)
        body = req.json()
        if (body.get("confirm") or "") != CONFIRM_TOKEN:
            raise ApiError(400, "confirm_required",
                           f"必须传 confirm={CONFIRM_TOKEN} 才允许执行真实部署")
        base_port = _int(body, "base_port", 31000)
        kernels = [k for k in (body.get("kernels") or list(KERNELS)) if k in KERNELS]
        cert = _pick_cert((body.get("cert_domain") or "").strip())

        server_name = (body.get("server_name") or "").strip()[:32]
        plan = batch.plan(base_port, kernels, cert, span=_int(body, "span", 400),
                          server_name=server_name)
        if not plan.ok:
            raise ApiError(409, "nothing_to_deploy", plan.reason or "没有可执行的内核")

        chosen = [k.kernel for k in plan.kernels if k.available]
        ctx.db.audit(req.ctx["user"]["username"], "deploy.run",
                     ip=req.client_ip,
                     detail={"base_port": base_port, "kernels": chosen,
                             "cert": (cert or {}).get("domain", ""),
                             "ports": plan.allocations})
        started = util.now()
        results = batch.execute(plan)
        duration = util.now() - started

        # 事后核验：实际落进配置的证书是哪张（用于发现"选择了 A 实际用了 B"）
        used: dict[str, list[str]] = {}
        for kp in plan.kernels:
            if kp.available and kp.install_dir:
                try:
                    used[kp.kernel] = batch.used_certificates(kp.install_dir)
                except Exception:  # noqa: BLE001
                    used[kp.kernel] = []
        # HY2 的节点配置在 /etc/hysteria（不在安装目录），扫描扫不到；
        # 用它建节点时**内核自己回报**的 cert 补上，否则"核验"对 HY2 永远是空。
        for r in results:
            cert = (r.node or {}).get("cert") if isinstance(r.node, dict) else ""
            if r.kernel == "hysteria2" and cert:
                lst = used.setdefault("hysteria2", [])
                if cert not in lst:
                    lst.append(cert)

        # 注意：证书目录是**持久**的（生成的配置会引用它），不能删。
        # 只清理历史遗留的 /tmp 临时目录。
        batch.cleanup_temp([kp.env.get("CERTS_DIR", "") for kp in plan.kernels])

        ok_n = sum(1 for r in results if r.ok)
        ctx.db.audit(req.ctx["user"]["username"], "deploy.done", ip=req.client_ip,
                     detail={"ok": ok_n, "total": len(results), "duration": duration})
        return {
            "ok": ok_n == len([r for r in results if r.stage != "skipped"]),
            "plan": plan.to_dict(),
            "results": [r.to_dict() for r in results],
            "used_certificates": used,
            "duration": round(duration, 1),
            "summary": {
                "ok": ok_n,
                "failed": sum(1 for r in results if r.stage in ("run", "validate", "precheck")),
                "skipped": sum(1 for r in results if r.stage == "skipped"),
            },
        }

    @router.get("/api/deploy/verify")
    def verify(req: Request):
        """只读核验：各内核当前配置里引用的证书与校验结果。"""
        _require_admin(req)
        out = []
        for k in KERNELS:
            det = batch.detect(k)
            if not det["install_dir"]:
                out.append({"kernel": k, "installed": False})
                continue
            val = batch._validate(k, det["install_dir"])
            out.append({
                "kernel": k, "installed": True,
                "certificates": batch.used_certificates(det["install_dir"])[:10],
                "validation": val,
            })
        return {"kernels": out}
