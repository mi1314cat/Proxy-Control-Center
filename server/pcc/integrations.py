"""外部服务接入预留：电报等通知/机器人服务。

设计：PCC 只定义接口，凭据（bot token 等）永不进 PCC 代码/日志/审计，
由各服务自己的配置文件持有（0600）。未配置时如实返回 configured=false，
不假装已接入。MTProxy-bot（mi1314cat/MTProxy-bot，telemt + tpm 管理
CLI + systemd tpm/telemt）可作为电报侧实现：PCC 调它的 CLI 查状态，
不直接读它的数据库、不碰 bot token。
"""
from __future__ import annotations

import os
import shutil
import subprocess

# 预留服务清单：name -> 说明。新增服务只加一行 + 一个 status 探针。
SERVICES = {
    "telegram": {
        "name": "电报（Telegram）",
        "impl": "mi1314cat/MTProxy-bot",
        "cli_candidates": ("tpm", "/opt/tpm/tpm", "/usr/local/bin/tpm"),
        "notes": "MTProxy 代理 + bot 管理；PCC 只查状态/发通知，token 不进 PCC",
    },
}


def _find_cli(candidates) -> str:
    for c in candidates:
        if os.path.isabs(c):
            if os.path.exists(c):
                return c
        elif shutil.which(c):
            return shutil.which(c)
    return ""


def status(service: str = "telegram") -> dict:
    svc = SERVICES.get(service)
    if svc is None:
        return {"ok": False, "reason": f"未知服务 {service}，可选 {sorted(SERVICES)}"}
    cli = _find_cli(svc["cli_candidates"])
    return {"ok": True, "service": service, "configured": bool(cli),
            "impl": svc["impl"], "cli": cli or None, "notes": svc["notes"],
            "reason": "" if cli else "未安装该服务，接口已预留"}


def notify(service: str, text: str, *, dry_run: bool = True) -> dict:
    """发通知预留接口。默认 dry_run 预览；真发需服务已配置且显式关闭 dry_run。"""
    st = status(service)
    if not st["ok"]:
        return st
    if dry_run or not st["configured"]:
        return {**st, "dry_run": True, "text": text[:500],
                "reason": st["reason"] or "预览模式，未发送"}
    try:
        proc = subprocess.run([st["cli"], "notify", text[:500]],
                              capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as e:
        return {**st, "ok": False, "reason": f"通知失败: {e}"}
    return {**st, "ok": proc.returncode == 0, "exit_code": proc.returncode}
