"""网页交互终端的 API（Phase 3）。

  POST   /api/pty/sessions          创建会话（动作必须在白名单里）
  GET    /api/pty/sessions          列出我的会话
  DELETE /api/pty/sessions/{sid}    结束会话
  GET    /api/pty/sessions/{sid}/ws WebSocket 升级（双向终端）

安全：
  * 创建时校验 manifest 的 pty 动作 + 参数 schema（不通过就 403）
  * 一次性 ticket 绑定会话，**用完即作废**，避免 WS URL 被复用
  * Origin 校验：浏览器必须同源；非浏览器客户端（curl/测试）无 Origin 放行
  * 会话与用户绑定，别人拿不到也用不了
"""
from __future__ import annotations

import json
import secrets
import threading

from . import transport, util
from .context import Ctx
from .db import to_dict
from .exec.base import ExecError
from .pty.manager import PtyDenied
from .util import ApiError
from .web import Request


def register(router, ctx: Ctx) -> None:
    mgr = ctx.pty

    @router.get("/api/pty/actions")
    def pty_actions(req: Request):
        """列出当前可用的交互式动作（供 UI 建按钮，而不是开放任意 shell）。"""
        out = []
        for proj in ctx.reg.projects():
            for act in proj.actions():
                if (act.exec or {}).get("kind") != "pty":
                    continue
                out.append({
                    "project_id": proj.id, "project_name": proj.name,
                    "kind": proj.kind,
                    "action_id": act.id, "title": act.title,
                    "role": act.role, "risk": act.risk,
                    "requires_confirm": act.requires_confirm,
                    "description": act.description,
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
        exec_desc = _exec_context(host, project_id, install_dir)

        try:
            argv, env = mgr.build_argv(act, clean, ctx=exec_desc)
        except PtyDenied as e:
            raise ApiError(400, "argv_invalid", str(e))
        except ExecError as e:
            raise ApiError(400, "argv_invalid", str(e))

        try:
            sid = mgr.create(actor=req.ctx["user"]["username"], host=host["name"],
                             project_id=project_id, action_id=action_id,
                             argv=argv, env=env, cols=cols, rows=rows,
                             host_row=host)
        except PtyDenied as e:
            raise ApiError(429 if "too many" in str(e) else 403, "pty_denied", str(e))
        except OSError as e:
            raise ApiError(500, "spawn_failed", f"无法启动终端: {e}")

        ticket = secrets.token_urlsafe(24)
        entry = mgr.get(sid)
        entry["ticket"] = ticket
        who = transport.pty_supported(host)
        ctx.db.audit(req.ctx["user"]["username"], "pty.create",
                     target=f"{host_id}/{project_id}/{action_id}", ip=req.client_ip,
                     detail={"session": sid, "argv": argv, "where": who[1]})
        return {"session_id": sid, "ticket": ticket,
                "ws": f"/api/pty/sessions/{sid}/ws?ticket={ticket}",
                "cols": cols, "rows": rows,
                "action": {"project_id": project_id, "action_id": action_id,
                           "title": act.title},
                "host": {"id": host_id, "name": host["name"]},
                "where": {"supported": who[0], "detail": who[1]}}

    @router.get("/api/pty/sessions")
    def list_sessions(req: Request):
        return {"sessions": mgr.list_for(req.ctx["user"]["username"])}

    @router.delete("/api/pty/sessions/{sid}")
    def close_session(req: Request, sid: str):
        try:
            out = mgr.close(sid, req.ctx["user"]["username"])
        except PtyDenied as e:
            raise ApiError(404, "not_found", str(e))
        ctx.db.audit(req.ctx["user"]["username"], "pty.close", target=sid,
                     ip=req.client_ip, detail=out)
        return {"ok": True, **out}

    # ------------------------------------------------------------------ WS
    def ws_dispatch(handler, req: Request, sid: str) -> bool:
        """由 web.py 在检测到 Upgrade: websocket 时调用。"""
        from . import ws as wsmod
        from .pty.session import PtyError, PtySession

        # Origin 必须在消费 ticket 之前校验，否则跨域请求能白白烧掉合法 ticket
        origin = req.header("origin")
        if origin:
            from urllib.parse import urlsplit
            u = urlsplit(origin)
            if u.netloc != (req.header("host") or "") and u.hostname not in (
                    "127.0.0.1", "localhost", "::1"):
                _reject(handler, 403, "bad origin")
                return True

        q_ticket = (req.query.get("ticket") or [""])[0]
        actor = req.ctx.get("user", {}).get("username", "")
        try:
            entry = mgr.get(sid, actor)
        except PtyDenied as e:
            _reject(handler, 403, str(e))
            return True
        if not q_ticket or not entry.get("ticket") or \
                not secrets.compare_digest(entry["ticket"], q_ticket):
            _reject(handler, 403, "invalid or already used session ticket")
            return True
        # ticket 有效期 120s（创建后必须尽快连上）
        if util.now() - float(entry.get("created_at") or 0) > 120:
            _reject(handler, 403, "session ticket expired (120s)")
            return True
        entry["ticket"] = ""     # 一次性

        try:
            wsmod.handshake(handler, "pcc.pty.v1")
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
                conn.send_text(json.dumps({"t": "exit", "code": code,
                                           "signal": sess.exit_signal}))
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
            mgr.close(sid)
        except Exception:
            pass
