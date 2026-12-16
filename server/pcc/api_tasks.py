"""Task dispatch, task inspection, live event stream."""
from __future__ import annotations

import time

from . import backup as backup_mod
from . import actions as actions_mod
from . import role as role_mod
from . import selfhost
from . import util
from .config import CONFIG
from .context import Ctx
from .db import to_dict
from .util import ApiError, bad_request, conflict, forbidden, not_found
from .web import Response, Request, json_response, sse_event


def _gate_tunnel_attach_node(ctx: Ctx, host_id: str, project_id: str,
                            params: dict) -> None:
    """`tunnel.attach.node` 的 CDN 资格闸门。

    这条动作用户可以绕过「创建后挂 Argo」直接从动作队列调用；如果节点是
    Reality / 裸 TCP / UDP 之类过不了 CDN 的形态，必须在这里就拒掉，不能交给
    argo 之后再报一个含糊错误。判据与创建节点表单、`POST /api/nodes/create`
    完全同一份：`argo_attach.judge()`，只读 PCC 台账里的真实配置。
    """
    from . import argo_attach, nodename
    node_name = str((params or {}).get("node") or "").strip()
    attach_project = str((params or {}).get("project") or project_id).strip()
    if not node_name:
        return
    rows = ctx.db.q(
        "SELECT * FROM nodes WHERE host_id=? AND project_id=? AND role='server'",
        (host_id, attach_project))
    row = None
    for raw in rows:
        d = to_dict(raw)
        names = {str(d.get(k) or "").strip() for k in ("name", "node_key")}
        names.add(str(nodename.dispatch_name(d)[0] or "").strip())
        names.add(str(nodename.strip_known_extension(str(d.get("node_key") or "")) or "").strip())
        names.discard("")
        if node_name in names:
            row = d
            break
    if row is None:
        # 台账里没有（刚建还没清点 / 手工 node）：没有真实 transport/security 可判，
        # 不拿"未知"冒充"合格"；让 argo/kernel 自己再判一次。
        return
    verdict = argo_attach.judge(
        attach_project, str(row.get("protocol") or ""),
        transport=str(row.get("transport") or ""),
        security=str(row.get("security") or ""))
    if not verdict["eligible"]:
        raise ApiError(
            409, "argo_ineligible",
            f"节点「{node_name}」不能挂到 Argo：{verdict['reason']}",
            {"eligible": False, "reason": verdict["reason"],
             "project": attach_project, "protocol": verdict.get("protocol"),
             "transport": verdict.get("transport"),
             "security": verdict.get("security")})


def register(router, ctx: Ctx) -> None:

    # ------------------------------------------------------------------ dispatch
    @router.post("/api/actions", auth="admin")
    def dispatch(req: Request):
        """The only way a new task is created from the UI/API."""
        body = req.json()
        host_id = (body.get("host_id") or "").strip()
        project_id = (body.get("project_id") or "").strip()
        action_id = (body.get("action_id") or "").strip()
        role = (body.get("role") or "").strip() or None
        if role in ("any", "-"):
            role = None
        params = body.get("params") or {}
        confirm = body.get("confirm")
        title = body.get("title") or ""

        if not host_id or not action_id:
            raise bad_request("host_id and action_id are required")
        # 能力闸门第一道（早于任何查库/枚举）：只按**动作族 + 请求声明的角色**推导，
        # 不依赖 manifest。这样 client 实例派发 server 专属动作族（batch.* 等）时
        # 直接 403 role_denied，而不是因为"本 manifest 里没有这个动作"退化成 404
        # 或泄露主机/动作是否存在。精确判定仍在下面（按 manifest 的 action.role）。
        _early_cap = role_mod.capability_for_action(action_id, role)
        if _early_cap and not role_mod.allowed(_early_cap):
            raise ApiError(403, "role_denied",
                           f"action '{action_id}' requires capability '{_early_cap}', "
                           f"which role '{role_mod.current()}' does not have",
                           {"capability": _early_cap, "role": role_mod.current()})
        host = ctx.host_or_404(host_id)
        if not host["enabled"]:
            raise forbidden("host is disabled")
        # 单机定位：远程/SSH 主机上的节点、安装、动作不在当前能力范围。
        # 必须在入队前拒绝，不能留下一个以后被本机 Runner 抢走的远程任务。
        allowed, why = selfhost.execution_supported(host)
        if not allowed:
            raise ApiError(409, "remote_execution_unsupported", why,
                           {"supported": False, "host_id": host_id,
                            "kind": host.get("kind"),
                            "transport": host.get("transport")})
        # 不再看 Agent 心跳：本机恒可达；SSH 主机看最近一次成功扫描
        reachable, why = util.host_reachable(host)
        if not reachable:
            raise ApiError(409, "host_unreachable", why)

        proj = ctx.project_or_404(project_id)
        action = proj.action(action_id)
        if action is None:
            raise not_found(f"action '{action_id}' is not defined for project '{project_id}'")
        if action.role != "any":
            if role and role != action.role:
                raise bad_request(f"action '{action_id}' only applies to role '{action.role}'")
            role = action.role
        if role and not proj.role_supported(role):
            raise bad_request(f"project '{project_id}' does not support role '{role}'")

        # 角色能力边界：UI 裁剪只是第一道，这里才是真正的拒绝点。
        # 例：client 实例不得派发 core.install.server / batch.deploy / node.delete。
        _cap = role_mod.capability_for_action(
            action_id, action.role if action.role != "any" else None)
        if _cap and not role_mod.allowed(_cap):
            raise ApiError(403, "role_denied",
                           f"action '{action_id}' requires capability '{_cap}', "
                           f"which role '{role_mod.current()}' does not have",
                           {"capability": _cap, "role": role_mod.current()})

        # 内核能力门控：清单声明了 requires_capability 的动作，必须由**内核自己的**
        # 能力表回答 supported=true 才允许派发。反例（RN 2026-12-09 实测）：xray /
        # sing-box 没有 conf/node.sh，`kctl server node remove` 不支持，但四个内核的
        # 清单都暴露了 node.delete.machine → 用户点了必然失败。这里在入队前 409，
        # 顺带把"为什么不行、该走哪条路"写进 message，避免再产生一个失败任务。
        action_cap = str(getattr(action, "requires_capability", "") or "").strip()
        if action_cap:
            cap_ok, cap_reason = actions_mod.capability_gate(project_id, action_cap)
            if not cap_ok:
                raise ApiError(
                    409, "capability_missing",
                    actions_mod.capability_denied_message(
                        project_id, action, action_cap, cap_reason),
                    {"capability": action_cap, "project_id": project_id,
                     "reason": cap_reason, "supported": False})
        # 交互式动作不允许走任务队列：在派发阶段就拒绝，而不是入队后执行时才失败。
        from .pty.manager import ensure_runner_action
        from .pty.manager import PtyPolicyError
        try:
            ensure_runner_action(getattr(action, "exec", {}) or {},
                                 where=f"{project_id}/{action_id}")
        except PtyPolicyError as e:
            raise ApiError(409, "interactive_action_requires_pty", str(e))
        # 派发前的**真命令自检**（审计 P0-1：mihomo 的能力表无条件写 supported，
        # 实际要用的 src/conf/all.sh 不存在 → 任务必然失败）。这里真跑一次
        # `kctl version --json` + 重读能力表 + stat 关键文件；不过就 409，不建任务。
        # 只对**能进任务队列**的建/删节点族做（pty 动作在上面已经被拒；这里不再
        # 对它们跑自检，否则会拿"kctl 认不出根"盖掉"请用终端"的正确文案）。
        from . import preflight as _preflight
        _pf_cmd = _preflight.command_for_action(action_id)
        if _pf_cmd and _preflight.has_kctl(project_id):
            _pf_name = (str((params or {}).get("name") or "").strip()
                        if isinstance(params, dict) else "")
            _pf = _preflight.check(project_id, _pf_cmd, name=_pf_name,
                                   probe=True, refresh=True)
            if not _pf.get("usable"):
                raise ApiError(
                    409, "preflight_failed",
                    f"「{action.title}」现在不可用：{_pf.get('reason') or '自检未通过'}",
                    {"capability": _pf_cmd, "project_id": project_id,
                     "reason": _pf.get("reason") or "",
                     "checked": _pf.get("checked") or [],
                     "root": _pf.get("root") or ""})


        clean = action.validate_params(params)
        # `tunnel.attach.node` 是另一个挂载写入口（不经过 /api/nodes/create）：
        # 在入队前按 PCC 台账里的真实配置判一次 CDN 资格，不合格直接 409，0 任务。
        if action_id == "tunnel.attach.node":
            _gate_tunnel_attach_node(ctx, host_id, project_id, clean)
        # bool 参数校验后是字符串 "0"/"1"，bool("0") 为真 —— 必须显式判断
        is_dry = str(clean.get("dry_run", "0")).strip().lower() in ("1", "true", "yes", "on")

        # high-risk operations need an explicit, action-specific confirmation token
        if action.requires_confirm and not is_dry and confirm != action.id:
            raise ApiError(428, "confirmation_required",
                           f"'{action.title}' is a {action.risk}-risk operation. "
                           f"Re-send with confirm='{action.id}'.",
                           {"action_id": action.id, "risk": action.risk})

        # one destructive action at a time per host
        if action.risk in ("high", "critical") and not is_dry:
            active = ctx.db.q(
                "SELECT id, title, state FROM tasks WHERE host_id=? AND state IN "
                "('queued','dispatched','running') ORDER BY created_at", (host_id,))
            if active:
                # 真并发保护：同一台主机上同时只允许一个高/极高危动作（两个会互相踩配置）。
                # 文案要能让用户**动手**：谁在跑、跑到哪一步、去哪儿取消、然后再试。
                # 所以带上任务标题 + id，「活动与日志」页能按 id 找到并取消。
                first = active[0]
                state_cn = {"queued": "排队中", "dispatched": "已下发",
                            "running": "执行中"}.get(str(first["state"]), str(first["state"]))
                more = (f"（另外还有 {len(active) - 1} 个在跑）" if len(active) > 1 else "")
                raise conflict(
                    f"这台机器上还有一个任务在跑：「{first['title'] or first['id']}」"
                    f"（任务 id {first['id']}，{state_cn}）{more}。"
                    f"等它结束，或到「活动与日志」里按这个 id 找到它并取消后再试。",
                    {"active": [r["id"] for r in active],
                     "active_tasks": [{"id": r["id"], "title": r["title"],
                                       "state": r["state"]} for r in active],
                     "hint": "在「活动与日志」页可以按任务 id 找到该任务并取消，取消后重试即可"})

        # ★ 真备份（D2）：清单标了 requires_backup 的动作，PCC 在**派发前**自己打一次
        #   配置快照；快照失败就不派发，而不是"提示一句然后照删"。
        #   dry_run 不执行任何东西，因此也不做快照（与上面被跳过的确认同一口径）。
        backup_info = None
        if action.requires_backup and not is_dry:
            try:
                backup_info = backup_mod.guard(
                    action=action, project_id=project_id, role=role, host=host)
            except backup_mod.BackupFailed as e:
                ctx.db.audit(req.ctx["user"]["username"],
                             f"action.backup_failed:{action.id}",
                             target=f"{host['name']}/{project_id}/{role or '-'}",
                             ip=req.client_ip, result="failed",
                             detail={"reason": str(e)[:1000], **(e.detail or {})})
                raise ApiError(409, "backup_failed",
                               f"「{action.title}」要求执行前先备份，但这次快照失败，"
                               f"已拒绝派发：{e}",
                               e.detail)

        tid = ctx.hub.create_task(action.id, host_id, project_id, role, clean,
                                  title=title or action.title,
                                  created_by=req.ctx["user"]["username"])
        if backup_info:
            # 快照路径写进任务日志：点开任务就能看到"本次执行前的退路在哪"
            try:
                ctx.hub.append_logs(tid, [{
                    "stream": "meta",
                    "line": f"派发前自动快照: {backup_info.get('path')} "
                            f"({backup_info.get('size') or 0} bytes, "
                            f"{backup_info.get('project_id')}/{backup_info.get('role')})",
                }])
            except Exception:                       # noqa: BLE001 - 日志失败不影响执行
                pass
        ctx.db.audit(req.ctx["user"]["username"], f"action.dispatch:{action.id}",
                     target=f"{host['name']}/{project_id}/{role or '-'}",
                     ip=req.client_ip,
                     detail={"task_id": tid, "params": util.redact(clean),
                             "pre_dispatch_backup": (backup_info or {}).get("path", "")})
        return {"ok": True, "task_id": tid,
                "backup": ({"path": backup_info.get("path"),
                            "size": backup_info.get("size")} if backup_info else None)}

    # ------------------------------------------------------------------ list
    @router.get("/api/tasks")
    def list_tasks(req: Request):
        where, args = [], []
        for field in ("host_id", "project_id", "role", "action", "state"):
            v = req.q(field)
            if v:
                where.append(f"{field}=?")
                args.append(v)
        if req.q("states"):
            states = [s for s in (req.q("states") or "").split(",") if s]
            where.append("state IN (" + ",".join("?" for _ in states) + ")")
            args.extend(states)
        if req.q("q"):
            where.append("(title LIKE ? OR action LIKE ? OR id LIKE ?)")
            like = f"%{req.q('q')}%"
            args.extend([like, like, like])
        sql = "SELECT * FROM tasks"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY created_at DESC LIMIT ?"
        args.append(min(req.q_int("limit", 100), 500))
        rows = ctx.db.q(sql, args)
        return {"tasks": [to_dict(r) for r in rows],
                "counts": {r["state"]: r["n"] for r in ctx.db.q(
                    "SELECT state, COUNT(*) AS n FROM tasks GROUP BY state")}}

    @router.get("/api/tasks/{task_id}")
    def get_task(req: Request, task_id: str):
        row = ctx.db.q1("SELECT * FROM tasks WHERE id=?", (task_id,))
        if row is None:
            raise not_found("unknown task")
        task = to_dict(row)
        if task.get("host_id"):
            host = ctx.db.q1("SELECT name FROM hosts WHERE id=?", (task["host_id"],))
            task["host_name"] = host["name"] if host else None
        task["log_count"] = int(ctx.db.scalar(
            "SELECT COUNT(*) FROM task_logs WHERE task_id=?", (task_id,), 0) or 0)
        return task

    @router.get("/api/tasks/{task_id}/logs")
    def task_logs(req: Request, task_id: str):
        after = req.q_int("after", 0)
        limit = min(req.q_int("limit", 500), 2000)
        return {"task_id": task_id,
                "entries": ctx.hub.logs_since(task_id, after, limit)}

    @router.post("/api/tasks/{task_id}/cancel", auth="admin")
    def cancel_task(req: Request, task_id: str):
        out = ctx.hub.cancel_task(task_id, req.ctx["user"]["username"])
        return {"ok": True, "task": out}

    # ------------------------------------------------------------------ SSE
    @router.get("/api/events")
    def events(req: Request):
        q = ctx.hub.bus.subscribe()
        last_task_poll = 0.0
        task_snapshot: dict[str, str] = {}

        def gen():
            nonlocal last_task_poll
            try:
                yield sse_event({"type": "hello", "server_time": util.now(),
                                 "version": CONFIG.public_base_url or "local"},
                                event="hello")
                while True:
                    try:
                        item = q.get(timeout=15)
                    except Exception:
                        # heartbeat keeps proxies and browsers from dropping us
                        now = util.now()
                        if now - last_task_poll > 5:
                            last_task_poll = now
                            changed = _poll_task_states(ctx, task_snapshot)
                            for t in changed:
                                yield sse_event(t, event="task")
                        yield sse_event({"t": util.now()}, event="ping")
                        continue
                    yield sse_event(item["data"], event=item["event"], id=str(item["seq"]))
            finally:
                ctx.hub.bus.unsubscribe(q)

        resp = Response(status=200, stream=gen(), content_type="text/event-stream")
        resp.headers.append(("X-Accel-Buffering", "no"))
        return resp

    # ------------------------------------------------------------------ audit
    @router.get("/api/audit")
    def audit(req: Request):
        limit = min(req.q_int("limit", 200), 1000)
        where, args = [], []
        if req.q("action"):
            where.append("action LIKE ?")
            args.append(f"%{req.q('action')}%")
        if req.q("actor"):
            where.append("actor LIKE ?")
            args.append(f"%{req.q('actor')}%")
        sql = "SELECT * FROM audit"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY ts DESC LIMIT ?"
        args.append(limit)
        return {"entries": [to_dict(r) for r in ctx.db.q(sql, args)]}


def _poll_task_states(ctx: Ctx, snapshot: dict) -> list[dict]:
    rows = ctx.db.q("SELECT * FROM tasks WHERE state IN ('queued','dispatched','running') "
                    "ORDER BY created_at DESC LIMIT 100")
    out = []
    for r in rows:
        prev = snapshot.get(r["id"])
        cur = f"{r['state']}:{r['progress']}"
        if prev != cur:
            snapshot[r["id"]] = cur
            out.append(to_dict(r))
    # drop finished tasks from the snapshot
    live = {r["id"] for r in rows}
    for k in list(snapshot):
        if k not in live:
            del snapshot[k]
    return out
