"""四合一编排：安装 / 分享 / 导入，服务端与客户端搭配。

四内核（xray/sing-box/mihomo/hysteria2）统一走 adapter 动作表，
PCC 只编排顺序与预览，不实现任何内核功能。plan() 给面板展示将执行
的命令（dry-run），execute() 逐步执行、任一步失败即停并如实报告。
"""
from __future__ import annotations

from . import adapter

FLOWS = {
    "install": ["install_server", "recommended", "status"],
    "share": ["share_create", "share_list"],
    "import": ["install_client", "import", "status"],
    "full": ["install_server", "recommended", "share_create",
             "install_client", "import", "status"],
}


def plan(flow: str, kernels: list[str] | None = None) -> dict:
    if flow not in FLOWS:
        return {"ok": False, "reason": f"未知流程 {flow}，可选 {sorted(FLOWS)}"}
    kernels = kernels or list(adapter.KERNELS)
    steps = []
    for kernel in kernels:
        if kernel not in adapter.KERNELS:
            return {"ok": False, "reason": f"{kernel} 不是四内核之一"}
        for action in FLOWS[flow]:
            steps.append({"kernel": kernel, "action": action,
                          **adapter.run(kernel, action, dry_run=True)})
    return {"ok": True, "flow": flow, "kernels": kernels, "steps": steps}


def execute(flow: str, kernels: list[str] | None = None,
            dry_run: bool = True) -> dict:
    """默认 dry_run：面板先预览，用户确认后才真执行。"""
    p = plan(flow, kernels)
    if not p["ok"] or dry_run:
        return {**p, "dry_run": True}
    results = []
    for step in p["steps"]:
        res = adapter.run(step["kernel"], step["action"])
        results.append({"kernel": step["kernel"], "action": step["action"], **res})
        if not res["ok"]:
            return {"ok": False, "flow": flow, "results": results,
                    "reason": f"{step['kernel']} {step['action']} 失败，已停"}
    return {"ok": True, "flow": flow, "results": results}
