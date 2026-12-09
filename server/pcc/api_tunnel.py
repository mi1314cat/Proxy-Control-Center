"""隧道（Argo / cloudflared）只读接口 —— `/api/tunnel/*`。

为什么单独一组接口，而不是硬塞进 `/api/cores`：
  * **数据形态不同**：四内核一行 = 一套代理内核（节点/协议/配置校验）；Argo 一行 =
    一条公网隧道（域名/模式/reconnects/sync）。共同的那几个字段（installed / state /
    domain / last_error）已经并进 `cores` 行模型（见 `readers.probe_argo`，
    `pcc.core.status` 因此也能看到 "Argo 隧道"），但隧道的全景读数在 `kctl status`
    里，塞进 cores 表只会把两种语义搅在一起。
  * **能力驱动**：这里只读、只转述 argo 自己的 `capabilities` / `status`；
    argo 没装就如实返回 `installed=false` + reason，不 404、不 500、不编造。

写操作（start/stop/restart/sync）不在这里开路由：它们走 manifest 动作
（`manifests/projects/argo.json`，`/api/actions`）与 MCP 工具，这样确认、审计、
任务记录只有一套（不在 HTTP 层再抄一遍）。
"""
from __future__ import annotations

from . import tunnel
from .context import Ctx
from .web import Request


def register(router, ctx: Ctx) -> None:

    @router.get("/api/tunnel/status")
    def tunnel_status(req: Request):
        """隧道全景（只读）：未安装时 `installed=false` + `reason`，不报错。"""
        journal = req.q_int("journal", 5)
        doc = tunnel.status(journal=max(0, min(int(journal), 50)))
        # 「这条接口只负责展示」：把写操作能走哪里说清楚，界面就不必猜。
        doc["actions"] = {
            "manifest": "manifests/projects/argo.json",
            "dispatch": "POST /api/actions（action: tunnel.start|stop|restart|sync）",
            "mcp": ["pcc.tunnel.start", "pcc.tunnel.stop", "pcc.tunnel.sync"],
        }
        doc["subscription"] = tunnel.subscription_domain()
        return doc

    @router.get("/api/tunnel/journal")
    def tunnel_journal(req: Request):
        """最近事件（只读；真实来源是 argo 的 `journal.jsonl`，PCC 不落库）。"""
        limit = max(1, min(int(req.q_int("limit", 20)), 200))
        if not tunnel.installed():
            return {"ok": False, "installed": False, "count": 0, "events": [],
                    "reason": f"这台机器没装 Argo（{tunnel.kctl_path()} 不存在）"}
        try:
            res = tunnel.run("journal", limit=limit)
        except tunnel.Unsupported as e:
            # 能力表说没有 journal（老版本 argo）→ 如实说，不返回空列表冒充"没有事件"
            return {"ok": False, "installed": True, "count": 0, "events": [],
                    "reason": str(e)}
        data = res.get("data") if isinstance(res.get("data"), dict) else {}
        events = data.get("events") if isinstance(data.get("events"), list) else []
        return {"ok": bool(res.get("ok")), "installed": True,
                "keep": data.get("keep"), "total": data.get("total"),
                "count": len(events), "events": events[-limit:], "reason": ""}
