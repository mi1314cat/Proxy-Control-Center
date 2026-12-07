"""进行中动作的**持久**登记：网页终端里的卸载/安装做了一半，刷新后仍然看得见。

用户原话（RN 2026-12-07 事故）：

    删到一半终端断开，PCC 那边就显示"运行中"或者干脆不动。刷新以后也不会告诉你
    上次那个卸载没做完。

为什么会这样：PTY 会话只活在进程内存里（`pty/manager.py`），浏览器一断、服务一重启，
"进行中"这件事就**没有留下任何痕迹**。于是：

  * 页面读不到任何"未完成"信号，只能显示上一次快照（"已安装 · 未运行"）；
  * 用户刷新后也看不到"上次操作没做完"，更不知道要去清理残留。

本模块只做三件事（不重复 PTY 的职责，PTY 仍然管进程/票据/WS）：

  1. `start()`   会话建好时落一行 `in_progress`（开始时间 / 会话 id / 动作 / 主机）；
  2. `finish()`  会话结束（正常退出 / 断开 / 被杀 / 主动关闭）时改判：
                 `done` | `failed` | `interrupted`，并记下退出码与原因；
  3. `open_runs()` 给页面读"未完成清单"：`in_progress` 但会话已经不在 → 当场改判
                 `interrupted`（服务重启/清扫线程收尾的竞态兜底），再连同当前内核
                 `state_health` 一起返回。

判定口径（与 `readers.health_state` 同源，前端只负责画）：
  * `exit_code == 0` 且会话正常退出 → `done`
  * 退出码非 0 / 被信号杀 → `failed`
  * 会话还在跑但页面来问（说明浏览器已断）→ 仍然是 `in_progress`，由前端显示
    "终端已断开"；超过 `STALE_AFTER` 秒没有结束的，判 `interrupted`
"""
from __future__ import annotations

import time

from . import util

STATE_IN_PROGRESS = "in_progress"
STATE_DONE = "done"
STATE_FAILED = "failed"
STATE_INTERRUPTED = "interrupted"

#: `in_progress` 超过这个秒数仍无收尾 → 判 interrupted（PTY 最长时长/清扫都有上限，
#: 正常动作不会跑这么久；留够长是为了不误伤真正在跑的长安装）。
STALE_AFTER = 6 * 3600

#: 页面只关心最近这么久的"未完成"与失败，避免历史垃圾一直弹横幅
RECENT_WINDOW = 48 * 3600


def start(ctx, *, host_id: str, project_id: str, action_id: str,
          role: str = "", title: str = "", session_id: str = "",
          actor: str = "") -> str:
    """登记一次动作开始。返回 run id（写进审计的 detail 便于串联）。"""
    rid = util.new_id("run", 10)
    ctx.db.insert("action_runs", {
        "id": rid, "host_id": host_id or "", "project_id": project_id or "",
        "role": role or "", "action_id": action_id or "", "title": title or "",
        "session_id": session_id or "", "actor": actor or "",
        "state": STATE_IN_PROGRESS, "reason": "", "exit_code": None,
        "started_at": time.time(), "ended_at": None,
    })
    return rid


def finish(ctx, session_id: str, *, state: str, reason: str = "",
           exit_code=None) -> int:
    """按会话 id 收尾（幂等：只改还在 in_progress 的行）。"""
    if not session_id:
        return 0
    return ctx.db.execute(
        "UPDATE action_runs SET state=?, reason=?, exit_code=?, ended_at=? "
        "WHERE session_id=? AND state='in_progress'",
        (state, (reason or "")[:600], exit_code,
         time.time(), session_id))


def state_for_exit(*, running: bool, exit_code, signal, reason: str) -> str:
    """会话结束状态 → action_runs.state（纯函数，测试直接断言）。"""
    if running:
        return STATE_INTERRUPTED          # 页面来问时会话还在跑 = 浏览器已断/刷新
    # 断开类原因优先于退出码：浏览器走了以后 PTY 可能被补一个回车"正常"收尾，
    # 退出码 0 并不代表动作做完了（RN 事故里第一段会话就是 exit 0）。
    if reason in ("abandoned", "eof", "closed"):
        return STATE_INTERRUPTED
    if (exit_code or 0) == 0 and not signal:
        return STATE_DONE
    return STATE_FAILED


def _interrupted_reason(*, running: bool, exit_code, signal, reason: str) -> str:
    if running:
        return "终端已断开（会话仍在服务端运行，页面已刷新/关闭）"
    if signal:
        return f"终端会话被信号 {signal} 结束"
    if reason in ("abandoned", "eof", "closed"):
        return "终端已断开（会话未正常结束）"
    if (exit_code or 0) != 0:
        return f"动作以退出码 {exit_code} 结束"
    return ""


def record_exit(ctx, session_id: str, *, running: bool, exit_code=None,
                signal=None, reason: str = "") -> None:
    """把 PTY 会话的结局写回 action_runs（由 api_pty 在 WS 泵结束 / DELETE 时调用）。"""
    state = state_for_exit(running=running, exit_code=exit_code, signal=signal,
                           reason=reason)
    why = _interrupted_reason(running=running, exit_code=exit_code,
                              signal=signal, reason=reason)
    finish(ctx, session_id, state=state, reason=why, exit_code=exit_code)


# --------------------------------------------------------------------------- 读
def open_runs(ctx, *, host_id: str = "", actor: str = "",
              now: float | None = None) -> list[dict]:
    """"未完成的动作"清单（页面横幅用）。

    只返回最近 `RECENT_WINDOW` 内、**不是 done** 的行；`in_progress` 但会话已经不在
    内存里的，先就地改判 `interrupted`（服务重启 + 清扫线程的兜底），再返回。
    """
    now = time.time() if now is None else now
    where = ["started_at >= ?", "state IN ('in_progress','failed','interrupted')"]
    args: list = [now - RECENT_WINDOW]
    if host_id:
        where.append("host_id=?")
        args.append(host_id)
    if actor:
        where.append("actor=?")
        args.append(actor)
    rows = ctx.db.q(
        "SELECT * FROM action_runs WHERE " + " AND ".join(where) +
        " ORDER BY started_at DESC LIMIT 20", args)

    live = _live_sessions(ctx, actor)
    out: list[dict] = []
    for row in rows:
        d = dict(row)
        sid = d.get("session_id") or ""
        info = live.get(sid)
        stale = (now - float(d.get("started_at") or 0)) > STALE_AFTER
        if d.get("state") == STATE_IN_PROGRESS:
            running = bool(info and info.get("running"))
            if sid and (info is None or (not running and stale)):
                # 会话没了（服务重启/被清扫）——就地改判，刷新后不再假装"进行中"
                reason = "终端已断开（会话已结束但没收尾）"
                ctx.db.execute(
                    "UPDATE action_runs SET state='interrupted', reason=?, ended_at=? "
                    "WHERE id=? AND state='in_progress'",
                    (reason, now, d["id"]))
                d["state"] = STATE_INTERRUPTED
                d["reason"] = reason
                d["ended_at"] = now
            elif info is not None and not running:
                # 会话已结束却没写进 DB（异常路径）：同样改判，保住退出码
                ctx.db.execute(
                    "UPDATE action_runs SET state='interrupted', reason=?, exit_code=?, "
                    "ended_at=? WHERE id=? AND state='in_progress'",
                    ("终端已断开（会话已结束）", info.get("exit_code"), now, d["id"]))
                d["state"] = STATE_INTERRUPTED
                d["reason"] = "终端已断开（会话已结束）"
                d["exit_code"] = info.get("exit_code")
        d["running"] = bool(info and info.get("running"))
        d["core"] = _core_row(ctx, d.get("host_id", ""), d.get("project_id", ""),
                              d.get("role", ""))
        out.append(d)
    return out


def _live_sessions(ctx, actor: str) -> dict:
    try:
        items = ctx.pty.list_for(actor) if actor else []
    except Exception:  # noqa: BLE001 —— 读清单不能因为 PTY 管理器异常就 500
        items = []
    return {str(i.get("id") or ""): i for i in items if i.get("id")}


def _core_row(ctx, host_id: str, project_id: str, role: str) -> dict | None:
    """附上这个动作对应的内核当前健康度（前端横幅里给出"现在是什么状态"）。"""
    if not (host_id and project_id):
        return None
    row = None
    if role:
        row = ctx.db.q1(
            "SELECT installed, service_status, state_health, health_reason, service_name AS unit "
            "FROM cores WHERE host_id=? AND project_id=? AND role=?",
            (host_id, project_id, role))
    if row is None:
        row = ctx.db.q1(
            "SELECT installed, service_status, state_health, health_reason, service_name AS unit "
            "FROM cores WHERE host_id=? AND project_id=? ORDER BY role LIMIT 1",
            (host_id, project_id))
    return dict(row) if row else None
