"""内核升级端点（PCC 2.1）：预览 → 二次确认 → 执行 → 轮询进度 → 三态结果。

用户原话：
  "我更新内核之后，它会自己去重启，尝试能否重启成功。成功就成功；**如果重启失败，
   应该有个回退，返回原本的内核版本**。可以做到吗？"

路由（`/api/kernels/{project}/upgrade*`）：
  * `GET  /api/kernels/{project}/upgrade`            → **能不能升 + 预览**（只读，透传
    `kctl server upgrade --dry-run`：当前版本 / 目标版本 / 会重启哪些单元 / 断流预估）。
    kctl 缺失、旧 kctl 没有这条命令、上游访问不到 → 200 + `available:false` + 原因，
    **不是 500，也不是"没问题"**（与「体检」同一口径）。
  * `POST /api/kernels/{project}/upgrade`           → 开一个升级任务（**admin**，写审计）。
    立刻返回 `job_id`；进度靠 `GET .../upgrade/jobs/{id}` 轮询。
  * `GET  /api/kernels/{project}/upgrade/jobs/{id}` → 一个任务的当前状态（含 progress 事件）。
  * `GET  /api/kernels/{project}/upgrade/jobs`      → 最近的任务（内存，重启即清）。

写这一层只做三件事：角色/管理员闸门、参数校验、把内核的 doc **原样**交给前端。
PCC 不下载二进制、不 systemctl、不拼配置 —— 升级的唯一实现是 `kctl server upgrade`。
"""
from __future__ import annotations

from . import kernel_upgrade as ku
from . import role as role_mod
from . import util
from .context import Ctx
from .web import Request


def _audit(ctx, req: Request, action: str, *, target: str, result: str = "ok",
           detail: dict | None = None) -> None:
    db = getattr(ctx, "db", None)
    if db is None:
        return
    db.audit((req.ctx.get("user") or {}).get("username", ""), action, target=target,
             result=result, ip=req.client_ip, detail=detail or {})


def _project(value: str) -> str:
    p = (value or "").strip()
    if p not in ku.PROJECTS:
        raise util.not_found(f"未知内核: {value or '(空)'}")
    return p


def register(router, ctx: Ctx) -> None:

    # ------------------------------------------------------------------ 能力 + 预览
    @router.get("/api/kernels/{project}/upgrade")
    def upgrade_preview(req: Request, project: str):
        """能不能升 + 只读预览（不下载、不替换、不重启）。"""
        pid = _project(project)
        role_mod.require_capability("cores.server.read")
        to = (req.q("to") or "").strip()
        allow = (req.q("allow_downgrade") or "") in ("1", "true", "yes")
        if to and to != "latest":
            to = to.lstrip("vV")
        plan = ku.plan(pid, to=to, allow_downgrade=allow)
        plan["states"] = {k: {"label": v[0], "tone": v[1], "why": v[2]}
                          for k, v in ku.STATES.items()}
        return plan

    # ------------------------------------------------------------------ 执行（admin）
    @router.post("/api/kernels/{project}/upgrade", auth="admin")
    def upgrade_start(req: Request, project: str):
        """开一个升级任务：备份 → 安装 → 重启 → 验证 → 成功/自动回退。

        参数：
          to              目标版本（"latest" 或 "2.14.0"；空 = latest）
          allow_downgrade 降级必须显式 true（内核侧没有这个参数就会 409）
          reinstall       同版本强制重装（不加：目标产物与当前二进制 sha256 相同 → NOOP）
          from_file       本地产物（离线/内网镜像；此时 to 必须为空）
          sha256          本地产物校验值（可选，给了就按它校验）
          confirm         必须等于 "kernel.upgrade"（高风险操作的显式确认令牌）
        """
        pid = _project(project)
        role_mod.require_capability("cores.server.control")
        body = req.json()
        to = str(body.get("to") or "").strip()
        allow = str(body.get("allow_downgrade") or "").strip().lower() in ("1", "true", "yes", "on")
        reinstall = str(body.get("reinstall") or "").strip().lower() in ("1", "true", "yes", "on")
        from_file = str(body.get("from_file") or "").strip()
        sha256 = str(body.get("sha256") or "").strip()
        confirm = str(body.get("confirm") or "").strip()

        # 高风险操作必须显式确认（token 就是动作名，与 /api/actions 的口径一致）
        if confirm != "kernel.upgrade":
            raise util.ApiError(428, "confirmation_required",
                                "内核升级会重启这台机器上的节点：请带 confirm=\"kernel.upgrade\"",
                                {"confirm_required": "kernel.upgrade"})
        if from_file and to:
            raise util.bad_request("to 与 from_file 不能同时给（本地产物自带版本号）")
        if to and to != "latest":
            to = to.lstrip("vV")
            if not to or any(ch not in "0123456789.-abcdefghijklmnopqrstuvwxyz"
                             for ch in to.lower()):
                raise util.bad_request(f"版本号形态非法: {to}")
        if sha256:
            s = sha256.lower()
            if len(s) != 64 or any(c not in "0123456789abcdef" for c in s):
                raise util.bad_request("sha256 必须是 64 位十六进制")

        # 闸门顺序：参数校验之后才碰 kctl（填错了就一次都不跑）
        info = ku.require_supported(pid)
        out = ku.start(pid, to=to, allow_downgrade=allow, reinstall=reinstall,
                       from_file=from_file, sha256=sha256,
                       actor=(req.ctx.get("user") or {}).get("username", ""),
                       ip=req.client_ip, db=getattr(ctx, "db", None))
        out["supported"] = info.get("supported")
        out["poll"] = f"/api/kernels/{pid}/upgrade/jobs/{out['job_id']}"
        return out

    # ------------------------------------------------------------------ 升级历史（只读）
    @router.get("/api/kernels/{project}/upgrade/history")
    def upgrade_history(req: Request, project: str):
        """内核的升级流水（真源在 kctl 的 JSONL 日志里）。

        面板用它回答用户最关心的那句话：**"上次更新内核到底怎么了吗？"**
        没有升级记录 / 内核没声明 --status 都如实返回 supported:false + 原因。
        """
        pid = _project(project)
        role_mod.require_capability("cores.server.read")
        return ku.history(pid)

    # ------------------------------------------------------------------ 轮询
    @router.get("/api/kernels/{project}/upgrade/jobs/{job_id}")
    def upgrade_job(req: Request, project: str, job_id: str):
        pid = _project(project)
        role_mod.require_capability("cores.server.read")
        return ku.job(pid, job_id)

    @router.get("/api/kernels/{project}/upgrade/jobs")
    def upgrade_jobs(req: Request, project: str):
        pid = _project(project)
        role_mod.require_capability("cores.server.read")
        return ku.jobs(pid)
