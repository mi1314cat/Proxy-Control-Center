"""最近活动聚合（PCC 2.1）。

首页原来只有「失败的任务」一块，看不到"刚刚发生了什么"。这里把两类真实记录
合并成一条时间线：

  * `tasks`  —— 谁在什么时候跑了什么动作、结果如何
  * `audit`  —— 配置读取、订阅同步、节点删除、登录等变更类操作

只读聚合，不改任何表的语义；数据库里没有记录就说没有，绝不编造。
"""
from __future__ import annotations

import json

from .db import to_dict

#: 任务状态 → 时间线语气
_TASK_TONE = {
    "succeeded": "ok",
    "failed": "err",
    "timeout": "err",
    "cancelled": "warn",
    "running": "info",
    "dispatched": "info",
    "queued": "info",
}


def _detail_text(raw) -> str:
    """把 detail（dict 或 JSON 文本）压成一行，最多 4 个键、160 字。"""
    if not raw:
        return ""
    obj = raw
    if isinstance(raw, str):
        text = raw.strip()
        if not text.startswith("{"):
            return text[:160]
        try:
            obj = json.loads(text)
        except ValueError:
            return text[:160]
    if isinstance(obj, dict):
        return ", ".join(f"{k}={v}" for k, v in list(obj.items())[:4])[:160]
    return str(obj)[:160]


def _task_item(row) -> dict:
    d = to_dict(row)
    state = (d.get("state") or "").lower()
    return {
        "kind": "task",
        "id": f"task:{d.get('id')}",
        "ts": d.get("ended_at") or d.get("created_at") or 0,
        "tone": _TASK_TONE.get(state, "info"),
        "title": d.get("title") or d.get("action") or "任务",
        "subtitle": " · ".join(x for x in (
            d.get("project_id") or "", d.get("role") or "", state) if x),
        "detail": d.get("error") or "",
        "actor": d.get("created_by") or "",
        "action": d.get("action") or "",
        "state": state,
        "project_id": d.get("project_id") or "",
        "role": d.get("role") or "",
    }


def _audit_item(row) -> dict:
    d = to_dict(row)
    action = d.get("action") or ""
    result = (d.get("result") or "").lower()
    tone = "ok"
    if any(k in action for k in ("delete", "uninstall", "revoke", "restore")):
        tone = "warn"
    if result in ("failed", "error", "denied"):
        tone = "err"
    # audit.detail 在库里是 JSON 文本，但 db.to_dict() 可能已经把它解析成 dict；
    # 两种形态都要能处理（否则首页整块活动会静默变空）。
    detail = _detail_text(d.get("detail"))
    return {
        "kind": "audit",
        "id": f"audit:{d.get('id')}",
        "ts": d.get("ts") or 0,
        "tone": tone,
        "title": action,
        "subtitle": " · ".join(x for x in (d.get("target") or "", result) if x),
        "detail": detail[:160],
        "actor": d.get("actor") or "",
        "action": action,
        "state": result or "",
        "project_id": "",
        "role": "",
    }


def collect(db, limit: int = 30) -> list[dict]:
    """合并任务与审计记录，按时间倒序返回。"""
    try:
        limit = max(1, min(int(limit), 200))
    except (TypeError, ValueError):
        limit = 30
    items: list[dict] = []
    try:
        rows = db.q("SELECT * FROM tasks ORDER BY COALESCE(ended_at, created_at) DESC LIMIT ?",
                    (limit,))
        items.extend(_task_item(r) for r in rows)
    except Exception:  # noqa: BLE001
        pass
    try:
        rows = db.q("SELECT * FROM audit ORDER BY ts DESC LIMIT ?", (limit,))
        items.extend(_audit_item(r) for r in rows)
    except Exception:  # noqa: BLE001
        pass
    items.sort(key=lambda x: x.get("ts") or 0, reverse=True)
    return items[:limit]
