"""网页交互终端的 API（Phase 3）。

  POST   /api/pty/sessions          创建会话（动作必须在白名单里）
  GET    /api/pty/sessions          列出我的会话
  DELETE /api/pty/sessions/{sid}    结束会话
  GET    /api/pty/sessions/{sid}/ws WebSocket 升级（双向终端）

安全：
  * 创建时校验 manifest 的 pty 动作 + 参数 schema（不通过就 403）
  * 一次性 ticket 绑定会话，**用完即作废**，避免 WS URL 被复用
  * Origin 校验：浏览器必须同源；非浏览器客户端（curl/测试）无 Origin 放行。
    校验实现统一在 ``pcc.ws.check_origin()``，由 ``web.App`` 在分发 ws 路由前
    执行一次（覆盖所有 WS 路由），PTY 路由在消费 ticket 前再执行一次。
  * 会话与用户绑定，别人拿不到也用不了
  * 终端子进程**以 root 运行**（内核操作需要），见
    ``docs/26-security-hardening.md`` §PTY 以 root 运行
"""
from __future__ import annotations

import json
import secrets
import sys
import threading
import time

from . import actions as actions_mod
from . import backup, scripts, selfhost, transport, util
from .config import CONFIG
from .context import Ctx
from .db import to_dict
from .exec.base import ExecError
from .pty.manager import PtyDenied
from .util import ApiError
from .web import Request


def register(router, ctx: Ctx) -> None:
    mgr = ctx.pty

    from . import actionruns as runs_mod

    @router.get("/api/pty/actions")
    def pty_actions(req: Request):
        """列出当前可用的交互式动作（供 UI 建按钮，而不是开放任意 shell）。"""
        out = []
        for proj in ctx.reg.projects():
            for act in proj.actions():
                if (act.exec or {}).get("kind") != "pty":
                    continue
                cap = str(getattr(act, "requires_capability", "") or "").strip()
                cap_ok, cap_reason = actions_mod.capability_gate(proj.id, cap)
                out.append({
                    "project_id": proj.id, "project_name": proj.name,
                    "kind": proj.kind,
                    "action_id": act.id, "title": act.title,
                    "role": act.role, "risk": act.risk,
                    "requires_confirm": act.requires_confirm,
                    "description": act.description,
                    "requires_capability": cap,
                    "supported": cap_ok,
                    "unsupported_reason": ("" if cap_ok else
                                           actions_mod.capability_reason_text(
                                               proj.id, cap, cap_reason)),
                    # 影响预览（会删什么 / 保留什么）：网页终端在开之前也要能看到，
                    # 否则"二次确认"只剩一个复选框，用户根本不知道会删到哪。
                    "impact": {k: list(v) for k, v in (act.impact or {}).items()},
                    "params": {k: v for k, v in act.params.items()},
                })
        return {"actions": out}

    @router.post("/api/pty/sessions", auth="admin")
    def create_session(req: Request):
        body = req.json()
        host_id = (body.get("host_id") or "").strip()
        project_id = (body.get("project_id") or "").strip()
        action_id = (body.get("action_id") or "").strip()
        params = body.get("params") or {}
        def _clamp(v, lo, hi, dflt):
            try:
                return max(lo, min(hi, int(v)))
            except Exception:
                return dflt
        cols = _clamp(body.get("cols") or 100, 20, 500, 100)
        rows = _clamp(body.get("rows") or 30, 5, 300, 30)
        if not (host_id and project_id and action_id):
            raise ApiError(400, "bad_request", "host_id/project_id/action_id required")

        host = to_dict(ctx.db.q1("SELECT * FROM hosts WHERE id=?", (host_id,)))
        if not host:
            raise ApiError(404, "not_found", f"unknown host {host_id}")
        if not host.get("enabled", 1):
            raise ApiError(403, "host_disabled", "host is disabled in the control center")
        allowed, why = selfhost.execution_supported(host)
        if not allowed:
            raise ApiError(409, "remote_execution_unsupported", why,
                           {"supported": False, "host_id": host_id,
                            "kind": host.get("kind"),
                            "transport": host.get("transport")})
        ok, where = transport.pty_supported(host)
        if not ok:
            raise ApiError(400, "pty_unavailable", where)

        try:
            act, clean = mgr.resolve_action(ctx.reg, project_id, action_id, params)
        except PtyDenied as e:
            ctx.db.audit(req.ctx["user"]["username"], "pty.denied",
                         target=f"{host_id}/{project_id}/{action_id}",
                         ip=req.client_ip, result="denied", detail={"reason": str(e)})
            raise ApiError(403, "pty_denied", str(e))

        from .pty.manager import ensure_pty_action
        try:
            ensure_pty_action(act.exec, where=f"{project_id}/{action_id}")
        except PtyDenied as e:
            raise ApiError(getattr(e, "status", 403), "pty_denied", str(e))

        # 部署角色边界（与 POST /api/actions 同一口径，安全审计 B6）：
        # 网页终端此前只校验「登录用户是不是 admin」，完全不看动作声明的 role，
        # 于是 **client 实例可以打开 server 专属的交互菜单**（实测：客户端部署上
        # 用 hysteria2/panel.open 开出了服务端面板，子进程 uid=0）。
        # 两道判定缺一不可：
        #   * 动作声明了 role 且与当前部署角色不符 → 403 role_mismatch
        #     （覆盖 panel.open 这类"动作族不需要能力"的菜单）
        #   * 动作族映射到能力表 → require_capability（覆盖 core.install.* 等）
        from . import role as role_mod
        side = (act.role or "any").strip().lower()
        if side in role_mod.VALID and side != role_mod.current():
            ctx.db.audit(req.ctx["user"]["username"], "pty.denied",
                         target=f"{host_id}/{project_id}/{action_id}",
                         ip=req.client_ip, result="denied",
                         detail={"reason": f"action role {side} != deployment role "
                                           f"{role_mod.current()}"})
            raise ApiError(403, "role_mismatch",
                           f"动作「{act.title}」属于 {side} 角色，本实例是 "
                           f"{role_mod.current()}；网页终端不允许跨角色打开",
                           {"action_role": side, "deployment": role_mod.current()})
        cap = role_mod.capability_for_action(act.id,
                                             side if side in role_mod.VALID else None)
        if cap:
            role_mod.require_capability(cap)

        # 内核能力门控（与 POST /api/actions 同一口径）：清单声明了
        # requires_capability 的交互式动作，也必须由内核能力表确认。
        action_cap = str(getattr(act, "requires_capability", "") or "").strip()
        if action_cap:
            cap_ok, cap_reason = actions_mod.capability_gate(project_id, action_cap)
            if not cap_ok:
                ctx.db.audit(req.ctx["user"]["username"], "pty.denied",
                             target=f"{host_id}/{project_id}/{action_id}",
                             ip=req.client_ip, result="denied",
                             detail={"reason": f"capability_missing {action_cap}",
                                     "capability": action_cap})
                raise ApiError(
                    409, "capability_missing",
                    actions_mod.capability_denied_message(
                        project_id, act, action_cap, cap_reason),
                    {"capability": action_cap, "project_id": project_id,
                     "reason": cap_reason, "supported": False})

        # 高风险动作必须显式确认（与 /api/actions 同一语义，不能从终端绕过）
        confirm = body.get("confirm")
        if act.requires_confirm and confirm != act.id:
            raise ApiError(428, "confirmation_required",
                           f"'{act.title}' 是 {act.risk} 风险操作，"
                           f"需带 confirm='{act.id}' 才能打开终端")

        # 执行上下文：路径占位符
        fn = None
        try:
            from .pty.session import PtySession  # noqa: F401
            probe = ctx.probes.get((project_id, act.role if act.role != "any" else "server"))
            paths = probe() if probe else None
        except Exception:
            paths = None
        install_dir = getattr(paths, "install_dir", "") or ""
        if not install_dir:
            # 探测说"没装"时 install_dir 是空的，但 manifest 可能明确声明了安装根
            # （argo 的 /opt/argo）：用它兜底，`{_install_dir}` 才会展开成真实路径，
            # 而不是 "/panel/menu.sh" 这种看起来像 bug 的路径。
            proj = ctx.reg.project(project_id)
            if proj is not None:
                side_role = act.role if act.role != "any" else "server"
                install_dir = str((proj.role_info(side_role).get("install_dir") or "")).strip()
        exec_desc = _exec_context(host, project_id, install_dir)

        # 脚本类动作先解析出**目标机上真实存在**的脚本路径：
        # manifest 只声明候选相对路径，绝不把拼出来的绝对路径直接交给 bash。
        # 远端路径检查由执行器在该主机上完成（ExecutorProbe），不在本机猜。
        exec_spec = dict(act.exec or {})
        resolved_note = ""
        if (exec_spec.get("kind") or "") in ("pty", "script"):
            try:
                resolved = _resolve_target_script(ctx, host, project_id, act,
                                                  {**clean, **exec_desc})
                exec_spec = scripts.apply_resolved(exec_spec, resolved)
                resolved_note = (f"{resolved.root_kind}:{resolved.path}"
                                 f" on {resolved.target}")
            except scripts.ScriptNotFound as e:
                ctx.db.audit(req.ctx["user"]["username"], "pty.script_missing",
                             target=f"{host_id}/{project_id}/{action_id}",
                             ip=req.client_ip, result="failed",
                             detail={"reason": str(e)[:2000]})
                raise ApiError(409, "script_not_found", str(e))

                # 解析成功后用真实路径重建 act.exec，argv 仍走原来的插值实现
        # ★ 真备份（D2）：清单标了 requires_backup 的动作，打开终端**之前**由 PCC
        #   自己打一次配置快照；快照失败就不开终端（菜单里的删除/卸载一律不执行）。
        #   位置刻意放在脚本解析之后：连内核脚本都找不到时，不该先做一次无用备份。
        backup_info = None
        if act.requires_backup:
            try:
                backup_info = backup.guard(
                    action=act, project_id=project_id, role=act.role, host=host)
            except backup.BackupFailed as e:
                ctx.db.audit(req.ctx["user"]["username"], "pty.backup_failed",
                             target=f"{host_id}/{project_id}/{action_id}",
                             ip=req.client_ip, result="failed",
                             detail={"reason": str(e)[:1000], **(e.detail or {})})
                raise ApiError(409, "backup_failed",
                               f"「{act.title}」要求执行前先备份，但这次快照失败，"
                               f"已拒绝打开终端：{e}",
                               e.detail)

        # 终端类型：前端是 xterm.js；不设 TERM 时很多原项目脚本会打印
        # "TERM environment variable not set." 并退化掉颜色/清屏
        exec_desc = {**exec_desc, "TERM": exec_desc.get("TERM") or "xterm-256color"}
        try:
            argv, env = mgr.build_argv(_with_exec(act, exec_spec), clean, ctx=exec_desc)
        except PtyDenied as e:
            raise ApiError(400, "argv_invalid", str(e))
        except ExecError as e:
            raise ApiError(400, "argv_invalid", str(e))

        env.setdefault("TERM", "xterm-256color")
        try:
            sid = mgr.create(actor=req.ctx["user"]["username"], host=host["name"],
                             exec_desc=exec_spec,
                             project_id=project_id, action_id=action_id,
                             argv=argv, env=env, cols=cols, rows=rows,
                             host_row=host)
        except PtyDenied as e:
            raise ApiError(429 if "too many" in str(e) else 403, "pty_denied", str(e))
        except OSError as e:
            raise ApiError(500, "spawn_failed", f"无法启动终端: {e}")

        try:
            ticket = mgr.issue_ticket(sid, req.ctx["user"]["username"])
        except PtyDenied:
            ticket = secrets.token_urlsafe(24)
            entry = mgr.get(sid)
            entry["ticket"] = ticket
        who = transport.pty_supported(host)
        ctx.db.audit(req.ctx["user"]["username"], "pty.create",
                     target=f"{host_id}/{project_id}/{action_id}", ip=req.client_ip,
                     detail={"session": sid, "argv": argv, "where": who[1],
                             "script": resolved_note or "as-declared",
                             "pre_dispatch_backup": (backup_info or {}).get("path", "")})
        # 持久登记「进行中」：刷新页面后仍能说清"上次动作开始于何时、会话是哪个"，
        # 浏览器断开时也能在 /api/actions/unfinished 里给出未完成提示。
        run_id = ""
        try:
            role = act.role if act.role in ("server", "client") else ""
            run_id = runs_mod.start(
                ctx, host_id=host_id, project_id=project_id,
                action_id=action_id, role=role, title=act.title,
                session_id=sid, actor=req.ctx["user"]["username"])
        except Exception:  # noqa: BLE001 —— 登记失败不能阻断已经起来的终端
            run_id = ""
        # 子路径挂载时 ws 路径必须自带"对外前缀"：浏览器端 new URL(path, location)
        # 不认 <base href>，只按 origin 解析（历史缺口，见 docs/23-reverse-proxy.md）。
        mount = req.ctx.get("mount", CONFIG.mount_path)
        return {"session_id": sid, "ticket": ticket,
                "ws": f"{mount}/api/pty/sessions/{sid}/ws?ticket={ticket}",
                "cols": cols, "rows": rows,
                "action": {"project_id": project_id, "action_id": action_id,
                           "title": act.title},
                "host": {"id": host_id, "name": host["name"]},
                "backup": ({"path": backup_info.get("path"),
                            "size": backup_info.get("size")} if backup_info else None),
                "run_id": run_id or None,
                "where": {"supported": who[0], "detail": who[1]}}

    @router.get("/api/actions/unfinished")
    def unfinished_actions(req: Request):
        """「上次操作没做完」清单：页面刷新后据此显示红色横幅（不再假装进行中）。

        返回的每一行都带 `state`（in_progress / failed / interrupted）、开始时间、
        会话 id、以及该项目当前的内核 `state_health` —— 前端只负责画，不猜。
        """
        runs = runs_mod.open_runs(
            ctx, host_id=(req.q("host_id") or ""),
            actor=req.ctx["user"]["username"])
        return {"runs": runs, "count": len(runs)}

    @router.delete("/api/actions/unfinished/{run_id}")
    def dismiss_unfinished(req: Request, run_id: str):
        """把一条未完成提示标记为已处理（用户点了「查看当前状态」或清理完）。"""
        # 归属校验：旧的 UPDATE 只按 id，任何一个登录用户都能把别人的
        # 「未完成动作」标记成已处理（安全审计 IDOR）。actor 必须一起进 WHERE。
        n = ctx.db.execute(
            "UPDATE action_runs SET state='done', reason=?, ended_at=? "
            "WHERE id=? AND actor=? AND state IN ('interrupted','failed','in_progress')",
            ("用户已确认处理", time.time(), run_id, req.ctx["user"]["username"]))
        if not n:
            raise ApiError(404, "not_found", f"unknown unfinished action {run_id}")
        ctx.db.audit(req.ctx["user"]["username"], "action.unfinished.dismiss",
                     target=run_id, ip=req.client_ip, detail={"rows": n})
        return {"ok": True, "run_id": run_id}

    @router.get("/api/pty/sessions")
    def list_sessions(req: Request):
        return {"sessions": mgr.list_for(req.ctx["user"]["username"])}

    @router.get("/api/pty/sessions/{sid}")
    def session_info(req: Request, sid: str):
        """会话元数据：掉线/刷新后 UI 用它决定「重连」还是显示已结束原因。"""
        try:
            return mgr.reconnect_hint(sid, req.ctx["user"]["username"])
        except PtyDenied as e:
            raise ApiError(getattr(e, "status", 404), "not_found", str(e))

    @router.delete("/api/pty/sessions/{sid}")
    def close_session(req: Request, sid: str):
        try:
            out = mgr.close(sid, req.ctx["user"]["username"])
        except PtyDenied as e:
            raise ApiError(404, "not_found", str(e))
        ctx.db.audit(req.ctx["user"]["username"], "pty.close", target=sid,
                     ip=req.client_ip, detail=out)
        # 收尾登记：主动关闭如果发生在动作跑完之前，就是"中断"而不是"完成"。
        try:
            runs_mod.record_exit(
                ctx, sid, running=bool(out.get("running")),
                exit_code=out.get("exit_code"), signal=out.get("signal"),
                reason=str(out.get("reason") or "closed"))
        except Exception:  # noqa: BLE001
            pass
        return {"ok": True, **out}

    # ------------------------------------------------------------------ WS
    def ws_dispatch(handler, req: Request, sid: str) -> bool:
        """由 web.py 在检测到 Upgrade: websocket 时调用。"""
        from . import ws as wsmod
        from .pty.session import PtyError, PtySession

        # Origin 必须在消费 ticket 之前校验，否则跨域请求能白白烧掉合法 ticket。
        # 框架层（web.App）已经查过一次；这里查第二次是防御纵深，不是重复劳动：
        # 直接调用 ws_dispatch 的代码路径不该失去这道闸。
        origin = req.header("origin")
        if origin and not _origin_allowed(origin, req):
            _reject(handler, 403, "bad origin")
            return True

        q_ticket = (req.query.get("ticket") or [""])[0]
        actor = req.ctx.get("user", {}).get("username", "")
        from .pty.manager import PtyTicketError
        try:
            entry = mgr.consume_ticket(sid, q_ticket, actor)
        except PtyTicketError as e:
            _reject(handler, 403, str(e))
            return True
        except PtyDenied as e:
            _reject(handler, 403, str(e))
            return True

        try:
            wsmod.handshake(handler, "pcc.pty.v1")
        except wsmod.OriginDenied as e:
            _reject(handler, 403, str(e))
            return True
        except wsmod.WSError as e:
            _reject(handler, 400, str(e))
            return True
        conn = wsmod.WSConn(handler.connection, handler.rfile)
        handler.close_connection = True

        sess = entry["session"]
        def _clamp(v, lo, hi, dflt):
            try:
                return max(lo, min(hi, int(v)))
            except Exception:
                return dflt
        cols = _clamp((req.query.get("cols") or [sess.cols])[0], 20, 500, sess.cols)
        rows = _clamp((req.query.get("rows") or [sess.rows])[0], 5, 300, sess.rows)
        try:
            sess.resize(cols, rows)
            sess.flush_resize(0.5)   # 让窗口大小在首屏输出前就到达远端 PTY
        except Exception:
            pass
        conn.send_text(json.dumps({"t": "hello", "session": sid,
                                   "action": entry["action_id"],
                                   "pid": sess.pid, "cols": sess.cols,
                                   "rows": sess.rows}))
        _pump_ws(conn, sess, sid, ctx, mgr)
        return True

    ctx.ws_routes.append(
        (__import__("re").compile(r"^/api/pty/sessions/(?P<sid>[^/]+)/ws$"), ws_dispatch))


# --------------------------------------------------------------------------- helpers
def _with_exec(act, exec_spec: dict):
    """返回一个 exec 被替换过的动作副本（不修改 registry 里的原始对象）。"""
    raw = dict(getattr(act, "raw", None) or {})
    raw["exec"] = dict(exec_spec or {})
    try:
        return type(act)(act.project_id, raw)
    except Exception:  # noqa: BLE001 - 兜底：退原对象（路径已是真路径时等价）
        return act


def _resolve_target_script(ctx: Ctx, host: dict, project_id: str, act, context: dict):
    """在**目标机**上定位脚本；本机用 LocalProbe，SSH 用 ExecutorProbe。"""
    from .exec.local import LocalExecutor
    from .scripts import make_probe, resolve_script
    if (host.get("transport") or "local").strip().lower() == "ssh":
        ex = transport.executor_for_host(host)
    else:
        ex = LocalExecutor()
    probe = make_probe(ex)
    project = ctx.reg.project(project_id)
    raw_project = getattr(project, "raw", None) if project is not None else None
    return resolve_script(project_id, act.exec or {}, context, probe,
                          project=raw_project, action_id=act.id,
                          executor=ex, manifests_dir=ctx.reg.dir,
                          allow_sync=True)
def _exec_context(host: dict, project_id: str, install_dir: str) -> dict:
    """按主机解析占位符。

    `{_scripts}` 必须指向**目标主机**上的原项目源码目录：
      * 本机：PCC_LOCAL_SCRIPTS_BASE（默认 /var/lib/proxy-control-center/projects）
      * 远程：host.scripts_base（显式配置），否则 PCC_REMOTE_SCRIPTS_BASE
    绝不能用控制中心的本地路径去跑远程终端 —— 那会在错误机器上找一个不存在的脚本。
    """
    from .config import CONFIG
    tr = (host.get("transport") or "local").strip().lower()
    if tr == "ssh":
        base = (host.get("scripts_base") or "").strip() or CONFIG.remote_scripts_base
    else:
        base = (host.get("scripts_base") or "").strip() or CONFIG.local_scripts_base
    return {"_scripts": f"{base.rstrip('/')}/{project_id}",
            "_install_dir": install_dir, "_config_path": "", "_service": ""}


def _reject(handler, status: int, message: str) -> None:
    body = json.dumps({"error": message}).encode()
    try:
        handler.send_response(status)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(body)))
        handler.end_headers()
        handler.wfile.write(body)
    except Exception:
        pass


def _origin_allowed(origin: str, req: Request) -> bool:
    """WebSocket 升级的 Origin 白名单（CSWSH 防护）。

    实现**只有一份**，在 ``pcc.ws.check_origin()``（F2：Origin 校验上移到 WS
    框架层）。这里保留调用点是有意的：

      * ``web.App`` 在分发 ws 路由前已经统一校验（新 WS 路由默认受保护）；
      * PTY 路由自己**再校验一次**，位置仍然在"消费一次性 ticket 之前"，
        这样即使将来有人绕过框架直接调 ``ws_dispatch``，也不会先烧掉票据。
    """
    from . import ws as wsmod
    raw = getattr(req, "headers", None)
    if isinstance(raw, dict):
        headers = {k.lower(): v for k, v in raw.items()}
    else:
        # 兼容只提供 req.header(name) 的最小 Request 实现（测试/旧调用方）
        headers = {}
        for name in wsmod.HOST_HEADERS:
            try:
                value = req.header(name)
            except Exception:  # noqa: BLE001
                value = ""
            if value:
                headers[name] = value
    headers.setdefault("origin", origin)
    ok, why = wsmod.check_origin(headers)
    if not ok:
        sys.stderr.write(f"[pcc] pty ws origin rejected: {why}\n")
    return ok


def _pump_ws(conn, sess, sid: str, ctx: Ctx, mgr) -> None:
    """双向泵：PTY 输出→WS 二进制；WS 输入→PTY。带退出码回报。"""
    import traceback
    done = threading.Event()

    def reader():
        try:
            sess.pump(lambda chunk: conn.send_binary(chunk))
        except Exception:  # noqa: BLE001
            traceback.print_exc()
        finally:
            code = sess.exit_code if sess.exit_code is not None else 1
            try:
                try:
                    meta = sess.meta()
                except Exception:  # noqa: BLE001
                    meta = {}
                conn.send_text(json.dumps({"t": "exit", "code": code,
                                           "signal": sess.exit_signal,
                                           "reason": meta.get("reason") or ""}))
                conn.send_close(1000, "pty exited")
            except Exception:
                pass
            # 关键：PTY 结束后必须打断主循环阻塞的 conn.recv()，
            # 否则浏览器不主动关闭就会永久占一个 handler 线程
            try:
                import socket as _s
                if getattr(conn, "sock", None) is not None:
                    conn.sock.shutdown(_s.SHUT_RDWR)
            except Exception:
                pass
            done.set()

    th = threading.Thread(target=reader, daemon=True)
    th.start()
    try:
        while not done.is_set():
            try:
                msg = conn.recv()
            except Exception:   # EOFError / WSError(peer closed) 都表示客户端走了
                break
            if msg is None:
                break
            kind, payload = msg
            if kind == "close":
                break
            if kind == "text":
                try:
                    data = json.loads(payload.decode("utf-8", "replace"))
                except Exception:
                    continue
                if not isinstance(data, dict):
                    # TEXT 帧是合法 JSON 标量（"0" / 1 / true）时不能崩：
                    # 之前这里 AttributeError 会撕裂泵循环，客户端拿不到 exit 帧
                    continue
                t = data.get("t")
                if t == "input":
                    sess.write(str(data.get("data", "")).encode())
                elif t == "resize":
                    try:
                        sess.resize(int(data.get("cols")), int(data.get("rows")))
                    except Exception:
                        pass
                elif t == "close":
                    sess.kill()
                    break
            elif kind == "binary":
                sess.write(payload)
    except Exception:  # noqa: BLE001
        pass
    finally:
        # 浏览器离开时，原项目菜单可能正停在 ui_pause / read -r 上。
        # 先补一个回车让它正常收尾（否则脚本以 255 退出，界面会显示「假失败」），
        # 给一点时间，再兜底关闭会话。
        try:
            sess.write(b"\n")
        except Exception:
            pass
        if not done.wait(1.5):
            done.wait(1.5)
        try:
            mgr.reap(sid)
        except Exception:
            pass
        # 浏览器断开/PTY 退出都在这里收口：把结局写回 action_runs。
        # 正常退出→done；非 0 退出→failed；还在跑（浏览器走了）→interrupted。
        try:
            hint = mgr.reconnect_hint(sid, None)
        except Exception:
            hint = {}
        try:
            runs_mod.record_exit(
                ctx, sid, running=bool(hint.get("running")),
                exit_code=hint.get("exit_code"), signal=hint.get("signal"),
                reason=str(hint.get("reason") or "eof"))
        except Exception:  # noqa: BLE001
            pass
