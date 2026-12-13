"""内核发布版同步 + 漂移提示的端点（R5-S）。

用户原话（担心的事）："某个内核如果更新了，它可能有些东西不一样了…如果我们这边
没有同步，就很难受"。`vendor/kctl/<kernel>/kctl.sh` 是内核仓库的**固定副本**，
内核发了新版 PCC 这边没人知道 —— 这一层就负责两件事：

  * `GET  /api/kernels/vendor-status` → **只读**漂移判定（一致 / 落后 N 个提交 /
    读不到源码仓库）。读不到就说读不到（`known=false` + `why`），**绝不报一致**。
  * `POST /api/kernels/vendor-sync`  → 把内核仓库的发布文件复制进 `vendor/`，
    回执里逐核给 **旧 commit → 新 commit / 字节数 / 是否变化**；内核仓库脏就
    **如实拒绝**（一个文件都不动）。

判定与复制逻辑全在 `pcc/vendor_sync.py`（与 `scripts/sync_vendor_kctl.sh` 对齐的
同一套逻辑，说明见那边的模块注释）。这一层只做三件事：认证/管理员闸门、参数校验、
审计。**不 shell 出去跑整个脚本**：Python 里直接做同样的 git 调用与同样的
`sources.json` 重写，失败原因原样交给前端（不翻译成"成功"）。
"""
from __future__ import annotations

import os

from . import util, vendor_sync as vs
from .context import Ctx
from .web import Request


def _dir_arg(raw) -> str:
    """可选路径覆盖（body / query 里的 `kernel_projects` / `argo_projects`）。

    空 = 交给 `vendor_sync` 自己按 env / 相邻位置找；给了就必须是**真实存在的目录**
    （填错了直接 400，不要悄悄回落到别的目录 —— 否则用户以为在看自己指定的那份）。
    """
    text = str(raw or "").strip()
    if not text:
        return ""
    path = os.path.abspath(os.path.expanduser(text))
    if not os.path.isdir(path):
        raise util.bad_request(f"目录不存在：{path}")
    return path


def register(router, ctx: Ctx) -> None:

    @router.get("/api/kernels/vendor-status")
    def vendor_status(req: Request):
        """每个内核 + argo 的「发布版 commit vs 内核仓库 HEAD」（只读）。

        返回 `kernels[]` / `trees[]`，每行都带 `{kernel, vendor_commit, repo_commit,
        drift, behind_by, why}`；`drift=null` + `known=false` 的含义是**判不了**
        （读不到源码仓库），不是"一致" —— 前端按三态显示，不许把它画成绿灯。
        """
        doc = vs.status(kernel_projects=_dir_arg(req.q("kernel_projects")),
                        argo_projects=_dir_arg(req.q("argo_projects")))
        doc["ok"] = True
        return doc

    @router.post("/api/kernels/vendor-sync", auth="admin")
    def vendor_sync_run(req: Request):
        """把内核仓库的发布文件同步进 `vendor/`（admin）。

        body: `{"dry_run": false, "kernel_projects": "", "argo_projects": ""}`
          * `dry_run=true` 只算"会不会变"，一个字节都不写；
          * 内核仓库脏 / 缺文件 / 读不到 → `ok=false` + `refused=true` + `refusals`
            逐条写清（HTTP 200：这是**如实的结论**，不是接口出错）；
          * 成功 → `kernels[]` 里每核给 `old_commit` / `new_commit` / `bytes` /
            `changed`，另有 `summary` 一句话与 `sources.written`（清单是否被重写）。
        """
        body = req.json({}) or {}
        if not isinstance(body, dict):
            raise util.bad_request("body must be a JSON object")
        dry_run = bool(body.get("dry_run"))
        kp = _dir_arg(body.get("kernel_projects"))
        ar = _dir_arg(body.get("argo_projects"))
        result = vs.sync(dry_run=dry_run, kernel_projects=kp, argo_projects=ar)
        username = (req.ctx.get("user") or {}).get("username", "")
        try:
            ctx.db.audit(username, "kernel.vendor_sync", target="vendor",
                         result="ok" if result.get("ok") else "refused",
                         ip=req.client_ip,
                         detail={"dry_run": dry_run,
                                 "ok": bool(result.get("ok")),
                                 "refused": bool(result.get("refused")),
                                 "changed": (result.get("changed") or {}).get("count", 0),
                                 "kernel_projects": kp, "argo_projects": ar})
        except Exception:  # noqa: BLE001 —— 审计写不进去不该把同步结论吞掉
            pass
        return result
