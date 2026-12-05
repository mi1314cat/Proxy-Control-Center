"""配置原文只读查看的 HTTP 接口（PCC 2.1）。

对应缺口 #1「配置原文只读查看」：Web 里能看内核真实落盘的配置文件，
但不提供任何编辑能力（写入仍然只有内核自己的脚本能做）。
"""
from __future__ import annotations

from . import builtins, configs
from .context import Ctx
from .db import to_dict
from .util import ApiError, bad_request
from .web import Request


def util_bytes(n) -> str:
    from .util import human_bytes
    return human_bytes(n or 0)


def register(router, ctx: Ctx) -> None:

    def _host(host_id: str) -> dict:
        return to_dict(ctx.host_or_404(host_id))

    @router.get("/api/hosts/{host_id}/configs")
    def list_configs(req: Request, host_id: str):
        project_id = (req.q("project_id") or "").strip()
        if not project_id:
            raise bad_request("project_id is required")
        ctx.project_or_404(project_id)
        side = configs.ensure_role_matches(req.q("role"))
        host = _host(host_id)
        try:
            out = configs.list_configs(ctx, host, project_id, side)
        except RuntimeError as e:
            raise ApiError(502, "config_scan_failed", str(e))
        return {"host_id": host_id, "project_id": project_id, "role": side, **out}

    @router.get("/api/hosts/{host_id}/config")
    def read_config(req: Request, host_id: str):
        project_id = (req.q("project_id") or "").strip()
        if not project_id:
            raise bad_request("project_id is required")
        ctx.project_or_404(project_id)
        side = configs.ensure_role_matches(req.q("role"))
        raw_redact = (req.q("redact") or "1").strip().lower()
        redact = raw_redact not in ("0", "false", "no", "off")
        host = _host(host_id)
        try:
            out = configs.read_config(ctx, host, project_id, side,
                                      req.q("path") or "", redact=redact)
        except ApiError:
            raise
        except RuntimeError as e:
            raise ApiError(502, "config_read_failed", str(e))
        ctx.db.audit(req.ctx["user"]["username"], "config.read",
                     target=host_id, ip=req.client_ip,
                     detail={"project_id": project_id, "role": side,
                             "path": out["path"], "redacted": redact})
        return out

    @router.get("/api/hosts/{host_id}/backups")
    def list_backups(req: Request, host_id: str):
        """列出本机的配置归档（PCC 自己做的 tar.gz），用于「恢复备份」。"""
        project_id = (req.q("project_id") or "").strip()
        if not project_id:
            raise bad_request("project_id is required")
        ctx.project_or_404(project_id)
        side = configs.ensure_role_matches(req.q("role"))
        host = _host(host_id)
        kind = (host.get("transport") or host.get("kind") or "local").lower()
        if kind not in ("local", ""):
            return {"backups": [], "dirs": [],
                    "reason": "归档列表目前只支持本机执行器（远端需在目标机查看）"}
        out = builtins.list_backups(project_id, side)
        for b in out.get("backups") or []:
            b["size_h"] = util_bytes(b.get("size"))
        return {"host_id": host_id, "project_id": project_id, "role": side, **out}
